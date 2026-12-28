"""The Today briefing shown first each day: to-dos, a timeline, and a few lines of priorities from the AI assistant.

Data (all local): Google cache, my events (060_Schedule/_stellabor_events.json), dated tasks in the vault, decisions waiting
(queue), Stellabor jobs due today, failures in the last 24 hours.
AI guidance: one light-model call a day using only that summary (no tools), cached in `_briefing_cache.json`.
"""
import datetime, json, pathlib, re, threading

import stellabor_sched, stellabor_settings

HERE = pathlib.Path(__file__).resolve().parent
CACHE = HERE / "_briefing_cache.json"
LOCAL = stellabor_sched.LOCAL
WD = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WD_KO = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_gen = {"running": False, "error": ""}


def _jobs_today(today):
    """Stellabor jobs that will run on their own today -> [{time, title, kind}] (a simpler version of the runner's auto_due)."""
    try:
        jobs = json.loads((HERE / "jobs.json").read_text(encoding="utf-8")).get("jobs", [])
        pj = json.loads((HERE / "projects.json").read_text(encoding="utf-8"))
    except Exception:
        return []
    projs = pj.get("projects", {}); out = []
    for j in jobs:
        name = j.get("project") or "Common"
        st = (projs.get(name) or {}).get("state", "on" if name == "Common" else "off")
        if st == "off":
            continue
        tr = j.get("trigger") or {}; typ = tr.get("type")
        if j.get("auto") and typ == "daily":
            out.append({"time": tr.get("at", "09:00"), "title": j.get("title", j["id"]), "kind": "stellabor"})
        elif j.get("auto") and typ == "weekly" and WD[today.weekday()] == tr.get("day", "mon"):
            out.append({"time": tr.get("at", "09:00"), "title": j.get("title", j["id"]) + " (weekly)", "kind": "stellabor"})
        elif j.get("auto") and typ == "interval":
            out.append({"time": "", "title": "%s (every %d min)" % (j.get("title", j["id"]), tr.get("minutes", 60)), "kind": "stellabor"})
        elif j.get("mode") == "collab" and st == "on" and not j.get("continuous"):
            at = (projs.get(name) or {}).get("at") or pj.get("collab_at", "10:00")
            out.append({"time": at, "title": "%s team cycle" % name, "kind": "stellabor"})
    return out


def _failures(hours=24):
    out = []; since = datetime.datetime.now() - datetime.timedelta(hours=hours)
    try:
        for line in (HERE / "_runs.jsonl").read_text(encoding="utf-8").splitlines()[-300:]:
            try: r = json.loads(line)
            except ValueError: continue
            if not r.get("ok") and r.get("kind") != "skip" and datetime.datetime.fromisoformat(r["ts"]) >= since:
                out.append({"title": r.get("title") or r.get("job"), "kind": r.get("kind") or "error", "ts": r["ts"]})
    except Exception:
        pass
    return out[-5:]


def _bucket(t):
    if not t: return "All day"
    h = int(t[:2])
    return "Morning" if h < 12 else "Afternoon" if h < 18 else "Evening"


def build(now=None, decisions=None):
    now = now or datetime.datetime.now(LOCAL); today = now.date(); ds = today.isoformat()
    wk = (today + datetime.timedelta(days=7)).isoformat()
    cache = stellabor_sched._read_cache()
    cols = {c["id"]: c.get("color") for c in cache.get("calendars", [])}
    tl = []
    for e in cache.get("events", []):
        if e["date"] <= ds <= e.get("end_date", e["date"]):
            tl.append({"time": "" if e.get("all_day") else e.get("start", ""), "end": e.get("end", ""), "title": e["title"], "kind": "google",
                       "place": e.get("place", ""), "link": e.get("link", ""), "color": cols.get(e.get("cal"))})
    for it in stellabor_sched.list_items():
        if it["date"] <= ds <= (it.get("end_date") or it["date"]):
            tl.append({"time": it.get("start", ""), "end": it.get("end", ""), "title": it["title"], "kind": "mine", "place": it.get("place", ""), "id": it["id"]})
    tl += _jobs_today(today)
    tl.sort(key=lambda x: (x["time"] == "", x["time"]))
    buckets = {b: [x for x in tl if _bucket(x["time"]) == b] for b in ("All day", "Morning", "Afternoon", "Evening")}
    tasks = stellabor_sched.vault_tasks()
    rec = lambda t: "🔁" in t["title"]
    due_today = [t for t in tasks if t["date"] == ds]
    overdue = [t for t in tasks if t["date"] < ds and not rec(t)]
    recent_over = sorted([t for t in overdue if t["date"] >= (today - datetime.timedelta(days=30)).isoformat()], key=lambda t: t["date"], reverse=True)
    week = [t for t in tasks if ds < t["date"] <= wk and not rec(t)]
    week += [{"title": it["title"], "date": it["date"], "file": "", "mine": True} for it in stellabor_sched.list_items() if ds < it["date"] <= wk]
    week.sort(key=lambda t: t["date"])
    mail = cache.get("mail", [])
    unread = [m for m in mail if m.get("unread")]
    if decisions is None:
        try:
            import dash_api; decisions = dash_api.decisions()
        except Exception:
            decisions = []
    return {"date": ds, "weekday": WD_KO[today.weekday()], "now": now.strftime("%H:%M"),
            "greeting": "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 18 else "Good evening",
            "timeline": buckets, "today_tasks": due_today, "overdue": recent_over[:8], "overdue_old": len(overdue) - len(recent_over),
            "todos": stellabor_sched.list_todos(),                     # Open ones plus recently finished (can be unticked on screen)
            "week": week[:12], "decisions": decisions[:3], "decisions_total": len(decisions),
            "mail": {"unread": len(unread), "important": [m for m in unread if m.get("important")][:3] or unread[:3], "fetched": cache.get("fetched")},
            "failures": _failures(), "google": {"connected": bool(cache.get("fetched")), "fetched": cache.get("fetched")},
            "ai": _ai_note(ds), "prefs": stellabor_settings.prefs()}


# ───────── AI guidance (once a day) ─────────
def _read():
    try: return json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception: return {}


def _ai_note(ds):
    c = _read()
    if c.get("date") == ds and c.get("note"):
        return {"state": "ready", "note": c["note"], "at": c.get("at")}
    return {"state": "running" if _gen["running"] else ("error" if _gen["error"] else "none"), "error": _gen["error"]}


AI_PROMPT = """You are Stellabor's research assistant. Using only today's summary (JSON) below, give short guidance in English. Do not use tools and do not invent facts or numbers that are not in the summary.
Format (Markdown, at most 5 lines):
- **Three things to do first**: one line each (things a person does: "My to-do list" first, then my timed events, deadlines today or overdue, deadlines this week, decisions waiting).
  "Stellabor jobs" run by themselves, so do not list them as to-dos (mention them under Watch only if one failed).
- **Watch**: one line if events clash, a deadline is long overdue or a job failed (omit if none).

Today's summary:
{data}"""


def ensure_ai(data):
    """Creates today's AI guidance in the background if there is none (not when briefing is off)."""
    if not data["prefs"].get("briefing") or data["ai"]["state"] in ("ready", "running"):
        return
    slim = {"Date": "%s(%s)" % (data["date"], data["weekday"]),
            "My events (Google, Stellabor)": ["%s %s" % (x["time"] or "All day", x["title"]) for xs in data["timeline"].values() for x in xs if x["kind"] != "stellabor"],
            "Stellabor jobs (not for a person to do)": ["%s %s" % (x["time"] or "any time", x["title"]) for xs in data["timeline"].values() for x in xs if x["kind"] == "stellabor"],
            "My to-do list (written by the user; highest priority)": ["%s%s" % (t["title"], " (due %s)" % t["due"] if t.get("due") else "") for t in data.get("todos", []) if not t.get("done")],
            "Due today": [t["title"] for t in data["today_tasks"]], "Overdue (last 30 days)": ["%s %s" % (t["date"], t["title"]) for t in data["overdue"]],
            "Due this week": ["%s %s" % (t["date"], t["title"]) for t in data["week"][:8]],
            "Decisions waiting": [d["title"] for d in data["decisions"]], "Decisions waiting, total": data["decisions_total"],
            "Unread mail": data["mail"]["unread"], "Failed jobs (24 h)": [f["title"] for f in data["failures"]]}

    def run():
        import stellabor_connector
        _gen.update(running=True, error="")
        try:
            text, ev = stellabor_connector._call(AI_PROMPT.format(data=json.dumps(slim, ensure_ascii=False)), [], model="haiku", timeout=180)
            stellabor_sched._log_usage([ev], True)
            tmp = CACHE.with_suffix(".tmp")
            tmp.write_text(json.dumps({"date": data["date"], "note": text.strip()[:1500], "at": datetime.datetime.now(LOCAL).strftime("%H:%M")},
                                      ensure_ascii=False), encoding="utf-8")
            tmp.replace(CACHE)
        except Exception as exc:
            _gen["error"] = str(exc)[:160]
        finally:
            _gen["running"] = False
    _gen["running"] = True
    threading.Thread(target=run, daemon=True, name="briefing-ai").start()
