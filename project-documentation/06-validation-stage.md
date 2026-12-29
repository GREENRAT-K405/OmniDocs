# 06. Validation stage

Code: `backend/omnidocs/pipeline/validation.py` · Tests: `backend/tests/test_validation.py`
Previous: [05. Rules and JSON](05-rules-and-json-stage.md) · Next: [07. Backup model](07-backup-model-stage.md)

## In 30 seconds

> OCR can misread a digit and still be fully confident. But a receipt contains its own proof: the items add up to the total, and the cash minus the change equals the total. This stage does that arithmetic. The verdict is passed, failed or unchecked. It works for any shop or layout, so it is how the system notices its own mistakes and decides when to use the model or ask a person.

## The four checks

| Check | What must be true |
|---|---|
| `items` | The items add up to the subtotal, or to the total |
| `total` | Subtotal + tax + service - discount + rounding = total |
| `payment` | Paid - change = total |
| `lines` | Quantity x price = the amount on that line |

Each check is `passed`, `failed` or `not checked`. Together they give a verdict:

| Verdict | Meaning | What happens next |
|---|---|---|
| **passed** | A sum confirms the total, and no other sum disagrees | Done; no model needed |
| **failed** | At least one sum is wrong | The model is asked |
| **unchecked** | There was nothing to add up | The model is asked; never treated as a pass |

`confirmed` lists the fields that a correct sum supports. A vendor or a date is never on it.

## The code, piece by piece

| Function | Job |
|---|---|
| `validate` | Runs the four checks and returns the verdict |
| `settle` | Lets the sums choose between unclear readings |
| `_ways` | The different sums that shops print |
| `_believable` | Rules out a tax of more than half the total |
| `_equal` | Equal apart from rounding: at most 2 in the last printed digit |

## Shops do not all add up the same way

| Receipt | What works |
|---|---|
| Subtotal 45.00, tax 2.70, total 47.70 | Tax is added |
| Subtotal 47.70, tax 2.70, total 47.70 | Tax is already inside the prices |
| Subtotal 90, discount 10, total 90 | The discount is already taken off |

So tax, service and discount are each tried both ways. An amount that was left out of the sum that worked is **not** confirmed by it.

## How sums settle unclear values

`GST 2.50` and `PST 2.50` could mean a tax of 2.50 or 5.00. With a subtotal of 100 and a total of 105, only 5.00 works, so it is chosen. The options stay in the record, to show that there was a choice.

- **Exactly one** combination must work. `45.000` everywhere works as 45 and as 45000, so it stays unclear.
- A clear value is never changed.
- **A tax over half the total is never chosen.** It is usually the price before tax, read beside a tax label.

## Decisions and why

| Decision | Reason | Alternative and its cost |
|---|---|---|
| Arithmetic, not OCR confidence | Confidence says how sure the reader is, not whether it is right | A confidence limit: misses confident mistakes |
| "Unchecked" is its own result | A receipt with only a total has no proof | Counting it as passed: hides the risk |
| One failed sum outweighs one that works | Something was misread, even if the total is right | Majority vote: lets wrong items through |
| Never correct a value | A silent correction could hide an error | Auto-correct: fewer reviews, but invented data |
| Allow 2 in the last digit | Shops round tax | Exact match: many false alarms |

## Measured results

**On 100 CORD receipts, with the rules only:**

| Verdict | Receipts | Total |
|---|---|---|
| Passed | 70 | **All 70 correct** |
| Failed | 22 | 21 correct, 1 without a label. Something else was wrong or missing |
| Unchecked | 8 | 7 had no clear total, 1 without a label |

**Does it catch misread digits?** On the receipts that passed, I changed every digit of the total to every other digit, one at a time. **3,124 of 3,267 changes were caught (96%).** All the missed ones were off by 1 or 2 in the last digit, which rounding allows.

## Bugs found while building

1. **`0.333 x 2.99 = 1.00` failed.** The product has five decimals, so the allowed difference became tiny. *Fix: round the product to the digits that are printed.*
2. **A pass hid wrong items.** On 9 of the 70 passed receipts the items were not exactly right, although the total was. *Lesson: accept field by field, using `confirmed`, not the whole receipt at once.*

3. **Paid invoices failed.** They print the payment as `-80.00`, and -80 is not 80. *Fix: ignore the sign of the payment. Found by the evaluation, after the total was already right.*

## Interview questions

**Can wrong data still pass?**
Yes, in three ways: an error small enough to look like rounding, two errors that cancel out, or a wrong field that takes no part in a sum, such as the vendor. That is why each field has its own status.

**The total was right on 21 of the 22 failed receipts. Isn't that a false alarm?**
Only for the total. In most cases something else was missing or wrong, such as a service charge or an item. A check that is slightly too careful costs a few seconds of model time. One that is too relaxed lets wrong data through.

**Why try tax both ways? Doesn't that make it easier to pass by accident?**
A little. But both kinds of receipt are common, and trying only one would fail many correct ones. The total still has to match to the last digits, and the digit test above was run with this in place.

**What if there is no subtotal?**
The items are used as the starting point: items + tax + service - discount should give the total.

**Why does the system not fix a digit when the sum shows what it should be?**
The sum shows that something is wrong, but not always which number. If the total and the tax disagree, either could be the misread one. Values are only chosen from readings that something actually saw.

**How is this different from a confidence score?**
It is evidence from the document itself, independent of the reader. A calibrated score could be added later for fields that no sum covers.

## Known weaknesses

1. **Names, dates and invoice numbers cannot be checked** this way.
2. **An amount in the wrong field can still add up.** A tax recorded as a service charge gives the same sum.
3. **Errors of 1 or 2 in the last digit pass.**
4. **Zero-price lines pass**, because adding zero changes nothing.
5. **Tips, deposits and part payments** are not understood, so those receipts fail and need a person.
6. **The digit test used the total only for the full count**, with random single-digit changes for other fields.

## What the tests prove

There are 34 test cases for this stage. The most important ones:
- 15 kinds of correct receipts pass, including tax inside the price and a discount printed with a minus
- misread or extra amounts fail
- a receipt with only a total is unchecked, never passed
- one failed sum outweighs one that works
- a tax left out of the sum is not confirmed
- sums that work in two ways settle nothing

## Test yourself

Answer aloud before looking back.

1. Why is "unchecked" different from "passed"?
2. Give a receipt that is wrong but passes.
3. Why can the sums settle `GST` and `PST`, but not `45.000`?
4. Why should one failed check outweigh two that pass?
5. How would you measure how good this stage is?

<details>
<summary>Hints for 2 and 5</summary>

**2.** Tax recorded as a service charge, or a wrong vendor. The sums still work.

**5.** Damage correct receipts on purpose and count how many are noticed. Also count how many correct receipts fail, because each one costs model time or a review.
</details>
