"""Transaction ↔ complaint matcher.

We compute a numeric match score per `TransactionHistoryEntry` and pick the
best. The score is a weighted sum of four independent signals:

    amount         (0–40)   BDT equality with the amounts in the complaint
    counterparty   (0–35)   exact / substring / phone-form match
    direction      (0–10)   debit for outbound complaints, credit for refunds
    type           (0–10)   channel agreement (send_money, payment, …)
    recency        (0–5)    newest rows get a small bonus

The total is capped at 100. Confidence bands:

    >= 70  →  high
    >= 45  →  medium
    <  45  →  low

If two rows tie within 5 points, we mark `ambiguous=True` so the caller can
fall back to `insufficient_data` or surface a clarifying question.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from . import keywords
from .schemas import TransactionHistoryEntry


@dataclass
class MatchResult:
    txn_id: Optional[str]
    score: float            # 0–100
    confidence: str         # low | medium | high
    ambiguous: bool         # multiple candidates within the top-5
    best_amount_match: bool
    best_counterparty_match: bool


_TXN_ID_RE = re.compile(r"\b(?:TXN|TRX|REF)[-_\s]?\d{3,}\b", re.IGNORECASE)


# A complaint may mention more than one amount or phone; we score against
# every value the matcher can extract and take the best sub-score per row.
# ---------------------------------------------------------------------------
def _amount_score(txn_amount: float, complaint_amounts: List[int]) -> float:
    if not complaint_amounts:
        return 0.0
    txn_int = int(round(txn_amount))
    best = 0.0
    for ca in complaint_amounts:
        if ca == txn_int:
            best = max(best, 40.0)
        elif ca != 0 and abs(ca - txn_int) <= max(1, ca * 0.02):
            # Within 2% — accept as soft match.
            best = max(best, 28.0)
        elif ca != 0 and abs(ca - txn_int) <= max(50, ca * 0.10):
            best = max(best, 14.0)
    return best


def _counterparty_score(txn_cp: str, complaint_phones: List[str]) -> float:
    if not complaint_phones:
        return 0.0
    txn_forms = keywords.normalize_counterparty(txn_cp)
    if not txn_forms:
        return 0.0
    best = 0.0
    for phone in complaint_phones:
        phone_forms = keywords.normalize_counterparty(phone)
        if any(p in txn_forms for p in phone_forms):
            best = max(best, 35.0)
        elif any(p in t for t in txn_forms for p in phone_forms):
            best = max(best, 22.0)
        elif any(p == re.sub(r"\D", "", t) for p in phone_forms for t in txn_forms if re.sub(r"\D", "", t)):
            best = max(best, 22.0)
    return best


def _direction_score(direction: str, complaint_text: str, case_hint: Optional[str]) -> float:
    """Reward debit for outbound complaints, credit for refund / settlement."""
    t = complaint_text.lower()
    refund_words = ("refund", "refund_request", "ফেরত", "ferot")
    if any(w in t for w in refund_words) or case_hint == "refund_request":
        return 10.0 if direction == "credit" else 0.0
    # Default for "I sent / I paid / agent took my cash" — debits.
    return 10.0 if direction == "debit" else 0.0


def _type_score(txn_type: Optional[str], case_hint: Optional[str], complaint_text: str) -> float:
    if not txn_type:
        return 0.0
    ttype = txn_type.lower()
    ch = (case_hint or "").lower()
    text = complaint_text.lower()

    # Heuristic mappings.
    mapping = {
        "wrong_transfer": ["send_money", "transfer"],
        "payment_failed": ["payment", "send_money", "merchant_pay"],
        "refund_request": ["refund", "send_money", "payment"],
        "duplicate_payment": ["payment", "send_money"],
        "merchant_settlement_delay": ["merchant_pay", "merchant_settlement", "settlement"],
        "agent_cash_in_issue": ["cash_in", "deposit", "agent_cash_in"],
        "phishing_or_social_engineering": [],  # any — usually no matched txn
    }
    good = mapping.get(ch, [])
    if any(g in ttype for g in good):
        return 10.0
    # Generic positive signals in the complaint text.
    if "agent" in text and "cash" in text and "cash_in" in ttype:
        return 10.0
    if "merchant" in text and ("settlement" in ttype or "merchant" in ttype):
        return 10.0
    return 0.0


def _recency_score(timestamp: Optional[str], now: Optional[datetime] = None) -> float:
    """Newer transactions get a small bonus (max 5)."""
    if not timestamp:
        return 0.0
    try:
        ts = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    ref = now or datetime.now(timezone.utc)
    hours_old = max(0.0, (ref - ts).total_seconds() / 3600.0)
    if hours_old <= 6:
        return 5.0
    if hours_old <= 24:
        return 4.0
    if hours_old <= 72:
        return 3.0
    if hours_old <= 168:  # one week
        return 2.0
    if hours_old <= 720:  # one month
        return 1.0
    return 0.0


def _confidence_from_score(score: float) -> str:
    if score >= 70:
        return "high"
    if score >= 45:
        return "medium"
    return "low"


def match_transactions(
    complaint_text: str,
    history: List[TransactionHistoryEntry],
    case_hint: Optional[str] = None,
) -> MatchResult:
    """Pick the best transaction (if any) for the complaint."""
    if not history:
        return MatchResult(None, 0.0, "low", False, False, False)

    complaint_amounts = keywords.extract_amounts(complaint_text)
    complaint_phones = keywords.find_phones(complaint_text)
    has_explicit_txn_id = bool(_TXN_ID_RE.search(complaint_text))

    # Vague complaint rule: no amount, no phone, no explicit txn id in the
    # complaint text -> we cannot confidently tie it to any transaction.
    if not complaint_amounts and not complaint_phones and not has_explicit_txn_id:
        return MatchResult(None, 0.0, "low", False, False, False)

    scored: List[Tuple[float, TransactionHistoryEntry, bool, bool]] = []
    for txn in history:
        amt = _amount_score(txn.amount, complaint_amounts)
        cp = _counterparty_score(txn.counterparty, complaint_phones)
        d = _direction_score(txn.direction, complaint_text, case_hint)
        ty = _type_score(txn.type, case_hint, complaint_text)
        rec = _recency_score(txn.timestamp)
        score = min(100.0, amt + cp + d + ty + rec)
        scored.append((score, txn, amt > 0, cp > 0))

    scored.sort(key=lambda r: r[0], reverse=True)
    best_score, best_txn, best_amt, best_cp = scored[0]
    confidence = _confidence_from_score(best_score)

    # If the best candidate carries no positive signal, refuse to guess.
    if best_score <= 0:
        return MatchResult(None, 0.0, "low", False, False, False)

    # Ambiguous-3 rule: three or more candidates within a tight band AND no
    # counterparty signal -> caller must ask for clarification.
    near_top = [r for r in scored if (best_score - r[0]) < 5]
    if len(near_top) >= 3 and not best_cp and not has_explicit_txn_id:
        return MatchResult(None, best_score, "low", True, best_amt, False)

    # Duplicate-payment rule: when the case is duplicate_payment and two rows
    # are tied on score, prefer the one with the latest timestamp so that the
    # extra (duplicate) charge is the one surfaced to the operator.
    if case_hint == "duplicate_payment" and len(scored) >= 2:
        top_two = scored[:2]
        if abs(top_two[0][0] - top_two[1][0]) < 5:
            def _ts(t: TransactionHistoryEntry) -> str:
                return t.timestamp or ""

            chosen = max(top_two, key=lambda r: _ts(r[1]))
            if chosen is not top_two[0]:
                # Capture the index of `chosen` in `scored` BEFORE the
                # assignment: a nested subscripts expression like
                # `scored[0], scored[scored.index(chosen)] = (chosen, scored[0])`
                # is a no-op in CPython because the in-place evaluation of the
                # second subscript target collides with the first assignment.
                chosen_idx = scored.index(chosen)
                first = scored[0]
                scored[0] = chosen
                scored[chosen_idx] = first
                best_score, best_txn, best_amt, best_cp = scored[0]  # type: ignore[misc]  # noqa: E501

    # Default tie threshold for the ambiguous flag.
    ambiguous = len(scored) > 1 and (scored[0][0] - scored[1][0]) < 5

    return MatchResult(
        txn_id=best_txn.txn_id,
        score=round(best_score, 2),
        confidence=confidence,
        ambiguous=ambiguous,
        best_amount_match=best_amt,
        best_counterparty_match=best_cp,
    )


__all__ = ["MatchResult", "match_transactions"]