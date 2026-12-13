"""Multi-batch GKG 2.1 ingestion, timestamp semantics, Parquet store, analytics, and upload UI tests."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from unittest.mock import patch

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
# 2. Batch Processing, Idempotency, Recovery, Cross-Batch Dedup & Parquet Store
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


def test_streamlit_single_page_layout_no_sidebar_no_tabs_no_network_on_startup() -> None:
    from streamlit.testing.v1 import AppTest

    with patch("urllib.request.urlopen") as mock_urlopen:
        at = AppTest.from_file("app.py").run(timeout=45)
        assert not at.exception
        assert mock_urlopen.call_count == 0
    assert len(at.sidebar) == 0
    assert len(at.tabs) == 0
    assert not any(s.label == "Preview rows" for s in at.slider)
    markdown_text = "\n".join(m.value for m in at.markdown)
    for heading in (
        "## 1. Upload Datasets",
        "## 2. Processing Results",
        "## 3. Analytics Dashboard",
        "## 4. Data History",
    ):
        assert heading in markdown_text
    assert not any("Download Selected GKG Batches" in b.label for b in at.button)
    assert not any(s.label == "Manifest Source" for s in at.selectbox)


def test_loader_handles_oversized_gkg_extras_field(tmp_path: Path) -> None:
    """Real GKG 2.1 rows can have >131KB Extras fields; loader must raise csv limit safely."""
    from modules.loader import load_dataset

    huge_extras = "A" * 420_000
    row = _make_gkg_row(**{"GKGRECORDID": "20261211143000-1", "V2.1DATE": "20261211143000", "Extras": huge_extras})
    zip_path = tmp_path / "20261211143000.gkg.csv.zip"
    zip_path.write_bytes(_make_gkg_zip_bytes("20261211143000", [row]))

    loaded = load_dataset(zip_path)
    assert loaded.file_format == "gkg_2_1"
    assert len(loaded.df) == 1
    assert len(str(loaded.df["Extras"].iloc[0])) == 420_000


def test_streamlit_upload_single_and_multiple_gkg_zips_idempotent_and_analytics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uploading 1 GKG ZIP, then multiple GKG ZIPs with overlap/repeat, handles idempotency and feeds Analytics Dashboard."""
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("INSIGHTGRAPH_DATA_DIR", str(tmp_path))

    b1 = "20261211140000"
    b2 = "20261211141500"
    zip1_bytes = _make_gkg_zip_bytes(b1, [_make_gkg_row(**{"GKGRECORDID": f"{b1}-1", "V2.1DATE": b1})])
    zip2_bytes = _make_gkg_zip_bytes(b2, [_make_gkg_row(**{"GKGRECORDID": f"{b2}-1", "V2.1DATE": b2})])

    # 1. Upload single GKG ZIP and process
    at = AppTest.from_file("app.py", default_timeout=45).run()
    assert not at.exception
    at.file_uploader[0].upload(f"{b1}.gkg.csv.zip", zip1_bytes, "application/zip").run()
    assert not at.exception
    [b for b in at.button if b.label == "Process Uploaded Data"][0].click().run()
    assert not at.exception
    assert (tmp_path / "processed" / "batches" / f"gkg_{b1}.parquet").exists()

    # 2. Upload multiple GKG ZIPs (b1 again + new b2) -> b1 skipped idempotently, b2 processed cleanly
    at_multi = AppTest.from_file("app.py", default_timeout=45).run()
    at_multi.file_uploader[0].upload(f"{b1}.gkg.csv.zip", zip1_bytes, "application/zip")
    at_multi.file_uploader[0].upload(f"{b2}.gkg.csv.zip", zip2_bytes, "application/zip")
    at_multi.run()
    assert not at_multi.exception
    [b for b in at_multi.button if b.label == "Process Uploaded Data"][0].click().run()
    assert not at_multi.exception
    metrics_after_multi = {m.label: m.value for m in at_multi.metric}
    assert metrics_after_multi["Processed"] == "1"
    assert metrics_after_multi["Skipped (Existing)"] == "1"
    assert (tmp_path / "processed" / "batches" / f"gkg_{b2}.parquet").exists()

    # 3. Analytics Dashboard reads the combined 2-batch historical dataset immediately (and on refresh)
    assert not at_multi.exception
    ov_metrics = {m.label: m.value for m in at_multi.metric}
    assert ov_metrics["Total Unique Records"] == "2"
    assert ov_metrics["Processed Batches"] == "2"
    markdown_text = "\n".join(m.value for m in at_multi.markdown)
    for sec in (
        "1. Dataset Overview",
        "2. Temporal Analysis",
        "3. Theme Exploration",
        "4. Publisher Analysis",
        "5. Entity Analysis",
        "## 4. Data History",
    ):
        assert sec in markdown_text

    # Re-uploading an already-processed batch skips it idempotently while keeping output downloads working
    at_skip = AppTest.from_file("app.py", default_timeout=45).run()
    at_skip.file_uploader[0].upload(f"{b1}.gkg.csv.zip", zip1_bytes, "application/zip").run()
    [b for b in at_skip.button if b.label == "Process Uploaded Data"][0].click().run()
    assert not at_skip.exception
    skip_metrics = {m.label: m.value for m in at_skip.metric}
    assert skip_metrics["Skipped (Existing)"] == "1"
    skip_dl_labels = [w.proto.label for w in at_skip.get("download_button")]
    assert "Download Processed Parquet" in skip_dl_labels
    assert "Download ETL Report (.txt)" in skip_dl_labels
    assert "Download ETL Report (.json)" in skip_dl_labels


def test_streamlit_output_download_buttons_functional_and_missing_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Parquet, TXT/JSON reports, and Rejected CSV download buttons carry exact current-run payloads and handle missing outputs."""
    import json
    import pyarrow.parquet as pq
    from streamlit.delta_generator import DeltaGenerator
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("INSIGHTGRAPH_DATA_DIR", str(tmp_path))

    captured: list[dict[str, object]] = []
    orig_download_button = DeltaGenerator.download_button

    def spy_download_button(self, label, data, file_name=None, mime=None, **kwargs):
        captured.append(
            {
                "label": label,
                "data": data if isinstance(data, bytes) else str(data).encode("utf-8"),
                "file_name": file_name,
                "mime": mime,
            }
        )
        return orig_download_button(self, label=label, data=data, file_name=file_name, mime=mime, **kwargs)

    monkeypatch.setattr(DeltaGenerator, "download_button", spy_download_button)

    # 1. Single GKG ZIP with within-batch duplicate -> expects all 4 downloads (Parquet, TXT, JSON, Rejected CSV)
    bid = "20261211140000"
    row_dup = _make_gkg_row(**{"GKGRECORDID": f"{bid}-1", "V2.1DATE": bid})
    dup_zip = _make_gkg_zip_bytes(bid, [row_dup, row_dup])

    at = AppTest.from_file("app.py", default_timeout=45).run()
    at.file_uploader[0].upload(f"{bid}.gkg.csv.zip", dup_zip, "application/zip").run()
    captured.clear()
    [b for b in at.button if b.label == "Process Uploaded Data"][0].click().run()
    assert not at.exception

    dl_widgets = at.get("download_button")
    labels = [w.proto.label for w in dl_widgets]
    assert labels == [
        "Download Processed Parquet",
        "Download ETL Report (.txt)",
        "Download ETL Report (.json)",
        "Download Rejected Records (.csv)",
    ]

    by_label = {item["label"]: item for item in captured}
    pq_bytes = by_label["Download Processed Parquet"]["data"]
    assert pq.read_table(io.BytesIO(pq_bytes)).num_rows == 1
    assert by_label["Download Processed Parquet"]["file_name"] == f"gkg_{bid}.parquet"

    txt_text = by_label["Download ETL Report (.txt)"]["data"].decode("utf-8")
    assert bid in txt_text

    json_payload = json.loads(by_label["Download ETL Report (.json)"]["data"].decode("utf-8"))
    assert json_payload["batch_id"] == bid
    assert json_payload["processed_count"] == 1
    assert json_payload["within_batch_duplicates"] == 1

    rej_df = pd.read_csv(io.BytesIO(by_label["Download Rejected Records (.csv)"]["data"]))
    assert len(rej_df) == 1
    assert rej_df["GKGRECORDID"].iloc[0] == f"{bid}-1"

    # Missing output file handling: remove rejected CSV on disk & rerun without error -> rejected button disappears cleanly
    rej_files = list((tmp_path / "rejected").glob("*.csv"))
    assert len(rej_files) == 1
    rej_files[0].unlink()
    captured.clear()
    at.run()
    assert not at.exception
    assert [w.proto.label for w in at.get("download_button")] == [
        "Download Processed Parquet",
        "Download ETL Report (.txt)",
        "Download ETL Report (.json)",
    ]

    # 2. Single generic CSV with NO rejected rows -> renders Parquet, TXT, JSON only (no Rejected CSV button)
    csv_bytes = (
        "title,content,source,published_at\n"
        "Clean Story,Substantial clean news article text here.,example.com,2026-12-11T10:00:00Z\n"
    ).encode("utf-8")
    at_csv = AppTest.from_file("app.py", default_timeout=45).run()
    at_csv.file_uploader[0].upload("clean_news.csv", csv_bytes, "text/csv").run()
    captured.clear()
    [b for b in at_csv.button if b.label == "Process Uploaded Data"][0].click().run()
    assert not at_csv.exception
    csv_labels = [w.proto.label for w in at_csv.get("download_button")]
    assert csv_labels == [
        "Download Processed Parquet",
        "Download ETL Report (.txt)",
        "Download ETL Report (.json)",
    ]
    csv_by_label = {item["label"]: item for item in captured}
    generic_json = json.loads(csv_by_label["Download ETL Report (.json)"]["data"].decode("utf-8"))
    assert generic_json["schema_type"] == "generic"
    assert generic_json["processed_count"] == 1
    assert pq.read_table(io.BytesIO(csv_by_label["Download Processed Parquet"]["data"])).num_rows == 1

    # 2b. Single generic JSON dataset -> processes cleanly, offers downloads, and populates Analytics sections
    json_bytes = json.dumps(
        [
            {
                "title": "JSON Policy Briefing",
                "content": "Government officials met industry leaders to review clean energy standards.",
                "source": "jsonnews.example",
                "published_at": "2026-12-11T11:30:00Z",
                "category": "Policy",
            }
        ]
    ).encode("utf-8")
    json_dir = tmp_path / "json_only"
    monkeypatch.setenv("INSIGHTGRAPH_DATA_DIR", str(json_dir))
    at_json = AppTest.from_file("app.py", default_timeout=45).run()
    at_json.file_uploader[0].upload("news_feed.json", json_bytes, "application/json").run()
    captured.clear()
    [b for b in at_json.button if b.label == "Process Uploaded Data"][0].click().run()
    assert not at_json.exception
    assert [w.proto.label for w in at_json.get("download_button")] == [
        "Download Processed Parquet",
        "Download ETL Report (.txt)",
        "Download ETL Report (.json)",
    ]
    json_md = "\n".join(m.value for m in at_json.markdown)
    for sec in (
        "1. Dataset Overview",
        "2. Temporal Analysis",
        "3. Theme Exploration",
        "4. Publisher Analysis",
        "5. Entity Analysis",
    ):
        assert sec in json_md

    # Restore tmp_path for subsequent checks
    monkeypatch.setenv("INSIGHTGRAPH_DATA_DIR", str(tmp_path))

    # 3. Multiple GKG ZIP uploads -> per-file downloads rendered cleanly without duplicate widget keys
    b2 = "20261211141500"
    b3 = "20261211143000"
    z2 = _make_gkg_zip_bytes(b2, [_make_gkg_row(**{"GKGRECORDID": f"{b2}-1", "V2.1DATE": b2})])
    z3 = _make_gkg_zip_bytes(b3, [_make_gkg_row(**{"GKGRECORDID": f"{b3}-1", "V2.1DATE": b3})])
    at_m = AppTest.from_file("app.py", default_timeout=45).run()
    at_m.file_uploader[0].upload(f"{b2}.gkg.csv.zip", z2, "application/zip")
    at_m.file_uploader[0].upload(f"{b3}.gkg.csv.zip", z3, "application/zip")
    at_m.run()
    captured.clear()
    [b for b in at_m.button if b.label == "Process Uploaded Data"][0].click().run()
    assert not at_m.exception
    multi_labels = [w.proto.label for w in at_m.get("download_button")]
    assert multi_labels.count("Download Processed Parquet") == 2
    assert multi_labels.count("Download ETL Report (.txt)") == 2
    assert multi_labels.count("Download ETL Report (.json)") == 2
    assert {item["file_name"] for item in captured if item["label"] == "Download Processed Parquet"} == {
        f"gkg_{b2}.parquet",
        f"gkg_{b3}.parquet",
    }


def test_streamlit_hides_duplicate_clock_when_v21date_matches_batch_and_withholds_single_day_chart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """App avoids duplicate clock tabs when V2.1DATE == GKGRECORDID[:14] and guards single-day charts when they differ."""
    from streamlit.testing.v1 import AppTest

    # Case A: V2.1DATE == batch_id on 100% of records (standard live Web feed behavior)
    dir_same = tmp_path / "same_ts"
    for batch_id in ("20261211140000", "20261211141500"):
        row = _make_gkg_row(**{"GKGRECORDID": f"{batch_id}-1", "V2.1DATE": batch_id})
        raw_zip = dir_same / "raw" / f"{batch_id}.gkg.csv.zip"
        raw_zip.parent.mkdir(parents=True, exist_ok=True)
        raw_zip.write_bytes(_make_gkg_zip_bytes(batch_id, [row]))
        assert ingest_gkg_batch(raw_zip, output_directory=dir_same).status == "success"

    monkeypatch.setenv("INSIGHTGRAPH_DATA_DIR", str(dir_same))
    with patch("urllib.request.urlopen") as mock_urlopen:
        at = AppTest.from_file("app.py", default_timeout=45).run()
        assert not at.exception
        assert mock_urlopen.call_count == 0
        scope_radio = [r for r in at.radio if r.label == "Dataset Scope"][0]
        scope_radio.set_value("Combined Historical Dataset").run()
        [b for b in at.button if b.label == "Generate Analytical Summary"][0].click().run()
        assert not at.exception
        assert mock_urlopen.call_count == 0
        assert len(at.tabs) == 0
        assert any("matches the GKG batch timestamp" in i.value for i in at.info)
        md_same = "\n".join(m.value for m in at.markdown)
        assert "#### GDELT Document/Update Timestamp (V2.1DATE)" not in md_same

    # Case B: V2.1DATE differs from batch_id across sub-day records within 1 day
    dir_diff = tmp_path / "diff_ts"
    for batch_id, v21_date in (("20261211140000", "20261211090000"), ("20261211141500", "20261211103000")):
        row = _make_gkg_row(**{"GKGRECORDID": f"{batch_id}-1", "V2.1DATE": v21_date})
        raw_zip = dir_diff / "raw" / f"{batch_id}.gkg.csv.zip"
        raw_zip.parent.mkdir(parents=True, exist_ok=True)
        raw_zip.write_bytes(_make_gkg_zip_bytes(batch_id, [row]))
        assert ingest_gkg_batch(raw_zip, output_directory=dir_diff).status == "success"

    monkeypatch.setenv("INSIGHTGRAPH_DATA_DIR", str(dir_diff))
    at_diff = AppTest.from_file("app.py", default_timeout=45).run()
    [r for r in at_diff.radio if r.label == "Dataset Scope"][0].set_value("Combined Historical Dataset").run()
    [b for b in at_diff.button if b.label == "Generate Analytical Summary"][0].click().run()
    assert not at_diff.exception
    assert len(at_diff.tabs) == 0
    md_diff = "\n".join(m.value for m in at_diff.markdown)
    assert "#### GDELT Document/Update Timestamp (V2.1DATE)" in md_diff
    assert "#### Batch-Time Analysis (UTC)" in md_diff
    assert any("fall within a single Daily (D) bucket" in i.value for i in at_diff.info)


def test_v21date_batch_equality_diagnostics_mixed_and_missing() -> None:
    """Diagnostics report exact equality percentages safely across 0%, partial, 100%, and NaT/0."""
    # Partial: 1 matches, 1 differs, 1 missing V2.1DATE ("0")
    raw_df = pd.DataFrame(
        {
            "GKGRECORDID": ["20261211140000-1", "20261211141500-2", "20261211143000-3", "BAD_ID"],
            "V2.1DATE": ["20261211140000", "20261210080000", "0", "20261211143000"],
            "SourceCollectionIdentifier": ["1", "1", "2", "1"],
            "SourceCommonName": ["a.com", "b.com", "c.org", "d.com"],
            "DocumentIdentifier": ["https://a.com/1", "https://b.com/2", "10.1000/xyz", "https://d.com/4"],
            "Themes": ["", "", "", ""],
            "V2Themes": ["", "", "", ""],
            "Persons": ["", "", "", ""],
            "V2Persons": ["", "", "", ""],
            "Organizations": ["", "", "", ""],
            "V2Organizations": ["", "", "", ""],
            "Locations": ["", "", "", ""],
            "V2Locations": ["", "", "", ""],
            "Counts": ["", "", "", ""],
            "V2Counts": ["", "", "", ""],
            "V2Tone": ["0,0,0,0,0,0,10"] * 4,
            "Dates": ["", "", "", ""],
            "GCAM": ["", "", "", ""],
            "SharingImage": ["", "", "", ""],
            "RelatedImages": ["", "", "", ""],
            "SocialImageEmbeds": ["", "", "", ""],
            "SocialVideoEmbeds": ["", "", "", ""],
            "Quotations": ["", "", "", ""],
            "AllNames": ["", "", "", ""],
            "Amounts": ["", "", "", ""],
            "TranslationInfo": ["", "", "", ""],
            "Extras": ["", "", "", ""],
        }
    )
    parsed, _, _ = parse_gkg_dataframe(raw_df)
    ov = compute_dataset_overview(parsed)
    cov = analyze_coverage_over_time(parsed)
    # Row 0 (matches), Row 1 (differs) are the only 2 comparable rows; Row 2 has V2.1DATE=0 (NaT), Row 3 has BAD_ID (NaT batch_ts)
    assert ov["v21date_batch_comparable_records"] == 2
    assert ov["v21date_equals_batch_records"] == 1
    assert ov["v21date_equals_batch_pct"] == pytest.approx(50.0)
    assert ov["v21date_matches_batch_all"] is False
    assert cov["v21date_equals_batch_pct"] == pytest.approx(50.0)
    assert cov["v21date_matches_batch_all"] is False


def test_storage_columns_projection_with_pub_filter_and_standalone_batch_bound(tmp_path: Path) -> None:
    """pub_start/pub_end filters accurately even when omitted from `columns`, and standalone NaT batch rows are dropped under batch bounds."""
    out_dir = tmp_path / "data"
    dirs = ensure_storage_dirs(out_dir)

    b1 = _make_gkg_row(**{"GKGRECORDID": "20261210140000-1", "V2.1DATE": "20261210140000"})
    b2 = _make_gkg_row(**{"GKGRECORDID": "20261211140000-1", "V2.1DATE": "20261211140000"})
    for bid, row in (("20261210140000", b1), ("20261211140000", b2)):
        zp = dirs["raw"] / f"{bid}.gkg.csv.zip"
        zp.write_bytes(_make_gkg_zip_bytes(bid, [row]))
        assert ingest_gkg_batch(zp, output_directory=out_dir).status == "success"

    # Write a standalone Parquet containing one row without a valid GKGRECORDID batch timestamp (NaT)
    standalone_df = pd.DataFrame(
        {
            "GKGRECORDID": ["INVALID_STANDALONE_ID"],
            "SourceCommonName": ["standalone.example"],
            "gkg_publication_date": [pd.Timestamp("2026-12-11 12:00:00")],
            "gkg_date": [pd.Timestamp("2026-12-11 12:00:00")],
        }
    )
    standalone_df.to_parquet(dirs["processed"] / "standalone.parquet", index=False)

    # 1. Passing `columns` omitting gkg_publication_date must still honor `pub_start`/`pub_end`
    filtered_cols, _ = load_combined_batches(
        out_dir,
        pub_start="2026-12-11T00:00:00Z",
        pub_end="2026-12-11T23:59:59Z",
        columns=["GKGRECORDID", "SourceCommonName"],
    )
    assert list(filtered_cols["GKGRECORDID"]) == ["20261211140000-1"]
    assert "gkg_publication_date" not in filtered_cols.columns

    # 2. Including standalone with batch_start/batch_end excludes rows with NaT gkg_batch_timestamp_utc
    bounded, _ = load_combined_batches(
        out_dir,
        include_standalone=True,
        batch_start="2026-12-11",
        batch_end="2026-12-11",
    )
    assert list(bounded["GKGRECORDID"]) == ["20261211140000-1"]


def test_streamlit_metric_cards_populated_with_dark_theme_css(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Metric cards in Upload Datasets & Processing Results must have populated values and readable dark-theme CSS."""
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("INSIGHTGRAPH_DATA_DIR", str(tmp_path))

    bid = "20261211140000"
    zip_bytes = _make_gkg_zip_bytes(bid, [_make_gkg_row(**{"GKGRECORDID": f"{bid}-1", "V2.1DATE": bid})])

    at = AppTest.from_file("app.py", default_timeout=45).run()
    assert not at.exception

    # CSS verification: dark card surface + explicit light value & muted-light label colors
    style_blocks = [m.value for m in at.markdown if "<style>" in m.value]
    assert len(style_blocks) == 1
    css = style_blocks[0]
    assert 'div[data-testid="stMetric"]' in css
    assert "background-color: #161E2E" in css
    assert "background-color: #F8FAFC" not in css
    assert 'div[data-testid="stMetricValue"]' in css and "color: #F8FAFC" in css
    assert 'div[data-testid="stMetricLabel"]' in css and "color: #CBD5E1" in css

    # Upload 1 file -> 4 Upload Datasets metric cards must carry real non-empty values
    at.file_uploader[0].upload(f"{bid}.gkg.csv.zip", zip_bytes, "application/zip").run()
    assert not at.exception
    upload_metrics = {m.label: m.value for m in at.metric}
    assert upload_metrics["Detected Format"] == "GKG_2_1"
    assert upload_metrics["Encoding"]
    assert upload_metrics["Raw Records"] == "1"
    assert upload_metrics["Malformed at Load"] == "0"

    # Click Process Uploaded Data -> 5 Processing Results metric cards must carry real dynamic values
    [b for b in at.button if b.label == "Process Uploaded Data"][0].click().run()
    assert not at.exception
    all_metrics = {m.label: m.value for m in at.metric}
    assert all_metrics["Processed"] == "1"
    assert all_metrics["Skipped (Existing)"] == "0"
    assert all_metrics["Failed"] == "0"
    assert all_metrics["Unique Records Written"] == "1"
    assert all_metrics["Duplicates Removed"] == "0"


def test_load_combined_batches_handles_none_or_nan_parquet_path(tmp_path: Path) -> None:
    """Registry entries with parquet_path=None (rendered as float NaN by pandas) must not crash load_combined_batches."""
    from modules.storage import load_batch_registry, save_batch_registry

    out_dir = tmp_path / "data"
    dirs = ensure_storage_dirs(out_dir)

    b1 = _make_gkg_row(**{"GKGRECORDID": "20261211140000-1", "V2.1DATE": "20261211140000"})
    zp = dirs["raw"] / "20261211140000.gkg.csv.zip"
    zp.write_bytes(_make_gkg_zip_bytes("20261211140000", [b1]))
    assert ingest_gkg_batch(zp, output_directory=out_dir).status == "success"

    # Simulate an incomplete/in-progress registry entry without a parquet_path
    registry = load_batch_registry(dirs["metadata"])
    registry["batches"]["20261211141500"] = {
        "batch_id": "20261211141500",
        "status": "in_progress",
        "parquet_path": None,
    }
    save_batch_registry(registry, dirs["metadata"])

    combined_df, info = load_combined_batches(out_dir)
    assert len(combined_df) == 1
    assert any(item["batch_id"] == "20261211141500" for item in info["skipped_missing_or_corrupt"])





