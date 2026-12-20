"""AST-guarded, warm subprocess-isolated local SymPy verification engine."""

from __future__ import annotations

import ast
import atexit
import contextlib
import io
import json
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ALLOWED_IMPORT_ROOTS = frozenset(
    {
        "sympy",
        "math",
        "cmath",
        "fractions",
        "decimal",
        "itertools",
        "functools",
        "statistics",
        "numbers",
    }
)

FORBIDDEN_NAMES = frozenset(
    {
        "__import__",
        "open",
        "exec",
        "eval",
        "compile",
        "input",
        "breakpoint",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "memoryview",
        "exit",
        "quit",
        "help",
    }
)

CREATE_NO_WINDOW = 0x08000000


@dataclass
class VerificationResult:
    ok: bool
    check_passed: bool
    final_latex: str = ""
    final_str: str = ""
    check_detail: str = ""
    stdout: str = ""
    error: str = ""
    elapsed_s: float = 0.0


def validate_sympy_code(code: str) -> str | None:
    """Validate SymPy script AST; returns an error message if unsafe/invalid, else None."""
    if not code or not code.strip():
        return "Empty SymPy script."
    if len(code) > 12_000:
        return "SymPy script exceeds maximum allowed size."

    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return f"SyntaxError at line {exc.lineno}: {exc.msg}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_IMPORT_ROOTS:
                    return f"Disallowed import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.level != 0 or not node.module:
                return "Relative imports are not allowed."
            root = node.module.split(".")[0]
            if root not in ALLOWED_IMPORT_ROOTS:
                return f"Disallowed import: {node.module}"
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES or node.id.startswith("__"):
                return f"Disallowed identifier: {node.id}"
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                return f"Disallowed attribute access: {node.attr}"
    return None


def _safe_import(name: str, globals_: Any = None, locals_: Any = None, fromlist: Any = (), level: int = 0) -> Any:
    if level != 0:
        raise ImportError("Relative imports are not allowed.")
    root = name.split(".")[0]
    if root not in ALLOWED_IMPORT_ROOTS:
        raise ImportError(f"Disallowed module: {name}")
    return __import__(name, globals_, locals_, fromlist, level)


def _execute_in_process(code: str) -> dict[str, Any]:
    err = validate_sympy_code(code)
    if err:
        return {"ok": False, "check_passed": False, "error": err}

    import cmath
    import decimal
    import fractions
    import functools
    import itertools
    import math
    import statistics
    import sympy as sp

    def verify_equiv(expr1: Any, expr2: Any, var_list: list[Any] | None = None) -> bool:
        e1 = sp.sympify(expr1)
        e2 = sp.sympify(expr2)
        try:
            if sp.simplify(e1 - e2) == 0:
                return True
        except Exception:
            pass

        syms = list(var_list) if var_list is not None else sorted(
            (e1.free_symbols | e2.free_symbols), key=lambda s: s.name
        )
        if not syms:
            try:
                v1 = complex(e1.evalf(30))
                v2 = complex(e2.evalf(30))
                return abs(v1 - v2) <= 1e-8 * max(1.0, abs(v1), abs(v2))
            except Exception:
                return False

        matched = 0
        for idx, base_val in enumerate((2.371, 3.917, 5.139)):
            subs = {s: base_val + 0.31 * (k + 1) + 0.17 * idx for k, s in enumerate(syms)}
            try:
                v1 = complex(e1.subs(subs).evalf(30))
                v2 = complex(e2.subs(subs).evalf(30))
                if math.isnan(v1.real) or math.isnan(v2.real):
                    continue
                if abs(v1 - v2) > 1e-7 * max(1.0, abs(v1), abs(v2)):
                    return False
                matched += 1
            except Exception:
                continue
        return matched >= 2

    def verify_equation(lhs: Any, rhs: Any, solutions: Any, var: Any) -> bool:
        l_expr = sp.sympify(lhs)
        r_expr = sp.sympify(rhs)
        sols = solutions if isinstance(solutions, (list, tuple, set)) else [solutions]
        if not sols:
            return False
        for sol in sols:
            try:
                res = sp.simplify((l_expr - r_expr).subs(var, sol))
                if res == 0:
                    continue
                if abs(complex(res.evalf(30))) > 1e-7:
                    return False
            except Exception:
                return False
        return True

    safe_builtins = {
        "abs": abs, "all": all, "any": any, "bool": bool, "complex": complex,
        "dict": dict, "divmod": divmod, "enumerate": enumerate, "filter": filter,
        "float": float, "frozenset": frozenset, "int": int, "isinstance": isinstance,
        "len": len, "list": list, "map": map, "max": max, "min": min, "pow": pow,
        "print": print, "range": range, "repr": repr, "reversed": reversed,
        "round": round, "set": set, "sorted": sorted, "str": str, "sum": sum,
        "tuple": tuple, "zip": zip, "Exception": Exception, "ValueError": ValueError,
        "ZeroDivisionError": ZeroDivisionError, "AssertionError": AssertionError,
        "__import__": _safe_import,
    }

    env: dict[str, Any] = {
        "__builtins__": safe_builtins,
        "sp": sp, "sympy": sp, "math": math, "cmath": cmath,
        "fractions": fractions, "Fraction": fractions.Fraction,
        "decimal": decimal, "Decimal": decimal.Decimal,
        "itertools": itertools, "functools": functools, "statistics": statistics,
        "Symbol": sp.Symbol, "symbols": sp.symbols, "Rational": sp.Rational,
        "Integer": sp.Integer, "Float": sp.Float, "Eq": sp.Eq,
        "simplify": sp.simplify, "expand": sp.expand, "factor": sp.factor,
        "cancel": sp.cancel, "together": sp.together, "apart": sp.apart,
        "trigsimp": sp.trigsimp, "powsimp": sp.powsimp, "radsimp": sp.radsimp,
        "solve": sp.solve, "nsolve": sp.nsolve, "linsolve": sp.linsolve,
        "diff": sp.diff, "integrate": sp.integrate, "limit": sp.limit,
        "series": sp.series, "summation": sp.summation, "product": sp.product,
        "Matrix": sp.Matrix, "sqrt": sp.sqrt, "cbrt": sp.cbrt, "root": sp.root,
        "Abs": sp.Abs, "sin": sp.sin, "cos": sp.cos, "tan": sp.tan,
        "cot": sp.cot, "sec": sp.sec, "csc": sp.csc,
        "asin": sp.asin, "acos": sp.acos, "atan": sp.atan,
        "sinh": sp.sinh, "cosh": sp.cosh, "tanh": sp.tanh,
        "log": sp.log, "ln": sp.ln, "exp": sp.exp,
        "factorial": sp.factorial, "binomial": sp.binomial,
        "gcd": sp.gcd, "lcm": sp.lcm,
        "pi": sp.pi, "E": sp.E, "I": sp.I, "oo": sp.oo,
        "N": sp.N, "latex": sp.latex,
        "verify_equiv": verify_equiv, "verify_equation": verify_equation,
    }

    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            exec(compile(code, "<sympy_verify>", "exec"), env, env)
    except Exception as exc:
        return {
            "ok": False,
            "check_passed": False,
            "stdout": buf.getvalue()[:1000],
            "error": f"{type(exc).__name__}: {exc}",
        }

    final_expr = env.get("FINAL_EXPR", None)
    final_latex = env.get("FINAL_LATEX", "")
    if not final_latex and final_expr is not None:
        try:
            final_latex = sp.latex(final_expr)
        except Exception:
            final_latex = str(final_expr)
    final_str = "" if final_expr is None else str(final_expr)

    check_passed_raw = env.get("CHECK_PASSED", None)
    check_passed = (final_expr is not None or bool(final_latex)) if check_passed_raw is None else bool(check_passed_raw)
    check_detail = str(env.get("CHECK_DETAIL") or "").strip()

    return {
        "ok": True,
        "check_passed": check_passed,
        "final_latex": str(final_latex).strip(),
        "final_str": final_str[:600],
        "check_detail": check_detail[:600],
        "stdout": buf.getvalue().strip()[:1000],
        "error": "",
    }


def run_worker_from_stdin() -> int:
    """Entrypoint invoked via `--sympy-worker` in a persistent child process."""
    import sympy  # noqa: F401

    sys.stdout.write(json.dumps({"ready": True}) + "\n")
    sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            code = str(req.get("code") or "")
            res = _execute_in_process(code)
        except Exception as exc:
            res = {"ok": False, "check_passed": False, "error": str(exc)}
        sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


class _PersistentWorker:
    """Keeps one warm SymPy subprocess alive for ~50ms checks; kills & respawns on timeout."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._ready = False

    def _spawn(self) -> None:
        self._kill()
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--sympy-worker"]
        else:
            cmd = [sys.executable, str(Path(__file__).resolve()), "--sympy-worker"]
        creationflags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self._lines = queue.Queue()
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=creationflags,
        )
        proc = self._proc
        q = self._lines

        def _reader() -> None:
            assert proc.stdout is not None
            try:
                for ln in proc.stdout:
                    q.put(ln)
            finally:
                q.put(None)

        threading.Thread(target=_reader, daemon=True).start()
        try:
            first = q.get(timeout=20.0)
            self._ready = bool(first and '"ready"' in first)
        except queue.Empty:
            self._ready = False
            self._kill()

    def _kill(self) -> None:
        self._ready = False
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass

    def warm_up(self) -> None:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None or not self._ready:
                self._spawn()

    def run(self, code: str, timeout: float = 6.0) -> VerificationResult:
        t0 = time.perf_counter()
        err = validate_sympy_code(code)
        if err:
            return VerificationResult(ok=False, check_passed=False, error=err, elapsed_s=time.perf_counter() - t0)

        with self._lock:
            if self._proc is None or self._proc.poll() is not None or not self._ready:
                self._spawn()
            if self._proc is None or self._proc.stdin is None or not self._ready:
                return VerificationResult(
                    ok=False, check_passed=False,
                    error="Failed to start local SymPy worker.",
                    elapsed_s=time.perf_counter() - t0,
                )

            try:
                self._proc.stdin.write(json.dumps({"code": code}, ensure_ascii=False) + "\n")
                self._proc.stdin.flush()
            except Exception as exc:
                self._kill()
                return VerificationResult(
                    ok=False, check_passed=False,
                    error=f"SymPy worker pipe error: {exc}",
                    elapsed_s=time.perf_counter() - t0,
                )

            try:
                line = self._lines.get(timeout=timeout)
            except queue.Empty:
                self._kill()
                return VerificationResult(
                    ok=False, check_passed=False,
                    error=f"SymPy verification timed out after {timeout:.1f}s.",
                    elapsed_s=time.perf_counter() - t0,
                )

            dt = time.perf_counter() - t0
            if line is None:
                self._kill()
                return VerificationResult(
                    ok=False, check_passed=False,
                    error="SymPy worker exited unexpectedly.",
                    elapsed_s=dt,
                )

            try:
                data = json.loads(line)
            except json.JSONDecodeError as exc:
                return VerificationResult(
                    ok=False, check_passed=False,
                    error=f"Invalid worker response: {exc}",
                    elapsed_s=dt,
                )

            return VerificationResult(
                ok=bool(data.get("ok")),
                check_passed=bool(data.get("check_passed")),
                final_latex=str(data.get("final_latex") or ""),
                final_str=str(data.get("final_str") or ""),
                check_detail=str(data.get("check_detail") or ""),
                stdout=str(data.get("stdout") or ""),
                error=str(data.get("error") or ""),
                elapsed_s=dt,
            )


_WORKER = _PersistentWorker()
atexit.register(_WORKER._kill)


def warm_sympy_worker() -> None:
    threading.Thread(target=_WORKER.warm_up, daemon=True).start()


def run_sympy_verification(code: str, timeout: float = 6.0) -> VerificationResult:
    return _WORKER.run(code, timeout=timeout)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--sympy-worker":
        raise SystemExit(run_worker_from_stdin())
