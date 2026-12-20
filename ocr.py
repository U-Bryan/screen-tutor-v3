"""Dedicated 2D Math/Document OCR via Mistral OCR API (mistral-ocr-latest)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

MISTRAL_OCR_URL = "https://api.mistral.ai/v1/ocr"
MISTRAL_OCR_MODEL = "mistral-ocr-latest"


@dataclass
class OcrResult:
    markdown: str
    engine: str
    elapsed_s: float
    error: str = ""


def extract_math_mistral_ocr(
    image_data_uri: str,
    api_key: str,
    timeout: float = 15.0,
) -> OcrResult:
    """Call Mistral's dedicated OCR endpoint (~0.5s) to extract exact LaTeX/text."""
    t0 = time.perf_counter()
    if not api_key or not api_key.strip():
        return OcrResult(markdown="", engine="none", elapsed_s=0.0, error="No Mistral API key")

    payload = json.dumps(
        {
            "model": MISTRAL_OCR_MODEL,
            "document": {
                "type": "image_url",
                "image_url": image_data_uri,
            },
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        MISTRAL_OCR_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key.strip()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        pages = data.get("pages") or []
        parts = [str(p.get("markdown") or "").strip() for p in pages if p.get("markdown")]
        md = "\n\n".join(parts).strip()
        return OcrResult(
            markdown=md,
            engine=MISTRAL_OCR_MODEL,
            elapsed_s=time.perf_counter() - t0,
        )
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:240]
        return OcrResult(
            markdown="",
            engine="mistral-ocr-error",
            elapsed_s=time.perf_counter() - t0,
            error=f"HTTP {exc.code}: {body}",
        )
    except Exception as exc:
        return OcrResult(
            markdown="",
            engine="mistral-ocr-error",
            elapsed_s=time.perf_counter() - t0,
            error=str(exc),
        )
