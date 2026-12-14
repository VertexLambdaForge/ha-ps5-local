#!/usr/bin/env python3
"""Print the CHANGELOG section of one version (used by the release workflow).

    python scripts/release_notes.py 0.1.0

Looks for a heading `## [0.1.0]` (optionally followed by ` - date`) and prints everything up to the
next `## [` heading. Exits 1 if the version has no section or the section is empty.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def section(text: str, version: str) -> str:
    heading = re.compile(rf"^## \[{re.escape(version)}\](?:\s.*)?$", re.MULTILINE)
    match = heading.search(text)
    if match is None:
        return ""
    rest = text[match.end() :]
    following = re.search(r"^## \[", rest, re.MULTILINE)
    return (rest[: following.start()] if following else rest).strip()


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    notes = section(CHANGELOG.read_text(encoding="utf-8"), sys.argv[1])
    if not notes:
        print(
            f"CHANGELOG.md has no (or an empty) section for version {sys.argv[1]}", file=sys.stderr
        )
        return 1
    print(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
