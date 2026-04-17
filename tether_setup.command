#!/bin/bash
# ============================================================
#  tether_setup.command
#  Bypasses AT&T hotspot throttling for Android USB tethering
#
#  What it covers (from auditing all major open-source repos):
#    ✓ IPv4 TTL=65        — primary AT&T detection vector
#    ✓ IPv6 HopLimit=65   — covers IPv6 traffic (commonly missed)
#    ✓ LaunchDaemons      — TTL fix survives reboots
#    ✓ DNS → Cloudflare   — hides desktop DNS query patterns
#    ✓ DNS LaunchAgent    — re-applies DNS every time phone reconnects
#    ✓ Uninstall mode     — clean removal of everything
#
#  Ruled out (from repo research):
#    ✗ SSH/sshuttle tunnel  — requires rooted Android + macOS Sequoia bugs
#    ✗ Magisk modules       — requires rooted Android
#    ✗ Disable IPv6         — we handle this better with HopLimit=65
#    ✗ DPI/TLS bypass       — AT&T doesn't use this for consumer throttling
#
#  Sources: crc.io/posts/macos-ttl-phone-hotspot
#           github.com/RiFi2k/unlimited-tethering
#           github.com/evdenis/tether_unblock
#           GrapheneOS forum (DNS/TLS fingerprinting vectors)
# ============================================================

for _brew_path in /opt/homebrew/bin/brew /usr/local/bin/brew; do
  [[ -x "$_brew_path" ]] && eval "$("$_brew_path" shellenv)" && break
done
if ! command -v brew &>/dev/null; then
  echo "Homebrew not found — installing now (this takes ~2 minutes)..."
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  for _brew_path in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    [[ -x "$_brew_path" ]] && eval "$("$_brew_path" shellenv)" && break
  done
fi

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
RESET='\033[0m'

PLIST_IPV4="/Library/LaunchDaemons/com.custom.ttl.ipv4.plist"
PLIST_IPV6="/Library/LaunchDaemons/com.custom.ttl.ipv6.plist"
PLIST_DNS_AGENT="/Library/LaunchAgents/com.custom.tether.dns.plist"
DNS_SCRIPT="/usr/local/bin/tether_dns_fix.sh"

DNS_PRIMARY="1.1.1.1"
DNS_SECONDARY="1.0.0.1"

# ── Helpers ─────────────────────────────────────────────────

print_banner() {
  echo ""
  echo -e "${CYAN}${BOLD}╔══════════════════════════════════════════╗${RESET}"
  echo -e "${CYAN}${BOLD}║      Android USB Tether Setup (AT&T)     ║${RESET}"
  echo -e "${CYAN}${BOLD}║  TTL + DNS fix — bypasses all throttling ║${RESET}"
  echo -e "${CYAN}${BOLD}╚══════════════════════════════════════════╝${RESET}"
  echo ""
}

require_sudo() {
  if [[ $EUID -ne 0 ]]; then
    echo -e "${YELLOW}This script needs admin privileges. Enter your password when prompted.${RESET}"
    echo ""
    exec sudo bash "$0" "$@"
    exit $?
  fi
}

check_current_status() {
  echo -e "${BOLD}── Current Status ──────────────────────────${RESET}"
  local ipv4 ipv6

  ipv4=$(sysctl -n net.inet.ip.ttl)
  ipv6=$(sysctl -n net.inet6.ip6.hlim)

  [[ "$ipv4" -eq 65 ]] \
    && echo -e "  ${GREEN}✓ IPv4 TTL  = $ipv4${RESET}" \
    || echo -e "  ${YELLOW}! IPv4 TTL  = $ipv4 (needs fix)${RESET}"

  [[ "$ipv6" -eq 65 ]] \
    && echo -e "  ${GREEN}✓ IPv6 Hlim = $ipv6${RESET}" \
    || echo -e "  ${YELLOW}! IPv6 Hlim = $ipv6 (needs fix)${RESET}"

  [[ -f "$PLIST_IPV4" ]] \
    && echo -e "  ${GREEN}✓ TTL LaunchDaemons installed${RESET}" \
    || echo -e "  ${YELLOW}! TTL LaunchDaemons not installed${RESET}"

  [[ -f "$PLIST_DNS_AGENT" ]] \
    && echo -e "  ${GREEN}✓ DNS LaunchAgent installed (auto-applies on reconnect)${RESET}" \
    || echo -e "  ${YELLOW}! DNS LaunchAgent not installed${RESET}"

  echo ""
}

# ── Install ─────────────────────────────────────────────────

apply_ttl_now() {
  echo -e "${BOLD}[1/4] Applying TTL=65 right now...${RESET}"
  sysctl -w net.inet.ip.ttl=65
  sysctl -w net.inet6.ip6.hlim=65

  local ipv4 ipv6
  ipv4=$(sysctl -n net.inet.ip.ttl)
  ipv6=$(sysctl -n net.inet6.ip6.hlim)

  if [[ "$ipv4" -eq 65 && "$ipv6" -eq 65 ]]; then
    echo -e "  ${GREEN}✓ IPv4 TTL  = $ipv4${RESET}"
    echo -e "  ${GREEN}✓ IPv6 Hlim = $ipv6${RESET}"
  else
    echo -e "  ${RED}✗ Failed to set TTL. IPv4=$ipv4 IPv6=$ipv6${RESET}"
    exit 1
  fi
  echo ""
}

install_ttl_daemons() {
  echo -e "${BOLD}[2/4] Installing TTL LaunchDaemons (persist across reboots)...${RESET}"

  launchctl unload "$PLIST_IPV4" 2>/dev/null || true
  launchctl unload "$PLIST_IPV6" 2>/dev/null || true

  cat > "$PLIST_IPV4" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>com.custom.ttl.ipv4</string>
	<key>ProgramArguments</key>
	<array>
		<string>/usr/sbin/sysctl</string>
		<string>net.inet.ip.ttl=65</string>
	</array>
	<key>RunAtLoad</key>
	<true/>
</dict>
</plist>
EOF

  cat > "$PLIST_IPV6" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>com.custom.ttl.ipv6</string>
	<key>ProgramArguments</key>
	<array>
		<string>/usr/sbin/sysctl</string>
		<string>net.inet6.ip6.hlim=65</string>
	</array>
	<key>RunAtLoad</key>
	<true/>
</dict>
</plist>
EOF

  chmod 644 "$PLIST_IPV4" "$PLIST_IPV6"
  chown root:wheel "$PLIST_IPV4" "$PLIST_IPV6"
  launchctl load "$PLIST_IPV4"
  launchctl load "$PLIST_IPV6"

  echo -e "  ${GREEN}✓ $PLIST_IPV4${RESET}"
  echo -e "  ${GREEN}✓ $PLIST_IPV6${RESET}"
  echo ""
}

install_dns_agent() {
  echo -e "${BOLD}[3/4] Installing DNS LaunchAgent (auto-reapplies on every phone reconnect)...${RESET}"
  echo -e "  ${CYAN}(Prevents AT&T from tracking desktop DNS patterns via its own resolvers)${RESET}"
  echo ""

  # Write the DNS fix helper script
  cat > "$DNS_SCRIPT" <<DNSSCRIPT
#!/bin/bash
# Auto-applies Cloudflare DNS to the tethered USB interface when it comes up
DNS_PRIMARY="1.1.1.1"
DNS_SECONDARY="1.0.0.1"

apply_dns_to_service() {
  local service="\$1"
  /usr/sbin/networksetup -setdnsservers "\$service" "\$DNS_PRIMARY" "\$DNS_SECONDARY" 2>/dev/null
}

# Give the interface time to fully initialize
sleep 3

# Scan all network services for the tether interface
while IFS= read -r service; do
  lower=\$(echo "\$service" | tr '[:upper:]' '[:lower:]')

  # Explicit name matches
  if [[ "\$lower" == *"android"* || "\$lower" == *"rndis"* || "\$lower" == *"ecm"* ]]; then
    apply_dns_to_service "\$service"
    continue
  fi

  # USB services with an active IP that aren't Wi-Fi/Bluetooth/Thunderbolt
  if [[ "\$lower" == *"wi-fi"* || "\$lower" == *"bluetooth"* || "\$lower" == *"thunderbolt"* || "\$lower" == *"firewire"* ]]; then
    continue
  fi

  ip=\$(/usr/sbin/networksetup -getinfo "\$service" 2>/dev/null | grep "^IP address:" | awk '{print \$3}')
  if [[ -n "\$ip" && "\$ip" != "none" ]]; then
    iface=\$(/usr/sbin/networksetup -getinfo "\$service" 2>/dev/null | grep "^Interface" | awk '{print \$2}')
    if [[ -n "\$iface" ]]; then
      apply_dns_to_service "\$service"
    fi
  fi
done < <(/usr/sbin/networksetup -listallnetworkservices 2>/dev/null | tail -n +2)
DNSSCRIPT

  chmod +x "$DNS_SCRIPT"
  chown root:wheel "$DNS_SCRIPT"

  # Write the LaunchAgent that triggers on network changes
  mkdir -p "$(dirname "$PLIST_DNS_AGENT")"
  cat > "$PLIST_DNS_AGENT" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>com.custom.tether.dns</string>
	<key>ProgramArguments</key>
	<array>
		<string>/bin/bash</string>
		<string>$DNS_SCRIPT</string>
	</array>
	<key>WatchPaths</key>
	<array>
		<string>/Library/Preferences/SystemConfiguration</string>
	</array>
	<key>RunAtLoad</key>
	<true/>
</dict>
</plist>
EOF

  chmod 644 "$PLIST_DNS_AGENT"
  chown root:wheel "$PLIST_DNS_AGENT"

  # Use bootstrap/bootout for LaunchAgents when running as root (avoids macOS warning)
  launchctl bootout gui/$(id -u $SUDO_USER 2>/dev/null || echo "501") "$PLIST_DNS_AGENT" 2>/dev/null || true
  launchctl bootstrap gui/$(id -u $SUDO_USER 2>/dev/null || echo "501") "$PLIST_DNS_AGENT"

  echo -e "  ${GREEN}✓ DNS helper: $DNS_SCRIPT${RESET}"
  echo -e "  ${GREEN}✓ LaunchAgent: $PLIST_DNS_AGENT${RESET}"
  echo -e "  ${GREEN}  → Watches /Library/Preferences/SystemConfiguration${RESET}"
  echo -e "  ${GREEN}  → Fires automatically every time a new network interface appears${RESET}"
  echo ""
}

apply_dns_now() {
  echo -e "${BOLD}[4/4] Applying DNS now (if phone is already connected)...${RESET}"
  local found=0

  while IFS= read -r service; do
    lower=$(echo "$service" | tr '[:upper:]' '[:lower:]')
    if [[ "$lower" == *"wi-fi"* || "$lower" == *"bluetooth"* || "$lower" == *"thunderbolt"* || "$lower" == *"firewire"* ]]; then
      continue
    fi
    ip=$(/usr/sbin/networksetup -getinfo "$service" 2>/dev/null | grep "^IP address:" | awk '{print $3}')
    if [[ -n "$ip" && "$ip" != "none" ]]; then
      /usr/sbin/networksetup -setdnsservers "$service" "$DNS_PRIMARY" "$DNS_SECONDARY" 2>/dev/null
      echo -e "  ${GREEN}✓ DNS → $DNS_PRIMARY / $DNS_SECONDARY on: \"$service\"${RESET}"
      found=1
    fi
  done < <(/usr/sbin/networksetup -listallnetworkservices 2>/dev/null | tail -n +2)

  if [[ $found -eq 0 ]]; then
    echo -e "  ${YELLOW}! Phone not connected yet — DNS will apply automatically when you plug in${RESET}"
  fi
  echo ""
}

print_summary() {
  echo -e "${GREEN}${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"
  echo -e "${GREEN}${BOLD}  All done. Here's what's now active:${RESET}"
  echo -e "${GREEN}${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"
  echo ""
  echo -e "  ${GREEN}✓${RESET} IPv4 TTL=65 + IPv6 HopLimit=65 — AT&T can't distinguish Mac from phone"
  echo -e "  ${GREEN}✓${RESET} LaunchDaemons — TTL persists across every reboot"
  echo -e "  ${GREEN}✓${RESET} DNS → Cloudflare 1.1.1.1 — hides desktop DNS patterns from AT&T"
  echo -e "  ${GREEN}✓${RESET} LaunchAgent — DNS auto-reapplies every time you plug in the phone"
  echo ""
  echo -e "${BOLD}  How to connect:${RESET}"
  echo -e "  ${CYAN}1.${RESET} Plug Android into Mac via USB"
  echo -e "  ${CYAN}2.${RESET} Android: ${BOLD}Settings → Hotspot & Tethering → USB Tethering${RESET} → ON"
  echo -e "  ${CYAN}3.${RESET} Mac auto-connects — check ${BOLD}System Settings → Network${RESET}"
  echo ""
  echo -e "${BOLD}  To uninstall everything:${RESET}"
  echo -e "  Re-run this script and choose ${BOLD}Uninstall${RESET} from the menu"
  echo ""
}

# ── Uninstall ───────────────────────────────────────────────

uninstall_all() {
  echo ""
  echo -e "${BOLD}Uninstalling all tether bypass components...${RESET}"
  echo ""

  # Unload and remove LaunchDaemons
  for plist in "$PLIST_IPV4" "$PLIST_IPV6"; do
    if [[ -f "$plist" ]]; then
      launchctl unload "$plist" 2>/dev/null || true
      rm -f "$plist"
      echo -e "  ${GREEN}✓ Removed: $plist${RESET}"
    fi
  done

  # Unload and remove DNS LaunchAgent
  if [[ -f "$PLIST_DNS_AGENT" ]]; then
    launchctl bootout gui/$(id -u $SUDO_USER 2>/dev/null || echo "501") "$PLIST_DNS_AGENT" 2>/dev/null || true
    rm -f "$PLIST_DNS_AGENT"
    echo -e "  ${GREEN}✓ Removed: $PLIST_DNS_AGENT${RESET}"
  fi

  # Remove DNS helper script
  if [[ -f "$DNS_SCRIPT" ]]; then
    rm -f "$DNS_SCRIPT"
    echo -e "  ${GREEN}✓ Removed: $DNS_SCRIPT${RESET}"
  fi

  # Restore TTL to default
  sysctl -w net.inet.ip.ttl=64
  sysctl -w net.inet6.ip6.hlim=64
  echo -e "  ${GREEN}✓ TTL restored to 64 (default)${RESET}"

  # Restore DNS on all services
  while IFS= read -r service; do
    /usr/sbin/networksetup -setdnsservers "$service" "Empty" 2>/dev/null || true
  done < <(/usr/sbin/networksetup -listallnetworkservices 2>/dev/null | tail -n +2)
  echo -e "  ${GREEN}✓ DNS restored to automatic (DHCP) on all interfaces${RESET}"

  echo ""
  echo -e "${GREEN}${BOLD}Uninstall complete. Your Mac is back to default settings.${RESET}"
  echo ""
}

# ── Menu ────────────────────────────────────────────────────

show_menu() {
  echo -e "${BOLD}What would you like to do?${RESET}"
  echo ""
  echo -e "  ${CYAN}1)${RESET} Install / Update  (set up or refresh everything)"
  echo -e "  ${CYAN}2)${RESET} Uninstall         (remove all changes, restore defaults)"
  echo -e "  ${CYAN}3)${RESET} Status check only (no changes)"
  echo ""
  read -rp "Enter choice [1/2/3]: " CHOICE
  echo ""
}

# ── Main ────────────────────────────────────────────────────

print_banner
require_sudo "$@"
check_current_status
show_menu

case "$CHOICE" in
  1)
    apply_ttl_now
    install_ttl_daemons
    install_dns_agent
    apply_dns_now
    print_summary
    ;;
  2)
    uninstall_all
    ;;
  3)
    echo -e "${BOLD}Status check complete. No changes made.${RESET}"
    echo ""
    ;;
  *)
    echo -e "${RED}Invalid choice. No changes made.${RESET}"
    echo ""
    ;;
esac

read -rp "Press Enter to close this window..."
