"""Local settings: how Stellabor connects to Claude (my Claude login, or my Anthropic API key).

Stored in `.stellabor_settings.json` in this folder (not in git). The API key stays on this PC; screens show only its last 4 characters.
With an API key, the runner sets ANTHROPIC_API_KEY for every claude call it starts (billed to the key's owner).
With a login, the variable is removed and Claude Code uses the login.
"""
import json, os, pathlib, re

HERE = pathlib.Path(__file__).resolve().parent
FILE = HERE / ".stellabor_settings.json"
KEY_RE = re.compile(r"^sk-ant-[A-Za-z0-9_\-]{20,}$")
_env_was_set_by_us = [False]


class SettingsError(Exception):
    pass


def load():
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    d.setdefault("claude_auth", "login")
    return d


def public():
    d = load()
    k = d.get("api_key", "")
    return {"claude_auth": d["claude_auth"], "api_key_set": bool(k), "api_key_tail": k[-4:] if k else ""}


def save(claude_auth, api_key=None):
    if claude_auth not in ("login", "api_key"):
        raise SettingsError("Connection must be login or api_key")
    d = load()
    if claude_auth == "api_key":
        if api_key:
            api_key = api_key.strip()
            if not KEY_RE.match(api_key):
                raise SettingsError("This is not an Anthropic API key (sk-ant-...)")
            d["api_key"] = api_key
        if not d.get("api_key"):
            raise SettingsError("Please enter an API key")
    d["claude_auth"] = claude_auth
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, FILE)
    apply_env()
    return public()


def apply_env():
    d = load()
    if d["claude_auth"] == "api_key" and d.get("api_key"):
        os.environ["ANTHROPIC_API_KEY"] = d["api_key"]
        _env_was_set_by_us[0] = True
    elif _env_was_set_by_us[0] or d["claude_auth"] == "login" and FILE.exists():
        os.environ.pop("ANTHROPIC_API_KEY", None)
        _env_was_set_by_us[0] = False


PREFS = {"google_sync": False, "google_sync_minutes": 60, "keep_awake": False, "briefing": False}   # Everything starts switched off


def prefs():
    """Assistant settings: Google sync and its interval (min), keep awake, daily briefing."""
    d = load(); out = dict(PREFS)
    for k, v in PREFS.items():
        if k in d and isinstance(d[k], type(v)): out[k] = d[k]
    out["google_sync_minutes"] = max(15, min(720, int(out["google_sync_minutes"])))
    return out


def save_prefs(**kw):
    d = load()
    for k, v in kw.items():
        if k not in PREFS: raise SettingsError("Unknown setting: %s" % k)
        if isinstance(PREFS[k], bool): v = bool(v)
        else:
            try: v = max(15, min(720, int(v)))
            except (TypeError, ValueError): raise SettingsError("The interval must be a number of minutes")
        d[k] = v
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, FILE)
    return prefs()


def using_api_key():
    return load()["claude_auth"] == "api_key" and bool(os.environ.get("ANTHROPIC_API_KEY"))


def job_key():
    """Key for jobs billed to the API (`"billing": "api"`), whatever the overall connection method is."""
    return load().get("api_key", "")


def save_key_only(api_key):
    """Saves only the key and leaves the connection method as is."""
    api_key = (api_key or "").strip()
    if not KEY_RE.match(api_key):
        raise SettingsError("This is not an Anthropic API key (sk-ant-...)")
    d = load(); d["api_key"] = api_key
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, FILE)
    return public()


if __name__ == "__main__":      # py stellabor_settings.py set-key: paste the key and press Enter (getpass keeps it off the screen and history)
    import getpass, sys
    if sys.argv[1:] == ["set-key"]:
        try:
            print("Saved: ends in ...%s · connection method (%s) unchanged" % (save_key_only(getpass.getpass("Anthropic API key: "))["api_key_tail"], load()["claude_auth"]))
        except SettingsError as e:
            print("Failed:", e); sys.exit(1)
    elif sys.argv[1:] == ["status"]:
        p = public(); print("connection %s · key %s" % (p["claude_auth"], ("saved ..." + p["api_key_tail"]) if p["api_key_set"] else "none"))
    else:
        print("usage: py stellabor_settings.py set-key | status"); sys.exit(2)
