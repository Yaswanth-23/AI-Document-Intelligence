# Dynamic PDF Column Extraction

An end-to-end extraction pipeline for dynamic PDF tables. It can retain every
detected column, select requested business fields, reconcile inconsistent
headers with Grok, and optionally use Grok vision for scanned pages that have
no native table data.

## Pipeline

Every CLI and UI request runs through the same `DynamicExtractionPipeline`:

1. **Validate** — checks the PDF signature, requested pages, and pipeline options.
2. **Extract** — runs ruled-table and borderless-text strategies, removes
   overlapping candidates, and optionally falls back to Grok vision.
3. **Transform** — discovers headers, maps dynamic/targeted columns, aligns
   schemas, cleans cells, attaches source provenance, and optionally removes
   duplicate rows.
4. **Quality** — reports blank-field warnings, strategy usage, table/page counts,
   row counts, and stage timings.

Spreadsheet exports neutralize formula-like text, output files are replaced
atomically, and temporary UI uploads are removed after each run.

## Setup

```powershell
python -m pip install -r requirements.txt
```

Run the test suite:

```powershell
python -m pytest -q
```

## Examples

### Web interface

Start the local UI:

```powershell
streamlit run ui_app.py
```

The interface opens in your browser. Upload a PDF, optionally list target
columns, adjust extraction settings, preview the detected rows, review quality
warnings and stage diagnostics, and download the result as Excel, CSV, or JSON.
Grok features are opt-in and the API key is read privately from `.env`.

### Command line

Extract all detected columns:

```powershell
python Extraction_pipe_line.py invoice.pdf -o all_rows.csv
```

Extract targeted columns and retain their page/table origin:

```powershell
python Extraction_pipe_line.py invoice.pdf -o selected.xlsx `
  --columns "Invoice Number" Date Amount `
  --semantic-columns `
  --include-source
```

Choose pages and JSON output:

```powershell
python Extraction_pipe_line.py report.pdf -o rows.json --pages 1,3-5
```

Run the complete automatic pipeline with provenance, deduplication, and a
machine-readable diagnostics report:

```powershell
python Extraction_pipe_line.py report.pdf -o rows.xlsx `
  --include-source `
  --deduplicate `
  --diagnostics extraction-report.json
```

For scanned pages, explicitly enable the remote vision fallback:

```powershell
python Extraction_pipe_line.py scan.pdf -o rows.xlsx `
  --vision-fallback `
  --vision-max-pages 10
```

Vision fallback sends only selected pages on which native extraction found no
usable table to Grok. Leave it disabled for documents that must remain local.

Use `--match-threshold 0.9` for stricter header matching, or a lower value for
noisy headers. Use `--header-scan-rows 12` when a table has several title rows
before its actual header.

`--semantic-columns` first tries local normalized/fuzzy matching (fast and free),
then uses the Grok configuration in `.env` only when a requested field cannot
be matched safely. The recommended model is `grok-4.3`, which supports a large
context window and structured JSON output. Only `GROK_API_KEY` is used; no
other API credentials are required by this pipeline.

## Python API

```python
from pathlib import Path
from Extraction_pipe_line import DynamicExtractionPipeline, PipelineConfig

pipeline = DynamicExtractionPipeline(
    PipelineConfig(
        target_columns=("Invoice Number", "Date", "Amount"),
        semantic_columns=True,
        include_source=True,
        deduplicate_rows=True,
    )
)
result = pipeline.run(Path("invoice.pdf"))

print(result.summary())
Path("invoice.xlsx").write_bytes(result.to_bytes("xlsx"))
```

The lower-level helpers (`extract_pdf`, `table_to_records`, `flatten_tables`,
and `records_to_bytes`) remain available for custom integrations.
