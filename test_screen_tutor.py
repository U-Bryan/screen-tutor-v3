"""Unit tests for Screen Tutor v3: SymPy sandbox, smart routing, streaming helpers, config, snip."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image

import config
import main as app_main
import snip
import solver
import verifier


class TestSymPyVerifier(unittest.TestCase):
    def test_exact_nested_exponent_verified(self) -> None:
        code = """
x = Symbol('x', positive=True)
orig = (x**Rational(1, 2) / (1 / x**Rational(1, 3)))**Rational(1, 4)
FINAL_EXPR = simplify(orig)
CHECK_PASSED = verify_equiv(orig, FINAL_EXPR)
"""
        res = verifier.run_sympy_verification(code)
        self.assertTrue(res.ok, res.error)
        self.assertTrue(res.check_passed)
        self.assertEqual(res.final_str, "x**(5/24)")

    def test_wrong_answer_caught(self) -> None:
        code = """
x = Symbol('x', positive=True)
orig = (x**Rational(1, 2) / (1 / x**Rational(1, 3)))**Rational(1, 4)
FINAL_EXPR = x**Rational(1, 24)
CHECK_PASSED = verify_equiv(orig, FINAL_EXPR)
"""
        res = verifier.run_sympy_verification(code)
        self.assertTrue(res.ok, res.error)
        self.assertFalse(res.check_passed)

    def test_sandbox_blocks_unsafe(self) -> None:
        for snippet in (
            "import os\nos.system('echo hi')",
            "open('x.txt').read()",
            "__import__('subprocess')",
            "().__class__.__base__.__subclasses__()",
        ):
            self.assertIsNotNone(verifier.validate_sympy_code(snippet))
            res = verifier.run_sympy_verification(snippet)
            self.assertFalse(res.ok)

    def test_timeout_kills_loop(self) -> None:
        res = verifier.run_sympy_verification("while True:\n    pass", timeout=1.0)
        self.assertFalse(res.ok)
        self.assertIn("timed out", res.error.lower())


class TestModesAndRouting(unittest.TestCase):
    def test_all_six_modes_present(self) -> None:
        self.assertEqual(solver.MODE_ORDER, ["solve", "explain", "ocr", "debug", "translate", "summarize"])
        self.assertEqual([m for m, _ in snip.OVERLAY_MODES], solver.MODE_ORDER)

    def test_default_provider_is_fast_gpt54_mini(self) -> None:
        self.assertEqual(config.DEFAULT_CONFIG["provider"], "openai_mini")
        self.assertEqual(solver.PROVIDERS["openai_mini"]["model"], "gpt-5.4-mini")

    def test_json_repair_and_human_latex(self) -> None:
        raw = r'{"transcription_latex": "\frac{1}{2}", "needs_sympy": true, "sympy_code": "FINAL_EXPR = 1", "final_answer_latex": "\frac{1}{2}", "steps_markdown": "Ok"}'
        parsed = solver.parse_solver_json(raw)
        self.assertEqual(parsed["transcription_latex"], r"\frac{1}{2}")
        self.assertEqual(
            solver._format_sympy_human_latex(r"\left[ \left\{ x : 4, \  y : 2\right\}\right]", "[{x: 4, y: 2}]"),
            r"x = 4, \  y = 2",
        )

    def test_extract_mistral_list_content(self) -> None:
        chunks = [
            {"type": "thinking", "thinking": [{"type": "text", "text": "hidden"}]},
            {"type": "text", "text": "visible"},
        ]
        self.assertEqual(solver.extract_text_from_content(chunks), "visible")

    def test_dpapi_config_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            config.save_config({"provider": "openai_mini", "keys": {"openai": "sk-abc"}}, config_path=p)
            self.assertNotIn("sk-abc", p.read_text(encoding="utf-8"))
            loaded = config.load_config(config_path=p)
            self.assertEqual(loaded["keys"]["openai"], "sk-abc")

    def test_parse_hotkey_and_crop_prep(self) -> None:
        self.assertIsNotNone(app_main.parse_hotkey("Ctrl+Shift+Space"))
        self.assertIsNone(app_main.parse_hotkey("Ctrl+BadKey"))

        tiny = Image.new("RGB", (180, 90), (20, 20, 26))
        prep = snip.prepare_image_for_ocr(tiny, max_dim=2560)
        self.assertEqual(prep.size, (180 * 3 + 2 * snip.SMALL_CROP_PADDING, 90 * 3 + 2 * snip.SMALL_CROP_PADDING))
        self.assertEqual(prep.getpixel((2, 2)), (20, 20, 26))


if __name__ == "__main__":
    unittest.main()
