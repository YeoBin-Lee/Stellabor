"""Creating, editing and removing teams, members and jobs."""
import os as _os; _os.environ["STELLABOR_NO_CONNECTOR"] = "1"
import json, unittest

import stellabor_admin as A
import runner
from test_runner_guard import TempVault


class EditorTest(unittest.TestCase):
    def setUp(self):
        self.tv = TempVault(self)
        d = self.tv.read("agents.json"); d.setdefault("divisions", [])
        if not any(x.get("id") == "Operations" for x in d["divisions"]):
            d["divisions"].append({"id": "Operations"})
        self.tv.write("agents.json", d)
        self.tv.write("projects.json", dict(self.tv.read("projects.json")))

    def new_team(self):
        return A.save_team({"name": "Stats Team", "division": "Operations", "scope": "numbers"})

    def job(self, **k):
        return A.save_job(dict({"title": "Check refs", "agent": "Stat One", "prompt": "Check them.", "folder": "010_Research/P", "model": "Auto",
                                "trigger": {"type": "daily", "at": "07:30"}, "auto": True}, **k))

    def test_screen_values_are_accepted(self):
        self.assertEqual((A.norm_model("Auto"), A._budget("None"), A._budget("Small")), ("auto", 0, 2000000))

    def test_team_member_job_round_trip(self):
        self.assertTrue(self.new_team()["new"])
        with self.assertRaises(A.AdminError): self.new_team()
        A.save_agent({"name": "Stat One", "team": "Stats Team", "role": "stats", "model": "Auto"})
        jid = self.job()["id"]; self.assertEqual(jid, "check-refs"); self.assertEqual(self.job()["id"], "check-refs-2")
        j = next(x for x in self.tv.read("jobs.json")["jobs"] if x["id"] == jid)
        self.assertEqual((j["agents"], j["auto"], j["model"], j["outputs"]), (["Stat One"], True, "sonnet", ["010_Research/P/"]))
        self.assertIn("010_Research/P/", runner.job_scope(j)); self.assertIn("`010_Research/P/`", runner.build_prompt(j, ""))
        with self.assertRaises(A.AdminError): A.delete_agent({"id": "Stat One"})         # still needed by a job
        with self.assertRaises(A.AdminError): A.delete_team({"name": "Stats Team"})      # still has a member
        A.save_team({"old": "Stats Team", "name": "Numbers", "division": "Operations", "scope": ""})
        self.assertEqual(next(a for a in self.tv.read("agents.json")["agents"] if a["id"] == "Stat One")["team"], "Numbers")
        self.job(id=jid, title="Refs", auto=False); A.delete_job({"id": jid}); A.delete_job({"id": "check-refs-2"})
        A.delete_agent({"id": "Stat One"}); A.delete_team({"name": "Numbers"})
        d = self.tv.read("agents.json")
        self.assertFalse(any(t["name"] == "Numbers" for t in d["teams"]) or any(a["id"] == "Stat One" for a in d["agents"]))

    def test_bad_jobs_are_refused(self):
        self.new_team(); A.save_agent({"name": "Stat One", "team": "Stats Team", "role": "stats"})
        for bad in ({"folder": "../x"}, {"folder": "030_Agents/runner"}, {"folder": "C:/x"}, {"folder": ""}, {"agent": "Nobody"}, {"prompt": " "}, {"trigger": {"type": "interval", "minutes": 1}}, {"trigger": {"type": "x"}}):
            with self.assertRaises(A.AdminError, msg=str(bad)): self.job(**bad)

    def test_team_job_keeps_its_structure(self):
        before = next(j for j in self.tv.read("jobs.json")["jobs"] if j.get("mode") == "collab")
        A.save_job({"id": before["id"], "title": "New title", "prompt": "New mission"})
        after = next(j for j in self.tv.read("jobs.json")["jobs"] if j["id"] == before["id"])
        self.assertEqual(dict(before, title="New title", prompt="New mission"), after)
        with self.assertRaises(A.AdminError): A.delete_job({"id": before["id"]})


if __name__ == "__main__":
    unittest.main()
