"""Native Win32 multi-monitor freeze-frame snip overlay (with 1-6 mode HUD) & crisp image prep."""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wintypes
import io
import sys
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageFilter, ImageGrab

PNG_SIZE_THRESHOLD = 600_000
MIN_SMALL_CROP_DIM = 600
TINY_CROP_DIM = 220
SMALL_CROP_PADDING = 28

OVERLAY_MODES: list[tuple[str, str]] = [
    ("solve", "Solve"),
    ("explain", "Explain"),
    ("ocr", "OCR"),
    ("debug", "Code"),
    ("translate", "Translate"),
    ("summarize", "Summary"),
]


@dataclass
class EncodedCapture:
    data_uri: str
    preview_data_uri: str
    mime: str
    width: int
    height: int
    orig_width: int
    orig_height: int
    byte_size: int
    mode: str = "solve"


# ── Crisp OCR image preparation ───────────────────────────────────────────────

def _sample_border_rgb(img: Image.Image) -> tuple[int, int, int]:
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w <= 0 or h <= 0:
        return (255, 255, 255)
    px = rgb.load()
    rs: list[int] = []
    gs: list[int] = []
    bs: list[int] = []

    step_x = max(1, w // 16)
    step_y = max(1, h // 16)
    for x in range(0, w, step_x):
        for y in (0, h - 1) if h > 1 else (0,):
            r, g, b = px[x, y]
            rs.append(r); gs.append(g); bs.append(b)
    for y in range(0, h, step_y):
        for x in (0, w - 1) if w > 1 else (0,):
            r, g, b = px[x, y]
            rs.append(r); gs.append(g); bs.append(b)

    rs.sort(); gs.sort(); bs.sort()
    mid = len(rs) // 2
    return (rs[mid], gs[mid], bs[mid])


def prepare_image_for_ocr(img: Image.Image, max_dim: int = 2560) -> Image.Image:
    """Upscale & sharpen small crops for crisp exponents/text; downscale huge captures."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w <= 0 or h <= 0:
        raise ValueError("Captured image is empty.")

    if w < MIN_SMALL_CROP_DIM or h < MIN_SMALL_CROP_DIM:
        pad = SMALL_CROP_PADDING
        usable_max = max(1, max_dim - 2 * pad)
        max_side = max(w, h)
        desired_scale = 3.0 if min(w, h) < TINY_CROP_DIM else 2.0
        scale = min(desired_scale, usable_max / max_side)
        if scale > 1.0:
            new_w = max(1, round(w * scale))
            new_h = max(1, round(h * scale))
            rgb = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
            rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.0, percent=110, threshold=3))
        elif max_side > usable_max:
            rgb.thumbnail((usable_max, usable_max), Image.Resampling.LANCZOS)

        bg = _sample_border_rgb(rgb)
        padded = Image.new("RGB", (rgb.width + 2 * pad, rgb.height + 2 * pad), bg)
        padded.paste(rgb, (pad, pad))
        return padded

    if max(w, h) > max_dim:
        rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    return rgb


def encode_pil_image(img: Image.Image, max_dim: int = 2560, mode: str = "solve") -> EncodedCapture:
    orig_w, orig_h = img.size
    if orig_w <= 0 or orig_h <= 0:
        raise ValueError("Captured image is empty.")

    prepared = prepare_image_for_ocr(img, max_dim=max_dim)

    png_buf = io.BytesIO()
    prepared.save(png_buf, format="PNG", optimize=True)
    png_bytes = png_buf.getvalue()

    if len(png_bytes) <= PNG_SIZE_THRESHOLD:
        raw, mime = png_bytes, "image/png"
    else:
        jpg_buf = io.BytesIO()
        prepared.save(jpg_buf, format="JPEG", quality=92)
        jpg_bytes = jpg_buf.getvalue()
        if len(jpg_bytes) < len(png_bytes):
            raw, mime = jpg_bytes, "image/jpeg"
        else:
            raw, mime = png_bytes, "image/png"

    b64 = base64.b64encode(raw).decode("ascii")
    data_uri = f"data:{mime};base64,{b64}"

    prev_img = img.convert("RGB").copy()
    prev_img.thumbnail((840, 420), Image.Resampling.LANCZOS)
    prev_buf = io.BytesIO()
    prev_img.save(prev_buf, format="PNG", optimize=True)
    preview_uri = "data:image/png;base64," + base64.b64encode(prev_buf.getvalue()).decode("ascii")

    return EncodedCapture(
        data_uri=data_uri,
        preview_data_uri=preview_uri,
        mime=mime,
        width=prepared.width,
        height=prepared.height,
        orig_width=orig_w,
        orig_height=orig_h,
        byte_size=len(raw),
        mode=mode,
    )


def capture_clipboard_image(max_dim: int = 2560, mode: str = "solve") -> EncodedCapture | None:
    try:
        grabbed = ImageGrab.grabclipboard()
    except Exception:
        return None
    if isinstance(grabbed, Image.Image):
        return encode_pil_image(grabbed, max_dim=max_dim, mode=mode)
    if isinstance(grabbed, list):
        for item in grabbed:
            p = Path(str(item))
            if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp", ".webp"):
                with Image.open(p) as im:
                    return encode_pil_image(im.copy(), max_dim=max_dim, mode=mode)
    return None


def decode_data_uri_to_capture(
    data_uri: str,
    max_dim: int = 2560,
    mode: str = "solve",
) -> EncodedCapture:
    if "," in data_uri:
        _, b64 = data_uri.split(",", 1)
    else:
        b64 = data_uri
    raw = base64.b64decode(b64)
    with Image.open(io.BytesIO(raw)) as im:
        return encode_pil_image(im.copy(), max_dim=max_dim, mode=mode)


# ── Native Win32 multi-monitor freeze-frame region selector ───────────────────

def enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def capture_screen_region(
    max_dim: int = 2560,
    initial_mode: str = "solve",
) -> EncodedCapture | None:
    """Native Win32 freeze-frame overlay spanning all monitors with 1-6 mode keys."""
    if sys.platform != "win32":
        return None

    import mss

    with mss.mss() as sct:
        vmon = dict(sct.monitors[0])
        raw_shot = sct.grab(vmon)
        mon_rects = [
            (m["left"] - vmon["left"], m["top"] - vmon["top"], m["width"], m["height"])
            for m in sct.monitors[1:]
        ]

    vx, vy, vw, vh = vmon["left"], vmon["top"], vmon["width"], vmon["height"]
    full_img = Image.frombytes("RGB", (raw_shot.width, raw_shot.height), raw_shot.rgb)

    bright_bgra = raw_shot.bgra
    dim_lut = [int(i * 0.48) for i in range(256)] * 3
    dim_bgra = full_img.point(dim_lut).tobytes("raw", "BGRX")

    outcome = _run_win32_overlay(vx, vy, vw, vh, bright_bgra, dim_bgra, mon_rects, initial_mode)
    if outcome is None:
        return None

    (x0, y0, x1, y1), chosen_mode = outcome
    x0 = max(0, min(x0, full_img.width - 1))
    y0 = max(0, min(y0, full_img.height - 1))
    x1 = max(x0 + 1, min(x1, full_img.width))
    y1 = max(y0 + 1, min(y1, full_img.height))
    cropped = full_img.crop((x0, y0, x1, y1))
    return encode_pil_image(cropped, max_dim=max_dim, mode=chosen_mode)


# ── Win32 GDI / User32 overlay implementation ─────────────────────────────────

if sys.platform == "win32":
    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _kernel32 = ctypes.windll.kernel32

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(
        LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HICON),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _PAINTSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hdc", wintypes.HDC),
            ("fErase", wintypes.BOOL),
            ("rcPaint", wintypes.RECT),
            ("fRestore", wintypes.BOOL),
            ("fIncUpdate", wintypes.BOOL),
            ("rgbReserved", ctypes.c_byte * 32),
        ]

    _user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.DefWindowProcW.restype = LRESULT
    _user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    _user32.RegisterClassExW.restype = wintypes.ATOM
    _user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    _user32.UnregisterClassW.restype = wintypes.BOOL
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.UpdateWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetFocus.argtypes = [wintypes.HWND]
    _user32.SetCapture.argtypes = [wintypes.HWND]
    _user32.ReleaseCapture.argtypes = []
    _user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
    _user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
    _user32.BeginPaint.restype = wintypes.HDC
    _user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    _user32.LoadCursorW.restype = wintypes.HICON
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    _user32.GetMessageW.restype = wintypes.BOOL
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.PostQuitMessage.argtypes = [ctypes.c_int]
    _user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
    _user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT]
    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.BitBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
    ]
    _gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
    _gdi32.CreatePen.restype = wintypes.HPEN
    _gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    _gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
    _gdi32.GetStockObject.argtypes = [ctypes.c_int]
    _gdi32.GetStockObject.restype = wintypes.HGDIOBJ
    _gdi32.Rectangle.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    _gdi32.MoveToEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    _gdi32.LineTo.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    _gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    _gdi32.CreateFontW.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR,
    ]
    _gdi32.CreateFontW.restype = wintypes.HFONT

    WM_DESTROY = 0x0002
    WM_PAINT = 0x000F
    WM_ERASEBKGND = 0x0014
    WM_KEYDOWN = 0x0100
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    WM_LBUTTONUP = 0x0202
    WM_RBUTTONDOWN = 0x0204

    WS_POPUP = 0x80000000
    WS_VISIBLE = 0x10000000
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080

    VK_ESCAPE = 0x1B
    VK_RETURN = 0x0D
    SRCCOPY = 0x00CC0020
    PS_SOLID = 0
    NULL_BRUSH = 5
    TRANSPARENT = 1
    DT_CENTER = 0x01
    DT_VCENTER = 0x04
    DT_SINGLELINE = 0x20
    IDC_CROSS = 32515

    def _rgb(r: int, g: int, b: int) -> int:
        return r | (g << 8) | (b << 16)

    def _make_dib(hdc: int, w: int, h: int, bgra_bytes: bytes) -> int:
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0
        bits_ptr = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if hbmp and bits_ptr.value:
            ctypes.memmove(bits_ptr.value, bgra_bytes, len(bgra_bytes))
        return hbmp

    def _unpack_xy(lparam: int) -> tuple[int, int]:
        x = ctypes.c_short(lparam & 0xFFFF).value
        y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
        return x, y

    def _run_win32_overlay(
        vx: int,
        vy: int,
        vw: int,
        vh: int,
        bright_bgra: bytes,
        dim_bgra: bytes,
        mon_rects: list[tuple[int, int, int, int]],
        initial_mode: str,
    ) -> tuple[tuple[int, int, int, int], str] | None:
        hinst = _kernel32.GetModuleHandleW(None)
        class_name = f"ScreenTutorOverlay_{id(bright_bgra)}"

        pt = wintypes.POINT()
        _user32.GetCursorPos(ctypes.byref(pt))
        state: dict[str, object] = {
            "dragging": False,
            "ox": 0,
            "oy": 0,
            "cx": pt.x - vx,
            "cy": pt.y - vy,
            "mode": initial_mode,
            "result": None,
        }

        screen_dc = _user32.GetDC(None)
        dc_bright = _gdi32.CreateCompatibleDC(screen_dc)
        dc_dim = _gdi32.CreateCompatibleDC(screen_dc)
        dc_back = _gdi32.CreateCompatibleDC(screen_dc)
        hbmp_bright = _make_dib(screen_dc, vw, vh, bright_bgra)
        hbmp_dim = _make_dib(screen_dc, vw, vh, dim_bgra)
        hbmp_back = _gdi32.CreateCompatibleBitmap(screen_dc, vw, vh)
        old_b = _gdi32.SelectObject(dc_bright, hbmp_bright)
        old_d = _gdi32.SelectObject(dc_dim, hbmp_dim)
        old_k = _gdi32.SelectObject(dc_back, hbmp_back)
        _user32.ReleaseDC(None, screen_dc)

        pen_border = _gdi32.CreatePen(PS_SOLID, 2, _rgb(56, 189, 248))
        pen_cross = _gdi32.CreatePen(PS_SOLID, 1, _rgb(160, 175, 195))
        brush_pill = _gdi32.CreateSolidBrush(_rgb(18, 18, 24))
        pen_pill = _gdi32.CreatePen(PS_SOLID, 1, _rgb(56, 189, 248))
        null_brush = _gdi32.GetStockObject(NULL_BRUSH)
        font_hud = _gdi32.CreateFontW(
            -14, 0, 0, 0, 600, 0, 0, 0, 0, 0, 0, 5, 0, "Segoe UI"
        )

        def _active_mon_rect() -> tuple[int, int, int, int]:
            cx, cy = int(state["cx"]), int(state["cy"])
            for mx, my, mw, mh in mon_rects:
                if mx <= cx < mx + mw and my <= cy < my + mh:
                    return (mx, my, mw, mh)
            return mon_rects[0] if mon_rects else (0, 0, vw, vh)

        def _draw_pill(hdc: int, text: str, x: int, y: int, w: int, h: int) -> None:
            rect = wintypes.RECT(x, y, x + w, y + h)
            _user32.FillRect(hdc, ctypes.byref(rect), brush_pill)
            op = _gdi32.SelectObject(hdc, pen_pill)
            ob = _gdi32.SelectObject(hdc, null_brush)
            _gdi32.Rectangle(hdc, x, y, x + w, y + h)
            _gdi32.SelectObject(hdc, op)
            _gdi32.SelectObject(hdc, ob)
            of = _gdi32.SelectObject(hdc, font_hud)
            _gdi32.SetBkMode(hdc, TRANSPARENT)
            _gdi32.SetTextColor(hdc, _rgb(240, 244, 250))
            _user32.DrawTextW(hdc, text, -1, ctypes.byref(rect), DT_CENTER | DT_VCENTER | DT_SINGLELINE)
            _gdi32.SelectObject(hdc, of)

        def _hud_text() -> str:
            cur = str(state["mode"])
            modes = "  ".join(
                f"[{i + 1}] {lbl}" if mid == cur else f"{i + 1}:{lbl}"
                for i, (mid, lbl) in enumerate(OVERLAY_MODES)
            )
            return f"Drag to capture  •  Enter: Full screen  •  Esc: Cancel   |   {modes}"

        def wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_PAINT:
                ps = _PAINTSTRUCT()
                hdc = _user32.BeginPaint(hwnd, ctypes.byref(ps))
                _gdi32.BitBlt(dc_back, 0, 0, vw, vh, dc_dim, 0, 0, SRCCOPY)

                dragging = bool(state["dragging"])
                cx, cy = int(state["cx"]), int(state["cy"])
                if dragging:
                    ox, oy = int(state["ox"]), int(state["oy"])
                    x0, x1 = min(ox, cx), max(ox, cx)
                    y0, y1 = min(oy, cy), max(oy, cy)
                    sw, sh = x1 - x0, y1 - y0
                    if sw > 1 and sh > 1:
                        _gdi32.BitBlt(dc_back, x0, y0, sw, sh, dc_bright, x0, y0, SRCCOPY)
                        op = _gdi32.SelectObject(dc_back, pen_border)
                        ob = _gdi32.SelectObject(dc_back, null_brush)
                        _gdi32.Rectangle(dc_back, x0, y0, x1, y1)
                        _gdi32.SelectObject(dc_back, op)
                        _gdi32.SelectObject(dc_back, ob)
                        py = y0 - 30 if y0 > 54 else y1 + 8
                        _draw_pill(dc_back, f"{sw} × {sh} px", x0, py, 116, 24)
                else:
                    mx, my, mw, mh = _active_mon_rect()
                    op = _gdi32.SelectObject(dc_back, pen_cross)
                    _gdi32.MoveToEx(dc_back, mx, cy, None)
                    _gdi32.LineTo(dc_back, mx + mw, cy)
                    _gdi32.MoveToEx(dc_back, cx, my, None)
                    _gdi32.LineTo(dc_back, cx, my + mh)
                    _gdi32.SelectObject(dc_back, op)

                mx, my, mw, _mh = _active_mon_rect()
                hud = _hud_text()
                hud_w = min(mw - 24, 760)
                _draw_pill(dc_back, hud, mx + max(12, (mw - hud_w) // 2), my + 16, hud_w, 32)

                _gdi32.BitBlt(hdc, 0, 0, vw, vh, dc_back, 0, 0, SRCCOPY)
                _user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0

            if msg == WM_LBUTTONDOWN:
                x, y = _unpack_xy(lparam)
                state["dragging"] = True
                state["ox"] = x
                state["oy"] = y
                state["cx"] = x
                state["cy"] = y
                _user32.SetCapture(hwnd)
                _user32.InvalidateRect(hwnd, None, False)
                return 0

            if msg == WM_MOUSEMOVE:
                x, y = _unpack_xy(lparam)
                state["cx"] = x
                state["cy"] = y
                _user32.InvalidateRect(hwnd, None, False)
                return 0

            if msg == WM_LBUTTONUP:
                if state["dragging"]:
                    _user32.ReleaseCapture()
                    state["dragging"] = False
                    x, y = _unpack_xy(lparam)
                    ox, oy = int(state["ox"]), int(state["oy"])
                    x0, x1 = min(ox, x), max(ox, x)
                    y0, y1 = min(oy, y), max(oy, y)
                    if (x1 - x0) >= 8 and (y1 - y0) >= 8:
                        state["result"] = ((x0, y0, x1, y1), str(state["mode"]))
                        _user32.DestroyWindow(hwnd)
                    else:
                        _user32.InvalidateRect(hwnd, None, False)
                return 0

            if msg == WM_RBUTTONDOWN:
                state["result"] = None
                _user32.DestroyWindow(hwnd)
                return 0

            if msg == WM_KEYDOWN:
                if wparam == VK_ESCAPE:
                    state["result"] = None
                    _user32.DestroyWindow(hwnd)
                    return 0
                if wparam == VK_RETURN:
                    mx, my, mw, mh = _active_mon_rect()
                    state["result"] = ((mx, my, mx + mw, my + mh), str(state["mode"]))
                    _user32.DestroyWindow(hwnd)
                    return 0
                if ord("1") <= wparam <= ord("6"):
                    idx = wparam - ord("1")
                    if idx < len(OVERLAY_MODES):
                        state["mode"] = OVERLAY_MODES[idx][0]
                        _user32.InvalidateRect(hwnd, None, False)
                    return 0

            if msg == WM_DESTROY:
                _user32.PostQuitMessage(0)
                return 0

            return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wndproc_ref = WNDPROC(wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wndproc_ref
        wc.hInstance = hinst
        wc.hCursor = _user32.LoadCursorW(None, ctypes.c_void_p(IDC_CROSS))
        wc.lpszClassName = class_name

        atom = _user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            return None

        hwnd = None
        try:
            hwnd = _user32.CreateWindowExW(
                WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
                class_name,
                "Screen Tutor Capture",
                WS_POPUP | WS_VISIBLE,
                vx, vy, vw, vh,
                None, None, hinst, None,
            )
            if not hwnd:
                return None
            _user32.ShowWindow(hwnd, 5)
            _user32.UpdateWindow(hwnd)
            _user32.SetForegroundWindow(hwnd)
            _user32.SetFocus(hwnd)

            msg_struct = wintypes.MSG()
            while _user32.GetMessageW(ctypes.byref(msg_struct), None, 0, 0) > 0:
                _user32.TranslateMessage(ctypes.byref(msg_struct))
                _user32.DispatchMessageW(ctypes.byref(msg_struct))
        finally:
            if hwnd:
                try:
                    _user32.DestroyWindow(hwnd)
                except Exception:
                    pass
            _user32.UnregisterClassW(class_name, hinst)
            _gdi32.SelectObject(dc_bright, old_b)
            _gdi32.SelectObject(dc_dim, old_d)
            _gdi32.SelectObject(dc_back, old_k)
            for obj in (hbmp_bright, hbmp_dim, hbmp_back, pen_border, pen_cross, brush_pill, pen_pill, font_hud):
                if obj:
                    _gdi32.DeleteObject(obj)
            for dc in (dc_bright, dc_dim, dc_back):
                if dc:
                    _gdi32.DeleteDC(dc)

        res = state["result"]
        return res if isinstance(res, tuple) else None
