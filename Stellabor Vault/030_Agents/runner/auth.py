"""Dashboard login: one password (only a PBKDF2-SHA256 hash is stored), session cookies (30 days when remembered) and a local service token.

Files (all in this folder, not in git):
  .stellabor_auth.json        password hash, salt and iterations (the password itself is never stored)
  .stellabor_sessions.json    sessions {sha256(token): {exp, created, remember}}; tokens are not stored
  .stellabor_service_token    token for local scripts (header X-Stellabor-Token); never used by the browser

CLI (run by a person in a terminal):
  py auth.py set-password     set or change the password (input hidden; logs out every session)
  py auth.py logout-all       log out every device
  py auth.py service-token    print the service token (created if missing)
"""
import hashlib, hmac, json, os, pathlib, secrets, threading, time

HERE = pathlib.Path(__file__).resolve().parent
DIR = pathlib.Path(os.environ.get("STELLABOR_AUTH_DIR") or HERE)     # Tests point this at a temporary folder
AUTH_FILE = DIR / ".stellabor_auth.json"
SESS_FILE = DIR / ".stellabor_sessions.json"
SVC_FILE = DIR / ".stellabor_service_token"
COOKIE = "stellabor_sid"
ITER = 310_000                      # OWASP recommendation for PBKDF2-HMAC-SHA256
REMEMBER_SEC = 30 * 24 * 3600
SHORT_SEC = 12 * 3600               # 12 hours when the device is not remembered (browser session cookie)
MIN_LEN = 8
_lock = threading.Lock()
_fails = {}                          # ip -> [failures in a row, unlock time]


class AuthError(Exception):
    pass


def _read(p, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(p, data):
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _hash(pw, salt, it=ITER):
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, it).hex()


def has_password():
    d = _read(AUTH_FILE, {})
    return bool(d.get("hash") and d.get("salt"))


def set_password(pw):
    if not isinstance(pw, str) or len(pw) < MIN_LEN:
        raise AuthError("The password must be at least %d characters" % MIN_LEN)
    if len(pw) > 256:
        raise AuthError("The password is too long")
    salt = secrets.token_bytes(16)
    with _lock:
        _write(AUTH_FILE, {"algo": "pbkdf2_sha256", "iter": ITER, "salt": salt.hex(), "hash": _hash(pw, salt),
                           "set_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        _write(SESS_FILE, {})        # Changing the password logs out every device


def verify_password(pw):
    d = _read(AUTH_FILE, {})
    if not d.get("hash") or not isinstance(pw, str):
        return False
    calc = _hash(pw, bytes.fromhex(d["salt"]), int(d.get("iter", ITER)))
    return hmac.compare_digest(calc, d["hash"])


# ---------- Login attempt limit ----------
def locked_for(ip):
    n, until = _fails.get(ip, [0, 0])
    return max(0, int(until - time.time()))


def _note_fail(ip):
    n, _ = _fails.get(ip, [0, 0])
    n += 1
    wait = 0 if n < 5 else min(15 * 60, 30 * (2 ** (n - 5)))   # From the 5th failure: 30 s, 1 min, ... up to 15 min
    _fails[ip] = [n, time.time() + wait]


def login(pw, ip, remember):
    """Returns (token, seconds until expiry); raises AuthError on failure."""
    w = locked_for(ip)
    if w:
        raise AuthError("Too many attempts. Try again in %d seconds" % w)
    if not has_password():
        raise AuthError("No password has been set yet")
    if not verify_password(pw):
        _note_fail(ip)
        raise AuthError("Wrong password")
    _fails.pop(ip, None)
    return new_session(remember)


def new_session(remember):
    tok = secrets.token_urlsafe(32)
    ttl = REMEMBER_SEC if remember else SHORT_SEC
    with _lock:
        s = _prune(_read(SESS_FILE, {}))
        s[hashlib.sha256(tok.encode()).hexdigest()] = {"exp": time.time() + ttl, "created": time.time(), "remember": bool(remember)}
        _write(SESS_FILE, s)
    return tok, ttl


def _prune(s):
    now = time.time()
    return {k: v for k, v in s.items() if v.get("exp", 0) > now}


def check_session(tok):
    if not tok or len(tok) > 200:
        return False
    v = _read(SESS_FILE, {}).get(hashlib.sha256(tok.encode()).hexdigest())
    return bool(v and v.get("exp", 0) > time.time())


def logout(tok):
    if not tok:
        return
    with _lock:
        s = _read(SESS_FILE, {})
        s.pop(hashlib.sha256(tok.encode()).hexdigest(), None)
        _write(SESS_FILE, _prune(s))


def logout_all():
    with _lock:
        _write(SESS_FILE, {})


# ---------- Local service token ----------
def service_token():
    t = ""
    try:
        t = SVC_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    if len(t) < 32:
        t = secrets.token_urlsafe(32)
        SVC_FILE.write_text(t, encoding="utf-8")
    return t


def check_service(header_val):
    if not header_val:
        return False
    return hmac.compare_digest(header_val.strip(), service_token())


def cookie_from(header):
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE:
            return v
    return ""


def set_cookie(tok, ttl, remember):
    base = "%s=%s; Path=/; HttpOnly; SameSite=Strict" % (COOKIE, tok)
    return base + ("; Max-Age=%d" % ttl if remember else "")


def clear_cookie():
    return "%s=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0" % COOKIE


if __name__ == "__main__":
    import getpass, sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "set-password":
        a = getpass.getpass("New password (%d+ characters): " % MIN_LEN)
        b = getpass.getpass("Once more: ")
        if a != b:
            sys.exit("The two entries differ. Nothing was changed.")
        set_password(a)
        print("Password set. Every device has been logged out.")
    elif cmd == "logout-all":
        logout_all(); print("Every device has been logged out.")
    elif cmd == "service-token":
        print(service_token())
    else:
        print(__doc__)
