"""Tests for agent/baseline.py, the one-call baseline for the eval (agent/eval: Samantha).
Claude Code is replaced by a fake runner that returns a scripted answer: no model, no login, no cost."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from degree_planner_backend.agent import baseline
from degree_planner_backend.agent.checker import CheckerVerdict
from degree_planner_backend.agent.loop import ClaudeRun
from degree_planner_backend.agent.request_models import AgentRequest, Usage
from degree_planner_backend.data_loader import refresh_database

# A combined program whose two parts hold the requirements, so the prompt must follow combines.
# TEST102 needs PREP100, which no program lists: the prompt must still give its catalog line.
PROGRAMS = [
    {"program_id": "tiny-combined", "name": "Tiny Combined", "degree_level": "combined", "catalog_year": "2026-2027",
     "total_credits_required": 6, "requirement_groups": [], "combines": ["tiny-bs", "tiny-ms"]},
    {"program_id": "tiny-bs", "name": "Tiny BS", "degree_level": "bachelor", "catalog_year": "2026-2027",
     "total_credits_required": 6,
     "requirement_groups": [{"group_id": "core", "label": "Core", "kind": "all", "courses": ["TEST101", "TEST102"]}]},
    {"program_id": "tiny-ms", "name": "Tiny MS", "degree_level": "master", "catalog_year": "2026-2027",
     "total_credits_required": 3,
     "requirement_groups": [{"group_id": "grad", "label": "Graduate core", "kind": "all", "courses": ["TEST501"]}]},
]


def make_course(code: str, **extra: object) -> dict:
    return {"code": code, "subject": code[:4], "number": code[4:], "title": f"Test course {code}", "credits": 3.0,
            "description": "Made-up course for tests.", "catalog_year": "2026-2027"} | extra


COURSES = [
    make_course("PREP100", credits=1.0),
    make_course("TEST101"),
    make_course("TEST102", prerequisites={"type": "course", "code": "PREP100"}),
    make_course("TEST501", prerequisites={"type": "course", "code": "TEST101"}),
]


@pytest.fixture
def connection(tmp_path: Path) -> sqlite3.Connection:
    (tmp_path / "data.json").write_text(json.dumps({"courses": COURSES, "programs": PROGRAMS[1:2]}))
    conn = sqlite3.connect(":memory:")
    refresh_database(tmp_path, conn)
    return conn


@pytest.fixture
def combined_connection(tmp_path: Path) -> sqlite3.Connection:
    (tmp_path / "data.json").write_text(json.dumps({"courses": COURSES, "programs": PROGRAMS}))
    conn = sqlite3.connect(":memory:")
    refresh_database(tmp_path, conn)
    return conn


def make_request(programs: list[str] = ["tiny-bs"], level: str = "bachelor") -> AgentRequest:
    return AgentRequest.model_validate({
        "student": {"degree_level": level, "programs": programs, "catalog_year": "2026-2027"},
        "semesters": 2, "start_term": "Fall 2026"})


def answer(semesters: list[list[str]], explanation: str = "Here is your plan.") -> str:
    labels = ["Fall 2026", "Spring 2027"]
    plan = {"semesters": [{"label": l, "courses": c} for l, c in zip(labels, semesters)], "explanation": explanation}
    return f"I checked the prerequisites.\n\n```json\n{json.dumps(plan)}\n```"


def claude_result(text: str, subtype: str = "success") -> dict:
    return {"type": "result", "subtype": subtype, "is_error": subtype != "success", "result": text, "num_turns": 1,
            "usage": {"input_tokens": 9000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                      "output_tokens": 800}}


class FakeClaude:
    def __init__(self, text: str = "", result: dict | None = None, timed_out: bool = False) -> None:
        self.result = None if timed_out else (result or claude_result(text))
        self.timed_out = timed_out
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, command: list[str], first_message: str, cwd: Path) -> ClaudeRun:
        self.calls.append((command, first_message))
        return ClaudeRun(result=self.result, timed_out=self.timed_out)


# --- the call ---------------------------------------------------------------------------------


def test_the_call_has_no_tools_one_turn_and_the_agents_model() -> None:
    cmd = baseline.command()
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--mcp-config" not in cmd and "--strict-mcp-config" in cmd
    assert "--allowedTools" not in cmd
    assert cmd[cmd.index("--max-turns") + 1] == "1"
    assert cmd[cmd.index("--model") + 1] == baseline.loop.MODEL == "claude-sonnet-5-5"
    assert cmd[cmd.index("--effort") + 1] == baseline.loop.EFFORT
    assert cmd[cmd.index("--system-prompt") + 1] == baseline.SYSTEM_PROMPT


def test_the_system_prompt_asks_for_the_json_plan_and_names_no_tool() -> None:
    assert "```json" in baseline.SYSTEM_PROMPT
    for tool in ("check_plan", "search_catalog", "get_prerequisites", "get_program_requirements", "submit_summary"):
        assert tool not in baseline.SYSTEM_PROMPT


# --- the prompt -------------------------------------------------------------------------------


def test_the_prompt_holds_the_request_the_requirements_and_the_catalog(connection) -> None:
    prompt = baseline.build_prompt(connection, make_request())
    assert '"Fall 2026", "Spring 2027"' in prompt
    assert '"program_id": "tiny-bs"' in prompt
    assert "TEST101: Test course TEST101; 3 credits; prerequisites: none" in prompt
    assert "TEST102: Test course TEST102; 3 credits; prerequisites: PREP100" in prompt
    # Not listed by any program, but TEST102 needs it first.
    assert "PREP100: Test course PREP100; 1 credits; prerequisites: none" in prompt
    # Not listed and not needed by a listed course.
    assert "TEST501" not in prompt


def test_the_prompt_follows_combines_to_both_parts(combined_connection) -> None:
    prompt = baseline.build_prompt(combined_connection, make_request(["tiny-combined"], "combined"))
    for program_id in ("tiny-combined", "tiny-bs", "tiny-ms"):
        assert f'"program_id": "{program_id}"' in prompt
    assert "Program requirements (3)" in prompt
    assert "TEST501: Test course TEST501" in prompt


def test_a_listed_code_missing_from_the_catalog_is_said_so(tmp_path: Path) -> None:
    program = PROGRAMS[1] | {"requirement_groups": [
        {"group_id": "core", "label": "Core", "kind": "all", "courses": ["TEST101", "GONE999"]}]}
    (tmp_path / "data.json").write_text(json.dumps({"courses": COURSES, "programs": [program]}))
    conn = sqlite3.connect(":memory:")
    refresh_database(tmp_path, conn)
    assert "GONE999: not in the catalog data" in baseline.build_prompt(conn, make_request())


# --- the answer -------------------------------------------------------------------------------


def test_a_good_answer_becomes_a_validated_ok_plan(connection) -> None:
    fake = FakeClaude(answer([["PREP100", "TEST101"], ["TEST102"]], "Your plan."))
    response = baseline.run_baseline(connection, make_request(), fake)
    assert response.status == "ok", response.problems
    assert [[c.code for c in s.courses] for s in response.plan.semesters] == [["PREP100", "TEST101"], ["TEST102"]]
    assert response.explanation == "Your plan."
    assert response.usage == Usage(input_tokens=9000, output_tokens=800, steps=1)
    assert len(fake.calls) == 1


def test_a_broken_prerequisite_is_caught_by_the_validator(connection) -> None:
    fake = FakeClaude(answer([["TEST101", "TEST102"], ["PREP100"]]))
    response = baseline.run_baseline(connection, make_request(), fake)
    assert response.status == "cannot_work"
    assert response.plan is not None
    assert any(f.type == "broken_prerequisite" and f.severity == "error" for f in response.plan.flags)


def test_a_missing_requirement_cannot_work(connection) -> None:
    response = baseline.run_baseline(connection, make_request(), FakeClaude(answer([["TEST101"], []])))
    assert response.status == "cannot_work"
    assert baseline.loop.NOT_MET_PROBLEM in response.problems


def test_the_last_json_block_is_the_plan() -> None:
    text = 'Draft:\n```json\n{"semesters": []}\n```\nFixed:\n```json\n{"semesters": [{"label": "Fall 2026", "courses": ["A"]}]}\n```'
    plan, _ = baseline.parse_answer(text)
    assert plan == {"semesters": [{"label": "Fall 2026", "courses": ["A"]}]}


def test_without_an_explanation_field_the_text_before_the_block_explains() -> None:
    plan, explanation = baseline.parse_answer('Plan below.\n```json\n{"semesters": []}\n```')
    assert plan == {"semesters": []} and explanation == "Plan below."


def test_an_answer_with_no_json_plan_cannot_work(connection) -> None:
    response = baseline.run_baseline(connection, make_request(), FakeClaude("Take TEST101, then TEST102."))
    assert response.status == "cannot_work" and response.plan is None
    assert response.problems == (baseline.NO_PLAN_PROBLEM,)
    assert response.explanation == "Take TEST101, then TEST102."


def test_a_plan_with_a_bad_course_entry_cannot_work(connection) -> None:
    text = '```json\n{"semesters": [{"label": "Fall 2026", "courses": ["not a code"]}]}\n```'
    response = baseline.run_baseline(connection, make_request(), FakeClaude(text))
    assert response.status == "cannot_work" and response.plan is None
    assert response.problems[0].startswith("The baseline's plan could not be read")


def test_a_timeout_and_an_api_error_are_stopped_runs(connection) -> None:
    timed_out = baseline.run_baseline(connection, make_request(), FakeClaude(timed_out=True))
    assert timed_out.problems == (baseline.TIMEOUT_PROBLEM,)
    errored = baseline.run_baseline(connection, make_request(),
                                    FakeClaude(result=claude_result("usage limit reached", subtype="error_during_execution")))
    assert errored.problems == (baseline.STOPPED_PROBLEM,)
    assert errored.explanation == baseline.NO_EXPLANATION  # Claude Code's own message is not shown


# --- through the eval runner ------------------------------------------------------------------


def test_main_runs_the_examples_and_saves_to_its_own_folder(tmp_path: Path, monkeypatch) -> None:
    examples = tmp_path / "examples"
    examples.mkdir()
    (examples / "ex1.json").write_text(json.dumps({
        "id": 1, "name": "one", "difficulty": "simple", "request": make_request().model_dump(mode="json"),
        "also_must": [{"type": "not_planned", "codes": ["HNRS105"]}]}))
    data = tmp_path / "data"
    data.mkdir()
    (data / "data.json").write_text(json.dumps({"courses": COURSES, "programs": PROGRAMS[1:2]}))
    db = tmp_path / "catalog.db"
    conn = sqlite3.connect(db)
    refresh_database(data, conn)
    conn.close()
    monkeypatch.setattr(baseline, "RESULTS_DIR", tmp_path / "results" / "baseline")

    def check(_conn, _example, _response):
        return CheckerVerdict(status="works", summary="s", findings=(), pages_read=("https://catalog.mines.edu/",),
                              usage=Usage(input_tokens=5, output_tokens=1, steps=1))

    lines: list[str] = []
    fake = FakeClaude(answer([["PREP100", "TEST101"], ["TEST102"]]))
    code = baseline.main(["--db", str(db), "--examples-dir", str(examples)], runner=fake, check=check,
                         out=lines.append)
    assert code == 0, lines
    assert "Passed: 1 of 1 runs" in "\n".join(lines)
    (folder,) = (tmp_path / "results" / "baseline").iterdir()
    record = json.loads((folder / "ex1-run1.json").read_text())
    assert record["outcome"] == "pass"
    assert record["agent"]["usage"] == {"input_tokens": 9000, "output_tokens": 800, "steps": 1}
