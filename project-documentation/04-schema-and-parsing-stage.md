# 04. Schema and parsing stage

Code: `backend/omnidocs/pipeline/record.py`, `backend/omnidocs/pipeline/parsing.py` · Tests: `backend/tests/test_record.py`, `backend/tests/test_parsing.py`
Previous: [03. OCR stage](03-ocr-stage.md) · Next: [05. Rules and JSON](05-rules-and-json-stage.md)

## In 30 seconds

> The schema defines what a finished invoice record looks like. Every field keeps its value, where on the page it came from, and a status saying whether it can be used. Parsing turns printed text into exact amounts, dates and currency codes. The same text can mean different things: `45.000` is forty-five or forty-five thousand, depending on the country. So the parser returns every sensible reading instead of guessing. One reading is a value, several mean "unclear", and none means "unreadable".

## Flow

```
"RM 47.70"  (text from the OCR stage)
   |- clean look-alike characters (special spaces, dashes, wide digits)
   |- parse_amount / parse_date / parse_currency
   |- Reading: all the possible values
   '- FieldValue: value + options + source + status
```

| Reading | Example | Status |
|---|---|---|
| Exactly one | `47.70` is 47.70 | `found` |
| Several | `45.000` is 45000 or 45 | `unclear`, all options kept |
| None, but there was text | `4S.00` | `unreadable` |
| No text was found for the field | | `missing` |

**This stage does not choose fields.** It can say that `47.70` is an amount, but not that it is the *total*. The [rules](05-rules-and-json-stage.md) do that next, and they fill in the record.

## The schema (`record.py`)

| Model | What it holds |
|---|---|
| `Record` | Vendor, address, invoice number, date, currency, items, subtotal, discount, service, tax, rounding, total, paid, change |
| `LineItem` | Description, quantity, unit price, amount |
| `FieldValue` | One field: value, options, source and status |
| `Source` | Page, original text, box, label and OCR confidence |

One field as JSON:

```json
{
  "value": "47.70",
  "options": [],
  "source": {"page": 1, "text": "RM 47.70", "box": [700, 390, 860, 430], "label": "TOTAL", "confidence": 0.99},
  "status": "found"
}
```

- `status` is **worked out** from the other parts, never set by hand, so it can't contradict them.
- `source.text` is the text before parsing, so a reviewer can compare it with the value.
- Money is written to JSON as text (`"47.70"`), so no digits are lost.

## The parsers (`parsing.py`)

| Function | Job |
|---|---|
| `parse_amount` | One amount, with or without a currency sign |
| `parse_date` | The date in a text; a label or time around it is fine |
| `parse_currency` | The currency, as a code such as `EUR` |
| `find_decimal_mark` | Which mark a document uses for cents, judged from its clear amounts |
| `_clean` | One form for look-alike characters |

Try it by hand:

```bash
cd backend
uv run python -m omnidocs.pipeline.parsing "RM 1,234.50" 45.000 03/04/2026
```

### How an amount is read

1. Remove the currency sign, and note a minus or brackets: `($5.00)` is -5.00.
2. Try three ideas: no cents, `.` marks the cents, `,` marks the cents.
3. Keep an idea only if the rest is a properly grouped number, such as `1,234` or `12,34,567`.
4. If two ideas survive, the amount is unclear.

| Text | No cents | `.` for cents | `,` for cents | Result |
|---|---|---|---|---|
| `45.00` | no, a group needs 3 digits | 45.00 | no comma | 45.00 |
| `1.234,56` | no | no | 1234.56 | 1234.56 |
| `45.000` | 45000 | 45.000 | no comma | unclear |

### How an unclear value gets settled

By facts about the document, never by a guess:

- **Currency:** rupiah, yen, won and dong prices are printed without cents, so `Rp45.000` is 45000.
- **Decimal mark:** if the page also has `1,234.56`, then `.` marks the cents.
- **Date order:** `day_first` settles `03/04/2026`.

These facts only choose between several readings. They never overrule text that has just one. The rules supply them, from the page or from the `--currency` and `--day-first` settings.

## Decisions and why

| Decision | Reason | Alternative and its cost |
|---|---|---|
| Return all readings | A wrong guess looks just like a right answer | Assume one country's format: simple, but wrong by 1000 times elsewhere |
| `Decimal`, not `float` | `0.1 + 0.2` as floats is `0.30000000000000004`, which breaks sum checks | Whole cents: also exact, but currencies have different numbers of decimals |
| Don't repair misread characters | Turning `4S.00` into `45.00` hides an OCR error | Repairing: reads more values, but invents evidence |
| `$` alone is unclear | Many countries use it | Assume US dollars: wrong for Canada, Australia, Singapore and others |
| Own parser, not a date library | General date libraries often pick an order for you, and we need to know there were two | A library: more formats and languages, but may hide the doubt |
| Pydantic models | Checks types and gives JSON in both directions | Plain dataclasses: lighter, but we would write the checks ourselves |

## Measured results

Run on 649 labelled amounts from 100 receipts in the CORD v2 validation set:

| | One reading | Unclear | Refused |
|---|---|---|---|
| Currency not known | 103 | 544 | 2 |
| Decimal mark found from the page | 113 | 534 | 2 |
| Currency set to rupiah | 647 | 0 | 2 |

- **What it shows:** knowing the currency matters far more than clever parsing here. That is why currency is planned as a setting for each batch.
- **What it doesn't show:** that every value is correct. CORD's labels are printed text, not numbers, so there was nothing to compare the values with.
- The two refused were `Discount(0%)`, which is not an amount, and `60.000)`, which has a stray bracket.

## Bugs found while building

1. **A field named `date` hid the type `date`.** Pydantic could not build the model. *Fix: import the module as `dt` and use `dt.date`.*
2. **`USD $5` was unclear.** `USD` was ignored because it had no number right beside it. *Fix: allow a currency sign in between.*
3. **`@28,000` and `:9,000` were refused.** Found on the CORD receipts, not in my tests. *Fix: skip `@`, `:`, `=` and `+` at the start.*

4. **`.20000` was read as 0.2.** The real price was `20,000`, and OCR had misread it. Found while building the rules, where it became a wrong total. *Fix: a number may start with a mark only if at most two digits follow, as in `.50`.*
5. **Quantities could mislead `find_decimal_mark`.** `1.00` beside `45.000` suggested that `.` marks the cents, which would make the price 45. *Fix: such weak hints no longer count against an unclear price.*

One trap was avoided by design: the dot in `Rs.500` belongs to `Rs.`. Removing only `Rs` would leave `.500`, which is half a rupee.

## Interview questions

**Why not just use `float(text)`?**
It fails on `1,234.50` and `RM 47.70`, silently reads `45.000` as 45, and can't store most decimal amounts exactly.

**Isn't sending unclear values to a person just avoiding the problem?**
No, it is the last step. The currency and the decimal mark are tried first. With the currency known, none of the 649 CORD amounts stayed unclear. A person sees only what the document itself can't settle.

**Why keep the options instead of just saying "unclear"?**
Later checks can use them. If the items add up to 45000, that supports one option. A reviewer can also pick one with a click instead of typing.

**What is the difference between `missing` and `unreadable`?**
`missing` means nothing was found for the field. `unreadable` means text was found but could not be parsed, so the source shows a reviewer where to look. `missing` does not prove the field is absent from the paper, because OCR may have missed it.

**Can a parsed value still be wrong?**
Yes. If OCR reads `47.70` as `41.70`, it parses perfectly. Parsing checks the form, not the truth. The arithmetic checks come later.

**Why does `12.30` count less when finding the decimal mark?**
It could be a time. `1,234.56` settles the question alone, but two amounts like `12.30` are needed. If amounts disagree, no mark is chosen.

**What does `1.2.10` give?**
Two dates in 2010, so it is unclear. It could also be a version number. The parser only knows the shape, so the rules must decide where to look for a date.

## Known weaknesses

1. **`26/03/14` is always read as 26 March 2014.** Year-first dates with a two-digit year are never offered, so on such a document this would be wrong without a warning. *Reason: offering it would make many ordinary dates unclear.*
2. **`2 500` is read as 2500**, even if it was a quantity beside a price. Both forms are real, and only the layout can tell them apart.
3. **English month names only.** `14 Mei 2026` gives no date.
4. **Any plain number is an amount.** `20260314` parses as twenty million. The rules must use labels and positions.
5. **One misread mark can block `find_decimal_mark`**, because it needs all the amounts to agree. That leaves more values unclear, but not wrong.
6. **The no-cents list assumes how prices are printed.** A rupiah price with three decimals would be misread, though this is very unlikely.
7. **Limited currency list:** about 40 codes, and `$` offers only seven common dollar and peso currencies.
8. **No field yet for tips.**

## What the tests prove

There are 93 test cases for this stage. The most important ones:
- 28 ways of writing an amount give the exact value, with `47.70` never becoming `47.7`
- `45.000` is unclear, and a known currency or decimal mark settles it
- a known decimal mark never overrules a clear amount
- 17 ways of writing the same date agree, including ones where OCR lost a space
- `31/02/2026`, phone numbers and IP addresses are not dates
- words such as `TRY OUR TEA` are not Turkish lira
- zero is a value, not a missing field
- a record converted to JSON and back is identical

## Test yourself

Answer aloud before looking back.

1. Walk through how `1.234,56` is read. Why does only one idea survive?
2. Why does a known currency help so much on the CORD receipts?
3. Why is `status` calculated instead of stored?
4. A page has `45.000` and `12.30`. Can the system decide what `45.000` means?
5. How would you prove that parsed values are correct, and not only parseable?

<details>
<summary>Hints for 4 and 5</summary>

**4.** No. `12.30` may be a time, so it is not enough on its own. A second amount like it, one like `1,234.56`, or the currency would settle it.

**5.** Write the expected numbers by hand for a set of receipts, without looking at the system's answers, and compare. Count "unclear" separately from "wrong", because a wrong value that looks right does the most harm.
</details>
