"""Evaluation samples: documents whose correct answers are already known.

A sample is two files with the same name in `datasets/evaluation/`: the document, and a JSON file
with its answers. That folder is ignored by git, so private documents can be added too.

See the documents beside their answers:  uv run python -m omnidocs.evaluation.samples
"""

import datetime as dt
import html
import sys
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote

from pydantic import BaseModel, BeforeValidator, ConfigDict, ValidationError

SAMPLES_DIR = Path(__file__).resolve().parents[3] / "datasets" / "evaluation"
_DOCUMENTS = {".pdf", ".jpg", ".jpeg", ".png", ".webp"}


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")  # a misspelled field must not go unnoticed


def _as_tuple(value: object) -> object:
    return value if value is None or isinstance(value, (list, tuple)) else (value,)


# One answer or several, because a bill may print an item's price both with and without tax.
# None means that the page does not show it. A field that is left out is not scored.
type Accepted[T] = Annotated[tuple[T, ...] | None, BeforeValidator(_as_tuple)]


class ItemAnswer(_Model):
    description: Accepted[str] = None
    quantity: Accepted[Decimal] = None
    unit_price: Accepted[Decimal] = None
    amount: Accepted[Decimal] = None


class Answers(_Model):
    vendor: Accepted[str] = None
    invoice_number: Accepted[str] = None
    date: Accepted[dt.date] = None
    items: tuple[ItemAnswer, ...] | None = None
    subtotal: Accepted[Decimal] = None
    discount: Accepted[Decimal] = None
    service: Accepted[Decimal] = None
    tax: Accepted[Decimal] = None  # all taxes together
    rounding: Accepted[Decimal] = None
    total: Accepted[Decimal] = None
    paid: Accepted[Decimal] = None
    change: Accepted[Decimal] = None

    @property
    def scored(self) -> frozenset[str]:
        return frozenset(self.model_fields_set)


class SampleFile(_Model):
    """What the JSON file holds."""

    kind: Literal["real", "invented"]
    condition: Literal["clean", "noisy", "difficult"]
    currency: str  # settings that a person gives the pipeline, not answers
    day_first: bool
    source: str = ""
    notes: str = ""
    checked: bool = False  # True once a person has compared the answers with the document
    answers: Answers


class Sample(_Model):
    name: str
    document: Path
    details: SampleFile


def load_samples(folder: Path = SAMPLES_DIR) -> list[Sample]:
    """Every sample in the folder and its subfolders. A broken or incomplete one is an error."""
    samples, problems = [], []
    documents = {p.with_suffix(""): p for p in folder.rglob("*") if p.suffix.lower() in _DOCUMENTS}
    answers = {p.with_suffix(""): p for p in folder.rglob("*.json")}
    for stem in sorted(documents.keys() | answers.keys()):
        name = stem.relative_to(folder).as_posix()
        if stem not in answers or stem not in documents:
            problems.append(f"{name}: no {'answers' if stem in documents else 'document'}")
            continue
        try:
            details = SampleFile.model_validate_json(answers[stem].read_text(encoding="utf-8"))
        except ValidationError as e:
            problems.append(f"{name}: {e}")
            continue
        samples.append(Sample(name=name, document=documents[stem], details=details))
    if problems:
        raise ValueError("\n".join(problems))
    return samples


def write_check_page(folder: Path = SAMPLES_DIR) -> Path:
    """A page for checking answers by eye. Those that nobody has checked come first."""
    samples = sorted(load_samples(folder), key=lambda s: (s.details.checked, s.details.kind != "real"))
    page = folder / "check.html"
    page.write_text(_HEAD + "\n".join(_section(s, folder) for s in samples), encoding="utf-8")
    return page


_HEAD = """<!doctype html><meta charset="utf-8"><title>Check the answers</title>
<style>body{font:15px system-ui;margin:24px}section{display:grid;grid-template-columns:3fr 2fr;gap:24px;
border-top:2px solid #888;padding:16px 0}h2,.wide{grid-column:1/-1;margin:0}img{width:100%}
embed{width:100%;height:900px}td,th{padding:3px 10px 3px 0;text-align:left;vertical-align:top}</style>
<h1>Check the answers</h1><p>"or" separates answers that are all accepted. Click an image to enlarge it.</p>
"""


def _section(sample: Sample, folder: Path) -> str:
    details, answers = sample.details, sample.details.answers
    link = quote(sample.document.relative_to(folder).as_posix())
    pdf = sample.document.suffix.lower() == ".pdf"
    view = f'<embed src="{link}">' if pdf else f'<a href="{link}" target="_blank"><img src="{link}"></a>'
    fields = [f for f in Answers.model_fields if f != "items" and f in answers.scored]
    rows = "".join(f"<tr><th>{f}<td>{_shown(getattr(answers, f))}" for f in fields)
    cells = [[_shown(getattr(i, f)) for f in ItemAnswer.model_fields] for i in answers.items or ()]
    items = "".join("<tr><td>" + "<td>".join(row) for row in cells)
    head = "<tr><th>" + "<th>".join(ItemAnswer.model_fields)
    state = "checked" if details.checked else "NOT CHECKED"
    return (
        f"<section><h2>{html.escape(sample.name)}</h2><div class=wide>{details.kind}, {details.condition}, "
        f"{state}. {html.escape(details.notes)}</div><div>{view}</div>"
        f"<div><table>{rows}</table><br><table>{head}{items}</table></div></section>"
    )


def _shown(accepted: tuple | None) -> str:
    return "(not on the page)" if accepted is None else " or ".join(html.escape(str(v)) for v in accepted)


def main() -> int:
    samples = load_samples()
    for s in samples:
        d = s.details
        print(f"{s.name:28} {d.kind:9} {d.condition:10} {'checked' if d.checked else 'not checked'}")
    print(f"\n{len(samples)} samples. Open this page to check the answers: {write_check_page()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
