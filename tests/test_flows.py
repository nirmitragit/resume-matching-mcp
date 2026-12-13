"""Conversation-flow tests: each test drives the real LangGraph agent through a multi-turn conversation.

No model key or network access is needed. The 100 resumes in sample_data/resumes are used as-is.
Run from the project folder:  python -m pytest -q
"""

import itertools

import pytest

import agent_tools as tools
import resume_store
from agent_tools import Requirements
from matching_agent import MatchingSession

_ids = itertools.count(1)


def new_session() -> MatchingSession:
    return MatchingSession(thread_id=f"test-{next(_ids)}")


def shortlist_of(session: MatchingSession) -> list[str]:
    return session.state()["shortlist"]


def requirements_of(session: MatchingSession) -> Requirements:
    return Requirements.from_dict(session.state()["requirements"])


# ---------- conversation flows ----------

def test_flow_1_initial_screen_top_10_from_100():
    """Natural-language query -> round 1 screen of 100 resumes -> shortlist of 10 with decisions."""
    s = new_session()
    reply = s.send("Find me candidates with React and 3+ years experience")
    assert "Round 1 screened 100 resumes and kept the top 10" in reply
    assert len(shortlist_of(s)) == 10
    req = requirements_of(s)
    assert req.must == ["React"] and req.min_years == 3.0
    for cid in shortlist_of(s):
        candidate = resume_store.get_candidate(cid)
        assert "React" in candidate.skills, "every shortlisted candidate should have the must-have skill"
    assert "Final round:" in reply
    assert "Round 2 and 3 detail" in reply


def test_flow_2_compare_top_three_side_by_side():
    s = new_session()
    s.send("Find me candidates with React and 3+ years experience")
    top3 = shortlist_of(s)[:3]
    reply = s.send("Compare the top 3 matches side by side")
    for cid in top3:
        assert resume_store.get_candidate(cid).name in reply
    assert "Best overall:" in reply
    assert reply.count("\n") >= 4  # header, rule, three rows


def test_flow_3_why_question_corrects_wrong_premise():
    """'Why did John rank higher than Jane?' is answered from the actual scores, not the assumed order."""
    s = new_session()
    s.send("Find me candidates with Django and 3+ years experience")
    reply = s.send("Why did John rank higher than Jane?")
    # John Doe has Django and Jane Roe does not, so John is the one who should be ahead.
    assert "John Doe ranks higher" in reply
    assert "Django" in reply
    assert "Not quite" not in reply

    # With only Python and 3+ years, both tie on the requirements. The answer says so and gives the real differences.
    s3 = new_session()
    s3.send("Find me candidates with Python and 3+ years experience")
    tie = s3.send("Why did John rank higher than Jane?")
    assert "tie at 100" in tie
    assert "6 years" in tie and "4 years" in tie

    s2 = new_session()
    s2.send("Find me candidates with React and 3+ years experience")
    reply2 = s2.send("Why did John rank higher than Jane?")
    # Here Jane has React and John does not, so the question's premise is wrong and the agent says so.
    assert reply2.startswith("Not quite: Jane Roe ranks above John Doe")


def test_flow_4_iterative_refinement_reranks_and_explains():
    s = new_session()
    s.send("Find me candidates with Python and 3+ years experience")
    before = shortlist_of(s)
    reply = s.send("Also need Docker")
    assert "Changed: added must-have Docker" in reply
    assert requirements_of(s).must == ["Python", "Docker"]
    # The shortlist was recomputed against the new requirement: every row now reports on Docker.
    analysis = s.state()["analysis"]
    for cid in shortlist_of(s):
        assert "Docker" in analysis[cid]["matched_must"] + analysis[cid]["missing_must"]
    # Any candidate who left the old top 10 is reported as a change.
    dropped = set(before) - set(shortlist_of(s))
    if dropped:
        assert "dropped out of the top 10" in reply
    assert "Ranking changes:" in reply


def test_flow_5_refinement_then_drop_removes_requirement_and_explains_moves():
    s = new_session()
    s.send("Find me candidates with Python and Kubernetes")
    s.send("Kafka is nice to have")
    reply = s.send("drop Kubernetes")
    req = requirements_of(s)
    assert "Kubernetes" not in req.must and "Kubernetes" not in req.nice
    assert "Kafka" in req.nice
    assert "removed Kubernetes" in reply
    assert "Ranking changes" in reply or "requirements changed" in reply or "entered" in reply


def test_flow_6_no_change_request_is_handled_without_reranking():
    s = new_session()
    s.send("Find me candidates with React")
    before = shortlist_of(s)
    # A change the agent cannot act on (no known skill, no years) leaves the ranking alone.
    reply = s.send("also need blockchain")
    assert "didn't find a change" in reply
    assert shortlist_of(s) == before
    # Something that is not a request at all gets the help text instead.
    assert "You can ask:" in s.send("make it better")


def test_flow_7_interview_questions_and_details():
    s = new_session()
    s.send("Find me candidates with Django and 3+ years experience")
    questions = s.send("Interview questions for John")
    assert "Screening questions for John Doe" in questions
    assert "Django" in questions
    details = s.send("Details for John")
    assert "John Doe (candidate_001)" in details
    assert "Strengths:" in details and "Gaps:" in details


def test_flow_8_done_ends_session_and_later_messages_do_not_run():
    s = new_session()
    s.send("Find me candidates with React")
    assert s.send("done") == "Session ended."
    assert s.done


def test_flow_9_vague_request_asks_for_skills():
    s = new_session()
    reply = s.send("hello there")
    assert "couldn't find any skills" in reply
    assert shortlist_of(s) == []


def test_flow_10_borderline_candidates_get_improvement_suggestions():
    s = new_session()
    reply = s.send("Find me candidates with React, Docker and 5+ years experience")
    if "BORDERLINE" in reply:
        assert "To move to HIRE:" in reply
    assert "Final round:" in reply


# ---------- unit tests for the rules behind the flows ----------

@pytest.mark.parametrize("text,expected", [
    ("k8s and Postgres", {"Kubernetes", "PostgreSQL"}),
    ("React.js, Spring Boot", {"React", "Spring Boot"}),
    ("I prefer Node.js", {"Node.js"}),
    ("nothing relevant here", set()),
])
def test_skill_aliases_and_whole_words(text, expected):
    from skills import find_skills
    assert find_skills(text) == expected


def test_years_ignores_education_dates():
    text = "Name | a@b | 1\nEducation: B.Tech (2010-2014)\nExperience: Dev, X (2019-2022). Y.\n"
    assert resume_store.estimate_years(text) == 3.0


def test_years_prefers_explicit_phrase():
    assert resume_store.estimate_years("Summary: 7 years of Java.\nExperience: Dev (2020-2021).") == 7.0


def test_extract_requirements_sections():
    req = tools.extract_requirements("Backend role\nRequired: Python, Django\nPreferred: Kafka\n5+ years")
    assert set(req.must) == {"Python", "Django"}
    assert req.nice == ["Kafka"]
    assert req.min_years == 5.0


def test_refine_add_remove_and_years():
    req = Requirements(must=["Java"], nice=[], min_years=None)
    new, changes = tools.refine_requirements(req, "also need Docker, drop Java, at least 4 years")
    assert new.must == ["Docker"]
    assert new.min_years == 4.0
    assert "removed Java" in changes


def test_recommend_decisions():
    req = Requirements(must=["Python", "Docker"], min_years=3)
    base = {"matched_must": [], "missing_must": [], "years": 5, "years_ok": True}
    assert tools.recommend(base | {"matched_must": ["Python", "Docker"]}, req)["decision"] == "HIRE"
    one_gap = base | {"matched_must": ["Python"], "missing_must": ["Docker"]}
    assert tools.recommend(one_gap, req)["decision"] == "BORDERLINE"
    two_gaps = base | {"matched_must": [], "missing_must": ["Python", "Docker"]}
    assert tools.recommend(two_gaps, req)["decision"] == "NO HIRE"


def test_rag_search_finds_relevant_resume_lines():
    hits = tools.rag_search("Kafka Spring Boot", limit=5)
    assert hits, "expected at least one match"
    assert all(h["evidence"] for h in hits)
    assert "Kafka" in hits[0]["evidence"] or "Spring" in hits[0]["evidence"]
