"""Structure-preserving extraction of WordPress rich text (syllabus, admission steps)."""

from __future__ import annotations

import pytest

from response.cards import clean_text
from response.richtext import (
    MAX_ITEMS_PER_SECTION,
    MAX_SECTIONS,
    MAX_STEPS,
    extract_steps,
    extract_syllabus_sections,
)


def sections(value: object) -> list[tuple[str, list[str]]]:
    return [(s["title"], s["items"]) for s in extract_syllabus_sections(value)]


# ── syllabus ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param(
            "<h3>Semester 1</h3><ul><li>Accounting</li><li>Economics</li></ul>"
            "<h3>Semester 2</h3><ul><li>Marketing</li></ul>",
            id="headings-and-lists",
        ),
        pytest.param(
            "<p><strong>Semester 1</strong></p><ul><li>Accounting</li><li>Economics</li></ul>"
            "<p><strong>Semester 2</strong></p><ul><li>Marketing</li></ul>",
            id="bold-paragraph-headings",
        ),
        pytest.param(
            "Semester 1\nAccounting\nEconomics\n\nSemester 2\nMarketing",
            id="plain-text-lines",
        ),
        pytest.param(
            "<p>Semester 1: Accounting; Economics</p><p>Semester 2: Marketing</p>",
            id="inline-subjects",
        ),
        pytest.param(
            "<table><tr><th>Semester</th><th>Subjects</th></tr>"
            "<tr><td>Semester 1</td><td>Accounting; Economics</td></tr>"
            "<tr><td>Semester 2</td><td>Marketing</td></tr></table>",
            id="two-column-table-with-header-row",
        ),
        pytest.param(
            "<ul><li>Semester 1<ul><li>Accounting</li><li>Economics</li></ul></li>"
            "<li>Semester 2<ul><li>Marketing</li></ul></li></ul>",
            id="nested-lists",
        ),
    ],
)
def test_syllabus_semesters_are_recovered_from_every_common_shape(markup: str) -> None:
    assert sections(markup) == [
        ("Semester 1", ["Accounting", "Economics"]),
        ("Semester 2", ["Marketing"]),
    ]


def test_syllabus_without_headings_becomes_one_named_section() -> None:
    assert sections("<ul><li>Python</li><li>SQL</li></ul>") == [("Curriculum", ["Python", "SQL"])]
    custom = extract_syllabus_sections("<ul><li>Python</li></ul>", default_title="Course content")
    assert custom[0]["title"] == "Course content"


def test_subject_names_that_look_like_headings_stay_subjects() -> None:
    assert sections(
        "<h3>Semester 1</h3><ul><li>Module 1: Marketing Basics</li>"
        "<li>Year 1 project report</li></ul>"
    ) == [("Semester 1", ["Module 1: Marketing Basics", "Year 1 project report"])]


def test_headings_without_content_are_dropped_not_rendered_as_empty_rows() -> None:
    assert sections("<h3>Semester 1</h3><ul><li>A</li></ul><h3>Semester 2</h3>") == [
        ("Semester 1", ["A"])
    ]


def test_entities_whitespace_and_shouting_are_normalised() -> None:
    assert sections("<h3>SEMESTER&nbsp;1</h3><ul><li>Research &amp;  Methods</li></ul>") == [
        ("Semester 1", ["Research & Methods"])
    ]


def test_syllabus_output_is_bounded() -> None:
    many_sections = "".join(f"<h3>Semester {n}</h3><ul><li>x{n}</li></ul>" for n in range(40))
    assert len(extract_syllabus_sections(many_sections)) == MAX_SECTIONS
    items = "".join(f"<li>s{n}</li>" for n in range(200))
    many_items = f"<h3>Semester 1</h3><ul>{items}</ul>"
    assert len(extract_syllabus_sections(many_items)[0]["items"]) == MAX_ITEMS_PER_SECTION


@pytest.mark.parametrize("empty", [None, "", "   ", "<p></p>", "<ul></ul>"])
def test_empty_syllabus_is_empty(empty: object) -> None:
    assert extract_syllabus_sections(empty) == []


# ── admission steps ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("<ol><li>Fill the form</li><li>Pay the fee</li></ol>", id="ordered-list"),
        pytest.param(
            "<ul><li><strong>Fill</strong> the form</li><li>Pay the fee</li></ul>",
            id="inline-bold",
        ),
        pytest.param("<p>Fill the form</p><p>Pay the fee</p>", id="paragraph-per-step"),
        pytest.param("Fill the form<br/>Pay the fee", id="line-breaks"),
        pytest.param("1. Fill the form\n2) Pay the fee", id="numbered-text"),
        pytest.param("Step 1: Fill the form\nStep 2 - Pay the fee", id="step-prefix-text"),
        pytest.param(["Fill the form", "Step 2: Pay the fee"], id="string-list"),
        pytest.param([{"step": "Fill the form"}, {"title": "Pay the fee"}], id="object-list"),
    ],
)
def test_admission_steps_are_split_into_clean_individual_steps(value: object) -> None:
    assert extract_steps(value) == ["Fill the form", "Pay the fee"]


def test_intro_and_outro_prose_around_a_list_are_not_steps() -> None:
    value = "<p>Follow these steps:</p><ul><li>Apply</li><li>Pay</li></ul><p>Good luck!</p>"
    assert extract_steps(value) == ["Apply", "Pay"]


def test_numbers_that_belong_to_the_text_are_preserved() -> None:
    assert extract_steps("<ul><li>2 years of experience</li><li>2.5 GPA needed</li></ul>") == [
        "2 years of experience",
        "2.5 GPA needed",
    ]


def test_duplicate_steps_collapse_and_count_is_bounded() -> None:
    assert extract_steps(["Apply", "apply", "Pay"]) == ["Apply", "Pay"]
    assert len(extract_steps([f"step {n}" for n in range(100)])) == MAX_STEPS


@pytest.mark.parametrize("empty", [None, "", [], "<ol></ol>", {}])
def test_empty_steps_are_empty(empty: object) -> None:
    assert extract_steps(empty) == []


def test_malformed_markup_never_raises() -> None:
    assert extract_steps("<ol><li>Apply<li>Pay</ol></p></div><b>") == ["Apply", "Pay"]
    assert extract_syllabus_sections("<h3>Semester 1<ul><li>A</h3></li>") != []


def test_scripts_and_styles_are_never_surfaced() -> None:
    markup = "<style>.x{}</style><script>alert(1)</script><ul><li>Apply</li></ul>"
    assert extract_steps(markup) == ["Apply"]


# ── clean_text inline-tag spacing ───────────────────────────────────────────


def test_inline_formatting_does_not_split_words_or_detach_punctuation() -> None:
    assert clean_text("Fee is <strong>non-refundable</strong>.") == "Fee is non-refundable."
    assert clean_text("Pay<b>ment</b> due") == "Payment due"


def test_block_tags_still_separate_words() -> None:
    assert clean_text("<p>One</p><p>Two</p>") == "One Two"
