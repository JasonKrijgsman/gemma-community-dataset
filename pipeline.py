#!/usr/bin/env python3
"""The curator's daily pipeline for the community dataset.

    python pipeline.py daily [--dry-run] [--root A:\\gemma-community-dataset] [--workers 8]

Runs, in order, each as its own step: discover, fetch, ingest, regrade-queue, regrade,
regrade-import, grade-cloud, report, recognition, export. collect.py, recognition.py,
tools/regrade.py and cloudgrade.py do the work; this file only orders them, skips work already
done and keeps a log.

Strangers' code never runs on this PC. regrade grades only the curator's own sample in WSL.
grade-cloud grades strangers' competition-task attempts on throwaway VMs in the dedicated Google
Cloud project, only when ROOT/cloud-grading.json says "enabled": true, at most weekly (or when 5
new contributors wait) and within its euro cap. Log lines and the summary name contributions by
short hashes and fixed reason codes, never by contributed text.

Layout under --root: inbox/ (downloads), store/ (the index), reports/ (one private folder per
contributor), recognition/<date>/ (cards, badges and lists), release/<date>/ (the release
folders), logs/ (one .log and one .json per run, plus last-verdict.txt), state/ (what the
pipeline already did).

Safety. The first failing step stops the run; later steps never run on half-done input.
recognition and export build in a .partial folder and are renamed into place only when
complete, so deliver.py never sees half a release. Nothing here uploads, shares or posts:
that is deliver.py, and only with --yes.

Discovery. The Kaggle CLI 2.2.4 lists public search results, your own datasets (-m) and a
user's public datasets (--user). It has no option for datasets shared with you. Its SDK
defines that selection (DATASET_SELECTION_GROUP_SHARED_WITH_USER = 13), but the CLI never
sends it and nobody has checked that the server honours it. So discovery is public search
plus refs.txt under --root, which the curator keeps. --shared-discovery tries the SDK route
in WSL and adds what it finds; it is off by default until it is checked once by hand.

The Kaggle token stays in the environment of the Kaggle calls only (KAGGLE_API_TOKEN, passed
to WSL with WSLENV) and is scrubbed from every log line.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cloudgrade  # noqa: E402  (the grade-cloud step; short tags for log lines)

DEFAULT_ROOT = r"A:\gemma-community-dataset"
DISTRO = "Ubuntu-24.04"
WSL_KAGGLE = "/root/gemma-agent/venv/bin/kaggle"
COMPETITION_TASKS = "/root/gemma-agent/data/gemma-4-developer-agent"
STEPS = ("discover", "fetch", "ingest", "regrade-queue", "regrade", "regrade-import", "grade-cloud", "report",
         "recognition", "export")
STYLES = ("tiles", "night", "hero")
TOKEN_VARS = ("KAGGLE_API_TOKEN", "KAGGLE_KEY", "HF_TOKEN")
TOKEN_RE = re.compile(r"(KGAT_[A-Za-z0-9]+|hf_[A-Za-z0-9]{20,})")


class StepFailed(Exception):
    pass


# ----------------------------------------------------------------------------- helpers

def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def scrub(text: str) -> str:
    """Remove every known secret value and token-shaped string from a log line."""
    text = str(text)
    for var in TOKEN_VARS:
        val = os.environ.get(var)
        if val and len(val) >= 6:
            text = text.replace(val, "[redacted]")
    return TOKEN_RE.sub("[redacted]", text)


def child_env(kaggle: bool) -> dict:
    """Environment for a child. Only Kaggle calls keep the token."""
    env = dict(os.environ)
    if not kaggle:
        for var in TOKEN_VARS:
            env.pop(var, None)
        parts = [p for p in env.get("WSLENV", "").split(":") if p and p.split("/")[0] not in TOKEN_VARS]
        if parts:
            env["WSLENV"] = ":".join(parts)
        else:
            env.pop("WSLENV", None)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def wsl_path(path, root: Path, wsl_root: str | None) -> str:
    """A Windows path under root (drive or UNC form) as WSL sees it. Unchanged without a WSL root."""
    text = str(path)
    if not wsl_root:
        return text
    for base in {str(root), os.path.realpath(str(root))}:
        b = base.rstrip("\\/")
        if text.lower().startswith(b.lower()) and (len(text) == len(b) or text[len(b)] in "\\/"):
            rest = text[len(b):].replace("\\", "/").lstrip("/")
            return wsl_root.rstrip("/") + ("/" + rest if rest else "")
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", text)
    if m:
        return f"/mnt/{m.group(1).lower()}/" + m.group(2).replace("\\", "/")
    return text


def default_wsl_root(root: Path) -> str | None:
    drive = PureWindowsPath(str(root)).drive
    if re.fullmatch(r"[A-Za-z]:", drive or ""):
        return "/mnt/" + drive[0].lower() + "/" + "/".join(PureWindowsPath(str(root)).parts[1:])
    return None


def store_digest(root: Path) -> str | None:
    """A fingerprint of everything recognition and export read from the store."""
    db = root / "store" / "master.sqlite"
    if not db.is_file():
        return None
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    h = hashlib.sha256()
    try:
        for sql in ("SELECT key, ref, version_time, path, public_counts_ok FROM contributions ORDER BY key",
                    "SELECT key, regrade_resolved, duplicate_of, collision FROM attempts ORDER BY key",
                    "SELECT key, reference_resolved FROM tasks ORDER BY key"):
            try:
                for row in con.execute(sql):
                    h.update(json.dumps(row, default=str).encode("utf-8"))
            except sqlite3.Error:
                h.update(sql.encode())
    finally:
        con.close()
    return h.hexdigest()[:32]


def tree_manifest(folder: Path) -> dict:
    out = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file() and p.name != "COMPLETE.json":
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            out[p.relative_to(folder).as_posix()] = h.hexdigest()
    return out


def complete(folder: Path) -> dict | None:
    rec = read_json(folder / "COMPLETE.json")
    return rec if isinstance(rec, dict) else None


def swap_in(partial: Path, final: Path, record: dict):
    """Mark partial complete, keep any older final under a superseded name, rename into place."""
    record = dict(record, files=tree_manifest(partial), completed_utc=now())
    write_json(partial / "COMPLETE.json", record)
    if final.exists():
        final.rename(final.with_name(final.name + ".superseded-" + time.strftime("%H%M%S")))
    partial.rename(final)


# ----------------------------------------------------------------------------- the run

class Run:
    def __init__(self, args):
        self.args = args
        self.root = Path(args.root)
        self.date = args.date or datetime.date.today().isoformat()
        self.run_id = time.strftime("%Y%m%d-%H%M%S") + ("-dry" if args.dry_run else "")
        self.logs = self.root / "logs"
        self.state = self.root / "state"
        self.log_path = self.logs / f"daily-{self.run_id}.log"
        self.summary = {"run_id": self.run_id, "root": str(self.root), "date": self.date,
                        "dry_run": bool(args.dry_run), "started_utc": now(), "steps": []}
        if args.wsl_root == "none":
            self.wsl_root = None
        else:
            self.wsl_root = args.wsl_root or default_wsl_root(self.root)
        self.python = args.python or sys.executable

    def log(self, text):
        line = scrub(text)
        print(line, flush=True)
        self.logs.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")

    def run_cmd(self, cmd, kaggle=False, env_extra=None, cwd=None):
        """Run one command with cwd=root, its output in the log. Returns its stdout."""
        self.log("$ " + " ".join(str(c) for c in cmd))
        env = child_env(kaggle)
        env.update(env_extra or {})
        res = subprocess.run([str(c) for c in cmd], cwd=str(cwd or self.root), env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace")
        for line in (res.stdout or "").splitlines():
            self.log("  " + line)
        if res.returncode != 0:
            raise StepFailed(f"{Path(str(cmd[0])).name} exited with {res.returncode}")
        return res.stdout or ""

    def collect(self, *args, kaggle=False):
        env = {}
        if kaggle:
            env["KAGGLE_CMD"] = self.kaggle_cmd()
        return self.run_cmd([self.python, HERE / "collect.py", *args], kaggle=kaggle, env_extra=env)

    def kaggle_cmd(self) -> str:
        if os.environ.get("KAGGLE_CMD"):
            return os.environ["KAGGLE_CMD"]
        parts = [self.python, str(HERE / "pipeline.py"), "kaggle-shim", "--root", str(self.root),
                 "--wsl-root", self.wsl_root or "none"]
        if any(re.search(r"\s", p) for p in parts):
            raise StepFailed("a path in the Kaggle command holds a space; set KAGGLE_CMD yourself")
        return " ".join(parts)

    # -- steps -----------------------------------------------------------------

    def plan(self, step) -> str:
        r = self.root
        return {
            "discover": f"collect.py discover --refs-file {self.refs_file()} (Kaggle search plus the refs file)",
            "fetch": f"collect.py fetch: new or updated datasets into {r / 'inbox'}, within the size limits",
            "ingest": "collect.py ingest of download folders whose fetch stamp changed since the last run",
            "regrade-queue": f"collect.py regrade-queue --out {r / 'store' / 'regrade-queue.jsonl'}",
            "regrade": f"tools/regrade.py in WSL {DISTRO}, {self.args.workers} workers, results appended to "
                       f"{r / 'store' / 'regrade-results.jsonl'}; skipped when the queue is empty",
            "regrade-import": "collect.py regrade-import store/regrade-results.jsonl",
            "grade-cloud": "cloudgrade.py: strangers' competition-task attempts on throwaway cloud VMs, only when "
                           "cloud-grading.json enables it, weekly or at 5 waiting contributors, within the euro cap",
            "report": f"collect.py report --out {r / 'reports'}",
            "recognition": f"recognition.py plus all three card styles and badges (SVG and PNG) into "
                           f"{r / 'recognition' / self.date}; skipped when the store did not change",
            "export": f"collect.py export into {r / 'release' / self.date}; skipped when the store did not change",
        }[step]

    def refs_file(self) -> Path:
        return self.state / "refs-merged.txt" if self.args.shared_discovery else self.root / "refs.txt"

    def step_discover(self):
        if self.args.shared_discovery:
            found = self.shared_refs()
            own = (self.root / "refs.txt").read_text(encoding="utf-8") if (self.root / "refs.txt").exists() else ""
            self.state.mkdir(parents=True, exist_ok=True)
            (self.state / "refs-merged.txt").write_text(own + "\n" + "\n".join(found) + "\n", encoding="utf-8")
        self.collect("discover", "--refs-file", str(self.refs_file()), kaggle=True)
        return "ran"

    def shared_refs(self):
        """Datasets shared with the curator, through the SDK selection the CLI does not expose."""
        code = ("from kaggle.api.kaggle_api_extended import KaggleApi\n"
                "from kagglesdk.datasets.types.dataset_api_service import ApiListDatasetsRequest\n"
                "from kagglesdk.datasets.types.dataset_enums import DatasetSelectionGroup\n"
                "api=KaggleApi(); api.authenticate()\n"
                "tok=''\n"
                "with api.build_kaggle_client() as k:\n"
                "  for _ in range(50):\n"
                "    r=ApiListDatasetsRequest(); r.group=DatasetSelectionGroup.DATASET_SELECTION_GROUP_SHARED_WITH_USER\n"
                "    r.page_size=200; r.page_token=tok\n"
                "    res=k.datasets.dataset_api_client.list_datasets(r)\n"
                "    for d in res.datasets: print(d.ref)\n"
                "    tok=res.next_page_token\n"
                "    if not tok: break\n")
        out = self.run_cmd(["wsl.exe", "-d", DISTRO, "-e", "/root/gemma-agent/venv/bin/python", "-c", code], kaggle=True)
        return [ln.strip() for ln in out.splitlines() if re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", ln.strip())]

    def step_fetch(self):
        args = ["fetch"]
        for ref in self.args.allow_large or []:
            args += ["--allow-large", ref]
        if self.args.min_free_gb is not None:
            args += ["--min-free-gb", str(self.args.min_free_gb)]
        out = self.collect(*args, kaggle=True)
        # A refused download (too big, too packed, no room) keeps its previous copy and does not
        # stop the run. The summary gets "dataset TAG: CODE" per refusal (inbox/refused.jsonl maps
        # the tag to the dataset); the verdict line gets the count only.
        refused = [ln.split("refused:", 1)[1].split(";", 1)[0].strip() for ln in out.splitlines()
                   if ln.startswith("  refused:")]
        if refused:
            self.summary["refused_downloads"] = refused
        failed = [ln.split("failed:", 1)[1].split(";", 1)[0].strip() for ln in out.splitlines()
                  if ln.startswith("  failed:")]
        if failed:
            raise StepFailed("download failed for " + ", ".join(failed))
        if refused:
            return (f"ran: {len(refused)} refused: " + " | ".join(refused) +
                    " (inbox/refused.jsonl has the datasets; --allow-large OWNER/SLUG lifts the size cap)")
        return "ran"

    def step_ingest(self):
        inbox = self.root / "inbox"
        seen = read_json(self.state / "ingested.json", {}) or {}
        todo, stamps = [], {}
        for stamp in sorted(inbox.glob("*.fetched.json")) if inbox.is_dir() else []:
            folder = stamp.with_name(stamp.name[:-len(".fetched.json")])
            sig = hashlib.sha256(stamp.read_bytes()).hexdigest()
            stamps[folder.name] = sig
            if folder.is_dir() and seen.get(folder.name) != sig:
                todo.append(folder)
        if not todo:
            return "skipped: nothing new since the last ingest"
        # Folder names hold owners and slugs: they go in a file, never on the logged command line.
        listing = self.state / "ingest-dirs.txt"
        self.state.mkdir(parents=True, exist_ok=True)
        listing.write_text("".join(str(f) + "\n" for f in todo), encoding="utf-8")
        out = self.collect("ingest", "--dirs-file", str(listing))
        rejected = [ln for ln in out.splitlines() if ln.startswith("REJECTED")]
        for f in todo:
            if not any(f"bucket {cloudgrade.short_tag(f.name)}:" in ln for ln in rejected):
                seen[f.name] = stamps[f.name]
        write_json(self.state / "ingested.json", seen)
        return f"ran: {len(todo)} folder(s), {len(rejected)} rejected (see log)"

    def step_regrade_queue(self):
        self.collect("regrade-queue", "--out", str(self.root / "store" / "regrade-queue.jsonl"),
                     "--curator", self.args.curator)
        return "ran"

    def curator_task_files(self):
        """tasks.jsonl files of the curator's own ingested buckets (review A4: never the whole inbox)."""
        db = self.root / "store" / "master.sqlite"
        if not db.is_file():
            return []
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            rows = con.execute("SELECT DISTINCT t.row_path FROM tasks t JOIN contributions c ON c.key=t.contribution "
                               "WHERE c.owner=? ORDER BY t.row_path", (self.args.curator,)).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            con.close()
        return [r[0] for r in rows if r[0]]

    def regrade_command(self, queue: Path, out: Path):
        custom = os.environ.get("PIPELINE_REGRADE_CMD")
        tasks = [wsl_path(p, self.root, self.wsl_root) for p in self.curator_task_files()]
        if self.wsl_root or not tasks:
            tasks.append(COMPETITION_TASKS)
        tail = ["--queue", wsl_path(queue, self.root, self.wsl_root),
                "--out", wsl_path(out, self.root, self.wsl_root), "--jobs", str(self.args.workers)]
        for t in tasks + list(self.args.tasks or []):
            tail += ["--tasks", t]
        if custom:
            return json.loads(custom) + tail
        script = wsl_path(HERE / "tools" / "regrade.py", HERE, "/mnt/" + str(HERE)[0].lower() + "/" +
                          "/".join(PureWindowsPath(str(HERE)).parts[1:]))
        return ["wsl.exe", "-d", DISTRO, "-e", "python3", script] + tail

    def step_regrade(self):
        queue = self.root / "store" / "regrade-queue.jsonl"
        out = self.root / "store" / "regrade-results.jsonl"
        lines = [json.loads(ln) for ln in queue.read_text(encoding="utf-8").splitlines() if ln.strip()] \
            if queue.exists() else []
        done = set()
        if out.exists():
            for ln in out.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if r.get("resolved") is not None:
                    done.add(r.get("attempt_key"))
        todo = [ln for ln in lines if ln.get("attempt_key") not in done]
        if not todo:
            return "skipped: nothing left to grade"
        wq = self.state / "regrade-queue-wsl.jsonl"
        self.state.mkdir(parents=True, exist_ok=True)
        with open(wq, "w", encoding="utf-8", newline="\n") as f:
            for ln in todo:
                f.write(json.dumps(dict(ln, patch_path=wsl_path(ln["patch_path"], self.root, self.wsl_root))) + "\n")
        if self.wsl_root and not os.environ.get("PIPELINE_REGRADE_CMD"):
            probe = subprocess.run(["wsl.exe", "-d", DISTRO, "-e", "test", "-f", self.wsl_root + "/store/master.sqlite"],
                                   env=child_env(False))
            if probe.returncode != 0:
                if not self.args.mount_wsl:
                    raise StepFailed(f"{self.wsl_root} is not reachable in WSL; mount it (docs/operations.md) "
                                     "or pass --mount-wsl")
                mnt = "/".join(self.wsl_root.split("/")[:3])
                self.run_cmd(["wsl.exe", "-d", DISTRO, "-u", "root", "-e", "mount", "-t", "drvfs",
                              PureWindowsPath(str(self.root)).drive, mnt])
        self.run_cmd(self.regrade_command(wq, out))
        return f"ran: {len(todo)} queued"

    def step_regrade_import(self):
        out = self.root / "store" / "regrade-results.jsonl"
        if not out.exists():
            return "skipped: no results file"
        self.collect("regrade-import", str(out))
        return "ran"

    def step_grade_cloud(self):
        """Strangers' competition-task attempts on throwaway cloud VMs. Off without the curator's
        cloud-grading.json (fail closed); the batch script itself refuses a plan above the cap."""
        return cloudgrade.pipeline_step(self.root, lambda cmd: self.run_cmd(cmd), log=self.log)

    def step_report(self):
        args = ["report", "--out", str(self.root / "reports")]
        if self.args.teams:
            args += ["--teams", self.args.teams]
        self.collect(*args)
        return "ran"

    def step_recognition(self):
        final = self.root / "recognition" / self.date
        digest = store_digest(self.root)
        old = complete(final) if final.exists() else None
        if old and old.get("store_digest") == digest:
            return "skipped: store unchanged since this date's cards"
        partial = final.with_name(final.name + ".partial")
        if partial.exists():
            partial.rename(partial.with_name(partial.name + "-abandoned-" + time.strftime("%H%M%S")))
        cmd = [self.python, HERE / "recognition.py", "--store", self.root / "store" / "master.sqlite",
               "--out", partial, "--date", self.date]
        if self.args.teams:
            cmd += ["--teams", self.args.teams]
        if self.args.no_png:
            cmd.append("--no-png")
        self.run_cmd(cmd)
        made = self.cards(partial)
        swap_in(partial, final, {"kind": "recognition", "store_digest": digest, "date": self.date,
                                 "cards": made})
        return f"ran: {made} contributor(s), {len(STYLES)} styles each"

    def cards(self, out: Path) -> int:
        """All three styles and a badge per contributor, as SVG and PNG. Uses recognition.py's own
        files when it already writes them (cards/<user>-<style>.svg); fills in the rest."""
        sys.path.insert(0, str(HERE))
        import cards as C  # noqa: E402  (read-only use)
        import recognition as R  # noqa: E402
        res = R.recognise(R.read_store(self.root / "store" / "master.sqlite"),
                          R.read_teams(self.args.teams) if self.args.teams else None)
        (out / "cards").mkdir(parents=True, exist_ok=True)
        (out / "badges").mkdir(parents=True, exist_ok=True)
        items, n = [], 0
        for owner, p in sorted(res["people"].items()):
            if not p.get("file"):
                continue
            n += 1
            card = R.card_data(res, owner)
            team = res["teams"][p["team"]]
            hardest = card.get("hardest")
            strip = [(0.0, ("untried", "tried", "fixed", "rare")[b]) for b in card.get("strip") or b""]
            stats = {"name": p["name"], "team": card.get("team"),
                     "model_class": R.class_label(team["primary"]) if team.get("primary") else "",
                     "attempts": card.get("attempts"),
                     "tasks_fixed": (card.get("fixed") or 0) - (card.get("comp_fixed") or 0),
                     "competition_fixed": card.get("comp_fixed"), "rare_fixes": card.get("rare"),
                     "hardest_fix_n": R.one_in(hardest) if hardest else None, "tasks_built": card.get("built"),
                     "strip": [(1 - i / max(1, len(strip)), s) for i, (_, s) in enumerate(strip)],
                     "dataset_attempts": res["field"]["attempts"], "dataset_contributors": res["field"]["contributors"]}
            for style in STYLES:
                svg = out / "cards" / f"{p['file']}-{style}.svg"
                if not svg.exists():
                    svg.write_text(C.render_card(stats, style), encoding="utf-8", newline="\n")
                items.append((svg, 1))
            badge = out / "badges" / f"{p['file']}.svg"
            if not badge.exists():
                badge.write_text(C.render_badge(stats), encoding="utf-8", newline="\n")
            items.append((badge, 2))
        if self.args.no_png:
            return n
        missing = [(s, k) for s, k in items if not s.with_suffix(".png").exists()]
        problem = R.png_problem() if missing else None  # resvg only (GEMMA_RESVG); never Chrome
        if problem:
            raise StepFailed(f"no PNG copies: {problem}")
        if missing:
            R.write_pngs(missing, R.find_resvg())
        still = [str(s.with_suffix(".png").name) for s, _ in items if not s.with_suffix(".png").exists()]
        if still:
            raise StepFailed(f"{len(still)} PNG copies failed, first {still[0]}")
        return n

    def step_export(self):
        final = self.root / "release" / self.date
        digest = store_digest(self.root)
        old = complete(final) if final.exists() else None
        if old and old.get("store_digest") == digest:
            return "skipped: store unchanged since this date's release"
        partial = final.with_name(final.name + ".partial")
        if partial.exists():
            partial.rename(partial.with_name(partial.name + "-abandoned-" + time.strftime("%H%M%S")))
        self.collect("export", "--out", str(partial))
        swap_in(partial, final, {"kind": "release", "store_digest": digest, "date": self.date})
        return "ran"

    # -- driver ----------------------------------------------------------------

    def daily(self) -> int:
        self.log(f"daily run {self.run_id} on {self.root}" + (" (dry run: nothing runs)" if self.args.dry_run else ""))
        verdict, code = "PASS", 0
        for step in STEPS:
            entry = {"step": step, "started_utc": now()}
            self.summary["steps"].append(entry)
            if self.args.dry_run:
                entry.update(status="planned", detail=self.plan(step))
                self.log(f"[{step}] would run: {self.plan(step)}")
                continue
            self.log(f"[{step}] start")
            t0 = time.monotonic()
            try:
                detail = getattr(self, "step_" + step.replace("-", "_"))()
                entry.update(status="skipped" if detail.startswith("skipped") else "ok", detail=detail)
            except StepFailed as exc:
                entry.update(status="failed", detail=scrub(str(exc)))
            except Exception as exc:  # noqa: BLE001 - any error stops the run cleanly
                entry.update(status="failed", detail=scrub(f"{type(exc).__name__}: {exc}"))
            entry["seconds"] = round(time.monotonic() - t0, 1)
            detail = entry.get("detail", "")
            self.log(f"[{step}] " + (detail if entry["status"] == "skipped" else f"{entry['status']}: {detail}"))
            if entry["status"] == "failed":
                verdict, code = f"FAIL at {step}: {entry['detail']}", 1
                break
        if self.args.dry_run:
            verdict = "DRY RUN: nothing ran"
        elif self.summary.get("refused_downloads"):
            verdict += f" ({len(self.summary['refused_downloads'])} download(s) refused, see daily-{self.run_id}.json)"
        self.summary.update(finished_utc=now(), verdict=verdict)
        write_json(self.logs / f"daily-{self.run_id}.json", self.summary)
        (self.logs / "last-verdict.txt").write_text(f"{now()} {verdict} ({self.log_path.name})\n", encoding="utf-8")
        self.log(f"verdict: {verdict}")
        return code


def kaggle_shim(argv) -> int:
    """KAGGLE_CMD for collect.py: the Kaggle CLI in WSL, with Windows paths under root translated."""
    ap = argparse.ArgumentParser(prog="pipeline.py kaggle-shim")
    ap.add_argument("--root", required=True)
    ap.add_argument("--wsl-root", required=True)
    a, rest = ap.parse_known_args(argv)
    root, wroot = Path(a.root), (None if a.wsl_root == "none" else a.wsl_root)
    args = [wsl_path(x, root, wroot) if re.match(r"^([A-Za-z]:|\\\\)", x) else x for x in rest]
    return subprocess.run(["wsl.exe", "-d", DISTRO, "-e", WSL_KAGGLE] + args).returncode


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["kaggle-shim"]:
        return kaggle_shim(argv[1:])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("daily", help="run every step in order")
    d.add_argument("--root", default=os.environ.get("COMMUNITY_ROOT", DEFAULT_ROOT))
    d.add_argument("--dry-run", action="store_true", help="show each step, run nothing")
    d.add_argument("--workers", type=int, default=8, help="regrade workers (1 to 8)")
    d.add_argument("--date", help="release date YYYY-MM-DD (default today)")
    d.add_argument("--teams", help="team CSV for report and recognition")
    d.add_argument("--tasks", action="append", help="extra WSL task source for regrade (repeatable)")
    d.add_argument("--wsl-root", help="root as WSL sees it (default /mnt/<drive>/...; 'none' for no WSL)")
    d.add_argument("--mount-wsl", action="store_true", help="mount the root's drive in WSL when it is missing")
    d.add_argument("--shared-discovery", action="store_true", help="also list datasets shared with you (unverified)")
    d.add_argument("--allow-large", action="append", metavar="OWNER/SLUG",
                   help="fetch this dataset even above the size cap (repeatable)")
    d.add_argument("--min-free-gb", type=float, help="free space fetch keeps on the drive (default collect.py's 60)")
    d.add_argument("--no-png", action="store_true", help="SVG only (tests)")
    d.add_argument("--python", help="interpreter for collect.py and recognition.py (default this one)")
    d.add_argument("--curator", default="jasonkrijgsman", help="the only owner whose attempts are graded on this PC")
    a = ap.parse_args(argv)
    if not 1 <= a.workers <= 8:
        ap.error("--workers must be 1 to 8")
    return Run(a).daily()


if __name__ == "__main__":
    sys.exit(main())
