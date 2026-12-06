"""Word-count checker for Markdown submission documents (WS8.2)."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_WORD_RE = re.compile(r"\S+")


def count_words(text: str) -> int:
    """Count whitespace-delimited tokens in text."""
    return len(_WORD_RE.findall(text))


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for scripts/wordcount.py."""
    parser = argparse.ArgumentParser(
        description="Count words in a Markdown file and enforce a maximum limit."
    )
    parser.add_argument("path", type=Path, help="Path to Markdown file.")
    parser.add_argument(
        "--max",
        dest="max_words",
        type=int,
        default=800,
        help="Maximum allowed word count (default: 800).",
    )
    args = parser.parse_args(argv)

    if not args.path.is_file():
        print(f"error: file not found: {args.path}", file=sys.stderr)
        return 2

    words = count_words(args.path.read_text(encoding="utf-8"))
    passed = words <= args.max_words
    status = "PASS" if passed else "FAIL"
    print(f"{words} words (max {args.max_words}): {status}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
