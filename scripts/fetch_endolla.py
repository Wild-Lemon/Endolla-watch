#!/usr/bin/env python3
"""Poll the Barcelona Endolla charging-port status feed and store only what changed.

Data source (CC BY 4.0, Ajuntament de Barcelona / B:SM):
  dataset  estat-ports-recarrega-electric  (real-time port status, GELFS 0.96)
  dataset  informacio-punts-recarrega-electric  (station details, monthly copy)

Layout written under DATA_DIR (default: ./data):
  state/latest.json          current status + last_updated of every port (the diff base)
  changes/YYYY-MM-DD.csv     one row per port whose status or last_updated changed
  snapshots/YYYY-MM-DD.json.gz   first raw feed of each day (for recovery / audit)
  info/YYYY-MM.json.gz       station details, once a month
  fetch_log.csv              one row per run (counts by status, number of changes)

Usage:
  python scripts/fetch_endolla.py                 # normal run (network)
  python scripts/fetch_endolla.py --from-file f   # replay a saved feed JSON (tests)
  python scripts/fetch_endolla.py --no-info       # skip the monthly station-info fetch
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

STATUS_URL = (
    "https://opendata-ajuntament.barcelona.cat/data/dataset/"
    "a2bd4c83-d024-4d78-8436-040ef996cf7f/resource/"
    "ada4c823-9566-477d-9362-7b15e7d38189/download"
)
INFO_URL = (
    "https://opendata-ajuntament.barcelona.cat/data/dataset/"
    "8cdafa08-d378-4bf1-aad4-fafffe815940/resource/"
    "9febc26f-d6a7-45f2-8f73-f529ba4da930/download"
)
TZ = ZoneInfo("Europe/Madrid")
NORMAL = {"AVAILABLE", "IN_USE"}
CHANGE_COLUMNS = [
    "fetched_at", "key", "location", "station", "port",
    "event", "prev_status", "status", "prev_last_updated", "last_updated",
]
LOG_COLUMNS = [
    "fetched_at", "ok", "http_status", "elapsed_s", "ports",
    "AVAILABLE", "IN_USE", "OUT_OF_ORDER", "UNAVAILABLE", "UNKNOWN", "RESERVED", "OTHER",
    "abnormal", "changes", "note",
]


def fetch_json(url: str, retries: int = 3, timeout: int = 40):
    """GET a JSON document with simple retries. Returns (data, http_status, elapsed)."""
    import urllib.request
    import urllib.error

    # some portals sit behind a WAF that rejects unknown clients: send browser-like headers
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "en,ca;q=0.8,es;q=0.7",
        "Referer": "https://opendata-ajuntament.barcelona.cat/",
    }
    last_err = None
    for attempt in range(retries):
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")), resp.status, time.time() - t0
        except urllib.error.HTTPError as e:
            last_err = e
            body = e.read(300).decode("utf-8", "replace") if hasattr(e, "read") else ""
            print(f"HTTP {e.code} on attempt {attempt + 1}: {body!r}", file=sys.stderr)
            if 400 <= e.code < 500 and e.code not in (403, 429):
                return None, e.code, time.time() - t0
        except Exception as e:  # network hiccup, timeout, bad JSON
            last_err = e
            print(f"{type(e).__name__} on attempt {attempt + 1}: {e}", file=sys.stderr)
        time.sleep(5 * (attempt + 1))
    return None, getattr(last_err, "code", 0), 0.0


def flatten(feed: dict) -> dict[str, list]:
    """GELFS feed -> {"loc/station/port": [status, last_updated]}."""
    out = {}
    for loc in feed.get("locations", []):
        for st in loc.get("stations", []):
            for p in st.get("ports", []):
                status = "|".join(s.get("status", "") for s in p.get("port_status", [])) or "UNKNOWN"
                out[f"{loc['id']}/{st['id']}/{p['id']}"] = [status, p.get("last_updated", "")]
    return out


def diff(prev: dict, cur: dict) -> list[dict]:
    rows = []
    for key, (status, lu) in cur.items():
        if key not in prev:
            rows.append(dict(key=key, event="new", prev_status="", status=status, prev_last_updated="", last_updated=lu))
            continue
        pstatus, plu = prev[key]
        if pstatus != status:
            rows.append(dict(key=key, event="change", prev_status=pstatus, status=status, prev_last_updated=plu, last_updated=lu))
        elif plu != lu:
            # same status but a new timestamp: the port changed and changed back between two polls
            rows.append(dict(key=key, event="ts_only", prev_status=pstatus, status=status, prev_last_updated=plu, last_updated=lu))
    for key, (pstatus, plu) in prev.items():
        if key not in cur:
            rows.append(dict(key=key, event="removed", prev_status=pstatus, status="", prev_last_updated=plu, last_updated=""))
    return rows


def append_csv(path: Path, columns: list[str], rows: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        if new_file:
            w.writeheader()
        w.writerows(rows)


def status_counts(cur: dict) -> dict:
    c = {k: 0 for k in ["AVAILABLE", "IN_USE", "OUT_OF_ORDER", "UNAVAILABLE", "UNKNOWN", "RESERVED", "OTHER"]}
    for status, _ in cur.values():
        c[status if status in c else "OTHER"] += 1
    c["abnormal"] = sum(1 for s, _ in cur.values() if s not in NORMAL)
    return c


def run(data_dir: Path, feed: dict | None, http_status: int, elapsed: float,
        fetched_at: datetime, fetch_info: bool, note: str = "") -> int:
    state_path = data_dir / "state" / "latest.json"
    prev = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    local_day = fetched_at.astimezone(TZ).strftime("%Y-%m-%d")
    stamp = fetched_at.isoformat(timespec="seconds")

    if feed is None:
        append_csv(data_dir / "fetch_log.csv", LOG_COLUMNS, [dict(
            fetched_at=stamp, ok=0, http_status=http_status, elapsed_s=round(elapsed, 1),
            ports=len(prev), changes=0, note=note or "fetch failed")])
        print(f"{stamp} FETCH FAILED http_status={http_status}", file=sys.stderr)
        return 1

    cur = flatten(feed)
    if len(cur) < 100:  # a truncated or malformed feed must not wipe the state
        append_csv(data_dir / "fetch_log.csv", LOG_COLUMNS, [dict(
            fetched_at=stamp, ok=0, http_status=http_status, elapsed_s=round(elapsed, 1),
            ports=len(cur), changes=0, note="feed too small, ignored")])
        print(f"{stamp} feed too small ({len(cur)} ports), keys={list(feed)[:5]}", file=sys.stderr)
        return 1

    rows = diff(prev, cur)
    for r in rows:
        loc, st, port = r["key"].split("/")
        r.update(fetched_at=stamp, location=loc, station=st, port=port)
    if rows:
        append_csv(data_dir / "changes" / f"{local_day}.csv", CHANGE_COLUMNS, rows)

    snap = data_dir / "snapshots" / f"{local_day}.json.gz"
    if not snap.exists():
        snap.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(snap, "wt", encoding="utf-8") as f:
            json.dump(feed, f, ensure_ascii=False, separators=(",", ":"))

    if fetch_info:
        info_path = data_dir / "info" / f"{local_day[:7]}.json.gz"
        if not info_path.exists():
            info, _, _ = fetch_json(INFO_URL)
            if info:
                info_path.parent.mkdir(parents=True, exist_ok=True)
                with gzip.open(info_path, "wt", encoding="utf-8") as f:
                    json.dump(info, f, ensure_ascii=False, separators=(",", ":"))

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(cur, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    counts = status_counts(cur)
    append_csv(data_dir / "fetch_log.csv", LOG_COLUMNS, [dict(
        fetched_at=stamp, ok=1, http_status=http_status, elapsed_s=round(elapsed, 1),
        ports=len(cur), changes=len(rows), note=note, **counts)])
    print(f"{stamp} ports={len(cur)} abnormal={counts['abnormal']} changes={len(rows)}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "data"))
    ap.add_argument("--from-file", help="replay a saved feed JSON instead of fetching")
    ap.add_argument("--at", help="override fetched_at (ISO 8601), for replays")
    ap.add_argument("--no-info", action="store_true", help="skip the monthly station-info fetch")
    args = ap.parse_args()

    fetched_at = datetime.fromisoformat(args.at) if args.at else datetime.now(timezone.utc)
    if fetched_at.tzinfo is None:
        fetched_at = fetched_at.replace(tzinfo=TZ)

    if args.from_file:
        feed = json.loads(Path(args.from_file).read_text(encoding="utf-8"))
        http_status, elapsed, note = 0, 0.0, f"replay {Path(args.from_file).name}"
    else:
        feed, http_status, elapsed = fetch_json(STATUS_URL)
        note = ""
    sys.exit(run(Path(args.data_dir), feed, http_status, elapsed, fetched_at,
                 fetch_info=not args.no_info and not args.from_file, note=note))


if __name__ == "__main__":
    main()
