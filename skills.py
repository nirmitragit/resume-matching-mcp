"""Skill vocabulary and matching helpers.

A skill is matched as a whole word (case-insensitive) in the resume text. ALIASES maps other spellings to the
canonical skill name, so "k8s" and "Kubernetes" count as the same skill.
"""

from __future__ import annotations

import re

SKILLS = [
    "Python", "Java", "Go", "JavaScript", "TypeScript", "SQL", "C#", "C++", "Scala", "Rust",
    "React", "Angular", "Vue", "HTML", "CSS", "Node.js", "Django", "FastAPI", "Flask", "Spring Boot",
    "PostgreSQL", "MySQL", "MongoDB", "Oracle", "Redis",
    "AWS", "Azure", "GCP", "Docker", "Kubernetes", "Terraform", "Jenkins", "Prometheus", "Kafka", "Spark",
    "pandas", "scikit-learn", "PyTorch", "TensorFlow", "OpenCV", "MLflow", "Tableau", "Figma",
    "Git", "CI/CD", "GraphQL", "REST",
]

ALIASES = {
    "react.js": "React", "reactjs": "React",
    "node": "Node.js", "nodejs": "Node.js",
    "postgres": "PostgreSQL", "k8s": "Kubernetes",
    "springboot": "Spring Boot", "spring": "Spring Boot",
    "amazon web services": "AWS", "ml flow": "MLflow",
    "sklearn": "scikit-learn", "js": "JavaScript", "ts": "TypeScript",
    "golang": "Go", "pytorch": "PyTorch", "cicd": "CI/CD",
}

# Lower-cased surface form -> canonical name, longest first so "spring boot" wins over "spring".
_SURFACE = {s.lower(): s for s in SKILLS}
_SURFACE.update(ALIASES)
_PATTERNS = sorted(_SURFACE.keys(), key=len, reverse=True)


def _pattern_for(surface: str) -> re.Pattern:
    return re.compile(r"(?<![\w+#.])" + re.escape(surface) + r"(?![\w+#])", re.IGNORECASE)


_COMPILED = [(_pattern_for(s), _SURFACE[s]) for s in _PATTERNS]


def find_skills(text: str) -> set[str]:
    """Return the canonical skills mentioned in a piece of text."""
    found: set[str] = set()
    remaining = text
    for pattern, canonical in _COMPILED:
        if pattern.search(remaining):
            found.add(canonical)
            # Blank out the match so a shorter alias cannot count the same words twice.
            remaining = pattern.sub(" ", remaining)
    return found


def canonical_skill(name: str) -> str | None:
    """Map a user-typed skill name to its canonical form, or None if it is not in the vocabulary."""
    key = name.strip().lower()
    if key in _SURFACE:
        return _SURFACE[key]
    for skill in SKILLS:
        if skill.lower() == key:
            return skill
    return None
