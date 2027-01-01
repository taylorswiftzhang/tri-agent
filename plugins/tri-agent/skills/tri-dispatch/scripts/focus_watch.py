"""Read-only Windows diagnostics. No UI interaction or recording of titles or input."""
import argparse
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime as dt
import json
import os
from pathlib import Path
import time

user = c.WinDLL("user32", use_last_error=True)
kernel = c.WinDLL("kernel32", use_last_error=True)
CB = c.WINFUNCTYPE(None, w.HANDLE, w.DWORD, w.HWND, w.LONG, w.LONG, w.DWORD, w.DWORD)
FG, MIN, RESTORE = 3, 0x16, 0x17


class InputTime(c.Structure):
    _fields_ = [("size", w.UINT), ("tick", w.DWORD)]


def func(lib, name, result, *args):
    f = getattr(lib, name)
    f.argtypes = args
    f.restype = result
    return f


sethook = func(
    user, "SetWinEventHook", w.HANDLE, w.DWORD, w.DWORD, w.HANDLE, CB, w.DWORD, w.DWORD, w.DWORD
)
unhook = func(user, "UnhookWinEvent", w.BOOL, w.HANDLE)
getfg = func(user, "GetForegroundWindow", w.HWND)
process = func(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
getowner = func(user, "GetWindow", w.HWND, w.HWND, w.UINT)
classname = func(user, "GetClassNameW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
styles = func(user, "GetWindowLongW", w.LONG, w.HWND, c.c_int)
iconic = func(user, "IsIconic", w.BOOL, w.HWND)
clip = func(user, "GetClipboardSequenceNumber", w.DWORD)
tick = func(kernel, "GetTickCount64", c.c_uint64)
lastinput = func(user, "GetLastInputInfo", w.BOOL, c.POINTER(InputTime))
openproc = func(kernel, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
close = func(kernel, "CloseHandle", w.BOOL, w.HANDLE)
image = func(
    kernel, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)
)
peek = func(user, "PeekMessageW", w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
apps = {
    os.path.normcase(
        os.path.join(os.environ["LOCALAPPDATA"], "Programs", "antigravity", "Antigravity.exe")
    ): "agy"
}
# This optional local path is used only for comparing executable names. Never run it.
def diagnostic_path():
    if os.environ.get("TRI_AGENT_WORKBUDDY_EXE"):
        return os.environ["TRI_AGENT_WORKBUDDY_EXE"]
    base = Path(os.environ["LOCALAPPDATA"])
    settings = base / "tri-agent/focus/workbuddy-path.txt"
    try:
        if settings.is_file() and not settings.is_symlink() and settings.stat().st_size <= 8192:
            value = settings.read_text("utf-8-sig").strip()
            if (
                Path(value).is_absolute()
                and Path(value).name.casefold() == "workbuddy-app.exe"
                and not any(ord(c) < 32 for c in value)
            ):
                return value
    except (OSError, UnicodeError):
        pass
    return str(base / "Programs/WorkBuddy/WorkBuddy-app.exe")


apps[os.path.normcase(diagnostic_path())] = "workbuddy"


def describe(hwnd):
    if not hwnd:
        return {"app": "unknown", "reason": "no_window"}
    pid = w.DWORD()
    thread = process(hwnd, c.byref(pid))
    handle = openproc(0x1000, False, pid.value)
    if not handle:
        return {"app": "unknown", "reason": "gone" if not pid.value else "unavailable"}
    try:
        buf = c.create_unicode_buffer(2048)
        n = w.DWORD(len(buf))
        if not image(handle, 0, buf, c.byref(n)):
            return {"app": "unknown", "reason": "no_image"}
        key = apps.get(os.path.normcase(buf.value))
    finally:
        close(handle)
    if not key:
        return {"app": "other"}
    buf = c.create_unicode_buffer(128)
    classname(hwnd, buf, len(buf))
    return dict(
        app=key,
        pid=pid.value,
        thread=thread,
        hwnd=hwnd,
        window_class=buf.value,
        owned=bool(getowner(hwnd, 4)),
        tool=bool(styles(hwnd, -20) & 0x80),
        minimized=bool(iconic(hwnd)),
    )


def stamp(t=None):
    return (
        dt.fromtimestamp(time.time() if t is None else t)
        .astimezone()
        .isoformat(timespec="milliseconds")
    )


def watched(x):
    return x["app"] in ("agy", "workbuddy")


def monitor(seconds, output):
    counts = {"agy": 0, "workbuddy": 0, "other": 0, "unknown": 0}
    events = []
    state = dict(
        start=stamp(),
        initial=describe(getfg()),
        events=events,
        sampled=counts,
        clipboard_changes=0,
        max_poll_gap_ms=0,
        foreground_events=0,
        unknown_events=0,
        callback_errors=0,
        sampled_entries=[],
    )
    previous = state["initial"]

    @CB
    def event(hook, kind, hwnd, obj, child, thread, event_time):
        nonlocal previous
        try:
            call_tick = tick()
            lag = (call_tick - event_time) & 0xFFFFFFFF
            delay = lag if lag < 60000 else 0
            t = time.time() - delay / 1000
            now = describe(hwnd)
            entry = {"time": stamp(t), "win_event_tick": event_time, "lag_ms": lag}
            if kind == FG:
                state["foreground_events"] += 1
                if now["app"] == "unknown":
                    state["unknown_events"] += 1
                if watched(previous) or watched(now) or now["app"] == "unknown":
                    entry.update(kind="foreground", previous=previous, current=now)
                    info = InputTime(c.sizeof(InputTime), 0)
                    if lastinput(c.byref(info)):
                        age = (event_time - info.tick) & 0xFFFFFFFF
                        entry["last_input_age_ms"] = age if age < 0x80000000 else None
                    events.append(entry)
                previous = now
            elif watched(now):
                entry.update(kind="minimize_start" if kind == MIN else "minimize_end", window=now)
                events.append(entry)
        except Exception:
            state["callback_errors"] += 1

    hooks = []
    last_seq = clip()
    prevsample = getfg()
    observed = describe(prevsample)
    msg = w.MSG()

    def save():
        state["through"] = stamp()
        state["current"] = observed
        tmp = output.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf8")
        tmp.replace(output)

    try:
        for left, right in ((FG, FG), (MIN, RESTORE)):
            handle = sethook(left, right, None, event, 0, 0, 0)
            if not handle:
                raise c.WinError(c.get_last_error())
            hooks.append(handle)
        last = time.monotonic()
        start = last
        next_save = start
        while time.monotonic() - start < seconds and not output.with_suffix(".stop").exists():
            while peek(c.byref(msg), None, 0, 0, 1):
                user.TranslateMessage(c.byref(msg))
                user.DispatchMessageW(c.byref(msg))
            t = time.monotonic()
            state["max_poll_gap_ms"] = max(state["max_poll_gap_ms"], round((t - last) * 1000, 1))
            last = t
            cur = getfg()
            if cur != prevsample or t >= next_save:
                observed = describe(cur)
                if cur != prevsample and watched(observed):
                    state["sampled_entries"].append({"time": stamp(), "window": observed})
                prevsample = cur
            counts[observed["app"]] += 1
            seq = clip()
            if seq != last_seq:
                state["clipboard_changes"] += 1
            last_seq = seq
            if t >= next_save:
                save()
                next_save = t + 1
            time.sleep(0.015)
    finally:
        for h in hooks:
            unhook(h)
        state["finished"] = True
        save()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--seconds", type=int, default=180)
    ap.add_argument("--label", required=True)
    opt = ap.parse_args()
    import re

    if not 5 <= opt.seconds <= 1800 or not re.fullmatch("[a-zA-Z0-9_-]{1,55}", opt.label):
        ap.error("请使用安全的记录名与 5 至 1800 秒的时限")
    folder = Path(os.environ["LOCALAPPDATA"]) / "tri-agent/focus"
    folder.mkdir(exist_ok=True, parents=True)
    output = folder / (opt.label + ".json")
    if output.exists() or output.with_suffix(".stop").exists():
        ap.error("请换用新的记录名")
    if not all(os.path.isabs(p) and os.path.isfile(p) for p in apps):
        ap.error("请检查 Antigravity 安装目录，并把 TRI_AGENT_WORKBUDDY_EXE 设为 WorkBuddy-app.exe 的绝对路径")
    monitor(opt.seconds, output)
