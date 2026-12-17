"""LLM-assisted semantic header matching for the PDF extraction pipeline."""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any, Sequence


def load_local_env(path: Path = Path(".env")) -> None:
    """Load simple KEY=VALUE entries without overwriting process variables."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def _chat_completions_url(endpoint: str) -> str:
    endpoint = endpoint.rstrip("/")
    if endpoint.endswith("/chat/completions"):
        return endpoint
    if not endpoint.endswith("/v1"):
        endpoint += "/v1"
    return endpoint + "/chat/completions"


def _grok_settings() -> tuple[str, str, str]:
    load_local_env()
    api_key = os.getenv("GROK_API_KEY", "").strip()
    endpoint = os.getenv("GROK_ENDPOINT", "https://api.x.ai").strip()
    # Keep the documented 1M-context model as the default; deployments can
    # override this when GROK_MODEL_NAME is explicitly configured.
    model = os.getenv("GROK_MODEL_NAME", "grok-4.3").strip() or "grok-4.3"
    if not api_key:
        raise RuntimeError("GROK_API_KEY is not configured in .env")
    return api_key, endpoint, model


def _parse_json_content(content: str) -> dict[str, Any]:
    content = content.strip()
    if content.startswith("```"):
        content = content.removeprefix("```json").removeprefix("```")
        content = content.removesuffix("```").strip()
    parsed = json.loads(content)
    if not isinstance(parsed, dict):
        raise RuntimeError("Grok returned JSON with an unexpected top-level type")
    return parsed


def request_grok_json(user_content: Any) -> dict[str, Any]:
    """Call Grok with structured output and retry transient API failures."""
    api_key, endpoint, model = _grok_settings()

    try:
        import requests  # type: ignore
    except ImportError as exc:
        raise RuntimeError("LLM matching requires: python -m pip install requests") from exc

    body = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "Return only precise JSON that follows the user's requested schema.",
            },
            {"role": "user", "content": user_content},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0,
    }
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = requests.post(
                _chat_completions_url(endpoint),
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=body,
                timeout=120,
            )
            if response.status_code == 429 or response.status_code >= 500:
                response.raise_for_status()
            if response.status_code >= 400:
                raise RuntimeError(
                    f"Grok API returned HTTP {response.status_code}: {response.text[:300]}"
                )
            content = response.json()["choices"][0]["message"]["content"]
            return _parse_json_content(content)
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2**attempt)
    raise RuntimeError(f"Grok request failed after 3 attempts: {last_error}") from last_error


def map_columns_with_grok(headers: Sequence[str], targets: Sequence[str]) -> list[tuple[str, int]]:
    """Map business field names to table headers using Grok structured JSON."""
    prompt = {
        "task": "Map every requested business field to exactly one PDF table header.",
        "rules": [
            "Use meaning, abbreviations, and common document terminology.",
            "Never invent a header.",
            "Return JSON only in the form: {\"mapping\": {\"target\": \"header\"}}.",
        ],
        "requested_fields": list(targets),
        "available_headers": list(headers),
    }
    mapping = request_grok_json(json.dumps(prompt)).get("mapping", {})
    if not isinstance(mapping, dict):
        raise RuntimeError("Grok returned an invalid column mapping")
    indexes = {header: index for index, header in enumerate(headers)}
    selected: list[tuple[str, int]] = []
    used: set[int] = set()
    for target in targets:
        header = mapping.get(target)
        if header not in indexes or indexes[header] in used:
            raise RuntimeError(f"Grok could not safely map requested column: {target}")
        index = indexes[header]
        used.add(index)
        selected.append((target, index))
    return selected


def extract_tables_from_page_image(image_bytes: bytes, page_number: int) -> list[list[list[str]]]:
    """Extract table cell grids from one scanned PDF page using the same Grok key."""
    encoded = base64.b64encode(image_bytes).decode("ascii")
    instruction = {
        "task": "Transcribe every visible table on this PDF page into cell grids.",
        "page": page_number,
        "rules": [
            "Copy text exactly; do not calculate, summarize, or invent values.",
            "Keep the header as the first row of each table.",
            "Use an empty string for blank cells.",
            "Return {\"tables\": [{\"rows\": [[\"cell\"]]}]} and nothing else.",
            "If no table is visible, return {\"tables\": []}.",
        ],
    }
    content = [
        {"type": "text", "text": json.dumps(instruction)},
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{encoded}", "detail": "high"},
        },
    ]
    raw_tables = request_grok_json(content).get("tables", [])
    if not isinstance(raw_tables, list):
        raise RuntimeError("Grok returned an invalid tables payload")
    tables: list[list[list[str]]] = []
    for raw_table in raw_tables:
        rows = raw_table.get("rows") if isinstance(raw_table, dict) else None
        if not isinstance(rows, list) or not rows:
            continue
        validated: list[list[str]] = []
        for row in rows:
            if not isinstance(row, list):
                raise RuntimeError("Grok returned a table row that is not a list")
            validated.append(["" if cell is None else str(cell) for cell in row])
        tables.append(validated)
    return tables
