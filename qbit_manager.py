#!/usr/bin/env python3
"""
qBittorrent Batch Manager
==========================

A small Tkinter desktop app that talks to qBittorrent's Web API to:
  1. Log in to your qBittorrent Web UI (username/password OR a saved,
     named API key sent as a custom header -- e.g. for setups behind a
     reverse proxy that authenticates with an API key)
  2. List torrents and filter them by COMPLETION date range, in
     whichever date format you prefer (with MMDDYY shorthand entry
     auto-expanded to a full date)
  3. Start (resume) or Stop (pause) the filtered/selected torrents
  4. Move the selected torrents' files, grouped by their CURRENT save
     location, into new destination folders -- restricted to the same
     drive/filesystem as the original location by default.

Requirements
------------
    pip install requests

qBittorrent setup
------------------
    Tools -> Options -> Web UI -> enable "Web User Interface (Remote control)"
    Note the IP/port and your username/password.

    Note: qBittorrent itself authenticates with username/password only --
    it has no native "API key" concept. The API Key option in this app
    sends a custom HTTP header (name + value you choose) with every
    request, which is useful if your Web UI sits behind a reverse proxy
    (Nginx, Authelia, Cloudflare Access, etc.) that expects an API key
    for access. If your qBittorrent is not behind such a proxy, use the
    Username & Password mode instead.

    Saved API keys are stored in PLAINTEXT at
    ~/.qbit_manager_apikeys.json on this computer, so you don't have to
    retype them. On Linux/macOS that file's permissions are restricted
    to your user account; anyone with access to your Windows user
    profile could still read it there, so don't use this on a shared
    machine with keys you can't afford to expose.

Run
---
    python qbit_manager.py
"""

import os
import re
import sys
import json
import stat
import threading
from datetime import datetime, date

import tkinter as tk
from tkinter import ttk, messagebox, filedialog

try:
    import requests
except ImportError:
    print("This app requires the 'requests' package.\nInstall it with:\n\n    pip install requests\n")
    sys.exit(1)


CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".qbit_manager_config.json")
API_KEYS_PATH = os.path.join(os.path.expanduser("~"), ".qbit_manager_apikeys.json")

# Preset strftime patterns offered in the date-format dropdown.
# The combobox is editable, so any custom strftime pattern also works.
DATE_FORMAT_PRESETS = [
    "%m/%d/%Y",      # 01/31/2024
    "%Y-%m-%d",      # 2024-01-31
    "%d/%m/%Y",      # 31/01/2024
    "%d-%m-%Y",      # 31-01-2024
    "%Y/%m/%d",      # 2024/01/31
    "%B %d, %Y",     # January 31, 2024
    "%d %B %Y",      # 31 January 2024
    "%b %d, %Y",     # Jan 31, 2024
]


# ----------------------------------------------------------------------
# qBittorrent Web API client
# ----------------------------------------------------------------------
class QbtClient:
    def __init__(self, base_url, username=None, password=None,
                 api_key_header=None, api_key_value=None):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        # qBittorrent checks Referer/Origin against the host for CSRF protection.
        self.session.headers.update({
            "Referer": self.base_url,
            "Origin": self.base_url,
        })
        self.username = username
        self.password = password
        self.api_key_header = (api_key_header or "").strip()
        self.api_key_value = (api_key_value or "").strip()

        if self.api_key_header and self.api_key_value:
            self.session.headers.update({self.api_key_header: self.api_key_value})

    def connect(self):
        """Authenticate (if using username/password) and verify access
        by making a real API call, regardless of auth mode."""
        if self.username:
            r = self.session.post(
                f"{self.base_url}/api/v2/auth/login",
                data={"username": self.username, "password": self.password or ""},
                timeout=10,
            )
            r.raise_for_status()
            if r.text.strip() != "Ok.":
                raise RuntimeError("Login rejected by qBittorrent (check username/password).")

        # Verify access works either way (covers pure API-key/proxy setups too).
        r = self.session.get(f"{self.base_url}/api/v2/app/version", timeout=10)
        if r.status_code == 403:
            raise RuntimeError(
                "Connected, but got 403 Forbidden. Check your credentials/API key, "
                "and that this header name matches what your server expects."
            )
        r.raise_for_status()

    def get_torrents(self):
        r = self.session.get(f"{self.base_url}/api/v2/torrents/info", timeout=15)
        r.raise_for_status()
        return r.json()

    def pause(self, hashes):
        self._post_hashes("pause", hashes)

    def resume(self, hashes):
        self._post_hashes("resume", hashes)

    def set_location(self, hashes, location):
        r = self.session.post(
            f"{self.base_url}/api/v2/torrents/setLocation",
            data={"hashes": "|".join(hashes), "location": location},
            timeout=30,
        )
        r.raise_for_status()

    def _post_hashes(self, action, hashes):
        r = self.session.post(
            f"{self.base_url}/api/v2/torrents/{action}",
            data={"hashes": "|".join(hashes)},
            timeout=15,
        )
        r.raise_for_status()


# ----------------------------------------------------------------------
# Saved API key storage (name -> {"header": ..., "value": ...})
# ----------------------------------------------------------------------
def load_api_keys():
    if not os.path.exists(API_KEYS_PATH):
        return {}
    try:
        with open(API_KEYS_PATH, "r") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def save_api_keys(keys):
    try:
        with open(API_KEYS_PATH, "w") as fh:
            json.dump(keys, fh, indent=2)
        if os.name != "nt":
            os.chmod(API_KEYS_PATH, stat.S_IRUSR | stat.S_IWUSR)  # user read/write only
    except OSError:
        pass


# ----------------------------------------------------------------------
# Filesystem helpers (same-drive / same-filesystem validation)
# ----------------------------------------------------------------------
def nearest_existing_ancestor(path):
    """Walk up the path until we find a directory that actually exists
    (the target folder may not exist yet)."""
    p = os.path.abspath(path)
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def same_drive_or_filesystem(path_a, path_b):
    """Returns True if path_a and path_b live on the same drive
    (Windows) or the same filesystem/mount (POSIX)."""
    try:
        if os.name == "nt":
            drive_a = os.path.splitdrive(os.path.abspath(path_a))[0].lower()
            drive_b = os.path.splitdrive(os.path.abspath(path_b))[0].lower()
            if drive_a and drive_b:
                return drive_a == drive_b
        anc_a = nearest_existing_ancestor(path_a)
        anc_b = nearest_existing_ancestor(path_b)
        return os.stat(anc_a).st_dev == os.stat(anc_b).st_dev
    except OSError:
        return False


# ----------------------------------------------------------------------
# Date helpers
# ----------------------------------------------------------------------
_MMDDYY_RE = re.compile(r"^\d{6}$")


def expand_shorthand_date(raw_text):
    """If raw_text is 6 digits typed as MMDDYY, return the corresponding
    date object (2-digit year windowed: 00-68 -> 2000-2068,
    69-99 -> 1969-1999, matching the common POSIX convention).
    Returns None if raw_text isn't a valid 6-digit shorthand date."""
    raw_text = raw_text.strip()
    if not _MMDDYY_RE.match(raw_text):
        return None
    mm, dd, yy = int(raw_text[0:2]), int(raw_text[2:4]), int(raw_text[4:6])
    year = 2000 + yy if yy <= 68 else 1900 + yy
    try:
        return date(year, mm, dd)
    except ValueError:
        return None


def parse_date(text, fmt):
    text = text.strip()
    if not text:
        return None
    return datetime.strptime(text, fmt).date()


def format_date(d, fmt):
    return d.strftime(fmt)


def resolve_date_input(raw_text, fmt):
    """Accepts either MMDDYY shorthand or the currently selected format."""
    raw_text = raw_text.strip()
    if not raw_text:
        return None
    shorthand = expand_shorthand_date(raw_text)
    if shorthand is not None:
        return shorthand
    return parse_date(raw_text, fmt)


# ----------------------------------------------------------------------
# Main application
# ----------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("qBittorrent Batch Manager")
        self.geometry("1040x700")

        self.client = None
        self.torrents = []          # raw torrent dicts from the API
        self.row_to_hash = {}       # treeview item id -> torrent hash
        self.saved_keys = load_api_keys()   # name -> {"header":..., "value":...}

        self.auth_mode_var = tk.StringVar(value="userpass")  # "userpass" or "apikey"
        self.date_format_var = tk.StringVar(value="%m/%d/%Y")

        self._build_connection_frame()
        self._build_filter_frame()
        self._build_torrent_table()
        self._build_action_frame()
        self._build_status_bar()

        self._load_saved_connection()
        self._refresh_saved_keys_combo()
        self._update_auth_mode_visibility()
        self._update_date_example()

    # ---------------- UI construction ----------------
    def _build_connection_frame(self):
        f = ttk.LabelFrame(self, text="1. Connect to qBittorrent Web UI")
        f.pack(fill="x", padx=8, pady=6)

        ttk.Label(f, text="Host (e.g. http://127.0.0.1:8080)").grid(row=0, column=0, sticky="w", padx=4, pady=4)
        self.host_var = tk.StringVar(value="http://127.0.0.1:8080")
        ttk.Entry(f, textvariable=self.host_var, width=32).grid(row=0, column=1, padx=4, pady=4, columnspan=3, sticky="w")

        # Auth mode selector
        mode_frame = ttk.Frame(f)
        mode_frame.grid(row=1, column=0, columnspan=5, sticky="w", padx=4, pady=(6, 2))
        ttk.Label(mode_frame, text="Authentication:").pack(side="left", padx=(0, 8))
        ttk.Radiobutton(mode_frame, text="Username & Password", variable=self.auth_mode_var,
                         value="userpass", command=self._update_auth_mode_visibility).pack(side="left")
        ttk.Radiobutton(mode_frame, text="API Key (custom header)", variable=self.auth_mode_var,
                         value="apikey", command=self._update_auth_mode_visibility).pack(side="left", padx=(12, 0))

        # Username/password fields
        self.userpass_frame = ttk.Frame(f)
        self.userpass_frame.grid(row=2, column=0, columnspan=5, sticky="w", padx=4, pady=2)
        ttk.Label(self.userpass_frame, text="Username").grid(row=0, column=0, sticky="w", padx=(0, 4))
        self.user_var = tk.StringVar(value="admin")
        ttk.Entry(self.userpass_frame, textvariable=self.user_var, width=16).grid(row=0, column=1, padx=4)
        ttk.Label(self.userpass_frame, text="Password").grid(row=0, column=2, sticky="w", padx=(12, 4))
        self.pass_var = tk.StringVar()
        ttk.Entry(self.userpass_frame, textvariable=self.pass_var, width=16, show="*").grid(row=0, column=3, padx=4)

        # API key fields (with saved-key management)
        self.apikey_frame = ttk.Frame(f)
        self.apikey_frame.grid(row=2, column=0, columnspan=5, sticky="w", padx=4, pady=2)

        ttk.Label(self.apikey_frame, text="Saved key").grid(row=0, column=0, sticky="w", padx=(0, 4))
        self.saved_key_name_var = tk.StringVar()
        self.saved_key_combo = ttk.Combobox(self.apikey_frame, textvariable=self.saved_key_name_var,
                                             values=[], width=18)
        self.saved_key_combo.grid(row=0, column=1, padx=4)
        self.saved_key_combo.bind("<<ComboboxSelected>>", self.on_saved_key_selected)

        ttk.Button(self.apikey_frame, text="New", width=6, command=self.on_new_key).grid(row=0, column=2, padx=2)
        ttk.Button(self.apikey_frame, text="Save", width=6, command=self.on_save_key).grid(row=0, column=3, padx=2)
        ttk.Button(self.apikey_frame, text="Delete", width=6, command=self.on_delete_key).grid(row=0, column=4, padx=2)

        ttk.Label(self.apikey_frame, text="Header name").grid(row=1, column=0, sticky="w", padx=(0, 4), pady=(4, 0))
        self.api_key_header_var = tk.StringVar(value="X-Api-Key")
        ttk.Entry(self.apikey_frame, textvariable=self.api_key_header_var, width=16).grid(row=1, column=1, padx=4, pady=(4, 0))
        ttk.Label(self.apikey_frame, text="API key").grid(row=1, column=2, sticky="w", padx=(12, 4), pady=(4, 0))
        self.api_key_value_var = tk.StringVar()
        ttk.Entry(self.apikey_frame, textvariable=self.api_key_value_var, width=24, show="*").grid(row=1, column=3, columnspan=2, padx=4, pady=(4, 0), sticky="w")

        ttk.Label(
            self.apikey_frame,
            text="Saved keys are stored in plaintext at ~/.qbit_manager_apikeys.json on this computer.",
            foreground="#777",
        ).grid(row=2, column=0, columnspan=5, sticky="w", pady=(4, 0))

        ttk.Button(f, text="Connect", command=self.on_connect).grid(row=3, column=0, padx=4, pady=8, sticky="w")
        self.conn_status_var = tk.StringVar(value="Not connected")
        ttk.Label(f, textvariable=self.conn_status_var, foreground="#a00").grid(row=3, column=1, padx=8, sticky="w")

    def _update_auth_mode_visibility(self):
        if self.auth_mode_var.get() == "userpass":
            self.apikey_frame.grid_remove()
            self.userpass_frame.grid()
        else:
            self.userpass_frame.grid_remove()
            self.apikey_frame.grid()

    def _build_filter_frame(self):
        f = ttk.LabelFrame(self, text="2. Filter by completion date")
        f.pack(fill="x", padx=8, pady=6)

        ttk.Label(f, text="Date format").grid(row=0, column=0, sticky="w", padx=4, pady=4)
        fmt_combo = ttk.Combobox(f, textvariable=self.date_format_var, values=DATE_FORMAT_PRESETS, width=14)
        fmt_combo.grid(row=0, column=1, padx=4)
        fmt_combo.bind("<<ComboboxSelected>>", lambda e: self._update_date_example())
        fmt_combo.bind("<KeyRelease>", lambda e: self._update_date_example())

        self.date_example_var = tk.StringVar()
        ttk.Label(f, textvariable=self.date_example_var, foreground="#555").grid(row=0, column=2, padx=4, sticky="w")

        ttk.Label(f, text="From").grid(row=1, column=0, sticky="w", padx=4, pady=4)
        self.date_from_var = tk.StringVar()
        self.date_from_entry = ttk.Entry(f, textvariable=self.date_from_var, width=14)
        self.date_from_entry.grid(row=1, column=1, padx=4)
        self.date_from_entry.bind("<FocusOut>", lambda e: self._auto_format_date_var(self.date_from_var))
        self.date_from_entry.bind("<Return>", lambda e: self._auto_format_date_var(self.date_from_var))

        ttk.Label(f, text="To").grid(row=1, column=2, sticky="w", padx=4)
        self.date_to_var = tk.StringVar()
        self.date_to_entry = ttk.Entry(f, textvariable=self.date_to_var, width=14)
        self.date_to_entry.grid(row=1, column=3, padx=4)
        self.date_to_entry.bind("<FocusOut>", lambda e: self._auto_format_date_var(self.date_to_var))
        self.date_to_entry.bind("<Return>", lambda e: self._auto_format_date_var(self.date_to_var))

        ttk.Label(f, text="(tip: type 6 digits as MMDDYY and tab away to auto-format)",
                  foreground="#777").grid(row=2, column=0, columnspan=4, sticky="w", padx=4)

        ttk.Button(f, text="Load / Refresh Torrents", command=self.on_load_torrents).grid(row=1, column=4, padx=12)
        ttk.Button(f, text="Select All Shown", command=self.on_select_all).grid(row=1, column=5, padx=4)
        ttk.Button(f, text="Select None", command=self.on_select_none).grid(row=1, column=6, padx=4)

    def _update_date_example(self):
        fmt = self.date_format_var.get().strip() or "%m/%d/%Y"
        try:
            example = format_date(date.today(), fmt)
            self.date_example_var.set(f"Example: {example}")
        except (ValueError, TypeError):
            self.date_example_var.set("Example: (invalid format)")

    def _auto_format_date_var(self, var):
        raw = var.get().strip()
        d = expand_shorthand_date(raw)
        if d is None:
            return  # not 6-digit shorthand; leave whatever the user typed
        fmt = self.date_format_var.get().strip() or "%m/%d/%Y"
        try:
            var.set(format_date(d, fmt))
        except (ValueError, TypeError):
            pass

    def _build_torrent_table(self):
        columns = ("name", "state", "completed", "size", "location")
        self.tree = ttk.Treeview(self, columns=columns, show="headings", selectmode="extended", height=16)
        headings = {
            "name": ("Name", 340),
            "state": ("State", 90),
            "completed": ("Completed On", 130),
            "size": ("Size", 90),
            "location": ("Current Save Path", 300),
        }
        for col, (label, width) in headings.items():
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=8, pady=6)

        vsb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        vsb.place(relx=1.0, rely=0.0, relheight=1.0)  # simple overlay; fine for this small app

    def _build_action_frame(self):
        f = ttk.LabelFrame(self, text="3. Act on the selected torrents")
        f.pack(fill="x", padx=8, pady=6)

        ttk.Button(f, text="Start Selected", command=lambda: self.on_start_stop(resume=True)).pack(side="left", padx=6, pady=6)
        ttk.Button(f, text="Stop Selected", command=lambda: self.on_start_stop(resume=False)).pack(side="left", padx=6, pady=6)
        ttk.Button(f, text="Move Selected Files...", command=self.on_open_move_dialog).pack(side="left", padx=16, pady=6)

    def _build_status_bar(self):
        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(self, textvariable=self.status_var, relief="sunken", anchor="w").pack(fill="x", side="bottom")

    # ---------------- saved API key management ----------------
    def _refresh_saved_keys_combo(self):
        names = sorted(self.saved_keys.keys(), key=str.lower)
        self.saved_key_combo["values"] = names

    def on_saved_key_selected(self, event=None):
        name = self.saved_key_name_var.get()
        entry = self.saved_keys.get(name)
        if entry:
            self.api_key_header_var.set(entry.get("header", "X-Api-Key"))
            self.api_key_value_var.set(entry.get("value", ""))

    def on_new_key(self):
        self.saved_key_name_var.set("")
        self.api_key_header_var.set("X-Api-Key")
        self.api_key_value_var.set("")

    def on_save_key(self):
        name = self.saved_key_name_var.get().strip()
        header = self.api_key_header_var.get().strip()
        value = self.api_key_value_var.get().strip()
        if not name:
            messagebox.showerror("Missing name", "Give this API key a name before saving.")
            return
        if not header or not value:
            messagebox.showerror("Missing fields", "Enter both a header name and an API key value before saving.")
            return
        self.saved_keys[name] = {"header": header, "value": value}
        save_api_keys(self.saved_keys)
        self._refresh_saved_keys_combo()
        self.set_status(f"Saved API key '{name}'.")

    def on_delete_key(self):
        name = self.saved_key_name_var.get().strip()
        if not name or name not in self.saved_keys:
            messagebox.showinfo("Nothing to delete", "Select a saved key from the dropdown first.")
            return
        if not messagebox.askyesno("Delete saved key", f"Delete the saved API key '{name}'?"):
            return
        del self.saved_keys[name]
        save_api_keys(self.saved_keys)
        self._refresh_saved_keys_combo()
        self.on_new_key()
        self.set_status(f"Deleted API key '{name}'.")

    # ---------------- persistence for convenience (non-secret settings) ----------------
    def _load_saved_connection(self):
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r") as fh:
                    cfg = json.load(fh)
                self.host_var.set(cfg.get("host", self.host_var.get()))
                self.user_var.set(cfg.get("username", self.user_var.get()))
                self.auth_mode_var.set(cfg.get("auth_mode", self.auth_mode_var.get()))
                self.date_format_var.set(cfg.get("date_format", self.date_format_var.get()))
                last_key_name = cfg.get("last_api_key_name", "")
                if last_key_name and last_key_name in self.saved_keys:
                    self.saved_key_name_var.set(last_key_name)
                    self.on_saved_key_selected()
            except (json.JSONDecodeError, OSError):
                pass

    def _save_connection(self):
        # Note: password and API key VALUE are intentionally not stored here.
        # Saved API keys (name/header/value) live separately in API_KEYS_PATH.
        try:
            with open(CONFIG_PATH, "w") as fh:
                json.dump({
                    "host": self.host_var.get(),
                    "username": self.user_var.get(),
                    "auth_mode": self.auth_mode_var.get(),
                    "date_format": self.date_format_var.get(),
                    "last_api_key_name": self.saved_key_name_var.get() if self.auth_mode_var.get() == "apikey" else "",
                }, fh)
        except OSError:
            pass

    # ---------------- event handlers ----------------
    def on_connect(self):
        host = self.host_var.get().strip()
        if not host:
            messagebox.showerror("Missing host", "Please enter the qBittorrent Web UI address.")
            return

        mode = self.auth_mode_var.get()
        username = password = None
        api_key_header = api_key_value = None

        if mode == "userpass":
            username = self.user_var.get().strip()
            password = self.pass_var.get()
        else:
            api_key_header = self.api_key_header_var.get().strip()
            api_key_value = self.api_key_value_var.get().strip()
            if not api_key_header or not api_key_value:
                messagebox.showerror("Missing API key", "Enter or select an API key (header name + value).")
                return

        def work():
            try:
                client = QbtClient(host, username, password, api_key_header, api_key_value)
                client.connect()
                self.client = client
                self.conn_status_var.set("Connected")
                self._save_connection()
                self.set_status(f"Connected to {host}.")
            except Exception as e:
                self.conn_status_var.set("Not connected")
                messagebox.showerror("Connection failed", str(e))

        threading.Thread(target=work, daemon=True).start()

    def on_load_torrents(self):
        if not self.client:
            messagebox.showwarning("Not connected", "Connect to qBittorrent first.")
            return

        fmt = self.date_format_var.get().strip() or "%m/%d/%Y"
        try:
            d_from = resolve_date_input(self.date_from_var.get(), fmt)
            d_to = resolve_date_input(self.date_to_var.get(), fmt)
        except ValueError:
            example = format_date(date.today(), fmt) if self._format_is_valid(fmt) else fmt
            messagebox.showerror(
                "Bad date",
                f"Dates must match the selected format (e.g. {example}) or be typed as 6-digit MMDDYY."
            )
            return

        def work():
            try:
                torrents = self.client.get_torrents()
            except Exception as e:
                messagebox.showerror("Failed to load torrents", str(e))
                return
            self.torrents = torrents
            self._populate_table(d_from, d_to, fmt)

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _format_is_valid(fmt):
        try:
            format_date(date.today(), fmt)
            return True
        except (ValueError, TypeError):
            return False

    def _populate_table(self, d_from, d_to, fmt):
        self.tree.delete(*self.tree.get_children())
        self.row_to_hash.clear()
        shown = 0
        for t in self.torrents:
            completion_on = t.get("completion_on", -1)
            if completion_on is None or completion_on < 0:
                continue  # not completed yet -> excluded, since we filter by completion date
            completed_date = datetime.fromtimestamp(completion_on).date()
            if d_from and completed_date < d_from:
                continue
            if d_to and completed_date > d_to:
                continue

            size_gb = t.get("size", 0) / (1024 ** 3)
            row_id = self.tree.insert("", "end", values=(
                t.get("name", ""),
                t.get("state", ""),
                format_date(completed_date, fmt),
                f"{size_gb:.2f} GB",
                t.get("save_path", ""),
            ))
            self.row_to_hash[row_id] = t.get("hash")
            shown += 1

        self.set_status(f"Loaded {len(self.torrents)} torrents from qBittorrent; {shown} match the date filter.")

    def on_select_all(self):
        self.tree.selection_set(self.tree.get_children())

    def on_select_none(self):
        self.tree.selection_remove(self.tree.get_children())

    def get_selected_hashes(self):
        return [self.row_to_hash[i] for i in self.tree.selection() if i in self.row_to_hash]

    def on_start_stop(self, resume):
        hashes = self.get_selected_hashes()
        if not hashes:
            messagebox.showinfo("Nothing selected", "Select one or more torrents first.")
            return
        if not self.client:
            messagebox.showwarning("Not connected", "Connect to qBittorrent first.")
            return

        def work():
            try:
                if resume:
                    self.client.resume(hashes)
                    self.set_status(f"Started {len(hashes)} torrent(s).")
                else:
                    self.client.pause(hashes)
                    self.set_status(f"Stopped {len(hashes)} torrent(s).")
            except Exception as e:
                messagebox.showerror("Action failed", str(e))

        threading.Thread(target=work, daemon=True).start()

    def on_open_move_dialog(self):
        hashes = self.get_selected_hashes()
        if not hashes:
            messagebox.showinfo("Nothing selected", "Select one or more torrents first.")
            return
        if not self.client:
            messagebox.showwarning("Not connected", "Connect to qBittorrent first.")
            return

        # Group selected torrents by their CURRENT save_path.
        hash_set = set(hashes)
        groups = {}  # save_path -> list of hashes
        for t in self.torrents:
            if t.get("hash") in hash_set:
                groups.setdefault(t.get("save_path", ""), []).append(t.get("hash"))

        MoveDialog(self, self.client, groups)

    def set_status(self, text):
        self.status_var.set(text)


# ----------------------------------------------------------------------
# Move dialog: one destination field per distinct *current* location
# ----------------------------------------------------------------------
class MoveDialog(tk.Toplevel):
    def __init__(self, parent, client, groups):
        super().__init__(parent)
        self.title("Move Selected Files")
        self.geometry("760x420")
        self.client = client
        self.groups = groups          # original_path -> [hashes]
        self.dest_vars = {}            # original_path -> StringVar
        self.allow_cross_vars = {}     # original_path -> BooleanVar

        ttk.Label(
            self,
            text="Each row below is a distinct CURRENT save location among your selected torrents.\n"
                 "Enter the new destination for that group. By default, destinations must be on the\n"
                 "same drive/filesystem as the original (fast move). Check 'allow cross-drive' to permit\n"
                 "a slower copy+delete instead.",
            justify="left",
        ).pack(anchor="w", padx=10, pady=8)

        container = ttk.Frame(self)
        container.pack(fill="both", expand=True, padx=10)

        for i, (orig_path, hashes) in enumerate(groups.items()):
            row = ttk.Frame(container)
            row.pack(fill="x", pady=4)

            ttk.Label(row, text=f"{orig_path}  ({len(hashes)} torrent(s))", width=45, anchor="w").pack(side="left")

            dest_var = tk.StringVar()
            self.dest_vars[orig_path] = dest_var
            ttk.Entry(row, textvariable=dest_var, width=40).pack(side="left", padx=4)

            ttk.Button(row, text="Browse...", command=lambda v=dest_var: self._browse(v)).pack(side="left", padx=4)

            allow_var = tk.BooleanVar(value=False)
            self.allow_cross_vars[orig_path] = allow_var
            ttk.Checkbutton(row, text="allow cross-drive", variable=allow_var).pack(side="left", padx=6)

        btns = ttk.Frame(self)
        btns.pack(fill="x", pady=10)
        ttk.Button(btns, text="Move", command=self.on_move).pack(side="right", padx=10)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")

    def _browse(self, var):
        chosen = filedialog.askdirectory()
        if chosen:
            var.set(chosen)

    def on_move(self):
        errors = []
        planned = []  # (orig_path, hashes, dest)

        for orig_path, hashes in self.groups.items():
            dest = self.dest_vars[orig_path].get().strip()
            if not dest:
                errors.append(f"No destination set for: {orig_path}")
                continue
            allow_cross = self.allow_cross_vars[orig_path].get()
            if not allow_cross and not same_drive_or_filesystem(orig_path, dest):
                errors.append(
                    f"'{dest}' is on a different drive/filesystem than '{orig_path}'.\n"
                    f"Check 'allow cross-drive' for this row if you really want a slower copy."
                )
                continue
            planned.append((orig_path, hashes, dest))

        if errors:
            messagebox.showerror("Cannot move", "\n\n".join(errors))
            return
        if not planned:
            return

        def work():
            done, failed = 0, []
            for orig_path, hashes, dest in planned:
                try:
                    self.client.set_location(hashes, dest)
                    done += 1
                except Exception as e:
                    failed.append(f"{orig_path} -> {dest}: {e}")
            msg = f"Moved {done} group(s)."
            if failed:
                msg += "\n\nFailures:\n" + "\n".join(failed)
            messagebox.showinfo("Move complete", msg)

        threading.Thread(target=work, daemon=True).start()
        self.destroy()


if __name__ == "__main__":
    app = App()
    app.mainloop()
