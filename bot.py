import argparse
import json
import math
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import ccxt


@dataclass
class Position:
    symbol: str
    side: str  # long | short
    amount: float
    entry_price: float
    stop_loss: float
    take_profit: float
    extreme_price: float
    opened_at: float


@dataclass
class SignalSnapshot:
    symbol: str
    price: float
    ema_fast: float
    ema_slow: float
    rsi: float
    atr: float
    volume_ratio: float
    spread_bps: float


class DashboardStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._init_db()

    def _connect(self):
        return sqlite3.connect(self.db_path)

    def _column_exists(self, conn, table: str, column: str) -> bool:
        cur = conn.cursor()
        cur.execute(f"PRAGMA table_info({table})")
        cols = [r[1] for r in cur.fetchall()]
        return column in cols

    def _init_db(self):
        conn = self._connect()
        cur = conn.cursor()

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                price REAL NOT NULL,
                ema_fast REAL NOT NULL,
                ema_slow REAL NOT NULL,
                rsi REAL NOT NULL,
                atr REAL NOT NULL,
                volume_ratio REAL NOT NULL,
                spread_bps REAL,
                in_position INTEGER NOT NULL,
                position_side TEXT,
                stop_loss REAL,
                take_profit REAL,
                equity_estimate REAL NOT NULL,
                realized_pnl_today REAL NOT NULL,
                note TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                position_side TEXT,
                amount REAL NOT NULL,
                price REAL NOT NULL,
                reason TEXT,
                pnl REAL
            )
            """
        )

        # lightweight migrations for older local DBs
        if not self._column_exists(conn, "snapshots", "position_side"):
            cur.execute("ALTER TABLE snapshots ADD COLUMN position_side TEXT")
        if not self._column_exists(conn, "snapshots", "spread_bps"):
            cur.execute("ALTER TABLE snapshots ADD COLUMN spread_bps REAL")
        if not self._column_exists(conn, "trades", "position_side"):
            cur.execute("ALTER TABLE trades ADD COLUMN position_side TEXT")

        conn.commit()
        conn.close()

    def insert_snapshot(
        self,
        *,
        snapshot: SignalSnapshot,
        in_position: bool,
        position_side: Optional[str],
        stop_loss: Optional[float],
        take_profit: Optional[float],
        equity_estimate: float,
        realized_pnl_today: float,
        note: str = "",
    ):
        conn = self._connect()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO snapshots (
                ts, symbol, price, ema_fast, ema_slow, rsi, atr, volume_ratio,
                spread_bps, in_position, position_side, stop_loss, take_profit, equity_estimate,
                realized_pnl_today, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(time.time()),
                snapshot.symbol,
                snapshot.price,
                snapshot.ema_fast,
                snapshot.ema_slow,
                snapshot.rsi,
                snapshot.atr,
                snapshot.volume_ratio,
                snapshot.spread_bps,
                1 if in_position else 0,
                position_side,
                stop_loss,
                take_profit,
                equity_estimate,
                realized_pnl_today,
                note,
            ),
        )
        conn.commit()
        conn.close()

    def insert_trade(
        self,
        *,
        symbol: str,
        side: str,
        position_side: Optional[str],
        amount: float,
        price: float,
        reason: str = "",
        pnl: Optional[float] = None,
    ):
        conn = self._connect()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO trades (ts, symbol, side, position_side, amount, price, reason, pnl)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (int(time.time()), symbol, side, position_side, amount, price, reason, pnl),
        )
        conn.commit()
        conn.close()


class KuCoinFuturesMultiScalper:
    def __init__(self, config: dict):
        self.config = config
        self.symbols: List[str] = config["symbols"]
        self.timeframe = config["timeframe"]
        self.candle_limit = int(config.get("candle_limit", 400))
        self.poll_interval = int(config.get("poll_interval_seconds", 8))
        self.dry_run = bool(config.get("dry_run", True))

        self.enable_long = bool(config.get("enable_long", True))
        self.enable_short = bool(config.get("enable_short", True))

        self.dashboard_enabled = bool(config.get("dashboard_enabled", True))
        self.dashboard_db_path = config.get("dashboard_db_path", "scalper.db")
        self.store = DashboardStore(self.dashboard_db_path) if self.dashboard_enabled else None

        self.ema_fast_period = int(config["ema_fast_period"])
        self.ema_slow_period = int(config["ema_slow_period"])
        self.rsi_period = int(config["rsi_period"])
        self.rsi_long_entry_max = float(config["rsi_long_entry_max"])
        self.rsi_long_exit_min = float(config["rsi_long_exit_min"])
        self.rsi_short_entry_min = float(config["rsi_short_entry_min"])
        self.rsi_short_exit_max = float(config["rsi_short_exit_max"])
        self.atr_period = int(config["atr_period"])
        self.min_atr_pct = float(config["min_atr_pct"])
        self.volume_lookback = int(config["volume_lookback"])
        self.min_volume_ratio = float(config["min_volume_ratio"])
        self.max_spread_bps = float(config.get("max_spread_bps", 8.0))

        self.risk_per_trade = float(config["risk_per_trade"])
        self.max_position_usdt = float(config["max_position_usdt"])
        self.stop_atr_multiplier = float(config["stop_atr_multiplier"])
        self.take_profit_rr = float(config["take_profit_rr"])
        self.trailing_atr_multiplier = float(config["trailing_atr_multiplier"])
        self.cooldown_seconds = int(config["cooldown_seconds"])
        self.max_daily_loss_pct = float(config["max_daily_loss_pct"])
        self.max_trade_duration_seconds = int(config["max_trade_duration_seconds"])
        self.leverage = int(config.get("leverage", 3))

        self._validate_config()

        self.exchange = ccxt.kucoinfutures(
            {
                "apiKey": config["api_key"],
                "secret": config["api_secret"],
                "password": config["api_passphrase"],
                "enableRateLimit": True,
            }
        )

        self.positions: Dict[Tuple[str, str], Position] = {}
        self.last_exit_time: Dict[Tuple[str, str], float] = {}
        self.day_start_equity: Optional[float] = None
        self.day_anchor_date: Optional[str] = None
        self.realized_pnl_today: float = 0.0

        if not self.dry_run:
            for symbol in self.symbols:
                try:
                    self.exchange.set_leverage(self.leverage, symbol)
                except Exception as exc:
                    print(f"[WARN] set_leverage failed for {symbol}: {exc}")

    def _validate_config(self):
        if not self.symbols:
            raise ValueError("Minimaal 1 symbool in symbols vereist")
        if self.ema_fast_period >= self.ema_slow_period:
            raise ValueError("ema_fast_period moet kleiner zijn dan ema_slow_period")
        if not (0 < self.risk_per_trade <= 0.05):
            raise ValueError("risk_per_trade moet tussen 0 en 0.05 liggen")
        if self.max_position_usdt <= 0:
            raise ValueError("max_position_usdt moet > 0 zijn")
        if self.take_profit_rr <= 0:
            raise ValueError("take_profit_rr moet > 0 zijn")
        if self.stop_atr_multiplier <= 0 or self.trailing_atr_multiplier <= 0:
            raise ValueError("ATR multipliers moeten > 0 zijn")
        if not self.enable_long and not self.enable_short:
            raise ValueError("Zet enable_long en/of enable_short aan")

    def log_snapshot(self, s: SignalSnapshot, note: str = ""):
        if not self.store:
            return

        pos_side = None
        pos = self.positions.get((s.symbol, "long")) or self.positions.get((s.symbol, "short"))
        if pos:
            pos_side = pos.side

        self.store.insert_snapshot(
            snapshot=s,
            in_position=pos is not None,
            position_side=pos_side,
            stop_loss=pos.stop_loss if pos else None,
            take_profit=pos.take_profit if pos else None,
            equity_estimate=self.get_equity_estimate(),
            realized_pnl_today=self.realized_pnl_today,
            note=note,
        )

    def log_trade(
        self, symbol: str, side: str, position_side: Optional[str], amount: float, price: float, reason: str, pnl=None
    ):
        if not self.store:
            return
        self.store.insert_trade(
            symbol=symbol,
            side=side,
            position_side=position_side,
            amount=amount,
            price=price,
            reason=reason,
            pnl=pnl,
        )

    def fetch_ohlcv(self, symbol: str):
        candles = self.exchange.fetch_ohlcv(symbol, timeframe=self.timeframe, limit=self.candle_limit)
        if len(candles) < self.ema_slow_period + 5:
            raise ValueError(f"Onvoldoende candles voor {symbol}")
        return candles

    @staticmethod
    def ema(values, period: int) -> float:
        if len(values) < period:
            raise ValueError("Niet genoeg data voor EMA")
        multiplier = 2 / (period + 1)
        ema_value = sum(values[:period]) / period
        for price in values[period:]:
            ema_value = (price - ema_value) * multiplier + ema_value
        return ema_value

    @staticmethod
    def rsi(values, period: int) -> float:
        if len(values) < period + 1:
            raise ValueError("Niet genoeg data voor RSI")
        gains = 0.0
        losses = 0.0
        for i in range(-period, 0):
            diff = values[i] - values[i - 1]
            if diff > 0:
                gains += diff
            else:
                losses -= diff
        avg_gain = gains / period
        avg_loss = losses / period
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return 100 - (100 / (1 + rs))

    @staticmethod
    def atr(candles, period: int) -> float:
        if len(candles) < period + 1:
            raise ValueError("Niet genoeg data voor ATR")
        true_ranges = []
        for i in range(1, len(candles)):
            high = candles[i][2]
            low = candles[i][3]
            prev_close = candles[i - 1][4]
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
            true_ranges.append(tr)
        return sum(true_ranges[-period:]) / period

    @staticmethod
    def volume_ratio(candles, lookback: int) -> float:
        if len(candles) < lookback + 1:
            raise ValueError("Niet genoeg data voor volume ratio")
        last_volume = candles[-1][5]
        avg_volume = sum(c[5] for c in candles[-lookback - 1 : -1]) / lookback
        return (last_volume / avg_volume) if avg_volume else 0.0

    def fetch_snapshot(self, symbol: str) -> SignalSnapshot:
        candles = self.fetch_ohlcv(symbol)
        closes = [c[4] for c in candles]
        return SignalSnapshot(
            symbol=symbol,
            price=closes[-1],
            ema_fast=self.ema(closes, self.ema_fast_period),
            ema_slow=self.ema(closes, self.ema_slow_period),
            rsi=self.rsi(closes, self.rsi_period),
            atr=self.atr(candles, self.atr_period),
            volume_ratio=self.volume_ratio(candles, self.volume_lookback),
            spread_bps=self.get_spread_bps(symbol),
        )

    def get_free_quote_balance(self) -> float:
        balance = self.exchange.fetch_balance()
        usdt = balance.get("USDT", {})
        return float(usdt.get("free", 0.0))

    def get_mid_price(self, symbol: str) -> float:
        ticker = self.exchange.fetch_ticker(symbol)
        bid = ticker.get("bid")
        ask = ticker.get("ask")
        last = ticker.get("last")
        if bid and ask:
            return float((bid + ask) / 2)
        return float(last)

    def get_spread_bps(self, symbol: str) -> float:
        ticker = self.exchange.fetch_ticker(symbol)
        bid = ticker.get("bid")
        ask = ticker.get("ask")
        if not bid or not ask or bid <= 0:
            return 0.0
        return float(((ask - bid) / bid) * 10_000)

    def get_equity_estimate(self) -> float:
        return self.get_free_quote_balance()

    def calc_order_size(self, entry_price: float, stop_distance: float) -> float:
        if stop_distance <= 0:
            return 0.0
        free_quote = self.get_free_quote_balance()
        risk_budget = free_quote * self.risk_per_trade
        risk_based_size = risk_budget / stop_distance
        cap_based_size = (self.max_position_usdt * self.leverage) / entry_price
        raw_size = min(risk_based_size, cap_based_size)
        if raw_size <= 0:
            return 0.0
        return math.floor(raw_size * 10000) / 10000

    def place_entry_order(self, symbol: str, position_side: str, amount: float):
        if amount <= 0:
            return None
        side = "buy" if position_side == "long" else "sell"
        if self.dry_run:
            print(f"[DRY] ENTRY {position_side.upper()} {symbol} amount={amount}")
            return {"id": f"dry-entry-{position_side}"}
        order = self.exchange.create_order(symbol, "market", side, amount)
        print(f"[LIVE] ENTRY {position_side} {symbol} id={order.get('id')}")
        return order

    def place_exit_order(self, symbol: str, position_side: str, amount: float):
        if amount <= 0:
            return None
        side = "sell" if position_side == "long" else "buy"
        if self.dry_run:
            print(f"[DRY] EXIT {position_side.upper()} {symbol} amount={amount}")
            return {"id": f"dry-exit-{position_side}"}
        order = self.exchange.create_order(symbol, "market", side, amount, params={"reduceOnly": True})
        print(f"[LIVE] EXIT {position_side} {symbol} id={order.get('id')}")
        return order

    def can_trade_today(self) -> bool:
        now_date = datetime.now(timezone.utc).date().isoformat()
        if self.day_anchor_date != now_date:
            self.day_anchor_date = now_date
            self.realized_pnl_today = 0.0
            self.day_start_equity = self.get_equity_estimate()
        if not self.day_start_equity or self.day_start_equity <= 0:
            return True
        max_loss = self.day_start_equity * self.max_daily_loss_pct
        return self.realized_pnl_today > -max_loss

    def should_open_long(self, s: SignalSnapshot) -> bool:
        if not self.enable_long:
            return False
        cooldown_key = (s.symbol, "long")
        cooldown_ok = (time.time() - self.last_exit_time.get(cooldown_key, 0.0)) >= self.cooldown_seconds
        trend_ok = s.ema_fast > s.ema_slow
        momentum_ok = s.rsi < self.rsi_long_entry_max
        volatility_ok = (s.atr / s.price) >= self.min_atr_pct
        volume_ok = s.volume_ratio >= self.min_volume_ratio
        spread_ok = s.spread_bps <= self.max_spread_bps
        return cooldown_ok and trend_ok and momentum_ok and volatility_ok and volume_ok and spread_ok

    def should_open_short(self, s: SignalSnapshot) -> bool:
        if not self.enable_short:
            return False
        cooldown_key = (s.symbol, "short")
        cooldown_ok = (time.time() - self.last_exit_time.get(cooldown_key, 0.0)) >= self.cooldown_seconds
        trend_ok = s.ema_fast < s.ema_slow
        momentum_ok = s.rsi > self.rsi_short_entry_min
        volatility_ok = (s.atr / s.price) >= self.min_atr_pct
        volume_ok = s.volume_ratio >= self.min_volume_ratio
        spread_ok = s.spread_bps <= self.max_spread_bps
        return cooldown_ok and trend_ok and momentum_ok and volatility_ok and volume_ok and spread_ok

    def open_position(self, s: SignalSnapshot, position_side: str):
        key = (s.symbol, position_side)
        if key in self.positions:
            return

        stop_distance = s.atr * self.stop_atr_multiplier
        amount = self.calc_order_size(s.price, stop_distance)
        if amount <= 0:
            return

        order = self.place_entry_order(s.symbol, position_side, amount)
        if not order:
            return

        if position_side == "long":
            stop_loss = s.price - stop_distance
            take_profit = s.price + (stop_distance * self.take_profit_rr)
        else:
            stop_loss = s.price + stop_distance
            take_profit = s.price - (stop_distance * self.take_profit_rr)

        self.positions[key] = Position(
            symbol=s.symbol,
            side=position_side,
            amount=amount,
            entry_price=s.price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            extreme_price=s.price,
            opened_at=time.time(),
        )
        trade_side = "buy" if position_side == "long" else "sell"
        self.log_trade(s.symbol, trade_side, position_side, amount, s.price, "entry")
        print(
            f"[POS] OPEN {position_side.upper()} {s.symbol} amount={amount} entry={s.price:.4f} "
            f"sl={stop_loss:.4f} tp={take_profit:.4f}"
        )

    def update_trailing_stop(self, pos: Position, price: float, atr_value: float):
        if pos.side == "long":
            pos.extreme_price = max(pos.extreme_price, price)
            new_stop = pos.extreme_price - (atr_value * self.trailing_atr_multiplier)
            pos.stop_loss = max(pos.stop_loss, new_stop)
        else:
            pos.extreme_price = min(pos.extreme_price, price)
            new_stop = pos.extreme_price + (atr_value * self.trailing_atr_multiplier)
            pos.stop_loss = min(pos.stop_loss, new_stop)

    def close_position(self, pos: Position, exit_price: float, reason: str):
        key = (pos.symbol, pos.side)
        order = self.place_exit_order(pos.symbol, pos.side, pos.amount)
        if not order:
            return

        pnl = ((exit_price - pos.entry_price) * pos.amount) if pos.side == "long" else ((pos.entry_price - exit_price) * pos.amount)
        self.realized_pnl_today += pnl

        trade_side = "sell" if pos.side == "long" else "buy"
        self.log_trade(pos.symbol, trade_side, pos.side, pos.amount, exit_price, reason, pnl)
        print(f"[POS] CLOSE {pos.side.upper()} {pos.symbol} reason={reason} pnl={pnl:.4f}")

        self.positions.pop(key, None)
        self.last_exit_time[key] = time.time()

    def manage_position(self, pos: Position, s: SignalSnapshot):
        self.update_trailing_stop(pos, s.price, s.atr)
        age = time.time() - pos.opened_at

        if pos.side == "long":
            if s.price <= pos.stop_loss:
                self.close_position(pos, s.price, "stop_loss")
                return
            if s.price >= pos.take_profit:
                self.close_position(pos, s.price, "take_profit")
                return
            if s.rsi < self.rsi_long_exit_min and s.price > pos.entry_price:
                self.close_position(pos, s.price, "momentum_exit")
                return
        else:
            if s.price >= pos.stop_loss:
                self.close_position(pos, s.price, "stop_loss")
                return
            if s.price <= pos.take_profit:
                self.close_position(pos, s.price, "take_profit")
                return
            if s.rsi > self.rsi_short_exit_max and s.price < pos.entry_price:
                self.close_position(pos, s.price, "momentum_exit")
                return

        if age >= self.max_trade_duration_seconds:
            self.close_position(pos, s.price, "time_stop")

    def step_symbol(self, symbol: str):
        s = self.fetch_snapshot(symbol)
        print(
            f"[MKT] {symbol} p={s.price:.4f} emaF={s.ema_fast:.4f} emaS={s.ema_slow:.4f} "
            f"rsi={s.rsi:.2f} atr={s.atr:.4f} volR={s.volume_ratio:.2f} spread={s.spread_bps:.2f}bps"
        )

        note = "idle"

        for side in ("long", "short"):
            key = (symbol, side)
            pos = self.positions.get(key)
            if pos:
                self.manage_position(pos, s)
                note = f"manage_{side}"

        if self.can_trade_today():
            if self.should_open_long(s):
                self.open_position(s, "long")
                note = "entry_long"
            if self.should_open_short(s):
                self.open_position(s, "short")
                note = "entry_short" if note == "idle" else f"{note}+entry_short"

        self.log_snapshot(s, note=note)

    def run(self):
        print("[INFO] KuCoin futures multi scalper gestart")
        print(f"[INFO] symbols={self.symbols} tf={self.timeframe} dry_run={self.dry_run}")
        print(f"[INFO] long={self.enable_long} short={self.enable_short} leverage={self.leverage}")
        if self.dashboard_enabled:
            print(f"[INFO] Dashboard DB: {self.dashboard_db_path}")

        while True:
            try:
                for symbol in self.symbols:
                    self.step_symbol(symbol)
            except KeyboardInterrupt:
                print("\n[INFO] Handmatige stop")
                break
            except Exception as exc:
                print(f"[ERROR] {exc}")
            time.sleep(self.poll_interval)


def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def main():
    parser = argparse.ArgumentParser(description="KuCoin futures multi-pair scalper")
    parser.add_argument("--config", required=True, help="Pad naar config.json")
    args = parser.parse_args()

    config = load_config(args.config)
    bot = KuCoinFuturesMultiScalper(config)
    bot.run()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[FATAL] {exc}")
        sys.exit(1)
