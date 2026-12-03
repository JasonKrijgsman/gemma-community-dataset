"""Tests for recognition.py: the shared recognition rule and everything written from it.

All names, tasks and numbers here are made up.
"""
import json
import re
import sqlite3
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import collect  # noqa: E402
import recognition as R  # noqa: E402

NS = "{http://www.w3.org/2000/svg}"
STYLED = re.compile(r"-(tiles|night|hero)\.svg$")  # the cards.py styles build() writes beside the old card
LONG = "Maximiliana Alexandrina von Hohenzollern-Sigmaringen-Wittelsbach der Dritte, Hüter der Pässe"


# ----------------------------------------------------------------------------- raw records

def att(owner, task, grade, klass="gemma-31b", public=True, comp=False, rep=0, excluded=None, key=None):
    return {"owner": owner, "public": public, "task": task, "competition": comp, "class": klass,
            "grade": grade, "order": (rep, "", "", key or f"{owner}/{task}/{rep}"), "excluded": excluded}


def person(owner, **kw):
    p = R._new_person(owner)
    p.update(kw)
    return p


def raw(attempts, people=(), tasks=()):
    contributors = {p["owner"]: p for p in people}
    for a in attempts:
        contributors.setdefault(a["owner"], person(a["owner"]))
    return {"contributors": contributors, "attempts": list(attempts), "tasks": list(tasks)}


def field(task, n_teams, fixers=(), klass="gemma-31b", prefix="t"):
    """n_teams teams try task; the owners in fixers fix it, the rest fail."""
    out = [att(f, task, 1, klass) for f in fixers]
    out += [att(f"{prefix}{i:02d}", task, 0, klass) for i in range(n_teams - len(fixers))]
    return out


def team_stats(res, owner, klass="gemma-31b"):
    return res["teams"][res["people"][owner]["team"]]["by_class"].get(klass)


class RuleTest(unittest.TestCase):
    def test_threshold_is_exact(self):
        res = R.recognise(raw(field("a", 10, ["x"]) + field("b", 19, ["x", "y"]) + field("c", 20, ["x", "y"])))
        self.assertTrue(R.is_rare(res, "gemma-31b", "a"))       # 1 of 10
        self.assertFalse(R.is_rare(res, "gemma-31b", "b"))      # 2 of 19 is more than 10 percent
        self.assertTrue(R.is_rare(res, "gemma-31b", "c"))       # 2 of 20
        self.assertEqual(team_stats(res, "x")["rare"], {"a", "c"})

    def test_null_regrade_counts_as_ungraded_not_fixed(self):
        rows = field("a", 10, ["x"]) + [att("u", "a", None)]
        res = R.recognise(raw(rows))
        self.assertEqual(R.counts(res, "gemma-31b", "a"), (1, 10))  # u is not among those who tried
        s = team_stats(res, "u")
        self.assertEqual((s["attempts"], s["ungraded"], len(s["fixed"])), (1, 1, 0))
        self.assertIn("1 not yet graded", "; ".join(R.number_phrases(R.class_numbers(s))))

    def test_first_graded_attempt_by_lowest_repeat_index(self):
        base = field("a", 9, [])
        res = R.recognise(raw(base + [att("x", "a", 1, rep=2), att("x", "a", 0, rep=1)]))
        self.assertEqual(R.counts(res, "gemma-31b", "a"), (0, 10))  # repeat 1 failed, so x did not fix it
        res = R.recognise(raw(base + [att("x", "a", 1, rep=2), att("x", "a", None, rep=1)]))
        self.assertEqual(R.counts(res, "gemma-31b", "a"), (1, 10))  # repeat 1 was never graded
        many = base + [att("x", "a", 1 if r == 7 else 0, rep=r) for r in range(1, 30)]
        res = R.recognise(raw(many))
        self.assertEqual(R.counts(res, "gemma-31b", "a"), (0, 10))  # a hundred repeats do not beat one run

    def test_team_of_five_counts_once(self):
        five = [f"m{i}" for i in range(5)]
        rows = field("a", 14, five)
        teams = {m: ("team:1", "The Five") for m in five}
        res = R.recognise(raw(rows), teams)
        self.assertEqual(R.counts(res, "gemma-31b", "a"), (1, 10))
        self.assertTrue(R.is_rare(res, "gemma-31b", "a"))
        for m in five:  # every member is credited with the team's numbers
            card = R.card_data(res, m)
            self.assertEqual((card["rare"], card["team"]), (1, "The Five"))
        alone = R.recognise(raw(rows))  # without the team list, five separate fixers
        self.assertEqual(R.counts(alone, "gemma-31b", "a"), (5, 14))
        self.assertFalse(R.is_rare(alone, "gemma-31b", "a"))

    def test_closed_model_team_does_not_affect_gemma_rarity(self):
        rows = field("a", 10, ["x"])
        rows += [att(f"closed{i}", "a", 1, klass="restricted", excluded="model with restrictive terms")
                 for i in range(6)]
        rows += [att(f"open{i}", "a", 1, klass="open") for i in range(4)]
        res = R.recognise(raw(rows))
        self.assertEqual(R.counts(res, "gemma-31b", "a"), (1, 10))
        self.assertTrue(R.is_rare(res, "gemma-31b", "a"))
        self.assertFalse(res["classes"]["open"]["ok"])  # four open-model teams: not compared
        self.assertEqual(R.card_data(res, "closed0")["attempts"], 0)
        self.assertEqual(res["excluded"]["closed0"]["model with restrictive terms"], 1)

    def test_self_built_tasks_are_not_rare_and_earn_build_credit(self):
        own = [f"own_{i}" for i in range(300)]
        rows = [att("builder", t, 1) for t in own] + field("shared", 10, ["x"])
        rows.append(att("x", "own_7", 0))  # another team ran one of the builder's tasks
        tasks = [{"owner": "builder", "task": t, "public": True, "version_time": "2026-11-01T00:00:00Z",
                  "verified": t in ("own_1", "own_2")} for t in own]
        tasks.append({"owner": "copycat", "task": "own_3", "public": True, "version_time": "2026-11-20T00:00:00Z",
                      "verified": True})
        res = R.recognise(raw(rows, tasks=tasks))
        card = R.card_data(res, "builder")
        self.assertEqual((card["rare"], card["hardest"]), (0, None))
        self.assertEqual((card["built"], card["others_ran"]), (300, 1))
        self.assertEqual(res["teams"]["user:builder"]["totals"]["verified"], 2)
        self.assertEqual(R.card_data(res, "copycat")["built"], 0)  # the earlier dataset version keeps the credit
        self.assertTrue(R.is_rare(res, "gemma-31b", "shared"))

    def test_below_ten_teams_shows_neither_rare_nor_hardest(self):
        res = R.recognise(raw(field("a", 9, ["x"])))
        self.assertFalse(res["classes"]["gemma-31b"]["ok"])
        card = R.card_data(res, "x")
        self.assertEqual((card["rare"], card["hardest"]), (0, None))

    def test_hardest_fix_is_lowest_team_share(self):
        rows = field("a", 12, ["x", "y"]) + field("b", 30, ["x", "y", "z"]) + field("c", 10, ["x"] + [f"t{i:02d}" for i in range(5)])
        res = R.recognise(raw(rows))
        self.assertEqual(R.card_data(res, "x")["hardest"], (3, 30))   # 10 percent beats 2 of 12 and 6 of 10
        self.assertEqual(R.hardest_text((3, 30)), "1 in 10 teams fixed it")
        self.assertEqual(R.hardest_text((2, 12)), "1 in 6 teams fixed it")
        lone = R.recognise(raw(field("c", 10, [f"f{i}" for i in range(6)])))
        self.assertIsNone(R.card_data(lone, "f0")["hardest"])  # 6 of 10: more than half, no "1 in N"
        said = "".join(t for t, _ in R.highlight(R.card_data(res, "x")))
        self.assertEqual(said, "Hardest fix: 1 in 10 teams fixed it")

    def test_curator_is_outside_every_comparison(self):
        rows = field("a", 10, ["x"]) + [att(R.CURATOR_USER, "a", 1)]
        res = R.recognise(raw(rows))
        self.assertEqual(R.counts(res, "gemma-31b", "a"), (1, 10))
        self.assertTrue(R.is_rare(res, "gemma-31b", "a"))
        card = R.card_data(res, R.CURATOR_USER)
        self.assertEqual((card["rare"], card["hardest"], card["curator"], card["fixed"]), (0, None, True, 1))
        self.assertEqual(card["strip"], b"")

    def test_private_counts_need_the_opt_in_and_never_name_tasks(self):
        rows = []
        for task in ("comp_1", "comp_2"):
            rows += [att(f"t{i:02d}", task, 0, public=False, comp=True) for i in range(10)]
        rows += [att("optin", "comp_1", 1, public=False, comp=True), att("quiet", "comp_1", 1, public=False, comp=True),
                 att("optin", "comp_2", 0, public=False, comp=True), att("quiet", "comp_2", 1, public=False, comp=True)]
        people = [person("optin", public_counts_ok=True), person("quiet", public_counts_ok=False)]
        res = R.recognise(raw(rows, people))
        a, q = R.card_data(res, "optin"), R.card_data(res, "quiet")
        self.assertEqual((a["attempts"], a["comp_attempts"], a["comp_fixed"]), (2, 2, 1))
        self.assertEqual((q["attempts"], q["comp_fixed"], q["rare"], q["hardest"]), (0, 0, 0, None))
        self.assertEqual(R.counts(res, "gemma-31b", "comp_2"), (1, 12))  # quiet still counts in the field
        off = R.recognise(raw(rows, people), private_counts=False)
        self.assertEqual(R.card_data(off, "optin")["attempts"], 0)
        self.assertNotIn("comp_1", R.contributors_md(res) + R.rare_md(res))

    def test_model_classes(self):
        self.assertEqual(R.model_class(["google/gemma-4-31B-it-qat-w4a16-ct"], "gemma"), "gemma-31b")
        self.assertEqual(R.model_class(["gemma-4-e4b-it"], "gemma"), "gemma-e4b")
        self.assertEqual(R.model_class(["gemma4:12b"], "gemma"), "gemma-12b")
        self.assertEqual(R.model_class(["gemma-4-31b", "gemma-4-e2b"], "gemma"), "gemma")
        self.assertEqual(R.model_class(["qwen3-coder"], "open-teacher"), "open")
        self.assertEqual(R.model_class(["claude-x"], "restricted-teacher"), "restricted")
        self.assertEqual(R.model_class([], "unknown"), "unknown")
        self.assertEqual([R.class_label(k) for k in sorted(["open", "gemma-e4b", "gemma", "gemma-31b", "gemma-12b"],
                                                           key=R.class_sort_key)],
                         ["Gemma 31B", "Gemma 12B", "Gemma E4B", "Gemma, size not stated", "Open models"])

    def test_teams_csv_in_both_shapes(self):
        with tempfile.TemporaryDirectory() as d:
            lb = Path(d) / "lb.csv"
            lb.write_text("Rank,TeamId,TeamName,LastSubmissionDate,Score,SubmissionCount,TeamMemberUserNames\n"
                          '1,77,Night Owls,2026-12-01,0.2,40,"Ada, bob"\n2,78,Solo,2026-12-01,0.1,3,carol\n',
                          encoding="utf-8")
            self.assertEqual(R.read_teams(lb), {"ada": ("team:77", "Night Owls"), "bob": ("team:77", "Night Owls"),
                                                "carol": ("team:78", "Solo")})
            flat = Path(d) / "flat.csv"
            flat.write_text("kaggle_username,team_id,team_name\nada,9,Pair\nbob,9,Pair\n", encoding="utf-8")
            self.assertEqual(R.read_teams(flat), {"ada": ("team:9", "Pair"), "bob": ("team:9", "Pair")})


# ----------------------------------------------------------------------------- a store and its outputs

TEAM_NAMES = ["Zoe Zimmer", "Yusuf Yilmaz", "Xia Xu", "Wim Wouters", "Vera Vos", "Uma Udo", "Tom Tak",
              "Sara Smit", "Ravi Rao", "Quinn Quist"]


def make_store(folder):
    """Twelve teams on five shared public tasks and two competition tasks, a curator who builds tasks,
    a closed-model team, a private-only contributor, a null regrade and a copy held for review."""
    path = Path(folder) / "master.sqlite"
    con = sqlite3.connect(path)
    con.executescript(collect.SCHEMA)
    con.executescript(collect.INDEXES)
    people = [("ada", "Ada <Example> & Co", "Team \"Ada\"", 1, 1, "Example University"),
              ("bob", "Bob Builder", "", 0, 0, None)]
    people += [(f"u{i:02d}", n, "", 0, 0, None) for i, n in enumerate(TEAM_NAMES)]
    people += [("longname", LONG, "A very long team name " * 6, 1, 0, None),
               (R.CURATOR_USER, "Jason Krijgsman", "", 1, 1, None),
               ("closed", "Closed Model Team", "", 0, 1, None),
               ("privonly", "Priscilla Private", "Hidden", 1, 0, None)]
    meta = {p[0]: p for p in people}

    def contribution(owner, bucket):
        _, name, team, co, opt, aff = meta[owner]
        key = f"{owner}:{bucket}"
        ref = f"{owner}/gemma4-agent-community-{owner}" + ("-private" if bucket == "private" else "")
        con.execute("INSERT OR IGNORE INTO contributions(key, ref, bucket, path, kaggle_username, credit_name, "
                    "team_name, co_author_ok, owner, origin, version_time, public_counts_ok, affiliation, listed_ref) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (key, ref, bucket, "ada@example.com" if owner == "ada" else "x", owner, name, team, co, owner,
                     "kaggle", "2026-11-01T00:00:00Z", opt, aff, ref if bucket == "public" and owner != "bob" else None))
        con.execute("INSERT OR IGNORE INTO runs(key, contribution, restricted, meta) VALUES(?,?,?,?)",
                    (key + "/run", key, int(owner == "closed"), json.dumps({"date": "2026-10-01"})))
        return key

    n = [0]

    def add(owner, bucket, task, regrade, comp=0, klass="gemma-31b", resolved=None, collision=None):
        key = contribution(owner, bucket)
        n[0] += 1
        con.execute("INSERT INTO attempts(key, contribution, run_key, attempt_id, instance_id, repeat, "
                    "competition_task, resolved, regrade_resolved, files, collision, model_class) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"{key}/a{n[0]}", key, key + "/run", f"a{n[0]}", task, None, comp,
                     regrade if resolved is None else resolved, regrade, "{}", collision,
                     "restricted" if owner == "closed" else klass))

    regular = ["ada", "bob"] + [f"u{i:02d}" for i in range(10)]
    fixes = {"pub_1": {"ada"}, "pub_2": {"ada", "bob"}, "pub_3": set(regular), "pub_4": set(), "pub_5": {"u04"}}
    for task, who in fixes.items():
        for o in regular:
            if task == "pub_4" and o == "u03":
                add(o, "public", task, None, resolved=1)          # self-graded pass, never regraded
            elif task == "pub_5" and o == "u04":
                add(o, "public", task, 1, collision="f" * 32)     # a copy held for review
            else:
                add(o, "public", task, int(o in who))
    for o in regular:
        add(o, "private", "comp_1", int(o in ("ada", "bob")), comp=1)
        add(o, "private", "comp_2", int(o == "bob"), comp=1)
    add("longname", "public", "pub_3", 1)
    add(R.CURATOR_USER, "public", "pub_1", 1)
    add(R.CURATOR_USER, "public", "own_2", 1)
    add("closed", "private", "pub_1", 1)
    add("closed", "private", "comp_1", 1, comp=1)
    add("privonly", "private", "comp_1", 1, comp=1)
    add("u05", "public", "own_2", 0)
    add("u05", "public", "e4b_task_1", 1, klass="gemma-e4b")
    for t in ("own_1", "own_2", "own_3"):
        key = contribution(R.CURATOR_USER, "public")
        con.execute("INSERT INTO tasks(key, instance_id, contribution, task_key, reference_resolved) VALUES(?,?,?,?,?)",
                    (f"{key}|{t}", t, key, t, int(t == "own_1")))
    con.commit()
    con.close()
    return path


class OutputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.store = make_store(root)
        cls.out = root / "out"
        cls.res = R.build(cls.store, cls.out, version="1.2.3", date="2026-12-03", base_url="https://x.test/r", png=False)
        R.build(cls.store, root / "out-b", version="1.2.3", date="2026-12-03", card_style="b", png=False)
        cls.text = {p.relative_to(cls.out).as_posix(): p.read_text(encoding="utf-8")
                    for p in cls.out.rglob("*") if p.is_file()}
        for p in (root / "out-b" / "cards").glob("*.svg"):
            cls.text[f"cards-b/{p.name}"] = p.read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def everything(self):
        return "\n".join(self.text.values())

    def said(self, key):
        texts = ("".join(t.itertext()) for t in ET.fromstring(self.text[key]).iter(NS + "text"))
        return re.sub(r"\s+", " ", " ".join(texts))

    def test_expected_files(self):
        for name in ("CONTRIBUTORS.md", "RARE-FIXES.md", "CITATION.cff", "citation.bib", "index.md",
                     "badges/ada.svg", "cards/ada.svg", "cards/longname.svg", "cards/privonly.svg",
                     f"badges/{R.CURATOR_USER}.svg"):
            self.assertIn(name, self.text)

    def test_numbers_follow_the_shared_rule(self):
        res = self.res
        self.assertEqual(R.counts(res, "gemma-31b", "pub_1"), (1, 12))   # curator and closed team left out
        self.assertEqual(R.counts(res, "gemma-31b", "pub_4"), (0, 11))   # u03 is ungraded
        self.assertEqual(R.counts(res, "gemma-31b", "pub_5"), (0, 11))   # u04's copy is held for review
        ada = R.card_data(res, "ada")
        self.assertEqual((ada["attempts"], ada["comp_attempts"], ada["fixed"], ada["comp_fixed"], ada["rare"],
                          ada["hardest"]), (7, 2, 4, 1, 1, (1, 12)))
        bob = R.card_data(res, "bob")
        self.assertEqual((bob["attempts"], bob["comp_fixed"], bob["rare"], bob["hardest"]), (5, 0, 0, (2, 12)))
        u03 = res["teams"]["user:u03"]["totals"]
        self.assertEqual((u03["ungraded"], u03["fixed"]), (1, 1))
        cur = R.card_data(res, R.CURATOR_USER)
        self.assertEqual((cur["built"], cur["others_ran"], cur["rare"], cur["hardest"]), (3, 1, 0, None))
        self.assertEqual(R.card_data(res, "privonly")["attempts"], 0)
        self.assertEqual(R.card_data(res, "closed")["attempts"], 0)

    def test_competition_tasks_never_appear_in_public_files(self):
        blob = self.everything()
        for bad in ("comp_1", "comp_2", "gemma4-agent-community-ada-private", "ada@example.com"):
            self.assertNotIn(bad, blob)
        self.assertIn("1 of 129 competition tasks fixed", self.text["CONTRIBUTORS.md"])
        bob_line = next(ln for ln in self.text["CONTRIBUTORS.md"].splitlines() if "**Bob Builder**" in ln)
        self.assertNotIn("competition", bob_line)  # bob did not opt in
        self.assertNotIn("Datasets", bob_line)     # no published public copy to link to
        self.assertIn("Datasets: [ada/gemma4-agent-community-ada]", self.text["CONTRIBUTORS.md"])
        self.assertIn("1 of 129 competition tasks", self.said("cards/ada.svg"))
        self.assertNotIn("competition", self.said("cards/bob.svg"))

    def test_rare_fixes_page(self):
        text = self.text["RARE-FIXES.md"]
        self.assertIn("## Gemma 31B", text)
        self.assertIn(r"| pub\_1 | Ada \<Example\> \& Co | 1 | 12 |", text)
        for bad in ("pub_2", "pub_3", "Krijgsman", "own_"):
            self.assertNotIn(bad, text.replace("\\_", "_"))
        self.assertNotIn("E4B", text)  # one team in that class: not compared

    def test_contributors_are_alphabetical_grouped_and_never_ranked(self):
        text = self.text["CONTRIBUTORS.md"]
        self.assertIn("Nobody is ranked.", text)
        self.assertEqual(text.lower().count("rank"), 1)
        sections = re.findall(r"^## (.+)$", text, re.M)
        self.assertEqual(sections, ["Gemma 31B", "Gemma E4B", "Also contributed", "Curator"])
        gemma = text.split("## Gemma 31B")[1].split("## ")[0]
        names = re.findall(r"^- \*\*(.+?)\*\*", gemma, re.M)
        self.assertEqual(names, sorted(names, key=str.casefold))
        self.assertIn("Fewer than 10 teams used this model class", text.split("## Gemma E4B")[1].split("## ")[0])
        rest = text.split("## Also contributed")[1].split("## Curator")[0]
        self.assertIn("Priscilla Private", rest)
        self.assertIn("Closed Model Team", rest)
        curator = text.split("## Curator")[1]
        self.assertIn("3 tasks built", curator)
        self.assertIn("1 with a verified reference fix", curator)
        self.assertNotIn("Jason Krijgsman", text.split("## Curator")[0])
        self.assertIn("1 not yet graded", text)

    def test_zero_stats_are_hidden_and_no_zero_is_accented(self):
        for k in [k for k in self.text if k.endswith(".svg") and "/" in k and k.split("/")[0].startswith("cards")]:
            root = ET.fromstring(self.text[k])
            for el in root.iter():
                if el.get("fill") == R.ACCENT and el.tag in (NS + "text", NS + "tspan"):
                    words = " ".join(el.itertext()).split()
                    self.assertNotIn("0", words, k)
            said = self.said(k)
            self.assertNotRegex(said, r"(^|\s)0(\s|$)", k)
        u01 = self.said("cards/u01.svg")
        self.assertNotIn("RARE FIXES", u01)
        self.assertNotIn("TASKS BUILT", u01)
        self.assertIn("RARE FIXES", self.said("cards/ada.svg"))

    def test_cards_say_the_right_things(self):
        self.assertIn("Hardest fix: 1 in 12 teams fixed it", self.said("cards/ada.svg"))
        self.assertIn("Hardest fix: 1 in 6 teams fixed it", self.said("cards/bob.svg"))
        self.assertIn("Fixed 1 task, each confirmed by the official grader", self.said("cards/u01.svg"))
        self.assertIn("Shared their work with the curator.", self.said("cards/privonly.svg"))
        cur = self.said(f"cards/{R.CURATOR_USER}.svg")
        self.assertIn("CURATOR", cur)
        self.assertNotIn("Hardest", cur)
        self.assertIn("curator", self.text[f"badges/{R.CURATOR_USER}.svg"])
        self.assertIn("Hardest fix", self.said("cards-b/ada.svg"))

    def test_strip_shows_only_shared_public_tasks(self):
        g = next(g for g in ET.fromstring(self.text["cards/ada.svg"]).iter(NS + "g") if g.get("data-ticks"))
        self.assertEqual(g.get("data-ticks"), "5")  # pub_1 to pub_5; never competition tasks
        self.assertNotIn("data-ticks", self.text[f"cards/{R.CURATOR_USER}.svg"])
        self.assertNotIn("data-ticks", self.text["cards/privonly.svg"])

    def test_citation_lists_only_opted_in(self):
        cff = self.text["CITATION.cff"]
        self.assertTrue(cff.startswith("cff-version: 1.2.0"))
        self.assertLess(cff.index("Krijgsman"), cff.index("Ada"))
        self.assertEqual(cff.count("Krijgsman"), 1)  # the curator is not listed twice
        self.assertIn("Maximiliana", cff)
        self.assertIn("Priscilla", cff)
        self.assertNotIn("Bob", cff)
        bib = self.text["citation.bib"]
        self.assertNotIn("Bob", bib)
        self.assertIn("Krijgsman, Jason and", bib)
        self.assertIn("version = {1.2.3}", bib)

    def test_svgs_parse_and_fit(self):
        svgs = [k for k in self.text if k.endswith(".svg")]
        self.assertGreaterEqual(len(svgs), 20)
        for k in svgs:
            self.assertTrue(ET.fromstring(self.text[k]).tag.endswith("svg"), k)
        self.assertIn("Ada &lt;Example&gt; &amp; Co", self.text["cards/ada.svg"])
        for k in [k for k in svgs if k.startswith("cards") and not STYLED.search(k)]:  # cards.py has its own fit tests
            self.assertLess(self.overflow(self.text[k]), 1150, k)

    @staticmethod
    def overflow(svg):
        """Largest right edge of any text, by a generous width guess; also checks the left edge."""
        worst = 0
        for t in ET.fromstring(svg).iter(NS + "text"):
            width = len("".join(t.itertext())) * float(t.get("font-size")) * 0.58
            x = float(t.get("x"))
            anchor = t.get("text-anchor")
            left = x - width if anchor == "end" else x - width / 2 if anchor == "middle" else x
            assert left >= 40, (left, "".join(t.itertext()))
            worst = max(worst, left + width)
        return worst

    def test_card_font_is_embedded_and_styles_differ(self):
        for k in ("cards/ada.svg", "cards-b/ada.svg"):
            self.assertIn("font/woff2;base64,", self.text[k])
            self.assertLess(len(self.text[k]), 60000, k)
        self.assertNotEqual(self.text["cards/ada.svg"], self.text["cards-b/ada.svg"])

    def test_no_email_like_strings_and_no_dashes(self):
        for k, v in self.text.items():
            self.assertIsNone(re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", v), k)
            self.assertNotIn(chr(0x2014), v, k)
            self.assertNotIn(chr(0x2013), v, k)

    def test_index_snippets(self):
        idx = self.text["index.md"]
        self.assertIn("https://x.test/r/badges/ada.svg", idx)
        self.assertIn("https://x.test/r/cards/ada.png", idx)

    def test_founding_marks_in_every_output(self):
        ledger = json.loads((self.store.parent / "founding.json").read_text(encoding="utf-8"))
        owners = [g["owner"] for g in ledger["founders"]]
        self.assertNotIn(R.CURATOR_USER, owners)
        self.assertEqual(len(owners), 15)  # every other contributor, all on one version time
        self.assertEqual(owners[:3], ["ada", "bob", "closed"])  # a tie goes by Kaggle username
        text = self.text["CONTRIBUTORS.md"]
        self.assertIn("marked as founding contributors", text)
        self.assertIn("[ada](https://www.kaggle.com/ada), founding contributor)", text)
        self.assertNotIn("founding", text.split("## Curator")[1])
        self.assertIn("founding contributor", self.text["badges/ada.svg"])
        self.assertIn("curator", self.text[f"badges/{R.CURATOR_USER}.svg"])
        self.assertIn("FOUNDING CONTRIBUTOR", self.said("cards/ada.svg"))
        for style in ("tiles", "night", "hero"):
            self.assertIn("FOUNDING CONTRIBUTOR", self.said(f"cards/ada-{style}.svg"))
            self.assertNotIn("FOUNDING", self.said(f"cards/{R.CURATOR_USER}-{style}.svg"))

    @unittest.skipIf(R.png_problem(), "resvg or the Manrope font file not available")
    def test_png_copies(self):
        out = Path(self.tmp.name) / "png"
        (out / "cards").mkdir(parents=True)
        (out / "badges").mkdir()
        (out / "cards" / "ada.svg").write_text(self.text["cards/ada.svg"], encoding="utf-8")
        for name in ("ada", "bob"):
            (out / "badges" / f"{name}.svg").write_text(self.text["badges/ada.svg"], encoding="utf-8")
        items = [(out / "cards" / "ada.svg", 1), (out / "badges" / "ada.svg", 2), (out / "badges" / "bob.svg", 2)]
        self.assertEqual(R.write_pngs(items, R.find_resvg()), 3)
        self.assertEqual(R.png_size(out / "cards" / "ada.png"), (1200, 630))
        w = int(re.search(r'width="(\d+)"', self.text["badges/ada.svg"]).group(1))
        self.assertEqual(R.png_size(out / "badges" / "bob.png"), (2 * w, 40))


# ----------------------------------------------------------------------------- founding contributors

def people_at(times):
    """owner -> person with that first version time (None: no known time)."""
    return {o: person(o, first_time=t or "") for o, t in times.items()}


class FoundingTest(unittest.TestCase):
    def test_slot_count_is_a_parameter_of_fifty(self):
        self.assertEqual(R.FOUNDING_SLOTS, 50)

    def test_earliest_first_capped_and_ties_by_username(self):
        times = {f"p{i:02d}": f"2026-11-{1 + i // 3:02d}T00:00:00Z" for i in range(60)}
        times.update({"zz-early": "2026-10-01T00:00:00Z", "aa-late": "2026-12-30T00:00:00Z", "notime": None})
        grants = R.founding(people_at(times), given="2026-12-03")
        self.assertEqual(len(grants), R.FOUNDING_SLOTS)
        self.assertEqual([g["slot"] for g in grants], list(range(1, 51)))
        owners = [g["owner"] for g in grants]
        self.assertEqual(owners[:4], ["zz-early", "p00", "p01", "p02"])  # by time, then by username
        self.assertEqual(owners[-1], "p48")
        self.assertNotIn("aa-late", owners)
        self.assertNotIn("notime", owners)
        self.assertEqual(R.founding(people_at({"notime": None, "a": "2026-12-01"}))[-1]["owner"], "notime")

    def test_curator_never_takes_a_slot(self):
        people = people_at({R.CURATOR_USER: "2026-01-01T00:00:00Z", "ada": "2026-11-02T00:00:00Z",
                            "bob": "2026-11-03T00:00:00Z", "cy": "2026-11-04T00:00:00Z"})
        grants = R.founding(people, slots=2)
        self.assertEqual([(g["owner"], g["slot"]) for g in grants], [("ada", 1), ("bob", 2)])
        flagged = dict(people, other=person("other", first_time="2026-01-01T00:00:00Z", curator=True))
        self.assertNotIn("other", [g["owner"] for g in R.founding(flagged, slots=5, curator="")])

    def test_a_slot_is_never_taken_away(self):
        ledger = [{"owner": "late", "slot": 1, "first_time": "2026-12-20T00:00:00Z", "given": "2026-12-21"},
                  {"owner": "gone", "slot": 2, "first_time": "2026-12-21T00:00:00Z", "given": "2026-12-21"}]
        people = people_at({"early1": "2026-11-01T00:00:00Z", "early2": "2026-11-02T00:00:00Z",
                            "early3": "2026-11-03T00:00:00Z", "late": "2026-12-31T00:00:00Z"})
        grants = R.founding(people, ledger, slots=3, given="2026-12-22")
        self.assertEqual([(g["owner"], g["slot"]) for g in grants], [("late", 1), ("gone", 2), ("early1", 3)])
        self.assertEqual(grants[0]["given"], "2026-12-21")  # earlier grants stay exactly as they were
        self.assertEqual(R.founding(people, grants, slots=3), grants)  # stable on the next run
        self.assertEqual(R.founding({}, grants, slots=1), grants)    # a smaller cap removes nobody

    def test_ledger_round_trip_and_build_keeps_grants(self):
        with tempfile.TemporaryDirectory() as d:
            store = make_store(d)
            ledger = Path(d) / "kept" / "founding.json"
            R.write_ledger(ledger, [{"owner": "zzz-earlier", "slot": 1, "first_time": "", "given": "2026-12-01"}])
            res = R.build(store, Path(d) / "out", date="2026-12-03", png=False, ledger=ledger)
            founders = R.read_ledger(ledger)
            self.assertEqual(founders[0]["owner"], "zzz-earlier")    # not in this store, still kept
            self.assertEqual(len(founders), 16)
            self.assertEqual(res["people"]["ada"]["founding"], 2)
            self.assertIsNone(res["people"][R.CURATOR_USER]["founding"])
            self.assertTrue(R.card_data(res, "ada")["founding"])
            self.assertFalse((Path(d) / "founding.json").exists())  # the ledger named was used

    def test_first_time_survives_a_newer_upload(self):
        with tempfile.TemporaryDirectory() as d:
            store = make_store(d)
            con = sqlite3.connect(store)
            con.execute("INSERT INTO fingerprints VALUES(?,?,?,?)", ("f" * 32, "bob", "2026-10-05T00:00:00Z", "bob/x"))
            con.commit()
            con.close()
            people = R.read_store(store)["contributors"]
            self.assertEqual(people["bob"]["first_time"], "2026-10-05T00:00:00Z")
            self.assertEqual(people["ada"]["first_time"], "2026-11-01T00:00:00Z")


class SpotlightTest(unittest.TestCase):
    RANKING = ("rank", "top ", "best", "leader", "place", "percentile", "#", "highest", "winner", "1st", "2nd",
               "3rd", "ahead", "beat")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = make_store(self.tmp.name)
        con = sqlite3.connect(self.store)
        con.execute("UPDATE contributions SET version_time='2026-12-05T10:00:00Z' WHERE owner IN ('u05', 'bob')")
        con.commit()
        con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def draft(self, since):
        path = R.spotlight(self.store, since)
        return path, path.read_text(encoding="utf-8")

    def entries(self, text):
        return [ln for ln in text.splitlines() if ln.startswith("- ")]

    def test_new_contributors_only_alphabetical_with_founding_tag(self):
        path, text = self.draft("2026-12-04")
        self.assertEqual(path, self.store.resolve().parent / "spotlight-2026-12-04.md")
        lines = self.entries(text)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("- **Bob Builder** ([bob](https://www.kaggle.com/bob), founding contributor)"))
        self.assertTrue(lines[1].startswith("- **Uma Udo**"))
        self.assertIn("fixed a task that 1 in 6 teams fixed.", lines[0])  # bob's hardest fix
        self.assertIn("Founding contributors are the first 50", text)
        self.assertFalse((self.store.parent / "founding.json").exists())  # only the draft is written

    def test_highlights_are_facts_never_ranks_or_task_names(self):
        _, text = self.draft("2026-10-01")
        lines = self.entries(text)
        names = [re.match(r"- \*\*(.+?)\*\*", ln).group(1) for ln in lines]
        self.assertEqual(names, sorted(names, key=str.casefold))  # alphabetical, whatever the numbers
        self.assertEqual(len(lines), 15)
        self.assertNotIn("Jason Krijgsman", text)                 # the curator is outside every highlight
        ada = next(ln for ln in lines if "Ada" in ln)
        self.assertIn("fixed 1 task that at most 1 in 10 teams fixed.", ada)
        self.assertIn("shared their work with the dataset.", next(ln for ln in lines if "Priscilla" in ln))
        body = "\n".join(lines).lower()
        for word in self.RANKING:
            self.assertNotIn(word, body, word)
        for task in ("comp_1", "comp_2", "pub_1", "pub_3", "own_1", "own_2", "e4b_task_1"):
            self.assertNotIn(task, text.replace("\\_", "_"))
        self.assertNotIn(chr(0x2014), text)
        self.assertNotIn(chr(0x2013), text)

    def test_nobody_new(self):
        _, text = self.draft("2026-12-06")
        self.assertIn("No new contributors since 2026-12-06.", text)
        with self.assertRaises(ValueError):
            R.spotlight(self.store, "yesterday")

    def test_command_line(self):
        out = Path(self.tmp.name) / "drafts" / "update.md"
        R.main(["--store", str(self.store), "--spotlight", "2026-12-04", "--draft", str(out)])
        self.assertIn("Uma Udo", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
