"""Bilingual reply template engine.

Produces three fields for every ticket:

  * ``agent_summary``            — short summary for the human agent
  * ``recommended_next_action``  — what the agent should do next
  * ``customer_reply``           — short reply that is safe to send back

Each case_type has its own template per language ("en", "bn").
The language is chosen from the complaint text using `detect_language` —
fall-back is English.

Every customer-facing string runs through :func:`app.safety.sanitize_reply`
before it leaves this module so dangerous phrases never reach the wire.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional

from . import safety
from .schemas import CaseType, Severity, Verdict


# ---------------------------------------------------------------------------
# Language detection
# ---------------------------------------------------------------------------
_BANGLA_RE = re.compile(r"[\u0980-\u09FF]")
_BANGLISH_HINT_RE = re.compile(
    r"\b(?:taka|ferot|refund|chai|korte|korun|pai|kete|niyechi|diyechi|joma|"
    r"hoy|aseni|agent|kache|nahi|korle|bar|dui|ekta|amount)\b",
    re.IGNORECASE,
)


def detect_language(text: str) -> str:
    """Return ``"bn"`` for Bangla / Banglish, otherwise ``"en"``."""
    if not text:
        return "en"
    if _BANGLA_RE.search(text):
        return "bn"
    if _BANGLISH_HINT_RE.search(text):
        return "bn"
    return "en"


# ---------------------------------------------------------------------------
# Template table
# ---------------------------------------------------------------------------
@dataclass
class ReplyBundle:
    agent_summary: str
    recommended_next_action: str
    customer_reply: str


# Per-case templates. Tokens {txn}, {amount}, {counterparty}, {phone}, {cid}
# are filled at render time.
_TEMPLATES: Dict[str, Dict[str, Dict[str, str]]] = {
    "payment_failed": {
        "en": {
            "agent_summary": (
                "Customer reports a payment of {amount} BDT (txn {txn}) that "
                "failed but the funds appear to have been debited. "
                "Routing to payments ops for trace + auto-refund."
            ),
            "recommended_next_action": (
                "Pull the gateway trace for {txn}; if the acquirer confirms "
                "no settlement, trigger an auto-refund and notify customer."
            ),
            "customer_reply": (
                "We see your payment of {amount} BDT ({txn}) shows as failed "
                "but the amount was debited. Our payments team will reconcile "
                "this within 24 hours. Reference id: {cid}."
            ),
        },
        "bn": {
            "agent_summary": (
                "গ্রাহক জানাচ্ছেন {amount} টাকার পেমেন্ট (লেনদেন {txn}) "
                "ব্যর্থ হয়েছে, কিন্তু টাকা কেটে নেওয়া হয়েছে। "
                "পেমেন্টস অপস টিমে পাঠানো হচ্ছে।"
            ),
            "recommended_next_action": (
                "{txn} লেনদেনের গেটওয়ে ট্রেস দেখুন; সেটেলমেন্ট না হয়ে "
                "থাকলে অটো-রিফান্ড চালু করুন এবং গ্রাহককে জানান।"
            ),
            "customer_reply": (
                "আপনার {amount} টাকার পেমেন্ট ({txn}) ব্যর্থ দেখাচ্ছে, "
                "তবে টাকা কেটে নেওয়া হয়েছে। আমাদের পেমেন্টস টিম ২৪ ঘণ্টার "
                "মধ্যে বিষয়টি যাচাই করবে। রেফারেন্স আইডি: {cid}।"
            ),
        },
    },
    "wrong_transfer": {
        "en": {
            "agent_summary": (
                "Customer sent {amount} BDT to {counterparty} (txn {txn}) "
                "and now claims the recipient was wrong. Routed to dispute "
                "resolution."
            ),
            "recommended_next_action": (
                "Attempt recall from {counterparty} via the dispute channel; "
                "if declined, escalate to dispute resolution with txn {txn}."
            ),
            "customer_reply": (
                "We have flagged your transfer of {amount} BDT to "
                "{counterparty} (txn {txn}) for recall. Our dispute team will "
                "contact the recipient and update you within 48 hours."
            ),
        },
        "bn": {
            "agent_summary": (
                "গ্রাহক {counterparty} কে {amount} টাকা (লেনদেন {txn}) পাঠিয়েছেন "
                "এবং এখন বলছেন প্রাপক ভুল। ডিসপিউট রিজোলিউশনে পাঠানো হচ্ছে।"
            ),
            "recommended_next_action": (
                "{counterparty} এর কাছে রিকল পাঠান; ব্যর্থ হলে "
                "ডিসপিউট রিজোলিউশনে এসকেলেট করুন (টিএক্সএন {txn})।"
            ),
            "customer_reply": (
                "{counterparty} এ পাঠানো {amount} টাকার লেনদেন ({txn}) "
                "রিকলের জন্য পতাকা দেওয়া হয়েছে। আমাদের ডিসপিউট টিম ৪৮ ঘণ্টার "
                "মধ্যে আপডেট দেবে।"
            ),
        },
    },
    "refund_request": {
        "en": {
            "agent_summary": (
                "Customer requests a refund of {amount} BDT related to txn "
                "{txn}. Routed to customer support for triage."
            ),
            "recommended_next_action": (
                "Verify merchant cancellation policy; if eligible, raise "
                "refund ticket against {txn}."
            ),
            "customer_reply": (
                "We have received your refund request for {amount} BDT "
                "({txn}). Our team will review it within 24 hours. Reference: "
                "{cid}."
            ),
        },
        "bn": {
            "agent_summary": (
                "গ্রাহক লেনদেন {txn} এর জন্য {amount} টাকা ফেরত চাইছেন। "
                "কাস্টমার সাপোর্টে পাঠানো হচ্ছে।"
            ),
            "recommended_next_action": (
                "মার্চেন্টের ক্যান্সেলেশন নীতি যাচাই করুন; প্রযোজ্য হলে "
                "{txn} এর বিপরীতে রিফান্ড টিকিট খুলুন।"
            ),
            "customer_reply": (
                "আপনার {amount} টাকার রিফান্ড অনুরোধ ({txn}) গ্রহণ করা হয়েছে। "
                "আমাদের টিম ২৪ ঘণ্টার মধ্যে যাচাই করবে। রেফারেন্স: {cid}।"
            ),
        },
    },
    "duplicate_payment": {
        "en": {
            "agent_summary": (
                "Customer claims duplicate charge of {amount} BDT (txn "
                "{txn}). Routed to payments ops for verification."
            ),
            "recommended_next_action": (
                "Compare gateway records for {txn}; if a duplicate capture "
                "exists, refund the second one."
            ),
            "customer_reply": (
                "We are checking the duplicate charge of {amount} BDT on "
                "{txn}. You will hear back within 24 hours. Reference: {cid}."
            ),
        },
        "bn": {
            "agent_summary": (
                "গ্রাহক {amount} টাকা ডুপ্লিকেট কাটার অভিযোগ করেছেন (লেনদেন "
                "{txn})। পেমেন্টস অপসে পাঠানো হচ্ছে।"
            ),
            "recommended_next_action": (
                "{txn} এর গেটওয়ে রেকর্ড তুলনা করুন; দ্বিতীয় ক্যাপচার পাওয়া "
                "গেলে সেটি রিফান্ড করুন।"
            ),
            "customer_reply": (
                "{txn} লেনদেনে {amount} টাকার ডুপ্লিকেট চার্জ আমরা যাচাই "
                "করছি। ২৪ ঘণ্টার মধ্যে জানানো হবে। রেফারেন্স: {cid}।"
            ),
        },
    },
    "merchant_settlement_delay": {
        "en": {
            "agent_summary": (
                "Merchant reports settlement delay for txn {txn} "
                "({amount} BDT). Routed to merchant operations."
            ),
            "recommended_next_action": (
                "Confirm settlement window with acquirer; escalate if "
                "{txn} is past T+2."
            ),
            "customer_reply": (
                "We have escalated the settlement delay for {txn} "
                "({amount} BDT). Merchant operations will update you within "
                "one business day. Reference: {cid}."
            ),
        },
        "bn": {
            "agent_summary": (
                "মার্চেন্ট লেনদেন {txn} ({amount} টাকা) এর সেটেলমেন্ট বিলম্বের "
                "অভিযোগ করেছেন। মার্চেন্ট অপারেশনে পাঠানো হচ্ছে।"
            ),
            "recommended_next_action": (
                "অ্যাকুরারের সেটেলমেন্ট উইন্ডো নিশ্চিত করুন; {txn} "
                "T+2 এর বেশি পুরনো হলে এসকেলেট করুন।"
            ),
            "customer_reply": (
                "{txn} ({amount} টাকা) লেনদেনের সেটেলমেন্ট বিলম্ব আমরা "
                "এসকেলেট করেছি। এক কর্মদিবসের মধ্যে আপডেট দেওয়া হবে। "
                "রেফারেন্স: {cid}।"
            ),
        },
    },
    "agent_cash_in_issue": {
        "en": {
            "agent_summary": (
                "Customer says they handed {amount} BDT in cash to agent "
                "{phone} for txn {txn} but the wallet was not credited. "
                "Routed to agent operations."
            ),
            "recommended_next_action": (
                "Pull agent float log for {phone}; reconcile against txn "
                "{txn} and credit if cash-in was not posted."
            ),
            "customer_reply": (
                "We have flagged the cash-in by agent {phone} for txn "
                "{txn} ({amount} BDT). Agent operations will reconcile "
                "within 24 hours. Reference: {cid}."
            ),
        },
        "bn": {
            "agent_summary": (
                "গ্রাহক বলছেন এজেন্ট {phone} কে {amount} টাকা নগদ দিয়েছেন "
                "(লেনদেন {txn}), কিন্তু ওয়ালেটে টাকা জমা হয়নি। এজেন্ট "
                "অপারেশনে পাঠানো হচ্ছে।"
            ),
            "recommended_next_action": (
                "{phone} এজেন্টের ফ্লোট লগ দেখুন; {txn} এর বিপরীতে "
                "রিকনসাইল করে ক্যাশ-ইন পোস্ট না হলে ক্রেডিট করুন।"
            ),
            "customer_reply": (
                "{phone} এজেন্টের মাধ্যমে {txn} লেনদেনে ({amount} টাকা) "
                "ক্যাশ-ইন আমরা পতাকা দিয়েছি। এজেন্ট অপারেশন ২৪ ঘণ্টার মধ্যে "
                "রিকনসাইল করবে। রেফারেন্স: {cid}।"
            ),
        },
    },
    "phishing_or_social_engineering": {
        "en": {
            "agent_summary": (
                "Customer reports a phishing / impersonation attempt; "
                "evidence: phone {phone}, txn ref {txn}. Routed to fraud "
                "risk for immediate review."
            ),
            "recommended_next_action": (
                "Lock the affected account, capture the phishing call "
                "metadata, and open a fraud case for {cid}."
            ),
            "customer_reply": (
                "We have logged your phishing report (ref {cid}). Do not "
                "share any PIN, OTP or password. Our fraud team will call "
                "you back from an official number. Stay safe."
            ),
        },
        "bn": {
            "agent_summary": (
                "গ্রাহক ফিশিং/ভান করা কলের অভিযোগ করেছেন; প্রমাণ: ফোন "
                "{phone}, লেনদেন {txn}। ফ্রড রিস্ক টিমে পাঠানো হচ্ছে।"
            ),
            "recommended_next_action": (
                "সংশ্লিষ্ট অ্যাকাউন্ট লক করুন, ফিশিং কলের মেটাডেটা সংগ্রহ "
                "করুন এবং {cid} এর জন্য ফ্রড কেস খুলুন।"
            ),
            "customer_reply": (
                "আপনার ফিশিং রিপোর্ট (রেফ {cid}) লগ করা হয়েছে। কোনো পিন, "
                "OTP বা পাসওয়ার্ড শেয়ার করবেন না। আমাদের ফ্রড টিম সরকারি "
                "নম্বর থেকে আপনাকে ফিরত কল করবে। সাবধান থাকুন।"
            ),
        },
    },
    "other": {
        "en": {
            "agent_summary": (
                "General customer query ({amount} BDT context). Routed to "
                "customer support for first response."
            ),
            "recommended_next_action": (
                "Acknowledge within 1 hour and clarify the customer's "
                "concern (ref {cid})."
            ),
            "customer_reply": (
                "Thank you for contacting us (ref {cid}). A customer "
                "support agent will respond shortly."
            ),
        },
        "bn": {
            "agent_summary": (
                "সাধারণ গ্রাহক প্রশ্ন ({amount} টাকার প্রসঙ্গ)। কাস্টমার "
                "সাপোর্টে পাঠানো হচ্ছে।"
            ),
            "recommended_next_action": (
                "১ ঘণ্টার মধ্যে স্বীকার করুন এবং গ্রাহকের সমস্যা স্পষ্ট "
                "করুন (রেফ {cid})।"
            ),
            "customer_reply": (
                "আমাদের সাথে যোগাযোগ করার জন্য ধন্যবাদ (রেফ {cid})। শীঘ্রই "
                "একজন কাস্টমার সাপোর্ট এজেন্ট উত্তর দেবেন।"
            ),
        },
    },
}


_VERDICT_TWEAKS: Dict[Verdict, Dict[str, Dict[str, str]]] = {
    # For tickets where we already KNOW the action, append a confirmation.
    "refund_required": {
        "en": {
            "customer_suffix": " The refund will be initiated within one "
                               "business day.",
            "next_action_prefix": "Initiate refund for ",
        },
        "bn": {
            "customer_suffix": " রিফান্ড এক কর্মদিবসের মধ্যে শুরু হবে।",
            "next_action_prefix": "রিফান্ড শুরু করুন — ",
        },
    },
    "auto_refund_initiated": {
        "en": {
            "customer_suffix": " An auto-refund has been initiated; please "
                               "allow up to 24 hours for it to reflect.",
            "next_action_prefix": "Auto-refund triggered for ",
        },
        "bn": {
            "customer_suffix": " অটো-রিফান্ড শুরু হয়েছে; ২৪ ঘণ্টার মধ্যে "
                               "প্রতিফলিত হবে।",
            "next_action_prefix": "অটো-রিফান্ড চালু — ",
        },
    },
    "escalate_to_compliance": {
        "en": {
            "customer_suffix": " This case is being escalated to our "
                               "compliance team.",
            "next_action_prefix": "Escalate to compliance: ",
        },
        "bn": {
            "customer_suffix": " এই কেস আমাদের কমপ্লায়েন্স টিমে "
                               "এসকেলেট করা হচ্ছে।",
            "next_action_prefix": "কমপ্লায়েন্সে এসকেলেট — ",
        },
    },
}


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def _fill(template: str, ctx: Dict[str, str]) -> str:
    """Replace ``{key}`` tokens; missing keys become ``'-'``."""
    def _sub(m: re.Match) -> str:
        key = m.group(1)
        return ctx.get(key, "-")
    return re.sub(r"\{([a-zA-Z_]+)\}", _sub, template)


def render(
    case_type: CaseType,
    text: str,
    *,
    amount: Optional[int] = None,
    txn_id: Optional[str] = None,
    counterparty: Optional[str] = None,
    phone: Optional[str] = None,
    complaint_id: Optional[str] = None,
    verdict: Verdict = "needs_human_review",
) -> ReplyBundle:
    """Build a :class:`ReplyBundle` for one ticket."""
    lang = detect_language(text)
    tpl = _TEMPLATES.get(case_type, _TEMPLATES["other"])[lang]

    ctx = {
        "amount": f"{amount:,}" if amount else "-",
        "txn": txn_id or "-",
        "counterparty": counterparty or "-",
        "phone": phone or "-",
        "cid": complaint_id or "-",
    }

    agent_summary = _fill(tpl["agent_summary"], ctx)
    next_action = _fill(tpl["recommended_next_action"], ctx)
    customer_reply = _fill(tpl["customer_reply"], ctx)

    # Verdict-driven tweaks.
    tweak = _VERDICT_TWEAKS.get(verdict, {}).get(lang, {})
    if "customer_suffix" in tweak:
        if not customer_reply.endswith((".", "!", "?", "।", "।", "।")):
            customer_reply += "."
        customer_reply += tweak["customer_suffix"]
    if "next_action_prefix" in tweak:
        next_action = tweak["next_action_prefix"] + next_action

    # Final safety scrub on customer-facing copy.
    agent_clean = safety.sanitize_reply(agent_summary).sanitized_text
    next_clean = safety.sanitize_reply(next_action).sanitized_text
    reply_clean = safety.sanitize_reply(customer_reply).sanitized_text

    return ReplyBundle(
        agent_summary=agent_clean,
        recommended_next_action=next_clean,
        customer_reply=reply_clean,
    )


__all__ = [
    "ReplyBundle",
    "detect_language",
    "render",
]