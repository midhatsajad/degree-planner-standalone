"""Baseline for the eval (plans/AGENT-PLAN.md, task "Baseline"; agent/eval: Samantha).

The simpler approach the agent is compared against: Sonnet 5.5 asked the way a student would ask it
without our app, able to read the official Mines catalog PDFs in data/ as a student could read them on
the web. The message holds only what the student gives on the setup page: degree level, programs (by
the names the page shows), catalog year, completed courses from the transcript, start term, number of
semesters and whether summers count. No program requirements, no catalog data and none of
planner.md's rules; no check_plan.

Its only tools are list_pdfs, search_pdfs and read_pdf_pages from catalog_pdf_server.py, started with
--tools so lookup_courses (the course CSVs) is neither listed nor callable. That server never reads
data/json, and the database is not reachable: no planner tools, no built-in tools (files, shell,
web). It has the agent's turn limit (planner.md maxTurns). The system prompt only says the PDFs can be
read and asks for the answer as JSON, so the eval can read the plan.

The model ends with a JSON plan. The baseline turns it into an AgentResponse
exactly as the agent's last plan is turned into one (loop._build_response: build_plan, then the
validator), so the eval scores both the same way.

Run it through the eval runner, with the same checks and checker as the agent; its results go to
backend/eval/results/baseline/<timestamp>/, apart from the agent's runs:

    uv run python -m degree_planner_backend.agent.baseline --example 1
    uv run python -m degree_planner_backend.agent.baseline --runs 3     # every example, three times

It accepts every eval-examples option (--no-checker, --tally and so on). This calls Claude Code for
real, on the signed-in account: one baseline run (up to MAX_TURNS turns) and one checker run per
example per run.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from degree_planner_backend import lookups
from degree_planner_backend.agent import catalog_pdf_server, eval_examples, loop, tools
from degree_planner_backend.agent.mcp_server import context_for
from degree_planner_backend.agent.request_models import EXPLANATION_MAX, AgentRequest, AgentResponse, Usage

# Same model and effort as the agent (planner.md), so the comparison is tools and check_plan, not the model.
MODEL = loop.MODEL
EFFORT = loop.EFFORT
SYSTEM_PROMPT = Path(__file__).with_name("baseline.md").read_text(encoding="utf-8")
RESULTS_DIR = eval_examples.RESULTS_DIR / "baseline"
# The agent's turn limit, so neither gets more room than the other.
MAX_TURNS = loop.STEP_LIMIT
# The catalog PDF tools only: not lookup_courses, which reads the course CSVs.
PDF_TOOLS = ("list_pdfs", "search_pdfs", "read_pdf_pages")
PDF_ROOT = catalog_pdf_server.DATA_DIR

NO_PLAN_PROBLEM = "The baseline's answer had no plan in the JSON format it was asked for."
BAD_PLAN_PROBLEM = "The baseline's plan could not be read: {detail}"
STOPPED_PROBLEM = "The baseline call stopped with an error before it answered."
STEP_LIMIT_PROBLEM = f"The baseline stopped after {MAX_TURNS} turns without answering."
TIMEOUT_PROBLEM = f"The baseline call took longer than {loop.TIMEOUT_SECONDS} seconds and was stopped."
NO_EXPLANATION = "The baseline answered without an explanation."

# The last run's answer as the model wrote it, for the run's saved record (see main). One run at a
# time, as the eval runner runs them.
_last_answer: dict[str, Any] = {}

_JSON_BLOCK = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def mcp_config(root: Path | None = None) -> dict[str, Any]:
    """Only the catalog PDF server, offering only the PDF tools."""
    return {"mcpServers": {catalog_pdf_server.SERVER_NAME: {
        "type": "stdio",
        "command": sys.executable,  # the backend's own Python, with pypdf and mcp installed
        "args": ["-m", "degree_planner_backend.agent.catalog_pdf_server", "--root", str(root or PDF_ROOT),
                 "--tools", ",".join(PDF_TOOLS)],
    }}}


def command(config_path: Path) -> list[str]:
    """`claude -p` with no built-in tools and only the catalog PDF server's PDF tools."""
    return [
        loop.CLAUDE_COMMAND,
        "-p",
        "--system-prompt", SYSTEM_PROMPT,
        "--tools", "",  # no built-in tools: no files, shell or web
        "--strict-mcp-config", "--mcp-config", str(config_path),  # only the catalog PDF server
        "--allowedTools", *[f"mcp__{catalog_pdf_server.SERVER_NAME}__{t}" for t in PDF_TOOLS],
        "--setting-sources", "",  # ignore the machine's Claude Code settings, hooks and plugins
        "--model", MODEL,
        "--effort", EFFORT,
        "--max-turns", str(MAX_TURNS),
        "--output-format", "json",
        "--no-session-persistence",
    ]


# --- the prompt -------------------------------------------------------------------------------

DEGREE_WORDS = {
    "bachelor": "a bachelor's degree",
    "master": "a master's degree",
    "phd": "a PhD",
    "combined": "a combined bachelor's and master's degree",
    "minor": "a minor",
    "asi": "an area of special interest (ASI)",
    "certificate": "a certificate",
}


def program_name(connection: sqlite3.Connection, program_id: str, catalog_year: str) -> str:
    """The name the setup page shows for a program (the same name the data stores), or its id."""
    for year in (catalog_year, None):
        try:
            return tools.clean_text(lookups.get_program(connection, program_id, year).name, tools.PROGRAM_NAME_MAX)
        except (lookups.NotFoundError, lookups.AmbiguousLookupError):
            continue
    return program_id


def _completed_line(course: Any) -> str:
    """One transcript line: code, the transcript's title when it has one, credits, and the term or the
    school it transferred from."""
    title = f" {tools.clean_text(course.title, tools.PROGRAM_NAME_MAX)}" if course.title else ""
    where = f"transferred from {course.transfer_from}" if course.transfer_from else course.term
    progress = ", in progress" if course.in_progress else ""
    return f"- {course.code}{title} ({course.credits:g} credits, {where}{progress})"


def build_prompt(connection: sqlite3.Connection, request: AgentRequest) -> str:
    """The student's request in their own terms: what the setup page asks for, nothing more."""
    student = request.student
    labels = request.semester_labels()
    names = [program_name(connection, p, student.catalog_year) for p in student.programs]
    summers = "including summers" if request.include_summers else "with no summer semesters"
    lines = [
        f"I'm a student at Colorado School of Mines ({student.catalog_year} catalog). "
        f"I want {DEGREE_WORDS.get(student.degree_level, student.degree_level)}.",
        "My programs: " + "; ".join(names) + ".",
        f"I'm starting in {request.start_term} and want to finish in {request.semesters} semesters, {summers}.",
    ]
    if student.completed_courses:
        lines.append("Courses I've already completed (from my transcript):")
        lines += [_completed_line(c) for c in student.completed_courses]
    else:
        lines.append("I haven't completed any courses yet.")
    lines.append("Please make me a semester-by-semester plan that lets me graduate on time.")
    lines.append(f"Use these semester labels: {json.dumps(labels)}")
    return "\n".join(lines)


# --- the answer -------------------------------------------------------------------------------


def raw_json_block(text: str) -> str | None:
    """The last JSON block in the answer exactly as written (unparsed), or None when there is none."""
    blocks = _JSON_BLOCK.findall(text)
    return blocks[-1].strip() if blocks else None


def take_last_answer() -> dict[str, Any]:
    """The raw answer of the run that just finished, for its record; cleared, so a run that never got
    an answer records None instead of the previous run's."""
    answer = {"raw_answer": _last_answer.get("text"), "raw_json": _last_answer.get("json")}
    _last_answer.clear()
    return answer


def parse_answer(text: str) -> tuple[dict[str, Any] | None, str]:
    """The plan JSON from the answer (the last JSON block that is an object with semesters) and the
    explanation: its "explanation" field, or else the text before the block."""
    candidates = [m for m in _JSON_BLOCK.finditer(text)]
    for match in reversed(candidates):
        try:
            value = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "semesters" in value:
            explanation = value.get("explanation")
            if not isinstance(explanation, str) or not explanation.strip():
                explanation = text[: match.start()].strip()
            return value, explanation
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None, text.strip()
    if isinstance(value, dict) and "semesters" in value:
        explanation = value.get("explanation")
        return value, explanation.strip() if isinstance(explanation, str) else ""
    return None, text.strip()


def _cannot_work(problem: str, explanation: str, usage: Usage) -> AgentResponse:
    text = explanation[:EXPLANATION_MAX] if explanation.strip() else NO_EXPLANATION
    return AgentResponse(status="cannot_work", plan=None, explanation=text,
                         problems=(problem[: tools.FLAG_MESSAGE_MAX],), usage=usage)


def run_baseline(connection: sqlite3.Connection, request: AgentRequest,
                 runner: loop.Runner | None = None) -> AgentResponse:
    """One run with only the PDF tools; the answer is rebuilt and validated like the agent's last plan."""
    runner = runner or loop.run_claude
    _last_answer.clear()
    with tempfile.TemporaryDirectory(prefix="degree-planner-baseline-") as tmp:
        config_path = Path(tmp) / "mcp.json"
        config_path.write_text(json.dumps(mcp_config()))
        run = runner(command(config_path), build_prompt(connection, request), Path(tmp))
    if run.timed_out:
        return _cannot_work(TIMEOUT_PROBLEM, "", Usage(input_tokens=0, output_tokens=0, steps=0))
    result = run.result or {}
    usage = loop._usage(result)
    if result.get("subtype") == "error_max_turns":
        loop.record_failure(request, STEP_LIMIT_PROBLEM, run)
        return _cannot_work(STEP_LIMIT_PROBLEM, "", usage)
    if result.get("is_error") or result.get("subtype") != "success":
        loop.record_failure(request, STOPPED_PROBLEM, run)
        return _cannot_work(STOPPED_PROBLEM, "", usage)
    text = result.get("result") if isinstance(result.get("result"), str) else ""
    _last_answer.update(text=text, json=raw_json_block(text))
    plan_input, explanation = parse_answer(text)
    if plan_input is None:
        return _cannot_work(NO_PLAN_PROBLEM, explanation, usage)
    try:
        return loop._build_response(connection, context_for(request), plan_input, explanation, None, usage)
    except tools._BadInput as exc:
        return _cannot_work(BAD_PLAN_PROBLEM.format(detail=exc), explanation, usage)


def main(argv: list[str] | None = None, *, runner: loop.Runner | None = None,
         check: eval_examples.CheckerFn | None = None, out: Callable[[str], None] = print) -> int:
    """The eval runner with the baseline in place of the agent. The results folder comes first, so a
    --results-dir given on the command line still wins."""
    args = ["--results-dir", str(RESULTS_DIR), *(sys.argv[1:] if argv is None else argv)]
    agent = (lambda connection, request: run_baseline(connection, request, runner)) if runner else run_baseline
    kwargs: dict[str, Any] = {"agent": agent, "out": out, "record_extra": take_last_answer}
    if check is not None:
        kwargs["check"] = check
    return eval_examples.main(args, **kwargs)


if __name__ == "__main__":
    sys.exit(main())
