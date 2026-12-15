"""
trending_agent/collectors/sec_edgar.py

SEC EDGAR full-text search (no key; SEC requires a User-Agent with a contact email,
which comes from CONTACT_EMAIL). Counts company filings that mention your terms:
when "solid-state battery" suddenly appears in many 8-Ks, that's a trend.

    - id: sec_filings
      type: sec_edgar
      title_is_term: true            # each filing counts one mention of the query term
      schedule: "daily 10:00"
      rate_limit: { per_second: 2 }  # SEC allows 10/s; be polite
      params:
        terms_from: terms            # list in config/watchlists.yaml (terms, brands)
        terms: [humanoid robot]      # added to that list
        forms: [8-K, 10-K, 10-Q, S-1]
        days: 2                      # filing-date window searched each run
        max_per_term: 50

One signal per (term, filing). Title = the term; text = company, form and items;
link = the filing document.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import to_utc

API = "https://efts.sec.gov/LATEST/search-index"
DOC = "https://www.sec.gov/Archives/edgar/data/{cik}/{adsh}/{file}"


@register("sec_edgar")
class SecEdgarCollector(BaseCollector):
    def terms(self) -> list[str]:
        p = self.params
        src = p.get("terms_from", "terms")
        names = self.watchlist(src) if src else []
        for t in p.get("terms", []) or []:
            if t not in names:
                names.append(str(t))
        return names

    def fetch(self) -> list[Signal]:
        p = self.params
        days = int(p.get("days", 2))
        end = datetime.now(UTC).date()
        start = end - timedelta(days=days)
        forms = ",".join(p.get("forms", ["8-K", "10-K", "10-Q", "S-1"]))
        cap = int(p.get("max_per_term", 50))
        out: list[Signal] = []
        for term in self.terms():
            data = self.get_json(API, params={"q": f'"{term}"', "forms": forms, "dateRange": "custom",
                                              "startdt": start.isoformat(), "enddt": end.isoformat()})
            hits = ((data or {}).get("hits") or {}).get("hits") or []
            total = (((data or {}).get("hits") or {}).get("total") or {}).get("value", len(hits))
            seen: set[str] = set()
            for h in hits:
                if len(seen) >= cap:
                    break
                sig = self._signal(term, h, total)
                if sig and sig.id not in seen:       # one filing often matches in several documents
                    seen.add(sig.id)
                    out.append(sig)
        return out

    def _signal(self, term: str, hit: dict, total: int) -> Signal | None:
        src = hit.get("_source") or {}
        adsh = src.get("adsh") or (hit.get("_id") or "").split(":")[0]
        if not adsh:
            return None
        name = (src.get("display_names") or ["?"])[0]
        company = name.split("  (")[0].strip()
        filename = (hit.get("_id") or ":").split(":", 1)[1]
        cik = ((src.get("ciks") or ["0"])[0]).lstrip("0") or "0"
        items = ", ".join(src.get("items") or [])
        text = f"{company} filed {src.get('form', '')}" + (f" (items {items})" if items else "")
        return self.signal(
            native_id=f"{term.lower()}:{adsh}",
            url=DOC.format(cik=cik, adsh=adsh.replace("-", ""), file=filename) if filename else
            f"https://www.sec.gov/edgar/search/#/q=%22{term}%22",
            title=term,
            text=text,
            published_at=to_utc(src.get("file_date")),
            region="US",
            lang="en",
            metrics={"filings_total": total},
        )
