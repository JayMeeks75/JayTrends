"""
trending_agent/collectors/huggingface.py

Hugging Face Hub trending models, spaces and datasets (no key; HUGGINGFACE_TOKEN
optional for higher limits). The repo id is the term ("owner/name").

    - id: huggingface_trending
      type: huggingface
      title_is_term: true
      dedupe: id
      schedule: "every 6h"
      params:
        kinds: [models, spaces, datasets]
        limit: 30                    # per kind

One signal per repo per day. Text = task (pipeline tag), library, useful tags and the
first line of the description, so terms like "text-to-video" or "gguf" also get counted.
"""
from __future__ import annotations

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.config import secret
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import to_utc

API = "https://huggingface.co/api/{kind}"
PAGE = {"models": "https://huggingface.co/{id}", "spaces": "https://huggingface.co/spaces/{id}",
        "datasets": "https://huggingface.co/datasets/{id}"}
SKIP_TAG = ("region:", "license:", "endpoints_compatible", "autotrain_compatible", "text-generation-inference",
            "safetensors", "eval-results", "has_space", "deploy:", "dataset:", "base_model:", "arxiv:", "doi:",
            "modality:", "format:", "size_categories:", "library:", "task_categories:", "language:")


def _tags(tags: list[str], n: int = 8) -> list[str]:
    return [t for t in tags if not t.startswith(SKIP_TAG)][:n]


@register("huggingface")
class HuggingFaceCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        kinds = self.params.get("kinds", ["models", "spaces", "datasets"])
        limit = int(self.params.get("limit", 30))
        token = secret("HUGGINGFACE_TOKEN")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        out: list[Signal] = []
        for kind in kinds:
            if kind not in PAGE:
                raise ValueError(f"unknown kind '{kind}'; use models, spaces, datasets")
            items = self.get_json(API.format(kind=kind), params={"sort": "trendingScore", "limit": limit},
                                  headers=headers)
            out.extend(self.to_signals(kind, items))
        return out

    def to_signals(self, kind: str, items: list[dict]) -> list[Signal]:
        out = []
        for rank, it in enumerate(items, start=1):
            rid = it.get("id") or it.get("modelId")
            if not rid:
                continue
            parts = []
            if it.get("pipeline_tag"):
                parts.append(f"Task: {it['pipeline_tag']}")
            if it.get("library_name"):
                parts.append(f"Library: {it['library_name']}")
            if it.get("sdk"):
                parts.append(f"SDK: {it['sdk']}")
            tags = _tags(it.get("tags") or [])
            if tags:
                parts.append("Tags: " + ", ".join(tags))
            desc = " ".join((it.get("description") or "").split())[:300]
            if desc:
                parts.append(desc)
            out.append(self.signal(
                native_id=f"{kind}:{rid}:{self.today()}",
                url=PAGE[kind].format(id=rid),
                title=rid,
                text="\n".join(parts),
                published_at=to_utc(it.get("createdAt")),
                lang="en",
                metrics={"likes": it.get("likes") or 0, "downloads": it.get("downloads") or 0,
                         "trending": it.get("trendingScore") or 0, "rank": rank},
            ))
        return out
