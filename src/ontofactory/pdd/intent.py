"""Parse intent.md (requirements, intent map) and decision-cards.md; hash contracts.py.

intent.md:
    - R1: A discount of 10.00% or less needs no approval.
      (indented lines continue the requirement; "- **R1**: ..." and "1. R1: ..." also read)
    - R1 -> C1, C2, T1          intent map: requirement -> clause / trusted ids

decision-cards.md, one section per card:
    ### Card 1: Is the discount measured in basis points?
    Context: ...
    Options: ...            (continuation lines and bullet lists allowed)
    Answer: ...
    Approved by: ...
The heading may also be "## D1: ...", the form the factory's prompts write. Fenced code in a
card (a quoted excerpt whose first line is a "# path:lines" comment) is skipped: it never ends
the card and never counts as a field. unreadable_cards() and unread_requirements() list what
looks like a card or a requirement but does not parse, so a caller can fail closed on it.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

_ITEM = r"^\s*(?:[-*+]|\d+[.)])\s+(?:\*\*|__)?(R\d+)(?:\*\*|__)?\s*"  # list item opening with an R id
_REQ = re.compile(_ITEM + r":\s*(?:\*\*|__)?\s*(.*)$")
_MAP = re.compile(_ITEM + r"(?:->|→)\s*(.+)$")
_REQ_LIKE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\W*R\d+\b")
_ID = re.compile(r"\b[A-Z]+\d+\w*\b")
_CARD = re.compile(r"^#{2,4}\s+(?:Card\s+|D)(\d+)\s*:\s*(.+?)\s*$", re.I)
_CARDISH = re.compile(r"\b(?:D\d+|Card\s+\d+|Decision\s+\d+)\b", re.I)
_HEADING_OR_BOLD = re.compile(r"^\s{0,3}(?:#{1,6}\s|\*\*|__)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_FIELD = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*)?(context|options|answer|approved by)(?:\*\*)?\s*:(?:\*\*)?\s*(.*)$", re.I
)
_REQUIREMENT = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?requirements?(?:\*\*)?\s*:(?:\*\*)?\s*(.*)$", re.I)  # one line
_OPTION = re.compile(r"^\s*[-*]\s+(?:\*\*)?([A-Z])[.)](?:\*\*)?\s+(.*)$")  # "- A. <option> (recommended). ..."
_CHOICE = re.compile(r"^\W*(?:option\s+)?([A-Z])(?:[.):,]|\s*$)", re.I)  # "C. Enforce ...", "B, keep C1", "A"
_LABELS = {"answer": "Answer:", "approved_by": "Approved by:"}
_PLACEHOLDERS = {
    "", "tbd", "tba", "todo", "pending", "n a", "na", "none", "none yet", "nobody", "unanswered", "unapproved",
    "no answer", "no answer yet", "no approver", "unknown", "open", "later",
}
_BLANK_PREFIXES = ("tbd ", "tba ", "todo ", "to do ", "pending ", "awaiting ", "waiting ", "to be ", "not yet ")
_NO_APPROVER_PREFIXES = ("not ", "no ", "nobody ", "none ", "unapproved ", "unassigned ")


@dataclass
class Intent:
    requirements: dict[str, str] = field(default_factory=dict)  # "R1" -> wording
    intent_map: dict[str, list[str]] = field(default_factory=dict)  # "R1" -> ["C1", "T1"]


@dataclass
class Card:
    number: int
    question: str
    context: str = ""
    options: str = ""
    answer: str = ""
    approved_by: str = ""
    requirement: str = ""  # the card's "Requirement:" line, e.g. "R13" or "R10, R11"

    @property
    def answered(self) -> bool:
        return not _blank(self.answer)

    @property
    def approved(self) -> bool:
        return not _no_approver(self.approved_by)


def _normal(value: str) -> str:
    """Lowercase words of a field value: punctuation, brackets and emphasis dropped."""
    return re.sub(r"[\W_]+", " ", value).strip().lower()


def _blank(value: str) -> bool:
    raw = value.strip().strip("*_`").strip()
    if (raw[:1], raw[-1:]) in {("<", ">"), ("[", "]")}:  # a template placeholder left as written
        return True
    words = _normal(value)
    return words in _PLACEHOLDERS or (words + " ").startswith(_BLANK_PREFIXES)


def _no_approver(value: str) -> bool:
    return _blank(value) or (_normal(value) + " ").startswith(_NO_APPROVER_PREFIXES)


def parse_intent(text: str) -> Intent:
    intent = Intent()
    last: str | None = None
    for line in text.splitlines():
        if m := _MAP.match(line):
            intent.intent_map.setdefault(m[1], []).extend(_ID.findall(m[2]))
            last = None
        elif m := _REQ.match(line):
            intent.requirements[m[1]] = m[2].strip()
            last = m[1]
        elif last and line[:1].isspace() and line.strip():
            intent.requirements[last] = f"{intent.requirements[last]} {line.strip()}".strip()
        else:
            last = None
    return intent


def bend_requirement_ids(text: str) -> set[str]:
    """A Bend mapping cannot distinguish two different statements with the same ID."""
    ids = []
    for line in text.splitlines():
        if m := _REQ.match(line):
            if not m[2].strip():
                raise ValueError(f"{m[1]}: empty requirement")
            ids.append(m[1])
    if not ids or len(ids) != len(set(ids)) or unread_requirements(text):
        raise ValueError("missing, duplicate or unreadable Bend requirements")
    return set(ids)


def unread_requirements(text: str) -> list[str]:
    """List items under the Requirements heading (or anywhere, with no such heading) that open with
    an R id but parse neither as a requirement nor as an intent map line."""
    lines = text.splitlines()
    headed = any(line.startswith("#") and "requirement" in line.lower() for line in lines)
    section, out = not headed, []
    for line in lines:
        if line.startswith("#"):
            section = not headed or "requirement" in line.lower()
        elif section and _REQ_LIKE.match(line) and not (_REQ.match(line) or _MAP.match(line)):
            out.append(line.strip())
    return out


def _outside_fences(text: str) -> Iterator[tuple[int, str | None]]:
    """(line index, line) for lines outside fenced code; None where a fence opens."""
    fence = ""
    for n, line in enumerate(text.splitlines()):
        if m := _FENCE.match(line):
            if not fence:
                fence = m[1]
                yield n, None
            elif m[1][0] == fence[0] and len(m[1]) >= len(fence):
                fence = ""
            continue
        if not fence:
            yield n, line


def _parse(text: str) -> tuple[list[Card], list[dict[str, list[tuple[int, bool]]]]]:
    """Cards, and per card the lines of each field: (line index, is the "Key:" line itself)."""
    cards: list[Card] = []
    spans: list[dict[str, list[tuple[int, bool]]]] = []
    card: Card | None = None
    key: str | None = None
    for n, line in _outside_fences(text):
        if line is None:
            key = None  # a fence ends a multi-line value
        elif m := _CARD.match(line):
            card, key = Card(int(m[1]), m[2]), None
            cards.append(card)
            spans.append({})
        elif card is None:
            continue
        elif line.startswith("#"):
            card, key = None, None  # any other heading ends the card
        elif m := _FIELD.match(line):
            key = m[1].lower().replace(" ", "_")
            setattr(card, key, m[2].strip())
            spans[-1][key] = [(n, True)]  # a repeated field replaces the earlier value
        elif m := _REQUIREMENT.match(line):
            card.requirement, key = m[1].strip(), None
        elif not line.strip():
            key = None  # a blank line ends a multi-line value
        elif key:
            setattr(card, key, f"{getattr(card, key)}\n{line.strip()}".strip())
            spans[-1][key].append((n, False))
    return cards, spans


def parse_cards(text: str) -> list[Card]:
    return _parse(text)[0]


def unreadable_cards(text: str) -> list[str]:
    """Headings and bold lines outside code fences that name a card (D1, Card 1, Decision 1) in a
    form parse_cards does not read, such as "## **D1: ...**", "## D1 - ..." or "# D1: ...".
    A card the parser cannot read must never count as answered."""
    return [line.strip() for _, line in _outside_fences(text)
            if line and _HEADING_OR_BOLD.match(line) and _CARDISH.search(line) and not _CARD.match(line)]


def clear_answers(text: str, cards: set[int]) -> str:
    """text with the Answer and Approved by of the cards at these positions (0-based, in file order)
    emptied, continuation lines included. Everything else is kept as written."""
    _, spans = _parse(text)
    lines: list[str | None] = list(text.splitlines())
    for i in cards:
        for key, label in _LABELS.items():
            for n, is_key_line in spans[i].get(key, []):
                lines[n] = label if is_key_line else None
    return "\n".join(line for line in lines if line is not None) + "\n"


def validate_cards(cards: list[Card]) -> list[Card]:
    """Cards that block the run: no answer or no approver."""
    return [c for c in cards if not (c.answered and c.approved)]


def rewrites(cards: list[Card]) -> list[tuple[str, int, str, str]]:
    """(requirement id, card number, answer, why) for each requirement an answered and approved card may have rewritten:
    the card names the requirement on its Requirement line, and the answer picks no lettered option, or one the planner
    did not recommend as its reading of the request (LFS-1's D7 picked C over A and moved R13's effective date). The
    receipt flags these for the issue author to accept. An answer that only opens with the article "A" picks none."""
    found = []
    for card in cards:
        ids = re.findall(r"\bR\d+\b", card.requirement)
        if not (ids and card.answered and card.approved):
            continue
        options = {m[1]: m[2] for line in card.options.splitlines() if (m := _OPTION.match(line))}
        recommended = sorted(k for k, text in options.items() if "(recommended" in text.lower())
        m = _CHOICE.match(card.answer)
        chosen = m[1].upper() if m and m[1].upper() in options else None
        if chosen is None:
            why = "the answer picks none of the options"
        elif chosen not in recommended:
            why = f"the answer picks option {chosen}, not the recommended option {' or '.join(recommended) or '(none)'}"
        else:
            continue
        found += [(rid, card.number, card.answer, why) for rid in ids]
    return found


def spec_hash(path: str | Path) -> str:
    """sha256 of contracts.py with BOM, line endings and trailing whitespace normalized."""
    text = Path(path).read_bytes().decode("utf-8-sig")
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    return hashlib.sha256(("\n".join(lines) + "\n").encode("utf-8")).hexdigest()


SPEC_OUTPUTS = ("receipt.md", "receipt.json", "approved.sha256")  # written about a spec, not part of it


def spec_dir_hash(spec_dir: str | Path, skip: tuple[str, ...] = ()) -> str:
    """sha256 over every file of specs/<id> except SPEC_OUTPUTS, bytecode and the `skip` names, with
    BOM, line endings and trailing whitespace normalized. decide freezes it; verify and
    `prove --ci` refuse a spec whose hash moved."""
    spec_dir = Path(spec_dir)
    digest = hashlib.sha256()
    for path in sorted(p for p in spec_dir.rglob("*") if p.is_file()):
        rel = path.relative_to(spec_dir)
        if rel.name in (*SPEC_OUTPUTS, *skip) or "__pycache__" in rel.parts or rel.suffix == ".pyc":
            continue
        text = path.read_bytes().decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
        normalized = "\n".join(line.rstrip() for line in text.split("\n")).strip("\n")
        digest.update(f"{rel.as_posix()}\0{normalized}\0".encode())
    return digest.hexdigest()
