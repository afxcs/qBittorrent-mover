# qBittorrent Batch Manager

A small desktop app (Python + Tkinter) that connects to qBittorrent's Web
API to filter torrents by completion date, start/stop them in bulk, and
move their files into new folders — grouped by their current save
location, restricted to same-drive moves by default.

## 1. Enable qBittorrent's Web UI

In qBittorrent: **Tools → Options → Web UI**, check "Web User Interface
(Remote control)", set a username/password, and note the port (default
`8080`).

## 2. Install dependencies

Requires Python 3.8+. Tkinter ships with the standard Windows/macOS
installers; on Linux you may need to install it separately, e.g.:

```bash
# Debian/Ubuntu
sudo apt install python3-tk

# Fedora
sudo dnf install python3-tkinter
```

Then install the one Python dependency:

```bash
pip install -r requirements.txt
```

## 3. Run it

```bash
python qbit_manager.py
```

## 4. Using the app

1. **Connect** — enter your Web UI address (e.g. `http://127.0.0.1:8080`),
   then choose an authentication mode:
   - **Username & Password** — qBittorrent's normal login.
   - **API Key (custom header)** — sends a header (name + value you
     choose, default header name `X-Api-Key`) with every request instead
     of logging in. qBittorrent itself has no native API-key auth; use
     this if your Web UI sits behind a reverse proxy (Nginx, Authelia,
     Cloudflare Access, etc.) that expects an API key. If you're not
     using a proxy like that, use Username & Password instead.

     In this mode you can **save multiple named keys** so you don't
     retype them:
     - Type a name into the **Saved key** box, fill in **Header name**
       and **API key**, then click **Save**.
     - Pick a saved name from the **Saved key** dropdown to load its
       header/value back into the fields.
     - **New** clears the fields to start a fresh entry.
     - **Delete** removes the currently selected saved key.
     - The last-used saved key is auto-selected the next time you open
       the app.
     - Saved keys live in plaintext at `~/.qbit_manager_apikeys.json`
       (permissions restricted to your user account on Linux/macOS).
       Don't save keys there on a machine other people can log into.

   Click **Connect** either way.
2. **Filter** — pick a date format from the dropdown (or type your own
   `strftime` pattern, e.g. `%d.%m.%Y`) — a live example is shown next
   to it — then enter a `From` / `To` date in that format for the
   torrents' **completion date** (when they finished downloading), and
   click **Load / Refresh Torrents**. Only completed torrents within that
   range are listed, and the "Completed On" column displays in your
   chosen format too.

   **Shortcut:** type a date as 6 digits with no separators, `MMDDYY`
   (e.g. `013124`), then press Tab/Enter or click elsewhere — it's
   automatically expanded into your selected date format (`01/31/2024`
   by default). Two-digit years `00`–`68` are read as 2000–2068, and
   `69`–`99` as 1969–1999.
3. **Select** the torrents you want (click, or Ctrl/Shift-click for
   multiple; "Select All Shown" / "Select None" are provided).
4. **Start / Stop** — resumes or pauses the selected torrents.
5. **Move Selected Files...** — opens a dialog listing every distinct
   *current* save folder among your selection, one row each. Type or
   browse to a new destination for each group. By default the app
   refuses to move a group to a different drive/filesystem than its
   current one (to keep moves fast and avoid accidental slow
   copy+delete across drives); tick "allow cross-drive" on a row to
   override that for just that group.

## 5. Building a standalone Windows .exe

An `.exe` has to be built on Windows itself (PyInstaller bundles a
platform-specific Python runtime, so it can't be cross-compiled from
Linux/macOS). To build it:

1. Install Python 3.8+ on Windows from python.org (check "Add to PATH"
   during install — Tkinter is included automatically).
2. Put `qbit_manager.py`, `requirements.txt`, and `build_exe.bat` in the
   same folder.
3. Double-click `build_exe.bat` (or run it from a command prompt). It
   installs `requests` + `pyinstaller`, then builds the executable.
4. Your standalone app appears at `dist\QBitManager.exe` — copy that
   file anywhere; it doesn't need Python installed to run.

If you'd rather not install Python on your Windows machine at all, you
can instead run `build_exe.bat`'s two commands inside a free GitHub
Actions `windows-latest` runner and download the resulting `.exe` as a
build artifact — say the word and I'll write that workflow file too.

## Notes

- Dates are compared against qBittorrent's `completion_on` field, so
  torrents that haven't finished downloading won't appear in the list.
- Moving is done via qBittorrent's own `setLocation` API call, so
  qBittorrent — not this app — performs the actual file move and keeps
  track of the new path.
- Your host, username, auth mode, and date format are cached in
  `~/.qbit_manager_config.json` for convenience on the next run. Your
  password is never saved to disk.
- Named API keys (header + value) are saved in
  `~/.qbit_manager_apikeys.json` so you can reuse them without retyping
  — see the API Key section above for how to create/edit/delete them.
