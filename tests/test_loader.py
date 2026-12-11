"""Unit tests for modules.loader."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from modules.loader import (
    EmptyDatasetError,
    MalformedFileError,
    UnsupportedFileFormatError,
    load_dataset,
)


def test_load_csv_file_and_no_50_row_limit(tmp_path: Path) -> None:
    csv_file = tmp_path / "news.CSV"
    rows = ["headline,short_description,category,date"]
    for i in range(120):
        rows.append(f"Title {i},Description for article {i},Politics,2026-01-01")
    csv_file.write_text("\n".join(rows), encoding="utf-8")

    result = load_dataset(csv_file)

    assert result.file_format == "csv"
    assert result.raw_record_count == 120
    assert len(result.df) == 120
    assert result.encoding in {"utf-8-sig", "utf-8"}


def test_load_standard_json_array_and_nested_container(tmp_path: Path) -> None:
    arr_file = tmp_path / "articles.Json"
    payload = [
        {"title": "Story 1", "content": "Body 1"},
        {"title": "Story 2", "content": "Body 2"},
    ]
    arr_file.write_text(json.dumps(payload), encoding="utf-8")

    res_arr = load_dataset(arr_file)
    assert res_arr.file_format == "json"
    assert res_arr.raw_record_count == 2

    nested_file = tmp_path / "nested.json"
    nested_file.write_text(json.dumps({"articles": payload}), encoding="utf-8")
    res_nested = load_dataset(nested_file)
    assert res_nested.file_format == "json"
    assert res_nested.raw_record_count == 2


def test_load_jsonl_and_huffpost_style_json(tmp_path: Path) -> None:
    jsonl_file = tmp_path / "feed.JSONL"
    lines = [
        json.dumps({"headline": "A", "short_description": "Body A"}),
        json.dumps({"headline": "B", "short_description": "Body B"}),
    ]
    jsonl_file.write_text("\n".join(lines), encoding="utf-8")

    res = load_dataset(jsonl_file)
    assert res.file_format == "jsonl"
    assert res.raw_record_count == 2

    # HuffPost datasets commonly use .json extension for JSON Lines
    huff_file = tmp_path / "huffpost_sample.json"
    huff_file.write_text("\n".join(lines), encoding="utf-8")
    res_huff = load_dataset(huff_file)
    assert res_huff.file_format == "jsonl"
    assert res_huff.raw_record_count == 2


def test_load_malformed_jsonl_records_gracefully(tmp_path: Path) -> None:
    jsonl_file = tmp_path / "partial.jsonl"
    jsonl_file.write_text(
        '{"title": "Valid 1", "content": "Text 1"}\n'
        "{bad json line\n"
        '{"title": "Valid 2", "content": "Text 2"}\n',
        encoding="utf-8",
    )

    result = load_dataset(jsonl_file)
    assert result.raw_record_count == 2
    assert len(result.malformed_records) == 1
    assert result.malformed_records[0]["line_number"] == 2


def test_load_encoding_fallback_cp1252(tmp_path: Path) -> None:
    csv_file = tmp_path / "win1252.csv"
    raw_bytes = "title,content\nMarket \u201cSurge\u201d,Stocks rose today\n".encode("cp1252")
    csv_file.write_bytes(raw_bytes)

    result = load_dataset(csv_file)
    assert result.encoding == "cp1252"
    assert result.raw_record_count == 1
    assert "Surge" in result.df.loc[0, "title"]


def test_load_malformed_csv_row_gracefully(tmp_path: Path) -> None:
    csv_file = tmp_path / "bad_rows.csv"
    csv_file.write_text(
        "title,content\n"
        "Good Row,Valid body\n"
        "Bad Row,Extra,Column,Here\n"
        "Another Good,Second body\n",
        encoding="utf-8",
    )

    result = load_dataset(csv_file)
    assert result.file_format == "csv"
    assert result.raw_record_count == 2
    assert len(result.malformed_records) == 1


def test_empty_file_and_empty_dataset(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.csv"
    empty_file.write_text("", encoding="utf-8")
    with pytest.raises(EmptyDatasetError):
        load_dataset(empty_file)

    header_only = tmp_path / "headers.csv"
    header_only.write_text("title,content,date\n", encoding="utf-8")
    res_headers = load_dataset(header_only)
    assert res_headers.is_empty
    assert res_headers.raw_record_count == 0

    empty_json = tmp_path / "empty.json"
    empty_json.write_text("[]", encoding="utf-8")
    res_json = load_dataset(empty_json)
    assert res_json.is_empty


def test_invalid_file_format_and_all_malformed_json(tmp_path: Path) -> None:
    bad_ext = tmp_path / "notes.txt"
    bad_ext.write_text("hello", encoding="utf-8")
    with pytest.raises(UnsupportedFileFormatError):
        load_dataset(bad_ext)

    bad_json = tmp_path / "broken.json"
    bad_json.write_text("{not valid json at all", encoding="utf-8")
    with pytest.raises(MalformedFileError):
        load_dataset(bad_json)


def test_load_from_stream_preserves_stream_position() -> None:
    buf = io.BytesIO(b"title,content\nHello,World\n")
    result = load_dataset(buf, filename="stream_test.csv")
    assert result.raw_record_count == 1
    assert buf.tell() == 0
