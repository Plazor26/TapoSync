"""
TapoSync
Screen-reactive lighting for Tapo smart bulbs & light strips.

TapoSync turns your existing Tapo devices into ambient lighting that follows
your screen in real time. Point it at your monitor once, save your devices,
and forget it – TapoSync runs quietly from the tray.

Highlights:
- Free and open source
- Simple PyQt6 GUI with system tray icon
- Add/remove Tapo devices with model selection
- Credentials dialog that creates/updates .env for non-technical users
- Soft glassy UI styled for Windows 11
- User-friendly error messages for credentials, IP issues, and device control
"""

import sys
import json
import asyncio
import colorsys
import os
import threading
import ctypes

import numpy as np
import mss
from dotenv import load_dotenv

from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QObject, QRectF
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLineEdit, QComboBox, QLabel, QMessageBox,
    QSystemTrayIcon, QMenu, QStyle, QDialog, QFormLayout
)
from PyQt6.QtGui import QPalette, QColor, QIcon, QPainter, QPen, QBrush

from tapo import ApiClient
from tapo.requests import SegmentEffect, SegmentEffectType


DEVICE_TYPES = ["L920", "L930", "L530", "L535", "L630", "Generic"]
ZONE_DEVICE_TYPES = {"L920", "L930"}
STRIP_SEGMENTS = {"L920": 50, "L930": 50}  # Total addressable segments per model
MIN_SAT = 1
MIN_BRIGHTNESS = 8


def _runtime_path(filename):
    """Resolve a file path next to the executable (or script during dev)."""
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, filename)


CONFIG_FILE = _runtime_path("tapo_devices.json")

# Initial load of .env if present
load_dotenv(_runtime_path(".env"))


# -----------------------------
# Helpers: credentials & config
# -----------------------------

def load_config():
    if not os.path.exists(CONFIG_FILE):
        return [], 0

    try:
        with open(CONFIG_FILE, "r") as f:
            data = json.load(f)

        # Support both old list format and new object format
        monitor_index = 0
        if isinstance(data, dict):
            monitor_index = data.get("monitor", 0)
            data = data.get("devices", [])

        cleaned = []
        if isinstance(data, list):
            for d in data:
                if not isinstance(d, dict):
                    continue
                ip = str(d.get("ip", "") or "")
                typ = d.get("type", "Generic")
                if typ not in DEVICE_TYPES:
                    typ = "Generic"
                mappings = d.get("mappings", [])
                if not mappings and typ in ZONE_DEVICE_TYPES:
                    # Backward compat: convert old zones/position format
                    position = d.get("position", "bottom")
                    if position not in ("top", "bottom", "left", "right"):
                        position = "bottom"
                    total = STRIP_SEGMENTS.get(typ, 50)
                    mappings = [{"start": 0, "end": total - 1, "edge": position}]
                edge = d.get("edge", "all")
                if edge not in ("all", "bottom", "top", "left", "right"):
                    edge = "all"
                cleaned.append({"ip": ip, "type": typ, "mappings": mappings, "edge": edge})
        return cleaned, monitor_index
    except Exception:
        return [], 0


def save_config(devices, monitor_index=0):
    with open(CONFIG_FILE, "w") as f:
        json.dump({"monitor": monitor_index, "devices": devices}, f, indent=4)


def get_credentials():
    """Return (email, password) from current environment."""
    email = os.getenv("TAPO_USERNAME") or ""
    password = os.getenv("TAPO_PASSWORD") or ""
    return email, password


def write_env_file(email, password):
    """Write .env file and update environment variables."""
    content = f"TAPO_USERNAME={email}\nTAPO_PASSWORD={password}\n"
    env_path = _runtime_path(".env")
    with open(env_path, "w", encoding="utf-8") as f:
        f.write(content)

    # Reload into process environment
    os.environ["TAPO_USERNAME"] = email
    os.environ["TAPO_PASSWORD"] = password
    load_dotenv(env_path, override=True)


def credentials_exist():
    email, password = get_credentials()
    return bool(email and password)


# -----------------------------
# Credentials Dialog
# -----------------------------

class CredentialsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Tapo Credentials")
        self.setMinimumWidth(360)

        email, password = get_credentials()

        layout = QVBoxLayout()
        form = QFormLayout()

        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("your-tapo-email@example.com")
        self.email_edit.setText(email)

        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Tapo password")
        if password:
            self.password_edit.setText(password)

        form.addRow("Tapo Email:", self.email_edit)
        form.addRow("Tapo Password:", self.password_edit)

        layout.addLayout(form)

        buttons = QHBoxLayout()
        save_btn = QPushButton("Save")
        cancel_btn = QPushButton("Cancel")

        save_btn.clicked.connect(self.save_credentials)
        cancel_btn.clicked.connect(self.reject)

        buttons.addWidget(save_btn)
        buttons.addWidget(cancel_btn)

        layout.addLayout(buttons)
        self.setLayout(layout)

    def save_credentials(self):
        email = self.email_edit.text().strip()
        password = self.password_edit.text().strip()

        if not email or not password:
            QMessageBox.warning(self, "Missing data", "Please enter both email and password.")
            return

        write_env_file(email, password)
        QMessageBox.information(self, "Saved", ".env updated with Tapo credentials.")
        self.accept()


def ensure_credentials(parent=None):
    """
    Ensure TAPO_USERNAME and TAPO_PASSWORD exist.
    If missing, open the credentials dialog.
    Returns True if credentials available, False otherwise.
    """
    if credentials_exist():
        return True

    dlg = CredentialsDialog(parent)
    result = dlg.exec()
    return result == QDialog.DialogCode.Accepted and credentials_exist()


# -----------------------------
# Zone Mapping UI
# -----------------------------

EDGES = ("bottom", "top", "left", "right")
EDGE_RGB = {
    "bottom": (80, 140, 255),
    "top": (255, 130, 80),
    "left": (255, 220, 80),
    "right": (80, 220, 130),
}
# HSV approximations for device preview (hue, sat, val)
EDGE_HSV = {"bottom": (220, 80, 80), "top": (25, 80, 80), "left": (50, 80, 80), "right": (150, 80, 80)}


class StripSelectWidget(QWidget):
    """Clickable visual strip. Click/drag to select ranges, click assigned to deselect."""

    selectionChanged = pyqtSignal()  # emitted when selection or assignments change

    def __init__(self, total=50, parent=None):
        super().__init__(parent)
        self._total = total
        self._assignments = {}  # seg_index -> edge name
        self._selected = set()  # currently selected segment indices
        self._drag_mode = None  # "select" or "deselect"
        self._hover = -1
        self.setMinimumHeight(56)
        self.setFixedHeight(56)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_assignments(self, assignments):
        self._assignments = dict(assignments)
        self.update()

    def get_selected(self):
        return sorted(self._selected)

    def clear_selection(self):
        self._selected.clear()
        self.update()

    def _seg_at(self, x):
        margin = 4
        seg_w = (self.width() - 2 * margin) / self._total
        idx = int((x - margin) / seg_w)
        return max(0, min(self._total - 1, idx))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        margin = 4
        bar_w = self.width() - 2 * margin
        bar_h = self.height() - 16
        seg_w = bar_w / self._total

        for i in range(self._total):
            x = margin + i * seg_w
            edge = self._assignments.get(i)
            in_sel = i in self._selected

            if in_sel:
                color = QColor(220, 230, 255)
                pen = QPen(QColor(255, 255, 255, 230), 1.5)
            elif edge:
                r, g, b = EDGE_RGB.get(edge, (80, 80, 80))
                color = QColor(r, g, b)
                pen = QPen(QColor(0, 0, 0, 50), 0.5)
            else:
                color = QColor(45, 50, 65)
                pen = QPen(QColor(0, 0, 0, 30), 0.5)

            if i == self._hover and not in_sel:
                color = color.lighter(130)

            p.setPen(pen)
            p.setBrush(QBrush(color))
            p.drawRoundedRect(QRectF(x, 4, seg_w - 1, bar_h), 2, 2)

        # Hover index label
        if 0 <= self._hover < self._total:
            p.setPen(QColor(200, 200, 255, 180))
            font = p.font()
            font.setPointSize(7)
            p.setFont(font)
            hx = margin + self._hover * seg_w
            edge = self._assignments.get(self._hover)
            label = f"{self._hover}"
            if edge:
                label += f" ({edge})"
            p.drawText(int(hx), int(4 + bar_h + 11), label)

        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            seg = self._seg_at(event.position().x())
            if seg in self._selected:
                self._drag_mode = "deselect"
                self._selected.discard(seg)
            else:
                self._drag_mode = "select"
                self._selected.add(seg)
            self.update()
            self.selectionChanged.emit()

    def mouseMoveEvent(self, event):
        seg = self._seg_at(event.position().x())
        self._hover = seg
        if event.buttons() & Qt.MouseButton.LeftButton and self._drag_mode:
            if self._drag_mode == "select":
                self._selected.add(seg)
            else:
                self._selected.discard(seg)
            self.selectionChanged.emit()
        self.update()

    def mouseReleaseEvent(self, event):
        self._drag_mode = None

    def leaveEvent(self, event):
        self._hover = -1
        self.update()


class MonitorPreviewWidget(QWidget):
    """Shows monitor outline with assigned segments on edges."""

    def __init__(self, total=50, parent=None):
        super().__init__(parent)
        self._total = total
        self._assignments = {}
        self.setMinimumSize(280, 170)
        self.setFixedHeight(170)

    def set_assignments(self, assignments):
        self._assignments = dict(assignments)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        margin = 28
        strip_t = 8
        mon = QRectF(margin, margin, self.width() - 2 * margin, self.height() - 2 * margin)

        # Monitor
        p.setPen(QPen(QColor(200, 200, 255, 100), 1))
        p.setBrush(QBrush(QColor(20, 24, 40, 80)))
        p.drawRoundedRect(mon, 6, 6)

        p.setPen(QColor(200, 200, 255, 50))
        font = p.font()
        font.setPointSize(8)
        p.setFont(font)
        p.drawText(mon, Qt.AlignmentFlag.AlignCenter, "Screen")

        # Group segments by edge and find contiguous runs
        edge_segs = {e: [] for e in EDGES}
        for s, e in sorted(self._assignments.items()):
            edge_segs[e].append(s)

        for edge, segs in edge_segs.items():
            if not segs:
                continue
            r, g, b = EDGE_RGB.get(edge, (80, 80, 80))
            color = QColor(r, g, b)
            total_on_edge = len(segs)

            for idx, _ in enumerate(segs):
                f0 = idx / total_on_edge
                f1 = (idx + 1) / total_on_edge
                p.setPen(QPen(QColor(0, 0, 0, 40), 0.5))
                p.setBrush(QBrush(color.lighter(100 + (idx % 2) * 12)))

                if edge == "bottom":
                    p.drawRect(QRectF(mon.left() + f0 * mon.width(), mon.bottom(), (f1 - f0) * mon.width(), strip_t))
                elif edge == "top":
                    p.drawRect(QRectF(mon.left() + f0 * mon.width(), mon.top() - strip_t, (f1 - f0) * mon.width(), strip_t))
                elif edge == "right":
                    p.drawRect(QRectF(mon.right(), mon.top() + f0 * mon.height(), strip_t, (f1 - f0) * mon.height()))
                elif edge == "left":
                    p.drawRect(QRectF(mon.left() - strip_t, mon.top() + f0 * mon.height(), strip_t, (f1 - f0) * mon.height()))

        # Edge labels
        p.setPen(QColor(200, 200, 255, 120))
        font.setPointSize(7)
        p.setFont(font)
        cx, cy = int(mon.center().x()), int(mon.center().y())
        p.drawText(cx - 16, int(mon.top() - strip_t - 2), "Top")
        p.drawText(cx - 16, int(mon.bottom() + strip_t + 12), "Bottom")
        p.drawText(int(mon.left() - strip_t - 20), cy + 4, "Left")
        p.drawText(int(mon.right() + strip_t + 3), cy + 4, "Right")

        p.end()


class ZoneMappingDialog(QDialog):
    """Interactive dialog: click segments on a visual strip, light them up IRL,
    then assign the selection to a screen edge."""

    def __init__(self, ip, device_type, mappings=None, total_segments=50, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Map Strip Zones")
        self.setMinimumWidth(520)
        self._total = total_segments
        self._assignments = {}  # seg_index -> edge

        # Load existing mappings
        self._directions = {}  # (edge, start_seg) → bool (True = reversed)
        for m in (mappings or []):
            for s in range(m.get("start", 0), m.get("end", 0) + 1):
                self._assignments[s] = m.get("edge", "bottom")
            if m.get("reverse"):
                self._directions[(m["edge"], m["start"])] = True

        # Background event loop for device commands
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._loop_thread.start()
        self._dev = None

        # --- UI ---
        layout = QVBoxLayout()

        self._status = QLabel("Connecting to device for live preview...")
        self._status.setStyleSheet("opacity: 0.7;")
        layout.addWidget(self._status)

        self._monitor = MonitorPreviewWidget(total_segments)
        layout.addWidget(self._monitor)

        strip_label = QLabel("Click & drag to select segments (they light up on the real strip):")
        strip_label.setWordWrap(True)
        layout.addWidget(strip_label)

        self._strip = StripSelectWidget(total_segments)
        self._strip.set_assignments(self._assignments)
        self._strip.selectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self._strip)

        # Assign buttons
        edge_row = QHBoxLayout()
        edge_row.addWidget(QLabel("Assign to:"))
        for edge in EDGES:
            btn = QPushButton(edge.capitalize())
            r, g, b = EDGE_RGB[edge]
            btn.setStyleSheet(f"background-color: rgba({r},{g},{b},200); color: white; font-weight: bold;")
            btn.clicked.connect(lambda _, e=edge: self._assign_edge(e))
            edge_row.addWidget(btn)
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self._clear_selected)
        edge_row.addWidget(clear_btn)
        layout.addLayout(edge_row)

        self._summary = QLabel()
        self._summary.setWordWrap(True)
        self._summary.setStyleSheet("opacity: 0.8; font-size: 11px;")
        layout.addWidget(self._summary)

        self._dir_layout = QVBoxLayout()
        layout.addLayout(self._dir_layout)

        view_btn = QPushButton("View All Mappings on Strip")
        view_btn.clicked.connect(self._preview_all)
        layout.addWidget(view_btn)

        # Global reverse toggle
        rev_all_btn = QPushButton("Reverse Entire Strip Direction")
        rev_all_btn.clicked.connect(self._reverse_all)
        layout.addWidget(rev_all_btn)

        btns = QHBoxLayout()
        ok_btn = QPushButton("OK")
        ok_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btns.addWidget(ok_btn)
        btns.addWidget(cancel_btn)
        layout.addLayout(btns)

        self.setLayout(layout)
        self._refresh_ui()

        # Connect to device
        self._connect_device(ip, device_type)

    def _connect_device(self, ip, device_type):
        async def _do():
            email, password = get_credentials()
            client = ApiClient(email, password)
            if device_type == "L920":
                self._dev = await client.l920(ip)
            elif device_type == "L930":
                self._dev = await client.l930(ip)
            if self._dev:
                await self._dev.on()

        def _done(future):
            try:
                future.result()
                QTimer.singleShot(0, lambda: self._status.setText(
                    "Connected! Select segments and assign to edges."))
                QTimer.singleShot(0, self._all_off)
            except Exception as e:
                QTimer.singleShot(0, lambda: self._status.setText(
                    f"Live preview unavailable ({e}). You can still map visually."))

        f = asyncio.run_coroutine_threadsafe(_do(), self._loop)
        f.add_done_callback(_done)

    def _send_strip(self, states):
        """Send a full-strip segment effect (50 states, one per segment)."""
        if not self._dev:
            return
        NONE_TYPE = getattr(SegmentEffectType, "None")

        async def _send():
            seg_ends = list(range(self._total))
            effect = SegmentEffect(
                name="Preview", type=NONE_TYPE, is_custom=True,
                enabled=True, brightness=100, display_colors=states[:4],
            ).with_segments(seg_ends).with_states(states)
            await self._dev.set_segment_effect(effect)

        asyncio.run_coroutine_threadsafe(_send(), self._loop)

    def _all_off(self):
        """Turn all segments off."""
        self._send_strip([(0, 1, 1, 0)] * self._total)

    def _on_selection_changed(self):
        selected = self._strip.get_selected()
        if not self._dev:
            return
        if selected:
            self._preview_highlight(selected)
        else:
            self._all_off()

    def _preview_highlight(self, selected):
        """Light up selected segments white, everything else off."""
        sel_set = set(selected)
        states = []
        for i in range(self._total):
            if i in sel_set:
                states.append((0, 1, 100, 0))  # Bright white
            else:
                states.append((0, 1, 1, 0))  # Off
        self._send_strip(states)

    def _preview_all(self):
        """Show all assigned edges with their colors on the real strip."""
        states = []
        for i in range(self._total):
            edge = self._assignments.get(i)
            if edge:
                h, s, v = EDGE_HSV.get(edge, (0, 0, 10))
                states.append((h, s, v, 0))
            else:
                states.append((0, 1, 1, 0))
        self._send_strip(states)

    def _assign_edge(self, edge):
        selected = self._strip.get_selected()
        if not selected:
            return
        for s in selected:
            self._assignments[s] = edge
        self._strip.set_assignments(self._assignments)
        self._strip.clear_selection()
        self._refresh_ui()
        self._all_off()

    def _clear_selected(self):
        selected = self._strip.get_selected()
        if not selected:
            return
        for s in selected:
            self._assignments.pop(s, None)
        self._strip.set_assignments(self._assignments)
        self._strip.clear_selection()
        self._refresh_ui()
        self._all_off()

    def _reverse_all(self):
        """Toggle reverse on every group."""
        groups = self._get_groups()
        for edge, start, end in groups:
            if start == end:
                continue
            cur = self._directions.get((edge, start), False)
            self._directions[(edge, start)] = not cur
        self._refresh_ui()

    def _get_groups(self):
        """Get contiguous segment groups: list of (edge, start, end)."""
        groups = []
        for edge in EDGES:
            segs = sorted(s for s, e in self._assignments.items() if e == edge)
            if not segs:
                continue
            start = prev = segs[0]
            for s in segs[1:]:
                if s == prev + 1:
                    prev = s
                else:
                    groups.append((edge, start, prev))
                    start = prev = s
            groups.append((edge, start, prev))
        return groups

    def _refresh_ui(self):
        self._monitor.set_assignments(self._assignments)
        groups = self._get_groups()

        # Summary text
        parts = []
        for edge, start, end in groups:
            rng = f"{start}-{end}" if start != end else f"{start}"
            parts.append(f"{edge.capitalize()}: seg {rng}")
        self._summary.setText("\n".join(parts) if parts else "No segments mapped yet")

        # Clear old direction buttons
        while self._dir_layout.count():
            item = self._dir_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        # Add direction toggle per group
        for edge, start, end in groups:
            if start == end:
                continue  # single segment, no direction needed
            row = QHBoxLayout()
            is_horiz = edge in ("top", "bottom")
            rev = self._directions.get((edge, start), False)

            if is_horiz:
                fwd_label = f"Seg {start}→{end}:  Screen Left → Right"
                rev_label = f"Seg {start}→{end}:  Screen Right → Left"
            else:
                fwd_label = f"Seg {start}→{end}:  Screen Top → Bottom"
                rev_label = f"Seg {start}→{end}:  Screen Bottom → Top"

            label = QLabel(rev_label if rev else fwd_label)
            label.setStyleSheet("font-size: 11px;")
            btn = QPushButton("Flip")
            btn.setFixedWidth(50)

            def _flip(_, e=edge, s=start, lbl=label, fl=fwd_label, rl=rev_label):
                cur = self._directions.get((e, s), False)
                self._directions[(e, s)] = not cur
                lbl.setText(rl if not cur else fl)

            btn.clicked.connect(_flip)
            row.addWidget(label)
            row.addWidget(btn)
            container = QWidget()
            container.setLayout(row)
            self._dir_layout.addWidget(container)

    def get_mappings(self):
        if not self._assignments:
            return []
        mappings = []
        for edge, start, end in self._get_groups():
            m = {"start": start, "end": end, "edge": edge}
            if self._directions.get((edge, start), False):
                m["reverse"] = True
            mappings.append(m)
        return sorted(mappings, key=lambda m: m["start"])

    def done(self, result):
        self._loop.call_soon_threadsafe(self._loop.stop)
        super().done(result)


# -----------------------------
# Device Row Widget
# -----------------------------

class DeviceRow(QWidget):
    def __init__(self, ip="", model="Generic", mappings=None, edge="all", parent=None):
        super().__init__(parent)

        self._mappings = mappings or []
        self._edge = edge

        ip = str(ip)
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)

        self.ip_box = QLineEdit()
        self.ip_box.setPlaceholderText("Device IP")
        self.ip_box.setText(ip)

        self.type_box = QComboBox()
        self.type_box.addItems(DEVICE_TYPES)
        if model in DEVICE_TYPES:
            self.type_box.setCurrentText(model)
        else:
            self.type_box.setCurrentText("Generic")

        self.map_btn = QPushButton("Map Zones")
        self.map_btn.setToolTip("Map strip segments to screen edges")
        self.map_btn.clicked.connect(self._open_mapping_dialog)

        self.edge_box = QComboBox()
        self.edge_box.addItems(["All", "Bottom", "Top", "Left", "Right"])
        edge_idx = {"all": 0, "bottom": 1, "top": 2, "left": 3, "right": 4}.get(edge, 0)
        self.edge_box.setCurrentIndex(edge_idx)
        self.edge_box.setToolTip("Screen edge this bulb samples color from")

        self.delete_btn = QPushButton("✕")
        self.delete_btn.setFixedWidth(32)

        layout.addWidget(self.ip_box)
        layout.addWidget(self.type_box)
        layout.addWidget(self.map_btn)
        layout.addWidget(self.edge_box)
        layout.addWidget(self.delete_btn)
        self.setLayout(layout)

        self.type_box.currentTextChanged.connect(self._update_controls)
        self._update_controls()

    def _update_controls(self):
        is_strip = self.type_box.currentText() in ZONE_DEVICE_TYPES
        self.map_btn.setVisible(is_strip)
        self.edge_box.setVisible(not is_strip)
        if is_strip:
            self._edge = "all"
        else:
            self._mappings = []

    def _open_mapping_dialog(self):
        ip = self.ip_box.text().strip()
        device_type = self.type_box.currentText()
        total = STRIP_SEGMENTS.get(device_type, 50)
        dlg = ZoneMappingDialog(ip, device_type, self._mappings, total, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._mappings = dlg.get_mappings()

    def get_data(self):
        data = {
            "ip": self.ip_box.text().strip(),
            "type": self.type_box.currentText(),
        }
        if self._mappings:
            data["mappings"] = self._mappings
        edge = ["all", "bottom", "top", "left", "right"][self.edge_box.currentIndex()]
        data["edge"] = edge
        return data


# -----------------------------
# Ambilight Controller (worker)
# -----------------------------

class AmbilightController(QObject):
    status_message = pyqtSignal(str, bool)  # (message, is_error)
    started = pyqtSignal()
    stopped = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.thread = None
        self.stop_event = None

    def start(self, config, monitor_index=0):
        # Stop previous run if active
        if self.thread and self.thread.is_alive():
            self.stop(join=True)

        if not config:
            self.status_message.emit("No devices configured. Add at least one device.", True)
            return

        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=self._worker,
            args=(config, self.stop_event, monitor_index),
            daemon=True
        )
        self.thread.start()
        self.started.emit()
        self.status_message.emit("TapoSync started.", False)
        print("TapoSync thread started")

    def stop(self, join=False):
        if self.stop_event:
            self.stop_event.set()
        if join and self.thread:
            self.thread.join()
        self.stopped.emit()
        self.status_message.emit("TapoSync stopped.", False)
        print("TapoSync stopped")

    async def _run(self, config, stop_event, monitor_index=0):
        # Reload env in case it changed
        load_dotenv(_runtime_path(".env"), override=True)
        email, password = get_credentials()
        if not email or not password:
            msg = "Missing Tapo credentials. Open “Credentials” and add your Tapo account."
            self.status_message.emit(msg, True)
            return

        try:
            client = ApiClient(email, password)
        except Exception as e:
            msg = f"Failed to create Tapo client. Check email/password in Credentials.\nDetails: {e}"
            self.status_message.emit(msg, True)
            return

        devices = []
        failed_ips = []

        # Connect each configured device
        for d in config:
            ip = d.get("ip", "")
            typ = d.get("type", "Generic")
            mappings = d.get("mappings", [])
            if not ip:
                continue

            try:
                if typ == "L920":
                    dev = await client.l920(ip)
                elif typ == "L930":
                    dev = await client.l930(ip)
                elif typ == "L530":
                    dev = await client.l530(ip)
                elif typ == "L535":
                    dev = await client.l535(ip)
                elif typ == "L630":
                    dev = await client.l630(ip)
                else:
                    dev = await client.generic(ip)

                await dev.on()
                total_segments = STRIP_SEGMENTS.get(typ, 0)
                bulb_edge = d.get("edge", "all")
                devices.append({
                    "dev": dev, "type": typ,
                    "mappings": mappings, "total_segments": total_segments,
                    "edge": bulb_edge,
                })
                if mappings:
                    n_mapped = sum(m.get("end", 0) - m.get("start", 0) + 1 for m in mappings)
                    print(f"Connected: {ip} ({typ}, {n_mapped} mapped segments)")
                else:
                    print(f"Connected: {ip} ({typ}, edge={bulb_edge})")

            except Exception as e:
                print(f"Failed to connect {ip} ({typ}): {e}")
                failed_ips.append(ip)

        if failed_ips and devices:
            msg = (
                "Some devices could not be reached:\n"
                + "\n".join(f" - {ip}" for ip in failed_ips)
                + "\n\nCheck their IPs, models, and that they are powered on."
            )
            self.status_message.emit(msg, True)

        if not devices:
            msg = "No devices connected. Check IPs, models, Wi-Fi, and that the devices are online."
            if failed_ips:
                msg += "\n\nFailed IPs:\n" + "\n".join(f" - {ip}" for ip in failed_ips)
            self.status_message.emit(msg, True)
            return

        print("TapoSync running with devices:")
        for d in config:
            print(f" - {d.get('ip', '')} ({d.get('type', '')})")

        sct = mss.mss()
        # monitors[0] is virtual (all combined), [1..n] are physical displays
        phys_index = monitor_index + 1
        if phys_index < len(sct.monitors):
            monitor = sct.monitors[phys_index]
        else:
            monitor = sct.monitors[1]  # fallback to primary display

        # Track repeated failures (e.g. if Tapo app takes over or devices drop)
        consecutive_failures = 0
        FAILURE_LIMIT = 300  # ~0.3s at 1ms sleep; adjust if needed

        NONE_TYPE = getattr(SegmentEffectType, "None")
        # Precompute per-segment sampling plan
        # Each group: (edge, seg_list, reverse)
        # Each segment gets its own screen slice from the edge
        strip_plans = {}
        for entry in devices:
            mappings = entry.get("mappings", [])
            total_seg = entry.get("total_segments", 50)
            if not mappings or entry["type"] not in ZONE_DEVICE_TYPES:
                continue
            groups = []
            for m in mappings:
                start, end = m.get("start", 0), m.get("end", 0)
                edge = m.get("edge", "bottom")
                reverse = m.get("reverse", False)
                segs = list(range(start, end + 1))
                if segs:
                    groups.append((edge, segs, reverse))
            strip_plans[id(entry)] = groups


        try:
            while not stop_event.is_set():
                frame = sct.grab(monitor)

                img = np.frombuffer(frame.bgra, dtype=np.uint8).reshape(frame.height, frame.width, 4)
                rgb = img[..., :3][:, :, ::-1]
                img_h, img_w = rgb.shape[:2]
                # 10% edge borders - wide enough to catch real content
                edge_px = max(1, int(img_h * 0.10))
                edge_pw = max(1, int(img_w * 0.10))

                # Top/bottom span full width, left/right span full height.
                # Corners naturally belong to whichever edge the user mapped them to.
                edge_borders = {
                    "bottom": rgb[img_h - edge_px:, :],
                    "top":    rgb[:edge_px, :],
                    "left":   rgb[:, :edge_pw],
                    "right":  rgb[:, img_w - edge_pw:],
                }

                # Downsample edge borders (16x) for speed
                DARK_THRESH = 40
                edge_down = {}
                for ename, border in edge_borders.items():
                    edge_down[ename] = border[::16, ::16]

                def _seg_color(pixels):
                    """Dominant color via vectorized HSV, circular hue median.
                    Returns color only if bright pixels occupy >15% of the area."""
                    if len(pixels) == 0:
                        return None
                    brightness = pixels.max(axis=1)
                    mask = brightness > DARK_THRESH
                    bright_frac = mask.sum() / len(pixels)
                    if bright_frac < 0.15:
                        return None
                    bright = pixels[mask] / 255.0
                    # Vectorized RGB → HSV
                    maxc = bright.max(axis=1)
                    minc = bright.min(axis=1)
                    delta = maxc - minc
                    v = maxc
                    s = np.where(maxc > 0, delta / maxc, 0)

                    # Only use pixels with real color (chroma > 0.05)
                    # Gray/white pixels get random hues from float noise
                    colorful = delta > 0.05
                    if colorful.sum() < 3:
                        # No colorful pixels - return white/gray based on brightness
                        med_v = float(np.median(v))
                        return 0, 1, med_v * 100

                    # Hue only from colorful pixels
                    r, g, b = bright[:, 0], bright[:, 1], bright[:, 2]
                    h = np.zeros_like(maxc)
                    mask_r = (maxc == r) & colorful
                    mask_g = (maxc == g) & colorful & ~mask_r
                    mask_b = colorful & ~mask_r & ~mask_g
                    h[mask_r] = ((g[mask_r] - b[mask_r]) / delta[mask_r]) % 6
                    h[mask_g] = (b[mask_g] - r[mask_g]) / delta[mask_g] + 2
                    h[mask_b] = (r[mask_b] - g[mask_b]) / delta[mask_b] + 4
                    h = h / 6.0

                    # Circular mean of hue from colorful pixels only
                    h_colorful = h[colorful]
                    hue_rad = h_colorful * 2 * np.pi
                    med_h = (np.arctan2(np.sin(hue_rad).mean(), np.cos(hue_rad).mean()) / (2 * np.pi)) % 1.0
                    med_s = float(np.median(s[colorful]))
                    med_v = float(np.median(v))
                    med_s = min(1.0, med_s * 1.4)
                    return med_h * 360, med_s * 100, med_v * 100

                # Per-edge overall HSV (for bulbs)
                edge_hsv = {}
                for edge_name, ds in edge_down.items():
                    if ds.size == 0:
                        edge_hsv[edge_name] = None
                        continue
                    flat = ds.reshape(-1, 3).astype(np.float32)
                    edge_hsv[edge_name] = _seg_color(flat)

                # Center color for bulbs on "all"
                center = rgb[edge_px:img_h - edge_px, edge_pw:img_w - edge_pw]
                cflt = center[::40, ::40].reshape(-1, 3).astype(np.float32)
                center_color = _seg_color(cflt)
                if center_color:
                    hue, sat, bri = int(center_color[0]), int(center_color[1]), int(center_color[2])
                else:
                    hue, sat, bri = 0, MIN_SAT, MIN_BRIGHTNESS

                # --- Build commands for all devices ---
                coros = []
                for entry in devices:
                    dev = entry["dev"]
                    total_seg = entry.get("total_segments", 50)
                    groups = strip_plans.get(id(entry))

                    if groups and entry["type"] in ZONE_DEVICE_TYPES:
                        seg_color = {}
                        for edge, seg_list, reverse in groups:
                            ds = edge_down.get(edge)
                            if ds is None or ds.size == 0:
                                continue
                            is_horiz = edge in ("top", "bottom")
                            n = len(seg_list)
                            edge_len = ds.shape[1] if is_horiz else ds.shape[0]

                            for idx, seg_i in enumerate(seg_list):
                                if reverse:
                                    frac0 = (n - 1 - idx) / n
                                    frac1 = (n - idx) / n
                                else:
                                    frac0 = idx / n
                                    frac1 = (idx + 1) / n

                                if is_horiz:
                                    c0 = int(frac0 * edge_len)
                                    c1 = max(c0 + 1, int(frac1 * edge_len))
                                    sl = ds[:, c0:c1]
                                else:
                                    r0 = int(frac0 * edge_len)
                                    r1 = max(r0 + 1, int(frac1 * edge_len))
                                    sl = ds[r0:r1, :]

                                flat = sl.reshape(-1, 3).astype(np.float32) if sl.size > 0 else np.empty((0, 3))
                                color = _seg_color(flat)

                                if color is None:
                                    new_h, new_s, new_v = 0, 0, 0
                                else:
                                    new_h, new_s, new_v = color

                                # No smoothing - display exactly what we detect
                                if color is None:
                                    seg_color[seg_i] = (0, 1, 1, 0)
                                else:
                                    seg_color[seg_i] = (int(new_h), max(1, int(new_s)), max(1, int(new_v)), 0)

                        if seg_color:
                            seg_ends = list(range(total_seg))
                            all_hsva = [
                                seg_color.get(s, (0, 1, 1, 0))
                                for s in range(total_seg)
                            ]
                            effect = SegmentEffect(
                                name="TapoSync",
                                type=NONE_TYPE,
                                is_custom=True,
                                enabled=True,
                                brightness=100,
                                display_colors=all_hsva[:4],
                            ).with_segments(seg_ends).with_states(all_hsva)
                            coros.append(dev.set_segment_effect(effect))
                    else:
                        # Bulb: use configured edge or global average
                        bulb_edge = entry.get("edge", "all")
                        bulb_color = edge_hsv.get(bulb_edge) if bulb_edge != "all" else None
                        if bulb_color:
                            b_hue = int(bulb_color[0])
                            b_sat = max(MIN_SAT, int(bulb_color[1]))
                            b_bri = max(MIN_BRIGHTNESS, int(bulb_color[2]))
                        else:
                            b_hue, b_sat, b_bri = hue, sat, bri

                        # Single combined call: hue + saturation + brightness
                        coros.append(
                            dev.set().hue_saturation(b_hue, b_sat).brightness(b_bri).send(dev)
                        )

                # --- Send to all devices in parallel ---
                if coros:
                    results = await asyncio.gather(*coros, return_exceptions=True)
                    any_success = any(not isinstance(r, Exception) for r in results)
                    needs_refresh = False
                    for r in results:
                        if isinstance(r, Exception):
                            err_str = str(r)
                            if "SessionTimeout" in err_str or "403" in err_str:
                                needs_refresh = True
                            else:
                                print(f"Device error: {r}")
                    if needs_refresh:
                        for entry in devices:
                            try:
                                await entry["dev"].refresh_session()
                            except Exception:
                                pass
                        any_success = True  # don't count refresh frames as failures
                else:
                    any_success = False

                if any_success:
                    consecutive_failures = 0
                else:
                    consecutive_failures += 1

                if consecutive_failures > FAILURE_LIMIT:
                    msg = (
                        "TapoSync lost control of all devices.\n\n"
                        "This usually means:\n"
                        "• The Tapo mobile app took over control\n"
                        "• Devices went offline or changed Wi-Fi\n"
                        "• The network changed (VPN / router reboot)\n\n"
                        "You can reopen the control panel from the tray and start TapoSync again."
                    )
                    self.status_message.emit(msg, True)
                    break

                await asyncio.sleep(0.01)  # ~100 fps cap, device is the bottleneck

        finally:
            for entry in devices:
                try:
                    await entry["dev"].off()
                except Exception:
                    pass

    def _worker(self, config, stop_event, monitor_index=0):
        try:
            asyncio.run(self._run(config, stop_event, monitor_index))
        finally:
            self.stopped.emit()


# -----------------------------
# Main GUI Window
# -----------------------------

class MainWindow(QWidget):
    def __init__(self, controller: AmbilightController, app_icon: QIcon | None):
        super().__init__()
        self.controller = controller
        self.app_icon = app_icon

        self.setObjectName("RootPanel")
        self.setWindowTitle("TapoSync")
        self.setMinimumSize(520, 480)

        if self.app_icon is not None:
            self.setWindowIcon(self.app_icon)

        self.apply_glass()
        # Apply optional Windows blur after the window is created
        QTimer.singleShot(0, self.enable_blur)

        # Layout directly on the window (no inner card widgets)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)

        title = QLabel("TapoSync")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        layout.addWidget(title)

        subtitle = QLabel(
            "Turn your Tapo bulbs and light strips into live ambient lighting\n"
            "that follows your screen in real time."
        )
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setStyleSheet("opacity: 0.85;")
        layout.addWidget(subtitle)

        # Monitor selector
        monitor_row = QHBoxLayout()
        monitor_label = QLabel("Display:")
        monitor_label.setStyleSheet("font-weight: bold;")
        self.monitor_box = QComboBox()
        self._populate_monitors()
        monitor_row.addWidget(monitor_label)
        monitor_row.addWidget(self.monitor_box, 1)
        layout.addLayout(monitor_row)

        self.rows = QVBoxLayout()
        layout.addLayout(self.rows)

        config, monitor_index = load_config()
        if monitor_index < self.monitor_box.count():
            self.monitor_box.setCurrentIndex(monitor_index)
        if config:
            for d in config:
                self.add_row(d.get("ip", ""), d.get("type", "Generic"), d.get("mappings"), d.get("edge", "all"))
        else:
            self.add_row()

        buttons = QHBoxLayout()
        add_btn = QPushButton("Add Device")
        add_btn.clicked.connect(self.add_row)

        creds_btn = QPushButton("Credentials")
        creds_btn.clicked.connect(self.open_credentials)

        start_btn = QPushButton("Save & Start")
        start_btn.clicked.connect(self.save_and_start)

        quit_btn = QPushButton("Quit")
        quit_btn.clicked.connect(self.quit_app)

        buttons.addWidget(add_btn)
        buttons.addWidget(creds_btn)
        buttons.addWidget(start_btn)
        buttons.addWidget(quit_btn)

        layout.addLayout(buttons)

        # Status row
        status_row = QHBoxLayout()
        self.status_label = QLabel("Status: Ready")
        self.status_label.setStyleSheet("opacity: 0.9;")
        status_row.addWidget(self.status_label)
        status_row.addStretch()
        layout.addLayout(status_row)

        # Small footer for open source vibe
        footer = QLabel("TapoSync • Free & open source")
        footer.setAlignment(Qt.AlignmentFlag.AlignRight)
        footer.setStyleSheet("opacity: 0.6; font-size: 10px;")
        layout.addWidget(footer)

        # Connect controller signals
        self.controller.status_message.connect(self.on_status_message)
        self.controller.started.connect(self.on_started)
        self.controller.stopped.connect(self.on_stopped)

    def apply_glass(self):
        # Transparent OS window, single glass card as the main widget
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(0, 0, 0, 0))
        self.setPalette(palette)
        self.setAutoFillBackground(False)

        # Only style the root panel, not every QWidget
        self.setStyleSheet("""
            QWidget#RootPanel {
                background-color: rgba(20, 24, 40, 140);  /* translucent bluish glass */
                border-radius: 16px;
                border: 1px solid rgba(200, 200, 255, 60);
            }
            QLabel {
                background-color: transparent;
                color: white;
            }
            QLineEdit, QComboBox, QSpinBox {
                background-color: rgba(30, 34, 60, 170);
                border: 1px solid rgba(200, 200, 255, 110);
                padding: 6px;
                border-radius: 8px;
                color: white;
            }
            QPushButton {
                background-color: rgba(80, 120, 200, 190);
                padding: 8px 14px;
                border-radius: 8px;
                color: white;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: rgba(110, 150, 230, 230);
            }
            QMenu {
                background-color: rgba(20, 24, 40, 230);
                color: white;
                border: 1px solid rgba(200, 200, 255, 80);
            }
            QMenu::item:selected {
                background-color: rgba(80, 120, 200, 220);
            }
        """)

    def enable_blur(self):
        """Optional: enable Windows blur / acrylic behind the window (best on Win10/11)."""
        try:
            hwnd = int(self.winId())

            class ACCENTPOLICY(ctypes.Structure):
                _fields_ = [
                    ("AccentState", ctypes.c_int),
                    ("AccentFlags", ctypes.c_int),
                    ("GradientColor", ctypes.c_int),
                    ("AnimationId", ctypes.c_int)
                ]

            class WINCOMPATTRDATA(ctypes.Structure):
                _fields_ = [
                    ("Attribute", ctypes.c_int),
                    ("Data", ctypes.POINTER(ACCENTPOLICY)),
                    ("SizeOfData", ctypes.c_size_t)
                ]

            accent = ACCENTPOLICY()
            accent.AccentState = 3  # ACCENT_ENABLE_BLURBEHIND

            data = WINCOMPATTRDATA()
            data.Attribute = 19  # WCA_ACCENT_POLICY
            data.Data = ctypes.pointer(accent)
            data.SizeOfData = ctypes.sizeof(accent)

            ctypes.windll.user32.SetWindowCompositionAttribute(hwnd, ctypes.byref(data))
        except Exception as e:
            print("Blur not applied:", e)

    def _populate_monitors(self):
        self.monitor_box.clear()
        with mss.mss() as sct:
            # sct.monitors[0] is the virtual screen (all combined)
            # sct.monitors[1..n] are the individual physical monitors
            for i, m in enumerate(sct.monitors[1:], start=1):
                self.monitor_box.addItem(
                    f"Display {i}  ({m['width']}x{m['height']})"
                )

    def add_row(self, ip="", type_name="Generic", mappings=None, edge="all"):
        row = DeviceRow(ip, type_name, mappings, edge)
        row.delete_btn.clicked.connect(lambda _, r=row: self.remove_row(r))
        self.rows.addWidget(row)

    def remove_row(self, row):
        row.setParent(None)

    def open_credentials(self):
        dlg = CredentialsDialog(self)
        dlg.exec()

    def save_and_start(self):
        if not ensure_credentials(self):
            QMessageBox.warning(self, "Credentials required", "Please configure Tapo credentials first.")
            return

        data = []
        for i in range(self.rows.count()):
            widget = self.rows.itemAt(i).widget()
            if isinstance(widget, DeviceRow):
                d = widget.get_data()
                if d["ip"]:
                    data.append(d)

        monitor_index = self.monitor_box.currentIndex()
        save_config(data, monitor_index)
        self.controller.start(data, monitor_index)

    def quit_app(self):
        self.controller.stop(join=True)
        QApplication.quit()

    def closeEvent(self, event):
        event.ignore()
        self.hide()

    # Controller signal handlers

    def on_status_message(self, msg: str, is_error: bool):
        if is_error:
            self.status_label.setText("Status: Error")
        else:
            # For non-error messages we keep it short; detailed text shows in popups
            self.status_label.setText("Status: " + msg.split("\n")[0])
        if is_error:
            QMessageBox.warning(self, "TapoSync", msg)

    def on_started(self):
        self.status_label.setText("Status: Running")

    def on_stopped(self):
        if self.status_label.text().startswith("Status: Running"):
            self.status_label.setText("Status: Stopped")


# -----------------------------
# System Tray Icon
# -----------------------------

class TrayIcon(QSystemTrayIcon):
    def __init__(self, controller: AmbilightController, window: MainWindow, app_icon: QIcon | None):
        if app_icon is not None:
            super().__init__(app_icon)
        else:
            icon = window.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
            super().__init__(icon)

        self.controller = controller
        self.window = window

        menu = QMenu()

        menu.addAction("Open Control Panel", self.open_window)
        menu.addAction("Configure Credentials", self.open_credentials)
        menu.addAction("Start TapoSync", self.start_taposync)
        menu.addAction("Stop TapoSync", self.stop_taposync)
        menu.addSeparator()
        menu.addAction("Quit", self.quit_app)

        self.setContextMenu(menu)
        self.setToolTip("TapoSync")

        self.activated.connect(self.on_activated)

        # Listen to controller for notifications
        self.controller.status_message.connect(self.on_status_message)

        self.show()

    def open_window(self):
        self.window.showNormal()
        self.window.activateWindow()

    def open_credentials(self):
        dlg = CredentialsDialog(self.window)
        dlg.exec()

    def start_taposync(self):
        if not ensure_credentials(self.window):
            QMessageBox.warning(self.window, "Credentials required", "Please configure Tapo credentials first.")
            return

        config, monitor_index = load_config()
        if not config:
            QMessageBox.information(self.window, "No devices", "No devices configured. Open the control panel first.")
            self.open_window()
            return

        self.controller.start(config, monitor_index)

    def stop_taposync(self):
        self.controller.stop()

    def quit_app(self):
        self.controller.stop(join=True)
        QApplication.quit()

    def on_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.open_window()

    def on_status_message(self, msg: str, is_error: bool):
        icon = QSystemTrayIcon.MessageIcon.Critical if is_error else QSystemTrayIcon.MessageIcon.Information
        self.showMessage("TapoSync", msg, icon, 5000)


# -----------------------------
# Entry + Icon Loader
# -----------------------------

def _asset_base():
    """Return the base directory for bundled assets (handles PyInstaller frozen exe)."""
    if getattr(sys, "frozen", False):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


def load_app_icon():
    """
    Load assets/icon.ico relative to this file, if it exists.
    Returns QIcon or None.
    """
    try:
        icon_path = os.path.join(_asset_base(), "assets", "icon.ico")
        if os.path.exists(icon_path):
            return QIcon(icon_path)
    except Exception:
        pass
    return None


if __name__ == "__main__":
    app = QApplication(sys.argv)

    app_icon = load_app_icon()
    if app_icon is not None:
        app.setWindowIcon(app_icon)

    controller = AmbilightController()
    window = MainWindow(controller, app_icon)
    tray = TrayIcon(controller, window, app_icon)

    window.show()
    sys.exit(app.exec())
