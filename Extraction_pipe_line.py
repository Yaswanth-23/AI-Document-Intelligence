"""Extract dynamic or targeted columns from tables in PDF files.

The PDF dependency is imported lazily so the transformation helpers can be
tested without installing third-party packages.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import time
import zipfile
from uuid import uuid4
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable, Sequence


SOURCE_METADATA_FIELDS = {"_page", "_table", "_strategy"}


class ExtractionError(RuntimeError):
    """Raised when a PDF cannot be converted into useful table data."""


def clean_cell(value: Any) -> str:
    """Convert a PDF cell to a compact, single-line string."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def normalize_header(value: Any) -> str:
    """Normalize headers for tolerant matching."""
    return "".join(character for character in clean_cell(value).casefold() if character.isalnum())


def header_tokens(value: Any) -> list[str]:
    """Return Unicode word tokens for boundary-aware short-name matching."""
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", clean_cell(value)).replace("_", " ")
    return [token for token in re.findall(r"\w+", text.casefold()) if token]


def similarity(left: str, right: str) -> float:
    """Score exact, contained, and slightly misspelled header names."""
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if min(len(left), len(right)) >= 5 and (left in right or right in left):
        return min(len(left), len(right)) / max(len(left), len(right)) * 0.2 + 0.8
    return SequenceMatcher(None, left, right).ratio()


def make_unique_headers(values: Sequence[Any]) -> list[str]:
    headers: list[str] = []
    counts: dict[str, int] = {}
    for index, value in enumerate(values, start=1):
        base = clean_cell(value) or f"column_{index}"
        key = base.casefold()
        counts[key] = counts.get(key, 0) + 1
        headers.append(base if counts[key] == 1 else f"{base}_{counts[key]}")
    return headers


def header_score(row: Sequence[Any], targets: Sequence[str] | None) -> float:
    cells = [normalize_header(cell) for cell in row]
    nonempty = [cell for cell in cells if cell]
    if not nonempty:
        return -1.0
    if not targets:
        # Headers tend to be dense, textual, and contain unique labels. Density
        # prevents a document title spanning one cell from beating the real
        # multi-column header directly below it.
        alpha = sum(any(char.isalpha() for char in cell) for cell in nonempty)
        density = len(nonempty) / max(len(cells), 1)
        breadth = min(len(nonempty) / 3, 1)
        uniqueness = len(set(nonempty)) / len(nonempty)
        return density * 1.2 + breadth * 0.5 + uniqueness * 0.2 + alpha / len(nonempty) * 0.3
    normalized_targets = [normalize_header(target) for target in targets]
    return sum(
        max((similarity(target, cell) for cell in nonempty), default=0)
        for target in normalized_targets
    ) / len(normalized_targets)


def find_header_index(
    rows: Sequence[Sequence[Any]], targets: Sequence[str] | None, scan_rows: int = 8
) -> int:
    """Find the most likely header row near the beginning of a table."""
    candidates = rows[: max(1, scan_rows)]
    if not candidates:
        raise ExtractionError("The detected table is empty.")
    # Prefer structurally plausible multi-column rows. This prevents a title
    # mentioning one requested field from being chosen over the real header.
    plausible: list[int] = []
    for index, row in enumerate(candidates):
        cells = [normalize_header(cell) for cell in row]
        nonempty = [cell for cell in cells if cell]
        density = len(nonempty) / max(len(cells), 1)
        uniqueness = len(set(nonempty)) / len(nonempty) if nonempty else 0
        if len(nonempty) >= 2 and density >= 0.5 and uniqueness >= 0.5:
            plausible.append(index)
    if plausible:
        def structural_score(index: int) -> float:
            row = candidates[index]
            values = [clean_cell(cell) for cell in row]
            nonempty_values = [value for value in values if value]
            density = len(nonempty_values) / max(len(values), 1)
            label_ratio = sum(any(char.isalpha() for char in value) and not any(char.isdigit() for char in value) for value in nonempty_values) / len(nonempty_values)

            following = rows[index + 1 : index + 5]
            consistency_scores: list[float] = []
            for column in range(len(values)):
                kinds: list[str] = []
                for following_row in following:
                    value = clean_cell(following_row[column] if column < len(following_row) else "")
                    if not value:
                        continue
                    if re.fullmatch(r"[$€£₹]?[-+]?\d[\d,.:/% -]*", value):
                        kinds.append("numeric")
                    elif any(char.isdigit() for char in value):
                        kinds.append("mixed")
                    else:
                        kinds.append("text")
                if kinds:
                    consistency_scores.append(max(kinds.count(kind) for kind in set(kinds)) / len(kinds))
            consistency = sum(consistency_scores) / len(consistency_scores) if consistency_scores else 0
            all_years = bool(nonempty_values) and all(
                re.fullmatch(r"(?:19|20)\d{2}", value) for value in nonempty_values
            )
            score = density * 0.2 + label_ratio * 0.3 + consistency * 0.7 - index * 0.03
            if all_years:
                score += 1.0
            return score

        plausible_with_data = [index for index in plausible if index < len(rows) - 1]
        if plausible_with_data:
            return max(plausible_with_data, key=structural_score)
        return plausible[0]
    return max(range(len(candidates)), key=lambda i: header_score(candidates[i], targets))


def match_columns(
    headers: Sequence[str], targets: Sequence[str] | None, threshold: float = 0.72
) -> list[tuple[str, int]]:
    """Return output-name/index pairs for requested headers."""
    if not targets:
        return [(header, index) for index, header in enumerate(headers)]

    normalized_headers = [normalize_header(header) for header in headers]
    result: list[tuple[str, int]] = []
    missing: list[str] = []
    used: set[int] = set()
    for target in targets:
        normalized_target = normalize_header(target)
        exact_indexes = [
            index for index, header in enumerate(normalized_headers) if normalized_target == header
        ]
        exact_index = next((index for index in exact_indexes if index not in used), None)
        if exact_index is not None:
            used.add(exact_index)
            result.append((target, exact_index))
            continue
        target_words = header_tokens(target)
        scores = []
        for header, normalized in zip(headers, normalized_headers):
            header_words = header_tokens(header)
            token_match = (
                len(target_words) == 1 and target_words[0] in header_words
            )
            scores.append(0.96 if token_match else similarity(normalized_target, normalized))
        index = max(range(len(scores)), key=scores.__getitem__) if scores else -1
        required_score = max(threshold, 0.90) if len(normalized_target) < 5 else threshold
        ranked = sorted(scores, reverse=True)
        ambiguous = len(ranked) > 1 and ranked[0] >= required_score and ranked[0] - ranked[1] < 0.08
        if index < 0 or scores[index] < required_score or index in used or ambiguous:
            missing.append(target)
            continue
        used.add(index)
        result.append((target, index))
    if missing:
        raise ExtractionError(
            "Could not match column(s): "
            + ", ".join(missing)
            + ". Available headers: "
            + ", ".join(headers)
        )
    return result


def table_to_records(
    rows: Sequence[Sequence[Any]],
    targets: Sequence[str] | None = None,
    header_scan_rows: int = 8,
    match_threshold: float = 0.72,
    use_llm: bool = False,
) -> list[dict[str, str]]:
    """Convert one raw PDF table into dictionaries."""
    if not rows:
        return []
    header_index = find_header_index(rows, None if use_llm else targets, header_scan_rows)
    headers = make_unique_headers(rows[header_index])
    try:
        selected = match_columns(headers, targets, match_threshold)
    except ExtractionError:
        if not use_llm or not targets:
            raise
        try:
            from llm_column_mapper import map_columns_with_grok

            selected = map_columns_with_grok(headers, targets)
        except Exception as exc:
            raise ExtractionError(f"Semantic column matching failed: {exc}") from exc
    normalized_headers = [normalize_header(header) for header in headers]
    records: list[dict[str, str]] = []
    for raw_row in rows[header_index + 1 :]:
        row = [clean_cell(cell) for cell in raw_row]
        row += [""] * (len(headers) - len(row))
        # Ignore blank lines and repeated page headers.
        if not any(row) or [normalize_header(cell) for cell in row[: len(headers)]] == normalized_headers:
            continue
        records.append({name: row[index] if index < len(row) else "" for name, index in selected})
    return records


@dataclass(frozen=True)
class ExtractedTable:
    page: int
    table: int
    rows: list[dict[str, str]]
    strategy: str = "native-lines"


@dataclass(frozen=True)
class ExtractedImage:
    page: int
    image: int
    filename: str
    data: bytes


def parse_pages(specification: str | None, total_pages: int) -> list[int]:
    """Parse page expressions such as '1,3-5' into zero-based indexes."""
    if not specification:
        return list(range(total_pages))
    pages: set[int] = set()
    for part in specification.split(","):
        part = part.strip()
        try:
            if "-" in part:
                start, end = (int(value) for value in part.split("-", 1))
                if start < 1 or start > end or end > total_pages:
                    raise ValueError
                pages.update(range(start - 1, end))
            else:
                page = int(part)
                if page < 1 or page > total_pages:
                    raise ValueError
                pages.add(page - 1)
        except ValueError as exc:
            raise ExtractionError(f"Invalid page selection: {part!r}") from exc
    if not pages:
        raise ExtractionError(f"Pages must be between 1 and {total_pages}.")
    return sorted(pages)


def _safe_image_name(name: str, page_number: int, image_number: int) -> str:
    source = Path(clean_cell(name)).name
    stem = Path(source).stem or f"image_{image_number}"
    suffix = Path(source).suffix or ".bin"
    cleaned_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("._-")
    cleaned_suffix = re.sub(r"[^A-Za-z0-9.]+", "", suffix)
    if not cleaned_suffix.startswith("."):
        cleaned_suffix = "." + cleaned_suffix
    return f"page_{page_number:03d}_{cleaned_stem or f'image_{image_number}'}{cleaned_suffix}"


def extract_pdf_images(pdf_path: Path, pages: str | None = None) -> list[ExtractedImage]:
    """Extract embedded image streams from a PDF."""
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError as exc:
        raise ExtractionError(
            "Image extraction requires pypdf. Install dependencies with: "
            "python -m pip install -r requirements.txt"
        ) from exc

    if not pdf_path.is_file():
        raise ExtractionError(f"PDF not found: {pdf_path}")

    reader = PdfReader(pdf_path)
    selected_pages = parse_pages(pages, len(reader.pages))
    images: list[ExtractedImage] = []
    used_names: set[str] = set()
    for page_index in selected_pages:
        page = reader.pages[page_index]
        for image_number, image_file in enumerate(page.images, start=1):
            name = _safe_image_name(image_file.name, page_index + 1, image_number)
            if name in used_names:
                stem = Path(name).stem
                suffix = Path(name).suffix
                name = f"{stem}_{image_number}{suffix}"
            used_names.add(name)
            images.append(
                ExtractedImage(
                    page=page_index + 1,
                    image=image_number,
                    filename=name,
                    data=image_file.data,
                )
            )
    return images


def extract_pdf(
    pdf_path: Path,
    targets: Sequence[str] | None = None,
    pages: str | None = None,
    header_scan_rows: int = 8,
    match_threshold: float = 0.72,
    use_llm: bool = False,
    vision_fallback: bool = False,
    vision_max_pages: int = 10,
    diagnostics: list[str] | None = None,
) -> list[ExtractedTable]:
    """Extract every usable table using native and optional vision strategies."""
    try:
        import pdfplumber  # type: ignore
    except ImportError as exc:
        raise ExtractionError(
            "pdfplumber is required. Install dependencies with: "
            "python -m pip install -r requirements.txt"
        ) from exc

    if not pdf_path.is_file():
        raise ExtractionError(f"PDF not found: {pdf_path}")
    extracted: list[ExtractedTable] = []
    extraction_errors: list[str] = []
    settings = [
        ("native-lines", {}),
        (
            "native-text",
            {
                "vertical_strategy": "text",
                "horizontal_strategy": "text",
                "intersection_tolerance": 8,
                "snap_tolerance": 4,
            },
        ),
    ]
    with pdfplumber.open(pdf_path) as pdf:
        selected_pages = parse_pages(pages, len(pdf.pages))
        pages_with_tables: set[int] = set()
        for page_index in selected_pages:
            page = pdf.pages[page_index]
            page_results: list[ExtractedTable] = []

            def content_tokens(candidate: ExtractedTable) -> set[str]:
                return {
                    normalize_header(value)
                    for record in candidate.rows[:25]
                    for value in record.values()
                    if normalize_header(value)
                }

            def schema(candidate: ExtractedTable) -> tuple[str, ...]:
                return tuple(
                    normalize_header(header)
                    for header in candidate.rows[0].keys()
                    if header not in SOURCE_METADATA_FIELDS
                ) if candidate.rows else ()

            for strategy, table_settings in settings:
                try:
                    tables: list[list[list[Any]]] = page.extract_tables(
                        table_settings=table_settings
                    )
                except Exception as exc:
                    extraction_errors.append(
                        f"Page {page_index + 1}, {strategy}: table detection failed: {exc}"
                    )
                    continue
                strategy_results: list[ExtractedTable] = []
                for table_index, table in enumerate(tables, start=1):
                    try:
                        records = table_to_records(
                            table, targets, header_scan_rows, match_threshold, use_llm
                        )
                    except ExtractionError as exc:
                        extraction_errors.append(
                            f"Page {page_index + 1}, {strategy}, table {table_index}: {exc}"
                        )
                        continue
                    if records:
                        candidate = ExtractedTable(page_index + 1, table_index, records, strategy)
                        candidate_tokens = content_tokens(candidate)
                        duplicate = False
                        # Deduplicate only across extraction strategies. Two
                        # separate tables returned by the same strategy may
                        # legitimately contain identical rows.
                        all_existing = page_results
                        for existing_index, existing in enumerate(all_existing):
                            if schema(candidate) != schema(existing):
                                continue
                            existing_tokens = content_tokens(existing)
                            smaller = min(len(candidate_tokens), len(existing_tokens))
                            if smaller and len(candidate_tokens & existing_tokens) / smaller >= 0.85:
                                duplicate = True
                                if len(candidate.rows) > len(existing.rows):
                                    if existing_index < len(page_results):
                                        page_results[existing_index] = candidate
                                    else:
                                        strategy_results[existing_index - len(page_results)] = candidate
                                break
                        if not duplicate:
                            strategy_results.append(candidate)
                if strategy_results:
                    page_results.extend(strategy_results)
            if page_results:
                extracted.extend(page_results)
                pages_with_tables.add(page_index)

        missing_pages = [index for index in selected_pages if index not in pages_with_tables]
        if vision_fallback and missing_pages:
            if len(missing_pages) > vision_max_pages:
                raise ExtractionError(
                    f"Vision fallback would process {len(missing_pages)} pages; "
                    f"the configured limit is {vision_max_pages}. Select fewer pages."
                )
            try:
                from llm_column_mapper import extract_tables_from_page_image
            except Exception as exc:
                raise ExtractionError(f"Could not initialize Grok vision fallback: {exc}") from exc

            for page_index in missing_pages:
                try:
                    image = pdf.pages[page_index].to_image(resolution=150).original
                    image_stream = io.BytesIO()
                    image.save(image_stream, format="PNG")
                    vision_tables = extract_tables_from_page_image(
                        image_stream.getvalue(), page_index + 1
                    )
                except Exception as exc:
                    extraction_errors.append(f"Page {page_index + 1}, grok-vision: {exc}")
                    continue
                for table_index, table in enumerate(vision_tables, start=1):
                    try:
                        records = table_to_records(
                            table, targets, header_scan_rows, match_threshold, use_llm
                        )
                    except ExtractionError as exc:
                        extraction_errors.append(
                            f"Page {page_index + 1}, grok-vision, table {table_index}: {exc}"
                        )
                        continue
                    if records:
                        extracted.append(
                            ExtractedTable(page_index + 1, table_index, records, "grok-vision")
                        )
    if not extracted:
        detail = " containing the requested columns" if targets else ""
        cause = f" Last issue: {extraction_errors[-1]}" if extraction_errors else ""
        raise ExtractionError(f"No usable tables{detail} were found in the PDF.{cause}")
    if diagnostics is not None:
        diagnostics.extend(extraction_errors)
    return extracted


def flatten_tables(
    tables: Iterable[ExtractedTable], include_source: bool, include_strategy: bool = False
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for extracted in tables:
        for row in extracted.rows:
            source: dict[str, Any] = {}
            if include_source:
                source = {"_page": extracted.page, "_table": extracted.table}
                if include_strategy:
                    source["_strategy"] = extracted.strategy
            records.append({**row, **source})
    return records


SCHEMA_TOKEN_ALIASES = {
    "amt": "amount",
    "cust": "customer",
    "desc": "description",
    "dt": "date",
    "inv": "invoice",
    "no": "number",
    "num": "number",
    "qty": "quantity",
}


def schema_key(header: str) -> str:
    tokens = header_tokens(header.replace("#", " number "))
    return "".join(SCHEMA_TOKEN_ALIASES.get(token, token) for token in tokens)


def reconcile_record_headers(
    records: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Merge equivalent header aliases into first-seen canonical columns."""
    canonical: list[str] = []
    mapping: dict[str, str] = {}
    merges = 0
    business_fields = list(
        dict.fromkeys(
            field
            for record in records
            for field in record
            if field not in SOURCE_METADATA_FIELDS
        )
    )

    for field in business_fields:
        key = schema_key(field)
        best_field: str | None = None
        best_score = 0.0
        second_score = 0.0
        for candidate in canonical:
            score = similarity(key, schema_key(candidate))
            if score > best_score:
                second_score = best_score
                best_score = score
                best_field = candidate
            elif score > second_score:
                second_score = score

        coexists = bool(
            best_field
            and any(
                clean_cell(record.get(field, ""))
                and clean_cell(record.get(best_field, ""))
                for record in records
            )
        )
        if (
            best_field is not None
            and not coexists
            and best_score >= 0.88
            and (best_score == 1.0 or best_score - second_score >= 0.08)
        ):
            mapping[field] = best_field
            merges += 1
        else:
            mapping[field] = field
            canonical.append(field)

    reconciled: list[dict[str, Any]] = []
    for record in records:
        converted: dict[str, Any] = {
            field: record[field] for field in SOURCE_METADATA_FIELDS if field in record
        }
        for field, value in record.items():
            if field in SOURCE_METADATA_FIELDS:
                continue
            destination = mapping[field]
            if destination not in converted or not clean_cell(converted[destination]):
                converted[destination] = value
        reconciled.append(converted)
    return reconciled, merges


def fieldnames_for(records: Sequence[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(key for record in records for key in record))


def records_to_bytes(records: Sequence[dict[str, Any]], suffix: str) -> bytes:
    """Serialize records for CLI files or browser downloads."""
    suffix = suffix.casefold()
    if not suffix.startswith("."):
        suffix = "." + suffix
    if suffix == ".csv":
        stream = io.StringIO(newline="")
        fields = fieldnames_for(records)
        writer = csv.writer(stream)
        writer.writerow([_spreadsheet_safe_value(field) for field in fields])
        for record in records:
            writer.writerow([_spreadsheet_safe_value(record.get(field, "")) for field in fields])
        return stream.getvalue().encode("utf-8-sig")
    elif suffix == ".json":
        return json.dumps(records, ensure_ascii=False, indent=2).encode("utf-8")
    elif suffix == ".xlsx":
        try:
            from openpyxl import Workbook  # type: ignore
        except ImportError as exc:
            raise ExtractionError("Excel output requires: python -m pip install openpyxl") from exc
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Extracted Data"
        fields = fieldnames_for(records)
        sheet.append([_spreadsheet_safe_value(field) for field in fields])
        for record in records:
            safe_record = _spreadsheet_safe_record(record)
            sheet.append([safe_record.get(field, "") for field in fields])
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        stream = io.BytesIO()
        workbook.save(stream)
        return stream.getvalue()
    else:
        raise ExtractionError("Output extension must be .csv, .json, or .xlsx.")


def images_to_zip_bytes(images: Sequence[ExtractedImage]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for image in images:
            archive.writestr(image.filename, image.data)
    return stream.getvalue()


def _spreadsheet_safe_record(record: dict[str, Any]) -> dict[str, Any]:
    """Prevent extracted text from becoming a spreadsheet formula."""
    safe: dict[str, Any] = {}
    for key, value in record.items():
        safe[key] = _spreadsheet_safe_value(value)
    return safe


def _spreadsheet_safe_value(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    value = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", value)
    stripped = value.lstrip()
    if not stripped:
        return value
    numeric_signed_value = re.fullmatch(
        r"[+-](?:[$€£₹])?\d[\d,.]*(?:\s*%)?", stripped
    )
    if stripped.startswith(("=", "@")) or (
        stripped.startswith(("+", "-")) and numeric_signed_value is None
    ):
        return "'" + value
    return value


def atomic_write_bytes(output_path: Path, contents: bytes) -> None:
    """Replace a file atomically using a unique temporary sibling."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f".{output_path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_bytes(contents)
        temporary.replace(output_path)
    finally:
        temporary.unlink(missing_ok=True)


def write_output(records: Sequence[dict[str, Any]], output_path: Path) -> None:
    atomic_write_bytes(output_path, records_to_bytes(records, output_path.suffix))


@dataclass(frozen=True)
class PipelineConfig:
    """Configuration shared by the CLI, UI, and programmatic API."""

    target_columns: tuple[str, ...] | None = None
    pages: str | None = None
    header_scan_rows: int = 8
    match_threshold: float = 0.72
    semantic_columns: bool = False
    vision_fallback: bool = False
    vision_max_pages: int = 10
    include_source: bool = False
    include_strategy: bool = True
    extract_images: bool = False
    reconcile_schema: bool = True
    deduplicate_rows: bool = False
    drop_empty_rows: bool = True

    def validate(self) -> None:
        if not 0 <= self.match_threshold <= 1:
            raise ExtractionError("Match threshold must be between 0 and 1.")
        if self.header_scan_rows < 1:
            raise ExtractionError("Header scan rows must be at least 1.")
        if self.vision_max_pages < 1:
            raise ExtractionError("Vision page limit must be at least 1.")
        if self.target_columns is not None:
            cleaned = [clean_cell(column) for column in self.target_columns]
            normalized = [normalize_header(column) for column in cleaned]
            if not cleaned or any(not column for column in cleaned) or any(not value for value in normalized):
                raise ExtractionError("Target column names cannot be empty.")
            if len(normalized) != len(set(normalized)):
                raise ExtractionError("Target column names must be unique.")


@dataclass(frozen=True)
class PipelineStageReport:
    name: str
    status: str
    duration_ms: float
    detail: str


@dataclass
class PipelineResult:
    """Structured data plus traceable diagnostics from a pipeline run."""

    document: str
    records: list[dict[str, Any]]
    tables: list[ExtractedTable]
    images: list[ExtractedImage]
    columns: list[str]
    warnings: list[str]
    stages: list[PipelineStageReport]
    duration_ms: float

    @property
    def row_count(self) -> int:
        return len(self.records)

    @property
    def table_count(self) -> int:
        return len(self.tables)

    @property
    def image_count(self) -> int:
        return len(self.images)

    @property
    def page_count(self) -> int:
        return len({table.page for table in self.tables})

    @property
    def strategies(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for table in self.tables:
            counts[table.strategy] = counts.get(table.strategy, 0) + 1
        return counts

    def to_bytes(self, output_format: str) -> bytes:
        return records_to_bytes(self.records, output_format)

    def images_to_zip(self) -> bytes:
        return images_to_zip_bytes(self.images)

    def summary(self) -> dict[str, Any]:
        return {
            "document": self.document,
            "rows": self.row_count,
            "columns": len(self.columns),
            "images": self.image_count,
            "pages_with_data": self.page_count,
            "tables": self.table_count,
            "strategies": self.strategies,
            "warnings": self.warnings,
            "duration_ms": round(self.duration_ms, 2),
        }


class DynamicExtractionPipeline:
    """Run validation, extraction, transformation, and quality checks."""

    def __init__(self, config: PipelineConfig | None = None):
        self.config = config or PipelineConfig()

    @staticmethod
    def _stage(
        reports: list[PipelineStageReport], name: str, started: float, detail: str
    ) -> None:
        reports.append(
            PipelineStageReport(name, "completed", (time.perf_counter() - started) * 1000, detail)
        )

    def run(self, pdf_path: Path | str) -> PipelineResult:
        total_started = time.perf_counter()
        stages: list[PipelineStageReport] = []
        warnings: list[str] = []
        path = Path(pdf_path)

        started = time.perf_counter()
        self.config.validate()
        if not path.is_file():
            raise ExtractionError(f"PDF not found: {path}")
        with path.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise ExtractionError(f"Input is not a valid PDF file: {path}")
        self._stage(stages, "validate", started, "PDF signature and pipeline options validated")

        started = time.perf_counter()
        extraction_diagnostics: list[str] = []
        try:
            tables = extract_pdf(
                path,
                targets=self.config.target_columns,
                pages=self.config.pages,
                header_scan_rows=self.config.header_scan_rows,
                match_threshold=self.config.match_threshold,
                use_llm=self.config.semantic_columns,
                vision_fallback=self.config.vision_fallback,
                vision_max_pages=self.config.vision_max_pages,
                diagnostics=extraction_diagnostics,
            )
        except ExtractionError as exc:
            if not self.config.extract_images:
                raise
            tables = []
            warnings.append(f"Table extraction skipped: {exc}")
        warnings.extend(extraction_diagnostics)
        strategy_counts: dict[str, int] = {}
        for table in tables:
            strategy_counts[table.strategy] = strategy_counts.get(table.strategy, 0) + 1
        strategy_detail = ", ".join(
            f"{name}: {count}" for name, count in strategy_counts.items()
        )
        self._stage(
            stages,
            "extract",
            started,
            f"{len(tables)} table(s); {strategy_detail or 'no table data'}",
        )

        started = time.perf_counter()
        records = flatten_tables(
            tables,
            include_source=self.config.include_source,
            include_strategy=self.config.include_strategy,
        )
        reconciled_headers = 0
        if self.config.reconcile_schema:
            records, reconciled_headers = reconcile_record_headers(records)
        fields = fieldnames_for(records)
        business_fields = [field for field in fields if field not in SOURCE_METADATA_FIELDS]

        if self.config.drop_empty_rows:
            records = [
                record
                for record in records
                if any(clean_cell(record.get(field, "")) for field in business_fields)
            ]

        removed_duplicates = 0
        if self.config.deduplicate_rows:
            unique: list[dict[str, Any]] = []
            seen: set[tuple[str, ...]] = set()
            for record in records:
                identity = tuple(clean_cell(record.get(field, "")) for field in business_fields)
                if identity in seen:
                    removed_duplicates += 1
                    continue
                seen.add(identity)
                unique.append(record)
            records = unique

        fields = fieldnames_for(records)
        records = [{field: record.get(field, "") for field in fields} for record in records]
        transform_detail = f"{len(records)} row(s), {len(fields)} column(s) aligned"
        if reconciled_headers:
            transform_detail += f"; {reconciled_headers} header alias(es) reconciled"
        if removed_duplicates:
            transform_detail += f"; {removed_duplicates} duplicate(s) removed"
        self._stage(stages, "transform", started, transform_detail)

        started = time.perf_counter()
        for field in [field for field in fields if field not in SOURCE_METADATA_FIELDS]:
            missing = sum(not clean_cell(record.get(field, "")) for record in records)
            if missing:
                warnings.append(
                    f"Column '{field}' is blank in {missing} of {len(records)} row(s)."
                )
        if not records and not self.config.extract_images:
            raise ExtractionError("The pipeline produced no non-empty records.")
        if not records and self.config.extract_images:
            warnings.append("No non-empty table records were produced.")
        self._stage(
            stages,
            "quality",
            started,
            "Quality checks passed" if not warnings else f"Completed with {len(warnings)} warning(s)",
        )

        images: list[ExtractedImage] = []
        if self.config.extract_images:
            started = time.perf_counter()
            images = extract_pdf_images(path, pages=self.config.pages)
            detail = (
                f"{len(images)} embedded image(s) extracted"
                if images
                else "No embedded images found"
            )
            self._stage(stages, "images", started, detail)

        return PipelineResult(
            document=path.name,
            records=records,
            tables=tables,
            images=images,
            columns=fields,
            warnings=warnings,
            stages=stages,
            duration_ms=(time.perf_counter() - total_started) * 1000,
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="input PDF file")
    parser.add_argument("-o", "--output", type=Path, required=True, help=".csv, .json, or .xlsx")
    parser.add_argument(
        "-c", "--columns", nargs="+", help='target headers, e.g. -c "Invoice No" Amount Date'
    )
    parser.add_argument("--pages", help="one-based pages, e.g. 1,3-5 (default: all)")
    parser.add_argument("--header-scan-rows", type=int, default=8)
    parser.add_argument("--match-threshold", type=float, default=0.72)
    parser.add_argument("--include-source", action="store_true", help="add _page and _table columns")
    parser.add_argument(
        "--semantic-columns",
        action="store_true",
        help="use Grok when normal/fuzzy column matching cannot resolve a target",
    )
    parser.add_argument(
        "--vision-fallback",
        action="store_true",
        help="use Grok vision for selected pages where native table extraction finds nothing",
    )
    parser.add_argument(
        "--vision-max-pages",
        type=int,
        default=10,
        help="maximum pages sent to Grok vision in one run (default: 10)",
    )
    parser.add_argument("--deduplicate", action="store_true", help="remove identical data rows")
    parser.add_argument(
        "--no-schema-reconciliation",
        action="store_false",
        dest="reconcile_schema",
        help="keep similar headers from different tables as separate output columns",
    )
    parser.add_argument(
        "--diagnostics", type=Path, help="optional JSON pipeline report path"
    )
    parser.add_argument(
        "--image-output",
        type=Path,
        help="optional .zip path for embedded images extracted from the selected PDF pages",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.output.suffix.casefold() not in {".csv", ".json", ".xlsx"}:
            raise ExtractionError("Output extension must be .csv, .json, or .xlsx.")
        input_path = args.pdf.resolve()
        output_path = args.output.resolve()
        diagnostics_path = args.diagnostics.resolve() if args.diagnostics else None
        image_output_path = args.image_output.resolve() if args.image_output else None
        if output_path == input_path:
            raise ExtractionError("Output path must be different from the input PDF.")
        if diagnostics_path in {input_path, output_path}:
            raise ExtractionError(
                "Diagnostics path must be different from the input and extracted output paths."
            )
        if image_output_path:
            if image_output_path.suffix.casefold() != ".zip":
                raise ExtractionError("Image output path must end with .zip.")
            if image_output_path in {input_path, output_path, diagnostics_path}:
                raise ExtractionError(
                    "Image output path must be different from the input, extracted output, and diagnostics paths."
                )
        config = PipelineConfig(
            target_columns=tuple(args.columns) if args.columns else None,
            pages=args.pages,
            header_scan_rows=args.header_scan_rows,
            match_threshold=args.match_threshold,
            semantic_columns=args.semantic_columns,
            vision_fallback=args.vision_fallback,
            vision_max_pages=args.vision_max_pages,
            include_source=args.include_source,
            include_strategy=args.include_source,
            extract_images=bool(args.image_output),
            reconcile_schema=args.reconcile_schema,
            deduplicate_rows=args.deduplicate,
        )
        result = DynamicExtractionPipeline(config).run(args.pdf)
        write_output(result.records, args.output)
        if args.image_output:
            atomic_write_bytes(args.image_output, result.images_to_zip())
        if args.diagnostics:
            report = {**result.summary(), "stages": [asdict(stage) for stage in result.stages]}
            atomic_write_bytes(
                args.diagnostics,
                json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"),
            )
        print(
            f"Extracted {result.row_count} row(s) from {result.table_count} table(s) "
            f"to {args.output} in {result.duration_ms / 1000:.2f}s"
        )
        if args.image_output:
            print(f"Extracted {result.image_count} image(s) to {args.image_output}")
        for warning in result.warnings:
            print(f"Warning: {warning}", file=sys.stderr)
        return 0
    except (ExtractionError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
