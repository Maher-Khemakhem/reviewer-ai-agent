from reviewer_ai.agents.specialists.base import (
    GroqReviewAnalyzer,
    ReviewAnalyzer,
    SpecialistReviewerLimits,
    SpecialistSpec,
    build_specialist_reviewer,
)
from reviewer_ai.agents.specialists.correctness import SPEC as CORRECTNESS
from reviewer_ai.agents.specialists.performance import SPEC as PERFORMANCE
from reviewer_ai.agents.specialists.security import SPEC as SECURITY
from reviewer_ai.agents.specialists.test_coverage import SPEC as TESTS

SPECIALISTS: dict[str, SpecialistSpec] = {
    spec.name: spec for spec in (CORRECTNESS, SECURITY, TESTS, PERFORMANCE)
}

__all__ = [
    "CORRECTNESS",
    "PERFORMANCE",
    "SECURITY",
    "SPECIALISTS",
    "TESTS",
    "GroqReviewAnalyzer",
    "ReviewAnalyzer",
    "SpecialistReviewerLimits",
    "SpecialistSpec",
    "build_specialist_reviewer",
]
