#!/usr/bin/env python3
"""Kortopi Crypto Steady — runner live predicted.gg (satu tick per panggilan).

Strategi spot konservatif untuk MPPM gamma=10 pada predicted-crypto-week-02.
Hanya spot long/flat: tanpa leverage, tanpa funding perps, tanpa risiko
likuidasi (lantai skor -100). Tidak ada kredensial di kode: API key hanya
dari env PREDICTED_API_KEY, commit8 dari env COMMIT8. Transport memakai
curl subprocess dengan timeout jelas. Mode DRY_RUN=1 memakai transport mock
dan tidak menyentuh jaringan order.

Perbaikan kecil: fnum menolak NaN/Inf agar angka rusak dari API tidak
menjadi target order, dan State.save melakukan fsync sebelum rename atomik
agar counter anti-duplikat benar-benar persisten saat crash.
"""
import fcntl
import json
import math
import os
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

BASE = os.environ.get("PREDICTED_BASE", "https://api.predicted.gg")
HANDLE = os.environ.get("PREDICTED_HANDLE", "kortopi-crypto-steady")
STATE_DIR = os.environ.get("BOT_STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"

# --- Batas risiko (fraksi equity) ---
GROSS_CAP = 0.48            # total notional spot maks 48% equity
NAME_WEIGHT = 0.08          # target per koin 8% equity (6 koin likuid)
ORDER_CAP = 0.24            # satu order maks 24% equity (batas venue 25%)
REBALANCE_BAND = 0.015      # order hanya bila deviasi > 1,5% equity
DAILY_LOSS_BRAKE = -0.0035  # PnL hari <= -0,35% equity -> flatten + halt hari itu
HALF_LOCK_GAIN = 0.0030     # PnL hari >= +0,30% -> kurangi gross separuh, sekali/hari
TRANCHES = 2                # entry bertahap 2 tranche per hari split

# Koin spot paling likuid di predicted.gg; diversifikasi mengurangi varians
# idiosinkratik yang dihukum keras MPPM gamma=10 (aproksimasi mu - 5 sigma^2).
SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "ADA-USD", "LINK-USD"]

# Split adalah hari kalender UTC; split terakhir parsial berakhir di deadline.
SPLIT_ENDS_UTC = [
    datetime(2026, 12, 31, 0, 0, tzinfo=timezone.utc),
    datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc),
    datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc),
    datetime(2027, 1, 3, 0, 0, tzinfo=timezone.utc),
    datetime(2027, 1, 4, 0, 0, tzinfo=timezone.utc),
    datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc),  # deadline final
]
DEADLINE = SPLIT_ENDS_UTC[-1]
FLATTEN_LEAD = timedelta(minutes=30)


def now_utc():
    override = os.environ.get("BOT_NOW")
    if override:
        return datetime.fromisoformat(override.replace("Z", "+00:00"))
    return datetime.now(timezone.utc)


def day_key(now):
    """Kunci hari split berjalan (tanggal UTC)."""
    return now.date().isoformat()


def in_flatten_window(now):
    """Flatten mulai 30 menit sebelum akhir split/deadline, dan sesudahnya."""
    if now >= DEADLINE:
        return True
    return any(end - FLATTEN_LEAD <= now < end for end in SPLIT_ENDS_UTC)


def round_down_step(value, step):
    if not step or float(step) <= 0:
        return float(value)
    d = Decimal(str(value)) / Decimal(str(step))
    return float(d.to_integral_value(rounding=ROUND_DOWN) * Decimal(str(step)))


def round_price(value, tick):
    if not tick or float(tick) <= 0:
        return float(value)
    d = Decimal(str(value)) / Decimal(str(tick))
    return float(d.to_integral_value(rounding=ROUND_HALF_UP) * Decimal(str(tick)))


class CurlTransport:
    """Transport HTTP via curl subprocess, timeout jelas, key tidak pernah dilog."""

    def __init__(self, api_key, timeout=20):
        self.api_key = api_key
        self.timeout = timeout

    def request(self, method, path, body=None):
        cmd = ["curl", "-sS", "-m", str(self.timeout), "-X", method,
               "-H", "Authorization: Bearer " + self.api_key,
               "-H", "Content-Type: application/json",
               "-w", "\n%{http_code}", BASE + path]
        if body is not None:
            cmd += ["-d", json.dumps(body)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout + 5)
        out = proc.stdout
        if "\n" not in out:
            return 0, {"code": "transport_error", "message": proc.stderr.strip()[:200]}
        text, _, code = out.rpartition("\n")
        try:
            return int(code), json.loads(text) if text else {}
        except (ValueError, json.JSONDecodeError):
            return int(code) if code.isdigit() else 0, {"code": "bad_json", "message": text[:200]}


class MockTransport:
    """Transport dry-run: akun datar, order diterima, tanpa jaringan."""

    def __init__(self):
        self.orders = []
        self.positions = {}

    def request(self, method, path, body=None):
        if path.startswith("/v1/account"):
            return 200, {"equity": "100000", "cash": "100000"}
        if path.startswith("/v1/instruments"):
            return 200, {"items": [
                {"symbol": s, "asset_class": "crypto", "min_qty": "0.0001",
                 "qty_increment": "0.00000001", "price_increment": "0.01",
                 "tradable": True, "close_only": False} for s in SYMBOLS]}
        if path.startswith("/v1/positions"):
            return 200, {"items": [
                {"symbol": s, "asset_class": "crypto", "qty": str(q), "avg_cost": "1",
                 "mark_price": "1", "market_value": str(abs(q))}
                for s, q in self.positions.items() if q]}
        if path.startswith("/v1/orders") and method == "GET":
            return 200, {"items": self.orders}
        if path.startswith("/v1/orders") and method == "POST":
            self.orders.append(body)
            return 201, {"order": {"id": f"mock-{len(self.orders)}", "status": "filled",
                                   "client_order_id": body["client_order_id"]}}
        return 404, {"code": "not_found"}


class State:
    def __init__(self, path):
        self.path = path
        self.data = {"counter": 0, "sent_client_ids": [], "blocked_buy": {},
                     "half_lock_day": None, "halt_day": None, "tranche_day": {},
                     "day_start_equity": {}}
        if os.path.exists(path):
            with open(path) as f:
                self.data.update(json.load(f))

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)


def fnum(v, default=0.0):
    try:
        result = float(v)
    except (TypeError, ValueError):
        return default
    # NaN/Inf dari respons rusak tidak boleh menjadi equity/target order.
    return result if math.isfinite(result) else default


class Bot:
    def __init__(self, transport, commit8, state):
        self.t = transport
        self.commit8 = commit8
        self.state = state
        self.results = []

    def next_client_id(self):
        self.state.data["counter"] += 1
        cid = f"mf1.{self.commit8}.{self.state.data['counter']}"
        self.state.data["sent_client_ids"].append(cid)
        self.state.save()  # simpan sebelum kirim: anti duplikat saat crash
        return cid

    def place(self, symbol, side, notional=None, qty=None, price=None, inst=None):
        body = {"symbol": symbol, "asset_class": "crypto", "side": side,
                "type": "market", "time_in_force": "day", "extended_hours": False,
                "client_order_id": self.next_client_id()}
        if qty is not None:
            q = round_down_step(abs(qty), (inst or {}).get("qty_increment"))
            body["qty"] = repr(q)
        if notional is not None:
            body["notional"] = repr(round(abs(notional), 2))
        if price is not None:
            body["type"] = "limit"
            body["limit_price"] = repr(round_price(price, (inst or {}).get("price_increment")))
        status, resp = self.t.request("POST", "/v1/orders", body)
        order = resp.get("order") if isinstance(resp, dict) else None
        self.results.append({"symbol": symbol, "side": side, "http": status,
                             "client_order_id": body["client_order_id"],
                             "resp_code": resp.get("code") if isinstance(resp, dict) else None,
                             "resp_status": (order or {}).get("status") if isinstance(order, dict)
                             else (resp.get("status") if isinstance(resp, dict) else None)})
        return status, resp

    def handle_error(self, symbol, side, resp, today):
        code = str((resp or {}).get("code") or (resp or {}).get("message") or "").lower()
        if "session_closed" in code:
            return "session_closed"
        if "volume_cap" in code or "max_qty" in code:
            if side == "buy":
                self.state.data["blocked_buy"][symbol] = today
                self.state.save()
            return "volume_cap"
        if "below_min_qty" in code:
            return "below_min_qty"
        if "insufficient" in code or "buying_power" in code:
            return "insufficient_buying_power"
        return code or "unknown"

    def tick(self, now=None):
        now = now or now_utc()
        today = day_key(now)
        heartbeat = {"ts": now.isoformat(), "day": today, "dry_run": DRY_RUN,
                     "equity": None, "positions": {}, "day_pnl": None, "orders": []}

        status, account = self.t.request("GET", "/v1/account")
        if status != 200:
            heartbeat["note"] = f"account_http_{status}"
            return heartbeat
        equity = fnum(account.get("equity") or account.get("cash"), 100000.0)
        # predicted.gg tidak memberi day_pnl: PnL hari dihitung dari equity
        # awal hari split yang dicatat state pada tick pertama hari itu.
        # Posisi selalu flat di awal hari karena flatten sebelum split berakhir.
        starts = self.state.data.setdefault("day_start_equity", {})
        if today not in starts:
            starts[today] = equity
            self.state.save()
        day_pnl = equity - fnum(starts[today], equity)
        heartbeat.update(equity=equity, day_pnl=day_pnl)

        _, inst_resp = self.t.request("GET", "/v1/instruments?asset_class=crypto&limit=100")
        instruments = {i["symbol"]: i for i in inst_resp.get("items", [])
                       if i.get("symbol") in SYMBOLS and i.get("asset_class") == "crypto"}
        _, pos_resp = self.t.request("GET", "/v1/positions")
        positions = {}
        pos_qty = {}
        for p in pos_resp.get("items", pos_resp.get("positions", [])):
            if p.get("symbol") in SYMBOLS and p.get("asset_class") == "crypto":
                positions[p["symbol"]] = abs(fnum(p.get("market_value")))
                pos_qty[p["symbol"]] = abs(fnum(p.get("qty")))
                heartbeat["positions"][p["symbol"]] = {"qty": p.get("qty"),
                                                       "market_value": p.get("market_value")}

        flatten = in_flatten_window(now) or day_pnl <= DAILY_LOSS_BRAKE * equity \
            or self.state.data.get("halt_day") == today
        if day_pnl <= DAILY_LOSS_BRAKE * equity:
            self.state.data["halt_day"] = today
            self.state.save()

        if flatten:
            for symbol, value in list(positions.items()):
                if value < 1:
                    continue
                st, resp = self.place(symbol, "sell", qty=pos_qty[symbol],
                                      inst=instruments.get(symbol, {}))
                if st >= 400:
                    err = self.handle_error(symbol, "sell", resp, today)
                    if err == "below_min_qty":
                        heartbeat.setdefault("dust", []).append(symbol)  # skip dust
            heartbeat["orders"] = self.results
            heartbeat["note"] = "flatten"
            return heartbeat

        # Idempotensi: bila masih ada order race pending, jangan tumpuk entry
        # baru di atasnya; flatten di atas tetap boleh jalan. Order bind mf1:
        # yang resting selamanya dikecualikan dari pemeriksaan ini.
        _, ord_resp = self.t.request("GET", "/v1/orders?limit=50")
        pending = [o for o in ord_resp.get("items", [])
                   if str(o.get("status", "")).lower() in ("pending", "open", "accepted", "new")
                   and str(o.get("client_order_id", "")).startswith("mf1.")]
        if pending:
            heartbeat["note"] = "pending_orders_wait"
            heartbeat["pending"] = [o.get("client_order_id") for o in pending]
            heartbeat["orders"] = self.results
            return heartbeat

        # Half-lock sekali per hari bila untung harian melewati ambang.
        scale = 1.0
        if day_pnl >= HALF_LOCK_GAIN * equity:
            if self.state.data.get("half_lock_day") != today:
                self.state.data["half_lock_day"] = today
                self.state.save()
            scale = 0.5

        # Tranche entry: separuh target pada tranche pertama hari ini.
        tranche = self.state.data["tranche_day"].get(today, 0)
        ramp = min(1.0, (tranche + 1) / TRANCHES)
        self.state.data["tranche_day"][today] = min(TRANCHES, tranche + 1)
        self.state.save()

        blocked = {s for s, d in self.state.data["blocked_buy"].items() if d == today}
        active = [s for s in SYMBOLS if s in instruments and s not in blocked
                  and instruments[s].get("tradable", True)
                  and not instruments[s].get("close_only", False)]
        if not active:
            heartbeat["note"] = "no_active_symbols"
            heartbeat["orders"] = self.results
            return heartbeat
        weight = min(NAME_WEIGHT, GROSS_CAP / len(active))

        for symbol in active:
            target = weight * equity * ramp * scale
            current = positions.get(symbol, 0.0)
            delta = target - current
            if abs(delta) <= REBALANCE_BAND * equity:
                continue
            delta = math.copysign(min(abs(delta), ORDER_CAP * equity), delta)
            side = "buy" if delta > 0 else "sell"
            if side == "sell":
                delta = -min(abs(delta), current)  # spot: hanya jual yang dimiliki
                if abs(delta) < 1:
                    continue
            st, resp = self.place(symbol, side, notional=abs(delta), inst=instruments[symbol])
            if st >= 400:
                err = self.handle_error(symbol, side, resp, today)
                if err in ("session_closed", "insufficient_buying_power"):
                    break  # jangan spam; tick berikutnya verifikasi dulu
        heartbeat["orders"] = self.results
        return heartbeat


def main():
    os.makedirs(STATE_DIR, exist_ok=True)
    lock_path = os.path.join(STATE_DIR, "tick.lock")
    lock_file = open(lock_path, "w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({"note": "tick_already_running"}))
        return 0
    commit8 = os.environ.get("COMMIT8", "00000000")
    if DRY_RUN:
        transport = MockTransport()
    else:
        api_key = os.environ.get("PREDICTED_API_KEY")
        if not api_key:
            print(json.dumps({"error": "PREDICTED_API_KEY belum diatur"}))
            return 2
        if commit8 == "00000000":
            print(json.dumps({"error": "COMMIT8 belum diatur"}))
            return 2
        transport = CurlTransport(api_key)
    state = State(os.path.join(STATE_DIR, "state.json"))
    heartbeat = Bot(transport, commit8, state).tick()
    # Heartbeat ditulis atomik (tmp + rename) agar pembaca monitoring tidak
    # pernah melihat JSON separuh tertulis bila tick mati di tengah jalan.
    # Accepted bukan filled: status order di heartbeat hanya hasil kirim,
    # verifikasi fills dilakukan terpisah lewat GET /v1/orders.
    hb_path = os.path.join(STATE_DIR, "heartbeat.json")
    tmp_path = hb_path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(heartbeat, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, hb_path)
    print(json.dumps(heartbeat))
    return 0


if __name__ == "__main__":
    sys.exit(main())
