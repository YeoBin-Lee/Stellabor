#!/usr/bin/env pythonw
# -*- coding: utf-8 -*-
"""Stellabor tray app: keeps the server running.
The tray icon starts and stops Stellabor and opens the dashboard.
- Starts the runner (runner.py --app) in the background right away.
- Jobs run from the dashboard's Run button.
- Restarts the runner within 15 seconds if it dies.
Requires: pip install pystray pillow
"""
import os, sys, time, threading, subprocess, webbrowser, pathlib

HERE = pathlib.Path(__file__).resolve().parent
PORT = os.environ.get("DASH_PORT", "8765")
URL  = "http://localhost:%s" % PORT
LOG  = HERE / "_tray.log"
PY   = sys.executable or "pythonw"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_proc = [None]
_want = [True]   # True = the runner should be running (the watchdog keeps it so)

def log(m):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(m) + "\n")
    except Exception:
        pass

def runner_alive():
    return _proc[0] is not None and _proc[0].poll() is None

def start_runner():
    if runner_alive():
        return
    try:
        _proc[0] = subprocess.Popen([PY, str(HERE / "runner.py"), "--app"],
                                    cwd=str(HERE), creationflags=NO_WINDOW)
        log("runner started pid=%s" % _proc[0].pid)
    except Exception as e:
        log("could not start the runner: %s" % e)

def stop_runner():
    _want[0] = False
    if runner_alive():
        try: _proc[0].terminate()
        except Exception: pass
    log("runner stopped")

def restart_runner():
    _want[0] = True
    if runner_alive():
        try: _proc[0].terminate()
        except Exception: pass
        time.sleep(1.0)
    start_runner()

def open_dashboard():
    webbrowser.open(URL)

def watchdog():
    while True:
        if _want[0] and not runner_alive():
            log("runner is down, restarting")
            start_runner()
        time.sleep(15)

def make_icon_image():
    from PIL import Image, ImageDraw
    try:                                   # Icon created by assets/make_icon.py
        return Image.open(HERE / "assets" / "stellabor-64.png").convert("RGBA")
    except Exception:
        pass
    img = Image.new("RGBA", (64, 64), (5, 7, 13, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((6, 6, 58, 58), outline=(79, 157, 255, 255), width=3)
    d.ellipse((20, 20, 44, 44), outline=(34, 211, 238, 200), width=2)
    d.ellipse((27, 27, 37, 37), fill=(79, 157, 255, 255))
    d.ellipse((48, 30, 54, 36), fill=(176, 123, 255, 255))
    d.ellipse((12, 18, 17, 23), fill=(57, 217, 138, 255))
    return img

def _ensure_deps():
    """Tries once to install pystray/pillow when missing (no window)."""
    try:
        import pystray, PIL  # noqa
        return True
    except Exception:
        pass
    try:
        log("pystray/pillow missing, trying to install")
        subprocess.run([PY, "-m", "pip", "install", "--user", "-q", "pystray", "pillow"],
                       creationflags=NO_WINDOW, timeout=300)
    except Exception as e:
        log("install failed: %s" % e)
    try:
        import importlib, site
        importlib.invalidate_caches()
        try: site.main()
        except Exception: pass
        import pystray, PIL  # noqa
        log("pystray installed")
        return True
    except Exception as e:
        log("pystray still unavailable: %s" % e)
        return False

def fallback_window():
    """Minimal control window (Tkinter) used when pystray is missing: start, stop, restart, dashboard, quit."""
    try:
        import tkinter as tk
    except Exception as e:
        log("tkinter is missing too (%s); keeping only the runner" % e)
        while True: time.sleep(3600)
        return
    root = tk.Tk()
    root.title("Stellabor control")
    root.geometry("300x210")
    root.attributes("-topmost", False)
    status = tk.Label(root, text="", font=("Malgun Gothic", 11))
    status.pack(pady=10)
    def refresh():
        status.config(text=("● Server on" if runner_alive() else "○ Server off"))
        root.after(2000, refresh)
    def mk(txt, fn):
        tk.Button(root, text=txt, width=26, command=fn).pack(pady=3)
    mk("Open dashboard", open_dashboard)
    mk("Start server", lambda: (_want.__setitem__(0, True), start_runner()))
    mk("Restart server", restart_runner)
    mk("Stop server", stop_runner)
    mk("Quit", lambda: (stop_runner(), root.destroy()))
    refresh()
    root.mainloop()

def main():
    start_runner()
    threading.Thread(target=watchdog, daemon=True).start()
    has_tray = _ensure_deps()
    try:
        if not has_tray:
            raise ImportError("pystray unavailable")
        import pystray
        from pystray import MenuItem as Item, Menu
    except Exception as e:
        log("tray unavailable (%s); switching to the control window" % e)
        threading.Timer(2.0, open_dashboard).start()
        fallback_window()
        return

    def _status(_):
        return "● Server on" if runner_alive() else "○ Server off"

    icon = pystray.Icon("Stellabor", make_icon_image(), "Stellabor")
    icon.menu = Menu(
        Item(_status, None, enabled=False),
        Menu.SEPARATOR,
        Item("Open dashboard", lambda i, it: open_dashboard(), default=True),
        Item("Start server",   lambda i, it: (_want.__setitem__(0, True), start_runner())),
        Item("Restart server", lambda i, it: restart_runner()),
        Item("Stop server",   lambda i, it: stop_runner()),
        Menu.SEPARATOR,
        Item("Quit", lambda i, it: (stop_runner(), i.stop())),
    )
    # Open the dashboard once at start
    threading.Timer(2.5, open_dashboard).start()
    icon.run()

if __name__ == "__main__":
    main()
