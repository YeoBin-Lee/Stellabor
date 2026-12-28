"""Evidence check: blocks "done" without results and verified=True without a source."""
import os as _os; _os.environ["STELLABOR_NO_CONNECTOR"] = "1"   # tests never call the real Google connector (claude)
import json, pathlib, subprocess, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import evidence_gate as eg
import runner
from test_runner_guard import TempVault


def write(root, rel, text):
    p = pathlib.Path(root) / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(text.encode("utf-8"))


class ParseTest(unittest.TestCase):
    def test_mentions_and_line_claims(self):
        t = ("- ✅ G1 `code/check/model_g1.py` (426 lines) · result [[261020_report]]\n"
             "- `verified=True`, `ASYM._PS`, `np.mean` and `0.304` are not paths · neither is the pattern `notes/*.md`\n"
             "- edited `pkg/physiology.py:234`")
        paths = [p for p, _ in eg.mentions(t)]
        self.assertEqual(paths, ["code/check/model_g1.py", "261020_report.md", "pkg/physiology.py"])
        self.assertEqual(eg.line_claims(t), [("code/check/model_g1.py", 426)])

    def test_done_claims_skip_already_unverified(self):
        txt = "| G1 | ✅ done | `x/g1p.py` |\n| G2 | ⏳ unverified | `x/g1p.py` |\n| G3 | ✅ | `y.py` |"
        self.assertEqual([p for p, _ in eg.done_claims(txt, {"x/g1p.py"})], ["x/g1p.py"])


class CheckTest(unittest.TestCase):
    def repo(self, d):
        g = eg.run_git(d)
        for a in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["config", "core.autocrlf", "false"]):
            g(a)
        return g

    def test_path_g1p_case(self):
        """Claims 426 lines but has 246, no result CSV, link to a missing report -> all three are caught."""
        with tempfile.TemporaryDirectory() as d:
            g = self.repo(d); root = "010_Research/P"
            write(d, root + "/P.md", "# P\n"); g(["add", "."]); g(["commit", "-q", "-m", "init"])
            write(d, root + "/code/check/model_g1.py", "x = 1\n" * 246)
            texts = {"Computation Analyst · run": "✅ done `code/check/model_g1.py` (426 lines), result `code/check/g1_results.csv`"}
            res = eg.check(texts, [root + "/code/check/model_g1.py"], d, root, root + "/notes/_collab", git=g)
            self.assertEqual([x["path"] for x in res["missing"]], ["code/check/g1_results.csv"])
            self.assertTrue(res["missing"][0]["done"])
            self.assertEqual(res["lines"], [{"path": root + "/code/check/model_g1.py", "claim": 426, "real": 246, "src": "Computation Analyst · run"}])
            self.assertEqual(res["noexec"], [root + "/code/check/model_g1.py"])
            self.assertEqual(eg.n_issues(res), 3)
            rep = eg.report(res, "t")
            self.assertIn("claimed 426 lines / actual 246 lines", rep); self.assertIn("No evidence of a run", rep)

    def test_result_file_clears_noexec_and_close_count_passes(self):
        with tempfile.TemporaryDirectory() as d:
            root = "010_Research/P"
            write(d, root + "/a.py", "x\n" * 100); write(d, root + "/out/a.csv", "a,b\n")
            res = eg.check({"m": "`a.py` (102 lines) · `out/a.csv`"}, [root + "/a.py", root + "/out/a.csv"], d, root, "", git=None)
            self.assertEqual(eg.n_issues(res), 0); self.assertEqual(res["found"], 2)

    def test_admet_verified_true_only_new_lines(self):
        """Leaves earlier verified=True alone and catches only new ones."""
        with tempfile.TemporaryDirectory() as d:
            g = self.repo(d); root = "010_Research/A"; f = root + "/pkg/physiology.py"
            write(d, f, 'a = Ref(1, verified=True)\nb = Ref(2, verified=False)\n'); g(["add", "."]); g(["commit", "-q", "-m", "init"])
            write(d, f, 'a = Ref(1, verified=True)\nb = Ref(2, verified=True)\n')
            res = eg.check({}, [f], d, root, "", git=g)
            self.assertEqual([x["line"] for x in res["verified"]], ["b = Ref(2, verified=True)"])
            write(d, root + "/new.py", "c = Ref(3, verified=True)\n")                     # a new file counts as new throughout
            res = eg.check({}, [f, root + "/new.py"], d, root, "", git=g)
            self.assertEqual(len(res["verified"]), 2)

    def test_bare_name_resolves_anywhere_in_vault(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "050_Reports/261022_check.md", "x")
            res = eg.check({"m": "source [[261022_check]] · [[050_Reports/261022_check]] · [[missing-note]]"}, [], d, "010_Research/P", "", git=None)
            self.assertEqual([x["path"] for x in res["missing"]], ["missing-note.md"]); self.assertEqual(res["found"], 2)


class CollabGateTest(unittest.TestCase):
    """In a team cycle the check reaches the synthesis prompt, and a repeated "done" leaves a warning in the milestones."""

    def setUp(self):
        self.tv = TempVault(self); self.calls = []
        v = self.tv.vault; P = v / "010_Research" / "P"
        def fake(prompt, on_step, timeout=1800, model=None, meta=None, readonly=False):
            self.calls.append(prompt)
            if " · design]" in prompt:
                return "## Cycle goals, milestones and assignments\n- G1"
            if " · run]" in prompt and (meta or {}).get("agent") == "Computation Analyst":
                (P / "code").mkdir(exist_ok=True)
                (P / "code" / "g1p.py").write_text("x = 1\n" * 246, encoding="utf-8")
                return "✅ G1 done: `010_Research/P/code/g1p.py` (426 lines), result `010_Research/P/code/g1p.csv`"
            if " · synthesis]" in prompt:
                (P / runner.MILESTONE).write_text("| G1 | ✅ done | `code/g1p.py` |\n", encoding="utf-8")
                return "G1 ✅ achieved (`code/g1p.py`)"
            return "result text"
        for name, val in (("dispatch_claude_stream", fake), ("_commit_deliverable", lambda *a, **k: "r1"), ("gather", lambda *a: "")):
            p = mock.patch.object(runner, name, val); p.start(); self.addCleanup(p.stop)

    def job(self, **kw):
        return dict(self.tv.read("jobs.json")["jobs"][0], **kw)

    def test_gate_feeds_synthesis_and_flags_milestone(self):
        self.assertTrue(runner.run_job(self.job(), {}, runner.load_projects()))
        synth = next(c for c in self.calls if " · synthesis]" in c)
        self.assertIn("[Runner evidence check: must be applied]", synth)
        self.assertIn("claimed 426 lines / actual 246 lines", synth)
        P = self.tv.vault / "010_Research" / "P"
        gate = next((P / "notes" / "_collab").glob("*_evidence_check.md")).read_text(encoding="utf-8")
        self.assertIn("g1p.csv", gate); self.assertIn("No evidence of a run", gate); self.assertIn("Re-check after synthesis", gate)
        ms = (P / runner.MILESTONE).read_text(encoding="utf-8")
        self.assertIn("[!warning] Runner evidence check", ms); self.assertIn("g1p.py", ms.split("[!warning]")[1])
        note = next((P / "notes").glob("*_auto.md")).read_text(encoding="utf-8")
        self.assertIn("## Evidence check (runner)", note); self.assertIn("### Re-check after synthesis", note)

    def test_gate_can_be_turned_off(self):
        runner.run_job(self.job(evidence_gate=False), {}, runner.load_projects())
        synth = next(c for c in self.calls if " · synthesis]" in c)
        self.assertNotIn("Runner evidence check", synth)
        self.assertFalse(list((self.tv.vault / "010_Research" / "P" / "notes" / "_collab").glob("*_evidence_check.md")))


if __name__ == "__main__":
    unittest.main()
