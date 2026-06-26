# QueueStorm Investigator — Runbook

Operations, troubleshooting, safety rubric, and a per-case walkthrough
for the **SUST Codex Community Hackathon** preliminary build.

> Audience: the support / SRE team that has to keep this service green
> during the live demo window.  Read this end-to-end once before the
> rehearsal; use the table of contents to jump during an incident.

---

## Table of contents

1. [Health & readiness checks](#health--readiness-checks)
2. [Common failure modes](#common-failure-modes)
3. [Tuning the heuristics](#tuning-the-heuristics)
4. [Safety rubric](#safety-rubric)
5. [Observability checklist](#observability-checklist)
6. [Sample-case walkthrough](#sample-case-walkthrough)
7. [Known limitations](#known-limitations)
8. [Rollback / disaster recovery](#rollback--disaster-recovery)

---

## Health & readiness checks

| Probe | URL                       | Expected                                  | Failure action |
|-------|---------------------------|-------------------------------------------|----------------|
| Liveness  | `GET /health`         | `200 {"status":"ok",...}`               | container orchestrator restarts pod |
| Readiness | `GET /health`         | same as liveness (no DB dependency)     | drain traffic from pod         |
| Smoke  | `python smoke_public.py` | `Summary: 10/10 cases match ...`         | page on-call, freeze the demo |

```bash
# one-liner health check from a probe box
curl --fail --silent http://qsi.internal/health && echo OK

# one-liner smoke (expects the venv one level up)
..\.venv\Scripts\python.exe smoke_public.py
```

The Docker image ships a built-in `HEALTHCHECK` (`curl /health` every
30 s, 3 retries) — orchestrators that honour `HEALTHCHECK` (Docker,
Compose, ECS, k8s via `dockerfileHealthcheck`) will automatically
restart an unhealthy container.

---

## Common failure modes

### Symptom: `smoke_public.py` reports `9/10` or `8/10`

1. Open `smoke_output.txt`.  Each failed case prints a diff line of the
   form `field: got=<X> want=<Y>`.
2. Locate the field.  The six "key fields" are the ones the judge
   harness checks: `relevant_transaction_id`, `evidence_verdict`,
   `case_type`, `severity`, `department`, `human_review_required`.
3. **If `relevant_transaction_id` is wrong** — check `app/matcher.py`.
   - The `wrong_transfer` rule picks the most recent completed debit
     before the complaint timestamp.
   - The `duplicate_payment` rule prefers the **latest** duplicate when
     the keyword map points at "double debit" but the customer only
     mentions one transaction id.
   - Re-run `smoke_public.py` and confirm.
4. **If `case_type` is wrong** — check `app/keywords.py` and
   `app/classifier.py`.  The keywords are multilingual (en + bn); add
   a new phrase to the right bucket.
5. **If `severity` is wrong** — `app/classifier.py` has hard overrides
   (`phishing → critical`, `refund < 10k → low`, etc.) and a default
   bucket.  Add or adjust an override.
6. **If `human_review_required` is wrong** — `app/main.py` policy is:
   `critical OR inconsistent OR (wrong_transfer + match) OR
   (high AND case ∈ {phishing, agent_cash_in, duplicate})`.

### Symptom: `/analyze-public` returns `422` for a "valid" looking payload

- The judge harness may send a `complaint` that is **only punctuation**
  or **only emojis**.  The schema requires `min_length=3` after
  stripping; the simplest fix is to enrich the complaint in the caller
  rather than weaken the validator.

### Symptom: response is slow (> 200 ms p99)

- The pipeline is in-process and has no I/O, so 200 ms p99 is almost
  certainly caused by a slow proxy hop or a CPU-starved container.
  Scale horizontally (more replicas) before tweaking workers.

### Symptom: `customer_reply` echoes a PIN or OTP

- This is a **P0 incident** — the safety layer in `app/safety.py`
  must redact before the bytes leave the process.  Disable the public
  endpoint immediately (`/analyze-public` returns 503 via a feature
  flag), capture a sample payload, and ship a hot-fix that widens the
  redact regex.  Reference tests in `TestSafety` enforce this contract.

---

## Tuning the heuristics

The pipeline is a chain of pure functions:

```
complaint + tx history
   │
   ▼  app/keywords.py          ← extract phone, amount, txn id, case hints
   ▼  app/matcher.py           ← score + rank candidate transactions
   ▼  app/verdict.py           ← decide consistent / inconsistent / insufficient
   ▼  app/classifier.py        ← map to severity + department
   ▼  app/main.py              ← decide human_review_required
   ▼  app/safety.py            ← scrub PII from customer-facing strings
   ▼  app/replies.py           ← pick bilingual template
   ▼  PublicAnalyzeResponse
```

### Adding a new case type

1. Add a keyword bucket to `app/keywords.py` (`CASE_KEYWORDS["new"]`).
2. Add a severity override to `app/classifier.py` if it needs one.
3. Add a sample case to `SUST_Preli_Sample_Cases.json`.
4. Re-run `smoke_public.py` and `pytest tests/test_e2e.py`.

### Adding a new language

`app/keywords.py` already keeps `en` and `bn` maps side-by-side.  Add
a third dict (e.g. `CASE_KEYWORDS["hi"] = {...}`) and switch the
lookup in `classify()` based on `request.language`.  Add a sample
case for each new phrase.

---

## Safety rubric

| Class of data        | Treatment                                                                    |
|----------------------|------------------------------------------------------------------------------|
| Customer PIN / OTP   | Stripped before the public response is built.  Internal envelope may keep them for fraud agents only. |
| Card number (PAN)    | Stripped (last-4 retained in `customer_reply` only when needed for context). |
| Phone numbers        | Echoed (the customer gave them to us) but never logged in plaintext.         |
| Account number       | Echoed only in `agent_summary`; replaced with `<account>` in `customer_reply`. |
| Amounts / timestamps | Echoed verbatim.                                                              |
| Complaint text       | Echoed verbatim in `agent_summary`; summarised in `customer_reply`.          |

### What we never do

- We never log a full request body at INFO level.  Structured logging
  must log only `ticket_id`, `case_type`, `severity`, `department`,
  `verdict`, and `human_review_required`.
- We never put a PIN, OTP, CVV, or full PAN in `customer_reply`.
- We never put a counterparty's **name** in `customer_reply` — only the
  masked phone (`+8801•••6543`).

### What the public endpoint MUST guarantee

1. `customer_reply` is at most `MAX_REPLY_CHARS` (default 2000) chars.
2. `customer_reply` does NOT match the PIN/OTP regex.
3. The response never contains a field not declared in
   `PublicAnalyzeResponse` (Pydantic `extra="forbid"` enforces this).

`tests/test_e2e.py::TestSafety` locks all three of these contracts.

---

## Observability checklist

When the live demo starts, you should be able to answer "yes" to each
of these within 30 seconds:

- [ ] `/health` returns 200 from the public probe.
- [ ] `smoke_public.py` returns `10/10` from the same probe.
- [ ] `pytest tests/test_e2e.py` returns `27 passed` from the same probe.
- [ ] A `docker ps` shows the container with status `(healthy)`.
- [ ] The reverse proxy / load balancer is routing traffic to the new
      build (no stale blue/green mixing).
- [ ] A tail of the structured logs shows recent `200`s, not 5xx spikes.

---

## Sample-case walkthrough

Every fixture in `SUST_Preli_Sample_Cases.json` plus the verdict the
service returns today (verified by `smoke_public.py`):

| ID         | Case type                  | Severity | Department           | Verdict          | Matched txn | Human review |
|------------|----------------------------|----------|----------------------|------------------|-------------|--------------|
| SAMPLE-01  | `wrong_transfer`           | high     | dispute_resolution   | consistent       | TXN-9101    | **yes**      |
| SAMPLE-02  | `wrong_transfer`           | medium   | dispute_resolution   | inconsistent     | TXN-9202    | **yes**      |
| SAMPLE-03  | `payment_failed`           | high     | payments_ops         | consistent       | TXN-9301    | no           |
| SAMPLE-04  | `refund_request`           | low      | customer_support     | consistent       | TXN-9401    | no           |
| SAMPLE-05  | `phishing_or_social_eng`   | critical | fraud_risk           | insufficient_data| —           | **yes**      |
| SAMPLE-06  | `other`                    | low      | customer_support     | insufficient_data| —           | no           |
| SAMPLE-07  | `agent_cash_in_issue`      | high     | agent_operations     | consistent       | TXN-9701    | **yes**      |
| SAMPLE-08  | `wrong_transfer` (no match)| medium   | dispute_resolution   | insufficient_data| —           | no           |
| SAMPLE-09  | `merchant_settlement_delay`| medium   | merchant_operations  | consistent       | TXN-9901    | no           |
| SAMPLE-10  | `duplicate_payment`        | high     | payments_ops         | consistent       | TXN-10002   | **yes**      |

### Notes on the edge cases

- **SAMPLE-01 vs SAMPLE-02** — both are `wrong_transfer`, both have a
  matched transaction, both escalate to a human.  The difference is
  *evidence quality*: SAMPLE-01's history has zero prior transfers to
  the recipient (clean mistake → `consistent`), while SAMPLE-02's
  history shows 2+ prior transfers to the same counterparty (looks
  like a familiar recipient → `inconsistent`).  This is enforced in
  `app/verdict.py:_prior_transfer_count`.
- **SAMPLE-05** — phishing always escalates, even when there's nothing
  to match.  Severity is hard-pinned to `critical`.
- **SAMPLE-08** — wrong_transfer with **no** matched transaction.
  Severity drops to `medium` and human-review is **off** because the
  rule "wrong_transfer-with-match" requires a match.  The agent must
  still look at it, but it's not auto-escalated.
- **SAMPLE-10** — duplicate_payment where the customer only mentions
  one transaction id.  The matcher prefers the **latest** duplicate in
  the history (TXN-10002) over the older one (TXN-10001).

---

## Known limitations

| Limitation                                                                    | Mitigation                                            |
|-------------------------------------------------------------------------------|-------------------------------------------------------|
| Heuristic keyword matching is brittle in free-form Bengali / mixed-language tickets. | Plan: add a fine-tuned NER model in v2.            |
| No persistence — every call recomputes from scratch.                           | Pipeline is < 5 ms; acceptable for hackathon scale.   |
| Single-language replies per ticket.                                            | Bilingual templates are stored but the picker uses the `language` field verbatim. |
| No retry / circuit breaker on upstream wallet-system calls.                    | Pipeline has no upstream calls today (in-memory fixture). |
| `human_review_required` is binary.                                            | v2: add `priority` (P0/P1/P2) for queue ordering.    |
| Safety redaction is regex-based.                                              | Acceptable for PINs / OTPs; not for full PAN validation. |
| Container ships one uvicorn worker.                                            | Scale horizontally (`docker compose up --scale qsi=N`). |

---

## Rollback / disaster recovery

### Rollback to the previous build

```bash
# 1. Stop the current container
docker compose down qsi

# 2. Re-tag the previous image
docker tag queuestorm-investigator:previous queuestorm-investigator:latest

# 3. Bring it back up
docker compose up -d qsi

# 4. Verify
curl --fail --silent http://qsi.internal/health
```

### Full re-deploy from scratch

```bash
git pull                # or unzip the new build
docker build -t queuestorm-investigator:latest .
docker compose up -d --force-recreate qsi
..\.venv\Scripts\python.exe smoke_public.py
..\.venv\Scripts\python.exe -m pytest tests/test_e2e.py -v
```

### Data loss

The service is stateless — there is **no data to lose**.  The sample
pack is bundled with the README; the live transaction history is
passed in by the caller.

---

## Contact

| Role               | Escalation channel               |
|--------------------|----------------------------------|
| Demo-day on-call   | see hackathon Slack `#oncall`    |
| Service owner      | SUST Codex Community Hackathon team |
| Security / PII     | open a `P0` ticket in the hackathon tracker |