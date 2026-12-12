"""Check both composite outputs against the self-test case."""

import os

if __name__ == "__main__":
    actual = f"{os.environ['VERDICT']}/{os.environ['CODE']}"
    expected = os.environ["EXPECTED"]
    if actual != expected:
        raise SystemExit(f"Expected {expected}, received {actual}")
