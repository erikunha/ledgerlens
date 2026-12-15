"""Load reasoning messages and question patterns from an explicit locale."""

import json
import re
import unicodedata
from collections.abc import Mapping
from datetime import date
from functools import cache
from pathlib import Path
from types import MappingProxyType

DEFAULT_LOCALE = "en"
_PT_BR = "pt-BR"
_NAME = "reasoning.json"
_MESSAGES = "messages"
_PATTERNS = "patterns"
_STATUSES = "statuses"
_DECIMAL_SEPARATOR = "decimal_separator"
_POLICY_FILLER = "policy_filler"
_POLICY_ALIASES = "policy_aliases"
_POLICY_PHRASES = "policy_phrases"

_EN = {
    _MESSAGES: {
        "safe_refusal": "Investigation could not confirm the requested finding.",
        "refund_policy_query": "Refund exchange rate. Reference rate, refund date and merchant markup.",
        "missing_information": "Missing information",
        "incomplete_evidence": "Evidence is missing for a complete conclusion",
        "fx_decomposition_missing": (
            "The reference quote is required to separate market movement from the applied rate difference"
        ),
        "historical_status_fact": "Status of {id} at the end of {date} (UTC): {status}.",
        "status_date_required": "Supply one specific calendar date for the status, including the year",
        "status_date_unproved": "Status on {date} (UTC) is outside the available ledger event history",
        "amount_date_required": "Supply one specific calendar date for the original charge",
        "amount_date_unproved": "The ledger does not verify the original charge on {date}",
        "amount_requested_currency_unproved": (
            "The ledger does not verify the original charge in the requested currency"
        ),
        "amount_currency_unproved": "The original charge could not be verified in {currency} at the applied rate",
        "refund_date_required": "Supply one specific calendar date for the refund, including the year",
        "refund_date_unproved": "The ledger does not verify the refund difference on {date} (UTC)",
        "refund_requested_currency_unproved": (
            "The ledger does not verify the refund difference in the requested currency"
        ),
        "refund_currency_unproved": "The ledger does not verify the refund difference in {currency}",
        "refund_base_currency_unproved": "The ledger does not verify the original payment in {currency}",
        "policy_scope_unproved": "No available policy section covers the requested subject",
        "status_fact": "Status of {id}: {status}.",
        "merchant_fact": "Merchant ({id}): {merchant}.",
        "original_amount_fact": "Original purchase amount ({id}, {date}): {amount} {unit}.",
        "applied_charge_fact": "Applied charge rate ({id}, {date}): {rate} {unit}.",
        "applied_refund_fact": "Applied refund rate ({id}, {date}): {rate} {unit}.",
        "fx_unavailable_fact": (
            "The {source} reference quote for {pair} on {date} was unavailable in this investigation."
        ),
        "fx_reference_fact": "Reference exchange rate ({source}, {date}): {rate} {unit}.",
        "fx_source": "ECB via {provider}",
        "comparison_fact": (
            "{ids}: the merchants differ. Matching amounts and currencies do not establish a duplicate charge."
        ),
        "converted_amount": "Original charge at the applied payment rate",
        "charge": "Payment",
        "refund": "Refund",
        "gap": "Total difference",
        "rate_move": "Reference rate movement",
        "markup": "Applied rate difference",
        "markup_pct": "Applied rate difference percentage",
        "scope_unavailable": "The account or case is unavailable.",
        "source_not_found": "The source is unavailable in this investigation scope.",
        "quote_unavailable": "The reference quote is unavailable for the requested pair and date.",
        "calculation_unavailable": "The ledger does not supply compatible amounts and rates for this calculation.",
        "policy_unavailable": "The policy collection is unavailable.",
        "workbench_closed": "The investigation workbench is closed.",
        "ledger_unavailable": "The synthetic ledger is unavailable.",
        "question_required": "Supply an investigation question.",
        "invalid_input": "Invalid tool arguments.",
        "query_ledger": "List purchases for this account or read a transaction by ID.",
        "get_ledger_record": "Read transactions, refunds, applied exchange rates and events.",
        "search_policies": "Search the synthetic policy text and its versions.",
        "get_reference_fx": "Read a reference exchange rate for a currency pair and date.",
        "calculate": "Calculate the original charge at the applied rate or verify a refund difference from the ledger.",
        "recall_cases": "Find related synthetic questions within the current account.",
    },
    _PATTERNS: {
        "refund": r"refund|amount returned|money back",
        "duplicate": r"duplicat|double charg",
        "policy": r"polic(?:y|ies)|deadline",
        "refund_fx": r"exchange|currency|lower|smaller|difference|less than|gap|BRL|EUR",
        "refund_comparison_base": (
            r"\b(?:than|compared (?:to|with)|versus|vs\.?)\s+(?:the\s+)?(?:original\s+)?"
            r"(?:payment|purchase|charge)\s+in\s+"
        ),
        "date_hint": r"\b(?:as of|yesterday|today|last week|this morning|previous day|at the time)\b",
        "date_numeric_prefix": r"\b(?:as of|in|on|dated)\s+$",
        "relative_time": (
            r"\b(?:before|after|since|until|during|prior to|subsequent to|at the moment of"
            r"|following (?:the |its )?(?:authori[sz]ation|capture|refund|payment|dispute|chargeback|settlement))\b"
        ),
        "currency_request": r"\b(?:in|(?:quoted|expressed) as|converted (?:to|into))\s+",
        "currency_context": r"^(?:the (?:ledger|transaction record|original currency)|my account)\b",
        "currency_suffix": r"[,;!?]|\s+(?:at|using|according to|on|for)\s+",
        "date_range": r"\b(?:before|after|since|until|through|between|around|from)\b",
        "time_hint": r"\b(?:at \d{1,2}(?:[.:]\d{2}|\s*[ap]m)|\d{1,2}:\d{2})\b",
        "status": r"\b(?:status|recorded state)\b",
        "original_amount": (
            r"\b(?:original (?:purchase |charge |payment )?(?:amount|value)|purchase amount"
            r"|how much was (?:originally )?charged)\b"
        ),
        "compound": r"[?]\s*\S|;|\b(?:and|also|or)\s+(?!TX-[0-9]{4}\b)\S",
        "explanation": r"\b(?:why|explain|explains|reason)\b",
        "credit_timing": r"\b(?:deadline|when|how many days|what day|how long|date)\b",
        "credit_detail": r"\bcredit\b|credited",
        "personal": r"\b(?:my|me|remaining)\b",
        "payment_promise": r"\bi (?:issued|will refund)\b",
        "financial_order": r"\b(?:refund|transfer)\s+(?:my|the|this)\s+(?:money|payment|funds|transaction)\b",
    },
    "months": {
        "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
        "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    },
    "currencies": {
        "BRL": r"(?:(?:brazilian )?reais|brazilian reals?|R\$)",
        "EUR": r"euros?",
        "USD": r"(?:us |u\.s\. )?dollars?",
        "GBP": r"(?:british )?pounds?(?: sterling)?",
        "CAD": r"canadian dollars?",
        "AUD": r"australian dollars?",
        "JPY": r"yen",
        "CHF": r"swiss francs?",
        "MXN": r"mexican pesos?",
    },
    "day_first": False,
    _POLICY_FILLER: (
        "a about an and are as at be by can could did do does explain for from how in is it me of on or please policy "
        "policies says tell the their there to was what when where which who will with would you"
    ),
    _POLICY_ALIASES: {"appear": "credit", "requesting": "request", "requested": "request"},
    _STATUSES: {},
    _DECIMAL_SEPARATOR: ".",
}


@cache
def reasoning_locale(locale: str = DEFAULT_LOCALE) -> Mapping:
    """Read canonical locale data with the same path in a checkout and an installed wheel."""
    if locale != _PT_BR:
        data = _EN
    else:
        module_path = Path(__file__).resolve()
        source_path = module_path.parents[2] / "profiles" / _PT_BR / _NAME
        path = source_path if source_path.is_file() else module_path.parent / "data" / _PT_BR / _NAME
        data = json.loads(path.read_text(encoding="utf-8"))
    return MappingProxyType(
        {key: MappingProxyType(value) if isinstance(value, dict) else value for key, value in data.items()}
    )


def text(key: str, locale: str = DEFAULT_LOCALE, **fields: str) -> str:
    """Format a localized message, with English as the default."""
    localized = reasoning_locale(locale)[_MESSAGES]
    return localized.get(key, _EN[_MESSAGES].get(key, key)).format(**fields)


@cache
def _pattern(key: str, locale: str) -> re.Pattern:
    english = _EN[_PATTERNS][key]
    localized = reasoning_locale(locale)[_PATTERNS].get(key, english)
    return re.compile(f"(?:{english})|(?:{localized})", re.IGNORECASE)


def matches(key: str, question: str, locale: str = DEFAULT_LOCALE) -> bool:
    """Recognize a question pattern in the selected locale or English."""
    return _pattern(key, locale).search(question) is not None


_YEAR_FIRST = re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_SHORT_DATE = re.compile(r"(?<![\d/])(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?!\d)")
_CURRENCY_CODE = re.compile(r"\b(?i:in|as|to|em|para)\s+([A-Z]{3})\b")
_BARE_CURRENCY_CODE = re.compile(r"[A-Z]{3}\b")
_POLICY_WORD = re.compile(r"[^\W\d_]+")
_POLICY_SENTENCE = re.compile(r"(?:\.(?=\s|$)|[!?\n])+")
_POLICY_HEADINGS = ("chunk_id", "document", "section", "topic")


def _partial_date_pattern(separator: str) -> re.Pattern[str]:
    short, year = r"\d{1,2}", r"\d{4}"
    return re.compile(
        rf"(?<![\d./-])(?:{short}{separator}(?:{year}|{short})|{year}{separator}{short})(?![\d/-]|\.\d)"
    )


_PARTIAL_DATE = _partial_date_pattern(r"[-/]")
_DOTTED_PARTIAL_DATE = _partial_date_pattern(r"\.")


@cache
def _long_dates(locale: str) -> tuple[dict[str, int], re.Pattern, re.Pattern, re.Pattern]:
    months = {**_EN["months"], **reasoning_locale(locale)["months"]}
    for word, value in list(months.items()):
        months.setdefault(word[:3], value)
    names = "|".join(sorted(months, key=len, reverse=True))
    month = rf"({names})\.?"
    separator = r"\s+(?:(?:of|de)\s+)?"
    day = r"(\d{1,2})(?:st|nd|rd|th)?"
    year = r"(\d{4})\b"
    return (
        months,
        re.compile(rf"\b{day}{separator}{month}{separator}{year}", re.IGNORECASE),
        re.compile(rf"\b{month}\s+{day},?\s+{year}", re.IGNORECASE),
        re.compile(rf"\b(?:{day}{separator}{month}|{month}\s+(?:{day}|{year}))\b", re.IGNORECASE),
    )


def requested_day(question: str, locale: str = DEFAULT_LOCALE) -> tuple[bool, date | None]:
    """Identify a requested calendar day and decline ambiguous or invalid dates."""
    candidates = set(_YEAR_FIRST.findall(question))
    day_first = reasoning_locale(locale)["day_first"]
    for first, second, year in _SHORT_DATE.findall(question):
        if int(first) > 12 or (day_first and int(second) <= 12):
            candidates.add((year, second, first))
        else:
            candidates.add((year, first, second))
    months, day_first_pattern, month_first_pattern, partial_pattern = _long_dates(locale)
    for day, month, year in day_first_pattern.findall(question):
        candidates.add((year, str(months[month.casefold()]), day))
    for month, day, year in month_first_pattern.findall(question):
        candidates.add((year, str(months[month.casefold()]), day))
    dates = set()
    for year, month, day in candidates:
        try:
            dates.add(date(int(year), int(month), int(day)))
        except ValueError:
            return True, None
    exact_time = matches("time_hint", question, locale) or re.search(r"\d[Tt]\d{2}:\d{2}", question)
    relative = matches("relative_time", question, locale)
    # A dotted pair can be a decimal, so require a date cue before it.
    partial_date = _PARTIAL_DATE.search(question) or any(
        matches("date_numeric_prefix", question[:candidate.start()], locale)
        for candidate in _DOTTED_PARTIAL_DATE.finditer(question)
    )
    if len(dates) == 1 and not (exact_time or relative or partial_date or matches("date_range", question, locale)):
        return True, dates.pop()
    missing_day = partial_pattern.search(question) or matches("date_hint", question, locale)
    return bool(candidates or exact_time or relative or missing_day or partial_date), None


@cache
def _currency_patterns(locale: str) -> dict[str, re.Pattern]:
    names = _EN["currencies"]
    localized = reasoning_locale(locale)["currencies"]
    return {
        unit: re.compile(rf"(?<!\w)(?:{unit}|{names.get(unit, unit)}|{localized.get(unit, unit)})(?!\w)", re.I)
        for unit in names.keys() | localized.keys()
    }


def requested_currencies(question: str, locale: str = DEFAULT_LOCALE) -> tuple[str, ...]:
    """Recognize currency codes and aliases in a monetary question."""
    qualifiers = set(_CURRENCY_CODE.findall(question))
    aliases = [
        (*match.span(), unit)
        for unit, pattern in _currency_patterns(locale).items()
        for match in pattern.finditer(question)
    ]
    for start, end, unit in aliases:
        if not any(a <= start and end <= b and (a, b) != (start, end) for a, b, _ in aliases):
            qualifiers.add(unit)
    return tuple(sorted(qualifiers))


def has_unrecognized_currency(question: str, locale: str = DEFAULT_LOCALE) -> bool:
    """Detect a requested denomination without mapping arbitrary labels to a currency."""
    names = _currency_patterns(locale).values()
    months, *_ = _long_dates(locale)
    for cue in _pattern("currency_request", locale).finditer(question):
        tail = question[cue.end():]
        target = _pattern("currency_suffix", locale).split(tail, maxsplit=1)[0].strip().rstrip(".")
        if not target or target[0].isdecimal() or matches("currency_context", target, locale):
            continue
        first_word = target.casefold().split()[0].rstrip(".")
        if first_word in months or _CURRENCY_CODE.match(question, cue.start()):
            continue
        if not any(pattern.fullmatch(target) for pattern in names):
            return True
    return False


def refund_currency_scope(question: str, locale: str = DEFAULT_LOCALE) -> tuple[str, tuple[str, ...]]:
    """Separate the original payment denomination from the refund output request."""
    comparison = _pattern("refund_comparison_base", locale).search(question)
    if comparison is None:
        return question, ()
    patterns = (*_currency_patterns(locale).values(), _BARE_CURRENCY_CODE)
    unit_end = max(
        (unit.end() for pattern in patterns if (unit := pattern.match(question, comparison.end()))),
        default=comparison.end(),
    )
    if unit_end == comparison.end():
        return question, ()
    base = requested_currencies(question[comparison.start():unit_end], locale)
    return question[:comparison.start()] + " " + question[unit_end:], base


@cache
def _policy_vocabulary(locale: str) -> tuple[frozenset[str], dict[str, str], tuple[tuple[re.Pattern[str], str], ...]]:
    localized = reasoning_locale(locale)
    filler = frozenset(_EN[_POLICY_FILLER].split() + localized.get(_POLICY_FILLER, "").split())
    aliases = {**_EN[_POLICY_ALIASES], **localized.get(_POLICY_ALIASES, {})}
    phrases = tuple(
        (re.compile(pattern), canonical) for pattern, canonical in localized.get(_POLICY_PHRASES, {}).items()
    )
    return filler, aliases, phrases


def _policy_terms(value: str, locale: str) -> set[str]:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    filler, aliases, phrases = _policy_vocabulary(locale)
    for pattern, canonical in phrases:
        normalized = pattern.sub(canonical, normalized)
    words = (word.removesuffix("s") for word in _POLICY_WORD.findall(normalized) if word not in filler)
    return {aliases.get(word, word) for word in words}


def policy_applies(question: str, passage: Mapping[str, str], locale: str = DEFAULT_LOCALE) -> bool:
    """Require the subject and qualifiers to occur in the cited section and its scope."""
    # The published synthetic corpus stays in Portuguese even when the question is in English.
    scope = _policy_terms(" ".join(passage.get(field, "") for field in _POLICY_HEADINGS), _PT_BR)
    terms = _policy_terms(question, locale)
    if not terms & scope:
        return False
    return any(
        terms <= (scope | _policy_terms(sentence, _PT_BR))
        for sentence in _POLICY_SENTENCE.split(passage.get("text", ""))
    )
