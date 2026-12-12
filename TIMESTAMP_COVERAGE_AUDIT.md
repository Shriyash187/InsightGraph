# GDELT GKG 2.1 Timestamp Semantics and Actual Data Coverage Audit

**Date:** 2026-12-11  
**Audit Scope:** Isolated 5-batch real GDELT GKG 2.1 dataset (`C:\Users\Shriyash Kothe\.gemini\antigravity\brain\290881fa-91af-47a6-8b58-de7406df4e11\scratch\real_gdelt_test_data`) and InsightGraph codebase (`modules/gkg.py`, `modules/analysis.py`, `modules/storage.py`, `app.py`, `README.md`, `PHASE3_REPORT.md`, `PHASE3_REAL_DATA_TEST_REPORT.md`).  
**Constraints Respected:** Read-only audit; no ETL logic changed, no new downloads performed, no repository `data/` files modified.

---

## 1. Methodology

1. Inspected all 5 processed batch Parquet files (`gkg_20261211140000.parquet` through `gkg_20261211150000.parquet`, `6,353` total records) programmatically across every row (not just a single sample).
2. Defined the nominal 15-minute batch window consistently in **UTC** as the left-closed, right-open interval:
   $$\text{Nominal Window} = \big[\,\text{batch\_timestamp\_utc},\; \text{batch\_timestamp\_utc} + 15\text{ minutes}\,\big)$$
   where `batch_timestamp_utc` is parsed in UTC from the batch ID (`YYYYMMDDHHMMSS`). Because `gkg_publication_date` (`V2.1DATE`) is stored as timezone-naive `datetime64[us]`, window membership was evaluated by treating `V2.1DATE` values on the same UTC basis (`pd.to_datetime(..., utc=True)`), alongside exact string comparison against `GKGRECORDID[:14]`.
3. Sampled multiple rows per batch (`index = 0`, midpoint, and last row) plus `DocumentIdentifier` URL path dates (`/YYYY/MM/DD/`) across all `6,353` records and cross-checked against the official GDELT Global Knowledge Graph (GKG) 2.1 Codebook specification for `GKGRECORDID` and `V2.1DATE` (`DATE`).
4. Audited timestamp labels, filters, docstrings, UI tabs, and documentation across the InsightGraph codebase.

---

## 2. Per-Batch Results

All timestamps below are reported in **UTC**:

| Batch ID | Records (`n`) | `GKGRECORDID[:14]` Match | `gkg_batch_timestamp_utc` | Min / Max `V2.1DATE` (UTC-interpreted) | Null / Invalid `V2.1DATE` | Within `[ts, ts+15m)` | Exact at `ts` | Before Window | After Window | Distinct Pub Dates (UTC) | Distinct Pub Hours (UTC) |
|---|---:|---:|---|---|---:|---:|---:|---:|---:|---|---|
| `20261211140000` | `1,179` | `1,179 / 1,179` (`100%`) | `2026-12-11T14:00:00+00:00` | `2026-12-11T14:00:00` / `2026-12-11T14:00:00` | `0` | `1,179` (`100.00%`) | `1,179` (`100.00%`) | `0` (`0.00%`) | `0` (`0.00%`) | `['2026-12-11']` (`1`) | `['2026-12-11 14:00Z']` (`1`) |
| `20261211141500` | `1,194` | `1,194 / 1,194` (`100%`) | `2026-12-11T14:15:00+00:00` | `2026-12-11T14:15:00` / `2026-12-11T14:15:00` | `0` | `1,194` (`100.00%`) | `1,194` (`100.00%`) | `0` (`0.00%`) | `0` (`0.00%`) | `['2026-12-11']` (`1`) | `['2026-12-11 14:00Z']` (`1`) |
| `20261211143000` | `1,332` | `1,332 / 1,332` (`100%`) | `2026-12-11T14:30:00+00:00` | `2026-12-11T14:30:00` / `2026-12-11T14:30:00` | `0` | `1,332` (`100.00%`) | `1,332` (`100.00%`) | `0` (`0.00%`) | `0` (`0.00%`) | `['2026-12-11']` (`1`) | `['2026-12-11 14:00Z']` (`1`) |
| `20261211144500` | `1,307` | `1,307 / 1,307` (`100%`) | `2026-12-11T14:45:00+00:00` | `2026-12-11T14:45:00` / `2026-12-11T14:45:00` | `0` | `1,307` (`100.00%`) | `1,307` (`100.00%`) | `0` (`0.00%`) | `0` (`0.00%`) | `['2026-12-11']` (`1`) | `['2026-12-11 14:00Z']` (`1`) |
| `20261211150000` | `1,341` | `1,341 / 1,341` (`100%`) | `2026-12-11T15:00:00+00:00` | `2026-12-11T15:00:00` / `2026-12-11T15:00:00` | `0` | `1,341` (`100.00%`) | `1,341` (`100.00%`) | `0` (`0.00%`) | `0` (`0.00%`) | `['2026-12-11']` (`1`) | `['2026-12-11 15:00Z']` (`1`) |

### Multi-Record Verification Samples Across All 5 Batches

| Batch ID | Row Index | `GKGRECORDID` | `V2.1DATE` | `gkg_batch_timestamp_utc` | `gkg_publication_date` | `gkg_date` | `etl_processed_at_utc` | `SourceCommonName` |
|---|---:|---|---|---|---|---|---|---|
| `20261211140000` | `0` | `20261211140000-0` | `20261211140000` | `2026-12-11 14:00:00+00:00` | `2026-12-11 14:00:00` | `2026-12-11 14:00:00` | `2026-12-11 16:43:55.357343+00:00` | `inforum.com` |
| `20261211140000` | `589` | `20261211140000-589` | `20261211140000` | `2026-12-11 14:00:00+00:00` | `2026-12-11 14:00:00` | `2026-12-11 14:00:00` | `2026-12-11 16:43:55.357343+00:00` | `leaderlive.co.uk` |
| `20261211140000` | `1178` | `20261211140000-1178` | `20261211140000` | `2026-12-11 14:00:00+00:00` | `2026-12-11 14:00:00` | `2026-12-11 14:00:00` | `2026-12-11 16:43:55.357343+00:00` | `herefordtimes.com` |
| `20261211141500` | `0` | `20261211141500-0` | `20261211141500` | `2026-12-11 14:15:00+00:00` | `2026-12-11 14:15:00` | `2026-12-11 14:15:00` | `2026-12-11 16:43:59.887077+00:00` | `myjoyonline.com` |
| `20261211141500` | `597` | `20261211141500-597` | `20261211141500` | `2026-12-11 14:15:00+00:00` | `2026-12-11 14:15:00` | `2026-12-11 14:15:00` | `2026-12-11 16:43:59.887077+00:00` | `abc13.com` |
| `20261211141500` | `1193` | `20261211141500-1193` | `20261211141500` | `2026-12-11 14:15:00+00:00` | `2026-12-11 14:15:00` | `2026-12-11 14:15:00` | `2026-12-11 16:43:59.887077+00:00` | `glamsham.com` |
| `20261211143000` | `0` | `20261211143000-0` | `20261211143000` | `2026-12-11 14:30:00+00:00` | `2026-12-11 14:30:00` | `2026-12-11 14:30:00` | `2026-12-11 16:44:19.230973+00:00` | `rttnews.com` |
| `20261211143000` | `666` | `20261211143000-666` | `20261211143000` | `2026-12-11 14:30:00+00:00` | `2026-12-11 14:30:00` | `2026-12-11 14:30:00` | `2026-12-11 16:44:19.230973+00:00` | `wgauradio.com` |
| `20261211143000` | `1331` | `20261211143000-1331` | `20261211143000` | `2026-12-11 14:30:00+00:00` | `2026-12-11 14:30:00` | `2026-12-11 14:30:00` | `2026-12-11 16:44:19.230973+00:00` | `restaurantonline.co.uk` |
| `20261211144500` | `0` | `20261211144500-0` | `20261211144500` | `2026-12-11 14:45:00+00:00` | `2026-12-11 14:45:00` | `2026-12-11 14:45:00` | `2026-12-11 16:44:09.368732+00:00` | `thehindu.com` |
| `20261211144500` | `653` | `20261211144500-653` | `20261211144500` | `2026-12-11 14:45:00+00:00` | `2026-12-11 14:45:00` | `2026-12-11 14:45:00` | `2026-12-11 16:44:09.368732+00:00` | `lancashiretelegraph.co.uk` |
| `20261211144500` | `1306` | `20261211144500-1306` | `20261211144500` | `2026-12-11 14:45:00+00:00` | `2026-12-11 14:45:00` | `2026-12-11 14:45:00` | `2026-12-11 16:44:09.368732+00:00` | `moneycontrol.com` |
| `20261211150000` | `0` | `20261211150000-0` | `20261211150000` | `2026-12-11 15:00:00+00:00` | `2026-12-11 15:00:00` | `2026-12-11 15:00:00` | `2026-12-11 16:44:13.758631+00:00` | `marketpulse.com` |
| `20261211150000` | `670` | `20261211150000-670` | `20261211150000` | `2026-12-11 15:00:00+00:00` | `2026-12-11 15:00:00` | `2026-12-11 15:00:00` | `2026-12-11 16:44:13.758631+00:00` | `westernadvocate.com.au` |
| `20261211150000` | `1340` | `20261211150000-1340` | `20261211150000` | `2026-12-11 15:00:00+00:00` | `2026-12-11 15:00:00` | `2026-12-11 15:00:00` | `2026-12-11 16:44:13.758631+00:00` | `wohfradio.com` |

*(Note: Batch `20261211143000` carries a slightly later `etl_processed_at_utc` `16:44:19` than `144500`/`150000` because it was force-reprocessed after the initial `16:44:05` pass during the Phase 3 integration audit.)*

---

## 3. Combined Results

- **Total records:** `6,353` (`6,353` unique `GKGRECORDID`s across `5` batches)
- **Source collection mix:** `6,353 / 6,353` (`100%`) have `SourceCollectionIdentifier == '1'` (Web news stream)
- **Batch timestamp range (`gkg_batch_timestamp_utc`):** `2026-12-11T14:00:00+00:00` to `2026-12-11T15:00:00+00:00` (`5` consecutive 15-minute updates)
- **Earliest / Latest `V2.1DATE` (`gkg_publication_date`):** `2026-12-11T14:00:00` to `2026-12-11T15:00:00` (`5` distinct 14-digit timestamps)
- **Distinct calendar dates represented (`V2.1DATE`):** `1` (`2026-12-11`)
- **Distinct hours represented (`V2.1DATE`):** `2` (`2026-12-11 14:00Z`, `2026-12-11 15:00Z`)
- **Records where `V2.1DATE != GKGRECORDID[:14]`:** `0 / 6,353` (`0.00%`)
- **URL Date Audit (`DocumentIdentifier`):** Out of `1,038` URLs containing `/YYYY/MM/DD/` path patterns across the 5 batches, **`24` (`2.31%`) carry a calendar date different from `2026/12/11`** (`2026/12/09`, `2026/12/10`, and `2026/12/12`), yet every one of those records carries `V2.1DATE == GKGRECORDID[:14]` (`20261211140000`–`20261211150000`). Examples in batch `20261211140000`:
  - `20261211140000-56` (`paradisepost.com`): `https://www.paradisepost.com/2026/12/10/warriors-injury-update-moses-moody-jimmy-butler/`
  - `20261211140000-63` (`wsls.com`): `https://www.wsls.com/entertainment/2026/12/10/how-did-they-do-that-christopher-nolan-and-his-team-take-you-inside-circes-lair-in-the-odyssey/`
  - `20261211140000-159` (`paradisepost.com`): `https://www.paradisepost.com/2026/12/10/warriors-draymond-green-a-late-scratch-vs-nuggets/`

---

## 4. Timestamp Semantics Findings

1. **`GKGRECORDID[:14]` vs. Batch ID:** `100%` (`6,353 / 6,353`) match the 15-minute batch ID. `gkg_batch_timestamp_utc` is parsed consistently as UTC (`datetime64[us, UTC]`).
2. **`V2.1DATE` Real-World Behavior vs. Codebook Definition:**
   - Per the GDELT GKG 2.1 Codebook, `DATE` (`V2.1DATE`) encodes the `YYYYMMDDHHMMSS` timestamp associated with the news media used to construct the GKG file (non-time-shifted, unlike Event records; `0` reserved for special historical/OCR collections lacking dates).
   - Crucially, **for GDELT's live 15-minute web feeds (`SourceCollectionIdentifier == 1`), `V2.1DATE` is populated identically across every row in a 15-minute file with that batch's 15-minute update timestamp** (provided redundantly in every row for database partitioning/loading convenience), **not** the exact newsroom publish minute of each underlying webpage. Thus `V2.1DATE == GKGRECORDID[:14]` on `100%` of the `6,353` real rows, even when URLs clearly originate from `2026-12-09`, `2026-12-10`, or `2026-12-12`.
3. **`gkg_publication_date` vs. `gkg_date`:** Completely equivalent (`100%` row-by-row identity across all `6,353` records; both `datetime64[us]`).
4. **Timezone Handling:**
   - `gkg_batch_timestamp_utc` and `etl_processed_at_utc` are strictly timezone-aware UTC (`datetime64[us, UTC]`).
   - `gkg_publication_date` and `gkg_date` are stored as timezone-naive `datetime64[us]`, intentionally respecting that special collections do not guarantee UTC.
   - *Subtle inconsistency found:* When filtering or comparing `gkg_publication_date`, `_coerce_naive_bound()` in `modules/storage.py` (line 549) and `_coerce_naive_timestamp()` / `_resolve_date_series()` in `modules/analysis.py` (lines 94–95, 144–145) convert aware filter bounds to UTC and strip `tzinfo`, implicitly assuming naive `gkg_publication_date` values are UTC—while `app.py` (line 385) displays `gkg_publication_date` without noting whether it is UTC or naive. Additionally, `load_combined_batches()` (`modules/storage.py` line 495) uses `keep = parsed_bts.isna() | in_range`, which retains standalone Parquets with `NaT` batch timestamps even when a user specifies `batch_start`/`batch_end`.
5. **`etl_processed_at_utc`:** Verified strictly independent (`16:43:55Z`–`16:44:19Z` vs. GDELT `14:00Z`–`15:00Z`), UTC-aware, and never populated from `V2.1DATE` or `GKGRECORDID`.

---

## 5. Explicit Evaluation of Legitimate Claims

1. **Does each batch actually represent news published during its nominal 15-minute window?**  
   **No.** Each batch represents documents *processed/exported by GDELT during that 15-minute update cycle*, not articles originally published by media outlets during `[t, t + 15m)`. The URL path check (`24 / 1,038` dated URLs from `2026/12/09`, `2026/12/10`, and `2026/12/12` stamped with `20261211140000`–`150000`) proves batches include older or differently dated web pages discovered/indexed during that crawl interval.
2. **Does a batch timestamp indicate the publication period, or the GDELT update/batch creation time?**  
   It indicates the **GDELT update/batch creation time** (in UTC). Furthermore, in live 15-minute web feeds (`SourceCollectionIdentifier == 1`), `V2.1DATE` mirrors that identical 15-minute GDELT update timestamp across all records in the batch.
3. **Can we claim continuous 15-minute publication-time coverage?**  
   **No.** `V2.1DATE` in live web batches does not give true article-level publication timestamps at 15-minute granularity, and the tested 5-batch sample covers only a 1-hour span on one calendar date (`2026-12-11`).
4. **Can we claim continuous batch-ingestion coverage?**  
   **Yes — strictly within the ingested 1-hour batch window (`2026-12-11 14:00:00 UTC` through `15:00:00 UTC`, 5 consecutive 15-minute slots with `0` gaps).** It does not imply 24-hour or multi-day continuous ingestion coverage.
5. **What does the available data actually allow us to measure?**  
   - **GDELT batch ingestion continuity & gaps** (`gkg_batch_timestamp_utc` across 15-minute update files).
   - **Record throughput per 15-minute GDELT update batch** and **cross-batch `GKGRECORDID` uniqueness / provenance**.
   - **Within-window entity, theme, and publisher mention frequencies** across the ingested GDELT crawl cycles.
   - *(Where future multi-day archives or special collections with varying `V2.1DATE` / `0` are loaded, `V2.1DATE` tracks GDELT-assigned document/update dates—primarily daily/multi-day scale rather than sub-15-minute article publishing timing.)*

---

## 6. Limitations

1. Only standard web news batches (`SourceCollectionIdentifier == 1`) spanning `2026-12-11 14:00Z`–`15:00Z` were available in the real 5-batch download; special non-web collections (`SourceCollectionIdentifier` 2–6 or `V2.1DATE == 0`) were not present in these 5 batches.
2. GDELT's `Dates` field (`421`–`545` non-empty rows per batch) captures date mentions extracted from article text, not article publication metadata, and URLs lack `/YYYY/MM/DD/` paths for most records (`5,315 / 6,353`).
3. Presenting `Publication-Time Analysis` and `Batch-Time Analysis` side-by-side without explaining when `V2.1DATE == GKGRECORDID[:14]` creates an illusion that live web records have independent publication timestamps when both tabs plot the exact same 5 batch points (`1179, 1194, 1332, 1307, 1341`).

---

## 7. Recommended Corrections (Not Yet Implemented)

1. **`app.py` (Lines 385–441 — Temporal Analysis UI Labels & Duplicate-Axis Notice):**
   - Rename UI label wording from `"Publication Timestamp"` / `"Records by Distinct Source Publication Timestamp"` to clarify **`V2.1DATE` (GDELT Document/Update Timestamp)**, and note `(naive; UTC in 15-min web feeds)` next to `gkg_publication_date` coverage (line 385).
   - When `V2.1DATE` matches `GKGRECORDID[:14]` across all valid dated rows (e.g., standard live 15-minute web feeds), display an explicit `st.info(...)` note inside **Publication-Time Analysis** explaining that in GDELT 15-minute web batches `V2.1DATE` equals the 15-minute GDELT update timestamp rather than individual article publish minutes, so Publication-Time and Batch-Time views coincide unless multi-day history or special collections are present.
2. **`modules/analysis.py` (Lines 86–104, 520–658 — `analyze_coverage_over_time`):**
   - Add diagnostic metadata fields (e.g., `pub_equals_batch_pct` or `all_pub_match_batch_timestamp: bool`) to `analyze_coverage_over_time()` without breaking existing return keys.
   - Update `note` / docstrings so `V2.1DATE` is never described as exact per-article publication time for 15-minute web streams, and clarify that batch-timeline gap detection applies strictly between the earliest and latest ingested batches.
3. **`modules/gkg.py` (Lines 185–192, 827–846) & `modules/storage.py` (Lines 488–496, 548–565):**
   - Keep `gkg_publication_date` and `gkg_date` intact for backward compatibility and keep zero/out-of-window records (never discard/rewrite valid records), while tightening docstrings to state clearly that `V2.1DATE` in 15-minute web feeds stores the GDELT update slice timestamp whereas special collections may carry archival dates or `0`.
   - In `load_combined_batches()` (`modules/storage.py` line 495), review `keep = parsed_bts.isna() | in_range`: exclude `NaT` standalone Parquets when `batch_start`/`batch_end` filtering is explicitly requested (or make inclusion an explicit parameter) and document UTC normalization behavior for `pub_start`/`pub_end`.
4. **Documentation (`README.md` line 289–291, `PHASE3_REPORT.md` lines 17–19, 65, `PHASE3_REAL_DATA_TEST_REPORT.md` lines 116, 189):**
   - Revise phrasing that implies `V2.1DATE` is a distinct per-article publication clock independent of the 15-minute batch clock in live GKG 2.1 web feeds.
