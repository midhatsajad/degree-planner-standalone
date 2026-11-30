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
