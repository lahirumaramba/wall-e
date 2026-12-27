"""Hardened stdlib XML RSS/Atom headline provider with TTL cache & fault isolation (F07)."""

from __future__ import annotations

import codecs
import email.utils
import html
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

from genui.context.models import HeadlineItem
from genui.context.open_meteo import (
    MAX_CACHE_FILE_BYTES,
    MAX_REDIRECTS,
    _bound_warning,
    _cache_path_for_key,
    _fetch_url_bytes,
    _read_cache_envelope,
    _redact_url_for_log,
    _validate_http_url,
    _write_cache_atomic,
)

DEFAULT_FEED_TIMEOUT_SECONDS: float = 6.0
MAX_FEED_BYTES: int = 1_048_576
DEFAULT_MAX_PER_FEED: int = 5
DEFAULT_MAX_TOTAL: int = 12
MAX_TITLE_LEN: int = 120
MAX_SUMMARY_LEN: int = 200
MAX_SOURCE_LEN: int = 40
MAX_LINK_LEN: int = 512
MAX_CATEGORY_LEN: int = 40
MAX_INSPECTED_ENTRIES: int = 200

_FEED_ACCEPT_HEADER: str = (
    "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.1"
)
_XML_ENCODING_RE = re.compile(rb'encoding\s*=\s*["\']([A-Za-z0-9._-]+)["\']', re.IGNORECASE)
_FORBIDDEN_XML_DECL_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")

_BLOCK_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "br",
        "div",
        "li",
        "ul",
        "ol",
        "tr",
        "td",
        "th",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "blockquote",
        "hr",
        "pre",
        "section",
        "article",
    }
)
_SKIP_TAGS: frozenset[str] = frozenset({"script", "style"})


class FeedError(Exception):
    """Base error for RSS/Atom feed fetching and parsing."""


class UnsafeXmlError(FeedError):
    """Raised when XML contains forbidden DOCTYPE or ENTITY declarations."""


class FeedParseError(FeedError):
    """Raised when XML cannot be decoded or parsed as RSS/Atom."""


class _HtmlTextExtractor(HTMLParser):
    """Strip HTML tags/scripts/styles and decode character references safely."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in _SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and lower in _BLOCK_TAGS:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
        elif self._skip_depth == 0 and lower in _BLOCK_TAGS:
            self._parts.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_depth == 0 and tag.lower() in _BLOCK_TAGS:
            self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def handle_comment(self, data: str) -> None:
        return

    def get_text(self) -> str:
        return "".join(self._parts)


def _truncate_text(text: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    if max_len == 1:
        return "…"
    budget = max_len - 1
    candidate = text[:budget]
    space_idx = candidate.rfind(" ")
    if space_idx >= budget // 2:
        candidate = candidate[:space_idx]
    candidate = candidate.rstrip(" ,;:-.")
    if not candidate:
        candidate = text[:budget]
    return f"{candidate}…"


def strip_html_and_normalize(raw: str | None, *, max_len: int | None = None) -> str:
    """Strip HTML tags, scripts/styles, entities, and control characters."""
    if not raw:
        return ""
    extractor = _HtmlTextExtractor()
    try:
        extractor.feed(raw)
        extractor.close()
        extracted = extractor.get_text()
    except Exception:
        extracted = html.unescape(raw)

    # Unescape once more in case feeds double-encoded HTML entities in CDATA/titles.
    extracted = html.unescape(extracted)
    extracted = (
        extracted.replace("\xa0", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    )
    cleaned = "".join(ch for ch in extracted if unicodedata.category(ch) not in ("Cc", "Cf"))
    normalized = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if max_len is not None:
        return _truncate_text(normalized, max_len)
    return normalized


def parse_feed_datetime(raw: str | None) -> str | None:
    """Normalize an ISO-8601/RFC 3339 or RFC 2822 timestamp to UTC ISO-8601."""
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None

    dt: datetime | None = None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(text)
        except (ValueError, TypeError, OverflowError):
            return None

    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    try:
        return dt.astimezone(UTC).isoformat()
    except (ValueError, OverflowError):
        return None


def _decode_and_guard_xml(raw_bytes: bytes, *, max_bytes: int) -> ET.Element:
    if len(raw_bytes) > max_bytes:
        raise FeedParseError(f"Feed exceeded maximum size of {max_bytes} bytes")
    if not raw_bytes.strip():
        raise FeedParseError("Empty feed payload")

    xml_text: str
    try:
        if raw_bytes.startswith(codecs.BOM_UTF8):
            xml_text = raw_bytes.decode("utf-8-sig")
        elif raw_bytes.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
            xml_text = raw_bytes.decode("utf-32")
        elif raw_bytes.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            xml_text = raw_bytes.decode("utf-16")
        else:
            enc_match = _XML_ENCODING_RE.search(raw_bytes[:256])
            if enc_match is not None:
                enc_name = enc_match.group(1).decode("ascii", errors="strict")
                codecs.lookup(enc_name)
                xml_text = raw_bytes.decode(enc_name)
            else:
                xml_text = raw_bytes.decode("utf-8")
    except (LookupError, UnicodeDecodeError) as exc:
        raise FeedParseError(f"Failed to decode XML feed: {exc}") from exc

    xml_text = xml_text.lstrip("\ufeff")
    if "\x00" in xml_text:
        raise FeedParseError("XML contains NUL byte")
    if _FORBIDDEN_XML_DECL_RE.search(xml_text):
        raise UnsafeXmlError("Rejected XML containing forbidden DOCTYPE or ENTITY declaration")

    try:
        return ET.fromstring(xml_text)
    except (ET.ParseError, RecursionError, ValueError) as exc:
        raise FeedParseError(f"Malformed XML feed: {exc}") from exc


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _elem_text(elem: ET.Element | None) -> str:
    if elem is None:
        return ""
    if len(elem) == 0:
        return elem.text or ""
    return " ".join(part for part in elem.itertext() if part)


def _find_child(parent: ET.Element, *names: str) -> ET.Element | None:
    target = set(names)
    for child in parent:
        if _local_name(child.tag) in target:
            return child
    return None


def _find_children(parent: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in parent if _local_name(child.tag) == name]


def _sanitize_item_url(candidate: str | None) -> str | None:
    if not candidate:
        return None
    try:
        cleaned = _validate_http_url(candidate)
    except ValueError:
        return None
    if len(cleaned) > MAX_LINK_LEN:
        return None
    return cleaned


def _extract_rss_link(item: ET.Element) -> str | None:
    for link_el in _find_children(item, "link"):
        url = _sanitize_item_url(_elem_text(link_el))
        if url is not None:
            return url
        href_url = _sanitize_item_url(link_el.attrib.get("href"))
        if href_url is not None:
            return href_url

    guid_el = _find_child(item, "guid")
    if guid_el is not None:
        is_permalink = str(guid_el.attrib.get("isPermaLink", "true")).strip().lower()
        if is_permalink != "false":
            guid_text = _elem_text(guid_el).strip()
            if guid_text.lower().startswith(("http://", "https://")):
                return _sanitize_item_url(guid_text)
    return None


def _extract_atom_link(entry: ET.Element) -> str | None:
    links = _find_children(entry, "link")
    fallback_href: str | None = None
    fallback_text: str | None = None

    for link_el in links:
        rel = link_el.attrib.get("rel", "").strip().lower()
        href_url = _sanitize_item_url(link_el.attrib.get("href"))
        if href_url is not None:
            if rel in ("", "alternate"):
                return href_url
            if fallback_href is None:
                fallback_href = href_url
        if fallback_text is None:
            fallback_text = _sanitize_item_url(_elem_text(link_el))

    return fallback_href or fallback_text


def _extract_category(elem: ET.Element) -> str | None:
    cat_el = _find_child(elem, "category")
    if cat_el is None:
        return None
    raw_cat = cat_el.attrib.get("label") or cat_el.attrib.get("term") or _elem_text(cat_el)
    cleaned = strip_html_and_normalize(raw_cat, max_len=MAX_CATEGORY_LEN)
    return cleaned or None


def _first_clean_text(parent: ET.Element, tags: tuple[str, ...], *, max_len: int) -> str | None:
    for tag in tags:
        child = _find_child(parent, tag)
        if child is not None:
            cleaned = strip_html_and_normalize(_elem_text(child), max_len=max_len)
            if cleaned:
                return cleaned
    return None


def _first_parsed_datetime(parent: ET.Element, tags: tuple[str, ...]) -> str | None:
    for tag in tags:
        child = _find_child(parent, tag)
        if child is not None:
            parsed = parse_feed_datetime(_elem_text(child))
            if parsed is not None:
                return parsed
    return None


def parse_feed_xml(
    raw_bytes: bytes,
    *,
    source_fallback: str = "Feed",
    max_items: int = DEFAULT_MAX_PER_FEED,
    max_bytes: int = MAX_FEED_BYTES,
    max_title_len: int = MAX_TITLE_LEN,
    max_summary_len: int = MAX_SUMMARY_LEN,
) -> list[HeadlineItem]:
    """Parse RSS 2.0, RSS 1.0 (RDF), or Atom 1.0 XML bytes into ``HeadlineItem`` objects."""
    if max_items <= 0:
        return []

    root = _decode_and_guard_xml(raw_bytes, max_bytes=max_bytes)
    root_local = _local_name(root.tag)
    clean_fallback = strip_html_and_normalize(source_fallback, max_len=MAX_SOURCE_LEN) or "Feed"
    items: list[HeadlineItem] = []

    if root_local in ("rss", "rdf"):
        channel = _find_child(root, "channel")
        source_title = (
            strip_html_and_normalize(
                _elem_text(_find_child(channel, "title")), max_len=MAX_SOURCE_LEN
            )
            if channel is not None
            else ""
        ) or clean_fallback

        raw_entries = _find_children(channel, "item") if channel is not None else []
        if not raw_entries:
            raw_entries = _find_children(root, "item")

        for entry in raw_entries[:MAX_INSPECTED_ENTRIES]:
            if len(items) >= max_items:
                break
            title = strip_html_and_normalize(
                _elem_text(_find_child(entry, "title")), max_len=max_title_len
            )
            if not title:
                continue
            url = _extract_rss_link(entry)
            summary = _first_clean_text(
                entry,
                ("description", "summary", "encoded", "content"),
                max_len=max_summary_len,
            )
            published_iso = _first_parsed_datetime(
                entry,
                ("pubdate", "date", "published", "updated"),
            )
            category = _extract_category(entry)
            items.append(
                HeadlineItem(
                    title=title,
                    source=source_title,
                    summary=summary,
                    url=url,
                    published_iso=published_iso,
                    category=category,
                )
            )
        return items

    if root_local == "feed":
        source_title = (
            strip_html_and_normalize(_elem_text(_find_child(root, "title")), max_len=MAX_SOURCE_LEN)
            or clean_fallback
        )
        raw_entries = _find_children(root, "entry")
        for entry in raw_entries[:MAX_INSPECTED_ENTRIES]:
            if len(items) >= max_items:
                break
            title = strip_html_and_normalize(
                _elem_text(_find_child(entry, "title")), max_len=max_title_len
            )
            if not title:
                continue
            url = _extract_atom_link(entry)
            summary = _first_clean_text(
                entry,
                ("summary", "content"),
                max_len=max_summary_len,
            )
            published_iso = _first_parsed_datetime(entry, ("published", "updated"))
            category = _extract_category(entry)
            items.append(
                HeadlineItem(
                    title=title,
                    source=source_title,
                    summary=summary,
                    url=url,
                    published_iso=published_iso,
                    category=category,
                )
            )
        return items

    raise FeedParseError(f"Unsupported XML feed root <{root_local}>")


def _normalize_url_key(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port_part = f":{parsed.port}" if parsed.port is not None else ""
    path = parsed.path.rstrip("/")
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{host}{port_part}{path}{query}"


def _normalize_title_key(title: str) -> str:
    return _WHITESPACE_RE.sub(" ", title.lower()).strip()


def fetch_feed(
    url: str,
    *,
    cache_dir: Path = Path(".cache/genui"),
    cache_ttl_seconds: int = 900,
    offline: bool = False,
    bypass_cache: bool = False,
    timeout: float = DEFAULT_FEED_TIMEOUT_SECONDS,
    max_items: int = DEFAULT_MAX_PER_FEED,
    max_bytes: int = MAX_FEED_BYTES,
    opener: urllib.request.OpenerDirector | None = None,
    now_fn: Callable[[], float] = time.time,
) -> tuple[list[HeadlineItem], list[str]]:
    """Fetch and parse a single RSS/Atom feed with atomic disk TTL cache."""
    warnings: list[str] = []
    limit = max(0, max_items)
    redacted = _redact_url_for_log(url) if isinstance(url, str) else "<invalid-url>"
    try:
        cleaned_url = _validate_http_url(url)
    except ValueError as exc:
        return [], [_bound_warning(f"Skipping invalid feed URL {redacted}: {exc}")]

    redacted = _redact_url_for_log(cleaned_url)
    parsed = urllib.parse.urlsplit(cleaned_url)
    source_fallback = parsed.hostname or "Feed"

    cache_path = _cache_path_for_key(cache_dir, "feed", f"feed_v1:{cleaned_url}")
    envelope, read_warn = _read_cache_envelope(cache_path, max_file_bytes=MAX_CACHE_FILE_BYTES)
    if read_warn:
        warnings.append(_bound_warning(read_warn))

    cached_items: list[HeadlineItem] | None = None
    is_fresh = False
    now_epoch = float(now_fn())
    if envelope is not None:
        fetched_at, data = envelope
        try:
            if not isinstance(data, list):
                raise ValueError("Cached feed data must be a list")
            cached_items = [HeadlineItem.model_validate(entry) for entry in data]
            age = now_epoch - fetched_at
            is_fresh = cache_ttl_seconds > 0 and 0.0 <= age < float(cache_ttl_seconds)
        except Exception:
            warnings.append(_bound_warning(f"Corrupt feed cache {cache_path.name}; ignoring"))

    if offline:
        if cached_items is not None and is_fresh:
            return cached_items[:limit], warnings
        if cached_items is not None:
            warnings.append(_bound_warning(f"Offline mode: using stale cached feed {redacted}"))
            return cached_items[:limit], warnings
        warnings.append(_bound_warning(f"Offline mode: no cached feed available for {redacted}"))
        return [], warnings

    if not bypass_cache and cached_items is not None and is_fresh:
        return cached_items[:limit], warnings

    try:
        raw_bytes = _fetch_url_bytes(
            cleaned_url,
            timeout=timeout,
            max_bytes=max_bytes,
            accept=_FEED_ACCEPT_HEADER,
            opener=opener,
        )
        items = parse_feed_xml(
            raw_bytes,
            source_fallback=source_fallback,
            max_items=limit,
            max_bytes=max_bytes,
        )
        if limit > 0:
            write_warn = _write_cache_atomic(
                cache_path,
                [item.model_dump(mode="json") for item in items],
                fetched_at_epoch=float(now_fn()),
                cache_ttl_seconds=cache_ttl_seconds,
            )
            if write_warn:
                warnings.append(_bound_warning(write_warn))
        return items, warnings
    except (
        FeedError,
        urllib.error.URLError,
        TimeoutError,
        OSError,
        ValueError,
    ) as exc:
        if cached_items is not None:
            warnings.append(_bound_warning(f"Feed {redacted}: using stale cache ({exc})"))
            return cached_items[:limit], warnings
        warnings.append(_bound_warning(f"Feed {redacted}: failed ({exc})"))
        return [], warnings


def fetch_feeds(
    feed_urls: Sequence[str],
    *,
    cache_dir: Path = Path(".cache/genui"),
    cache_ttl_seconds: int = 900,
    offline: bool = False,
    bypass_cache: bool = False,
    timeout: float = DEFAULT_FEED_TIMEOUT_SECONDS,
    max_per_feed: int = DEFAULT_MAX_PER_FEED,
    max_total: int = DEFAULT_MAX_TOTAL,
    max_bytes: int = MAX_FEED_BYTES,
    opener: urllib.request.OpenerDirector | None = None,
    now_fn: Callable[[], float] = time.time,
) -> tuple[list[HeadlineItem], list[str]]:
    """Fetch multiple RSS/Atom feeds with per-feed fault isolation, dedup, and caps."""
    if not feed_urls:
        return [], []

    per_feed_limit = max(0, max_per_feed)
    total_limit = max(0, max_total)

    all_items: list[HeadlineItem] = []
    warnings: list[str] = []

    for url in feed_urls:
        feed_items, feed_warnings = fetch_feed(
            url,
            cache_dir=cache_dir,
            cache_ttl_seconds=cache_ttl_seconds,
            offline=offline,
            bypass_cache=bypass_cache,
            timeout=timeout,
            max_items=per_feed_limit,
            max_bytes=max_bytes,
            opener=opener,
            now_fn=now_fn,
        )
        all_items.extend(feed_items)
        warnings.extend(feed_warnings)

    deduped: list[HeadlineItem] = []
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    for item in all_items:
        url_key = _normalize_url_key(item.url) if item.url else None
        title_key = _normalize_title_key(item.title)
        if (url_key is not None and url_key in seen_urls) or title_key in seen_titles:
            continue
        if url_key is not None:
            seen_urls.add(url_key)
        seen_titles.add(title_key)
        deduped.append(item)

    dated = [item for item in deduped if item.published_iso is not None]
    undated = [item for item in deduped if item.published_iso is None]
    dated.sort(key=lambda item: item.published_iso or "", reverse=True)

    ordered = [*dated, *undated]
    return ordered[:total_limit], warnings


fetch_headlines = fetch_feeds

__all__ = [
    "DEFAULT_FEED_TIMEOUT_SECONDS",
    "DEFAULT_MAX_PER_FEED",
    "DEFAULT_MAX_TOTAL",
    "MAX_CACHE_FILE_BYTES",
    "MAX_FEED_BYTES",
    "MAX_INSPECTED_ENTRIES",
    "MAX_LINK_LEN",
    "MAX_REDIRECTS",
    "MAX_SOURCE_LEN",
    "MAX_SUMMARY_LEN",
    "MAX_TITLE_LEN",
    "FeedError",
    "FeedParseError",
    "UnsafeXmlError",
    "fetch_feed",
    "fetch_feeds",
    "fetch_headlines",
    "parse_feed_datetime",
    "parse_feed_xml",
    "strip_html_and_normalize",
]
