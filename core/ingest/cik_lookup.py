"""SEC's complete name -> CIK list (current and former names of every EDGAR filer).

https://www.sec.gov/Archives/edgar/cik-lookup-data.txt, lines of `NAME:CIK:`.
More complete than the browse-edgar search, which drops some companies and
fails on punctuation. Cached under data/raw/.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from core.ingest.edgar import EdgarClient
from core.names import LEGAL, _words, names_match, similarity, tokens

URL = "https://www.sec.gov/Archives/edgar/cik-lookup-data.txt"


def parse_lookup(text: str) -> list[tuple[str, int]]:
    out = []
    for line in text.splitlines():
        name, sep, rest = line.rstrip().rstrip(":").rpartition(":")
        if sep and rest.isdigit() and name.strip():
            out.append((name.strip(), int(rest)))
    return out


class NameIndex:
    def __init__(self, entries: list[tuple[str, int]]):
        self._entries = entries
        self._by_token: dict[str, list[int]] = defaultdict(list)
        for i, (name, _) in enumerate(entries):
            for t in tokens(name):
                self._by_token[t].append(i)

    def lookup(self, name: str, limit: int = 25) -> list[tuple[int, str]]:
        """CIKs whose EDGAR name contains every distinctive token of `name` and passes names_match."""
        q = tokens(name)
        if not q:
            return []
        lists = sorted((self._by_token.get(t, []) for t in q), key=len)
        ids = set(lists[0]).intersection(*lists[1:]) if lists[0] else set()
        best: dict[int, tuple[float, str]] = {}
        for i in ids:
            ename, cik = self._entries[i]
            if names_match({name}, [ename]):
                sim = similarity(name, ename)
                if sim > best.get(cik, (-1.0, ""))[0]:
                    best[cik] = (sim, ename)
        # Closest names first ("BlackRock" -> BLACKROCK INC before the BlackRock funds), and
        # company-like names (with a legal suffix) before people ("HARMAN JOHN").
        def company_like(n: str) -> bool:
            return any(w in LEGAL for w in _words(n))

        ranked = sorted(best.items(), key=lambda kv: (-kv[1][0], not company_like(kv[1][1]), kv[0]))
        return [(cik, ename) for cik, (_, ename) in ranked[:limit]]


async def load_index(client: EdgarClient, cache: Path) -> NameIndex:
    if not cache.exists():
        text = await client.get_text(URL)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(text)
    return NameIndex(parse_lookup(cache.read_text(errors="replace")))
