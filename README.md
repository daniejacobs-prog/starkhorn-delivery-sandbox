# starkhorn-delivery-sandbox

Trivial public sandbox used as a **target repository** for
[starkhorn-agentic-delivery](https://github.com/daniejacobs-prog/starkhorn-agentic-delivery)
walking-skeleton proofs. Issues here labelled `agent:go` are picked up by the
delivery pipeline; resulting PRs are draft, security-gated, and merged only by
a human.

## Functions

`app.py` provides:

- `greet(name: str) -> str` — returns a greeting for the given name.
- `subtract(a: int, b: int) -> int` — returns the result of `a - b`.
