"""Company-name normalisation and matching.

Index providers, Wikipedia and EDGAR spell the same company differently:
"Lowe's" / "LOWES COMPANIES INC", "VF Corporation" / "V F CORP",
"IBM" / "INTERNATIONAL BUSINESS MACHINES CORP", "CR Bard" / "BARD C R INC /NJ/".
"""
from __future__ import annotations

import re
import unicodedata

LEGAL = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "companies", "the", "plc", "ltd",
    "limited", "llc", "lp", "nv", "sa", "ag", "se", "de", "nj", "ny", "md", "new", "class",
}
GENERIC = LEGAL | {"holdings", "holding", "group", "and", "of", "trust", "international", "intl", "a", "b", "c"}


def _words(name: str) -> list[str]:
    s = "".join(ch for ch in unicodedata.normalize("NFKD", name) if not unicodedata.combining(ch))  # é -> e
    s = re.sub(r"[^\x00-\x7f]", " ", s).lower().replace("&", " and ")                               # en dash -> space
    s = re.sub(r"\(.*?\)|/[a-z]{2,3}/", " ", s)   # "(Class A)", "/DE/"
    s = re.sub(r"['’`]", "", s)                    # lowe's -> lowes
    s = re.sub(r"[^a-z0-9]+", " ", s)
    words, run = [], []
    for w in s.split():                             # "v f" -> "vf", "c r" -> "cr"
        if len(w) == 1 and w.isalpha():
            run.append(w)
            continue
        if run:
            words.append("".join(run)); run = []
        words.append(w)
    if run:
        words.append("".join(run))
    return words


def tokens(name: str) -> frozenset[str]:
    return frozenset(w for w in _words(name) if w not in GENERIC)


def initials(name: str) -> str | None:
    ws = [w for w in _words(name) if w not in LEGAL and w != "and"]
    return "".join(w[0] for w in ws) if len(ws) >= 2 else None


def similarity(a_name: str, b_name: str) -> float:
    """Jaccard overlap of distinctive tokens, or 1.0 for an acronym match (IBM, GE)."""
    a, b = tokens(a_name), tokens(b_name)
    if not a or not b:
        return 0.0
    ia, ib = initials(a_name), initials(b_name)
    if (ib and ib in a) or (ia and ia in b):
        return 1.0
    return len(a & b) / len(a | b)


def names_match(index_names: set[str] | list[str], edgar_names: list[str]) -> bool | None:
    """True if any index-side name matches any EDGAR name; None if there is no index-side name.

    A match is a Jaccard overlap above 0.5, an acronym, or one name's distinctive tokens
    all appearing in the other ("Amazon" / "AMAZON COM INC"). That last rule also lets
    "WestRock" match "Westrock Coffee Co": names alone can't separate those, so callers
    must also require filing coverage, which is what rules the coffee company out."""
    idx = [n for n in index_names if tokens(n)]
    if not idx:
        return None
    for a in idx:
        for b in edgar_names:
            ta, tb = tokens(a), tokens(b)
            if tb and (similarity(a, b) > 0.5 or ta <= tb or tb <= ta):
                return True
    return False


def full_similarity(a_name: str, b_name: str) -> float:
    """Jaccard over all words except legal suffixes. Breaks ties that `similarity` can't:
    "Harman International" is closer to HARMAN INTERNATIONAL INDUSTRIES than to HANDY & HARMAN."""
    a = {w for w in _words(a_name) if w not in LEGAL and w != "and"}
    b = {w for w in _words(b_name) if w not in LEGAL and w != "and"}
    return len(a & b) / len(a | b) if a and b else 0.0
