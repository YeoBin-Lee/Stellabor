"""AI-style warnings (ai_tells): catches what it should and leaves human text and technical terms alone."""
import os as _os; _os.environ["STELLABOR_NO_CLAUDE"] = "1"; _os.environ["STELLABOR_NO_CONNECTOR"] = "1"
import unittest
import ai_tells as A
import stellabor_manuscript as M


def kinds(t, lang="en"):
    return {f["kind"] for f in A.check_para(t, 0, 1, lang)}


class AiTellsTest(unittest.TestCase):
    def test_leak_always_flagged(self):
        self.assertIn("Chat leftovers", kinds("Clearance was 4 L/h [oaicite:3] in adults."))
        self.assertIn("Chat leftovers", kinds("Certainly! Here is the revised paragraph for your Methods."))
        self.assertIn("Chat leftovers", kinds("The dose was [insert dose here] mg."))

    def test_marker_cluster_warns_single_does_not(self):
        self.assertIn("AI-style words", kinds("We delve into the intricate interplay of clearance and age."))
        self.assertNotIn("AI-style words", kinds("We examine the intricate interplay of clearance and age."))

    def test_pivotal_trial_is_technical(self):
        self.assertEqual(A.markers("The pivotal trial enrolled 300 patients."), [])
        self.assertEqual(A.markers("This pivotal finding showcases the model."), ["pivotal", "showcases"])

    def test_stock_phrase_is_info_and_cluster_warns(self):
        f = A.check_para("It is important to note that clearance fell.", 0, 1)
        self.assertEqual([x["sev"] for x in f if x["kind"] == "Stock phrase"], ["info"])
        heavy = ("Our results underscore the pivotal role of exposure, highlighting the need for dose review. "
                 "This sheds light on intricate mechanisms.")
        self.assertIn("AI-style cluster", kinds(heavy))

    def test_participle_tail_and_dashes(self):
        self.assertIn("Participle tail", kinds("Exposure rose twofold, highlighting the role of CYP3A4."))
        self.assertNotIn("Participle tail", kinds("Exposure rose twofold, reflecting reduced clearance."))
        self.assertNotIn("Too many dashes", kinds("Doses of 5–10 mg — the usual range — were used."))
        self.assertIn("Too many dashes", kinds("A — b — c — d were all tested here in the study."))

    def test_korean(self):
        self.assertEqual(kinds("Clearance fell with age."), set())

    def test_density_in_analyze_and_report(self):
        doc = {"paras": [{"i": 0, "page": 1, "text": "We delve into the intricate role of exposure. The model showcases pivotal insights across sites."},
                         {"i": 1, "page": 1, "text": "Clearance was lower in children than in adults. The dose was 5 mg."}]}
        res = M.analyze(doc)
        self.assertGreater(res["metrics"]["ai"]["per_1k"], 1.0)
        self.assertIn("AI-style warnings", M.report_md("t", doc, res))

    def test_prompt_rule_in_revise_prompt(self):
        self.assertIn("{ai_rule}", M.REVISE)
        self.assertIn("pivotal trial", A.PROMPT_RULE)


if __name__ == "__main__":
    unittest.main()
