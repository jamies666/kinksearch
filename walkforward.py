import argparse
import json
from pathlib import Path

import pandas as pd

from backtest import run_backtest


def main():
    parser = argparse.ArgumentParser(description="Simple walk-forward validation")
    parser.add_argument("--config", required=True)
    parser.add_argument("--csv", required=True)
    parser.add_argument("--symbol", default="BACKTEST")
    parser.add_argument("--windows", type=int, default=4)
    parser.add_argument("--train_frac", type=float, default=0.7)
    args = parser.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    df = pd.read_csv(args.csv)
    n = len(df)
    window = n // args.windows

    reports = []
    for i in range(args.windows):
        start = i * window
        end = n if i == args.windows - 1 else (i + 1) * window
        chunk = df.iloc[start:end].copy()
        split = int(len(chunk) * args.train_frac)
        train = chunk.iloc[:split]
        test = chunk.iloc[split:]

        _, train_metrics = run_backtest(train, cfg, args.symbol)
        _, test_metrics = run_backtest(test, cfg, args.symbol)

        reports.append(
            {
                "window": i + 1,
                "train_trades": train_metrics["trades"],
                "train_pf": train_metrics["profit_factor"],
                "test_trades": test_metrics["trades"],
                "test_pf": test_metrics["profit_factor"],
                "test_net_pnl": test_metrics["net_pnl"],
                "test_max_dd_pct": test_metrics["max_drawdown_pct"],
            }
        )

    out = pd.DataFrame(reports)
    print(out.to_string(index=False))
    print("\nAverages:")
    print(out.mean(numeric_only=True).to_string())


if __name__ == "__main__":
    main()
