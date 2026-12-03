#!/usr/bin/env python3
"""The curator's outward steps, one at a time. Without --yes each step only prints what it
would do. With --yes it does that one step.

    python deliver.py hf-release     [--yes] [--hf-repo USER/NAME]   public release to Hugging Face
    python deliver.py kaggle-private [--yes]                         version the private Kaggle dataset
    python deliver.py packs          [--yes]                         one private Kaggle dataset per contributor
    python deliver.py approvals      [--yes]                         version the PUBLIC approval list
    python deliver.py announce       [--yes]                         draft a forum update (never posts)

Common options: --root (default A:\\gemma-community-dataset), --date (default the newest
complete release). Every step reads only a release folder that pipeline.py marked complete,
and checks its files against that record first.

Refusals. Nothing from a private bucket goes to a public destination: hf-release refuses a
path with a private/ part, the curator-only field report, any attempt row on a competition
task, by a restricted model or from a private contribution, and any public bucket in the
store that fails pack.check. packs refuse any file outside the pack's own list.

Kaggle has no share command. packs writes SHARING-CHECKLIST.md: one dataset URL and the
username to add as a viewer, per contributor. That click is the curator's.

approvals sends <root>/approvals/approvals.json (written by `collect.py approve-public`) as
the public dataset pack.APPROVALS_DATASET in the curator's account. `pack.py publish` reads
it and publishes a contributor's own public copy only when it names their Kaggle username and
the exact SHA-256 of their public/SHA256SUMS. The step refuses a damaged list and any other
file; the list holds only usernames, checksums and times.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pipeline  # noqa: E402

CURATOR = "jasonkrijgsman"
STYLES = pipeline.STYLES
PRIVATE_SLUG = "gemma4-agent-community-private"
PACK_FILES = re.compile(r"^(report\.md|dataset-metadata\.json|"
                        r"cards/[A-Za-z0-9._-]+-(tiles|night|hero)\.(png|svg)|badges/[A-Za-z0-9._-]+\.(png|svg))$")
APPROVAL_FILES = {"approvals.json", "dataset-metadata.json"}


class Refused(Exception):
    pass


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def checked(folder: Path) -> Path:
    """The folder, when pipeline.py marked it complete and no file changed since."""
    rec = pipeline.complete(folder)
    if not rec:
        raise Refused(f"{folder} is not marked complete by pipeline.py")
    now = pipeline.tree_manifest(folder)
    if now != rec.get("files"):
        raise Refused(f"{folder} changed after pipeline.py finished it; run the pipeline again")
    return folder


def newest(root: Path, sub: str, date: str | None) -> Path:
    if date:
        return checked(root / sub / date)
    dated = sorted(p for p in (root / sub).glob("????-??-??") if p.is_dir() and pipeline.complete(p))
    if not dated:
        raise Refused(f"no complete folder under {root / sub}")
    return checked(dated[-1])


def public_problems(folder: Path) -> list:
    """Reasons a folder must not go to a public destination."""
    bad = []
    for p in folder.rglob("*"):
        rel = p.relative_to(folder)
        if "private" in [x.lower() for x in rel.parts]:
            bad.append(f"{rel.as_posix()}: from a private bucket")
        elif p.name == "FIELD-curator-only.md":
            bad.append(f"{rel.as_posix()}: curator-only report")
        elif p.name == "attempts.jsonl" and p.is_file():
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("competition_task") or row.get("restricted_teacher") or \
                        str(row.get("contribution", "")).endswith(":private"):
                    bad.append(f"{rel.as_posix()}:{n}: private attempt {row.get('attempt_key')}")
    return bad


def store_public_buckets_fail(root: Path) -> list:
    import pack
    db = root / "store" / "master.sqlite"
    if not db.is_file():
        return []
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        paths = [r[0] for r in con.execute("SELECT path FROM contributions WHERE bucket='public'")]
    finally:
        con.close()
    out = []
    for p in paths:
        errors, _ = pack.check(Path(p), quiet=True)
        if errors:
            out.append(f"{p}: fails pack.check: {errors[0]}")
    return out


class Deliver:
    def __init__(self, a):
        self.a = a
        self.root = Path(a.root)
        self.yes = a.yes
        self.out = self.root / "deliver"

    def do(self, cmd, kaggle=False):
        print(("RUN  " if self.yes else "WOULD RUN  ") + " ".join(str(c) for c in cmd))
        if not self.yes:
            return 0
        env = pipeline.child_env(kaggle)
        if kaggle and not os.environ.get("KAGGLE_CMD"):
            pass
        res = subprocess.run([str(c) for c in cmd], env=env)
        if res.returncode != 0:
            raise Refused(f"{cmd[0]} exited with {res.returncode}; stopped")
        return 0

    def kaggle(self):
        if os.environ.get("KAGGLE_CMD"):
            return os.environ["KAGGLE_CMD"].split()
        root = str(self.root)
        wroot = pipeline.default_wsl_root(self.root) or "none"
        return [sys.executable, str(HERE / "pipeline.py"), "kaggle-shim", "--root", root, "--wsl-root", wroot]

    def stage(self, name: str) -> Path:
        d = self.out / name
        if d.exists():
            shutil.rmtree(d)  # only ever the pipeline's own staging folder
        d.mkdir(parents=True)
        return d

    # -- steps -----------------------------------------------------------------

    def hf_release(self):
        rel = newest(self.root, "release", self.a.date)
        rec = newest(self.root, "recognition", self.a.date)
        user = self.a.hf_user or os.environ.get("HF_USER") or "<hf-user>"
        repo = self.a.hf_repo or f"{user}/gemma4-agent-community"
        if "<hf-user>" in repo and self.yes:
            raise Refused("name the Hugging Face user (--hf-user or --hf-repo)")
        stage = self.stage(f"{rel.name}-hf")
        if (rel / "public").is_dir():
            shutil.copytree(rel / "public", stage, dirs_exist_ok=True)
        for name in ("CONTRIBUTORS.md", "RARE-FIXES.md", "CITATION.cff", "citation.bib", "index.md"):
            if (rec / name).is_file():
                shutil.copyfile(rec / name, stage / name)
        for sub in ("cards", "badges"):
            if (rec / sub).is_dir():
                (stage / sub).mkdir(exist_ok=True)
                for f in (rec / sub).iterdir():
                    if sub == "badges" or re.search(r"-(tiles|night|hero)\.(png|svg)$", f.name):
                        shutil.copyfile(f, stage / sub / f.name)
        problems = public_problems(stage) + store_public_buckets_fail(self.root)
        if problems:
            raise Refused("hf-release refused:\n  " + "\n  ".join(problems[:20]))
        n = sum(1 for p in stage.rglob("*") if p.is_file())
        print(f"Staged {n} files for {repo} in {stage}")
        self.do(["hf", "repo", "create", repo, "--repo-type", "dataset", "--exist-ok"])
        self.do(["hf", "upload", repo, stage, ".", "--repo-type", "dataset",
                 "--commit-message", f"Release {rel.name}"])

    def kaggle_private(self):
        rel = newest(self.root, "release", self.a.date)
        src = rel / "private"
        if not src.is_dir() or not any(src.rglob("*.jsonl")):
            print("No private release to send.")
            return
        stage = self.stage(f"{rel.name}-kaggle-private")
        shutil.copytree(src, stage, dirs_exist_ok=True)
        ref = f"{CURATOR}/{PRIVATE_SLUG}"
        pipeline.write_json(stage / "dataset-metadata.json", {
            "title": "Gemma 4 agent community dataset (private)", "id": ref,
            "licenses": [{"name": "other"}], "keywords": []})
        state = pipeline.read_json(self.root / "state" / "delivered.json", {}) or {}
        if state.get(ref):
            self.do(self.kaggle() + ["datasets", "version", "-p", str(stage), "-m", f"Release {rel.name}",
                                     "--dir-mode", "zip", "--delete-old-versions"], kaggle=True)
        else:
            self.do(self.kaggle() + ["datasets", "create", "-p", str(stage), "--dir-mode", "zip"], kaggle=True)
        if self.yes:
            state[ref] = rel.name
            pipeline.write_json(self.root / "state" / "delivered.json", state)
        print(f"Private dataset: https://www.kaggle.com/datasets/{ref} (stays private: no --public flag is ever passed)")

    def packs(self):
        rec = newest(self.root, "recognition", self.a.date)
        reports = self.root / "reports"
        state = pipeline.read_json(self.root / "state" / "delivered.json", {}) or {}
        check = ["# Sharing clicks", "", "Kaggle has no share command. For each dataset: open the link, "
                 "choose Settings, then Sharing, add the username as a viewer, and check the page says Private.", ""]
        n = 0
        for folder in sorted(p for p in reports.iterdir() if p.is_dir()) if reports.is_dir() else []:
            user = folder.name
            meta = pipeline.read_json(folder / "dataset-metadata.json") or {}
            ref = meta.get("id")
            if not ref:
                continue
            stage = self.stage(f"packs/{user}")
            for name in ("report.md", "dataset-metadata.json"):
                if (folder / name).is_file():
                    shutil.copyfile(folder / name, stage / name)
            for style in STYLES:
                for ext in ("svg", "png"):
                    f = rec / "cards" / f"{user}-{style}.{ext}"
                    if f.is_file():
                        (stage / "cards").mkdir(exist_ok=True)
                        shutil.copyfile(f, stage / "cards" / f.name)
            for ext in ("svg", "png"):
                f = rec / "badges" / f"{user}.{ext}"
                if f.is_file():
                    (stage / "badges").mkdir(exist_ok=True)
                    shutil.copyfile(f, stage / "badges" / f.name)
            extra = [p.relative_to(stage).as_posix() for p in stage.rglob("*")
                     if p.is_file() and not PACK_FILES.match(p.relative_to(stage).as_posix())]
            if extra:
                raise Refused(f"pack for {user} holds files outside its list: {extra[:5]}")
            verb = "version" if state.get(ref) else "create"
            cmd = self.kaggle() + ["datasets", verb, "-p", str(stage), "--dir-mode", "zip"]
            if verb == "version":
                cmd[-2:-2] = ["-m", f"Update {rec.name}", "--delete-old-versions"]
            self.do(cmd, kaggle=True)
            if self.yes:
                state[ref] = rec.name
            check += [f"- [ ] https://www.kaggle.com/datasets/{ref}/settings : add viewer `{user}`"]
            n += 1
        if self.yes:
            pipeline.write_json(self.root / "state" / "delivered.json", state)
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "SHARING-CHECKLIST.md").write_text("\n".join(check) + "\n", encoding="utf-8")
        print(f"{n} pack(s). Checklist: {self.out / 'SHARING-CHECKLIST.md'}")

    def approvals(self):
        """Version the public approval list that `pack.py publish` reads. Only with --yes."""
        import collect
        import pack
        src = self.root / "approvals" / pack.APPROVALS_FILE
        if not src.is_file():
            print(f"No approvals yet ({src} does not exist). Add one with `collect.py approve-public OWNER`.")
            return
        entries = pack.read_json(src)
        problems = collect.approval_list_problems(entries)
        if problems:
            raise Refused(f"{src} is damaged: " + "; ".join(problems[:5]))
        ref = pack.APPROVALS_DATASET
        stage = self.stage("approvals")
        clean = [{"owner": e["owner"], "sha256": e["sha256"], "approved_utc": e["approved_utc"]} for e in entries]
        pipeline.write_json(stage / pack.APPROVALS_FILE, clean)
        pipeline.write_json(stage / "dataset-metadata.json", {
            "title": "Gemma 4 agent community approvals", "id": ref,
            "subtitle": "Public copies the curator approved: Kaggle username and checksum"[:80],
            "licenses": [{"name": "CC0-1.0"}], "keywords": []})
        extra = sorted(p.relative_to(stage).as_posix() for p in stage.rglob("*")
                       if p.is_file() and p.relative_to(stage).as_posix() not in APPROVAL_FILES)
        if extra:
            raise Refused(f"the approval list stage holds other files: {extra[:5]}")
        state = pipeline.read_json(self.root / "state" / "delivered.json", {}) or {}
        if state.get(ref):
            cmd = self.kaggle() + ["datasets", "version", "-p", str(stage), "-m",
                                   f"{len(clean)} approval(s), {pipeline.now()}", "--dir-mode", "zip"]
        else:
            # The list must be readable by every contributor's pack.py, so it is public. Only this
            # account can write it, which is what makes an approval real.
            cmd = self.kaggle() + ["datasets", "create", "-p", str(stage), "--dir-mode", "zip", "--public"]
        self.do(cmd, kaggle=True)
        if self.yes:
            state[ref] = pipeline.now()
            pipeline.write_json(self.root / "state" / "delivered.json", state)
        print(f"Approval list: https://www.kaggle.com/datasets/{ref} ({len(clean)} entr{'y' if len(clean) == 1 else 'ies'})")

    def announce(self):
        rec = newest(self.root, "recognition", self.a.date)
        user = self.a.hf_user or os.environ.get("HF_USER") or "<hf-user>"
        repo = self.a.hf_repo or f"{user}/gemma4-agent-community"
        done = set(pipeline.read_json(self.root / "state" / "announced.json", []) or [])
        names = sorted({p.name.rsplit("-", 1)[0] for p in (rec / "cards").glob("*-tiles.svg")} - done)
        lines = ["Update on the community dataset.", ""]
        if names:
            lines += [f"Welcome to {len(names)} new contributor(s): " + ", ".join(names) + ".", "",
                      "Your share cards (three styles) and badge are at:",
                      f"https://huggingface.co/datasets/{repo}/tree/main/cards", "",
                      "Your personal report is shared with your Kaggle account as a private dataset."]
        else:
            lines += ["No new contributors since the last update."]
        self.out.mkdir(parents=True, exist_ok=True)
        draft = self.out / f"announce-{rec.name}.md"
        draft.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"Draft written to {draft}. It is never posted from here; post it yourself.")
        if self.yes:
            pipeline.write_json(self.root / "state" / "announced.json", sorted(done | set(names)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=("hf-release", "kaggle-private", "packs", "approvals", "announce"))
    ap.add_argument("--root", default=os.environ.get("COMMUNITY_ROOT", pipeline.DEFAULT_ROOT))
    ap.add_argument("--date")
    ap.add_argument("--yes", action="store_true", help="do it (default: show what would happen)")
    ap.add_argument("--hf-user")
    ap.add_argument("--hf-repo")
    a = ap.parse_args(argv)
    try:
        getattr(Deliver(a), a.step.replace("-", "_"))()
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
