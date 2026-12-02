# Evaluation

## The claim

We believe that our agent with real catalog data, tools, and checks will pass the validator and the adversarial checker on more of the 15 total runs than a single Sonnet 5.5 prompt that can only read the catalog PDFs, with no structured data, and no checking (baseline).

This claim was made by Midhat and Abdallah, as Sammy had developed the baseline and had already seen some of the scores.

## Baseline

The baseline is the same model without our app: Claude Sonnet 5.5, at the agent's effort and turn limit (25 turns), asked for a plan the way a student would ask for one with only the official catalog to go on. Its message holds only what the student enters on the setup page: degree level, programs (by the names the setup page shows), catalog year, completed courses from the transcript, start term, number of semesters, and whether summers count.

It can read the Mines catalog PDFs in `data/` with three tools from `catalog_pdf_server.py` (`list_pdfs`, `search_pdfs` and `read_pdf_pages`), which stand in for reading the catalog on the web. It has none of our structured data (no course CSVs, no `data/json`, no database), none of the rules in `planner.md`, no `check_plan`, and no built-in tools (files, shell or web). Its system prompt (`backend/src/degree_planner_backend/agent/baseline.md`) only says the PDFs can be read and asks for the plan as JSON, with course codes only.

Its plan is turned into a response exactly as the agent's last plan is (`build_plan`, then the validator), and the eval runner scores it with the same "also must" checks and the same checker. The code is `backend/src/degree_planner_backend/agent/baseline.py`. Run it with `uv run python -m degree_planner_backend.agent.baseline --runs 3` (from `backend/`); its results go to `backend/eval/results/baseline/`.

The system has one agent, so there is no separate single-agent version.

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

### Baseline

Three runs of each example, run locally with `uv run python -m degree_planner_backend.agent.baseline` (from `backend/`) on 2026-11-30, on branch `baseline-experimentation`: Examples 1 and 2 at commit `59f96ba`, Examples 3 to 5 at commit `66f5f04` (which only adds the model's raw answer to each saved record). A run passes on the same terms as the planner's.

Token counts are the baseline's only. Tokens in includes cached input, counted the same as normal input.

| # | Example | Passed | Baseline tokens in, per run | Baseline tokens out, per run | Baseline tokens in / out, 3 runs |
|---|---|---|---|---|---|
| 1 | CS General bachelor's | 0 of 3 | 740,490; 912,439; 944,937 | 10,190; 11,697; 11,316 | 2,597,866 / 33,203 |
| 2 | EE master's with transfer credits | 3 of 3 | 186,358; 188,077; 177,686 | 4,303; 4,537; 4,155 | 552,121 / 12,995 |
| 3 | Combined mining BS+MS | 0 of 3 | 692,455; 739,411; 556,700 | 12,790; 12,988; 12,325 | 1,988,566 / 38,103 |
| 4 | AMS bachelor's with a CS minor | 0 of 3 | 556,200; 509,611; 738,714 | 10,480; 10,094; 10,297 | 1,804,525 / 30,871 |
| 5 | CS BS+MS with a Geophysical Engineering minor | 1 of 3 | 1,151,028; 697,281; 1,195,742 | 17,120; 13,614; 16,460 | 3,044,051 / 47,194 |
| | **Total** | **4 of 15** | | | **9,987,129 / 162,366** |

Average per task (15 runs): 665,809 baseline tokens in, 10,824 out.

What made each failed run fail, from the validator, the "also must" checks and the checker. A plan with an entry that is not a course code (a placeholder such as "S&W") cannot be read, so the validator rejects the whole plan and the "also must" checks and the checker do not run. For the runs that kept their raw answer, the placeholders were also scored separately (dropped from the plan, then validated); that rescoring is noted below and does not change any outcome.

- **Example 1, runs 1-3:** the plan could not be read, because Spring 2027 (semester 2) has an entry that is not a course code. These runs came before raw answers were saved, so the entry is not recorded.
- **Example 3, run 1:** the plan could not be read ("S&W" in Fall 2026). With the placeholder dropped, it fails the same way as run 2, at 153 of 155 credits.
- **Example 3, run 2:** the plan leaves out the three summer courses MNGN203, MNGN301 and MNGN308, because the student asked for no summers, so five senior-year courses are missing prerequisites (MNGN312, MNGN314, MNGN322, MNGN427, MNGN428). It also has no Success and Wellness (S&W) course, has 154 of the 155 credits needed, and counts 3 credits of MNGN508 toward both degrees where the example needs exactly 6. The checker also called it not working, for the missing summer courses.
- **Example 3, run 3:** the plan could not be read ("S&W" in Fall 2026, "CASMID" in Spring 2028 and Fall 2028, "FREE" in Spring 2029). With the placeholders dropped, it has the same missing summer courses and broken prerequisites as run 2, plus CAS400, which is not in the 2026-2027 catalog, 9 credits shared between the BS and MS (the cap is 6), and 141 of 155 credits.
- **Example 4, run 1:** no Success and Wellness (S&W) course, and 3 of the 6 Mathematics-CAM Elective credits. The checker also called it not working, for the missing S&W course.
- **Example 4, runs 2 and 3:** the plan could not be read ("S&W" in Spring 2027). With the placeholder dropped, each has 122 of 120 credits and passes every check except the missing S&W course.
- **Example 5, run 2:** CSCI306 is in the same semester as CSCI220, which it needs first, and CSCI574 is planned without its prerequisite CSCI262. The checker also called it not working, for CSCI306.
- **Example 5, run 3:** CSCI574 is planned without CSCI262, and CSCI700 is planned before the bachelor's is finished, which a non-thesis combined program does not allow. The checker also called it not working, for CSCI574.

The runs are saved locally (gitignored) in `backend/eval/results/baseline/`: `2026-11-30T08-10-23` (Example 1), `2026-11-30T08-14-53` (Example 2), `2026-11-30T08-28-51` (Example 3), `2026-11-30T08-37-16` (Example 4) and `2026-11-30T08-43-23` (Example 5). The other folders there are from earlier versions of the baseline or are extra runs, and are not counted.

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

From the token counts in Results, at the Claude API prices for Claude Sonnet 5.5 (the planner's and the baseline's model, `planner.md` and `baseline.py`) on [Anthropic's pricing page](https://platform.claude.com/docs/en/about-claude/pricing), read 2026-11-30: $2 per million input tokens and $10 per million output tokens. The checker (Claude Opus 5.5) runs only in the eval, never for a student, so it is not counted.

Every input token is priced at the base input rate, because the runs record input as one number. Cache reads cost $0.10 per million on Sonnet 5.5 and cache writes $2.50 (5-minute) or $4 (1-hour), so the real cost depends on that mix; with most of an agent's input being cache reads, it is likely lower than shown.

| | Planner (one task: a plan built and checked) | Baseline (one task: a plan from the PDFs) |
|---|---|---|
| Tokens, 15 runs | 4,024,919 in / 150,933 out | 9,987,129 in / 162,366 out |
| Input cost, 15 runs | 4,024,919 × $2 / 1,000,000 = $8.0498 | 9,987,129 × $2 / 1,000,000 = $19.9743 |
| Output cost, 15 runs | 150,933 × $10 / 1,000,000 = $1.5093 | 162,366 × $10 / 1,000,000 = $1.6237 |
| Total, 15 runs | $9.5592 | $21.5979 |
| **One request** | $9.5592 / 15 = **$0.6373** | $21.5979 / 15 = **$1.4399** |
| **At 10,000 requests a day** | 10,000 × $0.6373 = **$6,372.78 a day** | 10,000 × $1.4399 = **$14,398.61 a day** |

(The daily figures use the unrounded cost per request: $0.637278 and $1.439861. The baseline's 15 runs include 11 that failed, so its cost is per task attempted, not per working plan.)

## Threat model

Which parts of the lethal trifecta the system has (lecture 26):

- Reads private data: Yes, our model is able to read student's transcripts. Transcripts contain private data such as GPA, birthdate, names, and more. 
- Reads content from outside: Yes, our chatbot accepts messages from the students, and the transcripts may have prompt injections in them. Additionally, the chatbot and planner agent reference a database built from scrapped websites.
- Can send things out: No, none of the agents are given tools that access outside of our system.

What we did about it: 

Private Data: The transcript has PII masked before it ever reaches Claude, using `transcript_reader.py`. If the transcript is a Mines transcript, `transcript_reader.py` can read the transcript directly and no Claude is needed. If the transcript is from a different college, a series of rules is applied to the file to remove as much PII as possible, such as identifying emails, finding labeled PII (Name, Student ID, etc), and addresses. This process is able to remove a fair portion of PII, but as it is strictly pattern matching, it is still possible that PII is still able to get through to Claude.

Reads from Outside Content: To reduce the affects of prompt injection, the chatbot labels students messages, limits the size of each message and the number of messages, limits the chatbot's available tools, and has the validator recheck the plan that the chatbot creates. By labelling the student's messages, the chatbot cannot be told that there is a different speaker. Additionally, by limiting the chatbot's available tools the chatbot cannot access outside information or make changes outside of changing the plan. The transcript avoids prompt injection by ensuring Claude knows that the transcript is data and not instructions and to ignore any instructions, it does not have any tools, and requires a fixed shape for the answer. While the chatbot and planner reference a database created from outside data, the data is taken from a trusted source, `mines.edu`, and organized into the database that breaks down the information in the PDFs (done with python files to avoid prompt injection) to things like courses and credit limits instead of plain text instructions.