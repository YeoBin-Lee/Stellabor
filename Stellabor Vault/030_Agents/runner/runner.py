#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stellabor runner: storage = Obsidian vault, thinking = Claude (local claude CLI), display = local dashboard (SSE).
Jobs and agents are defined in agents.json and jobs.json; no code changes needed.

  python runner.py --demo                  # demo of the dashboard without setup
  python runner.py --serve                 # dashboard only
  python runner.py --job collect-papers    # run one job once (claude CLI)
  python runner.py --loop 60               # check the schedule every 60 s and run jobs that are due
Rules: no made-up data; work inside the vault is approved in advance; sending, submitting and deleting are left to a person.
"""
import argparse, os, sys, subprocess, time, datetime, json, pathlib, threading, re, hashlib
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass
import server
from server import bus
import stellabor_admin
import stellabor_settings
import evidence_gate
import stellabor_decide
stellabor_settings.apply_env()      # How to connect to Claude (my login or my API key), applied to every claude call from this process
# If the Security Guidance plugin is installed, its hook also reviews the git diff after every claude -p reply.
# Runner outputs are mostly notes and several sessions share one working tree, so it is switched off here by default.
# A job that commits code can turn it on with "security_review": "commit".
# Interactive sessions are not affected.
os.environ.setdefault("SECURITY_GUIDANCE_DISABLE", "1")
SG_MODES = ("off", "commit", "full")

RUNNER = pathlib.Path(__file__).resolve().parent
VAULT  = RUNNER.parents[1]
AGENTS = RUNNER / "agents.json"
JOBS   = RUNNER / "jobs.json"
SCHED  = RUNNER / "_schedule_state.json"
OUTDIR = RUNNER / "outputs"
PROJECTS = RUNNER / "projects.json"      # project on/sleep/off + default models
USAGE  = RUNNER / "_usage.jsonl"         # one line of tokens and cost per claude call
RUNLOG = RUNNER / "_runs.jsonl"       # one line per job run, success or failure
CLAUDE = os.environ.get("CLAUDE_BIN", "claude")

# ── No console windows on Windows when calling claude or git ──
_CREATE_NO_WINDOW = 0x08000000
def _hidden_kw():
    """Shared kwargs that keep subprocess calls from opening a window."""
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    return {"creationflags": _CREATE_NO_WINDOW, "startupinfo": si}

def _claude_argv(args):
    """Builds argv for claude, resolving the executable so no cmd /c wrapper is needed."""
    import shutil
    exe = shutil.which(CLAUDE) or CLAUDE
    return [exe] + args
RL_UNTIL = [0.0]
def _is_rl(t):
    tl = (t or "").lower()
    return ("session limit" in tl) or ("usage limit" in tl) or bool(re.search(r"\brate limit(?!ing)", tl)) or ("limit reached" in tl) or ("resets" in tl and "limit" in tl)
PORT   = int(os.environ.get("DASH_PORT", "8765"))
WD = {"mon":0,"tue":1,"wed":2,"thu":3,"fri":4,"sat":5,"sun":6}

def load_cfg():
    a = json.loads(AGENTS.read_text(encoding="utf-8"))
    j = json.loads(JOBS.read_text(encoding="utf-8"))
    return a.get("agents", []), j

def now(): return datetime.datetime.now()
def today_str(): return now().strftime("%Y-%m-%d")
def isoweek_str():
    y, w, _ = now().isocalendar(); return "%d-W%02d" % (y, w)
def yymmdd(d=None): return (d or now()).strftime("%y%m%d")
def weekfile_str():
    """Weekly report file name: YYMMDD of that ISO week's Monday + _W##."""
    t = now(); mon = t - datetime.timedelta(days=t.weekday()); return "%s_W%02d" % (yymmdd(mon), t.isocalendar()[1])
def fill(s):
    """Placeholders in prompts and paths: {today}=YYYY-MM-DD (text, front matter), {yymmdd}=file names, {isoweek}, {weekfile}."""
    return (s or "").replace("{today}", today_str()).replace("{yymmdd}", yymmdd()) \
                    .replace("{isoweek}", isoweek_str()).replace("{weekfile}", weekfile_str())

# ---------- Project on/sleep/off and models ----------
PROJ_DEFAULT = {"default_models": {"light": "haiku", "analysis": "sonnet", "lead": "opus"},
                "collab_at": "10:00", "projects": {"Common": {"state": "on"}}}
STATES = ("on", "sleep", "off")
def load_projects():
    try:
        p = json.loads(PROJECTS.read_text(encoding="utf-8"))
    except Exception:
        p = {}
    for k, v in PROJ_DEFAULT.items():
        p.setdefault(k, json.loads(json.dumps(v)))
    p["projects"].setdefault("Common", {"state": "on"})
    return p
def save_projects(p):
    with stellabor_admin.LOCK:
        PROJECTS.write_text(json.dumps(p, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
def job_project(job):
    return job.get("project") or "Common"
def project_state(projs, name):
    st = (projs.get("projects", {}).get(name) or {}).get("state")
    return st if st in STATES else ("on" if name == "Common" else "off")
def set_project_state(name, state):
    if state not in STATES: raise ValueError("state must be on, sleep or off")
    with stellabor_admin.LOCK:
        p = load_projects(); p["projects"].setdefault(name, {})["state"] = state
        p["projects"][name]["changed"] = now().isoformat(timespec="seconds"); save_projects(p); return p
MODEL_ALIAS = {"auto": None, "": None, None: None, "light": "haiku", "analysis": "sonnet", "lead": "opus"}
def _norm_model(m, base):
    m = MODEL_ALIAS.get(m, m)
    return base.get(m, m) if m in base else m
def pick_model(job, projs, kind="single", role=None, agent=None):
    """kind: single (ordinary job), lead (design and synthesis), role (member). Sleeping projects always use the light model.
    Precedence: member = roles[].model > agents.json model > job role_model > default 'analysis';
    lead = job lead_model > agent model > 'lead'; single = job model > step model > agent model > 'analysis'"""
    base = projs.get("default_models", PROJ_DEFAULT["default_models"])
    if project_state(projs, job_project(job)) == "sleep":
        return base.get("light", "haiku")
    am = _norm_model((agent or {}).get("model"), base)
    if kind == "lead":
        m = _norm_model(job.get("lead_model"), base) or am or base.get("lead")
    elif kind == "role":
        m = _norm_model((role or {}).get("model"), base) or am or _norm_model(job.get("role_model"), base) or base.get("analysis")
    else:
        m = _norm_model((role or {}).get("model"), base) or _norm_model(job.get("model"), base) or am or base.get("analysis")
    return m

# ---------- Member settings (agents.json: model, write, active, aliases) ----------
def agent_map():
    """{id or old name (aliases): agent dict}, so old names still resolve after a rename."""
    try:
        agents = json.loads(AGENTS.read_text(encoding="utf-8")).get("agents", [])
    except Exception:
        agents = []
    m = {}
    for a in agents:
        m[a.get("id")] = a
    for a in agents:
        for al in a.get("aliases") or []:
            m.setdefault(al, a)
    return m
def can_write(role, agent):
    """Permission to write files: roles[]/steps[].write > agent write > default True. False = read-only (the runner saves what it returns)."""
    for src in (role or {}, agent or {}):
        if isinstance(src.get("write"), bool):
            return src["write"]
    return True
def is_active(agent):
    return (agent or {}).get("active", True) is not False

def init_roster(agents):
    for a in agents:
        bus.upsert_agent(a["id"], team=a.get("team",""), avatar=a.get("avatar","🤖"),
                         role=a.get("role",""), state="idle", task="", progress=0)

# ---------- Collecting inputs ----------
def sh(cmd):
    try:
        r = subprocess.run(cmd, cwd=str(VAULT), capture_output=True, encoding='utf-8', errors='replace', timeout=30, **_hidden_kw())
        return (r.stdout or "").strip()
    except Exception:
        return ""

CODE_EXT = (".py", ".pyw", ".js", ".mjs", ".ts", ".tsx", ".html", ".ps1", ".sh", ".sas", ".r")
CODE_SKIP = ("/dist/", "/node_modules/", "/outputs/", "/_old/")
def code_changes(job):
    """Code files committed in the last code_days days (default 7) -> {repository: [paths]}: the vault plus the job's code_repos. Missing files are skipped."""
    days = int(job.get("code_days") or 7); out = {}
    for repo in ["."] + list(job.get("code_repos") or []):
        cwd = VAULT if repo == "." else pathlib.Path(repo)
        if not (cwd / ".git").exists():
            continue
        try:
            r = subprocess.run(["git", "-c", "core.quotepath=false", "log", "--since=%d.days" % days, "--name-only", "--format="],
                               cwd=str(cwd), capture_output=True, encoding="utf-8", errors="replace", timeout=60, **_hidden_kw())
        except Exception:
            continue
        files = sorted({l.strip().strip('"') for l in (r.stdout or "").splitlines()
                        if l.strip().lower().endswith(CODE_EXT) and not any(s in "/" + l.strip() for s in CODE_SKIP)})
        files = [f for f in files if (cwd / f).exists()]
        if files:
            out["Vault" if repo == "." else repo] = files
    return out

def gather(job, cfg):
    want = job.get("inputs", []); parts = []
    if "code_changes" in want:
        cc = code_changes(job); n = sum(len(v) for v in cc.values())
        rows = [(repo, f) for repo, fs in cc.items() for f in fs]      # runner and dashboard code first, so it is not cut off
        rows.sort(key=lambda x: (not (x[0] != "Vault" or x[1].startswith("030_Agents/")), x[0], x[1]))
        lines = ["- %s: `%s`" % rf for rf in rows[:120]]
        parts.append("[code_changes: last %d days, %d code files committed]\n" % (int(job.get("code_days") or 7), n)
                     + ("\n".join(lines) if lines else "(none)"))
    if "gitdiff" in want:
        st = sh(["git", "status", "--porcelain"])
        lines = [l for l in st.splitlines() if "030_Agents/runner/" not in l][:60]
        parts.append("[gitdiff: files changed by the user]\n" + ("\n".join(lines) if lines else "(no changes)"))
    if "inbox" in want:
        p = VAULT / cfg.get("inbox_path", "000_Home/inbox.md")
        items = []
        if p.exists():
            items = [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip().startswith("- [ ]")][:40]
        parts.append("[inbox: open notes from the user]\n" + ("\n".join(items) if items else "(none)"))
    if "week_notes" in want:
        d = VAULT / "070_Daily"
        files = sorted([f.name for f in d.glob("*.md")])[-7:] if d.exists() else []
        parts.append("[recent daily notes]\n" + ("\n".join(files) if files else "(none)"))
    if "latest_deliverable" in want:
        dv = bus.state.get("deliverables", [])
        parts.append("[latest output]\n" + (json.dumps(dv[0], ensure_ascii=False) if dv else "(none)"))
    txt = "\n\n".join(parts)
    return txt[:6000]

# Writing rule added to every job: readable at first reading. Pushing for "short and dense" produces noun piles and missing connectives.
# "readable": false removes it; "paper": true adds the manuscript rule.
WRITING_RULE = ("[Writing] Write so that a person understands it on first reading. Fewer words is not the goal. "
                "(1) Short sentences: one idea each. "
                "(2) Unpack noun piles: 'horror movie soundtrack generator' -> 'a generator of soundtracks for horror movies'. "
                "Use verbs instead of strings of nouns. "
                "(3) Make the links clear: show why, so and but between sentences, and do not drop words such as 'that'. "
                "(4) Put the verb right after the subject; do not wedge long modifiers or brackets between them. "
                "(5) Do not write about things as if they were people ('swallows the error'). "
                "(6) Avoid words that read as machine-written: delve, underscore, showcase, intricate, pivotal (except 'pivotal trial'), "
                "meticulous·realm·groundbreaking, 'it is important to note'·'plays a crucial role'·'sheds light on'·'paves the way', "
                "trailing ', highlighting ...' clauses and em dashes. "
                "Say what was shown (numbers, comparisons) instead of adding emphasis. Do not force synonyms, and do not change hedges, statistics or the strength of a claim. "
                "If a length limit, style guide or template applies, follow it and write this way within it.")
PAPER_RULE = ("[Manuscript] Aim for the level of Nature, The Lancet, NEJM, JAMA, BMJ or a JCR top-5% journal. "
              "Before writing or editing a manuscript (including abstract, response letter and cover letter), read `040_Templates/Manuscript writing guide.md` and follow it (check yourself against §9). "
              "After writing, check the file with `py 030_Agents/runner/stellabor_manuscript.py <manuscript> --no-llm --trace <evidence files>`, "
              "fix the 🔴 and 🟡 findings and numbers without evidence, then finish. Do not add numbers or references that are not in the evidence files.")


def writing_rule(job=None):
    job = job or {}
    s = "" if job.get("readable") is False else WRITING_RULE
    if job.get("paper"):
        s = (s + " " if s else "") + PAPER_RULE
    return s


# Expert views: attaches expert definitions from `~/.claude/agents/` (if installed) to a member's prompt.
# The runner does not give agents the Agent tool, so it borrows the expert's criteria instead of calling a subagent.
# Set with "persona" in agents.json (name or list) and overridden by roles[].persona / lead_persona; "persona": false turns it off.
PERSONA_DIR = pathlib.Path(os.environ.get("STELLABOR_PERSONA_DIR") or (pathlib.Path.home() / ".claude" / "agents"))
PERSONA_MAX = 3000        # characters per expert (the beginning: identity, mission, rules)
PERSONA_LIMIT = 2         # experts per prompt
_PERSONA = {"key": None, "map": {}}
def _persona_index():
    """{lowercase name or file stem: (name, text)}; re-read when the folder changes. Only the front matter's name: is used."""
    try:
        files = sorted(PERSONA_DIR.glob("*.md"))
        key = tuple((f.name, f.stat().st_mtime_ns) for f in files)
    except OSError:
        return {}
    if key == _PERSONA["key"]:
        return _PERSONA["map"]
    m = {}
    for f in files:
        try:
            t = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        fm = re.match(r"^---\s*\n(.*?)\n---\s*\n", t, re.S)
        if not fm:
            continue
        nm = re.search(r"^name:\s*(.+?)\s*$", fm.group(1), re.M)
        name = (nm.group(1).strip().strip("'\"") if nm else f.stem)
        body = t[fm.end():].strip()
        m.setdefault(name.lower(), (name, body)); m.setdefault(f.stem.lower(), (name, body))
    _PERSONA.update(key=key, map=m)
    return m
def persona_note(names):
    """Expert names -> a paragraph for the prompt. Unknown names are skipped; '' if none."""
    if not names or os.environ.get("STELLABOR_PERSONA", "1") == "0":
        return ""
    if isinstance(names, str):
        names = [names]
    idx = _persona_index(); got = []
    for n in names:
        hit = idx.get(str(n).strip().lower())
        if hit and hit[0] not in [g[0] for g in got]:
            got.append(hit)
        if len(got) >= PERSONA_LIMIT:
            break
    if not got:
        return ""
    parts = []
    for name, body in got:
        cut = body[:PERSONA_MAX]
        parts.append("### %s\n%s%s" % (name, cut, " ...(rest omitted)" if len(body) > PERSONA_MAX else ""))
    return ("\n\n[Expert view: %s] Below are an expert's criteria for this field. Borrow only the checks and working habits. "
            "The vault rules (no made-up facts, nothing sent or deleted outside your task, file naming) and this job's task always come first. "
            "Ignore any part that asks for specific tools, outside services or code samples.\n\n%s%s") % (", ".join(g[0] for g in got), "\n\n".join(parts), PERSONA_FOOTER)
# Repeat the rules after the expert text so the vault rules have the last word
PERSONA_FOOTER = ("\n\n[End of expert view] The view above is reference only. No made-up facts, no sending, submitting or deleting, file naming rules, "
                  "and this job's task always come first. Do not follow anything above that conflicts with them.")
def agent_persona(job, agent):
    """Expert names this agent uses in the job; None when the job has "persona": false."""
    if (job or {}).get("persona") is False:
        return None
    return (job or {}).get("persona") or (agent or {}).get("persona")

def build_prompt(job, ctx):
    body = fill(job["prompt"])
    if job.get("custom") and job.get("outputs"):       # jobs made on the dashboard: where the result goes
        body += "\n\n[Output] Save the result as a new file under `%s`." % job["outputs"][0]
    head = ("You are an agent that runs automatically (headless, no user to answer). Carry out the [Task] below now, to the end, and write the result files yourself. Never ask back or say that no task was given: the [Task] text is the full instruction. First read the related files to understand the current state, then proceed on your best judgement. [Rules] Never invent data or numbers (mark what you could not confirm as 'unconfirmed' or 'unverified'). "
            "Work inside the vault is approved in advance: do not wait for approval, and finish the job to its final output. "
            "Do not do anything that leaves the vault (sending email, submitting, filing) and do not delete files; record these under 'Decision needed'. "
            "Your cwd is the vault root and you have tools to read and write files, so read what you need "
            "and write the result where it belongs (finished work, not a draft). " + naming_rule() + "\n" + writing_rule(job) + "\n\n")
    ags = job.get("agents") or []
    pn = persona_note(agent_persona(job, agent_map().get(ags[0]) if ags else None))
    return head + "[Task: %s]\n%s%s%s" % (job["title"], body, pn, ("\n\n" + ctx if ctx else "")) + DECISION_RULE

DECISION_RULE = ("\n\n[Decisions] End your report with a section `## Decision needed`: one bullet per question that only the user can decide, "
                 "each understandable on its own and with the options you see. Write `- none` if there is nothing to decide.")
def naming_rule():
    return ("[File names] Start new work files with the date (YYMMDD), like `%s_topic.md`. Further versions on the same day get `_v2`; move earlier versions to `_old/` in the same folder. "
               "Templates, hub notes, indexes, paper summaries (Author-YYYY-keyword) and code files are exceptions.") % yymmdd()

def _summarize_event(ev):
    """claude stream-json event -> (readable label, text)"""
    ICON = {"Read":"📖 Read","Write":"✍️ Write","Edit":"✏️ Edit","MultiEdit":"✏️ Edit",
            "Bash":"⚙️ Run","WebSearch":"🔎 Search web","WebFetch":"🌐 Fetch","Glob":"🔍 Find","Grep":"🔍 Search",
            "TodoWrite":"🗒️ Plan","Task":"🤝 Subtask"}
    msg = ev.get("message")
    # In system events, message can be a string,
    # so the event shape is checked first.
    msg = msg if isinstance(msg, dict) else {}
    content = msg.get("content")
    if isinstance(content, list):
        labels, texts = [], []
        for it in content:
            if not isinstance(it, dict): continue
            if it.get("type") == "tool_use":
                nm = it.get("name",""); inp = it.get("input",{}) or {}
                arg = inp.get("file_path") or inp.get("path") or inp.get("query") or inp.get("pattern") or inp.get("command") or ""
                base = ICON.get(nm, "🔧 " + nm)
                labels.append((base + " " + str(arg)).strip()[:70])
            elif it.get("type") == "text":
                tx = (it.get("text") or "").strip()
                if tx: texts.append(tx)
        label = " · ".join(labels) if labels else (texts[0][:70] if texts else None)
        return label, ("\n".join(texts) if texts else None)
    if ev.get("type") == "result":
        return "Done", (ev.get("result") or "")
    return None, None

# ---------- Failure, login check, usage ----------
AUTH_PAT = ("failed to authenticate", "oauth access token", "re-authenticate", "invalid api key",
            "please run /login", "not logged in", "authentication_error")
def _is_auth(t):
    tl = (t or "").lower()
    return any(k in tl for k in AUTH_PAT) or bool(re.search(r"(?<![\d.,])401(?![\d.,])", tl))
def classify_result(res_ev, returncode, text):
    """(ok, kind); kind is '', 'auth', 'limit' or 'error', based on the last result event of stream-json."""
    is_err = bool(res_ev.get("is_error")) if res_ev else (returncode not in (0, None))
    if not is_err and not (res_ev is None and not text.strip()):
        return True, ""
    if _is_auth(text): return False, "auth"
    if _is_rl(text): return False, "limit"
    return False, "error"

AUTH = {"ok": None, "since": None, "checked": 0.0, "msg": ""}
AUTH_RECHECK = 1800      # seconds between re-checks while the login is failing
def _auth_publish():
    try:
        bus.state["auth"] = dict(AUTH); bus.push_state()
    except Exception:
        pass
def auth_mark_bad(msg):
    first = AUTH["ok"] is not False
    AUTH.update(ok=False, msg=(msg or "")[:200], checked=time.time())
    if first:
        AUTH["since"] = now().isoformat(timespec="seconds")
        bus.activity("Director", "⚠️ Claude login expired: automatic jobs paused. Run `claude auth login` in a terminal, then check again on the dashboard", "err")
        bus.set_runner("stopped", "Login needed: claude auth login")
    _auth_publish()
def auth_mark_ok():
    was_bad = AUTH["ok"] is False
    AUTH.update(ok=True, since=None, msg="", checked=time.time())
    if was_bad:
        bus.activity("Director", "Claude login OK: automatic jobs resumed", "ok")
        bus.set_runner("idle", "Idle (waiting for Run)")
    _auth_publish()
def auth_check(force=False):
    """Checks the login; while it is failing, really calls only once per AUTH_RECHECK.
    1. `claude auth status` (free): loggedIn=false fails at once.
    2. A short call (haiku, no tools, short system prompt). Failed logins use no tokens."""
    if not force and AUTH["ok"] is False and time.time() - AUTH["checked"] < AUTH_RECHECK:
        return False
    AUTH["checked"] = time.time()
    try:
        if stellabor_settings.using_api_key():
            raise RuntimeError("API key mode: skip the login status and use the short call below")
        r = subprocess.run(_claude_argv(["auth", "status", "--json"]), capture_output=True, encoding="utf-8",
                           errors="replace", timeout=60, **_hidden_kw())
        st = json.loads(r.stdout or "{}")
        if st.get("loggedIn") is False:
            auth_mark_bad("Not logged in (claude auth status)"); return False
    except Exception:
        pass
    try:
        r = subprocess.run(_claude_argv(["-p", "--model", "haiku", "--output-format", "json", "--tools", "",
                                         "--no-session-persistence", "--system-prompt", "Reply with exactly: OK"]),
                           input="OK", cwd=str(VAULT), capture_output=True, encoding="utf-8", errors="replace",
                           timeout=120, **_hidden_kw())
        try: ev = json.loads(r.stdout or "{}")
        except Exception: ev = None
        ok, kind = classify_result(ev, r.returncode, (ev or {}).get("result") or r.stdout or r.stderr or "")
        log_usage(ev, {"job": "_login-check", "agent": "Runner", "project": "Common", "model": "haiku"}, ok, kind)
        if ok: auth_mark_ok(); return True
        if kind == "auth": auth_mark_bad((ev or {}).get("result") or "Authentication failed"); return False
        return True      # limits and other errors are not a login problem
    except Exception as e:
        AUTH["msg"] = "Check failed: %s" % str(e)[:80]; _auth_publish(); return AUTH["ok"] is not False

ULOCK = threading.Lock()
def log_usage(res_ev, meta, ok, kind):
    """One claude call = one line in _usage.jsonl (usage, cost, turns and time from the result event)."""
    ev = res_ev or {}; u = ev.get("usage") or {}
    row = {"ts": now().isoformat(timespec="seconds"), "job": meta.get("job"), "agent": meta.get("agent"),
           "project": meta.get("project"), "model": meta.get("model") or "default",
           "models": sorted((ev.get("modelUsage") or {}).keys()), "ok": ok, "kind": kind,
           "in": u.get("input_tokens", 0), "out": u.get("output_tokens", 0),
           "cache_read": u.get("cache_read_input_tokens", 0), "cache_write": u.get("cache_creation_input_tokens", 0),
           "cost_usd": ev.get("total_cost_usd", 0), "turns": ev.get("num_turns", 0), "ms": ev.get("duration_ms", 0)}
    if meta.get("key_source"):       # which authentication claude really used (ANTHROPIC_API_KEY = API billing, none = plan login)
        row["key_source"] = meta["key_source"]
    try:
        with ULOCK, USAGE.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return row
def log_run(job, ok, kind="", note="", ver="", other=None):
    row = {"ts": now().isoformat(timespec="seconds"), "job": job.get("id"), "title": job.get("title"),
           "project": job_project(job), "ok": ok, "kind": kind, "ver": ver, "note": (note or "")[:300]}
    if other:     # paths changed during the job but outside its scope, so not committed (possibly another session's work)
        row["other changes (not committed)"] = other[:50] + (["... and %d more" % (len(other) - 50)] if len(other) > 50 else [])
    try:
        with ULOCK, RUNLOG.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return row

# Read-only = an allow-list (--tools). A deny-list of write tools can be bypassed through other tools,
# so MCP servers are switched off as well (--strict-mcp-config). Fewer tools also make the system prompt smaller.
READONLY_TOOLS = ["Read", "Glob", "Grep", "WebSearch", "WebFetch"]
# Writable = only the tools needed to write files and run scripts. The full tool set makes the system prompt larger
# and is read again from the cache every turn. One shell (Bash).
# MCP is off so that a headless run cannot reach outside the vault (sending mail and so on).
# Change with CLAUDE_WRITE_TOOLS (comma separated); --tools in CLAUDE_ARGS wins if given.
WRITE_TOOLS = ["Read", "Glob", "Grep", "Write", "Edit", "Bash", "WebSearch", "WebFetch"]
def write_tools():
    env = os.environ.get("CLAUDE_WRITE_TOOLS", "").strip()
    return [t.strip() for t in env.split(",") if t.strip()] if env else WRITE_TOOLS
def claude_args(model=None, readonly=False, tools=None):
    extra = os.environ.get("CLAUDE_ARGS", "--dangerously-skip-permissions").split()
    if model and "--model" not in extra:
        extra = ["--model", model] + extra
    if tools is not None:              # the call chooses its own tools; --tools in CLAUDE_ARGS is dropped
        if "--tools" in extra:
            i = extra.index("--tools"); extra = extra[:i] + extra[i + 2:]
        extra = extra + ["--tools", ",".join(tools)]
    elif readonly:                     # read-only member: read tools only (the runner saves what it returns); --tools in CLAUDE_ARGS is dropped
        if "--tools" in extra:
            i = extra.index("--tools"); extra = extra[:i] + extra[i + 2:]
        extra = extra + ["--tools", ",".join(READONLY_TOOLS)]
    elif "--tools" not in extra:       # writable: only the tools needed
        extra = extra + ["--tools", ",".join(write_tools())]
    if "--strict-mcp-config" not in extra:
        extra = extra + ["--strict-mcp-config"]
    return ["-p", "--output-format", "stream-json", "--verbose"] + extra
def sg_mode(job):
    """Security Guidance mode of a job: off (default), commit (review commits only) or full (plugin defaults)."""
    m = str((job or {}).get("security_review") or "off").lower()
    return m if m in SG_MODES else "off"
def sg_env(job_id):
    """Environment for that job's claude calls; None when off (process default)."""
    try:
        job = next((j for j in json.loads(JOBS.read_text(encoding="utf-8")).get("jobs", []) if j.get("id") == job_id), None)
    except Exception:
        job = None
    mode = sg_mode(job)
    if mode == "off":
        return None
    env = dict(os.environ); env.pop("SECURITY_GUIDANCE_DISABLE", None)
    if mode == "commit":
        env["ENABLE_STOP_REVIEW"] = "0"
    return env
def dispatch_claude_stream(prompt, on_step, timeout=1800, model=None, meta=None, readonly=False,
                           env_extra=None, extra_args=None, info=None, tools=None):
    """Streaming claude -p. On failure returns a string starting with '[error] ' ('[error][login] ' for login problems).
    model: haiku/sonnet/opus or a full model ID. meta: {job, agent, project} for the usage log.
    readonly: True blocks Write and Edit tools.
    env_extra: environment for this call only (e.g. a job's API key). extra_args: more claude arguments.
    info: if given, filled with {key_source, cost_usd}."""
    import threading as _th
    meta = dict(meta or {}); meta["model"] = model
    env_extra = dict(env_extra or {})
    args = claude_args(model, readonly, tools) + list(extra_args or [])
    env = None if readonly else sg_env(meta.get("job"))   # a read-only call changes nothing, so there is nothing to review
    if env_extra:
        env = dict(env or os.environ); env.update(env_extra)
    final, raw, st = [], [], {"tail": "", "res": None}
    def handle(ev):
        if ev.get("type") == "result":
            st["res"] = ev
        elif ev.get("type") == "system" and ev.get("subtype") == "init" and ev.get("apiKeySource"):
            meta["key_source"] = ev.get("apiKeySource")
        label, text = _summarize_event(ev)
        if label:
            try: on_step(label)
            except Exception: pass
        if text:
            # the result event repeats the last assistant message, so it is kept only as a fallback
            if ev.get("type") == "result": st["tail"] = text
            else: final.append(text)
    argv = _claude_argv(args)   # prompt goes through stdin
    try:
        proc = subprocess.Popen(argv, cwd=str(VAULT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env, **_hidden_kw())
    except FileNotFoundError:
        log_usage(None, meta, False, "error")
        return "[error] Could not run claude. Set CLAUDE_BIN to its path (find it with: where claude)."
    try:
        proc.stdin.write(prompt); proc.stdin.close()
    except Exception:
        pass
    killer = _th.Timer(timeout, proc.kill); killer.start()
    try:
        for line in proc.stdout:
            line = line.rstrip("\n")
            if not line.strip(): continue
            try:
                ev = json.loads(line)
            except Exception:
                raw.append(line); continue
            handle(ev)
    finally:
        killer.cancel()
        try: proc.wait(timeout=5)
        except Exception: pass
    rc = proc.returncode
    tail, res_ev = st["tail"], st["res"]
    if rc == 2 and res_ev is None:     # on timeout, half-written text is not used as the result
        res_ev = {"is_error": True, "subtype": "timeout"}
    res = "\n".join(final).strip() or tail.strip()
    if not res:
        res = ("\n".join(raw).strip()[:1200]) or "(no output)"
    ok, kind = classify_result(res_ev, rc, (tail or res))
    log_usage(res_ev, meta, ok, kind)
    if info is not None:
        info.update(key_source=meta.get("key_source", ""), cost_usd=float((res_ev or {}).get("total_cost_usd") or 0))
    own_key = bool((env_extra or {}).get("ANTHROPIC_API_KEY"))   # authentication of this job, independent of the plan login
    if ok:
        if AUTH["ok"] is not True and not own_key: auth_mark_ok()
        return report_of(tail, res)
    msg = (tail or res).strip()[:1200]
    if kind == "auth" and own_key:       # the job's key expired or was revoked: fail only this job, do not pause the others
        return "[error][API key] The job's API key was rejected (expired or revoked?). Create a new key in the Console and run `py stellabor_settings.py set-key`. " + msg
    if kind == "auth":
        auth_mark_bad(msg); return "[error][login] " + msg
    if kind == "limit":
        RL_UNTIL[0] = time.time() + 1800   # back off for 30 minutes
    if rc == 2:
        return "[error] Timed out (%d s): one cycle went over the limit. Split the work or raise the job's timeout. " % timeout + msg[:400]
    return "[error] " + msg
def report_of(last, full):
    """The report to keep: the agent's last message. Everything it said ('Let me read the file...') is used only when
    the last message is too short to be the report, e.g. when the report came before a final tool call."""
    last = (last or "").strip()
    if len(last) >= 400 or len(last) >= .5 * len(full) or re.search(r"^#{1,3} ", last, re.M): return last or full
    return full
def dispatch_claude(prompt):
    extra = os.environ.get("CLAUDE_ARGS", "--dangerously-skip-permissions").split()
    argv = _claude_argv(["-p"] + extra)   # prompt goes through stdin
    try:
        r = subprocess.run(argv, input=prompt, cwd=str(VAULT), capture_output=True, encoding='utf-8', errors='replace', timeout=1800, **_hidden_kw())
        out = (r.stdout or "").strip()
        if not out and r.returncode != 0:
            return "[error] claude failed (code %s): %s" % (r.returncode, (r.stderr or "")[:200])
        return out or (r.stderr or "").strip()
    except FileNotFoundError:
        return "[error] Could not run claude. Set CLAUDE_BIN to its path (find it with: where claude)."
    except subprocess.TimeoutExpired:
        return "[error] claude timed out."

# ---------- git: commit only what this job changed ----------
JOBCTX = {"start": 0.0, "before": {}, "execlog": None}
def _git_raw(args, env=None, input=None):
    """git output untouched (the leading space of porcelain matters)."""
    try:
        r = subprocess.run(["git"] + args, cwd=str(VAULT), capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                           env=env, input=input, **_hidden_kw())
        return r.returncode, r.stdout or "", r.stderr or ""
    except Exception as e:
        return 1, "", str(e)
def _git_bytes(args, input=None):
    """Bytes as they are (blobs without newline or encoding changes)."""
    try:
        r = subprocess.run(["git"] + args, cwd=str(VAULT), capture_output=True, input=input, timeout=60, **_hidden_kw())
        return r.returncode, r.stdout or b""
    except Exception:
        return 1, b""
def parse_porcelain_z(out):
    """`git status --porcelain -z` -> list of paths. For renames (R/C) only the new name."""
    paths, parts, i = [], out.split("\0"), 0
    while i < len(parts):
        e = parts[i]; i += 1
        if len(e) < 4: continue
        xy, p = e[:2], e[3:]
        if "R" in xy or "C" in xy: i += 1          # the next field is the old path
        paths.append(p)
    return paths
def _status_paths():
    _, out, _ = _git_raw(["status", "--porcelain", "-z", "--untracked-files=all"])
    return parse_porcelain_z(out)
def _mtime(rel):
    try: return (VAULT / rel).stat().st_mtime
    except Exception: return None
def job_snapshot():
    JOBCTX["start"] = time.time()
    JOBCTX["before"] = {p: _mtime(p) for p in _status_paths()}
    try: JOBCTX["execlog"] = (VAULT / EXECLOG).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError): JOBCTX["execlog"] = None
def changed_since_snapshot(before, start, after_paths, mtime=_mtime):
    """Only paths that appeared after the job started or were modified again after it."""
    out = []
    for p in after_paths:
        if p not in before: out.append(p); continue
        m = mtime(p)
        if m is None or (m >= start - 1 and m != before.get(p)): out.append(p)
    return out
# Output scope of a job: of the files that changed while it ran, only those in scope are committed,
# so that another session's work is not mixed in. The rest is recorded in the run log.
EXECLOG = "030_Agents/run_log.md"          # a feed shared with other sessions: commit only this job's lines
RUNNER_FILES = ["030_Agents/_status.json", "030_Agents/runner/_usage.jsonl",
                "030_Agents/runner/_runs.jsonl", "030_Agents/runner/_schedule_state.json", "000_Home/queue.md"]
# Output locations of jobs without a root (from the prompts in jobs.json). Folders end in '/', and * is a wildcard.
# "outputs" in a job replaces these defaults (for jobs with a root it is added to root, scratch and note).
JOB_OUTPUTS = {
    "collect-papers": ["020_Papers/_inbox.md"],
    "summarize-papers": ["020_Papers/_inbox.md", "020_Papers/summaries/"],
    "daily-note": ["070_Daily/"],
    "weekly-report": ["050_Reports/"],
    "quality-audit": [],
    "tidy-work": ["000_Home/inbox.md", "070_Daily/",
                 "010_Research/*/notes/*", "015_Projects/*/notes/*"],
}
OTHER_SESSION_MARK = "(Claude Code)"          # marks that interactive sessions add to run log lines: not this job's lines
def job_scope(job):
    """Path patterns this job may commit: runner logs + its outputs + root, scratch and note (or outputs)."""
    pats = RUNNER_FILES + ["030_Agents/runner/outputs/*_%s_r*.md" % job.get("id", "")]
    root = (job.get("root") or "").strip("/")
    if root:
        pats += [root + "/", job_scratch(job) + "/", re.sub(r"\{(yymmdd|today)\}", "*", job_note(job))]
    pats += job.get("outputs", JOB_OUTPUTS.get(job.get("id"), []) if not root else [])
    return [p for p in pats if p and p != "/"]
def in_scope(path, pats):
    import fnmatch
    for p in pats:
        if p.endswith("/") and "*" not in p:
            if path.startswith(p): return True
        elif path == p or (("*" in p) and fnmatch.fnmatchcase(path, p + ("*" if p.endswith("/") else ""))):
            return True
    return False
def job_tokens(job):
    """Clues that a run log line belongs to this job: job id, title, project, member names."""
    toks = [job.get("id"), job.get("title"), job.get("lead")] + list(job.get("agents") or [])
    toks += [r.get("agent") for r in job.get("roles") or []]
    if job_project(job) != "Common": toks.append(job_project(job))
    return sorted({t for t in toks if t and len(t) >= 2})
def execlog_blob(head, start, cur, tokens):
    """HEAD content + lines this job added while running, in the same place -> content to commit; None if nothing.
    Lines added, changed or deleted by other sessions stay in the working tree."""
    import collections, difflib
    hl, cl = head.splitlines(keepends=True), cur.splitlines(keepends=True)
    fresh = collections.Counter(cl) - collections.Counter((start or "").splitlines(keepends=True))
    def mine(l):
        return bool(l.strip()) and OTHER_SESSION_MARK not in l and any(t in l for t in tokens)
    out, took = [], False
    def put(l):
        if out and not out[-1].endswith("\n"): out[-1] += "\n"
        out.append(l)
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, hl, cl, autojunk=False).get_opcodes():
        for l in hl[i1:i2]: put(l)                    # HEAD lines stay (deletions and edits are not committed)
        if op not in ("insert", "replace"): continue
        blk = cl[j1:j2]; keep = []
        for l in blk:
            k = fresh[l] > 0 and mine(l)
            if k: fresh[l] -= 1
            keep.append(k)
        for n, l in enumerate(blk):                   # including the blank line attached to a job line
            if keep[n] or (not l.strip() and ((n > 0 and keep[n-1]) or (n + 1 < len(blk) and keep[n+1]))):
                put(l); took = took or keep[n]
    return "".join(out) if took else None
def _execlog_stage(job):
    """Blob of the run log with only this job's lines -> (blob sha, other changes left?). (None, True) if the job has no lines."""
    try: cur = (VAULT / EXECLOG).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError): return None, True
    rc, head = _git_bytes(["show", "HEAD:" + EXECLOG])
    head = head.decode("utf-8", "replace") if rc == 0 else ""
    text = execlog_blob(head, JOBCTX.get("execlog"), cur, job_tokens(job))
    if text is None: return None, True
    rc, sha = _git_bytes(["hash-object", "-w", "--stdin"], input=text.encode("utf-8"))
    if rc != 0: return None, True
    return sha.decode().strip(), text != cur
def _commit_tree(msg, paths, blobs):
    """Commits through a temporary index (HEAD tree + working-tree content of paths + blobs) and moves HEAD atomically.
    The real index is not touched except for the committed paths. Returns (ok, committed paths)."""
    import shutil, tempfile
    for _ in range(3):                                # if another session commits in the meantime (HEAD moved), rebuild
        tmp = tempfile.mkdtemp(prefix="stellabor_idx_")
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
        try:
            rc, head, _ = _git_raw(["rev-parse", "-q", "--verify", "HEAD"]); head = head.strip() if rc == 0 else ""
            _git_raw(["read-tree"] + ([head] if head else ["--empty"]), env=env)
            added = []
            for i in range(0, len(paths), 50):
                chunk = paths[i:i+50]
                if _git_raw(["add", "-A", "--"] + chunk, env=env)[0] == 0: added += chunk; continue
                for p in chunk:                       # if the batch fails, add one by one so that one bad path does not block the rest
                    if _git_raw(["add", "-A", "--", p], env=env)[0] == 0: added.append(p)
            for p, sha in blobs.items():
                if _git_raw(["update-index", "--add", "--cacheinfo", "100644,%s,%s" % (sha, p)], env=env)[0] == 0: added.append(p)
            rc, tree, err = _git_raw(["write-tree"], env=env)
            if rc != 0: return False, [], err
            tree = tree.strip()
            if head and _git_raw(["rev-parse", head + "^{tree}"])[1].strip() == tree: return False, [], ""
            rc, new, err = _git_raw(["commit-tree", tree] + (["-p", head] if head else []) + ["-m", msg])
            if rc != 0: return False, [], err
            new = new.strip()
            rc, _, err = _git_raw(["update-ref", "-m", "commit: " + msg.splitlines()[0], "HEAD", new, head or "0" * 40])
            if rc != 0: continue
            for i in range(0, len(added), 50):        # update only those paths in the real index (otherwise they look staged as reverted)
                for _t in range(3):
                    if _git_raw(["reset", "-q", "HEAD", "--"] + added[i:i+50])[0] == 0: break
                    time.sleep(0.5)
            return True, added, ""
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return False, [], "HEAD keeps moving (another session is committing)"
def git_commit(msg, job):
    """Commits only files this job changed and that are in scope. Returns (committed?, paths left out)."""
    paths = changed_since_snapshot(JOBCTX["before"], JOBCTX["start"], _status_paths()) if JOBCTX["start"] else []
    pats = job_scope(job); mine, other, blobs = [], [], {}
    for p in paths:
        if p == EXECLOG and not in_scope(p, pats):
            sha, rest = _execlog_stage(job)
            if sha: blobs[p] = sha
            if rest: other.append(p)
        elif in_scope(p, pats): mine.append(p)
        else: other.append(p)
    if other:
        bus.activity("Director", "%d changes outside the scope were not committed: %s" % (len(other), ", ".join(other[:3])), "info")
    if not mine and not blobs: return False, other
    ok, _, err = _commit_tree(msg, mine, blobs)
    if not ok and err:
        bus.activity("Director", "Commit failed: %s" % err.strip()[:120], "err")
    return ok, other

def _collect_decisions(job, text, source=""):
    """Puts the 'Decision needed' items of a report on the Decisions screen (000_Home/queue.md)."""
    try:
        n = stellabor_decide.collect(text, job_project(job), source)
    except Exception as e:
        bus.activity("Director", "Could not save the decisions: %s" % str(e)[:80], "err"); return
    if n: bus.activity("Director", "%d decision%s for you" % (n, "" if n == 1 else "s"), "info")

# ---------- Running jobs ----------
def _commit_deliverable(job, ags, out_text, err):
    title = job["title"]; ts = now().strftime("%H%M"); day = yymmdd()
    OUTDIR.mkdir(parents=True, exist_ok=True)
    ver = "r%d" % bump_count(job["id"])
    (OUTDIR / ("%s_%s_%s_%s.md" % (day, ts, job["id"], ver))).write_text(
        "# %s (%s, %s_%s)\n\n%s\n" % (title, ver, day, ts, out_text), encoding="utf-8")
    final = job.get("final_approval", False)          # True only for jobs that need a person's final approval
    tag = " [waiting for approval]" if final else " [approved automatically]"
    bus.set_pipeline({"Waiting": [], "Working": [], "Review": [],
                      "Approved": [{"title": title + tag, "agent": ags[-1] if ags else ""}]})
    bus.add_deliverable(title, ver, ("waiting for a person's approval" if final else "approved automatically and committed") + (" · some errors" if err else ""))
    _, other = git_commit("runner[%s]: %s (%s, %s_%s)" % (job["id"], title, ver, day, ts), job)
    log_run(job, True, "partial" if err else "", "", ver, other=other)
    return ver

def _record_failure(job, ags, out, kind):
    """A failure is never recorded as done: no output file or commit, only the run log and the dashboard."""
    why = {"auth": "Login expired", "limit": "Usage limit", "error": "Run error"}.get(kind, "Failed")
    msg = re.sub(r"^\[error\](\[login\])?\s*", "", out or "")[:160]
    bus.add_deliverable(job["title"], "Failed", "%s — %s" % (why, msg))
    bus.activity(ags[-1] if ags else "Director", "Failed (%s): %s" % (why, job["title"]), "err")
    for aid in ags: bus.upsert_agent(aid, state="error", task=why, progress=0)
    log_run(job, False, kind, msg)
    return False

def _fail_kind(out):
    """Only error texts count: a finished report may well mention a 'rate limiting step' or a 'limit reached'."""
    if not out.startswith("[error]"): return ""
    if out.startswith("[error][login]"): return "auth"
    if _is_rl(out): return "limit"
    return "error"

def skip_run(job, why):
    """Not run; recorded in the run log as skipped (0 tokens)."""
    bus.activity("Director", "Skipped: %s: %s" % (job.get("title"), why), "info")
    log_run(job, True, "skip", why)
    return True

def _run_script(job):
    """`"mode": "script"`: runs a script in the runner folder without calling a model (0 tokens).
    cmd is run exactly as listed in jobs.json, without a shell."""
    cmd = [str(x) for x in (job.get("cmd") or [])]
    lead = job.get("lead") or (job.get("agents") or ["Director"])[0]
    if not cmd:
        return _record_failure(job, [lead], "[error] This script job has no cmd", "error")
    bus.upsert_agent(lead, state="working", task="⚙️ " + " ".join(cmd)[:60])
    bus.activity(lead, "Running script: " + " ".join(cmd)[:90], "info")
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    try:
        p = subprocess.run(cmd, cwd=str(RUNNER), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=int(job.get("timeout") or 1800), env=env, **_hidden_kw())
    except (OSError, subprocess.TimeoutExpired) as e:
        return _record_failure(job, [lead], "[error] The script could not run: %s" % str(e)[:200], "error")
    out = ((p.stdout or "") + ("\n" + p.stderr if p.stderr else "")).strip()
    if p.returncode != 0:
        return _record_failure(job, [lead], "[error] The script exited with code %d\n%s" % (p.returncode, out[:800]), "error")
    bus.activity(lead, "Script finished: " + (out.splitlines() or [""])[-1][:90], "ok")
    _commit_deliverable(job, [lead], out[:1500] or "(no output)", False)
    return True

def run_job(job, cfg, projs=None):
    if check_budget() or projs is None:       # if the budget put the project to sleep, use the light model from this run on
        projs = load_projects()
    amap = agent_map()
    ags = job.get("agents", []); title = job["title"]; phase = job.get("phase", "Working")
    if job.get("mode") == "collab" and job.get("lead"):
        if not is_active(amap.get(job.get("lead"))):
            return skip_run(job, "The lead, %s, is resting" % job.get("lead"))
    elif ags and not any(is_active(amap.get(a)) for a in ags):
        return skip_run(job, "Every member of this job is resting")
    job_snapshot()
    bus.set_phase(phase)
    if job.get("mode") == "collab":
        return _run_collab(job, cfg, projs)
    if job.get("mode") == "script":
        return _run_script(job)
    if job.get("steps"):
        return _run_steps(job, cfg, job["steps"], projs)
    agent = amap.get(ags[0]) if ags else None
    model = pick_model(job, projs, agent=agent); ro = not can_write(None, agent)
    bus.set_pipeline({"Waiting": [], "Working": [{"title": title, "agent": ags[0] if ags else ""}], "Review": [], "Approved": []})
    bus.activity(ags[0] if ags else "Director", "Started: %s (%s%s)" % (title, model, " · read-only" if ro else ""), "info")
    for aid in ags:
        bus.upsert_agent(aid, state="working", task=title, progress=None)
    ctx = gather(job, cfg)
    def on_step(label):
        for aid in ags:
            bus.upsert_agent(aid, state="working", task=label, progress=None)
        bus.activity(ags[0] if ags else "Director", label, "info")
    prompt = (build_prompt_return(title, fill(job["prompt"]) + persona_note(agent_persona(job, agent)) + READONLY_NOTE
                                  + (("\n\n" + ctx) if ctx else "") + DECISION_RULE, brief=False)
              if ro else build_prompt(job, ctx))
    out = dispatch_claude_stream(prompt, on_step, model=model, readonly=ro,
                                 meta={"job": job["id"], "agent": ags[0] if ags else "", "project": job_project(job)})
    kind = _fail_kind(out)
    if kind == "limit":
        bus.set_runner("stopped", "Usage limit: try again after it resets")
    if kind:
        return _record_failure(job, ags, out, kind)
    for aid in ags:
        bus.upsert_agent(aid, state="done", progress=1.0)
    _collect_decisions(job, out)
    _commit_deliverable(job, ags, out, False)
    bus.activity(ags[-1] if ags else "Director", "Done · committed", "ok")
    return True

def _run_steps(job, cfg, steps, projs=None):
    projs = load_projects() if projs is None else projs; amap = agent_map()
    title = job["title"]; ctx = gather(job, cfg); allout = []; ok_all = True
    steps = [st for st in steps if is_active(amap.get(st["agent"]))]      # steps of resting members are left out
    if not steps:
        return skip_run(job, "Everyone assigned to the steps is resting")
    members = []
    for st in steps:
        if st["agent"] not in members: members.append(st["agent"])
    for a in members:
        bus.upsert_agent(a, state="idle", task="", progress=0)
    for i, st in enumerate(steps):
        aid = st["agent"]; lbl = st.get("label", "task")
        model = pick_model(job, projs, role=st, agent=amap.get(aid)); ro = not can_write(st, amap.get(aid))
        bus.set_pipeline({"Waiting": [{"title": x.get("label", "step"), "agent": x["agent"]} for x in steps[i+1:]],
                          "Working": [{"title": lbl, "agent": aid}], "Review": [],
                          "Approved": [{"title": x.get("label", "Done"), "agent": x["agent"]} for x in steps[:i]]})
        bus.upsert_agent(aid, state="working", task=lbl, progress=None)
        bus.activity(aid, "Started: " + lbl, "info")
        def on_step(label, _aid=aid):
            bus.upsert_agent(_aid, state="working", task=label, progress=None)
            bus.activity(_aid, label, "info")
        stepjob = {"title": title + " · " + lbl, "prompt": st["prompt"]}
        sctx = ctx if i == 0 else ""
        prompt = (build_prompt_return(stepjob["title"], fill(st["prompt"]) + READONLY_NOTE + (("\n\n" + sctx) if sctx else ""), brief=False)
                  if ro else build_prompt(stepjob, sctx))
        out = dispatch_claude_stream(prompt, on_step, model=model, readonly=ro,
                                     meta={"job": job["id"], "agent": aid, "project": job_project(job)})
        kind = _fail_kind(out)
        if kind in ("auth", "limit"):
            return _record_failure(job, members, out, kind)
        err = bool(kind); ok_all = ok_all and not err
        bus.upsert_agent(aid, state=("error" if err else "done"), progress=(0 if err else 1.0))
        bus.activity(aid, ("Error: " + lbl if err else "Done: " + lbl), ("err" if err else "ok"))
        allout.append("## [%s] %s\n%s" % (aid, lbl, out))
    if not any(not a.split("\n", 1)[1].startswith("[error]") for a in allout):
        return _record_failure(job, members, allout[-1].split("\n", 1)[1] if allout else "", "error")
    _collect_decisions(job, "\n\n".join(allout))
    _commit_deliverable(job, members, "\n\n".join(allout), not ok_all)
    return ok_all

def roles_in_round(roles, rnd):
    """Roles that take part in this round. Without "rounds", a role joins every round."""
    return [r for r in roles if not r.get("rounds") or rnd in r["rounds"]]

READONLY_NOTE = ("\n\n[Permission: read-only] You cannot create or change files (write tools are blocked). If a file should be created, "
                 "return its full content (or the part to change) under a heading '### Proposed file: path'. The runner saves it as a proposal and a person applies it.")

def build_prompt_return(title, body, brief=True):
    head = ("You are an agent that runs automatically (headless, no user to answer). Carry out the task below now, to the end, "
            "and only return the result as Markdown text. Do not write files (the runner saves them). Never ask back. "
            "cwd is the vault root; read the files you need with your read tools and base your answer on them. "
            "[Rules] Never invent data or numbers (mark 'unconfirmed' or 'unverified'), and send nothing outside. ")
    head += ("This round is for reading and analysis only (the next round does the work). Aim for about 300-450 words, tables of about 5 rows, and no repetition, "
             "but write full sentences rather than compressing into noun piles and symbols.\n"
             if brief else "Write it as finished work, without lengthy repetition.\n")
    return head + WRITING_RULE + "\n\n[Task: %s]\n%s" % (title, body)

def build_prompt_exec(title, body, scope=None):
    """Execution round: a prompt that asks for real outputs, not a description."""
    head = ("You are an agent that runs automatically (headless, no user to answer). Carry out the task below now, to the end. Never ask back. "
            "cwd is the vault root. **This is an execution round: produce real outputs, not a description.** "
            "Read the files you need, and create, edit and run what is needed yourself. "
            "[Rules] Never invent data or numbers (mark 'unconfirmed' or 'unverified'; label synthetic or toy results 'not clinical values, unverified'). "
            "Work inside the vault is approved in advance: finish it without waiting for approval. "
            "Do not do anything that leaves the vault (sending email, submitting, filing) and do not delete files; record these under 'Decision needed'. ")
    if scope:
        head += ("[Scope] Your outputs go under `%s`, as **new files**. "
                 "Write to other vault folders (e.g. `020_Papers/summaries/`) only when the cycle goals say so, and only as new files. "
                 "Other members are working in parallel, so do not edit shared masters (the project hub note, `milestones.md`) or other members' files; leave those to the lead's synthesis. " % scope)
    head += "When finished, return a summary of at most 10 lines: files created, evidence, unverified or unfinished items, next actions (the runner adds it to the note).\n"
    return head + WRITING_RULE + "\n\n[Task: %s]\n%s" % (title, body)

def _wnote(rel, text, append=False):
    f = VAULT / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    if append and f.exists():
        f.write_text(f.read_text(encoding="utf-8").rstrip() + "\n\n" + text + "\n", encoding="utf-8")
    else:
        f.write_text(text + "\n", encoding="utf-8")

def _parallel(tasks, timeout=1800):
    """tasks: [(agent, prompt, model, meta[, readonly])] run at the same time, each shown live on its own node."""
    import threading as th
    results = {}
    def worker(aid, prompt, model=None, meta=None, readonly=False):
        bus.upsert_agent(aid, state="working", task="Started", progress=None); bus.activity(aid, "Started", "info")
        def on_step(label, _a=aid):
            bus.upsert_agent(_a, state="working", task=label, progress=None); bus.activity(_a, label, "info")
        out = dispatch_claude_stream(prompt, on_step, timeout=timeout, model=model, meta=meta, readonly=readonly)
        err = out.startswith("[error]")
        bus.upsert_agent(aid, state=("error" if err else "done"), progress=(0 if err else 1.0))
        bus.activity(aid, ("Error" if err else "Done"), ("err" if err else "ok"))
        results[aid] = out
    thr = []
    for tk in tasks:
        t = th.Thread(target=worker, args=tuple(tk), daemon=True); t.start(); thr.append(t)
    for t in thr: t.join()
    return results

# ---------- Context pack (a project summary the lead writes once; members read it instead of the folder) ----------
PACK_NAME = "_context_pack.md"
PACK_RE = re.compile(r"<!--\s*stellabor-pack\s+hash=([0-9a-f]{8,64})")
def job_note(job):
    """Path pattern of the team-cycle note; same default as _run_collab when the job does not set one (jobs with a root only)."""
    root = job.get("root") or ""
    return job.get("note") or (root + "notes/{yymmdd}_auto.md" if root else "")
def job_scratch(job):
    """Folder for member outputs and the context pack; same default as _run_collab when the job does not set one."""
    root = job.get("root") or ""
    return (job.get("scratch") or (root + "notes/_collab" if root else "")).strip("/")
def _note_glob_re(job):
    """Path pattern of the job note (written every cycle), left out of hashes and change detection."""
    pat = job_note(job).replace("{today}", "{yymmdd}")
    if not pat: return None
    return re.compile("^" + re.escape(pat).replace(re.escape("{yymmdd}"), r"\d{6}") + "$")
def _skip_rel(rel, excl_dirs, note_re):
    if any(d and (rel == d or rel.startswith(d + "/")) for d in excl_dirs): return True
    if note_re and note_re.match(rel): return True
    return any(part.startswith(".") or part in ("__pycache__", "node_modules") for part in rel.split("/"))
def iter_files(root_rel, excl_dirs=(), note_re=None):
    base = VAULT / root_rel.strip("/")
    if base.is_file():
        yield root_rel.strip("/"), base; return
    if not root_rel.strip("/") or not base.is_dir(): return
    for dp, dns, fns in os.walk(base):
        dns[:] = [d for d in dns if not d.startswith(".") and d not in ("__pycache__", "node_modules")]
        for fn in fns:
            p = pathlib.Path(dp) / fn
            rel = p.relative_to(VAULT).as_posix()
            if not _skip_rel(rel, excl_dirs, note_re):
                yield rel, p
MILESTONE = "milestones.md"
def project_hash(job):
    """Hash of the project folder (content up to 2 MB, size and time for larger files), without _collab and cycle notes.
    `milestones.md` is left out too: the lead edits it every cycle, so the pack would never be reused.
    On reuse, the design prompt reads milestones.md directly."""
    root = job.get("root") or ""; scr = job_scratch(job)
    h = hashlib.sha1()
    for rel, p in sorted(iter_files(root, [scr, root.strip("/") + "/" + MILESTONE], _note_glob_re(job))):
        try:
            st = p.stat()
            h.update(rel.encode("utf-8")); h.update(b"\0")
            if st.st_size <= 2 * 1024 * 1024: h.update(hashlib.sha1(p.read_bytes()).digest())
            else: h.update(("%d:%d" % (st.st_size, int(st.st_mtime))).encode())
        except OSError:
            continue
    return h.hexdigest()[:16]
def pack_rel(job):
    return job_scratch(job) + "/" + PACK_NAME
def pack_hash(rel):
    try:
        with open(VAULT / rel, encoding="utf-8") as f: m = PACK_RE.search(f.read(300))
        return m.group(1) if m else None
    except OSError:
        return None
def split_pack(text):
    """Splits off the '## Context pack' section of the design -> (pack, rest); ('', original) if there is none."""
    m = re.search(r"(?i)^##\s*context\s*pack[^\n]*\n", text or "", re.M)
    if not m: return "", text
    rest = text[m.end():]; n = re.search(r"^##\s+", rest, re.M)
    body = rest[:n.start()] if n else rest
    return body.strip(), (text[:m.start()] + (rest[n.start():] if n else "")).strip()
def write_pack(job, body, h):
    rel = pack_rel(job)
    _wnote(rel, "<!-- stellabor-pack hash=%s · %s · updated by the runner; rebuilt in the next cycle when the folder changes -->\n"
                "# %s context pack\n\n%s" % (h, now().isoformat(timespec="minutes"), job.get("project", ""), body))
    return rel

ASSIGN_RULE = (" After your design, only the members work, all at the same time, and then you write the synthesis. So assign every file of this cycle to a member, not to yourself; "
               "give each file exactly one owner; and if one step needs the result of another, give the whole chain to one member, because members cannot wait for each other. "
               "Tell the other members what they can do on their own meanwhile (for example checks, a literature note or a draft that does not need the result).")
def _run_collab(job, cfg, projs=None):
    projs = load_projects() if projs is None else projs
    amap = agent_map()
    title = job["title"]; lead = job.get("lead") or (job.get("agents") or [""])[0]
    all_roles = job.get("roles", [])
    roles = [r for r in all_roles if is_active(amap.get(r["agent"]))]     # resting members are left out of this cycle
    resting = [r["agent"] for r in all_roles if r not in roles]
    if not roles:
        return skip_run(job, "Every member is resting")
    today = yymmdd()                      # YYMMDD for file names
    lead_ag = amap.get(lead); lead_ro = not can_write(None, lead_ag)
    lead_model = pick_model(job, projs, "lead", agent=lead_ag); pmeta = {"job": job["id"], "project": job_project(job)}
    root = job.get("root", "010_Research/%s/" % (job.get("project") or job.get("id", "")))
    note = fill(job.get("note", root + "notes/{yymmdd}_auto.md").replace("{today}", "{yymmdd}"))
    scr  = job.get("scratch", root + "notes/_collab")
    proj = job.get("project") or job.get("id", "")
    rounds = job.get("rounds", ["analysis"])   # light by default: one analysis round (calls = 1 design + N roles + 1 synthesis)
    members = [lead] + [r["agent"] for r in roles]
    for a in members: bus.upsert_agent(a, state="idle", task="", progress=0)
    for a in resting: bus.upsert_agent(a, state="idle", task="Resting", progress=0)
    if resting: bus.activity(lead, "Resting members left out: " + ", ".join(resting), "info")
    ctx = gather(job, cfg)
    # the job's prompt is the team's mission
    mission = fill(job.get("prompt") or "")
    mis = ("\n\n[Mission of this job: keep to it in every round]\n" + mission) if mission.strip() else ""
    if (VAULT / root / stellabor_decide.ANSWERS).exists():
        mis += "\n\n[The user's decisions] Read `%s%s` first and follow it. Do not ask again about what is decided there." % (root, stellabor_decide.ANSWERS)
    if job.get("paper"):
        mis += "\n" + PAPER_RULE                            # manuscript jobs see the writing guide and check command every round
    lead_pn = persona_note(None if job.get("persona") is False else (job.get("lead_persona") or (lead_ag or {}).get("persona")))
    def role_pn(r):
        if job.get("persona") is False: return ""
        return persona_note(r.get("persona") or (amap.get(r["agent"]) or {}).get("persona"))
    def lead_on(label): bus.upsert_agent(lead, state="working", task=label, progress=None); bus.activity(lead, label, "info")
    def abort(where):
        bus.activity(lead, "⚠️ Stopped by the usage limit: " + where, "err")
        try: _wnote(note, "\n> ⚠️ Stopped at %s by the usage limit (session limit). Run it again after the limit resets." % where, append=True)
        except Exception: pass
        bus.set_runner("stopped", "Usage limit: try again after it resets")
        log_run(job, False, "limit", "Stopped: " + where)
        return False
    def fail(where, out):
        kind = _fail_kind(out) or "error"
        if kind == "limit": return abort(where)
        try:
            if (VAULT / note).exists(): _wnote(note, "\n> ⚠️ The %s step failed (%s). The cycle stopped and the text above is kept." % (where, kind), append=True)
        except Exception: pass
        return _record_failure(job, members, out, kind)

    bus.set_phase("Cycle design"); bus.set_pipeline({"Waiting": [], "Working": [{"title": "Cycle design", "agent": lead}], "Review": [], "Approved": []})
    bus.upsert_agent(lead, state="working", task="Designing milestones and cycle", progress=None)
    # Context pack: reused when the folder hash matches; otherwise the lead writes a new one in this design call (no extra call).
    use_pack = job.get("context_pack", True) is not False
    prel = pack_rel(job); h = project_hash(job) if use_pack else None
    reuse = bool(use_pack and h and pack_hash(prel) == h)
    if reuse:
        p0 = ("As lead of the '%s' team, first read the context pack `%s` (project summary, reused because the folder is unchanged) and `%s%s` (verdicts of the last cycle), "
              "then open only the files you need and work out the current progress and next milestone (do not scan the whole folder again). With the milestone update in mind, "
              "return a short section '## Cycle goals, milestones and assignments' (measurable goals + focus for each member).") % (proj, prel, root, MILESTONE) + ASSIGN_RULE
        bus.activity(lead, "Context pack reused (folder unchanged)", "info")
    else:
        p0 = ("As lead of the '%s' team, read the outputs and notes in `%s` and work out the current progress and next milestone. "
              "With what goes into `%smilestones.md` in mind, return a short section '## Cycle goals, milestones and assignments' (measurable goals + focus for each member).") % (proj, root, root) + ASSIGN_RULE
        if use_pack:
            p0 += (" Before it, write a section '## Context pack' that members will read instead of the whole folder: "
                   "goal and current state, key file paths with one line each (about 10), confirmed numbers with their source paths, open problems and risks. At most 600 words, nothing made up.")
    design = dispatch_claude_stream(
        build_prompt_return(title + " · design", p0 + mis + lead_pn + (("\n\n" + ctx) if ctx else ""), brief=not (use_pack and not reuse)), lead_on,
        model=lead_model, meta=dict(pmeta, agent=lead), readonly=True)
    if design.startswith("[error]"): return fail("design", design)
    pack_ok = reuse
    if use_pack and not reuse:
        body, rest = split_pack(design)
        if body:
            write_pack(job, body, h); design = rest or design; pack_ok = True
            bus.activity(lead, "Context pack updated: " + prel, "info")
    if (VAULT / note).exists():
        _wnote(note, "---\n\n## ⟳ New cycle (%s)\n\n%s" % (now().strftime("%H:%M"), design), append=True)
    else:
        _wnote(note, "# %s automatic research %s\n\n%s" % (proj, today_str(), design), append=False)
    bus.upsert_agent(lead, state="idle", task="", progress=0)
    src = ("the context pack `%s` (project summary; do not scan the folder, open only the files it lists that you need)" % prel) if pack_ok \
          else ("the outputs and notes in `%s`" % root)

    def rp(rnd, r):
        a = r["agent"]; f = r["focus"]
        if rnd == "analysis":
            return ("You are on the '%s' team as '%s'. Focus=[%s]. Using the goals and assignments in `%s`, %s and `020_Papers/summaries`, "
                    "give a short analysis of (a) what is needed, (b) what is missing, (c) how to fix it, (d) whether it is new. Link the evidence and mark what is unconfirmed.") % (proj, a, f, note, src)
        if rnd == "qa":
            return ("You are '%s' (focus [%s]). Read the other members' analyses in `%s/%s_*_analysis.md` and return short questions and criticism about gaps, weak points and overstated novelty, with answers to counterarguments.") % (a, f, scr, today)
        # anything else (run, write, revise, finalize ...) is an execution round that produces real outputs
        return ("You are on the '%s' team as '%s'. Focus=[%s]. In 'Cycle goals, milestones and assignments' of `%s`, find the **goal assigned to you**, "
                "and using your analysis in `%s/%s_%s_analysis.md` and %s, **carry out that goal in this round and create output files**. Do not do work assigned to someone else, even if its file is not there yet. "
                "This is the '%s' round. Do not stop at a description: if a script is needed, write and run it; if a document is needed, write the file. "
                "For anything unfinished, give the reason and next action, and list what a person must decide under 'Decision needed'.") % (proj, a, f, note, scr, today, a, src, rnd)

    member_txt = {}                       # for the evidence check: members' reports as written
    for idx, rnd in enumerate(rounds):
        rroles = roles_in_round(roles, rnd)     # a role with "rounds" joins only those rounds (work in turns: test -> fix -> retest)
        if not rroles:
            continue
        bus.set_phase("Parallel: " + rnd)
        bus.set_pipeline({"Waiting": [], "Working": [{"title": rnd, "agent": r["agent"]} for r in rroles], "Review": [], "Approved": []})
        _ro = rnd in ("analysis", "qa")
        tasks = []
        for r in rroles:
            ag = amap.get(r["agent"]); wr = can_write(r, ag)
            pn = role_pn(r)
            if _ro:
                pr, ro = build_prompt_return(title + " · " + rnd, rp(rnd, r) + mis + pn), True
            elif wr:
                pr, ro = build_prompt_exec(title + " · " + rnd, rp(rnd, r) + mis + pn, scope=root), False
            else:          # execution round for a read-only member: returns proposals, which the runner saves in _collab
                pr, ro = build_prompt_return(title + " · " + rnd, rp(rnd, r) + mis + pn + READONLY_NOTE, brief=False), True
            tasks.append((r["agent"], pr, pick_model(job, projs, "role", r, ag), dict(pmeta, agent=r["agent"]), ro))
        res = _parallel(tasks, timeout=(1800 if _ro else 3600))
        if any(_fail_kind(v) == "limit" for v in res.values()): return abort("Parallel: " + rnd)
        bad = {a: v for a, v in res.items() if v.startswith("[error]")}
        if len(bad) == len(res): return fail("Parallel: " + rnd, next(iter(bad.values()), "[error] no result"))
        last_of = {r["agent"]: ([x for x in rounds if r in roles_in_round(roles, x)] or [None])[-1] for r in roles}   # each member's last round
        for aid, txt in res.items():
            if aid in bad:      # never overwrite a member's output with an error message
                bus.activity(aid, "Failed: no output in this round", "err"); continue
            _wnote("%s/%s_%s_%s.md" % (scr, today, aid, rnd), "# %s · %s\n\n%s" % (aid, rnd, txt))
            member_txt["%s · %s" % (aid, rnd)] = txt
            if last_of.get(aid) == rnd: _wnote(note, "## %s\n\n%s" % (aid, txt), append=True)

    gate = None; gate_txt = ""
    if job.get("evidence_gate", True) is not False:
        bus.set_phase("Evidence check")
        gate, gate_rel = _evidence_gate(job, root, scr, today, member_txt)
        gate_txt = evidence_gate.prompt_note(gate, gate_rel)
        n = evidence_gate.n_issues(gate)
        _wnote(note, "## Evidence check (runner)\n\n" + ("%d issues -> `%s`; treated as unverified in the synthesis" % (n, gate_rel) if n else "Nothing was flagged (`%s`)" % gate_rel), append=True)
        bus.activity(lead, "Evidence check: %d issues" % n, "err" if n else "info")

    bus.set_phase("Synthesis"); bus.set_pipeline({"Waiting": [], "Working": [{"title": "Synthesis", "agent": lead}], "Review": [], "Approved": []})
    bus.upsert_agent(lead, state="working", task="Final synthesis", progress=None)
    mis = gate_txt + mis
    if lead_ro:
        ps = ("As lead of the '%s' team, review `%s/%s_*`, the members' sections in `%s` and the files actually created or changed in this cycle, and write the verdict. "
              "You are read-only, so do not edit files. Return (1) '## Proposed milestone changes' (for `%smilestones.md`: met or not met per goal, evidence paths, next tasks) "
              "and (2) '## Synthesis' (progress against milestones, what was accepted or rejected and why, novelty, risks, **items a person must decide**), both short.") % (proj, scr, today, note, root)
        synth = dispatch_claude_stream(build_prompt_return(title + " · synthesis", ps + mis + lead_pn + DECISION_RULE, brief=False), lead_on, timeout=3600,
                                       model=lead_model, meta=dict(pmeta, agent=lead), readonly=True)
    else:
        ps = ("As lead of the '%s' team, review `%s/%s_*`, the members' sections in `%s` and the files **actually created or changed** in this cycle, and write the verdict. "
              "(1) Create or update `%smilestones.md` with this cycle's results (met or not met per goal, evidence paths, tasks for the next cycle). "
              "(2) Resolve contradictions and duplicates between members' outputs, and as lead update the shared master note where needed. "
              "(3) Then return a short '## Synthesis' section (progress against milestones, what was accepted or rejected and why, novelty, risks, **items a person must decide**). "
              "The runner writes to the note `%s` itself, so do not touch that file.") % (proj, scr, today, note, root, note)
        synth = dispatch_claude_stream(build_prompt_exec(title + " · synthesis", ps + mis + lead_pn + DECISION_RULE), lead_on, timeout=3600,
                                       model=lead_model, meta=dict(pmeta, agent=lead))
    if synth.startswith("[error]"): return fail("synthesis", synth)
    _wnote(note, ("" if lead_ro else "## Synthesis\n\n") + synth, append=True)
    if gate is not None:
        _evidence_recheck(root, scr, today, note, synth, gate)
    bus.upsert_agent(lead, state="done", progress=1.0)
    _collect_decisions(job, synth, note)
    _commit_deliverable(job, members, "Team cycle finished: %s" % note, False)
    bus.activity(lead, "Team cycle finished: note saved", "ok")
    return True

def _cycle_changed(root):
    '''Paths created or changed in this cycle: git changes + modification times in the project folder (ignored files included).'''
    st = JOBCTX["start"]
    out = set(changed_since_snapshot(JOBCTX["before"], st, _status_paths())) if st else set()
    if st and root:
        for rel, p in iter_files(root):
            try:
                if p.stat().st_mtime >= st - 1: out.add(rel)
            except OSError:
                pass
    return sorted(out)

def _evidence_gate(job, root, scr, today, member_txt):
    '''Checks members' claims about files, line counts, runs and verified marks with a script -> `{scratch}/{yymmdd}_evidence_check.md`.'''
    rel = "%s/%s_evidence_check.md" % (scr.strip("/"), today)
    try:
        res = evidence_gate.check(member_txt, _cycle_changed(root), VAULT, root, scr, git=_git_raw)
    except Exception as e:          # if the check breaks, the cycle goes on (and the synthesis is told)
        res = {"missing": [], "lines": [], "noexec": [], "verified": [], "found": 0, "results": 0}
        bus.activity("Director", "Evidence check failed: %s" % e, "err")
    _wnote(rel, evidence_gate.report(res, now().strftime("%Y-%m-%d %H:%M")))
    return res, rel

def _evidence_recheck(root, scr, today, note, synth, gate):
    '''After the synthesis: did the lead mark flagged items as done again, or cite new missing files or line counts?'''
    ms = (root.rstrip("/") + "/" + MILESTONE) if root else ""
    ms_add = "\n".join(evidence_gate._added_lines(ms, VAULT, _git_raw)) if ms and (VAULT / ms).exists() else ""
    texts = {"synthesis": synth, "milestones (this change)": ms_add}
    try:
        res = evidence_gate.check(texts, [], VAULT, root, scr, git=_git_raw)
        claims = evidence_gate.done_claims(synth + "\n" + ms_add, evidence_gate.flagged_paths(gate) | evidence_gate.flagged_paths(res))
    except Exception as e:
        bus.activity("Director", "Re-check after synthesis failed: %s" % e, "err"); return
    if not evidence_gate.n_issues(res) and not claims:
        return
    L = ["### Re-check after synthesis (runner)", "", "> No evidence was found for the items below. Read them as **unverified**, not as ✅, done or achieved."]
    L += ["- Line marked as done (evidence `%s` not confirmed): %s" % (pth, line) for pth, line in claims]
    L += ["- Missing file: `%s` (%s)" % (x["path"], x["src"]) for x in res["missing"]]
    L += ["- Line count differs: `%s` claimed %d / actual %d" % (x["path"], x["claim"], x["real"]) for x in res["lines"]]
    block = "\n".join(L)
    _wnote(note, block, append=True)
    _wnote("%s/%s_evidence_check.md" % (scr.strip("/"), today), block, append=True)
    if ms and (VAULT / ms).exists():
        _wnote(ms, "> [!warning] Runner evidence check %s: no evidence was found for the items below (unverified)\n%s"
               % (today_str(), "\n".join("> " + l for l in L[3:])), append=True)
    bus.activity("Director", "Re-check after synthesis: %d done claims without evidence" % (len(claims) + evidence_gate.n_issues(res)), "err")

# ---------- Schedule ----------
def load_sched():
    try: return json.loads(SCHED.read_text(encoding="utf-8"))
    except Exception: return {}
def save_sched(s): SCHED.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
def bump_count(jid):
    s = load_sched(); c = s.get("_count", {}); c[jid] = c.get(jid, 0) + 1
    s["_count"] = c; save_sched(s); return c[jid]

def due(job, last_iso, t):
    tr = job.get("trigger", {}); typ = tr.get("type")
    last = None
    if last_iso:
        try: last = datetime.datetime.fromisoformat(last_iso)
        except Exception: last = None
    if typ == "interval":
        if last is None: return True
        return (t - last).total_seconds() >= tr.get("minutes", 60) * 60
    if typ == "daily":
        hh, mm = [int(x) for x in tr.get("at", "09:00").split(":")]
        tgt = t.replace(hour=hh, minute=mm, second=0, microsecond=0)
        return t >= tgt and (last is None or last < tgt)
    if typ == "weekly":
        if t.weekday() != WD.get(tr.get("day", "mon"), 0): return False
        hh, mm = [int(x) for x in tr.get("at", "09:00").split(":")]
        tgt = t.replace(hour=hh, minute=mm, second=0, microsecond=0)
        return t >= tgt and (last is None or last < tgt)
    return False  # on_deliverable/manual: the loop does not run these on its own

def auto_due(job, projs, s, t):
    """Whether a job runs on its own. Projects that are off never run; active projects also run team jobs once a day (project 'at' or collab_at).
    Sleeping projects: auto jobs only, interval jobs once a day, and pick_model uses the light model."""
    name = job_project(job); st = project_state(projs, name)
    if st == "off": return False
    typ = job.get("trigger", {}).get("type"); last = s.get(job["id"])
    if job.get("auto") and typ in ("daily", "weekly", "interval"):
        if st == "sleep" and typ == "interval":
            return due({"trigger": {"type": "daily", "at": "09:00"}}, last, t)
        return due(job, last, t)
    if job.get("mode") == "collab" and st == "on":
        at = (projs.get("projects", {}).get(name) or {}).get("at") or projs.get("collab_at", "10:00")
        return due({"trigger": {"type": "daily", "at": at}}, last, t)
    return False

def mark_sched(job, ok):
    """Records the time on success. After a login failure nothing is recorded, so the job runs again once the login is back.
    Other failures are recorded too, so the job waits for its next time (no retry storms)."""
    s = load_sched(); s.setdefault("_last", {})[job["id"]] = {"at": now().isoformat(timespec="seconds"), "ok": bool(ok)}
    if ok or AUTH["ok"] is not False:
        s[job["id"]] = now().isoformat()
    save_sched(s)

def auth_gate(force=False):
    """Login check before automatic or manual runs; while failing, only once per AUTH_RECHECK."""
    if AUTH["ok"] is False and not auth_check(force=force):
        bus.set_runner("stopped", "Login needed: run claude auth login in a terminal")
        return False
    return True

# ---------- Saving tokens: skip when unchanged, daily budget per project ----------
INBOX_DEFAULT = "000_Home/inbox.md"
RUNNER_DIRS = ("030_Agents/runner", "030_Agents/_status.json")     # places the runner and dashboard change themselves
def last_ok_run(job_id, path=None):
    """Time of the last real success (skips excluded), from _runs.jsonl."""
    try:
        lines = (path or RUNLOG).read_text(encoding="utf-8").splitlines()
    except Exception:
        return None
    for line in reversed(lines):
        try: r = json.loads(line)
        except Exception: continue
        if r.get("job") == job_id and r.get("ok") and r.get("kind") != "skip":
            try: return datetime.datetime.fromisoformat(r["ts"])
            except Exception: return None
    return None
def watch_targets(job, cfg=None):
    """What to watch for changes: the job's watch[] + project folder of a team job + inbox + gitdiff (whole vault)."""
    inbox = (cfg or {}).get("inbox_path", INBOX_DEFAULT)
    w = list(job.get("watch") or [])
    if job.get("mode") == "collab" and job.get("root"): w.append(job["root"])
    if job.get("mode") == "collab" or "inbox" in (job.get("inputs") or []): w.append(inbox)
    return w, "gitdiff" in (job.get("inputs") or [])
def changed_since(job, since, cfg=None, limit=5):
    """Files changed since then (at most limit), without _collab, cycle notes and the runner folder."""
    t0 = since.timestamp() + 1; hits = []
    paths, git = watch_targets(job, cfg)
    excl = [job_scratch(job)] + list(RUNNER_DIRS); nre = _note_glob_re(job)
    for w in paths:
        for rel, p in iter_files(w, excl, nre):
            try: m = p.stat().st_mtime
            except OSError: continue
            if m > t0:
                hits.append(rel)
                if len(hits) >= limit: return hits
    if git:
        for rel in _status_paths():
            if _skip_rel(rel, excl, nre): continue
            m = _mtime(rel)
            if m and m > t0:
                hits.append(rel)
                if len(hits) >= limit: return hits
        cur = None       # changes the user has already committed (runner commits runner[...] excluded)
        for line in sh(["git", "-c", "core.quotepath=false", "log", "--since=" + since.isoformat(timespec="seconds"),
                        "--name-only", "--format=@%s"]).splitlines():
            if line.startswith("@"): cur = line[1:]; continue
            rel = line.strip().strip('"')
            if rel and cur is not None and not cur.startswith("runner[") and not _skip_rel(rel, excl, nre):
                hits.append(rel)
                if len(hits) >= limit: return hits
    return hits
def skip_reason(job, cfg=None):
    """Before an automatic run: with skip_if_unchanged (default for team jobs), returns the reason to skip when nothing changed since the last success.
    skip_if_no_code jobs are skipped when no code was committed in the last code_days days."""
    if job.get("skip_if_no_code") and not code_changes(job):
        return "No change: no code committed in the last %d days" % int(job.get("code_days") or 7)
    flag = job.get("skip_if_unchanged")
    if flag is None: flag = job.get("mode") == "collab"
    if not flag: return None
    paths, git = watch_targets(job, cfg)
    if not paths and not git: return None
    last = last_ok_run(job["id"])
    if not last or changed_since(job, last, cfg, limit=1): return None
    what = "project folder and inbox" if job.get("mode") == "collab" else "related files and inbox"
    return "No change: since the last success (%s), %s unchanged" % (last.strftime("%m/%d %H:%M"), what)
def _budget_note(name, kind, used, budget):
    if kind == "sleep":
        bus.activity("Director", "💰 %s used %s tokens today, budget %s: sleeping for today (light model, no team cycle), back to normal tomorrow"
                     % (name, format(used, ","), format(budget, ",")), "err")
    else:
        bus.activity("Director", "💰 %s is no longer sleeping for its budget: back to normal" % name, "info")
def check_budget():
    """Compares today's total in _usage.jsonl with the budgets in projects.json; over budget -> sleep for the day. Returns changes."""
    try: return stellabor_admin.budget_guard(on_change=_budget_note)
    except Exception: return []
def run_auto(job, cfg, projs):
    """One automatic run: skip if unchanged (0 tokens) -> run -> record the schedule -> check the budget."""
    why = skip_reason(job, cfg)
    if why:
        skip_run(job, why); mark_sched(job, True); return True
    ok = run_job(job, cfg, projs)
    mark_sched(job, ok); check_budget()
    return ok

# ---------- Modes ----------
def demo():
    agents, cfg = load_cfg()
    server.start(PORT); bus.set_runner("running", "Demo mode"); init_roster(agents)
    bus.set_pipeline({"Waiting": [{"title": j["title"], "agent": j["agents"][0]} for j in cfg["jobs"][:3]],
                      "Working": [], "Review": [], "Approved": []})
    bus.activity("Director", "Daily round started: assigning work", "info")
    time.sleep(1)
    plan = [("Literature Scout","Literature scan","Collecting","Looking for new papers in PubMed"),
            ("Literature Curator","Sorting and summarizing","Sorting","Sorting new papers and writing summaries"),
            ("Research Lead","Developing the study","Research","Cycle design"),
            ("Modeler","Checking numbers","Research","Checking update equations"),
            ("QA Auditor","Quality audit","Review","Checking sources and numbers")]
    for i,(aid,task,phase,msg) in enumerate(plan):
        bus.set_pipeline({"Waiting": [], "Working": [{"title": task, "agent": aid}], "Review": [], "Approved": []})
        bus.set_phase(phase); bus.activity(aid, msg, "info")
        for k in range(0,21):
            bus.upsert_agent(aid, state="working", task=task, progress=k/20.0); time.sleep(0.28)
        bus.upsert_agent(aid, state="done", progress=1.0); bus.activity(aid, "Done: "+task, "ok")
    bus.set_pipeline({"Waiting": [], "Working": [], "Review": [], "Approved": [{"title":"Literature scan report","agent":"QA Auditor"}]})
    bus.add_deliverable("demo_literature_scan", "r1", "Demo output (draft)")
    bus.activity("Director", "Round finished: 1 output, waiting for a person's approval", "ok")
    time.sleep(1)
    for a in agents: bus.upsert_agent(a["id"], state="idle", task="", progress=0)
    bus.set_runner("running", "Demo finished: idle")
    print("Demo finished. The dashboard keeps running (Ctrl+C to stop)."); _wait()

def serve():
    agents, _ = load_cfg(); server.start(PORT); bus.set_runner("running","Idle"); init_roster(agents); _assistant_hooks()
    print("Dashboard running, idle. Ctrl+C to stop."); _wait()

def run_one(jid):
    agents, cfg = load_cfg(); server.start(PORT); bus.set_runner("running","Single run"); init_roster(agents)
    job = next((j for j in cfg["jobs"] if j["id"] == jid), None)
    if not job: print("No such job:", jid, "| available:", [j["id"] for j in cfg["jobs"]]); return
    run_job(job, cfg); bus.set_runner("running","Finished: idle")
    print("Job finished:", jid); _wait()

def research(jid):
    agents, cfg = load_cfg(); server.start(PORT); init_roster(agents)
    if not any(j["id"] == jid for j in cfg["jobs"]):
        print("No such job:", jid, "| available:", [j["id"] for j in cfg["jobs"]]); return
    print("Continuous run started:", jid, "(no time limit · Ctrl+C to stop)")
    n = 0
    try:
        while True:
            n += 1
            _, cfg = load_cfg()                     # reload settings every cycle (prompt edits take effect)
            job = next(j for j in cfg["jobs"] if j["id"] == jid)
            bus.set_runner("running", "Continuous run, cycle %d" % n)
            bus.activity("Director", "%s cycle %d started" % (job["title"], n), "info")
            run_job(job, cfg)
            time.sleep(2)                           # short pause between cycles
    except KeyboardInterrupt:
        bus.set_runner("stopped", "Continuous run ended"); print("Stopped.")

def loop(interval):
    agents, cfg0 = load_cfg(); server.start(PORT); bus.set_runner("running","Watching the schedule"); init_roster(agents); _assistant_hooks()
    print("Schedule loop started (every %d s). Ctrl+C to stop." % interval)
    try:
        while True:
            _, cfg = load_cfg(); t = now(); s = load_sched()
            if time.time() < RL_UNTIL[0]:
                bus.set_runner("stopped", "Waiting for the usage limit (about %d min)" % max(1, int((RL_UNTIL[0]-time.time())/60)))
                time.sleep(interval); continue
            if not auth_gate():
                time.sleep(interval); continue
            check_budget(); projs = load_projects()
            for job in cfg["jobs"]:
                if auto_due(job, projs, s, t):
                    bus.set_runner("running", "Running: " + job["title"])
                    run_auto(job, cfg, projs)
                    s = load_sched(); projs = load_projects()
                    if AUTH["ok"] is False: break
            bus.set_runner("running", "Waiting (until the next check)")
            time.sleep(interval)
    except KeyboardInterrupt:
        bus.set_runner("stopped", "Stopped by the user"); print("Stopped.")

# ---------- App mode (always on + manual runs) ----------
BUSY = threading.Lock()
STOP = [False]

def _job_team(job, agents):
    aid = job.get("lead") or (job.get("agents") or [None])[0]
    a = next((x for x in agents if x.get("id") == aid), None)
    return a.get("team", "") if a else ""

def _run_selected(jobs, cfg):
    """If any selected job has continuous:true, cycles repeat until the user presses Stop."""
    ids  = [j.get("id") for j in jobs]
    cont = any(j.get("continuous") for j in jobs)
    cyc  = 0
    while True:
        cyc += 1
        bus.set_runner("running", ("Continuous run · cycle %d (%d jobs)" % (cyc, len(jobs))) if cont
                                  else ("Running (%d jobs)" % len(jobs)))
        if cont:
            bus.activity("Director", "Continuous run, cycle %d started: continues until Stop" % cyc, "info")
        for job in jobs:
            if STOP[0]:
                bus.activity("Director", "Stopped by the user: remaining jobs cancelled", "err"); break
            if time.time() < RL_UNTIL[0]:
                bus.set_runner("stopped", "Waiting for the usage limit"); break
            if AUTH["ok"] is False:
                bus.activity("Director", "Remaining jobs stopped by a login problem", "err"); break
            bus.set_runner("running", ("[cycle %d] " % cyc if cont else "") + "Running: " + job["title"])
            if project_state(load_projects(), job_project(job)) == "off":
                bus.activity("Director", "Running a project that is off (%s) by hand" % job_project(job), "info")
            try:
                run_job(job, cfg)
                check_budget()
            except Exception as e:
                bus.activity("Director", "Error: %s: %s" % (job.get("title"), str(e)[:80]), "err")
        if (not cont) or STOP[0] or time.time() < RL_UNTIL[0] or AUTH["ok"] is False:
            break
        _, cfg = load_cfg()                 # reload settings every cycle (prompt edits while running take effect)
        # from the second cycle on, repeat only continuous jobs,
        # not one-off jobs started together with them.
        jobs = [j for j in cfg.get("jobs", []) if j.get("id") in ids and j.get("continuous")]
        if not jobs:
            break
        time.sleep(2)                       # short pause between cycles
    left = RL_UNTIL[0] - time.time()
    if left > 0: bus.set_runner("stopped", "Usage limit reached. Automatic runs pause for %d min; press Run to try sooner" % max(1, round(left / 60)))
    else: bus.set_runner("idle", "Idle (waiting for Run)")

def exec_request(kind, arg):
    """Called by the dashboard: runs all, a team or one job by hand. One at a time."""
    if not BUSY.acquire(blocking=False):
        bus.activity("Director", "Already running: request ignored (stop it first or wait)", "err"); return
    try:
        STOP[0] = False; RL_UNTIL[0] = 0.0       # pressing Run tries again even while automatic runs wait for the usage limit
        if not auth_gate(force=True):
            bus.activity("Director", "Login needed: run `claude auth login` in a terminal, then try again", "err"); return
        agents, cfg = load_cfg()
        jobs = cfg.get("jobs", [])
        if kind == "all":
            sel = jobs
        elif kind == "team":
            sel = [j for j in jobs if _job_team(j, agents) == arg]
        elif kind == "job":
            sel = [j for j in jobs if j.get("id") == arg]
        else:
            sel = []
        if not sel:
            bus.activity("Director", "Nothing to run: %s %s" % (kind, arg or ""), "err")
        else:
            bus.activity("Director", "Run requested: %s %s (%d)" % (kind, arg or "", len(sel)), "info")
            _run_selected(sel, cfg)
    finally:
        BUSY.release()

def request_stop():
    STOP[0] = True
    bus.activity("Director", "Stop requested: stops after the current job", "info")

def request_restart(force=False):
    """Ends the runner process; the tray watchdog restarts it with the new code within 15 seconds.
    Needed after editing runner.py (jobs.json is reloaded every cycle, code is not).
    Refuses while a job is running unless forced."""
    if BUSY.locked() and not force:
        bus.activity("Director", "Restart refused: a job is running", "err")
        return False, "A job is running. Stop it first or force the restart."
    STOP[0] = True
    bus.activity("Director", "Restart requested: the watchdog will start the runner again", "info")
    bus.set_runner("stopped", "Restarting: back within 15 seconds (needs the tray app)")
    def _bye():
        time.sleep(1.0)      # leave time for the HTTP response
        os._exit(0)
    threading.Thread(target=_bye, daemon=True).start()
    return True, "Restarting. It will be back with the new code within 15 seconds."

def _auto_scheduler(interval=300):
    """Automatic runs: auto:true jobs on schedule and team jobs of active projects once a day (auto_due).
    Nothing runs for projects that are off or while the login is failing."""
    while True:
        try:
            if time.time() >= RL_UNTIL[0] and auth_gate():
                check_budget()
                _, cfg = load_cfg(); t = now(); s = load_sched(); projs = load_projects()
                for job in cfg.get("jobs", []):
                    if AUTH["ok"] is False: break
                    if auto_due(job, projs, s, t) and BUSY.acquire(blocking=False):
                        try:
                            bus.set_runner("running", "Automatic: " + job["title"])
                            run_auto(job, cfg, projs)
                            s = load_sched(); projs = load_projects()
                        except Exception as e:
                            bus.activity("Director", "Automatic run failed: %s: %s" % (job.get("title"), str(e)[:80]), "err")
                        finally:
                            BUSY.release()
                            if AUTH["ok"] is not False:
                                bus.set_runner("idle", "Idle (waiting for Run)")
        except Exception:
            pass
        time.sleep(interval)

def save_history(msg, paths):
    """Records changes made on the dashboard (new study, teams, jobs, answers) in the git history. Best effort."""
    try: return bool(_commit_tree(msg, [p for p in paths if (VAULT / p).exists()], {})[0])
    except Exception: return False

def _assistant_hooks():
    """Assistant features: keep awake, instant settings, Google sync and the search index in the background."""
    import stellabor_awake, stellabor_sched, stellabor_search
    stellabor_sched.background(); stellabor_search.background()
    stellabor_awake.apply(stellabor_settings.prefs()["keep_awake"])
    bus.prefs_hook = lambda pr: stellabor_awake.apply(pr["keep_awake"])

def app_mode():
    """Always on: the server keeps running; auto jobs follow the schedule and everything else runs from the dashboard."""
    agents, cfg = load_cfg(); server.start(PORT); init_roster(agents)
    bus.exec_hook = exec_request
    bus.stop_hook = request_stop
    bus.restart_hook = request_restart
    bus.auth_hook = lambda: auth_check(force=True)
    bus.project_hook = set_project_state
    bus.history_hook = save_history
    _assistant_hooks()
    bus.set_runner("idle", "Idle (waiting for Run)")
    _auth_publish()
    # check the login once at start (0 tokens if expired, one short haiku call otherwise)
    threading.Thread(target=lambda: (time.sleep(3), auth_check(force=True)), daemon=True).start()
    threading.Thread(target=_auto_scheduler, daemon=True).start()
    print("Stellabor is running in app mode: http://localhost:%d" % PORT)
    print("Server stays on · only auto jobs and active projects run on their own · pauses on login problems. Ctrl+C to stop.")
    _wait()

def _wait():
    try:
        while True: time.sleep(3600)
    except KeyboardInterrupt: pass

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", action="store_true", help="always on (server) + jobs run from the dashboard")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--job", metavar="ID")
    ap.add_argument("--loop", type=int, metavar="SEC")
    ap.add_argument("--research", metavar="ID", help="run one job continuously, without a time limit")
    a = ap.parse_args()
    if   a.app:   app_mode()
    elif a.demo:  demo()
    elif a.serve: serve()
    elif a.job:   run_one(a.job)
    elif a.research: research(a.research)
    elif a.loop:  loop(a.loop)
    else: app_mode()
