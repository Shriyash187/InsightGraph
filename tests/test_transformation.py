"""Unit tests for modules.transformation."""

from __future__ import annotations

import pandas as pd

from modules.schema import detect_schema
from modules.transformation import generate_deterministic_article_id, transform_dataset


def test_deterministic_article_id_stability() -> None:
    id1 = generate_deterministic_article_id(
        title="Climate Summit Opens",
        content="Leaders gather in Geneva.",
        published_at="2026-05-01T00:00:00Z",
    )
    id2 = generate_deterministic_article_id(
        title="  climate summit opens ",
        content="leaders gather in geneva.  ",
        published_at="2026-05-01T00:00:00Z",
    )
    id3 = generate_deterministic_article_id(
        title="Different Title",
        content="Leaders gather in Geneva.",
        published_at="2026-05-01T00:00:00Z",
    )

    assert id1.startswith("art_")
    assert id1 == id2
    assert id1 != id3


def test_transformation_preserves_raw_deduplicates_and_generates_stats() -> None:
    raw_df = pd.DataFrame(
        {
            "headline": [
                "  <b>Global</b> Markets Rally ",
                "Global Markets Rally",
                "Local Elections Held",
            ],
            "short_description": [
                "Stocks gained 2%.",
                "Stocks gained 2%.",
                "Turnout was high.",
            ],
            "date": ["2026-05-01", "2026-05-01", "invalid-date"],
            "category": ["BUSINESS", "business", None],
            "source": ["https://www.bbc.com/news", "bbc.com", None],
            "url": ["https://bbc.com/1", "https://bbc.com/1", "bad-url"],
            "country": ["uk", "UK", None],
        }
    )
    raw_snapshot = raw_df.copy(deep=True)

    schema = detect_schema(raw_df.columns)
    res1 = transform_dataset(raw_df, schema_result=schema)
    res2 = transform_dataset(raw_df, schema_result=schema)

    # Raw dataset remains completely unchanged
    pd.testing.assert_frame_equal(raw_df, raw_snapshot)

    assert len(res1.df) == 2
    assert res1.stats["duplicates_removed"] == 1
    assert res1.stats["ids_generated"] == 2
    assert res1.stats["dates_invalid_nullified"] == 1
    assert res1.stats["categories_filled"] == 1
    assert res1.stats["sources_filled"] == 1
    assert res1.stats["urls_invalid_nullified"] == 1

    # Generated IDs are identical across repeated runs
    assert list(res1.df["article_id"]) == list(res2.df["article_id"])
    assert pd.api.types.is_datetime64_any_dtype(res1.df["published_at"])
    assert res1.df.loc[1, "category"] == "Uncategorized"
