# InsightGraph — Initial Project Audit Report (Pre-Phase 1)

## 1. Existing Project Structure

Inspection of `InsightGraph/` revealed the following files:

```text
InsightGraph/
├── .git/
├── app.py            (90 lines)
├── graph.html        (155 lines)
├── README.md         (175 lines)
└── test_loader.py    (79 lines)
```

Notable missing directories/files referenced by `app.py`, `test_loader.py`, or `README.md`:
- `modules/` directory does not exist.
- `data/` directory does not exist.
- `tests/` directory does not exist.
- `requirements.txt` and `.gitignore` do not exist.

---

## 2. Current Functionality

- **`app.py`**: Defines a Streamlit web app that accepts CSV/JSON uploads, reads them directly via `pandas`, truncates to 50 rows (`df.head(50)`), builds a `combined_text` column (`headline + " " + short_description`, otherwise column 0) capped at 300 characters, applies sidebar topic filtering, and expects to invoke `apply_ner`, `apply_keywords`, and `build_interactive_graph` from `modules/` to write and embed `graph.html`.
- **`test_loader.py`**: A standalone script (not pytest-based) expecting `load_gdelt`, `load_huffpost`, `clean_gdelt`, `clean_huffpost`, `plot_articles_per_day`, `plot_categories`, `analyze_gdelt`, and `analyze_huffpost` against `data/gdelt_sample.csv` and `data/huffpost.json`.
- **`graph.html`**: Static PyVis-generated HTML output from a prior local run (containing nodes such as `U.S.`, `Russia`, `Puerto Rico`, `American Airlines`, `171 million doses`).
- **`README.md`**: Describes an NLP + PyVis Entity–Keyword Relationship Graph workflow using spaCy, NLTK/RAKE, NetworkX, PyVis, and Streamlit.

Because the `modules/` package is missing from the repository, neither `app.py` nor `test_loader.py` is currently runnable.

---

## 3. Existing Data Sources

- No datasets or sample data files exist in the repository (`data/` is absent).
- References in `app.py` (`headline`, `short_description`, `lines=True`) and `test_loader.py` (`data/gdelt_sample.csv`, `data/huffpost.json`) indicate intended HuffPost JSONL and GDELT CSV workflows, **neither of which is currently implemented**.

---

## 4. Existing Dependencies

Observed installed in the Python 3.14.3 environment (`python -m pip list`):
- Core / Data: `pandas` (3.0.2), `pyarrow` (23.0.1), `numpy` (2.4.4)
- UI / Visualization: `streamlit` (1.56.0), `pyvis` (0.3.2), `plotly` (6.6.0), `matplotlib` (3.10.8), `networkx` (3.6.1)
- NLP: `spacy` (3.8.13), `en_core_web_sm` (3.8.0), `nltk` (3.9.4), `rake-nltk` (1.0.6), `scikit-learn` (1.8.0)

Missing:
- `pytest` (not installed at audit time)
- `requirements.txt` (missing from repository)

---

## 5. Missing or Incomplete Components

1. **Data Ingestion (`modules/loader.py`)**: Missing. No unified CSV/JSON/JSONL loader, encoding fallback, malformed-record handling, or empty-dataset checks.
2. **Schema Detection & Normalization (`modules/schema.py`)**: Missing. Only hardcoded HuffPost column check exists in `app.py`.
3. **Data Validation (`modules/validation.py`)**: Missing. No schema checks, date/URL/type validation, duplicate checks, or validation reporting.
4. **Data Cleaning & Transformation (`modules/cleaning.py`, `modules/transformation.py`)**: Missing. No text normalization, date standardization, category/source normalization, deduplication, or deterministic ID generation.
5. **ETL Pipeline & Storage (`modules/etl.py`, `modules/storage.py`)**: Missing. No `data/raw/`, `data/processed/`, `data/rejected/`, or `data/reports/` storage structure or Parquet output.
6. **Logging (`modules/logging_config.py`)**: Missing.
7. **NLP & Graph Modules (`modules/ner.py`, `modules/keyword.py`, `modules/graph.py`)**: Referenced in `app.py` and `README.md`, but absent from the repository.
8. **Automated Test Suite (`tests/`)**: Missing.

---

## 6. Bugs and Limitations

1. **Immediate Runtime Failure**: `app.py` fails with `ModuleNotFoundError: No module named 'modules'` on startup; `test_loader.py` fails on both missing `modules/` and missing `data/`.
2. **Arbitrary Data Truncation**: `app.py` silently discards data beyond 50 rows (`df.head(50)`) and 300 characters (`str[:300]`).
3. **Broken JSON Assumption**: `app.py` passes `lines=True` for all `.json` uploads, which fails on standard JSON arrays/objects.
4. **Fragile Schema Fallback**: When `headline`/`short_description` are absent, `app.py` blindly falls back to `df.iloc[:, 0]`, risking misinterpreting IDs or dates as article text.
5. **No Error Handling or Validation**: No encoding fallbacks, no empty-file guards, no malformed-record tracking, and no validation reports.
6. **UI-Coupled Logic**: All ingestion and preprocessing logic resides inside `app.py`.

---

## 7. Recommended Implementation Changes (Phase 1)

1. Implement modular, Streamlit-independent Phase 1 packages under `modules/`:
   - `logging_config.py`, `loader.py`, `schema.py`, `validation.py`, `cleaning.py`, `transformation.py`, `storage.py`, `etl.py`.
2. Initialize organized storage directories under `data/` (`raw/`, `processed/`, `rejected/`, `reports/`) using Parquet for processed datasets.
3. Update `app.py` to integrate the Phase 1 ingestion, schema detection, validation, ETL execution, and download/inspection workflow while gracefully guarding optional Phase 2 NLP/graph imports (`modules.ner`, `modules.keyword`, `modules.graph`) so existing functionality can be re-attached cleanly without breaking Phase 1.
4. Preserve existing files (`test_loader.py`, `graph.html`) without deletion.
5. Add `requirements.txt`, `.gitignore`, comprehensive `pytest` unit/integration tests under `tests/`, updated `README.md`, and `PHASE1_REPORT.md`.
