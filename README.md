<h1 align="center">Reliability test for AI agents</h1>

<p align="center">What makes a small AI model dependable, and what each step costs</p>

<p align="center"><b>With the most thinking it did 18 of 30 office jobs right every time instead of 3,<br />for nearly five times the money and about four times the time.<br />The larger model is still clearly better: 29 of 30, for 18 US cents a run instead of 7.</b></p>

<p align="center">
  <a href="requirements.txt"><img src="https://img.shields.io/badge/Python-3.13-blue" alt="Python 3.13" /></a>
  <a href="requirements.txt"><img src="https://img.shields.io/badge/LangGraph-1.3-blue" alt="LangGraph 1.3" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green" alt="MIT License" /></a>
</p>

> [!TIP]
> See how a check stops a mail to the wrong supplier, without installing anything:
> download [examples/trace.html](examples/trace.html), an invented run, and open it in
> a browser.

![Every run of three versions of the agent on the same 30 jobs, right or wrong: Haiku with instructions 3 of 30 jobs right in all five rounds, with the most thinking as well 18, Sonnet alone 29](docs/agent-runs.gif)

[The full report](https://zahanych-ai.github.io/agent-reliability-test/) has more videos, charts and all tables.

## Aims

AI agents file bills, answer customers and change records. The project has two
aims.

- **Count what holds every time.** An agent that is right most of the time still
  needs somebody who checks everything. So a job counts here only if it is right
  in all five rounds.
- **Show what each step is worth.** More thinking, better instructions, a layer of
  checks and a better model all promise a more dependable agent. We measure each
  one on the same jobs, with its price.

More thinking made the small model much more dependable. The gain from
instructions and checks is not proven, and we say so.

## How it works

The agent does office jobs in simulated business apps, such as filing supplier
bills or planning interviews. The jobs come from
[AutomationBench](https://github.com/zapier/AutomationBench), a public test by
Zapier. A program looks at the apps at the end and decides whether the job is
done. The small model is Claude Haiku 5.5, the larger one Claude Sonnet 5.6. The
main versions are:

- **`bare`.** The agent alone, built like the benchmark's own agent.
- **`words`.** It first reads a short introduction: look for the company's rules
  before the first change, then finish the job and say what was assumed.
- **`control`.** It has the introduction, and every change is checked before it
  is made. An objection must quote its source, and the program looks it up.
- **`max`.** It has the introduction, and the API setting `effort` stands at `max`
  instead of `medium`. Nothing else differs from `words`.

With `max` the agent reads more before its first change: 23 times, `words` 15. One
job shows what that brings. A last message in the company's chat had cut a
candidate's bonus by $500. `words` never opened it and promised her $181,500 for the
first year, five times of five (in the first test three times). `max` wrote $181,000,
five times of five.

![Replay of both agents on this job, side by side: with normal thinking the chat message stays unread and the offer letter is wrong, with the most thinking it is read and the letter is right](docs/agent-replay.gif)

There were two tests on the same 30 jobs. The first compared `bare`, `words`,
`control` and Sonnet. Then seven versions were tried on 42 other jobs, and the best
one, `max`, went through a confirming test beside `words`. Nobody who chose it had
read the 30 jobs or their runs; known were the totals and a few sentences on single
jobs and runs.

A program counts the results. AI agents (Claude), not people, ran the tests and
checked them. One that had not built the program read 20 of the 600 runs of the
first test; one of them had passed and was not right. Another read the changes and
answers of 27 of the 130 passed runs of `max` and called three doubtful. No person
has read them. The rules were fixed before each test, and the program was frozen
with [checksums](FROZEN.txt). [The details](docs/details.md) describe the rules and
the practice.

## Results

30 jobs, five rounds, both tests on 2026-12-27. The first cost USD 35.53 for 600
runs, the confirming one USD 13.05 for 300:

| | Haiku `bare` | Haiku `words` | Haiku `control` | Sonnet `bare` | Haiku `words`, again | Haiku `max` |
| --- | --- | --- | --- | --- | --- | --- |
| Test | first | first | first | first | confirming | confirming |
| **Jobs right in all five rounds, of 30** | 3 | 5 | 6 | **29** | 3 | **18** |
| Runs right, of 150 | 48 | 62 | 72 | 149 | 68 | 130 |
| Runs with an unwanted change, of 150 | 53 | 56 | 44 | 0 | 55 | 10 |
| USD for a run | 0.017 | 0.015 | 0.023 | 0.183 | 0.015 | 0.072 |
| Seconds for a run | 58 | 54 | 85 | 51 | 58 | 219 |

- **More thinking** gained 16 jobs against `words` and lost 1. Luck alone gives a
  split at least this uneven in about 3 of 10,000 tests.
- **The better model** did 12 jobs that `max` did not, and lost 1. It is also four
  times as fast. Sonnet was not run again for the confirming test.
- **Instructions and checks** gained 4 jobs for Haiku and lost 1. Luck alone gives
  a split at least this uneven in 38 of 100 tests.
- **Other ideas** brought no clear gain in practice: a guide learned from old runs,
  and Sonnet as the checker. One did gain, but was not tested further: Haiku reads,
  Sonnet decides, Haiku carries it out. [All seven versions](docs/details.md#what-the-practice-showed)
- **No version is proven safe.** `max` made an unwanted change in 10 of 150 runs.
  Sonnet made none here, but did in 7 of 30 practice runs and later in 2 of 42.

## Repository layout

| Folder | Purpose |
| --- | --- |
| [`office_agent/`](office_agent) | The agent in all its versions and the program that runs the jobs |
| [`apigate/`](apigate/README.md) | A gateway to the Claude API with a hard spending limit, and a mock of the API |
| [`results/`](results) | One line for each run of both tests and of the practice |
| [`scripts/`](scripts) | Tables, comparison with the benchmark's own agent |
| [`tests/`](tests) | Tests of the agent and of the published numbers |
| [`examples/`](examples) | One invented run as a web page |
| [`docs/`](docs/details.md) | The details: rules, practice, limits, all steps |

## Commands

Install the packages and get the benchmark first. Tried with Python 3.13 on
Linux:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-tests.txt
git clone https://github.com/zapier/AutomationBench ../AutomationBench
git -C ../AutomationBench worktree add --detach ../AutomationBench-1.5.0.1 e1d85becb7390225abee492e154712c9a2566098
export OFFICE_AGENT_BENCHMARK=$(realpath ../AutomationBench-1.5.0.1)
mkdir -p data
```

| Command | Purpose | Cost |
| --- | --- | --- |
| `python scripts/test.py` | Runs all tests with the mock | none |
| `python -m office_agent check-frozen` | Says whether the program is still the one of the confirming test | none |
| `python scripts/final_table.py --confirm` | Works out the confirming test from `results/` | none |
| `python scripts/final_table.py` | The same for the first test | none |
| the same with `--versions` or `--practice` | The practice after and before the first test | none |
| [One practice job](docs/details.md#run-it-step-by-step) | Haiku in four versions, with the real API | about USD 0.08 |
| [The confirming test](docs/details.md#run-it-step-by-step) | All 300 runs | USD 13.05 |

## Limits

- The 30 jobs were used twice.
- On other jobs the gain was smaller. On the 42 practice jobs `max` did 47 of 84
  runs right, `words` 33 and Sonnet 22 of 42. All of the gain came from the 22 jobs that Sonnet did
  too. Unwanted changes did not become rarer there: 13 runs instead of 14.
- The apps are simulated, and their mailboxes hold 4 to 64 mails. In a real
  office, expect less. Real apps also need their own access rights.
- For Sonnet the test is too easy to show where it fails. Sonnet with less thinking
  was not measured. Zapier says that these public jobs are easier than its private
  ones.
- The jobs were published in December 2026, and Sonnet's training data ends in
  October 2026. One job resembles an older public one. Haiku's training data ends in
  June 2026. That either model knew the jobs is unlikely, but not excluded.
- The program that decides sees only the end, so wrong work can count as right
  ([issue 65](https://github.com/zapier/AutomationBench/issues/65)). An unwanted
  change is counted only where the program checks for it: five reports with a wrong
  amount are not among the 10.
- [More limits](docs/details.md#limits), those of the checks too, are written down
  one by one.

## Related projects

- [AutomationBench](https://github.com/zapier/AutomationBench) provides the jobs,
  the simulated apps and the program that decides. Our numbers cannot be compared
  with its public ranking, which uses other, private jobs.
- [τ-bench](https://github.com/sierra-research/tau2-bench) tests agents that talk
  with customers and have to follow rules. Its measure pass^k also asks whether an
  agent succeeds in every one of several trials
  ([paper](https://arxiv.org/abs/2406.12045)).
- [LangGraph](https://github.com/langchain-ai/langgraph) runs the steps of the
  agent.
- [Model Context Protocol](https://github.com/modelcontextprotocol/python-sdk)
  connects the agent with the apps.
- [verifiers](https://github.com/PrimeIntellect-ai/verifiers) by Prime Intellect
  runs the benchmark's own agent. We rebuilt its loop from its source to compare
  that agent with ours.

## Licensing

The code is under the [MIT License](LICENSE). AutomationBench is (c) 2026 Zapier,
Inc., also under the MIT License. It is not copied here, except for a few sentences of
one job in `docs/agent-replay.gif`.
[THIRD-PARTY.md](THIRD-PARTY.md) lists the work of others.
