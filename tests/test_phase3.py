"""Comprehensive Phase 3 tests: downloader, timestamps, batch ETL, Parquet store, and longitudinal analytics."""

from __future__ import annotations

import hashlib
import io
import json
import urllib.error
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from modules.analysis import (
    analyze_coverage_over_time,
    analyze_entities,
    analyze_sources,
    analyze_themes,
    compute_dataset_overview,
    filter_records_by_theme,
    run_full_analysis,
)
from modules.etl import (
    discover_raw_gkg_batches,
    ingest_gkg_batch,
    ingest_gkg_batches,
)
from modules.gkg import (
    GKG_21_COLUMNS,
    extract_gkg_batch_timestamp,
    parse_gkg_dataframe,
)
from modules.gkg_downloader import (
    download_gkg_batches,
    fetch_manifest_entries,
    parse_manifest_lines,
    select_manifest_batches,
)
from modules.storage import (
    ensure_storage_dirs,
    list_processed_batches,
    load_batch_parquet,
    load_batch_registry,
    load_combined_batches,
    save_batch_parquet,
)


def _make_gkg_row(**overrides: str) -> str:
    defaults: dict[str, str] = {
        "GKGRECORDID": "20261210120000-1",
        "V2.1DATE": "20261210114500",
        "SourceCollectionIdentifier": "1",
        "SourceCommonName": "reuters.com",
        "DocumentIdentifier": "https://www.reuters.com/world/story-1",
        "Counts": "",
        "V2Counts": "",
        "Themes": "ECON_INFLATION;TAX_FNCACT_MINISTER",
        "V2Themes": "ECON_INFLATION,50;TAX_FNCACT_MINISTER,120",
        "Locations": "",
        "V2Locations": "",
        "Persons": "jane doe",
        "V2Persons": "Jane Doe,30",
        "Organizations": "united nations",
        "V2Organizations": "United Nations,80",
        "V2Tone": "1.0,2.0,1.0,3.0,5.0,1.0,250",
        "Dates": "",
        "GCAM": "wc:250",
        "SharingImage": "",
        "RelatedImages": "",
        "SocialImageEmbeds": "",
        "SocialVideoEmbeds": "",
        "Quotations": "",
        "AllNames": "Jane Doe,30",
        "Amounts": "",
        "TranslationInfo": "",
        "Extras": "",
    }
    defaults.update(overrides)
    return "\t".join(defaults[col] for col in GKG_21_COLUMNS)


def _make_gkg_zip_bytes(batch_id: str, rows: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{batch_id}.gkg.csv", "\n".join(rows) + "\n")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Timestamp Semantics Tests
# ---------------------------------------------------------------------------


def test_three_timestamps_distinct_semantics_and_values() -> None:
    # Batch ID extracted from first 14 digits of GKGRECORDID (standard & translated -T)
    b_id, b_ts = extract_gkg_batch_timestamp("20261210174500-5")
    assert b_id == "20261210174500"
    assert b_ts == pd.Timestamp("2026-12-10 17:45:00+00:00")

    b_id_t, b_ts_t = extract_gkg_batch_timestamp("20261210174500-T12")
    assert b_id_t == "20261210174500"
    assert b_ts_t == pd.Timestamp("2026-12-10 17:45:00+00:00")

    assert extract_gkg_batch_timestamp("bad-id") == (None, None)

    # Article published on 2026-12-09 08:30:00, ingested in 2026-12-10 17:45:00 batch,
    # processed at current UTC time -> all three timestamps must remain strictly distinct.
    row_vals = _make_gkg_row(
        GKGRECORDID="20261210174500-T1",
        **{"V2.1DATE": "20261209083000"},
    ).split("\t")
    df = pd.DataFrame([row_vals], columns=GKG_21_COLUMNS, dtype=object)

    enriched, stats, _ = parse_gkg_dataframe(df)
    assert stats["dates_parsed"] == 1
    assert enriched.loc[0, "gkg_batch_id"] == "20261210174500"
    assert enriched.loc[0, "gkg_batch_timestamp_utc"] == pd.Timestamp("2026-12-10 17:45:00+00:00")
    assert enriched.loc[0, "gkg_publication_date"] == pd.Timestamp("2026-12-09 08:30:00")
    assert enriched.loc[0, "gkg_publication_date"].tzinfo is None
    assert enriched.loc[0, "etl_processed_at_utc"].tzinfo is not None
    assert enriched.loc[0, "etl_processed_at_utc"] > enriched.loc[0, "gkg_batch_timestamp_utc"]


# ---------------------------------------------------------------------------
# 2. Downloader Tests (Mocked HTTP, No Live Network)
# ---------------------------------------------------------------------------


def test_downloader_manifest_parsing_selection_retries_checksum_and_skip(tmp_path: Path) -> None:
    payload_1 = _make_gkg_zip_bytes("20261210173000", [_make_gkg_row(GKGRECORDID="20261210173000-1")])
    payload_2 = _make_gkg_zip_bytes("20261210174500", [_make_gkg_row(GKGRECORDID="20261210174500-1")])
    md5_1 = hashlib.md5(payload_1).hexdigest()
    md5_2 = hashlib.md5(payload_2).hexdigest()

    url_1 = "http://data.gdeltproject.org/gdeltv2/20261210173000.gkg.csv.zip"
    url_2 = "http://data.gdeltproject.org/gdeltv2/20261210174500.gkg.csv.zip"
    url_3 = "http://data.gdeltproject.org/gdeltv2/20261210180000.gkg.csv.zip"

    manifest_text = "\n".join(
        [
            "80405 cb00695d759b3c9069470a702efb3f5c http://data.gdeltproject.org/gdeltv2/20261210173000.export.CSV.zip",
            "132384 47343d109df5f78789bd8283647d3050 http://data.gdeltproject.org/gdeltv2/20261210173000.mentions.CSV.zip",
            f"{len(payload_1)} {md5_1} {url_1}",
            "malformed line with two cols",
            f"{len(payload_2)} {md5_2} {url_2}",
            f"999 {'a' * 32} {url_3}",  # will simulate 404/failure
        ]
    )

    entries, bad_lines = parse_manifest_lines(manifest_text.splitlines(), gkg_only=True)
    assert bad_lines == 1
    assert [e.batch_id for e in entries] == ["20261210173000", "20261210174500", "20261210180000"]
    assert all(e.url.endswith(".gkg.csv.zip") for e in entries)

    # Selection by time range & recent_n
    ranged = select_manifest_batches(
        entries, start_time="2026-12-10T17:30:00Z", end_time="2026-12-10T17:45:00Z"
    )
    assert [e.batch_id for e in ranged] == ["20261210173000", "20261210174500"]
    assert [e.batch_id for e in select_manifest_batches(entries, recent_n=1)] == ["20261210180000"]

    # Empty selection when no entries match range
    assert select_manifest_batches(entries, start_time="2027-01-01") == []

    # Mock HTTP: url_1 fails once then succeeds; url_2 has bad checksum once then succeeds; url_3 always 404
    calls: dict[str, int] = {}
    manifest_url = "https://data.gdeltproject.org/gdeltv2/masterfilelist.txt"

    def mock_http(url: str, timeout: float) -> bytes:
        calls[url] = calls.get(url, 0) + 1
        if url == manifest_url:
            return manifest_text.encode("utf-8")
        if url == url_1:
            if calls[url] == 1:
                raise urllib.error.URLError("transient network timeout")
            return payload_1
        if url == url_2:
            if calls[url] == 1:
                return b"corrupted-wrong-size-and-md5"
            return payload_2
        raise urllib.error.HTTPError(url, 404, "Not Found", None, None)  # type: ignore[arg-type]

    out_dir = tmp_path / "data"
    rep1 = download_gkg_batches(
        manifest_source=manifest_url,
        output_dir=out_dir,
        max_retries=2,
        backoff_seconds=0.0,
        http_get=mock_http,
    )

    assert rep1.requested_count == 3
    assert rep1.downloaded_count == 2
    assert rep1.skipped_count == 0
    assert rep1.failed_count == 1
    assert rep1.report_path is not None and rep1.report_path.exists()
    assert (out_dir / "raw" / "20261210173000.gkg.csv.zip").exists()
    assert (out_dir / "raw" / "20261210174500.gkg.csv.zip").exists()
    assert not list((out_dir / "raw").glob("*.part"))

    # Second run skips already-downloaded valid files without calling fetcher for url_1 / url_2
    calls_before = dict(calls)
    rep2 = download_gkg_batches(
        manifest_source=manifest_url,
        output_dir=out_dir,
        recent_n=3,
        max_retries=1,
        backoff_seconds=0.0,
        http_get=mock_http,
    )
    assert rep2.skipped_count == 2
    assert rep2.downloaded_count == 0
    assert rep2.failed_count == 1
    assert calls[url_1] == calls_before[url_1]
    assert calls[url_2] == calls_before[url_2]

    # Local manifest file loading works too
    local_manifest = tmp_path / "local_lastupdate.txt"
    local_manifest.write_text(f"{len(payload_1)} {md5_1} {url_1}\n", encoding="utf-8")
    local_entries, _ = fetch_manifest_entries(local_manifest)
    assert len(local_entries) == 1 and local_entries[0].batch_id == "20261210173000"


# ---------------------------------------------------------------------------
# 3. Batch Processing, Idempotency, Recovery, Cross-Batch Dedup & Parquet Store
# ---------------------------------------------------------------------------


def test_batch_ingestion_idempotency_recovery_dedup_and_combined_store(tmp_path: Path) -> None:
    out_dir = tmp_path / "data"
    dirs = ensure_storage_dirs(out_dir)

    b1_id = "20261210100000"
    b2_id = "20261210101500"
    b3_id = "20261211100000"  # next day (tests gap detection + multi-day trends)

    b1_zip = dirs["raw"] / f"{b1_id}.gkg.csv.zip"
    b2_zip = dirs["raw"] / f"{b2_id}.gkg.csv.zip"
    b3_zip = dirs["raw"] / f"{b3_id}.gkg.csv.zip"

    b1_zip.write_bytes(
        _make_gkg_zip_bytes(
            b1_id,
            [
                _make_gkg_row(
                    GKGRECORDID=f"{b1_id}-1",
                    SourceCommonName="reuters.com",
                    Themes="ECON_INFLATION",
                    V2Themes="ECON_INFLATION,10",
                    Persons="alice smith",
                    V2Persons="Alice Smith,5",
                    **{"V2.1DATE": "20261210094500"},
                ),
                _make_gkg_row(
                    GKGRECORDID=f"{b1_id}-2",
                    SourceCommonName="bbc.com",
                    Themes="ENV_CLIMATE",
                    V2Themes="ENV_CLIMATE,10",
                    **{"V2.1DATE": "20261210095000"},
                ),
            ],
        )
    )

    # Batch 2 initially corrupted -> must fail cleanly without corrupting registry or deleting raw file
    b2_zip.write_bytes(b"not-a-valid-zip-archive")
    discovered = discover_raw_gkg_batches(dirs["raw"])
    assert len(discovered) == 2

    sum1 = ingest_gkg_batches(discovered, output_directory=out_dir)
    assert sum1.processed_batches == 1
    assert sum1.failed_batches == 1
    assert sum1.total_records_written == 2
    assert b2_zip.exists()  # raw file preserved

    reg = load_batch_registry(dirs["metadata"])
    assert reg["batches"][b1_id]["status"] == "success"
    assert reg["batches"][b2_id]["status"] == "failed"

    # Repair Batch 2 with 1 cross-batch duplicate (from Batch 1) + 1 new record
    b2_zip.write_bytes(
        _make_gkg_zip_bytes(
            b2_id,
            [
                _make_gkg_row(
                    GKGRECORDID=f"{b1_id}-1",  # duplicate of Batch 1 record!
                    SourceCommonName="reuters.com",
                    **{"V2.1DATE": "20261210094500"},
                ),
                _make_gkg_row(
                    GKGRECORDID=f"{b2_id}-3",
                    SourceCommonName="reuters.com",
                    Themes="ECON_INFLATION;TECH_AI",
                    V2Themes="ECON_INFLATION,15;TECH_AI,60",
                    Persons="alice smith;bob jones",
                    V2Persons="Alice Smith,10;Bob Jones,50",
                    **{"V2.1DATE": "20261210101000"},
                ),
            ],
        )
    )

    # Add Batch 3 on next day
    b3_zip.write_bytes(
        _make_gkg_zip_bytes(
            b3_id,
            [
                _make_gkg_row(
                    GKGRECORDID=f"{b3_id}-4",
                    SourceCommonName="apnews.com",
                    Themes="TECH_AI",
                    V2Themes="TECH_AI,20",
                    **{"V2.1DATE": "20261211090000"},
                )
            ],
        )
    )

    sum2 = ingest_gkg_batches(discover_raw_gkg_batches(dirs["raw"]), output_directory=out_dir)
    # Batch 1 skipped idempotently; Batch 2 recovered; Batch 3 processed
    assert sum2.skipped_batches == 1
    assert sum2.processed_batches == 2
    assert sum2.failed_batches == 0
    assert sum2.total_cross_batch_duplicates == 1
    assert sum2.total_records_written == 2  # 1 unique in b2 + 1 unique in b3

    # Verify cross-batch duplicate was logged in rejected CSV with provenance
    b2_res = next(r for r in sum2.results if r.batch_id == b2_id)
    assert b2_res.status == "partial_success"
    assert b2_res.rejected_path is not None and b2_res.rejected_path.exists()
    rej_df = pd.read_csv(b2_res.rejected_path)
    assert "first seen in batch" in rej_df.loc[0, "rejection_reason"].lower()

    # Batch inventory & single-batch read
    batches_tbl = list_processed_batches(out_dir, include_standalone=False)
    assert len(batches_tbl) == 3
    b1_df = load_batch_parquet(b1_id, base_dir=out_dir)
    assert len(b1_df) == 2
    assert list(b1_df["source_batch_id"]) == [b1_id, b1_id]

    # Corrupted extra Parquet in batches/ is skipped gracefully by load_combined_batches
    corrupt_pq = dirs["batches"] / "gkg_99990101000000.parquet"
    corrupt_pq.write_bytes(b"corrupt-parquet-bytes")
    combined_df, c_info = load_combined_batches(out_dir)
    assert c_info["batches_loaded"] == 3
    assert len(c_info["skipped_missing_or_corrupt"]) == 1
    assert len(combined_df) == 4
    assert list(combined_df["GKGRECORDID"]) == [
        f"{b1_id}-1",
        f"{b1_id}-2",
        f"{b2_id}-3",
        f"{b3_id}-4",
    ]

    # Test combined filtering by batch_start/end and pub_start/end
    day1_pub, _ = load_combined_batches(out_dir, pub_start="2026-12-10", pub_end="2026-12-10")
    assert len(day1_pub) == 3
    day2_batch, _ = load_combined_batches(
        out_dir, batch_start="2026-12-11T00:00:00Z", batch_end="2026-12-11T23:59:59Z"
    )
    assert len(day2_batch) == 1 and day2_batch.loc[0, "GKGRECORDID"] == f"{b3_id}-4"

    # Test combined deduplication if two Parquets overlap manually
    dup_df = b1_df.copy()
    save_batch_parquet(dup_df, "20261210103000", dirs["batches"])
    dedup_combined, d_info = load_combined_batches(out_dir, deduplicate=True)
    assert d_info["cross_batch_duplicates_removed"] == 2
    assert len(dedup_combined) == 4


# ---------------------------------------------------------------------------
# 4. Longitudinal Multi-Batch Analytics Tests
# ---------------------------------------------------------------------------


def test_longitudinal_analytics_across_multiple_batches(tmp_path: Path) -> None:
    out_dir = tmp_path / "data"
    dirs = ensure_storage_dirs(out_dir)

    batches = [
        (
            "20261101120000",
            [
                _make_gkg_row(
                    GKGRECORDID="20261101120000-1",
                    SourceCommonName="reuters.com",
                    Themes="ECON_INFLATION",
                    V2Themes="ECON_INFLATION,10",
                    Persons="alice smith",
                    V2Persons="Alice Smith,10",
                    **{"V2.1DATE": "20261101110000"},
                )
            ],
        ),
        (
            "20261101123000",  # 30-min jump -> 1 missing 15-min slot!
            [
                _make_gkg_row(
                    GKGRECORDID="20261101123000-2",
                    SourceCommonName="bbc.com",
                    Themes="ECON_INFLATION;ENV_CLIMATE",
                    V2Themes="ECON_INFLATION,10;ENV_CLIMATE,40",
                    Persons="alice smith;bob jones",
                    V2Persons="Alice Smith,10;Bob Jones,30",
                    **{"V2.1DATE": "20261115100000"},
                )
            ],
        ),
        (
            "20261205120000",
            [
                _make_gkg_row(
                    GKGRECORDID="20261205120000-3",
                    SourceCommonName="reuters.com",
                    Themes="ENV_CLIMATE",
                    V2Themes="ENV_CLIMATE,25",
                    **{"V2.1DATE": "20261205113000"},
                )
            ],
        ),
    ]
    for bid, rows in batches:
        (dirs["raw"] / f"{bid}.gkg.csv.zip").write_bytes(_make_gkg_zip_bytes(bid, rows))

    ingest_gkg_batches(discover_raw_gkg_batches(dirs["raw"]), output_directory=out_dir)
    combined_df, _ = load_combined_batches(out_dir)

    res = run_full_analysis(combined_df, top_n=10, freq="M")
    ov = res["overview"]
    assert ov["total_records"] == 3
    assert ov["total_batches"] == 3
    assert ov["earliest_batch_date"] == pd.Timestamp("2026-11-01 12:00:00+00:00")
    assert ov["latest_batch_date"] == pd.Timestamp("2026-12-05 12:00:00+00:00")
    assert ov["earliest_publication_date"] == pd.Timestamp("2026-11-01 11:00:00")
    assert ov["latest_publication_date"] == pd.Timestamp("2026-12-05 11:30:00")
    assert ov["total_unique_sources"] == 2

    tt = res["time_trends"]
    assert tt["is_single_timestamp_batch"] is False
    assert tt["is_single_batch_timestamp"] is False
    assert len(tt["daily"]) == 3
    assert len(tt["weekly"]) == 3
    assert len(tt["monthly"]) == 2
    assert tt["missing_batch_gaps_count"] == 2  # 30-min gap + 34-day gap
    assert tt["batch_timeline"].loc[1, "missing_15min_slots"] == 1

    # Theme, publisher, and entity aggregation across batches + provenance in record drill-down
    theme_matches = filter_records_by_theme(combined_df, "ECON_INFLATION")
    assert len(theme_matches) == 2
    assert "batch_id" in theme_matches.columns
    assert set(theme_matches["batch_id"]) == {"20261101120000", "20261101123000"}

    src_res = analyze_sources(combined_df)
    assert src_res["top_sources"].iloc[0]["source"] == "reuters.com"
    assert src_res["top_sources"].iloc[0]["article_count"] == 2

    ent_res = analyze_entities(combined_df)
    alice_row = ent_res["top_persons"][ent_res["top_persons"]["normalized_key"] == "alice smith"].iloc[0]
    assert alice_row["record_count"] == 2

    # Empty coverage check
    empty_cov = analyze_coverage_over_time(pd.DataFrame())
    assert empty_cov["batch_timeline"].empty
    assert empty_cov["daily"].empty


def test_phase3_streamlit_tab_present_and_no_autodownload() -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file("app.py").run(timeout=45)
    assert not at.exception
    tab_labels = [t.label for t in at.tabs]
    assert "Phase 1: Ingestion & ETL" in tab_labels
    assert "Phase 2: Exploratory Analytics & NLP" in tab_labels
    assert "Phase 3: Multi-Batch Ingestion & History" in tab_labels
    # Opening dashboard must never auto-download files
    assert not any("Download complete" in s.value for s in at.success)
