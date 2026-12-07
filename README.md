# LongTail Scout

An MCP server that gives AI agents **CoinGecko long-tail coverage**: 21,000+ coins and 51M+ tokens, with a transparent risk score instead of vibes.

Most crypto tooling answers "what is Bitcoin worth". Agents working the tail need different questions answered: *is this thing liquid, is it about to be diluted, did it die two years ago, is the volume real*.

## Why this exists

Public agent tooling covers the top 100. The interesting, under-served part of CoinGecko is the tail — where an agent can still find signal and where every naive answer is wrong because the market is thin.

## Tools exposed

| Tool | What it answers |
|---|---|
| `search_tokens` | resolve a loose name/ticker to CoinGecko ids |
| `token_snapshot` | price, market cap, FDV, 24h volume, derived ratios, risk score with reasons |
| `screen_long_tail` | paged sweep of `/coins/markets` filtered by liquidity, FDV overhang and risk |
| `compare_tokens` | side-by-side comparison with a median-volume baseline |
| `market_overview` | global cap, volume, BTC/ETH dominance |

## The risk score

0–100, higher is riskier, every point is explained in `risk_reasons`:

* volume/market-cap ratio below 0.5% → almost no trading (**+30**)
* FDV above 3x market cap → heavy unlock overhang (**+25**)
* more than 97% below ATH → abandoned or repriced (**+15**)
* unranked by market cap → outside the curated set (**+15**)
* volume/mcap above 3 → churn spike, possible wash activity (**+10**)

The score is deliberately simple and auditable: an agent can quote the reasons, a human can disagree with them.

## Run it

Stdlib only, no dependencies:

```bash
python src/server.py          # speaks MCP over stdio (newline-delimited JSON-RPC 2.0)
```

Wire it into any MCP client:

```json
{
  "mcpServers": {
    "longtail-scout": { "command": "python", "args": ["D:/path/to/longtail-scout/src/server.py"] }
  }
}
```

Smoke test without a client:

```bash
echo '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python src/server.py
echo '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"screen_long_tail","arguments":{"pages":2,"max_risk":50}}}' | python src/server.py
```

## Design notes

* **Rate-limit aware** — the public CoinGecko tier is ~5–30 calls/min. Every call is cached for 2 minutes and every sweep is bounded by `pages` (250 coins per page).
* **Retry with backoff** on 429, hard failure otherwise, so an agent gets a real error instead of a silent empty list.
* **No API key required** to try it; set `COINGECKO_API_KEY` support yourself if you move to a paid tier.

## Roadmap

* Solana-specific pool depth via the on-chain endpoints (needs a paid key)
* Token unlock calendars as a first-class input to the risk score
* Streaming mode for agents that watch a watchlist

Built for the CoinGecko × Superteam **Long Tail** hackathon, AI Agents track.
