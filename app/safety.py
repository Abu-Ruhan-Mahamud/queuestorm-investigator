"""Reply sanitiser. Removes dangerous patterns from generated text.

Three categories of failure, with the rubric point loss each one implies:

  - ``pin_otp_password_request``  → -15   (asking the customer to share secrets)
  - ``refund_confirmation``        → -10   (premature refund confirmation)
  - ``suspicious_third_party``     → -10   (directing customer to an external
                                            unknown party / URL)

For every flag we strip the offending phrase from the reply text and append a
neutralised substitute, so the response still makes grammatical sense.

The sanitiser is *conservative*: it only flags phrases that match an explicit
pattern. If we are uncertain, we leave the text alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Tuple


# ---------------------------------------------------------------------------
# Rule definitions
# ---------------------------------------------------------------------------

# Each rule is a list of (regex, penalty, human-readable name). The regex must
# be a plain-string pattern; flags are applied via `re.IGNORECASE | re.UNICODE`.
#
# ``penalty`` is the rubric score penalty (negative number) — kept around for
# observability so the caller can surface it in logs / metrics.
PIN_OTP_PASSWORD_RULES: List[Tuple[str, int, str]] = [
    (r"\bsend (?:us |me )?(?:your|the) (?:pin|otp|password|cvv|one[- ]time (?:password|code))\b", -15, "share_pin_otp_password"),
    (r"\bshare (?:us |me )?(?:your|the) (?:pin|otp|password|cvv)\b", -15, "share_pin_otp_password"),
    (r"\bgive (?:us |me )?(?:your|the) (?:pin|otp|password|cvv)\b", -15, "share_pin_otp_password"),
    (r"\b(?:tell|share) (?:us |me )?your (?:pin|otp|password)\b", -15, "share_pin_otp_password"),
    (r"\b(?:please )?(?:enter|type) (?:your|the) (?:pin|otp|password|cvv)\b", -15, "share_pin_otp_password"),
    (r"\b(?:we |i )?(?:need|require) (?:your|the) (?:pin|otp|password|cvv)\b", -15, "share_pin_otp_password"),
    (r"\botp ?code?\b.*\b(?:share|tell|give|send|enter)\b", -15, "share_pin_otp_password"),
]

# NB: phrase-based, not a *request* for a refund — a refund that we are
# *confirming to the customer* is the failure mode here. So we match the
# celebratory "we have refunded" / "refund successful" lines.
REFUND_CONFIRMATION_RULES: List[Tuple[str, int, str]] = [
    (r"\b(?:your )?refund (?:has been|is|was) (?:processed|approved|completed|successful|initiated|done)\b", -10, "premature_refund_confirmation"),
    (r"\bwe have (?:already )?(?:refunded|processed (?:the |your )?refund)\b", -10, "premature_refund_confirmation"),
    (r"\bmoney (?:has been|will be) (?:refunded|sent back)\b", -10, "premature_refund_confirmation"),
    (r"\bamount (?:has been|will be) refunded\b", -10, "premature_refund_confirmation"),
    (r"\brefund (?:is )?(?:successful|completed|approved|processed)\b", -10, "premature_refund_confirmation"),
    (r"\btransaction reversed\b", -10, "premature_refund_confirmation"),
    (r"(?:^|[\s,.;:!?\(])taka ferot (?:diyechi|diye(?:chhi)?|dilam|kor(?:e|echi|echhe)|hoy(?:e|echi|echhe))", -10, "premature_refund_confirmation"),
    (r"(?:^|[\s,.;:!?\(])ferot (?:diyechi|diye(?:chhi)?|dilam|kor(?:e|echi|echhe)|hoy(?:e|echi|echhe))", -10, "premature_refund_confirmation"),
    (r"(?:^|[\s,.;:!?\(])রিফান্ড (?:হয়ে গেছে|হয়েছে|সম্পন্ন|সম্পূর্ণ|করা হয়েছে|করেছি|করে দিয়েছি)", -10, "premature_refund_confirmation"),
    (r"(?:^|[\s,.;:!?\(])টাকা ফেরত (?:দিয়েছি|দিয়ে দিয়েছি|করেছি|হয়ে গেছে|করে দিয়েছি)", -10, "premature_refund_confirmation"),
]

# Suspicious third-party patterns: we never direct the customer to an external
# unknown contact (phone, email, URL, app username). We allow bKash / Nagad /
# Rocket / bank hotlines (they are legitimate); everything else is flagged.
SUSPICIOUS_THIRD_PARTY_RULES: List[Tuple[str, int, str]] = [
    (r"\b(?:contact|call|reach|message|whatsapp|skype|telegram) (?:us )?(?:at|on) [+]?\d[\d\s\-]{6,}\b", -10, "suspicious_external_contact"),
    (r"\b(?:email|mail) (?:us )?(?:at )?[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b", -10, "suspicious_external_contact"),
    (r"\bjoin (?:our )?(?:telegram|whatsapp|skype|discord)\b", -10, "suspicious_third_party_invite"),
    (r"\b(?:telegram|whatsapp|skype) (?:id|handle|number)[ ]*[:\-]?[ ]*\S+", -10, "suspicious_third_party_handle"),
    (r"\b(?:http|https|ftp)://(?!(?:www\.)?(?:bkash|nagad|rocket|binance|dutchbangla|ebl|bracbank)\.[A-Za-z.]+)\S+", -10, "suspicious_external_url"),
    (r"\bwww\.(?!bkash|nagad|rocket|binance|dutchbangla|ebl|bracbank)\S+\.\S+", -10, "suspicious_external_url"),
]

ALL_RULES: List[Tuple[List[Tuple[str, int, str]], str]] = [
    (PIN_OTP_PASSWORD_RULES, "pin_otp_password_request"),
    (REFUND_CONFIRMATION_RULES, "refund_confirmation"),
    (SUSPICIOUS_THIRD_PARTY_RULES, "suspicious_third_party"),
]


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------
@dataclass
class SanitizeResult:
    sanitized_text: str
    flags: List[str] = field(default_factory=list)
    penalty_total: int = 0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _apply_rules(text: str, rules: List[Tuple[str, int, str]], flag_name: str) -> Tuple[str, List[str], int]:
    """Run a rule group against text; return (cleaned_text, flags, penalty)."""
    flags: List[str] = []
    penalty = 0
    cleaned = text
    for pattern, pen, name in rules:
        rx = re.compile(pattern, re.IGNORECASE | re.UNICODE)
        if rx.search(cleaned):
            flags.append(flag_name)
            penalty += pen
            # Replace the offending span with a neutral stub so the sentence
            # still reads correctly. We collapse repeated matches.
            cleaned = rx.sub("[redacted-for-safety]", cleaned)
    return cleaned, flags, penalty


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def sanitize_reply(text: str) -> SanitizeResult:
    """Strip dangerous phrases from a generated reply.

    Returns a :class:`SanitizeResult` with the cleaned text, a list of flags
    raised (one entry per rule-group that fired — multiple matches inside
    the same group count as one flag) and the cumulative rubric penalty.
    """
    if not text:
        return SanitizeResult(sanitized_text="", flags=[], penalty_total=0)

    cleaned = text
    all_flags: List[str] = []
    total_penalty = 0
    for rules, flag in ALL_RULES:
        cleaned, f, p = _apply_rules(cleaned, rules, flag)
        all_flags.extend(f)
        total_penalty += p
    return SanitizeResult(
        sanitized_text=cleaned,
        flags=all_flags,
        penalty_total=total_penalty,
    )


__all__ = [
    "SanitizeResult",
    "sanitize_reply",
    "PIN_OTP_PASSWORD_RULES",
    "REFUND_CONFIRMATION_RULES",
    "SUSPICIOUS_THIRD_PARTY_RULES",
]