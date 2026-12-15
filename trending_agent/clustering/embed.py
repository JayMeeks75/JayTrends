"""
trending_agent/clustering/embed.py

Text embeddings for grouping related trends.

  - sentence-transformers (pip install -e ".[ml]"): real semantic vectors
    (default model all-MiniLM-L6-v2, ~90 MB, CPU is fine). "Nvidia earnings" and
    "chip stocks" end up close.
  - fallback (no extra install): hashed word + character-trigram TF-IDF vectors. Catches
    shared names and wording, not meaning - still good for "same headlines" grouping.

    from trending_agent.clustering.embed import get_embedder
    emb = get_embedder()
    vecs = emb.encode(["Nvidia earnings beat", "Nvidia results top estimates"])   # rows L2-normalized
    emb.name                                                                       # which one is in use
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from functools import lru_cache
from itertools import pairwise

import numpy as np

from trending_agent.core.logging_setup import get_logger

log = get_logger(__name__)
DEFAULT_MODEL = "all-MiniLM-L6-v2"
_WORDS = re.compile(r"[a-z0-9]+")


class HashingEmbedder:
    """Dependency-free TF-IDF over hashed words and character trigrams."""

    name = "hashing-tfidf"
    threshold = 0.45                # similarity that means "same story" for these vectors

    def __init__(self, dims: int = 4096) -> None:
        self.dims = dims

    def _features(self, text: str) -> Counter:
        text = (text or "").lower()
        words = _WORDS.findall(text)
        feats: Counter = Counter(f"w:{w}" for w in words if len(w) > 2)
        feats.update(f"b:{a}_{b}" for a, b in pairwise(words))
        for w in words:
            padded = f" {w} "
            feats.update(f"c:{padded[i:i + 3]}" for i in range(len(padded) - 2))
        return feats

    def _index(self, feat: str) -> int:
        return int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=4).digest(), "little") % self.dims

    def encode(self, texts: list[str]) -> np.ndarray:
        feats = [self._features(t) for t in texts]
        df: Counter = Counter()
        for f in feats:
            df.update(set(f))
        n = len(texts)
        out = np.zeros((n, self.dims), dtype=np.float32)
        for i, f in enumerate(feats):
            for feat, tf in f.items():
                weight = (1 + math.log(tf)) * (math.log((1 + n) / (1 + df[feat])) + 1)
                if feat.startswith("c:"):
                    weight *= 0.3                              # trigrams help with spelling, but words matter more
                out[i, self._index(feat)] += weight
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        return out / np.where(norms == 0, 1, norms)


class SentenceEmbedder:
    threshold = 0.6

    def __init__(self, model: str = DEFAULT_MODEL) -> None:
        from sentence_transformers import SentenceTransformer
        self.model = SentenceTransformer(model, device="cpu")
        self.name = f"sentence-transformers/{model}"

    def encode(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self.model.encode(texts, normalize_embeddings=True, show_progress_bar=False),
                          dtype=np.float32)


@lru_cache(maxsize=2)
def get_embedder(prefer: str = "auto", model: str = DEFAULT_MODEL):
    """'auto' = sentence-transformers if installed, else hashing. 'hashing' forces the fallback."""
    if prefer in ("auto", "sentence-transformers"):
        try:
            return SentenceEmbedder(model)
        except Exception as e:                    # not installed, or model download failed
            if prefer == "sentence-transformers":
                raise
            log.debug("sentence-transformers unavailable (%s); using hashing embedder", e)
    return HashingEmbedder()


def cosine_matrix(vecs: np.ndarray) -> np.ndarray:
    return np.clip(vecs @ vecs.T, -1.0, 1.0)
