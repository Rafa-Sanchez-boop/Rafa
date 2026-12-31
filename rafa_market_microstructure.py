"""Read-only market feed and shadow execution audit. Never sends exchange orders."""
import base64
import json
import logging
import os
import threading
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from math import floor
from urllib.parse import quote

import requests
import websocket

log = logging.getLogger("rafa-market-feed")
D = Decimal
MAX_AGE = 5.0
BOOK_BASE = "https://external-api.kalshi.com/trade-api/v2"
KRAKEN_WS = "wss://ws.kraken.com/v2"
KALSHI_WS = "wss://external-api-ws.kalshi.com/trade-api/ws/v2"
BUDGET = D("100")


def num(value):
    try:
        x = D(str(value))
        return x if x.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def levels(rows, cents=False):
    out = {}
    for row in rows or []:
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            continue
        p, q = map(num, row)
        if p is None or q is None:
            continue
        p = p / 100 if cents else p
        if 0 < p < 1 and q > 0:
            out[p] = out.get(p, D(0)) + q
    return out


def rest_book(data):
    fp = data.get("orderbook_fp")
    if isinstance(fp, dict):
        return {"yes": levels(fp.get("yes_dollars")), "no": levels(fp.get("no_dollars"))}
    old = data.get("orderbook")
    if isinstance(old, dict):
        return {"yes": levels(old.get("yes"), True), "no": levels(old.get("no"), True)}
    return None


def ladders(book, side):
    own = "yes" if side == "UP" else "no"
    other = "no" if own == "yes" else "yes"
    bids = sorted(book[own].items(), reverse=True)
    asks = sorted((1-p, q) for p, q in book[other].items())
    if not bids or not asks or bids[0][0] > asks[0][0]:
        return None
    return bids, asks


def estimated_fee(qty, price):
    # Standard taker model, estimated only; market-specific schedules may differ.
    return (D("0.07") * qty * price * (1-price)).quantize(D(".01"), rounding=ROUND_CEILING)


def shadow_execution(book, side, budget=BUDGET):
    pair = ladders(book, side)
    if not pair:
        return None
    bids, asks = pair
    cost, fees, qty = D(0), D(0), 0
    for price, size in asks:
        n = min(floor(size), floor(max(D(0), budget-cost-fees)/price))
        while n > 0 and cost + fees + n * price + estimated_fee(n, price) > budget:
            n -= 1
        if n:
            cost += n * price
            fees += estimated_fee(n, price)
            qty += n
    if not qty:
        return None
    sold, proceeds, sell_fee = 0, D(0), D(0)
    for price, size in bids:
        n = min(floor(size), qty-sold)
        if n:
            proceeds += n * price
            sell_fee += estimated_fee(n, price)
            sold += n
        if sold == qty:
            break
    buy_avg = cost / qty
    sell_avg = proceeds / sold if sold else None
    return {
        "budget": float(budget), "qty": qty, "best_ask": float(asks[0][0]),
        "buy_avg": float(buy_avg), "buy_slippage": float(buy_avg-asks[0][0]),
        "buy_cost": float(cost), "buy_fee_est": float(fees),
        "best_bid": float(bids[0][0]), "sell_qty": sold,
        "sell_avg": float(sell_avg) if sell_avg is not None else None,
        "sell_slippage": float(bids[0][0]-sell_avg) if sell_avg is not None else None,
        "sell_fee_est": float(sell_fee), "complete_sale": sold == qty,
        "roundtrip_net_est": float(proceeds-sell_fee-cost-fees) if sold == qty else None,
        "ask_depth": float(sum(q for _, q in asks)), "bid_depth": float(sum(q for _, q in bids)),
    }


class MarketFeed:
    def __init__(self):
        self.lock = threading.RLock()
        self.started = False
        self.tickers = ()
        self.spots = {}
        self.ws_books = {}
        self.rest_books = {}
        self.seq = {}
        self.last_audit = 0
        self.key_id = os.getenv("KALSHI_READ_KEY_ID", "")
        self.private_key = os.getenv("KALSHI_READ_PRIVATE_KEY", "")

    def start(self):
        with self.lock:
            if self.started:
                return
            self.started = True
        threading.Thread(target=self._kraken_loop, daemon=True, name="rafa-kraken-ws").start()
        threading.Thread(target=self._rest_loop, daemon=True, name="rafa-book-rest").start()
        if self.key_id and self.private_key:
            threading.Thread(target=self._kalshi_loop, daemon=True, name="rafa-kalshi-ws").start()
        else:
            log.info("Kalshi depth REST fallback: read WebSocket credentials not configured")
        if os.getenv("RAFA_MARKET_RELAY_SECRET") and os.getenv("RAFA_MARKET_RELAY_SITES_AUTH"):
            threading.Thread(target=self._panel_relay_loop, daemon=True, name="rafa-panel-book-relay").start()
            log.info("Panel market-data relay started; public data only")
        log.info("Rafa read-only market feed and shadow execution audit started")

    def set_tickers(self, tickers):
        self.start()
        clean = tuple(sorted(set(t for t in tickers if isinstance(t, str) and t.startswith(("KXBTC15M-", "KXETH15M-")))))
        with self.lock:
            self.tickers = clean
            for store in (self.ws_books, self.rest_books):
                for ticker in list(store):
                    if ticker not in clean:
                        del store[ticker]

    def _accept_spot(self, message, now=None):
        now = time.time() if now is None else now
        if message.get("channel") != "ticker" or message.get("type") not in ("snapshot", "update"):
            return
        for item in message.get("data", []):
            symbol = item.get("symbol")
            p = num(item.get("last"))
            try:
                event = datetime.fromisoformat(item["timestamp"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError, TypeError):
                continue
            if symbol in ("BTC/USD", "ETH/USD") and p is not None and p > 0 and -2 <= now-event <= MAX_AGE:
                with self.lock:
                    previous = self.spots.get(symbol)
                    if previous is None or event >= previous[1]:
                        self.spots[symbol] = (p, event, now)

    def spot(self, asset):
        self.start()
        now = time.time()
        with self.lock:
            item = self.spots.get(asset + "/USD")
        if item and -2 <= now-item[1] <= MAX_AGE and 0 <= now-item[2] <= MAX_AGE:
            return item[0]
        return None

    def _kraken_loop(self):
        delay = 2
        while True:
            ws = None
            try:
                ws = websocket.create_connection(KRAKEN_WS, timeout=10)
                ws.send(json.dumps({"method": "subscribe", "params": {"channel": "ticker", "symbol": ["BTC/USD", "ETH/USD"], "event_trigger": "trades", "snapshot": True}}))
                log.info("Kraken WebSocket connected; accepting fresh timestamped ticks")
                delay = 2
                while True:
                    self._accept_spot(json.loads(ws.recv()))
            except Exception as exc:
                with self.lock:
                    self.spots.clear()
                log.warning("Kraken WebSocket fallback to REST (%s)", type(exc).__name__)
            finally:
                if ws:
                    ws.close()
            time.sleep(delay)
            delay = min(60, delay * 2)

    def _headers(self):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        key = serialization.load_pem_private_key(self.private_key.replace("\\n", "\n").encode(), password=None)
        stamp = str(int(time.time()*1000))
        signature = key.sign((stamp+"GET/trade-api/ws/v2").encode(), padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32), hashes.SHA256())
        return ["KALSHI-ACCESS-KEY: "+self.key_id, "KALSHI-ACCESS-TIMESTAMP: "+stamp,
                "KALSHI-ACCESS-SIGNATURE: "+base64.b64encode(signature).decode()]

    def _accept_kalshi(self, message, now=None):
        now = time.time() if now is None else now
        kind = message.get("type")
        if kind == "error":
            code = message.get("msg", {}).get("code")
            code = code if isinstance(code, int) else "unspecified"
            raise ValueError("Kalshi subscription error code "+str(code))
        if kind not in ("orderbook_snapshot", "orderbook_delta"):
            return
        m = message.get("msg", {})
        ticker, sid, seq = m.get("market_ticker"), message.get("sid"), message.get("seq")
        if not isinstance(seq, int) or not isinstance(sid, int):
            raise ValueError("Missing sequence")
        with self.lock:
            if ticker not in self.tickers:
                return
            prev = self.seq.get(sid)
            if prev is not None and seq != prev + 1:
                self.ws_books.clear()
                self.seq.clear()
                raise ValueError("Sequence gap")
            if kind == "orderbook_snapshot":
                yes = m.get("yes_dollars_fp", m.get("yes_dollars"))
                no = m.get("no_dollars_fp", m.get("no_dollars"))
                # Empty sides at market transitions may be omitted/null; they
                # have no executable depth, but aren't a connection failure.
                yes = [] if yes is None else yes
                no = [] if no is None else no
                if not isinstance(yes, list) or not isinstance(no, list):
                    raise ValueError("Invalid snapshot")
                self.ws_books[ticker] = ({"yes": levels(yes), "no": levels(no)}, now)
            else:
                if prev is None or ticker not in self.ws_books:
                    raise ValueError("Delta without snapshot")
                book, _ = self.ws_books[ticker]
                side, price, delta = m.get("side"), num(m.get("price_dollars")), num(m.get("delta_fp"))
                if side not in book or price is None or delta is None or not 0 <= price <= 1:
                    raise ValueError("Invalid delta")
                # End-point prices are not executable in this simulator. Keep
                # sequence continuity without adding them to the price ladder.
                if price in (D(0),D(1)):
                    self.seq[sid] = seq
                    return
                updated = book[side].get(price, D(0)) + delta
                if updated < 0:
                    raise ValueError("Negative depth")
                if updated:
                    book[side][price] = updated
                else:
                    book[side].pop(price, None)
                self.ws_books[ticker] = (book, now)
            self.seq[sid] = seq

    def _kalshi_loop(self):
        delay = 2
        while True:
            with self.lock:
                tickers = self.tickers
            if not tickers:
                time.sleep(1)
                continue
            ws = None
            rollover = False
            try:
                ws = websocket.create_connection(KALSHI_WS, header=self._headers(), timeout=3)
                # Opt in to netted per-price deltas to prevent server-side
                # subscription buffer overflow (Kalshi error 25).
                ws.send(json.dumps({"id": 1, "cmd": "subscribe", "params": {
                    "channels": ["orderbook_delta"], "market_tickers": list(tickers),
                    "update_interval_ms": 1000}}))
                log.info("Kalshi read-only WebSocket connected (1000ms batched deltas)")
                connected_at = last_frame = time.monotonic()
                while True:
                    with self.lock:
                        if self.tickers != tickers:
                            rollover = True
                            break
                    try:
                        raw = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        # No valid fresh update means REST is used; heartbeat is not a quote.
                        if time.monotonic() - last_frame >= 20:
                            raise ValueError("WebSocket idle")
                        continue
                    if not raw:
                        raise ValueError("WebSocket closed")
                    last_frame = time.monotonic()
                    self._accept_kalshi(json.loads(raw))
                    # Do not sort all price ladders on every frame. Consumers
                    # validate depth and freshness when requesting a book.
                    if last_frame - connected_at >= 30:
                        delay = 2
            except Exception as exc:
                safe_reasons = {"Missing sequence","Sequence gap","Invalid snapshot","Delta without snapshot","Invalid delta","Negative depth","WebSocket idle","WebSocket closed"}
                reason = str(exc) if isinstance(exc, ValueError) and (str(exc) in safe_reasons or str(exc).startswith("Kalshi subscription error code ")) else type(exc).__name__
                log.warning("Kalshi WebSocket fallback to REST (%s)", reason)
            finally:
                with self.lock:
                    self.ws_books.clear()
                    self.seq.clear()
                if ws:
                    try:
                        ws.close(timeout=1)
                    except Exception:
                        pass
            if not rollover:
                time.sleep(delay)
                delay = min(60, delay*2)

    def _panel_relay_payload(self):
        """Export only sequence-checked, fresh public WebSocket observations."""
        now = time.time()
        payload = {"sentAt": int(now * 1000), "spot": {}, "books": {}}
        with self.lock:
            spots = dict(self.spots)
            tickers = self.tickers
        for asset in ("BTC", "ETH"):
            item = spots.get(asset+"/USD")
            if item:
                price, event, received = item
                if -1 <= now-event <= 4 and 0 <= now-received <= 4:
                    payload["spot"][asset] = {"price": float(price), "eventAt": int(event * 1000),
                                               "receivedAt": int(received * 1000)}
            prefix = "KX"+asset+"15M-"
            candidates = [t for t in tickers if t.startswith(prefix)]
            # Do not guess which of overlapping markets is the active one.
            if len(candidates) != 1:
                continue
            ticker = candidates[0]
            entry = self._book(ticker, ws_only=True)
            if entry and now-entry[2] <= 4:
                book, _, received = entry
                payload["books"][asset] = {
                    "ticker": ticker, "receivedAt": int(received * 1000),
                    "book": {"yes_dollars": [[str(p), str(q)] for p, q in sorted(book["yes"].items(), reverse=True)[:100]],
                             "no_dollars": [[str(p), str(q)] for p, q in sorted(book["no"].items(), reverse=True)[:100]]}}
        return payload if payload["spot"] or payload["books"] else None

    def _panel_relay_loop(self):
        # Dedicated data bridge, not an execution or strategy channel.
        # Destination is fixed; never follow redirects or transmit Kalshi keys.
        url = "https://rafa-panel-auto-trader.sapphirecrumb32.chatgpt.site/api/market-relay"
        secret = os.environ.get("RAFA_MARKET_RELAY_SECRET", "")
        site_auth = os.environ.get("RAFA_MARKET_RELAY_SITES_AUTH", "")
        if not secret or not site_auth:
            return
        headers = {"X-Rafa-Market-Relay": secret,
                   "OAI-Sites-Authorization": "Bearer " + site_auth}
        http = requests.Session()
        last_status, last_logged = None, 0
        while True:
            started = time.monotonic()
            delay = 3.0
            try:
                payload = self._panel_relay_payload()
                if payload:
                    response = http.post(url, headers=headers, json=payload,
                                         timeout=(2,3), allow_redirects=False)
                    status = response.status_code
                    if status == 200:
                        result = response.json()
                        if result.get("ok"):
                            current_status = ("ok", result.get("books", 0), result.get("spots", 0))
                            if (last_status != current_status and (last_status is None or started-last_logged>=10)) or started-last_logged>=60:
                                log.info("Panel market-data relay OK: %s WS books, %s WS spots; no orders",
                                         result.get("books", 0), result.get("spots", 0))
                                last_logged = started
                                last_status = current_status
                        else:
                            status = "invalid response"
                    if status != 200:
                        if status != last_status or started-last_logged>=60:
                            log.warning("Panel market-data relay unavailable (%s); panel retains REST fallback", status)
                            last_logged = started
                        last_status = status
                        delay = 30 if status in (401,403,429) else 6
            except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
                if last_status != type(exc).__name__ or started-last_logged>=60:
                    log.warning("Panel market-data relay unavailable (%s); panel retains REST fallback",type(exc).__name__)
                    last_logged = started
                last_status = type(exc).__name__
                delay = 6
            time.sleep(max(0.5, delay-(time.monotonic()-started)))

    def _rest_loop(self):
        http = requests.Session()
        while True:
            with self.lock:
                tickers = self.tickers
            for ticker in tickers:
                if self._book(ticker, ws_only=True):
                    continue
                try:
                    started = time.time()
                    r = http.get(BOOK_BASE+"/markets/"+quote(ticker, safe="")+"/orderbook", params={"depth": 100}, timeout=3)
                    r.raise_for_status()
                    book = rest_book(r.json())
                    received = time.time()
                    if book is not None and received-started <= MAX_AGE:
                        with self.lock:
                            if ticker in self.tickers:
                                self.rest_books[ticker] = (book, received)
                except (requests.RequestException, ValueError, TypeError):
                    pass
            time.sleep(3)

    def _book(self, ticker, ws_only=False):
        now = time.time()
        with self.lock:
            if ticker not in self.tickers:
                return None
            for source, store in (("WebSocket", self.ws_books), ("REST", self.rest_books)):
                if ws_only and source == "REST":
                    continue
                entry = store.get(ticker)
                if entry and 0 <= now-entry[1] <= MAX_AGE:
                    book = {side: dict(vals) for side, vals in entry[0].items()}
                    if ladders(book, "UP"):
                        return book, source, entry[1]
        return None

    def quote(self, ticker):
        entry = self._book(ticker, ws_only=True)
        if entry:
            bids, asks = ladders(entry[0], "UP")
            return bids[0][0], asks[0][0], (bids[0][0]+asks[0][0])/2
        return None

    def audit(self, db, now):
        if now-self.last_audit < 30:
            return
        with self.lock:
            tickers = self.tickers
        rows = []
        for ticker in tickers:
            entry = self._book(ticker)
            if entry:
                for direction in ("UP", "DOWN"):
                    result = shadow_execution(entry[0], direction)
                    if result:
                        rows.append((ticker, int(now//30), direction, entry[2], entry[1], json.dumps(result, separators=(",", ":"))))
        if not rows:
            return
        db.execute("""CREATE TABLE IF NOT EXISTS rafa_depth_shadow_v1(
            ticker TEXT NOT NULL, time_bucket INTEGER NOT NULL, direction TEXT NOT NULL,
            observed_at REAL NOT NULL, source TEXT NOT NULL, estimate_json TEXT NOT NULL,
            PRIMARY KEY(ticker,time_bucket,direction))""")
        db.executemany("INSERT OR IGNORE INTO rafa_depth_shadow_v1 VALUES (?,?,?,?,?,?)", rows)
        self.last_audit = now
        log.info("Shadow execution audit: %s estimates (%s); budget $100, no orders",
                 len(rows), ", ".join(sorted({row[4] for row in rows})))
