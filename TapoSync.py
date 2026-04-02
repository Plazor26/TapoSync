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

from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QObject
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLineEdit, QComboBox, QLabel, QMessageBox,
    QSystemTrayIcon, QMenu, QStyle, QDialog, QFormLayout
)
from PyQt6.QtGui import QPalette, QColor, QIcon

from tapo import ApiClient


DEVICE_TYPES = ["L920", "L930", "L530", "L535", "L630", "Generic"]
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
        return []

    try:
        with open(CONFIG_FILE, "r") as f:
            data = json.load(f)

        cleaned = []
        if isinstance(data, list):
            for d in data:
                if not isinstance(d, dict):
                    continue
                ip = str(d.get("ip", "") or "")
                typ = d.get("type", "Generic")
                if typ not in DEVICE_TYPES:
                    typ = "Generic"
                cleaned.append({"ip": ip, "type": typ})
        return cleaned
    except Exception:
        return []


def save_config(devices):
    with open(CONFIG_FILE, "w") as f:
        json.dump(devices, f, indent=4)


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
# Device Row Widget
# -----------------------------

class DeviceRow(QWidget):
    def __init__(self, ip="", model="Generic", parent=None):
        super().__init__(parent)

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

        self.delete_btn = QPushButton("✕")
        self.delete_btn.setFixedWidth(32)

        layout.addWidget(self.ip_box)
        layout.addWidget(self.type_box)
        layout.addWidget(self.delete_btn)
        self.setLayout(layout)

    def get_data(self):
        return {
            "ip": self.ip_box.text().strip(),
            "type": self.type_box.currentText()
        }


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

    def start(self, config):
        # Stop previous run if active
        if self.thread and self.thread.is_alive():
            self.stop(join=True)

        if not config:
            self.status_message.emit("No devices configured. Add at least one device.", True)
            return

        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=self._worker,
            args=(config, self.stop_event),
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

    async def _run(self, config, stop_event):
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
                devices.append(dev)
                print(f"Connected: {ip} ({typ})")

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
        monitor = sct.monitors[0]

        # Track repeated failures (e.g. if Tapo app takes over or devices drop)
        consecutive_failures = 0
        FAILURE_LIMIT = 300  # ~0.3s at 1ms sleep; adjust if needed

        try:
            while not stop_event.is_set():
                frame = sct.grab(monitor)

                img = np.frombuffer(frame.bgra, dtype=np.uint8).reshape(frame.height, frame.width, 4)
                rgb = img[..., :3][:, :, ::-1]
                small = rgb[::40, ::40]

                r, g, b = small.mean(axis=(0, 1)).astype(int)
                h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)

                hue = int(h * 360)
                sat = max(MIN_SAT, int(s * 100))
                bri = max(MIN_BRIGHTNESS, int(v * 100))

                any_success = False
                for dev in devices:
                    try:
                        await dev.set_hue_saturation(hue=hue, saturation=sat)
                        await dev.set_brightness(bri)
                        any_success = True
                    except Exception:
                        pass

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

                await asyncio.sleep(0.001)

        finally:
            for dev in devices:
                try:
                    await dev.off()
                except Exception:
                    pass

    def _worker(self, config, stop_event):
        try:
            asyncio.run(self._run(config, stop_event))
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

        self.rows = QVBoxLayout()
        layout.addLayout(self.rows)

        config = load_config()
        if config:
            for d in config:
                self.add_row(d.get("ip", ""), d.get("type", "Generic"))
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
            QLineEdit, QComboBox {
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

    def add_row(self, ip="", type_name="Generic"):
        row = DeviceRow(ip, type_name)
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

        save_config(data)
        self.controller.start(data)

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

        config = load_config()
        if not config:
            QMessageBox.information(self.window, "No devices", "No devices configured. Open the control panel first.")
            self.open_window()
            return

        self.controller.start(config)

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
