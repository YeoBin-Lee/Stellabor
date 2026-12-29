"""Runner tests: failures, login gate, project on/sleep/off, models, usage log, what gets committed."""
import os as _os; _os.environ["STELLABOR_NO_CONNECTOR"] = "1"   # tests never call the real Google connector (claude)
import datetime
import json
import pathlib
import tempfile
import unittest
from unittest import mock

import os as _os, tempfile as _tf
_os.environ.setdefault('STELLABOR_AUTH_DIR', _tf.mkdtemp(prefix='stellabor_auth_test_'))   # does not touch the real login files
import auth
import runner


AUTH_FAIL = {"type": "result", "subtype": "success", "is_error": True,
             "result": "Failed to authenticate. API Error: 401 OAuth access token has expired. Re-authenticate to continue.",
             "usage": {"input_tokens": 0, "output_tokens": 0}, "total_cost_usd": 0, "num_turns": 1}
OK_EV = {"type": "result", "subtype": "success", "is_error": False, "result": "Done",
         "usage": {"input_tokens": 120, "output_tokens": 30, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 50},
         "total_cost_usd": 0.0123, "num_turns": 3, "duration_ms": 4200, "modelUsage": {"claude-haiku-x": {}}}


class ClassifyTest(unittest.TestCase):
    def test_auth_failure_is_not_success(self):
        self.assertEqual(runner.classify_result(AUTH_FAIL, 1, AUTH_FAIL["result"]), (False, "auth"))

    def test_success(self):
        self.assertEqual(runner.classify_result(OK_EV, 0, "Done"), (True, ""))

    def test_limit(self):
        ev = dict(AUTH_FAIL, result="Claude usage limit reached. Your limit resets at 3pm")
        self.assertEqual(runner.classify_result(ev, 1, ev["result"]), (False, "limit"))

    def test_no_result_event_nonzero_exit(self):
        self.assertEqual(runner.classify_result(None, 1, "boom"), (False, "error"))

    def test_success_text_mentioning_401_is_still_success(self):
        ev = dict(OK_EV, result="Tidied the HTTP 401 handling")
        self.assertEqual(runner.classify_result(ev, 0, ev["result"]), (True, ""))

    def test_fail_kind_prefixes(self):
        self.assertEqual(runner._fail_kind("[error][login] x"), "auth")
        self.assertEqual(runner._fail_kind("[error] boom"), "error")
        self.assertEqual(runner._fail_kind("normal result"), "")


class ProjectPolicyTest(unittest.TestCase):
    def setUp(self):
        self.projs = {"default_models": {"light": "haiku", "analysis": "sonnet", "lead": "opus"}, "collab_at": "10:00",
                      "projects": {"Common": {"state": "on"}, "StudyA": {"state": "on", "at": "10:00"},
                                   "StudyB": {"state": "off"}, "Sleepy": {"state": "sleep"}}}
        self.t = datetime.datetime(2026, 10, 20, 11, 0)

    def test_off_project_never_runs(self):
        job = {"id": "StudyB-auto", "project": "StudyB", "mode": "collab", "trigger": {"type": "manual"}}
        self.assertFalse(runner.auto_due(job, self.projs, {}, self.t))

    def test_on_project_collab_runs_daily(self):
        job = {"id": "StudyA-auto", "project": "StudyA", "mode": "collab", "trigger": {"type": "manual"}}
        self.assertTrue(runner.auto_due(job, self.projs, {}, self.t))
        self.assertFalse(runner.auto_due(job, self.projs, {"StudyA-auto": "2026-10-20T10:05:00"}, self.t))

    def test_common_auto_job_follows_schedule(self):
        job = {"id": "daily-note", "auto": True, "trigger": {"type": "daily", "at": "21:00"}}
        self.assertFalse(runner.auto_due(job, self.projs, {}, self.t))
        self.assertTrue(runner.auto_due(job, self.projs, {}, self.t.replace(hour=21, minute=5)))

    def test_non_auto_common_job_does_not_run(self):
        job = {"id": "weekly-report", "trigger": {"type": "weekly", "day": "mon", "at": "09:00"}}
        self.assertFalse(runner.auto_due(job, self.projs, {}, self.t))

    def test_unknown_project_defaults_off(self):
        self.assertEqual(runner.project_state(self.projs, "no-such-project"), "off")
        self.assertEqual(runner.project_state({"projects": {}}, "Common"), "on")


class ModelTest(unittest.TestCase):
    projs = {"default_models": {"light": "haiku", "analysis": "sonnet", "lead": "opus"},
             "projects": {"Common": {"state": "on"}, "P": {"state": "on"}, "S": {"state": "sleep"}}}

    def test_job_model(self):
        self.assertEqual(runner.pick_model({"model": "haiku"}, self.projs), "haiku")
        self.assertEqual(runner.pick_model({}, self.projs), "sonnet")
        self.assertEqual(runner.pick_model({"model": "light"}, self.projs), "haiku")
        self.assertEqual(runner.pick_model({"model": "auto"}, self.projs), "sonnet")

    def test_collab_models(self):
        job = {"project": "P", "lead_model": "opus", "role_model": "sonnet"}
        self.assertEqual(runner.pick_model(job, self.projs, "lead"), "opus")
        self.assertEqual(runner.pick_model(job, self.projs, "role", {"agent": "x"}), "sonnet")
        self.assertEqual(runner.pick_model(job, self.projs, "role", {"agent": "x", "model": "haiku"}), "haiku")

    def test_sleep_forces_light_model(self):
        job = {"project": "S", "lead_model": "opus"}
        self.assertEqual(runner.pick_model(job, self.projs, "lead"), "haiku")


class UsageLogTest(unittest.TestCase):
    def test_usage_and_run_rows(self):
        with tempfile.TemporaryDirectory() as d:
            u = pathlib.Path(d) / "u.jsonl"; r = pathlib.Path(d) / "r.jsonl"
            with mock.patch.object(runner, "USAGE", u), mock.patch.object(runner, "RUNLOG", r):
                runner.log_usage(OK_EV, {"job": "collect-papers", "agent": "Literature Scout", "project": "Common", "model": "sonnet"}, True, "")
                runner.log_run({"id": "collect-papers", "title": "Collect papers"}, False, "auth", "Login expired")
            row = json.loads(u.read_text(encoding="utf-8").strip())
            self.assertEqual((row["in"], row["out"], row["cache_read"], row["cache_write"]), (120, 30, 900, 50))
            self.assertEqual(row["cost_usd"], 0.0123); self.assertEqual(row["model"], "sonnet")
            run = json.loads(r.read_text(encoding="utf-8").strip())
            self.assertEqual((run["project"], run["ok"], run["kind"]), ("Common", False, "auth"))


class AuthGateTest(unittest.TestCase):
    def setUp(self):
        self.saved = dict(runner.AUTH)

    def tearDown(self):
        runner.AUTH.clear(); runner.AUTH.update(self.saved)

    def test_bad_auth_is_rate_limited(self):
        runner.AUTH.update(ok=False, checked=__import__("time").time())
        with mock.patch.object(runner.subprocess, "run") as run:
            self.assertFalse(runner.auth_check())
            run.assert_not_called()

    def test_mark_sched_keeps_job_due_after_auth_failure(self):
        with tempfile.TemporaryDirectory() as d:
            s = pathlib.Path(d) / "s.json"
            with mock.patch.object(runner, "SCHED", s):
                runner.AUTH["ok"] = False
                runner.mark_sched({"id": "collect-papers"}, False)
                st = json.loads(s.read_text(encoding="utf-8"))
                self.assertNotIn("collect-papers", st)            # runs again after the login is back
                self.assertFalse(st["_last"]["collect-papers"]["ok"])
                runner.AUTH["ok"] = True
                runner.mark_sched({"id": "collect-papers"}, False)  # other failures wait for the next window
                self.assertIn("collect-papers", json.loads(s.read_text(encoding="utf-8")))


class CommitScopeTest(unittest.TestCase):
    def test_only_paths_changed_during_job(self):
        before = {"user_wip.md": 100.0, "030_Agents/_status.json": 100.0}
        mt = {"user_wip.md": 100.0, "030_Agents/_status.json": 205.0, "new_note.md": 210.0}
        got = runner.changed_since_snapshot(before, 200.0, list(mt), mtime=mt.get)
        self.assertEqual(sorted(got), ["030_Agents/_status.json", "new_note.md"])


class NamingTest(unittest.TestCase):
    def test_fill_placeholders(self):
        with mock.patch.object(runner, "now", return_value=datetime.datetime(2026, 10, 22, 9, 0)):
            self.assertEqual(runner.fill("070_Daily/{yymmdd}.md"), "070_Daily/261022.md")
            self.assertEqual(runner.fill("{today}"), "2026-10-22")
            self.assertEqual(runner.fill("050_Reports/{weekfile}.md"), "050_Reports/261019_W43.md")


# ───────────── New study wizard, member edits, saving tokens ─────────────
import os
import shutil
import time
import http.client
import http.server
import threading

import stellabor_admin
import server

REAL_TEMPLATES = runner.VAULT / "040_Templates"


class TempVault:
    """Temporary vault (settings, templates, folders); points stellabor_admin, runner and server at it."""

    def __init__(self, test):
        self._d = tempfile.TemporaryDirectory(); test.addCleanup(self._d.cleanup)
        v = self.vault = pathlib.Path(self._d.name)
        r = self.runner = v / "030_Agents" / "Runner"; r.mkdir(parents=True)
        (v / "040_Templates").mkdir()
        for t in ("Research overview template.md", "Project overview template.md"):
            shutil.copy(REAL_TEMPLATES / t, v / "040_Templates" / t)
        for d in ("010_Research", "015_Projects", "000_Home"):
            (v / d).mkdir()
        self.write("agents.json", {"agents": [
            {"id": "P Lead", "team": "P Team", "avatar": "🧭", "role": "Director"},
            {"id": "Theory Analyst", "team": "P Team", "avatar": "🧩", "role": "theory"},
            {"id": "Computation Analyst", "team": "P Team", "avatar": "🧮", "role": "computation"},
            {"id": "Logkeeper", "team": "Knowledge", "avatar": "✍️", "role": "Daily"}],
            "divisions": stellabor_admin.DIVISIONS,
            "teams": [{"name": "P Team", "division": "Research", "lead": "P Lead", "slug": "p-team", "projects": ["P"]},
                      {"name": "Knowledge", "division": "Operations", "lead": "Logkeeper", "slug": "knowledge"}]})
        self.write("jobs.json", {"inbox_path": "000_Home/inbox.md", "jobs": [
            {"id": "P-auto", "title": "P automatic", "mode": "collab", "project": "P", "lead": "P Lead",
             "agents": ["P Lead", "Theory Analyst", "Computation Analyst"], "root": "010_Research/P/", "note": "010_Research/P/notes/{yymmdd}_auto.md",
             "scratch": "010_Research/P/notes/_collab", "rounds": ["analysis", "run"], "lead_model": "opus", "role_model": "sonnet",
             "roles": [{"agent": "Theory Analyst", "focus": "theory"}, {"agent": "Computation Analyst", "focus": "computation", "model": "haiku"}],
             "trigger": {"type": "manual"}, "prompt": ""},
            {"id": "daily-note", "title": "Daily", "agents": ["Logkeeper"], "model": "haiku", "auto": True, "inputs": ["inbox"],
             "skip_if_unchanged": True, "trigger": {"type": "daily", "at": "21:00"}, "prompt": "Daily"},
            {"id": "step-job", "title": "step", "steps": [{"agent": "Theory Analyst", "label": "a", "prompt": "x"}], "trigger": {"type": "manual"}, "prompt": ""}]})
        self.write("roadmap.json", {"tracks": [{"name": "P", "color": "#38bdf8", "milestones": []}]})
        self.write("projects.json", {"default_models": {"light": "haiku", "analysis": "sonnet", "lead": "opus"}, "collab_at": "10:00",
                                     "projects": {"Common": {"state": "on", "division": "Operations", "team": ["Knowledge"]}, "P": {"state": "on", "division": "Research", "team": "P Team"}}})
        (v / "010_Research" / "P" / "notes").mkdir(parents=True)
        (v / "010_Research" / "P" / "P.md").write_text("# P\n", encoding="utf-8")
        (v / "000_Home" / "inbox.md").write_text("# Inbox\n", encoding="utf-8")
        a = stellabor_admin
        pats = [(a, "VAULT", v), (a, "AGENTS_JSON", r / "agents.json"), (a, "JOBS_JSON", r / "jobs.json"),
                (a, "ROADMAP_JSON", r / "roadmap.json"), (a, "PROJECTS_JSON", r / "projects.json"), (a, "USAGE_JSONL", r / "_usage.jsonl"),
                (a, "TEMPLATES", v / "040_Templates"), (a, "EXECLOG", v / "030_Agents" / "run_log.md"),
                (runner, "VAULT", v), (runner, "AGENTS", r / "agents.json"), (runner, "JOBS", r / "jobs.json"),
                (runner, "PROJECTS", r / "projects.json"), (runner, "USAGE", r / "_usage.jsonl"), (runner, "RUNLOG", r / "_runs.jsonl"),
                (runner, "SCHED", r / "_schedule_state.json"), (runner, "OUTDIR", r / "outputs"),
                (server, "STATUS", v / "030_Agents" / "_status.json"),
                (server, "AGENTS_JSON", r / "agents.json")]
        for obj, name, val in pats:
            p = mock.patch.object(obj, name, val); p.start(); test.addCleanup(p.stop)

    def write(self, name, data):
        (self.runner / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def read(self, name):
        return json.loads((self.runner / name).read_text(encoding="utf-8"))


class CreateProjectTest(unittest.TestCase):
    def setUp(self):
        self.tv = TempVault(self)
        self.spec = {"name": "Renal impairment PK", "dep": "Research", "goal": "Extrapolate exposure in renal impairment from adult PK", "team": "small",
                     "state": "on", "budget": "Medium", "at": "11:00"}

    def snapshot(self):
        return {n: (self.tv.runner / n).read_text(encoding="utf-8") for n in ("agents.json", "jobs.json", "roadmap.json", "projects.json")}

    def test_dry_run_writes_nothing(self):
        before = self.snapshot()
        res = stellabor_admin.create_project(self.spec, dry_run=True)
        self.assertTrue(res["ok"]); self.assertEqual(res["conflicts"], [])
        self.assertIn("010_Research/Renal impairment PK/Renal impairment PK.md", res["files"])
        self.assertFalse((self.tv.vault / "010_Research" / "Renal impairment PK").exists())
        self.assertEqual(before, self.snapshot())

    def test_create_registers_everything(self):
        res = stellabor_admin.create_project(self.spec)
        self.assertTrue(res["ok"])
        d = self.tv.vault / "010_Research" / "Renal impairment PK"
        hub = (d / "Renal impairment PK.md").read_text(encoding="utf-8")
        self.assertIn("type: research overview", hub); self.assertIn('study: "Renal impairment PK"', hub)
        self.assertIn("Extrapolate exposure in renal impairment from adult PK", hub); self.assertNotIn("{{", hub)
        self.assertIn("# Renal impairment PK milestones", (d / "milestones.md").read_text(encoding="utf-8"))
        self.assertTrue((d / "notes").is_dir())
        job = next(j for j in self.tv.read("jobs.json")["jobs"] if j["id"] == "Renal impairment PK-auto")
        self.assertEqual((job["mode"], job["project"], job["root"], job["lead_model"]), ("collab", "Renal impairment PK", "010_Research/Renal impairment PK/", "opus"))
        self.assertEqual(len(job["roles"]), 2); self.assertEqual(job["note"], "010_Research/Renal impairment PK/notes/{yymmdd}_auto.md")
        team = [a for a in self.tv.read("agents.json")["agents"] if a["team"] == "Renal impairment PK Team"]
        self.assertEqual(len(team), 3)
        self.assertEqual(self.tv.read("roadmap.json")["tracks"][-1]["name"], "Renal impairment PK")
        pr = self.tv.read("projects.json")["projects"]["Renal impairment PK"]
        self.assertEqual((pr["state"], pr["division"], pr["team"], pr["budget"], pr["at"]), ("on", "Research", "Renal impairment PK Team", stellabor_admin.BUDGETS["Medium"], "11:00"))
        tm = next(t for t in self.tv.read("agents.json")["teams"] if t["name"] == "Renal impairment PK Team")
        self.assertEqual((tm["division"], tm["lead"], tm["projects"]), ("Research", "Renal impairment PK Lead", ["Renal impairment PK"]))
        self.assertRegex(tm["slug"], r"^[a-z0-9-]+$")
        self.assertIn("new study", (self.tv.vault / "030_Agents" / "run_log.md").read_text(encoding="utf-8"))
        # the runner can read the new job as it is
        self.assertEqual(runner.pick_model(job, runner.load_projects(), "lead"), "opus")

    def test_second_create_conflicts_and_never_overwrites(self):
        stellabor_admin.create_project(self.spec)
        hub = self.tv.vault / "010_Research" / "Renal impairment PK" / "Renal impairment PK.md"
        hub.write_text("edited by the user", encoding="utf-8")
        before = self.snapshot()
        res = stellabor_admin.create_project(dict(self.spec, goal="another goal"))
        self.assertFalse(res["ok"]); self.assertTrue(any("Folder already exists" in c for c in res["conflicts"]))
        self.assertEqual(hub.read_text(encoding="utf-8"), "edited by the user")
        self.assertEqual(before, self.snapshot())

    def test_existing_folder_or_agent_name_conflicts(self):
        res = stellabor_admin.create_project(dict(self.spec, name="P"))
        self.assertFalse(res["ok"]); self.assertTrue(any("Folder" in c for c in res["conflicts"]))
        roles = [{"name": "Theory Analyst", "role": "x", "lead": True}, {"name": "New Person", "role": "y"}]
        res = stellabor_admin.create_project(dict(self.spec, name="Q", roles=roles))
        self.assertFalse(res["ok"]); self.assertTrue(any("Agent name" in c for c in res["conflicts"]))
        self.assertFalse((self.tv.vault / "010_Research" / "Q").exists())

    def test_invalid_input_rejected(self):
        for bad in ("../outside", "a/b", "CON", "", "x" * 41, "ends with dot."):
            with self.subTest(name=bad), self.assertRaises(stellabor_admin.AdminError):
                stellabor_admin.create_project(dict(self.spec, name=bad))
        for k, v in (("dep", "other"), ("state", "maybe"), ("goal", ""), ("budget", "enormous"), ("at", "25:00")):
            with self.subTest(field=k), self.assertRaises(stellabor_admin.AdminError):
                stellabor_admin.create_project(dict(self.spec, **{k: v}))
        with self.assertRaises(stellabor_admin.AdminError):     # two leads
            stellabor_admin.create_project(dict(self.spec, roles=[{"name": "a", "role": "r", "lead": True}, {"name": "b", "role": "r", "lead": True}]))

    def test_pm_uses_pm_template(self):
        res = stellabor_admin.create_project(dict(self.spec, name="J2X-PopPK", dep="PM", team="standard"))   # older names are accepted
        self.assertTrue(res["ok"]); self.assertEqual(res["division"], "Projects")
        hub = (self.tv.vault / "015_Projects" / "J2X-PopPK" / "J2X-PopPK.md").read_text(encoding="utf-8")
        self.assertIn("type: project", hub); self.assertIn('project: "J2X-PopPK"', hub)
        job = next(j for j in self.tv.read("jobs.json")["jobs"] if j.get("project") == "J2X-PopPK")
        self.assertEqual((job["id"], len(job["roles"])), ("J2X-PopPK-team", 4))


class SaveAgentTest(unittest.TestCase):
    def setUp(self):
        self.tv = TempVault(self)

    def test_rename_updates_every_reference_and_keeps_alias(self):
        res = stellabor_admin.save_agent({"id": "P Lead", "name": "P Head Lead"})
        self.assertEqual(res["id"], "P Head Lead")
        jobs = self.tv.read("jobs.json")["jobs"]; job = jobs[0]
        self.assertEqual(job["lead"], "P Head Lead"); self.assertIn("P Head Lead", job["agents"]); self.assertNotIn("P Lead", job["agents"])
        stellabor_admin.save_agent({"id": "Theory Analyst", "name": "Concept Analyst"})
        jobs = self.tv.read("jobs.json")["jobs"]
        self.assertEqual(jobs[0]["roles"][0]["agent"], "Concept Analyst"); self.assertEqual(jobs[2]["steps"][0]["agent"], "Concept Analyst")
        self.assertNotIn("Theory Analyst", json.dumps(jobs, ensure_ascii=False))
        ag = next(a for a in self.tv.read("agents.json")["agents"] if a["id"] == "Concept Analyst")
        self.assertEqual(ag["aliases"], ["Theory Analyst"])
        self.assertEqual(runner.agent_map()["Theory Analyst"]["id"], "Concept Analyst")   # old names resolve too

    def test_rename_to_existing_name_or_alias_rejected(self):
        with self.assertRaises(stellabor_admin.AdminError):
            stellabor_admin.save_agent({"id": "P Lead", "name": "Computation Analyst"})
        stellabor_admin.save_agent({"id": "Theory Analyst", "name": "Concept Analyst"})
        with self.assertRaises(stellabor_admin.AdminError):
            stellabor_admin.save_agent({"id": "Computation Analyst", "name": "Theory Analyst"})
        stellabor_admin.save_agent({"id": "Concept Analyst", "name": "Theory Analyst"})     # going back to its own old name is allowed
        ag = next(a for a in self.tv.read("agents.json")["agents"] if a["id"] == "Theory Analyst")
        self.assertEqual(ag["aliases"], ["Concept Analyst"])

    def test_fields_saved_to_agent_and_roles(self):
        stellabor_admin.save_agent({"id": "Computation Analyst", "avatar": "📊", "role": "checking numbers", "focus": "ablation",
                                "model": "opus", "write": False, "active": False})
        ag = next(a for a in self.tv.read("agents.json")["agents"] if a["id"] == "Computation Analyst")
        self.assertEqual((ag["avatar"], ag["role"], ag["model"], ag["write"], ag["active"]), ("📊", "checking numbers", "opus", False, False))
        role = self.tv.read("jobs.json")["jobs"][0]["roles"][1]
        self.assertEqual((role["focus"], role["model"], role["write"]), ("ablation", "opus", False))
        stellabor_admin.save_agent({"id": "Computation Analyst", "model": "auto", "write": True, "active": True})   # the default removes the key
        ag = next(a for a in self.tv.read("agents.json")["agents"] if a["id"] == "Computation Analyst")
        self.assertFalse({"model", "write", "active"} & set(ag))
        self.assertNotIn("model", self.tv.read("jobs.json")["jobs"][0]["roles"][1])

    def test_lead_and_single_job_models(self):
        stellabor_admin.save_agent({"id": "P Lead", "model": "sonnet"})
        self.assertEqual(self.tv.read("jobs.json")["jobs"][0]["lead_model"], "sonnet")
        stellabor_admin.save_agent({"id": "Logkeeper", "model": "sonnet"})
        self.assertEqual(self.tv.read("jobs.json")["jobs"][1]["model"], "sonnet")

    def test_name_only_edit_keeps_models(self):
        stellabor_admin.save_agent({"id": "Computation Analyst", "name": "Computation Analyst", "role": "computation and checks"})
        self.assertEqual(self.tv.read("jobs.json")["jobs"][0]["roles"][1]["model"], "haiku")

    def test_new_member_added_to_collab_job(self):
        res = stellabor_admin.save_agent({"name": "Clinical Analyst", "team": "P Team", "role": "clinical", "focus": "toxicity", "model": "sonnet", "job": "P-auto"})
        self.assertTrue(res["new"])
        job = self.tv.read("jobs.json")["jobs"][0]
        self.assertIn("Clinical Analyst", job["agents"])
        self.assertEqual(job["roles"][-1], {"agent": "Clinical Analyst", "focus": "toxicity", "model": "sonnet"})

    def test_bad_input(self):
        for spec in ({"id": "Nobody", "name": "x"}, {"id": "P Lead", "name": "a/b"}, {"id": "P Lead", "model": "gpt-9"},
                     {"id": "P Lead", "role": ""}, {"id": "P Lead", "job": "no-such-job"}, {"name": "new", "role": "r"}):
            with self.subTest(spec=spec), self.assertRaises(stellabor_admin.AdminError):
                stellabor_admin.save_agent(spec)


class RoleSettingsTest(unittest.TestCase):
    projs = {"default_models": {"light": "haiku", "analysis": "sonnet", "lead": "opus"}, "projects": {"P": {"state": "on"}}}

    def test_precedence(self):
        job = {"project": "P", "role_model": "sonnet", "lead_model": None}
        self.assertEqual(runner.pick_model(job, self.projs, "role", {"agent": "a"}, {"model": "opus"}), "opus")
        self.assertEqual(runner.pick_model(job, self.projs, "role", {"agent": "a", "model": "haiku"}, {"model": "opus"}), "haiku")
        self.assertEqual(runner.pick_model(job, self.projs, "lead", None, {"model": "sonnet"}), "sonnet")
        self.assertEqual(runner.pick_model({"project": "P", "model": "haiku"}, self.projs, agent={"model": "opus"}), "haiku")

    def test_can_write_and_active(self):
        self.assertTrue(runner.can_write(None, None))
        self.assertFalse(runner.can_write(None, {"write": False}))
        self.assertTrue(runner.can_write({"write": True}, {"write": False}))
        self.assertFalse(runner.is_active({"active": False})); self.assertTrue(runner.is_active({}))

    def test_readonly_cli_args(self):
        a = runner.claude_args("sonnet", readonly=True)
        tools = a[a.index("--tools") + 1].split(",")
        self.assertIn("Read", tools); self.assertIn("--strict-mcp-config", a)
        for t in ("Write", "Edit", "Bash", "PowerShell", "Agent", "Skill", "Monitor", "Workflow"): self.assertNotIn(t, tools)
        self.assertEqual(a[a.index("--model") + 1], "sonnet")

    def test_write_cli_args_use_allowlist(self):
        with mock.patch.dict(runner.os.environ, {}, clear=False):
            runner.os.environ.pop("CLAUDE_ARGS", None); runner.os.environ.pop("CLAUDE_WRITE_TOOLS", None)
            a = runner.claude_args("haiku")
        tools = a[a.index("--tools") + 1].split(",")
        for t in ("Read", "Write", "Edit", "Bash", "WebSearch"): self.assertIn(t, tools)
        for t in ("Agent", "Skill", "Monitor", "Workflow", "NotebookEdit", "CronCreate"): self.assertNotIn(t, tools)
        self.assertEqual(a.count("--strict-mcp-config"), 1); self.assertEqual(a.count("--tools"), 1)
        self.assertIn("--dangerously-skip-permissions", a)

    def test_write_tools_env_override_and_user_tools_respected(self):
        with mock.patch.dict(runner.os.environ, {"CLAUDE_WRITE_TOOLS": "Read, Write ,PowerShell"}):
            runner.os.environ.pop("CLAUDE_ARGS", None)
            a = runner.claude_args()
        self.assertEqual(a[a.index("--tools") + 1], "Read,Write,PowerShell")
        with mock.patch.dict(runner.os.environ, {"CLAUDE_ARGS": "--dangerously-skip-permissions --tools Read,Write"}):
            a = runner.claude_args()
        self.assertEqual(a.count("--tools"), 1); self.assertEqual(a[a.index("--tools") + 1], "Read,Write")
        with mock.patch.dict(runner.os.environ, {"CLAUDE_ARGS": "--tools Read,Write,Bash"}):
            r = runner.claude_args(readonly=True)          # read-only drops the user's --tools and gives the read list only
        self.assertEqual(r.count("--tools"), 1); self.assertEqual(r[r.index("--tools") + 1], ",".join(runner.READONLY_TOOLS))
        self.assertIn("--strict-mcp-config", r)


class CollabRunTest(unittest.TestCase):
    """Runs a team cycle without calling claude (mocked) and checks that member settings and the context pack are used."""

    def setUp(self):
        self.tv = TempVault(self)
        (self.tv.vault / "010_Research" / "P" / "data.md").write_text("data", encoding="utf-8")
        self.calls = []
        def fake(prompt, on_step, timeout=1800, model=None, meta=None, readonly=False):
            self.calls.append({"prompt": prompt, "model": model, "agent": (meta or {}).get("agent"), "ro": readonly})
            if " · synthesis]" in prompt and not readonly:      # like a real lead, edits milestones.md in the synthesis
                (self.tv.vault / "010_Research" / "P" / runner.MILESTONE).write_text("verdict %d" % len(self.calls), encoding="utf-8")
            if " · design]" in prompt:
                return "## Context pack\n- goal X · key file 010_Research/P/data.md\n\n## Cycle goals, milestones and assignments\n- M1"
            return "result text"
        for name, val in (("dispatch_claude_stream", fake), ("_commit_deliverable", lambda *a, **k: "r1"), ("gather", lambda *a: "")):
            p = mock.patch.object(runner, name, val); p.start(); self.addCleanup(p.stop)

    def job(self):
        return self.tv.read("jobs.json")["jobs"][0]

    def test_role_model_write_active_and_pack(self):
        stellabor_admin.save_agent({"id": "Theory Analyst", "write": False, "model": "opus"})
        self.assertTrue(runner.run_job(self.job(), {}, runner.load_projects()))
        by = {}
        for c in self.calls: by.setdefault(c["agent"], []).append(c)
        self.assertEqual([c["model"] for c in by["Theory Analyst"]], ["opus", "opus"])
        self.assertEqual([c["model"] for c in by["Computation Analyst"]], ["haiku", "haiku"])
        exec_theory = by["Theory Analyst"][1]; exec_calc = by["Computation Analyst"][1]
        self.assertTrue(exec_theory["ro"]); self.assertIn("[Permission: read-only]", exec_theory["prompt"])     # read-only -> returns text
        self.assertFalse(exec_calc["ro"]); self.assertIn("execution round", exec_calc["prompt"])
        pack = self.tv.vault / "010_Research" / "P" / "notes" / "_collab" / runner.PACK_NAME
        self.assertTrue(pack.exists()); self.assertIn("stellabor-pack hash=", pack.read_text(encoding="utf-8"))
        self.assertIn(runner.PACK_NAME, by["Computation Analyst"][0]["prompt"])                           # members read the pack instead of the folder
        note = next((self.tv.vault / "010_Research" / "P" / "notes").glob("*_auto.md")).read_text(encoding="utf-8")
        self.assertNotIn("## Context pack", note)
        # second cycle: folder unchanged -> pack reused (the design prompt says to read it, no new pack requested)
        self.calls.clear()
        runner.run_job(self.job(), {}, runner.load_projects())
        design = next(c for c in self.calls if c["agent"] == "P Lead")
        self.assertIn("reused", design["prompt"]); self.assertNotIn("write a section '## Context pack'", design["prompt"])
        self.assertIn(runner.MILESTONE, design["prompt"])
        # rebuilt when the folder changes
        (self.tv.vault / "010_Research" / "P" / "new result.md").write_text("new", encoding="utf-8")
        self.calls.clear()
        runner.run_job(self.job(), {}, runner.load_projects())
        design = next(c for c in self.calls if c["agent"] == "P Lead")
        self.assertIn("write a section '## Context pack'", design["prompt"])

    def test_resting_member_is_skipped(self):
        stellabor_admin.save_agent({"id": "Computation Analyst", "active": False})
        runner.run_job(self.job(), {}, runner.load_projects())
        self.assertNotIn("Computation Analyst", {c["agent"] for c in self.calls})
        self.assertIn("Theory Analyst", {c["agent"] for c in self.calls})

    def test_resting_lead_skips_job(self):
        stellabor_admin.save_agent({"id": "P Lead", "active": False})
        self.assertTrue(runner.run_job(self.job(), {}, runner.load_projects()))
        self.assertEqual(self.calls, [])
        row = json.loads((self.tv.runner / "_runs.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((row["ok"], row["kind"]), (True, "skip"))

    def test_hash_ignores_runner_files(self):
        j = self.job(); h = runner.project_hash(j)
        (self.tv.vault / "010_Research" / "P" / "notes" / "_collab").mkdir(parents=True, exist_ok=True)
        (self.tv.vault / "010_Research" / "P" / "notes" / "_collab" / "261020_x_analysis.md").write_text("x", encoding="utf-8")
        (self.tv.vault / "010_Research" / "P" / "notes" / "261020_auto.md").write_text("x", encoding="utf-8")
        (self.tv.vault / "010_Research" / "P" / runner.MILESTONE).write_text("lead synthesis", encoding="utf-8")
        self.assertEqual(h, runner.project_hash(j))
        (self.tv.vault / "010_Research" / "P" / "notes" / "261020_memo.md").write_text("x", encoding="utf-8")
        self.assertNotEqual(h, runner.project_hash(j))

    def test_hash_defaults_without_scratch_note(self):
        """Jobs without scratch and note also leave the _run_collab defaults (notes/_collab, notes/{yymmdd}_auto.md) out of the hash."""
        j = dict(self.job()); j.pop("scratch", None); j.pop("note", None)
        self.assertEqual(runner.pack_rel(j), "010_Research/P/notes/_collab/" + runner.PACK_NAME)
        h = runner.project_hash(j)
        (self.tv.vault / "010_Research" / "P" / "notes" / "_collab").mkdir(parents=True, exist_ok=True)
        (self.tv.vault / "010_Research" / "P" / "notes" / "_collab" / runner.PACK_NAME).write_text("pack", encoding="utf-8")
        (self.tv.vault / "010_Research" / "P" / "notes" / "261020_auto.md").write_text("x", encoding="utf-8")
        self.assertEqual(h, runner.project_hash(j))

    def test_split_pack(self):
        body, rest = runner.split_pack("## Context pack\nA\nB\n## Cycle goals\nC")
        self.assertEqual((body, rest), ("A\nB", "## Cycle goals\nC"))
        self.assertEqual(runner.split_pack("plain text"), ("", "plain text"))


class SkipUnchangedTest(unittest.TestCase):
    def setUp(self):
        self.tv = TempVault(self)
        self.old = time.time() - 7200
        for p in self.tv.vault.rglob("*"):
            if p.is_file(): os.utime(p, (self.old, self.old))
        self.ok_at = datetime.datetime.fromtimestamp(time.time() - 3600).isoformat(timespec="seconds")
        rows = [{"ts": self.ok_at, "job": "P-auto", "ok": True, "kind": ""},
                {"ts": self.ok_at, "job": "daily-note", "ok": True, "kind": ""}]
        (self.tv.runner / "_runs.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        self.jobs = self.tv.read("jobs.json")["jobs"]

    def test_unchanged_project_is_skipped(self):
        self.assertIn("No change", runner.skip_reason(self.jobs[0]))
        self.assertIn("No change", runner.skip_reason(self.jobs[1]))

    def test_runner_written_files_do_not_count(self):
        (self.tv.vault / "010_Research" / "P" / "notes" / "_collab").mkdir(exist_ok=True)
        (self.tv.vault / "010_Research" / "P" / "notes" / "_collab" / "261020_a_analysis.md").write_text("x", encoding="utf-8")
        (self.tv.vault / "010_Research" / "P" / "notes" / "261020_auto.md").write_text("x", encoding="utf-8")
        self.assertIsNotNone(runner.skip_reason(self.jobs[0]))

    def test_project_or_inbox_change_runs(self):
        (self.tv.vault / "010_Research" / "P" / "P.md").write_text("# P edited", encoding="utf-8")
        self.assertIsNone(runner.skip_reason(self.jobs[0]))
        (self.tv.vault / "000_Home" / "inbox.md").write_text("- [ ] new memo", encoding="utf-8")
        self.assertIsNone(runner.skip_reason(self.jobs[1]))

    def test_no_previous_success_or_flag_off_runs(self):
        self.assertIsNone(runner.skip_reason(dict(self.jobs[0], id="first-job")))
        self.assertIsNone(runner.skip_reason(dict(self.jobs[0], skip_if_unchanged=False)))
        self.assertIsNone(runner.skip_reason(self.jobs[2]))          # ordinary job without the flag

    def test_skip_rows_are_not_last_success(self):
        with (self.tv.runner / "_runs.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": datetime.datetime.now().isoformat(timespec="seconds"), "job": "P-auto", "ok": True, "kind": "skip"}) + "\n")
        self.assertEqual(runner.last_ok_run("P-auto").isoformat(timespec="seconds"), self.ok_at)

    def test_run_auto_logs_skip_without_running(self):
        with mock.patch.object(runner, "run_job") as rj:
            self.assertTrue(runner.run_auto(self.jobs[0], {}, runner.load_projects()))
            rj.assert_not_called()
        row = json.loads((self.tv.runner / "_runs.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((row["job"], row["kind"]), ("P-auto", "skip"))
        self.assertIn("P-auto", json.loads((self.tv.runner / "_schedule_state.json").read_text(encoding="utf-8")))


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.tv = TempVault(self)
        self.day = datetime.date.today().isoformat()
        p = self.tv.read("projects.json"); p["projects"]["P"]["budget"] = 1000; self.tv.write("projects.json", p)

    def use(self, project, n, day=None):
        row = {"ts": (day or self.day) + "T10:00:00", "project": project, "in": n, "out": 0, "cache_read": 0, "cache_write": 0}
        with (self.tv.runner / "_usage.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def test_today_tokens_counts_only_today(self):
        self.use("P", 400); self.use("P", 300); self.use("P", 999, day="2026-01-01"); self.use("Common", 5)
        self.assertEqual(stellabor_admin.today_tokens(self.day), {"P": 700, "Common": 5})

    def test_over_budget_sleeps_today_then_restores(self):
        self.use("P", 600)
        self.assertEqual(stellabor_admin.budget_guard(self.day), [])
        self.use("P", 500)
        ch = stellabor_admin.budget_guard(self.day)
        self.assertEqual(ch, [("P", "sleep", 1100, 1000)])
        pr = self.tv.read("projects.json")["projects"]["P"]
        self.assertEqual((pr["state"], pr["budget_sleep"], pr["state_before_budget"]), ("sleep", self.day, "on"))
        self.assertEqual(runner.pick_model({"project": "P", "lead_model": "opus"}, runner.load_projects(), "lead"), "haiku")
        self.assertFalse(runner.auto_due({"id": "j", "project": "P", "mode": "collab", "trigger": {"type": "manual"}},
                                         runner.load_projects(), {}, datetime.datetime.now().replace(hour=23)))
        self.assertEqual(stellabor_admin.budget_guard("2099-01-01"), [("P", "restore", 0, 1000)])
        pr = self.tv.read("projects.json")["projects"]["P"]
        self.assertEqual(pr["state"], "on"); self.assertNotIn("budget_sleep", pr)

    def test_user_override_respected_same_day(self):
        self.use("P", 2000); stellabor_admin.budget_guard(self.day)
        runner.set_project_state("P", "on")                      # a person turned it back on
        self.assertEqual(stellabor_admin.budget_guard(self.day), [])
        self.assertEqual(self.tv.read("projects.json")["projects"]["P"]["state"], "on")

    def test_no_budget_or_off_untouched(self):
        self.use("Common", 10 ** 9); p = self.tv.read("projects.json"); p["projects"]["Q"] = {"state": "off", "budget": 1}; self.tv.write("projects.json", p)
        self.use("Q", 50)
        self.assertEqual(stellabor_admin.budget_guard(self.day), [])

    def test_settings(self):
        self.assertEqual(stellabor_admin.set_project_settings({"id": "P", "budget": "Large"})["budget"], stellabor_admin.BUDGETS["Large"])
        self.assertEqual(stellabor_admin.set_project_settings({"id": "P", "budget": "none"})["budget"], 0)
        self.assertNotIn("budget", self.tv.read("projects.json")["projects"]["P"])
        with self.assertRaises(stellabor_admin.AdminError):
            stellabor_admin.set_project_settings({"id": "no such project", "budget": 1})


class AdminHttpTest(unittest.TestCase):
    """POST endpoints: local JSON only, 400 for invalid input, 409 for clashes."""

    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.th = threading.Thread(target=cls.srv.serve_forever, daemon=True); cls.th.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close(); cls.th.join(timeout=3)

    def setUp(self):
        self.tv = TempVault(self)

    def post(self, path, data, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=5); self.addCleanup(c.close)
        h = {"Content-Type": "application/json", "X-Stellabor-Token": auth.service_token()}; h.update(headers or {})   # after login: local token
        c.request("POST", path, body=json.dumps(data).encode("utf-8"), headers=h)
        r = c.getresponse(); return r.status, json.loads(r.read())

    def test_create_flow(self):
        spec = {"name": "NewStudy", "dep": "Research dept", "goal": "goal", "state": "off"}
        st, d = self.post("/api/project/new", dict(spec, dry_run=True))
        self.assertEqual((st, d["ok"], d["dry_run"]), (200, True, True))
        st, d = self.post("/api/project/new", spec)
        self.assertEqual((st, d["ok"]), (200, True)); self.assertTrue((self.tv.vault / "010_Research" / "NewStudy" / "NewStudy.md").exists())
        st, d = self.post("/api/project/new", spec)
        self.assertEqual((st, d["ok"]), (409, False))
        st, d = self.post("/api/project/new", dict(spec, name="../x"))
        self.assertEqual(st, 400)

    def test_agent_save_and_settings(self):
        st, d = self.post("/api/agent/save", {"id": "P Lead", "name": "P New Lead"})
        self.assertEqual((st, d["id"]), (200, "P New Lead"))
        self.assertTrue(any(a["id"] == "P New Lead" for a in server.bus.state["agents"]))
        st, d = self.post("/api/project/settings", {"id": "P", "budget": "Small"})
        self.assertEqual((st, d["budget"]), (200, stellabor_admin.BUDGETS["Small"]))

    def test_rejects_cross_origin_and_non_json(self):
        st, _ = self.post("/api/agent/save", {"id": "P Lead", "name": "x"}, {"Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        st, _ = self.post("/api/agent/save", {"id": "P Lead"}, {"Content-Type": "text/plain"})
        self.assertEqual(st, 415)
        self.assertEqual(self.tv.read("agents.json")["agents"][0]["id"], "P Lead")


class GitCommitScopeTest(unittest.TestCase):
    def test_parse_porcelain_z_keeps_leading_space_and_renames(self):
        out = " M 020_Papers/_inbox.md\0?? 030_Agents/runner/outputs/261020_1154_collect-papers_r56.md\0R  newname.md\0oldname.md\0"
        self.assertEqual(runner.parse_porcelain_z(out),
                         ["020_Papers/_inbox.md", "030_Agents/runner/outputs/261020_1154_collect-papers_r56.md", "newname.md"])

    JOB = {"id": "T-auto", "title": "T automatic", "mode": "collab", "project": "T", "root": "010_Research/T/",
           "lead": "T Lead", "roles": [{"agent": "T Analyst"}]}

    def repo(self, d):
        import subprocess
        root = pathlib.Path(d)
        g = lambda *a: subprocess.run(["git", "-c", "core.quotepath=false", *a], cwd=d, capture_output=True, encoding="utf-8")
        g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t"); g("config", "core.autocrlf", "false")
        return root, g

    def write(self, root, rel, text):
        p = root / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(text.encode("utf-8"))

    def run_job(self, root, job, change):
        import time as _t
        with mock.patch.object(runner, "VAULT", root):
            runner.job_snapshot(); _t.sleep(1.1)
            change()
            return runner.git_commit("runner[t]: test", job)

    def test_commit_only_job_paths_in_real_repo(self):
        with tempfile.TemporaryDirectory() as d:
            root, g = self.repo(d)
            self.write(root, "010_Research/T/existing.md", "a"); self.write(root, "030_Agents/runner/runner.py", "x = 1\n")
            g("add", "."); g("commit", "-q", "-m", "init")
            self.write(root, "userwork.md", "wip")                                    # someone else's work in progress (untracked)
            self.write(root, "othersession.md", "staged"); g("add", "othersession.md")           # staged by another session
            def change():
                self.write(root, "010_Research/T/existing.md", "b")                               # edited by the job (in scope)
                self.write(root, "010_Research/T/notes/_collab/output result.md", "new")              # created by the job (name with a space)
                self.write(root, "030_Agents/runner/outputs/261021_1117_T-auto_r1.md", "outputs")   # the runner's output card
                self.write(root, "030_Agents/_status.json", "{}")                       # runner log file
                self.write(root, "030_Agents/runner/runner.py", "x = 2\n")                # another session at the same time (out of scope)
                self.write(root, "015_Projects/TaskA/data/newdoc.md", "doc")            # another session at the same time (out of scope)
            ok, other = self.run_job(root, self.JOB, change)
            self.assertTrue(ok)
            files = g("show", "--name-only", "--format=", "HEAD").stdout.splitlines()
            self.assertEqual(sorted(files), sorted(["010_Research/T/existing.md", "010_Research/T/notes/_collab/output result.md",
                                                    "030_Agents/runner/outputs/261021_1117_T-auto_r1.md", "030_Agents/_status.json"]))
            self.assertEqual(sorted(other), ["015_Projects/TaskA/data/newdoc.md", "030_Agents/runner/runner.py"])
            st = g("status", "--porcelain").stdout
            self.assertIn(" M 030_Agents/runner/runner.py", st)                          # out-of-scope edits stay in the working tree
            self.assertIn("A  othersession.md", st)                                          # another session's staging is untouched
            self.assertNotIn("010_Research/T/", st)                                          # committed paths match the new HEAD in the index too
            self.assertEqual((root / "030_Agents/runner/runner.py").read_text(encoding="utf-8"), "x = 2\n")

    def test_out_of_scope_only_makes_no_commit_and_is_logged(self):
        with tempfile.TemporaryDirectory() as d:
            root, g = self.repo(d)
            self.write(root, "a.md", "a"); g("add", "."); g("commit", "-q", "-m", "init")
            head = g("rev-parse", "HEAD").stdout
            ok, other = self.run_job(root, self.JOB, lambda: self.write(root, "030_Agents/runner/agents.json", "{}"))
            self.assertFalse(ok); self.assertEqual(other, ["030_Agents/runner/agents.json"])
            self.assertEqual(g("rev-parse", "HEAD").stdout, head)
            with tempfile.TemporaryDirectory() as d2:
                log = pathlib.Path(d2) / "_runs.jsonl"
                with mock.patch.object(runner, "RUNLOG", log):
                    runner.log_run(self.JOB, True, ver="r1", other=other)
                row = json.loads(log.read_text(encoding="utf-8"))
                self.assertEqual(row["other changes (not committed)"], ["030_Agents/runner/agents.json"])

    def test_rootless_job_allow_list(self):
        sc = lambda jid, **kw: runner.job_scope(dict({"id": jid, "title": jid}, **kw))
        p = sc("collect-papers")
        self.assertTrue(runner.in_scope("020_Papers/_inbox.md", p))
        self.assertTrue(runner.in_scope("030_Agents/runner/outputs/261021_0830_collect-papers_r57.md", p))
        self.assertTrue(runner.in_scope("030_Agents/runner/_usage.jsonl", p))
        self.assertFalse(runner.in_scope("020_Papers/summaries/Kim-2026-x.md", p))
        self.assertFalse(runner.in_scope("030_Agents/runner/outputs/261021_0900_summarize-papers_r3.md", p))
        self.assertFalse(runner.in_scope("030_Agents/runner/jobs.json", p))
        self.assertTrue(runner.in_scope("020_Papers/summaries/Kim-2026-x.md", sc("summarize-papers")))
        self.assertTrue(runner.in_scope("070_Daily/261021.md", sc("daily-note")))
        self.assertFalse(runner.in_scope("010_Research/StudyA/notes/x.md", sc("daily-note")))
        self.assertTrue(runner.in_scope("010_Research/StudyA/notes/x.md", sc("tidy-work")))
        self.assertFalse(runner.in_scope("010_Research/StudyA/code/x.py", sc("tidy-work")))
        self.assertEqual(sc("unknown-job"), runner.RUNNER_FILES + ["030_Agents/runner/outputs/*_unknown-job_r*.md"])   # unknown jobs: logs and output cards only
        self.assertTrue(runner.in_scope("000_Home/x.md", sc("collect-papers", outputs=["000_Home/"])))      # outputs replaces the defaults
        self.assertFalse(runner.in_scope("020_Papers/_inbox.md", sc("collect-papers", outputs=["000_Home/"])))
        # job with a root: root, scratch, note + outputs
        c = runner.job_scope({"id": "X", "root": "015_Projects/PlanB/", "note": "015_Projects/PlanB/{yymmdd}_plan.md",
                              "scratch": "015_Projects/PlanB/_collab", "outputs": ["020_Papers/summaries/"]})
        self.assertTrue(runner.in_scope("015_Projects/PlanB/261021_plan.md", c))
        self.assertTrue(runner.in_scope("020_Papers/summaries/a.md", c))
        self.assertFalse(runner.in_scope("015_Projects/PlanB2/a.md", c))

    def test_execlog_blob_keeps_only_job_lines(self):
        head = "# Run log\n\n- 2026-10-20 · old line\n\n- 2026-10-19 · older line\n"
        start = head + "- 2026-10-21 · another session before the start (Claude Code)\n"                 # uncommitted since before the job started
        cur = ("# Run log\n\n- 2026-10-21 · 🔭 Scout (collect-papers) · 3 added\n\n- 2026-10-20 · old line\n\n- 2026-10-19 · older line\n"
               "- 2026-10-21 · another session before the start (Claude Code)\n- 2026-10-21 · another session mentioning collect-papers (Claude Code)\n"
               "- 2026-10-21 · unrelated line from another session\n")
        got = runner.execlog_blob(head, start, cur, ["collect-papers", "Literature Scout"])
        self.assertEqual(got, "# Run log\n\n- 2026-10-21 · 🔭 Scout (collect-papers) · 3 added\n\n- 2026-10-20 · old line\n\n- 2026-10-19 · older line\n")
        self.assertIsNone(runner.execlog_blob(head, start, cur, ["weekly-report"]))
        # a job line that was already there before the start does not belong to this run
        self.assertIsNone(runner.execlog_blob(head, cur, cur, ["collect-papers"]))

    def test_execlog_partial_staging_in_real_repo(self):
        with tempfile.TemporaryDirectory() as d:
            root, g = self.repo(d)
            log = "030_Agents/run_log.md"
            self.write(root, log, "# Run log\n\n- 2026-10-20 · old line\n"); g("add", "."); g("commit", "-q", "-m", "init")
            self.write(root, log, "# Run log\n\n- 2026-10-20 · old line\n- 2026-10-21 · session before the start (Claude Code)\n")
            job = {"id": "collect-papers", "title": "Collect papers", "agents": ["Literature Scout"]}
            def change():
                self.write(root, log, "# Run log\n\n- 2026-10-21 · 🔭 Scout (collect-papers) · added\n\n- 2026-10-20 · old line\n"
                                      "- 2026-10-21 · session before the start (Claude Code)\n- 2026-10-21 · session during the job (Claude Code)\n")
                self.write(root, "020_Papers/_inbox.md", "- [ ] new paper\n")
            ok, other = self.run_job(root, job, change)
            self.assertTrue(ok); self.assertEqual(other, [log])          # another session's line remains, so it is also listed as other changes
            self.assertEqual(g("show", "HEAD:" + log).stdout,
                             "# Run log\n\n- 2026-10-21 · 🔭 Scout (collect-papers) · added\n\n- 2026-10-20 · old line\n")
            self.assertIn("session during the job", (root / log).read_text(encoding="utf-8"))   # the working tree is unchanged
            self.assertIn("session before the start", (root / log).read_text(encoding="utf-8"))
            self.assertIn(" M " + log, g("status", "--porcelain").stdout)            # the remaining lines show as uncommitted edits
            self.assertEqual(sorted(g("show", "--name-only", "--format=", "HEAD").stdout.split()), sorted(["020_Papers/_inbox.md", log]))


class OrgTest(unittest.TestCase):
    """Organization: division -> team (teams[] in agents.json) -> member, one team per project."""

    def setUp(self):
        self.tv = TempVault(self)
        self.spec = {"name": "P2", "dep": "Research", "goal": "A second study for P Team", "state": "off", "budget": "none"}

    def test_existing_team_takes_new_project(self):
        before = len(self.tv.read("agents.json")["agents"])
        res = stellabor_admin.create_project(dict(self.spec, owner_team="P Team"))
        self.assertTrue(res["ok"], res["conflicts"])
        adoc = self.tv.read("agents.json")
        self.assertEqual(len(adoc["agents"]), before)                                  # no new members
        self.assertEqual(adoc["teams"][0]["projects"], ["P", "P2"])
        job = next(j for j in self.tv.read("jobs.json")["jobs"] if j.get("project") == "P2")
        self.assertEqual((job["lead"], [r["agent"] for r in job["roles"]]), ("P Lead", ["Theory Analyst", "Computation Analyst"]))
        self.assertEqual(self.tv.read("projects.json")["projects"]["P2"]["team"], "P Team")

    def test_team_from_other_division_conflicts(self):
        res = stellabor_admin.create_project(dict(self.spec, owner_team="Knowledge"))
        self.assertFalse(res["ok"]); self.assertTrue(any("same division" in c for c in res["conflicts"]))
        self.assertFalse((self.tv.vault / "010_Research" / "P2").exists())
        with self.assertRaises(stellabor_admin.AdminError):
            stellabor_admin.create_project(dict(self.spec, owner_team="No such team"))
        with self.assertRaises(stellabor_admin.AdminError):
            stellabor_admin.create_project(dict(self.spec, dep="Operations"))                 # a division without a folder cannot create studies

    def test_rename_keeps_team_lead(self):
        stellabor_admin.save_agent({"id": "P Lead", "name": "P Chief"})
        self.assertEqual(self.tv.read("agents.json")["teams"][0]["lead"], "P Chief")

    def test_new_member_needs_known_team(self):
        with self.assertRaises(stellabor_admin.AdminError):
            stellabor_admin.save_agent({"name": "Ghost", "team": "No such team", "role": "x"})
        self.assertTrue(stellabor_admin.save_agent({"name": "New Librarian", "team": "Knowledge", "role": "tidying"})["new"])

    def test_dashboard_division_from_projects_json(self):
        import dash_api
        (self.tv.vault / "015_Projects" / "Q").mkdir()
        p = self.tv.read("projects.json"); p["projects"]["Q"] = {"state": "off", "division": "Research", "team": "P Team"}; self.tv.write("projects.json", p)
        with mock.patch.object(dash_api, "VAULT", self.tv.vault), mock.patch.object(dash_api, "PROJECTS_JSON", self.tv.runner / "projects.json"),                 mock.patch.object(dash_api, "JOBS_JSON", self.tv.runner / "jobs.json"), mock.patch.dict(dash_api._cache, clear=True):
            deps = {x["id"]: x["dep"] for x in dash_api.project_stats(ttl=0)["projects"]}
        self.assertEqual((deps["P"], deps["Q"], deps["Common"]), ("Research", "Research", "Operations"))


class RealOrgConfigTest(unittest.TestCase):
    """The shipped settings fit together: teams have divisions, projects have teams, job references exist."""

    def test_consistency(self):
        adoc = json.loads(runner.AGENTS.read_text(encoding="utf-8"))
        jobs = json.loads(runner.JOBS.read_text(encoding="utf-8"))["jobs"]
        projs = json.loads(runner.PROJECTS.read_text(encoding="utf-8"))["projects"]
        divs = {d["id"] for d in adoc["divisions"]}
        teams = {t["name"]: t for t in adoc["teams"]}
        ids = {a["id"] for a in adoc["agents"]}
        self.assertEqual({a["team"] for a in adoc["agents"]} - set(teams), set(), "members of unregistered teams")
        for t in teams.values():
            self.assertIn(t["division"], divs, t["name"])
            mem = {a["id"] for a in adoc["agents"] if a["team"] == t["name"]}
            if not mem:
                self.assertNotIn("lead", t, t["name"]); continue      # a team with no members yet: allowed, and it has no lead
            self.assertIn(t.get("lead"), mem, t["name"])
        self.assertEqual(len({t["slug"] for t in teams.values()}), len(teams))
        for name, pr in projs.items():
            self.assertIn(pr.get("division"), divs, name)
            own = pr.get("team"); own = own if isinstance(own, list) else [own]
            self.assertTrue(own and all(o in teams for o in own), name)
            self.assertNotIn("department", pr, name)
        for j in jobs:
            refs = [j.get("lead")] + list(j.get("agents") or []) + [r["agent"] for r in j.get("roles") or []] + [s["agent"] for s in j.get("steps") or []]
            self.assertEqual([r for r in refs if r and r not in ids], [], j["id"])
            if j.get("project") and j["project"] != "Common":
                self.assertIn(j["project"], projs, j["id"])


class SecurityReviewTest(unittest.TestCase):
    """Security Guidance: off by default, commit/full through security_review; collecting code changes and skipping."""

    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp(prefix="stellabor_sg_"))
        self.jobs = self.d / "jobs.json"
        self.jobs.write_text(json.dumps({"jobs": [{"id": "C", "security_review": "commit"}, {"id": "F", "security_review": "full"},
                                                  {"id": "O"}, {"id": "X", "security_review": "odd-value"}]}, ensure_ascii=False), encoding="utf-8")

    def test_process_default_off(self):
        self.assertEqual(_os.environ.get("SECURITY_GUIDANCE_DISABLE"), "1")

    def test_modes(self):
        with mock.patch.object(runner, "JOBS", self.jobs):
            self.assertIsNone(runner.sg_env("O"))
            self.assertIsNone(runner.sg_env("X"))                 # unknown values mean off
            self.assertIsNone(runner.sg_env("no-such-job"))
            c = runner.sg_env("C")
            self.assertNotIn("SECURITY_GUIDANCE_DISABLE", c); self.assertEqual(c["ENABLE_STOP_REVIEW"], "0")
            f = runner.sg_env("F")
            self.assertNotIn("SECURITY_GUIDANCE_DISABLE", f); self.assertNotIn("ENABLE_STOP_REVIEW", f)

    def _git(self, repo, *args):
        import subprocess
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=str(repo), check=True,
                       capture_output=True)

    def test_code_changes_and_skip(self):
        repo = self.d / "vault"; repo.mkdir(); self._git(repo, "init", "-q")
        (repo / "note.md").write_text("x", encoding="utf-8")
        self._git(repo, "add", "."); self._git(repo, "commit", "-qm", "note")
        job = {"id": "S", "skip_if_no_code": True, "code_days": 7, "inputs": ["code_changes"]}
        with mock.patch.object(runner, "VAULT", repo):
            self.assertEqual(runner.code_changes(job), {})
            self.assertIn("no code committed", runner.skip_reason(job))
            (repo / "a.py").write_text("print(1)", encoding="utf-8")
            (repo / "dist").mkdir(); (repo / "dist" / "b.js").write_text("1", encoding="utf-8")
            self._git(repo, "add", "."); self._git(repo, "commit", "-qm", "code")
            self.assertEqual(runner.code_changes(job), {"Vault": ["a.py"]})      # dist/ is left out
            self.assertIsNone(runner.skip_reason(job))
            self.assertIn("`a.py`", runner.gather(job, {}))



class PersonaTest(unittest.TestCase):
    """Expert views: finds definitions in ~/.claude/agents format by name or file name and adds them to the prompt."""

    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp(prefix="stellabor_persona_"))
        (self.d / "testing-reality-checker.md").write_text(
            "---\nname: Reality Checker\ndescription: x\n---\n\n# Reality Checker\nDefault to NEEDS WORK.\n", encoding="utf-8")
        (self.d / "security-x.md").write_text(       # name: in a YAML example in the body is not taken as the name
            "---\nname: Security Architect\n---\n\n```yaml\nname: Deploy to AWS\n```\n" + "z" * 5000, encoding="utf-8")
        self.p = mock.patch.object(runner, "PERSONA_DIR", self.d); self.p.start()
        runner._PERSONA.update(key=None, map={})

    def tearDown(self):
        self.p.stop(); runner._PERSONA.update(key=None, map={})

    def test_name_and_stem_lookup(self):
        self.assertIn("NEEDS WORK", runner.persona_note("reality checker"))
        self.assertIn("NEEDS WORK", runner.persona_note("testing-reality-checker"))
        self.assertEqual(runner.persona_note("Deploy to AWS"), "")
        self.assertEqual(runner.persona_note("Nobody"), "")

    def test_truncate_and_limit(self):
        s = runner.persona_note(["Security Architect", "Reality Checker", "Security Architect"])
        self.assertIn("[Expert view: Security Architect, Reality Checker]", s)
        self.assertIn("rest omitted", s)
        self.assertLess(len(s), 2 * runner.PERSONA_MAX + 1000)
        self.assertTrue(s.endswith(runner.PERSONA_FOOTER))          # the vault rules come last, after the expert text

    def test_job_switch(self):
        ag = {"persona": "Reality Checker"}
        self.assertEqual(runner.agent_persona({}, ag), "Reality Checker")
        self.assertEqual(runner.agent_persona({"persona": "Security Architect"}, ag), "Security Architect")
        self.assertIsNone(runner.agent_persona({"persona": False}, ag))

    def test_env_off(self):
        with mock.patch.dict(_os.environ, {"STELLABOR_PERSONA": "0"}):
            self.assertEqual(runner.persona_note("Reality Checker"), "")

    def test_real_config_names_resolve(self):
        """persona names in agents.json must match installed definitions (skipped when none are installed)."""
        self.p.stop(); runner._PERSONA.update(key=None, map={})
        try:
            real = pathlib.Path.home() / ".claude" / "agents"
            if not any(real.glob("*.md")):
                self.skipTest("no expert definitions installed")
            names = set()
            for a in json.loads(runner.AGENTS.read_text(encoding="utf-8"))["agents"]:
                p = a.get("persona"); names.update([p] if isinstance(p, str) else (p or []))
            with mock.patch.object(runner, "PERSONA_DIR", real):
                self.assertEqual([n for n in sorted(names) if not runner.persona_note(n)], [])
        finally:
            self.p.start()


class LimitWords(unittest.TestCase):
    """A finished report that mentions limits is a success; only error texts pause the runner."""
    def test_reports_are_not_errors(self):
        for x in ("Absorption is the rate limiting step (flip-flop kinetics).", "Detection limit reached at 24 h.", "The counter resets at the limit.", "401 subjects were included"):
            self.assertEqual(runner._fail_kind(x), "", x)

    def test_real_errors(self):
        self.assertEqual(runner._fail_kind("[error] You've hit your usage limit. Resets at 9pm"), "limit")
        self.assertEqual(runner._fail_kind("[error] API rate limit exceeded"), "limit")
        self.assertEqual(runner._fail_kind("[error] The rate limiting step failed to converge"), "error")
        self.assertTrue(runner._is_auth("API Error: 401 unauthorized")); self.assertFalse(runner._is_auth("line 1401 failed"))


class ReportText(unittest.TestCase):
    """Only the final report goes into the notes, not the running commentary before it."""
    def test_report(self):
        r = "## Synthesis\nM1 is met."
        self.assertEqual(runner.report_of(r, "Let me read the file.\n" + r), r)
        long = "The model was fitted. " * 30
        self.assertEqual(runner.report_of(long, "Let me look.\n" * 80 + long), long.strip())
        full = "## Results\n" + long + "\nDone."
        self.assertEqual(runner.report_of("Done.", full), full)          # the report came before the last tool call
        self.assertEqual(runner.report_of("", full), full)

    def test_design_assigns_members_only(self):
        self.assertIn("not to yourself", runner.ASSIGN_RULE)


if __name__ == "__main__":
    unittest.main()


class TestRolesInRound(unittest.TestCase):
    """Rounds per role: working in turns (test -> fix -> retest)."""
    def test_no_rounds_means_all(self):
        roles = [{"agent": "A", "focus": "x"}, {"agent": "B", "focus": "y"}]
        self.assertEqual([r["agent"] for r in runner.roles_in_round(roles, "run")], ["A", "B"])

    def test_filter_by_round(self):
        roles = [{"agent": "Tester", "focus": "t", "rounds": ["playtest", "Review"]},
                 {"agent": "Developer", "focus": "d", "rounds": ["Update"]},
                 {"agent": "review", "focus": "c"}]
        self.assertEqual([r["agent"] for r in runner.roles_in_round(roles, "playtest")], ["Tester", "review"])
        self.assertEqual([r["agent"] for r in runner.roles_in_round(roles, "Update")], ["Developer", "review"])
        self.assertEqual([r["agent"] for r in runner.roles_in_round(roles, "no-such-round")], ["review"])
