# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""A stand-in for Resolve's UIManager (fusion.UIManager) and UIDispatcher
(bmd.UIDispatcher), with the parts the NOLGIA window uses, as the Workflow
Integrations README describes them."""

KNOWN_PROPS = {
    # ToolTip on a Label (a QWidget property, as on a Button): set, never read back, by the request line (NOL-2875).
    # StyleSheet (a color, a fill, a border, padding) and MaximumSize on a Label: seen drawing in Resolve 21.1.1's
    # UIManager on Windows 11 (NOL-2876 stage 1, probe 1: a bordered label and a 1 px rule).
    "Label": {"ID", "Text", "WordWrap", "Weight", "Font", "Alignment", "Hidden", "MinimumSize", "ToolTip", "StyleSheet",
              "MaximumSize"},
    # AutoDefault, Default and FocusPolicy ({"NoFocus": True}): seen taking
    # effect in Resolve 21.1.1's UIManager (2026-10-29); so were StyleSheet,
    # and Events ({"Clicked", "Pressed", "Released"}), with which a button
    # reports its Pressed and Released too (2026-10-30).
    # Icon (ui.Icon({"File": png})) and IconSize on a Button: seen drawing sharp in Resolve 21.1.1's UIManager on
    # Windows 11 (NOL-2876 stage 1, probe 3); set, never read. A full StyleSheet (fill, border, radius, padding,
    # bold): the filled button of probe 1.
    "Button": {"ID", "Text", "Weight", "Hidden", "Enabled", "ToolTip", "AutoDefault", "Default", "FocusPolicy",
               "StyleSheet", "Events", "Icon", "IconSize"},
    # FocusPolicy on a CheckBox, a Tree and a TextEdit, and StyleSheet on a
    # TextEdit: seen taking effect in Resolve 21.1.1's UIManager (2026-10-30,
    # with HasFocus() and IsActiveWindow() to read them back).
    "CheckBox": {"ID", "Text", "Weight", "Checked", "Hidden", "ToolTip", "FocusPolicy"},
    # IconSize ([w, h]) on a Tree with TreeItem.Icon[column] = ui.Icon({"File": png}): the look pictures (NOL-2859),
    # seen showing in Resolve 21.1.1's UIManager on Windows 11 (2026-12-18). A picture smaller than its place on the
    # screen is drawn as a stretched square; a larger one is shrunk to fit with its shape kept (thumbs.framed).
    # A probe that read IconSize and Icon back crashed that Resolve: set them, never read them.
    "Tree": {"ID", "Weight", "RootIsDecorated", "AlternatingRowColors", "SelectionMode", "ColumnCount", "Hidden",
             "MinimumSize", "MaximumSize", "FocusPolicy", "IconSize"},
    # HTML, PlaceholderText, MinimumSize, MaximumSize and Enabled: seen working
    # in Resolve 21.1.1's UIManager (2026-10-29), as were MoveCursor("End"),
    # EnsureCursorVisible(), ScrollToAnchor(name), SetFocus() and Clear().
    "TextEdit": {"ID", "PlainText", "HTML", "ReadOnly", "Font", "LineWrapMode", "Lexer", "Weight", "Hidden",
                 "Enabled", "PlaceholderText", "MinimumSize", "MaximumSize", "FocusPolicy", "StyleSheet"},
    "Timer": {"ID", "Interval", "SingleShot"},
    # The NOLGIA Grade window's controls: seen working in Resolve 21.1.1's
    # UIManager on Windows 11 (2026-11-02), driven by posted clicks: a Slider
    # (Minimum, Maximum, Value, Orientation; ValueChanged), a ComboBox
    # (AddItem, CurrentIndex), a SpinBox (Minimum, Maximum, Value,
    # SpecialValueText at Minimum) and a Tree's CurrentItem().
    "Slider": {"ID", "Minimum", "Maximum", "Value", "Orientation", "FocusPolicy", "Weight"},
    # Enabled on a ComboBox (a QWidget property, as on a Button): the Grade window's Made for (NOL-2862), off until
    # one of the person's LUTs is picked in the list.
    "ComboBox": {"ID", "FocusPolicy", "Weight", "Enabled"},
    "SpinBox": {"ID", "Minimum", "Maximum", "Value", "FocusPolicy", "SpecialValueText", "Weight"},
    "LineEdit": {"ID", "Text", "PlaceholderText", "FocusPolicy", "Weight"},
    "VGroup": {"Spacing", "Weight"},
    "HGroup": {"Spacing", "Weight"},
}


class Handlers:
    """win.On.X.Clicked = fn and win.On["X"].Clicked = fn; and, on the
    dispatcher, On.Timeout = fn, where Resolve 21.1.1 delivers every timer's
    Timeout (a handler set on On[<timer id>].Timeout is never called)."""

    def __init__(self):
        object.__setattr__(self, "_by_id", {})
        object.__setattr__(self, "generic", {})

    def __getitem__(self, element_id):
        return self._by_id.setdefault(element_id, EventSlot())

    def __getattr__(self, element_id):
        return self[element_id]

    def __setattr__(self, event, fn):
        self.generic[event] = fn


class EventSlot:
    def __init__(self):
        object.__setattr__(self, "events", {})

    def __setattr__(self, name, fn):
        self.events[name] = fn

    def __getattr__(self, name):
        return self.events[name]


class Element:
    def __init__(self, kind, props=None, children=None):
        props = dict(props or {})
        unknown = set(props) - KNOWN_PROPS.get(kind, set(props))
        assert not unknown, "%s does not take %s" % (kind, unknown)
        self.__dict__["kind"] = kind
        self.__dict__["children"] = list(children or [])
        self.__dict__["props"] = props
        self.__dict__["rows"] = []
        self.__dict__["header"] = None
        self.__dict__["ColumnWidth"] = {}
        self.__dict__["started"] = False

    def __getattr__(self, name):
        if name in self.props:
            return self.props[name]
        if name in ("Text", "PlainText"):
            return ""
        if name in ("Checked", "Hidden"):
            return False
        if name in ("Value", "CurrentIndex"):
            return 0
        raise AttributeError(name)

    def __setattr__(self, name, value):
        self.props[name] = value

    # TextEdit (scrolling is recorded, not done)
    def MoveCursor(self, where):
        self.__dict__.setdefault("scrolls", []).append(("cursor", where))

    def EnsureCursorVisible(self):
        self.__dict__.setdefault("scrolls", []).append(("ensure", None))

    def ScrollToAnchor(self, name):
        self.__dict__.setdefault("scrolls", []).append(("anchor", name))

    def SetFocus(self):
        self.__dict__["focused"] = True

    # Tree
    def SetHeaderLabels(self, labels):
        self.__dict__["header"] = list(labels)

    def Clear(self):
        self.rows.clear()
        if self.kind == "TextEdit":
            self.props["PlainText"] = ""

    def NewItem(self):
        return TreeItem()

    def AddTopLevelItem(self, item):
        self.rows.append(item)

    def CurrentItem(self):
        index = self.__dict__.get("current")
        return self.rows[index] if index is not None and index < len(self.rows) else None

    # ComboBox
    def AddItem(self, text):
        self.rows.append(text)

    # Timer
    def Start(self):
        self.__dict__["started"] = True

    def Stop(self):
        self.__dict__["started"] = False

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


class TreeItem:
    """A Tree's row. AddChild(item) puts a row under it, and Expanded opens
    it once it is in the tree (Qt), as Details does (NOL-2875)."""

    def __init__(self):
        self.Text = {}
        self.ToolTip = {}
        self.Icon = {}
        self.children = []
        self.Expanded = False

    def AddChild(self, item):
        self.children.append(item)


class Icon(dict):
    """ui.Icon({"File": path}): what the fake keeps of it is its file."""


class Window:
    def __init__(self, ui, props, layout):
        self.ui = ui
        self.props = props
        self.layout = layout
        self.On = Handlers()
        self.shown = False
        self.minimized = False
        self.activated = 0
        self.raised = 0
        self.relayouts = 0
        self.resized = []
        self.Geometry = list(props.get("Geometry") or [0, 0, 440, 860])
        self.items = {e.props["ID"]: e for e in layout.walk() if "ID" in e.props}

    def RecalcLayout(self):
        self.relayouts += 1

    def Resize(self, size):
        self.resized.append(list(size))
        geometry = list(self.Geometry)
        geometry[2], geometry[3] = size
        self.Geometry = geometry

    def GetItems(self):
        return dict(self.items)

    def Find(self, element_id):
        return self.items.get(element_id)

    def Show(self):
        """As in Resolve 21.1.1: a minimized window stays minimized."""
        self.shown = True

    def Hide(self):
        self.shown = False

    def Raise(self):
        self.raised += 1

    # Window state, as Resolve 21.1.1's UIManager does it (2026-12-18):
    # IsMinimized() reads it and ShowNormal() takes a window out of the
    # taskbar and shows it. (Hidden and Visible do not say whether a window
    # is hidden, so they are left out.)
    def IsMinimized(self):
        return self.minimized

    def ShowNormal(self):
        self.minimized = False
        self.shown = True

    def ActivateWindow(self):
        self.activated += 1

    def fire(self, element_id, event="Clicked", **fields):
        """Resolve's event: with when= (seconds, time.monotonic()'s clock) as
        Resolve 21.1.1 stamps each event, else without a time."""
        self.On[element_id].events[event](dict(fields, who=element_id))


class UIManager:
    def __init__(self):
        self.windows = {}
        self.timers = []

    def _factory(kind):
        def make(self, props=None, children=None):
            if isinstance(props, list):
                props, children = {}, props
            element = Element(kind, props, children)
            if kind == "Timer":
                self.timers.append(element)
            return element
        return make

    Label = _factory("Label")
    Button = _factory("Button")
    CheckBox = _factory("CheckBox")
    Tree = _factory("Tree")
    TextEdit = _factory("TextEdit")
    Timer = _factory("Timer")
    Slider = _factory("Slider")
    ComboBox = _factory("ComboBox")
    SpinBox = _factory("SpinBox")
    LineEdit = _factory("LineEdit")
    VGroup = _factory("VGroup")
    HGroup = _factory("HGroup")

    def HGap(self, *args):
        return Element("HGap")

    def VGap(self, *args):
        return Element("VGap")

    def Font(self, props):
        return dict(props)

    def Icon(self, props):
        assert set(props) == {"File"}, props
        return Icon(props)

    def FindWindow(self, window_id):
        win = self.windows.get(window_id)
        return win if win is not None and win.shown else None


class Dispatcher:
    def __init__(self, ui):
        self.ui = ui
        self.On = Handlers()
        self.exited = False

    def AddWindow(self, props, layout):
        win = Window(self.ui, props, layout)
        self.ui.windows[props["ID"]] = win
        return win

    def ExitLoop(self, code=0):
        self.exited = True

    def tick(self, timer_id, **fields):
        timer = next(e for e in self.ui.timers if e.props.get("ID") == timer_id)
        if timer.started:
            self.On.generic["Timeout"](dict(fields, what="Timeout", who=timer_id))


class Fusion:
    def __init__(self):
        self.UIManager = UIManager()


class Bmd:
    def __init__(self):
        self.dispatchers = []

    def UIDispatcher(self, ui):
        disp = Dispatcher(ui)
        self.dispatchers.append(disp)
        return disp


class Desktop:
    """A stand-in for bringback.Win32Desktop: the screens' work areas and the
    NOLGIA windows' places, by title. A minimized window's rect reads as
    Windows gives it (-32000, -32000, ...)."""

    def __init__(self, areas, windows=None):
        self.areas = [tuple(a) for a in areas]
        self.windows = {title: dict(rect=tuple(rect), minimized=False, visible=True)
                        for title, rect in (windows or {}).items()}
        self.calls = []
        self.front = None
        self.top = None
        self.resolve = None  # the rect of Resolve's main window, when set

    def find(self, title):
        return title if title in self.windows else None

    def is_minimized(self, handle):
        return self.windows[handle]["minimized"]

    def is_visible(self, handle):
        return self.windows[handle]["visible"]

    def home(self):
        return self.resolve

    def restore(self, handle):
        self.calls.append(("restore", handle))
        self.windows[handle]["minimized"] = False
        return True

    def rect(self, handle):
        window = self.windows[handle]
        if window["minimized"]:
            return (-32000, -32000, -32000 + 160, -32000 + 28)
        return window["rect"]

    def work_areas(self):
        return list(self.areas)

    def move(self, handle, rect):
        self.calls.append(("move", handle, tuple(rect)))
        self.windows[handle]["rect"] = tuple(rect)
        return True

    def to_top(self, handle):
        self.calls.append(("top", handle))
        self.top = handle
        return True

    def to_front(self, handle):
        self.calls.append(("front", handle))
        self.front = handle
        return True
