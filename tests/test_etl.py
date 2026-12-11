"""Integration tests for modules.etl and Parquet storage."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from modules.etl import run_etl


def test_etl_csv_end_to_end_and_parquet_output(tmp_path: Path) -> None:
    input_csv = tmp_path / "sample_news.csv"
    input_csv.write_text(
        "headline,short_description,date,category,source,link,country,extra_tag\n"
        "AI Breakthrough,Researchers announce new model.,2026-04-01,TECH,Reuters,https://reuters.com/ai,US,ai\n"
        "AI Breakthrough,Researchers announce new model.,2026-04-01,TECH,Reuters,https://reuters.com/ai,US,ai\n"
        "  ,  ,2026-04-02,TECH,Reuters,https://reuters.com/empty,US,none\n"
        "Energy Policy Shift,Solar investment expands.,2026-04-03,,BBC,https://bbc.com/energy,UK,green\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "data"

    result = run_etl(input_csv, output_directory=out_dir)

    assert result.status == "partial_success"
    assert result.detected_format == "csv"
    assert result.loaded_count == 4
    assert result.invalid_count == 1
    assert result.duplicate_count == 1
    assert result.processed_count == 2
    assert result.output_path is not None and result.output_path.exists()
    assert result.output_path.suffix == ".parquet"
    assert result.raw_backup_path is not None and result.raw_backup_path.exists()
    assert result.rejected_path is not None and result.rejected_path.exists()
    assert result.report_path is not None and result.report_path.exists()

    # Verify Parquet output is readable and contains preserved extra metadata
    parquet_df = pd.read_parquet(result.output_path)
    assert len(parquet_df) == 2
    assert "article_id" in parquet_df.columns
    assert "extra_tag" in parquet_df.columns
    assert parquet_df.loc[1, "category"] == "Uncategorized"

    # Verify repeated processing does not overwrite previous run artifacts
    result2 = run_etl(input_csv, output_directory=out_dir)
    assert result2.output_path is not None
    assert result2.output_path != result.output_path
    assert result.output_path.exists()
    assert result2.output_path.exists()


def test_etl_json_and_jsonl_end_to_end(tmp_path: Path) -> None:
    json_path = tmp_path / "news.json"
    json_path.write_text(
        json.dumps(
            [
                {
                    "title": "Space Mission Launch",
                    "content": "Rocket reached orbit safely.",
                    "published_at": "2026-05-10",
                    "category": "Science",
                },
                {
                    "title": "Ocean Conservation",
                    "content": "New marine reserve designated.",
                    "published_at": "2026-05-11",
                    "category": "Environment",
                },
            ]
        ),
        encoding="utf-8",
    )

    out_dir = tmp_path / "data_json"
    res_json = run_etl(json_path, output_directory=out_dir)
    assert res_json.status == "success"
    assert res_json.processed_count == 2
    assert res_json.output_path is not None and res_json.output_path.exists()

    jsonl_path = tmp_path / "stream.jsonl"
    jsonl_path.write_text(
        '{"headline": "Line 1", "short_description": "Body 1"}\n'
        '{"headline": "Line 2", "short_description": "Body 2"}\n',
        encoding="utf-8",
    )
    res_jsonl = run_etl(jsonl_path, output_directory=out_dir)
    assert res_jsonl.status == "success"
    assert res_jsonl.detected_format == "jsonl"
    assert res_jsonl.processed_count == 2


def test_etl_failed_execution_invalid_format_empty_and_missing_text(tmp_path: Path) -> None:
    out_dir = tmp_path / "data_fail"

    bad_ext = tmp_path / "bad.xlsx"
    bad_ext.write_text("dummy", encoding="utf-8")
    res_ext = run_etl(bad_ext, output_directory=out_dir)
    assert res_ext.status == "failed"
    assert res_ext.output_path is None
    assert len(res_ext.errors) >= 1
    assert res_ext.report_path is not None and res_ext.report_path.exists()

    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("", encoding="utf-8")
    res_empty = run_etl(empty_csv, output_directory=out_dir)
    assert res_empty.status == "failed"
    assert res_empty.output_path is None

    no_text_csv = tmp_path / "notext.csv"
    no_text_csv.write_text("id,date,country\n1,2026-01-01,US\n", encoding="utf-8")
    res_notext = run_etl(no_text_csv, output_directory=out_dir)
    assert res_notext.status == "failed"
    assert res_notext.processed_count == 0
    assert res_notext.output_path is None
    assert any("title" in err.lower() for err in res_notext.errors)
