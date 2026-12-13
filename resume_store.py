"""Loads resumes through the file tools, pulls out structured fields, and provides a retrieval (RAG) index.

The index is BM25 over each resume's lines, so the search can return both a ranked list of candidates and the
line that best matches the query as evidence. No embeddings or network access are needed.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import services
from skills import find_skills

RESUME_DIR = "resumes"
RESOURCE_PREFIX = "resume-fs://"  # the filesystem server's resource scheme for files
_TOKEN = re.compile(r"[a-z0-9][a-z0-9+#.\-]*")
_YEARS_PHRASE = re.compile(r"(\d{1,2})\s*\+?\s*(?:years|yrs|year)\b", re.IGNORECASE)
_DATE_RANGE = re.compile(r"\((\d{4})\s*[-–]\s*(\d{4}|present|current)\)", re.IGNORECASE)


@dataclass
class Candidate:
    id: str
    name: str
    path: str
    text: str
    skills: set[str] = field(default_factory=set)
    years: float | None = None
    lines: list[str] = field(default_factory=list)

    @property
    def first_name(self) -> str:
        return self.name.split()[0] if self.name else ""


def estimate_years(text: str) -> float | None:
    """Years of experience. Uses an explicit 'N years' phrase if present, else the span of date ranges."""
    phrases = [int(m.group(1)) for m in _YEARS_PHRASE.finditer(text)]
    if phrases:
        return float(max(phrases))
    # Only job dates count; an education range such as (2016-2020) is not work experience.
    experience = "\n".join(line for line in text.splitlines() if line.lower().startswith("experience"))
    starts, ends = [], []
    for start, end in _DATE_RANGE.findall(experience):
        starts.append(int(start))
        ends.append(date.today().year if not end.isdigit() else int(end))
    if starts:
        return float(max(ends) - min(starts))
    return None


def parse_candidate(path: str, text: str) -> Candidate:
    stem = Path(path).stem
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    name = lines[0].split("|")[0].strip() if lines else stem
    return Candidate(
        id=stem,
        name=name,
        path=path,
        text=text,
        skills=find_skills(text),
        years=estimate_years(text),
        lines=lines,
    )


_candidates: list[Candidate] | None = None


def load_candidates(refresh: bool = False) -> list[Candidate]:
    """Find the resumes through the filesystem server's resource list, then read them in one batch call."""
    global _candidates
    if _candidates is not None and not refresh:
        return _candidates
    client = services.filesystem()
    prefix = RESOURCE_PREFIX + RESUME_DIR + "/"
    paths = [r["uri"][len(RESOURCE_PREFIX):] for r in client.list_resources() if r["uri"].startswith(prefix)]
    result = client.call_tool("batch_process", paths=paths, operation="read")
    candidates = []
    for item in result.get("results", []):
        if item.get("ok"):
            candidates.append(parse_candidate(item["path"], item["content"]))
    candidates.sort(key=lambda c: c.id)
    _candidates = candidates
    return candidates


_index: "BM25Index | None" = None


def get_index() -> "BM25Index":
    """The retrieval index over all resumes, built once."""
    global _index
    if _index is None:
        _index = BM25Index(load_candidates())
    return _index


def get_candidate(candidate_id: str) -> Candidate | None:
    for candidate in load_candidates():
        if candidate.id == candidate_id:
            return candidate
    return None


def resolve_name(query: str, pool: list[Candidate] | None = None) -> Candidate | None:
    """Find a candidate from a name or id typed by the user ('John', 'john doe', 'candidate_007')."""
    text = query.strip().lower()
    pool = pool if pool is not None else load_candidates()
    for c in pool:
        if c.id.lower() == text:
            return c
    matches = [c for c in pool if text and (text == c.name.lower() or text == c.first_name.lower()
                                             or re.search(r"\b" + re.escape(text) + r"\b", c.name.lower()))]
    return matches[0] if len(matches) == 1 else None


class BM25Index:
    """Okapi BM25 over lines. Each document is one line of one resume, so evidence snippets come for free."""

    def __init__(self, candidates: list[Candidate], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs: list[tuple[str, str, Counter]] = []  # (candidate_id, line, term counts)
        for c in candidates:
            for line in c.lines:
                self.docs.append((c.id, line, Counter(_TOKEN.findall(line.lower()))))
        self.avgdl = sum(sum(tf.values()) for _, _, tf in self.docs) / max(len(self.docs), 1)
        df: Counter = Counter()
        for _, _, tf in self.docs:
            df.update(tf.keys())
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Return the best-scoring lines, grouped by candidate: [{candidate_id, score, evidence}]."""
        terms = _TOKEN.findall(query.lower())
        if not terms:
            return []
        totals: Counter = Counter()
        best_line: dict[str, tuple[float, str]] = {}
        unique_terms = set(terms)
        for cid, line, tf in self.docs:
            length = sum(tf.values())
            line_score = 0.0
            for term in unique_terms:
                f = tf.get(term, 0)
                if f:
                    line_score += self.idf.get(term, 0) * f * (self.k1 + 1) / (
                        f + self.k1 * (1 - self.b + self.b * length / self.avgdl))
            if line_score > 0:
                # A candidate's score is the sum of its matching lines, so several relevant lines help.
                totals[cid] += line_score
                if cid not in best_line or line_score > best_line[cid][0]:
                    best_line[cid] = (line_score, line)
        ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)[:limit]
        return [{"candidate_id": cid, "score": round(score, 3), "evidence": best_line[cid][1]}
                for cid, score in ranked]
