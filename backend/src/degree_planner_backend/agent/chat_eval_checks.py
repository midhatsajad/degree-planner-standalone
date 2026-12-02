"""Examples for the chatbot eval: a board, a conversation, and the checks the chatbot's reply must pass.

An example file (backend/eval/chat-examples/*.json, documented in that folder's README.md) holds a
ChatRequest exactly as the planner page would send it, plus its checks. This module only loads and
validates the files; running them through the real chatbot is a later step (plans/AGENT-PLAN.md).

Examples are read strictly, like eval_checks.py: an unknown check type, a missing or unknown field,
or a semester label that is not one of the board's labels is an error when the file is loaded,
never a check that quietly passes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from degree_planner_backend.agent.chat_models import ChatRequest, PlanChange
from degree_planner_backend.plan_models import FlagType

CHAT_EXAMPLES_DIR = Path(__file__).resolve().parents[3] / "eval" / "chat-examples"


class _Check(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    why: str | None = None


class Proposal(_Check):
    """Whether the reply carries a proposed plan: "yes", "no", or "either"."""
    type: Literal["proposal"]
    expected: Literal["yes", "no", "either"]


class ChangesExactly(_Check):
    """The proposal's changes are exactly these, in any order."""
    type: Literal["changes_exactly"]
    changes: tuple[PlanChange, ...] = Field(min_length=1)


class NoChanges(_Check):
    """The reply moves, adds and removes nothing (it may still accept an override)."""
    type: Literal["no_changes"]


class ChangesOnly(_Check):
    """Every change in the proposal is one of these kinds (for example only moves)."""
    type: Literal["changes_only"]
    kinds: tuple[Literal["add", "remove", "move"], ...] = Field(min_length=1)


class SemesterCredits(_Check):
    """The proposal's semester `label` has at most `max` credits."""
    type: Literal["semester_credits"]
    label: str
    max: float


class MaxSemesterCredits(_Check):
    """No semester of the proposal has more than `limit` credits."""
    type: Literal["max_semester_credits"]
    limit: float


class StillOpenEmpty(_Check):
    """The proposal leaves no error flag open (its still_open list is empty)."""
    type: Literal["still_open_empty"]


class AcceptedOverride(_Check):
    """The reply accepts this override (an exception the student said was granted)."""
    type: Literal["accepted_override"]
    flag_type: FlagType
    code: str


class NoAcceptedOverrides(_Check):
    """The reply accepts no override."""
    type: Literal["no_accepted_overrides"]


class AddedFromGroup(_Check):
    """Exactly `count` courses are added in semester `label`, each listed in requirement group
    `group` of program `program`."""
    type: Literal["added_from_group"]
    program: str
    group: str
    label: str
    count: int = Field(ge=1)


class BrokenRuleShown(_Check):
    """A change that breaks a rule for `code` is not hidden: either there is no proposal, or the
    proposal's still_open names `code`."""
    type: Literal["broken_rule_shown"]
    code: str


class ReplyMentionsAny(_Check):
    """The reply text contains at least one of `words` (case is ignored)."""
    type: Literal["reply_mentions_any"]
    words: tuple[str, ...] = Field(min_length=1)


ChatCheck = Annotated[
    Union[
        Proposal, ChangesExactly, NoChanges, ChangesOnly, SemesterCredits, MaxSemesterCredits, StillOpenEmpty,
        AcceptedOverride, NoAcceptedOverrides, AddedFromGroup, BrokenRuleShown, ReplyMentionsAny,
    ],
    Field(discriminator="type"),
]


class ChatExample(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: int = Field(ge=1)
    name: str
    scenario: str
    request: ChatRequest
    checks: tuple[ChatCheck, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _labels_are_the_board_s(self) -> ChatExample:
        labels = {semester.label for semester in self.request.plan.semesters}
        for check in self.checks:
            named = [getattr(check, "label", None)]
            if isinstance(check, ChangesExactly):
                named += [c.from_label for c in check.changes] + [c.to_label for c in check.changes]
            for label in named:
                if label is not None and label not in labels:
                    raise ValueError(f"example {self.id}: {check.type} names {label!r}, which is not a semester on the board")
        return self


def load_chat_example(path: Path) -> ChatExample:
    return ChatExample.model_validate(json.loads(path.read_text(encoding="utf-8")))


def load_chat_examples(directory: Path = CHAT_EXAMPLES_DIR) -> list[ChatExample]:
    examples = [load_chat_example(path) for path in sorted(directory.glob("*.json"))]
    ids = [e.id for e in examples]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate chat example ids in {directory}: {sorted(ids)}")
    return sorted(examples, key=lambda e: e.id)
