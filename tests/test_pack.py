"""Tests for pack.py and collect.py on small made-up contributions.

Run: python -m unittest discover -s tests
Secret-like strings are built at run time, so this file holds none. All task names,
statements and model output here are invented.
"""
import ast
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pack  # noqa: E402
import collect  # noqa: E402

FAKE_ANTHROPIC = "sk-" + "ant-" + "a1B2" * 8
FAKE_GITHUB = "gh" + "p_" + "Z9y8" * 10
FAKE_AWS = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
FAKE_KAGGLE_HEX = "0123456789abcdef" * 2
FAKE_BEARER = "abcdefghijklmnop" + "qrstuvwxyz123456"
FAKE_WANDB = "0123456789abcdef" * 2 + "01234567"

# Invented competition problem statements: one long (keyed on 200 characters), one short.
STATEMENT_LONG = ("The frobnicator crashes with a KeyError when the widget queue is empty and the "
                  "retry flag is set. Steps: create a queue, drain it, call frobnicate(retry=True). "
                  "Expected an empty result list; got a traceback from queue_core.pop_front. This "
                  "started after the gizmo refactor in the previous release.")
STATEMENT_SHORT = "Frobnicate quietly when the gizmo stalls overnight"


def trace(model, text):
    return {"schema_version": "ATIF-v1.7", "agent": {"name": "adk-eval-core", "version": "1.0"},
            "steps": [{"step_id": 1, "source": "user", "message": "Fix the issue."},
                      {"step_id": 2, "source": "agent", "model_name": model, "message": text}],
            "final_metrics": {"total_prompt_tokens": 100, "total_completion_tokens": 10, "total_steps": 2}}


def write_results(d: Path, model, attempts):
    """attempts: list of (instance_id, repo, resolved, trace_text, patch_text)."""
    (d / "traces").mkdir(parents=True)
    (d / "patches").mkdir()
    (d / "test_outputs").mkdir()
    with open(d / "task_results.jsonl", "w", encoding="utf-8") as f:
        for iid, repo, ok, text, patch in attempts:
            f.write(json.dumps({"instance_id": iid, "repo": repo, "resolved": ok, "tool_calls": 3,
                                "total_llm_calls": 4, "duration_seconds": 12.5}) + "\n")
            (d / "traces" / f"trace_{iid}.json").write_text(json.dumps(trace(model, text)), encoding="utf-8")
            (d / "patches" / f"{iid}.patch").write_text(patch, encoding="utf-8")
            (d / "test_outputs" / f"{iid}.log").write_text("1 passed\n", encoding="utf-8")


class PackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pack-test-"))
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        pack.reset_competition_extras()
        work = self.tmp / "work"
        # The competition's task list, as the contributor would have it.
        comp = work / "competition" / "tasks.jsonl"
        comp.parent.mkdir(parents=True)
        comp.write_text(json.dumps({"instance_id": "demo_1", "repo": "acme/demo", "base_commit": "a" * 40,
                                    "patch": "", "test_patch": "", "problem_statement": "x"}) + "\n",
                        encoding="utf-8")
        self.comp = comp
        # One run on own tasks plus one competition task, with a package beside it.
        run = work / "results" / "run_01"
        write_results(run, "gemma-4-31b-it-qat-w4a16-ct", [
            ("widget_7", "acme/widget", True,
             f"token {FAKE_ANTHROPIC} in /home/alice/project and mail bob@corp-mail.com from 8.8.8.8",
             "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"),
            ("demo_1", "acme/demo", False, "plain text", "--- a/y.py\n+++ b/y.py\n@@ -1 +1 @@\n-a\n+c\n"),
        ])
        (work / "results" / "agent.yaml").write_text("name: root\nmodel: gemma-4-31b-it-qat-w4a16-ct\n",
                                                     encoding="utf-8")
        # A teacher run by a model with restrictive terms.
        write_results(work / "teacher" / "run_02", "gpt-6-astra", [
            ("widget_8", "acme/widget", True, "teacher text", "--- a/z.py\n+++ b/z.py\n@@ -1 +1 @@\n-a\n+d\n")])
        # Own tasks, one of which is a competition task under the same name.
        tasks = work / "mytasks" / "tasks.jsonl"
        tasks.parent.mkdir(parents=True)
        rows = [{"instance_id": "widget_7", "repo": "acme/widget", "base_commit": "b" * 40,
                 "patch": f"+key = '{FAKE_AWS}'\n", "test_patch": "", "problem_statement": "Widget breaks"},
                {"instance_id": "demo_1", "repo": "acme/demo", "base_commit": "a" * 40,
                 "patch": "", "test_patch": "", "problem_statement": "competition task"}]
        tasks.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        self.work = work

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)
        pack.reset_competition_extras()

    def build(self, edit=None):
        plan_path = self.tmp / "pack-plan.json"
        pack.scan([str(self.work)], plan_path, competition_tasks=str(self.comp))
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        plan["contributor"].update({"kaggle_username": "tester", "credit_name": "Tester"})
        for t in plan["task_sets"]:
            t.update({"source": "own GitHub scrape", "licence": "per repository", "statement_author": "human"})
        if edit:
            edit(plan)
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        pack.build(plan_path, self.tmp / "contribution", force=True)
        return plan

    def test_scan_finds_everything(self):
        plan_path = self.tmp / "pack-plan.json"
        plan = pack.scan([str(self.work)], plan_path, competition_tasks=str(self.comp))
        self.assertEqual(len(plan["runs"]), 2)
        kinds = {r["model_kind"] for r in plan["runs"]}
        self.assertEqual(kinds, {"gemma", "restricted-teacher"})
        # Our task file (one own task, one competition task) and the competition's own file.
        sets = sorted(plan["task_sets"], key=lambda t: t["rows"])
        self.assertEqual([(t["rows"], t["competition_rows"], t["include"]) for t in sets],
                         [(1, 1, False), (2, 1, True)])
        self.assertEqual(len(plan["packages"]), 1)

    def test_routing_and_scrubbing(self):
        self.build()
        pub = self.tmp / "contribution" / "public"
        priv = self.tmp / "contribution" / "private"
        pub_rows = [r for f in pub.glob("runs/*/attempts.jsonl") for r in pack.iter_jsonl(f)]
        priv_rows = [r for f in priv.glob("runs/*/attempts.jsonl") for r in pack.iter_jsonl(f)]
        self.assertEqual({r["instance_id"] for r in pub_rows}, {"widget_7"})
        self.assertEqual({r["instance_id"] for r in priv_rows}, {"demo_1", "widget_8"})
        text = (pub / pub_rows[0]["files"]["trace"]).read_text(encoding="utf-8")
        self.assertNotIn(FAKE_ANTHROPIC, text)
        self.assertNotIn("alice", text)
        self.assertNotIn("bob@corp-mail.com", text)
        self.assertNotIn("8.8.8.8", text)
        self.assertIn("/home/user/project", text)
        # Patches and task rows are never altered. A row holding a secret-like string goes to the
        # private bucket, byte for byte (R2-1).
        patch = (pub / pub_rows[0]["files"]["patch"]).read_text(encoding="utf-8")
        self.assertTrue(patch.endswith("+b\n"))
        self.assertEqual([r for f in pub.glob("tasks/*/tasks.jsonl") for r in pack.iter_jsonl(f)], [])
        task_rows = [r for f in priv.glob("tasks/*/tasks.jsonl") for r in pack.iter_jsonl(f)]
        self.assertEqual([r["instance_id"] for r in task_rows], ["widget_7"])
        self.assertIn(FAKE_AWS, task_rows[0]["patch"])
        self.assertEqual(pack.check(pub, quiet=True)[0], [])
        self.assertEqual(pack.check(priv, quiet=True)[0], [])

    def test_check_catches_leaks(self):
        self.build()
        pub = self.tmp / "contribution" / "public"
        leak = next(pub.glob("runs/*/logs")) if list(pub.glob("runs/*/logs")) else pub / "notes"
        leak.mkdir(parents=True, exist_ok=True)
        (leak / "x.log").write_text("token " + FAKE_GITHUB, encoding="utf-8")
        errors, _ = pack.check(pub, quiet=True)
        self.assertTrue(any("github-token" in e for e in errors))

    def test_check_catches_competition_attempt_in_public(self):
        self.build()
        pub = self.tmp / "contribution" / "public"
        att = next(pub.glob("runs/*/attempts.jsonl"))
        row = next(pack.iter_jsonl(att))
        row.update({"instance_id": "demo_1", "repo": "acme/demo", "attempt_id": "f" * 16})
        with open(att, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        pack.reset_competition_extras()
        pack.load_competition_tasks(self.comp)
        errors, _ = pack.check(pub, quiet=True)
        self.assertTrue(any("competition task demo_1" in e for e in errors))

    def test_secret_in_agent_patch_stops_build(self):
        run = self.work / "results" / "run_01"
        (run / "patches" / "widget_7.patch").write_text("+t = '" + FAKE_GITHUB + "'\n", encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.build()
        review = json.loads((self.tmp / "contribution" / "REVIEW-patch-hits.json").read_text(encoding="utf-8"))
        aid = review[0]["attempt_id"]
        # After the person accepts it, the build passes and the patch is unchanged, but an attempt
        # whose patch holds a secret-like string stays private (review 3, R3-6).
        self.build(lambda p: p.update({"accept_patch_hits": [aid]}))
        pub = self.tmp / "contribution" / "public"
        priv = self.tmp / "contribution" / "private"
        self.assertFalse(list(pub.glob("runs/*/patches/*.patch")))
        patch = next(p for p in priv.glob("runs/*/patches/*.patch") if p.stem == aid)
        self.assertIn(FAKE_GITHUB, patch.read_text(encoding="utf-8"))
        _, warns = pack.check(priv, quiet=True)
        self.assertTrue(any("accepted patch" in w for w in warns), warns)

    def test_collect_roundtrip(self):
        self.build()
        collect.STORE = self.tmp / "store"
        collect.ingest([str(self.tmp / "contribution")], local_owner="tester")
        collect.report(self.tmp / "reports")
        self.assertTrue(list((self.tmp / "reports").glob("*/report.md")))
        collect.export(self.tmp / "release", snapshots=False)
        rows = list(pack.iter_jsonl(self.tmp / "release" / "public" / "data" / "attempts.jsonl"))
        self.assertEqual([r["instance_id"] for r in rows], ["widget_7"])
        private = list(pack.iter_jsonl(self.tmp / "release" / "private" / "data" / "attempts.jsonl"))
        self.assertEqual(sorted(r["instance_id"] for r in private), ["demo_1", "widget_8"])
        self.assertTrue((self.tmp / "release" / "public" / "README.md").exists())

    def test_task_keys_match_common_id_styles(self):
        a = pack.task_keys("fastapi_15661")
        b = pack.task_keys("fastapi__fastapi-15661")
        self.assertTrue(a & b)


# ----------------------------------------------------------------------------- regression tests

def doc(model=None, text="", prompt="Fix the issue.", agent_model=None, more=()):
    """An ATIF trace. `more` adds agent steps as (model_name, text, extra)."""
    steps = [{"step_id": 1, "source": "user", "message": prompt, "extra": {"event_type": "task_prompt"}},
             {"step_id": 2, "source": "agent", "message": text}]
    if model:
        steps[1]["model_name"] = model
    for i, (m, t, extra) in enumerate(more):
        step = {"step_id": 3 + i, "source": "agent", "message": t}
        if m:
            step["model_name"] = m
        if extra:
            step["extra"] = extra
        steps.append(step)
    d = {"schema_version": "ATIF-v1.7", "agent": {"name": "x", "version": "1"}, "steps": steps,
         "final_metrics": {"total_prompt_tokens": 5, "total_completion_tokens": 2, "total_steps": len(steps)}}
    if agent_model:
        d["agent"]["model_name"] = agent_model
    return d


def results(d: Path, items, traces=True):
    """items: dicts with iid, and optional repo, trace (dict), patch, row (extra task_results fields)."""
    (d / "patches").mkdir(parents=True, exist_ok=True)
    if traces:
        (d / "traces").mkdir(exist_ok=True)
    with open(d / "task_results.jsonl", "a", encoding="utf-8") as f:
        for it in items:
            row = {"instance_id": it["iid"], "repo": it.get("repo", "acme/widget"), "resolved": False}
            row.update(it.get("row") or {})
            f.write(json.dumps(row) + "\n")
            if traces and it.get("trace") is not None:
                (d / "traces" / f"trace_{it['iid']}.json").write_text(json.dumps(it["trace"]), encoding="utf-8")
            (d / "patches" / f"{it['iid']}.patch").write_text(it.get("patch", "--- a\n"), encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pack-reg-"))
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        pack.reset_competition_extras()
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.comp = self.tmp / "competition" / "tasks.jsonl"
        self.comp.parent.mkdir()
        rows = [{"instance_id": "demo_1", "repo": "acme/demo", "base_commit": "a" * 40, "patch": "",
                 "test_patch": "", "problem_statement": STATEMENT_LONG},
                {"instance_id": "demo_2", "repo": "acme/demo", "base_commit": "c" * 40, "patch": "",
                 "test_patch": "", "problem_statement": STATEMENT_SHORT}]
        self.comp.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        self.chunk = (pack.CHUNK_CHARS, pack.CHUNK_OVERLAP)

    def tearDown(self):
        pack.CHUNK_CHARS, pack.CHUNK_OVERLAP = self.chunk
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)
        pack.reset_competition_extras()

    @property
    def pub(self):
        return self.tmp / "out" / "public"

    @property
    def priv(self):
        return self.tmp / "out" / "private"

    def build(self, edit=None, fail=False):
        plan_path = self.tmp / "plan.json"
        pack.reset_competition_extras()
        plan = pack.scan([str(self.work)], plan_path, competition_tasks=str(self.comp))
        plan["contributor"].update({"kaggle_username": "tester", "credit_name": "Tester"})
        for t in plan["task_sets"]:
            t.update({"source": "made up", "licence": "MIT", "statement_author": "human"})
        if edit:
            edit(plan)
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        if fail:
            with self.assertRaises(SystemExit):
                pack.build(plan_path, self.tmp / "out", force=True)
        else:
            pack.build(plan_path, self.tmp / "out", force=True)
        return plan

    def rows(self, bucket):
        return [r for f in bucket.glob("runs/*/attempts.jsonl") for r in pack.iter_jsonl(f)]

    def ids(self, bucket):
        return {r["instance_id"] for r in self.rows(bucket)}

    def bucket_text(self, bucket):
        out = []
        for p in bucket.rglob("*") if bucket.exists() else []:
            if p.is_file():
                out.append(p.read_text(encoding="utf-8", errors="replace"))
        return "\n".join(out)

    def files(self, bucket):
        return {p.relative_to(bucket).as_posix() for p in bucket.rglob("*") if p.is_file()} if bucket.exists() else set()

    def clean_public(self):
        """A public bucket with one Gemma attempt on an own task, for forging tests."""
        results(self.work / "clean" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")}])
        self.build()
        self.assertEqual(pack.check(self.pub, quiet=True)[0], [])
        return self.pub

    def errors(self, bucket):
        pack.reset_competition_extras()
        pack.load_competition_tasks(self.comp)
        return pack.check(bucket, quiet=True)[0]


class FindingsTest(Base):
    def test_f01_package_copies_only_configuration(self):
        res = self.work / "results"
        results(res / "run_01", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "own")},
                                 {"iid": "demo_1", "repo": "acme/demo", "trace": doc("gemma-4-31b", "COMPETITION TRACE")}])
        (res / "agent.yaml").write_text("name: root\nmodel: gemma-4-31b\n", encoding="utf-8")
        (res / "eval_config.yaml").write_text("tasks: 1\n", encoding="utf-8")
        for rel in ("prompts/system.md", "skills/a/SKILL.md", "configs/c.yaml", "notes.txt", ".venv/lib/x.py",
                    "data/big.json"):
            (res / rel).parent.mkdir(parents=True, exist_ok=True)
            (res / rel).write_text("plain\n", encoding="utf-8")
        results(res / "prompts" / "old", [{"iid": "widget_9", "trace": doc("gemma-4-31b", "OLD RUN")}])
        # A package no run uses, with a competition id in its prompt.
        (self.work / "pkg2" / "prompts").mkdir(parents=True)
        (self.work / "pkg2" / "agent.yaml").write_text("name: two\n", encoding="utf-8")
        (self.work / "pkg2" / "prompts" / "p.md").write_text("Example task: demo_1\n", encoding="utf-8")
        self.build()
        pkgs = {}
        for f in self.files(self.pub):
            if f.startswith("packages/"):
                pid, rel = f.split("/", 2)[1:]
                pkgs.setdefault(pid, set()).add(rel)
        self.assertEqual(list(pkgs.values()), [{"agent.yaml", "eval_config.yaml", "prompts/system.md",
                                                "skills/a/SKILL.md", "configs/c.yaml", "package.json"}])
        text = self.bucket_text(self.pub)
        self.assertNotIn("COMPETITION TRACE", text)
        self.assertNotIn("demo_1", text)
        # The results folder inside prompts/ is a run of its own, never part of the package.
        pkg_text = self.bucket_text(next(self.pub.glob("packages/*")))
        self.assertNotIn("OLD RUN", pkg_text)
        self.assertTrue(any("p.md" in f for f in self.files(self.priv)))

    def test_f02_sibling_runs_and_takeover_route_per_attempt(self):
        results(self.work / "runs" / "run_1", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "g")}])
        results(self.work / "runs" / "run_2", [{"iid": "widget_8", "trace": doc("gpt-5", "GPT TEXT")}])
        results(self.work / "runs" / "run_3", [{"iid": "widget_9", "trace": doc(
            "gemma-4-31b", "start", more=[("claude-sonnet-4.5", "TAKEOVER TEXT", None)])}])
        plan = self.build()
        self.assertEqual(len(plan["runs"]), 1)  # the repeats still form one run
        self.assertEqual(self.ids(self.pub), {"widget_7"})
        self.assertEqual(self.ids(self.priv), {"widget_8", "widget_9"})
        text = self.bucket_text(self.pub)
        self.assertNotIn("GPT TEXT", text)
        self.assertNotIn("TAKEOVER TEXT", text)

    def test_f03_stale_model_kind_is_never_trusted(self):
        results(self.work / "r" / "out", [{"iid": "widget_9", "trace": doc(None, "NO MODEL")}])

        def edit(plan):
            plan["runs"][0]["model"] = "gpt-5"
            plan["runs"][0]["model_kind"] = "gemma"  # stale value written by hand
        self.build(edit)
        self.assertEqual(self.ids(self.pub), set())
        self.assertEqual(self.ids(self.priv), {"widget_9"})
        # check() reads the model name, not the stored kind.
        pub = self.clean_public()
        run_json = next(pub.glob("runs/*/run.json"))
        meta = json.loads(run_json.read_text(encoding="utf-8"))
        meta.update({"model": "gpt-5", "model_kind": "gemma", "restricted_teacher": False})
        run_json.write_text(json.dumps(meta), encoding="utf-8")
        self.assertTrue(any("gpt-5" in e for e in self.errors(pub)))

    def test_f04_unknown_models_and_agent_model_name_stay_private(self):
        results(self.work / "a" / "out", [{"iid": "widget_1", "trace": doc(None, "CLAUDE TEXT",
                                                                           agent_model="claude-opus-4")}])
        results(self.work / "b" / "out", [{"iid": "widget_2", "trace": doc("my-house-model", "UNKNOWN TEXT")}])
        results(self.work / "c" / "out", [{"iid": "widget_3"}], traces=False)
        results(self.work / "d" / "out", [{"iid": "widget_4", "trace": doc(None, "v", more=[
            (None, "VERSION TEXT", {"model_version": "gpt-4.1"})])}])
        self.build()
        self.assertEqual(self.ids(self.pub), set())
        self.assertEqual(self.ids(self.priv), {"widget_1", "widget_2", "widget_3", "widget_4"})
        info = pack.trace_info(next((self.work / "a" / "out" / "traces").glob("*.json")))
        self.assertIn("claude-opus-4", info["models"])

    def test_f05_model_names_anywhere_and_teacher_lists(self):
        restricted = ["OpenAI GPT-5", "Anthropic Claude Sonnet 4.5", "Google Gemini 2.5 Pro", "xAI Grok 4",
                      "openrouter/anthropic/claude-sonnet-4.5", "bedrock/anthropic.claude-3-5-sonnet",
                      "us.anthropic.claude-sonnet-4", "opus", "sonnet-4.5", "haiku", "ft:gpt-4o-mini:org::x",
                      "azure/openai/gpt-4o", "publishers/google/models/gemini-2.5-pro", "claude-distill-of-gemma",
                      "o3-mini", "openai/o4-mini", "o1", "gpt-5-codex", "chatgpt-4o-latest", "codex-mini",
                      "openrouter/x-ai/grok-4", "vertex_ai/gemini-2.5-pro", "gpt-oss-distill-of-gpt-5", "openai"]
        for name in restricted:
            self.assertEqual(pack.model_kind(name), "restricted-teacher", name)
        for name in ("gemma-4-31b-it-qat-w4a16-ct", "google/gemma-4-12b", "openai/gemma-4-31b-it",
                     "hosted_vllm/google/gemma-4-e4b"):
            self.assertEqual(pack.model_kind(name), "gemma", name)
        for name in ("gpt-oss-120b", "openai/gpt-oss-20b", "Qwen/Qwen3-Coder-480B", "deepseek-v3.1", "glm-4.6"):
            self.assertEqual(pack.model_kind(name), "open-teacher", name)
        for name in ("my-model", "", None, "llm", "openai/my-model"):
            self.assertEqual(pack.model_kind(name), "unknown", name)
        # Teacher lists use the same test.
        rows = self.work / "train" / "rows.jsonl"
        rows.parent.mkdir(parents=True)
        rows.write_text(json.dumps({"messages": [{"role": "user", "content": "hi"}]}) + "\n", encoding="utf-8")

        def edit(plan):
            plan["training_sets"][0].update({"teacher_models": ["Anthropic Claude"], "task_source": "own"})
        self.build(edit)
        self.assertTrue(list(self.priv.glob("training/*/rows.jsonl")))
        self.assertFalse(self.pub.exists() and list(self.pub.glob("training/*")))

    def _adapter(self):
        a = self.work / "lora"
        a.mkdir(parents=True)
        a.joinpath("adapter_config.json").write_text(json.dumps(
            {"base_model_name_or_path": "/home/alice/models/gemma-4-31b", "r": 16}), encoding="utf-8")
        a.joinpath("adapter_model.safetensors").write_bytes(b"\0" * 10)
        a.joinpath("kaggle.json").write_text("{}", encoding="utf-8")

    def test_f06_adapter_needs_named_open_teachers(self):
        self._adapter()
        cases = [(None, False), (["gpt-5"], False), (["qwen3-coder-480b"], True)]
        for teachers, public in cases:
            def edit(plan, teachers=teachers):
                plan["adapters"][0].update({"trained_on_competition_tasks": False, "teacher_models": teachers,
                                            "include_weights": True})
            self.build(edit)
            in_pub = bool(list(self.pub.glob("adapters/*/adapter.json")))
            self.assertEqual(in_pub, public, teachers)
            for bucket in (self.pub, self.priv):
                self.assertFalse(any(f.endswith("kaggle.json") for f in self.files(bucket)))
        meta = json.loads(next(self.pub.glob("adapters/*/adapter.json")).read_text(encoding="utf-8"))
        self.assertNotIn("alice", meta["base_model"])
        meta["teacher_models"] = None
        next(self.pub.glob("adapters/*/adapter.json")).write_text(json.dumps(meta), encoding="utf-8")
        self.assertTrue(any("teacher_models not named" in e for e in self.errors(self.pub)))

    def test_f07_suffixed_ids_and_base_commit(self):
        pack.load_competition_tasks(self.comp)
        for iid in ("demo_1", "acme__demo-1", "demo_1_r2", "demo_1-try1", "demo_1.attempt2", "demo-1-2",
                    "acme/demo#1", "acme_demo_1", "DEMO_001"):
            self.assertTrue(pack.is_competition_task(iid), iid)
        self.assertFalse(pack.is_competition_task("widget_7"))
        self.assertTrue(pack.is_competition_task("widget_70", "acme/demo", "a" * 40))
        self.assertFalse(pack.parse_task_id("demo_1_r2"))
        self.assertFalse(pack.parse_task_id("123_4"))
        self.assertTrue(pack.parse_task_id("acme__widget-7"))
        results(self.work / "r" / "out", [
            {"iid": "demo_1_r2", "trace": doc("gemma-4-31b", "a")},
            {"iid": "demo-1-2", "trace": doc("gemma-4-31b", "b")},
            {"iid": "widget_70", "repo": "acme/demo", "row": {"base_commit": "a" * 40},
             "trace": doc("gemma-4-31b", "c")},
            {"iid": "widget_71", "trace": doc("gemma-4-31b", "d")}])
        self.build()
        self.assertEqual(self.ids(self.pub), {"widget_71"})
        att = next(self.pub.glob("runs/*/attempts.jsonl"))
        row = next(pack.iter_jsonl(att))
        row.update({"instance_id": "demo-1-2", "attempt_id": "e" * 16})
        with open(att, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        self.assertTrue(any("competition task demo-1-2" in e for e in self.errors(self.pub)))

    def test_f08_metadata_is_cleaned(self):
        results(self.work / "r" / "out", [{"iid": "widget_9", "trace": doc("/home/alice/models/gemma-4-31b-it", "t"),
                                           "row": {"error": "Traceback File \"/home/alice/swe/run.py\" "
                                                            "alice@corp-mail.com host 8.8.8.8"}}])

        def edit(plan):
            plan["runs"][0].update({"purpose": "test on /home/alice/box", "hardware": "alice@corp-mail.com",
                                    "notes": "C:\\Users\\Alice Smith\\x"})
        self.build(edit)
        self.assertEqual(self.ids(self.pub), {"widget_9"})
        text = self.bucket_text(self.pub) + (self.tmp / "out" / "SUMMARY.md").read_text(encoding="utf-8")
        for leak in ("alice", "Alice", "Smith", "corp-mail", "8.8.8.8"):
            self.assertNotIn(leak, text)
        run_json = next(self.pub.glob("runs/*/run.json"))
        meta = json.loads(run_json.read_text(encoding="utf-8"))
        meta["notes"] = "see /home/carol/x"
        run_json.write_text(json.dumps(meta), encoding="utf-8")
        self.assertTrue(any("home-path" in e for e in self.errors(self.pub)))

    def test_f09_secret_rules_tolerate_escaped_quotes(self):
        inner = json.dumps({"username": "someone", "key": FAKE_KAGGLE_HEX})
        obs = {"observation": inner + " " + json.dumps({"Authorization": "Bearer " + FAKE_BEARER})
               + " " + json.dumps({"WANDB_API_KEY": FAKE_WANDB}) + " curl -H 'Bearer " + FAKE_BEARER + "'"}
        raw = json.dumps(obs)
        self.assertTrue({"kaggle-json", "bearer-token", "env-secret"} <= {h[0] for h in pack.find_secrets(raw)})
        out = pack.Scrubber().text(raw)
        json.loads(out)
        self.assertEqual(pack.find_secrets(out), [])
        for secret in (FAKE_KAGGLE_HEX, FAKE_BEARER, FAKE_WANDB):
            self.assertNotIn(secret, out)

    def test_f10_personal_names_in_every_form(self):
        obs = {"observation": "/home/\u00e9mile/proj C:\\Users\\Alice Smith\\proj "
                              "\\\\wsl.localhost\\Ubuntu\\home\\bobby\\proj prompt bobby@gpubox7:~$ "
                              "ip 2001:4860:4860::8888 /mnt/c/Users/carol/x ran on gpubox7 today"}
        raw = json.dumps(obs)  # ASCII escapes, as Python writes traces
        self.assertIn("\\u00e9mile", raw)
        out = pack.Scrubber(["gpubox7"]).text(raw)
        json.loads(out)
        for leak in ("mile", "Alice", "Smith", "bobby", "gpubox7", "carol", "2001:4860"):
            self.assertNotIn(leak, out)
        self.assertEqual(pack.find_personal(out), [])
        self.assertTrue({"home-path", "shell-prompt", "public-ip"} <= {h[0] for h in pack.find_personal(raw)})
        # The plan has the field, and build uses it.
        results(self.work / "r" / "out", [{"iid": "widget_9", "trace": doc("gemma-4-31b", "ssh to gpubox7 failed")}])
        plan = self.build(lambda p: p["contributor"].update({"local_names": ["gpubox7"]}))
        self.assertEqual(pack.scan([str(self.work)], self.tmp / "p2.json")["contributor"]["local_names"], [])
        self.assertIn("local_names", plan["contributor"])
        self.assertNotIn("gpubox7", self.bucket_text(self.pub))

    def test_f11_credential_files_databases_and_big_files(self):
        results(self.work / "r" / "out", [{"iid": "widget_9", "trace": doc("gemma-4-31b", "t")}])
        ex = self.work / "stuff"
        for rel in ("notes.md", ".env", ".env.local", "id_rsa", ".netrc", "key.pem", ".git/config", "data.sqlite",
                    "creds/kaggle.json", "results.parquet", "run.db"):
            (ex / rel).parent.mkdir(parents=True, exist_ok=True)
            (ex / rel).write_text("x\n", encoding="utf-8")
        txt = self.work / "tables"
        txt.mkdir()
        (txt / "table.csv").write_text("a,b\n1,2\n", encoding="utf-8")

        def edit(plan):
            plan["extras"] = [{"id": "stuff", "path": str(ex), "include": True, "private": False},
                              {"id": "tables", "path": str(txt), "include": True, "private": False}]
        self.build(edit)
        names = {Path(f).name for b in (self.pub, self.priv) for f in self.files(b)}
        for bad in (".env", ".env.local", "id_rsa", ".netrc", "key.pem", "config", "data.sqlite", "kaggle.json",
                    "run.db"):
            self.assertNotIn(bad, names)
        self.assertIn("extras/stuff/results.parquet", self.files(self.priv))  # data files stay private
        self.assertIn("extras/tables/table.csv", self.files(self.priv))  # extras are always private now
        # check() refuses such files anywhere and reads text past any size limit.
        (self.priv / ".env").write_text("A=1\n", encoding="utf-8")
        self.assertTrue(any("credential file" in e for e in pack.check(self.priv, quiet=True)[0]))
        (self.pub / "uploads").mkdir(exist_ok=True)
        (self.pub / "uploads" / "x.sqlite").write_bytes(b"\0")
        self.assertTrue(any("x.sqlite" in e for e in pack.check(self.pub, quiet=True)[0]))
        pack.CHUNK_CHARS, pack.CHUNK_OVERLAP = 1000, 200
        big = self.pub / "uploads" / "big.txt"
        big.write_text("." * 990 + FAKE_GITHUB + "." * 3000 + "token " + FAKE_GITHUB, encoding="utf-8")
        hits = [e for e in pack.check(self.pub, quiet=True)[0] if "github-token" in e and "big.txt" in e]
        self.assertEqual(len(hits), 2)

    def test_f12_check_rederives_every_routing_decision(self):
        pub = self.clean_public()
        trace_file = next(pub.glob("runs/*/traces/*.json"))
        d = json.loads(trace_file.read_text(encoding="utf-8"))
        d["steps"].append({"step_id": 9, "source": "agent", "model_name": "gpt-5", "message": "x"})
        d["steps"][0]["message"] = "Please solve:\n" + STATEMENT_LONG
        trace_file.write_text(json.dumps(d), encoding="utf-8")
        (pub / "adapters" / "zz").mkdir(parents=True)
        (pub / "adapters" / "zz" / "adapter.json").write_text(json.dumps(
            {"teacher_models": ["claude-sonnet-4.5"], "trained_on_competition_tasks": False,
             "base_model": "gemma-4-31b"}), encoding="utf-8")
        (pub / "training" / "tt").mkdir(parents=True)
        (pub / "training" / "tt" / "training.json").write_text(json.dumps(
            {"teacher_models": ["qwen3"], "task_source": "own"}), encoding="utf-8")
        (pub / "training" / "tt" / "rows.jsonl").write_text(json.dumps(
            {"messages": [{"role": "user", "content": "Fix demo_1 please"}]}) + "\n", encoding="utf-8")
        (pub / "notes").mkdir()
        (pub / "notes" / "n.md").write_text("We saw: " + STATEMENT_SHORT.lower(), encoding="utf-8")
        (pub / "packages" / "pp" / "prompts").mkdir(parents=True)
        (pub / "packages" / "pp" / "prompts" / "p.md").write_text("see trace_demo_1.json", encoding="utf-8")
        (pub / "extras" / "ee").mkdir(parents=True)
        (pub / "extras" / "ee" / "a.txt").write_text("acme__demo-1", encoding="utf-8")
        errors = self.errors(pub)
        expected = ["'gpt-5'", "competition problem statement in runs/", "adapter zz: restricted teacher",
                    "competition task id in training/tt/rows.jsonl", "competition problem statement in notes/n.md",
                    "competition task id in packages/pp/prompts/p.md", "competition task id in extras/ee/a.txt"]
        for want in expected:
            self.assertTrue(any(want in e for e in errors), (want, errors))
        # The curator's ingest relies on check() and rejects the bucket.
        collect.STORE = self.tmp / "store"
        collect.ingest([str(pub)])
        con = collect.db()
        self.assertEqual(con.execute("SELECT count(*) FROM contributions").fetchone()[0], 0)
        con.close()

    def test_f13_attempts_without_traces_keep_unique_ids(self):
        results(self.work / "r" / "out", [{"iid": f"widget_{i}", "patch": ""} for i in (1, 2, 3)], traces=False)
        self.build(lambda p: p["runs"][0].update({"model": "gemma-4-31b"}))
        rows = self.rows(self.pub)
        self.assertEqual(sorted(r["instance_id"] for r in rows), ["widget_1", "widget_2", "widget_3"])
        self.assertEqual(len({r["attempt_id"] for r in rows}), 3)

    def test_f14_python_39_syntax(self):
        for rel in ("pack.py", "collect.py", "tools/make_competition_keys.py", "tests/test_pack.py"):
            source = (ROOT / rel).read_text(encoding="utf-8")
            tree = ast.parse(source, feature_version=(3, 9)) if sys.version_info >= (3, 9) else ast.parse(source)
            for node in ast.walk(tree):
                self.assertNotEqual(type(node).__name__, "Match", rel)
                if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "write_text":
                    self.assertNotIn("newline", [k.arg for k in node.keywords], rel)

    def test_f14_broken_links_do_not_crash(self):
        out = self.work / "r" / "out"
        results(out, [{"iid": "widget_9", "trace": doc("gemma-4-31b", "t")}])
        lora = self.work / "lora"
        lora.mkdir()
        (lora / "adapter_config.json").write_text("{}", encoding="utf-8")
        try:
            os.symlink(str(self.tmp / "missing.json"), str(out / "traces" / "trace_ghost.json"))
            os.symlink(str(self.tmp / "missing.bin"), str(lora / "adapter_model.safetensors"))
            os.symlink(str(self.tmp / "missing.zip"), str(self.work / "agent.zip"))
        except (OSError, NotImplementedError):
            self.skipTest("this account cannot create links")
        self.build()
        self.assertIn("widget_9", self.ids(self.pub))

    def test_f15_private_slug_always_differs(self):
        for n in range(1, 60):
            user = "a" * n
            pub, priv = pack.dataset_slug(user, False), pack.dataset_slug(user, True)
            self.assertNotEqual(pub, priv)
            self.assertLessEqual(len(priv), 50)
            self.assertTrue(priv.endswith("-private"))

    def test_f16_upload_deletes_old_versions_and_guide_says_so(self):
        results(self.work / "r" / "out", [{"iid": "widget_9", "trace": doc("gemma-4-31b", "t")}])
        self.build()
        calls = []

        class Done:
            returncode = 0
            stdout = ""

        def fake_run(cmd, **kw):
            calls.append(cmd)
            if cmd[1:3] == ["datasets", "metadata"]:  # upload reads isPrivate before versioning
                folder = Path(cmd[cmd.index("-p") + 1])
                (folder / "dataset-metadata.json").write_text(json.dumps({"id": "x/y", "isPrivate": True}),
                                                              encoding="utf-8")
            return Done()
        old_run, old_cmd = pack.subprocess.run, pack.kaggle_cmd
        pack.subprocess.run, pack.kaggle_cmd = fake_run, lambda: ["kaggle"]
        try:
            pack.upload(self.tmp / "out", yes=True)
        finally:
            pack.subprocess.run, pack.kaggle_cmd = old_run, old_cmd
        versions = [c for c in calls if c[1:3] == ["datasets", "version"]]
        self.assertTrue(versions)
        self.assertTrue(all("--delete-old-versions" in c for c in versions))
        guide = (ROOT / "CONTRIBUTE.md").read_text(encoding="utf-8")
        flat = " ".join(guide.lower().split())
        self.assertIn("local_names", guide)
        self.assertIn("old versions", flat)
        self.assertIn("delete the dataset", flat)
        self.assertFalse(any(ch in guide for ch in ("\u2014", "\u2013")))


class ScaleTest(Base):
    def test_s1_copies_of_an_attempt_are_packed_once(self):
        items = [{"iid": "widget_7", "trace": doc("gemma-4-31b", "a")},
                 {"iid": "widget_8", "trace": doc("gemma-4-31b", "b")}]
        results(self.work / "results" / "exp" / "out", items)
        shutil.copytree(self.work / "results" / "exp", self.work / "backup" / "exp-copy")
        plan = self.build()
        self.assertEqual(sum(r["attempts"] for r in plan["runs"]), 2)
        self.assertEqual(sum(r["duplicate_attempts"] for r in plan["runs"]), 2)
        self.assertEqual(len(self.rows(self.pub)), 2)
        # One copy listed under a restricted model keeps every copy private.

        def edit(plan):
            for r in plan["runs"]:
                if "backup" in r["group"]:
                    r["model"] = "gpt-5"
        self.build(edit)
        self.assertEqual(self.rows(self.pub), [])
        self.assertEqual(len(self.rows(self.priv)), 2)

    def test_s2_adapter_alias_counts_as_the_package_base_model(self):
        pkg = self.work / "sub"
        results(pkg / "results" / "out", [{"iid": "widget_7", "trace": doc("localization-a", "lora")}])
        (pkg / "agent.yaml").write_text("name: root\nmodel: gemma-4-31b-it-qat-w4a16-ct\nadapter: localization-a\n",
                                        encoding="utf-8")
        plan = self.build()
        self.assertEqual(plan["runs"][0]["model_kind"], "gemma")
        self.assertEqual(self.ids(self.pub), {"widget_7"})
        self.assertEqual(pack.check(self.pub, quiet=True)[0], [])
        (pkg / "agent.yaml").write_text("name: root\nmodel: gemma-4-31b-it-qat-w4a16-ct\n", encoding="utf-8")
        self.build()
        self.assertEqual(self.ids(self.priv), {"widget_7"})

    def test_s3_training_checkpoints_are_grouped(self):
        def adapter(d):
            d.mkdir(parents=True)
            # Distinct content per folder: identical adapters are grouped as copies (see test_adapter_copies).
            (d / "adapter_config.json").write_text(json.dumps({"base_model_name_or_path": "gemma-4",
                                                               "made_for": d.as_posix()}), encoding="utf-8")
            (d / "adapter_model.safetensors").write_bytes(d.as_posix().encode())
        for n in (100, 200, 300):
            adapter(self.work / "train_a" / f"checkpoint-{n}")
        adapter(self.work / "train_b")
        adapter(self.work / "train_b" / "checkpoint-50")
        (self.work / "pkg").mkdir()
        (self.work / "pkg" / "agent.yaml").write_text("name: root\n", encoding="utf-8")
        adapter(self.work / "pkg" / "adapters" / "final")
        plan = pack.scan([str(self.work)], self.tmp / "plan.json")
        by = {Path(a["path"]).relative_to(self.work.resolve()).as_posix(): a for a in plan["adapters"]}
        self.assertEqual(set(by), {"train_a/checkpoint-300", "train_b", "pkg/adapters/final"})
        self.assertEqual((by["train_a/checkpoint-300"]["include"], by["train_a/checkpoint-300"]["checkpoints"]),
                         (False, 3))
        self.assertEqual(by["train_b"]["checkpoints"], 1)
        self.assertEqual([by[k]["include_weights"] for k in sorted(by)], [True, False, False])

    def test_s4_numbered_batches_and_task_copies_are_grouped(self):
        def task_file(path, iid):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"instance_id": iid, "repo": "acme/widget", "base_commit": "b" * 40,
                                        "problem_statement": "own", "patch": ""}) + "\n", encoding="utf-8")
        task_file(self.work / "tasks" / "batch_1" / "tasks.jsonl", "widget_1")
        task_file(self.work / "tasks" / "batch_2" / "tasks.jsonl", "widget_2")
        task_file(self.work / "runs" / "x" / "tasks" / "widget_7" / "tasks.jsonl", "widget_7")
        task_file(self.work / "runs" / "x" / "tasks" / "widget_8" / "tasks.jsonl", "widget_8")
        task_file(self.work / "parts" / "tasks_part1.jsonl", "widget_11")
        task_file(self.work / "parts" / "tasks_part2.jsonl", "widget_12")
        plan = pack.scan([str(self.work)], self.tmp / "plan.json")
        self.assertEqual(sorted(t["rows"] for t in plan["task_sets"]), [2, 2, 2])


class CompetitionContentTest(Base):
    def test_problem_statements_route_attempts_rows_and_notes(self):
        template = "You are a coding agent.\n\n<issue>\n{}\n</issue>\n\nFix it."
        results(self.work / "r" / "out", [
            {"iid": "widget_1", "trace": doc("gemma-4-31b", "a",
                                             prompt=template.format(STATEMENT_LONG.upper().replace(" ", "\n  ")))},
            {"iid": "widget_2", "trace": doc("gemma-4-31b", "b", prompt=template.format(STATEMENT_SHORT))},
            {"iid": "widget_3", "trace": doc("gemma-4-31b", "c", prompt=template.format("Own issue text here."))}])
        rows = self.work / "train" / "rows.jsonl"
        rows.parent.mkdir(parents=True)
        rows.write_text(json.dumps({"messages": [{"role": "user", "content": "Task: " + STATEMENT_LONG}]}) + "\n",
                        encoding="utf-8")
        tasks = self.work / "mine" / "tasks.jsonl"
        tasks.parent.mkdir(parents=True)
        own = '{"instance_id":"widget_20",  "repo": "acme/widget", "base_commit": "d", "patch": "", ' \
              '"problem_statement": "Own words"}'
        tasks.write_text(own + "\n" + json.dumps({"instance_id": "widget_21", "repo": "acme/widget",
                                                  "base_commit": "e", "patch": "",
                                                  "problem_statement": STATEMENT_LONG}) + "\n", encoding="utf-8")
        note = self.work / "notes" / "experiments.jsonl"
        note.parent.mkdir(parents=True)
        # Written as ASCII JSON, so the curly quote sits in the file as \u2019.
        note.write_text(json.dumps({"idea": "x", "result": STATEMENT_SHORT.replace("when", "when\u2019")}) + "\n",
                        encoding="utf-8")

        def edit(plan):
            plan["training_sets"][0].update({"teacher_models": ["qwen3-coder"], "task_source": "own"})
        self.build(edit)
        self.assertEqual(self.ids(self.pub), {"widget_3"})
        reasons = {r["instance_id"]: r["private_reasons"] for r in self.rows(self.priv)}
        self.assertEqual(reasons["widget_1"], ["competition problem statement"])
        self.assertEqual(reasons["widget_2"], ["competition problem statement"])
        self.assertTrue(list(self.priv.glob("training/*/rows.jsonl")))
        self.assertTrue(list(self.priv.glob("notes/*")))
        # Own task rows are written byte for byte; the copied statement row is dropped.
        lines = next(self.pub.glob("tasks/*/tasks.jsonl")).read_bytes().decode("utf-8").splitlines()
        self.assertEqual(lines, [own])

    def test_statement_found_in_raw_json_with_escapes(self):
        pack.load_competition_tasks(self.comp)
        text = STATEMENT_LONG.replace("Steps:", "Steps\u2019:")
        self.assertTrue(pack.has_competition_statement(json.dumps({"p": "x " + STATEMENT_LONG})))
        self.assertTrue(pack.has_competition_statement(json.dumps({"p": text})))  # \u2019 escape undone
        self.assertTrue(pack.has_competition_statement(json.dumps(json.dumps({"p": STATEMENT_LONG}))))
        self.assertTrue(pack.has_competition_statement(STATEMENT_LONG[:150]))  # excerpts count too (R2-12)
        self.assertFalse(pack.has_competition_statement("Frobnicate quietly when the gizmo"))


# ----------------------------------------------------------------------------- second review

FAKE_GROQ = "gs" + "k_" + "A1b2C3d4" * 6
FAKE_OPENAI = "sk-" + "proj-" + "Q7" * 20
FAKE_TOGETHER = "tgp_" + "v1_" + "x9" * 20
FAKE_NVIDIA = "nv" + "api-" + "Q8" * 30
FAKE_YA29 = "ya" + "29." + "a0AfH6SMBxyz" * 3
FAKE_REFRESH = "1/" + "/0g" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
FAKE_BASIC = "YWxpY2U6" + "aHVudGVyMnBhc3N3b3Jk"
FAKE_PASS = "hunter" + "2pass"


def tar_bytes(members):
    """A .tar.gz archive in memory from {name: bytes}."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeKaggle:
    """Replaces subprocess.run and the Kaggle command inside pack. No network, nothing runs.

    private: what `datasets metadata` says (True, False, or None for a failed call).
    approvals: the list `datasets download` of the curator's approval dataset returns (None: the
    download fails). username: what `config view` prints (None: nothing)."""

    def __init__(self, exists=True, private=True, approvals=None, username=None):
        self.calls, self.exists, self.private = [], exists, private
        self.approvals, self.username = approvals, username

    def __enter__(self):
        self.saved = (pack.subprocess.run, pack.kaggle_cmd)

        class Result:
            def __init__(self, rc, stdout=""):
                self.returncode, self.stdout = rc, stdout

        def run(cmd, **kw):
            self.calls.append(cmd)
            if cmd[1:3] == ["datasets", "status"]:
                return Result(0 if self.exists else 1)
            if cmd[1:3] == ["datasets", "metadata"]:
                if self.private is None:
                    return Result(1)
                meta = {"id": cmd[cmd.index("-d") + 1], "title": "t"}
                if self.private:
                    meta["isPrivate"] = True  # the Kaggle CLI leaves the field out when it is false
                Path(cmd[cmd.index("-p") + 1], "dataset-metadata.json").write_text(json.dumps(meta), encoding="utf-8")
                return Result(0)
            if cmd[1:3] == ["datasets", "download"]:
                if self.approvals is None or cmd[cmd.index("-d") + 1] != pack.APPROVALS_DATASET:
                    return Result(1)
                Path(cmd[cmd.index("-p") + 1], pack.APPROVALS_FILE).write_text(json.dumps(self.approvals),
                                                                               encoding="utf-8")
                return Result(0)
            if cmd[1:3] == ["config", "view"]:
                return Result(0, f"Configuration values from x\n- username: {self.username}\n" if self.username else "")
            return Result(0)
        pack.subprocess.run, pack.kaggle_cmd = run, (lambda: ["kaggle-fake"])
        return self

    def __exit__(self, *exc):
        pack.subprocess.run, pack.kaggle_cmd = self.saved

    def uploads(self):
        return [c for c in self.calls if c[1:3] in (["datasets", "create"], ["datasets", "version"])]


class SecondReviewTest(Base):
    """One regression test per finding of the second review (R2-1 to R2-14) and the new flow."""

    def test_r2_01_task_rows_and_snapshots(self):
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")}])
        td = self.work / "mytasks"
        (td / "snapshots").mkdir(parents=True)
        clean = {"instance_id": "widget_7", "repo": "own/widget", "base_commit": "b" * 40,
                 "problem_statement": "Widget breaks on empty input.", "patch": "--- a\n+++ b\n", "test_patch": ""}
        rows = [clean,
                {"instance_id": "widget_8", "repo": "own/widget", "base_commit": "b" * 40,
                 "problem_statement": "Crash in /home/alice/src", "patch": "", "notes": "key " + FAKE_GROQ},
                {"instance_id": "widget_9", "repo": "own/widget", "base_commit": "b" * 40,
                 "problem_statement": "Rewritten.", "original_problem_statement": STATEMENT_LONG, "patch": ""},
                {"instance_id": "widget_10", "repo": "own/widget", "base_commit": "b" * 40,
                 "problem_statement": "Mail me", "patch": "+a = 'bob@corp-mail.com'\n"}]
        lines = [json.dumps(r) for r in rows]
        (td / "tasks.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        env = b"OPENAI_API_KEY=" + FAKE_OPENAI.encode() + b"\n"
        (td / "snapshots" / "widget_7.tar.gz").write_bytes(tar_bytes({"widget/.env": env, "widget/x.py": b"x = 1\n"}))
        self.build()
        pub_lines = (next(self.pub.glob("tasks/*/tasks.jsonl")).read_bytes().decode("utf-8").splitlines())
        self.assertEqual(pub_lines, [lines[0]])  # byte for byte
        priv_lines = next(self.priv.glob("tasks/*/tasks.jsonl")).read_bytes().decode("utf-8").splitlines()
        self.assertEqual(sorted(priv_lines), sorted(lines[1:]))
        self.assertFalse(any("snapshots" in f for f in self.files(self.pub)))
        self.assertTrue(any(f.endswith("snapshots/widget_7.tar.gz") for f in self.files(self.priv)))
        # A clean snapshot (text and an image) stays public.
        (td / "snapshots" / "widget_7.tar.gz").write_bytes(tar_bytes({"widget/x.py": b"x = 1\n",
                                                                      "widget/logo.png": b"\x89PNG\0\0"}))
        self.build()
        self.assertTrue(any(f.endswith("snapshots/widget_7.tar.gz") for f in self.files(self.pub)))
        self.assertEqual(pack.snapshot_problems(next(self.pub.glob("tasks/*/snapshots/*"))), [])
        # check() no longer exempts tasks/: a forged row or snapshot in public is refused.
        tf = next(self.pub.glob("tasks/*/tasks.jsonl"))
        with open(tf, "ab") as f:
            f.write(lines[1].encode("utf-8") + b"\n")
        snap = next(self.pub.glob("tasks/*/snapshots/*"))
        snap.write_bytes(tar_bytes({"widget/.git/config": b"[core]\n"}))
        errors = self.errors(self.pub)
        self.assertTrue(any("groq-key" in e and "tasks/" in e for e in errors), errors)
        self.assertTrue(any("credential file" in e and "snapshots" in e for e in errors), errors)

    def test_r2_02_utf16_and_unsearchable_files(self):
        out = self.work / "r" / "out"
        results(out, [{"iid": "widget_1", "trace": doc("gemma-4-31b", "a")},
                      {"iid": "widget_2", "trace": doc("gemma-4-31b", "b")},
                      {"iid": "widget_3", "trace": doc("gemma-4-31b", "c")},
                      {"iid": "widget_4", "trace": doc("gemma-4-31b", "d")}])
        (out / "logs").mkdir()
        secret = f"OPENAI_API_KEY={FAKE_OPENAI}\nC:\\Users\\alice\\proj\\run.py\nmail alice.smith@corp-mail.com\n"
        (out / "logs" / "widget_1.log").write_bytes(b"\xff\xfe" + secret.encode("utf-16-le"))
        (out / "logs" / "widget_2.log").write_bytes(b"\xff\xfe" + (secret + STATEMENT_LONG).encode("utf-16-le"))
        (out / "logs" / "widget_3.log").write_bytes(b"plain\0text\n")
        (out / "logs" / "widget_4.log").write_bytes(b"bad \xff\xfe bytes\n")
        notes = self.work / "n"
        notes.mkdir()
        (notes / "links.md").write_bytes(b"\xff\xfe" + secret.encode("utf-16-le"))
        self.build(lambda p: p["notes"].append({"id": "links", "path": str(notes / "links.md"), "include": True,
                                                "private": False}))
        self.assertEqual(self.ids(self.pub), {"widget_1"})
        reasons = {r["instance_id"]: r["private_reasons"] for r in self.rows(self.priv)}
        self.assertIn("competition problem statement", reasons["widget_2"])
        self.assertTrue(any("cannot be searched" in r for r in reasons["widget_3"]))
        self.assertTrue(any("cannot be searched" in r for r in reasons["widget_4"]))
        log = next(self.pub.glob("runs/*/logs/*.log")).read_bytes()
        text = log.decode("utf-8")  # written back as UTF-8
        for leak in (FAKE_OPENAI, "alice", "corp-mail"):
            self.assertNotIn(leak, text)
        self.assertFalse(any(f.startswith("notes/") for f in self.files(self.pub)))
        # check() refuses unsearchable text in public.
        (self.pub / "uploads").mkdir()
        (self.pub / "uploads" / "u.csv").write_bytes(b"a,b\n\0\0\n")
        self.assertTrue(any("cannot be searched" in e for e in self.errors(self.pub)))

    def test_r2_03_competition_material_outside_the_task_prompt(self):
        out = self.work / "r" / "out"
        obs = doc("gemma-4-31b", "reading", prompt="Read /task/issue.md and fix it.")
        obs["steps"].append({"step_id": 9, "source": "agent", "model_name": "gemma-4-31b", "message": "",
                             "observation": {"results": [{"content": STATEMENT_LONG}]}})
        results(out, [{"iid": "widget_1", "trace": obs},
                      {"iid": "widget_2", "trace": doc("gemma-4-31b", "b")},
                      {"iid": "widget_3", "trace": doc("gemma-4-31b", "c")},
                      {"iid": "demo-pr-1", "repo": None, "trace": doc("gemma-4-31b", "d")},
                      {"iid": "widget_5", "trace": doc("gemma-4-31b", "e")}])
        (out / "logs").mkdir()
        (out / "logs" / "widget_2.log").write_text("Prompt:\n" + STATEMENT_LONG, encoding="utf-8")
        (out / "test_outputs").mkdir()
        (out / "test_outputs" / "widget_3.log").write_text("see acme__demo-1 for the same failure", encoding="utf-8")
        ad = self.work / "lora" / "final"
        ad.mkdir(parents=True)
        (ad / "adapter_config.json").write_text(json.dumps({"base_model_name_or_path": "google/gemma-4-31b-it"}),
                                                encoding="utf-8")
        (ad / "README.md").write_text("Trained on recordings of acme__demo-1.\n", encoding="utf-8")

        def edit(plan):
            plan["adapters"][0].update({"trained_on_competition_tasks": False, "teacher_models": ["gemma-4-31b-it"],
                                        "include_weights": False})
        self.build(edit)
        self.assertEqual(self.ids(self.pub), {"widget_5"})
        self.assertEqual(self.ids(self.priv), {"widget_1", "widget_2", "widget_3", "demo-pr-1"})
        self.assertFalse(list(self.pub.glob("adapters/*")))
        self.assertNotIn("frobnicator", self.bucket_text(self.pub).lower())
        # An adapter.json "results" field naming a competition task keeps the adapter private too.
        (ad / "README.md").write_text("Plain card.\n", encoding="utf-8")

        def edit2(plan):
            edit(plan)
            plan["adapters"][0]["results"] = "demo_2 solved"
        self.build(edit2)
        self.assertFalse(list(self.pub.glob("adapters/*")))
        # check() searches every public attempt file.
        log = next(self.pub.glob("runs/*/traces/*.json"))
        d = json.loads(log.read_text(encoding="utf-8"))
        d["steps"][1]["observation"] = {"results": [{"content": STATEMENT_SHORT}]}
        log.write_text(json.dumps(d), encoding="utf-8")
        self.assertTrue(any("competition problem statement in runs/" in e for e in self.errors(self.pub)))

    def test_r2_04_model_names_in_training_rows_extras_and_notes(self):
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")}])
        tr = self.work / "distill"
        tr.mkdir()
        (tr / "rows.jsonl").write_text(json.dumps({"messages": [{"role": "assistant", "content": "x"}],
                                                   "model": "claude-opus-4-1"}) + "\n", encoding="utf-8")
        ex = self.work / "openhands"
        ex.mkdir()
        (ex / "output.jsonl").write_text(json.dumps({"instance_id": "widget_9", "metadata": {"llm_config": {
            "model": "anthropic/claude-sonnet-4-5"}}}) + "\n", encoding="utf-8")

        def edit(plan):
            plan["training_sets"][0].update({"teacher_models": ["qwen3-coder"], "task_source": "own"})
            plan["extras"].append({"id": "openhands", "path": str(ex), "include": True, "private": False})
        self.build(edit)
        text = self.bucket_text(self.pub)
        self.assertNotIn("claude", text.lower())
        self.assertTrue(list(self.priv.glob("training/*/rows.jsonl")))
        self.assertTrue(list(self.priv.glob("extras/openhands/*")))
        self.assertEqual(pack.models_in_json({"model": "x", "messages": [{"model": "hidden"}]}), {"x"})
        self.assertEqual(pack.models_in_json({"metadata": {"llm_config": {"model": "a/b"}}}), {"a/b"})
        # check() no longer trusts teacher_models: the rows are read.
        rows = self.work / "own-rows"
        rows.mkdir()
        (rows / "rows.jsonl").write_text(json.dumps({"messages": [{"role": "user", "content": "hi"}]}) + "\n",
                                         encoding="utf-8")
        self.build(lambda p: [t.update({"teacher_models": ["qwen3-coder"], "task_source": "own"})
                              for t in p["training_sets"]])
        public_rows = [p for p in self.pub.glob("training/*/rows.jsonl")]
        self.assertEqual(len(public_rows), 1)
        public_rows[0].write_text(json.dumps({"messages": [], "model": "claude-opus-4-1"}) + "\n", encoding="utf-8")
        self.assertTrue(any("claude-opus-4-1" in e for e in self.errors(self.pub)))

    def test_r2_05_bucket_comes_from_the_folder_and_the_caller(self):
        pub = self.clean_public()
        rec = json.loads((pub / "contribution.json").read_text(encoding="utf-8"))
        rec["bucket"] = "private"
        (pub / "contribution.json").write_text(json.dumps(rec), encoding="utf-8")
        self.assertTrue(any("says bucket 'private'" in e for e in self.errors(pub)))
        self.assertTrue(any("public bucket was expected" in e
                            for e in pack.check(self.priv, quiet=True, expected="public")[0]) or not self.priv.exists())
        with FakeKaggle() as fk, self.assertRaises(SystemExit):
            pack.upload(self.tmp / "out", yes=True)
        self.assertEqual(fk.uploads(), [])

    def test_r2_06_orphan_traces_and_references_outside_the_bucket(self):
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "a")},
                                          {"iid": "widget_8", "trace": doc("gemma-4-31b", "b")}])
        self.build()
        run_dir = next(self.pub.glob("runs/*"))
        rows = [json.loads(line) for line in (run_dir / "attempts.jsonl").read_text(encoding="utf-8").splitlines()]
        (self.pub / rows[1]["files"]["trace"]).write_text(json.dumps(doc("claude-opus-4", "x")), encoding="utf-8")
        (self.tmp / "out" / "outside-secret.log").write_text("curator private file\n", encoding="utf-8")
        rows[0]["files"]["test_output"] = "../../outside-secret.log"
        (run_dir / "attempts.jsonl").write_text(json.dumps(rows[0]) + "\n", encoding="utf-8")
        errors = self.errors(self.pub)
        self.assertTrue(any("not listed in attempts.jsonl" in e for e in errors), errors)
        self.assertTrue(any("claude-opus-4" in e for e in errors), errors)
        self.assertTrue(any("outside its run folder" in e for e in errors), errors)
        # collect.py export refuses a stored path outside the bucket.
        inside = next(self.pub.glob("runs/*/patches/*"))
        self.assertEqual(collect.bucket_file(inside, self.pub, "x"), inside.resolve())
        with self.assertRaises(SystemExit):
            collect.bucket_file(self.tmp / "out" / "outside-secret.log", self.pub, "x")
        collect.STORE = self.tmp / "store"
        con = collect.db()
        con.execute("INSERT INTO contributions(key, bucket, path, kaggle_username, credit_name) VALUES(?,?,?,?,?)",
                    ("tester:public", "public", str(self.pub.resolve()), "tester", "Tester"))
        con.execute("INSERT INTO attempts(key, contribution, run_key, attempt_id, instance_id, competition_task, files) "
                    "VALUES(?,?,?,?,?,?,?)", ("tester:public/x", "tester:public", "tester:public/r", "x", "widget_7", 0,
                                              json.dumps({"test_output": str(self.tmp / "out" / "outside-secret.log")})))
        con.commit()
        con.close()
        with self.assertRaises(SystemExit):
            collect.export(self.tmp / "release", snapshots=False)

    def test_r2_07_home_paths_below_other_roots_and_prompts(self):
        text = ("cd /scratch/users/alice/run && ls /data/home/bobby/x; /gpfs/home/carol/models loaded; "
                "[dave@login01 ~]$ python run.py; erin@Erins-MacBook-Pro ~ % ls; file:///home/frank/x; "
                "/nfs/homes/gina/y PS C:\\Users\\hank> dir")
        raw = json.dumps({"obs": text})
        out = pack.Scrubber().text(raw)
        for leak in ("alice", "bobby", "carol", "dave", "login01", "erin", "Erins", "frank", "gina", "hank"):
            self.assertNotIn(leak, out)
        self.assertEqual(pack.find_personal(out), [])
        self.assertTrue(len(pack.find_personal(raw)) >= 8)
        # Repository folders called users or home are left alone.
        for fine in ("app/users/models.py", "/testbed/users/views.py", "src/home/index.html", "a/users/x.py"):
            self.assertEqual(pack.find_personal(fine), [], fine)

    def test_r2_08_router_prefixes_prove_nothing(self):
        for name in ("ollama/my-mystery-model", "ollama_chat/command-r", "my-ollama-model", "hosted_vllm/x",
                     "together_ai/some-model", "llama_cpp/model"):
            self.assertEqual(pack.model_kind(name), "unknown", name)
        for name, kind in (("ollama/llama3", "open-teacher"), ("ollama/gemma3:27b", "gemma"),
                           ("openai/gpt_oss_20b", "open-teacher"), ("openai/text-davinci-003", "restricted-teacher"),
                           ("together_ai/Qwen/Qwen3-Coder", "open-teacher")):
            self.assertEqual(pack.model_kind(name), kind, name)
        results(self.work / "r" / "out", [{"iid": "widget_1", "trace": doc("ollama/my-mystery-model", "x")}])
        self.build()
        self.assertEqual(self.ids(self.priv), {"widget_1"})

    def test_r2_09_local_names_that_contain_model_words(self):
        names = pack.local_names(["gemma-rig", "claude-dupont", "sonnet01", "gemma", "Claude"])
        for n in ("gemma-rig", "claude-dupont", "sonnet01"):
            self.assertIn(n, names)
        self.assertNotIn("gemma", names)
        self.assertNotIn("Claude", names)
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc(
            "gemma-4-31b", "Running on gemma-rig; user claude-dupont; host sonnet01 ready")}])
        self.build(lambda p: p["contributor"].update({"local_names": ["gemma-rig", "claude-dupont", "sonnet01"]}))
        text = self.bucket_text(self.pub)
        for leak in ("gemma-rig", "claude-dupont", "sonnet01"):
            self.assertNotIn(leak, text)
        self.assertIn("gemma-4-31b", text)

    def test_r2_10_more_secret_formats(self):
        samples = {
            "groq-key": f"export GROQ_API_KEY={FAKE_GROQ}", "together-key": f"TOGETHER_API_KEY={FAKE_TOGETHER}",
            "nvidia-key": f"api_key: {FAKE_NVIDIA}", "google-oauth-token": f'"access_token": "{FAKE_YA29}"',
            "google-refresh-token": f'"refresh_token": "{FAKE_REFRESH}"',
            "netrc-password": "machine api.wandb.ai login user password " + "0123456789abcdef" * 2,
            "wandb-login": "wandb login " + "fedcba9876543210" * 2 + "abcdef12",
            "basic-auth": "Authorization: Basic " + FAKE_BASIC,
            "url-credentials": f"DATABASE_URL=postgresql://alice:{FAKE_PASS}@db.internal/x",
            "assigned-secret": f"MY_SERVICE_PASSWORD = '{FAKE_PASS}'"}
        for rule, text in samples.items():
            found = {h[0] for h in pack.find_secrets(text)}
            self.assertIn(rule, found, text)
            cleaned = pack.Scrubber().text(json.dumps({"x": text}))
            json.loads(cleaned)
            self.assertEqual(pack.find_secrets(cleaned), [], cleaned)
        for secret in (FAKE_GROQ, FAKE_TOGETHER, FAKE_NVIDIA, FAKE_YA29, FAKE_REFRESH, FAKE_BASIC, FAKE_PASS):
            self.assertNotIn(secret, pack.Scrubber().text(" ".join(samples.values())))
        # References, counts and words are not secrets.
        for fine in ("OPENAI_API_KEY=$OPENAI_API_KEY", 'api_key = os.environ["X_TOKEN"]', "max_tokens: 4096",
                     "basic usage of the parser", "password: ********", "num_tokens=12345678"):
            self.assertEqual(pack.find_secrets(fine), [], fine)

    def test_r2_11_upload_refuses_a_failed_or_changed_build(self):
        out = self.work / "r" / "out"
        results(out, [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok"),
                       "patch": "+# tuned on gpubox7 by bobby\n"}])
        self.build(lambda p: p["contributor"].update({"local_names": ["bobby", "gpubox7"]}), fail=True)
        self.assertTrue((self.tmp / "out" / "REVIEW-patch-hits.json").exists())
        self.assertFalse((self.tmp / "out" / pack.PASS_MARKER).exists())
        with FakeKaggle() as fk, self.assertRaises(SystemExit):
            pack.upload(self.tmp / "out", yes=True)
        self.assertEqual(fk.calls, [])
        # A passing build, then a change in a bucket: refused before any Kaggle call.
        (out / "patches" / "widget_7.patch").write_text("--- a\n", encoding="utf-8")
        self.build()
        self.assertTrue((self.tmp / "out" / pack.PASS_MARKER).exists())
        with open(next(self.pub.glob("runs/*/traces/*.json")), "a", encoding="utf-8") as f:
            f.write(" ")
        with FakeKaggle() as fk, self.assertRaises(SystemExit):
            pack.upload(self.tmp / "out", yes=True)
        self.assertEqual(fk.calls, [])
        # A REVIEW file left in place refuses too.
        self.build()
        (self.tmp / "out" / "REVIEW-patch-hits.json").write_text("[]", encoding="utf-8")
        self.assertTrue(any("REVIEW" in p for p in pack.verify_build(self.tmp / "out")))

    def test_r2_12_statement_forms(self):
        pack.load_competition_tasks(self.comp)
        forms = {
            "html": "<p>" + STATEMENT_LONG.replace("'", "&#39;").replace(" ", "&nbsp;", 3) + "</p>",
            "repr": repr(STATEMENT_LONG).replace("'", "\\x27"),
            "excerpt": "Task text: " + STATEMENT_LONG[:150] + "...",
            "wrapped": "\n".join("> " + STATEMENT_LONG[i:i + 60] for i in range(0, len(STATEMENT_LONG), 60)),
            "hyphen": STATEMENT_LONG.replace("widget queue", "wid-\n  get queue"),
            "middle": STATEMENT_LONG[60:260],
            "short": "Notes: " + STATEMENT_SHORT.upper(),
        }
        for name, text in forms.items():
            self.assertTrue(pack.has_competition_statement(text), name)
        self.assertFalse(pack.has_competition_statement(STATEMENT_SHORT[:-10]))
        self.assertFalse(pack.has_competition_statement("The frobnicator works fine with an empty widget queue."))

    def test_r2_13_one_private_upload_then_publish_with_approval(self):
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")},
                                          {"iid": "demo_1", "repo": "acme/demo", "trace": doc("gemma-4-31b", "c")}])
        self.build()
        out = self.tmp / "out"
        with FakeKaggle(exists=False) as fk:
            pack.upload(out, yes=True)
        ups = fk.uploads()
        self.assertEqual(len(ups), 1)
        self.assertEqual(ups[0][1:3], ["datasets", "create"])
        self.assertEqual(Path(ups[0][ups[0].index("-p") + 1]), out)
        self.assertNotIn("--public", ups[0])
        meta = json.loads((out / "dataset-metadata.json").read_text(encoding="utf-8"))
        self.assertTrue(meta["id"].endswith("-private"))
        with FakeKaggle() as fk:
            pack.upload(out, yes=True)
        self.assertTrue(fk.uploads() and all("--delete-old-versions" in c for c in fk.uploads()))
        # publish needs an entry in the curator's approval list (a public Kaggle dataset only the
        # curator's account can write) for this owner and exactly this public folder.
        approvals = self.tmp / "approvals" / "approvals.json"
        with FakeKaggle(approvals=[{"owner": "tester", "sha256": "0" * 64, "approved_utc": "x"}]) as fk, \
                self.assertRaises(SystemExit):
            pack.publish(out, True)
        self.assertEqual(fk.uploads(), [])
        collect.approve_public("tester", approvals, bucket=self.pub)
        listed = json.loads(approvals.read_text(encoding="utf-8"))
        self.assertEqual([e["owner"] for e in listed], ["tester"])
        self.assertEqual(listed[0]["sha256"], pack.sha256_file(self.pub / "SHA256SUMS"))
        with FakeKaggle(exists=False, approvals=listed) as fk:
            pack.publish(out, True)
        downloads = [c for c in fk.calls if c[1:3] == ["datasets", "download"]]
        self.assertEqual([c[c.index("-d") + 1] for c in downloads], [pack.APPROVALS_DATASET])
        ups = fk.uploads()
        self.assertEqual(len(ups), 1)
        self.assertIn("--public", ups[0])
        self.assertEqual(Path(ups[0][ups[0].index("-p") + 1]), self.pub)
        # The curator never approves a failing bucket.
        with open(next(self.pub.glob("runs/*/traces/*.json")), "w", encoding="utf-8") as f:
            json.dump(doc("gpt-5", "x"), f)
        with self.assertRaises(SystemExit):
            collect.approve_public("tester", self.tmp / "approvals2.json", bucket=self.pub)
        self.assertFalse((self.tmp / "approvals2.json").exists())
        # Nothing public: publish refuses and says the old version stays online.
        shutil.rmtree(self.work / "r")
        results(self.work / "q" / "out", [{"iid": "demo_2", "repo": "acme/demo", "trace": doc("gemma-4-31b", "x")}])
        self.build()
        with self.assertRaises(SystemExit) as cm, FakeKaggle(approvals=listed):
            pack.publish(out, True)
        self.assertIn("stays online", str(cm.exception))

    def test_r2_14_identical_traces_on_two_tasks_are_two_attempts(self):
        same = doc("gemma-4-31b", "the same text")
        results(self.work / "r" / "out", [{"iid": "widget_1", "trace": same}, {"iid": "widget_2", "trace": same}])
        plan = self.build()
        self.assertEqual(plan["runs"][0]["attempts"], 2)
        rows = self.rows(self.pub)
        self.assertEqual(sorted(r["instance_id"] for r in rows), ["widget_1", "widget_2"])
        self.assertEqual(len({r["attempt_id"] for r in rows}), 2)

    def test_model_aliases_from_the_plan(self):
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("localization-a", "lora")},
                                          {"iid": "widget_8", "trace": doc("claude-sonnet-4", "x")}])
        plan = pack.scan([str(self.work)], self.tmp / "p.json", competition_tasks=str(self.comp))
        self.assertEqual(plan["model_aliases"], {})

        def edit(p):
            p["model_aliases"] = {"localization-a": "gemma-4-31b-it", "claude-sonnet-4": "gemma-4-31b-it"}
        self.build(edit)
        # An alias from the plan labels the model (Gemma) but never makes an attempt public:
        # check() trusts only aliases of a package in the bucket (review 3, R3-13).
        self.assertEqual(self.ids(self.pub), set())
        rows = {r["instance_id"]: r for r in self.rows(self.priv)}
        self.assertEqual(set(rows), {"widget_7", "widget_8"})
        self.assertEqual(rows["widget_7"]["model_kind"], "gemma")
        self.assertTrue(any("alias from the plan" in r for r in rows["widget_7"]["private_reasons"]))
        meta = json.loads(next(p for p in self.priv.glob("runs/*/run.json")
                               if "localization-a" in p.read_text(encoding="utf-8")).read_text(encoding="utf-8"))
        self.assertEqual(meta["model_aliases"], {"localization-a": "gemma-4-31b-it"})
        # A public run.json that claims an alias is not believed, and a restricted alias is refused.
        pub = self.clean_public()
        run_json = next(pub.glob("runs/*/run.json"))
        meta = json.loads(run_json.read_text(encoding="utf-8"))
        meta["model_aliases"] = {"localization-a": "gemma-4-31b-it", "gpt-5": "gemma-4-31b-it"}
        run_json.write_text(json.dumps(meta), encoding="utf-8")
        trace_file = next(pub.glob("runs/*/traces/*.json"))
        trace_file.write_text(json.dumps(doc("localization-a", "lora")), encoding="utf-8")
        errors = self.errors(pub)
        self.assertTrue(any("'gpt-5'" in e for e in errors), errors)
        self.assertTrue(any("'localization-a'" in e for e in errors), errors)

    def test_adapter_copies_are_grouped_by_fingerprint(self):
        def adapter(d, cfg=None):
            d.mkdir(parents=True)
            (d / "adapter_config.json").write_text(json.dumps(cfg or {"base_model_name_or_path": "gemma-4", "r": 16}),
                                                   encoding="utf-8")
            (d / "adapter_model.safetensors").write_bytes(b"W" * 3000)
        for i in range(3):
            pkg = self.work / f"pkg{i}"
            pkg.mkdir()
            (pkg / "agent.yaml").write_text(f"name: p{i}\n", encoding="utf-8")
            adapter(pkg / "adapters" / "final")
        adapter(self.work / "loose" / "copy")
        adapter(self.work / "other", {"base_model_name_or_path": "gemma-4", "r": 8})
        plan = pack.scan([str(self.work)], self.tmp / "plan.json")
        self.assertEqual(len(plan["adapters"]), 2)
        grouped = next(a for a in plan["adapters"] if a["copies"])
        self.assertEqual(len(grouped["copies"]), 3)
        self.assertTrue(grouped["include_weights"])
        self.assertEqual(plan["adapter_weights"]["distinct_bytes"], 6000)
        self.assertEqual(plan["adapter_weights"]["with_copies_bytes"], 15000)

    def test_notes_and_extras_are_always_private(self):
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")}])
        n = self.work / "notes" / "experiments.jsonl"
        n.parent.mkdir()
        n.write_text(json.dumps({"idea": "x", "result": "y"}) + "\n", encoding="utf-8")
        ex = self.work / "tables"
        ex.mkdir()
        (ex / "t.csv").write_text("a,b\n", encoding="utf-8")
        (ex / "kaggle (1).json").write_text('{"username": "u"}', encoding="utf-8")

        def edit(plan):
            for note in plan["notes"]:
                note["private"] = False
            plan["extras"].append({"id": "tables", "path": str(ex), "include": True, "private": False})
        self.build(edit)
        self.assertFalse(any(f.startswith(("notes/", "extras/")) for f in self.files(self.pub)))
        self.assertTrue(any(f.startswith("notes/") for f in self.files(self.priv)))
        self.assertIn("extras/tables/t.csv", self.files(self.priv))
        self.assertNotIn("extras/tables/kaggle (1).json", self.files(self.priv))
        summary = (self.tmp / "out" / "SUMMARY.md").read_text(encoding="utf-8")
        self.assertIn("always private", summary)
        (self.pub / "notes").mkdir()
        (self.pub / "notes" / "n.md").write_text("plain\n", encoding="utf-8")
        self.assertTrue(any("always private" in e for e in self.errors(self.pub)))


# ----------------------------------------------------------------------------- third review

FAKE_KAGGLE_KEY = "5f3c" + "0123456789abcdef0123456789ab"
FAKE_WANDB_HEX = "a1b2" * 10

# An invented competition task whose statement runs past 3,000 squashed characters, with a base
# commit whose short form is c4f2a1b (review 3 scenario S7).
LONG_SENTS = ["When the gadget registry is reloaded twice in one process the second reload drops every plugin "
              "that was registered through the entry point hook.",
              "Later calls to get_gadget then raise LookupError although the plugin is installed and importable."]
LONG_TAIL = "Finally the cache invalidation in reload_all forgets the weak references held by the hook table."
LONG_STATEMENT = (" ".join(LONG_SENTS) + " " + " ".join(
    f"Step {i}: the loader walks the namespace package number {i} and records its spec." for i in range(60))
    + " " + LONG_TAIL)
LONG_TASK = {"instance_id": "acme__gadget-123", "repo": "acme/gadget", "base_commit": "c4f2a1b9" + "d" * 32,
             "problem_statement": LONG_STATEMENT, "patch": "", "test_patch": ""}


class ThirdReviewTest(Base):
    """One regression test per finding of the third review (finding 1, R3-2 to R3-13), built
    from the reviewer's scenarios S1 to S12."""

    def add_long_task(self):
        with open(self.comp, "a", encoding="utf-8") as f:
            f.write(json.dumps(LONG_TASK) + "\n")

    def approval(self, pub, owner="tester"):
        return {"owner": owner, "sha256": pack.sha256_file(pub / "SHA256SUMS"), "approved_utc": "2026-12-03T12:00:00Z"}

    def test_r3_01_publish_needs_the_curators_approval_list(self):
        """S1 and G1: a forged local approval file published anything. Now only the curator's
        public approval list counts, matched on owner and the exact public/SHA256SUMS."""
        pub = self.clean_public()
        out = self.tmp / "out"
        with self.assertRaises(SystemExit):  # an approval file is no input at all any more
            pack.main(["publish", "--out", str(out), "--yes", "--curator-ok", str(self.tmp / "ok.json")])
        good = self.approval(pub)
        cases = {"list cannot be downloaded": None, "empty list": [], "other owner": [dict(good, owner="bob")],
                 "other public folder": [dict(good, sha256="0" * 64)]}
        for name, approvals in cases.items():
            with FakeKaggle(exists=False, approvals=approvals) as fk, self.assertRaises(SystemExit):
                pack.publish(out, True)
            self.assertEqual(fk.uploads(), [], name)
        with FakeKaggle(exists=False, approvals=[good], username="bob") as fk, self.assertRaises(SystemExit):
            pack.publish(out, True)
        self.assertEqual(fk.uploads(), [])
        (pub / "extra.txt").write_text("new", encoding="utf-8")  # changed after the build
        with FakeKaggle(exists=False, approvals=[good]) as fk, self.assertRaises(SystemExit):
            pack.publish(out, True)
        self.assertEqual(fk.calls, [])
        (pub / "extra.txt").unlink()
        with FakeKaggle(exists=False, approvals=[good]) as fk:
            pack.publish(out, False)  # a dry run touches nothing
        self.assertEqual(fk.calls, [])
        with FakeKaggle(exists=False, approvals=[dict(good, owner="TESTER")], username="tester") as fk:
            pack.publish(out, True)
        ups = fk.uploads()
        self.assertEqual(len(ups), 1)
        self.assertIn("--public", ups[0])
        self.assertEqual(Path(ups[0][ups[0].index("-p") + 1]), pub)
        self.assertEqual(pack.APPROVALS_DATASET, "jasonkrijgsman/gemma4-agent-community-approvals")
        source = (ROOT / "pack.py").read_text(encoding="utf-8")
        self.assertNotIn("--public", source.split("def upload(")[1].split("def fetch_approvals(")[0])
        self.assertNotIn("curator_ok", source)

    def test_r3_01_collect_keeps_one_checked_entry_per_owner(self):
        pub = self.clean_public()
        approvals = self.tmp / "approvals" / "approvals.json"
        collect.approve_public("tester", approvals, bucket=pub)
        collect.approve_public("tester", approvals, bucket=pub)
        entries = json.loads(approvals.read_text(encoding="utf-8"))
        self.assertEqual(entries, [dict(self.approval(pub), approved_utc=entries[0]["approved_utc"])])
        self.assertEqual(collect.approval_list_problems(entries), [])
        with self.assertRaises(SystemExit):
            collect.approve_public("someone", approvals, bucket=pub)  # contribution.json names tester
        collect.approve_public("tester", approvals, revoke=True)
        self.assertEqual(json.loads(approvals.read_text(encoding="utf-8")), [])
        for bad in ({"owner": "x", "sha256": "z"}, {"owner": "../x", "sha256": "0" * 64, "approved_utc": "2026-12-03T12:00Z"}):
            self.assertTrue(collect.approval_list_problems([bad]), bad)

    def test_r3_02_competition_ids_in_file_names_and_checksums(self):
        """S12: per-task hint files named after competition tasks went public."""
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")}])
        pkg = self.work / "r"
        (pkg / "agent.yaml").write_text("name: hints\nmodel: gemma-4-31b\n", encoding="utf-8")
        (pkg / "prompts" / "hints").mkdir(parents=True)
        for tid in ("demo_1", "acme__demo-2"):
            (pkg / "prompts" / "hints" / f"{tid}.md").write_text("HINT: read the queue first.\n", encoding="utf-8")
        self.build()
        self.assertEqual(self.ids(self.pub), {"widget_7"})
        self.assertNotIn("HINT", self.bucket_text(self.pub))
        self.assertFalse(any("demo" in f for f in self.files(self.pub)))
        self.assertTrue(any(f.endswith("hints/demo_1.md") for f in self.files(self.priv)))
        (self.pub / "packages" / "zz" / "prompts").mkdir(parents=True)
        (self.pub / "packages" / "zz" / "prompts" / "demo_1.md").write_text("plain\n", encoding="utf-8")
        with open(self.pub / "SHA256SUMS", "a", encoding="utf-8") as f:
            f.write("0" * 64 + "  notes-on-acme__demo-1.txt\n")
        errors = self.errors(self.pub)
        self.assertTrue(any("file name packages/zz/prompts/demo_1.md" in e for e in errors), errors)
        self.assertTrue(any(e.endswith("in SHA256SUMS") for e in errors), errors)

    def test_r3_03_task_rows_and_sets_name_their_models(self):
        """S2: task rows written by GPT or Claude, and a how_built naming GPT-5, went public."""
        td = self.work / "mytasks"
        td.mkdir()

        def row(i, **extra):
            r = {"instance_id": f"widget_{i}", "repo": "own/widget", "base_commit": "b" * 40,
                 "problem_statement": f"The widget parser drops the trailing field after a quoted comma ({i}x).",
                 "patch": "--- a\n+++ b\n"}
            r.update(extra)
            return json.dumps(r)
        lines = [row(1), row(2, statement_model="gpt-5"), row(3, model="claude-sonnet-4-5"),
                 row(4, generated_by="Claude Sonnet 4.5 via the Anthropic API"),
                 row(5, problem_statement="Rewritten by GPT-4o from the diff: the parser fails.")]
        (td / "tasks.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.build()
        public = [ln for f in self.pub.glob("tasks/*/tasks.jsonl") for ln in f.read_text(encoding="utf-8").splitlines()]
        private = [ln for f in self.priv.glob("tasks/*/tasks.jsonl") for ln in f.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(public, [lines[0]])
        self.assertEqual(sorted(private), sorted(lines[1:]))
        for author, is_public in ((None, False), ("gpt-5", False), ("my-house-model", False), ("human", True),
                                  ("qwen3-coder-480b", True)):
            self.build(lambda p, a=author: [t.update({"statement_author": a}) for t in p["task_sets"]])
            self.assertEqual(bool(list(self.pub.glob("tasks/*/tasks.jsonl"))), is_public, author)
        self.build(lambda p: [t.update({"how_built": "Issue texts written by GPT-5 (openai/gpt-5)."})
                              for t in p["task_sets"]])
        self.assertFalse(list(self.pub.glob("tasks/*")))
        # check() reads the rows and task_set.json.
        self.build()
        tf = next(self.pub.glob("tasks/*/tasks.jsonl"))
        with open(tf, "a", encoding="utf-8") as f:
            f.write(lines[2] + "\n")
        meta = json.loads((tf.parent / "task_set.json").read_text(encoding="utf-8"))
        meta.pop("statement_author")
        (tf.parent / "task_set.json").write_text(json.dumps(meta), encoding="utf-8")
        errors = self.errors(self.pub)
        self.assertTrue(any("claude-sonnet-4-5" in e for e in errors), errors)
        self.assertTrue(any("statement_author not set" in e for e in errors), errors)

    def test_r3_04_restricted_output_outside_model_keys(self):
        """S4: a sub-agent's GPT output in an observation, a Claude planner in a log, a GPT judge
        in a test output and Claude few-shot examples in a package went public."""
        out = self.work / "r" / "out"
        obs = doc("gemma-4-31b", "calling the reviewer")
        obs["steps"].append({"step_id": 9, "source": "agent", "model_name": "gemma-4-31b", "message": "",
                             "observation": {"results": [{"content": json.dumps(
                                 {"sub_agent": "reviewer", "model": "openai/gpt-5", "output": "REVIEW BY GPT"})}]}})
        results(out, [{"iid": "widget_1", "trace": obs}, {"iid": "widget_2", "trace": doc("gemma-4-31b", "b")},
                      {"iid": "widget_3", "trace": doc("gemma-4-31b", "c")},
                      {"iid": "widget_4", "trace": doc("gemma-4-31b", "d")}])
        (out / "logs").mkdir()
        (out / "logs" / "widget_2.log").write_text("INFO planner model=claude-sonnet-4-5\nPLANNER OUTPUT\n",
                                                   encoding="utf-8")
        (out / "test_outputs").mkdir()
        (out / "test_outputs" / "widget_3.log").write_text("judge: gpt-4o says PASS\n", encoding="utf-8")
        pkg = self.work / "pkg2"
        (pkg / "prompts").mkdir(parents=True)
        (pkg / "agent.yaml").write_text("name: b\nmodel: openai/gpt-5\n", encoding="utf-8")
        (pkg / "prompts" / "examples.md").write_text(
            '{"model_name": "claude-sonnet-4-5", "message": "EXAMPLE FROM CLAUDE"}\n', encoding="utf-8")
        self.build()
        self.assertEqual(self.ids(self.pub), {"widget_4"})
        text = self.bucket_text(self.pub)
        for leak in ("REVIEW BY GPT", "PLANNER OUTPUT", "gpt-4o", "EXAMPLE FROM CLAUDE", "openai/gpt-5"):
            self.assertNotIn(leak, text)
        self.assertTrue(any(f.endswith("prompts/examples.md") for f in self.files(self.priv)))
        trace_file = next(self.pub.glob("runs/*/traces/*.json"))
        d = json.loads(trace_file.read_text(encoding="utf-8"))
        d["steps"][1]["message"] = "The judge (gemini-2.5-pro) says the patch is fine."
        trace_file.write_text(json.dumps(d), encoding="utf-8")
        self.assertTrue(any("gemini-2.5-pro" in e for e in self.errors(self.pub)))

    def test_r3_05_secret_assignment_forms(self):
        """S3: os.environ["KAGGLE_KEY"] = "..." in a package went public unredacted."""
        hf = "hf_" + "live_ABCdef123456"
        forms = [f'os.environ["KAGGLE_KEY"] = "{FAKE_KAGGLE_KEY}"', f"os.environ['WANDB_API_KEY'] = '{FAKE_WANDB_HEX}'",
                 f'os.environ.setdefault("HF_TOKEN", "{hf}")', f'config["api_key"] = "{FAKE_PASS}9z"',
                 f'secrets.setdefault("db_password", "{FAKE_PASS}")']
        for text in forms:
            self.assertTrue(pack.find_secrets(text), text)
            for form in (text, json.dumps({"x": text})):
                cleaned = pack.Scrubber().text(form)
                self.assertEqual(pack.find_secrets(cleaned), [], cleaned)
        for fine in ('os.environ["KAGGLE_KEY"]', 'key = os.environ.get("HF_TOKEN", "")',
                     'kwargs.get("max_tokens", "4096")'):
            self.assertEqual(pack.find_secrets(fine), [], fine)
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")}])
        (self.work / "r" / "agent.yaml").write_text("name: a\nmodel: gemma-4-31b\n", encoding="utf-8")
        (self.work / "r" / "configs").mkdir()
        (self.work / "r" / "configs" / "setup.py").write_text("import os\n" + "\n".join(forms) + "\n",
                                                              encoding="utf-8")
        self.build()
        self.assertTrue(any(f.endswith("configs/setup.py") for f in self.files(self.pub)))
        for bucket in (self.pub, self.priv):
            text = self.bucket_text(bucket)
            for secret in (FAKE_KAGGLE_KEY, FAKE_WANDB_HEX, hf, FAKE_PASS):
                self.assertNotIn(secret, text)

    def test_r3_06_accepted_patches_are_still_searched(self):
        """S6: accept_patch_hits made check() skip every rule, so a key in a patch went public."""
        secret_patch = '--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+OPENAI_API_KEY = "' + FAKE_OPENAI + '"\n'
        personal_patch = "--- a/y.py\n+++ b/y.py\n@@ -1 +1 @@\n-a\n+DATA = '/home/alice/data'\n"
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "a"), "patch": secret_patch},
                                          {"iid": "widget_8", "trace": doc("gemma-4-31b", "b"), "patch": personal_patch}])
        self.build(fail=True)
        review = json.loads((self.tmp / "out" / "REVIEW-patch-hits.json").read_text(encoding="utf-8"))
        aids = [h["attempt_id"] for h in review]
        self.assertEqual(len(aids), 2)
        self.build(lambda p: p.update({"accept_patch_hits": aids}))
        self.assertEqual(self.ids(self.pub), {"widget_8"})
        self.assertEqual(self.ids(self.priv), {"widget_7"})
        self.assertNotIn(FAKE_OPENAI, self.bucket_text(self.pub))
        errors, warns = pack.check(self.pub, quiet=True)
        self.assertEqual(errors, [])
        self.assertTrue(any("personal detail" in w for w in warns), warns)
        next(self.pub.glob("runs/*/patches/*.patch")).write_text(secret_patch, encoding="utf-8")
        self.assertTrue(any("accepted patch" in e and "secret" in e for e in self.errors(self.pub)))

    def test_r3_07_links_are_never_followed(self):
        """S9c: a log linked to ~/.bash_history went public."""
        out = self.work / "r" / "out"
        results(out, [{"iid": "widget_7", "trace": doc("gemma-4-31b", "a")}])
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / ".bash_history").write_text("mysql -u alice -p" + FAKE_PASS + " prod\n", encoding="utf-8")
        results(outside / "run", [{"iid": "widget_9", "trace": doc("gemma-4-31b", "LINKED RUN")}])
        (out / "logs").mkdir()
        try:
            os.symlink(str(outside / ".bash_history"), str(out / "logs" / "widget_7.log"))
            os.symlink(str(outside / "run"), str(self.work / "linked-run"), target_is_directory=True)
            os.symlink(str(outside / ".bash_history"), str(self.work / "r" / "notes.jsonl"))
        except (OSError, NotImplementedError):
            self.skipTest("this account cannot create links")
        self.assertTrue(pack.is_link(out / "logs" / "widget_7.log"))
        self.build()
        self.assertEqual(self.ids(self.pub), {"widget_7"})
        self.assertNotIn("widget_9", self.ids(self.priv))
        for bucket in (self.pub, self.priv):
            text = self.bucket_text(bucket)
            self.assertNotIn(FAKE_PASS, text)
            self.assertNotIn("LINKED RUN", text)
        self.assertFalse(any("logs" in f for f in self.files(self.pub)))
        os.symlink(str(outside / ".bash_history"), str(self.pub / "uploads.csv"))
        self.assertTrue(any("link in the bucket" in e for e in self.errors(self.pub)))

    def test_r3_08_personal_data_forms(self):
        """S5: ssh targets, Git Bash and fish prompts, user@IP, drive-root and volume names,
        share hosts, percent-encoded e-mail and tunnel host names went public."""
        log = ("$ ssh alice@gpubox7 nvidia-smi\n"
               "alice@DESKTOP-7Q2M MINGW64 ~/gemma (main)\n$ python run.py\n"
               "alice@gpubox7 ~/gemma> python run.py\n"
               "writing D:\\Alice Smith\\gemma\\runs\\out.json\n"
               "reading /Volumes/Alice Smith SSD/runs/x.json\n"
               "share \\\\ALICE-PC\\runs\\x\n"
               "contact alice.smith%40gmail.com\n"
               "ssh -p 2222 alice@34.120.5.6\n"
               "connected to alice@10.0.0.7\n"
               "hosted at https://34-120-5-6.ngrok-free.app/v1 and ec2-34-120-5-6.compute-1.amazonaws.com\n"
               "C:\\Users\\Alice Smith\\gemma\\x.json\n"
               "bob@corp-mail.com\n34.120.5.7 answered\n")
        for text in (log, json.dumps({"obs": log})):
            out = pack.Scrubber().text(text)
            for leak in ("alice", "Alice", "Smith", "gpubox7", "DESKTOP-7Q2M", "ALICE-PC", "34-120-5-6", "34.120.5",
                         "10.0.0.7", "corp-mail"):
                self.assertNotIn(leak, out, text[:30])
            self.assertEqual(pack.find_personal(out), [], out)
            self.assertGreaterEqual(len(pack.find_personal(text)), 12)
            if text.startswith("{"):
                json.loads(out)  # escapes stay valid: "\nalice@..." never loses its "\n"
        for fine in ("git clone git@github.com:org/repo.git", "npm install lodash@4.17.21", "pip install pkg@latest",
                     json.dumps("\\alpha\\beta"), "D:\\Program Files\\Python\\python.exe", "/Volumes/volume/x"):
            self.assertEqual(pack.find_personal(fine), [], fine)
        out = self.work / "r" / "out"
        results(out, [{"iid": "widget_7", "trace": doc("gemma-4-31b", log)}])
        (out / "logs").mkdir()
        (out / "logs" / "widget_7.log").write_text(log, encoding="utf-8")
        self.build()
        self.assertEqual(self.ids(self.pub), {"widget_7"})
        text = self.bucket_text(self.pub)
        for leak in ("alice", "Alice", "gpubox7", "ALICE-PC", "34-120-5-6"):
            self.assertNotIn(leak, text)

    def test_r3_09_competition_text_forms(self):
        """S7: a statement's tail past 3,000 characters, a URL-encoded statement, "widget PR 123"
        and a short commit id went public."""
        import urllib.parse
        self.add_long_task()
        self.assertGreater(len(pack.squash(LONG_STATEMENT)[0]), 3000)
        pack.load_competition_tasks(self.comp)
        self.assertTrue(pack.has_competition_statement("quote: " + LONG_TAIL))
        self.assertTrue(pack.has_competition_statement("search ?q=" + urllib.parse.quote(LONG_SENTS[0])))
        self.assertTrue(pack.has_competition_statement("q=" + urllib.parse.quote_plus(LONG_SENTS[0])))
        for text in ("Fixed gadget PR 123 last week", "same as gadget pull request #123", "see gadget issue 123",
                     "HEAD is now at c4f2a1b Merge the reload fix", "github.com%2Facme%2Fgadget%2Fpull%2F123"):
            self.assertTrue(pack.free_text_competition_id(text), text)
        for text in ("error on line 123 of gadget.py", "python 3.11 and numpy 1.26", "HEAD is now at 1234567",
                     "commit deadbee", "gadget PR 124"):
            self.assertFalse(pack.free_text_competition_id(text), text)
        logs = {"widget_1": f"note: {LONG_SENTS[1]}\n", "widget_2": f"quote: {LONG_TAIL}\n",
                "widget_3": "search https://github.com/search?q=" + urllib.parse.quote(LONG_SENTS[0]) + "\n",
                "widget_4": "Fixed gadget PR 123, same as gadget pull request #123.\n",
                "widget_5": "HEAD is now at c4f2a1b Merge the reload fix\n", "widget_6": "plain log\n"}
        out = self.work / "r" / "out"
        results(out, [{"iid": i, "trace": doc("gemma-4-31b", "x")} for i in logs])
        (out / "logs").mkdir()
        for iid, text in logs.items():
            (out / "logs" / f"{iid}.log").write_text(text, encoding="utf-8")
        self.build()
        self.assertEqual(self.ids(self.pub), {"widget_6"})
        text = self.bucket_text(self.pub)
        for leak in ("get_gadget", "reload_all", "%20the%20gadget", "PR 123", "c4f2a1b"):
            self.assertNotIn(leak, text)

    def test_r3_10_nothing_is_dropped_silently(self):
        """S8: own rows on a competition base commit, renamed and gzipped traces,
        test_outputs/*.txt and run-level files vanished from both buckets."""
        self.add_long_task()
        td = self.work / "mytasks"
        td.mkdir()
        own = [{"instance_id": f"thing_{i}", "repo": "acme/gadget", "base_commit": LONG_TASK["base_commit"],
                "problem_statement": f"Synthetic bug {i}: the counter in tally() is off by one for empty lists.",
                "patch": "--- a\n+++ b\n"} for i in range(3)]
        (td / "tasks.jsonl").write_text("".join(json.dumps(r) + "\n" for r in own), encoding="utf-8")
        rd = self.work / "res" / "run_1"
        results(rd, [{"iid": "widget_7"}, {"iid": "widget_8"}])
        (rd / "traces" / "widget_7.json").write_text(json.dumps(doc("gemma-4-31b", "RENAMED TRACE BODY")),
                                                     encoding="utf-8")
        (rd / "traces" / "trace_widget_8.json.gz").write_bytes(b"\x1f\x8bfake-gzip")
        (rd / "test_outputs").mkdir()
        (rd / "test_outputs" / "widget_7.txt").write_text("TEST OUTPUT TXT", encoding="utf-8")
        (rd / "run_config.yaml").write_text("RUN CONFIG BODY\n", encoding="utf-8")
        plan = pack.scan([str(self.work)], self.tmp / "p.json", competition_tasks=str(self.comp))
        ts = next(t for t in plan["task_sets"] if t["rows"] == 3)
        self.assertEqual((ts["include"], ts["competition_rows"], ts["competition_base_rows"]), (True, 0, 3))
        self.build(lambda p: p["runs"][0].update({"model": "gemma-4-31b"}))
        priv_text = self.bucket_text(self.priv)
        for kept in ("thing_0", "RENAMED TRACE BODY", "TEST OUTPUT TXT", "RUN CONFIG BODY"):
            self.assertIn(kept, priv_text)
        self.assertTrue(any(f.endswith("traces/trace_widget_8.json.gz") for f in self.files(self.priv)))
        self.assertNotIn("thing_0", self.bucket_text(self.pub))
        summary = (self.tmp / "out" / "SUMMARY.md").read_text(encoding="utf-8")
        self.assertIn("shares a competition base commit", summary)
        self.assertIn("does not recognise kept private", summary)
        self.assertEqual(self.errors(self.priv), [])

    def test_r3_11_upload_refuses_a_dataset_that_is_no_longer_private(self):
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")}])
        self.build()
        for private in (False, None):
            with FakeKaggle(exists=True, private=private) as fk, self.assertRaises(SystemExit) as cm:
                pack.upload(self.tmp / "out", yes=True)
            self.assertEqual(fk.uploads(), [], private)
            self.assertIn("private", str(cm.exception))
        with FakeKaggle(exists=True, private=True) as fk:
            pack.upload(self.tmp / "out", yes=True)
        self.assertEqual([c[1:3] for c in fk.uploads()], [["datasets", "version"]])
        self.assertTrue(any(c[1:3] == ["datasets", "metadata"] for c in fk.calls))

    def test_r3_12_robustness(self):
        """S9a and R3-12: an unreadable task_results.jsonl crashed the scan, huge files were read
        whole, and build --force deleted any folder it was pointed at."""
        out = self.work / "r" / "out"
        results(out, [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")}])
        real = pack.iter_jsonl

        def unreadable(path):
            if Path(path).name == "task_results.jsonl":
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)
        pack.iter_jsonl = unreadable
        try:
            plan = self.build()
        finally:
            pack.iter_jsonl = real
        self.assertEqual(plan["runs"][0]["attempts"], 1)
        self.assertIn("cannot be read", (self.tmp / "out" / "SUMMARY.md").read_text(encoding="utf-8"))
        # build --force replaces only a contribution folder.
        precious = self.tmp / "precious"
        precious.mkdir()
        (precious / "thesis.tex").write_text("years of work\n", encoding="utf-8")
        plan_path = self.tmp / "plan.json"
        with self.assertRaises(SystemExit) as cm:
            pack.build(plan_path, precious, force=True)
        self.assertIn("does not look like a contribution folder", str(cm.exception))
        self.assertTrue((precious / "thesis.tex").exists())
        pack.build(plan_path, self.tmp / "out", force=True)  # an earlier build: replaced
        (self.tmp / "empty").mkdir()
        pack.build(plan_path, self.tmp / "empty", force=True)
        # Copies stream: a long log, cut in pieces, is cleaned like a short one.
        pack.CHUNK_CHARS = 1000
        lines = [f"line {i} token {FAKE_GITHUB} home /home/alice/x\n" for i in range(300)]
        one_line = json.dumps({"obs": "".join(lines)})
        for name, text in (("lines.log", "".join(lines)), ("one-line.json", one_line)):
            src, dst = self.tmp / name, self.tmp / ("clean-" + name)
            src.write_text(text, encoding="utf-8")
            pack.Scrubber().copy(src, dst)
            cleaned = dst.read_text(encoding="utf-8")
            self.assertEqual(cleaned, pack.Scrubber().text(text))
            self.assertNotIn(FAKE_GITHUB, cleaned)
            self.assertNotIn("alice", cleaned)
        # A trace too large to parse is never read whole; its attempt stays private.
        pack.CHUNK_CHARS = self.chunk[0]
        old = pack.TRACE_READ_MAX
        pack.TRACE_READ_MAX = 10
        try:
            self.build()
        finally:
            pack.TRACE_READ_MAX = old
        self.assertEqual(self.ids(self.priv), {"widget_7"})

    def test_r3_13_aliases_never_launder_vendor_deployments(self):
        """S11: model_aliases {"prod-chat": gemma} made Azure deployment output count as Gemma."""
        results(self.work / "r" / "out", [{"iid": "widget_7", "trace": doc("azure/prod-chat", "DEPLOYMENT OUTPUT")},
                                          {"iid": "widget_8", "trace": doc("bedrock/my-lora", "BEDROCK OUTPUT")}])
        self.build(lambda p: p.update({"model_aliases": {"prod-chat": "gemma-4-31b-it", "my-lora": "gemma-4-31b-it"}}))
        self.assertEqual(self.ids(self.pub), set())
        kinds = {r["instance_id"]: r["model_kind"] for r in self.rows(self.priv)}
        self.assertEqual(kinds, {"widget_7": "unknown", "widget_8": "unknown"})
        self.assertNotIn("DEPLOYMENT OUTPUT", self.bucket_text(self.pub))
        for bad in ("prod-chat", "azure/x", "my-deployment", "gpt-5", "chat-endpoint", "openrouter/x"):
            self.assertTrue(pack.alias_problem(bad), bad)
        for good in ("localization-a", "main_lora", "openai/localization-a"):
            self.assertIsNone(pack.alias_problem(good), good)
        self.assertIsNone(pack.alias_key("azure/localization-a"))
        self.assertEqual(pack.resolve_models(["hosted_vllm/localization-a", "azure/localization-a"],
                                             {"localization-a": "gemma-4"}), ["gemma-4", "azure/localization-a"])
        # A package that declares the adapter still works, and check() finds it in the bucket.
        pkg = self.work / "sub"
        results(pkg / "results" / "out", [{"iid": "widget_9", "trace": doc("openai/localization-a", "lora")}])
        (pkg / "agent.yaml").write_text("name: root\nmodel: gemma-4-31b\nadapter: localization-a\n", encoding="utf-8")
        self.build()
        self.assertEqual(self.ids(self.pub), {"widget_9"})
        self.assertEqual(self.errors(self.pub), [])
        # Without the package in the bucket, check() refuses the alias run.json claims.
        shutil.rmtree(next(self.pub.glob("packages/*")))
        self.assertTrue(any("localization-a" in e for e in self.errors(self.pub)))

    def test_guide_describes_the_new_flow(self):
        guide = (ROOT / "CONTRIBUTE.md").read_text(encoding="utf-8")
        flat = " ".join(guide.split())
        for want in ("model_aliases", "Out-File -Encoding utf8", "upload --yes", "publish --yes",
                     "jasonkrijgsman", "statement_author", pack.APPROVALS_DATASET):
            self.assertIn(want, flat)
        self.assertNotIn("curator-ok", flat)
        self.assertFalse(any(ch in guide for ch in ("\u2014", "\u2013")))


class NoTaskListTest(Base):
    """pack.py stores no competition keys (privacy review, 3 Dec 2026). They come only from the
    competition's own tasks.jsonl at run time. Without it nothing goes public (fail closed)."""

    def build_without_list(self):
        results(self.work / "clean" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")}])
        tasks = self.work / "mytasks" / "tasks.jsonl"
        tasks.parent.mkdir(parents=True)
        tasks.write_text(json.dumps({"instance_id": "widget_7", "repo": "acme/widget", "base_commit": "b" * 40,
                                     "patch": "", "test_patch": "", "problem_statement": "Widget breaks"}) + "\n",
                         encoding="utf-8")
        plan_path = self.tmp / "plan.json"
        pack.reset_competition_extras()
        plan = pack.scan([str(self.work)], plan_path)
        self.assertIsNone(plan["competition_tasks_file"])
        plan["contributor"].update({"kaggle_username": "tester", "credit_name": "Tester"})
        for t in plan["task_sets"]:
            t.update({"source": "made up", "licence": "MIT", "statement_author": "human"})
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        pack.build(plan_path, self.tmp / "out", force=True)
        return plan

    def test_key_block_is_empty(self):
        source = (ROOT / "pack.py").read_text(encoding="utf-8")
        start, end = source.index("# BEGIN COMPETITION KEYS"), source.index("# END COMPETITION KEYS")
        block = source[start:end]
        self.assertNotRegex(block, r"[0-9a-fA-F]{16}")
        self.assertNotRegex(block, r"\d{5,}")  # no crc32 filter values either
        for name in ("COMPETITION_KEYS", "IDENTITY_FILTER", "STATEMENT_PREFIXES", "STATEMENT_KEYS",
                     "STATEMENT_LENGTHS"):
            self.assertIn(f"{name} = frozenset()", block)
            self.assertEqual(getattr(pack, name), frozenset())
        self.assertEqual(source.count("# BEGIN COMPETITION KEYS"), 1)
        # No quoted 16-hex literal anywhere in pack.py.
        self.assertNotRegex(source, r"[\"'][0-9a-f]{16}[\"']")

    def test_nothing_recognised_without_the_list(self):
        pack.reset_competition_extras()
        self.assertFalse(pack.competition_keys_loaded())
        self.assertFalse(pack.is_competition_task("demo_1", "acme/demo", "a" * 40))
        self.assertEqual(pack.text_competition_hit("anything at all"), pack.NO_TASK_LIST)
        pack.load_competition_tasks(self.comp)
        self.assertTrue(pack.competition_keys_loaded())
        self.assertTrue(pack.is_competition_task("demo_1", "acme/demo", "a" * 40))
        self.assertIsNone(pack.text_competition_hit("anything at all"))

    def test_build_without_the_list_keeps_everything_private(self):
        self.build_without_list()
        out = self.tmp / "out"
        self.assertFalse(self.pub.exists())
        self.assertEqual(self.ids(self.priv), {"widget_7"})
        self.assertTrue((self.priv / "tasks").is_dir())
        self.assertTrue((out / pack.PASS_MARKER).is_file())  # a private-only build passes
        summary = (out / "SUMMARY.md").read_text(encoding="utf-8")
        self.assertIn("competition task list was not given", summary)
        self.assertIn(pack.COMPETITION_TASKS_ENV, summary)
        rec = json.loads((self.priv / "contribution.json").read_text(encoding="utf-8"))
        self.assertIn(pack.NO_TASK_LIST, rec["private_reasons"])
        self.assertEqual(pack.verify_build(out), [])

    def test_same_contribution_with_the_list_goes_public(self):
        results(self.work / "clean" / "out", [{"iid": "widget_7", "trace": doc("gemma-4-31b", "ok")}])
        self.build()  # with --competition-tasks
        self.assertEqual(self.ids(self.pub), {"widget_7"})
        self.assertNotIn("competition task list was not given",
                         (self.tmp / "out" / "SUMMARY.md").read_text(encoding="utf-8"))

    def test_check_refuses_a_public_bucket_without_the_list(self):
        pub = self.clean_public()
        pack.reset_competition_extras()
        errors = pack.check(pub, quiet=True)[0]
        self.assertEqual(errors, [pack.NO_TASK_LIST_CHECK])  # one error, no per-file repeats
        self.assertIn("cannot verify without the competition task list", errors[0])
        self.assertEqual(self.errors(pub), [])  # loads the list again
        # The private bucket does not need the list.
        pack.reset_competition_extras()
        if self.priv.exists():
            self.assertNotIn(pack.NO_TASK_LIST_CHECK, pack.check(self.priv, quiet=True)[0])

    def test_environment_variable_loads_the_list_on_import(self):
        code = ("import pack; print(pack.competition_keys_loaded(), "
                "pack.is_competition_task('demo_1', 'acme/demo', 'a' * 40), "
                "pack.text_competition_hit('see runs/trace_demo_1.json for details'))")
        env = dict(os.environ, **{pack.COMPETITION_TASKS_ENV: str(self.comp)})

        def run():
            return subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env, capture_output=True,
                                  text=True, timeout=120)
        done = run()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.split()[:2], ["True", "True"])
        self.assertIn("competition task id", done.stdout)
        env.pop(pack.COMPETITION_TASKS_ENV)  # not set: nothing loaded
        done = run()
        self.assertEqual(done.stdout.split()[:2], ["False", "False"])
        # A missing file: a warning, nothing loaded, so everything stays private.
        env[pack.COMPETITION_TASKS_ENV] = str(self.tmp / "missing.jsonl")
        done = run()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.split()[:2], ["False", "False"])
        self.assertIn(pack.COMPETITION_TASKS_ENV, done.stderr)

    def test_environment_variable_in_process(self):
        saved = os.environ.get(pack.COMPETITION_TASKS_ENV)
        try:
            os.environ[pack.COMPETITION_TASKS_ENV] = str(self.comp)
            pack.reset_competition_extras()
            self.assertEqual(pack.load_env_competition_tasks(), 2)
            self.assertTrue(pack.is_competition_task("demo_2", "acme/demo", "c" * 40))
            self.assertTrue(pack.has_competition_statement("quote: " + STATEMENT_SHORT))
            os.environ.pop(pack.COMPETITION_TASKS_ENV)
            pack.reset_competition_extras()
            self.assertEqual(pack.load_env_competition_tasks(), 0)
            self.assertFalse(pack.competition_keys_loaded())
        finally:
            if saved is None:
                os.environ.pop(pack.COMPETITION_TASKS_ENV, None)
            else:
                os.environ[pack.COMPETITION_TASKS_ENV] = saved

    def test_key_tool_writes_nothing_and_prints_counts_only(self):
        source = (ROOT / "tools" / "make_competition_keys.py").read_text(encoding="utf-8")
        self.assertNotIn("write_text", source)
        self.assertNotRegex(source, r"open\([^)]*[\"']w")
        own = self.tmp / "own.jsonl"
        own.write_text(json.dumps({"instance_id": "widget_7", "repo": "acme/widget", "base_commit": "b" * 40,
                                   "problem_statement": "Widget breaks on Tuesdays"}) + "\n", encoding="utf-8")
        done = subprocess.run([sys.executable, str(ROOT / "tools" / "make_competition_keys.py"), str(self.comp),
                               "--other", str(own)], cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("2 tasks", done.stdout)
        self.assertIn("recognised by identity: 2 of 2", done.stdout)
        self.assertIn("1 rows: 0 flagged", done.stdout)
        for secret in ("demo_1", "acme/demo", "a" * 12, "frobnicator"):
            self.assertNotIn(secret, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
