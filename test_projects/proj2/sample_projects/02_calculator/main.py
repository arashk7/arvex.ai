"""A small, runnable calculator demonstration."""


def add(left: float, right: float) -> float:
    """Return the sum of two numbers."""
    return left + right


def subtract(left: float, right: float) -> float:
    """Return the difference between two numbers."""
    return left - right


def multiply(left: float, right: float) -> float:
    """Return the product of two numbers."""
    return left * right


def divide(left: float, right: float) -> float:
    """Return the quotient of two numbers."""
    if right == 0:
        raise ValueError("cannot divide by zero")
    return left / right


def main() -> None:
    """Print a deterministic set of calculator results."""
    print(f"2 + 3 = {add(2, 3):g}")
    print(f"10 - 4 = {subtract(10, 4):g}")
    print(f"6 * 7 = {multiply(6, 7):g}")
    print(f"20 / 5 = {divide(20, 5):g}")


if __name__ == "__main__":
    main()
