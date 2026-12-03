#!/usr/bin/env python3
"""Cloud grading of strangers' competition-task attempts (review findings A3 to A8, and the
attack-path review of 3 December 2026). Strangers' code never runs on the curator's PC.

How it works. Once a week (or when 5 new contributors wait) `pipeline.py daily` calls
pipeline_step(). It reads the store, screens each waiting patch at home (A3), packs the rest
into VM inputs (one contributor per VM, competition tasks only) and writes plan.json. Then
tools/vm/run-batch.ps1 creates one throwaway VM per input in the dedicated Google Cloud project,
with the input in instance metadata, waits for the results in guest attributes, and deletes the
VM. There is no network path between the PC and a VM. Back home the results are checked against
a strict format (only item indexes this VM was sent, only fixed reason codes) and imported with
regrade_kind = cloud-unverified-screened. Cards and reports are drawn at home from the store.

    python cloudgrade.py status  --root R          what waits, and whether a batch is due
    python cloudgrade.py run     --root R [--force] the same step pipeline.py daily runs
    python cloudgrade.py import  --root R --batch-dir D   import saved results again
    python cloudgrade.py claims  --root R          fixes behind rare or hardest claims that wait
                                                   for a human check (read their patches)
    python cloudgrade.py confirm-fix --root R KEY  record that a human read the patch: checked
    python cloudgrade.py build-validation ...      first-run.ps1: the curator's own test batch
    python cloudgrade.py compare --plan P ...      first-run.ps1: agreement and probe
    python cloudgrade.py tag TEXT                  the short hash logs show for a name
    python cloudgrade.py fingerprint               the grader code identity the image carries

Configuration: cloud-grading.json in the root. Without it, or with "enabled": false, nothing
runs (fail closed). Logs, summaries and verdicts carry counts, fixed reason codes and short
hashes only, never contributed text. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import math
import os
import re
import sqlite3
import sys
import unicodedata
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GV = _load("cg_grader_vm", HERE / "tools" / "vm" / "grader_vm.py")
RG = GV.RG
REASONS = RG.REASONS
ID_RE = RG.ID_RE
valid_id = RG.valid_id

KIND_CLOUD = "cloud-unverified-screened"  # recognition.py counts these fixes, but never as rare or hardest
KIND_CHECKED = "cloud-human-checked"
PLAN_SCHEMA = "community-grader-plan/1"
CONFIG_NAME = "cloud-grading.json"
STATE_NAME = "cloud-grading.json"   # under ROOT/state/
RETRY_REASONS = frozenset({"vm_failed", "batch_deadline"})  # tried again in a later batch
MAX_FAILURES = 2                    # a contributor whose batches failed this often waits for the curator
VM_HARD_MINUTES = 120               # Google deletes every grading VM after 2 hours (max-run-duration)
VM_PLAN_MINUTES = 110               # home stops waiting and deletes the VM before that
DEFAULTS = {
    "enabled": False, "project": "gemma-community-grader", "zone": "europe-west4-a",
    "image_family": "community-grader", "image": None, "machine_type": "e2-standard-8", "boot_disk_gb": 60,
    "network": "community-grader", "subnet": "community-grader-ew4", "service_account": None,
    "eur_per_hour": 0.32, "euro_cap_per_run": 15.0, "min_contributors": 5, "max_days": 7.0, "jobs": 4,
    "parallel": 3, "max_items_per_vm": 200, "max_vms_per_contributor": 5, "minutes_per_item": 2.0,
    "boot_minutes": 12.0, "curator": "jasonkrijgsman",
    "competition_index": r"C:\Users\jason\.gemma-gce\community-regrade\competition-index.json",
    "record_dir": r"C:\Users\jason\.gemma-gce\community-regrade",
}
NUMBERS = {"eur_per_hour", "euro_cap_per_run", "max_days", "minutes_per_item", "boot_minutes"}
INTEGERS = {"boot_disk_gb", "min_contributors", "jobs", "parallel", "max_items_per_vm", "max_vms_per_contributor"}

# Patch screen (A3). Added lines only, after NFKC normalisation (Python folds identifiers the same
# way). A hit grades the attempt unknown. It catches the common forms of the forged-pass tricks;
# obfuscated code can still pass, so cloud grades stay labelled unverified until a human checks
# the patch behind any rare or hardest claim.
SCREEN = (
    ("exit hook", r"\batexit\b"),
    ("hard exit", r"\bos\s*\.\s*_exit\b|(?<![\w.])_exit\s*\(|\bos\s*\.\s*(?:kill|abort|killpg)\b"),
    ("test runner internals", r"\b_pytest\b|\bpytest_[a-z_]+\b|\bpluggy\b|\bhookimpl\b|\bpytest\s*\.\s*(?:exit|main)\b"),
    ("test report", r"junit"),
    ("command line", r"\bsys\s*\.\s*(?:argv|orig_argv)\b"),
    ("module table", r"\bsys\s*\.\s*modules\b"),
    ("native code", r"\bctypes\b|\bcffi\b"),
    ("interpreter hooks", r"\bsys\s*\.\s*(?:settrace|setprofile|_getframe|excepthook|displayhook|meta_path|path_hooks"
                          r"|addaudithook|stdout\s*=|__stdout__)|\bbuiltins\b|__builtins__|\b__code__\b|\bgc\s*\.\s*get_ref"),
    ("dynamic code", r"(?<![\w.])(?:exec|eval|compile)\s*\(|\b__import__\b|\bimportlib\b"),
)
_SCREEN = [(name, re.compile(rx, re.I)) for name, rx in SCREEN]


class CloudError(RuntimeError):
    """A configuration or input problem the curator must fix. The step fails loudly."""


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    try:
        return datetime.datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def short_tag(text) -> str:
    """The short hash logs show instead of a contributed name (dataset ref, folder, owner)."""
    norm = str(text or "").strip().lower().replace("/", "__")
    return hashlib.sha256(norm.encode("utf-8", "surrogatepass")).hexdigest()[:10]


def write_json(path: Path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return default


# ----------------------------------------------------------------------------- screening

def screen_patch(text: str) -> list:
    """Names of the tricks a patch's added lines use; empty when none."""
    hits = []
    for line in text.splitlines():
        if line.startswith("GIT binary patch") or line.startswith("Binary files "):
            hits.append("binary patch")
            continue
        if not line.startswith("+") or line.startswith("+++ "):
            continue
        norm = unicodedata.normalize("NFKC", line[1:])
        hits += [name for name, rx in _SCREEN if rx.search(norm)]
    return sorted(set(hits))


# ----------------------------------------------------------------------------- configuration

def load_config(root: Path):
    """The curator's cloud-grading.json merged over the defaults; None when the file is missing."""
    path = Path(root) / CONFIG_NAME
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CloudError(f"{CONFIG_NAME} is not readable JSON ({type(exc).__name__})")
    if not isinstance(raw, dict):
        raise CloudError(f"{CONFIG_NAME} must hold one JSON object")
    unknown = sorted(set(raw) - set(DEFAULTS))
    if unknown:
        raise CloudError(f"{CONFIG_NAME} has unknown keys: {', '.join(unknown)}")
    cfg = dict(DEFAULTS, **raw)
    if not isinstance(cfg["enabled"], bool):
        raise CloudError("enabled must be true or false")
    for k in NUMBERS:
        if isinstance(cfg[k], bool) or not isinstance(cfg[k], (int, float)) or cfg[k] < 0:
            raise CloudError(f"{k} must be a number of at least 0")
    for k in INTEGERS:
        if isinstance(cfg[k], bool) or not isinstance(cfg[k], int) or cfg[k] < 1:
            raise CloudError(f"{k} must be a whole number of at least 1")
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", str(cfg["project"])):
        raise CloudError("project is not a Google Cloud project id")
    if not cfg["service_account"]:
        cfg["service_account"] = f"community-grader-runner@{cfg['project']}.iam.gserviceaccount.com"
    cfg["curator"] = str(cfg["curator"]).strip().lower()
    return cfg


def load_index(path) -> dict:
    """The image's competition index (home copy). Gradable tasks by index, unsupported ones apart."""
    try:
        doc = GV.load_index(Path(path))
    except (OSError, GV.Rejected) as exc:
        raise CloudError(f"competition index not readable ({type(exc).__name__}); run tools/vm/first-run.ps1")
    doc["by_id"] = {iid: (i, repo) for i, (iid, repo) in enumerate(doc["tasks"])}
    doc["unsupported_by_id"] = {u[0]: (u[1], u[2]) for u in doc.get("unsupported", [])}
    return doc


def code_fingerprint() -> str:
    """Identity of the grading code baked into the image (regrade.py and grader_vm.py)."""
    h = hashlib.sha256()
    for p in (HERE / "tools" / "regrade.py", HERE / "tools" / "vm" / "grader_vm.py"):
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:12]


def load_state(root: Path) -> dict:
    st = read_json(Path(root) / "state" / STATE_NAME, {}) or {}
    st.setdefault("failures", {})
    st.setdefault("batches", [])
    return st


def blocked_names(root: Path):
    try:
        lines = (Path(root) / "blocked.txt").read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {ln.split("#", 1)[0].strip().lower() for ln in lines} - {""}


# ----------------------------------------------------------------------------- store

def open_store(root: Path):
    path = Path(root) / "store" / "master.sqlite"
    if not path.is_file():
        return None
    con = sqlite3.connect(path)
    ensure_columns(con)
    return con


def ensure_columns(con):
    for table, col in (("attempts", "regrade_kind"), ("tasks", "reference_kind")):
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if have and col not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
    con.commit()


def owner_contributions(con, owner):
    return [k for (k,) in con.execute("SELECT key FROM contributions WHERE owner=?", (owner,))]


def waiting(con, index, curator, blocked):
    """owner -> attempts waiting for a cloud grade: competition tasks only, eligible, not curator,
    not blocked. Each row: (key, contribution, instance_id, repo, files json, bucket root)."""
    out = {}
    ids = set(index["by_id"]) | set(index["unsupported_by_id"])
    for key, ckey, iid, repo, files, owner, path, vtime, ref in con.execute(
            "SELECT a.key, a.contribution, a.instance_id, a.repo, a.files, c.owner, c.path, c.version_time, c.ref "
            "FROM attempts a JOIN contributions c ON c.key=a.contribution "
            "WHERE a.regrade_resolved IS NULL AND a.regrade_kind IS NULL "
            "AND (a.duplicate_of IS NULL OR a.collision IS NOT NULL) ORDER BY a.key"):
        owner = (owner or "").lower()
        if not owner or owner == curator or owner in blocked or str(ref or "").lower() in blocked:
            continue
        if iid not in ids:
            continue  # own tasks and other contributors' tasks: not graded in the cloud in this version
        w = out.setdefault(owner, {"rows": [], "first_time": vtime or "~"})
        w["rows"].append((key, ckey, iid, repo, files, path))
        w["first_time"] = min(w["first_time"], vtime or "~")
    return out


def decide(wait, config, state, now):
    """(due, why, owners oldest first). Never contributed text in why."""
    held = {o for o in wait if state["failures"].get(short_tag(o), 0) >= MAX_FAILURES}
    owners = sorted((o for o in wait if o not in held), key=lambda o: (wait[o]["first_time"], o))
    last = parse_iso(state.get("last_batch_utc"))
    days = None if last is None else (now - last).total_seconds() / 86400
    note = f" ({len(held)} held after {MAX_FAILURES} failed batches)" if held else ""
    if not owners:
        return False, f"no contributor waits for a cloud grade{note}", []
    since = "no batch yet" if days is None else f"{days:.1f} days since the last batch"
    if len(owners) >= config["min_contributors"] or days is None or days >= config["max_days"]:
        return True, f"{len(owners)} contributor(s) waiting, {since}{note}", owners
    return False, (f"{len(owners)} contributor(s) waiting, {since}; a batch needs "
                   f"{config['min_contributors']} or {config['max_days']:g} days{note}"), owners


def vm_minutes(n_items, config) -> float:
    return min(VM_PLAN_MINUTES, config["boot_minutes"] + math.ceil(n_items / config["jobs"]) * config["minutes_per_item"])


def vm_euros(minutes, config) -> float:
    return round(minutes / 60.0 * config["eur_per_hour"], 3)


def items_capacity(config) -> int:
    """Items one VM can grade within its planned time."""
    slots = max(1, int((VM_PLAN_MINUTES - config["boot_minutes"]) // max(config["minutes_per_item"], 0.01)))
    return max(1, min(config["max_items_per_vm"], slots * config["jobs"], GV.MAX_ITEMS))


def read_patch(files_json, bucket_root):
    """(text, None) or (None, reason) for an attempt's patch, read only inside its own bucket."""
    try:
        files = json.loads(files_json or "{}")
    except (ValueError, RecursionError):
        files = {}
    patch = files.get("patch") if isinstance(files, dict) else None
    if not isinstance(patch, str) or not patch:
        return None, "missing_patch"
    p = Path(patch)
    try:
        if p.is_symlink() or not p.is_file():
            return None, "missing_patch"
        p.resolve().relative_to(Path(bucket_root).resolve())
        if p.stat().st_size > GV.MAX_PATCH:
            return None, "input_too_large"
        data = p.read_bytes()
    except (OSError, ValueError):
        return None, "missing_patch"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "patch_not_utf8"


def triage(rows, index):
    """(home results {key: (resolved, reason)}, screened {key: [tricks]}, vm items [(key, task index, patch)])."""
    home, screened, items = {}, {}, []
    for key, _ckey, iid, repo, files, root in rows:
        if iid in index["unsupported_by_id"]:
            home[key] = (None, "seal_unsupported")
            continue
        ti, comp_repo = index["by_id"][iid]
        if repo and str(repo).lower() != comp_repo.lower():
            home[key] = (None, "unknown_task")
            continue
        text, why = read_patch(files, root)
        if why:
            home[key] = (None, why)
            continue
        if not text.strip():
            home[key] = (False, "empty_patch")
            continue
        hits = screen_patch(text)
        if hits:
            home[key] = (None, "patch_screened")
            screened[key] = hits
            continue
        items.append((key, ti, text))
    return home, screened, items


def pack_chunks(items, label_base, index_sha, capacity):
    """Split VM items into inputs that fit one VM: at most capacity items and Google's metadata limit."""
    chunks, cur, size = [], [], 0
    budget = int(GV.INPUT_TOTAL * 0.75 * 0.85)  # base64 grows by a third; keep a margin

    def flush():
        if cur:
            chunks.append(list(cur))
            cur.clear()
    for it in items:
        est = len(zlib.compress(it[2].encode("utf-8", "surrogatepass"), 6)) + 24
        if cur and (len(cur) >= capacity or size + est > budget):
            flush()
            size = 0
        cur.append(it)
        size += est
    flush()
    out = []
    for group in chunks:
        stack = [group]
        while stack:
            g = stack.pop(0)
            try:
                enc = GV.encode_input(f"{label_base}-{len(out) + 1}", index_sha, [(t, p) for _, t, p in g])
            except GV.Rejected:
                if len(g) == 1:
                    raise CloudError("one patch alone does not fit the VM input limit")
                stack[:0] = [g[:len(g) // 2], g[len(g) // 2:]]
                continue
            out.append({"label": f"{label_base}-{len(out) + 1}", "items": g, "chunks": enc[0], "sha": enc[1]})
    return out


# ----------------------------------------------------------------------------- results

def read_results(base: Path) -> dict:
    """The guest attributes run-batch.ps1 saved (or the serial port text). Raises GV.Rejected."""
    attrs = Path(str(base) + ".attributes.json")
    serial = Path(str(base) + ".serial.txt")
    if attrs.is_file():
        if attrs.stat().st_size > GV.MAX_ATTRIBUTES_TEXT:
            raise GV.Rejected("guest attributes are too large")
        return GV.parse_guest_attributes(attrs.read_text(encoding="utf-8", errors="strict"))
    if serial.is_file():
        with open(serial, encoding="utf-8", errors="replace") as f:
            return GV.parse_serial(f.read(5 * 2 ** 20))
    raise GV.Rejected("no results were saved")


def decode_vm(home, base: Path):
    """(codes, probe) for one VM after every check, or raises GV.Rejected."""
    attrs = read_results(base)
    codes, probe = GV.decode_results(attrs, home["batch"], len(home["keys"]))
    if not all(probe.get(k) for k in GV.PROBE_KEYS):
        raise GV.Rejected("the VM did not prove its isolation")
    return codes, probe


def import_codes(con, contributions, pairs, kind=KIND_CLOUD) -> tuple:
    """Write (key, resolved, reason) for one contributor. Only rows of these contributions change.
    Returns (written, left to retry)."""
    written = retry = 0
    marks = ",".join("?" * len(contributions)) or "''"
    for key, resolved, reason in pairs:
        if reason in RETRY_REASONS or not RG.reason_fits(resolved, reason):
            retry += 1
            continue
        val = None if resolved is None else int(bool(resolved))
        if key.startswith("task:"):
            cur = con.execute(f"UPDATE tasks SET reference_resolved=?, reference_note=?, reference_kind=? "
                              f"WHERE key=? AND contribution IN ({marks})",
                              (val, REASONS[reason], kind, key[5:], *contributions))
        else:
            cur = con.execute(f"UPDATE attempts SET regrade_resolved=?, regrade_note=?, regrade_kind=? "
                              f"WHERE key=? AND contribution IN ({marks})",
                              (val, REASONS[reason], kind, key, *contributions))
        written += cur.rowcount
    con.commit()
    return written, retry


def import_vm(con, home, base: Path) -> dict:
    """Validate one VM's results and import them. The home manifest decides which keys exist."""
    try:
        codes, _probe = decode_vm(home, base)
    except GV.Rejected as exc:
        return {"ok": False, "why": "rejected", "detail": str(exc)[:80]}
    pairs = [(k, r, c) for k, (r, c) in zip(home["keys"], codes)]
    written, retry = import_codes(con, home["contributions"], pairs)
    counts = {}
    for _r, c in codes:
        counts[c] = counts.get(c, 0) + 1
    return {"ok": True, "written": written, "retry": retry, "reasons": counts}


# ----------------------------------------------------------------------------- the step

def pipeline_step(root: Path, run, now=None, force=False, log=print) -> str:
    """pipeline.py's grade-cloud step. run(cmd) runs the batch script and raises on failure."""
    root = Path(root)
    now = now or now_utc()
    config = load_config(root)
    if config is None:
        return f"skipped: cloud grading is off (no {CONFIG_NAME} in the root)"
    if not config["enabled"]:
        return f"skipped: cloud grading is off (enabled is false in {CONFIG_NAME})"
    con = open_store(root)
    if con is None:
        return "skipped: no store yet"
    try:
        index = load_index(config["competition_index"])
        state = load_state(root)
        wait = waiting(con, index, config["curator"], blocked_names(root))
        due, why, owners = decide(wait, config, state, now)
        if not due and not force:
            return "skipped: " + why
        if not owners:
            return "skipped: " + why
        return run_batch(root, con, config, index, state, wait, owners, run, now, log)
    finally:
        con.close()


def run_batch(root, con, config, index, state, wait, owners, run, now, log):
    batch_id = now.strftime("%Y%m%dt%H%M%S")
    bdir = root / "state" / "cloud" / batch_id
    bdir.mkdir(parents=True, exist_ok=True)
    cap, capacity = float(config["euro_cap_per_run"]), items_capacity(config)
    vms, homes, spent, deferred, n_home = [], [], 0.0, 0, 0
    for oi, owner in enumerate(owners, 1):
        contributions = owner_contributions(con, owner)
        home, screened, items = triage(wait[owner]["rows"], index)
        if home:
            n_home += import_codes(con, contributions, [(k, r, c) for k, (r, c) in home.items()])[0]
        if screened:
            write_json(bdir / f"screened-{short_tag(owner)}.json", screened)  # curator only, never logged
        for chunk in pack_chunks(items, f"c{oi:02d}", index["sha256"], capacity)[:config["max_vms_per_contributor"]]:
            minutes = vm_minutes(len(chunk["items"]), config)
            eur = vm_euros(minutes, config)
            if spent + eur > cap:
                deferred += 1
                continue
            spent += eur
            n = len(vms) + 1
            files = {}
            for ci, text in enumerate(chunk["chunks"]):
                p = bdir / f"vm-{n:02d}.{GV.INPUT_KEY}{ci}.txt"
                p.write_text(text, encoding="ascii", newline="")
                files[f"{GV.INPUT_KEY}{ci}"] = str(p)
            h = {"label": chunk["label"], "owner_tag": short_tag(owner), "contributions": contributions,
                 "keys": [k for k, _, _ in chunk["items"]], "batch": chunk["sha"][:12]}
            write_json(bdir / f"vm-{n:02d}.home.json", dict(h, owner=owner))
            homes.append((n, owner, h))
            vms.append({"n": n, "label": chunk["label"], "name": f"cg-{batch_id}-{n:02d}",
                        "items": len(chunk["items"]), "minutes": minutes, "estimate_eur": eur,
                        "input_files": files, "input_chunks": len(chunk["chunks"]), "input_sha256": chunk["sha"],
                        "results": str(bdir / f"vm-{n:02d}")})
    summary = {"batch_id": batch_id, "contributors": len(owners), "home_results": n_home, "vms": len(vms),
               "deferred_vms": deferred, "estimate_eur": round(spent, 2), "cap_eur": cap}
    if not vms:
        write_json(bdir / "summary.json", summary)
        if deferred:
            return (f"skipped: refused: the first VM's estimate is above the EUR {cap:g} cap "
                    f"({deferred} VM(s) deferred); {n_home} grade(s) decided at home")
        return f"ran: {n_home} grade(s) decided at home, no VM needed"
    plan = make_plan(config, batch_id, vms, spent, bdir)
    plan_path = bdir / "plan.json"
    write_json(plan_path, plan)
    log(f"cloud batch {batch_id}: {len(vms)} VM(s) for {len(owners)} contributor(s), estimate EUR {spent:.2f} "
        f"(cap {cap:g}, absolute worst case EUR {plan['worst_case_eur']:.2f}); {deferred} VM(s) deferred")
    failure = None
    try:
        run(batch_command() + ["-Plan", str(plan_path), "-EuroCap", f"{cap:.2f}"])
    except Exception as exc:  # noqa: BLE001 - import what came back, then report the failure
        failure = exc
    results = {"ok": 0, "rejected": 0, "written": 0, "retry": 0}
    for n, owner, h in homes:
        res = import_vm(con, h, Path(bdir / f"vm-{n:02d}"))
        tag = short_tag(owner)
        if res["ok"]:
            results["ok"] += 1
            results["written"] += res["written"]
            results["retry"] += res["retry"]
            state["failures"].pop(tag, None)
        else:
            results["rejected"] += 1
            state["failures"][tag] = state["failures"].get(tag, 0) + 1
        write_json(bdir / f"vm-{n:02d}.outcome.json", res)
    state["last_batch_utc"] = iso(now)
    state["batches"] = (state["batches"] + [batch_id])[-20:]
    write_json(root / "state" / STATE_NAME, state)
    summary.update(results)
    write_json(bdir / "summary.json", summary)
    text = (f"batch {batch_id}: {results['ok']} of {len(vms)} VM(s) returned valid results, "
            f"{results['written']} grade(s) imported, {results['retry']} left for a later batch, "
            f"{n_home} decided at home; estimate EUR {spent:.2f} of the {cap:g} cap")
    if failure is not None:
        raise CloudError(f"the batch script failed ({type(failure).__name__}); {text}")
    return "ran: " + text


def batch_command():
    custom = os.environ.get("PIPELINE_CLOUD_CMD")
    if custom:
        return json.loads(custom)
    return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(HERE / "tools" / "vm" / "run-batch.ps1")]


def make_plan(config, batch_id, vms, spent, bdir):
    return {"schema": PLAN_SCHEMA, "batch_id": batch_id, "project": config["project"], "zone": config["zone"],
            "image_family": config["image_family"], "image": config["image"],
            "image_labels": {"code": code_fingerprint(), "index": load_index(config["competition_index"])["sha256"][:12]},
            "machine_type": config["machine_type"], "boot_disk_gb": config["boot_disk_gb"],
            "network": config["network"], "subnet": config["subnet"], "service_account": config["service_account"],
            "eur_per_hour": config["eur_per_hour"], "euro_cap": float(config["euro_cap_per_run"]),
            "estimate_eur": round(spent, 3),
            "worst_case_eur": round(len(vms) * VM_HARD_MINUTES / 60.0 * config["eur_per_hour"], 2),
            "parallel": config["parallel"], "record_dir": config["record_dir"], "batch_dir": str(bdir), "vms": vms}


def import_batch_dir(root: Path, bdir: Path) -> str:
    con = open_store(root)
    if con is None:
        raise CloudError("no store")
    try:
        ok = bad = 0
        for hp in sorted(Path(bdir).glob("vm-*.home.json")):
            h = read_json(hp)
            res = import_vm(con, h, Path(str(hp)[:-len(".home.json")]))
            ok, bad = ok + res["ok"], bad + (not res["ok"])
        return f"{ok} VM result(s) imported, {bad} rejected"
    finally:
        con.close()


# ----------------------------------------------------------------------------- first run: validation

def win_path(path: str) -> str:
    """A WSL /mnt/<drive>/... path as Windows writes it (the plan is read by PowerShell)."""
    m = re.match(r"^/mnt/([a-z])/(.*)$", str(path))
    return f"{m.group(1).upper()}:\\" + m.group(2).replace("/", "\\") if m else str(path)


def build_validation(queue: Path, index_path: Path, out_dir: Path, config_over: dict) -> dict:
    """The curator's own validation attempts on competition tasks as a one-VM plan (first-run.ps1)."""
    index = load_index(index_path)
    config = dict(DEFAULTS, **config_over)
    if not config.get("service_account"):
        config["service_account"] = f"community-grader-runner@{config['project']}.iam.gserviceaccount.com"
    keys, items, skipped = [], [], 0
    for line in RG.iter_jsonl(Path(queue)):
        iid = line.get("instance_id")
        if iid not in index["by_id"]:
            skipped += 1  # own tasks: out of scope for cloud grading in this version
            continue
        try:
            text = Path(line["patch_path"]).read_bytes().decode("utf-8")
        except (OSError, KeyError, UnicodeDecodeError):
            skipped += 1
            continue
        keys.append(line["attempt_key"])
        items.append((line["attempt_key"], index["by_id"][iid][0], text))
    if not items:
        raise CloudError("no competition attempts in the validation queue")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    chunks = pack_chunks(items, "validation", index["sha256"], GV.MAX_ITEMS)
    if len(chunks) != 1:
        raise CloudError("the validation set does not fit one VM")
    chunk = chunks[0]
    files = {}
    for ci, text in enumerate(chunk["chunks"]):
        p = out_dir / f"vm-01.{GV.INPUT_KEY}{ci}.txt"
        p.write_text(text, encoding="ascii", newline="")
        files[f"{GV.INPUT_KEY}{ci}"] = win_path(p)
    home = {"label": chunk["label"], "owner_tag": "curator", "contributions": [], "keys": keys,
            "batch": chunk["sha"][:12]}
    write_json(out_dir / "vm-01.home.json", home)
    minutes = vm_minutes(len(items), config)
    vm = {"n": 1, "label": chunk["label"], "name": f"cg-firstrun-{chunk['sha'][:8]}", "items": len(items),
          "minutes": minutes, "estimate_eur": vm_euros(minutes, config), "input_files": files,
          "input_chunks": len(chunk["chunks"]), "input_sha256": chunk["sha"], "results": win_path(out_dir / "vm-01")}
    plan = {"schema": PLAN_SCHEMA, "batch_id": "firstrun-" + chunk["sha"][:8], "project": config["project"],
            "zone": config["zone"], "image_family": config["image_family"], "image": config.get("image"),
            "image_labels": {"code": code_fingerprint(), "index": index["sha256"][:12]},
            "machine_type": config["machine_type"], "boot_disk_gb": config["boot_disk_gb"],
            "network": config["network"], "subnet": config["subnet"], "service_account": config["service_account"],
            "eur_per_hour": config["eur_per_hour"], "euro_cap": vm["estimate_eur"] + 0.01,
            "estimate_eur": vm["estimate_eur"],
            "worst_case_eur": round(VM_HARD_MINUTES / 60.0 * config["eur_per_hour"], 2),
            "parallel": 1, "record_dir": config["record_dir"], "batch_dir": win_path(out_dir), "vms": [vm]}
    write_json(out_dir / "plan.json", plan)
    print(f"validation plan: {len(items)} competition attempts on one VM ({skipped} other attempts are out of "
          f"scope), {minutes:g} planned minutes, estimate EUR {vm['estimate_eur']:.2f}")
    return plan


def expected_grades(path: Path) -> dict:
    out = {}
    for row in RG.iter_jsonl(Path(path), strict=False):
        key = row.get("attempt_key")
        val = row["recorded"] if "recorded" in row else row.get("resolved")
        if isinstance(key, str) and val in (True, False, None):
            out[key] = val
    return out


def compare(plan_path: Path, expected: Path, also: Path = None) -> int:
    """Validate the validation VM's results, print the probe and the agreement. 0 when valid."""
    bdir = Path(plan_path).parent
    home = read_json(bdir / "vm-01.home.json")
    try:
        codes, probe = GV.decode_results(read_results(bdir / "vm-01"), home["batch"], len(home["keys"]))
    except GV.Rejected as exc:
        print(f"FAIL results rejected: {exc}")
        return 2
    print("probe (all must be true):")
    for k in GV.PROBE_KEYS:
        print(f"  {k}: {probe[k]}")
    ok_probe = all(probe.values())
    for label, path in (("recorded grades", expected), ("the Kernreactor regrade", also)):
        if not path:
            continue
        exp = expected_grades(path)
        agree = sum(1 for k, (r, _c) in zip(home["keys"], codes) if k in exp and exp[k] == r)
        known = sum(1 for k in home["keys"] if k in exp)
        print(f"agreement with {label}: {agree} of {known}")
        for k, (r, c) in zip(home["keys"], codes):
            if k in exp and exp[k] != r:
                print(f"  differs: {k}: cloud {r} ({c}), expected {exp[k]}")
    return 0 if ok_probe else 3


# ----------------------------------------------------------------------------- human checks

def claims(root: Path) -> list:
    """Unchecked cloud fixes that would carry a rare or hardest claim once checked."""
    import recognition as R
    raw = R.read_store(Path(root) / "store" / "master.sqlite")
    for a in raw["attempts"]:
        a["checked"] = True  # count every fix, to see which claims rest on unchecked ones
    res = R.recognise(raw)
    con = sqlite3.connect(Path(root) / "store" / "master.sqlite")
    try:
        ensure_columns(con)
        kinds = dict(con.execute("SELECT key, regrade_kind FROM attempts"))
    finally:
        con.close()
    out = []
    for (klass, _tid, task), fa in res["first"].items():
        if not fa or fa["grade"] != 1 or kinds.get(fa["order"][3]) != KIND_CLOUD:
            continue
        if R.is_rare(res, klass, task) or R.hardest_candidate(res, klass, task):
            out.append(fa["order"][3])
    return sorted(set(out))


def confirm_fix(root: Path, key: str, note: str = "") -> str:
    con = open_store(root)
    if con is None:
        raise CloudError("no store")
    try:
        row = con.execute("SELECT regrade_resolved, regrade_kind FROM attempts WHERE key=?", (key,)).fetchone()
        if not row or row[1] != KIND_CLOUD or row[0] != 1:
            raise CloudError("that attempt is not an unchecked cloud fix")
        con.execute("UPDATE attempts SET regrade_kind=? WHERE key=?", (KIND_CHECKED, key))
        con.commit()
    finally:
        con.close()
    log = Path(root) / "store" / "fix-checks.jsonl"
    with open(log, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"attempt_key": key, "checked_utc": iso(now_utc()), "note": note}) + "\n")
    return "checked"


# ----------------------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("status", "run", "claims"):
        s = sub.add_parser(name)
        s.add_argument("--root", required=True)
        if name == "run":
            s.add_argument("--force", action="store_true", help="ignore the 5-contributor and 7-day rule (not the cap)")
    im = sub.add_parser("import")
    im.add_argument("--root", required=True)
    im.add_argument("--batch-dir", required=True)
    cf = sub.add_parser("confirm-fix")
    cf.add_argument("--root", required=True)
    cf.add_argument("key")
    cf.add_argument("--note", default="")
    bv = sub.add_parser("build-validation")
    bv.add_argument("--queue", required=True)
    bv.add_argument("--index", required=True)
    bv.add_argument("--out", required=True)
    bv.add_argument("--project", required=True)
    bv.add_argument("--zone", default=DEFAULTS["zone"])
    bv.add_argument("--service-account")
    bv.add_argument("--record-dir", default=DEFAULTS["record_dir"])
    cp = sub.add_parser("compare")
    cp.add_argument("--plan", required=True)
    cp.add_argument("--expected", required=True)
    cp.add_argument("--also")
    tg = sub.add_parser("tag")
    tg.add_argument("text")
    sub.add_parser("fingerprint", help="the grader code identity the image label must carry")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "tag":
            print(short_tag(a.text))
        elif a.cmd == "fingerprint":
            print(code_fingerprint())
        elif a.cmd == "status":
            root = Path(a.root)
            cfg = load_config(root)
            if cfg is None:
                print(f"cloud grading is off: no {CONFIG_NAME} in {root}")
                return 0
            con = open_store(root)
            if con is None:
                print("no store yet")
                return 0
            try:
                wait = waiting(con, load_index(cfg["competition_index"]), cfg["curator"], blocked_names(root))
            finally:
                con.close()
            due, why, _ = decide(wait, cfg, load_state(root), now_utc())
            print(f"enabled: {cfg['enabled']}; project {cfg['project']}; {'due' if due else 'not due'}: {why}; "
                  f"{sum(len(w['rows']) for w in wait.values())} attempt(s) waiting")
        elif a.cmd == "run":
            from subprocess import run as sp_run

            def runner(cmd):
                res = sp_run(cmd)
                if res.returncode != 0:
                    raise CloudError(f"batch script exited with {res.returncode}")
            print(pipeline_step(Path(a.root), runner, force=a.force))
        elif a.cmd == "import":
            print(import_batch_dir(Path(a.root), Path(a.batch_dir)))
        elif a.cmd == "claims":
            keys = claims(Path(a.root))
            print(f"{len(keys)} unchecked cloud fix(es) carry a rare or hardest claim. Read each patch, then "
                  "`cloudgrade.py confirm-fix --root ROOT KEY`. Keys (curator only):")
            for k in keys:
                print("  " + k)
        elif a.cmd == "confirm-fix":
            print(confirm_fix(Path(a.root), a.key, a.note))
        elif a.cmd == "build-validation":
            build_validation(Path(a.queue), Path(a.index), Path(a.out),
                             {"project": a.project, "zone": a.zone, "service_account": a.service_account,
                              "record_dir": a.record_dir})
        elif a.cmd == "compare":
            return compare(Path(a.plan), Path(a.expected), Path(a.also) if a.also else None)
    except CloudError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
