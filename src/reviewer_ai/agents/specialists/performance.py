from reviewer_ai.agents.specialists.base import SpecialistSpec
from reviewer_ai.domain.models import FindingCategory

SPEC = SpecialistSpec(
    name="performance",
    category=FindingCategory.PERFORMANCE,
    role="precision-first performance reviewer",
    review_rules=(
        "Report only a concrete performance regression introduced by this change.",
        "Explain the input scale, repeated work or blocking path, and expected consequence.",
        "Do not report micro-optimizations or claims without a realistic execution path.",
    ),
)
