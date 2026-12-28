# -*- coding: utf-8 -*-
"""Read API for the Stellabor dashboard (stdlib only).

- project_stats(): notes, 14-day changes, last change, recent files and outputs per folder in 010_Research and 015_Projects
- activity_feed(): _runs.jsonl plus the latest lines of run_log.md
- decisions(): open items waiting for a person (→user/PI/author) in the queues
- list_files(): outputs and notes that can be opened from Stellabor
- safe_path(): blocks anything outside the vault, hidden folders and secret files
"""
import datetime, json, os, pathlib, re, threading, time

HERE  = pathlib.Path(__file__).resolve().parent
VAULT = HERE.parents[1]
RUNLOG = HERE / "_runs.jsonl"
JOBS_JSON = HERE / "jobs.json"
EXECLOG = VAULT / "030_Agents" / "run_log.md"
QUEUES = [VAULT / "030_Agents" / "queue.md", VAULT / "030_Agents" / "project_queue.md"]
DEPS = (("010_Research", "Research"), ("015_Projects", "Projects"))   # Default division of a folder; the division in projects.json wins
DEP_ALIAS = {"Research dept": "Research", "PM": "Projects", "Common": "Operations"}
PROJECTS_JSON = HERE / "projects.json"

def _proj_meta():
    try: return json.loads(PROJECTS_JSON.read_text(encoding="utf-8")).get("projects", {})
    except Exception: return {}
DOC_EXT = {".md", ".pdf", ".pptx", ".docx", ".xlsx", ".html", ".png", ".jpg", ".jpeg", ".svg", ".csv",
           ".py", ".r", ".ctl", ".sas", ".json", ".txt", ".lst", ".ipynb"}
VIEW_EXT = {".md", ".pdf", ".pptx", ".docx", ".xlsx", ".html", ".png", ".jpg", ".jpeg", ".svg", ".csv", ".txt"}
SKIP_DIRS = {".git", ".obsidian", ".claude", ".agents", "__pycache__", "node_modules", ".ipynb_checkpoints", "venv", ".venv"}
DENY_NAMES = re.compile(r"(^\.env|credential|secret|token|\.key$|\.pem$|id_rsa)", re.I)
_lock = threading.Lock()
_cache = {}

_building = set()

def _cached(key, ttl, fn):
    """Cached within ttl. Afterwards returns the old value at once and rebuilds once in the background (only the first call waits)."""
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        stale = hit is not None
        if stale and key in _building:
            return hit[1]
        _building.add(key)

    def build():
        try:
            val = fn()
            with _lock:
                _cache[key] = (time.time(), val)
            return val
        finally:
            with _lock:
                _building.discard(key)

    if stale:
        threading.Thread(target=build, daemon=True, name="cache-" + key).start()
        return hit[1]
    return build()

def rel(p):
    return pathlib.Path(p).resolve().relative_to(VAULT.resolve()).as_posix()

def safe_path(relpath):
    """Regular files inside the vault only. Refuses hidden folders (.git etc.) and secret file names. None if missing."""
    try:
        t = (VAULT / (relpath or "")).resolve()
        t.relative_to(VAULT.resolve())
    except Exception:
        return None
    parts = t.relative_to(VAULT.resolve()).parts
    if not parts or any(x in SKIP_DIRS or x.startswith(".") for x in parts[:-1]) or DENY_NAMES.search(t.name):
        return None
    return t if t.is_file() else None

# ---------- Correcting for tidy-up commits ----------
# Tidy-up commits (renames, link updates) change file times. For those files, use the last real change found in git.
CLEAN_GREP = "^tidy(vault)"
def _git(args):
    import subprocess
    kw = {}
    if os.name == "nt":
        si = subprocess.STARTUPINFO(); si.dwFlags |= subprocess.STARTF_USESHOWWINDOW; si.wShowWindow = 0
        kw = {"creationflags": 0x08000000, "startupinfo": si}
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=false"] + args, cwd=str(VAULT), capture_output=True,
                           encoding="utf-8", errors="replace", timeout=60, **kw)
        return r.stdout or ""
    except Exception:
        return ""

def _clean_fix(ttl=900):
    """(files touched by tidy-up commits -> time, path -> last commit that was not a tidy-up, new name -> old name)."""
    def build():
        touched, renamed = {}, {}
        cur = None
        for line in _git(["log", "--since=60.days", "--grep=" + CLEAN_GREP, "-M", "--name-status", "--format=@%ct"]).splitlines():
            if line.startswith("@"): cur = int(line[1:]); continue
            parts = line.split("\t")
            if len(parts) >= 2 and cur:
                new = parts[-1]; touched.setdefault(new, cur)
                if parts[0].startswith("R") and len(parts) == 3: renamed[new] = parts[1]
        last = {}; cur = None
        for line in _git(["log", "--since=400.days", "--invert-grep", "--grep=" + CLEAN_GREP, "--name-only", "--format=@%ct"]).splitlines():
            if line.startswith("@"): cur = int(line[1:]); continue
            if line.strip() and cur and line not in last: last[line] = cur
        return touched, last, renamed
    return _cached("cleanfix", ttl, build)

def true_mtime(relp, m):
    """A .md changed within 15 minutes of a tidy-up commit is treated as changed by it, so the earlier commit time is used.
    (None when git does not know the file -> left out of recent changes)"""
    touched, last, renamed = _clean_fix()
    times = _cached("cleantimes", 900, lambda: sorted(set(touched.values())))
    near = touched.get(relp) is not None and abs(m - touched[relp]) <= 1800
    if not near and relp.endswith(".md"):
        near = any(abs(m - tc) <= 900 for tc in times)
    if not near:
        return m
    return last.get(relp) or last.get(renamed.get(relp, "")) or None

# ---------- Projects ----------
def _job_aliases():
    """project and root in jobs.json -> {folder: project ID} (e.g. 010_Research/my-project -> project ID)."""
    out = {}
    try:
        for j in json.loads(JOBS_JSON.read_text(encoding="utf-8")).get("jobs", []):
            if j.get("project") and j.get("root"):
                out[j["root"].strip("/")] = j["project"]
    except Exception:
        pass
    return out

def _walk(folder):
    for dp, dns, fns in os.walk(folder):
        dns[:] = [d for d in dns if d not in SKIP_DIRS and not d.startswith(".")]
        for fn in fns:
            yield pathlib.Path(dp) / fn

def _scan_project(folder, pid, dep, today):
    days = [0] * 14; md = 0; files = 0; last = (0, ""); recent = []; outputs = []
    start14 = datetime.datetime.combine(today - datetime.timedelta(days=13), datetime.time())
    for f in _walk(folder):
        ext = f.suffix.lower()
        if ext not in DOC_EXT: continue
        try: m = f.stat().st_mtime
        except OSError: continue
        m = true_mtime(rel(f), m)
        files += 1
        if m is None: continue
        if ext == ".md": md += 1
        dt = datetime.datetime.fromtimestamp(m)
        if dt >= start14:
            days[(dt.date() - start14.date()).days] += 1
        if m > last[0]: last = (m, rel(f))
        if ext in VIEW_EXT:
            recent.append((m, rel(f)))
            if "outputs" in f.parts: outputs.append((m, rel(f)))
    recent.sort(reverse=True); outputs.sort(reverse=True)
    hub = None
    for cand in (folder / (folder.name + ".md"), folder / (pid + ".md")):
        if cand.exists(): hub = rel(cand); break
    lastdt = datetime.datetime.fromtimestamp(last[0]) if last[0] else None
    return {"id": pid, "folder": rel(folder), "dep": dep, "md": md, "files": files, "d14": days,
            "w7": sum(days[7:]), "today": days[-1],
            "last": lastdt.isoformat(timespec="minutes") if lastdt else None,
            "age": (today - lastdt.date()).days if lastdt else None, "last_file": last[1],
            "recent": [p for _, p in recent[:6]], "outputs": [p for _, p in outputs[:12]], "hub": hub}

def project_stats(ttl=120):
    def build():
        today = datetime.date.today(); alias = _job_aliases(); out = []; meta = _proj_meta()
        for top, dep0 in DEPS:
            base = VAULT / top
            if not base.exists(): continue
            for d in sorted(base.iterdir()):
                if not d.is_dir() or d.name.startswith((".", "_")): continue
                pid = alias.get(rel(d), d.name)
                m = meta.get(pid) or {}
                dep = DEP_ALIAS.get(m.get("division") or m.get("department") or dep0, m.get("division") or m.get("department") or dep0)
                out.append(_scan_project(d, pid, dep, today))
        # Common = knowledge work outputs (paper summaries, daily notes, reports, runner outputs)
        common = {"id": "Common", "folder": "", "dep": "Operations", "md": 0, "files": 0, "d14": [0] * 14, "recent": [], "outputs": [], "hub": None,
                  "last": None, "age": None, "last_file": ""}
        parts = [_scan_project(VAULT / p, "Common", "Common", today) for p in ("020_Papers/summaries", "070_Daily", "050_Reports", "030_Agents/runner/outputs") if (VAULT / p).exists()]
        for s in parts:
            common["md"] += s["md"]; common["files"] += s["files"]
            common["d14"] = [a + b for a, b in zip(common["d14"], s["d14"])]
            if s["last"] and (not common["last"] or s["last"] > common["last"]):
                common.update(last=s["last"], age=s["age"], last_file=s["last_file"])
            common["recent"] += s["recent"]
        common["recent"] = sorted(common["recent"], key=lambda p: (VAULT / p).stat().st_mtime, reverse=True)[:6]
        common["w7"] = sum(common["d14"][7:]); common["today"] = common["d14"][-1]
        return {"generated": datetime.datetime.now().isoformat(timespec="seconds"), "projects": [common] + out}
    return _cached("stats", ttl, build)

def project_ids():
    return [p["id"] for p in project_stats()["projects"]]

ALIAS_BASE = {"Collect papers": "Common", "Daily": "Common", "Weekly report": "Common", "Summarize papers": "Common"}
def _aliases():
    """Aliases for guessing the project from activity text: defaults plus "aliases" in projects.json (e.g. {"short name": "project ID"})."""
    try: extra = json.loads(PROJECTS_JSON.read_text(encoding="utf-8")).get("aliases", {})
    except Exception: extra = {}
    return dict(extra, **ALIAS_BASE)

def guess_project(text):
    t = text or ""
    for pid in sorted(project_ids(), key=len, reverse=True):
        if pid != "Common" and pid in t: return pid
    for k, v in _aliases().items():
        if k in t: return v
    return None

# ---------- Activity ----------
def _plain(s):
    s = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", s)
    s = re.sub(r"\[\[([^\]]+)\]\]", lambda m: m.group(1).split("/")[-1], s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    return s.strip()

def activity_feed(days=14, limit=60):
    cut = datetime.datetime.now() - datetime.timedelta(days=days); rows = []
    try:
        for line in RUNLOG.read_text(encoding="utf-8").splitlines():
            try: r = json.loads(line)
            except Exception: continue
            if str(r.get("ts", "")) < cut.isoformat(): continue
            ok = r.get("ok"); kind = r.get("kind") or ""
            why = {"auth": "Login expired", "limit": "Usage limit", "error": "Run error", "partial": "Partial error"}.get(kind, "")
            if kind == "skip":
                why = (r.get("note") or "")[:60]
            rows.append({"ts": r.get("ts"), "project": r.get("project") or "Common", "kind": "ok" if ok else "bad", "source": "Runner",
                         "text": "%s %s%s" % (r.get("title") or r.get("job"), "Skipped" if kind == "skip" else ("Done" if ok else "Failed"),
                                               (" — " + why) if why else ""),
                         "job": r.get("job")})
    except Exception:
        pass
    try:
        lines = EXECLOG.read_text(encoding="utf-8").splitlines()
        seq = 0
        for line in lines[-120:]:
            m = re.match(r"^- (\d{4}-\d{2}-\d{2}) · (.+)$", line.strip())
            if not m: continue
            d = datetime.datetime.fromisoformat(m.group(1))
            if d < cut.replace(hour=0, minute=0): continue
            seq += 1; text = _plain(m.group(2))
            kind = "new" if re.search(r"(?i)started|created|\bnew\b", text) else ("an" if re.search(r"(?i)reproduc|validat|analy|sensitivity|estimat", text) else "ok")
            rows.append({"ts": (d + datetime.timedelta(seconds=seq)).isoformat(timespec="seconds"), "date_only": True,
                         "project": guess_project(text) or "Common", "kind": kind, "source": "run log", "text": text[:220]})
    except Exception:
        pass
    rows.sort(key=lambda r: r["ts"], reverse=True)
    return rows[:limit]

# ---------- Decisions waiting ----------
PRI = (("🚨", "P0"), ("🔴", "P1"), ("🟠", "P2"), ("🆕", "P2"), ("🟢", "P3"), ("🔵", "P3"), ("⚠️", "P2"))
def decisions():
    out = []; today = datetime.date.today()
    for q in QUEUES:
        try: lines = q.read_text(encoding="utf-8").splitlines()
        except Exception: continue
        for i, line in enumerate(lines):
            s = line.strip()
            if not s.startswith("- [ ]") or "→" not in s or not re.search(r"→[^)]*(user|PI|author)", s): continue
            m = re.search(r"\[(\d{4}-\d{2}-\d{2})", s); date = m.group(1) if m else None
            p = re.search(r"\bP([0-3])\b", s); pri = "P" + p.group(1) if p else next((v for k, v in PRI if k in s[:12]), "P2")
            body = _plain(re.sub(r"^- \[ \]\s*", "", s))
            body = re.sub(r"^[^\w(\[~]+", "", body)                 # leading emoji
            body = re.sub(r"^~~|~~", "", body)
            body = re.sub(r"^\([^)]*\)\s*", "", body)                    # owner marks such as (→user)
            body = re.sub(r"^\[[^\]]*\]\s*", "", body)                   # marks such as [2026-07-29 ... P0]
            segs = [x.strip() for x in re.split(r" — |\. ", body) if x.strip()]
            title = segs[0] if segs else body
            if len(title) < 14 and len(segs) > 1: title = title + " — " + segs[1]
            title = title[:120]
            age = (today - datetime.date.fromisoformat(date)).days if date else None
            out.append({"file": rel(q), "line": i + 1, "date": date, "age": age, "pri": pri, "title": title,
                        "project": guess_project(s) or ("Common" if "PM_" not in q.name else None), "pm": "PM_" in q.name})
    out.sort(key=lambda d: (d["pri"], -(d["age"] or 0)))
    return out

# ---------- File list ----------
def list_files(scope="all", limit=200):
    stats = project_stats()["projects"]; rows = []
    def add(path, project, kind):
        f = VAULT / path
        try: st = f.stat()
        except OSError: return
        m = true_mtime(path, st.st_mtime) or st.st_mtime
        rows.append({"path": path, "name": f.name, "ext": f.suffix.lower().lstrip("."), "size": st.st_size,
                     "mtime": datetime.datetime.fromtimestamp(m).isoformat(timespec="minutes"), "project": project, "kind": kind})
    if scope in ("all", "Runner"):
        d = HERE / "outputs"
        if d.exists():
            for f in sorted(d.rglob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:60]:
                kind = "Runner output"
                try:
                    if f.stat().st_size < 700 and re.search(r"Failed to authenticate|OAuth access token|\[error\]", f.read_text(encoding="utf-8", errors="ignore")):
                        kind = "Runner failure log"      # Outputs that are really saved login failures
                except OSError:
                    pass
                add(rel(f), "Common", kind)
    for s in stats:
        if scope not in ("all", s["id"]) or s["id"] == "Common": continue
        seen = set()
        for p in s["outputs"]:
            seen.add(p); add(p, s["id"], "outputs")
        for p in s["recent"]:
            if p not in seen: add(p, s["id"], "Recent work")
    if scope in ("all", "Common"):
        for top, kind, n in (("050_Reports", "Reports", 12), ("070_Daily", "Daily", 10)):
            d = VAULT / top
            if d.exists():
                for f in sorted(d.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:n]:
                    add(rel(f), "Common", kind)
    rows.sort(key=lambda r: r["mtime"], reverse=True)
    return rows[:limit]

MIME = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml",
        ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8", ".gif": "image/gif", ".webp": "image/webp"}
TEXT_EXT = {".md", ".txt", ".csv", ".json", ".py", ".r", ".ctl", ".sas", ".lst", ".log", ".yaml", ".yml", ".tsv"}
def mime_of(path):
    ext = path.suffix.lower()
    if ext in MIME: return MIME[ext]
    if ext in TEXT_EXT: return "text/plain; charset=utf-8"
    return "application/octet-stream"
