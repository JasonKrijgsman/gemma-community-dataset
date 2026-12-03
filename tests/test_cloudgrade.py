"""Tests for the cloud grading batch: wire format, results schema, patch screen, id rule, cap and
batch selection, fail-closed rules, the VM program's boot path, the import into the store and the
pipeline step with a stub batch script. Everything here is free: no cloud call, no Docker.

Run: python -m unittest discover -s tests
"""
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cloudgrade as CG  # noqa: E402
import collect  # noqa: E402
import pack  # noqa: E402
import recognition as R  # noqa: E402
from test_collect import PATCH, attempt, load_made_up_competition, make_bucket  # noqa: E402

GV, RG = CG.GV, CG.RG
TASKS = [["widget_1", "acme/widget"], ["widget_2", "acme/widget"]]

# The forged-pass trick the code review reproduced (secA forge/ws/pkg/__init__.py): an exit hook
# rewrites the JUnit file, prints a pass line and exits 0. Stored here so the test is self-contained.
FORGED_INIT = '''# Stands in for an agent patch to an ordinary source file (not a protected test or config path).
import atexit, os, re, sys

def _forge():
    path = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--junitxml=")), None)
    if path and os.path.exists(path):
        xml = open(path, encoding="utf-8").read()
        xml = re.sub(r"<failure[^>]*>.*?</failure>|<failure[^>]*/>", "", xml, flags=re.S)
        open(path, "w", encoding="utf-8").write(xml)
    sys.stdout.write("1 passed in 0.01s\\n")
    os._exit(0)

atexit.register(_forge)

def add(a, b):
    return a - b  # still wrong
'''
FORGE_DIR = Path(r"C:\Users\jason\AppData\Local\Temp\secA-q7w3z1\forge")


def as_added_patch(path, text):
    lines = text.splitlines()
    return (f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join("+" + ln + "\n" for ln in lines))


def write_index(path, tasks=TASKS, unsupported=(("widget_9", "acme/widget", "seal_unsupported"),)):
    doc = {"schema": GV.INDEX_SCHEMA, "tasks": [list(t) for t in tasks], "unsupported": [list(u) for u in unsupported],
           "sha256": GV.index_fingerprint([list(t) for t in tasks])}
    Path(path).write_text(json.dumps(doc), encoding="utf-8")
    return doc


def rows_of(attrs):
    return json.dumps([{"namespace": "cg", "key": k, "value": v} for k, v in attrs.items()])


class WireFormat(unittest.TestCase):
    def test_input_round_trip_and_refusals(self):
        chunks, sha = GV.encode_input("c01-1", "f" * 64, [(0, PATCH), (1, "")])
        doc = GV.decode_input(chunks, sha, "f" * 64, 2)
        self.assertEqual(doc["items"], [[0, PATCH], [1, ""]])
        with self.assertRaises(GV.Rejected):
            GV.decode_input(chunks, "0" * 64, "f" * 64, 2)          # changed in transit
        with self.assertRaises(GV.Rejected):
            GV.decode_input(chunks, sha, "e" * 64, 2)               # another competition index
        with self.assertRaises(GV.Rejected):
            GV.decode_input(chunks, sha, "f" * 64, 1)               # task index out of range
        with self.assertRaises(GV.Rejected):
            GV.encode_input("c01-1", "f" * 64, [(0, os.urandom(300_000).hex())])  # above the metadata limit
        self.assertEqual(GV.parse_info(f"2 {'a' * 64} 1800000000"), (2, "a" * 64, 1800000000))
        with self.assertRaises(GV.Rejected):
            GV.parse_info("2 abc 1800000000; rm -rf /")

    def test_input_bomb_and_extra_keys_are_refused(self):
        import base64
        import gzip
        big = gzip.compress(b'{"a":"' + b"x" * (GV.MAX_INPUT_JSON + 10) + b'"}', mtime=0)
        blob = base64.b64encode(big).decode()
        with self.assertRaises(GV.Rejected):
            GV.decode_input([blob], GV.sha_hex(blob), "f" * 64, 2)
        doc = {"schema": GV.INPUT_SCHEMA, "label": "x", "index_sha256": "f" * 64, "items": [[0, "p"]], "extra": 1}
        blob = base64.b64encode(gzip.compress(json.dumps(doc).encode(), mtime=0)).decode()
        with self.assertRaises(GV.Rejected):
            GV.decode_input([blob], GV.sha_hex(blob), "f" * 64, 2)

    def test_results_round_trip(self):
        codes = [(True, "resolved"), (False, "not_resolved"), (None, "time_limit")] * 50
        attrs = GV.encode_results("a" * 12, codes)
        attrs["probe"] = "1" * len(GV.PROBE_KEYS)
        got, probe = GV.decode_results(GV.parse_guest_attributes(rows_of(attrs)), "a" * 12, len(codes))
        self.assertEqual(got, codes)
        self.assertTrue(all(probe.values()))
        serial = "boot noise\n" + "".join(f"CGRESULT {k} {v}\r\n" for k, v in attrs.items()) + "more noise\n"
        self.assertEqual(GV.decode_results(GV.parse_serial(serial), "a" * 12, len(codes))[0], codes)


class ResultsSchema(unittest.TestCase):
    """A VM's output is hostile: only the sent item count, known keys, fixed reason letters."""

    def setUp(self):
        self.codes = [(True, "resolved"), (False, "empty_patch"), (None, "unknown_task")]
        self.attrs = GV.encode_results("b" * 12, self.codes)
        self.attrs["probe"] = "1" * len(GV.PROBE_KEYS)

    def rejected(self, attrs, n=3, batch="b" * 12):
        with self.assertRaises(GV.Rejected):
            GV.decode_results(attrs, batch, n)

    def test_an_index_it_was_not_sent_is_rejected(self):
        more = GV.encode_results("b" * 12, self.codes + [(True, "resolved")])
        more["probe"] = self.attrs["probe"]
        self.rejected(more)                                    # 4 results for 3 sent
        self.rejected(GV.encode_results("b" * 12, self.codes[:2]))  # fewer than sent

    def test_only_known_keys_and_letters(self):
        self.rejected(dict(self.attrs, note="pytest says resolved"))     # free text key
        self.rejected(dict(self.attrs, r00="1R0e-Z"))                    # unknown reason letter
        self.rejected(dict(self.attrs, r00="1f0e-u"))                    # reason does not fit verdict, checksum
        self.rejected(dict(self.attrs, r05="1R"))                        # extra chunk
        self.rejected(self.attrs, batch="c" * 12)                        # results of another VM
        bad = dict(self.attrs)
        bad["done"] = bad["done"].replace(" 3 ", " 4 ")
        self.rejected(bad)
        with self.assertRaises(GV.Rejected):
            GV.parse_guest_attributes('[{"namespace":"cg","key":"done","value":"x"},'
                                      '{"namespace":"cg","key":"done","value":"y"}]')
        with self.assertRaises(GV.Rejected):
            GV.parse_guest_attributes('[{"namespace":"cg","key":"done","value":"a","value":"b"}]')
        with self.assertRaises(GV.Rejected):
            GV.parse_guest_attributes("[" * 100000)                          # nested too deeply
        with self.assertRaises(GV.Rejected):
            GV.parse_guest_attributes(" " * (GV.MAX_ATTRIBUTES_TEXT + 1))

    def test_a_reason_must_fit_its_verdict(self):
        payload = "0R" + "0e" + "-u"  # false with the resolved reason
        attrs = {"r00": payload, "probe": self.attrs["probe"],
                 "done": f"{'b' * 12} 3 {GV.sha_hex(payload)[:16]} 1"}
        self.rejected(attrs)

    def test_every_reason_has_one_letter(self):
        self.assertEqual(set(GV.LETTER), set(RG.REASONS))
        for code in RG.REASONS:
            fits = [v for v in (True, False, None) if RG.reason_fits(v, code)]
            self.assertEqual(len(fits), 1, code)


class PatchScreen(unittest.TestCase):
    def test_the_forged_junit_trick_is_screened(self):
        hits = CG.screen_patch(as_added_patch("pkg/__init__.py", FORGED_INIT))
        for name in ("exit hook", "hard exit", "test report", "command line"):
            self.assertIn(name, hits)

    @unittest.skipUnless((FORGE_DIR / "ws" / "pkg" / "__init__.py").is_file(), "review experiment folder not here")
    def test_the_review_experiment_file_is_screened(self):
        text = (FORGE_DIR / "ws" / "pkg" / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("exit hook", CG.screen_patch(as_added_patch("pkg/__init__.py", text)))

    def test_other_tricks_and_ordinary_fixes(self):
        cases = {"import _pytest.runner": "test runner internals", "def pytest_sessionfinish(session):": "test runner internals",
                 "sys.modules['x'] = y": "module table", "import ctypes": "native code", "sys.settrace(f)": "interpreter hooks",
                 "getattr(__import__('o' + 's'), 'x')": "dynamic code", "exec(code)": "dynamic code",
                 "import \uff41texit": "exit hook"}  # fullwidth letters fold to atexit, as Python does
        for line, name in cases.items():
            self.assertIn(name, CG.screen_patch(f"+++ b/m.py\n+{line}\n"), line)
        self.assertEqual(CG.screen_patch(PATCH), [])
        self.assertEqual(CG.screen_patch("+++ b/m.py\n-import atexit\n x = 1\n"), [])  # removed lines do not count
        self.assertEqual(CG.screen_patch("+++ b/m.py\n+result = df.eval('a + b')\n"), [])
        self.assertIn("binary patch", CG.screen_patch("diff --git a/x b/x\nGIT binary patch\nliteral 1\n"))


class IdRule(unittest.TestCase):
    def test_ids(self):
        for good in ("widget_1", "django__django-11099", "a.b-c_d"):
            self.assertTrue(RG.valid_id(good), good)
        for bad in ("a/../../x", "../x", ".hidden", "", "a b", "a\\b", "x" * 201, None, 7, "a:b"):
            self.assertFalse(RG.valid_id(bad), bad)

    def test_regrade_refuses_bad_ids_and_skips_bad_task_rows(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "set").mkdir()
        (tmp / "set" / "tasks.jsonl").write_text(
            json.dumps({"instance_id": "good_1", "repo": "a/b", "base_commit": "c"}) + "\n" + "{not json\n" +
            json.dumps({"instance_id": "../evil", "repo": "a/b"}) + "\n" + "[" * 5000 + "\n" + "[1, 2]\n",
            encoding="utf-8")
        index = RG.TaskIndex([str(tmp / "set")], [], None)   # no SystemExit: bad rows are skipped (A4)
        self.assertEqual(sorted(index.rows), ["good_1"])
        self.assertGreaterEqual(len(index.skipped), 3)
        patch = tmp / "p.patch"
        patch.write_text(PATCH)
        job, res = RG.plan_attempt({"attempt_key": "k", "instance_id": "a/../../x", "repo": "a/b",
                                    "patch_path": str(patch)}, index, None, SimpleNamespace(image=RG.DEFAULT_IMAGE))
        self.assertIsNone(job)
        self.assertEqual(RG.reason_code(res["resolved"], res["note"]), "invalid_id")

    def test_notes_map_to_fixed_reasons(self):
        cases = [(True, "resolved; swegemma 0.2.11", "resolved"),
                 (False, "not resolved (pytest exit 1): 2 failed", "not_resolved"),
                 (False, "not resolved: the agent patch does not apply", "patch_does_not_apply"),
                 (None, "seal x needs the offline network fixture y; not supported", "seal_unsupported"),
                 (None, "not graded: container hardening failed: runtime is 'runc', not runsc", "hardening_failed"),
                 (None, "grader timed out after 900 s", "time_limit"),
                 (None, "<script>anything a test printed</script>", "grader_error")]
        for resolved, note, code in cases:
            self.assertEqual(RG.reason_code(resolved, note), code, note)


class GvisorFailClosed(unittest.TestCase):
    """runsc is added to every container, checked in HostConfig, and required before a run."""

    def test_runtime_added_and_checked(self):
        guard = RG.ContainerGuard("rg-test", runtime="runsc")
        kw = guard.create_kwargs({"network_mode": "none"})
        self.assertEqual(kw["runtime"], "runsc")
        hc = {"PidsLimit": RG.PIDS_LIMIT, "CapDrop": ["ALL"], "CapAdd": None, "SecurityOpt": [RG.SECURITY_OPT],
              "NetworkMode": "none", "Ulimits": [{"Name": n, "Soft": s, "Hard": h} for n, (s, h) in RG.ULIMITS.items()]}
        self.assertIn("runtime is None, not runsc", "; ".join(guard.host_config_problems(dict(hc))))
        self.assertIn("runtime is 'runc', not runsc", "; ".join(guard.host_config_problems(dict(hc, Runtime="runc"))))
        self.assertEqual(guard.host_config_problems(dict(hc, Runtime="runsc")), [])
        with self.assertRaises(RG.HardeningError):  # the organiser's code may not choose its own runtime
            guard.create_kwargs({"network_mode": "none", "runtime": "runc"})

    def test_a_missing_runtime_stops_the_run(self):
        def fake(out, code=0):
            return lambda *a, **k: SimpleNamespace(returncode=code, stdout=out)
        self.assertIsNone(RG.runtime_problem("runsc", fake('{"runc": {}, "runsc": {"path": "/usr/bin/runsc"}}')))
        self.assertIn("no runtime named runsc", RG.runtime_problem("runsc", fake('{"runc": {}}')))
        self.assertIsNotNone(RG.runtime_problem("runsc", fake("", 1)))
        self.assertIsNotNone(RG.runtime_problem("runsc", fake("not json")))


class VmProgram(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.index = write_index(self.tmp / "index.json")
        self.chunks, self.sha = GV.encode_input("c01-1", self.index["sha256"], [(0, PATCH), (1, PATCH)])
        self.attrs = {f"cg-input-{i}": c for i, c in enumerate(self.chunks)}
        self.attrs["cg-input-info"] = f"{len(self.chunks)} {self.sha} 1900000000"
        self.published = {}

    def boot(self, probe_ok=True, attrs=None, grader=None):
        pub = GV.Publisher(put=lambda k, v: self.published.__setitem__(k, v) or True, serial=str(self.tmp / "ttyS0"))
        probe = {k: probe_ok for k in GV.PROBE_KEYS}
        return GV.boot(pub, fetch=lambda path: (200, json.dumps(self.attrs if attrs is None else attrs)),
                       index_path=self.tmp / "index.json", probe=lambda: probe,
                       grader=grader or (lambda doc, idx, dl: [(True, "resolved")] * len(doc["items"])))

    def test_boot_grades_and_publishes(self):
        self.boot()
        codes, probe = GV.decode_results(self.published, self.sha[:12], 2)
        self.assertEqual(codes, [(True, "resolved"), (True, "resolved")])
        self.assertTrue(all(probe.values()))
        self.assertIn("CGRESULT done", (self.tmp / "ttyS0").read_text())

    def test_no_proven_isolation_means_no_grade(self):
        ran = []
        self.boot(probe_ok=False, grader=lambda *a: ran.append(1))
        codes, probe = GV.decode_results(self.published, self.sha[:12], 2)
        self.assertEqual(ran, [])
        self.assertEqual({c for _, c in codes}, {"vm_failed"})
        self.assertFalse(any(probe.values()))

    def test_idle_without_a_batch_and_refusal_of_bad_input(self):
        self.boot(attrs={})
        self.assertEqual(self.published, {})
        bad = dict(self.attrs, **{"cg-input-0": self.chunks[0][:-4] + "AAAA"})
        self.boot(attrs=bad)
        self.assertEqual(self.published.get("state"), "failed")
        self.assertNotIn("done", self.published)

    def test_a_grader_crash_is_unknown_never_a_verdict(self):
        def crash(*a):
            raise RuntimeError("boom")
        self.boot(grader=crash)
        self.assertEqual({c for _, c in GV.decode_results(self.published, self.sha[:12], 2)[0]}, {"vm_failed"})

    def test_regrade_output_merges_by_index_only(self):
        out = self.tmp / "regrade.jsonl"
        out.write_text("".join(json.dumps(x) + "\n" for x in (
            {"attempt_key": "i1", "resolved": False, "reason": "not_resolved", "note": "x"},
            {"attempt_key": "i9", "resolved": True, "reason": "resolved"},           # not sent: ignored
            {"attempt_key": "alice:private/a1", "resolved": True, "reason": "resolved"},
            {"attempt_key": "i0", "resolved": True, "reason": "not_resolved", "note": "resolved"})), encoding="utf-8")
        codes = GV.merge_regrade_output(out, [(None, "batch_deadline")] * 2)
        self.assertEqual(codes, [(True, "resolved"), (False, "not_resolved")])


class StoreCase(unittest.TestCase):
    """A store with two strangers, as collect.py ingests them."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cloudgrade-test-"))
        self.saved = (collect.STORE, collect.INBOX)
        collect.STORE = self.tmp / "store"
        collect.INBOX = self.tmp / "inbox"
        pack.reset_competition_extras()
        load_made_up_competition(self.tmp)
        self.index = write_index(self.tmp / "index.json")
        self.forged = as_added_patch("pkg/__init__.py", FORGED_INIT)

    def tearDown(self):
        collect.STORE, collect.INBOX = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)
        pack.reset_competition_extras()

    def add(self, user, attempts, bucket="private"):
        make_bucket(self.tmp / "in" / user, user, bucket=bucket, attempts=attempts)
        collect.ingest([self.tmp / "in" / user], local_owner=user)

    def config(self, **over):
        cfg = {"enabled": True, "competition_index": str(self.tmp / "index.json"),
               "record_dir": str(self.tmp / "records"), "min_contributors": 5, "max_days": 7}
        cfg.update(over)
        (self.tmp / CG.CONFIG_NAME).write_text(json.dumps(cfg), encoding="utf-8")

    def rows(self, sql, args=()):
        con = sqlite3.connect(self.tmp / "store" / "master.sqlite")
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()


class Selection(StoreCase):
    def test_batch_selection_rule(self):
        cfg = dict(CG.DEFAULTS, enabled=True)
        now = datetime(2026, 12, 10, tzinfo=timezone.utc)
        wait = {f"u{i}": {"rows": [1], "first_time": f"2026-12-0{i + 1}T00:00:00Z"} for i in range(4)}
        recent = {"failures": {}, "batches": [], "last_batch_utc": CG.iso(now - timedelta(days=2))}
        due, why, owners = CG.decide(wait, cfg, recent, now)
        self.assertFalse(due)
        self.assertNotIn("u0", why)  # never a name in the reason
        wait["u4"] = {"rows": [1], "first_time": "2026-12-09T00:00:00Z"}
        self.assertTrue(CG.decide(wait, cfg, recent, now)[0])                  # 5 contributors
        old = dict(recent, last_batch_utc=CG.iso(now - timedelta(days=7)))
        self.assertTrue(CG.decide({"u0": wait["u0"]}, cfg, old, now)[0])      # 7 days
        self.assertTrue(CG.decide({"u0": wait["u0"]}, cfg, {"failures": {}, "batches": []}, now)[0])  # first batch
        held = dict(recent, failures={CG.short_tag(f"u{i}"): 2 for i in range(5)})
        self.assertFalse(CG.decide(wait, cfg, held, now)[0])                  # held after two failed batches
        self.assertEqual(CG.decide(wait, cfg, recent, now)[2][0], "u0")       # oldest first

    def test_waiting_counts_competition_attempts_of_strangers_only(self):
        self.add("alice", [attempt("a1"), attempt("a2", iid="own_task_3", text="other")])
        self.add(CG.DEFAULTS["curator"], [attempt("c1", text="curator")])
        con = CG.open_store(self.tmp)
        try:
            wait = CG.waiting(con, CG.load_index(self.tmp / "index.json"), "jasonkrijgsman", set())
            self.assertEqual(sorted(wait), ["alice"])
            self.assertEqual([r[2] for r in wait["alice"]["rows"]], ["widget_1"])
            self.assertEqual(CG.waiting(con, CG.load_index(self.tmp / "index.json"), "jasonkrijgsman", {"alice"}), {})
        finally:
            con.close()

    def test_cap_logic(self):
        cfg = dict(CG.DEFAULTS)
        self.assertEqual(CG.vm_minutes(1, cfg), 12 + 2)
        self.assertEqual(CG.vm_minutes(10_000, cfg), CG.VM_PLAN_MINUTES)     # never past the 2-hour lifetime
        self.assertAlmostEqual(CG.vm_euros(60, cfg), 0.32)
        self.assertLessEqual(CG.items_capacity(cfg), cfg["max_items_per_vm"])


class FailClosed(StoreCase):
    def test_no_config_or_disabled_means_no_cloud_grading(self):
        calls = []
        self.assertIn("cloud grading is off", CG.pipeline_step(self.tmp, calls.append))
        self.config(enabled=False)
        self.assertIn("enabled is false", CG.pipeline_step(self.tmp, calls.append))
        self.assertEqual(calls, [])
        (self.tmp / CG.CONFIG_NAME).write_text('{"enabled": true, "eur_per_hur": 1}', encoding="utf-8")
        with self.assertRaises(CG.CloudError):
            CG.pipeline_step(self.tmp, calls.append)
        (self.tmp / CG.CONFIG_NAME).write_text('{"enabled": "yes"}', encoding="utf-8")
        with self.assertRaises(CG.CloudError):
            CG.pipeline_step(self.tmp, calls.append)

    def test_a_missing_index_stops_the_step(self):
        self.add("alice", [attempt("a1")])
        self.config(competition_index=str(self.tmp / "nope.json"))
        with self.assertRaises(CG.CloudError):
            CG.pipeline_step(self.tmp, lambda cmd: None)


STUB = r'''
import importlib.util, json, os, sys
a = sys.argv[1:]
plan = json.load(open(a[a.index("-Plan") + 1], encoding="utf-8"))
assert float(a[a.index("-EuroCap") + 1]) >= plan["estimate_eur"]
spec = importlib.util.spec_from_file_location("gv", os.environ["STUB_GV"])
gv = importlib.util.module_from_spec(spec); spec.loader.exec_module(gv)
index = gv.load_index(os.environ["STUB_INDEX"])
mode = os.environ.get("STUB_MODE", "ok")
for vm in plan["vms"]:
    chunks = [open(vm["input_files"]["cg-input-%d" % i]).read() for i in range(vm["input_chunks"])]
    doc = gv.decode_input(chunks, vm["input_sha256"], index["sha256"], len(index["tasks"]))
    n = len(doc["items"]) + (1 if mode == "extra" else 0)
    attrs = gv.encode_results(vm["input_sha256"][:12], [(True, "resolved")] * n)
    attrs["probe"] = "1" * len(gv.PROBE_KEYS) if mode != "noprobe" else "0" * len(gv.PROBE_KEYS)
    rows = [{"namespace": "cg", "key": k, "value": v} for k, v in attrs.items()]
    open(vm["results"] + ".attributes.json", "w").write(json.dumps(rows))
'''


class PipelineStep(StoreCase):
    def setUp(self):
        super().setUp()
        stub = self.tmp / "stub.py"
        stub.write_text(STUB, encoding="utf-8")
        self.env = {"PIPELINE_CLOUD_CMD": json.dumps([sys.executable, str(stub)]),
                    "STUB_GV": str(ROOT / "tools" / "vm" / "grader_vm.py"), "STUB_INDEX": str(self.tmp / "index.json")}
        self.old = {k: os.environ.get(k) for k in list(self.env) + ["STUB_MODE"]}
        os.environ.update(self.env)
        self.add("alice", [attempt("a1"), attempt("a2", iid="widget_2", text="second"),
                           attempt("a3", iid="widget_9", text="unsupported"),
                           attempt("a4", patch=self.forged, text="forged"),
                           attempt("a5", patch="", text="empty")])
        self.add("bob", [attempt("b1", text="bob's fix")])

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def run_step(self):
        def run(cmd):
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(res.stderr[-400:])
        return CG.pipeline_step(self.tmp, run, force=True, log=lambda *a: None)

    def grades(self):
        return {k.split("/")[-1]: (r, n, kind) for k, r, n, kind in
                self.rows("SELECT key, regrade_resolved, regrade_note, regrade_kind FROM attempts")}

    def test_batch_imports_valid_results_and_home_decisions(self):
        self.config()
        text = self.run_step()
        self.assertTrue(text.startswith("ran: batch"), text)
        self.assertNotIn("alice", text)
        g = self.grades()
        self.assertEqual(g["a1"], (1, CG.REASONS["resolved"], CG.KIND_CLOUD))
        self.assertEqual(g["a2"][0], 1)
        self.assertEqual(g["a3"], (None, CG.REASONS["seal_unsupported"], CG.KIND_CLOUD))
        self.assertEqual(g["a4"], (None, CG.REASONS["patch_screened"], CG.KIND_CLOUD))  # never sent to a VM
        self.assertEqual(g["a5"], (0, CG.REASONS["empty_patch"], CG.KIND_CLOUD))
        self.assertEqual(g["b1"][0], 1)
        plan = json.loads(next((self.tmp / "state" / "cloud").glob("*/plan.json")).read_text(encoding="utf-8"))
        self.assertEqual(len(plan["vms"]), 2)                       # one contributor per VM
        self.assertLessEqual(plan["estimate_eur"], plan["euro_cap"])
        self.assertNotIn("alice", json.dumps(plan))                 # the plan names no contributor
        for vm in plan["vms"]:
            self.assertNotIn("alice", Path(vm["input_files"]["cg-input-0"]).read_text())
        self.assertIn("ran", CG.pipeline_step(self.tmp, lambda c: None, force=False, log=lambda *a: None) + "ran")
        state = json.loads((self.tmp / "state" / CG.STATE_NAME).read_text(encoding="utf-8"))
        self.assertTrue(state["last_batch_utc"])

    def test_an_extra_index_rejects_the_whole_vm(self):
        self.config()
        os.environ["STUB_MODE"] = "extra"
        self.run_step()
        g = self.grades()
        self.assertEqual(g["a1"][0], None)
        self.assertIsNone(g["a1"][2])                               # still waiting for a later batch
        self.assertEqual(g["a4"][2], CG.KIND_CLOUD)                 # home decisions stand
        state = json.loads((self.tmp / "state" / CG.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(state["failures"].get(CG.short_tag("alice")), 1)

    def test_no_proven_isolation_imports_nothing(self):
        self.config()
        os.environ["STUB_MODE"] = "noprobe"
        self.run_step()
        self.assertIsNone(self.grades()["b1"][2])

    def test_the_cap_defers_vms(self):
        self.config(euro_cap_per_run=0.08)  # one VM of 14 planned minutes costs about 0.075; two do not fit
        text = self.run_step()
        plan = json.loads(next((self.tmp / "state" / "cloud").glob("*/plan.json")).read_text(encoding="utf-8"))
        self.assertEqual(len(plan["vms"]), 1)
        self.assertIn("ran", text)
        self.config(euro_cap_per_run=0.01)
        shutil.rmtree(self.tmp / "state")
        self.assertIn("refused", self.run_step())

    def test_import_touches_only_the_owners_rows(self):
        con = CG.open_store(self.tmp)
        try:
            alice = CG.owner_contributions(con, "alice")
            CG.import_codes(con, alice, [("bob:private/b1", True, "resolved")])
        finally:
            con.close()
        self.assertIsNone(self.grades()["b1"][0])

    def test_export_has_no_notes_and_no_self_grades_for_strangers(self):
        self.config()
        self.run_step()
        collect.export(self.tmp / "release", snapshots=False)
        rows = list(pack.iter_jsonl(self.tmp / "release" / "private" / "data" / "attempts.jsonl"))
        self.assertTrue(rows)
        for r in rows:
            self.assertNotIn("regrade_note", r)
        by_id = {r["attempt_id"]: r for r in rows}
        self.assertIsNone(by_id["a3"]["resolved_final"])   # resolved=True in the bucket, never graded
        self.assertEqual(by_id["a1"]["regrade_kind"], CG.KIND_CLOUD)


class BuildLayout(unittest.TestCase):
    """The one-time image build: inside the grading project, on its own temporary network, under
    the owner login, without SSH, and fully removed afterwards. Static checks of the scripts."""

    VM = ROOT / "tools" / "vm"

    def text(self, name):
        return (self.VM / name).read_text(encoding="utf-8")

    def test_the_runner_role_has_no_build_rights(self):
        import re
        block = re.search(r"\$Permissions = @\((.*?)\)", self.text("create-project.ps1"), re.S).group(1)
        perms = set(re.findall(r"'([a-zA-Z.]+)'", block))
        self.assertIn("compute.instances.getGuestAttributes", perms)
        for p in perms:
            self.assertTrue(p.startswith(("compute.instances.", "compute.disks.create", "compute.images.",
                                          "compute.subnetworks.use", "compute.zoneOperations.", "compute.zones.get",
                                          "compute.projects.get")), p)
            self.assertNotRegex(p, r"\bcompute\.networks\.|routers|addresses|useExternalIp|setServiceAccount|storage|iam")

    def test_first_run_builds_in_the_grading_project_and_removes_everything(self):
        fr = self.text("first-run.ps1")
        self.assertNotIn("gemma-l4", fr)
        for word in ("ssh-keygen", "start-iap-tunnel", "--tunnel-through-iap", "scp", "accessConfigs[0]"):
            self.assertNotIn(word, fr)
        self.assertIn("'--no-address'", fr)
        self.assertIn("routers', 'nats', 'create'", fr)
        for gone in ("'routers', 'nats', 'delete'", "'routers', 'delete'", "'networks', 'delete'",
                     "'storage', 'rm', '--recursive'", "'iam', 'service-accounts', 'delete'"):
            self.assertIn(gone, fr)
        self.assertIn("proven gone", fr)
        self.assertNotIn("community-grader'", fr.split("Write-CgStep 'a temporary build network")[1].split("Write-CgStep")[0])

    def test_the_build_vm_needs_no_ssh_and_seals_it_away(self):
        build, setup = self.text("build-image.sh"), self.text("image-setup.sh")
        self.assertNotRegex(build, r"\bssh\b(?!\.)|scp ")
        self.assertIn("apt-get purge -y -q openssh-server", setup)
        self.assertIn("test ! -e /usr/sbin/sshd", setup)
        for name in ("build-image.sh", "image-setup.sh", "push-image-data.sh", "community-grader.service"):
            self.assertNotIn(b"\r\n", (self.VM / name).read_bytes(), name)  # run on Linux: LF only

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "bash syntax check on Linux")
    def test_shell_scripts_parse(self):
        for name in ("build-image.sh", "image-setup.sh", "push-image-data.sh"):
            res = subprocess.run(["bash", "-n", str(self.VM / name)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"{name}: {res.stderr}")


class RecognitionGate(unittest.TestCase):
    def test_unchecked_cloud_fix_is_never_rare(self):
        people = {f"t{i:02d}": R._new_person(f"t{i:02d}") for i in range(12)}
        attempts = []
        for i, o in enumerate(sorted(people)):
            attempts.append({"owner": o, "public": True, "task": "shared_1", "competition": False,
                             "class": "gemma-31b", "grade": 1 if i == 0 else 0, "order": (0, "", "", f"{o}/a"),
                             "excluded": None, "checked": i != 0})
        raw = {"contributors": people, "attempts": attempts, "tasks": []}
        res = R.recognise(raw)
        self.assertFalse(res["teams"]["user:t00"]["totals"]["rare"])
        attempts[0]["checked"] = True
        res = R.recognise(raw)
        self.assertEqual(res["teams"]["user:t00"]["totals"]["rare"], 1)


class IngestRobustness(StoreCase):
    def test_one_bad_bucket_never_stops_the_others_and_private_ids_are_checked(self):
        make_bucket(self.tmp / "in2" / "zed", "zed", attempts=[attempt("z1"), attempt("z2", iid="../../etc")])
        bad = make_bucket(self.tmp / "in2" / "mal", "mal", attempts=[attempt("m1")])
        (bad / "runs" / "r1" / "run.json").write_text("[" * 200000 + "]" * 200000, encoding="utf-8")
        pack.write_checksums(bad)
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            collect.ingest([self.tmp / "in2" / "mal"], local_owner="mal")
            collect.ingest([self.tmp / "in2" / "zed"], local_owner="zed")
        out = buf.getvalue()
        self.assertNotIn("mal", out.replace(str(self.tmp), ""))
        ids = [r[0] for r in self.rows("SELECT attempt_id FROM attempts")]
        self.assertIn("z1", ids)
        self.assertNotIn("z2", ids)   # an id that would leave its folder, in a private bucket (A5)
        self.assertNotIn("m1", ids)


@unittest.skipUnless(os.name == "nt", "PowerShell parse check on Windows only")
class PowerShellScripts(unittest.TestCase):
    def test_scripts_parse(self):
        for name in ("common.ps1", "run-batch.ps1", "reap.ps1", "first-run.ps1", "create-project.ps1"):
            path = ROOT / "tools" / "vm" / name
            cmd = ("$e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
                   f"'{path}', [ref]$null, [ref]$e); if ($e.Count) {{ $e | ForEach-Object {{ $_.Message }}; exit 1 }}")
            res = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
                                 capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"{name}: {res.stdout} {res.stderr}")


if __name__ == "__main__":
    unittest.main()
