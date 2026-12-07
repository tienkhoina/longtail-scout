#!/usr/bin/env python3
"""LongTail Scout — an MCP server that gives AI agents CoinGecko long-tail coverage.

Speaks the Model Context Protocol over stdio (newline-delimited JSON-RPC 2.0),
so any MCP-capable agent (Claude, Cursor, custom harnesses) can call it as a tool.

Design goals
------------
* Zero dependencies: stdlib only (urllib, json, statistics). Runs anywhere.
* Demo-safe: the public CoinGecko API is rate limited (~5-30 calls/min without a
  key), so every tool caches aggressively and every list call is bounded.
* Long-tail first: the interesting part of CoinGecko is not the top 100, it is
  the 21k+ coins and 51M+ tokens where an agent can still find signal. The
  screener therefore sweeps paged /coins/markets instead of /coins/top.
* Risk-aware output: every snapshot carries derived ratios (volume/mcap,
  fdv/mcap, mcap rank) and a transparent 0-100 risk score with its reasons,
  so an agent can reason instead of hallucinating fundamentals.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.coingecko.com/api/v3"
UA = "longtail-scout/1.0 (+mcp)"
CACHE_TTL = 120.0
_cache: dict[str, tuple[float, object]] = {}
SERVER_INFO = {"name": "longtail-scout", "version": "1.0.0"}


# ---------------------------------------------------------------- transport ---
def _get(path: str, params: dict | None = None, ttl: float = CACHE_TTL):
    url = f"{API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    now = time.time()
    hit = _cache.get(url)
    if hit and now - hit[0] < ttl:
        return hit[1]
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            _cache[url] = (now, data)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(2.5 * (attempt + 1))
                continue
            raise RuntimeError(f"CoinGecko HTTP {e.code} for {path}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 2:
                raise RuntimeError(f"CoinGecko unreachable: {e}") from e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("CoinGecko rate limited; retry shortly")


# ------------------------------------------------------------------- signals ---
def _ratio(a, b):
    try:
        a, b = float(a), float(b)
        return round(a / b, 6) if b else None
    except (TypeError, ValueError):
        return None


def _risk(row: dict) -> tuple[int, list[str]]:
    """Transparent 0-100 risk score (higher = riskier) with human-readable reasons."""
    score, why = 0, []
    vol_mcap = _ratio(row.get("total_volume"), row.get("market_cap"))
    fdv_mcap = _ratio(row.get("fully_diluted_valuation"), row.get("market_cap"))

    if vol_mcap is None:
        score += 25
        why.append("no volume/market-cap ratio (thin or unindexed market)")
    elif vol_mcap < 0.005:
        score += 30
        why.append(f"volume/mcap {vol_mcap:.4f} — almost no trading")
    elif vol_mcap < 0.02:
        score += 15
        why.append(f"volume/mcap {vol_mcap:.4f} — quiet")
    elif vol_mcap > 3:
        score += 10
        why.append(f"volume/mcap {vol_mcap:.2f} — churn spikes, possible wash activity")

    if fdv_mcap and fdv_mcap > 3:
        score += 25
        why.append(f"FDV is {fdv_mcap:.1f}x market cap — heavy unlock overhang")
    elif fdv_mcap and fdv_mcap > 1.5:
        score += 10
        why.append(f"FDV {fdv_mcap:.1f}x market cap — future emissions")

    ath_change = row.get("ath_change_percentage")
    if isinstance(ath_change, (int, float)) and ath_change < -97:
        score += 15
        why.append(f"{ath_change:.1f}% from ATH — abandoned or repriced tail asset")

    rank = row.get("market_cap_rank")
    if rank is None:
        score += 15
        why.append("unranked by market cap (outside the indexed top set)")

    if not row.get("image"):
        why.append("no asset image — low curation level")

    return min(100, score), why


def _snapshot(row: dict) -> dict:
    risk, reasons = _risk(row)
    return {
        "id": row.get("id"),
        "symbol": (row.get("symbol") or "").upper(),
        "name": row.get("name"),
        "price_usd": row.get("current_price"),
        "market_cap": row.get("market_cap"),
        "fdv": row.get("fully_diluted_valuation"),
        "volume_24h": row.get("total_volume"),
        "rank": row.get("market_cap_rank"),
        "change_24h_pct": row.get("price_change_percentage_24h"),
        "ath_change_pct": row.get("ath_change_percentage"),
        "volume_to_mcap": _ratio(row.get("total_volume"), row.get("market_cap")),
        "fdv_to_mcap": _ratio(row.get("fully_diluted_valuation"), row.get("market_cap")),
        "risk_score": risk,
        "risk_reasons": reasons,
    }


# --------------------------------------------------------------------- tools ---
def tool_search_tokens(args: dict) -> dict:
    query = (args.get("query") or "").strip()
    if not query:
        raise ValueError("query is required")
    limit = max(1, min(int(args.get("limit", 10)), 50))
    data = _get("/search", {"query": query}, ttl=600)
    coins = data.get("coins", [])[:limit]
    return {
        "query": query,
        "count": len(data.get("coins", [])),
        "coins": [
            {
                "id": c.get("id"),
                "symbol": (c.get("symbol") or "").upper(),
                "name": c.get("name"),
                "rank": c.get("market_cap_rank"),
            }
            for c in coins
        ],
    }


def tool_token_snapshot(args: dict) -> dict:
    ids = args.get("ids") or ([args["id"]] if args.get("id") else [])
    if not ids:
        raise ValueError("id or ids is required")
    rows = _get("/coins/markets", {
        "vs_currency": "usd",
        "ids": ",".join(ids[:25]),
        "price_change_percentage": "24h",
    })
    return {"count": len(rows), "tokens": [_snapshot(r) for r in rows]}


def tool_screen_long_tail(args: dict) -> dict:
    """Sweep paged /coins/markets and filter the tail by liquidity and risk rules."""
    pages = max(1, min(int(args.get("pages", 4)), 10))
    start_page = max(1, min(int(args.get("start_page", 4)), 40))
    per_page = 250
    min_volume = float(args.get("min_volume_usd", 25_000))
    max_risk = int(args.get("max_risk", 55))
    min_mcap = float(args.get("min_market_cap_usd", 100_000))
    max_fdv_multiple = float(args.get("max_fdv_multiple", 4.0))
    limit = max(1, min(int(args.get("limit", 10)), 50))

    accepted, scanned, skipped = [], 0, 0
    for page in range(start_page, start_page + pages):
        rows = _get("/coins/markets", {
            "vs_currency": "usd",
            "order": "market_cap_desc",
            "per_page": per_page,
            "page": page,
            "price_change_percentage": "24h",
        }, ttl=300)
        if not rows:
            break
        for row in rows:
            scanned += 1
            snap = _snapshot(row)
            vol = snap["volume_24h"] or 0
            mcap = snap["market_cap"] or 0
            fdv_m = snap["fdv_to_mcap"]
            if vol < min_volume or mcap < min_mcap:
                skipped += 1
                continue
            if fdv_m is not None and fdv_m > max_fdv_multiple:
                skipped += 1
                continue
            if snap["risk_score"] > max_risk:
                skipped += 1
                continue
            accepted.append(snap)
        if len(accepted) >= limit * 3:
            break

    accepted.sort(key=lambda s: (s["risk_score"], -(s["volume_24h"] or 0)))
    return {
        "scanned": scanned,
        "accepted": len(accepted),
        "filtered_out": skipped,
        "rows_scanned_note": f"paged /coins/markets x{pages} (250/page)",
        "tokens": accepted[:limit],
    }


def tool_market_overview(args: dict) -> dict:
    g = _get("/global", ttl=300).get("data", {})
    return {
        "total_market_cap_usd": g.get("total_market_cap", {}).get("usd"),
        "total_volume_usd": g.get("total_volume", {}).get("usd"),
        "btc_dominance": g.get("market_cap_percentage", {}).get("btc"),
        "eth_dominance": g.get("market_cap_percentage", {}).get("eth"),
        "active_cryptocurrencies": g.get("active_cryptocurrencies"),
        "markets": g.get("markets"),
        "updated_at": g.get("updated_at"),
    }


def tool_compare(args: dict) -> dict:
    ids = args.get("ids") or []
    if len(ids) < 2:
        raise ValueError("give at least two ids")
    rows = _get("/coins/markets", {"vs_currency": "usd", "ids": ",".join(ids[:10]),
                                   "price_change_percentage": "24h"})
    snaps = [_snapshot(r) for r in rows]
    vols = [s["volume_24h"] or 0 for s in snaps]
    return {
        "tokens": snaps,
        "median_volume_24h": statistics.median(vols) if vols else None,
        "cheapest_by_risk": min(snaps, key=lambda s: s["risk_score"])["id"] if snaps else None,
        "most_liquid": max(snaps, key=lambda s: s["volume_24h"] or 0)["id"] if snaps else None,
    }


TOOLS = {
    "search_tokens": {
        "fn": tool_search_tokens,
        "description": "Resolve a name or ticker to CoinGecko ids. Use this before any other tool when the user names a token loosely.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Name or ticker, e.g. 'bonk'"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
            "required": ["query"],
        },
    },
    "token_snapshot": {
        "fn": tool_token_snapshot,
        "description": "Price, market cap, FDV, 24h volume and a transparent risk score for one or more CoinGecko ids.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Single CoinGecko id"},
                "ids": {"type": "array", "items": {"type": "string"}, "maxItems": 25},
            },
        },
    },
    "screen_long_tail": {
        "fn": tool_screen_long_tail,
        "description": "Sweep paged /coins/markets and return long-tail tokens passing liquidity, FDV-overhang and risk filters. This is the tool to use for discovery questions ('find tokens like X', 'what is liquid below rank 800').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pages": {"type": "integer", "minimum": 1, "maximum": 10, "default": 4,
                          "description": "How many pages to sweep, 250 coins each"},
                "start_page": {"type": "integer", "minimum": 1, "maximum": 40, "default": 4,
                               "description": "Page offset. 4 starts at rank ~751 — this is what makes the sweep a long-tail sweep instead of a top-1000 reprint."},
                "min_volume_usd": {"type": "number", "default": 25000},
                "min_market_cap_usd": {"type": "number", "default": 100000},
                "max_fdv_multiple": {"type": "number", "default": 4.0},
                "max_risk": {"type": "integer", "minimum": 0, "maximum": 100, "default": 55},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
        },
    },
    "market_overview": {
        "fn": tool_market_overview,
        "description": "Global market cap, volume, BTC/ETH dominance, active asset count.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    "compare_tokens": {
        "fn": tool_compare,
        "description": "Compare 2-10 tokens side by side with a median-volume baseline and the safest/most liquid pick.",
        "inputSchema": {
            "type": "object",
            "properties": {"ids": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 10}},
            "required": ["ids"],
        },
    },
}


# ------------------------------------------------------------------- JSON-RPC ---
def handle(msg: dict):
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": params.get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
        }}
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": name, "description": spec["description"], "inputSchema": spec["inputSchema"]}
            for name, spec in TOOLS.items()
        ]}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        spec = TOOLS.get(name)
        if not spec:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602, "message": f"unknown tool: {name}"}}
        try:
            payload = spec["fn"](args)
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                "isError": False,
            }}
        except Exception as exc:  # surfaced to the agent, not swallowed
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                "isError": True,
            }}
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": f"method not found: {method}"}}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        reply = handle(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
