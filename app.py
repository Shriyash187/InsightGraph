"""InsightGraph — Phase 1 Ingestion/ETL & Phase 2 Exploratory Analytics Streamlit App."""

from __future__ import annotations

import io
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
from modules.etl import ETLResult, run_etl
from modules.gkg import GKG_21_COLUMNS
from modules.loader import DataIngestionError, load_dataset
from modules.schema import STANDARD_SCHEMA_FIELDS, detect_schema
from modules.validation import validate_dataset

DATA_OUTPUT_DIR = Path("data")

FORMAT_MODE_OPTIONS = {
    "Auto-detect": None,
    "GDELT GKG 2.1 (Tab-Separated)": "gkg_2_1",
    "Generic News (CSV / JSON / JSONL)": "generic",
}


def _render_phase1_ingestion_tab(
    dataset_format: str | None,
    save_raw_copy: bool,
    preview_rows: int,
) -> None:
    """Render the Phase 1 file upload, schema detection, validation, and ETL UI."""
    uploaded_file = st.file_uploader(
        "Upload a dataset (GDELT GKG 2.1 .tsv/.csv/.gkg/.zip/.gz, or generic CSV/JSON/JSONL)",
        type=["csv", "tsv", "gkg", "txt", "json", "jsonl", "zip", "gz"],
    )

    if uploaded_file is None:
        st.info(
            "Upload a GDELT GKG 2.1 file (raw or .zip/.gz) or a CSV/JSON/JSONL dataset "
            "to inspect schema, validate records, and run ETL."
        )
        return

    raw_bytes = uploaded_file.getvalue()
    file_signature = (uploaded_file.name, len(raw_bytes), dataset_format)

    if st.session_state.get("last_file_signature") != file_signature:
        st.session_state["last_file_signature"] = file_signature
        st.session_state.pop("etl_result", None)

    # 1. Load & Inspect
    try:
        load_result = load_dataset(
            io.BytesIO(raw_bytes),
            filename=uploaded_file.name,
            dataset_format=dataset_format,
        )
    except DataIngestionError as exc:
        st.error(f"Failed to load '{uploaded_file.name}': {exc}")
        return

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Detected Format", load_result.file_format.upper())
    col2.metric("Encoding", load_result.encoding)
    col3.metric("Raw Records", f"{load_result.raw_record_count:,}")
    col4.metric("Malformed at Load", f"{len(load_result.malformed_records):,}")

    compression = load_result.metadata.get("compression")
    if compression:
        st.caption(
            f"Decompressed `{compression}` archive -> inner file `{load_result.metadata.get('inner_filename')}`"
        )

    if load_result.warnings:
        for warning in load_result.warnings:
            st.warning(warning)

    with st.expander("Preview Raw Dataset", expanded=True):
        if load_result.df.empty:
            st.warning("The dataset contains 0 rows.")
        else:
            st.dataframe(load_result.df.head(preview_rows), use_container_width=True)

    # 2. Schema Detection
    schema_hint = load_result.metadata.get("schema_hint")
    effective_format = dataset_format or (
        "gkg_2_1" if schema_hint == "gkg_2_1" else None
    )
    schema_result = detect_schema(load_result.df.columns, dataset_format=effective_format)

    st.subheader(f"Detected Schema ({schema_result.schema_type})")
    expected_fields = (
        GKG_21_COLUMNS if schema_result.schema_type == "gkg_2_1" else STANDARD_SCHEMA_FIELDS
    )
    schema_rows = [
        {
            "Target Field": field_name,
            "Source Column": schema_result.reverse_mapping.get(field_name, "— (missing)"),
            "Status": "Mapped" if field_name in schema_result.reverse_mapping else "Missing",
        }
        for field_name in expected_fields
    ]
    st.dataframe(pd.DataFrame(schema_rows), use_container_width=True, hide_index=True)

    if schema_result.unmapped_columns:
        st.caption(
            f"Preserved extra columns: {', '.join(schema_result.unmapped_columns)}"
        )
    if schema_result.ambiguous_mappings:
        st.warning(f"Ambiguous column mappings detected: {schema_result.ambiguous_mappings}")
    if schema_result.errors:
        for err in schema_result.errors:
            st.error(err)

    # 3. Validation Preview
    validation_report = validate_dataset(load_result.df, schema_result)
    st.subheader("Validation Results")

    v1, v2, v3, v4, v5 = st.columns(5)
    v1.metric("Total Records", f"{validation_report.total_records:,}")
    v2.metric("Valid Records", f"{validation_report.valid_records:,}")
    v3.metric("Invalid Records", f"{validation_report.invalid_records:,}")
    v4.metric("Duplicate Records", f"{validation_report.duplicate_records:,}")
    v5.metric("Outliers (Retained)", f"{validation_report.outlier_records_count:,}")

    with st.expander("View Validation Report Details"):
        st.code(validation_report.format_report(), language="text")

    if not validation_report.rejected_df.empty:
        with st.expander(
            f"Inspect Rejected / Duplicate Records ({len(validation_report.rejected_df):,})"
        ):
            st.dataframe(
                validation_report.rejected_df.head(preview_rows),
                use_container_width=True,
            )

    # 4. Run ETL Pipeline
    st.divider()
    st.subheader("ETL Execution")

    if st.button("Run ETL Pipeline", type="primary"):
        with st.spinner("Running Extract, Transform, and Load pipeline..."):
            etl_result = run_etl(
                io.BytesIO(raw_bytes),
                output_directory=DATA_OUTPUT_DIR,
                filename=uploaded_file.name,
                dataset_format=dataset_format,
                save_raw=save_raw_copy,
            )
            st.session_state["etl_result"] = etl_result

    etl_result: ETLResult | None = st.session_state.get("etl_result")
    if etl_result is not None:
        if etl_result.status == "failed":
            st.error(f"ETL failed (Run ID: {etl_result.run_id})")
        elif etl_result.status == "partial_success":
            st.warning(
                f"ETL completed with warnings/rejections (Run ID: {etl_result.run_id})"
            )
        else:
            st.success(f"ETL completed successfully (Run ID: {etl_result.run_id})")

        s1, s2, s3, s4, s5 = st.columns(5)
        s1.metric("Loaded", f"{etl_result.loaded_count:,}")
        s2.metric("Processed", f"{etl_result.processed_count:,}")
        s3.metric("Invalid", f"{etl_result.invalid_count:,}")
        s4.metric("Duplicates", f"{etl_result.duplicate_count:,}")
        s5.metric("Outliers (Retained)", f"{etl_result.outlier_count:,}")

        with st.expander("View ETL Processing Summary & Paths", expanded=True):
            st.code(etl_result.format_summary(), language="text")

        if etl_result.processed_df is not None and not etl_result.processed_df.empty:
            st.subheader("Processed Output Preview")
            preview_df = etl_result.processed_df.head(preview_rows)
            if etl_result.schema_type == "gkg_2_1":
                view_choice = st.radio(
                    "Columns to inspect",
                    options=[
                        "All Columns",
                        "Parsed & Numeric GKG Fields",
                        "Original 27 GKG Columns",
                    ],
                    horizontal=True,
                )
                if view_choice == "Original 27 GKG Columns":
                    cols = [c for c in GKG_21_COLUMNS if c in preview_df.columns]
                    preview_df = preview_df[cols]
                elif view_choice == "Parsed & Numeric GKG Fields":
                    cols = ["GKGRECORDID"] + [
                        c for c in preview_df.columns if c not in GKG_21_COLUMNS
                    ]
                    preview_df = preview_df[cols]

            st.dataframe(preview_df, use_container_width=True)

            dl_col1, dl_col2, dl_col3 = st.columns(3)
            if etl_result.output_path and etl_result.output_path.exists():
                dl_col1.download_button(
                    label="Download Processed Parquet",
                    data=etl_result.output_path.read_bytes(),
                    file_name=etl_result.output_path.name,
                    mime="application/octet-stream",
                )
            if etl_result.report_path and etl_result.report_path.exists():
                dl_col2.download_button(
                    label="Download ETL Report (.txt)",
                    data=etl_result.report_path.read_text(encoding="utf-8"),
                    file_name=etl_result.report_path.name,
                    mime="text/plain",
                )
            if etl_result.rejected_path and etl_result.rejected_path.exists():
                dl_col3.download_button(
                    label="Download Rejected Records (.csv)",
                    data=etl_result.rejected_path.read_bytes(),
                    file_name=etl_result.rejected_path.name,
                    mime="text/csv",
                )


def _render_phase2_analytics_tab() -> None:
    """Render the focused Phase 2 Exploratory Data Analytics tab."""
    st.subheader("Exploratory Data Analytics (Phase 2)")
    st.caption(
        "Reads processed Parquet datasets directly from `data/processed/` without re-running ETL."
    )

    parquet_files = list_processed_datasets(DATA_OUTPUT_DIR / "processed")
    if not parquet_files:
        st.info(
            "No processed Parquet datasets found in `data/processed/`. "
            "Run the Phase 1 ETL pipeline first to generate a Parquet dataset."
        )
        return

    file_options = {p.name: p for p in parquet_files}
    ctrl_col1, ctrl_col2, ctrl_col3 = st.columns([3, 1, 1])
    selected_name = ctrl_col1.selectbox(
        "Select Processed Parquet Dataset",
        options=list(file_options.keys()),
    )
    top_n = ctrl_col2.slider("Top N items", min_value=5, max_value=30, value=15)
    freq_label = ctrl_col3.selectbox(
        "Time Granularity",
        options=["Daily (D)", "Weekly (W)", "Monthly (M)"],
        index=0,
    )
    freq_code = freq_label.split("(")[-1].rstrip(")")
    selected_path = file_options[selected_name]

    run_key = (str(selected_path), top_n, freq_code)
    if st.button("Generate Analytical Summary", type="primary"):
        with st.spinner(f"Analyzing `{selected_name}`..."):
            df_processed = load_processed_parquet(selected_path)
            analysis = run_full_analysis(df_processed, top_n=top_n, freq=freq_code)
            st.session_state["phase2_analysis_key"] = run_key
            st.session_state["phase2_df"] = df_processed
            st.session_state["phase2_analysis"] = analysis

    analysis: dict[str, Any] | None = st.session_state.get("phase2_analysis")
    df_loaded: pd.DataFrame | None = st.session_state.get("phase2_df")
    if (
        analysis is None
        or df_loaded is None
        or st.session_state.get("phase2_analysis_key") != run_key
    ):
        st.info("Click **Generate Analytical Summary** to explore the selected dataset.")
        return

    # 1. Dataset Overview (no tone or geographic statistics)
    overview = analysis["overview"]
    st.markdown("### 1. Dataset Overview")
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Total Records", f"{overview['total_records']:,}")
    m2.metric("Unique Publishers", f"{overview['total_unique_sources']:,}")
    m3.metric("Unique Themes", f"{overview['total_unique_themes']:,}")
    m4.metric("Unique People", f"{overview['total_unique_people']:,}")
    m5.metric("Unique Organizations", f"{overview['total_unique_organizations']:,}")

    earliest = overview["earliest_date"]
    latest = overview["latest_date"]
    st.caption(
        f"Schema: `{overview['schema_type']}` | "
        f"Date coverage ({overview['date_column_used'] or 'none'}): "
        f"{earliest if earliest is not None else 'N/A'} to {latest if latest is not None else 'N/A'} "
        f"({overview['unique_timestamps_count']:,} distinct timestamp(s)) | "
        f"Records with themes: {overview['records_with_themes']:,} | "
        f"Records with people: {overview['records_with_persons']:,} | "
        f"Records with organizations: {overview['records_with_organizations']:,} | "
        f"Missing publisher: {overview['missing_source_records']:,}"
    )

    # 2. Temporal Analysis
    st.markdown("### 2. Temporal Analysis")
    time_res = analysis["time_trends"]
    if time_res["is_single_timestamp_batch"]:
        batch_row = time_res["batches"].iloc[0]
        b1, b2, b3 = st.columns(3)
        b1.metric("Batch Timestamp", str(batch_row["timestamp"]))
        b2.metric("Batch Record Count", f"{int(batch_row['record_count']):,}")
        b3.metric("Distinct Publishers in Batch", f"{int(batch_row['unique_sources']):,}")
        st.info(time_res["note"])
        st.dataframe(time_res["batches"], use_container_width=True, hide_index=True)
    else:
        freq_map = {"D": "daily", "W": "weekly", "M": "monthly"}
        trend_df = time_res[freq_map.get(freq_code, "daily")]
        if not trend_df.empty:
            fig_time = px.bar(
                trend_df,
                x="period",
                y="article_count",
                title=f"Article Volume by Period ({freq_label})",
                labels={"period": "Period", "article_count": "Records"},
            )
            st.plotly_chart(fig_time, use_container_width=True)
            st.dataframe(trend_df, use_container_width=True, hide_index=True)
        else:
            st.warning(time_res["note"] or "No valid timestamps available for temporal analysis.")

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
        with st.expander(f"Top {len(top_themes)} Themes & GKG Theme Taxonomy"):
            fig_themes = px.bar(
                top_themes.sort_values("record_count", ascending=True),
                x="record_count",
                y="theme",
                orientation="h",
                title=f"Top {len(top_themes)} GKG Themes (Unique Records per Theme)",
                labels={"record_count": "Record Count", "theme": "Theme"},
            )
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
        )
        st.plotly_chart(fig_src, use_container_width=True)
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
            )
            st.plotly_chart(fig_p, use_container_width=True)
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
            )
            st.plotly_chart(fig_o, use_container_width=True)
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


def main() -> None:
    st.set_page_config(page_title="InsightGraph — News Data Analytics Platform", layout="wide")

    st.title("InsightGraph — News Data Analytics Platform")
    st.caption(
        "Phase 1: Data Ingestion & ETL | Phase 2: Exploratory Data Analytics & NLP"
    )

    st.sidebar.header("Ingestion Settings")
    selected_mode = st.sidebar.selectbox(
        "Dataset Format Mode",
        options=list(FORMAT_MODE_OPTIONS.keys()),
        index=0,
        help="Choose 'GDELT GKG 2.1' for tab-separated 27-field GKG files (or leave on Auto-detect).",
    )
    dataset_format = FORMAT_MODE_OPTIONS[selected_mode]
    save_raw_copy = st.sidebar.checkbox("Preserve raw file in data/raw/", value=True)
    preview_rows = st.sidebar.slider("Preview rows", min_value=5, max_value=100, value=20)

    tab_etl, tab_analytics = st.tabs(
        ["Phase 1: Ingestion & ETL", "Phase 2: Exploratory Analytics & NLP"]
    )
    with tab_etl:
        _render_phase1_ingestion_tab(dataset_format, save_raw_copy, preview_rows)
    with tab_analytics:
        _render_phase2_analytics_tab()


if __name__ == "__main__":
    main()
