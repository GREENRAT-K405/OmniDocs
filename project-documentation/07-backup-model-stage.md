# 07. Backup model stage

Code: `backend/omnidocs/pipeline/llm_extractor.py` · Tests: `backend/tests/test_llm_extractor.py`
Previous: [06. Validation](06-validation-stage.md) · Next: [08. Evaluation](08-evaluation-stage.md)

## In 30 seconds

> When the sums do not confirm the rules' result, a small vision model called NuExtract3 reads the page image. It runs on my own computer, so it is free and private. It understands layouts that the rules do not, but it can misread digits or invent values. So nothing it says is trusted directly: each value must be found on the page, with a label that fits, and the sums must work. If the model and OCR disagree, both readings are kept. Whatever is still unclear goes to a person.

## Flow

```
sums passed, and every item name clear? -- yes --> done, the model is not used
   |
   no
   |
NuExtract3 looks at the page image and fills in a template
   |- is each value printed on the page?      no --> only a possible reading
   |- does its label fit?                     no --> not used
   |- does it agree with the rules?           no --> keep both
   '- sums again: does exactly one choice work?
          |- yes --> accepted
          '- no  --> flagged for a person
```

**The main idea: the model says what each thing is, OCR confirms the digits, and arithmetic decides.** They make different mistakes, so agreement between them means something.

## The code, piece by piece

| Function | Job |
|---|---|
| `ask_model` | Sends the page images and the template to Ollama, and checks the form of the answer |
| `improve` | The main function: ask, check, combine, and try the sums |
| `_Page` | The OCR text, arranged for looking values up |
| `_check` | Turns the answer into a record where `found` means it is really on the page |
| `_amount` | An amount must stand beside a label that fits |
| `_items` | Each printed price can be used only once |
| `_combine_amounts` | Agreement settles an amount; otherwise both readings are kept |
| `_combine` | The same for names and dates, which no sum can check |

`find_values` in `run.py` decides whether to call it. An unclear item name is also a reason, because no sum can check a name. If the rules' sums already passed, the model's version is used only if its sums pass too. If Ollama is not running or the answer is bad, the rules' result is kept and a warning is added.

**Setup:** install Ollama, then run `ollama pull numind/nuextract3:Q4_K_M` (3.4 GB).

## Examples of the checks

| The model says | On the page | Result |
|---|---|---|
| total `50.00` | `Cash 50.00` only | Not accepted: the label is wrong |
| item price `39.00` | `30.00` | Flagged: `39.00` is not printed |
| two items at `50.00` | `50.00` printed once | The second one is flagged |
| tax `2.70`, but OCR read `2.10` | Subtotal 45.00, total 47.70 | 2.70 is chosen: only it fits the sum |
| vendor `KFC` | No such text | Kept only as a possible reading |
| a whole receipt | An empty page | Everything is flagged, even if its sums work |

The last case matters: an invented receipt can add up perfectly. So the sums are not used unless there is some sign of a total on the page.

## Why this model

Compared on 40 CORD receipts: 30 that the rules could not confirm, and 10 that had passed.

| | Rules | NuExtract3 (4B) | Qwen3-VL (4B) |
|---|---|---|---|
| Totals correct | 31 of 38 | **38 of 38** | 37 of 38 |
| All item prices correct | 27 of 40 | 32 of 40 | **34 of 40** |
| Tax correct | 13 of 19 | 11 of 19 | 13 of 19 |
| Unusable answers | - | **0** | 1 |
| Named a currency | - | **2** | about 36, including 10 "Korean won" |
| Average time | under 1 s | 4.3 s | 4.5 s |

- They are close on numbers. NuExtract3 was chosen because it **invents less**. The receipts are Indonesian, so "Korean won" was made up.
- **`llama3.2:3b`**, a text-only model, was tried on the OCR text of one receipt. It found the names, but got most prices wrong.
- **A larger PaddleOCR model** was tried on 20 receipts. It was about 7 times slower than ours and read no more amounts.

## Measured results

On 100 CORD receipts with the currency set to rupiah:

| | Confirmed by the sums | Left for a person |
|---|---|---|
| Rules only | 70 | 30 |
| Rules, then the model | **89** | 11 |

- **No total was wrong** on the receipts that have a label for it.
- The model was needed for 30 receipts and took 4.4 seconds on average, 9.9 at most.
- On an RTX 4060 with 8 GB, it ran fully on the graphics card, using under 5 GB in total.

## Decisions and why

| Decision | Reason | Alternative and its cost |
|---|---|---|
| Model only when the sums don't pass | 70 of 100 receipts don't need it | Always: more time, and more chances to invent |
| It reads the image, not the OCR text | It sees the layout and does not inherit OCR mistakes | Text only: lighter, but it mixed up the prices |
| Values must be on the page | Models can invent believable values | Trusting the answer: looks good, but can't be traced |
| Never ask it for the currency | A tested model often invented one; the page or the user gives it | Asking: a guess that changes every amount |
| Runs locally | Free, and documents stay on the computer | A cloud model: probably stronger, but costs money and shares data |
| Temperature 0 and a length limit | Steadier answers, and no endless repeating | Defaults: answers vary, and one model got stuck in a loop |

## Bugs found while building

1. **Qwen3-VL seemed to fail completely.** It returned `null` for nearly every amount. My test allowed `null` for each field; with plain text fields it did as well as NuExtract3. *Lesson: a surprisingly bad result may be the test's fault. Check before you judge.*
2. **A misspelled shop name counted as a disagreement.** OCR had one letter wrong and the model read the same spot correctly. *Fix: names that are nearly the same agree. Invoice numbers must still match exactly.*

3. **The model settled half a tax.** The rules were not sure whether to add two parts, the model named one, and that counted as agreement. *Fix: for amounts printed in parts, only the sums may settle it.*

## Interview questions

**How do you stop the model from hallucinating?**
I can't stop it, so I check it. A value needs a place on the page, a fitting label, and sums that work. What fails is kept as a possible reading and shown to a person.

**What if OCR misread the digit and the model is right?**
Then the model's value is not on the page, so it is kept beside the OCR reading. If only the model's value makes the sums work, it is chosen. If no sum covers it, a person decides.

**What if both are wrong in the same way?**
For an amount, the sums usually fail. For a name or date, nothing would notice. That is a real limit.

**Why not a larger model?**
It has to fit in 8 GB and run free. The checks matter more than the size: with them, a small model that is sometimes wrong is still useful. A larger one could be swapped in by changing `MODEL`, though its prompt format may differ.

**Can text on a document give the model orders?**
It could try, which is called prompt injection. The model has no tools and can only return fields. Its answer must have the right form, and its values must pass the same checks. Printed false values could still be read, just as a person would read them.

**What about 500 documents?**
If about 30% need the model at 4.4 seconds each, that is roughly 11 minutes of model time, plus OCR. That is an estimate from receipts, not a measured batch.

**Why not fine-tune a model?**
There is not enough labelled data yet. Corrections from human review could provide it later.

## Known weaknesses

1. **Tax can be called a service charge.** On 2 of the 19 receipts it helped confirm. The sums still work, so nothing notices.
2. **Some names are guesses.** Three partly blurred shop names were accepted, because OCR had read something similar.
3. **At most four pages are shown:** the first three and the last.
4. **It inherits OCR gaps.** A correct value that OCR missed is flagged unless a sum proves it.
5. **The product name comes from the model**, including its spelling. The OCR text is kept in `source.text`.
6. **Small samples, one kind of document.** Results on real GST bills are in [08. Evaluation](08-evaluation-stage.md).

## What the tests prove

There are 19 test cases for this stage, using fixed answers instead of the real model, so they are fast and always the same. The most important ones:
- a layout that the rules get wrong is fixed
- a price that is not printed is flagged, and a printed price can't be used twice
- cash is not accepted as the total
- the sums choose the right tax when OCR and the model disagree
- an invented receipt is never accepted
- a missing Ollama, a missing model or a broken answer gives a clear error

## Test yourself

Answer aloud before looking back.

1. Why is a value from the model not accepted, even if it looks right?
2. The model invents a receipt whose sums work. What stops it?
3. Why was NuExtract3 chosen, when Qwen3-VL got more items right?
4. When does the system prefer the model's digit over OCR's?
5. How would you compare a new model fairly?

<details>
<summary>Hints for 2 and 5</summary>

**2.** Its values are not on the page, so they are only possible readings. The sums may not settle them, because there is no sign of a total on the page.

**5.** Use the same receipts, the same checks and a prompt that suits each model. Count invented values as well as correct ones, and measure time and memory. If one does very badly, check your own setup first.
</details>
