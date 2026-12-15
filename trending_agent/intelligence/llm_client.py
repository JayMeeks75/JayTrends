"""
trending_agent/intelligence/llm_client.py

Small client for a local LLM (Ollama, default) or any OpenAI-compatible API
(LM Studio, llama.cpp server, vLLM, OpenRouter ...). Used for one-line trend summaries.

.env:
    OLLAMA_URL=http://localhost:11434
    OLLAMA_MODEL=llama3.1:8b
    # or an OpenAI-compatible server:
    LLM_API_URL=http://localhost:1234/v1      # base URL ending in /v1
    LLM_API_KEY=                               # if the server needs one
    LLM_MODEL=qwen2.5-7b-instruct

settings.yaml:
    llm:
      enabled: true
      provider: ollama          # ollama | openai
      timeout: 120              # seconds per request (local models can be slow on CPU)
      temperature: 0.2
      max_tokens: 120

    from trending_agent.intelligence.llm_client import get_llm
    llm = get_llm()
    if llm.available():
        text = llm.generate("Say hi in 3 words", system="Be brief.")
"""
from __future__ import annotations

import time
from functools import lru_cache

import httpx

from trending_agent.core.config import Settings, get_settings, secret
from trending_agent.core.logging_setup import get_logger

log = get_logger(__name__)

DEFAULTS = {"enabled": True, "fallback_model": True, "provider": "ollama", "timeout": 120, "temperature": 0.2, "max_tokens": 120,
            "briefing": True, "briefing_trends": 10}


class LLMError(RuntimeError):
    pass


def pick_installed_model(wanted: str, installed: set[str]) -> str:
    """Closest pulled Ollama chat model to `wanted` (same family first), or '' if none fits."""
    chat = sorted(n for n in installed if n and not any(x in n.lower() for x in ("embed", "bge", "minilm")))
    if not chat:
        return ""
    family = wanted.split(":")[0].lower()
    base = family.rstrip("0123456789.").rstrip("-_")          # llama3.2 -> llama
    for pick in ([n for n in chat if n.split(":")[0].lower() == family],
                 [n for n in chat if base and n.lower().startswith(base)]):
        if pick:
            return pick[0]
    return chat[0]


class LLMClient:
    def __init__(self, provider: str = "ollama", url: str = "", model: str = "", api_key: str = "",
                 timeout: float = 120, temperature: float = 0.2, max_tokens: int = 120,
                 client: httpx.Client | None = None, fallback_model: bool = False) -> None:
        if provider not in ("ollama", "openai"):
            raise ValueError("llm provider must be 'ollama' or 'openai'")
        self.provider = provider
        self.url = (url or ("http://localhost:11434" if provider == "ollama" else "")).rstrip("/")
        self.model = model or ("llama3.1:8b" if provider == "ollama" else "")
        self.api_key = api_key
        self.temperature, self.max_tokens = temperature, max_tokens
        self.client = client or httpx.Client(timeout=timeout)
        self._available: tuple[float, bool] | None = None
        self.fallback_model = fallback_model      # use another pulled model if `model` is missing

    def __repr__(self) -> str:
        return f"<LLMClient {self.provider} {self.model} @ {self.url}>"

    # ------------------------------------------------------------ health
    def available(self, refresh: bool = False) -> bool:
        """True if the server answers and has the model (cached for 5 minutes)."""
        if self._available and not refresh and time.monotonic() - self._available[0] < 300:
            return self._available[1]
        ok = False
        try:
            if self.provider == "ollama":
                tags = self.client.get(f"{self.url}/api/tags", timeout=5).json()
                names = {m.get("name", "") for m in tags.get("models", [])}
                ok = self.model in names or f"{self.model}:latest" in names or \
                    any(n.split(":")[0] == self.model for n in names)
                if not ok:
                    alt = pick_installed_model(self.model, names) if self.fallback_model else ""
                    if alt:
                        log.warning("Ollama model '%s' is not pulled; using '%s' instead "
                                    "(set OLLAMA_MODEL=%s in .env, or: ollama pull %s)",
                                    self.model, alt, alt, self.model)
                        self.model, ok = alt, True
                    else:
                        log.warning("Ollama is running but model '%s' is not pulled (ollama pull %s)",
                                    self.model, self.model)
            else:
                r = self.client.get(f"{self.url}/models", headers=self._headers(), timeout=5)
                ok = r.status_code == 200
        except (httpx.HTTPError, ValueError) as e:
            log.debug("LLM not reachable at %s: %s", self.url, e)
        self._available = (time.monotonic(), ok)
        return ok

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    # ---------------------------------------------------------- generate
    def generate(self, prompt: str, system: str = "", max_tokens: int | None = None,
                 temperature: float | None = None, retries: int = 1, json_mode: bool = False) -> str:
        """json_mode asks the server for a JSON object (Ollama `format: json`, OpenAI `response_format`)."""
        last: Exception | None = None
        for attempt in range(retries + 1):
            try:
                return self._generate(prompt, system, max_tokens or self.max_tokens,
                                      self.temperature if temperature is None else temperature, json_mode).strip()
            except (httpx.HTTPError, KeyError, ValueError) as e:
                last = e
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
        raise LLMError(f"{self.provider} request failed: {last}")

    _json_ok = True                     # cleared if an OpenAI-compatible server rejects response_format

    def _generate(self, prompt: str, system: str, max_tokens: int, temperature: float, json_mode: bool = False) -> str:
        if self.provider == "ollama":
            body = {"model": self.model, "prompt": prompt, "stream": False,
                    "options": {"temperature": temperature, "num_predict": max_tokens}}
            if system:
                body["system"] = system
            if json_mode:
                body["format"] = "json"
            r = self.client.post(f"{self.url}/api/generate", json=body)
            r.raise_for_status()
            return r.json()["response"]
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        body = {"model": self.model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        if json_mode and self._json_ok:
            body["response_format"] = {"type": "json_object"}
        r = self.client.post(f"{self.url}/chat/completions", headers=self._headers(), json=body)
        if r.status_code == 400 and "response_format" in body:      # server doesn't support it: ask in words only
            self._json_ok = False
            body.pop("response_format")
            r = self.client.post(f"{self.url}/chat/completions", headers=self._headers(), json=body)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    def close(self) -> None:
        self.client.close()


def llm_settings(settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    cfg = dict(DEFAULTS)
    cfg.update(getattr(settings, "llm", None) or {})
    return cfg


@lru_cache(maxsize=1)
def get_llm() -> LLMClient | None:
    """The configured client, or None if llm.enabled is false."""
    cfg = llm_settings()
    if not cfg.get("enabled", True):
        return None
    provider = cfg.get("provider", "ollama")
    if provider == "openai":
        return LLMClient("openai", secret("LLM_API_URL"), secret("LLM_MODEL"), secret("LLM_API_KEY"),
                         cfg["timeout"], cfg["temperature"], cfg["max_tokens"])
    return LLMClient("ollama", secret("OLLAMA_URL") or "http://localhost:11434", secret("OLLAMA_MODEL") or "llama3.1:8b",
                     "", cfg["timeout"], cfg["temperature"], cfg["max_tokens"],
                     fallback_model=bool(cfg.get("fallback_model", True)))
