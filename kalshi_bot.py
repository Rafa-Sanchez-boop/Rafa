"""First-day Kalshi BTC15M quote alerts, preserving official-outcome learning; no automatic trading.
"""
import json
import logging
import math
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, ROUND_CEILING
import requests
import btc_assistant
from rafa_market_microstructure import MarketFeed, ladders

market_feed = MarketFeed()

BASE = "https://external-api.kalshi.com/trade-api/v2"
SERIES = os.getenv("KALSHI_SERIES", "KXBTC15M")
ETH_SERIES = os.getenv("KALSHI_ETH_SERIES", "KXETH15M")
DB_PATH = os.getenv("DB_PATH", "/var/data/kalshi_bot.sqlite3")
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
SCAN_SECONDS = min(5, max(1, int(os.getenv("SCAN_SECONDS", "5"))))
COMBO_WINDOW_SECONDS = 180
COMBO_DIVERGENCE_ALERT_ENABLED = True
COMBO_DIVERGENCE_CONFIRM_SECONDS = 10
OPENING_REVIEW_SECONDS = 20
OPENING_IMPULSE_ENABLED = False  # Legacy opening signal remains paused.
EARLY_ENTRY_MIN_MOVE = Decimal("0.015")
EARLY_ENTRY_MIN_RECENT_MOVE = Decimal("0.004")
EARLY_ENTRY_MAX_SIDE_PROBABILITY = Decimal("0.65")
EARLY_ENTRY_MIN_SPOT_30S = Decimal("0.00025")
EARLY_ENTRY_MIN_SPOT_15S = Decimal("0.00012")
FALSE_IMPULSE_MIN_MOVE = Decimal("0.025")
FALSE_IMPULSE_MIN_RETRACE = Decimal("0.010")
EXTREME_REVERSAL_ALERTS_ENABLED = True
EXTREME_REVERSAL_START_PROBABILITY = Decimal("0.90")
EXTREME_REVERSAL_MIN_RETRACE = Decimal("0.03")
EXTREME_REVERSAL_MIN_CURRENT_FAVORITE = Decimal("0.70")
EXTREME_REVERSAL_LOOKBACK_SECONDS = 60
EXTREME_REVERSAL_MIN_SAMPLES = 4
EXTREME_REVERSAL_MIN_AGAINST_STEPS = 3
OWNER_OPERATION_MIN_SCORE = 0.55
OWNER_OPERATION_MIN_ACCURACY = 0.80
OWNER_OPERATION_MIN_SAMPLES = 30
OWNER_OPERATION_MIN_EDGE = Decimal("0.10")
OWNER_OPERATION_MAX_CROSSINGS = 2
COMBO_RULE_VERSION = "combo-btc-eth-kalshi-settlement-with-independent-yes-trend-v6"
COMBO_BTC_DIRECTION_TRIAL_ENABLED = False
COMBO_REVIEW_INTERVAL_SECONDS = 3 * 60 * 60
COMBO_REVIEW_MIN_PAIRS = 8
COMBO_POOR_PAIR_ACCURACY = 0.60
COMBO_POOR_LEG_ACCURACY = 0.65
COMBO_TRAIN_MIN_LEGS = 24
ADAPTIVE_TRAIN_WINDOW_SECONDS = 7 * 24 * 60 * 60
ADAPTIVE_TRAIN_RETRY_NEW_EXAMPLES = 5
ADAPTIVE_MODEL_MAX_AGE_SECONDS = 48 * 60 * 60
COMBO_DEFAULT_WEIGHTS = {
    "market": 0.44, "path": 0.20, "level": 0.08,
    "spot": 0.20, "cycles": 0.04, "calibration": 0.04,
}
COMBO_QUALITY_FILTERS_ENABLED = False
COMBO_MIN_SETTLED = 30
COMBO_MIN_JOINT_ACCURACY = 0.90
COMBO_MIN_MARKET_PROBABILITY = Decimal("0.895")  # Displayed as 90% in whole-percent combo alerts
MIN_VOLUME = Decimal("0")
BOT_VERSION = os.getenv("BOT_VERSION", "rafa-independent-false-impulse-early-entry-v1")
PANEL_URL = os.getenv("RAFA_PANEL_URL", "").rstrip("/")
PANEL_SECRET = os.getenv("RAFA_PANEL_SECRET", "")
PANEL_SITES_AUTH = os.getenv("RAFA_PANEL_SITES_AUTH", "")
RULES_SNAPSHOT = json.dumps({
    "series": SERIES, "eth_series": ETH_SERIES,
    "scan_seconds": SCAN_SECONDS, "opening_prediction_delay_seconds": OPENING_REVIEW_SECONDS,
    "combo_window_seconds": COMBO_WINDOW_SECONDS,
    "signal_rule": "Send standalone BTC early-entry, false-impulse, and possible/confirmed Kalshi reversal alerts throughout each open 15-minute contract; keep them independent from the BTC+ETH combo.",
    "extreme_reversal_alert": {"enabled": EXTREME_REVERSAL_ALERTS_ENABLED, "start_probability": str(EXTREME_REVERSAL_START_PROBABILITY), "minimum_pullback": str(EXTREME_REVERSAL_MIN_RETRACE), "minimum_current_favorite": str(EXTREME_REVERSAL_MIN_CURRENT_FAVORITE), "lookback_seconds": EXTREME_REVERSAL_LOOKBACK_SECONDS, "owner_only": True, "series": [SERIES, ETH_SERIES]},
    "independent_btc_alerts": {"early_entry_min_yes_move": str(EARLY_ENTRY_MIN_MOVE), "early_entry_min_recent_move": str(EARLY_ENTRY_MIN_RECENT_MOVE), "early_entry_max_side_probability": str(EARLY_ENTRY_MAX_SIDE_PROBABILITY), "early_entry_min_spot_move_30s": str(EARLY_ENTRY_MIN_SPOT_30S), "early_entry_min_spot_move_15s": str(EARLY_ENTRY_MIN_SPOT_15S), "false_impulse_min_move": str(FALSE_IMPULSE_MIN_MOVE), "false_impulse_min_retrace": str(FALSE_IMPULSE_MIN_RETRACE), "phases": ["EARLY_ENTRY", "FALSE_IMPULSE"]},
    "owner_operation_recommendation": {"enabled": True, "phase": "MID_5M", "min_score": OWNER_OPERATION_MIN_SCORE, "min_direction_accuracy": OWNER_OPERATION_MIN_ACCURACY, "min_samples": OWNER_OPERATION_MIN_SAMPLES, "min_price_edge_before_fees": str(OWNER_OPERATION_MIN_EDGE), "max_zero_crossings": OWNER_OPERATION_MAX_CROSSINGS, "recipient": "owner_only", "automatic_orders": False},
    "opening_prediction_rule": "Standalone early-entry alerts use short-term Kalshi YES acceleration with Kraken spot confirmation when available. Reversal alerts project the likely opposite-side move from live momentum; possible or confirmed reversal status uses two consecutive Kalshi quotes. The 100% label means the reversal was observed, not a win probability. Reversal alerts show no accuracy score; combo rules are separate.",
    "combo_rule_version": COMBO_RULE_VERSION,
    "btc_up_eth_down_divergence_alert": {"enabled": COMBO_DIVERGENCE_ALERT_ENABLED, "owner_only": True, "confirmation_seconds": COMBO_DIVERGENCE_CONFIRM_SECONDS, "candle_interval": "1m", "btc_pattern": "strong green close above prior five candle highs", "eth_pattern": "lower rebound high, at least two red candles in three, close below local support", "rule": "Independent 1m candle patterns: BTC bullish local-high breakout and spot above its Kalshi strike; ETH failed rebound/lower high and bearish support break with spot below its strike. Candidate must hold before one owner-only alert per paired contract."},
    "combo_btc_direction_trial": "disabled; previous BTC combo direction rule follows Kalshi favorite.",
    "combo_quality_filters_enabled": COMBO_QUALITY_FILTERS_ENABLED,
    "combo_kraken_reference_enabled": True,
    "combo_rule": "In the final three minutes, analyze BTC and ETH independently. Settlement direction follows the higher Kalshi implied side for both assets. The independent ETH combo score remains a settlement forecast, but a favorite that rounds to at least 90% takes precedence. Project the ETH YES quote separately from its recent Kalshi quote movement.",
    "combo_quality_gate": "Paused; preserve confidence and settlement data for evaluation without suppressing combo alerts",
    "learning": "Every 3 hours, review combo-only accuracy from official BTC/ETH settlements; after enough examples, fit bounded per-asset weights and keep every accepted version in persistent history",
    "combo_learning_minimums": {"recent_pairs": COMBO_REVIEW_MIN_PAIRS, "training_legs": COMBO_TRAIN_MIN_LEGS, "poor_pair_accuracy": COMBO_POOR_PAIR_ACCURACY},
    "telegram_q_learning": {"version": "tg-q-terminal-v1", "families": ["MID_5M", "COMBO"], "reward": "official direction hit +1, miss -1.25; additional veto only", "same_pattern_only": True},
    "automatic_orders": False,
}, separators=(",", ":"), sort_keys=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("kalshi-only")
http = requests.Session()
http.headers["User-Agent"] = "KalshiBTC15MAdaptive/1.0"
# Extra in-process protection against duplicate alerts during a worker lifetime.
alerted_phases = set()
last_results_check = 0.0
KRAKEN_URL = "https://api.kraken.com/0/public/Ticker"
kraken_samples = []
kraken_last_quote = None
eth_kraken_samples = []
eth_kraken_last_quote = None
combo_candles_cache = None
eth_kraken_5m_snapshot = None
btc_cycle_context_cache = None
btc_opening_context_cache = None

def kraken_trend(now):
    """Refresh the BTC/USD reference price and retain price samples only."""
    global kraken_last_quote
    try:
        price = market_feed.spot("BTC")
        if price is None:
            response = http.get(KRAKEN_URL, params={"pair": "XBTUSD"}, timeout=10)
            response.raise_for_status()
            payload = response.json()
            if payload.get("error") or not payload.get("result"):
                log.warning("Kraken returned no valid BTC/USD ticker")
                return None
            item = next(iter(payload["result"].values()))
            price = dec(item["c"][0])
        if price is None or price <= 0:
            return None
        kraken_last_quote = (now, price)
        kraken_samples.append((now, price))
        kraken_samples[:] = [(t, p) for t, p in kraken_samples if now-t <= 600]
        return None
    except (requests.RequestException, ValueError, KeyError, IndexError,
            TypeError, StopIteration):
        log.exception("Kraken BTC/USD price reference failed")
        return None

kraken_5m_snapshot = None


def eth_kraken_trend(now):
    """Compare Kraken ETH/USD trades at least 60 seconds apart."""
    global eth_kraken_last_quote
    try:
        price = market_feed.spot("ETH")
        if price is None:
            response = http.get(KRAKEN_URL, params={"pair": "XETHZUSD"}, timeout=10)
            response.raise_for_status()
            payload = response.json()
            if payload.get("error") or not payload.get("result"):
                return None
            item = next(iter(payload["result"].values()))
            price = dec(item["c"][0])
        if price is None or price <= 0:
            return None
        eth_kraken_last_quote = (now, price)
        eth_kraken_samples.append((now, price))
        eth_kraken_samples[:] = [(t, p) for t, p in eth_kraken_samples if now-t <= 600]
        prior = next((p for t, p in eth_kraken_samples if t <= now-60), None)
        if prior is None or price == prior:
            return None
        return "UP" if price > prior else "DOWN"
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, StopIteration):
        log.exception("Kraken ETH/USD quote failed")
        return None


def eth_kraken_trend_5m(now):
    """Compare live ETH with a completed one-minute candle near five minutes ago."""
    global eth_kraken_5m_snapshot
    if eth_kraken_last_quote is None or now-eth_kraken_last_quote[0] > 30:
        return None
    try:
        response = http.get(KRAKEN_URL.replace("/Ticker", "/OHLC"),
                            params={"pair": "XETHZUSD", "interval": 1}, timeout=10)
        response.raise_for_status()
        payload = response.json()
        if payload.get("error") or not payload.get("result"):
            raise ValueError("Kraken ETH OHLC returned no data")
        result = payload["result"]
        key = next((name for name in result if name != "last"), None)
        candles = [c for c in result.get(key, []) if len(c) > 4] if key else []
        if not candles:
            raise ValueError("Kraken ETH OHLC contains no candles")
        target_time = now-300
        prior = min(candles, key=lambda c: abs(float(c[0])+60-target_time))
        prior_time = float(prior[0])+60
        current = eth_kraken_last_quote[1]
        prior_price = dec(prior[4])
        if abs(prior_time-target_time) > 45 or prior_price is None:
            raise ValueError("No ETH candle near the five-minute reference")
        eth_kraken_5m_snapshot = (now, prior_price, current)
        if prior_price == current:
            return None
        return "UP" if current > prior_price else "DOWN"
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, StopIteration):
        log.warning("Kraken ETH five-minute OHLC unavailable; using recent samples")
        if not eth_kraken_samples:
            return None
        target_time = now-300
        prior_time, prior_price = min(eth_kraken_samples, key=lambda x: abs(x[0]-target_time))
        current_time, current = eth_kraken_samples[-1]
        if abs(prior_time-target_time) > 45 or current_time < now-30 or prior_price == current:
            return None
        eth_kraken_5m_snapshot = (now, prior_price, current)
        return "UP" if current > prior_price else "DOWN"


def eth_close_projection(now, remaining):
    """Project ETH from its fresh five-minute reference, capped at five minutes."""
    global eth_kraken_5m_snapshot
    if eth_kraken_last_quote is None or remaining < 0:
        return None
    quote_time, current = eth_kraken_last_quote
    if now-quote_time > 30:
        return None
    if eth_kraken_5m_snapshot and now-eth_kraken_5m_snapshot[0] <= 30:
        _, prior, _ = eth_kraken_5m_snapshot
    elif eth_kraken_samples:
        target_time = now-300
        prior_time, prior = min(eth_kraken_samples, key=lambda x: abs(x[0]-target_time))
        if abs(prior_time-target_time) > 45:
            return None
    else:
        return None
    if current == prior:
        return None
    change = current-prior
    if abs(change) < current*Decimal("0.0001"):
        return None
    horizon = min(max(Decimal("0"), Decimal(str(remaining))), Decimal("300"))
    projected = current + change*horizon/Decimal("300")
    return (current, projected) if projected > 0 else None


def eth_nearest_level_projection(now, direction, projection):
    """Use the same swing cap as the BTC forecast for the ETH combo leg."""
    if projection is None or eth_kraken_last_quote is None:
        return projection
    quote_time, current = eth_kraken_last_quote
    if now-quote_time > 30:
        return None
    try:
        response = http.get(KRAKEN_URL.replace("/Ticker", "/OHLC"),
                            params={"pair": "XETHZUSD", "interval": 1}, timeout=10)
        response.raise_for_status()
        payload = response.json()
        result = payload.get("result") or {}
        key = next((name for name in result if name != "last"), None)
        candles = result.get(key, [])[-20:] if key else []
        highs = [dec(c[2]) for c in candles if len(c) > 4]
        lows = [dec(c[3]) for c in candles if len(c) > 4]
        highs = [p for p in highs if p is not None]
        lows = [p for p in lows if p is not None]
        if direction == "UP":
            levels = [p for p in highs if p > current]
            level = min(levels) if levels else None
            ceiling = max(highs) if highs else None
            if ceiling is not None and ceiling-current <= current*Decimal("0.0001"):
                return current, current
        else:
            levels = [p for p in lows if p < current]
            level = max(levels) if levels else None
            floor = min(lows) if lows else None
            if floor is not None and current-floor <= current*Decimal("0.0001"):
                return current, current
        if level is not None and abs(level-current) >= current*Decimal("0.0002"):
            target = min(projection[1], level) if direction == "UP" else max(projection[1], level)
            return current, target
        cap = current*Decimal("0.0025")
        move = projection[1]-current
        target = current + min(max(move, Decimal(0)), cap) if direction == "UP" else current-min(max(-move, Decimal(0)), cap)
        return current, target
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, StopIteration):
        log.exception("Could not get nearby ETH swing levels; using conservative fallback")
        cap = current*Decimal("0.0025")
        move = projection[1]-current
        target = current + min(max(move, Decimal(0)), cap) if direction == "UP" else current-min(max(-move, Decimal(0)), cap)
        return current, target


def kraken_trend_5m(now):
    """Compare the live BTC quote with Kraken's completed one-minute candle near five minutes ago."""
    global kraken_5m_snapshot
    if kraken_last_quote is None or now - kraken_last_quote[0] > 30:
        return None
    try:
        response = http.get(KRAKEN_URL.replace("/Ticker", "/OHLC"),
                            params={"pair": "XBTUSD", "interval": 1}, timeout=10)
        response.raise_for_status()
        payload = response.json()
        if payload.get("error") or not payload.get("result"):
            raise ValueError("Kraken OHLC returned no data")
        result = payload["result"]
        key = next((name for name in result if name != "last"), None)
        candles = result.get(key, []) if key else []
        candles = [c for c in candles if len(c) > 4]
        if not candles:
            raise ValueError("Kraken OHLC contains no candles")
        target_time = now - 300
        # Compare with the close of the candle whose end is nearest to t-5m.
        prior = min(candles, key=lambda c: abs((float(c[0]) + 60) - target_time))
        prior_time = float(prior[0]) + 60
        current = kraken_last_quote[1]
        prior_price = dec(prior[4])
        if abs(prior_time - target_time) > 45 or prior_price is None:
            raise ValueError("No Kraken candle near the five-minute reference")
        kraken_5m_snapshot = (now, prior_price, current)
        if prior_price == current:
            return None
        return "UP" if current > prior_price else "DOWN"
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, StopIteration):
        # Fall back to in-process samples if Kraken's OHLC endpoint is briefly unavailable.
        log.warning("Kraken five-minute candle unavailable; using recent samples")
        if not kraken_samples:
            return None
        target_time = now - 300
        prior_time, prior_price = min(kraken_samples, key=lambda sample: abs(sample[0] - target_time))
        current_time, current = kraken_samples[-1]
        if abs(prior_time - target_time) > 45 or current_time < now - 30 or prior_price == current:
            return None
        kraken_5m_snapshot = (now, prior_price, current)
        return "UP" if current > prior_price else "DOWN"

def kraken_opening_projection(now, remaining, opened_at=None):
    """Project from the earliest fresh BTC reference captured after this contract opened."""
    if kraken_last_quote is None or remaining < 0:
        return None
    quote_time, current = kraken_last_quote
    if now - quote_time > 30:
        return None
    samples = [
        (t, price) for t, price in kraken_samples
        if t <= now and (opened_at is None or t >= opened_at)
    ]
    if not samples:
        return None
    prior_time, prior = min(samples, key=lambda sample: sample[0])
    measured_seconds = Decimal(str(now - prior_time))
    if measured_seconds < Decimal("10") or measured_seconds > Decimal("90") or current == prior:
        return None
    change_since_open = current - prior
    horizon = min(max(Decimal("0"), Decimal(str(remaining))), Decimal("300"))
    projected_move = change_since_open * horizon / measured_seconds
    cap = current * Decimal("0.0025")
    projected_move = max(-cap, min(cap, projected_move))
    projected = current + projected_move
    if projected <= 0 or projected == current:
        return None
    return current, projected

def kraken_close_projection(now, remaining):
    """Project from Kraken's fresh five-minute reference, including across worker restarts."""
    global kraken_5m_snapshot
    if kraken_last_quote is None or remaining < 0:
        return None
    quote_time, current = kraken_last_quote
    if now - quote_time > 30:
        return None
    if kraken_5m_snapshot and now - kraken_5m_snapshot[0] <= 30:
        _, prior, _ = kraken_5m_snapshot
    elif kraken_samples:
        target_time = now - 300
        prior_time, prior = min(kraken_samples, key=lambda sample: abs(sample[0] - target_time))
        if abs(prior_time - target_time) > 45:
            return None
    else:
        return None
    if current == prior:
        return None
    change_5m = current - prior
    # Keep the forecast horizon aligned with a five-minute window.
    horizon = min(max(Decimal("0"), Decimal(str(remaining))), Decimal("300"))
    projected = current + change_5m * horizon / Decimal("300")
    if projected <= 0:
        return None
    return current, projected

def kraken_nearest_level_projection(now, direction, projection):
    """Cap an extrapolated target at the nearest nearby swing level."""
    if projection is None or kraken_last_quote is None:
        return projection
    quote_time, current = kraken_last_quote
    if now - quote_time > 30:
        return None
    try:
        response = http.get(KRAKEN_URL.replace("/Ticker", "/OHLC"),
                            params={"pair": "XBTUSD", "interval": 1}, timeout=10)
        response.raise_for_status()
        payload = response.json()
        result = payload.get("result") or {}
        key = next((name for name in result if name != "last"), None)
        candles = result.get(key, [])[-20:] if key else []
        highs = [dec(candle[2]) for candle in candles if len(candle) > 4]
        lows = [dec(candle[3]) for candle in candles if len(candle) > 4]
        highs = [price for price in highs if price is not None]
        lows = [price for price in lows if price is not None]
        if direction == "UP":
            levels = [level for level in highs if level > current]
            level = min(levels) if levels else None
            # If price has already reached the recent ceiling, don't forecast
            # another leg upward from that resistance.
            recent_ceiling = max(highs) if highs else None
            ceiling_gap = recent_ceiling - current if recent_ceiling is not None else None
            if ceiling_gap is not None and ceiling_gap <= current * Decimal("0.0001"):
                log.info("Skipping UP projection: BTC has touched recent resistance %s", recent_ceiling)
                return current, current
        else:
            levels = [level for level in lows if level < current]
            level = max(levels) if levels else None
            recent_floor = min(lows) if lows else None
            floor_gap = current - recent_floor if recent_floor is not None else None
            if floor_gap is not None and floor_gap <= current * Decimal("0.0001"):
                log.info("Skipping DOWN projection: BTC has touched recent support %s", recent_floor)
                return current, current
        if level is not None and abs(level - current) >= current * Decimal("0.0002"):
            target = min(projection[1], level) if direction == "UP" else max(projection[1], level)
            if target != projection[1]:
                log.info("Capping %s target at nearest recent swing level: %s", direction, level)
            return current, target
        # No usable swing level: limit the linear projection so one recent
        # five-minute impulse cannot be extended without bound to the close.
        cap = current * Decimal("0.0025")
        projected_move = projection[1] - current
        if direction == "UP":
            target = current + min(max(projected_move, Decimal(0)), cap)
        else:
            target = current - min(max(-projected_move, Decimal(0)), cap)
        return current, target
    except (requests.RequestException, ValueError, KeyError, IndexError,
            TypeError, StopIteration):
        log.exception("Could not get nearby BTC swing levels; using conservative fallback")
        cap = current * Decimal("0.0025")
        move = projection[1] - current
        target = current + min(max(move, Decimal(0)), cap) if direction == "UP" else current - min(max(-move, Decimal(0)), cap)
        return current, target

def dec(x):
    try:
        v = Decimal(str(x))
        return v if v.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None

def ts(x):
    try:
        return datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp() if x else None
    except (ValueError, AttributeError):
        return None


def pattern_session_start(now):
    """Return the start of today's 06:00 New York pattern session."""
    local_now = datetime.fromtimestamp(now, ZoneInfo("America/New_York"))
    start = local_now.replace(hour=6, minute=0, second=0, microsecond=0)
    if local_now < start:
        start -= timedelta(days=1)
    return start.timestamp()

def db_open():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.execute("""CREATE TABLE IF NOT EXISTS telegram_state
               (key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
    # Telegram permits outbound messages only to chats that have opened the bot.
    # Store private chat IDs only; never store names, usernames, or question text.
    db.execute("""CREATE TABLE IF NOT EXISTS telegram_subscribers
               (chat_id TEXT PRIMARY KEY)""")
    subscriber_seed = db.execute(
        "SELECT value FROM telegram_state WHERE key='subscriber_seeded'").fetchone()
    if CHAT_ID and not subscriber_seed:
        db.execute("INSERT OR IGNORE INTO telegram_subscribers(chat_id) VALUES (?)",
                   (CHAT_ID,))
        db.execute("""INSERT INTO telegram_state(key,value)
                      VALUES ('subscriber_seeded','1')""")
    btc_assistant.init_access(db)
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_only_samples
               (ticker TEXT, observed_at REAL, yes_mid TEXT,
                PRIMARY KEY(ticker, observed_at))""")
    # Persist one official Kalshi outcome for each completed BTC 15-minute market.
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_15m_outcomes
               (close_time INTEGER PRIMARY KEY, ticker TEXT NOT NULL,
                result TEXT NOT NULL, direction TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_15m_chart_sent
               (close_time INTEGER PRIMARY KEY)""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_only_alerts
               (ticker TEXT, phase TEXT, sent_at REAL, direction TEXT,
                PRIMARY KEY(ticker,phase))""")
    alert_columns = {row[1] for row in db.execute("PRAGMA table_info(kalshi_only_alerts)")}
    for column in ("bot_version", "rules_snapshot"):
        if column not in alert_columns:
            db.execute(f"ALTER TABLE kalshi_only_alerts ADD COLUMN {column} TEXT")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_only_results
               (ticker TEXT PRIMARY KEY, result TEXT, observed_at REAL)""")
    # Durable forecast feedback: keep reported corrections and score each
    # sent BTC/USD projection against Kraken's one-minute close near settlement.
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_prediction_feedback
               (id TEXT PRIMARY KEY, ticker TEXT, phase TEXT,
                predicted_direction TEXT, actual_direction TEXT,
                issued_at REAL, close_at REAL, start_price TEXT,
                target_price TEXT, actual_price TEXT, evaluated_at REAL,
                status TEXT NOT NULL, source TEXT NOT NULL, note TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS owner_operation_recommendations
               (ticker TEXT PRIMARY KEY, issued_at REAL NOT NULL,
                direction TEXT NOT NULL, entry_price TEXT NOT NULL,
                max_entry_price TEXT NOT NULL, historical_accuracy REAL NOT NULL,
                sample_count INTEGER NOT NULL, actual_direction TEXT,
                correct INTEGER, settled_at REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS adaptive_models
               (name TEXT PRIMARY KEY, model_json TEXT NOT NULL,
                trained_at REAL NOT NULL, samples INTEGER NOT NULL,
                validation_score REAL NOT NULL)""")
    # Upgrade persistent databases created by earlier bot versions.
    feedback_columns = {row[1] for row in db.execute(
        "PRAGMA table_info(kalshi_prediction_feedback)")}
    for column, declaration in (
            ("high_after_signal", "TEXT"),
            ("low_after_signal", "TEXT"),
            ("target_reached", "INTEGER"),
            ("model_features", "TEXT"),
            ("bot_version", "TEXT"),
            ("rules_snapshot", "TEXT")):
        if column not in feedback_columns:
            db.execute(f"ALTER TABLE kalshi_prediction_feedback ADD COLUMN {column} {declaration}")
    # Shadow journal: captures only the first quote observed during the
    # market's opening minute. It never sends alerts or places orders.
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_opening_journal
               (ticker TEXT PRIMARY KEY, observed_at REAL NOT NULL,
                close_at REAL NOT NULL, yes_bid TEXT NOT NULL,
                yes_ask TEXT NOT NULL, yes_mid TEXT NOT NULL,
                kraken_usd TEXT, outcome TEXT, settled_at REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_shadow
        (ticker TEXT, phase TEXT, issued REAL, session TEXT, direction TEXT,
         mid REAL, change REAL, spread REAL, volume REAL, kraken TEXT,
         btc REAL, volatility REAL, candidate TEXT, PRIMARY KEY(ticker,phase))""")
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_shadow_daily
        (day TEXT PRIMARY KEY, report TEXT NOT NULL)""")
    # Preserve existing learning, signals and subscriber history on startup.
    db.commit()
    return db

def get_json(path, params=None):
    for attempt in range(4):
        try:
            r = http.get(BASE + path, params=params, timeout=15)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(30, 2 ** (attempt + 1)))
                continue
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            log.warning("Kalshi request failed: %s", exc)
            if attempt == 3:
                return None
            time.sleep(2 ** attempt)
    return None

def alerts_paused(now=None):
    """Scheduled notification pauses are disabled by user request."""
    return False



# Private monitor mirror: only predictions already accepted by Telegram for the owner.
_RAD24_ORIGIN="https://rafa-radar-24.sapphirecrumb32.chatgpt.site"
_rad24_queue=None

def _rad24_is_market_alert(message):
    import re
    s=message.casefold()
    if "prueba de telegram" in s:
        return False
    head="\n".join(s.splitlines()[:4])
    return bool(re.search(r"\b(?:btc|eth|bitcoin|ethereum|kalshi)\b|\bkx(?:btc|eth)15m-",s) and
        re.search(r"\b(?:radar|predicci[oó]n|señal|alerta|giro|proyecci[oó]n|pron[oó]stico|combo|cierre|apertura|rebote|forecast|momentum|impulso|liquidaci[oó]n)\b",head))

def _rad24_enqueue(msg, telegram_id):
    if _rad24_queue is None or not isinstance(telegram_id,int) or not _rad24_is_market_alert(msg):
        return
    from hashlib import sha256
    try:
        k=sha256(("owner-market-alert:"+str(telegram_id)).encode()).hexdigest()
        _rad24_queue.put_nowait((k,int(time.time()),msg))
    except Exception:
        log.warning("RAFA_RADAR24 mirror queue unavailable; Telegram unchanged")

class _RadarSocketTape:
    def __init__(self, source, prior=()):
        from collections import deque
        from threading import RLock
        self.source=source
        self.lock=RLock()
        self.rows={int(x[0]):list(x) for x in prior if isinstance(x,list) and len(x)==6}
        self.events=deque(maxlen=5000)
        self.quote_minutes={}
        self.current=math.floor(time.time()/60)*60
        self.bad={self.current}
        self.last=0
        self.last_id=None
        self.status="warming"

    def accept(self, t,p,v,b,trade_id):
        if not all(math.isfinite(x) for x in (t,p,v)) or not (p>0 and v>0 and abs(time.time()-t)<12):
            return
        start=int(t//60)*60
        if start<self.current-60:
            return
        with self.lock:
            if isinstance(trade_id,int) and self.source=="CB":
                if self.last_id is not None and trade_id<=self.last_id:
                    return
                if self.last_id is not None and trade_id!=self.last_id+1:
                    self.bad.update((self.current,start))
                    self.events.clear()
                self.last_id=trade_id
            if trade_id is None:
                return
            if self.events and t<self.events[-1][0]:
                self.bad.add(start)
                return
            if self.events and trade_id==self.events[-1][-1]:
                return
            if start>self.current+60:
                self.bad.add(start)
            self.current=max(start,self.current)
            old=self.rows.get(start)
            self.rows[start]=[start,p,p,p,p,v] if old is None else [start,old[1],max(old[2],p),min(old[3],p),p,old[5]+v]
            self.events.append((t,p,v,b,trade_id))
            self.last=t
            self.status="live"
            keep=100 if self.source=="KR" else 60
            if len(self.rows)>keep+4:
                floor=self.current-keep*60
                self.rows={k:x for k,x in self.rows.items() if k>=floor}
                self.bad={k for k in self.bad if k>=floor}

    def quote(self, book):
        if not book:
            return
        t=book["at"]
        boundary=int(t//60)*60
        with self.lock:
            q=self.quote_minutes.setdefault(boundary,[t,t,0,0.0])
            if q[2] and t<=q[1]:
                return
            q[1]=t
            q[2]+=1
            q[3]=50*(book["bid"]+book["ask"])
            self.quote_minutes={k:v for k,v in self.quote_minutes.items() if k>=boundary-1000}

    def frame(self, now):
        with self.lock:
            fresh=0<=now-self.last<=12
            last=self.last
            buckets=[x for k,x in sorted(self.rows.items()) if k not in self.bad and k+60<=now-1]
            if self.source=="K":
                bars=[]
                for x in buckets:
                    q=self.quote_minutes.get(x[0])
                    if q and q[1]-q[0]>=42 and q[1]>=x[0]+51 and q[2]>=7:
                        bars.append([x[0]+60,q[3],x[1],x[3],x[2],x[5]])
                buckets=bars
            ev=list(self.events)
            span={"CB":15,"KR":50,"K":15}[self.source]
            visible=[x for x in ev if now-span<=x[0]<=now and x[3]]
            direct=None
            if fresh and visible and (visible[-1][0]-visible[0][0]>=12 and len(visible)>=8):
                imbalance=sum(x[2]*x[3] for x in visible)/sum(x[2] for x in visible)
                momentum=visible[-1][1]-visible[0][1] if self.source=="K" else 100*(visible[-1][1]/visible[0][1]-1)
                gate=2 if self.source=="K" else .012
                direct="UP" if imbalance>.28 and momentum>gate else "DOWN" if imbalance<-.28 and momentum< -gate else "NEUTRAL"
            frame={"at":last if fresh else None,"bars":buckets[-(90 if self.source=="KR" else 42):],
                   "flow":direct,"price":ev[-1][1] if ev and fresh else None}
            if self.source=="KR":
                minute=int(now//60)*60
                forming=self.rows.get(minute)
                frame["forming"]=list(forming) if fresh and forming and minute not in self.bad and int(last//60)*60==minute else None
                frame["panelFlow"]=None
                if fresh and ev and ev[0][0]<=now-30:
                    taken={x[-1]:x for x in ev if now-30<=x[0]<=now and x[3] in (-1,1)}
                    bu=sum(x[1]*x[2] for x in taken.values() if x[3]==1)
                    su=sum(x[1]*x[2] for x in taken.values() if x[3]==-1)
                    bq=sum(x[2] for x in taken.values() if x[3]==1)
                    sq=sum(x[2] for x in taken.values() if x[3]==-1)
                    frame["panelFlow"]={"fresh":True,"source":"websocket","window_seconds":30,
                      "trade_count":len(taken),"buy_usd":bu,"sell_usd":su,"total_usd":bu+su,
                      "buy_qty":bq,"sell_qty":sq,"total_qty":bq+sq,
                      "buy_share":bu/(bu+su) if bu+su>0 else None,"sampledAt":int(now*1000)}
            return frame

    def history(self, now):
        with self.lock:
            return [x for k,x in sorted(self.rows.items()) if k not in self.bad and k+60<=now-1][-(90 if self.source=="KR" else 42):]


def _rad24_kalshi_trades(live):
    import websocket
    while True:
        sock=None
        try:
            with market_feed.lock:
                tickers=[x for x in market_feed.tickers if x.startswith("KXBTC15M-")]
            if not tickers:
                time.sleep(1)
                continue
            target=sorted(tickers)[-1]
            tape=_RadarSocketTape("K")
            live["K_TAPE"]=(target,tape)
            sock=websocket.create_connection("wss://external-api-ws.kalshi.com/trade-api/ws/v2",
                                              header=market_feed._headers(),timeout=7)
            sock.send(json.dumps({"id":1,"cmd":"subscribe","params":{"channels":["trade"],"market_ticker":target}}))
            while True:
                with market_feed.lock:
                    if target not in market_feed.tickers:
                        break
                msg=json.loads(sock.recv())
                if msg.get("type")=="error":
                    raise ValueError("Kalshi trade channel rejected")
                if msg.get("type")!="trade":
                    continue
                x=msg.get("msg",{})
                if x.get("market_ticker")!=target:
                    continue
                p=float(x.get("yes_price_dollars",0))*100
                quantity=float(x.get("count_fp",0))
                t=float(x["ts_ms"])/1000 if x.get("ts_ms") else float(x.get("ts",0))
                side=x.get("taker_side") or x.get("taker_outcome_side")
                tape.accept(t,p,quantity,1 if side=="yes" else -1 if side=="no" else 0,x.get("trade_id"))
        except Exception as exc:
            log.warning("RAFA_RADAR_ALL_WS Kalshi trades reconnect %s",type(exc).__name__)
        finally:
            live.pop("K_TAPE",None)
            if sock is not None:
                try:sock.close(timeout=1)
                except Exception:pass
        time.sleep(1)


class _RadarL2Book:
    """Public BTC/USD L2, independent of order routing and Telegram."""
    def __init__(self, venue, depth=10):
        from collections import deque
        self.venue, self.depth = venue, depth
        self.bids, self.asks = {}, {}
        self.samples = deque(maxlen=80)
        self.quote = None
        self.trade = None
        self.ready = False
        self.last_sample = 0.0
        self.tape = None

    @staticmethod
    def _clock(value):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError, AttributeError):
            return None

    @staticmethod
    def _kr_crc(asks, bids):
        from zlib import crc32
        def digits(x):
            return format(x, "f").replace(".", "").lstrip("0")
        return crc32("".join(digits(p)+digits(q) for p,q in (*asks,*bids)).encode())

    def _update(self, book, p, q):
        p, q = Decimal(str(p)), Decimal(str(q))
        if not p.is_finite() or not q.is_finite() or p<=0 or q<0:
            raise ValueError("invalid book level")
        if q == 0:
            book.pop(p, None)
        else:
            # Replace equal numeric keys with the precision received from the venue.
            book.pop(p, None)
            book[p] = q

    def feed(self, msg, received):
        from heapq import nlargest, nsmallest
        if self.venue=="CB":
            kind=msg.get("type")
            if kind=="error":
                raise ValueError("Coinbase book subscription failed")
            if msg.get("product_id")!="BTC-USD":
                return
            if kind=="match" and self.tape:
                timestamp=self._clock(msg.get("time"))
                side=msg.get("side")
                if timestamp is not None and side in ("sell","buy"):
                    self.tape.accept(timestamp,float(msg["price"]),float(msg["size"]),1 if side=="sell" else -1,msg.get("trade_id"))
                return
            if kind=="snapshot":
                self.bids.clear()
                self.asks.clear()
                self.samples.clear()
                self.quote=None
                self.last_sample=0.0
                for key,book in (("bids",self.bids),("asks",self.asks)):
                    for p,q in msg.get(key,[]):
                        self._update(book,p,q)
                self.ready=True
                return
            if kind!="l2update" or not self.ready:
                return
            for side,p,q in msg.get("changes",[]):
                if side not in ("buy","sell"):
                    raise ValueError("invalid book side")
                self._update(self.bids if side=="buy" else self.asks,p,q)
            exchange_time=self._clock(msg.get("time"))
        else:
            if msg.get("method")=="subscribe" and msg.get("success") is False:
                raise ValueError("Kraken subscription failed")
            if msg.get("channel")=="trade":
                for row in msg.get("data",[]):
                    stamp=self._clock(row.get("timestamp"))
                    p=float(row.get("price",0))
                    if row.get("symbol")=="BTC/USD" and stamp and p>0 and received-8<=stamp<=received+1:
                        if not self.trade or stamp>=self.trade["at"]:
                            self.trade=dict(at=stamp,price=p)
                        if self.tape and msg.get("type")=="update":
                            side=row.get("side")
                            self.tape.accept(stamp,p,float(row.get("qty",0)),1 if side=="buy" else -1 if side=="sell" else 0,row.get("trade_id"))
                return
            if msg.get("channel")!="book" or not msg.get("data"):
                return
            body=msg["data"][0]
            if body.get("symbol")!="BTC/USD":
                return
            snap=msg.get("type")=="snapshot"
            if snap:
                self.bids.clear()
                self.asks.clear()
                self.samples.clear()
                self.quote=None
                self.last_sample=0.0
            elif not self.ready or msg.get("type")!="update":
                return
            for key,book in (("bids",self.bids),("asks",self.asks)):
                for row in body.get(key,[]):
                    self._update(book,row["price"],row["qty"])
            bids=sorted(self.bids.items(),reverse=True)[:self.depth]
            asks=sorted(self.asks.items())[:self.depth]
            self.bids,self.asks=dict(bids),dict(asks)
            if len(bids)<self.depth or len(asks)<self.depth or self._kr_crc(asks,bids)!=body.get("checksum"):
                raise ValueError("Kraken book checksum mismatch")
            self.ready=True
            if snap:
                return
            exchange_time=self._clock(body.get("timestamp"))
        if not exchange_time or not received-4<=exchange_time<=received+1 or received-self.last_sample<.45:
            return
        bids=nlargest(5,self.bids.items())
        asks=nsmallest(5,self.asks.items())
        if len(bids)<5 or len(asks)<5 or bids[0][0]>=asks[0][0]:
            raise ValueError("crossed or incomplete public book")
        self.last_sample=received
        b=sum(float(q)/(i+1) for i,(_,q) in enumerate(bids))
        a=sum(float(q)/(i+1) for i,(_,q) in enumerate(asks))
        if a+b<=0:
            return
        price=float((asks[0][0]+bids[0][0])/2)
        spread=float(asks[0][0]-bids[0][0])/price*100
        self.samples.append((exchange_time,price,(b-a)/(b+a)))
        prior=[x for x in self.samples if exchange_time-18<=x[0]<=exchange_time]
        recent=[x for x in prior if x[0]>=exchange_time-7]
        self.quote=None
        if len(recent)<4 or recent[-1][0]-recent[0][0]<3 or not prior or exchange_time-prior[0][0]<9:
            return
        current=(b-a)/(b+a)
        aligned=sum(z[2]*current>0 for z in recent)/len(recent)
        sustained=(sum(z[2] for z in recent)/len(recent))
        balance=(math.copysign(min(abs(current),abs(sustained)),current)
                 if current*sustained>0 and aligned>=.75 else 0.0)
        self.quote=dict(at=exchange_time,price=price,first=prior[0][1],balance=balance,
                        volume=b+a,n=len(recent),spread=spread)


def _rad24_extra_source(venue, recent):
    import websocket
    wait=2
    while True:
        sock=None
        recent.pop(venue,None)
        try:
            if venue=="BRTI":
                if not market_feed.key_id or not market_feed.private_key:
                    log.info("RAFA_RADAR_FIVE BRTI unavailable: no configured market-data access")
                    return
                sock=websocket.create_connection("wss://external-api-ws.kalshi.com/trade-api/ws/v2",
                                                header=market_feed._headers(),timeout=9)
                sock.send(json.dumps({"id":1,"cmd":"subscribe","params":{
                    "channels":["cfbenchmarks_value"],"index_ids":["BRTI"]}}))
                last=time.monotonic()
                while True:
                    msg=json.loads(sock.recv())
                    if msg.get("type")=="error":
                        code=msg.get("msg",{}).get("code")
                        log.warning("RAFA_RADAR_FIVE BRTI subscription rejected code=%s",code if isinstance(code,int) else "unknown")
                        wait=90
                        break
                    if msg.get("type")!="cfbenchmarks_value":
                        if time.monotonic()-last>35:
                            raise ValueError("BRTI stale")
                        continue
                    body=msg.get("msg",{})
                    if body.get("index_id")!="BRTI":
                        continue
                    raw=body.get("data")
                    data=json.loads(raw) if isinstance(raw,str) else {}
                    avg=body.get("avg_60s_data") or {}
                    stamp=float(data.get("time",0))/1000
                    p=float(data.get("value",0))
                    value=float(avg.get("value",0))
                    n=int(avg.get("window_size",0))
                    if time.time()-5<=stamp<=time.time()+1 and p>0 and value>0 and 55<=n<=65:
                        recent[venue]={"at":stamp,"price":p,"mean":value,"n":n}
                        last=time.monotonic()
                        wait=2
            else:
                sock=websocket.create_connection("wss://api-pub.bitfinex.com/ws/2",timeout=9)
                sock.send(json.dumps({"event":"subscribe","channel":"book","symbol":"tBTCUSD","prec":"P0","freq":"F0","len":"25"}))
                chan=None
                book={}
                previous=0
                while True:
                    msg=json.loads(sock.recv())
                    if isinstance(msg,dict):
                        if msg.get("event")=="subscribed" and msg.get("symbol")=="tBTCUSD":
                            chan=msg.get("chanId")
                        if msg.get("event")=="error" or msg.get("code") in (20051,20060):
                            raise ValueError("Bitfinex subscription/reset")
                        continue
                    if len(msg)<2 or msg[0]!=chan or not isinstance(msg[1],list) or not msg[1]:
                        continue
                    block=msg[1]
                    if isinstance(block[0],list):
                        book.clear()
                        rows=block
                    else:
                        if not book:
                            continue
                        rows=[block]
                    for price,count,amount in rows:
                        p,a=float(price),float(amount)
                        if not(math.isfinite(p) and math.isfinite(a)) or p<=0:
                            raise ValueError("bad Bitfinex level")
                        if count==0:
                            book.pop(p,None)
                        elif a:
                            book[p]=a
                    now=time.time()
                    if now-previous<.4:
                        continue
                    previous=now
                    bids=sorted(((p,a) for p,a in book.items() if a>0),reverse=True)
                    asks=sorted((p,-a) for p,a in book.items() if a<0)
                    if len(bids)<5 or len(asks)<5 or bids[0][0]>=asks[0][0]:
                        recent.pop(venue,None)
                        continue
                    # Channel exposes local receipt timing here, not an exchange timestamp.
                    b=sum(a/(1+i) for i,(_,a) in enumerate(bids[:5]))
                    a=sum(a/(1+i) for i,(_,a) in enumerate(asks[:5]))
                    recent[venue]={"at":now,"price":(bids[0][0]+asks[0][0])/2,
                                  "balance":(b-a)/(b+a),"clock":"received"}
                    wait=2
        except Exception as exc:
            log.warning("RAFA_RADAR_FIVE %s reconnect %s",venue,type(exc).__name__)
        finally:
            recent.pop(venue,None)
            if sock is not None:
                try:sock.close(timeout=1)
                except Exception:pass
        time.sleep(wait)
        wait=min(120,wait*2)


def _rad24_same_kalshi_book(now):
    with market_feed.lock:
        tickers=[t for t in market_feed.tickers if t.startswith("KXBTC15M-")]
    for ticker in reversed(tickers):
        book=market_feed._book(ticker,ws_only=True)
        if not book or now-book[2]>5 or book[2]>now+.5:
            continue
        bids,asks=ladders(book[0],"UP")
        if bids and asks:
            return dict(ticker=ticker,at=book[2],bid=float(bids[0][0]),ask=float(asks[0][0]),
                        bidDepth=float(sum(q for _,q in bids[:5])),
                        askDepth=float(sum(q for _,q in asks[:5])))
    return None


def _rad24_l2_worker(key, auth):
    import threading
    live={}
    extra={}
    old={}
    last_save=0.0
    path=os.path.join(os.path.dirname(DB_PATH) or ".", "rafa_radar_ws_bars.sqlite3")
    try:
        with sqlite3.connect(path,timeout=1) as cache:
            cache.execute("CREATE TABLE IF NOT EXISTS bars(venue TEXT PRIMARY KEY,payload TEXT NOT NULL)")
            old={k:json.loads(v) for k,v in cache.execute("SELECT venue,payload FROM bars WHERE venue IN ('CB','KR')")}
    except (sqlite3.Error,ValueError):
        pass
    threading.Thread(target=_rad24_kalshi_trades,args=(live,),daemon=True,name="rafa-kalshi-trades").start()
    for venue in ("BF","BRTI"):
        threading.Thread(target=_rad24_extra_source,args=(venue,extra),daemon=True,name="rafa-source-"+venue).start()
    endpoints={
        "CB":("wss://ws-feed.exchange.coinbase.com",
              [{"type":"subscribe","product_ids":["BTC-USD"],"channels":["level2_batch","matches"]}]),
        "KR":("wss://ws.kraken.com/v2",
              [{"method":"subscribe","params":{"channel":"book","symbol":["BTC/USD"],"depth":10}},
               {"method":"subscribe","params":{"channel":"trade","symbol":["BTC/USD"],"snapshot":False}}])
    }
    def stream(venue):
        import websocket
        delay=1
        last_notice=0
        while True:
            socket=None
            state=_RadarL2Book(venue)
            state.tape=_RadarSocketTape(venue,old.get(venue,[]))
            live[venue]=state
            try:
                url,subscriptions=endpoints[venue]
                socket=websocket.create_connection(url,timeout=12,enable_multithread=False)
                since=time.monotonic()
                for command in subscriptions:
                    socket.send(json.dumps(command))
                while True:
                    msg=socket.recv()
                    if not msg:
                        raise ValueError("public book disconnected")
                    state.feed(json.loads(msg,parse_float=Decimal),time.time())
                    if state.quote and delay!=1:
                        delay=1
                    if not state.quote and time.monotonic()-since>90:
                        raise ValueError("public book not current")
                    if state.last_sample and time.time()-state.last_sample>20:
                        raise ValueError("public book stale")
            except Exception as exc:
                if state.tape:
                    old[venue]=state.tape.history(time.time())
                live[venue]=None
                if time.time()-last_notice>=60:
                    log.warning("RAFA_RADAR_L2 reconnect venue=%s kind=%s",venue,type(exc).__name__)
                    last_notice=time.time()
            finally:
                if socket is not None:
                    try:socket.close(timeout=1)
                    except Exception:pass
            time.sleep(delay)
            delay=min(30,delay*2)
    for venue in endpoints:
        threading.Thread(target=stream,args=(venue,),daemon=True,name="rafa-l2-"+venue).start()
    session=requests.Session()
    headers={"X-Rafa-Ingest":key,"OAI-Sites-Authorization":"Bearer "+auth,"Origin":_RAD24_ORIGIN}
    last_send=0.0
    last_status=None
    heartbeat=0.0
    while True:
        now=time.time()
        pace=4.0
        if now-last_send>=pace:
            last_send=now
            try:
                k,c=live.get("KR"),live.get("CB")
                raw_k=_rad24_same_kalshi_book(now)
                contract=live.get("K_TAPE")
                if raw_k and contract and raw_k["ticker"]==contract[0]:
                    contract[1].quote(raw_k)
                live_motors={
                    "CB":c.tape.frame(now) if c and c.tape else None,
                    "KR":k.tape.frame(now) if k and k.tape else None,
                    "K":dict(**contract[1].frame(now),ticker=contract[0]) if contract else None,
                }
                frame={"KR":k.quote if k else None,"CB":c.quote if c else None,"trade":k.trade if k else None,
                       "BF":extra.get("BF"),"BRTI":extra.get("BRTI"),"K":raw_k,"motors":live_motors}
                if now-last_save>=65:
                    last_save=now
                    try:
                        with sqlite3.connect(path,timeout=1) as cache:
                            for name,state in (("CB",c),("KR",k)):
                                if state and state.tape:
                                    cache.execute("INSERT OR REPLACE INTO bars VALUES (?,?)",
                                                  (name,json.dumps(state.tape.history(now),separators=(",",":"))))
                    except sqlite3.Error:
                        pass
                response=session.post(_RAD24_ORIGIN+"/api/lead-l2",json=frame,headers=headers,
                                      timeout=5,allow_redirects=False)
                report=response.json().get("books",{}) if response.status_code==201 else {}
                status=(response.status_code,report.get("CB") is not None,report.get("KR") is not None)
                if now-heartbeat>=300 or status!=last_status:
                    log.info("RAFA_RADAR_ALL_WS venue freshness=%s closed_bars=%s",
                             {n:bool(x and x["at"]) for n,x in live_motors.items()},
                             {n:len(x["bars"]) if x else 0 for n,x in live_motors.items()})
                if status!=last_status or now-heartbeat>=300:
                    log.info("RAFA_RADAR_L2 http=%s coinbase=%s kraken=%s ages_ms=%s",
                             *status, report)
                    last_status,heartbeat=status,now
            except (requests.RequestException,ValueError,AttributeError):
                if now-heartbeat>=60:
                    log.warning("RAFA_RADAR_L2 site heartbeat unavailable")
                    heartbeat=now
        time.sleep(.35)


def _rad24_start():
    global _rad24_queue
    from queue import Queue
    from threading import Thread
    key=os.getenv("RAFA_RADAR24_INGEST","")
    auth=os.getenv("RAFA_RADAR24_SITES_AUTH","")
    if key and auth and _rad24_queue is None:
        _rad24_queue=Queue(256)
        Thread(target=_rad24_worker,args=(_rad24_queue,key,auth),daemon=True,name="rafa-radar24-mirror").start()
        Thread(target=_rad24_l2_worker,args=(key,auth),daemon=True,name="rafa-radar-l2-watch").start()

def _rad24_worker(q,key,auth):
    from queue import Empty
    path=os.path.join(os.path.dirname(DB_PATH) or ".", "rafa_radar24_outbox.sqlite3")
    headers={"X-Rafa-Ingest":key,"OAI-Sites-Authorization":"Bearer "+auth,"Origin":_RAD24_ORIGIN}
    last_sample=last_warning=last_cb=0
    cb_at=0
    cb_candles=[]
    pending=None
    session=requests.Session()
    def send(route,body):
        return session.post(_RAD24_ORIGIN+route,json=body,headers=headers,timeout=7,allow_redirects=False)
    while True:
        try:
            if pending is None:
                try:pending=q.get(timeout=3)
                except Empty:pass
            with sqlite3.connect(path,timeout=1) as db:
                db.execute("CREATE TABLE IF NOT EXISTS pending (id TEXT PRIMARY KEY,at INT,text TEXT)")
                if pending:
                    db.execute("INSERT OR IGNORE INTO pending VALUES(?,?,?)",pending)
                    db.commit()
                    pending=None
                now=time.time()
                if now-last_sample>=25:
                    last_sample=now
                    if now-last_cb>=55:
                        last_cb=now
                        try:
                            rr=requests.get("https://api.exchange.coinbase.com/products/BTC-USD/candles",
                                params={"granularity":60,"start":datetime.fromtimestamp(now-2520,timezone.utc).isoformat(),
                                        "end":datetime.fromtimestamp(now,timezone.utc).isoformat()},
                                headers={"Accept":"application/json","User-Agent":"RafaRadar24/1.0"},timeout=4,allow_redirects=False)
                            if rr.ok:
                                rows=rr.json()
                                if isinstance(rows,list):
                                    cb_at=int(time.time());cb_candles=rows[:64]
                        except (requests.RequestException,ValueError):
                            pass
                    r=send("/api/sample",{"cb_at":cb_at,"cb_candles":cb_candles} if now-cb_at<=55 else {})
                    if r.ok:
                        data=r.json()
                        log.info("RAFA_RADAR24 sample ticker=%s usable=%s",data.get("ticker"),data.get("count"))
                    elif now-last_warning>=120:
                        last_warning=now
                        log.warning("RAFA_RADAR24 sampling HTTP %s; Telegram unchanged",r.status_code)
                for ident,at,body in db.execute("SELECT id,at,text FROM pending ORDER BY at LIMIT 4").fetchall():
                    r=send("/api/telegram-ingest",{"id":ident,"at":at,"text":body})
                    if r.status_code==201:
                        db.execute("DELETE FROM pending WHERE id=?",(ident,))
                        db.commit()
                        log.info("RAFA_RADAR24 mirrored owner prediction")
                    else:
                        if now-last_warning>=120:
                            last_warning=now
                            log.warning("RAFA_RADAR24 mirror HTTP %s; Telegram unchanged",r.status_code)
                        break
        except Exception as e:
            if time.time()-last_warning>=120:
                last_warning=time.time()
                log.warning("RAFA_RADAR24 bridge unavailable (%s); Telegram unchanged",type(e).__name__)
            time.sleep(2)

def notify(msg, db=None, broadcast=False, photo=None, subscriber_msg=None):
    if broadcast and alerts_paused():
        log.info("Broadcast notification suppressed until ALERTS_PAUSED_UNTIL")
        return False
    if not TOKEN:
        log.warning("Telegram not configured")
        return False
    owner_id = str(btc_assistant.OWNER_ID)
    if broadcast and db is not None:
        recipients = {str(row[0]) for row in db.execute(
            "SELECT chat_id FROM telegram_subscribers").fetchall()
            if btc_assistant.allowed(db, str(row[0]))}
        if btc_assistant.valid_private_id(owner_id):
            recipients.add(owner_id)
    else:
        recipients = {owner_id} if btc_assistant.valid_private_id(owner_id) else set()
    recipients.discard("")
    if not recipients:
        log.warning("Telegram has no subscribed recipients")
        return False

    delivered = False
    for recipient in recipients:
        is_owner = recipient == owner_id
        if broadcast and not is_owner and subscriber_msg is None:
            continue
        recipient_msg = msg if (not broadcast or is_owner) else subscriber_msg
        recipient_photo = photo if (not broadcast or is_owner) else None
        try:
            response = None
            copied_text = recipient_msg[:4000]
            if recipient_photo is not None:
                copied_text = recipient_msg[:1024]
                response = http.post(
                    "https://api.telegram.org/bot" + TOKEN + "/sendPhoto",
                    data={"chat_id": recipient, "caption": recipient_msg[:1024]},
                    files={"photo": ("rafa_signal.png", recipient_photo, "image/png")}, timeout=20)
                if response.status_code in (400, 413, 415):
                    response = None
            if response is None:
                copied_text = recipient_msg[:4000]
                response = http.post(
                    "https://api.telegram.org/bot" + TOKEN + "/sendMessage",
                    json={"chat_id": recipient, "text": recipient_msg[:4000]}, timeout=15)
            if response.ok and response.json().get("ok"):
                delivered = True
                if recipient == owner_id:
                    try:
                        _rad24_enqueue(copied_text, response.json().get('result',{}).get('message_id'))
                    except Exception:
                        log.warning('RAFA_RADAR24 mirror skipped; Telegram unchanged')
            elif broadcast and db is not None and response.status_code in (400, 403):
                # A user may have blocked the bot or deleted their Telegram account.
                db.execute("DELETE FROM telegram_subscribers WHERE chat_id=?",
                           (recipient,))
                log.info("Removed an unreachable Telegram subscriber")
            else:
                log.warning("Telegram delivery failed with HTTP %s", response.status_code)
        except (requests.RequestException, ValueError):
            log.exception("Telegram send failed")
    return delivered

def quote(m):
    # Only a fresh, sequence-checked WebSocket book for this exact active ticker.
    live = market_feed.quote(m.get("ticker", ""))
    if live is not None:
        return live
    bid, ask = dec(m.get("yes_bid_dollars")), dec(m.get("yes_ask_dollars"))
    if bid is None or ask is None or not (Decimal(0) < bid <= ask < Decimal(1)):
        return None
    return bid, ask, (bid + ask) / 2

def sample(db, ticker, now, mid):
    db.execute("INSERT OR IGNORE INTO kalshi_only_samples VALUES (?,?,?)",
               (ticker, now, str(mid)))

def recent_btc_streak(db, now):
    """Return the current signed BTC streak using outcomes from this 06:00 NY session."""
    session_start = pattern_session_start(now)
    try:
        rows = db.execute("""SELECT close_time,direction FROM kalshi_15m_outcomes
            WHERE close_time>=? AND close_time<=? ORDER BY close_time DESC LIMIT 16""",
            (int(session_start), int(now))).fetchall()
    except sqlite3.Error:
        log.exception("Recent BTC 15m streak unavailable")
        return 0.0, "Contexto de racha BTC 15m: datos no disponibles."
    if not rows:
        return 0.0, "Contexto de racha BTC 15m: reuniendo cierres oficiales desde las 6:00 a. m. NY."
    direction = rows[0][1]
    if direction not in ("UP", "DOWN"):
        return 0.0, "Contexto de racha BTC 15m: dato oficial inválido."
    streak = 1
    previous_close = rows[0][0]
    for close_time, item_direction in rows[1:]:
        if item_direction != direction or previous_close-close_time != 900:
            break
        streak += 1
        previous_close = close_time
    signed_streak = min(streak, 4) / 4.0
    if direction == "DOWN":
        signed_streak = -signed_streak
    return signed_streak, f"📚 Racha BTC 15m de hoy: {direction_label(direction)} × {streak} cierres consecutivos desde las 6:00 a. m. NY."


def btc_cycle_context(db, now):
    """Compare today's latest three BTC cycles only with matches from today's 06:00 NY session."""
    global btc_cycle_context_cache
    session_start = pattern_session_start(now)
    latest_row = db.execute("""SELECT MAX(close_time) FROM kalshi_15m_outcomes
        WHERE close_time>=? AND close_time<=?""",
        (int(session_start), int(now))).fetchone()
    latest_close = latest_row[0] if latest_row else None
    if (btc_cycle_context_cache is not None
            and btc_cycle_context_cache[0] == session_start
            and btc_cycle_context_cache[1] == latest_close
            and now-btc_cycle_context_cache[2] < 60):
        return btc_cycle_context_cache[3], btc_cycle_context_cache[4]

    rows = db.execute("""SELECT close_time,direction FROM kalshi_15m_outcomes
        WHERE close_time>=? AND close_time<=?
        ORDER BY close_time DESC LIMIT 600""",
        (int(session_start), int(now))).fetchall()
    rows.reverse()
    if len(rows) < 3:
        result = (None, "Patrón BTC 15m de hoy: reuniendo tres cierres oficiales desde las 6:00 a. m. NY.")
    else:
        times = [row[0] for row in rows]
        directions = [row[1] for row in rows]
        pattern = tuple(directions[-3:])
        pattern_text = " → ".join(pattern)
        if times[-1]-times[-2] != 900 or times[-2]-times[-3] != 900:
            result = (None, "Patrón BTC 15m de hoy: faltan cierres consecutivos para comparar.")
        else:
            following = []
            for index in range(3, len(directions)):
                if (times[index]-times[index-1] == 900
                        and times[index-1]-times[index-2] == 900
                        and times[index-2]-times[index-3] == 900
                        and tuple(directions[index-3:index]) == pattern):
                    following.append(directions[index])
            count = len(following)
            ups = sum(direction == "UP" for direction in following)
            downs = count-ups
            bias = None
            if count >= 12:
                posterior_up = (ups+1)/(count+2)
                if posterior_up >= 0.65:
                    bias = "UP"
                elif posterior_up <= 0.35:
                    bias = "DOWN"
            if count:
                summary = (f"Patrón de hoy {pattern_text}: después hubo UP {ups}/{count} "
                           f"y DOWN {downs}/{count} veces.")
            else:
                summary = f"Patrón de hoy {pattern_text}: todavía no hay casos comparables."
            if bias is None:
                summary += " Muestra insuficiente para inclinar la señal."
            else:
                summary += f" Sesgo de hoy: {direction_label(bias)}."
            result = (bias, summary)
    btc_cycle_context_cache = (session_start, latest_close, now, result[0], result[1])
    return result


def prepare_btc_opening_context(db, now):
    """Prepare streak and three-cycle context from outcomes since 06:00 New York time."""
    global btc_opening_context_cache
    session_start = pattern_session_start(now)
    latest_row = db.execute("""SELECT MAX(close_time) FROM kalshi_15m_outcomes
        WHERE close_time>=? AND close_time<=?""",
        (int(session_start), int(now))).fetchone()
    latest_close = latest_row[0] if latest_row else None
    if (btc_opening_context_cache is not None
            and btc_opening_context_cache[0] == session_start
            and btc_opening_context_cache[1] == latest_close
            and now-btc_opening_context_cache[2] < 60):
        return btc_opening_context_cache[3:]
    cycle_bias, cycle_summary = btc_cycle_context(db, now)
    btc_streak, streak_text = recent_btc_streak(db, now)
    btc_opening_context_cache = (
        session_start, latest_close, now, btc_streak, streak_text, cycle_bias, cycle_summary)
    log.debug("Prepared today's BTC opening context from 06:00 New York outcomes")
    return btc_opening_context_cache[3:]


def record_kalshi_15m_chart(db, now):
    """Store settled Kalshi BTC 15m outcomes and send their streak chart."""
    payload = get_json("/markets", {
        "series_ticker": SERIES, "status": "settled", "limit": 100
    })
    if payload is None:
        return
    for market in payload.get("markets", []):
        ticker = market.get("ticker", "")
        if not isinstance(ticker, str) or not ticker.startswith(SERIES + "-"):
            continue
        opened, closes = ts(market.get("open_time")), ts(market.get("close_time"))
        result = str(market.get("result") or "").lower()
        if opened is None or closes is None or closes > now:
            continue
        # Only retain 15-minute BTC contracts with an official yes/no settlement.
        if abs((closes - opened) - 900) > 60 or result not in ("yes", "no"):
            continue
        direction = "UP" if result == "yes" else "DOWN"
        db.execute("""INSERT OR IGNORE INTO kalshi_15m_outcomes
            (close_time, ticker, result, direction) VALUES (?,?,?,?)""",
            (int(closes), ticker, result, direction))

    latest = db.execute("""SELECT close_time, ticker, result, direction
                           FROM kalshi_15m_outcomes
                           ORDER BY close_time DESC LIMIT 1""").fetchone()
    if latest is None:
        return
    close_time, ticker, result, direction = latest
    if db.execute("SELECT 1 FROM kalshi_15m_chart_sent WHERE close_time=?",
                  (close_time,)).fetchone():
        return
    rows = db.execute("""SELECT close_time, direction
                         FROM kalshi_15m_outcomes
                         ORDER BY close_time DESC LIMIT 16""").fetchall()
    rows.reverse()
    last_four = rows[-4:]
    up_16 = sum(row[1] == "UP" for row in rows)
    down_16 = sum(row[1] == "DOWN" for row in rows)
    up_4 = sum(row[1] == "UP" for row in last_four)
    down_4 = sum(row[1] == "DOWN" for row in last_four)
    direction = rows[-1][1]
    markers = {"UP": "🟩", "DOWN": "🟥"}
    chart = "".join(markers[row[1]] for row in rows)
    streak = 0
    for row in reversed(rows):
        if row[1] != direction:
            break
        streak += 1
    arrow = direction_label(direction)
    close_label = datetime.fromtimestamp(close_time, timezone.utc).strftime("%H:%M UTC")
    message = (
        "📊 KALSHI BTC 15M · resultados oficiales\n"
        f"🟥 DOWN | 🟩 UP · antiguo → reciente\n{chart}\n"
        f"Últimas 4: DOWN {down_4} · UP {up_4}\n"
        f"Últimas 16: DOWN {down_16} · UP {up_16}\n"
        f"Racha actual: {arrow} × {streak}\n"
        f"Último cierre {close_label}: {result.upper()} · {ticker}"
    )
    if notify(message, db=db, broadcast=True):
        db.execute("INSERT OR IGNORE INTO kalshi_15m_chart_sent VALUES (?)",
                   (close_time,))

def record_settled_eth_results(db, now):
    """Keep recent official ETH 15-minute settlements for Kalshi-only cycle learning."""
    payload = get_json("/markets", {
        "series_ticker": ETH_SERIES, "status": "settled", "limit": 100
    })
    if payload is None:
        return
    for market in payload.get("markets", []):
        ticker = market.get("ticker", "")
        if not isinstance(ticker, str) or not ticker.startswith(ETH_SERIES + "-"):
            continue
        opened, closes = ts(market.get("open_time")), ts(market.get("close_time"))
        result = str(market.get("result") or "").lower()
        if (opened is None or closes is None or closes > now
                or abs((closes-opened)-900) > 60 or result not in ("yes","no")):
            continue
        db.execute("""INSERT OR IGNORE INTO kalshi_only_results
            (ticker,result,observed_at) VALUES (?,?,?)""",
            (ticker,result,closes))


def journal_opening_quote(db, market, now, open_at, close_at):
    """Record an opening-minute quote for later out-of-sample evaluation."""
    elapsed = now - open_at
    if elapsed < 0 or elapsed > 60:
        return
    q = quote(market)
    if q is None:
        return
    bid, ask, mid = q
    kraken_price = None
    if kraken_last_quote and now - kraken_last_quote[0] <= 30:
        kraken_price = str(kraken_last_quote[1])
    db.execute("""INSERT OR IGNORE INTO kalshi_opening_journal
        (ticker, observed_at, close_at, yes_bid, yes_ask, yes_mid, kraken_usd)
        VALUES (?,?,?,?,?,?,?)""",
        (market["ticker"], now, close_at, str(bid), str(ask), str(mid), kraken_price))

def make_model_features(phase, mid, kalshi_change, remaining, btc_streak):
    """Use Kalshi and historical features only; Kraken is excluded from direction."""
    return [
        1.0 if phase in ("LAST_5M", "MID_5M") else 0.0,
        float(mid),
        float(kalshi_change) * 10.0,
        max(0.0, min(1.0, float(remaining) / 900.0)),
        max(-1.0, min(1.0, float(btc_streak))),
    ]


def _sigmoid(value):
    value = max(-30.0, min(30.0, value))
    return 1.0 / (1.0 + math.exp(-value))


def train_adaptive_model(db, now):
    """Fit a small local classifier from settled, out-of-sample bot forecasts."""
    window_start = now - ADAPTIVE_TRAIN_WINDOW_SECONDS
    rows = db.execute("""SELECT model_features, actual_direction
        FROM kalshi_prediction_feedback
        WHERE status='evaluated' AND source='bot_forecast'
          AND model_features IS NOT NULL
          AND actual_direction IN ('UP','DOWN')
          AND issued_at>=? AND issued_at<?
        ORDER BY evaluated_at ASC""",
        (window_start, now)).fetchall()
    examples = []
    for raw_features, actual in rows:
        try:
            features = json.loads(raw_features)
            if len(features) == 5 and all(math.isfinite(float(v)) for v in features):
                examples.append(([float(v) for v in features], 1.0 if actual == "UP" else 0.0))
        except (TypeError, ValueError):
            continue
    if len(examples) < 50:
        log.info("Adaptive training waiting for 50 scored forecasts; currently %d", len(examples))
        return False
    split = int(len(examples) * 0.8)
    split = max(35, min(split, len(examples) - 15))
    training, validation = examples[:split], examples[split:]
    if (sum(y for _, y in training) < 8
            or len(training) - sum(y for _, y in training) < 8
            or sum(y == 1.0 for _, y in validation) < 5
            or sum(y == 0.0 for _, y in validation) < 5):
        log.info("Adaptive training waiting for balanced UP/DOWN examples")
        return False
    columns = list(zip(*(x for x, _ in training)))
    means = [sum(col) / len(col) for col in columns]
    scales = []
    for col, mean in zip(columns, means):
        variance = sum((value - mean) ** 2 for value in col) / len(col)
        scales.append(math.sqrt(variance) or 1.0)

    def normalize(features):
        return [(value - mean) / scale for value, mean, scale in zip(features, means, scales)]

    weights = [0.0] * (len(examples[0][0]) + 1)
    learning_rate = 0.04
    for _ in range(500):
        gradients = [0.0] * len(weights)
        for features, label in training:
            vector = [1.0] + normalize(features)
            error = _sigmoid(sum(w * x for w, x in zip(weights, vector))) - label
            for index, value in enumerate(vector):
                gradients[index] += error * value
        for index in range(len(weights)):
            gradient = gradients[index] / len(training)
            if index:
                gradient += 0.01 * weights[index]
            weights[index] -= learning_rate * gradient

    true_up = true_down = hit_up = hit_down = 0
    for features, label in validation:
        probability = _sigmoid(sum(w * x for w, x in zip(weights, [1.0] + normalize(features))))
        predicted_up = probability >= 0.5
        if label == 1.0:
            true_up += 1
            hit_up += int(predicted_up)
        else:
            true_down += 1
            hit_down += int(not predicted_up)
    balanced_accuracy = ((hit_up / true_up) + (hit_down / true_down)) / 2
    if balanced_accuracy < 0.58:
        log.info("Adaptive model kept previous version; validation balanced accuracy %.3f",
                 balanced_accuracy)
        return False
    payload = {
        "weights": weights, "means": means, "scales": scales,
        "balanced_accuracy": balanced_accuracy, "samples": len(examples),
        "validation_samples": len(validation),
        "training_window_start": window_start, "trained_at": now,
    }
    db.execute("""INSERT INTO adaptive_models(name, model_json, trained_at, samples, validation_score)
        VALUES ('btc_direction', ?, ?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET model_json=excluded.model_json,
          trained_at=excluded.trained_at, samples=excluded.samples,
          validation_score=excluded.validation_score""",
        (json.dumps(payload, separators=(",", ":")), now, len(examples), balanced_accuracy))
    log.info("Adaptive BTC model trained: n=%d, validation balanced accuracy=%.3f",
             len(examples), balanced_accuracy)
    return True


def adaptive_model_allows(db, features, direction):
    """Log model disagreements for learning without suppressing requested alerts."""
    if features is None:
        return True
    row = db.execute("SELECT model_json FROM adaptive_models WHERE name='btc_direction'").fetchone()
    if not row:
        return True
    try:
        model = json.loads(row[0])
        if len(model.get("means", [])) != len(features):
            return True
        if (model.get("samples", 0) < 100
                or model.get("validation_samples", 0) < 20
                or model.get("balanced_accuracy", 0) < 0.62):
            return True
        vector = [1.0] + [
            (value - mean) / scale
            for value, mean, scale in zip(features, model["means"], model["scales"])
        ]
        probability_up = _sigmoid(sum(w * x for w, x in zip(model["weights"], vector)))
        model_direction = "UP" if probability_up >= 0.5 else "DOWN"
        confidence = max(probability_up, 1.0 - probability_up)
        if model_direction != direction and confidence >= 0.65:
            log.info("Adaptive model disagrees: leans %s vs signal %s (%.1f%%); alert remains enabled",
                     model_direction, direction, confidence*100)
    except (KeyError, TypeError, ValueError, IndexError, ZeroDivisionError):
        log.exception("Adaptive model could not read its saved parameters")
    return True

def adaptive_model_prediction(db, features, now):
    """Use a fresh BTC model trained on rolling seven-day forecast outcomes."""
    if features is None:
        return None
    row = db.execute("SELECT model_json,trained_at FROM adaptive_models WHERE name='btc_direction'").fetchone()
    if not row:
        return None
    try:
        model = json.loads(row[0])
        trained_at = float(row[1])
        if (now-trained_at > ADAPTIVE_MODEL_MAX_AGE_SECONDS
                or len(model.get("means", [])) != len(features)
                or model.get("samples", 0) < 50
                or model.get("validation_samples", 0) < 10
                or model.get("balanced_accuracy", 0) < 0.58):
            return None
        vector = [1.0] + [
            (float(value)-mean)/scale
            for value, mean, scale in zip(features, model["means"], model["scales"])
        ]
        probability_up = _sigmoid(sum(w*x for w,x in zip(model["weights"], vector)))
        confidence = max(probability_up, 1.0-probability_up)
        if confidence < 0.55:
            return None
        return ("UP" if probability_up >= 0.5 else "DOWN",
                probability_up, int(model["samples"]),
                float(model["balanced_accuracy"]))
    except (KeyError, TypeError, ValueError, IndexError, ZeroDivisionError):
        log.exception("Adaptive direction model could not be evaluated")
        return None


def cycle_pattern_summary(db, asset, now):
    """Summarize only completed Kalshi cycles and samples from today's 06:00 NY session."""
    session_start = pattern_session_start(now)
    if asset == "BTC":
        markets = db.execute("""SELECT ticker,direction FROM kalshi_15m_outcomes
            WHERE close_time>=? AND close_time<=? AND direction IN ('UP','DOWN')
            ORDER BY close_time DESC LIMIT 20""",
            (int(session_start), int(now))).fetchall()
    else:
        markets = db.execute("""SELECT ticker,CASE WHEN result='yes' THEN 'UP' ELSE 'DOWN' END
            FROM kalshi_only_results WHERE ticker LIKE ? AND observed_at>=?
              AND observed_at<=? AND result IN ('yes','no')
            ORDER BY observed_at DESC LIMIT 20""",
            (ETH_SERIES + "-%", session_start, now)).fetchall()
    completed = len(markets)
    up_closes = sum(direction == "UP" for _, direction in markets)
    down_closes = completed - up_closes
    above_seconds = below_seconds = flips = observed_cycles = 0.0
    if markets:
        tickers = [ticker for ticker, _ in markets]
        placeholders = ",".join("?" for _ in tickers)
        samples = db.execute(
            f"SELECT ticker,observed_at,yes_mid FROM kalshi_only_samples "
            f"WHERE ticker IN ({placeholders}) AND observed_at>=? AND observed_at<=? "
            f"ORDER BY ticker,observed_at",
            (*tickers, session_start, now)).fetchall()
        by_ticker = {}
        for ticker, observed, raw_mid in samples:
            mid = dec(raw_mid)
            if mid is not None:
                by_ticker.setdefault(ticker, []).append((float(observed), mid))
        for ticker in tickers:
            points = by_ticker.get(ticker, [])
            if len(points) < 2:
                continue
            observed_cycles += 1
            for (time_a, mid_a), (time_b, mid_b) in zip(points, points[1:]):
                elapsed = max(0.0, time_b-time_a)
                if mid_a >= Decimal("0.50"):
                    above_seconds += elapsed
                    if mid_b < Decimal("0.50"):
                        flips += 1
                else:
                    below_seconds += elapsed
                    if mid_b >= Decimal("0.50"):
                        flips += 1
    if observed_cycles:
        above_avg = above_seconds/60/observed_cycles
        below_avg = below_seconds/60/observed_cycles
        flip_avg = flips/observed_cycles
        quote_text = (f"Kalshi YES >50¢ {above_avg:.1f} min/ciclo · "
                      f"<50¢ {below_avg:.1f} min/ciclo · {flip_avg:.1f} giros/ciclo")
    else:
        quote_text = "duración y giros intracontrato: reuniendo muestras"
    return {
        "markets": markets, "completed": completed, "up": up_closes,
        "down": down_closes,
        "summary": (f"Ciclos de hoy desde 6:00 a. m. NY n={completed}: "
                    f"UP {up_closes}/DOWN {down_closes}; {quote_text}."),
    }


def combo_directional_bias(db, asset, now):
    """Compare today's settled combo legs only, preserving older results in storage."""
    prefix = "btc" if asset == "BTC" else "eth"
    ticker_column = prefix + "_ticker"
    direction_column = prefix + "_direction"
    session_start = pattern_session_start(now)
    rows = db.execute(f"""SELECT c.{direction_column},
            CASE WHEN r.result='yes' THEN 'UP' ELSE 'DOWN' END
        FROM kalshi_combo_forecasts c
        JOIN kalshi_only_results r ON r.ticker=c.{ticker_column}
        WHERE r.result IN ('yes','no') AND c.alert_sent=1 AND c.issued_at>=? AND c.issued_at<=?
        ORDER BY c.issued_at DESC LIMIT 100""",
        (session_start, now)).fetchall()
    rates = {}
    for direction in ("UP", "DOWN"):
        samples = [actual == direction for predicted, actual in rows
                   if predicted == direction]
        if len(samples) >= 5:
            rates[direction] = (sum(samples)+1)/(len(samples)+2)
    if "UP" not in rates or "DOWN" not in rates:
        return 0.0
    return max(-1.0, min(1.0, rates["UP"]-rates["DOWN"]))


def learned_direction(db, market, asset, now, phase):
    """Combine completed Kalshi cycles with this contract's live Kalshi quote movement."""
    q = quote(market)
    if q is None:
        return None
    _, _, mid = q
    close_at = ts(market.get("close_time")) or now+900
    opened_at = ts(market.get("open_time"))
    previous_context = ""
    previous_direction = None
    opening_path_score = 0.0
    if phase == "EARLY_5M" and asset == "BTC" and opened_at is not None:
        previous = db.execute("""SELECT ticker,direction,close_time FROM kalshi_15m_outcomes
            WHERE close_time BETWEEN ? AND ? AND direction IN ('UP','DOWN')
            ORDER BY close_time DESC LIMIT 1""",
            (int(opened_at)-5, int(opened_at)+5)).fetchone()
        if previous is None:
            log.info("Opening forecast waiting for the previous official BTC settlement: %s",
                     market.get("ticker", ""))
            return None
        previous_ticker, previous_direction, previous_close = previous
        prior_path = db.execute("""SELECT yes_mid FROM kalshi_only_samples
            WHERE ticker=? ORDER BY observed_at ASC""", (previous_ticker,)).fetchall()
        path_values = [dec(row[0]) for row in prior_path]
        path_values = [value for value in path_values if value is not None]
        if len(path_values) < 2:
            log.info("Opening forecast waiting for full Kalshi YES path of previous contract %s",
                     previous_ticker)
            return None
        quote_change = float(path_values[-1] - path_values[0])
        above_share = sum(value >= Decimal("0.50") for value in path_values) / len(path_values)
        opening_path_score = max(-1.0, min(1.0,
            0.55 * max(-1.0, min(1.0, quote_change / 0.05))
            + 0.45 * (2.0 * above_share - 1.0)))
        crossings = sum((left >= Decimal("0.50")) != (right >= Decimal("0.50"))
                        for left, right in zip(path_values, path_values[1:]))
        previous_context = (
            f"Contrato anterior {previous_ticker}: resultado oficial {previous_direction}; "
            f"YES {path_values[0]:.3f}→{path_values[-1]:.3f}, "
            f"muestras={len(path_values)}, cruces de 50¢={crossings}."
        )
    else:
        prior_quote = db.execute("""SELECT yes_mid FROM kalshi_only_samples
            WHERE ticker=? AND observed_at<=? ORDER BY observed_at DESC LIMIT 1""",
            (market.get("ticker", ""), now-60)).fetchone()
        prior_mid = dec(prior_quote[0]) if prior_quote else None
        quote_change = float(mid-prior_mid) if prior_mid is not None else 0.0
    cycle = cycle_pattern_summary(db, asset, now)
    outcomes = [direction for _, direction in cycle["markets"]]
    history_score = ((cycle["up"]-cycle["down"])/cycle["completed"]
                     if cycle["completed"] else 0.0)
    live_score = max(-1.0, min(1.0, quote_change/0.05))
    combo_bias = combo_directional_bias(db, asset, now) if phase == "COMBO_5M" else 0.0
    if phase == "EARLY_5M" and previous_direction in ("UP", "DOWN"):
        previous_score = 1.0 if previous_direction == "UP" else -1.0
        combined_score = 0.50*previous_score + 0.25*opening_path_score + 0.25*history_score
    else:
        combined_score = 0.55*live_score + 0.35*history_score + 0.10*combo_bias
    if combined_score > 0:
        direction = "UP"
    elif combined_score < 0:
        direction = "DOWN"
    elif previous_direction in ("UP", "DOWN"):
        direction = previous_direction
    elif outcomes:
        direction = outcomes[0]
    else:
        direction = "UP" if mid >= Decimal("0.50") else "DOWN"
    btc_streak, _, _, cycle_summary = prepare_btc_opening_context(db, now)
    feature_phase = "LAST_5M" if phase in ("LAST_5M", "MID_5M", "COMBO_5M") else "EARLY_5M"
    features = make_model_features(feature_phase, mid, quote_change,
                                   close_at-now, btc_streak)
    if asset == "BTC":
        model_hint = adaptive_model_prediction(db, features, now)
        if model_hint is not None:
            model_direction, model_probability_up, model_samples, model_score = model_hint
            model_confidence = max(model_probability_up, 1.0-model_probability_up)
            if (model_samples >= 100 and model_score >= 0.62
                    and model_confidence >= 0.65):
                if model_direction != direction:
                    log.info(
                        "Validated adaptive model selected %s over Kalshi cycle direction %s "
                        "(confidence %.1f%%, balanced validation %.1f%%, n=%d)",
                        model_direction, direction, model_confidence*100,
                        model_score*100, model_samples)
                direction = model_direction
            else:
                log.info(
                    "Adaptive model remains advisory: confidence %.1f%%, "
                    "balanced validation %.1f%%, n=%d",
                    model_confidence*100, model_score*100, model_samples)
    basis = (f"Kalshi actual + histórico n={cycle['completed']} "
             f"(UP {cycle['up']}/DOWN {cycle['down']}) + movimiento YES {quote_change:+.3f}")
    return (direction, features, basis, quote_change,
            f"{previous_context} {cycle['summary']} {cycle_summary}".strip())


def maybe_train_adaptive_model(db, now):
    """Retrain from a rolling seven-day window as fresh official outcomes arrive."""
    window_start = now - ADAPTIVE_TRAIN_WINDOW_SECONDS
    eligible = """FROM kalshi_prediction_feedback
        WHERE status='evaluated' AND source='bot_forecast' AND model_features IS NOT NULL
          AND actual_direction IN ('UP','DOWN')"""
    recent_count = db.execute(
        "SELECT COUNT(*) " + eligible + " AND issued_at>=? AND issued_at<?",
        (window_start, now)).fetchone()[0]
    total_seen = db.execute("SELECT COUNT(*) " + eligible).fetchone()[0]
    state_key = "adaptive_training_state_rolling_7d"
    row = db.execute("SELECT value FROM telegram_state WHERE key=?", (state_key,)).fetchone()
    previous_total = 0
    if row:
        try:
            previous_total = int(row[0].rsplit(":", 1)[-1])
        except (TypeError, ValueError):
            previous_total = 0
    if recent_count < 50:
        if row is None or total_seen >= previous_total + ADAPTIVE_TRAIN_RETRY_NEW_EXAMPLES:
            log.info("Continuous training waiting for 50 scored forecasts in the last 7 days; currently %d",
                     recent_count)
            state = f"pending:{total_seen}"
            db.execute("""INSERT INTO telegram_state(key,value) VALUES (?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (state_key, state))
        return
    if row is not None and total_seen < previous_total + ADAPTIVE_TRAIN_RETRY_NEW_EXAMPLES:
        return
    log.info("Continuous training pass: reviewing %d scored forecasts in the last 7 days",
             recent_count)
    trained = train_adaptive_model(db, now)
    state = f"{'trained' if trained else 'pending'}:{total_seen}"
    db.execute("""INSERT INTO telegram_state(key,value) VALUES (?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (state_key, state))



def adaptive_direction_gate(db, phase, direction, asset="BTC"):
    """Measure recent accuracy for learning, but never pause an alert automatically."""
    if phase in ("COMBO_5M", "COMBO_6M"):
        table = db.execute("""SELECT 1 FROM sqlite_master
            WHERE type='table' AND name='kalshi_combo_forecasts'""").fetchone()
        if not table:
            return True
        prefix = "btc" if asset == "BTC" else "eth"
        ticker_column = prefix + "_ticker"
        direction_column = prefix + "_direction"
        rows = db.execute(f"""SELECT c.{direction_column},
                CASE WHEN r.result='yes' THEN 'UP' ELSE 'DOWN' END
            FROM kalshi_combo_forecasts c
            JOIN kalshi_only_results r ON r.ticker=c.{ticker_column}
            WHERE r.result IN ('yes','no') AND c.alert_sent=1
            ORDER BY r.observed_at DESC LIMIT 12""").fetchall()
    else:
        rows = db.execute("""SELECT predicted_direction, actual_direction
            FROM kalshi_prediction_feedback
            WHERE status='evaluated' AND source='bot_forecast' AND phase=?
              AND predicted_direction IN ('UP','DOWN') AND actual_direction IN ('UP','DOWN')
            ORDER BY evaluated_at DESC LIMIT 12""", (phase,)).fetchall()
    direction_rows = [(predicted, actual) for predicted, actual in rows
                      if predicted == direction][:8]
    if len(direction_rows) >= 4:
        hits = sum(actual == direction for _, actual in direction_rows)
        accuracy = hits / len(direction_rows)
        log.info("Learning context %s %s %s accuracy %.0f%% (%d/%d); alert remains enabled",
                 phase, asset, direction, accuracy * 100, hits, len(direction_rows))
    if len(rows) >= 4:
        hits = sum(predicted == actual for predicted, actual in rows)
        log.info("Learning context %s overall accuracy %.0f%% (%d/%d); alert remains enabled",
                 phase, 100*hits/len(rows), hits, len(rows))
    return True

def rafa_candle_context(db, ticker, phase, now):
    # Closed Kraken OHLC candles only; never use the unfinished candle.
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_candle_context
        (ticker TEXT, phase TEXT, issued REAL, features TEXT,
         PRIMARY KEY(ticker,phase))""")
    features = {}
    for interval in (1, 5, 15):
        try:
            payload = requests.get("https://api.kraken.com/0/public/OHLC",
                params={"pair":"XBTUSD","interval":interval}, timeout=4).json()
            result = payload.get("result", {})
            candles = next((v for k,v in result.items() if k != "last"), [])
            closed = [x for x in candles if float(x[0])+interval*60 <= now]
            if len(closed) < 6:
                continue
            recent = closed[-6:]
            first, last = float(recent[0][4]), float(recent[-1][4])
            if first <= 0 or last <= 0:
                continue
            features[str(interval)] = {
                "return": last/first-1,
                "last_body": (last-float(recent[-1][1]))/last,
                "range": (max(float(x[2]) for x in recent)-min(float(x[3]) for x in recent))/last,
                "volume": float(recent[-1][6]),
                "closed_at": float(recent[-1][0])+interval*60}
        except Exception:
            log.warning("Rafa candle data unavailable for %s minutes", interval)
    db.execute("INSERT OR IGNORE INTO rafa_candle_context VALUES (?,?,?,?)",
               (ticker,phase,now,json.dumps(features)))
    log.info("Rafa candle context %s %s intervals=%s",ticker,phase,list(features))
    return features

def shadow_record(db, ticker, phase, now, direction, q, change, volume, kraken_direction):
    hour = time.gmtime(now).tm_hour
    session = "Asia" if hour < 7 else "Europe" if hour < 13 else "US" if hour < 22 else "Asia"
    btc = float(kraken_last_quote[1]) if kraken_last_quote and now-kraken_last_quote[0] < 60 else None
    prices = [float(p) for t,p in kraken_samples if now-t <= 300]
    volatility = (max(prices)-min(prices))/prices[0] if len(prices)>1 and prices[0]>0 else None
    # Learn only from outcomes already known at prediction time.
    rows = db.execute("""SELECT s.direction,s.kraken,r.result FROM rafa_shadow s
        JOIN kalshi_only_results r ON r.ticker=s.ticker
        WHERE s.session=? AND s.phase=? AND r.observed_at<? AND s.issued<?
        ORDER BY s.issued DESC LIMIT 300""",(session,phase,now,now)).fetchall()
    comparable = [(d,k,y) for d,k,y in rows if k in ("UP","DOWN") and d!=k]
    candidate = direction
    if len(comparable)>=50 and kraken_direction in ("UP","DOWN"):
        wins = sum((k=="UP")== (y=="yes") for d,k,y in comparable)
        if wins/len(comparable)>=0.60:
            candidate=kraken_direction
    db.execute("""INSERT OR IGNORE INTO rafa_shadow VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (ticker,phase,now,session,direction,float(q[2]),float(change),float(q[1]-q[0]),
         float(volume),kraken_direction,btc,volatility,candidate))
    log.info("Rafa shadow recorded %s %s session=%s candidate=%s",ticker,phase,session,candidate)
    rafa_candle_context(db, ticker, phase, now)

def shadow_milestones(db, now):
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_shadow_milestones
        (phase TEXT, batch INTEGER, report TEXT, PRIMARY KEY(phase,batch))""")
    for phase in ("EARLY_5M", "LAST_5M"):
        rows=db.execute("""SELECT s.direction,s.candidate,r.result FROM rafa_shadow s
            JOIN kalshi_only_results r ON r.ticker=s.ticker
            WHERE (s.phase=? OR (s.phase='LATE_5M' AND ?='LAST_5M')) AND r.observed_at<? AND r.observed_at>=s.issued
            AND r.result IN ('yes','no') ORDER BY r.observed_at,s.ticker""",
            (phase,phase,now)).fetchall()
        for batch in range(len(rows)//50):
            if db.execute("SELECT 1 FROM rafa_shadow_milestones WHERE phase=? AND batch=?",
                          (phase,batch)).fetchone():
                continue
            block=rows[batch*50:(batch+1)*50]
            baseline=sum((d=="UP")== (y=="yes") for d,k,y in block)
            candidate=sum((k=="UP")== (y=="yes") for d,k,y in block)
            report={"n":50,"baseline_correct":baseline,"candidate_correct":candidate,
                    "baseline_pct":baseline*2,"candidate_pct":candidate*2,
                    "goal_80":candidate>=40,"goal_90":candidate>=45,
                    "goal_95":candidate>=48,"shadow_only":True}
            db.execute("INSERT INTO rafa_shadow_milestones VALUES (?,?,?)",
                       (phase,batch,json.dumps(report)))
            log.info("Rafa performance milestone %s batch %s: %s",phase,batch+1,report)

def shadow_daily(db, now):
    try:
        shadow_milestones(db, now)
    except Exception:
        log.exception("Rafa performance milestone failed")
    day=time.strftime("%Y-%m-%d",time.gmtime(now))
    if db.execute("SELECT 1 FROM rafa_shadow_daily WHERE day=?",(day,)).fetchone():
        return
    rows=db.execute("""SELECT s.session,s.phase,COUNT(*),
        SUM((s.direction='UP')=(r.result='yes')),
        SUM((s.candidate='UP')=(r.result='yes'))
        FROM rafa_shadow s JOIN kalshi_only_results r ON r.ticker=s.ticker
        WHERE r.observed_at<? GROUP BY s.session,s.phase""",(now,)).fetchall()
    db.execute("INSERT INTO rafa_shadow_daily VALUES (?,?)",(day,json.dumps(rows)))
    log.info("Rafa shadow daily evaluation %s: %s",day,rows)

def rafa_context(db, ticker, phase, now, direction, q, volume, kraken_direction):
    # Historical agreement is descriptive, not a calibrated probability.
    rows = db.execute("""SELECT s.direction,r.result FROM rafa_shadow s
        JOIN kalshi_only_results r ON r.ticker=s.ticker
        WHERE s.phase=? AND s.direction=? AND r.observed_at<?
        ORDER BY s.issued DESC LIMIT 100""",(phase,direction,now)).fetchall()
    n = len(rows)
    rate = sum((d=="UP")== (y=="yes") for d,y in rows)/n if n else None
    confidence = "sin historial suficiente" if n<30 else f"acierto histórico de cierre {rate:.0%} (n={n})"
    prices = [float(p) for t,p in kraken_samples if now-300<=t<=now]
    span = (max(prices)-min(prices))/prices[0]*100 if len(prices)>1 and prices[0]>0 else None
    volatility = f"{span:.3f}%" if span is not None else "N/D"
    return f"📊 {confidence}; rango BTC 5m {volatility}; spread YES {q[1]-q[0]:.3f}; volumen 24h {volume}."

def target_close_bias(now, remaining, start, target, projected, samples):
    """Require >80% directional momentum evidence before coloring the target bias."""
    recent = sorted((t, p) for t, p in samples if now-120 <= t <= now)
    if len(recent) < 4 or remaining <= 0 or start <= 0:
        return None, None
    duration = recent[-1][0] - recent[0][0]
    if duration < 60 or now-recent[-1][0] > 30 or recent[-1][1] != start:
        return None, None
    if any(b[0]-a[0] > 60 for a, b in zip(recent, recent[1:])):
        return None, None
    prices = [p for _, p in recent]
    move = prices[-1] - prices[0]
    if not move:
        return None, None
    changes = [b-a for a, b in zip(prices, prices[1:]) if a != b]
    if len(changes) < 3:
        return None, None
    aligned = sum(c*move > 0 for c in changes)
    evidence = aligned / len(changes)
    if evidence <= 0.80:
        return None, evidence
    noise = max(start*Decimal('0.0001'), (max(prices)-min(prices))/Decimal(2))
    if abs(move) < noise:
        return None, evidence
    short = start + move*Decimal(str(remaining))/Decimal(str(duration))
    blended = (short + projected)/Decimal(2)
    if short <= 0 or blended <= 0:
        return None, evidence
    if move > 0 and min(short, blended) > target+noise:
        return "UP", evidence
    if move < 0 and max(short, blended) < target-noise:
        return "DOWN", evidence
    return None, evidence



def direction_label(direction):
    return {"UP": "🟢 UP ↑", "DOWN": "🔴 DOWN ↓"}.get(direction, direction)


def subscriber_direction_label(direction):
    return "🟢 UP ⬆️" if direction == "UP" else "🔴 DOWN ⬇️"


def subscriber_btc_usd_levels(direction, now, horizon_seconds):
    """Return BTC/USD entry reference, directional target, and horizon projection."""
    current = None
    if kraken_last_quote is not None and now-kraken_last_quote[0] <= 30:
        current = kraken_last_quote[1]

    projection = kraken_close_projection(now, max(1, horizon_seconds))
    if projection is None:
        return current, None, None

    start, raw_projected = projection
    move = abs(raw_projected-start)
    if move <= 0:
        return start, None, None
    projected = start+move if direction == "UP" else start-move
    capped = kraken_nearest_level_projection(
        now, direction, (start, projected))
    target = capped[1] if capped is not None and capped[1] != start else projected
    return start, target, projected


def subscriber_acceptance_line(db, combo=False):
    """Show settled prediction accuracy as percentages, split by direction."""
    def pct(hits, total):
        return f"{hits/total:.0%} ({hits}/{total})" if total else "sin datos"

    if combo:
        stats = {
            "UP": {"hits": 0, "total": 0},
            "DOWN": {"hits": 0, "total": 0},
            "MIXTO": {"hits": 0, "total": 0},
        }
        try:
            rows = db.execute("""SELECT c.btc_direction,c.eth_direction,b.result,e.result
                FROM kalshi_combo_forecasts c
                JOIN kalshi_only_results b ON b.ticker=c.btc_ticker
                JOIN kalshi_only_results e ON e.ticker=c.eth_ticker
                WHERE c.alert_sent=1 AND b.result IN ('yes','no')
                  AND e.result IN ('yes','no')""").fetchall()
            for btc_pred, eth_pred, btc_result, eth_result in rows:
                btc_actual = "UP" if btc_result == "yes" else "DOWN"
                eth_actual = "UP" if eth_result == "yes" else "DOWN"
                bucket = ("UP" if btc_pred == "UP" and eth_pred == "UP" else
                          "DOWN" if btc_pred == "DOWN" and eth_pred == "DOWN" else "MIXTO")
                stats[bucket]["total"] += 1
                if btc_pred == btc_actual and eth_pred == eth_actual:
                    stats[bucket]["hits"] += 1
        except sqlite3.Error:
            log.exception("Could not calculate subscriber combo acceptance")
        return (
            f"Aciertos combo: UP {pct(stats['UP']['hits'], stats['UP']['total'])} · "
            f"DOWN {pct(stats['DOWN']['hits'], stats['DOWN']['total'])} · "
            f"MIXTO {pct(stats['MIXTO']['hits'], stats['MIXTO']['total'])}"
        )

    stats = {
        "UP": {"hits": 0, "total": 0},
        "DOWN": {"hits": 0, "total": 0},
    }
    try:
        rows = db.execute("""SELECT predicted_direction,actual_direction
            FROM kalshi_prediction_feedback
            WHERE status='evaluated' AND source='bot_forecast'
              AND predicted_direction IN ('UP','DOWN')
              AND actual_direction IN ('UP','DOWN')""").fetchall()
        for predicted, actual in rows:
            stats[predicted]["total"] += 1
            if predicted == actual:
                stats[predicted]["hits"] += 1
    except sqlite3.Error:
        log.exception("Could not calculate subscriber prediction acceptance")
    return (
        f"Aciertos: UP {pct(stats['UP']['hits'], stats['UP']['total'])} · "
        f"DOWN {pct(stats['DOWN']['hits'], stats['DOWN']['total'])}"
    )



def forecast_history_line(db, phase, direction):
    """Show comparable settled forecast performance without presenting it as probability."""
    rows = db.execute("""SELECT predicted_direction=actual_direction
        FROM kalshi_prediction_feedback
        WHERE status='evaluated' AND source='bot_forecast'
          AND phase=? AND predicted_direction=?
          AND actual_direction IN ('UP','DOWN')
        ORDER BY evaluated_at DESC LIMIT 100""", (phase, direction)).fetchall()
    count = len(rows)
    if count < 30:
        return f"📊 Confianza: reuniendo datos ({count}/30)"
    correct = sum(bool(row[0]) for row in rows)
    return f"📊 Acierto histórico: {correct / count:.0%} (n={count})"


def closing_confidence(db, ticker, phase, direction, now, remaining, start, projected):
    """Per-forecast confidence estimate from comparable settled projection errors.
    Display only; not a calibrated probability or an additional prediction gate."""
    try:
        if start <= 0 or projected <= 0 or projected == start:
            return None
        rows = db.execute("""SELECT f.ticker, f.start_price, f.actual_price, e.estimated
            FROM kalshi_prediction_feedback f JOIN rafa_close_estimates e ON e.id=f.id
            WHERE f.status='evaluated' AND f.source='bot_forecast'
              AND f.phase=? AND f.predicted_direction=?
              AND f.evaluated_at<? AND f.close_at<=? AND f.ticker<>?
              AND f.bot_version=? AND f.rules_snapshot=?
              AND ABS((f.close_at-f.issued_at)-?)<=120
            ORDER BY f.evaluated_at DESC LIMIT 300""",
            (phase, direction, now, now, ticker, BOT_VERSION,
             "Kraken BTC/USD separate first target and close estimate", remaining)).fetchall()
        move = float((projected-start)/start)
        seen = set()
        successes = total = 0
        for prior_ticker, old_start, actual, estimate in rows:
            if not prior_ticker or prior_ticker in seen:
                continue
            base, observed, expected = dec(old_start), dec(actual), dec(estimate)
            if any(v is None or not v.is_finite() or v <= 0 for v in (base, observed, expected)):
                continue
            error = float((observed-expected)/base)
            if not math.isfinite(error):
                continue
            seen.add(prior_ticker)
            total += 1
            successes += int(move+error > 0 if direction == "UP" else move+error < 0)
        if total < 30:
            return None
        return min(99, int(100*(successes+1)/(total+2)))
    except (sqlite3.Error, ArithmeticError, ValueError, TypeError):
        log.exception("Rafa display confidence unavailable")
        return None


def historical_reversal_forecast(db, direction, now):
    """Estimate likely reversal minute from complete, recently settled Kalshi paths."""
    rows = db.execute("""SELECT ticker,close_time FROM kalshi_15m_outcomes
        WHERE close_time>=? AND close_time<=? AND direction IN ('UP','DOWN')
        ORDER BY close_time DESC LIMIT 80""",
        (int(now-48*3600), int(now))).fetchall()
    matched = reversals = 0
    reversal_minutes = []
    for ticker, raw_close in rows:
        close_at = float(raw_close)
        opened_at = close_at-900
        samples = db.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples
            WHERE ticker=? AND observed_at>=? AND observed_at<=?
            ORDER BY observed_at""",
            (ticker, opened_at, close_at)).fetchall()
        points = [(float(t), dec(value)) for t, value in samples]
        points = [(t, value) for t, value in points if value is not None]
        if (len(points) < 8 or points[0][0] > opened_at+20
                or points[-1][0] < close_at-30):
            continue
        opening = [(i, t, value) for i, (t, value) in enumerate(points)
                   if t <= opened_at+90]
        if len(opening) < 4:
            continue
        initial_change = opening[-1][2]-opening[0][2]
        if abs(initial_change) < Decimal("0.010"):
            continue
        initial_direction = "UP" if initial_change > 0 else "DOWN"
        if initial_direction != direction:
            continue
        matched += 1
        first_after_opening = opening[-1][0]+1
        for index in range(first_after_opening, len(points)-3):
            segment = points[index:index+4]
            changes = [b[1]-a[1] for a, b in zip(segment, segment[1:])]
            net = segment[-1][1]-segment[0][1]
            against = (all(change < 0 for change in changes) if direction == "UP"
                       else all(change > 0 for change in changes))
            if against and abs(net) >= Decimal("0.020"):
                reversals += 1
                reversal_minutes.append(max(
                    1, int((segment[0][0]-opened_at)//60)+1))
                break
    if matched < 10:
        return None, (
            f"Historial de apertura insuficiente para estimar el giro "
            f"(n={matched}; se requieren 10 recorridos comparables).")
    rate = reversals/matched
    if rate < 0.60 or not reversal_minutes:
        return None, (
            f"El historial no muestra un giro consistente en esta dirección "
            f"({reversals}/{matched} contratos comparables).")
    reversal_direction = "DOWN" if direction == "UP" else "UP"
    median_minute = sorted(reversal_minutes)[len(reversal_minutes)//2]
    return "PENDING_"+reversal_direction, (
        f"El patrón histórico estima un posible giro hacia {reversal_direction} "
        f"cerca del minuto {median_minute} "
        f"({rate:.0%}, {reversals}/{matched} recorridos comparables); "
        "es una estimación de apertura, todavía sin confirmación en vivo.")


def kalshi_reversal_status(db, ticker, direction, now, opened_at,
                           predict_opening=False):
    """Detect a live Kalshi reversal using two consecutive quotes."""
    if direction not in ("UP", "DOWN") or opened_at is None:
        return None, "Todavía no hay muestras suficientes para validar un giro."
    if predict_opening:
        forecast, evidence = historical_reversal_forecast(db, direction, now)
        if forecast:
            return forecast, evidence
    rows = db.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples
        WHERE ticker=? AND observed_at>=? AND observed_at<=?
        ORDER BY observed_at DESC LIMIT 2""",
        (ticker, opened_at, now)).fetchall()
    points = [(float(t), dec(mid)) for t, mid in reversed(rows)]
    points = [(t, mid) for t, mid in points if mid is not None]
    if len(points) < 2 or now-points[-1][0] > 15:
        return None, "Se necesitan dos cotizaciones Kalshi recientes para evaluar el giro."
    reversal = "DOWN" if direction == "UP" else "UP"
    sign = Decimal("-1") if direction == "UP" else Decimal("1")
    label = "🟢 UP" if reversal == "UP" else "🔴 DOWN"
    change = points[-1][1]-points[-2][1]
    minute = max(1, int((points[-2][0]-opened_at)//60)+1)
    if change*sign > 0 and abs(change) >= Decimal("0.020"):
        return reversal, (
            f"Giro confirmado hacia {label} en el minuto {minute} "
            f"(2 cotizaciones Kalshi; cambio YES {change:+.3f}).")
    if change*sign > 0 and abs(change) >= Decimal("0.015"):
        return "PENDING_" + reversal, (
            f"Posible giro hacia {label} en el minuto {minute}; "
            f"señal temprana en 2 cotizaciones (cambio YES {change:+.3f}).")
    return None, "Dos cotizaciones recientes no muestran todavía un movimiento contrario suficiente."


def previous_contract_path_context(db, opened_at):
    """Return the official result and full YES path for the immediately previous BTC contract."""
    previous = db.execute("""SELECT ticker,direction,close_time FROM kalshi_15m_outcomes
        WHERE close_time BETWEEN ? AND ? AND direction IN ('UP','DOWN')
        ORDER BY close_time DESC LIMIT 1""",
        (int(opened_at)-5, int(opened_at)+5)).fetchone()
    if not previous:
        return None
    ticker, direction, close_at = previous
    previous_open = float(close_at)-900
    rows = db.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples
        WHERE ticker=? AND observed_at>=? AND observed_at<=?
        ORDER BY observed_at""", (ticker, previous_open, float(close_at))).fetchall()
    points = [(float(t), dec(mid)) for t, mid in rows]
    points = [(t, mid) for t, mid in points if mid is not None]
    if (len(points) < 8 or points[0][0] > previous_open+20
            or points[-1][0] < float(close_at)-30):
        return None
    crossings = sum((a[1] >= Decimal("0.50")) != (b[1] >= Decimal("0.50"))
                    for a, b in zip(points, points[1:]))
    net = points[-1][1]-points[0][1]
    return (
        f"Contrato anterior {ticker}: resultado oficial {direction}; "
        f"recorrido YES {points[0][1]:.3f}→{points[-1][1]:.3f}, "
        f"{len(points)} muestras y {crossings} cruces de 50¢ (cambio neto {net:+.3f})."
    )


def probability_for_side(yes_mid, direction):
    """Map a Kalshi YES midpoint to the contract's UP/DOWN side probability."""
    return yes_mid if direction == "UP" else Decimal("1") - yes_mid


def kalshi_probability_target_signal(db, ticker, opened_at, now, close_at):
    """Estimate a move toward 70% from a 30-second window and 3-point minimum."""
    rows = db.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples
        WHERE ticker=? AND observed_at>=? AND observed_at<=?
        ORDER BY observed_at""",
        (ticker, max(opened_at, now-30), now)).fetchall()
    points = [(float(t), dec(mid)) for t, mid in rows]
    points = [(t, mid) for t, mid in points if mid is not None]
    if len(points) < 2 or now-points[-1][0] > 15:
        return None
    first_time, first_mid = points[0]
    last_time, current_mid = points[-1]
    elapsed = last_time-first_time
    if elapsed < 5 or elapsed <= 0:
        return None

    change = current_mid-first_mid
    if abs(change) < Decimal("0.03"):
        return None
    direction = "UP" if change > 0 else "DOWN"
    current_probability = probability_for_side(current_mid, direction)
    if current_probability >= Decimal("0.70"):
        return None
    target_mid = Decimal("0.70") if direction == "UP" else Decimal("0.30")
    rate_per_second = change/Decimal(str(elapsed))
    seconds_to_target = (target_mid-current_mid)/rate_per_second
    if seconds_to_target <= 0 or seconds_to_target > Decimal(str(max(0, close_at-now))):
        return None

    return {
        "direction": direction,
        "current_probability": current_probability,
        "seconds_to_target": max(1, int(seconds_to_target)),
        "current_yes": current_mid,
    }


def ensure_unconfirmed_reversal_shadow(db):
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_unconfirmed_reversal_shadow_v1
      (ticker TEXT NOT NULL, family TEXT NOT NULL, issued REAL NOT NULL,
       close_at REAL NOT NULL, direction TEXT NOT NULL, previous TEXT NOT NULL,
       current_probability TEXT NOT NULL, eta INTEGER NOT NULL,
       target70 INTEGER, official_result TEXT, covered INTEGER, signature TEXT,
       PRIMARY KEY(ticker,family,issued))""")
    db.execute("""CREATE INDEX IF NOT EXISTS rafa_unconfirmed_reversal_pending_v1
      ON rafa_unconfirmed_reversal_shadow_v1(close_at) WHERE official_result IS NULL""")


def unconfirmed_reversal_signature(db, ticker, at, close_at, direction, probability):
    """Use only quotes available before the alert. Incomplete history stays unknown."""
    points = [(float(t), p) for t,value in db.execute(
        """SELECT observed_at,yes_mid FROM kalshi_only_samples WHERE ticker=?
        AND observed_at BETWEEN ? AND ? ORDER BY observed_at""",(ticker,at-60,at))
        if (p:=dec(value)) is not None and 0<=p<=1]
    if len(points)<4 or at-points[-1][0]>20 or points[-1][0]-points[0][0]<25:
        return None
    side = [p if direction=="UP" else Decimal("1")-p for _,p in points]
    steps = [b-a for a,b in zip(side,side[1:])]
    move = side[-1]-side[0]
    momentum = "strong" if move>=Decimal(".06") else "steady" if move>=Decimal(".02") else "flat_or_against"
    reversal = "choppy" if sum(x<0 for x in steps)>=2 else "clean"
    rem = close_at-at
    phase = "early" if rem>600 else "middle" if rem>300 else "late"
    price = min(9,int(Decimal(str(probability))*10))
    return f"{phase}/{price}/{momentum}/{reversal}"


def store_unconfirmed_reversal(db, ticker, family, now, close_at, direction,
                               previous, current_probability, eta):
    # No notify() call and no insert in the delivered-alert ledger.
    ensure_unconfirmed_reversal_shadow(db)
    signature = unconfirmed_reversal_signature(db,ticker,now,close_at,direction,current_probability)
    n = db.execute("""INSERT OR IGNORE INTO rafa_unconfirmed_reversal_shadow_v1
      (ticker,family,issued,close_at,direction,previous,current_probability,eta,signature)
      VALUES (?,?,?,?,?,?,?,?,?)""",
      (ticker, family, now, close_at, direction, previous, str(current_probability), eta,signature)).rowcount
    if n:
        log.info("RAFA_GIRO_SHADOW hold %s %s %s->%s at=%.3f signature=%s",
                 family,ticker,previous,direction,now,signature or "unknown")


def audit_unconfirmed_reversals(db, now):
    ensure_unconfirmed_reversal_shadow(db)
    known = db.execute("""SELECT s.ticker,s.family,s.issued,s.close_at,s.direction,r.result,s.signature
      FROM rafa_unconfirmed_reversal_shadow_v1 s
      JOIN kalshi_only_results r ON r.ticker=s.ticker
      WHERE s.close_at<=? AND s.official_result IS NULL AND r.result IN ('yes','no')
      ORDER BY s.close_at LIMIT 100""",(now,)).fetchall()
    for ticker,family,issued,close_at,direction,result,signature in known:
        points = [(float(t),p) for t,value in db.execute(
            """SELECT observed_at,yes_mid FROM kalshi_only_samples
            WHERE ticker=? AND observed_at>=? AND observed_at<=? ORDER BY observed_at""",
            (ticker,issued,close_at))
            if (p:=dec(value)) is not None and 0<=p<=1]
        boundary = Decimal("0.70") if direction=="UP" else Decimal("0.30")
        hit = any(p>=boundary if direction=="UP" else p<=boundary for _,p in points)
        times = [issued]+[t for t,_ in points]+[close_at]
        covered = len(points)>=2 and max(b-a for a,b in zip(times,times[1:]))<=90
        reached = 1 if hit else 0 if covered else None
        actual = "UP" if result=="yes" else "DOWN"
        db.execute("""UPDATE rafa_unconfirmed_reversal_shadow_v1 SET target70=?,
          official_result=?,covered=? WHERE ticker=? AND family=? AND issued=?""",
          (reached,result,int(covered),ticker,family,issued))
        log.info("RAFA_GIRO_SHADOW result %s %s %s at=%.3f target70=%s official=%s hit=%d signature=%s",
                 family,ticker,direction,issued,"unknown" if reached is None else reached,
                 actual,int(actual==direction),signature or "unknown")


_unconfirmed_baseline_logged = False


def log_unconfirmed_reversal_reference(db):
    global _unconfirmed_baseline_logged
    if _unconfirmed_baseline_logged:
        return
    ensure_kalshi_reversal_alert_events(db)
    for label, table, clause, target in (
        ("BTC_GIRO_70", "kalshi_reversal_alert_events", "a.event LIKE 'target_70_%'", "a.target_reached"),
        ("GIRO_FUERTE", "kalshi_extreme_reversal_alerts", "1=1", "NULL")
    ):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
            continue
        rows = db.execute(f"""SELECT CASE WHEN a.ticker LIKE 'KXETH15M-%' THEN 'ETH' ELSE 'BTC' END,
            MIN(a.sent_at),MAX(a.sent_at),COUNT(*),COUNT({target}),
            SUM(CASE WHEN {target}=1 THEN 1 ELSE 0 END),
            SUM(CASE WHEN r.result IN ('yes','no') THEN 1 ELSE 0 END),
            SUM(CASE WHEN (r.result='yes' AND a.direction='UP')
                   OR (r.result='no' AND a.direction='DOWN') THEN 1 ELSE 0 END)
            FROM {table} a LEFT JOIN kalshi_only_results r ON r.ticker=a.ticker
            WHERE {clause} GROUP BY 1""").fetchall()
        for asset,first,last,n,target_n,target_hits,official_n,official_hits in rows:
            log.info("RAFA_GIRO_SHADOW reference %s %s first=%.0f last=%.0f n=%d target70=%d/%d official=%d/%d",
                     label,asset,first,last,n,target_hits,target_n,official_hits,official_n)
    _unconfirmed_baseline_logged = True


def monitor_extreme_reversal(db, market, now, opened_at, close_at, yes_mid):
    """Privately alert when a 90%+ BTC/ETH favorite starts a strong projected reversal."""
    if not EXTREME_REVERSAL_ALERTS_ENABLED or opened_at is None or close_at is None:
        return
    ticker = market.get("ticker", "")
    if not (ticker.startswith(SERIES + "-") or ticker.startswith(ETH_SERIES + "-")):
        return
    asset = "ETH" if ticker.startswith(ETH_SERIES + "-") else "BTC"
    phase = "EXTREME_REVERSAL"
    alert_key = (ticker, phase)
    if alert_key in alerted_phases:
        return
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_extreme_reversal_alerts
        (ticker TEXT PRIMARY KEY, direction TEXT NOT NULL, sent_at REAL NOT NULL,
         start_probability TEXT NOT NULL, current_probability TEXT NOT NULL,
         projected_seconds INTEGER NOT NULL)""")
    if db.execute("SELECT 1 FROM kalshi_extreme_reversal_alerts WHERE ticker=?",
                  (ticker,)).fetchone():
        alerted_phases.add(alert_key)
        return

    ensure_unconfirmed_reversal_shadow(db)
    if db.execute("""SELECT 1 FROM rafa_unconfirmed_reversal_shadow_v1
            WHERE ticker=? AND family='GIRO_FUERTE' LIMIT 1""",(ticker,)).fetchone():
        alerted_phases.add(alert_key)
        return

    rows = db.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples
        WHERE ticker=? AND observed_at>=? AND observed_at<=?
        ORDER BY observed_at""",
        (ticker, max(opened_at, now-EXTREME_REVERSAL_LOOKBACK_SECONDS), now)).fetchall()
    points = [(float(t), dec(value)) for t, value in rows if dec(value) is not None]
    if not points or now-points[-1][0] > 15:
        return

    def extreme_side(value):
        if value >= EXTREME_REVERSAL_START_PROBABILITY:
            return "UP"
        if value <= Decimal("1")-EXTREME_REVERSAL_START_PROBABILITY:
            return "DOWN"
        return None

    entries = [
        (index, side) for index, (_, value) in enumerate(points)
        if (side := extreme_side(value)) is not None
        and (index == 0 or extreme_side(points[index-1][1]) != side)
    ]
    if not entries:
        return
    start_index, original = entries[-1]
    points = points[start_index:]
    if (len(points) < EXTREME_REVERSAL_MIN_SAMPLES
            or points[-1][0]-points[0][0] < 15):
        return

    start_yes, current_yes = points[0][1], yes_mid
    opposite = "DOWN" if original == "UP" else "UP"
    start_favorite = probability_for_side(start_yes, original)
    current_favorite = probability_for_side(current_yes, original)
    if (start_favorite < EXTREME_REVERSAL_START_PROBABILITY
            or current_favorite < EXTREME_REVERSAL_MIN_CURRENT_FAVORITE):
        return

    recent = points[-5:]
    adverse_steps = sum(
        (b < a if original == "UP" else b > a)
        for (_, a), (_, b) in zip(recent, recent[1:]))
    pullback = start_favorite-current_favorite
    if (adverse_steps < EXTREME_REVERSAL_MIN_AGAINST_STEPS
            or pullback < EXTREME_REVERSAL_MIN_RETRACE):
        return

    elapsed = points[-1][0]-points[0][0]
    quote_rate = (current_yes-start_yes)/Decimal(str(elapsed))
    target_yes = Decimal("0.10") if opposite == "DOWN" else Decimal("0.90")
    if quote_rate == 0:
        return
    seconds_to_opposite_90 = (target_yes-current_yes)/quote_rate
    remaining = close_at-now
    if seconds_to_opposite_90 <= 0 or seconds_to_opposite_90 > remaining:
        return

    eta = max(1, int(seconds_to_opposite_90))
    store_unconfirmed_reversal(db, ticker, "GIRO_FUERTE", now, close_at,
                               opposite, original, probability_for_side(current_yes, opposite), eta)
    alerted_phases.add(alert_key)


def ensure_kalshi_reversal_alert_events(db):
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_reversal_alert_events
        (ticker TEXT NOT NULL, event TEXT NOT NULL, direction TEXT NOT NULL,
         phase TEXT NOT NULL, sent_at REAL NOT NULL, close_at REAL,
         target_reached INTEGER, evaluated_at REAL,
         PRIMARY KEY(ticker,event,direction))""")
    columns = {row[1] for row in db.execute(
        "PRAGMA table_info(kalshi_reversal_alert_events)")}
    for column, declaration in (("close_at", "REAL"),
                                ("target_reached", "INTEGER"),
                                ("evaluated_at", "REAL")):
        if column not in columns:
            db.execute(
                f"ALTER TABLE kalshi_reversal_alert_events ADD COLUMN {column} {declaration}")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_reversal_alert_state
        (ticker TEXT PRIMARY KEY, last_direction TEXT NOT NULL, sent_at REAL NOT NULL)""")


def kalshi_target_accuracy(db):
    total, wins = db.execute("""SELECT COUNT(*),COALESCE(SUM(target_reached),0)
        FROM kalshi_reversal_alert_events
        WHERE event LIKE 'target_70%' AND target_reached IS NOT NULL""").fetchone()
    return wins, total-wins, total



def ensure_kalshi_reversal_confirmation_trial(db):
    """Persist an owner-only parallel confirmation test without changing live alerts."""
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_reversal_confirmation_trial_state (
        ticker TEXT PRIMARY KEY, candidate_direction TEXT, candidate_since REAL,
        last_seen REAL, sample_count INTEGER NOT NULL DEFAULT 0,
        alerts_sent INTEGER NOT NULL DEFAULT 0, last_alerted_direction TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_reversal_confirmation_trial_events (
        ticker TEXT NOT NULL, direction TEXT NOT NULL, sent_at REAL NOT NULL,
        close_at REAL NOT NULL, yes_mid REAL NOT NULL, candle_open REAL,
        candle_close REAL, actual_direction TEXT, target_reached INTEGER,
        correct INTEGER, evaluated_at REAL,
        PRIMARY KEY(ticker,direction)
    )""")


def monitor_kalshi_reversal_confirmation_trial(db, market, now, opened_at, close_at, signal):
    """Test an extra 30s/three-read/closed-candle gate privately alongside the existing alert."""
    ensure_kalshi_reversal_confirmation_trial(db)
    ticker=market.get("ticker","")
    if not ticker or opened_at is None or close_at is None:
        return
    row=db.execute("""SELECT candidate_direction,candidate_since,last_seen,sample_count,
        alerts_sent,last_alerted_direction FROM kalshi_reversal_confirmation_trial_state
        WHERE ticker=?""",(ticker,)).fetchone()
    if signal is None:
        if row and row[2] is not None and now-float(row[2])>12:
            db.execute("""UPDATE kalshi_reversal_confirmation_trial_state
                SET candidate_direction=NULL,candidate_since=NULL,sample_count=0 WHERE ticker=?""",(ticker,))
        return
    direction=signal["direction"]
    if row is None or row[0]!=direction or row[2] is None or now-float(row[2])>12:
        candidate_since=now; sample_count=1
        alerts_sent=int(row[4]) if row else 0
        last_alerted=row[5] if row else None
        db.execute("""INSERT INTO kalshi_reversal_confirmation_trial_state
            (ticker,candidate_direction,candidate_since,last_seen,sample_count,alerts_sent,last_alerted_direction)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(ticker) DO UPDATE SET candidate_direction=excluded.candidate_direction,
            candidate_since=excluded.candidate_since,last_seen=excluded.last_seen,
            sample_count=excluded.sample_count""",
            (ticker,direction,candidate_since,now,sample_count,alerts_sent,last_alerted))
        return
    candidate_since=float(row[1]) if row[1] is not None else now
    sample_count=int(row[3])+(1 if now-float(row[2])>=4 else 0)
    db.execute("""UPDATE kalshi_reversal_confirmation_trial_state
        SET last_seen=?,sample_count=? WHERE ticker=?""",(now,sample_count,ticker))
    alerts_sent=int(row[4]); last_alerted=row[5]
    if sample_count<3 or now-candidate_since<30 or alerts_sent>=2 or last_alerted==direction:
        return
    # Use the latest fully closed BTC 1m candle inside this contract.
    btc_bars,_eth_bars=_combo_pattern_candles(now)
    if btc_bars is None:
        return
    bars=[bar for bar in btc_bars if opened_at<=bar["time"] and bar["time"]+60<=now
          and bar["time"]>=now-180]
    if not bars:
        return
    candle=bars[-1]
    candle_range=max(candle["high"]-candle["low"],Decimal("0.00000001"))
    body_ratio=abs(candle["close"]-candle["open"])/candle_range
    candle_direction=("UP" if candle["close"]>candle["open"] else
                      "DOWN" if candle["close"]<candle["open"] else None)
    if candle_direction!=direction or body_ratio<Decimal("0.30"):
        return
    current_yes=signal["current_yes"]
    current_down=Decimal("1")-current_yes
    current_side=signal["current_probability"]
    eta=int(signal["seconds_to_target"])
    eta_label=f"{eta//60:02d}:{eta%60:02d}"
    title="GIRO CONFIRMADO" if alerts_sent else "MOVIMIENTO CONFIRMADO"
    message=(
        f"🧪 BTC 15M · PRUEBA DE CONFIRMACIÓN · {title} HACIA 70% {direction}\n"
        f"🧾 Contrato: {ticker}\n"
        f"⏳ Proyección sostenida {int(now-candidate_since)} s · {sample_count} lecturas\n"
        f"🕯️ Vela BTC 1m cerrada: {direction} · cuerpo {body_ratio:.0%} del rango\n"
        f"📊 Kalshi ahora: UP {current_yes:.0%} · DOWN {current_down:.0%}\n"
        f"🎯 {direction}: {current_side:.0%} → posible 70% · ETA {eta_label}\n"
        "Esta es una prueba paralela privada; las alertas actuales siguen funcionando."
    )
    if not notify(message,db=db,broadcast=False):
        return
    db.execute("""INSERT OR IGNORE INTO kalshi_reversal_confirmation_trial_events
        (ticker,direction,sent_at,close_at,yes_mid,candle_open,candle_close)
        VALUES (?,?,?,?,?,?,?)""",
        (ticker,direction,now,close_at,float(current_yes),float(candle["open"]),float(candle["close"])))
    db.execute("""UPDATE kalshi_reversal_confirmation_trial_state
        SET alerts_sent=alerts_sent+1,last_alerted_direction=? WHERE ticker=?""",(direction,ticker))
    log.info("Separate reversal confirmation trial sent: %s %s after %d reads/%ds",
             ticker,direction,sample_count,int(now-candidate_since))

def monitor_kalshi_reversal(db, market, now, opened_at, close_at):
    """Send one early target notice per direction when Kalshi trends toward 70%."""
    ticker = market.get("ticker", "")
    if not ticker or opened_at is None or close_at is None:
        return
    signal = kalshi_probability_target_signal(
        db, ticker, opened_at, now, close_at)
    monitor_kalshi_reversal_confirmation_trial(
        db, market, now, opened_at, close_at, signal)
    if signal is None:
        return

    direction = signal["direction"]
    ensure_kalshi_reversal_alert_events(db)
    state = db.execute("""SELECT last_direction FROM kalshi_reversal_alert_state
        WHERE ticker=?""", (ticker,)).fetchone()
    if state is None:
        previous = db.execute("""SELECT direction FROM kalshi_reversal_alert_events
            WHERE ticker=? AND event LIKE 'target_70%'
            ORDER BY sent_at DESC LIMIT 1""", (ticker,)).fetchone()
        if previous:
            db.execute("""INSERT OR IGNORE INTO kalshi_reversal_alert_state
                (ticker,last_direction,sent_at) VALUES (?,?,?)""",
                (ticker, previous[0], now))
            state = (previous[0],)
    last_direction = state[0] if state else None
    # Suppress repeats only while the same direction remains active. A later
    # opposite-side signal re-arms the original direction for another alert.
    if last_direction == direction:
        return
    is_reversal = last_direction is not None
    if is_reversal:
        store_unconfirmed_reversal(db, ticker, "BTC_GIRO_70", now, close_at,
                                   direction, last_direction,
                                   signal["current_probability"], signal["seconds_to_target"])
        db.execute("""INSERT INTO kalshi_reversal_alert_state(ticker,last_direction,sent_at)
            VALUES(?,?,?) ON CONFLICT(ticker) DO UPDATE SET
            last_direction=excluded.last_direction,sent_at=excluded.sent_at""",
            (ticker,direction,now))
        return

    current_yes = signal["current_yes"]
    current_down = Decimal("1")-current_yes
    current_side = signal["current_probability"]
    eta = signal["seconds_to_target"]
    eta_label = f"{eta//60:02d}:{eta%60:02d}"
    wins, losses, total = kalshi_target_accuracy(db)
    accuracy_line = (
        f"📊 Acumulado: {wins} acertados · {losses} fallados de {total} "
        f"({wins/total:.0%} de señales que llegaron al 70%)."
        if total else
        "📊 Acumulado: 0 acertados · 0 fallados de 0 (sin señales evaluadas)."
    )
    alert_title = "POSIBLE GIRO HACIA 70%" if is_reversal else "POSIBLE MOVIMIENTO HACIA 70%"
    reversal_line = (
        f"🔄 Cambio detectado: {last_direction} → {direction}.\n"
        if is_reversal else ""
    )
    message = (
        f"🔔 BTC 15M · {alert_title} {direction}\n"
        f"🧾 Contrato: {ticker}\n"
        f"{reversal_line}"
        f"📊 Kalshi ahora: UP {current_yes:.0%} · DOWN {current_down:.0%}\n"
        f"🎯 {direction}: {current_side:.0%} → posible 70%\n"
        f"⏱ Tiempo estimado por la tendencia: {eta_label}\n"
        f"{accuracy_line}\n"
        "Aviso anticipado; la proyección puede cambiar."
    )
    btc_entry, btc_target, btc_projected = subscriber_btc_usd_levels(
        direction, now, eta)
    subscriber_message = (
        f"{subscriber_direction_label(direction)} · ALERTA HACIA 70%\n"
        f"🟢 COMPRAR/ENTRAR en {direction} cuando BTC/USD esté cerca de "
        f"{'USD '+format(btc_entry, ',.2f') if btc_entry is not None else 'no disponible; espera una cotización fiable'}\n"
        f"🔴 VENDER/salida aproximada cuando BTC/USD llegue a "
        f"{'USD '+format(btc_target, ',.2f') if btc_target is not None else 'no disponible en esta alerta'}\n"
        f"⏱ Tiempo estimado hacia el 70%: {eta_label}\n"
        f"{subscriber_acceptance_line(db)}\n"

    )
    if notify(message, db=db, broadcast=True, subscriber_msg=subscriber_message):
        event_count = db.execute("""SELECT COUNT(*) FROM kalshi_reversal_alert_events
            WHERE ticker=? AND event LIKE 'target_70%'""", (ticker,)).fetchone()[0]
        event = "target_70" if event_count == 0 else f"target_70_{event_count+1}"
        db.execute("""INSERT INTO kalshi_reversal_alert_events
            (ticker,event,direction,phase,sent_at,close_at)
            VALUES (?,?,?,?,?,?)""",
            (ticker, event, direction, "LIVE_15M", now, close_at))
        db.execute("""INSERT INTO kalshi_reversal_alert_state
            (ticker,last_direction,sent_at) VALUES (?,?,?)
            ON CONFLICT(ticker) DO UPDATE SET
                last_direction=excluded.last_direction,
                sent_at=excluded.sent_at""",
            (ticker, direction, now))
        log.info("Kalshi probability target alert sent: %s %s toward 70%%",
                 ticker, direction)

def forecast_display(ticker, phase_label, direction, confidence, start, target, projected,
                     bias_direction, bias_evidence, cycle_text):
    """Format a BTC alert; Kraken is a numeric reference, never a direction input."""
    if bias_direction == "UP":
        bias_text = f"🔄 Giro confirmado: 🟢 UP · {bias_evidence}"
    elif bias_direction == "DOWN":
        bias_text = f"🔄 Giro confirmado: 🔴 DOWN · {bias_evidence}"
    elif bias_direction == "PENDING_UP":
        bias_text = f"🔄 Posible giro: 🟡 hacia 🟢 UP · {bias_evidence}"
    elif bias_direction == "PENDING_DOWN":
        bias_text = f"🔄 Posible giro: 🟡 hacia 🔴 DOWN · {bias_evidence}"
    else:
        bias_text = f"🔄 Posible giro: 🟡 no confirmado · {bias_evidence}"
    if start is not None and target is not None and projected is not None:
        price_text = (
            f"🌐 Referencia numérica Kraken BTC/USD: USD {start:,.2f}\n"
            f"🎯 Primer objetivo: USD {target:,.2f}\n"
            f"📍 Cierre estimado por momentum: USD {projected:,.2f}\n"
        )
    else:
        price_text = (
            f"🌐 Referencia numérica Kraken BTC/USD: "
            f"{'USD '+format(start, ',.2f') if start is not None else 'no disponible'}\n"
            "🎯 Proyección numérica: no disponible en esta apertura.\n"
        )
    message = (
        f"{direction_label(direction)} · {phase_label}\n"
        f"🧾 {ticker}\n"
        f"{price_text}"
        f"{bias_text}\n"
        f"{cycle_text}\n"
        "La dirección usa Kalshi y el resultado/recorrido del contrato anterior.\n"
        "Proyección experimental, no garantía."
    )
    return message, None

def send_early_wait_notice(db, m, now):
    """Tell subscribers after the opening review window if direction is not confirmed."""
    ticker = m.get("ticker", "")
    opened = ts(m.get("open_time"))
    if not ticker or opened is None or not (OPENING_REVIEW_SECONDS <= now-opened <= 300):
        return
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_wait_notices
        (ticker TEXT, phase TEXT, sent_at REAL, PRIMARY KEY(ticker,phase))""")
    if db.execute("""SELECT 1 FROM kalshi_only_alerts
                     WHERE ticker=? AND phase='EARLY_5M' LIMIT 1""",
                  (ticker,)).fetchone():
        return
    if db.execute("""SELECT 1 FROM kalshi_wait_notices
                     WHERE ticker=? AND phase='EARLY_5M' LIMIT 1""",
                  (ticker,)).fetchone():
        return
    message = (
        "🟡 BTC · PRIMEROS 5 MIN\n"
        f"🧾 {ticker}\n"
        "⏳ Sin confirmación todavía.\n"
        f"Ya revisé los primeros {OPENING_REVIEW_SECONDS} segundos junto con los cierres oficiales anteriores. "
        "Aún no hay confirmación suficiente de UP o DOWN; sigo evaluando y enviaré la señal si coincide la evidencia dentro de esta ventana."
    )
    if notify(message, db=db, broadcast=True):
        db.execute("INSERT OR IGNORE INTO kalshi_wait_notices (ticker,phase,sent_at) VALUES (?,?,?)",
                   (ticker, "EARLY_5M", now))
        log.info("Early forecast waiting notice sent: %s", ticker)


def learned_signal(db, market, now):
    """Send one BTC forecast from prior model results and collected history."""
    ticker = market.get("ticker", "")
    if not ticker or not ticker.startswith(SERIES + "-"):
        return
    if db.execute("SELECT 1 FROM kalshi_only_alerts WHERE ticker=? LIMIT 1",
                  (ticker,)).fetchone():
        return
    q = quote(market)
    if q is None:
        return
    bid, ask, mid = q
    close_at = ts(market.get("close_time"))
    if close_at is None or close_at <= now:
        return
    direction, features, basis, quote_change, cycle_summary = learned_direction(
        db, market, "BTC", now, "EARLY_5M")
    if direction not in ("UP", "DOWN"):
        return
    entry = ask if direction == "UP" else Decimal(1)-bid
    remaining = max(0, int((close_at-now)/60))
    message = (
        "🚨 KALSHI BTC 15 MIN · APRENDIZAJE\n\n"
        f"📊 SEÑAL: {direction_label(direction)}\n"
        f"💰 Entrada indicativa: USD {entry:.2f}\n"
        f"📈 Base: {basis}\n"
        f"📊 Kalshi YES actual: {mid:.0%} · cambio recopilado: {quote_change:+.4f}\n"
        f"⏱ Tiempo restante: {remaining} min\n"
        f"🎯 Contrato: {ticker}\n"
        "El aprendizaje usa resultados oficiales e historial; no garantiza el cierre."
    )
    if not notify(message, db=db, broadcast=True,
                   subscriber_msg=subscriber_signal_message(db, direction)):
        return
    db.execute("""INSERT OR IGNORE INTO kalshi_only_alerts
        (ticker,phase,sent_at,direction,bot_version,rules_snapshot)
        VALUES (?,?,?,?,?,?)""",
        (ticker, "LEARNED", now, direction, BOT_VERSION, RULES_SNAPSHOT))
    db.execute("""INSERT OR IGNORE INTO kalshi_prediction_feedback
        (id,ticker,phase,predicted_direction,issued_at,close_at,status,source,
         bot_version,rules_snapshot,model_features)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (f"kalshi-learned:{ticker}", ticker, "LEARNED", direction, now, close_at,
         "pending", "bot_forecast", BOT_VERSION, RULES_SNAPSHOT,
         json.dumps(features, separators=(",", ":")) if features is not None else None))
    try:
        shadow_record(db, ticker, "EARLY_5M", now, direction, q,
                      Decimal(str(quote_change)), dec(market.get("volume_24h_fp")) or Decimal(0),
                      None)
    except Exception:
        log.exception("Learning shadow record failed")
    log.info("Learned BTC15M alert sent: %s %s; source=%s",
             ticker, direction, basis)


def independent_btc_alerts(db, market, now):
    """Send standalone, per-contract BTC early-entry and false-impulse alerts."""
    ticker = market.get("ticker", "")
    if not ticker or not ticker.startswith(SERIES + "-"):
        return
    opened_at, close_at = ts(market.get("open_time")), ts(market.get("close_time"))
    if opened_at is None or close_at is None or not (opened_at <= now < close_at):
        return
    q = quote(market)
    if q is None:
        return
    current_mid = q[2]
    points = db.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples
        WHERE ticker=? AND observed_at>=? ORDER BY observed_at""",
        (ticker, now-65)).fetchall()
    path = [(float(t), dec(value)) for t, value in points if dec(value) is not None]
    if len(path) < 6:
        return
    current_mid = path[-1][1]

    def record_alert(phase, direction, title, message, features):
        if db.execute("SELECT 1 FROM kalshi_only_alerts WHERE ticker=? AND phase=?",
                      (ticker, phase)).fetchone():
            return
        if not notify(message, db=db, broadcast=True,
                       subscriber_msg=subscriber_signal_message(db, direction)):
            return
        db.execute("""INSERT OR IGNORE INTO kalshi_only_alerts
            (ticker,phase,sent_at,direction,bot_version,rules_snapshot)
            VALUES (?,?,?,?,?,?)""",
            (ticker, phase, now, direction, BOT_VERSION, RULES_SNAPSHOT))
        db.execute("""INSERT OR IGNORE INTO kalshi_prediction_feedback
            (id,ticker,phase,predicted_direction,issued_at,close_at,start_price,
             status,source,bot_version,rules_snapshot,model_features)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f"kalshi-cycle:{ticker}:{phase}", ticker, phase, direction, now,
             close_at, str(kraken_last_quote[1]) if kraken_last_quote else None,
             "pending", "bot_forecast", BOT_VERSION, RULES_SNAPSHOT,
             json.dumps(features, separators=(",", ":"))))
        log.info("Independent BTC %s alert sent: %s %s", phase, ticker, direction)

    base = next(((t, value) for t, value in reversed(path) if t <= now-30), None)
    recent = [(t, value) for t, value in path if t >= now-15]
    quote_direction = None
    change = recent_change = Decimal("0")
    trend_confirmed = False
    if base and 20 <= now-base[0] <= 40 and len(recent) >= 3:
        change = current_mid-base[1]
        recent_change = current_mid-recent[0][1]
        quote_direction = "UP" if change > 0 else "DOWN" if change < 0 else None
        if quote_direction:
            last_points = path[-5:]
            steps = [b[1]-a[1] for a, b in zip(last_points, last_points[1:])]
            aligned_steps = sum(step > Decimal("0.0005") if quote_direction == "UP"
                                else step < Decimal("-0.0005") for step in steps)
            trend_confirmed = (len(steps) >= 2
                               and aligned_steps >= max(2, len(steps)-1))

    spot_direction = None
    spot_change_30s = spot_change_15s = Decimal("0")
    spot_pre_move = False
    if kraken_last_quote and now-kraken_last_quote[0] <= 15:
        spot_base_30 = next(((t, price) for t, price in reversed(kraken_samples)
                             if t <= now-30), None)
        spot_base_15 = next(((t, price) for t, price in reversed(kraken_samples)
                             if t <= now-15), None)
        if (spot_base_30 and 20 <= now-spot_base_30[0] <= 40
                and spot_base_15 and 5 <= now-spot_base_15[0] <= 25):
            spot_change_30s = (kraken_last_quote[1]-spot_base_30[1])/spot_base_30[1]
            spot_change_15s = (kraken_last_quote[1]-spot_base_15[1])/spot_base_15[1]
            if (spot_change_30s > 0 and spot_change_15s > 0):
                spot_direction = "UP"
                spot_pre_move = (spot_change_30s >= EARLY_ENTRY_MIN_SPOT_30S
                                 and spot_change_15s >= EARLY_ENTRY_MIN_SPOT_15S)
            elif spot_change_30s < 0 and spot_change_15s < 0:
                spot_direction = "DOWN"
                spot_pre_move = (spot_change_30s <= -EARLY_ENTRY_MIN_SPOT_30S
                                 and spot_change_15s <= -EARLY_ENTRY_MIN_SPOT_15S)

    candidates = []
    if quote_direction and trend_confirmed:
        side_probability = (current_mid if quote_direction == "UP"
                            else Decimal("1")-current_mid)
        if (abs(change) >= EARLY_ENTRY_MIN_MOVE
                and abs(recent_change) >= EARLY_ENTRY_MIN_RECENT_MOVE
                and ((quote_direction == "UP" and recent_change > 0)
                     or (quote_direction == "DOWN" and recent_change < 0))
                and side_probability <= EARLY_ENTRY_MAX_SIDE_PROBABILITY):
            candidates.append((quote_direction, side_probability, "Kalshi"))

    if spot_direction and spot_pre_move:
        side_probability = (current_mid if spot_direction == "UP"
                            else Decimal("1")-current_mid)
        quote_not_strongly_opposed = (
            recent_change >= Decimal("-0.005") if spot_direction == "UP"
            else recent_change <= Decimal("0.005"))
        if (Decimal("0.35") <= side_probability <= EARLY_ENTRY_MAX_SIDE_PROBABILITY
                and quote_not_strongly_opposed):
            candidates.append((spot_direction, side_probability, "Kraken"))

    if candidates:
        direction, side_probability, trigger_source = candidates[-1]
        odds = f"UP {current_mid:.0%} · DOWN {1-current_mid:.0%}"
        entry_price = (kraken_last_quote[1] if kraken_last_quote
                       and now-kraken_last_quote[0] <= 15 else None)
        price_line = (f"₿ BTC/USD Kraken: USD {entry_price:,.2f}\n"
                      if entry_price is not None else "")
        source_line = (
            f"📡 Disparador temprano: {trigger_source}; "
            f"Kraken 30 s {spot_change_30s:+.2%} · 15 s {spot_change_15s:+.2%}\n"
            if trigger_source == "Kraken" else
            f"📈 Cambio YES: 30 s {change:+.1%} · 15 s {recent_change:+.1%}\n"
        )
        supporting_sources = {source for candidate_direction, _, source in candidates
                              if candidate_direction == direction}
        quality_score = 100 if {"Kalshi", "Kraken"} <= supporting_sources else 50
        rating_label = "FUERTE" if quality_score == 100 else "TEMPRANA"
        message = (
            "🚨 BTC 15M · POSIBLE ENTRADA ANTES DEL IMPULSO\n"
            f"🧾 Contrato: {ticker}\n"
            f"🧭 Posible dirección temprana: {direction_label(direction)}\n"
            f"🎯 Calificación de señal: {quality_score}% · {rating_label} "
            f"(no es probabilidad de acierto)\n"
            f"📊 Kalshi ahora: {odds} (la probabilidad del lado señalado aún es {side_probability:.0%})\n"
            f"{source_line}"
            f"{price_line}"
            "Aviso anticipado basado en aceleración observable; puede fallar o revertirse."
        )
        record_alert("EARLY_ENTRY", direction, "Entrada anticipada", message, {
            "trigger_source": trigger_source, "yes_change_30s": str(change),
            "yes_change_15s": str(recent_change),
            "spot_change_30s": str(spot_change_30s),
            "spot_change_15s": str(spot_change_15s),
            "yes_mid": str(current_mid),
            "quality_score": quality_score,
        })

    # A false impulse requires a meaningful move followed by a sustained retracement.
    impulse_points = path[:-1]
    if len(impulse_points) < 6:
        return
    recent_steps = [b[1]-a[1] for a, b in zip(path[-5:], path[-4:])]
    for impulse_direction in ("UP", "DOWN"):
        if impulse_direction == "UP":
            extreme_time, extreme = max(impulse_points, key=lambda item: item[1])
            origin = impulse_points[0][1]
            impulse = extreme-origin
            retrace = extreme-current_mid
            reversing = [step < Decimal("-0.0005") for step in recent_steps]
        else:
            extreme_time, extreme = min(impulse_points, key=lambda item: item[1])
            origin = impulse_points[0][1]
            impulse = origin-extreme
            retrace = current_mid-extreme
            reversing = [step > Decimal("0.0005") for step in recent_steps]
        if (now-extreme_time < 5 or now-extreme_time > 45
                or impulse < FALSE_IMPULSE_MIN_MOVE
                or retrace < FALSE_IMPULSE_MIN_RETRACE
                or sum(reversing) < 2):
            continue
        reversal_direction = "DOWN" if impulse_direction == "UP" else "UP"
        message = (
            "⚠️ BTC 15M · FALSO IMPULSO\n"
            f"🧾 Contrato: {ticker}\n"
            f"📈 El impulso {direction_label(impulse_direction)} perdió fuerza: "
            f"Kalshi YES retrocedió {retrace:.1%} desde el extremo.\n"
            f"📊 Kalshi ahora: UP {current_mid:.0%} · DOWN {1-current_mid:.0%}\n"
            f"🔄 Posible giro hacia {direction_label(reversal_direction)}.\n"
            "La pérdida de fuerza puede ser temporal; no confirma el cierre."
        )
        record_alert("FALSE_IMPULSE", reversal_direction, "Falso impulso", message, {
            "impulse_direction": impulse_direction, "impulse_size": str(impulse),
            "retrace": str(retrace), "yes_mid": str(current_mid),
        })
        break

def opening_impulse_signal(db, market, now):
    """Paused legacy pullback alert; retained so its prior records and code remain available."""
    if not OPENING_IMPULSE_ENABLED:
        return
    """Wait for BTC's first opening impulse, then estimate the opposite pullback."""
    ticker = market.get("ticker", "")
    if not ticker or not ticker.startswith(SERIES + "-"):
        return
    if db.execute(
            "SELECT 1 FROM kalshi_only_alerts WHERE ticker=? AND phase='OPEN_IMPULSE'",
            (ticker,)).fetchone():
        return
    opened_at = ts(market.get("open_time"))
    close_at = ts(market.get("close_time"))
    if opened_at is None or close_at is None or not (opened_at <= now < close_at):
        return
    if now-opened_at < 20:
        return
    if kraken_last_quote is None or now-kraken_last_quote[0] > 15:
        return
    opening = db.execute("""SELECT kraken_usd,yes_mid,observed_at
        FROM kalshi_opening_journal WHERE ticker=? ORDER BY observed_at LIMIT 1""",
        (ticker,)).fetchone()
    if opening and opening[0]:
        open_price = dec(opening[0])
        open_mid = dec(opening[1])
        observed_open = float(opening[2])
    else:
        opening_samples = [(t, p) for t, p in kraken_samples if opened_at <= t <= now]
        if not opening_samples:
            return
        observed_open, open_price = opening_samples[0]
        first_quote = db.execute("""SELECT yes_mid,observed_at FROM kalshi_only_samples
            WHERE ticker=? AND observed_at>=? ORDER BY observed_at LIMIT 1""",
            (ticker, opened_at)).fetchone()
        open_mid = dec(first_quote[0]) if first_quote else None
    if open_price is None or open_price <= 0 or now-observed_open < 15:
        return
    current_price = kraken_last_quote[1]
    btc_move = current_price-open_price
    if abs(btc_move) < open_price*Decimal("0.0001"):
        return
    q = quote(market)
    if q is None:
        return
    current_mid = q[2]
    if open_mid is not None and abs(current_mid-open_mid) < Decimal("0.005"):
        return
    impulse = "UP" if btc_move > 0 else "DOWN"
    if open_mid is not None and ((current_mid > open_mid) != (impulse == "UP")):
        return
    reversal = "DOWN" if impulse == "UP" else "UP"

    # Use the previous contract's full YES path when available. A restart can
    # leave that path incomplete, so opening alerts must fall back instead of
    # waiting forever for data that can no longer be collected.
    reference_available = False
    previous_ticker = None
    previous_direction = None
    reversal_points = []
    retrace = Decimal("0.25")
    eta_seconds = 60
    previous = db.execute("""SELECT ticker,close_time FROM kalshi_15m_outcomes
        WHERE close_time BETWEEN ? AND ? AND direction IN ('UP','DOWN')
        ORDER BY close_time DESC LIMIT 1""",
        (int(opened_at)-5, int(opened_at)+5)).fetchone()
    if previous:
        previous_ticker, previous_close = previous
        previous_open = float(previous_close)-900
        rows = db.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples
            WHERE ticker=? AND observed_at>=? AND observed_at<=? ORDER BY observed_at""",
            (previous_ticker, previous_open, float(previous_close))).fetchall()
        path = [(float(t), dec(value)) for t, value in rows]
        path = [(t, value) for t, value in path if value is not None]
        path_complete = (
            len(path) >= 8
            and path[0][0] <= previous_open+20
            and path[-1][0] >= previous_close-30
        )
        if path_complete:
            opening_path = [(t, value) for t, value in path if t <= previous_open+90]
            if len(opening_path) >= 3:
                initial_change = opening_path[-1][1]-opening_path[0][1]
                if abs(initial_change) >= Decimal("0.010"):
                    previous_direction = "UP" if initial_change > 0 else "DOWN"
                    if previous_direction == "UP":
                        extreme_index = max(range(len(opening_path)), key=lambda i: opening_path[i][1])
                        extreme_time, extreme = opening_path[extreme_index]
                        tail = [value for t, value in path if t >= extreme_time]
                        reversal_points = [(t, value) for t, value in path
                                           if t >= extreme_time and value <= extreme-Decimal("0.010")]
                        retrace = max(Decimal("0.25"), min(Decimal("1.0"),
                                        (extreme-min(tail))/abs(initial_change)))
                    else:
                        extreme_index = min(range(len(opening_path)), key=lambda i: opening_path[i][1])
                        extreme_time, extreme = opening_path[extreme_index]
                        tail = [value for t, value in path if t >= extreme_time]
                        reversal_points = [(t, value) for t, value in path
                                           if t >= extreme_time and value >= extreme+Decimal("0.010")]
                        retrace = max(Decimal("0.25"), min(Decimal("1.0"),
                                        (max(tail)-extreme)/abs(initial_change)))
                    elapsed = max(0, int(now-opened_at))
                    eta_seconds = (max(20, min(300, int(reversal_points[0][0]-previous_open-elapsed)))
                                   if reversal_points else 60)
                    reference_available = True
    if not reference_available:
        log.info("Opening impulse uses conservative fallback; previous YES path is incomplete: %s", ticker)
    elapsed = max(0, int(now-opened_at))
    target = (current_price-abs(btc_move)*retrace if reversal == "DOWN"
              else current_price+abs(btc_move)*retrace)
    if target <= 0:
        return
    eta_label = f"{eta_seconds//60:02d}:{eta_seconds%60:02d}"
    impulse_label = direction_label(impulse)
    reversal_label = direction_label(reversal)
    if reference_available:
        confidence_note = ("tiempo basado en el primer retroceso observado en el contrato anterior"
                           if reversal_points else "tiempo orientativo; no hubo retroceso equivalente en el anterior")
        reference_text = (f"recorrido completo de {previous_ticker}; impulso previo "
                          f"{previous_direction}, retroceso estimado {retrace:.0%}")
    else:
        confidence_note = "tiempo orientativo; historial anterior incompleto"
        reference_text = ("respaldo conservador: retroceso estimado del 25% del impulso actual; "
                          "sin trayectoria completa anterior")
    message = (
        "🚨 BTC 15M · PRIMER IMPULSO DE APERTURA\n"
        f"🧾 Contrato: {ticker}\n"
        f"📈 Primer movimiento observado: {impulse_label} desde USD {open_price:,.2f} "
        f"hasta USD {current_price:,.2f}\n"
        f"🎯 Posible entrada hacia: {reversal_label} cerca de USD {current_price:,.2f}\n"
        f"📍 Objetivo estimado: USD {target:,.2f}\n"
        f"⏱ Tiempo estimado: {eta_label} ({confidence_note})\n"
        f"📚 Referencia: {reference_text}.\n"
        f"⏳ Minuto actual del contrato: {elapsed//60:02d}:{elapsed%60:02d}\n"
        "Proyección experimental; espera confirmación del precio antes de operar."
    )
    if notify(message, db=db, broadcast=True,
               subscriber_msg=subscriber_signal_message(
                   db, reversal, entry_price=current_price, target_price=target,
                   seconds_remaining=close_at-now, phase_label="PRIMER IMPULSO",
                   target_eta_seconds=eta_seconds)):
        db.execute("""INSERT OR IGNORE INTO kalshi_only_alerts
            (ticker,phase,sent_at,direction,bot_version,rules_snapshot)
            VALUES (?,?,?,?,?,?)""",
            (ticker, "OPEN_IMPULSE", now, reversal, BOT_VERSION, RULES_SNAPSHOT))
        db.execute("""INSERT OR IGNORE INTO kalshi_prediction_feedback
            (id,ticker,phase,predicted_direction,issued_at,close_at,start_price,
             target_price,status,source,bot_version,rules_snapshot)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f"kalshi-cycle:{ticker}:OPEN_IMPULSE", ticker, "OPEN_IMPULSE",
             reversal, now, close_at, str(current_price), str(target), "pending",
             "bot_forecast", BOT_VERSION, RULES_SNAPSHOT))
        log.info("Opening impulse forecast sent: %s %s -> %s",
                 ticker, impulse, reversal)


def recent_kalshi_trade_flow(ticker, now):
    """Summarize aggressive UP and DOWN purchases in the last minute."""
    payload = get_json("/markets/trades", {
        "ticker": ticker, "min_ts": int(now-60), "limit": 1000
    })
    if not payload:
        return {"up_buys": Decimal(0), "down_buys": Decimal(0), "trades": 0}
    up_buys = down_buys = Decimal(0)
    trade_count = 0
    for trade in payload.get("trades", []):
        outcome = str(trade.get("taker_outcome_side") or trade.get("side") or "").lower()
        book_side = str(trade.get("taker_book_side") or "").lower()
        action = str(trade.get("action") or "").lower()
        if book_side == "bid":
            action = "buy"
        elif book_side == "ask":
            action = "sell"
        count = dec(trade.get("count_fp", trade.get("count", 0)))
        if outcome not in ("yes", "no") or count is None or count <= 0:
            continue
        if action == "buy":
            if outcome == "yes":
                up_buys += count
            else:
                down_buys += count
            trade_count += 1
    return {"up_buys": up_buys, "down_buys": down_buys, "trades": trade_count}


def mid_contract_analysis_accuracy(db, direction):
    """Return the official settlement hit rate for previous minute-five signals."""
    rows = db.execute("""SELECT predicted_direction=actual_direction
        FROM kalshi_prediction_feedback
        WHERE status='evaluated' AND source='bot_forecast'
          AND phase='MID_5M' AND predicted_direction=?
          AND actual_direction IN ('UP','DOWN')
        ORDER BY evaluated_at DESC LIMIT 100""", (direction,)).fetchall()
    count = len(rows)
    return (sum(bool(row[0]) for row in rows)/count if count else None, count)


def maybe_send_owner_operation(db, market, now, direction, score, mid, bid, ask,
                                accuracy, accuracy_count, crossings, above_share,
                                one_minute_change):
    """Send one owner-only entry setup, gated by phase accuracy and price edge."""
    ticker = market.get("ticker", "")
    if not ticker or db.execute(
            "SELECT 1 FROM owner_operation_recommendations WHERE ticker=?",
            (ticker,)).fetchone():
        return
    if accuracy is None or accuracy_count < OWNER_OPERATION_MIN_SAMPLES:
        return
    if accuracy < OWNER_OPERATION_MIN_ACCURACY or abs(score) < OWNER_OPERATION_MIN_SCORE:
        return

    entry_price = ask if direction == "UP" else Decimal(1)-bid
    max_entry_price = Decimal(str(accuracy))-OWNER_OPERATION_MIN_EDGE
    side_probability = mid if direction == "UP" else Decimal(1)-mid
    path_aligned = (above_share >= 0.65 if direction == "UP"
                    else above_share <= 0.35)
    minute_aligned = (one_minute_change > 0 if direction == "UP"
                      else one_minute_change < 0)
    market_favorite_aligned = (mid >= Decimal("0.50") if direction == "UP"
                               else mid <= Decimal("0.50"))
    if (not path_aligned or not minute_aligned or not market_favorite_aligned
            or side_probability < Decimal("0.55")
            or crossings > OWNER_OPERATION_MAX_CROSSINGS
            or entry_price > max_entry_price):
        return

    close_at = ts(market.get("close_time"))
    remaining = max(0, int((close_at-now)/60)) if close_at else 0
    side = "YES" if direction == "UP" else "NO"
    message = (
        f"📥 BTC 15M · OPERACIÓN PROPUESTA: ENTRAR {direction} ({side})\n"
        f"🧾 Contrato: {ticker}\n"
        f"💵 Precio actual: USD {entry_price:.2f} por contrato · "
        f"tope de compra: USD {max_entry_price:.2f}\n"
        f"📊 Historial de señales al minuto 5 para {direction}: "
        f"{accuracy:.0%} ({accuracy_count} señales resueltas).\n"
        f"🧭 Razones: puntuación {score:+.2f}; Kalshi favorece {direction} "
        f"({side_probability:.0%}); trayectoria sostenida en "
        f"{above_share:.0%} de las cotizaciones; último minuto alineado.\n"
        f"⏱ Tiempo restante: {remaining} min.\n"
        "Margen mínimo usado: 10 puntos frente al precio, antes de comisiones. "
        "Si supera el tope, no entrar. Aviso manual: el bot no coloca órdenes."
    )
    if not notify(message, db=db):
        return
    db.execute("""INSERT OR IGNORE INTO owner_operation_recommendations
        (ticker,issued_at,direction,entry_price,max_entry_price,
         historical_accuracy,sample_count)
        VALUES (?,?,?,?,?,?,?)""",
        (ticker, now, direction, str(entry_price), str(max_entry_price),
         accuracy, accuracy_count))
    log.info("Owner-only operation recommendation sent: %s %s at %s; score=%.3f n=%d",
             ticker, direction, entry_price, score, accuracy_count)


def _mid5m_audit_init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_mid5m_reasons_v1 (
        ticker TEXT PRIMARY KEY, observed_at REAL NOT NULL, close_at REAL NOT NULL,
        version TEXT NOT NULL, direction TEXT NOT NULL, channel TEXT NOT NULL,
        favorite TEXT, snapshot TEXT NOT NULL,
        official TEXT, assessment TEXT, assessed_at REAL
    )""")


def _mid5m_save_reason(db, ticker, now, close_at, direction, channel, snapshot):
    # Use only information present at prediction time; never revise it after settlement.
    try:
        _mid5m_audit_init(db)
        mid = snapshot["kalshi"]["mid"]
        favorite = "UP" if mid > .5 else "DOWN" if mid < .5 else None
        changed = db.execute("""INSERT OR IGNORE INTO rafa_mid5m_reasons_v1
            (ticker,observed_at,close_at,version,direction,channel,favorite,snapshot)
            VALUES (?,?,?,?,?,?,?,?)""",
            (ticker, now, close_at, BOT_VERSION, direction, channel, favorite,
             json.dumps(snapshot, ensure_ascii=False, allow_nan=False, separators=(",", ":")))).rowcount
        if changed:
            log.info("RAFA_MID5M_REASON_SAVED ticker=%s channel=%s direction=%s favorite=%s",
                     ticker, channel, direction, favorite or "TIE")
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        log.exception("RAFA_MID5M_REASON save failed; alerts unchanged")


def _mid5m_assess_reason(direction, favorite, official, snapshot):
    terms = snapshot["terms"]
    sign = 1 if direction == "UP" else -1
    support = sorted((name for name in terms if terms[name]*sign > 0),
                     key=lambda name: abs(terms[name]), reverse=True)
    against = sorted((name for name in terms if terms[name]*sign < 0),
                     key=lambda name: abs(terms[name]), reverse=True)
    return {"hit": direction == official,
            "favorite_hit": favorite == official if favorite else None,
            "aligned_favorite": direction == favorite if favorite else None,
            "support": support[:3], "against": against[:3],
            "wrong_side_drivers": support[:3] if direction != official else [],
            "note": "Contribuciones previas, no causas demostradas"}


def _mid5m_settle_reasons(db, now):
    _mid5m_audit_init(db)
    results = db.execute("""SELECT a.ticker,a.direction,a.favorite,a.snapshot,a.channel,
                                    lower(r.result),a.observed_at
          FROM rafa_mid5m_reasons_v1 a JOIN kalshi_only_results r ON r.ticker=a.ticker
          WHERE a.official IS NULL AND a.close_at<=? AND lower(r.result) IN ('yes','no')
          ORDER BY a.observed_at LIMIT 64""", (now,)).fetchall()
    report = []
    for ticker, direction, favorite, payload, channel, result, observed in results:
        official = "UP" if result == "yes" else "DOWN"
        snapshot = json.loads(payload)
        assessment = _mid5m_assess_reason(direction, favorite, official, snapshot)
        db.execute("""UPDATE rafa_mid5m_reasons_v1 SET official=?, assessment=?, assessed_at=?
                     WHERE ticker=? AND official IS NULL""",
                   (official, json.dumps(assessment, ensure_ascii=False, separators=(",", ":")), now, ticker))
        report.append(dict(ticker=ticker, observed_at=observed, channel=channel,
                           direction=direction, favorite=favorite, official=official,
                           **assessment, snapshot=snapshot))
    return report


def _mid5m_review_reasons(now):
    # The market is resolved by the existing official-settlement pipeline, no extra requests.
    try:
        with db_open() as db:
            report = _mid5m_settle_reasons(db, now)
        for row in report:
            log.info("RAFA_MID5M_REASON_SETTLED %s",
                     json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        log.exception("RAFA_MID5M_REASON review failed; alerts unchanged")


def mid_contract_analysis_signal(db, market, now):
    """Send one owner-only closing-direction analysis after five minutes."""
    ticker = market.get("ticker", "")
    if not ticker or not ticker.startswith(SERIES + "-"):
        return
    opened_at, close_at = ts(market.get("open_time")), ts(market.get("close_time"))
    if (opened_at is None or close_at is None or close_at <= now
            or abs((close_at-opened_at)-900) > 60 or now-opened_at < 300):
        return
    db.execute("""CREATE TABLE IF NOT EXISTS mid5m_experiment_predictions
        (ticker TEXT PRIMARY KEY, issued_at REAL NOT NULL,
         baseline_direction TEXT NOT NULL, trial_direction TEXT NOT NULL,
         actual_direction TEXT, evaluated_at REAL)""")
    phase = "MID_5M"
    alert_key = (ticker, phase)
    if alert_key in alerted_phases:
        return
    if db.execute("SELECT 1 FROM kalshi_only_alerts WHERE ticker=? AND phase=? LIMIT 1",
                  (ticker, phase)).fetchone():
        alerted_phases.add(alert_key)
        return
    q = quote(market)
    if q is None:
        return
    bid, ask, mid = q
    points = db.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples
        WHERE ticker=? AND observed_at>=? AND observed_at<=?
        ORDER BY observed_at""", (ticker, opened_at, now)).fetchall()
    path = [(float(t), dec(value)) for t, value in points if dec(value) is not None]
    if len(path) < 12:
        log.info("Minute-five analysis waiting for Kalshi samples: %s", ticker)
        return

    open_mid = path[0][1]
    prior = next(((t, value) for t, value in reversed(path) if t <= now-60), None)
    one_minute_change = mid-prior[1] if prior and now-prior[0] <= 35 else Decimal(0)
    since_open_change = mid-open_mid
    above_share = sum(value >= Decimal("0.50") for _, value in path)/len(path)
    crossings = sum((a >= Decimal("0.50")) != (b >= Decimal("0.50"))
                    for (_, a), (_, b) in zip(path, path[1:]))

    closed = db.execute("""SELECT ticker,direction,close_time FROM kalshi_15m_outcomes
        WHERE close_time<? AND direction IN ('UP','DOWN')
        ORDER BY close_time DESC LIMIT 20""", (int(opened_at),)).fetchall()
    closed_up = sum(direction == "UP" for _, direction, _ in closed)
    closed_down = len(closed)-closed_up
    history_score = ((closed_up-closed_down)/len(closed)) if closed else 0.0

    trade_flow = recent_kalshi_trade_flow(ticker, now)
    bought_total = trade_flow["up_buys"]+trade_flow["down_buys"]
    flow_score = (float((trade_flow["up_buys"]-trade_flow["down_buys"])/bought_total)
                  if bought_total else 0.0)

    candles = rafa_candle_context(db, ticker, phase, now) or {}
    candle_votes = []
    for interval, scale in (("1", 0.001), ("5", 0.0025), ("15", 0.006)):
        item = candles.get(interval) or {}
        movement = item.get("return")
        if movement is not None:
            candle_votes.append(max(-1.0, min(1.0, float(movement)/scale)))
    candle_score = sum(candle_votes)/len(candle_votes) if candle_votes else 0.0

    learned = learned_direction(db, market, "BTC", now, phase)
    learned_direction_value = learned[0] if learned else None
    learned_score = (1.0 if learned_direction_value == "UP" else
                     -1.0 if learned_direction_value == "DOWN" else 0.0)
    market_score = max(-1.0, min(1.0, float((mid-Decimal("0.50"))/Decimal("0.15"))))
    path_score = max(-1.0, min(1.0, float(since_open_change/Decimal("0.05"))))
    short_score = max(-1.0, min(1.0, float(one_minute_change/Decimal("0.025"))))
    baseline_score = (0.28*market_score + 0.18*path_score + 0.14*short_score
                      + 0.16*flow_score + 0.12*history_score
                      + 0.08*candle_score + 0.04*learned_score)
    baseline_direction = ("UP" if baseline_score > 0 else "DOWN"
                          if baseline_score < 0 else
                          learned_direction_value or
                          ("UP" if mid >= Decimal("0.50") else "DOWN"))
    # Keep the previous stable score as the live closing direction.
    # Evaluate the stricter filter separately as a shadow trial.
    score = baseline_score
    direction = baseline_direction

    trial_score = (0.34*market_score + 0.18*path_score + 0.16*short_score
                   + 0.14*flow_score + 0.05*history_score
                   + 0.11*candle_score + 0.02*learned_score)
    trial_direction = ("UP" if trial_score > 0 else "DOWN" if trial_score < 0 else
                       learned_direction_value or
                       ("UP" if mid >= Decimal("0.50") else "DOWN"))
    five_minute_return = (candles.get("5") or {}).get("return")
    five_minute_return = float(five_minute_return) if five_minute_return is not None else 0.0
    market_disagrees = ((mid >= Decimal("0.55") and trial_direction == "DOWN") or
                        (mid <= Decimal("0.45") and trial_direction == "UP"))
    short_candle_disagrees = (
        abs(five_minute_return) >= 0.0015 and
        ((five_minute_return > 0 and trial_direction == "DOWN") or
         (five_minute_return < 0 and trial_direction == "UP")))
    weak_projection = abs(trial_score) < 0.25
    if market_disagrees or short_candle_disagrees or weak_projection:
        trial_direction = "WAIT"

    accuracy, accuracy_count = mid_contract_analysis_accuracy(db, direction)
    confirmation = ""
    if direction != "WAIT" and accuracy is not None and accuracy_count >= 30 and accuracy > 0.80:
        confirmation = f"✅ CONFIRMADO {direction_label(direction)} 100%\n"
    if accuracy is None or accuracy_count < 30:
        accuracy_text = f"📊 Acierto histórico de esta fase: reuniendo muestra ({accuracy_count}/30)."
    else:
        accuracy_text = (f"📊 Historial MID_5M para "
                         f"{accuracy_direction if direction == 'WAIT' else direction}: "
                         f"{accuracy:.0%} (n={accuracy_count})" +
                         ("; referencia, no proyección." if direction == "WAIT" else "."))

    candle_parts = []
    for interval in ("1", "5", "15"):
        item = candles.get(interval) or {}
        movement = item.get("return")
        if movement is not None:
            candle_parts.append(f"{interval}m {float(movement):+.2%}")
    candle_text = " · ".join(candle_parts) if candle_parts else "velas cerradas no disponibles"
    if trade_flow["trades"]:
        buying_text = (f"Compras ejecutadas (60s): UP {trade_flow['up_buys']:,.2f} "
                       f"· DOWN {trade_flow['down_buys']:,.2f} contratos "
                       f"(n={trade_flow['trades']}).")
    else:
        buying_text = "Compras ejecutadas (60s): sin datos de operaciones clasificables."
    closed_text = (f"Últimos {len(closed)} cierres oficiales: UP {closed_up} · DOWN {closed_down}."
                   if closed else "Cierres oficiales recientes: todavía no hay datos.")
    projection_text = ("⚠️ SEÑALES EN CONFLICTO · ESPERAR"
                       if direction == "WAIT" else direction_label(direction))
    message = (
        f"🧭 BTC 15M · ANÁLISIS DESPUÉS DE 5 MIN\n"
        f"🧾 Contrato: {ticker}\n"
        f"🔮 Proyección al cierre: {projection_text}\n"
        f"{confirmation}"
        f"📊 Kalshi ahora: UP {mid:.0%} · DOWN {1-mid:.0%}; "
        f"cambio desde inicio {since_open_change:+.1%}; último minuto {one_minute_change:+.1%}.\n"
        f"📈 Trayectoria del contrato: YES sobre 50¢ en {above_share:.0%} de muestras; "
        f"{crossings} cruces de 50¢.\n"
        f"📚 {closed_text}\n"
        f"🛒 {buying_text}\n"
        f"📉 Kraken, velas cerradas: {candle_text}.\n"
        f"{accuracy_text}\n"
        "Análisis estimado con mercado actual, operaciones recientes, velas y resultados oficiales previos."
    )
    remaining_seconds = max(0, int(close_at-now))
    remaining_label = f"{remaining_seconds//60:02d}:{remaining_seconds%60:02d}"
    if direction == "WAIT":
        subscriber_message = (
            "⚠️ SEÑALES EN CONFLICTO · ESPERAR\n"
            "No hay una dirección confirmada para este contrato.\n"
            f"⏱ Tiempo hasta el cierre: {remaining_label}\n"
            f"{subscriber_acceptance_line(db)}")
    else:
        ending = "ARRIBA" if direction == "UP" else "ABAJO"
        btc_entry, btc_target, btc_projected = subscriber_btc_usd_levels(
            direction, now, remaining_seconds)
        subscriber_message = (
            f"TERMINARÁ {ending} {subscriber_direction_label(direction)}\n"
            f"🟢 COMPRAR/ENTRAR en {direction} cuando BTC/USD esté cerca de "
            f"{'USD '+format(btc_entry, ',.2f') if btc_entry is not None else 'no disponible; espera una cotización fiable'}\n"
            f"🔴 VENDER/salida aproximada cuando BTC/USD llegue a "
            f"{'USD '+format(btc_target, ',.2f') if btc_target is not None else 'no disponible en esta alerta'}\n"
            f"📍 Proyección BTC/USD al horizonte: "
            f"{'USD '+format(btc_projected, ',.2f') if btc_projected is not None else 'no disponible'}\n"
            f"⏱ Tiempo hasta el cierre: {remaining_label}\n"
            f"{subscriber_acceptance_line(db)}\n"
            "Niveles BTC/USD aproximados; confirma el precio actual antes de entrar."
        )
    reason_snapshot = None
    if direction in ("UP", "DOWN"):
        try:
            def _finite_reason(x):
                try:
                    v = float(x)
                    return v if math.isfinite(v) else None
                except (ValueError, TypeError, OverflowError):
                    return None
            reason_snapshot = {
                "phase": "MID_5M", "open_at": opened_at, "seconds_from_open": round(now-opened_at, 2),
                "kalshi": {"bid": float(bid), "ask": float(ask), "mid": float(mid),
                           "since_open": float(since_open_change), "last_minute": float(one_minute_change),
                           "last_minute_available": bool(prior and now-prior[0] <= 35),
                           "above_share": above_share, "crossings": crossings, "samples": len(path)},
                "flow": {"up": _finite_reason(trade_flow["up_buys"]),
                         "down": _finite_reason(trade_flow["down_buys"]), "n": trade_flow["trades"]},
                "kraken": {interval: {key: _finite_reason(value.get(key)) for key in
                            ("return", "last_body", "range", "volume", "closed_at")}
                           for interval, value in candles.items()
                           if interval in ("1", "5", "15") and isinstance(value, dict)},
                "history": {"up": closed_up, "down": closed_down,
                            "hit_rate": _finite_reason(accuracy), "n": accuracy_count},
                "terms": {"market": .28*market_score, "early_move": .18*path_score,
                          "last_minute": .14*short_score, "buying_flow": .16*flow_score,
                          "previous_settlements": .12*history_score, "kraken": .08*candle_score,
                          "learned_pattern": .04*learned_score},
                "score": score, "trial": trial_direction
            }
        except (ValueError, TypeError, AttributeError, OverflowError, KeyError):
            log.exception("RAFA_MID5M_REASON snapshot unavailable; alerts unchanged")
    pattern_sig = None
    if direction in ("UP", "DOWN"):
        pattern_sig = _tg_mid_key(direction, market_score, path_score, short_score,
            flow_score, history_score, candle_score, learned_score, close_at-now)
        win_signature=json.dumps([BOT_VERSION,pattern_sig],separators=(",",":"))
        if _tg_win_seen(db,"MID_5M",ticker):
            return
        losing=_tg_mid_repeated_loss(db,ticker,pattern_sig,now)
        verdict=_tg_mid_winner(db,ticker,pattern_sig,win_signature,now)
        if losing or not verdict[0]:
            if losing:
                verdict=(False,verdict[1],verdict[2],"pérdidas repetidas en alertas propias")
            if _tg_win_hold(db,"MID_5M",ticker,win_signature,now,close_at,ticker,direction,result=verdict):
                alerted_phases.add(alert_key)
                if reason_snapshot is not None:
                    reason_snapshot.update(pattern=pattern_sig, gate=dict(
                        allowed=False, wins=verdict[1], n=verdict[2], reason=verdict[3]))
                    _mid5m_save_reason(db, ticker, now, close_at, direction, "shadow", reason_snapshot)
            return
    if not notify(message, db=db, broadcast=True, subscriber_msg=subscriber_message):
        return
    if pattern_sig:
        if reason_snapshot is not None:
            reason_snapshot.update(pattern=pattern_sig, gate=dict(
                allowed=True, wins=verdict[1], n=verdict[2], reason=verdict[3]))
            _mid5m_save_reason(db, ticker, now, close_at, direction, "sent", reason_snapshot)
        try:
            _tg_mid_guard_init(db)
            db.execute("INSERT OR IGNORE INTO rafa_mid_signal_patterns_v1 VALUES (?,?,?,?,?)",
                       (ticker,pattern_sig,BOT_VERSION,now,direction))
        except sqlite3.Error:
            log.exception("RAFA_LOSS_GUARD BTC pattern recording failed")
    alerted_phases.add(alert_key)
    db.execute("""INSERT OR IGNORE INTO kalshi_only_alerts
        (ticker,phase,sent_at,direction,bot_version,rules_snapshot)
        VALUES (?,?,?,?,?,?)""",
        (ticker, phase, now, direction, BOT_VERSION, RULES_SNAPSHOT))
    db.execute("""INSERT OR IGNORE INTO mid5m_experiment_predictions
        (ticker,issued_at,baseline_direction,trial_direction)
        VALUES (?,?,?,?)""", (ticker, now, baseline_direction, trial_direction))
    if direction != "WAIT":
        training_features = learned[1] if learned and learned[1] is not None else None
        db.execute("""INSERT OR IGNORE INTO kalshi_prediction_feedback
            (id,ticker,phase,predicted_direction,issued_at,close_at,start_price,
             target_price,status,source,bot_version,rules_snapshot,model_features)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f"kalshi-cycle:{ticker}:{phase}", ticker, phase, direction, now,
             close_at, None, None, "pending", "bot_forecast", BOT_VERSION,
             RULES_SNAPSHOT,
             json.dumps(training_features, separators=(",", ":"))
             if training_features is not None else None))
    log.info("Minute-five BTC trial: %s live=%s baseline=%s trial=%s "
             "trial_score=%.3f market_disagrees=%s short_5m_disagrees=%s",
             ticker, direction, baseline_direction, trial_direction, trial_score,
             market_disagrees, short_candle_disagrees)
    if direction != "WAIT":
        maybe_send_owner_operation(
            db, market, now, direction, score, mid, bid, ask, accuracy,
            accuracy_count, crossings, above_share, one_minute_change)


def signal(db, m, now, phase, kraken_direction=None):
    """Issue opening or final-five-minute BTC forecasts; Kalshi sets direction."""
    ticker = m["ticker"]
    alert_key = (ticker, phase)
    if alert_key in alerted_phases:
        return
    if db.execute("SELECT 1 FROM kalshi_only_alerts WHERE ticker=? AND phase=? LIMIT 1",
                  (ticker, phase)).fetchone():
        alerted_phases.add(alert_key)
        return
    q = quote(m)
    if q is None:
        return
    _, _, mid = q
    volume = dec(m.get("volume_24h_fp"))
    if volume is None:
        volume = dec(m.get("volume_24h"))
    volume = volume or Decimal(0)
    close_at = ts(m.get("close_time"))
    opened_at = ts(m.get("open_time"))
    if close_at is None or opened_at is None or close_at <= now:
        return
    remaining = close_at-now
    elapsed = now-opened_at
    if phase == "EARLY_5M":
        if not (OPENING_REVIEW_SECONDS <= elapsed <= 300):
            return
    elif phase == "LAST_5M":
        if not (0 < remaining <= 250):
            return
    else:
        return
    forecast = learned_direction(db, m, "BTC", now, phase)
    if forecast is None:
        return
    direction, _, history_basis, quote_change, cycle_summary = forecast
    if phase == "EARLY_5M":
        # Direction comes from the previous official Kalshi result and its full YES path.
        # Kraken contributes numeric BTC/USD projection only; it cannot set direction.
        projection = kraken_close_projection(now, remaining)
        phase_label = "APERTURA · CONTRATO ANTERIOR COMPLETO"
        if projection is None:
            start = (kraken_last_quote[1] if kraken_last_quote
                     and now-kraken_last_quote[0] <= 30 else None)
            projected = first_target = None
            log.info("Opening direction remains eligible without Kraken numeric projection: %s",
                     ticker)
        else:
            start, raw_projected = projection
            move = abs(raw_projected-start)
            if move <= 0:
                projected = first_target = None
            else:
                projected = start + move if direction == "UP" else start-move
                first_projection = kraken_nearest_level_projection(
                    now, direction, (start, projected))
                if first_projection is None or first_projection[1] == start:
                    first_projection = (start, projected)
                first_target = first_projection[1]
    else:
        projection = kraken_close_projection(now, remaining)
        if projection is None:
            log.info("Skipping %s final-five forecast: BTC price reference unavailable",
                     ticker)
            return
        start, raw_projected = projection
        move = abs(raw_projected-start)
        if move <= 0:
            return
        projected = start + move if direction == "UP" else start-move
        phase_label = "ÚLTIMOS 5 MIN"
        first_projection = kraken_nearest_level_projection(now, direction, (start, projected))
        if first_projection is None or first_projection[1] == start:
            first_projection = (start, projected)
        first_target = first_projection[1]
    btc_streak, streak_text, _, _ = prepare_btc_opening_context(db, now)
    if phase == "EARLY_5M":
        # Reuse the previous contract's full Kalshi YES path for model feedback.
        kalshi_change = quote_change
    else:
        prior_quote = db.execute("""SELECT yes_mid FROM kalshi_only_samples
            WHERE ticker=? AND observed_at<=? ORDER BY observed_at DESC LIMIT 1""",
            (ticker, now-60)).fetchone()
        prior_mid = dec(prior_quote[0]) if prior_quote else None
        kalshi_change = float(mid-prior_mid) if prior_mid is not None else 0.0
    model_features = make_model_features(phase, mid, kalshi_change,
                                         remaining, btc_streak)
    cycle_text = f"{streak_text}\n{cycle_summary}\nBase: {history_basis}"
    # Reversals are detected only from fresh Kalshi YES samples, never from Kraken.
    bias, bias_evidence = kalshi_reversal_status(
        db, ticker, direction, now, opened_at,
        predict_opening=(phase == "EARLY_5M"))
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_close_estimates
        (id TEXT PRIMARY KEY, estimated TEXT, absolute_error TEXT)""")
    confidence = (closing_confidence(
        db, ticker, phase, direction, now, remaining, start, projected)
        if start is not None and projected is not None else None)
    message, photo = forecast_display(
        ticker, phase_label, direction, confidence, start, first_target,
        projected, bias, bias_evidence, cycle_text)
    if phase == "LAST_5M" and confidence is not None and confidence > 80:
        confirmation = f"✅ CONFIRMADO {direction_label(direction)} 100%"
        header = f"{direction_label(direction)} · {phase_label}"
        message = message.replace(header, f"{header}\n{confirmation}", 1)
    if notify(message, db=db, broadcast=True, photo=photo,
               subscriber_msg=subscriber_signal_message(
                   db, direction, entry_price=start, target_price=first_target,
                   projected_price=projected, seconds_remaining=remaining,
                   phase_label=phase_label)):
        alerted_phases.add(alert_key)
        db.execute("""INSERT OR IGNORE INTO kalshi_only_alerts
            (ticker,phase,sent_at,direction,bot_version,rules_snapshot)
            VALUES (?,?,?,?,?,?)""",
            (ticker, phase, now, direction, BOT_VERSION, RULES_SNAPSHOT))
        db.execute("""INSERT OR IGNORE INTO kalshi_prediction_feedback
            (id,ticker,phase,predicted_direction,issued_at,close_at,start_price,
             target_price,status,source,bot_version,rules_snapshot,model_features)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f"kalshi-cycle:{ticker}:{phase}",ticker,phase,direction,now,close_at,
             str(start) if start is not None else None,
             str(first_target) if first_target is not None else None,
             "pending","bot_forecast",BOT_VERSION,RULES_SNAPSHOT,
             json.dumps(model_features, separators=(",", ":"))
             if model_features is not None else None))
        db.execute("INSERT OR IGNORE INTO rafa_close_estimates (id,estimated) VALUES (?,?)",
                   (f"kalshi-cycle:{ticker}:{phase}",
                    str(projected) if projected is not None else None))
        try:
            shadow_record(db, ticker, phase, now, direction, q, Decimal(str(kalshi_change)),
                          volume, None)
        except Exception:
            log.exception("Rafa shadow recording failed")
        log.info("Kalshi %s forecast: %s %s; BTC price reference from Kraken only",
                 phase, ticker, direction)

def evaluate_btc_forecasts(db, now):
    """Evaluate BTC price targets separately from the Kalshi contract settlement."""
    rows = db.execute("""SELECT id, ticker, phase, predicted_direction, close_at,
                                start_price, target_price, issued_at, actual_direction
                         FROM kalshi_prediction_feedback
                         WHERE status='pending' AND close_at <= ?
                           AND phase IN ('EARLY_5M','LAST_5M')
                         ORDER BY close_at LIMIT 100""", (now,)).fetchall()
    for row in rows:
        (forecast_id, ticker, phase, predicted, close_at, start_text,
         target_text, issued_at, official_direction) = row
        # check_results() records the official Kalshi settlement before this
        # secondary Kraken review runs. Never infer contract settlement from
        # BTC's movement since the alert; that is a different measurement.
        if official_direction not in ("UP", "DOWN"):
            continue
        try:
            response = http.get(
                "https://api.kraken.com/0/public/OHLC",
                params={"pair": "XBTUSD", "interval": 1,
                        "since": max(0, int(issued_at) - 60)},
                timeout=10)
            response.raise_for_status()
            payload = response.json()
            if payload.get("error"):
                continue
            series = payload.get("result", {})
            key = next((k for k in series if k != "last"), None)
            if key is None:
                continue
            candles = series.get(key, [])
            window = [c for c in candles if len(c) > 6
                      and float(c[0]) + 60 <= close_at + 1
                      and float(c[0]) >= issued_at]
            if not window:
                continue
            close_candle = min(window, key=lambda c: abs(float(c[0]) + 60 - close_at))
            if abs(float(close_candle[0]) + 60 - close_at) > 1:
                continue
            actual_price = dec(close_candle[4])
            start_price = dec(start_text)
            target_price = dec(target_text)
            highs = [dec(c[2]) for c in window]
            lows = [dec(c[3]) for c in window]
            highs = [v for v in highs if v is not None]
            lows = [v for v in lows if v is not None]
            if actual_price is None or start_price is None or not highs or not lows:
                continue
            peak = max(highs)
            trough = min(lows)
            spot_move = ("UP" if actual_price > start_price else
                         "DOWN" if actual_price < start_price else "FLAT")
            correct = predicted == official_direction
            reached = None
            if target_price is not None:
                reached = peak >= target_price if predicted == "UP" else trough <= target_price
            if reached and correct:
                note = "First target was touched; official Kalshi settlement matched."
            elif reached:
                note = "First target was touched; official Kalshi settlement did not match."
            elif correct:
                note = "Official Kalshi settlement matched; first target was not observed."
            else:
                note = "Official Kalshi settlement did not match; first target was not observed."
            db.execute("""UPDATE kalshi_prediction_feedback
                SET actual_direction=?, actual_price=?, evaluated_at=?,
                    high_after_signal=?, low_after_signal=?, target_reached=?,
                    status='evaluated', note=?
                WHERE id=? AND status='pending'""",
                (official_direction, str(actual_price), now, str(peak), str(trough),
                 int(reached) if reached is not None else None,
                 note, forecast_id))
            db.execute("""CREATE TABLE IF NOT EXISTS rafa_close_estimates
                (id TEXT PRIMARY KEY, estimated TEXT, absolute_error TEXT)""")
            estimate_row = db.execute("SELECT estimated FROM rafa_close_estimates WHERE id=?", (forecast_id,)).fetchone()
            estimate = dec(estimate_row[0]) if estimate_row else None
            estimate_line = ""
            if estimate is not None:
                error = abs(actual_price-estimate)
                db.execute("UPDATE rafa_close_estimates SET absolute_error=? WHERE id=?", (str(error),forecast_id))
                estimate_line = f"📐 Cierre estimado BTC/USD: USD {estimate:,.2f}; error: USD {error:,.2f}\n"
            target_line = ("Primer objetivo BTC/USD: tocado" if reached else
                           "Primer objetivo BTC/USD: no observado" if reached is False else
                           "Primer objetivo BTC/USD: sin dato")
            settlement_label = "UP (YES)" if official_direction == "UP" else "DOWN (NO)"
            notify("🏁 REVISIÓN BTC · LIQUIDACIÓN OFICIAL KALSHI\n"
                   f"🧾 {ticker} ({phase})\n"
                   f"🔮 Pronóstico del contrato: {direction_label(predicted)}\n"
                   f"🏁 Resultado oficial Kalshi: {settlement_label}\n"
                   f"{'✅ Pronóstico coincidió con la liquidación.' if correct else '❌ Pronóstico no coincidió con la liquidación.'}\n"
                   f"💹 Movimiento BTC/USD desde la alerta: {direction_label(spot_move)} "
                   f"(USD {start_price:,.2f} → USD {actual_price:,.2f})\n"
                   f"📈 Máximo/mínimo BTC/USD después de la alerta: USD {peak:,.2f} / USD {trough:,.2f}\n"
                   f"🎯 {target_line} ({'USD ' + format(target_price, ',.2f') if target_price is not None else 'sin dato'})\n"
                   + estimate_line,
                   db=db, broadcast=True)
        except (requests.RequestException, ValueError, KeyError, IndexError,
                TypeError, StopIteration):
            log.exception("Could not evaluate BTC forecast for %s", ticker)



def ensure_combo_learning_tables(db):
    """Keep combo-only feature snapshots and versioned per-asset weights on disk."""
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_learning_state
        (asset TEXT PRIMARY KEY, weights_json TEXT NOT NULL,
         weight_version INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
         sample_count INTEGER NOT NULL DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_leg_features
        (combo_key TEXT NOT NULL, asset TEXT NOT NULL, combo_version TEXT NOT NULL,
         issued_at REAL NOT NULL, components_json TEXT NOT NULL,
         weights_json TEXT NOT NULL, score REAL NOT NULL, direction TEXT NOT NULL,
         PRIMARY KEY(combo_key,asset))""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_weight_history
        (id INTEGER PRIMARY KEY AUTOINCREMENT, asset TEXT NOT NULL,
         trained_at REAL NOT NULL, weight_version INTEGER NOT NULL,
         reason TEXT NOT NULL, sample_count INTEGER NOT NULL,
         recent_pair_accuracy REAL NOT NULL, baseline_accuracy REAL NOT NULL,
         candidate_accuracy REAL NOT NULL, baseline_logloss REAL NOT NULL,
         candidate_logloss REAL NOT NULL, old_weights_json TEXT NOT NULL,
         new_weights_json TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_learning_clock
        (name TEXT PRIMARY KEY, checked_at REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_leg_outcomes
        (combo_key TEXT NOT NULL, asset TEXT NOT NULL, ticker TEXT NOT NULL,
         combo_version TEXT NOT NULL, issued_at REAL NOT NULL,
         predicted_direction TEXT NOT NULL, actual_direction TEXT NOT NULL,
         is_correct INTEGER NOT NULL, pattern_key TEXT NOT NULL,
         components_json TEXT NOT NULL, weights_json TEXT NOT NULL,
         score REAL, recorded_at REAL NOT NULL, PRIMARY KEY(combo_key,asset))""")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_combo_leg_outcomes_pattern
        ON kalshi_combo_leg_outcomes(asset,combo_version,pattern_key)""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_failure_cases
        (combo_key TEXT NOT NULL, asset TEXT NOT NULL, ticker TEXT NOT NULL,
         combo_version TEXT NOT NULL, issued_at REAL NOT NULL,
         predicted_direction TEXT NOT NULL, actual_direction TEXT NOT NULL,
         pattern_key TEXT NOT NULL, components_json TEXT NOT NULL,
         weights_json TEXT NOT NULL, score REAL, recorded_at REAL NOT NULL,
         PRIMARY KEY(combo_key,asset))""")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_combo_failure_pattern
        ON kalshi_combo_failure_cases(asset,combo_version,pattern_key)""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_pattern_reviews
        (asset TEXT NOT NULL, combo_version TEXT NOT NULL, pattern_key TEXT NOT NULL,
         failure_stage INTEGER NOT NULL, reviewed_at REAL NOT NULL,
         sample_count INTEGER NOT NULL, failures INTEGER NOT NULL,
         pattern_accuracy REAL NOT NULL, baseline_accuracy REAL NOT NULL,
         decision TEXT NOT NULL,
         PRIMARY KEY(asset,combo_version,pattern_key,failure_stage))""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_cross_pattern_examples
        (combo_key TEXT PRIMARY KEY, pattern_key TEXT NOT NULL,
         combo_version TEXT NOT NULL, issued_at REAL NOT NULL,
         settled_at REAL NOT NULL, btc_actual TEXT NOT NULL, eth_actual TEXT NOT NULL)""")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_combo_cross_pattern_examples
        ON kalshi_combo_cross_pattern_examples(combo_version,pattern_key)""")
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_cross_pattern_alerts
        (combo_key TEXT PRIMARY KEY, pattern_key TEXT NOT NULL,
         predicted_btc TEXT NOT NULL, predicted_eth TEXT NOT NULL,
         sample_count INTEGER NOT NULL, matching_count INTEGER NOT NULL,
         accuracy REAL NOT NULL, sent_at REAL NOT NULL)""")
    defaults = json.dumps(COMBO_DEFAULT_WEIGHTS, separators=(",", ":"), sort_keys=True)
    for asset in ("BTC", "ETH"):
        db.execute("""INSERT OR IGNORE INTO kalshi_combo_learning_state
            (asset,weights_json,weight_version,updated_at,sample_count)
            VALUES (?,?,0,?,0)""", (asset, defaults, time.time()))


def combo_weights_for_asset(db, asset):
    ensure_combo_learning_tables(db)
    row = db.execute("""SELECT weights_json FROM kalshi_combo_learning_state
        WHERE asset=?""", (asset,)).fetchone()
    try:
        stored = json.loads(row[0]) if row else {}
    except (TypeError, ValueError):
        stored = {}
    weights = {
        name: max(-0.35, min(0.70, float(stored.get(name, default))))
        for name, default in COMBO_DEFAULT_WEIGHTS.items()
    }
    if sum(abs(value) for value in weights.values()) < 1e-6:
        return dict(COMBO_DEFAULT_WEIGHTS)
    return weights

def record_combo_leg_features(db, combo_key, leg, now):
    components = leg.get("components")
    weights = leg.get("weights_used")
    if not components or not weights:
        return
    db.execute("""INSERT OR IGNORE INTO kalshi_combo_leg_features
        (combo_key,asset,combo_version,issued_at,components_json,weights_json,score,direction)
        VALUES (?,?,?,?,?,?,?,?)""",
        (combo_key, leg["asset"], COMBO_RULE_VERSION, now,
         json.dumps(components, separators=(",", ":"), sort_keys=True),
         json.dumps(weights, separators=(",", ":"), sort_keys=True),
         float(leg["combo_score"]), leg["direction"]))


def _combo_pattern_signature(asset, predicted, components):
    """Group comparable failures without using the official outcome as a feature."""
    level = float(components.get("level") or 0.0)
    momentum = float(components.get("market") or 0.0)
    spot = float(components.get("spot") or 0.0)
    market_side = "UP" if level >= 0 else "DOWN"
    market_strength = "FAVORITE" if abs(level) >= 0.80 else "MIXED"
    yes_trend = "UP" if momentum >= 0.12 else "DOWN" if momentum <= -0.12 else "FLAT"
    spot_trend = "UP" if spot >= 0.12 else "DOWN" if spot <= -0.12 else "FLAT"
    return (f"{asset}|pred={predicted}|kalshi={market_side}:{market_strength}"
            f"|yes_trend={yes_trend}|spot={spot_trend}")


def record_combo_leg_outcome(db, combo_key, asset, ticker, predicted, actual, now):
    """Persist every settled leg and isolate misses for automatic pattern review."""
    forecast = db.execute("""SELECT combo_version,issued_at FROM kalshi_combo_forecasts
        WHERE combo_key=?""", (combo_key,)).fetchone()
    feature = db.execute("""SELECT components_json,weights_json,score
        FROM kalshi_combo_leg_features WHERE combo_key=? AND asset=?""",
        (combo_key, asset)).fetchone()
    version = forecast[0] if forecast else "legacy"
    issued_at = float(forecast[1]) if forecast else float(now)
    try:
        components = json.loads(feature[0]) if feature and feature[0] else {}
    except (TypeError, ValueError):
        components = {}
    try:
        weights = json.loads(feature[1]) if feature and feature[1] else {}
    except (TypeError, ValueError):
        weights = {}
    score = float(feature[2]) if feature and feature[2] is not None else None
    correct = int(predicted == actual)
    pattern = _combo_pattern_signature(asset, predicted, components)
    components_json = json.dumps(components, separators=(",", ":"), sort_keys=True)
    weights_json = json.dumps(weights, separators=(",", ":"), sort_keys=True)
    db.execute("""INSERT OR IGNORE INTO kalshi_combo_leg_outcomes
        (combo_key,asset,ticker,combo_version,issued_at,predicted_direction,
         actual_direction,is_correct,pattern_key,components_json,weights_json,score,recorded_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (combo_key,asset,ticker,version,issued_at,predicted,actual,correct,
         pattern,components_json,weights_json,score,now))
    if correct:
        return

    db.execute("""INSERT OR IGNORE INTO kalshi_combo_failure_cases
        (combo_key,asset,ticker,combo_version,issued_at,predicted_direction,
         actual_direction,pattern_key,components_json,weights_json,score,recorded_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (combo_key,asset,ticker,version,issued_at,predicted,actual,pattern,
         components_json,weights_json,score,now))
    pattern_count, pattern_hits, pattern_failures = db.execute("""SELECT
            COUNT(*),COALESCE(SUM(is_correct),0),COALESCE(SUM(1-is_correct),0)
        FROM kalshi_combo_leg_outcomes
        WHERE asset=? AND combo_version=? AND pattern_key=?""",
        (asset,version,pattern)).fetchone()
    overall_count, overall_hits = db.execute("""SELECT
            COUNT(*),COALESCE(SUM(is_correct),0)
        FROM kalshi_combo_leg_outcomes
        WHERE asset=? AND combo_version=?""", (asset,version)).fetchone()
    stage = (int(pattern_failures)//3)*3
    if stage < 3:
        return
    pattern_accuracy = pattern_hits/pattern_count if pattern_count else 0.0
    baseline_accuracy = overall_hits/overall_count if overall_count else 0.0
    decision = ("OBSERVE: collect more comparable outcomes"
                if pattern_count < 5 or pattern_accuracy >= baseline_accuracy
                else "SHADOW_REVIEW: compare bounded weights on chronological holdout")
    inserted = db.execute("""INSERT OR IGNORE INTO kalshi_combo_pattern_reviews
        (asset,combo_version,pattern_key,failure_stage,reviewed_at,sample_count,
         failures,pattern_accuracy,baseline_accuracy,decision)
        VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (asset,version,pattern,stage,now,pattern_count,pattern_failures,
         pattern_accuracy,baseline_accuracy,decision)).rowcount
    if inserted:
        log.warning(
            "Combo failure pattern review %s %s stage=%d failures=%d/%d "
            "accuracy=%.1f%% vs baseline=%.1f%%; %s",
            asset, pattern, stage, pattern_failures, pattern_count,
            pattern_accuracy*100, baseline_accuracy*100, decision)


def _combo_probability(components, weights):
    score = sum(float(weights.get(name, 0.0))*float(components.get(name) or 0.0)
                for name in COMBO_DEFAULT_WEIGHTS)
    z = max(-8.0, min(8.0, 3.0*score))
    return 1.0/(1.0+math.exp(-z))


def _combo_validation_metrics(rows, weights):
    if not rows:
        return 0.0, float("inf")
    hits = 0
    loss = 0.0
    for components, actual_up in rows:
        probability = max(1e-6, min(1.0-1e-6, _combo_probability(components, weights)))
        predicted_up = probability >= 0.5
        hits += predicted_up == actual_up
        loss += -(actual_up*math.log(probability)
                  + (1-actual_up)*math.log(1.0-probability))
    return hits/len(rows), loss/len(rows)


def _fit_combo_weights(train_rows, initial_weights):
    weights = dict(initial_weights)
    keys = tuple(COMBO_DEFAULT_WEIGHTS)
    for _ in range(180):
        gradients = {key: 0.0 for key in keys}
        for components, actual_up in train_rows:
            score = sum(weights[key]*float(components.get(key) or 0.0) for key in keys)
            z = max(-8.0, min(8.0, 3.0*score))
            probability = 1.0/(1.0+math.exp(-z))
            for key in keys:
                gradients[key] += (probability-float(actual_up))*3.0*float(components.get(key) or 0.0)
        for key in keys:
            gradient = gradients[key]/len(train_rows) + 0.60*(weights[key]-COMBO_DEFAULT_WEIGHTS[key])
            weights[key] = max(-0.35, min(0.70, weights[key]-0.08*gradient))
    # Bound each three-hour change; signed coefficients let repeated evidence
    # reverse a pattern when an input has become consistently misleading.
    return {
        key: max(-0.35, min(0.70,
                 max(initial_weights[key]-0.15,
                     min(initial_weights[key]+0.15, weights[key]))))
        for key in keys
    }

def maybe_adapt_combo_weights(db, now):
    """Review every three hours; update only with official outcomes and held-out gains."""
    ensure_combo_forecast_table(db)
    ensure_combo_learning_tables(db)
    last = db.execute("""SELECT checked_at FROM kalshi_combo_learning_clock
        WHERE name='three_hour_review'""").fetchone()
    if last is None:
        db.execute("""INSERT INTO kalshi_combo_learning_clock(name,checked_at)
            VALUES ('three_hour_review',?)""", (now,))
        log.info("Combo learning clock initialized; first review is due in three hours")
        return
    if now-float(last[0]) < COMBO_REVIEW_INTERVAL_SECONDS:
        return
    db.execute("""UPDATE kalshi_combo_learning_clock SET checked_at=?
        WHERE name='three_hour_review'""", (now,))

    recent = db.execute("""SELECT c.btc_direction,c.eth_direction,b.result,e.result
        FROM kalshi_combo_forecasts c
        JOIN kalshi_only_results b ON b.ticker=c.btc_ticker
        JOIN kalshi_only_results e ON e.ticker=c.eth_ticker
        WHERE c.alert_sent=1 AND c.combo_version=?
          AND c.issued_at>=? AND c.issued_at<=?
          AND b.result IN ('yes','no') AND e.result IN ('yes','no')
        ORDER BY c.issued_at""",
        (COMBO_RULE_VERSION, now-COMBO_REVIEW_INTERVAL_SECONDS, now)).fetchall()
    if len(recent) < COMBO_REVIEW_MIN_PAIRS:
        log.info("Combo review retained current weights: only %d/%d official pairs in the last three hours",
                 len(recent), COMBO_REVIEW_MIN_PAIRS)
        return
    pair_hits = 0
    leg_hits = {"BTC": 0, "ETH": 0}
    for btc_pred, eth_pred, btc_result, eth_result in recent:
        btc_ok = (btc_pred == "UP") == (btc_result == "yes")
        eth_ok = (eth_pred == "UP") == (eth_result == "yes")
        leg_hits["BTC"] += btc_ok
        leg_hits["ETH"] += eth_ok
        pair_hits += btc_ok and eth_ok
    pair_accuracy = pair_hits/len(recent)
    leg_accuracy = {asset: leg_hits[asset]/len(recent) for asset in leg_hits}
    log.info("Three-hour combo review: both=%d/%d (%.1f%%), BTC=%.1f%%, ETH=%.1f%%",
             pair_hits, len(recent), pair_accuracy*100,
             leg_accuracy["BTC"]*100, leg_accuracy["ETH"]*100)
    if pair_accuracy >= COMBO_POOR_PAIR_ACCURACY:
        log.info("Combo memory kept its weights; recent joint accuracy is not below %.0f%%",
                 COMBO_POOR_PAIR_ACCURACY*100)
        return
    assets_to_fit = [asset for asset, accuracy in leg_accuracy.items()
                     if accuracy < COMBO_POOR_LEG_ACCURACY]
    if not assets_to_fit:
        log.info("Combo memory kept its weights; neither leg met the low-accuracy trigger")
        return

    for asset in assets_to_fit:
        prefix = "btc" if asset == "BTC" else "eth"
        ticker_column = prefix + "_ticker"
        history = db.execute(f"""SELECT f.components_json,r.result
            FROM kalshi_combo_leg_features f
            JOIN kalshi_combo_forecasts c ON c.combo_key=f.combo_key
            JOIN kalshi_only_results r ON r.ticker=c.{ticker_column}
            WHERE f.asset=? AND f.combo_version=?
              AND c.combo_version=? AND c.alert_sent=1
              AND c.issued_at>=? AND c.issued_at<=?
              AND r.result IN ('yes','no')
            ORDER BY c.issued_at""",
            (asset, COMBO_RULE_VERSION, COMBO_RULE_VERSION, now-7*86400, now)).fetchall()
        examples = []
        for raw_features, result in history:
            try:
                components = json.loads(raw_features)
                actual_up = result == "yes"
                examples.append((components, actual_up))
            except (TypeError, ValueError):
                continue
        if len(examples) < COMBO_TRAIN_MIN_LEGS:
            log.info("Combo %s weights unchanged: %d/%d settled feature records needed",
                     asset, len(examples), COMBO_TRAIN_MIN_LEGS)
            continue
        split = max(1, int(len(examples)*0.70))
        train_rows, validation_rows = examples[:split], examples[split:]
        if len(validation_rows) < 6:
            log.info("Combo %s weights unchanged: too few held-out examples", asset)
            continue
        old_weights = combo_weights_for_asset(db, asset)
        candidate = _fit_combo_weights(train_rows, old_weights)
        baseline_accuracy, baseline_loss = _combo_validation_metrics(validation_rows, old_weights)
        candidate_accuracy, candidate_loss = _combo_validation_metrics(validation_rows, candidate)
        improved = (candidate_loss <= baseline_loss-0.01
                    and candidate_accuracy >= baseline_accuracy-0.05)
        if not improved:
            log.info("Combo %s retraining rejected by chronological holdout: "
                     "accuracy %.1f%%→%.1f%%, logloss %.3f→%.3f",
                     asset, baseline_accuracy*100, candidate_accuracy*100,
                     baseline_loss, candidate_loss)
            continue
        row = db.execute("""SELECT weight_version FROM kalshi_combo_learning_state
            WHERE asset=?""", (asset,)).fetchone()
        new_version = (int(row[0]) if row else 0)+1
        old_json = json.dumps(old_weights, separators=(",", ":"), sort_keys=True)
        new_json = json.dumps(candidate, separators=(",", ":"), sort_keys=True)
        db.execute("""UPDATE kalshi_combo_learning_state
            SET weights_json=?,weight_version=?,updated_at=?,sample_count=?
            WHERE asset=?""",
            (new_json, new_version, now, len(examples), asset))
        db.execute("""INSERT INTO kalshi_combo_weight_history
            (asset,trained_at,weight_version,reason,sample_count,
             recent_pair_accuracy,baseline_accuracy,candidate_accuracy,
             baseline_logloss,candidate_logloss,old_weights_json,new_weights_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (asset, now, new_version,
             "three-hour poor combo run; accepted on chronological holdout",
             len(examples), pair_accuracy, baseline_accuracy, candidate_accuracy,
             baseline_loss, candidate_loss, old_json, new_json))
        log.info("Combo %s weights updated to version %d after holdout improvement",
                 asset, new_version)


def ensure_combo_forecast_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_forecasts
        (combo_key TEXT PRIMARY KEY, btc_ticker TEXT NOT NULL, eth_ticker TEXT NOT NULL,
         issued_at REAL NOT NULL, close_at REAL NOT NULL,
         btc_direction TEXT NOT NULL, eth_direction TEXT NOT NULL,
         alert_sent INTEGER NOT NULL DEFAULT 1,
         combo_version TEXT NOT NULL DEFAULT 'legacy')""")
    columns = {row[1] for row in db.execute(
        "PRAGMA table_info(kalshi_combo_forecasts)")}
    if "alert_sent" not in columns:
        # Existing rows are real alerts; rejected candidates are stored as shadow rows.
        db.execute("""ALTER TABLE kalshi_combo_forecasts
            ADD COLUMN alert_sent INTEGER NOT NULL DEFAULT 1""")
    if "combo_version" not in columns:
        db.execute("""ALTER TABLE kalshi_combo_forecasts
            ADD COLUMN combo_version TEXT NOT NULL DEFAULT 'legacy'""")
    ensure_combo_learning_tables(db)

def _combo_cross_pattern_key(btc_direction, eth_direction, btc_components, eth_components):
    btc = _combo_pattern_signature("BTC", btc_direction, btc_components)
    eth = _combo_pattern_signature("ETH", eth_direction, eth_components)
    return btc + "||" + eth


def record_combo_cross_pattern_example(db, combo_key, now):
    row = db.execute("""SELECT c.combo_version,c.issued_at,c.btc_ticker,c.eth_ticker,
            b.result,e.result
        FROM kalshi_combo_forecasts c
        JOIN kalshi_only_results b ON b.ticker=c.btc_ticker
        JOIN kalshi_only_results e ON e.ticker=c.eth_ticker
        WHERE c.combo_key=? AND b.result IN ('yes','no') AND e.result IN ('yes','no')""",
        (combo_key,)).fetchone()
    if not row:
        return
    version, issued_at, _, _, btc_result, eth_result = row
    features = {}
    for asset in ("BTC", "ETH"):
        feature = db.execute("""SELECT direction,components_json
            FROM kalshi_combo_leg_features
            WHERE combo_key=? AND asset=?""", (combo_key, asset)).fetchone()
        if not feature:
            return
        try:
            features[asset] = (feature[0], json.loads(feature[1]))
        except (TypeError, ValueError):
            return
    pattern_key = _combo_cross_pattern_key(
        features["BTC"][0], features["ETH"][0],
        features["BTC"][1], features["ETH"][1])
    db.execute("""INSERT OR IGNORE INTO kalshi_combo_cross_pattern_examples
        (combo_key,pattern_key,combo_version,issued_at,settled_at,btc_actual,eth_actual)
        VALUES (?,?,?,?,?,?,?)""",
        (combo_key, pattern_key, version, float(issued_at), now,
         "UP" if btc_result == "yes" else "DOWN",
         "UP" if eth_result == "yes" else "DOWN"))


def backfill_combo_cross_pattern_examples(db, now):
    rows = db.execute("""SELECT c.combo_key
        FROM kalshi_combo_forecasts c
        JOIN kalshi_only_results b ON b.ticker=c.btc_ticker
        JOIN kalshi_only_results e ON e.ticker=c.eth_ticker
        JOIN kalshi_combo_leg_features fb ON fb.combo_key=c.combo_key AND fb.asset='BTC'
        JOIN kalshi_combo_leg_features fe ON fe.combo_key=c.combo_key AND fe.asset='ETH'
        LEFT JOIN kalshi_combo_cross_pattern_examples x ON x.combo_key=c.combo_key
        WHERE x.combo_key IS NULL AND b.result IN ('yes','no') AND e.result IN ('yes','no')
        ORDER BY c.close_at,c.combo_key""").fetchall()
    for (combo_key,) in rows:
        record_combo_cross_pattern_example(db, combo_key, now)


def maybe_send_combo_cross_pattern_alert(db, combo_key, btc_leg, eth_leg, now):
    ensure_combo_learning_tables(db)
    if db.execute("SELECT 1 FROM kalshi_combo_cross_pattern_alerts WHERE combo_key=?",
                  (combo_key,)).fetchone():
        return
    btc_components, eth_components = btc_leg.get("components"), eth_leg.get("components")
    if not btc_components or not eth_components:
        return
    pattern_key = _combo_cross_pattern_key(
        btc_leg["direction"], eth_leg["direction"], btc_components, eth_components)
    settled = db.execute("""SELECT btc_actual,eth_actual
        FROM kalshi_combo_cross_pattern_examples
        WHERE combo_version=? AND pattern_key=?""",
        (COMBO_RULE_VERSION, pattern_key)).fetchall()
    sample_count = len(settled)
    if sample_count < 10:
        return
    counts = {}
    for btc_actual, eth_actual in settled:
        pair = (btc_actual, eth_actual)
        counts[pair] = counts.get(pair, 0) + 1
    candidates = [(pair, count) for pair, count in counts.items()
                  if pair in (("UP", "DOWN"), ("DOWN", "UP"))
                  and count / sample_count >= 0.60]
    if not candidates:
        return
    (btc_target, eth_target), matching_count = max(candidates, key=lambda item: item[1])
    accuracy = matching_count / sample_count
    message = (
        "🧠 PATRÓN CRUZADO REPETIDO · ALERTA APARTE\n"
        f"BTC {direction_label(btc_target)} · ETH {direction_label(eth_target)}\n"
        f"Se repitió en {matching_count} de {sample_count} casos comparables "
        f"({accuracy:.0%}).\n"
        "Basado en cierres oficiales anteriores. Es una alerta experimental; "
        "no cambia el combo normal ni ejecuta órdenes."
    )
    if notify(message, db=db, broadcast=True):
        db.execute("""INSERT OR IGNORE INTO kalshi_combo_cross_pattern_alerts
            (combo_key,pattern_key,predicted_btc,predicted_eth,sample_count,
             matching_count,accuracy,sent_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (combo_key, pattern_key, btc_target, eth_target, sample_count,
             matching_count, accuracy, now))
        log.info("Cross combo pattern alert sent: %s %s/%s; %d/%d",
                 combo_key, btc_target, eth_target, matching_count, sample_count)


def evaluate_combo_reviews(db, now):
    ensure_combo_forecast_table(db)
    if COMBO_BTC_DIRECTION_TRIAL_ENABLED:
        ensure_combo_btc_direction_trial_table(db)
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_reviews
        (combo_key TEXT PRIMARY KEY, reviewed_at REAL NOT NULL)""")
    pending = db.execute("""SELECT c.combo_key,c.btc_ticker,c.eth_ticker,
            c.btc_direction,c.eth_direction,b.result,e.result,c.alert_sent
        FROM kalshi_combo_forecasts c
        JOIN kalshi_only_results b ON b.ticker=c.btc_ticker
        JOIN kalshi_only_results e ON e.ticker=c.eth_ticker
        LEFT JOIN kalshi_combo_reviews r ON r.combo_key=c.combo_key
        WHERE r.combo_key IS NULL AND b.result IN ('yes','no') AND e.result IN ('yes','no')
        ORDER BY c.close_at,c.combo_key""").fetchall()
    backfill_combo_cross_pattern_examples(db, now)
    for combo_key, btc_ticker, eth_ticker, btc_pred, eth_pred, btc_result, eth_result, alert_sent in pending:
        record_combo_cross_pattern_example(db, combo_key, now)
        btc_actual = "UP" if btc_result == "yes" else "DOWN"
        eth_actual = "UP" if eth_result == "yes" else "DOWN"
        db.execute("""UPDATE kalshi_prediction_feedback
            SET actual_direction=?, evaluated_at=?, status='evaluated',
                note='BTC combo leg scored against Kalshi official settlement.'
            WHERE id=? AND status='pending'""",
            (btc_actual, now, f"kalshi-combo-btc:{combo_key}"))
        btc_ok = btc_pred == btc_actual
        eth_ok = eth_pred == eth_actual
        combo_ok = btc_ok and eth_ok
        if not alert_sent:
            db.execute("INSERT OR IGNORE INTO kalshi_combo_reviews VALUES (?,?)",
                       (combo_key, now))
            log.info("Shadow combo evaluated without alert: %s; joint_success=%s",
                     combo_key, combo_ok)
            continue
        record_combo_leg_outcome(db, combo_key, "BTC", btc_ticker, btc_pred, btc_actual, now)
        record_combo_leg_outcome(db, combo_key, "ETH", eth_ticker, eth_pred, eth_actual, now)
        evaluated = db.execute("""SELECT c.btc_direction,c.eth_direction,b.result,e.result
            FROM kalshi_combo_forecasts c
            JOIN kalshi_only_results b ON b.ticker=c.btc_ticker
            JOIN kalshi_only_results e ON e.ticker=c.eth_ticker
            WHERE c.alert_sent=1 AND b.result IN ('yes','no') AND e.result IN ('yes','no')""").fetchall()
        wins = sum((bd == "UP") == (br == "yes") and
                   (ed == "UP") == (er == "yes")
                   for bd, ed, br, er in evaluated)
        total = len(evaluated)
        losses = total-wins
        accuracy = wins/total if total else 0.0
        message_lines = [
            "🏁 RESULTADO OFICIAL DEL COMBO BTC + ETH",
            f"🧾 BTC {btc_ticker}: pronóstico {direction_label(btc_pred)} · oficial {btc_result.upper()} {'✅' if btc_ok else '❌'}",
            f"🧾 ETH {eth_ticker}: pronóstico {direction_label(eth_pred)} · oficial {eth_result.upper()} {'✅' if eth_ok else '❌'}",
            f"🏁 Combo: {'✅ ACERTÓ LAS DOS PATAS' if combo_ok else '❌ NO ACERTÓ EL COMBO'}",
        ]
        message_lines.append(
            f"📊 Acumulado: {wins} acertados · {losses} fallados de {total} ({accuracy:.0%} de combos completos)."
        )
        message = "\n".join(message_lines)
        if alerts_paused():
            db.execute("INSERT OR IGNORE INTO kalshi_combo_reviews VALUES (?,?)",
                       (combo_key, now))
            log.info("Combo result evaluated and saved during notification pause: %s",
                     combo_key)
        elif notify(message, db=db, broadcast=True):
            db.execute("INSERT OR IGNORE INTO kalshi_combo_reviews VALUES (?,?)",
                       (combo_key, now))


def check_results(db, now):
    # Include shadow candidates for comparison against official settlements.
    ensure_unconfirmed_reversal_shadow(db)
    ensure_combo_forecast_table(db)
    ensure_kalshi_reversal_alert_events(db)
    ensure_kalshi_reversal_confirmation_trial(db)
    db.execute("""CREATE TABLE IF NOT EXISTS mid5m_experiment_predictions
        (ticker TEXT PRIMARY KEY, issued_at REAL NOT NULL,
         baseline_direction TEXT NOT NULL, trial_direction TEXT NOT NULL,
         actual_direction TEXT, evaluated_at REAL)""")
    # Use Kalshi's official result field, never Kraken, for completed markets.
    _tg_win_init(db)
    rows = db.execute("""SELECT ticker FROM (
            SELECT ticker FROM kalshi_only_alerts
            UNION SELECT btc_ticker AS ticker FROM kalshi_combo_forecasts
            UNION SELECT eth_ticker AS ticker FROM kalshi_combo_forecasts
            UNION SELECT ticker FROM kalshi_reversal_alert_events
            UNION SELECT ticker FROM kalshi_reversal_confirmation_trial_events
            UNION SELECT ticker FROM rafa_unconfirmed_reversal_shadow_v1 WHERE close_at<=? AND issued>=?
            UNION SELECT btc_ticker FROM rafa_tg_win_observations_v1 WHERE close_at<=? AND issued>=?
            UNION SELECT eth_ticker FROM rafa_tg_win_observations_v1 WHERE eth_ticker IS NOT NULL AND close_at<=? AND issued>=?
        ) WHERE ticker NOT IN (SELECT ticker FROM kalshi_only_results)
        """,(now,now-_TG_WIN_WINDOW,now,now-_TG_WIN_WINDOW,now,now-_TG_WIN_WINDOW)).fetchall()
    for (ticker,) in rows[-30:]:
        payload = get_json("/markets/" + ticker)
        market = payload.get("market", {}) if payload else {}
        result = str(market.get("result") or "").lower()
        if result not in ("yes", "no"):
            continue
        db.execute("INSERT OR IGNORE INTO kalshi_only_results VALUES (?,?,?)",
                   (ticker, result, now))
        actual_direction = "UP" if result == "yes" else "DOWN"
        db.execute("""UPDATE mid5m_experiment_predictions
            SET actual_direction=?, evaluated_at=?
            WHERE ticker=? AND actual_direction IS NULL""",
            (actual_direction, now, ticker))
        experiment_rows = db.execute("""SELECT baseline_direction,trial_direction,
            actual_direction FROM mid5m_experiment_predictions
            WHERE actual_direction IS NOT NULL ORDER BY evaluated_at DESC LIMIT 100""").fetchall()
        if experiment_rows:
            baseline_hits = sum(row[0] == row[2] for row in experiment_rows)
            actionable = [row for row in experiment_rows if row[1] in ("UP","DOWN")]
            trial_hits = sum(row[1] == row[2] for row in actionable)
            log.info("MID_5M experiment evaluated: baseline=%d/%d (%.1f%%), "
                     "trial=%d/%d directional (%.1f%%), coverage=%.1f%%",
                     baseline_hits, len(experiment_rows),
                     100*baseline_hits/len(experiment_rows),
                     trial_hits, len(actionable),
                     100*trial_hits/len(actionable) if actionable else 0.0,
                     100*len(actionable)/len(experiment_rows))
        operation = db.execute("""SELECT direction,entry_price FROM
            owner_operation_recommendations
            WHERE ticker=? AND actual_direction IS NULL""", (ticker,)).fetchone()
        if operation:
            operation_direction, operation_entry = operation
            operation_correct = int(operation_direction == actual_direction)
            db.execute("""UPDATE owner_operation_recommendations
                SET actual_direction=?,correct=?,settled_at=? WHERE ticker=?""",
                (actual_direction, operation_correct, now, ticker))
            prior = db.execute("""SELECT correct FROM owner_operation_recommendations
                WHERE correct IS NOT NULL ORDER BY settled_at DESC LIMIT 100""").fetchall()
            wins = sum(int(row[0]) for row in prior)
            total = len(prior)
            notify(
                f"🏁 BTC · RESULTADO DE OPERACIÓN PROPUESTA\n"
                f"🧾 {ticker} · entrada {operation_direction} a USD {operation_entry}\n"
                f"📍 Resultado oficial: {actual_direction} · "
                f"{'✅ acertó' if operation_correct else '❌ falló'}\n"
                f"📊 Recomendaciones resueltas: {wins}/{total} ({wins/total:.0%}).",
                db=db)
        market_close_at = ts(market.get("close_time"))
        target_events = db.execute("""SELECT direction,sent_at,close_at,event
            FROM kalshi_reversal_alert_events
            WHERE ticker=? AND event LIKE 'target_70%' AND target_reached IS NULL""",
            (ticker,)).fetchall()
        for target_direction, sent_at, event_close_at, event_key in target_events:
            close_at = event_close_at or market_close_at
            if close_at is None:
                continue
            threshold = ">= 0.70" if target_direction == "UP" else "<= 0.30"
            reached = db.execute(
                f"""SELECT 1 FROM kalshi_only_samples
                    WHERE ticker=? AND observed_at>=? AND observed_at<=?
                      AND CAST(yes_mid AS REAL) {threshold} LIMIT 1""",
                (ticker, sent_at, close_at)).fetchone() is not None
            db.execute("""UPDATE kalshi_reversal_alert_events
                SET target_reached=?,evaluated_at=?
                WHERE ticker=? AND event=? AND direction=?
                  AND target_reached IS NULL""",
                (int(reached), now, ticker, event_key, target_direction))
            wins, losses, total = kalshi_target_accuracy(db)
            accuracy = wins/total if total else 0.0
            notify(
                f"🏁 RESULTADO · ALERTA BTC HACIA 70%\n"
                f"🧾 Contrato: {ticker}\n"
                f"🔮 Dirección señalada: {target_direction}\n"
                f"🏁 {'✅ Llegó al 70% antes del cierre' if reached else '❌ No llegó al 70% antes del cierre'}\n"
                f"📊 Acumulado: {wins} acertados · {losses} fallados de {total} "
                f"({accuracy:.0%} de señales que llegaron al 70%).",
                db=db, broadcast=True)
        trial_rows=db.execute("""SELECT direction,sent_at,close_at FROM kalshi_reversal_confirmation_trial_events
            WHERE ticker=? AND evaluated_at IS NULL""",(ticker,)).fetchall()
        for trial_direction,trial_sent,trial_close in trial_rows:
            threshold=">= 0.70" if trial_direction=="UP" else "<= 0.30"
            trial_reached=db.execute(
                f"""SELECT 1 FROM kalshi_only_samples WHERE ticker=? AND observed_at>=? AND observed_at<=?
                    AND CAST(yes_mid AS REAL) {threshold} LIMIT 1""",
                (ticker,trial_sent,trial_close)).fetchone() is not None
            trial_actual="UP" if result=="yes" else "DOWN"
            trial_correct=int(trial_direction==trial_actual)
            db.execute("""UPDATE kalshi_reversal_confirmation_trial_events
                SET actual_direction=?,target_reached=?,correct=?,evaluated_at=?
                WHERE ticker=? AND direction=? AND evaluated_at IS NULL""",
                (trial_actual,int(trial_reached),trial_correct,now,ticker,trial_direction))
            tally=db.execute("""SELECT COUNT(*),COALESCE(SUM(target_reached),0),COALESCE(SUM(correct),0)
                FROM kalshi_reversal_confirmation_trial_events WHERE evaluated_at IS NOT NULL""").fetchone()
            total_trial,target_hits,close_hits=tally
            notify(
                f"🧪 RESULTADO · PRUEBA ALERTA CONFIRMADA BTC 70%\\n"
                f"🧾 {ticker} · prueba {trial_direction}\\n"
                f"🏁 {'✅ Llegó al 70%' if trial_reached else '❌ No llegó al 70%'} · "
                f"{'✅ cerró '+trial_actual if trial_correct else '❌ cerró '+trial_actual}\\n"
                f"📊 Prueba acumulada: {target_hits}/{total_trial} llegaron al 70% · "
                f"{close_hits}/{total_trial} coincidieron con el cierre.",
                db=db,broadcast=False)
        predictions = db.execute("""SELECT phase, direction FROM kalshi_only_alerts
            WHERE ticker=?""", (ticker,)).fetchall()
        for phase, direction in predictions:
            if phase == "MID_5M" and direction == "WAIT":
                continue
            if phase in ("COMBO_5M", "COMBO_6M"):
                continue
            actual_direction = "UP" if result == "yes" else "DOWN"
            if phase in ("DAY1", "LEARNED"):
                feedback_id = f"kalshi-day1:{ticker}"
                db.execute("""UPDATE kalshi_prediction_feedback
                    SET actual_direction=?, evaluated_at=?, status='evaluated',
                        note='Scored against Kalshi official settlement.'
                    WHERE id=? AND status='pending'""",
                    (actual_direction, now, feedback_id))
            elif phase in ("EARLY_5M", "LAST_5M", "MID_5M"):
                feedback_id = f"kalshi-cycle:{ticker}:{phase}"
                feedback = db.execute(
                    "SELECT start_price FROM kalshi_prediction_feedback WHERE id=?",
                    (feedback_id,)).fetchone()
                if feedback:
                    final_status = "evaluated" if feedback[0] is None else "pending"
                    db.execute("""UPDATE kalshi_prediction_feedback
                        SET actual_direction=?, evaluated_at=?, status=?,
                            note='Direction scored against Kalshi official settlement.'
                        WHERE id=? AND status='pending'""",
                        (actual_direction, now, final_status, feedback_id))
            elif phase in ("EARLY_ENTRY", "FALSE_IMPULSE"):
                feedback_id = f"kalshi-cycle:{ticker}:{phase}"
                db.execute("""UPDATE kalshi_prediction_feedback
                    SET actual_direction=?, evaluated_at=?, status='evaluated',
                        note='Standalone alert direction scored against Kalshi official settlement.'
                    WHERE id=? AND status='pending'""",
                    (actual_direction, now, feedback_id))
            correct = (direction == "UP" and result == "yes") or (
                direction == "DOWN" and result == "no")
            notify(f"🧠 BTC — REVISIÓN DE PREDICCIÓN\n🧾 {ticker}\n"
                   f"🔮 Pronóstico Kalshi: {direction_label(direction)}\n"
                   f"🏁 Resultado oficial: {result.upper()}\n"
                   f"{'✅ Coincidió' if correct else '❌ No coincidió'} con el resultado oficial.",
                   db=db, broadcast=True)

    evaluate_combo_reviews(db, now)
    maybe_adapt_combo_weights(db, now)

    # Price-based BTC reviews are secondary and must not hold up official results.
    evaluate_btc_forecasts(db, now)

    # Label every journaled opening quote with Kalshi's official settlement.
    # The market midpoint is a benchmark probability, not a bot forecast.
    pending = db.execute("""SELECT ticker FROM kalshi_opening_journal
        WHERE outcome IS NULL AND close_at <= ? ORDER BY close_at LIMIT 100""",
        (now,)).fetchall()
    for (ticker,) in pending:
        payload = get_json("/markets/" + ticker)
        market = payload.get("market", {}) if payload else {}
        result = str(market.get("result") or "").lower()
        if result in ("yes", "no"):
            db.execute("""UPDATE kalshi_opening_journal
                SET outcome=?, settled_at=? WHERE ticker=? AND outcome IS NULL""",
                (result, now, ticker))

    scored = db.execute("""SELECT yes_mid, outcome FROM kalshi_opening_journal
        WHERE outcome IN ('yes','no')""").fetchall()
    if scored:
        brier = sum((float(mid) - (1.0 if result == "yes" else 0.0)) ** 2
                    for mid, result in scored) / len(scored)
        log.info("Opening-minute Kalshi midpoint benchmark: n=%d Brier=%.4f; "
                 "not a Rafa probability forecast", len(scored), brier)


def _dashboard_time(value):
    return datetime.fromtimestamp(float(value), timezone.utc).isoformat() if value else None

def dashboard_snapshot(db, now):
    signals = []
    alerts = db.execute("""SELECT ticker,phase,sent_at,direction,bot_version,rules_snapshot
                           FROM kalshi_only_alerts ORDER BY sent_at DESC LIMIT 2000""").fetchall()
    for ticker, phase, sent_at, direction, version, rules in alerts:
        samples = db.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples
                                WHERE ticker=? ORDER BY observed_at ASC""", (ticker,)).fetchall()
        prior = next(((float(t), dec(price)) for t, price in samples
                      if float(t) <= float(sent_at) - 60 and dec(price) is not None), None)
        at_signal = next(((float(t), dec(price)) for t, price in reversed(samples)
                          if float(t) <= float(sent_at) + 1 and dec(price) is not None), None)
        outcome = db.execute("""SELECT result,close_time FROM kalshi_15m_outcomes
                                WHERE ticker=? ORDER BY close_time DESC LIMIT 1""", (ticker,)).fetchone()
        separate_result = db.execute("SELECT result FROM kalshi_only_results WHERE ticker=?", (ticker,)).fetchone()
        official = (outcome[0] if outcome else separate_result[0] if separate_result else "")
        close_at = float(outcome[1]) if outcome and outcome[1] else None
        observed = None
        actual = ""
        status = "pending"
        if close_at is not None and prior:
            close_sample = next(((float(t), dec(price)) for t, price in reversed(samples)
                                 if float(t) <= close_at and float(t) >= close_at - 90
                                 and dec(price) is not None), None)
            if close_sample:
                observed = close_sample[1]
                if observed > prior[1]:
                    actual = "UP"
                elif observed < prior[1]:
                    actual = "DOWN"
                else:
                    actual = "FLAT"
                status = "evaluated"
        initial = prior[1] if prior else None
        midpoint = at_signal[1] if at_signal else None
        target = min(Decimal("0.99"), max(Decimal("0.01"), midpoint + (midpoint - initial))) if midpoint is not None and initial is not None else None
        try:
            rule_text = json.dumps(json.loads(rules), ensure_ascii=False, sort_keys=True) if rules else ""
        except (TypeError, ValueError):
            rule_text = rules or ""
        signals.append({
            "id": f"kalshi:{ticker}:{phase}", "time": _dashboard_time(sent_at),
            "contract": ticker, "direction": direction, "basis": "Kalshi",
            "priceUnit": "Kalshi YES", "precision": 3,
            "start": str(initial) if initial is not None else "",
            "target": str(target) if target is not None else "",
            "observed": str(observed) if observed is not None else "",
            "actual": actual, "official": str(official or "").upper(),
            "officialCorrect": ((direction == "UP") == (str(official).lower() == "yes")) if str(official).lower() in ("yes","no") else None,
            "quoteDirectionCorrect": (direction == actual) if actual else None,
            "version": version or "No registrada en el historial",
            "rules": rule_text or "Reglas no guardadas en este registro",
            "tag": "Momentum de la cotización YES; resultado oficial conservado por separado.",
            "status": status, "phase": phase, "origin": "bot",
        })

    feedback = db.execute("""SELECT id,ticker,phase,predicted_direction,actual_direction,
            issued_at,start_price,target_price,actual_price,evaluated_at,status,source,note,
            high_after_signal,low_after_signal,target_reached,bot_version,rules_snapshot
            FROM kalshi_prediction_feedback ORDER BY COALESCE(issued_at,evaluated_at,rowid) DESC
            LIMIT 2000""").fetchall()
    for row in feedback:
        (record_id,ticker,phase,predicted,actual_direction,issued_at,start_price,
         target_price,actual_price,evaluated_at,status,source,note,high,low,reached,
         version,rules) = row
        evaluated = status == "evaluated"
        signals.append({
            "id": f"btc-feedback:{record_id}", "time": _dashboard_time(issued_at or evaluated_at),
            "contract": ticker or "BTC/USD · revisión", "direction": predicted or "",
            "basis": "BTC/USD" if source == "bot_forecast" else "Reporte manual",
            "priceUnit": "BTC/USD", "precision": 2,
            "start": start_price or "", "target": target_price or "",
            "observed": actual_price or "",
            "actual": actual_direction if evaluated and actual_direction in ("UP","DOWN","FLAT") else "",
            "reportedActual": actual_direction if status == "reported" else "",
            "official": "", "btcDirectionCorrect": (predicted == actual_direction) if evaluated and actual_direction in ("UP","DOWN","FLAT") else None,
            "targetReached": bool(reached) if reached in (0,1) else None, "version": version or "No registrada en el historial",
            "rules": rules or (f"Fuente: {source}" if source else "Reglas no registradas"),
            "tag": " · ".join(part for part in [
                note or "",
                f"Máx. {high} / mín. {low}" if high or low else "",
                "Objetivo tocado" if reached == 1 else "Objetivo no observado" if reached == 0 else "",
            ] if part),
            "status": status, "phase": phase or "", "origin": "bot",
        })

    versions = [{
        "id": f"runtime:{BOT_VERSION}", "name": BOT_VERSION,
        "date": _dashboard_time(now), "rules": RULES_SNAPSHOT,
        "note": "Versión y reglas observadas por el proceso de Rafa al sincronizar.",
        "origin": "bot",
    }]
    model = db.execute("SELECT trained_at,samples,validation_score FROM adaptive_models WHERE name='btc_direction'").fetchone()
    if model:
        versions.append({
            "id": "adaptive-model:btc_direction", "name": "Modelo adaptativo BTC",
            "date": _dashboard_time(model[0]),
            "rules": f"Muestras: {model[1]} · validación balanceada: {float(model[2]):.3f}",
            "note": "Metadatos del modelo entrenado en el bot.", "origin": "bot",
        })
    signals.sort(key=lambda item: item.get("time") or "", reverse=True)
    return {"source": "rafa-bot", "generated_at": _dashboard_time(now),
            "signals": signals, "versions": versions,
            "patternAlerts": [{
                "time": _dashboard_time(sent_at), "combo": f"BTC {btc} · ETH {eth}",
                "btc": btc, "eth": eth, "samples": int(sample_count),
                "matches": int(matching_count), "accuracy": float(accuracy),
                "kind": "cross_combo_repeated_pattern"
            } for btc, eth, sample_count, matching_count, accuracy, sent_at in
                db.execute("""SELECT predicted_btc,predicted_eth,sample_count,
                    matching_count,accuracy,sent_at
                    FROM kalshi_combo_cross_pattern_alerts
                    ORDER BY sent_at DESC LIMIT 20""").fetchall()]}

def sync_dashboard(db, now, force=False):
    if not PANEL_URL or not PANEL_SECRET or not PANEL_SITES_AUTH:
        return
    previous = db.execute("SELECT value FROM telegram_state WHERE key='dashboard_sync_attempt'").fetchone()
    if not force and previous and now - float(previous[0]) < 60:
        return
    db.execute("""INSERT INTO telegram_state(key,value) VALUES ('dashboard_sync_attempt',?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (str(now),))
    db.commit()
    try:
        payload = dashboard_snapshot(db, now)
        max_payload_bytes = 256 * 1024
        payload_bytes = json.dumps(
            payload, ensure_ascii=True, separators=(",", ":")
        ).encode("utf-8")
        original_count = len(payload["signals"])
        while len(payload_bytes) > max_payload_bytes and payload["signals"]:
            remove_count = max(1, len(payload["signals"]) // 4)
            del payload["signals"][-remove_count:]
            payload_bytes = json.dumps(
                payload, ensure_ascii=True, separators=(",", ":")
            ).encode("utf-8")
        if len(payload_bytes) > max_payload_bytes:
            log.error(
                "Prediction panel metadata exceeds the %d-byte sync limit",
                max_payload_bytes,
            )
            return
        omitted_count = original_count - len(payload["signals"])
        response = http.post(
            PANEL_URL + "/api/sync", data=payload_bytes,
            headers={
                "Authorization": "Bearer " + PANEL_SECRET,
                "OAI-Sites-Authorization": "Bearer " + PANEL_SITES_AUTH,
                "Content-Type": "application/json",
            },
            timeout=15,
        )
        if response.status_code < 200 or response.status_code >= 300:
            log.warning("Prediction panel sync returned HTTP %s", response.status_code)
            return
        log.info(
            "Prediction panel sync completed: %d records, %d older records omitted, %d bytes",
            len(payload["signals"]), omitted_count, len(payload_bytes),
        )
    except (requests.RequestException, ValueError, sqlite3.Error):
        log.exception("Prediction panel sync failed")


def combo_history_summary(db, now, btc_direction, eth_direction):
    """Report smoothed leg rates and exact-pair joint outcomes."""
    rows = db.execute("""SELECT c.btc_direction,c.eth_direction,b.result,e.result
        FROM kalshi_combo_forecasts c
        JOIN kalshi_only_results b ON b.ticker=c.btc_ticker
        JOIN kalshi_only_results e ON e.ticker=c.eth_ticker
        WHERE c.issued_at<? AND c.combo_version=?
          AND b.result IN ('yes','no') AND e.result IN ('yes','no')
        ORDER BY c.issued_at DESC LIMIT 100""",
        (now, COMBO_RULE_VERSION)).fetchall()
    evaluated = []
    for btc_pred, eth_pred, btc_result, eth_result in rows:
        btc_actual = "UP" if btc_result == "yes" else "DOWN"
        eth_actual = "UP" if eth_result == "yes" else "DOWN"
        evaluated.append((
            btc_pred, eth_pred,
            btc_pred == btc_actual,
            eth_pred == eth_actual,
        ))

    def line(label, samples):
        if not samples:
            return f"{label}: reuniendo historial (n=0)"
        hits = sum(samples)
        n = len(samples)
        # Laplace smoothing avoids reporting 100% from one or two lucky outcomes.
        probability = (hits+1)/(n+2)
        quality = "preliminar" if n < 10 else "histórica"
        return f"{label}: {probability:.0%} {quality} ({hits}/{n}; n={n})"

    btc_samples = [btc_ok for bd, ed, btc_ok, eth_ok in evaluated
                   if bd == btc_direction]
    eth_samples = [eth_ok for bd, ed, btc_ok, eth_ok in evaluated
                   if ed == eth_direction]
    pair_samples = [btc_ok and eth_ok for bd, ed, btc_ok, eth_ok in evaluated
                    if bd == btc_direction and ed == eth_direction]
    global_samples = [btc_ok and eth_ok for _, _, btc_ok, eth_ok in evaluated]
    lines = [
        "📊 Historial validado del mismo algoritmo (incluye candidatos en sombra):",
        line(f"BTC {btc_direction}", btc_samples),
        line(f"ETH {eth_direction}", eth_samples),
    ]
    pair_label = f"Ambas ({btc_direction}+{eth_direction})"
    if len(pair_samples) >= 5:
        lines.append(line(pair_label, pair_samples))
    elif pair_samples:
        lines.append(line(pair_label, pair_samples) + " · muestra baja")
    elif global_samples:
        lines.append(
            f"{pair_label}: pocos casos exactos (n=0); "
            + line("base conjunta de todos los combos", global_samples))
    else:
        lines.append(f"{pair_label}: reuniendo historial (n=0)")
    return "\n".join(lines), sum(pair_samples), len(pair_samples)


def market_already_prices_direction_at_99(yes_mid, direction, remaining):
    """Only suppress a late forecast when Kalshi already prices its direction near 99%."""
    if remaining > 240:
        return False
    if direction == "UP":
        return yes_mid >= Decimal("0.99")
    if direction == "DOWN":
        return yes_mid <= Decimal("0.01")
    return False


def combo_leg(db, market, now, asset):
    """Analyze one combo leg from its Kalshi path, Kraken spot path, and combo-only history."""
    q = quote(market)
    if q is None:
        return None
    close_at = ts(market.get("close_time"))
    opened = ts(market.get("open_time"))
    if close_at is None or opened is None or close_at <= now or abs((close_at-opened)-900) > 60:
        return None

    mid = q[2]
    points = db.execute("""SELECT observed_at,yes_mid FROM kalshi_only_samples
        WHERE ticker=? AND observed_at>=? AND observed_at<=?
        ORDER BY observed_at""",
        (market["ticker"], max(opened, now-300), now)).fetchall()
    points = [(float(t), dec(value)) for t, value in points if dec(value) is not None]
    if len(points) < 4 or now-points[0][0] < 45:
        log.info("Combo %s leg waiting for at least 45 seconds of fresh Kalshi path: %s",
                 asset, market["ticker"])
        return None

    def prior_mid(age, max_lag):
        target_time = now-age
        candidates = [(t, value) for t, value in points if t <= target_time]
        if not candidates:
            return None
        observed, value = candidates[-1]
        return value if target_time-observed <= max_lag else None

    changes = {}
    for age, max_lag in ((60, 35), (180, 45), (300, 60)):
        reference = prior_mid(age, max_lag)
        changes[age] = float(mid-reference) if reference is not None else None
    if changes[60] is None and changes[180] is None:
        log.info("Combo %s leg waiting for a usable 60s or 180s Kalshi comparison: %s",
                 asset, market["ticker"])
        return None

    def clamp(value):
        return max(-1.0, min(1.0, value))

    market_parts = []
    for age, scale, weight in ((60, 0.035, 0.35),
                               (180, 0.060, 0.40),
                               (300, 0.090, 0.25)):
        if changes[age] is not None:
            market_parts.append((clamp(changes[age]/scale), weight))
    market_score = (sum(value*weight for value, weight in market_parts)
                    / sum(weight for _, weight in market_parts))

    first_mid = points[0][1]
    above_share = sum(value >= Decimal("0.50") for _, value in points)/len(points)
    crossings = sum((left[1] >= Decimal("0.50")) != (right[1] >= Decimal("0.50"))
                    for left, right in zip(points, points[1:]))
    path_score = (0.70*clamp(float(mid-first_mid)/0.08)
                  + 0.30*(2.0*above_share-1.0))
    path_score *= max(0.35, 1.0-min(0.65, crossings*0.08))

    # Kraken is an independent spot-market check for the same asset.
    spot_samples = kraken_samples if asset == "BTC" else eth_kraken_samples
    latest_spot = kraken_last_quote if asset == "BTC" else eth_kraken_last_quote
    spot_score = None
    if latest_spot is not None and now-latest_spot[0] <= 15:
        spot_parts = []
        for age, scale, weight in ((60, 0.0006, 0.35),
                                   (180, 0.0010, 0.40),
                                   (300, 0.0015, 0.25)):
            target_time = now-age
            prior = [(t, price) for t, price in spot_samples if t <= target_time]
            if not prior:
                continue
            observed, price = prior[-1]
            if target_time-observed > 25 or price <= 0:
                continue
            change_pct = float((latest_spot[1]-price)/price)
            spot_parts.append((clamp(change_pct/scale), weight))
        if spot_parts:
            spot_score = (sum(value*weight for value, weight in spot_parts)
                          / sum(weight for _, weight in spot_parts))

    # Broader official outcomes are asset-specific; no individual BTC signal is read.
    cycle = cycle_pattern_summary(db, asset, now)
    cycle_score = ((cycle["up"]-cycle["down"])/cycle["completed"]
                   if cycle["completed"] else None)

    # Calibrate only from earlier forecasts made by this combo engine version.
    prefix = "btc" if asset == "BTC" else "eth"
    ticker_column = prefix + "_ticker"
    direction_column = prefix + "_direction"
    history = db.execute(f"""SELECT c.{direction_column},
            CASE WHEN r.result='yes' THEN 'UP' ELSE 'DOWN' END
        FROM kalshi_combo_forecasts c
        JOIN kalshi_only_results r ON r.ticker=c.{ticker_column}
        WHERE c.combo_version=? AND c.issued_at<?
          AND r.result IN ('yes','no')
        ORDER BY c.issued_at DESC LIMIT 100""",
        (COMBO_RULE_VERSION, now)).fetchall()
    rates = {}
    for direction_name in ("UP", "DOWN"):
        correct = [predicted == actual for predicted, actual in history
                   if predicted == direction_name]
        if len(correct) >= 3:
            rates[direction_name] = (sum(correct)+1)/(len(correct)+2)
    calibration_score = (rates["UP"]-rates["DOWN"]
                         if "UP" in rates and "DOWN" in rates else None)

    # Load persistent, bounded weights learned only from this asset's combo results.
    weights = combo_weights_for_asset(db, asset)
    level_score = clamp((float(mid)-0.50)/0.25)
    components = {
        "market": market_score, "path": path_score, "level": level_score,
        "spot": spot_score or 0.0, "cycles": clamp(cycle_score) if cycle_score is not None else 0.0,
        "calibration": clamp(calibration_score) if calibration_score is not None else 0.0,
    }
    score = sum(weights[name]*components[name] for name in COMBO_DEFAULT_WEIGHTS)
    market_direction = "UP" if mid >= Decimal("0.50") else "DOWN"
    market_probability = mid if market_direction == "UP" else Decimal("1")-mid
    model_direction = "UP" if score > 0 else "DOWN"
    quote_direction = "UP" if market_score >= 0 else "DOWN"
    if asset == "BTC":
        # Settlement direction follows Kalshi's favorite; combo features only
        # provide context for price projections.
        direction = market_direction
        log.info("BTC combo settlement direction follows Kalshi: %s %.1f%%; "
                 "independent combo score=%+.3f",
                 direction, float(market_probability*100), score)
    else:
        # Keep the ETH-specific score as an independent settlement forecast.
        # A strong Kalshi favorite takes precedence; quote movement is projected
        # separately from recent YES-price momentum.
        if abs(score) < 0.08 and market_probability < COMBO_MIN_MARKET_PROBABILITY:
            log.info("Combo %s leg held for mixed/flat Kalshi and Kraken evidence: %s score=%+.3f",
                     asset, market["ticker"], score)
            return None
        direction = (market_direction
                     if market_probability >= COMBO_MIN_MARKET_PROBABILITY
                     else model_direction)
        if direction != model_direction:
            log.info("ETH Kalshi favorite %s %.1f%% overrides independent settlement model %s; "
                     "recent YES quote momentum is %s",
                     direction, float(market_probability*100), model_direction, quote_direction)

    horizon_seconds = min(max(0.0, close_at-now), 300.0)
    if horizon_seconds <= 0:
        return None
    volume = dec(market.get("volume_24h_fp")) or dec(market.get("volume_24h")) or Decimal(0)
    if asset == "BTC":
        projection = kraken_close_projection(now, horizon_seconds)
        if projection is not None:
            start, raw_projected = projection
            move = abs(raw_projected-start)
            raw_target = start+move if direction == "UP" else start-move
            first = kraken_nearest_level_projection(now, direction, (start, raw_target))
            if first is None or first[1] == start:
                first = (start, raw_target)
            target = first[1]
            projected = raw_target
            move_amount = abs(target-start)
            eta_seconds = horizon_seconds
            symbol = "BTC/USD · Kraken"
        else:
            start = target = projected = move_amount = eta_seconds = None
            symbol = "BTC/USD · Kraken sin trayectoria suficiente"
        price_unit = "USD"
    else:
        move_reference = next((changes[age] for age in (300, 180, 60)
                               if changes[age] is not None), None)
        if move_reference is None or move_reference == 0:
            return None
        move = abs(Decimal(str(move_reference)))
        projected = mid + (move*Decimal(str(horizon_seconds))/Decimal("300")
                           if quote_direction == "UP"
                           else -move*Decimal(str(horizon_seconds))/Decimal("300"))
        projected = min(Decimal("0.99"), max(Decimal("0.01"), projected))
        start = mid.quantize(Decimal("0.001"))
        projected = projected.quantize(Decimal("0.001"))
        target = projected
        move_amount = abs(target-start)
        if move_amount == 0:
            return None
        eta_seconds = horizon_seconds
        symbol = "ETH · Kalshi YES"
        price_unit = "YES"

    basis = (
        f"Combo-only {asset}: score={score:+.3f}; "
        f"YES Δ60/180/300s={changes[60]}/{changes[180]}/{changes[300]}; "
        f"Kraken score={spot_score if spot_score is not None else 'n/d'}; "
        f"path={path_score:+.3f}, cruces50¢={crossings}, "
        f"ciclos={cycle['completed']}, calibración_combo_n={len(history)}"
    )
    return {
        "asset": asset, "ticker": market["ticker"], "direction": direction,
        "model_direction": model_direction, "quote_direction": quote_direction,
        "start": start, "target": target, "projected": projected,
        "move_amount": move_amount, "eta_seconds": eta_seconds,
        "projection_horizon_seconds": horizon_seconds, "yes_mid": mid,
        "market_probability": market_probability,
        "volume": volume, "symbol": symbol, "price_unit": price_unit,
        "model_features": None, "learning_basis": basis,
        "cycle_summary": cycle["summary"], "combo_score": score,
        "components": components, "weights_used": weights,
        "kraken_price": latest_spot[1] if latest_spot is not None else None,
        "kraken_score": spot_score,
    }

def ensure_combo_btc_direction_trial_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_btc_direction_trial (
        combo_key TEXT PRIMARY KEY,
        ticker TEXT NOT NULL,
        issued_at REAL NOT NULL,
        active_direction TEXT NOT NULL,
        prior_direction TEXT,
        model_score REAL NOT NULL,
        actual_direction TEXT,
        active_correct INTEGER,
        prior_correct INTEGER,
        evaluated_at REAL
    )""")

def combo_btc_direction_trial_summary(db):
    """Score the inverted BTC rule version against official Kalshi settlements."""
    rows = db.execute("""SELECT c.btc_direction,r.result
        FROM kalshi_combo_forecasts c
        JOIN kalshi_only_results r ON r.ticker=c.btc_ticker
        WHERE c.combo_version=? AND c.alert_sent=1
          AND c.btc_direction IN ('UP','DOWN') AND r.result IN ('yes','no')
        ORDER BY c.issued_at""", (COMBO_RULE_VERSION,)).fetchall()
    if not rows:
        return None
    hits = sum((direction == "UP") == (result == "yes")
               for direction, result in rows)
    return (f"🧪 Prueba inversión BTC: {hits}/{len(rows)} "
            f"direcciones acertadas ({hits/len(rows):.0%}) en esta versión.")

def record_combo_candidate(db, combo_key, btc_leg, eth_leg, now, close_at, alert_sent):
    ensure_combo_learning_tables(db)
    record_combo_leg_features(db, combo_key, btc_leg, now)
    record_combo_leg_features(db, combo_key, eth_leg, now)
    db.execute("""INSERT OR IGNORE INTO kalshi_combo_forecasts
        (combo_key,btc_ticker,eth_ticker,issued_at,close_at,
         btc_direction,eth_direction,alert_sent,combo_version)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (combo_key, btc_leg["ticker"], eth_leg["ticker"], now, close_at,
         btc_leg["direction"], eth_leg["direction"], int(alert_sent),
         COMBO_RULE_VERSION))


# Prospective comparison, isolated from Telegram alerts and all paper/live engines.
COMBO_SHADOW_CAP = Decimal("1.50")
COMBO_SHADOW_ROUNDING = Decimal("0.0001")
_combo_quote_shadow_ready = False

def combo_quote_shadow_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_combo_quote_shadow_v1 (
        combo_key TEXT PRIMARY KEY, accepted_at REAL NOT NULL, close_at REAL NOT NULL,
        next_minute REAL NOT NULL, btc TEXT NOT NULL, eth TEXT NOT NULL,
        immediate TEXT NOT NULL, delayed TEXT, settled TEXT
    )""")

def combo_quote_shadow_snapshot(legs, clock, close_at):
    if clock >= close_at:
        return {"at": clock, "reason": "closed"}
    quotes = []
    for ticker, direction in legs:
        if direction not in ("UP", "DOWN"):
            return {"at": clock, "legs": quotes, "reason": "invalid_direction"}
        entry = market_feed._book(ticker)
        if entry is None or not 0 <= clock-entry[2] <= 5:
            return {"at": clock, "legs": quotes, "reason": "missing_fresh_book", "ticker": ticker}
        book, source, seen = entry
        ladder = ladders(book, direction)
        if not ladder:
            return {"at": clock, "legs": quotes, "reason": "invalid_book", "ticker": ticker}
        bids, asks = ladder
        ask, size = asks[0]
        quotes.append({"ticker": ticker, "direction": direction, "bid": str(bids[0][0]),
                       "ask": str(ask), "size": str(size), "source": source, "seen": seen})
    if any(Decimal(q["size"]) < 1 for q in quotes):
        return {"at": clock, "legs": quotes, "reason": "less_than_one_contract"}
    if abs(quotes[0]["seen"]-quotes[1]["seen"]) > 3:
        return {"at": clock, "legs": quotes, "reason": "books_not_aligned"}
    price = Decimal(0)
    fee = Decimal(0)
    for q in quotes:
        p = Decimal(q["ask"])
        model = (Decimal(".07")*p*(1-p)).quantize(Decimal(".000001"), rounding=ROUND_CEILING)
        fee += (p+model).quantize(COMBO_SHADOW_ROUNDING, rounding=ROUND_CEILING)-p
        price += p
    return {"at": clock, "legs": quotes, "price": str(price), "fee": str(fee),
            "cap_eligible": price <= COMBO_SHADOW_CAP}

def combo_quote_shadow_register(db, key, btc_leg, eth_leg, accepted_at, close_at):
    combo_quote_shadow_schema(db)
    btc = [btc_leg["ticker"], btc_leg["direction"]]
    eth = [eth_leg["ticker"], eth_leg["direction"]]
    quote_pair = combo_quote_shadow_snapshot([btc, eth], accepted_at, close_at)
    change = db.execute("""INSERT OR IGNORE INTO rafa_combo_quote_shadow_v1
        (combo_key,accepted_at,close_at,next_minute,btc,eth,immediate)
        VALUES(?,?,?,?,?,?,?)""",
        (key, accepted_at, close_at, (math.floor(accepted_at/60)+1)*60,
         json.dumps(btc), json.dumps(eth), json.dumps(quote_pair, separators=(",",":"))))
    if change.rowcount == 1:
        log.info("COMBO_COST_OBSERVED %s", json.dumps({"key": key, **quote_pair}, separators=(",",":")))

def combo_quote_shadow_tick(db, clock):
    global _combo_quote_shadow_ready
    combo_quote_shadow_schema(db)
    if not _combo_quote_shadow_ready:
        log.info("COMBO_COST_SHADOW active v1 · cap $1.50 sum of both asks · no orders")
        _combo_quote_shadow_ready = True
    for key, close_at, due, btc, eth in db.execute("""SELECT combo_key,close_at,next_minute,btc,eth
            FROM rafa_combo_quote_shadow_v1 WHERE delayed IS NULL AND next_minute<=?
            ORDER BY next_minute LIMIT 30""", (clock,)).fetchall():
        mark = ({"at":clock,"reason":"next_minute_window_missed"}
                if clock>due+12 else
                combo_quote_shadow_snapshot([json.loads(btc),json.loads(eth)], clock,close_at))
        db.execute("UPDATE rafa_combo_quote_shadow_v1 SET delayed=? WHERE combo_key=? AND delayed IS NULL",
                   (json.dumps(mark,separators=(",",":")),key))
    pending = db.execute("""SELECT s.combo_key,s.accepted_at,s.btc,s.eth,s.immediate,s.delayed,
            b.result,e.result FROM rafa_combo_quote_shadow_v1 s
            JOIN kalshi_only_results b ON b.ticker=substr(s.combo_key,1,instr(s.combo_key,'|')-1)
            JOIN kalshi_only_results e ON e.ticker=substr(s.combo_key,instr(s.combo_key,'|')+1)
            WHERE s.settled IS NULL AND s.close_at<=? AND s.delayed IS NOT NULL
            AND b.result IN ('yes','no') AND e.result IN ('yes','no') LIMIT 30""",(clock,)).fetchall()
    for key, accepted, btc, eth, immediate, delayed, b, e in pending:
        payout = Decimal(int((json.loads(btc)[1]=="UP") == (b=="yes")) +
                         int((json.loads(eth)[1]=="UP") == (e=="yes")))
        report = {"key":key,"accepted_at":accepted,"payout":int(payout),"btc_result":b,"eth_result":e}
        for label, raw in (("immediate",immediate),("delayed",delayed)):
            snapshot = json.loads(raw)
            if "reason" in snapshot:
                report[label] = {"reason":snapshot["reason"]}
            else:
                report[label] = {"price":snapshot["price"],"fee":snapshot["fee"],
                    "net":str(payout-Decimal(snapshot["price"])-Decimal(snapshot["fee"])),
                    "cap_eligible":snapshot["cap_eligible"]}
        serialized = json.dumps(report,separators=(",",":"))
        if db.execute("UPDATE rafa_combo_quote_shadow_v1 SET settled=? WHERE combo_key=? AND settled IS NULL",
                      (serialized,key)).rowcount == 1:
            log.info("COMBO_COST_SETTLED %s",serialized)



# Suppress only repeats confirmed by this Telegram bot's own settlements.
# Keep these two alert families independent; leave notices and prior records intact.
_loss_guard_seen = set()

def _loss_guard_confirmed(rows):
    by_id = {}
    for key, issued, hit in rows:
        if hit in (0, 1):
            by_id[key] = (float(issued), int(hit))
    cases = sorted(by_id.values())
    if len(cases) < 6:
        return False
    days = {}
    for issued, hit in cases:
        day = datetime.fromtimestamp(issued, ZoneInfo("America/Chicago")).date()
        days.setdefault(day, []).append(hit)
    if len(days) < 3:
        return False
    latest = days[max(days)]
    older = [hit for day, group in days.items() if day != max(days) for hit in group]
    # Require repeated failures and no recovery in the latest independent day.
    miss = len(cases) - sum(hit for _, hit in cases)
    return (miss * 3 >= len(cases) * 2 and len(latest) >= 2
            and sum(latest) == 0 and len(older) - sum(older) > sum(older))

def _loss_guard_note(family, ticker, signature, rows):
    key = (family, ticker, signature)
    if key in _loss_guard_seen:
        return
    if len(_loss_guard_seen) >= 1024:
        _loss_guard_seen.clear()
    _loss_guard_seen.add(key)
    log.info("RAFA_LOSS_GUARD suppressed %s %s signature=%s cases=%s",
             family, ticker, signature, len(rows))

# Approval is based on the same strategy, version, directional pattern and
# official outcomes. Unsent observations never count as delivered alerts.
_TG_WIN_WINDOW = 21*86400
_TG_WIN_TZ = ZoneInfo("America/Chicago")

def _tg_win_init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_tg_win_observations_v1(
        family TEXT NOT NULL, key TEXT NOT NULL, signature TEXT NOT NULL, issued REAL NOT NULL,
        close_at REAL NOT NULL, btc_ticker TEXT NOT NULL, btc_direction TEXT NOT NULL,
        eth_ticker TEXT, eth_direction TEXT,
        PRIMARY KEY(family,key))""")
    db.execute("""CREATE INDEX IF NOT EXISTS rafa_tg_win_observations_v1_lookup
        ON rafa_tg_win_observations_v1(family,signature,issued)""")

def _tg_win_stats(rows):
    unique = {}
    for key, issued, hit in rows:
        if hit in (0,1):
            unique[key] = (float(issued),int(hit))
    cases = sorted(unique.values())[-60:]
    days = {}
    for issued, hit in cases:
        day = datetime.fromtimestamp(issued,_TG_WIN_TZ).date()
        days.setdefault(day,[]).append(hit)
    n, wins = len(cases),sum(hit for _,hit in cases)
    if n<12 or len(days)<3 or sum(any(h) for h in days.values())<2:
        return False, wins, n, "faltan apariciones ganadoras independientes"
    order=sorted(days)
    split=order[len(order)*2//3]
    older=[h for day,x in days.items() if day<split for h in x]
    later=[h for day,x in days.items() if day>=split for h in x]
    passed=(len(older)>=6 and len(later)>=4 and 3*sum(older)>=2*len(older)
            and 3*sum(later)>=2*len(later))
    return passed,wins,n,"validado" if passed else "la estrategia no repite acierto en ambos tramos"

# Contextual terminal Q-learning: the state is the existing exact strategy
# signature (including direction, features, family and strategy version).
# Outcomes are official settlement accuracy, not dollars, and are stored by
# the existing memory. Replay after restart is deterministic and bounded.
_TG_Q_VERSION = "tg-q-terminal-v1"
def _tg_q_stats(rows, now):
    unique = {}
    for key, issued, hit in rows:
        if hit not in (0, 1):
            continue
        issued = float(issued)
        if not math.isfinite(issued) or not now-_TG_WIN_WINDOW <= issued < now:
            continue
        if key in unique and unique[key][1] != int(hit):
            # A contradictory duplicate is not reliable evidence.
            unique[key] = (issued, None)
        elif key not in unique or unique[key][1] is not None:
            unique[key] = (issued, int(hit))
    cases = sorted((t,str(key),h) for key,(t,h) in unique.items() if h is not None)[-32:]
    q = 0.0
    for _, _, hit in cases:
        reward = 1.0 if hit else -1.25
        q += 0.12 * (reward-q)  # terminal Q update, gamma=0
    recent = cases[-12:]
    n = len(recent)
    hits = sum(hit for _,_,hit in recent)
    days = len({datetime.fromtimestamp(t,_TG_WIN_TZ).date() for t,_,_ in recent})
    enough = n >= 8 and days >= 3
    blocked = enough and n-hits >= 5 and hits/n <= .375 and q < -.25
    proven = enough and hits/n >= 2/3 and q > .20
    return {"q":round(q,4),"n":n,"hits":hits,"days":days,
            "status":"BLOCKED" if blocked else "PROVEN" if proven else "OBSERVE",
            "blocked":blocked}

def _tg_q_verdict(rows,family,key,now):
    # Q is an additional live veto, never a bypass of the established winner
    # gate or repeated-loss guard. One failed prediction cannot cause a veto.
    prior = _tg_win_stats(rows)
    try:
        q = _tg_q_stats(rows,now)
        allowed = prior[0] and not q["blocked"]
        log.info("RAFA_Q_LEARNING %s %s %s q=%.4f hits=%d/%d days=%d gate=%s",
                 family,key,q["status"],q["q"],q["hits"],q["n"],q["days"],
                 "ALLOW" if allowed else "HOLD")
        if q["blocked"]:
            return False,prior[1],prior[2],"Q-Learning: pérdidas repetidas recientes del mismo patrón"
    except (TypeError,ValueError,OverflowError,OSError):
        log.exception("RAFA_Q_LEARNING history invalid; prior winner gate unchanged")
    return prior

def _tg_win_seen(db,family,key):
    try:
        _tg_win_init(db)
        return db.execute("SELECT 1 FROM rafa_tg_win_observations_v1 WHERE family=? AND key=?",
                          (family,key)).fetchone() is not None
    except sqlite3.Error:
        return False

def _tg_win_hold(db,family,key,signature,now,close,btc_ticker,btc_direction,eth_ticker=None,eth_direction=None,result=None):
    try:
        _tg_win_init(db)
        changed=db.execute("""INSERT OR IGNORE INTO rafa_tg_win_observations_v1
           VALUES(?,?,?,?,?,?,?,?,?)""",(family,key,signature,now,close,btc_ticker,btc_direction,eth_ticker,eth_direction)).rowcount
        if changed:
            _,wins,n,reason=result or (False,0,0,"historial no validado")
            log.info("RAFA_WIN_GATE shadow %s %s: %s (%s/%s); no se envió",family,key,reason,wins,n)
        return True
    except sqlite3.Error:
        log.exception("RAFA_WIN_GATE no pudo guardar candidato %s; no se envió",family)
        return False

def _tg_win_shadow_rows(db,family,key,signature,now):
    _tg_win_init(db)
    return db.execute("""SELECT a.key,a.issued,
       CASE WHEN (CASE WHEN lower(b.result)='yes' THEN 'UP' ELSE 'DOWN' END)=a.btc_direction
         AND (a.eth_ticker IS NULL OR
         (CASE WHEN lower(e.result)='yes' THEN 'UP' ELSE 'DOWN' END)=a.eth_direction)
       THEN 1 ELSE 0 END
       FROM rafa_tg_win_observations_v1 a
       JOIN kalshi_only_results b ON b.ticker=a.btc_ticker
       LEFT JOIN kalshi_only_results e ON e.ticker=a.eth_ticker
       WHERE a.family=? AND a.signature=? AND a.key<>?
       AND a.issued>=? AND a.issued<? AND a.close_at<=? AND b.observed_at<=?
       AND lower(b.result) IN ('yes','no') AND (a.eth_ticker IS NULL OR
         (e.observed_at<=? AND lower(e.result) IN ('yes','no')))""",
       (family,signature,key,now-_TG_WIN_WINDOW,now,now,now,now)).fetchall()

def _tg_mid_winner(db,ticker,sig,signature,now):
    try:
        _tg_mid_guard_init(db)
        sent = db.execute("""SELECT a.ticker,a.issued,
           CASE WHEN (CASE WHEN lower(r.result)='yes' THEN 'UP' ELSE 'DOWN' END)=a.direction THEN 1 ELSE 0 END
           FROM rafa_mid_signal_patterns_v1 a JOIN kalshi_only_results r ON r.ticker=a.ticker
           WHERE a.version=? AND a.sig=? AND a.ticker<>? AND a.issued>=? AND a.issued<?
           AND r.observed_at<=? AND lower(r.result) IN ('yes','no')""",
           (BOT_VERSION,sig,ticker,now-_TG_WIN_WINDOW,now,now)).fetchall()
        return _tg_q_verdict([*_tg_win_shadow_rows(db,"MID_5M",ticker,signature,now),*sent],"MID_5M",ticker,now)
    except (sqlite3.Error,ValueError,TypeError):
        log.exception("RAFA_WIN_GATE MID history unavailable")
        return False,0,0,"historial no verificable"

def _tg_combo_winner_key(btc,eth):
    try:
        if not all(isinstance(x.get("components"),dict) and x.get("weights_used") and
                   all(x["components"].get(k) is not None for k in ("level","market","spot"))
                   for x in (btc,eth)):
            return None
        sig=tuple(_combo_pattern_signature(x["asset"],x["direction"],x["components"]) for x in (btc,eth))
        weights=tuple(json.dumps(x["weights_used"],separators=(",",":"),sort_keys=True) for x in (btc,eth))
        return json.dumps([COMBO_RULE_VERSION,*sig,*weights],separators=(",",":")),sig,weights
    except (KeyError,TypeError,ValueError):
        return None

def _tg_combo_winner(db,key,match,now):
    if match is None:return False,0,0,"estrategia sin huella exacta"
    signature,sig,weights=match
    try:
        sent=db.execute("""SELECT a.combo_key,a.issued_at,(a.is_correct=1 AND b.is_correct=1)
            FROM kalshi_combo_leg_outcomes a
            JOIN kalshi_combo_leg_outcomes b ON a.combo_key=b.combo_key AND b.asset='ETH'
            JOIN kalshi_combo_forecasts f ON f.combo_key=a.combo_key
            WHERE a.asset='BTC' AND a.combo_version=? AND b.combo_version=?
            AND a.pattern_key=? AND b.pattern_key=? AND a.weights_json=? AND b.weights_json=?
            AND f.alert_sent=1 AND a.combo_key<>? AND a.issued_at>=? AND a.issued_at<?
            AND a.recorded_at<=? AND b.recorded_at<=? AND f.close_at<=?""",
            (COMBO_RULE_VERSION,COMBO_RULE_VERSION,*sig,*weights,key,now-_TG_WIN_WINDOW,now,now,now,now)).fetchall()
        return _tg_q_verdict([*_tg_win_shadow_rows(db,"COMBO",key,signature,now),*sent],"COMBO",key,now)
    except (sqlite3.Error,ValueError,TypeError):
        log.exception("RAFA_WIN_GATE combo history unavailable")
        return False,0,0,"historial no verificable"


def _tg_mid_key(direction, market, path, recent, flow, history, candle, learned, remaining):
    # Tuple of the actual input votes of the MID_5M score; not a direction-only block.
    def mark(v):
        return -1 if v < -.15 else 1 if v > .15 else 0
    return json.dumps([direction, int(remaining)//60,
        *[mark(x) for x in (market, path, recent, flow, history, candle, learned)]],
        separators=(",", ":"))

def _tg_mid_guard_init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS rafa_mid_signal_patterns_v1
        (ticker TEXT PRIMARY KEY, sig TEXT NOT NULL, version TEXT NOT NULL,
         issued REAL NOT NULL, direction TEXT NOT NULL)""")
    db.execute("""CREATE INDEX IF NOT EXISTS rafa_mid_signal_patterns_v1_lookup
        ON rafa_mid_signal_patterns_v1(version,sig,issued)""")

def _tg_mid_repeated_loss(db, ticker, signature, now):
    try:
        _tg_mid_guard_init(db)
        rows = db.execute("""SELECT a.ticker,a.issued,
                CASE WHEN (lower(r.result)='yes' AND a.direction='UP')
                       OR (lower(r.result)='no' AND a.direction='DOWN') THEN 1 ELSE 0 END
            FROM rafa_mid_signal_patterns_v1 a JOIN kalshi_only_results r ON r.ticker=a.ticker
            WHERE a.version=? AND a.sig=? AND a.ticker<>? AND a.issued>=? AND a.issued<?
            AND r.observed_at<=? AND lower(r.result) IN ('yes','no')
            ORDER BY a.issued""",
            (BOT_VERSION,signature,ticker,now-21*86400,now,now)).fetchall()
        if _loss_guard_confirmed(rows):
            _loss_guard_note("BTC MID_5M",ticker,signature,rows)
            return True
    except (sqlite3.Error, TypeError, ValueError):
        log.exception("RAFA_LOSS_GUARD BTC history unavailable; alerts unchanged")
    return False

def _tg_combo_repeated_loss(db, key, btc, eth, now):
    try:
        legs = (btc,eth)
        if not all(isinstance(x.get("components"),dict) and
                   all(x["components"].get(k) is not None for k in ("level","market","spot"))
                   and x.get("weights_used") for x in legs):
            return False
        sig = [_combo_pattern_signature(x["asset"],x["direction"],x["components"]) for x in legs]
        weights = [json.dumps(x["weights_used"],separators=(",", ":"),sort_keys=True) for x in legs]
        rows = db.execute("""SELECT a.combo_key,a.issued_at,(a.is_correct=1 AND b.is_correct=1)
            FROM kalshi_combo_leg_outcomes a
            JOIN kalshi_combo_leg_outcomes b ON a.combo_key=b.combo_key AND b.asset='ETH'
            JOIN kalshi_combo_forecasts f ON f.combo_key=a.combo_key
            WHERE a.asset='BTC' AND a.combo_version=? AND b.combo_version=?
            AND a.pattern_key=? AND b.pattern_key=? AND a.weights_json=? AND b.weights_json=?
            AND f.alert_sent=1 AND a.combo_key<>? AND a.issued_at>=? AND a.issued_at<?
            AND a.recorded_at<=? AND b.recorded_at<=? AND f.close_at<=?
            ORDER BY a.issued_at""",
            (COMBO_RULE_VERSION,COMBO_RULE_VERSION,*sig,*weights,key,now-21*86400,now,now,now,now)).fetchall()
        if _loss_guard_confirmed(rows):
            _loss_guard_note("COMBO",key," + ".join(sig),rows)
            return True
    except (sqlite3.Error, TypeError, ValueError, KeyError):
        log.exception("RAFA_LOSS_GUARD combo history unavailable; alerts unchanged")
    return False

def send_btc_eth_combo(db, btc_market, eth_market, now):
    btc_close, eth_close = ts(btc_market.get("close_time")), ts(eth_market.get("close_time"))
    if btc_close is None or eth_close is None or abs(btc_close-eth_close) > 2:
        return
    remaining = btc_close-now
    if not (0 < remaining <= COMBO_WINDOW_SECONDS):
        return
    ensure_combo_forecast_table(db)
    if COMBO_BTC_DIRECTION_TRIAL_ENABLED:
        ensure_combo_btc_direction_trial_table(db)
    btc_leg = combo_leg(db, btc_market, now, "BTC")
    eth_leg = combo_leg(db, eth_market, now, "ETH")
    if btc_leg is None or eth_leg is None:
        return
    combo_key = btc_leg["ticker"] + "|" + eth_leg["ticker"]
    ensure_combo_forecast_table(db)
    if db.execute("SELECT 1 FROM kalshi_combo_forecasts WHERE combo_key=?",
                  (combo_key,)).fetchone():
        return
    btc_market_probability = (btc_leg["yes_mid"] if btc_leg["direction"] == "UP"
                              else Decimal("1")-btc_leg["yes_mid"])
    eth_market_probability = (eth_leg["yes_mid"] if eth_leg["direction"] == "UP"
                              else Decimal("1")-eth_leg["yes_mid"])
    if (COMBO_QUALITY_FILTERS_ENABLED and
            (btc_market_probability < COMBO_MIN_MARKET_PROBABILITY
             or eth_market_probability < COMBO_MIN_MARKET_PROBABILITY)):
        record_combo_candidate(db, combo_key, btc_leg, eth_leg, now, btc_close, False)
        log.info(
            "Combo shadowed: Kalshi odds disagree with direction or are below %.0f%% "
            "(BTC=%.1f%%, ETH=%.1f%%)",
            float(COMBO_MIN_MARKET_PROBABILITY*100),
            float(btc_market_probability*100), float(eth_market_probability*100))
        return
    # Calibrate only against candidates from this exact combo algorithm version.
    probability_stats, pair_hits, pair_n = combo_history_summary(
        db, now, btc_leg["direction"], eth_leg["direction"])
    pair_accuracy = pair_hits / pair_n if pair_n else 0.0
    log.info("Internal combo calibration: %s", probability_stats.replace("\n", " | "))
    if (COMBO_QUALITY_FILTERS_ENABLED and
            (pair_n < COMBO_MIN_SETTLED or pair_accuracy < COMBO_MIN_JOINT_ACCURACY)):
        record_combo_candidate(db, combo_key, btc_leg, eth_leg, now, btc_close, False)
        log.info(
            "Combo alert suppressed; shadow candidate retained: %s joint=%d/%d "
            "(%.1f%%), minimum=%d outcomes and %.1f%% accuracy",
            combo_key, pair_hits, pair_n, pair_accuracy*100,
            COMBO_MIN_SETTLED, COMBO_MIN_JOINT_ACCURACY*100)
        return
    if _tg_win_seen(db,"COMBO",combo_key):
        return
    match=_tg_combo_winner_key(btc_leg,eth_leg)
    losing=_tg_combo_repeated_loss(db,combo_key,btc_leg,eth_leg,now)
    verdict=_tg_combo_winner(db,combo_key,match,now)
    if losing or not verdict[0]:
        if losing:
            verdict=(False,verdict[1],verdict[2],"pérdidas repetidas en alertas propias")
        if match is not None:
            _tg_win_hold(db,"COMBO",combo_key,match[0],now,btc_close,
                         btc_leg["ticker"],btc_leg["direction"],eth_leg["ticker"],eth_leg["direction"],verdict)
        return
    btc_move_label = "Subida" if btc_leg["direction"] == "UP" else "Bajada"
    eth_move_label = "Subida" if eth_leg["direction"] == "UP" else "Bajada"
    eth_eta = max(0, int(eth_leg["eta_seconds"]))
    eth_eta_label = f"{eth_eta//60:02d}:{eth_eta%60:02d}"
    projection_horizon = min(max(0, int(remaining)), 300)
    projection_horizon_label = f"{projection_horizon//60:02d}:{projection_horizon%60:02d}"
    btc_up_pct = int((btc_leg["yes_mid"] * 100).to_integral_value(rounding=ROUND_HALF_UP))
    eth_up_pct = int((eth_leg["yes_mid"] * 100).to_integral_value(rounding=ROUND_HALF_UP))
    btc_odds_line = (
        f"Probabilidades Kalshi al momento: UP {btc_up_pct}% · DOWN {100-btc_up_pct}%\n"
    )
    eth_odds_line = (
        f"Probabilidades Kalshi al momento: UP {eth_up_pct}% · DOWN {100-eth_up_pct}%\n"
    )
    eth_sign = "+" if eth_leg.get("quote_direction", eth_leg["direction"]) == "UP" else "-"
    eth_model_line = (
        f"Modelo independiente ETH al cierre: {direction_label(eth_leg['model_direction'])}\n"
        if eth_leg.get("model_direction") not in (None, eth_leg["direction"]) else ""
    )
    if btc_leg["start"] is None:
        btc_price = (f"Precio actual Kraken BTC/USD: USD {btc_leg['kraken_price']:,.2f}."
                     if btc_leg.get("kraken_price") is not None
                     else "Precio BTC/USD de Kraken: reuniendo cotización.")
        btc_block = (
            "₿ BTC — KALSHI + CONFIRMACIÓN KRAKEN\n"
            f"Dirección prevista: {direction_label(btc_leg['direction'])}\n"
            f"Probabilidad mayor Kalshi: {btc_leg['market_probability']:.0%}\n"
            f"{btc_odds_line}"
            f"{btc_price} Proyección: reuniendo trayectoria.\n\n"
        )
    else:
        btc_sign = "+" if btc_leg["direction"] == "UP" else "-"
        btc_eta = max(0, int(btc_leg["eta_seconds"]))
        btc_eta_label = f"{btc_eta//60:02d}:{btc_eta%60:02d}"
        btc_block = (
            "₿ BTC — PRECIO Y CONFIRMACIÓN KRAKEN\n"
            f"Dirección prevista: {direction_label(btc_leg['direction'])}\n"
            f"Probabilidad de la dirección de prueba Kalshi: {btc_leg['market_probability']:.0%}\n"
            f"{btc_odds_line}"
            f"Precio BTC de referencia: USD {btc_leg['start']:,.2f}\n"
            f"Movimiento estimado hasta el primer objetivo: {btc_sign}USD {btc_leg['move_amount']:,.2f}\n"
            f"Primer objetivo BTC: USD {btc_leg['target']:,.2f}\n"
            f"Precio BTC proyectado al horizonte: USD {btc_leg['projected']:,.2f}\n"
            f"Tiempo estimado hasta el primer objetivo: {btc_eta_label}\n\n"
        )
    eth_kraken_line = (
        f"🌐 Kraken ETH/USD de confirmación: USD {eth_leg['kraken_price']:,.2f}\n"
        if eth_leg.get("kraken_price") is not None else ""
    )
    message = (
        "🧩 COMBO BTC + ETH · ÚLTIMOS 3 MIN\n"
        f"⏳ Horizonte común de proyección: {projection_horizon_label}\n\n"
        f"{btc_block}"
        "◆ ETH — CONTRATO KALSHI YES\n"
        f"{eth_kraken_line}"
        f"Dirección prevista al cierre: {direction_label(eth_leg['direction'])}\n"
        f"{eth_model_line}"
        f"Tendencia reciente de la cotización YES: {direction_label(eth_leg.get('quote_direction', eth_leg['direction']))}\n"
        f"{eth_odds_line}"
        f"Cotización YES actual: USD {eth_leg['start']:.3f} por contrato\n"
        f"Movimiento estimado de YES: {eth_sign}USD {eth_leg['move_amount']:.3f} por contrato\n"
        f"Cotización YES proyectada al horizonte: USD {eth_leg['projected']:.3f} por contrato\n"
        f"Tiempo estimado hasta el objetivo: {eth_eta_label}\n\n"
        "🏁 La liquidación oficial de BTC y ETH se informa por separado "
        "cuando Kalshi publique ambos resultados."
    )
    if not notify(message, db=db, broadcast=True,
                   subscriber_msg=(
                       f"COMBO · BTC {subscriber_direction_label(btc_leg['direction'])} · "
                       f"ETH {subscriber_direction_label(eth_leg['direction'])}\n"
                       f"{subscriber_acceptance_line(db, combo=True)}")):
        return
    accepted_at = time.time()
    record_combo_candidate(db, combo_key, btc_leg, eth_leg, now, btc_close, True)
    try:
        combo_quote_shadow_register(db, combo_key, btc_leg, eth_leg, accepted_at, min(btc_close, eth_close))
    except Exception:
        log.exception("COMBO_COST_SHADOW observation failed; alert unchanged")
    if COMBO_BTC_DIRECTION_TRIAL_ENABLED:
        model_score = float(btc_leg["combo_score"])
        prior_direction = (
            None if abs(model_score) < 0.08
            else ("UP" if model_score > 0 else "DOWN")
        )
        db.execute("""INSERT OR IGNORE INTO kalshi_combo_btc_direction_trial
            (combo_key,ticker,issued_at,active_direction,prior_direction,model_score)
            VALUES (?,?,?,?,?,?)""",
            (combo_key, btc_ticker, now, btc_leg["direction"], prior_direction,
             model_score))
    record_combo_leg_features(db, combo_key, btc_leg, now)
    record_combo_leg_features(db, combo_key, eth_leg, now)
    maybe_send_combo_cross_pattern_alert(db, combo_key, btc_leg, eth_leg, now)
    for leg in (btc_leg, eth_leg):
        db.execute("""INSERT OR IGNORE INTO kalshi_only_alerts
            (ticker,phase,sent_at,direction,bot_version,rules_snapshot)
            VALUES (?,?,?,?,?,?)""",
            (leg["ticker"], "COMBO_5M", now, leg["direction"], BOT_VERSION, RULES_SNAPSHOT))
    btc_features = btc_leg.get("model_features")
    if btc_features is not None:
        db.execute("""INSERT OR IGNORE INTO kalshi_prediction_feedback
            (id,ticker,phase,predicted_direction,issued_at,close_at,status,source,
             bot_version,rules_snapshot,model_features)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (f"kalshi-combo-btc:{combo_key}", btc_leg["ticker"], "COMBO_5M",
             btc_leg["direction"], now, btc_close, "pending", "bot_forecast",
             BOT_VERSION, RULES_SNAPSHOT,
             json.dumps(btc_features, separators=(",", ":"))))
    log.info("BTC+ETH combo sent: %s / %s", btc_leg["direction"], eth_leg["direction"])


def daily_bot_schedule(now=None):
    """Keep alerts active continuously; keep collecting and learning every scan."""
    instant = time.time() if now is None else now
    local_now = datetime.fromtimestamp(instant, ZoneInfo("America/New_York"))
    return "active", local_now


def ensure_combo_divergence_alert_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_divergence_alerts (
        combo_key TEXT PRIMARY KEY,
        candidate_since REAL,
        sent_at REAL
    )""")


def _combo_pattern_candles(now):
    """Cache one-minute Kraken candles briefly so the BTC and ETH patterns stay independent."""
    global combo_candles_cache
    if combo_candles_cache and now-combo_candles_cache[0] < 20:
        return combo_candles_cache[1], combo_candles_cache[2]
    result = []
    for pair in ("XBTUSD", "XETHZUSD"):
        try:
            response = http.get(KRAKEN_URL.replace("/Ticker", "/OHLC"),
                                params={"pair": pair, "interval": 1}, timeout=8)
            response.raise_for_status()
            payload = response.json()
            values = payload.get("result") or {}
            key = next((name for name in values if name != "last"), None)
            raw = values.get(key, []) if key else []
            candles = []
            for row in raw:
                if len(row) < 7:
                    continue
                opened, op, high, low, close = (
                    float(row[0]), dec(row[1]), dec(row[2]), dec(row[3]), dec(row[4]))
                if None not in (op, high, low, close):
                    candles.append({"time": opened, "open": op, "high": high,
                                    "low": low, "close": close})
            result.append(candles)
        except (requests.RequestException, ValueError, KeyError, IndexError,
                TypeError, StopIteration):
            log.debug("Could not refresh one-minute %s candles for combo pattern", pair)
            return None, None
    combo_candles_cache = (now, result[0], result[1])
    return result[0], result[1]


def _combo_candle_pattern(candles, opened, now, strike, direction, live):
    """Match a candle setup using only that asset's own one-minute OHLC."""
    if strike is None or strike <= 0 or live is None:
        return None
    bars = [bar for bar in candles
            if opened <= bar["time"] and bar["time"]+60 <= now-3]
    if len(bars) < 7:
        return None
    last = bars[-1]
    candle_range = max(last["high"]-last["low"], Decimal("0.00000001"))
    body_ratio = abs(last["close"]-last["open"])/candle_range
    close_position = (last["close"]-last["low"])/candle_range
    if direction == "UP":
        prior = bars[-6:-1]
        local_high = max(bar["high"] for bar in prior)
        breakout = (last["close"] > local_high and last["close"] > last["open"]
                    and body_ratio >= Decimal("0.45")
                    and close_position >= Decimal("0.70"))
        matched = breakout and live > strike
        return {"matched": matched, "close": last["close"], "level": local_high,
                "body_ratio": body_ratio, "move": (live-strike)/strike,
                "description": "vela verde fuerte rompe máximo local"}
    swing = bars[-7:-3]
    recent = bars[-3:]
    swing_high = max(bar["high"] for bar in swing)
    recent_high = max(bar["high"] for bar in recent)
    red_count = sum(bar["close"] < bar["open"] for bar in recent)
    support = min(bar["low"] for bar in recent[:2])
    rejection = recent_high < swing_high and red_count >= 2 and last["close"] < support
    matched = rejection and live < strike
    return {"matched": matched, "close": last["close"], "level": support,
            "body_ratio": body_ratio, "move": (live-strike)/strike,
            "description": "rebote rechazado y ruptura bajista del soporte"}


def ensure_combo_divergence_alert_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS kalshi_combo_divergence_alerts (
        combo_key TEXT PRIMARY KEY,
        candidate_since REAL,
        sent_at REAL
    )""")


def monitor_combo_divergence(db, btc_market, eth_market, now):
    """Owner-only, preliminary BTC bullish-breakout + ETH bearish-rejection alert."""
    if not COMBO_DIVERGENCE_ALERT_ENABLED:
        return
    btc_open = ts(btc_market.get("open_time"))
    eth_open = ts(eth_market.get("open_time"))
    btc_close = ts(btc_market.get("close_time"))
    eth_close = ts(eth_market.get("close_time"))
    if (None in (btc_open, eth_open, btc_close, eth_close)
            or abs(btc_close-eth_close) > 2
            or abs((btc_close-btc_open)-900) > 60
            or abs((eth_close-eth_open)-900) > 60
            or now-min(btc_open, eth_open) < 180
            or min(btc_close, eth_close)-now < 60):
        return
    btc_strike = dec(btc_market.get("floor_strike"))
    eth_strike = dec(eth_market.get("floor_strike"))
    btc_now = kraken_last_quote[1] if kraken_last_quote and now-kraken_last_quote[0] <= 15 else None
    eth_now = eth_kraken_last_quote[1] if eth_kraken_last_quote and now-eth_kraken_last_quote[0] <= 15 else None
    btc_candles, eth_candles = _combo_pattern_candles(now)
    if btc_candles is None or eth_candles is None:
        return
    btc = _combo_candle_pattern(btc_candles, btc_open, now, btc_strike, "UP", btc_now)
    eth = _combo_candle_pattern(eth_candles, eth_open, now, eth_strike, "DOWN", eth_now)
    combo_key = str(btc_market.get("ticker")) + "|" + str(eth_market.get("ticker"))
    ensure_combo_divergence_alert_table(db)
    row = db.execute("SELECT candidate_since,sent_at FROM kalshi_combo_divergence_alerts WHERE combo_key=?",
                     (combo_key,)).fetchone()
    if row and row[1] is not None:
        return
    matched = btc is not None and eth is not None and btc["matched"] and eth["matched"]
    if not matched:
        if row and row[0] is not None:
            db.execute("UPDATE kalshi_combo_divergence_alerts SET candidate_since=NULL WHERE combo_key=?",
                       (combo_key,))
        return
    candidate_since = float(row[0]) if row and row[0] is not None else now
    if row is None:
        db.execute("INSERT OR IGNORE INTO kalshi_combo_divergence_alerts (combo_key,candidate_since,sent_at) VALUES (?,?,NULL)",
                   (combo_key, candidate_since))
        return
    if row[0] is None:
        db.execute("UPDATE kalshi_combo_divergence_alerts SET candidate_since=? WHERE combo_key=?",
                   (now, combo_key))
        return
    if now-candidate_since < COMBO_DIVERGENCE_CONFIRM_SECONDS:
        return
    message = (
        "🔎 PATRÓN APARTE · POSIBLE BTC UP + ETH DOWN\\n"
        f"BTC, sus propias velas: {btc['description']}; cierre {btc['close']:,.2f} "
        f"sobre nivel {btc['level']:,.2f}.\\n"
        f"ETH, sus propias velas: {eth['description']}; cierre {eth['close']:,.2f} "
        f"bajo soporte {eth['level']:,.2f}.\\n"
        f"Spot vs strike: BTC {btc['move']*100:+.3f}% · ETH {eth['move']*100:+.3f}%.\\n"
        "Kalshi confirmó dos cierres consecutivos recientes BTC UP + ETH DOWN (n=2). "
        "Muestra preliminar; velas Kraken no garantizan el cierre oficial RTI."
    )
    if notify(message, db=db, broadcast=False):
        db.execute("UPDATE kalshi_combo_divergence_alerts SET sent_at=? WHERE combo_key=?",
                   (now, combo_key))
        log.info("Owner-only BTC UP + ETH DOWN separate-candle alert: %s", combo_key)



def ensure_streak_combo_study_tables(db, now):
    """Create the isolated 72-hour streak/candle study and alert log."""
    db.execute("""CREATE TABLE IF NOT EXISTS streak_combo_study (
        id INTEGER PRIMARY KEY CHECK(id=1), started_at REAL NOT NULL,
        ends_at REAL NOT NULL, activated_at REAL, completion_notified INTEGER NOT NULL DEFAULT 0
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS streak_combo_observations (
        close_time INTEGER PRIMARY KEY, btc_ticker TEXT NOT NULL, eth_ticker TEXT NOT NULL,
        btc_direction TEXT NOT NULL, eth_direction TEXT NOT NULL,
        btc_streak_direction TEXT, btc_streak_length INTEGER NOT NULL,
        eth_streak_direction TEXT, eth_streak_length INTEGER NOT NULL,
        btc_candle_bias TEXT NOT NULL, eth_candle_bias TEXT NOT NULL,
        btc_candle_json TEXT NOT NULL, eth_candle_json TEXT NOT NULL, observed_at REAL NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS streak_combo_signals (
        combo_key TEXT PRIMARY KEY, sent_at REAL NOT NULL, signature TEXT NOT NULL,
        sample_count INTEGER NOT NULL, target_hits INTEGER NOT NULL, rate REAL NOT NULL
    )""")
    row=db.execute("SELECT started_at,ends_at,activated_at,completion_notified FROM streak_combo_study WHERE id=1").fetchone()
    if row is None:
        db.execute("INSERT INTO streak_combo_study(id,started_at,ends_at) VALUES(1,?,?)",(now,now+72*3600))
        row=(now,now+72*3600,None,0)
    return row


def streak_combo_run(db, asset, before_time):
    """Read the immediately preceding consecutive official settlement run."""
    if asset=="BTC":
        rows=db.execute("""SELECT close_time,direction FROM kalshi_15m_outcomes
            WHERE close_time<=? AND direction IN ('UP','DOWN') ORDER BY close_time DESC LIMIT 100""",
            (int(before_time+5),)).fetchall()
        parsed=[(float(t),str(d).upper()) for t,d in rows]
    else:
        rows=db.execute("""SELECT observed_at,result FROM kalshi_only_results
            WHERE observed_at<=? AND result IN ('yes','no') ORDER BY observed_at DESC LIMIT 100""",
            (float(before_time+5),)).fetchall()
        parsed=[(float(t),"UP" if str(r).lower()=="yes" else "DOWN") for t,r in rows]
    if not parsed: return None,0
    direction=parsed[0][1]; count=0; previous=None
    for settled_at,item_direction in parsed:
        if item_direction!=direction: break
        if previous is None:
            if abs(settled_at-before_time)>5: break
        elif previous-settled_at<840 or previous-settled_at>960:
            break
        count+=1; previous=settled_at
    return direction,count


def streak_combo_band(length):
    return "0" if length<=0 else "1" if length==1 else "2-3" if length<=3 else "4-5" if length<=5 else "6+"


def streak_combo_candles(candles, opened_at, ended_at):
    bars=[b for b in candles if opened_at<=b.get("time",-1) and b.get("time",0)+60<=ended_at][-5:]
    if len(bars)<5: return {"bias":"MIXED","green":0,"red":0,"return_pct":None}
    green=sum(b["close"]>b["open"] for b in bars); red=sum(b["close"]<b["open"] for b in bars)
    first,last=bars[0]["open"],bars[-1]["close"]
    change=float((last-first)/first*100) if first else 0.0
    bias="UP" if green>=4 and change>0 else "DOWN" if red>=4 and change<0 else "MIXED"
    return {"bias":bias,"green":green,"red":red,"return_pct":round(change,5)}


def record_streak_combo_settlements(db, now):
    """Pair official BTC/ETH closings and store preceding runs plus closed candles."""
    started,ends,activated,done=ensure_streak_combo_study_tables(db,now)
    if now>ends: return
    rows=db.execute("""SELECT close_time,ticker,direction FROM kalshi_15m_outcomes
        WHERE close_time>=? AND close_time<=? ORDER BY close_time""",(int(started),int(now))).fetchall()
    missing=[r for r in rows if not db.execute("SELECT 1 FROM streak_combo_observations WHERE close_time=?",(r[0],)).fetchone()]
    if not missing: return
    btc_bars,eth_bars=_combo_pattern_candles(now)
    if btc_bars is None or eth_bars is None: return
    for close,ticker_btc,direction_btc in missing:
        eth=db.execute("""SELECT ticker,result FROM kalshi_only_results
            WHERE ABS(observed_at-?)<=3 AND result IN ('yes','no') ORDER BY ABS(observed_at-?) LIMIT 1""",
            (close,close)).fetchone()
        if not eth: continue
        ticker_eth,result_eth=eth; direction_eth="UP" if str(result_eth).lower()=="yes" else "DOWN"
        opened=float(close)-900
        bd,bn=streak_combo_run(db,"BTC",opened); ed,en=streak_combo_run(db,"ETH",opened)
        bc=streak_combo_candles(btc_bars,opened,close); ec=streak_combo_candles(eth_bars,opened,close)
        db.execute("""INSERT OR IGNORE INTO streak_combo_observations
            (close_time,btc_ticker,eth_ticker,btc_direction,eth_direction,
             btc_streak_direction,btc_streak_length,eth_streak_direction,eth_streak_length,
             btc_candle_bias,eth_candle_bias,btc_candle_json,eth_candle_json,observed_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (int(close),ticker_btc,ticker_eth,str(direction_btc).upper(),direction_eth,bd,bn,ed,en,
             bc["bias"],ec["bias"],json.dumps(bc,separators=(",",":")),json.dumps(ec,separators=(",",":")),now))


def monitor_streak_combo_signals(db, now, open_btc, open_eth):
    """After 72 hours, issue only a distinct owner alert backed by repeated streak/candle cases."""
    started,ends,activated,done=ensure_streak_combo_study_tables(db,now)
    if now<ends: return
    if activated is None:
        db.execute("UPDATE streak_combo_study SET activated_at=? WHERE id=1",(now,))
        activated=now
    if not done:
        n=db.execute("SELECT COUNT(*) FROM streak_combo_observations").fetchone()[0]
        message=("🧪 ESTUDIO APARTE BTC + ETH · 72 HORAS COMPLETADAS\n"
                 f"Cierres oficiales emparejados: {n}.\n"
                 "Activa desde ahora la evaluación separada BTC UP + ETH DOWN con rachas y velas cerradas. "
                 "Solo avisará con al menos 3 casos previos y apoyo suavizado de 70% o más. "
                 "Es experimental; no ejecuta operaciones.")
        if notify(message,db=db,broadcast=False):
            db.execute("UPDATE streak_combo_study SET completion_notified=1 WHERE id=1")
        return
    last=db.execute("SELECT value FROM telegram_state WHERE key='streak_combo_last_check'").fetchone()
    if last and now-float(last[0])<20: return
    db.execute("""INSERT INTO telegram_state(key,value) VALUES('streak_combo_last_check',?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value""",(str(now),))
    btc_bars,eth_bars=_combo_pattern_candles(now)
    if btc_bars is None or eth_bars is None: return
    for mb in open_btc:
        btc_open,btc_close=ts(mb.get("open_time")),ts(mb.get("close_time"))
        if btc_open is None or btc_close is None or not 60<=btc_close-now<=300: continue
        for me in open_eth:
            eth_open,eth_close=ts(me.get("open_time")),ts(me.get("close_time"))
            if eth_open is None or eth_close is None or abs(btc_close-eth_close)>2: continue
            if not 60<=eth_close-now<=300: continue
            bd,bn=streak_combo_run(db,"BTC",btc_open-1); ed,en=streak_combo_run(db,"ETH",eth_open-1)
            bc=streak_combo_candles(btc_bars,btc_open,now); ec=streak_combo_candles(eth_bars,eth_open,now)
            if not bn or not en or bc["bias"]!="UP" or ec["bias"]!="DOWN": continue
            params=(bd,streak_combo_band(bn),ed,streak_combo_band(en),"UP","DOWN")
            rows=db.execute("""SELECT btc_direction,eth_direction FROM streak_combo_observations
                WHERE btc_streak_direction=? AND
                (CASE WHEN btc_streak_length=1 THEN '1' WHEN btc_streak_length BETWEEN 2 AND 3 THEN '2-3'
                 WHEN btc_streak_length BETWEEN 4 AND 5 THEN '4-5' ELSE '6+' END)=?
                AND eth_streak_direction=? AND
                (CASE WHEN eth_streak_length=1 THEN '1' WHEN eth_streak_length BETWEEN 2 AND 3 THEN '2-3'
                 WHEN eth_streak_length BETWEEN 4 AND 5 THEN '4-5' ELSE '6+' END)=?
                AND btc_candle_bias=? AND eth_candle_bias=?""",params).fetchall()
            n=len(rows); hits=sum(b=="UP" and e=="DOWN" for b,e in rows); rate=(hits+1)/(n+2) if n else 0
            if n<3 or hits<3 or rate<0.70: continue
            key=str(mb.get("ticker"))+"|"+str(me.get("ticker"))
            if db.execute("SELECT 1 FROM streak_combo_signals WHERE combo_key=?",(key,)).fetchone(): continue
            sig=f"BTC {bd}×{bn} / ETH {ed}×{en}; BTC candles UP and ETH candles DOWN"
            msg=("🧭 SEÑAL APARTE · POSIBLE BTC UP + ETH DOWN\n"
                 f"Rachas previas: BTC {bd} × {bn} · ETH {ed} × {en}.\n"
                 f"Velas cerradas (5 min): BTC UP ({bc['green']}/5 verdes) · ETH DOWN ({ec['red']}/5 rojas).\n"
                 f"Historial comparable: {hits}/{n} cierres BTC UP + ETH DOWN; apoyo suavizado {rate:.0%}.\n"
                 "Experimental; Kalshi aún no confirmó el cierre y no garantiza el resultado.")
            if notify(msg,db=db,broadcast=False):
                db.execute("""INSERT INTO streak_combo_signals
                    (combo_key,sent_at,signature,sample_count,target_hits,rate) VALUES(?,?,?,?,?,?)""",
                    (key,now,sig,n,hits,rate))

def scan(predictions_enabled=True):
    global last_results_check
    payload = get_json("/markets", {"series_ticker": SERIES, "status": "open", "limit": 100})
    eth_payload = get_json("/markets", {"series_ticker": ETH_SERIES, "status": "open", "limit": 100})
    now = time.time()
    if payload is None:
        with db_open() as db:
            record_kalshi_15m_chart(db, now)
            prepare_btc_opening_context(db, now)
            sync_dashboard(db, now)
        return
    # Read-only market feed follows exactly the active BTC/ETH markets.
    active_tickers = []
    for data, series, is_eth in ((payload, SERIES, False), (eth_payload, ETH_SERIES, True)):
        for market in (data or {}).get("markets", []):
            ticker = market.get("ticker", "")
            opened, closes = ts(market.get("open_time")), ts(market.get("close_time"))
            if (isinstance(ticker, str) and ticker.startswith(series + "-")
                    and opened is not None and closes is not None and opened <= now < closes
                    and ((abs((closes-opened)-900) <= 60) if is_eth else (closes-opened <= 960))):
                active_tickers.append(ticker)
    market_feed.set_tickers(active_tickers)
    try:
        _tg_jump_set_targets([m for d in (payload,eth_payload) for m in (d or {}).get("markets",[])], now)
    except Exception:
        log.warning("RAFA_TG_JUMP target selection unavailable; predictions unchanged")
    # Keep spot histories fresh for learned feature vectors and combo price projections.
    kraken_trend(now)  # Spot prices confirm combo legs; they do not alter individual BTC signals.
    eth_kraken_trend(now)
    with db_open() as db:
        record_kalshi_15m_chart(db, now)
        record_settled_eth_results(db, now)
        record_streak_combo_settlements(db, now)
        prepare_btc_opening_context(db, now)
        open_btc = []
        open_eth = []
        for market in payload.get("markets", []):
            ticker = market.get("ticker", "")
            if not isinstance(ticker, str) or not ticker.startswith(SERIES + "-"):
                continue
            opened, closes = ts(market.get("open_time")), ts(market.get("close_time"))
            if opened is None or closes is None or not (opened <= now < closes):
                continue
            if closes-opened > 960:
                continue
            q = quote(market)
            if q:
                sample(db, ticker, now, q[2])
                journal_opening_quote(db, market, now, opened, closes)
            open_btc.append(market)
            if predictions_enabled:
                monitor_kalshi_reversal(db, market, now, opened, closes)
                mid_contract_analysis_signal(db, market, now)
                if q:
                    monitor_extreme_reversal(db, market, now, opened, closes, q[2])

                # The combo alert below remains on its existing independent schedule.
        if eth_payload is not None:
            for market in eth_payload.get("markets", []):
                ticker = market.get("ticker", "")
                if not isinstance(ticker, str) or not ticker.startswith(ETH_SERIES + "-"):
                    continue
                opened, closes = ts(market.get("open_time")), ts(market.get("close_time"))
                if opened is None or closes is None or not (opened <= now < closes):
                    continue
                if abs((closes-opened)-900) > 60:
                    continue
                q = quote(market)
                if q:
                    sample(db, ticker, now, q[2])
                    journal_opening_quote(db, market, now, opened, closes)
                open_eth.append(market)
                if predictions_enabled and q:
                    monitor_extreme_reversal(db, market, now, opened, closes, q[2])
        try:
            market_feed.audit(db, now)
        except Exception:
            log.exception("Read-only execution shadow audit unavailable; signals unchanged")
        monitor_streak_combo_signals(db, now, open_btc, open_eth)
        for btc_market in open_btc:
            btc_close = ts(btc_market.get("close_time"))
            for eth_market in open_eth:
                eth_close = ts(eth_market.get("close_time"))
                if (predictions_enabled and btc_close is not None and eth_close is not None
                        and abs(btc_close-eth_close) <= 2):
                    monitor_combo_divergence(db, btc_market, eth_market, now)
                    send_btc_eth_combo(db, btc_market, eth_market, now)
        if now - last_results_check >= 60:
            check_results(db, now)
            try:
                audit_unconfirmed_reversals(db, now)
                log_unconfirmed_reversal_reference(db)
            except sqlite3.Error:
                log.exception("RAFA_GIRO_SHADOW audit unavailable")
            last_results_check = now
        try:
            combo_quote_shadow_tick(db, time.time())
        except Exception:
            log.exception("COMBO_COST_SHADOW update failed; alerts unchanged")
        maybe_train_adaptive_model(db, now)
        try:
            shadow_daily(db, now)
        except Exception:
            log.exception("Rafa shadow daily evaluation failed")
        db.execute("DELETE FROM kalshi_only_samples WHERE observed_at < ?", (now-48*3600,))
        db.commit()
        sync_dashboard(db, now)
    _flow_shadow_submit(open_btc, time.time())


def telegram_test_once():
    """Send one diagnostic message, without fabricating a market signal."""
    marker = os.path.join(os.path.dirname(DB_PATH) or ".", "telegram_test_20261122.ok")
    if os.path.exists(marker):
        return
    log.info("Telegram diagnostic: attempting test delivery")
    if notify("🤖 RAFA — PRUEBA DE TELEGRAM. Conexión funcionando. (No es señal de trading)"):
        log.info("Telegram diagnostic: API accepted test message")
        try:
            os.makedirs(os.path.dirname(marker) or ".", exist_ok=True)
            with open(marker, "w", encoding="utf-8") as out:
                out.write("sent\n")
        except OSError:
            log.exception("Telegram diagnostic marker could not be saved")
    else:
        log.error("Telegram diagnostic: test message failed or was not accepted")



def _mid5m_weekly_hourly(read_db, local_now):
    """Private aggregates for seven completed Alabama dates; sent wins dedup priority."""
    midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = midnight - timedelta(days=7)
    lo, hi = start.timestamp(), midnight.timestamp()
    sql = """
        SELECT a.sent_at, upper(a.direction), lower(r.result), 'sent'
        FROM kalshi_only_alerts a
        LEFT JOIN kalshi_only_results r ON r.ticker=a.ticker
        WHERE a.phase='MID_5M' AND a.direction IN ('UP','DOWN') AND a.sent_at>=? AND a.sent_at<?
        UNION ALL
        SELECT s.issued, upper(s.btc_direction), lower(r.result), 'shadow'
        FROM rafa_tg_win_observations_v1 s
        LEFT JOIN kalshi_only_results r ON r.ticker=s.btc_ticker
        WHERE s.family='MID_5M' AND s.btc_direction IN ('UP','DOWN') AND s.issued>=? AND s.issued<?
          AND NOT EXISTS(SELECT 1 FROM kalshi_only_alerts a
             WHERE a.ticker=s.btc_ticker AND a.phase='MID_5M' AND a.direction IN ('UP','DOWN'))
    """
    buckets = {hour: {"sent": [0, 0, 0], "shadow": [0, 0, 0], "dates": set()}
               for hour in range(24)}
    central = ZoneInfo("America/Chicago")
    for issued, direction, result, source in read_db.execute(sql, (lo, hi, lo, hi)):
        local = datetime.fromtimestamp(issued, central)
        b = buckets[local.hour]
        if result in ("yes", "no"):
            b["dates"].add(local.date())
        i = (2 if result not in ("yes", "no") else
             0 if direction == ("UP" if result == "yes" else "DOWN") else 1)
        b[source][i] += 1
    return start.date().isoformat(), (midnight-timedelta(days=1)).date().isoformat(), [
        (hour, *b["sent"], *b["shadow"], len(b["dates"])) for hour, b in buckets.items()
    ]


def _log_mid5m_shadow_counts(last_logged, now):
    """Private, read-only daily sums. Never logs tickers or changes a signal."""
    try:
        local_now = datetime.fromtimestamp(now, ZoneInfo("America/Chicago"))
        first_day = (local_now - timedelta(days=7)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        tomorrow = (local_now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        from pathlib import Path
        uri = Path(DB_PATH).resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=0.25) as read_db:
            rows = read_db.execute("""
                SELECT s.issued, upper(s.btc_direction), lower(r.result)
                FROM rafa_tg_win_observations_v1 s
                LEFT JOIN kalshi_only_results r ON r.ticker=s.btc_ticker
                WHERE s.family='MID_5M' AND s.issued>=? AND s.issued<?
                ORDER BY s.issued
            """, (first_day.timestamp(), tomorrow.timestamp())).fetchall()
            try:
                report_from, report_to, by_hour = _mid5m_weekly_hourly(read_db, local_now)
                hour_signature = (report_from, report_to, by_hour)
                if last_logged.get("@hourly") != hour_signature:
                    log.info("RAFA_MID5M_SHADOW_HOURLY from_ct=%s to_ct=%s rows=%s",
                             report_from, report_to, json.dumps(by_hour, separators=(",", ":")))
                    last_logged["@hourly"] = hour_signature
            except (sqlite3.Error, ValueError, OSError, TypeError) as exc:
                log.warning("RAFA_MID5M_SHADOW_HOURLY unavailable (%s); daily counts and alerts unchanged",
                            type(exc).__name__)
        totals = {}
        for issued, direction, official in rows:
            date = datetime.fromtimestamp(issued, ZoneInfo("America/Chicago")).date().isoformat()
            if direction not in ("UP", "DOWN"):
                continue
            buckets = totals.setdefault(date, {"UP":[0,0,0], "DOWN":[0,0,0]})
            if official not in ("yes", "no"):
                buckets[direction][2] += 1
            elif direction == ("UP" if official == "yes" else "DOWN"):
                buckets[direction][0] += 1
            else:
                buckets[direction][1] += 1
        for date, buckets in sorted(totals.items()):
            up, down = buckets["UP"], buckets["DOWN"]
            values = tuple(up + down)
            if values == last_logged.get(date):
                continue
            log.info("RAFA_MID5M_SHADOW_DAILY date_ct=%s total=%d wins=%d losses=%d pending=%d up=%d/%d/%d down=%d/%d/%d",
                     date, sum(values), up[0]+down[0], up[1]+down[1], up[2]+down[2],
                     *up, *down)
            last_logged[date] = values
        for date in list(last_logged):
            if date != "@hourly" and date not in totals:
                del last_logged[date]
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        log.warning("RAFA_MID5M_SHADOW_DAILY unavailable (%s); alerts unchanged",
                    type(exc).__name__)



def main():
    log.info("Kalshi BTC15M adaptive alerts and BTC+ETH combos; no automatic trading")
    log.info("RAFA_LOSS_GUARD active for BTC MID_5M and regular BTC+ETH combo")
    log.info("RAFA_WIN_GATE active: MID_5M and regular BTC+ETH combo; same strategy and pattern, 12 settlements, 3 days; no orders")
    log.info("RAFA_Q_LEARNING active %s: live veto on repeated losses, same official settlement memory, no orders",_TG_Q_VERSION)
    btc_assistant.register_commands()
    _rad24_start()
    try:
        _tg_jump_start()
    except Exception:
        log.warning("RAFA_TG_JUMP unavailable; predictions unchanged")
    previous_mode = None
    shadow_counts_last = {}
    shadow_counts_next = 0.0
    reason_review_next = 0.0
    log.info("RAFA_MID5M_REASON active: pre-close snapshots and official results, no alert changes")
    while True:
        wall_now = time.time()
        if wall_now >= reason_review_next:
            reason_review_next = wall_now + 60
            _mid5m_review_reasons(wall_now)
        if wall_now >= shadow_counts_next:
            shadow_counts_next = wall_now + 600
            _log_mid5m_shadow_counts(shadow_counts_last, wall_now)
        mode, local_now = daily_bot_schedule()
        if mode != previous_mode:
            log.info("Daily schedule %s at %s (New York time)",
                     mode, local_now.strftime("%Y-%m-%d %H:%M %Z"))
            previous_mode = mode
        if mode == "paused":
            resume_at = local_now.replace(hour=6, minute=0, second=0, microsecond=0)
            time.sleep(min(60, max(1, (resume_at-local_now).total_seconds())))
            continue
        try:
            scan(predictions_enabled=(mode == "active"))
        except Exception:
            log.exception("Scan failed")
        try:
            with db_open() as db:
                btc_assistant.process_updates(db)
        except Exception:
            log.exception("Telegram assistant polling failed")
        time.sleep(SCAN_SECONDS)

# Telegram research only. Independent SQLite and background thread; no alert/order API.
def _flow_shadow_begin():
    import queue
    import threading
    jobs = queue.Queue(maxsize=1)
    threading.Thread(target=_flow_shadow_worker, args=(jobs,), daemon=True,
                     name="rafa-telegram-flow-shadow").start()
    return jobs


_tg_flow_jobs = None


def _flow_shadow_rebound(bars, at):
    """One-minute close beyond the rejection candle, with 5m and 15m context."""
    end = int(at // 60) * 60
    rows = {int(x[0]):tuple(float(v) for v in x[1:5]) for x in bars if len(x) >= 5 and int(x[0])+60 <= at}
    def frame(minutes):
        t = end // (minutes*60) * minutes*60
        block = [rows.get(u) for u in range(t-minutes*60,t,60)]
        return None if not all(block) else (block[0][0], block[-1][3])
    f5,f15 = frame(5),frame(15)
    pull, rej, conf = (rows.get(end-i*60) for i in (3,2,1))
    if not f5 or not f15 or not pull or not rej or not conf or at-end > 45:
        return None
    op,hi,lo,cl = rej
    if hi<=lo:
        return None
    if all(a<b for a,b in (f5,f15)) and pull[3]<pull[0] and min(op,cl)-lo >= .30*(hi-lo) and conf[3]>max(hi,conf[0]):
        return "UP"
    if all(a>b for a,b in (f5,f15)) and pull[3]>pull[0] and hi-max(op,cl) >= .30*(hi-lo) and conf[3]<min(lo,conf[0]):
        return "DOWN"
    return None


def _flow_shadow_pressure(rows, at):
    """Classify unusual aggressive prints, not participant size or identity."""
    from statistics import median
    observed = sorted({str(x[6]):(float(x[2]),float(x[0]),float(x[1]),x[3]) for x in rows
                       if len(x)>6 and x[3] in ("b","s") and at-120<=float(x[2])<=at}.values())
    hist=[v for t,p,v,s in observed if t<at-30 and v>0 and p>0]
    recent=[(t,p,v,s) for t,p,v,s in observed if t>=at-30 and v>0 and p>0]
    if len(hist)<30 or len(recent)<8 or at-recent[-1][0]>12 or recent[-1][0]-recent[0][0]<12:
        return None
    base=median(hist); vol=sum(v for _,_,v,_ in recent)
    buy=sum(v for _,_,v,s in recent if s=="b")
    side="b" if buy>vol/2 else "s"
    share=max(buy,vol-buy)/vol
    if share<.65 or base<=0:
        return None
    large=[v for _,_,v,s in recent if s==side and v>=4*base]
    if not large:
        return None
    if max(large)>=10*base and max(large)>=.30*vol:
        family="possible_whale"
    elif len(large)>=3 and vol>=2*(len(hist)/3)*base:
        family="possible_shark"
    else:
        return None
    move=(recent[-1][1]/recent[0][1]-1)*(1 if side=="b" else -1)
    return family,("UP" if side=="b" else "DOWN"),round(share,3),("followthrough" if move>=.0002 else "no_confirmation")



def _tg_radar_vote_candles(rows, seen, coinbase=False):
    # One vote per venue; use the last three CLOSED minutes, never candle color alone.
    stop=int(seen//60)*60
    pairs={int(r[0]):(float(r[3 if coinbase else 1]),float(r[4])) for r in rows
           if len(r)>=5 and int(r[0])+60<=seen}
    window=[pairs.get(stop-i*60) for i in (3,2,1)]
    if not all(window) or any(not math.isfinite(y) or y<=0 for x in window for y in x):
        return None
    a,b,c=(x[1] for x in window)
    start=window[0][0]
    if a<b<c and c/start>=1.00025:return "UP"
    if a>b>c and c/start<=.99975:return "DOWN"
    return "NEUTRAL"


def _tg_radar_summary(votes):
    observed=[x for x in votes.values() if x in ("UP","DOWN","NEUTRAL")]
    n=len(observed)
    u,d=observed.count("UP"),observed.count("DOWN")
    side=("UP" if u>d else "DOWN") if n>=3 and max(u,d)*3>=2*n and u!=d else None
    return side,u,d,n


def _tg_radar_tick(shadow, session, ticker, seen, expires, kraken_bars):
    # Intended audience: private owner only (notify(..., broadcast=False)).
    # Polymarket BTC Up/Down is context, not a Kalshi vote: different settlement index.
    minute=int(seen//60)
    old=shadow.execute("SELECT side,minute FROM radar_readings WHERE ticker=? ORDER BY minute DESC LIMIT 1",
                       (ticker,)).fetchone()
    if old and old[1]>=minute:
        return
    if expires-time.time()<120 or time.time()-seen>15:
        return
    k=_tg_radar_vote_candles(kraken_bars,seen)
    cb=None
    try:
        h={"Accept":"application/json","User-Agent":"RafaTelegramRadar/1.0"}
        r=session.get("https://api.exchange.coinbase.com/products/BTC-USD/candles",
                      params={"granularity":60,"start":datetime.fromtimestamp(seen-360,timezone.utc).isoformat(),
                              "end":datetime.fromtimestamp(seen,timezone.utc).isoformat()},headers=h,timeout=3)
        r.raise_for_status()
        q=r.json()
        if isinstance(q,list):cb=_tg_radar_vote_candles(q,seen,coinbase=True)
    except Exception:
        pass
    book=market_feed.quote(ticker)  # WS quote is time- and sequence-checked by the feed.
    y=None
    candidate_price=None
    if book:
        bid,ask,mid=map(float,book)
        if .02<=bid<=mid<=ask<=.98 and ask-bid<=.05:
            y="UP" if mid>=.56 else "DOWN" if mid<=.44 else "NEUTRAL"
    votes={"Coinbase":cb,"Kraken":k,"Kalshi":y}
    side,up,down,n=_tg_radar_summary(votes)
    if time.time()-seen>15:
        return
    if book and y and side:
        candidate_price=ask if side=="UP" else 1-bid
    shadow.execute("INSERT OR IGNORE INTO radar_readings VALUES (?,?,?,?,?,?,?,?)",
       (ticker,minute,seen,side,up,down,n,json.dumps(votes)))
    shadow.commit()
    log.info("RAFA_TELEGRAM_RADAR read %s %s U=%s D=%s n=%s votes=%s",
             ticker,side or "WAIT",up,down,n,votes)
    if not side or old!=(side,minute-1) or alerts_paused() or daily_bot_schedule()[0]!="active":
        return
    if candidate_price is None or not (.05<=candidate_price<=.80) or expires-time.time()<120:
        return
    used=shadow.execute("INSERT OR IGNORE INTO radar_predictions VALUES (?,?,?,?,NULL,0)",
                        (ticker,time.time(),side,json.dumps(votes))).rowcount
    shadow.commit()  # A send that times out will not be retried as a duplicate.
    if not used:
        return
    count=up if side=="UP" else down
    message=(f"🔬 RADAR BTC 15m · Predicción experimental {side}\n"
             f"{count}/{n} fuentes de acuerdo ({count/n:.0%}); UP {up}, DOWN {down}, neutras {n-up-down}.\n"
             + " · ".join(f"{name} {vote or 'sin datos'}" for name,vote in votes.items())+
             f"\nKalshi al aviso (punto medio): UP {mid:.1%} · DOWN {1-mid:.1%}."
             f"\nPrecio de compra {side}: {candidate_price*100:.1f}¢."
             f"\nContrato: {ticker}.\nAcuerdo entre lecturas, no probabilidad de ganar. Sin órdenes.")
    ok=notify(message,broadcast=False)
    shadow.execute("UPDATE radar_predictions SET delivered=? WHERE ticker=?",(int(ok),ticker))
    shadow.commit()
    log.info("RAFA_TELEGRAM_RADAR prediction %s %s %s/%s private_sent=%s up_mid=%.4f down_mid=%.4f side_ask=%.4f",
             ticker,side,count,n,ok,mid,1-mid,candidate_price)


def _flow_shadow_worker(jobs):
    path=os.path.join(os.path.dirname(DB_PATH) or ".", "telegram_flow_shadow_v1.sqlite3")
    public="https://api.kraken.com/0/public/"
    session=requests.Session()
    log.info("RAFA_TELEGRAM_FLOW_SHADOW v1 active (no sends)")
    def kraken(part,params):
        response=session.get(public+part,params=params,timeout=4)
        response.raise_for_status()
        data=response.json()
        if data.get("error") or not data.get("result"):
            raise ValueError("Kraken incomplete")
        return data["result"]
    while True:
        ticker,seen,expires=jobs.get()
        try:
            with sqlite3.connect(path,timeout=1) as shadow:
                shadow.execute("""CREATE TABLE IF NOT EXISTS observations
                  (ticker TEXT,family TEXT,direction TEXT,issued REAL,expires REAL,
                   previous TEXT,detail TEXT,official TEXT,
                   PRIMARY KEY(ticker,family,direction))""")
                shadow.execute('CREATE TABLE IF NOT EXISTS radar_readings (ticker TEXT,minute INT,ts REAL,side TEXT,up INT,down INT,n INT,votes TEXT, PRIMARY KEY (ticker,minute))')
                shadow.execute('CREATE TABLE IF NOT EXISTS radar_predictions (ticker TEXT PRIMARY KEY,ts REAL,side TEXT,votes TEXT,official TEXT,delivered INT)')
                # The existing Telegram DB is read-only here. No new alert ledger writes.
                with sqlite3.connect("file:"+DB_PATH+"?mode=ro",uri=True,timeout=.25) as original:
                    for (code,) in shadow.execute("SELECT ticker FROM radar_predictions WHERE official IS NULL LIMIT 100"):
                        value=original.execute("SELECT result FROM kalshi_only_results WHERE ticker=?",(code,)).fetchone()
                        actual={"yes":"UP","no":"DOWN","up":"UP","down":"DOWN"}.get(str(value[0]).lower()) if value else None
                        if actual:
                            shadow.execute("UPDATE radar_predictions SET official=? WHERE ticker=?",(actual,code))
                            log.info("RAFA_TELEGRAM_RADAR settled %s %s",code,actual)
                    previous=original.execute("""SELECT direction FROM kalshi_only_alerts
                        WHERE ticker=? AND sent_at<=? AND direction IN ('UP','DOWN')
                        ORDER BY sent_at DESC LIMIT 1""",(ticker,seen)).fetchone()
                    for (k,) in shadow.execute("""SELECT DISTINCT ticker FROM observations
                        WHERE official IS NULL AND expires<=? LIMIT 100""",(seen,)):
                        result=original.execute("SELECT result FROM kalshi_only_results WHERE ticker=?",(k,)).fetchone()
                        out={"yes":"UP","no":"DOWN","up":"UP","down":"DOWN"}.get(str(result[0]).lower()) if result else None
                        if out:
                            n=shadow.execute("UPDATE observations SET official=? WHERE ticker=? AND official IS NULL",(out,k)).rowcount
                            if n:log.info("RAFA_TELEGRAM_FLOW_SHADOW settled %s %s %s",k,out,n)
                now=time.time()
                if now-seen>15 or expires-now<60:
                    continue
                data=kraken("OHLC",{"pair":"XBTUSD","interval":1,"since":int(seen)-2400})
                bars=next(v for k,v in data.items() if k!="last")
                rebound=_flow_shadow_rebound(bars,seen)
                tape=kraken("Trades",{"pair":"XBTUSD","since":str(int((seen-123)*10**9))})
                prints=next(v for k,v in tape.items() if k!="last")
                # Never interpret a saturated page as complete observed flow.
                flow=_flow_shadow_pressure(prints,seen) if len(prints)<1000 else None
                if time.time()-seen>15:
                    continue
                observations=[]
                if rebound:
                    observations.append(("confirmed_rebound",rebound,{"tf":"1m close; 5m+15m context"}))
                    if previous and previous[0]!=rebound:
                        observations.append(("post_alert_reversal",rebound,{"note":"giro detectado, sin nueva entrada"}))
                if flow:
                    name,side,share,response=flow
                    observations.append((name,side,{"aggressive_share":share,"price_response":response}))
                for name,side,details in observations:
                    n=shadow.execute("""INSERT OR IGNORE INTO observations
                        VALUES (?,?,?,?,?,?,?,NULL)""",(ticker,name,side,seen,expires,
                        previous[0] if previous else None,json.dumps(details))).rowcount
                    if n:log.info("RAFA_TELEGRAM_FLOW_SHADOW hold %s %s %s %s",ticker,name,side,details)
                try:
                    _tg_radar_tick(shadow, session, ticker, seen, expires, bars)
                except Exception as radar_exc:
                    log.info("RAFA_TELEGRAM_RADAR skipped %s (%s)",ticker,type(radar_exc).__name__)
        except Exception as exc:
            log.info("RAFA_TELEGRAM_FLOW_SHADOW skipped %s (%s); alerts unchanged",ticker,type(exc).__name__)


def _flow_shadow_submit(markets, at):
    global _tg_flow_jobs
    if not markets:
        return
    import queue
    try:
        # Count only the currently open BTC contract; never vote on alerts here.
        market=max(markets,key=lambda m:ts(m.get("open_time")) or 0)
        expiry=ts(market.get("close_time"))
        if expiry is None or expiry-at<60:
            return
        if _tg_flow_jobs is None:
            _tg_flow_jobs=_flow_shadow_begin()
        _tg_flow_jobs.put_nowait((market["ticker"],at,expiry))
    except queue.Full:
        pass
    except Exception:
        log.exception("RAFA_TELEGRAM_FLOW_SHADOW enqueue unavailable; alerts unchanged")



# Salto de cotización: observación separada para el dueño; nunca predice ni cursa órdenes.
_TG_JUMP_POLL=6
_TG_JUMP_WINDOW=15
_TG_JUMP_MAX_AGE=12
_tg_jump_targets=()
_tg_jump_thread=None


def _tg_jump_set_targets(markets, now):
    global _tg_jump_targets
    chosen={}
    for m in markets:
        ticker=m.get("ticker")
        if not isinstance(ticker,str):
            continue
        asset="BTC" if ticker.startswith("KXBTC15M-") else "ETH" if ticker.startswith("KXETH15M-") else None
        if asset is None or m.get("status") not in ("active","open"):
            continue
        opened,closes=ts(m.get("open_time")),ts(m.get("close_time"))
        if opened is None or closes is None or not opened<=now<closes or abs(closes-opened-900)>60:
            continue
        if asset not in chosen or closes<chosen[asset][3]:
            chosen[asset]=(asset,ticker,opened,closes)
    _tg_jump_targets=tuple(chosen.values())


def _tg_jump_trade_rows(rows,ticker,start,end,threshold):
    bins,seen={},set()
    for r in rows:
        if not isinstance(r,dict) or r.get("ticker")!=ticker:
            continue
        ident=r.get("trade_id")
        if not isinstance(ident,str) or not ident or ident in seen:
            continue
        try:
            when=datetime.fromisoformat(r["created_time"].replace("Z","+00:00"))
            if when.tzinfo is None:
                continue
            t=when.timestamp()
            p=float(r["yes_price_dollars"])*100
            q=float(r.get("count_fp",r.get("count")))
        except (KeyError,AttributeError,TypeError,ValueError,OverflowError):
            continue
        if not start<=t<end or not (0<p<100 and 0<q and math.isfinite(q)):
            continue
        seen.add(ident)
        second=math.floor(t)
        k=(second,math.floor(p/5))
        n,volume,value=bins.get(k,(0,0,0))
        bins[k]=(n+1,volume+q,value+q*p)
    points=sorted((second,v/s,s) for (second,_),(n,s,v) in bins.items() if n>=2 and s>=100 and math.isfinite(v))
    picks={}
    low=high=None
    j=0
    while j<len(points):
        i=j
        at=points[i][0]
        while j<len(points) and points[j][0]==at:
            j+=1
        current=points[i:j]
        for point in current:
            for side,anchor in (("UP",low),("DOWN",high)):
                if anchor is None:
                    continue
                sign=1 if side=="UP" else -1
                change=sign*(point[1]-anchor[1])
                if change<=0 or change<=picks.get(side,{}).get("delta",0):
                    continue
                picks[side]={"side":side,"at":at,"from_at":anchor[0],"delta":change,
                             "before":anchor[1] if sign==1 else 100-anchor[1],
                             "after":point[1] if sign==1 else 100-point[1],
                             "volume_from":anchor[2],"volume_to":point[2]}
        for point in current:
            if low is None or point[1]<low[1]:
                low=point
            if high is None or point[1]>high[1]:
                high=point
    if not picks and (len(points)<2 or points[0][0]==points[-1][0]):
        return None,[]
    span=round(max((x["delta"] for x in picks.values()),default=0),1)
    return span,[x for x in picks.values() if x["delta"]>=threshold]


def _tg_jump_threshold(db,asset,at):
    rows=db.execute("SELECT ticker,span FROM jump_windows WHERE asset=? AND at>=? AND at<? ORDER BY at DESC LIMIT 120",
                    (asset,at-3*86400,at)).fetchall()
    spans=sorted(r[1] for r in rows if 0<=r[1]<=100)
    return 25 if len(spans)<24 or len({r[0] for r in rows})<6 else min(42,max(25,math.ceil(spans[math.floor((len(spans)-1)*.8)]+8)))


def _tg_jump_init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS jump_windows(asset TEXT NOT NULL,ticker TEXT NOT NULL,at INTEGER NOT NULL,span REAL NOT NULL,PRIMARY KEY(asset,ticker,at));
        CREATE TABLE IF NOT EXISTS jump_notices(asset TEXT NOT NULL,ticker TEXT NOT NULL,at INTEGER NOT NULL,side TEXT NOT NULL,delta REAL NOT NULL,delivered INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(ticker,side,at));
        CREATE INDEX IF NOT EXISTS jump_windows_asset_time ON jump_windows(asset,at);
    """)


def _tg_jump_process(db,asset,ticker,rows,start,end,boot,closes,sender,clock=time.time):
    now=clock()
    if not start>=boot or end-start<2 or not end<=now<closes or now-end>5:
        return (None,0,0)
    period=(end-1)//30*30
    threshold=_tg_jump_threshold(db,asset,period)
    span,events=_tg_jump_trade_rows(rows,ticker,start,end,threshold)
    if span is None:
        return (threshold,0,0)
    # Learn once per 30s/ticker; BTC and ETH never contribute to one another.
    db.execute("INSERT OR IGNORE INTO jump_windows VALUES (?,?,?,?)",(asset,ticker,period,span))
    db.commit()
    sent=0
    for event in sorted(events,key=lambda e:(e["at"],e["delta"]),reverse=True):
        now=clock()
        if not 0<=now-event["at"]<=_TG_JUMP_MAX_AGE or now>=closes or event["from_at"]<boot:
            continue
        side=event["side"]
        # Reserve durably before Telegram: network ambiguity/restarts never cause a resend.
        new=db.execute("""INSERT OR IGNORE INTO jump_notices(asset,ticker,at,side,delta)
                         SELECT ?,?,?,?,? WHERE NOT EXISTS(SELECT 1 FROM jump_notices WHERE ticker=? AND side=? AND at BETWEEN ? AND ?)
                         AND NOT EXISTS(SELECT 1 FROM jump_notices WHERE asset=? AND at BETWEEN ? AND ?)""",
                       (asset,ticker,event["at"],side,event["delta"],ticker,side,event["at"]-12,event["at"]+12,
                        asset,event["at"]-30,event["at"]+30)).rowcount
        db.commit()
        if not new:
            continue
        msg=(f"⚡ Salto de cotización · {asset}\nContrato: {ticker}\n"
             f"{side} negociado: {event['before']:.1f}¢ → {event['after']:.1f}¢ (+{event['delta']:.1f}¢)\n"
             f"Volumen confirmado: {event['volume_from']:.0f} → {event['volume_to']:.0f} contratos · umbral {threshold}¢\n"
             "Observación de movimiento ya ocurrido. No es predicción ni recomendación de entrada.")
        # Existing owner-only Telegram route; never broadcast/subscriber channel.
        ok=bool(sender(msg))
        db.execute("UPDATE jump_notices SET delivered=? WHERE ticker=? AND side=? AND at=?",
                   (int(ok),ticker,side,event["at"]))
        db.commit()
        log.info("RAFA_TG_JUMP event asset=%s ticker=%s side=%s delta=%.1f threshold=%s accepted=%s",
                 asset,ticker,side,event["delta"],threshold,ok)
        sent+=int(ok)
    return (threshold,len(events),sent)


def _tg_jump_fetch(session,ticker,start,end):
    cursor=None
    rows=[]
    for _ in range(2):
        params={"ticker":ticker,"min_ts":start,"max_ts":end,"limit":1000}
        if cursor:
            params["cursor"]=cursor
        r=session.get(BASE+"/markets/trades",params=params,timeout=3,allow_redirects=False)
        if r.status_code==429:
            after=r.headers.get("Retry-After","")
            if after.isdecimal():
                wait=min(86400,max(10,int(after)))
            else:
                from email.utils import parsedate_to_datetime
                try:wait=min(86400,max(10,int(parsedate_to_datetime(after).timestamp()-time.time()+1)))
                except (TypeError,ValueError,OverflowError):wait=30
            return None,wait
        if not r.ok:
            return None,15
        payload=r.json()
        if not isinstance(payload,dict) or not isinstance(payload.get("trades"),list):
            return None,15
        rows.extend(payload["trades"])
        next_cursor=payload.get("cursor")
        if not next_cursor:
            return rows,0
        if next_cursor==cursor or not isinstance(next_cursor,str):
            return None,0
        cursor=next_cursor
    # Incomplete tape cannot support a notice or influence the adaptive baseline.
    return None,0


def _tg_jump_loop():
    boot=math.ceil(time.time())
    path=os.path.join(os.path.dirname(DB_PATH) or ".", "rafa_telegram_quote_jumps_v1.sqlite3")
    session=requests.Session()
    cooldown=last_health=last_error=0
    reads={}
    log.info("RAFA_TG_JUMP v1 started for BTC and ETH (private market observations; no orders)")
    while True:
        tick=time.time()
        try:
            mode,_=daily_bot_schedule()
            if mode!="paused" and not alerts_paused() and tick>=cooldown:
                with sqlite3.connect(path,timeout=1) as db:
                    _tg_jump_init(db)
                    for asset,ticker,opened,closes in _tg_jump_targets:
                        end=math.floor(time.time())
                        start=max(boot,math.ceil(opened),end-_TG_JUMP_WINDOW)
                        if end-start<2 or end>=closes:
                            continue
                        rows,wait=_tg_jump_fetch(session,ticker,start,end)
                        if wait:
                            cooldown=time.time()+wait
                            reads[asset]="rate/error backoff"
                            break
                        if rows is None:
                            reads[asset]="incomplete tape"
                            continue
                        t,n,sent=_tg_jump_process(db,asset,ticker,rows,start,end,boot,closes,notify)
                        reads[asset]={"ticker":ticker,"prints":len(rows),"threshold":t,"events":n,"sent":sent}
                    if tick-last_health>=60:
                        last_health=tick
                        db.execute("DELETE FROM jump_windows WHERE at<?",(int(tick)-7*86400,))
                        db.execute("DELETE FROM jump_notices WHERE at<?",(int(tick)-30*86400,))
                        log.info("RAFA_TG_JUMP health %s",reads)
        except (requests.RequestException,sqlite3.Error,ValueError,TypeError) as exc:
            if tick-last_error>=60:
                last_error=tick
                log.warning("RAFA_TG_JUMP skipped (%s); predictions unchanged",type(exc).__name__)
        time.sleep(max(1,_TG_JUMP_POLL-(time.time()-tick)))


def _tg_jump_start():
    global _tg_jump_thread
    if _tg_jump_thread is None:
        from threading import Thread
        _tg_jump_thread=Thread(target=_tg_jump_loop,daemon=True,name="rafa-telegram-quote-jump")
        _tg_jump_thread.start()


if __name__ == "__main__":
    main()
