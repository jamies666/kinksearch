import argparse
import json
from dataclasses import dataclass
from pathlib import Path

import pandas as pd


@dataclass
class Trade:
    ts: str
    symbol: str
    side: str
    entry: float
    exit: float
    qty: float
    pnl: float
    reason: str


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def rsi(series: pd.Series, period: int) -> pd.Series:
    delta = series.diff()
    up = delta.clip(lower=0)
    down = -delta.clip(upper=0)
    ma_up = up.rolling(period).mean()
    ma_down = down.rolling(period).mean()
    rs = ma_up / ma_down.replace(0, 1e-9)
    return 100 - (100 / (1 + rs))


def atr(df: pd.DataFrame, period: int) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.rolling(period).mean()


def volume_ratio(volume: pd.Series, lookback: int) -> pd.Series:
    return volume / volume.shift(1).rolling(lookback).mean().replace(0, 1e-9)


def run_backtest(df: pd.DataFrame, cfg: dict, symbol: str) -> tuple[pd.DataFrame, dict]:
    data = df.copy()
    data["ema_fast"] = ema(data["close"], cfg["ema_fast_period"])
    data["ema_slow"] = ema(data["close"], cfg["ema_slow_period"])
    data["rsi"] = rsi(data["close"], cfg["rsi_period"])
    data["atr"] = atr(data, cfg["atr_period"])
    data["volume_ratio"] = volume_ratio(data["volume"], cfg["volume_lookback"])

    fee = float(cfg.get("fee_rate", 0.0006))
    slippage = float(cfg.get("slippage_rate", 0.0003))

    balance = float(cfg.get("start_balance", 10000.0))
    peak = balance
    max_dd = 0.0

    position = None
    trades: list[Trade] = []

    for _, row in data.iterrows():
        price = float(row["close"])
        if pd.isna(row["atr"]) or pd.isna(row["rsi"]) or pd.isna(row["ema_slow"]):
            continue

        atr_val = float(row["atr"])
        atr_pct = atr_val / price if price > 0 else 0.0
        vol_ok = float(row["volume_ratio"]) >= float(cfg["min_volume_ratio"])
        volat_ok = atr_pct >= float(cfg["min_atr_pct"])

        long_signal = (
            bool(cfg.get("enable_long", True))
            and row["ema_fast"] > row["ema_slow"]
            and row["rsi"] < cfg["rsi_long_entry_max"]
            and vol_ok
            and volat_ok
        )
        short_signal = (
            bool(cfg.get("enable_short", True))
            and row["ema_fast"] < row["ema_slow"]
            and row["rsi"] > cfg["rsi_short_entry_min"]
            and vol_ok
            and volat_ok
        )

        if position is None and (long_signal or short_signal):
            side = "long" if long_signal else "short"
            stop_dist = atr_val * float(cfg["stop_atr_multiplier"])
            risk_budget = balance * float(cfg["risk_per_trade"])
            qty = (risk_budget / max(stop_dist, 1e-9))
            qty = min(qty, (float(cfg["max_position_usdt"]) * float(cfg.get("leverage", 1))) / price)
            if qty <= 0:
                continue

            entry = price * (1 + slippage if side == "long" else 1 - slippage)
            if side == "long":
                stop_loss = entry - stop_dist
                take_profit = entry + stop_dist * float(cfg["take_profit_rr"])
            else:
                stop_loss = entry + stop_dist
                take_profit = entry - stop_dist * float(cfg["take_profit_rr"])
            position = {
                "side": side,
                "entry": entry,
                "qty": qty,
                "stop": stop_loss,
                "tp": take_profit,
                "extreme": entry,
                "opened_at": row["timestamp"],
            }
            continue

        if position is not None:
            side = position["side"]
            reason = None

            if side == "long":
                position["extreme"] = max(position["extreme"], price)
                trailing = position["extreme"] - (atr_val * float(cfg["trailing_atr_multiplier"]))
                position["stop"] = max(position["stop"], trailing)

                if price <= position["stop"]:
                    reason = "stop_loss"
                elif price >= position["tp"]:
                    reason = "take_profit"
                elif row["rsi"] < cfg["rsi_long_exit_min"] and price > position["entry"]:
                    reason = "momentum_exit"
            else:
                position["extreme"] = min(position["extreme"], price)
                trailing = position["extreme"] + (atr_val * float(cfg["trailing_atr_multiplier"]))
                position["stop"] = min(position["stop"], trailing)

                if price >= position["stop"]:
                    reason = "stop_loss"
                elif price <= position["tp"]:
                    reason = "take_profit"
                elif row["rsi"] > cfg["rsi_short_exit_max"] and price < position["entry"]:
                    reason = "momentum_exit"

            if reason:
                exit_px = price * (1 - slippage if side == "long" else 1 + slippage)
                gross = (exit_px - position["entry"]) * position["qty"] if side == "long" else (position["entry"] - exit_px) * position["qty"]
                fees = (position["entry"] * position["qty"] + exit_px * position["qty"]) * fee
                net = gross - fees
                balance += net

                trades.append(
                    Trade(
                        ts=str(row["timestamp"]),
                        symbol=symbol,
                        side=side,
                        entry=position["entry"],
                        exit=exit_px,
                        qty=position["qty"],
                        pnl=net,
                        reason=reason,
                    )
                )
                position = None

        peak = max(peak, balance)
        dd = (peak - balance) / peak if peak > 0 else 0
        max_dd = max(max_dd, dd)

    trades_df = pd.DataFrame([t.__dict__ for t in trades])
    if trades_df.empty:
        return trades_df, {
            "trades": 0,
            "win_rate": 0.0,
            "profit_factor": 0.0,
            "net_pnl": 0.0,
            "max_drawdown_pct": max_dd * 100,
            "start_balance": cfg.get("start_balance", 10000.0),
            "end_balance": balance,
        }

    wins = trades_df[trades_df["pnl"] > 0]["pnl"].sum()
    losses = -trades_df[trades_df["pnl"] < 0]["pnl"].sum()
    win_rate = (trades_df["pnl"] > 0).mean() * 100
    pf = (wins / losses) if losses > 0 else 0.0

    metrics = {
        "trades": int(len(trades_df)),
        "win_rate": float(win_rate),
        "profit_factor": float(pf),
        "net_pnl": float(trades_df["pnl"].sum()),
        "max_drawdown_pct": float(max_dd * 100),
        "start_balance": float(cfg.get("start_balance", 10000.0)),
        "end_balance": float(balance),
    }
    return trades_df, metrics


def main():
    parser = argparse.ArgumentParser(description="Backtest futures scalper strategy")
    parser.add_argument("--config", required=True)
    parser.add_argument("--csv", required=True, help="CSV with timestamp,open,high,low,close,volume")
    parser.add_argument("--symbol", default="BACKTEST")
    parser.add_argument("--out", default="backtest_trades.csv")
    args = parser.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    df = pd.read_csv(args.csv)

    required = {"timestamp", "open", "high", "low", "close", "volume"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"CSV mist kolommen: {sorted(missing)}")

    trades_df, metrics = run_backtest(df, cfg, args.symbol)

    if not trades_df.empty:
        trades_df.to_csv(args.out, index=False)

    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
