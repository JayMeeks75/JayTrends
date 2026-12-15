"""tests/test_mediacloud.py: Media Cloud collector (no network; fake SearchApi)."""
from datetime import date

from trending_agent.collectors.mediacloud import MediaCloudCollector


class FakeApi:
    calls: list = []

    def __init__(self, key):
        self.key = key

    def story_list(self, query, start, end, collection_ids=None, pagination_token=None):
        FakeApi.calls.append((query, collection_ids, pagination_token))
        if pagination_token is None:
            return [{"id": "a1", "url": "http://x.test/1", "title": "EU AI Act begins",
                     "publish_date": date(2026, 12, 12), "language": "en"}], "next"
        return [{"id": "a2", "url": "http://x.test/2", "title": "Tariffs rise",
                 "publish_date": "2026-12-12", "language": "en"}], None


def test_mediacloud_watch(collect, env):
    env(MC_API_KEY="k")
    FakeApi.calls = []
    MediaCloudCollector.api_factory = FakeApi
    try:
        r = collect("mediacloud", category="news", auth_env=["MC_API_KEY"],
                    params={"queries": ["ai act"], "max_records": 10})
    finally:
        MediaCloudCollector.api_factory = None
    assert r.status == "ok" and len(r.signals) == 2
    assert r.signals[0].title == "EU AI Act begins" and r.signals[0].region == "US"
    assert FakeApi.calls[1][2] == "next"          # second page requested


def test_mediacloud_needs_queries(collect, env):
    env(MC_API_KEY="k")
    r = collect("mediacloud", category="news", auth_env=["MC_API_KEY"], params={})
    assert r.status == "error" and "queries" in r.error


def test_mediacloud_skipped_without_key(collect, monkeypatch):
    monkeypatch.delenv("MC_API_KEY", raising=False)
    r = collect("mediacloud", category="news", auth_env=["MC_API_KEY"], params={"queries": ["x"]})
    assert r.status == "skipped"
