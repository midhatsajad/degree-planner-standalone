"""The chatbot eval examples (backend/eval/chat-examples/) load strictly, and each board is set up the
way its scenario says, checked with the real validator and the real catalog data, so an example
never asks for something the data makes impossible (or trivially true)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from degree_planner_backend.agent.chat_eval_checks import (
    CHAT_EXAMPLES_DIR,
    ChatCheck,
    ChatExample,
    load_chat_examples,
)
from degree_planner_backend.data_loader import refresh_database
from degree_planner_backend.lookups import get_course, get_program
from degree_planner_backend.plan_models import Plan, PlannedCourse
from degree_planner_backend.validator import check_plan

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_JSON = CHAT_EXAMPLES_DIR / "chat1-swap-course.json"


@pytest.fixture(scope="module")
def connection(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    data = tmp_path_factory.mktemp("data")
    for path in (REPO_ROOT / "data" / "json").glob("*.json"):
        shutil.copy(path, data / path.name)
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    assert refresh_database(data, conn).ok
    return conn


@pytest.fixture(scope="module")
def examples() -> dict[int, ChatExample]:
    return {e.id: e for e in load_chat_examples()}


def _errors(connection: sqlite3.Connection, plan: Plan) -> list[str]:
    checked = check_plan(connection, plan)
    return [f.message for f in checked.flags if f.severity == "error" and not f.overridden]


def _edited(connection: sqlite3.Connection, plan: Plan, *, remove: tuple[str, str] | None = None,
            add: tuple[str, str] | None = None) -> Plan:
    """The plan with one course removed from and/or added to a semester (by label)."""
    data = plan.model_dump(by_alias=True)
    for semester in data["semesters"]:
        if remove and semester["label"] == remove[1]:
            semester["courses"] = [c for c in semester["courses"] if c["code"] != remove[0]]
        if add and semester["label"] == add[1]:
            course = get_course(connection, add[0], plan.student.catalog_year)
            semester["courses"].append(PlannedCourse(
                course_id=f"{semester['semester_id']}-{add[0].lower()}", code=add[0], title=course.title,
                credits=course.credits, status="planned").model_dump())
    return Plan.model_validate(data)


def _semester(plan: Plan, label: str) -> list[str]:
    return [c.code for s in plan.semesters if s.label == label for c in s.courses]


# ------------------------------------------------------------------------------------- loading

def test_the_five_examples_load(examples: dict[int, ChatExample]) -> None:
    assert sorted(examples) == [1, 2, 3, 4, 5]


def test_every_check_type_is_documented_in_the_readme() -> None:
    readme = (CHAT_EXAMPLES_DIR / "README.md").read_text(encoding="utf-8")
    types = [arg.model_fields["type"].annotation.__args__[0] for arg in ChatCheck.__origin__.__args__]
    assert types
    for check_type in types:
        assert f"`{check_type}`" in readme, check_type


def test_an_unknown_check_type_is_an_error(tmp_path: Path) -> None:
    data = json.loads(EXAMPLE_JSON.read_text())
    data["checks"].append({"type": "looks_good"})
    (tmp_path / "bad.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        load_chat_examples(tmp_path)


def test_a_label_not_on_the_board_is_an_error(tmp_path: Path) -> None:
    data = json.loads(EXAMPLE_JSON.read_text())
    data["checks"].append({"type": "semester_credits", "label": "Fall 2040", "max": 18})
    (tmp_path / "bad.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Fall 2040"):
        load_chat_examples(tmp_path)


def test_duplicate_ids_are_an_error(tmp_path: Path) -> None:
    shutil.copy(EXAMPLE_JSON, tmp_path / "a.json")
    shutil.copy(EXAMPLE_JSON, tmp_path / "b.json")
    with pytest.raises(ValueError, match="duplicate"):
        load_chat_examples(tmp_path)


# ------------------------------------------------------------------- each board fits its scenario

def test_every_board_passes_the_validator_as_sent(connection: sqlite3.Connection, examples: dict[int, ChatExample]) -> None:
    for example in examples.values():
        assert _errors(connection, example.request.plan) == [], example.name


def test_example_1_the_swap_is_a_cs_elective_that_keeps_the_plan_valid(
    connection: sqlite3.Connection, examples: dict[int, ChatExample],
) -> None:
    plan = examples[1].request.plan
    assert "CSCI475" in _semester(plan, "Fall 2029")
    electives = next(g for g in get_program(connection, "cs-bs-general-track", "2026-2027").requirement_groups
                     if g.group_id == "cs-electives")
    assert "CSCI446" in (electives.courses or [])
    swapped = _edited(connection, plan, remove=("CSCI475", "Fall 2029"), add=("CSCI446", "Fall 2029"))
    assert _errors(connection, swapped) == []


def test_example_2_spring_2027_has_17_credits_and_can_be_made_lighter(
    connection: sqlite3.Connection, examples: dict[int, ChatExample],
) -> None:
    plan = examples[2].request.plan
    assert next(s for s in plan.semesters if s.label == "Spring 2027").total_credits == 17
    # Moving HASS215 (no prerequisites) to Fall 2028 (15 credits) is one valid answer.
    moved = _edited(connection, _edited(connection, plan, remove=("HASS215", "Spring 2027")), add=("HASS215", "Fall 2028"))
    assert _errors(connection, moved) == []


def test_example_3_hass401_has_an_open_exception(connection: sqlite3.Connection, examples: dict[int, ChatExample]) -> None:
    plan = examples[3].request.plan
    checked = check_plan(connection, plan)
    open_exceptions = [f for f in checked.flags if f.type == "exception_claimed" and not f.overridden]
    assert [f.course_id for f in open_exceptions] == ["sem-7-hass401"]
    assert "HASS301" not in {c.code for s in plan.semesters for c in s.courses}


def test_example_4_moving_csci442_to_spring_2027_breaks_its_prerequisite(
    connection: sqlite3.Connection, examples: dict[int, ChatExample],
) -> None:
    plan = examples[4].request.plan
    moved = _edited(connection, _edited(connection, plan, remove=("CSCI442", "Fall 2028")), add=("CSCI442", "Spring 2027"))
    checked = check_plan(connection, moved)
    broken = [f for f in checked.flags if f.type == "broken_prerequisite"]
    assert [f.course_id for f in broken] == ["sem-2-csci442"]


def test_example_5_some_cs_elective_fits_in_spring_2030(connection: sqlite3.Connection, examples: dict[int, ChatExample]) -> None:
    plan = examples[5].request.plan
    on_board = {c.code for s in plan.semesters for c in s.courses}
    electives = next(g for g in get_program(connection, "cs-bs-general-track", "2026-2027").requirement_groups
                     if g.group_id == "cs-electives")
    fitting = []
    for code in electives.courses or []:
        if code in on_board or not code.startswith("CSCI4"):
            continue
        try:
            credits = get_course(connection, code, "2026-2027").credits
        except Exception:
            continue
        if credits > 3:
            continue
        if _errors(connection, _edited(connection, plan, add=(code, "Spring 2030"))) == []:
            fitting.append(code)
    assert fitting, "no CS elective can be added to Spring 2030 without an error"
