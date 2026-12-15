"""
tests/test_extraction.py

Extraction tests: canonicalization, aliases, hashtags, keywords, entities,
language, spam filter, the combined term extractor and time buckets.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from trending_agent.core.models import Signal
from trending_agent.detection.timeseries import bucket_starts, build_observations, floor, signal_time
from trending_agent.extraction.canonicalize import Canonicalizer, term_key
from trending_agent.extraction.entities import EntityExtractor, fallback_entities, structured_entities
from trending_agent.extraction.hashtags import extract_hashtags, split_hashtag
from trending_agent.extraction.keywords import extract_keywords
from trending_agent.extraction.pipeline import TermExtractor
from trending_agent.processing.language import detect, fill_languages
from trending_agent.processing.spam_filter import SpamFilter

NOW = datetime(2026, 11, 27, 15, 42, tzinfo=UTC)


def sig(title="", text="", source="test", lang="en", **kw) -> Signal:
    return Signal.build(source, "news", native_id=title + text + source, title=title, text=text,
                        lang=lang, fetched_at=kw.pop("fetched_at", NOW), **kw)


@pytest.fixture(scope="module")
def canon() -> Canonicalizer:
    return Canonicalizer(
        aliases={"GPT-5": ["GPT5"], "United States": ["US", "U.S.", "USA"],
                 "large language model": ["LLM", "LLMs"]},
        watchlists={"terms": [{"term": "electric vehicle", "aliases": ["EV", "EVs"]}, "heat pump"],
                    "brands": ["Nvidia"]},
        ignore=["breaking news", "Reddit", "today"],
    )


# ------------------------------------------------------------ canonicalize --

@pytest.mark.parametrize("raw,key", [
    ("The GPT-5's", "gpt 5"),
    ("  Node.js  ", "node js"),
    ("U.S.", "u s"),
    ("C++", "c++"),
    ("Café   Society", "café society"),
    ("A New Hope", "new hope"),
    ("", ""),
])
def test_term_key(raw, key):
    assert term_key(raw) == key


def test_aliases_merge_spellings(canon):
    assert canon.canonical("GPT5")[0] == canon.canonical("gpt-5")[0] == canon.canonical("GPT 5")[0] == "gpt 5"
    assert canon.canonical("GPT5")[1] == "GPT-5"
    assert canon.canonical("USA") == ("united states", "United States")
    assert canon.canonical("LLMs")[0] == "large language model"
    assert canon.canonical("EVs")[0] == "electric vehicle"        # watchlist alias
    assert canon.canonical("Some New Thing") == ("some new thing", "Some New Thing")
    assert canon.canonical("   ") is None


def test_ignored_terms(canon):
    assert canon.is_ignored(term_key("Breaking News"))
    assert canon.is_ignored("reddit")
    assert not canon.is_ignored("nvidia")


def test_real_alias_and_blocklist_files_load():
    c = Canonicalizer()
    assert c.canonical("NVDA")[0] == "nvidia"
    assert c.is_ignored("hacker news")


# ---------------------------------------------------------------- hashtags --

def test_hashtags_and_cashtags():
    tags = extract_hashtags("Loving #AIArt and #ai_art! $NVDA up, $5 off, email a#b, #2024")
    assert ("#aiart", "hashtag") in tags and ("#ai_art", "hashtag") in tags
    assert ("$NVDA", "cashtag") in tags
    assert all(t not in ("$5", "#2024", "#b") for t, _ in tags)


def test_split_hashtag():
    assert split_hashtag("#MachineLearning") == "Machine Learning"
    assert split_hashtag("#ai_art") == "ai art"


# ---------------------------------------------------------------- keywords --

def test_keywords_basic():
    kws = extract_keywords("Solid-state battery startup raises $200M to scale production in Ohio", lang="en")
    assert kws and any("battery" in k.lower() for k in kws)
    assert extract_keywords("hi", lang="en") == []
    assert all(not k.replace(".", "").isdigit() for k in kws)


def test_keywords_other_language():
    kws = extract_keywords("Die Bundesregierung plant neue Regeln für Wärmepumpen und Solaranlagen", lang="de")
    assert kws


# ---------------------------------------------------------------- entities --

def test_structured_entities_gdelt():
    text = "People: jensen huang; sam altman\nOrganizations: nvidia; openai\nThemes: tech ai"
    ents = structured_entities(text)
    assert ("Jensen Huang", "PERSON") in ents and ("Nvidia", "ORG") in ents


def test_fallback_entities():
    ents = [e for e, _ in fallback_entities("The Bank of America and GPT-5 beat Apple in New York today")]
    assert "Bank of America" in ents and "GPT-5" in ents and "Apple" in ents
    assert "The" not in ents


def test_spacy_entities_if_installed():
    ex = EntityExtractor()
    if not ex.using_spacy:
        pytest.skip("en_core_web_sm not installed")
    [ents] = ex.extract_many(["Nvidia and OpenAI signed a deal in Paris on Tuesday."])
    names = {n for n, _ in ents}
    assert {"Nvidia", "OpenAI", "Paris"} <= names


def test_fallback_used_when_spacy_disabled():
    [ents] = EntityExtractor(use_spacy=False).extract_many(["Tesla opens a factory in Mexico"])
    assert ("Tesla", "MISC") in ents


# ---------------------------------------------------------------- language --

def test_language_detect():
    assert detect("This is clearly an English sentence about the weather today.") == "en"
    assert detect("Das ist eindeutig ein deutscher Satz über das Wetter heute.") == "de"
    assert detect("short") == "und"


def test_fill_languages_only_unknown():
    out = fill_languages([sig("Esto es una frase en español sobre el tiempo de hoy", lang="und"),
                          sig("Already tagged as French but it is English", lang="fr")])
    assert out[0].lang == "es" and out[1].lang == "fr"


# -------------------------------------------------------------------- spam --

@pytest.fixture
def spam():
    return SpamFilter({"drop_signals": ["free followers", "re:\\bviagra\\b"], "domains": ["spam.example"]})


@pytest.mark.parametrize("s,reason", [
    (sig("Get FREE FOLLOWERS now"), "blocklist"),
    (sig("cheap Viagra here"), "blocklist"),
    (sig("ok title", url="https://www.spam.example/x"), "domain"),
    (sig("tags " + " ".join(f"#t{i}" for i in range(12))), "hashtag_spam"),
    (sig("THIS IS ALL CAPS SHOUTING HEADLINE NOW"), "shouting"),
    (sig("wowwwwwwwwww amazing"), "repeated"),
    (sig("links", text=" ".join(["https://a.example/" + "x" * 30] * 5)), "link_farm"),
])
def test_spam_rules(spam, s, reason):
    assert spam.reason(s) == reason


def test_spam_keeps_normal(spam):
    kept, dropped = spam.filter([sig("NASA launches Artemis III crew", text="A normal article."),
                                 sig("Get free followers")])
    assert len(kept) == 1 and dropped == 1 and spam.stats["blocklist"] == 1


def test_real_blocklist_loads():
    assert SpamFilter().reason(sig("claim your airdrop today")) == "blocklist"


# ---------------------------------------------------------- term extractor --

@pytest.fixture
def tx(canon):
    return TermExtractor(canonicalizer=canon, entities=EntityExtractor(use_spacy=False),
                         strip_patterns=["re:The post .{1,200} appeared first on .{1,100}\\.?"])


def test_extractor_combines_and_dedupes(tx):
    [terms] = tx.extract([sig("Nvidia unveils GPT5 rival for the USA market #AIchips",
                              text="Breaking news. The post X appeared first on Site.")])
    ids = {t.term_id: t for t in terms}
    assert "nvidia" in ids and ids["nvidia"].kind == "entity"
    assert "gpt 5" in ids and ids["gpt 5"].label == "GPT-5"
    assert "united states" in ids
    assert "#aichips" in ids and ids["#aichips"].weight == 0.8
    assert "breaking news" not in ids                                # ignored
    assert not any("appeared first" in t for t in ids)               # boilerplate stripped
    assert len(ids) == len(terms)                                    # each term once


def test_extractor_title_is_term_and_weights(tx):
    [terms] = tx.extract([sig("Wicked: For Good", source="wikipedia_top")],
                         title_is_term={"wikipedia_top"}, source_weights={"wikipedia_top": 2.0})
    topic = next(t for t in terms if t.kind == "topic")
    assert topic.term_id == "wicked for good" and topic.weight == 2.0
    assert not any(t.kind == "keyword" for t in terms)


def test_extractor_skips_entities_for_non_english(tx):
    [terms] = tx.extract([sig("Die Bundesregierung plant neue Regeln für Wärmepumpen", lang="de")])
    assert all(t.kind in ("keyword", "hashtag", "cashtag") for t in terms)


# ------------------------------------------------------------ time buckets --

def test_floor_and_buckets():
    assert floor(NOW, "1h") == datetime(2026, 11, 27, 15, tzinfo=UTC)
    assert floor(NOW, "1d") == datetime(2026, 11, 27, tzinfo=UTC)
    starts = bucket_starts("1d", 3, end=NOW)
    assert starts[-1] == datetime(2026, 11, 27, tzinfo=UTC) and len(starts) == 3
    with pytest.raises(ValueError):
        floor(NOW, "5m")


def test_signal_time_rules():
    fresh = sig("a", published_at=NOW - timedelta(hours=3))
    old = sig("b", published_at=NOW - timedelta(days=5))
    future = sig("c", published_at=NOW + timedelta(hours=2))
    assert signal_time(fresh) == NOW - timedelta(hours=3)
    assert signal_time(old) == NOW and signal_time(future) == NOW


def test_build_observations(tx):
    sigs = [sig("Nvidia beats estimates", source="rss_a"), sig("Nvidia stock jumps", source="rss_a"),
            sig("Nvidia news", source="rss_b")]
    terms = tx.extract(sigs)
    obs = {(o.term_id, o.source): o for o in build_observations(sigs, terms, "1h")}
    assert obs[("nvidia", "rss_a")].count == 2 and obs[("nvidia", "rss_b")].count == 1
    assert obs[("nvidia", "rss_a")].bucket_start == datetime(2026, 11, 27, 15, tzinfo=UTC)
    assert len(obs[("nvidia", "rss_a")].sample_signal_ids) == 2
