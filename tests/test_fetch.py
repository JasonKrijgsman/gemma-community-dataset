"""Tests for the limits in collect.py fetch and unzip_nested. A contribution is a stranger's
download: it is refused when Kaggle lists it above the size cap, when the download passes the
cap, when the drive would fall below its free-space floor, or when an archive is too packed,
too big, holds too many files or has an unsafe path. A refused download keeps the previous copy.

No network: the Kaggle CLI is a small stub script (KAGGLE_CMD). All data is made up.
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect  # noqa: E402
import pack  # noqa: E402
from test_collect import attempt, make_bucket  # noqa: E402

MIB = 2 ** 20

STUB = r'''
import json, os, shutil, sys, time
here = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(here, "stub.json")))
with open(os.path.join(here, "calls.txt"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
a = sys.argv[1:]
ref, dest = a[a.index("-d") + 1], a[a.index("-p") + 1]
spec = cfg[ref]
out = os.path.join(dest, ref.split("/")[1] + ".zip")
if spec["mode"] == "zip":
    shutil.copy(spec["zip"], out)
elif spec["mode"] == "grow":
    with open(out, "wb") as f:
        for _ in range(250):
            f.write(b"x" * 65536)
            f.flush()
            time.sleep(0.01)
    open(os.path.join(here, "grow-finished"), "w").close()
'''


def zip_bytes(members: dict, method=zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def folder_zip(folder: Path) -> bytes:
    """A folder as Kaggle's dir-mode download stores it: <name>.zip with paths inside the folder."""
    return zip_bytes({p.relative_to(folder).as_posix(): p.read_bytes()
                      for p in sorted(folder.rglob("*")) if p.is_file()})


class FetchLimitsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fetch-test-"))
        self.saved = (collect.STORE, collect.INBOX, collect.FETCH_POLL_SECONDS, collect.MIN_FREE_GB,
                      collect.BLOCKED, os.environ.get("KAGGLE_CMD"))
        collect.STORE = self.tmp / "store"
        collect.INBOX = self.tmp / "inbox"
        collect.BLOCKED = self.tmp / "blocked.txt"
        collect.FETCH_POLL_SECONDS = 0.05
        collect.MIN_FREE_GB = 0  # tests do not depend on this machine's free space; one test sets a floor
        self.stubs = self.tmp / "stubs"
        self.stubs.mkdir()
        (self.stubs / "kaggle_stub.py").write_text(STUB, encoding="utf-8")
        os.environ["KAGGLE_CMD"] = f"{sys.executable} {self.stubs / 'kaggle_stub.py'}"
        self.cfg, self.refs = {}, []
        pack.reset_competition_extras()

    def tearDown(self):
        collect.STORE, collect.INBOX, collect.FETCH_POLL_SECONDS, collect.MIN_FREE_GB, collect.BLOCKED, cmd = self.saved
        if cmd is None:
            os.environ.pop("KAGGLE_CMD", None)
        else:
            os.environ["KAGGLE_CMD"] = cmd
        shutil.rmtree(self.tmp, ignore_errors=True)
        pack.reset_competition_extras()

    def offer(self, ref, data: bytes = None, mode="zip", total_bytes=None):
        """Put one dataset on the stub Kaggle and in refs.json."""
        if data is not None:
            path = self.stubs / (ref.replace("/", "__") + ".zip")
            path.write_bytes(data)
            self.cfg[ref] = {"mode": mode, "zip": str(path)}
        else:
            self.cfg[ref] = {"mode": mode}
        pack.write_json(self.stubs / "stub.json", self.cfg)
        self.refs.append({"ref": ref, "lastUpdated": f"2026-12-0{len(self.refs) + 1} 10:00:00",
                          "totalBytes": total_bytes})
        pack.write_json(collect.INBOX / "refs.json", self.refs)
        return collect.INBOX / ref.replace("/", "__")

    def old_copy(self, dest: Path):
        dest.mkdir(parents=True)
        (dest / "old.txt").write_text("the previous copy", encoding="utf-8")
        pack.write_json(collect.stamp_path(dest), {"ref": "x/y", "lastUpdated": "older"})

    def downloads(self):
        calls = self.stubs / "calls.txt"
        return sum(ln.startswith("datasets download") for ln in calls.read_text().splitlines()) if calls.exists() else 0

    def assert_refused(self, refused, ref, words, dest=None):
        self.assertEqual([r["ref"] for r in refused], [ref])
        self.assertIn(words, refused[0]["reason"])
        if dest is not None:
            self.assertEqual((dest / "old.txt").read_text(encoding="utf-8"), "the previous copy")
            self.assertFalse(dest.with_name(dest.name + ".incoming").exists())
            self.assertFalse(dest.with_name(dest.name + ".fetching").exists())

    # ------------------------------------------------------------------ normal download

    def test_a_normal_download_keeps_the_layout(self):
        root = make_bucket(self.tmp / "src", "ada", attempts=[attempt("a1")], name="build")
        ref = "ada/gemma4-agent-community-private"
        dest = self.offer(ref, zip_bytes({"private.zip": folder_zip(root)}))
        self.assertEqual(collect.fetch(), [])
        self.assertTrue((dest / "private" / "contribution.json").is_file())
        self.assertFalse(list(dest.rglob("*.zip")))
        self.assertFalse(dest.with_name(dest.name + ".fetching").exists())
        self.assertEqual(pack.read_json(collect.stamp_path(dest))["ref"], ref)
        collect.ingest([collect.INBOX])
        con = collect.db()
        self.assertEqual(con.execute("SELECT key FROM contributions").fetchall(), [("ada:private",)])
        con.close()

    # ------------------------------------------------------------------ size before and during download

    def test_a_listed_size_above_the_cap_is_refused_without_downloading(self):
        ref = "bo/big"
        dest = self.offer(ref, zip_bytes({"a.txt": b"small"}), total_bytes=25 * 2 ** 30)
        self.old_copy(dest)
        self.assert_refused(collect.fetch(), ref, "above the 20.0 GB cap; pass --allow-large bo/big", dest)
        self.assertEqual(self.downloads(), 0)
        self.refs[-1]["totalBytes"] = 5 * MIB
        pack.write_json(collect.INBOX / "refs.json", self.refs)
        small_cap = collect.Limits(max_dataset_gb=1 / 1024)  # 1 MiB
        self.assert_refused(collect.fetch(small_cap), ref, "--allow-large", dest)
        self.assertEqual(collect.fetch(small_cap, allow_large=["BO/big"]), [])  # the curator lifts the cap
        self.assertEqual(self.downloads(), 1)
        self.assertTrue((dest / "a.txt").is_file())
        self.assertFalse((dest / "old.txt").exists())

    def test_a_download_is_stopped_when_it_passes_the_cap(self):
        ref = "cy/growing"
        dest = self.offer(ref, mode="grow")
        self.old_copy(dest)
        t0 = time.monotonic()
        refused = collect.fetch(collect.Limits(max_dataset_gb=1 / 1024))  # 1 MiB
        self.assert_refused(refused, ref, "the download passed the", dest)
        self.assertLess(time.monotonic() - t0, 2.5)
        time.sleep(3)  # the stub would finish after about 2.5 s if it were still running
        self.assertFalse((self.stubs / "grow-finished").exists())

    def test_the_free_space_floor_is_checked_before_downloading(self):
        self.assertEqual(collect.Limits(min_free_gb=60).min_free, 60 * 2 ** 30)
        ref = "di/any"
        dest = self.offer(ref, zip_bytes({"a.txt": b"x"}))
        self.old_copy(dest)
        self.assert_refused(collect.fetch(collect.Limits(min_free_gb=10 ** 7)), ref, "must keep", dest)
        self.assertEqual(self.downloads(), 0)

    def test_the_defaults(self):
        saved = collect.MIN_FREE_GB
        collect.MIN_FREE_GB = 60.0
        try:
            lim = collect.Limits()
        finally:
            collect.MIN_FREE_GB = saved
        self.assertEqual((lim.max_dataset, lim.max_unpacked, lim.max_ratio, lim.max_files, lim.min_free),
                         (20 * 2 ** 30, 40 * 2 ** 30, 100, 500_000, 60 * 2 ** 30))

    # ------------------------------------------------------------------ archives

    def test_a_zip_bomb_is_refused(self):
        ref = "ed/bomb"
        dest = self.offer(ref, zip_bytes({"zeros.bin": bytes(4 * MIB)}))
        self.old_copy(dest)
        self.assert_refused(collect.fetch(collect.Limits(ratio_floor_mb=1)), ref, "zip bomb", dest)

    def test_the_unpacked_size_cap_counts_nested_archives_too(self):
        inner = {"a.zip": zip_bytes({"a.bin": os.urandom(MIB + MIB // 2)}),
                 "b.zip": zip_bytes({"b.bin": os.urandom(MIB + MIB // 2)})}
        ref = "fa/nested"
        dest = self.offer(ref, zip_bytes(inner, zipfile.ZIP_STORED))
        self.old_copy(dest)
        # The outer zip unpacks to about 3 MiB; the first inner one would pass 4 MiB in total.
        self.assert_refused(collect.fetch(collect.Limits(max_unpacked_gb=4 / 1024)), ref, "at most", dest)
        self.assertEqual(collect.fetch(collect.Limits(max_unpacked_gb=7 / 1024)), [])
        self.assertTrue((dest / "a" / "a.bin").is_file() and (dest / "b" / "b.bin").is_file())

    def test_too_many_files_are_refused(self):
        ref = "go/many"
        dest = self.offer(ref, zip_bytes({f"f{i}.txt": b"x" for i in range(11)}))
        self.old_copy(dest)
        self.assert_refused(collect.fetch(collect.Limits(max_files=10)), ref, "11 files", dest)

    def test_an_unsafe_path_refuses_one_dataset_and_the_run_goes_on(self):
        bad = self.offer("ha/evil", zip_bytes({"../escaped.txt": b"x"}))
        self.old_copy(bad)
        good = self.offer("ib/fine", zip_bytes({"ok.txt": b"x"}))
        self.assert_refused(collect.fetch(), "ha/evil", "unsafe path", bad)
        self.assertFalse((collect.INBOX / "escaped.txt").exists())
        self.assertTrue((good / "ok.txt").is_file())

    def test_windows_name_tricks_refuse_the_dataset_and_keep_the_previous_copy(self):
        cases = {"ma/stream": ([("contribution.json", b"{}"), ("contribution.json:hidden", b"x")], "colon"),
                 "na/dot": ([("a.jsonl", b"A"), ("a.jsonl.", b"B")], "trailing-dot-or-space"),
                 "ob/device": ([("runs/aux.json", b"x")], "reserved-name"),
                 "pe/case": ([("Public/c.json", b"1"), ("public/c.json", b"2")], "case-collision"),
                 "qu/ctrl": ([("a\x1b]0;x\x07.txt", b"x")], "control-character")}
        dests = {ref: self.offer(ref, zip_bytes(dict(members))) for ref, (members, _) in cases.items()}
        for dest in dests.values():
            self.old_copy(dest)
        refused = {r["ref"]: r["reason"] for r in collect.fetch()}
        self.assertEqual(set(refused), set(cases))
        for ref, (members, code) in cases.items():
            with self.subTest(ref=ref):
                bad = members[-1][0]
                self.assertIn(f"{code} (name sha256 {collect.name_hash(bad)})", refused[ref])
                self.assertNotIn(bad, refused[ref])
                dest = dests[ref]
                self.assertEqual((dest / "old.txt").read_text(encoding="utf-8"), "the previous copy")
                self.assertFalse(dest.with_name(dest.name + ".incoming").exists())

    def test_a_header_that_understates_a_size_is_refused(self):
        data = bytearray(zip_bytes({"a.bin": b"y" * 5000}, zipfile.ZIP_STORED))
        cd = data.rfind(b"PK\x01\x02")
        data[cd + 24:cd + 28] = (10).to_bytes(4, "little")  # the central directory says 10 bytes
        ref = "jo/liar"
        dest = self.offer(ref, bytes(data))
        self.old_copy(dest)
        refused = collect.fetch()  # zipfile's own CRC check or the byte count stops it
        self.assert_refused(refused, ref, "(name sha256 " + collect.name_hash("a.bin") + ")", dest)
        self.assertNotIn("a.bin", refused[0]["reason"])  # log lines never quote a member name

    def test_a_blocked_contributor_is_never_fetched_again(self):
        collect.BLOCKED.write_text("# malicious upload, 3 Dec 2026\nKa\n", encoding="utf-8")
        self.offer("ka/second-try", zip_bytes({"a.txt": b"x"}))
        self.offer("lu/fine", zip_bytes({"b.txt": b"x"}))
        self.assertEqual(collect.fetch(), [])
        self.assertFalse((collect.INBOX / "ka__second-try").exists())
        self.assertTrue((collect.INBOX / "lu__fine" / "b.txt").is_file())
        self.assertEqual(self.downloads(), 1)
        self.assertTrue(collect.is_blocked("KA/other") and not collect.is_blocked("kai/x"))

    def test_unzip_nested_alone_uses_the_default_limits(self):
        folder = self.tmp / "dl"
        folder.mkdir()
        (folder / "public.zip").write_bytes(zip_bytes({"x/y.txt": b"hello"}))
        collect.unzip_nested(folder)
        self.assertEqual((folder / "public" / "x" / "y.txt").read_bytes(), b"hello")
        (folder / "bad.zip").write_bytes(zip_bytes({"/etc/passwd": b"x"}))
        with self.assertRaises(collect.Refused):
            collect.unzip_nested(folder)


if __name__ == "__main__":
    unittest.main()
