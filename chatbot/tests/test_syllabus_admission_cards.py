"""WordPress rich text must reach the widget as structure, not as one run-on line."""

from __future__ import annotations

from typing import Any

from data.loader import CatalogStore
from presentation.cards import build_entity_card
from presentation.guided_navigation import guide_context

SYLLABUS_HTML = (
    "<h3>Semester 1</h3><ul><li>Management Principles</li><li>Business Communication</li></ul>"
    "<h3>Semester 2</h3><ul><li>Marketing Management</li></ul>"
)
ADMISSION_HTML = (
    "<ol><li><strong>Register</strong> on the portal</li><li>Upload documents</li>"
    "<li>Pay the registration fee</li></ol>"
)


def _course(**overrides: Any) -> dict[str, Any]:
    record = {
        "_meta": {"page_type": "course", "document_title": "Online MBA"},
        "id": "course-1",
        "slug": "online-mba",
        "program_name": "Online MBA",
        "university_name": "Demo University",
    }
    record.update(overrides)
    return record


def _info(**overrides: Any) -> dict[str, Any]:
    catalog = CatalogStore(records=[_course(**overrides)])
    result = guide_context(catalog, page_type="course", entity_id="course-1")
    assert result is not None
    return result["info"]


def test_html_syllabus_becomes_one_section_per_semester() -> None:
    syllabus = _info(syllabus_content=SYLLABUS_HTML)["syllabus"]

    assert syllabus["available"] is True
    assert syllabus["semesters"] == [
        {"title": "Semester 1", "items": ["Management Principles", "Business Communication"]},
        {"title": "Semester 2", "items": ["Marketing Management"]},
    ]


def test_syllabus_is_not_truncated_to_a_character_budget() -> None:
    subjects = "".join(f"<li>Subject number {n} with a descriptive name</li>" for n in range(30))
    syllabus = _info(syllabus_content=f"<h3>Semester 1</h3><ul>{subjects}</ul>")["syllabus"]

    assert len(syllabus["semesters"][0]["items"]) == 30


def test_structured_syllabus_field_still_wins_over_rich_text() -> None:
    syllabus = _info(
        syllabus=[{"semester_name": "Semester 1", "subjects": ["Structured"]}],
        syllabus_content=SYLLABUS_HTML,
    )["syllabus"]

    assert syllabus["semesters"] == [{"title": "Semester 1", "items": ["Structured"]}]


def test_unpublished_syllabus_is_unavailable() -> None:
    assert _info()["syllabus"] == {"available": False, "semesters": []}


def test_html_admission_steps_become_individual_steps() -> None:
    admissions = _info(admission_steps=ADMISSION_HTML)["admissions"]

    assert admissions["available"] is True
    assert admissions["steps"] == [
        "Register on the portal",
        "Upload documents",
        "Pay the registration fee",
    ]


def test_fee_note_is_plain_text_with_clean_punctuation() -> None:
    admissions = _info(
        admission_steps=ADMISSION_HTML,
        admission_fee_note="<p>The fee is <strong>non-refundable</strong>.</p>",
    )["admissions"]

    assert admissions["fee_note"] == "The fee is non-refundable."


def test_details_overlay_gets_unnumbered_steps_and_no_fee_note_as_a_step() -> None:
    catalog = CatalogStore(
        records=[_course(admission_steps=ADMISSION_HTML, admission_fee_note="Fee note only")]
    )
    card = build_entity_card(catalog.get_entity("course-1"), catalog)

    assert card.details is not None
    assert card.details.admission_steps == [
        "Register on the portal",
        "Upload documents",
        "Pay the registration fee",
    ]

    only_note = CatalogStore(records=[_course(admission_fee_note="Fee note only")])
    note_card = build_entity_card(only_note.get_entity("course-1"), only_note)
    assert note_card.details is None or not note_card.details.admission_steps
