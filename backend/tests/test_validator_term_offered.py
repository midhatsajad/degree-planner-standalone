"""BUG-045: a course planned in a term, or a year parity, the catalog says it is not offered in
was never flagged, because the course data had no structured field for it (validator: Midhat)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from degree_planner_backend.data_loader import refresh_database
from degree_planner_backend.plan_models import Plan, PlannedCourse, Semester, Student, Summary
from degree_planner_backend.validator import check_plan


@pytest.fixture
def connection(tmp_path: Path) -> sqlite3.Connection:
    courses = [
        {
            "code": "SPRG500", "subject": "SPRG", "number": "500", "title": "Spring Only", "credits": 3.0,
            "description": "Spring only.", "catalog_year": "2026-2027", "terms_offered": ["spring"],
        },
        {
            "code": "ALLT500", "subject": "ALLT", "number": "500", "title": "Every Term", "credits": 3.0,
            "description": "Every term.", "catalog_year": "2026-2027", "terms_offered": ["fall", "spring", "summer"],
        },
        {
            "code": "EVEN500", "subject": "EVEN", "number": "500", "title": "Even Years", "credits": 3.0,
            "description": "Even years only.", "catalog_year": "2026-2027", "offered_years": "even",
        },
        {
            "code": "UNSD500", "subject": "UNSD", "number": "500", "title": "Unspecified", "credits": 3.0,
            "description": "The catalog says nothing about terms.", "catalog_year": "2026-2027",
        },
    ]
    programs = [
        {
            "program_id": "t-bs", "name": "Test Bachelor's", "degree_level": "bachelor",
            "catalog_year": "2026-2027", "total_credits_required": 3, "requirement_groups": [],
        },
    ]
    (tmp_path / "courses.json").write_text(json.dumps({"courses": courses}))
    (tmp_path / "programs.json").write_text(json.dumps({"programs": programs}))
    conn = sqlite3.connect(":memory:")
    assert refresh_database(tmp_path, conn).ok
    return conn


def _plan(label: str, code: str) -> Plan:
    return Plan(
        student=Student(degree_level="bachelor", programs=["t-bs"], catalog_year="2026-2027"),
        semesters=[
            Semester(
                semester_id="s0",
                label=label,
                courses=[PlannedCourse(course_id=f"s0-{code}", code=code, title=code, credits=3.0, status="planned")],
            )
        ],
        summary=Summary(total_credits=0, total_credits_required=0, requirements_met=False),
    )


def _term_flags(plan: Plan, connection: sqlite3.Connection) -> list[str]:
    result = check_plan(connection, plan)
    return [f.message for f in result.flags if f.type == "term_not_offered"]


def test_a_spring_only_course_planned_in_fall_is_flagged(connection: sqlite3.Connection) -> None:
    flags = _term_flags(_plan("Fall 2029", "SPRG500"), connection)
    assert len(flags) == 1
    assert "SPRG500" in flags[0] and "Fall 2029" in flags[0]


def test_a_spring_only_course_planned_in_spring_is_not_flagged(connection: sqlite3.Connection) -> None:
    assert not _term_flags(_plan("Spring 2029", "SPRG500"), connection)


def test_a_course_offered_every_term_is_never_flagged_for_term(connection: sqlite3.Connection) -> None:
    assert not _term_flags(_plan("Fall 2029", "ALLT500"), connection)
    assert not _term_flags(_plan("Summer 2029", "ALLT500"), connection)


def test_an_even_year_course_planned_in_an_odd_year_is_flagged(connection: sqlite3.Connection) -> None:
    flags = _term_flags(_plan("Spring 2031", "EVEN500"), connection)
    assert len(flags) == 1
    assert "EVEN500" in flags[0] and "Spring 2031" in flags[0]


def test_an_even_year_course_planned_in_an_even_year_is_not_flagged(connection: sqlite3.Connection) -> None:
    assert not _term_flags(_plan("Spring 2030", "EVEN500"), connection)


def test_a_course_the_catalog_says_nothing_about_is_never_flagged(connection: sqlite3.Connection) -> None:
    assert not _term_flags(_plan("Fall 2029", "UNSD500"), connection)
    assert not _term_flags(_plan("Summer 2031", "UNSD500"), connection)


def test_a_completed_course_is_never_flagged(connection: sqlite3.Connection) -> None:
    plan = _plan("Fall 2029", "SPRG500")
    plan.semesters[0].courses[0].status = "completed"
    assert not _term_flags(plan, connection)


def test_a_code_not_in_the_catalog_is_never_flagged(connection: sqlite3.Connection) -> None:
    assert not _term_flags(_plan("Fall 2029", "NOPE999"), connection)
