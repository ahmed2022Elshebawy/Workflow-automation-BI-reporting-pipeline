"""Deterministic bilingual (EN / AR incl. Egyptian & Gulf dialect) ticket classifier.

Used in two places:
  * the offline mock LLM client (no API key configured), and
  * the safety-net fallback when the real LLM times out, errors, or fails validation twice.

It is intentionally transparent: keyword hits per issue tag, simple scope/urgency/repeat
signals for priority, regex-based verbatim entity extraction. No arithmetic on amounts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from app.core.taxonomy import CURRENCY_AR, IssueType, branches, issue_catalog
from app.llm.prompts import TicketContext
from app.schemas.enums import Category, Confidence, Department, Language, Priority, Sentiment
from app.schemas.triage import ExtractedEntities, TriageResult

# ───────────────────────────── normalization ─────────────────────────────
_AR_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_AR_LETTER = re.compile(r"[؀-ۿ]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def normalize(text: str) -> str:
    """Lowercase + Arabic orthographic normalization so 'متأخر'/'متاخر', 'ة'/'ه' etc. match."""
    t = _AR_DIACRITICS.sub("", text.lower()).translate(_AR_DIGITS)
    t = re.sub("[إأآٱ]", "ا", t)
    t = t.replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    return re.sub(r"\s+", " ", t)


def detect_language(text: str) -> Language:
    ar, latin = len(_AR_LETTER.findall(text)), len(_LATIN_LETTER.findall(text))
    return Language.AR if ar and ar >= 0.3 * (ar + latin) else Language.EN


_EGYPTIAN = [
    "عايز",
    "عاوز",
    "لسه",
    "مش ",
    "النهارده",
    "دلوقتي",
    "بتاع",
    "ازاي",
    "ليه",
    "كده",
    "اللي",
    "خالص",
    "مفيش",
    "حاجه",
    "بقالي",
    "اتخصم",
    "موصلش",
    "جالي",
    "حابب",
    "اكلمكم",
]
_GULF = ["ابغى", "ابغي", "ودي ", "وش ", "الحين", "زين", "مب ", "ليش", "هاذا", "يبيله", "ماعندي"]


def detect_dialect(text: str) -> str | None:
    """'egyptian' | 'gulf' | 'msa' for Arabic text, None for English."""
    if detect_language(text) != Language.AR:
        return None
    n = normalize(text) + " "
    eg = sum(m in n for m in _EGYPTIAN)
    gu = sum(m in n for m in _GULF)
    if eg >= 2 and eg >= gu:
        return "egyptian"
    if gu >= 2:
        return "gulf"
    return "msa"


# ───────────────────────────── vocabulary ─────────────────────────────
KEYWORDS: dict[str, dict[str, list[str]]] = {
    "fiber_outage": {
        "en": [
            "internet is down",
            "internet down",
            "no internet",
            "completely down",
            "outage",
            "los light",
            "red light",
            "fiber",
            "fibre",
            "landline",
            "no connection",
            "internet cut",
            "disconnected",
            "dead",
        ],
        "ar": [
            "النت فاصل",
            "الانترنت فاصل",
            "النت قاطع",
            "الانترنت مقطوع",
            "مقطوع",
            "انقطاع",
            "لا يوجد انترنت",
            "مفيش نت",
            "مفيش انترنت",
            "النت واقع",
            "الفايبر",
            "لمبه حمرا",
            "فاصل خالص",
        ],
    },
    "slow_internet": {
        "en": ["slow", "speed", "mbps", "lag", "buffering"],
        "ar": ["بطيء", "بطء", "ضعيفه", "السرعه", "ميجا", "تقطيع", "النت تقيل"],
    },
    "sim_activation_failure": {
        "en": ["sim", "activate", "activation", "no service"],
        "ar": ["شريحه", "خط جديد", "تفعيل", "لا توجد خدمه"],
    },
    "no_signal": {
        "en": ["no signal", "signal", "coverage", "no network", "can't make calls", "cannot make calls"],
        "ar": ["اشاره", "تغطيه", "مفيش شبكه", "لا توجد تغطيه", "مش بيجمع"],
    },
    "app_login_failure": {
        "en": ["app", "login", "log in", "otp", "verification", "password"],
        "ar": ["التطبيق", "الابلكيشن", "تسجيل الدخول", "كود التفعيل", "رمز التحقق", "الباسورد"],
    },
    "router_fault": {
        "en": ["router", "modem", "restarting", "reboot", "wifi", "wi-fi"],
        "ar": ["راوتر", "مودم", "ريستارت", "الواي فاي", "وايفاي"],
    },
    "double_charge": {
        "en": ["charged twice", "twice", "double charge", "duplicate", "two times", "deducted twice"],
        "ar": ["مرتين", "خصم مكرر", "مكرر", "تم خصم", "اتخصم مني"],
    },
    "incorrect_bill": {
        "en": ["bill", "invoice", "extra charges", "overcharged", "wrong amount"],
        "ar": ["فاتوره", "رسوم اضافيه", "زياده في الفاتوره"],
    },
    "recharge_not_applied": {
        "en": ["recharge", "top up", "top-up", "topup", "balance"],
        "ar": ["شحنت", "شحن رصيد", "رصيد", "كارت شحن"],
    },
    "refund_delay": {
        "en": ["refund", "money back", "reimburse"],
        "ar": ["استرداد", "استرجاع", "ترجع فلوسي", "فلوسي", "رد المبلغ"],
    },
    "unexpected_roaming_charge": {
        "en": ["roaming", "abroad", "travelling", "traveling"],
        "ar": ["تجوال", "السفر", "برا مصر"],
    },
    "late_delivery": {
        "en": [
            "order",
            "delivery",
            "late",
            "not arrived",
            "hasn't arrived",
            "still not here",
            "tracking",
            "shipment",
            "days late",
            "supposed to arrive",
        ],
        "ar": [
            "الطلب",
            "طلبي",
            "الاوردر",
            "التوصيل",
            "متاخر",
            "اتاخر",
            "لسه موصلش",
            "موصلش",
            "لم يصل",
            "الشحنه",
            "التتبع",
        ],
    },
    "courier_unreachable": {
        "en": [
            "courier",
            "driver",
            "delivery guy",
            "phone is off",
            "switched off",
            "nobody answers",
            "no one answers",
            "nobody came",
        ],
        "ar": ["المندوب", "مندوب", "الدليفري", "قافل تليفونه", "مش بيرد", "لا يرد", "محدش جه"],
    },
    "wrong_item_delivered": {
        "en": [
            "wrong item",
            "different model",
            "wrong product",
            "received a different",
            "not what i ordered",
        ],
        "ar": ["منتج غلط", "حاجه غلط", "موديل مختلف", "غير المطلوب", "مش اللي طلبته", "وصلني غلط"],
    },
    "damaged_package": {
        "en": ["damaged", "broken", "cracked", "crushed"],
        "ar": ["مكسور", "مكسوره", "مشروخ", "مشروخه", "تالف", "تالفه", "متكسر"],
    },
    "failed_delivery_attempt": {
        "en": ["delivery failed", "failed delivery", "wasn't home", "not home", "missed delivery"],
        "ar": ["التوصيل فشل", "فشل التوصيل", "مش في البيت", "لم اكن في المنزل"],
    },
    "long_branch_wait": {
        "en": ["waited", "waiting", "queue", "long wait"],
        "ar": ["انتظرت", "استنيت", "الانتظار", "طابور"],
    },
    "staff_conduct": {
        "en": ["rude", "disrespectful", "shouted", "unprofessional", "employee"],
        "ar": ["الموظف", "اسلوبه", "قليل الذوق", "زعق", "اسلوب سيء", "معامله سيئه"],
    },
    "technician_no_show": {
        "en": ["technician", "installation", "appointment", "never showed", "didn't show", "no show"],
        "ar": ["الفني", "التركيب", "موعد التركيب", "لم يحضر", "مجاش"],
    },
    "branch_closed_unexpectedly": {
        "en": ["was closed", "branch closed", "store closed", "shut"],
        "ar": ["لقيته مقفول", "الفرع مقفول", "الفرع مغلق", "مغلق الساعه"],
    },
    "pos_system_down": {
        "en": ["pos", "payment terminal", "terminals", "cannot process", "card machine", "cashier system"],
        "ar": ["نقاط البيع", "اجهزه الدفع", "الكاشير", "ماكينه الفيزا", "السيستم واقع"],
    },
    "plan_inquiry": {
        "en": ["plans", "package", "offer", "bundle", "how much", "price"],
        "ar": ["باقات", "باقه", "عروض", "بكام", "سعر"],
    },
    "positive_feedback": {
        "en": ["thank", "thanks", "great service", "excellent", "appreciate", "helpful"],
        "ar": ["شكرا", "اشكر", "حابب اشكر", "ممتاز", "خدمه رائعه", "متشكر"],
    },
    "contract_cancellation_request": {
        "en": ["cancel", "cancellation", "terminate", "close my account"],
        "ar": ["الغاء", "الغي", "الغاء الاشتراك", "الغاء العقد"],
    },
}

SCOPE_SIGNALS = [
    "neighbo",
    "whole building",
    "entire area",
    "whole area",
    "everyone in",
    "all customers",
    "the building",
    "الجيران",
    "العماره كلها",
    "المنطقه كلها",
    "كل المنطقه",
    "كل الناس",
]
LEGAL_SAFETY_SIGNALS = [
    "lawyer",
    "legal action",
    "sue ",
    "court",
    "police",
    "consumer protection",
    "fire",
    "sparks",
    "electric shock",
    "danger",
    "محامي",
    "قضيه",
    "المحكمه",
    "الشرطه",
    "حمايه المستهلك",
    "حريق",
    "ماس كهربا",
    "خطر",
]
URGENCY_SIGNALS = [
    "urgent",
    "asap",
    "immediately",
    "right now",
    "need it for work",
    "عاجل",
    "فورا",
    "حالا",
    "النهارده",
    "ضروري",
    "محتاج حل",
]
REPEAT_SIGNALS = [
    "third time",
    "second time",
    "again",
    "multiple times",
    "several times",
    "every time",
    "تالت مره",
    "ثالث مره",
    "تاني مره",
    "ثاني مره",
    "للمره",
    "كل مره",
    "تاني شهر",
    "للشهر الثاني",
]
VERY_NEGATIVE = [
    "unacceptable",
    "ridiculous",
    "worst",
    "terrible",
    "furious",
    "scam",
    "never again",
    "disgusting",
    "!!",
    "??",
    "مش مقبول",
    "غير مقبول",
    "مهزله",
    "اسوا",
    "زفت",
    "حرام عليكم",
    "نصب",
    "قرفت",
]

# Most specific first; used to break score ties.
TIE_BREAK = [
    "pos_system_down",
    "fiber_outage",
    "double_charge",
    "recharge_not_applied",
    "unexpected_roaming_charge",
    "courier_unreachable",
    "wrong_item_delivered",
    "damaged_package",
    "failed_delivery_attempt",
    "technician_no_show",
    "staff_conduct",
    "branch_closed_unexpectedly",
    "sim_activation_failure",
    "no_signal",
    "router_fault",
    "app_login_failure",
    "slow_internet",
    "refund_delay",
    "incorrect_bill",
    "late_delivery",
    "long_branch_wait",
    "contract_cancellation_request",
    "plan_inquiry",
    "positive_feedback",
]

PRIORITY_ORDER = [Priority.LOW.value, Priority.MEDIUM.value, Priority.HIGH.value, Priority.CRITICAL.value]

TEAM_NAMES = {
    Department.TECHNICAL_SUPPORT.value: ("technical support", "الدعم الفني"),
    Department.BILLING_FINANCE.value: ("billing", "الفواتير والمدفوعات"),
    Department.LOGISTICS.value: ("delivery", "التوصيل"),
    Department.BRANCH_OPERATIONS.value: ("branch operations", "عمليات الفروع"),
    Department.CUSTOMER_CARE.value: ("customer care", "خدمة العملاء"),
}
GENERIC_REPLY = {
    "en": "Hi {first_name}, thank you for contacting us and sorry for the inconvenience. "
    "Our {team} team is reviewing your request and will update you shortly.",
    "ar": "مرحباً {first_name}، شكراً لتواصلك معنا ونعتذر عن الإزعاج. "
    "يقوم فريق {team} بمراجعة طلبك وسنوافيك بالتحديث قريباً.",
}

# ───────────────────────────── entity patterns (applied to ORIGINAL text) ─────────────────────────────
_CUR = r"(?:EGP|SAR|AED|USD|L\.?E\.?|جنيه(?: مصري)?|ج\.م|ريال(?: سعودي)?|درهم(?: إماراتي)?|دولار)"
_NUM = r"[\d٠-٩][\d٠-٩,]*(?:\.[\d٠-٩]+)?"
AMOUNT_RE = re.compile(rf"(?:{_CUR}\s?{_NUM}|{_NUM}\s?{_CUR})", re.IGNORECASE)
ORDER_RE = re.compile(
    r"\b(ORD-\d{4,10})\b|(?:order|الطلب|طلبي|طلب|الاوردر|الأوردر|اوردر)\s*(?:no\.?|number|num|#|رقم)?\s*[#:]?\s*"
    r"([A-Z]{0,4}-?[\d٠-٩]{4,10})",
    re.IGNORECASE,
)
ACCOUNT_RE = re.compile(
    r"\b(ACC-\d{5,10}|CUST-\d{4,10})\b"
    r"|(?:account|acct|رقم الحساب|حساب رقم)\s*(?:no\.?|number|#|رقم)?\s*[#:]?\s*"
    r"([A-Z]{0,4}-?[\d٠-٩]{5,12})",
    re.IGNORECASE,
)
ORDER_HINT_RE = re.compile(r"order|shipment|طلب|اوردر|أوردر|الشحنة", re.IGNORECASE)
NUMBER_AFTER_LABEL_RE = re.compile(
    r"(?:رقم|#|number|no\.)\s*[:#]?\s*([A-Z]{0,4}-?[\d٠-٩]{4,10})", re.IGNORECASE
)
DATE_RE = re.compile(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b")
CURRENCY_CODES = {
    "egp": "EGP",
    "le": "EGP",
    "l.e": "EGP",
    "l.e.": "EGP",
    "جنيه": "EGP",
    "ج.م": "EGP",
    "sar": "SAR",
    "ريال": "SAR",
    "aed": "AED",
    "درهم": "AED",
    "usd": "USD",
    "دولار": "USD",
}


@lru_cache
def _normalized_keywords() -> dict[str, list[tuple[str, int, bool]]]:
    """tag -> [(normalized keyword, weight, is_arabic)] ; phrases weigh 2, single words 1."""
    out: dict[str, list[tuple[str, int, bool]]] = {}
    for tag, langs in KEYWORDS.items():
        items = []
        for lang, words in langs.items():
            for w in words:
                nw = normalize(w)
                items.append((nw, 2 if " " in nw.strip() else 1, lang == "ar"))
        out[tag] = items
    return out


def _hit(text: str, kw: str, arabic: bool) -> bool:
    if arabic:  # Arabic attaches clitics (و، ب، ال) — substring match is the robust choice
        return kw in text
    return re.search(rf"(?<![a-z]){re.escape(kw)}", text) is not None


def _any(text: str, signals: list[str]) -> bool:
    return any(normalize(s) in text for s in signals)


@dataclass
class RulesDiagnostics:
    scores: dict[str, int] = field(default_factory=dict)
    dialect: str | None = None
    signals: list[str] = field(default_factory=list)


class RulesClassifier:
    """Pure function object: TicketContext -> TriageResult."""

    def score(self, text: str) -> dict[str, int]:
        n = normalize(text)
        scores: dict[str, int] = {}
        for tag, kws in _normalized_keywords().items():
            s = sum(weight for kw, weight, ar in kws if _hit(n, kw, ar))
            if s:
                scores[tag] = s
        return scores

    def classify(self, ctx: TicketContext, diagnostics: RulesDiagnostics | None = None) -> TriageResult:
        diag = diagnostics if diagnostics is not None else RulesDiagnostics()
        text = ctx.text
        n = normalize(text)
        lang = detect_language(text)
        diag.dialect = detect_dialect(text)
        diag.scores = self.score(text)

        tag = self._pick_tag(diag.scores)
        issue = issue_catalog()[tag]
        best = diag.scores.get(tag, 0)

        # ── priority (deterministic signals, capped) ──
        priority = issue.default_priority
        reasons = [f"Rules engine matched '{tag}' (score {best}); default priority {priority}"]
        legal = _any(n, LEGAL_SAFETY_SIGNALS)
        scope = _any(n, SCOPE_SIGNALS)
        repeat = _any(n, REPEAT_SIGNALS)
        urgent = _any(n, URGENCY_SIGNALS)
        if tag in {"fiber_outage", "no_signal"} and scope:
            priority = Priority.CRITICAL.value
            reasons.append("area-wide impact reported")
            diag.signals.append("scope")
        if legal:
            priority = Priority.CRITICAL.value
            reasons.append("legal or safety signal detected")
            diag.signals.append("legal_safety")
        if priority != Priority.CRITICAL.value:
            for flag, label in ((repeat, "repeat contact"), (urgent, "urgency stated")):
                if flag:
                    priority = _bump(priority)
                    reasons.append(f"{label} (+1 level, capped at High)")
                    diag.signals.append(label.split()[0])
        if diag.dialect:
            reasons.append(f"language: Arabic ({diag.dialect})")

        # ── sentiment ──
        sentiment = self._sentiment(tag, n, repeat)

        # ── entities (verbatim from original text) ──
        entities, ctx_vals = self._entities(text, n, ctx, issue)

        # ── summaries ──
        summary_en, summary_loc = self._summaries(issue, ctx, ctx_vals, lang, repeat, scope)

        # ── reply & action ──
        reply = self._reply(issue, lang, ctx, ctx_vals)
        action = self._action(issue, ctx_vals)

        confidence = (
            Confidence.HIGH.value
            if best >= 3
            else Confidence.MEDIUM.value
            if best >= 1
            else Confidence.LOW.value
        )
        review = issue.requires_human_review or legal or confidence == Confidence.LOW.value

        return TriageResult.model_validate(
            {
                "detected_language": lang.value,
                "category": issue.category,
                "priority": priority,
                "priority_rationale": ("; ".join(reasons) + ".")[:300],
                "sentiment": sentiment,
                "issue_tag": tag,
                "short_summary": summary_en,
                "short_summary_localized": summary_loc,
                "recommended_department": issue.department,
                "suggested_action": action,
                "suggested_reply": reply,
                "entities": entities.model_dump(),
                "confidence": confidence,
                "requires_human_review": review,
            }
        )

    # -- pieces ----------------------------------------------------------------
    @staticmethod
    def _pick_tag(scores: dict[str, int]) -> str:
        if not scores:
            return "general_inquiry"
        top = max(scores.values())
        candidates = [t for t, s in scores.items() if s == top]
        return min(candidates, key=lambda t: TIE_BREAK.index(t) if t in TIE_BREAK else len(TIE_BREAK))

    @staticmethod
    def _sentiment(tag: str, n: str, repeat: bool) -> str:
        if tag == "positive_feedback":
            return Sentiment.POSITIVE.value
        if _any(n, VERY_NEGATIVE) or repeat:
            return Sentiment.VERY_NEGATIVE.value
        if issue_catalog()[tag].category == Category.GENERAL.value:
            return Sentiment.NEUTRAL.value
        return Sentiment.NEGATIVE.value

    @staticmethod
    def _entities(text: str, n: str, ctx: TicketContext, issue: IssueType) -> tuple[ExtractedEntities, dict]:
        amounts = [m.group(0).strip() for m in AMOUNT_RE.finditer(text)][:5]
        order = next((m.group(1) or m.group(2) for m in ORDER_RE.finditer(text)), None)
        account = next((m.group(1) or m.group(2) for m in ACCOUNT_RE.finditer(text)), None)
        if order is None and ORDER_HINT_RE.search(text):
            # e.g. "الطلب بتاعي رقم 55821" / "my order, number 55821"
            order = next(
                (m.group(1) for m in NUMBER_AFTER_LABEL_RE.finditer(text) if m.group(1) != account), None
            )
        dates = [m.group(0) for m in DATE_RE.finditer(text)][:5]

        location_en = location_ar = None
        for b in branches().values():
            for en, ar in (*b.areas, (b.name, b.name_ar), (b.city, b.city)):
                if normalize(en) in n or normalize(ar) in n:
                    location_en, location_ar = en, ar
                    break
            if location_en:
                break

        amount_num = currency = None
        if amounts:
            m = re.search(_NUM, amounts[0])
            # ASCII digits for English fields: a transliteration of the same number, never arithmetic.
            amount_num = m.group(0).translate(_AR_DIGITS) if m else None
            cur_token = normalize(re.sub(_NUM, "", amounts[0]).strip()).split(" ")[0]
            currency = CURRENCY_CODES.get(cur_token)
        currency = currency or ctx.branch_currency

        entities = ExtractedEntities(
            account_or_customer_id=account,
            order_or_reference_id=order,
            location_mentioned=location_en
            if detect_language(text) == Language.EN
            else (location_ar or location_en),
            product_or_service=issue.product,
            monetary_amounts_mentioned=amounts,
            dates_mentioned=dates,
        )
        values = {
            "order_id": order,
            "amount": amount_num,
            "currency": currency,
            "currency_ar": CURRENCY_AR.get(currency or "", currency),
            "area": location_en,
            "area_ar": location_ar,
            "amount_verbatim": amounts[0] if amounts else None,
        }
        return entities, values

    @staticmethod
    def _summaries(issue: IssueType, ctx: TicketContext, v: dict, lang: Language, repeat: bool, scope: bool):
        en = issue.label_en
        ar = issue.label_ar
        if v["order_id"]:
            en += f" for order {v['order_id']}"
            ar += f" للطلب {v['order_id']}"
        if v["amount_verbatim"]:
            # Verbatim in the localized summary; the English summary needs Latin script, so it uses the
            # currency code + the same number (a relabel, never a conversion).
            verbatim_is_arabic = bool(_AR_LETTER.search(v["amount_verbatim"]))
            en_amount = f"{v['currency']} {v['amount']}" if verbatim_is_arabic else v["amount_verbatim"]
            en += f" involving {en_amount}"
            ar += f" بقيمة {v['amount_verbatim']}"
        if v["area"]:
            en += f" in {v['area']}"
            ar += f" في {v['area_ar']}"
        if scope:
            en += "; customer reports area-wide impact"
            ar += "، مع تأثر المنطقة بالكامل"
        if repeat:
            en += "; repeat contact"
            ar += "، وهو تواصل متكرر"
        en += f" (via {ctx.channel}"
        en += f", {ctx.branch_code})." if ctx.branch_code else ")."
        ar += "."
        en = re.sub(r"\s+", " ", en)[:280]
        return en, (ar if lang == Language.AR else en)[:400]

    @staticmethod
    def _reply(issue: IssueType, lang: Language, ctx: TicketContext, v: dict) -> str:
        key = "ar" if lang == Language.AR else "en"
        first = (ctx.customer_name or "").split(" ")[0].strip()
        values = {**v, "first_name": first or ("there" if key == "en" else "")}
        template = issue.reply_ar if key == "ar" else issue.reply_en
        needed = set(re.findall(r"{(\w+)}", template))
        if any(values.get(k) in (None, "") for k in needed - {"first_name"}):
            team_en, team_ar = TEAM_NAMES[issue.department]
            template = GENERIC_REPLY[key]
            values["team"] = team_ar if key == "ar" else team_en
        out = template.format(**{k: (values.get(k) or "") for k in set(re.findall(r"{(\w+)}", template))})
        return re.sub(r"\s+([،,])", r"\1", out).strip()

    @staticmethod
    def _action(issue: IssueType, v: dict) -> str:
        t = issue.suggested_action
        t = t.replace(
            "{currency} {amount}", f"{v['currency']} {v['amount']}" if v["amount"] else "the disputed"
        )
        t = t.replace("{order_id}", v["order_id"] or "the order").replace(
            "{area}", v["area"] or "the customer's area"
        )
        return re.sub(r"\s+", " ", t)[:500]


def _bump(priority: str) -> str:
    idx = PRIORITY_ORDER.index(priority)
    return PRIORITY_ORDER[min(idx + 1, PRIORITY_ORDER.index(Priority.HIGH.value))] if idx < 2 else priority
