#!/usr/bin/env python3
"""Demo: run the LongTail Scout tools end-to-end and print a human report.

Usage: python scripts/demo.py [query]
"""
import json
import subprocess
import sys

SERVER = [sys.executable, "src/server.py"]


def call(method, params=None, rid=1):
    msg = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params:
        msg["params"] = params
    out = subprocess.run(SERVER, input=json.dumps(msg) + "\n",
                         capture_output=True, text=True, timeout=120)
    reply = json.loads(out.stdout.strip().splitlines()[-1])
    if "error" in reply:
        raise SystemExit(reply["error"])
    return reply["result"]


def tool(name, **args):
    res = call("tools/call", {"name": name, "arguments": args})
    if res.get("isError"):
        raise SystemExit(res["content"][0]["text"])
    return json.loads(res["content"][0]["text"])


def main():
    query = sys.argv[1] if len(sys.argv) > 1 else "solana"
    print(f"# LongTail Scout demo — query: {query!r}\n")

    g = tool("market_overview")
    print(f"Market: cap ${g['total_market_cap_usd']/1e12:.2f}T · "
          f"volume ${g['total_volume_usd']/1e9:.1f}B · "
          f"BTC {g['btc_dominance']:.1f}% · {g['active_cryptocurrencies']} assets\n")

    found = tool("search_tokens", query=query, limit=5)
    print(f"Search '{query}' → {found['count']} matches, top:")
    for c in found["coins"]:
        print(f"  {c['symbol']:8} {c['name'][:28]:28} rank={c['rank']}")
    if not found["coins"]:
        return
    print()

    ids = [c["id"] for c in found["coins"][:3]]
    snap = tool("token_snapshot", ids=ids)
    print("Snapshots:")
    for t in snap["tokens"]:
        print(f"  {t['symbol']:8} ${t['price_usd']:<12} risk={t['risk_score']:>3}  "
              f"vol/mcap={t['volume_to_mcap']}  fdv/mcap={t['fdv_to_mcap']}")
        for r in t["risk_reasons"]:
            print(f"      - {r}")
    print()

    screen = tool("screen_long_tail", start_page=5, pages=2, min_volume_usd=60000, max_risk=40, limit=5)
    print(f"Screened {screen['scanned']} markets → {screen['accepted']} accepted, "
          f"{screen['filtered_out']} filtered out. Lowest risk:")
    for t in screen["tokens"]:
        print(f"  {t['symbol']:8} rank={str(t['rank']):>6} risk={t['risk_score']:>3} "
              f"vol={t['volume_24h']:,.0f} mcap={t['market_cap']:,.0f}")


if __name__ == "__main__":
    main()
