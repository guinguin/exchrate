#!/usr/bin/env python3
"""Build latest_usd.yaml (JSON content) from the Frankfurter API.

Output keeps the exchangerate-api v6 shape, so every Dollaro build already
installed keeps parsing it:
  time_last_update_utc, conversion_rates, base_code ...

Usage: build_rates.py [output_path]
Env:   FRANKFURTER_URL  override the endpoint (testing)
Exit:  0 = ok (file written or unchanged), 1 = failed, file left untouched.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
URL = os.environ.get("FRANKFURTER_URL", "https://api.frankfurter.dev/v2/rates")
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent / "latest_usd.yaml"
MIN_ROWS = 140
GUARD = ("EUR", "GBP", "JPY", "CNY")  # must not jump more than 20% between runs
EUR_PER_BGN = 1.95583  # fixed peg
EUR_PER_HRK = 7.5345  # fixed conversion rate, Croatia joined the euro in 2023


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def fetch(codes, now):
    """GET rates for USD -> codes. Retries, and drops codes the API rejects."""
    codes = list(codes)
    last = "no attempt"
    for attempt in range(1, 5):
        # Rotating the order gives each 4h slot its own Cloudflare cache key.
        shift = (now.hour // 4) % len(codes)
        ordered = codes[shift:] + codes[:shift]
        query = urllib.parse.urlencode({"base": "USD", "quotes": ",".join(ordered)}, safe=",")
        req = urllib.request.Request(
            f"{URL}?{query}", headers={"User-Agent": "exchrate-bot", "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8")), codes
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
        time.sleep(2 * attempt)
    fail(f"Frankfurter unreachable: {last}")


def main():
    now = datetime.now(timezone.utc)
    codes = [c.strip() for c in (HERE / "currencies.txt").read_text().split() if c.strip()]

    rows, codes = fetch(codes, now)
    if not isinstance(rows, list) or len(rows) < MIN_ROWS:
        fail(f"unexpected response: {type(rows).__name__} with {len(rows) if isinstance(rows, list) else '?'} rows")

    fresh, newest = {}, ""
    for r in rows:
        try:
            rate = float(r["rate"])
            code = r["quote"]
            if r["base"] != "USD" or rate <= 0 or len(code) != 3:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        fresh[code] = rate
        newest = max(newest, str(r.get("date", "")))
    if len(fresh) < MIN_ROWS or "EUR" not in fresh:
        fail(f"only {len(fresh)} usable rates, EUR present: {'EUR' in fresh}")

    previous, prev_doc = {}, {}
    if OUT.exists():
        try:
            prev_doc = json.loads(OUT.read_text())
            previous = {k: float(v) for k, v in prev_doc["conversion_rates"].items()}
        except Exception as e:
            print(f"warning: previous file unreadable ({e!r}), starting clean", file=sys.stderr)

    for code in GUARD:
        if code in previous and code in fresh and abs(fresh[code] / previous[code] - 1) > 0.20:
            fail(f"{code} moved {previous[code]} -> {fresh[code]} (>20%), refusing to publish")

    # Codes missing today keep their last known value. Only the app's own
    # codes are kept, so nothing can linger here without ever refreshing.
    keep = set(codes) | {"USD", "BGN", "HRK", "SLL", "ZWL"}
    merged = {k: v for k, v in {**previous, **fresh}.items() if k in keep}
    merged["USD"] = 1.0
    # Obsolete codes the app still lists, derived from their replacements.
    merged["BGN"] = fresh["EUR"] * EUR_PER_BGN
    merged["HRK"] = fresh["EUR"] * EUR_PER_HRK
    if "SLE" in merged:
        merged["SLL"] = merged["SLE"] * 1000
    if "ZWG" in merged:
        merged["ZWL"] = merged["ZWG"]
    merged = {k: float(f"{v:.6g}") for k, v in sorted(merged.items())}

    # No commit needed when nothing changed and today's file is already stamped.
    prev_day = str(prev_doc.get("time_last_update_utc", ""))[5:16]
    if previous and merged == previous and prev_day == format_datetime(now, usegmt=False)[5:16]:
        print("rates unchanged today, leaving file as is")
        return

    doc = {
        "result": "success",
        "provider": "https://frankfurter.dev",
        "time_last_update_unix": int(now.timestamp()),
        "time_last_update_utc": format_datetime(now).replace("-0000", "+0000").replace("GMT", "+0000"),
        "time_next_update_unix": int(now.timestamp()) + 4 * 3600,
        "rates_date": newest,
        "base_code": "USD",
        "conversion_rates": merged,
    }
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1) + "\n")
    tmp.replace(OUT)
    print(f"wrote {len(merged)} rates, rates_date={newest}, stamp={doc['time_last_update_utc']}")


if __name__ == "__main__":
    main()
