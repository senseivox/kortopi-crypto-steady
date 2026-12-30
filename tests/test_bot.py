import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bot


def make_bot(transport=None):
    tmp = tempfile.mkdtemp()
    state = bot.State(os.path.join(tmp, "state.json"))
    return bot.Bot(transport or bot.MockTransport(), "abcd1234", state)


class TestHelpers(unittest.TestCase):
    def test_round_down_step(self):
        self.assertEqual(bot.round_down_step(0.237, 0.01), 0.23)

    def test_round_price(self):
        self.assertAlmostEqual(bot.round_price(12.345, 0.01), 12.35)

    def test_fnum_rejects_nan_inf(self):
        self.assertEqual(bot.fnum(float("nan")), 0.0)
        self.assertEqual(bot.fnum("inf"), 0.0)

    def test_flatten_window(self):
        self.assertTrue(bot.in_flatten_window(
            datetime(2027, 1, 4, 21, 40, tzinfo=timezone.utc)))
        self.assertFalse(bot.in_flatten_window(
            datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)))


class TestTick(unittest.TestCase):
    def test_entry_orders_tagged_and_capped(self):
        b = make_bot()
        hb = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(len(hb["orders"]), 6)
        for order in hb["orders"]:
            self.assertRegex(order["client_order_id"], r"^mf1\.abcd1234\.\d+$")
            self.assertEqual(order["side"], "buy")
            self.assertLessEqual(float(order["notional"]), 0.24 * 100000)
        total = sum(float(o["notional"]) for o in hb["orders"])
        self.assertLessEqual(total, 0.48 * 100000 + 1)

    def test_counter_unique_across_ticks(self):
        b = make_bot()
        first = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        second = b.tick(datetime(2026, 12, 30, 12, 15, tzinfo=timezone.utc))
        ids = [o["client_order_id"] for o in first["orders"] + second["orders"]]
        self.assertEqual(len(ids), len(set(ids)))


if __name__ == "__main__":
    unittest.main()
