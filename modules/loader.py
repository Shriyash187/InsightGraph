"""Reusable data ingestion module for CSV, JSON, and JSONL datasets."""

from __future__ import annotations

import csv
import gzip
import io
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Optional, Union

import pandas as pd

from modules.gkg import (
    GKG_21_COLUMNS,
    GKG_21_HEADER_ALIASES,
    looks_like_gkg_data_row,
    looks_like_gkg_header,
)
from modules.logging_config import get_logger

logger = get_logger(__name__)

SUPPORTED_EXTENSIONS = {".csv", ".json", ".jsonl", ".tsv", ".gkg", ".zip", ".gz"}
DEFAULT_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")
JSON_CONTAINER_KEYS = ("articles", "data", "records", "items", "results", "news")


class DataIngestionError(Exception):
    """Base exception for errors during dataset loading."""


class UnsupportedFileFormatError(DataIngestionError):
    """Raised when an input file extension is not supported."""


class EmptyDatasetError(DataIngestionError):
    """Raised when an input file is completely empty or whitespace-only."""


class MalformedFileError(DataIngestionError):
    """Raised when a file cannot be parsed into tabular records."""


@dataclass
class LoadResult:
    """Structured result returned by the dataset loader."""

    df: pd.DataFrame
    source_name: str
    file_format: str
    encoding: str
    raw_record_count: int
    malformed_records: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return self.df.empty


def detect_file_format(
    filename: str | Path,
    *,
    dataset_format: Optional[str] = None,
) -> str:
    """Detect supported file format from case-insensitive file extension."""
    name_str = str(filename)
    ext = Path(name_str).suffix.lower()
    if ext == ".txt" and (dataset_format == "gkg_2_1" or ".gkg." in name_str.lower()):
        return "txt"
    if ext not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise UnsupportedFileFormatError(
            f"Unsupported file format '{ext or 'none'}' for '{filename}'. "
            f"Supported formats: {supported}."
        )
    return ext.lstrip(".")


def _unwrap_compressed_bytes(
    raw_bytes: bytes,
    filename: str,
    *,
    dataset_format: Optional[str] = None,
) -> tuple[bytes, str, Optional[str]]:
    """Decompress .zip or .gz payloads while preserving the original filename info."""
    if not raw_bytes:
        raise EmptyDatasetError("The input file is empty.")

    ext = Path(filename).suffix.lower()
    if ext == ".gz":
        try:
            inner_bytes = gzip.decompress(raw_bytes)
        except OSError as exc:
            raise MalformedFileError(f"Invalid gzip archive '{filename}': {exc}") from exc
        inner_name = filename[:-3] if filename.lower().endswith(".gz") else filename
        if Path(inner_name).suffix.lower() == "":
            inner_name = f"{inner_name}.gkg" if dataset_format == "gkg_2_1" else f"{inner_name}.csv"
        return inner_bytes, inner_name, "gzip"

    if ext == ".zip":
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                members = [
                    info
                    for info in zf.infolist()
                    if not info.is_dir() and not info.filename.startswith("__MACOSX/")
                ]
                if not members:
                    raise EmptyDatasetError(f"ZIP archive '{filename}' contains no files.")
                preferred_exts = (".gkg", ".csv", ".tsv", ".txt", ".json", ".jsonl")
                chosen = next(
                    (
                        m
                        for m in members
                        if Path(m.filename).suffix.lower() in preferred_exts
                    ),
                    members[0],
                )
                inner_bytes = zf.read(chosen)
                return inner_bytes, Path(chosen.filename).name, "zip"
        except zipfile.BadZipFile as exc:
            raise MalformedFileError(f"Invalid ZIP archive '{filename}': {exc}") from exc

    return raw_bytes, filename, None


def _read_raw_bytes(
    source: Union[str, Path, BinaryIO, io.BytesIO, io.StringIO],
    filename: Optional[str] = None,
) -> tuple[bytes, str]:
    """Read raw bytes without mutating or deleting the original source."""
    if isinstance(source, (str, Path)):
        path = Path(source)
        if not path.exists():
            raise FileNotFoundError(f"Input file not found: {path}")
        if not path.is_file():
            raise DataIngestionError(f"Input path is not a file: {path}")
        return path.read_bytes(), filename or path.name

    resolved_name = filename or getattr(source, "name", None)
    if not resolved_name:
        raise DataIngestionError(
            "Filename must be provided when loading from an unnamed stream."
        )

    if hasattr(source, "seek"):
        try:
            source.seek(0)
        except OSError:
            pass

    content = source.read()
    if hasattr(source, "seek"):
        try:
            source.seek(0)
        except OSError:
            pass

    if isinstance(content, str):
        return content.encode("utf-8"), str(resolved_name)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content), str(resolved_name)

    raise DataIngestionError(f"Unsupported stream content type: {type(content).__name__}")


def _decode_bytes(raw_bytes: bytes) -> tuple[str, str]:
    """Decode bytes using common encodings, rejecting binary/null-byte payloads."""
    if not raw_bytes or not raw_bytes.strip():
        raise EmptyDatasetError("The input file is empty.")

    if b"\x00" in raw_bytes[:4096]:
        raise MalformedFileError(
            "The file appears to contain binary null bytes and cannot be parsed as text."
        )

    for encoding in DEFAULT_ENCODINGS:
        try:
            text = raw_bytes.decode(encoding)
            if not text.strip():
                raise EmptyDatasetError("The input file contains only whitespace.")
            return text, encoding
        except UnicodeDecodeError:
            continue

    raise MalformedFileError(
        "Unable to decode file content using UTF-8, CP1252, or Latin-1."
    )


def _ensure_csv_field_size_limit(min_limit: int = 16 * 1024 * 1024) -> None:
    """Raise Python's csv field size limit so large GKG Extras/GCAM fields parse safely."""
    if csv.field_size_limit() < min_limit:
        csv.field_size_limit(min_limit)


def _load_csv(text: str) -> tuple[pd.DataFrame, list[dict[str, Any]], list[str]]:
    """Parse CSV text using csv.reader while recording malformed rows gracefully."""
    _ensure_csv_field_size_limit()
    malformed_records: list[dict[str, Any]] = []
    warnings: list[str] = []

    try:
        reader = csv.reader(io.StringIO(text))
        headers = next(reader, None)
    except csv.Error as exc:
        raise MalformedFileError(f"Failed to parse CSV header: {exc}") from exc

    if headers is None or len(headers) == 0:
        raise EmptyDatasetError("CSV file contains no header columns.")

    expected_cols = len(headers)
    valid_rows: list[list[Any]] = []

    try:
        for row in reader:
            if not row:
                continue
            if len(row) != expected_cols:
                malformed_records.append(
                    {
                        "line_number": reader.line_num,
                        "raw": ",".join(row)[:200],
                        "error": f"Expected {expected_cols} column(s), got {len(row)}",
                    }
                )
                continue
            valid_rows.append([None if cell == "" else cell for cell in row])
    except csv.Error as exc:
        raise MalformedFileError(f"Failed to parse CSV row: {exc}") from exc

    if not valid_rows and malformed_records:
        raise MalformedFileError(
            f"All {len(malformed_records)} data row(s) in CSV file are malformed."
        )

    df = pd.DataFrame(valid_rows, columns=headers, dtype=object)

    if df.empty:
        warnings.append("CSV file contains headers but 0 data rows.")

    if malformed_records:
        warnings.append(
            f"Skipped {len(malformed_records)} malformed CSV row(s) with mismatched columns."
        )

    return df.copy(), malformed_records, warnings


def _load_jsonl_lines(
    text: str,
) -> tuple[pd.DataFrame, list[dict[str, Any]], list[str]]:
    """Parse newline-delimited JSON records line-by-line."""
    records: list[dict[str, Any]] = []
    malformed_records: list[dict[str, Any]] = []
    warnings: list[str] = []

    for idx, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            malformed_records.append(
                {
                    "line_number": idx,
                    "raw": stripped[:200],
                    "error": f"Invalid JSON: {exc.msg}",
                }
            )
            continue

        if isinstance(obj, dict):
            records.append(obj)
        else:
            malformed_records.append(
                {
                    "line_number": idx,
                    "raw": stripped[:200],
                    "error": f"Expected JSON object, got {type(obj).__name__}",
                }
            )

    if not records and malformed_records:
        raise MalformedFileError(
            f"All {len(malformed_records)} record(s) in JSONL file are malformed."
        )

    if not records:
        warnings.append("JSONL file contains 0 valid records.")
        return pd.DataFrame(), malformed_records, warnings

    if malformed_records:
        warnings.append(
            f"Skipped {len(malformed_records)} malformed JSONL line(s)."
        )

    df = pd.DataFrame(records)
    return df.copy(), malformed_records, warnings


def _load_json(
    text: str,
) -> tuple[pd.DataFrame, str, list[dict[str, Any]], list[str]]:
    """Parse standard JSON, with automatic fallback to JSONL if appropriate."""
    malformed_records: list[dict[str, Any]] = []
    warnings: list[str] = []

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        # Many news datasets (e.g., HuffPost) use a .json extension for JSONL.
        try:
            df_jsonl, jl_malformed, jl_warnings = _load_jsonl_lines(text)
            if not df_jsonl.empty or jl_warnings:
                warnings.append(
                    "File has .json extension but contains JSON Lines; parsed as JSONL."
                )
                warnings.extend(jl_warnings)
                return df_jsonl, "jsonl", jl_malformed, warnings
        except MalformedFileError:
            pass
        raise MalformedFileError(f"Invalid JSON syntax: {exc.msg}") from exc

    if isinstance(parsed, list):
        if len(parsed) == 0:
            warnings.append("JSON array is empty (0 records).")
            return pd.DataFrame(), "json", malformed_records, warnings

        dict_records: list[dict[str, Any]] = []
        for idx, item in enumerate(parsed, start=1):
            if isinstance(item, dict):
                dict_records.append(item)
            else:
                malformed_records.append(
                    {
                        "line_number": idx,
                        "raw": str(item)[:200],
                        "error": f"Expected JSON object in array, got {type(item).__name__}",
                    }
                )

        if not dict_records:
            raise MalformedFileError(
                "JSON array contains no object records (expected list of JSON objects)."
            )
        if malformed_records:
            warnings.append(
                f"Skipped {len(malformed_records)} non-object item(s) in JSON array."
            )
        return pd.DataFrame(dict_records), "json", malformed_records, warnings

    if isinstance(parsed, dict):
        if len(parsed) == 0:
            warnings.append("JSON object is empty (0 records).")
            return pd.DataFrame(), "json", malformed_records, warnings

        for key in JSON_CONTAINER_KEYS:
            if key in parsed and isinstance(parsed[key], list):
                nested = parsed[key]
                if len(nested) == 0:
                    warnings.append(f"JSON container '{key}' is empty (0 records).")
                    return pd.DataFrame(), "json", malformed_records, warnings
                dict_records = [item for item in nested if isinstance(item, dict)]
                skipped = len(nested) - len(dict_records)
                if skipped:
                    warnings.append(
                        f"Skipped {skipped} non-object item(s) inside '{key}'."
                    )
                if not dict_records:
                    raise MalformedFileError(
                        f"JSON container '{key}' contains no valid object records."
                    )
                warnings.append(f"Extracted records from top-level key '{key}'.")
                return pd.DataFrame(dict_records), "json", malformed_records, warnings

        warnings.append("Top-level JSON object treated as a single article record.")
        return pd.DataFrame([parsed]), "json", malformed_records, warnings

    raise MalformedFileError(
        f"Unsupported JSON root type '{type(parsed).__name__}'; expected array or object."
    )


def _is_gkg_21_candidate(
    filename: str,
    text: str,
    dataset_format: Optional[str],
) -> bool:
    """Determine whether an input should be parsed as GDELT GKG 2.1."""
    if dataset_format == "gkg_2_1":
        return True
    if dataset_format == "generic":
        return False

    lower_name = filename.lower()
    ext = Path(lower_name).suffix
    if ext in {".gkg", ".tsv"} or ".gkg." in lower_name:
        return True

    if ext in {".csv", ".txt"}:
        for line in text.splitlines():
            if line.strip():
                fields = line.rstrip("\r\n").split("\t")
                return looks_like_gkg_header(fields) or looks_like_gkg_data_row(fields)
    return False


def _load_gkg_21(text: str) -> tuple[pd.DataFrame, list[dict[str, Any]], list[str]]:
    """Parse tab-separated GDELT GKG 2.1 data with or without header rows."""
    _ensure_csv_field_size_limit()
    malformed_records: list[dict[str, Any]] = []
    warnings: list[str] = []
    expected_cols = len(GKG_21_COLUMNS)

    reader = csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE)
    non_empty_rows: list[tuple[int, list[str]]] = []
    try:
        for row in reader:
            if not row or (len(row) == 1 and row[0].strip() == ""):
                continue
            non_empty_rows.append((reader.line_num, row))
    except csv.Error as exc:
        raise MalformedFileError(f"Failed to parse GKG 2.1 TSV row: {exc}") from exc

    if not non_empty_rows:
        raise EmptyDatasetError("GKG 2.1 file contains no records.")

    first_line_num, first_row = non_empty_rows[0]
    if looks_like_gkg_header(first_row):
        if len(first_row) != expected_cols:
            raise MalformedFileError(
                f"GKG 2.1 header row at line {first_line_num} has {len(first_row)} column(s); "
                f"official GKG 2.1 specification requires {expected_cols} tab-delimited columns."
            )
        headers = [
            GKG_21_HEADER_ALIASES.get(col.strip().lower(), col.strip())
            for col in first_row
        ]
        data_rows = non_empty_rows[1:]
        warnings.append("Detected header row in GKG 2.1 file; mapped to official GKG 2.1 field names.")
    else:
        headers = list(GKG_21_COLUMNS)
        data_rows = non_empty_rows

    if not data_rows:
        df_empty = pd.DataFrame(columns=headers, dtype=object)
        warnings.append("GKG 2.1 file contains headers but 0 data rows.")
        return df_empty, malformed_records, warnings

    valid_rows: list[list[Any]] = []
    for line_num, row in data_rows:
        if len(row) != expected_cols:
            malformed_records.append(
                {
                    "line_number": line_num,
                    "raw": "\t".join(row)[:200],
                    "error": (
                        f"Expected {expected_cols} tab-delimited GKG 2.1 fields, "
                        f"got {len(row)}"
                    ),
                }
            )
            continue
        valid_rows.append([None if cell == "" else cell for cell in row])

    if not valid_rows and malformed_records:
        sample_err = malformed_records[0]["error"]
        raise MalformedFileError(
            f"All {len(malformed_records)} record(s) failed GKG 2.1 structure validation "
            f"(first error: {sample_err}). Verify the file is tab-separated with 27 GKG 2.1 columns."
        )

    if malformed_records:
        warnings.append(
            f"Skipped {len(malformed_records)} malformed GKG 2.1 row(s) with unexpected field counts."
        )

    df = pd.DataFrame(valid_rows, columns=headers, dtype=object)
    return df.copy(), malformed_records, warnings


def load_dataset(
    source: Union[str, Path, BinaryIO, io.BytesIO, io.StringIO],
    filename: Optional[str] = None,
    *,
    dataset_format: Optional[str] = None,
) -> LoadResult:
    """Load a CSV, JSON, JSONL, or GDELT GKG 2.1 dataset into a DataFrame with metadata.

    Preserves raw input without imposing arbitrary row limits.
    """
    raw_bytes, resolved_name = _read_raw_bytes(source, filename=filename)
    detect_file_format(resolved_name, dataset_format=dataset_format)

    payload_bytes, inner_name, compression = _unwrap_compressed_bytes(
        raw_bytes, resolved_name, dataset_format=dataset_format
    )
    declared_format = detect_file_format(inner_name, dataset_format=dataset_format)
    text, encoding = _decode_bytes(payload_bytes)

    logger.info(
        "Loading dataset '%s' (inner='%s', declared_format=%s, compression=%s, encoding=%s, size_bytes=%d)",
        resolved_name,
        inner_name,
        declared_format,
        compression or "none",
        encoding,
        len(raw_bytes),
    )

    if _is_gkg_21_candidate(inner_name, text, dataset_format):
        df, malformed_records, warnings = _load_gkg_21(text)
        actual_format = "gkg_2_1"
        schema_hint = "gkg_2_1"
    elif declared_format == "csv":
        df, malformed_records, warnings = _load_csv(text)
        actual_format = "csv"
        schema_hint = "generic"
    elif declared_format == "jsonl":
        df, malformed_records, warnings = _load_jsonl_lines(text)
        actual_format = "jsonl"
        schema_hint = "generic"
    elif declared_format == "json":
        df, actual_format, malformed_records, warnings = _load_json(text)
        schema_hint = "generic"
    elif declared_format == "tsv":
        df, malformed_records, warnings = _load_gkg_21(text)
        actual_format = "gkg_2_1"
        schema_hint = "gkg_2_1"
    else:
        raise UnsupportedFileFormatError(
            f"Unsupported inner format '{declared_format}' for '{resolved_name}'."
        )

    raw_count = len(df)
    logger.info(
        "Loaded '%s' as %s: %d record(s), %d column(s), %d malformed record(s)",
        resolved_name,
        actual_format,
        raw_count,
        len(df.columns),
        len(malformed_records),
    )

    return LoadResult(
        df=df,
        source_name=resolved_name,
        file_format=actual_format,
        encoding=encoding,
        raw_record_count=raw_count,
        malformed_records=malformed_records,
        warnings=warnings,
        metadata={
            "declared_format": declared_format,
            "inner_filename": inner_name,
            "compression": compression,
            "schema_hint": schema_hint,
            "size_bytes": len(raw_bytes),
            "columns": [str(col) for col in df.columns],
        },
    )
