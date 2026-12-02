"""BUG-063: in a combined program, the bachelor's part fills its elective groups with undergraduate
courses first, then the master's declared shared courses, then other graduate courses; and the
bachelor's part ends with the last course that counts toward it, not the last course its lists name
(validator: Midhat's part, changed by Samantha)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from degree_planner_backend.data_loader import refresh_database
from degree_planner_backend.plan_models import Plan, PlannedCourse, Semester, Student, Summary
from degree_planner_backend.validator import check_plan

CS_ELECTIVES = ["CSCI403", "CSCI404", "CSCI561", "CSCI562", "CSCI564"]


@pytest.fixture
def connection(tmp_path: Path) -> sqlite3.Connection:
    programs = [
        {
            "program_id": "t-bs",
            "name": "Test Bachelor's",
            "degree_level": "bachelor",
            "catalog_year": "2026-2027",
            "total_credits_required": 3,
            "requirement_groups": [
                {"group_id": "core", "label": "Core", "kind": "all", "courses": ["HASS400"]},
                {"group_id": "cs-electives", "label": "CS Electives", "kind": "choose_credits",
                 "courses": CS_ELECTIVES, "credits_required": 6},
                {"group_id": "free-electives", "label": "Free Electives", "kind": "choose_credits",
                 "credits_required": 6},
            ],
        },
        {
            "program_id": "t-ms",
            "name": "Test Non-Thesis M.S.",
            "degree_level": "master",
            "catalog_year": "2026-2027",
            "total_credits_required": 6,
            "thesis_based": False,
            "requirement_groups": [
                {"group_id": "core", "label": "Core", "kind": "all", "courses": ["CSCI561", "CSCI564"]},
                {"group_id": "electives", "label": "Electives", "kind": "choose_credits", "credits_required": 6},
                {"group_id": "project", "label": "Project", "kind": "choose_credits",
                 "courses": ["CSCI700"], "credits_required": 6},
            ],
            "double_counts_with": [
                {"program_id": "t-bs", "shared_courses": ["CSCI561", "CSCI564"], "shared_credit_limit": 6}
            ],
        },
        {
            "program_id": "t-combined",
            "name": "Test Combined",
            "degree_level": "combined",
            "catalog_year": "2026-2027",
            "total_credits_required": 9,
            "requirement_groups": [],
            "combines": ["t-bs", "t-ms"],
        },
    ]
    (tmp_path / "programs.json").write_text(json.dumps({"programs": programs}))
    conn = sqlite3.connect(":memory:")
    assert refresh_database(tmp_path, conn).ok
    return conn


def _plan(program_ids: list[str], semesters: list[list[str]], degree_level: str = "combined") -> Plan:
    plan_semesters = [
        Semester(
            semester_id=f"s{i}",
            label=f"Fall {2026 + i}",
            courses=[
                PlannedCourse(
                    course_id=f"s{i}-{code}", code=code, title=code,
                    credits=6.0 if code == "CSCI700" else 3.0, status="planned",
                )
                for code in codes
            ],
        )
        for i, codes in enumerate(semesters)
    ]
    return Plan(
        student=Student(degree_level=degree_level, programs=program_ids, catalog_year="2026-2027"),
        semesters=plan_semesters,
        summary=Summary(total_credits=0, total_credits_required=0, requirements_met=False),
    )


def _programs_for(result: Plan, course_id: str) -> set[str]:
    return {entry.program_id for entry in result.counts_toward.get(course_id, [])}


def test_free_electives_take_undergraduate_courses_before_graduate_ones(connection: sqlite3.Connection) -> None:
    # Alphabetically CSCI562 and CSCI568 come before GEOL101 and GEOL102; the old order filled the
    # bachelor's free electives with them and counted 12 more credits toward both degrees.
    plan = _plan(["t-combined"], [
        ["HASS400", "CSCI403", "CSCI404", "GEOL101", "GEOL102", "CSCI561"],
        ["CSCI564", "CSCI562", "CSCI568", "CSCI700"],
    ])

    result = check_plan(connection, plan)

    assert _programs_for(result, "s0-GEOL101") == {"t-bs"}
    assert _programs_for(result, "s1-CSCI562") == {"t-ms"}
    assert _programs_for(result, "s1-CSCI568") == {"t-ms"}
    assert not [f for f in result.flags if f.type == "double_count_exceeded"]


def test_declared_shared_courses_fill_bachelor_s_electives_before_other_graduate_courses(
    connection: sqlite3.Connection,
) -> None:
    # CS electives need 6 credits and only CSCI403 is undergraduate. In list order CSCI562 comes
    # before CSCI564 (CSCI561 is left out so the two are compared); the declared shared course
    # CSCI564 is used instead. (The master's core then misses CSCI561, which this test ignores.)
    plan = _plan(["t-combined"], [
        ["HASS400", "CSCI403", "GEOL101", "GEOL102", "CSCI564"],
        ["CSCI562", "CSCI568", "CSCI700"],
    ])

    result = check_plan(connection, plan)

    assert {e.group_id for e in result.counts_toward["s0-CSCI564"] if e.program_id == "t-bs"} == {"cs-electives"}
    assert "t-bs" not in _programs_for(result, "s1-CSCI562")
    assert not [f for f in result.flags if f.type == "double_count_exceeded"]


def test_a_listed_graduate_course_that_does_not_count_does_not_keep_the_bachelor_s_open(
    connection: sqlite3.Connection,
) -> None:
    # CSCI562 is on the bachelor's elective list but the bachelor's is already full, so it counts
    # only toward the master's: the bachelor's ends in semester 0 and CSCI700 in semester 1 is fine.
    plan = _plan(["t-combined"], [
        ["HASS400", "CSCI403", "CSCI404", "GEOL101", "GEOL102", "CSCI561"],
        ["CSCI564", "CSCI562", "CSCI568", "CSCI700"],
    ])

    result = check_plan(connection, plan)

    assert not [f for f in result.flags if f.type == "ineligible_course"]


def test_700_level_is_still_flagged_while_a_counted_bachelor_s_course_comes_later(
    connection: sqlite3.Connection,
) -> None:
    plan = _plan(["t-combined"], [
        ["CSCI403", "CSCI404", "GEOL101", "GEOL102", "CSCI561", "CSCI564", "CSCI700"],
        ["HASS400", "CSCI562", "CSCI568"],
    ])

    result = check_plan(connection, plan)

    ineligible = [f for f in result.flags if f.type == "ineligible_course"]
    assert [f.course_id for f in ineligible] == ["s0-CSCI700"]


def test_a_plan_that_really_over_shares_is_still_flagged(connection: sqlite3.Connection) -> None:
    # No undergraduate electives at all: the bachelor's needs graduate courses for 12 credits, 6
    # more than the cap.
    plan = _plan(["t-combined"], [
        ["HASS400", "CSCI561", "CSCI564"],
        ["CSCI562", "CSCI568", "CSCI700"],
    ])

    result = check_plan(connection, plan)

    exceeded = [f for f in result.flags if f.type == "double_count_exceeded"]
    assert len(exceeded) == 1
    assert "12.0 credits" in exceeded[0].message


def test_a_bachelor_s_outside_a_combined_program_keeps_the_old_fill_order(connection: sqlite3.Connection) -> None:
    plan = _plan(["t-bs"], [["HASS400", "CSCI403", "CSCI404", "CSCI562", "GEOL101", "GEOL102"]], degree_level="bachelor")

    result = check_plan(connection, plan)

    free = {cid for cid, entries in result.counts_toward.items() if any(e.group_id == "free-electives" for e in entries)}
    assert free == {"s0-CSCI562", "s0-GEOL101"}
