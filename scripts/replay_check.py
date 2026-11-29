"""Check that an archived report still replays byte for byte under this branch.

This is the property that matters most for scientific integrity: a change to the
search policy must not alter a published series. The archived control-study
reports were written before the policy existed, so they must replay on the frozen
legacy grid.

Usage:
    python scripts/replay_check.py --cache control-fits
"""

import argparse
import json
import sys
from pathlib import Path

from ltd import programs

STUDY = Path(__file__).resolve().parent.parent / "ltd" / "data" / "control-study"
TARGETS = (118327550, 147131974, 279569718, 307490686, 231663901, 358108063)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("control-fits"))
    arguments = parser.parse_args()

    results = {}
    for tic in TARGETS:
        report = json.loads((STUDY / f"tic-{tic}.json").read_text(encoding="utf-8"))
        engine = report.get("engine") or {}
        try:
            programs.reproduce_series(report, arguments.cache)
            results[tic] = {"status": "reproduced",
                            "policy": engine.get("search_policy", "absent (legacy)")}
        except ValueError as error:
            results[tic] = {"status": "mismatch", "reason": str(error)[:300],
                            "policy": engine.get("search_policy", "absent (legacy)")}
        print(tic, results[tic], flush=True)

    reproduced = sum(1 for item in results.values() if item["status"] == "reproduced")
    print(f"{reproduced}/{len(results)} archived reports reproduced byte for byte")
    return 0 if reproduced == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
