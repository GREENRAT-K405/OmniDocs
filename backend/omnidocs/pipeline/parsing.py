"""Parsing: turn printed text into exact values, and admit when it can be read in two ways.

`45.000` is forty-five in one country and forty-five thousand in another, and `03/04/2026` is
March or April. Every function here returns all the sensible readings. One reading means a value;
several mean "unclear"; none means "unreadable". Nothing is guessed, and misread characters are
not repaired: `4S.00` is unreadable, not 45.00.

Try it:  uv run python -m omnidocs.pipeline.parsing "RM 1,234.50" 45.000 03/04/2026
"""

import re
import sys
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class Reading[T]:
    options: tuple[T, ...] = ()

    @property
    def value(self) -> T | None:
        return self.options[0] if len(self.options) == 1 else None


# --- currency ---------------------------------------------------------------------------------

# Signs shared by several countries list their common users, so they stay unclear on their own.
_SIGNS = {
    "€": ("EUR",), "£": ("GBP",), "₹": ("INR",), "₩": ("KRW",), "₫": ("VND",), "฿": ("THB",),
    "₱": ("PHP",), "₺": ("TRY",), "₽": ("RUB",), "₦": ("NGN",), "₪": ("ILS",),
    "US$": ("USD",), "S$": ("SGD",), "A$": ("AUD",), "C$": ("CAD",), "CA$": ("CAD",),
    "HK$": ("HKD",), "NT$": ("TWD",), "NZ$": ("NZD",), "R$": ("BRL",),
    "$": ("USD", "CAD", "AUD", "SGD", "NZD", "HKD", "MXN"),
    "¥": ("JPY", "CNY"),
    "RM": ("MYR",), "zł": ("PLN",), "Rp": ("IDR",), "RP": ("IDR",),
    "Rs": ("INR", "PKR", "LKR", "NPR"), "RS": ("INR", "PKR", "LKR", "NPR"),
    "kr": ("SEK", "NOK", "DKK"), "Kr": ("SEK", "NOK", "DKK"), "KR": ("SEK", "NOK", "DKK"),
}  # fmt: skip
_CODES = [
    "AED",
    "AUD",
    "BHD",
    "BRL",
    "CAD",
    "CHF",
    "CNY",
    "CZK",
    "DKK",
    "EUR",
    "GBP",
    "HKD",
    "HUF",
    "IDR",
    "ILS",
    "INR",
    "JPY",
    "KRW",
    "KWD",
    "LKR",
    "MXN",
    "MYR",
    "NGN",
    "NOK",
    "NPR",
    "NZD",
    "OMR",
    "PHP",
    "PKR",
    "PLN",
    "QAR",
    "RUB",
    "SAR",
    "SEK",
    "SGD",
    "THB",
    "TRY",
    "TWD",
    "USD",
    "VND",
    "ZAR",
]
_CURRENCIES = _SIGNS | {code: (code,) for code in _CODES}

# Prices in these are printed without cents, so `45.000` can only be forty-five thousand.
_NO_CENTS = {"IDR", "JPY", "KRW", "VND"}

# Longest first, so `US$` is not read as `$`. The dot in `Rs.` and `Rp.` belongs to the sign.
_SIGN = "|".join(re.escape(s) for s in sorted(_CURRENCIES, key=len, reverse=True))
_SIGN = rf"(?:(?<![A-Za-z])(?:Rs|RS|Rp|RP|kr|Kr|KR)\.|(?<![A-Za-z])(?:{_SIGN})(?![A-Za-z])|[$€£¥])"


def parse_currency(text: str) -> Reading[str]:
    """The currency named in a piece of text, as a three-letter code.

    Letters such as `RM` or `TRY` count only beside a number, in brackets, or on their own, since
    they are also ordinary words.
    """
    text = _clean(text)
    found: tuple[str, ...] = ()
    for match in re.finditer(_SIGN, text):
        sign, before, after = match[0], text[: match.start()].rstrip(), text[match.end() :].lstrip()
        alone = not before and not after
        bracketed = before.endswith("(") and after.startswith(")")
        beside_number = re.search(r"\d$", before) or re.match(r"[-(]?[$€£¥]?[.,]?\d", after)
        is_word = sign[0].isascii() and sign[0].isalpha() and "$" not in sign
        if is_word and not (alone or bracketed or beside_number):
            continue
        codes = _CURRENCIES[sign.rstrip(".")]
        # `USD $45` agrees on one currency; `€45 / $50` does not.
        both = tuple(c for c in found if c in codes)
        found = both or tuple(dict.fromkeys(found + codes))
    return Reading(found)


# --- amounts ----------------------------------------------------------------------------------

_GROUPS = re.compile(
    r"[1-9]\d{0,2}(?P<mark>[.,' ])\d{3}(?:(?P=mark)\d{3})*"  # 1,234,567
    r"|[1-9]\d?(?:,\d{2})+,\d{3}"  # 12,34,567 (Indian style)
)


def parse_amount(text: str, decimal_mark: str | None = None, currency: str | None = None) -> Reading[Decimal]:
    """The number in a piece of text that holds one amount, with or without a currency sign.

    `decimal_mark` ("." or ",") and `currency` are what is already known about the document. They
    only choose between several readings; they never overrule text that has just one.
    """
    currency = currency or parse_currency(text).value
    text = re.sub(r"^[@:=+\s]+", "", _clean(text))  # as in `@ 12.00` or `: 12.00`
    text = re.sub(rf"^([-(\s]*)(?:{_SIGN}\s*)+", r"\1", text)
    text = re.sub(rf"(?:\s*{_SIGN})+([-)\s]*)$", r"\1", text)
    text = re.sub(r"(?<=\d)\s*[/.,]\s*-$", "", text)  # `500/-` and `45,-` mean "no cents"

    negative = re.fullmatch(r"-\s*(.+)|(.+?)\s*-|\(\s*(.+?)\s*\)", text)
    if negative:
        text = next(part for part in negative.groups() if part)
    text = re.sub(r"\s*([.,])\s*", r"\1", text.strip())  # OCR often adds a space: `45. 00`

    readings: dict[str | None, Decimal] = {}  # by the decimal mark each one assumes
    for mark in (None, ".", ","):
        whole, found, cents = text.partition(mark) if mark else (text, "", "")
        if mark and not (found and re.fullmatch("[0-9]+", cents)):
            continue
        grouped = _GROUPS.fullmatch(whole)
        if grouped and mark and mark in whole:
            continue
        if grouped or re.fullmatch("[0-9]+", whole) or (mark and not whole and len(cents) <= 2):  # `.50`
            digits = re.sub(r"\D", "", whole) or "0"
            readings[mark] = Decimal(f"{digits}.{cents}" if mark else digits)

    if len(readings) > 1:  # only `45.000` and `45,000` get here: is the mark for cents or not?
        cents_mark = next(mark for mark in readings if mark)
        if currency in _NO_CENTS or (decimal_mark and decimal_mark != cents_mark):
            del readings[cents_mark]
        elif decimal_mark == cents_mark:
            del readings[None]
    return Reading(tuple(-n if negative and n else n for n in readings.values()))


def find_decimal_mark(texts: Iterable[str]) -> str | None:
    """Which mark a document uses for cents, judged from its clear amounts. None if not certain.

    `1,234.56` or `1.250.000` settles it alone. `12.30` could be a time, so two of those are
    needed. If the amounts disagree, the answer is None.

    Quantities such as `1.00` can stand beside prices such as `45.000`, so two weak hints never
    turn that price into 45. They can only show that the other mark separates thousands.
    """
    score = {".": 0, ",": 0}
    strong, doubtful = set(), set()
    for word in (word for text in texts for word in text.split()):
        options = parse_amount(word).options
        if len(options) != 1:
            doubtful |= set(re.findall(r"[.,]", word)) if options else set()
            continue
        marks = re.findall(r"[.,]", word)
        if len(marks) >= 2:
            is_grouping = marks[0] == marks[-1]
            other = "," if marks[-1] == "." else "."
            mark = other if is_grouping else marks[-1]
            score[mark] += 2
            strong.add(mark)
        elif re.search(r"\d[.,]\d\d(?!\d)", word):
            score[marks[0]] += 1
    best = max(score, key=score.get)
    if best in doubtful - strong:
        return None
    return best if score[best] >= 2 and min(score.values()) == 0 else None


# --- dates ------------------------------------------------------------------------------------

_MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
_MONTH = "|".join(rf"{m[:3]}(?:{m[3:]})?" if m[3:] else m for m in _MONTHS).replace("sep(", "sept?(")
_START = r"(?<!\d)(?<!\d[./-])"
# OCR often loses the space before a time: `14/03/202618:22`.
_END = r"(?=\d{2}:\d{2}|(?!\d|:\d|[./-]\d))"
_YEAR = r"(?P<y>(?:19|20)\d{2}|\d{2})"
_DAY = r"(?P<d>\d{1,2})"
_NUMBERS = re.compile(rf"{_START}(?P<a>\d{{1,2}})\s*(?P<s>[./-])\s*(?P<b>\d{{1,2}})\s*(?P=s)\s*{_YEAR}{_END}")
_YEAR_FIRST = re.compile(rf"{_START}(?P<y>(?:19|20)\d{{2}})(?P<s>[./-])(?P<m>\d{{1,2}})(?P=s){_DAY}{_END}")
_NAMED = (
    re.compile(
        rf"{_START}{_DAY}(?:st|nd|rd|th)?[\s.,/-]*(?P<m>{_MONTH})[\s.,'/-]*{_YEAR}{_END}", re.IGNORECASE
    ),
    re.compile(rf"(?<![a-z])(?P<m>{_MONTH})[\s.]*{_DAY}(?:st|nd|rd|th)?[\s,]+{_YEAR}{_END}", re.IGNORECASE),
)


def parse_date(text: str, day_first: bool | None = None) -> Reading[date]:
    """The date in a piece of text; a label or a time around it is fine.

    `day_first` is what is known about the document. It only chooses when both orders are possible.
    Two different dates in one text are both returned, so the result is unclear.
    """
    text = _clean(text)
    found: list[date | None] = []
    for match in _YEAR_FIRST.finditer(text):
        found.append(_date(match["y"], match["m"], match["d"]))
    for match in _NUMBERS.finditer(text):
        orders = [_date(match["y"], match["b"], match["a"]), _date(match["y"], match["a"], match["b"])]
        if None not in orders and day_first is not None:
            orders = orders[:1] if day_first else orders[1:]
        found += orders
    for pattern in _NAMED:
        for match in pattern.finditer(text):
            month = next(i for i, name in enumerate(_MONTHS, 1) if name[:3] == match["m"][:3].lower())
            found.append(_date(match["y"], month, match["d"]))
    return Reading(tuple(dict.fromkeys(d for d in found if d)))


def _date(year: str, month: str | int, day: str) -> date | None:
    y = int(year)
    if y < 100:
        y += 2000 if y < 70 else 1900
    try:
        return date(y, int(month), int(day))
    except ValueError:  # such as month 14
        return None


def _clean(text: str) -> str:
    """One form for look-alike characters: wide digits, special spaces, curly quotes, dashes."""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub("[\u2010-\u2015\u2212]", "-", text).replace("\u2019", "'")
    return re.sub(r"\s+", " ", text).strip()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python -m omnidocs.pipeline.parsing TEXT...")
    for arg in sys.argv[1:]:
        print(arg)
        for kind, parse in (("amount", parse_amount), ("date", parse_date), ("currency", parse_currency)):
            options = parse(arg).options
            if options:
                note = "" if len(options) == 1 else "   <- unclear"
                print(f"  {kind:9}{' or '.join(map(str, options))}{note}")
