# 05. Rules and JSON stage

Code: `backend/omnidocs/pipeline/rules.py`, `backend/omnidocs/pipeline/run.py` · Tests: `backend/tests/test_rules.py`, `backend/tests/test_run.py`
Previous: [04. Schema and parsing](04-schema-and-parsing-stage.md) · Next: [06. Validation](06-validation-stage.md)

## In 30 seconds

> The rules decide what each piece of text means: which number is the total, which text is the vendor. They work like a person skimming a receipt: find the word `TOTAL`, then look right along the same line, or just below. `Cash`, `Change` and `Subtotal` have meanings of their own, so they can never be taken for the total. Every value keeps its place on the page. The rules are few and general on purpose. Unusual layouts are left to a model, and the sum checks tell us when it is needed.

## Flow

```
OCR or PDF text
   |- group pieces into printed rows (follows the tilt)
   |- mark the labels: total, subtotal, tax, cash, change...
   |- find the currency and the decimal mark for this document
   |- for each label: amount in the same piece -> to the right -> just below
   |- vendor, address, date, invoice number, items
   '- Record --> sum checks --> record.json
```

## The code, piece by piece

| Function | Job |
|---|---|
| `extract` | The main function: page text in, `Record` out |
| `group_rows` | Puts pieces on the same printed line together, even on a tilted photo |
| `_kind` | What a label means. The first match wins, so `Total Tax` is a tax |
| `_amount_for` | Finds the amount that belongs to a label |
| `_settle` | Makes one field from all the places that give it |
| `_total` | Chooses between the total and the amount still owed |
| `_tax` | Adds up CGST and SGST |
| `_tax_table` | Proves the tax on lines such as `GST 12%  1000  60  60` with its rate |
| `_items` | Lines above the totals with a name and an amount in the same column as the total |
| `_vendor` | A company name or the largest print, above the first price |
| `_date` | A labelled date first; due and delivery dates are ignored |
| `AmountReader` | Reads amounts using what is known about this document |

In `run.py`, `process` connects all the stages and writes the JSON file.

```bash
cd backend
uv run python -m omnidocs.pipeline.run receipt.jpg --currency EUR --day-first
```

`--month-first` reads `03/04` as March 4, and `--no-model` uses the rules only. The result is saved as `record.json` beside the stored original, in `data/`, which git ignores.

```json
{
  "read_by": "rules",
  "record": {"vendor": {"value": "Example Trading Ltd", "...": "..."}, "total": {"value": "47.70", "...": "..."}},
  "validation": {"verdict": "passed", "checks": ["..."]}
}
```

## How the main cases work

| On the page | Result | Why |
|---|---|---|
| `TOTAL ... 47.70` | total 47.70 | Same row, to the right |
| `TOTAL: RM 47.70` | total 47.70 | Label and amount in one piece |
| `Invoice Number` above `INV-7` | invoice number INV-7 | Just below the label |
| `Tax 6% 45.00 2.70` | tax 2.70 | The last amount wins, and rates don't count |
| `Total 45.00`, then `Grand Total 47.70` | total 47.70 | A grand total is the stronger label |
| `Total 45.00` and `Total 47.70` | unclear, both kept | Nothing says which is right |
| `CGST 2.50` and `SGST 2.50` | tax 5.00 | India prints one tax in two parts |
| `GST 2.50` and `PST 2.50` | unclear: 5.00 or 2.50 | Perhaps two taxes, perhaps one shown twice. The sums choose later |
| `GST 12%  1000.00  60.00  60.00` | tax 120.00 | 12% of 1000 = 60 + 60, so no guess is needed |
| `Tax 2.70   Add Other 0.00` | tax 2.70 | Words after an amount start something else |
| `Total 80.00`, `Balance due 0.00` | total 80.00 | Nothing is owed, because it was paid |
| `Total 80.00`, `Balance due 30.00` | unclear, both kept | Partly paid. The sums choose later |
| `Consulting`, then `5 HRS x 2,480.00` | item `Consulting` | The second line is a quantity, not a name |
| `2 0417 ACME Red Socks` | name unclear | Several table columns ran together, so the model is asked |

## Decisions and why

| Decision | Reason | Alternative and its cost |
|---|---|---|
| Rules before any model | Instant, free and explainable; enough for most simple receipts | A model for everything: about 4 seconds each, and it can invent values |
| **No rules for one shop or layout** | The list would never end, and each new rule can break older receipts | Templates: accurate for known shops, useless for new ones |
| Labels for the *wrong* amounts too | Knowing what `Cash` means stops it from becoming the total | Taking the largest number: often picks the cash paid |
| Keep disagreements | A silent choice hides a mistake | Taking the last total: usually right, but wrong without a warning |
| A vendor needs signs of a shop header | Without them, a product was taken for the shop | Always answering: looks complete, but often wrong |

**The test for a new rule:** would it be true for a shop we have never seen? If not, it is the model's job.

## Measured results

Rules only, on the CORD v2 validation set with the currency set to rupiah. The rules were written while looking at the first 50 receipts, then tested on 50 others.

| | First 50 | Other 50 |
|---|---|---|
| Total correct | 47 of 48 | **43 of 50** |
| Total wrong | 0 | **0** |
| Subtotal correct | 28 of 32 | 31 of 35 |
| Tax correct | 24 of 25 | 17 of 22 |
| Item amounts found | 113 of 119 | 82 of 101 |

The right-hand column is the honest one. The totals that were not correct were missing or flagged, not wrong. One tax was wrong, because OCR misread a digit.

CORD hides shop names and dates, so **vendor, address, date and invoice number were only tested on made-up documents.**

## Bugs found while building

1. **A product was named as the shop on 98 of 100 receipts.** CORD blurs the shop name, so the rules took the first text they saw. *Fix: use only text above the first price, and require a phone number, date, receipt number or company name near it. Now 0 of 100. Lesson: also test what happens when the answer is not there.*
2. **A misread `.20000` became a total of 0.2.** *Fix: in the parser, see stage 04.*
3. **`Cashier 52014` could count as cash paid.** Noticed while adding the payment fields. *Fix: `Cashier` has its own meaning.*
4. **A test failed on text that slopes upwards.** The rules were right; my test drew the boxes wrongly.

5. **`Balance due 0.00` became the total** on paid invoices, because it counted as a grand total. *Fix: what is owed is now a separate thing. Found by the evaluation.*
6. **Half the tax.** CGST and SGST were offered as "one or the sum", and the model then picked one. *Fix: add them, as they are always two parts of one tax.*
7. **Tax read as 0.00** from an unrelated `0.00` further along the line, and the sums still passed. *Fix: stop at the next words, and prove the tax with its rate.*

## Interview questions

**Why rules at all, when models can read receipts?**
They are free, instant and give the same answer every time. On 100 receipts the rules plus the sum checks were enough for 70. The model is needed only for the rest.

**Isn't the CGST and SGST rule exactly the kind of special case you avoid?**
It is about how a country's tax works, not how one shop prints a page. It is true for every GST bill in India, including shops I have never seen.

**Don't rules become impossible to maintain?**
They do if every layout gets one. So the rules hold only what is true almost everywhere, and there is a way to notice when they fail: the sums stop adding up. I did not have to make the rules perfect, only make their failures visible.

**Why not take the largest number as the total?**
Cash paid is often larger than the total, and an invoice number or phone number can be larger still.

**How do you match a label with its amount on a tilted photo?**
I follow the slope of the text from one piece to the next. A straight horizontal line would hit the row above or below.

**What if `TOTAL` appears in the table heading?**
A row with at least two column words and no digits is a heading, so its `Total` is not a label for an amount.

**How do you know that the rules are not fitted to your test data?**
I wrote them on one half and measured on the other. Both halves come from the same dataset, though, mostly Indonesian receipts, so other kinds of documents still need testing.

## Known weaknesses

1. **Items on two lines are read wrongly**, for example a code with a price above a name with a tax value. This is left to the model on purpose.
2. **Labels are mostly English**, plus a few Indonesian and European words.
3. **Vendor by position is a guess.** A slogan in large print could win.
4. **Any date without a label counts**, even one inside a returns policy. Two dates make the field unclear.
5. **An invoice number with spaces is cut** at the first space.
6. **A number before an item name is taken as its quantity**, though it may be a line number.
7. **Crowded wholesale bills are hard.** On five of eight real GST bills the rules found no items, so the model does that work. See [08. Evaluation](08-evaluation-stage.md).

## What the tests prove

There are 55 test cases for this stage. The most important ones:
- a whole receipt is read correctly when level and when tilted either way
- an invoice with columns, and with values below their labels
- nine look-alikes, such as `Total Items` and `Cash`, are never the total
- totals that disagree are unclear, and a misread total is not replaced
- a photo and a digital PDF give the same record, and the saved JSON is identical when read back
- tax in two parts, tax lines with one or two rates, and a misread tax line
- the total of an invoice that is paid, unpaid or partly paid
- one bad file does not stop the others

## Test yourself

Answer aloud before looking back.

1. Why does the system need to know what `Change` means?
2. Someone asks you to add a rule for one supermarket chain. What do you say?
3. How did a product become the vendor, and why did normal tests not show it?
4. Why is the "other 50" column more honest?
5. A receipt has two different totals. What are the options, and what does this system do?

<details>
<summary>Hints for 2 and 5</summary>

**2.** Ask whether it holds for shops we have never seen. If not, let the receipt fail the sums and go to the model. If many receipts fail in the same way, look for the general cause.

**5.** Take the last, take the largest, or keep both. We keep both as options, and the sums choose if only one of them works.
</details>
