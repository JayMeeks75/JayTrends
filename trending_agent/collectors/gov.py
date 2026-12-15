"""
trending_agent/collectors/gov.py

US government signals: Federal Register (rules, notices, executive orders), openFDA
recalls (food, drugs, devices), and Congress.gov bills.

    - id: federal_register
      type: gov
      schedule: "every 6h"
      params:
        provider: federal_register
        types: [RULE, PRORULE, NOTICE, PRESDOCU]     # rules, proposed rules, notices, presidential docs
        per_page: 100

    - id: fda_recalls
      type: gov
      schedule: "daily 11:00"
      params:
        provider: openfda
        products: [food, drug, device]
        days: 14                     # recalls are posted with a delay
        limit: 100

    - id: congress_bills
      type: gov
      auth_env: [DATA_GOV_API_KEY]   # api.data.gov key works for Congress.gov
      params: { provider: congress, limit: 100 }

No keys needed for Federal Register; openFDA works without one (DATA_GOV_API_KEY
raises its limit to 120,000 requests/day).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.config import secret
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import to_utc

FEDREG = "https://www.federalregister.gov/api/v1/documents.json"
OPENFDA = "https://api.fda.gov/{product}/enforcement.json"
CONGRESS = "https://api.congress.gov/v3/bill"


@register("gov")
class GovCollector(BaseCollector):
    _day = None                                      # set by history(): one past day

    def supports_history(self) -> bool:
        return self.params.get("provider", "federal_register") in ("federal_register", "openfda")

    def history(self, day) -> list[Signal]:
        """One past day: documents published / recalls reported that day."""
        if not self.supports_history():
            raise NotImplementedError("only federal_register and openfda have history")
        self._day = day
        try:
            return self.fetch()
        finally:
            self._day = None

    def fetch(self) -> list[Signal]:
        provider = self.params.get("provider", "federal_register")
        fn = getattr(self, f"_{provider}", None)
        if fn is None:
            raise ValueError("params.provider must be federal_register, openfda or congress")
        return fn()

    # --------------------------------------------------- Federal Register
    def _federal_register(self) -> list[Signal]:
        q: list[tuple[str, str | int]] = [("per_page", int(self.params.get("per_page", 100))), ("order", "newest")]
        for t in self.params.get("types", ["RULE", "PRORULE", "NOTICE", "PRESDOCU"]):
            q.append(("conditions[type][]", t))
        if self._day is not None:
            q.append(("conditions[publication_date][is]", self._day.isoformat()))
        for f in ("title", "abstract", "document_number", "html_url", "publication_date", "type", "agencies"):
            q.append(("fields[]", f))
        data = self.get_json(FEDREG, params=q)
        out = []
        for d in data.get("results") or []:
            if not d.get("title") or not d.get("document_number"):
                continue
            agencies = ", ".join(a.get("name", "") for a in d.get("agencies") or [] if a.get("name"))
            out.append(self.signal(
                native_id=f"fr:{d['document_number']}", url=d.get("html_url") or "", title=d["title"],
                text=" ".join(p for p in (f"[{d.get('type', '')}] {agencies}".strip(), d.get("abstract") or "") if p),
                published_at=to_utc(d.get("publication_date")), region="US", lang="en"))
        return out

    # ----------------------------------------------------------- openFDA
    def _openfda(self) -> list[Signal]:
        days = int(self.params.get("days", 14))
        end = self._day or datetime.now(UTC).date()
        start = self._day or end - timedelta(days=days)
        key = secret("DATA_GOV_API_KEY")
        out: list[Signal] = []
        for product in self.params.get("products", ["food", "drug", "device"]):
            q = {"search": f"report_date:[{start:%Y%m%d} TO {end:%Y%m%d}]", "sort": "report_date:desc",
                 "limit": int(self.params.get("limit", 100))}
            if key:
                q["api_key"] = key
            try:
                data = self.get_json(OPENFDA.format(product=product), params=q)
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:          # openFDA: 404 = no matches
                    continue
                raise
            for r in data.get("results") or []:
                num = r.get("recall_number")
                if not num:
                    continue
                desc = " ".join((r.get("product_description") or "").split())[:300]
                out.append(self.signal(
                    native_id=f"fda:{num}",
                    url=f"https://www.accessdata.fda.gov/scripts/ires/index.cfm#{num}",
                    title=f"{product.title()} recall: {r.get('recalling_firm', '')}".strip(),
                    text=f"{r.get('classification', '')}. {r.get('reason_for_recall', '')} Product: {desc}",
                    published_at=to_utc(r.get("report_date")), region="US", lang="en",
                    metrics={"class": {"Class I": 1, "Class II": 2, "Class III": 3}.get(r.get("classification"), 0)}))
        return out

    # ---------------------------------------------------------- Congress
    def _congress(self) -> list[Signal]:
        data = self.get_json(CONGRESS, params={"api_key": self.key("DATA_GOV_API_KEY"), "format": "json",
                                               "limit": int(self.params.get("limit", 100)), "sort": "updateDate+desc"})
        out = []
        for b in data.get("bills") or []:
            if not b.get("title"):
                continue
            bid = f"{b.get('congress')}-{(b.get('type') or '').lower()}{b.get('number')}"
            action = (b.get("latestAction") or {}).get("text") or ""
            out.append(self.signal(
                native_id=f"bill:{bid}:{(b.get('latestAction') or {}).get('actionDate', '')}",
                url=f"https://www.congress.gov/bill/{b.get('congress')}th-congress/"
                    f"{'house' if str(b.get('type', '')).upper().startswith('H') else 'senate'}-bill/{b.get('number')}",
                title=b["title"], text=action, published_at=to_utc((b.get("latestAction") or {}).get("actionDate")),
                region="US", lang="en"))
        return out
