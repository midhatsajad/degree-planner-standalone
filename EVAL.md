# Evaluation

## The claim

<one claim about the system, stated so a number can confirm or refute it>

## Baseline

<the obvious simpler approach the system is compared against; if there is more than one agent, the single-agent version too>

## Examples

The five real examples from our proposal. For every example, the right output is a degree plan that is organized in a readable way and lets the student graduate in the time they specified, plus the extra requirements listed.

| # | Input | Also must | Difficulty |
|---|---|---|---|
| 1 | General Computer Science bachelor's | Almost match the CS General Track flowchart | Simple |
| 2 | General EE master's with transfer credits | Account for the transfer credits properly | Simple |
| 3 | Combined mining bachelor's and master's | Handle double-counted credits properly | Medium |
| 4 | AMS bachelor's with a Computer Science minor | Handle double-counted credits properly | Medium |
| 5 | CS bachelor's (with transfer credits and the Thorson First Year Honors Program), a Geophysical Engineering minor, and a non-thesis CS master's (project track, Independent Study credits, combined credits) | Handle transfer credits, Independent Study credits, master's project credits, and double-counted credits properly | Hard |

<where the example inputs and expected outputs live in the repo>

## How to run it

<the command, and the GitHub Actions workflow that runs it>

## Results

### Planner

Three runs of each example, run locally with `uv run eval-examples` (from `backend/`) on 2026-11-29, at commit `da00f29` on branch `agent/eval-metrics-2026-11-28`. A run passes when the validator accepts the plan, every "also must" check holds, and the adversarial checker finds no blocking problem.

Token counts are the agent's only (the checker runs only in the eval, never for a student). Tokens in includes cached input, counted the same as normal input.

| # | Example | Passed | Agent tokens in, per run | Agent tokens out, per run | Agent tokens in / out, 3 runs |
|---|---|---|---|---|---|
| 1 | CS General bachelor's | 3 of 3 | 162,060; 160,801; 156,597 | 7,597; 6,799; 6,579 | 479,458 / 20,975 |
| 2 | EE master's with transfer credits | 3 of 3 | 96,682; 122,014; 179,759 | 3,595; 4,218; 5,112 | 398,455 / 12,925 |
| 3 | Combined mining BS+MS | 3 of 3 | 399,595; 658,834; 347,702 | 14,439; 16,980; 14,302 | 1,406,131 / 45,721 |
| 4 | AMS bachelor's with a CS minor | 3 of 3 | 274,501; 312,851; 203,073 | 11,001; 9,438; 11,131 | 790,425 / 31,570 |
| 5 | CS BS+MS with a Geophysical Engineering minor | 3 of 3 | 324,735; 358,368; 267,347 | 12,953; 14,664; 12,125 | 950,450 / 39,742 |
| | **Total** | **15 of 15** | | | **4,024,919 / 150,933** |

Average per task (15 runs): 268,328 agent tokens in, 10,062 out.

The runs are saved locally (gitignored) in `backend/eval/results/`: `2026-11-29T19-21-05` (Examples 1 and 2, Example 3 runs 1 and 2), `2026-11-29T23-22-40` (Example 4), `2026-11-29T23-32-50` (Example 3 run 3) and `2026-11-29T23-38-33` (Example 5). Four runs in `2026-11-29T19-21-05` stopped with an API error when the account's usage limit was reached (Example 3 run 3, Example 4 runs 1-3); they never reached the agent and were run again, so they are not counted.

### Chatbot

Five chatbot examples (`backend/eval/chat-examples/`, described in its README), three runs each, run locally with `uv run eval-chat` (from `backend/`) on 2026-11-30, at commit `0d84d89` on branch `agent/eval-metrics-2026-11-28`. Each example is a message to the chatbot on the Example 1 plan. A run passes when the chatbot finished and every check on its reply holds; no run stopped early.

Token counts are the chatbot's, for one student message each. Tokens in includes cached input, counted the same as normal input.

| # | The student asks | Passed | Chatbot tokens in, per run | Chatbot tokens out, per run | Chatbot tokens in / out, 3 runs |
|---|---|---|---|---|---|
| 1 | Swap CSCI475 for CSCI446 | 3 of 3 | 42,968; 43,001; 50,551 | 620; 611; 616 | 136,520 / 1,847 |
| 2 | Make Spring 2027 lighter | 3 of 3 | 54,246; 53,382; 51,584 | 2,839; 2,103; 1,876 | 159,212 / 6,818 |
| 3 | Mark a granted exception (HASS401) | 3 of 3 | 33,406; 33,408; 47,106 | 285; 301; 553 | 113,920 / 1,139 |
| 4 | Move CSCI442 before its prerequisites | 3 of 3 | 34,146; 34,057; 34,132 | 806; 698; 750 | 102,335 / 2,254 |
| 5 | Suggest one more CS elective | 3 of 3 | 58,667; 58,176; 73,634 | 1,028; 870; 973 | 190,477 / 2,871 |
| | **Total** | **15 of 15** | | | **702,464 / 14,929** |

Average per message (15 runs): 46,831 chatbot tokens in, 995 out. The runs are saved locally (gitignored) in `backend/eval/results/chat-2026-11-30T00-14-33/`.

<link to the GitHub Actions run, once the eval workflow exists>

## Cost

- One task: <cost>
- At 10,000 requests a day: <cost, with the arithmetic>

## Threat model

Which parts of the lethal trifecta the system has (lecture 26):

- Reads private data: <yes/no, what>
- Reads content from outside: <yes/no, what>
- Can send things out: <yes/no, how>

What we did about it: <mitigations>
