#!/usr/bin/env python3
"""Tests for build_history.py. Run: python3 scripts/test_build_history.py"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_history as bh  # noqa: E402


def row(code, day, rate, base="USD"):
    return {"date": day, "base": base, "quote": code, "rate": rate}


class ParseRows(unittest.TestCase):
    def test_groups_by_code_and_skips_bad_rows(self):
        rows = [
            row("EUR", "2026-12-20", 0.93),
            row("EUR", "2026-12-21", 0.94),
            row("JPY", "2026-12-21", 150.0),
            row("XXX", "2026-12-21", -1),  # not positive
            row("YYY", "2026-12-21", 0),
            row("ZZZ", "not-a-date", 1.0),
            row("GBP", "2026-12-21", 0.8, base="EUR"),  # wrong base
            {"date": "2026-12-21", "base": "USD"},  # no rate
            "junk",
        ]
        s = bh.parse_rows(rows)
        self.assertEqual(s, {"EUR": {"2026-12-20": 0.93, "2026-12-21": 0.94}, "JPY": {"2026-12-21": 150.0}})

    def test_not_a_list_is_empty(self):
        self.assertEqual(bh.parse_rows({"status": 422}), {})
        self.assertEqual(bh.parse_rows(None), {})


class Derived(unittest.TestCase):
    def test_pegs(self):
        s = bh.add_derived(
            {
                "EUR": {"2022-12-01": 0.9, "2023-01-01": 0.9},
                "SLE": {"2026-12-21": 23.0},
                "ZWG": {"2026-12-21": 26.5},
            }
        )
        self.assertAlmostEqual(s["BGN"]["2022-12-01"], 0.9 * 1.95583)
        self.assertEqual(sorted(s["HRK"]), ["2023-01-01"])  # nothing before the kuna was fixed
        self.assertAlmostEqual(s["HRK"]["2023-01-01"], 0.9 * 7.5345)
        self.assertEqual(s["SLL"], {"2026-12-21": 23000.0})
        self.assertEqual(s["ZWL"], {"2026-12-21": 26.5})
        self.assertEqual(s["USD"], {"2022-12-01": 1.0, "2023-01-01": 1.0})

    def test_missing_replacements_are_just_absent(self):
        s = bh.add_derived({"EUR": {"2026-12-21": 0.9}})
        self.assertNotIn("SLL", s)
        self.assertNotIn("ZWL", s)


class Points(unittest.TestCase):
    def test_sorted_and_six_significant_digits(self):
        self.assertEqual(bh.to_points({"2026-12-21": 0.123456789, "2026-12-20": 1234.56789}),
                         [["2026-12-20", 1234.57], ["2026-12-21", 0.123457]])

    def test_the_latest_day_is_added_when_the_period_started_earlier(self):
        weekly = {"EUR": [["2026-12-07", 0.9], ["2026-12-14", 0.91]], "JPY": [["2026-12-21", 150.0]]}
        daily = {"EUR": {"2026-12-21": 0.92}, "JPY": {"2026-12-21": 151.0}}
        bh.add_latest(weekly, daily, "2026-12-21")
        self.assertEqual(weekly["EUR"][-1], ["2026-12-21", 0.92])
        self.assertEqual(weekly["JPY"], [["2026-12-21", 150.0]])  # already ends on the newest day


class Files(unittest.TestCase):
    def build(self, dest, newest="2026-12-21"):
        out = {g: {c: [["2026-12-21", 1.0]] for c in (f"C{i:03d}" for i in range(bh.MIN_CODES))} for g in bh.GRAINS}
        return bh.write(out, newest, dest)

    def test_write_layout_and_content(self):
        with tempfile.TemporaryDirectory() as t:
            dest = Path(t) / "history"
            meta = self.build(dest)
            self.assertEqual(meta["currencies"], bh.MIN_CODES)
            doc = json.loads((dest / "week" / "C000.json").read_text())
            self.assertEqual(doc, {"code": "C000", "base": "USD", "grain": "week", "points": [["2026-12-21", 1.0]]})
            self.assertFalse((dest.parent / "history.tmp").exists())

    def test_rewriting_replaces_the_old_files(self):
        with tempfile.TemporaryDirectory() as t:
            dest = Path(t) / "history"
            self.build(dest)
            (dest / "day" / "OLD.json").write_text("{}")
            self.build(dest)
            self.assertFalse((dest / "day" / "OLD.json").exists())

    def test_up_to_date_only_for_the_same_rates_date_and_a_full_set(self):
        with tempfile.TemporaryDirectory() as t:
            dest = Path(t) / "history"
            rates = Path(t) / "latest_usd.yaml"
            rates.write_text(json.dumps({"rates_date": "2026-12-21"}))
            self.assertFalse(bh.up_to_date(dest, rates))  # nothing built yet
            self.build(dest)
            self.assertTrue(bh.up_to_date(dest, rates))
            rates.write_text(json.dumps({"rates_date": "2026-12-22"}))
            self.assertFalse(bh.up_to_date(dest, rates))  # a new day
            rates.write_text(json.dumps({"rates_date": "2026-12-21"}))
            (dest / "month" / "C000.json").unlink()
            for f in list((dest / "month").glob("*.json"))[:5]:
                f.unlink()
            self.assertFalse(bh.up_to_date(dest, rates))  # incomplete
            rates.write_text("not json")
            self.assertFalse(bh.up_to_date(dest, rates))


if __name__ == "__main__":
    unittest.main()
