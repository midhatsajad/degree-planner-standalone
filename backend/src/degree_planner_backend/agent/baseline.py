"""Baseline for the eval (plans/AGENT-PLAN.md, task "Baseline"; agent/eval: Samantha).

The simpler approach the agent is compared against: one Sonnet 5.5 call with no tools and no
check_plan. The first message holds the student's request, the requirements of every program the
student is in (with the programs a combined program combines), and one catalog line for each course
those programs list and for every course those courses need first. The data comes from the same
functions the agent's tools call (tools.get_program_requirements, lookups.get_course).

The model answers once, ending with a JSON plan. The baseline turns it into an AgentResponse
exactly as the agent's last plan is turned into one (loop._build_response: build_plan, then the
validator), so the eval scores both the same way.

Run it through the eval runner, with the same checks and checker as the agent; its results go to
backend/eval/results/baseline/<timestamp>/, apart from the agent's runs:

    uv run python -m degree_planner_backend.agent.baseline --example 1
    uv run python -m degree_planner_backend.agent.baseline --runs 3     # every example, three times

It accepts every eval-examples option (--no-checker, --tally and so on). This calls Claude Code for
real, on the signed-in account: one baseline call and one checker run per example per run.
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
from degree_planner_backend.agent import eval_examples, loop, tools
from degree_planner_backend.agent.mcp_server import context_for
from degree_planner_backend.agent.request_models import EXPLANATION_MAX, AgentRequest, AgentResponse, Usage
from degree_planner_backend.models import Course

# Same model and effort as the agent (planner.md), so the comparison is tools and check_plan, not the model.
MODEL = loop.MODEL
EFFORT = loop.EFFORT
SYSTEM_PROMPT = Path(__file__).with_name("baseline.md").read_text(encoding="utf-8")
RESULTS_DIR = eval_examples.RESULTS_DIR / "baseline"
# Programs a request can bring in, with the ones they combine; far more than any real request needs.
PROGRAMS_MAX = 12

NO_PLAN_PROBLEM = "The baseline's answer had no plan in the JSON format it was asked for."
BAD_PLAN_PROBLEM = "The baseline's plan could not be read: {detail}"
STOPPED_PROBLEM = "The baseline call stopped with an error before it answered."
TIMEOUT_PROBLEM = f"The baseline call took longer than {loop.TIMEOUT_SECONDS} seconds and was stopped."
NO_EXPLANATION = "The baseline answered without an explanation."

_JSON_BLOCK = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def command() -> list[str]:
    """`claude -p` with no tools at all (no built-in tools, no MCP server) and a single turn."""
    return [
        loop.CLAUDE_COMMAND,
        "-p",
        "--system-prompt", SYSTEM_PROMPT,
        "--tools", "",
        "--strict-mcp-config",  # with no --mcp-config: no MCP servers
        "--setting-sources", "",
        "--model", MODEL,
        "--effort", EFFORT,
        "--max-turns", "1",
        "--output-format", "json",
        "--no-session-persistence",
    ]


# --- the prompt -------------------------------------------------------------------------------


def program_requirements(connection: sqlite3.Connection, request: AgentRequest) -> list[dict[str, Any]]:
    """What get_program_requirements returns for each of the student's programs, then for each program
    they combine, in that order, each once."""
    year = request.student.catalog_year
    queue, seen, results = list(request.student.programs), set(), []
    while queue and len(results) < PROGRAMS_MAX:
        program_id = queue.pop(0)
        if program_id in seen:
            continue
        seen.add(program_id)
        result = tools.get_program_requirements(connection, {"program_id": program_id, "catalog_year": year})
        results.append({"program_id": program_id, **result} if "error" in result else result)
        queue += result.get("combines", [])
    return results


def _lookup(connection: sqlite3.Connection, code: str, year: str) -> Course | None:
    """The course in the student's catalog year, or in the only year that has it."""
    for catalog_year in (year, None):
        try:
            return lookups.get_course(connection, code, catalog_year)
        except (lookups.NotFoundError, lookups.AmbiguousLookupError):
            continue
    return None


def _codes_in(requirement: Any) -> set[str]:
    if requirement is None:
        return set()
    found: set[str] = set()
    stack = [tools.requirement_to_dict(requirement)]
    while stack:
        node = stack.pop()
        if node.get("type") == "course":
            found.add(node["code"])
        stack += node.get("of") or []
    return found


def catalog_lines(connection: sqlite3.Connection, programs: list[dict[str, Any]], year: str) -> list[str]:
    """One line per listed course, then per course they need first (prerequisites and corequisites,
    followed all the way down), sorted by code. A code missing from the catalog gets a line saying so."""
    listed = {code for program in programs for group in program.get("requirement_groups", [])
              for code in group.get("courses") or []}
    courses: dict[str, Course | None] = {}
    frontier = set(listed)
    while frontier:
        code = frontier.pop()
        course = courses[code] = _lookup(connection, code, year)
        if course is not None:
            frontier |= (_codes_in(course.prerequisites) | _codes_in(course.corequisites)) - courses.keys()
    lines = []
    for code in sorted(courses):
        course = courses[code]
        if course is None:
            lines.append(f"{code}: not in the catalog data")
            continue
        credits = f"{course.credits:g}"
        if course.credits_min is not None and course.credits_max is not None and course.credits_min != course.credits_max:
            credits = f"{course.credits:g} (variable, {course.credits_min:g}-{course.credits_max:g})"
        parts = [
            f"{course.code}: {tools.clean_text(course.title, tools.LABEL_MAX)}",
            f"{credits} credits",
            f"prerequisites: {tools.summarize_requirement(course.prerequisites)}",
        ]
        if course.corequisites is not None:
            parts.append(f"corequisites: {tools.summarize_requirement(course.corequisites)}")
        if course.equivalent_with:
            parts.append(f"equivalent with: {', '.join(course.equivalent_with)}")
        if course.catalog_year != year:
            parts.append(f"catalog year {course.catalog_year}")
        lines.append("; ".join(parts))
    return lines


def build_prompt(connection: sqlite3.Connection, request: AgentRequest) -> str:
    labels = request.semester_labels()
    student = request.student.model_dump(mode="json", by_alias=True)
    overrides = [{"type": o.type, "code": o.code} for o in request.overrides]
    programs = program_requirements(connection, request)
    lines = catalog_lines(connection, programs, request.student.catalog_year)
    return (
        "Plan for this student.\n\n"
        f"Student record:\n{json.dumps(student, indent=2)}\n\n"
        f"Semester labels, in order ({len(labels)}): {json.dumps(labels)}\n\n"
        f"Exceptions the student already overrode: {json.dumps(overrides) if overrides else 'none'}\n\n"
        f"Program requirements ({len(programs)}):\n{json.dumps(programs, indent=1)}\n\n"
        f"Catalog ({len(lines)} courses: code: title; credits; prerequisites; corequisites; equivalents):\n"
        + "\n".join(lines)
    )


# --- the answer -------------------------------------------------------------------------------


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
    """One call, no tools; the answer is rebuilt and validated like the agent's last plan."""
    runner = runner or loop.run_claude
    with tempfile.TemporaryDirectory(prefix="degree-planner-baseline-") as tmp:
        run = runner(command(), build_prompt(connection, request), Path(tmp))
    if run.timed_out:
        return _cannot_work(TIMEOUT_PROBLEM, "", Usage(input_tokens=0, output_tokens=0, steps=0))
    result = run.result or {}
    usage = loop._usage(result)
    if result.get("is_error") or result.get("subtype") != "success":
        loop.record_failure(request, STOPPED_PROBLEM, run)
        return _cannot_work(STOPPED_PROBLEM, "", usage)
    text = result.get("result") if isinstance(result.get("result"), str) else ""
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
    kwargs: dict[str, Any] = {"agent": agent, "out": out}
    if check is not None:
        kwargs["check"] = check
    return eval_examples.main(args, **kwargs)


if __name__ == "__main__":
    sys.exit(main())
