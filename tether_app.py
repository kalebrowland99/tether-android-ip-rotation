#!/usr/bin/env python3
"""
Tether Control — macOS UI
One app for everything: proxy, IP rotation, screen mirror
"""

import os
import signal
import subprocess
import threading
import time
from pathlib import Path

# Add Homebrew to PATH so scrcpy/adb are found
for _p in ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin"]:
    if os.path.isdir(_p) and _p not in os.environ.get("PATH", ""):
        os.environ["PATH"] = _p + ":" + os.environ["PATH"]

import customtkinter as ctk

# ── Constants ────────────────────────────────────────────────────────────────

PROXY_PORT       = 1080
TERMUX_SSH_PORT  = 8022
PID_FILE         = Path("/tmp/tether_proxy.pid")
CONFIG_FILE      = Path.home() / ".tether_proxy_config"

DARK_GREEN  = "#1DB954"
DARK_RED    = "#E0341B"
DARK_ORANGE = "#E07B1B"
GRAY        = "#888888"

# Path probe: constant health check through the SOCKS5 tunnel
PROBE_INTERVAL_SEC   = 20
PROBE_CURL_MAX_SEC  = 8.0
PROBE_CONNECT_SEC   = 4.0
PROBE_SLOW_MS       = 5000.0
PROBE_FAILS_ROTATE  = 2
AUTO_ROTATE_COOLDOWN_SEC = 120

# ── Config ───────────────────────────────────────────────────────────────────

def load_config():
    cfg = {
        "TERMUX_USER": "",
        "PHONE_IP": "",
        "SAVED_KEY_PATH": str(Path.home() / ".ssh/tether_termux"),
    }
    if CONFIG_FILE.exists():
        for line in CONFIG_FILE.read_text().splitlines():
            if "=" in line:
                k, _, v = line.partition("=")
                cfg[k.strip()] = v.strip().strip('"')
    return cfg

def save_config(cfg):
    CONFIG_FILE.write_text("\n".join(f'{k}="{v}"' for k, v in cfg.items()))
    CONFIG_FILE.chmod(0o600)

# ── Helpers ──────────────────────────────────────────────────────────────────

def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=10, **kw)

def get_phone_ip_direct():
    """Ask the phone itself what its public IP is via Termux curl.
    This is always the AT&T IP regardless of what the Mac is connected to."""
    termux_curl = "/data/data/com.termux/files/usr/bin/curl"
    try:
        r = subprocess.run(
            ["adb", "shell", termux_curl, "-s", "--max-time", "6",
             "https://api.ipify.org"],
            capture_output=True, text=True, timeout=10
        )
        ip = r.stdout.strip()
        if r.returncode == 0 and ip and "." in ip:
            return ip
    except Exception:
        pass
    return None

def get_ip(via_proxy=False):
    try:
        if via_proxy:
            # Primary: ask the phone directly — unaffected by Mac's network
            direct = get_phone_ip_direct()
            if direct:
                return direct
            # Fallback: through SOCKS5 proxy
            if is_proxy_running():
                r = subprocess.run(
                    ["curl", "-s", "--max-time", "6", "--socks5",
                     f"127.0.0.1:{PROXY_PORT}", "https://api.ipify.org"],
                    capture_output=True, text=True, timeout=9
                )
                if r.returncode == 0 and r.stdout.strip():
                    return r.stdout.strip()
            return "proxy offline"
        r = subprocess.run(
            ["curl", "-s", "--max-time", "6", "https://api.ipify.org"],
            capture_output=True, text=True, timeout=9
        )
        return r.stdout.strip() if r.returncode == 0 else "—"
    except Exception:
        return "—"

def get_carrier(ip):
    try:
        r = subprocess.run(
            ["curl", "-s", "--max-time", "4", f"https://ipinfo.io/{ip}/org"],
            capture_output=True, text=True, timeout=6
        )
        return r.stdout.strip()[:35] if r.returncode == 0 else ""
    except Exception:
        return ""

def run_proxy_path_probe():
    """Time an HTTPS request through 127.0.0.1:SOCKS5. Returns
    (ok, latency_ms_or_None, err_detail). If proxy is off, returns (True, None, "idle")."""
    if not is_proxy_running():
        return True, None, "idle"
    try:
        t0 = time.perf_counter()
        r = subprocess.run(
            [
                "curl", "-s", "-o", "/dev/null", "-w", "%{time_total}",
                "--max-time", str(int(PROBE_CURL_MAX_SEC)),
                "--connect-timeout", str(int(PROBE_CONNECT_SEC)),
                "--socks5", f"127.0.0.1:{PROXY_PORT}", "https://api.ipify.org",
            ],
            capture_output=True, text=True, timeout=PROBE_CURL_MAX_SEC + 2
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if r.returncode != 0:
            err = (r.stderr or "curl failed")[:40]
            return False, None, err
        try:
            curl_report_ms = float((r.stdout or "0").strip() or 0) * 1000.0
        except ValueError:
            curl_report_ms = elapsed_ms
        # Use the larger of wall vs curl time (stricter)
        reported = max(curl_report_ms, elapsed_ms * 0.95)
        if reported > PROBE_SLOW_MS:
            return False, reported, f"slow ({reported/1000:.1f}s)"
        return True, reported, "ok"
    except subprocess.TimeoutExpired:
        return False, None, "timeout"
    except Exception as e:
        return False, None, str(e)[:40]

def is_proxy_running():
    if not PID_FILE.exists():
        return False
    try:
        os.kill(int(PID_FILE.read_text().strip()), 0)
        return True
    except (ValueError, OSError):
        return False

def kill_proxy():
    if PID_FILE.exists():
        try:
            os.kill(int(PID_FILE.read_text().strip()), signal.SIGTERM)
        except Exception:
            pass
        PID_FILE.unlink(missing_ok=True)
    subprocess.run(
        ["pkill", "-f", f"ssh.*{PROXY_PORT}.*{TERMUX_SSH_PORT}"],
        capture_output=True
    )

# ── Main App ─────────────────────────────────────────────────────────────────

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

class TetherApp(ctk.CTk):

    def __init__(self):
        super().__init__()
        self.title("Tether Control")
        self.geometry("480x980")
        self.resizable(True, True)
        self.minsize(460, 720)

        self._scrcpy_proc = None
        self._rotating    = False
        self._refreshing  = False
        self._probe_fail_streak  = 0
        self._last_auto_rotate_ts = 0.0

        self._build_ui()
        self.after(300, self._full_refresh)
        self._schedule_refresh()
        self.after(2000, self._on_probe_timer)

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        pad = {"padx": 20}

        # ── Header
        ctk.CTkLabel(self, text="🔗  Tether Control",
                     font=ctk.CTkFont(size=22, weight="bold")).pack(pady=(16, 2))
        ctk.CTkLabel(self, text="Android mobile data → Dolphin{anty} proxy",
                     font=ctk.CTkFont(size=12), text_color=GRAY).pack(pady=(0, 10))

        # ── Status card
        sc = ctk.CTkFrame(self, corner_radius=12)
        sc.pack(fill="x", pady=(0, 6), **pad)

        ctk.CTkLabel(sc, text="STATUS",
                     font=ctk.CTkFont(size=10, weight="bold"),
                     text_color=GRAY).pack(anchor="w", padx=16, pady=(8, 2))

        self._proxy_lbl  = self._status_row(sc, "Proxy")
        self._ttl_lbl    = self._status_row(sc, "TTL")
        self._adb_lbl    = self._status_row(sc, "ADB")
        self._probe_lbl  = self._status_row(sc, "Path", last=True)

        # ── IP + Endpoint in one row to save vertical space
        ie = ctk.CTkFrame(self, fg_color="transparent")
        ie.pack(fill="x", pady=(0, 6), **pad)

        ic = ctk.CTkFrame(ie, corner_radius=12)
        ic.pack(side="left", expand=True, fill="both", padx=(0, 6))

        ctk.CTkLabel(ic, text="MOBILE IP",
                     font=ctk.CTkFont(size=10, weight="bold"),
                     text_color=GRAY).pack(anchor="w", padx=12, pady=(8, 2))

        self._ip_lbl = ctk.CTkLabel(ic, text="—",
                                     font=ctk.CTkFont(size=20, weight="bold"))
        self._ip_lbl.pack(anchor="w", padx=12)

        self._carrier_lbl = ctk.CTkLabel(ic, text="",
                                          font=ctk.CTkFont(size=10),
                                          text_color=GRAY)
        self._carrier_lbl.pack(anchor="w", padx=12, pady=(0, 8))

        ec = ctk.CTkFrame(ie, corner_radius=12)
        ec.pack(side="left", expand=True, fill="both")

        ctk.CTkLabel(ec, text="PROXY ENDPOINT",
                     font=ctk.CTkFont(size=10, weight="bold"),
                     text_color=GRAY).pack(anchor="w", padx=12, pady=(8, 2))

        self._ep_lbl = ctk.CTkLabel(ec,
                                     text=f"socks5://127.0.0.1:{PROXY_PORT}",
                                     font=ctk.CTkFont(size=11, family="Courier New"))
        self._ep_lbl.pack(anchor="w", padx=12)

        self._copy_btn = ctk.CTkButton(ec, text="Copy", width=64, height=26,
                                        command=self._copy_endpoint)
        self._copy_btn.pack(anchor="w", padx=12, pady=(4, 8))

        ap = ctk.CTkFrame(self, fg_color="transparent")
        ap.pack(fill="x", pady=(0, 6), **pad)
        self._sw_auto_probe = ctk.CTkSwitch(
            ap, text="Auto-rotate on slow or failed path probe  (2 strikes, "
            f"≥{int(PROBE_SLOW_MS/1000)}s, every {PROBE_INTERVAL_SEC}s)",
            font=ctk.CTkFont(size=12),
            command=self._on_auto_probe_toggle,
        )
        self._sw_auto_probe.select()
        self._sw_auto_probe.pack(anchor="w")
        ctk.CTkLabel(
            ap,
            text=f"Probe: HTTPS via SOCKS5. Cooldown {AUTO_ROTATE_COOLDOWN_SEC // 60} min after auto-rotate.",
            font=ctk.CTkFont(size=10), text_color=GRAY,
        ).pack(anchor="w", pady=(2, 0))

        # ── Action buttons row 1
        r1 = ctk.CTkFrame(self, fg_color="transparent")
        r1.pack(fill="x", pady=(0, 5), **pad)

        self._connect_btn = ctk.CTkButton(
            r1, text="Connect", height=40,
            fg_color="#1a6e35", hover_color="#145528",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._on_connect)
        self._connect_btn.pack(side="left", expand=True, fill="x", padx=(0, 5))

        self._disconnect_btn = ctk.CTkButton(
            r1, text="Disconnect", height=40,
            fg_color="#6e1a1a", hover_color="#551414",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._on_disconnect)
        self._disconnect_btn.pack(side="left", expand=True, fill="x")

        # ── Action buttons row 2
        r2 = ctk.CTkFrame(self, fg_color="transparent")
        r2.pack(fill="x", pady=(0, 8), **pad)

        self._mirror_btn = ctk.CTkButton(
            r2, text="📱  Mirror Phone", height=40,
            font=ctk.CTkFont(size=13),
            command=self._on_mirror)
        self._mirror_btn.pack(side="left", expand=True, fill="x", padx=(0, 5))

        self._rotate_btn = ctk.CTkButton(
            r2, text="↺  Rotate IP", height=40,
            font=ctk.CTkFont(size=13),
            fg_color="#2b4a7a", hover_color="#213a61",
            command=self._on_rotate)
        self._rotate_btn.pack(side="left", expand=True, fill="x", padx=(0, 5))

        self._wake_btn = ctk.CTkButton(
            r2, text="⚡  Wake Phone", height=40,
            font=ctk.CTkFont(size=13),
            fg_color="#5a3a00", hover_color="#3d2700",
            command=self._on_wake)
        self._wake_btn.pack(side="left", expand=True, fill="x")

        # ── Row 3: Hotspot TTL fix
        r3 = ctk.CTkFrame(self, fg_color="transparent")
        r3.pack(fill="x", pady=(0, 8), **pad)

        self._ttl_fix_btn = ctk.CTkButton(
            r3, text="📶  Fix Hotspot TTL  (iPhone / other devices on hotspot)",
            height=36,
            font=ctk.CTkFont(size=12),
            fg_color="#2a2a5a", hover_color="#1e1e45",
            command=self._on_fix_hotspot_ttl)
        self._ttl_fix_btn.pack(fill="x")

        # ── Key setup button (hidden until needed)
        self._key_btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._key_btn_frame.pack(fill="x", pady=(0, 4), **pad)
        self._key_setup_btn = ctk.CTkButton(
            self._key_btn_frame,
            text="📲  Send Auth Key to Termux via ADB  (automatic)",
            height=34,
            fg_color="#5a4a00", hover_color="#3d3200",
            font=ctk.CTkFont(size=12),
            command=lambda: None)
        # Hidden by default
        self._setup_cmd_cache = ""

        # ── Log (fills all remaining space)
        ctk.CTkLabel(self, text="ACTIVITY LOG",
                     font=ctk.CTkFont(size=10, weight="bold"),
                     text_color=GRAY).pack(anchor="w", **pad, pady=(0, 3))

        self._log = ctk.CTkTextbox(self, height=340,
                                    font=ctk.CTkFont(size=11, family="Courier New"),
                                    corner_radius=10)
        self._log.pack(fill="both", expand=True, pady=(0, 16), **pad)
        self._log.configure(state="disabled")

    def _status_row(self, parent, label, last=False):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(1, 10 if last else 1))
        ctk.CTkLabel(row, text=label, width=52, anchor="w",
                     font=ctk.CTkFont(size=12)).pack(side="left")
        lbl = ctk.CTkLabel(row, text="Checking...", text_color=GRAY,
                            font=ctk.CTkFont(size=12))
        lbl.pack(side="left")
        return lbl

    # ── Logging ───────────────────────────────────────────────────────────────

    def _log_msg(self, msg):
        ts = time.strftime("%H:%M:%S")
        self._log.configure(state="normal")
        self._log.insert("end", f"{ts}  {msg}\n")
        self._log.see("end")
        self._log.configure(state="disabled")

    # ── Refresh loop ──────────────────────────────────────────────────────────

    def _schedule_refresh(self):
        self.after(5000, self._tick)

    def _tick(self):
        self._full_refresh()
        self.after(5000, self._tick)

    def _full_refresh(self):
        # Status checks only — never triggers reconnect
        if not self._rotating:
            threading.Thread(target=self._t_proxy_status, daemon=True).start()
            threading.Thread(target=self._t_ttl_status,   daemon=True).start()
            threading.Thread(target=self._t_adb_status,   daemon=True).start()
            threading.Thread(target=self._t_fetch_ip,     daemon=True).start()
            # Re-apply stay-awake every refresh cycle while proxy is running
            if is_proxy_running():
                threading.Thread(target=self._t_keep_awake, daemon=True).start()

    def _on_auto_probe_toggle(self):
        on = self._sw_auto_probe.get() == 1
        if not on:
            self._probe_fail_streak = 0
            if not self._rotating:
                self.after(0, lambda: self._probe_lbl.configure(
                    text="Auto-rotate off", text_color=GRAY))

    def _on_probe_timer(self):
        threading.Thread(target=self._t_probe_once, daemon=True).start()
        self.after(PROBE_INTERVAL_SEC * 1000, self._on_probe_timer)

    def _t_probe_once(self):
        if self._rotating:
            self.after(0, lambda: self._probe_lbl.configure(
                text="—  (rotating…)", text_color=GRAY))
            return
        ok, ms, detail = run_proxy_path_probe()
        if detail == "idle":
            self._probe_fail_streak = 0
            self.after(0, lambda: self._probe_lbl.configure(
                text="—  (proxy off)", text_color=GRAY))
            return
        if self._sw_auto_probe.get() != 1:
            if ok and ms is not None:
                self.after(0, lambda m=ms: self._probe_lbl.configure(
                    text=f"OK · {m:.0f}ms  (auto off)", text_color=DARK_GREEN))
            else:
                fl = f"FAIL" if ms is None else f"SLOW · {ms:.0f}ms"
                self.after(0, lambda f=fl: self._probe_lbl.configure(
                    text=f"{f}  (auto off)", text_color=DARK_ORANGE))
            return
        if ok and ms is not None:
            self._probe_fail_streak = 0
            self.after(0, lambda m=ms: self._probe_lbl.configure(
                text=f"OK · {m:.0f}ms", text_color=DARK_GREEN))
            return
        if self._probe_fail_streak < PROBE_FAILS_ROTATE:
            self._probe_fail_streak += 1
        lab = f"FAIL" if ms is None else f"SLOW · {ms:.0f}ms"
        self.after(0, lambda l=lab, s=self._probe_fail_streak: self._probe_lbl.configure(
            text=f"{l}  ({s}/{PROBE_FAILS_ROTATE})",
            text_color=DARK_ORANGE if s < PROBE_FAILS_ROTATE else DARK_RED
        ))
        if self._probe_fail_streak >= PROBE_FAILS_ROTATE:
            self.after(0, self._try_auto_rotate)

    def _try_auto_rotate(self):
        if self._rotating or self._sw_auto_probe.get() != 1 or not is_proxy_running():
            return
        if time.time() - self._last_auto_rotate_ts < AUTO_ROTATE_COOLDOWN_SEC:
            return
        self._last_auto_rotate_ts = time.time()
        self._probe_fail_streak = 0
        self._start_rotate("auto")

    def _start_rotate(self, source="manual"):
        if self._rotating:
            return
        self._rotating = True
        self.after(0, lambda: self._rotate_btn.configure(
            state="disabled", text="Rotating…"))
        if source == "auto":
            self.after(0, self._show_auto_rotate_dialog)
        threading.Thread(
            target=self._t_rotate, kwargs={"source": source},
            daemon=True
        ).start()

    def _show_auto_rotate_dialog(self):
        if getattr(self, "_auto_rotate_win", None) is not None:
            try:
                if self._auto_rotate_win.winfo_exists():
                    self._auto_rotate_win.destroy()
            except Exception:
                pass
        w = ctk.CTkToplevel(self)
        self._auto_rotate_win = w
        w.title("Path slow — rotating IP")
        w.resizable(False, False)
        w.transient(self)
        ctk.CTkLabel(
            w,
            text=(f"The link failed our check or was very slow (≥{int(PROBE_SLOW_MS/1000)}s).\n\n"
                  "An automatic IP rotation is running. "
                  "Expect 30–60 seconds. Watch the activity log for progress."),
            font=ctk.CTkFont(size=14),
            justify="center", wraplength=400,
        ).pack(padx=24, pady=(22, 14))
        ctk.CTkButton(
            w, text="OK", width=100, height=32,
            command=lambda: self._safe_close_auto_dialog(w)
        ).pack(pady=(0, 20))
        w.update_idletasks()
        w.update()
        w_w, w_h = 440, 200
        px = self.winfo_rootx() + (self.winfo_width() // 2) - (w_w // 2)
        py = self.winfo_rooty() + (self.winfo_height() // 2) - (w_h // 2)
        w.geometry(f"{w_w}x{w_h}+{int(px)}+{int(py)}")
        w.lift()
        w.focus()
        w.after(12_000, lambda: self._safe_close_auto_dialog(w))

    def _safe_close_auto_dialog(self, w):
        try:
            if w and w.winfo_exists():
                w.destroy()
        except Exception:
            pass
        if getattr(self, "_auto_rotate_win", None) is w:
            self._auto_rotate_win = None

    def _t_keep_awake(self):
        """Prevent Android Doze from killing Termux sshd.
        The real enemy is Doze mode, not screen timeout."""
        cmds = [
            # Exempt Termux from Doze entirely — sshd keeps running screen-off
            ["adb", "shell", "dumpsys", "deviceidle", "whitelist", "+com.termux"],
            # Stay-on while USB is plugged (7 = USB+AC+wireless)
            ["adb", "shell", "settings", "put", "global",
             "stay_on_while_plugged_in", "7"],
            # Acquire a partial wake lock via Termux wake-lock (if termux-api installed)
            ["adb", "shell",
             "/data/data/com.termux/files/usr/bin/termux-wake-lock"],
        ]
        for c in cmds:
            try:
                subprocess.run(c, capture_output=True, timeout=5)
            except Exception:
                pass

    def _t_proxy_status(self):
        running = is_proxy_running()
        self.after(0, lambda: self._proxy_lbl.configure(
            text="● Running" if running else "○ Stopped",
            text_color=DARK_GREEN if running else DARK_RED
        ))

    def _t_ttl_status(self):
        try:
            ttl = run(["sysctl", "-n", "net.inet.ip.ttl"]).stdout.strip()
            ok  = ttl == "65"
            self.after(0, lambda: self._ttl_lbl.configure(
                text=f"✓ {ttl} — bypass active" if ok else f"✗ {ttl} — run tether_setup.command",
                text_color=DARK_GREEN if ok else DARK_RED
            ))
        except Exception:
            pass

    def _t_adb_status(self):
        try:
            out = run(["adb", "devices"]).stdout
            connected = out.count("device") > 1
            model = ""
            if connected:
                m = run(["adb", "shell", "getprop", "ro.product.model"])
                model = f" ({m.stdout.strip()})" if m.returncode == 0 else ""
            self.after(0, lambda: self._adb_lbl.configure(
                text=f"✓ Connected{model}" if connected else "○ No device — plug in phone",
                text_color=DARK_GREEN if connected else DARK_ORANGE
            ))
        except Exception:
            self.after(0, lambda: self._adb_lbl.configure(
                text="— ADB not installed", text_color=GRAY))

    def _t_fetch_ip(self):
        if not is_proxy_running():
            self.after(0, lambda: self._ip_lbl.configure(
                text="—", text_color="gray"))
            self.after(0, lambda: self._carrier_lbl.configure(
                text="proxy offline"))
            return
        ip      = get_ip(via_proxy=True)
        carrier = get_carrier(ip) if ip != "—" else ""
        self.after(0, lambda: self._ip_lbl.configure(
            text=ip, text_color="white"))
        self.after(0, lambda: self._carrier_lbl.configure(text=carrier))

    # ── Button actions ────────────────────────────────────────────────────────

    def _show_copy_key_btn(self, cmd):
        self._setup_cmd_cache = cmd
        self._key_setup_btn.configure(
            text="🔧  Auto-Setup Termux  (diagnose & fix everything)",
            command=self._send_key_via_adb)
        self._key_setup_btn.pack(fill="x")

    def _send_key_via_adb(self):
        self._key_setup_btn.configure(state="disabled", text="Setting up Termux...")
        threading.Thread(target=self._t_full_termux_setup, daemon=True).start()

    def _t_full_termux_setup(self):
        """Diagnose Termux, fix everything automatically, then connect."""
        import tempfile

        TMP      = "/data/local/tmp"
        cfg      = load_config()
        key_path = Path(cfg.get("SAVED_KEY_PATH",
                                str(Path.home() / ".ssh/tether_termux")))
        pub_path = Path(str(key_path) + ".pub")

        def log(m): self.after(0, lambda msg=m: self._log_msg(msg))
        def reset_btn(t="🔧  Auto-Setup Termux  (diagnose & fix everything)"):
            self.after(0, lambda: self._key_setup_btn.configure(
                state="normal", text=t))

        # ── 0. Verify ADB ────────────────────────────────────────────────────
        if run(["adb", "devices"]).stdout.count("device") < 2:
            log("✗ No ADB device — enable USB Debugging on phone first")
            reset_btn()
            return

        # ── 1. Generate SSH key if missing ───────────────────────────────────
        if not pub_path.exists():
            key_path.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["ssh-keygen", "-t", "ed25519", "-f", str(key_path),
                 "-N", "", "-C", "tether_proxy"],
                capture_output=True)
            log("✓ SSH key generated")

        pub_key = pub_path.read_text().strip()

        # ── 2. Make tmp writable so Termux can write output back ─────────────
        subprocess.run(["adb", "shell", "chmod", "777", TMP],
                       capture_output=True)

        # Push public key to tmp
        subprocess.run(["adb", "push", str(pub_path), f"{TMP}/tether_key.pub"],
                       capture_output=True)

        # ── 3. Push diagnostic script ────────────────────────────────────────
        diag_script = (
            "#!/data/data/com.termux/files/usr/bin/bash\n"
            f"OUT={TMP}/tether_diag.txt\n"
            "echo -n 'OPENSSH=' > $OUT\n"
            "which sshd > /dev/null 2>&1 && echo yes >> $OUT || echo no >> $OUT\n"
            "echo -n 'SSHD_RUNNING=' >> $OUT\n"
            "pgrep sshd > /dev/null 2>&1 && echo yes >> $OUT || echo no >> $OUT\n"
            "echo -n 'HAS_KEY=' >> $OUT\n"
            f"grep -qF '{pub_key[:20]}' ~/.ssh/authorized_keys 2>/dev/null "
            "&& echo yes >> $OUT || echo no >> $OUT\n"
            "echo 'DIAG_DONE=yes' >> $OUT\n"
        )
        self._push_script(diag_script, f"{TMP}/tether_diag.sh")

        # ── 4. Run diagnostic ────────────────────────────────────────────────
        log("── Diagnosing Termux... ──────────────────────")
        self._run_in_termux(f"{TMP}/tether_diag.sh")
        time.sleep(3)

        # ── 5. Read diagnostic output ────────────────────────────────────────
        diag_raw = subprocess.run(
            ["adb", "shell", "cat", f"{TMP}/tether_diag.txt"],
            capture_output=True, text=True).stdout

        diag = {}
        for line in diag_raw.splitlines():
            if "=" in line:
                k, _, v = line.partition("=")
                diag[k.strip()] = v.strip()

        has_openssh   = diag.get("OPENSSH",    "no") == "yes"
        sshd_running  = diag.get("SSHD_RUNNING","no") == "yes"
        has_key       = diag.get("HAS_KEY",    "no") == "yes"
        diag_success  = diag.get("DIAG_DONE",  "no") == "yes"

        if not diag_success:
            log("⚠ Diagnostics couldn't run — Termux may not be set up yet")
            log("  Running full fresh install...")
            has_openssh  = False
            sshd_running = False
            has_key      = False
        else:
            log(f"  openssh installed : {'✓' if has_openssh  else '✗'}")
            log(f"  sshd running      : {'✓' if sshd_running else '✗'}")
            log(f"  SSH key trusted   : {'✓' if has_key      else '✗'}")

        # ── 6. Build fix script based on what's missing ──────────────────────
        log("── Fixing what's needed... ───────────────────")

        fix_lines = ["#!/data/data/com.termux/files/usr/bin/bash\n",
                     f"OUT={TMP}/tether_fix.txt\n",
                     "echo 'FIXING' > $OUT\n"]

        if not has_openssh:
            log("  Installing openssh in Termux...")
            fix_lines += [
                "pkg install -y openssh >> $OUT 2>&1\n",
                "echo 'OPENSSH_INSTALLED' >> $OUT\n",
            ]

        # Always kill & restart sshd clean
        fix_lines += [
            "pkill sshd 2>/dev/null; sleep 1\n",
        ]

        if not has_key:
            fix_lines += [
                "mkdir -p ~/.ssh && chmod 700 ~/.ssh\n",
                f"cat {TMP}/tether_key.pub >> ~/.ssh/authorized_keys\n",
                # Deduplicate
                "sort -u ~/.ssh/authorized_keys > /tmp/ak && mv /tmp/ak ~/.ssh/authorized_keys\n",
                "chmod 600 ~/.ssh/authorized_keys\n",
                "echo 'KEY_ADDED' >> $OUT\n",
            ]

        fix_lines += [
            "sshd\n",
            "sleep 1\n",
            "pgrep sshd > /dev/null && echo 'SSHD_OK' >> $OUT || echo 'SSHD_FAIL' >> $OUT\n",
            "echo 'FIX_DONE' >> $OUT\n",
        ]

        self._push_script("".join(fix_lines), f"{TMP}/tether_fix.sh")

        # ── 7. Run fix script ────────────────────────────────────────────────
        self._run_in_termux(f"{TMP}/tether_fix.sh")

        # Wait longer if openssh needs installing
        wait_secs = 25 if not has_openssh else 5
        log(f"  Waiting {wait_secs}s for setup to complete...")
        time.sleep(wait_secs)

        # ── 8. Read fix output ───────────────────────────────────────────────
        fix_raw = subprocess.run(
            ["adb", "shell", "cat", f"{TMP}/tether_fix.txt"],
            capture_output=True, text=True).stdout

        if "SSHD_OK" in fix_raw:
            log("✓ sshd is running")
        if "KEY_ADDED" in fix_raw:
            log("✓ SSH key added to Termux")
        if "OPENSSH_INSTALLED" in fix_raw:
            log("✓ openssh installed")
        if "SSHD_FAIL" in fix_raw:
            log("✗ sshd failed to start — check Termux manually")
            reset_btn()
            return

        # ── 9. Auto-connect ──────────────────────────────────────────────────
        log("── All set! Connecting... ────────────────────")
        reset_btn("✓ Termux ready — reconnect anytime")
        self.after(500, self._on_connect)

    def _push_script(self, content, remote_path):
        """Write content to a temp file and push to phone."""
        import tempfile
        with tempfile.NamedTemporaryFile(mode="w", suffix=".sh", delete=False) as f:
            f.write(content)
            local = f.name
        subprocess.run(["adb", "push", local, remote_path], capture_output=True)
        subprocess.run(["adb", "shell", "chmod", "755", remote_path],
                       capture_output=True)
        Path(local).unlink(missing_ok=True)

    def _run_in_termux(self, script_path):
        """Execute a script inside Termux via RunCommandService (no UI needed)."""
        # Grant permission silently
        subprocess.run(["adb", "shell", "pm", "grant", "com.termux",
                        "com.termux.permission.RUN_COMMAND"],
                       capture_output=True)
        r = subprocess.run([
            "adb", "shell", "am", "startservice",
            "-n", "com.termux/com.termux.app.RunCommandService",
            "-a", "com.termux.RUN_COMMAND",
            "--es", "com.termux.RUN_COMMAND_PATH",
            "/data/data/com.termux/files/usr/bin/bash",
            "--esa", "com.termux.RUN_COMMAND_ARGUMENTS", script_path,
            "--ez", "com.termux.RUN_COMMAND_IN_BACKGROUND", "true",
        ], capture_output=True, text=True)

        if r.returncode != 0 or "Error" in r.stderr:
            # Fallback: open Termux and type the command
            subprocess.run(["adb", "shell", "am", "start", "-n",
                            "com.termux/.HomeActivity"], capture_output=True)
            time.sleep(2)
            escaped = f"bash%s{script_path}"
            subprocess.run(["adb", "shell", "input", "text", escaped],
                           capture_output=True)
            time.sleep(0.3)
            subprocess.run(["adb", "shell", "input", "keyevent", "66"],
                           capture_output=True)

    def _t_send_key_via_adb(self):
        import tempfile

        cfg      = load_config()
        key_path = Path(cfg.get("SAVED_KEY_PATH",
                                str(Path.home() / ".ssh/tether_termux")))
        pub_path = Path(str(key_path) + ".pub")

        if not pub_path.exists():
            self.after(0, lambda: self._log_msg(
                "✗ Public key not found — click Connect first to generate it"))
            return

        adb_check = run(["adb", "devices"])
        if adb_check.stdout.count("device") < 2:
            self.after(0, lambda: self._log_msg(
                "✗ ADB device not found — enable USB Debugging on phone"))
            return

        self.after(0, lambda: self._log_msg("Installing key via ADB..."))

        # Use /data/local/tmp — world-readable, no storage permissions needed
        TMP = "/data/local/tmp"

        # Step 1: Push public key to world-readable tmp dir
        r = subprocess.run(["adb", "push", str(pub_path), f"{TMP}/tether_key.pub"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            self.after(0, lambda: self._log_msg(f"✗ Push failed: {r.stderr.strip()[:80]}"))
            return
        self.after(0, lambda: self._log_msg("✓ Key pushed to phone"))

        # Step 2: Push installer script (reads from tmp, no sdcard permission needed)
        script = (
            "#!/data/data/com.termux/files/usr/bin/bash\n"
            f"mkdir -p ~/.ssh\n"
            f"chmod 700 ~/.ssh\n"
            f"cat {TMP}/tether_key.pub >> ~/.ssh/authorized_keys\n"
            f"chmod 600 ~/.ssh/authorized_keys\n"
            f"echo KEY_INSTALLED\n"
        )
        with tempfile.NamedTemporaryFile(mode="w", suffix=".sh", delete=False) as f:
            f.write(script)
            local_script = f.name

        subprocess.run(["adb", "push", local_script, f"{TMP}/tk.sh"],
                       capture_output=True)
        subprocess.run(["adb", "shell", "chmod", "755", f"{TMP}/tk.sh"],
                       capture_output=True)
        Path(local_script).unlink(missing_ok=True)
        self.after(0, lambda: self._log_msg("✓ Script ready"))

        # Step 3: Grant Termux permission to run commands via ADB (no user prompt)
        subprocess.run(["adb", "shell", "pm", "grant", "com.termux",
                        "com.termux.permission.RUN_COMMAND"],
                       capture_output=True)
        self.after(0, lambda: self._log_msg("✓ Termux run permission granted"))

        # Step 4: Execute script silently via Termux RunCommandService
        # No UI interaction needed — runs completely in background
        r2 = subprocess.run([
            "adb", "shell", "am", "startservice",
            "-n", "com.termux/com.termux.app.RunCommandService",
            "-a", "com.termux.RUN_COMMAND",
            "--es", "com.termux.RUN_COMMAND_PATH",
            "/data/data/com.termux/files/usr/bin/bash",
            "--esa", "com.termux.RUN_COMMAND_ARGUMENTS",
            f"{TMP}/tk.sh",
            "--ez", "com.termux.RUN_COMMAND_IN_BACKGROUND", "true",
        ], capture_output=True, text=True)

        if "Error" in r2.stderr or r2.returncode != 0:
            # RunCommandService failed — fall back to opening Termux and typing
            self.after(0, lambda: self._log_msg(
                "  Service unavailable, trying direct input..."))
            subprocess.run(["adb", "shell", "am", "start", "-n",
                            "com.termux/.HomeActivity"], capture_output=True)
            time.sleep(2.5)
            subprocess.run(["adb", "shell", "input", "text",
                            f"bash%s{TMP}/tk.sh"], capture_output=True)
            time.sleep(0.3)
            subprocess.run(["adb", "shell", "input", "keyevent", "66"],
                           capture_output=True)
            time.sleep(2)
        else:
            self.after(0, lambda: self._log_msg("✓ Script executed in Termux"))
            time.sleep(2)

        # Step 5: Auto-connect
        self.after(0, lambda: self._log_msg("Testing connection..."))
        self.after(0, self._on_connect)

    def _copy_endpoint(self):
        ep = f"socks5://127.0.0.1:{PROXY_PORT}"
        subprocess.run(["pbcopy"], input=ep.encode())
        self._log_msg(f"Copied: {ep}")
        self._ep_lbl.configure(text_color=DARK_GREEN)
        self.after(900, lambda: self._ep_lbl.configure(text_color="white"))

    def _on_connect(self):
        self._connect_btn.configure(state="disabled", text="Connecting...")
        threading.Thread(target=self._t_connect, daemon=True).start()

    def _t_connect(self):
        cfg      = load_config()
        user     = cfg.get("TERMUX_USER", "")
        key_path = Path(cfg.get("SAVED_KEY_PATH",
                                str(Path.home() / ".ssh/tether_termux")))

        kill_proxy()

        # Auto-generate SSH key if missing
        if not key_path.exists():
            key_path.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["ssh-keygen", "-t", "ed25519", "-f", str(key_path),
                 "-N", "", "-C", "tether_proxy"],
                capture_output=True
            )
            self.after(0, lambda: self._log_msg("✓ SSH key generated"))

        pub_path = Path(str(key_path) + ".pub")
        pub_key  = pub_path.read_text().strip() if pub_path.exists() else ""

        # Use adb forward so SSH goes over USB debug channel
        # This works without USB tethering and survives airplane mode rotation
        subprocess.run(["adb", "forward", f"tcp:{TERMUX_SSH_PORT}",
                        f"tcp:{TERMUX_SSH_PORT}"], capture_output=True)
        self.after(0, lambda: self._log_msg(
            f"Connecting via ADB forward → {user}@localhost:{TERMUX_SSH_PORT}..."))

        # Use Popen (no -f) so we can detect failures clearly
        cmd = [
            "ssh", "-D", str(PROXY_PORT), "-N",
            "-i", str(key_path),
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=4",
            "-o", "ConnectTimeout=12",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "BatchMode=yes",   # fail fast if key not accepted
            "-p", str(TERMUX_SSH_PORT),
            f"{user}@127.0.0.1",  # localhost because adb forward binds on 127.0.0.1
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
        time.sleep(3)

        if proc.poll() is None:
            # Still running = connected
            PID_FILE.write_text(str(proc.pid))
            self.after(0, lambda: self._log_msg(
                f"✓ Proxy running → socks5://127.0.0.1:{PROXY_PORT}"))
            # Full anti-sleep setup: Doze whitelist + stay-on + wake lock
            threading.Thread(target=self._t_keep_awake, daemon=True).start()
            self.after(0, lambda: self._log_msg("✓ Termux exempted from Doze — sshd stays alive"))
            self.after(0, self._full_refresh)
        else:
            err = (proc.stderr.read() or b"").decode().strip()
            if "Permission denied" in err or "publickey" in err or not err:
                # Key not yet in Termux authorized_keys — auto-copy command
                setup_cmd = ""
                if pub_key:
                    setup_cmd = (f"mkdir -p ~/.ssh && echo "
                                 f"'{pub_key}' >> ~/.ssh/authorized_keys")
                    subprocess.run(["pbcopy"], input=setup_cmd.encode())

                self.after(0, lambda: self._log_msg(
                    "✗ Termux not ready — click 🔧 Auto-Setup below"))
                self.after(0, lambda: self._show_copy_key_btn(setup_cmd))
            else:
                self.after(0, lambda: self._log_msg(f"✗ {err[:150]}"))
                self.after(0, lambda: self._log_msg(
                    "  → Make sure sshd is running in Termux"))

        self.after(0, lambda: self._connect_btn.configure(
            state="normal", text="Connect"))

    def _t_connect_silent(self):
        """Reconnect without updating button state — used internally by rotate."""
        cfg      = load_config()
        user     = cfg.get("TERMUX_USER", "")
        key_path = Path(cfg.get("SAVED_KEY_PATH",
                                str(Path.home() / ".ssh/tether_termux")))
        if not key_path.exists():
            return
        # Re-establish adb forward after airplane mode cycle
        subprocess.run(["adb", "forward", f"tcp:{TERMUX_SSH_PORT}",
                        f"tcp:{TERMUX_SSH_PORT}"], capture_output=True)
        cmd = [
            "ssh", "-D", str(PROXY_PORT), "-N",
            "-i", str(key_path),
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "ServerAliveInterval=15",
            "-o", "ConnectTimeout=12",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "BatchMode=yes",
            "-p", str(TERMUX_SSH_PORT),
            f"{user}@127.0.0.1",
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        time.sleep(3)
        if proc.poll() is None:
            PID_FILE.write_text(str(proc.pid))

    def _on_disconnect(self):
        kill_proxy()
        subprocess.run(["adb", "forward", "--remove-all"], capture_output=True)
        # Release wake lock, restore screen-off behaviour
        subprocess.run(
            ["adb", "shell", "settings", "put", "global",
             "stay_on_while_plugged_in", "0"],
            capture_output=True)
        subprocess.run(
            ["adb", "shell",
             "/data/data/com.termux/files/usr/bin/termux-wake-unlock"],
            capture_output=True)
        self._log_msg("Proxy stopped.")
        self._full_refresh()

    def _on_mirror(self):
        if self._scrcpy_proc and self._scrcpy_proc.poll() is None:
            self._log_msg("Mirror is already open.")
            return
        self._log_msg("Opening screen mirror...")
        try:
            self._scrcpy_proc = subprocess.Popen(
                ["scrcpy", "--stay-awake",
                 "--window-title", "Android Mirror",
                 "--shortcut-mod=lalt"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            self._log_msg("✓ Mirror window launched.")
        except FileNotFoundError:
            self._log_msg("✗ scrcpy not found — run tether_app.command (installs it)")

    def _on_rotate(self):
        self._start_rotate("manual")

    def _t_rotate(self, source="manual"):
        if source == "auto":
            self.after(0, lambda: self._log_msg(
                "Auto-rotate: path probe bad — rotating IP…"))
        else:
            self.after(0, lambda: self._log_msg("Starting IP rotation…"))
        kill_proxy()

        has_adb = False
        try:
            out = run(["adb", "devices"]).stdout
            has_adb = out.count("device") > 1
        except Exception:
            pass

        if has_adb:
            # Use airplane mode — ADB forward (USB debug) stays up during airplane
            # mode because it's a wired USB channel, not a radio.
            # cmd connectivity is the correct Android 10+ rootless command.
            self.after(0, lambda: self._log_msg("  Airplane mode ON"))
            run(["adb", "shell", "cmd", "connectivity", "airplane-mode", "enable"])
            time.sleep(4)
            self.after(0, lambda: self._log_msg("  Airplane mode OFF — waiting for AT&T..."))
            run(["adb", "shell", "cmd", "connectivity", "airplane-mode", "disable"])
            # Wait for mobile data to reconnect and get a new IP from AT&T
            time.sleep(8)

            # Verify ADB is still responsive (it should be — it's USB, not radio)
            chk = run(["adb", "shell", "echo", "ok"])
            if "ok" not in chk.stdout:
                self.after(0, lambda: self._log_msg("  ADB reconnecting..."))
                time.sleep(4)
        else:
            self.after(0, lambda: self._log_msg(
                "  ADB not available — toggle airplane mode manually on phone"))
            time.sleep(6)

        self.after(0, lambda: self._log_msg("  Restarting proxy..."))
        self._t_connect_silent()

        # Wait for SSH tunnel to fully establish then retry until we get a
        # mobile IP (not home WiFi fallback)
        self.after(0, lambda: self._log_msg("  Waiting for tunnel to stabilise..."))
        new_ip = "—"
        for attempt in range(8):
            time.sleep(4)
            candidate = get_ip(via_proxy=True)
            if candidate and candidate != "—" and is_proxy_running():
                new_ip = candidate
                break

        carrier = get_carrier(new_ip) if new_ip != "—" else ""
        self.after(0, lambda: self._ip_lbl.configure(text=new_ip, text_color="white"))
        self.after(0, lambda: self._carrier_lbl.configure(text=carrier))
        self.after(0, lambda: self._log_msg(f"✓ New IP: {new_ip}  {carrier}"))

        self._probe_fail_streak = 0
        self._rotating = False
        self.after(0, lambda: self._rotate_btn.configure(
            state="normal", text="↺  Rotate IP"))

    def _on_wake(self):
        self._wake_btn.configure(state="disabled", text="Waking...")
        threading.Thread(target=self._t_wake, daemon=True).start()

    def _t_wake(self):
        self.after(0, lambda: self._log_msg("Waking phone..."))
        try:
            # keyevent 224 = WAKEUP (turn on without toggling — safe to call any time)
            subprocess.run(["adb", "shell", "input", "keyevent", "224"],
                           capture_output=True, timeout=5)
            time.sleep(1)
            result = subprocess.run(["adb", "shell", "dumpsys", "power"],
                                    capture_output=True, timeout=5)
            output = result.stdout.decode()
            awake = "mWakefulness=Awake" in output or "Display Power: state=ON" in output
            self.after(0, lambda: self._log_msg(
                "✓ Phone screen is on" if awake else "✓ Wake sent"))

            # Re-apply full anti-sleep stack in case Doze reset it
            self._t_keep_awake()
        except Exception as e:
            self.after(0, lambda: self._log_msg(f"✗ Wake failed: {e}"))
        finally:
            self.after(0, lambda: self._wake_btn.configure(
                state="normal", text="⚡  Wake Phone"))

    def _on_fix_hotspot_ttl(self):
        self._ttl_fix_btn.configure(state="disabled", text="Applying...")
        threading.Thread(target=self._t_fix_hotspot_ttl, daemon=True).start()

    def _t_fix_hotspot_ttl(self):
        """Set TTL=65 on Android via ADB iptables so hotspot clients (iPhone etc.)
        appear to AT&T as the phone itself, not tethered devices."""
        self.after(0, lambda: self._log_msg("Fixing Android hotspot TTL..."))

        # Check ADB is connected first
        try:
            out = run(["adb", "devices"]).stdout
            if out.count("device") <= 1:
                self.after(0, lambda: self._log_msg(
                    "✗ No phone connected via ADB — plug in USB first"))
                self.after(0, lambda: self._ttl_fix_btn.configure(
                    state="normal",
                    text="📶  Fix Hotspot TTL  (iPhone / other devices on hotspot)"))
                return
        except Exception:
            self.after(0, lambda: self._log_msg("✗ ADB not found"))
            self.after(0, lambda: self._ttl_fix_btn.configure(
                state="normal",
                text="📶  Fix Hotspot TTL  (iPhone / other devices on hotspot)"))
            return

        # Try iptables approach (works on Android with permissive SELinux / some ROMs)
        ipv4_cmd = ["adb", "shell",
                    "iptables -t mangle -I POSTROUTING -j TTL --ttl-set 65"]
        ipv6_cmd = ["adb", "shell",
                    "ip6tables -t mangle -I POSTROUTING -j HL --hl-set 65"]

        r4 = subprocess.run(ipv4_cmd, capture_output=True, text=True, timeout=8)
        r6 = subprocess.run(ipv6_cmd, capture_output=True, text=True, timeout=8)

        ipv4_ok = r4.returncode == 0 and "Permission denied" not in r4.stderr
        ipv6_ok = r6.returncode == 0 and "Permission denied" not in r6.stderr

        if ipv4_ok and ipv6_ok:
            self.after(0, lambda: self._log_msg("✓ TTL=65 set on Android via iptables"))
            self.after(0, lambda: self._log_msg(
                "  iPhone/other devices on hotspot now look like phone traffic to AT&T"))
            self.after(0, lambda: self._log_msg(
                "  Note: resets on phone reboot — press this button again if throttled"))
            self.after(0, lambda: self._ttl_fix_btn.configure(
                fg_color="#1a6e35", hover_color="#145528",
                text="✓ Hotspot TTL Fixed"))
        else:
            # iptables blocked (no root) — guide user to TTL Master app
            err = (r4.stderr or r6.stderr or "").strip()
            self.after(0, lambda: self._log_msg(
                "  iptables blocked (phone needs root for that approach)"))
            self.after(0, lambda: self._log_msg(
                "  ── Manual fix — install TTL Master on the Android phone: ──"))
            self.after(0, lambda: self._log_msg(
                "  1. Play Store → search 'TTL Master' by OshimaHaruto"))
            self.after(0, lambda: self._log_msg(
                "  2. Open app → set TTL value to 65 → tap Apply"))
            self.after(0, lambda: self._log_msg(
                "  3. Enable Android hotspot → connect iPhone"))
            self.after(0, lambda: self._log_msg(
                "  TTL Master uses Android's VPN layer — no root needed"))
            self.after(0, lambda: self._ttl_fix_btn.configure(
                fg_color="#5a4a00", hover_color="#3d3200",
                text="⚠  TTL Master required — see log for steps"))

        self.after(0, lambda: self._ttl_fix_btn.configure(state="normal"))

# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = TetherApp()
    app.mainloop()
