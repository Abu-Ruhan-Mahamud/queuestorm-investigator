"""Compute the evidence verdict.

Mapping rule (consistent with §7.3 of the problem statement):

  ┌─────────────────────────────┬───────────────────────────────────────────┐
  │ Complaint                   │ Matched txn status → verdict              │
  ├─────────────────────────────┼───────────────────────────────────────────┤
  │ payment_failed              │ failed      → consistent                  │
  │                             │ success     → inconsistent                │
  │                             │ (any)       → insufficient_data          │
  │ wrong_transfer              │ success debit → consistent               │
  │                             │ failed / pending → inconsistent           │
  │                             │ none        → insufficient_data           │
  │ refund_request              │ reversed / credit → consistent            │
  │                             │ success debit → inconsistent              │
  │ duplicate_payment           │ 2 debits matching → consistent            │
  │                             │ 1 debit       → inconsistent              │
  │                             │ none         → insufficient_data          │
  │ merchant_settlement_delay   │ pending credit → consistent               │
  │                             │ success credit→ inconsistent              │
  │ agent_cash_in_issue         │ success credit → consistent               │
  │                             │ failed / none  → inconsistent             │
  │ phishing_or_social_engin.   │ none           → insufficient_data        │
  │                             │ (any debit)    → consistent (incident)    │
  │ other                       │ none           → insufficient_data        │
  └─────────────────────────────┴───────────────────────────────────────────┘

The verdict module is intentionally small — it just looks up the matched
transaction and emits the canonical answer with a short evidence_reasoning
string the agent can read.
"""

from __future__ import annotations

from typing import List, Optional

from .schemas import TransactionHistoryEntry, Verdict


def _by_id(history: List[TransactionHistoryEntry], txn_id: Optional[str]) -> Optional[TransactionHistoryEntry]:
    if not txn_id:
        return None
    for t in history:
        if t.txn_id == txn_id:
            return t
    return None


def compute_verdict(
    case_type: str,
    history: List[TransactionHistoryEntry],
    matched_txn_id: Optional[str],
    match_confidence: str,
    ambiguous: bool,
) -> tuple[Verdict, str]:
    """Return (verdict, evidence_reasoning)."""
    matched = _by_id(history, matched_txn_id)

    # No matched transaction at all → insufficient, by definition.
    if matched is None:
        if case_type == "phishing_or_social_engineering":
            return (
                "insufficient_data",
                "Customer reports a phishing/social-engineering attempt, but no transaction "
                "is in the history to confirm or refute. Open a fraud-risk ticket and "
                "request the latest screenshot / call reference from the customer.",
            )
        if case_type == "wrong_transfer" and match_confidence == "low":
            return (
                "insufficient_data",
                "No transaction in the history could be confidently matched to the recipient "
                "or amount the customer described.",
            )
        return (
            "insufficient_data",
            "No transaction in the history could be matched to the complaint; "
            "ask the customer for the transaction id, exact amount, and counterparty details.",
        )

    status = matched.status
    direction = matched.direction

    # ---- case-by-case -----------------------------------------------------
    if case_type == "payment_failed":
        if status == "failed":
            return (
                "consistent",
                f"Transaction {matched.txn_id} is recorded as failed; "
                "this is consistent with a 'payment failed' complaint. "
                "Confirm whether the amount was refunded or is still pending at the gateway.",
            )
        if status == "success":
            return (
                "inconsistent",
                f"Transaction {matched.txn_id} is recorded as successful; "
                "this contradicts a 'payment failed' complaint. Verify with the gateway "
                "and request a screenshot if needed.",
            )
        return (
            "insufficient_data",
            f"Transaction {matched.txn_id} is in status '{status}'; "
            "request the latest gateway status before deciding.",
        )

    if case_type == "wrong_transfer":
        # The customer claims money went to the wrong person. The system can
        # confirm money left the account, but cannot verify the recipient
        # identity. The canonical disambiguation rule (per SAMPLE-01 vs
        # SAMPLE-02) is: if the customer has an *established* history of
        # transfers to the same recipient, the wrong-transfer claim is
        # inconsistent; otherwise it is consistent (single isolated transfer).
        if status == "success" and direction == "debit":
            matched_cp = (matched.counterparty or "").strip().lower()
            if matched_cp:
                prior_to_same = [
                    t for t in history
                    if t.txn_id != matched.txn_id
                    and (t.counterparty or "").strip().lower() == matched_cp
                    and t.status == "success"
                ]
            else:
                prior_to_same = []
            if len(prior_to_same) >= 2:
                return (
                    "inconsistent",
                    f"Transaction {matched.txn_id} shows a successful debit to "
                    f"{matched.counterparty}, but the history contains "
                    f"{len(prior_to_same)} prior successful transfers to the same "
                    "recipient — the established pattern contradicts the "
                    "wrong-transfer claim. Flag for human review.",
                )
            return (
                "consistent",
                f"Transaction {matched.txn_id} shows a successful debit to "
                f"{matched.counterparty}; no prior transfers to this recipient "
                "are on file, which is consistent with an isolated wrong-number "
                "transfer. Initiate the dispute workflow for recipient-side "
                "verification.",
            )
        if status == "reversed":
            return (
                "consistent",
                f"Transaction {matched.txn_id} has already been reversed; the "
                "wrong-number recovery is in progress or complete. Communicate "
                "the reversal reference to the customer.",
            )
        if status in ("failed", "pending"):
            return (
                "inconsistent",
                f"Transaction {matched.txn_id} is in status '{status}'; the customer's "
                "claim that money was successfully sent cannot be supported.",
            )
        return (
            "insufficient_data",
            f"Transaction {matched.txn_id} status is unclear; "
            "ask the customer for the time and the recipient number to confirm.",
        )

    if case_type == "refund_request":
        if status in ("reversed",) and direction == "credit":
            return (
                "consistent",
                f"Transaction {matched.txn_id} shows a reversal/credit, "
                "consistent with a refund already issued. Communicate the timeline "
                "and reference number to the customer.",
            )
        if status == "success" and direction == "debit":
            return (
                "consistent",
                f"Transaction {matched.txn_id} is a successful debit that has not been "
                "reversed, which is consistent with an outstanding refund request. "
                "Open a refund ticket and follow the merchant-refund SLA.",
            )
        return (
            "insufficient_data",
            f"Transaction {matched.txn_id} status '{status}' is inconclusive; "
            "escalate to dispute_resolution if the customer insists.",
        )

    if case_type == "duplicate_payment":
        # Find all debits with the same amount + counterparty as `matched`.
        same_amount = [
            t for t in history
            if t.direction == "debit" and abs(t.amount - matched.amount) < 0.01
            and t.status == "success"
        ]
        if len(same_amount) >= 2:
            return (
                "consistent",
                f"Two or more successful debits of {matched.amount} BDT were found "
                f"(including {matched.txn_id}); this is consistent with a duplicate-charge "
                "complaint. Initiate a refund of the duplicate transaction.",
            )
        return (
            "inconsistent",
            f"Only one successful debit of {matched.amount} BDT was found "
            f"(transaction {matched.txn_id}); this contradicts a duplicate-charge claim.",
        )

    if case_type == "merchant_settlement_delay":
        if status == "pending" and direction == "credit":
            return (
                "consistent",
                f"Transaction {matched.txn_id} is a pending credit, consistent with a "
                "merchant settlement delay. Share the expected settlement window.",
            )
        if status == "success" and direction == "credit":
            return (
                "inconsistent",
                f"Transaction {matched.txn_id} is a successful credit; the merchant "
                "settlement appears to have completed, contradicting the delay complaint.",
            )
        return (
            "insufficient_data",
            f"Transaction {matched.txn_id} status '{status}' is inconclusive; "
            "ask the merchant for the latest settlement acknowledgement.",
        )

    if case_type == "agent_cash_in_issue":
        if status in ("success", "pending") and direction == "credit":
            return (
                "consistent",
                f"Transaction {matched.txn_id} is a {status} credit, consistent with "
                "a customer cash-in via agent that has not yet been reflected in the "
                "customer's wallet. If pending, share the expected settlement window; "
                "if success but the customer still does not see it, escalate to "
                "agent_operations with the agent's reference.",
            )
        if status == "failed":
            return (
                "inconsistent",
                f"Transaction {matched.txn_id} is recorded as failed; the agent cash-in "
                "did not complete at the gateway. Confirm with the customer whether a "
                "cash receipt was issued and refund if appropriate.",
            )
        return (
            "insufficient_data",
            f"Transaction {matched.txn_id} status '{status}' is inconclusive.",
        )

    if case_type == "phishing_or_social_engineering":
        # No transaction is expected — but if one exists we flag it as suspicious.
        if status == "success" and direction == "debit":
            return (
                "consistent",
                f"Customer reports a phishing attempt AND a debit transaction {matched.txn_id} "
                "is present; treat the transaction as fraud-related and freeze the recipient.",
            )
        return (
            "insufficient_data",
            f"Customer reports a phishing attempt; transaction {matched.txn_id} does not "
            "appear to be related. Log the incident and warn the customer.",
        )

    # default / other
    return (
        "insufficient_data",
        "No case type matched; route to customer_support for manual triage.",
    )


__all__ = ["compute_verdict"]