<p align="center">
  <img src="assets/icon.ico" width="96" alt="TapoSync icon">
</p>

<h1 align="center">TapoSync</h1>

<p align="center">
  Real-time screen-reactive ambient lighting for TP-Link Tapo smart bulbs and light strips.
  <br>
  <strong>No cloud. No subscriptions. No extra hardware.</strong>
</p>

<p align="center">
  <a href="../../releases/latest"><img src="https://img.shields.io/github/v/release/Plazor26/TapoSync?style=flat-square&label=download&color=blue" alt="Download"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/Plazor26/TapoSync?style=flat-square&color=green" alt="GPL-3.0"></a>
  <a href="../../actions/workflows/build-release.yml"><img src="https://img.shields.io/github/actions/workflow/status/Plazor26/TapoSync/build-release.yml?style=flat-square&label=build" alt="Build"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D4?style=flat-square" alt="Platform">
  <img src="https://img.shields.io/badge/python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python">
</p>

---

TapoSync captures the dominant color from your screen in real time and pushes it to your Tapo smart lights over the local network — turning your room into a reactive, immersive environment for gaming, movies, or everyday use.

It runs entirely offline. Your credentials stay on your machine. Nothing is ever uploaded.

## Features

- **Real-time color sync** — high-frequency screen sampling with sub-second latency to your lights
- **Multi-device control** — drive multiple Tapo bulbs and light strips simultaneously over async I/O
- **Frosted glass UI** — Windows acrylic blur composited via the undocumented `SetWindowCompositionAttribute` Win32 API
- **System tray integration** — minimize-to-tray with full background operation and tray notifications
- **Smart failure recovery** — consecutive-failure tracking auto-detects when devices go offline or the Tapo app takes over
- **Portable executable** — single-folder build via PyInstaller, no installer or admin rights needed
- **Zero telemetry** — no cloud, no analytics, no network calls beyond your local Wi-Fi

## Download

**[Download the latest release](../../releases/latest)** — grab `TapoSync-Windows.zip`, extract, run `TapoSync.exe`.

No installation. No admin privileges. No Python.

## Usage

1. Launch `TapoSync.exe`
2. Click **Credentials** and enter your TP-Link Tapo email and password
3. Add your device IPs and select the model for each
4. Click **Save & Start**
5. Minimize — TapoSync continues from the system tray

TapoSync stores two files next to the executable:

| File | Purpose |
|---|---|
| `.env` | Tapo credentials (local only, never uploaded) |
| `tapo_devices.json` | Device IP and model configuration |

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│  Main Thread (PyQt6 event loop)                              │
│                                                              │
│  ┌─────────────┐  ┌──────────────┐  ┌────────────────────┐  │
│  │  MainWindow  │  │  TrayIcon    │  │  CredentialsDialog │  │
│  │  (glass UI)  │  │  (context    │  │  (.env read/write) │  │
│  │              │  │   menu)      │  │                    │  │
│  └──────┬───────┘  └──────┬───────┘  └────────────────────┘  │
│         │                 │                                   │
│         ▼                 ▼                                   │
│  ┌──────────────────────────────────────┐                    │
│  │  AmbilightController (QObject)       │                    │
│  │  pyqtSignal bridge for thread safety │                    │
│  └──────────────┬───────────────────────┘                    │
│                 │ threading.Event (stop)                      │
│                 │ pyqtSignal (status)                         │
├─────────────────┼────────────────────────────────────────────┤
│  Worker Thread  │                                            │
│                 ▼                                             │
│  ┌──────────────────────────────────────────────────────┐    │
│  │  asyncio.run(_run)                                   │    │
│  │                                                      │    │
│  │  1. MSS screen grab (full monitor)                   │    │
│  │  2. NumPy downsample (stride 40) → mean RGB          │    │
│  │  3. RGB → HSV via colorsys                           │    │
│  │  4. await dev.set_hue_saturation() + set_brightness() │   │
│  │  5. Consecutive failure counter → auto-stop           │   │
│  │  6. await asyncio.sleep(0.001) → next frame          │    │
│  └──────────────────────────────────────────────────────┘    │
└──────────────────────────────────────────────────────────────┘
```

**Key design decisions:**

- **Threaded async worker** — the capture loop runs `asyncio.run()` on a daemon thread to avoid blocking the Qt event loop, with `pyqtSignal` bridging status updates back to the UI thread safely
- **Win32 composition API** — the glass effect uses `ctypes` to call `SetWindowCompositionAttribute` with `ACCENT_ENABLE_BLURBEHIND`, a technique that bypasses Qt's compositor entirely for native Windows acrylic
- **NumPy stride downsampling** — instead of resizing the frame, a `[::40, ::40]` stride slice reduces a full-resolution capture to ~50x30 samples before averaging, keeping per-frame cost under 1ms
- **Consecutive failure detection** — rather than crashing on a single device timeout, the controller tracks sequential failures across all devices and only stops after a sustained loss of control (300 consecutive failures), gracefully notifying the user

## Supported Devices

| Model | Type |
|---|---|
| Tapo L920 | LED light strip |
| Tapo L930 | LED light strip |
| Tapo L530 | Smart bulb |
| Tapo L535 | Smart bulb |
| Tapo L630 | Smart bulb |
| Generic | Any Tapo-compatible device |

## Building from Source

**Prerequisites:** Python 3.12+

```bash
pip install -r requirements.txt
pyinstaller TapoSync.spec
```

Output: `dist/TapoSync/TapoSync.exe`

### Automated Releases

Pushing a version tag builds the exe and publishes a GitHub Release automatically via CI:

```bash
git tag v1.0.0
git push origin v1.0.0
```

## Tech Stack

| Layer | Technology |
|---|---|
| GUI | PyQt6 with Windows acrylic blur via Win32 API |
| Screen capture | MSS (high-performance, no PIL dependency) |
| Image processing | NumPy (stride-based downsampling + vectorized mean) |
| Device control | Tapo Python SDK (async, local network) |
| Packaging | PyInstaller (single-folder portable build) |
| CI/CD | GitHub Actions (tag-triggered build + release) |

## Contributing

Pull requests, bug reports, and feature suggestions are welcome. Open an issue or submit a PR.

All contributions must be compatible with the GPL-3.0 license.

## License

Copyright (C) 2025 Plazor

TapoSync is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.

This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the [GNU General Public License](LICENSE) for more details.

## Disclaimer

TapoSync is an independent project and is not affiliated with, endorsed by, or connected to TP-Link or Tapo Inc. All trademarks and product names are the property of their respective owners.
