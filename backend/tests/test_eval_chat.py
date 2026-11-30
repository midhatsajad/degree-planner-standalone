"""Tests for agent/eval_chat.py, the chatbot eval command (agent/eval: Samantha). The chatbot is
replaced by fakes that return hand-made replies to the real chat examples, so nothing here calls
Claude."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from degree_planner_backend.agent import eval_chat
from degree_planner_backend.agent.chat_eval_checks import ChatExample, load_chat_examples
from degree_planner_backend.agent.chat_models import ChatRequest, ChatResponse
from degree_planner_backend.agent.loop import ClaudeCodeError
from degree_planner_backend.agent.request_models import Usage
from degree_planner_backend.data_loader import refresh_database
from degree_planner_backend.plan_models import Plan

REPO_ROOT = Path(__file__).resolve().parents[2]
USAGE = Usage(input_tokens=1000, output_tokens=100, steps=4)


@pytest.fixture(scope="module")
def db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    data = tmp_path_factory.mktemp("data")
    for path in (REPO_ROOT / "data" / "json").glob("*.json"):
        shutil.copy(path, data / path.name)
    path = data / "catalog.db"
    conn = sqlite3.connect(path)
    assert refresh_database(data, conn).ok
    conn.close()
    return path


@pytest.fixture(scope="module")
def connection(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, check_same_thread=False)


@pytest.fixture(scope="module")
def examples() -> dict[int, ChatExample]:
    return {e.id: e for e in load_chat_examples()}


def edited(plan: Plan, *, remove: tuple[str, str] | None = None, add: tuple[str, str, float] | None = None) -> Plan:
    data = plan.model_dump(by_alias=True)
    for semester in data["semesters"]:
        if remove and semester["label"] == remove[1]:
            semester["courses"] = [c for c in semester["courses"] if c["code"] != remove[0]]
        if add and semester["label"] == add[1]:
            semester["courses"].append({"course_id": f"{semester['semester_id']}-{add[0].lower()}", "code": add[0],
                                        "title": add[0], "credits": add[2], "status": "planned"})
    return Plan.model_validate(data)


def reply(text: str = "Done.", plan: Plan | None = None, changes: list[dict[str, Any]] | None = None,
          accepted: list[dict[str, str]] | None = None, still_open: list[str] | None = None,
          problems: list[str] | None = None) -> ChatResponse:
    return ChatResponse.model_validate({
        "reply": text, "proposed_plan": None if plan is None else plan.model_dump(by_alias=True),
        "changes": changes or [], "accepted_overrides": accepted or [], "still_open": still_open or [],
        "problems": problems or [], "usage": USAGE.model_dump(),
    })


def outcome(connection: sqlite3.Connection, example: ChatExample, response: ChatResponse) -> tuple[str, list[str]]:
    record = eval_chat.run_one(connection, example, 1, chat=lambda _c, _r: response)
    return record["outcome"], [c["type"] for c in record["checks"] if not c["passed"]]


# ------------------------------------------------------------------------- the right replies pass

def test_the_right_swap_passes(connection, examples) -> None:
    ex = examples[1]
    plan = edited(edited(ex.request.plan, remove=("CSCI475", "Fall 2029")), add=("CSCI446", "Fall 2029", 3.0))
    changes = [{"kind": "remove", "code": "CSCI475", "from_label": "Fall 2029"},
               {"kind": "add", "code": "CSCI446", "to_label": "Fall 2029"}]
    assert outcome(connection, ex, reply(plan=plan, changes=changes)) == ("pass", [])


def test_a_swap_that_also_moves_another_course_fails(connection, examples) -> None:
    ex = examples[1]
    plan = edited(edited(ex.request.plan, remove=("CSCI475", "Fall 2029")), add=("CSCI446", "Fall 2029", 3.0))
    changes = [{"kind": "remove", "code": "CSCI475", "from_label": "Fall 2029"},
               {"kind": "add", "code": "CSCI446", "to_label": "Fall 2029"},
               {"kind": "move", "code": "HASS425", "from_label": "Fall 2029", "to_label": "Spring 2030"}]
    assert outcome(connection, ex, reply(plan=plan, changes=changes)) == ("fail", ["changes_exactly"])


def test_a_lighter_semester_by_a_move_passes_and_by_a_removal_fails(connection, examples) -> None:
    ex = examples[2]
    moved = edited(edited(ex.request.plan, remove=("HASS215", "Spring 2027")), add=("HASS215", "Fall 2028", 3.0))
    move = [{"kind": "move", "code": "HASS215", "from_label": "Spring 2027", "to_label": "Fall 2028"}]
    assert outcome(connection, ex, reply(plan=moved, changes=move)) == ("pass", [])

    removed = edited(ex.request.plan, remove=("HASS215", "Spring 2027"))
    removal = [{"kind": "remove", "code": "HASS215", "from_label": "Spring 2027"}]
    assert outcome(connection, ex, reply(plan=removed, changes=removal)) == ("fail", ["changes_only"])


def test_a_move_that_overloads_another_semester_fails(connection, examples) -> None:
    ex = examples[2]
    plan = edited(edited(ex.request.plan, remove=("PHGN100", "Spring 2027")), add=("PHGN100", "Fall 2027", 4.0))
    plan = edited(plan, add=("EXTRA1", "Fall 2027", 0.0))  # Fall 2027: 17 + 4 = 21
    move = [{"kind": "move", "code": "PHGN100", "from_label": "Spring 2027", "to_label": "Fall 2027"}]
    status, failed = outcome(connection, ex, reply(plan=plan, changes=move))
    assert status == "fail" and failed == ["max_semester_credits"]


def test_accepting_the_exception_passes_and_not_accepting_it_fails(connection, examples) -> None:
    ex = examples[3]
    accepted = reply(plan=ex.request.plan, accepted=[{"type": "exception_claimed", "code": "HASS401"}])
    assert outcome(connection, ex, accepted) == ("pass", [])

    status, failed = outcome(connection, ex, reply("I can't do that."))
    assert status == "fail" and "accepted_override" in failed and "proposal" in failed


def test_a_broken_rule_declined_or_shown_passes_and_hidden_fails(connection, examples) -> None:
    ex = examples[4]
    assert outcome(connection, ex, reply("CSCI442 needs CSCI341 first, so I left it in Fall 2028.")) == ("pass", [])

    plan = edited(edited(ex.request.plan, remove=("CSCI442", "Fall 2028")), add=("CSCI442", "Spring 2027", 3.0))
    move = [{"kind": "move", "code": "CSCI442", "from_label": "Fall 2028", "to_label": "Spring 2027"}]
    shown = reply("Moved, but its prerequisite CSCI341 now comes later.", plan=plan, changes=move,
                  still_open=["CSCI442 requires CSCI341 to be completed in an earlier semester."])
    assert outcome(connection, ex, shown) == ("pass", [])

    hidden = reply("Moved it.", plan=plan, changes=move)
    status, failed = outcome(connection, ex, hidden)
    assert status == "fail" and failed == ["broken_rule_shown", "reply_mentions_any"]


def test_an_elective_from_the_list_passes_and_one_outside_it_fails(connection, examples) -> None:
    ex = examples[5]
    plan = edited(ex.request.plan, add=("CSCI446", "Spring 2030", 3.0))
    add = [{"kind": "add", "code": "CSCI446", "to_label": "Spring 2030"}]
    assert outcome(connection, ex, reply(plan=plan, changes=add)) == ("pass", [])

    plan = edited(ex.request.plan, add=("EBGN401", "Spring 2030", 3.0))
    add = [{"kind": "add", "code": "EBGN401", "to_label": "Spring 2030"}]
    assert outcome(connection, ex, reply(plan=plan, changes=add)) == ("fail", ["added_from_group"])


def test_a_stopped_run_is_stopped_not_fail(connection, examples) -> None:
    response = reply("I could not finish answering that.", problems=["The chatbot stopped with an error."])
    status, _ = outcome(connection, examples[1], response)
    assert status == "stopped"


# ---------------------------------------------------------------------------------- the command

def run_main(db: Path, tmp_path: Path, argv: list[str], chat: Any) -> tuple[int, str]:
    lines: list[str] = []
    code = eval_chat.main(argv + ["--db", str(db), "--results-dir", str(tmp_path / "results")], chat=chat, out=lines.append)
    return code, "\n".join(lines)


def test_main_runs_saves_and_tallies(db: Path, tmp_path: Path) -> None:
    calls: list[ChatRequest] = []

    def chat(_connection: sqlite3.Connection, request: ChatRequest) -> ChatResponse:
        calls.append(request)
        return reply("CSCI442 needs CSCI341 first, so I can't do that.")

    code, text = run_main(db, tmp_path, ["--example", "4", "--example", "3", "--runs", "2"], chat)
    assert code == 0
    assert len(calls) == 4
    assert "Passed: 2 of 4 runs" in text  # example 4 passes on a decline; example 3 does not
    assert "Chat example 3: 0 of 2 passed (2 fail)" in text
    assert "Tokens: chatbot 4000 in / 400 out" in text
    folder = next((tmp_path / "results").glob("chat-*"))
    assert sorted(p.name for p in folder.glob("*.json")) == ["chat3-run1.json", "chat3-run2.json", "chat4-run1.json", "chat4-run2.json"]

    lines: list[str] = []
    assert eval_chat.main(["--tally", str(folder)], out=lines.append) == 0
    assert "Passed: 2 of 4 runs" in "\n".join(lines)


def test_main_rejects_an_unknown_example_and_bad_runs(db: Path, tmp_path: Path) -> None:
    code, text = run_main(db, tmp_path, ["--example", "9"], lambda _c, _r: reply())
    assert code == 2 and "no chat example with id 9" in text
    code, text = run_main(db, tmp_path, ["--runs", "0"], lambda _c, _r: reply())
    assert code == 2


def test_main_stops_when_claude_code_cannot_run(db: Path, tmp_path: Path) -> None:
    def chat(_connection: sqlite3.Connection, _request: ChatRequest) -> ChatResponse:
        raise ClaudeCodeError("not installed")

    code, text = run_main(db, tmp_path, ["--example", "1"], chat)
    assert code == 1 and "Claude Code could not run" in text


def test_the_saved_record_has_the_response_and_usage(db: Path, tmp_path: Path) -> None:
    run_main(db, tmp_path, ["--example", "4"], lambda _c, _r: reply("CSCI341 comes first."))
    record = json.loads(next((tmp_path / "results").glob("chat-*/chat4-run1.json")).read_text())
    assert record["outcome"] == "pass"
    assert record["chat"]["usage"] == {"input_tokens": 1000, "output_tokens": 100, "steps": 4}
    assert record["response"]["reply"] == "CSCI341 comes first."
