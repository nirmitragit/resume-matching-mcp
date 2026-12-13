"""Tools the matching agent uses. Each one is a plain function so the graph nodes and the tests can call it directly.

Tools:
  extract_requirements(jd)            must-have vs nice-to-have skills and minimum years from a job description
  refine_requirements(req, message)   apply a mid-conversation change ("also need Docker", "drop Java")
  rag_search(query)                   BM25 retrieval over resume lines, used for the first-round screen
  score_candidate(candidate, req)     match breakdown for one candidate (matched / missing skills, years)
  recommend(breakdown, req)           HIRE / BORDERLINE / NO HIRE, with improvement suggestions
  compare_candidates(ids, req)        head-to-head table for a list of candidates
  explain_difference(a, b, req)       why one candidate scores higher than another
  generate_interview_questions(c, req) screening questions based on strengths and gaps

The agent reaches files only through the filesystem MCP server (filesystem_mcp_server.py), via services.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import resume_store
from resume_store import Candidate
from skills import find_skills

WEIGHTS = {"must": 0.7, "nice": 0.2, "years": 0.1}
BORDERLINE_GAP = 1  # gaps (missing must-haves + short years) allowed before a candidate is a no-hire

_MUST_HEADER = re.compile(r"^\s*(must[- ]have|must|required|requirements?)\b\s*[:\-]?\s*(.*)$", re.IGNORECASE)
_NICE_HEADER = re.compile(r"^\s*(nice[- ]to[- ]have|preferred|bonus|good to have)\b\s*[:\-]?\s*(.*)$", re.IGNORECASE)
_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:years|yrs|year)\b", re.IGNORECASE)
_REMOVE = re.compile(r"\b(drop|remove|without|don'?t need|do not need|no longer|not required|not needed)\b",
                     re.IGNORECASE)
_NICE = re.compile(r"\b(nice[- ]to[- ]have|nice to have|preferred|prefer|bonus|optional|good to have)\b",
                   re.IGNORECASE)
_CLAUSE_SPLIT = re.compile(r",|;|\band also\b|\balso\b|\bplus\b| and ", re.IGNORECASE)


@dataclass
class Requirements:
    must: list[str] = field(default_factory=list)
    nice: list[str] = field(default_factory=list)
    min_years: float | None = None

    def to_dict(self) -> dict:
        return {"must": list(self.must), "nice": list(self.nice), "min_years": self.min_years}

    @classmethod
    def from_dict(cls, data: dict | None) -> "Requirements":
        data = data or {}
        return cls(must=list(data.get("must", [])), nice=list(data.get("nice", [])),
                   min_years=data.get("min_years"))

    def is_empty(self) -> bool:
        return not self.must and not self.nice and self.min_years is None

    def describe(self) -> str:
        parts = []
        if self.must:
            parts.append("must-have: " + ", ".join(self.must))
        if self.nice:
            parts.append("nice-to-have: " + ", ".join(self.nice))
        if self.min_years is not None:
            parts.append(f"at least {self.min_years:g} years")
        return "; ".join(parts) if parts else "no requirements yet"


def _add_unique(items: list[str], new: set[str]) -> list[str]:
    out = list(items)
    for skill in sorted(new):
        if skill not in out:
            out.append(skill)
    return out


def extract_requirements(jd: str) -> Requirements:
    """Split a job description (or a plain request) into must-have and nice-to-have skills and minimum years.

    Lines under a 'Nice to have' / 'Preferred' / 'Bonus' header are nice-to-have. Everything else is must-have,
    which matches how people write a request like 'React and 3+ years experience'.
    """
    req = Requirements()
    mode = "must"
    for line in jd.splitlines():
        content = line
        nice_match = _NICE_HEADER.match(line)
        must_match = _MUST_HEADER.match(line)
        if nice_match:
            mode, content = "nice", nice_match.group(2)
        elif must_match:
            mode, content = "must", must_match.group(2)
        skills = find_skills(content)
        if mode == "nice":
            req.nice = _add_unique(req.nice, skills - set(req.must))
        else:
            req.must = _add_unique(req.must, skills)
    years = [int(m.group(1)) for m in _YEARS.finditer(jd)]
    if years:
        req.min_years = float(max(years))
    req.nice = [s for s in req.nice if s not in req.must]
    return req


def refine_requirements(req: Requirements, message: str) -> tuple[Requirements, list[str]]:
    """Apply a conversational change to the requirements. Returns the new requirements and a list of changes.

    Each clause ('drop Java', 'also need Docker', 'nice to have Kafka', 'at least 5 years') is applied in turn.
    """
    new = Requirements(must=list(req.must), nice=list(req.nice), min_years=req.min_years)
    changes: list[str] = []
    for clause in _CLAUSE_SPLIT.split(message):
        clause = clause.strip()
        if not clause:
            continue
        skills = find_skills(clause)
        years = [int(m.group(1)) for m in _YEARS.finditer(clause)]
        if years:
            value = float(years[0])
            if new.min_years != value:
                changes.append(f"minimum years {_fmt_years(new.min_years)} -> {value:g}")
                new.min_years = value
        for skill in sorted(skills):
            if _REMOVE.search(clause):
                if skill in new.must or skill in new.nice:
                    new.must = [s for s in new.must if s != skill]
                    new.nice = [s for s in new.nice if s != skill]
                    changes.append(f"removed {skill}")
            elif _NICE.search(clause):
                new.must = [s for s in new.must if s != skill]
                if skill not in new.nice:
                    new.nice.append(skill)
                    changes.append(f"{skill} is now nice-to-have")
            else:
                new.nice = [s for s in new.nice if s != skill]
                if skill not in new.must:
                    new.must.append(skill)
                    changes.append(f"added must-have {skill}")
    return new, changes


def _fmt_years(value: float | None) -> str:
    return "none" if value is None else f"{value:g}"


def _years_text(value: float | None) -> str:
    """'1 year', '4 years', or 'no years stated'."""
    if value is None:
        return "no years stated"
    return f"{value:g} year" + ("" if value == 1 else "s")


def rag_search(query: str, limit: int = 10) -> list[dict]:
    """Retrieve the resumes that best match a query. Each result has a score, the candidate id and a snippet."""
    index = resume_store.get_index()
    results = index.search(query, limit=limit)
    for row in results:
        candidate = resume_store.get_candidate(row["candidate_id"])
        row["name"] = candidate.name if candidate else row["candidate_id"]
    return results


def score_candidate(candidate: Candidate, req: Requirements) -> dict:
    """Match breakdown for one candidate. The score is 0-100, weighted over the requirement types that exist."""
    matched_must = [s for s in req.must if s in candidate.skills]
    missing_must = [s for s in req.must if s not in candidate.skills]
    matched_nice = [s for s in req.nice if s in candidate.skills]
    missing_nice = [s for s in req.nice if s not in candidate.skills]
    years = candidate.years
    years_ok = None
    parts: list[tuple[float, float]] = []
    if req.must:
        parts.append((WEIGHTS["must"], len(matched_must) / len(req.must)))
    if req.nice:
        parts.append((WEIGHTS["nice"], len(matched_nice) / len(req.nice)))
    if req.min_years is not None:
        years_ok = years is not None and years >= req.min_years
        parts.append((WEIGHTS["years"], min(1.0, (years or 0) / req.min_years) if req.min_years else 1.0))
    total_weight = sum(w for w, _ in parts)
    score = round(100 * sum(w * r for w, r in parts) / total_weight, 1) if total_weight else 0.0
    return {
        "id": candidate.id,
        "name": candidate.name,
        "score": score,
        "matched_must": matched_must,
        "missing_must": missing_must,
        "matched_nice": matched_nice,
        "missing_nice": missing_nice,
        "years": years,
        "years_ok": years_ok,
        "other_skills": sorted(candidate.skills - set(req.must) - set(req.nice)),
    }


def recommend(breakdown: dict, req: Requirements) -> dict:
    """Final-round decision. HIRE if nothing is missing, BORDERLINE if one gap, otherwise NO HIRE."""
    years_short = req.min_years is not None and not breakdown["years_ok"]
    gaps = len(breakdown["missing_must"]) + (1 if years_short else 0)
    reasons, suggestions = [], []
    if breakdown["matched_must"]:
        reasons.append("Has " + ", ".join(breakdown["matched_must"]))
    if breakdown["missing_must"]:
        reasons.append("Missing " + ", ".join(breakdown["missing_must"]))
    if years_short:
        reasons.append(f"{_years_text(breakdown['years'])}, needs {req.min_years:g}")
    if gaps == 0:
        decision = "HIRE"
    elif gaps <= BORDERLINE_GAP:
        decision = "BORDERLINE"
        for skill in breakdown["missing_must"]:
            suggestions.append(f"Show hands-on {skill} work (a project, course or certificate) to close the gap.")
        if years_short:
            suggestions.append(f"Confirm depth of experience; a structured screen could test the {req.min_years:g}-year bar.")
    else:
        decision = "NO HIRE"
    return {"decision": decision, "reasons": reasons, "suggestions": suggestions}


def compare_candidates(candidate_ids: list[str], req: Requirements) -> dict:
    """Head-to-head table. Rows are candidates in the order given; the first row to score highest is marked."""
    rows = []
    for cid in candidate_ids:
        candidate = resume_store.get_candidate(cid)
        if candidate is None:
            continue
        b = score_candidate(candidate, req)
        rec = recommend(b, req)
        rows.append({**b, "decision": rec["decision"]})
    best = max(rows, key=lambda r: r["score"])["id"] if rows else None
    return {"rows": rows, "best_id": best, "requirements": req.to_dict()}


def explain_difference(a: dict, b: dict, req: Requirements) -> str:
    """Plain-language reason why candidate a ranks above (or below) candidate b. Inputs are score_candidate dicts."""
    if a["score"] == b["score"]:
        return _explain_tie(a, b, req)
    hi, lo = (a, b) if a["score"] >= b["score"] else (b, a)
    reasons = []
    only_hi = [s for s in hi["matched_must"] + hi["matched_nice"] if s not in lo["matched_must"] + lo["matched_nice"]]
    if only_hi:
        reasons.append(f"{hi['name']} has {', '.join(only_hi)} which {lo['name']} lacks")
    lo_missing_must = [s for s in lo["missing_must"] if s in hi["matched_must"]]
    if lo_missing_must and not only_hi:
        reasons.append(f"{lo['name']} is missing {', '.join(lo_missing_must)}")
    if hi["years"] is not None and lo["years"] is not None and hi["years"] != lo["years"]:
        reasons.append(f"{hi['name']} has {_years_text(hi['years'])} against {lo['name']}'s {_years_text(lo['years'])}")
    detail = "; ".join(reasons) if reasons else "their skill sets are otherwise similar"
    return f"{hi['name']} ranks higher ({hi['score']:g} vs {lo['score']:g}) because {detail}."


def _explain_tie(a: dict, b: dict, req: Requirements) -> str:
    """Both candidates meet the requirements equally, so say what separates them and how the shortlist ordered them."""
    text = f"{a['name']} and {b['name']} tie at {a['score']:g} on the requirements."
    diffs = []
    if a["years"] is not None and b["years"] is not None and a["years"] != b["years"]:
        diffs.append(f"{a['name']} has {_years_text(a['years'])} and {b['name']} has {_years_text(b['years'])}")
    a_extra = [s for s in a.get("other_skills", []) if s not in b.get("other_skills", [])]
    b_extra = [s for s in b.get("other_skills", []) if s not in a.get("other_skills", [])]
    if a_extra:
        diffs.append(f"{a['name']} also lists {', '.join(a_extra[:4])}")
    if b_extra:
        diffs.append(f"{b['name']} also lists {', '.join(b_extra[:4])}")
    if diffs:
        text += " Outside the requirements, " + "; ".join(diffs) + "."
    if "screen_score" in a and "screen_score" in b and a["screen_score"] != b["screen_score"]:
        ahead = a if a["screen_score"] > b["screen_score"] else b
        text += (f" The shortlist puts {ahead['name']} ahead on search relevance "
                 f"(screen score {ahead['screen_score']:g}).")
    return text


def generate_interview_questions(candidate: Candidate, req: Requirements, limit: int = 6) -> list[str]:
    """Screening questions. Probes each must-have the candidate has, asks about each gap, and checks years."""
    breakdown = score_candidate(candidate, req)
    questions = []
    for skill in breakdown["matched_must"]:
        questions.append(f"Walk me through the most complex system where you used {skill}. What would you change?")
    for skill in breakdown["missing_must"]:
        questions.append(f"Your resume doesn't mention {skill}. Have you worked with it, and how quickly could you ramp up?")
    if req.min_years is not None:
        questions.append(f"Describe the work that makes up your {_fmt_years(candidate.years)} years of experience. "
                         f"Which part is most relevant to this role?")
    for skill in breakdown["matched_nice"][:1]:
        questions.append(f"You also list {skill}. How have you used it in production?")
    return questions[:limit]


def strengths_and_gaps(breakdown: dict, req: Requirements) -> tuple[list[str], list[str]]:
    strengths = [f"Strong on {s}" for s in breakdown["matched_must"]]
    strengths += [f"Bonus: {s}" for s in breakdown["matched_nice"]]
    if req.min_years is not None and breakdown["years_ok"]:
        strengths.append(f"Meets the {req.min_years:g}-year minimum")
    gaps = [f"No {s} found" for s in breakdown["missing_must"]]
    gaps += [f"Nice-to-have not shown: {s}" for s in breakdown["missing_nice"]]
    if req.min_years is not None and breakdown["years_ok"] is False:
        gaps.append(f"{_years_text(breakdown['years'])}, below the {req.min_years:g}-year minimum")
    return strengths, gaps
