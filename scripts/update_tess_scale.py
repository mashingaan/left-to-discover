"""Compare the TESS search-space figures with the NASA Exoplanet Archive.

Only the archive-derived counts can be refreshed automatically. Mission facts
(sectors begun, TIC and CTL sizes, observed light-curve sample) are maintained
by hand from the sources listed in ``ltd/data/tess-scale.json``.

Usage:
    python scripts/update_tess_scale.py           # report differences
    python scripts/update_tess_scale.py --write   # update inputs and the date
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "ltd" / "data" / "tess-scale.json"
TAP = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"

TESS_FACILITY = "Transiting Exoplanet Survey Satellite (TESS)"


def query(adql: str) -> list[dict]:
    url = TAP + "?" + urlencode({"query": adql, "format": "json"})
    with urlopen(url, timeout=60) as response:
        return json.load(response)


def archive_counts() -> dict[str, int]:
    confirmed = query(
        "select count(distinct pl_name) as n from ps "
        f"where default_flag=1 and disc_facility='{TESS_FACILITY}'"
    )[0]["n"]
    all_planets = query("select count(distinct pl_name) as n from ps where default_flag=1")[0]["n"]
    dispositions = {
        row["tfopwg_disp"]: row["n"]
        for row in query("select tfopwg_disp, count(*) as n from toi group by tfopwg_disp")
    }
    hosts = query("select count(distinct tid) as n from toi")[0]["n"]
    total = sum(dispositions.values())
    return {
        "confirmed_planets": confirmed,
        "all_confirmed_planets": all_planets,
        "toi_total": total,
        "toi_hosts": hosts,
        "toi_confirmed": dispositions.get("CP", 0),
        "toi_candidates": dispositions.get("PC", 0),
        "toi_false_positives": dispositions.get("FP", 0),
        "toi_known_planets": dispositions.get("KP", 0),
        "toi_ambiguous": dispositions.get("APC", 0),
        "toi_false_alarms": dispositions.get("FA", 0),
        "toi_unclassified": dispositions.get(None, 0),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write changed values back to the data file")
    args = parser.parse_args()

    data = json.loads(DATA.read_text(encoding="utf-8"))
    current = data["inputs"]
    fresh = archive_counts()

    changed = {key: (current.get(key), value) for key, value in fresh.items() if current.get(key) != value}
    for key, (old, new) in changed.items():
        print(f"{key}: {old} -> {new}")
    if not changed:
        print("Archive counts match the data file.")
        return 0
    if not args.write:
        print("\nRe-run with --write to apply, then review every changed figure against its source.")
        return 0

    current.update(fresh)
    data["updated"] = datetime.now(UTC).date().isoformat()
    DATA.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nUpdated {DATA.relative_to(ROOT)}. Re-read the notes: derived values change with these inputs.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
