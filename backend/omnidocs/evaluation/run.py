"""Measure the pipeline: run every sample four ways and compare the results with the answers.

    rules only, and rules + model, each with and without preprocessing

Run it:  uv run python -m omnidocs.evaluation.run [--no-model] [--only real-gst]
"""

import argparse
import json
import multiprocessing
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from omnidocs.evaluation.samples import SAMPLES_DIR, Sample, load_samples
from omnidocs.evaluation.scoring import RESULTS, Score, score, table, tally
from omnidocs.pipeline.intake import DATA_DIR, Rejected
from omnidocs.pipeline.llm_extractor import Answer, Ask, ask_model
from omnidocs.pipeline.ocr import PageText, read_page
from omnidocs.pipeline.preprocessing import Page
from omnidocs.pipeline.record import Record
from omnidocs.pipeline.run import MODEL_NOT_USED, find_values, read_file

REPORTS_DIR = DATA_DIR / "evaluation"  # ignored by git, as it repeats values from real documents
WORKERS = 3  # separate processes, because the PDF library must not be used from several threads


@dataclass(frozen=True)
class Way:
    preprocess: bool
    model: bool

    def __str__(self) -> str:
        reader = "rules + model" if self.model else "rules only"
        return reader if self.preprocess else f"{reader}, no preprocessing"


@dataclass(frozen=True)
class Outcome:
    """One sample, run one way."""

    sample: str
    kind: str
    condition: str
    way: Way
    score: Score
    read_by: str
    problem: str = ""  # the file was rejected, or the model did not answer


def evaluate(samples: Sequence[Sample], ask: Ask | None = ask_model, workers: int = WORKERS) -> list[Outcome]:
    if workers == 1:
        return [outcome for sample in samples for outcome in run_sample(sample, ask)]
    # `spawn` starts each process clean; a forked copy of the OCR engine can hang
    with ProcessPoolExecutor(workers, multiprocessing.get_context("spawn")) as pool:
        futures = [pool.submit(run_sample, sample, ask) for sample in samples]
        return [outcome for future in futures for outcome in future.result()]


def run_sample(sample: Sample, ask: Ask | None) -> list[Outcome]:
    details, outcomes = sample.details, []
    ask, read = ask and _ask_once(ask), _read_once()
    for preprocess in (True, False):
        # A temporary folder, so that the samples do not mix with the user's own documents
        with tempfile.TemporaryDirectory() as storage:
            file = read_file(sample.document, Path(storage), preprocess, read)
            for model in (False, True) if ask else (False,):
                if isinstance(file, Rejected):
                    record, accepted, read_by, problem = Record(), False, "nothing", file.detail
                else:
                    output, warnings = find_values(
                        file, details.currency, details.day_first, ask if model else None
                    )
                    record, read_by = output.record, output.read_by
                    accepted = output.validation.verdict == "passed"
                    problem = next((w for w in warnings if w.startswith(MODEL_NOT_USED)), "")
                scored = score(record, details.answers, accepted)
                way = Way(preprocess, model)
                outcomes.append(
                    Outcome(sample.name, details.kind, details.condition, way, scored, read_by, problem)
                )
    return outcomes


# Preprocessing leaves many images as they are, and the same image needs to be read only once.


def _read_once() -> Callable[[Page], PageText]:
    known: dict[str, PageText] = {}

    def read(page: Page) -> PageText:
        if page.text is not None:  # copied from the PDF, so there is nothing slow to avoid
            return read_page(page)
        key = f"{page.number} {_fingerprint([page.image_path])}"
        if key not in known:
            known[key] = read_page(page)
        return known[key]

    return read


def _ask_once(ask: Ask) -> Ask:
    known: dict[str, Answer] = {}

    def ask_once(images: Sequence[Path]) -> Answer:
        key = _fingerprint(images)
        if key not in known:
            known[key] = ask(images)
        return known[key]

    return ask_once


def _fingerprint(images: Sequence[Path]) -> str:
    return " ".join(sha256(image.read_bytes()).hexdigest() for image in images)


# --- the report -------------------------------------------------------------------------------


def report(outcomes: Sequence[Outcome]) -> str:
    ways = list(dict.fromkeys(o.way for o in outcomes))
    best = Way(preprocess=True, model=any(way.model for way in ways))
    lines = []
    for kind in ("real", "invented"):
        rows = [(str(way), [o for o in outcomes if o.kind == kind and o.way == way]) for way in ways]
        if rows[0][1]:
            lines += [f"{kind.upper()}: {len(rows[0][1])} documents", *_summary(rows), ""]

    full = [o for o in outcomes if o.way == best]
    conditions = ("clean", "noisy", "difficult")
    rows = [(c, [o for o in full if o.condition == c]) for c in conditions]
    lines += [f"BY CONDITION, {best}", *_summary([row for row in rows if row[1]]), ""]
    for kind in ("real", "invented"):
        if chosen := [o for o in full if o.kind == kind]:
            lines += [f"BY FIELD, {kind}, {best}", table(tally(o.score for o in chosen)), ""]

    lines.append(f"UNNOTICED: wrong, although the sums passed, {best}")
    lines += _values(full, lambda o: o.score.unnoticed) or ["  none"]
    if problems := sorted({f"  {o.sample}: {o.problem}" for o in outcomes if o.problem}):
        lines += ["", "PROBLEMS: these results are not what the full pipeline can do", *problems]
    return "\n".join(lines)


def _summary(rows: Iterable[tuple[str, list[Outcome]]]) -> list[str]:
    head = "".join(f"{name:>11}" for name in (*RESULTS, "unnoticed"))
    lines = [f"{'':34}{'values':>8}{head}{'sums passed':>14}"]
    for name, outcomes in rows:
        counts = sum(tally(o.score for o in outcomes).values(), Counter())
        values = sum(counts[result] for result in RESULTS)
        cells = "".join(f"{counts[c] / values:>11.0%}" for c in RESULTS) + f"{counts['unnoticed']:>11}"
        passed = f"{sum(o.score.accepted for o in outcomes)} of {len(outcomes)}"
        lines.append(f"{name:34}{values:>8}{cells}{passed:>14}")
    return lines


def _values(outcomes: Iterable[Outcome], choose: Callable[[Outcome], Iterable]) -> list[str]:
    return [
        f"  {o.sample}: {f.field} is {f.found.value}, not {_expected(f.expected)}"
        for o in outcomes
        for f in choose(o)
    ]


def _expected(expected: tuple | None) -> str:
    return "on the page" if expected is None else " or ".join(map(str, expected))


def save(outcomes: Sequence[Outcome], text: str, folder: Path = REPORTS_DIR) -> Path:
    """The report, and every single value for looking closer. Older reports are kept."""
    target = folder / f"{datetime.now():%Y-%m-%d_%H-%M-%S}"
    target.mkdir(parents=True)
    (target / "report.txt").write_text(text + "\n", encoding="utf-8")
    details = [
        {
            "sample": o.sample,
            "way": str(o.way),
            "read_by": o.read_by,
            "sums_passed": o.score.accepted,
            "problem": o.problem,
            "values": [
                {
                    "field": f.field,
                    "result": f.result,
                    "found": f.found.value,
                    "options": f.found.options,
                    "expected": f.expected,
                }
                for f in o.score.fields
            ],
        }
        for o in outcomes
    ]
    text = json.dumps(details, indent=1, default=str, ensure_ascii=False)
    (target / "values.json").write_text(text, encoding="utf-8")
    return target / "report.txt"


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare the pipeline with the known answers.")
    parser.add_argument("--no-model", action="store_true", help="rules only, which is much faster")
    parser.add_argument("--only", default="", help="only samples with this in their name")
    args = parser.parse_args()

    samples = [s for s in load_samples() if args.only in s.name]
    if not samples:
        print(f"No samples like {args.only!r} in {SAMPLES_DIR}")
        return 1
    print(f"Running {len(samples)} samples. This can take a few minutes.", flush=True)
    outcomes = evaluate(samples, None if args.no_model else ask_model)
    text = report(outcomes)
    print(f"\n{text}\n\nSaved: {save(outcomes, text)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
