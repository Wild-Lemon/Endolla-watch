#!/usr/bin/env python3
"""Archive the E-REDES open-data sets that are lost if nobody keeps them.

What it keeps (all from https://e-redes.opendatasoft.com, licence CC BY 4.0):

  1. Scheduled supply interruptions  (dataset network-scheduling-work)
     The portal lists only current and future interruptions, so every run
     saves today's list and merges it into one cumulative table.

  2. Rolling one-year series, saved one file per calendar month (UTC):
       - hourly electric-mobility consumption by parish
         (datasets consumo_horario_mobilidade_eletrica_*)
       - 15-minute load of HV/MV substations
         (datasets diagrama_carga_subestacao_*)
     Months already saved are skipped; the newest month is refreshed when
     the portal has added data to it.

  3. Monthly snapshots of slowly changing tables (secondary substations,
     substation load and capacity, EV connection points, continuity
     indicators ...).

Standard library only.  Run it once a day; it works out what is due.

  python fetch_eredes.py                 # everything that is due
  python fetch_eredes.py --only outages  # one part only: outages | rolling | snapshots
  python fetch_eredes.py --recent 2      # rolling series: only the newest 2 months
"""
from __future__ import annotations

import argparse
import csv
import difflib
import gzip
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_URL = "https://e-redes.opendatasoft.com"
API = "/api/explore/v2.1/catalog/datasets"
USER_AGENT = "eredes-archive/1.0 (research archive of public open data)"

OUTAGE_DATASET = "network-scheduling-work"
OUTAGE_KEY = ["zipcode", "municipality", "parish", "startdatetime", "enddatetime"]

# family name -> (dataset id prefix, time column, value columns to keep, lookup columns)
ROLLING = {
    "ev_consumption": {
        "prefix": "consumo_horario_mobilidade_eletrica_",
        "time": "datahora",
        "select": ["datahora", "codigo_freguesia", "energia_consumida"],
        "lookup": ["codigo_freguesia", "freguesia", "codigo_concelho", "concelho",
                   "codigo_distrito", "distrito"],
    },
    "substation_load": {
        "prefix": "diagrama_carga_subestacao_",
        "time": "datahora",
        "select": ["datahora", "codigo_subestacao", "energia"],
        "lookup": ["codigo_subestacao", "subestacao", "codigo_freguesia", "freguesia",
                   "codigo_concelho", "concelho", "codigo_distrito", "distrito"],
    },
}
# A family may contain stale duplicates under older names; keep only the data sets
# processed within this many days of the newest one in the family.
STALE_DAYS = 45
# The data sets of one family do not all use the same column names: one spells
# codigo_freguesia without the "u", one carries no name columns at all.  The names
# below are tried before a close-spelling match.
FIELD_ALIASES = {"codigo_freguesia": ["codigo_fregesia"]}

SNAPSHOTS = [
    "postos-transformacao-distribuicao",   # secondary substations: location, kVA, usage level
    "carga-na-subestacao",                 # HV/MV substation load and available power
    "caracteristicas-da-rede",             # HV/MV substation characteristics
    "capacidade-rececao-rnd",              # hosting capacity for generation
    "postos_carregamento_ves",             # EV charging connection points by parish and quarter
    "9-plr-mobilidade-eletrica",           # new grid connections for e-mobility
    "12-continuidade-de-servico-indicadores-gerais-de-continuidade-de-servico",
]

PAUSE_S = 1.0          # pause between requests, to be gentle with the portal
TIMEOUT_S = 600
RETRIES = 3


# ----------------------------------------------------------------------------- helpers
class Log:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(path, "a", encoding="utf-8")

    def __call__(self, msg: str):
        line = f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {msg}"
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()


def build_url(base: str, dataset: str, kind: str, **params) -> str:
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    tail = f"/{dataset}/{kind}" if dataset else ""
    return f"{base}{API}{tail}" + (f"?{q}" if q else "")


def open_url(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
    return urllib.request.urlopen(req, timeout=TIMEOUT_S)


def get_json(url: str, log: Log):
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            with open_url(url) as r:
                data = json.loads(r.read().decode("utf-8"))
            time.sleep(PAUSE_S)
            return data
        except Exception as e:  # network errors, HTTP errors, bad JSON
            last = e
            log(f"  retry {attempt}/{RETRIES} after error: {e!r}")
            time.sleep(5 * attempt)
    raise RuntimeError(f"giving up on {url}: {last!r}")


def dataset_fields(base: str, ds: str, log: Log) -> list:
    """column names of one data set, as the portal reports them"""
    d = get_json(f"{base}{API}/{ds}", log)
    return [f.get("name") for f in d.get("fields", []) if f.get("name")]


def resolve_field(wanted: str, fields: list):
    """the name this data set uses for the wanted column, or None if it has none"""
    if wanted in fields:
        return wanted
    for a in FIELD_ALIASES.get(wanted, []):
        if a in fields:
            return a
    close = difflib.get_close_matches(wanted, fields, n=1, cutoff=0.9)
    return close[0] if close else None


def select_expr(wanted: str, actual: str) -> str:
    return actual if actual == wanted else f"{actual} as {wanted}"


def download_csv_gz(url: str, dest: Path, log: Log) -> int:
    """Stream a CSV export into dest (gzip).  Returns the number of data rows
    (lines minus the header).  Writes to a .part file first.  The gzip header
    carries no timestamp, so identical data always gives an identical file."""
    part = dest.with_suffix(dest.suffix + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            lines = 0
            tail = b""
            with open_url(url) as r, gzip.GzipFile(part, "wb", compresslevel=6, mtime=0) as out:
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    out.write(chunk)
                    lines += chunk.count(b"\n")
                    tail = chunk[-1:]
            if tail and tail != b"\n":
                lines += 1                      # last line without newline
            os.replace(part, dest)
            time.sleep(PAUSE_S)
            return max(lines - 1, 0)
        except Exception as e:
            last = e
            log(f"  retry {attempt}/{RETRIES} after error: {e!r}")
            try:
                part.unlink()
            except OSError:
                pass
            time.sleep(10 * attempt)
    raise RuntimeError(f"giving up on {url}: {last!r}")


def load_manifest(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            path.replace(path.with_suffix(".broken.json"))
    return {"outages": {}, "rolling": {}, "snapshots": {}}


def save_manifest(path: Path, m: dict):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def parse_dt(s: str) -> datetime:
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def month_range(first: datetime, last: datetime):
    """Yield (YYYY-MM, start, end) for every UTC calendar month touching [first, last]."""
    y, m = first.year, first.month
    while (y, m) <= (last.year, last.month):
        start = datetime(y, m, 1, tzinfo=timezone.utc)
        y2, m2 = (y + 1, 1) if m == 12 else (y, m + 1)
        yield f"{y:04d}-{m:02d}", start, datetime(y2, m2, 1, tzinfo=timezone.utc)
        y, m = y2, m2


def catalog(base: str, log: Log) -> dict:
    """dataset id -> {'processed': datetime|None, 'records': int}"""
    out, offset = {}, 0
    while True:
        data = get_json(build_url(base, "", "", limit=100, offset=offset), log)
        res = data.get("results", [])
        for d in res:
            meta = (d.get("metas") or {}).get("default") or {}
            p = meta.get("data_processed")
            out[d["dataset_id"]] = {"processed": parse_dt(p) if p else None,
                                    "records": meta.get("records_count") or 0}
        offset += len(res)
        if not res or offset >= data.get("total_count", 0):
            return out


# ----------------------------------------------------------------------------- 1. outages
def run_outages(base: str, data: Path, man: dict, log: Log) -> bool:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    d = data / "outages"
    daily = d / "daily" / f"{today}.csv.gz"
    url = build_url(base, OUTAGE_DATASET, "exports/csv", delimiter=";", limit=-1)
    rows = download_csv_gz(url, daily, log)
    with gzip.open(daily, "rt", encoding="utf-8-sig", newline="") as f:
        listed = list(csv.DictReader(f, delimiter=";"))

    cum_path = d / "outages_all.csv"
    cum, cols = {}, None
    if cum_path.exists():
        with open(cum_path, "r", encoding="utf-8-sig", newline="") as f:
            rd = csv.DictReader(f, delimiter=";")
            cols = rd.fieldnames
            for r in rd:
                cum[tuple(r.get(k, "") for k in OUTAGE_KEY)] = r
    new = 0
    for r in listed:
        key = tuple(r.get(k, "") for k in OUTAGE_KEY)
        if key in cum:
            old = cum[key]
            r["first_seen"] = old.get("first_seen", today)
        else:
            r["first_seen"] = today
            new += 1
        r["last_seen"] = today
        cum[key] = r
    src_cols = list(listed[0].keys()) if listed else (cols or OUTAGE_KEY + ["first_seen", "last_seen"])
    out_cols = [c for c in src_cols if c not in ("first_seen", "last_seen")] + ["first_seen", "last_seen"]
    if cols:
        out_cols += [c for c in cols if c not in out_cols]
    tmp = cum_path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=out_cols, delimiter=";", extrasaction="ignore")
        w.writeheader()
        for key in sorted(cum, key=lambda k: (k[3], k[0])):
            w.writerow(cum[key])
    os.replace(tmp, cum_path)
    man["outages"][today] = {"listed": rows, "new": new, "total": len(cum)}
    log(f"outages: {rows} listed today, {new} new, {len(cum)} in the cumulative table")
    return True


# ----------------------------------------------------------------------------- 2. rolling
def run_rolling(base: str, data: Path, man: dict, cat: dict, recent: int | None, log: Log) -> bool:
    ok = True
    for fam, cfg in ROLLING.items():
        family = sorted(k for k in cat if k.startswith(cfg["prefix"]))
        members = {k: cat[k] for k in family if cat[k]["processed"]}
        if not members:
            log(f"{fam}: no data set found with prefix {cfg['prefix']} (portal renamed it?)")
            ok = False
            continue
        newest = max(v["processed"] for v in members.values())
        current = sorted(k for k, v in members.items() if newest - v["processed"] <= timedelta(days=STALE_DAYS))
        skipped = sorted(set(members) - set(current))
        if skipped:
            log(f"{fam}: ignoring stale duplicates {skipped}")
        undated = [k for k in family if k not in members]
        if undated:
            log(f"{fam}: ignoring data sets without a processing date {undated}")
        fam_dir = data / fam
        lookup_rows, lookup_cols = {}, cfg["lookup"]
        for ds in current:
            try:
                t = cfg["time"]
                mm = get_json(build_url(base, ds, "records", select=f"min({t}) as a,max({t}) as b"), log)
                res = (mm.get("results") or [{}])[0]
                if not res.get("a"):
                    log(f"{fam}/{ds}: empty, skipped")
                    continue
                first, last = parse_dt(res["a"]), parse_dt(res["b"])
                fields = dataset_fields(base, ds, log)
                sel = []
                for w in cfg["select"]:
                    a = resolve_field(w, fields)
                    if a is None:
                        raise RuntimeError(f"no column like {w!r}; the data set has {fields}")
                    sel.append(select_expr(w, a))
                months = list(month_range(first, last))
                if recent:
                    months = months[-recent:]
                mds = man["rolling"].setdefault(ds, {})
                for i, (label, start, end) in enumerate(months):
                    dest = fam_dir / label / f"{ds}.csv.gz"
                    rec = mds.get(label)
                    is_last = (label == f"{last.year:04d}-{last.month:02d}")
                    held = dest.exists() and bool(rec)
                    if held and rec.get("complete"):
                        continue                  # a closed month we already hold in full
                    if held and is_last and rec.get("verified") and rec.get("max_time") == res["b"]:
                        continue                  # newest month, nothing added since last run
                    where = (f"{t}>=date'{start.strftime('%Y-%m-%d')}' and "
                             f"{t}<date'{end.strftime('%Y-%m-%d')}'")
                    cnt = get_json(build_url(base, ds, "records", select="count(*) as n",
                                             where=where, limit=1), log)
                    expected = (cnt.get("results") or [{}])[0].get("n", cnt.get("total_count"))
                    if held and rec.get("verified") and expected <= rec.get("rows", 0):
                        if not is_last:
                            rec["complete"] = True  # the portal has nothing more for this month
                        continue                  # never swap a saved month for a smaller copy
                    url = build_url(base, ds, "exports/csv", select=",".join(sel),
                                    where=where, order_by=t, delimiter=";", timezone="UTC", limit=-1)
                    keep = None
                    if dest.exists():             # keep the old copy until the new one is verified
                        keep = dest.with_suffix(".prev")
                        os.replace(dest, keep)
                    try:
                        rows = download_csv_gz(url, dest, log)
                    except Exception:
                        if keep:
                            os.replace(keep, dest)
                        raise
                    verified = (rows == expected)
                    if not verified and keep and rows < (rec or {}).get("rows", 0):
                        os.replace(keep, dest)    # the new copy is smaller than what we had: keep the old one
                        log(f"{fam}/{ds} {label}: new download has {rows} rows, fewer than the "
                            f"{rec.get('rows')} already saved; kept the saved copy")
                        ok = False
                        continue
                    if keep and keep.exists():
                        keep.unlink()
                    mds[label] = {"rows": rows, "expected": expected, "verified": verified,
                                  "complete": (not is_last) and verified,
                                  "max_time": res["b"] if is_last else None,
                                  "downloaded": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
                    log(f"{fam}/{ds} {label}: {rows} rows" + ("" if verified else
                        f"  WARNING portal count is {expected}"))
                    if not verified:
                        ok = False
            except Exception as e:
                log(f"{fam}/{ds}: FAILED {e!r}")
                ok = False
        # names for the codes used in the monthly files.  Every data set of the family is
        # asked, stale ones included, because some current ones carry codes without names.
        # A problem here never marks the monthly data as failed.
        for ds in family:
            lk = fam_dir / "_lookup_tmp.csv.gz"
            try:
                fields = dataset_fields(base, ds, log)
                have = [(w, resolve_field(w, fields)) for w in lookup_cols]
                have = [(w, a) for w, a in have if a]
                if len(have) < 2 or have[0][0] != lookup_cols[0]:
                    log(f"{fam}/{ds}: no name columns, not used for the lookup table")
                    continue
                download_csv_gz(build_url(base, ds, "exports/csv",
                                          select=",".join(select_expr(w, a) for w, a in have),
                                          group_by=",".join(a for _, a in have),
                                          delimiter=";", limit=-1), lk, log)
                with gzip.open(lk, "rt", encoding="utf-8-sig", newline="") as f:
                    for r in csv.DictReader(f, delimiter=";"):
                        key = r.get(lookup_cols[0], "")
                        if key and (key not in lookup_rows or ds in current):
                            lookup_rows[key] = r
            except Exception as e:
                log(f"{fam}/{ds}: lookup table not updated from this data set ({e!r})")
            finally:
                if lk.exists():
                    lk.unlink()
        if lookup_rows:
            lp = fam_dir / "lookup.csv"
            old = {}
            if lp.exists():
                with open(lp, "r", encoding="utf-8-sig", newline="") as f:
                    for r in csv.DictReader(f, delimiter=";"):
                        if r.get(lookup_cols[0]):
                            old[r[lookup_cols[0]]] = r
            old.update(lookup_rows)
            tmp = lp.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=lookup_cols, delimiter=";", extrasaction="ignore")
                w.writeheader()
                for k in sorted(old):
                    w.writerow(old[k])
            os.replace(tmp, lp)
    return ok


# ----------------------------------------------------------------------------- 3. snapshots
def run_snapshots(base: str, data: Path, man: dict, cat: dict, log: Log) -> bool:
    ok = True
    label = datetime.now(timezone.utc).strftime("%Y-%m")
    done = man["snapshots"].setdefault(label, {})
    for ds in SNAPSHOTS:
        dest = data / "snapshots" / label / f"{ds}.csv.gz"
        if dest.exists() and ds in done:
            continue
        if ds not in cat:
            log(f"snapshot {ds}: not in the portal catalogue any more")
            ok = False
            continue
        try:
            rows = download_csv_gz(build_url(base, ds, "exports/csv", delimiter=";", limit=-1), dest, log)
            done[ds] = {"lines": rows, "portal_records": cat[ds]["records"],
                        "processed": cat[ds]["processed"].strftime("%Y-%m-%d") if cat[ds]["processed"] else None}
            log(f"snapshot {ds}: {rows} lines (portal says {cat[ds]['records']} records)")
        except Exception as e:
            log(f"snapshot {ds}: FAILED {e!r}")
            ok = False
    return ok


# ----------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    here = Path(__file__).resolve().parent
    ap.add_argument("--data-dir", default=str(here / "data"))
    ap.add_argument("--only", choices=["outages", "rolling", "snapshots"])
    ap.add_argument("--recent", type=int, default=None,
                    help="rolling series: only look at the newest N months")
    ap.add_argument("--base-url", default=BASE_URL, help=argparse.SUPPRESS)
    args = ap.parse_args()

    try:                                  # never die on a console that cannot print a character
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    data = Path(args.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    log = Log(data / "run.log")
    man_path = data / "manifest.json"
    man = load_manifest(man_path)
    for k in ("outages", "rolling", "snapshots"):
        man.setdefault(k, {})
    log("run started")
    results = {}
    try:
        if args.only in (None, "outages"):
            try:
                results["outages"] = run_outages(args.base_url, data, man, log)
            except Exception as e:
                log(f"outages: FAILED {e!r}")
                results["outages"] = False
            save_manifest(man_path, man)
        if args.only in (None, "rolling", "snapshots"):
            cat = catalog(args.base_url, log)
            if args.only in (None, "rolling"):
                results["rolling"] = run_rolling(args.base_url, data, man, cat, args.recent, log)
                save_manifest(man_path, man)
            if args.only in (None, "snapshots"):
                results["snapshots"] = run_snapshots(args.base_url, data, man, cat, log)
                save_manifest(man_path, man)
    except Exception as e:
        log(f"FAILED {e!r}")
        save_manifest(man_path, man)
        return 1
    bad = [k for k, v in results.items() if not v]
    log("run finished: " + ("all parts ok" if not bad else "problems in " + ", ".join(bad)))
    return 0 if not bad else 2


if __name__ == "__main__":
    sys.exit(main())
