"""GDELT 2.1 Global Knowledge Graph (GKG) schema, parsers, and field validators.

Authoritative reference:
GDELT Global Knowledge Graph Codebook V2.1
(27 tab-delimited fields, nested semicolon/hash/comma/pipe delimiters).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd

from modules.cleaning import clean_whitespace, is_missing_value, is_valid_url

# Official 27-field GDELT GKG 2.1 column order
GKG_21_COLUMNS: tuple[str, ...] = (
    "GKGRECORDID",
    "V2.1DATE",
    "SourceCollectionIdentifier",
    "SourceCommonName",
    "DocumentIdentifier",
    "Counts",
    "V2Counts",
    "Themes",
    "V2Themes",
    "Locations",
    "V2Locations",
    "Persons",
    "V2Persons",
    "Organizations",
    "V2Organizations",
    "V2Tone",
    "Dates",
    "GCAM",
    "SharingImage",
    "RelatedImages",
    "SocialImageEmbeds",
    "SocialVideoEmbeds",
    "Quotations",
    "AllNames",
    "Amounts",
    "TranslationInfo",
    "Extras",
)

# BigQuery / header-variant aliases mapped to official GKG 2.1 names
GKG_21_HEADER_ALIASES: dict[str, str] = {
    "gkgrecordid": "GKGRECORDID",
    "v2.1date": "V2.1DATE",
    "v21date": "V2.1DATE",
    "date": "V2.1DATE",
    "sourcecollectionidentifier": "SourceCollectionIdentifier",
    "v2sourcecollectionidentifier": "SourceCollectionIdentifier",
    "sourcecommonname": "SourceCommonName",
    "v2sourcecommonname": "SourceCommonName",
    "documentidentifier": "DocumentIdentifier",
    "v2documentidentifier": "DocumentIdentifier",
    "counts": "Counts",
    "v1counts": "Counts",
    "v2counts": "V2Counts",
    "v21counts": "V2Counts",
    "themes": "Themes",
    "v1themes": "Themes",
    "v2themes": "V2Themes",
    "v2enhancedthemes": "V2Themes",
    "locations": "Locations",
    "v1locations": "Locations",
    "v2locations": "V2Locations",
    "v2enhancedlocations": "V2Locations",
    "persons": "Persons",
    "v1persons": "Persons",
    "v2persons": "V2Persons",
    "v2enhancedpersons": "V2Persons",
    "organizations": "Organizations",
    "v1organizations": "Organizations",
    "v2organizations": "V2Organizations",
    "v2enhancedorganizations": "V2Organizations",
    "v2tone": "V2Tone",
    "v21tone": "V2Tone",
    "tone": "V2Tone",
    "dates": "Dates",
    "v2enhanceddates": "Dates",
    "v21enhanceddates": "Dates",
    "gcam": "GCAM",
    "v2gcam": "GCAM",
    "sharingimage": "SharingImage",
    "v21sharingimage": "SharingImage",
    "relatedimages": "RelatedImages",
    "v21relatedimages": "RelatedImages",
    "socialimageembeds": "SocialImageEmbeds",
    "v21socialimageembeds": "SocialImageEmbeds",
    "socialvideoembeds": "SocialVideoEmbeds",
    "v21socialvideoembeds": "SocialVideoEmbeds",
    "quotations": "Quotations",
    "v21quotations": "Quotations",
    "allnames": "AllNames",
    "v21allnames": "AllNames",
    "amounts": "Amounts",
    "v21amounts": "Amounts",
    "translationinfo": "TranslationInfo",
    "v21translationinfo": "TranslationInfo",
    "extras": "Extras",
    "extrasxml": "Extras",
    "v2extrasxml": "Extras",
}

GKG_RECORD_ID_RE = re.compile(r"^\d{14}-(T?\d+)$")
GKG_DATE_14_RE = re.compile(r"^\d{14}$")
_DOI_RE = re.compile(r"^(?:doi:\s*)?10\.\d{4,9}/\S+$", re.IGNORECASE)

SOURCE_COLLECTION_LABELS: dict[int, str] = {
    1: "WEB",
    2: "CITATIONONLY",
    3: "CORE",
    4: "DTIC",
    5: "JSTOR",
    6: "NONTEXTUALSOURCE",
}


@dataclass
class GKGValidationConfig:
    """Configurable thresholds for GKG 2.1 field validation and unusual-value flagging.

    Note: `tone_unusual_abs_threshold` and `iqr_multiplier` are configurable
    unusual-value warning thresholds for inspection; they never define valid
    values as invalid or modify observed data.
    """

    reject_invalid_record_id: bool = True
    reject_invalid_dates: bool = False
    reject_invalid_urls: bool = False
    tone_unusual_abs_threshold: float = 20.0
    iqr_multiplier: float = 3.0
    min_samples_for_iqr: int = 10


def _safe_int(value: Any) -> Optional[int]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return None


def _safe_float(value: Any) -> Optional[float]:
    if value is None or str(value).strip() == "":
        return None
    try:
        num = float(str(value).strip())
        return None if (math.isnan(num) or math.isinf(num)) else num
    except (ValueError, TypeError):
        return None


def extract_gkg_batch_timestamp(
    record_id: Any,
) -> tuple[Optional[str], Optional[pd.Timestamp]]:
    """Extract the 14-digit GKG batch ID and UTC batch timestamp from GKGRECORDID.

    Per the GKG 2.1 codebook, the first 14 digits of GKGRECORDID (YYYYMMDDHHMMSS-X/-TX)
    represent the UTC timestamp of the GDELT 15-minute update batch.
    Returns (batch_id_str, batch_timestamp_utc).
    """
    if is_missing_value(record_id):
        return None, None
    raw = str(record_id).strip()
    if len(raw) < 14 or not raw[:14].isdigit():
        return None, None
    if "-" in raw and not GKG_RECORD_ID_RE.match(raw):
        return None, None
    batch_id = raw[:14]
    parsed = pd.to_datetime(batch_id, format="%Y%m%d%H%M%S", utc=True, errors="coerce")
    if pd.isna(parsed):
        return None, None
    return batch_id, parsed


def parse_gkg_date(value: Any) -> tuple[Optional[pd.Timestamp], Optional[str]]:
    """Parse a documented GKG 2.1 V2.1DATE value (YYYYMMDDHHMMSS or 0).

    Per the GKG 2.1 codebook, `V2.1DATE` (`DATE`) is formatted as YYYYMMDDHHMMSS
    (or `0` when unknown/inapplicable in special historical collections).
    In GDELT's standard 15-minute live Web news feed (`SourceCollectionIdentifier == 1`),
    `V2.1DATE` typically mirrors the 15-minute GDELT batch update timestamp across
    every row in the file rather than representing exact article-level newsroom
    publish time; archival/special collections may differ.

    Returns a timezone-naive Timestamp (preserving backward compatibility and
    avoiding unverified UTC assertions on special collections) and error_reason.
    Never invents replacement dates.
    """
    if is_missing_value(value):
        return None, None

    raw = str(value).strip()
    if raw.endswith(".0") and raw[:-2].isdigit():
        raw = raw[:-2]

    if raw == "0":
        return None, None

    if not GKG_DATE_14_RE.match(raw):
        return None, f"Invalid GKG V2.1DATE format '{raw}'; expected 14-digit YYYYMMDDHHMMSS or 0."

    parsed = pd.to_datetime(raw, format="%Y%m%d%H%M%S", errors="coerce")
    if pd.isna(parsed):
        return None, f"Invalid calendar timestamp in V2.1DATE '{raw}'."
    return parsed, None


def validate_document_identifier(
    doc_id: Any,
    source_collection_id: Any,
) -> tuple[Optional[bool], Optional[bool], str, Optional[str]]:
    """Validate DocumentIdentifier respecting SourceCollectionIdentifier semantics.

    Returns (is_valid, url_valid, identifier_type, issue_message).
    - SourceCollectionIdentifier == 1 (WEB): requires a valid HTTP/HTTPS URL.
    - Non-web collections (2=CITATIONONLY, 3=CORE, 4=DTIC, 5=JSTOR, 6=NONTEXTUALSOURCE,
      etc.): accepts valid DOIs, citations, or collection IDs without forcing HTTP/HTTPS URLs;
      if an HTTP/HTTPS URL is provided, validates it as a URL.
    - Missing SourceCollectionIdentifier: validates HTTP/HTTPS URLs if prefixed with http(s)://,
      accepts DOIs and non-empty citations/identifiers without forcing HTTP/HTTPS URLs.
    """
    if is_missing_value(doc_id):
        return None, None, "missing", None

    doc_str = str(doc_id).strip()
    sci_code = _safe_int(source_collection_id)
    if sci_code is None and not is_missing_value(source_collection_id):
        sci_str = str(source_collection_id).strip()
        if sci_str.endswith(".0") and sci_str[:-2].isdigit():
            sci_code = int(sci_str[:-2])

    is_http_prefixed = doc_str.lower().startswith(("http://", "https://"))

    if sci_code == 1:
        url_ok = is_valid_url(doc_str)
        issue = (
            None
            if url_ok
            else "Invalid DocumentIdentifier URL for WEB collection (SourceCollectionIdentifier=1)"
        )
        return url_ok, url_ok, "url", issue

    if is_http_prefixed:
        url_ok = is_valid_url(doc_str)
        issue = None if url_ok else "Invalid DocumentIdentifier URL"
        return url_ok, url_ok, "url", issue

    if _DOI_RE.match(doc_str):
        return True, None, "doi", None

    if sci_code == 2:
        return True, None, "citation", None

    if sci_code is not None and sci_code > 1:
        return True, None, "collection_id", None

    return True, None, "identifier", None


def parse_gkg_v1_list(raw: Any) -> list[str]:
    """Parse semicolon-delimited V1 list fields (Themes, Persons, Organizations, Images)."""
    if is_missing_value(raw):
        return []
    return [clean_whitespace(item) for item in str(raw).split(";") if clean_whitespace(item)]


def parse_gkg_name_offset_list(
    raw: Any,
    key_name: str = "value",
) -> tuple[list[dict[str, Any]], int]:
    """Parse semicolon-delimited 'Name,Offset' V2 fields (V2Themes, V2Persons, V2Organizations, AllNames).

    Uses rsplit(',', 1) so commas inside names/organizations are preserved.
    Returns (parsed_items, malformed_item_count).
    """
    if is_missing_value(raw):
        return [], 0

    items: list[dict[str, Any]] = []
    malformed = 0
    for block in str(raw).split(";"):
        entry = block.strip()
        if not entry:
            continue
        if "," in entry:
            name_part, offset_part = entry.rsplit(",", 1)
            name_clean = clean_whitespace(name_part)
            offset_val = _safe_int(offset_part)
            if not name_clean:
                malformed += 1
                continue
            if offset_val is None or offset_val < 0:
                malformed += 1
            items.append({key_name: name_clean, "offset": offset_val})
        else:
            malformed += 1
            items.append({key_name: clean_whitespace(entry), "offset": None})
    return items, malformed


def parse_gkg_locations(
    raw: Any,
    *,
    v2: bool = True,
) -> tuple[list[dict[str, Any]], int, list[str]]:
    """Parse GKG Locations (V1: 7 #-fields) or V2Locations (V2: 9 #-fields with ADM2 and offset).

    Returns (parsed_locations, malformed_count, coordinate_issues).
    """
    if is_missing_value(raw):
        return [], 0, []

    locations: list[dict[str, Any]] = []
    malformed = 0
    issues: list[str] = []
    expected_parts = 9 if v2 else 7

    for block in str(raw).split(";"):
        entry = block.strip()
        if not entry:
            continue
        parts = entry.split("#")
        if len(parts) != expected_parts:
            malformed += 1
            continue

        loc_type = _safe_int(parts[0])
        full_name = clean_whitespace(parts[1])
        country_code = parts[2].strip() or None
        adm1_code = parts[3].strip() or None

        if v2:
            adm2_code = parts[4].strip() or None
            lat_raw, lon_raw = parts[5], parts[6]
            lat = _safe_float(lat_raw)
            lon = _safe_float(lon_raw)
            feature_id = parts[7].strip() or None
            offset_raw = parts[8]
            offset = _safe_int(offset_raw)
            block_malformed = (
                (parts[0].strip() != "" and loc_type is None)
                or (lat_raw.strip() != "" and lat is None)
                or (lon_raw.strip() != "" and lon is None)
                or (offset_raw.strip() != "" and offset is None)
                or (offset is not None and offset < 0)
            )
        else:
            adm2_code = None
            lat_raw, lon_raw = parts[4], parts[5]
            lat = _safe_float(lat_raw)
            lon = _safe_float(lon_raw)
            feature_id = parts[6].strip() or None
            offset = None
            block_malformed = (
                (parts[0].strip() != "" and loc_type is None)
                or (lat_raw.strip() != "" and lat is None)
                or (lon_raw.strip() != "" and lon is None)
            )

        if block_malformed:
            malformed += 1

        if lat is not None and not (-90.0 <= lat <= 90.0):
            issues.append(f"Invalid location latitude {lat} in '{full_name or entry[:40]}'")
        if lon is not None and not (-180.0 <= lon <= 180.0):
            issues.append(f"Invalid location longitude {lon} in '{full_name or entry[:40]}'")

        locations.append(
            {
                "location_type": loc_type,
                "full_name": full_name or None,
                "country_code": country_code,
                "adm1_code": adm1_code,
                "adm2_code": adm2_code,
                "latitude": lat,
                "longitude": lon,
                "feature_id": feature_id,
                "offset": offset,
            }
        )

    return locations, malformed, issues


def parse_gkg_counts(
    raw: Any,
    *,
    v2: bool = True,
) -> tuple[list[dict[str, Any]], int]:
    """Parse GKG Counts (V1: 10 #-fields) or V2Counts (V2: 11 #-fields, no ADM2).

    Per the GKG 2.1 codebook, V2Counts is identical to Counts with CharacterOffset
    appended as the 11th field and explicitly does NOT include ADM2.
    """
    if is_missing_value(raw):
        return [], 0

    counts: list[dict[str, Any]] = []
    malformed = 0
    expected_parts = 11 if v2 else 10

    for block in str(raw).split(";"):
        entry = block.strip()
        if not entry:
            continue
        parts = entry.split("#")
        if len(parts) != expected_parts:
            malformed += 1
            continue

        count_type = clean_whitespace(parts[0]) or None
        count_val = _safe_float(parts[1])
        object_type = clean_whitespace(parts[2]) or None
        loc_type = _safe_int(parts[3])
        loc_full_name = clean_whitespace(parts[4]) or None
        loc_country_code = parts[5].strip() or None
        loc_adm1_code = parts[6].strip() or None
        loc_lat = _safe_float(parts[7])
        loc_lon = _safe_float(parts[8])
        loc_feature_id = parts[9].strip() or None
        offset = _safe_int(parts[10]) if v2 else None
        geo_tail = "#".join(parts[3:10])

        block_malformed = (
            count_type is None
            or count_val is None
            or count_val < 0
            or (parts[3].strip() != "" and loc_type is None)
            or (parts[7].strip() != "" and loc_lat is None)
            or (parts[8].strip() != "" and loc_lon is None)
            or (
                v2
                and (
                    (parts[10].strip() != "" and offset is None)
                    or (offset is not None and offset < 0)
                )
            )
        )
        if block_malformed:
            malformed += 1

        counts.append(
            {
                "count_type": count_type,
                "count": count_val,
                "object_type": object_type,
                "location_type": loc_type,
                "location_full_name": loc_full_name,
                "location_country_code": loc_country_code,
                "location_adm1_code": loc_adm1_code,
                "location_latitude": loc_lat,
                "location_longitude": loc_lon,
                "location_feature_id": loc_feature_id,
                "location_raw": geo_tail or None,
                "offset": offset,
            }
        )

    return counts, malformed


def parse_gkg_dates(raw: Any) -> tuple[list[dict[str, Any]], int]:
    """Parse GKG Dates field: semicolon-delimited 5-part 'Resolution#Month#Day#Year#Offset' or comma-delimited."""
    if is_missing_value(raw):
        return [], 0

    parsed: list[dict[str, Any]] = []
    malformed = 0

    for block in str(raw).split(";"):
        entry = block.strip()
        if not entry:
            continue
        sep = "#" if "#" in entry else ","
        parts = [p.strip() for p in entry.split(sep)]
        if len(parts) != 5:
            malformed += 1
            continue

        res = _safe_int(parts[0])
        month = _safe_int(parts[1])
        day = _safe_int(parts[2])
        year = _safe_int(parts[3])
        offset = _safe_int(parts[4])

        valid_components = (
            res in (1, 2, 3, 4)
            and month is not None
            and 0 <= month <= 12
            and day is not None
            and 0 <= day <= 31
            and year is not None
            and year >= 0
            and offset is not None
            and offset >= 0
        )
        if valid_components:
            if res == 1 and year == 0:
                valid_components = False
            elif res == 2 and (month == 0 or year == 0):
                valid_components = False
            elif res == 3 and (month == 0 or day == 0 or year == 0):
                valid_components = False
            elif res == 4 and (month == 0 or day == 0):
                valid_components = False

        if not valid_components:
            malformed += 1

        parsed.append(
            {
                "resolution": res,
                "month": month,
                "day": day,
                "year": year,
                "offset": offset,
            }
        )

    return parsed, malformed


def parse_gkg_quotations(raw: Any) -> tuple[list[dict[str, Any]], int]:
    """Parse GKG Quotations: #-delimited blocks with |-delimited 'Offset|Length|Verb|Quote'."""
    if is_missing_value(raw):
        return [], 0

    quotes: list[dict[str, Any]] = []
    malformed = 0

    for block in str(raw).split("#"):
        entry = block.strip()
        if not entry:
            continue
        parts = entry.split("|", 3)
        if len(parts) < 4:
            malformed += 1
            continue
        offset_val = _safe_int(parts[0])
        length_val = _safe_int(parts[1])
        if offset_val is None or offset_val < 0 or length_val is None or length_val < 0:
            malformed += 1
        quotes.append(
            {
                "offset": offset_val,
                "length": length_val,
                "verb": clean_whitespace(parts[2]) or None,
                "quote": clean_whitespace(parts[3]) or None,
            }
        )

    return quotes, malformed


def parse_gkg_amounts(raw: Any) -> tuple[list[dict[str, Any]], int]:
    """Parse GKG Amounts: semicolon-delimited 'Amount,Object,Offset'."""
    if is_missing_value(raw):
        return [], 0

    amounts: list[dict[str, Any]] = []
    malformed = 0

    for block in str(raw).split(";"):
        entry = block.strip()
        if not entry:
            continue
        parts = entry.split(",")
        if len(parts) < 3:
            malformed += 1
            continue
        amount_val = _safe_float(parts[0])
        offset_val = _safe_int(parts[-1])
        obj_text = clean_whitespace(",".join(parts[1:-1])) or None
        if amount_val is None or offset_val is None or offset_val < 0:
            malformed += 1
        amounts.append(
            {
                "amount": amount_val,
                "object": obj_text,
                "offset": offset_val,
            }
        )

    return amounts, malformed


def parse_gkg_gcam(raw: Any) -> tuple[dict[str, float], int]:
    """Parse GKG GCAM: comma-delimited 'DimensionKey:NumericValue'."""
    if is_missing_value(raw):
        return {}, 0

    metrics: dict[str, float] = {}
    malformed = 0

    for block in str(raw).split(","):
        entry = block.strip()
        if not entry:
            continue
        if ":" not in entry:
            malformed += 1
            continue
        key, val_str = entry.split(":", 1)
        key_clean = key.strip()
        val_num = _safe_float(val_str)
        if not key_clean or val_num is None:
            malformed += 1
            continue
        metrics[key_clean] = val_num

    return metrics, malformed


def parse_gkg_translation_info(raw: Any) -> dict[str, str]:
    """Parse semicolon-delimited GKG TranslationInfo (e.g., 'srclc:fra; eng:Moses 2.1')."""
    if is_missing_value(raw):
        return {}

    parsed: dict[str, str] = {}
    for block in str(raw).split(";"):
        entry = block.strip()
        if not entry or ":" not in entry:
            continue
        k, v = entry.split(":", 1)
        if k.strip():
            parsed[k.strip()] = v.strip()
    return parsed


def parse_gkg_v2tone(raw: Any) -> tuple[dict[str, Optional[float]], list[str]]:
    """Parse GKG V2Tone (7 comma-separated numeric values) with documented range checks.

    Format: Tone,PositiveScore,NegativeScore,Polarity,ActivityRefDensity,SelfGroupRefDensity,WordCount
    Returns (parsed_dict, invalid_reasons).
    """
    empty_dict: dict[str, Optional[float]] = {
        "v2tone_tone": None,
        "v2tone_positive": None,
        "v2tone_negative": None,
        "v2tone_polarity": None,
        "v2tone_activity_density": None,
        "v2tone_self_group_density": None,
        "v2tone_word_count": None,
    }
    if is_missing_value(raw):
        return empty_dict, []

    parts = [p.strip() for p in str(raw).split(",")]
    issues: list[str] = []
    if len(parts) != 7:
        issues.append(f"V2Tone expected 7 comma-separated components, got {len(parts)}.")
        return empty_dict, issues

    nums = [_safe_float(p) for p in parts]
    if any(v is None for v in nums):
        issues.append("V2Tone contains non-numeric component(s).")

    tone = nums[0]
    pos = nums[1]
    neg = nums[2]
    pol = nums[3]
    act = nums[4]
    grp = nums[5]
    wc = nums[6]

    if tone is not None and not (-100.0 <= tone <= 100.0):
        issues.append(f"V2Tone score {tone} outside valid range [-100, 100].")
    for label, val in (
        ("positive", pos),
        ("negative", neg),
        ("polarity", pol),
        ("activity_density", act),
        ("self_group_density", grp),
    ):
        if val is not None and not (0.0 <= val <= 100.0):
            issues.append(f"V2Tone {label} {val} outside valid percentage range [0, 100].")
    if wc is not None:
        if wc < 0:
            issues.append(f"V2Tone word_count {wc} cannot be negative.")
        elif not float(wc).is_integer():
            issues.append(f"V2Tone word_count {wc} must be a non-negative integer.")

    return {
        "v2tone_tone": tone,
        "v2tone_positive": pos,
        "v2tone_negative": neg,
        "v2tone_polarity": pol,
        "v2tone_activity_density": act,
        "v2tone_self_group_density": grp,
        "v2tone_word_count": wc,
    }, issues


def looks_like_gkg_header(row: list[str]) -> bool:
    """Return True if a row matches official or BigQuery GKG 2.1 column headers."""
    if not row:
        return False
    normalized = [cell.strip().lower() for cell in row]
    return normalized[0] == "gkgrecordid" or (
        len(row) == len(GKG_21_COLUMNS)
        and sum(1 for cell in normalized if cell in GKG_21_HEADER_ALIASES) >= 10
    )


def looks_like_gkg_data_row(row: list[str]) -> bool:
    """Return True if a 27-field TSV row matches the GKG 2.1 record signature."""
    if len(row) != len(GKG_21_COLUMNS):
        return False
    rec_id = row[0].strip()
    date_str = row[1].strip()
    return bool(GKG_RECORD_ID_RE.match(rec_id)) and (
        date_str == "0" or bool(GKG_DATE_14_RE.match(date_str))
    )


def detect_gkg_outliers(
    df: pd.DataFrame,
    config: Optional[GKGValidationConfig] = None,
) -> tuple[dict[int, list[str]], dict[str, dict[str, float]]]:
    """Flag unusual-but-valid GKG numeric values without modifying or removing them.

    - Tone check: uses configurable `tone_unusual_abs_threshold` (default 20.0)
      as an unusual-value warning threshold within the documented valid range [-100, 100],
      not as an invalid-data definition.
    - Word-count check: computes Tukey IQR upper fence (Q3 + k*IQR) only when
      at least `min_samples_for_iqr` valid numeric samples exist and IQR > 0,
      preventing misleading conclusions on small samples.
    """
    cfg = config or GKGValidationConfig()
    row_flags: dict[int, list[str]] = {}
    distribution_stats: dict[str, dict[str, float]] = {}

    if "v2tone_tone" in df.columns:
        valid_tones = pd.to_numeric(df["v2tone_tone"], errors="coerce").dropna()
        valid_tones = valid_tones[(valid_tones >= -100.0) & (valid_tones <= 100.0)]
        if not valid_tones.empty:
            distribution_stats["v2tone_tone"] = {
                "count": float(len(valid_tones)),
                "min": float(valid_tones.min()),
                "q1": float(valid_tones.quantile(0.25)),
                "median": float(valid_tones.median()),
                "q3": float(valid_tones.quantile(0.75)),
                "max": float(valid_tones.max()),
            }
        if cfg.tone_unusual_abs_threshold > 0:
            for idx, val in df["v2tone_tone"].items():
                num = _safe_float(val)
                if (
                    num is not None
                    and -100.0 <= num <= 100.0
                    and abs(num) > cfg.tone_unusual_abs_threshold
                ):
                    row_flags.setdefault(idx, []).append(
                        f"Unusual-value warning: V2Tone score {num:.2f} exceeds configurable "
                        f"threshold |tone| > {cfg.tone_unusual_abs_threshold} "
                        f"(valid range [-100, 100]; retained unmodified)"
                    )

    if "v2tone_word_count" in df.columns:
        wc_series = pd.to_numeric(df["v2tone_word_count"], errors="coerce").dropna()
        wc_series = wc_series[wc_series >= 0]
        if not wc_series.empty:
            wc_stats: dict[str, float] = {
                "count": float(len(wc_series)),
                "min": float(wc_series.min()),
                "median": float(wc_series.median()),
                "max": float(wc_series.max()),
                "iqr_applied": 0.0,
            }
            if len(wc_series) >= cfg.min_samples_for_iqr:
                q1 = float(wc_series.quantile(0.25))
                q3 = float(wc_series.quantile(0.75))
                iqr = q3 - q1
                upper_fence = q3 + cfg.iqr_multiplier * iqr
                wc_stats.update(
                    {
                        "q1": q1,
                        "q3": q3,
                        "iqr": iqr,
                        "upper_fence": upper_fence,
                        "iqr_applied": 1.0,
                    }
                )
                if iqr > 0:
                    for idx, val in df["v2tone_word_count"].items():
                        num = _safe_float(val)
                        if num is not None and num > upper_fence:
                            row_flags.setdefault(idx, []).append(
                                f"Unusual-value warning: word_count {int(num)} > "
                                f"IQR upper fence {upper_fence:.1f} (retained unmodified)"
                            )
            distribution_stats["v2tone_word_count"] = wc_stats

    return row_flags, distribution_stats


def parse_gkg_dataframe(df: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, int], list[str]]:
    """Parse GKG 2.1 multi-value, date, and numeric columns while preserving raw fields.

    Returns (enriched_df, stats, row_level_issues_summary).
    """
    working = df.copy(deep=True)
    stats: dict[str, int] = {
        "dates_parsed": 0,
        "dates_unknown_zero": 0,
        "dates_invalid": 0,
        "tone_records_parsed": 0,
        "tone_records_invalid": 0,
        "multivalue_malformed_items": 0,
        "coordinate_issues": 0,
    }

    # 1. GKG batch timestamp (first 14 digits of GKGRECORDID, UTC per GKG 2.1 codebook)
    batch_ids: list[Optional[str]] = []
    batch_timestamps: list[Any] = []
    for rec_id in working["GKGRECORDID"]:
        b_id, b_ts = extract_gkg_batch_timestamp(rec_id)
        batch_ids.append(b_id)
        batch_timestamps.append(b_ts if b_ts is not None else pd.NaT)

    working["gkg_batch_id"] = pd.Series(batch_ids, index=working.index, dtype="string")
    working["gkg_batch_timestamp_utc"] = pd.to_datetime(batch_timestamps, utc=True)

    # 2. GDELT document/update timestamp (V2.1DATE, timezone-naive, never invented).
    # Note: In live 15-min Web feeds this commonly matches the GDELT update batch
    # timestamp rather than exact newsroom article publish time; column names
    # `gkg_publication_date` and `gkg_date` are retained for compatibility.
    parsed_dates: list[Any] = []
    date_errors: list[Optional[str]] = []
    for val in working["V2.1DATE"]:
        raw_str = "" if is_missing_value(val) else str(val).strip()
        if raw_str.endswith(".0") and raw_str[:-2].isdigit():
            raw_str = raw_str[:-2]
        ts, err = parse_gkg_date(val)
        parsed_dates.append(ts if ts is not None else pd.NaT)
        date_errors.append(err)
        if ts is not None:
            stats["dates_parsed"] += 1
        elif raw_str == "0":
            stats["dates_unknown_zero"] += 1
        elif err is not None:
            stats["dates_invalid"] += 1

    pub_series = pd.to_datetime(parsed_dates)
    working["gkg_publication_date"] = pub_series
    working["gkg_date"] = pub_series

    # 3. ETL processing timestamp (UTC when InsightGraph processed the record)
    working["etl_processed_at_utc"] = pd.Timestamp.now(tz="UTC")

    # SourceCollectionIdentifier integer + label
    sci_vals: list[Any] = []
    sci_labels: list[Optional[str]] = []
    for val in working["SourceCollectionIdentifier"]:
        code = _safe_int(val)
        sci_vals.append(code if code is not None else pd.NA)
        sci_labels.append(SOURCE_COLLECTION_LABELS.get(code) if code is not None else None)
    working["source_collection_id_int"] = pd.Series(sci_vals, index=working.index, dtype="Int64")
    working["source_collection_label"] = pd.Series(sci_labels, index=working.index, dtype="string")

    # DocumentIdentifier validation respecting SourceCollectionIdentifier
    doc_id_valid: list[Any] = []
    doc_url_valid: list[Any] = []
    doc_id_types: list[str] = []
    for doc_val, sci_val in zip(working["DocumentIdentifier"], working["SourceCollectionIdentifier"]):
        is_ok, url_ok, id_type, _ = validate_document_identifier(doc_val, sci_val)
        doc_id_valid.append(pd.NA if is_ok is None else is_ok)
        doc_url_valid.append(pd.NA if url_ok is None else url_ok)
        doc_id_types.append(id_type)
    working["document_identifier_valid"] = pd.Series(
        doc_id_valid, index=working.index, dtype="boolean"
    )
    working["document_url_valid"] = pd.Series(
        doc_url_valid, index=working.index, dtype="boolean"
    )
    working["document_identifier_type"] = pd.Series(
        doc_id_types, index=working.index, dtype="string"
    )

    # V2Tone structured numeric extraction
    tone_columns: dict[str, list[Any]] = {
        "v2tone_tone": [],
        "v2tone_positive": [],
        "v2tone_negative": [],
        "v2tone_polarity": [],
        "v2tone_activity_density": [],
        "v2tone_self_group_density": [],
        "v2tone_word_count": [],
    }
    tone_errors: list[list[str]] = []
    for val in working["V2Tone"]:
        parsed_tone, t_issues = parse_gkg_v2tone(val)
        for k, v in parsed_tone.items():
            tone_columns[k].append(v)
        tone_errors.append(t_issues)
        if not is_missing_value(val):
            if t_issues:
                stats["tone_records_invalid"] += 1
            else:
                stats["tone_records_parsed"] += 1

    for col_name, values in tone_columns.items():
        if col_name == "v2tone_word_count":
            all_int = all(v is None or float(v).is_integer() for v in values)
            if all_int:
                working[col_name] = pd.Series(
                    [int(v) if v is not None else pd.NA for v in values],
                    index=working.index,
                    dtype="Int64",
                )
            else:
                working[col_name] = pd.Series(values, index=working.index, dtype="Float64")
        else:
            working[col_name] = pd.Series(values, index=working.index, dtype="Float64")

    # Multi-value fields -> stored as JSON-serialized parsed representations alongside raw columns
    def _dump(obj: Any) -> str:
        return json.dumps(obj, ensure_ascii=False)

    working["parsed_Themes"] = pd.Series(
        [_dump(parse_gkg_v1_list(v)) for v in working["Themes"]],
        index=working.index,
        dtype="string",
    )
    working["parsed_Persons"] = pd.Series(
        [_dump(parse_gkg_v1_list(v)) for v in working["Persons"]],
        index=working.index,
        dtype="string",
    )
    working["parsed_Organizations"] = pd.Series(
        [_dump(parse_gkg_v1_list(v)) for v in working["Organizations"]],
        index=working.index,
        dtype="string",
    )
    working["parsed_RelatedImages"] = pd.Series(
        [_dump(parse_gkg_v1_list(v)) for v in working["RelatedImages"]],
        index=working.index,
        dtype="string",
    )
    working["parsed_SocialImageEmbeds"] = pd.Series(
        [_dump(parse_gkg_v1_list(v)) for v in working["SocialImageEmbeds"]],
        index=working.index,
        dtype="string",
    )
    working["parsed_SocialVideoEmbeds"] = pd.Series(
        [_dump(parse_gkg_v1_list(v)) for v in working["SocialVideoEmbeds"]],
        index=working.index,
        dtype="string",
    )

    for raw_col, target_col, item_key in (
        ("V2Themes", "parsed_V2Themes", "theme"),
        ("V2Persons", "parsed_V2Persons", "person"),
        ("V2Organizations", "parsed_V2Organizations", "organization"),
        ("AllNames", "parsed_AllNames", "name"),
    ):
        parsed_col: list[str] = []
        for v in working[raw_col]:
            items, bad = parse_gkg_name_offset_list(v, key_name=item_key)
            stats["multivalue_malformed_items"] += bad
            parsed_col.append(_dump(items))
        working[target_col] = pd.Series(parsed_col, index=working.index, dtype="string")

    loc_v1_col, loc_v2_col = [], []
    coord_issues_per_row: list[list[str]] = [[] for _ in range(len(working))]
    for pos, v in enumerate(working["Locations"]):
        locs, bad, c_issues = parse_gkg_locations(v, v2=False)
        stats["multivalue_malformed_items"] += bad
        stats["coordinate_issues"] += len(c_issues)
        coord_issues_per_row[pos].extend(c_issues)
        loc_v1_col.append(_dump(locs))
    for pos, v in enumerate(working["V2Locations"]):
        locs, bad, c_issues = parse_gkg_locations(v, v2=True)
        stats["multivalue_malformed_items"] += bad
        stats["coordinate_issues"] += len(c_issues)
        coord_issues_per_row[pos].extend(c_issues)
        loc_v2_col.append(_dump(locs))
    working["parsed_Locations"] = pd.Series(loc_v1_col, index=working.index, dtype="string")
    working["parsed_V2Locations"] = pd.Series(loc_v2_col, index=working.index, dtype="string")

    for raw_col, target_col, is_v2 in (
        ("Counts", "parsed_Counts", False),
        ("V2Counts", "parsed_V2Counts", True),
    ):
        cnt_col: list[str] = []
        for v in working[raw_col]:
            items, bad = parse_gkg_counts(v, v2=is_v2)
            stats["multivalue_malformed_items"] += bad
            cnt_col.append(_dump(items))
        working[target_col] = pd.Series(cnt_col, index=working.index, dtype="string")

    for raw_col, target_col, parser in (
        ("Dates", "parsed_Dates", parse_gkg_dates),
        ("Quotations", "parsed_Quotations", parse_gkg_quotations),
        ("Amounts", "parsed_Amounts", parse_gkg_amounts),
        ("GCAM", "parsed_GCAM", parse_gkg_gcam),
    ):
        out_col: list[str] = []
        for v in working[raw_col]:
            items, bad = parser(v)
            stats["multivalue_malformed_items"] += bad
            out_col.append(_dump(items))
        working[target_col] = pd.Series(out_col, index=working.index, dtype="string")

    working["parsed_TranslationInfo"] = pd.Series(
        [_dump(parse_gkg_translation_info(v)) for v in working["TranslationInfo"]],
        index=working.index,
        dtype="string",
    )

    # Track per-row parsing/validation notes without dropping valid fields
    notes: list[str] = []
    for pos in range(len(working)):
        row_notes: list[str] = []
        if date_errors[pos]:
            row_notes.append(date_errors[pos])  # type: ignore[arg-type]
        row_notes.extend(tone_errors[pos])
        row_notes.extend(coord_issues_per_row[pos])
        notes.append("; ".join(row_notes) if row_notes else "")
    working["gkg_field_issues"] = pd.Series(notes, index=working.index, dtype="string")

    return working, stats, notes
