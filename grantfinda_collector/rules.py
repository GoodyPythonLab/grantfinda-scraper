"""Rule-based extraction: the fallback when Gemini is unavailable or its output is invalid.

These rules never guess: a value is returned only when the text states it.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Optional

from .models import AFRICA_ISO2, SUB_SAHARAN_ISO2, WEST_AFRICA_ISO2

# --------------------------------------------------------------------------- amounts

_NUM = r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_MULT = r"(?:\s?(?P<mult>million|billion|thousand|mn|bn|m|k)\b)?"
_PREFIX_CUR = r"(?P<cur>₦|NGN|US\$|USD|\$|€|EUR|£|GBP|CAD|ZAR|KES|GHS|CHF|(?<![A-Za-z0-9])N(?=\s?\d))"
_SUFFIX_CUR = r"(?P<cur2>naira|NGN|USD|US dollars|dollars|euros?|EUR|GBP|pounds sterling|CHF)"
_AMOUNT_RE = re.compile(
    rf"{_PREFIX_CUR}\s?{_NUM}{_MULT}|(?<![\w.,]){_NUM.replace('num', 'num2')}"
    rf"(?:\s?(?P<mult2>million|billion|thousand|mn|bn|m|k)\b)?\s?{_SUFFIX_CUR}\b",
    re.I,
)
_CUR_MAP = {
    "₦": "NGN", "ngn": "NGN", "n": "NGN", "naira": "NGN",
    "$": "USD", "us$": "USD", "usd": "USD", "dollars": "USD", "us dollars": "USD",
    "€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR",
    "£": "GBP", "gbp": "GBP", "pounds sterling": "GBP",
    "cad": "CAD", "zar": "ZAR", "kes": "KES", "ghs": "GHS", "chf": "CHF",
}
_MULT_MAP = {"thousand": 1e3, "k": 1e3, "million": 1e6, "mn": 1e6, "m": 1e6, "billion": 1e9, "bn": 1e9}
CURRENCY_SYMBOL = {"NGN": "₦", "USD": "$", "EUR": "€", "GBP": "£"}
# Rough USD value of one unit, only used for the "unrealistic amount" red flag.
USD_RATE = {"USD": 1.0, "NGN": 1 / 1500, "EUR": 1.1, "GBP": 1.27, "CAD": 0.73, "ZAR": 0.055, "KES": 0.0077, "GHS": 0.065, "CHF": 1.13}

_FUNDING_CONTEXT = re.compile(
    r"grant|prize|fund|award|worth|receive|investment|invest|capital|seed|win|stipend|support|financ|up to|cash|budget|ceiling",
    re.I,
)
_NOT_FUNDING = re.compile(
    r"credits|perks|deals|discount|raised|valuation|valued|revenue|turnover|portfolio|market (?:size|cap)|in sales|salary|per hour|"
    r"tuition|loan repayment|worth of (?:goods|trade)|annual budget|gdp",
    re.I,
)
_FEE_CONTEXT = re.compile(r"\bfees?\b|\bpay\b|\bpayment\b|\bcharge|\bcost\b|registration|processing", re.I)
_UPTO = re.compile(r"(up to|maximum of|max(?:imum)?\.?|as much as|not exceed(?:ing)?|ceiling of)\s*$", re.I)
_FROM = re.compile(r"(at least|minimum of|min(?:imum)?\.?|from)\s*$", re.I)


def _to_number(num: str, mult: Optional[str]) -> float:
    value = float(num.replace(",", ""))
    if mult:
        value *= _MULT_MAP.get(mult.lower(), 1)
    return value


def _amount_matches(text: str):
    for m in _AMOUNT_RE.finditer(text):
        cur = (m.group("cur") or m.group("cur2") or "").lower()
        num = m.group("num") or m.group("num2")
        mult = m.group("mult") or m.group("mult2")
        if not num or cur not in _CUR_MAP:
            continue
        currency = _CUR_MAP[cur]
        if cur == "n" and not mult and "," not in num and float(num) < 1000:
            continue  # "N1" in "Section N1" etc.
        yield m, currency, _to_number(num, mult)


def format_amount(value: float, currency: str) -> str:
    sym = CURRENCY_SYMBOL.get(currency)
    num = f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"
    return f"{sym}{num}" if sym else f"{currency} {num}"


def parse_amounts(text: str) -> dict:
    """Find the funding amount in text. Fee amounts are ignored."""
    empty = {"amount_min": None, "amount_max": None, "currency": None, "amount_text": None}
    if not text:
        return empty
    candidates = []
    for m, currency, value in _amount_matches(text):
        before = text[max(0, m.start() - 45): m.start()]
        after = text[m.end(): m.end() + 25]
        funding_after = re.match(r"[^.]{0,15}\b(?:grants?|prizes?|awards?|funding|seed)", after, re.I)
        if _FEE_CONTEXT.search(before[-15:]) and not funding_after:
            continue
        if re.match(r"\s*(application|registration|processing)?\s*fee", after, re.I):
            continue
        if _NOT_FUNDING.search(after[:30]) or _NOT_FUNDING.search(before[-30:]):
            continue
        funding = bool(_FUNDING_CONTEXT.search(before[-30:] + " " + after[:30]))
        candidates.append((m, currency, value, funding, before))
    if not candidates:
        return empty
    chosen_idx = next((i for i, c in enumerate(candidates) if c[3]), None)
    if chosen_idx is None:
        return empty  # amounts with no funding wording nearby are not guessed
    m, currency, value, _, before = candidates[chosen_idx]
    # Range "X - Y", "X to Y", "between X and Y" with the same currency.
    if chosen_idx + 1 < len(candidates):
        m2, cur2, val2, _, _ = candidates[chosen_idx + 1]
        gap = text[m.end(): m2.start()]
        if cur2 == currency and re.fullmatch(r"\s*(-|–|—|to|and)\s*", gap, re.I) and val2 > value:
            return {
                "amount_min": value,
                "amount_max": val2,
                "currency": currency,
                "amount_text": f"{format_amount(value, currency)} – {format_amount(val2, currency)}",
            }
    # Range with the currency only on the first number: "$10,000 - 50,000"
    tail = re.match(r"\s*(?:-|–|—|to)\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\s?(million|billion|thousand|k|m|bn)\b)?", text[m.end():], re.I)
    if tail and not re.match(r"\s*(?:-|–|—|to)\s*\d+\s*(years?|months?|weeks?|days?)", text[m.end():], re.I):
        mult = tail.group(2) or (m.group("mult") or m.group("mult2"))
        val2 = _to_number(tail.group(1), mult)
        if val2 > value:
            return {
                "amount_min": value,
                "amount_max": val2,
                "currency": currency,
                "amount_text": f"{format_amount(value, currency)} – {format_amount(val2, currency)}",
            }
    if _UPTO.search(before):
        return {"amount_min": None, "amount_max": value, "currency": currency, "amount_text": f"Up to {format_amount(value, currency)}"}
    if _FROM.search(before):
        return {"amount_min": value, "amount_max": None, "currency": currency, "amount_text": f"From {format_amount(value, currency)}"}
    return {"amount_min": value, "amount_max": value, "currency": currency, "amount_text": format_amount(value, currency)}


# --------------------------------------------------------------------------- dates

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4,
    "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9,
    "september": 9, "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MON = r"(?P<mon>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_DATE_PATTERNS = [
    re.compile(rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of)?\s+{_MON},?\s+(?P<year>20\d\d)\b", re.I),
    re.compile(rf"\b{_MON}\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<year>20\d\d)\b", re.I),
    re.compile(r"\b(?P<year>20\d\d)-(?P<month>\d{1,2})-(?P<day>\d{1,2})\b"),
    re.compile(r"\b(?P<a>\d{1,2})[/.](?P<b>\d{1,2})[/.](?P<year>20\d\d)\b"),
]
_DEADLINE_CONTEXT = re.compile(
    r"(deadline|closing date|closes?|closing|due date|due|apply (?:by|before)|submit(?:ted)? (?:by|before)|no later than|"
    r"applications? (?:will )?close|last date|until|ends?\b|before)[^.\n]{0,60}$",
    re.I,
)
_ROLLING = re.compile(
    r"rolling basis|rolling (applications?|admissions?|deadline)|open all year|all year round|year[- ]round|"
    r"on an ongoing basis|no (fixed )?deadline|accepted continuously|open continuously|applications are always open",
    re.I,
)


def _date_from_match(m) -> Optional[date]:
    gd = m.groupdict()
    try:
        year = int(gd["year"])
        if gd.get("mon"):
            return date(year, _MONTHS[gd["mon"].lower().rstrip(".")], int(gd["day"]))
        if gd.get("month"):
            return date(year, int(gd["month"]), int(gd["day"]))
        a, b = int(gd["a"]), int(gd["b"])
        if a > 12 and b <= 12:
            return date(year, b, a)  # day-first
        if b > 12 and a <= 12:
            return date(year, a, b)  # month-first
        return None  # ambiguous like 03/04/2027: do not guess
    except (ValueError, KeyError):
        return None


def find_dates(text: str) -> list[tuple[int, int, date]]:
    out = []
    for pat in _DATE_PATTERNS:
        for m in pat.finditer(text or ""):
            d = _date_from_match(m)
            if d:
                out.append((m.start(), m.end(), d))
    out.sort()
    # drop overlapping matches
    dedup, last_end = [], -1
    for s, e, d in out:
        if s >= last_end:
            dedup.append((s, e, d))
            last_end = e
    return dedup


def parse_deadline(text: str) -> tuple[Optional[str], bool]:
    """Return (deadline YYYY-MM-DD or None, rolling)."""
    text = text or ""
    for start, _end, d in find_dates(text):
        before = text[max(0, start - 80): start]
        if _DEADLINE_CONTEXT.search(before):
            return d.isoformat(), False
    return None, bool(_ROLLING.search(text))


def parse_iso_date(value) -> Optional[str]:
    """Accept YYYY-MM-DD (or a longer ISO timestamp) and return YYYY-MM-DD, else None."""
    if not value or not isinstance(value, str):
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", value.strip())
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


# --------------------------------------------------------------------------- emails, fees

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
FREE_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "ymail.com", "hotmail.com", "outlook.com",
    "live.com", "aol.com", "icloud.com", "protonmail.com", "proton.me", "mail.com", "gmx.com", "zoho.com",
    "yandex.com", "rocketmail.com", "msn.com",
}


def find_emails(text: str) -> list[str]:
    seen, out = set(), []
    for e in EMAIL_RE.findall(text or ""):
        e = e.strip(".").lower()
        if e not in seen and not e.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")):
            seen.add(e)
            out.append(e)
    return out


_NO_FEE = re.compile(
    r"\bno (?:application |registration |entry |processing )?fees?\b|free to (?:apply|enter|participate)|free of charge|"
    r"(?:does|do|will) not (?:charge|require) (?:any |an )?(?:application |registration )?(?:fees?|payment)|"
    r"without (?:any |paying (?:a |any )?)?(?:application )?fees?|at no cost|never (?:ask|charge)[^.]{0,40}(?:fee|money|payment)|"
    r"(?:is|are) free\b",
    re.I,
)
_FEE = re.compile(
    r"\b(?:application|registration|entry|processing|form|submission|administrative|admin|handling|release|clearance|activation|"
    r"verification|disbursement|approval)\s+fees?\b|\bpay(?:ing)? (?:a |the |an )?(?:small |token |one-off |non-refundable )?(?:fee|charge)\b|"
    r"\bfees? of\s*(?:₦|\$|€|£|N|NGN|USD)\s?\d|non-refundable (?:fee|payment)|\bpay\s*(?:₦|N|NGN|\$|USD)\s?\d",
    re.I,
)


def detect_application_fee(text: str) -> Optional[bool]:
    text = text or ""
    stripped = _NO_FEE.sub(" ", text)
    if _FEE.search(stripped):
        return True
    if _NO_FEE.search(text):
        return False
    return None


# --------------------------------------------------------------------------- classification

_TYPE_PATTERNS = [
    ("pitch_competition", re.compile(r"\bpitch(?:ing)?\b", re.I)),
    ("accelerator", re.compile(r"accelerat(?:or|ion programme|ion program)|incubat(?:or|ion)|bootcamp|venture builder", re.I)),
    ("equity_investment", re.compile(r"equity (?:investment|funding|financing)|venture capital|\bpre-seed\b|seed (?:round|investment)|invest(?:s|ing)? in (?:early[- ]stage|startups)|call for (?:startups|investment)", re.I)),
    ("fellowship", re.compile(r"\bfellows(?:hip)?s?\b", re.I)),
    ("prize", re.compile(r"\bprizes?\b|\bawards?\b(?! (?:winners|ceremony))|\bcompetition\b|\bchallenge\b", re.I)),
    ("grant", re.compile(r"\bgrants?\b|call for proposals|\bfunding\b|\bfund\b", re.I)),
]


def guess_type(title: str, text: str) -> Optional[str]:
    for source in (title or "", (text or "")[:3000]):
        for name, pat in _TYPE_PATTERNS:
            if pat.search(source):
                return name
    return None


_SECTOR_PATTERNS = {
    "agriculture": r"agri|farm|agro|food security|livestock|fisher|crop",
    "technology": r"\btech\b|technology|digital|software|\bAI\b|artificial intelligence|ICT|innovation hub|startups?",
    "fintech": r"fintech|financial inclusion|payments?|mobile money|digital finance",
    "health": r"health|medical|clinical|disease|vaccin|malaria|hiv|nutrition|maternal",
    "education": r"education|school|teacher|learning|edtech|literacy|scholar",
    "climate": r"climate|carbon|net[- ]zero|resilien|adaptation|mitigation",
    "energy": r"energy|solar|renewable|electricity|off-grid|clean cooking",
    "environment": r"environment|biodiversity|conservation|waste|recycl|circular economy|ocean",
    "creative_arts": r"\barts?\b|artist|creative|film|music|culture|cultural|literature|photograph|fashion",
    "media": r"media|journalis|storytell|broadcast",
    "manufacturing": r"manufactur|industr|processing plant|factory",
    "research": r"research|scientific|science|laborator|phd|postdoc",
    "social_impact": r"social (?:impact|enterprise|innovation)|community development|poverty|humanitarian|civil society",
    "women": r"\bwomen\b|female|gender|girls",
    "youth": r"\byouth\b|young (?:people|africans|entrepreneurs|leaders|nigerians)|aged 18",
    "governance": r"governance|democracy|human rights|accountability|rule of law|anti-corruption|elections",
    "water_sanitation": r"\bwater\b|sanitation|\bwash\b|hygiene",
    "trade": r"\btrade\b|export|afcfta|commerce",
}
_SECTOR_RE = {k: re.compile(v, re.I) for k, v in _SECTOR_PATTERNS.items()}


def guess_sectors(title: str, text: str, limit: int = 4) -> list[str]:
    blob = f"{title}\n{(text or '')[:5000]}"
    scored = []
    for name, pat in _SECTOR_RE.items():
        hits = len(pat.findall(blob)) + 3 * len(pat.findall(title or ""))
        if hits:
            scored.append((-hits, name))
    return [name for _, name in sorted(scored)[:limit]]


_APPLICANT_PATTERNS = {
    "startup": r"start-?ups?|early[- ]stage|founders?|entrepreneurs?",
    "sme": r"\bSMEs?\b|\bMSMEs?\b|small (?:and medium|businesses|business)|enterprises",
    "ngo": r"\bNGOs?\b|non-?profit|civil society|\bCSOs?\b|charit|community[- ]based organi",
    "researcher": r"researchers?|research institutions?|universit|academics?|scientists?|\bphd\b|postdoc",
    "student": r"\bstudents?\b|undergraduate|graduate students",
    "creative": r"artists?|creatives?|filmmakers?|writers?|musicians?|photographers?|designers?",
    "government": r"government (?:agencies|institutions|ministries)|public (?:sector )?institutions|local governments?|municipalit",
    "individual": r"\bindividuals?\b|young people|persons aged|citizens|journalists?",
}
_APPLICANT_RE = {k: re.compile(v, re.I) for k, v in _APPLICANT_PATTERNS.items()}


def guess_applicant_types(title: str, text: str) -> list[str]:
    blob = f"{title}\n{(text or '')[:5000]}"
    return [name for name, pat in _APPLICANT_RE.items() if pat.search(blob)]


# --------------------------------------------------------------------------- eligibility

COUNTRY_NAMES = {
    "nigeria": "NG", "nigerian": "NG", "ghana": "GH", "ghanaian": "GH", "kenya": "KE", "kenyan": "KE",
    "south africa": "ZA", "south african": "ZA", "egypt": "EG", "egyptian": "EG", "ethiopia": "ET",
    "ethiopian": "ET", "rwanda": "RW", "rwandan": "RW", "uganda": "UG", "ugandan": "UG", "tanzania": "TZ",
    "tanzanian": "TZ", "senegal": "SN", "senegalese": "SN", "cameroon": "CM", "cameroonian": "CM",
    "zimbabwe": "ZW", "zimbabwean": "ZW", "zambia": "ZM", "zambian": "ZM", "morocco": "MA", "moroccan": "MA",
    "côte d'ivoire": "CI", "cote d'ivoire": "CI", "ivory coast": "CI", "mozambique": "MZ", "malawi": "MW",
    "sierra leone": "SL", "liberia": "LR", "benin": "BJ", "togo": "TG", "niger": "NE", "mali": "ML",
    "burkina faso": "BF", "botswana": "BW", "namibia": "NA", "tunisia": "TN", "algeria": "DZ",
    "sudan": "SD", "somalia": "SO", "the gambia": "GM", "gambia": "GM", "guinea": "GN", "angola": "AO",
    "india": "IN", "pakistan": "PK", "bangladesh": "BD", "philippines": "PH", "indonesia": "ID",
    "united states": "US", "u.s. citizens": "US", "canada": "CA", "canadian": "CA", "united kingdom": "GB",
    "uk-based": "GB", "brazil": "BR", "mexico": "MX",
}
_NEG_NIGERIA = re.compile(
    r"nigeri(?:a|ans?)[^.]{0,30}\b(?:are|is) not eligible|(?:except|excluding|other than)[^.]{0,80}\bnigeri(?:a|ans?)\b|"
    r"not open to[^.]{0,60}nigeri",
    re.I,
)
_GLOBAL = re.compile(
    r"\bworldwide\b|all countries|any country|all nationalities|anywhere in the world|open to (?:applicants|individuals|organi[sz]ations) (?:from )?(?:around the world|globally|all over the world)|"
    r"\bglobal(?:ly)? (?:call|competition|applicants|open)|open (?:to )?(?:all|everyone)|international applicants|no nationality restrictions|"
    r"low[- ] and middle[- ]income countries|\bLMICs?\b|developing countries|global south",
    re.I,
)
_AFRICA = re.compile(r"\bafrica(?:n|ns)?\b|pan-african|across the continent", re.I)
_SSA = re.compile(r"sub-saharan", re.I)
_WEST = re.compile(r"west africa|ecowas", re.I)
_RESTRICT = re.compile(r"(?:citizens?|residents?|nationals?) of|based in|registered in|-based\b|only|must be", re.I)


def guess_eligibility(text: str) -> dict:
    """Return nigerians_eligible, eligible_countries and scope stated in the text (or None/[])."""
    text = text or ""
    if _NEG_NIGERIA.search(text):
        return {"nigerians_eligible": False, "eligible_countries": [], "scope": None}
    if _GLOBAL.search(text):
        return {"nigerians_eligible": True, "eligible_countries": ["ALL"], "scope": "global"}
    lower = text.lower()
    mentioned = sorted({iso for name, iso in COUNTRY_NAMES.items() if re.search(rf"\b{re.escape(name)}\b", lower)})
    if _AFRICA.search(text) and not (mentioned and _RESTRICT.search(text) and "NG" not in mentioned and len(mentioned) == 1):
        if _WEST.search(text):
            return {"nigerians_eligible": True, "eligible_countries": list(WEST_AFRICA_ISO2), "scope": "africa"}
        if _SSA.search(text):
            return {"nigerians_eligible": True, "eligible_countries": list(SUB_SAHARAN_ISO2), "scope": "africa"}
        if mentioned and "NG" in mentioned and len(mentioned) > 1 and all(c in AFRICA_ISO2 for c in mentioned):
            return {"nigerians_eligible": True, "eligible_countries": mentioned, "scope": "africa"}
        return {"nigerians_eligible": True, "eligible_countries": list(AFRICA_ISO2), "scope": "africa"}
    if "NG" in mentioned:
        if len(mentioned) == 1:
            return {"nigerians_eligible": True, "eligible_countries": ["NG"], "scope": "nigeria"}
        scope = "africa" if all(c in AFRICA_ISO2 for c in mentioned) else "global"
        return {"nigerians_eligible": True, "eligible_countries": mentioned, "scope": scope}
    if mentioned and _RESTRICT.search(text):
        return {"nigerians_eligible": False, "eligible_countries": mentioned, "scope": None}
    return {"nigerians_eligible": None, "eligible_countries": [], "scope": None}


def scope_from_countries(countries: list[str]) -> Optional[str]:
    if not countries:
        return None
    if "ALL" in countries:
        return "global"
    if countries == ["NG"]:
        return "nigeria"
    if all(c in AFRICA_ISO2 for c in countries):
        return "africa"
    return "global"


# --------------------------------------------------------------------------- funder, calls

_ORG_RE = re.compile(
    r"\b((?:[A-Z][\w&.'’-]*\s){0,6}(?:Foundation|Fund|Bank|Trust|Institute|Agency|Council|Commission|Initiative|"
    r"Organi[sz]ation|Alliance|Academy|Society|Corporation|Ventures|Capital|Embassy|Ministry))\b"
)


def guess_funder(title: str, text: str) -> Optional[str]:
    for blob in (title or "", (text or "")[:1500]):
        m = _ORG_RE.search(blob)
        if m:
            name = re.sub(r"^(?:The|Apply|Call|For|Applications?|Open)\s+", "", m.group(1).strip())
            if len(name.split()) >= 2:
                return name
    return None


_CALL_SIGNAL = re.compile(
    r"applications? (?:are |is )?(?:now )?open|apply now|apply here|apply (?:online|today)|call for (?:applications|proposals|submissions|entries|nominations)|"
    r"submit (?:your|an) application|application deadline|deadline for applications|now accepting|accepting applications|applications close|"
    r"open call|registration is open|nominations are open|how to apply",
    re.I,
)
_CLOSED_SIGNAL = re.compile(r"applications? (?:are |is |have )?(?:now )?closed|call (?:is|has) closed|no open calls?|not currently accepting", re.I)


def looks_like_open_call(text: str) -> bool:
    text = text or ""
    if _CLOSED_SIGNAL.search(text) and not re.search(r"applications? (?:are |is )?now open", text, re.I):
        return False
    return bool(_CALL_SIGNAL.search(text))


# --------------------------------------------------------------------------- templated text (our own words)

TYPE_LABEL = {
    "grant": "grant",
    "pitch_competition": "pitch competition",
    "accelerator": "accelerator programme",
    "equity_investment": "equity investment call",
    "fellowship": "funded fellowship",
    "government_programme": "government funding programme",
    "prize": "prize",
}
APPLICANT_LABEL = {
    "individual": "individuals", "startup": "startups", "sme": "small businesses", "ngo": "non-profits",
    "researcher": "researchers", "student": "students", "creative": "creatives", "government": "public bodies",
}
SCOPE_LABEL = {"nigeria": "in Nigeria", "africa": "across Africa", "global": "worldwide"}


def _join(words: list[str]) -> str:
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def human_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {d.strftime('%B %Y')}"


def template_summary(item: dict) -> str:
    label = TYPE_LABEL.get(item.get("opportunity_type") or "grant", "funding opportunity")
    who = _join([APPLICANT_LABEL[a] for a in (item.get("applicant_types") or [])[:3] if a in APPLICANT_LABEL]) or "eligible applicants"
    where = SCOPE_LABEL.get(item.get("scope") or "", "")
    funder = item.get("funder")
    first = f"{'A' if not funder else funder + ':'} {label} for {who}{' ' + where if where else ''}".strip()
    first = first[0].upper() + first[1:] + "."
    parts = []
    if item.get("amount_text"):
        parts.append(f"Funding: {item['amount_text']}")
    if item.get("deadline"):
        parts.append(f"closes {human_date(item['deadline'])}")
    elif item.get("rolling"):
        parts.append("applications are accepted on a rolling basis")
    second = ("; ".join(parts) + ".") if parts else ""
    if second:
        second = second[0].upper() + second[1:]
    return f"{first} {second}".strip()


def template_eligibility(item: dict) -> list[str]:
    points = []
    scope = item.get("scope")
    countries = item.get("eligible_countries") or []
    if countries == ["NG"] or scope == "nigeria":
        points.append("Open to applicants in Nigeria")
    elif scope == "africa":
        points.append("Open to applicants from African countries, including Nigeria")
    elif "ALL" in countries:
        points.append("Open to applicants from any country")
    who = [APPLICANT_LABEL[a] for a in (item.get("applicant_types") or []) if a in APPLICANT_LABEL]
    if who:
        points.append("For " + _join(who[:4]))
    if item.get("sectors"):
        points.append("Focus: " + _join([s.replace("_", " ") for s in item["sectors"][:3]]))
    if item.get("application_fee") is False:
        points.append("No application fee")
    elif item.get("application_fee") is True:
        points.append("Charges an application fee")
    return points[:4]
