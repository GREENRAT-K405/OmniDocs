# 08. Evaluation stage

Code: `backend/omnidocs/evaluation/` (`samples.py`, `scoring.py`, `run.py`) · Tests: `test_samples.py`, `test_scoring.py`, `test_evaluation.py`
Previous: [07. Backup model](07-backup-model-stage.md) · Next: [09. Human review](09-human-review-stage.md)

## In 30 seconds

> I run the pipeline on 28 documents whose answers I already know, and compare every value. Each one is correct, flagged, missing or wrong. I separate wrong from flagged because they are not equally bad: a flagged value gets fixed by a person, but a wrong one slips through. The worst kind is wrong while the sums passed, because then nobody looks. It showed me five general problems. After fixing them, unnoticed mistakes fell from 15 to 3, and documents that pass on their own rose from 11 to 20 of 28.

## Flow

```
28 documents + their answers
   |
   |- with preprocessing ------ read once --+-- rules only
   |                                        '-- rules + model
   '- without preprocessing --- read once --+-- rules only
                                            '-- rules + model
   |
compare each value with its answer
   |
report.txt (tables) + values.json (every single value)
```

**The main idea: change one thing at a time.** The four ways differ only in the model and in preprocessing, so a change in the score has a clear cause.

## Part 1: the samples

A sample is a document and a JSON file with the same name:

```json
{"kind": "invented", "condition": "clean", "currency": "EUR", "day_first": true, "checked": true,
 "answers": {"vendor": "Northlight Supplies", "total": "118.00", "service": null,
             "items": [{"description": "Desk lamp", "quantity": "2", "amount": ["50.00", "59.00"]}]}}
```

| In the answers | Means |
|---|---|
| One value | The only right answer |
| A list | Any of them is right, such as a price before and after tax |
| `null` | The page does not show it, so finding one is a mistake |
| Left out | Not scored |

| Group | Count | Source, all marked CC BY 4.0 on Hugging Face |
|---|---|---|
| Real Indian GST bills | 8 | `rajdeepsingh67/indian-pharmacy-invoices`, one per supplier |
| Real shop receipts, Malaysia | 6 | `Voxel51/scanned_receipts` (SROIE) |
| Invented GST invoices | 6 | `Divya52/indian-gst-invoices`: clean, scanned and photographed |
| Invented US invoices | 8 | `GenerateRealData/scanned-invoices-ocr`: 4 invoices, each clean and scanned |

- **Real and invented are always reported apart**, because invented ones are tidier and score higher.
- **The real answers were written by reading the images**, checked with sums, and then checked by a person. The sums caught one wrong label in the original dataset.
- **The samples are not in git.** Real bills show phone numbers and bank details. The folder is `datasets/evaluation/`, and private documents can go in it too.

## Part 2: the scoring

| Result | Meaning |
|---|---|
| **correct** | The right value |
| **flagged** | Not sure, so it asked for a person |
| **missing** | Found nothing, but the value is on the page |
| **wrong** | A wrong value, given as if it were right |
| **unnoticed** | The part of wrong where the document's sums passed |

| Kind of value | What counts as the same |
|---|---|
| Amounts and dates | Exactly equal |
| Invoice numbers | Every letter and digit; spaces, punctuation and capitals don't count |
| Names | At least 90% alike, and all digits the same |
| Discount, tax and similar | `0.00` and no line at all mean the same; not for the total |

**Items are paired before they are compared.** Otherwise one missed item would shift the rest and make them all wrong. Items keep their order on the page, so the code finds the best pairs that don't cross. This is the same idea as aligning two texts.

## Part 3: the command

```bash
cd backend
uv run python -m omnidocs.evaluation.samples            # list the samples, make the checking page
uv run python -m omnidocs.evaluation.run                # all four ways, about 2.5 minutes
uv run python -m omnidocs.evaluation.run --no-model     # rules only
uv run python -m omnidocs.evaluation.run --only real-gst
```

Reports are saved in `data/evaluation/<time>/`, and older ones are kept for comparison.

| Function | Job |
|---|---|
| `load_samples` | Reads all samples; a broken one stops the run instead of being skipped |
| `score` | Compares one record with its answers; never runs the pipeline |
| `_pair` | Decides which found item belongs to which answer |
| `run_sample` | Runs one document all four ways |
| `_read_once`, `_ask_once` | The same image is read by OCR and the model only once |
| `report` | Makes the tables |

For this, `process` in the pipeline was split into `read_file` (slow: check, prepare, OCR) and `find_values` (rules, sums, model). `prepare` got a switch that turns preprocessing off.

## Measured results: the starting point

Measured on 2026-12-29, before fixing anything it found. The scores after fixing are in the next section.

| | Values | Correct | Flagged | Missing | Wrong | Unnoticed | Sums passed |
|---|---|---|---|---|---|---|---|
| **Real**, rules only | 259 | 35% | 6% | 47% | 12% | 7 | 1 of 14 |
| **Real**, rules + model | 259 | **69%** | 14% | 9% | 8% | 8 | 5 of 14 |
| **Invented**, rules only | 302 | 82% | 2% | 3% | 13% | 7 | 4 of 14 |
| **Invented**, rules + model | 302 | **93%** | 3% | 1% | 3% | 7 | 6 of 14 |

By condition, with rules + model: clean 93% correct, noisy 80%, difficult 70%.

- **The model matters most on real documents**, where it doubles the correct values.
- **No total was wrong with the model on.** Of 28, 16 were correct, 11 flagged and 1 missing.
- **17 of 28 documents still go to a person.**
- **15 wrong values went unnoticed:** 14 item names, and one tax read as 0.00. Sums can't check a name.
- **Without preprocessing, the score drops by about 1 point.** But it changes only 5 of the 28 files: 4 digital PDFs and 1 very large scan. The others were already upright and a normal size, so this does not show what it is worth on sideways phone photos.

## What it found, and what fixing it gained

All five are general problems, not one shop's layout.

| Problem | Fix | Explained in |
|---|---|---|
| A tiny false tilt separated labels from amounts | Check the tilt against how words line up across the page | [03](03-ocr-stage.md) |
| Only one of CGST and SGST was used | Add them, and prove the tax with its rate | [05](05-rules-and-json-stage.md) |
| `Balance due 0.00` was taken as the total | What is owed is not the total | [05](05-rules-and-json-stage.md), [06](06-validation-stage.md) |
| Tax of 0.00 was accepted | Words after an amount start something else | [05](05-rules-and-json-stage.md) |
| Units and codes in item names | Use the line above, or ask the model | [05](05-rules-and-json-stage.md), [07](07-backup-model-stage.md) |

| Rules + model | Before | After |
|---|---|---|
| Real values correct | 69% | **74%** |
| Invented values correct | 93% | **97%** |
| Wrong values | 30 | **14** |
| Unnoticed | 15 | **3** |
| Documents whose sums pass | 11 of 28 | **20 of 28** (6 real, 14 invented) |

- **No total or tax is wrong.** Each one is correct, flagged or missing.
- **100 other receipts (CORD) were checked for damage:** the same 89 were confirmed, and no total or tax changed.
- **These scores flatter the system a little**, because the problems were found in the same documents. A fair test needs new ones.
- **The first fix gained nothing here.** None of the 28 has that problem in a way that shows. It was found by a unit test for the evaluation, and checked on made-up pages.

**What is left:**
1. On real bills the model often takes the MRP for the unit price.
2. Three mistakes are still unnoticed: two item names with extra digits, and one unit price.
3. 8 of the 14 real documents still need a person.

### Two lessons from fixing
- **A fix can break something else.** One real receipt stopped passing after the tax fix, because the sums could now choose impossible taxes. Only running everything again showed it.
- **Check the goal, not only the score.** All six paid invoices had the right total, but still did not pass. The cause was a second problem: the minus sign on the payment.

## Decisions and why

| Decision | Reason | Alternative and its cost |
|---|---|---|
| Four results, not right or wrong | Asking for help is not as bad as a silent mistake | One accuracy number: hides the dangerous errors |
| Scoring never runs the pipeline | Fast to test, with exact cases | Mixed together: slow, and hard to tell which part is wrong |
| Several accepted answers | GST bills print an item's price up to three ways | One answer: a right value would count as wrong |
| Report the starting score before fixing | Shows honestly what each fix is worth | Fixing first: no proof that it helped |
| Separate processes, not threads | The PDF library must not be used from several threads | Threads: simpler, but it could crash |
| A model failure appears in the report | Otherwise the rules' score would look like the model's | Silent fallback: a wrong conclusion |

## Interview questions

**Why not just report accuracy?**
Two systems can both be 85% correct. If one flags the other 15% and the other gets them wrong silently, only the first is safe to use.

**Is 28 documents enough?**
Enough to find large problems, not small differences. One document is worth several points in the real group. I report counts and don't claim precision.

**How do you know the answers are right?**
The sums are checked, and a person compared the real ones with the images. A wrong answer is still possible, so when the pipeline and the answer disagree I look at the page before blaming the pipeline.

**Won't you overfit to these samples?**
Yes, that is a risk. After fixing things with them, their score no longer predicts new documents. So the last check must use documents that were never used for fixing.

**Why so low on real documents?**
They are crowded wholesale bills with up to 17 columns, stamps, handwriting and folds. The rules were made for simpler receipts. For most values that were not correct, the system knew it was unsure or found nothing.

**How could a wrong tax get past the model's checks?**
CGST and SGST are equal amounts, so half the tax really is on the page beside a tax label. The rules now add the two parts, and the model naming one of them no longer settles it.

**Are the results the same every time?**
The rules' scores came out identical in repeated runs. The model uses temperature 0, but I have not measured whether it varies.

## Known weaknesses

1. **All real GST bills are pharmacy bills to one shop in one city.** Restaurants, utilities and other trades are not covered.
2. **Preprocessing is barely tested**, as explained above.
3. **The currency and date order are given**, so guessing them is not measured. The address is not scored either.
4. **Names at 90% alike count as correct**, so a small misspelling is not visible in the score.
5. **The samples exist only on one computer**, and the repo has no script that rebuilds them.

## What the tests prove

There are 32 test cases. The most important ones:
- each of the four results, and "unnoticed" only when the sums passed
- a missed item does not make the others wrong, and an extra item counts as wrong
- a value for something that is not on the page is wrong
- a misspelled field name in an answer file is an error, not ignored
- without preprocessing, a digital PDF goes through OCR and a sideways photo stays sideways
- a rejected file counts as missing, and a model that does not answer is shown in the report

## Test yourself

Answer aloud before looking back.

1. What is the difference between flagged, wrong and unnoticed?
2. Why are items paired before they are scored?
3. Preprocessing gained only 1 point. Is it useless?
4. Why was the score written down before fixing anything?
5. You fix five problems and the score rises to 95%. What can you claim?

<details>
<summary>Hints for 3 and 5</summary>

**3.** This test can't say. It changed only 5 of 28 files. Sideways phone photos, which it was built for, are not among the samples.

**5.** That those problems are fixed on these documents. For new documents you need samples that you never looked at while fixing.
</details>
