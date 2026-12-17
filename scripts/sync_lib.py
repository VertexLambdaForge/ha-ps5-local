#!/usr/bin/env python3
"""Keep the copy of ps5local bundled in the integration identical to ``src/ps5local``.

HACS installs only ``custom_components/ps5_local/``, so the library must live inside it, and so
must the license (MIT, plus the ISC notice that travels inside the library as
THIRD_PARTY_NOTICES.md). ``src/ps5local`` and ``LICENSE`` are the single source of truth; run
this after editing them.

    python scripts/sync_lib.py          # copy
    python scripts/sync_lib.py --check  # exit 1 if the copy is out of date (used in CI)
"""

from __future__ import annotations

import filecmp
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "ps5local"
DST = ROOT / "custom_components" / "ps5_local" / "ps5local"
LICENSE_SRC = ROOT / "LICENSE"
LICENSE_DST = ROOT / "custom_components" / "ps5_local" / "LICENSE"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info", "__main__.py")


def _files(base: Path) -> dict[str, Path]:
    return {
        str(p.relative_to(base)): p
        for p in sorted(base.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts and p.name not in {"__main__.py"}
    }


def in_sync() -> bool:
    src, dst = _files(SRC), _files(DST) if DST.exists() else {}
    if not LICENSE_DST.exists() or not filecmp.cmp(LICENSE_SRC, LICENSE_DST, shallow=False):
        return False
    return src.keys() == dst.keys() and all(filecmp.cmp(src[k], dst[k], shallow=False) for k in src)


def main() -> int:
    if "--check" in sys.argv:
        if in_sync():
            print("bundled ps5local is up to date")
            return 0
        print("bundled ps5local is OUT OF DATE: run `python scripts/sync_lib.py`", file=sys.stderr)
        return 1
    if DST.exists():
        shutil.rmtree(DST)
    shutil.copytree(SRC, DST, ignore=IGNORE)
    shutil.copyfile(LICENSE_SRC, LICENSE_DST)
    print(f"copied {SRC.relative_to(ROOT)} -> {DST.relative_to(ROOT)} and the LICENSE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
