import argparse
import sqlite3

import pandas as pd
import plotly.graph_objects as go
import streamlit as st


def load_data(db_path: str, limit: int):
    conn = sqlite3.connect(db_path)
    snapshots = pd.read_sql_query(
        """
        SELECT ts, symbol, price, ema_fast, ema_slow, rsi, atr, volume_ratio,
               spread_bps, in_position, position_side, stop_loss, take_profit,
               equity_estimate, realized_pnl_today, note
        FROM snapshots
        ORDER BY id DESC
        LIMIT ?
        """,
        conn,
        params=(limit,),
    )
    trades = pd.read_sql_query(
        """
        SELECT ts, symbol, side, position_side, amount, price, reason, pnl
        FROM trades
        ORDER BY id DESC
        LIMIT ?
        """,
        conn,
        params=(limit,),
    )
    conn.close()

    if not snapshots.empty:
        snapshots["datetime"] = pd.to_datetime(snapshots["ts"], unit="s", utc=True)
        snapshots = snapshots.sort_values("datetime")
    if not trades.empty:
        trades["datetime"] = pd.to_datetime(trades["ts"], unit="s", utc=True)
        trades = trades.sort_values("datetime", ascending=False)
    return snapshots, trades


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--db", default="scalper.db")
    parser.add_argument("--limit", type=int, default=5000)
    args, _ = parser.parse_known_args()

    st.set_page_config(page_title="KuCoin Futures Scalper Dashboard", layout="wide")
    st.title("📈 KuCoin Futures Multi-Pair Dashboard")

    with st.sidebar:
        db_path = st.text_input("DB path", value=args.db)
        limit = st.number_input("Rows", min_value=200, max_value=50000, value=args.limit, step=200)
        autorefresh = st.checkbox("Auto refresh", value=True)
        refresh_seconds = st.slider("Refresh interval (sec)", min_value=2, max_value=30, value=5)

    snapshots, trades = load_data(db_path, int(limit))
    if snapshots.empty:
        st.warning("Nog geen data gevonden. Start de bot eerst.")
        return

    symbols = sorted(snapshots["symbol"].dropna().unique().tolist())
    selected_symbol = st.selectbox("Symbol", symbols, index=0)

    symbol_snapshots = snapshots[snapshots["symbol"] == selected_symbol].copy()
    symbol_trades = trades[trades["symbol"] == selected_symbol].copy() if not trades.empty else trades

    latest = symbol_snapshots.iloc[-1]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Prijs", f"{latest['price']:.4f}")
    c2.metric("RSI", f"{latest['rsi']:.2f}")
    c3.metric("ATR", f"{latest['atr']:.4f}")
    c4.metric("In positie", "Ja" if int(latest["in_position"]) else "Nee")

    c5, c6, c7, c8 = st.columns(4)
    c5.metric("Position side", str(latest["position_side"]) if pd.notna(latest["position_side"]) else "-")
    c6.metric("Equity estimate", f"{latest['equity_estimate']:.2f}")
    c7.metric("Realized PnL vandaag", f"{latest['realized_pnl_today']:.2f}")
    c8.metric("Spread (bps)", f"{float(latest['spread_bps']) if pd.notna(latest['spread_bps']) else 0.0:.2f}")

    price_fig = go.Figure()
    price_fig.add_trace(go.Scatter(x=symbol_snapshots["datetime"], y=symbol_snapshots["price"], name="Price"))
    price_fig.add_trace(go.Scatter(x=symbol_snapshots["datetime"], y=symbol_snapshots["ema_fast"], name="EMA Fast"))
    price_fig.add_trace(go.Scatter(x=symbol_snapshots["datetime"], y=symbol_snapshots["ema_slow"], name="EMA Slow"))
    if symbol_snapshots["stop_loss"].notnull().any():
        price_fig.add_trace(go.Scatter(x=symbol_snapshots["datetime"], y=symbol_snapshots["stop_loss"], name="Stop Loss", line=dict(dash="dot")))
    if symbol_snapshots["take_profit"].notnull().any():
        price_fig.add_trace(go.Scatter(x=symbol_snapshots["datetime"], y=symbol_snapshots["take_profit"], name="Take Profit", line=dict(dash="dot")))
    price_fig.update_layout(height=420, margin=dict(l=20, r=20, t=30, b=20), title=f"{selected_symbol} Price + EMA")

    rsi_fig = go.Figure()
    rsi_fig.add_trace(go.Scatter(x=symbol_snapshots["datetime"], y=symbol_snapshots["rsi"], name="RSI"))
    rsi_fig.add_hline(y=70, line_dash="dash")
    rsi_fig.add_hline(y=30, line_dash="dash")
    rsi_fig.update_layout(height=420, margin=dict(l=20, r=20, t=30, b=20), title=f"{selected_symbol} RSI")

    eq_fig = go.Figure()
    eq_fig.add_trace(go.Scatter(x=snapshots["datetime"], y=snapshots["equity_estimate"], name="Global Equity"))
    eq_fig.update_layout(height=280, margin=dict(l=20, r=20, t=30, b=20), title="Portfolio Equity")

    a, b = st.columns(2)
    with a:
        st.plotly_chart(price_fig, use_container_width=True)
    with b:
        st.plotly_chart(rsi_fig, use_container_width=True)

    st.plotly_chart(eq_fig, use_container_width=True)

    st.subheader(f"Recente trades ({selected_symbol})")
    if symbol_trades.empty:
        st.info("Nog geen trades voor dit symbool.")
    else:
        st.dataframe(
            symbol_trades[["datetime", "symbol", "position_side", "side", "amount", "price", "reason", "pnl"]],
            use_container_width=True,
        )

    if autorefresh:
        st.caption(f"Auto refresh elke {refresh_seconds}s")
        st.markdown(
            f"""
            <script>
                setTimeout(function() {{
                    window.location.reload();
                }}, {refresh_seconds * 1000});
            </script>
            """,
            unsafe_allow_html=True,
        )


if __name__ == "__main__":
    main()
