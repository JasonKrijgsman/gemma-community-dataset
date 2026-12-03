#!/usr/bin/env python3
"""Curator side: gather contributions, check them, merge them and build the release.

Standard library only. Runs where the Kaggle CLI is configured with the curator's account.

    python collect.py discover            list contribution datasets on Kaggle
    python collect.py fetch               download new or updated ones into inbox/, refusing one
                                          that is too big or too packed or would fill the drive
                                          (--allow-large OWNER/SLUG lifts the size cap for one)
    python collect.py ingest [DIR ...]    check and merge downloaded buckets into store/
    python collect.py resolve-collision FINGERPRINT --keep OWNER
                                          settle a copy held for review (OWNER or none)
    python collect.py regrade-queue       write the attempts to regrade with the official grader
                                          (of the curator's own, a fixed sample of 300)
    python collect.py regrade-import F    record regrade results (attempt_key, resolved)
    python collect.py report              one private report folder per contributor
    python collect.py export --out DIR    build the public and private release folders
    python collect.py approve-public OWNER [--revoke]
                                          after OWNER's public bucket passes pack.check, add
                                          OWNER and the SHA-256 of its SHA256SUMS to the local
                                          approvals/approvals.json; `python deliver.py approvals
                                          --yes` then versions the public approval list that
                                          `pack.py publish` reads

Identity. A contribution belongs to the Kaggle account that owns the dataset it came from.
fetch records the dataset ref (owner/slug) beside each download, and ingest keys everything
by that owner. A bucket whose contribution.json names anyone else is refused, and so is a
bucket without a recorded owner, unless the curator ingests his own test folders with
--local-owner.

Copies. Each attempt gets a fingerprint of its patch and trace content, normalised so that
renamed ids, file names, timestamps and whitespace do not hide a copy. When two owners hold
the same fingerprint, the owner whose Kaggle dataset version held it first keeps it in the
release; both go to store/collisions.jsonl and neither counts for recognition until
resolve-collision settles it. Kaggle keeps only the newest version of a contribution, so run
discover, fetch and ingest regularly: the store remembers the earliest version it saw.

Files stay where `fetch` put them. The store is an index (SQLite) that points at them.
"""
from __future__ import annotations

import argparse
import collections
import csv
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cloudgrade  # noqa: E402  (fixed reasons, id rule, short tags)
import pack  # noqa: E402
import recognition  # noqa: E402

HERE = Path.cwd()
INBOX = HERE / "inbox"
STORE = HERE / "store"
# The curator's local copy of the approval list; deliver.py's `approvals` step publishes it as
# the public dataset pack.APPROVALS_DATASET, which `pack.py publish` reads.
APPROVALS = HERE / "approvals" / pack.APPROVALS_FILE
STAMP = ".fetched.json"
# Contributions the curator never fetches again (one OWNER or OWNER/SLUG per line), e.g. after
# a malicious upload. discover and fetch both skip them.
BLOCKED = HERE / "blocked.txt"
REF_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
OWNER_RE = re.compile(r"^[A-Za-z0-9._-]+$")
NO_PATCH = "no patch: not resolved, as in the organiser's metric"
REPORT_PREFIX = "gemma4-report-"
# The curator's own runs were graded by the official grader when they ran. regrade-queue sends
# only this many of the curator's attempts (and of the reference fixes of the curator's tasks)
# to the grader again, as a check that the regrade agrees. The rest keep their recorded grade.
CURATOR_SAMPLE = 300
# A contribution is a stranger's download. fetch refuses one that would fill the drive (sizes in GiB).
MAX_DATASET_GB = 20.0      # Kaggle's size of one dataset; more only with --allow-large OWNER/SLUG
MAX_UNPACKED_GB = 40.0     # the uncompressed size of all archives in one download
MAX_RATIO = 100            # uncompressed size / zip size of one archive ...
RATIO_FLOOR_MB = 100       # ... checked when it unpacks to at least this much
MAX_ARCHIVE_FILES = 500_000
MIN_FREE_GB = 60.0         # free space the target drive keeps
FETCH_POLL_SECONDS = 2.0
GIB = 2 ** 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS contributions(
  key TEXT PRIMARY KEY, ref TEXT, bucket TEXT, version TEXT, path TEXT NOT NULL,
  kaggle_username TEXT, credit_name TEXT, team_name TEXT, co_author_ok INTEGER, contact_ok INTEGER,
  tool_version TEXT, created_utc TEXT, ingested_utc TEXT, counts TEXT,
  owner TEXT, origin TEXT, version_time TEXT, public_counts_ok INTEGER, affiliation TEXT, listed_ref TEXT);
CREATE TABLE IF NOT EXISTS runs(
  key TEXT PRIMARY KEY, contribution TEXT, run_id TEXT, model TEXT, model_kind TEXT,
  restricted INTEGER, package_key TEXT, adapter_key TEXT, meta TEXT);
CREATE TABLE IF NOT EXISTS attempts(
  key TEXT PRIMARY KEY, contribution TEXT, run_key TEXT, attempt_id TEXT, instance_id TEXT, repo TEXT,
  repeat TEXT, competition_task INTEGER, resolved INTEGER, regrade_resolved INTEGER, regrade_note TEXT,
  duration_seconds REAL, tool_calls INTEGER, llm_calls INTEGER, tokens_prompt INTEGER,
  tokens_completion INTEGER, steps INTEGER, files TEXT, duplicate_of TEXT,
  fingerprint TEXT, collision TEXT, models TEXT, model_class TEXT);
CREATE TABLE IF NOT EXISTS tasks(
  key TEXT PRIMARY KEY, instance_id TEXT, repo TEXT, base_commit TEXT, contribution TEXT,
  task_set TEXT, source TEXT, licence TEXT, row_path TEXT, snapshot TEXT,
  task_key TEXT, reference_resolved INTEGER, reference_note TEXT);
CREATE TABLE IF NOT EXISTS items(
  key TEXT PRIMARY KEY, kind TEXT, contribution TEXT, item_id TEXT, path TEXT, meta TEXT);
CREATE TABLE IF NOT EXISTS uploads(
  contribution TEXT, ref TEXT, date TEXT, description TEXT, status TEXT,
  public_score REAL, private_score REAL, PRIMARY KEY(contribution, ref));
CREATE TABLE IF NOT EXISTS fingerprints(
  fingerprint TEXT, owner TEXT, first_time TEXT, first_ref TEXT, PRIMARY KEY(fingerprint, owner));
CREATE TABLE IF NOT EXISTS collision_reviews(
  fingerprint TEXT PRIMARY KEY, keep_owner TEXT, note TEXT, at TEXT);
"""
# Columns added after the first stores were made; db() adds them to an older store.
ADDED = {"contributions": ["owner TEXT", "origin TEXT", "version_time TEXT", "public_counts_ok INTEGER",
                           "affiliation TEXT", "listed_ref TEXT"],
         "attempts": ["fingerprint TEXT", "collision TEXT", "models TEXT", "model_class TEXT",
                      "regrade_kind TEXT"],
         "tasks": ["task_key TEXT", "reference_resolved INTEGER", "reference_note TEXT", "reference_kind TEXT"]}
# Log lines name a contribution by a short hash, never by its owner, slug, folder or file names:
# AI agents read these logs (attack-path review C5). The hash of OWNER/SLUG: cloudgrade.py tag.
tag = cloudgrade.short_tag
INDEXES = """
CREATE INDEX IF NOT EXISTS attempts_task ON attempts(instance_id);
CREATE INDEX IF NOT EXISTS attempts_fingerprint ON attempts(fingerprint);
"""


def db():
    STORE.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(STORE / "master.sqlite")
    con.executescript(SCHEMA)
    for table, cols in ADDED.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col in cols:
            if col.split()[0] not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
    con.executescript(INDEXES)
    return con


def kaggle():
    cmd = os.environ.get("KAGGLE_CMD")
    if cmd:
        return cmd.split()
    exe = shutil.which("kaggle")
    return [exe] if exe else [sys.executable, "-m", "kaggle"]


def norm_time(value):
    """A Kaggle or ISO time as YYYY-MM-DDTHH:MM:SSZ (UTC), or None."""
    m = re.match(r"\s*(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?", str(value or ""))
    if not m:
        return None
    y, mo, d, h, mi, s = m.groups()
    return f"{y}-{mo}-{d}T{h}:{mi}:{s or '00'}Z"


def flag(v):
    """1, 0 or None from a yes/no answer in contribution.json."""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)) and v in (0, 1):
        return int(v)
    if isinstance(v, str) and v.strip().lower() in ("true", "yes", "y", "1"):
        return 1
    if isinstance(v, str) and v.strip().lower() in ("false", "no", "n", "0"):
        return 0
    return None


def write_lines(path: Path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))


# ----------------------------------------------------------------------------- Kaggle

def discover(extra_refs: Path | None):
    old = {r.get("ref"): r for r in (pack.read_json(INBOX / "refs.json", []) or []) if isinstance(r, dict)}
    refs = {}
    for page in range(1, 21):
        res = subprocess.run(kaggle() + ["datasets", "list", "--search", pack.COLLECTION, "--csv",
                                         "--page", str(page)], capture_output=True, text=True)
        if res.returncode != 0:
            sys.exit(res.stderr.strip() or "kaggle datasets list failed")
        rows = list(csv.DictReader(res.stdout.splitlines()))
        if not rows:
            break
        for r in rows:
            ref = r.get("ref", "")
            if pack.COLLECTION in ref and REF_RE.match(ref) and ref.lower() != pack.APPROVALS_DATASET.lower():
                refs[ref] = {"ref": ref, "lastUpdated": r.get("lastUpdated"), "via": "search",
                             "totalBytes": _int(r.get("totalBytes"))}
    # Private buckets shared with the curator do not show in search. Contributors post
    # their links in the forum thread; those refs go in this file, one per line.
    if extra_refs and extra_refs.exists():
        for line in extra_refs.read_text(encoding="utf-8").splitlines():
            ref = line.strip().replace("https://www.kaggle.com/datasets/", "").strip("/")
            if ref and not ref.startswith("#") and REF_RE.match(ref):
                refs.setdefault(ref, {"ref": ref, "lastUpdated": None, "via": "refs-file"})
    for ref in [x for x in refs if is_blocked(x)]:
        print(f"  blocked: dataset {tag(ref)} (in {BLOCKED.name})")
        del refs[ref]
    now = pack.now_utc()
    for ref, r in refs.items():
        r["owner"] = ref.split("/")[0].lower()
        r["first_seen_utc"] = (old.get(ref) or {}).get("first_seen_utc") or now
    INBOX.mkdir(parents=True, exist_ok=True)
    pack.write_json(INBOX / "refs.json", sorted(refs.values(), key=lambda r: r["ref"]))
    print(f"{len(refs)} contribution datasets. Wrote {INBOX / 'refs.json'}")


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def is_blocked(ref: str) -> bool:
    """True when blocked.txt names the dataset (OWNER/SLUG) or its owner."""
    try:
        lines = BLOCKED.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    names = {ln.split("#", 1)[0].strip().lower() for ln in lines} - {""}
    ref = ref.strip().lower()
    return ref in names or ref.split("/")[0] in names


class Refused(Exception):
    """A download fetch will not keep: too big, too packed, too many files, or no room."""


class Limits:
    """fetch's limits for one run. Sizes in GiB."""

    def __init__(self, max_dataset_gb=None, max_unpacked_gb=None, max_ratio=None, max_files=None,
                 min_free_gb=None, ratio_floor_mb=None):
        pick = lambda v, default: default if v is None else v  # noqa: E731 - module defaults, read now
        self.max_dataset = int(pick(max_dataset_gb, MAX_DATASET_GB) * GIB)
        self.max_unpacked = int(pick(max_unpacked_gb, MAX_UNPACKED_GB) * GIB)
        self.max_ratio = pick(max_ratio, MAX_RATIO)
        self.max_files = pick(max_files, MAX_ARCHIVE_FILES)
        self.min_free = int(pick(min_free_gb, MIN_FREE_GB) * GIB)
        self.ratio_floor = int(pick(ratio_floor_mb, RATIO_FLOOR_MB) * 2 ** 20)


def gb(n) -> str:
    return f"{n / GIB:.1f} GB"


def free_bytes(path: Path) -> int:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def check_free(path: Path, need: int, limits: Limits, what: str):
    free = free_bytes(path)
    if free - need < limits.min_free:
        raise Refused(f"{what} needs {gb(need)} and the drive has {gb(free)} free; "
                      f"it must keep {gb(limits.min_free)} free")


def tree_size(folder: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def kill_tree(proc):
    """Stop a download and everything it started (on Windows the Kaggle shim runs WSL)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.wait(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()


def download(ref: str, folder: Path, cap, limits: Limits) -> bool:
    """Run the Kaggle download into folder. Stops it when it passes cap (None: no cap) or when
    the drive falls below the free-space floor. False when the Kaggle CLI fails."""
    folder.mkdir(parents=True)
    extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    # The CLI's own lines name the dataset and its files: they stay out of the log (review C5).
    proc = subprocess.Popen(kaggle() + ["datasets", "download", "-d", ref, "-p", str(folder)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **extra)
    while True:
        try:
            code = proc.wait(timeout=FETCH_POLL_SECONDS)
        except subprocess.TimeoutExpired:
            code = None
        size = tree_size(folder)
        if cap is not None and size > cap:
            kill_tree(proc)
            raise Refused(f"the download passed the {gb(cap)} cap ({gb(size)} so far); "
                          f"pass --allow-large {ref} to fetch it")
        if free_bytes(folder) < limits.min_free:
            kill_tree(proc)
            raise Refused(f"the drive fell below {gb(limits.min_free)} free during the download")
        if code is not None:
            return code == 0


# Archive member names that Windows treats specially are refused: a colon (alternate data
# streams, drive letters), a name part ending in a dot or space, a reserved device name with or
# without extension, NUL or control characters, a backslash, or two members that are one file
# (or one folder) on a case-insensitive drive. A refusal logs a fixed reason code and a short
# hash of the member name, never the name itself: log text is read by AI agents.
WIN_RESERVED = ({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} |
                {p + d for p in ("COM", "LPT") for d in "0123456789¹²³"})
MEMBER_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f]")
SAFE_LABEL = re.compile(r"[A-Za-z0-9._-]{1,64}")


def name_hash(name) -> str:
    """Short hash of a contributed name, for log lines that must not quote it."""
    return hashlib.sha256(str(name).encode("utf-8", "backslashreplace")).hexdigest()[:12]


def member_name_problem(raw: str):
    """Reason code when an archive member name is unsafe on Windows, else None."""
    if MEMBER_CONTROL.search(raw):
        return "control-character"
    if "\\" in raw:
        return "backslash"
    if ":" in raw:
        return "colon"
    for part in raw.split("/"):
        if part in ("", ".", ".."):
            continue  # paths that leave the target are refused after resolving
        if part[-1] in ". ":
            return "trailing-dot-or-space"
        if part.split(".", 1)[0].rstrip(" ").upper() in WIN_RESERVED:
            return "reserved-name"
    return None


def archive_label(zpath: Path) -> str:
    """An archive's name for a log line when it is plain, else a short hash of it (a nested
    archive's name is a member name too)."""
    return zpath.name if SAFE_LABEL.fullmatch(zpath.name) else f"archive {name_hash(zpath.name)}"


def safe_extract(zpath: Path, target: Path, limits: Limits, budget: list) -> int:
    """Unpack one zip into target after checking its file count, total size, packing ratio,
    member names, paths and the free space. budget[0] is what the download may still unpack.
    Every member is counted as it is written, so a header that understates a size cannot slip past."""
    import zipfile
    import zlib
    label = archive_label(zpath)
    try:
        zf = zipfile.ZipFile(zpath)
    except (OSError, zipfile.BadZipFile) as exc:
        raise Refused(f"{label} is not a readable zip ({type(exc).__name__})")
    with zf:
        infos = zf.infolist()
        if len(infos) > limits.max_files:
            raise Refused(f"{label} holds {len(infos):,} files, more than {limits.max_files:,}")
        total = sum(i.file_size for i in infos)
        if total > budget[0]:
            raise Refused(f"{label} unpacks to {gb(total)}; one download may unpack at most "
                          f"{gb(limits.max_unpacked)}")
        packed = max(1, zpath.stat().st_size)
        if total >= limits.ratio_floor and total / packed > limits.max_ratio:
            raise Refused(f"{label} unpacks to {total / packed:.0f} times its size (at most "
                          f"{limits.max_ratio}); it looks like a zip bomb")
        check_free(target, total, limits, f"unpacking {label}")
        target.mkdir(parents=True, exist_ok=True)
        base = target.resolve()
        plan, spelling, kinds = [], {}, {}
        for info in infos:
            raw = info.orig_filename  # before zipfile cuts it at a NUL or turns \ into /
            code = member_name_problem(raw)
            if code:
                raise Refused(f"unsafe member name in {label}: {code} (name sha256 {name_hash(raw)})")
            try:
                p = (base / info.filename).resolve()
            except (OSError, ValueError):
                p = None
            if p is None or (p != base and base not in p.parents):
                raise Refused(f"unsafe path in {label}: leaves-target (name sha256 {name_hash(raw)})")
            rel = p.relative_to(base).parts
            for i in range(1, len(rel) + 1):  # one spelling per file or folder, whatever the case
                exact = "/".join(rel[:i])
                if spelling.setdefault(exact.casefold(), exact) != exact:
                    code = "case-collision"
            key = "/".join(rel).casefold()
            if not code and rel and key in kinds and not (kinds[key] and info.is_dir()):
                code = "duplicate-name"
            if code:
                raise Refused(f"unsafe member name in {label}: {code} (name sha256 {name_hash(raw)})")
            if rel:
                kinds[key] = kinds.get(key, True) and info.is_dir()
            plan.append((info, p))
        written = 0
        for info, p in plan:
            if info.is_dir():
                p.mkdir(parents=True, exist_ok=True)
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            n = 0
            h = name_hash(info.orig_filename)
            try:
                with zf.open(info) as src, open(p, "wb") as out:
                    for block in iter(lambda: src.read(1 << 20), b""):
                        n += len(block)
                        if n > info.file_size or written + n > budget[0]:
                            raise Refused(f"{label}: a member is larger than its zip header says (name sha256 {h})")
                        out.write(block)
            except (OSError, EOFError, RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error) as exc:
                raise Refused(f"{label}: cannot unpack a member: {type(exc).__name__} (name sha256 {h})")
            written += n
        budget[0] -= written
        return written


def unpack_download(download_dir: Path, incoming: Path, limits: Limits):
    """Kaggle's download is <slug>.zip: unpack it into incoming (what --unzip did), then the
    folders inside it. Anything else the CLI left is moved over as it is."""
    budget = [limits.max_unpacked]
    incoming.mkdir(parents=True, exist_ok=True)
    for item in sorted(download_dir.iterdir()):
        if item.is_file() and item.suffix.lower() == ".zip":
            safe_extract(item, incoming, limits, budget)
            item.unlink()
        else:
            shutil.move(str(item), str(incoming / item.name))
    unzip_nested(incoming, limits, budget)


REFUSAL_CODES = (("Kaggle lists it at", "dataset-too-large"), ("the download passed the", "download-too-large"),
                 ("must keep", "no-room"), ("fell below", "no-room"), ("not a readable zip", "not-a-zip"),
                 ("files, more than", "too-many-files"), ("may unpack at most", "unpacks-too-large"),
                 ("zip bomb", "zip-bomb"), ("unsafe member name", "unsafe-member-name"),
                 ("unsafe path", "unsafe-path"), ("larger than its zip header", "header-understates-size"),
                 ("cannot unpack", "cannot-unpack"))


def refusal_code(reason: str) -> str:
    """A fixed code for a refusal, for log lines (the full reason goes to inbox/refused.jsonl)."""
    return next((code for words, code in REFUSAL_CODES if words in reason), "refused")


def fetch(limits: Limits | None = None, allow_large=()):
    """Download new or updated contributions. A refused one keeps its previous copy. The log line
    is `  refused: dataset TAG: CODE` (pipeline.py puts it in the run summary); the dataset ref and
    the full reason go to inbox/refused.jsonl, which only the curator reads."""
    limits = limits or Limits()
    allowed = {a.strip().lower() for a in allow_large or ()}
    refs = pack.read_json(INBOX / "refs.json", []) or []
    refused = []
    for r in refs:
        ref = r.get("ref") or ""
        if not REF_RE.match(ref):
            print(f"  skipped dataset {tag(ref)}: not owner/slug")
            continue
        if is_blocked(ref):
            print(f"  skipped dataset {tag(ref)}: blocked in {BLOCKED.name}")
            continue
        dest = INBOX / ref.replace("/", "__")
        stamp = stamp_path(dest)
        old = pack.read_json(stamp, {}) or {}
        if old.get("lastUpdated") and old.get("lastUpdated") == r.get("lastUpdated"):
            continue
        # Download beside the old copy and swap only after success, so a failed or refused
        # download never leaves the store pointing at an empty folder.
        incoming = dest.with_name(dest.name + ".incoming")
        dl = dest.with_name(dest.name + ".fetching")  # what the Kaggle CLI writes, before unpacking
        for d in (incoming, dl):
            if d.exists():
                shutil.rmtree(d)
        large = ref.lower() in allowed
        size = _int(r.get("totalBytes"))
        try:
            if size is not None and size > limits.max_dataset and not large:
                raise Refused(f"Kaggle lists it at {gb(size)}, above the {gb(limits.max_dataset)} cap; "
                              f"pass --allow-large {ref} to fetch it")
            check_free(INBOX, size or 0, limits, "the download")
            print(f"Downloading dataset {tag(ref)} ...")
            if not download(ref, dl, None if large else limits.max_dataset, limits):
                print(f"  failed: dataset {tag(ref)}; the previous copy stays")
                shutil.rmtree(dl, ignore_errors=True)
                continue
            unpack_download(dl, incoming, limits)
        except Refused as exc:
            print(f"  refused: dataset {tag(ref)}: {refusal_code(str(exc))}; the previous copy stays")
            refused.append({"ref": ref, "reason": str(exc)})
            with open(INBOX / "refused.jsonl", "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps({"tag": tag(ref), "ref": ref, "code": refusal_code(str(exc)),
                                    "reason": str(exc), "at": pack.now_utc()}) + "\n")
            for d in (incoming, dl):
                shutil.rmtree(d, ignore_errors=True)
            continue
        shutil.rmtree(dl, ignore_errors=True)
        if dest.exists():
            shutil.rmtree(dest)
        incoming.rename(dest)
        # Only fetch writes stamps, beside the download. One that came inside it could claim another owner.
        for planted in list(dest.rglob("*" + STAMP)):
            planted.unlink()
        now = pack.now_utc()
        kaggle_time = norm_time(r.get("lastUpdated"))
        pack.write_json(stamp, {
            "ref": ref, "owner": ref.split("/")[0].lower(), "slug": ref.split("/")[1],
            "lastUpdated": r.get("lastUpdated"), "version_time": kaggle_time or norm_time(now),
            "version_time_source": "Kaggle lastUpdated" if kaggle_time else "time of download",
            "first_seen_utc": r.get("first_seen_utc"), "at": now})
    if refused:
        print(f"{len(refused)} download(s) refused; their previous copies stay.")
    return refused


def unzip_nested(dest: Path, limits: Limits | None = None, budget: list | None = None):
    """Kaggle's dir-mode zip stores each top folder as <name>.zip; unpack them in place, with
    the same checks as the download itself (raises Refused)."""
    limits = limits or Limits()
    budget = budget if budget is not None else [limits.max_unpacked]
    for z in sorted(dest.glob("*.zip")):
        safe_extract(z, dest / z.stem, limits, budget)
        z.unlink()


# ----------------------------------------------------------------------------- fingerprints

VOLATILE_KEYS = {"id", "ids", "uuid", "step_id", "session_id", "trajectory_id", "trace_id", "run_id",
                 "attempt_id", "instance_id", "task_id", "tool_call_id", "call_id", "timestamp", "time",
                 "date", "created", "updated", "duration", "latency", "elapsed", "usage", "metrics",
                 "final_metrics", "agent", "schema_version", "model", "model_name", "model_id", "metadata",
                 "extra", "cost"}
TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
HEX_RE = re.compile(r"\b[0-9a-f]{12,}\b", re.I)
PATCH_NOISE = ("index ", "From ", "Date: ", "similarity index ", "\\ No newline")


def _volatile(key: str) -> bool:
    k = key.lower()
    return k in VOLATILE_KEYS or k.endswith(("_id", "_ids", "_at", "_time", "_timestamp", "_ms", "_seconds",
                                             "_tokens"))


def _norm_text(s: str) -> str:
    s = TIME_RE.sub("<t>", s)
    s = UUID_RE.sub("<u>", s)
    s = HEX_RE.sub("<h>", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _walk(obj, out):
    if isinstance(obj, dict):
        for k in sorted(obj, key=str):
            if not _volatile(str(k)):
                out.append("\x01" + str(k).lower())
                _walk(obj[k], out)
    elif isinstance(obj, list):
        out.append("\x02")
        for v in obj:
            _walk(v, out)
        out.append("\x03")
    elif isinstance(obj, str):
        out.append(_norm_text(obj))
    elif obj is None or isinstance(obj, bool):
        out.append(json.dumps(obj))
    elif isinstance(obj, (int, float)):
        out.append(repr(obj))


def _agent_wrote(doc) -> bool:
    """True when an agent step in an ATIF trace carries a message or tool calls."""
    steps = doc.get("steps") if isinstance(doc, dict) else None
    for step in steps if isinstance(steps, list) else []:
        if isinstance(step, dict) and step.get("source") in ("agent", "assistant", "model") and \
                (str(step.get("message") or "").strip() or step.get("tool_calls")):
            return True
    return False


def _norm_patch(text: str) -> str:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(ln.rstrip() for ln in lines if not ln.startswith(PATCH_NOISE)).strip()


def fingerprint(patch_path, trace_path):
    """Content fingerprint of one attempt: its patch plus its trace, with ids, file names,
    timestamps, model labels and whitespace normalised away. None when the attempt holds no
    work of its own (no patch and no agent output), since such attempts look alike anyway."""
    patch, trace, agent = "", "", False
    if patch_path:
        try:
            patch = _norm_patch(Path(patch_path).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            patch = ""
    if trace_path:
        try:
            raw = Path(trace_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            raw = ""
        try:
            doc = json.loads(raw)
        except ValueError:
            doc = None
        if doc is None:
            trace = _norm_text(raw)
        else:
            parts = []
            _walk(doc, parts)
            trace = "\x00".join(parts)
            agent = _agent_wrote(doc)
    if not patch and not agent:
        return None
    h = hashlib.sha256()
    for piece in (b"patch\x00", patch.encode("utf-8"), b"\x00trace\x00", trace.encode("utf-8")):
        h.update(piece)
    return h.hexdigest()[:32]


def refresh_collisions(con):
    """Mark duplicates and copies held for review, and rewrite store/collisions.jsonl."""
    reviews = {fp: (keep, note, at) for fp, keep, note, at in
               con.execute("SELECT fingerprint, keep_owner, note, at FROM collision_reviews")}
    first = {(fp, o): (t, r) for fp, o, t, r in
             con.execute("SELECT fingerprint, owner, first_time, first_ref FROM fingerprints")}
    con.execute("UPDATE attempts SET duplicate_of=NULL, collision=NULL")
    groups = collections.defaultdict(list)
    for key, fp, owner, iid in con.execute(
            "SELECT a.key, a.fingerprint, c.owner, a.instance_id FROM attempts a "
            "JOIN contributions c ON c.key=a.contribution WHERE a.fingerprint IS NOT NULL"):
        groups[fp].append((key, owner, iid))
    dup, held, found = [], [], []
    for fp, rows in sorted(groups.items()):
        rows.sort()
        primary = {}
        for key, owner, _ in rows:
            primary.setdefault(owner, key)
        dup += [(primary[o], k) for k, o, _ in rows if k != primary[o]]
        if len(primary) < 2:
            continue
        when = lambda o: (first.get((fp, o)) or (None, None))[0]
        holders = sorted(primary, key=lambda o: (when(o) or "~", o))
        proposed = holders[0]
        review = reviews.get(fp)
        decided = review[0] if review else None
        keeper = decided if decided in primary else proposed
        dup += [(primary[keeper], primary[o]) for o in holders if o != keeper]
        if decided in primary:
            status = f"reviewed: counts for {decided}"
        elif decided == "none":
            status = "reviewed: counts for nobody"
            held += [(fp, primary[o]) for o in holders]
        else:
            status = "awaiting review"
            held += [(fp, primary[o]) for o in holders]
        iids = {o: next(i for k, oo, i in rows if k == primary[o]) for o in holders}
        found.append({"fingerprint": fp, "status": status, "proposed_keeper": proposed, "release_keeps": keeper,
                      "review": {"keep": review[0], "note": review[1], "at": review[2]} if review else None,
                      "holders": [{"owner": o, "first_version_time": when(o),
                                   "first_ref": (first.get((fp, o)) or (None, None))[1],
                                   "attempt_key": primary[o], "instance_id": iids[o]} for o in holders]})
    con.executemany("UPDATE attempts SET duplicate_of=? WHERE key=?", dup)
    con.executemany("UPDATE attempts SET collision=? WHERE key=?", held)
    write_lines(STORE / "collisions.jsonl", [json.dumps(c, ensure_ascii=False, sort_keys=True) for c in found])
    return found


def resolve_collision(fp: str, keep: str, note: str | None = None):
    con = db()
    holders = {o for (o,) in con.execute("SELECT DISTINCT c.owner FROM attempts a JOIN contributions c "
                                         "ON c.key=a.contribution WHERE a.fingerprint=?", (fp,))}
    if len(holders) < 2:
        sys.exit(f"{fp} is not held by two owners")
    keep = keep.strip().lower()
    if keep != "none" and keep not in holders:
        sys.exit(f"{keep} does not hold {fp}; holders: {', '.join(sorted(holders))}")
    con.execute("INSERT OR REPLACE INTO collision_reviews VALUES(?,?,?,?)", (fp, keep, note, pack.now_utc()))
    refresh_collisions(con)
    con.commit()
    print(f"{fp}: " + (f"counts for {keep}" if keep != "none" else "counts for nobody"))


# ----------------------------------------------------------------------------- ingest

def find_buckets(dirs):
    for d in dirs:
        d = Path(d)
        for rec in [d / "contribution.json"] + list(d.glob("*/contribution.json")) + \
                list(d.glob("*/*/contribution.json")):
            if rec.exists():
                yield rec.parent


def stamp_path(dest: Path) -> Path:
    """Where fetch records a download: beside its folder, so it is never part of a bucket
    (pack.check wants every file in a bucket listed in its SHA256SUMS)."""
    return dest.parent / (dest.name + STAMP)


def fetch_stamps(root: Path):
    """(stamp, download folder) for each stamp beside this folder or a folder above it (at
    most three levels up). Exactly one is expected."""
    out, cur = [], Path(root).resolve()
    for _ in range(4):
        if cur.parent == cur:
            break
        if stamp_path(cur).is_file():
            out.append((stamp_path(cur), cur))
        cur = cur.parent
    return out


def inside(root: Path, rel):
    """The file rel names, when it stays inside root."""
    if not isinstance(rel, str) or not rel:
        return None
    base = Path(root).resolve()
    p = (base / rel).resolve()
    try:
        p.relative_to(base)
    except ValueError:
        return None
    return p if p.is_file() else None


def bucket_tag(root: Path) -> str:
    """The short hash that names a bucket in log lines: of the download folder fetch made for it
    (OWNER__SLUG, the same hash as the dataset ref), else of the folder itself."""
    try:
        stamps = fetch_stamps(root)
    except OSError:
        stamps = []
    return tag(stamps[0][1].name if len(stamps) == 1 else Path(root).name)


def reject(root: Path, code: str, detail: str = "") -> int:
    """Log a refused bucket as a hash and a fixed code; the detail goes to a curator-only file."""
    t = bucket_tag(root)
    print(f"REJECTED bucket {t}: {code}")
    STORE.mkdir(parents=True, exist_ok=True)
    with open(STORE / "ingest-rejections.jsonl", "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"tag": t, "path": str(root), "code": code, "detail": str(detail)[:500],
                            "at": pack.now_utc()}, ensure_ascii=False) + "\n")
    return 0


def ingest(dirs, local_owner: str | None = None, dirs_file: str | None = None):
    """Check and index buckets. Each bucket is its own unit: an error in one (a deeply nested JSON
    file, an unreadable file) rolls back that bucket only and the run goes on (review C7)."""
    con = db()
    if local_owner is not None and not OWNER_RE.match(local_owner):
        sys.exit("--local-owner must be a Kaggle username")
    if dirs_file:  # pipeline.py passes download folders in a file, so their names stay out of the log
        dirs = list(dirs or []) + [ln.strip() for ln in Path(dirs_file).read_text(encoding="utf-8").splitlines()
                                   if ln.strip()]
    n_att = 0
    now = norm_time(pack.now_utc())
    for root in find_buckets(dirs or [INBOX]):
        root = root.resolve()
        try:
            n_att += _ingest_bucket(con, root, local_owner, now)
        except Exception as exc:  # noqa: BLE001 - one bad upload never stops the others
            con.rollback()
            reject(root, "unreadable-bucket", type(exc).__name__)
    found = refresh_collisions(con)
    con.commit()
    waiting = sum(1 for c in found if c["status"] == "awaiting review")
    print(f"{n_att} attempts read. {len(found)} copies held by more than one owner, {waiting} awaiting review "
          f"in {STORE / 'collisions.jsonl'}.")


def _ingest_bucket(con, root: Path, local_owner, now) -> int:
    """Index one bucket. Returns the number of attempts read; 0 when the bucket is refused."""
    n_att = 0
    if True:  # keeps the indentation of the checks below as they were inside the loop
        errors, warns = pack.check(root, quiet=True)
        if errors:
            return reject(root, "check-failed", f"{len(errors)} error(s); first: {errors[0]}")
        rec = pack.read_json(root / "contribution.json")
        c = rec.get("contributor") or {}
        stamps = fetch_stamps(root)
        if len(stamps) > 1:
            return reject(root, "two-fetch-stamps")
        fetched = pack.read_json(stamps[0][0], {}) if stamps else {}
        fetched = fetched if isinstance(fetched, dict) else {}
        ref = fetched.get("ref")
        listed_ref = None
        if ref:
            if not REF_RE.match(str(ref)) or stamps[0][1].name != str(ref).replace("/", "__"):
                return reject(root, "stamp-does-not-match-folder")
            # A dataset that is the public bucket itself is the published copy: the one to link to.
            listed_ref = str(ref) if stamps[0][1] == root and rec.get("bucket") == "public" else None
            owner, origin = str(ref).split("/")[0].lower(), "kaggle"
            version_time = (norm_time(fetched.get("version_time")) or norm_time(fetched.get("lastUpdated"))
                            or norm_time(fetched.get("at")) or now)
        elif local_owner:
            ref, owner, origin, version_time = None, local_owner.lower(), "local", now
        else:
            return reject(root, "no-recorded-owner", "collect.py fetch records one; for test folders "
                                                     "pass --local-owner")
        named = str(c.get("kaggle_username") or "").strip().lower()
        if named != owner:
            return reject(root, "owner-mismatch", f"contribution.json names {named or 'nobody'}; dataset of {owner}")
        bucket = rec.get("bucket")
        if bucket not in ("public", "private"):
            return reject(root, "bad-bucket-name")
        ckey = f"{owner}:{bucket}"
        prev = con.execute("SELECT ref, origin, version_time, listed_ref FROM contributions WHERE key=?",
                           (ckey,)).fetchone()
        if prev and (prev[0] or None) != (ref or None):
            if prev[1] != origin:
                return reject(root, "bucket-from-two-origins", f"{ckey} already came from {prev[0] or 'a local folder'}")
            # The same owner's bucket in two of their datasets (the private upload holds public/,
            # and the approved public copy holds it again): the newer version wins.
            if (prev[2] or "") > (version_time or ""):
                if listed_ref and not prev[3]:
                    con.execute("UPDATE contributions SET listed_ref=? WHERE key=?", (listed_ref, ckey))
                    con.commit()
                print(f"skipped bucket {bucket_tag(root)}: a newer version of it is indexed")
                return 0
            listed_ref = listed_ref or prev[3]
        # A newer upload of the same bucket replaces the older one. Fingerprint history stays.
        for table in ("runs", "attempts", "tasks", "items", "uploads"):
            con.execute(f"DELETE FROM {table} WHERE contribution=?", (ckey,))
        con.execute(
            "INSERT OR REPLACE INTO contributions(key, ref, bucket, version, path, kaggle_username, credit_name, "
            "team_name, co_author_ok, contact_ok, tool_version, created_utc, ingested_utc, counts, owner, origin, "
            "version_time, public_counts_ok, affiliation, listed_ref) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                ckey, ref, bucket, fetched.get("lastUpdated"), str(root), c.get("kaggle_username"),
                c.get("credit_name"), c.get("team_name"), flag(c.get("co_author_ok")), flag(c.get("contact_ok")),
                rec.get("tool_version"), rec.get("created_utc"), pack.now_utc(), json.dumps(rec.get("counts")),
                owner, origin, version_time, flag(c.get("public_counts_ok")), c.get("affiliation"), listed_ref))
        bad_ids = 0
        for run_dir in sorted((root / "runs").glob("*")) if (root / "runs").is_dir() else []:
            meta = pack.read_json(run_dir / "run.json", {}) or {}
            rid = str(meta.get("id") or run_dir.name)
            rkey = f"{ckey}/{rid}"
            pid = meta.get("package_id")
            pid = pid if isinstance(pid, str) and OWNER_RE.match(pid) and pid not in (".", "..") else None
            aliases = pack.package_aliases(root / "packages" / pid) if pid else {}
            run_model = meta.get("model") if isinstance(meta.get("model"), str) else None
            restricted = int(bool(meta.get("restricted_teacher")))
            con.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?,?,?,?,?)", (
                rkey, ckey, rid, run_model, meta.get("model_kind"), restricted,
                f"{ckey}/{pid}" if pid else None,
                f"{ckey}/{meta['adapter_id']}" if meta.get("adapter_id") else None, json.dumps(meta)))
            for row in pack.iter_jsonl(run_dir / "attempts.jsonl"):
                if not isinstance(row, dict) or not row.get("attempt_id"):
                    continue
                if row.get("instance_id") is not None and not cloudgrade.valid_id(row.get("instance_id")):
                    bad_ids += 1  # in both buckets: a task id reaches file names when graded (A5)
                    continue
                files = {}
                for k, v in (row.get("files") or {}).items():
                    p = inside(root, v)
                    if p:
                        files[k] = str(p)
                # Model class and competition flag are derived again, never taken from the row.
                names = [n for n in pack._as_list(row.get("models")) if isinstance(n, str) and n]
                if "trace" in files:
                    names += sorted(m for m in pack.trace_info(Path(files["trace"]))["models"] if isinstance(m, str))
                if run_model:
                    names.append(run_model)
                resolved = pack.resolve_models(names, aliases)
                klass = "restricted" if restricted else recognition.model_class(resolved, pack.combined_kind(resolved))
                iid = row.get("instance_id")
                comp = bool(row.get("competition_task")) or pack.is_competition_task(
                    iid, row.get("repo"), row.get("base_commit"))
                fp = fingerprint(files.get("patch"), files.get("trace"))
                con.execute(
                    "INSERT OR REPLACE INTO attempts(key, contribution, run_key, attempt_id, instance_id, repo, "
                    "repeat, competition_task, resolved, regrade_resolved, regrade_note, duration_seconds, "
                    "tool_calls, llm_calls, tokens_prompt, tokens_completion, steps, files, duplicate_of, "
                    "fingerprint, collision, models, model_class) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                        f"{ckey}/{row['attempt_id']}", ckey, rkey, row["attempt_id"], iid, row.get("repo"),
                        row.get("repeat"), int(comp),
                        None if row.get("resolved") is None else int(bool(row.get("resolved"))), None, None,
                        row.get("duration_seconds"), row.get("tool_calls"), row.get("llm_calls"),
                        row.get("tokens_prompt"), row.get("tokens_completion"), row.get("steps"),
                        json.dumps(files), None, fp, None, json.dumps(sorted(set(names))), klass))
                if fp:
                    con.execute("INSERT OR IGNORE INTO fingerprints VALUES(?,?,?,?)", (fp, owner, version_time, ref))
                    con.execute("UPDATE fingerprints SET first_time=?, first_ref=? WHERE fingerprint=? AND owner=? "
                                "AND (first_time IS NULL OR first_time > ?)", (version_time, ref, fp, owner, version_time))
                n_att += 1
        for tf in sorted((root / "tasks").glob("*/tasks.jsonl")) if (root / "tasks").is_dir() else []:
            tmeta = pack.read_json(tf.parent / "task_set.json", {}) or {}
            for row in pack.iter_jsonl(tf):
                if not isinstance(row, dict) or not row.get("instance_id"):
                    continue
                if not cloudgrade.valid_id(row.get("instance_id")):
                    bad_ids += 1  # the id is used as a file name pattern just below (A5)
                    continue
                tkey = f"{(row.get('repo') or '').lower()}@{(row.get('base_commit') or '')[:12]}:{row.get('instance_id')}"
                snap = next(iter((tf.parent / "snapshots").glob(f"{row.get('instance_id')}.*")), None) \
                    if (tf.parent / "snapshots").exists() else None
                con.execute("INSERT OR REPLACE INTO tasks(key, instance_id, repo, base_commit, contribution, task_set, "
                            "source, licence, row_path, snapshot, task_key) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                                f"{ckey}|{tkey}", row.get("instance_id"), row.get("repo"), row.get("base_commit"),
                                ckey, tmeta.get("id"), tmeta.get("source"), tmeta.get("licence"), str(tf.resolve()),
                                str(snap.resolve()) if snap else None, tkey))
        for kind, sub, meta_name in (("package", "packages", "package.json"), ("adapter", "adapters", "adapter.json"),
                                     ("training", "training", "training.json"), ("extra", "extras", "extra.json")):
            for d in sorted((root / sub).glob("*")) if (root / sub).exists() else []:
                con.execute("INSERT OR REPLACE INTO items VALUES(?,?,?,?,?,?)", (
                    f"{ckey}/{kind}/{d.name}", kind, ckey, d.name, str(d.resolve()),
                    json.dumps(pack.read_json(d / meta_name, {}))))
        for d in sorted((root / "notes").glob("*")) if (root / "notes").exists() else []:
            con.execute("INSERT OR REPLACE INTO items VALUES(?,?,?,?,?,?)", (
                f"{ckey}/note/{d.name}", "note", ckey, d.name, str(d.resolve()), "{}"))
        for up in sorted((root / "uploads").glob("*.csv")) if (root / "uploads").exists() else []:
            with open(up, encoding="utf-8-sig", errors="replace") as f:
                for r in csv.DictReader(f):
                    con.execute("INSERT OR REPLACE INTO uploads VALUES(?,?,?,?,?,?,?)", (
                        ckey, r.get("ref"), r.get("date"), r.get("description"), r.get("status"),
                        _num(r.get("publicScore")), _num(r.get("privateScore"))))
        con.commit()
        print(f"ingested bucket {bucket_tag(root)}" + (f" ({len(warns)} warning(s))" if warns else "")
              + (f"; {bad_ids} row(s) with an invalid task id skipped" if bad_ids else ""))
    return n_att


def _read_trace(path: Path):
    """A trace for the release, or None when it cannot be read (too deeply nested included)."""
    try:
        return pack.read_json(path)
    except RecursionError:
        return None


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------------- regrading

def hash_sample(keys, size: int) -> set:
    """A fixed random sample of `size` keys: the ones with the lowest SHA-256. The same keys stay
    chosen from run to run, so a daily job never drifts to other attempts."""
    ranked = sorted(set(keys), key=lambda k: hashlib.sha256(str(k).encode("utf-8")).hexdigest())
    return set(ranked[:max(0, size)])


def regrade_queue(out: Path, curator: str | None = None, curator_sample: int = CURATOR_SAMPLE):
    """The curator's own attempts with a patch, and reference fixes of the curator's public tasks,
    for the official grader (swegemma verify_task) to rerun on this PC. An attempt without a patch
    is graded here and now: not resolved, as in the organiser's metric.

    Strangers' code never runs on this PC (security review A1): their attempts and tasks are not
    queued here at all. Their competition-task attempts go to the cloud batch (cloudgrade.py).

    The curator's own contribution was graded by the official grader when it ran. Only a fixed
    sample of `curator_sample` of its attempts, and as many reference fixes of its tasks, is
    queued; the others keep their recorded grade and are never read here."""
    con = db()
    curator = (pack.CURATOR_KAGGLE if curator is None else curator).strip().lower()
    n_cloud = 0
    eligible = "(a.duplicate_of IS NULL OR a.collision IS NOT NULL)"
    own_attempts = hash_sample([k for (k,) in con.execute(
        "SELECT a.key FROM attempts a JOIN contributions c ON c.key=a.contribution "
        f"WHERE c.owner=? AND {eligible}", (curator,))], curator_sample)
    own_tasks = hash_sample([k for (k,) in con.execute(
        "SELECT t.key FROM tasks t JOIN contributions c ON c.key=t.contribution "
        "WHERE c.owner=? AND c.bucket='public'", (curator,))], curator_sample)
    n = n_empty = n_ref = n_kept = 0
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        for key, iid, repo, comp, files, owner in con.execute(
                "SELECT a.key, a.instance_id, a.repo, a.competition_task, a.files, c.owner FROM attempts a "
                "JOIN contributions c ON c.key=a.contribution "
                f"WHERE a.regrade_resolved IS NULL AND {eligible}").fetchall():
            if owner != curator:
                n_cloud += 1
                continue
            if key not in own_attempts:
                n_kept += 1
                continue
            if not cloudgrade.valid_id(iid):
                con.execute("UPDATE attempts SET regrade_note=? WHERE key=?", (cloudgrade.REASONS["invalid_id"], key))
                continue
            patch = json.loads(files or "{}").get("patch")
            try:
                empty = not patch or not Path(patch).read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                empty = True
            if empty:
                con.execute("UPDATE attempts SET regrade_resolved=0, regrade_note=? WHERE key=?", (NO_PATCH, key))
                n_empty += 1
                continue
            f.write(json.dumps({"attempt_key": key, "instance_id": iid, "repo": repo,
                                "competition_task": bool(comp), "patch_path": patch}) + "\n")
            n += 1
        rows_by_file = {}
        for key, iid, repo, row_path, owner in con.execute(
                "SELECT t.key, t.instance_id, t.repo, t.row_path, c.owner FROM tasks t JOIN contributions c "
                "ON c.key=t.contribution WHERE t.reference_resolved IS NULL AND c.bucket='public'").fetchall():
            if owner != curator or key not in own_tasks or not cloudgrade.valid_id(iid):
                continue
            if row_path not in rows_by_file:
                rows_by_file[row_path] = {r.get("instance_id"): r for r in pack.iter_jsonl(Path(row_path))
                                          if isinstance(r, dict)} if Path(row_path).is_file() else {}
            ref_patch = (rows_by_file[row_path].get(iid) or {}).get("patch")
            if not isinstance(ref_patch, str) or not ref_patch.strip():
                continue
            dst = STORE / "reference-patches" / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:24] + ".patch")
            dst.parent.mkdir(parents=True, exist_ok=True)
            with open(dst, "w", encoding="utf-8", newline="") as pf:
                pf.write(ref_patch)
            f.write(json.dumps({"attempt_key": "task:" + key, "instance_id": iid, "repo": repo,
                                "competition_task": False, "patch_path": str(dst)}) + "\n")
            n_ref += 1
    con.commit()
    print(f"{n} attempts and {n_ref} reference fixes queued in {out}; {n_empty} attempts without a patch "
          "recorded as not resolved. Grade the queue with the competition grader, then run regrade-import.")
    if n_kept:
        print(f"{n_kept} attempts of the curator outside the regrade sample of {curator_sample} "
              "keep their recorded grade.")
    if n_cloud:
        print(f"{n_cloud} attempts of other contributors are not graded on this PC; competition-task "
              "attempts go to the cloud batch (cloudgrade.py).")


def regrade_import(path: Path):
    """Record the local grader's results. The note becomes a fixed reason text (review A5): free
    text from a grading run never reaches the store or an export."""
    con = db()
    n = 0
    for row in pack.iter_jsonl(path):
        if not isinstance(row, dict) or not isinstance(row.get("attempt_key"), str):
            continue
        resolved = row.get("resolved") if row.get("resolved") in (True, False) else None
        reason = row.get("reason")
        if not cloudgrade.RG.reason_fits(resolved, reason):
            reason = cloudgrade.RG.reason_code(resolved, row.get("note"))
        val = None if resolved is None else int(resolved)
        key = row["attempt_key"]
        if key.startswith("task:"):
            con.execute("UPDATE tasks SET reference_resolved=?, reference_note=? WHERE key=?",
                        (val, cloudgrade.REASONS[reason], key[len("task:"):]))
        else:
            con.execute("UPDATE attempts SET regrade_resolved=?, regrade_note=? WHERE key=?",
                        (val, cloudgrade.REASONS[reason], key))
        n += 1
    con.commit()
    print(f"{n} regrade results recorded.")


# ----------------------------------------------------------------------------- reports

def report_slug(owner: str) -> str:
    """Private Kaggle slug for one contributor's report, at most 50 characters."""
    base = re.sub(r"[^a-z0-9-]+", "-", REPORT_PREFIX + owner.lower()).strip("-")
    room = pack.SLUG_MAX - len(pack.PRIVATE_SUFFIX)
    if len(base) > room:
        base = base[:room - 7].rstrip("-") + "-" + hashlib.sha256(owner.lower().encode("utf-8")).hexdigest()[:6]
    return base + pack.PRIVATE_SUFFIX


EXCLUDED_WORDS = {"duplicate": "copies of attempts already counted", "copy held for review": "copies held for review",
                  "model with restrictive terms": "attempts by models with restrictive terms",
                  "no recognised model": "attempts without a recognised model", "no task id": "attempts without a task id"}


def personal_report_md(res, owner: str, date: str) -> str:
    R = recognition
    p = res["people"][owner]
    t = res["teams"][p["team"]]
    f = res["field"]
    who = p["user"] + (f" ({p['name']})" if p["name"] != p["user"] else "")
    lines = ["# Your agent against everyone who contributed", "",
             f"Private report for Kaggle user {R.md_escape(who)}, built {date}. It is shared only with you.", ""]
    if t["csv_name"] or len(t["members"]) > 1:
        lines += [f"Team: {R.md_escape(t['name'])}. The numbers are for the whole team; each member who "
                  "contributed gets the same report.", ""]
    lines += [f"Everyone who contributed: {R.plural(f['contributors'], 'contributor')} in "
              f"{R.plural(f['teams'], 'team')}, with {R.plural(f['attempts'], 'attempt')}. Contributors chose "
              "what to share, so this is not the whole competition.", "",
              "How the numbers work. Every grade comes from the official grader, rerun by the curator. "
              "Each team counts once per task, with its first graded attempt (the lowest repeat number), "
              "as Kaggle scores each task once. Teams are compared only with teams that used the same model "
              f"class. A task is rare when at least {R.MIN_TEAMS} teams tried it and at most 1 in "
              f"{round(1 / R.RARE_MAX_SHARE)} of them fixed it. Where fewer than {R.MIN_TEAMS} teams tried a "
              "task, its team counts are not shown.", ""]
    if t["curator"]:
        lines += ["You are the curator: your runs stay outside the team counts and highlights below.", ""]
    left = collections.Counter()
    for m in t["members"]:
        left.update(res["excluded"].get(m, {}))
    if left:
        lines += ["Left out of every comparison: " + "; ".join(
            f"{n:,} {EXCLUDED_WORDS.get(why, why)}" for why, n in sorted(left.items())) + ".", ""]
    if not t["by_class"]:
        lines += ["No attempts to compare yet.", ""]
    for klass in sorted(t["by_class"], key=R.class_sort_key):
        s = t["by_class"][klass]
        c = res["classes"][klass]
        graded = s["first_all"]
        fixed = sorted(task for task, g in graded.items() if g == 1)
        lines += [f"## {c['label']}", "",
                  f"- Your team: {R.plural(s['attempts_all'], 'attempt')}"
                  + (f", {s['ungraded_all']:,} not yet graded" if s["ungraded_all"] else "")
                  + f"; {R.plural(len(graded), 'task')} with a graded attempt, {len(fixed):,} fixed.",
                  f"- Teams in this model class: {c['teams']:,}."]
        if not c["ok"]:
            lines.append(f"- Fewer than {R.MIN_TEAMS} teams used this class, so its tasks are not compared yet.")
        elif not t["curator"]:
            rare = [task for task in fixed if R.is_rare(res, klass, task)]
            hardest = None
            for task in fixed:
                h = R.hardest_candidate(res, klass, task)
                if R.harder(h, hardest):
                    hardest = h
            if rare:
                lines.append(f"- Rare fixes: {len(rare):,}.")
            if hardest:
                lines.append(f"- Hardest fix: {R.hardest_text(hardest)}.")
        lines.append("")
        if graded:
            lines += ["| Task | Your team's first graded attempt | Teams that tried it | Teams that fixed it | Rare |",
                      "| --- | --- | --- | --- | --- |"]
            for task in sorted(graded, key=lambda x: (x.casefold(), x)):
                mark = "fixed" if graded[task] == 1 else "not fixed"
                if R.is_comparable(res, klass, task):
                    fx, n = R.counts(res, klass, task)
                    rare = "yes" if graded[task] == 1 and R.is_rare(res, klass, task) and not t["curator"] else ""
                    lines.append(f"| {R.md_escape(task)} | {mark} | {n:,} | {fx:,} | {rare} |")
                else:
                    lines.append(f"| {R.md_escape(task)} | {mark} | fewer than {R.MIN_TEAMS} | | |")
            lines.append("")
    return "\n".join(lines)


def field_md(res) -> str:
    R = recognition
    lines = ["# Field report (curator only)", "",
             "Names competition tasks and their solve rates. Never publish or share this file.", ""]
    for klass in sorted(res["classes"], key=R.class_sort_key):
        c = res["classes"][klass]
        tasks = sorted({task for (k, task) in res["tried"] if k == klass},
                       key=lambda x: (res["fixed"][(klass, x)] / res["tried"][(klass, x)], x))
        lines += [f"## {c['label']} ({c['teams']:,} teams)", "",
                  "| task | teams that tried it | teams that fixed it | share | rare |", "| --- | --- | --- | --- | --- |"]
        for task in tasks:
            fx, n = R.counts(res, klass, task)
            lines.append(f"| {R.md_escape(task)} | {n} | {fx} | {fx / n:.2f} | {'yes' if R.is_rare(res, klass, task) else ''} |")
        lines.append("")
    return "\n".join(lines)


def report(out: Path, teams_csv=None, curator=None):
    """One folder per contributor, each ready to upload as a private Kaggle dataset shared with
    that contributor, plus SHARE-STEPS.md for the curator and a curator-only field report."""
    db().close()
    curator = pack.CURATOR_KAGGLE if curator is None else curator
    res = recognition.recognise(recognition.read_store(STORE / "master.sqlite"),
                                recognition.read_teams(teams_csv) if teams_csv else None, curator)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    date = pack.now_utc()[:10]
    steps = ["# Share the personal reports", "",
             f"Each folder is one private Kaggle dataset in your account ({pack.CURATOR_KAGGLE}). Run the "
             "commands from this folder. Never add --public: a new dataset stays private without it.", ""]
    n = 0
    for owner in sorted(res["people"]):
        p = res["people"][owner]
        stem = p["file"] or recognition.file_user(owner)
        if not stem:
            continue
        folder = out / stem
        folder.mkdir(exist_ok=True)
        write_lines(folder / "report.md", personal_report_md(res, owner, date).split("\n"))
        slug = report_slug(owner)
        pack.write_json(folder / "dataset-metadata.json", {
            "title": f"Gemma community report {owner}"[:50], "id": f"{pack.CURATOR_KAGGLE}/{slug}",
            "subtitle": "Private report: your agent against everyone who contributed"[:80],
            "licenses": [{"name": "other"}], "keywords": []})
        url = f"https://www.kaggle.com/datasets/{pack.CURATOR_KAGGLE}/{slug}"
        steps += [f"## {owner}", "",
                  f"1. Create it: `kaggle datasets create -p {stem} --dir-mode zip`",
                  f"   To update it later: `kaggle datasets version -p {stem} -m \"update\" --dir-mode zip "
                  "--delete-old-versions`",
                  f"2. Open {url}/settings, choose Sharing, and add `{owner}` as a viewer.",
                  "3. Check that the dataset page says Private.", ""]
        n += 1
    write_lines(out / "SHARE-STEPS.md", steps)
    write_lines(out / "FIELD-curator-only.md", field_md(res).split("\n"))
    print(f"Wrote {n} report folders, SHARE-STEPS.md and FIELD-curator-only.md to {out}")


# ----------------------------------------------------------------------------- export

# ----------------------------------------------------------------------------- approving a public copy

def read_approvals(path: Path) -> list:
    """The local approval list: [{owner, sha256, approved_utc}]. Refuses a damaged file."""
    path = Path(path)
    if not path.exists():
        return []
    data = pack.read_json(path)
    problems = approval_list_problems(data)
    if problems:
        sys.exit(f"{path} is damaged: {problems[0]}")
    return data


def approval_list_problems(data) -> list:
    """Why an approval list may not be used or published, or []: it must be a list of
    {"owner": Kaggle username, "sha256": 64 hex digits, "approved_utc": time}, one per owner."""
    if not isinstance(data, list):
        return ["not a list"]
    problems, owners = [], set()
    for i, e in enumerate(data):
        if not isinstance(e, dict) or set(e) != {"owner", "sha256", "approved_utc"}:
            problems.append(f"entry {i}: needs exactly owner, sha256 and approved_utc")
            continue
        owner = e.get("owner")
        if not isinstance(owner, str) or not OWNER_RE.match(owner) or owner in (".", ".."):
            problems.append(f"entry {i}: owner is not a Kaggle username")
        elif owner.lower() in owners:
            problems.append(f"entry {i}: {owner} is listed twice")
        else:
            owners.add(owner.lower())
        if not isinstance(e.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", e["sha256"]):
            problems.append(f"entry {i}: sha256 is not 64 lower-case hex digits")
        if not isinstance(e.get("approved_utc"), str) or not norm_time(e["approved_utc"]):
            problems.append(f"entry {i}: approved_utc is not a time")
    return problems


def approve_public(owner: str, approvals: Path = None, bucket=None, revoke: bool = False) -> Path:
    """Add OWNER to the local approval list after their public bucket passes pack.check: the
    SHA-256 of its SHA256SUMS. Nothing is sent: `python deliver.py approvals --yes` versions the
    public approval list (pack.APPROVALS_DATASET) that `pack.py publish` downloads. One entry
    per owner; a new approval replaces the old one, and --revoke removes it."""
    if not OWNER_RE.match(owner or "") or owner in (".", ".."):
        sys.exit("OWNER must be a Kaggle username")
    approvals = Path(approvals) if approvals else APPROVALS
    entries = read_approvals(approvals)
    kept = [e for e in entries if e["owner"].lower() != owner.lower()]
    if revoke:
        if len(kept) == len(entries):
            sys.exit(f"{owner} has no approval in {approvals}")
        pack.write_json(approvals, kept)
        print(f"Removed the approval of {owner} from {approvals}. Run `python deliver.py approvals --yes` "
              "to publish the shorter list.")
        return approvals
    if bucket is None:
        con = db()
        rows = con.execute("SELECT path, kaggle_username, key FROM contributions WHERE bucket='public'").fetchall()
        con.close()
        paths = [r[0] for r in rows if str(r[1] or r[2].split(":")[0]).lower() == owner.lower()]
        if len(paths) != 1:
            sys.exit(f"no single ingested public bucket for {owner}; ingest it first or pass --bucket")
        bucket = paths[0]
    root = Path(bucket)
    if root.name != "public":
        sys.exit(f"{root} is not a folder named public")
    errors, _ = pack.check(root, quiet=True, expected="public")
    errors += pack.verify_checksums(root)
    rec = pack.read_json(root / "contribution.json") or {}
    named = str((rec.get("contributor") or {}).get("kaggle_username") or "")
    if named.lower() != owner.lower():
        errors.append(f"contribution.json names {named or 'nobody'}, not {owner}")
    ref = str((pack.read_json(root / "dataset-metadata.json") or {}).get("id") or "")
    if ref.split("/")[0].lower() != owner.lower():
        errors.append(f"dataset-metadata.json names {ref or 'no dataset'}, not a dataset of {owner}")
    if not pack.bucket_has_data(root):
        errors.append("the public bucket holds nothing to publish")
    if errors:
        sys.exit(f"Not approved, {len(errors)} error(s):\n  " + "\n  ".join(errors[:20]))
    kept.append({"owner": owner, "sha256": pack.sha256_file(root / "SHA256SUMS"), "approved_utc": pack.now_utc()})
    kept.sort(key=lambda e: e["owner"].lower())
    pack.write_json(approvals, kept)
    print(f"Approved the public bucket of {owner} in {approvals}. Nothing is sent yet: run "
          "`python deliver.py approvals` to see the step, then with --yes to publish the list.")
    return approvals


def bucket_file(path, root: Path, what: str) -> Path:
    """The path, when it lies inside the contribution's bucket folder and holds no link.
    export refuses anything else: a reference such as ../../outside-secret.log must never
    pull a file of the curator's into a release (R2-6)."""
    p = Path(path)
    try:
        resolved = p.resolve()
        resolved.relative_to(Path(root).resolve())
    except (ValueError, OSError):
        sys.exit(f"export refused: {what} points outside its bucket {root}")
    if p.is_symlink() or (p.is_dir() and any(q.is_symlink() for q in p.rglob("*"))):
        sys.exit(f"export refused: {what} is or holds a link")
    return resolved


def export(out: Path, shard_mb: int = 200, snapshots: bool = True):
    con = db()
    con.row_factory = sqlite3.Row
    if out.exists():
        sys.exit(f"{out} exists; choose a new folder")
    for bucket in ("public", "private"):
        base = out / bucket
        (base / "data").mkdir(parents=True)
        where = "c.bucket=?"
        contribs = [dict(r) for r in con.execute(f"SELECT * FROM contributions c WHERE {where}", (bucket,))]
        if not contribs:
            continue
        keys = [c["key"] for c in contribs]
        roots = {c["key"]: Path(c["path"]) for c in contribs}
        qmarks = ",".join("?" * len(keys))
        with open(base / "data" / "contributors.jsonl", "w", encoding="utf-8") as f:
            for c in contribs:
                f.write(json.dumps({k: c[k] for k in ("key", "kaggle_username", "credit_name", "team_name",
                                                       "co_author_ok", "tool_version", "created_utc")}) + "\n")
        runs = {r["key"]: dict(r) for r in con.execute(f"SELECT * FROM runs WHERE contribution IN ({qmarks})", keys)}
        with open(base / "data" / "runs.jsonl", "w", encoding="utf-8") as f:
            for r in runs.values():
                f.write(json.dumps({**json.loads(r["meta"]), "run_key": r["key"], "contribution": r["contribution"],
                                    "package_key": r["package_key"], "adapter_key": r["adapter_key"]}) + "\n")
        shard, shard_size, n_shard = None, 0, 0
        n_att = 0
        att_out = open(base / "data" / "attempts.jsonl", "w", encoding="utf-8")
        for a in con.execute(f"SELECT * FROM attempts WHERE contribution IN ({qmarks}) AND duplicate_of IS NULL "
                             "ORDER BY key", keys):
            a = dict(a)
            run = runs.get(a["run_key"], {})
            files = {k: bucket_file(v, roots[a["contribution"]], f"attempt {a['key']} ({k})")
                     for k, v in json.loads(a.pop("files")).items()}
            a["model"] = run.get("model")
            a["model_kind"] = run.get("model_kind")
            a["restricted_teacher"] = bool(run.get("restricted"))
            if bucket == "public" and (a["restricted_teacher"] or a["competition_task"]):
                continue  # belt and braces: check() already refuses these
            if shard is None or shard_size > shard_mb * 1024 ** 2:
                if shard:
                    shard.close()
                shard = gzip.open(base / "data" / f"trajectories-{n_shard:05d}.jsonl.gz", "wt", encoding="utf-8")
                n_shard += 1
                shard_size = 0
            rec = {"attempt_key": a["key"],
                   "trace": _read_trace(Path(files["trace"])) if files.get("trace") else None,
                   "patch": Path(files["patch"]).read_text(encoding="utf-8", errors="replace")
                   if files.get("patch") else None,
                   "test_output": Path(files["test_output"]).read_text(encoding="utf-8", errors="replace")
                   if files.get("test_output") else None}
            try:
                line = json.dumps(rec, ensure_ascii=False)
            except (RecursionError, ValueError):  # a trace nested too deeply: ship the rest (review C7)
                line = json.dumps(dict(rec, trace=None), ensure_ascii=False)
            shard.write(line + "\n")
            shard_size += len(line)
            a["trajectory_shard"] = f"data/trajectories-{n_shard - 1:05d}.jsonl.gz"
            # Only the curator's own recorded grades stand in for a regrade; a stranger's own claim never
            # becomes the final grade (attack-path review C3). Grading notes stay out of every export.
            own = a["contribution"].split(":", 1)[0] == pack.CURATOR_KAGGLE
            a["resolved_final"] = (a["regrade_resolved"] if a["regrade_resolved"] is not None
                                   else a["resolved"] if own else None)
            a.pop("regrade_note", None)
            att_out.write(json.dumps(a, ensure_ascii=False) + "\n")
            n_att += 1
        att_out.close()
        if shard:
            shard.close()
        n_tasks = 0
        seen = set()
        with open(base / "data" / "tasks.jsonl", "w", encoding="utf-8") as f:
            # A task shared by several contributors goes out once, from the earliest dataset version.
            for t in con.execute(f"SELECT t.* FROM tasks t JOIN contributions c ON c.key=t.contribution "
                                 f"WHERE t.contribution IN ({qmarks}) ORDER BY c.version_time, t.key", keys):
                t = dict(t)
                tkey = t["task_key"] or t["key"]
                if tkey in seen:
                    continue
                seen.add(tkey)
                row_path = bucket_file(t["row_path"], roots[t["contribution"]], f"task {tkey}")
                for row in pack.iter_jsonl(row_path):
                    if row.get("instance_id") == t["instance_id"]:
                        row.update({"task_key": tkey, "contribution": t["contribution"], "source": t["source"],
                                    "licence": t["licence"]})
                        if t["snapshot"] and snapshots:
                            snap = bucket_file(t["snapshot"], roots[t["contribution"]], f"snapshot of {tkey}")
                            dst = base / "snapshots" / snap.name
                            dst.parent.mkdir(exist_ok=True)
                            if not dst.exists():
                                shutil.copyfile(snap, dst)
                            row["snapshot"] = f"snapshots/{dst.name}"
                        f.write(json.dumps(row, ensure_ascii=False) + "\n")
                        n_tasks += 1
                        break
        for kind in ("package", "adapter", "training", "extra", "note"):
            items = list(con.execute(f"SELECT * FROM items WHERE kind=? AND contribution IN ({qmarks})", [kind] + keys))
            if not items:
                continue
            with open(base / "data" / f"{kind}s.jsonl", "w", encoding="utf-8") as f:
                for it in items:
                    it = dict(it)
                    dst = base / f"{kind}s" / it["key"].replace(":", "__").replace("/", "__")
                    src = bucket_file(it["path"], roots[it["contribution"]], f"{kind} {it['key']}")
                    if src.is_dir():
                        shutil.copytree(src, dst)
                    else:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(src, dst)
                    f.write(json.dumps({"key": it["key"], "contribution": it["contribution"],
                                        "path": dst.relative_to(base).as_posix(),
                                        **json.loads(it["meta"] or "{}")}) + "\n")
        with open(base / "data" / "uploads.jsonl", "w", encoding="utf-8") as f:
            for u in con.execute(f"SELECT * FROM uploads WHERE contribution IN ({qmarks})", keys):
                f.write(json.dumps(dict(u)) + "\n")
        write_card(base, bucket, contribs, n_att, n_tasks, n_shard)
        print(f"{bucket}: {n_att} attempts in {n_shard} shard(s), {n_tasks} tasks, {len(contribs)} contributions")


def write_card(base: Path, bucket: str, contribs, n_att: int, n_tasks: int, n_shard: int):
    names = sorted({recognition.md_escape(recognition.clean(c["credit_name"] or c["kaggle_username"],
                                                            recognition.NAME_MAX) or "anonymous")
                    for c in contribs})
    card = f"""---
license: cc-by-4.0
pretty_name: Gemma 4 agent community dataset
task_categories:
- text-generation
tags:
- code
- agents
- swe-bench
- gemma
configs:
- config_name: attempts
  data_files: data/attempts.jsonl
- config_name: tasks
  data_files: data/tasks.jsonl
- config_name: trajectories
  data_files: data/trajectories-*.jsonl.gz
---

# Gemma 4 agent community dataset ({bucket})

Runs, tasks, agent packages and adapters contributed by participants of the Kaggle
competition "Google: The Gemma 4 Developer Agent Competition" (Google DeepMind, 2026).
Contributors chose what to share.

- Attempts: {n_att}, each with the full agent trajectory (ATIF), the final patch and the
  grader's test output, in `data/trajectories-*.jsonl.gz` ({n_shard} shard(s)).
- Tasks: {n_tasks} repository issues with base commit, reference fix and tests, with
  repository snapshots where the contributor shared them.
- `data/attempts.jsonl`: one row per attempt. `resolved` is the contributor's own grade,
  `regrade_resolved` the official grader rerun by the curator, `resolved_final` the second
  when present.
- Agent packages, adapters and training sets sit under `packages/`, `adapters/` and
  `training/`, described in `data/*.jsonl`.

Attempts by models whose terms restrict training on their output are excluded from the
public set. Attempts on the competition's own tasks are excluded until the hosts allow
their release.

## Contributors

{chr(10).join('- ' + n for n in names)}
"""
    (base / "README.md").write_text(card, encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("discover")
    d.add_argument("--refs-file", default="known-refs.txt")
    f = sub.add_parser("fetch")
    f.add_argument("--allow-large", action="append", default=[], metavar="OWNER/SLUG",
                   help="fetch this dataset even above the size cap (repeatable)")
    f.add_argument("--max-dataset-gb", type=float, default=MAX_DATASET_GB,
                   help=f"refuse a dataset larger than this (default {MAX_DATASET_GB:g})")
    f.add_argument("--max-unpacked-gb", type=float, default=MAX_UNPACKED_GB,
                   help=f"refuse a download whose archives unpack to more (default {MAX_UNPACKED_GB:g})")
    f.add_argument("--max-ratio", type=float, default=MAX_RATIO,
                   help=f"refuse an archive that unpacks to more times its size (default {MAX_RATIO})")
    f.add_argument("--max-files", type=int, default=MAX_ARCHIVE_FILES,
                   help=f"refuse an archive with more files (default {MAX_ARCHIVE_FILES:,})")
    f.add_argument("--min-free-gb", type=float, default=MIN_FREE_GB,
                   help=f"free space the drive keeps (default {MIN_FREE_GB:g})")
    i = sub.add_parser("ingest")
    i.add_argument("dirs", nargs="*")
    i.add_argument("--local-owner", help="Kaggle username for local test folders that fetch did not download")
    i.add_argument("--dirs-file", help="a file with one folder per line (pipeline.py: names stay out of the log)")
    rc = sub.add_parser("resolve-collision")
    rc.add_argument("fingerprint")
    rc.add_argument("--keep", required=True, help="the owner who keeps the attempt, or none")
    rc.add_argument("--note")
    q = sub.add_parser("regrade-queue")
    q.add_argument("--out", default="store/regrade-queue.jsonl")
    q.add_argument("--curator", default=pack.CURATOR_KAGGLE, help="owner whose contribution is only sampled")
    q.add_argument("--curator-sample", type=int, default=CURATOR_SAMPLE,
                   help=f"how many of the curator's attempts (and task reference fixes) to regrade "
                        f"(default {CURATOR_SAMPLE})")
    ri = sub.add_parser("regrade-import")
    ri.add_argument("path")
    r = sub.add_parser("report")
    r.add_argument("--out", default="reports")
    r.add_argument("--teams", help="CSV of Kaggle usernames and teams (the competition leaderboard download)")
    r.add_argument("--curator", default=pack.CURATOR_KAGGLE, help="listed apart, outside every comparison")
    e = sub.add_parser("export")
    e.add_argument("--out", required=True)
    e.add_argument("--shard-mb", type=int, default=200)
    e.add_argument("--no-snapshots", action="store_true", help="leave repository snapshots out")
    ap_ok = sub.add_parser("approve-public", help="add a contributor's public bucket to the local approval list")
    ap_ok.add_argument("owner", help="the contributor's Kaggle username")
    ap_ok.add_argument("--approvals", help="the local approval list (default: approvals/approvals.json)")
    ap_ok.add_argument("--bucket", help="the public bucket folder (default: the ingested one)")
    ap_ok.add_argument("--revoke", action="store_true", help="remove the contributor's approval instead")
    args = ap.parse_args(argv)
    if args.cmd == "discover":
        discover(Path(args.refs_file))
    elif args.cmd == "fetch":
        fetch(Limits(args.max_dataset_gb, args.max_unpacked_gb, args.max_ratio, args.max_files, args.min_free_gb),
              args.allow_large)
    elif args.cmd == "ingest":
        ingest(args.dirs, args.local_owner, args.dirs_file)
    elif args.cmd == "resolve-collision":
        resolve_collision(args.fingerprint, args.keep, args.note)
    elif args.cmd == "regrade-queue":
        regrade_queue(Path(args.out), args.curator, args.curator_sample)
    elif args.cmd == "regrade-import":
        regrade_import(Path(args.path))
    elif args.cmd == "report":
        report(Path(args.out), args.teams, args.curator)
    elif args.cmd == "export":
        export(Path(args.out), args.shard_mb, snapshots=not args.no_snapshots)
    elif args.cmd == "approve-public":
        approve_public(args.owner, Path(args.approvals) if args.approvals else None, args.bucket, args.revoke)


if __name__ == "__main__":
    main()
