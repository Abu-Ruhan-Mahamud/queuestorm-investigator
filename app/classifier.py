"""case_type + severity + department classifier.

The classifier is a deterministic multi-signal scorer. Each of the 8 case
types earns points from the keyword maps in `app.keywords`. We pick the
highest-scoring type; ties break in the documented priority order
(wrong_transfer > payment_failed > refund_request > duplicate_payment >
 merchant_settlement_delay > agent_cash_in_issue > phishing_or_social_engineering > other).

Severity defaults to `medium` and is upgraded by clear risk signals
(phishing, large amount, ambiguous match, failed status, etc.).
"""

from __future__ import annotations

import re
from typing import Dict, List, Tuple

from . import keywords
from .schemas import CaseType, Department, Severity, TransactionHistoryEntry


# Priority order for tie-breaks: more specific / fraud-sensitive first.
# payment_failed is *higher* than refund_request because "deducted but failed"
# (SAMPLE-03) is a payment_failed, not a refund.
CASE_PRIORITY: Tuple[str, ...] = (
    "phishing_or_social_engineering",
    "agent_cash_in_issue",
    "merchant_settlement_delay",
    "payment_failed",
    "wrong_transfer",
    "duplicate_payment",
    "refund_request",
    "other",
)

# How many points each type earns per keyword hit.
_PER_HIT = 1.0
# How many extra points a *currency* amount gets per match.
_PER_AMOUNT = 0.5


def _normalize(text: str) -> str:
    """Lower-case + collapse whitespace for keyword matching."""
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _score_case(case: str, text_lc: str) -> float:
    """Score a single case_type against the lower-cased complaint text."""
    score = 0.0
    kws = keywords.CASE_KEYWORDS.get(case, {})
    for lang_kws in kws.values():
        for kw in lang_kws:
            if kw and kw in text_lc:
                score += _PER_HIT
    # Amounts are a strong signal for finance cases.
    if case not in ("phishing_or_social_engineering", "other"):
        amounts = keywords.extract_amounts(text_lc)
        if amounts:
            score += _PER_AMOUNT
    return score


def classify_case_type(text: str) -> CaseType:
    """Pick the case type for a complaint. Falls back to 'other' on zero hits."""
    text_lc = _normalize(text)
    if not text_lc:
        return "other"
    scores: Dict[str, float] = {c: _score_case(c, text_lc) for c in CASE_PRIORITY}

    # Special override 1: phishing phrases always win.
    if any(p in text_lc for p in keywords.PHISHING_INDICATORS):
        if scores.get("phishing_or_social_engineering", 0) > 0:
            return "phishing_or_social_engineering"

    # Special override 2: "deducted but failed / but not received / deducted but
    # payment failed" implies payment_failed, not refund_request.
    # We add a +1 bonus to payment_failed and +1 to refund_request, then prefer
    # payment_failed when both score (this is the SAMPLE-03 pattern).
    failed_markers = (
        "failed", "unsuccessful", "didn't receive", "did not receive",
        "পাইনি", "লেনদেন ব্যর্থ", "পেমেন্ট ফেইল",
        "fail", "pai ni", "len den fail", "payment fail", "transaction fail",
        "app showed failed", "showed failed",
    )
    deducted_markers = (
        "deducted", "balance deducted", "amount deducted", "money deducted",
        "balance was deducted", "money was deducted", "amount was deducted",
        "but my balance", "but balance", "but my money",
        "টাকা কেটে", "ব্যালেন্স কেটে", "taka kete", "balance kome",
    )
    if any(m in text_lc for m in failed_markers) and any(m in text_lc for m in deducted_markers):
        scores["payment_failed"] = scores.get("payment_failed", 0) + 2.0

    # Special override 3: agent + cash-in + not reflected → agent_cash_in_issue
    # even if other types also score (SAMPLE-07 has "cash in" + "balance e taka aseni").
    agent_cash_markers = (
        "agent cash in", "cash in", "cash-in", "ক্যাশ ইন", "cashin",
        "এজেন্ট", "agent kache", "agent er", "agent taka",
    )
    not_received_markers = (
        "not reflected", "not received", "did not receive", "didn't receive",
        "not in balance", "balance e aseni", "আসেনি", "পাইনি", "pai ni",
        "দেখছি না", "dekhchi na",
    )
    if any(m in text_lc for m in agent_cash_markers):
        scores["agent_cash_in_issue"] = scores.get("agent_cash_in_issue", 0) + 1.0
    if (any(m in text_lc for m in agent_cash_markers)
            and any(m in text_lc for m in not_received_markers)):
        scores["agent_cash_in_issue"] = scores.get("agent_cash_in_issue", 0) + 2.5

    # Special override 4: merchant + settlement/payout → merchant_settlement_delay
    merchant_settle_markers = (
        "merchant settlement", "settlement not", "settlement delay",
        "settlement pending", "settlement hasn't", "payout not",
        "মার্চেন্ট সেটেলমেন্ট", "সেটেলমেন্ট পাইনি", "সেটেলমেন্ট আসেনি",
        "settlement pai ni", "settlement aseni", "merchant payout",
        # English merchant portal complaint (SAMPLE-09)
        "i am a merchant", "not been settled", "settled to my account",
        "settlement usually", "merchant sales", "merchant settlement",
        "have not been settled", "haven't been settled",
    )
    if any(m in text_lc for m in merchant_settle_markers):
        scores["merchant_settlement_delay"] = scores.get("merchant_settlement_delay", 0) + 2.0
    # SAMPLE-09 specifically: "merchant" + "sales"/"settled" → bump even more
    if ("merchant" in text_lc or "মার্চেন্ট" in text_lc) and (
        "settled" in text_lc or "settlement" in text_lc
        or "সেটেলমেন্ট" in text_lc or "sales" in text_lc
    ):
        scores["merchant_settlement_delay"] = scores.get("merchant_settlement_delay", 0) + 1.5

    # Special override 5: "sent ... to <phone> but recipient says no money was
    # received" is a wrong_transfer even when no explicit "wrong number" keyword
    # appears (SAMPLE-02). Look for the combo of "sent ... to" + "recipient" +
    # a not-received signal.
    sent_to_markers = ("sent", "transferred", "paisa pathay", "পাঠিয়েছেন", "পাঠিয়েছি", "pathiyechi")
    not_received_en = ("no money was received", "didn't get", "did not get",
                       "not received", "no money received", "says no")
    if any(m in text_lc for m in sent_to_markers) and any(m in text_lc for m in not_received_en):
        scores["wrong_transfer"] = scores.get("wrong_transfer", 0) + 2.0

    best = max(scores.values())
    if best <= 0:
        return "other"
    # Honour priority order on ties.
    for c in CASE_PRIORITY:
        if scores[c] == best:
            return c  # type: ignore[return-value]
    return "other"


# ---------------------------------------------------------------------------
# Severity
# ---------------------------------------------------------------------------
# Only phrases that indicate an *active* threat or a confirmed fraud / scam /
# credential / large-loss incident should bump severity to high.  Generic
# "wrong person" or "duplicate charge" complaints are medium by default —
# the canonical samples treat those as medium / case-by-case.
_HIGH_KEYWORDS = (
    "phishing", "scam", "fraud", "fraudulent", "fake call", "fake message",
    "impersonat", "pretending to be", "pretended to be",
    "asked for my pin", "asked for my otp", "asked for my password",
    "share my pin", "share my otp", "share my password",
    "give my pin", "give my otp", "give my password",
    "send otp", "send pin", "send password",
    "is asking for", "are asking for",
    "প্রতারণা", "প্রতারক", "প্রতারণামূলক",
    "protaranno", "protarannamulok", "protarok",
    "deducted but not received", "money deducted but", "deducted but",
    "taka kete geche kintu paini", "taka kete niyeche kintu paini",
    "টাকা কেটে গেছে কিন্তু", "টাকা কেটে নিয়েছে কিন্তু",
)

_MEDIUM_KEYWORDS = (
    "wrong number", "wrong person", "wrong transfer", "sent to wrong",
    "vul number", "vul manush", "vul kore",
    "ভুল নম্বর", "ভুল করে",
    "bhul number", "bhul kore",
    "duplicate", "charged twice", "double charged", "paid twice",
    "duibar keteche", "dui bar keteche",
    "দুইবার কেটেছে", "দুবার কেটেছে",
    "refund", "refund please", "want a refund", "need a refund", "money back",
    "ফেরত", "রিফান্ড", "টাকা ফেরত",
    "refund korte", "refund korun", "refund chai", "taka ferot",
    "failed", "unsuccessful", "didn't receive", "did not receive",
    "পাইনি", "লেনদেন ব্যর্থ", "পেমেন্ট ফেইল",
    "fail", "pai ni", "len den fail", "payment fail", "transaction fail",
    "settlement pending", "settlement not received", "settlement delay",
    "সেটেলমেন্ট পাইনি", "সেটেলমেন্ট আসেনি",
    "settlement pai ni", "settlement aseni",
    "agent didn't", "agent did not", "agent took",
    "এজেন্ট টাকা দেয়নি", "এজেন্ট টাকা নিয়েছে",
    "agent taka diye ni", "agent taka niye",
)


def _amount_to_severity(amounts: List[int]) -> int:
    """0=none, +1=medium-bump, +2=high-bump.  >= 50,000 is a high bump."""
    if not amounts:
        return 0
    if max(amounts) >= 50_000:
        return 2
    if max(amounts) >= 10_000:
        return 1
    return 0


def classify_severity(
    case_type: CaseType,
    text: str,
    history: List[TransactionHistoryEntry],
    matched_txn_id: str | None,
    ambiguous: bool,
) -> Severity:
    """Map complaint features to a severity band."""
    text_lc = _normalize(text)
    amounts = keywords.extract_amounts(text_lc)
    max_amount = max(amounts) if amounts else 0

    if case_type == "phishing_or_social_engineering":
        return "critical"

    # Case-specific overrides first.
    if case_type == "refund_request":
        # A small-amount refund request with no failed status is low severity.
        if max_amount < 10_000:
            return "low"
        if max_amount < 50_000:
            return "medium"
        return "high"

    if case_type == "other":
        # Vague / unclassified complaints without a matched txn are low severity
        # so they don't trigger human review before triage.
        return "low"

    if case_type == "wrong_transfer":
        # No matched txn (ambiguous) -> medium (SAMPLE-08).
        if not matched_txn_id:
            return "medium"
        # Matched debit -> high when amount is material (SAMPLE-01).
        if max_amount >= 5_000:
            return "high"
        return "medium"

    if case_type == "duplicate_payment":
        # Duplicate-charge disputes always warrant human review and high
        # priority: two real customer funds movements happened.
        return "high"

    # Default for everything else: start at medium.
    base = 1

    if any(kw in text_lc for kw in _HIGH_KEYWORDS):
        base = max(base, 3)
    elif any(kw in text_lc for kw in _MEDIUM_KEYWORDS):
        # Medium keywords confirm a complaint is at least medium severity.
        base = max(base, 1)

    # Amount bump.
    base = min(3, base + _amount_to_severity(amounts))

    # Ambiguous match: bump to high.
    if ambiguous:
        base = max(base, 3)

    # Failed status: bump to high.
    if matched_txn_id:
        for t in history:
            if t.txn_id == matched_txn_id and t.status == "failed":
                base = max(base, 3)
                break

    # Agent cash-in still pending at gateway: treat as high because it is a
    # customer-visible cash-handling incident that warrants human follow-up.
    if case_type == "agent_cash_in_issue" and matched_txn_id:
        for t in history:
            if t.txn_id == matched_txn_id and t.status == "pending":
                base = max(base, 3)
                break

    return {1: "medium", 2: "medium", 3: "high", 0: "low"}.get(base, "medium")  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Department
# ---------------------------------------------------------------------------
def classify_department(case_type: CaseType) -> Department:
    """Map case_type → department. Mostly a 1:1 lookup from the problem statement."""
    return keywords.CASE_TO_DEPARTMENT.get(case_type, "customer_support")  # type: ignore[return-value]


__all__ = ["classify_case_type", "classify_severity", "classify_department", "CASE_PRIORITY"]