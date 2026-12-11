"""Unit tests for modules.cleaning."""

from __future__ import annotations

import pandas as pd

from modules.cleaning import (
    clean_text,
    is_valid_url,
    normalize_category,
    normalize_country,
    normalize_source,
    parse_date_value,
    standardize_date_iso,
)


def test_clean_text_unescapes_html_and_normalizes_whitespace() -> None:
    raw = "  <p>Breaking &amp;   News:\t\nMarkets\u00a0Rise!</p>  "
    assert clean_text(raw) == "Breaking & News: Markets Rise!"
    assert clean_text("   \n\t  ") is None
    assert clean_text("N/A") is None


def test_parse_and_standardize_dates() -> None:
    ts_iso = parse_date_value("2026-04-08T14:30:00Z")
    assert ts_iso is not None
    assert ts_iso.year == 2026 and ts_iso.month == 4 and ts_iso.day == 8

    # GDELT numeric YYYYMMDD
    assert standardize_date_iso(20260408) == "2026-04-08T00:00:00Z"
    assert standardize_date_iso("20260408") == "2026-04-08T00:00:00Z"

    # Invalid dates return None safely
    assert parse_date_value("not-a-date") is None
    assert parse_date_value("123") is None
    assert parse_date_value(None) is None


def test_normalize_category_source_country_and_url() -> None:
    assert normalize_category("  world_news  ") == "World News"
    assert normalize_category("POLITICS") == "Politics"

    assert normalize_source("https://www.reuters.com/world") == "reuters.com"
    assert normalize_source("BBC News") == "BBC News"
    assert normalize_source("associated press") == "Associated Press"

    assert normalize_country("us") == "US"
    assert normalize_country("united kingdom") == "United Kingdom"

    assert is_valid_url("https://news.example.org/article/1") is True
    assert is_valid_url("ftp://example.org/file") is False
    assert is_valid_url("not a url") is False
