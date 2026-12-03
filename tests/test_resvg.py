"""Tests for the curator's PNG copies drawn with resvg (cards.run_resvg).

resvg has no script engine, so a hostile name has nothing to run. These tests check that the
curator's PNG writers (recognition.render_png, recognition.write_pngs, pipeline.py) use resvg
and nothing else, fail closed without resvg or the Manrope font, and that an SVG with external
images, @import or on-event attributes draws without loading anything but the fonts.

Most tests use a stand-in that records the resvg call. The tests that start the real resvg skip
when it or the Manrope font file is missing (on Linux, usually). Made-up names only.
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cards  # noqa: E402
import pipeline  # noqa: E402
import recognition as R  # noqa: E402
from test_recognition import make_store  # noqa: E402

TOKEN_NAME = re.compile(r"^(KAGGLE_|HF_|HUGGING_?FACE|GITHUB|GH_)|(_TOKEN|_KEY|_SECRET)$", re.I)
HOSTILE_NAME = 'Ada" onload="new Image().src=\'http://127.0.0.1:9/x\'"'


def png_header(width, height):
    return b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big")


class EnvMixin:
    """Saves and restores the variables a test changes."""
    VARS = ("GEMMA_RESVG", "GEMMA_FONTS", "CHROME_PATH", "KAGGLE_API_TOKEN", "HF_TOKEN", "GITHUB_TOKEN")

    def save_env(self):
        self.saved_env = {k: os.environ.get(k) for k in self.VARS}

    def restore_env(self):
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class StandInTest(EnvMixin, unittest.TestCase):
    """resvg is a stand-in that records each call and writes a PNG header of the right size."""

    def setUp(self):
        self.save_env()
        self.tmp = Path(tempfile.mkdtemp(prefix="resvg-standin-"))
        self.fonts = self.tmp / "fonts"
        self.fonts.mkdir()
        (self.fonts / "manrope.ttf").write_bytes(b"font")
        (self.fonts / "readme.txt").write_text("not a font", encoding="utf-8")
        self.resvg = self.tmp / "resvg-stand-in.exe"
        self.resvg.write_bytes(b"")
        os.environ["GEMMA_FONTS"] = str(self.fonts)
        os.environ["GEMMA_RESVG"] = str(self.resvg)
        os.environ["KAGGLE_API_TOKEN"] = "KGAT_fake0"
        os.environ["HF_TOKEN"] = "hf_fake1"
        self.calls = []
        self.saved_sub = cards.subprocess
        test = self

        def fake_run(cmd, **kw):
            cmd = [str(c) for c in cmd]
            resources = Path(cmd[cmd.index("--resources-dir") + 1]) if "--resources-dir" in cmd else None
            test.calls.append({"cmd": cmd, "kw": kw, "env": dict(kw.get("env") or {}),
                               "resources": sorted(p.name for p in resources.iterdir()) if resources else None})
            if cmd[0] == str(test.resvg):
                svg = kw["input"].decode("utf-8")
                w, h = (int(x) for x in re.search(r'width="(\d+)" height="(\d+)"', svg).groups())
                z = int(cmd[cmd.index("--zoom") + 1]) if "--zoom" in cmd else 1
                Path(cmd[-1]).write_bytes(png_header(w * z, h * z))
            return subprocess.CompletedProcess(cmd, 0)

        cards.subprocess = types.SimpleNamespace(run=fake_run, DEVNULL=subprocess.DEVNULL,
                                                 TimeoutExpired=subprocess.TimeoutExpired)

    def tearDown(self):
        cards.subprocess = self.saved_sub
        self.restore_env()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def svg(self, name="card.svg", text=None):
        path = self.tmp / name
        path.write_text(text or R._frame(R.clean(HOSTILE_NAME), "CONTRIBUTOR", []), encoding="utf-8")
        return path

    def test_render_png_uses_resvg_with_only_the_fonts(self):
        self.assertTrue(R.render_png(self.svg(), self.tmp / "a.png"))
        self.assertTrue(R.render_png(self.svg("badge.svg", R.badge_svg()), self.tmp / "b.png", 2))
        self.assertEqual(R.png_size(self.tmp / "b.png"), (2 * int(re.search(r'width="(\d+)"', R.badge_svg()).group(1)), 40))
        self.assertEqual(len(self.calls), 2)
        for call in self.calls:
            cmd = call["cmd"]
            self.assertEqual(cmd[0], str(self.resvg))
            self.assertIn("--skip-system-fonts", cmd)
            fonts = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--use-font-file"]
            self.assertEqual(fonts, [str(self.fonts / "manrope.ttf")])
            self.assertEqual(call["resources"], [], "the resources folder is empty")
            self.assertEqual(cmd[-2], "-", "the SVG comes on stdin")
            self.assertFalse([a for a in cmd if "headless" in a or "user-data-dir" in a])
            env = call["env"]
            self.assertTrue(env)
            self.assertEqual([k for k in env if TOKEN_NAME.search(k)], [])
            self.assertNotIn("KGAT_fake0", " ".join(env.values()))
            self.assertNotEqual(Path(env["HOME"]).resolve(), Path.home().resolve())
            sent = ET.fromstring(call["kw"]["input"])
            self.assertFalse([a for el in sent.iter() for a in el.attrib if a.lower().startswith("on")])
        card = ET.fromstring(self.calls[0]["kw"]["input"])
        self.assertTrue(card.get("aria-label").startswith(R.clean(HOSTILE_NAME)), "the name stays text")
        self.assertIn("--zoom", self.calls[1]["cmd"])

    def test_path_argument_then_env_then_default(self):
        other = self.tmp / "other-resvg.exe"
        other.write_bytes(b"")
        self.assertEqual(R.find_resvg(str(other)), str(other))
        self.assertEqual(R.find_resvg(), str(self.resvg))
        R.write_pngs([(self.svg(), 1)], str(other), jobs=1)
        self.assertEqual(self.calls[-1]["cmd"][0], str(other))
        os.environ.pop("GEMMA_RESVG")
        default = cards.default_resvg()
        self.assertEqual(R.find_resvg(), str(default) if default.is_file() else None)
        self.assertEqual(default.parent.name, cards.RESVG_VERSION)

    def test_write_pngs_draws_identical_svgs_once(self):
        a, b = self.svg("a.svg"), self.svg("b.svg")
        self.assertEqual(R.write_pngs([(a, 1), (b, 1)], jobs=1), 2)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(R.png_size(self.tmp / "b.png"), (1200, 630))

    def test_fails_closed_without_resvg(self):
        os.environ["GEMMA_RESVG"] = str(self.tmp / "missing.exe")
        svg = self.svg()
        self.assertIsNone(R.find_resvg())
        self.assertFalse(R.render_png(svg, self.tmp / "a.png"))
        self.assertEqual(R.write_pngs([(svg, 1)]), 0)
        self.assertIn("resvg not found", R.png_problem())
        self.assertIn("GEMMA_RESVG", R.png_problem())
        self.assertFalse((self.tmp / "a.png").exists())
        self.assertFalse((self.tmp / "card.png").exists())
        self.assertEqual(self.calls, [], "nothing starts: no resvg and no Chrome")

    def test_fails_closed_without_manrope(self):
        (self.fonts / "manrope.ttf").unlink()
        (self.fonts / "Other-Sans.ttf").write_bytes(b"font")
        self.assertEqual(cards.font_files(), [])
        self.assertIn("Manrope", R.png_problem())
        self.assertFalse(R.render_png(self.svg(), self.tmp / "a.png"))
        self.assertFalse((self.tmp / "a.png").exists())
        self.assertEqual(self.calls, [])

    def test_a_wrong_size_leaves_no_png(self):
        svg = self.svg("odd.svg", '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>')
        real = cards.subprocess.run

        def short(cmd, **kw):
            res = real(cmd, **kw)
            Path(cmd[-1]).write_bytes(png_header(5, 5))
            return res

        cards.subprocess.run = short
        self.assertFalse(R.render_png(svg, self.tmp / "odd.png"))
        self.assertFalse((self.tmp / "odd.png").exists())

    def test_build_notes_the_missing_resvg_and_writes_no_png(self):
        os.environ["GEMMA_RESVG"] = "none"
        store = make_store(self.tmp)
        out = self.tmp / "out"
        R.build(store, out, date="2026-12-03")
        self.assertEqual(list(out.rglob("*.png")), [])
        self.assertEqual(self.calls, [])

    def test_build_draws_every_png_with_resvg(self):
        store = make_store(self.tmp)
        out = self.tmp / "out"
        R.build(store, out, date="2026-12-03", resvg=str(self.resvg))
        svgs = sorted(p.with_suffix("") for p in out.rglob("*.svg"))
        self.assertEqual(sorted(p.with_suffix("") for p in out.rglob("*.png")), svgs)
        self.assertTrue(self.calls)
        self.assertTrue(all(c["cmd"][0] == str(self.resvg) for c in self.calls))

    def pipeline_run(self):
        (self.tmp / "root" / "store").mkdir(parents=True)
        store = make_store(self.tmp / "root" / "store")
        self.assertEqual(store, self.tmp / "root" / "store" / "master.sqlite")
        run = pipeline.Run.__new__(pipeline.Run)
        run.root = self.tmp / "root"
        run.args = types.SimpleNamespace(teams=None, no_png=False)
        return run

    def test_pipeline_fails_closed_without_resvg(self):
        os.environ["GEMMA_RESVG"] = "none"
        os.environ["CHROME_PATH"] = sys.executable  # a Chrome that would be found
        run = self.pipeline_run()
        with self.assertRaises(pipeline.StepFailed) as caught:
            run.cards(self.tmp / "rec")
        self.assertIn("resvg not found", str(caught.exception))
        self.assertEqual(list((self.tmp / "rec").rglob("*.png")), [])
        self.assertEqual(self.calls, [], "no Chrome fallback")

    def test_pipeline_draws_with_resvg(self):
        run = self.pipeline_run()
        n = run.cards(self.tmp / "rec")
        self.assertGreater(n, 0)
        self.assertEqual(len(list((self.tmp / "rec").rglob("*.png"))), len(list((self.tmp / "rec").rglob("*.svg"))))
        self.assertTrue(all(c["cmd"][0] == str(self.resvg) for c in self.calls))

    def test_preview_prefers_resvg_and_falls_back_to_chrome(self):
        os.environ["CHROME_PATH"] = sys.executable
        made = cards.write_preview(self.tmp / "p1", [], {"credit_name": "Ada"})
        self.assertEqual(len([p for p in made if p.suffix == ".png"]), 3)
        self.assertTrue(all(c["cmd"][0] == str(self.resvg) for c in self.calls))
        self.calls.clear()
        os.environ["GEMMA_RESVG"] = "none"
        cards.write_preview(self.tmp / "p2", [], {"credit_name": "Ada"})
        self.assertEqual(len(self.calls), 3)
        self.assertTrue(all(any(a.startswith("--user-data-dir=") for a in c["cmd"]) for c in self.calls))

    def test_preview_without_manrope_uses_system_fonts(self):
        (self.fonts / "manrope.ttf").unlink()
        made = cards.write_preview(self.tmp / "p", [], {"credit_name": "Ada"})
        self.assertEqual(len([p for p in made if p.suffix == ".png"]), 3)
        for call in self.calls:
            self.assertNotIn("--skip-system-fonts", call["cmd"])
            self.assertNotIn("--use-font-file", call["cmd"])


class SafeSvgTest(unittest.TestCase):
    """safe_svg removes everything that could load a file or a URL. Standard library only."""

    HOSTILE = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
     width="40" height="40" onload="alert(1)">
    <style>@import url("file:///C:/x.css");</style>
    <style>.n{font-feature-settings:'tnum' 1;}@font-face{src:url(data:font/woff2;base64,AAAA)}</style>
    <defs><clipPath id="c"><rect width="40" height="40"/></clipPath></defs>
    <image href="C:/secret.png" width="10" height="10"/>
    <g><image xlink:href="../x.png"/></g>
    <use href="other.svg#a"/><use href="#c"/>
    <filter id="f"><feImage href="http://127.0.0.1:9/x.png"/></filter>
    <script>alert(2)</script>
    <foreignObject><div xmlns="http://www.w3.org/1999/xhtml">x</div></foreignObject>
    <a href="javascript:alert(3)"><text x="1" y="20" onclick="x()" class="n">Ada</text></a>
    <rect width="5" height="5" fill="url(http://127.0.0.1:9/p#g)" style="fill:url(x.svg#g)"/>
    <rect width="5" height="5" clip-path="url(#c)" style="fill:#c84425"/>
    </svg>"""

    def test_hostile_parts_are_removed(self):
        out = cards.safe_svg(self.HOSTILE).decode("utf-8")
        root = ET.fromstring(out)
        tags = {el.tag.rsplit("}", 1)[-1] for el in root.iter()}
        for gone in ("image", "feImage", "script", "foreignObject", "div"):
            self.assertNotIn(gone, tags)
        for el in root.iter():
            for name, value in el.attrib.items():
                self.assertFalse(name.lower().startswith("on"), name)
                if name.endswith("href"):
                    self.assertTrue(value.startswith("#"), value)
                if "url(" in value:
                    self.assertRegex(value, r"^url\(#")
        self.assertNotIn("@import", out)
        self.assertNotIn("127.0.0.1", out)
        self.assertNotIn("secret", out)
        self.assertIn("tnum", out, "a harmless style stays")
        self.assertIn(">Ada<", out)
        self.assertIn('clip-path="url(#c)"', out)
        self.assertIn('href="#c"', out)

    def test_refuses_what_is_not_a_plain_svg(self):
        self.assertIsNone(cards.safe_svg('<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///C:/x">]>'
                                         '<svg xmlns="http://www.w3.org/2000/svg">&x;</svg>'))
        self.assertIsNone(cards.safe_svg("<svg"))
        self.assertIsNone(cards.safe_svg('<html xmlns="http://www.w3.org/1999/xhtml"/>'))
        self.assertIsNone(cards.safe_svg("<svg/>"))  # no SVG namespace

    def test_cards_pass_unchanged_in_substance(self):
        stats = dict(cards.sample_stats("strong"), name=HOSTILE_NAME)
        for style in cards.STYLES:
            text = cards.render_card(stats, style)
            before, after = ET.fromstring(text), ET.fromstring(cards.safe_svg(text))
            self.assertEqual([(e.tag, e.attrib, e.text) for e in before.iter()],
                             [(e.tag, e.attrib, e.text) for e in after.iter()])

    def test_text_beyond_manrope(self):
        def root(name):
            return ET.fromstring(cards.render_card(dict(cards.sample_stats("modest"), name=name), "tiles"))
        self.assertFalse(cards.beyond_manrope(root("Zoë Ångström-Øberg")))
        self.assertTrue(cards.beyond_manrope(root("王小明")))


@unittest.skipIf(cards.resvg_problem(), "resvg or the Manrope font file is not available")
class RealResvgTest(EnvMixin, unittest.TestCase):
    """Starts the real resvg."""

    def setUp(self):
        self.save_env()
        os.environ.pop("GEMMA_RESVG", None)
        self.tmp = Path(tempfile.mkdtemp(prefix="resvg-real-"))

    def tearDown(self):
        self.restore_env()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_card_styles_and_badges(self):
        stats = dict(cards.sample_stats("strong"), founding=True)
        items = []
        for style in cards.STYLES:
            path = self.tmp / ("card-%s.svg" % style)
            path.write_text(cards.render_card(stats, style), encoding="utf-8")
            items.append((path, 1))
        for name, text in (("badge", cards.render_badge(stats)), ("old-badge", R.badge_svg())):
            path = self.tmp / (name + ".svg")
            path.write_text(text, encoding="utf-8")
            items.append((path, 2))
        self.assertEqual(R.write_pngs(items), len(items))
        self.assertEqual(R.png_size(self.tmp / "card-hero.png"), (1200, 630))
        w = int(re.search(r'width="(\d+)"', cards.render_badge(stats)).group(1))
        self.assertEqual(R.png_size(self.tmp / "badge.png"), (2 * w, 56))

    def test_external_images_and_onload_load_nothing(self):
        """The same picture with and without hostile parts gives the same PNG bytes, nothing
        connects to a local listener, and raw resvg (without safe_svg) would have drawn the
        marker, so the check can see a load."""
        marker = self.tmp / "marker.png"
        cards.run_resvg(cards.find_resvg(), self.write("m.svg", '<rect width="20" height="20" fill="#ff0000"/>'),
                        marker)
        self.assertTrue(marker.is_file())
        (self.tmp / "red.css").write_text("rect.x{fill:#ff0000}", encoding="utf-8")
        hits = []
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(5)
        server.settimeout(0.2)
        port = server.getsockname()[1]
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                try:
                    conn, _ = server.accept()
                    hits.append(1)
                    conn.close()
                except OSError:
                    pass

        thread = threading.Thread(target=serve)
        thread.start()
        try:
            hostile = self.write("hostile.svg", f"""
<style>@import url("{(self.tmp / 'red.css').as_posix()}"); @import "red.css";</style>
<rect class="x" x="0" y="0" width="60" height="20" fill="#00aa00"/>
<image x="0" y="20" width="20" height="20" href="{marker.resolve()}" onload="alert(1)"/>
<image x="20" y="20" width="20" height="20" href="marker.png"/>
<image x="40" y="20" width="20" height="20" href="{marker.resolve().as_uri()}"/>
<image x="0" y="40" width="20" height="20" href="http://127.0.0.1:{port}/x.png"/>
<filter id="f"><feImage href="{marker.resolve()}"/></filter>
<rect x="20" y="40" width="20" height="20" filter="url(#f)"/>
<text x="2" y="58" font-size="8" onclick="x()">Ada</text>""", onload=True)
            control = self.write("control.svg", """
<rect class="x" x="0" y="0" width="60" height="20" fill="#00aa00"/>
<filter id="f"/>
<rect x="20" y="40" width="20" height="20" filter="url(#f)"/>
<text x="2" y="58" font-size="8">Ada</text>""")
            self.assertTrue(cards.run_resvg(cards.find_resvg(), hostile, self.tmp / "hostile.png"))
            self.assertTrue(cards.run_resvg(cards.find_resvg(), control, self.tmp / "control.png"))
            self.assertEqual((self.tmp / "hostile.png").read_bytes(), (self.tmp / "control.png").read_bytes())
            raw = self.tmp / "raw.png"
            subprocess.run([cards.find_resvg(), "--quiet", "--skip-system-fonts", "--use-font-file",
                            str(cards.font_files()[0]), str(hostile), str(raw)], check=True, timeout=120)
            self.assertNotEqual(raw.read_bytes(), (self.tmp / "control.png").read_bytes(),
                                "raw resvg loads local images, so this check would see a load")
        finally:
            stop.set()
            thread.join()
            server.close()
        self.assertEqual(hits, [], "no network connection")

    def write(self, name, body, onload=False):
        path = self.tmp / name
        path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60"%s>%s</svg>'
                        % (' onload="alert(1)"' if onload else "", body), encoding="utf-8")
        return path


if __name__ == "__main__":
    unittest.main()
