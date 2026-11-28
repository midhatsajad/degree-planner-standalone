"""BUG-057: a fall or spring graduate semester with under 1 credit isn't flagged, but the
Graduate Catalog requires at least 1 credit every fall and spring (validator: Midhat)."""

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
    programs = [
        {
            "program_id": "t-bs", "name": "Test Bachelor's", "degree_level": "bachelor",
            "catalog_year": "2026-2027", "total_credits_required": 3,
            "requirement_groups": [{"group_id": "req", "label": "Req", "kind": "all", "courses": ["HASS100"]}],
        },
        {
            "program_id": "t-ms", "name": "Test M.S.", "degree_level": "master",
            "catalog_year": "2026-2027", "total_credits_required": 1,
            "requirement_groups": [],
        },
        {
            "program_id": "t-phd", "name": "Test PhD", "degree_level": "phd",
            "catalog_year": "2026-2027", "total_credits_required": 1,
            "requirement_groups": [],
        },
        {
            "program_id": "t-combined", "name": "Test Combined", "degree_level": "combined",
            "catalog_year": "2026-2027", "total_credits_required": 3, "requirement_groups": [],
            "combines": ["t-bs", "t-ms"],
        },
    ]
    (tmp_path / "programs.json").write_text(json.dumps({"programs": programs}))
    conn = sqlite3.connect(":memory:")
    assert refresh_database(tmp_path, conn).ok
    return conn


def _plan(program_id: str, level: str, semesters: list[tuple[str, list[tuple[str, float]]]]) -> Plan:
    plan_semesters = [
        Semester(
            semester_id=f"s{i}",
            label=label,
            courses=[
                PlannedCourse(course_id=f"s{i}-{code}", code=code, title=code, credits=credits, status="planned")
                for code, credits in courses
            ],
        )
        for i, (label, courses) in enumerate(semesters)
    ]
    return Plan(
        student=Student(degree_level=level, programs=[program_id], catalog_year="2026-2027"),
        semesters=plan_semesters,
        summary=Summary(total_credits=0, total_credits_required=0, requirements_met=False),
    )


def _underload_flags(plan: Plan, connection: sqlite3.Connection) -> list[str]:
    result = check_plan(connection, plan)
    return [f.message for f in result.flags if f.type == "semester_underload"]


def test_a_graduate_fall_semester_with_no_credits_is_flagged(connection: sqlite3.Connection) -> None:
    plan = _plan("t-ms", "master", [("Fall 2026", [])])
    flags = _underload_flags(plan, connection)
    assert len(flags) == 1
    assert "Fall 2026" in flags[0]


def test_a_graduate_spring_semester_under_1_credit_is_flagged(connection: sqlite3.Connection) -> None:
    plan = _plan("t-phd", "phd", [("Spring 2027", [("SEM", 0.0)])])
    flags = _underload_flags(plan, connection)
    assert len(flags) == 1
    assert "Spring 2027" in flags[0]


def test_a_graduate_fall_semester_with_1_credit_is_not_flagged(connection: sqlite3.Connection) -> None:
    plan = _plan("t-ms", "master", [("Fall 2026", [("SEM", 1.0)])])
    assert not _underload_flags(plan, connection)


def test_an_empty_graduate_summer_semester_is_not_flagged(connection: sqlite3.Connection) -> None:
    plan = _plan("t-ms", "master", [("Summer 2026", [])])
    assert not _underload_flags(plan, connection)


def test_an_empty_undergraduate_fall_semester_is_not_flagged(connection: sqlite3.Connection) -> None:
    plan = _plan("t-bs", "bachelor", [("Fall 2026", [])])
    assert not _underload_flags(plan, connection)


def test_combined_program_before_the_bachelor_s_is_done_is_not_flagged(connection: sqlite3.Connection) -> None:
    # Still undergraduate (HASS100, the bachelor's requirement, hasn't been planned yet).
    plan = _plan("t-combined", "combined", [("Fall 2026", [])])
    assert not _underload_flags(plan, connection)


def test_combined_program_after_the_bachelor_s_is_done_is_flagged(connection: sqlite3.Connection) -> None:
    plan = _plan(
        "t-combined", "combined", [("Fall 2026", [("HASS100", 3.0)]), ("Spring 2027", [])],
    )
    flags = _underload_flags(plan, connection)
    assert len(flags) == 1
    assert "Spring 2027" in flags[0]
