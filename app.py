"""Trivial sandbox application."""


def greet(name: str) -> str:
    return f"Hello, {name}!"


def subtract(a: int, b: int) -> int:
    """Subtract b from a.

    Args:
        a: The number to subtract from.
        b: The number to subtract.

    Returns:
        The result of a - b.
    """
    return a - b


if __name__ == "__main__":
    print(greet("Starkhorn"))
    print(subtract(5, 3))
