"""Structure-preserving extraction from WordPress rich text.

ACF WYSIWYG fields reach the chatbot as HTML (``<ul><li>…</li></ul>``,
``<h3>Semester 1</h3>``). :func:`response.cards.clean_text` collapses that to one line,
which is right for a sentence but destroys the structure of a syllabus or a list of
admission steps. These helpers keep that structure so the widget can render a real
accordion and a real numbered list.

Everything here is pure, never raises on malformed markup, and returns plain strings
(no HTML), so callers can treat the output as already chat-safe.
"""

# ruff: noqa: RUF001, RUF002, RUF003
# Typographic dashes, bullets and no-break spaces are the point of the patterns below:
# WordPress editors emit them, so they must match literally.

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
from typing import Any

MAX_STEPS = 30
MAX_STEP_CHARS = 500
MAX_SECTIONS = 16
MAX_ITEMS_PER_SECTION = 40
MAX_ITEM_CHARS = 300

_SPACE_RE = re.compile(r"[\s ​‌‍﻿]+")
_HAS_TAG_RE = re.compile(r"<\s*/?\s*[a-zA-Z][^>]*>|<!--")
_BULLET_RE = re.compile(r"^\s*[•●▪▫‣⁃◦–—*\-·▪►➤✓✔]+\s+")
_STEP_MARKER_RE = re.compile(
    r"^\s*(?:step\s*\d{1,2}\s*[:.)\-–—]?\s*|\d{1,2}\s*[.)]\s+|\d{1,2}\s*[:\-–—]\s+)",
    re.IGNORECASE,
)
_ORDINAL = (
    r"(?:\d+|[ivx]{1,4}|one|two|three|four|five|six|seven|eight"
    r"|first|second|third|fourth|final)"
)
_LABEL = (
    rf"(?:(?:semester|sem|year|term|trimester|quarter)\b\.?\s*[-\u2013:#]?\s*{_ORDINAL}\b"
    rf"|(?:first|second|third|fourth|fifth|sixth|seventh|eighth|final)\s+"
    rf"(?:year|semester|sem|term|trimester)\b)"
)
# A label that may be followed by a short descriptor: "Semester 1 – Foundation".
_SECTION_RE = re.compile(rf"^{_LABEL}", re.IGNORECASE)
# A label and nothing else. Used where a stray subject could otherwise be mistaken for a
# heading ("Year 1 project report", "Module 1: Marketing Basics").
_SECTION_ONLY_RE = re.compile(rf"^{_LABEL}\s*[:.\-\u2013\u2014]?$", re.IGNORECASE)
_HEADER_ROW_RE = re.compile(
    r"^(?:semester|sem|year|term|s\.?\s?no\.?|sr\.?\s?no\.?|sl\.?\s?no\.?|#)\b", re.IGNORECASE
)
_HEADER_COL_RE = re.compile(
    r"^(?:subjects?|courses?|papers?|modules?|syllabus|content|credits?)\b", re.IGNORECASE
)

_BLOCK_TAGS = frozenset(
    {
        "p", "div", "section", "article", "blockquote", "ul", "ol", "li", "tr", "table",
        "thead", "tbody", "tfoot", "dl", "dt", "dd", "hr", "pre", "figure", "figcaption",
        "header", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th",
    }
)
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_BOLD_TAGS = frozenset({"b", "strong"})
_SKIP_TAGS = frozenset({"script", "style", "noscript"})


@dataclass(frozen=True)
class Line:
    """One visual line of source content."""

    kind: str  # "heading" | "item" | "text" | "cell"
    text: str
    bold: bool = False
    row: int = -1
    col: int = -1
    header_cell: bool = False


def _squash(text: str) -> str:
    return _SPACE_RE.sub(" ", text).strip()


class _Collector(HTMLParser):
    """Flatten markup into ordered :class:`Line` records."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[Line] = []
        self._buffer: list[str] = []
        self._li = 0
        self._heading = 0
        self._cell = 0
        self._cell_is_th = False
        self._bold_depth = 0
        self._bold_chars = 0
        self._plain_chars = 0
        self._skip = 0
        self._row = -1
        self._col = -1

    def _flush(self) -> None:
        text = _squash("".join(self._buffer))
        bold = self._bold_chars > 0 and self._plain_chars == 0
        self._buffer = []
        self._bold_chars = 0
        self._plain_chars = 0
        if not text:
            return
        if self._li:
            kind = "item"
        elif self._heading:
            kind = "heading"
        elif self._cell:
            kind = "cell"
        else:
            kind = "text"
        self.lines.append(
            Line(
                kind,
                text,
                bold=bold,
                row=self._row if self._cell else -1,
                col=self._col if self._cell else -1,
                header_cell=self._cell_is_th and bool(self._cell),
            )
        )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        if tag in _BOLD_TAGS:
            self._bold_depth += 1
        if tag == "br":
            self._flush()
            return
        if tag in _BLOCK_TAGS:
            self._flush()
            if tag == "li":
                self._li += 1
            elif tag in _HEADING_TAGS:
                self._heading += 1
            elif tag == "tr":
                self._row += 1
                self._col = -1
            elif tag in {"td", "th"}:
                self._col += 1
                self._cell += 1
                self._cell_is_th = tag == "th"

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br" and not self._skip:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag in _BOLD_TAGS:
            self._bold_depth = max(0, self._bold_depth - 1)
        if tag in _BLOCK_TAGS:
            self._flush()
            if tag == "li":
                self._li = max(0, self._li - 1)
            elif tag in _HEADING_TAGS:
                self._heading = max(0, self._heading - 1)
            elif tag in {"td", "th"}:
                self._cell = max(0, self._cell - 1)

    def handle_data(self, data: str) -> None:
        if self._skip or not data:
            return
        self._buffer.append(data)
        visible = len(data.strip())
        if self._bold_depth:
            self._bold_chars += visible
        else:
            self._plain_chars += visible


def to_lines(value: Any) -> list[Line]:
    """Return the ordered lines of a rich-text or plain-text value."""

    if value is None:
        return []
    text = str(value)
    if not text.strip():
        return []
    if _HAS_TAG_RE.search(text):
        collector = _Collector()
        try:
            collector.feed(text)
            collector.close()
        except Exception:  # malformed markup must never break a chat answer
            return _plain_lines(re.sub(r"<[^>]*>", "\n", text))
        collector._flush()
        return collector.lines
    return _plain_lines(text)


def _plain_lines(text: str) -> list[Line]:
    lines: list[Line] = []
    for raw in re.split(r"[\r\n]+", unescape(text)):
        stripped = _squash(raw)
        if not stripped:
            continue
        if _BULLET_RE.match(stripped) or _STEP_MARKER_RE.match(stripped):
            lines.append(Line("item", stripped))
        else:
            lines.append(Line("text", stripped))
    return lines


def _strip_marker(text: str) -> str:
    original = text
    previous = None
    while previous != text:
        previous = text
        text = _BULLET_RE.sub("", text, count=1)
        text = _STEP_MARKER_RE.sub("", text, count=1)
    text = text.strip()
    if text:
        return text
    # The whole line was a marker ("Step 3"). Keep real words; drop bare punctuation.
    return original.strip() if re.search(r"\w", original) else ""


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    shortened = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{shortened or text[: limit - 1]}…"


# ── Admission steps ───────────────────────────────────────────────────────────


def extract_steps(value: Any) -> list[str]:
    """Turn an admission-steps field into an ordered list of clean steps.

    Accepts a list of strings/objects, a ``<ol>``/``<ul>`` or ``<p>`` HTML block, or
    plain text with one step per line (with or without "1." / "Step 1:" markers).
    """

    steps: list[str] = []
    for text in _step_candidates(value):
        cleaned = _strip_marker(text)
        if cleaned:
            steps.append(_clip(cleaned, MAX_STEP_CHARS))
    # Case-insensitive de-duplication that preserves order.
    seen: set[str] = set()
    unique: list[str] = []
    for step in steps:
        key = step.casefold()
        if key not in seen:
            seen.add(key)
            unique.append(step)
    return unique[:MAX_STEPS]


def _step_candidates(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        for key in ("step", "label", "title", "text", "description", "name"):
            if value.get(key):
                return _step_candidates(value[key])
        return []
    if isinstance(value, (list, tuple, set)):
        result: list[str] = []
        for item in value:
            result.extend(_step_candidates(item))
        return result
    lines = to_lines(value)
    items = [line.text for line in lines if line.kind == "item"]
    if items:
        # A list is the authoritative structure; stray paragraphs around it are intro
        # or outro prose, not steps.
        return items
    return [line.text for line in lines if line.kind in {"text", "heading", "cell"}]


# ── Syllabus ──────────────────────────────────────────────────────────────────


def _tidy_title(text: str) -> str:
    title = _squash(text).strip(" :-–—")
    if len(title) > 3 and title == title.upper():
        title = title.title()
    return _clip(title, 90)


def _split_inline_subjects(text: str) -> list[str]:
    """Split "A; B; C" / "A | B" / "A, B, C" into subjects when that is clearly a list."""

    for separator in (";", "|", "•"):
        if separator in text:
            parts = [part.strip() for part in text.split(separator)]
            return [part for part in parts if part]
    if text.count(",") >= 2:
        parts = [part.strip() for part in text.split(",")]
        if all(0 < len(part) <= 60 for part in parts):
            return parts
    return [text]


def _heading_with_inline_items(text: str) -> tuple[str, list[str]] | None:
    """Match "Semester 1: Subject A, Subject B" and return the title and subjects."""

    match = re.match(r"^(.{3,40}?)\s*[:\-\u2013\u2014]\s+(.+)$", text)
    if match and _SECTION_ONLY_RE.match(match.group(1)):
        return match.group(1), _split_inline_subjects(match.group(2))
    return None


def _table_sections(lines: list[Line]) -> list[tuple[str, list[str]]]:
    rows: dict[int, list[Line]] = {}
    for line in lines:
        rows.setdefault(line.row, []).append(line)
    sections: list[tuple[str, list[str]]] = []
    for row_index in sorted(rows):
        cells = rows[row_index]
        columns = sorted({cell.col for cell in cells})
        if len(columns) < 2:
            continue
        first = [cell for cell in cells if cell.col == columns[0]]
        rest = [cell for cell in cells if cell.col != columns[0]]
        title_text = _squash(" ".join(cell.text for cell in first))
        if all(cell.header_cell for cell in cells) and (
            _HEADER_ROW_RE.match(title_text) or _HEADER_COL_RE.match(rest[0].text)
        ):
            continue  # a column-header row, not a semester
        items: list[str] = []
        for cell in rest:
            items.extend(_split_inline_subjects(cell.text))
        if title_text and items:
            sections.append((title_text, items))
    return sections


def extract_syllabus_sections(
    value: Any, *, default_title: str = "Curriculum"
) -> list[dict[str, Any]]:
    """Turn a syllabus field into ``[{"title": ..., "items": [...]}, ...]``.

    Handles headings (``<h2>``–``<h6>``, bold lines, "Semester 1" lines) followed by
    lists or paragraphs, simple two-column tables, and plain text with the same
    conventions. Content with no discoverable headings becomes one section.
    """

    lines = to_lines(value)
    if not lines:
        return []

    if any(line.kind == "cell" for line in lines):
        table = _table_sections([line for line in lines if line.kind == "cell"])
        if table:
            return _finalise(table)
        lines = [Line("item" if line.kind == "cell" else line.kind, line.text) for line in lines]

    sections: list[tuple[str, list[str]]] = []
    title: str | None = None
    items: list[str] = []
    has_list = any(line.kind == "item" for line in lines)

    def close() -> None:
        nonlocal title, items
        if title is not None or items:
            sections.append((title if title is not None else default_title, items))
        title, items = None, []

    for line in lines:
        text = line.text
        inline = _heading_with_inline_items(text) if line.kind in {"text", "item"} else None
        if inline:
            close()
            sections.append((inline[0], inline[1]))
            continue
        is_heading = (
            line.kind == "heading"
            or (line.kind == "item" and bool(_SECTION_ONLY_RE.match(text)))
            or (line.kind == "text" and bool(_SECTION_RE.match(text)) and len(text) <= 60)
            or (line.kind == "text" and line.bold and len(text) <= 80 and has_list)
        )
        if is_heading:
            close()
            title = text
            continue
        items.append(_strip_marker(text) if line.kind == "item" else text)
    close()
    return _finalise(sections, default_title=default_title)


def _finalise(
    sections: list[tuple[str, list[str]]], *, default_title: str = "Curriculum"
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for title, items in sections:
        cleaned = [_clip(item, MAX_ITEM_CHARS) for item in items if item and item.strip()]
        seen: set[str] = set()
        unique = [
            item for item in cleaned if not (item.casefold() in seen or seen.add(item.casefold()))
        ]
        if not unique:
            continue  # an empty accordion row helps nobody
        result.append(
            {"title": _tidy_title(title) or default_title, "items": unique[:MAX_ITEMS_PER_SECTION]}
        )
    return result[:MAX_SECTIONS]


def rich_text_items(value: Any) -> Iterable[str]:
    """Yield each non-empty line of a rich-text value (markers stripped)."""

    for line in to_lines(value):
        text = _strip_marker(line.text)
        if text:
            yield text
