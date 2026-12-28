"""AI-style warnings, one of the Manuscript Spider's rule layers (fully local, pattern based).

This is not a verdict that "an AI wrote this". It points at paragraphs where words and structures that language
models use far more often than people pile up. The papers below estimate rates for groups of texts and cannot judge
a single document, so results are reported only as style warnings.

Basis
- Excess style words: Kobak et al., Sci Adv 2025 (doi:10.1126/sciadv.adt3813); Liang et al., arXiv:2403.07183.
- Participle tails (", highlighting ..."): Reinhart et al., PNAS 2025 (doi:10.1073/pnas.2422455122).
- Stock phrases, leftover chat text, dashes: community lists (unslop, stop-slop, vale-ai-tells; Wikipedia "Signs of AI
  writing"), rewritten here rather than copied.
Purpose: better sentences. It is not a tool for hiding AI use; follow your journal's AI disclosure policy separately.
"""
import re

# ── Patterns ──────────────────────────────────────────
# P0 leftover chat text: almost never appears in a human manuscript, so always remove it.
LEAK = re.compile(r"oaicite|utm_source=chatgpt|contentReference\[|\bas an AI (?:language )?model\b|"
                  r"\bas of my (?:last )?knowledge (?:cutoff|update)\b|\[insert [^\]]{1,40}\]|"
                  r"\bI hope this helps\b|^\s*(?:Certainly|Sure)[!,] (?:here|below)", re.I | re.M)

# P1 rare style words: strong excess after LLMs (Kobak, Liang). Warn when two or more share a paragraph.
MARKER = {
    "delve": r"delv(?:e|es|ed|ing)", "underscore": r"underscor(?:e|es|ed|ing)", "showcase": r"showcas(?:e|es|ed|ing)",
    "intricate": r"intricate(?:ly)?", "pivotal": r"pivotal", "meticulous": r"meticulous(?:ly)?",
    "commendable": r"commendabl[ey]", "realm": r"realms?", "tapestry": r"tapestr(?:y|ies)",
    "multifaceted": r"multifaceted", "unveil": r"unveil(?:s|ed|ing)?", "groundbreaking": r"groundbreaking",
    "noteworthy": r"noteworthy", "invaluable": r"invaluable", "garner": r"garner(?:s|ed|ing)?",
    "bolster": r"bolster(?:s|ed|ing)?", "seamless": r"seamless(?:ly)?", "harness": r"harness(?:es|ed|ing)?",
    "elucidate": r"elucidat(?:e|es|ed|ing)", "paramount": r"paramount", "nuanced": r"nuanced",
}
MARKER_RE = re.compile(r"\b(%s)\b" % "|".join(MARKER.values()), re.I)
# Skip technical uses such as "pivotal trial".
MARKER_OK = re.compile(r"\bpivotal\s+(?:trial|trials|study|studies|phase|data|registration)\b", re.I)
# Ten common excess words (Kobak). Each is normal, so only the density per 1,000 words is reported.
COMMON = re.compile(r"\b(across|additionally|comprehensive|crucial|enhanc(?:e|es|ed|ing)|exhibit(?:s|ed|ing)?|"
                    r"insights?|notably|particularly|within)\b", re.I)

# P1 stock phrases, hand-picked. One is enough for a caution.
STOCK = [
    (r"\bit is (?:important|worth|crucial|essential) to (?:note|mention|highlight|emphasi[sz]e)\b", "it is important to note"),
    (r"\bit is worth noting\b", "it is worth noting"),
    (r"\bplays? an? (?:crucial|pivotal|key|vital|critical|significant|important) role\b", "plays a crucial role"),
    (r"\ba testament to\b", "a testament to"),
    (r"\bsh(?:ed|eds|edding) (?:new )?light on\b", "shed light on"),
    (r"\bpav(?:e|es|ed|ing) the way\b", "pave the way"),
    (r"\bin the realm of\b", "in the realm of"),
    (r"\b(?:underscor|highlight)(?:e|es|ed|ing|s)? the (?:importance|need|potential|significance)\b", "highlights the importance"),
    (r"\bholds? (?:great|significant|considerable|immense) promise\b", "holds great promise"),
    (r"\bin today'?s (?:rapidly )?(?:evolving|changing)?\s*\w+", "in today's …"),
    (r"\bthe (?:ever-)?evolving landscape of\b", "evolving landscape of"),
    (r"\ba (?:deeper|more nuanced|comprehensive) understanding of\b", "a deeper understanding of"),
    (r"\bnavigat(?:e|es|ed|ing) the complexit(?:y|ies)\b", "navigate the complexities"),
    (r"\bserves? as a (?:cornerstone|testament|catalyst)\b", "serves as a cornerstone"),
    (r"\bin conclusion, (?:this|our) (?:study|work|research) (?:highlights|underscores|demonstrates)\b", "in conclusion, this study highlights"),
]
STOCK_RE = [(re.compile(p, re.I), name) for p, name in STOCK]

# P2 participle tails such as ", highlighting the ..." (Reinhart). Information only.
TAIL = re.compile(r",\s+(highlighting|underscoring|emphasi[sz]ing|showcasing|underlining|reinforcing)\s+(?:the|a|an|its|their|our|how|that)\b", re.I)
NOT_ONLY = re.compile(r"\bnot only\b[^.;]{1,120}\bbut also\b", re.I)
EM_DASH = "—"



def _words(t):
    return re.findall(r"[A-Za-z][A-Za-z'-]*", t)


def markers(text):
    """Rare style words in a paragraph, excluding technical uses."""
    skip = [m.span() for m in MARKER_OK.finditer(text)]
    return [m.group(0) for m in MARKER_RE.finditer(text) if not any(a <= m.start() < b for a, b in skip)]


def check_para(text, para_i, page, lang="en"):
    """One paragraph -> list of findings, in the same shape as stellabor_manuscript (sent=-1 means paragraph level)."""
    out = []

    def add(kind, sev, msg, hint, hit=""):
        out.append({"kind": kind, "sev": sev, "msg": msg, "hint": hint, "hit": hit, "sent": -1,
                    "para": para_i, "page": page, "text": text[:300], "group": "AI style"})

    leak = LEAK.search(text)
    if leak:
        add("Chat leftovers", "bad", "Leftover chat or tool text: '%s'" % leak.group(0)[:40], "This must not stay in a manuscript. Remove it.", leak.group(0))
    mk = markers(text)
    if len(mk) >= 2:
        add("AI-style words", "warn", "%d excess style words in one paragraph: %s" % (len(mk), ", ".join(mk[:6])),
            "Use plain words (delve into: examine; underscore: show; pivotal: key). One is fine; the cluster is the problem.", mk[0])
    stock = [m.group(0) for rx, _ in STOCK_RE for m in rx.finditer(text)]
    for hit in stock[:2]:                                   # People use these too, so a single one is information only.
        add("Stock phrase", "info", "'%s'" % hit, "This adds emphasis without content. Say what matters with a number or evidence, or cut it.", hit)
    tails = TAIL.findall(text)
    if len(mk) + len(stock) + len(tails) >= 3:              # Warn only when they cluster in one paragraph.
        add("AI-style cluster", "warn", "In one paragraph: %d style words, %d stock phrases, %d participle tails" % (len(mk), len(stock), len(tails)),
            "Rewrite the paragraph. Drop the emphasis and state what was shown (numbers, comparisons).")
    if tails:
        add("Participle tail", "info", "trailing ', %s ...' clauses in this paragraph: %d" % (tails[0], len(tails)),
            "The clause tacks on significance. Start a new sentence that says what the result shows, or cut it.", tails[0])
    nd = text.count(EM_DASH)
    if nd >= 3:
        add("Too many dashes", "info", "%d em dashes" % nd, "Use commas, parentheses or a new sentence. En dashes in ranges are not counted.", EM_DASH)
    if len(NOT_ONLY.findall(text)) >= 1:
        add("not only … but also", "info", "'not only … but also'", "Join the two facts plainly (A and B).", "not only")
    return out


def counts(text):
    """Raw counts for density per 1,000 words."""
    return {"words": len(_words(text)), "markers": len(markers(text)), "common": len(COMMON.findall(text)),
            "stock": sum(1 for rx, _ in STOCK_RE for _ in rx.finditer(text)), "tails": len(TAIL.findall(text)),
            "leak": len(LEAK.findall(text))}


def density(c):
    """Rare style words + stock phrases + participle tails per 1,000 words; common excess words separately."""
    w = c["words"] or 1
    return {"per_1k": round(1000 * (c["markers"] + c["stock"] + c["tails"]) / w, 2),
            "common_per_1k": round(1000 * c["common"] / w, 1),
            "markers": c["markers"], "stock": c["stock"], "tails": c["tails"], "leak": c["leak"]}


# Short instruction appended to agent prompts (WRITING_RULE and the rewriting prompt): a cap, not a ban.
PROMPT_RULE = ("Avoid LLM-typical wording: delve, underscore, showcase, intricate, pivotal (except 'pivotal trial'), meticulous, "
               "realm, tapestry, multifaceted, groundbreaking, 'it is important to note', 'plays a crucial role', 'sheds light on', "
               "'paves the way', trailing ', highlighting …' clauses, and em dashes. At most one such word per paragraph. "
               "Do not replace them with forced synonyms, and do not weaken or strengthen hedges, statistics or claims to sound human.")
