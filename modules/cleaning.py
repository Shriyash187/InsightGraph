"""Low-level data cleaning and normalization utilities for news datasets."""

from __future__ import annotations

import html
import math
import re
import unicodedata
from datetime import date, datetime
from typing import Any, Optional
from urllib.parse import urlparse

import pandas as pd

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HTML_TAG_RE = re.compile(r"<[a-zA-Z!/][^>]*>")
_WHITESPACE_RE = re.compile(r"\s+")
_NULL_SENTINELS = {"", "nan", "none", "null", "n/a", "na", "nil", "undefined"}
_GDELT_DATE_8_RE = re.compile(r"^\d{8}$")
_GDELT_DATE_14_RE = re.compile(r"^\d{14}$")


def is_unexpected_container(value: Any) -> bool:
    """Return True if value is a non-scalar container (dict, list, set, tuple)."""
    return isinstance(value, (dict, list, set, tuple))


def is_missing_value(value: Any, *, treat_na_string_as_missing: bool = True) -> bool:
    """Return True if a scalar value is null, NaN, or empty/whitespace-only."""
    if value is None or is_unexpected_container(value):
        return False if is_unexpected_container(value) else True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    if isinstance(value, float) and math.isnan(value):
        return True
    text = str(value).strip()
    if not text:
        return True
    if treat_na_string_as_missing and text.lower() in _NULL_SENTINELS:
        return True
    return False


def clean_whitespace(text: str) -> str:
    """Collapse consecutive whitespace characters and strip leading/trailing spaces."""
    return _WHITESPACE_RE.sub(" ", text).strip()


def clean_text(value: Any, *, strip_html: bool = True) -> Optional[str]:
    """Normalize Unicode, unescape HTML, remove control characters, and clean whitespace.

    Returns None when the input is missing or becomes empty after cleaning.
    """
    if value is None or is_unexpected_container(value):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass

    text = str(value)
    text = html.unescape(text)
    if strip_html:
        text = _HTML_TAG_RE.sub(" ", text)
    text = unicodedata.normalize("NFKC", text)
    text = _CONTROL_CHARS_RE.sub(" ", text)
    text = clean_whitespace(text)

    if not text or text.lower() in _NULL_SENTINELS:
        return None
    return text


def parse_date_value(value: Any) -> Optional[pd.Timestamp]:
    """Parse common news date formats (ISO, RFC, GDELT YYYYMMDD) into a UTC Timestamp.

    Returns None if missing or unparseable.
    """
    if is_missing_value(value) or is_unexpected_container(value):
        return None

    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        return value.tz_localize("UTC") if value.tzinfo is None else value.tz_convert("UTC")

    if isinstance(value, (datetime, date)):
        ts = pd.Timestamp(value)
        return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")

    if isinstance(value, bool):
        return None

    # Handle numeric GDELT dates such as 20260408 or 20260408.0
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        if float(value).is_integer():
            raw_str = str(int(value))
        else:
            raw_str = str(value).strip()
    else:
        raw_str = clean_whitespace(str(value))
        if raw_str.endswith(".0") and raw_str[:-2].isdigit():
            raw_str = raw_str[:-2]

    if not raw_str or raw_str.lower() in _NULL_SENTINELS:
        return None

    # Guard against bare short numbers like "123" being treated as nanoseconds
    if raw_str.isdigit() and not (
        _GDELT_DATE_8_RE.match(raw_str) or _GDELT_DATE_14_RE.match(raw_str)
    ):
        return None

    if _GDELT_DATE_8_RE.match(raw_str):
        parsed = pd.to_datetime(raw_str, format="%Y%m%d", utc=True, errors="coerce")
        return None if pd.isna(parsed) else parsed

    if _GDELT_DATE_14_RE.match(raw_str):
        parsed = pd.to_datetime(raw_str, format="%Y%m%d%H%M%S", utc=True, errors="coerce")
        return None if pd.isna(parsed) else parsed

    try:
        parsed = pd.to_datetime(raw_str, utc=True, errors="coerce")
    except (ValueError, TypeError, OverflowError):
        return None

    if pd.isna(parsed):
        return None
    return parsed


def standardize_date_iso(value: Any) -> Optional[str]:
    """Return an ISO-8601 UTC string (YYYY-MM-DDTHH:MM:SSZ) or None."""
    ts = parse_date_value(value)
    if ts is None:
        return None
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_category(value: Any) -> Optional[str]:
    """Normalize a news category string to clean Title Case."""
    cleaned = clean_text(value)
    if cleaned is None:
        return None
    cleaned = cleaned.replace("_", " ")
    cleaned = clean_whitespace(cleaned)
    return cleaned.title() if cleaned else None


def normalize_source(value: Any) -> Optional[str]:
    """Normalize publisher/source names, extracting domain if given as a URL."""
    cleaned = clean_text(value)
    if cleaned is None:
        return None

    if cleaned.lower().startswith(("http://", "https://")):
        parsed = urlparse(cleaned)
        if parsed.netloc:
            host = parsed.netloc.lower()
            return host.removeprefix("www.")

    # Preserve uppercase acronyms like BBC, CNN, NYT, while capitalizing all-lowercase names
    if cleaned.islower():
        return cleaned.title()
    return cleaned


def is_valid_url(value: Any) -> bool:
    """Check whether a non-empty value is a valid HTTP/HTTPS URL."""
    cleaned = clean_text(value, strip_html=False)
    if cleaned is None:
        return False
    if " " in cleaned:
        return False
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    netloc = parsed.netloc.strip()
    if not netloc:
        return False
    if "." not in netloc and not netloc.lower().startswith("localhost"):
        return False
    return True


def normalize_url(value: Any) -> Optional[str]:
    """Clean and validate an HTTP/HTTPS URL; return None if missing or invalid."""
    cleaned = clean_text(value, strip_html=False)
    if cleaned is None or not is_valid_url(cleaned):
        return None
    return cleaned


def normalize_country(value: Any) -> Optional[str]:
    """Normalize country names or 2-3 letter ISO/FIPS country codes."""
    if value is None or is_unexpected_container(value):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass

    text = clean_whitespace(unicodedata.normalize("NFKC", str(value)))
    if not text or text.lower() in {"", "nan", "none", "null", "n/a"}:
        return None

    if text.isalpha() and len(text) in (2, 3):
        return text.upper()
    return text.title()
