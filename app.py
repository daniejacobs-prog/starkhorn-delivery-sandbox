"""Trivial sandbox application."""


def greet(name: str) -> str:
    return f"Hello, {name}!"


def multiply(a: int, b: int) -> int:
    """Multiply two integers.

    Args:
        a: The first integer.
        b: The second integer.

    Returns:
        The product of a and b.
    """
    return a * b


if __name__ == "__main__":
    print(greet("Starkhorn"))
