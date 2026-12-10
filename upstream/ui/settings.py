"""Settings: tactile skeuomorphic categorized sidebar + raised cards for language, theme (live preview cards),
source options, release cooldown, install safety, background, history, security badges, rules backup and cleanup.

Every control applies at once: it writes the settings store and saves, like the checkboxes always did."""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPushButton, QScrollArea, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from .. import background, history
from ..i18n import LANGUAGES, N_, tr, trn
from .theme import THEME_ORDER, THEMES, apply_window_chrome, current, repolish

log = logging.getLogger("upstream.ui.settings")

# (settings key, title, one-line explanation, [(stored value, label)]): the first value is the default
POLICIES = (
    ("publisher_policy", N_("Publisher check"),
     N_("When an update isn't verifiably signed by the app's usual publisher."),
     (("ask", N_("Ask me")), ("block", N_("Block the update")), ("off", N_("Don't check")))),
    ("close_apps_policy", N_("Running apps"),
     N_("When an app is open while it is being updated."),
     (("ask", N_("Ask me")), ("auto", N_("Close it automatically")), ("never", N_("Leave it to the installer")))),
    ("metered_policy", N_("Metered connection"),
     N_("When Windows marks your connection as metered (limited data)."),
     (("ask", N_("Ask me")), ("skip", N_("Skip the update")), ("ignore", N_("Update anyway")))),
    ("battery_policy", N_("Battery"),
     N_("When your PC is unplugged and the battery is low or battery saver is on."),
     (("ask", N_("Ask me")), ("skip", N_("Skip the update")), ("ignore", N_("Update anyway")))),
)
PROXY_MODES = (("system", N_("Use Windows settings")), ("none", N_("No proxy")), ("custom", N_("Custom address")))
PROXY_EXAMPLE = "http://proxy.example.com:8080"
TIMEOUT_MINUTES = (0, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240)   # 0: wait for ever
DEFAULT_TIMEOUT = 30
CHECK_HOURS = (0, 1, 3, 6, 12, 24)                    # 0: no scheduled check
COOLDOWN_HOURS = (0, 24, 48, 72)                      # 0: offer new releases right away
BACKUP_DAYS = (7, 14, 30, 60, 90, 180, 365)
DEFAULT_BACKUP_DAYS = 30
CONTROL_WIDTH = 220


def proxy_address(text: str) -> str | None:
    """'host:port' or an http(s) URL, optionally with user:pass@, as a full URL; None if it cannot be a proxy."""
    text = text.strip()
    if not text or any(ch.isspace() for ch in text):
        return None
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urlsplit(text)
        parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.path.strip("/") or parts.query or parts.fragment:
        return None
    return text.rstrip("/")


def _timeout_minutes(value) -> int:
    """The stored limit as whole minutes; a hand-edited value that makes no sense becomes the default."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return DEFAULT_TIMEOUT
    try:
        return max(0, int(value))
    except (ValueError, OverflowError):
        return DEFAULT_TIMEOUT


def _count(value, default: int) -> int:
    """A stored whole number (hours, days); a hand-edited value that makes no sense becomes the default."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        return max(0, int(value))
    except (ValueError, OverflowError):
        return default


def _draw_preview(p: QPainter, area: QRectF, t: dict):
    """A miniature tactile skeuomorphic app row in the theme's colours."""
    bg = QColor(t["bg"])
    grad = QLinearGradient(QPointF(area.left(), area.top()), QPointF(area.left(), area.bottom()))
    grad.setColorAt(0.0, bg.lighter(108) if not t["dark"] else bg.lighter(115))
    grad.setColorAt(1.0, bg.darker(106))
    p.fillRect(area, grad)

    row = QRectF(area.left() + 9, area.top() + 12, area.width() - 18, 34)
    # Subtle physical shadow under miniature card
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(0, 0, 0, 65 if t["dark"] else 28))
    p.drawRoundedRect(row.translated(0, 1.5), 6, 6)

    surf = QColor(t["surface"])
    cgrad = QLinearGradient(QPointF(row.left(), row.top()), QPointF(row.left(), row.bottom()))
    cgrad.setColorAt(0.0, surf.lighter(110))
    cgrad.setColorAt(1.0, surf.darker(106))
    p.setPen(QPen(QColor(t["line"]), 1))
    p.setBrush(cgrad)
    p.drawRoundedRect(row, 6, 6)

    # Embossed avatar tile
    p.setPen(Qt.NoPen)
    av = QRectF(row.left() + 7, row.top() + 10, 14, 14)
    av_c = QColor(t["muted"])
    agrad = QLinearGradient(av.topLeft(), av.bottomLeft())
    agrad.setColorAt(0.0, av_c.lighter(120))
    agrad.setColorAt(1.0, av_c.darker(120))
    p.setBrush(agrad)
    p.drawRoundedRect(av, 4, 4)

    p.setBrush(QColor(t["text"]))
    p.drawRoundedRect(QRectF(row.left() + 27, row.top() + 11, 34, 4), 2, 2)
    p.setBrush(QColor(t["muted"]))
    p.drawRoundedRect(QRectF(row.left() + 27, row.top() + 19, 22, 4), 2, 2)

    # Glossy accent pill button
    pill = QRectF(row.right() - 28, row.top() + 11, 21, 11)
    ac = QColor(t["accent"])
    pgrad = QLinearGradient(pill.topLeft(), pill.bottomLeft())
    pgrad.setColorAt(0.0, ac.lighter(118))
    pgrad.setColorAt(1.0, ac.darker(118))
    p.setBrush(pgrad)
    p.drawRoundedRect(pill, 5, 5)


class ThemeCard(QAbstractButton):
    PREVIEW_H = 58

    def __init__(self, key: str):
        super().__init__()
        self.key = key
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(QSize(124, 90))
        self.setAttribute(Qt.WA_Hover)

    def label(self) -> str:
        return tr("System") if self.key == "system" else tr(THEMES[self.key]["label"])

    def paintEvent(self, event):
        cur = current()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        outer = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        clip = QPainterPath()
        clip.addRoundedRect(outer, 10, 10)
        p.setClipPath(clip)

        preview = QRectF(outer.left(), outer.top(), outer.width(), self.PREVIEW_H)
        if self.key == "system":
            half = preview.width() / 2
            left = QRectF(preview.left(), preview.top(), half, preview.height())
            right = QRectF(preview.left() + half, preview.top(), half, preview.height())
            p.save()
            p.setClipRect(left, Qt.IntersectClip)
            _draw_preview(p, preview, THEMES["paper"])
            p.restore()
            p.save()
            p.setClipRect(right, Qt.IntersectClip)
            _draw_preview(p, preview, THEMES["graphite"])
            p.restore()
        else:
            _draw_preview(p, preview, THEMES[self.key])

        caption = QRectF(outer.left(), preview.bottom(), outer.width(), outer.height() - self.PREVIEW_H)
        surf = QColor(cur["surface"])
        cgrad = QLinearGradient(caption.topLeft(), caption.bottomLeft())
        cgrad.setColorAt(0.0, surf.lighter(106))
        cgrad.setColorAt(1.0, surf.darker(106))
        p.fillRect(caption, cgrad)
        p.setPen(QColor(cur["text"] if self.isChecked() else cur["muted"]))
        font = p.font()
        font.setBold(self.isChecked())
        p.setFont(font)
        p.drawText(caption, Qt.AlignCenter, self.label())

        p.setClipping(False)
        if self.isChecked():
            border, width = cur["accent"], 2
        elif self.underMouse() or self.hasFocus():
            border, width = cur["muted"], 1
        else:
            border, width = cur["line"], 1
        p.setPen(QPen(QColor(border), width))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(outer.adjusted(width / 2, width / 2, -width / 2, -width / 2), 10, 10)
        p.end()


class _Rule(QFrame):
    """An engraved two-tone skeuomorphic divider."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(2)

    def paintEvent(self, event):
        t = current()
        p = QPainter(self)
        p.fillRect(0, 0, self.width(), 1, QColor(t["line"]))
        if not t.get("disabled_dashed"):
            hi = QColor(255, 255, 255, 24 if t["dark"] else 160)
            p.fillRect(0, 1, self.width(), 1, hi)
        p.end()


class _Combo(QComboBox):
    """The wheel scrolls the page and never changes a value on its way past (these are safety settings)."""

    def wheelEvent(self, event):
        event.ignore()


class _Setting:
    """A title, a one-line explanation and the control they describe."""

    def __init__(self, title: str, hint: str, control: QWidget):
        self.title_text, self.hint_text, self.control = title, hint, control
        self.title = QLabel()
        self.title.setStyleSheet("font-weight: 600;")
        self.title.setBuddy(control)
        self.hint = QLabel()
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        control.setFixedWidth(CONTROL_WIDTH)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.title)
        text.addWidget(self.hint)
        self.layout = QHBoxLayout()
        self.layout.setContentsMargins(0, 4, 0, 4)
        self.layout.setSpacing(18)
        self.layout.addLayout(text, 1)
        self.layout.addWidget(control, 0, Qt.AlignVCenter)

    def retranslate(self):
        self.title.setText(tr(self.title_text))
        self.hint.setText(tr(self.hint_text))
        self.control.setAccessibleName(tr(self.title_text))
        self.control.setAccessibleDescription(tr(self.hint_text))


class _Toggle:
    """A check box with its one-line explanation under it."""

    def __init__(self, title: str, hint: str):
        self.title_text, self.hint_text = title, hint
        self.box = QCheckBox()
        self.hint = QLabel()
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        note = QHBoxLayout()
        note.addSpacing(26)     # the check box and its gap: the hint lines up with the text, also when mirrored
        note.addWidget(self.hint, 1)
        self.layout = QVBoxLayout()
        self.layout.setContentsMargins(0, 4, 0, 4)
        self.layout.setSpacing(2)
        self.layout.addWidget(self.box)
        self.layout.addLayout(note)

    def retranslate(self):
        self.box.setText(tr(self.title_text))
        self.hint.setText(tr(self.hint_text))
        self.box.setAccessibleDescription(tr(self.hint_text))


def _section_card() -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(18, 14, 18, 16)
    lay.setSpacing(10)
    return card, lay


class SettingsDialog(QDialog):
    language_changed = Signal(str)
    theme_changed = Signal(str)
    background_changed = Signal()       # tray, schedule, notifications or start-up changed: Background re-reads them
    history_cleared = Signal()
    badges_changed = Signal(bool)       # security badges switched: the rows show or drop them at once
    backups_requested = Signal()        # the Backups… button: the window opens the dialog
    export_rules_requested = Signal()
    import_rules_requested = Signal()

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.sources_dirty = False
        self._save_error = ""
        self._note = ("", "")   # the proxy note: (template, tone)
        self._autostart_failed = False
        self.toggles: dict[str, _Toggle] = {}
        self.rows: list[_Setting] = []
        self.policy: dict[str, QComboBox] = {}
        self._sections: list[tuple[str, str, QWidget]] = []
        self._nav_buttons: list[QPushButton] = []
        self.setMinimumWidth(780)

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(16, 18, 22, 14)
        lay.setSpacing(14)

        # --- 1. Appearance card ---
        appearance_card, al = _section_card()
        self.lang_title = QLabel()
        self.lang_title.setObjectName("section")
        self.lang = _Combo()
        for code, name in LANGUAGES.items():
            self.lang.addItem(name, code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(settings.get("language", "en"))))
        self.lang.currentIndexChanged.connect(self._on_language)
        lang_row = QHBoxLayout()
        lang_row.addWidget(self.lang)
        lang_row.addStretch(1)
        al.addWidget(self.lang_title)
        al.addLayout(lang_row)
        al.addWidget(_Rule())

        self.theme_title = QLabel()
        self.theme_title.setObjectName("section")
        al.addWidget(self.theme_title)
        grid = QGridLayout()
        grid.setSpacing(10)
        self.cards: list[ThemeCard] = []
        group = QButtonGroup(self)
        chosen = settings.get("theme", "system")
        for i, key in enumerate(THEME_ORDER):
            card = ThemeCard(key)
            card.setChecked(key == chosen)
            card.clicked.connect(lambda _=False, k=key: self._on_theme(k))
            group.addButton(card)
            grid.addWidget(card, i // 4, i % 4)
            self.cards.append(card)
        al.addLayout(grid)
        lay.addWidget(appearance_card)
        self._sections.append(("appearance", N_("Appearance"), appearance_card))

        # --- 2. Sources & Release policy card ---
        sources_card, sl = _section_card()
        self.src_title = QLabel()
        self.src_title.setObjectName("section")
        sl.addWidget(self.src_title)
        self.use_gh = QCheckBox()
        self.use_gh.setChecked(bool(settings.get("use_gh_cli_token", True)))
        self.use_gh.toggled.connect(lambda v: self._set_source("use_gh_cli_token", v))
        self.pre = QCheckBox()
        self.pre.setChecked(bool(settings.get("include_prereleases", False)))
        self.pre.toggled.connect(lambda v: self._set_source("include_prereleases", v))
        self.src_hint = QLabel()
        self.src_hint.setObjectName("hint")
        for w in (self.use_gh, self.pre, self.src_hint):
            sl.addWidget(w)
        sl.addWidget(_Rule())
        saved_hold = _count(settings.get("hold_new_releases_hours", 0), 0)
        self.hold_hours = _Combo()
        for hours in sorted({*COOLDOWN_HOURS, saved_hold}):
            self.hold_hours.addItem("", hours)
        self.hold_hours.setCurrentIndex(self.hold_hours.findData(saved_hold))
        self.hold_hours.currentIndexChanged.connect(
            lambda _=0: self._store("hold_new_releases_hours", self.hold_hours.currentData()))
        self._add_row(sl, _Setting(
            N_("Release cooldown"),
            N_("Wait before offering brand-new non-security releases in Update all and auto-updates."),
            self.hold_hours), prepend=False)
        self._add_toggle(sl, "check_self_update", N_("Check for Upstream updates"),
                         N_("Let you know when a newer version of Upstream is on GitHub."), True)
        lay.addWidget(sources_card)
        self._sections.append(("sources", N_("Sources"), sources_card))

        # --- 3. Install safety & Network card ---
        safety_card, fl = _section_card()
        self.safety_title = QLabel()
        self.safety_title.setObjectName("section")
        fl.addWidget(self.safety_title)
        # Keep POLICIES first in self.rows[0..3] so tests and focus ordering stay predictable.
        safety_rows: list[_Setting] = []
        for key, title, hint, options in POLICIES:
            combo = self.policy[key] = _Combo()
            for stored, _label in options:
                combo.addItem("", stored)
            combo.setCurrentIndex(max(0, combo.findData(settings.get(key, options[0][0]))))
            combo.currentIndexChanged.connect(lambda _=0, k=key, c=combo: self._store(k, c.currentData()))
            row = _Setting(title, hint, combo)
            safety_rows.append(row)
            fl.addLayout(row.layout)
        self.rows = safety_rows + self.rows

        proxy = settings.get("proxy", {})
        proxy = proxy if isinstance(proxy, dict) else {}
        self.proxy_mode = _Combo()
        for mode, _label in PROXY_MODES:
            self.proxy_mode.addItem("", mode)
        self.proxy_mode.setCurrentIndex(max(0, self.proxy_mode.findData(proxy.get("mode"))))
        self._add_row(fl, _Setting(N_("Network proxy"), N_("Used for update checks and downloads."), self.proxy_mode))
        self.proxy_label = QLabel()
        self.proxy_label.setProperty("tone", "muted")
        self.proxy_url = QLineEdit(str(proxy.get("url") or ""))
        self.proxy_url.setPlaceholderText(PROXY_EXAMPLE)
        self.proxy_url.setLayoutDirection(Qt.LeftToRight)
        self._style_proxy_field()
        self.proxy_label.setBuddy(self.proxy_url)
        url_row = QHBoxLayout()
        url_row.setSpacing(12)
        url_row.addWidget(self.proxy_label)
        url_row.addWidget(self.proxy_url, 1)
        fl.addLayout(url_row)
        self.proxy_note = QLabel()
        self.proxy_note.setWordWrap(True)
        self.proxy_note.hide()
        fl.addWidget(self.proxy_note)
        self._on_proxy_mode(store=False)
        self.proxy_mode.currentIndexChanged.connect(lambda _=0: self._on_proxy_mode())
        self.proxy_url.editingFinished.connect(self._commit_proxy)

        saved_minutes = _timeout_minutes(settings.get("install_timeout_min", DEFAULT_TIMEOUT))
        self.timeout = _Combo()
        for minutes in sorted({*TIMEOUT_MINUTES, saved_minutes}):
            self.timeout.addItem("", minutes)
        self.timeout.setCurrentIndex(self.timeout.findData(saved_minutes))
        self.timeout.currentIndexChanged.connect(lambda _=0: self._store("install_timeout_min", self.timeout.currentData()))
        self._add_row(fl, _Setting(
            N_("Installer time limit"),
            N_("How long to wait for one installer. After that Upstream moves on; the installer is not stopped."),
            self.timeout))

        self.safety_hint = QLabel()
        self.safety_hint.setObjectName("hint")
        fl.addWidget(self.safety_hint)
        lay.addWidget(safety_card)
        self._sections.append(("safety", N_("Install safety"), safety_card))

        # --- 4. Background & Badges card ---
        bg_card, bl = _section_card()
        self.background_title = QLabel()
        self.background_title.setObjectName("section")
        bl.addWidget(self.background_title)
        self._add_toggle(bl, "tray_enabled", N_("Show an icon in the notification area"),
                         N_("Open Upstream, check for updates and update everything from next to the clock."), False)
        self._add_toggle(bl, "close_to_tray", N_("Keep running when the window is closed"),
                         N_("Closing the window hides it. Quit from the icon's menu."), False)
        self._add_toggle(bl, "start_with_windows", N_("Start with Windows"),
                         N_("Starts minimized, so scheduled checks run without opening the window."), False,
                         checked=background.is_autostart())
        self.autostart_note = QLabel()
        self.autostart_note.setProperty("tone", "danger")
        self.autostart_note.setWordWrap(True)
        self.autostart_note.hide()
        bl.addWidget(self.autostart_note)
        saved_hours = _count(settings.get("check_interval_hours", 0), 0)
        self.check_hours = _Combo()
        for hours in sorted({*CHECK_HOURS, saved_hours}):
            self.check_hours.addItem("", hours)
        self.check_hours.setCurrentIndex(self.check_hours.findData(saved_hours))
        self.check_hours.currentIndexChanged.connect(
            lambda _=0: self._on_toggle("check_interval_hours", self.check_hours.currentData()))
        self._add_row(bl, _Setting(N_("Check for updates automatically"),
                                   N_("How often Upstream looks in the background while it is running."), self.check_hours))
        self._add_toggle(bl, "notify_updates", N_("Tell me about new updates"),
                         N_("A message from the notification area when a check finds updates, once for each version."), True)
        self.tray_note = QLabel()
        self.tray_note.setObjectName("hint")
        self.tray_note.setWordWrap(True)
        self.tray_note.setVisible(not QSystemTrayIcon.isSystemTrayAvailable())
        bl.addWidget(self.tray_note)
        bl.addWidget(_Rule())
        self.badges_title = QLabel()
        self.badges_title.setObjectName("section")
        bl.addWidget(self.badges_title)
        self._add_toggle(bl, "security_badges", N_("Show security and end-of-life badges"),
                         N_("Marks updates whose notes mention security fixes, and versions that no longer get fixes."), True)
        lay.addWidget(bg_card)
        self._sections.append(("background", N_("Background"), bg_card))

        # --- 5. History, Rules & Leftover cleanup card ---
        data_card, dl = _section_card()
        self.history_title = QLabel()
        self.history_title.setObjectName("section")
        dl.addWidget(self.history_title)
        self._add_toggle(dl, "history_enabled", N_("Keep a history"),
                         N_("A list of what Upstream installed, updated and removed. It stays on this PC."), True)
        self.clear_history_btn = QPushButton()
        self.clear_history_btn.clicked.connect(self._clear_history)
        self._add_row(dl, _Setting(N_("Clear history"), N_("Deletes the whole list. Your apps and files are not touched."),
                                   self.clear_history_btn))
        dl.addWidget(_Rule())
        self.rules_title = QLabel()
        self.rules_title.setObjectName("section")
        dl.addWidget(self.rules_title)
        rules_btns = QWidget()
        rbl = QHBoxLayout(rules_btns)
        rbl.setContentsMargins(0, 0, 0, 0)
        rbl.setSpacing(8)
        self.export_rules_btn = QPushButton()
        self.export_rules_btn.setCursor(Qt.PointingHandCursor)
        self.export_rules_btn.clicked.connect(self.export_rules_requested)
        self.import_rules_btn = QPushButton()
        self.import_rules_btn.setCursor(Qt.PointingHandCursor)
        self.import_rules_btn.clicked.connect(self.import_rules_requested)
        rbl.addWidget(self.export_rules_btn)
        rbl.addWidget(self.import_rules_btn)
        self._add_row(dl, _Setting(
            N_("Overrides, pins and rules"),
            N_("Back up or restore your manual sources, pins, ignored apps and auto-update choices."),
            rules_btns))
        dl.addWidget(_Rule())

        self.cleanup_title = QLabel()
        self.cleanup_title.setObjectName("section")
        dl.addWidget(self.cleanup_title)
        self._add_toggle(dl, "cleanup_restore_point", N_("Create a restore point first"),
                         N_("Asks Windows for a restore point before leftovers are removed. It needs System Protection "
                            "and administrator rights, and Windows allows only one a day."), True)
        saved_days = _count(settings.get("cleanup_backup_days", DEFAULT_BACKUP_DAYS), DEFAULT_BACKUP_DAYS)
        self.backup_days = _Combo()
        for days in sorted({*BACKUP_DAYS, saved_days}):
            self.backup_days.addItem("", days)
        self.backup_days.setCurrentIndex(self.backup_days.findData(saved_days))
        self.backup_days.currentIndexChanged.connect(
            lambda _=0: self._on_toggle("cleanup_backup_days", self.backup_days.currentData()))
        self._add_row(dl, _Setting(N_("Keep backups for"),
                                   N_("Leftovers that were removed are kept this long, so a cleanup can be undone."),
                                   self.backup_days))
        self.backups_btn = QPushButton()
        self.backups_btn.clicked.connect(self.backups_requested)
        self._add_row(dl, _Setting(N_("Backups"), N_("Restore or delete what earlier cleanups removed."), self.backups_btn))
        lay.addWidget(data_card)
        self._sections.append(("cleanup", N_("Cleanup & data"), data_card))
        lay.addStretch(1)

        self.scroll = QScrollArea()
        self.scroll.setWidget(content)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.verticalScrollBar().valueChanged.connect(self._sync_nav)

        # Tactile sidebar rail for quick section jump
        nav_box = QWidget()
        nav_box.setFixedWidth(164)
        nav_lay = QVBoxLayout(nav_box)
        nav_lay.setContentsMargins(16, 18, 6, 14)
        nav_lay.setSpacing(6)
        nav_group = QButtonGroup(self)
        for idx, (_key, _label, target) in enumerate(self._sections):
            btn = QPushButton()
            btn.setObjectName("navBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, w=target: self._jump_to(w))
            nav_group.addButton(btn)
            nav_lay.addWidget(btn)
            self._nav_buttons.append(btn)
            if idx == 0:
                btn.setChecked(True)
        nav_lay.addStretch(1)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(nav_box)
        body.addWidget(self.scroll, 1)

        self.save_error = QLabel()
        self.save_error.setProperty("tone", "danger")
        self.save_error.setWordWrap(True)
        self.save_error.hide()
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.done_btn = QPushButton()
        self.done_btn.setObjectName("primary")
        self.done_btn.setDefault(True)
        self.done_btn.clicked.connect(self.accept)
        buttons.addWidget(self.done_btn)
        self.bar = QWidget()
        bar = QVBoxLayout(self.bar)
        bar.setContentsMargins(22, 12, 22, 16)
        bar.addWidget(self.save_error)
        bar.addLayout(buttons)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addLayout(body, 1)
        outer.addWidget(_Rule())   # engraved tactile divider above Done bar
        outer.addWidget(self.bar)
        self.retranslate()
        self._fit(content)

    def _jump_to(self, target: QWidget):
        self.scroll.verticalScrollBar().setValue(max(0, target.y() - 12))

    def _sync_nav(self):
        top = self.scroll.verticalScrollBar().value() + 36
        active = 0
        for i, (_key, _label, target) in enumerate(self._sections):
            if target.y() <= top:
                active = i
        if 0 <= active < len(self._nav_buttons):
            self._nav_buttons[active].setChecked(True)

    def _add_row(self, lay: QVBoxLayout, row: _Setting, prepend: bool = False):
        if prepend:
            self.rows.insert(0, row)
        else:
            self.rows.append(row)
        lay.addLayout(row.layout)

    def _fit(self, content: QWidget):
        """Tall enough for comfortable browsing without exceeding the screen."""
        width = max(self.minimumWidth(), 820)
        content.layout().activate()
        wanted = min(680, content.layout().totalHeightForWidth(width - 170) + self.bar.sizeHint().height() + 2)
        screen = (self.parentWidget() or self).screen() or QGuiApplication.primaryScreen()
        room = int(screen.availableGeometry().height() * 0.90) if screen else wanted
        self.resize(width, min(wanted, room))

    def retranslate(self):
        self.setWindowTitle(tr("Settings"))
        for btn, (_key, label, _target) in zip(self._nav_buttons, self._sections):
            btn.setText(tr(label).replace("&", "&&"))
        self.lang_title.setText(tr("Language"))
        self.theme_title.setText(tr("Theme"))
        self.src_title.setText(tr("Sources"))
        self.use_gh.setText(tr("Use the GitHub CLI (gh) token when signed in"))
        self.pre.setText(tr("Offer pre-releases (beta, rc)"))
        self.src_hint.setText(tr("Source changes apply on the next check."))
        self.safety_title.setText(tr("Install safety"))
        self.safety_hint.setText(tr("These apply from the next update."))
        self.background_title.setText(tr("Background"))
        self.history_title.setText(tr("History"))
        self.rules_title.setText(tr("Rules backup"))
        self.export_rules_btn.setText(tr("Export…"))
        self.import_rules_btn.setText(tr("Import…"))
        self.badges_title.setText(tr("Security badges"))
        self.cleanup_title.setText(tr("Leftover cleanup"))
        self.tray_note.setText(tr("This PC shows no notification area, so the icon and the messages are not available."))
        self.clear_history_btn.setText(tr("Clear history…"))
        self.backups_btn.setText(tr("Backups…"))
        self._show_autostart_note()
        for toggle in self.toggles.values():
            toggle.retranslate()
        for row in self.rows:
            row.retranslate()
        for i in range(self.hold_hours.count()):
            hours = self.hold_hours.itemData(i)
            self.hold_hours.setItemText(i, trn("{n} hour", "{n} hours", hours) if hours else tr("Off"))
        for i in range(self.check_hours.count()):
            hours = self.check_hours.itemData(i)
            self.check_hours.setItemText(i, trn("Every {n} hour", "Every {n} hours", hours) if hours else tr("Off"))
        for i in range(self.backup_days.count()):
            days = self.backup_days.itemData(i)
            self.backup_days.setItemText(i, trn("{n} day", "{n} days", days))
        for key, _title, _hint, options in POLICIES:
            for i, (_stored, label) in enumerate(options):
                self.policy[key].setItemText(i, tr(label))
        for i, (_mode, label) in enumerate(PROXY_MODES):
            self.proxy_mode.setItemText(i, tr(label))
        for i in range(self.timeout.count()):
            minutes = self.timeout.itemData(i)
            self.timeout.setItemText(i, trn("{n} minute", "{n} minutes", minutes) if minutes else tr("No time limit"))
        self.proxy_label.setText(tr("Proxy address"))
        self.proxy_url.setAccessibleName(tr("Proxy address"))
        self._show_note(*self._note)
        self._show_save_error(self._save_error)
        self.done_btn.setText(tr("Done"))
        for card in self.cards:
            card.setAccessibleName(card.label())
            card.update()

    def _on_language(self, index: int):
        self.language_changed.emit(self.lang.itemData(index))
        self.retranslate()

    def _on_theme(self, key: str):
        self.theme_changed.emit(key)
        self._style_proxy_field()
        for card in self.cards:
            card.update()

    def _style_proxy_field(self):
        """The field reads as off in every theme: no fill, muted text (updates on manual and system theme switches)."""
        css = f"QLineEdit:disabled {{ background: transparent; color: {current()['muted']}; }}"
        if self.proxy_url.styleSheet() != css:
            self.proxy_url.setStyleSheet(css)

    def showEvent(self, event):
        super().showEvent(event)
        apply_window_chrome(self)

    def changeEvent(self, event):
        if event.type() in (QEvent.StyleChange, QEvent.PaletteChange) and hasattr(self, "proxy_url"):
            self._style_proxy_field()
            for card in self.cards:
                card.update()
        super().changeEvent(event)

    def _set_source(self, key: str, value: bool):
        self._store(key, value)
        self.sources_dirty = True

    # -- background, history, badges, cleanup ---------------------------
    def _add_toggle(self, lay: QVBoxLayout, key: str, title: str, hint: str, default: bool, checked: bool | None = None):
        toggle = self.toggles[key] = _Toggle(title, hint)
        toggle.box.setChecked(bool(self.settings.get(key, default)) if checked is None else checked)
        toggle.box.toggled.connect(lambda on, k=key: self._on_toggle(k, on))
        lay.addLayout(toggle.layout)

    def _on_toggle(self, key: str, value):
        """A switch or a number in these sections: store it, then tell whoever has to act on it."""
        if key == "start_with_windows":
            self._set_autostart(bool(value))
            return
        self._store(key, value)
        if key in ("tray_enabled", "close_to_tray", "check_interval_hours", "notify_updates"):
            self.background_changed.emit()
        elif key == "security_badges":
            self.badges_changed.emit(bool(value))

    def _set_autostart(self, on: bool):
        """The Run entry is the truth: the box shows what Windows will really do, and the setting follows it."""
        background.set_autostart(on)
        actual = background.is_autostart()
        self._autostart_failed = actual != on
        if self._autostart_failed:
            box = self.toggles["start_with_windows"].box
            box.blockSignals(True)
            box.setChecked(actual)
            box.blockSignals(False)
        self._show_autostart_note()
        self._store("start_with_windows", actual)
        self.background_changed.emit()

    def _show_autostart_note(self):
        self.autostart_note.setText(tr("Couldn't change the Windows startup entry.") if self._autostart_failed else "")
        self.autostart_note.setVisible(self._autostart_failed)

    def _clear_history(self):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(tr("Settings"))
        box.setText(tr("Clear the whole history?"))
        box.setInformativeText(tr("This deletes the record of what Upstream installed, updated and removed. "
                                  "Your apps and files are not touched."))
        clear = box.addButton(tr("Clear history"), QMessageBox.AcceptRole)
        keep = box.addButton(tr("Cancel"), QMessageBox.RejectRole)
        box.setDefaultButton(keep)
        box.exec()
        if box.clickedButton() is clear:
            history.clear()
            self.history_cleared.emit()

    def _store(self, key: str, value):
        self.settings.set(key, value)
        try:
            self.settings.save()
        except OSError as e:
            log.warning("Could not save the settings: %s", e)
            self._show_save_error(str(e))
        else:
            self._show_save_error("")

    def _show_save_error(self, error: str):
        self._save_error = error
        self.save_error.setText(tr("Couldn't save the settings: {error}", error=error) if error else "")
        self.save_error.setVisible(bool(error))

    # -- proxy ---------------------------------------------------------
    def _on_proxy_mode(self, store: bool = True):
        mode = self.proxy_mode.currentData()
        self.proxy_label.setEnabled(mode == "custom")
        self.proxy_url.setEnabled(mode == "custom")
        if mode == "custom":
            if store:
                self._commit_proxy()
            else:
                self._checked_proxy()
        else:
            self._show_note("", "")
            if store:
                self._store("proxy", {"mode": mode, "url": self.proxy_url.text().strip()})

    def _checked_proxy(self) -> str | None:
        """The typed address as a full URL, or None with a note saying what is missing."""
        text = self.proxy_url.text().strip()
        url = proxy_address(text)
        if url is None:
            self._show_note(N_("Enter the proxy as http://host:port. The previous setting stays in use until then."),
                            "danger" if text else "muted")
        else:
            self._show_note("", "")
        return url

    def _commit_proxy(self):
        """Saves a custom proxy once its address is usable; until then the earlier setting stays in force."""
        if self.proxy_mode.currentData() != "custom":
            return
        url = self._checked_proxy()
        if url is None:
            return
        self.proxy_url.setText(url)
        value = {"mode": "custom", "url": url}
        if self.settings.get("proxy") != value:
            self._store("proxy", value)

    def _show_note(self, template: str, tone: str):
        self._note = (template, tone)
        self.proxy_note.setText(tr(template) if template else "")
        self.proxy_note.setProperty("tone", tone)
        repolish(self.proxy_note)
        self.proxy_note.setVisible(bool(template))

    def done(self, result: int):
        self._commit_proxy()
        super().done(result)
