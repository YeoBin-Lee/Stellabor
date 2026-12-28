"""Google Calendar and Gmail without Google Cloud: calls the claude.ai connectors through the local claude CLI.

- Uses connectors the user already linked on claude.ai (`claude mcp list` shows them as Connected).
- Reading: only list and search tools are allowed (`--allowedTools`); the JSON result goes to `_google_cache.json`.
- Writing: only events for which the user chose "Also add to Google Calendar", one create/update at a time. No deletes, no invites.
- Cost: one light-model call each for calendar and mail, at the interval in `google_sync_minutes` (default 60).
"""
import datetime, json, os, re, shutil, subprocess, time

CLAUDE = os.environ.get("CLAUDE_BIN", "claude")
CAL = "mcp__claude_ai_Google_Calendar__"
GM = "mcp__claude_ai_Gmail__"
CAL_TOOLS = ["ToolSearch", CAL + "list_calendars", CAL + "list_events", CAL + "search_events"]
MAIL_TOOLS = ["ToolSearch", GM + "search_threads"]
WRITE_TOOLS = ["ToolSearch", CAL + "create_event", CAL + "update_event", CAL + "get_event"]
DENY = ["Bash", "PowerShell", "Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch", CAL + "delete_event", CAL + "respond_to_event",
        GM + "send_message", GM + "reply", GM + "forward", GM + "create_draft", GM + "trash_message", GM + "trash_thread"]


class ConnectorError(Exception):
    pass


def _hidden_kw():
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO(); si.dwFlags |= subprocess.STARTF_USESHOWWINDOW; si.wShowWindow = 0
    return {"creationflags": 0x08000000, "startupinfo": si}


def available():
    return bool(shutil.which(CLAUDE) or os.path.exists(CLAUDE))


def _call(prompt, tools, model="haiku", timeout=600, cwd=None):
    """One claude -p call -> (text, result event). Tools outside the allow-list are refused."""
    if os.environ.get("STELLABOR_NO_CONNECTOR"):              # Tests: never reach a real Google account
        raise ConnectorError("Connector calls are blocked (STELLABOR_NO_CONNECTOR)")
    argv = [CLAUDE, "-p", "--output-format", "json", "--model", model, "--permission-mode", "default", "--disallowedTools", ",".join(DENY)]
    if tools:
        argv += ["--allowedTools", ",".join(tools)]
    if os.name == "nt" and not CLAUDE.lower().endswith(".exe"):
        exe = shutil.which(CLAUDE)
        if exe: argv[0] = exe
    try:
        r = subprocess.run(argv, input=prompt, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
                           cwd=cwd, **_hidden_kw())
    except subprocess.TimeoutExpired:
        raise ConnectorError("Timed out")
    except OSError as e:
        raise ConnectorError("Could not run claude: %s" % e)
    try:
        ev = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        raise ConnectorError((r.stderr or r.stdout or "No response").strip()[:200])
    if ev.get("is_error"):
        raise ConnectorError(str(ev.get("result") or ev.get("subtype") or "Error")[:200])
    return ev.get("result") or "", ev


def _json_block(text):
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        raise ConnectorError("No JSON in the response: " + text[:160])
    return json.loads(m.group(1))


def _norm_events(evs):
    out = []
    for e in evs or []:
        s, t = str(e.get("start_dt") or ""), str(e.get("end_dt") or "")
        if not re.match(r"^\d{4}-\d{2}-\d{2}", s):
            continue
        allday = bool(e.get("all_day")) or len(s) == 10
        sd, st = s[:10], ("" if allday else s[11:16])
        ed = t[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", t) else sd
        et = "" if allday or len(t) < 16 else t[11:16]
        out.append({"id": str(e.get("id", "")), "cal": str(e.get("cal", "")), "title": str(e.get("title") or "(no title)")[:240],
                    "date": sd, "end_date": max(ed, sd), "start": st, "end": et, "all_day": allday,
                    "place": str(e.get("place") or "")[:200], "link": str(e.get("link") or "")})
    return out


CAL_PROMPT = """You are Stellabor's calendar sync tool. Do exactly the following and output a single JSON object (no explanation, no Markdown).
If the tools are not visible, find them with ToolSearch `google calendar list events` (retry up to 4 times). Do not create, change or delete anything.

1. Google Calendar `list_calendars` -> calendars that are not hidden.
2. `list_events` for each calendar: from {tmin} to {tmax} ({tz}), recurring events expanded into single events, cancelled events excluded.

Output format (exact key names):
{{"account": "primary calendar address",
 "calendars": [{{"id": "...", "name": "...", "color": "#rrggbb", "primary": true}}],
 "events": [{{"id": "...", "cal": "calendar id", "title": "...", "start_dt": "YYYY-MM-DDTHH:MM, or YYYY-MM-DD for all-day", "end_dt": "same format (for all-day, the last day included)", "all_day": false, "place": "", "link": "htmlLink"}}],
 "errors": []}}
Use empty strings or lists where there is no value. List anything you could not fetch in errors, one line each."""

MAIL_PROMPT = """You are Stellabor's mail list tool. Output a single JSON object (no explanation, no Markdown).
If the Gmail tools are not visible, find them with ToolSearch `gmail search threads` (retry up to 4 times).
Gmail `search_threads`: query `in:inbox newer_than:{mail_days}d`, at most {mail_max}. Do not read message bodies, and do not send, change or delete anything.
Output format: {{"mail": [{{"id": "thread id", "thread": "thread id", "from": "...", "subject": "...", "date": "YYYY-MM-DD HH:MM ({tz})", "unread": true, "important": false}}], "errors": []}}"""


def _tz():
    import stellabor_sched
    return stellabor_sched.TZ


def _part(prompt, tools, model):
    try:
        text, ev = _call(prompt, tools, model=model)
        return _json_block(text), ev, ""
    except (ConnectorError, ValueError) as e:
        return {}, {}, str(e)


def sync(days_back=7, days_ahead=45, mail_days=3, mail_max=25, model="haiku"):
    """Two claude calls (calendar, then mail) -> the same cache dict as OAuth sync (+ source='claude', usage). Raises if both fail."""
    now = datetime.datetime.now().astimezone()
    tmin = (now - datetime.timedelta(days=days_back)).strftime("%Y-%m-%dT00:00:00%z")
    tmax = (now + datetime.timedelta(days=days_ahead)).strftime("%Y-%m-%dT23:59:59%z")
    t0 = time.time(); out = {}
    jobs = {"cal": (CAL_PROMPT.format(tmin=tmin, tmax=tmax, tz=_tz()), CAL_TOOLS), "mail": (MAIL_PROMPT.format(mail_days=mail_days, mail_max=mail_max, tz=_tz()), MAIL_TOOLS)}
    for k in ("mail", "cal"):         # One after the other: two sessions attaching to connectors at once can miss tools
        out[k] = _part(jobs[k][0], jobs[k][1], model)
    (c, cev, cerr), (m, mev, merr) = out["cal"], out["mail"]
    if cerr and merr:
        raise ConnectorError("Calendar: %s / Mail: %s" % (cerr, merr))
    cals = [{"id": str(x.get("id", "")), "name": str(x.get("name", "")), "color": x.get("color") or "#7c9cff", "primary": bool(x.get("primary"))}
            for x in c.get("calendars") or []]
    mail = [{"id": str(x.get("id", "")), "thread": str(x.get("thread") or x.get("id", "")), "from": str(x.get("from", ""))[:160],
             "subject": str(x.get("subject") or "(no title)")[:240], "date": str(x.get("date", ""))[:16],
             "unread": bool(x.get("unread")), "important": bool(x.get("important")), "starred": False} for x in m.get("mail") or []]
    errors = list(c.get("errors") or []) + list(m.get("errors") or [])
    if cerr: errors.append("Calendar sync failed: " + cerr)
    if merr: errors.append("Mail sync failed: " + merr)
    cost = (cev.get("total_cost_usd") or 0) + (mev.get("total_cost_usd") or 0)
    return {"fetched": now.isoformat(timespec="seconds"), "source": "claude", "account": str(c.get("account", "")),
            "calendars": cals, "events": _norm_events(c.get("events")), "mail": mail, "errors": errors,
            "partial": {"cal": not cerr, "mail": not merr}, "window": [tmin[:10], tmax[:10]],
            "usage": {"cost_usd": round(cost, 4), "turns": (cev.get("num_turns") or 0) + (mev.get("num_turns") or 0),
                      "sec": round(time.time() - t0, 1), "events": [e for e in (cev, mev) if e]}}


PUSH_PROMPT = """You are Stellabor's calendar tool. {verb} the one event below on the primary Google Calendar. If the tool is not visible, find it with ToolSearch `google calendar create event`.
Do not add attendees, send notification emails, or change or delete any other event.
{detail}
Title: {title}
{when}
Place: {place}
Description: {desc}
When finished, output a single JSON object: {{"id": "Google event id"}}"""


def _one_line(s, n):
    """Folds an event field to one line and trims it before it enters a prompt, so line breaks cannot smuggle in instructions."""
    return " ".join(str(s or "").split())[:n]


def push(item, model="haiku"):
    """One Stellabor event -> create on the primary calendar (or update when it has gcal_id). Returns the event id."""
    if item.get("start"):
        end_t = item.get("end") or (datetime.datetime.strptime(item["start"], "%H:%M") + datetime.timedelta(hours=1)).strftime("%H:%M")
        when = "Start: %sT%s:00 (%s)\nEnd: %sT%s:00 (%s)" % (item["date"], item["start"], _tz(), item.get("end_date") or item["date"], end_t, _tz())
    else:
        when = "All day: %s to %s (last day included)" % (item["date"], item.get("end_date") or item["date"])
    gid = item.get("gcal_id")
    text, _ = _call(PUSH_PROMPT.format(verb="Update" if gid else "Create", detail=("Event id to update: %s (update_event)" % gid) if gid else "Use create_event.",
                                       title=_one_line(item["title"], 200), when=when, place=_one_line(item.get("place"), 200),
                                       desc=(_one_line(item.get("note"), 500) + "\n(Stellabor event %s)" % item["id"]).strip()), WRITE_TOOLS, model=model)
    new = str(_json_block(text).get("id") or "")
    if not new:
        raise ConnectorError("No event id came back")
    return new
