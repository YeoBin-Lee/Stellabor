#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dashboard server: local HTTP + live updates over SSE (stdlib only)
- GET /            -> dashboard.html
- GET /state       -> current state (JSON)
- GET /events      -> SSE stream (state and activity events)
When the runner pushes state or activity through the bus, every open browser updates at once.
_status.json is written as well for views embedded in Obsidian.
"""
import json, queue, threading, datetime, http.server, pathlib, re, time, os
import auth
from urllib.parse import urlparse, parse_qs, unquote

HERE   = pathlib.Path(__file__).resolve().parent
HTML   = HERE / "dashboard.html"
LOGIN_HTML = HERE / "login.html"
SETTINGS_HTML = HERE / "settings.html"
ASSETS = HERE / "assets"          # icons and other files needed before login
STATUS = HERE.parents[0] / "_status.json"          # 030_Agents/_status.json
VAULT  = HERE.parents[1]                              # vault root
AGENTS_JSON = HERE / "agents.json"
JOBS_JSON   = HERE / "jobs.json"
ROADMAP_JSON = HERE / "roadmap.json"
PROJECTS_JSON = HERE / "projects.json"
USAGE_JSONL   = HERE / "_usage.jsonl"
RUNLOG_JSONL  = HERE / "_runs.jsonl"

def _jsonl(path, days=7):
    """Rows of a jsonl file from the last N days; broken lines are skipped."""
    cut = (datetime.datetime.now() - datetime.timedelta(days=days)).isoformat()
    rows = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try: r = json.loads(line)
            except Exception: continue
            if str(r.get("ts", "")) >= cut: rows.append(r)
    except Exception:
        pass
    return rows

def usage_data(days=7):
    """Tokens and cost by project, model and day + recent calls."""
    rows = _jsonl(USAGE_JSONL, days); agg = {}
    def add(key, r):
        a = agg.setdefault(key, {"calls": 0, "ok": 0, "in": 0, "out": 0, "cache_read": 0, "cache_write": 0, "cost_usd": 0.0})
        a["calls"] += 1; a["ok"] += 1 if r.get("ok") else 0
        for k in ("in", "out", "cache_read", "cache_write"): a[k] += int(r.get(k) or 0)
        a["cost_usd"] = round(a["cost_usd"] + float(r.get("cost_usd") or 0), 4)
    by = {"project": {}, "model": {}, "day": {}}
    for r in rows:
        for dim, key in (("project", r.get("project") or "Common"), ("model", r.get("model") or "default"), ("day", str(r.get("ts", ""))[:10])):
            agg = by[dim]; add(key, r)
    return {"days": days, "calls": len(rows), "by": by, "recent": rows[-30:][::-1]}

def projects_data():
    try: p = json.loads(PROJECTS_JSON.read_text(encoding="utf-8"))
    except Exception: p = {"projects": {}}
    try: jobs = json.loads(JOBS_JSON.read_text(encoding="utf-8")).get("jobs", [])
    except Exception: jobs = []
    p["jobs"] = [{"id": j.get("id"), "title": j.get("title"), "project": j.get("project") or "Common",
                  "auto": bool(j.get("auto")), "mode": j.get("mode", "single"), "trigger": j.get("trigger"),
                  "model": j.get("model"), "lead_model": j.get("lead_model"), "role_model": j.get("role_model"),
                  "skip_if_unchanged": j.get("skip_if_unchanged", j.get("mode") == "collab")} for j in jobs]
    try:
        import stellabor_admin
        p["today_tokens"] = stellabor_admin.today_tokens()      # {project: tokens today} for daily budgets
        p["budget_presets"] = stellabor_admin.BUDGETS
    except Exception:
        p["today_tokens"] = {}
    return p

def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")

class Bus:
    def __init__(self):
        self.clients = []
        self.lock = threading.Lock()
        self.slock = threading.RLock()  # protects state changes across threads
        self.exec_hook = None   # set by the runner: exec_hook(kind, arg) runs all, a team or a job
        self.stop_hook = None   # set by the runner: asks the current run to stop
        self.prefs_hook = None    # set by the runner: prefs_hook(prefs) applies settings at once
        self.restart_hook = None  # set by the runner: restart_hook(force) ends the process (the tray watchdog restarts it)
        self.auth_hook = None     # set by the runner: auth_hook() re-checks the login (True/False)
        self.history_hook = None  # set by the runner: history_hook(message, paths) commits dashboard changes to git
        self.project_hook = None  # set by the runner: project_hook(name, state) updates projects.json
        self.state = {
            "updated": now_iso(),
            "runner": {"state": "stopped", "note": "Runner not running"},
            "phase": "-",
            "agents": [],
            "pipeline": {"Waiting": [], "Working": [], "Review": [], "Approved": []},
            "deliverables": [],
            "feed": [],
        }
    def subscribe(self):
        q = queue.Queue(maxsize=2000)
        with self.lock: self.clients.append(q)
        return q
    def unsubscribe(self, q):
        with self.lock:
            if q in self.clients: self.clients.remove(q)
    def _publish(self, etype, data):
        with self.lock:
            for q in list(self.clients):
                try: q.put_nowait((etype, data))
                except queue.Full: pass
    # ---- High-level API (called by the runner) ----
    def push_state(self):
        with self.slock:
            self.state["updated"] = now_iso()
            snap = json.loads(json.dumps(self.state, ensure_ascii=False))
        self._publish("state", snap)
        self._write_status()
    def set_runner(self, state, note=""):
        self.state["runner"] = {"state": state, "note": note}; self.push_state()
    def set_phase(self, phase):
        self.state["phase"] = phase; self.push_state()
    def upsert_agent(self, aid, **kw):
        with self.slock:
            for a in self.state["agents"]:
                if a["id"] == aid: a.update(kw); break
            else:
                self.state["agents"].append({"id": aid, **kw})
        self.push_state()
    def rename_agent(self, old, new, **kw):
        """When a member is renamed on the dashboard, rename the live roster key too (add if missing)."""
        with self.slock:
            hit = next((a for a in self.state["agents"] if a["id"] in (old, new)), None)
            if hit: hit["id"] = new; hit.update(kw)
            else: self.state["agents"].append(dict({"id": new, "state": "idle", "task": "", "progress": 0}, **kw))
        self.push_state()
    def set_pipeline(self, pipeline):
        self.state["pipeline"] = pipeline; self.push_state()
    def add_deliverable(self, name, version, note=""):
        with self.slock:
            self.state["deliverables"] = ([{"name": name, "version": version,
                "ts": now_iso(), "note": note}] + self.state["deliverables"])[:50]
        self.push_state()
    def activity(self, agent, text, level="info"):
        ev = {"ts": now_iso(), "agent": agent, "text": text, "level": level}
        with self.slock:
            self.state["feed"] = (self.state["feed"] + [ev])[-200:]
        self._publish("activity", ev)
    def _write_status(self):
        try:
            snap = {"schema": 1, "updated": self.state["updated"],
                    "runner": self.state["runner"], "phase": self.state["phase"],
                    "agents": self.state["agents"]}
            STATUS.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

bus = Bus()

def _list(folder, limit, label):
    d = VAULT / folder; out = []
    if d.exists():
        fs = sorted(d.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)[:limit]
        for f in fs:
            out.append({"name": f.stem, "path": str(f.relative_to(VAULT)).replace("\\", "/"),
                        "when": datetime.datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="minutes"),
                        "folder": label})
    return out

def _status_of(f):
    try:
        t = f.read_text(encoding="utf-8")
        if t.startswith("---"):
            fm = t.split("---", 2)[1]
            for line in fm.splitlines():
                if line.strip().startswith("status:"):
                    return line.split(":", 1)[1].strip().strip(chr(34))
    except Exception:
        pass
    return None

def _pending():
    out = []
    d = VAULT / "030_Agents/runner/outputs"
    if d.exists():
        for f in sorted(d.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:40]:
            try:
                if "[Human review]" in f.read_text(encoding="utf-8"):
                    continue   # drafts already approved or rejected leave the list
            except Exception:
                pass
            out.append({"name": f.stem, "path": str(f.relative_to(VAULT)).replace("\\", "/"),
                        "when": datetime.datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="minutes"),
                        "folder": "Runner output (draft)", "status": "Draft"})
    for folder in ["020_Papers/summaries", "050_Reports"] + _research_note_dirs():
        dd = VAULT / folder
        if dd.exists():
            for f in dd.glob("*.md"):
                st = _status_of(f)
                if st in ("Waiting", "In review", "Draft"):
                    out.append({"name": f.stem, "path": str(f.relative_to(VAULT)).replace("\\", "/"),
                                "when": datetime.datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="minutes"),
                                "folder": folder, "status": st})
    return out[:40]

def approve_file(rel, action):
    try:
        t = (VAULT / rel).resolve()
        if not (str(t).startswith(str(VAULT.resolve())) and t.suffix == ".md" and t.exists()):
            return False
        txt = t.read_text(encoding="utf-8")
        stamp = datetime.datetime.now().isoformat(timespec="minutes")
        val = "Approved" if action == "Approved" else "Rejected"
        if txt.startswith("---") and "status:" in txt.split("---", 2)[1]:
            import re
            txt = re.sub(r"status:\s*.*", "status: " + val, txt, count=1)
        else:
            txt = txt.rstrip() + ("\n\n> [Human review] %s: %s\n" % (val, stamp))
        t.write_text(txt, encoding="utf-8")
        return True
    except Exception:
        return False

def org_data():
    """Returns agent and job definitions for the organization view."""
    def _load(p, key):
        try:
            return json.loads(p.read_text(encoding="utf-8")).get(key, [])
        except Exception:
            return []
    return {"agents": _load(AGENTS_JSON, "agents"), "jobs": _load(JOBS_JSON, "jobs"),
            "teams": _load(AGENTS_JSON, "teams"), "divisions": _load(AGENTS_JSON, "divisions")}

def _md_count(rel, recursive=False):
    d = VAULT / rel
    if not d.exists(): return 0
    try:
        return sum(1 for _ in (d.rglob("*.md") if recursive else d.glob("*.md")))
    except Exception:
        return 0

def _inbox_open():
    p = VAULT / "020_Papers/_inbox.md"
    if not p.exists(): return 0
    try:
        return sum(1 for l in p.read_text(encoding="utf-8").splitlines() if l.strip().startswith("- [ ]"))
    except Exception:
        return 0

def _research_note_dirs():
    """010_Research/<project>/notes folders (vault paths), whatever the project names are."""
    base = VAULT / "010_Research"
    return sorted(str(d.relative_to(VAULT)).replace("\\", "/") for d in base.glob("*/notes") if d.is_dir()) if base.exists() else []

def _research_notes():
    return sum(_md_count(f) for f in _research_note_dirs())

def _cycles():
    try: return sum(1 for f in _research_note_dirs() for _ in (VAULT / f).glob("*auto*.md"))
    except Exception: return 0

def _deliv_count():
    d = VAULT / "030_Agents/runner/outputs"
    if not d.exists(): return 0
    try: return sum(1 for _ in d.glob("*.md"))
    except Exception: return 0

def metrics_data():
    tiles = [
        {"key": "Candidates", "val": _inbox_open(), "sub": "Open in inbox"},
        {"key": "Summaries", "val": _md_count("020_Papers/summaries"), "sub": "020_Papers/summaries"},
        {"key": "Research notes", "val": _research_notes(), "sub": "Notes in 010_Research"},
        {"key": "Daily notes", "val": _md_count("070_Daily"), "sub": "070_Daily"},
        {"key": "outputs", "val": _deliv_count(), "sub": "Runner output"},
        {"key": "Automatic cycles", "val": _cycles(), "sub": "total research notes"},
        {"key": "Weekly report", "val": _md_count("050_Reports"), "sub": "050_Reports"},
        {"key": "Vault notes", "val": _md_count("", recursive=True), "sub": "all .md files"},
    ]
    return {"tiles": tiles, "updated": now_iso()}

def funnel_data():
    stages = [
        {"name": "Collect", "val": _inbox_open()},
        {"name": "Sorting and summarizing", "val": _md_count("020_Papers/summaries")},
        {"name": "Research", "val": _research_notes()},
        {"name": "Review & approval", "val": len(_pending())},
        {"name": "Outputs & archive", "val": _deliv_count()},
    ]
    return {"stages": stages}

def roadmap_data():
    try:
        return json.loads(ROADMAP_JSON.read_text(encoding="utf-8"))
    except Exception:
        return {"tracks": []}

def health_data():
    issues = {"empty": [], "no_status": [], "pending": len(_pending())}
    scan = ["020_Papers/summaries", "050_Reports", "070_Daily"] + _research_note_dirs()
    total = 0
    for folder in scan:
        d = VAULT / folder
        if not d.exists(): continue
        for f in d.glob("*.md"):
            total += 1
            try:
                t = f.read_text(encoding="utf-8")
            except Exception:
                continue
            if len(t.strip()) < 30:
                issues["empty"].append(folder + "/" + f.name)
            elif t.startswith("---") and "status:" not in t.split("---", 2)[1]:
                issues["no_status"].append(folder + "/" + f.name)
    return {
        "scanned": total,
        "empty": len(issues["empty"]), "empty_list": issues["empty"][:20],
        "no_status": len(issues["no_status"]), "no_status_list": issues["no_status"][:20],
        "pending": issues["pending"],
        "score": max(0, 100 - len(issues["empty"]) * 3 - len(issues["no_status"]) * 1 - issues["pending"] * 1),
    }

def capture_note(text):
    """Capture bar -> adds one line to the vault inbox (an agent tidies it later)."""
    try:
        text = (text or "").strip()
        if not text:
            return False
        p = VAULT / "000_Home/inbox.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().isoformat(timespec="minutes")
        line = "- [ ] %s  (dashboard %s)\n" % (text.replace("\n", " ")[:500], stamp)
        prev = p.read_text(encoding="utf-8") if p.exists() else "# Inbox\n\n"
        p.write_text(prev.rstrip() + "\n" + line, encoding="utf-8")
        return True
    except Exception:
        return False

def vault_scan():
    return {
        "deliverables": _list("030_Agents/runner/outputs", 40, "Runner output") + _list("050_Reports", 20, "Reports"),
        "notes": _list("070_Daily", 14, "Daily") + _list("020_Papers/summaries", 14, "paper summary"),
        "pending": _pending(),
    }

def read_vault_file(rel):
    try:
        t = (VAULT / rel).resolve()
        if t.is_relative_to(VAULT.resolve()) and t.suffix == ".md" and t.exists():
            return t.read_text(encoding="utf-8")[:60000]
    except Exception:
        pass
    return None

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _json(self, data, code=200):
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))

    def _local(self):
        host = self.headers.get('Host', '')
        allowed = {'localhost:%d' % self.server.server_port,
                   '127.0.0.1:%d' % self.server.server_port}
        origin = self.headers.get('Origin')
        return host in allowed and (origin is None or origin == 'http://' + host)

    # ---------- Login ----------
    PUBLIC_GET = ('/login', '/session/me', '/favicon.ico', '/manifest.webmanifest')
    def _sid(self):
        return auth.cookie_from(self.headers.get('Cookie'))
    def _authed(self):
        return auth.check_service(self.headers.get('X-Stellabor-Token')) or auth.check_session(self._sid())
    def _deny(self, p):
        wants_html = 'text/html' in (self.headers.get('Accept') or '') and not p.startswith(('/api/', '/events'))
        if wants_html:
            self.send_response(302); self.send_header('Location', '/login'); self.send_header('Cache-Control', 'no-store'); self.end_headers()
        else:
            self._json({'ok': False, 'error': 'login required', 'login': '/login'}, 401)
    def _public_get(self, p):
        if p == '/login':
            self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store'); self.send_header('X-Frame-Options', 'DENY'); self.end_headers()
            self.wfile.write(LOGIN_HTML.read_bytes()); return
        if p == '/session/me':
            return self._json({'ok': True, 'authed': self._authed(), 'has_password': auth.has_password()})
        if p in ('/favicon.ico', '/manifest.webmanifest') or p.startswith('/assets/'):
            name = {'/favicon.ico': 'stellabor.ico', '/manifest.webmanifest': 'manifest.webmanifest'}.get(p) or p[len('/assets/'):]
            f = (ASSETS / name).resolve()
            if f.parent == ASSETS.resolve() and f.is_file() and f.suffix in ('.png', '.svg', '.ico', '.webmanifest', '.json'):
                ct = {'.png': 'image/png', '.svg': 'image/svg+xml', '.ico': 'image/x-icon',
                      '.webmanifest': 'application/manifest+json', '.json': 'application/json'}[f.suffix]
                self.send_response(200); self.send_header('Content-Type', ct); self.send_header('Cache-Control', 'max-age=86400'); self.end_headers()
                self.wfile.write(f.read_bytes()); return
            self.send_response(404); self.end_headers(); return
    def _session_post(self, p, data):
        ip = self.client_address[0]
        try:
            if p == '/session/setup':          # first password: only while none is set, and only from this PC (127.0.0.1)
                if auth.has_password():
                    return self._json({'ok': False, 'error': 'A password is already set. To change it, run py auth.py set-password in a terminal'}, 409)
                auth.set_password(data.get('password', ''))
                tok, ttl = auth.new_session(bool(data.get('remember')))
            elif p == '/session/login':
                tok, ttl = auth.login(data.get('password', ''), ip, bool(data.get('remember')))
            else:                                # /session/logout
                auth.logout(self._sid())
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Set-Cookie', auth.clear_cookie()); self.end_headers()
                self.wfile.write(b'{"ok": true}'); return
        except auth.AuthError as exc:
            return self._json({'ok': False, 'error': str(exc)}, 401)
        self.send_response(200); self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store'); self.send_header('Set-Cookie', auth.set_cookie(tok, ttl, bool(data.get('remember')))); self.end_headers()
        self.wfile.write(b'{"ok": true}')

    ADMIN_POST = ('/api/project/new', '/api/agent/save', '/api/project/settings', '/api/agent/delete',
                  '/api/team/save', '/api/team/delete', '/api/job/save', '/api/job/delete')
    SCHED_POST = ('/api/sched/save', '/api/sched/delete', '/api/google/connect', '/api/google/sync', '/api/google/disconnect',
                  '/api/todo/save', '/api/todo/done', '/api/todo/delete')
    SESSION_POST = ('/session/login', '/session/setup', '/session/logout')
    def do_POST(self):
        p = self.path.split('?')[0]
        if p in self.SESSION_POST:
            if not self._local():
                return self._json({'ok': False, 'error': 'Local same-origin requests only'}, 403)
            try:
                size = int(self.headers.get('Content-Length', '0'))
                data = json.loads(self.rfile.read(size).decode('utf-8')) if 0 < size <= 4000 else {}
            except Exception:
                data = {}
            return self._session_post(p, data if isinstance(data, dict) else {})
        if not self._authed():
            return self._deny(p)
        if p == '/api/manuscript/start':
            if not self._local():
                return self._json({'ok': False, 'error': 'Local same-origin requests only'}, 403)
            return self._manuscript_start()
        if p == '/api/settings/save':
            if not self._local():
                return self._json({'ok': False, 'error': 'Local same-origin requests only'}, 403)
            import stellabor_settings
            try:
                size = int(self.headers.get('Content-Length', '0'))
                data = json.loads(self.rfile.read(size).decode('utf-8')) if 0 < size <= 4000 else {}
                res = stellabor_settings.save(str(data.get('claude_auth', '')), data.get('api_key') or None)
            except stellabor_settings.SettingsError as exc:
                return self._json({'ok': False, 'error': str(exc)}, 400)
            if bus.auth_hook:
                threading.Thread(target=bus.auth_hook, daemon=True).start()   # check the Claude connection again with the new method
            bus.activity('Director', 'Claude connection: %s' % ('my API key' if res['claude_auth'] == 'api_key' else 'my Claude login'), 'info')
            return self._json(dict(res, ok=True))
        if p == '/api/prefs/save':
            if not self._local():
                return self._json({'ok': False, 'error': 'Local same-origin requests only'}, 403)
            import stellabor_settings
            try:
                size = int(self.headers.get('Content-Length', '0'))
                data = json.loads(self.rfile.read(size).decode('utf-8')) if 0 < size <= 4000 else {}
                res = stellabor_settings.save_prefs(**{k: v for k, v in data.items() if k in stellabor_settings.PREFS})
            except (stellabor_settings.SettingsError, ValueError) as exc:
                return self._json({'ok': False, 'error': str(exc)}, 400)
            if bus.prefs_hook:
                threading.Thread(target=bus.prefs_hook, args=(res,), daemon=True).start()   # apply keep-awake and similar settings at once
            bus.activity('Director', 'Assistant settings changed: %s' % ', '.join('%s=%s' % kv for kv in data.items() if kv[0] in res), 'info')
            return self._json(dict(prefs=res, ok=True))
        if p not in self.ADMIN_POST and p not in self.SCHED_POST and p != '/api/decision/answer':
            return self._json({'ok': False, 'error': 'not found'}, 404)
        if not self._local():
            return self._json({'ok': False, 'error': 'Local same-origin requests only'}, 403)
        if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
            return self._json({'ok': False, 'error': 'application/json required'}, 415)
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 100000:
                return self._json({'ok': False, 'error': 'Invalid request size'}, 413)
            data = json.loads(self.rfile.read(size).decode('utf-8'))
            if not isinstance(data, dict):
                raise ValueError('JSON object required')
            if p in self.ADMIN_POST:
                return self._admin(p, data)
            if p in self.SCHED_POST:
                return self._sched(p, data)
            return self._decide(data)
        except (ValueError, TypeError) as exc:
            return self._json({'ok': False, 'error': str(exc)}, 400)
        except Exception:
            return self._json({'ok': False, 'error': 'The request failed'}, 500)

    def _decide(self, data):
        """The user's answer to a decision: ticked in the queue and, for a study, written to its decisions.md."""
        import dash_api, stellabor_decide as X
        d = next((x for x in X.items() if x["id"] == data.get('id')), {})
        folder = next((p.get('folder') or '' for p in dash_api.project_stats().get('projects', []) if d.get('project') and p.get('id') == d['project']), '')
        try:
            res = X.answer(data.get('id'), data.get('text'), folder)
        except X.DecideError as exc:
            return self._json({'ok': False, 'error': str(exc)}, 400)
        bus.activity('Director', 'Decision answered: %s' % d['title'][:80], 'ok')
        if bus.history_hook:
            bus.history_hook('dashboard: decision answered', [X.QUEUE] + ([res['saved']] if res.get('saved') else []))
        return self._json(res)

    def _admin(self, p, data):
        """Write requests: new study, member edits, project budget. Validation is in stellabor_admin (AdminError -> 400)."""
        import stellabor_admin
        try:
            if p == '/api/project/new':
                res = stellabor_admin.create_project(data, dry_run=bool(data.get('dry_run')))
                if res.get('ok') and not res.get('dry_run'):
                    for a in json.loads(AGENTS_JSON.read_text(encoding='utf-8')).get('agents', []):
                        if a.get('team') == res.get('team'):
                            bus.upsert_agent(a['id'], team=a.get('team', ''), avatar=a.get('avatar', '🤖'), role=a.get('role', ''),
                                             state='idle', task='', progress=0)
                    bus.activity('Director', 'New study created: %s (%s · job %s)' % (res['name'], res['team'], res['job']), 'ok')
                code = 200 if res.get('ok') else 409
            elif p == '/api/agent/save':
                res = stellabor_admin.save_agent(data); code = 200
                a = next((x for x in json.loads(AGENTS_JSON.read_text(encoding='utf-8')).get('agents', []) if x.get('id') == res['id']), {})
                bus.rename_agent(res.get('old'), res['id'], team=a.get('team', ''), avatar=a.get('avatar', '🤖'), role=a.get('role', ''))
                bus.activity('Director', 'Member saved: %s%s' % (res['id'], (' (old name %s · %d references updated)' % (res['old'], res['renamed_refs']))
                                                              if res.get('old') and res['old'] != res['id'] else ''), 'info')
            elif p == '/api/project/settings':
                res = stellabor_admin.set_project_settings(data); code = 200
            else:
                fn = {'/api/agent/delete': stellabor_admin.delete_agent, '/api/team/save': stellabor_admin.save_team, '/api/team/delete': stellabor_admin.delete_team,
                      '/api/job/save': stellabor_admin.save_job, '/api/job/delete': stellabor_admin.delete_job}[p]
                res = fn(data); code = 200
                if p == '/api/agent/delete':
                    bus.state['agents'] = [a for a in bus.state.get('agents', []) if a.get('id') != res['id']]; bus.push_state()
                bus.activity('Director', 'Settings changed: %s %s' % (p.split('/')[2], p.split('/')[3] + ' ' + str(res.get('id') or res.get('team') or '')), 'info')
            if code == 200 and res.get('ok') and not res.get('dry_run') and bus.history_hook:
                bus.history_hook('dashboard: %s %s' % (' '.join(p.split('/')[2:4]), res.get('name') or res.get('id') or res.get('team') or ''),
                                 ['030_Agents/runner/%s.json' % x for x in ('agents', 'jobs', 'projects', 'roadmap')] + ['030_Agents/run_log.md']
                                 + [f for f in res.get('files') or [] if not f.endswith('/')])
            try:
                import dash_api; dash_api._cache.clear()        # refresh project list and stats at once
            except Exception:
                pass
            return self._json(res, code)
        except stellabor_admin.AdminError as exc:
            return self._json({'ok': False, 'error': str(exc)}, 400)
        except FileExistsError as exc:
            return self._json({'ok': False, 'error': 'File or folder already exists, not overwritten: %s' % exc.filename}, 409)
        except Exception as exc:
            return self._json({'ok': False, 'error': 'Could not save: %s' % str(exc)[:200]}, 500)
    def _sched(self, p, data):
        """Schedule tab writes: save and delete my events, Google connect, sync and disconnect. Validation is in sched (SchedError -> 400)."""
        import stellabor_sched as S
        try:
            if p == '/api/sched/save':
                res = S.save_item(data)
                bus.activity('Director', 'Event saved: %s %s%s' % (res['date'], res['title'], ' · sent to Google' if res.get('push_result') == 'ok' else ''), 'info')
            elif p == '/api/sched/delete':
                res = S.delete_item(str(data.get('id', '')))
            elif p == '/api/todo/save':
                res = dict(S.save_todo(data), ok=True)
            elif p == '/api/todo/done':
                res = dict(S.set_todo_done(str(data.get('id', '')), data.get('done', True) is not False), ok=True)
            elif p == '/api/todo/delete':
                res = S.delete_todo(str(data.get('id', '')))
            elif p == '/api/google/connect':
                S.connect(); res = {'ok': True, 'status': S.status()}
            elif p == '/api/google/sync':
                res = {'ok': True, 'status': S.sync_async()}
            else:
                res = S.disconnect()
            return self._json(dict(res, ok=res.get('ok', True)))
        except S.SchedError as exc:
            return self._json({'ok': False, 'error': str(exc)}, 400)
        except Exception as exc:
            return self._json({'ok': False, 'error': 'Failed: %s' % str(exc)[:200]}, 500)

    MS_MAX = 60 * 1024 * 1024                 # sent as base64, so 40 MB of file plus room

    def _manuscript_start(self):
        """Starts a manuscript check: upload {name, b64} or point to {path} in the vault. Returns {id}."""
        import base64, binascii, pathlib, stellabor_manuscript as M
        try:
            size = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            return self._json({'ok': False, 'error': 'Could not read the length'}, 400)
        if size <= 0 or size > self.MS_MAX:
            return self._json({'ok': False, 'error': 'The file is too large (over 40 MB)'}, 413)
        try:
            data = json.loads(self.rfile.read(size).decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            return self._json({'ok': False, 'error': 'Could not read the request'}, 400)
        if not isinstance(data, dict):
            return self._json({'ok': False, 'error': 'Invalid request'}, 400)
        try:
            if data.get('b64'):
                raw = base64.b64decode(str(data['b64']), validate=True)
                src = M.save_upload(str(data.get('name') or 'manuscript.pdf'), raw)
            else:
                rel = str(data.get('path') or '').replace('\\', '/').lstrip('/')
                src = (M.VAULT / rel).resolve()
                if not src.is_relative_to(M.VAULT.resolve()) or not src.is_file():
                    return self._json({'ok': False, 'error': 'Only files inside the vault'}, 400)
            def notify(state, text, pct):
                """State of the Manuscript Spider: every step on its brain node; start, finish and failure in the activity log."""
                prog = None if pct is None else max(0.0, min(1.0, pct / 100.0))
                bus.upsert_agent(M.AGENT, state=state, task=text[:80], progress=prog)
                if state in ('done', 'error'):
                    bus.activity(M.AGENT, text, 'ok' if state == 'done' else 'err')
            jid = M.start(src, llm=data.get('llm', True) is not False, model=str(data.get('model') or 'sonnet'),
                          rewrite=data.get('rewrite') is True, notify=notify)
        except (binascii.Error, ValueError):
            return self._json({'ok': False, 'error': 'Could not read the file'}, 400)
        except M.ManuscriptError as exc:
            return self._json({'ok': False, 'error': str(exc)}, 400)
        bus.activity(M.AGENT, 'Manuscript check started: %s' % pathlib.Path(src).name, 'info')
        return self._json({'ok': True, 'id': jid})

    def _hdr(self, ctype, code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
    def do_GET(self):
        p = self.path.split("?")[0]
        if p in self.PUBLIC_GET or p.startswith('/assets/'):
            return self._public_get(p)
        if not self._authed():
            return self._deny(p)
        if p in ('/settings', '/api/settings'):
            import stellabor_settings, stellabor_awake
            if p == '/api/settings':
                return self._json(dict(stellabor_settings.public(), prefs=stellabor_settings.prefs(), awake=stellabor_awake.status(), auth=bus.state.get('auth', {})))
            self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.send_header('Cache-Control', 'no-store'); self.end_headers()
            self.wfile.write(SETTINGS_HTML.read_bytes()); return
        if p == '/api/manuscript':
            import stellabor_manuscript as M
            q = parse_qs(urlparse(self.path).query)
            jid = q.get('id', [''])[0]
            if jid:
                try:
                    since = int(q.get('since', ['0'])[0] or 0)
                except ValueError:
                    since = 0
                return self._json(dict(M.job(jid, since, q.get('doc', [''])[0] == '1'), ok=True))
            return self._json({'ok': True, 'recent': M.recent(), 'llm': M.llm_available()})
        elif p == '/api/search':
            if not self._authed():
                return self._deny(p)
            import stellabor_search
            q = parse_qs(urlparse(self.path).query).get('q', [''])[0]
            return self._json(dict(results=stellabor_search.search(q, 20), **stellabor_search.status()))
        elif p == '/api/briefing':
            if not self._authed():
                return self._deny(p)
            import stellabor_brief
            try:
                data = stellabor_brief.build(); stellabor_brief.ensure_ai(data)
                if data['ai']['state'] == 'none' and data['prefs'].get('briefing'): data['ai']['state'] = 'running'
                return self._json(data)
            except Exception as exc:
                return self._json({'ok': False, 'error': 'Briefing failed: %s' % str(exc)[:200]}, 500)
        elif p in ('/api/sched', '/api/google/status'):
            import stellabor_sched as S
            q = parse_qs(urlparse(self.path).query)
            try:
                data = S.status() if p == '/api/google/status' else S.overview(q.get('from', [None])[0], q.get('to', [None])[0])
                return self._json(data)
            except Exception as exc:
                return self._json({'ok': False, 'error': str(exc)[:200]}, 500)
        elif p.startswith("/events"):
            self._hdr("text/event-stream"); self.send_header("Connection", "keep-alive"); self.end_headers()
            q = bus.subscribe()
            try:
                self._sse("state", bus.state)          # current state as soon as a client connects
                while True:
                    try:
                        etype, data = q.get(timeout=15)
                        self._sse(etype, data)
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n"); self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                bus.unsubscribe(q)
        elif p.startswith("/state"):
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps(bus.state, ensure_ascii=False).encode("utf-8"))
        elif p == "/org":
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps(org_data(), ensure_ascii=False).encode("utf-8"))
        elif p == "/run":
            q = parse_qs(urlparse(self.path).query)
            if q.get("all"):
                kind, arg = "all", None
            elif q.get("team"):
                kind, arg = "team", unquote(q.get("team", [""])[0])
            elif q.get("job"):
                kind, arg = "job", unquote(q.get("job", [""])[0])
            else:
                kind, arg = "", None
            ok = False
            if bus.exec_hook and kind:
                threading.Thread(target=bus.exec_hook, args=(kind, arg), daemon=True).start()
                ok = True
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps({"ok": ok, "kind": kind, "arg": arg}, ensure_ascii=False).encode("utf-8"))
        elif p == "/stop":
            ok = False
            if bus.stop_hook:
                try: bus.stop_hook(); ok = True
                except Exception: ok = False
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps({"ok": ok}).encode("utf-8"))
        elif p == "/restart":
            # Ending the runner lets the tray watchdog restart it with new code within 15 seconds
            # (needed after editing runner.py; settings files are reloaded every cycle, code is not)
            q = parse_qs(urlparse(self.path).query)
            force = bool(q.get("force"))
            ok, msg = False, "No restart hook: the runner is not in app mode."
            if bus.restart_hook:
                try: ok, msg = bus.restart_hook(force)
                except Exception as e: ok, msg = False, str(e)[:120]
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps({"ok": ok, "msg": msg}, ensure_ascii=False).encode("utf-8"))
        elif p.startswith("/api/") and p in ("/api/stats", "/api/activity", "/api/decisions", "/api/files"):
            import dash_api
            q = parse_qs(urlparse(self.path).query)
            try:
                if p == "/api/stats": data = dash_api.project_stats()
                elif p == "/api/activity": data = {"feed": dash_api.activity_feed(int(q.get("days", ["14"])[0]))}
                elif p == "/api/decisions": data = {"items": dash_api.decisions()}
                else: data = {"files": dash_api.list_files(unquote(q.get("scope", ["all"])[0]))}
            except Exception as e:
                data = {"error": str(e)[:200]}
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
        elif p in ("/api/file", "/api/open"):
            import dash_api
            if not self._local():
                self._hdr("text/plain; charset=utf-8", 403); self.end_headers(); self.wfile.write("Local requests only".encode("utf-8")); return
            relp = unquote(parse_qs(urlparse(self.path).query).get("path", [""])[0])
            f = dash_api.safe_path(relp)
            if f is None:
                self._hdr("text/plain; charset=utf-8", 404); self.end_headers(); self.wfile.write("File missing or path not allowed".encode("utf-8")); return
            if p == "/api/open":
                ok = False
                try: os.startfile(str(f)); ok = True        # open in the default app (Windows)
                except Exception: ok = False
                self._hdr("application/json; charset=utf-8"); self.end_headers()
                self.wfile.write(json.dumps({"ok": ok}).encode("utf-8")); return
            if f.stat().st_size > 60 * 1024 * 1024:
                self._hdr("text/plain; charset=utf-8", 413); self.end_headers(); self.wfile.write("The file is too large (over 60 MB)".encode("utf-8")); return
            self.send_response(200)
            self.send_header("Content-Type", dash_api.mime_of(f)); self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            if f.suffix.lower() in (".html", ".htm", ".svg"):
                self.send_header("Content-Security-Policy", "sandbox allow-scripts")
            self.end_headers(); self.wfile.write(f.read_bytes())
        elif p == "/auth":
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps(bus.state.get("auth", {"ok": None}), ensure_ascii=False).encode("utf-8"))
        elif p == "/auth/check":
            ok = None
            if bus.auth_hook:
                try: ok = bool(bus.auth_hook())
                except Exception: ok = None
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps({"ok": ok, "auth": bus.state.get("auth")}, ensure_ascii=False).encode("utf-8"))
        elif p == "/projects":
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps(projects_data(), ensure_ascii=False).encode("utf-8"))
        elif p == "/project":
            q = parse_qs(urlparse(self.path).query)
            name = unquote(q.get("id", [""])[0]); st = q.get("state", [""])[0]
            ok, msg = False, ""
            if name and st in ("on", "sleep", "off") and bus.project_hook:
                try: bus.project_hook(name, st); ok = True; bus.activity("Director", "Project %s → %s" % (name, {"on": "on", "sleep": "sleep", "off": "off"}[st]), "info")
                except Exception as e: msg = str(e)[:120]
            else:
                msg = "id and state (on/sleep/off) required, or the runner is not in app mode"
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps({"ok": ok, "msg": msg}, ensure_ascii=False).encode("utf-8"))
        elif p in ("/usage", "/runs"):
            q = parse_qs(urlparse(self.path).query)
            try: days = max(1, min(90, int(q.get("days", ["7"])[0])))
            except Exception: days = 7
            data = usage_data(days) if p == "/usage" else {"days": days, "runs": _jsonl(RUNLOG_JSONL, days)[::-1]}
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
        elif p in ("/metrics", "/funnel", "/roadmap", "/health"):
            fn = {"/metrics": metrics_data, "/funnel": funnel_data, "/roadmap": roadmap_data, "/health": health_data}[p]
            try: data = fn()
            except Exception as e: data = {"error": str(e)}
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
        elif p == "/capture":
            q = parse_qs(urlparse(self.path).query)
            ok = capture_note(unquote(q.get("text", [""])[0]))
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps({"ok": ok}).encode("utf-8"))
        elif p == "/vault":
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps(vault_scan(), ensure_ascii=False).encode("utf-8"))
        elif p == "/vault/approve":
            q = parse_qs(urlparse(self.path).query)
            rel = unquote(q.get("path", [""])[0]); act = q.get("action", ["Approved"])[0]
            ok = approve_file(rel, act)
            self._hdr("application/json; charset=utf-8"); self.end_headers()
            self.wfile.write(json.dumps({"ok": ok}).encode("utf-8"))
        elif p == "/vault/file":
            rel = unquote((parse_qs(urlparse(self.path).query).get("path", [""])[0]))
            txt = read_vault_file(rel)
            if txt is None:
                self._hdr("text/plain; charset=utf-8", 404); self.end_headers(); self.wfile.write("File not found".encode())
            else:
                self._hdr("text/markdown; charset=utf-8"); self.end_headers(); self.wfile.write(txt.encode("utf-8"))
        elif p.endswith(".js") and "/" not in p.strip("/"):
            f = HERE / p.strip("/")
            if f.exists() and f.suffix == ".js":
                self._hdr("application/javascript; charset=utf-8"); self.end_headers()
                self.wfile.write(f.read_bytes())
            else:
                self._hdr("text/plain", 404); self.end_headers(); self.wfile.write(b"not found")
        else:
            self._hdr("text/html; charset=utf-8"); self.end_headers()
            try: self.wfile.write(HTML.read_bytes())
            except Exception: self.wfile.write(b"<h1>dashboard.html not found</h1>")
    def _sse(self, etype, data):
        payload = json.dumps(data, ensure_ascii=False)
        self.wfile.write(("event: %s\ndata: %s\n\n" % (etype, payload)).encode("utf-8"))
        self.wfile.flush()

def _heartbeat(interval=10):
    import time
    while True:
        time.sleep(interval)
        bus.push_state()          # keeps the screen fresh while the process is alive

def start(port=8765):
    try:
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        print("⚠️  Port %d is already in use: another runner is open." % port)
        print("    Run only one at a time. Stop the other window with Ctrl+C and start again,")
        print("    or use another port for this one:  set DASH_PORT=8770  and start again.")
        return None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Thread(target=_heartbeat, daemon=True).start()
    print("Dashboard: http://localhost:%d  (Ctrl+C to stop)" % port)
    return srv
