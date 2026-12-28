"""Stellabor schedule: my events (saved in the vault), Google Calendar (read, and add my events), Gmail inbox (metadata only) and dated tasks in the vault.

Files
  060_Schedule/_stellabor_events.json          events entered in Stellabor
  060_Schedule/_calendar_map.md            items sent to Google and their event ids (prevents duplicates)
  030_Agents/runner/.google_client.json    Google OAuth client downloaded by the user (not in git)
  030_Agents/runner/.google_token.json     token received after consent (not in git)
  030_Agents/runner/_google_cache.json     cached calendar and mail lists (personal data, not in git)

Two ways to connect
  claude  (default) no Google Cloud: calls the connectors linked on claude.ai through the local claude CLI
          (stellabor_connector.py) at the interval in Settings, paused 23:00-07:00.
  oauth   when .google_token.json exists, uses it every 10 minutes.

Safety: never deletes Google events, never invites attendees or sends mail (sendUpdates=none), and reads Gmail with the
gmail.metadata scope only (sender, subject, date, labels; never the body).
"""
import datetime, json, os, pathlib, re, secrets, threading, time
import stellabor_settings

HERE = pathlib.Path(__file__).resolve().parent
VAULT = HERE.parents[1]
STORE = VAULT / "060_Schedule" / "_stellabor_events.json"
MAPPING = VAULT / "060_Schedule" / "_calendar_map.md"
CLIENT = HERE / ".google_client.json"
TOKEN = HERE / ".google_token.json"
CACHE = HERE / "_google_cache.json"
SCOPES = ["https://www.googleapis.com/auth/calendar.events",
          "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
          "https://www.googleapis.com/auth/gmail.metadata"]
def _local_tz():
    """(name, tzinfo) of this PC; STELLABOR_TZ (e.g. Europe/London) overrides it."""
    import zoneinfo
    name = os.environ.get("STELLABOR_TZ", "")
    if not name:
        try:
            import tzlocal
            name = tzlocal.get_localzone_name() or ""
        except Exception:  # noqa: BLE001
            name = ""
    try:
        return name, zoneinfo.ZoneInfo(name)
    except Exception:  # noqa: BLE001
        return "UTC", datetime.timezone.utc


TZ, LOCAL = _local_tz()
_lock = threading.Lock()
_state = {"connecting": False, "last_error": "", "syncing": False}


class SchedError(Exception):
    pass


# ───────── My events (vault) ─────────
def _load_store():
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except Exception:
        return {"_about": "Events entered in the Stellabor Schedule tab. Managed by the dashboard; you may edit it, but keep it valid JSON.", "items": []}


def _save_store(d):
    STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, STORE)


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _is_date(v):
    try: datetime.date.fromisoformat(v)
    except ValueError: return False
    return bool(DATE_RE.match(v))


def _clean(item):
    t = str(item.get("title", "")).strip()
    if not t or len(t) > 200:
        raise SchedError("Title must be 1-200 characters")
    d = str(item.get("date", ""))
    if not _is_date(d):
        raise SchedError("Enter a real date (YYYY-MM-DD)")
    end_date = str(item.get("end_date") or d)
    if not _is_date(end_date) or end_date < d:
        raise SchedError("End date is before the start")
    start, end = item.get("start") or "", item.get("end") or ""
    if start and not TIME_RE.match(start):
        raise SchedError("Start time must be HH:MM")
    if end and not TIME_RE.match(end):
        raise SchedError("End time must be HH:MM")
    if start and end and end_date == d and end <= start:
        raise SchedError("End time is before the start")
    return {"title": t, "date": d, "end_date": end_date, "start": start, "end": end,
            "place": str(item.get("place", ""))[:200], "note": str(item.get("note", ""))[:4000],
            "project": str(item.get("project", ""))[:80], "push": bool(item.get("push"))}


def save_item(item):
    """New event (no id) or an edit. push=True also sends it to Google Calendar when connected."""
    c = _clean(item)
    with _lock:
        d = _load_store(); items = d.setdefault("items", [])
        now = datetime.datetime.now(LOCAL).isoformat(timespec="seconds")
        cur = next((x for x in items if x.get("id") == item.get("id")), None) if item.get("id") else None
        if cur is None:
            cur = {"id": "s" + secrets.token_hex(5), "created": now, "gcal_id": ""}
            items.append(cur)
        cur.update(c); cur["updated"] = now
        _save_store(d)
        res = dict(cur)
    if c["push"]:
        try:
            gid = push_to_google(res)
            if gid and gid != res.get("gcal_id"):
                with _lock:
                    d = _load_store()
                    for x in d["items"]:
                        if x["id"] == res["id"]:
                            x["gcal_id"] = gid; res["gcal_id"] = gid
                    _save_store(d)
            res["push_result"] = "ok"
        except Exception as exc:
            res["push_result"] = "Could not send to Google: %s" % str(exc)[:160]
    return res


def delete_item(item_id):
    """Deletes only the vault event. An event already on Google is kept, and the caller is told so."""
    with _lock:
        d = _load_store(); items = d.get("items", [])
        x = next((i for i in items if i.get("id") == item_id), None)
        if not x:
            raise SchedError("No such event")
        items.remove(x); _save_store(d)
    return {"ok": True, "google_left": bool(x.get("gcal_id"))}


def list_items():
    return _load_store().get("items", [])


# ───────── To-dos (no date needed): shown in the Schedule tab and the Today briefing ─────────
def _clean_todo(t):
    title = str(t.get("title", "")).strip()
    if not title or len(title) > 200:
        raise SchedError("A to-do must be 1-200 characters")
    due = str(t.get("due") or "")
    if due and not _is_date(due):
        raise SchedError("Due date must be YYYY-MM-DD")
    return {"title": title, "due": due, "project": str(t.get("project") or "")[:80], "note": str(t.get("note") or "")[:2000]}


def save_todo(t):
    """New to-do (no id) or an edit."""
    c = _clean_todo(t)
    with _lock:
        d = _load_store(); todos = d.setdefault("todos", [])
        now = datetime.datetime.now(LOCAL).isoformat(timespec="seconds")
        cur = next((x for x in todos if x.get("id") == t.get("id")), None) if t.get("id") else None
        if cur is None:
            cur = {"id": "t" + secrets.token_hex(5), "created": now, "done": False, "done_at": ""}
            todos.append(cur)
        cur.update(c); cur["updated"] = now
        _save_store(d)
        return dict(cur)


def set_todo_done(todo_id, done=True):
    with _lock:
        d = _load_store()
        x = next((i for i in d.get("todos", []) if i.get("id") == todo_id), None)
        if not x:
            raise SchedError("No such to-do")
        x["done"] = bool(done); x["done_at"] = datetime.datetime.now(LOCAL).isoformat(timespec="seconds") if done else ""
        _save_store(d)
        return dict(x)


def delete_todo(todo_id):
    with _lock:
        d = _load_store(); todos = d.get("todos", [])
        x = next((i for i in todos if i.get("id") == todo_id), None)
        if not x:
            raise SchedError("No such to-do")
        todos.remove(x); _save_store(d)
    return {"ok": True}


def list_todos(done_days=2):
    """Open to-dos (dated ones first, then in order added) plus those finished in the last done_days days."""
    since = (datetime.datetime.now(LOCAL) - datetime.timedelta(days=done_days)).isoformat()
    todos = _load_store().get("todos", [])
    open_ = sorted([t for t in todos if not t.get("done")], key=lambda t: (t.get("due") or "9999", t.get("created", "")))
    done = sorted([t for t in todos if t.get("done") and t.get("done_at", "") >= since], key=lambda t: t.get("done_at", ""), reverse=True)
    return open_ + done


# ───────── Dated tasks in the vault ─────────
TASK_RE = re.compile(r"^\s*-\s\[ \]\s(.+?)📅\s?(\d{4}-\d{2}-\d{2})")
SCAN = ("000_Home", "010_Research", "015_Projects", "025_Regulatory", "060_Schedule")
SKIP = ("_old", "090_Archive", "data", "originals", "_superseded", "node_modules", ".obsidian", "references", "models", "code", "_collab")
_tcache = {"t": 0, "v": []}


def vault_tasks(ttl=300):
    if time.time() - _tcache["t"] < ttl:
        return _tcache["v"]
    out = []
    for top in SCAN:
        base = VAULT / top
        if not base.exists():
            continue
        for dp, dns, fns in os.walk(base):
            dns[:] = [x for x in dns if x not in SKIP and not x.startswith(".")]
            for fn in fns:
                if not fn.endswith(".md"):
                    continue
                p = pathlib.Path(dp) / fn
                try:
                    if p.stat().st_size > 400_000:
                        continue
                    for line in p.read_text(encoding="utf-8").splitlines():
                        m = TASK_RE.match(line)
                        if not m:
                            continue
                        title = re.sub(r"\[\[([^\]|]+\|)?([^\]]+)\]\]", r"\2", m.group(1))
                        title = re.sub(r"#\S+|[*_`]|🔺|⏫|🔼|🔽", "", title).strip(" —-·")
                        out.append({"title": title[:140], "date": m.group(2), "file": str(p.relative_to(VAULT)).replace("\\", "/")})
                except Exception:
                    continue
    out.sort(key=lambda x: x["date"])
    _tcache.update(t=time.time(), v=out)
    return out


# ───────── Google ─────────
def _creds():
    if not TOKEN.exists():
        return None
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    c = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if c and c.expired and c.refresh_token:
        c.refresh(Request())
        TOKEN.write_text(c.to_json(), encoding="utf-8")
    return c if c and c.valid else None


def mode():
    return "oauth" if TOKEN.exists() else "claude"


def status():
    cache = _read_cache(); m = mode(); pr = stellabor_settings.prefs()
    connected = TOKEN.exists() if m == "oauth" else cache.get("source") == "claude"
    return {"mode": m, "client": CLIENT.exists() or m == "claude", "connected": connected, "connecting": _state["connecting"],
            "syncing": _state["syncing"], "last_error": _state["last_error"], "auto": pr["google_sync"],
            "interval": 10 if m == "oauth" else pr["google_sync_minutes"], "warnings": cache.get("errors", [])[:5],
            "cost_usd": (cache.get("usage") or {}).get("cost_usd"),
            "fetched": cache.get("fetched"), "account": cache.get("account", ""),
            "calendars": len(cache.get("calendars", [])), "events": len(cache.get("events", [])), "mail": len(cache.get("mail", []))}


def connect():
    """Opens the Google consent screen in the browser (the user consents). Runs in a background thread."""
    if not CLIENT.exists():
        raise SchedError("OAuth client file missing. Add .google_client.json as described in the guide")
    if _state["connecting"]:
        return

    def run():
        _state.update(connecting=True, last_error="")
        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT), SCOPES)
            c = flow.run_local_server(host="localhost", port=0, open_browser=True, prompt="consent",
                                      authorization_prompt_message="", timeout_seconds=600,
                                      success_message="Stellabor is connected to Google. You can close this window.")
            TOKEN.write_text(c.to_json(), encoding="utf-8")
            sync()
        except Exception as exc:
            _state["last_error"] = "Could not connect: %s" % str(exc)[:200]
        finally:
            _state["connecting"] = False
    threading.Thread(target=run, daemon=True, name="google-connect").start()


def disconnect():
    """Deletes only the token on this PC (revoke account access at myaccount.google.com/permissions)."""
    for f in (TOKEN, CACHE):
        try:
            f.unlink()
        except FileNotFoundError:
            pass
    return {"ok": True}


def _read_cache():
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _dt(x):
    """Google start/end -> ('YYYY-MM-DD', 'HH:MM' or '', all-day?)"""
    if "date" in x:
        return x["date"], "", True
    t = datetime.datetime.fromisoformat(x["dateTime"].replace("Z", "+00:00")).astimezone(LOCAL)
    return t.strftime("%Y-%m-%d"), t.strftime("%H:%M"), False


def _write_cache(data):
    tmp = CACHE.with_suffix(".tmp"); tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8"); os.replace(tmp, CACHE)


def _log_usage(evs, ok):
    """One connector call = one line in _usage.jsonl (same format as the runner, job=google-sync)."""
    try:
        with open(HERE / "_usage.jsonl", "a", encoding="utf-8", newline="\n") as f:
            for ev in evs:
                u = ev.get("usage") or {}
                f.write(json.dumps({"ts": datetime.datetime.now().isoformat(timespec="seconds"), "job": "google-sync", "agent": "Schedule Assistant",
                                    "project": "Common", "model": "haiku", "models": sorted((ev.get("modelUsage") or {}).keys()), "ok": ok, "kind": "",
                                    "in": u.get("input_tokens", 0), "out": u.get("output_tokens", 0),
                                    "cache_read": u.get("cache_read_input_tokens", 0), "cache_write": u.get("cache_creation_input_tokens", 0),
                                    "cost_usd": ev.get("total_cost_usd", 0), "turns": ev.get("num_turns", 0), "ms": ev.get("duration_ms", 0)},
                                   ensure_ascii=False) + "\n")
    except Exception:
        pass


def _sync_claude():
    import stellabor_connector
    if _state["syncing"]:
        return status()
    _state["syncing"] = True
    try:
        data = stellabor_connector.sync()
        evs = data["usage"].pop("events", [])
        _log_usage(evs, True)
        old = _read_cache()
        if not data["partial"]["cal"]:            # If only one side fails, keep the previous values
            data.update(calendars=old.get("calendars", []), events=old.get("events", []), account=old.get("account", ""))
        if not data["partial"]["mail"]:
            data["mail"] = old.get("mail", [])
        _write_cache(data)
        _state["last_error"] = ""
        return status()
    except Exception as exc:
        _state["last_error"] = "Sync failed: %s" % str(exc)[:200]
        raise SchedError(_state["last_error"])
    finally:
        _state["syncing"] = False


def sync_async():
    """Sync now: the claude route takes 1-3 minutes, so it runs in the background and returns the state at once."""
    if mode() == "oauth":
        return sync()
    if not _state["syncing"]:
        threading.Thread(target=lambda: _quiet(_sync_claude), daemon=True, name="google-sync-now").start()
        time.sleep(0.2)
    return dict(status(), syncing=True)


def _quiet(fn):
    try:
        fn()
    except Exception:
        pass


def sync():
    if mode() == "claude":
        return _sync_claude()
    c = _creds()
    if not c:
        raise SchedError("Google is not connected")
    if _state["syncing"]:
        return status()
    _state["syncing"] = True
    try:
        from googleapiclient.discovery import build
        cal = build("calendar", "v3", credentials=c, cache_discovery=False)
        cals = cal.calendarList().list(maxResults=100).execute().get("items", [])
        now = datetime.datetime.now(LOCAL)
        tmin = (now - datetime.timedelta(days=30)).isoformat(); tmax = (now + datetime.timedelta(days=120)).isoformat()
        events, calinfo = [], []
        for cl in cals:
            if cl.get("selected") is False or cl.get("hidden"):
                continue
            calinfo.append({"id": cl["id"], "name": cl.get("summaryOverride") or cl.get("summary", ""), "color": cl.get("backgroundColor", "#7c9cff"),
                            "primary": bool(cl.get("primary"))})
            tok = None
            for _ in range(10):
                r = cal.events().list(calendarId=cl["id"], timeMin=tmin, timeMax=tmax, singleEvents=True, orderBy="startTime",
                                      maxResults=500, pageToken=tok).execute()
                for e in r.get("items", []):
                    if e.get("status") == "cancelled":
                        continue
                    sd, st, allday = _dt(e["start"]); ed, et, _ = _dt(e.get("end", e["start"]))
                    if allday:           # end.date of an all-day Google event is the next day (exclusive), so show one day less
                        ed = (datetime.date.fromisoformat(ed) - datetime.timedelta(days=1)).isoformat()
                    events.append({"id": e["id"], "cal": cl["id"], "title": e.get("summary", "(no title)"), "date": sd, "end_date": ed,
                                   "start": st, "end": et, "all_day": allday, "place": e.get("location", ""), "link": e.get("htmlLink", "")})
                tok = r.get("nextPageToken")
                if not tok:
                    break
        # Gmail inbox with the gmail.metadata scope: no search query, list by label only
        gm = build("gmail", "v1", credentials=c, cache_discovery=False)
        prof = gm.users().getProfile(userId="me").execute()
        ids = gm.users().messages().list(userId="me", labelIds=["INBOX"], maxResults=40).execute().get("messages", [])
        mail = []
        for m in ids:
            g = gm.users().messages().get(userId="me", id=m["id"], format="metadata", metadataHeaders=["From", "Subject", "Date"]).execute()
            h = {x["name"].lower(): x["value"] for x in g.get("payload", {}).get("headers", [])}
            labels = g.get("labelIds", [])
            ts = int(g.get("internalDate", "0")) / 1000
            mail.append({"id": m["id"], "thread": g.get("threadId", m["id"]), "from": h.get("from", "")[:160], "subject": h.get("subject", "(no title)")[:240],
                         "date": datetime.datetime.fromtimestamp(ts, LOCAL).strftime("%Y-%m-%d %H:%M") if ts else "",
                         "unread": "UNREAD" in labels, "important": "IMPORTANT" in labels, "starred": "STARRED" in labels})
        data = {"fetched": now.isoformat(timespec="seconds"), "account": prof.get("emailAddress", ""), "unread_total": prof.get("messagesTotal"),
                "calendars": calinfo, "events": events, "mail": mail}
        _write_cache(data)
        _state["last_error"] = ""
        return status()
    except Exception as exc:
        _state["last_error"] = "Sync failed: %s" % str(exc)[:200]
        raise
    finally:
        _state["syncing"] = False


def push_to_google(item):
    """Creates (no gcal_id) or updates one of my events on the primary calendar. No attendees, no emails, no deletes."""
    if mode() == "claude":
        if _read_cache().get("source") != "claude":       # Do not write until a connector sync has succeeded once
            raise SchedError("Google is not connected. Sync from the Schedule tab first")
        import stellabor_connector
        gid = stellabor_connector.push(item)
        if not item.get("gcal_id"):
            _append_mapping(item, gid)
        return gid
    c = _creds()
    if not c:
        raise SchedError("Google is not connected")
    from googleapiclient.discovery import build
    cal = build("calendar", "v3", credentials=c, cache_discovery=False)
    if item.get("start"):
        end_t = item.get("end") or (datetime.datetime.strptime(item["start"], "%H:%M") + datetime.timedelta(hours=1)).strftime("%H:%M")
        start = {"dateTime": "%sT%s:00" % (item["date"], item["start"]), "timeZone": TZ}
        end = {"dateTime": "%sT%s:00" % (item.get("end_date") or item["date"], end_t), "timeZone": TZ}
    else:
        start = {"date": item["date"]}
        end = {"date": (datetime.date.fromisoformat(item.get("end_date") or item["date"]) + datetime.timedelta(days=1)).isoformat()}
    body = {"summary": item["title"], "location": item.get("place", ""), "start": start, "end": end,
            "description": (item.get("note", "") + "\n\n(Stellabor event %s)" % item["id"]).strip(),
            "extendedProperties": {"private": {"stellabor_id": item["id"]}}}
    if item.get("gcal_id"):
        e = cal.events().patch(calendarId="primary", eventId=item["gcal_id"], body=body, sendUpdates="none").execute()
    else:
        e = cal.events().insert(calendarId="primary", body=body, sendUpdates="none").execute()
        _append_mapping(item, e["id"])
    return e["id"]


def _append_mapping(item, gid):
    """Adds one row to 060_Schedule/_calendar_map.md (prevents duplicates)."""
    try:
        s = MAPPING.read_text(encoding="utf-8")
        row = "| %s (%s) | Stellabor event | %s | primary | %s |" % (item["title"].replace("|", "/"), item["date"][5:].replace("-", "/"), gid,
                                                             datetime.date.today().isoformat())
        MAPPING.write_text(s.rstrip("\n") + "\n" + row + "\n", encoding="utf-8")
    except Exception:
        pass


def overview(dfrom=None, dto=None):
    """Everything for the Schedule tab: my events, Google events, vault tasks, mail, connection state."""
    cache = _read_cache()
    ev = cache.get("events", [])
    if dfrom and dto:
        ev = [e for e in ev if e["end_date"] >= dfrom and e["date"] <= dto]
    return {"items": list_items(), "todos": list_todos(), "google": {"events": ev, "calendars": cache.get("calendars", []), "fetched": cache.get("fetched"),
                                              "account": cache.get("account", "")},
            "tasks": vault_tasks(), "mail": cache.get("mail", []), "status": status()}


def sync_due(now=None, cache=None, prefs=None, oauth=None):
    """Is it time to sync? oauth = every 10 minutes; claude = at the set interval, not when switched off, not 23:00-07:00."""
    now = now or datetime.datetime.now(LOCAL); cache = _read_cache() if cache is None else cache
    pr = prefs or stellabor_settings.prefs(); oauth = TOKEN.exists() if oauth is None else oauth
    if oauth:
        every = 10
    else:
        if not pr["google_sync"] or not (7 <= now.hour < 23):
            return False
        every = pr["google_sync_minutes"]
    try:
        last = datetime.datetime.fromisoformat(cache["fetched"])
    except Exception:
        return True
    return (now - last).total_seconds() >= every * 60 - 30


def background(tick=60):
    """Checks once a minute after the server starts; the claude route syncs only when the last sync is older than the interval."""
    def loop():
        time.sleep(30)
        while True:
            if not _state["syncing"] and sync_due():
                _quiet(sync)
            time.sleep(tick)
    threading.Thread(target=loop, daemon=True, name="google-sync").start()
