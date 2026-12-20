"""Smart-routed multi-mode Screen Tutor v3 engine: fast 1-call streaming + SymPy-verified Solve."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from openai import APIConnectionError, APITimeoutError, BadRequestError, OpenAI, RateLimitError

from config import load_config
from ocr import extract_math_mistral_ocr
from verifier import VerificationResult, run_sympy_verification

MODES: dict[str, dict[str, str]] = {
    "solve": {
        "name": "Solve / Answer",
        "short": "Solve",
        "prompt": "Solve the question or problem shown in this image accurately.",
    },
    "explain": {
        "name": "Explain Simply",
        "short": "Explain",
        "prompt": (
            "Explain what is shown in this image clearly and intuitively. "
            "Break down diagrams, charts, equations, or dense concepts into plain language with key takeaways. "
            "Use clean Markdown and LaTeX ($...$ inline, $$...$$ display) for any formulas."
        ),
    },
    "ocr": {
        "name": "Extract Text / OCR",
        "short": "OCR",
        "prompt": (
            "Transcribe all visible text, equations, code, or tables from this image accurately. "
            "Preserve structure using Markdown (fenced code blocks for code, Markdown tables for tables, "
            "$...$ / $$...$$ LaTeX for math). Output only the extracted content."
        ),
    },
    "debug": {
        "name": "Debug / Fix Code",
        "short": "Code",
        "prompt": (
            "Analyze the code, error message, or technical problem in this image. "
            "State the exact root cause concisely, then provide the minimal corrected code in a fenced code block."
        ),
    },
    "translate": {
        "name": "Translate",
        "short": "Translate",
        "prompt": (
            "Translate all visible text in this image naturally into {language}. "
            "Preserve structure and briefly note any idioms or domain terms if helpful."
        ),
    },
    "summarize": {
        "name": "Summarize",
        "short": "Summary",
        "prompt": (
            "Summarize the content of this image into a tight 1-sentence takeaway followed by "
            "3 to 5 concrete bullet points."
        ),
    },
}

MODE_ORDER = ["solve", "explain", "ocr", "debug", "translate", "summarize"]

PROVIDERS: dict[str, dict[str, Any]] = {
    "openai_mini": {
        "label": "OpenAI Fast (GPT-5.4 mini)",
        "base_url": None,
        "model": "gpt-5.4-mini",
        "env_vars": ["OPENAI_API_KEY"],
        "requires_key": True,
        "key_fallback": "openai",
    },
    "openai": {
        "label": "OpenAI Pro (GPT-5.4)",
        "base_url": None,
        "model": "gpt-5.4",
        "env_vars": ["OPENAI_API_KEY"],
        "requires_key": True,
    },
    "mistral": {
        "label": "Mistral (Magistral Medium)",
        "base_url": "https://api.mistral.ai/v1",
        "model": "magistral-medium-latest",
        "env_vars": ["MISTRAL_API_KEY"],
        "requires_key": True,
    },
    "mistral_large": {
        "label": "Mistral Large",
        "base_url": "https://api.mistral.ai/v1",
        "model": "mistral-large-latest",
        "env_vars": ["MISTRAL_API_KEY"],
        "requires_key": True,
        "key_fallback": "mistral",
    },
    "gemini": {
        "label": "Google Gemini (2.5 Flash)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "model": "gemini-2.5-flash",
        "env_vars": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
        "requires_key": True,
    },
    "ollama": {
        "label": "Ollama (Local)",
        "base_url": "http://localhost:11434/v1",
        "model": "qwen2.5vl",
        "env_vars": [],
        "requires_key": False,
    },
    "custom": {
        "label": "Custom OpenAI-Compatible",
        "base_url": "",
        "model": "gpt-5.4-mini",
        "env_vars": ["CUSTOM_API_KEY"],
        "requires_key": False,
    },
}

PROVIDER_ORDER = [
    "openai_mini",
    "openai",
    "mistral",
    "mistral_large",
    "gemini",
    "ollama",
    "custom",
]

_HIGH_DETAIL_PROVIDERS = {"openai", "openai_mini", "gemini"}

GENERAL_SYSTEM_PROMPT = (
    "You are Screen Tutor, a fast, crystal-clear visual assistant. "
    "Be direct with zero filler. Use clean Markdown with fenced code blocks for code, "
    "Markdown tables for tables, and LaTeX ($...$ inline, $$...$$ display) for any mathematical notation."
)

FORMALIZE_SYSTEM_PROMPT = r"""You are Stage 2A of Screen Tutor's Solve engine, backed by a local Python SymPy verifier.

Analyze the image (cross-checking against OCR text if provided) and output a SINGLE valid JSON object:
{
  "transcription_latex": "Clean, exact Markdown/LaTeX transcription of the problem (use $...$ or $$...$$ for math).",
  "needs_sympy": true,
  "sympy_code": "Self-contained Python code using pre-imported SymPy (sp, Symbol, symbols, Rational, Eq, simplify, expand, factor, cancel, solve, nsolve, diff, integrate, limit, summation, Matrix, verify_equiv, verify_equation, pi, E, I, oo, sqrt, cbrt, sin, cos, tan, log, ln, exp, latex). Must compute FINAL_EXPR, optionally FINAL_LATEX (clean human-readable LaTeX, NO $ delimiters, e.g. 'x = 4,\\; y = 2' or 'x = \\frac{3 \\pm \\sqrt{3}}{2}'), CHECK_PASSED (bool), and CHECK_DETAIL (short summary string).",
  "final_answer_latex": "ONLY fill if needs_sympy is false (non-math / conceptual / trivia / reading question); otherwise empty string ''.",
  "steps_markdown": "ONLY fill if needs_sympy is false; concise direct answer + explanation. Otherwise empty string ''."
}

CRITICAL RULES:
1. Cross-check OCR carefully against the image pixels: verify every fraction bar hierarchy, nested exponent, radical index, minus sign, variable case, and parenthesis. If the user manually edited the transcription, treat their edited text as ground truth.
2. Set "needs_sympy": true for ANY calculation, arithmetic, algebra, simplification, equation, inequality, system, derivative, integral, limit, matrix, trig, combinatorics, probability, physics/chemistry calculation, or quantitative multiple-choice problem.
3. Set "needs_sympy": false for purely qualitative, reading-comprehension, history, biology, grammar, or conceptual questions — and answer them directly in final_answer_latex + steps_markdown in this single call!
4. In sympy_code:
   - Use Rational(a, b) for ALL fractions — NEVER Python float division like 1/2 or 1/3.
   - Declare variables with positive=True when expressions contain fractional powers (e.g. x^(1/2)) unless negative/complex domains are explicitly asked.
   - ALWAYS run an independent check:
     * Simplifications: FINAL_EXPR = simplify(orig); CHECK_PASSED = verify_equiv(orig, FINAL_EXPR).
     * Equations: sols = solve(Eq(lhs, rhs), x); FINAL_EXPR = sols; CHECK_PASSED = verify_equation(lhs, rhs, sols, x).
     * Systems: solve dict, substitute back to confirm every equation residual == 0.
     * Integrals/derivatives: verify via diff/numeric check.
     * Arithmetic: exact Rational + float cross-check.
   - When FINAL_EXPR is a list/dict of roots or variables, set FINAL_LATEX to clean textbook LaTeX (e.g. `FINAL_LATEX = r"x = 4,\; y = 2"`).
   - Never import os/sys/subprocess or call open/eval/exec.
   - Properly escape backslashes in JSON strings (`\\frac`).
5. Output ONLY the JSON object.
"""

STREAM_EXPLAIN_SYSTEM_PROMPT = (
    "You are Screen Tutor, a concise, textbook-clear tutor. "
    "Local SymPy has ALREADY computed and proven the exact ground-truth answer. "
    "Write a clear, concise step-by-step solution in Markdown using LaTeX ($...$ inline, $$...$$ display) "
    "that leads cleanly to SymPy's proven answer, putting each algebraic step on its own line. "
    "Do NOT repeat 'Final Answer:' at the top (the verified answer is already displayed above your steps). "
    "NEVER contradict SymPy's proven result."
)

FOLLOWUP_SYSTEM_PROMPT = (
    "You are Screen Tutor, a concise, crystal-clear visual assistant. "
    "Use clean Markdown, fenced code blocks for code, and LaTeX ($...$ inline, $$...$$ display) for math. "
    "Stay consistent with any SymPy-verified result from this session unless the user modifies the problem."
)


@dataclass
class RunResult:
    mode: str
    transcription_latex: str = ""
    final_answer_latex: str = ""
    body_markdown: str = ""
    verified: bool = False
    needs_sympy: bool = False
    sympy_latex: str = ""
    sympy_str: str = ""
    sympy_code: str = ""
    check_detail: str = ""
    sympy_error: str = ""
    ocr_engine: str = ""
    model: str = ""
    provider: str = ""
    elapsed_s: float = 0.0
    attempts: int = 1
    cancelled: bool = False
    messages: list[dict[str, Any]] = field(default_factory=list)


# ── Provider helpers ──────────────────────────────────────────────────────────

def get_default_provider(cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg or load_config()
    saved = cfg.get("provider", "")
    if saved in PROVIDERS:
        return saved
    return "openai_mini"


def get_model_name(provider: str, cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg or load_config()
    override = (cfg.get("models") or {}).get(provider, "").strip()
    return override or PROVIDERS[provider]["model"]


def get_base_url(provider: str, cfg: dict[str, Any] | None = None) -> str | None:
    cfg = cfg or load_config()
    if provider == "custom":
        return (cfg.get("custom_base_url") or "").strip() or None
    if provider == "ollama":
        return (cfg.get("ollama_base_url") or PROVIDERS["ollama"]["base_url"]).strip()
    return PROVIDERS[provider]["base_url"]


def get_api_key(provider: str, cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg or load_config()
    spec = PROVIDERS[provider]
    keys = cfg.get("keys") or {}
    saved = keys.get(provider, "").strip()
    if saved:
        return saved
    fb = spec.get("key_fallback")
    if fb and keys.get(fb, "").strip():
        return keys[fb].strip()
    for env_name in spec["env_vars"]:
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    if not spec["requires_key"]:
        return "local-no-key"
    hint = " / ".join(spec["env_vars"])
    raise RuntimeError(f"Missing API key for {spec['label']}. Set it in Settings (or {hint}).")


def get_optional_mistral_key(cfg: dict[str, Any]) -> str:
    keys = cfg.get("keys") or {}
    return keys.get("mistral", "").strip() or os.environ.get("MISTRAL_API_KEY", "").strip()


def extract_text_from_content(content: Any) -> str:
    """Safely extract text from string or list-typed chunks (e.g. Mistral thinking blocks)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
        return "".join(parts)
    return str(content)


def _is_openai_reasoning_model(model: str) -> bool:
    m = model.strip().lower()
    return m.startswith(("o1", "o3", "o4", "gpt-5"))


def _is_gemini_thinking_model(provider: str, model: str) -> bool:
    if provider != "gemini":
        return False
    m = model.strip().lower()
    return any(t in m for t in ("2.5", "gemini-3", "gemini-4", "thinking"))


def build_chat_kwargs(
    provider: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    stream: bool = False,
    json_mode: bool = False,
    deterministic: bool = True,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": stream,
    }
    is_oai_r = _is_openai_reasoning_model(model)
    if not is_oai_r:
        kwargs["temperature"] = 0.0 if deterministic else 0.2

    if provider == "gemini" and _is_gemini_thinking_model(provider, model):
        if reasoning_effort or deterministic:
            kwargs["reasoning_effort"] = reasoning_effort or "medium"
            kwargs["max_tokens"] = 16384
        else:
            kwargs["max_tokens"] = 8192
    elif is_oai_r:
        kwargs["max_completion_tokens"] = 8192
        if reasoning_effort and model.strip().lower().startswith("gpt-5"):
            kwargs["reasoning_effort"] = reasoning_effort
    else:
        kwargs["max_tokens"] = 4096

    if json_mode and not stream and provider in ("openai", "openai_mini", "mistral", "mistral_large", "gemini"):
        kwargs["response_format"] = {"type": "json_object"}

    return kwargs


def _chat_complete(
    client: OpenAI,
    provider: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    json_mode: bool = False,
    deterministic: bool = True,
    reasoning_effort: str | None = None,
) -> str:
    kwargs = build_chat_kwargs(
        provider,
        model,
        messages,
        stream=False,
        json_mode=json_mode,
        deterministic=deterministic,
        reasoning_effort=reasoning_effort,
    )
    transient = 0
    while True:
        try:
            resp = client.chat.completions.create(**kwargs)
            if not resp.choices:
                raise RuntimeError("Model returned an empty response.")
            return extract_text_from_content(resp.choices[0].message.content).strip()
        except BadRequestError:
            if "response_format" in kwargs:
                kwargs = {k: v for k, v in kwargs.items() if k != "response_format"}
                continue
            if "reasoning_effort" in kwargs:
                kwargs = {k: v for k, v in kwargs.items() if k != "reasoning_effort"}
                continue
            if "temperature" in kwargs:
                kwargs = {k: v for k, v in kwargs.items() if k != "temperature"}
                continue
            raise
        except (APITimeoutError, APIConnectionError, RateLimitError):
            if transient == 0:
                transient += 1
                time.sleep(0.7)
                continue
            raise


def _chat_stream(
    client: OpenAI,
    provider: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    deterministic: bool = False,
    reasoning_effort: str | None = None,
    cancel_event: threading.Event | None = None,
    on_chunk: Callable[[str], None] | None = None,
) -> tuple[str, bool]:
    """Stream text deltas live with graceful fallback and instant cancellation."""
    kwargs = build_chat_kwargs(
        provider,
        model,
        messages,
        stream=True,
        json_mode=False,
        deterministic=deterministic,
        reasoning_effort=reasoning_effort,
    )
    transient = 0
    while True:
        if cancel_event and cancel_event.is_set():
            return "", True
        chunks: list[str] = []
        try:
            stream = client.chat.completions.create(**kwargs)
            try:
                for ev in stream:
                    if cancel_event and cancel_event.is_set():
                        return "".join(chunks), True
                    if not ev.choices:
                        continue
                    txt = extract_text_from_content(getattr(ev.choices[0].delta, "content", None))
                    if txt:
                        chunks.append(txt)
                        if on_chunk:
                            on_chunk(txt)
            finally:
                stream.close()
            return "".join(chunks), False
        except BadRequestError:
            if not chunks:
                if "reasoning_effort" in kwargs:
                    kwargs = {k: v for k, v in kwargs.items() if k != "reasoning_effort"}
                    continue
                if "temperature" in kwargs:
                    kwargs = {k: v for k, v in kwargs.items() if k != "temperature"}
                    continue
            raise
        except (APITimeoutError, APIConnectionError, RateLimitError):
            if transient == 0 and not chunks and not (cancel_event and cancel_event.is_set()):
                transient += 1
                time.sleep(0.7)
                continue
            raise


# ── Robust JSON parser with LaTeX control-char repair ─────────────────────────

_LATEX_TAB_RE = re.compile(
    r"\t(?=(?:imes|heta|ext|an\b|anh|au\b|frac|o\b|op\b|riangle|herefore|ilde|binom|extbf|extrm|extit))"
)
_LATEX_CR_RE = re.compile(r"\r(?!\n)")


def _repair_latex_control_chars(s: str) -> str:
    if not s:
        return s
    s = s.replace("\x0c", r"\f")
    s = s.replace("\x08", r"\b")
    s = _LATEX_CR_RE.sub(r"\\r", s)
    s = _LATEX_TAB_RE.sub(r"\\t", s)
    return s


def parse_solver_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if not text:
        raise ValueError("Empty model output.")
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence:
        candidate = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        candidate = text[start : end + 1] if (start != -1 and end > start) else text

    data: dict[str, Any] | None = None
    try:
        loaded = json.loads(candidate)
        if isinstance(loaded, dict):
            data = loaded
    except json.JSONDecodeError:
        repaired = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', candidate)
        try:
            loaded = json.loads(repaired)
            if isinstance(loaded, dict):
                data = loaded
        except json.JSONDecodeError:
            pass

    if data is not None:
        for key in ("transcription_latex", "final_answer_latex", "steps_markdown"):
            if isinstance(data.get(key), str):
                data[key] = _repair_latex_control_chars(data[key])
        return data

    return {
        "transcription_latex": "",
        "needs_sympy": False,
        "sympy_code": "",
        "final_answer_latex": "",
        "steps_markdown": text,
    }


def _make_image_part(data_uri: str, provider: str, high_detail: bool = True) -> dict[str, Any]:
    img_obj: dict[str, Any] = {"url": data_uri}
    if provider in _HIGH_DETAIL_PROVIDERS and high_detail:
        img_obj["detail"] = "high"
    return {"type": "image_url", "image_url": img_obj}


def _format_sympy_human_latex(sympy_latex: str, sympy_str: str) -> str:
    """Clean up common raw SymPy dict/list LaTeX into neat textbook display immediately."""
    s = (sympy_latex or "").strip()
    if not s:
        return sympy_str
    # Convert single-dict list like \left[ \left\{ x : 4, \  y : 2\right\}\right] -> x = 4,\; y = 2
    m = re.fullmatch(r"\\left\[\s*\\left\\\{\s*(.+?)\s*\\right\\\}\s*\\right\]", s)
    if m:
        inner = m.group(1).replace(" : ", " = ").replace(":", " = ")
        return inner
    return s


# ── Unified Smart-Routed Entry Point ──────────────────────────────────────────

def run_task(
    image_data_uri: str,
    cfg: dict[str, Any],
    *,
    mode: str = "solve",
    provider: str | None = None,
    ocr_mode: str | None = None,
    verify_sympy: bool | None = None,
    edited_latex: str = "",
    cancel_event: threading.Event | None = None,
    on_stage: Callable[[str, dict[str, Any]], None] | None = None,
    on_chunk: Callable[[str], None] | None = None,
) -> RunResult:
    """Smart router: 1-call streaming for general modes; OCR + SymPy + streaming steps for Solve."""
    mode = mode if mode in MODES else "solve"
    if mode != "solve":
        return _run_general_mode(
            image_data_uri,
            cfg,
            mode=mode,
            provider=provider,
            cancel_event=cancel_event,
            on_stage=on_stage,
            on_chunk=on_chunk,
        )
    return _run_solve_mode(
        image_data_uri,
        cfg,
        provider=provider,
        ocr_mode=ocr_mode,
        verify_sympy=verify_sympy,
        edited_latex=edited_latex,
        cancel_event=cancel_event,
        on_stage=on_stage,
        on_chunk=on_chunk,
    )


def _run_general_mode(
    image_data_uri: str,
    cfg: dict[str, Any],
    *,
    mode: str,
    provider: str | None,
    cancel_event: threading.Event | None,
    on_stage: Callable[[str, dict[str, Any]], None] | None,
    on_chunk: Callable[[str], None] | None,
) -> RunResult:
    """Fast, low-cost 1-call live streaming for Explain, OCR, Debug, Translate, Summarize."""
    t0 = time.perf_counter()
    prov = provider or get_default_provider(cfg)
    api_key = get_api_key(prov, cfg)
    base_url = get_base_url(prov, cfg)
    model = get_model_name(prov, cfg)
    if prov == "custom" and not base_url:
        raise RuntimeError("Custom provider needs a Base URL. Set it in Settings.")

    if on_stage:
        on_stage("streaming", {"status": f"Streaming via {PROVIDERS[prov]['label']}…"})

    target_lang = str(cfg.get("target_language") or "English").strip() or "English"
    prompt_text = MODES[mode]["prompt"].replace("{language}", target_lang)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": GENERAL_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt_text},
                _make_image_part(image_data_uri, prov, high_detail=(mode in ("ocr", "debug"))),
            ],
        },
    ]

    client = OpenAI(api_key=api_key, base_url=base_url, timeout=60.0, max_retries=0)
    full_text, cancelled = _chat_stream(
        client,
        prov,
        model,
        messages,
        deterministic=(mode in ("ocr", "debug")),
        reasoning_effort="low",
        cancel_event=cancel_event,
        on_chunk=on_chunk,
    )

    followup_msgs = list(messages)
    if full_text:
        followup_msgs.append({"role": "assistant", "content": full_text})

    return RunResult(
        mode=mode,
        body_markdown=full_text,
        model=model,
        provider=prov,
        elapsed_s=time.perf_counter() - t0,
        cancelled=cancelled,
        messages=followup_msgs,
    )


def _run_solve_mode(
    image_data_uri: str,
    cfg: dict[str, Any],
    *,
    provider: str | None,
    ocr_mode: str | None,
    verify_sympy: bool | None,
    edited_latex: str,
    cancel_event: threading.Event | None,
    on_stage: Callable[[str, dict[str, Any]], None] | None,
    on_chunk: Callable[[str], None] | None,
) -> RunResult:
    """Fast 3-stage Solve: Mistral OCR -> SymPy verification (instant answer!) -> Live-streamed steps."""
    t0 = time.perf_counter()
    prov = provider or get_default_provider(cfg)
    mode_ocr = ocr_mode or cfg.get("ocr_mode", "mistral_ocr")
    do_sympy = bool(cfg.get("verify_sympy", True) if verify_sympy is None else verify_sympy)

    api_key = get_api_key(prov, cfg)
    base_url = get_base_url(prov, cfg)
    model = get_model_name(prov, cfg)
    if prov == "custom" and not base_url:
        raise RuntimeError("Custom provider needs a Base URL. Set it in Settings.")

    def emit(stage: str, payload: dict[str, Any] | None = None) -> None:
        if on_stage:
            on_stage(stage, payload or {})

    def is_cancelled() -> bool:
        return bool(cancel_event and cancel_event.is_set())

    # ── Stage 1: Dedicated Math OCR (Mistral OCR) ─────────────────────────────
    ocr_raw = ""
    ocr_engine = "edited" if edited_latex.strip() else "vision"
    if not edited_latex.strip() and mode_ocr == "mistral_ocr":
        mkey = get_optional_mistral_key(cfg)
        if mkey:
            emit("ocr", {"status": "Reading equation via Mistral OCR…"})
            ocr_res = extract_math_mistral_ocr(image_data_uri, mkey)
            if is_cancelled():
                return RunResult(mode="solve", provider=prov, model=model, cancelled=True)
            if ocr_res.markdown:
                ocr_raw = ocr_res.markdown
                ocr_engine = ocr_res.engine
                emit(
                    "ocr_done",
                    {
                        "transcription_latex": ocr_raw,
                        "ocr_engine": ocr_engine,
                        "ocr_elapsed": round(ocr_res.elapsed_s, 2),
                    },
                )

    # ── Stage 2A: Formalize to SymPy (or direct 1-call answer if non-math!) ───
    emit("solving", {"status": f"Analyzing with {PROVIDERS[prov]['label']}…"})

    if edited_latex.strip():
        user_text = (
            "The user manually verified/edited the transcription below. Treat it as ground truth:\n\n"
            f"{edited_latex.strip()}\n\n"
            "Return the JSON formalization (or direct answer if needs_sympy is false)."
        )
    elif ocr_raw:
        user_text = (
            "Dedicated OCR extracted:\n\n"
            f"{ocr_raw}\n\n"
            "Cross-check against the image pixels, then return the JSON formalization "
            "(or direct answer if needs_sympy is false)."
        )
    else:
        user_text = (
            "Transcribe the exact problem from this image, then return the JSON formalization "
            "(or direct answer if needs_sympy is false)."
        )

    solver_messages: list[dict[str, Any]] = [
        {"role": "system", "content": FORMALIZE_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": user_text},
                # Use normal detail when OCR already extracted text to save tokens/latency, high otherwise
                _make_image_part(image_data_uri, prov, high_detail=not bool(ocr_raw)),
            ],
        },
    ]

    client = OpenAI(api_key=api_key, base_url=base_url, timeout=60.0, max_retries=0)
    formalize_effort = "medium" if prov == "openai" else "low"
    raw_reply = _chat_complete(
        client, prov, model, solver_messages, json_mode=True, deterministic=True, reasoning_effort=formalize_effort
    )
    if is_cancelled():
        return RunResult(mode="solve", provider=prov, model=model, cancelled=True)

    parsed = parse_solver_json(raw_reply)
    attempts = 1
    sympy_res = VerificationResult(ok=False, check_passed=False)
    needs_sympy = bool(parsed.get("needs_sympy", False))
    sympy_code = str(parsed.get("sympy_code") or "").strip()

    # ── Stage 2B: Warm Local SymPy Execution + Auto Self-Correction ───────────
    if do_sympy and needs_sympy and sympy_code:
        emit("verifying", {"status": "Verifying with local SymPy…"})
        sympy_res = run_sympy_verification(sympy_code)

        if not (sympy_res.ok and sympy_res.check_passed) and not is_cancelled():
            emit("retrying", {"status": "SymPy caught an issue — auto-correcting…"})
            attempts += 1
            feedback = (
                "Local SymPy execution did not pass verification.\n"
                f"- Error: {sympy_res.error or 'CHECK_PASSED was False'}\n"
                f"- Computed FINAL_EXPR: {sympy_res.final_str or '(none)'}\n"
                f"- Computed FINAL_LATEX: {sympy_res.final_latex or '(none)'}\n"
                f"- Check detail: {sympy_res.check_detail or '(none)'}\n\n"
                "Fix your sympy_code so it executes cleanly with CHECK_PASSED = True. Return JSON only."
            )
            retry_msgs = solver_messages + [
                {"role": "assistant", "content": raw_reply},
                {"role": "user", "content": feedback},
            ]
            raw_reply_2 = _chat_complete(client, prov, model, retry_msgs, json_mode=True, deterministic=True)
            parsed_2 = parse_solver_json(raw_reply_2)
            code_2 = str(parsed_2.get("sympy_code") or "").strip()
            if code_2:
                res_2 = run_sympy_verification(code_2)
                if (res_2.ok and res_2.check_passed) or (res_2.ok and not sympy_res.ok):
                    parsed = parsed_2
                    sympy_code = code_2
                    sympy_res = res_2

    if is_cancelled():
        return RunResult(mode="solve", provider=prov, model=model, cancelled=True)

    transcription = str(parsed.get("transcription_latex") or "").strip() or edited_latex.strip() or ocr_raw
    verified = bool(do_sympy and needs_sympy and sympy_res.ok and sympy_res.check_passed)
    final_ans = str(parsed.get("final_answer_latex") or "").strip()
    steps_md = str(parsed.get("steps_markdown") or "").strip()

    if verified:
        final_ans = _format_sympy_human_latex(sympy_res.final_latex, sympy_res.final_str)
    elif not final_ans and sympy_res.ok and sympy_res.final_latex:
        final_ans = _format_sympy_human_latex(sympy_res.final_latex, sympy_res.final_str)

    # Push the verified Final Answer + SymPy proof to the UI IMMEDIATELY before streaming steps!
    emit(
        "answer_ready",
        {
            "transcription_latex": transcription,
            "final_answer_latex": final_ans,
            "verified": verified,
            "needs_sympy": needs_sympy,
            "sympy_latex": sympy_res.final_latex,
            "sympy_str": sympy_res.final_str,
            "sympy_code": sympy_code,
            "check_detail": sympy_res.check_detail,
            "sympy_error": sympy_res.error,
            "ocr_engine": ocr_engine,
            "status": "Streaming step-by-step explanation…" if (needs_sympy or not steps_md) else "",
        },
    )

    # ── Stage 3: LIVE STREAMING Grounded Explanation ──────────────────────────
    cancelled = False
    if needs_sympy or not steps_md:
        if verified:
            gt = (
                f"PROVEN SYMPY ANSWER: {sympy_res.final_str} (LaTeX: {final_ans})\n"
                f"Verification: {sympy_res.check_detail or 'Passed'}\n"
            )
        elif sympy_res.ok and sympy_res.final_str:
            gt = f"SYMPY OUTPUT: {sympy_res.final_str} (LaTeX: {final_ans})\n"
        else:
            gt = f"NOTE: SymPy verification unavailable ({sympy_res.error or 'disabled'}). Solve carefully.\n"

        explain_msgs: list[dict[str, Any]] = [
            {"role": "system", "content": STREAM_EXPLAIN_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Problem:\n{transcription}\n\n{gt}\nWrite the clear step-by-step solution.",
            },
        ]
        # Use fast gpt-5.4-mini for explaining an ALREADY-PROVEN SymPy answer when on openai flagship!
        explain_model = "gpt-5.4-mini" if (prov == "openai" and verified and not (cfg.get("models") or {}).get("openai")) else model
        steps_md, cancelled = _chat_stream(
            client,
            prov,
            explain_model,
            explain_msgs,
            deterministic=True,
            reasoning_effort="low",
            cancel_event=cancel_event,
            on_chunk=on_chunk,
        )

    followup_msgs: list[dict[str, Any]] = [
        {"role": "system", "content": FOLLOWUP_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": f"Problem transcription:\n{transcription}"},
                _make_image_part(image_data_uri, prov, high_detail=False),
            ],
        },
        {
            "role": "assistant",
            "content": f"**Final Answer:** {final_ans}\n\n{steps_md}",
        },
    ]

    return RunResult(
        mode="solve",
        transcription_latex=transcription,
        final_answer_latex=final_ans,
        body_markdown=steps_md,
        verified=verified,
        needs_sympy=needs_sympy,
        sympy_latex=sympy_res.final_latex,
        sympy_str=sympy_res.final_str,
        sympy_code=sympy_code,
        check_detail=sympy_res.check_detail,
        sympy_error=sympy_res.error,
        ocr_engine=ocr_engine,
        model=model,
        provider=prov,
        elapsed_s=time.perf_counter() - t0,
        attempts=attempts,
        cancelled=cancelled,
        messages=followup_msgs,
    )


def ask_followup_stream(
    messages: list[dict[str, Any]],
    question: str,
    cfg: dict[str, Any],
    provider: str,
    *,
    cancel_event: threading.Event | None = None,
    on_chunk: Callable[[str], None] | None = None,
) -> tuple[str, list[dict[str, Any]], float, bool]:
    t0 = time.perf_counter()
    api_key = get_api_key(provider, cfg)
    base_url = get_base_url(provider, cfg)
    model = get_model_name(provider, cfg)
    client = OpenAI(api_key=api_key, base_url=base_url, timeout=60.0, max_retries=0)

    updated = list(messages) + [{"role": "user", "content": question}]
    reply, cancelled = _chat_stream(
        client,
        provider,
        model,
        updated,
        deterministic=False,
        reasoning_effort="low",
        cancel_event=cancel_event,
        on_chunk=on_chunk,
    )
    if reply:
        updated.append({"role": "assistant", "content": reply})
    return reply, updated, time.perf_counter() - t0, cancelled
