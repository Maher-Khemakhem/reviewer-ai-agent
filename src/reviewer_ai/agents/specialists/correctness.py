from reviewer_ai.agents.specialists.base import SpecialistSpec
from reviewer_ai.domain.models import FindingCategory

SPEC = SpecialistSpec(
    name="correctness",
    category=FindingCategory.CORRECTNESS,
    role="precision-first correctness reviewer",
    review_rules=(
        "Report only concrete runtime or logic defects caused by this change.",
        "Explain the exact failing input or execution path and observable consequence.",
        "Do not report style, missing tests, security hardening, or generic advice.",
    ),
)
