# Specialist architectures

Each specialist has its own diagram. These are separate subgraphs selected by the parent
LangGraph; they are not one combined agent.

| Specialist | Architecture |
| --- | --- |
| Correctness | [correctness.svg](./correctness.svg) |
| Syntax | [syntax.svg](./syntax.svg) |
| Security | [security.svg](./security.svg) |
| Test coverage | [tests.svg](./tests.svg) |
| Performance | [performance.svg](./performance.svg) |
| Code fixer | [code-fixer.svg](./code-fixer.svg) |

Every reviewer receives `SpecialistReviewState`, loads bounded file context, and returns validated
`Finding` objects to the parent reducer. They run as asynchronous LangGraph tasks, not dedicated
operating-system threads.
