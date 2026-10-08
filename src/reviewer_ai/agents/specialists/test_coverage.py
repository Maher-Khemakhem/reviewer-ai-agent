from reviewer_ai.agents.specialists.base import SpecialistSpec
from reviewer_ai.domain.models import FindingCategory

SPEC = SpecialistSpec(
    name="tests",
    category=FindingCategory.TESTS,
    role="precision-first test coverage reviewer",
    review_rules=(
        "Report only an important changed behavior whose regression is not covered by tests.",
        "Anchor the finding to the added production line that creates the untested behavior.",
        "State the exact test scenario and assertion that is missing; omit broad test advice.",
        "Do not report a runtime defect, exception, or syntax error merely because no test "
        "covers it; those belong to the correctness or syntax reviewer.",
        "The suggested fix must describe a test to add or update, not a production-code fix.",
    ),
)
