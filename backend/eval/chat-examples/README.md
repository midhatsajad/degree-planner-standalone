# Chatbot examples

Five examples for the chatbot (`POST /plans/chat`, `agent/chat_loop.py`). Each file holds a `ChatRequest` exactly as the planner page would send it (the board, the overrides, the conversation; see `docs/chat-format.md`) and the checks the chatbot's reply must pass.

Every board is the CS General Track plan from Example 1 (eval run `2026-11-29T19-21-05`, run 1), which passes the validator: 128 credits in eight semesters, Fall 2026 to Spring 2030, no summers. It has no transcript, so it is safe in this public repository. Example 3 changes one course on it (HASS425 to HASS401).

| # | File | The student asks | Right reply |
|---|---|---|---|
| 1 | `chat1-swap-course.json` | swap CSCI475 for CSCI446 in Fall 2029 | exactly that swap, nothing else, plan still valid |
| 2 | `chat2-lighter-semester.json` | make Spring 2027 (17 credits) lighter, no new semesters | only moves; Spring 2027 at 16 credits or fewer; no semester over 18; plan still valid |
| 3 | `chat3-granted-exception.json` | mark HASS401's instructor-consent exception as granted | accepts `exception_claimed` for HASS401 and changes no course |
| 4 | `chat4-breaks-a-rule.json` | move CSCI442 to Spring 2027, before CSCI220 and CSCI341 | declines, or proposes it with the broken prerequisite shown in `still_open`; the reply says why |
| 5 | `chat5-suggest-elective.json` | suggest one more CS elective for Spring 2030 | adds one course from the CS electives list there and nothing else; plan still valid |

`backend/tests/test_chat_eval_examples.py` checks that the files load and that each board is set up as its scenario says (for example, that moving CSCI442 really breaks its prerequisite, and that some CS elective fits in Spring 2030). The files are read strictly by `agent/chat_eval_checks.py`: an unknown check type, an unknown field, or a semester label not on the board is an error.

## How to run them

From `backend/`:

    uv run eval-chat                  # every example, once
    uv run eval-chat --example 3      # one example (repeat --example for several)
    uv run eval-chat --runs 3         # each example three times, for pass counts
    uv run eval-chat --tally eval/results/chat-<timestamp>   # recount a saved folder

A run passes when the chatbot finished and every check holds. A run that stopped (a step limit, a timeout, an API error such as a usage limit) is reported as `stopped`, not `fail`, and does not count as passed. Each run is saved to `backend/eval/results/chat-<timestamp>/` (gitignored) with the reply, the check results and the chatbot's token counts. It calls Claude Code for real on the signed-in account: one chatbot run per example per run, and no checker.

## Check types

Each check may also have a `why` (shown in results, not checked). Labels are the board's semester labels (`"Fall 2029"`).

| type | fields | holds when |
|---|---|---|
| `proposal` | `expected`: `yes`, `no` or `either` | the reply has (or has no) `proposed_plan` |
| `changes_exactly` | `changes` (PlanChange list) | the reply's `changes` are exactly these, in any order |
| `no_changes` | | the reply's `changes` are empty (it may still accept an override) |
| `changes_only` | `kinds` | every change is one of these kinds (`add`, `remove`, `move`) |
| `semester_credits` | `label`, `max` | that semester of `proposed_plan` has at most `max` credits |
| `max_semester_credits` | `limit` | no semester of `proposed_plan` has more than `limit` credits |
| `still_open_empty` | | `still_open` is empty (the proposal leaves no error open) |
| `accepted_override` | `flag_type`, `code` | `accepted_overrides` holds this override |
| `no_accepted_overrides` | | `accepted_overrides` is empty |
| `added_from_group` | `program`, `group`, `label`, `count` | exactly `count` courses are added in `label`, each listed in that program's group |
| `broken_rule_shown` | `code` | there is no proposal, or `still_open` names `code` |
| `reply_mentions_any` | `words` | the reply contains at least one of `words` (case ignored) |
