"""Tests for cards.py: well-formed SVG, no zero tiles, text that fits, no e-mail addresses.

Made-up contributors only. Run: python -m unittest tests.test_cards
"""
import os
import re
import sys
import tempfile
import unicodedata
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cards  # noqa: E402

SVG = "{http://www.w3.org/2000/svg}"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
OPTIONAL = ("competition_fixed", "rare_fixes", "hardest_fix_n", "tasks_built")


def plain_em(ch):
    """A simple per-letter width estimate in em, written independently of cards.py."""
    if ch == " ":
        return 0.25
    if ch in "iljtfr.,:;!|'`":
        return 0.36
    if ch in "mwMW@%":
        return 0.95
    if ch.isascii() and ch.isupper():
        return 0.72
    if ch.isascii() and ch.isdigit():
        return 0.63
    if ch.isascii() and ch.islower():
        return 0.58
    if unicodedata.combining(ch):
        return 0.0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 1.0
    return 0.66


def estimate(el, size=16.0, spacing=0.0):
    """Width of a text element, tspans included, from font-size and letter-spacing attributes."""
    size = float(el.get("font-size", size))
    spacing = float(el.get("letter-spacing", spacing))

    def run(text):
        return sum(plain_em(c) for c in text) * size + spacing * len(text)

    total = run(el.text or "")
    for child in el:
        total += estimate(child, size, spacing) + run(child.tail or "")
    return total


def visible_text(el):
    return "".join(el.itertext())


def parse(svg):
    return ET.fromstring(svg)


def long_stats():
    stats = dict(cards.sample_stats("strong"))
    stats.update(name="Maximiliana Alessandra Wolfeschlegelsteinhausen-Bergerdorff Montgomery",
                 team="The Extraordinarily Long Team Name That Keeps Going Well Past Any Reasonable Width",
                 model_class="Gemma 4 31B with an adapter trained on many teacher rows and notes",
                 tasks_built=2000)
    return stats


def unbroken_stats():
    stats = dict(cards.sample_stats("modest"))
    stats.update(name="Supercalifragilisticexpialidociousandthensomemorelettersuntilitoverflows",
                 team="Averyveryverylongteamnamewithoutanyspacesatallthatkeepsgoingonandonandonandon")
    return stats


def preview_rows():
    """Attempt records as a pack.py build writes them, with the bucket each came from."""
    rows = []
    for i in range(24):
        rows.append({"instance_id": f"own_{i}", "model_kind": "gemma", "models": ["gemma-4-31b-it"],
                     "resolved": i % 4 == 0, "bucket": "public", "repeat": "r1", "attempt_id": f"a{i}",
                     "competition_task": False})
    return rows


def all_cases():
    cases = {"strong": cards.sample_stats("strong"), "modest": cards.sample_stats("modest"),
             "long": long_stats(), "unbroken": unbroken_stats(),
             "wide": dict(cards.sample_stats("modest"), name="WWWWWWWWWWWWWWWWWWWWWWWW MMMMMMMMMMMMMMMMMMMM",
                          team="\u5c71\u7530\u592a\u90ce\u306e\u7814\u7a76\u30c1\u30fc\u30e0" * 6),
             "empty": {"name": "", "attempts": 0, "tasks_fixed": 0},
             "founding": dict(cards.sample_stats("strong"), founding=True),
             "founding long": dict(long_stats(), founding=True),
             "founding modest": dict(cards.sample_stats("modest"), founding=True, model_class=""),
             "preview": cards.preview_stats(preview_rows(), {"credit_name": "Ada Example", "team_name": "Agents"}),
             "preview long": dict(long_stats(), preview=True),
             "preview empty": cards.preview_stats([], {"kaggle_username": "someone"})}
    return cases


class Wellformed(unittest.TestCase):
    def test_every_card_parses_and_has_the_right_size(self):
        for who, stats in all_cases().items():
            for style in cards.STYLES:
                with self.subTest(who=who, style=style):
                    root = parse(cards.render_card(stats, style))
                    self.assertEqual(root.tag, SVG + "svg")
                    self.assertEqual((root.get("width"), root.get("height")), ("1200", "630"))
                    self.assertIn("@font-face", cards.render_card(stats, style))

    def test_badge_parses(self):
        for stats in (cards.sample_stats("strong"), {"name": "x"}, {"attempts": 3}):
            root = parse(cards.render_badge(stats))
            self.assertEqual(root.tag, SVG + "svg")
            self.assertNotIn(">0 ", cards.render_badge(stats))

    def test_markup_in_names_is_escaped(self):
        stats = dict(cards.sample_stats("strong"), name="<script>alert(1)</script> & \"Bo\" 'Ada'",
                     team="]]> <!-- & -->", model_class="<b>Gemma</b>")
        for style in cards.STYLES:
            svg = cards.render_card(stats, style)
            root = parse(svg)
            self.assertNotIn("<script>", svg)
            self.assertEqual(root.findall(".//" + SVG + "script"), [])
            names = [visible_text(t) for t in root.iter(SVG + "text") if t.get("data-role") == "name"]
            self.assertTrue(any("<script>" in n for n in names), names)

    def test_control_characters_are_removed(self):
        stats = dict(cards.sample_stats("modest"), name="Bo\x00\x07 Mod\u202eest\x1b")
        for style in cards.STYLES:
            parse(cards.render_card(stats, style))

    def test_unknown_style_is_refused(self):
        with self.assertRaises(ValueError):
            cards.render_card(cards.sample_stats("strong"), "glossy")

    def test_no_dashes_in_output(self):
        for style in cards.STYLES:
            svg = cards.render_card(cards.sample_stats("strong"), style)
            self.assertNotIn("\u2013", svg)
            self.assertNotIn("\u2014", svg)


class ZeroAndMissingStats(unittest.TestCase):
    def tiles(self, root):
        return [g.get("data-stat") for g in root.iter(SVG + "g")
                if "tile" in (g.get("class") or "").split()]

    def test_zero_or_missing_stats_never_appear_as_tiles(self):
        base = cards.sample_stats("strong")
        variants = []
        for key in OPTIONAL + ("attempts", "tasks_fixed"):
            for empty in (0, None, "missing", -3, float("nan"), "", False):
                stats = dict(base)
                if empty == "missing":
                    stats.pop(key, None)
                else:
                    stats[key] = empty
                variants.append((key, empty, stats))
        for key, empty, stats in variants:
            for style in cards.STYLES:
                with self.subTest(key=key, empty=empty, style=style):
                    root = parse(cards.render_card(stats, style))
                    self.assertNotIn(key, self.tiles(root))

    def test_no_tile_shows_a_zero(self):
        stats = {"name": "Zed", "model_class": "Gemma 4 E2B", "attempts": 0, "tasks_fixed": 0,
                 "competition_fixed": 0, "rare_fixes": 0, "hardest_fix_n": 0, "tasks_built": 0,
                 "strip": [], "dataset_attempts": 0, "dataset_contributors": 0}
        for who, s in (("zeros", stats), ("modest", cards.sample_stats("modest"))):
            for style in cards.STYLES:
                with self.subTest(who=who, style=style):
                    root = parse(cards.render_card(s, style))
                    for t in root.iter(SVG + "text"):
                        if t.get("data-role") in ("value", "dataset"):
                            numbers = re.findall(r"\d[\d,]*", visible_text(t))
                            self.assertNotIn("0", numbers, visible_text(t))
                    if who == "zeros":
                        self.assertEqual([x for x in self.tiles(root) if x != "none"], [])

    def test_present_stats_all_appear(self):
        root = parse(cards.render_card(cards.sample_stats("strong"), "tiles"))
        self.assertEqual(set(self.tiles(root)),
                         {"tasks_fixed", "attempts", "competition_fixed", "rare_fixes", "hardest_fix_n"})
        root = parse(cards.render_card(cards.sample_stats("strong"), "hero"))
        self.assertEqual(self.tiles(root)[0], "hardest_fix_n")
        self.assertIn("rare_fixes", self.tiles(root))

    def test_competition_count_above_129_is_dropped(self):
        stats = dict(cards.sample_stats("strong"), competition_fixed=130)
        root = parse(cards.render_card(stats, "tiles"))
        self.assertNotIn("competition_fixed", self.tiles(root))

    def test_tiles_reflow_without_gaps(self):
        """Every row of side tiles reaches the right margin and every column reaches the bottom."""
        base = cards.sample_stats("strong")
        for drop in ((), ("competition_fixed",), ("competition_fixed", "rare_fixes"),
                     ("competition_fixed", "rare_fixes", "hardest_fix_n"), OPTIONAL + ("attempts",)):
            stats = {k: v for k, v in base.items() if k not in drop}
            for style in ("tiles", "night"):
                with self.subTest(drop=drop, style=style):
                    root = parse(cards.render_card(stats, style))
                    rects = []
                    for g in root.iter(SVG + "g"):
                        if "tile" in (g.get("class") or "").split():
                            r = g.find(SVG + "rect")
                            rects.append(tuple(float(r.get(a)) for a in ("x", "y", "width", "height")))
                    bottom = max(y + h for x, y, w, h in rects)
                    right = max(x + w for x, y, w, h in rects)
                    for x, y, w, h in rects:
                        same_row = [r for r in rects if abs(r[1] - y) < 1]
                        self.assertAlmostEqual(max(r[0] + r[2] for r in same_row), right, delta=1.5)
                        below = [r for r in rects if r[1] >= y - 1 and r[0] < x + w - 1 and r[0] + r[2] > x + 1]
                        self.assertAlmostEqual(max(r[1] + r[3] for r in below), bottom, delta=1.5)

    def test_strip_has_one_dot_per_task(self):
        stats = cards.sample_stats("strong")
        for style in cards.STYLES:
            root = parse(cards.render_card(stats, style))
            strips = [g for g in root.iter(SVG + "g") if g.get("class") == "strip"]
            self.assertEqual([int(g.get("data-tasks")) for g in strips], [len(stats["strip"])])


class TextFits(unittest.TestCase):
    def test_every_text_fits_its_box(self):
        for who, stats in all_cases().items():
            for style in cards.STYLES:
                svg = cards.render_card(stats, style)
                for t in parse(svg).iter(SVG + "text"):
                    with self.subTest(who=who, style=style, text=visible_text(t)[:40]):
                        self.assertIsNotNone(t.get("data-fit"), "every text names its box")
                        width = estimate(t)
                        self.assertLessEqual(width, float(t.get("data-fit")) + 0.5)
                        x = float(t.get("x"))
                        if t.get("text-anchor") == "end":
                            self.assertGreaterEqual(x - width, 40)
                        else:
                            self.assertLessEqual(x + width, 1160)

    def test_long_names_shrink_then_wrap(self):
        short = parse(cards.render_card(cards.sample_stats("strong"), "tiles"))
        long_ = parse(cards.render_card(long_stats(), "tiles"))

        def name_lines(root):
            return [t for t in root.iter(SVG + "text") if t.get("data-role") == "name"]

        self.assertEqual(len(name_lines(short)), 1)
        self.assertEqual(len(name_lines(long_)), 2)
        self.assertLess(float(name_lines(long_)[0].get("font-size")),
                        float(name_lines(short)[0].get("font-size")))
        self.assertIn("Wolfeschlegelsteinhausen", "".join(visible_text(t) for t in name_lines(long_)))

    def test_badge_text_fits(self):
        root = parse(cards.render_badge(cards.sample_stats("strong")))
        for t in root.iter(SVG + "text"):
            self.assertLessEqual(estimate(t), float(t.get("data-fit")) + 0.5)


class Privacy(unittest.TestCase):
    def test_no_email_like_strings(self):
        mail = "ada.example" + "@" + "example.org"
        stats = dict(cards.sample_stats("strong"), name="Ada " + mail, team="Team <" + mail + ">",
                     model_class="Gemma 4 31B " + mail)
        for who, s in (("with mail", stats), ("plain", cards.sample_stats("modest"))):
            for style in cards.STYLES:
                with self.subTest(who=who, style=style):
                    self.assertIsNone(EMAIL.search(cards.render_card(s, style)))
            self.assertIsNone(EMAIL.search(cards.render_badge(s)))

    def test_no_ranking_words(self):
        for who, stats in all_cases().items():
            for style in cards.STYLES:
                root = parse(cards.render_card(stats, style))
                words = " ".join(visible_text(t) for t in root.iter(SVG + "text")).lower()
                for word in ("rank", "top ", "best", "place", "#", "percentile", "leader"):
                    self.assertNotIn(word, words)


def said(root):
    return " ".join(visible_text(t) for t in root.iter(SVG + "text"))


def tags(root):
    return {g.get("data-tag"): " ".join(visible_text(g).split()) for g in root.iter(SVG + "g")
            if g.get("class") == "tag"}


class Founding(unittest.TestCase):
    def test_tag_on_every_style_and_the_badge(self):
        for who in ("strong", "modest"):
            stats = dict(cards.sample_stats(who), founding=True)
            for style in cards.STYLES:
                with self.subTest(who=who, style=style):
                    root = parse(cards.render_card(stats, style))
                    self.assertEqual(tags(root), {"founding": "FOUNDING CONTRIBUTOR"})
                    self.assertIn("Founding contributor.", root.find(SVG + "desc").text)
            badge = parse(cards.render_badge(stats))
            self.assertIn("Founding contributor", said(badge))
            self.assertEqual(len(badge.findall(f"./{SVG}g/{SVG}rect")), 3)
            for t in badge.iter(SVG + "text"):
                self.assertLessEqual(estimate(t), float(t.get("data-fit")) + 0.5)

    def test_no_tag_without_founding(self):
        for style in cards.STYLES:
            root = parse(cards.render_card(cards.sample_stats("strong"), style))
            self.assertEqual(tags(root), {})
            self.assertNotIn("FOUNDING", said(root))
        badge = parse(cards.render_badge(cards.sample_stats("strong")))
        self.assertEqual(len(badge.findall(f"./{SVG}g/{SVG}rect")), 2)

    def test_tag_is_drawn_in_the_card_palette(self):
        for style, colour in (("tiles", cards.LIGHT), ("night", cards.DARK), ("hero", cards.LIGHT)):
            svg = cards.render_card(dict(cards.sample_stats("strong"), founding=True), style)
            g = next(g for g in parse(svg).iter(SVG + "g") if g.get("data-tag") == "founding")
            rect = g.find(SVG + "rect")
            self.assertEqual((rect.get("fill"), rect.get("stroke")), (colour["acc_tile"], colour["acc_line"]))
            for bad in ("<image", "<linearGradient", "<radialGradient", "<filter"):
                self.assertNotIn(bad, svg)


class Preview(unittest.TestCase):
    def test_label_on_every_style_and_no_field_numbers(self):
        stats = dict(cards.sample_stats("strong"), preview=True, founding=True)  # field numbers given anyway
        for style in cards.STYLES:
            with self.subTest(style=style):
                root = parse(cards.render_card(stats, style))
                self.assertEqual(tags(root), {"preview": cards.PREVIEW.upper()})
                self.assertEqual(cards.PREVIEW, "Preview: before official regrading")
                self.assertTrue(root.find(SVG + "desc").text.startswith(cards.PREVIEW))
                text = said(root)
                for gone in ("RARE FIX", "rare fix", "TOUGH", "1 in", "contributors", "THE DATASET",
                             "most fixed", "MOST FIXED", "FOUNDING", "Not tried"):
                    self.assertNotIn(gone, text)
                strip = [g for g in root.iter(SVG + "g") if g.get("class") == "strip"]
                self.assertEqual(int(strip[0].get("data-tasks")), sum(1 for _, s in stats["strip"] if s != "untried"))

    def test_preview_stats_follow_the_official_rule_on_own_grades(self):
        rows = [
            {"instance_id": "a", "model_kind": "gemma", "models": ["gemma-4-31b-it"], "resolved": False,
             "repeat": "r1", "bucket": "public"},
            {"instance_id": "a", "model_kind": "gemma", "models": ["gemma-4-31b-it"], "resolved": True,
             "repeat": "r2", "bucket": "public"},   # a later repeat does not beat the first graded one
            {"instance_id": "b", "model_kind": "gemma", "models": ["gemma-4-31b-it"], "resolved": None,
             "repeat": "r1", "bucket": "public"},   # not graded
            {"instance_id": "b", "model_kind": "gemma", "models": ["gemma-4-31b-it"], "resolved": True,
             "repeat": "r2", "bucket": "public"},
            {"instance_id": "c", "model_kind": "restricted-teacher", "models": ["x"], "resolved": True,
             "bucket": "private"},                  # left out of every comparison
            {"instance_id": "d", "model_kind": "unknown", "models": [], "resolved": True, "bucket": "private"},
            {"instance_id": "comp", "model_kind": "gemma", "models": ["gemma-4-31b-it"], "resolved": True,
             "bucket": "private", "competition_task": True},
            {"instance_id": "e", "model_kind": "gemma", "models": ["gemma-4-31b-it"], "resolved": True,
             "bucket": "private"},                  # private for another reason: counts only with the opt-in
        ]
        quiet = cards.preview_stats(rows, {"credit_name": "Bo", "public_counts_ok": False})
        self.assertEqual((quiet["attempts"], quiet["tasks_fixed"], quiet["competition_fixed"]), (4, 1, None))
        self.assertEqual(quiet["model_class"], "Gemma 31B")
        self.assertEqual(sorted(quiet["strip"]), [(0.0, "tried"), (1.0, "fixed")])
        self.assertTrue(quiet["preview"])
        for key in ("rare_fixes", "hardest_fix_n", "dataset_attempts", "dataset_contributors", "founding"):
            self.assertNotIn(key, quiet)
        opted = cards.preview_stats(rows, {"credit_name": "Bo", "public_counts_ok": True})
        self.assertEqual((opted["attempts"], opted["tasks_fixed"], opted["competition_fixed"]), (6, 2, 1))
        self.assertEqual(len(opted["strip"]), 3)  # never a dot for a competition task
        self.assertEqual(cards.preview_stats(rows, None)["name"], None)

    def test_lonely_side_tile_gets_the_note_and_reflows(self):
        stats = cards.preview_stats(preview_rows(), {"credit_name": "Ada"})
        for style in ("tiles", "night"):
            root = parse(cards.render_card(stats, style))
            keys = [g.get("data-stat") for g in root.iter(SVG + "g") if "tile" in (g.get("class") or "").split()]
            self.assertEqual(keys, ["tasks_fixed", "attempts", "note"])
            self.assertIn("rare fixes", said(root))
        root = parse(cards.render_card(dict(stats, competition_fixed=3), "tiles"))
        self.assertNotIn("note", [g.get("data-stat") for g in root.iter(SVG + "g")])

    def test_write_preview_files(self):
        saved = {k: os.environ.get(k) for k in ("CHROME_PATH", "GEMMA_RESVG")}
        os.environ["CHROME_PATH"] = "none"
        os.environ["GEMMA_RESVG"] = "none"
        try:
            with tempfile.TemporaryDirectory() as d:
                made = cards.write_preview(Path(d) / "preview", preview_rows(), {"credit_name": "Ada"})
                self.assertEqual(sorted(p.name for p in made), ["card-hero.svg", "card-night.svg", "card-tiles.svg"])
                for p in made:
                    self.assertIn(cards.PREVIEW.upper(), said(parse(p.read_text(encoding="utf-8"))))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    @unittest.skipUnless(os.environ.get("CHROME_PATH") is None and os.environ.get("GEMMA_RESVG") is None
                         and (cards.find_resvg(search_path=True) or cards.find_chrome()),
                         "neither resvg nor headless Chrome available")
    def test_write_preview_png(self):
        with tempfile.TemporaryDirectory() as d:
            made = cards.write_preview(Path(d), preview_rows(), {"credit_name": "Ada"})
            pngs = [p for p in made if p.suffix == ".png"]
            self.assertEqual(len(pngs), 3)
            head = pngs[0].read_bytes()[:24]
            self.assertEqual((int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")), (1200, 630))


class Collage(unittest.TestCase):
    def test_examples_and_page(self):
        examples = cards.collage_examples()
        self.assertEqual([s for s, _, _ in examples], ["hero", "tiles", "night"])
        self.assertTrue(examples[0][1]["founding"])
        self.assertLess(examples[2][1]["tasks_fixed"], 10)  # a modest run gets a good card too
        for _, stats, _ in examples:
            self.assertNotIn("dataset_attempts", stats)  # no invented dataset totals
        page, height = cards.collage_html([("a.svg", "One"), ("b.svg", "Two"), ("c.svg", "Three")])
        self.assertIn("width:2400px", page)
        self.assertIn("MADE-UP CONTRIBUTORS", page)
        self.assertGreater(height, 1500)
        markup = page.replace(cards.MANROPE_WOFF2_B64, "").lower()
        for bad in ("gradient", "shadow", chr(0x2014), chr(0x2013)):
            self.assertNotIn(bad, markup)


if __name__ == "__main__":
    unittest.main()
