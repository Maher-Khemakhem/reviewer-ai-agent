from typing import Protocol

from langchain_groq import ChatGroq

from reviewer_ai.domain.models import TriageOutput
from reviewer_ai.domain.state import ReviewState
from reviewer_ai.security.untrusted import delimit_untrusted


class TriageAnalyzer(Protocol):
    async def analyze(self, prompt: str) -> TriageOutput: ...


class GroqTriageAnalyzer:
    """Schema-constrained model adapter that selects relevant reviewers."""

    def __init__(self, *, api_key: str, model: str) -> None:
        chat = ChatGroq(
            api_key=api_key,
            model=model,
            temperature=0,
            max_retries=2,
        )
        self._model = chat.with_structured_output(
            TriageOutput,
            method="json_schema",
            strict=True,
        )

    async def analyze(self, prompt: str) -> TriageOutput:
        result = await self._model.ainvoke(prompt)
        if isinstance(result, TriageOutput):
            return result
        return TriageOutput.model_validate(result)


def build_triage_prompt(state: ReviewState, available: set[str]) -> str:
    reviewers = ", ".join(sorted(available))
    return f"""You are the routing agent for a pull-request review.

Select the specialist reviewers that should inspect this change semantically.
Available reviewers: {reviewers}

Rules:
- Select only names from the available reviewers list.
- Select correctness for any change with added source or configuration lines.
- Select syntax for source-like or configuration files.
- Select security when the change could introduce an exploitable weakness.
- Select performance when the change could introduce a runtime or scaling regression.
- Select tests when production behavior changes without an obvious test change.
- Be conservative: uncertainty should select a reviewer, not omit it.
- Return a short rationale for each selected reviewer.

Repository: {state.pr.slug}
Pull request: #{state.pr.number}

{delimit_untrusted("PR_TITLE", (state.metadata.title if state.metadata else "")[:500])}

{delimit_untrusted("PR_DESCRIPTION", (state.metadata.description if state.metadata else "")[:2000])}

{delimit_untrusted("UNIFIED_DIFF", state.diff)}
"""
