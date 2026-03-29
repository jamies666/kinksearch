# KuCoin Futures Multi-Pair Scalper + Dashboard

Je wilde de bot “solide” maken. Daarom is de setup nu opgesplitst in 3 lagen:

1. **Execution bot (`bot.py`)** voor live/dry-run trading.
2. **Monitoring (`dashboard.py`)** voor observability.
3. **Research (`backtest.py` + `walkforward.py`)** om edge objectief te valideren.

## 1) Live execution (bot)

Features:

- Multi-pair futures (`symbols`)
- Long + short (`enable_long`, `enable_short`)
- ATR-based sizing + SL/TP + trailing stop
- Daily loss cap, cooldown, max trade duration
- **Spread filter (`max_spread_bps`)** om slechte fills in wide markets te vermijden

Start:

```bash
python bot.py --config config.json
```

## 2) Dashboard

```bash
streamlit run dashboard.py -- --db scalper.db --limit 5000
```

Toont o.a.:

- prijs/EMA/RSI
- spread (bps)
- position side (long/short)
- equity + realized PnL
- tradehistorie

## 3) Backtest & walk-forward (edge validatie)

### Input data
CSV met kolommen:

- `timestamp,open,high,low,close,volume`

### Backtest run

```bash
python backtest.py --config config.json --csv data.csv --symbol BTC/USDT:USDT --out trades.csv
```

Output:

- metrics JSON in terminal (`trades`, `win_rate`, `profit_factor`, `net_pnl`, `max_drawdown_pct`, etc.)
- optioneel trade log CSV

### Walk-forward validatie

```bash
python walkforward.py --config config.json --csv data.csv --symbol BTC/USDT:USDT --windows 4 --train_frac 0.7
```

Geeft per window train/test performance en gemiddelde score.

## Bestanden downloadbaar maken (ZIP)

Je kunt een schone downloadbare ZIP van de huidige branch maken met:

```bash
./scripts/make_release.sh
```

Dit maakt:

- `dist/kinksearch-bot.zip`

Je kunt dit bestand direct uploaden naar GitHub Releases, delen met anderen, of lokaal downloaden/kopiëren.

## Config highlights

Belangrijkste velden in `config.example.json`:

- markt: `symbols`, `timeframe`, `leverage`
- signalen: `ema_*`, `rsi_*`, `atr_*`, `min_volume_ratio`, `max_spread_bps`
- risico: `risk_per_trade`, `max_position_usdt`, `stop_atr_multiplier`, `take_profit_rr`
- validatie: `start_balance`, `fee_rate`, `slippage_rate`

## Belangrijk

- Geen enkele strategie is automatisch winstgevend.
- “Solide edge” betekent: consistent positief in backtest + walk-forward + paper trading.
- Start altijd met `dry_run: true`.
