#!/bin/bash
# ============================================================
#  tether_app.command — one-time setup + launcher
# ============================================================

# ── Colours ──────────────────────────────────────────────────
BOLD="\033[1m"; RESET="\033[0m"
GREEN="\033[32m"; RED="\033[31m"; YELLOW="\033[33m"; DIM="\033[2m"

ok()   { echo -e "  ${GREEN}✓${RESET} $*"; }
fail() { echo -e "  ${RED}✗${RESET} $*"; }
step() { echo -e "\n${BOLD}▶ $*${RESET}"; }
info() { echo -e "  ${DIM}$*${RESET}"; }

echo -e "\n${BOLD}╔══════════════════════════════════════════╗"
echo    "║        Tether Control — Setup            ║"
echo -e "╚══════════════════════════════════════════╝${RESET}"

# ── 1. Homebrew ───────────────────────────────────────────────
step "Homebrew"
for _brew in /opt/homebrew/bin/brew /usr/local/bin/brew; do
  [[ -x "$_brew" ]] && eval "$("$_brew" shellenv)" && break
done

if ! command -v brew &>/dev/null; then
  info "Not found — installing (this takes ~2 min, needs internet)..."
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  for _brew in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    [[ -x "$_brew" ]] && eval "$("$_brew" shellenv)" && break
  done
fi

if command -v brew &>/dev/null; then
  ok "Homebrew $(brew --version | head -1)"
else
  fail "Homebrew install failed. Visit https://brew.sh and retry."
  read -rp "Press Enter to close..."; exit 1
fi

# ── 2. Python (Homebrew, not system) ─────────────────────────
step "Python"
PY=""
for candidate in \
    /opt/homebrew/bin/python3.13 /usr/local/bin/python3.13 \
    /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 \
    /opt/homebrew/bin/python3.11 /usr/local/bin/python3.11 \
    /opt/homebrew/bin/python3    /usr/local/bin/python3; do
  [[ -x "$candidate" ]] && PY="$candidate" && break
done

if [[ -z "$PY" ]]; then
  info "Installing python@3.12 via Homebrew..."
  brew install python@3.12 2>&1 | tail -3
  for c in /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12; do
    [[ -x "$c" ]] && PY="$c" && break
  done
fi

[[ -n "$PY" ]] && ok "$("$PY" --version)" || { fail "Python not found"; read -rp "Press Enter..."; exit 1; }

# ── 3. Tkinter (separate Homebrew package) ───────────────────
step "Tkinter"
PY_VER=$("$PY" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
if "$PY" -c "import tkinter" &>/dev/null 2>&1; then
  ok "tkinter present (Python $PY_VER)"
else
  info "Installing python-tk@${PY_VER}..."
  brew install "python-tk@${PY_VER}" 2>&1 | tail -3
  "$PY" -c "import tkinter" &>/dev/null 2>&1 \
    && ok "tkinter installed" \
    || fail "tkinter install failed — UI may not open"
fi

# ── 4. Virtual environment + pip packages ────────────────────
step "Python packages (customtkinter)"
VENV="$HOME/.tether_venv"
if [[ ! -d "$VENV" ]]; then
  info "Creating venv at $VENV..."
  "$PY" -m venv --system-site-packages "$VENV"
fi
PY="$VENV/bin/python3"

if ! "$PY" -c "import customtkinter" &>/dev/null 2>&1; then
  info "Installing customtkinter..."
  "$PY" -m pip install --quiet customtkinter \
    && ok "customtkinter installed" \
    || { fail "pip install failed"; read -rp "Press Enter..."; exit 1; }
else
  ok "customtkinter already installed"
fi

# ── 5. ADB (android-platform-tools) ──────────────────────────
step "ADB (android-platform-tools)"
if command -v adb &>/dev/null; then
  ok "adb $(adb version 2>/dev/null | head -1)"
else
  info "Installing android-platform-tools via Homebrew..."
  brew install android-platform-tools 2>&1 | tail -3
  command -v adb &>/dev/null \
    && ok "adb $(adb version 2>/dev/null | head -1)" \
    || fail "adb not found after install — check Homebrew output above"
fi

# ── 6. scrcpy (screen mirror) ─────────────────────────────────
step "scrcpy (phone screen mirror)"
if command -v scrcpy &>/dev/null; then
  ok "$(scrcpy --version 2>/dev/null | head -1)"
else
  info "Installing scrcpy via Homebrew..."
  brew install scrcpy 2>&1 | tail -3
  command -v scrcpy &>/dev/null \
    && ok "$(scrcpy --version 2>/dev/null | head -1)" \
    || fail "scrcpy not found after install — mirror button will not work"
fi

# ── 7. curl (should be pre-installed, just verify) ────────────
step "curl"
command -v curl &>/dev/null \
  && ok "curl $(curl --version 2>/dev/null | head -1 | awk '{print $2}')" \
  || { fail "curl missing — install Xcode Command Line Tools: xcode-select --install"; }

# ── 8. SSH key ────────────────────────────────────────────────
step "SSH key for Termux"
KEY="$HOME/.ssh/tether_termux"
if [[ -f "$KEY" ]]; then
  ok "Key exists: $KEY"
else
  info "Generating new key..."
  mkdir -p "$HOME/.ssh"
  ssh-keygen -t ed25519 -f "$KEY" -N "" -C "tether_proxy" -q
  ok "Key created: $KEY"
fi

# ── Done ──────────────────────────────────────────────────────
echo -e "\n${GREEN}${BOLD}✓ All dependencies ready.${RESET}"
echo -e "${DIM}Launching Tether Control...${RESET}\n"

DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$PY" "$DIR/tether_app.py"
