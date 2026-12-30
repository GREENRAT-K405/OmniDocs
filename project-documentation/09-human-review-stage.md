# 09. Human review stage

Code: `backend/omnidocs/review/` (`doubts.py`, `store.py`, `app.py`, `page/`, `export.py`) · Tests: `test_store.py`, `test_app.py`, `test_export.py`
Previous: [08. Evaluation](08-evaluation-stage.md) · Next: upload and batches

## In 30 seconds

> When the system is not sure about a document, a person decides. They see the page beside the fields, with the doubtful fields first and the reason for each. Clicking a field highlights where its value was found. What the machine read and what the person decided are stored separately, so a correction never erases the original. One in 20 documents is checked even when nothing looks wrong, because the machine can be confidently mistaken. Finished documents are exported as CSV and JSON.

## Flow

```
pipeline result
   |
find_doubts: is anything unclear?
   |
   |- no ----------------------> passed -------------.
   |                                                 |
   '- yes, or a spot check ----> to review           |
                                    |                |
                          a person decides           |
                          (sums run again)           |
                                    |                |
                                 approved -----------+--> export: CSV + JSON
```

**The main idea: the machine's reading is never overwritten.** The final record is the machine's reading with the person's decisions laid on top.

## Part 1: who needs a person (`doubts.py`)

| Reason | Example |
|---|---|
| More than one possible value | `03/04/2026` is 3 April or March 4 |
| The value could not be confirmed | The model's answer is not clearly on the page |
| It could not be read | A smudged date |
| Not found | No vendor, date or total. Every bill has these three |
| An item is not clear | "not sure about item 2" |
| The sums do not agree | Items add up to 40, but the subtotal is 45 |
| No sum confirms the total | Only a total is printed, so there is nothing to check it with |
| Spot check | Nothing looks wrong, but 1 in 20 is checked anyway |

- **A missing discount is not a doubt.** Many bills have none, so asking each time would waste the person's time.
- **The spot check is picked by the file's hash**, not by chance. Reading the same file again gives the same choice.

## Part 2: the storage (`store.py`)

One SQLite file, `data/omnidocs.db`, with two tables:

| Table | Holds | When it changes |
|---|---|---|
| `documents` | The machine's record, the status, and the final record once approved | The machine's part is replaced when the file is read again |
| `decisions` | Field, action, value, what the machine had at that moment, time | Never. A new decision is added after the old one |

| Function | Job |
|---|---|
| `add` | Saves what the machine read |
| `correct`, `accept`, `mark_absent` | The person gives a value, agrees, or says that the page does not show it |
| `undo` | Goes back to the machine's value. This is also saved as a decision |
| `approve`, `reopen` | Finishes a document, or brings it back |
| `history` | Every decision ever made |

**Rules that protect the person's work**
- Reading a file again keeps all decisions, and never changes an approved document.
- An approved document must be reopened before it can be changed.
- Approval needs a decision on every doubtful field. Sums that fail do **not** block it, because the paper itself can be wrong.

## Part 3: the screen (`app.py` and `page/`)

```bash
cd backend
uv run python -m omnidocs.pipeline.run ../path/to/bill.jpg   # read a file and save the result
uv run python -m omnidocs.review.app                         # open http://localhost:8000
```

A small FastAPI server and one page in plain HTML, CSS and JavaScript.

| Address | Job |
|---|---|
| `GET /api/documents` | The list, with a count for each status |
| `GET /api/documents/{id}` | One document: fields, items, sums and doubts |
| `GET /api/documents/{id}/pages/{n}` | The page image |
| `POST .../decisions` | One decision; the answer is the document with its sums checked again |
| `POST .../approve`, `POST .../reopen` | Finish it, or bring it back |
| `GET /api/export` | The zip file |

**Details that matter to the person using it**
- **Highlighting:** OCR boxes are in pixels of the page image. An SVG with the same size lies over the image, so the frame fits at any zoom.
- **Fields stay in place.** The order comes from what the machine doubted, so a field does not jump away once it is decided.
- **Typing is not lost.** Requests go out one after another, and an answer from the server does not replace text that is being typed.
- **Items are saved together**, because rows can be added and removed.
- **Amounts:** `1,23,456.50` and `₹ 120` are understood. `45,000` could mean two things, so the screen asks. A single dot is always the decimal point.

### Safety

There is no login, so the server must be out of reach for everyone else.

| Danger | Protection |
|---|---|
| Another computer connects | The server listens only on `127.0.0.1` |
| A website open in the same browser sends a request | A foreign `Origin` is refused |
| A website points its own name at this computer (DNS rebinding) | Only the host names `localhost` and `127.0.0.1` are accepted |
| A bill contains HTML or a script | Text is only ever inserted as text, and a content security policy blocks inline scripts |
| Someone asks for other files as a page image | The document must exist in the database, and the page must be a number |

## Part 4: the export (`export.py`)

Use the Export button, or `uv run python -m omnidocs.review.export`, which writes to `data/exports/<time>/`.

| File | Holds |
|---|---|
| `documents.csv` | One row per document, with its status and whether its sums passed |
| `items.csv` | One row per item, with the ID of its document |
| `records.json` | Everything: each value, its place on the page, and what the machine had before a person changed it |

- **Two CSV files, because one bill has many items.** In one table the total would repeat on every item row, and adding up that column would give a wrong answer.
- **Documents waiting for review are left out**, and their number is shown.
- **CSV injection:** a spreadsheet runs a cell that starts with `=`, `+`, `-` or `@` as a formula. Such text gets a `'` in front. Real numbers such as `-0.04` do not, so they can still be added up.
- **A byte order mark** at the start tells Excel that the file is UTF-8. Without it, `₹` and Hindi text can come out garbled.

## Measured results

Measured on 2026-12-29 and 2026-12-30.

- The 28 evaluation samples were saved by three processes at once, without an error. 19 waited for review and 9 passed on their own.
- Every action was tried in a real browser: choosing, mistyping, undoing, editing items, approving, reopening, and leaving with unsaved work.
- A document with a script as its vendor and an image tag as its file name showed both as plain text.
- `documents.csv` was opened in LibreOffice. `=1+1` stayed text and `-0.04` stayed a number.

How long a review takes, and how many mistakes a person misses, has **not** been measured.

## Decisions and why

| Decision | Reason | Alternative and its cost |
|---|---|---|
| Machine value and decision kept apart | Shows who said what, and corrections can later be used to improve the system | One value: simpler, but the original is lost |
| Decisions are only added | A full history, and undo is safe | Updating a row: nobody can see what happened |
| SQLite | One file, nothing to install, free | Postgres: needed for many users, too much for one |
| WAL mode | The screen can read while the pipeline saves | Default mode: readers and writers block each other more |
| Plain HTML and JavaScript | One screen, no build step | React: useful once there are many screens |
| Failing sums do not block approval | The shop can make a mistake too | Blocking: the person would have to enter false numbers |
| Amounts travel as text | `45.10` stays exact | JSON numbers become floats in many programs |

## Interview questions

**Why not let a person check everything?**
It is slow, and people stop paying attention when almost everything is right. The aim is to show only what needs a decision, and to say why.

**What about mistakes the system does not notice?**
That is the job of the spot check. One in 20 documents that look fine still goes to a person. This does not catch every mistake, but over time it shows how often they happen.

**What if I read the same file again with a better pipeline?**
The document's ID is the hash of the file, so it is the same document. The machine's part is replaced, the decisions stay, and an approved record does not change.

**Why save what the machine had in each decision?**
The machine's record can change later. Without the old value, a correction would no longer make sense: corrected from what?

**The person corrects the total. What happens?**
The value is checked for its type and saved as a decision, then the sums run on the new record. If they fail now, the screen says so straight away.

**Is it safe to have no login?**
For one person on their own computer, yes: other computers can't connect and other websites are refused. For several users or a real server it would need logins, roles and HTTPS.

**Could two people review at the same time?**
Nothing would be lost, because every decision is kept. But the last one wins without a warning. For a team I would add a version number and refuse a decision made on an old one.

**Does it learn from the corrections?**
Not yet. They are stored in a form that allows it: the machine's value, the right value and the page.

## Known weaknesses

1. **No names.** The history shows what was decided and when, but not by whom.
2. **Many Indian bills stop only because of "Rs"**, which four currencies use. Giving `--currency INR` avoids it.
3. **Files are added with a command.** There is no upload on the screen yet.
4. **The history can't be seen on the screen**, only from code.
5. **The list loads every document.** That is fine for hundreds, but thousands would need pages.
6. **On a phone** it works, but long amounts are cut off in the items table.
7. **Spreadsheets change some text when they open a CSV.** `00417` becomes `417`, unless the column is imported as text. `records.json` is exact.
8. **The browser check is not an automatic test.** Changes to `app.js` have to be tried by hand.

## What the tests prove

There are 62 test cases. The most important ones:
- each kind of doubt sends a document to a person, and a missing discount does not
- a correction is kept beside the machine's value, and the sums run again
- every decision stays in the history, also after an undo
- reading a file again keeps decisions and never changes an approved document
- approval is refused while a doubtful field is open, but not because of failing sums
- requests from other websites and other host names are refused
- page images come only from documents in the database
- unfinished documents are never exported
- text can't run as a formula, and negative numbers stay numbers

## Test yourself

Answer aloud before looking back.

1. Why are there two tables, and which one never changes?
2. A person approves a bill whose sums are wrong. Why is that allowed?
3. Why is the spot check picked by the hash and not at random?
4. The server only runs on this laptop. Why does it still check the `Origin`?
5. Why are there two CSV files?

<details>
<summary>Hints for 3 and 4</summary>

**3.** With a random choice, reading the file again could make the check disappear. The hash always gives the same answer, and it still picks about 1 in 20.

**4.** The browser runs on this laptop too. Any website that is open in it could send a request to `localhost`, for example to approve a document.
</details>
