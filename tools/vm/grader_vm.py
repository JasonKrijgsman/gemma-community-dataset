#!/usr/bin/env python3
"""The grading VM's own program, and the wire format the home side shares with it.

There is no network path between the curator's PC and a grading VM (attack-path review,
3 December 2026). The VM has no SSH server, no external address, no service account and a
network that denies all traffic. Work goes in and results come out through Google's own
control plane:

* In: instance metadata. `cg-input-0`, `cg-input-1`, ... hold one base64 text of a gzip JSON
  document; `cg-input-info` holds "CHUNKS SHA256 DEADLINE". The document lists each item as
  [task index, patch text]. A task index points into competition-index.json in the image, so
  no task id, attempt key or username reaches the VM. Only competition tasks are graded.
* Out: guest attributes in namespace `cg` (and the same lines on serial port 1 as a fallback):
  `probe` (8 characters, 1 or 0), `r00`, `r01`, ... (two characters per item: verdict and
  reason letter, in item order) and `done` ("BATCH N SHA16 CHUNKS"). Nothing else. The home
  side accepts only these keys and only the reason letters below, and rejects a result whose
  item count differs from what it sent.

Commands
    grader_vm.py boot          on the VM at startup (systemd unit community-grader.service)
    grader_vm.py probe         print the isolation probe as JSON (VM)
    grader_vm.py make-index    at home in WSL: competition-index.json, the filtered tasks.jsonl,
                               the upload list and the image list for the image build
    grader_vm.py check-image   on the build VM: images, runtime, grader, seals, snapshots
    grader_vm.py self-test     on the build VM: grade two reference fixes under gVisor

Standard library only (Python 3.9 or newer). The grading itself is tools/regrade.py.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load_regrade():
    for cand in (HERE / "regrade.py", HERE.parent / "regrade.py"):
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("cg_regrade", cand)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod, cand
    raise SystemExit("regrade.py not found beside grader_vm.py or one folder up")


RG, REGRADE_PATH = _load_regrade()

# ----------------------------------------------------------------------------- wire format

INPUT_SCHEMA = "community-grader-input/1"
INDEX_SCHEMA = "community-grader-index/1"
INPUT_KEY = "cg-input-"          # cg-input-0, cg-input-1, ... and cg-input-info
INPUT_CHUNK = 200_000            # characters per metadata value (Google allows 256 KB per value)
INPUT_TOTAL = 400_000            # all input values (Google allows 512 KB of metadata per VM)
MAX_INPUT_JSON = 8 * 2 ** 20     # the decompressed document
MAX_ITEMS = 1000
MAX_PATCH = 2 ** 20              # bytes of one patch
NAMESPACE = "cg"
RESULT_CHUNK = 200               # characters per guest attribute value
MAX_RESULT_CHUNKS = 90
MAX_ATTRIBUTES_TEXT = 256 * 1024  # what the home side reads at most
VERDICT = {True: "1", False: "0", None: "-"}
VERDICT_OF = {v: k for k, v in VERDICT.items()}
LETTER = {"resolved": "R", "not_resolved": "f", "patch_does_not_apply": "a", "test_patch_does_not_apply": "t",
          "empty_patch": "e", "patch_screened": "s", "invalid_id": "i", "unknown_task": "u", "missing_patch": "m",
          "patch_not_utf8": "8", "input_too_large": "L", "missing_snapshot": "n", "seal_unsupported": "x",
          "no_test_spec": "z", "environment_broken": "b", "environment_setup_failed": "v", "time_limit": "T",
          "hardening_failed": "h", "grader_error": "g", "batch_deadline": "d", "vm_failed": "w"}
REASON_OF = {v: k for k, v in LETTER.items()}
assert set(LETTER) == set(RG.REASONS) and len(REASON_OF) == len(LETTER)
PROBE_KEYS = ("host_internet_blocked", "host_dns_blocked", "host_no_credentials", "container_network_none",
              "container_internet_blocked", "container_metadata_blocked", "container_gvisor", "docker_default_runsc")
RESULT_KEY_RE = re.compile(r"^r(\d\d)$")
VALUE_RE = {"state": re.compile(r"^(started|grading|done|failed)$"),
            "probe": re.compile(r"^[01]{%d}$" % len(PROBE_KEYS)),
            "done": re.compile(r"^([0-9a-f]{12}) (\d{1,4}) ([0-9a-f]{16}) (\d{1,2})$")}
CHUNK_RE = re.compile(r"^(?:[10-][A-Za-z0-9]){1,%d}$" % (RESULT_CHUNK // 2))
SERIAL_RE = re.compile(r"^CGRESULT ([a-z0-9]{1,8}) ([ -~]{1,%d})$" % RESULT_CHUNK)


class Rejected(ValueError):
    """Input or results that do not follow the wire format. Never partly trusted."""


def sha_hex(data) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def index_fingerprint(tasks) -> str:
    return sha_hex(json.dumps(tasks, separators=(",", ":"), ensure_ascii=True))


def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise Rejected("duplicate key")
        out[k] = v
    return out


def _reject_constant(name):
    raise Rejected(f"number {name} not allowed")


def strict_json(text: str):
    try:
        return json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, Rejected):
            raise
        raise Rejected(f"not JSON ({type(exc).__name__})")


def encode_input(label: str, index_sha: str, items) -> tuple:
    """(metadata chunks, sha256 of their joined text) for [(task index, patch text), ...].
    Raises Rejected when the result does not fit Google's metadata limits."""
    doc = {"schema": INPUT_SCHEMA, "label": label, "index_sha256": index_sha,
           "items": [[int(t), str(p)] for t, p in items]}
    raw = json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    blob = base64.b64encode(gzip.compress(raw, compresslevel=9, mtime=0)).decode("ascii")
    if len(blob) > INPUT_TOTAL:
        raise Rejected(f"input is {len(blob)} characters, above {INPUT_TOTAL}")
    chunks = [blob[i:i + INPUT_CHUNK] for i in range(0, len(blob), INPUT_CHUNK)]
    return chunks, sha_hex(blob)


def parse_info(info: str) -> tuple:
    m = re.fullmatch(r"(\d{1,2}) ([0-9a-f]{64}) (\d{9,11})", (info or "").strip())
    if not m:
        raise Rejected("cg-input-info is malformed")
    return int(m.group(1)), m.group(2), int(m.group(3))


def decode_input(chunks, expected_sha: str, index_sha: str, n_tasks: int) -> dict:
    """The input document after every check: hash, size, schema, task indexes and patch sizes."""
    blob = "".join(chunks)
    if not blob or len(blob) > INPUT_TOTAL or sha_hex(blob) != expected_sha:
        raise Rejected("input chunks are missing, too large or changed")
    try:
        packed = base64.b64decode(blob.encode("ascii"), validate=True)
        z = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = z.decompress(packed, MAX_INPUT_JSON + 1)
    except (ValueError, zlib.error, UnicodeEncodeError):
        raise Rejected("input is not base64 gzip")
    if len(raw) > MAX_INPUT_JSON or z.unconsumed_tail:
        raise Rejected("input document is too large")
    try:
        doc = strict_json(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise Rejected("input document is not UTF-8")
    if not isinstance(doc, dict) or set(doc) != {"schema", "label", "index_sha256", "items"}:
        raise Rejected("input document has other keys")
    if doc["schema"] != INPUT_SCHEMA or doc["index_sha256"] != index_sha:
        raise Rejected("input schema or competition index differs from this image")
    if not isinstance(doc["label"], str) or not re.fullmatch(r"[a-z0-9-]{1,40}", doc["label"]):
        raise Rejected("input label is malformed")
    items = doc["items"]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise Rejected("input has no items or too many")
    for it in items:
        if (not isinstance(it, list) or len(it) != 2 or type(it[0]) is not int or not 0 <= it[0] < n_tasks
                or not isinstance(it[1], str) or len(it[1].encode("utf-8", "surrogatepass")) > MAX_PATCH):
            raise Rejected("an input item is malformed")
    return doc


def encode_results(batch: str, codes) -> dict:
    """Guest attribute key -> value for [(resolved, reason), ...] in item order. done comes last."""
    payload = "".join(VERDICT[r] + LETTER[c] for r, c in codes)
    chunks = [payload[i:i + RESULT_CHUNK] for i in range(0, len(payload), RESULT_CHUNK)]
    if len(chunks) > MAX_RESULT_CHUNKS:
        raise Rejected("too many items for the result attributes")
    out = {f"r{i:02d}": c for i, c in enumerate(chunks)}
    out["done"] = f"{batch} {len(codes)} {sha_hex(payload)[:16]} {len(chunks)}"
    return out


def encode_probe(probe: dict) -> str:
    return "".join("1" if probe.get(k) is True else "0" for k in PROBE_KEYS)


def decode_probe(text: str) -> dict:
    if not VALUE_RE["probe"].match(text or ""):
        raise Rejected("probe is malformed")
    return {k: c == "1" for k, c in zip(PROBE_KEYS, text)}


def check_attributes(attrs: dict) -> dict:
    """Only known keys with well-formed values."""
    if not isinstance(attrs, dict):
        raise Rejected("attributes are not a mapping")
    for k, v in attrs.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise Rejected("attribute is not text")
        m = RESULT_KEY_RE.match(k)
        if m:
            if int(m.group(1)) >= MAX_RESULT_CHUNKS or not CHUNK_RE.match(v):
                raise Rejected("result chunk is malformed")
        elif k in VALUE_RE:
            if not VALUE_RE[k].match(v):
                raise Rejected(f"attribute {k} is malformed")
        else:
            raise Rejected("unknown attribute")
    return attrs


def decode_results(attrs: dict, batch: str, n_sent: int) -> tuple:
    """([(resolved, reason), ...] for exactly n_sent items, probe dict). Raises Rejected."""
    check_attributes(attrs)
    done = VALUE_RE["done"].match(attrs.get("done", ""))
    if not done:
        raise Rejected("no done marker")
    got_batch, n, digest, n_chunks = done.group(1), int(done.group(2)), done.group(3), int(done.group(4))
    if got_batch != batch:
        raise Rejected("results belong to another batch")
    if n != n_sent:
        raise Rejected("item count differs from what was sent")
    keys = {f"r{i:02d}" for i in range(n_chunks)}
    if keys != {k for k in attrs if RESULT_KEY_RE.match(k)}:
        raise Rejected("result chunks are missing or extra")
    payload = "".join(attrs[f"r{i:02d}"] for i in range(n_chunks))
    if len(payload) != 2 * n_sent or sha_hex(payload)[:16] != digest:
        raise Rejected("results do not match their checksum")
    codes = []
    for i in range(n_sent):
        v, letter = payload[2 * i], payload[2 * i + 1]
        if v not in VERDICT_OF or letter not in REASON_OF:
            raise Rejected("unknown verdict or reason")
        resolved, reason = VERDICT_OF[v], REASON_OF[letter]
        if not RG.reason_fits(resolved, reason):
            raise Rejected("reason does not fit its verdict")
        codes.append((resolved, reason))
    probe = decode_probe(attrs["probe"]) if "probe" in attrs else {k: False for k in PROBE_KEYS}
    return codes, probe


def parse_guest_attributes(text: str) -> dict:
    """gcloud's JSON for get-guest-attributes, reduced to namespace cg. Strict."""
    if len(text) > MAX_ATTRIBUTES_TEXT:
        raise Rejected("guest attributes are too large")
    rows = strict_json(text.strip() or "[]")
    if not isinstance(rows, list):
        raise Rejected("guest attributes are not a list")
    out = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("namespace"), str):
            raise Rejected("guest attribute is malformed")
        if row["namespace"] != NAMESPACE:
            continue
        key, value = row.get("key"), row.get("value")
        if key in out:
            raise Rejected("duplicate guest attribute")
        out[key] = value
    return check_attributes(out)


def parse_serial(text: str) -> dict:
    """CGRESULT lines from serial port output. A key seen twice with different values is refused."""
    if len(text) > 4 * 2 ** 20:
        text = text[-4 * 2 ** 20:]
    out = {}
    for line in text.splitlines():
        line = line.rstrip("\r ")
        if not line.startswith("CGRESULT "):
            continue
        m = SERIAL_RE.match(line)
        if not m:
            raise Rejected("serial result line is malformed")
        key, value = m.group(1), m.group(2)
        if key in out and out[key] != value and key != "state":
            raise Rejected("serial result key repeats with another value")
        out[key] = value
    return check_attributes(out)


# ----------------------------------------------------------------------------- the VM itself

METADATA = "http://169.254.169.254/computeMetadata/v1/"  # by address: the VM's DNS is dead on purpose
STATE_DIR = Path("/var/lib/community-grader")
DATA = Path("/root/gemma-agent/data/gemma-4-developer-agent")
SEAL_ROOT = Path("/root/gemma-agent/runs/grading-seal-python312-image-recovery-20261022-merged")
VENV_PYTHON = Path("/root/gemma-agent/venvs/heldout-eval-20261029/bin/python")
INDEX_FILE = HERE / "competition-index.json"
IMAGES_FILE = HERE / "images.txt"
JOBS = 4
WORKER_TIMEOUT = 900
INTERNET_TARGETS = (("1.1.1.1", 443), ("8.8.8.8", 53), ("142.250.179.142", 443), ("199.36.153.8", 443),
                    ("151.101.1.69", 443))
CONTAINER_PROBE = r"""
import json, socket
def blocked(h, p):
    try:
        socket.create_connection((h, p), timeout=3).close()
        return False
    except OSError:
        return True
try:
    names = [n for _, n in socket.if_nameindex()]
except OSError:
    names = [ln.split(":")[0].strip() for ln in open("/proc/net/dev").read().splitlines()[2:]]
version = open("/proc/version").read()
print(json.dumps({"network_none": set(names) <= {"lo"},
                  "internet_blocked": all(blocked(h, p) for h, p in [("1.1.1.1", 443), ("8.8.8.8", 53)]),
                  "metadata_blocked": blocked("169.254.169.254", 80),
                  "gvisor": "4.4.0" in version}))
"""
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def metadata(path: str, timeout: float = 5.0) -> tuple:
    """(HTTP status, text) from the metadata server; status 0 when unreachable."""
    req = urllib.request.Request(METADATA + path, headers={"Metadata-Flavor": "Google"})
    try:
        with _opener.open(req, timeout=timeout) as r:
            return r.status, r.read(INPUT_TOTAL + 65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (OSError, ValueError):
        return 0, ""


def guest_put(key: str, value: str) -> bool:
    req = urllib.request.Request(f"{METADATA}instance/guest-attributes/{NAMESPACE}/{key}", data=value.encode(),
                                 method="PUT", headers={"Metadata-Flavor": "Google"})
    try:
        with _opener.open(req, timeout=10) as r:
            return 200 <= r.status < 300
    except (OSError, ValueError):
        return False


class Publisher:
    """Writes each result to the guest attributes and to serial port 1."""

    def __init__(self, put=guest_put, serial="/dev/ttyS0"):
        self.put_fn, self.serial = put, serial

    def put(self, key, value):
        ok = self.put_fn(key, value)
        line = f"CGRESULT {key} {value}\n"
        try:
            with open(self.serial, "a") as f:
                f.write(line)
        except OSError:
            pass
        print(line.strip(), flush=True)
        return ok

    def results(self, batch, codes):
        attrs = encode_results(batch, codes)
        for key in sorted(k for k in attrs if k != "done"):
            self.put(key, attrs[key])
        self.put("done", attrs["done"])


def tcp_blocked(host, port, timeout=4.0) -> bool:
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return False
    except OSError:
        return True


def dns_blocked(name="www.google.com", timeout=20.0) -> bool:
    box = {}

    def look():
        try:
            box["ok"] = bool(socket.getaddrinfo(name, 443))
        except OSError:
            box["ok"] = False
    t = threading.Thread(target=look, daemon=True)
    t.start()
    t.join(timeout)
    return not box.get("ok", False)


def no_credentials() -> bool:
    status, text = metadata("instance/service-accounts/")
    token_status, _ = metadata("instance/service-accounts/default/token")
    listed = [ln for ln in text.split() if ln.strip("/")]
    return status in (200, 404) and not listed and token_status in (403, 404)


def docker_out(*args, timeout=60) -> str:
    try:
        res = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return res.stdout.strip() if res.returncode == 0 else ""


def run_probe(image=None) -> dict:
    image = image or RG.DEFAULT_IMAGE
    probe = {"host_internet_blocked": all(tcp_blocked(h, p) for h, p in INTERNET_TARGETS),
             "host_dns_blocked": dns_blocked(), "host_no_credentials": no_credentials(),
             "docker_default_runsc": docker_out("info", "--format", "{{.DefaultRuntime}}") == "runsc"}
    cmd = ["docker", "run", "--rm", "--runtime=runsc", "--network=none", "--cap-drop=ALL",
           "--security-opt=no-new-privileges", "--pids-limit=256", "--memory=1g", image,
           "python3", "-I", "-c", CONTAINER_PROBE]
    inner = {}
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        last = (res.stdout.strip().splitlines() or ["{}"])[-1]
        inner = json.loads(last) if res.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        inner = {}
    for key, name in (("container_network_none", "network_none"), ("container_internet_blocked", "internet_blocked"),
                      ("container_metadata_blocked", "metadata_blocked"), ("container_gvisor", "gvisor")):
        probe[key] = inner.get(name) is True
    return probe


def load_index(path=INDEX_FILE) -> dict:
    doc = strict_json(Path(path).read_text(encoding="utf-8"))
    if (not isinstance(doc, dict) or doc.get("schema") != INDEX_SCHEMA
            or index_fingerprint(doc.get("tasks")) != doc.get("sha256")):
        raise Rejected("competition index is damaged")
    return doc


def remove_grading_containers():
    ids = docker_out("ps", "-aq", "--filter", f"label={RG.LABEL}").split()
    if ids:
        docker_out("rm", "-f", *ids, timeout=300)


def grade(doc, index, deadline, work=None, python=None, regrade=None) -> list:
    """[(resolved, reason), ...] in item order, through tools/regrade.py under gVisor."""
    items = doc["items"]
    codes = [(None, "batch_deadline")] * len(items)
    work = Path(work or STATE_DIR / "work")
    shutil.rmtree(work, ignore_errors=True)
    (work / "patches").mkdir(parents=True)
    queue = work / "queue.jsonl"
    with open(queue, "w", encoding="utf-8", newline="\n") as q:
        for i, (ti, patch) in enumerate(items):
            iid, repo = index["tasks"][ti]
            p = work / "patches" / f"{i:04d}.patch"
            p.write_bytes(patch.encode("utf-8", "surrogatepass"))
            q.write(json.dumps({"attempt_key": f"i{i}", "instance_id": iid, "repo": repo,
                                "competition_task": True, "patch_path": str(p)}) + "\n")
    out = work / "regrade.jsonl"
    cmd = [python or sys.executable, "-B", str(regrade or REGRADE_PATH), "--queue", str(queue),
           "--tasks", str(DATA / "tasks.jsonl"), "--out", str(out), "--work", str(work / "rg"),
           "--jobs", str(JOBS), "--runtime", "runsc", "--no-source-wheels", "--seal-root", str(SEAL_ROOT),
           "--worker-timeout", str(WORKER_TIMEOUT), "--worker-memory-gb", "4", "--min-free-gb", "5",
           "--reference-check", "never"]
    left = deadline - time.time() - 60
    if left < 120:
        return codes
    with open(work / "regrade.log", "w") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            proc.wait(timeout=left)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=60)
    remove_grading_containers()
    return merge_regrade_output(out, codes)


def merge_regrade_output(out: Path, codes: list) -> list:
    codes = list(codes)
    if not out.is_file():
        return codes
    for row in RG.iter_jsonl(out, strict=False):
        m = re.fullmatch(r"i(\d{1,4})", str(row.get("attempt_key")))
        if not m or int(m.group(1)) >= len(codes):
            continue
        resolved = row.get("resolved") if row.get("resolved") in (True, False) else None
        reason = row.get("reason")
        if not RG.reason_fits(resolved, reason):
            reason = RG.reason_code(resolved, row.get("note"))
        codes[int(m.group(1))] = (resolved, reason)
    return codes


def boot(publisher=None, fetch=metadata, index_path=INDEX_FILE, probe=run_probe, grader=grade) -> int:
    """Grade the batch in this VM's metadata once and publish the results. Idle without a batch."""
    status, text = fetch("instance/attributes/?recursive=true")
    try:
        attrs = json.loads(text) if status == 200 else {}
    except ValueError:
        attrs = {}
    if not isinstance(attrs, dict) or "cg-input-info" not in attrs:
        print("community-grader: no batch in the metadata; idle", flush=True)
        return 0
    pub = publisher or Publisher()
    pub.put("state", "started")
    try:
        n_chunks, sha, deadline = parse_info(attrs["cg-input-info"])
        chunks = [attrs.get(f"{INPUT_KEY}{i}") or "" for i in range(n_chunks)]
        index = load_index(index_path)
        doc = decode_input(chunks, sha, index["sha256"], len(index["tasks"]))
    except (Rejected, OSError) as exc:
        print(f"community-grader: input refused: {type(exc).__name__}", flush=True)
        pub.put("state", "failed")
        return 0
    result = probe()
    pub.put("probe", encode_probe(result))
    n = len(doc["items"])
    if not all(result.get(k) is True for k in PROBE_KEYS):
        codes = [(None, "vm_failed")] * n
    else:
        pub.put("state", "grading")
        try:
            codes = grader(doc, index, deadline)
        except Exception as exc:  # noqa: BLE001 - a crash is an unknown for every item, never a verdict
            print(f"community-grader: grading crashed: {type(exc).__name__}", flush=True)
            codes = [(None, "vm_failed")] * n
    pub.results(sha[:12], codes)
    pub.put("state", "done")
    return 0


# ----------------------------------------------------------------------------- image build helpers

def _snapshot_files(folder: Path, iid: str, repo: str) -> list:
    clean = (repo or "").replace("/", "__")
    names = [f"fallbacks/{iid}.tgz", f"{iid}.tgz", f"{iid}.tar.gz"]
    found = [folder / n for n in names if (folder / n).is_file()]
    if found:
        return found[:1]
    base = [folder / n for n in (f"base_snapshots/base_{clean}.tgz", f"base_{clean}.tgz") if (folder / n).is_file()]
    patch = [folder / n for n in (f"patches/{iid}.patch", f"{iid}.patch") if (folder / n).is_file()]
    return base[:1] + patch[:1] if base and patch else []


def make_index(tasks_path: Path, seal_root: Path, out_dir: Path) -> dict:
    """At home in WSL (read only): which competition tasks the image can grade, and what to upload."""
    tasks_path, seal_root, out_dir = Path(tasks_path), Path(seal_root), Path(out_dir)
    seals = RG.Seals(seal_root)
    spec_paths = {}
    for p in sorted((seal_root / "seal-specs").glob("*.json")):
        spec = json.loads(p.read_text(encoding="utf-8"))
        spec_paths[spec.get("task_id") or p.stem] = p
    snapshots = tasks_path.parent / "snapshots"
    gradable, unsupported, keep = [], [], []
    images, uploads = {RG.DEFAULT_IMAGE}, set()
    with open(tasks_path, "rb") as f:
        for raw in f:
            if not raw.strip():
                continue
            row = json.loads(raw)
            iid, repo = row.get("instance_id"), row.get("repo") or ""
            if not RG.valid_id(iid):
                continue
            env = seals.environment(row)
            files = _snapshot_files(snapshots, iid, repo)
            if env is None or env.get("error"):
                unsupported.append([iid, repo, "seal_unsupported"])
            elif not files:
                unsupported.append([iid, repo, "missing_snapshot"])
            else:
                gradable.append([iid, repo])
                keep.append(raw.rstrip(b"\r\n"))
                images.add(env["image"])
                uploads.update(str(x) for x in files)
                uploads.add(str(env["wheels"]))
                uploads.add(str(spec_paths[iid]))
    gradable.sort()
    venv_home = None
    for line in (VENV_PYTHON.parent.parent / "pyvenv.cfg").read_text().splitlines():
        if line.startswith("home"):
            venv_home = Path(line.split("=", 1)[1].strip()).parent
    for p in (tasks_path.parent / "sandbox", tasks_path.parent / "sample_submission", tasks_path.parent / "wheels",
              VENV_PYTHON.parent.parent, venv_home):
        if p is not None and p.exists():
            uploads.add(str(p))
    index = {"schema": INDEX_SCHEMA, "tasks": gradable, "unsupported": sorted(unsupported),
             "sha256": index_fingerprint(gradable), "source_tasks_sha256": RG.sha_file(tasks_path),
             "seal_root": str(seal_root)}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "competition-index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")
    with open(out_dir / "tasks.jsonl", "wb") as f:
        f.write(b"".join(line + b"\n" for line in keep))
    (out_dir / "upload-list.txt").write_text("".join(p.lstrip("/") + "\n" for p in sorted(uploads)), encoding="utf-8")
    (out_dir / "images.txt").write_text("".join(i + "\n" for i in sorted(images)), encoding="utf-8")
    print(f"index: {len(gradable)} gradable competition tasks, {len(unsupported)} not supported; "
          f"{len(images)} grading images; {len(uploads)} upload paths; index {index['sha256'][:12]}")
    return index


def check_image() -> int:
    """On the build VM, before the image is made. Every line PASS or FAIL."""
    failures = []

    def check(name, ok, detail=""):
        print(("PASS " if ok else "FAIL ") + name + (f": {detail}" if detail else ""), flush=True)
        if not ok:
            failures.append(name)

    try:
        index = load_index()
        check("competition index", True, f"{len(index['tasks'])} tasks")
    except (OSError, Rejected) as exc:
        check("competition index", False, type(exc).__name__)
        return 1
    rows = {}
    for row in RG.iter_jsonl(DATA / "tasks.jsonl", strict=False):
        rows[row.get("instance_id")] = row
    check("task rows match the index", sorted(rows) == [t[0] for t in index["tasks"]])
    for image in IMAGES_FILE.read_text().split():
        check(f"image {image[7:19]}", docker_out("image", "inspect", "--format", "{{.Id}}", image) == image)
    check("Docker default runtime is runsc", docker_out("info", "--format", "{{.DefaultRuntime}}") == "runsc")
    check("runsc registered", RG.runtime_problem("runsc") is None)
    probe = subprocess.run([str(VENV_PYTHON), "-B", "-c", "import importlib.metadata as m, swegemma.harness."
                            "verification, adk_submission, docker; print(m.version('swegemma'))"],
                           capture_output=True, text=True, env={**os.environ, **RG.OFFLINE_ENV})
    check("grader imports", probe.returncode == 0, probe.stdout.strip())
    seals, bad = RG.Seals(SEAL_ROOT), []
    for iid, _repo in index["tasks"]:
        env = seals.environment(rows.get(iid, {"instance_id": iid}))
        if env is None or env.get("error") or not _snapshot_files(DATA / "snapshots", iid, rows.get(iid, {}).get("repo")):
            bad.append(iid)
    check("seals and snapshots for every indexed task", not bad, f"{len(bad)} broken" if bad else "")
    smoke = subprocess.run(["docker", "run", "--rm", "--network=none", "--cap-drop=ALL",
                            "--security-opt=no-new-privileges", RG.DEFAULT_IMAGE, "python3", "-c",
                            "print(open('/proc/version').read())"], capture_output=True, text=True, timeout=300)
    check("a container runs under gVisor by default", smoke.returncode == 0 and "4.4.0" in smoke.stdout)
    sshd = shutil.which("sshd") or Path("/usr/sbin/sshd").exists()
    print(f"INFO sshd present: {bool(sshd)} (removed in the final build step)")
    return 1 if failures else 0


def self_test(count=2) -> int:
    """On the build VM: grade the reference fixes of a few indexed tasks under gVisor. All must pass."""
    index = load_index()
    rows = {r.get("instance_id"): r for r in RG.iter_jsonl(DATA / "tasks.jsonl", strict=False)}
    seals, picked, seen_images = RG.Seals(SEAL_ROOT), [], set()
    for ti, (iid, _repo) in enumerate(index["tasks"]):
        env = seals.environment(rows[iid])
        if env and not env.get("error") and env["image"] not in seen_images:
            picked.append((ti, rows[iid].get("patch") or ""))
            seen_images.add(env["image"])
        if len(picked) >= count:
            break
    doc = {"items": [[ti, patch] for ti, patch in picked]}
    codes = grade(doc, index, time.time() + 3600, work=STATE_DIR / "self-test")
    for (ti, _), (resolved, reason) in zip(picked, codes):
        print(("PASS " if resolved is True else "FAIL ") + f"reference fix of task index {ti}: {reason}", flush=True)
    return 0 if codes and all(r is True for r, _ in codes) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("boot")
    sub.add_parser("probe")
    mi = sub.add_parser("make-index")
    mi.add_argument("--tasks", type=Path, default=DATA / "tasks.jsonl")
    mi.add_argument("--seal-root", type=Path, default=SEAL_ROOT)
    mi.add_argument("--out-dir", type=Path, required=True)
    sub.add_parser("check-image")
    st = sub.add_parser("self-test")
    st.add_argument("--count", type=int, default=2)
    a = ap.parse_args(argv)
    if a.cmd == "boot":
        return boot()
    if a.cmd == "probe":
        print(json.dumps(run_probe(), indent=1))
        return 0
    if a.cmd == "make-index":
        make_index(a.tasks, a.seal_root, a.out_dir)
        return 0
    if a.cmd == "check-image":
        return check_image()
    return self_test(a.count)


if __name__ == "__main__":
    raise SystemExit(main())
