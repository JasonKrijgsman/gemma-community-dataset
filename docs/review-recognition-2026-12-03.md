# Hostile review of the recognition design, 3 December 2026

An independent Opus 5.5 review attacked the recognition design (collect.py report,
recognition.py, the share card and the promises in docs/forum-post-draft.md). Verdict: not
ready to promise. Simulation scripts: `C:\Users\jason\AppData\Local\Temp\recog-review-217195291\pooled.py`
with `sim2.py` beside it.

## Findings, most severe first

1. Identity is self-declared. `ingest()` keys a contribution by the `kaggle_username` inside
   `contribution.json`, not by the Kaggle dataset owner, and first deletes all rows under that
   key. Anyone can publish a dataset claiming "victim" and replace the victim's numbers.
   Buckets without a username all become `unknown:public` and overwrite each other.
   Fix: key on the dataset owner from the ref, refuse a mismatch, never accept "unknown".
2. Copies take credit. Duplicates match only on `attempt_id`, first ingested wins. If B copies
   A's attempts, A's later upload becomes the duplicate and ships under B's name. Renamed ids
   pass entirely. Fix: fingerprint patch plus trace, the earliest Kaggle dataset version wins,
   collisions go to manual review.
3. Self-built tasks dominate. Only the builder tries them, so every fix counts as rare; the
   curator's own 4,000 tasks would top his own highlight reel. Fix: rarity only on tasks at
   least 10 teams tried; credit task building separately; list the curator outside comparisons.
4. Grades fall back to self-grades (`COALESCE(regrade, resolved)`). Fix: fixed only when
   `regrade_resolved = 1`; show null as ungraded.
5. Card and report use different rules and buckets; one Claude team on the 129 tasks wipes out
   the Gemma teams' rare fixes. Fix: one shared function, computed within each model class.
6. Wrong unit: a five-person team uploading separately counts as five fixers. Fix: count by
   competition team (leaderboard members) and credit every member.
7. Zeros embarrass: the card prints "RARE FIXES 0" in the accent colour. Fix: show only
   non-zero stats.

## Simulation (10 seeds per size; share with zero rare fixes / median / top contributor)

| Rule | 10 | 100 | 1,000 |
| --- | --- | --- | --- |
| Old card (public only, at most 2 fixers) | 85% / 0 / 218 | 88% / 0 / 1,005 | 94% / 0 / 2,573 |
| Old report (at most 2 fixers of at least 3) | 32% / 1 / 16 | 99% / 0 / 0 | 100% / 0 / 0 |
| At most 10% of at least 10, all repeats | 65% / 0 / 4 | 70% / 0 / 8 | 66% / 0 / 14 |
| Same, first 3 attempts | 49% / 1 / 3 | 48% / 1 / 9 | 49% / 1 / 14 |
| **Recommended: same, first attempt** | 47% / 1 / 3 | 42% / 1 / 9 | 41% / 1 / 17 |
| Sum of 1/fixers, median | 7.0 | 0.87 | 0.09 |
| Hardest fix, median share | 0.20 | 0.11 | 0.11 |

With all repeats counted, teams with 20 or more repeats averaged 3.7 rare fixes against 0.17
for single-run teams; with the first attempt only, 1.3 against 1.5.

## Recommended rule

The unit is the competition team, compared within model class. A task is rare when at least
10 teams tried it and at most 10% of them fixed it (at least one). Each team counts with its
first officially regraded attempt on the task (lowest repeat index), as Kaggle scores each
task once. Add "Hardest fix: 1 in N teams fixed it". Below 10 teams, show neither. Say on the
page that contributors chose what to share.

## Private bucket

Counts from competition-task attempts may appear publicly (the rule protects tasks, tests and
statements; a count is like a leaderboard score): attempts, competition tasks fixed out of
129, rare-fix count, hardest-fix share, field distributions without task ids. Never task ids,
repositories, statements, per-task solve rates or which tasks someone fixed. Leave
closed-model runs out. The post promises only the curator sees private attempts, so ask an
opt-in question in pack.py first.

## Fairness

Never rank contributors. List alphabetically, group by model size, adapter and teacher model,
and record harness version and budget per run.

## Promise check and rewording (applied to the forum draft the same day)

- Profile and dataset links: only for public contributors; "to your public dataset, if you share one".
- Co-authorship: needs legal name, affiliation, consent and a way to reach people (Kaggle has
  no direct messages): ask in pack.py, keep the contact in the private bucket only.
- Badge and card: host SVG and PNG on the Hugging Face repo (LinkedIn needs PNG); drop
  "Kaggle profile" unless it can show an image.
- Highlight reel: "your agent's hardest fixes on your card; tasks that may be published are
  listed by name on the rare-fixes page".
- Personal report: one private Kaggle dataset per contributor, shared with their username;
  "against everyone who contributed", not "the whole field".
- Citation: names contributors who opt in; CC BY 4.0 requires users to credit the dataset.
- Idea credit: cannot be attributed; "when a finding rests on one team's runs or notes, it names that team".
