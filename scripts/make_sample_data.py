"""Creates 100 fictional resumes in sample_data/resumes/. Run once: python scripts/make_sample_data.py

The output is deterministic (fixed seed), so tests and demo runs see the same candidates every time.
Files alternate between .txt and .docx so both readers get exercised. candidate_001 (John Doe) and
candidate_002 (Jane Roe) are fixed profiles that match the example questions in the brief.
"""

from __future__ import annotations

import random
from pathlib import Path

from docx import Document

OUT = Path(__file__).resolve().parent.parent / "sample_data" / "resumes"
SEED = 42
COUNT = 100

FIXED = {
    1: {
        "name": "John Doe", "email": "john.doe@example.com", "years": 6,
        "summary": "Backend engineer with 6 years of Python experience.",
        "jobs": [("Senior Engineer", "Northwind Logistics", 2021, 2024,
                  "Built Python services with Django and FastAPI on PostgreSQL."),
                 ("Engineer", "Contoso Retail", 2018, 2021,
                  "Python data pipelines on AWS (Lambda, S3). Containerised services with Docker.")],
        "skills": ["Python", "Django", "FastAPI", "PostgreSQL", "AWS", "Docker", "Git"],
    },
    2: {
        "name": "Jane Roe", "email": "jane.roe@example.com", "years": 4,
        "summary": "Full-stack developer, 4 years building React front ends with Python APIs.",
        "jobs": [("Full-stack Developer", "Litware Products", 2021, 2024,
                  "React and TypeScript dashboards backed by Flask services in Python."),
                 ("Developer", "Tailspin Labs", 2020, 2021,
                  "Built internal tools in JavaScript and Python.")],
        "skills": ["React", "TypeScript", "JavaScript", "Python", "Flask", "CSS", "Git"],
    },
}

FIRST = ["Asha", "Rahul", "Priya", "Arjun", "Meera", "Sara", "Vikram", "Neha", "Karan", "Divya", "Imran",
         "Ananya", "Rohan", "Kavya", "Aditya", "Nisha", "Sanjay", "Pooja", "Tariq", "Ishita", "Manish", "Lara",
         "Owen", "Chloe", "Diego", "Mia", "Ethan", "Hana", "Liam", "Zara"]
LAST = ["Menon", "Verma", "Nair", "Das", "Iyer", "Khan", "Patel", "Reddy", "Sharma", "Gupta", "Kapoor", "Mehta",
        "Singh", "Joshi", "Rao", "Bose", "Chopra", "Shah", "Pillai", "Malhotra", "Brooks", "Carter", "Silva",
        "Novak", "Walsh", "Okafor", "Lindqvist", "Haddad"]
COMPANIES = ["Acme Analytics", "Fabrikam Bank", "Adatum Cloud", "Woodgrove AI", "Proseware Labs",
             "Lucerne Studio", "Tailspin Media", "Northwind Logistics", "Contoso Retail", "Margie's Travel",
             "Blue Yonder Health", "Coho Vineyard", "Relecloud", "Wingtip Toys", "Humongous Insurance"]

# Role archetypes: title, skill pool, and a one-line summary template.
ROLES = {
    "backend": ("Backend Engineer", ["Python", "Django", "FastAPI", "Flask", "PostgreSQL", "MySQL", "Redis",
                                     "AWS", "Docker", "REST", "Git"],
                "Backend engineer building APIs and data services."),
    "frontend": ("Frontend Developer", ["React", "TypeScript", "JavaScript", "HTML", "CSS", "Figma", "GraphQL",
                                        "Angular", "Vue", "Git"],
                 "Frontend developer focused on web interfaces."),
    "fullstack": ("Full-stack Developer", ["React", "Node.js", "TypeScript", "MongoDB", "AWS", "Docker", "REST",
                                           "JavaScript", "Git"],
                  "Full-stack developer shipping web products end to end."),
    "java": ("Java Developer", ["Java", "Spring Boot", "Kafka", "Oracle", "Jenkins", "Docker", "SQL", "Git"],
             "Java developer working on banking and enterprise systems."),
    "data": ("Data Scientist", ["Python", "pandas", "scikit-learn", "SQL", "Tableau", "Spark", "AWS"],
             "Data scientist focused on forecasting and experimentation."),
    "ml": ("ML Engineer", ["Python", "PyTorch", "TensorFlow", "OpenCV", "Spark", "MLflow", "Docker", "AWS"],
           "Machine learning engineer working on computer vision and NLP."),
    "devops": ("Platform Engineer", ["Go", "Kubernetes", "Terraform", "Prometheus", "AWS", "Docker", "Python",
                                     "CI/CD", "Git"],
               "Platform engineer running cloud infrastructure."),
}
# Skills from other roles that occasionally show up, so searches are not trivially separable.
NOISE = ["Python", "SQL", "Docker", "AWS", "Git", "Kafka", "Redis", "Kubernetes", "React", "Java"]


def _years_block(rng: random.Random, years: int) -> str:
    # Half the resumes state the total ("N years"), half leave it to the date ranges, so the parser sees both.
    return f"{years} years" if rng.random() < 0.5 else ""


def _generate(index: int, rng: random.Random) -> dict:
    if index in FIXED:
        return FIXED[index]
    role_key = rng.choice(list(ROLES))
    title, pool, summary_base = ROLES[role_key]
    years = rng.randint(0, 12)
    skill_count = rng.randint(4, 7)
    skills = rng.sample(pool, min(skill_count, len(pool)))
    if rng.random() < 0.3:
        extra = rng.choice([s for s in NOISE if s not in skills])
        skills.append(extra)
    name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
    email = name.lower().replace(" ", ".") + "@example.com"
    start = 2025 - max(years, 1)
    mid = start + max(1, years // 2)
    jobs = [(title, rng.choice(COMPANIES), mid, 2025 if rng.random() < 0.7 else 2024,
             f"Worked on {', '.join(skills[:3])}.")]
    if years >= 3:
        jobs.append((rng.choice(["Intern", "Junior Developer", "Analyst"]), rng.choice(COMPANIES), start,
                     mid, f"Early work with {', '.join(skills[-2:])}."))
    summary = f"{summary_base} {years} years of experience." if rng.random() < 0.5 else summary_base
    return {"name": name, "email": email, "years": years, "summary": summary, "jobs": jobs,
            "skills": skills}


def _lines(index: int, profile: dict, rng: random.Random) -> list[str]:
    phone = f"+1 555 {rng.randint(1000, 9999):04d}"
    lines = [f"{profile['name']} | {profile['email']} | {phone}", f"Summary: {profile['summary']}"]
    for title, company, start, end, detail in profile["jobs"]:
        lines.append(f"Experience: {title}, {company} ({start}-{end}). {detail}")
    if profile.get("years") and index not in FIXED and rng.random() < 0.3:
        lines.append(f"Education: B.Tech Computer Science (2016-2020).")
    lines.append(f"Skills: {', '.join(profile['skills'])}")
    return lines


def main() -> None:
    rng = random.Random(SEED)
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("candidate_*"):
        old.unlink()
    for index in range(1, COUNT + 1):
        profile = _generate(index, rng)
        lines = _lines(index, profile, rng)
        stem = f"candidate_{index:03d}"
        if index % 2 == 0:
            doc = Document()
            for line in lines:
                doc.add_paragraph(line)
            doc.save(OUT / f"{stem}.docx")
        else:
            (OUT / f"{stem}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {COUNT} resumes to {OUT}")


if __name__ == "__main__":
    main()
