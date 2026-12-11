#!/usr/bin/env python3
"""Replay a compact snapshot ({"loc/station/port": [status, last_updated], ...}) as if it
had been fetched at a given time. Used once to seed the archive with the hand-collected
snapshots from 2026-12-10 and 2026-12-11.

  python scripts/import_snapshot.py seed/snap_2026-12-10T17-52.json 2026-12-10T17:52:00+01:00
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fetch_endolla import run  # noqa: E402


def to_feed(compact: dict) -> dict:
    locs: dict[str, dict] = {}
    for key, (status, lu) in compact.items():
        loc, st, port = key.split("/")
        station = locs.setdefault(loc, {"id": loc, "stations": {}})["stations"].setdefault(st, {"id": st, "ports": []})
        station["ports"].append({"id": port, "port_status": [{"status": s} for s in status.split("|")], "last_updated": lu})
    return {"gelfs_version": "0.96", "locations": [
        {"id": loc["id"], "stations": list(loc["stations"].values())} for loc in locs.values()]}


if __name__ == "__main__":
    path, at = sys.argv[1], sys.argv[2]
    data_dir = Path(sys.argv[3]) if len(sys.argv) > 3 else Path("data")
    compact = json.loads(Path(path).read_text(encoding="utf-8"))
    sys.exit(run(data_dir, to_feed(compact), 0, 0.0, datetime.fromisoformat(at),
                 fetch_info=False, note=f"seed {Path(path).name}"))
