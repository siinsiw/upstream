"""Tactile skeuomorphic themes, stylesheet, Windows DWM chrome and embossed icons.

Each theme is a set of colour tokens; apply_theme() turns them into a QPalette (for native parts such as message
boxes and combo popups), the skeuomorphic stylesheet (bevels, specular gradients, recessed wells, machined tracks)
and native Windows title-bar colours. "system" follows the Windows light/dark setting."""
from __future__ import annotations

import ctypes
import hashlib
from ctypes import wintypes

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QFont, QGuiApplication, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication

from ..config import DATA_DIR

BRAND = "#1E6B57"

THEMES: dict[str, dict] = {
    "paper": dict(
        label="Paper", dark=False,
        bg="#EFECE5", surface="#FBF9F5", raised="#E5E0D6", text="#1B1A17", muted="#66625A", line="#CFC9BC",
        accent="#1E6B57", accent_hover="#175746", on_accent="#FFFFFF", accent_soft="#D9ECE3",
        danger="#A8412C", gh_bg="#24292F", gh_fg="#FFFFFF", wg_bg="#E2ECF6", wg_fg="#1D4C80",
        site_bg="#F3E5C6", site_fg="#6F4C0E",
    ),
    "graphite": dict(
        label="Graphite", dark=True,
        bg="#161615", surface="#222220", raised="#2C2C29", text="#ECE9E2", muted="#A29D93", line="#393834",
        accent="#4BB393", accent_hover="#62C6A6", on_accent="#0D1A15", accent_soft="#1D3E33",
        danger="#E2806A", gh_bg="#E8E8E6", gh_fg="#1B1B19", wg_bg="#1E3550", wg_fg="#AACBF0",
        site_bg="#45361B", site_fg="#F0CF8E",
    ),
    "midnight": dict(
        label="Midnight", dark=True,
        bg="#0E1424", surface="#172034", raised="#202B42", text="#E6E9F0", muted="#929BB0", line="#2D3952",
        accent="#E3A44A", accent_hover="#F0B865", on_accent="#1A1206", accent_soft="#3B2E19",
        danger="#F07A6A", gh_bg="#E5E8EF", gh_fg="#0D1220", wg_bg="#1B3050", wg_fg="#A8C8F0",
        site_bg="#3B2F17", site_fg="#F0D08E",
    ),
    "arctic": dict(
        label="Arctic", dark=False,
        bg="#E8EEF4", surface="#F8FAFC", raised="#DCE4EE", text="#15202B", muted="#556270", line="#C4D0DC",
        accent="#2461A6", accent_hover="#1C4E86", on_accent="#FFFFFF", accent_soft="#D9E6F4",
        danger="#B0392D", gh_bg="#1F2933", gh_fg="#FFFFFF", wg_bg="#DCF0EC", wg_fg="#1D5E55",
        site_bg="#F4E8CB", site_fg="#6A4C10",
    ),
    "dune": dict(
        label="Dune", dark=False,
        bg="#EDE3D5", surface="#FAF5ED", raised="#E2D5C2", text="#2A2119", muted="#6B5C4D", line="#D2C2AC",
        accent="#9C4626", accent_hover="#7F3A1D", on_accent="#FFFFFF", accent_soft="#EED6C7",
        danger="#982C3A", gh_bg="#2A2119", gh_fg="#FBF7F1", wg_bg="#E1E8EB", wg_fg="#2E5365",
        site_bg="#EADCB8", site_fg="#684A11",
    ),
    "moss": dict(
        label="Moss", dark=True,
        bg="#121713", surface="#1B221D", raised="#252E27", text="#E3E9DE", muted="#97A594", line="#323D34",
        accent="#A2C679", accent_hover="#B7D791", on_accent="#141F0F", accent_soft="#2A3B23",
        danger="#E0846A", gh_bg="#E3E9DE", gh_fg="#101411", wg_bg="#1E3245", wg_fg="#A8C8E7",
        site_bg="#3D3418", site_fg="#E9CF89",
    ),
    "contrast": dict(
        label="High contrast", dark=True,
        bg="#000000", surface="#000000", raised="#1F1F1F", text="#FFFFFF", muted="#DADADA", line="#FFFFFF",
        accent="#FFD400", accent_hover="#FFE45C", on_accent="#000000", accent_soft="#332B00",
        danger="#FF7070", gh_bg="#FFFFFF", gh_fg="#000000", wg_bg="#00314A", wg_fg="#9FE0FF",
        site_bg="#332B00", site_fg="#FFD400",
        disabled="#9A9A9A", disabled_dashed=True,    # muted is nearly the text colour here: dim, and dash the border
    ),
}
THEME_ORDER = ["system", "paper", "graphite", "midnight", "arctic", "dune", "moss", "contrast"]

_current: dict = THEMES["paper"]
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_BORDER_COLOR = 34
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36


def system_is_dark() -> bool:
    try:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:
        return False


def resolve(key: str) -> dict:
    if key == "system" or key not in THEMES:
        return THEMES["graphite" if system_is_dark() else "paper"]
    return THEMES[key]


def current() -> dict:
    return _current


def _blend(a: str, b: str, ratio: float) -> str:
    ca, cb = QColor(a), QColor(b)
    r = round(ca.red() * (1 - ratio) + cb.red() * ratio)
    g = round(ca.green() * (1 - ratio) + cb.green() * ratio)
    bl = round(ca.blue() * (1 - ratio) + cb.blue() * ratio)
    return QColor(r, g, bl).name()


def _lift(colour: str, amount: int) -> str:
    c = QColor(colour)
    return (c.lighter(100 + amount) if amount >= 0 else c.darker(100 - amount)).name()


def _colorref(hex_color: str) -> int:
    c = QColor(hex_color)
    return c.red() | (c.green() << 8) | (c.blue() << 16)


def apply_window_chrome(widget, t: dict | None = None) -> None:
    """Sync the native Windows 10/11 title bar & frame with the active theme (dark mode + matched caption colour)."""
    if widget is None or QGuiApplication.platformName() != "windows":
        return
    t = t or _current
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return
        dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        dark = wintypes.DWORD(1 if t["dark"] else 0)
        dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), _DWMWA_USE_IMMERSIVE_DARK_MODE,
                                  ctypes.byref(dark), ctypes.sizeof(dark))
        for attr, token in ((_DWMWA_CAPTION_COLOR, "bg"), (_DWMWA_TEXT_COLOR, "text"), (_DWMWA_BORDER_COLOR, "line")):
            val = wintypes.DWORD(_colorref(t[token]))
            dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), attr, ctypes.byref(val), ctypes.sizeof(val))
    except (AttributeError, OSError, RuntimeError, ValueError):
        pass


def palette_for(t: dict) -> QPalette:
    p = QPalette()
    roles = {
        QPalette.Window: t["bg"], QPalette.WindowText: t["text"], QPalette.Base: t["surface"],
        QPalette.AlternateBase: t["raised"], QPalette.Text: t["text"], QPalette.Button: t["surface"],
        QPalette.ButtonText: t["text"], QPalette.Highlight: t["accent"], QPalette.HighlightedText: t["on_accent"],
        QPalette.ToolTipBase: t["surface"], QPalette.ToolTipText: t["text"], QPalette.PlaceholderText: t["muted"],
        QPalette.Link: t["accent"], QPalette.BrightText: t["danger"],
    }
    for role, colour in roles.items():
        p.setColor(role, QColor(colour))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(t["muted"]))
    return p


def apply_theme(app, key: str) -> dict:
    global _current
    _current = resolve(key)
    app.setPalette(palette_for(_current))
    app.setStyleSheet(stylesheet(_current, _glyphs(_current)))
    if isinstance(app, QApplication):
        for w in app.topLevelWidgets():
            if w.isWindow():
                apply_window_chrome(w, _current)
    return _current


def _glyphs(t: dict) -> dict:
    """Check mark and dropdown chevron in the theme's colours, drawn once to PNG
    because stylesheets can only take images by file path."""
    folder = DATA_DIR / "theme"
    shapes = {
        "check": (t["on_accent"], [(7, 16.5), (13, 22.5), (25, 10)]),
        "chevron": (t["muted"], [(9, 12), (16, 19), (23, 12)]),
    }
    paths = {}
    for name, (colour, points) in shapes.items():
        path = folder / f"{name}-{colour.lstrip('#')}.png"
        if not path.exists():
            folder.mkdir(parents=True, exist_ok=True)
            pm = QPixmap(32, 32)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(colour), 3.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            line = QPainterPath()
            line.moveTo(*points[0])
            for x, y in points[1:]:
                line.lineTo(x, y)
            p.drawPath(line)
            p.end()
            pm.save(str(path))
        paths[name] = path.as_posix()
    return paths


def _shade(colour: str, dark: bool) -> str:
    """A hover shade of a token: lighter on dark themes, darker on light ones."""
    c = QColor(colour)
    return (c.lighter(118) if dark else c.darker(118)).name()


def _skeuo_tokens(t: dict) -> dict:
    """Derive tactile skeuomorphic bevel, specular highlight, shadow rim and recessed-well tokens from a theme."""
    hc = bool(t.get("disabled_dashed"))
    dark = bool(t["dark"])
    if hc:
        return dict(
            canvas_hi=t["bg"], canvas_lo=t["bg"],
            card_hi=t["surface"], card_lo=t["surface"],
            btn_hi=t["surface"], btn_lo=t["surface"],
            btn_hover_hi=t["raised"], btn_hover_lo=t["raised"],
            btn_press_hi=t["raised"], btn_press_lo=t["bg"],
            accent_hi=t["accent"], accent_lo=t["accent"],
            accent_hover_hi=t["accent_hover"], accent_hover_lo=t["accent_hover"],
            accent_rim_hi=t["accent"], accent_rim_lo=t["accent"],
            danger_hi=t["danger"], danger_lo=t["danger"],
            danger_hover_hi=_shade(t["danger"], dark), danger_hover_lo=_shade(t["danger"], dark),
            danger_rim_hi=t["danger"], danger_rim_lo=t["danger"],
            soft_hi=t["accent_soft"], soft_lo=t["accent_soft"],
            bevel_hi=t["line"], bevel_lo=t["line"],
            well_bg=t["surface"], well_shadow=t["surface"],
            rail_hi=t["bg"], rail_lo=t["raised"],
            handle_hi=t["line"], handle_lo=t["line"],
        )
    if dark:
        return dict(
            canvas_hi=_lift(t["bg"], 12), canvas_lo=_lift(t["bg"], -14),
            card_hi=_lift(t["surface"], 12), card_lo=_lift(t["surface"], -10),
            btn_hi=_lift(t["raised"], 14), btn_lo=_lift(t["surface"], -8),
            btn_hover_hi=_lift(t["raised"], 24), btn_hover_lo=_lift(t["surface"], 2),
            btn_press_hi=_lift(t["bg"], -8), btn_press_lo=_lift(t["surface"], -4),
            accent_hi=_lift(t["accent"], 14), accent_lo=_lift(t["accent"], -14),
            accent_hover_hi=_lift(t["accent_hover"], 10), accent_hover_lo=_lift(t["accent"], -6),
            accent_rim_hi=_lift(t["accent"], 30), accent_rim_lo=_lift(t["accent"], -34),
            danger_hi=_lift(t["danger"], 12), danger_lo=_lift(t["danger"], -14),
            danger_hover_hi=_lift(_shade(t["danger"], dark), 8), danger_hover_lo=_lift(t["danger"], -6),
            danger_rim_hi=_lift(t["danger"], 28), danger_rim_lo=_lift(t["danger"], -34),
            soft_hi=_lift(t["accent_soft"], 16), soft_lo=_lift(t["accent_soft"], -12),
            bevel_hi=_blend(t["line"], "#FFFFFF", 0.16), bevel_lo="#070707",
            well_bg=_lift(t["bg"], -16), well_shadow="#050505",
            rail_hi=_lift(t["bg"], -18), rail_lo=_lift(t["bg"], 8),
            handle_hi=_lift(t["raised"], 18), handle_lo=_lift(t["surface"], -8),
        )
    return dict(
        canvas_hi=_blend(t["bg"], "#FFFFFF", 0.25), canvas_lo=_lift(t["bg"], -4),
        card_hi="#FFFFFF", card_lo=_blend(t["surface"], t["raised"], 0.35),
        btn_hi="#FFFFFF", btn_lo=_blend(t["surface"], t["raised"], 0.72),
        btn_hover_hi="#FFFFFF", btn_hover_lo=_blend(t["raised"], t["line"], 0.25),
        btn_press_hi=_blend(t["raised"], t["line"], 0.45), btn_press_lo=t["surface"],
        accent_hi=_lift(t["accent"], 16), accent_lo=_lift(t["accent"], -16),
        accent_hover_hi=_lift(t["accent_hover"], 14), accent_hover_lo=_lift(t["accent_hover"], -14),
        accent_rim_hi=_blend(t["accent"], "#FFFFFF", 0.28), accent_rim_lo=_lift(t["accent"], -36),
        danger_hi=_lift(t["danger"], 14), danger_lo=_lift(t["danger"], -16),
        danger_hover_hi=_lift(_shade(t["danger"], dark), 10), danger_hover_lo=_lift(_shade(t["danger"], dark), -14),
        danger_rim_hi=_blend(t["danger"], "#FFFFFF", 0.26), danger_rim_lo=_lift(t["danger"], -36),
        soft_hi=_blend(t["accent_soft"], "#FFFFFF", 0.38), soft_lo=_blend(t["accent_soft"], t["accent"], 0.08),
        bevel_hi="#FFFFFF", bevel_lo=_blend(t["line"], "#000000", 0.18),
        well_bg=_blend(t["bg"], t["line"], 0.28), well_shadow=_blend(t["line"], "#000000", 0.14),
        rail_hi=_blend(t["raised"], t["line"], 0.45), rail_lo=_blend(t["bg"], "#FFFFFF", 0.35),
        handle_hi=_blend(t["line"], "#FFFFFF", 0.35), handle_lo=_blend(t["line"], t["muted"], 0.35),
    )


def stylesheet(t: dict, glyphs: dict) -> str:
    s = _skeuo_tokens(t)
    hc = bool(t.get("disabled_dashed"))
    # muted text (protected rows) keeps 4.5:1 on bg in every theme but not on raised; High contrast has bg == surface
    row_hover = t["bg"] if t["bg"] != t["surface"] else t["raised"]
    off = t.get("disabled", t["muted"])
    # High-contrast disabled buttons use a dashed border and keep exact enabled dimensions (tested by test_theme_focus).
    dash = f"border: 1px dashed {off};" if hc else ""
    dash_flat = f"border: 1px dashed {off}; padding: 6px 15px;" if hc else ""
    primary_border = "border: none;" if hc else (
        f"border: 1px solid {s['accent_rim_lo']}; border-top-color: {s['accent_rim_hi']}; border-bottom-width: 2px;"
    )
    primary_pad = "padding: 7px 16px;" if hc else "padding: 6px 15px 5px 15px;"
    primary_dis_pad = dash_flat if hc else f"border: 1px solid {t['line']}; border-bottom-width: 2px; padding: 6px 15px 5px 15px;"
    danger_border = "border: none;" if hc else (
        f"border: 1px solid {s['danger_rim_lo']}; border-top-color: {s['danger_rim_hi']}; border-bottom-width: 2px;"
    )
    plain_border = f"border: 1px solid {t['line']};" if hc else (
        f"border: 1px solid {t['line']}; border-top-color: {s['bevel_hi']}; border-bottom: 2px solid {s['bevel_lo']};"
    )
    plain_pad = "padding: 7px 16px;" if hc else "padding: 6px 15px 5px 15px;"
    card_border = f"border: 1px solid {t['line']};" if hc else (
        f"border: 1px solid {t['line']}; border-top-color: {s['bevel_hi']}; border-bottom: 2px solid {s['bevel_lo']};"
    )
    well_border = f"border: 1px solid {t['line']};" if hc else (
        f"border: 1px solid {t['line']}; border-top-color: {s['bevel_lo']}; border-bottom-color: {s['bevel_hi']};"
    )
    return f"""
    QWidget {{ color: {t['text']}; font-family: "Vazirmatn", "Segoe UI", "Tahoma"; font-size: 10pt; }}
    QMainWindow, #root, QDialog {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {t['bg']}, stop:0.18 {s['canvas_hi']}, stop:1 {s['canvas_lo']});
    }}
    #title {{ font-size: 22pt; font-weight: 700; }}
    #subtitle, #footer, #hint {{ color: {t['muted']}; }}
    #section {{ color: {t['muted']}; font-size: 9pt; font-weight: 700; letter-spacing: 0.3px; }}

    /* Tactile raised skeuomorphic buttons */
    QPushButton {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['btn_hi']}, stop:0.5 {t['surface']}, stop:1 {s['btn_lo']});
        {plain_border}
        border-radius: 9px;
        {plain_pad}
    }}
    QPushButton:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['btn_hover_hi']}, stop:1 {s['btn_hover_lo']});
    }}
    QPushButton:pressed {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['btn_press_hi']}, stop:1 {s['btn_press_lo']});
        border-top-color: {s['bevel_lo']};
        border-bottom-color: {s['bevel_hi']};
    }}
    QPushButton:focus {{ border-color: {t['accent']}; }}
    QPushButton:disabled {{ background: {t['raised']}; color: {off}; {dash} }}

    QPushButton#primary {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['accent_hi']}, stop:0.52 {t['accent']}, stop:1 {s['accent_lo']});
        color: {t['on_accent']};
        {primary_border}
        {primary_pad}
        font-weight: 600;
    }}
    QPushButton#primary:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['accent_hover_hi']}, stop:1 {s['accent_hover_lo']});
    }}
    QPushButton#primary:pressed {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['accent_lo']}, stop:1 {t['accent']});
    }}
    QPushButton#primary:disabled {{ background: {t['raised']}; color: {off}; {primary_dis_pad} }}

    QPushButton#danger {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['danger_hi']}, stop:0.52 {t['danger']}, stop:1 {s['danger_lo']});
        color: {t['on_accent']};
        {danger_border}
        {primary_pad}
        font-weight: 600;
    }}
    QPushButton#danger:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['danger_hover_hi']}, stop:1 {s['danger_hover_lo']});
    }}
    QPushButton#danger:pressed {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['danger_lo']}, stop:1 {t['danger']});
    }}
    QPushButton#danger:disabled {{ background: {t['raised']}; color: {off}; {primary_dis_pad} }}

    /* Row action buttons (focus ring keeps exact geometry and colour contract) */
    QPushButton#rowAction {{ padding: 6px 14px; min-width: 92px; border-radius: 8px; border: 1px solid {t['line']}; border-top-color: {s['bevel_hi']}; border-bottom-color: {s['bevel_lo']}; }}
    QPushButton#rowAction[tone="accent"] {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['soft_hi']}, stop:1 {s['soft_lo']});
        color: {t['accent']};
        border: 1px solid {t['accent_soft']};
        border-top-color: {s['bevel_hi']};
        border-bottom-color: {s['bevel_lo']};
        font-weight: 600;
    }}
    QPushButton#rowAction[tone="accent"]:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['accent_hi']}, stop:1 {s['accent_lo']});
        color: {t['on_accent']};
        border: 1px solid {t['accent']};
    }}
    QPushButton#rowAction:focus, QPushButton#rowAction[tone="accent"]:focus {{ border: 2px solid {t['accent']}; padding: 5px 13px; }}
    QPushButton#rowAction[tone="accent"]:focus:hover {{ border: 2px solid {t['on_accent']}; padding: 5px 13px; }}

    QPushButton#link {{ background: transparent; border: 2px solid transparent; border-radius: 6px; color: {t['muted']}; padding: 2px 6px; }}
    QPushButton#link:hover {{ color: {t['text']}; background: {t['raised']}; }}
    QPushButton#link:focus {{ border-color: {t['accent']}; color: {t['text']}; }}

    /* Recessed tactile tab rail and raised active pill */
    QFrame#tabRail {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['rail_hi']}, stop:1 {s['rail_lo']});
        {well_border}
        border-radius: 10px;
    }}
    QPushButton#seg {{
        background: transparent;
        border: 2px solid transparent;
        border-top-left-radius: 7px;
        border-top-right-radius: 7px;
        border-bottom-left-radius: 0;
        border-bottom-right-radius: 0;
        padding: 5px 10px;
        color: {t['muted']};
    }}
    QPushButton#seg:hover {{ color: {t['text']}; }}
    QPushButton#seg:checked {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['btn_hi']}, stop:1 {s['btn_lo']});
        color: {t['text']};
        border: 2px solid transparent;
        border-bottom: 2px solid {t['accent']};
        font-weight: 600;
    }}
    QPushButton#seg:focus {{ border: 2px solid {t['accent']}; }}

    /* Settings sidebar navigation buttons */
    QPushButton#navBtn {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 8px;
        padding: 8px 12px;
        text-align: left;
        color: {t['muted']};
        font-weight: 500;
    }}
    QPushButton#navBtn:hover {{ color: {t['text']}; background: {t['raised']}; }}
    QPushButton#navBtn:checked {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['btn_hi']}, stop:1 {s['btn_lo']});
        color: {t['text']};
        border: 1px solid {t['line']};
        border-top-color: {s['bevel_hi']};
        border-bottom: 2px solid {t['accent']};
        font-weight: 600;
    }}
    QPushButton#navBtn:focus {{ border: 2px solid {t['accent']}; padding: 7px 11px; }}

    /* Recessed tactile inputs & readouts */
    QLineEdit, QPlainTextEdit, QTextBrowser {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['well_bg']}, stop:0.14 {t['surface']}, stop:1 {t['surface']});
        {well_border}
        border-radius: 8px;
        padding: 6px 10px;
        selection-background-color: {t['accent']};
        selection-color: {t['on_accent']};
        placeholder-text-color: {t['muted']};
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QTextBrowser:focus {{ border: 1px solid {t['accent']}; }}
    QLineEdit:disabled {{ background: transparent; color: {off}; border-color: {t['line']}; }}
    QLineEdit:read-only {{ font-family: Consolas, "Segoe UI"; font-size: 9pt; }}
    QPlainTextEdit#log {{ font-family: Consolas, "Segoe UI"; font-size: 9pt; color: {t['muted']}; }}

    QComboBox {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['btn_hi']}, stop:0.5 {t['surface']}, stop:1 {s['btn_lo']});
        {plain_border}
        border-radius: 8px;
        padding: 5px 10px;
        min-width: 170px;
    }}
    QComboBox:hover, QComboBox:focus {{ border-color: {t['accent']}; }}
    QComboBox::drop-down {{ border: none; width: 26px; }}
    QComboBox::down-arrow {{ image: url("{glyphs['chevron']}"); width: 12px; height: 12px; }}
    QComboBox QAbstractItemView {{
        background: {t['surface']};
        border: 1px solid {t['line']};
        border-radius: 6px;
        outline: none;
        selection-background-color: {t['accent']};
        selection-color: {t['on_accent']};
        padding: 4px;
    }}
    QComboBox::item:selected {{ background: {t['accent']}; color: {t['on_accent']}; }}

    /* Recessed tactile checkbox wells */
    QCheckBox {{ spacing: 10px; }}
    QCheckBox::indicator {{
        width: 16px; height: 16px;
        border: 1px solid {t['muted']};
        border-top-color: {s['bevel_lo']};
        border-bottom-color: {s['bevel_hi']};
        border-radius: 4px;
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['well_bg']}, stop:1 {t['surface']});
    }}
    QCheckBox::indicator:hover {{ border-color: {t['accent']}; }}
    QCheckBox::indicator:checked {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['accent_hi']}, stop:1 {s['accent_lo']});
        border-color: {t['accent']};
        image: url("{glyphs['check']}");
    }}
    QCheckBox::indicator:focus {{ border: 2px solid {t['accent']}; }}
    QCheckBox::indicator:checked:focus {{ border: 2px solid {t['text']}; }}

    QListWidget {{ background: transparent; border: none; outline: none; }}
    QListWidget::item, QListWidget::item:selected, QListWidget::item:hover {{ background: transparent; border: none; }}
    QListWidget#versions::item {{ padding: 6px 10px; border-radius: 6px; }}
    QListWidget#versions::item:hover {{ background: {t['raised']}; }}
    QListWidget#versions::item:selected, QListWidget#versions::item:selected:hover {{ background: {t['accent']}; color: {t['on_accent']}; }}

    /* Physical raised skeuomorphic app cards & group cards */
    #row, QFrame#card {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['card_hi']}, stop:0.55 {t['surface']}, stop:1 {s['card_lo']});
        {card_border}
        border-radius: 11px;
    }}
    #row:hover {{ border-color: {t['muted']}; border-bottom-color: {s['bevel_lo']}; }}
    #appName {{ font-size: 10.5pt; font-weight: 600; }}
    #meta {{ color: {t['muted']}; font-size: 9pt; }}
    #oldVer, #arrow {{ color: {t['muted']}; }}
    #newVer {{ color: {t['accent']}; font-weight: 600; }}
    QLabel[tone="muted"] {{ color: {t['muted']}; }}
    QLabel[tone="accent"] {{ color: {t['accent']}; font-weight: 600; }}
    QLabel[tone="danger"] {{ color: {t['danger']}; }}
    #dlgTitle {{ font-size: 14pt; font-weight: 700; }}
    #dlgTitle[tone="accent"] {{ color: {t['accent']}; }}
    #dlgTitle[tone="danger"] {{ color: {t['danger']}; }}

    /* Engraved tactile notice plaques & live strips */
    QFrame#notice {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['rail_hi']}, stop:1 {t['raised']});
        {well_border}
        border-radius: 10px;
    }}
    QFrame#notice[tone="danger"] {{ border-color: {t['danger']}; }}
    QFrame#notice[tone="accent"] {{ border-color: {t['accent']}; }}
    QFrame#inspector {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['card_hi']}, stop:1 {s['card_lo']});
        {card_border}
        border-radius: 11px;
    }}

    #badge {{ border-radius: 5px; padding: 1px 7px; font-size: 8.5pt; font-weight: 600; }}
    #badge[source="github"] {{ background: {t['gh_bg']}; color: {t['gh_fg']}; }}
    #badge[source="winget"] {{ background: {t['wg_bg']}; color: {t['wg_fg']}; border: 1px solid {t['wg_bg']}; }}
    #badge[source="site"] {{ background: {t['site_bg']}; color: {t['site_fg']}; border: 1px solid {t['site_bg']}; }}

    /* Recessed machined progress groove + glossy bar */
    QProgressBar {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['well_shadow']}, stop:1 {s['well_bg']});
        border: 1px solid {t['line']};
        border-top-color: {s['bevel_lo']};
        border-bottom-color: {s['bevel_hi']};
        border-radius: 3px;
    }}
    QProgressBar::chunk {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['accent_hi']}, stop:1 {s['accent_lo']});
        border-radius: 2px;
    }}

    QToolButton#more {{ border: 2px solid transparent; border-radius: 7px; padding: 0 6px; font-size: 14pt; color: {t['muted']}; }}
    QToolButton#more:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['btn_hi']}, stop:1 {s['btn_lo']});
        color: {t['text']};
    }}
    QToolButton#more:focus {{ border-color: {t['accent']}; color: {t['text']}; }}
    QToolButton#more::menu-indicator {{ image: none; width: 0; }}
    QMenu {{ background: {t['surface']}; border: 1px solid {t['line']}; border-bottom: 2px solid {s['bevel_lo']}; border-radius: 8px; padding: 5px; }}
    QMenu::item {{ padding: 6px 22px; border-radius: 5px; }}
    QMenu::item:selected {{ background: {t['accent']}; color: {t['on_accent']}; }}
    QMenu::separator {{ height: 1px; background: {t['line']}; margin: 4px 6px; }}

    QTreeWidget {{
        background: {t['surface']};
        {well_border}
        border-radius: 10px;
        outline: none;
        padding: 2px;
    }}
    QTreeWidget::item {{ padding: 5px 6px; border: none; }}
    QTreeWidget::item:hover {{ background: {row_hover}; }}
    QTreeWidget::item:selected, QTreeWidget::item:selected:hover {{ background: {t['accent']}; color: {t['on_accent']}; }}
    QHeaderView {{ background: transparent; }}
    QHeaderView::section {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['btn_hi']}, stop:1 {s['btn_lo']});
        color: {t['muted']};
        border: none;
        border-bottom: 1px solid {t['line']};
        padding: 6px 8px;
        font-size: 9pt;
        font-weight: 600;
    }}

    /* Machined vertical AND horizontal scrollbars */
    QScrollBar:vertical {{ background: transparent; width: 11px; margin: 2px 0; }}
    QScrollBar::handle:vertical {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {s['handle_hi']}, stop:1 {s['handle_lo']});
        border: 1px solid {t['line']};
        border-radius: 5px;
        min-height: 36px;
    }}
    QScrollBar::handle:vertical:hover {{ background: {t['muted']}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

    QScrollBar:horizontal {{ background: transparent; height: 11px; margin: 0 2px; }}
    QScrollBar::handle:horizontal {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {s['handle_hi']}, stop:1 {s['handle_lo']});
        border: 1px solid {t['line']};
        border-radius: 5px;
        min-width: 36px;
    }}
    QScrollBar::handle:horizontal:hover {{ background: {t['muted']}; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}

    QSplitter::handle {{ background: transparent; width: 10px; }}
    QSplitter::handle:hover {{ background: {t['raised']}; border-radius: 4px; }}

    #emptyTitle {{ font-size: 17pt; font-weight: 600; }}
    #emptyText {{ color: {t['muted']}; }}
    QToolTip {{ background: {t['surface']}; color: {t['text']}; border: 1px solid {t['line']}; border-bottom: 2px solid {s['bevel_lo']}; border-radius: 6px; padding: 6px 8px; }}
    """


def repolish(widget):
    widget.style().unpolish(widget)
    widget.style().polish(widget)


_AVATAR_TONES = ["#6B7F5E", "#7A6A55", "#5D7480", "#80605E", "#6E6684", "#5F7C72", "#857A4E"]
_win_icon_api = None


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
    ]


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD), ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP), ("hbmColor", wintypes.HBITMAP),
    ]


def _icon_apis():
    global _win_icon_api
    if _win_icon_api is not None:
        return _win_icon_api
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        user32.PrivateExtractIconsW.argtypes = [
            wintypes.LPCWSTR, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(wintypes.HICON), ctypes.POINTER(wintypes.UINT), wintypes.UINT, wintypes.UINT,
        ]
        user32.PrivateExtractIconsW.restype = wintypes.UINT
        user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(_ICONINFO)]
        user32.GetIconInfo.restype = wintypes.BOOL
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        gdi32.GetDIBits.argtypes = [
            wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
        ]
        gdi32.GetDIBits.restype = ctypes.c_int
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        _win_icon_api = (user32, gdi32)
    except (AttributeError, OSError):
        _win_icon_api = (None, None)
    return _win_icon_api


def _fit_pixmap(raw: QPixmap, size: int, ratio: float) -> QPixmap:
    """Centre `raw` smoothly into an exact (size*ratio)x(size*ratio) transparent @ratio pixmap."""
    px = int(size * ratio)
    scaled = raw.scaled(px, px, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    out = QPixmap(px, px)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawPixmap((px - scaled.width()) // 2, (px - scaled.height()) // 2, scaled)
    p.end()
    out.setDevicePixelRatio(ratio)
    return out


def extract_file_icon(path: str, size: int = 36, ratio: float = 2.0, index: int = 0) -> QPixmap | None:
    """Extract a crisp high-res ARGB app icon from an .ico, .png, .exe or .dll file via Win32 PrivateExtractIconsW."""
    if not path:
        return None
    low = path.lower()
    if low.endswith((".ico", ".png", ".svg")):
        ic = QIcon(path)
        if not ic.isNull():
            want = max(128, int(size * ratio))
            raw = ic.pixmap(want, want)
            if not raw.isNull():
                return _fit_pixmap(raw, size, ratio)
        return None
    user32, gdi32 = _icon_apis()
    if user32 is None or gdi32 is None:
        return None
    hicons = (wintypes.HICON * 1)()
    ids = (wintypes.UINT * 1)()
    hicon = None
    got_size = 0
    for want in (128, 64, 48, 32):
        n = user32.PrivateExtractIconsW(path, index, want, want, hicons, ids, 1, 0)
        if n > 0 and hicons[0]:
            hicon = hicons[0]
            got_size = want
            break
    if not hicon:
        return None
    try:
        ii = _ICONINFO()
        if not user32.GetIconInfo(hicon, ctypes.byref(ii)):
            return None
        try:
            hdc = user32.GetDC(None)
            try:
                bmi = _BITMAPINFOHEADER()
                bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
                bmi.biWidth = got_size
                bmi.biHeight = -got_size    # top-down 32-bit BGRA DIB
                bmi.biPlanes = 1
                bmi.biBitCount = 32
                bmi.biCompression = 0       # BI_RGB
                buf = ctypes.create_string_buffer(got_size * got_size * 4)
                if not ii.hbmColor:
                    return None
                if not gdi32.GetDIBits(hdc, ii.hbmColor, 0, got_size, buf, ctypes.byref(bmi), 0):
                    return None
                data = bytearray(buf.raw)
                if not any(data[3::4]):     # legacy 24-bit icon: derive alpha from AND mask
                    mask_buf = ctypes.create_string_buffer(got_size * got_size * 4)
                    if ii.hbmMask and gdi32.GetDIBits(hdc, ii.hbmMask, 0, got_size, mask_buf, ctypes.byref(bmi), 0):
                        m = mask_buf.raw
                        for i in range(0, len(data), 4):
                            data[i + 3] = 0 if m[i] else 255
                    else:
                        for i in range(3, len(data), 4):
                            data[i] = 255
                img = QImage(bytes(data), got_size, got_size, got_size * 4, QImage.Format_ARGB32).copy()
                raw = QPixmap.fromImage(img)
                return _fit_pixmap(raw, size, ratio) if not raw.isNull() else None
            finally:
                user32.ReleaseDC(None, hdc)
        finally:
            if ii.hbmColor:
                gdi32.DeleteObject(ii.hbmColor)
            if ii.hbmMask:
                gdi32.DeleteObject(ii.hbmMask)
    finally:
        user32.DestroyIcon(hicon)


def letter_avatar(name: str, size: int = 36, ratio: float = 2.0) -> QPixmap:
    """Tactile embossed tile avatar with vertical light gradient, top bevel highlight and subtle engraved glyph shadow."""
    pm = QPixmap(int(size * ratio), int(size * ratio))
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.transparent)
    base = QColor(_AVATAR_TONES[int(hashlib.md5(name.encode()).hexdigest(), 16) % len(_AVATAR_TONES)])
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)

    rect = QRectF(0.5, 0.5, size - 1.0, size - 1.0)
    grad = QLinearGradient(QPointF(0, 0), QPointF(0, size))
    grad.setColorAt(0.0, base.lighter(118))
    grad.setColorAt(0.52, base)
    grad.setColorAt(1.0, base.darker(122))
    p.setBrush(grad)
    p.setPen(QPen(base.darker(135), 1.0))
    p.drawRoundedRect(rect, 9, 9)

    # Subtle upper-half specular sheen
    clip = QPainterPath()
    clip.addRoundedRect(rect.adjusted(0.8, 0.8, -0.8, -0.8), 8.2, 8.2)
    p.save()
    p.setClipPath(clip)
    sheen = QLinearGradient(QPointF(0, 0), QPointF(0, size * 0.52))
    sheen.setColorAt(0.0, QColor(255, 255, 255, 58))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(QRectF(0, 0, size, size * 0.52), sheen)
    p.restore()

    # Crisp inner top highlight rim
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(255, 255, 255, 65), 1.0))
    p.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), 8, 8)

    font = QFont("Segoe UI", int(size * 0.36))
    font.setBold(True)
    p.setFont(font)
    letter = next((ch for ch in name if ch.isalnum()), "?").upper()
    p.setPen(QColor(0, 0, 0, 75))
    p.drawText(QRectF(0, 1.0, size, size), Qt.AlignCenter, letter)
    p.setPen(QColor("#FFFFFF"))
    p.drawText(QRectF(0, 0, size, size), Qt.AlignCenter, letter)
    p.end()
    return pm


def _draw_app_icon(size: int) -> QPixmap:
    """Render Concept 1 ('Emerald Machined Stream') at `size`x`size` with full alpha transparency:
    chamfered metallic rim, satin anodized emerald squircle, recessed circular well, and two
    sculpted brushed-ivory rising chevrons."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)

    s = float(size)
    pad = max(0.5, s * 0.03)
    rect = QRectF(pad, pad, s - 2 * pad, s - 2 * pad)
    r = rect.width() * 0.24

    # 1. Precision-chamfered brushed metallic outer rim
    rim_grad = QLinearGradient(QPointF(0, rect.top()), QPointF(0, rect.bottom()))
    rim_grad.setColorAt(0.0, QColor("#C6DDD6"))
    rim_grad.setColorAt(0.18, QColor("#7EA99C"))
    rim_grad.setColorAt(0.52, QColor("#4A6E64"))
    rim_grad.setColorAt(0.85, QColor("#29453D"))
    rim_grad.setColorAt(1.0, QColor("#567A70"))
    p.setPen(QPen(QColor("#102922"), max(0.6, s * 0.012)))
    p.setBrush(rim_grad)
    p.drawRoundedRect(rect, r, r)

    # 2. Inner satin anodized emerald-teal squircle body
    rim_w = max(1.0, s * 0.032)
    body = rect.adjusted(rim_w, rim_w, -rim_w, -rim_w)
    body_r = max(1.0, r - rim_w * 0.72)
    body_grad = QLinearGradient(QPointF(0, body.top()), QPointF(0, body.bottom()))
    body_grad.setColorAt(0.0, QColor("#3A967E"))
    body_grad.setColorAt(0.32, QColor("#247762"))
    body_grad.setColorAt(0.72, QColor("#165545"))
    body_grad.setColorAt(1.0, QColor("#0E3C30"))
    p.setPen(QPen(QColor(12, 42, 34, 160), max(0.5, s * 0.01)))
    p.setBrush(body_grad)
    p.drawRoundedRect(body, body_r, body_r)

    # Soft directional satin highlight along top edge of emerald body
    body_clip = QPainterPath()
    body_clip.addRoundedRect(body, body_r, body_r)
    p.save()
    p.setClipPath(body_clip)
    top_glow = QLinearGradient(QPointF(0, body.top()), QPointF(0, body.top() + body.height() * 0.42))
    top_glow.setColorAt(0.0, QColor(215, 250, 238, 65))
    top_glow.setColorAt(1.0, QColor(215, 250, 238, 0))
    p.fillRect(body, top_glow)
    p.restore()

    # 3. Softly recessed circular machined well (skipped below 20 px so the chevrons dominate cleanly)
    cx, cy = s / 2.0, s / 2.0
    if size >= 24:
        well_r = s * 0.345
        well_rect = QRectF(cx - well_r, cy - well_r, well_r * 2, well_r * 2)

        # Outer lip shadow (top dark, bottom subtle light catch)
        lip_grad = QLinearGradient(QPointF(cx, well_rect.top()), QPointF(cx, well_rect.bottom()))
        lip_grad.setColorAt(0.0, QColor("#092A21"))
        lip_grad.setColorAt(0.45, QColor("#134B3D"))
        lip_grad.setColorAt(1.0, QColor("#4BA48D"))
        p.setPen(QPen(lip_grad, max(1.2, s * 0.028)))
        well_fill = QLinearGradient(QPointF(cx, well_rect.top()), QPointF(cx, well_rect.bottom()))
        well_fill.setColorAt(0.0, QColor("#104437"))
        well_fill.setColorAt(0.48, QColor("#1D6755"))
        well_fill.setColorAt(1.0, QColor("#297D67"))
        p.setBrush(well_fill)
        p.drawEllipse(well_rect)

        # Subtle inner shadow crescent at top of well
        well_clip = QPainterPath()
        well_clip.addEllipse(well_rect)
        p.save()
        p.setClipPath(well_clip)
        in_sh = QRadialGradient(QPointF(cx, cy + well_r * 0.14), well_r * 1.04)
        in_sh.setColorAt(0.0, QColor(0, 0, 0, 0))
        in_sh.setColorAt(0.82, QColor(0, 0, 0, 0))
        in_sh.setColorAt(1.0, QColor(5, 25, 20, 120))
        p.fillRect(well_rect, in_sh)
        p.restore()

    # 4. Two sculpted brushed-ivory rising chevrons (45-degree crisp proportions)
    stroke = max(2.2, s * (0.115 if size <= 24 else 0.105))
    wing = s * (0.205 if size <= 24 else 0.175)
    lift = s * (0.165 if size <= 24 else 0.160)
    top_y = cy - s * 0.175
    bot_y = cy + s * 0.020

    def chevron_path(apex_y: float) -> QPainterPath:
        path = QPainterPath()
        path.moveTo(cx - wing, apex_y + lift)
        path.lineTo(cx, apex_y)
        path.lineTo(cx + wing, apex_y + lift)
        return path

    p.setBrush(Qt.NoBrush)
    for apex_y in (top_y, bot_y):
        path = chevron_path(apex_y)
        # Soft drop shadow cast into the recessed emerald well
        p.save()
        p.translate(0, max(0.8, s * 0.026))
        p.setPen(QPen(QColor(5, 26, 20, 130), stroke * 1.04, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)
        p.restore()

        # Main sculpted ivory chevron with vertical light gradient
        ch_grad = QLinearGradient(QPointF(cx, apex_y - stroke * 0.5), QPointF(cx, apex_y + lift + stroke * 0.5))
        ch_grad.setColorAt(0.0, QColor("#FFFFFF"))
        ch_grad.setColorAt(0.55, QColor("#F3F0E8"))
        ch_grad.setColorAt(1.0, QColor("#DAD5C8"))
        p.setPen(QPen(ch_grad, stroke, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)

        # Subtle upper specular highlight thread on larger sizes
        if size >= 48:
            p.save()
            p.translate(0, -max(0.5, s * 0.012))
            p.setPen(QPen(QColor(255, 255, 255, 140), max(1.0, stroke * 0.24), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(path)
            p.restore()

    p.end()
    return pm


def app_icon() -> QIcon:
    """Concept 1 ('Emerald Machined Stream'): chamfered emerald squircle with sculpted rising double-chevron."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(_draw_app_icon(size))
    return icon


def _ico_dib_frame(pm: QPixmap) -> bytes:
    """Encode a QPixmap as a standard 32-bit BGRA BMP DIB + 1-bpp AND mask for Windows .ico frames."""
    import struct

    img = pm.toImage().convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    # DIB pixel rows are stored bottom-up; ARGB32 on little-endian is B, G, R, A bytes.
    stride = w * 4
    bpl = img.bytesPerLine()
    raw = memoryview(img.constBits())
    xor_rows = bytearray(stride * h)
    for y in range(h):
        src_off = (h - 1 - y) * bpl
        xor_rows[y * stride:(y + 1) * stride] = raw[src_off:src_off + stride]
    # 1-bpp AND mask, 32-bit padded per row (all zeros because alpha channel carries transparency).
    mask_stride = ((w + 31) // 32) * 4
    and_mask = bytes(mask_stride * h)
    # BITMAPINFOHEADER (40 bytes); biHeight is 2*h for XOR + AND masks combined.
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, len(xor_rows) + len(and_mask), 0, 0, 0, 0)
    return header + bytes(xor_rows) + and_mask


def save_app_ico(path: str) -> None:
    """Write a true multi-size Windows .ico (16..128 px 32-bit DIB + 256 px PNG) for Explorer, Start and Taskbar."""
    import struct

    sizes = (16, 24, 32, 48, 64, 128, 256)
    frames: list[tuple[int, bytes]] = []
    for sz in sizes:
        pm = _draw_app_icon(sz)
        if sz >= 256:
            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(QIODevice.WriteOnly)
            pm.save(buf, "PNG")
            frames.append((sz, bytes(ba)))
        else:
            frames.append((sz, _ico_dib_frame(pm)))

    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = []
    for sz, payload in frames:
        w = 0 if sz >= 256 else sz
        entries.append(struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(payload), offset))
        offset += len(payload)
    with open(path, "wb") as fh:
        fh.write(header)
        for entry in entries:
            fh.write(entry)
        for _, payload in frames:
            fh.write(payload)
