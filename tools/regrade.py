#!/usr/bin/env python3
"""Regrade queued attempts with the organiser's own grader (swegemma `verify_task`).

Reads the queue that `collect.py regrade-queue` writes and writes the file that
`collect.py regrade-import` reads. For each attempt it runs phase 2 of the organiser's
harness unchanged: a fresh container, the agent patch applied, protected test and config
files reset, the task's test_patch applied, pytest with a JUnit report. Nothing here grades
by itself; the verdict is the one `verify_task` returns.

Requirements
------------
* Linux with Docker (on Kernreactor: WSL `Ubuntu-24.04`, user root). No network is used.
* This controller: Python 3.9 or newer, standard library only.
* A grader interpreter with the organiser's packages: swegemma 0.2.11 and adk_submission
  0.2.13 from the Kaggle wheelhouse build of 12 October 2026, plus the `docker` SDK.
  `--python`, default `$REGRADE_PYTHON`, else `/root/gemma-agent/venvs/heldout-eval-20261029/bin/python`
  when present, else this interpreter.
* The organiser's sandbox image, pinned by image ID (`--image`, default the ID of
  `swebench-sandbox:gemma-2026-10-03`), and the organiser's `sandbox/setup.py`
  (`--sandbox-dir`, default `/root/gemma-agent/data/gemma-4-developer-agent/sandbox`).
* Disk: each worker unpacks its task's wheels into its own temporary folder (up to a few
  hundred MB) and removes it afterwards.

Usage
-----
    python3 tools/regrade.py --queue store/regrade-queue.jsonl \\
        --tasks /root/gemma-agent/data/gemma-4-developer-agent \\
        --tasks /mnt/a/community/inbox/<bucket>/tasks \\
        --out store/regrade-results.jsonl --jobs 2
    python collect.py regrade-import store/regrade-results.jsonl

Queue line:  {"attempt_key", "instance_id", "repo", "competition_task", "patch_path"}
Output line: {"attempt_key", "resolved": true|false|null, "note", "test_log_sha256", "seconds"}

Task sources (`--tasks`, repeatable) are tasks.jsonl files or folders searched for them
(SWE-bench style rows: instance_id, repo, base_commit, patch, test_patch, ...). A source's
snapshots are `<folder of tasks.jsonl>/snapshots/<instance_id>.tgz`; `--snapshots` adds more
folders. Wheels follow the organiser's rule, with a per-task folder first:
`<folder>/wheels/<instance_id>/`, `<folder>/wheels`, `<folder>/sandbox/wheels`,
`<snapshots>/../wheels`, then `--wheels`.

Grading environment. Competition tasks are graded in the environment the competition
project verified for each task (its "seal": wheel folder, environment additions, image and
timeout) when `--seal-root` has a sealed spec with the same repo and base commit. Other
tasks get the organiser's defaults: their own wheels, no additions, 300 s. For tasks
without a seal, `--reference-check auto` grades the task's own reference fix once when an
attempt fails; if the reference fix does not resolve either, the environment is broken and
those failures become null.

Never a guess: an unknown task, a missing snapshot, patch or wheels, an unverified or
unsupported seal, a setup failure, a grader error or a timeout gives `resolved: null` with a
note. An empty patch is not resolved, as in the organiser's metric.

Parallel grading. The organiser caches unpacked wheels under one fixed name in the
temporary folder (`swegemma_sp_cache_v8/sp_base.tar`), whatever the wheel set. Each attempt
therefore runs in its own worker process with its own TMPDIR, removed afterwards. Each
worker labels its containers (`community-regrade.owner`) and the controller removes only
containers with its own labels.

Isolation. Grading runs a stranger's patch and tests. The worker hooks the Docker SDK that
the organiser's library uses (the installed library is not changed) and gives every grading
container: no network, 4 GB memory, 2 CPUs (the organiser's settings), plus at most 1024
processes, every Linux capability dropped, no-new-privileges, limits on open files (8192),
processes (1024), file size (1 GiB) and core dumps (none). It refuses any container option
outside a short list (so no host folder, volume, device or Docker socket can be mounted),
refuses privileged exec, inspects each container before it starts, and stops a container
whose own files grow past `--max-container-disk-gb` (default 10). When any of this cannot be
applied or checked, the attempt is not graded: `resolved: null` with a note.

Cloud grading (tools/vm/grader_vm.py) adds three settings. `--runtime runsc` gives every
container the gVisor runtime and checks HostConfig.Runtime before it starts; the run refuses
to start when Docker has no such runtime. `--no-source-wheels` ignores wheel folders found beside
task sources, so only `--wheels` and seal wheel folders (the curator's own) are used.
`--worker-memory-gb` caps each worker's address space.

Every output line carries `reason`, one of the fixed codes in REASONS. Notes stay in this
file's output only; importers keep the fixed reason text, never the note.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path, PureWindowsPath

DATA = Path("/root/gemma-agent/data/gemma-4-developer-agent")
DEFAULT_IMAGE = "sha256:21aee1f82d236c3e5fed5aee053bc7454713de6549fb6720d32bf465be395c43"
DEFAULT_PYTHON = Path("/root/gemma-agent/venvs/heldout-eval-20261029/bin/python")
GRADING_SELECTION = Path("/root/gemma-agent/insight/grading-current.json")
LABEL = "community-regrade.owner"
TIMEOUT = 300
MAX_JOBS = 8
OFFLINE_ENV = {"LITELLM_LOCAL_MODEL_COST_MAP": "True", "HF_HUB_OFFLINE": "1", "OTEL_SDK_DISABLED": "true",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}

# Container hardening, added to the organiser's own settings for every grading container.
PIDS_LIMIT = 1024
CAP_ADD = ()  # capabilities given back after dropping all; the 26-attempt check needed none
SECURITY_OPT = "no-new-privileges:true"
# nproc does not bind root in a container (the kernel exempts uid 0); pids_limit is the real cap.
ULIMITS = {"nofile": (8192, 8192), "nproc": (1024, 1024), "fsize": (1 << 30, 1 << 30), "core": (0, 0)}
DISK_CAP_GB = 10.0
DISK_POLL_SECONDS = 1.0
# The only container options the organiser's libraries pass (swegemma and adk_eval_core). Anything
# else (volumes, mounts, devices, privileged, host namespaces, capabilities, runtime) is refused.
ALLOWED_CREATE = {"command", "detach", "network_mode", "network_disabled", "mem_limit", "cpu_period",
                  "cpu_quota", "working_dir", "environment", "tty", "labels", "name", "stdin_open"}

# Task ids reach file names (snapshots, wheel folders). Review finding A5.
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")

# The only reasons a grade may carry outside this file. Each code fixes the verdict.
REASONS = {
    "resolved": "resolved",
    "not_resolved": "not resolved: the task's tests fail with the patch",
    "patch_does_not_apply": "not resolved: the agent patch does not apply",
    "test_patch_does_not_apply": "not resolved: the test patch does not apply after the agent patch",
    "empty_patch": "not resolved: empty patch, as in the organiser's metric",
    "patch_screened": "not graded: the patch uses an exit, test-runner or import trick (screened)",
    "invalid_id": "not graded: the task id has characters outside letters, digits, dot, dash and underscore",
    "unknown_task": "not graded: the task is unknown, ambiguous or for another repository",
    "missing_patch": "not graded: the patch file is missing",
    "patch_not_utf8": "not graded: the patch is not UTF-8 text",
    "input_too_large": "not graded: the patch is above the size limit",
    "missing_snapshot": "not graded: the repository snapshot is missing",
    "seal_unsupported": "not graded: the task's verified grading environment is not supported here",
    "no_test_spec": "not graded: the task has no test specification",
    "environment_broken": "not graded: the task's own reference fix does not pass either",
    "environment_setup_failed": "not graded: the grading environment could not be set up",
    "time_limit": "not graded: the tests or the grader hit the time limit",
    "hardening_failed": "not graded: a container safety setting could not be applied or checked",
    "grader_error": "not graded: the grader failed",
    "batch_deadline": "not graded: the cloud batch ended before this attempt",
    "vm_failed": "not graded: the cloud batch failed",
}
TRUE_REASONS = frozenset({"resolved"})
FALSE_REASONS = frozenset({"not_resolved", "patch_does_not_apply", "test_patch_does_not_apply", "empty_patch"})
NULL_REASONS = frozenset(REASONS) - TRUE_REASONS - FALSE_REASONS
_NOTE_REASONS = (  # for unknown verdicts, first match wins
    (r"^not graded: (container hardening|no grading container)", "hardening_failed"),
    (r"^patch file not found", "missing_patch"),
    (r"^patch is not UTF-8", "patch_not_utf8"),
    (r"^invalid task id", "invalid_id"),
    (r"^(unknown task|ambiguous task|task row rejected|task \S+ found, but for another repository)", "unknown_task"),
    (r"^snapshot ", "missing_snapshot"),
    (r"^(grading environment not verified|seal )", "seal_unsupported"),
    (r"^task has no test specification", "no_test_spec"),
    (r"^environment broken", "environment_broken"),
    (r"^environment setup failed", "environment_setup_failed"),
    (r"^(pytest stopped at the time limit|grader timed out)", "time_limit"),
)


def reason_code(resolved, note) -> str:
    """The fixed reason for a verdict and its note. The verdict decides the family."""
    note = str(note or "")
    if resolved is True:
        return "resolved"
    if resolved is False:
        if note.startswith("not resolved: the agent patch does not apply"):
            return "patch_does_not_apply"
        if note.startswith("not resolved: the test patch does not apply"):
            return "test_patch_does_not_apply"
        if note.startswith(("empty patch", "no patch")):
            return "empty_patch"
        return "not_resolved"
    for pattern, code in _NOTE_REASONS:
        if re.search(pattern, note):
            return code
    return "grader_error"


def reason_fits(resolved, code) -> bool:
    """True when a reason code belongs to the verdict."""
    if resolved is True:
        return code in TRUE_REASONS
    if resolved is False:
        return code in FALSE_REASONS
    return resolved is None and code in NULL_REASONS


def valid_id(value) -> bool:
    return isinstance(value, str) and bool(ID_RE.match(value))


# ----------------------------------------------------------------------------- helpers

def local_path(value) -> Path:
    """A path from the curator's index, made usable here (Windows drive and WSL share forms)."""
    text = str(value)
    m = re.match(r"^\\\\wsl(?:\.localhost|\$)\\[^\\]+\\(.*)$", text, re.I)
    if m:
        return Path("/" + m.group(1).replace("\\", "/"))
    if re.match(r"^[A-Za-z]:[\\/]", text) and os.name != "nt":
        win = PureWindowsPath(text)
        return Path("/mnt", win.drive[0].lower(), *win.parts[1:])
    return Path(text)


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def wheel_set_sha(folder: Path) -> str:
    """The competition project's wheel-set identity: sha256 of JSON [{name, sha256}] of sorted *.whl."""
    inventory = [{"name": p.name, "sha256": sha_file(p)} for p in sorted(Path(folder).glob("*.whl"))]
    return sha_bytes(json.dumps(inventory, sort_keys=True).encode())


def has_wheels(folder: Path) -> bool:
    try:
        return folder.is_dir() and any(n.endswith(".whl") for n in os.listdir(folder))
    except OSError:
        return False


def iter_jsonl(path: Path, strict: bool = True, skipped: list = None):
    """JSON lines. strict: a bad line stops the run (the curator's own queue). Not strict: bad
    lines, lines that are not objects and too deeply nested lines are skipped and counted."""
    with open(path, encoding="utf-8", errors="strict" if strict else "replace") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError) as exc:
                if strict:
                    raise SystemExit(f"{path}:{n}: not JSON ({type(exc).__name__})")
                if skipped is not None:
                    skipped.append(n)
                continue
            if not strict and not isinstance(row, dict):
                if skipped is not None:
                    skipped.append(n)
                continue
            yield row


def atomic_json(path: Path, value) -> None:
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(value, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def null(note: str) -> dict:
    return {"resolved": None, "note": note}


# ----------------------------------------------------------------------------- task sources

def find_task_files(source: Path) -> list:
    if source.is_file():
        return [source]
    if source.is_dir():
        found = [source / "tasks.jsonl"] if (source / "tasks.jsonl").is_file() else []
        for depth in ("*/tasks.jsonl", "*/*/tasks.jsonl", "*/*/*/tasks.jsonl"):
            found += sorted(p for p in source.glob(depth) if p.is_file())
        return list(dict.fromkeys(found))
    raise SystemExit(f"Task source not found: {source}")


def snapshot_present(folder: Path, iid: str, repo: str) -> bool:
    """Any of the forms the organiser's resolve_task_snapshot_paths accepts."""
    clean = (repo or "").replace("/", "__")
    names = [f"fallbacks/{iid}.tgz", f"{iid}.tgz", f"{iid}.tar.gz"]
    if any((folder / n).is_file() for n in names):
        return True
    base = any((folder / n).is_file() for n in (f"base_snapshots/base_{clean}.tgz", f"base_{clean}.tgz"))
    return base and any((folder / n).is_file() for n in (f"patches/{iid}.patch", f"{iid}.patch"))


class TaskIndex:
    """instance_id -> candidate task rows from every source, with their snapshot and wheel folders."""

    def __init__(self, sources, extra_snapshots, default_wheels, source_wheels=True):
        self.rows = {}
        self.extra_snapshots = [local_path(p) for p in extra_snapshots]
        self.default_wheels = local_path(default_wheels) if default_wheels else None
        self.source_wheels = source_wheels
        self.files = []
        self.skipped = []  # bad lines and rows with an invalid id: skipped, never a stop (A4)
        for source in sources:
            for tf in find_task_files(local_path(source)):
                self.files.append(tf)
                for row in iter_jsonl(tf, strict=False, skipped=self.skipped):
                    iid = row.get("instance_id")
                    if not valid_id(iid):
                        self.skipped.append(str(tf))
                        continue
                    raw = json.dumps(row, sort_keys=True, ensure_ascii=False)
                    self.rows.setdefault(iid, []).append({"row": row, "row_sha256": sha_bytes(raw.encode()),
                                                          "tasks_file": tf})

    def lookup(self, iid, repo):
        """(candidate, None) or (None, reason)."""
        cands = self.rows.get(iid) or []
        if repo:
            matching = [c for c in cands if (c["row"].get("repo") or "").lower() == repo.lower()]
            if cands and not matching:
                return None, f"task {iid} found, but for another repository ({cands[0]['row'].get('repo')})"
            cands = matching
        if not cands:
            return None, f"unknown task {iid}: not in any task source"
        distinct = {c["row_sha256"] for c in cands}
        if len({(c["row"].get("base_commit"), c["row"].get("test_patch")) for c in cands}) > 1:
            return None, f"ambiguous task {iid}: {len(distinct)} different rows in the task sources"
        return cands[0], None

    def snapshots_for(self, cand):
        row, folder = cand["row"], cand["tasks_file"].parent
        for d in [folder / "snapshots", folder] + self.extra_snapshots:
            if d.is_dir() and snapshot_present(d, row["instance_id"], row.get("repo")):
                return d
        return None

    def wheels_for(self, cand, snapshots):
        iid, folder = cand["row"]["instance_id"], cand["tasks_file"].parent
        order = []
        if self.source_wheels:  # off for strangers' task sources: wheels only from the curator (A8)
            order = [folder / "wheels" / iid, folder / "wheels", folder / "sandbox" / "wheels"]
            if snapshots is not None:
                order += [snapshots.parent / "wheels" / iid, snapshots.parent / "wheels"]
        if self.default_wheels:
            order += [self.default_wheels / iid, self.default_wheels]
        return next((d for d in order if has_wheels(d)), None)


# ----------------------------------------------------------------------------- seal specs

class Seals:
    """Per-task grading environments verified by the competition project (read-only)."""

    def __init__(self, root):
        self.root = root
        self.specs = {}
        self._wheel_sha = {}
        if root:
            for p in sorted((root / "seal-specs").glob("*.json")):
                spec = json.loads(p.read_text(encoding="utf-8"))
                self.specs[spec.get("task_id") or p.stem] = spec

    def environment(self, row):
        """None when no spec applies; else {..} or {"error": reason}."""
        spec = self.specs.get(row["instance_id"])
        if not spec or spec.get("repo") != row.get("repo") or spec.get("base_commit") != row.get("base_commit"):
            return None
        name = self.root.name
        if not spec.get("sealed"):
            return {"error": f"grading environment not verified for this task (seal {name}: "
                             f"{spec.get('unsealed_reason') or spec.get('seal_status')})"}
        if spec.get("grading_mode") or spec.get("grading_environments"):
            return {"error": f"seal {name} splits this task over several environments; not supported"}
        profile = spec.get("runtime_profile") or {}
        if profile.get("network_fixture"):
            return {"error": f"seal {name} needs the offline network fixture "
                             f"{profile['network_fixture']}; not supported"}
        wheels = Path(spec.get("wheel_dir") or "")
        if not has_wheels(wheels):
            return {"error": f"seal {name} wheel folder missing: {wheels}"}
        key = str(wheels)
        if key not in self._wheel_sha:
            self._wheel_sha[key] = wheel_set_sha(wheels)
        if self._wheel_sha[key] != spec.get("wheel_set_sha256"):
            return {"error": f"seal {name} wheel folder changed since it was verified: {wheels}"}
        env = dict(spec.get("environment_additions") or {})
        expected = spec.get("container_environment")
        if expected is not None and {"TEST_TMPDIR": "/tmp", **env} != expected:
            return {"error": f"seal {name} container environment differs from its additions"}
        return {"wheels": wheels, "env": env, "image": profile.get("image") or spec.get("image") or DEFAULT_IMAGE,
                "timeout": int(spec.get("timeout_seconds") or TIMEOUT), "profile": f"seal {name}"}


def default_seal_root():
    try:
        return Path(json.loads(GRADING_SELECTION.read_text())["seal_root"])
    except (OSError, ValueError, KeyError):
        return None


# ----------------------------------------------------------------------------- planning

def plan_attempt(line, index, seals, args):
    """A grading job for one queue line, or a finished result."""
    if not valid_id(line.get("instance_id")):
        return None, null("invalid task id")
    patch_path = local_path(line.get("patch_path") or "")
    if not line.get("patch_path") or not patch_path.is_file():
        return None, null(f"patch file not found: {line.get('patch_path')}")
    try:
        patch_text = patch_path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None, null("patch is not UTF-8 text")
    cand, why = index.lookup(line.get("instance_id"), line.get("repo"))
    if cand is None:
        return None, null(why)
    if not patch_text.strip():
        return None, {"resolved": False, "note": "empty patch: not resolved, as in the organiser's metric"}
    row = cand["row"]
    snapshots = index.snapshots_for(cand)
    if snapshots is None:
        return None, null(f"snapshot for {row['instance_id']} not found")
    env = seals.environment(row) if seals else None
    if env and env.get("error"):
        return None, null(env["error"])
    if env is None:
        # No wheels is valid (a task with no dependencies beyond the image). The reference check
        # turns failures into unknowns when missing wheels break the task.
        wheels = index.wheels_for(cand, snapshots)
        env = {"wheels": wheels, "env": {}, "image": args.image, "timeout": TIMEOUT,
               "profile": "organiser defaults" + ("" if wheels else ", no wheels"), "unsealed": True}
    return {"instance_id": row["instance_id"], "row": row, "row_sha256": cand["row_sha256"],
            "tasks_file": str(cand["tasks_file"]), "snapshots_dir": str(snapshots), "patch": str(patch_path),
            "patch_sha256": sha_bytes(patch_text.encode("utf-8")),
            "wheels_dir": str(env["wheels"]) if env["wheels"] else None,
            "env_additions": env["env"], "image": env["image"], "timeout": env["timeout"],
            "profile": env["profile"], "unsealed": bool(env.get("unsealed"))}, None


# ----------------------------------------------------------------------------- controller

class Runner:
    def __init__(self, args):
        self.args = args
        self.work = args.work

    def folder(self, key):
        return self.work / sha_bytes(key.encode())[:20]

    def run(self, job, key, reference=False):
        """Run one grading in a worker process. Returns a result dict with seconds."""
        d = self.folder(key)
        d.mkdir(parents=True, exist_ok=True)
        (d / "task.jsonl").write_text(json.dumps(job["row"], ensure_ascii=False) + "\n", encoding="utf-8")
        if reference:
            (d / "reference.patch").write_text(job["row"].get("patch") or "", encoding="utf-8")
        owner = "rg-" + uuid.uuid4().hex[:16]
        tmp = d / "tmp"
        wheels = job["wheels_dir"]
        if wheels is None:  # an explicit empty folder, so the organiser's fallback search finds nothing stray
            wheels = d / "no-wheels"
            wheels.mkdir(exist_ok=True)
        spec = {**{k: v for k, v in job.items() if k != "row"}, "wheels_dir": str(wheels),
                "key": key, "owner": owner, "dir": str(d),
                "task_file": str(d / "task.jsonl"), "tmp": str(tmp), "sandbox_dir": str(self.args.sandbox_dir),
                "submission_dir": str(self.args.submission_dir),
                "disk_cap_gb": getattr(self.args, "max_container_disk_gb", DISK_CAP_GB),
                "runtime": getattr(self.args, "runtime", None),
                "patch": str(d / "reference.patch") if reference else job["patch"]}
        for stale in ("result.json", "test.log", "containers.txt"):
            (d / stale).unlink(missing_ok=True)
        atomic_json(d / "job.json", spec)
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME")}
        env.update(OFFLINE_ENV, TMPDIR=str(tmp), KAGGLE_SANDBOX_DIR=str(self.args.sandbox_dir))
        cmd = [str(self.args.python), "-B", str(Path(__file__).resolve()), "--worker", str(d / "job.json")]
        began = time.monotonic()
        limit = worker_limit(getattr(self.args, "worker_memory_gb", 0))
        with open(d / "worker.log", "w") as log:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    env=env, cwd=str(d), start_new_session=True, preexec_fn=limit)
            try:
                code = proc.wait(timeout=self.args.worker_timeout)
                timed_out = False
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                code, timed_out = proc.wait(timeout=60), True
        seconds = round(time.monotonic() - began, 1)
        removed = remove_owned_containers(owner)
        shutil.rmtree(tmp, ignore_errors=True)
        if timed_out:
            result = null(f"grader timed out after {self.args.worker_timeout} s")
        elif (d / "result.json").is_file():
            result = json.loads((d / "result.json").read_text())
        else:
            tail = (d / "worker.log").read_text(errors="replace")[-300:].strip().replace("\n", " | ")
            result = null(f"grader worker exited {code} without a result: {tail}")
        if removed is None:
            result["note"] = result.get("note", "") + "; container cleanup could not be verified"
        result["seconds"] = seconds
        return result


def worker_limit(memory_gb):
    """A preexec function that caps a worker's address space (A8), or None. Linux only: an
    unbounded test output read into the worker then ends that worker, never the machine."""
    if not memory_gb or os.name != "posix":
        return None
    size = int(float(memory_gb) * 2 ** 30)

    def apply():
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (size, size))
    return apply


def runtime_problem(runtime, run=subprocess.run):
    """Why Docker cannot give containers this runtime, or None. Fail closed: no runtime list, no run."""
    res = run(["docker", "info", "--format", "{{json .Runtimes}}"], capture_output=True, text=True)
    if res.returncode != 0:
        return "docker info failed"
    try:
        runtimes = json.loads(res.stdout or "null")
    except ValueError:
        return "docker info gave no runtime list"
    if not isinstance(runtimes, dict) or runtime not in runtimes:
        return f"Docker has no runtime named {runtime}"
    return None


def remove_owned_containers(owner):
    """Remove only containers this run labelled. Returns the count, or None when docker failed."""
    res = subprocess.run(["docker", "ps", "-aq", "--filter", f"label={LABEL}={owner}"],
                         capture_output=True, text=True)
    if res.returncode != 0:
        return None
    ids = res.stdout.split()
    if ids:
        rm = subprocess.run(["docker", "rm", "-f"] + ids, capture_output=True, text=True)
        if rm.returncode != 0:
            return None
    return len(ids)


def preflight(args):
    if shutil.which("docker") is None:
        raise SystemExit("docker not found")
    res = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", args.image],
                         capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"grading image {args.image} is not present in the local Docker daemon")
    if args.image.startswith("sha256:") and res.stdout.strip() != args.image:
        raise SystemExit(f"image {args.image} resolves to {res.stdout.strip()}")
    if getattr(args, "runtime", None):
        problem = runtime_problem(args.runtime)
        if problem:
            raise SystemExit(f"{problem}; nothing is graded without it")
    probe = subprocess.run([str(args.python), "-B", "-c",
                            "import importlib.metadata as m, swegemma.harness.verification, adk_submission, docker; "
                            "print(m.version('swegemma'), m.version('adk_submission'))"],
                           capture_output=True, text=True, env={**os.environ, **OFFLINE_ENV})
    if probe.returncode != 0:
        raise SystemExit(f"{args.python} cannot import the organiser's grader: {probe.stderr.strip()[-400:]}")
    if not (args.sandbox_dir / "setup.py").is_file():
        raise SystemExit(f"organiser sandbox/setup.py not found in {args.sandbox_dir}")
    args.work.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(args.work).free / 2 ** 30
    if free < args.min_free_gb:
        raise SystemExit(f"only {free:.0f} GB free under {args.work}; need {args.min_free_gb}")
    return probe.stdout.split()


def image_present(image, cache):
    if image not in cache:
        res = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                             capture_output=True, text=True)
        cache[image] = res.returncode == 0 and (not image.startswith("sha256:") or res.stdout.strip() == image)
    return cache[image]


def output_line(key, result, test_sha):
    resolved = result.get("resolved")
    return {"attempt_key": key, "resolved": resolved, "reason": reason_code(resolved, result.get("note")),
            "note": result.get("note", ""), "test_log_sha256": test_sha, "seconds": result.get("seconds")}


def main_controller(args):
    if not 1 <= args.jobs <= MAX_JOBS:
        raise SystemExit(f"--jobs must be 1 to {MAX_JOBS}")
    versions = None if args.plan_only else preflight(args)
    if args.seal_root is None:
        seal_root = default_seal_root()
    else:
        seal_root = None if args.seal_root.lower() == "none" else local_path(args.seal_root)
    seals = Seals(seal_root) if seal_root and (seal_root / "seal-specs").is_dir() else None
    index = TaskIndex(args.tasks, args.snapshots, args.wheels, source_wheels=not args.no_source_wheels)
    queue = list(iter_jsonl(local_path(args.queue)))
    done = set()  # keys with a true or false verdict in OUT; unknowns are tried again
    if args.out.exists() and not args.redo:
        done = {r.get("attempt_key") for r in iter_jsonl(args.out) if r.get("resolved") is not None}
    grader = f"swegemma {versions[0]}" if versions else "swegemma (not checked)"
    print(f"{len(queue)} queued, {len(done)} already in {args.out}; {len(index.files)} task files, "
          f"{len(index.skipped)} bad task lines skipped; seal: {seal_root if seals else 'none'}; grader: {grader}; "
          f"runtime: {args.runtime or 'default'}", flush=True)
    runner = Runner(args)
    out_lock = threading.Lock()
    images = {}
    counts = {"true": 0, "false": 0, "null": 0}

    def write(key, result):
        test_log = runner.folder(key) / "test.log"
        test_sha = sha_file(test_log) if result.get("graded") and test_log.is_file() else None
        line = output_line(key, result, test_sha)
        counts[json.dumps(line["resolved"])] += 1
        with out_lock:
            with open(args.out, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        # Progress shows a key hash and the fixed reason: no contributed text reaches a log.
        print(json.dumps({"key": sha_bytes(key.encode())[:10], "resolved": line["resolved"],
                          "reason": line["reason"], "seconds": line["seconds"]}), flush=True)

    jobs = []
    for line in queue:
        key = line.get("attempt_key")
        if not key or key in done:
            continue
        job, result = plan_attempt(line, index, seals, args)
        if job and not image_present(job["image"], images):
            job, result = None, null(f"grading image {job['image']} is not present in the local Docker daemon")
        if job is None:
            if args.plan_only:
                print(json.dumps({"key": key, "planned": False,
                                  "reason": reason_code(result.get("resolved"), result.get("note"))}), flush=True)
            else:
                write(key, {**result, "seconds": 0.0})
            continue
        job["note_suffix"] = f"{grader}; {job['profile']}"
        jobs.append((key, job))
        if args.plan_only:
            print(json.dumps({"key": key, "planned": True, "instance_id": job["instance_id"],
                              "wheels": job["wheels_dir"], "snapshots": job["snapshots_dir"],
                              "env": job["env_additions"], "profile": job["profile"]}), flush=True)
    if args.plan_only:
        return 0

    reference = {}      # task row sha -> result of grading the task's own fix
    parked = {}         # task row sha -> [(key, result)] failures waiting for the reference check

    def need_check(job):
        return args.reference_check == "always" or (args.reference_check == "auto" and job["unsealed"])

    def apply_reference(key, result, ref):
        if ref.get("resolved") is True:
            return result
        why = ref.get("note") or "unknown"
        return {**result, "resolved": None,
                "note": f"environment broken: the task's reference fix does not resolve either ({why[:120]}); "
                        f"grader said: {result.get('note', '')[:120]}"}

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = {pool.submit(runner.run, job, key): ("attempt", key, job) for key, job in jobs}
        while pending:
            finished, _ = wait(pending, return_when=FIRST_COMPLETED)
            for fut in finished:
                kind, key, job = pending.pop(fut)
                try:
                    result = fut.result()
                except Exception as exc:  # noqa: BLE001 - a controller error is an unknown, never a verdict
                    result = null(f"controller error: {type(exc).__name__}: {exc}")
                if result.get("graded"):
                    result["note"] = f"{result['note']}; {job['note_suffix']}"
                # One reference check per task row and grading environment.
                rid = sha_bytes(json.dumps([job["row_sha256"], job["wheels_dir"], job["env_additions"],
                                            job["image"], job["timeout"]], sort_keys=True).encode())
                if kind == "reference":
                    reference[rid] = result
                    atomic_json(runner.folder(key) / "reference-result.json", result)
                    for pkey, presult in parked.pop(rid, []):
                        write(pkey, apply_reference(pkey, presult, result))
                    continue
                if result.get("resolved") is False and result.get("graded") and need_check(job):
                    if rid in reference:
                        write(key, apply_reference(key, result, reference[rid]))
                    else:
                        first = rid not in parked
                        parked.setdefault(rid, []).append((key, result))
                        if first:
                            ref_key = f"reference:{rid}"
                            cached = runner.folder(ref_key) / "reference-result.json"
                            if cached.is_file() and not args.redo:
                                reference[rid] = json.loads(cached.read_text())
                                for pkey, presult in parked.pop(rid, []):
                                    write(pkey, apply_reference(pkey, presult, reference[rid]))
                            else:
                                pending[pool.submit(runner.run, job, ref_key, True)] = ("reference", ref_key, job)
                    continue
                write(key, result)
    wall = time.monotonic() - started
    print(json.dumps({"graded": len(jobs), "resolved_true": counts["true"], "resolved_false": counts["false"],
                      "resolved_null": counts["null"], "reference_checks": len(reference),
                      "wall_seconds": round(wall, 1), "jobs": args.jobs}), flush=True)
    return 0


# ----------------------------------------------------------------------------- worker

def classify(res) -> dict:
    """The organiser's verdict in a few words. Grader and setup errors are unknown, not failures."""
    error = (getattr(res, "error", None) or getattr(res, "error_message", None) or "").strip()
    code = res.test_exit_code
    if res.resolved:
        return {"resolved": True, "note": "resolved"}
    if error.startswith("Failed to apply agent patch"):
        return {"resolved": False, "note": "not resolved: the agent patch does not apply"}
    if error.startswith("Failed to apply test_patch"):
        return {"resolved": False, "note": "not resolved: the test patch does not apply after the agent patch"}
    if error.startswith("Missing test specification"):
        return null("task has no test specification")
    if error.startswith("Evaluation error"):
        return null(f"grader error: {error[:200]}")
    out = res.test_output or ""
    if code in (124, 137):
        # The organiser's exec wraps pytest in `timeout -k 5s LIMIT`. A time limit depends on the machine.
        return null(f"pytest stopped at the time limit (exit {code})")
    if code == -1 and not re.search(r"\S", out.replace("STDOUT:", "").replace("STDERR:", "")):
        return null(f"pytest did not run (exit -1): {error[:160]}")
    summary = next((l.strip() for l in reversed(out.splitlines())
                    if re.search(r"\b(passed|failed|error|errors|no tests ran)\b", l)), "")
    return {"resolved": False, "note": f"not resolved (pytest exit {code}): {(error or summary)[:160]}"}


# ----------------------------------------------------------------------------- container guard

class HardeningError(RuntimeError):
    """A grading container could not be given, or did not get, the hardening settings."""


def _caps(values) -> list:
    return sorted({str(c).upper().removeprefix("CAP_") for c in (values or [])})


class ContainerGuard:
    """Gives every container the worker's grading creates the hardening settings, checks that
    Docker applied them before the container starts, and stops a container whose own files grow
    past the disk cap. Every refusal is kept in `problems`; the worker then grades nothing."""

    def __init__(self, owner, record=None, cap_add=CAP_ADD, disk_cap_gb=DISK_CAP_GB, poll=DISK_POLL_SECONDS,
                 runtime=None):
        self.owner, self.record = owner, record
        self.runtime = runtime or None  # e.g. runsc (gVisor): added to every container and checked
        self.cap_add = _caps(cap_add)
        self.disk_cap = int(float(disk_cap_gb) * 2 ** 30)
        self.poll = poll
        self.problems, self.created, self.verified, self.peak = [], [], set(), {}
        self._watched = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._client = None

    def fail(self, why: str) -> HardeningError:
        with self._lock:
            self.problems.append(why)
        return HardeningError(why)

    def create_kwargs(self, kwargs: dict) -> dict:
        """The organiser's create options plus the hardening settings; refuses anything else."""
        extra = sorted(set(kwargs) - ALLOWED_CREATE)
        if extra:
            raise self.fail(f"container option(s) not allowed: {', '.join(extra)}")
        mode = kwargs.get("network_mode")
        if mode not in (None, "none") or (mode != "none" and kwargs.get("network_disabled") is not True):
            raise self.fail(f"container network is not disabled (network_mode={mode!r})")
        out = dict(kwargs, labels={**(kwargs.get("labels") or {}), LABEL: self.owner},
                   pids_limit=PIDS_LIMIT, cap_drop=["ALL"], security_opt=[SECURITY_OPT],
                   ulimits=[{"name": n, "soft": s, "hard": h} for n, (s, h) in ULIMITS.items()])
        if self.cap_add:
            out["cap_add"] = list(self.cap_add)
        if self.runtime:
            out["runtime"] = self.runtime
        return out

    def host_config_problems(self, hc, volumes=None, network_disabled=False) -> list:
        """What is wrong with a container's HostConfig (as sent to Docker or as Docker reports it)."""
        hc = hc if isinstance(hc, dict) else {}
        p = []
        if volumes:
            p.append("volumes requested")
        if hc.get("PidsLimit") != PIDS_LIMIT:
            p.append(f"process limit is {hc.get('PidsLimit')!r}, not {PIDS_LIMIT}")
        if _caps(hc.get("CapDrop")) != ["ALL"]:
            p.append(f"capabilities not all dropped ({hc.get('CapDrop')!r})")
        if _caps(hc.get("CapAdd")) != self.cap_add:
            p.append(f"capabilities added: {hc.get('CapAdd')!r}")
        if not any(str(o).replace("=", ":") in (SECURITY_OPT, "no-new-privileges") for o in hc.get("SecurityOpt") or []):
            p.append("no-new-privileges is not set")
        got = {u.get("Name"): (u.get("Soft"), u.get("Hard")) for u in hc.get("Ulimits") or [] if isinstance(u, dict)}
        if got != ULIMITS:
            p.append(f"ulimits are {got}, not {ULIMITS}")
        if self.runtime and hc.get("Runtime") != self.runtime:
            p.append(f"runtime is {hc.get('Runtime')!r}, not {self.runtime}")
        if hc.get("Privileged"):
            p.append("privileged")
        for key in ("Binds", "Mounts", "VolumesFrom", "Devices", "DeviceRequests", "Tmpfs", "Links"):
            if hc.get(key):
                p.append(f"{key} is set (a host path, volume or device would reach the container)")
        mode = hc.get("NetworkMode")
        if not (mode == "none" or (network_disabled and mode in (None, "", "default", "bridge"))):
            p.append(f"network is not disabled (NetworkMode={mode!r})")
        for key in ("PidMode", "IpcMode", "UTSMode", "UsernsMode", "CgroupnsMode"):
            if str(hc.get(key) or "").startswith(("host", "container:")):
                p.append(f"{key} shares a namespace ({hc.get(key)})")
        return p

    def inspect_problems(self, attrs) -> list:
        """What is wrong with a created container, from `docker inspect`."""
        attrs = attrs if isinstance(attrs, dict) else {}
        cfg = attrs.get("Config") or {}
        p = self.host_config_problems(attrs.get("HostConfig"), network_disabled=bool(cfg.get("NetworkDisabled")))
        if attrs.get("Mounts"):
            p.append("the container has mounts")
        if (cfg.get("Labels") or {}).get(LABEL) != self.owner:
            p.append("the container is missing this worker's label")
        if any(str(e).split("=", 1)[0] == "DOCKER_HOST" for e in cfg.get("Env") or []):
            p.append("DOCKER_HOST is in the container environment")
        return p

    def admit(self, api, cid: str) -> None:
        """Inspect a created container before it starts. Refuse and remove it when a setting is missing."""
        with self._lock:
            self.created.append(cid)
        if self.record:
            with open(self.record, "a") as f:
                f.write(f"{cid}\n")
        try:
            problems = self.inspect_problems(api.inspect_container(cid))
        except Exception as exc:  # noqa: BLE001 - an unreadable container is refused
            problems = [f"inspect failed: {type(exc).__name__}: {exc}"]
        if problems:
            try:
                api.remove_container(cid, force=True)
            except Exception:  # noqa: BLE001 - the controller removes labelled containers too
                pass
            raise self.fail(f"container {cid[:12]} refused before it started: " + "; ".join(problems))
        with self._lock:
            self.verified.add(cid)
        self.watch(cid)

    def install(self, collection_cls, api_cls) -> None:
        """Hook the Docker SDK the organiser's library calls: ContainerCollection.create (which
        ContainerCollection.run uses), APIClient.create_container and APIClient.exec_create."""
        import inspect
        guard = self
        orig_create, orig_api_create, orig_exec = (collection_cls.create, api_cls.create_container,
                                                   api_cls.exec_create)
        api_sig, exec_sig = inspect.signature(orig_api_create), inspect.signature(orig_exec)

        def create(coll, image=None, command=None, **kwargs):
            container = orig_create(coll, image, command, **guard.create_kwargs(kwargs))
            guard.admit(coll.client.api, container.id)
            return container

        def create_container(api, *a, **kw):
            args = api_sig.bind(api, *a, **kw).arguments
            problems = guard.host_config_problems(args.get("host_config"), args.get("volumes"),
                                                  bool(args.get("network_disabled")))
            if problems:
                raise guard.fail("container refused before creation: " + "; ".join(problems))
            return orig_api_create(api, *a, **kw)

        def exec_create(api, *a, **kw):
            if exec_sig.bind(api, *a, **kw).arguments.get("privileged"):
                raise guard.fail("privileged exec refused")
            return orig_exec(api, *a, **kw)

        collection_cls.create, api_cls.create_container, api_cls.exec_create = create, create_container, exec_create

    # -- disk watch: Docker Desktop ignores --storage-opt size, so a container's files are measured
    def watch(self, cid: str) -> None:
        with self._lock:
            self._watched.add(cid)
            self.peak.setdefault(cid, 0)
            start = self._thread is None
            if start:
                self._thread = threading.Thread(target=self._watch_loop, name="disk-watch", daemon=True)
        if start:
            self._thread.start()

    def _kill(self, cid):
        for call in (lambda: self._client.api.kill(cid), lambda: self._client.api.remove_container(cid, force=True)):
            try:
                call()
                return
            except Exception:  # noqa: BLE001
                continue

    def measure(self, cid):
        """SizeRw of one container: bytes, None when it is gone, or raises when not reported."""
        rows = self._client.api.containers(all=True, filters={"id": cid}, size=True)
        if not rows:
            return None
        size = rows[0].get("SizeRw")
        if not isinstance(size, int):
            raise HardeningError("Docker does not report the container's disk use")
        return size

    def _watch_loop(self):
        if self._client is None:
            import docker
            self._client = docker.from_env(timeout=60)
        while True:
            for cid in sorted(self._watched):
                try:
                    size = self.measure(cid)
                except HardeningError as exc:
                    self._kill(cid)
                    self.fail(f"container {cid[:12]} stopped: {exc}")
                    size = None
                except Exception:  # noqa: BLE001 - a daemon hiccup; the next poll tries again
                    continue
                with self._lock:
                    if size is None:
                        self._watched.discard(cid)
                        continue
                    self.peak[cid] = max(self.peak.get(cid, 0), size)
                if size > self.disk_cap:
                    self._kill(cid)
                    with self._lock:
                        self._watched.discard(cid)
                    self.fail(f"container {cid[:12]} wrote {size / 2 ** 30:.1f} GB, above the "
                              f"{self.disk_cap / 2 ** 30:.0f} GB cap; stopped")
            if self._stop.wait(self.poll):
                return

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def refusal(self):
        """The reason not to trust a verdict, or None."""
        if self.problems:
            return "not graded: container hardening failed: " + "; ".join(self.problems)[:400]
        if not self.verified:
            return "not graded: no grading container was created and checked"
        return None


async def grade(job) -> dict:
    import docker.api.client
    import docker.models.containers

    guard = ContainerGuard(job["owner"], Path(job["dir"]) / "containers.txt",
                           disk_cap_gb=job.get("disk_cap_gb", DISK_CAP_GB), runtime=job.get("runtime"))
    try:
        guard.install(docker.models.containers.ContainerCollection, docker.api.client.APIClient)
    except Exception as exc:  # noqa: BLE001 - no hooks, no grading
        return null(f"not graded: container hardening could not be installed: {type(exc).__name__}: {exc}")
    try:
        verdict = await _grade(job)
    except HardeningError:
        verdict = None
    finally:
        guard.stop()
    return settle(guard, verdict)


def settle(guard, verdict):
    """The worker's result: the grader's verdict only when every container was hardened and
    checked. A verdict without a checked container, or with any refusal, becomes unknown."""
    refusal = guard.refusal()
    if verdict is None:
        return null(refusal or "not graded: the grader returned nothing")
    if refusal and (guard.problems or verdict.get("resolved") is not None):
        return null(refusal)
    if guard.peak:
        verdict["container_disk_peak_mb"] = round(max(guard.peak.values()) / 2 ** 20, 1)
    return verdict


async def _grade(job) -> dict:
    from adk_submission import ModelRegistry
    from swegemma.budget import HarnessLimits
    from swegemma.config import EvalConfig
    from swegemma.deduplication import resolve_task_snapshot_paths
    from swegemma.harness.container_setup import ContainerSetupError
    from swegemma.harness.verification import verify_task
    from swegemma.models import load_tasks
    from swegemma.sandbox import ContainerConfig, ContainerManager

    task_file, snapshots = Path(job["task_file"]), Path(job["snapshots_dir"])
    tasks = load_tasks(task_file)
    if len(tasks) != 1 or tasks[0].instance_id != job["instance_id"]:
        return null("task row rejected by the organiser's task parser")
    task = tasks[0]
    snapshot, base, snap_patch = resolve_task_snapshot_paths(snapshots, task.instance_id, task.repo)
    if not (snapshot.is_file() or (base and snap_patch and base.is_file() and snap_patch.is_file())):
        return null(f"snapshot not found by the organiser's rule in {snapshots}")
    timeout = int(job["timeout"])
    results = Path(job["dir"]) / "results"
    results.mkdir(exist_ok=True)
    config = EvalConfig(tasks_path=task_file, snapshots_dir=snapshots, results_dir=results,
                        submission_dir=Path(job["submission_dir"]), models=ModelRegistry(), image=job["image"],
                        sandbox="docker", wheels_dir=Path(job["wheels_dir"]),
                        harness=HarnessLimits(command_timeout_seconds=timeout, verification_timeout_seconds=timeout))
    manager = ContainerManager(ContainerConfig(
        image=job["image"], reuse_containers=False, network_mode="none", timeout_seconds=timeout,
        mem_limit="4g", cpu_period=100000, cpu_quota=200000,
        environment={**ContainerConfig().environment, **job["env_additions"]}))
    patch = Path(job["patch"]).read_bytes().decode("utf-8")
    try:
        res = await verify_task(manager, config, task, snapshot, base_snapshot_path=base, patch_path=snap_patch,
                                agent_patch=patch, start_time=time.perf_counter())
    except ContainerSetupError as exc:
        return null(f"environment setup failed: {str(exc)[:200]}")
    finally:
        manager.cleanup_all()
    (Path(job["dir"]) / "test.log").write_text(res.test_output or "", encoding="utf-8")
    verdict = classify(res)
    verdict.update(graded=True, test_exit_code=res.test_exit_code,
                   error=(getattr(res, "error", None) or "")[:2000])
    return verdict


def main_worker(job_path: str) -> int:
    job = json.loads(Path(job_path).read_text())
    tmp = Path(job["tmp"])
    tmp.mkdir(parents=True, exist_ok=True)
    # One process, one attempt, one temporary folder: the organiser's wheel cache is keyed by a fixed name.
    os.environ["TMPDIR"] = str(tmp)
    tempfile.tempdir = str(tmp)
    os.environ["KAGGLE_SANDBOX_DIR"] = job["sandbox_dir"]
    try:
        result = asyncio.run(grade(job))
    except Exception as exc:  # noqa: BLE001 - a crash is an unknown, never a verdict
        result = null(f"grader crashed: {type(exc).__name__}: {str(exc)[:200]}")
    finally:
        tempfile.tempdir = None
        shutil.rmtree(tmp, ignore_errors=True)
    atomic_json(Path(job["dir"]) / "result.json", result)
    return 0


# ----------------------------------------------------------------------------- CLI

def main(argv=None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["--worker"]:
        return main_worker(argv[1])
    p = argparse.ArgumentParser(description="Regrade queued attempts with the organiser's verify_task.",
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--queue", required=True, help="JSONL from collect.py regrade-queue")
    p.add_argument("--tasks", action="append", required=True, help="tasks.jsonl file or folder (repeatable)")
    p.add_argument("--snapshots", action="append", default=[], help="extra snapshot folder (repeatable)")
    p.add_argument("--wheels", help="wheel folder used when a source has none (or holds <instance_id>/ folders)")
    p.add_argument("--out", required=True, type=Path, help="JSONL for collect.py regrade-import (appended)")
    p.add_argument("--work", type=Path, help="per-attempt logs and jobs (default: OUT.work)")
    p.add_argument("--jobs", type=int, default=2, help="grading containers at once (1 to 8, default 2)")
    p.add_argument("--python", type=Path, help="interpreter with swegemma and adk_submission")
    p.add_argument("--image", default=DEFAULT_IMAGE, help="sandbox image ID for tasks without a seal")
    p.add_argument("--sandbox-dir", type=Path, default=DATA / "sandbox", help="folder with the organiser's setup.py")
    p.add_argument("--submission-dir", type=Path, default=DATA / "sample_submission",
                   help="any submission folder; verify_task does not run it")
    p.add_argument("--seal-root", help="competition seal folder (default: the current one, 'none' to skip)")
    p.add_argument("--reference-check", choices=("auto", "always", "never"), default="auto")
    p.add_argument("--worker-timeout", type=int, default=1800, help="seconds per grading worker")
    p.add_argument("--min-free-gb", type=float, default=20)
    p.add_argument("--max-container-disk-gb", type=float, default=DISK_CAP_GB,
                   help=f"stop a grading container whose own files pass this size (default {DISK_CAP_GB:g})")
    p.add_argument("--runtime", help="Docker runtime every grading container must use (runsc for gVisor); "
                                     "the run refuses to start when Docker lacks it")
    p.add_argument("--no-source-wheels", action="store_true",
                   help="ignore wheel folders beside task sources; use only --wheels and seal wheels")
    p.add_argument("--worker-memory-gb", type=float, default=0,
                   help="address-space cap per grading worker in GB (Linux; 0: none)")
    p.add_argument("--redo", action="store_true",
                   help="grade every key again (default: skip keys with a true or false line in OUT)")
    p.add_argument("--plan-only", action="store_true", help="resolve tasks, snapshots and wheels; grade nothing")
    args = p.parse_args(argv)
    args.out = local_path(args.out)
    # Absolute: each worker runs with its own folder as the working directory.
    args.work = (local_path(args.work) if args.work else args.out.with_name(args.out.name + ".work")).absolute()
    if args.python is None:
        env_python = os.environ.get("REGRADE_PYTHON")
        args.python = Path(env_python) if env_python else DEFAULT_PYTHON if DEFAULT_PYTHON.exists() else Path(sys.executable)
    args.sandbox_dir, args.submission_dir = local_path(args.sandbox_dir), local_path(args.submission_dir)
    return main_controller(args)


if __name__ == "__main__":
    raise SystemExit(main())
