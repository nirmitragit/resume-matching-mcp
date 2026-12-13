"""LangGraph matching agent: screens resumes for a job and keeps talking to the recruiter until they are done.

Files are reached only through MCP servers (see docs/state_machine.md): the filesystem server for resumes and
job descriptions, and the decisions server for saving each candidate's decision.

Graph (see docs/state_machine.md for the diagram):

  START -> parse_jd -> extract_requirements -> search_resumes -> rank_candidates -> generate_report
        -> human_feedback --(refine)--> refine_requirements --(changed)--> search_resumes
                          |                       \\--(no change)--> human_feedback
                          |--(question)--> answer_question --> human_feedback
                          \\--(done)--> END

Rounds of screening:
  Round 1  search_resumes    RAG (BM25) plus skill coverage scores all resumes and keeps the top 10.
  Round 2  rank_candidates   deep analysis of those 10: matched and missing skills, years, strengths, gaps.
  Round 3  generate_report   hire / borderline / no-hire decision, improvement suggestions, ranking changes.

The human_feedback node calls interrupt(), so the graph pauses there. The CLI (or a test) resumes it with
Command(resume=text). The thread's state, including the shortlist and requirements, is kept by the checkpointer.
"""

from __future__ import annotations

import operator
import re
from typing import Annotated, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

import agent_tools as tools
import resume_store
import services
from agent_tools import Requirements
from skills import find_skills

SCREEN_SIZE = 10  # round 1 keeps this many resumes
COMPARE_DEFAULT = 3

HELP_TEXT = (
    "You can ask:\n"
    "  - compare the top 3 / compare John and Jane\n"
    "  - why did John rank higher than Jane?\n"
    "  - interview questions for John\n"
    "  - details for John\n"
    "  - change the requirements: 'also need Docker', 'drop Java', 'Kafka is nice to have', 'at least 5 years'\n"
    "  - done (ends the session)"
)


class AgentState(TypedDict, total=False):
    messages: Annotated[list[dict], operator.add]  # conversation history: {"role", "content"}
    jd_text: str                # the job description or request
    requirements: dict          # Requirements.to_dict(): must, nice, min_years
    change_log: list[str]       # changes applied by the last refinement
    screen: list[dict]          # round 1 result: top resumes with screen score and evidence
    shortlist: list[str]        # candidate ids in rank order after round 2
    analysis: dict              # candidate id -> breakdown, strengths, gaps, decision
    previous: dict              # snapshot before a refinement, used to explain ranking changes
    rank_changes: list[str]     # human-readable ranking changes from the last re-rank
    screened_count: int         # how many resumes round 1 looked at
    display: str                # text shown to the user at the feedback prompt
    user_input: str             # the user's latest message
    intent: str                 # classified intent of user_input
    session_id: str             # keys this conversation's rows in the decisions server


# ---------- helpers ----------

def _mentioned(text: str, shortlist: list[str], analysis: dict) -> list[resume_store.Candidate]:
    """Candidates named in the text, in the order they appear. Shortlisted candidates win ties on first names."""
    pool = resume_store.load_candidates()
    ordered_ids = list(shortlist) + [c.id for c in pool if c.id not in shortlist]
    by_id = {c.id: c for c in pool}
    found: list[tuple[int, resume_store.Candidate]] = []
    seen: set[str] = set()
    for cid in ordered_ids:
        c = by_id[cid]
        for needle in (c.name, c.first_name, c.id):
            if not needle:
                continue
            match = re.search(r"(?<!\w)" + re.escape(needle) + r"(?!\w)", text, re.IGNORECASE)
            if match and c.id not in seen:
                seen.add(c.id)
                found.append((match.start(), c))
                break
    return [c for _, c in sorted(found, key=lambda pair: pair[0])]


def _breakdown(candidate: resume_store.Candidate, req: Requirements, analysis: dict) -> dict:
    """Score breakdown for one candidate, with the shortlist's screen score attached when there is one."""
    row = tools.score_candidate(candidate, req)
    if candidate.id in analysis:
        row["screen_score"] = analysis[candidate.id].get("screen_score")
    return row


def classify_intent(text: str, state: AgentState) -> str:
    """Decide what the user wants. Plain rules, so every routing decision is easy to read and test."""
    t = text.strip().lower()
    if not t or t in {"help", "?"}:
        return "help"
    if re.search(r"\b(done|quit|exit|bye|finish|that'?s all)\b", t):
        return "done"
    if re.search(r"\bcompare\b|\bvs\.?\b|side by side|head[- ]to[- ]head", t):
        return "compare"
    if re.search(r"\bwhy\b", t):
        return "why"
    if re.search(r"interview|screening question", t):
        return "questions"
    if re.search(r"\b(saved|decisions?|record)\b", t):
        return "decisions"
    if re.search(r"\b(details?|tell me about|profile|report on)\b", t) and _mentioned(
            text, state.get("shortlist", []), state.get("analysis", {})):
        return "details"
    if (find_skills(text) or re.search(r"\d+\s*\+?\s*years?", t)
            or re.search(r"\b(also|add|need|require|must|drop|remove|nice|prefer|without)\b", t)):
        return "refine"
    return "help"


def _table(rows: list[dict]) -> str:
    header = f"{'#':<3}{'Candidate':<20}{'Score':>7}  {'Decision':<11}{'Matched must-haves':<32}Missing must-haves"
    lines = [header, "-" * len(header)]
    for i, r in enumerate(rows, 1):
        lines.append(f"{i:<3}{r['name'][:19]:<20}{r['score']:>7.1f}  {r['decision']:<11}"
                     f"{', '.join(r['matched_must']) or '-':<32}{', '.join(r['missing_must']) or '-'}")
    return "\n".join(lines)


# ---------- nodes ----------

def parse_jd(state: AgentState) -> dict:
    """Accept the request as text, or a path to a job description file, and read it with the file tools."""
    text = (state.get("jd_text") or "").strip()
    if re.fullmatch(r"[\w ./\\-]+\.(txt|md|pdf|docx)", text):
        result = services.filesystem().call_tool("read_file", filepath=text)
        if result.get("ok"):
            text = result["content"]
        else:
            return {"jd_text": text, "messages": [{"role": "system", "content": result["error"]}]}
    return {"jd_text": text, "messages": [{"role": "user", "content": text}]}


def extract_requirements(state: AgentState) -> dict:
    req = tools.extract_requirements(state["jd_text"])
    return {"requirements": req.to_dict(), "change_log": []}


def search_resumes(state: AgentState) -> dict:
    """Round 1: screen every resume and keep the top SCREEN_SIZE."""
    req = Requirements.from_dict(state.get("requirements"))
    candidates = resume_store.load_candidates()
    if req.is_empty():
        return {"screen": [], "screened_count": len(candidates)}
    query = " ".join(req.must + req.nice) or state["jd_text"]
    # Retrieval score from the RAG index, normalised to 0-1 so it can be blended with skill coverage.
    retrieved = {row["candidate_id"]: row for row in tools.rag_search(query, limit=len(candidates))}
    top_bm25 = max((row["score"] for row in retrieved.values()), default=0) or 1.0
    scored = []
    for c in candidates:
        coverage = tools.score_candidate(c, req)["score"] / 100
        row = retrieved.get(c.id)
        bm25 = (row["score"] / top_bm25) if row else 0.0
        screen_score = round(0.6 * coverage + 0.4 * bm25, 4)
        scored.append({"id": c.id, "name": c.name, "screen_score": screen_score,
                       "evidence": row["evidence"] if row else ""})
    scored.sort(key=lambda r: r["screen_score"], reverse=True)
    return {"screen": scored[:SCREEN_SIZE], "screened_count": len(candidates)}


def rank_candidates(state: AgentState) -> dict:
    """Round 2: deep analysis of the screened candidates."""
    req = Requirements.from_dict(state.get("requirements"))
    analysis = {}
    for entry in state.get("screen", []):
        candidate = resume_store.get_candidate(entry["id"])
        if candidate is None:
            continue
        breakdown = tools.score_candidate(candidate, req)
        strengths, gaps = tools.strengths_and_gaps(breakdown, req)
        analysis[candidate.id] = {**breakdown, "screen_score": entry["screen_score"],
                                  "evidence": entry["evidence"], "strengths": strengths, "gaps": gaps}
    shortlist = sorted(analysis, key=lambda cid: (-analysis[cid]["score"], -analysis[cid]["screen_score"]))
    return {"analysis": analysis, "shortlist": shortlist}


def _ranking_changes(state: AgentState, analysis: dict, shortlist: list[str]) -> list[str]:
    previous = state.get("previous") or {}
    old_list = previous.get("shortlist") or []
    old_analysis = previous.get("analysis") or {}
    if not old_list:
        return []
    old_rank = {cid: i for i, cid in enumerate(old_list, 1)}
    lines = []
    for new_rank, cid in enumerate(shortlist, 1):
        cur = analysis[cid]
        name = cur["name"]
        old = old_analysis.get(cid)
        if cid not in old_rank:
            lines.append(f"{name} entered the top {SCREEN_SIZE} at #{new_rank} (score {cur['score']:g}).")
            continue
        if old_rank[cid] == new_rank:
            continue
        direction = "up" if new_rank < old_rank[cid] else "down"
        why = []
        if old:
            gained = [s for s in cur["matched_must"] + cur["matched_nice"]
                      if s not in old["matched_must"] + old["matched_nice"]]
            lost = [s for s in old["matched_must"] + old["matched_nice"]
                    if s not in cur["matched_must"] + cur["matched_nice"]]
            if gained:
                why.append("now matches " + ", ".join(gained))
            if lost:
                why.append("no longer matches " + ", ".join(lost))
            if old["score"] != cur["score"]:
                why.append(f"score {old['score']:g} -> {cur['score']:g}")
        if not why:
            why.append("the requirements changed")
        lines.append(f"{name} moved {direction} from #{old_rank[cid]} to #{new_rank}: " + "; ".join(why) + ".")
    for cid in old_list:
        if cid not in shortlist:
            lines.append(f"{old_analysis.get(cid, {}).get('name', cid)} dropped out of the top {SCREEN_SIZE}.")
    return lines


def _save_decisions(session_id: str, shortlist: list[str], analysis: dict) -> tuple[int, str]:
    """Write each shortlisted candidate's decision to the decisions server. Returns (saved, error text)."""
    client = services.decisions()
    saved, errors = 0, []
    for cid in shortlist:
        row = analysis[cid]
        reply = client.call_tool("record_decision", session_id=session_id, candidate_id=cid,
                                 candidate_name=row["name"], decision=row["decision"], score=row["score"])
        if reply.get("ok"):
            saved += 1
        else:
            errors.append(reply.get("error", "unknown error"))
    return saved, "; ".join(errors)


def generate_report(state: AgentState) -> dict:
    """Round 3: final hire / borderline / no-hire decision per candidate, and the written report."""
    req = Requirements.from_dict(state.get("requirements"))
    analysis = {cid: dict(row) for cid, row in state.get("analysis", {}).items()}  # do not mutate graph state
    shortlist = state.get("shortlist", [])
    if req.is_empty():
        text = ("I couldn't find any skills or years of experience in that request. "
                "Try something like 'Find me candidates with React and 3+ years experience'.")
        return {"display": text, "rank_changes": [], "previous": {},
                "messages": [{"role": "assistant", "content": text}]}

    for cid in shortlist:
        rec = tools.recommend(analysis[cid], req)
        analysis[cid].update(decision=rec["decision"], reasons=rec["reasons"], suggestions=rec["suggestions"])

    changes = _ranking_changes(state, analysis, shortlist)
    counts = {d: sum(1 for cid in shortlist if analysis[cid]["decision"] == d)
              for d in ("HIRE", "BORDERLINE", "NO HIRE")}
    saved, save_errors = _save_decisions(state.get("session_id", "default"), shortlist, analysis)
    lines = [f"Requirements: {req.describe()}"]
    if state.get("change_log"):
        lines.append("Changed: " + "; ".join(state["change_log"]))
    lines.append(f"Round 1 screened {state.get('screened_count', 0)} resumes and kept the top {len(shortlist)}.")
    lines.append("")
    lines.append(_table([analysis[cid] for cid in shortlist]))
    if changes:
        lines += ["", "Ranking changes:"] + [f"  - {c}" for c in changes]
    lines += ["", "Round 2 and 3 detail:"]
    for rank, cid in enumerate(shortlist, 1):
        a = analysis[cid]
        lines.append(f"\n#{rank} {a['name']} ({cid}): score {a['score']:g}, {a['decision']}")
        lines.append("  Strengths: " + ("; ".join(a["strengths"]) or "none against these requirements"))
        lines.append("  Gaps: " + ("; ".join(a["gaps"]) or "none"))
        if a["decision"] == "BORDERLINE" and a.get("suggestions"):
            lines.append("  To move to HIRE: " + " ".join(a["suggestions"]))
    lines.append(f"\nFinal round: {counts['HIRE']} hire, {counts['BORDERLINE']} borderline, {counts['NO HIRE']} no-hire.")
    lines.append(f"Saved {saved} decisions to the decisions server." + (f" Errors: {save_errors}" if save_errors else ""))
    lines.append("\n" + HELP_TEXT)
    text = "\n".join(lines)
    return {"display": text, "rank_changes": changes, "previous": {},
            "analysis": analysis, "messages": [{"role": "assistant", "content": text}]}


def human_feedback(state: AgentState) -> dict:
    """Pause for the user. The value passed to interrupt() is what they see; the resume value is their reply."""
    reply = interrupt({"display": state.get("display", "")})
    text = str(reply).strip()
    return {"user_input": text, "intent": classify_intent(text, state),
            "messages": [{"role": "user", "content": text}]}


def refine_requirements(state: AgentState) -> dict:
    """Apply a mid-conversation change. Saves the current ranking first so the report can explain what moved."""
    old = Requirements.from_dict(state.get("requirements"))
    new, changes = tools.refine_requirements(old, state.get("user_input", ""))
    previous = {"shortlist": state.get("shortlist", []), "analysis": state.get("analysis", {})}
    if not changes:
        text = "I didn't find a change to make. Try 'also need Docker', 'drop Java' or 'at least 5 years'."
        return {"change_log": [], "display": text, "messages": [{"role": "assistant", "content": text}]}
    return {"requirements": new.to_dict(), "change_log": changes, "previous": previous}


def answer_question(state: AgentState) -> dict:
    """Answer compare, why, interview-question, details and help requests from the current shortlist."""
    text = state.get("user_input", "")
    intent = state.get("intent", "help")
    req = Requirements.from_dict(state.get("requirements"))
    shortlist = state.get("shortlist", [])
    analysis = state.get("analysis", {})
    named = _mentioned(text, shortlist, analysis)

    if intent == "decisions":
        rows = services.decisions().call_tool("list_decisions", session_id=state.get("session_id", "default"))
        saved = rows.get("decisions", [])
        if not rows.get("ok"):
            answer = f"Could not read the decisions server: {rows.get('error')}"
        elif not saved:
            answer = "No decisions are saved for this session yet."
        else:
            answer = "Saved decisions:\n" + "\n".join(
                f"  {r['candidate_name']}: {r['decision']} (score {r['score']:g})" for r in saved)

    elif intent == "compare":
        top = re.search(r"top\s+(\d+)", text, re.IGNORECASE)
        if top or len(named) < 2:
            n = int(top.group(1)) if top else COMPARE_DEFAULT
            ids = shortlist[:n]
        else:
            ids = [c.id for c in named]
        if len(ids) < 2:
            answer = "Name two candidates, or say 'compare the top 3', to get a side-by-side comparison."
        else:
            table = tools.compare_candidates(ids, req)
            rows = table["rows"]
            answer = _table(rows)
            answer += f"\n\nBest overall: {next(r['name'] for r in rows if r['id'] == table['best_id'])}."

    elif intent == "why":
        if len(named) < 2:
            answer = "Name two candidates, for example 'Why did John rank higher than Jane?'."
        else:
            first, second = named[0], named[1]
            a = _breakdown(first, req, analysis)
            b = _breakdown(second, req, analysis)
            # The question may assume the wrong order ("why did John rank higher than Jane" when Jane is ahead).
            if a["score"] >= b["score"]:
                answer = tools.explain_difference(a, b, req)
            else:
                answer = (f"Not quite: {second.name} ranks above {first.name}. "
                          + tools.explain_difference(b, a, req))
            ranks = {cid: i for i, cid in enumerate(shortlist, 1)}
            if first.id in ranks and second.id in ranks:
                answer += (f" In the current ranking {first.name} is #{ranks[first.id]} "
                           f"and {second.name} is #{ranks[second.id]}.")

    elif intent == "questions":
        if not named:
            answer = "Name a candidate, for example 'Interview questions for John'."
        else:
            c = named[0]
            qs = tools.generate_interview_questions(c, req)
            answer = f"Screening questions for {c.name}:\n" + "\n".join(f"  {i}. {q}" for i, q in enumerate(qs, 1))

    elif intent == "details":
        c = named[0]
        if c.id in analysis:
            a = analysis[c.id]
        else:
            a = tools.score_candidate(c, req)
            strengths, gaps = tools.strengths_and_gaps(a, req)
            a.update(strengths=strengths, gaps=gaps)
        answer = (f"{c.name} ({c.id}): score {a['score']:g}"
                  + (f", {a['decision']}" if "decision" in a else "")
                  + f"\n  Skills found: {', '.join(sorted(c.skills)) or 'none'}"
                  + f"\n  Years: {a['years'] if a['years'] is not None else 'not stated'}"
                  + f"\n  Strengths: {'; '.join(a.get('strengths', [])) or 'none'}"
                  + f"\n  Gaps: {'; '.join(a.get('gaps', [])) or 'none'}")

    else:
        answer = HELP_TEXT

    return {"display": answer, "messages": [{"role": "assistant", "content": answer}]}


def refine_or_stop(state: AgentState) -> str:
    return END if state.get("intent") == "done" else (
        "refine_requirements" if state.get("intent") == "refine" else "answer_question")


def route_after_refine(state: AgentState) -> str:
    return "search_resumes" if state.get("change_log") else "human_feedback"


def build_graph(checkpointer=None):
    builder = StateGraph(AgentState)
    builder.add_node("parse_jd", parse_jd)
    builder.add_node("extract_requirements", extract_requirements)
    builder.add_node("search_resumes", search_resumes)
    builder.add_node("rank_candidates", rank_candidates)
    builder.add_node("generate_report", generate_report)
    builder.add_node("human_feedback", human_feedback)
    builder.add_node("refine_requirements", refine_requirements)
    builder.add_node("answer_question", answer_question)

    builder.add_edge(START, "parse_jd")
    builder.add_edge("parse_jd", "extract_requirements")
    builder.add_edge("extract_requirements", "search_resumes")
    builder.add_edge("search_resumes", "rank_candidates")
    builder.add_edge("rank_candidates", "generate_report")
    builder.add_edge("generate_report", "human_feedback")
    builder.add_conditional_edges("human_feedback", refine_or_stop,
                                  ["refine_requirements", "answer_question", END])
    builder.add_conditional_edges("refine_requirements", route_after_refine,
                                  ["search_resumes", "human_feedback"])
    builder.add_edge("answer_question", "human_feedback")
    return builder.compile(checkpointer=checkpointer or MemorySaver())


class MatchingSession:
    """Thin wrapper the CLI and tests use: send() returns what the agent wants the user to read next."""

    def __init__(self, thread_id: str = "default"):
        self.graph = build_graph()
        self.thread_id = thread_id
        self.config = {"configurable": {"thread_id": thread_id}}
        self.started = False

    def send(self, message: str) -> str:
        if not self.started:
            out = self.graph.invoke({"jd_text": message, "session_id": self.thread_id}, self.config)
            self.started = True
        else:
            out = self.graph.invoke(Command(resume=message), self.config)
        interrupts = out.get("__interrupt__") or []
        if interrupts:
            return interrupts[0].value["display"]
        return "Session ended."  # the graph reached END without pausing again

    @property
    def done(self) -> bool:
        return self.started and not self.graph.get_state(self.config).next

    def state(self) -> dict:
        return self.graph.get_state(self.config).values
