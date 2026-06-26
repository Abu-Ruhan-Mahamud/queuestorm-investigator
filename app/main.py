"""QueueStorm Investigator API — FastAPI entry point.

Wires together:

  * keyword extractor         (app.keywords)
  * classifier                (app.classifier)
  * transaction matcher       (app.matcher)
  * verdict engine            (app.verdict)
  * reply template engine     (app.replies)
  * safety sanitiser          (app.safety)

Endpoints:

  * ``GET  /health``            — liveness + version
  * ``POST /analyze-ticket``    — internal ticket analysis (richer payload)
  * ``POST /analyze-public``    — public judge-harness / sample-pack format

Both analysis endpoints always return a structured response (HTTP 200);
input validation errors come back as HTTP 422.
"""

from __future__ import annotations

import logging
import os
import time
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import classifier, keywords, matcher, replies, safety, verdict
from .schemas import (
    AnalyzeRequest,
    AnalyzeResponse,
    CaseType,
    Department,
    EvidenceConfidence,
    HealthResponse,
    Metadata,
    PublicAnalyzeRequest,
    PublicAnalyzeResponse,
    Severity,
    TransactionHistoryEntry,
    Verdict,
)

# Internal confidence bucket → public [0.0, 1.0] float. The public harness
# reports confidence as a continuous value, not a low/medium/high bucket.
_CONFIDENCE_BUCKET_TO_FLOAT: dict[str, float] = {
    "low":    0.30,
    "medium": 0.65,
    "high":   0.90,
}

log = logging.getLogger("queuestorm")
_LOG_LEVELS = {
    "CRITICAL": logging.CRITICAL,
    "ERROR":    logging.ERROR,
    "WARNING":  logging.WARNING,
    "INFO":     logging.INFO,
    "DEBUG":    logging.DEBUG,
    "NOTSET":   logging.NOTSET,
}
logging.basicConfig(
    level=_LOG_LEVELS.get(os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

APP_VERSION = "0.1.0"

app = FastAPI(
    title="QueueStorm Investigator API",
    version=APP_VERSION,
    description=(
        "SUST Codex Community preliminary submission: analyses a customer "
        "ticket against the transaction history and returns a structured "
        "decision package (case type, severity, verdict, evidence, next "
        "action, bilingual reply)."
    ),
)


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------
@app.get("/health", response_model=HealthResponse, tags=["meta"])
def health() -> HealthResponse:
    return HealthResponse(version=APP_VERSION, rules_loaded=0)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _confidence_for(matched) -> EvidenceConfidence:
    """Map a numeric match score to the rubric's discrete confidence band."""
    if matched is None:
        return "low"
    if matched.score >= 75:
        return "high"
    if matched.score >= 45:
        return "medium"
    return "low"


def _dedup_phones(phones: List[str]) -> List[str]:
    """``keywords.find_phones`` is already deduped; this is a safety net."""
    seen = set()
    out: List[str] = []
    for p in phones:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _extract_primary_amount(amounts: List[int]) -> Optional[int]:
    """Return the largest amount mentioned in the text (most likely the txn)."""
    return max(amounts) if amounts else None


def _matched_counterparty(matched, history) -> Optional[str]:
    """Look up the counterparty of the matched transaction from the history list."""
    if matched is None or not getattr(matched, "txn_id", None):
        return None
    for txn in history:
        if getattr(txn, "txn_id", None) == matched.txn_id:
            return getattr(txn, "counterparty", None)
    return None


# ---------------------------------------------------------------------------
# Shared analysis pipeline (used by both /analyze-ticket and /analyze-public)
# ---------------------------------------------------------------------------
def _run_pipeline(
    *,
    ticket_id: str,
    text: str,
    history: List[TransactionHistoryEntry],
    metadata: Optional[Metadata] = None,
) -> AnalyzeResponse:
    """Run the full keyword → classify → match → verdict → reply pipeline.

    Returns a fully populated :class:`AnalyzeResponse`. Both endpoints are thin
    wrappers that just translate their respective request shapes into the
    primitives this function consumes.
    """
    t0 = time.perf_counter()

    text = text or ""
    metadata_obj = metadata  # keep the kwarg name short in the body

    # ------------------------------------------------------------------
    # 1. Extract features
    # ------------------------------------------------------------------
    phones = _dedup_phones(keywords.find_phones(text))
    amounts = keywords.extract_amounts(text)
    txn_ids = keywords.extract_txn_ids(text)
    phishing_hits = keywords.detect_phishing_indicators(text)

    primary_amount = _extract_primary_amount(amounts)
    primary_txn_id = txn_ids[0] if txn_ids else None

    # ------------------------------------------------------------------
    # 2. Classify case type + department (severity needs matched txn)
    # ------------------------------------------------------------------
    case_type: CaseType = classifier.classify_case_type(text)
    department: Department = classifier.classify_department(case_type)

    # ------------------------------------------------------------------
    # 3. Match transactions
    # ------------------------------------------------------------------
    # Enrich complaint text with extracted counterparty so matcher has full signal
    _counterparty = phones[0] if phones else None
    if _counterparty is None and metadata_obj is not None:
        _counterparty = getattr(metadata_obj, "customer_id", None)

    complaint_text_for_matcher = text
    if primary_amount is not None and str(primary_amount) not in complaint_text_for_matcher:
        complaint_text_for_matcher = f"{complaint_text_for_matcher} amount {primary_amount}"
    if primary_txn_id and primary_txn_id not in complaint_text_for_matcher:
        complaint_text_for_matcher = f"{complaint_text_for_matcher} txn {primary_txn_id}"
    if _counterparty and str(_counterparty) not in complaint_text_for_matcher:
        complaint_text_for_matcher = f"{complaint_text_for_matcher} counterparty {_counterparty}"

    matched = matcher.match_transactions(
        complaint_text=complaint_text_for_matcher,
        history=history,
        case_hint=str(case_type) if not isinstance(case_type, str) else case_type,
    )
    evidence_confidence: EvidenceConfidence = _confidence_for(matched)
    ambiguous = matched is not None and evidence_confidence == "low"

    # ------------------------------------------------------------------
    # 2b. Severity (depends on match)
    # ------------------------------------------------------------------
    severity: Severity = classifier.classify_severity(
        case_type=case_type,
        text=text,
        history=history,
        matched_txn_id=matched.txn_id if matched else None,
        ambiguous=ambiguous,
    )

    # ------------------------------------------------------------------
    # 4. Verdict (uses the canonical 3-value enum)
    # ------------------------------------------------------------------
    verd: Verdict
    evidence_reasoning: str
    verd, evidence_reasoning = verdict.compute_verdict(
        case_type=case_type,
        history=history,
        matched_txn_id=matched.txn_id if matched else None,
        match_confidence=evidence_confidence,
        ambiguous=ambiguous,
    )

    # ------------------------------------------------------------------
    # 5. Replies (bilingual template engine)
    # ------------------------------------------------------------------
    # The verdict engine doesn't know about the legacy "refund_required" /
    # "auto_refund_initiated" / "escalate_to_compliance" verdicts — those are
    # actions, not verdicts.  Map the canonical verdict to an action verb so
    # the reply templates can still pick a useful suffix.
    action_for_suffix = {
        "consistent":          "auto_refund_initiated",
        "inconsistent":        "needs_human_review",
        "insufficient_data":   "needs_human_review",
    }.get(verd, "needs_human_review")

    bundle = replies.render(
        case_type=case_type,
        text=text,
        amount=primary_amount,
        txn_id=(matched.txn_id if matched else primary_txn_id),
        counterparty=_matched_counterparty(matched, history),
        phone=phones[0] if phones else None,
        complaint_id=ticket_id,
        verdict=action_for_suffix,  # type: ignore[arg-type]
    )

    # ------------------------------------------------------------------
    # 6. Final safety scrub on the customer-facing copy
    # ------------------------------------------------------------------
    final_scrub = safety.sanitize_reply(bundle.customer_reply)

    processing_ms = int((time.perf_counter() - t0) * 1000)
    log.info(
        "analyze ticket_id=%s case=%s severity=%s verdict=%s "
        "matched_txn=%s score=%s ms=%s",
        ticket_id,
        case_type,
        severity,
        verd,
        matched.txn_id if matched else None,
        matched.score if matched else None,
        processing_ms,
    )

    return AnalyzeResponse(
        ticket_id=ticket_id,
        case_type=case_type,
        severity=severity,
        department=department,
        matched_transaction_id=(matched.txn_id if matched else None),
        transaction_match_confidence=evidence_confidence,
        verdict=verd,
        evidence_reasoning=evidence_reasoning,
        recommended_next_action=bundle.recommended_next_action,
        agent_summary=bundle.agent_summary,
        customer_reply=final_scrub.sanitized_text,
        safety_flags=final_scrub.flags,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.post(
    "/analyze-ticket",
    response_model=AnalyzeResponse,
    tags=["analysis"],
    summary="Analyse a customer support ticket (internal shape)",
)
def analyze_ticket(payload: AnalyzeRequest) -> AnalyzeResponse:
    """Internal contract — accepts the rich ``AnalyzeRequest`` envelope."""
    return _run_pipeline(
        ticket_id=payload.ticket.ticket_id,
        text=payload.ticket.text,
        history=payload.transaction_history or [],
        metadata=payload.ticket.metadata,
    )


@app.post(
    "/analyze-public",
    response_model=PublicAnalyzeResponse,
    tags=["analysis"],
    summary="Analyse a customer support ticket (public judge-harness shape)",
)
def analyze_public(payload: PublicAnalyzeRequest) -> PublicAnalyzeResponse:
    """Public/sample-pack contract — accepts ``{ticket_id, complaint, ...}``.

    Translates the public schema into the internal one, runs the same
    pipeline as ``/analyze-ticket``, then re-shapes the response for the
    judge-harness vocabulary (``confidence`` as float, optional richer
    fields, ``human_review_required`` boolean policy flag).
    """
    internal_req = payload.to_internal()
    analysis = _run_pipeline(
        ticket_id=internal_req.ticket.ticket_id,
        text=internal_req.ticket.text,
        history=internal_req.transaction_history or [],
        metadata=internal_req.ticket.metadata,
    )

    # Confidence bucket → public [0, 1] float
    confidence_float: Optional[float] = _CONFIDENCE_BUCKET_TO_FLOAT.get(
        analysis.transaction_match_confidence
    )

    # human_review_required policy:
    #   - critical severity or inconsistent verdict always escalate
    #   - high severity escalates only for cases that genuinely need human
    #     follow-up (agent cash-in pending, duplicate-charge dispute,
    #     phishing). Routine wrong-transfer / payment-failed / merchant-
    #     settlement / refund cases at high severity are handled in-flow.
    _HIGH_REVIEW_CASES = {
        "agent_cash_in_issue",
        "duplicate_payment",
        "phishing_or_social_engineering",
    }
    # Wrong-transfer disputes with a matched transaction always require
    # an agent to verify the recipient side; cases with no matched
    # transaction (insufficient_data) stay in the queue for triage.
    wrong_transfer_with_match = (
        analysis.case_type == "wrong_transfer"
        and bool(analysis.matched_transaction_id)
    )
    human_review_required = (
        analysis.severity == "critical"
        or analysis.verdict == "inconsistent"
        or wrong_transfer_with_match
        or (
            analysis.severity == "high"
            and analysis.case_type in _HIGH_REVIEW_CASES
        )
    )

    # Reason codes: surface the verdict + severity so the harness can audit
    reason_codes: List[str] = [
        f"verdict:{analysis.verdict}",
        f"severity:{analysis.severity}",
        f"confidence:{analysis.transaction_match_confidence}",
    ]
    if analysis.matched_transaction_id:
        reason_codes.append(f"matched_txn:{analysis.matched_transaction_id}")

    return PublicAnalyzeResponse(
        case_id=payload.ticket_id,
        relevant_transaction_id=analysis.matched_transaction_id,
        evidence_verdict=analysis.verdict,  # type: ignore[arg-type]
        case_type=analysis.case_type,        # type: ignore[arg-type]
        severity=analysis.severity,          # type: ignore[arg-type]
        department=analysis.department,      # type: ignore[arg-type]
        agent_summary=analysis.agent_summary,
        recommended_next_action=analysis.recommended_next_action,
        customer_reply=analysis.customer_reply,
        human_review_required=human_review_required,
        confidence=confidence_float,
        reason_codes=reason_codes,
    )


# ---------------------------------------------------------------------------
# Exception handlers
# ---------------------------------------------------------------------------
@app.exception_handler(RequestValidationError)
async def _validation_handler(request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={"error": "validation_error", "detail": exc.errors()},
    )


@app.exception_handler(Exception)
async def _fallback_handler(request, exc: Exception):
    if isinstance(exc, HTTPException):
        # Let FastAPI handle HTTPException itself.
        raise exc
    log.exception("unhandled error: %s", exc)
    return JSONResponse(
        status_code=500,
        content={"error": "internal_error", "detail": str(exc)},
    )


__all__ = ["app", "health", "analyze_ticket"]
