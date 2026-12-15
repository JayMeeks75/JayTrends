"""
tests/test_runner.py

End-to-end collection pass: collectors -> raw store -> normalize -> dedupe -> DuckDB.
"""
from __future__ import annotations

import httpx

from trending_agent.core.runner import run_collection
from trending_agent.storage.db import Database
from trending_agent.storage.raw_store import RawStore


def _hn_routes(router, fixture_json):
    items = fixture_json("hn_items.json")
    router.add(r"topstories\.json", json=fixture_json("hn_topstories.json"))
    router.add(r"/item/\d+\.json", handler=lambda req: httpx.Response(
        200, json=items.get(req.url.path.rsplit("/", 1)[1].removesuffix(".json"))))


def test_collect_stores_and_dedupes(router, settings, make_cfg, fixture_json, tmp_path):
    _hn_routes(router, fixture_json)
    router.add(r"boom\.example", status=500)
    db = Database(tmp_path / "t.duckdb")
    raw = RawStore(tmp_path / "raw")
    sources = [
        make_cfg("hackernews", id="hn", params={"lists": ["topstories"], "workers": 2}),
        make_cfg("rss", id="broken_rss", category="news", url="https://boom.example/rss"),
    ]
    s1 = run_collection(sources=sources, settings=settings, db=db, raw=raw,
                        client=router.client, show_progress=False)
    by = {s.source: s for s in s1.sources}
    assert by["hn"].status == "ok" and by["hn"].new == 3
    assert by["broken_rss"].status == "error"
    assert not s1.all_failed
    assert db.scalar("SELECT count(*) FROM signals") == 3
    assert db.scalar("SELECT count(*) FROM source_runs") == 2
    assert by["hn"].terms > 0
    assert db.scalar("SELECT count(*) FROM term_obs WHERE bucket_size = '1h'") > 0
    assert db.scalar("SELECT count(*) FROM term_obs WHERE bucket_size = '1d'") > 0
    assert db.scalar("SELECT count(*) FROM terms WHERE term_id = 'rust'") == 1   # from 'tiny vector database in Rust'
    ref = db.scalar("SELECT raw_ref FROM signals LIMIT 1")
    assert raw.get(ref) is not None                        # raw copy is retrievable

    s2 = run_collection(sources=sources[:1], settings=settings, db=db, raw=raw,
                        client=router.client, show_progress=False)
    assert s2.sources[0].new == 0 and s2.sources[0].dupes == 3   # second pass: all repeats
    assert db.scalar("SELECT count(*) FROM signals") == 3
    db.close()


def test_collect_unknown_type_is_error_not_crash(settings, make_cfg, tmp_path):
    db = Database(tmp_path / "t.duckdb")
    s = run_collection(sources=[make_cfg("no_such_type", id="x")], settings=settings, db=db,
                       raw=None, show_progress=False)
    assert s.sources[0].status == "error" and "no collector" in s.sources[0].error
    assert s.all_failed
    db.close()
