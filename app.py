"""InsightGraph — Single-Page News Data Analytics Platform."""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.express as px
import streamlit as st

from modules.analysis import (
    filter_records_by_entity,
    filter_records_by_source,
    filter_records_by_theme,
    list_processed_datasets,
    load_processed_parquet,
    run_full_analysis,
)
from modules.etl import (
    BatchIngestionResult,
    ETLResult,
    ingest_gkg_batch,
    ingest_gkg_batches,
    run_etl,
)
from modules.gkg import GKG_21_COLUMNS
from modules.loader import DataIngestionError, load_dataset
from modules.schema import STANDARD_SCHEMA_FIELDS, detect_schema
from modules.storage import (
    compute_file_md5,
    ensure_storage_dirs,
    list_processed_batches,
    load_combined_batches,
)
from modules.validation import validate_dataset

DATA_OUTPUT_DIR = Path(os.environ.get("INSIGHTGRAPH_DATA_DIR", "data"))
DEFAULT_PREVIEW_ROWS = 20

FORMAT_MODE_OPTIONS = {
    "Auto-detect": None,
    "GDELT GKG 2.1 (Tab-Separated)": "gkg_2_1",
    "Generic News (CSV / JSON / JSONL)": "generic",
}

_PLOTLY_THEME = dict(
    template="plotly_dark",
    color_discrete_sequence=["#3B82F6"],
)

_PLOTLY_DARK_LAYOUT = dict(
    margin=dict(l=16, r=16, t=44, b=24),
    paper_bgcolor="rgba(15, 23, 42, 0.55)",
    plot_bgcolor="rgba(15, 23, 42, 0.35)",
)


def _get_data_output_dir() -> Path:
    """Resolve the active data root directory, honoring runtime environment overrides."""
    return Path(os.environ.get("INSIGHTGRAPH_DATA_DIR", str(DATA_OUTPUT_DIR)))


def _inject_page_styles() -> None:
    """Apply clean, full-width visual styling and hide any sidebar chrome."""
    st.markdown(
        """
        <style>
            [data-testid="stSidebar"],
            [data-testid="collapsedControl"] {
                display: none !important;
            }
            .block-container {
                padding-top: 1.5rem;
                padding-bottom: 3rem;
                max-width: 1400px;
            }
            .ig-hero {
                background: linear-gradient(135deg, #0F172A 0%, #1E293B 100%);
                color: #F8FAFC;
                padding: 1.5rem 1.75rem;
                border-radius: 12px;
                margin-bottom: 1.25rem;
                border: 1px solid rgba(148, 163, 184, 0.25);
            }
            .ig-hero h1 {
                margin: 0 0 0.35rem 0;
                font-size: 1.85rem;
                font-weight: 700;
                letter-spacing: -0.02em;
                color: #FFFFFF;
            }
            .ig-hero p {
                margin: 0;
                font-size: 0.98rem;
                color: #CBD5E1;
            }
            .ig-flow-strip {
                display: flex;
                flex-wrap: wrap;
                gap: 0.5rem;
                margin-top: 0.9rem;
            }
            .ig-flow-step {
                background: rgba(255, 255, 255, 0.08);
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 999px;
                padding: 0.25rem 0.75rem;
                font-size: 0.82rem;
                color: #E2E8F0;
                font-weight: 500;
            }
            div[data-testid="stMetric"] {
                background-color: #161E2E !important;
                border: 1px solid rgba(148, 163, 184, 0.25) !important;
                border-radius: 10px !important;
                padding: 0.85rem 1rem !important;
                box-shadow: 0 1px 3px rgba(0, 0, 0, 0.24);
                min-height: 5.25rem;
                box-sizing: border-box;
            }
            div[data-testid="stMetricLabel"],
            div[data-testid="stMetricLabel"] * {
                color: #CBD5E1 !important;
                font-size: 0.85rem !important;
                font-weight: 500 !important;
                opacity: 1 !important;
            }
            div[data-testid="stMetricValue"],
            div[data-testid="stMetricValue"] * {
                color: #F8FAFC !important;
                font-weight: 700 !important;
                overflow-wrap: anywhere;
                opacity: 1 !important;
            }
            div[data-testid="stMetricDelta"],
            div[data-testid="stMetricDelta"] * {
                color: #94A3B8 !important;
            }
            @media (max-width: 900px) {
                div[data-testid="stHorizontalBlock"] {
                    flex-wrap: wrap !important;
                    gap: 0.75rem !important;
                }
                div[data-testid="stHorizontalBlock"] > div[data-testid="column"],
                div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {
                    flex: 1 1 200px !important;
                    min-width: 180px !important;
                }
            }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _infer_upload_format_label(filename: str, dataset_format: str | None) -> str:
    """Return a readable format label for selected uploaded files without mutating payloads."""
    if dataset_format == "gkg_2_1":
        return "GDELT GKG 2.1 (Forced)"
    if dataset_format == "generic":
        return "Generic News (Forced)"

    lower_name = filename.lower()
    ext = Path(lower_name).suffix
    if ext in {".gkg", ".tsv"} or ".gkg." in lower_name:
        return "GDELT GKG 2.1"
    if ext == ".zip":
        return "ZIP Archive (Auto-detect)"
    if ext == ".gz":
        return "Gzip Archive (Auto-detect)"
    if ext == ".csv":
        return "CSV (Auto-detect)"
    if ext == ".json":
        return "JSON"
    if ext == ".jsonl":
        return "JSONL"
    if ext == ".txt":
        return "Text"
    return ext.lstrip(".").upper() or "Unknown"


def _save_uploaded_raw_file(raw_dir: Path, filename: str, raw_bytes: bytes) -> Path:
    """Persist an uploaded file safely under raw_dir without overwriting different existing files."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    dest = raw_dir / safe_name
    payload_md5 = hashlib.md5(raw_bytes).hexdigest()

    if dest.exists():
        if compute_file_md5(dest).lower() == payload_md5.lower():
            return dest
        # Preserve original existing file if a different file happens to share its name
        stem = dest.stem
        suffix = "".join(dest.suffixes)
        if suffix and dest.name.endswith(suffix):
            stem = dest.name[: -len(suffix)]
        dest = raw_dir / f"{stem}_{payload_md5[:6]}{suffix}"

    tmp_path = raw_dir / f".{safe_name}.{payload_md5[:6]}.tmp"
    tmp_path.write_bytes(raw_bytes)
    os.replace(tmp_path, dest)
    return dest


def _render_file_output_downloads(
    *,
    parquet_path: Path | None,
    txt_report_path: Path | None,
    json_report_path: Path | None,
    rejected_path: Path | None,
    key_prefix: str,
) -> None:
    """Render working download buttons for generated ETL artifacts that exist on disk."""
    buttons: list[tuple[str, bytes, str, str, str]] = []
    if parquet_path and parquet_path.exists():
        buttons.append(
            (
                "Download Processed Parquet",
                parquet_path.read_bytes(),
                parquet_path.name,
                "application/octet-stream",
                f"{key_prefix}_parquet",
            )
        )
    if txt_report_path and txt_report_path.exists():
        buttons.append(
            (
                "Download ETL Report (.txt)",
                txt_report_path.read_bytes(),
                txt_report_path.name,
                "text/plain",
                f"{key_prefix}_report_txt",
            )
        )
    if json_report_path and json_report_path.exists():
        buttons.append(
            (
                "Download ETL Report (.json)",
                json_report_path.read_bytes(),
                json_report_path.name,
                "application/json",
                f"{key_prefix}_report_json",
            )
        )
    if rejected_path and rejected_path.exists():
        buttons.append(
            (
                "Download Rejected Records (.csv)",
                rejected_path.read_bytes(),
                rejected_path.name,
                "text/csv",
                f"{key_prefix}_rejected_csv",
            )
        )

    if not buttons:
        st.caption("No output files are available for download for this item.")
        return

    cols = st.columns(len(buttons))
    for col, (label, data, file_name, mime, key) in zip(cols, buttons):
        col.download_button(
            label=label,
            data=data,
            file_name=file_name,
            mime=mime,
            key=key,
        )


def _is_gkg_upload(filename: str, raw_bytes: bytes, dataset_format: str | None) -> tuple[bool, str | None]:
    """Detect whether an uploaded payload is GKG 2.1 or generic, returning (is_gkg, error)."""
    try:
        load_res = load_dataset(
            io.BytesIO(raw_bytes),
            filename=filename,
            dataset_format=dataset_format,
        )
        schema_hint = load_res.metadata.get("schema_hint")
        effective_format = dataset_format or ("gkg_2_1" if schema_hint == "gkg_2_1" else None)
        schema_res = detect_schema(load_res.df.columns, dataset_format=effective_format)
        return schema_res.schema_type == "gkg_2_1", None
    except DataIngestionError as exc:
        return False, str(exc)


def _render_upload_section(data_dir: Path) -> None:
    """Render Section 1: Upload Datasets with auto-detection, optional override, and ETL trigger."""
    st.markdown("## 1. Upload Datasets")
    st.caption(
        "Upload single or multiple GDELT GKG 2.1 archives (`.zip`, `.gz`, `.tsv`, `.gkg`) "
        "or generic news datasets (`.csv`, `.json`, `.jsonl`). All rows are validated and saved locally to Parquet."
    )

    uploaded_files = st.file_uploader(
        "Upload one or more GDELT GKG 2.1 files (.zip, .gz, .tsv, .gkg) or generic datasets (.csv, .json, .jsonl)",
        type=["csv", "tsv", "gkg", "txt", "json", "jsonl", "zip", "gz"],
        accept_multiple_files=True,
    )

    with st.expander("Advanced Upload Options (Format Detection)", expanded=False):
        selected_mode = st.selectbox(
            "Dataset Format Mode",
            options=list(FORMAT_MODE_OPTIONS.keys()),
            index=0,
            help=(
                "Auto-detect works for standard GKG 2.1 (.zip/.gz/.tsv/.gkg) and CSV/JSON/JSONL files. "
                "Override only for plain .txt GKG files or forced generic schema handling."
            ),
        )
    dataset_format = FORMAT_MODE_OPTIONS[selected_mode]

    if not uploaded_files:
        st.info(
            "Drag and drop files above to inspect format & schema details, run validation/deduplication, "
            "and explore the interactive analytics dashboard below."
        )
        return

    file_entries = [(uf.name, uf.getvalue()) for uf in uploaded_files]
    selection_signature = tuple((name, len(data), hashlib.md5(data).hexdigest()[:8]) for name, data in file_entries)
    signature_key = (selection_signature, dataset_format)
    if st.session_state.get("last_upload_signature") != signature_key:
        st.session_state["last_upload_signature"] = signature_key
        st.session_state.pop("upload_processing_outcome", None)

    st.caption(f"Selected **{len(file_entries)}** file(s) ready for inspection and processing.")
    selected_table = pd.DataFrame(
        [
            {
                "Filename": name,
                "Detected Format": _infer_upload_format_label(name, dataset_format),
                "Size (KB)": round(len(data) / 1024.0, 2),
                "Extension": "".join(Path(name).suffixes) or "(none)",
            }
            for name, data in file_entries
        ]
    )
    st.dataframe(selected_table, use_container_width=True, hide_index=True)

    single_load_result = None
    single_schema_result = None
    if len(file_entries) == 1:
        single_name, single_bytes = file_entries[0]
        try:
            single_load_result = load_dataset(
                io.BytesIO(single_bytes),
                filename=single_name,
                dataset_format=dataset_format,
            )
        except DataIngestionError as exc:
            st.error(f"Failed to load '{single_name}': {exc}")
            return

        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Detected Format", single_load_result.file_format.upper())
        col2.metric("Encoding", single_load_result.encoding)
        col3.metric("Raw Records", f"{single_load_result.raw_record_count:,}")
        col4.metric("Malformed at Load", f"{len(single_load_result.malformed_records):,}")

        compression = single_load_result.metadata.get("compression")
        if compression:
            st.caption(
                f"Decompressed `{compression}` archive → inner file `{single_load_result.metadata.get('inner_filename')}`"
            )

        if single_load_result.warnings:
            for warning in single_load_result.warnings:
                st.warning(warning)

        with st.expander(f"Preview Raw Dataset (First {DEFAULT_PREVIEW_ROWS} Rows)", expanded=False):
            if single_load_result.df.empty:
                st.warning("The dataset contains 0 rows.")
            else:
                st.dataframe(single_load_result.df.head(DEFAULT_PREVIEW_ROWS), use_container_width=True)

        schema_hint = single_load_result.metadata.get("schema_hint")
        effective_format = dataset_format or ("gkg_2_1" if schema_hint == "gkg_2_1" else None)
        single_schema_result = detect_schema(single_load_result.df.columns, dataset_format=effective_format)

        with st.expander(f"Detected Schema ({single_schema_result.schema_type}) & Validation Preview", expanded=False):
            expected_fields = (
                GKG_21_COLUMNS if single_schema_result.schema_type == "gkg_2_1" else STANDARD_SCHEMA_FIELDS
            )
            schema_rows = [
                {
                    "Target Field": field_name,
                    "Source Column": single_schema_result.reverse_mapping.get(field_name, "— (missing)"),
                    "Status": "Mapped" if field_name in single_schema_result.reverse_mapping else "Missing",
                }
                for field_name in expected_fields
            ]
            st.dataframe(pd.DataFrame(schema_rows), use_container_width=True, hide_index=True)

            if single_schema_result.unmapped_columns:
                st.caption(
                    f"Preserved extra columns: {', '.join(single_schema_result.unmapped_columns)}"
                )
            if single_schema_result.ambiguous_mappings:
                st.warning(f"Ambiguous column mappings detected: {single_schema_result.ambiguous_mappings}")
            if single_schema_result.errors:
                for err in single_schema_result.errors:
                    st.error(err)

            validation_report = validate_dataset(single_load_result.df, single_schema_result)
            v1, v2, v3, v4, v5 = st.columns(5)
            v1.metric("Total Records", f"{validation_report.total_records:,}")
            v2.metric("Valid Records", f"{validation_report.valid_records:,}")
            v3.metric("Invalid Records", f"{validation_report.invalid_records:,}")
            v4.metric("Duplicate Records", f"{validation_report.duplicate_records:,}")
            v5.metric("Outliers (Retained)", f"{validation_report.outlier_records_count:,}")
            st.code(validation_report.format_report(), language="text")

            if not validation_report.rejected_df.empty:
                st.dataframe(
                    validation_report.rejected_df.head(DEFAULT_PREVIEW_ROWS),
                    use_container_width=True,
                )

    if st.button("Process Uploaded Data", type="primary"):
        dirs = ensure_storage_dirs(data_dir)
        gkg_items: list[tuple[str, Path]] = []
        generic_items: list[tuple[str, bytes]] = []
        load_errors: list[dict[str, Any]] = []

        with st.spinner(f"Validating and processing {len(file_entries)} uploaded file(s)..."):
            for fname, fbytes in file_entries:
                if len(file_entries) == 1 and single_schema_result is not None:
                    is_gkg = single_schema_result.schema_type == "gkg_2_1"
                    detect_err = None
                else:
                    is_gkg, detect_err = _is_gkg_upload(fname, fbytes, dataset_format)

                if detect_err is not None:
                    load_errors.append(
                        {
                            "Filename": fname,
                            "Format": "unknown",
                            "Batch / Run ID": "—",
                            "Status": "failed",
                            "Raw Records": 0,
                            "Processed Records": 0,
                            "Invalid": 0,
                            "Duplicates Removed": 0,
                            "Notes": detect_err,
                        }
                    )
                    continue

                if is_gkg:
                    saved_path = _save_uploaded_raw_file(dirs["raw"], fname, fbytes)
                    gkg_items.append((fname, saved_path))
                else:
                    generic_items.append((fname, fbytes))

            batch_results: list[tuple[str, BatchIngestionResult]] = []
            if gkg_items:
                if len(gkg_items) == 1:
                    fname, saved_path = gkg_items[0]
                    batch_results.append((fname, ingest_gkg_batch(saved_path, output_directory=data_dir)))
                else:
                    name_by_path = {str(p): fname for fname, p in gkg_items}
                    summary = ingest_gkg_batches(
                        [p for _, p in gkg_items],
                        output_directory=data_dir,
                    )
                    for bres in summary.results:
                        orig_name = name_by_path.get(str(bres.source_file), Path(bres.source_file).name)
                        batch_results.append((orig_name, bres))

            generic_results: list[tuple[str, ETLResult]] = []
            for fname, fbytes in generic_items:
                etl_res = run_etl(
                    io.BytesIO(fbytes),
                    output_directory=data_dir,
                    filename=fname,
                    dataset_format=dataset_format,
                    save_raw=True,
                )
                generic_results.append((fname, etl_res))

            st.session_state["upload_processing_outcome"] = {
                "batch_results": batch_results,
                "generic_results": generic_results,
                "load_errors": load_errors,
            }
            # Invalidate analytics cache so the section below refreshes immediately with the new data
            st.session_state.pop("phase2_analysis_key", None)


def _render_processing_results_section() -> None:
    """Render Section 2: Processing Results, ETL metrics, reports, and file downloads."""
    st.markdown("## 2. Processing Results")

    outcome: dict[str, Any] | None = st.session_state.get("upload_processing_outcome")
    if outcome is None:
        st.caption("Process uploaded files above to inspect validation statistics, ETL summaries, and downloadable outputs.")
        return

    batch_results: list[tuple[str, BatchIngestionResult]] = outcome["batch_results"]
    generic_results: list[tuple[str, ETLResult]] = outcome["generic_results"]
    load_errors: list[dict[str, Any]] = outcome["load_errors"]

    rows_summary: list[dict[str, Any]] = []
    processed_files = 0
    skipped_files = 0
    failed_files = len(load_errors)
    records_written = 0
    dups_removed = 0

    for fname, bres in batch_results:
        if bres.status in ("success", "partial_success"):
            processed_files += 1
            records_written += bres.processed_count
        elif bres.status == "skipped_existing":
            skipped_files += 1
        else:
            failed_files += 1
        dups_removed += bres.within_batch_duplicates + bres.cross_batch_duplicates
        note = (
            "Already processed previously (skipped idempotently)."
            if bres.status == "skipped_existing"
            else ("; ".join(bres.errors) if bres.errors else "Processed cleanly.")
        )
        rows_summary.append(
            {
                "Filename": fname,
                "Format": "GKG 2.1",
                "Batch / Run ID": bres.batch_id,
                "Status": bres.status,
                "Raw Records": bres.raw_record_count,
                "Processed Records": bres.processed_count,
                "Invalid": bres.invalid_count,
                "Duplicates Removed": bres.within_batch_duplicates + bres.cross_batch_duplicates,
                "Notes": note,
            }
        )

    for fname, eres in generic_results:
        if eres.status in ("success", "partial_success"):
            processed_files += 1
            records_written += eres.processed_count
        else:
            failed_files += 1
        dups_removed += eres.duplicate_count
        rows_summary.append(
            {
                "Filename": fname,
                "Format": eres.schema_type,
                "Batch / Run ID": eres.run_id,
                "Status": eres.status,
                "Raw Records": eres.loaded_count,
                "Processed Records": eres.processed_count,
                "Invalid": eres.invalid_count,
                "Duplicates Removed": eres.duplicate_count,
                "Notes": "; ".join(eres.errors) if eres.errors else "Processed cleanly.",
            }
        )

    rows_summary.extend(load_errors)

    if failed_files > 0 and processed_files == 0 and skipped_files == 0:
        st.error("Processing failed for all uploaded files.")
    elif failed_files > 0:
        st.warning("Processing completed with one or more errors.")
    elif skipped_files > 0 and processed_files == 0:
        st.info("Uploaded batch(es) were already processed previously; existing Parquet data preserved.")
    else:
        st.success("Uploaded dataset(s) processed and saved to Parquet. Explore the updated insights below.")

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Processed", f"{processed_files:,}")
    m2.metric("Skipped (Existing)", f"{skipped_files:,}")
    m3.metric("Failed", f"{failed_files:,}")
    m4.metric("Unique Records Written", f"{records_written:,}")
    m5.metric("Duplicates Removed", f"{dups_removed:,}")

    st.dataframe(pd.DataFrame(rows_summary), use_container_width=True, hide_index=True)

    # Download & report details (Parquet, TXT/JSON reports, Rejected CSV when present)
    if len(batch_results) == 1 and not generic_results and not load_errors:
        _, bres = batch_results[0]
        if bres.report_path and bres.report_path.exists():
            with st.expander("View Processing Report"):
                st.code(bres.report_path.read_text(encoding="utf-8"), language="text")
        _render_file_output_downloads(
            parquet_path=bres.parquet_path,
            txt_report_path=bres.report_path,
            json_report_path=bres.report_json_path,
            rejected_path=bres.rejected_path,
            key_prefix=f"dl_single_batch_{bres.run_id}",
        )
    elif len(generic_results) == 1 and not batch_results and not load_errors:
        _, eres = generic_results[0]
        with st.expander("View ETL Processing Summary & Paths", expanded=False):
            st.code(eres.format_summary(), language="text")
        if eres.processed_df is not None and not eres.processed_df.empty:
            with st.expander(f"Processed Output Preview (First {DEFAULT_PREVIEW_ROWS} Rows)", expanded=False):
                st.dataframe(eres.processed_df.head(DEFAULT_PREVIEW_ROWS), use_container_width=True)
        _render_file_output_downloads(
            parquet_path=eres.output_path,
            txt_report_path=eres.report_path,
            json_report_path=eres.report_json_path,
            rejected_path=eres.rejected_path,
            key_prefix=f"dl_single_generic_{eres.run_id}",
        )
    else:
        st.markdown("#### Generated Output Downloads")
        for idx, (fname, bres) in enumerate(batch_results):
            st.markdown(f"**{fname}** (`{bres.batch_id}` — `{bres.status}`)")
            if bres.report_path and bres.report_path.exists():
                with st.expander(f"View Report — {fname}"):
                    st.code(bres.report_path.read_text(encoding="utf-8"), language="text")
            _render_file_output_downloads(
                parquet_path=bres.parquet_path,
                txt_report_path=bres.report_path,
                json_report_path=bres.report_json_path,
                rejected_path=bres.rejected_path,
                key_prefix=f"dl_multi_batch_{idx}_{bres.run_id}",
            )
        for idx, (fname, eres) in enumerate(generic_results):
            st.markdown(f"**{fname}** (`{eres.run_id}` — `{eres.status}`)")
            with st.expander(f"View Report — {fname}"):
                st.code(eres.format_summary(), language="text")
            _render_file_output_downloads(
                parquet_path=eres.output_path,
                txt_report_path=eres.report_path,
                json_report_path=eres.report_json_path,
                rejected_path=eres.rejected_path,
                key_prefix=f"dl_multi_generic_{idx}_{eres.run_id}",
            )


def _get_processed_data_fingerprint(parquet_files: list[Path]) -> tuple[tuple[str, int, int], ...]:
    """Snapshot file sizes and mtimes so analytics refreshes automatically when new Parquets arrive."""
    entries: list[tuple[str, int, int]] = []
    for p in parquet_files:
        try:
            stat = p.stat()
            entries.append((str(p), stat.st_size, stat.st_mtime_ns))
        except OSError:
            continue
    return tuple(entries)


def _render_analytics_section(data_dir: Path) -> None:
    """Render Section 3: Integrated Analytics Dashboard reading processed Parquet files."""
    st.markdown("## 3. Analytics Dashboard")
    st.caption(
        "Reads processed Parquet datasets directly from local storage without re-running ETL."
    )

    batches_table = list_processed_batches(data_dir, include_standalone=True)
    batch_only_files = sorted((data_dir / "processed" / "batches").glob("*.parquet"))
    standalone_files = list_processed_datasets(data_dir / "processed")
    all_parquet_files = batch_only_files + [
        p for p in standalone_files if p not in batch_only_files
    ]

    if not all_parquet_files and batches_table.empty:
        st.info(
            "No processed datasets found yet. Upload and process a dataset in Section 1 above to view analytics."
        )
        return

    scope_options = (
        ["Combined Historical Dataset", "Single Dataset"]
        if not batches_table.empty
        else ["Single Dataset"]
    )

    dataset_scope = st.radio(
        "Dataset Scope",
        options=scope_options,
        horizontal=True,
        key="analytics_dataset_scope",
    )

    ctrl_col1, ctrl_col2, ctrl_col3 = st.columns([3, 1, 1])
    top_n = ctrl_col2.slider("Top N items", min_value=5, max_value=30, value=15)
    freq_label = ctrl_col3.selectbox(
        "Time Granularity",
        options=["Daily (D)", "Weekly (W)", "Monthly (M)"],
        index=0,
    )
    freq_code = freq_label.split("(")[-1].rstrip(")")

    selected_path: Path | None = None
    include_standalone_in_combined = True
    batch_start_filter: str = ""
    batch_end_filter: str = ""
    pub_start_filter: str = ""
    pub_end_filter: str = ""
    data_fingerprint = _get_processed_data_fingerprint(all_parquet_files)

    if dataset_scope == "Single Dataset":
        file_options = {p.name: p for p in all_parquet_files}
        selected_name = ctrl_col1.selectbox(
            "Select Processed Dataset",
            options=list(file_options.keys()),
        )
        selected_path = file_options[selected_name]
        run_key = ("single", str(selected_path), top_n, freq_code, data_fingerprint)
    else:
        ctrl_col1.caption("Combines all uploaded and processed datasets with cross-batch deduplication.")
        with st.expander("Optional Time Range Filters", expanded=False):
            f_col1, f_col2, f_col3, f_col4 = st.columns(4)
            batch_start_filter = f_col1.text_input("Batch Start (UTC, optional)", value="")
            batch_end_filter = f_col2.text_input("Batch End (UTC, optional)", value="")
            pub_start_filter = f_col3.text_input(
                "V2.1DATE Start (optional)",
                value="",
                help="Inclusive filter on GDELT Document/Update Timestamp (V2.1DATE, stored naive; aware inputs normalize to UTC).",
            )
            pub_end_filter = f_col4.text_input(
                "V2.1DATE End (optional)",
                value="",
                help="Inclusive filter on GDELT Document/Update Timestamp (V2.1DATE, stored naive; aware inputs normalize to UTC).",
            )
            include_standalone_in_combined = st.checkbox(
                "Include standalone processed files alongside batch uploads",
                value=True,
                key="analytics_include_standalone",
            )
        run_key = (
            "combined",
            include_standalone_in_combined,
            batch_start_filter.strip(),
            batch_end_filter.strip(),
            pub_start_filter.strip(),
            pub_end_filter.strip(),
            top_n,
            freq_code,
            data_fingerprint,
        )

    manual_trigger = st.button("Generate Analytical Summary", type="primary")
    needs_compute = (
        manual_trigger
        or st.session_state.get("phase2_analysis") is None
        or st.session_state.get("phase2_df") is None
        or st.session_state.get("phase2_analysis_key") != run_key
    )

    if needs_compute:
        with st.spinner("Computing exploratory analytics..."):
            combine_info: dict[str, Any] | None = None
            if dataset_scope == "Single Dataset" and selected_path is not None:
                df_processed = load_processed_parquet(selected_path)
            else:
                df_processed, combine_info = load_combined_batches(
                    data_dir,
                    include_standalone=include_standalone_in_combined,
                    batch_start=batch_start_filter or None,
                    batch_end=batch_end_filter or None,
                    pub_start=pub_start_filter or None,
                    pub_end=pub_end_filter or None,
                    deduplicate=True,
                )
            analysis = run_full_analysis(df_processed, top_n=top_n, freq=freq_code)
            st.session_state["phase2_analysis_key"] = run_key
            st.session_state["phase2_df"] = df_processed
            st.session_state["phase2_combine_info"] = combine_info
            st.session_state["phase2_analysis"] = analysis

    analysis: dict[str, Any] = st.session_state["phase2_analysis"]
    df_loaded: pd.DataFrame = st.session_state["phase2_df"]
    combine_info: dict[str, Any] | None = st.session_state.get("phase2_combine_info")

    if combine_info is not None:
        st.caption(
            f"Combined {combine_info['batches_loaded']} batch(es) | "
            f"Raw combined rows: {combine_info['raw_combined_rows']:,} | "
            f"Cross-batch duplicates removed: {combine_info['cross_batch_duplicates_removed']:,} | "
            f"Unique records analyzed: {combine_info['final_rows']:,}"
        )

    # 1. Dataset Overview (no tone or geographic statistics)
    overview = analysis["overview"]
    st.markdown("### 1. Dataset Overview")
    m1, m2, m3, m4, m5, m6 = st.columns(6)
    m1.metric("Total Unique Records", f"{overview['total_records']:,}")
    m2.metric("Processed Batches", f"{overview['total_batches']:,}")
    m3.metric("Unique Publishers", f"{overview['total_unique_sources']:,}")
    m4.metric("Unique Themes", f"{overview['total_unique_themes']:,}")
    m5.metric("Unique People", f"{overview['total_unique_people']:,}")
    m6.metric("Unique Organizations", f"{overview['total_unique_organizations']:,}")

    earliest_pub = overview["earliest_publication_date"]
    latest_pub = overview["latest_publication_date"]
    earliest_batch = overview["earliest_batch_date"]
    latest_batch = overview["latest_batch_date"]
    eq_comparable = overview.get("v21date_batch_comparable_records", 0)
    eq_matched = overview.get("v21date_equals_batch_records", 0)
    eq_pct = overview.get("v21date_equals_batch_pct")
    eq_summary = (
        f" | `V2.1DATE == GKG Batch Timestamp`: {eq_pct:.1f}% ({eq_matched:,}/{eq_comparable:,})"
        if eq_comparable > 0 and eq_pct is not None
        else ""
    )
    st.caption(
        f"Schema: `{overview['schema_type']}` | "
        f"Batch coverage (UTC, from `GKGRECORDID`): {earliest_batch if earliest_batch is not None else 'N/A'} to "
        f"{latest_batch if latest_batch is not None else 'N/A'} "
        f"({overview['unique_batch_timestamps_count']:,} distinct batch timestamp(s)) | "
        f"GDELT Document/Update Timestamp (`V2.1DATE` via `{overview['date_column_used'] or 'none'}`): "
        f"{earliest_pub if earliest_pub is not None else 'N/A'} to "
        f"{latest_pub if latest_pub is not None else 'N/A'} "
        f"({overview['unique_timestamps_count']:,} distinct timestamp(s)){eq_summary} | "
        f"Total unique entities: {overview['total_unique_entities']:,}"
    )

    # 2. Temporal Analysis (GKG Batch Time & GDELT Document/Update Timestamp)
    st.markdown("### 2. Temporal Analysis")
    time_res = analysis["time_trends"]
    st.caption(
        "Timestamp semantics note: `GKGRECORDID[:14]` records GDELT's 15-minute batch update timestamp (UTC). "
        "`V2.1DATE` is labeled **GDELT Document/Update Timestamp (V2.1DATE)**—in the five audited Web-feed batches "
        "it matched the GKG batch timestamp on 100% of records, so it should not be interpreted as the original "
        "article's newsroom publication time (other GDELT collections may behave differently)."
    )

    def _render_batch_time_view() -> None:
        if time_res["is_single_batch_timestamp"]:
            b_row = time_res["batch_timeline"].iloc[0]
            bt1, bt2, bt3 = st.columns(3)
            bt1.metric("GKG Batch ID", str(b_row["batch_id"]))
            bt2.metric("Batch Timestamp (UTC)", str(b_row["batch_timestamp_utc"]))
            bt3.metric("Batch Record Count", f"{int(b_row['record_count']):,}")
            st.info(time_res["batch_note"])
            st.dataframe(time_res["batch_timeline"], use_container_width=True, hide_index=True)
        elif not time_res["batch_timeline"].empty:
            if time_res["missing_batch_gaps_count"] > 0:
                st.warning(
                    f"Detected {time_res['missing_batch_gaps_count']} interval gap(s) > 15 minutes "
                    "between consecutive GKG batches."
                )
            fig_batch = px.bar(
                time_res["batch_timeline"],
                x="batch_timestamp_utc",
                y="record_count",
                title="Records per GDELT 15-Minute Update Batch (UTC)",
                labels={"batch_timestamp_utc": "Batch Timestamp (UTC)", "record_count": "Records"},
                **_PLOTLY_THEME,
            )
            fig_batch.update_layout(**_PLOTLY_DARK_LAYOUT)
            st.plotly_chart(fig_batch, use_container_width=True)
            with st.expander("Batch Timeline Table", expanded=False):
                st.dataframe(time_res["batch_timeline"], use_container_width=True, hide_index=True)
        else:
            st.warning(time_res["batch_note"] or "No GKG batch timestamps available.")

    def _render_v21_date_view() -> None:
        if time_res["is_single_timestamp_batch"]:
            batch_row = time_res["batches"].iloc[0]
            p1, p2, p3 = st.columns(3)
            p1.metric("GDELT Document/Update Timestamp (V2.1DATE)", str(batch_row["timestamp"]))
            p2.metric("Record Count", f"{int(batch_row['record_count']):,}")
            p3.metric("Distinct Publishers", f"{int(batch_row['unique_sources']):,}")
            st.info(time_res["note"])
            st.dataframe(time_res["batches"], use_container_width=True, hide_index=True)
        else:
            freq_map = {"D": "daily", "W": "weekly", "M": "monthly"}
            trend_df = time_res[freq_map.get(freq_code, "daily")]
            if len(trend_df) > 1:
                fig_time = px.bar(
                    trend_df,
                    x="period",
                    y="article_count",
                    title=f"GDELT Document/Update Volume by V2.1DATE ({freq_label})",
                    labels={"period": "V2.1DATE Period", "article_count": "Records"},
                    **_PLOTLY_THEME,
                )
                fig_time.update_layout(**_PLOTLY_DARK_LAYOUT)
                st.plotly_chart(fig_time, use_container_width=True)
                with st.expander("Period Breakdown Table", expanded=False):
                    st.dataframe(trend_df, use_container_width=True, hide_index=True)
            elif len(trend_df) == 1:
                single_period = str(trend_df["period"].iloc[0])
                single_count = int(trend_df["article_count"].iloc[0])
                st.info(
                    f"All {single_count:,} dated records fall within a single {freq_label} bucket "
                    f"({single_period}), spanning {len(time_res['batches']):,} distinct V2.1DATE "
                    "timestamp(s). A multi-period trend chart is withheld until data covers multiple "
                    f"{freq_label.split(' ')[0].lower()} periods."
                )
                batches_pub_df = time_res["batches"]
                if not batches_pub_df.empty:
                    fig_pub_ts = px.bar(
                        batches_pub_df,
                        x="timestamp",
                        y="record_count",
                        title="Records by Distinct GDELT Document/Update Timestamp (V2.1DATE)",
                        labels={"timestamp": "V2.1DATE Timestamp", "record_count": "Records"},
                        **_PLOTLY_THEME,
                    )
                    fig_pub_ts.update_layout(**_PLOTLY_DARK_LAYOUT)
                    st.plotly_chart(fig_pub_ts, use_container_width=True)
                    with st.expander("Distinct V2.1DATE Timestamps", expanded=False):
                        st.dataframe(batches_pub_df, use_container_width=True, hide_index=True)
            else:
                st.warning(time_res["note"] or "No valid V2.1DATE timestamps available.")

    if time_res.get("v21date_matches_batch_all"):
        st.info(
            f"In this dataset, GDELT Document/Update Timestamp (V2.1DATE) matches the GKG batch timestamp "
            f"(GKGRECORDID prefix) on 100% ({eq_matched:,}/{eq_comparable:,}) of comparable records. "
            "Batch-Time Analysis is shown below instead of presenting V2.1DATE as an independent article publication clock."
        )
        _render_batch_time_view()
    else:
        st.markdown("#### Batch-Time Analysis (UTC)")
        _render_batch_time_view()
        st.markdown("#### GDELT Document/Update Timestamp (V2.1DATE)")
        _render_v21_date_view()

    # 3. Theme Exploration
    st.markdown("### 3. Theme Exploration")
    themes_res = analysis["themes"]
    topics_res = analysis["topics"]
    st.info(themes_res["non_mutually_exclusive_note"])

    all_themes = themes_res["all_themes"]
    if all_themes:
        selected_theme = st.selectbox(
            "Select a Theme to Explore",
            options=all_themes,
            index=0,
            key="phase2_selected_theme",
        )
        theme_row = themes_res["theme_distribution"][
            themes_res["theme_distribution"]["theme"] == selected_theme
        ].iloc[0]
        t_m1, t_m2, t_m3 = st.columns(3)
        t_m1.metric("Selected Theme", selected_theme)
        t_m2.metric("Matching Records (Deduplicated)", f"{int(theme_row['record_count']):,}")
        t_m3.metric("Share of Dataset", f"{float(theme_row['pct_of_records']):.2f}%")

        matching_theme_df = filter_records_by_theme(df_loaded, selected_theme, limit=100)
        st.markdown(f"**Matching Records for `{selected_theme}` (showing up to 100)**")
        st.dataframe(matching_theme_df, use_container_width=True, hide_index=True)

        top_themes = themes_res["top_themes"]
        with st.expander(f"Top {len(top_themes)} Themes & GKG Theme Taxonomy", expanded=False):
            fig_themes = px.bar(
                top_themes.sort_values("record_count", ascending=True),
                x="record_count",
                y="theme",
                orientation="h",
                title=f"Top {len(top_themes)} GKG Themes (Unique Records per Theme)",
                labels={"record_count": "Record Count", "theme": "Theme"},
                **_PLOTLY_THEME,
            )
            fig_themes.update_layout(**_PLOTLY_DARK_LAYOUT)
            st.plotly_chart(fig_themes, use_container_width=True)
            st.dataframe(top_themes, use_container_width=True, hide_index=True)
            st.markdown("**GKG Theme Taxonomy Groups**")
            st.caption(topics_res["primary_method"])
            st.dataframe(topics_res["topic_groups"], use_container_width=True, hide_index=True)
    else:
        st.info("No theme records available in this dataset.")

    # 4. Publisher Analysis
    st.markdown("### 4. Publisher Analysis")
    src_res = analysis["sources"]
    st.caption(src_res["volume_disclaimer"])
    top_sources = src_res["top_sources"]
    if not top_sources.empty:
        fig_src = px.bar(
            top_sources.sort_values("article_count", ascending=True),
            x="article_count",
            y="source",
            orientation="h",
            title=f"Top {len(top_sources)} Publishers by Record Count",
            labels={"article_count": "Records", "source": "Publisher"},
            **_PLOTLY_THEME,
        )
        fig_src.update_layout(**_PLOTLY_DARK_LAYOUT)
        st.plotly_chart(fig_src, use_container_width=True)
        with st.expander("Publisher Distribution Table", expanded=False):
            st.dataframe(top_sources, use_container_width=True, hide_index=True)

        selected_source = st.selectbox(
            "Select a Publisher to Inspect Matching Records",
            options=src_res["all_sources"],
            index=0,
            key="phase2_selected_source",
        )
        matching_src_df = filter_records_by_source(df_loaded, selected_source, limit=100)
        st.markdown(f"**Matching Records for `{selected_source}` (showing up to 100)**")
        st.dataframe(matching_src_df, use_container_width=True, hide_index=True)
    else:
        st.info("No publisher data available.")

    # 5. Entity Analysis
    st.markdown("### 5. Entity Analysis")
    ent_res = analysis["entities"]
    st.info(ent_res["extraction_note"])
    e_col1, e_col2 = st.columns(2)
    with e_col1:
        if not ent_res["top_persons"].empty:
            fig_p = px.bar(
                ent_res["top_persons"].sort_values("record_count", ascending=True),
                x="record_count",
                y="person",
                orientation="h",
                title="Top Mentioned People (Deduplicated per Record)",
                labels={"record_count": "Record Count", "person": "Person"},
                **_PLOTLY_THEME,
            )
            fig_p.update_layout(**_PLOTLY_DARK_LAYOUT)
            st.plotly_chart(fig_p, use_container_width=True)
            with st.expander("Top Mentioned People Table", expanded=False):
                st.dataframe(ent_res["top_persons"], use_container_width=True, hide_index=True)
        else:
            st.info("No person entities found.")
    with e_col2:
        if not ent_res["top_organizations"].empty:
            fig_o = px.bar(
                ent_res["top_organizations"].sort_values("record_count", ascending=True),
                x="record_count",
                y="organization",
                orientation="h",
                title="Top Mentioned Organizations (Deduplicated per Record)",
                labels={"record_count": "Record Count", "organization": "Organization"},
                template="plotly_dark",
                color_discrete_sequence=["#14B8A6"],
            )
            fig_o.update_layout(**_PLOTLY_DARK_LAYOUT)
            st.plotly_chart(fig_o, use_container_width=True)
            with st.expander("Top Mentioned Organizations Table", expanded=False):
                st.dataframe(ent_res["top_organizations"], use_container_width=True, hide_index=True)
        else:
            st.info("No organization entities found.")

    entity_kind = st.radio(
        "Entity Type to Inspect",
        options=["Person", "Organization"],
        horizontal=True,
        key="phase2_entity_kind",
    )
    entity_options = (
        ent_res["all_persons"] if entity_kind == "Person" else ent_res["all_organizations"]
    )
    if entity_options:
        selected_entity = st.selectbox(
            f"Select a {entity_kind} to Inspect Matching Records",
            options=entity_options,
            index=0,
            key="phase2_selected_entity",
        )
        matching_ent_df = filter_records_by_entity(
            df_loaded,
            selected_entity,
            entity_type=entity_kind.lower(),
            limit=100,
        )
        st.markdown(
            f"**Matching Records mentioning {entity_kind} `{selected_entity}` (showing up to 100)**"
        )
        st.dataframe(matching_ent_df, use_container_width=True, hide_index=True)


def _render_data_history_section(data_dir: Path) -> None:
    """Render Section 4: Processed batch inventory and historical ETL report inspection."""
    st.markdown("## 4. Data History")
    st.caption("Processed dataset inventory and archived ETL run reports.")
    dirs = ensure_storage_dirs(data_dir)

    batches_df = list_processed_batches(data_dir, include_standalone=True)
    if batches_df.empty:
        st.info("No processed datasets or uploaded batches recorded yet.")
    else:
        display_cols = [
            c
            for c in (
                "batch_id",
                "batch_timestamp_utc",
                "status",
                "raw_record_count",
                "processed_count",
                "invalid_count",
                "within_batch_duplicates",
                "cross_batch_duplicates",
                "etl_processed_at_utc",
                "error",
            )
            if c in batches_df.columns
        ]
        st.dataframe(batches_df[display_cols], use_container_width=True, hide_index=True)

    report_files = sorted(dirs["reports"].glob("*_report.txt"), reverse=True)
    with st.expander("Historical Processing Reports", expanded=False):
        if report_files:
            r_options = {p.name: p for p in report_files}
            chosen_rep = st.selectbox("Inspect Processing Report", options=list(r_options.keys()))
            st.code(r_options[chosen_rep].read_text(encoding="utf-8"), language="text")
        else:
            st.caption("No processing reports found yet.")


def main() -> None:
    st.set_page_config(
        page_title="InsightGraph — News Data Analytics Platform",
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    _inject_page_styles()

    st.markdown(
        """
        <div class="ig-hero">
            <h1>InsightGraph — News Data Analytics Platform</h1>
            <p>Upload Data → Process Data → Explore Insights in one unified Parquet-backed workspace.</p>
            <div class="ig-flow-strip">
                <span class="ig-flow-step">1. Upload Datasets</span>
                <span class="ig-flow-step">2. Processing Results</span>
                <span class="ig-flow-step">3. Analytics Dashboard</span>
                <span class="ig-flow-step">4. Data History</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    data_dir = _get_data_output_dir()

    _render_upload_section(data_dir)
    st.divider()
    _render_processing_results_section()
    st.divider()
    _render_analytics_section(data_dir)
    st.divider()
    _render_data_history_section(data_dir)


if __name__ == "__main__":
    main()
