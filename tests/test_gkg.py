"""Targeted tests for GDELT GKG 2.1 ingestion, schema, parsing, validation, and ETL."""

from __future__ import annotations

import gzip
import json
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from modules.etl import run_etl
from modules.gkg import (
    GKG_21_COLUMNS,
    GKGValidationConfig,
    detect_gkg_outliers,
    parse_gkg_amounts,
    parse_gkg_counts,
    parse_gkg_date,
    parse_gkg_dates,
    parse_gkg_gcam,
    parse_gkg_locations,
    parse_gkg_name_offset_list,
    parse_gkg_quotations,
    parse_gkg_translation_info,
    parse_gkg_v2tone,
    validate_document_identifier,
)
from modules.loader import MalformedFileError, load_dataset
from modules.schema import detect_schema
from modules.validation import validate_dataset


def _make_gkg_row(**overrides: str) -> str:
    """Build a valid 27-field tab-delimited GKG 2.1 row from official column names."""
    defaults: dict[str, str] = {
        "GKGRECORDID": "20260408120000-1",
        "V2.1DATE": "20260408120000",
        "SourceCollectionIdentifier": "1",
        "SourceCommonName": "reuters.com",
        "DocumentIdentifier": "https://www.reuters.com/world/sample-story",
        "Counts": "PROTEST#150#demonstrators#1#France#FR#FR00#48.8566#2.3522#-1456928",
        "V2Counts": "PROTEST#150#demonstrators#1#France#FR#FR00#48.8566#2.3522#-1456928#120",
        "Themes": "PROTEST;ECON_TAXATION",
        "V2Themes": "PROTEST,110;ECON_TAXATION,240",
        "Locations": "1#France#FR#FR00#48.8566#2.3522#-1456928",
        "V2Locations": "1#Paris, France#FR#FR00#FR00A8#48.8566#2.3522#-1456928#150",
        "Persons": "Jane Doe",
        "V2Persons": "Doe, Jane,85;Jean Dupont,210",
        "Organizations": "European Union",
        "V2Organizations": "European Union,300",
        "V2Tone": "1.5,3.2,1.7,4.9,12.0,1.2,450",
        "Dates": "3#4#8#2026#90",
        "GCAM": "wc:450,c1.3:2.5",
        "SharingImage": "https://www.reuters.com/img/lead.jpg",
        "RelatedImages": "https://www.reuters.com/img/1.jpg;https://www.reuters.com/img/2.jpg",
        "SocialImageEmbeds": "",
        "SocialVideoEmbeds": "",
        "Quotations": "100|24|said|We must act now.#250|18|added|Policy reform continues.",
        "AllNames": "Paris Climate Accord,400",
        "Amounts": "150,demonstrators,120;2.5,billion euros,350",
        "TranslationInfo": "srclc:fra;eng:Moses 2.1",
        "Extras": '<PAGE_TITLE>"Sample Story Title"</PAGE_TITLE>',
    }
    defaults.update(overrides)
    return "\t".join(defaults[col] for col in GKG_21_COLUMNS)


def test_gkg_loader_delimiter_headerless_mapping_and_field_count(tmp_path: Path) -> None:
    gkg_file = tmp_path / "20260408120000.gkg.csv"
    rows = [_make_gkg_row(GKGRECORDID=f"20260408120000-{i}") for i in range(75)]
    gkg_file.write_text("\n".join(rows), encoding="utf-8")

    result = load_dataset(gkg_file)

    assert result.file_format == "gkg_2_1"
    assert result.raw_record_count == 75  # verifies no 50-row arbitrary limit
    assert list(result.df.columns) == list(GKG_21_COLUMNS)
    assert len(result.df.columns) == 27
    assert result.df.loc[0, "GKGRECORDID"] == "20260408120000-0"
    # Unescaped quotes inside Extras XML did not break TSV parsing
    assert result.df.loc[0, "Extras"] == '<PAGE_TITLE>"Sample Story Title"</PAGE_TITLE>'


def test_gkg_loader_compressed_zip_and_gzip(tmp_path: Path) -> None:
    row_text = _make_gkg_row(GKGRECORDID="20260408120000-10")

    zip_path = tmp_path / "20260408120000.gkg.csv.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("20260408120000.gkg.csv", row_text)

    res_zip = load_dataset(zip_path)
    assert res_zip.file_format == "gkg_2_1"
    assert res_zip.metadata["compression"] == "zip"
    assert res_zip.raw_record_count == 1

    gz_path = tmp_path / "20260408120000.gkg.csv.gz"
    gz_path.write_bytes(gzip.compress(row_text.encode("utf-8")))

    res_gz = load_dataset(gz_path)
    assert res_gz.file_format == "gkg_2_1"
    assert res_gz.metadata["compression"] == "gzip"
    assert res_gz.raw_record_count == 1


def test_gkg_loader_detects_malformed_records_and_wrong_field_count(tmp_path: Path) -> None:
    partial_file = tmp_path / "mixed.gkg.tsv"
    partial_file.write_text(
        _make_gkg_row(GKGRECORDID="20260408120000-1") + "\n"
        + "20260408120000-2\t20260408120000\t1\tonly_four_fields\n"
        + _make_gkg_row(GKGRECORDID="20260408120000-3") + "\n",
        encoding="utf-8",
    )

    res = load_dataset(partial_file)
    assert res.raw_record_count == 2
    assert len(res.malformed_records) == 1
    assert res.malformed_records[0]["line_number"] == 2
    assert "27" in res.malformed_records[0]["error"]

    bad_all = tmp_path / "bad_all.gkg"
    bad_all.write_text("a,b,c\n1,2,3\n", encoding="utf-8")
    with pytest.raises(MalformedFileError):
        load_dataset(bad_all, dataset_format="gkg_2_1")


def test_gkg_schema_does_not_force_title_or_content() -> None:
    schema = detect_schema(GKG_21_COLUMNS)

    assert schema.schema_type == "gkg_2_1"
    assert schema.primary_id_field == "GKGRECORDID"
    assert schema.has_usable_text is True
    assert "title" not in schema.reverse_mapping
    assert "content" not in schema.reverse_mapping
    assert schema.errors == []


def test_gkg_multivalue_field_parsers() -> None:
    persons, p_bad = parse_gkg_name_offset_list("Doe, Jane,85;Jean Dupont,210", key_name="person")
    assert p_bad == 0
    assert persons == [
        {"person": "Doe, Jane", "offset": 85},
        {"person": "Jean Dupont", "offset": 210},
    ]

    locs, l_bad, l_issues = parse_gkg_locations(
        "1#Paris, France#FR#FR00#FR00A8#48.8566#2.3522#-1456928#150", v2=True
    )
    assert l_bad == 0 and l_issues == []
    assert locs[0]["adm2_code"] == "FR00A8"
    assert locs[0]["latitude"] == pytest.approx(48.8566)
    assert locs[0]["offset"] == 150

    counts, c_bad = parse_gkg_counts(
        "PROTEST#150#demonstrators#1#France#FR#FR00#48.8566#2.3522#-1456928#120", v2=True
    )
    assert c_bad == 0
    assert counts[0]["count"] == 150.0 and counts[0]["offset"] == 120

    dates, d_bad = parse_gkg_dates("3#4#8#2026#90")
    assert d_bad == 0 and dates[0]["year"] == 2026

    quotes, q_bad = parse_gkg_quotations("100|24|said|We must act now.")
    assert q_bad == 0 and quotes[0]["verb"] == "said"

    amounts, a_bad = parse_gkg_amounts("2.5,billion euros,350")
    assert a_bad == 0 and amounts[0]["amount"] == 2.5

    gcam, g_bad = parse_gkg_gcam("wc:450,c1.3:2.5")
    assert g_bad == 0 and gcam == {"wc": 450.0, "c1.3": 2.5}

    trans = parse_gkg_translation_info("srclc:fra;eng:Moses 2.1")
    assert trans["srclc"] == "fra"
    assert trans["eng"] == "Moses 2.1"


def test_gkg_date_and_numeric_validation_and_outlier_retention() -> None:
    ts, err = parse_gkg_date("20260408120000")
    assert err is None and ts is not None and ts.year == 2026

    bad_ts, bad_err = parse_gkg_date("20269999999999")
    assert bad_ts is None and bad_err is not None

    tone_ok, tone_issues = parse_gkg_v2tone("-25.0,2.0,27.0,29.0,10.0,1.0,500")
    assert tone_issues == []
    assert tone_ok["v2tone_tone"] == -25.0

    _, out_of_range_issues = parse_gkg_v2tone("150.0,-5.0,10.0,-2.0,10.0,1.0,-10")
    assert len(out_of_range_issues) >= 4


def test_gkg_validation_outliers_missing_optional_and_duplicates(tmp_path: Path) -> None:
    # 6 normal-length rows + 1 extreme word_count & tone outlier + 1 duplicate GKGRECORDID + 1 missing optional fields
    rows = [
        _make_gkg_row(GKGRECORDID="20260408120000-1", V2Tone="1.0,2.0,1.0,3.0,5.0,1.0,400"),
        _make_gkg_row(GKGRECORDID="20260408120000-2", V2Tone="0.5,1.5,1.0,2.5,5.0,1.0,420"),
        _make_gkg_row(GKGRECORDID="20260408120000-3", V2Tone="-1.0,1.0,2.0,3.0,5.0,1.0,410"),
        _make_gkg_row(GKGRECORDID="20260408120000-4", V2Tone="2.0,3.0,1.0,4.0,5.0,1.0,430"),
        _make_gkg_row(GKGRECORDID="20260408120000-5", V2Tone="0.0,1.0,1.0,2.0,5.0,1.0,405"),
        # Unusual but valid extreme tone & high word count -> must be RETAINED & FLAGGED
        _make_gkg_row(GKGRECORDID="20260408120000-6", V2Tone="-35.0,1.0,36.0,37.0,5.0,1.0,9500"),
        # Duplicate GKGRECORDID -> rejected as duplicate
        _make_gkg_row(GKGRECORDID="20260408120000-1", V2Tone="1.0,2.0,1.0,3.0,5.0,1.0,400"),
        # Missing optional fields (empty V2Tone, Persons, Themes, GCAM, Extras) + invalid V2.1DATE -> retained with warning
        _make_gkg_row(
            GKGRECORDID="20260408120000-7",
            V2Tone="",
            Persons="",
            V2Persons="",
            Themes="",
            V2Themes="",
            GCAM="",
            Extras="",
            **{"V2.1DATE": "bad_date"},
        ),
    ]
    gkg_path = tmp_path / "sample.gkg.tsv"
    gkg_path.write_text("\n".join(rows), encoding="utf-8")

    loaded = load_dataset(gkg_path)
    schema = detect_schema(loaded.df.columns, dataset_format="gkg_2_1")
    report = validate_dataset(
        loaded.df,
        schema,
        gkg_config=GKGValidationConfig(reject_invalid_dates=False),
    )

    assert report.schema_type == "gkg_2_1"
    assert report.total_records == 8
    assert report.valid_records == 7
    assert report.duplicate_records == 1
    assert report.invalid_records == 0
    assert report.outlier_records_count >= 1
    assert "v2tone_word_count" in report.distribution_stats

    # Outlier row must remain unmodified
    outlier_row = report.valid_df[report.valid_df["GKGRECORDID"] == "20260408120000-6"].iloc[0]
    assert outlier_row["V2Tone"] == "-35.0,1.0,36.0,37.0,5.0,1.0,9500"
    assert "Unusual" in outlier_row["outlier_flags"]


def test_gkg_etl_preserves_raw_writes_parquet_and_keeps_original_id(tmp_path: Path) -> None:
    row1 = _make_gkg_row(GKGRECORDID="20260408120000-T1", SourceCommonName="lemonde.fr")
    row2 = _make_gkg_row(GKGRECORDID="20260408120000-T2", SourceCommonName="lemonde.fr")
    zip_path = tmp_path / "20260408120000.gkg.csv.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("20260408120000.gkg.csv", f"{row1}\n{row2}\n")

    out_dir = tmp_path / "data"
    result = run_etl(zip_path, output_directory=out_dir)

    assert result.status == "success"
    assert result.schema_type == "gkg_2_1"
    assert result.processed_count == 2
    assert result.duplicate_count == 0  # Same SourceCommonName, distinct GKGRECORDIDs -> NOT merged
    assert result.transformation_stats["ids_generated"] == 0
    assert result.raw_backup_path is not None and result.raw_backup_path.exists()
    assert result.raw_backup_path.suffix == ".zip"
    assert result.output_path is not None and result.output_path.exists()

    pq_df = pd.read_parquet(result.output_path)
    assert len(pq_df) == 2
    assert list(pq_df["GKGRECORDID"]) == ["20260408120000-T1", "20260408120000-T2"]
    assert "title" not in pq_df.columns
    assert "content" not in pq_df.columns
    assert pd.api.types.is_datetime64_any_dtype(pq_df["gkg_date"])
    assert pq_df["gkg_date"].dt.tz is None
    assert pd.api.types.is_datetime64_any_dtype(pq_df["etl_processed_at_utc"])
    assert pq_df["etl_processed_at_utc"].dt.tz is not None
    assert pq_df.loc[0, "v2tone_tone"] == pytest.approx(1.5)
    assert json.loads(pq_df.loc[0, "parsed_V2Themes"])[0]["theme"] == "PROTEST"


def test_gkg_loader_with_header_row(tmp_path: Path) -> None:
    headered = tmp_path / "headered.gkg.tsv"
    header = "\t".join(GKG_21_COLUMNS)
    row = _make_gkg_row(GKGRECORDID="20260408120000-99")
    headered.write_text(f"{header}\n{row}\n", encoding="utf-8")

    res = load_dataset(headered)
    assert res.file_format == "gkg_2_1"
    assert res.raw_record_count == 1
    assert res.df.loc[0, "GKGRECORDID"] == "20260408120000-99"


def test_gkg_paired_fields_and_multivalue_delimiters_codebook_accuracy() -> None:
    # Locations (7 #-fields, no ADM2, no offset) vs V2Locations (9 #-fields, ADM2 + offset)
    v1_locs, v1_bad, v1_issues = parse_gkg_locations(
        "1#France#FR#FR00#48.8566#2.3522#-1456928", v2=False
    )
    assert v1_bad == 0 and v1_issues == []
    assert v1_locs[0]["adm2_code"] is None
    assert v1_locs[0]["offset"] is None
    assert v1_locs[0]["feature_id"] == "-1456928"

    # Passing V1 7-field location to V2Locations parser must NOT fall back silently to V1
    v2_from_v1, v2_from_v1_bad, _ = parse_gkg_locations(
        "1#France#FR#FR00#48.8566#2.3522#-1456928", v2=True
    )
    assert v2_from_v1 == [] and v2_from_v1_bad == 1

    # Counts (10 #-fields) vs V2Counts (11 #-fields, NO ADM2)
    v1_cnt, v1_cnt_bad = parse_gkg_counts(
        "KILL#12#civilians#4#Paris, France#FR#FR00#48.8566#2.3522#-1456928", v2=False
    )
    assert v1_cnt_bad == 0
    assert v1_cnt[0]["offset"] is None
    assert v1_cnt[0]["location_feature_id"] == "-1456928"

    # Passing 10-field V1 Counts to V2Counts must NOT treat FeatureID (-1456928) as offset
    v2_from_v1_cnt, v2_from_v1_cnt_bad = parse_gkg_counts(
        "KILL#12#civilians#4#Paris, France#FR#FR00#48.8566#2.3522#-1456928", v2=True
    )
    assert v2_from_v1_cnt == [] and v2_from_v1_cnt_bad == 1

    # Bogus 12-field V2Counts with extra ADM2 field must be flagged as malformed
    _, bogus_adm2_cnt_bad = parse_gkg_counts(
        "PROTEST#150#demonstrators#1#France#FR#FR00##48.8566#2.3522#-1456928#120", v2=True
    )
    assert bogus_adm2_cnt_bad == 1

    # V2Themes, V2Persons, V2Organizations preserve commas in names and offsets
    orgs, o_bad = parse_gkg_name_offset_list(
        "Acme, Inc.,42;United Nations, Security Council,190", key_name="organization"
    )
    assert o_bad == 0
    assert orgs == [
        {"organization": "Acme, Inc.", "offset": 42},
        {"organization": "United Nations, Security Council", "offset": 190},
    ]

    # Quotations: empty verb allowed, pipe inside quote preserved, negative offset flagged
    quotes, q_bad = parse_gkg_quotations("100|20||A | B quote.#-5|10|said|bad")
    assert q_bad == 1
    assert quotes[0] == {"offset": 100, "length": 20, "verb": None, "quote": "A | B quote."}

    # Amounts: commas in object preserved, invalid offset flagged
    amounts, a_bad = parse_gkg_amounts("1200.5,million, US dollars,55;bad_amt,dogs,10")
    assert a_bad == 1
    assert amounts[0] == {"amount": 1200.5, "object": "million, US dollars", "offset": 55}

    # Dates: supports both # and , delimiters and resolutions 1..4
    dates, d_bad = parse_gkg_dates("1,0,0,2026,12;4#12#25#0#48;3#0#10#2026#90")
    assert d_bad == 1  # res=3 with month=0 is malformed
    assert dates[0] == {"resolution": 1, "month": 0, "day": 0, "year": 2026, "offset": 12}
    assert dates[1] == {"resolution": 4, "month": 12, "day": 25, "year": 0, "offset": 48}

    # TranslationInfo preserves full multi-word engine strings after ':'
    trans = parse_gkg_translation_info(
        "srclc:fra; eng:Moses 2.1.1 / MosesCore Europarl fr-en / GT-FRA 1.0"
    )
    assert trans == {
        "srclc": "fra",
        "eng": "Moses 2.1.1 / MosesCore Europarl fr-en / GT-FRA 1.0",
    }


def test_gkg_date_zero_special_collections_and_timezone_separation(tmp_path: Path) -> None:
    # V2.1DATE = 0 is valid for special collections and must not fabricate a date or label as UTC
    ts_zero, err_zero = parse_gkg_date("0")
    assert ts_zero is None and err_zero is None

    ts_zero_num, err_zero_num = parse_gkg_date(0)
    assert ts_zero_num is None and err_zero_num is None

    # 14 zeros is NOT valid special-collection 0
    ts_zeros14, err_zeros14 = parse_gkg_date("00000000000000")
    assert ts_zeros14 is None and err_zeros14 is not None

    # Valid YYYYMMDDHHMMSS returns timezone-naive timestamp (not labeled UTC)
    ts_ok, err_ok = parse_gkg_date("20260408120000")
    assert err_ok is None and ts_ok is not None and ts_ok.tzinfo is None

    # Auto-detection of headerless .csv GKG file starting with V2.1DATE=0
    row_zero = _make_gkg_row(
        GKGRECORDID="20260408120000-1",
        SourceCollectionIdentifier="5",
        DocumentIdentifier="10.2307/1234567",
        **{"V2.1DATE": "0"},
    )
    gkg_csv = tmp_path / "special_collection.csv"
    gkg_csv.write_text(row_zero + "\n", encoding="utf-8")

    res = run_etl(gkg_csv, output_directory=tmp_path / "out")
    assert res.status == "success"
    assert res.detected_format == "gkg_2_1"
    assert res.invalid_count == 0
    assert res.processed_df is not None
    assert res.processed_df.loc[0, "V2.1DATE"] == "0"
    assert pd.isna(res.processed_df.loc[0, "gkg_date"])
    assert res.processed_df.loc[0, "etl_processed_at_utc"].tzinfo is not None


def test_gkg_v2tone_bounds_configurable_threshold_and_small_sample_iqr() -> None:
    # Polarity > 100 or 6-component V2Tone or non-integer word count are flagged
    _, issues_pol = parse_gkg_v2tone("10.0,60.0,50.0,110.0,5.0,1.0,100")
    assert any("polarity" in msg.lower() for msg in issues_pol)

    _, issues_len = parse_gkg_v2tone("1.0,2.0,1.0,3.0,5.0,1.0")
    assert any("7 comma-separated" in msg for msg in issues_len)

    _, issues_frac_wc = parse_gkg_v2tone("1.0,2.0,1.0,3.0,5.0,1.0,100.5")
    assert any("integer" in msg.lower() for msg in issues_frac_wc)

    # Small sample (n=5 < min_samples_for_iqr=10) must NOT produce misleading IQR word-count flags
    small_df = pd.DataFrame(
        {
            "v2tone_tone": [-25.0, 0.5, 1.0, -0.5, 0.0],
            "v2tone_word_count": [100, 102, 104, 106, 9500],
        }
    )
    flags_default, stats_default = detect_gkg_outliers(small_df)
    assert stats_default["v2tone_word_count"]["iqr_applied"] == 0.0
    assert 4 not in flags_default  # 9500 not flagged by IQR on n=5
    assert 0 in flags_default  # -25.0 flagged by configurable |tone| > 20 threshold
    assert "configurable" in flags_default[0][0].lower()

    # Raising tone_unusual_abs_threshold suppresses warning for -25.0 (still valid data)
    flags_relaxed, _ = detect_gkg_outliers(
        small_df, config=GKGValidationConfig(tone_unusual_abs_threshold=40.0)
    )
    assert 0 not in flags_relaxed

    # With sufficient sample (n=10 >= 10), IQR flags extreme word count while keeping values untouched
    large_df = pd.DataFrame(
        {
            "v2tone_tone": [0.5] * 10,
            "v2tone_word_count": [100, 110, 105, 115, 120, 108, 112, 118, 125, 9500],
        }
    )
    flags_large, stats_large = detect_gkg_outliers(large_df)
    assert stats_large["v2tone_word_count"]["iqr_applied"] == 1.0
    assert 9 in flags_large and "IQR" in flags_large[9][0]


def test_gkg_empty_geo_nonweb_document_identifiers_and_no_entity_merging(tmp_path: Path) -> None:
    # Direct DocumentIdentifier validation checks
    assert validate_document_identifier("https://reuters.com/a", "1")[:3] == (True, True, "url")
    assert validate_document_identifier("not-a-url", "1")[0] is False
    assert validate_document_identifier("BBC Monitoring; Print Edition 2026-04-08", "2")[:3] == (
        True,
        None,
        "citation",
    )
    assert validate_document_identifier("10.1038/nature12373", "3")[:3] == (True, None, "doi")
    assert validate_document_identifier("doi:10.2307/1234567", "5")[:3] == (True, None, "doi")
    assert validate_document_identifier("AD123456", "4")[:3] == (True, None, "collection_id")

    # Two distinct records with empty Locations & V2Locations, non-web identifiers,
    # and identical themes/sources/persons/organizations must NOT be merged.
    row_cit = _make_gkg_row(
        GKGRECORDID="20260408120000-101",
        SourceCollectionIdentifier="2",
        SourceCommonName="bbcmonitoring",
        DocumentIdentifier="BBC Monitoring Broadcast Transcript Ref #8891",
        Locations="",
        V2Locations="",
    )
    row_doi = _make_gkg_row(
        GKGRECORDID="20260408120000-102",
        SourceCollectionIdentifier="5",
        SourceCommonName="bbcmonitoring",
        DocumentIdentifier="10.2307/9876543",
        Locations="",
        V2Locations="",
    )
    gkg_path = tmp_path / "nonweb_emptygeo.gkg.tsv"
    gkg_path.write_text(f"{row_cit}\n{row_doi}\n", encoding="utf-8")

    result = run_etl(gkg_path, output_directory=tmp_path / "data_nonweb")
    assert result.status == "success"
    assert result.valid_count == 2
    assert result.invalid_count == 0
    assert result.duplicate_count == 0
    assert result.processed_count == 2

    pq_df = pd.read_parquet(result.output_path)
    assert list(pq_df["GKGRECORDID"]) == ["20260408120000-101", "20260408120000-102"]
    assert pd.api.types.is_string_dtype(pq_df["GKGRECORDID"])
    assert list(pq_df["document_identifier_valid"]) == [True, True]
    assert list(pq_df["document_identifier_type"]) == ["citation", "doi"]
    assert list(pq_df["parsed_Locations"]) == ["[]", "[]"]
    assert list(pq_df["parsed_V2Locations"]) == ["[]", "[]"]
