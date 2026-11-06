from reviewer_ai.agents.specialists.base import (
    GroqReviewAnalyzer,
    ReviewAnalyzer,
    SpecialistReviewerLimits,
    SpecialistSpec,
    build_specialist_reviewer,
)
from reviewer_ai.agents.specialists.code_fixer import (
    CodeFixAnalyzer,
    CodeFixerLimits,
    CodeFixerOptions,
    GroqCodeFixAnalyzer,
    build_code_fixer,
)
from reviewer_ai.agents.specialists.correctness import (
    SPEC as CORRECTNESS,
    ruff_correctness_findings,
)
from reviewer_ai.agents.specialists.performance import SPEC as PERFORMANCE
from reviewer_ai.agents.specialists.security import SPEC as SECURITY
from reviewer_ai.agents.specialists.syntax import (
    SPEC as SYNTAX,
)
from reviewer_ai.agents.specialists.syntax import (
    SyntaxReviewerOptions,
    build_syntax_reviewer,
)
from reviewer_ai.agents.specialists.test_coverage import SPEC as TESTS
from reviewer_ai.agents.triage import GroqTriageAnalyzer, TriageAnalyzer

SPECIALISTS: dict[str, SpecialistSpec] = {
    spec.name: spec for spec in (CORRECTNESS, SYNTAX, SECURITY, TESTS, PERFORMANCE)
}

__all__ = [
    "CORRECTNESS",
    "PERFORMANCE",
    "SECURITY",
    "SPECIALISTS",
    "SYNTAX",
    "TESTS",
    "CodeFixAnalyzer",
    "CodeFixerLimits",
    "CodeFixerOptions",
    "GroqCodeFixAnalyzer",
    "GroqReviewAnalyzer",
    "GroqTriageAnalyzer",
    "ReviewAnalyzer",
    "SpecialistReviewerLimits",
    "SpecialistSpec",
    "SyntaxReviewerOptions",
    "TriageAnalyzer",
    "build_code_fixer",
    "build_specialist_reviewer",
    "build_syntax_reviewer",
    "ruff_correctness_findings",
]
