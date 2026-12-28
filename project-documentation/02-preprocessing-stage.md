# 02. Preprocessing stage

Code: `backend/omnidocs/pipeline/preprocessing.py` · Tests: `backend/tests/test_preprocessing.py`
Previous: [01. Input stage](01-input-stage.md) · Next: [03. OCR stage](03-ocr-stage.md)

## In 30 seconds

> Preprocessing turns any accepted file into upright, readable page images. For each PDF page it also decides whether the text inside can be trusted. If so, it copies the text with its positions and the page skips OCR; if not, it records why the page needs OCR. It measures image quality but rejects nothing. Only steps that are safe for every file happen here. Risky fixes, such as straightening, wait until OCR shows a page is hard to read.

**In one line:** input asks "can I open this?", preprocessing makes it "easy to read", OCR "reads it".

## Flow

```
stored file
 '- for each page (up to 50)
      |- load:    render the PDF page, or open the photo / TIFF frame
      |- text:    PDF only: is the text inside usable? copy it, or note why not
      |- clean:   upright, normal colour, white background
      |- shrink:  shorter side at most 1500 px, never enlarged
      |- measure: sharpness, brightness, contrast, size
      '- save:    page_1.png beside the original
```

A damaged page is skipped with a warning, and the others carry on.

### Does a page skip OCR?

Checked in this order. **When in doubt, use OCR**: that costs a little time, while bad text could give a wrong total.

| Check | If true | Why |
|---|---|---|
| It is a photo or image file | OCR | An image holds pixels, not characters |
| Images cover half the page or more | OCR | Probably a scan; text inside is another program's OCR |
| It has form fields or notes | OCR | They are visible, but missing from the page text |
| Most text is not upright | OCR | The repair step after OCR handles rotation |
| Under 20 characters | OCR | Too little text to rely on |
| Over 5% broken characters, or `(cid:12)` codes | OCR | The font does not map to real letters |
| None of these | **Copy the text** | Exact characters and exact positions |

## How each kind of file is handled

| File | Result |
|---|---|
| Normal digital PDF | Text copied, OCR skipped |
| Screenshot or clean image | OCR; easy, but still needed |
| PDF of scanned pages | OCR, even if a scanner app added hidden text |
| Mixed PDF | Decided page by page |
| Phone photo with a rotation tag | Turned upright, then OCR |
| Tilted, shadowed or crumpled photo | OCR first, repair later if it reads badly |

## The code, piece by piece

**What comes out.** `prepare` returns a `Prepared` with its pages and warnings. Each `Page` has a number, image path, size, `Quality`, `text` and `ocr_reason`. If `text` is `None`, the page needs OCR.

| Function | Job |
|---|---|
| `prepare` | Runs everything for each page and saves the images |
| `load_pages` | Gives each page as a function to call later, so one page is in memory at a time and a broken one fails alone |
| `clean` | Follows the rotation tag, scales 16-bit grey, puts transparent images on white, converts to RGB |
| `shrink`, `_scale_for` | Work out one scale that respects both the side limit and the total pixel limit |
| `measure` | Calculates the four quality numbers |
| `_usable_text` | Makes the OCR decision in the table above |
| `_image_coverage` | Adds up the page area covered by images |
| `_read_lines`, `_continues` | Join characters into pieces of text; a wide gap starts a new piece |
| `_page_to_fraction`, `_to_pixels` | Convert PDF positions to image pixels |

**Why a wide gap starts a new piece:** `TOTAL          47.70` becomes `TOTAL` and `47.70`. Later stages can then match the amount to its label.

Run it by hand:

```bash
cd backend
uv run python -m omnidocs.pipeline.preprocessing receipt.jpg invoice.pdf
```

## Decisions and why

| Decision | Reason | Alternative and its cost |
|---|---|---|
| Limit the **shorter** side | Long receipts keep their width, and sideways photos are treated the same as upright ones | Limiting the longer side to 2000 px: a 1000 x 5000 receipt becomes 400 px wide |
| Decide on text per page | One PDF can mix digital and scanned pages | Per file: scanned pages are missed, or digital ones are OCR'd for nothing |
| Always save an image | The reviewer must see the page and its highlights | Skipping it for digital PDFs: nothing to check against |
| Only record quality | There is no universal "too blurry" number | Rejecting now: loses receipts that OCR could have read |
| No sharpening or black-and-white conversion | It can erase faint print | Applying it to everything: may help bad images but harm good ones |
| Store positions as fractions first | They stay right if the image is resized | Pixels straight away: highlights shift after a resize |
| Save as PNG | No extra quality loss | JPEG: smaller, but it blurs small print |

## Interview questions

**Why not run OCR on everything? It would be simpler.**
A digital PDF already holds the exact characters. OCR is slower and can misread them. A generated 40-line invoice took 0.17 s in total with no OCR.

**You can select text in a screenshot on a phone. Doesn't it contain text?**
No, the phone runs OCR behind the scenes. The file holds only pixels.

**A scanned PDF has selectable text. Why ignore it?**
That text came from the scanner's own OCR. We don't know how good it is and have no confidence score for it. Our own OCR gives both text and a score.

**What was the hardest part?**
Coordinates. PDF positions start at the bottom-left and image positions at the top-left, and pages can also be rotated or cropped. PDFium maps three known points for us, and everything else is calculated from them. The tests check that every box covers dark pixels and that no dark pixels lie outside the boxes.

**How do you measure blur?**
The variance of the Laplacian. It reacts to sharp changes in brightness, and a blurry image has few. It also depends on image size and on how much print there is, so it's a hint and not a verdict.

**What is an EXIF rotation tag?**
Phones often save the pixels sideways with a note saying how to turn them. Image viewers follow the note, but many image libraries don't do it automatically.

**Why does 16-bit grey need special handling?**
Its values go up to 65,535. A plain conversion to 8 bits cuts everything above 255 to white. We scale the values instead.

**How do you stop a huge page from using all the memory?**
The scale is worked out before the page is drawn, with a limit of 40 million pixels. Pages are also loaded one at a time.

**How will you fix tilted or shadowed photos?**
OCR first. If the result is weak, find the likely cause, apply one matching fix, run OCR again and keep the better result. Good images are never touched.

**How would you decide whether a fix is worth having?**
Run labelled receipts with and without it, and count how many it helped and how many it harmed.

## Bugs found while building

Good stories for "tell me about a bug you found".

1. **Images inside groups.** PDFium gives a grouped image's position relative to its group, not the page. A full-page scan could look tiny and be mistaken for a digital page. *Fix: apply each group's transformation. Found by checking the library's behaviour before relying on it.*
2. **Contrast of 0 on a perfect page.** The score ignored the darkest 1% of pixels, but print can cover less than 1% of a clean page. *Fix: ignore only the darkest 0.1%.*
3. **Sideways text became single letters.** Joining characters assumed left-to-right text. *Fix: check the direction first and send turned pages to OCR.*
4. **The test was wrong, not the code.** Rotated pages failed because the test library already swaps width and height, and the test swapped them again. *Lesson: find out which side is wrong before changing code.*

## Known weaknesses

1. **Barely tested on real documents.** 13 real receipt photos have gone through it without problems, but no real PDFs yet. So 1500 px, 50% and 20 characters are still starting guesses.
2. **Text can be wrong but look normal.** If a font maps `3` to `8`, nothing here notices. *Later checks on totals may catch it.*
3. **Invisible text is trusted.** White-on-white text in a digital PDF would be copied, so someone could hide a false total. *Fix: compare with OCR of the image, or check that ink exists under each box.*
4. **Text drawn as a picture or as shapes is missed** when the page also has enough normal text, such as a seller's name in a logo. *Plan: run OCR if a key field is missing.*
5. **A digital page with a large background image goes to OCR.** This is safe, but slower.
6. **Untagged sideways photos stay sideways** until the repair step.
7. **A crash inside PDFium can't be caught by Python.** *Plan: run files in separate processes during batches.*
8. **Only the first 50 pages are used**, with a warning.

## What the tests prove

There are 42 test cases for this stage. The most important ones:
- tagged phone photos come out upright, and the original file never changes
- boxes match the ink on normal, rotated and cropped PDF pages
- scans go to OCR, even with hidden text or inside a group
- a mixed PDF is decided page by page
- a filled-in form value is visible in the image, and the page goes to OCR
- one broken page doesn't stop the others (the failure is simulated, not a real damaged PDF)
- blurring, darkening and fading each lower the matching score

## Test yourself

Answer aloud before looking back.

1. Walk through a three-page PDF: one digital page, one scan and one damaged page.
2. Why limit the shorter side? Use a 1000 x 5000 receipt as the example.
3. Why is "when in doubt, use OCR" the safer choice?
4. Someone hides white text saying "Total 1.00" in a PDF. What happens now, and how would you stop it?
5. Which of these steps could be harmful if applied to every image, and why?

<details>
<summary>Hints for 1 and 4</summary>

**1.** The digital page gets an image and copied text. The scan gets an image, `text=None` and the reason "it looks like a scan". The damaged page is skipped with a warning. The result has two pages, still numbered as in the original file.

**4.** The text is copied as if it were visible, which is a real gap. Checking for ink under each box would catch it, because white on white leaves none. Sums that don't add up may also catch it later.
</details>
