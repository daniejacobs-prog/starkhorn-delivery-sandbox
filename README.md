# starkhorn-delivery-sandbox

Trivial public sandbox used as a **target repository** for
[starkhorn-agentic-delivery](https://github.com/daniejacobs-prog/starkhorn-agentic-delivery)
walking-skeleton proofs. Issues here labelled `agent:go` are picked up by the
delivery pipeline; resulting PRs are draft, security-gated, and merged only by
a human.

## app.py

- `greet(name: str) -> str` returns a friendly greeting, e.g. `greet("Starkhorn")` -> `"Hello, Starkhorn!"`.
- `subtract(a: int, b: int) -> int` returns `a - b`, e.g. `subtract(5, 3) -> 2`.
