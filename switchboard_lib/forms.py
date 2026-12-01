"""Thread templates ("forms"): ready-made bodies for common asks, so an ask always carries
what the owner needs to say yes.

`post --form approval --field price=$9 --field link=https://... --field deadline=Friday`
puts the fields at the top of the first note, in a fixed order, and refuses if a required
one is missing. `template --form approval` prints the same layout to fill in by hand.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Tuple

from .notes import NoteError


@dataclass(frozen=True)
class Form:
    name: str
    kind: str
    use: str
    fields: Tuple[Tuple[str, str, bool], ...]  # (key, what to write, required)

    def required(self) -> List[str]:
        return [key for key, _, need in self.fields if need]


FORMS: Dict[str, Form] = {f.name: f for f in (
    Form("approval", "request", "Asking the owner for a yes. Make the title the exact yes/no question.", (
        ("price", "what it costs or what we charge (write 'none' if nothing)", True),
        ("link", "where the owner can look at it", True),
        ("deadline", "when you need the answer", True),
        ("if-no", "what happens if the answer is Not now", False),
    )),
    Form("launch", "request", "Asking to launch or publish something.", (
        ("price", "the selling price", True),
        ("link", "the product, listing or preview", True),
        ("deadline", "the launch date", True),
        ("where", "where it goes live (store, site, channel)", False),
        ("checked", "what has been tested or proofread", False),
    )),
    Form("bug", "blocker", "Something is broken. Add --priority urgent if it costs money right now.", (
        ("what", "what is broken, in one line", True),
        ("since", "when it started", True),
        ("impact", "who or what it hurts (sales, buyers, an agent's work)", True),
        ("link", "where to see it (log, page, screenshot)", False),
        ("tried", "what you already tried", False),
    )),
)}


def get(name: str) -> Form:
    form = FORMS.get(name)
    if form is None:
        raise NoteError(f"no form '{name}'; use one of {', '.join(FORMS)}")
    return form


def parse_fields(items: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise NoteError(f"--field '{item}' should look like key=value")
        key, value = item.split("=", 1)
        out[key.strip().lower()] = " ".join(value.split())
    return out


def label(key: str) -> str:
    return key.replace("-", " ").capitalize()


def fill(form: Form, values: Dict[str, str], body: str = "") -> str:
    """The form's lines (filled in) followed by any free text. Refuses missing or unknown fields."""
    known = {key for key, _, _ in form.fields}
    unknown = sorted(set(values) - known)
    if unknown:
        raise NoteError(f"form '{form.name}' has no field {', '.join(unknown)}; its fields are {', '.join(sorted(known))}")
    missing = [key for key in form.required() if not values.get(key)]
    if missing:
        raise NoteError(f"form '{form.name}' needs {', '.join('--field ' + k + '=...' for k in missing)}")
    lines = [f"- **{label(key)}:** {values[key]}" for key, _, _ in form.fields if values.get(key)]
    text = "\n".join(lines)
    return f"{text}\n\n{body.strip()}" if body.strip() else text


def blank(form: Form) -> str:
    """The form with each field explained, for filling in by hand."""
    lines = [f"- **{label(key)}:** ({hint}{'' if need else '; optional, delete the line if not needed'})"
             for key, hint, need in form.fields]
    return "\n".join(lines) + "\n\nAnything else the owner should know."


def describe() -> str:
    parts = []
    for form in FORMS.values():
        parts.append(f"{form.name} (kind {form.kind}): {form.use}")
        for key, hint, need in form.fields:
            parts.append(f"    --field {key}=...   {hint}{'' if need else ' (optional)'}")
    return "\n".join(parts)
