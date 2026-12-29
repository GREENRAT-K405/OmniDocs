# 03. OCR stage

Code: `backend/omnidocs/pipeline/ocr.py` · Tests: `backend/tests/test_ocr.py`
Previous: [02. Preprocessing stage](02-preprocessing-stage.md) · Next: [04. Schema and parsing](04-schema-and-parsing-stage.md)

## In 30 seconds

> The OCR stage gives every page its text, with the position and confidence of each piece. Digital PDF pages reuse the text we already copied; all others are read with RapidOCR, which runs locally and free. Both come out in the same format, so later stages don't care where the text came from. Words are then joined into lines by following the slope of the print, so tilted and bent receipts still work. This stage only reads; it doesn't know what a "total" is.

## Flow

```
page
 |- already has PDF text? -- yes --> use it, no OCR
 '- no
     |- shrink only if over 15 million pixels
     |- RapidOCR: find words, then read each one
     |- scale the boxes back to the page image
     |- smooth each word's slope using its neighbours
     |- join words that follow each other on the same printed line
     '- sort top to bottom, left to right
```

**What comes out:**

```
"TOTAL"   box (27, 269, 105, 294)    confidence 1.00
"47.70"   box (456, 269, 535, 294)   confidence 1.00
```

## The code, piece by piece

| Function | Job |
|---|---|
| `read_page` | The main function. Chooses PDF text or OCR and returns a `PageText` |
| `run_ocr` | Runs RapidOCR and returns separate words with boxes, confidence and slope |
| `join_words` | Joins neighbouring words into pieces such as `GRAND TOTAL` |
| `_follows` | Is this word right after that one, on the same printed line? |
| `line_drift` | Vertical distance between two pieces once the tilt is allowed for |
| `text_height` | Height of the print itself, as a tilted word's box is taller than its text |
| `_smooth_slopes` | Gives each word the typical slope of the text around it |
| `_level` | Corrects a small tilt error that all the words share |
| `_reading_order` | Sorts the pieces the way a person would read them |
| `_engine` | Loads the OCR models once and reuses them |

**`line_drift` matters beyond this stage.** The rules will use it to match a label on the left with its amount on the right.

Run it by hand. It also saves `page_1_boxes.png`, with every piece outlined:

```bash
cd backend
uv run python -m omnidocs.pipeline.ocr receipt.jpg
```

## How tilted lines are joined

On a tilted photo, a word's box is taller than its text and overlaps the line below. Looking straight across then picks the wrong neighbour:

```
TABLE:          7            joined wrongly as "TABLE: GUEST"
ORDER BY:       GUEST
```

1. OCR returns the four corners of each word, which show its slope.
2. A short word such as `7` has no reliable slope, so each word takes the **weighted median** slope of the text near it. Longer words count for more.
3. To find the next word, we follow that slope instead of a flat line.

The slope is **local**, because paper bends. On one bent receipt the print sloped up at the top and down near the bottom, so a single angle for the page would not have worked. The image is never changed.

**A last check across the page.** The slope of one word is measured over a short distance, so being a pixel or two off looks like a degree. On a level page that small error was enough to separate `TOTAL` from an amount on the far side. So `_level` tries slightly different tilts, up to 1.4 degrees either way, and asks: with which one do words line up best with the words to their right? The measured tilt is kept unless another one is clearly better.

## Decisions and why

| Decision | Reason | Alternative and its cost |
|---|---|---|
| RapidOCR | Free, local, fast on a CPU, gives boxes and confidence | Cloud OCR: may read better, but costs money and sends documents away |
| Turn off its "flip upside-down text" step | It corrupted short numbers (see below) | Leaving it on: silent, confident errors in amounts |
| Turn off its default shrinking | Long receipts became unreadable | Overlapping slices: similar accuracy, but duplicates must be merged |
| Level the positions, not the image | Can't damage a good image, and handles bends | Rotating the image: blurs it slightly and assumes one angle |
| A wide gap keeps pieces apart | A label must stay separate from its amount | Joining whole rows: simpler, but the rules must split them again |
| A piece keeps its **lowest** word confidence | One bad word makes the piece doubtful | The average hides a badly read digit |

## Measured results

**Real photos:** 12 receipts from the CORD v2 validation set, 0.2 to 1.3 s of OCR each.

| | Exact match with the label | Same digits, ignoring `.` or `,` |
|---|---|---|
| All amounts | 60 of 66 | 65 of 66 |
| Totals | 10 of 12 | 12 of 12 |

On one receipt the label itself was wrong: the paper says `20.000` and the label says `20,000`. This is a small sample, so quote it as "12 receipts", not as a general accuracy.

**Generated long receipts:** item numbers and prices read correctly.

| Height | RapidOCR defaults | Our settings |
|---|---|---|
| 5,000 px | 201 of 228 | 221 of 228 |
| 9,000 px | 27 of 414 | 361 of 414 |

## Bugs found while building

1. **`98` was read as `86`, with 100% confidence.** RapidOCR has a step that turns text it believes is upside down, and `98` upside down looks like `86`. It got 24 of 384 short numbers wrong. With the step off, all 384 were right. *Lesson: test a library's defaults on your own kind of data.*
2. **A long receipt was almost completely lost.** By default, images over 2,000 px are shrunk, which made the print too small to read. *Fix: turn that off.*
3. **Tilt mixed neighbouring lines.** Found on a real phone photo, not in tests. *Fix: follow the local slope. The 12 CORD receipts were compared before and after, and none got worse.*
4. **A level page was read as tilted.** Found by the evaluation: every word came out about 1 degree off, so labels far from their amounts lost them. *Fix: `_level`. On made-up sparse pages, rows joined went from about 67% to 100%, and the results on 100 CORD receipts did not change. A first version that needed less evidence swapped two rows on one receipt, so it now has to be clearly better.*
4. **My first measurement was wrong.** It showed exactly half the text missing, because it expected whole phrases and OCR returned single words. *Lesson: a suspiciously neat result often means the test is broken.*

## Interview questions

**OCR says 97% confident. Can you trust the value?**
No. In testing, OCR read the same printed amount differently in different places on one receipt, and a wrong reading still had very high confidence. For example (made-up numbers), `1,580.00` in one place and `1,530.00` in another. Confidence says how sure the model is, not whether it is right.

**Then how do you know which is right?**
Arithmetic. The item prices should add up to the total, and so should the taxable value plus the taxes. If both sums give 1,580.00, that is the right reading. That check belongs to the validation stage.

**Would enlarging a small image help?**
I tried two and three times the size on that receipt. The errors moved to other lines instead of going away. Enlarging adds pixels but no new detail.

**Why use a weighted median for the slope, not an average?**
One badly measured word can pull an average a long way, but barely moves a median. The weights stop short words, whose slopes are unreliable, from having much say.

**Why not straighten the image first?**
A single rotation fixes tilt but not a bend, and it slightly blurs the print. The positions already hold what we need.

**What happens on a blank page?**
RapidOCR returns nothing, and we return an empty list. "No text found" is a normal result, not an error.

**How much memory does it need?**
About 1.4 GB at its peak for a 9-million-pixel page, which is why pages are capped at 15 million pixels.

**Why load the model only once?**
Loading takes time and memory. `lru_cache` keeps one copy for each process, which matters when running several workers.

## Known weaknesses

1. **It can be wrong and confident.** Only later checks can catch that.
2. **Some text is never detected**, such as single digits and very small print. Words below 50% confidence are also dropped by RapidOCR, without telling us.
3. **Sideways and upside-down pages are not handled yet.** *Plan: a repair step that tries other rotations and keeps the best.*
4. **Strong curves within one line** can still break the matching. On the bent receipt, one label and its value were already half a line apart.
5. **Extra digits on dense pages:** `119` was read as `1119`, probably from the edge of the letter beside it.
6. **Only tested on Latin letters and numbers.** Other scripts, such as Hindi, have not been tried.
7. **Handwriting has not been tested.**

## What the tests prove

There are 32 test cases for this stage. The most important ones:
- digital PDF text never triggers OCR
- a label and its amount stay separate, while words of a label join
- lines tilted up to about 14 degrees don't take words from the next line
- a page that slopes up at the top and down at the bottom is read correctly
- an error of up to 0.02 in the slope is corrected, on level and tilted pages
- `98`, `86`, `09`, `60` and similar numbers are not flipped
- a 6,100 px receipt keeps its small print
- boxes are scaled back correctly when a huge page is shrunk

Real receipts are not in the tests, because they are personal and the repository may become public.

## Test yourself

Answer aloud before looking back.

1. Why did turning off a feature make the results better?
2. Explain how `TABLE: GUEST` happened and how it was fixed.
3. Why does a piece keep its lowest confidence and not the average?
4. The total is read as `1,530.00` with high confidence, but the paper says `1,580.00`. How could the system notice?
5. How would you compare two OCR engines fairly?

<details>
<summary>Hints for 4 and 5</summary>

**4.** Add up the items, add the tax to the taxable value, and compare every place the total is printed. If they disagree, use the sums as evidence or send it to a person. Never pick by confidence alone.

**5.** Use the same real, labelled receipts for both, and measure the fields that matter, not just characters. Report time and memory too, check the labels for mistakes, and keep a final test set that you never used for tuning.
</details>
