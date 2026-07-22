"""Trivial sandbox application."""


def greet(name: str) -> str:
    return f"Hello, {name}!"


def subtract(a: int, b: int) -> int:
    """Return the result of subtracting b from a."""
    return a - b


if __name__ == "__main__":
    print(greet("Starkhorn"))
    print(subtract(5, 3))
