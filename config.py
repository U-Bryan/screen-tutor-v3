"""Per-user DPAPI-encrypted configuration for Screen Tutor v3 with seamless key import."""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import sys
from pathlib import Path
from typing import Any

APP_NAME = "ScreenTutor"
APPDATA_ROOT = Path(os.environ.get("APPDATA") or Path.home())
CONFIG_DIR = APPDATA_ROOT / "ScreenTutorV3"
CONFIG_PATH = CONFIG_DIR / "config.json"
LEGACY_CONFIGS = [
    APPDATA_ROOT / "ScreenTutor" / "config.json",
]

DPAPI_PREFIX = "dpapi:"
CRYPTPROTECT_UI_FORBIDDEN = 0x01

DEFAULT_HOTKEYS = {
    "capture": "Ctrl+Shift+Space",
    "clipboard": "Ctrl+Shift+V",
    "toggle": "Ctrl+Shift+H",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "provider": "openai_mini",  # Fast + cheap + 100% SymPy-verified
    "mode": "solve",
    "ocr_mode": "mistral_ocr",  # Used in Solve mode only; general modes skip OCR for speed/cost
    "verify_sympy": True,
    "target_language": "English",
    "keys": {},
    "models": {},
    "custom_base_url": "http://localhost:11434/v1",
    "ollama_base_url": "http://localhost:11434/v1",
    "hotkeys": dict(DEFAULT_HOTKEYS),
    "window_size": [680, 700],
    "pinned": True,
    "max_image_dim": 2560,
}


# ── Windows DPAPI encryption ──────────────────────────────────────────────────

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


if sys.platform == "win32":
    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL

    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL


def _protect_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    if sys.platform != "win32":
        return plaintext
    raw = plaintext.encode("utf-8")
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        return plaintext
    try:
        encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        return DPAPI_PREFIX + base64.b64encode(encrypted).decode("ascii")
    finally:
        _kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def _unprotect_secret(stored: str) -> str:
    if not stored:
        return ""
    if not stored.startswith(DPAPI_PREFIX):
        return stored
    if sys.platform != "win32":
        return ""
    try:
        raw = base64.b64decode(stored[len(DPAPI_PREFIX):])
    except Exception:
        return ""
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        return ""
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8")
    finally:
        _kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def _decrypt_keys_dict(raw_keys: Any) -> tuple[dict[str, str], bool]:
    decrypted: dict[str, str] = {}
    had_plaintext = False
    if not isinstance(raw_keys, dict):
        return decrypted, had_plaintext
    for prov, secret in raw_keys.items():
        if isinstance(secret, str) and secret.strip():
            s = secret.strip()
            if sys.platform == "win32" and not s.startswith(DPAPI_PREFIX):
                had_plaintext = True
            val = _unprotect_secret(s)
            if val:
                decrypted[prov] = val
    return decrypted, had_plaintext


def _import_existing_keys() -> dict[str, str]:
    merged: dict[str, str] = {}
    for legacy_path in LEGACY_CONFIGS:
        if not legacy_path.exists():
            continue
        try:
            raw = json.loads(legacy_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                keys, _ = _decrypt_keys_dict(raw.get("keys"))
                for k, v in keys.items():
                    merged.setdefault(k, v)
        except Exception:
            continue
    return merged


# ── Config I/O ────────────────────────────────────────────────────────────────

def load_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or CONFIG_PATH
    cfg: dict[str, Any] = {
        **DEFAULT_CONFIG,
        "keys": {},
        "models": {},
        "hotkeys": dict(DEFAULT_HOTKEYS),
    }

    if not path.exists():
        if config_path is None:
            imported = _import_existing_keys()
            if imported:
                cfg["keys"] = imported
                if "openai" in imported:
                    cfg["provider"] = "openai_mini"
                elif "mistral" in imported:
                    cfg["provider"] = "mistral"
                elif "gemini" in imported:
                    cfg["provider"] = "gemini"
                cfg["ocr_mode"] = "mistral_ocr" if "mistral" in imported else "vision"
                save_config(cfg, config_path=path)
        return cfg

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return cfg
    except Exception:
        return cfg

    needs_save = False
    for k, v in raw.items():
        if k == "keys":
            decrypted, had_plain = _decrypt_keys_dict(v)
            cfg["keys"] = decrypted
            if had_plain:
                needs_save = True
        elif k == "hotkeys" and isinstance(v, dict):
            cfg["hotkeys"] = {**DEFAULT_HOTKEYS, **v}
        elif k == "models" and isinstance(v, dict):
            cfg["models"] = dict(v)
        else:
            cfg[k] = v

    if needs_save:
        save_config(cfg, config_path=path)
    return cfg


def save_config(cfg: dict[str, Any], config_path: Path | None = None) -> None:
    path = config_path or CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    disk_cfg = dict(cfg)
    raw_keys = cfg.get("keys") or {}
    disk_cfg["keys"] = {
        prov: _protect_secret(secret.strip())
        for prov, secret in raw_keys.items()
        if isinstance(secret, str) and secret.strip()
    }
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(disk_cfg, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# ── Start with Windows (HKCU Run registry key) ───────────────────────────────

def _run_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    main_py = Path(__file__).resolve().parent / "main.py"
    return f'"{sys.executable}" "{main_py}"'


def is_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ,
        ) as key:
            val, _ = winreg.QueryValueEx(key, APP_NAME)
            return bool(val)
    except OSError:
        return False


def set_autostart(enabled: bool) -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, _run_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
