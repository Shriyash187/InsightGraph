"""Automated GDELT GKG 2.1 manifest parser and integrity-verified downloader.

Uses official GDELT v2 manifest files (`lastupdate.txt` and `masterfilelist.txt`)
to discover exact GKG 2.1 `.gkg.csv.zip` URLs, verify size/MD5/ZIP integrity,
handle retries/timeouts safely, skip valid existing files, and write structured
download reports without ever auto-downloading on import.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Union
from urllib.parse import urlparse

import pandas as pd

from modules.logging_config import get_logger, setup_logging
from modules.storage import compute_file_md5, ensure_storage_dirs, make_run_id

logger = get_logger(__name__)

LASTUPDATE_URL = "https://data.gdeltproject.org/gdeltv2/lastupdate.txt"
MASTERFILELIST_URL = "https://data.gdeltproject.org/gdeltv2/masterfilelist.txt"

_GKG_FILENAME_RE = re.compile(r"^(\d{14})\.gkg\.csv\.zip$", re.IGNORECASE)
_MD5_HEX_RE = re.compile(r"^[0-9a-fA-F]{32}$")

HttpFetcher = Callable[[str, float], bytes]


@dataclass(frozen=True)
class ManifestEntry:
    """A single GDELT GKG 2.1 batch entry parsed from an official manifest."""

    batch_id: str
    batch_timestamp_utc: pd.Timestamp
    size_bytes: int
    md5: str
    url: str
    filename: str


@dataclass
class BatchDownloadResult:
    """Outcome for a single GKG batch download attempt."""

    batch_id: str
    url: str
    destination: Optional[Path]
    status: str  # "downloaded", "skipped_existing", "failed"
    attempts: int = 0
    size_bytes: int = 0
    md5_expected: str = ""
    md5_actual: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "url": self.url,
            "destination": str(self.destination) if self.destination else None,
            "status": self.status,
            "attempts": self.attempts,
            "size_bytes": self.size_bytes,
            "md5_expected": self.md5_expected,
            "md5_actual": self.md5_actual,
            "error": self.error,
        }


@dataclass
class DownloadReport:
    """Structured summary of a multi-batch download run."""

    run_id: str
    manifest_source: str
    requested_count: int
    downloaded_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    malformed_manifest_lines: int = 0
    report_path: Optional[Path] = None
    results: list[BatchDownloadResult] = field(default_factory=list)
    started_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    finished_at_utc: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "manifest_source": self.manifest_source,
            "requested_count": self.requested_count,
            "downloaded_count": self.downloaded_count,
            "skipped_count": self.skipped_count,
            "failed_count": self.failed_count,
            "malformed_manifest_lines": self.malformed_manifest_lines,
            "report_path": str(self.report_path) if self.report_path else None,
            "started_at_utc": self.started_at_utc,
            "finished_at_utc": self.finished_at_utc,
            "results": [r.to_dict() for r in self.results],
        }


def default_http_get(url: str, timeout_seconds: float = 30.0) -> bytes:
    """Fetch raw bytes from an HTTP/HTTPS URL using standard-library urllib."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "InsightGraph/3.0 (GDELT GKG 2.1 Pipeline)"},
    )
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        return resp.read()


def parse_manifest_lines(
    lines: Iterable[str],
    *,
    gkg_only: bool = True,
) -> tuple[list[ManifestEntry], int]:
    """Parse GDELT manifest lines (`<size> <md5> <url>`) into sorted ManifestEntry objects.

    Filters strictly for official `<YYYYMMDDHHMMSS>.gkg.csv.zip` files when `gkg_only=True`
    so unrelated `.export.CSV.zip` and `.mentions.CSV.zip` files are excluded.
    """
    entries_by_id: dict[str, ManifestEntry] = {}
    malformed = 0

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 3:
            malformed += 1
            continue
        size_str, md5_str, url = parts
        if not size_str.isdigit() or not _MD5_HEX_RE.match(md5_str):
            malformed += 1
            continue

        parsed_url = urlparse(url)
        if parsed_url.scheme.lower() not in ("http", "https") or not parsed_url.netloc:
            malformed += 1
            continue

        filename = Path(parsed_url.path).name
        match = _GKG_FILENAME_RE.match(filename)
        if not match:
            if gkg_only:
                continue
            batch_match = re.match(r"^(\d{14})\.", filename)
            if not batch_match:
                continue
            batch_id = batch_match.group(1)
        else:
            batch_id = match.group(1)

        batch_ts = pd.to_datetime(batch_id, format="%Y%m%d%H%M%S", utc=True, errors="coerce")
        if pd.isna(batch_ts):
            malformed += 1
            continue

        entries_by_id[batch_id] = ManifestEntry(
            batch_id=batch_id,
            batch_timestamp_utc=batch_ts,
            size_bytes=int(size_str),
            md5=md5_str.lower(),
            url=url,
            filename=filename,
        )

    entries = sorted(entries_by_id.values(), key=lambda e: e.batch_timestamp_utc)
    return entries, malformed


def fetch_manifest_entries(
    manifest_source: str | Path = LASTUPDATE_URL,
    *,
    timeout_seconds: float = 30.0,
    http_get: Optional[HttpFetcher] = None,
) -> tuple[list[ManifestEntry], int]:
    """Load and parse GKG 2.1 entries from an official manifest URL or local manifest file."""
    source_str = str(manifest_source).strip()
    if source_str.lower().startswith(("http://", "https://")):
        fetcher = http_get or default_http_get
        raw_bytes = fetcher(source_str, timeout_seconds)
        text = raw_bytes.decode("utf-8", errors="replace")
        return parse_manifest_lines(text.splitlines(), gkg_only=True)

    path = Path(source_str)
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"Manifest file not found: {path}")
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        return parse_manifest_lines(fh, gkg_only=True)


def _coerce_utc_ts(value: Optional[Any], *, end_of_day_if_date_only: bool = False) -> Optional[pd.Timestamp]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    ts = pd.to_datetime(value, utc=True, errors="coerce")
    if pd.isna(ts):
        raise ValueError(f"Invalid date/time filter value: {value!r}")
    if end_of_day_if_date_only and isinstance(value, str) and len(value.strip()) <= 10:
        ts = ts + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
    return ts


def select_manifest_batches(
    entries: Iterable[ManifestEntry],
    *,
    recent_n: Optional[int] = None,
    start_time: Optional[Any] = None,
    end_time: Optional[Any] = None,
) -> list[ManifestEntry]:
    """Filter and slice manifest entries by UTC date/time range and/or recent count."""
    selected = sorted(entries, key=lambda e: e.batch_timestamp_utc)
    start_ts = _coerce_utc_ts(start_time)
    end_ts = _coerce_utc_ts(end_time, end_of_day_if_date_only=True)

    if start_ts is not None:
        selected = [e for e in selected if e.batch_timestamp_utc >= start_ts]
    if end_ts is not None:
        selected = [e for e in selected if e.batch_timestamp_utc <= end_ts]

    if recent_n is not None:
        if recent_n <= 0:
            return []
        selected = selected[-recent_n:]

    return selected


def verify_downloaded_file(
    file_path: Union[str, Path],
    entry: ManifestEntry,
) -> tuple[bool, Optional[str], Optional[str]]:
    """Verify file existence, manifest byte size, MD5 digest, and ZIP container integrity.

    Returns (is_valid, actual_md5, failure_reason).
    """
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        return False, None, "File does not exist."

    actual_size = path.stat().st_size
    if actual_size == 0:
        return False, None, "File is empty (0 bytes)."
    if entry.size_bytes > 0 and actual_size != entry.size_bytes:
        return (
            False,
            None,
            f"Size mismatch: expected {entry.size_bytes} bytes, got {actual_size} bytes.",
        )

    actual_md5 = compute_file_md5(path)
    if entry.md5 and actual_md5.lower() != entry.md5.lower():
        return (
            False,
            actual_md5,
            f"MD5 mismatch: expected {entry.md5.lower()}, got {actual_md5.lower()}.",
        )

    if path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = [n for n in zf.namelist() if not n.endswith("/")]
                if not names:
                    return False, actual_md5, "ZIP archive contains no data files."
                bad_member = zf.testzip()
                if bad_member is not None:
                    return False, actual_md5, f"Corrupted ZIP member: {bad_member}"
        except zipfile.BadZipFile as exc:
            return False, actual_md5, f"Invalid ZIP archive: {exc}"

    return True, actual_md5, None


def download_gkg_batches(
    *,
    manifest_source: str | Path = LASTUPDATE_URL,
    output_dir: Union[str, Path] = "data",
    recent_n: Optional[int] = None,
    start_time: Optional[Any] = None,
    end_time: Optional[Any] = None,
    max_retries: int = 3,
    backoff_seconds: float = 1.0,
    timeout_seconds: float = 30.0,
    overwrite_invalid: bool = True,
    http_get: Optional[HttpFetcher] = None,
) -> DownloadReport:
    """Discover and download GDELT GKG 2.1 batches from an official manifest.

    Validates downloaded archives against manifest byte size, MD5 checksum, and
    ZIP integrity, skips valid existing files in `data/raw/`, retries transient
    failures, and writes a structured download report to `data/reports/`.
    """
    dirs = ensure_storage_dirs(output_dir)
    setup_logging(log_file=dirs["reports"] / "etl.log")
    run_id = make_run_id()
    fetcher = http_get or default_http_get

    entries, malformed_lines = fetch_manifest_entries(
        manifest_source,
        timeout_seconds=timeout_seconds,
        http_get=fetcher,
    )
    selected = select_manifest_batches(
        entries,
        recent_n=recent_n,
        start_time=start_time,
        end_time=end_time,
    )

    report = DownloadReport(
        run_id=run_id,
        manifest_source=str(manifest_source),
        requested_count=len(selected),
        malformed_manifest_lines=malformed_lines,
    )

    logger.info(
        "Starting GKG download run '%s' from '%s': %d batch(es) selected (%d malformed manifest lines)",
        run_id,
        manifest_source,
        len(selected),
        malformed_lines,
    )

    for entry in selected:
        dest = dirs["raw"] / entry.filename

        if dest.exists():
            ok, existing_md5, reason = verify_downloaded_file(dest, entry)
            if ok:
                logger.info("Skipping already-downloaded valid batch '%s' (%s)", entry.batch_id, dest)
                report.skipped_count += 1
                report.results.append(
                    BatchDownloadResult(
                        batch_id=entry.batch_id,
                        url=entry.url,
                        destination=dest,
                        status="skipped_existing",
                        attempts=0,
                        size_bytes=dest.stat().st_size,
                        md5_expected=entry.md5,
                        md5_actual=existing_md5,
                    )
                )
                continue
            if not overwrite_invalid:
                report.failed_count += 1
                report.results.append(
                    BatchDownloadResult(
                        batch_id=entry.batch_id,
                        url=entry.url,
                        destination=dest,
                        status="failed",
                        attempts=0,
                        md5_expected=entry.md5,
                        md5_actual=existing_md5,
                        error=f"Existing file failed integrity check: {reason}",
                    )
                )
                continue
            logger.warning("Existing file '%s' failed integrity check (%s); re-downloading.", dest, reason)

        last_error: Optional[str] = None
        last_md5: Optional[str] = None
        succeeded = False
        attempts = 0
        total_attempts = max(1, max_retries)

        for attempt in range(1, total_attempts + 1):
            attempts = attempt
            tmp_path = dirs["raw"] / f"{entry.filename}.{uuid.uuid4().hex[:6]}.part"
            try:
                payload = fetcher(entry.url, timeout_seconds)
                if not payload:
                    raise ValueError("Received empty response body (0 bytes).")
                tmp_path.write_bytes(payload)

                ok, actual_md5, reason = verify_downloaded_file(tmp_path, entry)
                last_md5 = actual_md5
                if not ok:
                    raise ValueError(reason or "Integrity verification failed.")

                os.replace(tmp_path, dest)
                succeeded = True
                break
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                last_error = str(exc)
                logger.warning(
                    "Download attempt %d/%d failed for batch '%s' (%s): %s",
                    attempt,
                    total_attempts,
                    entry.batch_id,
                    entry.url,
                    last_error,
                )
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
                if attempt < total_attempts and backoff_seconds > 0:
                    time.sleep(backoff_seconds * attempt)

        if succeeded:
            report.downloaded_count += 1
            report.results.append(
                BatchDownloadResult(
                    batch_id=entry.batch_id,
                    url=entry.url,
                    destination=dest,
                    status="downloaded",
                    attempts=attempts,
                    size_bytes=dest.stat().st_size,
                    md5_expected=entry.md5,
                    md5_actual=last_md5,
                )
            )
        else:
            report.failed_count += 1
            report.results.append(
                BatchDownloadResult(
                    batch_id=entry.batch_id,
                    url=entry.url,
                    destination=None,
                    status="failed",
                    attempts=attempts,
                    md5_expected=entry.md5,
                    md5_actual=last_md5,
                    error=last_error,
                )
            )

    report.finished_at_utc = datetime.now(timezone.utc).isoformat()
    report_path = dirs["reports"] / f"download_{run_id}.json"
    report_path.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    report.report_path = report_path

    logger.info(
        "Finished GKG download run '%s': downloaded=%d, skipped=%d, failed=%d",
        run_id,
        report.downloaded_count,
        report.skipped_count,
        report.failed_count,
    )
    return report


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download official GDELT GKG 2.1 batches from manifest URLs or local manifests."
    )
    parser.add_argument(
        "--manifest",
        default=LASTUPDATE_URL,
        help="Manifest URL (lastupdate.txt / masterfilelist.txt) or local manifest file path.",
    )
    parser.add_argument(
        "--output-dir",
        default="data",
        help="Root storage directory (downloads raw zips into <output-dir>/raw/).",
    )
    parser.add_argument(
        "--recent",
        type=int,
        default=None,
        help="Download the N most recent GKG 2.1 batches from the manifest.",
    )
    parser.add_argument(
        "--start",
        default=None,
        help="Optional UTC start date/timestamp (e.g. '2026-12-10' or '2026-12-10T00:00:00Z').",
    )
    parser.add_argument(
        "--end",
        default=None,
        help="Optional UTC end date/timestamp.",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="Maximum download attempts per batch.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="HTTP request timeout in seconds.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_cli_parser()
    args = parser.parse_args(argv)
    report = download_gkg_batches(
        manifest_source=args.manifest,
        output_dir=args.output_dir,
        recent_n=args.recent,
        start_time=args.start,
        end_time=args.end,
        max_retries=args.retries,
        timeout_seconds=args.timeout,
    )
    print(json.dumps(report.to_dict(), indent=2))
    return 0 if report.failed_count == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
