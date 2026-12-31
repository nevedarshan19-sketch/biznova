"""Zero-cost, multilingual voice assistant engine for BizNova.

This module contains the deterministic, tenant-scoped building blocks used by the
floating assistant and its optional browser speech layer:

* ``BusinessDataService`` - read-only reports built from the active tenant's
  existing sales, payments, purchases, expenses, products and GST records.
* ``ConversationEngine`` - language-aware text processing and deterministic
  answers for English, Hindi, Marathi and Hinglish.
* Number/currency and speech-text helpers shared by browser TTS and local Piper.

No external API is called from this module. Recurring software/API cost is ₹0.
Financial actions are never executed here: every action request is refused with
a clear explanation that the user must complete and confirm it in the relevant
BizNova form.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from app.services import assistant as legacy
from app.services import tenancy
from app.services.money import format_money

SUPPORTED_LANGUAGES = ("auto", "en-IN", "hi-IN", "mr-IN", "hi-Latn")
SPOKEN_LANGUAGES = ("en-IN", "hi-IN", "mr-IN", "hi-Latn")
LANGUAGE_LABELS = {
    "auto": "Auto detect",
    "en-IN": "English (India)",
    "hi-IN": "हिन्दी (Hindi)",
    "mr-IN": "मराठी (Marathi)",
    "hi-Latn": "Hinglish",
}
DEFAULT_LANGUAGE = "en-IN"
MAX_SPEECH_CHARS = 1500

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_HINGLISH_RE = re.compile(
    r"\b(aaj|kal|mahine|mahina|mera|meri|mere|kitna|kitni|kitne|hua|hui|hue|hain|hai|nahi|nhi|"
    r"batao|bataiye|samjhao|samjho|kaise|kaisa|kaisi|kya|kyun|kyunki|kaun|kahaan|kaha|kab|"
    r"aur|lekin|par|bhai|ji|aapka|aapki|apna|apni|bikne|bika|biki|bikri|munafa|kharcha|"
    r"udhar|baki|baaki|rupaye|paise|dukaan|maal|samaan|sabse|zyada|kam|becha|kharida|"
    r"chahiye|karna|karo|raha|rahi|rahe|tha|thi|namaste|shukriya|dhanyawad|theek|accha)\b",
    re.IGNORECASE,
)
_MARATHI_DEVANAGARI_RE = re.compile(
    r"(?<![\u0900-\u097F])(?:आहे|आहेत|नाही|किती|कसा|कशी|कसे|काय|माझ|तुमच|आमच|विक्री|खरेदी|नफा|फायदा|साठा|"
    r"महिन्या|महिन्यात|आठवड्या|आठवड्यात|गेल्या|नोंद|सांगा|दाखवा|थकीत|रोख|वसुली|"
    r"वस्तू|एकूण|कुठे|केव्हा|हवे|पाहिजे|झाली|झाले|रुपयांची|कोणता|कोणती|आजच|उद्याच|कालच)"
)
_MARATHI_LATIN_RE = re.compile(
    r"\b(kiti|kasa|kase|kay|ahe|ahet|majha|majhi|majhya|tumcha|amcha|dukan|vikri|kharch|"
    r"nafa|fayda|satha|mahinyat|aathvadya|gelya|nond|sanga|dakhav|thakit|rokh|jama|kharidi|"
    r"vastu|ekun|kuthe|kevha|pahije|zali|zale|rupaye)\b",
    re.IGNORECASE,
)
_GUIDE_QUESTION_RE = re.compile(
    r"(how\s+(?:do|can|should|to)\b|where\s+(?:do|is|are)\b|kaise\s+(?:kar|kare|karna|hoti|hota)|"
    r"kase\s+(?:kar|karte|karnar)|कैसे|कसे|कशी|कसा|कुठे|कहाँ|कहा|tarika|तरीका|पद्धत)"
)
_ACTION_RE = re.compile(
    r"\b(?:record|add|create|delete|remove|update|edit|change|mark|set|cancel|void|refund|"
    r"send|email|whatsapp|pay|collect|adjust|increase|decrease|reconcile|issue|archive|restock|"
    r"file|submit|make|apply|write\s+off|close|reopen|modify|insert|save|flag|bana(?:o|do)?|"
    r"karo|kar\s+do|jama\s+karo|hata(?:o|do)|badal(?:o|do)|bhejo|mark\s+karo|add\s+karo)\b|"
    r"(?:दर्ज|जोड़|जोड़ें|बनाएं|बनाओ|हटाएं|हटाओ|मिटाएं|अपडेट|बदल|मार्क|भुगतान\s+करो|रिकॉर्ड|"
    r"रिफंड|वॉइड|भेजो|जमा\s+करो|नोंद|जोडा|जोडणे|काढा|काढणे|बदला|बदलणे|जमा\s+करा|पाठवा|"
    r"नोंदणी|जोडले)",
    re.IGNORECASE,
)
_ACTION_QUESTION_RE = re.compile(
    r"\b(?:can|could|would|will)\s+you\s+(?:please\s+)?|\bplease\s+|\b(?:i\s+(?:want|need)\s+(?:you\s+)?to)\b|"
    r"\b(?:confirm(?:\s+and)?|go\s+ahead|just|karo|kar\s+do|kardo|kar\s+dein|bhejo|hatao|badlo)\b|"
    r"(?:कर\s+दो|करो|करा|करून\s+टाका|हो\s+करो)",
    re.IGNORECASE,
)
_MARKET_RE = re.compile(
    r"\b(?:market\s+trends?|competitors?|competition|industry|e-?commerce|amazon|flipkart|"
    r"google\s+trends?|benchmark\w*)\b|(?:बाजार|बाजारातील|स्पर्धक|उद्योग|बाजारभाव)",
    re.IGNORECASE,
)

# --------------------------------------------------------------------------- language & text


def detect_language(text: str, preferred: str = "auto") -> str:
    """Detect one of the supported languages without calling any external service."""
    pref = (preferred or "auto").strip()
    if pref in SPOKEN_LANGUAGES:
        return pref
    sample = str(text or "")
    if _DEVANAGARI_RE.search(sample):
        return "mr-IN" if _MARATHI_DEVANAGARI_RE.search(sample) else "hi-IN"
    marathi_hits = len(_MARATHI_LATIN_RE.findall(sample))
    if marathi_hits >= 2:
        return "mr-IN"
    hinglish_hits = len(_HINGLISH_RE.findall(sample))
    words = [w for w in re.split(r"\s+", sample.strip()) if w]
    if hinglish_hits >= 2 or (hinglish_hits >= 1 and len(words) <= 7):
        return "hi-Latn"
    return DEFAULT_LANGUAGE


def language_label(code: str) -> str:
    return LANGUAGE_LABELS.get(code, "Auto")


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("’", "'").replace("‘", "'")).strip()


# --------------------------------------------------------------------------- money & speech text


_ZERO = {
    "en-IN": "zero",
    "hi-Latn": "zero",
    "hi-IN": "शून्य",
    "mr-IN": "शून्य",
}
_HUNDRED = {"en-IN": "hundred", "hi-Latn": "hundred", "hi-IN": "सौ", "mr-IN": "शे"}
_THOUSAND = {"en-IN": "thousand", "hi-Latn": "hazaar", "hi-IN": "हज़ार", "mr-IN": "हजार"}
_LAKH = {"en-IN": "lakh", "hi-Latn": "lakh", "hi-IN": "लाख", "mr-IN": "लाख"}
_CRORE = {"en-IN": "crore", "hi-Latn": "crore", "hi-IN": "करोड़", "mr-IN": "कोटी"}
_RUPEES = {"en-IN": "rupees", "hi-Latn": "rupaye", "hi-IN": "रुपये", "mr-IN": "रुपये"}
_PAISE = {"en-IN": "paise", "hi-Latn": "paise", "hi-IN": "पैसे", "mr-IN": "पैसे"}
_AND = {"en-IN": "and", "hi-Latn": "aur", "hi-IN": "और", "mr-IN": "आणि"}
_MINUS = {"en-IN": "minus", "hi-Latn": "minus", "hi-IN": "माइनस", "mr-IN": "वजा"}

_EN_SMALL = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
]
_EN_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]

_HI_NUMBERS = [
    "शून्य", "एक", "दो", "तीन", "चार", "पाँच", "छह", "सात", "आठ", "नौ",
    "दस", "ग्यारह", "बारह", "तेरह", "चौदह", "पंद्रह", "सोलह", "सत्रह", "अठारह", "उन्नीस",
    "बीस", "इक्कीस", "बाईस", "तेईस", "चौबीस", "पच्चीस", "छब्बीस", "सत्ताईस", "अट्ठाईस", "उनतीस",
    "तीस", "इकतीस", "बत्तीस", "तैंतीस", "चौंतीस", "पैंतीस", "छत्तीस", "सैंतीस", "अड़तीस", "उनतालीस",
    "चालीस", "इकतालीस", "बयालीस", "तैंतालीस", "चवालीस", "पैंतालीस", "छियालीस", "सैंतालीस", "अड़तालीस", "उनचास",
    "पचास", "इक्यावन", "बावन", "तिरपन", "चौवन", "पचपन", "छप्पन", "सत्तावन", "अट्ठावन", "उनसठ",
    "साठ", "इकसठ", "बासठ", "तिरसठ", "चौंसठ", "पैंसठ", "छियासठ", "सड़सठ", "अड़सठ", "उनहत्तर",
    "सत्तर", "इकहत्तर", "बहत्तर", "तिहत्तर", "चौहत्तर", "पचहत्तर", "छिहत्तर", "सतहत्तर", "अठहत्तर", "उन्नासी",
    "अस्सी", "इक्यासी", "बयासी", "तिरासी", "चौरासी", "पचासी", "छियासी", "सत्तासी", "अट्ठासी", "नवासी",
    "नब्बे", "इक्यानवे", "बानवे", "तिरानवे", "चौरानवे", "पंचानवे", "छियानवे", "सत्तानवे", "अट्ठानवे", "निन्यानवे",
]

_MR_NUMBERS = [
    "शून्य", "एक", "दोन", "तीन", "चार", "पाच", "सहा", "सात", "आठ", "नऊ",
    "दहा", "अकरा", "बारा", "तेरा", "चौदा", "पंधरा", "सोळा", "सतरा", "अठरा", "एकोणीस",
    "वीस", "एकवीस", "बावीस", "तेवीस", "चोवीस", "पंचवीस", "सव्वीस", "सत्तावीस", "अठ्ठावीस", "एकोणतीस",
    "तीस", "एकतीस", "बत्तीस", "तेहतीस", "चौतीस", "पस्तीस", "छत्तीस", "सदतीस", "अडतीस", "एकोणचाळीस",
    "चाळीस", "एक्केचाळीस", "बेचाळीस", "त्रेचाळीस", "चव्वेचाळीस", "पंचेचाळीस", "शेहेचाळीस", "सत्तेचाळीस", "अठ्ठेचाळीस", "एकोणपन्नास",
    "पन्नास", "एक्कावन्न", "बावन्न", "त्रेपन्न", "चौपन्न", "पंचावन्न", "छप्पन्न", "सत्तावन्न", "अठ्ठावन्न", "एकोणसाठ",
    "साठ", "एकसष्ट", "बासष्ट", "त्रेसष्ट", "चौसष्ट", "पासष्ट", "सहासष्ट", "सदुसष्ट", "अडुसष्ट", "एकोणसत्तर",
    "सत्तर", "एक्काहत्तर", "बाहत्तर", "त्र्याहत्तर", "चौऱ्याहत्तर", "पंच्याहत्तर", "शहात्तर", "सत्याहत्तर", "अठ्ठ्याहत्तर", "एकोणऐंशी",
    "ऐंशी", "एक्क्याऐंशी", "ब्याऐंशी", "त्र्याऐंशी", "चौऱ्याऐंशी", "पंच्याऐंशी", "शहाऐंशी", "सत्याऐंशी", "अठ्ठ्याऐंशी", "एकोणनव्वद",
    "नव्वद", "एक्क्याण्णव", "ब्याण्णव", "त्र्याण्णव", "चौऱ्याण्णव", "पंच्याण्णव", "शहाण्णव", "सत्त्याण्णव", "अठ्ठ्याण्णव", "नव्याण्णव",
]


def _lang_key(language: str) -> str:
    return language if language in SPOKEN_LANGUAGES else DEFAULT_LANGUAGE


def _below_100(n: int, language: str) -> str:
    n = max(0, min(99, int(n)))
    if language == "hi-IN":
        return _HI_NUMBERS[n]
    if language == "mr-IN":
        return _MR_NUMBERS[n]
    if n < 20:
        return _EN_SMALL[n]
    tens, ones = divmod(n, 10)
    return _EN_TENS[tens] + (f"-{_EN_SMALL[ones]}" if ones else "")


def _below_1000(n: int, language: str) -> str:
    n = int(n)
    if n < 100:
        return _below_100(n, language)
    hundreds, rem = divmod(n, 100)
    parts = []
    if language == "mr-IN":
        parts.append(f"{_below_100(hundreds, language)}{_HUNDRED[language]}")
    else:
        parts.append(f"{_below_100(hundreds, language)} {_HUNDRED[language]}")
    if rem:
        parts.append(_below_100(rem, language))
    return " ".join(parts)


def number_to_words(value: int, language: str = "en-IN") -> str:
    """Convert an integer to Indian-numbering words (crore/lakh/thousand)."""
    lang = _lang_key(language)
    n = int(value)
    if n == 0:
        return _ZERO[lang]
    negative = n < 0
    n = abs(n)
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, n = divmod(n, 1_000)
    parts: list[str] = []
    if crore:
        parts.append(f"{number_to_words(crore, lang)} {_CRORE[lang]}")
    if lakh:
        parts.append(f"{number_to_words(lakh, lang)} {_LAKH[lang]}")
    if thousand:
        parts.append(f"{number_to_words(thousand, lang)} {_THOUSAND[lang]}")
    if n:
        parts.append(_below_1000(n, lang))
    words = " ".join(part for part in parts if part)
    return f"{_MINUS[lang]} {words}" if negative else words


def amount_to_words(paise: int, language: str = "en-IN", currency: str = "INR") -> str:
    """Spoken-friendly money text, with Indian large-number words for INR."""
    lang = _lang_key(language)
    paise = int(paise or 0)
    if currency != "INR":
        whole, fraction = divmod(abs(paise), 100)
        sign = "-" if paise < 0 else ""
        return f"{sign}{whole:,}.{fraction:02d} {currency}"
    negative = paise < 0
    whole, fraction = divmod(abs(paise), 100)
    text = f"{number_to_words(whole, lang)} {_RUPEES[lang]}"
    if fraction:
        text += f" {_AND[lang]} {number_to_words(fraction, lang)} {_PAISE[lang]}"
    return f"{_MINUS[lang]} {text}" if negative else text


_CURRENCY_RE = re.compile(r"(?:₹|Rs\.?)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)")
_PERCENT_WORD = {"en-IN": "percent", "hi-Latn": "percent", "hi-IN": "प्रतिशत", "mr-IN": "टक्के"}


def _currency_repl(match: re.Match, lang: str) -> str:
    raw = match.group(1).replace(",", "")
    try:
        paise = int((Decimal(raw) * 100).quantize(Decimal("1")))
    except (InvalidOperation, ValueError):
        return match.group(0)
    return amount_to_words(paise, language=lang, currency="INR")


def prepare_speech_text(text: str, language: str = "en-IN") -> str:
    """Clean displayed answer text for TTS and expand rupee amounts to words.

    Browser speech engines differ in how they read Indian digit grouping, so
    converting currency to spoken words gives more predictable pronunciation
    for large amounts.
    """
    lang = _lang_key(language)
    cleaned = str(text or "")
    if not cleaned:
        return ""
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"[*_`#>]+", " ", cleaned)
    cleaned = cleaned.replace("•", ". ").replace("·", ". ").replace("→", ", ").replace("↓", " ").replace("↑", " ")
    cleaned = cleaned.replace("−", " minus " if lang in ("en-IN", "hi-Latn") else " वजा ")
    cleaned = cleaned.replace("—", ", ").replace("–", ", ")
    cleaned = _CURRENCY_RE.sub(lambda m: _currency_repl(m, lang), cleaned)
    cleaned = cleaned.replace("%", f" {_PERCENT_WORD[lang]} ")
    cleaned = re.sub(r"(?m)^\s*[-*]\s+", ". ", cleaned)
    cleaned = re.sub(r"\s*\n+\s*", ". ", cleaned)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"\.{2,}", ".", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if len(cleaned) > MAX_SPEECH_CHARS:
        cut = cleaned[:MAX_SPEECH_CHARS]
        boundary = max(cut.rfind("."), cut.rfind("?"), cut.rfind("!"), cut.rfind("।"))
        cleaned = cut[:boundary + 1] if boundary > int(MAX_SPEECH_CHARS * 0.55) else cut.rsplit(" ", 1)[0]
    return cleaned + ("" if cleaned.endswith((".", "?", "!", "।")) else ".")


# --------------------------------------------------------------------------- business data service


class BusinessDataService:
    """Read-only, tenant-scoped access to BizNova's existing report functions."""

    def __init__(self, context: dict | None = None):
        self.ctx = context or legacy.build_context()

    @property
    def currency(self) -> str:
        return self.ctx["currency"]

    def money(self, paise: int) -> str:
        return format_money(int(paise or 0), self.currency)

    def _metrics(self, period: str | None) -> dict:
        return legacy._metrics(self.ctx, period)

    def resolved_period(self, period: str | None) -> str:
        start, end, key, _label = legacy._period_range(period, self.ctx["today"])
        return key

    def sales(self, period: str | None = None) -> dict:
        m = self._metrics(period)
        return {
            "period": m["key"], "start": m["start"], "end": m["end"],
            "revenue_paise": m["revenue_paise"], "sales_count": m["sales_count"],
            "items_sold": m["items_sold"], "average_sale_paise": m["average_sale_paise"],
            "collections_paise": m["collections_paise"], "collection_count": m["collection_count"],
        }

    def expenses(self, period: str | None = None) -> dict:
        m = self._metrics(period)
        return {
            "period": m["key"], "start": m["start"], "end": m["end"],
            "expenses_paise": m["expenses_paise"], "expense_count": m["expense_count"],
            "top_categories": list(m["top_expense_categories"]),
        }

    def inventory(self) -> dict:
        st = legacy._stock(self.ctx)
        return {
            "active_products": st["active_products"],
            "in_stock": st["in_stock"],
            "low_stock": st["low_stock"],
            "out_of_stock": st["out_of_stock"],
            "low_items": [
                {"name": p.name, "stock": p.current_stock, "threshold": p.low_stock_threshold, "unit": p.unit}
                for p in st["low_items"][:8]
            ],
            "out_items": [
                {"name": p.name, "stock": p.current_stock, "threshold": p.low_stock_threshold, "unit": p.unit}
                for p in st["out_items"][:8]
            ],
        }

    def profit(self, period: str | None = None) -> dict:
        m = self._metrics(period)
        return {
            "period": m["key"], "start": m["start"], "end": m["end"],
            "revenue_paise": m["revenue_paise"], "purchases_paise": m["purchases_paise"],
            "expenses_paise": m["expenses_paise"], "surplus_paise": m["estimated_surplus_paise"],
            "collections_paise": m["collections_paise"],
        }

    def cash(self, period: str | None = None) -> dict:
        m = self._metrics(period)
        r = legacy._receivables(self.ctx)
        return {
            "period": m["key"], "start": m["start"], "end": m["end"],
            "cash_paise": m["cash_paise"], "cash_count": m["cash_count"],
            "upi_paise": m["upi_paise"], "upi_count": m["upi_count"],
            "other_paise": m["other_paise"], "other_count": m["other_count"],
            "collections_paise": m["collections_paise"], "collection_count": m["collection_count"],
            "receivables_paise": r["total_paise"], "receivables_count": r["count"],
        }

    def receivables(self) -> dict:
        r = legacy._receivables(self.ctx)
        return {
            "total_paise": r["total_paise"], "count": r["count"],
            "unpaid_count": r["unpaid_count"], "partial_count": r["partial_count"],
            "top": [
                {
                    "invoice_no": s.invoice_no or s.reference,
                    "customer": s.customer_name or "",
                    "balance_paise": int(s.total_paise) - int(s.amount_paid_paise),
                }
                for s in r["top"][:5]
            ],
        }

    def gst(self) -> dict | None:
        g = legacy._gst(self.ctx)
        if not g:
            return None
        return {
            "from": g["from"], "to": g["to"],
            "outward_taxable_paise": g["outward_taxable_paise"],
            "output_tax_paise": g["output_tax_paise"],
            "itc_eligible_paise": g["itc_eligible_paise"],
            "net_tax_payable_paise": g["net_tax_payable_paise"],
        }

    def summary(self, period: str | None = None) -> dict:
        m = self._metrics(period or "month")
        r = legacy._receivables(self.ctx)
        st = legacy._stock(self.ctx)
        return {
            "period": m["key"], "start": m["start"], "end": m["end"],
            "revenue_paise": m["revenue_paise"], "sales_count": m["sales_count"],
            "collections_paise": m["collections_paise"],
            "purchases_paise": m["purchases_paise"], "expenses_paise": m["expenses_paise"],
            "surplus_paise": m["estimated_surplus_paise"],
            "receivables_paise": r["total_paise"], "receivables_count": r["count"],
            "active_products": st["active_products"], "in_stock": st["in_stock"],
            "low_stock": st["low_stock"], "out_of_stock": st["out_of_stock"],
        }


# --------------------------------------------------------------------------- conversation engine


_PERIOD_PHRASES = {
    "today": {"hi-IN": "आज", "mr-IN": "आज", "hi-Latn": "aaj", "en-IN": "today"},
    "yesterday": {"hi-IN": "कल", "mr-IN": "काल", "hi-Latn": "kal", "en-IN": "yesterday"},
    "week": {"hi-IN": "इस सप्ताह", "mr-IN": "या आठवड्यात", "hi-Latn": "is hafte", "en-IN": "this week"},
    "last_week": {"hi-IN": "पिछले सप्ताह", "mr-IN": "गेल्या आठवड्यात", "hi-Latn": "pichhle hafte", "en-IN": "last week"},
    "month": {"hi-IN": "इस महीने", "mr-IN": "या महिन्यात", "hi-Latn": "is mahine", "en-IN": "this month"},
    "last_month": {"hi-IN": "पिछले महीने", "mr-IN": "गेल्या महिन्यात", "hi-Latn": "pichhle mahine", "en-IN": "last month"},
    "7d": {"hi-IN": "पिछले 7 दिनों में", "mr-IN": "गेल्या 7 दिवसांत", "hi-Latn": "pichhle 7 din", "en-IN": "last 7 days"},
    "30d": {"hi-IN": "पिछले 30 दिनों में", "mr-IN": "गेल्या 30 दिवसांत", "hi-Latn": "pichhle 30 din", "en-IN": "last 30 days"},
}


def detect_period(text: str) -> str | None:
    t = normalize_text(text).lower()
    if re.search(r"(?:\blast\s+month\b|\bprevious\s+month\b|\bpichhle\s+mahine\b|\bपिछले\s+महीन|\bगेल्या\s+महिन्यात|\bमागील\s+महिन)", t):
        return "last_month"
    if re.search(r"(?:\blast\s+week\b|\bprevious\s+week\b|\bpichhle\s+hafte\b|\bपिछले\s+सप्ताह|\bगेल्या\s+आठवड्यात|\bमागील\s+आठवड)", t):
        return "last_week"
    if re.search(r"(?:\blast|past)\s+7\s+days?\b|\b7[\s-]?days?\b|\b7\s*दिन|\b7\s*दिवस", t):
        return "7d"
    if re.search(r"(?:\blast|past)\s+30\s+days?\b|\b30[\s-]?days?\b|\b30\s*दिन|\b30\s*दिवस", t):
        return "30d"
    if re.search(r"\byesterday\b|\bkal\b|(?:^|\s)कल(?:\s|$|[,.!?])|(?:^|\s)काल(?:\s|$|[,.!?])", t):
        return "yesterday"
    if re.search(r"\btoday(?:'s|s)?\b|\btodays?\b|\baaj\b|(?:^|\s)आज(?:\s|$|[,.!?])|आजच", t):
        return "today"
    if re.search(r"\bthis\s+week\b|\bweek\b|\bhafte\b|\bhafta\b|\bसप्ताह\b|\bहफ्ते\b|\bहफ्ता\b|\bआठवडा\b|\bआठवड्यात\b", t):
        return "week"
    if re.search(r"\bthis\s+month\b|\bmonth\b|\bmahine\b|\bmahina\b|\bमहीने\b|\bमहीना\b|\bमहिना\b|\bमहिन्यात\b|\bमहिन्या\b", t):
        return "month"
    return None


_INTENT_PATTERNS = (
    ("inventory", re.compile(
        r"\b(?:stock|inventory|low\s+stock|out\s+of\s+stock|restock|reorder|sold\s+out|satha|maal|samaan)\b|"
        r"(?:स्टॉक|इन्वेंटरी|माल|साठा|कम\s+स्टॉक|कमी\s+साठा|साठा\s+संपला|स्टॉक\s+खत्म|खत्म\s+हो\s+गया)", re.IGNORECASE)),
    ("expenses", re.compile(
        r"\b(?:expenses?|spen[dt]|spending|outgoings?|costs?|kharcha?|kharch)\b|"
        r"(?:खर्च|खर्चे|व्यय|खर्चा)", re.IGNORECASE)),
    ("profit", re.compile(
        r"\b(?:profit\w*|surplus|margin\w*|earnings?|munafa|nafa|fayda|bachat)\b|"
        r"(?:मुनाफ़ा|मुनाफा|लाभ|प्रॉफिट|नफा|फायदा|बचत|अधिशेष)", re.IGNORECASE)),
    ("sales", re.compile(
        r"\b(?:sales?|revenue|turnover|invoiced?|sold|bikri|becha|biki|bika)\b|"
        r"(?:बिक्री|बिकवाली|राजस्व|बेचा|बिका|विक्री|उत्पन्न|विकले|विकली)", re.IGNORECASE)),
    ("cash", re.compile(
        r"\b(?:cash|collections?|collected|receipts?|payments?\s+received|paise|paisa)\b|"
        r"(?:नकद|कैश|वसूली|प्राप्त|रोख|जमा|वसुली)", re.IGNORECASE)),
    ("receivables", re.compile(
        r"\b(?:outstanding|unpaid|receivables?|dues?|baki|baaki|udhar|owe|owes|owing)\b|"
        r"(?:बकाया|उधार|अवैतनिक|थकीत|येणे|उधारी|बाकी)", re.IGNORECASE)),
    ("gst", re.compile(
        r"\b(?:gst|gstr|tax\s+payable|input\s+tax|itc)\b|(?:जीएसटी|जीएसटी|कर\s+देय|इनपुट\s+टैक्स)", re.IGNORECASE)),
    ("summary", re.compile(
        r"\b(?:summary|overview|snapshot|business\s+status|performance|overall)\b|"
        r"(?:सारांश|सार|स्थिति|आढावा|स्थिती|एकूण)", re.IGNORECASE)),
)


def _word(key: str, lang: str) -> str:
    table = {
        "invoice": {"hi-IN": "इनवॉइस", "mr-IN": "इनव्हॉइस", "hi-Latn": "invoice", "en-IN": "invoice"},
        "invoices": {"hi-IN": "इनवॉइस", "mr-IN": "इनव्हॉइस", "hi-Latn": "invoice", "en-IN": "invoices"},
        "invoice_plural": {"hi-IN": "इनवॉइस", "mr-IN": "इनव्हॉइस", "hi-Latn": "invoice", "en-IN": "invoices"},
        "entry": {"hi-IN": "एंट्री", "mr-IN": "नोंदी", "hi-Latn": "entry", "en-IN": "entries"},
        "unit": {"hi-IN": "यूनिट", "mr-IN": "युनिट", "hi-Latn": "unit", "en-IN": "units"},
        "product": {"hi-IN": "उत्पाद", "mr-IN": "उत्पाद", "hi-Latn": "product", "en-IN": "products"},
        "in_stock": {"hi-IN": "स्टॉक में", "mr-IN": "साठ्यात", "hi-Latn": "in stock", "en-IN": "in stock"},
        "low": {"hi-IN": "कम स्टॉक", "mr-IN": "कमी साठा", "hi-Latn": "low stock", "en-IN": "low stock"},
        "out": {"hi-IN": "स्टॉक खत्म", "mr-IN": "साठा संपला", "hi-Latn": "out of stock", "en-IN": "out of stock"},
    }
    return table[key][lang]


class ConversationEngine:
    """Deterministic multilingual assistant with no paid dependency."""

    def __init__(self, data_service: BusinessDataService | None = None):
        self.data = data_service or BusinessDataService()

    def _result(self, lang: str, intent: str, answer: str, *, source: str = "local",
                suggestions: list[str] | None = None, **extra) -> dict:
        text = answer[:legacy.MAX_ANSWER_CHARS]
        return {
            "intent": intent,
            "source": source,
            "language": lang,
            "answer": text,
            "speech_text": prepare_speech_text(text, lang),
            "suggestions": suggestions or self._suggestions(lang),
            "tools_used": [],
            "tokens_in": 0,
            "tokens_out": 0,
            "engine": "local",
            "zero_cost": True,
            "executes_financial_actions": False,
            **extra,
        }

    def _suggestions(self, lang: str) -> list[str]:
        return {
            "hi-IN": ["आज की बिक्री", "इस महीने का खर्च", "कम स्टॉक", "इस महीने का मुनाफ़ा"],
            "mr-IN": ["आजची विक्री", "या महिन्यातील खर्च", "कमी साठा", "या महिन्यातील नफा"],
            "hi-Latn": ["Aaj ki sale", "Is mahine ka kharcha", "Low stock", "Is mahine ka profit"],
            "en-IN": list(legacy.QUICK_QUESTIONS[:4]),
        }.get(lang, list(legacy.QUICK_QUESTIONS[:4]))

    def _period(self, period: str, lang: str) -> str:
        return _PERIOD_PHRASES.get(period or "month", _PERIOD_PHRASES["month"])[lang]

    def _fmt(self, paise: int) -> str:
        return self.data.money(paise)

    def _items_line(self, items: list[dict], lang: str) -> str:
        if not items:
            return ""
        sep = ", "
        parts = []
        for item in items[:5]:
            stock_word = _word("unit", lang)
            parts.append(f"{item['name']} ({item['stock']} {stock_word})")
        return sep.join(parts)

    def _action_refusal(self, lang: str) -> dict:
        if lang == "hi-IN":
            answer = (
                "मैं केवल पढ़ सकता हूँ और इस असिस्टेंट से कोई वित्तीय बदलाव नहीं कर सकता। "
                "कोई रिकॉर्ड नहीं बदला गया है। भुगतान, बिक्री, रिफंड, स्टॉक या किसी भी वित्तीय कार्रवाई के लिए "
                "संबंधित BizNova पेज पर फ़ॉर्म भरें और पुष्टि (confirm) करें — बिना पुष्टि कुछ नहीं होता।"
            )
        elif lang == "mr-IN":
            answer = (
                "मी फक्त वाचू शकतो आणि या असिस्टंटमधून कोणताही आर्थिक बदल करू शकत नाही. "
                "कोणतीही नोंद बदललेली नाही. पेमेंट, विक्री, रिफंड, साठा किंवा इतर आर्थिक कृतीसाठी "
                "संबंधित BizNova पानावर फॉर्म भरा आणि खात्री (confirm) करा — खात्रीशिवाय काहीही होत नाही."
            )
        else:
            answer = (
                "Main sirf read-only hoon, koi financial change nahi kar sakta. "
                "Kuch bhi change nahi hua. Payment, sale, refund, stock ya kisi bhi financial action ke liye "
                "BizNova page par form bhar kar confirm karein — bina confirmation kuch nahi hota."
            )
        return self._result(
            lang, "action_refused", answer, source="safety",
            requires_confirmation=True, executes_financial_actions=False,
            suggestions=self._suggestions(lang),
        )

    def _market_unavailable(self, lang: str) -> dict:
        answers = {
            "hi-IN": "बाहरी बाजार, प्रतिस्पर्धी या समाचार डेटा यहाँ उपलब्ध नहीं है। मैं केवल इसी दुकान के दर्ज रिकॉर्ड पढ़ सकता हूँ; अपनी बिक्री या ट्रेंड पूछ सकते हैं।",
            "mr-IN": "बाह्य बाजार, स्पर्धक किंवा बातम्यांचा डेटा येथे उपलब्ध नाही. मी फक्त याच दुकानाच्या नोंदी वाचू शकतो; तुमची विक्री किंवा ट्रेंड विचारू शकता.",
            "hi-Latn": "Bahari market, competitor ya news data yahan available nahi hai. Main sirf isi dukaan ke records padh sakta hoon; apni sales ya trend pooch sakte hain.",
            "en-IN": legacy.MARKET_UNAVAILABLE_ANSWER,
        }
        return self._result(lang, "market_unavailable", answers[lang], source="safety")

    def _help_answer(self, lang: str) -> dict:
        if lang == "hi-IN":
            answer = (
                "नमस्ते! मैं BizNova का बिज़नेस असिस्टेंट हूँ। मैं आपकी बिक्री, खर्च, स्टॉक/इन्वेंटरी, "
                "अनुमानित मुनाफ़ा, नकद वसूली और बकाया का सारांश पढ़कर सुना सकता हूँ। "
                "पूछें: “आज की बिक्री”, “इस महीने का खर्च”, “कम स्टॉक” या “इस महीने का मुनाफ़ा”। "
                "मैं read-only हूँ और कोई वित्तीय कार्रवाई बिना पुष्टि नहीं करता।"
            )
            intent = "greeting"
        elif lang == "mr-IN":
            answer = (
                "नमस्कार! मी BizNova चा बिझनेस असिस्टंट आहे. मी तुमची विक्री, खर्च, साठा/इन्व्हेंटरी, "
                "अंदाजित नफा, रोख वसुली आणि थकीत रक्कम वाचून सांगू शकतो. "
                "विचारा: “आजची विक्री”, “या महिन्यातील खर्च”, “कमी साठा” किंवा “या महिन्यातील नफा”. "
                "मी read-only आहे आणि खात्रीशिवाय कोणतीही आर्थिक कृती करत नाही."
            )
            intent = "greeting"
        elif lang == "hi-Latn":
            answer = (
                "Namaste! Main BizNova ka business assistant hoon. Main aapki sales, expenses, stock/inventory, "
                "estimated profit, cash collection aur outstanding ka summary padh kar bata sakta hoon. "
                "Poochhiye: “Aaj ki sale”, “Is mahine ka kharcha”, “Low stock” ya “Is mahine ka profit”. "
                "Main read-only hoon aur bina confirmation koi financial action nahi karta."
            )
            intent = "greeting"
        else:
            return self._result("en-IN", "help", legacy.guide_answer(None), source="guide",
                                suggestions=self._suggestions("en-IN"))
        return self._result(lang, intent, answer, source="local")

    def _answer_sales(self, period: str | None, lang: str) -> dict:
        d = self.data.sales(period)
        rev, coll = self._fmt(d["revenue_paise"]), self._fmt(d["collections_paise"])
        p = self._period(d["period"], lang)
        if lang == "hi-IN":
            answer = (
                f"{p} बिक्री राजस्व {rev} रहा — {d['sales_count']} इनवॉइस और {d['items_sold']} यूनिट। "
                "यह GST सहित इनवॉइस राजस्व है, नकद वसूली नहीं। "
                f"इसी अवधि में वसूली {coll} रही।"
            )
        elif lang == "mr-IN":
            answer = (
                f"{p} विक्री उत्पन्न {rev} — {d['sales_count']} इनव्हॉइस आणि {d['items_sold']} युनिट. "
                "हे GSTसह इनव्हॉइस उत्पन्न आहे, रोख वसुली नाही. "
                f"त्याच कालावधीत वसुली {coll} झाली."
            )
        else:
            answer = (
                f"{p} sales revenue {rev} rahi — {d['sales_count']} invoice aur {d['items_sold']} unit. "
                "Ye GST ke saath invoiced revenue hai, cash collection nahi. "
                f"Isi period me collection {coll} rahi."
            )
        return self._result(lang, "sales", answer, report=d)

    def _answer_expenses(self, period: str | None, lang: str) -> dict:
        d = self.data.expenses(period)
        amt = self._fmt(d["expenses_paise"])
        p = self._period(d["period"], lang)
        cats = d["top_categories"]
        cat_line = ""
        if cats:
            def cat_text(c):
                label = c.get("category") or "Other"
                return f"{label} {self._fmt(c['total_paise'])}"
            if lang == "hi-IN":
                cat_line = " सबसे बड़े खर्च: " + ", ".join(cat_text(c) for c in cats[:3]) + "।"
            elif lang == "mr-IN":
                cat_line = " सर्वात मोठे खर्च: " + ", ".join(cat_text(c) for c in cats[:3]) + "."
            else:
                cat_line = " Sabse bade kharch: " + ", ".join(cat_text(c) for c in cats[:3]) + "."
        if lang == "hi-IN":
            answer = f"{p} खर्च {amt} रहे — {d['expense_count']} सक्रिय एंट्री।{cat_line}"
        elif lang == "mr-IN":
            answer = f"{p} खर्च {amt} — {d['expense_count']} सक्रिय नोंदी.{cat_line}"
        else:
            answer = f"{p} expenses {amt} rahe — {d['expense_count']} active entry.{cat_line}"
        return self._result(lang, "expenses", answer, report=d)

    def _answer_inventory(self, lang: str) -> dict:
        d = self.data.inventory()
        low_names = self._items_line(d["low_items"], lang)
        out_names = self._items_line(d["out_items"], lang)
        if lang == "hi-IN":
            answer = (
                f"सक्रिय उत्पाद {d['active_products']}: {d['in_stock']} स्टॉक में, "
                f"{d['low_stock']} कम स्टॉक, {d['out_of_stock']} स्टॉक खत्म।"
            )
            if out_names:
                answer += f" स्टॉक खत्म: {out_names}।"
            if low_names:
                answer += f" कम स्टॉक: {low_names}।"
        elif lang == "mr-IN":
            answer = (
                f"सक्रिय उत्पाद {d['active_products']}: {d['in_stock']} साठ्यात, "
                f"{d['low_stock']} कमी साठा, {d['out_of_stock']} साठा संपला."
            )
            if out_names:
                answer += f" साठा संपला: {out_names}."
            if low_names:
                answer += f" कमी साठा: {low_names}."
        else:
            answer = (
                f"Active products {d['active_products']}: {d['in_stock']} in stock, "
                f"{d['low_stock']} low stock, {d['out_of_stock']} out of stock."
            )
            if out_names:
                answer += f" Out of stock: {out_names}."
            if low_names:
                answer += f" Low stock: {low_names}."
        return self._result(lang, "stock_summary", answer, report=d)

    def _answer_profit(self, period: str | None, lang: str) -> dict:
        d = self.data.profit(period)
        p = self._period(d["period"], lang)
        rev, purch, exp = self._fmt(d["revenue_paise"]), self._fmt(d["purchases_paise"]), self._fmt(d["expenses_paise"])
        surplus, coll = self._fmt(d["surplus_paise"]), self._fmt(d["collections_paise"])
        if lang == "hi-IN":
            answer = (
                f"{p} अनुमानित ऑपरेटिंग सरप्लस {surplus} = बिक्री राजस्व {rev} − खरीद {purch} − खर्च {exp}। "
                "यह औपचारिक लेखांकन मुनाफ़ा नहीं, प्रबंधन अनुमान है। "
                f"इसी अवधि में वसूली {coll} रही।"
            )
        elif lang == "mr-IN":
            answer = (
                f"{p} अंदाजित ऑपरेटिंग अधिशेष {surplus} = विक्री उत्पन्न {rev} − खरेदी {purch} − खर्च {exp}. "
                "हा औपचारिक लेखा नफा नाही, व्यवस्थापन अंदाज आहे. "
                f"त्याच कालावधीत वसुली {coll} झाली."
            )
        else:
            answer = (
                f"{p} estimated operating surplus {surplus} = sales revenue {rev} − purchases {purch} − expenses {exp}. "
                "Ye formal accounting profit nahi, management estimate hai. "
                f"Isi period me collection {coll} rahi."
            )
        return self._result(lang, "profit", answer, report=d)

    def _answer_cash(self, period: str | None, lang: str) -> dict:
        d = self.data.cash(period)
        p = self._period(d["period"], lang)
        cash, upi, other = self._fmt(d["cash_paise"]), self._fmt(d["upi_paise"]), self._fmt(d["other_paise"])
        coll, out = self._fmt(d["collections_paise"]), self._fmt(d["receivables_paise"])
        if lang == "hi-IN":
            answer = (
                f"{p} नकद वसूली {cash} ({d['cash_count']} भुगतान), UPI/ऑनलाइन {upi}, अन्य {other}; "
                f"कुल वसूली {coll} ({d['collection_count']} भुगतान)। "
                f"बकाया इनवॉइस {out} ({d['receivables_count']} इनवॉइस)।"
            )
        elif lang == "mr-IN":
            answer = (
                f"{p} रोख वसुली {cash} ({d['cash_count']} पेमेंट), UPI/ऑनलाइन {upi}, इतर {other}; "
                f"एकूण वसुली {coll} ({d['collection_count']} पेमेंट). "
                f"थकीत इनव्हॉइस {out} ({d['receivables_count']} इनव्हॉइस)."
            )
        else:
            answer = (
                f"{p} cash collection {cash} ({d['cash_count']} payment), UPI/online {upi}, other {other}; "
                f"total collection {coll} ({d['collection_count']} payment). "
                f"Outstanding invoices {out} ({d['receivables_count']} invoice)."
            )
        return self._result(lang, "cash_summary", answer, report=d)

    def _answer_receivables(self, lang: str) -> dict:
        d = self.data.receivables()
        total = self._fmt(d["total_paise"])
        top_line = ""
        if d["top"]:
            chunks = []
            for row in d["top"][:3]:
                who = f" — {row['customer']}" if row["customer"] else ""
                chunks.append(f"{row['invoice_no']}{who}: {self._fmt(row['balance_paise'])}")
            if lang == "hi-IN":
                top_line = " सबसे बड़े बकाया: " + "; ".join(chunks) + "।"
            elif lang == "mr-IN":
                top_line = " सर्वात मोठी थकीत: " + "; ".join(chunks) + "."
            else:
                top_line = " Sabse bade outstanding: " + "; ".join(chunks) + "."
        if lang == "hi-IN":
            answer = (
                f"कुल बकाया {total} है — {d['count']} इनवॉइस ({d['unpaid_count']} पूरी तरह अवैतनिक, "
                f"{d['partial_count']} आंशिक)।{top_line} मैं read-only हूँ, इनवॉइस को पेड मार्क नहीं कर सकता।"
            )
        elif lang == "mr-IN":
            answer = (
                f"एकूण थकीत {total} — {d['count']} इनव्हॉइस ({d['unpaid_count']} पूर्ण थकीत, "
                f"{d['partial_count']} अंशतः).{top_line} मी read-only आहे, इनव्हॉइस paid म्हणून मार्क करू शकत नाही."
            )
        else:
            answer = (
                f"Total outstanding {total} hai — {d['count']} invoice ({d['unpaid_count']} unpaid, "
                f"{d['partial_count']} partial).{top_line} Main read-only hoon, invoice paid mark nahi kar sakta."
            )
        return self._result(lang, "receivables", answer, report=d)

    def _answer_gst(self, lang: str) -> dict:
        d = self.data.gst()
        if not d:
            return self._result(lang, "gst", {
                "hi-IN": "GST आँकड़े अभी उपलब्ध नहीं हैं।",
                "mr-IN": "GST आकडेवारी सध्या उपलब्ध नाही.",
                "hi-Latn": "GST data abhi available nahi hai.",
            }[lang])
        out_taxable = self._fmt(d["outward_taxable_paise"])
        output_tax = self._fmt(d["output_tax_paise"])
        itc = self._fmt(d["itc_eligible_paise"])
        net = self._fmt(d["net_tax_payable_paise"])
        if lang == "hi-IN":
            answer = (
                f"इस महीने का GST कार्य-प्रगणित अनुमान: कर योग्य बिक्री {out_taxable}, आउटपुट टैक्स {output_tax}, "
                f"पात्र इनपुट क्रेडिट {itc}, अनुमानित शुद्ध देय {net}। यह दाखिल रिटर्न नहीं है; GST पेज देखें।"
            )
        elif lang == "mr-IN":
            answer = (
                f"या महिन्याचा GST कार्यरत अंदाज: करपात्र विक्री {out_taxable}, आउटपुट टॅक्स {output_tax}, "
                f"पात्र इनपुट क्रेडिट {itc}, अंदाजित निव्वळ देय {net}. हा दाखल परतावा नाही; GST पान पहा."
            )
        else:
            answer = (
                f"Is mahine ka GST working estimate: taxable sales {out_taxable}, output tax {output_tax}, "
                f"eligible input credit {itc}, estimated net payable {net}. Ye filed return nahi hai; GST page dekhein."
            )
        return self._result(lang, "gst", answer, report=d)

    def _answer_summary(self, period: str | None, lang: str) -> dict:
        d = self.data.summary(period)
        p = self._period(d["period"], lang)
        rev, coll, purch, exp, surplus = (
            self._fmt(d["revenue_paise"]), self._fmt(d["collections_paise"]),
            self._fmt(d["purchases_paise"]), self._fmt(d["expenses_paise"]),
            self._fmt(d["surplus_paise"]),
        )
        recv = self._fmt(d["receivables_paise"])
        if lang == "hi-IN":
            answer = (
                f"{p} सारांश: बिक्री राजस्व {rev} ({d['sales_count']} इनवॉइस), वसूली {coll}, "
                f"खरीद {purch}, खर्च {exp}, अनुमानित ऑपरेटिंग सरप्लस {surplus}, बकाया {recv} "
                f"({d['receivables_count']} इनवॉइस)। स्टॉक: {d['in_stock']} स्टॉक में, {d['low_stock']} कम, "
                f"{d['out_of_stock']} खत्म ({d['active_products']} सक्रिय उत्पाद)।"
            )
        elif lang == "mr-IN":
            answer = (
                f"{p} सारांश: विक्री उत्पन्न {rev} ({d['sales_count']} इनव्हॉइस), वसुली {coll}, "
                f"खरेदी {purch}, खर्च {exp}, अंदाजित ऑपरेटिंग अधिशेष {surplus}, थकीत {recv} "
                f"({d['receivables_count']} इनव्हॉइस). साठा: {d['in_stock']} साठ्यात, {d['low_stock']} कमी, "
                f"{d['out_of_stock']} संपला ({d['active_products']} सक्रिय उत्पाद)."
            )
        else:
            answer = (
                f"{p} summary: sales revenue {rev} ({d['sales_count']} invoice), collection {coll}, "
                f"purchases {purch}, expenses {exp}, estimated operating surplus {surplus}, outstanding {recv} "
                f"({d['receivables_count']} invoice). Stock: {d['in_stock']} in stock, {d['low_stock']} low, "
                f"{d['out_of_stock']} out ({d['active_products']} active product)."
            )
        return self._result(lang, "summary", answer, report=d)

    def _guide_fallback(self, lang: str) -> dict:
        if lang == "hi-IN":
            answer = (
                "ऐप में किसी काम को करने के लिए संबंधित BizNova पेज खोलें — जैसे बिक्री के लिए Sales, "
                "खर्च के लिए Expenses, स्टॉक के लिए Products। मैं केवल रिपोर्ट पढ़ सकता हूँ और वित्तीय कार्रवाई "
                "बिना पुष्टि नहीं करता।"
            )
        elif lang == "mr-IN":
            answer = (
                "अॅपमधील कामासाठी संबंधित BizNova पान उघडा — विक्रीसाठी Sales, खर्चासाठी Expenses, "
                "साठ्यासाठी Products. मी फक्त रिपोर्ट वाचू शकतो आणि खात्रीशिवाय आर्थिक कृती करत नाही."
            )
        else:
            answer = (
                "App me kisi kaam ke liye related BizNova page kholein — sale ke liye Sales, kharch ke liye "
                "Expenses, stock ke liye Products. Main sirf report padh sakta hoon aur bina confirmation "
                "financial action nahi karta."
            )
        return self._result(lang, "guide", answer, source="guide")

    def answer(self, message: str, *, preferred_language: str = "auto",
               allow_private_business: bool = True) -> dict | None:
        """Answer from local data only; return ``None`` when English free-form needs an LLM."""
        text = normalize_text(message)
        lang = detect_language(text, preferred_language)
        lower = text.lower()

        if not allow_private_business:
            answer = {
                "hi-IN": "निजी बिज़नेस आँकड़े पढ़ने से पहले मालिक की वॉइस पुष्टि या दोबारा लॉगिन आवश्यक है।",
                "mr-IN": "खाजगी व्यवसायाचे आकडे वाचण्यापूर्वी मालिकाची व्हॉइस खात्री किंवा पुन्हा लॉगिन आवश्यक आहे.",
                "hi-Latn": "Private business figures padhne se pehle owner voice verification ya dobara login zaroori hai.",
                "en-IN": "Please verify your owner voice (or turn off voice verification in Voice Settings) before accessing private business figures.",
            }[lang]
            return self._result(lang, "voice_verification_required", answer, source="safety")

        # English keeps the exact established BizNova deterministic answers and
        # free-form fallback behaviour. Non-English languages use the localized
        # zero-cost engine below.
        if lang == "en-IN":
            local = legacy._local_result(lower, self.data.ctx)
            return self._decorate_legacy(local, lang) if local else None

        is_guide_question = bool(_GUIDE_QUESTION_RE.search(lower))
        if not is_guide_question and _ACTION_RE.search(lower) and (
            _ACTION_QUESTION_RE.search(lower) or re.match(
                r"^(?:please\s+|kindly\s+)?(?:record|add|create|delete|remove|update|edit|change|mark|set|"
                r"cancel|void|refund|send|pay|collect|adjust|reconcile|issue|restock|submit|make)\b", lower
            )
        ):
            return self._action_refusal(lang)

        if _MARKET_RE.search(lower):
            return self._market_unavailable(lang)

        if is_guide_question:
            return self._guide_fallback(lang)

        period = detect_period(text)
        intent = None
        for name, pattern in _INTENT_PATTERNS:
            if pattern.search(lower):
                intent = name
                break

        if intent == "inventory":
            return self._answer_inventory(lang)
        if intent == "expenses":
            return self._answer_expenses(period, lang)
        if intent == "profit":
            return self._answer_profit(period, lang)
        if intent == "sales":
            return self._answer_sales(period, lang)
        if intent == "cash":
            return self._answer_cash(period, lang)
        if intent == "receivables":
            return self._answer_receivables(lang)
        if intent == "gst":
            return self._answer_gst(lang)
        if intent == "summary":
            return self._answer_summary(period, lang)

        if re.search(r"\b(?:namaste|namaskar|hello|hi|hey|namaskaar)\b|नमस्ते|नमस्कार|हॅलो", lower):
            return self._help_answer(lang)
        if re.search(r"\b(?:thanks|thank\s+you|shukriya|dhanyawad)\b|धन्यवाद|आभार", lower):
            answer = {
                "hi-IN": "आपका स्वागत है! बिक्री, खर्च, स्टॉक या मुनाफ़े के बारे में कभी भी पूछें।",
                "mr-IN": "धन्यवाद! विक्री, खर्च, साठा किंवा नफ्याबद्दल कधीही विचारा.",
                "hi-Latn": "Aapka swagat hai! Sale, kharcha, stock ya profit ke baare mein kabhi bhi poochhiye.",
            }[lang]
            return self._result(lang, "thanks", answer)
        if re.search(r"\b(?:help|what\s+can\s+you\s+do|kya\s+kar\s+sakta|kya\s+karu|madad)\b|मदद|सहायता|काय\s+करू", lower):
            return self._help_answer(lang)

        return self._help_answer(lang)

    def _decorate_legacy(self, result: dict, lang: str) -> dict:
        out = self._result(lang, result.get("intent") or "local", result.get("answer") or "",
                           source=result.get("source") or "local",
                           suggestions=result.get("suggestions"))
        if out["intent"] == "action_refused":
            out["requires_confirmation"] = True
            out["executes_financial_actions"] = False
        return out


def conversation_engine() -> ConversationEngine:
    return ConversationEngine()
