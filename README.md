# Screen Tutor v3

Fast, general-purpose Windows visual assistant with **6 task modes**, **offline KaTeX rendering** (Edge WebView2), **live token streaming**, and **SymPy-verified math solving**.

## Modes (keys `1`–`6` inside the capture overlay)

1. **Solve** — Smart neuro-symbolic pipeline: dedicated Mistral OCR (optional) → SymPy symbolic & numeric verification (instant proven answer!) → live-streamed step-by-step explanation. Non-math questions answer directly in 1 call.
2. **Explain** — Fast 1-call streaming explanation of diagrams, slides, charts, or concepts.
3. **OCR** — Fast 1-call verbatim extraction of text, tables, code, and formulas.
4. **Code** — Fast 1-call root-cause debugging and minimal fixes.
5. **Translate** — Fast 1-call translation into your chosen target language.
6. **Summary** — Fast 1-call 1-sentence takeaway + 3–5 bullet points.

## Hotkeys

- **`Ctrl+Shift+Space`** — Multi-monitor freeze-frame capture (Enter = full screen, `1`–`6` = switch mode, Esc / Right-click = cancel)
- **`Ctrl+Shift+V`** — Ask from clipboard image
- **`Ctrl+Shift+H`** — Show / hide Screen Tutor

## Build

```bat
cd C:\dev\screen-tutor-v3
.venv\Scripts\activate
python -m unittest -v test_screen_tutor.py
build.bat
```
