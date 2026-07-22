"""Trivial sandbox application."""


def greet(name: str) -> str:
    return f"Hello, {name}!"


def divide(a: int, b: int) -> float:
    """Divide a by b and return the floating-point result.

    Raises:
        ZeroDivisionError: If b is 0.
    """
    return a / b


if __name__ == "__main__":
    print(greet("Starkhorn"))
