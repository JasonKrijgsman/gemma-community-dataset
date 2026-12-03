"""Tests for pipeline.py and deliver.py on made-up contributions. No network and no WSL:
the Kaggle CLI and the regrade runner are small stub scripts (KAGGLE_CMD, PIPELINE_REGRADE_CMD).
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import deliver  # noqa: E402
import pack  # noqa: E402
import pipeline  # noqa: E402

PATCH = "--- a/widget.py\n+++ b/widget.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
FAKE_TOKEN = "KGAT_" + "f4ke" * 8

KAGGLE_STUB = r'''
import csv, json, os, shutil, sys
here = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(here, "kaggle-stub.json")))
log = open(os.path.join(here, "kaggle-calls.txt"), "a")
log.write(" ".join(sys.argv[1:]) + "\n"); log.close()
a = sys.argv[1:]
if a[:2] == ["datasets", "download"]:
    print("token seen: " + os.environ.get("KAGGLE_API_TOKEN", ""))  # fetch keeps CLI output out of the log
    open(os.path.join(here, "kaggle-env.txt"), "a").write("token seen: " + os.environ.get("KAGGLE_API_TOKEN", "") + "\n")
if cfg.get("fail"):
    sys.exit(3)
if a[:2] == ["datasets", "list"]:
    page = a[a.index("--page") + 1]
    w = csv.writer(sys.stdout)
    w.writerow(["ref", "lastUpdated", "totalBytes"])
    if page == "1":
        for ref, when in cfg["refs"].items():
            w.writerow([ref, when, cfg.get("sizes", {}).get(ref, "")])
elif a[:2] == ["datasets", "download"]:
    ref, dest = a[a.index("-d") + 1], a[a.index("-p") + 1]
    shutil.copytree(os.path.join(cfg["src"], ref.replace("/", "__")), dest, dirs_exist_ok=True)
'''

REGRADE_STUB = r'''
import json, sys
a = sys.argv[1:]
q, out = a[a.index("--queue") + 1], a[a.index("--out") + 1]
if json.load(open(q.rsplit("state", 1)[0] + "regrade-stub.json")).get("fail"):
    sys.exit(4)
with open(out, "a") as f:
    for line in open(q):
        if line.strip():
            row = json.loads(line)
            f.write(json.dumps({"attempt_key": row["attempt_key"], "resolved": True, "note": "stub"}) + "\n")
'''


def trace(text, model="gemma-4-31b-it-qat-w4a16-ct"):
    return {"schema_version": "ATIF-v1.7", "session_id": "s", "agent": {"name": "x", "model_name": model},
            "steps": [{"step_id": 1, "source": "user", "message": "Fix the widget."},
                      {"step_id": 2, "source": "agent", "model_name": model, "message": text,
                       "tool_calls": [{"tool_call_id": "c", "function_name": "bash",
                                       "arguments": {"command": "pytest -q"}}]}]}


def make_download(src: Path, user: str, slug: str):
    """A private bucket as pack.py builds it, inside the folder a Kaggle download unpacks to."""
    root = src / f"{user}__{slug}" / "private"
    run = root / "runs" / "r1"
    (run / "traces").mkdir(parents=True)
    (run / "patches").mkdir()
    pack.write_json(root / "contribution.json", {"collection": pack.COLLECTION, "bucket": "private",
                                                 "contributor": {"kaggle_username": user, "credit_name": user.title()}})
    rows = []
    for i in range(2):
        aid = f"{user}-a{i}"
        (run / "traces" / f"{aid}.json").write_text(json.dumps(trace(f"{user} changed line {i}")), encoding="utf-8")
        with open(run / "patches" / f"{aid}.patch", "w", encoding="utf-8", newline="") as f:
            f.write(PATCH.replace("x = 2", f"x = {i + 2}  # {user}"))
        rows.append({"attempt_id": aid, "instance_id": f"widget_{i}", "repo": "acme/widget", "resolved": True,
                     "models": [], "files": {"trace": f"runs/r1/traces/{aid}.json",
                                             "patch": f"runs/r1/patches/{aid}.patch"}})
    pack.write_json(run / "run.json", {"id": "r1", "model": None})
    (run / "attempts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    pack.write_checksums(root)


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pipeline-test-"))
        self.root = self.tmp / "root"
        self.src = self.tmp / "src"
        self.stubs = self.tmp / "stubs"
        self.stubs.mkdir()
        (self.stubs / "kaggle_stub.py").write_text(KAGGLE_STUB, encoding="utf-8")
        (self.stubs / "regrade_stub.py").write_text(REGRADE_STUB, encoding="utf-8")
        refs = {}
        for user in ("ada", "bo"):
            slug = f"{pack.COLLECTION}-private"[:50]
            make_download(self.src, user, slug)
            refs[f"{user}/{slug}"] = "2026-12-01 10:00:00"
        self.cfg = {"refs": refs, "src": str(self.src)}
        self.write_cfg()
        self.root.mkdir()
        pack.write_json(self.root / "regrade-stub.json", {})
        self.env = {"KAGGLE_CMD": f"{sys.executable} {self.stubs / 'kaggle_stub.py'}",
                    "PIPELINE_REGRADE_CMD": json.dumps([sys.executable, str(self.stubs / "regrade_stub.py")]),
                    "KAGGLE_API_TOKEN": FAKE_TOKEN}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_cfg(self):
        pack.write_json(self.stubs / "kaggle-stub.json", self.cfg)

    def daily(self, *extra):
        return pipeline.main(["daily", "--root", str(self.root), "--wsl-root", "none", "--no-png",
                              "--date", "2026-12-04", "--min-free-gb", "0", *extra])

    def summaries(self):
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((self.root / "logs").glob("daily-*.json"))]

    def status(self, summary):
        return {s["step"]: s["status"] for s in summary["steps"]}

    def test_dry_run_plans_every_step_and_runs_nothing(self):
        self.assertEqual(self.daily("--dry-run"), 0)
        s = self.summaries()[-1]
        self.assertEqual(list(self.status(s)), list(pipeline.STEPS))
        self.assertEqual(set(self.status(s).values()), {"planned"})
        self.assertFalse((self.root / "store").exists())
        self.assertFalse((self.stubs / "kaggle-calls.txt").exists())

    def test_whole_run_then_rerun_skips_done_work(self):
        self.assertEqual(self.daily(), 0)
        s = self.summaries()[-1]
        self.assertEqual(s["verdict"], "PASS", s)
        rec = self.root / "recognition" / "2026-12-04"
        rel = self.root / "release" / "2026-12-04"
        self.assertTrue(pipeline.complete(rec) and pipeline.complete(rel))
        for user in ("ada", "bo"):
            for style in pipeline.STYLES:
                self.assertTrue((rec / "cards" / f"{user}-{style}.svg").is_file(), (user, style))
            self.assertTrue((rec / "badges" / f"{user}.svg").is_file())
            self.assertTrue((self.root / "reports" / user / "report.md").is_file())
        self.assertTrue((rel / "private" / "data" / "attempts.jsonl").is_file())
        downloads = (self.stubs / "kaggle-calls.txt").read_text().count("download")
        self.assertEqual(downloads, 2)

        self.assertEqual(self.daily(), 0)
        st = self.status(self.summaries()[-1])
        for step in ("ingest", "regrade", "recognition", "export"):
            self.assertEqual(st[step], "skipped", step)
        self.assertEqual((self.stubs / "kaggle-calls.txt").read_text().count("download"), downloads)
        self.assertFalse(list((self.root / "release").glob("*.partial*")))

    def test_failure_stops_cleanly(self):
        # Only the curator's own attempts are graded on this PC, so the curator contributes here.
        slug = f"{pack.COLLECTION}-private"[:50]
        make_download(self.src, pack.CURATOR_KAGGLE, slug)
        self.cfg["refs"][f"{pack.CURATOR_KAGGLE}/{slug}"] = "2026-12-01 10:00:00"
        self.write_cfg()
        pack.write_json(self.root / "regrade-stub.json", {"fail": True})
        self.assertEqual(self.daily(), 1)
        s = self.summaries()[-1]
        self.assertTrue(s["verdict"].startswith("FAIL at regrade"), s["verdict"])
        self.assertNotIn("report", self.status(s))
        self.assertFalse((self.root / "release").exists())
        self.assertIn("FAIL at regrade", (self.root / "logs" / "last-verdict.txt").read_text())

        self.cfg["fail"] = True
        self.write_cfg()
        self.assertEqual(self.daily(), 1)
        self.assertTrue(self.summaries()[-1]["verdict"].startswith("FAIL at discover"))

    def test_a_refused_download_is_in_the_summary_and_the_rest_goes_on(self):
        ada = next(r for r in self.cfg["refs"] if r.startswith("ada/"))
        self.cfg["sizes"] = {ada: 30 * 2 ** 30}  # Kaggle lists it above the 20 GB cap
        self.write_cfg()
        self.assertEqual(self.daily(), 0)
        s = self.summaries()[-1]
        self.assertEqual(len(s["refused_downloads"]), 1)
        # The summary names the dataset by a short hash and a fixed code, never by its ref (review C5).
        self.assertEqual(s["refused_downloads"][0], f"dataset {pipeline.cloudgrade.short_tag(ada)}: dataset-too-large")
        self.assertNotIn("ada", json.dumps(s))
        refused = [json.loads(x) for x in (self.root / "inbox" / "refused.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(refused[-1]["ref"], ada)  # the curator-only file maps the hash back
        self.assertTrue(s["verdict"].startswith("PASS (1 download(s) refused"), s["verdict"])
        self.assertIn("refused", (self.root / "logs" / "last-verdict.txt").read_text())
        self.assertTrue((self.root / "reports" / "bo" / "report.md").is_file())
        self.assertFalse((self.root / "reports" / "ada").exists())
        self.assertEqual(self.daily("--allow-large", ada), 0)  # the curator lifts the cap for that one
        self.assertNotIn("refused_downloads", self.summaries()[-1])
        self.assertTrue((self.root / "reports" / "ada" / "report.md").is_file())

    def test_token_never_reaches_the_logs(self):
        self.daily()
        self.assertIn(FAKE_TOKEN, (self.stubs / "kaggle-env.txt").read_text())  # the Kaggle call had it
        for p in (self.root / "logs").iterdir():
            self.assertNotIn(FAKE_TOKEN, p.read_text(encoding="utf-8"), p.name)
            self.assertNotIn("token seen", p.read_text(encoding="utf-8"), p.name)  # CLI output stays out

    def test_contributed_names_stay_out_of_logs_and_summaries(self):
        """Attack-path review C5: owners, slugs and folder names never reach a log, summary or verdict."""
        self.daily()
        for p in list((self.root / "logs").iterdir()):
            text = p.read_text(encoding="utf-8")
            for name in ("ada", "bo__", "/bo", "Ada"):
                self.assertNotIn(name, text.replace(str(self.root), "ROOT"), (p.name, name))

    def test_regrade_child_gets_no_token(self):
        env = pipeline.child_env(False)
        self.assertNotIn("KAGGLE_API_TOKEN", env)
        self.assertEqual(pipeline.child_env(True)["KAGGLE_API_TOKEN"], FAKE_TOKEN)

    def test_wsl_paths(self):
        root = Path(r"A:\gemma-community-dataset")
        self.assertEqual(pipeline.wsl_path(r"A:\gemma-community-dataset\inbox\x.patch", root, "/mnt/a/gemma-community-dataset"),
                         "/mnt/a/gemma-community-dataset/inbox/x.patch")
        self.assertEqual(pipeline.default_wsl_root(root), "/mnt/a/gemma-community-dataset")


class DeliverTest(PipelineTest):
    # Inherit only the fixture, not the pipeline tests above.
    test_dry_run_plans_every_step_and_runs_nothing = None
    test_whole_run_then_rerun_skips_done_work = None
    test_failure_stops_cleanly = None
    test_a_refused_download_is_in_the_summary_and_the_rest_goes_on = None
    test_token_never_reaches_the_logs = None
    test_contributed_names_stay_out_of_logs_and_summaries = None
    test_regrade_child_gets_no_token = None
    test_wsl_paths = None

    def test_dry_run_steps_do_nothing_outward(self):
        self.assertEqual(self.daily(), 0)
        calls = (self.stubs / "kaggle-calls.txt").read_text()
        for step in ("hf-release", "kaggle-private", "packs", "approvals", "announce"):
            self.assertEqual(deliver.main([step, "--root", str(self.root), "--hf-user", "someone"]), 0, step)
        self.assertEqual((self.stubs / "kaggle-calls.txt").read_text(), calls)
        self.assertIn("add viewer `ada`", (self.root / "deliver" / "SHARING-CHECKLIST.md").read_text())

    def test_refuses_private_files_in_public_destination(self):
        self.assertEqual(self.daily(), 0)
        rel = self.root / "release" / "2026-12-04"
        leak = rel / "public" / "private" / "secret.jsonl"
        leak.parent.mkdir(parents=True)
        leak.write_text("{}\n", encoding="utf-8")
        rec = pipeline.complete(rel)
        rec["files"] = pipeline.tree_manifest(rel)
        pack.write_json(rel / "COMPLETE.json", rec)
        self.assertEqual(deliver.main(["hf-release", "--root", str(self.root), "--hf-user", "someone"]), 2)

    def test_refuses_competition_attempt_rows(self):
        stage = self.tmp / "pub"
        (stage / "data").mkdir(parents=True)
        (stage / "data" / "attempts.jsonl").write_text(json.dumps({"attempt_key": "k", "competition_task": 1}) + "\n")
        self.assertTrue(deliver.public_problems(stage))

    def test_refuses_a_changed_release(self):
        self.assertEqual(self.daily(), 0)
        (self.root / "release" / "2026-12-04" / "extra.txt").write_text("late", encoding="utf-8")
        self.assertEqual(deliver.main(["hf-release", "--root", str(self.root), "--hf-user", "someone"]), 2)

    def test_approvals_step_sends_only_the_checked_list(self):
        """Review 3, finding 1: the approval list pack.py publish reads is a public dataset in the
        curator's account. The step sends it only with --yes, and only the checked list."""
        approvals = self.root / "approvals" / "approvals.json"
        entry = {"owner": "ada", "sha256": "a" * 64, "approved_utc": "2026-12-03T12:00:00Z"}
        pack.write_json(approvals, [entry])
        self.assertEqual(deliver.main(["approvals", "--root", str(self.root)]), 0)
        self.assertFalse((self.stubs / "kaggle-calls.txt").exists())
        stage = self.root / "deliver" / "approvals"
        self.assertEqual(sorted(p.name for p in stage.iterdir()), ["approvals.json", "dataset-metadata.json"])
        self.assertEqual(json.loads((stage / "approvals.json").read_text(encoding="utf-8")), [entry])
        self.assertEqual(json.loads((stage / "dataset-metadata.json").read_text(encoding="utf-8"))["id"],
                         pack.APPROVALS_DATASET)
        self.assertEqual(deliver.main(["approvals", "--root", str(self.root), "--yes"]), 0)
        calls = (self.stubs / "kaggle-calls.txt").read_text().splitlines()
        self.assertTrue(calls[-1].startswith("datasets create") and "--public" in calls[-1], calls)
        self.assertEqual(deliver.main(["approvals", "--root", str(self.root), "--yes"]), 0)
        calls = (self.stubs / "kaggle-calls.txt").read_text().splitlines()
        self.assertTrue(calls[-1].startswith("datasets version") and "--public" not in calls[-1], calls)
        for damaged in ([dict(entry, contact="ada@example.com")], [dict(entry, sha256="x")], [entry, entry]):
            pack.write_json(approvals, damaged)
            self.assertEqual(deliver.main(["approvals", "--root", str(self.root), "--yes"]), 2, damaged)
        self.assertEqual(len((self.stubs / "kaggle-calls.txt").read_text().splitlines()), len(calls))


if __name__ == "__main__":
    unittest.main()
