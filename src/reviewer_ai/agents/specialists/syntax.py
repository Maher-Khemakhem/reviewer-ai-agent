from reviewer_ai.agents.specialists.base import SpecialistSpec
from reviewer_ai.domain.models import FindingCategory

SPEC = SpecialistSpec(
    name="syntax",
    category=FindingCategory.SYNTAX,
    role="language-aware syntax and compilation reviewer",
    review_rules=(
        "Infer the language from the file path and source context.",
        "Report concrete parser, compiler, malformed-expression, and structural syntax errors.",
        "Explain why the changed code cannot parse or compile in that language.",
        "Do not report style, runtime logic, or speculative build-system concerns.",
    ),
)
