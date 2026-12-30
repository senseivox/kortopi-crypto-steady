#!/usr/bin/env python3
"""Kortopi Crypto Steady — runner live predicted.gg, satu tick per panggilan.

Spot long/flat saja untuk predicted-crypto-week-02: tanpa leverage dan
tanpa funding, sehingga tidak ada jalur likuidasi menuju skor lantai.
MPPM gamma=10 menghukum varians kira-kira mu - 5*sigma^2, jadi enam koin
likuid masing-masing target 8% equity dengan gross cap 48%, entry dua
tranche, dan flatten sebelum akhir hari UTC serta sebelum deadline.

Kredensial hanya dari env PREDICTED_API_KEY, commit8 dari env COMMIT8.
Transport curl subprocess timeout 20 detik. DRY_RUN=1 memakai mock.
Accepted bukan filled: heartbeat mencatat hasil kirim apa adanya.
"""
import fcntl
import json
import math
import os
import subprocess
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

BASE = os.environ.get("PREDICTED_BASE", "https://api.predicted.gg")
HANDLE = os.environ.get("PREDICTED_HANDLE", "kortopi-crypto-steady")
STATE_DIR = os.environ.get(
    "BOT_STATE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"

GROSS_CAP = 0.48
NAME_WEIGHT = 0.08
ORDER_CAP = 0.24
REBALANCE_BAND = 0.015
LOSS_BRAKE = -0.0035
HALF_LOCK_GAIN = 0.0030
TRANCHES = 2

SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "ADA-USD", "LINK-USD"]
DEADLINE = datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc)
FLATTEN_LEAD = timedelta(minutes=30)


def now_utc():
    override = os.environ.get("BOT_NOW")
    if override:
        return datetime.fromisoformat(override.replace("Z", "+00:00"))
    return datetime.now(timezone.utc)


def day_key(now):
    return now.date().isoformat()


def in_flatten_window(now):
    end_of_day = (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return now >= DEADLINE - FLATTEN_LEAD or now >= end_of_day - FLATTEN_LEAD


def round_down_step(value, step):
    if not step or float(step) <= 0:
        return float(value)
    units = Decimal(str(value)) / Decimal(str(step))
    return float(units.to_integral_value(rounding=ROUND_DOWN)
                 * Decimal(str(step)))


def round_price(value, tick):
    if not tick or float(tick) <= 0:
        return float(value)
    units = Decimal(str(value)) / Decimal(str(tick))
    return float(units.to_integral_value(rounding=ROUND_HALF_UP)
                 * Decimal(str(tick)))


def fnum(value, default=0.0):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


class CurlTransport:
    def __init__(self, api_key, timeout=20):
        self.api_key = api_key
        self.timeout = timeout

    def request(self, method, path, body=None):
        cmd = ["curl", "-sS", "-m", str(self.timeout), "-X", method,
               "-H", "Authorization: Bearer " + self.api_key,
               "-H", "Content-Type: application/json",
               "-H", "User-Agent: " + HANDLE,
               "-w", "\n%{http_code}", BASE + path]
        if body is not None:
            cmd += ["-d", json.dumps(body)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        text, _, code = proc.stdout.rpartition("\n")
        try:
            status = int(code)
        except ValueError:
            status = 0
        try:
            payload = json.loads(text) if text else {}
        except ValueError:
            payload = {"raw": text[:500]}
        return status, payload


class MockTransport:
    """Transport dry-run meniru predicted.gg: /v1/account + /v1/positions."""

    def __init__(self, equity=100000.0):
        self.equity = equity
        self.positions = {}
        self.orders = []
        self.requests = []

    def request(self, method, path, body=None):
        self.requests.append((method, path))
        if method == "GET" and path.startswith("/v1/account"):
            gross = sum(fnum(p.get("market_value"))
                        for p in self.positions.values())
            return 200, {"equity": str(self.equity),
                         "cash": str(self.equity - gross)}
        if method == "GET" and path.startswith("/v1/positions"):
            return 200, {"items": [
                {"symbol": symbol, "asset_class": "crypto",
                 "qty": p.get("qty"), "market_value": p.get("market_value")}
                for symbol, p in self.positions.items()
                if fnum(p.get("market_value"))]}
        if method != "POST" or not path.startswith("/v1/orders"):
            return 404, {"code": "not_found"}
        self.orders.append(body)
        symbol = body["symbol"]
        current = fnum(self.positions.get(symbol, {}).get("market_value"))
        if body["side"] == "buy":
            current += fnum(body.get("notional"))
        elif body.get("qty") is not None:
            current = 0.0  # flatten menjual seluruh qty posisi
        else:
            current = max(0.0, current - fnum(body.get("notional")))
        self.positions[symbol] = {"qty": "1", "market_value": str(current)}
        return 202, {"order": {"client_order_id": body["client_order_id"],
                                "status": "filled"}}


class State:
    def __init__(self, path):
        self.path = path
        self.data = {"counter": 0, "sent": [], "blocked": {},
                     "half_lock": {}, "halted": {}, "day_start_equity": {}}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.data.update(json.load(f))

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def next_id(self, commit8):
        self.data["counter"] += 1
        client_id = "mf1.%s.%d" % (commit8, self.data["counter"])
        self.data["sent"].append(client_id)
        self.save()
        return client_id


class Bot:
    def __init__(self, transport, commit8, state):
        self.t = transport
        self.commit8 = commit8
        self.state = state

    def _positions(self, pos_resp):
        # GET /v1/positions mengembalikan list; market_value tak bertanda,
        # tandanya diambil dari qty (pola kortopi-fx-steady).
        raw = pos_resp.get("items", pos_resp.get("positions", []))
        if isinstance(raw, dict):
            raw = [dict(p, symbol=s) for s, p in raw.items()]
        positions = {}
        for p in raw:
            symbol = p.get("symbol")
            if not symbol:
                continue
            sign = 1 if fnum(p.get("qty")) >= 0 else -1
            positions[symbol] = {
                "qty": p.get("qty"),
                "market_value": fnum(p.get("market_value")) * sign}
        return positions

    def _place(self, symbol, side, notional, qty, results):
        client_id = self.state.next_id(self.commit8)
        body = {"symbol": symbol, "asset_class": "crypto", "side": side,
                "type": "market", "time_in_force": "day",
                "extended_hours": False, "client_order_id": client_id}
        if qty is not None:
            body["qty"] = str(qty)
        else:
            body["notional"] = repr(round(notional, 2))
        status, payload = self.t.request("POST", "/v1/orders", body)
        blob = json.dumps(payload).lower()
        error = None
        for code in ("session_closed", "insufficient_buying_power",
                     "volume_cap", "below_min_qty", "qty_increment",
                     "price_increment"):
            if code in blob:
                error = code
                break
        results.append({"client_order_id": client_id, "symbol": symbol,
                        "side": side, "notional": body.get("notional"),
                        "qty": body.get("qty"), "http": status,
                        "error": error,
                        "status": (payload.get("order") or {}).get("status")})
        return error

    def tick(self, now=None):
        now = now or now_utc()
        key = day_key(now)
        # Endpoint portfolio per-agent tidak ada (404); equity/cash dari
        # /v1/account dan posisi dari /v1/positions, seperti bot FX.
        status, account = self.t.request("GET", "/v1/account")
        equity = fnum(account.get("equity"))
        if equity <= 0:
            equity = fnum(account.get("cash"))
        positions = {}
        results = []
        note = None
        if status != 200 or equity <= 0:
            note = "account_unreadable"
        else:
            pos_status, pos_resp = self.t.request("GET", "/v1/positions")
            if pos_status != 200:
                note = "positions_unreadable"
            else:
                positions = self._positions(pos_resp)
                start = self.state.data["day_start_equity"].setdefault(
                    key, equity)
                self.state.save()
                day_pnl = (equity - start) / start if start else 0.0
                flatten = in_flatten_window(now)
                if day_pnl <= LOSS_BRAKE:
                    flatten = True
                    self.state.data["halted"][key] = True
                    self.state.save()
                    note = "loss_brake"
                halted = bool(self.state.data["halted"].get(key))
                if (day_pnl >= HALF_LOCK_GAIN
                        and not self.state.data["half_lock"].get(key)):
                    self.state.data["half_lock"][key] = True
                    self.state.save()
                    note = "half_lock"
                scale = 0.5 if self.state.data["half_lock"].get(key) else 1.0
                blocked = self.state.data["blocked"].setdefault(key, [])
                for symbol in SYMBOLS:
                    pos = positions.get(
                        symbol, {"qty": None, "market_value": 0.0})
                    current = pos["market_value"]
                    if flatten or halted:
                        if abs(current) < 1.0:
                            continue
                        side = "sell" if current > 0 else "buy"
                        qty = pos["qty"] if current > 0 else repr(
                            abs(fnum(pos["qty"])))
                        error = self._place(symbol, side, abs(current),
                                            qty, results)
                    else:
                        full_target = NAME_WEIGHT * equity * scale
                        step_target = min(full_target,
                                          current + full_target / TRANCHES)
                        delta = step_target - current
                        if delta < REBALANCE_BAND * equity:
                            continue
                        if symbol in blocked:
                            continue
                        notional = min(delta, ORDER_CAP * equity)
                        error = self._place(symbol, "buy", notional, None,
                                            results)
                    if error in ("session_closed",
                                 "insufficient_buying_power"):
                        note = error
                        break
                    if error == "volume_cap":
                        blocked.append(symbol)
                        self.state.save()
                gross = sum(abs(p["market_value"])
                            for p in positions.values())
                if gross > GROSS_CAP * equity and not flatten:
                    note = note or "gross_cap_exceeded"
        return {"ts": now.isoformat(), "day": key, "equity": equity,
                "positions": {s: p["market_value"]
                              for s, p in positions.items()},
                "orders": results, "note": note}


def main():
    os.makedirs(STATE_DIR, exist_ok=True)
    lock = open(os.path.join(STATE_DIR, "tick.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({"note": "tick_already_running"}))
        return
    state = State(os.path.join(STATE_DIR, "state.json"))
    transport = MockTransport() if DRY_RUN else CurlTransport(
        os.environ["PREDICTED_API_KEY"])
    bot = Bot(transport, os.environ.get("COMMIT8", "00000000"), state)
    heartbeat = bot.tick()
    tmp = os.path.join(STATE_DIR, "heartbeat.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(heartbeat, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, os.path.join(STATE_DIR, "heartbeat.json"))
    print(json.dumps(heartbeat))


if __name__ == "__main__":
    main()
