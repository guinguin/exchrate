#!/usr/bin/env python3
"""Build the rate history files the Dollaro chart reads, from the Frankfurter API.

Output, under history/ (one small JSON file per currency, every rate is "per 1 USD"):
  history/day/EUR.json    one point a day for the last ~380 days (1M, 3M and 1Y charts)
  history/week/EUR.json   one point a week for the last ~5 years (5Y chart)
  history/month/EUR.json  one point a month since 1999 (All chart)
  history/meta.json       when it was built, and for which rates date

A file looks like {"code":"EUR","base":"USD","grain":"day","points":[["2026-12-20",0.93],...]}.
The app divides two files to get any pair, the same way it does with latest_usd.yaml. USD has
files too (all 1.0) so a pair with USD needs no special case.

BGN, HRK, SLL and ZWL are derived the same way build_rates.py derives today's rates.

Usage: build_history.py [--force] [output_dir]
Env:   FRANKFURTER_URL  override the endpoint (testing)
Exit:  0 = ok (written, or already up to date), 1 = failed, the old files are left as they were.
"""
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
URL = os.environ.get("FRANKFURTER_URL", "https://api.frankfurter.dev/v2/rates")

MIN_CODES = 140  # a build with fewer currencies than this is a broken answer, not a result
EUR_PER_BGN = 1.95583  # fixed peg
EUR_PER_HRK = 7.5345  # fixed conversion rate, Croatia joined the euro in 2023
HRK_FIXED_FROM = "2023-01-01"  # before this the kuna floated: no honest line, so none is drawn

# grain -> (days back from the newest day, or None for everything; the API's `group` value)
GRAINS = {
    "day": (380, None),
    "week": (1840, "week"),
    "month": (None, "month"),
}
HISTORY_START = "1999-01-01"


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def request(codes, start, group):
    """One request: USD -> every code from `start` to the newest day. Retries; drops codes the API rejects."""
    codes = list(codes)
    last = "no attempt"
    for attempt in range(1, 5):
        params = {"base": "USD", "quotes": ",".join(codes), "from": start}
        if group:
            params["group"] = group
        query = urllib.parse.urlencode(params, safe=",")
        req = urllib.request.Request(
            f"{URL}?{query}", headers={"User-Agent": "exchrate-bot", "Accept": "application/json"}
        )
        try:
            # A first, uncached answer for a long range can take half a minute.
            with urllib.request.urlopen(req, timeout=150) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            last = f"HTTP {e.code} {body[:200]}"
            m = re.search(r"invalid currency: ([A-Z]{3})", body)
            if e.code == 422 and m and m.group(1) in codes:
                print(f"dropping unsupported code {m.group(1)}")
                codes.remove(m.group(1))
                continue
        except Exception as e:  # network, timeout, bad JSON
            last = repr(e)
        print(f"attempt {attempt} failed: {last}", file=sys.stderr)
        time.sleep(3 * attempt)
    fail(f"Frankfurter unreachable for {start} group={group}: {last}")


def parse_rows(rows):
    """API rows -> {code: {date: rate}}. Skips anything malformed."""
    series = {}
    for r in rows if isinstance(rows, list) else []:
        try:
            rate = float(r["rate"])
            code = r["quote"]
            day = str(r["date"])
            if r["base"] != "USD" or rate <= 0 or len(code) != 3:
                continue
            date.fromisoformat(day)
        except (KeyError, TypeError, ValueError):
            continue
        series.setdefault(code, {})[day] = rate
    return series


def add_derived(series):
    """BGN, HRK, SLL and ZWL from the currencies that replaced or pegged them; USD as all ones."""
    eur = series.get("EUR", {})
    series["BGN"] = {d: v * EUR_PER_BGN for d, v in eur.items()}
    series["HRK"] = {d: v * EUR_PER_HRK for d, v in eur.items() if d >= HRK_FIXED_FROM}
    if "SLE" in series:
        series["SLL"] = {d: v * 1000 for d, v in series["SLE"].items()}
    if "ZWG" in series:
        series["ZWL"] = dict(series["ZWG"])
    series["USD"] = {d: 1.0 for d in eur}
    return series


def to_points(by_date):
    return [[d, float(f"{v:.6g}")] for d, v in sorted(by_date.items())]


def add_latest(points_by_code, daily, newest):
    """A weekly or monthly point is dated at the start of its period, so the line would stop short of
    today. Add the newest day as the last point."""
    for code, pts in points_by_code.items():
        latest = daily.get(code, {}).get(newest)
        if pts and latest is not None and pts[-1][0] < newest:
            pts.append([newest, float(f"{latest:.6g}")])


def build(codes, today):
    """{grain: {code: points}} and the newest day, or exits."""
    day_back, _ = GRAINS["day"]
    daily_rows = request(codes, (today - timedelta(days=day_back)).isoformat(), None)
    daily = add_derived(parse_rows(daily_rows))
    if len(daily) < MIN_CODES or "EUR" not in daily:
        fail(f"only {len(daily)} currencies with daily data, EUR present: {'EUR' in daily}")
    newest = max(max(s) for s in daily.values() if s)
    if date.fromisoformat(newest) < today - timedelta(days=5):
        fail(f"newest day is {newest}, the source looks stale")

    out = {"day": {c: to_points(s) for c, s in daily.items() if s}}
    for grain in ("week", "month"):
        back, group = GRAINS[grain]
        start = HISTORY_START if back is None else (today - timedelta(days=back)).isoformat()
        grouped = add_derived(parse_rows(request(codes, start, group)))
        if len(grouped) < MIN_CODES:
            fail(f"only {len(grouped)} currencies in the {grain} data")
        pts = {c: to_points(s) for c, s in grouped.items() if s}
        add_latest(pts, daily, newest)
        out[grain] = pts
    return out, newest


def write(out, newest, dest):
    tmp = dest.with_name(dest.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    for grain, by_code in out.items():
        folder = tmp / grain
        folder.mkdir(parents=True)
        for code, points in by_code.items():
            doc = {"code": code, "base": "USD", "grain": grain, "points": points}
            (folder / f"{code}.json").write_text(json.dumps(doc, separators=(",", ":")) + "\n")
    meta = {
        "built_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rates_date": newest,
        "currencies": len(out["day"]),
    }
    (tmp / "meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    if dest.exists():
        shutil.rmtree(dest)
    tmp.rename(dest)
    return meta


def up_to_date(dest, rates_file):
    """True when the files already cover the newest day of latest_usd.yaml."""
    try:
        meta = json.loads((dest / "meta.json").read_text())
        wanted = json.loads(rates_file.read_text())["rates_date"]
    except Exception:
        return False
    complete = all((dest / g).is_dir() and len(list((dest / g).glob("*.json"))) >= MIN_CODES for g in GRAINS)
    return complete and meta.get("rates_date") == wanted


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    force = "--force" in sys.argv[1:]
    dest = Path(args[0]) if args else ROOT / "history"
    today = datetime.now(timezone.utc).date()
    if not force and up_to_date(dest, ROOT / "latest_usd.yaml"):
        print("history is up to date, leaving it as is")
        return
    codes = [c.strip() for c in (HERE / "currencies.txt").read_text().split() if c.strip()]
    out, newest = build(codes, today)

    # Never replace a good set with a much smaller one.
    if (dest / "day").is_dir():
        before = len(list((dest / "day").glob("*.json")))
        if len(out["day"]) < before * 0.9:
            fail(f"{len(out['day'])} currencies now against {before} before, refusing to publish")

    meta = write(out, newest, dest)
    size = sum(f.stat().st_size for f in dest.rglob("*.json"))
    print(f"wrote history for {meta['currencies']} currencies, newest day {newest}, {size // 1024} KB")


if __name__ == "__main__":
    main()
