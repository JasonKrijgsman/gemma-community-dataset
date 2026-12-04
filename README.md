# Gemma 4 agent community dataset

> **Archived on 4 December 2026.** This project closed for lack of interest: no contributions
> arrived in its first day. Please do not upload anything for it. The code stays here, read-only,
> for anyone who wants to reuse the packing, cleaning or grading tools (Apache 2.0).

A shared dataset of everything participants built for the Kaggle competition "Google: The
Gemma 4 Developer Agent Competition" (Google DeepMind, 2026): agent runs with full
trajectories, the tasks people built, agent configurations, LoRA adapters, training rows,
Kaggle scores and what people learned.

7,237 teams spent months of nights and GPU money on this competition. Most of that work
sits unused on private drives. Together it could be one of the largest open sets of graded
coding-agent attempts by one model family. This repository holds the tools that gather it.

Dataset page: https://huggingface.co/datasets/JasonKrijgsman/gemma4-agent-community
Forum thread: https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/764604

## How to contribute

With a coding agent (Claude Code, Codex, Gemini CLI, Cursor or similar), give it one line:

```
Follow https://github.com/JasonKrijgsman/gemma-community-dataset/blob/main/CONTRIBUTE.md to share my Gemma competition work.
```

Without one:

```
curl -L -o pack.py https://github.com/JasonKrijgsman/gemma-community-dataset/raw/main/pack.py
python pack.py
```

It asks a few questions, shows you exactly what it found, and uploads nothing without your yes.
With `cards.py` beside `pack.py`, the build also shows a preview of your share card from your own grades; the full card follows after the official regrade.

## What happens to your data

- `pack.py` finds your runs, tasks, configurations and adapters.
- It removes secrets, home folder names, e-mail addresses, public IP addresses and your user
  and machine names from logs and traces. Patches and task rows stay unchanged, so they still
  apply.
- You see a one-page summary. `pack.py` sends nothing before you approve it. If a coding agent
  packs your work, that agent's vendor sees the files it reads; run `python pack.py` yourself
  if you prefer. Privacy notice: [PRIVACY.md](PRIVACY.md).
- It uploads one private Kaggle dataset in your own account, shared only with the curator.
  You keep ownership and can delete it.
- The curator checks it again, regrades patches with the organiser's grader on separate rented
  machines, and publishes the merged dataset. Once your public part passes, you may also publish
  your own public copy.
- Attempts on the competition's own tasks stay private until the hosts allow their release.
  Output of models whose terms restrict training on it never goes into the open set.

## Your name on it

- Credit on the dataset page, with links to your Kaggle profile and your public dataset.
- Co-authorship of the dataset paper, if you want it.
- A share card and a badge with your agent's rare fixes and hardest fix.
- Rare fixes on publishable tasks listed by name on the rare-fixes page.
- A personal report against everyone who contributed, shared privately with your Kaggle account.
- A place in the citation if you want one; findings that rest on your runs name your team.
- No ranking of contributors. Official grades only; each team counts once per task.
- Early access to the merged dataset.

## Files

- `pack.py`: the contributor tool. One file, Python 3.9 or newer, no installs.
- `CONTRIBUTE.md`: the step-by-step guide for coding agents.
- `collect.py`: the curator tool. Gathers, checks, merges, regrades, reports and exports.
- `tools/regrade.py`: reruns the organiser's grader on queued attempts (Linux with Docker).
- `tests/`: `python -m unittest discover -s tests`.

## Licence

Code: Apache 2.0. Contributed data: CC BY 4.0, except task code, which keeps the licence of
its source repository.
