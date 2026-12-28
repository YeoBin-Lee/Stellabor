# -*- coding: utf-8 -*-
"""Write API for the Stellabor dashboard (stdlib only), called by the server's POST endpoints.

- create_project(spec, dry_run): the New study wizard. Creates the hub note, milestones.md and notes/, and registers
  one team job (jobs.json), members (agents.json), a track (roadmap.json) and state and budget (projects.json).
  If any file, folder or name clashes, nothing is written.
- save_agent(spec): saves an edited member. A rename updates every reference in agents.json and jobs.json
  (agents, lead, roles[].agent, steps[].agent) and keeps the old name in aliases.
- set_project_settings(spec): daily token budget and team-job time per project.
- today_tokens(), budget_guard(): when today's total in _usage.jsonl passes the budget, the project sleeps for the day.
"""
import datetime, json, os, pathlib, re, threading

HERE = pathlib.Path(__file__).resolve().parent
VAULT = HERE.parents[1]
AGENTS_JSON = HERE / "agents.json"
JOBS_JSON = HERE / "jobs.json"
ROADMAP_JSON = HERE / "roadmap.json"
PROJECTS_JSON = HERE / "projects.json"
USAGE_JSONL = HERE / "_usage.jsonl"
TEMPLATES = VAULT / "040_Templates"
EXECLOG = VAULT / "030_Agents" / "run_log.md"

LOCK = threading.RLock()          # Serializes read-modify-write of the settings files (server threads and runner)
# Organization: division -> team (teams[] in agents.json) -> member (agents[]). Only divisions with a project folder can create studies.
DIVISIONS = [
    {"id": "Executive", "en": "Executive", "desc": "Assigns work, keeps divisions apart, archives approved versions"},
    {"id": "Research", "en": "Research", "desc": "Your own research: projects in 010_Research, split by research team", "folder": "010_Research"},
    {"id": "Projects", "en": "Project", "desc": "External and client projects: 015_Projects", "folder": "015_Projects"},
    {"id": "Operations", "en": "Task", "desc": "Recurring chores: collecting and summarizing papers, daily notes, reports, schedule, quality audits"},
]
DEPS = {"Research": "010_Research", "Projects": "015_Projects"}
DEP_ALIAS = {"Research dept": "Research", "PM": "Projects"}       # Older names
TEMPLATE_OF = {"Research": "Research overview template.md", "Projects": "Project overview template.md"}
STATES = ("on", "sleep", "off")
MODELS = ("auto", "haiku", "sonnet", "opus")
BUDGETS = {"None": 0, "Small": 2000000, "Medium": 5000000, "Large": 12000000}   # Tokens per day (input + output + cache)
TRACK_COLORS = ["#38bdf8", "#f472b6", "#facc15", "#2dd4bf", "#c084fc", "#fb923c", "#a3e635", "#f87171"]
NAME_RE = re.compile(r"^[0-9A-Za-z\uac00-\ud7a3][0-9A-Za-z\uac00-\ud7a3 _.\-()·]{0,39}$")
WIN_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} | {"LPT%d" % i for i in range(1, 10)}
TEAM_PRESETS = {
    "small": [("Lead", "Study design, cycle synthesis and milestone calls", "opus", True),
              ("Analyst", "Literature and evidence analysis, finding gaps", "sonnet", False),
              ("Writer", "Outlines, notes and results", "haiku", False)],
    "standard": [("Lead", "Study design, cycle synthesis and milestone calls", "opus", True),
                 ("Theory and Methods", "Concepts, methods framework and theoretical gaps", "sonnet", False),
                 ("Computation Analyst", "Checking numbers, designing and running analyses", "sonnet", False),
                 ("Validation", "Checking evidence and sources, clinical and practical validity", "sonnet", False),
                 ("Writer", "Outlines, notes and manuscript text", "haiku", False)],
}


class AdminError(ValueError):
    """Input validation failed; the server returns 400."""


def now():
    return datetime.datetime.now()


def _load(p, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if default is not None:
            return json.loads(json.dumps(default))
        raise


def _save(p, data):
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, p)


def check_name(s, what="name"):
    s = (s or "").strip() if isinstance(s, str) else ""
    if not NAME_RE.match(s) or s.endswith((".", " ")) or s.split(".")[0].upper() in WIN_RESERVED or ".." in s:
        raise AdminError("%s must be 1-40 letters, digits, spaces or - _ . ( ) ·: %r" % (what, s[:40]))
    return s


def _line(s, what, limit, required=False):
    s = s if isinstance(s, str) else ("" if s is None else None)
    if s is None:
        raise AdminError("%s has the wrong format" % what)
    s = re.sub(r"\s+", " ", s).strip()
    if required and not s:
        raise AdminError("Please fill in %s" % what)
    if len(s) > limit:
        raise AdminError("%s must be at most %d characters" % (what, limit))
    return s


def norm_model(m):
    m = (m or "auto").strip() if isinstance(m, str) else "auto"
    low = m.lower()
    if low in MODELS:
        return low
    if low in ("auto", "light", "analysis", "lead"):
        return {"light": "haiku", "analysis": "sonnet", "lead": "opus"}.get(low, "auto")
    raise AdminError("Model must be auto, haiku, sonnet or opus: %r" % m[:20])


def _budget(v):
    if v in (None, ""):
        return 0
    if isinstance(v, str):
        v = v.strip().capitalize() if v.strip().capitalize() in BUDGETS else v
    if isinstance(v, str) and v in BUDGETS:
        return BUDGETS[v]
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise AdminError("Budget must be Small, Medium, Large, none or a number of tokens")
    if n < 0 or n > 500000000:
        raise AdminError("Budget must be between 0 and 500 million tokens")
    return n


def _hhmm(v):
    if v in (None, ""):
        return None
    if not isinstance(v, str) or not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", v):
        raise AdminError("Time must be HH:MM")
    return v


def _yaml_str(s):
    return '"%s"' % s.replace("\\", "\\\\").replace('"', '\\"')


def _all_agent_names(agents):
    out = {}
    for a in agents:
        out[a.get("id")] = a.get("id")
        for al in a.get("aliases") or []:
            out.setdefault(al, a.get("id"))
    return out


# ───────────────────────── New study ─────────────────────────
def _hub_text(dep, name, goal, folder, job_id, team, lead, day):
    tpl = (TEMPLATES / TEMPLATE_OF[dep]).read_text(encoding="utf-8")
    t = tpl.replace("{{date:YYYY-MM-DD}}", day).replace("{{title}}", name)
    if dep == "Research":
        t = t.replace('study: ""', "study: " + _yaml_str(name), 1).replace("status: Active", "status: Planned", 1)
        t = t.replace("> One paragraph: what this study does, why, and how.", "> " + goal, 1)
    else:
        t = t.replace('project: ""', "project: " + _yaml_str(name), 1).replace('goal: ""', "goal: " + _yaml_str(goal), 1)
        t = t.replace("> One paragraph: what this project does, why, and for whom.", "> " + goal, 1)
    head = "# %s\n" % name
    note = ("%s\n> Created from the Stellabor dashboard (%s) · team: %s (lead %s) · team job `%s` · [[%s/milestones|milestones]]\n"
            % (head, day, team, lead, job_id, folder))
    return t.replace(head, note, 1) if head in t else t


def _milestone_text(name, goal, folder, lead, day, first_state):
    tag = re.sub(r"[\s()]+", "_", name).strip("_")
    return ("---\ntype: deliverable\nversion: \"0.1\"\nupdated: %s\nstatus: Active\nowner: %s\nfile: \"%s/\"\ntags: [milestones, %s]\n---\n\n"
            "# %s milestones\n\nRelated: [[%s/%s|%s]]\n\n"
            "> [!info] This file is the shared master\n> Under the CLAUDE.md rules it is edited **only by the lead, at the synthesis step**.\n> Members working in parallel write new files instead.\n\n"
            "## Goal\n- %s\n\n"
            "## %s\n\n### M1 · Evidence and current state\n- [ ] List related papers and data, and write down the gap\n\n"
            "## Waiting\n\n### M2 · Method design\n- [ ] \n\n### M3 · Run and validate\n- [ ] \n\n### M4 · Write up\n- [ ] \n"
            % (day, lead, folder, tag, name, folder, name, name, goal, "In progress" if first_state != "off" else "Waiting (created switched off)"))


def _roles_from_spec(spec, name):
    team = spec.get("team") or "small"
    raw = spec.get("roles")
    if raw is None:
        if team not in TEAM_PRESETS:
            raise AdminError("Team must be small or standard")
        raw = [{"name": "%s %s" % (name, t), "role": r, "model": m, "lead": ld} for t, r, m, ld in TEAM_PRESETS[team]]
    if not isinstance(raw, list) or not 2 <= len(raw) <= 7:
        raise AdminError("A team has 2-7 members including the lead")
    roles, seen = [], set()
    for i, r in enumerate(raw):
        if not isinstance(r, dict):
            raise AdminError("Wrong member format")
        nm = check_name(r.get("name"), "member name")
        if nm in seen:
            raise AdminError("Duplicate member name: " + nm)
        seen.add(nm)
        roles.append({"name": nm, "role": _line(r.get("role"), "role", 120, True),
                      "focus": _line(r.get("focus") or r.get("role"), "focus", 400),
                      "model": norm_model(r.get("model")), "lead": bool(r.get("lead")),
                      "avatar": _line(r.get("avatar") or ("🧭" if r.get("lead") else "🔬"), "icon", 8)})
    leads = [r for r in roles if r["lead"]]
    if len(leads) != 1:
        raise AdminError("There must be exactly one lead")
    return roles


# ───────────────────────── Organization (division -> team -> member) ─────────────────────────
def norm_dep(d):
    """Normalizes a division name; older names are accepted. Only divisions with a project folder."""
    d = DEP_ALIAS.get(d, d)
    if d not in DEPS:
        raise AdminError("Division must be one of %s" % " · ".join(DEPS))
    return d


def division_of_folder(rel):
    top = (rel or "").split("/")[0]
    return next((d for d, f in DEPS.items() if f == top), "Operations")


def teams_of(adoc):
    """{team name: team}: teams[] in agents.json plus teams that only appear on members (no division)."""
    out = {t["name"]: dict(t) for t in adoc.get("teams", []) if t.get("name")}
    for a in adoc.get("agents", []):
        out.setdefault(a.get("team"), {"name": a.get("team"), "division": None})
    for name, t in out.items():
        mem = [a["id"] for a in adoc.get("agents", []) if a.get("team") == name]
        t["members"] = mem
        if not t.get("lead") or t["lead"] not in mem:
            t["lead"] = mem[0] if mem else None
    return out


def team_slug(name, taken):
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    base = base if len(base) >= 3 else "team"
    slug, i = base, 2
    while slug in taken:
        slug = "%s-%d" % (base, i); i += 1
    return slug


def collab_job(job_id, project, folder, team, lead, roles, goal, lead_model=None, role_model="sonnet", note_name="auto", extra=""):
    """One team job, shared by the New study wizard and reorganization. roles: [{agent, focus, model?}]"""
    job = {"id": job_id, "title": "%s %s (%s, parallel team)" % (project, note_name, team),
           "agents": [lead] + [r["agent"] for r in roles], "mode": "collab", "lead": lead,
           "trigger": {"type": "manual"}, "phase": project, "review_required": False, "auto_approve": True,
           "project": project, "root": folder + "/", "note": folder + "/notes/{yymmdd}_%s.md" % note_name,
           "scratch": folder + "/notes/_collab", "rounds": ["analysis", "run"],
           "roles": [dict({"agent": r["agent"], "focus": r["focus"]}, **({"model": r["model"]} if r.get("model") not in (None, "auto") else {}))
                     for r in roles],
           "role_model": role_model, "skip_if_unchanged": True,
           "prompt": ("Goal: %s\nWork toward this goal by moving `%smilestones.md` (or the milestones in the hub note) forward one step at a time. "
                      "Mark numbers and references you could not confirm as 'unconfirmed'.%s") % (goal, folder + "/", ("\n" + extra) if extra else ""),
           "created": now().isoformat(timespec="seconds")}
    if lead_model and lead_model != "auto":
        job["lead_model"] = lead_model
    return job


def plan_project(spec):
    """Validates only and works out what would be written. Any clash goes into conflicts (bad input raises AdminError)."""
    if not isinstance(spec, dict):
        raise AdminError("A JSON object is required")
    name = check_name(spec.get("name"), "study name")
    dep = norm_dep(spec.get("dep"))
    goal = _line(spec.get("goal"), "goal", 300, True)
    state = spec.get("state") or "off"
    if state not in STATES:
        raise AdminError("State must be on, sleep or off")
    budget = _budget(spec.get("budget", "Medium"))
    at = _hhmm(spec.get("at"))
    adoc = _load(AGENTS_JSON); agents = adoc.get("agents", [])
    teams = teams_of(adoc)
    owner = spec.get("owner_team")
    conflicts = []
    if owner:                                   # Assign to an existing team: no new members
        if owner not in teams:
            raise AdminError("No such team: %r" % str(owner)[:40])
        t = teams[owner]
        if t.get("division") and t["division"] != dep:
            conflicts.append("%s belongs to %s. Assign %s projects to a team in the same division so material does not mix" % (owner, t["division"], dep))
        team = owner; lead = t["lead"]
        if not lead:
            raise AdminError("This team has no members: " + owner)
        byid = {a["id"]: a for a in agents}
        members = [{"name": m, "role": byid[m].get("role", ""), "focus": byid[m].get("role", ""), "model": "auto"}
                   for m in t["members"] if m != lead][:6]
        if not members and not conflicts:
            raise AdminError("A team job needs at least one member besides the lead: " + owner)
        lead_model = "auto"; new_agents = []
    else:
        roles = _roles_from_spec(spec, name)
        lr = next(r for r in roles if r["lead"]); members = [r for r in roles if not r["lead"]]
        lead = lr["name"]; lead_model = lr["model"]
        team = _line(spec.get("team_name") or (name + " Team"), "team name", 40, True)
        known = _all_agent_names(agents)
        for r in roles:
            if r["name"] in known:
                conflicts.append("Agent name already exists: " + r["name"])
        if team in teams:
            conflicts.append("Team name already exists: " + team)
        new_agents = [{"id": r["name"], "team": team, "avatar": r["avatar"], "role": r["role"]} for r in [lr] + members]
    folder = "%s/%s" % (DEPS[dep], name)
    job_id = name + ("-auto" if dep == "Research" else "-team")

    fdir = VAULT / folder
    if fdir.exists():
        conflicts.append("Folder already exists: " + folder)
    for top in DEPS.values():               # Also refuse folders that differ only in case (Windows)
        base = VAULT / top
        if base.exists() and any(d.name.lower() == name.lower() for d in base.iterdir()) and not fdir.exists():
            conflicts.append("A folder with the same name exists: %s/%s" % (top, name))
    if not (TEMPLATES / TEMPLATE_OF[dep]).exists():
        conflicts.append("Template missing: 040_Templates/" + TEMPLATE_OF[dep])
    jobs = _load(JOBS_JSON).get("jobs", [])
    projs = _load(PROJECTS_JSON, {"projects": {}})
    road = _load(ROADMAP_JSON, {"tracks": []})
    if name in projs.get("projects", {}):
        conflicts.append("Already in projects.json: " + name)
    if any(j.get("project") == name for j in jobs):
        conflicts.append("jobs.json already has a job for this project: " + name)
    if any(j.get("id") == job_id for j in jobs):
        conflicts.append("Job ID already exists: " + job_id)
    if any(t.get("name") == name for t in road.get("tracks", [])):
        conflicts.append("roadmap.json already has this track: " + name)

    day = now().strftime("%Y-%m-%d"); iso = now().isoformat(timespec="seconds")
    used = {t.get("color") for t in road.get("tracks", [])}
    color = next((c for c in TRACK_COLORS if c not in used), TRACK_COLORS[len(used) % len(TRACK_COLORS)])
    job = collab_job(job_id, name, folder, team, lead,
                     [{"agent": r["name"], "focus": r["focus"], "model": r["model"]} for r in members], goal,
                     lead_model=lead_model, note_name="auto" if dep == "Research" else "team")
    proj = {"state": state, "division": dep, "team": team, "desc": goal, "created": iso}
    if budget:
        proj["budget"] = budget
    if at:
        proj["at"] = at
    first = "Active" if state != "off" else "Waiting"
    track = {"name": name, "color": color, "milestones": [
        {"id": "M1", "title": "Evidence and current state", "status": first, "note": ""},
        {"id": "M2", "title": "Method design", "status": "Waiting", "note": ""},
        {"id": "M3", "title": "Run and validate", "status": "Waiting", "note": ""},
        {"id": "M4", "title": "Write up", "status": "Waiting", "note": ""}]}
    team_entry = None
    if not owner:
        team_entry = {"name": team, "division": dep, "lead": lead, "slug": team_slug(name, {t.get("slug") for t in adoc.get("teams", [])}),
                      "scope": folder, "projects": [name]}
    files = [folder + "/" + name + ".md", folder + "/milestones.md", folder + "/notes/"]
    configs = ["030_Agents/runner/jobs.json: job %s" % job_id,
               ("030_Agents/runner/agents.json: %s, %d members (%s)" % (team, len(new_agents), dep)) if new_agents
               else "030_Agents/runner/agents.json: added to the projects of %s (no new members)" % team,
               "030_Agents/runner/roadmap.json: track %s" % name,
               "030_Agents/runner/projects.json: %s (%s · %s · %s%s)" % (name, dep, team, state, (", {:,} tokens a day".format(budget)) if budget else "")]
    return {"name": name, "dep": dep, "goal": goal, "state": state, "folder": folder, "job": job, "agents": new_agents,
            "team": team, "team_entry": team_entry, "owner": owner, "lead": lead, "project": proj, "track": track,
            "files": files, "configs": configs, "conflicts": conflicts, "day": day}


def create_project(spec, dry_run=False):
    with LOCK:
        plan = plan_project(spec)
        out = {"ok": not plan["conflicts"], "name": plan["name"], "files": plan["files"], "configs": plan["configs"],
               "conflicts": plan["conflicts"], "job": plan["job"]["id"], "team": plan["team"], "division": plan["dep"],
               "dry_run": bool(dry_run)}
        if plan["conflicts"] or dry_run:
            return out
        folder = VAULT / plan["folder"]
        hub = _hub_text(plan["dep"], plan["name"], plan["goal"], plan["folder"], plan["job"]["id"], plan["team"], plan["lead"], plan["day"])
        ms = _milestone_text(plan["name"], plan["goal"], plan["folder"], plan["lead"], plan["day"], plan["state"])
        # 1) Folders and files: create only (exist_ok=False, mode 'x'). Stops here if anything exists.
        folder.mkdir(parents=False, exist_ok=False)
        (folder / "notes").mkdir(exist_ok=False)
        for fn, text in ((plan["name"] + ".md", hub), ("milestones.md", ms)):
            with open(folder / fn, "x", encoding="utf-8", newline="\n") as f:
                f.write(text)
        # 2) Settings: append only, never touch existing entries
        a = _load(AGENTS_JSON); a.setdefault("agents", []).extend(plan["agents"])
        if plan["team_entry"]:
            a.setdefault("teams", []).append(plan["team_entry"])
        else:
            for t in a.get("teams", []):
                if t.get("name") == plan["team"] and plan["name"] not in t.setdefault("projects", []):
                    t["projects"].append(plan["name"])
        _save(AGENTS_JSON, a)
        j = _load(JOBS_JSON); j.setdefault("jobs", []).append(plan["job"]); _save(JOBS_JSON, j)
        r = _load(ROADMAP_JSON, {"tracks": []}); r.setdefault("tracks", []).append(plan["track"]); _save(ROADMAP_JSON, r)
        p = _load(PROJECTS_JSON, {"projects": {}}); p.setdefault("projects", {})[plan["name"]] = plan["project"]; _save(PROJECTS_JSON, p)
        execlog("Stellabor dashboard · new study [[%s/%s|%s]] created (%s · %s%s · team job `%s` · %s): hub, milestones and notes/ created; jobs, agents, roadmap and projects registered. Nothing overwritten, sent or deleted."
                % (plan["folder"], plan["name"], plan["name"], plan["dep"], plan["team"],
                   (" with %d new members" % len(plan["agents"])) if plan["agents"] else " assigned", plan["job"]["id"],
                   {"on": "on", "sleep": "sleep", "off": "off"}[plan["state"]]))
        return out


def execlog(text):
    try:
        prev = EXECLOG.read_text(encoding="utf-8") if EXECLOG.exists() else ""
        with open(EXECLOG, "a", encoding="utf-8", newline="\n") as f:
            f.write(("" if prev.endswith("\n") or not prev else "\n") + "- %s · %s\n" % (now().strftime("%Y-%m-%d"), text))
    except Exception:
        pass


# ───────────────────────── Saving a member ─────────────────────────
def _rename_in_job(job, old, new):
    n = 0
    if isinstance(job.get("agents"), list):
        job["agents"] = [new if x == old else x for x in job["agents"]]
        n += job["agents"].count(new)
    if job.get("lead") == old:
        job["lead"] = new; n += 1
    for key in ("roles", "steps"):
        for r in job.get(key) or []:
            if isinstance(r, dict) and r.get("agent") == old:
                r["agent"] = new; n += 1
    return n


def _set_or_pop(d, k, v, drop):
    if v == drop or v is None:
        d.pop(k, None)
    else:
        d[k] = v


def save_agent(spec):
    """spec: {id (current name; omit for a new member), name, avatar, role, team (new member), focus, model, write (bool), active (bool), job (job ID in scope, optional)}"""
    if not isinstance(spec, dict):
        raise AdminError("A JSON object is required")
    with LOCK:
        adoc = _load(AGENTS_JSON); jdoc = _load(JOBS_JSON)
        agents = adoc.setdefault("agents", []); jobs = jdoc.setdefault("jobs", [])
        old = spec.get("id")
        new_name = check_name(spec.get("name") or old, "member name")
        scope = spec.get("job") or None
        if scope is not None and not any(j.get("id") == scope for j in jobs):
            raise AdminError("No such job: %r" % str(scope)[:40])
        if old:
            ag = next((a for a in agents if a.get("id") == old), None)
            if ag is None:
                raise AdminError("No such agent: %r" % str(old)[:40])
        else:
            team = _line(spec.get("team"), "team", 40, True)
            if team not in teams_of(adoc):
                raise AdminError("No such team: %r. Members can only join teams listed in agents.json" % team)
            ag = {"id": new_name, "team": team, "avatar": "🛰️", "role": ""}
        known = _all_agent_names(agents)
        if new_name != old and new_name in known and known[new_name] != old:
            raise AdminError("Name already in use: " + new_name)
        if "avatar" in spec:
            ag["avatar"] = _line(spec.get("avatar"), "icon", 8, True)
        if "role" in spec:
            ag["role"] = _line(spec.get("role"), "role", 120, True)
        model = norm_model(spec.get("model")) if "model" in spec else None
        write = spec.get("write") if isinstance(spec.get("write"), bool) else None
        active = spec.get("active") if isinstance(spec.get("active"), bool) else None
        focus = _line(spec.get("focus"), "focus", 400) if "focus" in spec else None
        if model is not None:
            _set_or_pop(ag, "model", model, "auto")
        if write is not None:
            _set_or_pop(ag, "write", write, True)
        if active is not None:
            _set_or_pop(ag, "active", active, True)
        renamed = 0
        if old and new_name != old:
            renamed = sum(_rename_in_job(j, old, new_name) for j in jobs)
            al = [x for x in (ag.get("aliases") or []) if x != new_name]
            if old not in al:
                al.append(old)
            ag["aliases"] = al
            ag["id"] = new_name
            for t in adoc.get("teams", []):          # Team lead follows the new name
                if t.get("lead") == old:
                    t["lead"] = new_name; renamed += 1
        if not old:
            agents.append(ag)
            for t in adoc.get("teams", []):          # the first member of a new team leads it
                if t.get("name") == ag["team"] and not t.get("lead"):
                    t["lead"] = new_name
        aid = ag["id"]
        touched = []
        for j in jobs:
            if scope and j.get("id") != scope:
                continue
            hit = False
            if not old and scope and j.get("mode") == "collab":       # New member -> add as a role in that team job
                j.setdefault("agents", []).append(aid)
                j.setdefault("roles", []).append({"agent": aid, "focus": focus or ag.get("role", "")})
            for r in j.get("roles") or []:
                if r.get("agent") != aid:
                    continue
                hit = True
                if focus is not None:
                    r["focus"] = focus
                if model is not None:
                    _set_or_pop(r, "model", model, "auto")
                if write is not None:
                    _set_or_pop(r, "write", write, True)
            for s in j.get("steps") or []:
                if s.get("agent") == aid:
                    hit = True
                    if model is not None:
                        _set_or_pop(s, "model", model, "auto")
                    if write is not None:
                        _set_or_pop(s, "write", write, True)
            if j.get("mode") == "collab" and j.get("lead") == aid:
                hit = True
                if model is not None:
                    _set_or_pop(j, "lead_model", model, "auto")
            elif j.get("mode") != "collab" and not j.get("steps") and (j.get("agents") or []) == [aid]:
                hit = True                                            # A single job done by this member alone -> job model
                if model is not None:
                    _set_or_pop(j, "model", model, "auto")
            if hit:
                touched.append(j.get("id"))
        _save(AGENTS_JSON, adoc); _save(JOBS_JSON, jdoc)
        return {"ok": True, "id": aid, "old": old, "renamed_refs": renamed, "jobs": touched, "aliases": ag.get("aliases", []),
                "new": not old}


# ───────────────────────── Project settings and budget ─────────────────────────
def set_project_settings(spec):
    if not isinstance(spec, dict):
        raise AdminError("A JSON object is required")
    name = spec.get("id")
    with LOCK:
        p = _load(PROJECTS_JSON, {"projects": {}})
        if name not in p.setdefault("projects", {}):
            if name == "Common" or any(j.get("project") == name for j in _load(JOBS_JSON).get("jobs", [])) or \
                    any((VAULT / top / str(name)).is_dir() for top in DEPS.values()):
                p["projects"][name] = {"state": "on" if name == "Common" else "off"}
            else:
                raise AdminError("No such project: %r" % str(name)[:40])
        pr = p["projects"][name]
        if "budget" in spec:
            b = _budget(spec.get("budget"))
            _set_or_pop(pr, "budget", b, 0)
        if "at" in spec:
            _set_or_pop(pr, "at", _hhmm(spec.get("at")), None)
        _save(PROJECTS_JSON, p)
        return {"ok": True, "id": name, "budget": pr.get("budget", 0), "at": pr.get("at")}


def usage_tokens(row):
    return sum(int(row.get(k) or 0) for k in ("in", "out", "cache_read", "cache_write"))


def today_tokens(day=None, path=None):
    """{project: tokens today}: input + output + cache read/write, same basis as the Tokens & cost screen."""
    day = day or now().strftime("%Y-%m-%d"); path = path or USAGE_JSONL
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if day not in line[:40]:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if str(r.get("ts", "")).startswith(day):
                    k = r.get("project") or "Common"
                    out[k] = out.get(k, 0) + usage_tokens(r)
    except FileNotFoundError:
        pass
    return out


def budget_guard(day=None, on_change=None):
    """An active project over budget sleeps for the day; when the date changes it returns to its earlier state.
    Returns [(project, 'sleep'|'restore', tokens today, budget)]"""
    day = day or now().strftime("%Y-%m-%d")
    used = today_tokens(day)
    changes = []
    with LOCK:
        try:
            p = _load(PROJECTS_JSON)
        except Exception:
            return changes
        for name, pr in (p.get("projects") or {}).items():
            if not isinstance(pr, dict):
                continue
            mark = pr.get("budget_sleep")
            if mark and mark != day:
                if pr.get("state") == "sleep":
                    pr["state"] = pr.get("state_before_budget") or "on"
                pr.pop("budget_sleep", None); pr.pop("state_before_budget", None)
                changes.append((name, "restore", used.get(name, 0), int(pr.get("budget") or 0)))
                continue
            b = int(pr.get("budget") or 0)
            if b and pr.get("state") == "on" and used.get(name, 0) >= b and not mark:
                pr["state_before_budget"] = "on"; pr["budget_sleep"] = day; pr["state"] = "sleep"
                pr["changed"] = now().isoformat(timespec="seconds")
                changes.append((name, "sleep", used.get(name, 0), b))
        if changes:
            _save(PROJECTS_JSON, p)
    for c in changes:
        if on_change:
            try:
                on_change(*c)
            except Exception:
                pass
    return changes


# ───────────────────────── Teams, members and jobs: create, edit, remove ─────────────────────────
JOB_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def save_team(spec):
    """spec: {old (current name; omit for a new team), name, division, scope, lead}. A rename updates members and projects."""
    if not isinstance(spec, dict):
        raise AdminError("A JSON object is required")
    with LOCK:
        adoc = _load(AGENTS_JSON); pdoc = _load(PROJECTS_JSON)
        teams = adoc.setdefault("teams", []); old = spec.get("old") or None
        name = check_name(spec.get("name"), "team name")
        if any(t.get("name") == name for t in teams) and name != old:
            raise AdminError("Team name already exists: " + name)
        if old:
            t = next((x for x in teams if x.get("name") == old), None)
            if t is None:
                raise AdminError("No such team: %r" % str(old)[:40])
        else:
            t = {"name": name, "slug": team_slug(name, {x.get("slug") for x in teams}), "projects": []}
        div = spec.get("division") or t.get("division")
        if div not in [d.get("id") for d in adoc.get("divisions", [])]:
            raise AdminError("No such division: %r" % str(div)[:40])
        if old and div != t.get("division") and (t.get("projects") or []):
            raise AdminError("This team has projects, so its division cannot change")
        lead = spec.get("lead") or t.get("lead")
        if lead and not any(a.get("id") == lead and a.get("team") == (old or name) for a in adoc.get("agents", [])):
            raise AdminError("The lead must be a member of this team")
        t.update(name=name, division=div, scope=_line(spec.get("scope"), "scope", 200))
        if lead:
            t["lead"] = lead
        if old and name != old:
            for a in adoc.get("agents", []):
                if a.get("team") == old:
                    a["team"] = name
            for p in (pdoc.get("projects") or {}).values():
                own = p.get("team")
                p["team"] = [name if x == old else x for x in own] if isinstance(own, list) else (name if own == old else own)
                if p["team"] is None:
                    p.pop("team")
            _save(PROJECTS_JSON, pdoc)
        if not old:
            teams.append(t)
        _save(AGENTS_JSON, adoc)
        return {"ok": True, "team": name, "old": old, "new": not old}


def delete_team(spec):
    """Removes an empty team. Members and projects have to be moved or removed first."""
    name = (spec or {}).get("name")
    with LOCK:
        adoc = _load(AGENTS_JSON); pdoc = _load(PROJECTS_JSON)
        t = next((x for x in adoc.get("teams", []) if x.get("name") == name), None)
        if t is None:
            raise AdminError("No such team: %r" % str(name)[:40])
        mem = [a["id"] for a in adoc.get("agents", []) if a.get("team") == name]
        if mem:
            raise AdminError("Remove its members first: " + ", ".join(mem))
        own = [k for k, p in (pdoc.get("projects") or {}).items() if name in (p.get("team") if isinstance(p.get("team"), list) else [p.get("team")])]
        if own:
            raise AdminError("This team is assigned to: " + ", ".join(own))
        adoc["teams"].remove(t); _save(AGENTS_JSON, adoc)
        return {"ok": True, "team": name}


def delete_agent(spec):
    """Removes a member. Refuses while a job needs the member, so no job is left without an agent."""
    aid = (spec or {}).get("id")
    with LOCK:
        adoc = _load(AGENTS_JSON); jdoc = _load(JOBS_JSON)
        ag = next((a for a in adoc.get("agents", []) if a.get("id") == aid), None)
        if ag is None:
            raise AdminError("No such agent: %r" % str(aid)[:40])
        for j in jdoc.get("jobs", []):
            refs = [r.get("agent") for r in (j.get("roles") or []) + (j.get("steps") or [])] + list(j.get("agents") or []) + [j.get("lead")]
            if aid not in refs:
                continue
            others = [r for r in j.get("roles") or [] if r.get("agent") != aid]
            if j.get("mode") == "collab" and j.get("lead") != aid and others:
                j["roles"] = others; j["agents"] = [x for x in j.get("agents") or [] if x != aid]
                continue
            raise AdminError("'%s' is needed by the job '%s'. Give that job to someone else first" % (aid, j.get("title") or j.get("id")))
        rest = [a["id"] for a in adoc["agents"] if a.get("team") == ag.get("team") and a["id"] != aid]
        for t in adoc.get("teams", []):
            if t.get("lead") == aid:
                if rest:
                    raise AdminError("'%s' leads %s. Choose another lead with Edit team first" % (aid, t.get("name")))
                t.pop("lead")
        adoc["agents"].remove(ag); _save(AGENTS_JSON, adoc); _save(JOBS_JSON, jdoc)
        return {"ok": True, "id": aid}


def _trigger(tr):
    typ = (tr or {}).get("type")
    if typ == "daily":
        return {"type": "daily", "at": _hhmm(tr.get("at")) or "09:00"}
    if typ == "weekly":
        if tr.get("day") not in JOB_DAYS:
            raise AdminError("Choose a day of the week")
        return {"type": "weekly", "day": tr["day"], "at": _hhmm(tr.get("at")) or "09:00"}
    if typ == "interval":
        try:
            n = int(tr.get("minutes"))
        except (TypeError, ValueError):
            n = 0
        if not 15 <= n <= 10080:
            raise AdminError("The interval must be 15 to 10080 minutes")
        return {"type": "interval", "minutes": n}
    if typ in ("manual", "on_deliverable"):
        return {"type": typ}
    raise AdminError("Choose when the job runs")


def _out_folder(v):
    v = _line(v, "output folder", 120, True).replace("\\", "/").strip("/")
    parts = v.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") or re.search(r'[<>:"|?*]', p) for p in parts):
        raise AdminError("The output folder must be a folder inside the vault, e.g. 010_Research/My study")
    if parts[0] == "030_Agents":
        raise AdminError("Jobs cannot write to Stellabor's own folder (030_Agents)")
    return v + "/"


def save_job(spec):
    """spec: {id (omit for a new job), title, agent, prompt, trigger, auto, model, folder (new or custom jobs)}. Team jobs: title and prompt only."""
    if not isinstance(spec, dict):
        raise AdminError("A JSON object is required")
    with LOCK:
        jdoc = _load(JOBS_JSON); adoc = _load(AGENTS_JSON); jobs = jdoc.setdefault("jobs", [])
        jid = spec.get("id") or None
        title = _line(spec.get("title"), "job name", 60, True)
        prompt = spec.get("prompt") if isinstance(spec.get("prompt"), str) else ""
        prompt = prompt.strip()
        if not prompt:
            raise AdminError("Please describe what the agent should do")
        if len(prompt) > 8000:
            raise AdminError("The instructions must be at most 8000 characters")
        if jid:
            j = next((x for x in jobs if x.get("id") == jid), None)
            if j is None:
                raise AdminError("No such job: %r" % str(jid)[:40])
        else:
            base = re.sub(r"[^\w]+", "-", title.lower()).strip("-_") or "job"
            taken = {x.get("id") for x in jobs}; jid = base; n = 2
            while jid in taken:
                jid = "%s-%d" % (base, n); n += 1
            j = {"id": jid, "custom": True, "phase": "Working", "review_required": False, "auto_approve": True}
        new = dict(j, title=title, prompt=prompt)
        if j.get("mode") != "collab":
            agent = spec.get("agent")
            if agent not in [a.get("id") for a in adoc.get("agents", [])]:
                raise AdminError("Choose an agent for this job")
            if not j.get("steps"):
                new["agents"] = [agent]
            new["trigger"] = _trigger(spec.get("trigger")); new["auto"] = spec.get("auto") is True and new["trigger"]["type"] in ("daily", "weekly", "interval")
            m = norm_model(spec.get("model")); new["model"] = "sonnet" if m == "auto" else m
            if new.get("custom"):
                new["outputs"] = [_out_folder(spec.get("folder"))]
        if j in jobs:
            jobs[jobs.index(j)] = new
        else:
            jobs.append(new)
        _save(JOBS_JSON, jdoc)
        return {"ok": True, "id": jid, "new": not spec.get("id")}


def delete_job(spec):
    """Removes a job definition. Files it has written stay. Team jobs belong to a study and are switched off instead."""
    jid = (spec or {}).get("id")
    with LOCK:
        jdoc = _load(JOBS_JSON)
        j = next((x for x in jdoc.get("jobs", []) if x.get("id") == jid), None)
        if j is None:
            raise AdminError("No such job: %r" % str(jid)[:40])
        if j.get("mode") == "collab":
            raise AdminError("This is a study's team job. Switch the study off instead")
        jdoc["jobs"].remove(j); _save(JOBS_JSON, jdoc)
        return {"ok": True, "id": jid}
