"""Tests for the share card preview that `pack.py build` writes when cards.py is present.

The preview is local only: never in a bucket, never in SHA256SUMS, never in the upload, and a
build without cards.py is exactly what it was before. Made-up runs only.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pack  # noqa: E402

SVG = "{http://www.w3.org/2000/svg}"
CARDS = ROOT / "cards.py"
LABEL = "PREVIEW: BEFORE OFFICIAL REGRADING"


def trace(model, text):
    return {"schema_version": "ATIF-v1.7", "agent": {"name": "x", "version": "1"},
            "steps": [{"step_id": 1, "source": "user", "message": "Fix the issue."},
                      {"step_id": 2, "source": "agent", "model_name": model, "message": text}],
            "final_metrics": {"total_prompt_tokens": 5, "total_completion_tokens": 2, "total_steps": 2}}


def results(d: Path, model, items):
    """items: (instance_id, repo, resolved)."""
    for sub in ("traces", "patches", "test_outputs"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    with open(d / "task_results.jsonl", "w", encoding="utf-8") as f:
        for iid, repo, ok in items:
            f.write(json.dumps({"instance_id": iid, "repo": repo, "resolved": ok}) + "\n")
            (d / "traces" / f"trace_{iid}.json").write_text(json.dumps(trace(model, "work")), encoding="utf-8")
            (d / "patches" / f"{iid}.patch").write_text("--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n",
                                                        encoding="utf-8")
            (d / "test_outputs" / f"{iid}.log").write_text("1 passed\n", encoding="utf-8")


def text_of(path):
    return " ".join("".join(t.itertext()) for t in ET.parse(path).getroot().iter(SVG + "text"))


class PreviewBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pack-preview-"))
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        self.chrome = os.environ.get("CHROME_PATH")
        self.resvg = os.environ.get("GEMMA_RESVG")
        os.environ["CHROME_PATH"] = "none"  # SVG only; PNG drawing is tested in test_cards and test_resvg
        os.environ["GEMMA_RESVG"] = "none"
        pack.reset_competition_extras()
        comp = self.tmp / "competition" / "tasks.jsonl"
        comp.parent.mkdir()
        comp.write_text(json.dumps({"instance_id": "demo_1", "repo": "acme/demo", "base_commit": "a" * 40,
                                    "patch": "", "test_patch": "", "problem_statement": "x"}) + "\n",
                        encoding="utf-8")
        self.comp = comp
        work = self.tmp / "work"
        results(work / "results" / "run_01", "gemma-4-31b-it-qat-w4a16-ct",
                [("widget_7", "acme/widget", True), ("widget_9", "acme/widget", False),
                 ("demo_1", "acme/demo", True)])
        results(work / "teacher" / "run_02", "gpt-6-astra", [("widget_8", "acme/widget", True)])
        self.work = work
        self.plan = self.tmp / "pack-plan.json"

    def tearDown(self):
        os.chdir(self.cwd)
        if self.chrome is None:
            os.environ.pop("CHROME_PATH", None)
        else:
            os.environ["CHROME_PATH"] = self.chrome
        if self.resvg is None:
            os.environ.pop("GEMMA_RESVG", None)
        else:
            os.environ["GEMMA_RESVG"] = self.resvg
        shutil.rmtree(self.tmp, ignore_errors=True)
        pack.reset_competition_extras()

    def write_plan(self, counts_ok=False):
        pack.reset_competition_extras()
        plan = pack.scan([str(self.work)], self.plan, competition_tasks=str(self.comp))
        plan["contributor"].update({"kaggle_username": "tester", "credit_name": "Tess Example",
                                    "team_name": "Example Team", "public_counts_ok": counts_ok})
        self.plan.write_text(json.dumps(plan), encoding="utf-8")

    def build(self, out="contribution", cards=CARDS, counts_ok=False):
        self.write_plan(counts_ok)
        pack.build(self.plan, self.tmp / out, force=True, cards=cards)
        return self.tmp / out

    def tree(self, out):
        return sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())

    def test_preview_cards_from_own_numbers(self):
        out = self.build()
        names = sorted(p.name for p in (out / "preview").iterdir())
        self.assertEqual(names, ["card-hero.svg", "card-night.svg", "card-tiles.svg"])
        for name in names:
            said = text_of(out / "preview" / name)
            self.assertIn(LABEL, said)
            self.assertIn("Tess Example", said)
            self.assertIn("Gemma 31B", said)
            for gone in ("RARE", "TOUGH", "1 in", "contributors", "of 129"):
                self.assertNotIn(gone, said)
        tiles = ET.parse(out / "preview" / "card-tiles.svg").getroot()
        values = {g.get("data-stat"): "".join("".join(t.itertext()) for t in g.iter(SVG + "text")
                                              if t.get("data-role") == "value")
                  for g in tiles.iter(SVG + "g") if "tile" in (g.get("class") or "").split()}
        self.assertEqual(values.get("tasks_fixed"), "1")   # widget_7; the teacher run and demo_1 do not count
        self.assertEqual(values.get("attempts"), "2")
        strip = next(g for g in tiles.iter(SVG + "g") if g.get("class") == "strip")
        self.assertEqual(strip.get("data-tasks"), "2")     # own tasks only, never a competition task

    def test_opted_in_counts_add_competition_tasks(self):
        out = self.build(counts_ok=True)
        said = text_of(out / "preview" / "card-tiles.svg")
        self.assertIn("of 129", said)

    def test_preview_never_enters_buckets_checksums_or_marker(self):
        out = self.build()
        for bucket in ("public", "private"):
            root = out / bucket
            self.assertFalse([p for p in root.rglob("*") if p.name.startswith("card-") or p.name == "preview"])
            sums = (root / "SHA256SUMS").read_text(encoding="utf-8")
            self.assertNotIn("preview", sums)
            self.assertNotIn("card-", sums)
            self.assertEqual(pack.verify_checksums(root), [])
        marker = json.loads((out / pack.PASS_MARKER).read_text(encoding="utf-8"))
        self.assertEqual(set(marker["buckets"]), {"public", "private"})
        self.assertEqual(pack.verify_build(out), [])

    def test_build_is_unchanged_without_cards(self):
        with_cards = self.build("with")
        without = self.build("without", cards=None)
        self.assertFalse((without / "preview").exists())
        self.assertEqual(self.tree(without), [p for p in self.tree(with_cards) if not p.startswith("preview/")])
        for bucket in ("public", "private"):
            listed = lambda out: sorted(ln.split("  ", 1)[1] for ln in
                                        (out / bucket / "SHA256SUMS").read_text(encoding="utf-8").splitlines())
            self.assertEqual(listed(without), listed(with_cards))

    def test_command_line_uses_cards_beside_pack_only(self):
        self.write_plan()
        for name, with_cards in (("alone", False), ("paired", True)):
            folder = self.tmp / name
            folder.mkdir()
            shutil.copy(ROOT / "pack.py", folder / "pack.py")
            if with_cards:
                shutil.copy(CARDS, folder / "cards.py")
            env = dict(os.environ, CHROME_PATH="none", PYTHONDONTWRITEBYTECODE="1")
            res = subprocess.run([sys.executable, str(folder / "pack.py"), "build", "--plan", str(self.plan),
                                  "--out", str(folder / "contribution"), "--force"],
                                 capture_output=True, text=True, env=env, cwd=str(self.tmp), timeout=300)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual((folder / "contribution" / "preview").is_dir(), with_cards, name)
            self.assertEqual("Preview of the share card" in res.stdout, with_cards, name)

    def test_force_rebuild_replaces_a_folder_with_a_preview(self):
        out = self.build()
        self.assertTrue((out / "preview").is_dir())
        self.assertIsNone(pack.contribution_folder_problem(out))
        self.build()
        self.assertTrue((out / "preview" / "card-hero.svg").is_file())

    def test_broken_cards_file_never_breaks_the_build(self):
        broken = self.tmp / "cards.py"
        broken.write_text("raise RuntimeError('not today')\n", encoding="utf-8")
        out = self.build(cards=broken)
        self.assertTrue((out / pack.PASS_MARKER).is_file())
        self.assertFalse((out / "preview").exists())
        self.assertEqual(pack.verify_build(out), [])

    def test_upload_leaves_the_preview_out(self):
        out = self.build()
        seen = []

        class Result:
            returncode, stdout = 1, ""

        def run(cmd, **kw):
            if cmd[1:3] in (["datasets", "create"], ["datasets", "version"]):
                folder = Path(cmd[cmd.index("-p") + 1])
                seen.append(sorted(p.name for p in folder.iterdir()))
                ok = Result()
                ok.returncode = 0
                return ok
            return Result()  # `datasets status`: the dataset does not exist yet

        saved = (pack.subprocess.run, pack.kaggle_cmd)
        pack.subprocess.run, pack.kaggle_cmd = run, (lambda: ["kaggle-fake"])
        try:
            pack.upload(out, yes=True)
        finally:
            pack.subprocess.run, pack.kaggle_cmd = saved
        self.assertEqual(len(seen), 1)
        self.assertNotIn("preview", seen[0])
        self.assertIn("public", seen[0])
        self.assertTrue((out / "preview" / "card-tiles.svg").is_file())  # back in place afterwards
        self.assertFalse(list(self.tmp.glob(".*-held")))


if __name__ == "__main__":
    unittest.main()
