# QueueStorm Investigator

A FastAPI micro-service that triages mobile-wallet support tickets.  Given a
free-text complaint and the customer's transaction history, it returns a
structured case envelope: case type, severity, routing department, matched
transaction, evidence verdict, recommended next action, an agent summary,
and a customer-safe reply (PINs and OTPs are stripped before the response
leaves the server).

The service powers the **SUST Codex Community Hackathon** preliminary track.

---

## Table of contents

1. [Endpoints](#endpoints)
2. [Quick start](#quick-start)
3. [Sample I/O](#sample-io)
4. [Project layout](#project-layout)
5. [Running the test suite](#running-the-test-suite)
6. [Deployment](#deployment)
7. [Configuration](#configuration)
8. [Operational guide](#operational-guide)

---

## Endpoints

| Method | Path                | Purpose                                              |
|--------|---------------------|------------------------------------------------------|
| `GET`  | `/health`           | Liveness probe — returns `{"status":"ok",...}`       |
| `POST` | `/analyze-ticket`   | Full internal envelope (operator console)            |
| `POST` | `/analyze-public`   | Public envelope — what the judge harness calls       |

OpenAPI / Swagger UI is auto-served at `/docs` and the raw schema at
`/openapi.json`.

### `POST /analyze-public`

The public endpoint is the one the official judge harness exercises.  It
accepts the customer's ticket payload (no internal fields), runs the full
investigation pipeline, and returns a **redacted** envelope that is safe
to log and safe to display.

```jsonc
// REQUEST
{
  "ticket_id": "TKT-001",
  "complaint": "I sent 5000 taka to a wrong number around 2pm today. ...",
  "language": "en",
  "channel": "in_app_chat",
  "user_type": "customer",
  "campaign_context": "boishakh_bonanza_day_1",
  "transaction_history": [
    {
      "transaction_id": "TXN-9101",
      "timestamp": "2026-04-14T14:08:22Z",
      "type": "transfer",
      "amount": 5000,
      "counterparty": "+8801719876543",
      "status": "completed"
    }
  ]
}

// RESPONSE 200
{
  "case_id": "TKT-001",
  "case_type": "wrong_transfer",
  "severity": "high",
  "department": "dispute_resolution",
  "relevant_transaction_id": "TXN-9101",
  "evidence_verdict": "consistent",
  "human_review_required": true,
  "confidence": 0.92,
  "reason_codes": ["wrong_transfer_with_match"],
  "agent_summary": "Customer reports sending 5000 BDT via TXN-9101 to +8801719876543, which they now believe was the wrong recipient. Recipient is unresponsive.",
  "recommended_next_action": "Verify TXN-9101 details with the customer and initiate the wrong-transfer dispute workflow per policy.",
  "customer_reply": "We have noted your concern about transaction TXN-9101. Please do not share your PIN or OTP with anyone. Our team will contact you shortly."
}
```

### `POST /analyze-ticket`

The internal endpoint mirrors `/analyze-public` but returns the **full**
operator envelope (unredacted agent reasoning, transaction match
confidence, safety flags, etc.) — intended for the support console, not
the customer-facing channel.

---

## Quick start

```bash
# 1. Clone / unzip the project
cd queuestorm-investigator

# 2. Create a virtualenv (or reuse the repo-root .venv)
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies
pip install -r requirements.txt

# 4. Run the smoke harness (10/10 expected)
.\.venv\Scripts\python.exe smoke_public.py

# 5. Start the API
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
# Open http://127.0.0.1:8000/docs
```

> **Tip:** the test runner uses a venv one level up
> (`..\.venv\Scripts\python.exe`); activate that one if `pytest` is not on
> PATH inside the project.

---

## Sample I/O

The repo ships with `../SUST_Preli_Sample_Cases.json` — 10 hand-curated
cases covering each of the supported case types (`wrong_transfer`,
`duplicate_latest`, `agent_fraud`, `phishing`, `refund`, `other`).

```bash
# Hit the API with the first case via curl
curl -s http://127.0.0.1:8000/analyze-public \
     -H 'Content-Type: application/json' \
     -d @- <<'JSON'
{
  "ticket_id": "TKT-001",
  "complaint": "I sent 5000 taka to a wrong number around 2pm today. The number was supposed to be 01712345678 but I think I typed it wrong. The person isn't responding to my call. Please help me get my money back.",
  "language": "en",
  "channel": "in_app_chat",
  "user_type": "customer",
  "campaign_context": "boishakh_bonanza_day_1",
  "transaction_history": [
    {"transaction_id":"TXN-9101","timestamp":"2026-04-14T14:08:22Z","type":"transfer","amount":5000,"counterparty":"+8801719876543","status":"completed"}
  ]
}
JSON
```

You should see the JSON response shown in the endpoint section above.

---

## Project layout

```
queuestorm-investigator/
├── app/
│   ├── __init__.py
│   ├── main.py          # FastAPI app, /health, /analyze-ticket, /analyze-public
│   ├── schemas.py       # Pydantic v2 models + public↔internal adapter
│   ├── keywords.py      # multilingual keyword maps, phone/amount/txn extractors
│   ├── classifier.py    # case-specific severity overrides
│   ├── matcher.py       # transaction matching + duplicate-latest swap
│   ├── verdict.py       # evidence verdict + human_review policy
│   ├── safety.py        # sanitize_reply (PIN/OTP redaction, length cap)
│   └── replies.py       # bilingual (en/bn) reply templates
├── tests/
│   └── test_e2e.py      # pytest suite — 27 cases, all green
├── smoke_public.py      # standalone 10-case smoke driver
├── requirements.txt
├── Dockerfile
├── .dockerignore
├── docker-compose.yml
├── .env.example
├── README.md            # this file
└── RUNBOOK.md           # operations / troubleshooting / safety rubric
```

---

## Running the test suite

```bash
# from the project root, with the repo-root venv active
..\.venv\Scripts\python.exe -m pytest tests/test_e2e.py -v
```

Expected result: **27 passed in < 1 s** — 1 health, 3 public-endpoint,
2 internal-endpoint, 4 validation, 2 safety, plus a 10-case parametrised
round-trip that re-runs the public endpoint against every sample fixture
and compares the six key fields against the expected output.

The suite is hermetic: no external services, no DB, no network.  The
sample-pack fixture is loaded once per session and skipped cleanly if
`../SUST_Preli_Sample_Cases.json` is missing.

---

## Deployment

### Container image

```bash
docker build -t queuestorm-investigator:latest .
docker run --rm -p 8000:8000 --name qsi queuestorm-investigator:latest
# verify
curl http://127.0.0.1:8000/health
```

The image is based on `python:3.12-slim`, runs as a non-root user
(`app`), exposes port 8000, and has a built-in `HEALTHCHECK` that pings
`/health` every 30 s.

### docker compose (one-liner)

```bash
docker compose up --build
# open  http://127.0.0.1:8000/docs
# probe curl http://127.0.0.1:8000/health
docker compose down
```

`docker-compose.yml` ships with a healthcheck, a 1 vCPU / 512 MB resource
ceiling, `no-new-privileges`, and an in-memory `/tmp` tmpfs.  Set
`CORS_ALLOW_ORIGINS` in `.env` (see `.env.example`) before exposing
the service to a public origin.

### Behind a reverse proxy

The default `CMD` already enables `--proxy-headers` and
`--forwarded-allow-ips=*`, so the service will pick up the real client
IP from `X-Forwarded-For` when fronted by nginx / ALB / Cloud Run.  In
production, narrow `forwarded-allow-ips` to your proxy CIDR.

### Scaling

The pipeline is CPU-bound and short-lived (single-digit milliseconds per
case).  Prefer **horizontal** scale (more containers) over more workers
per container.  Start with `WEB_CONCURRENCY=1` per pod, then scale:

```bash
docker compose up -d --scale qsi=3
```

---

## Configuration

All runtime knobs are documented in `.env.example`.  The current build
does not read env vars at startup, but they are reserved for the
follow-up enhancements (structured logging, OTel, strict PIN policy).

| Var                       | Default | Meaning                                            |
|---------------------------|---------|----------------------------------------------------|
| `HOST`                    | `0.0.0.0` | uvicorn bind host                                |
| `PORT`                    | `8000`  | uvicorn bind port                                  |
| `WEB_CONCURRENCY`         | `1`     | uvicorn workers per container                      |
| `LOG_LEVEL`               | `info`  | uvicorn log level                                  |
| `MAX_REPLY_CHARS`         | `2000`  | truncation ceiling for customer replies            |
| `STRICT_PIN_REDACTION`    | `true`  | refuse to echo anything resembling a PIN/OTP       |
| `CORS_ALLOW_ORIGINS`      | `*`     | comma-separated origins (or `*` for local dev)     |

---

## Operational guide

See [`RUNBOOK.md`](./RUNBOOK.md) for:

- Day-2 troubleshooting (false positives, missing transactions, locale
  fallbacks)
- Observability checklist
- Safety rubric (what we strip, what we never log)
- Walkthrough of all 10 sample cases
- Known limitations and follow-up work

---

## License

Internal — SUST Codex Community Hackathon submission.  Not for
production banking use without a formal security review.