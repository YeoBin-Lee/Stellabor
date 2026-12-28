"""Keeps the PC from sleeping while Stellabor is running (Windows SetThreadExecutionState).

- Holds only ES_SYSTEM_REQUIRED: the screen turns off as usual while the runner and scheduled jobs keep going.
- Power settings are not changed. When this process ends, the system releases the hold.
- Closing the lid, pressing power and low battery still work.
- Setting: keep_awake in .stellabor_settings.json, or the dashboard Settings page.
"""
import os, threading

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
_want = threading.Event()        # requested
_changed = threading.Event()
_state = {"on": False, "error": "", "thread": None}


def supported():
    return os.name == "nt"


def _worker():
    """Execution-state flags belong to a thread, so one dedicated thread holds them."""
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.SetThreadExecutionState.restype = ctypes.c_uint
    while True:
        on = _want.is_set()
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)
        if k32.SetThreadExecutionState(flags) == 0:
            _state.update(on=False, error="SetThreadExecutionState failed")
        else:
            _state.update(on=on, error="")
        _changed.wait(); _changed.clear()


def apply(on):
    """Applies the keep_awake setting. Returns the current state."""
    if not supported():
        _state.update(on=False, error="Windows only")
        return status()
    (_want.set if on else _want.clear)()
    if _state["thread"] is None:
        t = threading.Thread(target=_worker, daemon=True, name="stellabor-keep-awake")
        _state["thread"] = t; t.start()
    else:
        _changed.set()
    return status()


def status():
    return {"supported": supported(), "on": _state["on"] or (_want.is_set() and supported() and not _state["error"]), "error": _state["error"]}
