# Tether Control

Route Android mobile data through a SOCKS5 proxy to specific apps (e.g. Dolphin{anty}) while your Mac stays on home WiFi.

## What it does

- Creates an SSH SOCKS5 tunnel from your Mac to your Android phone via USB ADB
- Your Mac's default internet stays on WiFi — only the proxy traffic uses AT&T mobile data
- Rotate IP by cycling airplane mode on the phone via ADB
- Mirror the phone screen to your Mac (scrcpy)
- Keeps the phone awake and Termux alive (Doze whitelist + wake lock)

## Requirements

- Android phone with USB Debugging enabled
- [Termux](https://termux.dev) installed on the phone with `openssh` (`pkg install openssh`)
- macOS (Intel or Apple Silicon)

## Setup

### One-time (new Mac)

1. Run `tether_setup.command` once — installs TTL bypass LaunchDaemons to avoid AT&T hotspot throttling (requires your password)

### Daily use

Double-click **`tether_app.command`** — it auto-installs all dependencies on first run:

| Dependency | Installed via |
|---|---|
| Homebrew | auto-installed if missing |
| Python 3.11+ | Homebrew |
| customtkinter | pip (venv) |
| ADB (android-platform-tools) | Homebrew |
| scrcpy | Homebrew |

Then just hit **Connect** in the UI.

## Proxy endpoint for Dolphin{anty}

```
Protocol: SOCKS5
Host:     127.0.0.1
Port:     1080
```

## Files

| File | Purpose |
|---|---|
| `tether_app.command` | Launcher — installs deps and opens GUI |
| `tether_app.py` | Main GUI application |
| `tether_setup.command` | One-time AT&T TTL bypass setup (run once per Mac) |
