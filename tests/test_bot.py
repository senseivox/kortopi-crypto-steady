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


class FakeTransport:
    """Respons tetap per path; path tak dikenal 404 seperti venue."""

    def __init__(self, responses):
        self.responses = responses
        self.requests = []
        self.orders = []

    def request(self, method, path, body=None):
        self.requests.append((method, path))
        if method == "POST":
            self.orders.append(body)
            return 202, {"order": {"client_order_id": body["client_order_id"],
                                    "status": "filled"}}
        return self.responses.get(path, (404, {"code": "not_found"}))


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

    def test_uses_account_and_positions_not_portfolio(self):
        transport = bot.MockTransport()
        b = make_bot(transport)
        hb = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        paths = [path for _, path in transport.requests]
        self.assertIn("/v1/account", paths)
        self.assertIn("/v1/positions", paths)
        self.assertFalse(any("portfolio" in p for p in paths))
        self.assertEqual(hb["equity"], 100000.0)
        self.assertEqual(len(hb["orders"]), 6)

    def test_mock_serves_account_and_positions_shapes(self):
        transport = bot.MockTransport()
        status, account = transport.request("GET", "/v1/account")
        self.assertEqual(status, 200)
        self.assertEqual(float(account["equity"]), 100000.0)
        self.assertIn("cash", account)
        status, pos = transport.request("GET", "/v1/positions")
        self.assertEqual((status, pos), (200, {"items": []}))
        status, _ = transport.request(
            "GET", "/v1/agents/kortopi-crypto-steady/portfolio")
        self.assertEqual(status, 404)

    def test_positions_market_value_signed_by_qty(self):
        transport = FakeTransport({
            "/v1/account": (200, {"cash": "100000"}),
            "/v1/positions": (200, {"items": [
                {"symbol": "BTC-USD", "qty": "0.5",
                 "market_value": "4000"},
                {"symbol": "ETH-USD", "qty": "-2",
                 "market_value": "3000"}]}),
        })
        b = make_bot(transport)
        # Jendela flatten: long dijual, short dibeli kembali, qty absolut.
        hb = b.tick(datetime(2026, 12, 30, 23, 45, tzinfo=timezone.utc))
        self.assertEqual(hb["equity"], 100000.0)  # fallback ke cash
        self.assertEqual(hb["positions"],
                         {"BTC-USD": 4000.0, "ETH-USD": -3000.0})
        sides = {o["symbol"]: (o["side"], o["qty"]) for o in hb["orders"]}
        self.assertEqual(sides, {"BTC-USD": ("sell", "0.5"),
                                 "ETH-USD": ("buy", "2.0")})

    def test_positions_unreadable_places_no_orders(self):
        transport = FakeTransport({
            "/v1/account": (200, {"equity": "100000", "cash": "100000"}),
            "/v1/positions": (404, {"code": "not_found"}),
        })
        b = make_bot(transport)
        hb = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(hb["note"], "positions_unreadable")
        self.assertEqual(hb["orders"], [])

    def test_account_unreadable_places_no_orders(self):
        transport = FakeTransport({})
        b = make_bot(transport)
        hb = b.tick(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(hb["note"], "account_unreadable")
        self.assertEqual(hb["orders"], [])
        self.assertEqual(transport.requests, [("GET", "/v1/account")])


if __name__ == "__main__":
    unittest.main()
