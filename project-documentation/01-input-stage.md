# 01. Input stage

Code: `backend/omnidocs/pipeline/intake.py` · Tests: `backend/tests/test_intake.py`

## In 30 seconds

> The input stage takes an untrusted file and either stores it safely or explains why it can't be used. It identifies the file by its contents, not its name. It is lenient: anything that opens is accepted, and oddities become warnings. Each file is stored under the SHA-256 hash of its contents, using an atomic write, so a crash never leaves half a file.

It does **not** read the receipt, improve the image or check the totals. Those are later stages.

## Flow

```
file
 |- empty or over 50 MB? ---------------> Rejected
 |- "%PDF-" in the first 1024 bytes?
 |     yes -> open with pypdfium2 ------> Rejected if locked or unreadable
 |     no  -> open with Pillow ---------> Rejected if unsupported, too large or unreadable
 |              '- cut off but usable --> continue, with a warning
 |- more than 10 pages? ----------------> continue, with a warning
 |- SHA-256 hash of the bytes
 '- save to data/files/<hash>/original.<type> --> Accepted
```

Cheap checks run first, so a bad file costs little.

## The code, piece by piece

**`Accepted` and `Rejected`** are the two possible results. They are frozen dataclasses, so later stages can't change them by accident.

| `Accepted` | `Rejected` |
|---|---|
| original name, hash, kind, size, pages, stored path, warnings | original name, reason code, message for the user |

**`intake(path, storage, original_name)`** is the only public function. It runs the flow above. It knows nothing about the web API or the database, so the API, a batch worker and tests can all call it.

**`_Unusable`** is a private exception. The helpers raise it from any depth, and `intake` turns it into a `Rejected` in one place.

**`_check_pdf(data)`** opens the PDF, counts its pages and always closes it. A password error gets its own reason because the user can fix that.

**`_check_image(path, data)`** opens the image, which reads only the header, and checks the pixel count **before** decoding. It then calls `_decodes` to prove the pixels are readable.

**`_decodes(path, allow_damaged)`** decodes the whole image. It tries strictly first, then again allowing damage. Passing only the second try means "accepted, with a warning".

**`_store(data, target)`** writes to a temporary file in the same folder, then renames it. If the target already exists, it does nothing.

**The block at the bottom** lets you run it by hand:

```bash
cd backend
uv run python -m omnidocs.pipeline.intake receipt.jpg invoice.pdf
```

## Decisions and why

| Decision | Reason | Alternative and its cost |
|---|---|---|
| Identify by contents | Names and extensions can be wrong or malicious | Trusting the extension: a text file named `.jpg` fails later, with a confusing error |
| Lenient, with warnings | A damaged receipt may still show its total, and a person can review it | Strict rejection loses usable documents |
| Store by content hash | Safe filename, no name clashes, identical files stored once | Random IDs: simple, but the same file is stored repeatedly |
| Write to a temporary file, then rename | The final path never holds a half-written file | Writing directly: a crash leaves a broken file that looks finished |
| Return `Rejected`, but raise on a full disk | A bad file stays bad; a full disk can be fixed and retried | Treating both the same: we retry hopeless files or give up on good ones |
| Keep the original unchanged | Everything else can be regenerated from it, and it is the evidence | Storing a "cleaned" version: lost detail can't be recovered |
| Files on disk, not in the database | Images are large; the database stays small and quick to back up | Database storage: one backup, but much larger |

## Interview questions

**Why not trust the file extension or the browser's content type?**
The sender controls both. We look for the PDF marker, or let Pillow identify the image from its contents, and only allow five image formats.

**What is a decompression bomb?**
A small file that expands to a huge image and uses up memory. Image headers state the dimensions, so we check them before decoding. Pillow has its own protection, which we also catch.

**Why decode the image fully? Isn't opening it enough?**
No. Pillow opens lazily and reads only the header. A half-uploaded JPEG opens normally and then fails during OCR, far from the real cause.

**Why SHA-256 and not MD5?**
Two different files with the same MD5 can be made on purpose, so one document could take another's place. No practical way to do that is known for SHA-256.

**Does the hash find duplicate receipts?**
Only byte-identical files. Two photos of one receipt have different hashes. The planned near-duplicate check compares vendor, date, total and invoice number instead.

**Why must the temporary file be in the same folder?**
A rename is atomic only within one filesystem. A temporary file in `/tmp` could be on another one, where a plain rename fails.

**What if two workers store the same file at once?**
Each writes its own temporary file, then renames it to the same path. The contents are identical, so either order gives a correct result.

**How is path traversal (`../../x`) prevented?**
The uploaded name is never used in a path. The path is built from the hash and a type chosen by our code. The name is kept only as a label, so the interface must still escape it when displaying it.

**What is MPO, and why does the code mention it?**
A JPEG variant that some phones produce, holding extra frames. The tests exposed a mistake here: Pillow's JPEG reader opens MPO, so it can't be requested as a separate format. Those extra frames also must not count as pages, so only TIFF frames do.

**Why return a result instead of raising for bad files?**
In a batch of 500, a bad file is a normal outcome, not an exceptional one. A returned value makes the caller handle it, and one file can't stop the batch.

## Known weaknesses

Know these before an interviewer finds them.

1. **A file can crash the PDF library itself.** PDFium is native code, so Python can't catch a hard crash. *Plan: run files in a separate process during batches.*
2. **PDF pages aren't rendered here.** A PDF that opens but has a broken page passes this stage. *Plan: preprocessing renders each page and will find it.*
3. **The whole file is read into memory.** That is fine at 50 MB each, but many parallel uploads would add up. *Fix: hash and copy in chunks.*
4. **Images are read from disk more than once.** The bytes we hash and store are read first, then Pillow opens the path again. If the file changed in between, we could check one version and store another. *Fix: check the bytes already in memory.*
5. **The damaged-image switch is process-wide.** Pillow has no per-image option, so this isn't safe with several threads. *Use separate processes, as planned.*
6. **A power cut could still lose data.** The rename protects against a program crash, but there is no `fsync` to force data to disk. *Fix: add it if durability matters more than speed.*
7. **HEIC photos are rejected.** This is the iPhone's default format, so it matters for real users. *Fix: add the `pillow-heif` library.*
8. **One file is assumed to be one document.** A PDF of five invoices is not split; over 10 pages only gives a warning.
9. **There is no virus scan.** Production uploads from strangers would need one.

## What the tests prove

There are 17 test cases. The most important ones:
- the stored file is byte-for-byte the original
- a wrong extension doesn't matter
- a cut-off photo is accepted with a warning
- a dangerous name never affects the path
- rejected files store nothing
- a storage failure raises an error and leaves no partial file

A password-protected PDF was checked by hand and rejected correctly, but it has **no automated test yet**.

## Test yourself

Answer aloud before looking back.

1. Walk through what happens to a text file renamed to `receipt.jpg`.
2. Why is the pixel check before the decode, and what breaks if they are swapped?
3. Which failures return a value, which raise, and why?
4. The program is killed halfway through saving. What is on disk, and what happens on the next run?
5. How would you change this stage for 10,000 uploads an hour?

<details>
<summary>Hints for 4 and 5</summary>

**4.** A hidden `.partial-...` file may be left behind, but nothing at the final path, so the next run stores it normally. Nothing cleans up old partial files yet.

**5.** Stream uploads straight to object storage such as S3, hash in chunks, put a message on a queue, and run this function in many separate worker processes. The function itself barely changes, because it doesn't depend on the web layer.
</details>
