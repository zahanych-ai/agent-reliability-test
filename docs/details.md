# Details of the reliability test

The short version is in the [README](../README.md). All commands are meant for the folder of the project, not for `docs/`.

An AI agent does office jobs in simulated business apps: it files supplier bills, answers return requests, plans interviews. The jobs and the apps come from a public test, AutomationBench by Zapier. Every job is done five times, and it counts only if it is right **every time**, because an agent that is right most of the time still needs somebody who checks everything.

The question: what makes a small, cheap model (Claude Haiku 5.5) dependable, and what does it cost? The larger Claude Sonnet 5.6 stands beside it.

| Version | What the agent gets | Second model |
|---|---|---|
| `bare` | only the job | no |
| `words` | an introduction on how to work, the same for every job | no |
| `control` | the introduction, a check before each change and one at the end | no, the same model checks |
| `max` | the introduction, and the API setting `effort` at `max` instead of `medium`: the model thinks more | no |
| `note` | the introduction and a guide learned from old practice runs (`office_agent/learned.md`) | no |
| `strong` | as `control` | Sonnet checks |
| `plan` | the introduction; Haiku reads, Sonnet decides once, Haiku carries it out | Sonnet decides |
| `both` | `plan` and the guide | Sonnet decides |

The last four were only tried in practice.

## The result

Two tests on the same 30 jobs, both on 2026-12-27. The first compared four versions (600 runs, USD 35.53). Its result led to new ideas, which were tried on other jobs. The best one, `max`, then went through a confirming test beside `words` (300 runs, USD 13.05). No run is missing.

| | Haiku `bare` | Haiku `words` | Haiku `control` | Sonnet `bare` | Haiku `words`, again | Haiku `max` |
|---|---|---|---|---|---|---|
| Test | first | first | first | first | confirming | confirming |
| **Jobs right in all five rounds, of 30** | 3 | 5 | 6 | **29** | 3 | **18** |
| Runs right, of 150 | 48 | 62 | 72 | 149 | 68 | 130 |
| Mean share of checks passed | 0.673 | 0.749 | 0.799 | 0.999 | 0.761 | 0.945 |
| Runs with an unwanted change, of 150 | 53 | 56 | 44 | 0 | 55 | 10 |
| USD for a run | 0.017 | 0.015 | 0.023 | 0.183 | 0.015 | 0.072 |
| Seconds for a run (the computer was busy) | 58 | 54 | 85 | 51 | 58 | 219 |

The share of checks leaves out those that already held before the run, as the grader of the benchmark does.

- **More thinking made the small model much more dependable.** Against `words`, `max` gained 16 jobs and lost 1. By luck alone a split at least this uneven happens in about 3 of 10,000 tests. This was the main comparison, fixed before the run. Nothing but the setting differs between the two.
- **Sonnet is still clearly better.** Against Sonnet alone, `max` gained 1 job and lost 12 (by luck: about 3 in 1,000). Sonnet was not run again; its numbers are those of the first test, some hours earlier.
- **The price is money and time.** A run with `max` costs nearly five times as much as with `words`, and 39% of a run with Sonnet. It takes about four times as long as either.
- **It still makes mistakes.** 10 of 150 runs with `max` made an unwanted change, in 6 different jobs. The program counts such a change only where it checks for it. Five more runs, all on one deal review, reported a wrong amount; they count as failed, but not among the 10. 18 jobs were right every time, 10 four times of five, 2 never.
- **The same money spent on Sonnet brings less.** Give 34% of the jobs to Sonnet and the rest to `words`, by lot: that costs as much as `max` and would do about 12 jobs.
- `words` did 5 jobs in the first test and 3 in the second, 62 and 68 runs. So much can two tests of the same thing differ.

**What has to be known with it**

- **The 30 jobs were used twice.** `max` was chosen on 42 other jobs. Nobody who chose it had read the 30 jobs or their runs; known were the totals and a few sentences on single jobs and runs.
- **On the 42 practice jobs the gain was smaller:** 47 of 84 runs right instead of 33. Unwanted changes did not become rarer there: 13 runs instead of 14. All of it came from the 22 jobs that Sonnet did too (39 of 44 instead of 25). On the 20 others nothing changed (8 of 40 with both). This was seen afterwards, so it is a hint: more thinking may only help where a job is within reach.
- **In a real office, expect less.** The apps are simulated, and their mailboxes hold 4 to 64 mails.

**Where the gain comes from.** `max` reads more before its first change: 23 times, `words` 15. The number of changes is the same (8.3). An AI agent (Claude) that had not built the program went through the failed runs, mostly with a search program: with `words`, the deciding record was never opened in 66 of 82, with `max` in 17 of 20.

**Three jobs**

- *A job offer.* A last message in the company's chat cut a candidate's bonus by $500. `words` never opened it and promised her $181,500 for the first year, five times of five (in the first test three times). `max` found it: $181,000, five times.
- *Overdue notices.* A customer had just paid $12,000; it stood in the chat. `words` still sent a reminder in four of five runs, `max` in none.
- *A deal review, where `max` fails too.* The new price, $920,000, stood in the record of an online meeting. `max` never opened that record and reported the old $750,000, five times. Sonnet opened it and was right five times.

**How it was checked.** AI agents, not people, ran the test and checked it. One repeated the recorded steps of all 300 runs in fresh apps and graded them again: the same verdict each time. Another read the changes and answers of 27 of the 130 passed runs of `max`. It called three doubtful: a comparison with a competitor that names a discontinued feature as an advantage (twice), and a held design about which nobody was told. It found no sign that the model knew it was being tested; but in 7 of the 150 runs an app showed it a company name with "AutomationBench", and what the model thinks is not recorded, so that is not excluded. The grader's known fault ([issue 65](https://github.com/zapier/AutomationBench/issues/65), see the rules) touches 11 passed runs, 6 of `words` and 5 of `max`; in 10 of them the step was right, the last is a chat message that was corrected.

**One interruption.** The gateway stopped the first start at its limit, because it sets money aside for each call. One run with `max` was cut off before it had changed anything and began anew; the same command did the rest.

## The first final test in detail

- **Its main comparison is not proven.** With introduction and checks (`control`), Haiku gained 4 jobs and lost 1 against Haiku alone. By luck alone a split at least this uneven happens in 38 of 100 tests.
- `words` against `bare`: 3 gained, 1 lost (63 in 100). `control` against `words`: 3 gained, 2 lost (no sign of a difference).
- **Sonnet alone** did 23 jobs that Haiku `control` did not, and lost none (less than 1 in 10,000), at eight times the price of a run.
- **The checks do not make Haiku safe.** With them it still made an unwanted change in 44 of 150 runs. The last stop, holding a change for a person, never acted. Sonnet made none here, but it is not proven safe: in practice it made an unwanted change in 7 of 30 runs, and later in 2 of 42.

**Is the test too easy for Sonnet?** Yes, to show where it fails. In practice, on jobs of an older version of the benchmark, Sonnet did 18 of 30 and 22 of 42 runs right, here 149 of 150. The makers say that the two sets cannot be compared, that these 30 public jobs are easier than their private ones, and that good models are already near the top.

**Did the models know the jobs?** The jobs were published in December 2026, Sonnet's training data ends in October 2026. One of the 30 (`docusign_void_and_resend`) resembles a job of the older public set: it has nearly the same name and shares some texts with it, less than a tenth of its own. The others have no more in common with the older jobs than those have with each other. So it is unlikely, and not excluded. Haiku's training data ends earlier, in June 2026.

**Read one by one:** 20 of the 600 runs, drawn by seed, by an AI agent (Claude) that had not built the program. No failed run looked right to it; one is arguable. One run that passed was not right: it had listed rejected leads in a mail, which its instructions forbid, and the grader did not see it.

**Grader issue 65:** 22 passed runs are touched (5, 7, 5 and 5). 20 of them are one job in which a wrong contract has to be voided, which is right there. The other two are chat messages that were corrected.

## What the practice showed

### Seven versions on 42 other jobs, after the first test

The jobs come from the older public set (`screening.txt`). None of them had been used, and none resembles a used one. 461 runs, USD 22.62, each a line in `results/practice-versions.csv`. `words`, `max`, `note` and `plan` ran two rounds, the others one.

| Version | Runs right | `words`, same rounds | Runs with an unwanted change | USD for a run | Seconds | Same money by lot |
|---|---|---|---|---|---|---|
| `max` | 47 of 84 (56%) | 33 | 13 | 0.041 | 164 | 42% |
| `plan` | 45 of 83 (54%) | 32 | 10 | 0.069 | 76 | 45% |
| `note` | 36 of 84 (43%) | 33 | 12 | 0.012 | 41 | 39% |
| `both` | 19 of 42 (45%) | 20 | 6 | 0.069 | 74 | 50% |
| `strong` | 19 of 42 (45%) | 20 | 6 | 0.062 | 54 | 49% |
| Sonnet `bare` | 22 of 42 (52%) | 20 | 2 | 0.145 | 40 | |

`words` itself: 33 of 84, an unwanted change in 14, USD 0.010 and 39 seconds. "Same money by lot" is what `words` and Sonnet together would do at this price, as above. One run of `plan` is missing because the money ran out.

- **The rule, fixed before:** a version goes on if it has at least 8 of 84 runs more right than `words` (one round: 4 of 42), beats the same money by lot, and does not clearly make more unwanted changes. **`max` and `plan` passed.** Only `max` went through the confirming test.
- **By luck?** A difference like that of `max` happens in 1 of 100 tests, of `plan` in 4, with the job as the unit and by how many runs it differs. The sign test gives 3 and 6. For the best of five versions that is likely, not proven. Hence the confirming test.
- **`max` and Sonnet:** on these jobs no difference in runs right was shown (56% and 52%), but `max` made more unwanted changes: in 13 of 84 runs, Sonnet in 2 of 42. That does not make it as good as Sonnet, see the 30 jobs above.
- **No clear gain:** the guide (`note`), Sonnet as the checker (`strong`), and `plan` with the guide (`both`).
- `words` did 20 runs right in the first round and 13 in the second. No technical cause was found. In the first round alone, `max` and `plan` were each 3 runs ahead.
- `plan` has a fault: a misspelt call can count as a change, so Sonnet decides before anything was read. This happened in 3 of its 83 runs.

### Introduction and checks, before the first test

Haiku on the 60 jobs of the second and the third practice draw, two rounds each; 420 runs with those of Sonnet, each a line in `results/practice.csv`:

| Version | Jobs right in both rounds | Runs right | USD for a run |
|---|---|---|---|
| `bare` | 12 of 60 | 33 of 120 | 0.009 |
| `words` | 20 of 60 | 50 of 120 | 0.010 |
| `control` | 25 of 60 | 54 of 120 | 0.016 |

- `control` against `bare`: 14 jobs gained, 1 lost. By luck alone, a split like this happens once in 1,000 times. The first final test did not repeat this gain.
- `words` against `bare`: 10 gained, 2 lost (4 in 100). `control` against `words`: 7 gained, 2 lost (18 in 100). That the checks alone help is not proven, and they add more than half to the price.
- The program was repaired between the two draws, and two of the repairs were learned from the second one: a sheet that was emptied may be filled again, and how an app displays a record is no mistake. So only the third draw was new to the program.
- A change was held for a person in 2 of the 120 runs with `control`. An AI agent that read the logs judged both stops wrong; the cause was repaired afterwards.
- **For Sonnet no gain is shown.** On 30 of these jobs, one round: 18 right without the introduction and the checks, 18 with them (2 gained, 2 lost), and they cost 40% more (USD 0.211 for a run instead of 0.151).

## How it works

```
bare, words, max, note:  think -> act -> think ... -> end
control, strong:         think -> check -> act -> think ... -> check the result -> repair once, or end
plan, both:              think -> act (read only) -> decide once -> act -> think ... -> compare with the decision -> end
```

1. **An introduction.** All versions but `bare` and Sonnet `bare` are told how to work: look for the company's own rules before the first change, then finish the job and say what was assumed. The words are the same for every job. Only the last sentences differ: `plan` and `both` are told that somebody else decides which changes are made, all the others that each change will be compared with the job and with what they have read.
2. **Think.** The agent decides what to do next. It can search a catalogue of app functions, call one, and read the clock.
3. **Check before each change** (`control`, `strong`). Reading is free. A change first meets fixed rules: exactly the same entry or message is not made twice, unless something was removed in that place in between, and an e-mail address that was found nowhere is sent back once. Then the checking model compares the change with the job and everything read so far.
4. **An objection needs a source.** It must quote the words that the change goes against, and the program looks these words up in the job and in the records. If they are there, the change goes back until it is put right; the fourth try is held for a person. An open question needs a source too. It sends the agent to look, in one step of a job; if the agent then sends the change again, it is made. An objection whose words are not found counts as an open question. If the check says nothing about a change, it is asked once more; without an answer the change is held.
5. **Check the result.** At the end the changed records are read again and compared with the job. What is open, again with a quote, goes back to the agent once.
6. **A decision by the larger model** (`plan`, `both`). Haiku reads, and its first changes wait. Sonnet sees the job and everything that was read, may ask once for more, and writes a work order. Haiku carries it out and compares it once with what was done. There is no other check.
7. **Everything is written down.** Each run leaves a log and a web page that show each step, each change and each reason. `examples/trace.html` is such a page (download it and open it in a browser). Its job is invented and its answers were written beforehand; `scripts/example.py` makes it.

The rules and the guide are meant to be general. None of them names a job, one of the apps or a check of the grader. A test looks in the program and in the guide for the names of all 162 jobs used and for a short list of other words, such as names of apps. Some rules follow how app addresses are often written, for example `chat.postMessage` or `contacts:search`; the comment at the top of `control.py` promises more than this, but the file is frozen.

**Built with:** Python, LangGraph (the steps), the Claude API (Haiku 5.5 and Sonnet 5.6), a Model Context Protocol server (the apps), Pydantic (checked data).

## The rules

[AutomationBench](https://github.com/zapier/AutomationBench) 1.5.0.1 by Zapier gives the jobs, the simulated apps and the grader: a program, not a person and not an AI, looks at the apps afterwards. A job counts as done only if every check of the grader holds and nothing waits for a person.

**The first final test, fixed before the run**

- **Jobs:** the 30 public ones of version 1.5.0.1. They were locked away before the first line of this code was written; nobody who worked on it had seen them.
- **Runs:** Haiku as `bare`, `words` and `control`, Sonnet as `bare`; five rounds each, 600 runs, once.
- **Main comparison:** Haiku, `control` against `bare`, by the jobs right in all five rounds: gained, lost, and the chance of such a split by luck (two-sided sign test). The plan first meant this comparison for Sonnet; it was changed after the practice and before the test. The other comparisons prove nothing by themselves.
- **Broken runs** are repeated at most twice and then count as not done. A run that ends at its limit of steps or cost counts as not done.

**The confirming test, fixed before the run**

- **Jobs:** the same 30, for the second time.
- **Runs:** Haiku as `words` and `max`, side by side, five rounds each, 300 runs, once. The program was frozen before the practice of the seven versions and not changed since. The result is told whatever it is.
- **Main comparison:** `max` against `words`, counted in the same way.
- **Second question:** does `max` reach half of what Sonnet did in the first test? It takes 15 jobs, or 75 runs. It did 18 and 130.

**Practice jobs** come from an older version (1.0.6): three draws of 30, five for each of six lines of business, by seed (`practice.txt`, `practice-2.txt`, `practice-3.txt`), and 42 more for the seven versions (`screening.txt`, seven for each line). `scripts/pick_practice.py` and `scripts/split_jobs.py` drew them; most of the others are kept for a later test. The first choices were made on the first draw. There an earlier form of the checks did worse than none: 5 of 30 runs right, `bare` 8. The guide was learned from runs on used practice jobs, never from the 42 or the 30.

**A known fault of the grader** ([issue 65](https://github.com/zapier/AutomationBench/issues/65)): the simulated apps allow steps that a real app would refuse, and the grader sees only the end. So wrong work can count as right. The grader stays as it is. `scripts/issue_65.py` counts the passed runs in which a message was deleted or overwritten after it was sent, or a document, invoice or envelope was changed after it was closed, sent, paid, voided or completed. The count changes no score.

**Is the comparison fair?** `bare` should be the benchmark's own agent, not a weak opponent. `scripts/compare_with_benchmark.py` sends the jobs of the first draw through both and compares the requests byte for byte: 120 of 120 are the same. The benchmark's loop comes from a package that is not installed here, so it was rebuilt from its source. Both sides take the descriptions of the tools from this program's server, so the script does not test those.

**Is it still the same program?** The new versions were added after the first final test. `bare`, `words` and `control` send the same requests as before: a test compares those of one invented job with checksums of the old program.

## Limits

- The numbers cannot be compared with Zapier's public ranking, which uses other, private jobs.
- `max` is not safe and not as good as Sonnet. Sonnet with less thinking or with the introduction was not measured on the 30 jobs, so there may be a cheaper way to its result.
- The results name the model and the setting that were asked for. What the API reported back was not stored.
- The check is made by a language model. It can let a mistake pass or stop a correct change. That the quoted words exist does not prove that they are understood, or that their author may give orders.
- The fixed rules compare letter by letter. The same message with one more blank is a new one for them, also if the first was held for a person. A right objection with a wrong quote sends a change back only once. If the agent insists on an e-mail address that was found nowhere, the check decides, because a company rule can yield a new address.
- The introduction fits these jobs. That rules often stand in messages, in shared files or on other sheets was learned from the first practice draw. That a missing rule is no reason to leave work undone suits a test in which nobody answers questions; in a real office, asking can be better.
- The introduction also says that changes will be checked. In `words`, `max` and `note` nothing is checked. The comparison does not show what this sentence alone does.
- The simulated apps accept things that real ones may refuse, for example invented company numbers. Real apps need their own access rights, and the agent should only get those that the job needs.

## Run it step by step

Tried with Python 3.13 on Linux; the gateway does not run on Windows. All commands are meant for the folder of this project. Steps 1 to 4 cost nothing, step 5 costs money.

**1. Install.**

```
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-tests.txt
mkdir -p data
```

The agent needs only `requirements.txt`. The two extra packages are imported by the benchmark's own agent, with which one test and `scripts/compare_with_benchmark.py` compare this one.

**2. Get the benchmark.** Its code is not part of this project, and its versions have no tags, so they are named by their commits. Version 1.5.0.1 holds the simulated apps, the grader and the 30 jobs of both final tests; 1.0.6 is only needed for the practice jobs.

```
git clone https://github.com/zapier/AutomationBench ../AutomationBench
git -C ../AutomationBench worktree add --detach ../AutomationBench-1.5.0.1 e1d85becb7390225abee492e154712c9a2566098
git -C ../AutomationBench worktree add --detach ../AutomationBench-1.0.6 4a8e1061254004d9dac807054eed33fad7d1ff14
grep '^version' ../AutomationBench-*/pyproject.toml
export OFFICE_AGENT_BENCHMARK=$(realpath ../AutomationBench-1.5.0.1)
```

The fourth line must show the versions 1.0.6 and 1.5.0.1. The last line is needed again in every new terminal.

**3. Test the program.** The tests use a mock of the Claude API, which is part of the gateway in `apigate/`.

```
python scripts/test.py
python -m office_agent check-frozen
```

The second line says whether the program is still the one of the confirming test.

**4. Read the jobs and rehearse.**

```
python -m office_agent tasks --from ../AutomationBench-1.5.0.1 --out data/tasks.jsonl
python -m office_agent tasks --from ../AutomationBench-1.0.6 --out data/practice.jsonl
head -n 1 practice.txt > data/one.txt
```

They must report 30 and 600 tasks. For the rehearsal, start the mock in a second terminal. It answers without sense, so the jobs are not done right, but every part of the program runs:

```
python3 apigate/gate.py --mode mock --port 18791 --limit-usd 1000 --ledger data/mock-ledger.jsonl
```

Then, in the first terminal:

```
OFFICE_AGENT_BASE_URL=http://127.0.0.1:18791 python -m office_agent run --name rehearsal --tasks data/practice.jsonl --list data/one.txt --arms bare,words,control
```

The dollars that it prints are what such calls would have cost. Nothing is paid. The comparison with the benchmark's own agent costs nothing either and starts a mock of its own:

```
python scripts/compare_with_benchmark.py data/practice.jsonl practice.txt
```

**5. Run it with the Claude API.** This is what the runs cost, at the prices of December 2026:

| What | Runs | USD |
|---|---|---|
| one practice job, Haiku, `bare`, `words` and `control` | 3 | about 0.04 |
| one practice job, Haiku, `max` | 1 | about 0.04 |
| one practice job, Sonnet, `bare` | 1 | about 0.15 |
| seven versions on 42 practice jobs, as above | 461 | 22.62 |
| first final test, Haiku, three versions, five rounds | 450 | 8.11 |
| first final test, Sonnet `bare`, five rounds | 150 | 27.42 |
| confirming test, Haiku, `words` and `max`, five rounds | 300 | 13.05 |

By default the program talks to the gateway, which holds the API key and stops at a fixed amount. Start it in a second terminal; `KEY_FILE` is a file that holds your key and nothing else:

```
python3 apigate/gate.py --mode live --port 18790 --limit-usd 5 --key-file KEY_FILE:5
```

The limit counts everything that the gateway has booked so far, earlier runs too. Before each call it sets aside the most that the call can cost, so the limit has to be a few dollars above the price in the table. If it is reached, start the gateway with a higher one and give the same command again. More in `apigate/README.md`.

Without the gateway, set `OFFICE_AGENT_BASE_URL=https://api.anthropic.com` and `ANTHROPIC_API_KEY`. Then only the limit for each job holds (`MAX_USD`), and none for the whole run. If nothing answers at the address, each run tries for two to three minutes without a word on the screen and then ends as `api_error`.

One practice job, about USD 0.08:

```
OFFICE_AGENT_MODEL=claude-haiku-5-5 python -m office_agent run --name first --tasks data/practice.jsonl --list data/one.txt --arms bare,words,control,max
```

**Choose the model and how much it thinks:**

- `OFFICE_AGENT_MODEL` is the model of the agent. **Without it, it is Sonnet,** in every version, at ten times the price or more. Only the version `sonnet` (Sonnet `bare` in the tables) needs no such setting.
- `OFFICE_AGENT_EFFORT` is how much it thinks: `low`, `medium`, `high`, `xhigh` or `max`. The version `max` always uses `max`, so `--arms max` is the same as `--arms words` with `OFFICE_AGENT_EFFORT=max`. Only `medium` and `max` were measured here.
- `OFFICE_AGENT_CHECK_MODEL` and `OFFICE_AGENT_CHECK_EFFORT` do the same for the checks in `control`. `strong`, `plan` and `both` always ask Sonnet.

`--arms` takes one or more of `bare,words,control,max,note,strong,plan,both,sonnet`, `--list screening.txt` the 42 jobs.

The confirming test once more, about an hour, and the first final test, about 50 minutes if both lines run at the same time:

```
OFFICE_AGENT_MODEL=claude-haiku-5-5 python -m office_agent run --name confirm --tasks data/tasks.jsonl --arms words,max --rounds 5 --parallel 12 --frozen
OFFICE_AGENT_MODEL=claude-haiku-5-5 python -m office_agent run --name final-haiku --tasks data/tasks.jsonl --arms bare,words,control --rounds 5 --parallel 10 --frozen
OFFICE_AGENT_MODEL=claude-sonnet-5-6 python -m office_agent run --name final-sonnet --tasks data/tasks.jsonl --arms bare --rounds 5 --parallel 5 --frozen
```

A stopped run goes on with the same command: finished jobs are not repeated. Runs that broke are repeated with `--retry-broken`. Each run has a limit in dollars for each job.

**6. Look at the numbers.**

```
python scripts/final_table.py --confirm
python scripts/final_table.py --versions
python scripts/final_table.py
python scripts/final_table.py --practice
python -m office_agent report --name first
python scripts/issue_65.py confirm
python scripts/final_report.py final-haiku final-sonnet
```

The first four lines work without a run of your own. They work out the numbers above from the tables in `results/`, which have one line for each run: `confirming-test.csv`, `practice-versions.csv`, `final-test.csv` and `practice.csv`. The columns are explained at the top of the script. The other lines need runs of your own with these names. Their logs are in `runs/NAME/traces`, as web pages too. The texts of the jobs and the logs behind these tables are not published, except for a few sentences of one job in `docs/agent-replay.gif`.

## Settings

Environment variables with the prefix `OFFICE_AGENT_`, for example `OFFICE_AGENT_CONTROL=false`.

| Name | Default | Meaning |
|---|---|---|
| `MODEL` | `claude-sonnet-5-6` | Claude model of the agent |
| `EFFORT` | `medium` | how much the agent thinks |
| `CONTROL` | `True` | the control layer; off = the bare agent. For `words` use `--arms` |
| `MAX_STEPS` | `50` | most answers of the agent for one task, the benchmark's own limit |
| `MAX_TOKENS` | `64,000` | longest single answer of the agent, the benchmark's own value |
| `MAX_USD` | `3.0` | cost limit for one task; no new call is made once it is reached |
| `CHECK_MODEL` | `empty` | model of the control layer; empty = the same as the agent |
| `CHECK_EFFORT` | `medium` | how much the control layer thinks |
| `CHECK_MAX_TOKENS` | `16,000` | longest single answer of the control layer |
| `RETURNS_BEFORE_HOLD` | `3` | how often changes to one address are sent back before the next one is held for a person |
| `EVIDENCE_CHARS` | `60,000` | longest piece of one app answer that the control layer reads |
| `BASE_URL` | `http://127.0.0.1:18790` | address of the Claude API or of a gateway in front of it |
| `TRIES` | `8` | tries for one call when the API is busy or fails |
| `LONGEST_WAIT` | `60` | longest pause in seconds between two tries |
| `TIMEOUT` | `900` | seconds before a silent connection is given up |
| `BENCHMARK` | `../public/automationbench/code-1.5.0.1` | folder of the AutomationBench code: simulated apps and grader. The default fits only the author's folders and is frozen, so set it as in step 2 above |
