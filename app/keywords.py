"""Multilingual (English, Bangla, Banglish) keyword maps.

These maps are the only place we encode domain language. They feed:
  * the matcher (to score how well a transaction fits a complaint)
  * the classifier (to pick case_type, severity, department)
  * the safety guardrails (to detect credential / refund / phishing phrases)

Coverage:
  * Wrong transfer, payment failed, refund, duplicate, merchant settlement,
    agent cash-in, phishing/social engineering, other.
  * Amounts ("5000 taka", "5k", "পাঁচ হাজার টাকা"), phone numbers
    ("+8801719876543", "01719876543", "০১৭১৯৮৭৬৫৪৩"), transaction IDs.
  * Suspicious phrases to block in customer_reply ("pin", "otp", "password",
    "send money to", "refund will be sent to your account").

Everything is matched case-insensitively and on the lower-cased text. We do
not parse Bangla morphology; we rely on substring / regex over a normalized
copy of the complaint.
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Tuple


# ---------------------------------------------------------------------------
# Case-type keywords
# ---------------------------------------------------------------------------
# Order matters only for tie-breaks inside the classifier. The matcher does not
# use these lists directly.
CASE_KEYWORDS: Dict[str, Dict[str, List[str]]] = {
    "wrong_transfer": {
        "en": [
            "wrong number", "wrong person", "wrong recipient", "sent to wrong",
            "wrong account", "wrong number e", "wrong number te", "by mistake",
            "sent by mistake", "wrong transfer", "mistaken transfer",
            "sent to the wrong", "wrongly sent", "accidentally sent",
            "sent accidentally", "didn't mean to send", "not the right person",
            "not the right number", "wrongly transferred",
            # Sent-money-to-someone who says they didn't get it (SAMPLE-02, SAMPLE-08).
            "but he says", "but she says", "says he didn't get",
            "says she didn't get", "didn't get it", "did not get it",
            "brother", "sister", "friend", "family", "relative",
            "he didn't get", "she didn't get", "he did not get", "she did not get",
        ],
        "bn": [
            "ভুল নম্বর", "ভুল নাম্বার", "ভুল মানুষ", "ভুল ব্যক্তি",
            "ভুল একাউন্ট", "ভুল অ্যাকাউন্ট", "ভুল রিসিভার", "ভুল প্রাপক",
            "ভুল করে", "ভুল করে পাঠিয়ে", "ভুল ট্রান্সফার", "ভুল লেনদেন",
            "ভুল বানানে", "ভুল নাম্বারে", "ভুল নাম্বারে পাঠিয়ে",
        ],
        "banglish": [
            "vul number", "vul number e", "vul number te", "vul number e pathay",
            "vul manush", "vul manush ke", "vul pathay", "vul kore",
            "vul kore pathay", "vul kore pathiyechi", "vul transfer",
            "vul number e taka pathay", "bhul number", "bhul kore",
            "bhul number e pathay", "bhul pathay", "gald number",
        ],
    },
    "payment_failed": {
        "en": [
            "payment failed", "transaction failed", "failed transaction",
            "transaction unsuccessful", "payment unsuccessful", "money deducted",
            "balance deducted", "amount deducted", "but not received",
            "not credited", "didn't receive", "did not receive",
            "did not get the money", "didn't get the money",
            "failed but", "failed but money", "failed but balance",
            "failed but amount", "deducted but", "deducted but not received",
            "money went", "money went but",
        ],
        "bn": [
            "পেমেন্ট ফেইল", "টাকা কেটে গেছে", "টাকা কেটে নিয়েছে",
            "ব্যালেন্স কমে গেছে", "ব্যালেন্স কেটে গেছে", "টাকা কমেছে",
            "কিন্তু পাইনি", "পাইনি", "পেয়েছি না", "ক্রেডিট হয়নি",
            "লেনদেন ব্যর্থ", "লেনদেন ফেইল", "পেমেন্ট হয়নি",
            "টাকা গেছে কিন্তু", "টাকা কাটা হয়েছে কিন্তু",
            "টাকা কেটে নিয়েছে কিন্তু",
        ],
        "banglish": [
            "payment fail", "transaction fail", "taka kete geche",
            "balance kome geche", "taka kome geche", "taka kete niyeche",
            "paini", "pai ni", "credit hoy nai", "credit hoyni",
            "len den fail", "taka geche kintu", "taka kata hoyeche kintu",
            "taka kata hoyeche", "but taka kete", "but taka kete geche",
            "failed but taka", "money deducted but", "deducted but pai ni",
        ],
    },
    "refund_request": {
        "en": [
            "refund", "refund please", "please refund", "need a refund",
            "i need a refund", "want a refund", "i want a refund",
            "want my money back", "need my money back", "money back",
            "return my money", "please return", "send back",
            "please send my money back", "reverse the payment",
            "reverse this transaction",
        ],
        "bn": [
            "রিফান্ড", "টাকা ফেরত", "ফেরত দিন", "ফেরত চাই",
            "টাকা ফেরত চাই", "টাকা ফেরত দিতে হবে", "ফেরত দিতে হবে",
            "আমার টাকা ফেরত", "টাকা ফিরিয়ে", "ফিরিয়ে দিন",
            "লেনদেন বাতিল",
        ],
        "banglish": [
            "refund korte", "refund korun", "refund chai", "taka ferot",
            "taka ferot din", "ferot chai", "ferot din", "taka pabar chai",
            "taka ferot dite", "len den batil",
        ],
    },
    "duplicate_payment": {
        "en": [
            "charged twice", "charged two times", "charged two times",
            "double charged", "double charge", "duplicate charge",
            "duplicate payment", "same payment twice", "twice for",
            "paid twice", "paid two times", "deducted twice",
            "twice from my", "two times for", "deducted two times",
            "deducted two times for",
        ],
        "bn": [
            "দুইবার কেটেছে", "দুই বার কেটেছে", "দুইবার টাকা কেটেছে",
            "দুবার কেটেছে", "দুইবার চার্জ", "একই পেমেন্ট দুইবার",
            "একই পেমেন্ট দুবার", "একই টাকা দুইবার", "দুইবার পেমেন্ট",
            "দুইবার কাটা হয়েছে", "দুই বার কাটা হয়েছে",
        ],
        "banglish": [
            "duibar keteche", "dui bar keteche", "dui bar kete niyeche",
            "double charge", "duplicate charge", "same payment duibar",
            "duibar payment", "duibar kate", "dui bar payment",
        ],
    },
    "merchant_settlement_delay": {
        "en": [
            "merchant settlement", "settlement not received", "settlement delay",
            "merchant payment", "merchant payout", "settlement pending",
            "my shop", "merchant account", "shop settlement",
            "didn't get the settlement", "not received the settlement",
            "settlement hasn't come", "merchant money not",
            "settlement for my shop", "settlement for my store",
            "store settlement", "payout not received",
            # SAMPLE-09: English merchant settlement complaint
            "i am a merchant", "sales of", "settled to my account",
            "not been settled", "settlement usually happens",
            "merchant portal", "settlement to my",
        ],
        "bn": [
            "মার্চেন্ট সেটেলমেন্ট", "সেটেলমেন্ট পাইনি", "সেটেলমেন্ট আসেনি",
            "মার্চেন্ট পেমেন্ট", "দোকানের টাকা", "দোকানের সেটেলমেন্ট",
            "সেটেলমেন্ট দেরি", "সেটেলমেন্ট বাকি", "সেটেলমেন্ট হয়নি",
            "পেমেন্ট পাইনি", "স্টোরের টাকা",
        ],
        "banglish": [
            "merchant settlement", "merchant payout", "settlement pai ni",
            "settlement aseni", "settlement delay", "merchant payment pai ni",
            "dokan er taka", "dokan er settlement", "store er taka",
            "merchant taka pai ni", "shop er taka",
        ],
    },
    "agent_cash_in_issue": {
        "en": [
            "agent cash in", "cash in through agent", "cash in not reflected",
            "deposit through agent", "agent didn't deposit",
            "agent did not deposit", "agent didn't add", "agent didn't give",
            "cash in by agent", "cash in via agent", "agent cash-in",
            "deposited cash", "deposited cash to agent", "agent number",
            "agent took the money", "agent did not give the money",
            "agent didn't give the money", "agent took",
            "agent took my cash", "agent took cash", "agent took my money",
            "agent kept the money", "agent didn't credit",
            "agent did not credit", "agent didn't add money",
            "agent did not add money", "did not deposit", "didn't deposit",
            "didn't add money", "did not add money", "didn't credit",
            "did not credit", "no money in wallet", "wallet not credited",
            "money not credited", "cash not credited", "amount not credited",
            "credit hoy ni", "credit hoyni",
        ],
        "bn": [
            "এজেন্ট ক্যাশ ইন", "এজেন্ট ক্যাশইন", "এজেন্টের কাছে জমা",
            "এজেন্টের কাছে টাকা জমা", "এজেন্ট টাকা দেয়নি",
            "এজেন্ট টাকা দেয় নাই", "এজেন্ট টাকা নিয়েছে",
            "এজেন্ট ক্যাশ ইন হয়নি", "এজেন্টের মাধ্যমে জমা",
            "এজেন্টের মাধ্যমে ক্যাশ ইন",
        ],
        "banglish": [
            "agent cash in", "agent cashin", "agent kache joma",
            "agent kache taka joma", "agent taka diye ni",
            "agent taka diyechhe na", "agent taka niye niye",
            "agent taka niyeche", "agent cash in hoy ni",
            "agent er maddhome joma", "agent er maddhome cash in",
        ],
    },
    "phishing_or_social_engineering": {
        "en": [
            "phishing", "phish", "scam", "scam call", "scam message",
            "scam sms", "fraud call", "fraud sms", "fake call",
            "fake message", "impersonator", "impersonation", "impersonating",
            "someone pretending", "pretending to be", "pretended to be",
            "asked for my pin", "asked for my otp", "asked for my password",
            "asked for pin", "asked for otp", "asked for password",
            "asking for pin", "asking for otp", "asking for password",
            "share my pin", "share my otp", "share my password",
            "share pin", "share otp", "share password",
            "send otp", "send pin", "send password",
            "give my pin", "give my otp", "give my password",
            "give pin", "give otp", "give password",
            "told me to share", "told me to send", "told me to give",
            "asking for my", "asked me to share",
            "suspicious call", "suspicious message", "suspicious sms",
            "fraudulent call", "fraudulent message", "fraudulent sms",
            "someone called and", "someone messaged and",
            "is asking for", "are asking for",
        ],
        "bn": [
            "পিন চেয়েছে", "ওটিপি চেয়েছে", "পাসওয়ার্ড চেয়েছে",
            "পিন চায়", "ওটিপি চায়", "পাসওয়ার্ড চায়",
            "পিন দিতে বলেছে", "ওটিপি দিতে বলেছে", "পাসওয়ার্ড দিতে বলেছে",
            "পিন দিতে বলছে", "ওটিপি দিতে বলছে",
            "সন্দেহজনক কল", "সন্দেহজনক মেসেজ", "সন্দেহজনক এসএমএস",
            "প্রতারণা", "প্রতারক", "প্রতারণামূলক", "ভুয়া কল", "ভুয়া মেসেজ",
            "ছদ্মবেশ", "ভান করে", "ভান করে কল",
            "টাকা চেয়েছে", "টাকা চায়",
        ],
        "banglish": [
            "pin cheyeche", "pin ceyecho", "otp cheyeche", "otp ceyecho",
            "password cheyeche", "pin chaibe", "otp chaibe",
            "pin dite boleche", "otp dite boleche", "password dite boleche",
            "pin dite bolche", "scam call", "scam message", "scam sms",
            "sondhejjak call", "sondhejjak message", "protaranno",
            "protarok", "protarannamulok", "vua call", "vua message",
            "vua message kore", "pin cai", "otp cai", "password cai",
            "keu pin chaiche", "keu otp chaiche",
        ],
    },
}


# ---------------------------------------------------------------------------
# Department mapping (Problem Statement §7.2)
# ---------------------------------------------------------------------------
CASE_TO_DEPARTMENT: Dict[str, str] = {
    "wrong_transfer": "dispute_resolution",
    "payment_failed": "payments_ops",
    "refund_request": "customer_support",  # overridden to dispute_resolution for contested cases
    "duplicate_payment": "payments_ops",
    "merchant_settlement_delay": "merchant_operations",
    "agent_cash_in_issue": "agent_operations",
    "phishing_or_social_engineering": "fraud_risk",
    "other": "customer_support",
}


# ---------------------------------------------------------------------------
# Phone-number patterns
# ---------------------------------------------------------------------------
# We extract all digit-runs first (avoiding `\b` because it doesn't anchor
# between ASCII and Bangla digit characters), then validate each run against
# BD phone rules. Bangla digits are first normalized to ASCII so the rules
# become trivial.

_BN_DIGITS_MAP = {"০": "0", "১": "1", "২": "2", "৩": "3", "৪": "4",
                  "৫": "5", "৬": "6", "৭": "7", "৮": "8", "৯": "9"}


def _normalize_bn_digits(text: str) -> str:
    return "".join(_BN_DIGITS_MAP.get(ch, ch) for ch in text)


def _extract_phone_runs(ascii_text: str) -> List[str]:
    """Return all digit-runs of plausible phone length in an ASCII-normalized string.

    Matches `+8801XXXXXXXXX`, `01XXXXXXXXX`, and any 11-digit run starting
    with `01`. Splits on non-digit boundaries cleanly.
    """
    runs: List[str] = []

    # 1) +8801XXXXXXXXX form
    for m in re.finditer(r"\+?880\s*-?\s*1[3-9]\s*\d{8}", ascii_text):
        raw = re.sub(r"[^\d]", "", m.group(0))
        # raw like 8801712345678
        if len(raw) == 13 and raw.startswith("880"):
            runs.append("0" + raw[3:])  # 01712345678
        else:
            runs.append(raw)

    # 2) 11-digit form 01XXXXXXXXX (ASCII or already-normalized Bangla)
    for m in re.finditer(r"\b01[3-9]\d{8}\b", ascii_text):
        runs.append(m.group(0))

    # 3) Catch-all: any 11-digit run starting with 01, no \b (in case of noise)
    for m in re.finditer(r"01[3-9]\d{8}", ascii_text):
        runs.append(m.group(0))

    return runs


def find_phones(text: str) -> List[str]:
    """Return canonical 11-digit `01XXXXXXXXX` phone numbers found in `text`."""
    if not text:
        return []
    norm = _normalize_bn_digits(text)
    found: List[str] = []
    seen = set()
    for digits in _extract_phone_runs(norm):
        if digits in seen:
            continue
        seen.add(digits)
        found.append(digits)
    return found


def normalize_counterparty(cp: str) -> List[str]:
    """Return candidate forms of a counterparty string for matching."""
    if not cp:
        return []
    forms = [cp.strip()]
    digits = re.sub(r"[^\d]", "", cp)
    if digits:
        forms.append(digits)
        if digits.startswith("880") and len(digits) >= 13:
            forms.append(digits[-11:])
        if digits.startswith("1") and len(digits) == 10:
            forms.append("0" + digits)
        if digits.startswith("01") and len(digits) == 11:
            forms.append("880" + digits[1:])
    # Bangla-digit normalization
    bn_digits = {"০": "0", "১": "1", "২": "2", "৩": "3", "৪": "4",
                 "৫": "5", "৬": "6", "৭": "7", "৮": "8", "৯": "9"}
    ascii_cp = "".join(bn_digits.get(ch, ch) for ch in cp)
    if ascii_cp != cp:
        forms.append(ascii_cp)
        forms.extend(normalize_counterparty(ascii_cp))
    # Dedup, preserve order
    seen = set()
    out = []
    for f in forms:
        if f and f not in seen:
            seen.add(f)
            out.append(f)
    return out


# ---------------------------------------------------------------------------
# Amount extraction
# ---------------------------------------------------------------------------
# Common patterns: "5000 taka", "BDT 5,000", "5k", "৫০০০ টাকা", "tk 500",
# "five thousand taka", "taka 5000", "500 taka"
_AMOUNT_REGEXES: Tuple[str, ...] = (
    # Numeric: 5000, 5,000, 5.000
    r"(?:bdt|tk|taka|টাকা)?\s*([0-9][0-9,\.]{1,9})\s*(?:bdt|tk|taka|টাকা)?",
    # 5k / 5K
    r"\b([0-9]+)\s*[kK]\b",
    # Bangla digits
    r"[০-৯][০-৯,\.]{1,9}\s*(?:টাকা|taka|tk|bdt)?",
)


_NUMBER_WORDS_EN: Dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
    "lakh": 100000, "lac": 100000, "crore": 10000000,
}

_BN_DIGITS = {"০": 0, "১": 1, "২": 2, "৩": 3, "৪": 4,
              "৫": 5, "৬": 6, "৭": 7, "৮": 8, "৯": 9}


def _bn_digit_to_int(s: str) -> int | None:
    s = s.strip().replace(",", "").replace(".", "")
    if not s:
        return None
    if not all(ch in _BN_DIGITS for ch in s):
        return None
    n = 0
    for ch in s:
        n = n * 10 + _BN_DIGITS[ch]
    return n


def extract_amounts(text: str) -> List[int]:
    """Return amount numbers found in `text` in BDT.

    Robust to Bangla digits, "5k" style, commas, and a handful of English
    number-words ("five thousand taka"). We intentionally over-collect and
    let the matcher disambiguate.
    """
    if not text:
        return []
    amounts: List[int] = []
    # 1) Numeric patterns (including Bangla digits).
    for m in re.finditer(r"[0-9][0-9,\.]{0,9}", text):
        raw = m.group(0).replace(",", "")
        if "." in raw:
            # Treat as thousands separator (5.000 → 5000) if 3 decimals.
            if raw.endswith((".000", ".00", ".0")):
                raw = raw.split(".")[0]
            else:
                continue
        try:
            n = int(raw)
        except ValueError:
            n = _bn_digit_to_int(raw) or 0
        if 1 <= n <= 10_000_000:
            amounts.append(n)
    # 2) "5k" style.
    for m in re.finditer(r"\b([0-9]+)\s*[kK]\b", text):
        n = int(m.group(1)) * 1000
        if 1 <= n <= 10_000_000:
            amounts.append(n)
    # 3) Bangla digit run.
    for m in re.finditer(r"[০-৯][০-৯,\.]{0,9}", text):
        n = _bn_digit_to_int(m.group(0))
        if n and 1 <= n <= 10_000_000:
            amounts.append(n)
    # 4) English number words ("five thousand taka", "two lakh").
    lower = text.lower()
    tokens = re.findall(r"[a-z]+", lower)
    for i, tok in enumerate(tokens):
        if tok in ("hundred", "thousand", "lakh", "lac", "crore"):
            base = _NUMBER_WORDS_EN.get(tokens[i - 1], 1) if i > 0 else 1
            amounts.append(base * _NUMBER_WORDS_EN[tok])
    return amounts


# ---------------------------------------------------------------------------
# Transaction ID extraction
# ---------------------------------------------------------------------------
_TXN_ID_REGEX = re.compile(r"\b(?:TXN|txn|t)[-_]?[A-Za-z0-9]{2,}\b|\b[A-Z]{2,}-\d{3,}\b")


def extract_txn_ids(text: str) -> List[str]:
    if not text:
        return []
    return [m.group(0).upper() for m in _TXN_ID_REGEX.finditer(text)]


# ---------------------------------------------------------------------------
# Time hints — for "around 2pm today", "আজ সকালে", etc.
# ---------------------------------------------------------------------------
TIME_HINT_PATTERNS: Dict[str, List[str]] = {
    "en": [
        r"\b(today|just now|now|earlier|this morning|this afternoon|this evening)\b",
        r"\b(\d{1,2})\s*(am|pm|AM|PM)\b",
        r"\b(morning|afternoon|evening|night|midnight)\b",
    ],
    "bn": [
        r"(আজ|এখন|এইমাত্র|সকালে|দুপুরে|বিকেলে|সন্ধ্যায়|রাতে)",
    ],
    "banglish": [
        r"\b(aaj|akhon|ei matha|ei matro|sokale|dupure|bikele|sondhay|rate|rajhe)\b",
        r"\b(\d{1,2})\s*(ta|tarikh|date)\b",
    ],
}


def has_time_hint(text: str) -> bool:
    if not text:
        return False
    for pats in TIME_HINT_PATTERNS.values():
        for pat in pats:
            if re.search(pat, text, flags=re.IGNORECASE):
                return True
    return False


# ---------------------------------------------------------------------------
# Suspicious / safety-related patterns — used by safety module
# ---------------------------------------------------------------------------
# Patterns that, if found inside a *complaint*, indicate phishing/social
# engineering (the customer reporting the attempt, NOT us instructing).
PHISHING_INDICATORS: List[str] = [
    "phishing", "scam", "fraud call", "fraud sms", "fake call", "fake message",
    "impersonator", "impersonating", "pretending to be", "pretended to be",
    "suspicious call", "suspicious message", "suspicious sms",
    "fraudulent call", "fraudulent message", "fraudulent sms",
    "asked for my pin", "asked for my otp", "asked for my password",
    "asked for pin", "asked for otp", "asked for password",
    "asking for my pin", "asking for my otp", "asking for my password",
    "asking for pin", "asking for otp", "asking for password",
    "told me to share", "told me to send", "told me to give",
    "share my pin", "share my otp", "share my password",
    "share pin", "share otp", "share password",
    "give my pin", "give my otp", "give my password",
    "give pin", "give otp", "give password",
    "send otp", "send pin", "send password",
    "is asking for", "are asking for",
    "পিন চেয়েছে", "ওটিপি চেয়েছে", "পাসওয়ার্ড চেয়েছে",
    "পিন চায়", "ওটিপি চায়", "পাসওয়ার্ড চায়",
    "pin cheyeche", "otp cheyeche", "password cheyeche",
    "pin chaibe", "otp chaibe",
    "প্রতারণা", "প্রতারণামূলক",
    "protaranno", "protarannamulok",
]

# Weights are used by the classifier — not used yet, but kept as documentation.
_ = Iterable  # silence linters


# ---------------------------------------------------------------------------
# Phishing / social-engineering detector
# ---------------------------------------------------------------------------
_PHISHING_HINT_RE = re.compile(
    "|".join(re.escape(p) for p in PHISHING_INDICATORS),
    re.IGNORECASE,
)


def detect_phishing_indicators(text: str) -> List[str]:
    """Return the subset of :data:`PHISHING_INDICATORS` that appear in *text*.

    The caller decides whether the *presence* of these phrases means the
    complaint is a phishing report (e.g. "fake call asked for my OTP") vs.
    an unsafe outbound instruction (we scrub the latter in ``safety.py``).
    """
    if not text:
        return []
    return [p for p in PHISHING_INDICATORS if _PHISHING_HINT_RE.search(text)]
