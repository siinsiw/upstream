"""Startup apps tab: lists programs that start with Windows (Run registry keys and Startup folders),
linked to their owning installed app, with reversible enable/disable controls."""
from __future__ import annotations

import logging
import os
import threading

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import startup, uninstaller
from ..i18n import N_, num, render, tr, trn
from .theme import extract_file_icon, letter_avatar, repolish
from .widgets import ElidedLabel, ltr_label

log = logging.getLogger("upstream.ui.startup")

FILTERS = (
    ("all", N_("All")),
    ("enabled", N_("Enabled")),
    ("disabled", N_("Disabled")),
    ("user", N_("Current user")),
    ("machine", N_("All users")),
)
SOURCE_TEXTS = {
    "hkcu_run": N_("Registry · Current user"),
    "hklm_run": N_("Registry · All users"),
    "startup_folder": N_("Startup folder"),
}


class _Bus(QObject):
    loaded = Signal(object)     # list[startup.StartupEntry]


class StartupRow(QFrame):
    """One startup entry card in the tactile skeuomorphic style."""
    toggle_clicked = Signal(object, bool)   # entry, target_enabled

    def __init__(self, entry: startup.StartupEntry):
        super().__init__()
        self.setObjectName("row")
        self.setAttribute(Qt.WA_Hover)
        self.entry = entry

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 12, 10)
        lay.setSpacing(14)

        icon = QLabel()
        icon.setFixedSize(36, 36)
        icon.setAlignment(Qt.AlignCenter)
        prog, _ = uninstaller._split_command(entry.command)
        pm = extract_file_icon(prog, 36, 2.0) if prog and os.path.isfile(prog) else None
        icon.setPixmap(pm if pm and not pm.isNull() else letter_avatar(entry.app_name or entry.name))
        lay.addWidget(icon)

        text_col = QVBoxLayout()
        text_col.setSpacing(3)
        title = entry.app_name if entry.app_name and entry.app_name.casefold() != entry.name.casefold() \
            else entry.name
        self.name_lbl = ElidedLabel(title, "appName")
        sub = f"{entry.name} · {entry.command}" if entry.app_name and entry.app_name.casefold() != entry.name.casefold() \
            else entry.command
        self.cmd_lbl = ElidedLabel(sub, "meta")
        self.cmd_lbl.setToolTip(entry.command)
        text_col.addWidget(self.name_lbl)
        text_col.addWidget(self.cmd_lbl)
        lay.addLayout(text_col, 1)

        src = tr(SOURCE_TEXTS.get(entry.source, entry.source))
        self.source_lbl = ltr_label(src, "meta")
        self.source_lbl.setToolTip(entry.location)
        lay.addWidget(self.source_lbl)

        self.state_lbl = QLabel()
        self.state_lbl.setMinimumWidth(78)
        self.state_lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.state_lbl)

        self.toggle_btn = QPushButton()
        self.toggle_btn.setObjectName("rowAction")
        self.toggle_btn.setCursor(Qt.PointingHandCursor)
        self.toggle_btn.setEnabled(entry.can_toggle)
        self.toggle_btn.clicked.connect(lambda: self.toggle_clicked.emit(self.entry, not self.entry.enabled))
        lay.addWidget(self.toggle_btn)

        self.refresh_state()

    def refresh_state(self):
        on = self.entry.enabled
        self.state_lbl.setText(tr("Enabled") if on else tr("Disabled"))
        self.state_lbl.setProperty("tone", "accent" if on else "muted")
        repolish(self.state_lbl)
        self.toggle_btn.setText(tr("Disable") if on else tr("Enable"))
        self.toggle_btn.setProperty("tone", "" if on else "accent")
        repolish(self.toggle_btn)
        self.setToolTip(f"{self.entry.location}\n{self.entry.command}")


class StartupPage(QWidget):
    """Startup apps tab with search, filter, safe toggle and live language switching."""

    def __init__(self, apps_provider=None, parent=None):
        super().__init__(parent)
        self._apps_provider = apps_provider or (lambda: [])
        self._entries: list[startup.StartupEntry] = []
        self._loading = False
        self._loaded_once = False
        self._notice_pair: tuple[str, dict] = ("", {})
        self._bus = _Bus(self)
        self._bus.loaded.connect(self._on_loaded)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(250)
        self.search.textChanged.connect(self._populate)
        self.filter_box = QComboBox()
        for key, _label in FILTERS:
            self.filter_box.addItem("", key)
        self.filter_box.currentIndexChanged.connect(self._populate)
        self.summary = QLabel()
        self.summary.setObjectName("hint")
        self.refresh_btn = QPushButton()
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        self.refresh_btn.clicked.connect(self.refresh)
        bar.addWidget(self.search)
        bar.addWidget(self.filter_box)
        bar.addStretch(1)
        bar.addWidget(self.summary)
        bar.addWidget(self.refresh_btn)
        lay.addLayout(bar)

        self.notice = QFrame()
        self.notice.setObjectName("notice")
        self.notice.setProperty("tone", "danger")
        nl = QHBoxLayout(self.notice)
        nl.setContentsMargins(14, 8, 14, 8)
        self.notice_label = QLabel()
        self.notice_label.setWordWrap(True)
        nl.addWidget(self.notice_label)
        self.notice.hide()
        lay.addWidget(self.notice)

        self.list = QListWidget()
        self.list.setSpacing(3)
        self.list.setSelectionMode(QAbstractItemView.NoSelection)
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.verticalScrollBar().setSingleStep(20)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self.empty = QWidget()
        el = QVBoxLayout(self.empty)
        el.addStretch(2)
        self.empty_title = QLabel()
        self.empty_title.setObjectName("emptyTitle")
        self.empty_text = QLabel()
        self.empty_text.setObjectName("emptyText")
        self.empty_text.setWordWrap(True)
        for w in (self.empty_title, self.empty_text):
            w.setAlignment(Qt.AlignCenter)
            el.addWidget(w)
        el.addStretch(3)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.list)
        self.stack.addWidget(self.empty)
        lay.addWidget(self.stack, 1)
        self.retranslate()

    def ensure_loaded(self):
        if not self._loaded_once and not self._loading:
            self.refresh()

    def refresh(self):
        if self._loading:
            return
        self._loading = True
        self.refresh_btn.setEnabled(False)
        apps = list(self._apps_provider())

        def work():
            try:
                found = startup.list_entries(apps)
            except Exception:
                log.exception("Could not read Windows startup entries")
                found = []
            self._bus.loaded.emit(found)

        threading.Thread(target=work, daemon=True).start()

    def _on_loaded(self, entries: list[startup.StartupEntry]):
        self._loading = False
        self._loaded_once = True
        self.refresh_btn.setEnabled(True)
        self._entries = list(entries or [])
        self._populate()

    def _passes(self, entry: startup.StartupEntry) -> bool:
        flt = self.filter_box.currentData()
        if flt == "enabled" and not entry.enabled:
            return False
        if flt == "disabled" and entry.enabled:
            return False
        if flt == "user" and entry.scope != "user":
            return False
        if flt == "machine" and entry.scope != "machine":
            return False
        q = self.search.text().strip().casefold()
        if q:
            hay = f"{entry.name} {entry.app_name} {entry.command}".casefold()
            if q not in hay:
                return False
        return True

    def _populate(self):
        self.list.clear()
        shown = [e for e in self._entries if self._passes(e)]
        enabled_count = sum(1 for e in self._entries if e.enabled)
        self.summary.setText(trn("{enabled} of {n} enabled", "{enabled} of {n} enabled",
                                 len(self._entries), enabled=num(enabled_count)) if self._entries else "")
        for entry in shown:
            row = StartupRow(entry)
            row.toggle_clicked.connect(self._on_toggle)
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, max(62, row.sizeHint().height())))
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
        if shown:
            self.stack.setCurrentWidget(self.list)
        else:
            self.empty_title.setText(tr("Nothing matches") if self._entries else tr("No startup items found"))
            self.empty_text.setText(tr("Try another filter, or clear the search.") if self._entries
                                    else tr("Programs registered to launch with Windows appear here."))
            self.stack.setCurrentWidget(self.empty)

    def _on_toggle(self, entry: startup.StartupEntry, target: bool):
        ok, template, values = startup.set_enabled(entry, target)
        if ok:
            entry.enabled = target
            self._notice_pair = ("", {})
            self.notice.hide()
            self._populate()
        else:
            self._notice_pair = (template, values)
            self.notice_label.setText(render(template, values))
            self.notice.show()

    def retranslate(self):
        self.search.setPlaceholderText(tr("Search startup apps"))
        for i, (_key, label) in enumerate(FILTERS):
            self.filter_box.setItemText(i, tr(label))
        self.refresh_btn.setText(tr("Refresh"))
        if self._notice_pair[0]:
            self.notice_label.setText(render(*self._notice_pair))
        self._populate()
