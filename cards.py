#!/usr/bin/env python3
"""Share cards for contributors to the Gemma 4 agent community dataset (second design).

render_card(stats, style) returns a 1200 x 630 SVG string in one of three styles:

    tiles   a light grid of rounded tiles on paper
    night   the same grid on ink
    hero    one large figure in an ink tile, a few small stats below it

render_badge(stats) returns a small two-part badge as an SVG string.

stats keys: name, team (optional), model_class, attempts, tasks_fixed, competition_fixed
(optional, out of 129, only when the contributor opted in), rare_fixes (optional: tasks at most
1 in 10 teams fixed, among tasks at least 10 teams tried), hardest_fix_n (optional: "1 in N teams
fixed it"), tasks_built (optional), strip (optional list of (share_fixed, state) per task in the
field, state one of fixed, rare, tried, untried), dataset_attempts, dataset_contributors,
founding (optional: true for a founding contributor, a tag in the header and on the badge),
preview (optional: true for the instant preview pack.py draws before the official regrade).

A preview card uses the contributor's own grades only. It shows no field numbers, no rare fix
and no hardest fix, and its header carries the label "Preview: before official regrading".
preview_stats(rows, contributor) makes its stats from pack.py's attempt records, and
write_preview(folder, rows, contributor) writes card-tiles.svg, card-night.svg and card-hero.svg
(plus PNG copies: with resvg when one is given, installed or on PATH, else with headless Chrome).
run_resvg draws the curator's PNG copies; it has no script engine and loads nothing but fonts.

What the layout promises:
- A zero or missing stat gets no tile. The other tiles reflow, so no gap is left behind.
- Nothing is ranked. Stats describe the contributor's own runs; the field appears only as dots.
- All text is cleaned of control characters and e-mail addresses, cut to 120 characters, then
  escaped for XML text and attributes alike (esc).
- Long names and team names shrink first, then wrap onto a second line, then end in an ellipsis.
  Widths are measured with Manrope's own advance widths and checked against a plain per-letter
  estimate that also covers the system fallback font, whichever is wider.
- Manrope (SIL OFL 1.1, Latin subset, weights 500 to 800, tabular figures kept) is embedded as
  base64 woff2. Other glyphs fall back to the system sans.

Standard library only, Python 3.9 or newer.

    python cards.py OUT_DIR             writes the sample cards (three styles, two contributors) and badge.svg
    python cards.py --collage OUT.png   writes the forum image: three made-up example cards on one page
"""
import base64
import collections
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

W, H = 1200, 630
STYLES = ("tiles", "night", "hero")
PAPER, INK, ACCENT = "#f7f5ef", "#192220", "#c84425"
COMPETITION_TASKS = 129
TITLE = "Gemma 4 agent community dataset"
KICKER = "GEMMA 4 AGENT COMMUNITY DATASET"
HUMAN = "Thanks for sharing the misses too."
FOUNDING = "Founding contributor"
PREVIEW = "Preview: before official regrading"
FONT_STACK = "Manrope, 'Segoe UI', -apple-system, 'Helvetica Neue', Helvetica, Arial, sans-serif"
STATES = ("untried", "tried", "fixed", "rare")

EMAIL_RE = re.compile(r"[^\s@<>()\[\]{},;:\"']+@[^\s@<>()\[\]{},;:\"']+")
_BAD_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069"
                        "\ufeff\ud800-\udfff\ufffe\uffff]")
MAX_TEXT = 120  # longest contributed string (name, team, model) a card, badge or page keeps
# Characters XML 1.0 cannot hold at all; esc() drops them so every SVG still parses.
_XML_INVALID = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_MARKUP = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}
_MARKUP_RE = re.compile("[&<>\"']")


# ----------------------------------------------------------------------------- colour

def mix(a, b, t):
    """Colour a moved a share t of the way towards colour b, as #rrggbb."""
    pa = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    pb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(round(x + (y - x) * t)) for x, y in zip(pa, pb))


# Every colour is paper, ink or rust, or a blend of two of them.
LIGHT = {
    "bg": PAPER, "fg": INK, "muted": mix(INK, PAPER, 0.42),
    "tile": mix(PAPER, INK, 0.045), "line": mix(PAPER, INK, 0.10),
    "acc_tile": mix(PAPER, ACCENT, 0.08), "acc_line": mix(PAPER, ACCENT, 0.24), "acc_text": ACCENT,
    "kicker": ACCENT, "ring": INK,
    "dots": {"untried": mix(PAPER, INK, 0.10), "tried": mix(PAPER, INK, 0.32),
             "fixed": ACCENT, "rare": ACCENT},
}
DARK = {
    "bg": INK, "fg": PAPER, "muted": mix(PAPER, INK, 0.40),
    "tile": mix(INK, PAPER, 0.05), "line": mix(INK, PAPER, 0.11),
    "acc_tile": mix(INK, ACCENT, 0.16), "acc_line": mix(INK, ACCENT, 0.42), "acc_text": PAPER,
    "kicker": mix(PAPER, INK, 0.28), "ring": PAPER,
    "dots": {"untried": mix(INK, PAPER, 0.12), "tried": mix(INK, PAPER, 0.36),
             "fixed": ACCENT, "rare": ACCENT},
}


# ----------------------------------------------------------------------------- font

# Built once with fontTools from Visual Future's manrope.ttf (variable, wght 200 to 800):
# instancer.instantiateVariableFont(font, {"wght": (500, 800)}), then subset to the code points
# below with layout features kern and tnum, woff2. Advance widths come from full instances at
# weights 500, 700 and 800, in units of 1/2000 em, packed as little-endian uint16 in code order.
_RANGES = ((0x20, 0x7E), (0xA0, 0xFF), (0x100, 0x17F))
_EXTRA = (0x2018, 0x2019, 0x201C, 0x201D, 0x2026, 0x2022, 0x2009, 0x202F, 0x2192, 0x2212, 0x00B7)
_NOT_IN_FONT = (0x114, 0x115, 0x12C, 0x12D, 0x132, 0x133, 0x138, 0x13F, 0x140, 0x149, 0x14E, 0x14F,
                0x17F, 0x2009, 0x202F)
TAB_EM = 0.62  # tabular figures, the same at every weight

MANROPE_WOFF2_B64 = (
    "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"
    "mk70/VZzfM8fvrgMzHJfolOxetr+ByPh5+UBAA=="
)

_WIDTHS_B64 = {
    500: (
        "kAGSAkIDOAe0BAoHIgXKAWYDZgN8A34ELAJIAxwCJQPkBCwDhQRlBKgEiQTaBAEEngTaBHMCfALcBNwF3AQrBBYHDAXWBKYF"
        "UgV+BPwDlAVyBfIBuAPHBAwEmwZvBbgFzwS4BQEF7ASwBIgF0ARqB90EfQTtBDkDJQM5A0IFKAX0A2UEsARiBLEEnQTVArAE"
        "uQTyAQ4C/APyAcIGuQSxBLAEsQTrAiUENwO5BBYEFgYwBDQEJgRbAxoCWwNQBZABkgJiBHYEFgV9BBoCJQQcBH4GeQJRBLAE"
        "SAP2BOADhAOwBCgDFQP0A8wEKwXgASUDkgK2AlEExAeCB8cHKwQMBQwFDAUMBQwFDAU6B6YFfgR+BH4EfgTyAfIB8gHyAUsF"
        "bwW4BbgFuAW4BbgF3AO4BYgFiAWIBYgFfQS9BMUEZQRlBGUEZQRlBGUEWAdiBJ0EnQSdBJ0E8gHyAfIB8gGWBLkEsQSxBLEE"
        "sQSxBDgEsQS5BLkEuQS5BDQEsAQ0BAwFZQQMBWUEDAVlBKYFYgSmBWIEpgViBKYFYgRSBckFSwWxBH4EnQR+BJ0EfgSdBH4E"
        "nQSUBbAElAWwBJQFsASUBbAEcgW5BJoFuQTyAfIB8gHyAfIB8gHyAfIBuAMOAscE/AMMBPIBDATyAQwE3gIgBP8CbwW5BG8F"
        "uQRvBbkEbwW5BLgFsQS4BbEEuwjyBwEF6wIBBesCAQXrAuwEJQTsBCUE7AQlBOwEJQSwBDcDsAQ3A7AEXwOIBbkEiAW5BIgF"
        "uQSIBbkEiAW5BIgFuQRqBxYGfQQ0BH0E7QQmBO0EJgTtBCYE5QHlAR0DHQM8BSQF2Qc4BA=="
    ),
    700: (
        "kAHRAqYDRwfoBAkHOQUJAooDigOhA3cEXwJIA18CYgMkBWwDpwSLBMEElATbBCsEyQTbBK0CrwL7BNwF+wRSBCMHPQXuBMUF"
        "eQWSBBcEuAWjBTEC6QMOBSsErgacBdsF/QTbBSgFIwW9BKAFAQWfBx8FxwQvBU8DYgNPA1EFKAU1BIAE0AR/BNIEtAT0AtAE"
        "4wQxAkECNAQxAgYH4wTUBNAE0gQeAzsEYgPjBFIERQZUBF8EKwSCA1kCggOYBZAB0QJ/BHYEPQXHBFkCOwRZBO0GgAKUBLAE"
        "SAMeBfUDhAOwBDgDKAM1BPUElgUVAjsDsAK/ApQEFwjsBwgIUgQ9BT0FPQU9BT0FPQVVB8UFkgSSBJIEkgQxAjECMQIxAnwF"
        "nAXbBdsF2wXbBdsF9QPbBaAFoAWgBaAFxwTsBPQEgASABIAEgASABIAEUAd/BLQEtAS0BLQEMQIxAjECMQKpBOME1ATUBNQE"
        "1ATUBDgE1ATjBOME4wTjBF8E0ARfBD0FgAQ9BYAEPQWABMUFfwTFBX8ExQV/BMUFfwR5BSMGfAXSBJIEtASSBLQEkgS0BJIE"
        "tAS4BdAEuAXQBLgF0AS4BdAEowXjBMsF4wQxAjECMQIxAjECMQIxAjEC6QNBAg4FNAQrBDECKwQxAisEbQNMBB0DnAXjBJwF"
        "4wScBeMEnAXjBNsF1ATbBdQEsgjqBygFHgMoBR4DKAUeAyMFOwQjBTsEIwU7BCMFOwS9BGIDvQRiA70EigOgBeMEoAXjBKAF"
        "4wSgBeMEoAXjBKAF4wSfB0UGxwRfBMcELwUrBC8FKwQvBSsEOAI4AoYDhgN/BYwF5wc4BA=="
    ),
    800: (
        "kAHwAtgDTgcCBQgHRAUoApwDnAO0A3QEeAJIA4ACgANEBYwDuASeBM4EmgTcBEAE3gTcBMoCyAIKBdwFCgVmBCoHVgX6BNQF"
        "jAWcBCQEygW8BVACAgQyBToEuAayBewFFAXsBTwFPgXEBKwFGgW6B0AF7ARQBVoDgANaA1gFKAVWBI4E4ASOBOIEwAQEA+AE"
        "+ARQAloCUARQAigH+ATmBOAE4gQ4A0YEeAP4BHAEXAZmBHQELgSWA3gClgO8BZAB8AKOBHYEUAXsBHgCRgR4BCQHgwK2BLAE"
        "SAMyBQAEhAOwBEADMgNWBAoFzAUwAkYDvwLDArYEQAghCCgIZgRWBVYFVgVWBVYFVgViB9QFnAScBJwEnARQAlACUAJQApQF"
        "sgXsBewF7AXsBewFAgTsBawFrAWsBawF7AQEBQwFjgSOBI4EjgSOBI4ETAeOBMAEwATABMAEUAJQAlACUAKyBPgE5gTmBOYE"
        "5gTmBDgE5gT4BPgE+AT4BHQE4AR0BFYFjgRWBY4EVgWOBNQFjgTUBY4E1AWOBNQFjgSMBVAGlAXiBJwEwAScBMAEnATABJwE"
        "wATKBeAEygXgBMoF4ATKBeAEvAX4BOQF+ARQAlACUAJQAlACUAJQAlACAgRaAjIFUAQ6BFACOgRQAjoEtANiBCwDsgX4BLIF"
        "+ASyBfgEsgX4BOwF5gTsBeYErgjmBzwFOAM8BTgDPAU4Az4FRgQ+BUYEPgVGBD4FRgTEBHgDxAR4A8QEoAOsBfgErAX4BKwF"
        "+ASsBfgErAX4BKwF+AS6B1wG7AR0BOwEUAUuBFAFLgRQBS4EYgJiAroDugOgBcAF7gc4BA=="
    ),
}


def _load_widths():
    codes = sorted(set(c for a, b in _RANGES for c in range(a, b + 1)) | set(_EXTRA))
    codes = [c for c in codes if c not in _NOT_IN_FONT]
    table = {}
    for weight, blob in _WIDTHS_B64.items():
        data = base64.b64decode(blob)
        values = struct.unpack("<%dH" % (len(data) // 2), data)
        table[weight] = {chr(c): v / 2000.0 for c, v in zip(codes, values)}
    return table


_WIDTHS = _load_widths()


def plain_em(ch):
    """A plain per-letter width estimate in em, generous enough for common system sans fonts."""
    if ch == " ":
        return 0.25
    if ch in "iljtfr.,:;!|'`":
        return 0.36
    if ch in "mwMW@%":
        return 0.95
    if "A" <= ch <= "Z":
        return 0.72
    if "0" <= ch <= "9":
        return 0.63
    if "a" <= ch <= "z":
        return 0.58
    if unicodedata.combining(ch):
        return 0.0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 1.0
    return 0.66


def _em(text, weight=500, tabular=False):
    """Width of text in em at size 1: the larger of Manrope's width (plus 3 percent) and plain_em."""
    table = _WIDTHS[500 if weight <= 500 else 700 if weight <= 700 else 800]
    real = plain = 0.0
    for ch in text:
        p = plain_em(ch)
        plain += p
        if tabular and "0" <= ch <= "9":
            real += TAB_EM
        else:
            real += table.get(ch, p)
    return max(real * 1.03, plain)


def measure(text, size, weight=500, spacing=0.0, tabular=False):
    """Estimated rendered width in px, letter-spacing included."""
    return _em(text, weight, tabular) * size + spacing * len(text)


def _wrap(text, max_w, size, weight, spacing):
    words, lines, cur = text.split(" "), [], ""
    for word in words:
        trial = word if not cur else cur + " " + word
        if measure(trial, size, weight, spacing) <= max_w:
            cur = trial
            continue
        if cur:
            lines.append(cur)
            cur = ""
        while word and measure(word, size, weight, spacing) > max_w:  # one long word: split it
            k = len(word) - 1
            while k > 1 and measure(word[:k], size, weight, spacing) > max_w:
                k -= 1
            lines.append(word[:k])
            word = word[k:]
        cur = word
    if cur:
        lines.append(cur)
    return lines


def _ellipsize(line, max_w, size, weight, spacing):
    line = line.rstrip()
    while line and measure(line + "\u2026", size, weight, spacing) > max_w:
        line = line[:-1].rstrip()
    return line + "\u2026"


def _balance(text, lines, max_w, size, weight, spacing):
    """Two wrapped lines of similar length instead of a long line and an orphan word."""
    words = text.split(" ")
    if len(lines) != 2 or " ".join(lines) != text or len(words) < 2:
        return lines
    best, best_w = lines, None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        widest = max(measure(a, size, weight, spacing), measure(b, size, weight, spacing))
        if widest <= max_w and (best_w is None or widest < best_w):
            best, best_w = [a, b], widest
    return best


def fit_text(text, max_w, max_size, min_size, wrap_min=None, max_lines=2, weight=500, spacing=0.0):
    """Return (lines, size). Shrinks from max_size to min_size on one line first, then wraps at
    sizes from min_size down to wrap_min, and as a last resort cuts the final line with an ellipsis."""
    if not text:
        return [], max_size
    unit = _em(text, weight)
    room = max_w - spacing * len(text)
    size = max_size if unit <= 0 else min(max_size, room / unit)
    if size >= min_size:
        return [text], math.floor(size * 2) / 2
    wrap_min = min_size if wrap_min is None else wrap_min
    size = min_size
    while max_lines > 1 and size >= wrap_min - 1e-9:
        lines = _wrap(text, max_w, size, weight, spacing)
        if len(lines) <= max_lines:
            return _balance(text, lines, max_w, size, weight, spacing), size
        size -= 1
    size = wrap_min
    lines = _wrap(text, max_w, size, weight, spacing)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = _ellipsize(lines[-1], max_w, size, weight, spacing)
    return lines, size


# ----------------------------------------------------------------------------- text and data

def clean(text, limit=MAX_TEXT):
    """Printable single-line text: no control or direction characters, no e-mail addresses, at
    most limit characters (None: no limit)."""
    s = "" if text is None else str(text)
    s = _BAD_CHARS.sub("", s)
    s = EMAIL_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit].rstrip() if limit and len(s) > limit else s


def esc(text):
    """The one escape for every string that enters SVG or HTML in this repository (recognition.py
    uses it too). The result is safe as element text and as an attribute value in either quote:
    & < > " and ' become entities, and characters XML cannot hold are dropped."""
    s = _XML_INVALID.sub("", "" if text is None else str(text))
    return _MARKUP_RE.sub(lambda m: _MARKUP[m.group()], s)


def num(n):
    return "{:,}".format(int(n))


def positive(value):
    """A whole number above zero, or None for zero, missing, negative or unusable values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f < 1:
        return None
    return int(round(f))


def strip_states(strip):
    """States per task, sorted from the most fixed task in the field to the least fixed."""
    items = []
    for entry in strip or ():
        try:
            share, state = entry[0], entry[1]
        except (TypeError, IndexError, KeyError):
            continue
        try:
            share = float(share)
            if not math.isfinite(share):
                share = 0.0
        except (TypeError, ValueError):
            share = 0.0
        state = str(state).strip().lower()
        items.append((share, state if state in STATES else "untried"))
    items.sort(key=lambda item: -item[0])
    return [state for _, state in items]


def normalise(stats):
    """Clean every field once. Missing, zero and invalid counts become None."""
    stats = stats or {}
    hardest = positive(stats.get("hardest_fix_n"))
    competition = positive(stats.get("competition_fixed"))
    preview = stats.get("preview") is True
    st = {
        "name": clean(stats.get("name")) or "A contributor",
        "team": clean(stats.get("team")),
        "model": clean(stats.get("model_class")),
        "attempts": positive(stats.get("attempts")),
        "tasks_fixed": positive(stats.get("tasks_fixed")),
        "competition_fixed": competition if competition and competition <= COMPETITION_TASKS else None,
        "rare_fixes": positive(stats.get("rare_fixes")),
        "hardest_fix_n": hardest if hardest and hardest >= 2 else None,
        "tasks_built": positive(stats.get("tasks_built")),
        "strip": strip_states(stats.get("strip")),
        "dataset_attempts": positive(stats.get("dataset_attempts")),
        "dataset_contributors": positive(stats.get("dataset_contributors")),
        "founding": bool(stats.get("founding")) and not preview,
        "preview": preview,
    }
    if preview:  # own grades only: nothing that compares with the field
        for key in ("rare_fixes", "hardest_fix_n", "dataset_attempts", "dataset_contributors"):
            st[key] = None
        st["strip"] = ["fixed" if s in ("fixed", "rare") else "tried" for s in st["strip"] if s != "untried"]
    return st


def _plural(n, one, many):
    return one if n == 1 else many


def stat_spec(key, st, hero=False):
    """Label, value runs and caption for one stat. A run is (text, relative size, colour key, weight)."""
    v = st.get(key)
    if key == "tasks_fixed":
        return {"key": key, "label": _plural(v, "TASK FIXED", "TASKS FIXED"),
                "runs": [(num(v), 1.0, "fg", 800)],
                "caption": "graded by your own runs" if hero and st.get("preview") else None,
                "pill": [(num(v), "fg"), (_plural(v, " task fixed", " tasks fixed"), "muted")]}
    if key == "attempts":
        return {"key": key, "label": _plural(v, "ATTEMPT", "ATTEMPTS"),
                "runs": [(num(v), 1.0, "fg", 800)],
                "caption": ("failures included" if st.get("preview") else "in the shared record") if hero else None,
                "pill": [(num(v), "fg"), (_plural(v, " attempt", " attempts"), "muted")]}
    if key == "competition_fixed":
        return {"key": key, "label": "COMPETITION TASKS FIXED",
                "runs": [(num(v), 1.0, "fg", 800), (" of %d" % COMPETITION_TASKS, 0.34, "muted", 700)],
                "caption": None,
                "pill": [(num(v), "fg"), (" of %d competition tasks fixed" % COMPETITION_TASKS, "muted")]}
    if key == "rare_fixes":
        return {"key": key, "label": _plural(v, "RARE FIX", "RARE FIXES"), "accent": True,
                "runs": [(num(v), 1.0, "acc_text", 800)],
                "caption": _plural(v, "a task", "tasks") + " at most 1 in 10 teams fixed",
                "pill": [(num(v), "fg"), (_plural(v, " rare fix", " rare fixes"), "muted")]}
    if key == "hardest_fix_n":
        return {"key": key, "label": "A TOUGH ONE",
                "runs": [("1 in ", 0.46, "muted", 700), (num(v), 1.0, "fg", 800)],
                "caption": ("teams fixed this task. This agent was one of them." if hero
                            else "teams fixed this task"),
                "pill": [("1 in " + num(v), "fg"), (" teams fixed a task this agent fixed", "muted")]}
    if key == "tasks_built":
        return {"key": key, "label": _plural(v, "TASK BUILT", "TASKS BUILT"),
                "runs": [(num(v), 1.0, "fg", 800)],
                "caption": "new practice tasks for everyone" if hero else None,
                "pill": [(num(v), "fg"), (_plural(v, " task built", " tasks built"), "muted")]}
    if key == "dataset":
        a, c = st["dataset_attempts"], st["dataset_contributors"]
        if a:
            caption = _plural(a, "attempt", "attempts") + (
                " from %s %s" % (num(c), _plural(c, "contributor", "contributors")) if c else " in all")
            runs = [(num(a), 1.0, "fg", 800)]
        else:
            caption, runs = _plural(c, "contributor so far", "contributors so far"), [(num(c), 1.0, "fg", 800)]
        return {"key": key, "label": "THE DATASET", "runs": runs, "caption": caption, "quiet": True,
                "pill": []}
    raise KeyError(key)


def _present(st, keys):
    return [k for k in keys if st[k]]


def _has_dataset(st):
    return bool(st["dataset_attempts"] or st["dataset_contributors"])


# ----------------------------------------------------------------------------- svg pieces

def _f(x):
    return ("%.1f" % x).rstrip("0").rstrip(".")


def _text(x, y, text, size, weight, fill, fit, anchor=None, spacing=0.0, tabular=False, stat=None):
    attrs = 'x="%s" y="%s" font-size="%s" font-weight="%d" fill="%s" data-fit="%s"' % (
        _f(x), _f(y), _f(size), weight, fill, _f(math.floor(fit * 10) / 10))
    if anchor:
        attrs += ' text-anchor="%s"' % anchor
    if spacing:
        attrs += ' letter-spacing="%s"' % _f(spacing)
    if tabular:
        attrs += ' class="n"'
    if stat:
        attrs += ' data-role="%s"' % stat
    return "<text %s>%s</text>" % (attrs, esc(text))


def _runs_text(x, y, runs, fit, anchor=None, role=None):
    """One text line made of differently styled runs: (text, size, weight, fill, tabular, spacing)."""
    body = []
    for text, size, weight, fill, tabular, spacing in runs:
        attrs = 'font-size="%s" font-weight="%d" fill="%s"' % (_f(size), weight, fill)
        if spacing:
            attrs += ' letter-spacing="%s"' % _f(spacing)
        if tabular:
            attrs += ' class="n"'
        body.append("<tspan %s>%s</tspan>" % (attrs, esc(text)))
    attrs = 'x="%s" y="%s" data-fit="%s"' % (_f(x), _f(y), _f(math.floor(fit * 10) / 10))
    if anchor:
        attrs += ' text-anchor="%s"' % anchor
    if role:
        attrs += ' data-role="%s"' % role
    return "<text %s>%s</text>" % (attrs, "".join(body))


def _runs_width(runs):
    return sum(measure(text, size, weight, spacing, tabular)
               for text, size, weight, _, tabular, spacing in runs)


DISPLAY = 48  # from this size up, figures use Manrope's proportional digits


def _value_runs(spec, size, t):
    """Turn a stat's value runs into styled runs at a given size. Large figures are set a little
    tight, with proportional digits: Manrope's tabular 1 leaves a visible gap at display sizes."""
    out = []
    for text, rel, colour, weight in spec["runs"]:
        s = size * rel
        out.append((text, s, weight, t[colour], s < DISPLAY, -0.02 * s if rel >= 1 else 0.0))
    return out


def _value_size(spec, max_w, max_size):
    max_w -= 2  # a little air at the edge of the box
    unit = _runs_width(_value_runs(spec, DISPLAY, LIGHT)) / DISPLAY  # colours do not change widths
    size = min(max_size, max_w / unit) if unit > 0 else max_size
    if size < DISPLAY:  # small figures switch to tabular digits, which are wider
        unit = _runs_width(_value_runs(spec, 1.0, LIGHT))
        size = min(size, max_w / unit)
    return size


def _block(x, y, lines, size, step, weight, fill, fit, spacing=0.0, anchor=None, role=None):
    return [_text(x, y + i * step, line, size, weight, fill, fit, anchor, spacing, stat=role)
            for i, line in enumerate(lines)]


def _matrix_shape(n, w, h, max_pitch=22.0):
    best = exact = None
    for rows in range(1, n + 1):
        cols = -(-n // rows)
        pitch = min(w / cols, h / rows, max_pitch)
        if best is None or pitch > best[0] + 1e-9:
            best = (pitch, rows, cols)
        if n % rows == 0 and (exact is None or pitch > exact[0] + 1e-9):
            exact = (pitch, rows, cols)
        if rows * pitch > h + pitch and pitch < best[0]:
            break
    if exact and exact[0] >= 0.94 * best[0]:
        return exact
    return best


def _bin_states(states, cap):
    """Merge neighbouring tasks when there are too many dots to draw; each dot shows its majority."""
    size = -(-len(states) // cap)
    out = []
    for i in range(0, len(states), size):
        chunk = states[i:i + size]
        out.append(max(STATES, key=lambda s: (chunk.count(s), STATES.index(s))))
    return out


def _matrix(states, x, y, w, h, t, align="left"):
    """One dot per task, column by column, from the most fixed task (left) to the least fixed.
    Columns spread up to 15 percent wider than rows so the strip fills its box. Returns
    (parts, used width, used height, left x)."""
    n = len(states)
    if not n or w < 20 or h < 10:
        return [], 0, 0, x
    pitch, rows, cols = _matrix_shape(n, w, h)
    if pitch < 2.6:
        cap = int((w / 2.6)) * int((h / 2.6))
        states = _bin_states(states, max(cap, 1))
        n = len(states)
        pitch, rows, cols = _matrix_shape(n, w, h)
    pitch_x = min(w / cols, pitch * 1.15)
    used_w, used_h = cols * pitch_x, rows * pitch
    if align == "right":
        x = x + w - used_w
    dot = pitch * 0.64
    paths = {s: [] for s in STATES}
    rings = []
    for i, state in enumerate(states):
        c, r = divmod(i, rows)
        cx, cy = x + (c + 0.5) * pitch_x, y + (r + 0.5) * pitch
        paths[state].append("M%s %sh0" % (_f(cx), _f(cy)))
        if state == "rare":
            rings.append((cx, cy))
    out = ['<g class="strip" data-tasks="%d" fill="none" stroke-linecap="round">' % len(states)]
    for state in STATES:
        if paths[state]:
            out.append('<path d="%s" stroke="%s" stroke-width="%s"/>' % (
                "".join(paths[state]), t["dots"][state], _f(dot)))
    for cx, cy in rings:
        out.append('<circle cx="%s" cy="%s" r="%s" stroke="%s" stroke-width="%s"/>' % (
            _f(cx), _f(cy), _f(pitch * 0.56), t["ring"], _f(max(1.0, pitch * 0.09))))
    out.append("</g>")
    return out, used_w, used_h, x


_LEGEND = (("fixed", "Fixed"), ("rare", "Rare fix"), ("tried", "Tried"), ("untried", "Not tried"))


def _legend(states, x, base, max_w, t, size=12.5, direction=True):
    """Legend for the states that occur, plus the reading direction when there is room."""
    present = set(states)
    items = [(s, label) for s, label in _LEGEND if s in present]
    r = size * 0.36
    parts, cx = [], x
    for state, label in items:
        cy = base - size * 0.34
        parts.append('<circle cx="%s" cy="%s" r="%s" fill="%s"/>' % (_f(cx + r), _f(cy), _f(r),
                                                                    t["dots"][state]))
        if state == "rare":
            parts.append('<circle cx="%s" cy="%s" r="%s" fill="none" stroke="%s" stroke-width="1"/>' % (
                _f(cx + r), _f(cy), _f(r * 1.6), t["ring"]))
        tx = cx + 2 * r + 7
        tw = measure(label, size, 600)
        parts.append(_text(tx, base, label, size, 600, t["muted"], tw + 1))
        cx = tx + tw + 18
    words = "most fixed \u2192 least fixed"
    dw = measure(words, size, 600)
    if direction and cx + 16 + dw <= x + max_w:
        parts.append(_text(x + max_w, base, words, size, 600, t["muted"], dw + 1, anchor="end"))
    return parts


# ----------------------------------------------------------------------------- shared frame

TAG_SIZE, TAG_SPACING = 12, 1.6


def _tag_width(text):
    return math.ceil(measure(text.upper(), TAG_SIZE, 700, TAG_SPACING) - TAG_SPACING) + 32


def _tag(x, cy, text, fill, stroke, colour, role, stroke_w=1.0):
    """A small rounded tag with a capital label, 32 px high, its left edge at x and its middle at cy."""
    label = text.upper()
    tw = measure(label, TAG_SIZE, 700, TAG_SPACING)
    w = _tag_width(text)
    return ['<g class="tag" data-tag="%s">' % role,
            '<rect x="%s" y="%s" width="%s" height="32" rx="16" fill="%s" stroke="%s" stroke-width="%s"/>' % (
                _f(x + stroke_w / 2), _f(cy - 16 + stroke_w / 2), _f(w - stroke_w), fill, stroke, _f(stroke_w)),
            _text(x + 16, cy + TAG_SIZE * 0.36, label, TAG_SIZE, 700, colour, tw + 1, spacing=TAG_SPACING,
                  stat=role),
            "</g>"]


def _header_tag(st, t):
    """(text, fill, stroke, colour, role, stroke width) of the tag beside the model chip, or None.
    A preview says so in solid rust; a founding contributor gets a quiet rust-tinted tag."""
    if st["preview"]:
        return PREVIEW, ACCENT, ACCENT, PAPER, "preview", 1.0
    if st["founding"]:
        return FOUNDING, t["acc_tile"], t["acc_line"], t["acc_text"], "founding", 1.0
    return None


def _header(st, t, x0, x1, top, name_fit):
    """Kicker, tag, model chip, name and team. Returns (parts, bottom y)."""
    parts = []
    ky = top + 14
    cy = ky - 4.7
    parts.append('<rect x="%s" y="%s" width="20" height="7" rx="3.5" fill="%s"/>' % (
        _f(x0), _f(ky - 8.5), ACCENT))
    kx, ks, ksp = x0 + 30, 13, 2.2
    kw = measure(KICKER, ks, 700, ksp)
    tag = _header_tag(st, t)
    tag_w = _tag_width(tag[0]) + 10 if tag else 0
    chip_left = x1
    if st["model"]:
        cs = 14
        room = x1 - (kx + kw + 32) - 32 - tag_w
        lines, cs = fit_text(st["model"], room, 14, 11, 11, 1, 700)
        label = lines[0]
        cw = math.ceil(measure(label, cs, 700)) + 34
        chip_left = x1 - cw
        parts.append('<rect x="%s" y="%s" width="%s" height="32" rx="16" fill="%s" stroke="%s"/>' % (
            _f(chip_left), _f(cy - 16), _f(cw), t["tile"], t["line"]))
        parts.append(_text(chip_left + 16, cy + cs * 0.36, label, cs, 700, t["fg"], cw - 32,
                           stat="model"))
    if tag:
        tag_left = (chip_left if st["model"] else x1 + 10) - tag_w  # tag_w holds a 10 px gap
        parts += _tag(tag_left, cy, *tag)
        chip_left = tag_left
    parts.append(_text(kx, ky, KICKER, ks, 700, t["kicker"], chip_left - 24 - kx, spacing=ksp))
    max_size, min_single, wrap_min = name_fit
    lines, size = fit_text(st["name"], x1 - x0, max_size, min_single, wrap_min, 2, 800, 0)
    sp = -0.02 * size
    if lines and measure(max(lines, key=len), size, 800, sp) > x1 - x0:  # keep the tracking safe
        sp = 0.0
    first = ky + 30 + 0.72 * size
    step = size * 1.06
    parts += _block(x0, first, lines, size, step, 800, t["fg"], x1 - x0, sp, role="name")
    bottom = first + (len(lines) - 1) * step + 0.22 * size
    if st["team"]:
        tlines, tsize = fit_text(st["team"], x1 - x0, 24, 18, 15, 2, 500)
        tfirst = bottom + 10 + 0.72 * tsize
        parts += _block(x0, tfirst, tlines, tsize, tsize * 1.3, 500, t["muted"], x1 - x0, role="team")
        bottom = tfirst + (len(tlines) - 1) * tsize * 1.3 + 0.22 * tsize
    return parts, bottom


def _dataset_runs(st, t, size):
    a, c = st["dataset_attempts"], st["dataset_contributors"]
    strong, soft = (size, 700, t["fg"], True, 0.0), (size, 500, t["muted"], False, 0.0)
    if a and c:
        pieces = [(num(a), strong), (_plural(a, " attempt from ", " attempts from "), soft),
                  (num(c), strong), (_plural(c, " contributor", " contributors"), soft)]
    elif a:
        pieces = [(num(a), strong), (_plural(a, " attempt in the dataset", " attempts in the dataset"), soft)]
    elif c:
        pieces = [(num(c), strong), (_plural(c, " contributor to the dataset", " contributors to the dataset"),
                                     soft)]
    else:
        return []
    return [(text,) + style for text, style in pieces]


def _footer(st, t, x0, x1, base, dataset=True):
    """The human line on the left, the dataset in numbers on the right. Returns (parts, top y)."""
    parts = []
    hs = 18
    hw = measure(HUMAN, hs, 600)
    right = []
    for size in ((16, 15, 14, 13) if dataset else ()):
        right = _dataset_runs(st, t, size)
        if not right or _runs_width(right) <= (x1 - x0) - hw - 40:
            break
    else:
        right = []
    rw = _runs_width(right) if right else 0
    if right:
        parts.append(_runs_text(x1, base, right, rw + 1, anchor="end", role="dataset"))
    box = (x1 - x0) - (rw + 40 if right else 0)
    parts.append(_text(x0, base, HUMAN, hs, 600, t["fg"], box, stat="human"))
    return parts, base - 0.72 * hs


def _frame(st, body, extra_class=""):
    style = ("<style>@font-face{font-family:'Manrope';font-style:normal;font-weight:500 800;"
             "src:url(data:font/woff2;base64,%s) format('woff2');}"
             ".n{font-variant-numeric:tabular-nums;font-feature-settings:'tnum' 1;}</style>"
             % MANROPE_WOFF2_B64)
    who = st["name"] + (" (" + st["team"] + ")" if st["team"] else "")
    title = "%s, contributor, %s" % (who, TITLE)
    facts = []
    for key in ("tasks_fixed", "attempts", "competition_fixed", "rare_fixes", "hardest_fix_n",
                "tasks_built"):
        if st[key]:
            pill = stat_spec(key, st)["pill"]
            facts.append("".join(text for text, _ in pill).strip())
    desc = (st["model"] + ". " if st["model"] else "") + ("; ".join(facts) + "." if facts else "")
    if st["preview"]:
        desc = PREVIEW + ". " + desc
    elif st["founding"]:
        desc = FOUNDING + ". " + desc
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="%s" role="img" aria-label="%s"%s>\n<title>%s</title>\n<desc>%s</desc>\n'
            '<defs>%s</defs>\n%s\n</svg>\n') % (
        W, H, W, H, esc(FONT_STACK), esc(title), extra_class, esc(title), esc(desc), style,
        "\n".join(body))


# ----------------------------------------------------------------------------- tiles

def _tile_rect(x, y, w, h, fill, stroke, radius=24, key=None):
    return ('<rect x="%s" y="%s" width="%s" height="%s" rx="%s" fill="%s" stroke="%s" '
            'stroke-width="1"/>' % (_f(x + 0.5), _f(y + 0.5), _f(w - 1), _f(h - 1), radius, fill, stroke))


def _label_block(spec_label, x, y, inner, t, size=13, min_size=12.5, wrap_min=11):
    lines, size = fit_text(spec_label, inner, size, min_size, wrap_min, 2, 700, 1.5)
    first = y + 0.72 * size
    step = size * 1.4
    parts = _block(x, first, lines, size, step, 700, t["muted"], inner, 1.5, role="label")
    return parts, first + (len(lines) - 1) * step


def _stat_tile(t, rect, spec, value_cap):
    """A secondary tile: label at the top, the figure and an optional caption at the bottom."""
    x, y, w, h = rect
    pad = 26 if w >= 240 else 22
    inner = w - 2 * pad
    if spec.get("accent"):
        fill, stroke = t["acc_tile"], t["acc_line"]
    elif spec.get("quiet"):  # context, not the contributor's own number: outline only, smaller figure
        fill, stroke = t["bg"], t["line"]
        value_cap = min(value_cap, 64)
    else:
        fill, stroke = t["tile"], t["line"]
    parts = ['<g class="tile" data-stat="%s">' % spec["key"], _tile_rect(x, y, w, h, fill, stroke)]
    label, label_base = _label_block(spec["label"], x + pad, y + pad, inner, t)
    parts += label
    caption, csize = [], 15
    if spec.get("caption") and h >= 150:
        caption, csize = fit_text(spec["caption"], inner, 15, 13, 13, 2, 500)
    for attempt in (0, 1):
        cap_h = (len(caption) - 1) * csize * 1.32 + 0.72 * csize if caption else 0
        value_base = y + h - pad - (cap_h + 12 if caption else 0)
        room = value_base - (label_base + 16)
        size = min(_value_size(spec, inner, value_cap), room / 0.74)
        if size >= 34 or not caption:
            break
        caption = []
    runs = _value_runs(spec, size, t)
    parts.append(_runs_text(x + pad, value_base, runs, inner, role="value"))
    if caption:
        first = y + h - pad - (len(caption) - 1) * csize * 1.32
        parts += _block(x + pad, first, caption, csize, csize * 1.32, 500, t["muted"], inner,
                        role="caption")
    parts.append("</g>")
    return parts


def _hero_tile(t, rect, spec, states, preview=False):
    """The large tile: label, the main figure and the dot strip of the field (a preview: of the
    contributor's own tasks, fixed first)."""
    x, y, w, h = rect
    pad = 30
    inner = w - 2 * pad
    key = spec["key"] if spec else "field"
    parts = ['<g class="tile hero" data-stat="%s">' % key, _tile_rect(x, y, w, h, t["tile"], t["line"], 26)]
    label_text = spec["label"] if spec else ("YOUR TASKS" if preview else "TASKS IN THE FIELD")
    label, label_base = _label_block(label_text, x + pad, y + pad, inner, t, 14, 13, 11)
    parts += label
    value_top = label_base + 18
    size = 0
    if states:
        legend_base = y + h - pad + 2
        m_h = max(60.0, min(132.0, h * 0.36))
        m_bottom = legend_base - 12.5 * 0.72 - 16
        m_top = m_bottom - m_h
        dots = _matrix(states, x + pad, m_top, inner, m_h, t)[0]
        parts += dots
        parts += _legend(states, x + pad, legend_base, inner, t, direction=not preview)
        value_base = m_top - 22
    else:
        value_base = y + h - pad
    if spec:
        size = min(_value_size(spec, inner, 170 if states else 210), (value_base - value_top) / 0.74)
        parts.append(_runs_text(x + pad, value_base, _value_runs(spec, size, t), inner, role="value"))
    parts.append("</g>")
    return parts, size


MESSAGE = "Shared their work with the dataset."
PREVIEW_MESSAGE = "Your numbers fill in after the official regrade."


def _message(st):
    return PREVIEW_MESSAGE if st["preview"] else MESSAGE


def _message_tile(t, rect, fill, stroke, pad=30, message=MESSAGE):
    """For a contributor with no counts to show: a plain thank-you sentence instead of figures."""
    x, y, w, h = rect
    inner = w - 2 * pad
    parts = ['<g class="tile hero" data-stat="none">', _tile_rect(x, y, w, h, fill, stroke, 26)]
    parts += _label_block("CONTRIBUTOR", x + pad, y + pad, inner, t, 14, 13, 11)[0]
    lines, size = fit_text(message, inner, 52, 30, 26, 2, 800)
    step = size * 1.12
    first = y + h - pad - (len(lines) - 1) * step
    parts += _block(x + pad, first, lines, size, step, 800, t["fg"], inner, -0.01 * size, role="message")
    parts.append("</g>")
    return parts


NOTE_LABEL = "AFTER THE OFFICIAL REGRADE"
NOTE = "Your card can add rare fixes and your toughest fix."


def _note_tile(t, rect):
    """A preview's quiet tile: what the full card can add after the curator's regrade."""
    x, y, w, h = rect
    pad = 26 if w >= 240 else 22
    inner = w - 2 * pad
    parts = ['<g class="tile" data-stat="note">', _tile_rect(x, y, w, h, t["bg"], t["line"])]
    parts += _label_block(NOTE_LABEL, x + pad, y + pad, inner, t)[0]
    lines, size = fit_text(NOTE, inner, 28, 22, 16, 3, 700)
    step = size * 1.25
    first = y + h - pad - (len(lines) - 1) * step
    parts += _block(x + pad, first, lines, size, step, 700, t["fg"], inner, role="note")
    parts.append("</g>")
    return parts


def _grid_rects(x0, y0, x1, y1, k, gap=16):
    width, height = x1 - x0, y1 - y0
    if k == 0:
        return (x0, y0, width, height), []
    share = {1: 0.60, 2: 0.56, 3: 0.50, 4: 0.50}.get(k, 0.42)
    hero_w = round((width - gap) * share)
    rx0 = x0 + hero_w + gap
    rw = x1 - rx0
    pattern = {1: [1], 2: [1, 1], 3: [2, 1], 4: [2, 2], 5: [3, 2], 6: [3, 3]}[k]
    rh = (height - gap * (len(pattern) - 1)) / len(pattern)
    rects = []
    for r, n in enumerate(pattern):
        tw = (rw - gap * (n - 1)) / n
        for i in range(n):
            rects.append((rx0 + i * (tw + gap), y0 + r * (rh + gap), tw, rh))
    return (x0, y0, hero_w, height), rects


HERO_ORDER_GRID = ("tasks_fixed", "attempts", "tasks_built", "rare_fixes", "hardest_fix_n", "competition_fixed")
SIDE_ORDER = ("attempts", "competition_fixed", "rare_fixes", "hardest_fix_n", "tasks_built")


def _grid_card(st, t):
    x0, x1 = 48, 1152
    hero_keys = _present(st, HERO_ORDER_GRID)
    hero_key = hero_keys[0] if hero_keys else None
    side = [k for k in _present(st, SIDE_ORDER) if k != hero_key]
    if not hero_key and not st["strip"] and side:  # nothing for a hero tile: promote the first stat
        hero_key, side = side[0], side[1:]
    # A single side tile would stand alone in a tall column; the dataset tile keeps it company.
    # With no stats at all, the dataset tile sits beside the thank-you message instead.
    # A preview has no dataset numbers; its note on what the full card adds takes that place.
    message = not hero_key and not st["strip"] and not side
    dataset_tile = (len(side) == 1 or message) and _has_dataset(st)
    if dataset_tile:
        side.append("dataset")
    elif (len(side) == 1 or message) and st["preview"]:
        side.append("note")
    parts = ['<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"])]
    head, bottom = _header(st, t, x0, x1, 40, (76, 52, 44))
    foot, foot_top = _footer(st, t, x0, x1, 596, dataset=not dataset_tile)
    parts += head + foot
    y0, y1 = bottom + 26, foot_top - 28
    hero_rect, rects = _grid_rects(x0, y0, x1, y1, len(side))
    if hero_key or st["strip"]:
        spec = stat_spec(hero_key, st, hero=True) if hero_key else None
        hero_parts, hero_size = _hero_tile(t, hero_rect, spec, st["strip"], st["preview"])
        parts += hero_parts
    else:
        hero_size = 0
        parts += _message_tile(t, hero_rect, t["tile"], t["line"], message=_message(st))
    cap = max(40.0, hero_size * 0.72) if hero_size else 110.0
    for key, rect in zip(side, rects):
        parts += _note_tile(t, rect) if key == "note" else _stat_tile(t, rect, stat_spec(key, st), cap)
    return parts


# ----------------------------------------------------------------------------- hero

HERO_ORDER = ("hardest_fix_n", "rare_fixes", "attempts", "tasks_fixed", "tasks_built", "competition_fixed")
PREVIEW_HERO_ORDER = ("tasks_fixed", "competition_fixed", "attempts")
PILL_ORDER = ("tasks_fixed", "attempts", "competition_fixed", "rare_fixes", "tasks_built")


def _pill_runs(spec, t, size):
    out = []
    for i, (text, colour) in enumerate(spec["pill"]):
        if i == 0:
            out.append((text, size, 800, t[colour], True, 0.0))
        else:
            out.append((text, size * 0.8, 600, t[colour], False, 0.0))
    return out


def _pills(st, t, keys, x0, x1, y, h=50):
    """Small rounded tiles with one stat each, left to right. Drops the last ones if they cannot fit."""
    specs = [stat_spec(k, st) for k in keys]
    for size in (21, 20, 19, 18, 17):
        widths = [math.ceil(_runs_width(_pill_runs(s, t, size))) + 42 for s in specs]
        if sum(widths) + 12 * (len(widths) - 1) <= x1 - x0:
            break
    while specs and sum(widths) + 12 * (len(widths) - 1) > x1 - x0:
        specs, widths = specs[:-1], widths[:-1]
    parts, x = [], x0
    for spec, pw in zip(specs, widths):
        runs = _pill_runs(spec, t, size)
        parts += ['<g class="tile pill" data-stat="%s">' % spec["key"],
                  _tile_rect(x, y, pw, h, t["tile"], t["line"], h // 2),
                  _runs_text(x + 20, y + h / 2 + size * 0.36, runs, pw - 40, role="value"), "</g>"]
        x += pw + 12
    return parts


def _hero_card(st):
    t, d = LIGHT, DARK
    x0, x1 = 48, 1152
    parts = ['<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"])]
    head, bottom = _header(st, t, x0, x1, 40, (60, 42, 34))
    foot, foot_top = _footer(st, t, x0, x1, 596)
    parts += head + foot
    keys = _present(st, PREVIEW_HERO_ORDER if st["preview"] else HERO_ORDER)
    hero_key = keys[0] if keys else None
    pill_keys = [k for k in _present(st, PILL_ORDER) if k != hero_key]
    pill_h = 50
    pill_y = foot_top - 24 - pill_h
    tile_y = bottom + 24
    tile_bottom = (pill_y - 16) if pill_keys else (foot_top - 28)
    x, y, w, h = x0, tile_y, x1 - x0, tile_bottom - tile_y
    pad = 36
    states = st["strip"]
    parts += ['<g class="tile hero" data-stat="%s">' % (hero_key or "none"),
              _tile_rect(x, y, w, h, d["bg"], d["bg"], 28)]
    left_w = (w - 2 * pad) * (0.5 if states else 1.0)
    if states:
        # Right half: a label level with the left one, the legend level with the caption's last
        # line, and the dots centred between them.
        mx = x + pad + left_w + 48
        mw = x + w - pad - mx
        legend_base = y + h - pad
        strip_label = "YOUR TASKS, FIXED FIRST" if st["preview"] else "EVERY TASK, MOST FIXED FIRST"
        _, used_w, _, left = _matrix(states, mx, y + pad, mw, h - 2 * pad - 70, d, "right")
        label, label_base = _label_block(strip_label, left, y + pad, used_w, d, 14, 11)
        gap_top, gap_bottom = label_base + 20, legend_base - 12.5 * 0.72 - 20
        dots, used_w, used_h, left = _matrix(states, mx, gap_top, mw, gap_bottom - gap_top, d, "right")
        shift = (gap_bottom - gap_top - used_h) / 2
        if shift > 0.5:
            dots, used_w, used_h, left = _matrix(states, mx, gap_top + shift, mw, used_h + 0.01, d, "right")
        label = _label_block(strip_label, left, y + pad, used_w, d, 14, 11)[0]
        parts += label + dots
        parts += _legend(states, left, legend_base, used_w, d, direction=False)
    if hero_key:
        spec = stat_spec(hero_key, st, hero=True)
        label, label_base = _label_block(spec["label"], x + pad, y + pad, left_w, d, 14, 11)
        parts += label
        caption, csize = fit_text(spec["caption"] or "", left_w, 24, 18, 17, 2, 500)
        cap_base = y + h - pad - (len(caption) - 1) * csize * 1.3
        value_base = (cap_base - 0.72 * csize - 22) if caption else (y + h - pad)
        size = min(_value_size(spec, left_w, 200), (value_base - label_base - 22) / 0.74)
        parts.append(_runs_text(x + pad, value_base, _value_runs(spec, size, d), left_w, role="value"))
        parts += _block(x + pad, cap_base, caption, csize, csize * 1.3, 500, d["muted"], left_w,
                        role="caption")
    else:
        parts += _label_block("CONTRIBUTOR", x + pad, y + pad, left_w, d, 14, 11)[0]
        lines, size = fit_text(_message(st), left_w, 52, 30, 26, 2, 800)
        step = size * 1.12
        parts += _block(x + pad, y + h - pad - (len(lines) - 1) * step, lines, size, step, 800, d["fg"],
                        left_w, -0.01 * size, role="message")
    parts.append("</g>")
    if pill_keys:
        parts += _pills(st, t, pill_keys, x0, x1, pill_y, pill_h)
    return parts


# ----------------------------------------------------------------------------- public

def render_card(stats, style="tiles"):
    """The 1200 x 630 share card as an SVG string. style is one of STYLES."""
    if style not in STYLES:
        raise ValueError("style must be one of %s, not %r" % (", ".join(STYLES), style))
    st = normalise(stats)
    if style == "hero":
        body = _hero_card(st)
    else:
        body = _grid_card(st, DARK if style == "night" else LIGHT)
    return _frame(st, body, ' data-style="%s"' % style)


FOUNDING_BADGE = mix(INK, ACCENT, 0.5)  # the founding segment sits between the ink and the rust


def render_badge(stats):
    """A small badge: the dataset name on ink, the contributor's main count on rust, and for a
    founding contributor a "Founding contributor" segment between the two."""
    st = normalise(stats)
    left = "Gemma 4 community dataset"
    if st["tasks_fixed"]:
        right = num(st["tasks_fixed"]) + _plural(st["tasks_fixed"], " task fixed", " tasks fixed")
    elif st["attempts"]:
        right = num(st["attempts"]) + _plural(st["attempts"], " attempt", " attempts")
    else:
        right = "contributor"
    segments = [(left, INK, False)]
    if st["founding"]:
        segments.append((FOUNDING, FOUNDING_BADGE, False))
    segments.append((right, ACCENT, True))
    size, height, pad = 12.5, 28, 12
    widths = [math.ceil(measure(text, size, 700, 0.1, tabular)) + 2 * pad for text, _, tabular in segments]
    total = sum(widths)
    base = height / 2 + size * 0.36
    label = ": ".join(text for text, _, _ in segments)
    style = ("<style>@font-face{font-family:'Manrope';font-style:normal;font-weight:500 800;"
             "src:url(data:font/woff2;base64,%s) format('woff2');}"
             ".n{font-variant-numeric:tabular-nums;font-feature-settings:'tnum' 1;}</style>"
             % MANROPE_WOFF2_B64)
    rects, texts, x = [], [], 0
    for (text, fill, tabular), w in zip(segments, widths):
        rects.append('<rect x="%d" width="%d" height="%d" fill="%s"/>' % (x, w, height, fill))
        texts.append(_text(x + pad, base, text, size, 700, PAPER, w - 2 * pad + 1, spacing=0.1, tabular=tabular))
        x += w
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="%s" role="img" aria-label="%s">\n<title>%s</title>\n<defs>%s'
            '<clipPath id="pill"><rect width="%d" height="%d" rx="%d"/></clipPath></defs>\n'
            '<g clip-path="url(#pill)">%s</g>\n%s\n</svg>\n') % (
        total, height, total, height, esc(FONT_STACK), esc(label), esc(label), style,
        total, height, height // 2, "".join(rects), "\n".join(texts))


# ----------------------------------------------------------------------------- preview

GEMMA_SIZE = re.compile(r"gemma[\w.:-]*?[-_:\s](e?\d+(?:\.\d+)?b)(?![a-z0-9])", re.I)
COUNTED_KINDS = ("gemma", "open-teacher")  # the model kinds the official card compares


def model_class(names, kind):
    """The comparison class of an attempt, as recognition.py names it: 'gemma-31b' and the like,
    'gemma' when the size is not stated, 'open' for open models, None for anything else."""
    if kind == "gemma":
        sizes = {m.group(1).lower() for m in (GEMMA_SIZE.search(n) for n in names if isinstance(n, str)) if m}
        return "gemma-" + sizes.pop() if len(sizes) == 1 else "gemma"
    return "open" if kind == "open-teacher" else None


def class_label(klass):
    """The model chip text for a class, as recognition.py writes it."""
    if klass and klass.startswith("gemma-"):
        return "Gemma " + klass[len("gemma-"):].upper()
    return {"gemma": "Gemma, size not stated", "open": "Open models"}.get(klass, "")


def _repeat_index(label):
    m = re.search(r"(\d+)\s*$", str(label or ""))
    return int(m.group(1)) if m else 0


def preview_stats(rows, contributor=None):
    """Stats for the instant preview card, from the contributor's own attempt records (the rows of
    attempts.jsonl in a pack.py build, each with "bucket" set to public or private).

    Own grades only, following the official card's rule where it can: attempts by Gemma or open
    models count; attempts on competition tasks and other private attempts count only with
    public_counts_ok; each task counts once per model class, with its first graded attempt
    (lowest repeat index). No field numbers, no rare fix, no hardest fix. The strip holds the
    contributor's own tasks outside the competition, fixed first."""
    c = contributor if isinstance(contributor, dict) else {}
    opted_in = c.get("public_counts_ok") is True
    shown = []
    for r in rows or ():
        if not isinstance(r, dict) or r.get("model_kind") not in COUNTED_KINDS:
            continue
        task = str(r.get("instance_id") or "").strip()
        comp = r.get("competition_task") is True
        if not task or not ((r.get("bucket") == "public" and not comp) or opted_in):
            continue
        models = r.get("models") if isinstance(r.get("models"), list) else []
        shown.append((model_class(models, r.get("model_kind")), task, comp, r))
    first = {}
    for klass, task, comp, r in shown:
        if not isinstance(r.get("resolved"), bool):
            continue  # not graded
        order = (_repeat_index(r.get("repeat")), str(r.get("run_id") or ""), str(r.get("attempt_id") or ""))
        if (klass, task) not in first or order < first[(klass, task)][0]:
            first[(klass, task)] = (order, r["resolved"], comp)
    fixed = {task for (_, task), (_, ok, comp) in first.items() if ok and not comp}
    comp_fixed = {task for (_, task), (_, ok, comp) in first.items() if ok and comp}
    own = sorted({task for _, task, comp, _ in shown if not comp})
    per_class = collections.Counter(klass for klass, _, _, _ in shown)
    primary = max(per_class, key=lambda k: (per_class[k], k)) if per_class else None
    return {"name": c.get("credit_name") or c.get("kaggle_username"), "team": c.get("team_name"),
            "model_class": class_label(primary), "attempts": len(shown), "tasks_fixed": len(fixed),
            "competition_fixed": len(comp_fixed) if opted_in else None,
            "strip": [(1.0, "fixed") if task in fixed else (0.0, "tried") for task in own],
            "preview": True}


def find_chrome():
    """Headless Chrome or Chromium for PNG copies, or None. CHROME_PATH wins when it is set; set
    it to a path that does not exist (for example "none") to skip the PNG copies."""
    env = os.environ.get("CHROME_PATH")
    if env is not None:
        return env if Path(env).is_file() else None
    local = os.environ.get("LOCALAPPDATA") or ""
    for path in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                 r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                 os.path.join(local, "Google", "Chrome", "Application", "chrome.exe") if local else "",
                 "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium"):
        if path and Path(path).is_file():
            return path
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


# Chrome draws contributed text, so every launch treats the page as hostile (recognition.py and
# pipeline.py draw through run_chrome too): a fresh profile that is deleted afterwards, every
# connection sent to a closed local port so that script and image fetches go nowhere, no
# extensions, sync or background traffic, the sandbox left on, and an environment built from
# scratch that holds no token. (Turning script off with --blink-settings also stops headless
# Chrome from writing the screenshot, so the escaping and the dead proxy carry that part.)
CHROME_FLAGS = ("--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                "--no-default-browser-check", "--disable-extensions", "--disable-sync",
                "--disable-background-networking", "--disable-component-update", "--disable-default-apps",
                "--disable-domain-reliability", "--no-pings",
                "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>")
# The only variables Chrome inherits. Home and temporary folders point into its throwaway folder.
CHROME_ENV_KEEP = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "PATH", "PATHEXT", "COMSPEC",
                   "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
                   "FONTCONFIG_FILE", "FONTCONFIG_PATH")
CHROME_ENV_HOME = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMPDIR", "TEMP", "TMP",
                   "XDG_CONFIG_HOME", "XDG_CACHE_HOME")
# A second fence: never pass a name like these, whatever the lists above say.
SECRET_ENV = re.compile(r"^(KAGGLE|HF_|HUGGING_?FACE|GITHUB|GH_)|(TOKEN|SECRET|PASSWORD|PASSWD|"
                        r"CREDENTIAL|_KEY|APIKEY|_AUTH|COOKIE|SESSION)", re.I)


def chrome_env(home):
    """A fresh environment for Chrome: only what it needs to start, nothing secret. home is the
    throwaway folder that serves as its home and temporary folder."""
    keep = set(CHROME_ENV_KEEP)
    env = {k: v for k, v in os.environ.items() if k.upper() in keep and not SECRET_ENV.search(k)}
    env.update({k: str(home) for k in CHROME_ENV_HOME})
    return env


def chrome_command(chrome, src, png, width, height, profile, scale=1, extra=()):
    """The command line for one locked-down headless Chrome screenshot."""
    return ([str(chrome)] + list(CHROME_FLAGS) +
            ["--user-data-dir=" + str(profile), "--force-device-scale-factor=%s" % scale,
             "--window-size=%d,%d" % (width, height)] + list(extra) +
            ["--screenshot=" + str(Path(png).resolve()), Path(src).resolve().as_uri()])


def run_chrome(chrome, src, png, width, height, scale=1, extra=()):
    """Draw src (an SVG or HTML file) into png with headless Chrome, locked down as described
    above. True when Chrome exited cleanly; callers check the PNG itself."""
    tmp = Path(tempfile.mkdtemp(prefix="cards-chrome-"))
    try:
        profile, home = tmp / "profile", tmp / "home"
        profile.mkdir()
        home.mkdir()
        cmd = chrome_command(chrome, src, png, width, height, profile, scale, extra)
        try:
            res = subprocess.run(cmd, env=chrome_env(home), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return res.returncode == 0
    finally:
        for _ in range(10):  # Chrome's helper processes may hold the profile for a moment
            shutil.rmtree(tmp, ignore_errors=True)
            if not tmp.exists():
                break
            time.sleep(0.3)


def render_png(chrome, src, png, width, height, scale=1):
    """Draw an SVG or HTML file at width x height (times scale) with headless Chrome. True when
    the PNG exists afterwards."""
    png = Path(png).resolve()
    return run_chrome(chrome, src, png, width, height, scale) and png.is_file()


# ----------------------------------------------------------------------------- resvg

# resvg (https://github.com/linebender/resvg) draws SVG with no script engine at all, so a hostile
# name has nothing to run. The curator's PNG copies use resvg only (recognition.py and pipeline.py,
# no Chrome fallback). The preview pack.py draws prefers resvg when one is given or on PATH and
# falls back to the locked-down Chrome above, since contributors may not have resvg.
# Nothing is loaded but the fonts: safe_svg() first removes every element and attribute that
# could load a file or a URL (image, feImage, script, foreignObject, any href that does not
# point inside the document, url() to anything but #id or data:, @import), then resvg reads the
# result from stdin with an empty resources folder and the same token-free environment as Chrome.
# resvg ignores @font-face, so the Manrope font files are passed by path; with Manrope present,
# system fonts stay off and the PNG is the same on every machine. The one exception: text with
# letters Manrope lacks (Chinese, Japanese and the like) gets the system fonts as a fallback,
# since resvg would draw boxes otherwise. resvg also ignores font-feature-settings, so figures
# meant to be tabular come out proportional (a little narrower than measured, never wider).
RESVG_VERSION = "0.50.0"  # docs/operations.md records its URL and SHA-256
RESVG_ENV = "GEMMA_RESVG"
FONTS_ENV = "GEMMA_FONTS"
FONT_SUFFIXES = (".ttf", ".otf", ".ttc")
_SVG_NS = "http://www.w3.org/2000/svg"
_LOADERS = ("image", "feImage", "script", "foreignObject")  # removed with everything inside them
_URL = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.I | re.S)


def default_resvg():
    """Where the curator installs resvg (docs/operations.md)."""
    return Path.home() / ".local" / "resvg" / RESVG_VERSION / ("resvg.exe" if os.name == "nt" else "resvg")


def find_resvg(path=None, search_path=False):
    """resvg, or None. path wins, then GEMMA_RESVG; either one names the only file tried (a path
    that does not exist, such as "none", means no resvg). Without both: the installed default,
    and with search_path also resvg on PATH."""
    given = path or os.environ.get(RESVG_ENV)
    if given:
        return str(given) if Path(given).is_file() else None
    if default_resvg().is_file():
        return str(default_resvg())
    return shutil.which("resvg") if search_path else None


def default_fonts():
    """The folder that holds manrope.ttf on the curator's PC (Visual Future's site fonts)."""
    return Path.home() / "CodingProjects" / "Visual Future" / "website" / "public" / "fonts"


def fonts_folder(folder=None):
    return Path(folder or os.environ.get(FONTS_ENV) or default_fonts())


def font_files(folder=None):
    """The font files resvg may load: every .ttf, .otf and .ttc directly in folder (default
    GEMMA_FONTS, else default_fonts()). Empty unless a Manrope file is among them."""
    try:
        files = sorted(p for p in fonts_folder(folder).iterdir()
                       if p.is_file() and p.suffix.lower() in FONT_SUFFIXES)
    except OSError:
        return []
    return files if any(p.name.lower().startswith("manrope") for p in files) else []


def resvg_problem(resvg=None, fonts=None):
    """Why the curator's PNG copies cannot be drawn, or None when resvg and Manrope are there."""
    if not find_resvg(resvg):
        where = resvg or os.environ.get(RESVG_ENV) or default_resvg()
        return "resvg not found at %s (set %s; docs/operations.md)" % (where, RESVG_ENV)
    if not (font_files() if fonts is None else fonts):
        return "no Manrope font file in %s (set %s)" % (fonts_folder(), FONTS_ENV)
    return None


def _local(link):
    link = link.strip()
    return link.startswith("#") or link.lower().startswith("data:")


def _css_ok(text):
    """CSS that loads nothing: no @import, and url() only to #id or data:."""
    return "@import" not in text.lower() and all(_local(m.group(2)) for m in _URL.finditer(text))


def _clean_tree(text):
    """The parsed SVG with every loader removed (see safe_svg), or None."""
    if re.search(r"<!(DOCTYPE|ENTITY)", text, re.I):
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    if root.tag != "{%s}svg" % _SVG_NS:
        return None
    for parent in list(root.iter()):
        for child in list(parent):
            if isinstance(child.tag, str) and child.tag.rsplit("}", 1)[-1] in _LOADERS:
                parent.remove(child)
    for el in root.iter():
        for name, value in list(el.attrib.items()):
            local = name.rsplit("}", 1)[-1].lower()
            if (local.startswith("on") or (local == "href" and not value.strip().startswith("#"))
                    or ("url(" in value.lower() and not _css_ok(value)) or (local == "style" and not _css_ok(value))):
                del el.attrib[name]
        if el.tag == "{%s}style" % _SVG_NS and not _css_ok("".join(el.itertext())):
            el.clear()
    return root


def safe_svg(text):
    """The SVG as bytes with everything that could load a file or a URL removed, or None when it
    is not a plain SVG document (a DOCTYPE or entity, bad XML, another root). Keeps internal
    references (#id), data: URLs inside CSS, text and shapes. Drops on* attributes as well.
    Elements come out as ns0:svg and so on; resvg reads namespaces, not prefixes."""
    root = _clean_tree(text)
    return None if root is None else ET.tostring(root, encoding="utf-8")


def beyond_manrope(root):
    """True when drawn text holds a character outside the Manrope set this file measures (for
    example Chinese or Japanese). Without a fallback font resvg draws such letters as boxes."""
    known = _WIDTHS[500]
    for el in root.iter():
        if isinstance(el.tag, str) and el.tag.rsplit("}", 1)[-1] == "text":
            if any(ch not in known and not ch.isspace() for ch in "".join(el.itertext())):
                return True
    return False


def resvg_command(resvg, out, resources, fonts, scale=1, system_fonts=False):
    """The command line for one resvg drawing. The SVG comes on stdin. With fonts (Manrope among
    them) those files are loaded, Manrope named first, and system fonts only when system_fonts is
    true; without fonts, resvg uses the system fonts."""
    cmd = [str(resvg), "--quiet", "--resources-dir", str(resources)]
    if fonts:
        cmd += ["--font-family", "Manrope", "--sans-serif-family", "Manrope"]
        if not system_fonts:
            cmd.append("--skip-system-fonts")
        for f in fonts:
            cmd += ["--use-font-file", str(f)]
    if scale != 1:
        cmd += ["--zoom", str(scale)]
    return cmd + ["-", str(Path(out).resolve())]


def run_resvg(resvg, src, png, scale=1, fonts=None, system_fonts=False):
    """Draw the SVG file src into png with resvg, after safe_svg(). fonts: the font files (default
    font_files()). With Manrope, system fonts load only as a fallback for text Manrope cannot draw
    (beyond_manrope), so every Latin card is the same on every machine. Without Manrope it draws
    only when system_fonts is true (the contributor's preview); the curator's copies never do.
    True when resvg exited cleanly; no PNG is left behind otherwise."""
    fonts = font_files() if fonts is None else list(fonts)
    png = Path(png).resolve()
    root = _clean_tree(Path(src).read_text(encoding="utf-8"))
    if not resvg or root is None or not (fonts or system_fonts):
        return False
    fallback = bool(fonts) and beyond_manrope(root)
    data = ET.tostring(root, encoding="utf-8")
    tmp = Path(tempfile.mkdtemp(prefix="cards-resvg-"))
    try:
        resources, home = tmp / "empty", tmp / "home"
        resources.mkdir()
        home.mkdir()
        try:
            res = subprocess.run(resvg_command(resvg, png, resources, fonts, scale, fallback), input=data,
                                 env=chrome_env(home), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 timeout=120)
            ok = res.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        if not ok and png.exists():
            png.unlink()
        return ok
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def write_preview(folder, rows, contributor=None, png=True, resvg=None):
    """Write the preview card in all three styles (card-tiles.svg, card-night.svg, card-hero.svg)
    into folder, plus PNG copies when png is true: with resvg when one is given (resvg or
    GEMMA_RESVG), installed or on PATH, else with headless Chrome when it is found. Returns the paths."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    stats = preview_stats(rows, contributor)
    made = []
    for style in STYLES:
        path = folder / ("card-%s.svg" % style)
        path.write_text(render_card(stats, style), encoding="utf-8", newline="\n")
        made.append(path)
    found = find_resvg(resvg, search_path=True) if png else None
    chrome = find_chrome() if png and not found else None
    for path in list(made) if (found or chrome) else ():
        out = path.with_suffix(".png")
        if found:
            ok = run_resvg(found, path, out, system_fonts=True) and out.is_file()
        else:
            ok = render_png(chrome, path, out, W, H)
        if ok:
            made.append(out)
    return made


# ----------------------------------------------------------------------------- samples

def _sample_strip(seed, fixed, rare, tried, hardest_n=None, n=300):
    """A made-up field of n tasks with the given counts of the contributor's states."""
    rng = random.Random(seed)
    shares = sorted((max(0.004, (1 - i / (n - 1)) ** 1.8 * 0.92 + rng.uniform(-0.02, 0.02))
                     for i in range(n)), reverse=True)
    if hardest_n:
        shares[-7] = 1.0 / hardest_n
    states = ["untried"] * n
    low = [i for i, s in enumerate(shares) if s <= 0.1]
    high = [i for i, s in enumerate(shares) if s > 0.1]
    picks = sorted(low, key=lambda i: (shares[i] != (1.0 / hardest_n if hardest_n else -1), rng.random()))
    for i in picks[:rare]:
        states[i] = "rare"
    weighted = sorted(high, key=lambda i: rng.random() ** (1 / max(shares[i], 0.01)), reverse=True)
    for i in weighted[:fixed]:
        states[i] = "fixed"
    rest = [i for i in range(n) if states[i] == "untried"]
    rest.sort(key=lambda i: rng.random() ** (1 / max(shares[i], 0.02)), reverse=True)
    for i in rest[:tried]:
        states[i] = "tried"
    return [(round(s, 4), st) for s, st in zip(shares, states)]


def sample_stats(who):
    """The made-up contributors used for the pictures in docs/cards."""
    if who == "strong":
        return {"name": "Ada Example", "team": "Example Agents", "model_class": "Gemma 4 31B",
                "attempts": 1284, "tasks_fixed": 159, "competition_fixed": 19, "rare_fixes": 6,
                "hardest_fix_n": 41, "strip": _sample_strip(11, 153, 6, 112, 41),
                "dataset_attempts": 5677, "dataset_contributors": 40}
    if who == "modest":
        return {"name": "Bo Modest", "team": "The Very Long Team Name Of Several Words",
                "model_class": "Gemma 4 E4B", "attempts": 40, "tasks_fixed": 3,
                "strip": _sample_strip(23, 3, 0, 31),
                "dataset_attempts": 5677, "dataset_contributors": 40}
    raise KeyError(who)


def collage_examples():
    """The made-up contributors of the forum image: (style, stats, caption) for a strong one with
    the founding tag, another strong one and a modest one. No dataset totals: they would be invented."""
    return [
        ("hero", {"name": "Ada Example", "team": "Example Agents", "model_class": "Gemma 31B",
                  "attempts": 1284, "tasks_fixed": 159, "competition_fixed": 19, "rare_fixes": 6,
                  "hardest_fix_n": 41, "strip": _sample_strip(11, 153, 6, 112, 41), "founding": True},
         "Hero style, with the founding contributor tag"),
        ("tiles", {"name": "Kai Sample", "team": "Night Shift Lab", "model_class": "Gemma 31B",
                   "attempts": 2210, "tasks_fixed": 204, "rare_fixes": 4, "hardest_fix_n": 27,
                   "tasks_built": 340, "strip": _sample_strip(5, 200, 4, 70, 27)},
         "Tiles style"),
        ("night", {"name": "Noor Demo", "team": "Weekend Project", "model_class": "Gemma E4B",
                   "attempts": 64, "tasks_fixed": 3, "competition_fixed": 9,
                   "strip": _sample_strip(23, 3, 0, 31)},
         "Night style, for a small run"),
    ]


COLLAGE_W = 2400


def collage_html(cards):
    """One page with a large card on top and two smaller ones below, on paper. cards: a list of
    (svg file name, caption), the large card first. Returns (html, height)."""
    pad, gap = 96, 56
    big_w = COLLAGE_W - 2 * pad
    big_h = round(big_w * H / W)
    small_w = (big_w - gap) // 2
    small_h = round(small_w * H / W)
    top = pad + 150
    cap_h = 64
    small_top = top + big_h + cap_h + gap
    height = small_top + small_h + cap_h + pad - 16
    boxes = [(pad, top, big_w, big_h)] + [(pad + i * (small_w + gap), small_top, small_w, small_h) for i in (0, 1)]
    parts = []
    for (src, caption), (x, y, w, h) in zip(cards, boxes):
        parts.append('<img src="%s" style="left:%dpx;top:%dpx;width:%dpx;height:%dpx">' % (esc(src), x, y, w, h))
        parts.append('<div class="cap" style="left:%dpx;top:%dpx;width:%dpx">%s</div>' % (
            x + 4, y + h + 22, w, esc(caption.upper())))
    page = """<!doctype html><html><head><meta charset="utf-8"><style>
@font-face{font-family:'Manrope';font-weight:500 800;src:url(data:font/woff2;base64,%s) format('woff2');}
html,body{margin:0;width:%dpx;height:%dpx;background:%s;overflow:hidden;font-family:%s;}
img{position:absolute;display:block;border-radius:28px;box-sizing:border-box;border:2px solid %s;}
.cap{position:absolute;font-size:26px;font-weight:700;letter-spacing:3px;color:%s;}
.kick{position:absolute;left:%dpx;top:%dpx;font-size:30px;font-weight:700;letter-spacing:4.5px;color:%s;}
.kick b{display:inline-block;width:44px;height:14px;border-radius:7px;background:%s;margin-right:20px;
vertical-align:3px;}
.line{position:absolute;left:%dpx;top:%dpx;font-size:54px;font-weight:800;letter-spacing:-0.5px;color:%s;}
</style></head><body>
<div class="kick"><b></b>EXAMPLE CARDS FOR MADE-UP CONTRIBUTORS</div>
<div class="line">Every contributor gets a share card in three styles.</div>
%s
</body></html>
""" % (MANROPE_WOFF2_B64, COLLAGE_W, height, PAPER, FONT_STACK, mix(PAPER, INK, 0.12), mix(INK, PAPER, 0.42),
       pad, pad - 6, ACCENT, ACCENT, pad, pad + 44, INK, "\n".join(parts))
    return page, height


def write_collage(png, work=None):
    """Write the forum image to png: three made-up example cards on one page. The SVGs and the
    page go to work (default: a temporary folder). True when the PNG was drawn."""
    chrome = find_chrome()
    if not chrome:
        print("headless Chrome not found (set CHROME_PATH)")
        return False
    tmp = None if work else tempfile.mkdtemp(prefix="cards-collage-")
    folder = Path(work or tmp)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        cards = []
        for style, stats, caption in collage_examples():
            name = "example-%s.svg" % style
            (folder / name).write_text(render_card(stats, style), encoding="utf-8", newline="\n")
            cards.append((name, caption))
        page, height = collage_html(cards)
        (folder / "collage.html").write_text(page, encoding="utf-8", newline="\n")
        Path(png).parent.mkdir(parents=True, exist_ok=True)
        return render_png(chrome, folder / "collage.html", png, COLLAGE_W, height)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 2 and argv[0] == "--collage":
        ok = write_collage(Path(argv[1]))
        print(("Wrote " if ok else "Could not write ") + argv[1])
        return 0 if ok else 1
    if len(argv) != 1:
        print("\n".join(line.strip() for line in __doc__.strip().splitlines()[-2:]))
        return 2
    out = Path(argv[0])
    out.mkdir(parents=True, exist_ok=True)
    for style in STYLES:
        for who in ("strong", "modest"):
            path = out / ("%s-%s.svg" % (style, who))
            path.write_text(render_card(sample_stats(who), style), encoding="utf-8", newline="\n")
    (out / "badge.svg").write_text(render_badge(sample_stats("strong")), encoding="utf-8", newline="\n")
    print("Wrote %d cards and a badge to %s" % (len(STYLES) * 2, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
