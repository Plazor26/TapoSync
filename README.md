# TapoSync

TapoSync is a free and open-source Windows application that turns Tapo smart bulbs and light strips into real-time screen-reactive ambient lighting. It mirrors dominant on-screen colors to your lights with low latency and runs entirely on your local network.

TapoSync does not use cloud services, does not send data anywhere, and does not collect telemetry.

## Features

- Real-time ambient lighting using fast screen sampling
- Supports multiple Tapo models (L920, L930, L530, L535, L630, and generic)
- Windows-native glass UI with blur and transparency
- Runs quietly from the system tray
- Automatic `.env` creation for non-technical users
- Error notifications for offline devices, invalid IPs, incorrect credentials, and control conflicts with the Tapo mobile app
- Completely free and open-source under GPL-3.0

## Download (Windows Only)

1. Open the **Releases** section of this repository.
2. Download the latest `TapoSync-Windows.zip`.
3. Extract the folder anywhere you like.
4. Run `TapoSync.exe`.

No installation is required.  
No administrator privileges are needed.  
No Python is required.

TapoSync creates two local files when first run:

- `.env` – stores your Tapo email and password
- `tapo_devices.json` – stores your configured devices

Both files remain on your system and are never uploaded.

## Usage

1. Open `TapoSync.exe`.
2. Select **Credentials** and enter your Tapo email/password.
3. Add device IPs and choose their model type.
4. Click **Save & Start**.
5. Minimize the window; TapoSync continues running from the tray.

## Building a Portable Executable

If you want to build your own executable:

Install PyInstaller:

```cmd
pip install pyinstaller
````

Build using the included spec file:

```cmd
pyinstaller TapoSync.spec
```

The portable build will be created in:

```
dist/TapoSync/
```

This build excludes `.env`, `tapo_devices.json`, and other local files.

## Contributing

Pull requests, feature suggestions, and bug reports are welcome.

Because the project uses GPL-3.0, any forks or derivative works must also remain open-source.

## License

TapoSync is licensed under GPL-3.0.
See the `LICENSE` file for details.

## Disclaimer

TapoSync is an independent project and is not affiliated with TP-Link or Tapo Inc.
All trademarks and product names are the property of their respective owners.
