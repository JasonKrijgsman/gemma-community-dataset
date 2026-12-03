#!/usr/bin/env python3
"""Self-test: load the competition's tasks.jsonl the way pack.py does and print counts only.

Usage: python tools/make_competition_keys.py PATH/TO/competition/tasks.jsonl [--other OTHER.jsonl ...]

pack.py stores no competition keys. It builds them in memory at run time from the
competition's own tasks.jsonl: `scan --competition-tasks PATH`, or the GEMMA_COMPETITION_TASKS
environment variable, read when pack is imported. This tool writes nothing. It loads the file,
then reports how many tasks and keys it gave and how many of those tasks pack recognises by
identity and by statement. With --other it also counts how many rows of another tasks.jsonl
(own or held-out tasks) are flagged as competition tasks; that number should be 0.

It prints numbers only, never task ids, repositories, commits or statement text.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pack  # noqa: E402


def rows(path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def flagged(row) -> bool:
    return bool(pack.is_competition_task(row.get("instance_id"), row.get("repo"), row.get("base_commit"))
                or pack.has_competition_statement(row.get("problem_statement")))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tasks", help="the competition's tasks.jsonl")
    ap.add_argument("--other", action="append", default=[], help="another tasks.jsonl to count false flags in")
    args = ap.parse_args(argv)
    pack.reset_competition_extras()  # count this file alone, not one named by the environment
    n = pack.load_competition_tasks(args.tasks)
    if not n:
        sys.exit("no task rows read; nothing would be recognised")
    by_id = by_statement = 0
    for row in rows(args.tasks):
        by_id += bool(pack.is_competition_task(row.get("instance_id"), row.get("repo"), row.get("base_commit")))
        by_statement += bool(pack.has_competition_statement(row.get("problem_statement")))
    print(f"{n} tasks, {len(pack.EXTRA_KEYS)} identity keys, {len(pack.EXTRA_STATEMENTS)} statement window keys "
          "(in memory only)")
    print(f"recognised by identity: {by_id} of {n}; by statement: {by_statement} of {n}")
    ok = by_id == n
    for other in args.other:
        total = hits = 0
        for row in rows(other):
            total += 1
            hits += flagged(row)
        print(f"other file {total} rows: {hits} flagged as competition tasks")
        ok = ok and hits == 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
