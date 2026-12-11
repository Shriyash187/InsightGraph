"""Unit tests for modules.validation."""

from __future__ import annotations

import pandas as pd

from modules.schema import detect_schema
from modules.validation import validate_dataset


def test_validation_empty_dataset() -> None:
    df = pd.DataFrame(columns=["title", "content"])
    schema = detect_schema(df.columns)
    report = validate_dataset(df, schema)

    assert report.is_valid_dataset is False
    assert report.total_records == 0
    assert "Dataset is empty" in report.errors[0]


def test_validation_missing_required_columns() -> None:
    df = pd.DataFrame({"id": [1, 2], "date": ["2026-01-01", "2026-01-02"]})
    schema = detect_schema(df.columns)
    report = validate_dataset(df, schema)

    assert report.is_valid_dataset is False
    assert report.invalid_records == 2
    assert "title" in report.missing_required_columns
    assert "content" in report.missing_required_columns


def test_validation_missing_optional_fields_not_discarded() -> None:
    df = pd.DataFrame(
        {
            "headline": ["Economy grows", "Tech update"],
            "short_description": ["GDP rose 3%.", None],
            "date": ["2026-03-01", None],
            "category": [None, "Tech"],
        }
    )
    schema = detect_schema(df.columns)
    report = validate_dataset(df, schema)

    assert report.is_valid_dataset is True
    assert report.total_records == 2
    assert report.valid_records == 2
    assert report.invalid_records == 0
    assert report.missing_dates_count == 1
    assert report.missing_categories_count == 1
    assert report.empty_content_count == 1


def test_validation_invalid_dates_urls_whitespace_types_and_duplicates() -> None:
    df = pd.DataFrame(
        {
            "title": [
                "Valid Story",
                "Valid Story",  # duplicate
                "   ",  # whitespace only (with empty content -> invalid)
                "Bad Date Story",
                {"nested": "dict"},  # unexpected data type
            ],
            "content": [
                "Full content here.",
                "Full content here.",
                "",
                "Valid body with bad date.",
                "Body",
            ],
            "published_at": [
                "2026-04-01",
                "2026-04-01",
                "2026-04-01",
                "not-a-valid-date",
                "2026-04-01",
            ],
            "url": [
                "https://example.com/1",
                "https://example.com/1",
                "https://example.com/2",
                "notaurl",
                "https://example.com/3",
            ],
        }
    )
    schema = detect_schema(df.columns)
    report = validate_dataset(df, schema)

    assert report.total_records == 5
    assert report.valid_records == 2
    assert report.invalid_records == 2
    assert report.duplicate_records == 1
    assert report.invalid_dates_count == 1
    assert report.invalid_urls_count == 1
    assert report.unexpected_type_count == 1
    assert len(report.rejected_df) == 3

    text_report = report.format_report()
    assert "Dataset Validation Report" in text_report
    assert "Total Records: 5" in text_report
    assert "Valid Records: 2" in text_report
    assert "Invalid Records: 2" in text_report
    assert "Duplicate Records: 1" in text_report
