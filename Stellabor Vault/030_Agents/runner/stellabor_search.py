"""Full-text search of the vault with a local SQLite FTS5 (trigram) index. Nothing leaves the PC.

- Index: .md files in the vault (up to 400 KB). Heavy and archive folders are skipped; only changed files are re-read.
- Search: FTS5 for 3+ characters, LIKE on title and text for 1-2 characters.
- Stored in `_search.db` (not in git; rebuilt if deleted).
"""
import os, pathlib, re, sqlite3, threading, time

HERE = pathlib.Path(__file__).resolve().parent
VAULT = HERE.parents[1]
DB = HERE / "_search.db"
SKIP = {".git", ".obsidian", ".trash", "node_modules", "__pycache__", "_old", "_superseded", "data", "originals", "outputs"}
MAX = 400_000
_lock = threading.Lock()
_state = {"t": 0.0, "n": 0, "running": False, "error": ""}


def _conn(path=None):
    c = sqlite3.connect(str(path or DB), timeout=30, check_same_thread=False)
    c.execute("CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL)")
    c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(path UNINDEXED, title, body, tokenize='trigram')")
    return c


def _title(rel, text):
    m = re.search(r"^#\s+(.+)$", text, re.M)
    return (m.group(1).strip() if m else pathlib.PurePosixPath(rel).stem)[:200]


def _strip_fm(text):
    return re.sub(r"\A---\n.*?\n---\n", "", text, count=1, flags=re.S)


def walk(vault=None):
    vault = pathlib.Path(vault or VAULT)
    for dp, dns, fns in os.walk(vault):
        dns[:] = [d for d in dns if d not in SKIP and not d.startswith(".")]
        for fn in fns:
            if fn.endswith(".md"):
                p = pathlib.Path(dp) / fn
                yield p.relative_to(vault).as_posix(), p


def refresh(vault=None, db=None):
    """Re-indexes changed files -> (added or updated, deleted)."""
    vault = pathlib.Path(vault or VAULT)
    with _lock:
        c = _conn(db); up = rm = 0
        try:
            known = dict(c.execute("SELECT path, mtime FROM files"))
            seen = set()
            for rel, p in walk(vault):
                try:
                    st = p.stat()
                except OSError:
                    continue
                if st.st_size > MAX:
                    continue
                seen.add(rel)
                if known.get(rel) == st.st_mtime:
                    continue
                try:
                    text = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                c.execute("DELETE FROM docs WHERE path=?", (rel,))
                c.execute("INSERT INTO docs(path, title, body) VALUES(?,?,?)", (rel, _title(rel, text), _strip_fm(text)))
                c.execute("INSERT OR REPLACE INTO files(path, mtime) VALUES(?,?)", (rel, st.st_mtime))
                up += 1
            for rel in set(known) - seen:
                c.execute("DELETE FROM docs WHERE path=?", (rel,)); c.execute("DELETE FROM files WHERE path=?", (rel,)); rm += 1
            c.commit()
            _state.update(t=time.time(), n=len(seen), error="")
        finally:
            c.close()
    return up, rm


def _fts_query(q):
    """User input -> FTS5 query (each word quoted, all required)."""
    words = [w for w in re.split(r"\s+", q.strip()) if w]
    return " AND ".join('"%s"' % w.replace('"', '""') for w in words)


def search(q, limit=20, db=None):
    q = (q or "").strip()[:200]
    if not q:
        return []
    c = _conn(db)
    try:
        words = [w for w in q.split() if w]
        if all(len(w) >= 3 for w in words):
            rows = c.execute("SELECT path, title, snippet(docs, 2, '⟦', '⟧', ' … ', 16), bm25(docs, 0, 4.0, 1.0) FROM docs "
                             "WHERE docs MATCH ? ORDER BY bm25(docs, 0, 4.0, 1.0) LIMIT ?", (_fts_query(q), limit)).fetchall()
        else:                       # trigram cannot find fewer than 3 characters -> LIKE (title matches first)
            cond = " AND ".join("(title LIKE ? OR body LIKE ?)" for _ in words)
            args = [x for w in words for x in ("%" + w + "%", "%" + w + "%")]
            rows = c.execute("SELECT path, title, substr(body, 1, 0), (CASE WHEN title LIKE ? THEN 0 ELSE 1 END) FROM docs WHERE " + cond +
                             " ORDER BY 4 LIMIT ?", ["%" + words[0] + "%"] + args + [limit]).fetchall()
            rows = [(p, t, _snip(c, p, words[0]), r) for p, t, _, r in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        c.close()
    return [{"path": p, "title": t, "snippet": re.sub(r"\s+", " ", s or "")[:260], "folder": p.split("/")[0]} for p, t, s, _ in rows]


def _snip(c, path, w):
    body = (c.execute("SELECT body FROM docs WHERE path=?", (path,)).fetchone() or [""])[0]
    i = body.find(w)
    if i < 0:
        return body[:120]
    return ("… " if i > 60 else "") + body[max(0, i - 60):i] + "⟦" + w + "⟧" + body[i + len(w):i + len(w) + 80]


def status():
    return {"files": _state["n"], "indexed_at": _state["t"], "running": _state["running"], "error": _state["error"]}


def background(every=600):
    def loop():
        time.sleep(15)
        while True:
            _state["running"] = True
            try:
                refresh()
            except Exception as exc:
                _state["error"] = str(exc)[:160]
            finally:
                _state["running"] = False
            time.sleep(every)
    threading.Thread(target=loop, daemon=True, name="vault-search").start()
