"""Evidence check before the lead's synthesis: compares members' claims about files, line counts, runs and verified marks with the actual vault (no model calls).

A member may report "done" although the line count is wrong or no result file exists, or mark `verified=True` without
checking the source. A script therefore builds a table for the lead before the synthesis, and afterwards checks whether
the lead still marked those items as done.

Checks
1. Do the mentioned files exist (`backtick paths` and [[wikilinks]])?
2. Do "N lines" claims match the real line count?
3. Did code changed in this cycle produce new result files (csv, json, png, log ...) in the same project?
4. Which `verified=True` marks are new in this cycle?
"""
import os, pathlib, re, subprocess

CODE_EXT = {".py", ".r", ".jl", ".ctl", ".mod", ".sas", ".m", ".js", ".mjs", ".ts", ".ipynb", ".sh", ".ps1", ".stan"}
RESULT_EXT = {".csv", ".tsv", ".json", ".jsonl", ".png", ".jpg", ".svg", ".pdf", ".log", ".lst", ".txt", ".xlsx",
              ".parquet", ".npz", ".npy", ".pkl", ".rds", ".rdata", ".html", ".ext", ".tab", ".out", ".h5"}
KNOWN_EXT = CODE_EXT | RESULT_EXT | {".md", ".docx", ".pptx", ".yaml", ".yml", ".toml", ".zip"}
VERIFIED_RE = re.compile(r"""verified["']?\s*[=:]\s*["']?(?:True|true)\b""")
DONE_RE = re.compile(r"(?i)✅|\b(?:done|completed?|achieved|finished|confirmed)\b")
SKIP_DIRS = {"__pycache__", "node_modules"}


def _clean(tok):
    t = tok.strip().strip("\"'").replace("\\", "/")
    t = re.sub(r"#.*$", "", t)                 # wikilink heading anchor
    t = re.sub(r":\d+(?:[-~]\d+)?$", "", t)     # path.py:39
    while t.startswith("./"): t = t[2:]
    return t.strip()


def _pathlike(t):
    if not t or len(t) > 240 or re.search(r"[*?{}<>|\n]|^[a-z]+://", t):
        return False
    return pathlib.PurePosixPath(t).suffix.lower() in KNOWN_EXT


def mentions(text):
    """Text -> [(path token, line that contains it)]. Only backtick paths and [[wikilinks]]; bare paths give too many false hits."""
    out = []
    for line in (text or "").splitlines():
        for m in re.finditer(r"`([^`\n]+)`", line):
            t = _clean(m.group(1))
            if _pathlike(t): out.append((t, line))
        for m in re.finditer(r"\[\[([^\]|#\n]+)", line):
            t = _clean(re.split(r"[:,]", m.group(1))[0])          # [[260903:B2]], [[note.md:25,48]] -> note name only
            mm = re.match(r"(.+?\.md)(?:\s|$)", t)                 # [[x.md rev v3.5]] -> x.md
            if mm: t = mm.group(1)
            if t and not pathlib.PurePosixPath(t).suffix.lower() in KNOWN_EXT: t += ".md"
            if _pathlike(t): out.append((t, line))
    return out


def line_claims(text):
    """"N lines" within 40 characters after a `path` or [[link]] -> [(path token, N)]."""
    out = []
    pat = re.compile(r"(`[^`\n]+`|\[\[[^\]\n]+\]\])[^\n`]{0,40}?(\d[\d,]*)\s*lines?\b")
    for m in pat.finditer(text or ""):
        raw = m.group(1).strip("`[]").split("|")[0]
        t = _clean(raw)
        if t and "." not in pathlib.PurePosixPath(t).name: t += ".md"
        if _pathlike(t): out.append((t, int(m.group(2).replace(",", ""))))
    return out


def count_lines(p):
    try:
        s = p.read_bytes().decode("utf-8", "replace")
    except OSError:
        return None
    return s.count("\n") + (1 if s and not s.endswith("\n") else 0)


class _Resolver:
    def __init__(self, vault, bases):
        self.vault = pathlib.Path(vault); self.bases = [b.strip("/") for b in bases if b]; self._names = None

    def names(self):
        if self._names is None:
            self._names = {}
            for dp, dns, fns in os.walk(self.vault):
                dns[:] = [d for d in dns if not d.startswith(".") and d not in SKIP_DIRS]
                for fn in fns:
                    rel = (pathlib.Path(dp) / fn).relative_to(self.vault).as_posix()
                    self._names.setdefault(fn.lower(), []).append(rel)
        return self._names

    def __call__(self, t):
        for b in [""] + self.bases:
            p = self.vault / b / t if b else self.vault / t
            try:
                if p.is_file(): return p.relative_to(self.vault).as_posix()
            except OSError:
                pass
        name = pathlib.PurePosixPath(t).name.lower()
        hits = [r for r in self.names().get(name, []) if r.endswith("/" + t) or r == t or "/" not in t]
        if hits:
            inbase = [r for r in hits if any(r.startswith(b + "/") for b in self.bases)]
            return (inbase or hits)[0]
        return None


def _added_lines(rel, vault, git):
    """Lines added in this cycle: + lines of the diff against HEAD when tracked, otherwise the whole file."""
    if git:
        rc, out, _ = git(["diff", "-U0", "HEAD", "--", rel])
        if rc == 0 and out.strip():
            return [l[1:] for l in out.splitlines() if l.startswith("+") and not l.startswith("+++")]
        rc2, _, _ = git(["ls-files", "--error-unmatch", "--", rel])
        if rc == 0 and rc2 == 0:
            return []                                   # tracked, but no changed lines
    try:
        return (pathlib.Path(vault) / rel).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def check(texts, changed, vault, root="", scr="", git=None):
    """texts: {source: text}; changed: vault paths created or changed in this cycle."""
    root = (root or "").strip("/"); scr = (scr or "").strip("/")
    resolve = _Resolver(vault, [root, scr])
    res = {"missing": [], "lines": [], "noexec": [], "verified": [], "found": 0}
    seen = set()
    for src, text in texts.items():
        for t, line in mentions(text):
            if (t, src) in seen: continue
            seen.add((t, src))
            if resolve(t): res["found"] += 1
            else: res["missing"].append({"path": t, "src": src, "done": bool(DONE_RE.search(line))})
        for t, n in line_claims(text):
            rel = resolve(t)
            real = count_lines(pathlib.Path(vault) / rel) if rel else None
            if real is not None and abs(real - n) > max(5, real // 10):
                res["lines"].append({"path": rel, "claim": n, "real": real, "src": src})
    inroot = [c for c in changed if not root or c == root or c.startswith(root + "/")]
    inroot = [c for c in inroot if not (scr and c.startswith(scr + "/"))]
    code = sorted(c for c in inroot if pathlib.PurePosixPath(c).suffix.lower() in CODE_EXT)
    results = [c for c in inroot if pathlib.PurePosixPath(c).suffix.lower() in RESULT_EXT]
    if code and not results:
        res["noexec"] = code
    for c in inroot:
        if pathlib.PurePosixPath(c).suffix.lower() not in CODE_EXT | {".json", ".yaml", ".yml", ".toml"}: continue
        for l in _added_lines(c, vault, git):
            if VERIFIED_RE.search(l): res["verified"].append({"path": c, "line": l.strip()[:160]})
    res["results"] = len(results)
    return res


def n_issues(res):
    return len(res["missing"]) + len(res["lines"]) + len(res["noexec"]) + len(res["verified"])


def flagged_paths(res):
    return {x["path"] for x in res["missing"]} | {x["path"] for x in res["lines"]} | set(res["noexec"]) | {x["path"] for x in res["verified"]}


def report(res, when, title="Evidence check (runner)"):
    L = ["# %s · %s" % (title, when), "",
         "> Checked by a script without a model call. Items listed here must not be marked ✅, done or achieved in the synthesis; write **unverified** instead.", "",
         "Summary: **%d issues** (missing files %d · line counts %d · no run evidence %d · new verified marks %d) · files confirmed %d · result files in this cycle %d"
         % (n_issues(res), len(res["missing"]), len(res["lines"]), len(res["noexec"]), len(res["verified"]), res["found"], res.get("results", 0))]
    if res["missing"]:
        L += ["", "## 1. Mentioned but missing files"]
        L += ["- `%s` — %s%s" % (x["path"], x["src"], " · **line claims completion**" if x["done"] else "") for x in res["missing"]]
    if res["lines"]:
        L += ["", "## 2. Line counts that do not match"]
        L += ["- `%s`: claimed %d lines / actual %d lines (%s)" % (x["path"], x["claim"], x["real"], x["src"]) for x in res["lines"]]
    if res["noexec"]:
        L += ["", "## 3. No evidence of a run", "This code changed in this cycle, but the project has no new result file (csv, json, png, log ...). Treat its numbers as unverified."]
        L += ["- `%s`" % c for c in res["noexec"]]
    if res["verified"]:
        L += ["", "## 4. New verified marks (verified=True)",
              "Unless the source (PMID/DOI, page, table) was actually checked in this cycle, set it back to False and raise it under 'Decision needed'."]
        L += ["- `%s`: `%s`" % (x["path"], x["line"].replace("`", "'")) for x in res["verified"]]
    if not n_issues(res):
        L += ["", "Nothing was flagged."]
    return "\n".join(L)


def prompt_note(res, rel):
    if not n_issues(res):
        return ("\n\n[Runner evidence check `%s`] Nothing was flagged. Still treat any computed number without a result file or run log as unverified." % rel)
    return ("\n\n[Runner evidence check: must be applied] `%s` has the script's findings (%d issues). "
            "Do not mark the files and claims listed there as ✅, done or achieved in the milestones or synthesis; write 'unverified' with a one-line reason. "
            "Computed numbers without a result file or run log are unverified too. For a new `verified=True`, if the source (PMID/DOI, page) was not "
            "actually checked in this cycle, set it back to False and raise it under 'Decision needed'. The runner checks again after the synthesis.\n\n%s"
            % (rel, n_issues(res), report(res, "before synthesis")))


def done_claims(text, paths):
    """Lines in the synthesis or milestones that mark a flagged path as ✅, done or achieved."""
    out = []
    names = {p: pathlib.PurePosixPath(p).name for p in paths}
    for line in (text or "").splitlines():
        if not DONE_RE.search(line) or "unverified" in line: continue
        hit = [p for p, n in names.items() if p in line or (n and n in line)]
        if hit: out.append((hit[0], line.strip()[:200]))
    return out


def run_git(vault):
    def g(args):
        try:
            r = subprocess.run(["git", "-c", "core.quotepath=false"] + args, cwd=str(vault), capture_output=True,
                               encoding="utf-8", errors="replace", timeout=60)
            return r.returncode, r.stdout or "", r.stderr or ""
        except Exception as e:
            return 1, "", str(e)
    return g
