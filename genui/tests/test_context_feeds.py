"""Hermetic offline unit tests for genui.context.feeds (F07)."""

from __future__ import annotations

import http.server
import os
import socket
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from genui.context.feeds import (
    FeedParseError,
    UnsafeXmlError,
    fetch_feed,
    fetch_feeds,
    parse_feed_datetime,
    parse_feed_xml,
    strip_html_and_normalize,
)

RSS2_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
     xmlns:content="http://purl.org/rss/1.0/modules/content/"
     xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>Space &amp; Hardware Daily</title>
    <item>
      <title>Artemis Relay &amp;mdash; &lt;b&gt;200 Mbps&lt;/b&gt;</title>
      <link>https://example.org/news/artemis-relay</link>
      <description><![CDATA[<p>Laser comms <script>evil()</script>
      <style>.a{color:red}</style>succeeds&nbsp;in&nbsp;orbit<!-- secret -->.</p>]]></description>
      <pubDate>Mon, 20 Jul 2026 14:15:00 GMT</pubDate>
      <category>Space</category>
    </item>
    <item>
      <title>Unsafe Link Headline</title>
      <link>javascript:alert(1)</link>
      <description>Still keeps the headline text cleanly.</description>
      <dc:date>2026-07-20T12:00:00Z</dc:date>
    </item>
  </channel>
</rss>
"""

RSS1_RDF_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
         xmlns="http://purl.org/rss/1.0/"
         xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel rdf:about="https://example.org/rdf">
    <title>RDF Science Wire</title>
  </channel>
  <item rdf:about="https://example.org/rdf/item1">
    <title>RDF Format Still Parsed</title>
    <link>https://example.org/rdf/item1</link>
    <description>Legacy RSS 1.0 entry works cleanly.</description>
    <dc:date>2026-07-19T10:00:00+00:00</dc:date>
  </item>
</rdf:RDF>
"""

ATOM_SAMPLE = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Orbital Atom Feed</title>
  <entry>
    <title>Artemis Relay &amp;mdash; 200 Mbps</title>
    <link rel="self" href="https://example.org/self/artemis"/>
    <link rel="alternate" href="https://example.org/news/artemis-relay/"/>
    <summary>Duplicate headline from Atom feed.</summary>
    <published>2026-07-20T14:15:00Z</published>
  </entry>
  <entry>
    <title>Europa Radar Calibrated</title>
    <link rel="enclosure" href="https://example.org/enclosure.mp3"/>
    <link rel="alternate" href="https://example.org/news/europa-radar"/>
    <content type="xhtml">
      <div xmlns="http://www.w3.org/1999/xhtml"><p>Ice radar</p><p>ready.</p></div>
    </content>
    <updated>2026-07-20T16:00:00Z</updated>
    <category term="planetary" label="Planetary"/>
  </entry>
</feed>
"""


@contextmanager
def _mock_feed_server(handler_fn: Any) -> Iterator[tuple[str, list[str]]]:
    paths_seen: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            paths_seen.append(parsed.path)
            status, headers, body = handler_fn(parsed.path)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if body:
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    return

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}", paths_seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_parse_rss2_rss1_and_atom() -> None:
    rss_items = parse_feed_xml(RSS2_SAMPLE)
    assert len(rss_items) == 2
    assert rss_items[0].source == "Space & Hardware Daily"
    assert rss_items[0].title == "Artemis Relay — 200 Mbps"
    assert rss_items[0].url == "https://example.org/news/artemis-relay"
    assert rss_items[0].summary == "Laser comms succeeds in orbit."
    assert rss_items[0].published_iso == "2026-07-20T14:15:00+00:00"
    assert rss_items[0].category == "Space"

    # Unsafe javascript: link stripped to None while keeping headline
    assert rss_items[1].title == "Unsafe Link Headline"
    assert rss_items[1].url is None
    assert rss_items[1].published_iso == "2026-07-20T12:00:00+00:00"

    rdf_items = parse_feed_xml(RSS1_RDF_SAMPLE)
    assert len(rdf_items) == 1
    assert rdf_items[0].source == "RDF Science Wire"
    assert rdf_items[0].title == "RDF Format Still Parsed"

    atom_items = parse_feed_xml(ATOM_SAMPLE)
    assert len(atom_items) == 2
    assert atom_items[1].title == "Europa Radar Calibrated"
    assert atom_items[1].url == "https://example.org/news/europa-radar"
    assert atom_items[1].summary == "Ice radar ready."
    assert atom_items[1].category == "Planetary"


def test_xml_security_doctype_and_entity_blocked_before_et_fromstring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = False
    orig_fromstring = ET.fromstring

    def _spy_fromstring(text: str) -> ET.Element:
        nonlocal called
        called = True
        return orig_fromstring(text)

    monkeypatch.setattr(ET, "fromstring", _spy_fromstring)

    xxe_payload = b"""<?xml version="1.0"?>
    <!DOCTYPE rss [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
    <rss><channel><item><title>&xxe;</title></item></channel></rss>
    """
    with pytest.raises(UnsafeXmlError):
        parse_feed_xml(xxe_payload)
    assert called is False

    entity_payload = b"<?xml version='1.0'?><!entity lol 'lol'><rss/>"
    with pytest.raises(UnsafeXmlError):
        parse_feed_xml(entity_payload)
    assert called is False


def test_parse_errors_and_html_truncation() -> None:
    with pytest.raises(FeedParseError, match="Unsupported XML feed root"):
        parse_feed_xml(b"<html><body>502 Bad Gateway</body></html>")

    with pytest.raises(FeedParseError, match="Malformed XML"):
        parse_feed_xml(b"<rss><channel><item><title>unclosed")

    with pytest.raises(FeedParseError, match="exceeded maximum size"):
        parse_feed_xml(b"<rss/>" * 500, max_bytes=64)

    cleaned = strip_html_and_normalize(
        "<p>Hello\u200b &amp;\x07 <b>Wonderful World</b> <script>alert(1)</script></p>",
        max_len=14,
    )
    assert "alert" not in cleaned
    assert "\u200b" not in cleaned
    assert len(cleaned) <= 14
    assert cleaned.endswith("…")

    assert parse_feed_datetime("2026-07-20T14:15:00Z") == "2026-07-20T14:15:00+00:00"
    assert parse_feed_datetime("Mon, 20 Jul 2026 14:15:00 GMT") == "2026-07-20T14:15:00+00:00"
    assert parse_feed_datetime("not a date") is None
    assert parse_feed_datetime(None) is None


def test_multifeed_fault_isolation_dedup_sorting_and_url_redaction(tmp_path: Path) -> None:
    def _handler(path: str) -> tuple[int, dict[str, str], bytes]:
        if path == "/rss_ok":
            return 200, {"Content-Type": "application/rss+xml"}, RSS2_SAMPLE
        if path == "/atom_ok":
            return 200, {"Content-Type": "application/atom+xml"}, ATOM_SAMPLE
        if path == "/error_500":
            return 500, {}, b"oops"
        if path == "/slow":
            time.sleep(0.3)
            return 200, {}, RSS2_SAMPLE
        if path == "/xxe":
            return 200, {}, b"<!DOCTYPE x><rss/>"
        if path == "/bad_xml":
            return 200, {}, b"<rss><broken"
        return 404, {}, b""

    with _mock_feed_server(_handler) as (base_url, _):
        secret_url = (
            base_url.replace("http://", "http://alice:supersecret@") + "/error_500?api_key=XYZ"
        )
        items, warnings = fetch_feeds(
            [
                f"{base_url}/rss_ok",
                f"{base_url}/atom_ok",
                secret_url,
                f"{base_url}/slow",
                f"{base_url}/xxe",
                f"{base_url}/bad_xml",
                "file:///etc/passwd",
            ],
            cache_dir=tmp_path,
            timeout=0.1,
            max_per_feed=5,
            max_total=10,
        )

        # 2 RSS + 2 Atom with 1 duplicate -> 3 unique items, newest first
        assert len(items) == 3
        assert items[0].title == "Europa Radar Calibrated"
        assert items[1].title == "Artemis Relay — 200 Mbps"
        assert items[2].title == "Unsafe Link Headline"

        # All 5 bad feeds isolated into warnings with credentials/query stripped
        assert len(warnings) == 5
        joined = "\n".join(warnings)
        assert "supersecret" not in joined
        assert "alice" not in joined
        assert "api_key=XYZ" not in joined


def test_feed_cache_stale_fallback_redirects_and_atomic_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1_700_000_000.0]
    fail_rss = [False]

    def _handler(path: str) -> tuple[int, dict[str, str], bytes]:
        if path == "/rss":
            if fail_rss[0]:
                return 500, {}, b"down"
            return 200, {"Content-Type": "application/rss+xml"}, RSS2_SAMPLE
        if path == "/redir_ok":
            return 302, {"Location": "/rss"}, b""
        if path == "/redir_file":
            return 302, {"Location": "file:///etc/passwd"}, b""
        if path == "/redir_loop":
            return 302, {"Location": "/redir_loop"}, b""
        return 404, {}, b""

    with _mock_feed_server(_handler) as (base_url, paths):
        # 1. Valid 302 redirect works
        redir_items, redir_warns = fetch_feed(
            f"{base_url}/redir_ok",
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            now_fn=lambda: clock[0],
        )
        assert len(redir_items) == 2 and redir_warns == []

        # 2. Redirect to file:// blocked
        bad_redir, bad_warns = fetch_feed(f"{base_url}/redir_file", cache_dir=tmp_path)
        assert bad_redir == []
        assert any("http:// and https://" in w.lower() for w in bad_warns)

        # 3. Redirect loop aborted cleanly
        loop_items, loop_warns = fetch_feed(f"{base_url}/redir_loop", cache_dir=tmp_path)
        assert loop_items == []
        assert len(loop_warns) == 1

        # 4. Cache hit avoids network, bypass_cache refreshes, expired + 500 falls back to stale
        paths.clear()
        items1, w1 = fetch_feed(
            f"{base_url}/rss",
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            now_fn=lambda: clock[0],
        )
        assert len(items1) == 2 and w1 == [] and len(paths) == 1

        clock[0] += 50.0
        items2, w2 = fetch_feed(
            f"{base_url}/rss",
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            now_fn=lambda: clock[0],
        )
        assert len(items2) == 2 and w2 == [] and len(paths) == 1

        # Expired + server 500 -> stale cache fallback
        clock[0] += 400.0
        fail_rss[0] = True
        stale_items, stale_warns = fetch_feed(
            f"{base_url}/rss",
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            now_fn=lambda: clock[0],
        )
        assert len(stale_items) == 2
        assert any("stale cache" in w.lower() for w in stale_warns)

        # Simulated os.replace failure cleans up temp files
        fail_rss[0] = False

        def _boom_replace(src: Any, dst: Any) -> None:
            raise OSError("readonly")

        monkeypatch.setattr(os, "replace", _boom_replace)
        live_items, write_warns = fetch_feed(
            f"{base_url}/rss",
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            bypass_cache=True,
            now_fn=lambda: clock[0],
        )
        assert len(live_items) == 2
        assert any("failed to write cache" in w.lower() for w in write_warns)
        assert list(tmp_path.glob("*.tmp")) == []


def test_feeds_offline_enforces_zero_sockets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _handler(path: str) -> tuple[int, dict[str, str], bytes]:
        return 200, {"Content-Type": "application/rss+xml"}, RSS2_SAMPLE

    with _mock_feed_server(_handler) as (base_url, _):
        seeded_url = f"{base_url}/rss"
        seeded, _ = fetch_feed(
            seeded_url,
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            now_fn=lambda: 1000.0,
        )
        assert len(seeded) == 2

    def _no_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Network socket touched while offline=True!")

    monkeypatch.setattr(socket, "socket", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)

    assert fetch_feeds([], cache_dir=tmp_path, offline=True) == ([], [])

    fresh, f_warns = fetch_feeds(
        [seeded_url],
        cache_dir=tmp_path,
        cache_ttl_seconds=300,
        offline=True,
        now_fn=lambda: 1100.0,
    )
    assert len(fresh) == 2 and f_warns == []

    stale, s_warns = fetch_feeds(
        [seeded_url],
        cache_dir=tmp_path,
        cache_ttl_seconds=300,
        offline=True,
        now_fn=lambda: 2000.0,
    )
    assert len(stale) == 2
    assert any("stale cached feed" in w.lower() for w in s_warns)

    missed, m_warns = fetch_feeds(
        ["https://example.org/uncached.xml"],
        cache_dir=tmp_path,
        offline=True,
    )
    assert missed == []
    assert any("offline mode" in w.lower() for w in m_warns)


def test_url_validation_and_redirect_warnings_never_leak_secrets(tmp_path: Path) -> None:
    bad_urls = [
        "ftp://alice:SECRET_PASS_1@example.com/feed.xml?token=SECRET_TOK_1",
        "https://alice:SECRET_PASS_2@example.com:99999/feed.xml?token=SECRET_TOK_2",
        "https://alice:SECRET_PASS_3@example.com/my feed.xml?token=SECRET_TOK_3",
        "https://alice:SECRET_PASS_4@example.com/feed\x00.xml?token=SECRET_TOK_4",
    ]
    for bad_url in bad_urls:
        items, warns = fetch_feed(bad_url, cache_dir=tmp_path)
        assert items == []
        assert warns
        joined = "\n".join(warns)
        assert "SECRET_PASS_" not in joined
        assert "SECRET_TOK_" not in joined
        assert "alice" not in joined
        assert all(len(msg) <= 220 for msg in warns)

    def _handler(path: str) -> tuple[int, dict[str, str], bytes]:
        if path == "/redirect_secret":
            return (
                302,
                {"Location": "file://user:FEED_REDIRECT_SECRET@host/etc/passwd?token=XYZ_SECRET"},
                b"",
            )
        return 404, {}, b""

    with _mock_feed_server(_handler) as (base_url, _):
        items, warns = fetch_feed(f"{base_url}/redirect_secret", cache_dir=tmp_path)
        assert items == []
        assert warns
        joined = "\n".join(warns)
        assert "FEED_REDIRECT_SECRET" not in joined
        assert "XYZ_SECRET" not in joined
        assert "user:" not in joined
        assert all(len(msg) <= 220 for msg in warns)


def test_fetch_feed_negative_max_items_returns_empty_on_live_and_cached_paths(
    tmp_path: Path,
) -> None:
    clock = [1_700_000_000.0]
    fail = [False]

    def _handler(path: str) -> tuple[int, dict[str, str], bytes]:
        if path == "/rss":
            if fail[0]:
                return 500, {}, b"down"
            return 200, {"Content-Type": "application/rss+xml"}, RSS2_SAMPLE
        return 404, {}, b""

    with _mock_feed_server(_handler) as (base_url, _):
        url = f"{base_url}/rss"
        # Warm cache with 2 items
        warmed, w_warm = fetch_feed(
            url, cache_dir=tmp_path, cache_ttl_seconds=300, max_items=5, now_fn=lambda: clock[0]
        )
        assert len(warmed) == 2 and w_warm == []

        # Fresh cache hit with negative max_items -> [] (not cached[:-1])
        neg_fresh, _ = fetch_feed(
            url, cache_dir=tmp_path, cache_ttl_seconds=300, max_items=-1, now_fn=lambda: clock[0]
        )
        assert neg_fresh == []

        # Offline fresh & stale with negative max_items -> []
        neg_off_fresh, _ = fetch_feed(
            url,
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            offline=True,
            max_items=-1,
            now_fn=lambda: clock[0],
        )
        assert neg_off_fresh == []

        clock[0] += 500.0
        neg_off_stale, _ = fetch_feed(
            url,
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            offline=True,
            max_items=-1,
            now_fn=lambda: clock[0],
        )
        assert neg_off_stale == []

        # Stale fallback on live 500 with negative max_items -> []
        fail[0] = True
        neg_stale_fb, _ = fetch_feed(
            url,
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            max_items=-1,
            now_fn=lambda: clock[0],
        )
        assert neg_stale_fb == []

        # Live fetch with negative max_items -> [] without poisoning cache
        fail[0] = False
        neg_live, _ = fetch_feed(
            url,
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            bypass_cache=True,
            max_items=-1,
            now_fn=lambda: clock[0],
        )
        assert neg_live == []

        # Multi-feed negative limits -> []
        neg_multi, _ = fetch_feeds(
            [url],
            cache_dir=tmp_path,
            cache_ttl_seconds=300,
            max_per_feed=-1,
            max_total=-1,
            now_fn=lambda: clock[0],
        )
        assert neg_multi == []

        # Cache still intact for positive requests
        ok_again, _ = fetch_feed(
            url, cache_dir=tmp_path, cache_ttl_seconds=300, max_items=5, now_fn=lambda: clock[0]
        )
        assert len(ok_again) == 2
