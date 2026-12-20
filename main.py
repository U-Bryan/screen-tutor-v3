"""Screen Tutor v3 — General-Purpose Visual Assistant with SymPy-Verified Solve & Offline KaTeX."""

from __future__ import annotations

import sys

# ── Fast-path isolated SymPy worker (must run BEFORE any GUI/mutex imports) ───
if len(sys.argv) >= 2 and sys.argv[1] == "--sympy-worker":
    from verifier import run_worker_from_stdin
    raise SystemExit(run_worker_from_stdin())

import ctypes
import ctypes.wintypes as wintypes
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pystray
import webview
from PIL import Image, ImageDraw

from config import (
    DEFAULT_HOTKEYS,
    is_autostart_enabled,
    load_config,
    save_config,
    set_autostart,
)
from snip import (
    EncodedCapture,
    capture_clipboard_image,
    capture_screen_region,
    decode_data_uri_to_capture,
    enable_dpi_awareness,
    encode_pil_image,
)
from solver import (
    MODE_ORDER,
    MODES,
    PROVIDER_ORDER,
    PROVIDERS,
    ask_followup_stream,
    get_default_provider,
    run_task,
)
from verifier import warm_sympy_worker

MUTEX_NAME = r"Local\ScreenTutorV3_SingleInstance"
WINDOW_TITLE = "Screen Tutor"
ERROR_ALREADY_EXISTS = 183
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
HOTKEY_IDS = {"capture": 101, "clipboard": 102, "toggle": 103}

_SPECIAL_VKS: dict[str, int] = {
    "SPACE": 0x20,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "PRINTSCREEN": 0x2C,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
}


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    mods = MOD_NOREPEAT
    vk: int | None = None
    for raw in spec.split("+"):
        tok = raw.strip().upper()
        if not tok:
            continue
        if tok in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif tok == "SHIFT":
            mods |= MOD_SHIFT
        elif tok == "ALT":
            mods |= MOD_ALT
        elif tok in ("WIN", "SUPER", "META"):
            mods |= MOD_WIN
        elif tok in _SPECIAL_VKS:
            vk = _SPECIAL_VKS[tok]
        elif len(tok) == 1 and ("A" <= tok <= "Z" or "0" <= tok <= "9"):
            vk = ord(tok)
        else:
            return None
    if vk is None:
        return None
    return mods, vk


def _assets_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "assets"
    return Path(__file__).resolve().parent / "assets"


def _set_clipboard_text(text: str) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    data = (text + "\x00").encode("utf-16-le")
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    if not user32.OpenClipboard(None):
        return
    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if hmem:
            ptr = kernel32.GlobalLock(hmem)
            ctypes.memmove(ptr, data, len(data))
            kernel32.GlobalUnlock(hmem)
            user32.SetClipboardData(CF_UNICODETEXT, hmem)
    finally:
        user32.CloseClipboard()


def _make_tray_icon() -> Image.Image:
    """Draw a clean blue-indigo 4-point sparkle icon for the Windows system tray."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(45, 98, 240, 255))
    star = [(32, 13), (37, 27), (51, 32), (37, 37), (32, 51), (27, 37), (13, 32), (27, 27)]
    d.polygon(star, fill=(255, 255, 255, 255))
    return img


# ── Global Win32 Hotkey Thread ────────────────────────────────────────────────

class WinHotkeyThread(threading.Thread):
    def __init__(self, hotkeys: dict[str, str], callbacks: dict[str, Any]) -> None:
        super().__init__(daemon=True)
        self._hotkeys = dict(hotkeys)
        self._callbacks = callbacks
        self._tid: int | None = None
        self._stop = threading.Event()
        self.failed: list[str] = []

    def run(self) -> None:
        if sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._tid = kernel32.GetCurrentThreadId()

        registered: list[int] = []
        id_to_name: dict[int, str] = {}
        for name, hid in HOTKEY_IDS.items():
            spec = self._hotkeys.get(name, DEFAULT_HOTKEYS[name])
            parsed = parse_hotkey(spec)
            if not parsed:
                self.failed.append(f"{name} ({spec})")
                continue
            mods, vk = parsed
            if user32.RegisterHotKey(None, hid, mods, vk):
                registered.append(hid)
                id_to_name[hid] = name
            else:
                self.failed.append(f"{name} ({spec})")

        msg = wintypes.MSG()
        while not self._stop.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                name = id_to_name.get(int(msg.wParam))
                if name and name in self._callbacks:
                    threading.Thread(target=self._callbacks[name], daemon=True).start()

        for hid in registered:
            user32.UnregisterHotKey(None, hid)

    def stop(self) -> None:
        self._stop.set()
        if sys.platform == "win32" and self._tid:
            ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)


# ── Capture History & Controller ──────────────────────────────────────────────

@dataclass
class CaptureRecord:
    id: str
    image_data_uri: str
    preview_uri: str
    width: int = 0
    height: int = 0
    orig_width: int = 0
    orig_height: int = 0
    byte_size: int = 0
    mode: str = "solve"
    provider: str = "openai_mini"
    transcription_latex: str = ""
    edited_latex: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)


class ScreenTutorController:
    def __init__(self) -> None:
        self.cfg = load_config()
        self.provider = get_default_provider(self.cfg)
        self.mode = self.cfg.get("mode", "solve") if self.cfg.get("mode") in MODES else "solve"
        self.window: webview.Window | None = None
        self.tray: pystray.Icon | None = None
        self.hotkey_thread: WinHotkeyThread | None = None
        self._records: dict[str, CaptureRecord] = {}
        self._capture_lock = threading.Lock()
        self._req_lock = threading.Lock()
        self._active_cancel: threading.Event | None = None
        self._active_req_id = 0
        self._visible = True
        self._quitting = False
        self._ready = threading.Event()

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.window is None or self._quitting:
            return
        if not self._ready.is_set():
            self._ready.wait(timeout=3.0)
        js = f"window.__stEvent({json.dumps(event_type)}, {json.dumps(payload, ensure_ascii=False)});"
        try:
            self.window.evaluate_js(js)
        except Exception:
            pass

    def show_window(self) -> None:
        if self.window is None:
            return
        try:
            self.window.show()
            self.window.restore()
            self._visible = True
        except Exception:
            pass

    def hide_window(self) -> None:
        if self.window is None:
            return
        try:
            self.window.hide()
            self._visible = False
        except Exception:
            pass

    def toggle_window(self) -> None:
        if self._visible:
            self.hide_window()
        else:
            self.show_window()

    def _begin_request(self) -> tuple[int, threading.Event]:
        with self._req_lock:
            if self._active_cancel is not None:
                self._active_cancel.set()
            self._active_req_id += 1
            ev = threading.Event()
            self._active_cancel = ev
            return self._active_req_id, ev

    def cancel_active(self) -> None:
        with self._req_lock:
            if self._active_cancel is not None:
                self._active_cancel.set()

    # ── Capture triggers ──────────────────────────────────────────────────────

    def trigger_capture(self) -> None:
        if not self._capture_lock.acquire(blocking=False):
            return
        try:
            was_visible = self._visible
            if was_visible:
                self.hide_window()
                time.sleep(0.14)

            cap = capture_screen_region(
                max_dim=int(self.cfg.get("max_image_dim", 2560)),
                initial_mode=self.mode,
            )
            if cap is None:
                if was_visible:
                    self.show_window()
                return

            if cap.mode != self.mode and cap.mode in MODES:
                self.mode = cap.mode
                self.cfg["mode"] = cap.mode
                save_config(self.cfg)

            self.show_window()
            self._start_capture(cap)
        finally:
            self._capture_lock.release()

    def trigger_clipboard(self) -> None:
        cap = capture_clipboard_image(
            max_dim=int(self.cfg.get("max_image_dim", 2560)),
            mode=self.mode,
        )
        self.show_window()
        if cap is None:
            self._emit("toast_error", {"message": "No image found in your clipboard."})
            return
        self._start_capture(cap)

    def _start_capture(self, cap: EncodedCapture) -> None:
        rec = CaptureRecord(
            id=uuid.uuid4().hex[:10],
            image_data_uri=cap.data_uri,
            preview_uri=cap.preview_data_uri,
            width=cap.width,
            height=cap.height,
            orig_width=cap.orig_width,
            orig_height=cap.orig_height,
            byte_size=cap.byte_size,
            mode=cap.mode,
            provider=self.provider,
        )
        self._records[rec.id] = rec
        self._emit(
            "new_entry",
            {
                "id": rec.id,
                "preview_uri": rec.preview_uri,
                "width": rec.width,
                "height": rec.height,
                "orig_width": rec.orig_width,
                "orig_height": rec.orig_height,
                "byte_size": rec.byte_size,
                "mode": rec.mode,
                "provider": rec.provider,
                "running": True,
                "status": "Starting…",
                "body_markdown": "",
                "followups": [],
            },
        )
        self._dispatch_run(rec)

    def _dispatch_run(self, rec: CaptureRecord, edited_latex: str = "") -> None:
        req_id, cancel_ev = self._begin_request()
        threading.Thread(
            target=self._run_worker,
            args=(rec, edited_latex, req_id, cancel_ev),
            daemon=True,
        ).start()

    def _is_stale(self, req_id: int) -> bool:
        return req_id != self._active_req_id

    def _run_worker(
        self,
        rec: CaptureRecord,
        edited_latex: str,
        req_id: int,
        cancel_ev: threading.Event,
    ) -> None:
        def on_stage(stage: str, data: dict[str, Any]) -> None:
            if self._is_stale(req_id):
                return
            if stage == "ocr_done":
                rec.transcription_latex = data.get("transcription_latex", "")
                self._emit(
                    "update_entry",
                    {
                        "id": rec.id,
                        "patch": {
                            "transcription_latex": rec.transcription_latex,
                            "ocr_engine": data.get("ocr_engine", ""),
                            "status": f"OCR done ({data.get('ocr_elapsed', 0)}s) — analyzing…",
                        },
                    },
                )
            elif stage == "answer_ready":
                rec.transcription_latex = data.get("transcription_latex", rec.transcription_latex)
                self._emit("update_entry", {"id": rec.id, "patch": data})
            elif "status" in data:
                self._emit("update_entry", {"id": rec.id, "patch": {"status": data["status"]}})

        def on_chunk(delta: str) -> None:
            if self._is_stale(req_id):
                return
            self._emit("body_chunk", {"id": rec.id, "delta": delta})

        try:
            res = run_task(
                rec.image_data_uri,
                dict(self.cfg),
                mode=rec.mode,
                provider=rec.provider,
                edited_latex=edited_latex,
                cancel_event=cancel_ev,
                on_stage=on_stage,
                on_chunk=on_chunk,
            )
            if self._is_stale(req_id):
                return
            rec.transcription_latex = res.transcription_latex or rec.transcription_latex
            rec.messages = res.messages
            self._emit(
                "update_entry",
                {
                    "id": rec.id,
                    "patch": {
                        "running": False,
                        "status": "Stopped" if res.cancelled else "",
                        "error": "",
                        "transcription_latex": res.transcription_latex,
                        "final_answer_latex": res.final_answer_latex,
                        "body_markdown": res.body_markdown,
                        "verified": res.verified,
                        "needs_sympy": res.needs_sympy,
                        "sympy_latex": res.sympy_latex,
                        "sympy_str": res.sympy_str,
                        "sympy_code": res.sympy_code,
                        "check_detail": res.check_detail,
                        "sympy_error": res.sympy_error,
                        "ocr_engine": res.ocr_engine,
                        "model": res.model,
                        "provider": res.provider,
                        "elapsed_s": res.elapsed_s,
                        "attempts": res.attempts,
                    },
                },
            )
        except Exception as exc:
            if not self._is_stale(req_id):
                self._emit(
                    "update_entry",
                    {"id": rec.id, "patch": {"running": False, "status": "", "error": str(exc)}},
                )

    # ── Hotkeys & Tray ────────────────────────────────────────────────────────

    def start_hotkeys(self) -> None:
        if self.hotkey_thread is not None:
            self.hotkey_thread.stop()
        hk = self.cfg.get("hotkeys") or DEFAULT_HOTKEYS
        self.hotkey_thread = WinHotkeyThread(
            hk,
            {
                "capture": self.trigger_capture,
                "clipboard": self.trigger_clipboard,
                "toggle": self.toggle_window,
            },
        )
        self.hotkey_thread.start()

    def start_tray(self) -> None:
        hk = self.cfg.get("hotkeys") or DEFAULT_HOTKEYS
        menu = pystray.Menu(
            pystray.MenuItem(f"Capture Region ({hk['capture']})", lambda: threading.Thread(target=self.trigger_capture, daemon=True).start(), default=True),
            pystray.MenuItem(f"Ask from Clipboard ({hk['clipboard']})", lambda: threading.Thread(target=self.trigger_clipboard, daemon=True).start()),
            pystray.MenuItem(f"Show / Hide ({hk['toggle']})", lambda: self.toggle_window()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Screen Tutor", lambda: self.quit()),
        )
        self.tray = pystray.Icon("ScreenTutor", _make_tray_icon(), "Screen Tutor", menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self.cancel_active()
        save_config(self.cfg)
        if self.hotkey_thread:
            self.hotkey_thread.stop()
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        if self.window:
            try:
                self.window.destroy()
            except Exception:
                pass
        os._exit(0)


# ── JS API exposed to WebView2 ────────────────────────────────────────────────

class JsApi:
    def __init__(self, ctrl: ScreenTutorController) -> None:
        self._ctrl = ctrl

    def on_frontend_ready(self) -> None:
        self._ctrl._ready.set()
        modes = [
            {"id": mid, "short": MODES[mid]["short"], "name": MODES[mid]["name"]}
            for mid in MODE_ORDER
        ]
        providers = [
            {"id": pid, "label": PROVIDERS[pid]["label"]} for pid in PROVIDER_ORDER
        ]
        safe_cfg = {
            "mode": self._ctrl.mode,
            "provider": self._ctrl.provider,
            "ocr_mode": self._ctrl.cfg.get("ocr_mode", "mistral_ocr"),
            "verify_sympy": bool(self._ctrl.cfg.get("verify_sympy", True)),
            "pinned": bool(self._ctrl.cfg.get("pinned", True)),
            "hotkeys": self._ctrl.cfg.get("hotkeys") or DEFAULT_HOTKEYS,
        }
        self._ctrl._emit("init", {"modes": modes, "providers": providers, "config": safe_cfg})

    def trigger_capture(self) -> None:
        threading.Thread(target=self._ctrl.trigger_capture, daemon=True).start()

    def trigger_clipboard(self) -> None:
        threading.Thread(target=self._ctrl.trigger_clipboard, daemon=True).start()

    def cancel_active(self) -> None:
        self._ctrl.cancel_active()

    def run_image_data_uri(self, data_uri: str) -> None:
        def _worker() -> None:
            try:
                cap = decode_data_uri_to_capture(
                    data_uri,
                    max_dim=int(self._ctrl.cfg.get("max_image_dim", 2560)),
                    mode=self._ctrl.mode,
                )
                self._ctrl._start_capture(cap)
            except Exception as exc:
                self._ctrl._emit("toast_error", {"message": f"Invalid image: {exc}"})
        threading.Thread(target=_worker, daemon=True).start()

    def run_manual_text(self, text: str) -> None:
        blank = Image.new("RGB", (16, 16), (255, 255, 255))
        cap = encode_pil_image(blank, max_dim=64, mode="solve")
        rec = CaptureRecord(
            id=uuid.uuid4().hex[:10],
            image_data_uri=cap.data_uri,
            preview_uri="",
            mode="solve",
            provider=self._ctrl.provider,
            transcription_latex=text.strip(),
            edited_latex=text.strip(),
        )
        self._ctrl._records[rec.id] = rec
        self._ctrl._emit(
            "new_entry",
            {
                "id": rec.id,
                "preview_uri": "",
                "mode": "solve",
                "provider": rec.provider,
                "transcription_latex": rec.transcription_latex,
                "ocr_engine": "manual",
                "running": True,
                "status": f"Analyzing with {PROVIDERS[rec.provider]['label']}…",
                "body_markdown": "",
                "followups": [],
            },
        )
        self._ctrl._dispatch_run(rec, rec.edited_latex)

    def set_mode_and_provider(self, mode: str, provider_id: str, entry_id: str = "") -> None:
        if mode in MODES:
            self._ctrl.mode = mode
            self._ctrl.cfg["mode"] = mode
        if provider_id in PROVIDERS:
            self._ctrl.provider = provider_id
            self._ctrl.cfg["provider"] = provider_id
        save_config(self._ctrl.cfg)

        if entry_id and entry_id in self._ctrl._records:
            rec = self._ctrl._records[entry_id]
            rec.mode = self._ctrl.mode
            rec.provider = self._ctrl.provider
            self._ctrl._emit(
                "update_entry",
                {
                    "id": rec.id,
                    "patch": {
                        "mode": rec.mode,
                        "provider": rec.provider,
                        "running": True,
                        "error": "",
                        "body_markdown": "",
                        "final_answer_latex": "",
                        "verified": False,
                        "sympy_code": "",
                        "sympy_error": "",
                        "status": f"Running {MODES[rec.mode]['short']} via {PROVIDERS[rec.provider]['label']}…",
                    },
                },
            )
            self._ctrl._dispatch_run(rec, rec.edited_latex if rec.mode == "solve" else "")

    def resolve_edited(self, entry_id: str, edited_latex: str) -> None:
        rec = self._ctrl._records.get(entry_id)
        if not rec:
            return
        rec.edited_latex = edited_latex.strip()
        rec.transcription_latex = rec.edited_latex
        self._ctrl._emit(
            "update_entry",
            {
                "id": rec.id,
                "patch": {
                    "running": True,
                    "error": "",
                    "body_markdown": "",
                    "final_answer_latex": "",
                    "verified": False,
                    "status": "Re-solving edited transcription…",
                },
            },
        )
        self._ctrl._dispatch_run(rec, rec.edited_latex)

    def retry_entry(self, entry_id: str) -> None:
        rec = self._ctrl._records.get(entry_id)
        if not rec:
            return
        self._ctrl._emit(
            "update_entry",
            {"id": rec.id, "patch": {"running": True, "error": "", "body_markdown": "", "status": "Retrying…"}},
        )
        self._ctrl._dispatch_run(rec, rec.edited_latex if rec.mode == "solve" else "")

    def ask_followup(self, entry_id: str, question: str) -> None:
        rec = self._ctrl._records.get(entry_id)
        if not rec or not rec.messages:
            self._ctrl._emit("followup_done", {"id": entry_id, "error": "**Error:** No active conversation."})
            return
        req_id, cancel_ev = self._ctrl._begin_request()

        def _worker() -> None:
            try:
                _ans, updated_msgs, _dt, _cancelled = ask_followup_stream(
                    rec.messages,
                    question,
                    dict(self._ctrl.cfg),
                    rec.provider,
                    cancel_event=cancel_ev,
                    on_chunk=lambda d: (
                        None
                        if self._ctrl._is_stale(req_id)
                        else self._ctrl._emit("followup_chunk", {"id": rec.id, "delta": d})
                    ),
                )
                if not self._ctrl._is_stale(req_id):
                    rec.messages = updated_msgs
                    self._ctrl._emit("followup_done", {"id": rec.id})
            except Exception as exc:
                if not self._ctrl._is_stale(req_id):
                    self._ctrl._emit("followup_done", {"id": rec.id, "error": f"**Error:** {exc}"})

        threading.Thread(target=_worker, daemon=True).start()

    def set_pinned(self, pinned: bool) -> None:
        self._ctrl.cfg["pinned"] = bool(pinned)
        save_config(self._ctrl.cfg)
        if self._ctrl.window:
            try:
                self._ctrl.window.on_top = bool(pinned)
            except Exception:
                pass

    def copy_text(self, text: str) -> None:
        _set_clipboard_text(text)

    def get_settings(self) -> dict[str, Any]:
        keys = self._ctrl.cfg.get("keys") or {}
        models = self._ctrl.cfg.get("models") or {}
        provs = []
        for pid in PROVIDER_ORDER:
            spec = PROVIDERS[pid]
            fb = spec.get("key_fallback")
            provs.append(
                {
                    "id": pid,
                    "label": spec["label"],
                    "default_model": spec["model"],
                    "model_override": models.get(pid, ""),
                    "requires_key": bool(spec["requires_key"]),
                    "has_key": bool(keys.get(pid)),
                    "key_fallback": PROVIDERS[fb]["label"] if fb else "",
                }
            )
        return {
            "ocr_mode": self._ctrl.cfg.get("ocr_mode", "mistral_ocr"),
            "verify_sympy": bool(self._ctrl.cfg.get("verify_sympy", True)),
            "target_language": self._ctrl.cfg.get("target_language", "English"),
            "custom_base_url": self._ctrl.cfg.get("custom_base_url", ""),
            "hotkeys": self._ctrl.cfg.get("hotkeys") or DEFAULT_HOTKEYS,
            "autostart": is_autostart_enabled(),
            "providers": provs,
        }

    def save_settings(self, data: dict[str, Any]) -> None:
        self._ctrl.cfg["ocr_mode"] = data.get("ocr_mode", "mistral_ocr")
        self._ctrl.cfg["verify_sympy"] = bool(data.get("verify_sympy", True))
        self._ctrl.cfg["target_language"] = str(data.get("target_language") or "English").strip() or "English"
        self._ctrl.cfg["custom_base_url"] = str(data.get("custom_base_url") or "").strip()

        keys = dict(self._ctrl.cfg.get("keys") or {})
        for pid, val in (data.get("new_keys") or {}).items():
            if isinstance(val, str) and val.strip():
                keys[pid] = val.strip()
        self._ctrl.cfg["keys"] = keys

        models = {}
        for pid, val in (data.get("models") or {}).items():
            if isinstance(val, str) and val.strip():
                models[pid] = val.strip()
        self._ctrl.cfg["models"] = models

        hk_in = data.get("hotkeys") or {}
        self._ctrl.cfg["hotkeys"] = {
            "capture": str(hk_in.get("capture") or DEFAULT_HOTKEYS["capture"]).strip(),
            "clipboard": str(hk_in.get("clipboard") or DEFAULT_HOTKEYS["clipboard"]).strip(),
            "toggle": str(hk_in.get("toggle") or DEFAULT_HOTKEYS["toggle"]).strip(),
        }
        save_config(self._ctrl.cfg)
        set_autostart(bool(data.get("autostart", False)))
        self._ctrl.start_hotkeys()
        self.on_frontend_ready()


# ── Single-instance guard & bootstrap ─────────────────────────────────────────

def _acquire_single_instance():
    if sys.platform != "win32":
        return True
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, True, MUTEX_NAME)
    if not handle or ctypes.GetLastError() == ERROR_ALREADY_EXISTS:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, WINDOW_TITLE)
        if hwnd:
            user32.ShowWindow(hwnd, 9)
            user32.SetForegroundWindow(hwnd)
        return None
    return handle


def main() -> None:
    enable_dpi_awareness()
    mutex = _acquire_single_instance()
    if not mutex:
        sys.exit(0)

    ctrl = ScreenTutorController()
    api = JsApi(ctrl)
    w, h = ctrl.cfg.get("window_size", [680, 700])
    index_html = _assets_dir() / "index.html"

    win = webview.create_window(
        WINDOW_TITLE,
        url=str(index_html),
        js_api=api,
        width=max(540, int(w)),
        height=max(480, int(h)),
        min_size=(500, 400),
        on_top=bool(ctrl.cfg.get("pinned", True)),
        background_color="#0f1117",
    )
    ctrl.window = win

    def _on_closing() -> bool:
        if ctrl._quitting:
            return True
        ctrl.hide_window()
        return False

    win.events.closing += _on_closing

    def _on_started() -> None:
        ctrl.start_tray()
        ctrl.start_hotkeys()
        warm_sympy_worker()

    webview.start(
        func=_on_started,
        gui="edgechromium" if sys.platform == "win32" else None,
        http_server=True,
        debug=False,
    )


if __name__ == "__main__":
    main()
