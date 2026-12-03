"""Tests for tools/regrade.py planning and verdict mapping, on small made-up data.

Run: python -m unittest discover -s tests
No Docker and no grader here: these cover task lookup, snapshot and wheel resolution, the
seal checks, how the organiser's result maps to true, false or null, and the container
guard (hardening settings, refusals, the disk watch and the fail-closed rule).
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("regrade", ROOT / "tools" / "regrade.py")
regrade = importlib.util.module_from_spec(spec)
sys.modules["regrade"] = regrade
spec.loader.exec_module(regrade)


def row(iid, repo="acme/widget", base="a" * 40, test_patch="--- a/tests/t.py\n+++ b/tests/t.py\n"):
    return {"instance_id": iid, "repo": repo, "base_commit": base, "patch": "--- a/w.py\n+++ b/w.py\n",
            "test_patch": test_patch, "problem_statement": "Invented."}


class RegradePlanning(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        src = self.tmp / "set"
        (src / "snapshots").mkdir(parents=True)
        (src / "wheels" / "widget_1").mkdir(parents=True)
        (src / "wheels" / "widget_1" / "dep-1.0-py3-none-any.whl").write_bytes(b"x")
        (src / "snapshots" / "widget_1.tgz").write_bytes(b"x")
        (src / "snapshots" / "widget_2.tgz").write_bytes(b"x")
        with open(src / "tasks.jsonl", "w") as f:
            f.write(json.dumps(row("widget_1")) + "\n" + json.dumps(row("widget_2")) + "\n")
        self.patch = self.tmp / "a.patch"
        self.patch.write_text("--- a/w.py\n+++ b/w.py\n@@ -1 +1 @@\n-a\n+b\n")
        self.index = regrade.TaskIndex([str(src)], [], None)
        self.args = SimpleNamespace(image=regrade.DEFAULT_IMAGE)

    def line(self, iid="widget_1", patch=None, repo="acme/widget"):
        return {"attempt_key": "k", "instance_id": iid, "repo": repo, "competition_task": False,
                "patch_path": str(patch or self.patch)}

    def test_lookup_and_resolution(self):
        cand, why = self.index.lookup("widget_1", "acme/widget")
        self.assertIsNone(why)
        snaps = self.index.snapshots_for(cand)
        self.assertEqual(snaps.name, "snapshots")
        self.assertEqual(self.index.wheels_for(cand, snaps).name, "widget_1")
        self.assertIn("unknown task", self.index.lookup("nope_1", "acme/widget")[1])
        self.assertIn("another repository", self.index.lookup("widget_1", "other/repo")[1])

    def test_ambiguous_rows_are_unknown(self):
        other = self.tmp / "other"
        other.mkdir()
        (other / "tasks.jsonl").write_text(json.dumps(row("widget_1", base="b" * 40)) + "\n")
        index = regrade.TaskIndex([str(self.tmp / "set"), str(other)], [], None)
        self.assertIn("ambiguous", index.lookup("widget_1", "acme/widget")[1])

    def test_plan_nulls_and_jobs(self):
        job, result = regrade.plan_attempt(self.line(patch=self.tmp / "missing.patch"), self.index, None, self.args)
        self.assertIsNone(job)
        self.assertIsNone(result["resolved"])
        empty = self.tmp / "empty.patch"
        empty.write_text("")
        job, result = regrade.plan_attempt(self.line(patch=empty), self.index, None, self.args)
        self.assertIs(result["resolved"], False)
        job, result = regrade.plan_attempt(self.line(), self.index, None, self.args)
        self.assertIsNone(result)
        self.assertTrue(job["wheels_dir"].endswith("widget_1"))
        self.assertTrue(job["unsealed"])
        job, _ = regrade.plan_attempt(self.line("widget_2"), self.index, None, self.args)
        self.assertIsNone(job["wheels_dir"])  # no wheels is valid; the reference check guards it

    def test_seal_checks(self):
        root = self.tmp / "seal"
        (root / "seal-specs").mkdir(parents=True)
        wheels = self.tmp / "set" / "wheels" / "widget_1"
        good = {"task_id": "widget_1", "repo": "acme/widget", "base_commit": "a" * 40, "sealed": True,
                "wheel_dir": str(wheels), "wheel_set_sha256": regrade.wheel_set_sha(wheels),
                "environment_additions": {"PYTHONPATH": "/workspace"}, "timeout_seconds": 300,
                "container_environment": {"TEST_TMPDIR": "/tmp", "PYTHONPATH": "/workspace"},
                "image": regrade.DEFAULT_IMAGE}
        cases = {"good": good, "unsealed": {**good, "sealed": False, "unsealed_reason": "control passed"},
                 "fixture": {**good, "runtime_profile": {"image": "sha256:" + "0" * 64,
                                                          "network_fixture": "isolated-connect-timeout-v1"}},
                 "moved": {**good, "wheel_set_sha256": "0" * 64}}
        for name, spec_value in cases.items():
            (root / "seal-specs" / "widget_1.json").write_text(json.dumps(spec_value))
            env = regrade.Seals(root).environment(row("widget_1"))
            if name == "good":
                self.assertEqual(env["env"], {"PYTHONPATH": "/workspace"})
            else:
                self.assertIn("error", env, name)
        self.assertIsNone(regrade.Seals(root).environment(row("widget_1", base="c" * 40)))

    @unittest.skipIf(os.name == "nt", "path forms are translated on Linux only")
    def test_local_path(self):
        self.assertEqual(regrade.local_path(r"C:\Users\x\a.patch"), Path("/mnt/c/Users/x/a.patch"))
        self.assertEqual(regrade.local_path(r"\\wsl.localhost\Ubuntu-24.04\root\a.patch"), Path("/root/a.patch"))


def good_attrs(owner="rg-test", **hc_changes):
    """docker inspect of a container that got every hardening setting."""
    hc = {"PidsLimit": regrade.PIDS_LIMIT, "CapDrop": ["ALL"], "CapAdd": None,
          "SecurityOpt": [regrade.SECURITY_OPT], "Privileged": False, "Binds": None, "Mounts": None,
          "Devices": [], "NetworkMode": "none", "IpcMode": "private", "PidMode": "",
          "Ulimits": [{"Name": n, "Soft": s, "Hard": h} for n, (s, h) in regrade.ULIMITS.items()]}
    hc.update(hc_changes)
    return {"HostConfig": hc, "Mounts": [],
            "Config": {"Labels": {regrade.LABEL: owner}, "Env": ["TEST_TMPDIR=/tmp"], "NetworkDisabled": False}}


class FakeAPI:
    """The parts of docker.APIClient the guard touches."""
    attrs = None

    def __init__(self):
        self.removed, self.killed, self.sizes, self.created = [], [], {}, []

    def create_container(self, image, command=None, volumes=None, network_disabled=False, host_config=None):
        self.created.append(host_config)
        return {"Id": "c" * 64}

    def exec_create(self, container, cmd, stdout=True, stderr=True, privileged=False, user=""):
        return {"Id": "e1"}

    def inspect_container(self, cid):
        return self.attrs

    def remove_container(self, cid, force=False):
        self.removed.append(cid)

    def kill(self, cid):
        self.killed.append(cid)

    def containers(self, all=False, filters=None, size=False):
        cid = (filters or {}).get("id")
        return [{"SizeRw": self.sizes[cid]}] if cid in self.sizes else []


class FakeCollection:
    def __init__(self, api):
        self.client = SimpleNamespace(api=api)
        self.kwargs = None

    def create(self, image, command=None, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(id="c" * 64)


class RegradeHardening(unittest.TestCase):
    """The worker's container guard. No Docker: fake SDK classes stand in for docker-py."""

    def setUp(self):
        class Coll(FakeCollection):
            pass

        class API(FakeAPI):
            pass

        self.api = API()
        self.api.attrs = good_attrs()
        self.coll = Coll(self.api)
        self.guard = regrade.ContainerGuard("rg-test", poll=0.01)
        self.guard._client = SimpleNamespace(api=self.api)
        self.addCleanup(self.guard.stop)
        self.guard.install(Coll, API)

    def test_settings_are_added_and_checked_before_start(self):
        self.coll.create("img", "sleep infinity", detach=True, network_mode="none", mem_limit="4g")
        kw = self.coll.kwargs
        self.assertEqual(kw["pids_limit"], regrade.PIDS_LIMIT)
        self.assertEqual(kw["cap_drop"], ["ALL"])
        self.assertNotIn("cap_add", kw)
        self.assertEqual(kw["security_opt"], [regrade.SECURITY_OPT])
        self.assertEqual({u["name"] for u in kw["ulimits"]}, {"nofile", "nproc", "fsize", "core"})
        self.assertEqual(kw["labels"][regrade.LABEL], "rg-test")
        self.assertEqual(self.guard.verified, {"c" * 64})
        self.assertIsNone(self.guard.refusal())

    def test_options_that_reach_the_host_are_refused(self):
        for extra in ({"volumes": {"/var/run/docker.sock": {"bind": "/var/run/docker.sock"}}},
                      {"privileged": True}, {"mounts": ["x"]}, {"devices": ["/dev/kvm"]}, {"cap_add": ["SYS_ADMIN"]},
                      {"pid_mode": "host"}, {"network_mode": "bridge"}, {"network_mode": "host"}):
            with self.subTest(extra=extra):
                with self.assertRaises(regrade.HardeningError):
                    self.coll.create("img", "sleep", **{"network_mode": "none", **extra})
        self.coll.create("img", "tail -f /dev/null", network_disabled=True, tty=True)  # the adk_eval_core form
        self.assertTrue(self.guard.problems)
        self.assertIn("not graded", self.guard.refusal())

    def test_a_container_without_the_settings_is_removed_before_it_starts(self):
        bad = {"pids": {"PidsLimit": None}, "caps": {"CapDrop": None}, "added": {"CapAdd": ["SYS_ADMIN"]},
               "nnp": {"SecurityOpt": None}, "priv": {"Privileged": True},
               "socket": {"Binds": ["/var/run/docker.sock:/var/run/docker.sock"]},
               "net": {"NetworkMode": "bridge"}, "ulimit": {"Ulimits": []}, "ipc": {"IpcMode": "host"}}
        for name, change in bad.items():
            with self.subTest(name=name):
                self.api.attrs = good_attrs(**change)
                with self.assertRaises(regrade.HardeningError):
                    self.coll.create("img", "sleep", network_mode="none")
                self.assertEqual(self.api.removed[-1], "c" * 64)
        mounted = good_attrs()
        mounted["Mounts"] = [{"Type": "bind", "Source": "/mnt/c"}]
        self.api.attrs = mounted
        with self.assertRaises(regrade.HardeningError):
            self.coll.create("img", "sleep", network_mode="none")
        self.assertFalse(self.guard.verified)

    def test_low_level_create_and_privileged_exec_are_refused(self):
        with self.assertRaises(regrade.HardeningError):
            self.api.create_container("img", host_config={"NetworkMode": "none"})
        hc = good_attrs()["HostConfig"]
        self.api.create_container("img", host_config=hc)
        self.assertEqual(self.api.created, [hc])
        with self.assertRaises(regrade.HardeningError):
            self.api.create_container("img", volumes=["/data"], host_config=hc)
        self.api.exec_create("c1", "ls")
        with self.assertRaises(regrade.HardeningError):
            self.api.exec_create("c1", "ls", privileged=True)

    def test_disk_watch_stops_a_container_past_the_cap(self):
        guard = regrade.ContainerGuard("rg-test", disk_cap_gb=1, poll=0.01)
        guard._client = SimpleNamespace(api=self.api)
        self.addCleanup(guard.stop)
        self.api.sizes["c1"] = 2 * 2 ** 30
        guard.watch("c1")
        for _ in range(200):
            if self.api.killed:
                break
            time.sleep(0.01)
        guard.stop()
        self.assertEqual(self.api.killed, ["c1"])
        self.assertIn("above the 1 GB cap", guard.refusal())

    def test_settle_fails_closed(self):
        ok = {"resolved": True, "note": "resolved", "graded": True}
        guard = regrade.ContainerGuard("rg-test")
        self.assertIsNone(regrade.settle(guard, dict(ok))["resolved"])  # no checked container: unknown
        self.assertIsNone(regrade.settle(guard, None)["resolved"])
        no_spec = {"resolved": None, "note": "task has no test specification"}
        self.assertEqual(regrade.settle(guard, dict(no_spec))["note"], no_spec["note"])
        guard.verified.add("c1")
        self.assertIs(regrade.settle(guard, dict(ok))["resolved"], True)
        guard.fail("privileged exec refused")
        self.assertIsNone(regrade.settle(guard, dict(ok))["resolved"])
        self.assertIsNone(regrade.settle(guard, {"resolved": False, "note": "x", "graded": True})["resolved"])


class RegradeVerdicts(unittest.TestCase):
    def res(self, resolved=False, code=1, error=None, output="STDOUT:\n1 failed, 2 passed\nSTDERR:\n"):
        return SimpleNamespace(resolved=resolved, test_exit_code=code, error=error, test_output=output)

    def test_mapping(self):
        self.assertIs(regrade.classify(self.res(True, 0))["resolved"], True)
        self.assertIs(regrade.classify(self.res())["resolved"], False)
        self.assertIs(regrade.classify(self.res(error="Failed to apply agent patch: x"))["resolved"], False)
        self.assertIsNone(regrade.classify(self.res(code=124))["resolved"])
        self.assertIsNone(regrade.classify(self.res(code=-1, error="Evaluation error: boom", output=""))["resolved"])
        self.assertIsNone(regrade.classify(self.res(code=-1, output="STDOUT:\n\nSTDERR:\n"))["resolved"])


if __name__ == "__main__":
    unittest.main()
