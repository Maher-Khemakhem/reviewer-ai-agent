from reviewer_ai.agents.specialists.base import SpecialistSpec
from reviewer_ai.domain.models import FindingCategory

SPEC = SpecialistSpec(
    name="security",
    category=FindingCategory.SECURITY,
    role="precision-first application security reviewer",
    review_rules=(
        "Report only concrete, exploitable security weaknesses introduced by this change.",
        "Identify the attacker-controlled input, trust-boundary failure, and resulting impact.",
        "Do not report generic hardening, defense in depth, or vulnerabilities without a path.",
    ),
)
