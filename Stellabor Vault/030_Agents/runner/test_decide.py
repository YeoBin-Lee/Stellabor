"""Decisions: reading 'Decision needed' from reports, the queue, answers, and closed files. No model calls."""
import pathlib, tempfile, unittest
from unittest import mock
import dash_api, server, stellabor_decide as X, stellabor_sched

REPORT = """## Synthesis
M1 is met.

## Decision needed
- **Covariate model**: eGFR or CrCl?
  - eGFR is in both studies
1. Drop subject 12?
- none

## Next
- fit the model
"""


class Extract(unittest.TestCase):
    def test_section(self):
        self.assertEqual(X.extract(REPORT), ["Covariate model: eGFR or CrCl?", "Drop subject 12?"])

    def test_nothing(self):
        for t in ("", "## Decision needed\n- none", "## Decision needed\nNone.\n", "**Decision needed**: none", "## Decision needed\n\n## Next\n- a", "No decision needed today"):
            self.assertEqual(X.extract(t), [], t)

    def test_inline_and_variants(self):
        self.assertEqual(X.extract("Done. **Decision needed**: choose the model."), ["choose the model."])
        self.assertEqual(X.extract("**Decisions needed:**\n- A?\n- B?"), ["A?", "B?"])
        self.assertEqual(X.extract("### 3. Decision needed\n* A?"), ["A?"])
        self.assertEqual(X.extract("Decision needed: send the draft?"), ["send the draft?"])
        self.assertEqual(len(X.extract("## Decision needed\n" + "\n".join("- q%d" % i for i in range(30)))), X.MAX_PER_RUN)


    def test_long_question_keeps_whole_sentences(self):
        q = "Should the hub note be filled in? " + "The goal does not require it. " * 40
        got = X.extract("## Decision needed\n- " + q)[0]
        self.assertLessEqual(len(got), 900); self.assertTrue(got.endswith(".")); self.assertNotIn("…", got)
        self.assertEqual(X.extract("## Decision needed\n- " + "x" * 2000)[0][-1], "…")


class Queue(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.v = pathlib.Path(self.t.name)
        self.p = mock.patch.object(X, "VAULT", self.v); self.p.start()
        (self.v / "010_Research/PK").mkdir(parents=True)

    def tearDown(self):
        self.p.stop(); self.t.cleanup()

    def test_collect_and_answer(self):
        self.assertEqual(X.collect(REPORT, "PK", "010_Research/PK/notes/a.md"), 2)
        self.assertEqual(X.collect(REPORT, "PK"), 0)                    # still open: not added twice
        self.assertEqual(X.collect(REPORT, "Other"), 2)
        a = X.items()[0]
        self.assertEqual((a["project"], a["title"], a["source"]), ("PK", "Covariate model: eGFR or CrCl?", "010_Research/PK/notes/a.md"))
        r = X.answer(a["id"], "eGFR\n# not a heading", "010_Research/PK")
        self.assertEqual(r["saved"], "010_Research/PK/decisions.md")
        self.assertIn("**eGFR # not a heading**", (self.v / r["saved"]).read_text(encoding="utf-8"))
        self.assertEqual(len(X.items()), 3)
        with self.assertRaises(X.DecideError): X.answer(a["id"], "again")

    def test_own_lines_and_dismiss(self):
        (self.v / "000_Home").mkdir(); (self.v / X.QUEUE).write_text("# Queue\n- [ ] Ask the PI\n- [x] old\n- [ ] [2026-01-02] (PK) b\n", encoding="utf-8")
        i = X.items(); self.assertEqual([x["title"] for x in i], ["Ask the PI", "b"])
        self.assertEqual(X.answer(i[0]["id"], "", "010_Research/PK")["saved"], "")
        self.assertFalse((self.v / "010_Research/PK/decisions.md").exists())


class Closed(unittest.TestCase):
    def test_hidden_and_outside(self):
        with tempfile.TemporaryDirectory() as t:
            v = pathlib.Path(t) / "Vault"; o = pathlib.Path(t) / "Vault-old"
            (v / "a").mkdir(parents=True); o.mkdir(); (o / "x.md").write_text("x"); (v / "a/.stellabor_settings.json").write_text("{}"); (v / "a/ok.md").write_text("ok")
            with mock.patch.object(dash_api, "VAULT", v), mock.patch.object(server, "VAULT", v):
                self.assertIsNone(dash_api.safe_path("a/.stellabor_settings.json")); self.assertIsNotNone(dash_api.safe_path("a/ok.md"))
                self.assertIsNone(server.read_vault_file("../Vault-old/x.md")); self.assertEqual(server.read_vault_file("a/ok.md"), "ok")

    def test_real_dates_only(self):
        for d in ("2026-13-40", "2026-02-30", "x"):
            with self.assertRaises(stellabor_sched.SchedError): stellabor_sched._clean({"title": "a", "date": d})


if __name__ == "__main__":
    unittest.main()
