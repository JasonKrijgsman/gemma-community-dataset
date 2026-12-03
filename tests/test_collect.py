"""Tests for collect.py: identity, copies, regrading, personal reports, and the contact
detail that pack.py keeps out of public files.

All names, tasks and agent output here are made up.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import collect  # noqa: E402
import pack  # noqa: E402
import recognition as R  # noqa: E402

PATCH = "--- a/widget.py\n+++ b/widget.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"


def trace_doc(agent_text, model="gemma-4-31b-it-qat-w4a16-ct", session="s-1", stamp="2026-11-01T10:00:00Z", base=1):
    return {"schema_version": "ATIF-v1.7", "session_id": session,
            "agent": {"name": "adk-eval-core", "version": "1.0", "model_name": model},
            "steps": [{"step_id": base, "timestamp": stamp, "source": "user", "message": "Fix the widget."},
                      {"step_id": base + 1, "timestamp": stamp, "source": "agent", "model_name": model,
                       "message": agent_text,
                       "tool_calls": [{"tool_call_id": f"call-{session}", "function_name": "bash",
                                       "arguments": {"command": "pytest -q tests/test_widget.py"}}]}],
            "final_metrics": {"total_prompt_tokens": 100, "total_steps": 2}}


def make_bucket(parent, user, bucket="private", attempts=(), ref=None, version_time=None, contributor=None,
                tasks=None, name=None, at_root=False):
    """A bucket as pack.py builds it, in a folder named after the bucket. With ref, it sits in the
    folder collect.py fetch makes for that dataset, with the stamp beside that folder; at_root puts
    the bucket at the top of the download, as in a published public copy."""
    dest = Path(parent) / (ref.replace("/", "__") if ref else (name or user))
    root = dest if at_root else dest / bucket
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    c = {"kaggle_username": user, "credit_name": user.title()}
    c.update(contributor or {})
    pack.write_json(root / "contribution.json", {"collection": pack.COLLECTION, "bucket": bucket, "contributor": c})
    run = root / "runs" / "r1"
    run.mkdir(parents=True)
    rows = []
    for a in attempts:
        files = {}
        if a.get("trace") is not None:
            p = run / "traces" / f"{a['id']}.json"
            p.parent.mkdir(exist_ok=True)
            p.write_text(json.dumps(a["trace"], indent=a.get("indent")), encoding="utf-8")
            files["trace"] = p.relative_to(root).as_posix()
        if a.get("patch") is not None:
            p = run / "patches" / f"{a['id']}.patch"
            p.parent.mkdir(exist_ok=True)
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(a["patch"])
            files["patch"] = p.relative_to(root).as_posix()
        files.update(a.get("files") or {})
        rows.append({"attempt_id": a["id"], "instance_id": a.get("iid", "widget_1"), "repo": "acme/widget",
                     "repeat": a.get("repeat"), "models": a.get("models", []), "resolved": True,
                     "competition_task": a.get("comp", False), "files": files})
    pack.write_json(run / "run.json", {"id": "r1", "model": None})
    with open(run / "attempts.jsonl", "w", encoding="utf-8", newline="\n") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))
    if tasks:
        (root / "tasks" / "ts1").mkdir(parents=True)
        pack.write_json(root / "tasks" / "ts1" / "task_set.json", {"id": "ts1", "source": "made up", "licence": "MIT",
                                                                   "statement_author": "human"})
        with open(root / "tasks" / "ts1" / "tasks.jsonl", "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(json.dumps(t) + "\n" for t in tasks))
    pack.write_checksums(root)
    if ref:
        pack.write_json(collect.stamp_path(dest), {"ref": ref, "version_time": version_time, "at": version_time})
    return root


def attempt(aid, text="I changed x to 2 and the widget test passes now.", patch=PATCH, **kw):
    return dict({"id": aid, "trace": trace_doc(text), "patch": patch}, **kw)


def load_made_up_competition(tmp):
    """Load a made-up competition task list. pack.py stores no keys, and without a task list
    build keeps everything private and check refuses a public bucket (fail closed)."""
    comp = Path(tmp) / "competition-tasks.jsonl"
    comp.write_text(json.dumps({"instance_id": "gizmo_9001", "repo": "madeup/gizmo",
                                "base_commit": "d1e2f3a4b5c6" * 3 + "d1e2",
                                "problem_statement": "The made up gizmo spins backwards whenever the "
                                                     "sprocket counter overflows at midnight."}) + "\n",
                    encoding="utf-8")
    pack.load_competition_tasks(comp)


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="collect-test-"))
        self.saved = (collect.STORE, collect.INBOX)
        collect.STORE = self.tmp / "store"
        collect.INBOX = self.tmp / "inbox"
        pack.reset_competition_extras()
        load_made_up_competition(self.tmp)

    def tearDown(self):
        collect.STORE, collect.INBOX = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)
        pack.reset_competition_extras()

    def rows(self, sql, args=()):
        con = collect.db()
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def raw(self):
        return R.read_store(collect.STORE / "master.sqlite")

    # ------------------------------------------------------------------ identity

    def test_impersonation_is_refused(self):
        inbox = self.tmp / "inbox"
        make_bucket(inbox, "alice", attempts=[attempt("a1")], ref="alice/gemma4-agent-community-alice-private",
                    version_time="2026-11-01T00:00:00Z")
        collect.ingest([inbox])
        make_bucket(inbox, "alice", attempts=[attempt("m1", text="Mallory's own work, claimed as Alice's.")],
                    ref="mallory/gemma4-agent-community-x-private", version_time="2026-11-02T00:00:00Z")
        collect.ingest([inbox])
        self.assertEqual(self.rows("SELECT key, owner FROM contributions"), [("alice:private", "alice")])
        self.assertEqual(self.rows("SELECT attempt_id FROM attempts"), [("a1",)])

    def test_owner_must_be_known(self):
        local = make_bucket(self.tmp / "local", "tester", attempts=[attempt("t1")])
        collect.ingest([local])
        self.assertEqual(self.rows("SELECT count(*) FROM contributions"), [(0,)])  # never "unknown"
        collect.ingest([local], local_owner="someone")
        self.assertEqual(self.rows("SELECT count(*) FROM contributions"), [(0,)])  # name differs from owner
        collect.ingest([local], local_owner="tester")
        self.assertEqual(self.rows("SELECT key, origin, ref FROM contributions"), [("tester:private", "local", None)])
        with self.assertRaises(SystemExit):
            collect.ingest([local], local_owner="../x")

    def test_planted_fetch_stamp_is_refused(self):
        inbox = self.tmp / "inbox"
        root = make_bucket(inbox, "alice", attempts=[attempt("a1")], ref="alice/gemma4-agent-community-alice",
                           version_time="2026-11-01T00:00:00Z")
        # Inside Alice's download, a folder claiming to be Victim's, with its own stamp beside it.
        make_bucket(root.parent, "victim", bucket="public", attempts=[attempt("v1", text="planted")],
                    ref="victim/gemma4-agent-community-v", version_time="2026-10-01T00:00:00Z", at_root=True)
        collect.ingest([inbox])
        self.assertEqual(self.rows("SELECT owner FROM contributions"), [("alice",)])
        lone = make_bucket(self.tmp / "elsewhere", "victim", attempts=[attempt("v2")], name="not-the-ref-folder")
        pack.write_json(collect.stamp_path(lone.parent), {"ref": "victim/gemma4-agent-community-v"})
        collect.ingest([self.tmp / "elsewhere"])
        self.assertEqual(self.rows("SELECT owner FROM contributions"), [("alice",)])

    def test_public_copy_and_private_upload_of_one_owner(self):
        inbox = self.tmp / "inbox"
        private_ref, public_ref = "alice/gemma4-agent-community-alice-private", "alice/gemma4-agent-community-alice"
        # The private upload holds public/ and private/; the approved public copy holds public/ alone.
        for bucket, aid in (("public", "p1"), ("private", "q1")):
            make_bucket(inbox, "alice", bucket=bucket, attempts=[attempt(aid, text=f"work {aid}")], ref=private_ref,
                        version_time="2026-11-05T00:00:00Z")
        make_bucket(inbox, "alice", bucket="public", attempts=[attempt("p1", text="work p1")], ref=public_ref,
                    version_time="2026-11-04T00:00:00Z", at_root=True)
        collect.ingest([inbox])
        rows = dict((k, (r, lr)) for k, r, lr in self.rows("SELECT key, ref, listed_ref FROM contributions"))
        self.assertEqual(rows, {"alice:public": (private_ref, public_ref), "alice:private": (private_ref, None)})
        self.assertEqual(self.raw()["contributors"]["alice"]["datasets"], [public_ref])
        self.assertEqual(self.rows("SELECT count(*) FROM attempts WHERE collision IS NOT NULL"), [(0,)])
        make_bucket(inbox, "alice", bucket="public", attempts=[attempt("p1", text="work p1")], ref=public_ref,
                    version_time="2026-11-09T00:00:00Z", at_root=True)  # a newer public copy wins
        collect.ingest([inbox])
        self.assertEqual(self.rows("SELECT ref FROM contributions WHERE key='alice:public'"), [(public_ref,)])

    def test_model_class_comes_from_the_trace_not_the_row(self):
        make_bucket(self.tmp / "l", "tester", attempts=[
            attempt("t1", models=["gemma-4-31b-it"], trace=trace_doc("done", model="claude-sonnet-9")),
            attempt("t2", text="another fix, written differently", models=["claude-sonnet-9"])])
        collect.ingest([self.tmp / "l"], local_owner="tester")
        self.assertEqual(dict(self.rows("SELECT attempt_id, model_class FROM attempts")),
                         {"t1": "restricted", "t2": "restricted"})
        make_bucket(self.tmp / "l", "tester", attempts=[attempt("t3")])
        collect.ingest([self.tmp / "l"], local_owner="tester")
        self.assertEqual(self.rows("SELECT model_class FROM attempts"), [("gemma-31b",)])

    def test_files_outside_the_bucket_are_ignored(self):
        outside = self.tmp / "l" / "tester" / "outside.patch"
        outside.parent.mkdir(parents=True)
        outside.write_text(PATCH, encoding="utf-8")
        root = make_bucket(self.tmp / "l", "tester", attempts=[{"id": "t1", "trace": trace_doc("x"),
                                                                "files": {"patch": "../outside.patch"}}])
        collect.ingest([self.tmp / "l"], local_owner="tester")
        self.assertEqual(self.rows("SELECT count(*) FROM attempts"), [(0,)])  # pack.check refuses the bucket
        self.assertIsNone(collect.inside(root, "../outside.patch"))         # and ingest would not follow it
        self.assertEqual(collect.inside(root, "runs/r1/traces/t1.json"), (root / "runs/r1/traces/t1.json").resolve())

    def test_an_old_store_gains_the_new_columns(self):
        collect.STORE.mkdir(parents=True)
        con = sqlite3.connect(collect.STORE / "master.sqlite")
        con.executescript("CREATE TABLE contributions(key TEXT PRIMARY KEY, ref TEXT, bucket TEXT, version TEXT, "
                          "path TEXT NOT NULL, kaggle_username TEXT, credit_name TEXT, team_name TEXT, "
                          "co_author_ok INTEGER, contact_ok INTEGER, tool_version TEXT, created_utc TEXT, "
                          "ingested_utc TEXT, counts TEXT);")
        con.close()
        cols = {r[1] for r in self.rows("PRAGMA table_info(contributions)")}
        self.assertTrue({"owner", "origin", "version_time", "public_counts_ok", "affiliation"} <= cols)

    # ------------------------------------------------------------------ copies

    def copy_pair(self):
        inbox = self.tmp / "inbox"
        copied = trace_doc("I changed x to 2 and the widget test passes now.", model="gemma-4-31b-it-renamed",
                           session="s-99", stamp="2026-11-04T23:59:00Z", base=40)
        make_bucket(inbox, "bob", ref="bob/gemma4-agent-community-bob-private", version_time="2026-11-05T00:00:00Z",
                    attempts=[{"id": "renamed-id", "iid": "widget_1", "trace": copied, "indent": 2,
                               "patch": PATCH.replace("\n", "   \r\n")},
                              attempt("bob-own", text="A different route: I guarded the empty case.")])
        collect.ingest([inbox])  # the copy arrives first
        make_bucket(inbox, "alice", ref="alice/gemma4-agent-community-alice-private",
                    version_time="2026-11-01T00:00:00Z", attempts=[attempt("orig")])
        collect.ingest([inbox])
        return inbox

    def test_copy_is_held_for_review_and_the_earliest_version_keeps_it(self):
        inbox = self.copy_pair()
        found = [json.loads(x) for x in (collect.STORE / "collisions.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(found), 1)
        c = found[0]
        self.assertEqual((c["status"], c["proposed_keeper"]), ("awaiting review", "alice"))
        self.assertEqual(sorted(h["owner"] for h in c["holders"]), ["alice", "bob"])
        state = dict(((k, (d, col)) for k, d, col in self.rows("SELECT attempt_id, duplicate_of, collision FROM attempts")))
        self.assertEqual(state["orig"], (None, c["fingerprint"]))
        self.assertEqual(state["renamed-id"], ("alice:private/orig", c["fingerprint"]))
        self.assertEqual(state["bob-own"], (None, None))
        why = {a["order"][3]: a["excluded"] for a in self.raw()["attempts"]}
        self.assertEqual(why["alice:private/orig"], "copy held for review")
        self.assertEqual(why["bob:private/renamed-id"], "duplicate")
        self.assertIsNone(why["bob:private/bob-own"])
        # The release ships the earliest holder's attempt only.
        collect.export(self.tmp / "release", snapshots=False)
        shipped = [r["attempt_id"] for r in pack.iter_jsonl(self.tmp / "release" / "private" / "data" / "attempts.jsonl")]
        self.assertEqual(sorted(shipped), ["bob-own", "orig"])
        # A newer upload from Alice keeps her earliest version time.
        make_bucket(inbox, "alice", ref="alice/gemma4-agent-community-alice-private",
                    version_time="2026-11-10T00:00:00Z", attempts=[attempt("orig")])
        collect.ingest([inbox])
        found = [json.loads(x) for x in (collect.STORE / "collisions.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(found[0]["proposed_keeper"], "alice")
        # Review: Alice keeps it and it counts for her again.
        collect.resolve_collision(c["fingerprint"], "alice", "Alice's version came first")
        why = {a["order"][3]: a["excluded"] for a in self.raw()["attempts"]}
        self.assertIsNone(why["alice:private/orig"])
        self.assertEqual(why["bob:private/renamed-id"], "duplicate")
        collect.resolve_collision(c["fingerprint"], "none")
        why = {a["order"][3]: a["excluded"] for a in self.raw()["attempts"]}
        self.assertEqual(why["alice:private/orig"], "copy held for review")
        with self.assertRaises(SystemExit):
            collect.resolve_collision(c["fingerprint"], "mallory")

    def test_fingerprint_ignores_renames_but_not_work(self):
        d = self.tmp / "fp"
        d.mkdir()
        (d / "a.json").write_text(json.dumps(trace_doc("same words")), encoding="utf-8")
        (d / "b.json").write_text(json.dumps(trace_doc("same   words", session="other", stamp="2026-12-01T00:00:00Z",
                                                       base=7), indent=3), encoding="utf-8")
        (d / "c.json").write_text(json.dumps(trace_doc("different words")), encoding="utf-8")
        (d / "p1").write_text(PATCH, encoding="utf-8")
        (d / "p2").write_text("index 1234abc..5678def 100644\n" + PATCH.replace("\n", "  \n"), encoding="utf-8")
        fp = collect.fingerprint
        self.assertEqual(fp(d / "p1", d / "a.json"), fp(d / "p2", d / "b.json"))
        self.assertNotEqual(fp(d / "p1", d / "a.json"), fp(d / "p1", d / "c.json"))
        # No patch and no agent output: nothing of its own to protect, so no fingerprint.
        (d / "empty.json").write_text(json.dumps({"steps": [{"source": "user", "message": "Fix it"}]}), encoding="utf-8")
        (d / "none.patch").write_text("", encoding="utf-8")
        self.assertIsNone(fp(d / "none.patch", d / "empty.json"))

    # ------------------------------------------------------------------ regrading

    def test_regrade_queue_grades_missing_patches_and_queues_reference_fixes(self):
        make_bucket(self.tmp / "l", "tester", attempts=[attempt("t1"), attempt("t2", text="no patch", patch="")])
        task = {"instance_id": "widget_9", "repo": "acme/widget", "base_commit": "c" * 40, "patch": PATCH,
                "test_patch": "", "problem_statement": "The widget breaks on an empty queue."}
        make_bucket(self.tmp / "l", "tester", bucket="public", tasks=[task])
        collect.ingest([self.tmp / "l"], local_owner="tester")
        queue = self.tmp / "store" / "q.jsonl"
        collect.regrade_queue(queue, curator="tester")  # only the curator's own work runs on this PC
        lines = [json.loads(x) for x in queue.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(sorted(x["attempt_key"].split("/")[-1] if not x["attempt_key"].startswith("task:")
                                else "task" for x in lines), ["t1", "task"])
        self.assertEqual(self.rows("SELECT regrade_resolved, regrade_note FROM attempts WHERE attempt_id='t2'"),
                         [(0, collect.NO_PATCH)])
        results = self.tmp / "store" / "r.jsonl"
        results.write_text("".join(json.dumps({"attempt_key": x["attempt_key"], "resolved": True}) + "\n"
                                   for x in lines), encoding="utf-8")
        collect.regrade_import(results)
        self.assertEqual(self.rows("SELECT regrade_resolved FROM attempts WHERE attempt_id='t1'"), [(1,)])
        self.assertEqual([t["verified"] for t in self.raw()["tasks"]], [True])

    def test_curator_contribution_is_regraded_as_a_fixed_sample(self):
        # The curator's runs were graded by the official grader already: only a sample goes again.
        make_bucket(self.tmp / "mine", "boss", attempts=[attempt(f"c{i}", text=f"curator fix number {i}")
                                                          for i in range(5)])
        tasks = [{"instance_id": f"widget_{i}", "repo": "acme/widget", "base_commit": "c" * 40, "patch": PATCH,
                  "test_patch": "", "problem_statement": f"The widget breaks on input {i}."} for i in range(3)]
        make_bucket(self.tmp / "mine", "boss", bucket="public", tasks=tasks)
        collect.ingest([self.tmp / "mine"], local_owner="boss")
        make_bucket(self.tmp / "theirs", "alice", attempts=[attempt(f"a{i}", text=f"alice fix number {i}")
                                                             for i in range(3)])
        collect.ingest([self.tmp / "theirs"], local_owner="alice")
        queue = self.tmp / "store" / "q.jsonl"

        def queued():
            collect.regrade_queue(queue, curator="boss", curator_sample=2)
            lines = [json.loads(x) for x in queue.read_text(encoding="utf-8").splitlines()]
            return sorted(x["attempt_key"] for x in lines)

        first = queued()
        boss = [k for k in first if k.startswith("boss:")]
        refs = [k for k in first if k.startswith("task:boss:")]
        self.assertEqual(len(boss), 2)
        self.assertEqual(len(refs), 2)
        # Strangers' code never runs on the curator's PC (review A1): their attempts go to the cloud batch.
        self.assertEqual([k for k in first if k.startswith("alice:")], [])
        self.assertEqual(queued(), first)  # the same sample on every run
        results = self.tmp / "store" / "r.jsonl"
        results.write_text("".join(json.dumps({"attempt_key": k, "resolved": True}) + "\n" for k in first),
                           encoding="utf-8")
        collect.regrade_import(results)
        self.assertEqual(queued(), [])  # graded once, never queued again
        self.assertEqual(self.rows("SELECT count(*) FROM attempts a JOIN contributions c ON c.key=a.contribution "
                                   "WHERE c.owner='boss' AND a.regrade_resolved IS NULL"), [(3,)])

    # ------------------------------------------------------------------ reports

    def test_report_folders_are_private_datasets(self):
        inbox = self.tmp / "inbox"
        make_bucket(inbox, "alice", ref="alice/gemma4-agent-community-alice-private", version_time="2026-11-01T00:00:00Z",
                    attempts=[attempt("a1", iid="shared_1"), attempt("a2", iid="alice_only_7", text="x")])
        make_bucket(inbox, "bob", ref="bob/gemma4-agent-community-bob-private", version_time="2026-11-02T00:00:00Z",
                    attempts=[attempt("b1", iid="shared_1", text="bob's way"), attempt("b2", iid="bob_only_3", text="y")],
                    contributor={"credit_name": "Robert Secretname"})
        collect.ingest([inbox])
        con = collect.db()
        con.execute("UPDATE attempts SET regrade_resolved=1")
        con.commit()
        con.close()
        out = self.tmp / "reports"
        collect.report(out)
        for user in ("alice", "bob"):
            meta = json.loads((out / user / "dataset-metadata.json").read_text(encoding="utf-8"))
            owner, slug = meta["id"].split("/")
            self.assertEqual(owner, pack.CURATOR_KAGGLE)
            self.assertTrue(slug.endswith(pack.PRIVATE_SUFFIX))
            self.assertLessEqual(len(slug), pack.SLUG_MAX)
            self.assertEqual(meta["licenses"], [{"name": "other"}])
        steps = (out / "SHARE-STEPS.md").read_text(encoding="utf-8")
        for line in steps.splitlines():
            if "kaggle datasets" in line:
                self.assertNotIn("--public", line)
        self.assertIn("add `alice` as a viewer", steps)
        alice = (out / "alice" / "report.md").read_text(encoding="utf-8")
        self.assertIn("against everyone who contributed", alice)
        self.assertIn("alice\\_only\\_7", alice)
        for bad in ("Secretname", "bob_only", "bob\\_only"):
            self.assertNotIn(bad, alice)
        self.assertTrue((out / "FIELD-curator-only.md").exists())
        self.assertFalse(any(p.name.startswith("FIELD") for p in out.glob("*/*")))
        long_a, long_b = collect.report_slug("a" * 60), collect.report_slug("a" * 59 + "b")
        self.assertLessEqual(len(long_a), pack.SLUG_MAX)
        self.assertNotEqual(long_a, long_b)


# ------------------------------------------------------------------ contact detail (pack.py)

def write_run(d: Path, iid="widget_7"):
    (d / "traces").mkdir(parents=True)
    (d / "patches").mkdir()
    with open(d / "task_results.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps({"instance_id": iid, "repo": "acme/widget", "resolved": True}) + "\n")
    (d / "traces" / f"trace_{iid}.json").write_text(json.dumps(trace_doc("Fixed the widget.")), encoding="utf-8")
    (d / "patches" / f"{iid}.patch").write_text(PATCH, encoding="utf-8")


class ContactTest(unittest.TestCase):
    CONTACT = "discord widgetwizard42"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="contact-test-"))
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        pack.reset_competition_extras()
        load_made_up_competition(self.tmp)
        write_run(self.tmp / "work" / "results" / "run_01")
        self.saved = collect.STORE
        collect.STORE = self.tmp / "store"

    def tearDown(self):
        collect.STORE = self.saved
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)
        pack.reset_competition_extras()

    def build(self, **contributor):
        plan_path = self.tmp / "pack-plan.json"
        plan = pack.scan([str(self.tmp / "work")], plan_path)
        for k in ("public_counts_ok", "affiliation", "contact"):
            self.assertIn(k, plan["contributor"])
            self.assertIsNone(plan["contributor"][k])
        plan["contributor"].update({"kaggle_username": "tester", "credit_name": "Tester"}, **contributor)
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        pack.build(plan_path, self.tmp / "contribution", force=True)
        return self.tmp / "contribution"

    def public_text(self, out):
        return "\n".join(p.read_text(encoding="utf-8", errors="replace")
                         for p in (out / "public").rglob("*") if p.is_file())

    def test_contact_only_in_the_private_bucket(self):
        out = self.build(contact=self.CONTACT, public_counts_ok=True, affiliation="Example Lab", co_author_ok=True)
        self.assertNotIn(self.CONTACT, self.public_text(out))
        pub = json.loads((out / "public" / "contribution.json").read_text(encoding="utf-8"))
        self.assertNotIn("contact", pub["contributor"])
        self.assertEqual((pub["contributor"]["public_counts_ok"], pub["contributor"]["affiliation"]),
                         (True, "Example Lab"))
        priv = json.loads((out / "private" / "contribution.json").read_text(encoding="utf-8"))
        self.assertEqual(priv["contributor"]["contact"], self.CONTACT)
        self.assertEqual(sorted(p.name for p in (out / "private").rglob("*") if p.is_file()),
                         ["SHA256SUMS", "contribution.json", "dataset-metadata.json"])
        summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
        self.assertIn("Contact given: yes, in the private dataset only", summary)
        self.assertNotIn(self.CONTACT, summary)
        # The curator's store never holds it either.
        collect.ingest([out], local_owner="tester")
        self.assertNotIn(self.CONTACT.encode(), (collect.STORE / "master.sqlite").read_bytes())
        self.assertEqual(R.read_store(collect.STORE / "master.sqlite")["contributors"]["tester"]["public_counts_ok"], True)

    def test_no_contact_no_private_bucket(self):
        out = self.build()
        self.assertFalse((out / "private").exists())
        self.assertIn("Contact given: no", (out / "SUMMARY.md").read_text(encoding="utf-8"))

    def test_check_fails_a_public_bucket_with_a_contact(self):
        out = self.build(contact=self.CONTACT)
        pub = out / "public"
        self.assertEqual(pack.check(pub, quiet=True)[0], [])
        trace = next(pub.glob("runs/*/traces/*.json"))
        original = trace.read_text(encoding="utf-8")
        doc = json.loads(original)
        doc["steps"][1]["message"] += f" Ask me on {self.CONTACT}."
        trace.write_text(json.dumps(doc), encoding="utf-8")
        pack.write_checksums(pub)
        self.assertTrue(any("(contact)" in e for e in pack.check(pub, quiet=True)[0]))
        trace.write_text(original, encoding="utf-8")
        rec = json.loads((pub / "contribution.json").read_text(encoding="utf-8"))
        rec["contributor"]["contact"] = None
        pack.write_json(pub / "contribution.json", rec)
        pack.write_checksums(pub)
        self.assertTrue(any("contact field" in e for e in pack.check(pub, quiet=True)[0]))

    def test_roundtrip_with_a_local_owner(self):
        out = self.build(contact=self.CONTACT)
        collect.ingest([out])  # no recorded owner: refused
        con = collect.db()
        self.assertEqual(con.execute("SELECT count(*) FROM contributions").fetchone()[0], 0)
        con.close()
        collect.ingest([out], local_owner="tester")
        collect.report(self.tmp / "reports")
        self.assertTrue((self.tmp / "reports" / "tester" / "report.md").exists())
        collect.export(self.tmp / "release", snapshots=False)
        rows = list(pack.iter_jsonl(self.tmp / "release" / "public" / "data" / "attempts.jsonl"))
        self.assertEqual([r["instance_id"] for r in rows], ["widget_7"])
        release = "\n".join(p.read_text(encoding="utf-8", errors="replace")
                            for p in (self.tmp / "release").rglob("*") if p.is_file() and p.suffix != ".gz")
        self.assertNotIn(self.CONTACT, release)


if __name__ == "__main__":
    unittest.main()
