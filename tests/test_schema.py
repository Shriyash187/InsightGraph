"""Unit tests for modules.schema."""

from __future__ import annotations

import pandas as pd

from modules.schema import apply_schema_mapping, detect_schema


def test_schema_maps_huffpost_and_whitespace_case_variants() -> None:
    cols = ["  HEADLINE ", "Short-Description", "Date", "Category", "Link", "Authors"]
    result = detect_schema(cols)

    assert result.has_usable_text is True
    assert result.reverse_mapping["title"] == "  HEADLINE "
    assert result.reverse_mapping["content"] == "Short-Description"
    assert result.reverse_mapping["published_at"] == "Date"
    assert result.reverse_mapping["category"] == "Category"
    assert result.reverse_mapping["url"] == "Link"
    assert "Authors" in result.unmapped_columns


def test_schema_maps_gdelt_style_columns() -> None:
    cols = [
        "GlobalEventID",
        "SQLDATE",
        "SourceCommonName",
        "SOURCEURL",
        "ActionGeo_CountryCode",
        "Themes",
        "headline",
    ]
    result = detect_schema(cols)

    assert result.has_usable_text is True
    assert result.reverse_mapping["article_id"] == "GlobalEventID"
    assert result.reverse_mapping["published_at"] == "SQLDATE"
    assert result.reverse_mapping["source"] == "SourceCommonName"
    assert result.reverse_mapping["url"] == "SOURCEURL"
    assert result.reverse_mapping["country"] == "ActionGeo_CountryCode"
    assert result.reverse_mapping["category"] == "Themes"
    assert result.reverse_mapping["title"] == "headline"


def test_schema_does_not_mis_map_similar_unrelated_columns() -> None:
    cols = ["valid", "video_id", "published_flag", "title", "description"]
    result = detect_schema(cols)

    assert "valid" in result.unmapped_columns
    assert "video_id" in result.unmapped_columns
    assert "published_flag" in result.unmapped_columns
    assert "article_id" in result.missing_fields
    assert "published_at" in result.missing_fields


def test_schema_reports_ambiguous_mappings_and_preserves_extra_columns() -> None:
    cols = ["title", "headline", "description", "content", "extra_score"]
    result = detect_schema(cols)

    assert "title" in result.ambiguous_mappings
    assert "content" in result.ambiguous_mappings
    assert result.reverse_mapping["title"] == "title"
    assert result.reverse_mapping["content"] == "content"
    assert "headline" in result.unmapped_columns
    assert "description" in result.unmapped_columns
    assert "extra_score" in result.unmapped_columns


def test_schema_missing_usable_text_explains_reason() -> None:
    cols = ["id", "date", "category", "url"]
    result = detect_schema(cols)

    assert result.has_usable_text is False
    assert len(result.errors) >= 1
    assert "title" in result.errors[0].lower()
    assert "content" in result.errors[0].lower()


def test_schema_custom_extensible_mappings_and_non_mutation() -> None:
    df = pd.DataFrame({"story_heading": ["News A"], "story_body": ["Body A"], "meta": [42]})
    schema = detect_schema(
        df.columns,
        custom_mappings={"title": ["story_heading"], "content": ["story_body"]},
    )
    mapped_df = apply_schema_mapping(df, schema)

    assert list(df.columns) == ["story_heading", "story_body", "meta"]
    assert mapped_df.loc[0, "title"] == "News A"
    assert mapped_df.loc[0, "content"] == "Body A"
    assert mapped_df.loc[0, "meta"] == 42
