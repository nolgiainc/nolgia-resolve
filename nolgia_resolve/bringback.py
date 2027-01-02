# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""Bring a NOLGIA window back where the person can use it (NOL-2866).

Choosing NOLGIA again in Workspace > Scripts while its window is open runs
NOLGIA.py a second time, and that run finds the open window and calls
bring_back() on it: the window comes out of the Dock or taskbar, shows if it
was hidden, moves back onto a screen when it sits off every screen (or mostly
off), and comes to the front with the keyboard. The Grade button does the
same for the NOLGIA Grade window, and a request window that shows again
comes back the same way (without taking the keyboard).

What UIManager does, measured in DaVinci Resolve Studio 21.1.1 on Windows 11
(2026-12-18, a window minimized and moved with Win32 from outside):
- Resolve runs each choice of a script in a new fuscript program, also while
  the first one's window runs its RunLoop; FindWindow there returns the open
  window, and the second run ends in under a second.
- IsMinimized() says True for a minimized window. ShowNormal() takes it out
  of the taskbar (so does setting WindowState to {"WindowNoState": True});
  Show(), Raise(), ActivateWindow(), Hide() then Show(), SetFocus() and
  setting Geometry leave it minimized.
- A window hidden with Hide() reads Hidden False and Visible True; Show()
  and ShowNormal() show it again.
- Move() and Geometry place a window (in Qt's scaled pixels), but UIManager
  says nothing about the screens, so whether a window is off screen is read
  from Windows itself (Win32Desktop).
Unproven on macOS: that ShowNormal() takes a window out of the Dock there,
and that Raise() and ActivateWindow() bring it in front of Resolve. On macOS
(and Linux) a window off every screen is not moved: nothing here can read
where the screens are.
"""

import os
import sys

# How much of a window must be on a screen to stay where it is: half of it,
# and a stretch of its title bar wide enough to grab.
MIN_ON_SCREEN = 0.5
TITLE_BAR_PX = 32
GRAB_PX = 120

# The titles of NOLGIA's windows beside the NOLGIA window and its request
# window (panel.py): they never count as DaVinci Resolve's own.
OTHER_TITLES = ("NOLGIA Grade", "NOLGIA Preview")


def bring_back(win, title, focus=True, desktop=None):
    """Show `win` (a UIManager window titled `title`) where it can be seen
    and used. Returns what it found and did, as short phrases for the log
    ("was minimized", "moved onto a screen"); an empty list when the window
    was already shown and on a screen."""
    done = []
    desktop = desktop if desktop is not None else system_desktop()
    handle = _safe(lambda: desktop.find(title)) if desktop is not None else None
    minimized = _minimized(win)
    if minimized is None and handle is not None:
        minimized = _safe(lambda: desktop.is_minimized(handle))
    if handle is not None and _safe(lambda: desktop.is_visible(handle)) is False:
        done.append("was hidden")
    if minimized:
        done.append("was minimized")
        _call(win, "ShowNormal")
    else:
        _call(win, "Show")
    if handle is not None and _safe(lambda: desktop.is_minimized(handle)):
        _safe(lambda: desktop.restore(handle))
    if _safe(lambda: _place(desktop, handle)):
        done.append("moved onto a screen")
    _call(win, "Raise")
    if handle is not None:
        _safe(lambda: desktop.to_top(handle))
    if focus:
        _call(win, "ActivateWindow")
        if handle is not None:
            _safe(lambda: desktop.to_front(handle))
    return done


def show_whole(title, desktop=None):
    """Move the window titled `title` so that all of it is on the screen it
    is on. One taller than the screen starts at its top: it is never made
    smaller here. True when it moved (Windows only)."""
    desktop = desktop if desktop is not None else system_desktop()
    if desktop is None:
        return False
    handle = _safe(lambda: desktop.find(title))
    rect = _safe(lambda: desktop.rect(handle)) if handle is not None else None
    areas = _safe(desktop.work_areas)
    if rect is None or not areas or _safe(lambda: desktop.is_minimized(handle)):
        return False
    target = whole_on_screen(rect, areas)
    return target is not None and bool(_safe(lambda: desktop.move(handle, target)))


def whole_on_screen(rect, areas):
    """Where a window at `rect` goes so that all of it is on the screen
    nearest its middle; None when it is already."""
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None
    area = min(areas, key=lambda a: _distance((left + right) / 2.0, (top + bottom) / 2.0, a))
    new_left = max(area[0], min(left, area[2] - width))
    new_top = max(area[1], min(top, area[3] - height))
    if (new_left, new_top) == (left, top):
        return None
    return (int(new_left), int(new_top), int(new_left + width), int(new_top + height))


def is_open(title, desktop=None):
    """True when the window titled `title` is open (on show or minimized),
    as Windows says; False when it is closed (hidden) or cannot be read.
    UIManager cannot tell: a hidden window reads Hidden False there."""
    desktop = desktop if desktop is not None else system_desktop()
    if desktop is None:
        return False
    handle = _safe(lambda: desktop.find(title))
    return handle is not None and bool(_safe(lambda: desktop.is_visible(handle)))


def _safe(fn, default=None):
    """A desktop call that never stops the window showing."""
    try:
        return fn()
    except Exception:
        return default


def _call(win, name, *args):
    try:
        return getattr(win, name)(*args)
    except Exception:
        return None


def _minimized(win):
    """True or False from UIManager's IsMinimized(), None when it cannot tell."""
    try:
        value = win.IsMinimized()
    except Exception:
        return None
    return value if isinstance(value, bool) else None


def _place(desktop, handle):
    """Move the window onto a screen when it is off every screen or mostly
    off. True when it moved."""
    if desktop is None or handle is None:
        return False
    rect = desktop.rect(handle)
    areas = desktop.work_areas()
    if rect is None or not areas:
        return False
    target = onto_screen(rect, areas, home=_safe(desktop.home))
    if target is None:
        return False
    return bool(desktop.move(handle, target))


def onto_screen(rect, areas, home=None):
    """Where a window at `rect` (left, top, right, bottom) should go so it can
    be seen and grabbed, given the screens' work areas (same form); None when
    it is fine where it is. A window partly on a screen stays on the screen
    nearest its middle; one off every screen goes to the screen of `home`
    (Resolve's main window) when given. It moves as little as fits, and is
    made no bigger than that screen."""
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None
    seen = sum(_overlap(rect, area) for area in areas)
    bar = (left, top, right, top + min(TITLE_BAR_PX, height))
    grab = min(GRAB_PX, width)
    grabbable = any(_overlap_size(bar, area)[0] >= grab and _overlap_size(bar, area)[1] > 0 for area in areas)
    if seen >= MIN_ON_SCREEN * width * height and grabbable:
        return None
    anchor = rect
    if seen == 0 and home is not None and home[2] > home[0] and home[3] > home[1]:
        anchor = home
    cx, cy = (anchor[0] + anchor[2]) / 2.0, (anchor[1] + anchor[3]) / 2.0
    area = min(areas, key=lambda a: _distance(cx, cy, a))
    a_left, a_top, a_right, a_bottom = area
    new_w, new_h = min(width, a_right - a_left), min(height, a_bottom - a_top)
    new_left = min(max(left, a_left), a_right - new_w)
    new_top = min(max(top, a_top), a_bottom - new_h)
    return (int(new_left), int(new_top), int(new_left + new_w), int(new_top + new_h))


def _overlap_size(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])), max(0, min(a[3], b[3]) - max(a[1], b[1]))


def _overlap(a, b):
    w, h = _overlap_size(a, b)
    return w * h


def _distance(x, y, area):
    dx = max(area[0] - x, 0, x - area[2])
    dy = max(area[1] - y, 0, y - area[3])
    return dx * dx + dy * dy


# ------------------------------------------------------------------ the desktop


def system_desktop():
    """This computer's windows and screens where NOLGIA can read them
    (Windows), else None."""
    if sys.platform.startswith("win"):
        try:
            return Win32Desktop()
        except Exception:
            return None
    return None


class Win32Desktop(object):
    """Windows' own calls for a NOLGIA window of this DaVinci Resolve: the
    window is Resolve's (UIManager makes it in Resolve's program), found by
    its title among Resolve's windows. Coordinates are physical pixels: each
    call runs per-monitor DPI aware, as Resolve is."""

    SW_RESTORE = 9

    def __init__(self, resolve_pid=None):
        import ctypes
        from ctypes import wintypes

        self.ctypes, self.wintypes = ctypes, wintypes
        self.user32 = ctypes.windll.user32
        self.pid = resolve_pid or os.getppid()

    def _aware(self):
        try:
            return self.user32.SetThreadDpiAwarenessContext(self.ctypes.c_void_p(-4))
        except Exception:
            return None

    def _back(self, old):
        if old:
            try:
                self.user32.SetThreadDpiAwarenessContext(self.ctypes.c_void_p(old))
            except Exception:
                pass

    def find(self, title):
        ctypes, wintypes, user32 = self.ctypes, self.wintypes, self.user32
        found = []
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd, _lparam):
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value != self.pid:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length != len(title):
                return True
            text = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, text, length + 1)
            if text.value == title:
                # One on show first: Resolve keeps the hidden window of a
                # script that has ended for about 10 s (openmark.py).
                if user32.IsWindowVisible(hwnd):
                    found.insert(0, hwnd)
                    return False
                found.append(hwnd)
            return True

        try:
            user32.EnumWindows(proc(visit), 0)
        except Exception:
            return None
        return found[0] if found else None

    def is_minimized(self, hwnd):
        return bool(self.user32.IsIconic(hwnd))

    def is_visible(self, hwnd):
        return bool(self.user32.IsWindowVisible(hwnd))

    def home(self):
        """The rect of Resolve's biggest window on show (its main window), or None."""
        ctypes, wintypes, user32 = self.ctypes, self.wintypes, self.user32
        own = ("NOLGIA", "NOLGIA request") + OTHER_TITLES
        best = []
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd, _lparam):
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value != self.pid or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            text = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, text, length + 1)
            if text.value in own:
                return True
            rect = self.rect(hwnd)
            if rect is not None:
                best.append(((rect[2] - rect[0]) * (rect[3] - rect[1]), rect))
            return True

        user32.EnumWindows(proc(visit), 0)
        return max(best)[1] if best else None

    def restore(self, hwnd):
        return bool(self.user32.ShowWindow(hwnd, self.SW_RESTORE))

    def rect(self, hwnd):
        old = self._aware()
        try:
            rect = self.wintypes.RECT()
            if not self.user32.GetWindowRect(hwnd, self.ctypes.byref(rect)):
                return None
            return (rect.left, rect.top, rect.right, rect.bottom)
        finally:
            self._back(old)

    def work_areas(self):
        ctypes, wintypes, user32 = self.ctypes, self.wintypes, self.user32

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        areas = []
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                  ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

        def visit(monitor, _dc, _rect, _lparam):
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                work = info.rcWork
                areas.append((work.left, work.top, work.right, work.bottom))
            return True

        old = self._aware()
        try:
            user32.EnumDisplayMonitors(0, 0, proc(visit), 0)
        except Exception:
            return []
        finally:
            self._back(old)
        return areas

    def move(self, hwnd, rect):
        left, top, right, bottom = rect
        old = self._aware()
        try:
            # SWP_NOZORDER | SWP_NOACTIVATE
            return bool(self.user32.SetWindowPos(hwnd, 0, left, top, right - left, bottom - top, 0x0004 | 0x0010))
        finally:
            self._back(old)

    def to_top(self, hwnd):
        """Put the window above the other windows (not the always on top
        ones) without taking the keyboard. Raise() alone left it under
        Resolve's own window when another program had the foreground."""
        try:
            # HWND_TOP; SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
            return bool(self.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010))
        except Exception:
            return False

    def to_front(self, hwnd):
        try:
            return bool(self.user32.SetForegroundWindow(hwnd))
        except Exception:
            return False
