"""Streamlit UI for the dynamic PDF column extraction pipeline."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from uuid import uuid4

from Extraction_pipe_line import (
    DynamicExtractionPipeline,
    ExtractionError,
    PipelineConfig,
    PipelineResult,
)


FORMAT_OPTIONS = {
    "Excel workbook (.xlsx)": (
        ".xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    "CSV file (.csv)": (".csv", "text/csv"),
    "JSON file (.json)": (".json", "application/json"),
}


def parse_target_columns(value: str) -> list[str] | None:
    """Parse comma/newline-separated column names while retaining order."""
    columns = [item.strip() for line in value.splitlines() for item in line.split(",")]
    columns = [column for column in columns if column]
    return list(dict.fromkeys(columns)) or None


def safe_stem(filename: str) -> str:
    """Create a filesystem-safe result name from an uploaded filename."""
    stem = Path(filename).stem
    cleaned = "".join(char if char.isalnum() or char in "-_" else "_" for char in stem)
    return cleaned.strip("_-") or "extracted_data"


def stage_upload(contents: bytes) -> Path:
    """Stage an upload under a private runtime directory in this project."""
    runtime_dir = Path(".runtime_uploads")
    runtime_dir.mkdir(exist_ok=True)
    path = runtime_dir / f"{uuid4().hex}.pdf"
    path.write_bytes(contents)
    return path


def run_extraction(
    pdf_bytes: bytes,
    targets: list[str] | None,
    pages: str | None,
    header_scan_rows: int,
    threshold: float,
    semantic_columns: bool,
    vision_fallback: bool,
    include_source: bool,
    deduplicate_rows: bool,
) -> PipelineResult:
    path = stage_upload(pdf_bytes)
    try:
        config = PipelineConfig(
            target_columns=tuple(targets) if targets else None,
            pages=pages,
            header_scan_rows=header_scan_rows,
            match_threshold=threshold,
            semantic_columns=semantic_columns,
            vision_fallback=vision_fallback,
            include_source=include_source,
            include_strategy=include_source,
            deduplicate_rows=deduplicate_rows,
        )
        return DynamicExtractionPipeline(config).run(path)
    finally:
        path.unlink(missing_ok=True)


def apply_theme(st: object) -> None:
    st.markdown(
        """
        <style>
        .stApp { background: linear-gradient(145deg, #f7f9fc 0%, #eef3f9 100%); }
        [data-testid="stAppViewContainer"] .main .block-container * {
            color: #172033 !important;
        }
        [data-testid="stAppViewContainer"] .main .block-container,
        [data-testid="stAppViewContainer"] .main .block-container .stMarkdown,
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stMarkdownContainer"],
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stMarkdownContainer"] p,
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stCaptionContainer"],
        [data-testid="stAppViewContainer"] .main .block-container label,
        [data-testid="stAppViewContainer"] .main .block-container h1,
        [data-testid="stAppViewContainer"] .main .block-container h2,
        [data-testid="stAppViewContainer"] .main .block-container h3,
        [data-testid="stAppViewContainer"] .main .block-container h4,
        [data-testid="stAppViewContainer"] .main .block-container span {
            color: #172033 !important;
        }
        .hero {
            padding: 1.8rem 2rem; border-radius: 20px; color: white;
            background: linear-gradient(120deg, #132a45 0%, #155e75 58%, #0f766e 100%);
            box-shadow: 0 14px 34px rgba(15, 76, 92, .18); margin-bottom: 1.4rem;
        }
        .hero,
        .hero *,
        .hero h1,
        .hero p {
            color: white !important;
        }
        .hero h1 { margin: 0; font-size: 2.1rem; letter-spacing: -.03em; }
        .hero p { margin: .55rem 0 0; color: #d9f2f1 !important; max-width: 720px; }
        .section-title {
            display: inline-block;
            color: #172033 !important;
            background: rgba(255, 255, 255, .94);
            border: 1px solid #d8e1ec;
            border-radius: 10px;
            padding: .35rem .75rem;
            margin: .3rem 0 .85rem;
            box-shadow: 0 8px 20px rgba(23, 32, 51, .08);
            font-size: 1.45rem;
            font-weight: 750;
            line-height: 1.2;
        }
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stTextArea"] textarea,
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stTextInput"] input,
        [data-testid="stAppViewContainer"] .main .block-container [data-baseweb="select"] > div,
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stFileUploader"],
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stFileUploader"] * {
            color: #172033 !important;
            background-color: #ffffff !important;
        }
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stAlert"],
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stAlert"] *,
        [data-testid="stAppViewContainer"] .main .block-container div[role="alert"],
        [data-testid="stAppViewContainer"] .main .block-container div[role="alert"] * {
            color: #172033 !important;
        }
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stExpander"] {
            background: rgba(255, 255, 255, .94);
            border: 1px solid #d8e1ec;
            border-radius: 10px;
            box-shadow: 0 8px 20px rgba(23, 32, 51, .06);
        }
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stExpander"] summary,
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stExpander"] summary *,
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stExpander"] details,
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stExpander"] details * {
            color: #172033 !important;
        }
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stAlert"] {
            background-color: #fff8e1 !important;
            border: 1px solid #d98c00 !important;
            border-radius: 10px;
        }
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stAlert"] svg {
            fill: #8a4b00 !important;
            color: #8a4b00 !important;
        }
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stExpander"] [data-testid="stAlert"],
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stExpander"] [data-testid="stAlert"] *,
        [data-testid="stAppViewContainer"] .main .block-container [data-testid="stExpander"] [data-testid="stAlert"] p,
        [data-testid="stAppViewContainer"] .main .block-container div[role="alert"],
        [data-testid="stAppViewContainer"] .main .block-container div[role="alert"] * {
            color: #3f2600 !important;
        }
        div[data-testid="stMetric"] {
            background: white; padding: .85rem 1rem; border: 1px solid #dce5ed;
            border-radius: 14px;
            box-shadow: 0 8px 20px rgba(23, 32, 51, .07);
        }
        div[data-testid="stMetric"] * {
            color: #172033 !important;
        }
        div[data-testid="stFileUploader"] {
            background: rgba(255,255,255,.72); border-radius: 14px; padding: .4rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def section_title(st: object, text: str) -> None:
    st.markdown(f'<div class="section-title">{text}</div>', unsafe_allow_html=True)


def main() -> None:
    import streamlit as st

    st.set_page_config(
        page_title="Dynamic PDF Extractor",
        page_icon="📄",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    apply_theme(st)

    st.markdown(
        """
        <div class="hero">
          <h1>Dynamic PDF Extractor</h1>
          <p>Upload a PDF, select the business columns you need, preview the
          extracted rows, and download a clean structured dataset.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    with st.sidebar:
        st.header("Extraction settings")
        output_label = st.selectbox("Output format", list(FORMAT_OPTIONS))
        include_source = st.toggle(
            "Include page and table numbers",
            value=True,
            help="Adds _page and _table fields so each record can be traced.",
        )
        semantic_columns = st.toggle(
            "Use Grok semantic matching",
            value=False,
            help="Calls Grok only if local fuzzy matching cannot resolve a requested column.",
        )
        vision_fallback = st.toggle(
            "Grok vision fallback for scanned pages",
            value=False,
            help="Sends only pages with no native table to Grok. This can incur API usage.",
        )
        deduplicate_rows = st.toggle(
            "Remove identical rows",
            value=False,
            help="Compares extracted business values and keeps the first identical row.",
        )
        pages = st.text_input("Pages (optional)", placeholder="Example: 1,3-5")

        with st.expander("Advanced matching"):
            threshold = st.slider("Fuzzy-match threshold", 0.50, 1.00, 0.72, 0.01)
            header_scan_rows = st.number_input(
                "Rows to scan for headers", min_value=1, max_value=30, value=8, step=1
            )

        st.divider()
        grok_configured = bool(os.getenv("GROK_API_KEY"))
        if not grok_configured:
            try:
                from llm_column_mapper import load_local_env

                load_local_env()
                grok_configured = bool(os.getenv("GROK_API_KEY"))
            except OSError:
                grok_configured = False
        if grok_configured:
            st.success("Grok configuration detected", icon="✅")
        else:
            st.info("Add GROK_API_KEY to .env to use semantic matching.")

    left, right = st.columns([1.05, 0.95], gap="large")
    with left:
        section_title(st, "1. Upload document")
        uploaded = st.file_uploader(
            "PDF document", type=["pdf"], label_visibility="collapsed"
        )
        if uploaded:
            size_mb = uploaded.size / (1024 * 1024)
            st.caption(f"{uploaded.name} · {size_mb:.2f} MB")

    with right:
        section_title(st, "2. Choose columns")
        target_text = st.text_area(
            "Target columns",
            placeholder="Invoice number, Customer name, Invoice date, Total amount",
            help="Separate names with commas or new lines. Leave blank to extract every column.",
            height=112,
            label_visibility="collapsed",
        )
        targets = parse_target_columns(target_text)
        if targets:
            st.caption(f"{len(targets)} targeted column(s): " + " · ".join(targets))
        else:
            st.caption("Dynamic mode: every detected column will be retained.")

    if semantic_columns and not targets:
        st.info("Semantic matching is used only when target columns are provided.")
    if vision_fallback:
        st.warning(
            "Vision fallback sends otherwise unreadable PDF pages to Grok. "
            "Leave it off for documents that must remain fully local."
        )

    current_fingerprint = None
    if uploaded is not None:
        settings_signature = repr(
            (
                targets,
                pages.strip(),
                int(header_scan_rows),
                threshold,
                semantic_columns,
                vision_fallback,
                include_source,
                deduplicate_rows,
                output_label,
            )
        ).encode("utf-8")
        current_fingerprint = hashlib.sha256(uploaded.getvalue() + settings_signature).hexdigest()
        previous = st.session_state.get("extraction_result")
        if previous and previous.get("fingerprint") != current_fingerprint:
            st.session_state.pop("extraction_result", None)

    extract_clicked = st.button(
        "Extract data",
        type="primary",
        use_container_width=True,
        disabled=uploaded is None,
    )

    if extract_clicked and uploaded is not None:
        pdf_bytes = uploaded.getvalue()
        if not pdf_bytes.startswith(b"%PDF"):
            st.error("The uploaded file does not appear to be a valid PDF.")
        elif (semantic_columns or vision_fallback) and not grok_configured:
            st.error("A Grok feature is enabled, but GROK_API_KEY is not configured in .env.")
        else:
            try:
                with st.spinner("Detecting tables and extracting columns…"):
                    pipeline_result = run_extraction(
                        pdf_bytes=pdf_bytes,
                        targets=targets,
                        pages=pages.strip() or None,
                        header_scan_rows=int(header_scan_rows),
                        threshold=threshold,
                        semantic_columns=semantic_columns,
                        vision_fallback=vision_fallback,
                        include_source=include_source,
                        deduplicate_rows=deduplicate_rows,
                    )
                suffix, mime = FORMAT_OPTIONS[output_label]
                st.session_state["extraction_result"] = {
                    "fingerprint": current_fingerprint,
                    "records": pipeline_result.records,
                    "tables": pipeline_result.table_count,
                    "pages": pipeline_result.page_count,
                    "columns": pipeline_result.columns,
                    "warnings": pipeline_result.warnings,
                    "stages": pipeline_result.stages,
                    "strategies": pipeline_result.strategies,
                    "duration_ms": pipeline_result.duration_ms,
                    "data": pipeline_result.to_bytes(suffix),
                    "filename": safe_stem(uploaded.name) + "_extracted" + suffix,
                    "mime": mime,
                }
            except (ExtractionError, OSError, ValueError) as exc:
                st.session_state.pop("extraction_result", None)
                st.error(str(exc))
            except Exception as exc:
                st.session_state.pop("extraction_result", None)
                st.error(f"Extraction failed unexpectedly: {exc}")

    result = st.session_state.get("extraction_result")
    if result:
        records = result["records"]
        fields = result["columns"]
        st.divider()
        section_title(st, "3. Review and download")
        metric_1, metric_2, metric_3, metric_4 = st.columns(4)
        metric_1.metric("Extracted rows", f"{len(records):,}")
        metric_2.metric("Detected columns", f"{len(fields):,}")
        metric_3.metric("Source tables", f"{result['tables']:,}")
        metric_4.metric("Runtime", f"{result['duration_ms'] / 1000:.2f}s")

        if result["warnings"]:
            with st.expander(f"Quality warnings ({len(result['warnings'])})", expanded=True):
                for warning in result["warnings"]:
                    st.warning(warning)

        with st.expander("Pipeline diagnostics"):
            st.caption(
                "Extraction strategies: "
                + ", ".join(f"{name} ({count})" for name, count in result["strategies"].items())
            )
            st.dataframe(
                [
                    {
                        "Stage": stage.name,
                        "Status": stage.status,
                        "Duration (ms)": round(stage.duration_ms, 2),
                        "Detail": stage.detail,
                    }
                    for stage in result["stages"]
                ],
                use_container_width=True,
                hide_index=True,
            )

        st.dataframe(records[:500], use_container_width=True, hide_index=True)
        if len(records) > 500:
            st.caption("Preview limited to 500 rows; the download contains all rows.")
        st.download_button(
            "Download extracted data",
            data=result["data"],
            file_name=result["filename"],
            mime=result["mime"],
            type="primary",
            use_container_width=True,
        )


if __name__ == "__main__":
    main()
