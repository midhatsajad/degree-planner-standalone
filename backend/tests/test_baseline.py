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

# A combined program with two parts, and TEST102 needing PREP100 (which no program lists): the
# validator knows all of this, and the baseline's prompt must give the model none of it.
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


def allowed_tools(cmd: list[str]) -> list[str]:
    start = cmd.index("--allowedTools") + 1
    return cmd[start:cmd.index("--setting-sources")]


def test_the_call_has_only_the_pdf_tools_and_the_agents_model_and_turn_limit(tmp_path: Path) -> None:
    cmd = baseline.command(tmp_path / "mcp.json")
    assert cmd[cmd.index("--tools") + 1] == ""  # no built-in tools: no files, shell or web
    assert "--strict-mcp-config" in cmd and cmd[cmd.index("--mcp-config") + 1] == str(tmp_path / "mcp.json")
    assert allowed_tools(cmd) == ["mcp__catalog__list_pdfs", "mcp__catalog__search_pdfs", "mcp__catalog__read_pdf_pages"]
    assert cmd[cmd.index("--max-turns") + 1] == str(baseline.loop.STEP_LIMIT) == "25"
    assert cmd[cmd.index("--model") + 1] == baseline.loop.MODEL == "claude-sonnet-5-5"
    assert cmd[cmd.index("--effort") + 1] == baseline.loop.EFFORT
    assert cmd[cmd.index("--system-prompt") + 1] == baseline.SYSTEM_PROMPT


def test_the_system_prompt_asks_for_the_json_plan_and_names_no_tool() -> None:
    assert "```json" in baseline.SYSTEM_PROMPT
    for tool in ("check_plan", "search_catalog", "get_prerequisites", "get_program_requirements", "submit_summary"):
        assert tool not in baseline.SYSTEM_PROMPT


# --- the prompt -------------------------------------------------------------------------------


def test_the_prompt_is_only_what_the_setup_page_asks_for(connection) -> None:
    prompt = baseline.build_prompt(connection, make_request())
    assert "I want a bachelor's degree." in prompt
    assert "My programs: Tiny BS." in prompt  # the name the setup page shows, not the id
    assert "starting in Fall 2026 and want to finish in 2 semesters, with no summer semesters" in prompt
    assert "I haven't completed any courses yet." in prompt
    assert '["Fall 2026", "Spring 2027"]' in prompt
    # Nothing from our data or rules: no requirements, no course titles, credits or prerequisites.
    for leaked in ("tiny-bs", "Core", "TEST101", "TEST102", "PREP100", "Test course", "prerequisite", "18 credits"):
        assert leaked not in prompt


def test_the_prompt_names_every_program_and_the_degree_level(combined_connection) -> None:
    prompt = baseline.build_prompt(combined_connection, make_request(["tiny-combined"], "combined"))
    assert "I want a combined bachelor's and master's degree." in prompt
    assert "My programs: Tiny Combined." in prompt
    # The parts a combined program combines are not looked up for the model.
    assert "Tiny BS" not in prompt and "Tiny MS" not in prompt


def test_the_prompt_lists_the_transcript_and_summers(connection) -> None:
    request = AgentRequest.model_validate({
        "student": {"degree_level": "bachelor", "programs": ["tiny-bs"], "catalog_year": "2026-2027",
                    "completed_courses": [
                        {"code": "MATH111", "credits": 4, "term": "Fall 2025"},
                        {"code": "FREE1XX", "credits": 3, "term": "transfer", "transfer_from": "Front Range",
                         "title": "Art History"},
                        {"code": "CSCI128", "credits": 3, "term": "Spring 2026", "in_progress": True}]},
        "semesters": 3, "start_term": "Fall 2026", "include_summers": True})
    prompt = baseline.build_prompt(connection, request)
    assert "- MATH111 (4 credits, Fall 2025)" in prompt
    assert "- FREE1XX Art History (3 credits, transferred from Front Range)" in prompt
    assert "- CSCI128 (3 credits, Spring 2026, in progress)" in prompt
    assert "including summers" in prompt
    assert '["Fall 2026", "Spring 2027", "Summer 2027"]' in prompt


def test_an_unknown_program_id_is_shown_as_is(connection) -> None:
    assert baseline.program_name(connection, "no-such-program", "2026-2027") == "no-such-program"


def test_the_system_prompt_holds_only_the_pdf_tools_and_the_answer_format() -> None:
    for rule in ("credit", "prerequisite", "requirement", "combined", "minor", "summer", "lookup_courses"):
        assert rule not in baseline.SYSTEM_PROMPT
    assert "list_pdfs, search_pdfs and read_pdf_pages" in baseline.SYSTEM_PROMPT


def test_the_mcp_server_is_only_the_catalog_pdfs_without_lookup_courses() -> None:
    config = baseline.mcp_config()
    assert list(config["mcpServers"]) == ["catalog"]
    args = config["mcpServers"]["catalog"]["args"]
    assert args[:2] == ["-m", "degree_planner_backend.agent.catalog_pdf_server"]
    assert args[args.index("--root") + 1] == str(baseline.catalog_pdf_server.DATA_DIR)
    assert args[args.index("--tools") + 1] == "list_pdfs,search_pdfs,read_pdf_pages"


def test_the_run_gets_the_config_file_it_names(connection) -> None:
    seen = {}

    def runner(cmd, message, cwd):
        seen["config"] = json.loads(Path(cmd[cmd.index("--mcp-config") + 1]).read_text())
        return ClaudeRun(result=claude_result(answer([["PREP100", "TEST101"], ["TEST102"]])))
    assert baseline.run_baseline(connection, make_request(), runner).status == "ok"
    assert seen["config"] == baseline.mcp_config()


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


def test_the_turn_limit_is_a_stopped_run(connection) -> None:
    response = baseline.run_baseline(connection, make_request(),
                                     FakeClaude(result=claude_result("", subtype="error_max_turns")))
    assert response.problems == (baseline.STEP_LIMIT_PROBLEM,)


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


# --- the raw answer in each run's record --------------------------------------------------------


def eval_setup(tmp_path: Path) -> dict[str, Path]:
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
    return {"examples": examples, "db": db, "results": tmp_path / "results"}


def run_main(setup: dict[str, Path], runner, *args: str) -> list[dict]:
    lines: list[str] = []
    code = baseline.main(["--db", str(setup["db"]), "--examples-dir", str(setup["examples"]),
                          "--results-dir", str(setup["results"]), *args], runner=runner, out=lines.append)
    assert code == 0, lines
    (folder,) = setup["results"].iterdir()
    return [json.loads(p.read_text()) for p in sorted(folder.glob("ex1-run*.json"))]


def test_a_thrown_out_plan_still_keeps_the_raw_answer(tmp_path: Path) -> None:
    text = 'Here it is.\n```json\n{"semesters": [{"label": "Fall 2026", "courses": ["TEST101", "S&W"]}]}\n```'
    (record,) = run_main(eval_setup(tmp_path), FakeClaude(text), "--no-checker")
    assert record["outcome"] == "fail" and record["response"]["plan"] is None
    assert record["raw_answer"] == text
    assert record["raw_json"] == '{"semesters": [{"label": "Fall 2026", "courses": ["TEST101", "S&W"]}]}'


def test_a_run_without_an_answer_records_none_not_the_previous_answer(tmp_path: Path) -> None:
    answers = iter([FakeClaude(answer([["PREP100", "TEST101"], ["TEST102"]])), FakeClaude(timed_out=True)])

    def runner(cmd, message, cwd):
        return next(answers)(cmd, message, cwd)
    first, second = run_main(eval_setup(tmp_path), runner, "--no-checker", "--runs", "2")
    assert first["raw_json"] is not None and "TEST102" in first["raw_answer"]
    assert second["raw_answer"] is None and second["raw_json"] is None
