"""Manuscript check: sentence splitting, rules, PDF and Word reading, reports, HTTP. Never calls claude (STELLABOR_NO_CLAUDE)."""
import os as _os; _os.environ["STELLABOR_NO_CLAUDE"] = "1"; _os.environ["STELLABOR_NO_CONNECTOR"] = "1"
import base64, http.client, http.server, json, os, pathlib, tempfile, threading, time, unittest
from unittest import mock

os.environ.setdefault('STELLABOR_AUTH_DIR', tempfile.mkdtemp(prefix='stellabor_auth_test_'))
import auth
import stellabor_manuscript as M
from server import Handler


def kinds(s):
    return {g["kind"] for g in M.check_sentence(s, 0, 0, 1, {"defined": set(), "seen": set()})}


class SentenceTest(unittest.TestCase):
    def test_split_keeps_abbreviations_and_decimals(self):
        t = "Smith et al. reported a 2.5 mg dose (see Fig. 3). The AUC rose, e.g. in group B. Next one here."
        self.assertEqual(M.sentences(t), ["Smith et al. reported a 2.5 mg dose (see Fig. 3).",
                                          "The AUC rose, e.g. in group B.", "Next one here."])

    def test_split_after_superscript_citation(self):
        self.assertEqual(M.sentences("They update the neighborhood.1−3,36 They often fail."),
                         ["They update the neighborhood.1−3,36", "They often fail."])

    def test_prose_filter(self):
        self.assertFalse(M.is_prose("Chemprop: A Machine Learning Package for Chemical Property Prediction"))
        self.assertFalse(M.is_prose("2024, 64, 9-17 12 34 56 78 90"))
        self.assertTrue(M.is_prose("The clearance was lower in children than in adults."))


class RuleTest(unittest.TestCase):
    """Rules catch what they should and leave good sentences alone."""

    def test_screenshot_patterns(self):
        self.assertIn("Noun stack", kinds("We built a horror movie soundtrack generator for this task."))
        self.assertIn("Dropped 'that'", kinds("Our results show the model is stable across doses."))
        self.assertIn("Things acting like people", kinds("The function swallows the error without a message."))
        self.assertIn("Subject-verb distance", kinds("The model that we trained on the large pooled data set from three hospitals in two countries was stable."))

    def test_academic_rules(self):
        self.assertIn("Nominalization", kinds("We performed an analysis of the plasma data."))
        self.assertIn("Emphasis without a number", kinds("Exposure was significantly higher in the elderly group."))
        self.assertNotIn("Emphasis without a number", kinds("Exposure was significantly higher (ratio 1.4, p = 0.01)."))
        self.assertIn("Stacked hedges", kinds("This may possibly suggest that the effect could be relatively small."))
        self.assertIn("Long sentence", kinds(" ".join(["word"] * 35) + " is long."))

    def test_verbs_are_not_nouns(self):
        hits = [g["hit"] for g in M.check_sentence("The software package Chemprop implements the D-MPNN design.", 0, 0, 1,
                                                   {"defined": set(), "seen": set()}) if g["kind"] == "Noun stack"]
        self.assertEqual(hits, [])                                         # three (software package Chemprop) is below the threshold
        hits = [g["hit"] for g in M.check_sentence("Further, we incorporate various uncertainty quantification methods.", 0, 0, 1,
                                                   {"defined": set(), "seen": set()}) if g["kind"] == "Noun stack"]
        self.assertEqual(hits, ["various uncertainty quantification methods"])   # the verb incorporate is left out
        self.assertNotIn("Noun stack", kinds("Chemprop often generates accurate models without extra features."))
        self.assertNotIn("Noun stack", kinds("We map the molecular graph using RDKit tools."))

    def test_clean_sentences_pass(self):
        for s in ("Clearance was 4.2 L/h in adults.", "We measured plasma levels at six time points.",
                  "Our results show that the model is stable across doses.", "Patients suffered from nausea after the first dose."):
            self.assertEqual(kinds(s) - {"Passive voice"}, set(), s)

    def test_acronym_defined_once(self):
        st = {"defined": set(), "seen": set()}
        a = M.check_sentence("Area under the curve (AUCX) increased.", 0, 0, 1, st)
        b = M.check_sentence("The AUCX was stable.", 1, 0, 1, st)
        c = M.check_sentence("The QWZ was stable. The QWZ rose.", 2, 0, 1, st)
        self.assertEqual([g for g in a + b if g["kind"] == "Undefined acronym"], [])
        self.assertEqual(len([g for g in c if g["kind"] == "Undefined acronym"]), 1)


class KoreanTest(unittest.TestCase):
    def test_other_scripts_are_skipped(self):
        self.assertFalse(M.is_english("\u4eca\u65e5\u306f\u5929\u6c17\u304c\u826f\u3044\u3067\u3059\u306d")); self.assertTrue(M.is_english("We analyzed the data."))


class TraceTest(unittest.TestCase):
    SRC = "We included 173,022 reports. AUROC was 0.812 (95% CI 0.80-0.83). Recall was 0.38."

    def test_found_rounded_and_percent(self):
        self.assertEqual(M.trace_numbers("Of 173,022 reports, AUROC was 0.81; recall was 38%.", [self.SRC]), [])

    def test_missing_number_flagged(self):
        miss = M.trace_numbers("AUROC was 0.91 in 180,000 reports (Table 3) [12].", [self.SRC])
        self.assertEqual([x["num"] for x in miss], ["0.91", "180,000"])   # table and citation numbers are not counted

    def test_citation_year_and_small_counts_ignored(self):
        self.assertEqual(M.trace_numbers("Smith et al. 2020 used 3 models (95% CI).", [self.SRC]), [])


class WritingRuleTest(unittest.TestCase):
    """Writing rules go into runner prompts, and manuscript jobs get the manuscript rule as well."""

    def test_rule_in_all_builders(self):
        import runner
        job = {"title": "t", "prompt": "p"}
        self.assertIn(runner.WRITING_RULE, runner.build_prompt(job, ""))
        self.assertNotIn(runner.PAPER_RULE, runner.build_prompt(job, ""))
        self.assertIn(runner.PAPER_RULE, runner.build_prompt(dict(job, paper=True), ""))
        self.assertNotIn(runner.WRITING_RULE, runner.build_prompt(dict(job, readable=False), ""))
        self.assertIn(runner.WRITING_RULE, runner.build_prompt_return("t", "b"))
        self.assertIn(runner.WRITING_RULE, runner.build_prompt_exec("t", "b"))
        self.assertNotIn("keep it brief, essentials only", runner.build_prompt_return("t", "b"))   # no pressure to be "short and dense"

    def test_guide_exists(self):
        self.assertIn("Strength of claims", M._guide()); self.assertIn("First-screen", M._guide()); self.assertIn("leading journal", M.PROMPT)


class SpiderAgentTest(unittest.TestCase):
    """The Manuscript Spider is registered as a Stellabor member, and checks report under its name."""

    def test_registered_with_profile(self):
        ag = json.loads((pathlib.Path(M.HERE) / "agents.json").read_text(encoding="utf-8"))["agents"]
        me = [a for a in ag if a["id"] == M.AGENT]
        self.assertEqual(len(me), 1); self.assertEqual(me[0]["team"], "QA Team")

    def test_job_notifies_as_spider(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        f = pathlib.Path(d.name) / "draft.md"; f.write_text("We performed an analysis of the data.", encoding="utf-8")
        ev = []
        with mock.patch.object(M, "OUT", pathlib.Path(d.name) / "out"):
            jid = M.start(f, llm=False, notify=lambda s, t, p: ev.append((s, t)))
            for _ in range(50):
                if M.job(jid)["state"] != "running":
                    break
                time.sleep(0.1)
        self.assertEqual(ev[0][0], "working"); self.assertEqual(ev[-1][0], "done")
        self.assertIn("Reading load", ev[-1][1])


class ReviseTest(unittest.TestCase):
    def test_revise_keeps_numbers_and_reports_new_ones(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        f = pathlib.Path(d.name) / "draft.md"
        f.write_text("We performed an analysis of 173,022 reports. AUROC was 0.81.", encoding="utf-8")
        ev = pathlib.Path(d.name) / "results.md"; ev.write_text("173,022 reports; AUROC 0.812.", encoding="utf-8")
        fake = "=== REVISED ===\n[[P0]] We analyzed 173,022 reports. AUROC was 0.81, and recall was 0.66.\n=== CHANGES ===\n- P0: noun back to verb"
        with mock.patch.object(M, "_claude_stream", return_value=(fake, 0.12)) as c:
            r = M.revise(f, [ev], model="haiku")
        self.assertIn("Manuscript writing guide", c.call_args[0][0])                          # the guide goes into the prompt
        self.assertIn("[[P0]] We performed", c.call_args[0][0])                       # sent with paragraph numbers
        self.assertEqual([x["num"] for x in r["new_numbers"]], ["0.66"])              # catches a new number that is not in the evidence
        self.assertTrue(pathlib.Path(d.name, "draft_revised.md").exists())
        log = pathlib.Path(d.name, "draft_changes.md").read_text(encoding="utf-8")
        self.assertIn("New numbers in the rewritten text: 1", log); self.assertIn("noun back to verb", log)

    def test_bad_format_raises(self):
        with mock.patch.object(M, "_claude_stream", return_value=("no markers here", 0.0)):
            with self.assertRaises(M.ManuscriptError):
                M.revise_text("We analyzed data.\n\nWe measured it.", ())

    def test_parse_streaming(self):
        part = "=== REVISED ===\n[[P2]] We analyzed the data.\n[[P3]] =\n[[P5]] Clearance was hig"
        done, cur, partial, ch = M.parse_revised(part)
        self.assertEqual(done, {2: "We analyzed the data.", 3: None}); self.assertEqual((cur, partial), (5, "Clearance was hig"))
        done, cur, _, ch = M.parse_revised(part + "her.\n=== CHANGES ===\n- P2: x")
        self.assertEqual((done[5], cur, ch), ("Clearance was higher.", None, "- P2: x"))

    def test_live_progress_through_job(self):
        """What the dashboard sees: manuscript -> rule checks (early) -> paragraphs arriving one by one (live, seq) -> finished."""
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        f = pathlib.Path(d.name) / "draft.md"
        f.write_text("We performed an analysis of the data.\n\nClearance was 4.2 L/h in adults.", encoding="utf-8")
        seen = []

        def fake_stream(prompt, model, on_text=None, timeout=0, on_think=None):
            on_think and on_think(120)
            full = "=== REVISED ===\n[[P0]] We analyzed the data.\n[[P1]] =\n=== CHANGES ===\n- P0: nominalization"
            for k in (30, 50, len(full)):
                time.sleep(0.3); on_text(full[:k]); seen.append(dict(M.job(jid)))
            return full, 0.01
        with mock.patch.object(M, "OUT", pathlib.Path(d.name) / "out"), mock.patch.object(M, "_claude_stream", side_effect=fake_stream):
            jid = M.start(f, llm=False, rewrite=True)
            for _ in range(80):
                j = M.job(jid, 0, True)
                if j["state"] != "running":
                    break
                time.sleep(0.1)
        self.assertEqual(j["state"], "done", j.get("error"))
        self.assertEqual(len(j["doc"]), 2)
        self.assertEqual(j["live"]["0"]["new"], "We analyzed the data."); self.assertIsNone(j["live"]["1"]["new"])
        self.assertEqual(j["result"]["changed"], {"0": "We analyzed the data."})
        self.assertTrue(any(s.get("cur") == 0 for s in seen))                     # reports the paragraph being written
        self.assertEqual(M.job(jid, j["seq"])["live"], {})                         # only what changed after since


class FileTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup)
        self.dir = pathlib.Path(self.d.name)

    def test_docx_and_report(self):
        import docx
        doc = docx.Document()
        doc.add_paragraph("Our results show the horror movie soundtrack generator performed an analysis of the data.")
        doc.add_paragraph("Clearance was 4.2 L/h in adults.")
        f = self.dir / "draft.docx"; doc.save(str(f))
        out = M.review(f, llm=False, out_dir=self.dir / "out")
        self.assertEqual(out["kind"], "docx")
        self.assertGreaterEqual(out["metrics"]["sentences"], 2)
        got = {c["kind"] for c in out["summary"]}
        self.assertTrue({"Noun stack", "Nominalization"} <= got, got)
        md = pathlib.Path(self.dir / "out").glob("*_draft_check.md").__next__().read_text(encoding="utf-8")
        self.assertIn("type: deliverable", md); self.assertIn("Reading load", md); self.assertNotIn("# Claude mock review", md)

    def test_pdf_dehyphenation_and_blocks(self):
        self.assertEqual(M._dehyphenate("evalu‑\nate the model"), "evaluate the model")
        blocks = M._pdf_blocks("1. Introduction\nThis is a long first line of a paragraph that goes on\nand ends here.\n\nSecond paragraph text.")
        self.assertEqual(blocks[0], "1. Introduction")
        self.assertIn("goes on and ends here.", blocks[1])

    def test_rejects_unknown_type(self):
        f = self.dir / "a.exe"; f.write_bytes(b"x")
        with self.assertRaises(M.ManuscriptError):
            M.extract(f)

    def test_llm_failure_is_reported_not_raised(self):
        f = self.dir / "a.md"; f.write_text("We performed an analysis of the data in this study.", encoding="utf-8")
        out = M.review(f, llm=True, out_dir=self.dir / "out")       # STELLABOR_NO_CLAUDE -> the failure is written in the report and the check still finishes
        self.assertTrue(out["llm_error"]); self.assertFalse(out["llm"])


class RoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close()

    def setUp(self):
        self.d = tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup)
        for name, val in (("OUT", pathlib.Path(self.d.name) / "out"), ("SRC", pathlib.Path(self.d.name) / "src")):
            p = mock.patch.object(M, name, val); p.start(); self.addCleanup(p.stop)

    def req(self, path, method="GET", body=None, token=True):
        c = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10); self.addCleanup(c.close)
        h = {'X-Stellabor-Token': auth.service_token()} if token else {}
        if body is not None: h.update({'Content-Type': 'application/json', 'Origin': 'http://127.0.0.1:%d' % self.server.server_port})
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse(); raw = r.read()
        return r.status, (json.loads(raw) if raw[:1] in (b'{', b'[') else raw)

    def test_need_login(self):
        self.assertIn(self.req('/api/manuscript', token=False)[0], (302, 401))

    def test_upload_poll_done(self):
        b64 = base64.b64encode(b"We performed an analysis of the horror movie soundtrack generator data.").decode()
        st, d = self.req('/api/manuscript/start', "POST", {"name": "draft.md", "b64": b64, "llm": False})
        self.assertEqual(st, 200, d)
        for _ in range(50):
            st, j = self.req('/api/manuscript?id=' + d["id"])
            if j["state"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(j["state"], "done", j)
        self.assertIn("Nominalization", [c["kind"] for c in j["result"]["summary"]])
        st, r = self.req('/api/manuscript'); self.assertEqual(len(r["recent"]), 1)

    def test_bad_inputs(self):
        self.assertEqual(self.req('/api/manuscript/start', "POST", {"name": "x.exe", "b64": "eA=="})[0], 400)
        self.assertEqual(self.req('/api/manuscript/start', "POST", {"name": "x.md", "b64": "!!not base64!!"})[0], 400)
        self.assertEqual(self.req('/api/manuscript/start', "POST", {"path": "../../Windows/win.ini"})[0], 400)


if __name__ == "__main__":
    unittest.main()
