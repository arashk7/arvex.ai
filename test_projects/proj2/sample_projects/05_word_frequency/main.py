"""Count word frequencies in deterministic embedded text."""

from collections import Counter
import re


TEXT = """
The quick brown fox jumps over the lazy dog.
The dog watches the fox, and the fox watches the dog.
"""


def word_frequencies(text: str) -> dict[str, int]:
    """Return case-insensitive frequencies for the words in *text*."""
    words = re.findall(r"[A-Za-z]+", text.lower())
    return dict(sorted(Counter(words).items()))


def main() -> None:
    """Print each word and its frequency in deterministic order."""
    for word, count in word_frequencies(TEXT).items():
        print(f"{word}: {count}")


if __name__ == "__main__":
    main()
