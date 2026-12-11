#!/usr/bin/env python3
"""Weekly analysis of the Endolla status archive.

Reads   data/changes/*.csv, data/state/latest.json, data/fetch_log.csv, data/info/*.json.gz
Writes  reports/  (CSV tables, PNG charts, summary.md)

Tables
  failure_intervals.csv   every abnormal spell per port (OUT_OF_ORDER / UNAVAILABLE / UNKNOWN):
                          start = the feed's own last_updated, end = next status change, open spells flagged
  daily_summary.csv       per local day: runs, abnormal counts, changes
  site_events.csv         >= 3 ports of one location changing status within the same minute
                          (whole-site outages / recoveries: back-end or supply events, not per-port hardware)
  zombie_candidates.csv   ports shown AVAILABLE whose status has not changed for >= 30 days
  shared_power.csv        UNAVAILABLE ports whose sibling port on the same station is IN_USE (power-sharing artefact)
  station_activity.csv    charging sessions started per station (AVAILABLE -> IN_USE transitions), a usage proxy
Charts
  abnormal_rate.png, failure_duration_hist.png, sessions_by_hour.png
"""
from __future__ import annotations

import glob
import gzip
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

NORMAL = {"AVAILABLE", "IN_USE"}
DATA = Path("data")
OUT = Path("reports")


def load_changes() -> pd.DataFrame:
    files = sorted(glob.glob(str(DATA / "changes" / "*.csv")))
    if not files:
        raise SystemExit("no change files yet")
    df = pd.concat((pd.read_csv(f, dtype=str) for f in files), ignore_index=True).fillna("")
    for col in ("fetched_at", "last_updated", "prev_last_updated"):
        df[col + "_dt"] = pd.to_datetime(df[col], errors="coerce", utc=True)
    return df


def load_info() -> pd.DataFrame:
    """Latest station-details file -> one row per station: name, address, power, type, coordinates."""
    files = sorted(glob.glob(str(DATA / "info" / "*.json.gz")))
    if not files:
        return pd.DataFrame(columns=["location", "station", "name", "address", "power_kw", "lat", "lon"])
    with gzip.open(files[-1], "rt", encoding="utf-8") as f:
        info = json.load(f)
    rows = []
    for loc in info.get("locations", []):
        addr = loc.get("address", {}) or {}
        name = addr.get("address_string") or loc.get("name") or ""
        for st in loc.get("stations", []):
            kw = sorted({p.get("power_kw") for p in st.get("ports", []) if p.get("power_kw") is not None})
            c = st.get("coordinates", {}) or {}
            rows.append(dict(location=str(loc["id"]), station=str(st["id"]), name=name,
                             address=addr.get("address_string", ""), power_kw="|".join(map(str, kw)),
                             lat=c.get("latitude"), lon=c.get("longitude")))
    return pd.DataFrame(rows)


def failure_intervals(ch: pd.DataFrame, state: dict, now: pd.Timestamp) -> pd.DataFrame:
    ev = ch[ch.event.isin(["new", "change"])].copy()
    ev = ev.sort_values(["key", "last_updated_dt"])
    out = []
    for key, g in ev.groupby("key", sort=False):
        g = g.reset_index(drop=True)
        for i, r in g.iterrows():
            if r.status in NORMAL or r.status == "":
                continue
            start = r.last_updated_dt
            never = pd.isna(start) or start.year < 2000
            nxt = g.iloc[i + 1] if i + 1 < len(g) else None
            end = nxt.last_updated_dt if nxt is not None else pd.NaT
            is_open = nxt is None and state.get(key, ["", ""])[0] == r.status
            end_eff = now if is_open else end
            hours = None if never or pd.isna(end_eff) else round((end_eff - start).total_seconds() / 3600, 1)
            loc, st, port = key.split("/")
            out.append(dict(key=key, location=loc, station=st, port=port, status=r.status,
                            start="" if never else start.isoformat(), end="" if pd.isna(end) else end.isoformat(),
                            open=is_open, never_reported=never, hours=hours,
                            next_status=nxt.status if nxt is not None else ""))
    return pd.DataFrame(out)


def daily_summary() -> pd.DataFrame:
    log = pd.read_csv(DATA / "fetch_log.csv")
    log["t"] = pd.to_datetime(log.fetched_at, utc=True).dt.tz_convert("Europe/Madrid")
    log["day"] = log.t.dt.strftime("%Y-%m-%d")
    ok = log[log.ok == 1]
    g = ok.groupby("day")
    d = pd.DataFrame({
        "runs": log.groupby("day").size(), "failed_runs": log[log.ok == 0].groupby("day").size(),
        "ports": g.ports.max(), "abnormal_mean": g.abnormal.mean().round(1),
        "abnormal_min": g.abnormal.min(), "abnormal_max": g.abnormal.max(),
        "out_of_order_mean": g.OUT_OF_ORDER.mean().round(1), "unavailable_mean": g.UNAVAILABLE.mean().round(1),
        "in_use_mean": g.IN_USE.mean().round(1), "in_use_max": g.IN_USE.max(), "changes": g.changes.sum(),
    }).fillna(0).reset_index()
    return d, log


def site_events(ch: pd.DataFrame) -> pd.DataFrame:
    # "new" rows are the first sighting of a port: an abnormal one carries the real start time in
    # last_updated, so pre-archive outages are counted as "down" too
    ev = ch[ch.event.isin(["change", "new"])].copy()
    ev["minute"] = ev.last_updated_dt.dt.floor("min")
    ev["direction"] = ev.apply(lambda r: "down" if (r.status not in NORMAL and (r.prev_status in NORMAL or r.event == "new"))
                               else "up" if (r.status in NORMAL and r.prev_status not in NORMAL) else "other", axis=1)
    ev = ev[ev.minute.notna() & (ev.minute.dt.year >= 2000)]
    ev = ev[ev.direction != "other"]
    g = ev.groupby(["location", "minute", "direction"]).agg(ports=("key", "nunique"), stations=("station", "nunique"),
                                                            statuses=("status", lambda s: "|".join(sorted(set(s)))))
    g = g[g.ports >= 3].reset_index().sort_values("minute", ascending=False)
    return g


def zombies(state: dict, now: pd.Timestamp) -> pd.DataFrame:
    rows = []
    for key, (status, lu) in state.items():
        if status != "AVAILABLE":
            continue
        t = pd.to_datetime(lu, errors="coerce", utc=True)
        if pd.isna(t) or t.year < 2000:
            days = None
        else:
            days = (now - t).days
        if days is None or days >= 30:
            loc, st, port = key.split("/")
            rows.append(dict(key=key, location=loc, station=st, port=port, last_updated=lu, days_unchanged=days))
    return pd.DataFrame(rows).sort_values("days_unchanged", ascending=False, na_position="first") if rows else pd.DataFrame()


def shared_power(state: dict) -> pd.DataFrame:
    by_station: dict[str, list] = {}
    for key, (status, lu) in state.items():
        by_station.setdefault(key.rsplit("/", 1)[0], []).append((key, status))
    rows = []
    for key, (status, lu) in state.items():
        if status != "UNAVAILABLE":
            continue
        sibs = [s for k, s in by_station[key.rsplit("/", 1)[0]] if k != key]
        rows.append(dict(key=key, last_updated=lu, sibling_in_use=any(s == "IN_USE" for s in sibs),
                         siblings="|".join(sibs)))
    return pd.DataFrame(rows)


def station_activity(ch: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    starts = ch[(ch.event == "change") & (ch.prev_status == "AVAILABLE") & (ch.status == "IN_USE")].copy()
    # a ts_only row on an IN_USE/AVAILABLE port means at least one full session happened between two polls
    missed = ch[(ch.event == "ts_only") & (ch.status.isin(list(NORMAL)))]
    starts["local"] = starts.last_updated_dt.dt.tz_convert("Europe/Madrid")
    by_hour = starts.groupby(starts.local.dt.hour).size().reindex(range(24), fill_value=0)
    act = starts.groupby(["location", "station"]).size().rename("sessions_started").reset_index()
    act["sessions_missed_between_polls"] = act.apply(
        lambda r: int(((missed.location == r.location) & (missed.station == r.station)).sum()), axis=1)
    return act.sort_values("sessions_started", ascending=False), by_hour


def charts(log: pd.DataFrame, fi: pd.DataFrame, by_hour: pd.Series):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ok = log[log.ok == 1]
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(ok.t, ok.OUT_OF_ORDER, label="OUT_OF_ORDER", lw=1.2)
    ax.plot(ok.t, ok.UNAVAILABLE, label="UNAVAILABLE", lw=1.2)
    ax.plot(ok.t, ok.abnormal, label="all abnormal", lw=1.2, color="black")
    ax.set_ylabel("ports"); ax.set_title("Endolla ports not serviceable, per poll"); ax.legend(); ax.grid(alpha=.3)
    fig.autofmt_xdate(); fig.tight_layout(); fig.savefig(OUT / "abnormal_rate.png", dpi=150); plt.close(fig)

    closed = fi[(~fi.open) & (~fi.never_reported) & fi.hours.notna()] if len(fi) else fi
    fig, ax = plt.subplots(figsize=(8, 4))
    if len(closed):
        import numpy as np
        bins = np.logspace(-1, 4, 26)
        ax.hist(closed.hours.clip(lower=0.1), bins=bins, color="#4472c4")
        ax.set_xscale("log")
    ax.set_xlabel("spell length, hours (log)"); ax.set_ylabel("spells")
    ax.set_title(f"Length of closed abnormal spells (n={len(closed)})"); ax.grid(alpha=.3)
    fig.tight_layout(); fig.savefig(OUT / "failure_duration_hist.png", dpi=150); plt.close(fig)

    fig, ax = plt.subplots(figsize=(8, 3.5))
    ax.bar(by_hour.index, by_hour.values, color="#70ad47")
    ax.set_xticks(range(0, 24, 2)); ax.set_xlabel("hour of day (Barcelona)"); ax.set_ylabel("sessions started")
    ax.set_title("Observed charging-session starts by hour"); ax.grid(alpha=.3, axis="y")
    fig.tight_layout(); fig.savefig(OUT / "sessions_by_hour.png", dpi=150); plt.close(fig)


def main():
    OUT.mkdir(exist_ok=True)
    now = pd.Timestamp.now(tz="UTC")
    ch = load_changes()
    state = json.loads((DATA / "state" / "latest.json").read_text(encoding="utf-8"))
    info = load_info()

    fi = failure_intervals(ch, state, now)
    if len(info) and len(fi):
        fi = fi.merge(info, on=["location", "station"], how="left")
    fi.to_csv(OUT / "failure_intervals.csv", index=False)

    daily, log = daily_summary()
    daily.to_csv(OUT / "daily_summary.csv", index=False)

    se = site_events(ch)
    if len(info) and len(se):
        se = se.merge(info.drop_duplicates("location")[["location", "name"]], on="location", how="left")
    se.to_csv(OUT / "site_events.csv", index=False)

    zb = zombies(state, now)
    if len(info) and len(zb):
        zb = zb.merge(info, on=["location", "station"], how="left")
    zb.to_csv(OUT / "zombie_candidates.csv", index=False)

    sp = shared_power(state)
    sp.to_csv(OUT / "shared_power.csv", index=False)

    act, by_hour = station_activity(ch)
    if len(info) and len(act):
        act = act.merge(info, on=["location", "station"], how="left")
    act.to_csv(OUT / "station_activity.csv", index=False)

    charts(log, fi, by_hour)

    # ---- summary.md -------------------------------------------------------------
    first = pd.to_datetime(log.fetched_at.min(), utc=True)
    span_days = max((now - first).total_seconds() / 86400, 0)
    counts = pd.Series([s for s, _ in state.values()]).value_counts()
    open_spells = fi[fi.open] if len(fi) else fi
    closed = fi[(~fi.open) & (~fi.never_reported) & fi.hours.notna()] if len(fi) else fi
    ooo_open = open_spells[open_spells.status == "OUT_OF_ORDER"] if len(open_spells) else open_spells
    lines = [
        f"# Endolla status archive, summary as of {now.strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        f"- Archive span: {span_days:.1f} days since {first.strftime('%Y-%m-%d')}, {int((log.ok == 1).sum())} successful polls, {int((log.ok == 0).sum())} failed.",
        f"- Ports in the latest state: {len(state)}; by status: " + ", ".join(f"{k} {v}" for k, v in counts.items()) + ".",
        f"- Abnormal now: {sum(1 for s, _ in state.values() if s not in NORMAL)} ({100 * sum(1 for s, _ in state.values() if s not in NORMAL) / max(len(state), 1):.1f}%).",
        f"- UNAVAILABLE ports whose sibling is IN_USE (power-sharing artefact): {int(sp.sibling_in_use.sum()) if len(sp) else 0} of {len(sp)}.",
        f"- Open OUT_OF_ORDER spells: {len(ooo_open)}; longer than 7 days: {int((ooo_open.hours > 168).sum()) if len(ooo_open) else 0}; longer than 30 days: {int((ooo_open.hours > 720).sum()) if len(ooo_open) else 0}; never reported: {int(ooo_open.never_reported.sum()) if len(ooo_open) else 0}.",
        f"- Closed abnormal spells observed: {len(closed)}; median length {closed.hours.median():.1f} h" if len(closed) else "- Closed abnormal spells observed: 0.",
        f"- Whole-site events (>= 3 ports of one location within one minute): {len(se)} ({int((se.direction == 'down').sum()) if len(se) else 0} down, {int((se.direction == 'up').sum()) if len(se) else 0} up).",
        f"- Zombie candidates (AVAILABLE, unchanged >= 30 days): {len(zb)}.",
        f"- Charging sessions started (AVAILABLE -> IN_USE seen): {int(act.sessions_started.sum()) if len(act) else 0}.",
        "",
        "## Longest open OUT_OF_ORDER spells",
        "",
    ]
    if len(ooo_open):
        top = ooo_open.sort_values("hours", ascending=False).head(15)
        cols = ["key", "start", "hours"] + (["name", "power_kw"] if "name" in top.columns else [])
        lines.append("| " + " | ".join(cols) + " |")
        lines.append("|" + "---|" * len(cols))
        for _, r in top.iterrows():
            lines.append("| " + " | ".join(str(r[c]) for c in cols) + " |")
    lines += ["", "## Latest whole-site events", ""]
    if len(se):
        top = se.head(15)
        cols = ["minute", "location", "direction", "ports", "statuses"] + (["name"] if "name" in top.columns else [])
        lines.append("| " + " | ".join(cols) + " |")
        lines.append("|" + "---|" * len(cols))
        for _, r in top.iterrows():
            lines.append("| " + " | ".join(str(r[c]) for c in cols) + " |")
    lines += ["", "Charts: abnormal_rate.png, failure_duration_hist.png, sessions_by_hour.png", ""]
    (OUT / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:12]))


if __name__ == "__main__":
    main()
