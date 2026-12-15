"""
trending_agent/content/generate.py

Draft one format for one fact pack: local LLM first (JSON mode), one repair pass
if the guard finds errors, rules-based fallback if there is no LLM or it fails.

    draft, problems = make_draft(pack, "thread", cfg, llm)
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from trending_agent.content.config import ContentConfig
from trending_agent.content.factpack import FactPack
from trending_agent.content.formats import (
    SYSTEM,
    Draft,
    fallback,
    from_json,
    prompt_for,
)
from trending_agent.content.guard import check, has_errors
from trending_agent.core.logging_setup import get_logger

if TYPE_CHECKING:
    from trending_agent.intelligence.llm_client import LLMClient

log = get_logger(__name__)


def _errors(problems: list[dict]) -> int:
    return sum(1 for p in problems if p.get("level") == "error")


def llm_draft(pack: FactPack, fmt: str, cfg: ContentConfig, llm: LLMClient, fix: list[dict] | None = None,
              previous: Draft | None = None) -> Draft:
    from trending_agent.intelligence.briefing import parse_json
    prompt = prompt_for(fmt, pack, cfg.spec(fmt))
    if fix and previous is not None:
        issues = "\n".join(f"- {p['msg']}" for p in fix if p.get("level") == "error")
        prompt += (f"\n\nYour previous draft had these problems:\n{issues}\n"
                   f"Previous draft:\n{previous.body[:6000]}\n\nWrite it again with the problems fixed.")
    raw = llm.generate(prompt, system=SYSTEM, max_tokens=cfg.tokens(fmt), temperature=cfg.llm.temperature,
                       json_mode=True)
    return from_json(fmt, parse_json(raw), model=getattr(llm, "model", ""))


def make_draft(pack: FactPack, fmt: str, cfg: ContentConfig, llm: LLMClient | None = None
               ) -> tuple[Draft, list[dict]]:
    spec = cfg.spec(fmt)
    if llm is not None and pack.headlines:
        from trending_agent.intelligence.llm_client import LLMError
        try:
            d = llm_draft(pack, fmt, cfg, llm)
            problems = check(d, pack, spec)
            if has_errors(problems):
                log.info("content %s/%s: %d problem(s), asking for a fix", pack.label, fmt, _errors(problems))
                try:
                    d2 = llm_draft(pack, fmt, cfg, llm, fix=problems, previous=d)
                    p2 = check(d2, pack, spec)
                    if _errors(p2) <= _errors(problems):
                        d, problems = d2, p2
                except (LLMError, ValueError, TypeError) as e:
                    log.warning("content fix pass failed for %s/%s: %s", pack.label, fmt, e)
            if d.body.strip():
                return d, problems
        except (LLMError, ValueError, TypeError) as e:
            log.warning("content LLM failed for %s/%s: %s - using the rules-based draft", pack.label, fmt, e)
    d = fallback(fmt, pack, spec)
    return d, check(d, pack, spec)
