"""Pydantic v2 request / response models.

These are the only models the rest of the codebase relies on. They mirror
exactly the schema in §7 of the problem statement, so anything that diverges
will fail the test harness.

We deliberately keep validators strict on enum values, permissive on free
text (extra / unknown fields are dropped on the way in).
"""

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------------------
# Enumerations (Problem Statement §7)
# ---------------------------------------------------------------------------
CaseType = Literal[
    "wrong_transfer",
    "payment_failed",
    "refund_request",
    "duplicate_payment",
    "merchant_settlement_delay",
    "agent_cash_in_issue",
    "phishing_or_social_engineering",
    "other",
]

Department = Literal[
    "dispute_resolution",
    "payments_ops",
    "merchant_operations",
    "agent_operations",
    "fraud_risk",
    "customer_support",
]

Severity = Literal["low", "medium", "high", "critical"]

Verdict = Literal["consistent", "inconsistent", "insufficient_data"]

EvidenceConfidence = Literal["low", "medium", "high"]


# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------
class Metadata(BaseModel):
    """Free-form ticket metadata. Every field is optional so older senders
    still work."""
    model_config = ConfigDict(extra="ignore")

    channel: Optional[str] = None
    language: Optional[str] = None
    customer_id: Optional[str] = None
    submitted_at: Optional[str] = None
    priority: Optional[str] = None
    ticket_age_hours: Optional[float] = None


class TransactionHistoryEntry(BaseModel):
    """One row from the customer's transaction history."""
    model_config = ConfigDict(extra="ignore")

    txn_id: str = Field(..., description="Stable transaction id (e.g. TXN-ABC123).")
    timestamp: Optional[str] = Field(
        None, description="ISO 8601 timestamp when available."
    )
    amount: float = Field(..., ge=0)
    direction: Literal["credit", "debit"] = Field(...)
    counterparty: str = Field(
        ..., description="Phone, name, or wallet id of the other side."
    )
    type: Optional[str] = Field(
        None,
        description=(
            "Transaction type tag like 'send_money', 'payment', 'merchant_pay', "
            "'cash_in', 'refund'. Free-form for now."
        ),
    )
    status: Literal["success", "failed", "pending", "reversed"] = Field(...)
    channel: Optional[str] = None

    @field_validator("amount")
    @classmethod
    def _amount_round(cls, v: float) -> float:
        # Many senders transmit float noise like 5000.0000001 — round to 2dp.
        return round(float(v), 2)


class Ticket(BaseModel):
    """The incoming complaint."""
    model_config = ConfigDict(extra="ignore")

    ticket_id: str = Field(...)
    text: str = Field(..., min_length=1)
    language: Optional[str] = None
    metadata: Optional[Metadata] = None


class AnalyzeRequest(BaseModel):
    """Top-level request body for `POST /analyze-ticket`."""
    model_config = ConfigDict(extra="ignore")

    ticket: Ticket
    transaction_history: List[TransactionHistoryEntry] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Public sample-pack request shape
# ---------------------------------------------------------------------------
# The judge harness and the official sample cases POST a flatter payload with
# snake_case transaction fields and top-level language/channel metadata. This
# shape exists so we can accept BOTH the public sample-pack format AND the
# internal `AnalyzeRequest` format with a single endpoint.
class PublicTransactionEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    transaction_id: str = Field(...)
    timestamp: Optional[str] = None
    type: Optional[str] = None
    amount: float = Field(..., ge=0)
    counterparty: str = Field(...)
    status: Literal["completed", "failed", "pending", "reversed"] = Field(...)
    channel: Optional[str] = None


class PublicAnalyzeRequest(BaseModel):
    """The payload shape used in SUST_Preli_Sample_Cases.json and the judge harness."""
    model_config = ConfigDict(extra="ignore")

    ticket_id: str
    complaint: str = Field(..., min_length=1)
    language: Optional[str] = None
    channel: Optional[str] = None
    user_type: Optional[str] = None
    campaign_context: Optional[str] = None
    transaction_history: List[PublicTransactionEntry] = Field(default_factory=list)
    metadata: Optional[Metadata] = None

    def to_internal(self) -> AnalyzeRequest:
        """Adapt to the internal ``AnalyzeRequest`` shape used by the pipeline."""

        def _infer_direction(t: "PublicTransactionEntry") -> str:
            """Best-effort direction inference from public status + type.

            The public schema does not expose ``direction``, so we infer it so
            that verdict.py can disambiguate inbound vs outbound money flow.
            """
            ttype = (t.type or "").lower()
            if ttype in ("settlement", "merchant_pay", "cash_in", "refund", "credit"):
                return "credit"
            # status `reversed` is a credit back to the customer
            if t.status == "reversed":
                return "credit"
            return "debit"

        internal_txns = [
            TransactionHistoryEntry(
                txn_id=t.transaction_id,
                timestamp=t.timestamp,
                amount=t.amount,
                direction=_infer_direction(t),
                counterparty=t.counterparty,
                type=t.type,
                status=(
                    "success" if t.status == "completed"
                    else t.status  # failed/pending/reversed pass through
                ),
            )
            for t in self.transaction_history
        ]
        meta = Metadata(
            channel=self.channel,
            language=self.language,
            customer_id=(self.metadata.customer_id if self.metadata else None),
        )
        return AnalyzeRequest(
            ticket=Ticket(
                ticket_id=self.ticket_id,
                text=self.complaint,
                language=self.language,
                metadata=meta,
            ),
            transaction_history=internal_txns,
        )


# ---------------------------------------------------------------------------
# Response
# ---------------------------------------------------------------------------
class AnalyzeResponse(BaseModel):
    """Top-level response body. Field names mirror the rubric exactly."""
    model_config = ConfigDict(extra="forbid")

    ticket_id: str
    case_type: CaseType
    severity: Severity
    department: Department
    matched_transaction_id: Optional[str] = None
    transaction_match_confidence: EvidenceConfidence
    verdict: Verdict
    evidence_reasoning: str
    recommended_next_action: str
    agent_summary: str
    customer_reply: str
    safety_flags: List[str] = Field(default_factory=list)

    @field_validator("evidence_reasoning", "recommended_next_action",
                     "agent_summary", "customer_reply")
    @classmethod
    def _strip_blanks(cls, v: str) -> str:
        # Ensure no leading/trailing whitespace sneaks through, but keep the
        # newline inside multiline strings.
        return v.strip()


# ---------------------------------------------------------------------------
# Health endpoint payload
# ---------------------------------------------------------------------------
class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: str = "queuestorm-investigator"
    version: str = "0.1.0"
    rules_loaded: int = 0
    timestamp: str = Field(default_factory=lambda: datetime.utcnow().isoformat())


# ---------------------------------------------------------------------------
# Public sample-pack response shape
# ---------------------------------------------------------------------------
# Mirror of the public sample-pack output. The ``evidence_verdict`` vocabulary
# happens to be identical to our internal ``Verdict`` enum (``consistent`` /
# ``inconsistent`` / ``insufficient_data``), so no value remapping is needed.
# We still define it as its own alias for schema clarity and forward-compat.
EvidenceVerdict = Verdict  # = Literal["consistent", "inconsistent", "insufficient_data"]


class PublicAnalyzeResponse(BaseModel):
    """Response shape expected by the judge harness / sample fixtures.

    The public ``evidence_verdict`` vocabulary is identical to our internal
    ``Verdict`` enum (``consistent`` / ``inconsistent`` / ``insufficient_data``),
    so no value remapping is required. ``confidence`` is a normalised
    ``[0.0, 1.0]`` float rather than the internal low/medium/high bucket.
    """
    model_config = ConfigDict(extra="ignore")

    case_id: str
    relevant_transaction_id: Optional[str] = None
    evidence_verdict: EvidenceVerdict
    case_type: Optional[CaseType] = None
    severity: Optional[Severity] = None
    department: Optional[Department] = None
    agent_summary: Optional[str] = None
    recommended_next_action: Optional[str] = None
    customer_reply: Optional[str] = None
    human_review_required: bool = False
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    reason_codes: List[str] = Field(default_factory=list)


__all__ = [
    "CaseType", "Department", "Severity", "Verdict", "EvidenceConfidence",
    "EvidenceVerdict", "Metadata", "TransactionHistoryEntry", "Ticket",
    "AnalyzeRequest", "AnalyzeResponse", "HealthResponse",
    "PublicTransactionEntry", "PublicAnalyzeRequest", "PublicAnalyzeResponse",
]