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


class TestRounding(unittest.TestCase):
    def test_qty_round_down(self):
        self.assertEqual(bot.round_down_step(1.23456789, 0.00000001), 1.23456789)

    def test_price_round_tick(self):
        self.assertAlmostEqual(bot.round_price(123.456, 0.01), 123.46)


class TestSchedule(unittest.TestCase):
    def test_flatten_before_split_end(self):
        self.assertTrue(bot.in_flatten_window(datetime(2026, 12, 30, 23, 35, tzinfo=timezone.utc)))
        self.assertFalse(bot.in_flatten_window(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)))

    def test_flatten_before_deadline(self):
        self.assertTrue(bot.in_flatten_window(datetime(2027, 1, 4, 21, 30, tzinfo=timezone.utc)))
        self.assertTrue(bot.in_flatten_window(datetime(2027, 1, 4, 22, 0, tzinfo=timezone.utc)))


class TestTick(unittest.TestCase):
    def test_entry_orders_tagged_and_capped(self):
        b = make_bot()
        hb = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(len(hb["orders"]), 6)
        for o in hb["orders"]:
            self.assertRegex(o["client_order_id"], r"^mf1\.abcd1234\.\d+$")
        notionals = [float(o["notional"]) for o in b.t.orders]
        self.assertTrue(all(n <= 0.24 * 100000 for n in notionals))
        self.assertLessEqual(sum(notionals), 0.48 * 100000 + 1)
        self.assertTrue(all(o["asset_class"] == "crypto" for o in b.t.orders))
        self.assertTrue(all(o["side"] == "buy" for o in b.t.orders))

    def test_counter_unique_across_ticks(self):
        b = make_bot()
        b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        b.tick(datetime(2026, 12, 30, 13, 0, tzinfo=timezone.utc))
        ids = [o["client_order_id"] for o in b.t.orders]
        self.assertEqual(len(ids), len(set(ids)))

    def test_volume_cap_blocks_buy(self):
        class CapTransport(bot.MockTransport):
            def request(self, method, path, body=None):
                if method == "POST":
                    return 422, {"code": "volume_cap"}
                return super().request(method, path, body)
        b = make_bot(CapTransport())
        b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        self.assertTrue(b.state.data["blocked_buy"])

    def test_daily_brake_flattens(self):
        class LossTransport(bot.MockTransport):
            def request(self, method, path, body=None):
                if path.startswith("/v1/account"):
                    return 200, {"equity": "99600", "cash": "90000"}
                return super().request(method, path, body)
        b = make_bot(LossTransport())
        b.state.data["day_start_equity"] = {"2026-12-30": 100000.0}
        b.t.positions = {"BTC-USD": 100}
        hb = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(hb["note"], "flatten")
        self.assertTrue(all(o["side"] == "sell" for o in b.t.orders))


if __name__ == "__main__":
    unittest.main()
