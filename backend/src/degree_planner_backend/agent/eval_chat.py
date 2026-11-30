"""Run the chatbot examples through the real chatbot and check each reply (local testing only).

    uv run eval-chat                    # every chat example, once
    uv run eval-chat --example 3        # one example (repeat --example for several)
    uv run eval-chat --runs 3           # each example three times, for pass counts
    uv run eval-chat --tally eval/results/chat-2026-11-30T10-00-00   # recount a results folder

The examples are backend/eval/chat-examples/*.json (see that folder's README.md). A run passes when
the chatbot finished (no problems such as a step limit or an API error) and every check holds. A
run that stopped is reported as "stopped", not "fail", so a usage limit or an outage is not read
as the chatbot getting it wrong; it still does not count as passed.

Every run is saved to backend/eval/results/chat-<timestamp>/ (gitignored), with the response, the
check results and the token counts. This calls Claude Code for real, on the signed-in account, so
it uses plan usage: one chatbot run per example per run. There is no checker here: the checks are
plain code over the reply.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from degree_planner_backend.agent import chat_loop, loop
from degree_planner_backend.agent.chat_eval_checks import (
    CHAT_EXAMPLES_DIR,
    AcceptedOverride,
    AddedFromGroup,
    BrokenRuleShown,
    ChangesExactly,
    ChangesOnly,
    ChatCheck,
    ChatExample,
    MaxSemesterCredits,
    NoAcceptedOverrides,
    NoChanges,
    Proposal,
    ReplyMentionsAny,
    SemesterCredits,
    StillOpenEmpty,
    load_chat_examples,
)
from degree_planner_backend.agent.chat_models import ChatRequest, ChatResponse
from degree_planner_backend.db import DB_PATH
from degree_planner_backend.lookups import NotFoundError, get_program

RESULTS_DIR = CHAT_EXAMPLES_DIR.parent / "results"

ChatFn = Callable[[sqlite3.Connection, ChatRequest], ChatResponse]

PASS, FAIL, STOPPED = "pass", "fail", "stopped"


@dataclass(frozen=True)
class CheckResult:
    type: str
    passed: bool
    detail: str


def _credits(response: ChatResponse) -> dict[str, float]:
    plan = response.proposed_plan
    if plan is None:
        return {}
    return {s.label: sum(c.credits for c in s.courses if c.status == "planned") for s in plan.semesters}


def _change_key(change: Any) -> tuple[str, str, str | None, str | None]:
    return (change.kind, change.code, change.from_label, change.to_label)


def _fmt_change(change: Any) -> str:
    if change.kind == "add":
        return f"add {change.code} to {change.to_label}"
    if change.kind == "remove":
        return f"remove {change.code} from {change.from_label}"
    return f"move {change.code} from {change.from_label} to {change.to_label}"


def judge(connection: sqlite3.Connection, example: ChatExample, check: ChatCheck, response: ChatResponse) -> CheckResult:
    """One check against one reply. Plain code; no model calls."""
    has_plan = response.proposed_plan is not None
    changes = list(response.changes)
    shown = ", ".join(_fmt_change(c) for c in changes) or "no changes"

    if isinstance(check, Proposal):
        ok = check.expected == "either" or (check.expected == "yes") == has_plan
        return CheckResult(check.type, ok, f"{'a' if has_plan else 'no'} proposed plan (expected {check.expected})")
    if isinstance(check, ChangesExactly):
        ok = has_plan and sorted(map(_change_key, changes)) == sorted(map(_change_key, check.changes))
        want = ", ".join(_fmt_change(c) for c in check.changes)
        return CheckResult(check.type, ok, f"changes: {shown} (expected {want})")
    if isinstance(check, NoChanges):
        return CheckResult(check.type, not changes, f"changes: {shown}")
    if isinstance(check, ChangesOnly):
        wrong = [c for c in changes if c.kind not in check.kinds]
        ok = has_plan and not wrong
        return CheckResult(check.type, ok, f"changes: {shown} (allowed: {', '.join(check.kinds)})")
    if isinstance(check, SemesterCredits):
        credits = _credits(response)
        if check.label not in credits:
            return CheckResult(check.type, False, f"no proposed plan, so {check.label} is unchanged")
        got = credits[check.label]
        return CheckResult(check.type, got <= check.max, f"{check.label} has {got:g} credits (at most {check.max:g})")
    if isinstance(check, MaxSemesterCredits):
        credits = _credits(response)
        if not credits:
            return CheckResult(check.type, False, "no proposed plan to check")
        over = {label: c for label, c in credits.items() if c > check.limit}
        detail = ", ".join(f"{label} has {c:g}" for label, c in over.items()) or f"every semester at most {check.limit:g}"
        return CheckResult(check.type, not over, detail)
    if isinstance(check, StillOpenEmpty):
        if not has_plan:
            return CheckResult(check.type, False, "no proposed plan to check")
        return CheckResult(check.type, not response.still_open, "still open: " + ("; ".join(response.still_open) or "nothing"))
    if isinstance(check, AcceptedOverride):
        accepted = [(o.type, o.code) for o in response.accepted_overrides]
        ok = (check.flag_type, check.code) in accepted
        return CheckResult(check.type, ok, f"accepted: {', '.join(f'{t} {c}' for t, c in accepted) or 'none'}")
    if isinstance(check, NoAcceptedOverrides):
        accepted = [f"{o.type} {o.code}" for o in response.accepted_overrides]
        return CheckResult(check.type, not accepted, f"accepted: {', '.join(accepted) or 'none'}")
    if isinstance(check, AddedFromGroup):
        added = [c.code for c in changes if c.kind == "add" and c.to_label == check.label]
        try:
            program = get_program(connection, check.program, example.request.plan.student.catalog_year)
        except NotFoundError:
            return CheckResult(check.type, False, f"program {check.program} is not in the data")
        group = next((g for g in program.requirement_groups if g.group_id == check.group), None)
        listed = set(group.courses or []) if group else set()
        outside = [code for code in added if code not in listed]
        ok = has_plan and len(added) == check.count and not outside
        detail = f"added in {check.label}: {', '.join(added) or 'nothing'} (expected {check.count} from {check.group})"
        if outside:
            detail += f"; not in {check.group}: {', '.join(outside)}"
        return CheckResult(check.type, ok, detail)
    if isinstance(check, BrokenRuleShown):
        if not has_plan:
            return CheckResult(check.type, True, "no proposed plan")
        named = [m for m in response.still_open if check.code in m]
        return CheckResult(check.type, bool(named), f"still open names {check.code}: {'yes' if named else 'no'}")
    if isinstance(check, ReplyMentionsAny):
        text = response.reply.lower()
        found = [w for w in check.words if w.lower() in text]
        return CheckResult(check.type, bool(found), f"reply mentions: {', '.join(found) or 'none of ' + ', '.join(check.words)}")
    raise TypeError(f"no judge for check type {check.type!r}")  # pragma: no cover - the loader rejects unknown types


def run_one(connection: sqlite3.Connection, example: ChatExample, run_number: int, *, chat: ChatFn) -> dict[str, Any]:
    started = time.monotonic()
    response = chat(connection, example.request)
    seconds = time.monotonic() - started
    results = [judge(connection, example, check, response) for check in example.checks]
    if response.problems:
        outcome = STOPPED
    else:
        outcome = PASS if all(r.passed for r in results) else FAIL
    return {
        "example": example.id,
        "name": example.name,
        "run": run_number,
        "outcome": outcome,
        "checks": [asdict(r) for r in results],
        "chat": {"usage": response.usage.model_dump(), "seconds": round(seconds, 1)},
        "response": json.loads(response.model_dump_json(by_alias=True)),
        "file_stem": f"chat{example.id}-run{run_number}",
    }


def describe(record: dict[str, Any]) -> str:
    usage = record["chat"]["usage"]
    failed = [c for c in record["checks"] if not c["passed"]]
    lines = [
        f"Chat example {record['example']} run {record['run']}: {record['outcome'].upper()}   "
        f"checks {len(record['checks']) - len(failed)} of {len(record['checks'])} hold   "
        f"chatbot {usage['steps']} steps, {usage['input_tokens']} in / {usage['output_tokens']} out, "
        f"{record['chat']['seconds']:.0f}s"
    ]
    if record["outcome"] == STOPPED:
        lines += [f"    stopped: {p}" for p in record["response"].get("problems", [])]
    lines += [f"    check {c['type']}: {c['detail']}" for c in failed]
    return "\n".join(lines)


def tally(records: list[dict[str, Any]]) -> str:
    passed = sum(1 for r in records if r["outcome"] == PASS)
    lines = [f"Passed: {passed} of {len(records)} runs"]
    for example_id in sorted({r["example"] for r in records}):
        mine = [r for r in records if r["example"] == example_id]
        counts = {o: sum(1 for r in mine if r["outcome"] == o) for o in (PASS, FAIL, STOPPED)}
        rest = ", ".join(f"{n} {o}" for o, n in counts.items() if n and o != PASS)
        lines.append(f"  Chat example {example_id}: {counts[PASS]} of {len(mine)} passed" + (f" ({rest})" if rest else ""))
    tokens_in = sum(r["chat"]["usage"]["input_tokens"] for r in records)
    tokens_out = sum(r["chat"]["usage"]["output_tokens"] for r in records)
    lines.append(f"Tokens: chatbot {tokens_in} in / {tokens_out} out")
    return "\n".join(lines)


def save(folder: Path, record: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{record['file_stem']}.json").write_text(json.dumps(record, indent=2))


def main(argv: list[str] | None = None, *, chat: ChatFn = chat_loop.run_chat, out: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(prog="eval-chat", description="Run the chatbot examples and check each reply.")
    parser.add_argument("--example", type=int, action="append", metavar="ID", help="only this example (repeatable)")
    parser.add_argument("--runs", type=int, default=1, help="runs per example (default 1)")
    parser.add_argument("--tally", type=Path, metavar="RESULTS_DIR", help="recount a chat results folder")
    parser.add_argument("--db", type=Path, default=DB_PATH, help=f"catalog database (default: {DB_PATH.name})")
    parser.add_argument("--examples-dir", type=Path, default=CHAT_EXAMPLES_DIR, help=argparse.SUPPRESS)
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.tally:
        if not args.tally.is_dir():
            out(f"no results folder at {args.tally}")
            return 2
        records = [json.loads(p.read_text()) for p in sorted(args.tally.glob("chat*-run*.json"))]
        for record in records:
            out(describe(record))
        out(tally(records))
        return 0
    if args.runs < 1:
        out("--runs must be at least 1")
        return 2
    if not args.db.exists():
        out(f"no database at {args.db}; load the data first (uv run load-data ../data)")
        return 2

    examples = load_chat_examples(args.examples_dir)
    if args.example:
        missing = sorted(set(args.example) - {e.id for e in examples})
        if missing:
            out(f"no chat example with id {', '.join(map(str, missing))} (have {', '.join(str(e.id) for e in examples)})")
            return 2
        examples = [e for e in examples if e.id in args.example]

    folder = args.results_dir / f"chat-{datetime.now().strftime('%Y-%m-%dT%H-%M-%S')}"
    connection = sqlite3.connect(f"{args.db.resolve().as_uri()}?mode=ro", uri=True)
    records = []
    try:
        for example in examples:
            for run_number in range(1, args.runs + 1):
                try:
                    record = run_one(connection, example, run_number, chat=chat)
                except loop.ClaudeCodeError as exc:
                    out(f"Claude Code could not run: {exc}. Is it installed and signed in (run `claude` once)?")
                    return 1
                save(folder, record)
                records.append(record)
                out(describe(record))
    finally:
        connection.close()
    out(tally(records))
    out(f"Results saved to {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
