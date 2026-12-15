"""
trending_agent/collectors/crypto.py

Crypto attention: CoinGecko trending searches (no key; COINGECKO_API_KEY optional demo
key) and, with CMC_API_KEY, CoinMarketCap's biggest 24 h movers.

    - id: coingecko_trending
      type: crypto
      title_is_term: true
      dedupe: id
      schedule: "every 3h"
      params:
        provider: coingecko          # coingecko | coinmarketcap
        include: [coins, categories] # coingecko: coins, nfts, categories

    - id: cmc_movers
      type: crypto
      auth_env: [CMC_API_KEY]
      params: { provider: coinmarketcap, limit: 20 }

CoinGecko's trending list = the most searched coins on CoinGecko in the last 24 h,
which is an attention signal, not a price signal. Coin name is the term; the symbol
is added as a $cashtag in the text so "$PORTAL" style mentions merge.
"""
from __future__ import annotations

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.config import secret
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

CG = "https://api.coingecko.com/api/v3/search/trending"
CMC = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest"


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


@register("crypto")
class CryptoCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        provider = self.params.get("provider", "coingecko")
        if provider == "coingecko":
            return self._coingecko()
        if provider == "coinmarketcap":
            return self._cmc()
        raise ValueError("params.provider must be coingecko or coinmarketcap")

    def _coingecko(self) -> list[Signal]:
        key = secret("COINGECKO_API_KEY")
        data = self.get_json(CG, headers={"x-cg-demo-api-key": key} if key else {})
        include = self.params.get("include", ["coins", "categories"])
        out: list[Signal] = []
        if "coins" in include:
            for rank, c in enumerate(data.get("coins") or [], start=1):
                it = c.get("item") or {}
                if not it.get("name"):
                    continue
                d = it.get("data") or {}
                change = (d.get("price_change_percentage_24h") or {}).get("usd")
                out.append(self.signal(
                    native_id=f"coin:{it.get('id')}:{self.today()}",
                    url=f"https://www.coingecko.com/en/coins/{it.get('slug') or it.get('id')}",
                    title=it["name"], text=f"${it.get('symbol', '').upper()} cryptocurrency", lang="en",
                    metrics={"rank": rank, "market_cap_rank": it.get("market_cap_rank") or 0,
                             "change_24h": round(_f(change), 2)}))
        if "nfts" in include:
            for rank, n in enumerate(data.get("nfts") or [], start=1):
                if n.get("name"):
                    out.append(self.signal(
                        native_id=f"nft:{n.get('id')}:{self.today()}",
                        url=f"https://www.coingecko.com/en/nft/{n.get('id')}", title=n["name"],
                        text="NFT collection", lang="en",
                        metrics={"rank": rank, "change_24h": round(_f(n.get("floor_price_24h_percentage_change")), 2)}))
        if "categories" in include:
            for rank, cat in enumerate(data.get("categories") or [], start=1):
                if cat.get("name"):
                    out.append(self.signal(
                        native_id=f"cat:{cat.get('id')}:{self.today()}",
                        url=f"https://www.coingecko.com/en/categories/{cat.get('slug') or cat.get('id')}",
                        title=cat["name"], text="crypto category", lang="en",
                        metrics={"rank": rank, "change_1h": round(_f(cat.get("market_cap_1h_change")), 2)}))
        return out

    def _cmc(self) -> list[Signal]:
        limit = int(self.params.get("limit", 20))
        data = self.get_json(CMC, headers={"X-CMC_PRO_API_KEY": self.key("CMC_API_KEY")},
                             params={"limit": 200, "sort": "percent_change_24h", "sort_dir": "desc",
                                     "volume_24h_min": int(self.params.get("min_volume", 1_000_000))})
        out = []
        for rank, c in enumerate((data.get("data") or [])[:limit], start=1):
            q = (c.get("quote") or {}).get("USD") or {}
            out.append(self.signal(
                native_id=f"cmc:{c.get('id')}:{self.today()}",
                url=f"https://coinmarketcap.com/currencies/{c.get('slug')}/",
                title=c.get("name", ""), text=f"${(c.get('symbol') or '').upper()} cryptocurrency", lang="en",
                metrics={"rank": rank, "change_24h": round(_f(q.get("percent_change_24h")), 2),
                         "volume": _f(q.get("volume_24h"))}))
        return out
