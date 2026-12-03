# Forum post (posted 3 Dec 2026: https://www.kaggle.com/competitions/gemma-4-developer-agent/discussion/764604)

Venue: the main-track discussion forum of the competition. Repository: https://github.com/JasonKrijgsman/gemma-community-dataset
Attach docs/cards/tiles-strong.png (made-up contributor) as the example card image.

---

**Title:** Let's turn our 72,666 uploads into one open dataset

7,237 teams around the world spent two months teaching Gemma 4 to fix real bugs. Every team
now has a pile of graded attempts on disk, plus tasks, prompts and adapters. Alone, each pile
tells one team's story. Together it could be one of the largest open records of coding agents
at work: one model family, one harness, thousands of different ideas.

I'd like to build that dataset with you, and give it to everyone.

**What it gives all of us**

- See which ideas worked across thousands of teams, not only in your own runs.
- Train on everyone's passing attempts, not only yours.
- Learn which tasks are truly hard, and why agents fail them.
- Start the next agent, or the next competition, from where all of us ended.

**What you get back**

Every contributor gets a personal pack, built from your agent's own runs:

- **Your share card, in three styles.** For LinkedIn, GitHub or your own site. It shows what
  your agent really did: the tasks it fixed, every task in the field as one dot with yours lit
  up, your rare fixes (tasks that at most 1 in 10 teams fixed) and your toughest fix ("1 in 41
  teams fixed this"). Pick the style you like best. Example below.
- **Your agent's report card,** shared privately with your Kaggle account: how it did on every
  task against everyone who contributed, where it beat the field and where it got stuck. The
  task-by-task feedback a single leaderboard number never gives you.
- **Your name on the dataset.** Credited on the dataset page with a link to your Kaggle
  profile, in the citation, and as a co-author of the dataset paper if you want. Every paper and
  model built on this data credits the dataset.
- **Your rare fixes by name** on the dataset's rare-fixes page, wherever the tasks may be
  published.
- **Your own public copy,** once it passes the checks, linked from the main dataset. Its
  upvotes are yours.
- **A badge** for your GitHub profile or README.

There is no ranking of contributors. Every grade comes from the official grader, each team
counts once per task, and your card shows what your agent did well.

[example card image]

**How to send it: ten minutes, mostly your AI's.** Tell your coding agent (Claude Code,
Codex, Gemini CLI, Cursor):

> Follow https://github.com/JasonKrijgsman/gemma-community-dataset/blob/main/CONTRIBUTE.md to share my Gemma competition work.

The organiser's harness writes the same folder layout for everyone, so the agent finds your
runs easily. It removes keys, home folder names and e-mail addresses, and shows you a one-page
summary. Nothing leaves your machine until you say yes. Then it uploads to a private Kaggle
dataset in your own account, shared only with me. I check everything again, rerun every patch
with the official grader and publish the merged dataset. No coding agent? Run
`python pack.py` and answer a few questions.

**What I'm collecting.** Everything is optional; the tool takes what exists.

- Every attempt: the full trajectory with thinking and tool calls, the patch, the test output,
  the grade, time and tokens. Failed attempts teach as much as passes.
- Tasks you built: issue, repository and commit, tests, reference fix and environment.
- Agent configurations, LoRA adapters and training rows, with the models that wrote them.
- Your Kaggle upload list with public and private scores.
- What you tried and what happened, including what did not work.

**Your data stays yours**

- It sits in your own Kaggle account, private and shared only with me, and you can delete it.
- Nothing becomes public before my checks. Attempts on the competition's 129 public tasks stay
  private until the hosts say they may be published (question below). Your card shows numbers
  from them only if you say yes, and never which tasks they were.
- Output of models whose terms restrict training on it (GPT, Claude, Gemini) stays out of the
  open set.

The merged dataset goes on Hugging Face, with a copy on Kaggle, under CC BY 4.0. My own data
goes in first: the 26,000 graded attempts from my writeup, plus training recordings on about
4,000 tasks I built from public GitHub issues.

**Two questions for the hosts**

1. Now that the competition has ended, may attempts on the 129 public tasks go into an open dataset?
2. Could you release the hidden test tasks, and the public, private and runtime scores of all
   72,666 uploads without team names? With those, everyone could study what really moved the
   score.

Let's make the work count twice: once in the competition, and once for everyone who builds
the next agent. If your work does not fit the tool, reply here and I'll add support for it.
