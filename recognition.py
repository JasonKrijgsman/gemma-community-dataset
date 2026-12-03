#!/usr/bin/env python3
"""Recognition outputs for the Gemma 4 agent community dataset.

Reads the curator's SQLite store (written by collect.py) and writes, into one release folder
for the Hugging Face repository: CONTRIBUTORS.md, RARE-FIXES.md, CITATION.cff, citation.bib,
index.md, badges/<kaggle_username>.svg and cards/<kaggle_username>.svg, plus PNG copies of the
badges and cards drawn with resvg (no script engine) when resvg and the Manrope font file are
there. Without them there are no PNG copies; Chrome never draws the curator's copies.

Every number comes from one shared function, recognise(). collect.py uses it too, for the
personal reports. The rule, with the parameters at the top of this file:

- The unit is the competition team. --teams maps Kaggle usernames to teams (the competition
  leaderboard download works); without it every Kaggle username is its own team. Teams are
  never formed from self-declared team names.
- Teams are compared within one model class: Gemma by model size, or open models. Runs by
  models whose terms restrict training on their output, and runs without a recognised model,
  are left out of every comparison.
- A team counts once per task, with its first officially regraded attempt (lowest repeat
  index). A task counts as fixed only when the official regrade says resolved; an attempt the
  grader has not graded shows as ungraded.
- A task is rare in a class when at least MIN_TEAMS teams tried it and at most RARE_MAX_SHARE
  of them fixed it. The hardest fix is the fixed task with the lowest team fix share among the
  tasks at least MIN_TEAMS teams tried. A class with fewer than MIN_TEAMS teams shows neither.
  Self-built tasks therefore never count until MIN_TEAMS teams have tried them; building tasks
  earns its own credit (tasks built, tasks with a verified reference fix, tasks other teams ran).
- Duplicates and copies held for review (collect.py collisions) count for nobody.
- The curator (--curator) is listed apart, outside every comparison and highlight.
- Private attempts (mostly on competition tasks) appear in public files only as counts, and
  only for contributors who opted in (public_counts_ok): attempts, competition tasks fixed out
  of 129, rare fixes and the hardest fix share. No public file ever names a competition task,
  a repository or statement of one, a per-task solve rate of one, or which competition tasks
  someone fixed. Field totals and the team counts behind rarity use every eligible attempt.
- Nobody is ranked: lists are alphabetical and grouped by model class, and only non-zero
  numbers are printed.
- Founding contributors: the first FOUNDING_SLOTS contributors, by the earliest Kaggle version
  time of their accepted contributions (the store keeps it per owner, across re-uploads), carry
  a "Founding contributor" tag on their cards, badge and line in CONTRIBUTORS.md. The curator
  never takes a slot. Slots live in a small ledger (founding.json next to the store by default);
  a slot, once given, is never taken away.

cards.py must sit next to this file: it holds the one markup escape and the one resvg launcher
(safe_svg removes anything that could load a file or URL; a token-free environment; only the
Manrope font files, set by GEMMA_FONTS or found in Visual Future's site fonts). build() also writes every contributor's card in its three styles
(cards/<kaggle_username>-tiles.svg, -night.svg, -hero.svg). spotlight() writes a forum update
draft about new contributors; it writes nothing else.

Python 3.9 or newer, standard library only.

    python recognition.py --store store/master.sqlite --out DIR [--teams leaderboard.csv]
    python recognition.py --store store/master.sqlite --spotlight 2026-12-03 [--draft FILE]
"""
import argparse
import collections
import csv
import datetime
import json
import os
import re
import shutil
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# ----------------------------------------------------------------------------- parameters

MIN_TEAMS = 10          # a task needs this many teams in its model class before it can be rare
RARE_MAX_SHARE = 0.10   # rare: at most this share of those teams fixed it (and at least one did)
COMPETITION_TASKS = 129  # "competition tasks fixed out of 129"
CURATOR_USER = "jasonkrijgsman"  # listed apart, outside every comparison and highlight
UNVERIFIED_KIND = "cloud-unverified-screened"  # cloudgrade.KIND_CLOUD: no rare or hardest claim until checked
FOUNDING_SLOTS = 50     # the first this many contributors carry the founding tag; a slot is never taken away

TITLE = "Gemma 4 agent community dataset"
CURATOR = ("Jason", "Krijgsman")
LICENCE = "CC-BY-4.0"
EMAIL_RE = re.compile(r"[^\s@<>()\[\]]+@[^\s@<>()\[\]]+")
FORMAT_CHARS = re.compile("[‎‏‪-‮⁦-⁩﻿\ud800-\udfff￾￿]")
NAME_MAX = 120  # longest name, team name or affiliation kept (cards.MAX_TEXT)
SAFE_USER = re.compile(r"[^A-Za-z0-9._-]")
REF_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
GEMMA_SIZE = re.compile(r"gemma[\w.:-]*?[-_:\s](e?\d+(?:\.\d+)?b)(?![a-z0-9])", re.I)
EXCLUDED_CLASSES = ("restricted", "unknown")

PAPER, INK, ACCENT, MUTED, RULE = "#f7f5ef", "#192220", "#c84425", "#5d6663", "#d6d2c6"
TICK_TRIED = "#b4b0a3"
INK_FAINT, INK_TRIED, INK_MUTED = "#33403d", "#66736f", "#9aa5a1"
TEXT_W = 0.6  # average glyph width as a share of the font size, kept generous so text never overflows
LINE = "One line per shared task, yours in rust"
HUMAN = "Part of the shared record of how coding agents fail and succeed."
FONT = "Manrope, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
# Manrope (SIL OFL 1.1), Latin subset, weights 500 to 800, woff2. Other glyphs use the system stack.
MANROPE_WOFF2_B64 = (
    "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"
    "E8TOQgJ7UuDDGkliFaxLJWuh1MfWblscAc1dg62sHz2b3P9Y6S846McxHfsTysvjhZQSAlO0qidX7bm1/MklTW+RNl5aEtFp"
    "1xMrOAAYnc4J2wHG6LRq4ZCJVzpyIRJsHu+OZnGZgv8tAMbwu66eTsztOx0i6AVb3VL5OYPXD+6Vc/rznYEh0AHmxEL8BgIy"
    "ywEWapu7CkjKcIpalOONVMr27hGXzJ6+9A3cFT2BTdvdsStuAtqwtq+4qGVwTU5EkXxmT25p6YQofXcN3MZ8eyJ17tgVEDj6"
    "hMD1ogdSvFy8cndoVsi5PVL/JjA+tXAeW7/X2Eu5A3pYEtRqOm7izXAjsnP32q+BgW2Tb4caYOdsI5Q3Ubdr19TjhYMzyzsq"
    "hvOSFmsO7LwPS7AmeWyZXqA1rFsWasUS+usdt9sadnXUZnxMTgPH/qET9l8fRdTZk/VP5rDiX6zTdtC3B32R2zHD7qS0rOEi"
    "z1L9v142dZh1h0YW2daRXcDT+fRvu5zG9zvbpm/Nr1Y1itgBG1qD2zwGvKe4NCVTXDBwhNlQf5pZM2Ccu9/NVNgnL0MV6rVy"
    "E30M2oObXAc8p/m0Sv6WlwvQ4RyRYbp2jsEyD7o30dPWeqFrAtEl6CvDVkuSlR3VBYnqGEfqCWMe4beD+EBj9jyOX1m6NTSn"
    "9ri4ZE4jZm5g4k1kJI44eC37f2++wGux9RH9Yap38leWn3Zp4VwCKsc9bottmaU/0VR7QwveToWj8dLSiA673tWCJRzDqT+h"
    "ojxeQCn1Z2at7M1Re24pf3pJ88DJHbtiMRJWUt/1sWZht5ezzu/c8ljTe2m/LTtv3x65ZP2zwPq5YP92/lCJnY6aBwubCRbE"
    "CVstPCesvvl2JnLUMi2Mzylgt7hrbW/69Hr13tTabnW/5T8eOA7uj69GoHbi2ruOrvCcIdsuzuz3umAPvm6+P9dkTmo8fJ+r"
    "SyaB8Dk9tg28p7i0sB2ZEwh2xGXcoApc372mpnt9ln1N9+819vXdb2y83zBtvHe/qXe3oJvL7eF7C7jdG13A72GyW+DN3yXy"
    "hod1982nLppP7AeMDuQA25ti2UnhzdQ0ekcrM03YwWF0AOtAV+PV5Zqezht1ddc7cgO6peqUeOsHSsxusHNSHmS1D7nIdwe5"
    "yTcWiCEdaWYkdmR0bt/R6sWysRL02T5TXt7N3XNh0WXA6FZFzY3unvobNzTwF39sFrf46YdIXlq/tF5fV2NGEIZTnRB16pwL"
    "d/tbJYry6yIpGX18bh8/nd/Xz+WLO1mFW2P8vmBm51gpXlmykzto6Z03Gupvd3asu/ekFWpw3Y/aWl8MPR5vffOiVbvmkoSW"
    "1V79bXcKRzySlTYqdFfGZp5WVnTebKy7RwYLdx+1dOwR9vN4fUIhr7+PJxRqMq1fKNi7H/vSYNlN8evAHuYeN/6vwMT13Chb"
    "c769pe5KfQSKrAhSLpTWqebOiteuJSlvV11p3nxRSFx9WMPVlnbN+Ztl3bNNW3raOzb1NK+lqKN9c0/j92XrylQq1JeVdpHw"
    "wQV82PGeh22tz4cfj7e8ftE2WnNJmpjZXn28O5UtGRHxtEJ35erM08rKzhuN9XjH3HvUzDBSsphQ608rPbG295zfaLj72Jg3"
    "st4kPqLg2Tn4Kr8IvqgWDu0roMbrZts6unXdnxfZiaL4Kw0OWUR/bHItqdg9OkKC+zoS4AUdwQgTtzybGA9g5h9YTUp65t+W"
    "kpm48bgeI4YaQ9ymzyIfXXf/2H2IFapJVGJoEoUYRKWEEqlUsPmzNXfTmc+04I1vhYZ/PUl3PSAM3viZtvFMa27PZfgDVJNd"
    "hNluhmeX/66ugvb5wvbgmhyQlsbyFJfZLtXkXNlkkHgrI4jpGQSuHbr99piYAta3dGtKMfSVqjt3sjMrkEPIYdV2snastsmr"
    "e8f8k2JhGiaTyWMB6m5YLm1TvMjbkEKemkmOvUAukYvksr6LlXHXd3gihfkuNnTNVfT0quqdfxdoXoa9sOSfjnXlTXFF4+4q"
    "PN+nnBdICUl8WwpMSKvAC/BVs3BtrnG2yoeGr0j7kZ/eHgqv3IfqU7W7saKnt7zO8U+B5pewXwWa353rVbpkWDEHhjt6J98C"
    "V/Z2EtzmLolk1xC0Gdqzx53XDFowaI8sXCgE/fOvF16b4Pe/WXiD3r915E3h+lN2rd86u7b/f/OIdn9/OU8ir/BIzsOL0HU1"
    "B24rBqAH7uKBPmrfuuhmxs9dO5yYBXzojGIWUFJKFGpPM/a+0K0L61uaTr9Swq+8piZtU6O2cS7XBBZ6G//5Rxt3WspceLdF"
    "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"
    "bRmFBWr74VoMzHTH7VVllyjaiJkoCVNhB15cwuGY/jWggcSeoP3jp7qsDkIJZEFrQ1jKZGAHPjbmrV5wSifG4/iwcjTpCkI9"
    "8hSdw+r7u2zVaAc4SsOTa5U/IopG4VSZXBZjMN/qVncykANZTBL+KfRjfxhbqlE6WjwgNZqaHF20iA2FgnlPyDKTEUulKeVZ"
    "KtsYbe6jrHhjclAAnC3y4217FIHn+GjI7WYHrXLIgS6kksL2a7wZCIVtkYQ8MW2DlCSMdOdsuZYWUVswGleXoYzPhBDjftYp"
    "QrrCKZ1I3Ql2lV8P5oOemFPg+97v3aglGvEL/RLvsSLZtP1G9/+F8NgVXECM5ZiwxTn7BPqfWYiqxAcbwWE/sx30egV/Vgkf"
    "xNg2KiTQ8Gq2/bt6gXOOZXM4+3xYeeaUKJyDHITXsPtOun2Vo+mukzI6I7hsJ9trgFHxabfpUHb4uo6XpdY5siBQi365cHV1"
    "h7RrlWKx0uVCa2EbMyhiOW1tBn8EXH2p4vl1esBLMtDmoSzknZqkuW+RBlmrFrPJRJKrmC3mUx6ZGFuxwCaIUcRjBrO7QllE"
    "6FrLv1HGbvpTG5ypOVPZCim3dIjTKjexEheC/s75MrE4slWsHpNbJGHFIenA007vCiAOO/6n+oeP39Kl0xlbGL0VJ9uu9ht8"
    "/DmysanWsLGn+wCPshLIXSMWX5Sqf2gJeKcxkmLvKjo7Gjt2agAGlnWOAlFaCxGpPdYn/gU3QrARCwdcujWqJMP37DPfVycH"
    "+JyFe5BudaBkmHilcZJMxuKmi0TK/PyCr86pp64a0HpEsHikNKamctIzlaU9xXLIx4o/NKEufddBcrBTLLO2WIY0vMvExvaT"
    "TDeZ2Tu003rFO3xPXQzcHSPVFFiO5v5w/lssEU9sR7ZUt9+ORoJ+3wk8hgzDeDNxSEnu4IbFwDFj4ur5S6g6NubfBLJ5dCgp"
    "8Qr9rODV0nVxpP3WttGRtCpnyKWxUCdgQPHcaAciBIIR3rGhmNHmg3EByYFyTuQoil0EJduADgqUMxQcy9ppQz8A2RFCgIWY"
    "8IjHfVzsFcDU+0/kTC6IJcMI5dOcJ0Mg7IugqVE7+r754FkYCUqMt6bZ7BwHTUaSSk6qI9JA0DF5mpukZRcVZDCYzIzC8mql"
    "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"
)


# ----------------------------------------------------------------------------- text helpers

def clean(text, limit=None):
    """One line, no control or direction characters, no e-mail-like strings; at most limit
    characters when limit is given (names and team names use NAME_MAX)."""
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", str(text or ""))
    text = FORMAT_CHARS.sub("", text)
    text = EMAIL_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].rstrip() if limit and len(text) > limit else text


def md_escape(text):
    """Markdown text that stays text: & is escaped too, so an entity cannot bring back a
    character clean() removed."""
    return re.sub(r"([\\`*_{}\[\]<>|#!~&])", r"\\\1", text)


def cards_module():
    """cards.py from next to this file, or None when it is not there. It is loaded from its file
    when the import system finds no cards.py here (or a different one)."""
    here = Path(__file__).resolve().parent
    try:
        import cards
        if Path(getattr(cards, "__file__", "")).resolve().parent == here:
            return cards
    except ImportError:
        pass
    mod = sys.modules.get("recognition_cards")
    if mod is not None:
        return mod
    path = here / "cards.py"
    if not path.is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("recognition_cards", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules["recognition_cards"] = mod
    return mod


def shared():
    """cards.py: it holds the one markup escape and the PNG launchers (resvg for the curator,
    resvg or locked-down Chrome for a contributor's preview) that every SVG, HTML and PNG writer
    in this repository uses. It stays a standalone file because contributors download it beside
    pack.py, so the shared code lives there."""
    mod = cards_module()
    if mod is None:
        raise RuntimeError("cards.py must sit beside recognition.py: it holds the shared markup "
                           "escape and the PNG launchers")
    return mod


def xml_escape(text):
    """Escape for SVG element text and attribute values alike (cards.esc)."""
    return shared().esc(text)


def file_user(username):
    """Safe file stem for a Kaggle username, or '' when there is none."""
    user = SAFE_USER.sub("", clean(username))
    return user if user and user not in (".", "..") else ""


def num(n):
    return f"{n:,}"


def plural(n, one, many=None):
    return f"{num(n)} {one if n == 1 else (many or one + 's')}"


# ----------------------------------------------------------------------------- model classes

def model_class(names, kind):
    """Comparison class of an attempt from its model names and their combined kind (pack.py's
    model_kind): 'gemma-31b' and the like by Gemma size, 'gemma' when the size is not stated,
    'open' for open models, 'restricted' or 'unknown' for runs left out of every comparison."""
    if kind == "restricted-teacher":
        return "restricted"
    if kind == "gemma":
        sizes = set()
        for n in names:
            m = GEMMA_SIZE.search(n) if isinstance(n, str) else None
            if m:
                sizes.add(m.group(1).lower())
        return f"gemma-{sizes.pop()}" if len(sizes) == 1 else "gemma"
    if kind == "open-teacher":
        return "open"
    return "unknown"


def class_label(klass):
    if klass.startswith("gemma-"):
        return "Gemma " + klass[len("gemma-"):].upper()
    return {"gemma": "Gemma, size not stated", "open": "Open models"}.get(klass, klass)


def class_sort_key(klass):
    """Display order of class sections: Gemma by size, then Gemma without a size, then open models."""
    m = re.fullmatch(r"gemma-(e?)(\d+(?:\.\d+)?)b", klass)
    if m:
        return (0, 1 if m.group(1) else 0, -float(m.group(2)), klass)
    return (1 if klass == "gemma" else 2, 0, 0.0, klass)


def repeat_index(label):
    """Number in a repeat label such as r2, seed_3 or run-1; 0 when there is none."""
    m = re.search(r"(\d+)\s*$", str(label or ""))
    return int(m.group(1)) if m else 0


# ----------------------------------------------------------------------------- reading

def _new_person(owner):
    return {"owner": owner, "user": owner, "name": "", "team_name": "", "co_author": False,
            "affiliation": "", "public_counts_ok": False, "datasets": [], "buckets": set(), "first_time": ""}


def _earlier(a, b):
    """The earlier of two ISO times; an empty one never wins."""
    return min(t for t in (a, b) if t) if (a or b) else ""


def read_store(store):
    """The records recognise() needs, read-only from collect.py's store."""
    store = Path(store)
    if not store.is_file():
        sys.exit(f"store not found: {store}")
    con = sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        have = {t: {r[1] for r in con.execute(f"PRAGMA table_info({t})")} for t in ("contributions", "attempts", "tasks")}
        need = {"contributions": {"owner", "origin", "version_time", "public_counts_ok", "affiliation", "listed_ref"},
                "attempts": {"model_class", "collision", "fingerprint"}, "tasks": {"reference_resolved"}}
        missing = [f"{t}.{c}" for t, cols in need.items() for c in sorted(cols - have[t])]
        if missing:
            sys.exit("the store predates the recognition rules (missing " + ", ".join(missing) +
                     "); run collect.py ingest again")
        contributors, key_owner = {}, {}
        for c in con.execute("SELECT key, listed_ref, origin, bucket, owner, kaggle_username, credit_name, "
                             "team_name, co_author_ok, public_counts_ok, affiliation, version_time FROM contributions"):
            owner = file_user(c["owner"]).lower()
            if not owner:
                continue
            key_owner[c["key"]] = owner
            p = contributors.setdefault(owner, _new_person(owner))
            user = clean(c["kaggle_username"])
            if user.lower() == owner:
                p["user"] = user
            p["name"] = p["name"] or clean(c["credit_name"], NAME_MAX)
            p["team_name"] = p["team_name"] or clean(c["team_name"], NAME_MAX)
            p["affiliation"] = p["affiliation"] or clean(c["affiliation"], NAME_MAX)
            p["co_author"] = p["co_author"] or c["co_author_ok"] == 1
            p["public_counts_ok"] = p["public_counts_ok"] or c["public_counts_ok"] == 1
            p["buckets"].add(c["bucket"])
            p["first_time"] = _earlier(p["first_time"], clean(c["version_time"]))
            ref = clean(c["listed_ref"])  # only the published public copy, never the private upload
            if c["bucket"] == "public" and c["origin"] == "kaggle" and REF_RE.match(ref) and ref not in p["datasets"]:
                p["datasets"].append(ref)
        # A newer upload replaces a contribution's version time; the fingerprints keep the first one.
        try:
            for f in con.execute("SELECT owner, MIN(first_time) FROM fingerprints GROUP BY owner"):
                p = contributors.get(file_user(f[0]).lower())
                if p is not None:
                    p["first_time"] = _earlier(p["first_time"], clean(f[1]))
        except sqlite3.Error:
            pass
        attempts = []
        kind = "a.regrade_kind" if "regrade_kind" in have["attempts"] else "NULL AS regrade_kind"
        for a in con.execute(
                "SELECT a.key, a.contribution, a.instance_id, a.repeat, a.competition_task, a.regrade_resolved, "
                f"a.model_class, a.duplicate_of, a.collision, r.restricted, r.meta, c.bucket, c.version_time, {kind} "
                "FROM attempts a JOIN contributions c ON c.key=a.contribution LEFT JOIN runs r ON r.key=a.run_key"):
            owner = key_owner.get(a["contribution"])
            if not owner:
                continue
            try:
                meta = json.loads(a["meta"] or "{}")
            except ValueError:
                meta = {}
            meta = meta if isinstance(meta, dict) else {}
            klass = a["model_class"] or "unknown"
            if a["duplicate_of"]:
                why = "duplicate"
            elif a["collision"]:
                why = "copy held for review"
            elif a["restricted"] or klass == "restricted":
                why = "model with restrictive terms"
            elif klass not in EXCLUDED_CLASSES:
                why = None
            else:
                why = "no recognised model"
            grade = a["regrade_resolved"]
            attempts.append({
                "owner": owner, "public": a["bucket"] == "public", "task": clean(a["instance_id"]),
                "competition": a["competition_task"] == 1, "class": klass,
                "grade": None if grade is None else int(grade == 1),
                "order": (repeat_index(a["repeat"]), clean(meta.get("date")), clean(a["version_time"]), a["key"]),
                # A cloud grade counts as a fix, but carries a rare or hardest claim only after a
                # human read the patch (cloudgrade.py confirm-fix; review A3).
                "checked": a["regrade_kind"] != UNVERIFIED_KIND,
                "excluded": why})
        tasks = []
        for t in con.execute("SELECT t.instance_id, t.contribution, t.reference_resolved, c.bucket, c.version_time "
                             "FROM tasks t JOIN contributions c ON c.key=t.contribution"):
            owner = key_owner.get(t["contribution"])
            if owner and t["instance_id"]:
                tasks.append({"owner": owner, "task": clean(t["instance_id"]), "public": t["bucket"] == "public",
                              "version_time": clean(t["version_time"]), "verified": t["reference_resolved"] == 1})
    finally:
        con.close()
    return {"contributors": contributors, "attempts": attempts, "tasks": tasks}


def read_teams(path):
    """Kaggle username (lower case) -> (team id, team name).

    Takes the competition leaderboard download (TeamId, TeamName, TeamMemberUserNames, members
    separated by commas) or a plain table with one row per member (kaggle_username, team_id,
    team_name)."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out = {}
    for row in rows:
        r = {re.sub(r"[^a-z]", "", (k or "").lower()): (v or "").strip() for k, v in row.items() if k}
        tid = r.get("teamid") or r.get("team") or r.get("teamname")
        if not tid:
            continue
        name = clean(r.get("teamname") or r.get("team") or tid, NAME_MAX)
        members = (r.get("teammemberusernames") or r.get("members") or r.get("kaggleusername")
                   or r.get("username") or "")
        for m in re.split(r"[,;|\s]+", members):
            m = file_user(m).lower()
            if m:
                out[m] = ("team:" + tid, name)
    return out


# ----------------------------------------------------------------------------- the shared rule

def counts(res, klass, task):
    """(teams that fixed it, teams that tried it) for a task in a class, curator left out."""
    return res["fixed"][(klass, task)], res["tried"][(klass, task)]


def is_comparable(res, klass, task):
    c = res["classes"].get(klass)
    return bool(c and c["ok"]) and res["tried"][(klass, task)] >= MIN_TEAMS


def is_rare(res, klass, task):
    f, n = counts(res, klass, task)
    return is_comparable(res, klass, task) and 1 <= f <= int(RARE_MAX_SHARE * n + 1e-9)


def hardest_candidate(res, klass, task):
    """(fixed, tried) when a fix of this task can be a hardest fix: comparable, and at most half
    of the teams fixed it, so that "1 in N" has N of at least 2."""
    f, n = counts(res, klass, task)
    if is_comparable(res, klass, task) and f >= 1 and 2 * f <= n:
        return (f, n)
    return None


def harder(a, b):
    """True when share a is lower than share b (ties: more teams tried a)."""
    if b is None:
        return a is not None
    if a is None:
        return False
    return a[0] * b[1] < b[0] * a[1] or (a[0] * b[1] == b[0] * a[1] and a[1] > b[1])


def one_in(h):
    return h[1] // h[0]


def hardest_text(h):
    return f"1 in {one_in(h)} teams fixed it"


def _new_stats():
    return {"attempts": 0, "comp_attempts": 0, "ungraded": 0, "attempts_all": 0, "ungraded_all": 0,
            "tried": set(), "fixed": set(), "comp_tried": set(), "comp_fixed": set(), "rare": set(),
            "hardest": None, "first_all": {}}


def recognise(raw, teams=None, curator=CURATOR_USER, private_counts=True):
    """The one shared computation behind every card, list, page and personal report.

    raw comes from read_store(); teams from read_teams() (None: one team per Kaggle username).
    See the module docstring for the rule. Returns a dict; the people, teams and classes in it
    feed the writers, the counters feed counts(), is_rare() and hardest_candidate()."""
    curator = (curator or "").strip().lower()
    teams = teams or {}
    people = {o: dict(p) for o, p in raw["contributors"].items()}
    for o in {a["owner"] for a in raw["attempts"]} | {t["owner"] for t in raw["tasks"]}:
        people.setdefault(o, _new_person(o))
    for o, p in people.items():
        p["name"] = p.get("name") or p.get("user") or o
        p["file"] = file_user(p.get("user") or o)
        p["curator"] = o == curator
        p["shows_private"] = bool(private_counts and p.get("public_counts_ok"))

    def team_of(owner):
        t = teams.get(owner)
        return t[0] if t else "user:" + owner

    team = {}
    for o in sorted(people):
        tid = team_of(o)
        t = team.setdefault(tid, {"id": tid, "csv_name": teams[o][1] if o in teams else "", "members": [],
                                  "curator": False, "by_class": {}, "built": set(), "verified": set(),
                                  "others_ran": set()})
        t["members"].append(o)
        t["curator"] = t["curator"] or people[o]["curator"]
        people[o]["team"] = tid
    for t in team.values():
        t["members"].sort(key=lambda o: (people[o]["name"].casefold(), o))
        t["name"] = t["csv_name"] or ", ".join(people[o]["name"] for o in t["members"])

    comp_tasks = {a["task"] for a in raw["attempts"] if a["competition"] and a["task"]}
    named = ({a["task"] for a in raw["attempts"] if a["public"] and a["task"]} |
             {t["task"] for t in raw["tasks"] if t["public"] and t["task"]}) - comp_tasks
    groups = collections.defaultdict(list)
    excluded = collections.defaultdict(collections.Counter)
    eligible = 0
    for a in raw["attempts"]:
        if not a["task"]:
            excluded[a["owner"]]["no task id"] += 1
            continue
        if a["excluded"]:
            excluded[a["owner"]][a["excluded"]] += 1
            continue
        eligible += 1
        comp = a["task"] in comp_tasks
        shown = (a["public"] and not comp) or people[a["owner"]]["shows_private"]
        rec = dict(a, team=team_of(a["owner"]), comp=comp, shown=shown)
        groups[(a["class"], rec["team"], a["task"])].append(rec)

    # Each team's first officially graded attempt per task and class (lowest repeat index).
    first = {}
    for key, atts in groups.items():
        graded = [x for x in atts if x["grade"] is not None]
        first[key] = min(graded, key=lambda x: x["order"]) if graded else None

    tried, fixed = collections.Counter(), collections.Counter()
    fixers = collections.defaultdict(list)
    class_teams = collections.defaultdict(set)
    for (klass, tid, task), fa in first.items():
        if fa is None or team[tid]["curator"]:
            continue
        tried[(klass, task)] += 1
        class_teams[klass].add(tid)
        if fa["grade"] == 1:
            fixed[(klass, task)] += 1
            fixers[(klass, task)].append(fa)
    classes = {k: {"label": class_label(k), "teams": len(class_teams[k]), "ok": len(class_teams[k]) >= MIN_TEAMS}
               for k in {g[0] for g in groups}}
    res = {"people": people, "teams": team, "classes": classes, "tried": tried, "fixed": fixed,
           "fixers": fixers, "first": first, "named": named, "comp_tasks": comp_tasks, "excluded": excluded,
           "params": {"min_teams": MIN_TEAMS, "rare_max_share": RARE_MAX_SHARE, "curator": curator,
                      "private_counts": private_counts}}

    for (klass, tid, task), atts in groups.items():
        t = team[tid]
        s = t["by_class"].setdefault(klass, _new_stats())
        for x in atts:
            s["attempts_all"] += 1
            s["ungraded_all"] += x["grade"] is None
            if x["shown"]:
                s["attempts"] += 1
                s["comp_attempts"] += x["comp"]
                s["ungraded"] += x["public"] and x["grade"] is None
        fa = first[(klass, tid, task)]
        if fa is None:
            continue
        s["first_all"][task] = fa["grade"]
        if not fa["shown"]:
            continue
        ok = fa["grade"] == 1
        if fa["comp"]:
            s["comp_tried"].add(task)
            if ok:
                s["comp_fixed"].add(task)
        elif fa["public"]:
            s["tried"].add(task)
            if ok:
                s["fixed"].add(task)
        if ok and not t["curator"] and fa.get("checked", True):
            if is_rare(res, klass, task):
                s["rare"].add(task)
            h = hardest_candidate(res, klass, task)
            if harder(h, s["hardest"]):
                s["hardest"] = h

    # Task building: credit goes to the team whose dataset version held the task first.
    ran_by = collections.defaultdict(set)
    for (klass, tid, task) in groups:
        ran_by[task].add(tid)
    by_task = collections.defaultdict(list)
    for r in raw["tasks"]:
        if r["public"] and r["task"] and r["task"] not in comp_tasks:
            by_task[r["task"]].append(r)
    for task, rows in by_task.items():
        first_time = min(r["version_time"] or "~" for r in rows)
        for r in rows:
            if (r["version_time"] or "~") != first_time:
                continue
            tid = team_of(r["owner"])
            team[tid]["built"].add(task)
            if r["verified"]:
                team[tid]["verified"].add(task)
            if ran_by[task] - {tid}:
                team[tid]["others_ran"].add(task)

    # Totals per team and the fingerprint strip (shared public tasks of the main class only).
    strip_tasks = {}
    for klass, c in classes.items():
        if c["ok"]:
            ts = [task for (k, task), n in tried.items() if k == klass and n >= MIN_TEAMS and task in named]
            ts.sort(key=lambda x: (-fixed[(klass, x)] / tried[(klass, x)], -tried[(klass, x)], x))
            strip_tasks[klass] = ts
    for t in team.values():
        bc = list(t["by_class"].values())
        hardest = None
        for s in bc:
            if harder(s["hardest"], hardest):
                hardest = s["hardest"]
        t["totals"] = {
            "attempts": sum(s["attempts"] for s in bc), "comp_attempts": sum(s["comp_attempts"] for s in bc),
            "ungraded": sum(s["ungraded"] for s in bc),
            "fixed": len(set().union(*[s["fixed"] for s in bc])) if bc else 0,
            "comp_fixed": len(set().union(*[s["comp_fixed"] for s in bc])) if bc else 0,
            "rare": len(set().union(*[s["rare"] for s in bc])) if bc else 0,
            "hardest": hardest, "built": len(t["built"]), "verified": len(t["verified"]),
            "others_ran": len(t["others_ran"])}
        shown_classes = [k for k, s in t["by_class"].items() if s["attempts"]]
        t["primary"] = max(shown_classes, key=lambda k: (t["by_class"][k]["attempts"], k)) if shown_classes else None
        strip = bytearray()
        if t["primary"] in strip_tasks and not t["curator"]:
            klass = t["primary"]
            for task in strip_tasks[klass]:
                fa = first.get((klass, t["id"], task))
                if fa is None or not fa["public"]:
                    strip.append(0)
                elif fa["grade"] == 1:
                    strip.append(3 if is_rare(res, klass, task) and fa.get("checked", True) else 2)
                else:
                    strip.append(1)
        t["strip"] = bytes(strip)
    res["field"] = {"attempts": eligible, "contributors": len(people), "teams": len(team)}
    return res


# ----------------------------------------------------------------------------- founding contributors

def founding(people, ledger=(), slots=FOUNDING_SLOTS, curator=CURATOR_USER, given=None):
    """Founding contributor slots, as a list of {"owner", "slot", "first_time", "given"}.

    Earlier grants (ledger) stay exactly as they are, even when their owner has left the store or
    a later upload moved their version time. Free slots go to the contributors not yet in the
    ledger, earliest first by the first Kaggle version time of their accepted contributions (ties:
    Kaggle username; no known time: last). The curator never takes a slot."""
    curator = (curator or "").strip().lower()
    grants, seen = [], set()
    for e in ledger or ():
        if not isinstance(e, dict):
            continue
        owner = file_user(e.get("owner")).lower()
        if owner and owner not in seen and isinstance(e.get("slot"), int) and not isinstance(e["slot"], bool):
            grants.append({"owner": owner, "slot": e["slot"], "first_time": clean(e.get("first_time")),
                           "given": clean(e.get("given"))})
            seen.add(owner)
    waiting = sorted(((p.get("first_time") or "~", o) for o, p in people.items()
                      if o not in seen and o != curator and not p.get("curator")))
    slot = max([g["slot"] for g in grants] + [0])
    for when, owner in waiting[:max(0, slots - len(grants))]:
        slot += 1
        grants.append({"owner": owner, "slot": slot, "first_time": "" if when == "~" else when,
                       "given": given or datetime.date.today().isoformat()})
    return grants


def default_ledger(store):
    return Path(store).resolve().parent / "founding.json"


def read_ledger(path):
    """Earlier founding grants from the ledger file, or [] when there is none yet."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        sys.exit(f"cannot read the founding ledger {path}: {e}. Fix or restore it; it keeps slots that "
                 "were given and must never be rebuilt from scratch.")
    return [e for e in (data.get("founders") if isinstance(data, dict) else data) or [] if isinstance(e, dict)]


def write_ledger(path, grants):
    """Write the ledger atomically. It only ever grows."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"about": f"Founding contributor slots for the {TITLE}, written by recognition.py. A slot, "
                     "once given, is never taken away; do not edit or rebuild this file.",
            "slots": FOUNDING_SLOTS, "founders": sorted(grants, key=lambda g: g["slot"])}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def apply_founding(res, grants):
    """Mark the founding contributors in a recognise() result: people[o]["founding"] = slot."""
    slots = {g["owner"]: g["slot"] for g in grants}
    for o, p in res["people"].items():
        p["founding"] = slots.get(o) if not p["curator"] else None
    return res


def class_numbers(s):
    """Public numbers of one team in one class (from a by_class entry or a totals dict)."""
    size = lambda v: len(v) if isinstance(v, (set, frozenset)) else int(v or 0)
    return {"attempts": s["attempts"], "comp_attempts": s["comp_attempts"], "ungraded": s["ungraded"],
            "fixed": size(s["fixed"]), "comp_fixed": size(s["comp_fixed"]), "rare": size(s["rare"]),
            "hardest": s["hardest"]}


def number_phrases(n, curator=False):
    """Non-zero numbers only, as short phrases."""
    out = []
    if n["attempts"]:
        a = plural(n["attempts"], "attempt")
        if n["comp_attempts"]:
            a += f" ({num(n['comp_attempts'])} on competition tasks)"
        if n["ungraded"]:
            a += f", {num(n['ungraded'])} not yet graded"
        out.append(a)
    if n["fixed"]:
        out.append(plural(n["fixed"], "task") + " fixed")
    if n["comp_fixed"]:
        out.append(f"{num(n['comp_fixed'])} of {COMPETITION_TASKS} competition tasks fixed")
    if not curator:
        if n["rare"]:
            out.append(plural(n["rare"], "rare fix", "rare fixes"))
        if n["hardest"]:
            out.append("hardest fix: " + hardest_text(n["hardest"]))
    return out


def build_phrases(tot):
    out = []
    if tot["built"]:
        out.append(plural(tot["built"], "task") + " built")
        if tot["verified"]:
            out.append(f"{num(tot['verified'])} with a verified reference fix")
        if tot["others_ran"]:
            out.append(f"{num(tot['others_ran'])} run by other teams")
    return out


def card_data(res, owner):
    """What one contributor's card shows: their team's public numbers."""
    p = res["people"][owner]
    t = res["teams"][p["team"]]
    tot = t["totals"]
    return {"curator": p["curator"], "team": t["csv_name"] or p.get("team_name", ""),
            "attempts": tot["attempts"], "comp_attempts": tot["comp_attempts"],
            "fixed": tot["fixed"] + tot["comp_fixed"], "comp_fixed": tot["comp_fixed"],
            "rare": 0 if p["curator"] else tot["rare"], "hardest": None if p["curator"] else tot["hardest"],
            "built": tot["built"], "others_ran": tot["others_ran"], "strip": t["strip"],
            "founding": bool(p.get("founding")) and not p["curator"]}


def card_stats(res, owner):
    """What cards.py draws for one contributor (three styles and the badge), from card_data()."""
    p = res["people"][owner]
    card = card_data(res, owner)
    team = res["teams"][p["team"]]
    strip = card["strip"] or b""
    return {"name": p["name"], "team": card["team"],
            "model_class": class_label(team["primary"]) if team.get("primary") else "",
            "attempts": card["attempts"], "tasks_fixed": card["fixed"] - card["comp_fixed"],
            "competition_fixed": card["comp_fixed"], "rare_fixes": card["rare"],
            "hardest_fix_n": one_in(card["hardest"]) if card["hardest"] else None, "tasks_built": card["built"],
            "strip": [(1 - i / max(1, len(strip)), ("untried", "tried", "fixed", "rare")[b])
                      for i, b in enumerate(strip)],
            "dataset_attempts": res["field"]["attempts"], "dataset_contributors": res["field"]["contributors"],
            "founding": card["founding"]}


# ----------------------------------------------------------------------------- markdown

RULE_TEXT = (f"Every grade comes from the official grader; an attempt it has not graded counts as not yet "
             f"graded. Each team counts once per task, with its first graded attempt, and teams are compared "
             f"only with teams that used the same model class. A rare fix is a task that at least {MIN_TEAMS} "
             f"teams tried and at most 1 in {round(1 / RARE_MAX_SHARE)} of them fixed. Runs by models whose "
             f"terms restrict training on their output are left out. Numbers from private attempts appear only "
             f"for contributors who agreed, and never say which tasks.")


def ordered(people):
    return sorted(people.values(), key=lambda p: (p["name"].casefold(), p["owner"]))


FOUNDING_MD = "founding contributor"


def _who_extra(p):
    """The bracket after a name: the Kaggle profile link and the founding tag, when there are any."""
    extra = []
    if p["file"]:
        extra.append(f"[{md_escape(p['user'])}](https://www.kaggle.com/{p['file']})")
    if p.get("founding") and not p.get("curator"):
        extra.append(FOUNDING_MD)
    return f" ({', '.join(extra)})" if extra else ""


def member_md(p):
    return md_escape(p["name"]) + _who_extra(p)


def team_head_md(res, t):
    people = res["people"]
    if t["csv_name"]:
        return f"**{md_escape(t['name'])}** (" + ", ".join(member_md(people[o]) for o in t["members"]) + ")"
    p = people[t["members"][0]]
    head = f"**{md_escape(p['name'])}**" + _who_extra(p)
    if p.get("team_name"):
        head += f", team {md_escape(p['team_name'])}"
    return head


def team_line_md(res, t, phrases):
    line = "- " + team_head_md(res, t)
    if phrases:
        line += ": " + "; ".join(phrases)
    refs = sorted(r for o in t["members"] for r in res["people"][o]["datasets"])
    if refs:
        line += ". Datasets: " + ", ".join(f"[{md_escape(r)}](https://www.kaggle.com/datasets/{r})" for r in refs)
    return line


def by_name(teams):
    return sorted(teams, key=lambda t: (t["name"].casefold(), t["id"]))


def contributors_md(res):
    teams = [t for t in res["teams"].values() if not t["curator"]]
    f = res["field"]
    lines = [f"# Contributors to the {TITLE}", "",
             f"{plural(f['contributors'], 'contributor')} shared {plural(f['attempts'], 'attempt')}. Contributors "
             "chose what to share, so the numbers describe the shared work, not whole competition entries. "
             "Lists are alphabetical and grouped by model class. Nobody is ranked.", "", RULE_TEXT, ""]
    if any(p.get("founding") and not p["curator"] for p in res["people"].values()):
        lines += [f"The first {FOUNDING_SLOTS} contributors to share their work are marked as founding "
                  "contributors. The tag stays once given.", ""]
    listed = set()
    for klass in sorted(res["classes"], key=class_sort_key):
        c = res["classes"][klass]
        entries = []
        for t in by_name(teams):
            s = t["by_class"].get(klass)
            if s and s["attempts"]:
                entries.append(team_line_md(res, t, number_phrases(class_numbers(s))))
                listed.add(t["id"])
        if not entries:
            continue
        lines += [f"## {c['label']}", ""]
        if not c["ok"]:
            lines += [f"Fewer than {MIN_TEAMS} teams used this model class, so its tasks are not compared yet.", ""]
        lines += entries + [""]
    builders = [t for t in by_name(teams) if t["totals"]["built"]]
    if builders:
        lines += ["## Task builders", "", "Tasks a team built and shared publicly. A task counts for the team "
                  "whose dataset held it first.", ""]
        lines += [team_line_md(res, t, build_phrases(t["totals"])) for t in builders] + [""]
        listed.update(t["id"] for t in builders)
    rest = [t for t in by_name(teams) if t["id"] not in listed]
    if rest:
        lines += ["## Also contributed", "", "Work that shows no public numbers: private attempts, or runs "
                  "outside every comparison.", ""]
        lines += [team_line_md(res, t, []) for t in rest] + [""]
    cur = by_name(t for t in res["teams"].values() if t["curator"])
    if cur:
        lines += ["## Curator", "", "Listed apart, outside every comparison and highlight.", ""]
        for t in cur:
            lines.append(team_line_md(res, t, number_phrases(class_numbers(t["totals"]), curator=True) +
                                      build_phrases(t["totals"])))
        lines.append("")
    return "\n".join(lines)


def rare_md(res):
    lines = ["# Rare fixes", "",
             f"Tasks that at least {MIN_TEAMS} teams tried and at most 1 in {round(1 / RARE_MAX_SHARE)} of them "
             "fixed, within one model class. Only tasks that may be published are listed; the competition's own "
             "tasks never appear here. Each team counts once per task, with its first officially graded "
             "attempt. Tasks and teams are listed alphabetically.", ""]
    shown = False
    for klass in sorted(res["classes"], key=class_sort_key):
        c = res["classes"][klass]
        if not c["ok"]:
            continue
        shown = True
        rows = []
        for (k, task), fl in res["fixers"].items():
            if k != klass or task not in res["named"] or not is_rare(res, k, task):
                continue
            names = sorted({res["teams"][fa["team"]]["name"] for fa in fl if fa["public"]}, key=str.casefold)
            if names:
                rows.append((task, names) + counts(res, k, task))
        lines += [f"## {c['label']}", ""]
        if not rows:
            lines += ["None yet.", ""]
            continue
        lines += ["| Task | Fixed by | Teams that fixed it | Teams that tried it |", "| --- | --- | --- | --- |"]
        for task, names, fx, n in sorted(rows, key=lambda r: (r[0].casefold(), r[0])):
            lines.append(f"| {md_escape(task)} | {', '.join(md_escape(x) for x in names)} | {fx} | {n} |")
        lines.append("")
    if not shown:
        lines += [f"No model class has {MIN_TEAMS} teams yet, so no task counts as rare.", ""]
    return "\n".join(lines)


def index_md(people, base_url):
    base = base_url.rstrip("/")
    sample = next((p["file"] for p in ordered(people) if p["file"]), "your-kaggle-username")
    return f"""# Your recognition files

Each contributor with a Kaggle username has a badge and a share card, named after the
username. Both come as SVG and, when the release was built with resvg, as PNG.

- Badge: `badges/<kaggle_username>.svg` and `.png` (the PNG is drawn at twice the size; show it 20 pixels high)
- Share card (1200 x 630): `cards/<kaggle_username>.svg` and `.png`
- The same card in three more styles: `cards/<kaggle_username>-tiles.svg`, `-night.svg` and `-hero.svg`, each with a PNG copy

LinkedIn and most social sites take the PNG card. GitHub and web pages take either.

## Badge in Markdown

```markdown
[![Gemma 4 community dataset contributor]({base}/badges/{sample}.svg)]({base}/CONTRIBUTORS.md)
```

## Badge in HTML

```html
<a href="{base}/CONTRIBUTORS.md"><img src="{base}/badges/{sample}.png" height="20" alt="Gemma 4 community dataset contributor"></a>
```

## Share card

```markdown
![Gemma 4 community dataset contributor card]({base}/cards/{sample}.png)
```

```html
<img src="{base}/cards/{sample}.svg" alt="Gemma 4 community dataset contributor card" width="600">
```

See also `CONTRIBUTORS.md` and `RARE-FIXES.md`.
"""


# ----------------------------------------------------------------------------- citation

def person(name):
    parts = name.split()
    if len(parts) == 2 and all(re.fullmatch(r"[^\W\d_][\w'.-]*", x) for x in parts):
        return {"given": parts[0], "family": parts[1]}
    return {"name": name}


def co_authors(people):
    return [p for p in ordered(people) if p["co_author"] and not p["curator"]]


def cff(people, version, date):
    q = lambda s: json.dumps(s, ensure_ascii=False)
    lines = ["cff-version: 1.2.0", f"message: {q('If you use this dataset, please cite it as below.')}",
             f"title: {q(TITLE)}", "type: dataset", f"version: {q(version)}", f"date-released: {date}",
             f"license: {LICENCE}", "authors:",
             f"  - family-names: {q(CURATOR[1])}", f"    given-names: {q(CURATOR[0])}"]
    for p in co_authors(people):
        a = person(p["name"])
        if "name" in a:
            lines.append(f"  - name: {q(a['name'])}")
            continue
        lines += [f"  - family-names: {q(a['family'])}", f"    given-names: {q(a['given'])}"]
        if p.get("affiliation"):
            lines.append(f"    affiliation: {q(p['affiliation'])}")
    return "\n".join(lines) + "\n"


def bib_escape(s):
    return re.sub(r"([\\{}&%$#_^~])", lambda m: "\\" + m.group(1) if m.group(1) not in "^~\\"
                  else {"^": r"\^{}", "~": r"\~{}", "\\": r"\textbackslash{}"}[m.group(1)], s)


def bibtex(people, version, date):
    authors = [f"{CURATOR[1]}, {CURATOR[0]}"]
    for p in co_authors(people):
        a = person(p["name"])
        authors.append(f"{bib_escape(a['family'])}, {bib_escape(a['given'])}" if "name" not in a
                       else "{" + bib_escape(a["name"]) + "}")
    year = date[:4]
    return ("@dataset{gemma4community" + year + ",\n"
            "  author  = {" + " and ".join(authors) + "},\n"
            "  title   = {" + bib_escape(TITLE) + "},\n"
            "  year    = {" + year + "},\n"
            "  version = {" + bib_escape(version) + "},\n"
            "  license = {" + LICENCE + "}\n}\n")


# ----------------------------------------------------------------------------- svg

def badge_svg(label="Gemma 4 community dataset", value="contributor"):
    w = lambda s: int(len(s) * 6.4 + 14)
    lw, rw = w(label), w(value)
    total = lw + rw
    ltx, rtx = lw * 5, (lw + rw / 2) * 10
    esc_l, esc_v = xml_escape(label), xml_escape(value)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{total}" height="20" role="img" aria-label="{esc_l}: {esc_v}">
<title>{esc_l}: {esc_v}</title>
<clipPath id="r"><rect width="{total}" height="20" rx="3" fill="#fff"/></clipPath>
<g clip-path="url(#r)">
<rect width="{lw}" height="20" fill="{INK}"/>
<rect x="{lw}" width="{rw}" height="20" fill="{ACCENT}"/>
</g>
<g fill="#fff" text-anchor="middle" font-family="Verdana, DejaVu Sans, sans-serif" font-size="110" text-rendering="geometricPrecision">
<text x="{ltx:.0f}" y="140" transform="scale(.1)" textLength="{(lw - 14) * 10}">{esc_l}</text>
<text x="{rtx:.0f}" y="140" transform="scale(.1)" textLength="{(rw - 14) * 10}">{esc_v}</text>
</g>
</svg>
"""


def wrap_name(name, sizes=(76, 68, 60, 52, 46), width=1080):
    """Return (lines, font_size) so the name fits a 1080 px wide block."""
    for size in sizes:
        if len(name) * size * TEXT_W <= width:
            return [name], size
    size = sizes[-1]
    per = int(width / (size * TEXT_W))
    words, lines, cur = name.split(), [], ""
    for word in words:
        while len(word) > per:  # one very long word: hard split
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(word[:per])
            word = word[per:]
        if len(cur) + len(word) + (1 if cur else 0) <= per:
            cur = (cur + " " + word).strip()
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    if len(lines) > 2:
        lines = lines[:2]
        lines[1] = lines[1][:per - 3].rstrip() + "..."
    return lines, size


def fit_size(text, width, sizes):
    for size in sizes:
        if len(text) * size * TEXT_W <= width:
            return size
    return sizes[-1]


def highlight(card):
    """The hero sentence, from the card's own numbers: a list of (text, accent) pieces. Accent
    pieces are never zero."""
    if card["hardest"]:
        return [("Hardest fix: ", False), (f"1 in {one_in(card['hardest'])}", True), (" teams fixed it", False)]
    if card["fixed"]:
        n = card["fixed"]
        return [("Fixed ", False), (num(n), True),
                (f" {'task' if n == 1 else 'tasks'}, each confirmed by the official grader", False)]
    if card["built"]:
        n = card["built"]
        return [("Built ", False), (num(n), True), (f" {'task' if n == 1 else 'tasks'} for the shared record", False)]
    if card["attempts"]:
        return [("Every attempt, fixed or not, is part of the record.", False)]
    return []


def wrap_words(pieces, size, width, max_lines):
    """Greedy wrap of (text, accent) pieces. Returns a list of lines of (word, accent), or None."""
    words = [(w, acc) for text, acc in pieces for w in text.split()]
    lines, cur = [], []
    for word in words:
        trial = cur + [word]
        if cur and len(" ".join(w for w, _ in trial)) * size * TEXT_W > width:
            lines.append(cur)
            cur = [word]
        else:
            cur = trial
    if cur:
        lines.append(cur)
    fits = all(len(" ".join(w for w, _ in ln)) * size * TEXT_W <= width for ln in lines)
    return lines if fits and len(lines) <= max_lines else None


def fit_words(pieces, sizes, width, max_lines):
    for size in sizes:
        lines = wrap_words(pieces, size, width, max_lines)
        if lines:
            return lines, size
    return wrap_words(pieces, sizes[-1], 10 ** 6, 1) or [], sizes[-1]


def fit_hero(pieces, sizes, width):
    """One line at any of the sizes if it fits, else two lines: no single word left on a line."""
    for size in sizes:
        lines = wrap_words(pieces, size, width, 1)
        if lines:
            return lines, size
    return fit_words(pieces, sizes, width, 2)


def words_svg(x, y, lines, size, step, fill, accent=ACCENT):
    """Text lines in which accent words are set in the accent colour."""
    out = []
    for i, line in enumerate(lines):
        runs = []
        for word, acc in line:
            if runs and runs[-1][1] == acc:
                runs[-1][0].append(word)
            else:
                runs.append(([word], acc))
        body = ""
        for j, (ws, acc) in enumerate(runs):
            text = xml_escape(" ".join(ws)) + (" " if j < len(runs) - 1 else "")
            body += f'<tspan fill="{accent}">{text}</tspan>' if acc else text
        out.append(f'<text x="{x}" y="{y + i * step}" font-size="{size}" font-weight="700" '
                   f'fill="{fill}">{body}</text>')
    return out


def strip_svg(strip, x0, x1, base, heights, colours):
    """One thin tick per shared task, as a few paths. States: 0 untried, 1 tried, 2 fixed, 3 rare."""
    n = len(strip)
    if not n:
        return []
    pitch = (x1 - x0) / n
    width = min(max(pitch * 0.45, 0.7), 2.2)
    paths = [[], [], [], []]
    for i, state in enumerate(strip):
        paths[state].append(f"M{x0 + (i + 0.5) * pitch:.1f} {base}v-{heights[state]}")
    out = [f'<g data-ticks="{n}" fill="none">']
    for state in range(4):
        if paths[state]:
            w = width * 1.5 if state == 3 else width
            out.append(f'<path d="{"".join(paths[state])}" stroke="{colours[state]}" '
                       f'stroke-width="{w:.2f}"/>')
    out.append("</g>")
    return out


def _stats(card):
    """The numbers row: non-zero numbers only, as (label, value, caption, accent)."""
    out = []
    if card["attempts"]:
        cap = f"{num(card['comp_attempts'])} on competition tasks" if card["comp_attempts"] else ""
        out.append(("ATTEMPTS", num(card["attempts"]), cap, False))
    if card["fixed"]:
        cap = f"{num(card['comp_fixed'])} of {COMPETITION_TASKS} competition tasks" if card["comp_fixed"] else ""
        out.append(("TASKS FIXED", num(card["fixed"]), cap, False))
    if card["rare"]:
        out.append(("RARE FIXES", num(card["rare"]), f"at most 1 in {round(1 / RARE_MAX_SHARE)} teams fixed", True))
    if card["built"]:
        cap = f"{num(card['others_ran'])} run by other teams" if card["others_ran"] else ""
        out.append(("TASKS BUILT", num(card["built"]), cap, False))
    return out


def _head(name, team, role, dark_text=INK):
    """Shared top of both card styles. Returns (svg parts, baseline of the last line above the body)."""
    lines, size = wrap_name(name)
    y0 = round(136 + 0.74 * size)
    step = size + 8
    parts = [f'<rect x="60" y="52" width="48" height="6" fill="{ACCENT}"/>',
             f'<text x="60" y="94" font-size="20" font-weight="700" letter-spacing="3" '
             f'fill="{ACCENT}">GEMMA 4 AGENT COMMUNITY DATASET</text>',
             f'<text x="1140" y="94" font-size="16" font-weight="700" letter-spacing="3" '
             f'text-anchor="end" fill="{MUTED}">{xml_escape(role)}</text>',
             f'<line x1="60" y1="118" x2="1140" y2="118" stroke="{RULE}" stroke-width="2"/>']
    for i, line in enumerate(lines):
        parts.append(f'<text x="60" y="{y0 + i * step}" font-size="{size}" font-weight="800" '
                     f'fill="{dark_text}">{xml_escape(line)}</text>')
    last = y0 + (len(lines) - 1) * step
    if team:
        team_line = team if len(team) <= 70 else team[:67].rstrip() + "..."
        last += 34
        parts.append(f'<text x="60" y="{last}" font-size="22" font-weight="500" fill="{MUTED}">'
                     f'{xml_escape(team_line)}</text>')
    return parts, last


def _frame(name, role, body, font_css=True):
    style = ""
    if font_css:
        style = ("<defs><style>@font-face{font-family:'Manrope';font-weight:500 800;font-style:normal;"
                 f"src:url(data:font/woff2;base64,{MANROPE_WOFF2_B64}) format('woff2');}}</style></defs>")
    t = xml_escape(f"{name}, {role.lower()}, {TITLE}")  # used as text and as an attribute value
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" '
            f'font-family="{FONT}" role="img" aria-label="{t}">\n'
            f"<title>{t}</title>\n{style}\n" + "\n".join(body) + "\n</svg>\n")


def card_svg(name, card, field_attempts, n_contrib, style="a"):
    """The 1200 x 630 share card. card comes from card_data(); style 'a' is calm, 'b' is bolder."""
    role = "CURATOR" if card["curator"] else ("FOUNDING CONTRIBUTOR" if card.get("founding") else "CONTRIBUTOR")
    if style == "b":
        return _card_b(name, role, card, field_attempts, n_contrib)
    parts = [f'<rect width="1200" height="630" fill="{PAPER}"/>']
    head, last = _head(name, card["team"], role)
    parts += head
    stats = _stats(card)
    totals = f"{num(field_attempts)} attempts from {num(n_contrib)} contributors"
    human_size = 20
    if not stats:
        parts.append(f'<text x="60" y="400" font-size="34" font-weight="500" fill="{INK}">'
                     f'Shared their work with the curator.</text>')
    else:
        if card["strip"]:
            lines, size = fit_words(highlight(card), (38, 34, 30, 28), 1080, 1)
            parts += words_svg(60, last + 48, lines, size, round(size * 1.2), INK)
        else:  # no strip: a larger sentence, centred in the space the strip would take
            lines, size = fit_hero(highlight(card), (52, 46, 40, 34), 1080)
            step = round(size * 1.2)
            top = (last + 12 + 436) / 2 - (len(lines) * step) / 2
            parts += words_svg(60, round(top + size * 0.8), lines, size, step, INK)
        if card["strip"]:
            parts += strip_svg(card["strip"], 60, 1140, 394, (16, 24, 50, 74), (RULE, TICK_TRIED, ACCENT, ACCENT))
            parts += [f'<text x="60" y="418" font-size="13" font-weight="700" letter-spacing="2" fill="{MUTED}">'
                      f'MOST FIXED</text>',
                      f'<text x="600" y="418" font-size="13" font-weight="500" letter-spacing="1" '
                      f'text-anchor="middle" fill="{MUTED}">{xml_escape(LINE.upper())}</text>',
                      f'<text x="1140" y="418" font-size="13" font-weight="700" letter-spacing="2" '
                      f'text-anchor="end" fill="{MUTED}">LEAST FIXED</text>']
        parts.append(f'<line x1="60" y1="436" x2="1140" y2="436" stroke="{RULE}" stroke-width="2"/>')
        block = len(stats) <= 3
        col = (780 if block else 1080) / len(stats)
        for i, (label, value, cap, acc) in enumerate(stats):
            x = round(60 + i * col)
            parts.append(f'<text x="{x}" y="462" font-size="15" font-weight="700" letter-spacing="3" '
                         f'fill="{MUTED}">{label}</text>')
            parts.append(f'<text x="{x}" y="514" font-size="{fit_size(value, col - 20, (54, 46, 40))}" '
                         f'font-weight="800" fill="{ACCENT if acc else INK}">{xml_escape(value)}</text>')
            if cap:
                parts.append(f'<text x="{x}" y="538" font-size="{fit_size(cap, col - 20, (15, 14, 13, 12))}" '
                             f'font-weight="500" fill="{MUTED}">{xml_escape(cap)}</text>')
        if block:
            parts += [f'<line x1="840" y1="450" x2="840" y2="528" stroke="{RULE}" stroke-width="2"/>',
                      f'<text x="870" y="462" font-size="15" font-weight="700" letter-spacing="3" '
                      f'fill="{MUTED}">THE DATASET</text>',
                      f'<text x="870" y="496" font-size="24" font-weight="700" fill="{INK}">'
                      f'{xml_escape(num(field_attempts))} attempts</text>',
                      f'<text x="870" y="528" font-size="24" font-weight="500" fill="{MUTED}">'
                      f'{xml_escape(num(n_contrib))} contributors</text>']
        else:
            human_size = 15
            parts.append(f'<text x="1140" y="592" font-size="15" font-weight="500" text-anchor="end" '
                         f'fill="{MUTED}">{xml_escape(totals)}</text>')
    parts += [f'<line x1="60" y1="556" x2="1140" y2="556" stroke="{RULE}" stroke-width="2"/>',
              f'<text x="60" y="592" font-size="{human_size}" font-weight="500" fill="{MUTED}">{xml_escape(HUMAN)}</text>']
    return _frame(name, role, parts)


def _card_b(name, role, card, field_attempts, n_contrib):
    """Bolder take: an ink panel carries the sentence, the shared-task strip and the numbers."""
    panel = 274
    parts = [f'<rect width="1200" height="630" fill="{PAPER}"/>',
             f'<rect y="{panel}" width="1200" height="{630 - panel}" fill="{INK}"/>']
    head, last = _head(name, card["team"], role)
    parts += head
    stats = _stats(card)
    if not stats:
        parts.append(f'<text x="60" y="420" font-size="40" font-weight="700" fill="{PAPER}">'
                     f'Shared their work with the curator.</text>')
    else:
        if card["strip"]:
            lines, size = fit_words(highlight(card), (44, 40, 36, 32, 28), 1080, 2)
            parts += words_svg(60, panel + 52, lines, size, round(size * 1.18), PAPER)
        else:  # no strip: a larger sentence, centred in the panel above the numbers
            lines, size = fit_hero(highlight(card), (56, 50, 44, 38), 1080)
            step = round(size * 1.18)
            top = (panel + 508) / 2 - (len(lines) * step) / 2
            parts += words_svg(60, round(top + size * 0.8), lines, size, step, PAPER)
        if card["strip"]:
            parts += strip_svg(card["strip"], 60, 1140, 470, (18, 28, 56, 76), (INK_FAINT, INK_TRIED, ACCENT, ACCENT))
            parts += [f'<text x="60" y="492" font-size="12" font-weight="700" letter-spacing="2" '
                      f'fill="{INK_MUTED}">MOST FIXED</text>',
                      f'<text x="600" y="492" font-size="12" font-weight="500" letter-spacing="1" '
                      f'text-anchor="middle" fill="{INK_MUTED}">{xml_escape(LINE.upper())}</text>',
                      f'<text x="1140" y="492" font-size="12" font-weight="700" letter-spacing="2" '
                      f'text-anchor="end" fill="{INK_MUTED}">LEAST FIXED</text>']
        parts.append(f'<line x1="60" y1="508" x2="1140" y2="508" stroke="{INK_FAINT}" stroke-width="2"/>')
        col = 1080 / len(stats)
        for i, (label, value, cap, acc) in enumerate(stats):
            x = round(60 + i * col)
            parts.append(f'<text x="{x}" y="552" font-size="{fit_size(value, col - 20, (34, 30, 26))}" '
                         f'font-weight="800" fill="{ACCENT if acc else PAPER}">{xml_escape(value)}</text>')
            tag, tag_size = label, 12
            for fs in (12, 11) if cap else ():
                full = f"{label}, {cap.upper()}"
                if len(full) * (fs * TEXT_W + 1.5) <= col - 20:
                    tag, tag_size = full, fs
                    break
            parts.append(f'<text x="{x}" y="574" font-size="{tag_size}" font-weight="700" letter-spacing="1.5" '
                         f'fill="{INK_MUTED}">{xml_escape(tag)}</text>')
    parts += [f'<text x="60" y="608" font-size="15" font-weight="500" fill="{INK_MUTED}">{xml_escape(HUMAN)}</text>',
              f'<text x="1140" y="608" font-size="15" font-weight="500" text-anchor="end" fill="{INK_MUTED}">'
              f'{xml_escape(num(field_attempts))} attempts from {xml_escape(num(n_contrib))} contributors</text>']
    return _frame(name, role, parts)


# ----------------------------------------------------------------------------- png

def find_resvg(path=None):
    """resvg for the PNG copies: path, else GEMMA_RESVG, else the installed default
    (cards.default_resvg, docs/operations.md). None when it is missing: then there are no PNG
    copies, and never a Chrome fallback."""
    return shared().find_resvg(path)


def png_problem(resvg=None):
    """Why the PNG copies cannot be drawn (resvg or the Manrope font file missing), or None."""
    return shared().resvg_problem(resvg)


def png_size(path):
    try:
        data = Path(path).read_bytes()[:24]
    except OSError:
        return None
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def render_png(svg, png, scale=1, resvg=None):
    """Draw one SVG at its own size (times scale) with resvg (cards.run_resvg: no script engine,
    nothing loaded but the Manrope font files, no system fonts). True when the PNG is right.
    Fails closed: without resvg or Manrope, no PNG and False, never a Chrome fallback."""
    m = re.search(r'<svg[^>]*?\swidth="(\d+)"[^>]*?\sheight="(\d+)"', Path(svg).read_text(encoding="utf-8"))
    resvg = find_resvg(resvg)
    if not m or not resvg:
        return False
    w, h = int(m.group(1)), int(m.group(2))
    png = Path(png).resolve()
    ok = shared().run_resvg(resvg, svg, png, scale) and png_size(png) == (w * scale, h * scale)
    if not ok and png.exists():
        png.unlink()
    return ok


def write_pngs(items, resvg=None, jobs=4):
    """items: (svg path, scale). Identical SVGs are drawn once and copied. Draws with resvg (path,
    GEMMA_RESVG or the installed default); writes nothing without it. Returns PNGs written."""
    resvg = find_resvg(resvg)
    if not resvg or not items:
        return 0
    first, copies, unique = {}, [], []
    for svg, scale in items:
        key = (Path(svg).read_bytes(), scale)
        if key in first:
            copies.append((svg, first[key]))
        else:
            first[key] = svg
            unique.append((svg, scale))
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        ok = dict(zip([s for s, _ in unique],
                      ex.map(lambda it: render_png(it[0], Path(it[0]).with_suffix(".png"), it[1], resvg), unique)))
    n = sum(ok.values())
    for svg, src in copies:
        if ok.get(src):
            shutil.copyfile(Path(src).with_suffix(".png"), Path(svg).with_suffix(".png"))
            n += 1
    return n


# ----------------------------------------------------------------------------- main

def build(store, out, version="0.1.0", date=None, base_url="https://example.org/gemma-community-dataset",
          card_style="a", teams_csv=None, curator=CURATOR_USER, private_counts=True, png=None, ledger=None,
          resvg=None):
    """Write the release folder. png: None draws PNGs with resvg (resvg, else GEMMA_RESVG, else the
    installed default) when it and the Manrope font file are there, False never. ledger: the
    founding ledger (default founding.json next to the store); new grants are added to it."""
    date = date or datetime.date.today().isoformat()
    res = recognise(read_store(store), read_teams(teams_csv) if teams_csv else None, curator, private_counts)
    ledger = Path(ledger) if ledger else default_ledger(store)
    before = read_ledger(ledger)
    grants = founding(res["people"], before, curator=curator, given=date)
    if len(grants) != len(before) or not ledger.exists():
        write_ledger(ledger, grants)
    apply_founding(res, grants)
    C = cards_module()
    people = res["people"]
    out = Path(out)
    (out / "badges").mkdir(parents=True, exist_ok=True)
    (out / "cards").mkdir(parents=True, exist_ok=True)

    def w(name, text):
        with open(out / name, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    w("CONTRIBUTORS.md", contributors_md(res))
    w("RARE-FIXES.md", rare_md(res))
    w("CITATION.cff", cff(people, version, date))
    w("citation.bib", bibtex(people, version, date))
    w("index.md", index_md(people, base_url))
    items = []
    for owner, p in sorted(people.items()):
        if not p["file"]:
            continue
        role = "curator" if p["curator"] else (FOUNDING_MD if p.get("founding") else "contributor")
        w(f"badges/{p['file']}.svg", badge_svg(value=role))
        w(f"cards/{p['file']}.svg", card_svg(p["name"], card_data(res, owner), res["field"]["attempts"],
                                             res["field"]["contributors"], card_style))
        items += [(out / "badges" / f"{p['file']}.svg", 2), (out / "cards" / f"{p['file']}.svg", 1)]
        if C:  # the three cards.py styles; pipeline.py uses these files when they exist
            stats = card_stats(res, owner)
            for style in C.STYLES:
                w(f"cards/{p['file']}-{style}.svg", C.render_card(stats, style))
                items.append((out / "cards" / f"{p['file']}-{style}.svg", 1))
    problem = png_problem(resvg) if png is not False else None
    n_png = write_pngs(items, resvg) if png is not False and not problem else 0
    note = "" if png is False else (f", no PNG files ({problem})" if problem else f", {n_png} PNG files")
    n_cards = sum(1 for p in people.values() if p["file"])
    n_founding = sum(1 for p in people.values() if p.get("founding"))
    print(f"{len(people)} contributors ({n_founding} founding), {n_cards} badges and card sets{note}, "
          f"{num(res['field']['attempts'])} attempts. Wrote {out}")
    return res


# ----------------------------------------------------------------------------- spotlight

def spotlight_fact(card):
    """One factual highlight from a contributor's public numbers. Never a task name, never a rank."""
    if card["rare"]:
        return (f"fixed {plural(card['rare'], 'task')} that at most 1 in {round(1 / RARE_MAX_SHARE)} "
                "teams fixed")
    if card["hardest"]:
        return f"fixed a task that 1 in {num(one_in(card['hardest']))} teams fixed"
    if card["built"]:
        out = f"built {plural(card['built'], 'new practice task')}"
        return out + (f", {num(card['others_ran'])} of them run by other teams" if card["others_ran"] else "")
    if card["fixed"] and card["fixed"] == card["comp_fixed"]:
        return f"fixed {num(card['comp_fixed'])} of {COMPETITION_TASKS} competition tasks"
    if card["fixed"]:
        return f"fixed {plural(card['fixed'], 'task')}, each confirmed by the official grader"
    if card["attempts"]:
        return f"shared {plural(card['attempts'], 'attempt')}, failures included"
    return "shared their work with the dataset"


def spotlight(store, since, out=None, teams_csv=None, curator=CURATOR_USER, ledger=None, private_counts=True):
    """Write a Markdown draft for a forum update about the contributors who are new since a date
    (YYYY-MM-DD, by the first version time of their contributions): name, team, founding tag and one
    factual highlight each, from their public numbers. Alphabetical; never ranked; never names a task.
    It writes only the draft (default: spotlight-SINCE.md next to the store) and returns its path;
    the founding ledger is read, never written."""
    since = str(since)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
        raise ValueError("since must look like 2026-12-03")
    res = recognise(read_store(store), read_teams(teams_csv) if teams_csv else None, curator, private_counts)
    apply_founding(res, founding(res["people"], read_ledger(Path(ledger) if ledger else default_ledger(store)),
                                 curator=curator))
    new = [p for p in ordered(res["people"]) if not p["curator"] and (p.get("first_time") or "")[:10] >= since]
    lines = [f"# Draft: new contributors since {since}", "",
             "A draft for a forum update. Check every line before posting.", ""]
    if not new:
        lines += [f"No new contributors since {since}.", ""]
    else:
        lines += [f"Welcome to the {plural(len(new), 'new contributor')}, in alphabetical order. Every number "
                  "comes from the official grader, and each team counts once per task.", ""]
        for p in new:
            card = card_data(res, p["owner"])
            line = f"- **{md_escape(p['name'])}**" + _who_extra(p)
            if card["team"]:
                line += f", team {md_escape(card['team'])}"
            lines.append(line + ": " + spotlight_fact(card) + ".")
        lines.append("")
        if any(p.get("founding") for p in new):
            lines += [f"Founding contributors are the first {FOUNDING_SLOTS} people to share their work. "
                      "The tag stays once given.", ""]
    path = Path(out) if out else Path(store).resolve().parent / f"spotlight-{since}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--store", required=True, help="path to master.sqlite")
    ap.add_argument("--out", help="release folder (the Hugging Face repository); required unless --spotlight")
    ap.add_argument("--founding-ledger", help="the file that keeps founding contributor slots "
                    "(default: founding.json next to the store)")
    ap.add_argument("--spotlight", metavar="SINCE", help="write only a forum update draft about contributors "
                    "new since this date (YYYY-MM-DD)")
    ap.add_argument("--draft", help="where --spotlight writes its draft (default: spotlight-SINCE.md next to the store)")
    ap.add_argument("--version", default="0.1.0")
    ap.add_argument("--date", default=None, help="release date, YYYY-MM-DD (default: today)")
    ap.add_argument("--base-url", default="https://example.org/gemma-community-dataset",
                    help="where the release folder is published, for the snippets in index.md")
    ap.add_argument("--teams", help="CSV of Kaggle usernames and teams, such as the competition leaderboard download")
    ap.add_argument("--curator", default=CURATOR_USER, help="Kaggle username listed outside every comparison "
                    "(default %(default)s; an empty value lists nobody apart)")
    ap.add_argument("--private-counts", action=argparse.BooleanOptionalAction, default=True,
                    help="show counts from private attempts for contributors who opted in (default on)")
    ap.add_argument("--card-style", choices=("a", "b"), default="a", help="a is calm, b is bolder")
    ap.add_argument("--no-png", action="store_true", help="skip the PNG copies")
    ap.add_argument("--resvg", help="resvg for the PNG copies (default: GEMMA_RESVG, else the installed "
                    "copy named in docs/operations.md)")
    a = ap.parse_args(argv)
    if a.date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.date):
        sys.exit("--date must look like 2026-12-03")
    if a.spotlight:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.spotlight):
            sys.exit("--spotlight must look like 2026-12-03")
        path = spotlight(a.store, a.spotlight, a.draft, a.teams, a.curator, a.founding_ledger, a.private_counts)
        print(f"Wrote the spotlight draft {path}")
        return
    if not a.out:
        ap.error("--out is required")
    build(a.store, a.out, a.version, a.date, a.base_url, a.card_style, a.teams, a.curator, a.private_counts,
          False if a.no_png else None, a.founding_ledger, a.resvg)


if __name__ == "__main__":
    main()
