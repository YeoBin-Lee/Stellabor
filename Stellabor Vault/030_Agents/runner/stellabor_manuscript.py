"""Manuscript check: reads a PDF, Word or Markdown manuscript and marks, sentence by sentence, what makes it hard to read.

Two layers.
1. **Rules (default, free, fully local)**: counts features known to add reading load, using Python only:
   dropped "that", noun stacks, distance between subject and verb, things acting like people,
   long sentences, passive voice, nominalizations, stacked hedges, emphasis without numbers, undefined acronyms.
   Read the figures as tendencies, not as a verdict.
2. **LLM (optional)**: one local `claude` CLI call reviews the text (no tools, text in and text out).
   The rule findings go along with it so the advice points to specific places.

The rule score is Stellabor's own metric (formula in `BURDEN`), not an external standard. Do not cite it in a paper.
"""
import datetime, json, os, pathlib, re, secrets, shutil, subprocess, threading, time
import ai_tells   # AI-style warnings (excess words, stock phrases, participle tails, chat leftovers), per paragraph, fully local

HERE = pathlib.Path(__file__).resolve().parent
VAULT = HERE.parents[1]
OUT = VAULT / "020_Papers" / "_manuscript_checks"            # Reports (notes, tracked by git)
SRC = VAULT / "020_Papers" / "originals" / "_manuscripts"        # Uploaded originals (020_Papers/originals/ is in .gitignore)
CLAUDE = os.environ.get("CLAUDE_BIN", "claude")
MAX_BYTES = 40 * 1024 * 1024
EXTS = {".pdf", ".docx", ".md", ".txt"}


class ManuscriptError(Exception):
    pass


# ───────────────────────── 1. Reading the manuscript ─────────────────────────
def extract(path):
    """PDF, docx, md or txt -> {"kind", "paras":[{"i","text","page"}], "words"}. Tables and equations are kept as they are."""
    p = pathlib.Path(path)
    if not p.exists():
        raise ManuscriptError("File not found: %s" % p.name)
    ext = p.suffix.lower()
    if ext not in EXTS:
        raise ManuscriptError("Only PDF, Word (.docx), Markdown and txt files are supported (received: %s)" % (ext or "no extension"))
    if p.stat().st_size > MAX_BYTES:
        raise ManuscriptError("The file is too large (over 40 MB)")
    if ext == ".pdf":
        paras = _pdf_paras(p)
    elif ext == ".docx":
        paras = _docx_paras(p)
    else:
        paras = [{"text": t, "page": 0} for t in _md_paras(p.read_text(encoding="utf-8", errors="replace"))]
    out = []
    for d in paras:
        t = re.sub(r"[ \t]+", " ", d["text"]).strip()
        if len(t) >= 2:
            out.append({"i": len(out), "text": t, "page": d["page"]})
    if not out:
        raise ManuscriptError("No text could be extracted (a scanned PDF needs OCR first)")
    return {"kind": ext.lstrip("."), "paras": out, "words": sum(len(d["text"].split()) for d in out)}


def _md_paras(text):
    """Markdown -> paragraphs. Front matter and code blocks are dropped; list items, headings and tables stay on their own lines."""
    text = re.sub(r"\A---\n.*?\n---\n", "", text, count=1, flags=re.S)
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    out, buf = [], []
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            if buf: out.append(" ".join(buf)); buf = []
            continue
        if re.match(r"([-*+]\s|\d+[.)]\s|#|\||>)", s):
            if buf: out.append(" ".join(buf)); buf = []
            out.append(_unmark(s))
        else:
            buf.append(_unmark(s))
    if buf:
        out.append(" ".join(buf))
    return out


def _unmark(s):
    """Strips list markers, quotes, bold, code, wikilinks and links (keeps # and | so headings and tables can be left out of sentences)."""
    s = re.sub(r"^([-*+]\s+(\[[ xX]\]\s+)?|\d+[.)]\s+|>\s*)", "", s)
    s = re.sub(r"\[\[([^\]|]+\|)?([^\]]+)\]\]", r"\2", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    return s.replace("**", "").replace("`", "")


def _pdf_paras(p):
    """pymupdf if available (better line handling), otherwise pypdf."""
    pages = []
    try:
        import pymupdf
        with pymupdf.open(str(p)) as doc:
            pages = [(i + 1, page.get_text("text")) for i, page in enumerate(doc)]
    except ImportError:
        try:
            from pypdf import PdfReader
        except ImportError:
            raise ManuscriptError("Reading PDFs needs pymupdf or pypdf")
        rd = PdfReader(str(p))
        pages = [(i + 1, (pg.extract_text() or "")) for i, pg in enumerate(rd.pages)]
    except Exception as exc:
        raise ManuscriptError("Could not open the PDF: %s" % exc)
    out = []
    for no, text in pages:
        for blk in _pdf_blocks(_dehyphenate(text)):
            out.append({"text": blk, "page": no})
    return out


def _pdf_blocks(text):
    """Groups the lines of a PDF page into paragraphs: breaks at blank lines, short last lines and heading-like lines."""
    lines = [l.rstrip() for l in text.split("\n")]
    width = max((len(l) for l in lines), default=0)
    short = width * 0.72                                    # A line shorter than this ends the paragraph
    blocks, buf = [], []

    def flush():
        if buf:
            blocks.append(" ".join(x.strip() for x in buf).strip())
            buf.clear()

    for l in lines:
        s = l.strip()
        if not s:
            flush(); continue
        if _is_heading(s):
            flush(); blocks.append(s); continue
        buf.append(s)
        if re.search(r"[.!?:;]['\"”’)\]]?$", s) and len(s) < short:
            flush()
    flush()
    return [b for b in blocks if b]


def _is_heading(s):
    if len(s) > 90 or len(s.split()) > 12:
        return False
    if re.match(r"^\d+(\.\d+)*\.?\s+\S", s) and not s.endswith("."):
        return True
    if s.isupper() and len(s.split()) <= 8:
        return True
    return bool(re.match(r"^(abstract|introduction|background|methods?|materials and methods|results?|discussion|conclusions?|"
                         r"references|bibliography|acknowledg\w*|supporting information|data availability|author contributions|"
                         r"funding|conflicts? of interest|limitations|appendix)\b[:.]?$", s.strip(), re.I))


def _docx_paras(p):
    try:
        import docx
    except ImportError:
        raise ManuscriptError("Reading Word files needs python-docx")
    try:
        d = docx.Document(str(p))
    except Exception as exc:
        raise ManuscriptError("Could not open the Word file: %s" % exc)
    out = [{"text": par.text, "page": 0} for par in d.paragraphs]
    for tb in d.tables:                                     # Text inside tables too
        for row in tb.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                out.append({"text": " | ".join(cells), "page": 0})
    return out


def _dehyphenate(text):
    """Rejoins words split at line ends: hyphens, non-breaking hyphens and soft hyphens (\xad)."""
    return re.sub(r"(\w)[-‐‑­][ \t]*\n[ \t]*(?=[a-z])", r"\1", text)


# ───────────────────────── 2. Splitting sentences ─────────────────────────
ABBR = {"et al", "e.g", "i.e", "cf", "vs", "fig", "figs", "eq", "ref", "refs", "approx", "ca", "no", "nos",
        "dr", "prof", "mr", "ms", "st", "jr", "sr", "vol", "pp", "ed", "eds", "inc", "ltd", "co",
        "min", "max", "sd", "se", "ci", "wt", "mol", "conc", "temp", "al"}


_DOT = "\x00"


def _protect(text):
    """Protects periods that do not end a sentence: abbreviations, initials, decimals, numbering."""
    text = re.sub(r"\b(\d)\.(?=\d)", r"\1" + _DOT, text)                     # 2.5
    text = re.sub(r"\b([A-Z][a-z]+ [A-Z])\.(?=\s+[A-Z][a-z])", r"\1" + _DOT, text)   # Kevin P. Greenman (but "group B. Next" is split)
    text = re.sub(r"\b([A-Za-z])\.(?=[A-Za-z]\.)", r"\1" + _DOT, text)       # the first period in e.g. / i.e.
    for a in ABBR:
        text = re.sub(r"(?<![A-Za-z])(%s)\.(?!\s*$)" % re.escape(a), r"\1" + _DOT, text, flags=re.I)
    return text


def sentences(text):
    """Sentence splitting for academic English: does not split at abbreviations, decimals or bracketed citations."""
    t = _protect(text)
    # A superscript citation after the period (...neighborhood.1-3,36 They) also ends a sentence
    t = re.sub(r'([.!?](?:\d[\d,\u2212\u2013-]*)?["\')\]”’]*)\s+(?=["“\(\[]?[A-Z0-9\uac00-\ud7a3])', "\\1\x01", t)
    out = []
    for s in t.split("\x01"):
        s = s.replace(_DOT, ".").strip()
        if len(s.split()) >= 2:
            out.append(s)
    return out


# ───────────────────────── 3. Rules ─────────────────────────
FUNC = {"a", "an", "the", "of", "in", "on", "at", "to", "for", "with", "by", "from", "into", "than", "as", "and", "or", "but",
        "is", "are", "was", "were", "be", "been", "being", "that", "which", "who", "whom", "whose", "this", "these", "those",
        "it", "its", "we", "our", "they", "their", "he", "she", "his", "her", "i", "you", "your", "not", "no", "all", "both",
        "can", "could", "may", "might", "will", "would", "shall", "should", "must", "do", "does", "did", "has", "have", "had",
        "between", "among", "during", "after", "before", "while", "when", "where", "if", "then", "thus", "therefore", "however",
        "also", "more", "most", "such", "each", "any", "some", "there", "here", "over", "under", "about", "per", "via", "within",
        "across", "through", "because", "although", "though", "since", "upon", "out", "up", "down", "same", "other", "others"}
REPORTING = ("show", "shows", "showed", "shown", "suggest", "suggests", "suggested", "indicate", "indicates", "indicated",
             "demonstrate", "demonstrates", "demonstrated", "reveal", "reveals", "revealed", "find", "finds", "found",
             "report", "reports", "reported", "note", "notes", "noted", "conclude", "concludes", "concluded",
             "observe", "observes", "observed", "assume", "assumes", "assumed", "confirm", "confirms", "confirmed",
             "imply", "implies", "implied", "propose", "proposes", "proposed", "hypothesize", "hypothesized", "believe", "believed")
ANIMATE = ("swallow", "swallows", "swallowed", "bite", "bites", "bit", "eat", "eats", "ate", "devour", "devours",
           "kill", "kills", "killed", "attack", "attacks", "attacked", "punish", "punishes", "punished",
           "betray", "betrays", "betrayed", "haunt", "haunts", "haunted", "chew", "chews", "strangle", "strangles")
ADJ_END = ("ic", "al", "ive", "ous", "ary", "able", "ible", "ful", "less", "ant", "ent", "ical", "ial", "ar")
RUN_BREAK = {"like", "unlike", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "first", "second",
             "third", "remain", "remains", "lead", "leads", "address", "addresses", "use", "uses", "require", "requires",
             "include", "includes", "allow", "allows", "enable", "enables", "improve", "improves", "increase", "increases",
             "decrease", "decreases", "reduce", "reduces", "become", "becomes", "provide", "provides", "contain", "contains",
             "represent", "represents", "affect", "affects", "depend", "depends", "occur", "occurs", "exist", "exists",
             "help", "helps", "make", "makes", "take", "takes", "remain", "yield", "yields", "rely", "relies", "capture", "captures"}
RUN_BREAK |= {"often", "always", "never", "still", "already", "now", "well", "even", "just", "only", "very", "much", "less",
              "toward", "towards", "against", "beyond", "without", "along", "around", "near", "onto", "versus", "whereas",
              "whether", "either", "neither", "yet", "so", "nor", "too", "rather", "instead", "further", "generates", "generate"}
SUBJ_PRON = {"we", "they", "i", "he", "she", "it", "which", "who", "that"}   # A word after these is read as a verb (we incorporate ...)
DET = {"the", "a", "an", "this", "these", "those", "our", "its", "their", "each", "all", "both"}
ANIMATE_OK = {"patient", "patients", "subject", "subjects", "participant", "participants", "we", "i", "they", "he", "she",
              "author", "authors", "investigator", "investigators", "child", "children", "animal", "animals", "mice", "rats"}
HEDGE = ("may", "might", "could", "possibly", "perhaps", "potentially", "seem", "seems", "seemed", "appear", "appears", "appeared",
         "suggest", "suggests", "somewhat", "relatively", "arguably", "presumably", "likely", "unlikely", "probably", "tend", "tends")
VAGUE = ("significantly", "substantially", "markedly", "dramatically", "considerably", "greatly", "vastly", "notably", "remarkably")
WEAK_VERB = ("perform", "performed", "conduct", "conducted", "carry", "carried", "make", "made", "provide", "provided",
             "undertake", "undertaken", "achieve", "achieved", "give", "given", "obtain", "obtained")
NOMINAL = re.compile(r"\b\w{4,}(?:tion|sion|ment|ance|ence|ysis|ization|isation)\b", re.I)
BE = ("is", "are", "was", "were", "be", "been", "being")
IRREG_PP = {"shown", "given", "taken", "seen", "done", "made", "found", "known", "written", "drawn", "held", "built",
            "kept", "left", "sent", "set", "put", "run", "chosen", "driven", "grown"}
ACRONYM_OK = {"DNA", "RNA", "PK", "PD", "ADME", "ADMET", "AUC", "FDA", "EMA", "WHO", "USA", "UK", "EU", "AI", "ML", "PCR",
              "BMI", "CI", "SD", "SE", "HPLC", "LC", "MS", "NMR", "IV", "PO", "QD", "BID", "TID", "ICH", "GCP", "IRB",
              "CT", "MRI", "ECG", "EEG", "HR", "OR", "RR", "ROC", "AUROC", "RMSE", "MAE", "GPU", "CPU", "API", "PDF",
              "IR", "UV", "NIR", "CC", "BY", "SI", "ID", "OK", "US", "UK", "COVID", "HIV", "IC", "EC", "ED", "MIC"}
LIMITS = {"long": 32, "verylong": 45, "nounstack": 4, "subjverb": 12, "para": 220}
STOP_SECTION = re.compile(r"^\s*(?:\d+\.?\s*)?(references|bibliography|literature cited)\b[:.]?\s*$", re.I)
FINITE = set(BE) | {"has", "have", "had", "does", "do", "did", "can", "could", "may", "might", "will", "would", "should", "must"}


def is_prose(s):
    """Leaves out lines that are not sentences (titles, author lists, table fragments, references); readability rules misfire there."""
    ws = _words(s)
    if len(ws) < 4:
        return False
    caps = sum(1 for w in ws if w[:1].isupper())
    if caps / len(ws) > 0.5:                                    # titles and author lists
        return False
    if len(re.findall(r"\d", s)) > len(s) * 0.22:               # tables and rows of numbers
        return False
    if s.count(",") >= 6 and not any(w.lower() in FINITE for w in ws):
        return False
    if not any(w.lower() in FINITE or re.search(r"(ed|es|s)$", w.lower()) for w in ws):
        return False                                            # no visible finite verb -> not counted as a sentence
    return True
SEV = {"bad": 3, "warn": 2, "info": 1}


def _words(s):
    return re.findall(r"[A-Za-z][A-Za-z'-]*", s)


def _runs(s):
    """Sentence -> runs of content words, cut at function words, punctuation, numbers and short words. Words that look like verbs also cut a run."""
    toks = [m.group(0) for m in re.finditer(r"[A-Za-z][A-Za-z-]*|\S", s)]
    runs, cur, prev = [], [], ""
    for k, w in enumerate(toks):
        lw = w.lower()
        stop = (not w[0].isalpha() or lw in FUNC or len(w) < 3 or lw in REPORTING or lw in WEAK_VERB or lw in RUN_BREAK
                or prev in FINITE or prev in SUBJ_PRON or (lw.endswith("ed") and len(cur) == 0) or (lw.endswith("ing") and len(lw) > 4))
        if stop:
            if cur: runs.append((cur, k))
            cur = []
        else:
            cur.append(w)
        prev = lw
    if cur:
        runs.append((cur, len(toks)))
    out = []
    for run, nxt in runs:                                   # "Chemprop implements the ...": an -s word before an article is read as a verb
        if nxt < len(toks) and toks[nxt].lower() in DET and run[-1].lower().endswith("s") and len(run) > 1:
            run = run[:-1]
        out.append(run)
    return out


def _syllables(w):
    w = w.lower().strip(".,;:!?()[]\"'")
    if not w:
        return 0
    w = re.sub(r"(?<=\w)e$", "", w)
    n = len(re.findall(r"[aeiouy]+", w))
    return max(1, n)


def _is_pp(w):
    lw = w.lower()
    return lw.endswith("ed") and len(lw) > 3 or lw in IRREG_PP


def check_sentence(s, idx, para_i, page, state):
    """One sentence -> its findings. state tracks which acronyms were defined earlier."""
    out = []
    ws = _words(s)
    low = [w.lower() for w in ws]
    n = len(ws)

    def add(kind, sev, msg, hint, hit=""):
        out.append({"kind": kind, "sev": sev, "msg": msg, "hint": hint, "hit": hit,
                    "sent": idx, "para": para_i, "page": page, "text": s})

    # 1. Long sentence
    if n >= LIMITS["verylong"]:
        add("Long sentence", "bad", "%d words: hard to take in at once" % n, "Split into two or three sentences, one idea per main clause.")
    elif n >= LIMITS["long"]:
        add("Long sentence", "warn", "%d words" % n, "See whether it can break at a conjunction.")

    # 2. Noun stack
    for run in _runs(s):                                    # runs of words between function words, punctuation and numbers
        if len(run) < LIMITS["nounstack"]:
            continue
        if any(w.lower().endswith("ly") for w in run) or run[-1].lower().endswith(("ing", "ed")) or run[0].lower() in REPORTING:
            continue
        if sum(1 for w in run if w.lower().endswith(ADJ_END)) >= 2:
            continue                                        # stacked adjectives (systematic empirical ...) are not a noun stack
        hit = " ".join(run)
        add("Noun stack", "warn" if len(run) == LIMITS["nounstack"] else "bad", "%d nouns in a row: '%s'" % (len(run), hit),
            "Unpack with prepositions, e.g. 'horror movie soundtrack generator' -> 'a generator of soundtracks for horror movies'", hit)

    # 3. Dropped "that"
    for i, w in enumerate(low[:-1]):
        if w in REPORTING and i + 1 < n:
            nx = low[i + 1]
            if nx in ("that", "a", "an", "to", "no", "whether", "how", "why", "what", "if", "in", "by", "with", "for", "on", "at", "from"):
                continue
            if nx in ("the", "this", "these", "our", "their", "its", "we", "it", "there", "they", "both", "most", "all"):
                add("Dropped 'that'", "info", "'%s %s ...': without 'that' the clause boundary is unclear" % (ws[i], ws[i + 1]),
                    "Adding 'that' after a reporting verb makes it readable in one pass.", "%s %s" % (ws[i], ws[i + 1]))
                break

    # 4. Subject far from verb
    vi = next((i for i, w in enumerate(low) if w in FINITE), None)   # auxiliaries and be only, so nouns such as "models" are not read as verbs
    if vi is not None and vi >= LIMITS["subjverb"]:
        add("Subject-verb distance", "warn", "The verb '%s' comes only after %d words" % (ws[vi], vi),
            "Put the verb right after the subject and move the modifier later.", ws[vi])
    if low.count("of") >= 4:
        add("Chain of 'of'", "warn", "%d uses of 'of': nouns hang on nouns" % low.count("of"), "Break the chain into two sentences.")

    # 5. Things acting like people
    for i, w in enumerate(low):
        if w in ANIMATE and i > 0:
            subj = next((x for x in reversed(low[:i]) if x not in FUNC and not x.endswith("ly")), "")
            if subj and subj not in ANIMATE_OK:
                add("Things acting like people", "info", "'%s ... %s': the metaphor can stop the reader" % (subj, ws[i]),
                    "State it plainly in a manuscript, e.g. swallows the error -> does not report the error", ws[i])
                break

    # 6. Passive voice
    for i, w in enumerate(low[:-1]):
        if w in BE and _is_pp(ws[i + 1]):
            add("Passive voice", "info", "'%s %s'" % (ws[i], ws[i + 1]), "Use the active voice when the actor matters. Passive can be natural in methods.",
                "%s %s" % (ws[i], ws[i + 1]))
            break

    # 7. Nominalization (weak verb + -tion)
    for i, w in enumerate(low[:-2]):
        if w in WEAK_VERB and low[i + 1] in ("a", "an", "the"):   # performed an analysis: counts only with an article in between
            m = NOMINAL.search(" ".join(ws[i + 2:i + 4]))
            if m:
                add("Nominalization", "warn", "'%s … %s'" % (ws[i], m.group(0)),
                    "Turn it back into a verb, e.g. performed an analysis -> analyzed", "%s %s" % (ws[i], m.group(0)))
                break

    # 8. Stacked hedges
    hedges = [w for w in low if w in HEDGE]
    if len(set(hedges)) >= 3:
        add("Stacked hedges", "warn", "%d hedges: %s" % (len(hedges), ", ".join(sorted(set(hedges)))),
            "Keep one. Stacked hedges make the claim disappear.")

    # 9. Emphasis without a number
    for w in low:
        if w in VAGUE and not re.search(r"\d", s):
            add("Emphasis without a number", "warn", "'%s' has no number" % w,
                "Add a value, interval or p, or drop the word. (Keep 'significant' for statistical results.)", w)
            break

    # 10. Undefined acronym
    for m in re.finditer(r"\b([A-Z]{2,6})(?:s)?\b", s):
        ac = m.group(1)
        if ac in ACRONYM_OK or ac in state["defined"]:
            continue
        if re.search(r"\([^)]*\b%s\b[^)]*\)" % re.escape(ac), s) or re.search(r"\b%s\b\s*\(" % re.escape(ac), s):
            state["defined"].add(ac); continue
        if ac in state["seen"]:
            continue
        state["seen"].add(ac)
        add("Undefined acronym", "info", "'%s' appears without being spelled out" % ac, "Define it at first use: full term (ACR).", ac)
    for m in re.finditer(r"\(([A-Z]{2,6})\)", s):
        state["defined"].add(m.group(1))
    return out


NON_LATIN = re.compile(r"[\u0400-\u04ff\u0590-\u06ff\u0900-\u0dff\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7a3]")   # the rules are for English only


def is_english(s):
    """Mostly Latin letters? Other scripts are skipped, because the rules below are for English."""
    letters = re.findall(r"[^\W\d_]", s)
    return not letters or sum(1 for c in letters if NON_LATIN.match(c)) / len(letters) < 0.3


BURDEN = ("Stellabor's own metric, 0-100; higher means harder to read. "
          "Formula: 25*(mean sentence length/44) + 25*(long-sentence rate/0.36) + 25*(noun stacks per sentence/0.26) + 25*(passive rate/0.70), each term capped at 25. "
          "The reference values are about twice those measured in five published papers, which score 40-72 (median 44). "
          "This is not a journal standard. Above 60, read it only as 'denser than typical published papers'.")


def analyze(doc):
    """extract() result -> {"metrics", "findings", "paras", "sections"}."""
    findings, state = [], {"defined": set(), "seen": set()}
    si = 0
    sent_total = words_total = syll_total = long_n = passive_n = nounstack_n = skipped = 0
    ai_tot = {"words": 0, "markers": 0, "common": 0, "stock": 0, "tails": 0, "leak": 0}
    paras, tail = [], False
    half = len(doc["paras"]) * 0.5                          # the real reference list, not a "Supporting Information" notice on page 1
    for d in doc["paras"]:
        if not tail and d["i"] > half and STOP_SECTION.match(d["text"]):
            tail = True                                     # no readability rules from the reference list on
        if tail:
            paras.append({"i": d["i"], "page": d["page"], "words": len(d["text"].split()), "sents": 0,
                          "worst": 0, "n": 0, "head": d["text"][:90], "skip": True})
            continue
        allsent = sentences(d["text"])
        sents = [x for x in allsent if is_english(x) and is_prose(x)]
        skipped += len(allsent) - len(sents)
        pf = []
        for s in sents:
            got = check_sentence(s, si, d["i"], d["page"], state)
            findings.extend(got); pf.extend(got)
            w = _words(s)
            sent_total += 1; words_total += len(w); syll_total += sum(_syllables(x) for x in w)
            if len(w) >= LIMITS["long"]:
                long_n += 1
            if any(g["kind"] == "Passive voice" for g in got):
                passive_n += 1
            nounstack_n += sum(1 for g in got if g["kind"] == "Noun stack")
            si += 1
        lang = "en" if is_english(d["text"]) else ""      # AI-style warnings (ai_tells), per paragraph
        got = ai_tells.check_para(d["text"], d["i"], d["page"], lang) if lang else []
        findings.extend(got); pf.extend(got)
        if lang == "en" and (sents or got):
            for k, v in ai_tells.counts(d["text"]).items():
                ai_tot[k] += v
        nw = len(d["text"].split())
        if nw >= LIMITS["para"]:
            findings.append({"kind": "Long paragraph", "sev": "info", "msg": "%d-word paragraph" % nw, "hint": "Split where the idea changes.",
                             "hit": "", "sent": -1, "para": d["i"], "page": d["page"], "text": d["text"][:160]})
        worst = max([SEV[g["sev"]] for g in pf], default=0)
        paras.append({"i": d["i"], "page": d["page"], "words": nw, "sents": len(sents), "worst": worst, "n": len(pf),
                      "head": d["text"][:90], "skip": False})
    asl = words_total / sent_total if sent_total else 0
    aspw = syll_total / words_total if words_total else 0
    burden = min(25, 25 * asl / 44) + min(25, 25 * (long_n / sent_total if sent_total else 0) / 0.36) \
        + min(25, 25 * (nounstack_n / sent_total if sent_total else 0) / 0.26) \
        + min(25, 25 * (passive_n / sent_total if sent_total else 0) / 0.70)
    metrics = {
        "words": words_total, "sentences": sent_total, "paras": len(doc["paras"]), "skipped": skipped,
        "avg_sentence": round(asl, 1), "long_rate": round(long_n / sent_total, 3) if sent_total else 0,
        "passive_rate": round(passive_n / sent_total, 3) if sent_total else 0,
        "nounstack_per_sent": round(nounstack_n / sent_total, 3) if sent_total else 0,
        "flesch": round(206.835 - 1.015 * asl - 84.6 * aspw, 1) if sent_total else 0,
        "fk_grade": round(0.39 * asl + 11.8 * aspw - 15.59, 1) if sent_total else 0,
        "burden": round(burden), "burden_note": BURDEN,
        "ai": ai_tells.density(ai_tot),
    }
    return {"metrics": metrics, "findings": findings, "paras": paras}


def summary(findings):
    cnt = {}
    for g in findings:
        c = cnt.setdefault(g["kind"], {"kind": g["kind"], "n": 0, "sev": g["sev"]})
        c["n"] += 1
        if SEV[g["sev"]] > SEV[c["sev"]]:
            c["sev"] = g["sev"]
    return sorted(cnt.values(), key=lambda c: (-SEV[c["sev"]], -c["n"]))


# ───────────────────────── 4. LLM ─────────────────────────
PROMPT = """You are the handling editor and two expert reviewers at a journal of the calibre of Nature, Nature Medicine, The Lancet, NEJM, JAMA or BMJ (JCR top 5%).
Reply in English.

Judge the manuscript by the standard those journals apply, not by what is "acceptable for a specialty journal".
Use the guide below (§9 is the review standard, §3 claim strength, §1-2 writing).

Rules you must follow:
- Comment ONLY on what is in the text below. Never invent data, analyses, citations, numbers, or journal policies.
- If you cannot tell from the text alone, write `[CHECK SOURCE]` instead of guessing.
- Do not praise. Every point must be actionable and point to a place in the manuscript.
- Your judgement is a simulation, not a journal decision. Say so once, in section 1.
- When the manuscript falls short of that tier, say exactly what additional analysis, data or text would be needed. Do not soften it.

Write these sections:

## 1. Editor's view
- The **risk of a desk reject** at such a journal as it stands: high/medium/low, with three lines of reasons (which of the "First-screen warning signs" in guide §9 apply).
- The **three things it must have** to reach that level (analysis, data, writing; be specific).
- One line: "This is a simulation, not a publication decision."

## 2. Review questions (the 10 questions in guide §9)
Table: | # | Question | Verdict (yes/weak/no) | Where | What is needed |

## 3. Major concerns (as a reviewer would write them, numbered, 3-6 lines each)
Problems of design, analysis or interpretation. End each with "Request: ..." saying what the authors should do.

## 4. Minor concerns
Numbered, 1-2 lines each.

## 5. Sentence rewrites (the 8-12 with the most effect)
A rewrite must not add facts that are not in the manuscript (for example 'prospective', a sample size or a method). Write `[AUTHOR: ...]` where information is missing.
- **Where**: (page/paragraph or the first few words)
- Original: `...`
- Rewrite: `...`
- Why: one line (which guide section)

## 6. Five things for the authors to check before submission

=== STANDARD: manuscript writing guide (§9 review standard, §3 claim strength, §1-2 writing) ===
{guide}

=== FLAGS from the rule checker (for reference; may be wrong) ===
{flags}

=== MANUSCRIPT ===
{text}
"""


def _hidden_kw():
    if os.name != "nt":
        return {}
    si = subprocess.STARTUPINFO(); si.dwFlags |= subprocess.STARTF_USESHOWWINDOW; si.wShowWindow = 0
    return {"creationflags": 0x08000000, "startupinfo": si}


def llm_available():
    return bool(shutil.which(CLAUDE) or os.path.exists(CLAUDE)) and not os.environ.get("STELLABOR_NO_CLAUDE")


def llm_review(doc, res, model="sonnet", timeout=900, max_chars=90000):
    """One claude CLI call (no tools: text in, text out) -> review text, judged by the writing guide. Raises ManuscriptError on failure."""
    text = "\n\n".join(("[p.%d] " % d["page"] if d["page"] else "") + d["text"] for d in doc["paras"])
    cut = len(text) > max_chars
    flags = "\n".join("- %s (p.%s): %s — %s" % (g["kind"], g["page"] or "?", g["msg"], (g["text"] or "")[:110])
                      for g in sorted(res["findings"], key=lambda g: -SEV[g["sev"]])[:40]) or "(none)"
    out, cost = _claude(PROMPT.format(guide=_guide()[:20000] or "(guide file missing)", flags=flags, text=text[:max_chars]), model, timeout)
    return {"text": out, "cost": cost, "truncated": cut}


# ───────────────────────── 4-2. Tracing numbers: is each number in the evidence files? ─────────────────────────
NUM = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(\s?%)?")
REF_CTX = re.compile(r"(?:Table|Tables|Figure|Figures|Fig\.|Figs\.|Section|Supplementary|Appendix|eq\.?|Eq\.?|Ref\.?|\[)\s*$", re.I)


def _nums(text):
    """Text -> [(as written, value, decimals, percent?, position)]. Skips table and figure numbers, [12] citations and integers 0-10."""
    out = []
    for m in NUM.finditer(text):
        raw = m.group(0)
        whole, frac, pct = m.group(1).replace(",", ""), m.group(2) or "", bool(m.group(3))
        if REF_CTX.search(text[max(0, m.start() - 14):m.start()]):
            continue
        if text[m.end():m.end() + 1] == "]" or re.match(r"\s*\d*\]", text[m.end():m.end() + 3] or ""):
            continue
        v = float(whole + ("." + frac if frac else ""))
        if not frac and not pct and v <= 10:
            continue
        if not frac and 1900 <= v <= 2099 and re.search(r"et al\.?,?\s*\(?$", text[max(0, m.start() - 12):m.start()]):
            continue                                        # years in citations (Smith et al. 2020) belong to the reference check
        if not frac and not pct and m.group(0) == "95" and re.match(r"\s?%?\s*(CI|confidence)", text[m.end():m.end() + 14], re.I):
            continue
        out.append((raw.strip(), v, len(frac), pct, m.start()))
    return out


def trace_numbers(text, sources):
    """Numbers in the manuscript that are not in the evidence texts. Rounding (0.812 -> 0.81) and percent conversion (0.38 = 38%) count as the same."""
    pool = set()
    for src in sources:
        for raw, v, dec, pct, _ in _nums(src):
            pool.add(round(v, 6))
            if not pct and v <= 1:
                pool.add(round(v * 100, 6))
            if pct:
                pool.add(round(v / 100, 6))
    vals = sorted(pool)
    missing = []
    for raw, v, dec, pct, pos in _nums(text):
        ok = any(abs(round(x, dec) - v) < 10 ** (-dec) / 2 + 1e-9 for x in vals if abs(x - v) < max(1, v) * 0.05 + 1)
        if not ok:
            s0 = text.rfind(".", 0, pos) + 1
            s1 = text.find(".", pos)
            missing.append({"num": raw, "context": re.sub(r"\s+", " ", text[s0:(s1 if s1 > 0 else pos + 80) + 1]).strip()[:220]})
    return missing


def _guide():
    g = VAULT / "040_Templates" / "Manuscript writing guide.md"
    try:
        return re.sub(r"\A---\n.*?\n---\n", "", g.read_text(encoding="utf-8"), count=1, flags=re.S)
    except OSError:
        return ""


REVISE = """You are revising a scientific manuscript (or part of one) so that it reads like a paper published in Nature, The Lancet, NEJM, JAMA, BMJ or a JCR top-5% journal of its field.
Follow the guide below exactly. It overrides your own habits.
At that tier, writing is plain and precise: one idea per sentence, claims no stronger than the evidence, absolute effects alongside relative ones when the evidence contains them, and every section doing only its own job.

Hard rules:
- Keep every claim and its direction. You change how it reads, not what it says. If a claim seems wrong, keep it and add `[AUTHOR CHECK: <reason>]` right after it.
- Do not add any number that is not already in the draft or the evidence below. Do not add references. Where evidence is missing, write `[CHECK VALUE]` or `[REF NEEDED: ...]`.
- Numbers listed under "untraced numbers" were not found in the evidence: keep them only if the draft clearly derives them; otherwise replace with `[CHECK VALUE]`.
- The draft is split into numbered paragraphs `[[P<n>]]`. Revise each paragraph in place. Do not merge, split, drop or reorder paragraphs.
- {ai_rule}

Return exactly two parts, in this order:
=== REVISED ===
[[P<n>]] <the revised paragraph, one line>
... one line per paragraph, in the same order and with the same numbers as the draft.
If a paragraph needs no change, write `[[P<n>]] =` (just the equals sign).
=== CHANGES ===
(a bullet list of what you changed and why: 10-20 bullets, most important first, each starting with the paragraph number like `P12:`)

=== GUIDE ===
{guide}

=== RULE-CHECKER FLAGS (may contain false positives) ===
{flags}

=== UNTRACED NUMBERS ===
{untraced}

=== EVIDENCE (results, tables, notes) ===
{evidence}

=== DRAFT ===
{draft}
"""


def _claude(prompt, model, timeout=900):
    if not llm_available():
        raise ManuscriptError("Claude CLI not found (or STELLABOR_NO_CLAUDE is set)")
    argv = [shutil.which(CLAUDE) or CLAUDE, "-p", "--model", model, "--output-format", "json", "--tools", "", "--permission-mode", "default"]
    try:
        r = subprocess.run(argv, input=prompt, cwd=str(VAULT), capture_output=True, encoding="utf-8", errors="replace",
                           timeout=timeout, **_hidden_kw())
    except subprocess.TimeoutExpired:
        raise ManuscriptError("Did not finish in time (%d s)" % timeout)
    if r.returncode != 0:
        raise ManuscriptError("The claude call failed: %s" % (r.stderr or "")[-300:])
    try:
        data = json.loads(r.stdout or "{}")
    except json.JSONDecodeError:
        return (r.stdout or "").strip(), 0.0
    if data.get("is_error") or data.get("subtype") not in (None, "success"):
        raise ManuscriptError("claude returned an error: %s" % str(data.get("result", ""))[:200])
    return str(data.get("result", "")).strip(), float(data.get("total_cost_usd") or 0)


def _claude_stream(prompt, model, on_text=None, timeout=1800, on_think=None):
    """One streaming claude call (no tools): on_text(text so far) as it arrives. Returns (full text, cost).
    The thinking phase before writing (up to 1-2 minutes) is reported through on_think(characters) so the screen does not look frozen."""
    if not llm_available():
        raise ManuscriptError("Claude CLI not found (or STELLABOR_NO_CLAUDE is set)")
    argv = [shutil.which(CLAUDE) or CLAUDE, "-p", "--model", model, "--output-format", "stream-json", "--verbose",
            "--include-partial-messages", "--tools", "", "--permission-mode", "default"]
    p = subprocess.Popen(argv, cwd=str(VAULT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         encoding="utf-8", errors="replace", **_hidden_kw())
    timer = threading.Timer(timeout, p.kill); timer.start()
    err_buf = []
    threading.Thread(target=lambda: err_buf.append(p.stderr.read()), daemon=True).start()   # keep stderr from filling up and blocking
    buf, final, cost, failed, think = "", None, 0.0, "", 0
    try:
        p.stdin.write(prompt); p.stdin.close()
        for line in p.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            t = ev.get("type")
            if t == "stream_event":
                e = ev.get("event") or {}
                d = e.get("delta") or {}
                if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                    buf += d.get("text", "")
                    if on_text:
                        on_text(buf)
                elif e.get("type") == "content_block_delta" and d.get("type") == "thinking_delta":
                    think += len(d.get("thinking", ""))
                    if on_think:
                        on_think(think)
            elif t == "result":
                final, cost = ev.get("result"), float(ev.get("total_cost_usd") or 0)
                if ev.get("is_error") or ev.get("subtype") not in (None, "success"):
                    failed = str(ev.get("result", ""))[:200]
        p.wait()
    finally:
        timer.cancel()
    if failed:
        raise ManuscriptError("claude returned an error: %s" % failed)
    if p.returncode not in (0, None) and not buf:
        raise ManuscriptError("The claude call failed (timeout or error): %s" % ("".join(err_buf))[-300:])
    return (final if isinstance(final, str) and final.strip() else buf).strip(), cost


def _flags_text(res, n=40):
    return "\n".join("- %s: %s — %s" % (g["kind"], g["msg"], (g["text"] or "")[:110])
                     for g in sorted(res["findings"], key=lambda g: -SEV[g["sev"]])[:n]) or "(none)"


MARK = re.compile(r"\[\[P(\d+)\]\][ \t]*")


def parse_revised(text, final=False):
    """Text being streamed -> ({paragraph: rewritten text, or None if unchanged}, current paragraph, its partial text, change log).
    A paragraph is finished when the next [[P]] marker appears or the stream ends."""
    head = re.search(r"=+\s*REVISED\s*=+", text)
    body = text[head.end():] if head else ""
    tail = re.search(r"=+\s*CHANGES\s*=+", body)
    changes = body[tail.end():].strip() if tail else ""
    if tail:
        body = body[:tail.start()]
    marks = list(MARK.finditer(body))
    done, cur, partial = {}, None, ""
    for k, m in enumerate(marks):
        seg = body[m.end():marks[k + 1].start() if k + 1 < len(marks) else len(body)].strip()
        complete = k + 1 < len(marks) or bool(tail) or final
        i = int(m.group(1))
        if complete:
            done[i] = None if seg in ("=", "") else seg
        else:
            cur, partial = i, seg
    return done, cur, partial, changes


def revise_paras(texts, evidence=(), model="sonnet", on_live=None, res=None):
    """Paragraphs {n: text} -> ({n: rewritten text, changed ones only}, change log, cost). on_live(done, cur, partial) is called during streaming."""
    joined = "\n\n".join(texts.values())
    res = res or analyze({"paras": [{"i": i, "text": t, "page": 0} for i, t in texts.items()]})
    untraced = trace_numbers(joined, list(evidence)) if evidence else []
    draft = "\n\n".join("[[P%d]] %s" % (i, re.sub(r"\s*\n\s*", " ", t)) for i, t in texts.items())
    prompt = REVISE.format(guide=_guide()[:20000], flags=_flags_text(res), ai_rule=ai_tells.PROMPT_RULE,
                           untraced="\n".join("- %s — %s" % (u["num"], u["context"]) for u in untraced) or "(none)",
                           evidence="\n\n".join(evidence)[:60000] or "(none provided)", draft=draft[:80000])
    last = [0.0]

    def tick(buf):
        if on_live and time.time() - last[0] > 0.25:        # do not parse too often
            last[0] = time.time()
            d, c, part, _ = parse_revised(buf)
            on_live(d, c, part)

    def thinking(n):
        if on_live and time.time() - last[0] > 1.0:
            last[0] = time.time()
            on_live({}, None, "", think=n)
    text, cost = _claude_stream(prompt, model, tick, on_think=thinking)
    done, _, _, changes = parse_revised(text, final=True)
    if not done:
        if len(texts) == 1 and re.search(r"=+\s*REVISED\s*=+", text):     # a single paragraph is accepted without a marker
            body = re.split(r"=+\s*CHANGES\s*=+", re.split(r"=+\s*REVISED\s*=+", text, 1)[1])[0].strip()
            done = {next(iter(texts)): body}
        else:
            raise ManuscriptError("Could not read the rewritten text (unexpected format)")
    if on_live:
        on_live(done, None, "")
    return {i: t for i, t in done.items() if t is not None and i in texts}, changes, cost


def revise_text(draft, evidence=(), model="sonnet"):
    """Manuscript text -> (rewritten text, change log, cost). One claude call with the findings, untraced numbers and writing guide."""
    paras = _md_paras(draft)
    new, changes, cost = revise_paras({i: t for i, t in enumerate(paras)}, evidence, model)
    return "\n\n".join(new.get(i, t) for i, t in enumerate(paras)), changes, cost


def revisable(doc, res):
    """Paragraphs to rewrite: only those counted as sentences (headings, table fragments and references stay as they are)."""
    ok = {p["i"] for p in res["paras"] if p.get("sents") and not p.get("skip")}
    return {d["i"]: d["text"] for d in doc["paras"] if d["i"] in ok}


def revise(path, evidence_paths=(), model="sonnet", on_live=None, doc=None, res=None):
    """Manuscript file -> `_revised.md` and `_changes.md` next to it, with figures before and after."""
    p = pathlib.Path(path)
    doc = doc or extract(p)
    draft = "\n\n".join(d["text"] for d in doc["paras"])
    if p.suffix.lower() != ".md":                           # for PDF and Word, in the report folder rather than next to the original
        OUT.mkdir(parents=True, exist_ok=True)
        p = OUT / ("%s_%s.md" % (datetime.datetime.now().strftime("%y%m%d"), _stem(p)))
    ev = [extract(e)["paras"] for e in evidence_paths]
    ev_text = ["\n\n".join(d["text"] for d in ps) for ps in ev]
    before = res or analyze(doc)
    changed, changes, cost = revise_paras(revisable(doc, before), ev_text, model=model, on_live=on_live, res=before)
    new = "\n\n".join(changed.get(d["i"], d["text"]) for d in doc["paras"])
    after = analyze({"paras": [{"i": d["i"], "text": changed.get(d["i"], d["text"]), "page": d["page"]} for d in doc["paras"]]})
    un_b = trace_numbers(draft, ev_text) if ev_text else []
    un_a = trace_numbers(new, ev_text + [draft]) if ev_text else trace_numbers(new, [draft])   # numbers that are new in the rewritten text
    stem = p.with_suffix("")
    out = pathlib.Path(str(stem) + "_revised.md"); log = pathlib.Path(str(stem) + "_changes.md")
    out.write_text(new + "\n", encoding="utf-8")
    mb, ma = before["metrics"], after["metrics"]
    rows = [("Mean sentence length (words)", mb["avg_sentence"], ma["avg_sentence"]), ("Long-sentence rate", mb["long_rate"], ma["long_rate"]),
            ("Noun stacks per sentence", mb["nounstack_per_sent"], ma["nounstack_per_sent"]), ("Passive rate", mb["passive_rate"], ma["passive_rate"]),
            ("Reading load (Stellabor)", mb["burden"], ma["burden"]),
            ("AI style (per 1,000 words)", mb.get("ai", {}).get("per_1k", "-"), ma.get("ai", {}).get("per_1k", "-")),
            ("Findings", len(before["findings"]), len(after["findings"]))]
    lines = ["# %s: rewrite log (%s)" % (p.name, datetime.datetime.now().strftime("%Y-%m-%d")), "",
             "> Rewritten by claude (%s, no tools) following [[040_Templates/Manuscript writing guide]]. Cost $%.2f. **Apply it only after the authors have checked every line.**" % (model, cost), "",
             "| Measure | Before | After |", "|---|---|---|"] + ["| %s | %s | %s |" % r for r in rows]
    lines += ["", "## Numbers without evidence", "- Before: %d" % len(un_b)] + ["  - `%s` — %s" % (u["num"], u["context"]) for u in un_b[:20]]
    lines += ["- **New numbers in the rewritten text: %d** (should be 0)" % len(un_a)] + ["  - `%s` — %s" % (u["num"], u["context"]) for u in un_a[:20]]
    lines += ["", "## What changed", changes]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"revised": _rel(out), "log": _rel(log), "before": mb, "after": ma, "new_numbers": un_a, "untraced_before": un_b,
            "cost": cost, "changed": changed}


# ───────────────────────── 5. Report ─────────────────────────
def _bar(v, hi):
    n = max(0, min(10, round(10 * v / hi))) if hi else 0
    return "█" * n + "·" * (10 - n)


AI_NOTE = ("This does not say an AI wrote it. It counts words that LLMs use far more often than people (Kobak et al., Sci Adv 2025; Liang et al., 2024) "
           "and structures (participle tails, Reinhart et al., PNAS 2025). For reference, 19 papers published before 2022 scored "
           "0-0.40 per 1,000 words (median 0) with no 'AI-style cluster' warning; 24 papers from 2024 on had a median of 0.22, "
           "with some machine-learning papers at 1.0-2.6. Technical terms such as 'pivotal trial' are not counted.")


def report_md(name, doc, res, llm=None, src_rel=""):
    m, today = res["metrics"], datetime.datetime.now()
    lines = ["---", "type: deliverable", "version: v1.0", "updated: %s" % today.strftime("%Y-%m-%d"), "status: Draft",
             "owner: QA Team · Stellabor manuscript check", 'file: "%s"' % src_rel, "tags: [deliverable, manuscript-check, readability]", "---",
             "# %s: manuscript check %s" % (name, today.strftime("%Y-%m-%d")), "",
             "> Findings from the rule checker (fully local) + %s. The figures show tendencies, not a verdict." %
             ("Claude mock review (standard of a top general journal)" if llm else "rule checks only (no LLM review)"), ""]
    lines += ["## At a glance", "", "| Measure | Value | |", "|---|---|---|",
              "| Length | %d words · %d sentences · %d paragraphs |  |" % (m["words"], m["sentences"], m["paras"]),
              "| Mean sentence length | %.1f words | `%s` |" % (m["avg_sentence"], _bar(m["avg_sentence"], 40)),
              "| Long sentences (32+ words) | %.0f%% | `%s` |" % (100 * m["long_rate"], _bar(m["long_rate"], 0.4)),
              "| Passive voice | %.0f%% | `%s` |" % (100 * m["passive_rate"], _bar(m["passive_rate"], 0.6)),
              "| Noun stacks | %.2f per sentence | `%s` |" % (m["nounstack_per_sent"], _bar(m["nounstack_per_sent"], 0.3)),
              "| Flesch Reading Ease | %.1f | lower is harder (0-30 = 'very difficult' on Flesch's scale) |" % m["flesch"],
              "| Flesch-Kincaid grade | %.1f | |" % m["fk_grade"],
              "| **Reading load (Stellabor)** | **%d / 100** | `%s` |" % (m["burden"], _bar(m["burden"], 100)), "",
              "> Reading load: %s" % BURDEN, ""]
    if m.get("ai"):
        a = m["ai"]
        band = ("within the range of papers published before LLMs" if a["per_1k"] < 0.5 else "somewhat high" if a["per_1k"] < 1.0 else "high")
        lines += ["### AI-style warnings (not a verdict)", "", "| Measure | Value | |", "|---|---|---|",
                  "| Excess words + stock phrases + participle tails | **%.2f** per 1,000 words (%d · %d · %d) | %s |" % (a["per_1k"], a["markers"], a["stock"], a["tails"], band),
                  "| Ten common excess words (across, crucial, notably ...) | %.1f per 1,000 words | %s |" % (a["common_per_1k"], "somewhat high" if a["common_per_1k"] > 5 else ""),
                  "| Leftover chat or tool text | %d | %s |" % (a["leak"], "**must be removed**" if a["leak"] else ""), "",
                  "> %s" % AI_NOTE, ""]
    lines += ["## What was found, and how often", "", "| Item | Count | Severity |", "|---|---|---|"]
    for c in summary(res["findings"]):
        lines.append("| %s | %d | %s |" % (c["kind"], c["n"], {"bad": "🔴", "warn": "🟡", "info": "🔵"}[c["sev"]]))
    lines.append("")
    order = sorted(res["findings"], key=lambda g: (-SEV[g["sev"]], g["para"], g["sent"]))
    lines += ["## By sentence (the 60 most serious)", ""]
    for g in order[:60]:
        where = ("p.%d · " % g["page"]) if g["page"] else ""
        lines += ["**%s %s** — %s%s" % ({"bad": "🔴", "warn": "🟡", "info": "🔵"}[g["sev"]], g["kind"], where, g["msg"]),
                  "> %s" % re.sub(r"\s+", " ", g["text"])[:300], "", "→ %s" % g["hint"], ""]
    if len(order) > 60:
        lines.append("... and %d more." % (len(order) - 60))
    if llm and llm.get("text"):
        lines += ["", "---", "", "# Claude mock review (simulated; not a publication decision)", ""]
        if llm.get("truncated"):
            lines.append("> ⚠ The manuscript was too long, so only the first part was reviewed. Run the rest separately.\n")
        lines.append(llm["text"])
    lines += ["", "---", "", "## For the reader", "- The rule checker matches patterns and does not parse grammar. **Some findings are wrong**, so judge each one before changing anything.",
              "- The thresholds (32 words and so on) are Stellabor's own, not a journal standard.",
              "- Check the original papers before relying on the reasoning behind the rules."]
    return "\n".join(lines)


# ───────────────────────── 6. All in one ─────────────────────────
def _stem(p):
    """For report names: removes the upload prefix YYMMDD_HHMMSS_ so the date does not appear twice."""
    return re.sub(r"^\d{6}_\d{6}_", "", _safe(pathlib.Path(p).stem))[:60] or "manuscript"


def _safe(name):
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "manuscript"


def _rel(p):
    try:
        return pathlib.Path(p).resolve().relative_to(VAULT).as_posix()
    except ValueError:
        return pathlib.Path(p).name


def _write(path, doc, res, rep, err, cost, out_dir=None):
    p = pathlib.Path(path)
    out = pathlib.Path(out_dir or OUT); out.mkdir(parents=True, exist_ok=True)
    stem = _stem(p)
    md = report_md(stem, doc, res, rep, _rel(p))
    if err:
        md += "\n\n> ⚠ The Claude review could not be done: %s\n" % err
    f = out / ("%s_%s_check.md" % (datetime.datetime.now().strftime("%y%m%d"), stem))
    f.write_text(md, encoding="utf-8")
    return {"report": _rel(f), "metrics": res["metrics"], "summary": summary(res["findings"]),
            "findings": res["findings"][:400], "paras": res["paras"], "cost": cost, "llm_error": err,
            "kind": doc["kind"], "source": _rel(p), "llm": bool(rep and rep.get("text"))}


def review(path, llm=True, model="sonnet", out_dir=None):
    """One manuscript -> a report file (synchronous). Returns {"report", "metrics", "summary", "findings", "cost", "llm_error"}."""
    doc = extract(path)
    res = analyze(doc)
    rep, err, cost = None, "", 0.0
    if llm:
        try:
            rep = llm_review(doc, res, model=model)
            cost = rep.get("cost", 0.0)
        except ManuscriptError as exc:
            err = str(exc)
    return _write(path, doc, res, rep, err, cost, out_dir)


def save_upload(filename, data):
    """A file uploaded from the dashboard -> 020_Papers/originals/_manuscripts/ (not in git). Returns the path."""
    ext = pathlib.Path(filename or "").suffix.lower()
    if ext not in EXTS:
        raise ManuscriptError("Only PDF, Word (.docx), Markdown and txt files are supported")
    if len(data) > MAX_BYTES:
        raise ManuscriptError("The file is too large (over 40 MB)")
    SRC.mkdir(parents=True, exist_ok=True)
    name = "%s_%s%s" % (datetime.datetime.now().strftime("%y%m%d_%H%M%S"), _safe(pathlib.Path(filename).stem)[:60], ext)
    p = SRC / name
    p.write_bytes(data)
    return p


# ───────────────────────── 7. Background jobs (for the dashboard) ─────────────────────────
_jobs = {}
_jobs_lock = threading.Lock()


AGENT = "Manuscript Spider"          # member name in agents.json (QA Team); used in the activity log and the Stellabor Brain


def start(path, llm=True, model="sonnet", rewrite=False, notify=None):
    """Starts a check in a new thread -> job id; progress through job(id). rewrite=True also creates a rewritten manuscript (_revised.md).
    notify(state, text, pct) reports the spider's state to the dashboard: working, done or error."""
    def tell(state, text, pct=None):
        if notify:
            try:
                notify(state, text, pct)
            except Exception:
                pass                                        # a failed notification must not stop the check
    jid = "m" + secrets.token_hex(5)
    with _jobs_lock:
        for k in [k for k, v in _jobs.items() if v["state"] in ("done", "error") and time.time() - v["at"] > 3600]:
            _jobs.pop(k, None)                              # results older than an hour are cleared
        _jobs[jid] = {"state": "running", "step": "Opening the manuscript", "pct": 5, "at": time.time(),
                      "name": pathlib.Path(path).name, "result": None, "error": "",
                      "doc": None, "early": None, "live": {}, "seq": 0, "cur": None, "rewrite": bool(rewrite)}

    def run():
        def step(msg, pct=None, **kw):
            with _jobs_lock:
                if jid in _jobs:
                    _jobs[jid].update(step=msg, at=time.time(), **kw)
                    if pct is not None:
                        _jobs[jid]["pct"] = pct
            tell("working", msg, pct)

        def on_live(done, cur, partial, think=0):
            """As rewritten text arrives, seq goes up only for changed paragraphs so the screen redraws just those."""
            with _jobs_lock:
                j = _jobs.get(jid)
                if not j:
                    return
                if think:                                   # not writing yet: reading the manuscript and deciding what to change
                    j["think"] = think
                    j["step"] = "Claude is reading the manuscript and deciding what to change (%s characters of thinking)" % format(think, ",")
                    return
                live = j["live"]
                for i, t in done.items():
                    old = live.get(i)
                    if not old or not old["done"] or old["new"] != t:
                        j["seq"] += 1; live[i] = {"new": t, "done": True, "seq": j["seq"]}
                if cur is not None:
                    v = live.get(cur) or {}
                    if v.get("new") != partial or v.get("done"):
                        j["seq"] += 1; live[cur] = {"new": partial, "done": False, "seq": j["seq"]}
                j["cur"] = cur
                n = len(done); tot = j.get("units") or 1
                j["step"] = "Rewriting with the writing guide: %d/%d paragraphs" % (n, tot)
                j["pct"] = max(j["pct"], min(95, 40 + int(55 * n / tot)))
        try:
            step("Extracting text", 15)
            doc = extract(path)
            step("Counting sentences (%d paragraphs)" % len(doc["paras"]), 25, doc=doc["paras"])
            res = analyze(doc)
            step("Rule checks finished", 35, early={"metrics": res["metrics"], "summary": summary(res["findings"]),
                                           "findings": res["findings"][:400], "paras": res["paras"]})
            rv, rv_err = {}, ""

            def do_revise():
                nonlocal rv, rv_err
                try:
                    rv = revise(path, (), model=model, on_live=on_live, doc=doc, res=res)
                except ManuscriptError as exc:
                    rv_err = str(exc)
            th = None
            if rewrite:                                     # rewriting and mock review run together (a few minutes each)
                with _jobs_lock:
                    _jobs[jid]["units"] = len(revisable(doc, res))
                th = threading.Thread(target=do_revise, daemon=True); th.start()
            rep, err, cost = None, "", 0.0
            if llm:
                if not rewrite:
                    step("Claude mock review in progress (takes a few minutes)", 55)
                try:
                    rep = llm_review(doc, res, model=model); cost = rep.get("cost", 0.0)
                except ManuscriptError as exc:
                    err = str(exc)
            if th:
                th.join()
            step("Writing the report", 97)
            out = _write(path, doc, res, rep, err, cost)
            if rewrite:
                if rv:
                    out.update(revised=rv["revised"], revise_log=rv["log"], new_numbers=rv["new_numbers"],
                               burden_after=rv["after"]["burden"], cost=out["cost"] + rv["cost"],
                               changed={str(k): v for k, v in rv["changed"].items()})
                else:
                    out["revise_error"] = rv_err or "Rewriting failed"
            with _jobs_lock:
                _jobs[jid].update(state="done", step="Finished", pct=100, result=out, at=time.time(), cur=None)
            m = out["metrics"]
            tell("done", "Finished: %s · Reading load %s%s · %d findings%s%s" % (
                pathlib.Path(path).name, m["burden"], (" → %s" % out["burden_after"]) if out.get("burden_after") is not None else "",
                len(out.get("findings", [])),
                (" · %d new numbers" % len(out["new_numbers"])) if rewrite and "new_numbers" in out else "",
                (" · $%.2f" % out["cost"]) if out.get("cost") else ""), 100)
        except Exception as exc:
            with _jobs_lock:
                _jobs[jid].update(state="error", error=str(exc)[:300], pct=100, at=time.time())
            tell("error", "Failed: %s" % str(exc)[:200], 100)
    threading.Thread(target=run, daemon=True, name="manuscript-%s" % jid).start()
    return jid


def job(jid, since=0, with_doc=False):
    """Progress. Sends only paragraphs changed after since (live), and the manuscript text (doc) only on request, because it is polled every second."""
    with _jobs_lock:
        j = _jobs.get(str(jid))
        if not j:
            return {"state": "unknown", "error": "This job has finished or does not exist"}
        out = {k: v for k, v in j.items() if k not in ("doc", "live")}
        out["live"] = {str(i): v for i, v in j["live"].items() if v["seq"] > since}
        out["has_doc"] = j["doc"] is not None
        if with_doc and j["doc"] is not None:
            out["doc"] = j["doc"]
        return out


def recent(n=12):
    """List of recent reports."""
    if not OUT.exists():
        return []
    fs = sorted((f for f in OUT.glob("*_check.md")), key=lambda f: f.stat().st_mtime, reverse=True)[:n]
    return [{"name": f.stem, "path": _rel(f), "at": f.stat().st_mtime} for f in fs]


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 2:
        print("usage: py stellabor_manuscript.py <manuscript.pdf|docx|md> [--no-llm] [--model sonnet] [--trace evidence1 evidence2 ...] [--revise]")
        raise SystemExit(2)
    args = sys.argv[1:]
    mdl = args[args.index("--model") + 1] if "--model" in args else "sonnet"
    ev = []
    if "--trace" in args:
        for a in args[args.index("--trace") + 1:]:
            if a.startswith("--"):
                break
            ev.append(a)
    if "--revise" in args:
        r = revise(args[0], ev, model=mdl)
        print(json.dumps({"revised": r["revised"], "log": r["log"], "burden": [r["before"]["burden"], r["after"]["burden"]],
                          "new_numbers": r["new_numbers"], "cost": r["cost"]}, ensure_ascii=False, indent=2))
        raise SystemExit(0)
    r = review(args[0], llm="--no-llm" not in args, model=mdl)
    out = {k: r[k] for k in ("report", "metrics", "summary", "cost", "llm_error")}
    if ev:
        doc = extract(args[0])
        out["untraced_numbers"] = trace_numbers("\n\n".join(d["text"] for d in doc["paras"]),
                                                ["\n\n".join(d["text"] for d in extract(e)["paras"]) for e in ev])
    print(json.dumps(out, ensure_ascii=False, indent=2))
