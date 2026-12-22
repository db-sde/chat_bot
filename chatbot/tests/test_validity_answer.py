"""The "Is this degree valid?" chip must never lead to a "not published" answer."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from data.loader import CatalogStore
from presentation.chips import catalog_chip_context
from presentation.guided_navigation import guide_context

FIXTURE_CATALOG = Path(__file__).parent / "fixtures" / "catalog.json"


def _university(**extra: Any) -> dict[str, Any]:
    return {
        "_meta": {"page_type": "university", "document_title": "Demo University"},
        "id": "uni-1",
        "slug": "demo-university",
        "university_name": "Demo University",
        **extra,
    }


def _course(**extra: Any) -> dict[str, Any]:
    return {
        "_meta": {"page_type": "course", "document_title": "Online MCA"},
        "id": "course-1",
        "slug": "online-mca",
        "program_name": "Online MCA",
        "university_name": "Demo University",
        "linked_university": "uni-1",
        **extra,
    }


def _validity(*records: dict[str, Any]) -> dict[str, Any]:
    catalog = CatalogStore(records=list(records))
    result = guide_context(catalog, page_type="course", entity_id="course-1")
    assert result is not None
    return result["info"]["validity"]


def test_course_with_only_ugc_status_gets_an_answer() -> None:
    validity = _validity(_university(), _course(ugc_status="UGC Entitled"))

    assert validity["available"] is True
    assert validity["items"] == ["UGC Entitled"]


def test_boolean_ugc_flag_on_the_university_is_answered() -> None:
    validity = _validity(_university(ugc_approved=True), _course())

    assert validity["available"] is True
    assert validity["items"] == ["UGC approved"]


def test_parent_university_approvals_back_up_the_course() -> None:
    validity = _validity(
        _university(ugc_approved="UGC Entitled", naac_grade="A++"),
        _course(validity="Valid for jobs and higher studies."),
    )

    assert validity["content"] == "Valid for jobs and higher studies."
    assert "UGC Entitled" in validity["items"]
    assert any("NAAC" in item for item in validity["items"])


def test_certificate_wording_is_used_when_there_is_no_validity_statement() -> None:
    validity = _validity(
        _university(), _course(certificate_description="<p>Degree certificate.</p>")
    )

    assert validity["available"] is True
    assert validity["content"] == "Degree certificate."
    assert validity["certificate"] is None


def test_second_statement_is_kept_separate_not_duplicated() -> None:
    validity = _validity(
        _university(),
        _course(validity="Valid.", certificate_description="Awarded by the university."),
    )

    assert validity["content"] == "Valid."
    assert validity["certificate"] == "Awarded by the university."


def test_truly_unpublished_validity_stays_unavailable() -> None:
    validity = _validity(_university(), _course())

    assert validity == {"available": False, "content": None, "certificate": None, "items": []}


@pytest.mark.parametrize(
    "university_fields, course_fields",
    [
        ({}, {"validity": "Valid."}),
        ({}, {"certificate_description": "Certificate."}),
        ({}, {"ugc_status": "UGC Entitled"}),
        ({}, {"ugc_status": "True"}),
        ({"ugc_approved": True}, {}),
        ({"ugc_approved": "yes"}, {}),
        ({"ugc_approved": "UGC Entitled"}, {}),
        ({"accreditations": [{"type": "NAAC", "value": "A+"}]}, {}),
        ({}, {"accreditations": [{"type": "AICTE", "value": "Approved"}]}),
    ],
)
def test_chip_and_answer_agree_on_synthetic_records(
    university_fields: dict[str, Any], course_fields: dict[str, Any]
) -> None:
    catalog = CatalogStore(records=[_university(**university_fields), _course(**course_fields)])
    course = catalog.get_entity("course-1")
    chip_context = catalog_chip_context(course, catalog)
    assert chip_context is not None and chip_context["validity"] is True

    result = guide_context(catalog, page_type="course", entity_id="course-1")
    assert result is not None
    assert result["info"]["validity"]["available"] is True


def test_chip_and_answer_agree_for_every_entity_in_the_fixture_catalog() -> None:
    catalog = asyncio.run(CatalogStore(catalog_path=FIXTURE_CATALOG).load())
    checked = 0
    for entity_id, entity in catalog.entities.items():
        context = catalog_chip_context(entity, catalog)
        if not context or not context.get("validity"):
            continue
        page_type = getattr(entity, "page_type", None) or entity.meta.page_type
        result = guide_context(catalog, page_type=page_type, entity_id=entity_id)
        assert result is not None, entity_id
        assert result["info"]["validity"]["available"] is True, entity_id
        checked += 1
    assert checked > 0
