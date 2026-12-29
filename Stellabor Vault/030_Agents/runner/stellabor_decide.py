"""Decisions: what agents hand over to a person, and the person's answers.

The runner collects the 'Decision needed' section of a finished job or study cycle into `000_Home/queue.md`, one line per item:
    - [ ] [2026-12-28] (Sleep study) Choose the regression model · [[010_Research/Sleep study/notes/261228_auto.md]]
Lines you add yourself (`- [ ] text`) appear on the Decisions screen too.
An answer ticks the line. For a study it is also written to `decisions.md` in the study folder, which the team reads in its next cycle.
"""
import datetime, hashlib, pathlib, re, threading

VAULT = pathlib.Path(__file__).resolve().parents[2]
QUEUE = "000_Home/queue.md"
ANSWERS = "decisions.md"
MAX_PER_RUN = 8
_lock = threading.Lock()
HEAD = re.compile(r"^\s*(?:#{1,6}\s*|\*\*|[-*]\s+\*\*)?\s*(?:\d+[.)]\s*)?decisions?\s+needed\s*(?:\*\*)?\s*[:：]?\s*(?:\*\*)?\s*(.*)$", re.I)
INLINE = re.compile(r"\*\*\s*decisions?\s+needed\s*:?\s*\*\*\s*:?\s*(.+)$", re.I)
BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ x]\]\s*)?(.+)$")
NOTHING = re.compile(r"^\W*(?:none|nothing|no decisions?|n/?a|not applicable)\b", re.I)
LINE = re.compile(r"^- \[ \]\s+(?:\[(\d{4}-\d{2}-\d{2})\]\s*)?(?:\(([^)]{1,80})\)\s*)?(.+?)(?:\s+·\s+\[\[([^\]]+)\]\])?\s*$")


class DecideError(Exception):
    pass


def _one(s, n=900):
    s = re.sub(r"\s+", " ", re.sub(r"\*\*|__|`", "", s or "")).strip(" -–—·:")
    if len(s) <= n:
        return s
    cut = s[:n]
    stop = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("; "))      # cut at a sentence end, so the question stays readable
    return (cut[:stop + 1] if stop > n * .5 else cut.rstrip() + "…").rstrip()


def extract(text):
    """Decision items in an agent's report. An empty section or 'none' gives nothing."""
    out, inside = [], False
    for line in (text or "").splitlines():
        h = HEAD.match(line)
        if h:
            inside = True
            rest = h.group(1)
            if _one(rest) and not NOTHING.match(rest):
                out.append(_one(rest)); inside = False
            elif _one(rest):
                inside = False
            continue
        m = INLINE.search(line)
        if m:
            if not NOTHING.match(m.group(1)): out.append(_one(m.group(1)))
            continue
        if not inside:
            continue
        if re.match(r"^\s*(#{1,6}\s|---\s*$|\*\*[^*]+\*\*\s*:?\s*$)", line):
            inside = False; continue
        b = BULLET.match(line)
        if b and not re.match(r"^\s{2,}", line):          # indented bullets are details of the item above
            if not NOTHING.match(b.group(1)): out.append(_one(b.group(1)))
        elif line.strip() and not b and not out and not NOTHING.match(line):
            out.append(_one(line)); inside = False          # one plain sentence instead of a list
    seen, uniq = set(), []
    for x in out:
        if x and x.lower() not in seen:
            seen.add(x.lower()); uniq.append(x)
    return uniq[:MAX_PER_RUN]


def _read():
    try:
        return (VAULT / QUEUE).read_text(encoding="utf-8")
    except OSError:
        return "# Queue\n\nItems that agents hand over to a person (decisions, missing information) are listed here.\n"


def _write(text):
    p = VAULT / QUEUE; p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text.rstrip() + "\n", encoding="utf-8", newline="\n")


def items():
    """Open items, oldest first. The id comes from the text, so it stays valid when lines move."""
    out = []
    for i, line in enumerate(_read().splitlines()):
        m = LINE.match(line.rstrip())
        if m:
            out.append({"id": hashlib.sha1(line.strip().encode("utf-8")).hexdigest()[:12], "line": i + 1, "file": QUEUE, "date": m.group(1),
                        "project": m.group(2) or "", "title": m.group(3).strip(), "source": m.group(4) or ""})
    return out


def collect(text, project, source=""):
    """Adds the decisions found in a report to the queue. Items still open for the same project are not added twice. -> number added"""
    found = extract(text)
    if not found:
        return 0
    with _lock:
        have = {(d["project"], d["title"].lower()) for d in items()}
        new = [t for t in found if (project, t.lower()) not in have]
        if new:
            day = datetime.date.today().isoformat(); tail = " · [[%s]]" % source if source else ""
            _write(_read().rstrip() + "\n" + "\n".join("- [ ] [%s] (%s) %s%s" % (day, project, t, tail) for t in new))
        return len(new)


def answer(item_id, text, folder=""):
    """Ticks an item. text is the decision (may be empty: just done). folder: the study folder that receives decisions.md."""
    text = _one(text if isinstance(text, str) else "", 1000)
    with _lock:
        d = next((x for x in items() if x["id"] == item_id), None)
        if d is None:
            raise DecideError("This item is no longer open")
        day = datetime.date.today().isoformat(); lines = _read().splitlines()
        lines[d["line"] - 1] = lines[d["line"] - 1].rstrip().replace("- [ ]", "- [x]", 1) + " ✅ %s%s" % (day, (": " + text) if text else "")
        _write("\n".join(lines))
        saved = ""
        if text and folder and (VAULT / folder).is_dir():
            p = VAULT / folder / ANSWERS
            old = p.read_text(encoding="utf-8") if p.exists() else "# Decisions\n\nAnswers given by the user. The team follows them.\n"
            p.write_text(old.rstrip() + "\n- %s · %s → **%s**\n" % (day, d["title"], text), encoding="utf-8", newline="\n")
            saved = folder.rstrip("/") + "/" + ANSWERS
        return {"ok": True, "id": item_id, "saved": saved}
