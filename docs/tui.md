# CryptoTrader TUI

![CryptoTrader TUI](tui-screenshot.png)

## Starting the TUI

```bash
python -m cryptotrader.main --tui
```

`--tui` automatically selects the right mode based on whether the service is already running:

| Flags | Mode | Behavior |
|-------|------|----------|
| `--tui` (no service running) | **Full** | Acquires lock; Trader + WS + TUI |
| `--tui` (service running) | **Monitor** (fallback) | Lock-acquire fails; falls through to read-only WS + DB poller + TUI |
| `--monitor-only --tui` | **Monitor** (strict) | Never attempts the lock; always read-only. Use this for any always-on display (e.g. the screen-rotator on the Pi). |

**Full mode** — owns the instance lock, starts its own trader and WebSocket. Trades execute from this process. Use this when running the bot interactively without the systemd service.

**Monitor mode (fallback)** — `--tui` detects that the service holds the lock and starts read-only. A separate WebSocket subscription provides live prices; a DB poller queries for new trades every 3 seconds and feeds them into the trade log. No strategies run, no orders are placed.

**Monitor mode (strict)** — `--monitor-only` refuses to acquire the lock under any circumstances and skips the production-secrets check entirely. Same monitor experience as the fallback, but with **zero possibility** of becoming the live trader through a startup race or service outage. Required for any process running alongside `cryptotrader.service` (see `docs/screen-rotator.md`).

```
# Service running via systemd:
python -m cryptotrader.main --tui
# 2026-04-06 09:00:00 INFO __main__ — Service already running — starting in monitor mode (read-only)
```

### On the Pi

Copy the whole line. It is **one command**, not two:

```bash
# Production
cd /opt/cryptotrader && sudo -u cryptotrader venv/bin/python -m cryptotrader.main --monitor-only --tui

# Staging
cd /opt/cryptotrader-staging && sudo -u cryptotrader venv/bin/python -m cryptotrader.main --monitor-only --tui
```

Each part is needed:

| Part | Why |
|------|-----|
| `cd /opt/cryptotrader` | The bot finds `.env`, `config/` and the database relative to this directory. |
| `sudo -u cryptotrader` | Runs **the rest of the line** as the `cryptotrader` user, who owns `.env` and the database (both mode `0600`). Sudo asks for your password. |
| `venv/bin/python` | The deploy's virtualenv, which holds the bot's dependencies. |
| `--monitor-only --tui` | Read-only TUI. Never takes the trading lock from the running service. |

Three mistakes, and the error each gives:

| You typed | Error | Fix |
|-----------|-------|-----|
| `python -m cryptotrader.main …` | `ModuleNotFoundError: No module named 'pydantic'` | Plain `python` is the system interpreter. Use `venv/bin/python`. |
| `venv/bin/python -m cryptotrader.main …` | `PermissionError: [Errno 13] Permission denied: '.env'` | Your login user can't read `.env`. Put `sudo -u cryptotrader` in front. |
| `sudo -u cryptotrader` on its own | `usage: sudo -h \| -K \| -k \| -V …` | Sudo needs the command after the user name, on the same line. |

If running over SSH, use `tmux` or `screen` to keep the session alive:
```bash
tmux new -s trader
cd /opt/cryptotrader && sudo -u cryptotrader venv/bin/python -m cryptotrader.main --monitor-only --tui
# detach: Ctrl-B D  |  reattach: tmux attach -t trader
```

To display the TUI on a directly connected monitor (e.g. on the Pi itself), launch it on a virtual terminal via `openvt`:
```bash
sudo openvt -c 1 -f -s -- tmux new-session -s cryptotrader 'cd /opt/cryptotrader && venv/bin/python -m cryptotrader.main --monitor-only --tui --hide-stats'
```

`-c 1` targets tty1, `-f` forces use of the VT even if in use, `-s` switches the display to it. The tmux session can still be attached from SSH:
```bash
tmux attach -t cryptotrader
```

### Panel visibility flags

Individual panels can be hidden at startup. Hidden panels remain in the DOM and can be toggled back on with their keyboard shortcut at any time.

```bash
python -m cryptotrader.main --tui --hide-weekly --hide-stats
```

| Flag | Panel hidden |
|------|-------------|
| `--hide-prices` | Live Prices |
| `--hide-weekly` | Past 7 Days |
| `--hide-balance` | Account Balance |
| `--hide-health` | Service Health |
| `--hide-positions` | Open Positions |
| `--hide-trades` | Trade Log |
| `--hide-stats` | Test Statistics |

Flags can be combined freely. Hiding a panel that doesn't exist in the current mode (e.g. `--hide-balance` in test mode) is silently ignored.

---

## Layout

### Test mode

```
┌─ Live Prices ──────────────────┐ ┌─ Past 7 Days ──────────────────┐
│ Pair     Bid      Ask    Last  │ │ Pair     Buys  Sells            │
│ BTC/USD  84230    84231  84230 │ │ BTC/USD    12      9            │
│ ETH/USD   2145     2146   2145 │ │ ETH/USD     4      3            │
└────────────────────────────────┘ │ TOTAL       16     12           │
                                   └────────────────────────────────┘
┌─ Trade Log ───────────────────────┐ ┌─ Test Statistics ──────────────────┐
│ BUY   BTC/USD  0.00100 @ 84230   │ │ threshold     B:12 S:12  58.3% +$0.01│
│   [ema           ]  test  12:34  │ │ ema           B:4  S:4   75.0% +$0.00│
│ DEPOSIT  A$800.00 → $512.50      │ │ bollinger     B:3  S:0              │
│   rate 0.6406  fee $1.54  12:30  │ │ trend_pullback  no trades yet       │
└───────────────────────────────────┘ └────────────────────────────────────┘
TZ: Local  ·  Built: 2026-03-30 15:42
 t  Toggle UTC/Local    tab  Switch Panel
```

### Production mode

```
┌─ Live Prices ──────────────────┐ ┌─ Past 7 Days ──────────┐ ┌─ Account Balance ──┐
│ Pair     Bid      Ask    Last  │ │ Pair     Buys  Sells    │ │ USD   $1,234.56     │
│ BTC/USD  84230    84231  84230 │ │ BTC/USD    12      9    │ │ BTC  0.00500000     │
│ ETH/USD   2145     2146   2145 │ │ TOTAL      12      9    │ │ ETH  0.05000000     │
└────────────────────────────────┘ └────────────────────────┘ └────────────────────┘
┌─ Trade Log ────────────────────────────────────────────────────────────────────────┐
│ BUY   BTC/USD  0.00059 @ 84230.00  [bollinger      ]  production  12:34:56        │
│ DEPOSIT  A$800.00 → $512.50  rate 0.6406  fee $1.54  12:30:00                     │
└────────────────────────────────────────────────────────────────────────────────────┘
TZ: Local  ·  Built: 2026-03-30 15:42
 t  Toggle UTC/Local    tab  Switch Panel
```

---

## Panels

### Live Prices

One row per configured currency pair, updated in-place on every price tick from Kraken.

Columns: `Pair` · `Bid` · `Ask` · `Last` · `Updated`

### Past 7 Days

Trade count summary for the last 7 days, refreshed every 30 seconds. Shows buys and sells per pair plus a TOTAL row.

### Account Balance *(production mode only)*

Live Kraken account balance, refreshed every 30 seconds. Dust amounts below display thresholds are hidden.

### Open Positions

What the trade log says is held right now, one row per pair and strategy, or
`flat` when nothing is. Lots come from the same FIFO matcher as realized P&L, so
a row's unrealised figure is what the sell would record if it filled at the
current bid: net of the lots' entry fees and a taker exit fee. Prices re-mark on
every tick; the lots are re-read every 10 seconds and on each new trade.

Columns: `Pair` · `Strategy` · `Qty` · `Entry` (average of open lots) · `Held`
(since the oldest open lot) · `Bid` · `Unreal P&L` · `Stop`

`Stop` is the strategy's stop-loss price, measured from its latest open entry
as the strategy itself does, with the bid's distance above it. It turns red
inside 2%, and goes negative once the bid is through it: the bollinger stop acts
on the hourly close unless `stop_on_tick` is set. Manual buys show no stop.

### Trade Log

Scrolling log of trades and deposits, capped at 500 entries. Shows history from the database on startup, then appends live trades as they fire. Deposits (recorded via `cryptotrader-deposit`) are interleaved chronologically.

Trade line format:
```
SIDE  PAIR     QUANTITY  @      PRICE  [strategy      ]  mode  HH:MM:SS
BUY   BTC/USD  0.00100  @  84230.00   [ema            ]  test  12:34:56
```

Deposit line format:
```
DEPOSIT  A$800.00 → $512.50  rate 0.6406  fee $1.54  HH:MM:SS
```

### Test Statistics *(test mode only)*

Per-strategy summary refreshed every 5 seconds:

```
threshold        B:12 S:12   58.3%  P&L +$0.0142
ema              B:4  S:4    75.0%  P&L +$0.0089
bollinger        B:3  S:0
trend_pullback   no trades yet
```

Columns: strategy name · buy count · sell count · win rate · cumulative P&L

Win rate and P&L only appear once at least one BUY+SELL round-trip has completed. Open BUYs with no matching SELL are visible immediately via the `B:N` count.

---

## Key Bindings

### General

| Key | Action |
|-----|--------|
| `t` | Toggle timestamps between local timezone and UTC |
| `tab` | Cycle focus between panels |
| `q` / `ctrl-c` | Quit |

Current timezone is shown in the status bar. Switching timezone re-renders the entire trade log.

### Panel toggles

Each panel can be toggled on/off at runtime. Hidden panels retain their state and resume live updates when shown again.

| Key | Panel |
|-----|-------|
| `p` | Live Prices |
| `w` | Past 7 Days |
| `b` | Account Balance |
| `h` | Service Health |
| `o` | Open Positions |
| `l` | Trade Log |
| `s` | Test Statistics |

Toggling a panel that doesn't exist in the current mode (e.g. `b` in test mode) has no effect. Panel toggles are not shown in the footer — use `--hide-*` flags to set the initial state at startup.

### 30-day price chart (`g`)

`g` opens a full-screen chart of the last 30 days of hourly closes for every
configured pair, with the trade log's buys (▲ green) and sells (▼ red) drawn
over the line. It works in monitor mode.

| Key | Action |
|-----|--------|
| `a` | Switch between % change (all pairs on one axis) and absolute prices (one panel per pair) |
| `r` | Refetch, bypassing the one-hour cache |
| `esc` / `g` / `q` | Back to the dashboard |

Prices come from Kraken's public OHLC endpoint, which needs no API key. One
request per pair returns 720 hourly candles, which is exactly 30 days. Results
are cached for an hour. If Kraken can't be reached, the chart falls back to the
candles the bot stored, and a ⚠ line under the status says so: stored candles
have gaps wherever the bot was not running.

---

## Status Bar

```
TZ: Local  ·  Built: 2026-03-30 15:42
```

Shows the active timezone and the build timestamp of the installed package.

---

## Data Flow

### Full mode

```
Kraken WS ──► price_queue ──► Trader ──► tui_price_queue ──► PricePanel, PositionsPanel (marks)
                                    └──► trade_queue ─────► TradeLogPanel (live)
SQLite (WAL) ◄──────────────────────────────────────────── TradeLogPanel (history)
             ◄──────────────────────────────────────────── WeeklySummaryPanel (30s)
             ◄──────────────────────────────────────────── PositionsPanel (lots: 10s + on each trade)
             ◄──────────────────────────────────────────── StatsPanel (5s, test only)
Kraken REST ◄───────────────────────────────────────────── BalancePanel (30s, prod)
```

### Monitor mode

```
Kraken WS ──► price_queue ──────────────────────────────── PricePanel, PositionsPanel (marks)
DB poller (every 3s) ──► trade_queue ───────────────────── TradeLogPanel (live)
SQLite (WAL) ◄──────────────────────────────────────────── TradeLogPanel (history)
             ◄──────────────────────────────────────────── WeeklySummaryPanel (30s)
             ◄──────────────────────────────────────────── PositionsPanel (lots: 10s + on each trade)
             ◄──────────────────────────────────────────── StatsPanel (5s, test only)
Kraken REST ◄───────────────────────────────────────────── BalancePanel (30s, prod)
```

- In full mode, price ticks go through the Trader before reaching the TUI so the Trader always gets first access. If the TUI falls behind, ticks are dropped silently from the TUI queue (`maxsize=100`) without blocking the engine.
- In monitor mode, the price queue feeds the TUI directly (no Trader). New trades appear with up to 3 seconds of latency from when the service executes them.
- Stats and history panels read directly from SQLite in both modes.

---

## Modes

### Trading mode

Set in `config/settings.toml` under `[mode] active`:

| Mode | Behaviour |
|------|-----------|
| `test` | All strategies run simultaneously per pair. No real orders. Stats panel visible. Balance panel hidden. |
| `production` | Single configured strategy per pair. Real orders sent to Kraken. Balance panel visible. Stats panel hidden. |

### Launch mode

Detected automatically from the instance lock — no flag needed:

| Launch mode | When | Trader | Orders |
|-------------|------|--------|--------|
| Full | No service running | Started | Yes (per trading mode) |
| Monitor | Service already running | Not started | Never |

---

## Recording Deposits

AUD→USD deposits are recorded manually and appear in the trade log:

```bash
cryptotrader-deposit --aud 800.00 --usd 512.50
cryptotrader-deposit --aud 800.00 --usd 512.50 --fee 1.54 --notes "March top-up"
cryptotrader-deposit --aud 800.00 --usd 512.50 --timestamp 2026-03-30T14:00:00
```

See `scripts/deposit.py` for full usage.
