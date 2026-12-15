"""
trending_agent/collectors/academic.py

New research: arXiv, OpenAlex, PubMed, bioRxiv/medRxiv, Semantic Scholar.
All free; keys optional (NCBI_API_KEY raises PubMed limits, SEMANTIC_SCHOLAR_API_KEY
avoids 429s). Titles + abstracts go through normal term extraction, so a method or
model name that suddenly appears in many papers shows up as a term.

    - id: arxiv_ai
      type: academic
      schedule: "every 6h"
      rate_limit: { per_second: 0.34 }      # arXiv asks for 1 request / 3 s
      params:
        provider: arxiv                     # arxiv | openalex | pubmed | biorxiv | semantic_scholar
        categories: [cs.AI, cs.LG, cs.CL, cs.CV, cs.RO]
        max_results: 100

    provider: openalex       params: { days: 2, per_page: 100, filter: "" }   # newest works, any field
    provider: pubmed         params: { query: "", days: 2, max_results: 100 } # newest PubMed records
    provider: biorxiv        params: { server: biorxiv, days: 2 }            # or server: medrxiv
    provider: semantic_scholar  params: { queries: [...], days: 7 }          # watchlist-style search

Signals are papers (one per paper, ids stable), with the paper's subject area as the
category hint in the text.
"""
from __future__ import annotations

from defusedxml import ElementTree as ET
from datetime import UTC, datetime, timedelta

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.config import secret
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import to_utc

ARXIV = "https://export.arxiv.org/api/query"
OPENALEX = "https://api.openalex.org/works"
PUBMED_SEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
PUBMED_SUMMARY = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
BIORXIV = "https://api.biorxiv.org/details/{server}/{start}/{end}/{cursor}"
S2 = "https://api.semanticscholar.org/graph/v1/paper/search"
ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def _abstract_from_index(inv: dict | None, limit: int = 1200) -> str:
    """OpenAlex stores abstracts as {word: [positions]}."""
    if not inv:
        return ""
    words: dict[int, str] = {}
    for w, positions in inv.items():
        for p in positions:
            words[p] = w
    return " ".join(words[i] for i in sorted(words))[:limit]


@register("academic")
class AcademicCollector(BaseCollector):
    HISTORY = ("arxiv", "openalex", "pubmed", "biorxiv")
    _window: tuple[str, str] | None = None          # set by history(): one past day

    def supports_history(self) -> bool:
        return self.params.get("provider", "arxiv") in self.HISTORY

    def history(self, day) -> list[Signal]:
        """One past day: papers submitted / published / entered that day (same limits as live runs)."""
        if not self.supports_history():
            raise NotImplementedError(f"provider {self.params.get('provider')} has no history")
        self._window = (day.isoformat(), day.isoformat())
        try:
            return self.fetch()
        finally:
            self._window = None

    def fetch(self) -> list[Signal]:
        provider = self.params.get("provider", "arxiv")
        fn = getattr(self, f"_{provider}", None)
        if fn is None:
            raise ValueError("params.provider must be arxiv, openalex, pubmed, biorxiv or semantic_scholar")
        return fn()

    def _days(self, default: int = 2) -> tuple[str, str]:
        if self._window:
            return self._window
        end = datetime.now(UTC).date()
        return (end - timedelta(days=int(self.params.get("days", default)))).isoformat(), end.isoformat()

    # ------------------------------------------------------------- arXiv
    def _arxiv(self) -> list[Signal]:
        cats = self.params.get("categories", ["cs.AI"])
        q = " OR ".join(f"cat:{c}" for c in cats)
        n = int(self.params.get("max_results", 100))
        if self._window:                                 # a past day: every live run that day, newest first
            from trending_agent.core.backfill import runs_per_day
            d = self._window[0].replace("-", "")
            q = f"({q}) AND submittedDate:[{d}0000 TO {d}2359]"
            n = min(n * runs_per_day(self.cfg.schedule, 4), 2000)
        xml = self.get(ARXIV, params={"search_query": q, "sortBy": "submittedDate", "sortOrder": "descending",
                                      "max_results": n}).text
        return self.parse_arxiv(xml)

    def parse_arxiv(self, xml: str) -> list[Signal]:
        out = []
        for e in ET.fromstring(xml).findall("a:entry", ATOM):
            aid = (e.findtext("a:id", "", ATOM) or "").rsplit("/", 1)[-1]
            title = " ".join((e.findtext("a:title", "", ATOM) or "").split())
            if not aid or not title:
                continue
            base_id = aid.split("v")[0] if "v" in aid else aid
            prim = e.find("arxiv:primary_category", ATOM)
            cat = prim.get("term") if prim is not None else ""
            summary = " ".join((e.findtext("a:summary", "", ATOM) or "").split())[:1200]
            out.append(self.signal(
                native_id=f"arxiv:{base_id}", url=f"https://arxiv.org/abs/{base_id}", title=title,
                text=(f"[{cat}] " if cat else "") + summary,
                published_at=to_utc(e.findtext("a:published", "", ATOM)), lang="en"))
        return out

    # ---------------------------------------------------------- OpenAlex
    def _openalex(self) -> list[Signal]:
        start, end = self._days()
        flt = f"from_publication_date:{start},to_publication_date:{end},has_abstract:true"
        if self.params.get("filter"):
            flt += "," + self.params["filter"]
        email = secret("CONTACT_EMAIL")
        q = {"filter": flt, "per-page": min(200, int(self.params.get("per_page", 100))),
             "sort": "publication_date:desc"}
        if email:
            q["mailto"] = email                                  # OpenAlex "polite pool"
        data = self.get_json(OPENALEX, params=q)
        out = []
        for w in data.get("results") or []:
            title = w.get("display_name") or w.get("title")
            if not title:
                continue
            topic = (w.get("primary_topic") or {}).get("display_name") or ""
            field = ((w.get("primary_topic") or {}).get("field") or {}).get("display_name") or ""
            loc = w.get("primary_location") or {}
            out.append(self.signal(
                native_id=w.get("id", title), url=loc.get("landing_page_url") or w.get("doi") or w.get("id", ""),
                title=title, text=(f"[{field}: {topic}] " if topic else "") + _abstract_from_index(w.get("abstract_inverted_index")),
                published_at=to_utc(w.get("publication_date")), lang=(w.get("language") or "und"),
                metrics={"citations": w.get("cited_by_count") or 0}))
        return out

    # ------------------------------------------------------------ PubMed
    def _pubmed(self) -> list[Signal]:
        start, end = self._days()
        key = secret("NCBI_API_KEY")
        base = {"db": "pubmed", "retmode": "json", **({"api_key": key} if key else {})}
        term = self.params.get("query") or "all[sb]"
        ids = (self.get_json(PUBMED_SEARCH, params={**base, "term": term, "datetype": "edat",
                                                     "mindate": start.replace("-", "/"), "maxdate": end.replace("-", "/"),
                                                     "retmax": int(self.params.get("max_results", 100)),
                                                     "sort": "pub_date"})
               .get("esearchresult") or {}).get("idlist") or []
        if not ids:
            return []
        res = self.get_json(PUBMED_SUMMARY, params={**base, "id": ",".join(ids)}).get("result") or {}
        out = []
        for uid in res.get("uids", []):
            r = res.get(uid) or {}
            if not r.get("title"):
                continue
            out.append(self.signal(
                native_id=f"pubmed:{uid}", url=f"https://pubmed.ncbi.nlm.nih.gov/{uid}/", title=r["title"],
                text=f"[{r.get('source', '')}] " + ", ".join(r.get("pubtype") or []),
                published_at=to_utc(r.get("sortpubdate") or r.get("epubdate")), lang="en"))
        return out

    # ----------------------------------------------------- bioRxiv/medRxiv
    def _biorxiv(self) -> list[Signal]:
        server = self.params.get("server", "biorxiv")
        start, end = self._days()
        out: list[Signal] = []
        cursor, pages = 0, int(self.params.get("max_pages", 5))
        for _ in range(pages):
            data = self.get_json(BIORXIV.format(server=server, start=start, end=end, cursor=cursor))
            batch = data.get("collection") or []
            for p in batch:
                if not p.get("title") or not p.get("doi"):
                    continue
                out.append(self.signal(
                    native_id=f"{server}:{p['doi']}", url=f"https://www.{server}.org/content/{p['doi']}",
                    title=p["title"], text=f"[{p.get('category', '')}] " + (p.get("abstract") or "")[:1200],
                    published_at=to_utc(p.get("date")), lang="en"))
            msg = (data.get("messages") or [{}])[0]
            total = int(msg.get("total") or 0)
            cursor += len(batch)
            if not batch or cursor >= total:
                break
        return out

    # -------------------------------------------------- Semantic Scholar
    def _semantic_scholar(self) -> list[Signal]:
        key = secret("SEMANTIC_SCHOLAR_API_KEY")
        start, _ = self._days(7)
        out: list[Signal] = []
        queries = list(self.params.get("queries") or []) or self.watchlist("terms")
        for q in queries:
            data = self.get_json(S2, headers={"x-api-key": key} if key else {},
                                 params={"query": q, "limit": int(self.params.get("limit", 50)),
                                         "fields": "title,abstract,url,publicationDate,citationCount,fieldsOfStudy",
                                         "publicationDateOrYear": f"{start}:"})
            for p in data.get("data") or []:
                if not p.get("title"):
                    continue
                fields = ", ".join(p.get("fieldsOfStudy") or [])
                out.append(self.signal(
                    native_id=f"s2:{p.get('paperId')}", url=p.get("url") or "", title=p["title"],
                    text=(f"[{fields}] " if fields else "") + (p.get("abstract") or "")[:1200],
                    published_at=to_utc(p.get("publicationDate")), lang="en",
                    metrics={"citations": p.get("citationCount") or 0}))
        return out
