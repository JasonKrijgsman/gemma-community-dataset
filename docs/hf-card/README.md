---
license: cc-by-4.0
pretty_name: Gemma 4 agent community dataset
language:
- en
tags:
- code
- agents
- software-engineering
- swe-bench
- gemma
- trajectories
size_categories:
- 10K<n<100K
---

# Gemma 4 agent community dataset

An open dataset built together by the participants of the Kaggle competition
"Google: The Gemma 4 Developer Agent Competition" (Google DeepMind, 2026).

7,237 teams spent two months teaching Gemma 4 to fix real bugs in Python repositories. This
dataset gathers what they built: agent attempts with full trajectories, patches and grades,
the tasks people made themselves, agent configurations, LoRA adapters, training rows, Kaggle
scores and what people learned.

**Status: collecting contributions.** The first release follows once contributions are
checked and every patch is regraded with the organiser's official grader.

## Contribute

Tell your coding agent (Claude Code, Codex, Gemini CLI, Cursor):

> Follow https://github.com/JasonKrijgsman/gemma-community-dataset/blob/main/CONTRIBUTE.md to share my Gemma competition work.

It finds your runs, removes keys and personal details, shows you a one-page summary, and
uploads nothing without your yes. Questions and dataset links go in the
[forum thread](https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/764604).

## What contributors get

- A share card in three styles and a badge, with your agent's own numbers.
- A private report on how your agent did against everyone who contributed.
- Credit on this page, in the citation and, if you want, as co-author of the dataset paper.
- Your rare fixes by name on the rare-fixes page, where the tasks may be published.

![Example share card (made-up contributor)](assets/example-card.png)

## What will be in it

- `data/attempts.jsonl`: one row per attempt: task, model, contributor, the contributor's grade
  and the official regrade, time and tokens.
- `data/trajectories-*.jsonl.gz`: the full agent trajectory (ATIF), final patch and test output.
- `data/tasks.jsonl`: self-built tasks with repository, base commit, reference fix and tests,
  each with its source and licence.
- `packages/`, `adapters/`, `training/`: agent configurations, LoRA adapters and training rows,
  with the models that wrote them.

Attempts on the competition's own 129 public tasks stay private until the hosts allow their
release. Output of models whose terms restrict training on it is never part of the open set.

## Licence

CC BY 4.0 for contributed data. Task code keeps the licence of its source repository; tasks
taken from other datasets keep their notices (for example SWE-rebench, CC BY 4.0, Nebius;
SWE-bench-Live, MIT).

## Curator

Jason Krijgsman ([Kaggle](https://www.kaggle.com/jasonkrijgsman)). Contributors are listed here
as the dataset grows.
