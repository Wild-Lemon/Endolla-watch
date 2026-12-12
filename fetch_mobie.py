#!/usr/bin/env python3
"""Poll the Portuguese National Access Point (MOBI.E) real-time charging-point status feed
and store only what changed. Runs fine on GitHub Actions (MOBI.E does not block cloud IPs).

Feed (DATEX II v3, EnergyInfrastructureStatusPublication, ~38 MB, republished every ~5 min):
  https://pgm.mobie.pt/integration/nap/evActualStatus
Static infrastructure (DATEX II v3, ~180 MB, parsed once a month, best effort):
  https://pgm.mobie.pt/integration/nap/evChargingInfra

Layout under DATA_DIR/pt (default ./data/pt):
  state/latest.json            {point_id: [status, price_signature]}
  state/points.json            {point_id: [site_id, station_id]}  (first seen)
  changes/YYYY-MM-DD/HH.csv    one row per point whose status or price changed (plain text,
                               appended each run; hourly files keep git deltas small);
                               columns fetched_at,key,event,prev_status,status,price
  snapshots/YYYY-MM-DD.json.gz first compact state of each day
  info/YYYY-MM.csv.gz          static point table (coordinates, power, connector, operator)
  fetch_log.csv                one row per run

Usage:
  python scripts/fetch_mobie.py                   # normal run
  python scripts/fetch_mobie.py --from-file f.xml # replay a saved feed (tests)
  python scripts/fetch_mobie.py --no-info         # skip the monthly static fetch
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

STATUS_URL = "https://pgm.mobie.pt/integration/nap/evActualStatus"
INFO_URL = "https://pgm.mobie.pt/integration/nap/evChargingInfra"
NORMAL = {"available", "charging", "reserved"}
ABNORMAL = {"outOfOrder", "inoperative", "unknown", "blocked"}
STATUS_KEYS = ["available", "charging", "reserved", "outOfOrder", "inoperative", "unknown", "blocked", "planned", "removed", "other"]
CHANGE_COLUMNS = ["fetched_at", "key", "event", "prev_status", "status", "price"]
# rows are kept short on purpose (~60 bytes): site/station ids live in state/points.json and the
# publication time of each run in fetch_log.csv; price is written only on "new" and "price" rows
LOG_COLUMNS = ["fetched_at", "ok", "http_status", "elapsed_s", "bytes", "publication_time", "points",
               *STATUS_KEYS, "abnormal", "changes_status", "changes_price", "note"]


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def xml_complete(path: Path) -> bool:
    """Cheap truncation check: the closing tag of the root element must appear near the end of the file."""
    import re
    try:
        with path.open("rb") as f:
            head = f.read(4096)
            size = path.stat().st_size
            f.seek(max(0, size - 4096))
            tail = f.read()
    except OSError:
        return False
    m = re.search(rb"<([A-Za-z_][\w.\-]*:)?([A-Za-z_][\w.\-]*)[\s>]", head.replace(b"<?xml", b"  ", 1))
    if not m:
        return False
    root = m.group(2)
    return re.search(rb"</(?:[\w.\-]+:)?" + re.escape(root) + rb"\s*>\s*$", tail) is not None


def download(url: str, dest: Path, timeout: int = 300, retries: int = 2):
    """Stream a large feed to disk. Returns (ok, http_status, elapsed, bytes)."""
    import urllib.request
    import urllib.error

    code = 0
    for attempt in range(retries + 1):
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "endolla-watch/1.0 (research archive)",
                                                       "Accept": "application/xml"})
            with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as f:
                shutil.copyfileobj(resp, f, length=1 << 20)
                code, declared = resp.status, resp.headers.get("Content-Length")
            size = dest.stat().st_size
            # the feed is sometimes cut off mid-file (server regenerating it); treat that as a failed attempt
            if declared and declared.isdigit() and int(declared) != size:
                print(f"truncated on attempt {attempt + 1}: {size} of {declared} bytes", file=sys.stderr)
            elif not xml_complete(dest):
                print(f"incomplete XML on attempt {attempt + 1}: {size} bytes, closing root tag missing", file=sys.stderr)
            else:
                return True, code, time.time() - t0, size
        except urllib.error.HTTPError as e:
            print(f"HTTP {e.code} on attempt {attempt + 1}", file=sys.stderr)
            code = e.code
        except Exception as e:
            print(f"{type(e).__name__} on attempt {attempt + 1}: {e}", file=sys.stderr)
            code = 0
        time.sleep(10)
    return False, code, 0.0, 0


def parse_status(path: Path):
    """Stream-parse the status feed -> (publication_time, {point: [status, price_sig]}, {point: [site, station]})."""
    state, points = {}, {}
    pub = ""
    site = station = point = status = ""
    path_stack: list[str] = []   # local tag names of the open elements
    prices: list[str] = []
    policy = fee = None
    for ev, el in ET.iterparse(str(path), events=("start", "end")):
        tag = local(el.tag)
        if ev == "start":
            path_stack.append(tag)
            if tag == "refillPointStatus":
                point, status, prices = "", "", []
            continue
        path_stack.pop()
        parent = path_stack[-1] if path_stack else ""
        if tag == "publicationTime" and not pub:
            pub = (el.text or "").strip()
        elif tag == "reference":
            rid = el.get("id", "")
            if parent == "energyInfrastructureSiteStatus":
                site = rid
            elif parent == "energyInfrastructureStationStatus":
                station = rid
            elif parent == "refillPointStatus":
                point = rid
        elif tag == "status" and parent == "refillPointStatus":
            status = (el.text or "").strip()
        elif tag == "pricingPolicy":
            policy = (el.text or "").strip()
        elif tag == "minimumDeliveryFee":
            fee = (el.text or "").strip()
        elif tag == "electricEnergyMixOverride":
            prices.append(f"{policy or ''}:{fee or ''}")
            policy = fee = None
        elif tag == "refillPointStatus":
            if point:
                state[point] = [status or "unknown", "|".join(prices)]
                points[point] = [site, station]
            el.clear()
        elif tag in ("energyInfrastructureStationStatus", "energyInfrastructureSiteStatus"):
            el.clear()
    return pub, state, points


def parse_static(path: Path) -> list[dict]:
    """Stream-parse the static table (EnergyInfrastructureTablePublication): one row per refill point.
    Captures site id/name/city/postcode/NUTS/coordinates/operator/lastUpdated, station id, point id,
    EVSE external id, connector types and max power (best effort on connector tags)."""
    rows = []
    stack: list[str] = []
    site = {}
    station_id = ""
    cur = None
    in_operator = False
    for ev, el in ET.iterparse(str(path), events=("start", "end")):
        tag = local(el.tag)
        if ev == "start":
            stack.append(tag)
            if tag == "energyInfrastructureSite":
                site = {"site": el.get("id", ""), "site_name": "", "city": "", "postcode": "", "nuts": "",
                        "lat": "", "lon": "", "operator": "", "operator_id": "", "site_last_updated": ""}
            elif tag == "operator":
                in_operator = True
                site["operator_id"] = el.get("id", "")
            elif tag == "energyInfrastructureStation":
                station_id = el.get("id", "")
            elif tag == "refillPoint":
                cur = {"point": el.get("id", ""), "evse_id": "", "station": station_id, **site,
                       "connectors": [], "max_kw": ""}
            continue
        stack.pop()
        parent = stack[-1] if stack else ""
        text = (el.text or "").strip()
        if cur is None:
            if tag == "value" and parent == "values":
                gp = stack[-2] if len(stack) >= 2 else ""
                if gp == "name" and in_operator and not site.get("operator"):
                    site["operator"] = text
                elif gp == "name" and not in_operator and not site.get("site_name"):
                    site["site_name"] = text
                elif gp == "city":
                    site["city"] = text
            elif tag == "postcode":
                site["postcode"] = text
            elif tag == "nutsCode":
                site["nuts"] = text
            elif tag == "latitude":
                site["lat"] = text
            elif tag == "longitude":
                site["lon"] = text
            elif tag == "lastUpdated" and parent == "energyInfrastructureSite":
                site["site_last_updated"] = text
            elif tag == "operator":
                in_operator = False
        else:
            if tag == "externalIdentifier" and parent == "refillPoint":
                cur["evse_id"] = text
            elif tag == "connectorType":
                cur["connectors"].append(text)
            elif tag in ("maxPowerAtSocket", "maximumPower", "ratedPower", "maxPower"):
                try:
                    v = float(text)
                    kw = v / 1000 if v > 1000 else v
                    cur["max_kw"] = max(float(cur["max_kw"] or 0), kw)
                except ValueError:
                    pass
            elif tag == "refillPoint":
                cur["connectors"] = "|".join(cur["connectors"])
                rows.append(cur)
                cur = None
                el.clear()
        if tag in ("energyInfrastructureStation", "energyInfrastructureSite"):
            el.clear()
    return rows


def append_csv(path: Path, columns: list[str], rows: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def run(data_dir: Path, feed: Path | None, http_status: int, elapsed: float, nbytes: int,
        fetched_at: datetime, fetch_info: bool, note: str = "") -> int:
    d = data_dir / "pt"
    state_path, points_path = d / "state" / "latest.json", d / "state" / "points.json"
    prev = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    known = json.loads(points_path.read_text(encoding="utf-8")) if points_path.exists() else {}
    stamp = fetched_at.isoformat(timespec="seconds")
    day, hour = fetched_at.strftime("%Y-%m-%d"), fetched_at.strftime("%H")

    def log(ok, pub="", cur=None, cs=0, cp=0, n=note):
        counts = {k: 0 for k in STATUS_KEYS}
        if cur:
            for s, _ in cur.values():
                counts[s if s in counts else "other"] += 1
        append_csv(d / "fetch_log.csv", LOG_COLUMNS, [dict(
            fetched_at=stamp, ok=int(ok), http_status=http_status, elapsed_s=round(elapsed, 1), bytes=nbytes,
            publication_time=pub, points=len(cur) if cur else len(prev), **counts,
            abnormal=sum(1 for s, _ in (cur or {}).values() if s in ABNORMAL),
            changes_status=cs, changes_price=cp, note=n)])

    if feed is None:
        log(False, n=note or "fetch failed")
        print(f"{stamp} FETCH FAILED http_status={http_status}", file=sys.stderr)
        return 1
    try:
        pub, cur, pts = parse_status(feed)
    except ET.ParseError as e:
        log(False, n=f"parse error: {e}")
        print(f"{stamp} PARSE ERROR {e}", file=sys.stderr)
        return 2
    if len(cur) < 1000:
        log(False, pub, cur, n="feed too small, ignored")
        print(f"{stamp} feed too small ({len(cur)} points)", file=sys.stderr)
        return 1

    rows = []
    for key, (status, price) in cur.items():
        if key not in prev:
            rows.append(dict(key=key, event="new", prev_status="", status=status, price=price))
            continue
        pstatus, pprice = prev[key]
        if pstatus != status:
            rows.append(dict(key=key, event="change", prev_status=pstatus, status=status, price=""))
        elif pprice != price:
            rows.append(dict(key=key, event="price", prev_status=pstatus, status=status, price=price))
    for key, (pstatus, pprice) in prev.items():
        if key not in cur:
            rows.append(dict(key=key, event="removed", prev_status=pstatus, status="", price=""))
    for r in rows:
        r["fetched_at"] = stamp
    if rows:
        append_csv(d / "changes" / day / f"{hour}.csv", CHANGE_COLUMNS, rows)

    snap = d / "snapshots" / f"{day}.json.gz"
    if not snap.exists():
        snap.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(snap, "wt", encoding="utf-8") as f:
            json.dump({"publication_time": pub, "fetched_at": stamp, "state": cur}, f, separators=(",", ":"))

    known.update({k: v for k, v in pts.items() if k not in known})
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(cur, separators=(",", ":")), encoding="utf-8")
    points_path.write_text(json.dumps(known, separators=(",", ":")), encoding="utf-8")

    cs = sum(1 for r in rows if r["event"] != "price")
    cp = sum(1 for r in rows if r["event"] == "price")
    log(True, pub, cur, cs, cp)
    print(f"{stamp} pub={pub} points={len(cur)} abnormal={sum(1 for s, _ in cur.values() if s in ABNORMAL)} "
          f"status_changes={cs} price_changes={cp}")

    if fetch_info:
        info_path = d / "info" / f"{day[:7]}.csv.gz"
        if not info_path.exists():
            with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            ok, code, el, nb = download(INFO_URL, tmp_path, timeout=900, retries=0)
            if ok:
                try:
                    table = parse_static(tmp_path)
                    if table:
                        info_path.parent.mkdir(parents=True, exist_ok=True)
                        with gzip.open(info_path, "wt", newline="", encoding="utf-8") as f:
                            w = csv.DictWriter(f, fieldnames=list(table[0].keys()))
                            w.writeheader(); w.writerows(table)
                        print(f"static table: {len(table)} points -> {info_path}")
                except ET.ParseError as e:
                    print(f"static parse error: {e}", file=sys.stderr)
            tmp_path.unlink(missing_ok=True)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "data"))
    ap.add_argument("--from-file")
    ap.add_argument("--at")
    ap.add_argument("--no-info", action="store_true")
    args = ap.parse_args()
    fetched_at = datetime.fromisoformat(args.at) if args.at else datetime.now(timezone.utc)
    if fetched_at.tzinfo is None:
        fetched_at = fetched_at.replace(tzinfo=timezone.utc)
    fetched_at = fetched_at.astimezone(timezone.utc)

    if args.from_file:
        feed, status, elapsed, nb, note = Path(args.from_file), 0, 0.0, Path(args.from_file).stat().st_size, f"replay {Path(args.from_file).name}"
        rc = run(Path(args.data_dir), feed, status, elapsed, nb, fetched_at, fetch_info=False, note=note)
    else:
        with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        for attempt in range(2):   # a feed that downloaded whole but still fails to parse gets one fresh download
            ok, status, elapsed, nb = download(STATUS_URL, tmp_path)
            rc = run(Path(args.data_dir), tmp_path if ok else None, status, elapsed, nb, fetched_at,
                     fetch_info=not args.no_info)
            if rc != 2:
                break
            time.sleep(20)
        tmp_path.unlink(missing_ok=True)
    sys.exit(rc)


if __name__ == "__main__":
    main()
