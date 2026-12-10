"""Pre-flight review dialog before Update all, and Import apps dialog."""
from __future__ import annotations

import shutil
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout,
)

from .. import config, details, elevation
from ..i18n import SOURCE_LABELS, isolate, num, tr, trn
from ..scanner import AppStatus
from .theme import apply_window_chrome


def _free_space_bytes() -> int:
    try:
        folder = config.DOWNLOAD_DIR
        probe = folder if folder.exists() else folder.parent
        return shutil.disk_usage(probe).free
    except OSError:
        return 0


class PreflightDialog(QDialog):
    """Shows every pending update before 'Update all' starts: versions, sizes, admin needs, cooldown holds and
    security notes. Lets the user untick anything before the first UAC prompt."""

    def __init__(self, statuses: list[AppStatus], parent=None):
        super().__init__(parent)
        self.statuses = list(statuses)
        self.selected_uids: list[str] = []
        self.setWindowTitle(tr("Review updates"))
        self.setMinimumSize(700, 440)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 16)
        lay.setSpacing(12)

        title = QLabel(tr("Review updates before starting"))
        title.setObjectName("dlgTitle")
        intro = QLabel(tr("Untick anything you want to skip this time. New releases held by your cooldown setting "
                          "start unticked."))
        intro.setObjectName("hint")
        intro.setWordWrap(True)
        lay.addWidget(title)
        lay.addWidget(intro)

        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(False)
        self.tree.setHeaderLabels([tr("App"), tr("Version"), tr("Size"), tr("Source"), tr("Notes")])
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.Stretch)

        now = time.time()
        self._items: list[tuple[QTreeWidgetItem, AppStatus]] = []
        for s in self.statuses:
            upd = s.update
            if not upd:
                continue
            held = bool(getattr(upd, "held_until", 0) and getattr(upd, "held_until", 0) > now)
            has_sec = any(getattr(b, "kind", "") == "security" for b in (s.badges or ()))
            needs_admin = elevation.needs_admin(s)
            flags = []
            if has_sec:
                flags.append(tr("Security fix"))
            if needs_admin:
                flags.append(tr("Needs administrator"))
            if held:
                flags.append(tr("New release (held)"))
            size = getattr(upd, "size", 0) or 0
            size_str = isolate(num(details.format_size(size))) if size > 0 else "—"
            ver_str = f"{s.app.version or '?'} → {upd.version}"
            src_str = tr(SOURCE_LABELS.get(upd.source, upd.source))
            item = QTreeWidgetItem([s.app.name, ver_str, size_str, src_str, " · ".join(flags)])
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(0, Qt.Unchecked if (held and not has_sec) else Qt.Checked)
            self.tree.addTopLevelItem(item)
            self._items.append((item, s))
        self.tree.itemChanged.connect(self._refresh_summary)
        lay.addWidget(self.tree, 1)

        self.summary_frame = QFrame()
        self.summary_frame.setObjectName("notice")
        sl = QHBoxLayout(self.summary_frame)
        sl.setContentsMargins(14, 9, 14, 9)
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        sl.addWidget(self.summary_label, 1)
        lay.addWidget(self.summary_frame)

        btns = QHBoxLayout()
        self.all_box = QCheckBox(tr("Select all"))
        self.all_box.toggled.connect(self._toggle_all)
        btns.addWidget(self.all_box)
        btns.addStretch(1)
        cancel = QPushButton(tr("Cancel"))
        cancel.setCursor(Qt.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        self.go_btn = QPushButton()
        self.go_btn.setObjectName("primary")
        self.go_btn.setCursor(Qt.PointingHandCursor)
        self.go_btn.setDefault(True)
        self.go_btn.clicked.connect(self._accept)
        btns.addWidget(cancel)
        btns.addWidget(self.go_btn)
        lay.addLayout(btns)

        self._refresh_summary()

    def showEvent(self, event):
        super().showEvent(event)
        apply_window_chrome(self)

    def _toggle_all(self, checked: bool):
        self.tree.blockSignals(True)
        state = Qt.Checked if checked else Qt.Unchecked
        for item, _s in self._items:
            item.setCheckState(0, state)
        self.tree.blockSignals(False)
        self._refresh_summary()

    def _checked(self) -> list[AppStatus]:
        return [s for item, s in self._items if item.checkState(0) == Qt.Checked]

    def _refresh_summary(self):
        chosen = self._checked()
        total_bytes = sum((getattr(s.update, "size", 0) or 0) for s in chosen if s.update)
        admin_n = sum(1 for s in chosen if elevation.needs_admin(s))
        free = _free_space_bytes()
        parts = [trn("{n} update selected", "{n} updates selected", len(chosen))]
        if total_bytes > 0:
            parts.append(tr("Download: {size}", size=num(details.format_size(total_bytes))))
        if admin_n:
            parts.append(trn("{n} needs administrator", "{n} need administrator", admin_n))
        if free > 0:
            parts.append(tr("Free space: {size}", size=num(details.format_size(free))))
        self.summary_label.setText(" · ".join(parts))
        low_space = bool(free and total_bytes and free < max(int(total_bytes * 1.2), 200 * 1024 * 1024))
        self.summary_frame.setProperty("tone", "danger" if low_space else "")
        self.go_btn.setText(tr("Start updates ({n})", n=num(len(chosen))) if chosen else tr("Start updates"))
        self.go_btn.setEnabled(bool(chosen))
        self.all_box.blockSignals(True)
        self.all_box.setChecked(len(chosen) == len(self._items) and bool(self._items))
        self.all_box.blockSignals(False)

    def _accept(self):
        # Order user-scope updates first so UAC prompts for machine-scope apps arrive together at the end.
        chosen = self._checked()
        chosen.sort(key=lambda s: (1 if elevation.needs_admin(s) else 0))
        self.selected_uids = [s.uid for s in chosen]
        self.accept()


class ImportDialog(QDialog):
    """Lets the user review an imported app list and queue missing winget apps for installation."""

    def __init__(self, items, parent=None):
        super().__init__(parent)
        self.items = list(items)
        self.chosen = []
        self.setWindowTitle(tr("Import apps"))
        self.setMinimumSize(640, 420)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 16)
        lay.setSpacing(12)
        title = QLabel(tr("Install apps from list"))
        title.setObjectName("dlgTitle")
        hint = QLabel(tr("Apps with a winget ID that aren't installed yet can be queued through Upstream's safe installer."))
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        lay.addWidget(title)
        lay.addWidget(hint)

        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels([tr("App"), tr("winget ID"), tr("Status")])
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)

        self._rows: list[tuple[QTreeWidgetItem, object]] = []
        for entry in self.items:
            installable = bool(entry.winget_id) and not entry.already_installed
            status = tr("Already installed") if entry.already_installed else (
                tr("Ready to install") if entry.winget_id else tr("No winget ID"))
            item = QTreeWidgetItem([entry.name or entry.winget_id, entry.winget_id or "—", status])
            if installable:
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(0, Qt.Checked)
            else:
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
            self.tree.addTopLevelItem(item)
            self._rows.append((item, entry))
        self.tree.itemChanged.connect(self._refresh)
        lay.addWidget(self.tree, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton(tr("Cancel"))
        cancel.setCursor(Qt.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        self.go_btn = QPushButton()
        self.go_btn.setObjectName("primary")
        self.go_btn.setCursor(Qt.PointingHandCursor)
        self.go_btn.setDefault(True)
        self.go_btn.clicked.connect(self._accept)
        btns.addWidget(cancel)
        btns.addWidget(self.go_btn)
        lay.addLayout(btns)
        self._refresh()

    def showEvent(self, event):
        super().showEvent(event)
        apply_window_chrome(self)

    def _selected(self):
        return [e for item, e in self._rows if (item.flags() & Qt.ItemIsUserCheckable) and item.checkState(0) == Qt.Checked]

    def _refresh(self):
        n = len(self._selected())
        self.go_btn.setText(tr("Install selected ({n})", n=num(n)) if n else tr("Install selected"))
        self.go_btn.setEnabled(n > 0)

    def _accept(self):
        self.chosen = self._selected()
        self.accept()
