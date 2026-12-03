#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Base Station map window: tkmap tile canvas plus read-only AMU overlay.

File: base_station_map_view.py
Version: 0.1.0.3 DEV
Date: 18 November 2026
Creator: Steven Westermire
Assisted-by: Claude (Anthropic)

Purpose:
- Show a tile map (tkmap, package "tkinter-map") in its own window.
- Overlay AMU positions from base_station_map_state.MapStateStore snapshots.
- Never touch the radio, the serial port, the logs or the Model. The map reads
  Model.map_snapshot() and Model.assignment_status() on the Tk main thread.

Truth rules inherited from base_station_map_state.py:
- A marker is drawn only for a position that was received with a valid fix.
- Age is RECEIPT age at the Base Station, not GPS sample age.
- RECENT_RX = filled marker. LAST_KNOWN = hollow dashed marker, labelled.
- A heading arrow is drawn only from a TRUE heading, which needs an explicit
  east-positive declination in configuration. No declination is guessed.
- Receiver not Ready/Replay: every AMU overlay is hidden.
- UNASSIGNED AMUs are not plotted unless map.show_unassigned is true (OI-10).

Structure:
- MapConfig / build_map_policy / OsmModel / configure_tile_io: no Tk needed.
- MapOverlay: draws on any canvas-like object (unit-testable without Tk).
- MapWindow: Toplevel, toolbar, tkmap canvas, status text, refresh loop.
- tkmap is imported lazily so the Base Station still starts without it.
"""
import math
import os
import re
import types
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from base_station_map_state import MapPolicy

try:  # Tk is absent on some headless build hosts; unit tests do not need it.
    import tkinter as tk
    from tkinter import ttk
except ImportError:  # pragma: no cover
    tk = ttk = None

__version__ = "0.1.0.3"

DEFAULT_TILE_URL = "https://tile.openstreetmap.org/{zoom}/{col}/{row}.png"
DEFAULT_USER_AGENT = "NAMPI-BaseStation/0.1.7 (tkmap tile client)"
NODE_COLORS = {"1": "#1f6feb", "2": "#d9730d", "3": "#8250df", "4": "#0a8f8f"}
FALLBACK_COLOR = "#555555"
OVERLAY_TAG = "amu_overlay"


class MapUnavailable(RuntimeError):
    """Raised when the tkmap package or Tk cannot be used."""


# ============================================================================
# Configuration (no Tk, no tkmap)
# ============================================================================

def _flag(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("y", "yes", "true", "1", "on")
    return default if value is None else bool(value)


def _num(value, default, low, high, name):
    if value is None:
        value = default
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"map.{name} must be a number from {low} to {high}")
    return float(value)


@dataclass(frozen=True)
class MapConfig:
    enabled: bool = True
    open_on_start: bool = False
    provider: str = "openstreetmap"
    tile_url: str = DEFAULT_TILE_URL
    user_agent: str = DEFAULT_USER_AGENT
    offline_only: bool = False
    tls_verify: bool = True
    tile_timeout_s: float = 5.0
    cache_directory: str = "./map_cache"
    initial_lat: float = 33.686377
    initial_lon: float = -117.789653
    initial_zoom: int = 17
    refresh_ms: int = 500
    marker_radius_px: int = 9
    heading_arrow_px: int = 30
    show_unassigned: bool = False
    position_rx_stale_s: float = 45.0
    heading_rx_stale_s: float = 30.0
    health_rx_stale_s: float = 90.0
    declination_deg_east: Optional[float] = None

    @classmethod
    def from_cfg(cls, cfg):
        raw = (cfg or {}).get("map") or {}
        if not isinstance(raw, dict):
            raise ValueError("map must be a mapping")
        initial = raw.get("initial") or {}
        overlay = raw.get("overlay") or {}
        provider = str(raw.get("provider", "openstreetmap"))
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", provider):
            raise ValueError("map.provider must be letters, digits, _ or -")
        url = str(raw.get("tile_url", DEFAULT_TILE_URL))
        for key in ("{zoom}", "{row}", "{col}"):
            if key not in url:
                raise ValueError(f"map.tile_url must contain {key}")
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError("map.tile_url must be http(s)")
        declination = raw.get("declination_deg_east")
        if declination is not None:
            declination = _num(declination, None, -180, 180,
                               "declination_deg_east")
        return cls(
            enabled=_flag(raw.get("enabled"), True),
            open_on_start=_flag(raw.get("open_on_start"), False),
            provider=provider,
            tile_url=url,
            user_agent=str(raw.get("user_agent", DEFAULT_USER_AGENT)),
            offline_only=_flag(raw.get("offline_only"), False),
            tls_verify=_flag(raw.get("tls_verify"), True),
            tile_timeout_s=_num(raw.get("tile_timeout_s"), 5.0, 1, 60,
                                "tile_timeout_s"),
            cache_directory=str(raw.get("cache_directory", "./map_cache")),
            initial_lat=_num(initial.get("lat"), 33.686377, -85, 85,
                             "initial.lat"),
            initial_lon=_num(initial.get("lon"), -117.789653, -180, 180,
                             "initial.lon"),
            initial_zoom=int(_num(initial.get("zoom"), 17, 0, 19,
                                  "initial.zoom")),
            refresh_ms=int(_num(overlay.get("refresh_ms"), 500, 100, 10000,
                                "overlay.refresh_ms")),
            marker_radius_px=int(_num(overlay.get("marker_radius_px"), 9, 3,
                                      40, "overlay.marker_radius_px")),
            heading_arrow_px=int(_num(overlay.get("heading_arrow_px"), 30, 10,
                                      120, "overlay.heading_arrow_px")),
            show_unassigned=_flag(overlay.get("show_unassigned"), False),
            position_rx_stale_s=_num(raw.get("position_rx_stale_s"), 45.0,
                                     1, 3600, "position_rx_stale_s"),
            heading_rx_stale_s=_num(raw.get("heading_rx_stale_s"), 30.0,
                                    1, 3600, "heading_rx_stale_s"),
            health_rx_stale_s=_num(raw.get("health_rx_stale_s"), 90.0,
                                   1, 3600, "health_rx_stale_s"),
            declination_deg_east=declination,
        )


def build_map_policy(cfg) -> MapPolicy:
    """MapPolicy for MapStateStore from the map: section of the YAML."""
    mc = MapConfig.from_cfg(cfg)
    return MapPolicy(position_rx_stale_s=mc.position_rx_stale_s,
                     heading_rx_stale_s=mc.heading_rx_stale_s,
                     health_rx_stale_s=mc.health_rx_stale_s,
                     declination_deg_east=mc.declination_deg_east)


# ============================================================================
# Pure geometry (Web Mercator, identical to tkmap.model.MapModel.ll2xy)
# ============================================================================

def ll_to_px(lat, lon, zoom, tile=256):
    n = 2 ** zoom
    rad = math.radians(lat)
    x = n * ((lon + 180.0) / 360.0)
    y = n * (1 - math.log(math.tan(rad) + 1 / math.cos(rad)) / math.pi) / 2
    return x * tile, y * tile


def fit_zoom(points, width, height, zoom_max=19, margin=0.8,
             project=ll_to_px):
    """Highest zoom at which every (lat, lon) fits in margin*widget size."""
    if not points or width < 10 or height < 10:
        return None
    for zoom in range(zoom_max, -1, -1):
        xs, ys = zip(*(project(lat, lon, zoom) for lat, lon in points))
        if (max(xs) - min(xs) <= width * margin
                and max(ys) - min(ys) <= height * margin):
            return zoom
    return 0


def bearing_offset(heading_deg, length_px):
    """(dx, dy) in canvas pixels for a compass bearing (0 = north, cw)."""
    angle = math.radians(heading_deg % 360.0)
    return length_px * math.sin(angle), -length_px * math.cos(angle)


def describe_state(state, assigned=None):
    """One status-bar line. Receipt age only; never sample age."""
    parts = [state.label]
    if assigned is False:
        parts.append("UNASSIGNED")
    if state.latitude is not None:
        parts.append(f"POS {state.position_status} "
                     f"{state.latitude:.6f}, {state.longitude:.6f} "
                     f"(RX {state.position_rx_age_s:.1f}s)")
    else:
        parts.append(f"POS {state.position_status}")
    if state.magnetic_heading_deg is not None:
        head = f"HDG {state.heading_status} {state.magnetic_heading_deg:.1f} MAG"
        if state.true_heading_deg is not None:
            head += f" / {state.true_heading_deg:.1f} TRUE"
        else:
            head += " / TRUE n/a (declination not set)"
        parts.append(head)
    else:
        parts.append(f"HDG {state.heading_status}")
    if state.issues:
        parts.append("ISSUES " + ",".join(state.issues))
    return " | ".join(parts)


# ============================================================================
# Tile model and tile I/O (tkmap is imported lazily)
# ============================================================================

def _import_tkmap():
    if tk is None:
        raise MapUnavailable("tkinter is not available in this Python")
    try:
        import tkmap.bio as bio
        import tkmap.model as model
        import tkmap.widget as widget
    except Exception as error:  # ImportError, or tkmap failing at import
        raise MapUnavailable(
            "tkmap is not installed or failed to import "
            f"(pip install tkinter-map): {error}") from error
    return bio, model, widget


def make_tile_model(mc: MapConfig):
    """MapModel subclass for the configured tile server."""
    _, model, _ = _import_tkmap()

    class ConfiguredModel(model.MapModel):
        def headers(self, *args, **kwargs):
            return {"User-agent": mc.user_agent}

    tile_model = ConfiguredModel()
    # tkmap formats URLs with **self.__dict__; never set zoom/row/col here.
    tile_model.name = mc.provider
    tile_model.urls = [mc.tile_url]
    tile_model.zoom_max = 19
    return tile_model


def configure_tile_io(mc: MapConfig):
    """Point tkmap's tile cache and HTTP opener at this deployment's policy.

    Upstream TileWorker disables TLS verification and writes its cache into
    site-packages. Both are overridden here before any worker thread starts.
    offline_only installs an opener with no handlers: every network fetch
    fails at once and only tiles already in the cache are shown.
    """
    import ssl
    from urllib.request import HTTPHandler, HTTPSHandler, OpenerDirector
    bio, _, _ = _import_tkmap()
    cache_dir = os.path.abspath(mc.cache_directory)
    os.makedirs(cache_dir, exist_ok=True)
    bio.MAPS = cache_dir  # bio.Database reads this module global at call time
    opener = OpenerDirector()
    if not mc.offline_only:
        context = ssl.create_default_context()
        if not mc.tls_verify:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        opener.add_handler(HTTPHandler())
        opener.add_handler(HTTPSHandler(context=context))
    bio.TileWorker.opener = opener
    bio.TileWorker.timeout = mc.tile_timeout_s
    return cache_dir


class _TkProxy:
    """Stand-in for the tkinter module inside tkmap.widget.

    tkmap.Tkmap builds a Frame with bg="systemHighlight", a colour name that
    exists on Windows and macOS but not on X11 (Raspberry Pi OS). Everything
    else is forwarded unchanged.
    """
    def __init__(self, real):
        self._real = real

        class Frame(real.Frame):
            def __init__(self, master=None, cnf={}, **kw):
                if kw.get("bg") == "systemHighlight":
                    kw["bg"] = "#3584e4"
                real.Frame.__init__(self, master, cnf, **kw)
        self.Frame = Frame

    def __getattr__(self, name):
        return getattr(self._real, name)


def _isolate_tile_images(widget):
    """GUI-002: give every tkmap canvas its own Tk image names (idempotent).

    Upstream names each tile image "{zoom}_{row}_{col}". Tk image names are
    global to the interpreter, so two canvases showing the same tile (the
    per-row mini maps at maximum zoom and a map window) share one image, and
    closing either deletes it for the other: the survivors turn grey and
    raise 'image "19_209986_90602" doesn't exist'. Here each tile image is
    prefixed with its canvas path, and Cache.clear() deletes only its own.
    """
    Tile, Cache = widget.Tile, widget.Cache
    if getattr(Tile, "_nampi_isolated", False):
        return
    Tile.TILE_CMD_CLEAR = "%(w)s delete %(t)s; catch {image delete %(n)s}"

    def create(self, tag, data):
        name = re.sub(r"\W", "_", self.w_name) + "_" + tag
        imgtk = Tile.tkcall("image", "create", "photo", name, "-data", data)
        _, row, col = tag.split("_")
        args = {"w": self.w_name, "n": imgtk, "r": row, "c": col, "t": tag}
        Tile.tkeval(Tile.TILE_CMD_CREATE % args)
        self._clear = Tile.TILE_CMD_CLEAR % args
        self._hide = Tile.TILE_CMD_HIDE % args
        self._show = Tile.TILE_CMD_SHOW % args
        self._imgtk = imgtk

    def clear(self):
        for tile in list(dict.values(self)):
            try:
                tile.clear()
            except Exception:
                pass
        self.store.clear()
        dict.clear(self)

    Tile.create = create
    Cache.clear = clear
    Tile._nampi_isolated = True


def make_canvas_class():
    """Return AmuMapCanvas, a tkmap.Tkmap with local persistence and hooks."""
    _, _, widget = _import_tkmap()
    _isolate_tile_images(widget)
    if not isinstance(widget.tkinter, _TkProxy):
        widget.tkinter = _TkProxy(tk)

    class AmuMapCanvas(widget.Tkmap):
        after_view_change = None  # callable, set by MapWindow

        def dump_location(self):
            return None  # upstream writes into site-packages; not wanted

        def load_location(self):
            return {}

        def on_mouse_wheel(self, event):
            widget.Tkmap.on_mouse_wheel(self, event)
            if self.after_view_change:
                self.after_idle(self.after_view_change)

        def zoom_by(self, delta):
            if self.mapmodel is None:
                return
            width, height = self.winfo_width(), self.winfo_height()
            self.on_mouse_wheel(types.SimpleNamespace(
                x=width // 2, y=height // 2,
                num=4 if delta > 0 else 5, delta=120 if delta > 0 else -120))

        def go_to(self, lat, lon, zoom=None):
            if self.mapmodel is None:
                return
            if zoom is not None and zoom != self.zoom:
                self.zoom = max(0, min(int(zoom), self.mapmodel.zoom_max))
                self._clear_queues()
                self.cache.hide()
                self.mapmodel.init(self)
                self._drawarea = ()
            self.latlon = [lat, lon]
            self.center()
            self._update_drawarea()

    return AmuMapCanvas


# ============================================================================
# Overlay (duck-typed canvas: create_oval/create_line/create_text/delete/...)
# ============================================================================

class MapOverlay:
    def __init__(self, canvas, marker_radius_px=9, heading_arrow_px=30):
        self.canvas = canvas
        self.radius = int(marker_radius_px)
        self.arrow = int(heading_arrow_px)

    def render(self, states: Dict[str, Any],
               eligible: Optional[Iterable[str]] = None) -> List[str]:
        """Redraw every marker; return node ids drawn.

        Items are recreated each pass. tkmap hides canvas items outside the
        viewport and never re-shows non-tile items, so reusing items would
        lose markers after a pan.
        """
        canvas = self.canvas
        canvas.delete(OVERLAY_TAG)
        allowed = None if eligible is None else set(eligible)
        drawn = []
        model = getattr(canvas, "mapmodel", None)
        if model is None:
            return drawn
        for node_id in sorted(states, key=lambda key: int(key)):
            state = states[node_id]
            if not state.marker_visible or state.latitude is None:
                continue
            if allowed is not None and node_id not in allowed:
                continue
            x, y = model.ll2xy(state.latitude, state.longitude, canvas.zoom)
            self._marker(state, x, y)
            drawn.append(node_id)
        if drawn:
            canvas.tag_raise(OVERLAY_TAG)
        return drawn

    def _marker(self, state, x, y):
        canvas, r = self.canvas, self.radius
        color = NODE_COLORS.get(state.node_id, FALLBACK_COLOR)
        tags = (OVERLAY_TAG, f"{OVERLAY_TAG}_{state.node_id}")
        recent = state.position_status == "RECENT_RX"
        if state.arrow_visible and state.true_heading_deg is not None:
            dx, dy = bearing_offset(state.true_heading_deg, self.arrow)
            canvas.create_line(x, y, x + dx, y + dy, width=3, fill=color,
                               arrow="last", tags=tags)
        if recent:
            canvas.create_oval(x - r, y - r, x + r, y + r, fill=color,
                               outline="white", width=2, tags=tags)
        else:
            canvas.create_oval(x - r, y - r, x + r, y + r, fill="",
                               outline=color, width=3, dash=(4, 3), tags=tags)
        age = state.position_rx_age_s
        text = state.label if recent else f"{state.label} LAST KNOWN"
        if age is not None:
            text += f" {age:.0f}s"
        canvas.create_text(x, y + r + 4, text=text, anchor="n", fill=color,
                           font=("DejaVu Sans", 9, "bold"), tags=tags)


# ============================================================================
# Window
# ============================================================================

class MapWindow:
    """Toplevel map. Construct on the Tk main thread; call close() to end."""

    def __init__(self, root, model, mc: MapConfig, trace=None):
        if tk is None:
            raise MapUnavailable("tkinter is not available in this Python")
        self.root, self.model, self.mc, self.trace = root, model, mc, trace
        self.closed = False
        self.refresh_id = None
        self.centered = False
        tile_model = make_tile_model(mc)  # raises MapUnavailable early
        configure_tile_io(mc)
        canvas_class = make_canvas_class()

        self.window = tk.Toplevel(root)
        # GUI-002 (Wayland/XWayland): a transient child of the main window is
        # mapped with focus by the compositor; an unparented Toplevel is not.
        try:
            self.window.transient(root)
        except Exception:
            pass
        try:
            self._build(tile_model, canvas_class)
        except BaseException:
            self.closed = True
            try:
                self.window.destroy()
            except Exception:
                pass
            raise

    def _build(self, tile_model, canvas_class):
        mc = self.mc
        self.window.title("Death Star - Base Station Map")
        self.window.geometry("1000x720")
        self.window.minsize(480, 360)
        self.window.protocol("WM_DELETE_WINDOW", self.close)

        bar = ttk.Frame(self.window, padding=6)
        bar.pack(side="top", fill="x")
        ttk.Button(bar, text="Zoom +", command=lambda: self.zoom(1)).pack(side="left", padx=2)
        ttk.Button(bar, text="Zoom -", command=lambda: self.zoom(-1)).pack(side="left", padx=2)
        ttk.Button(bar, text="Fit AMUs", command=self.fit).pack(side="left", padx=2)
        ttk.Button(bar, text="Home", command=self.home).pack(side="left", padx=2)
        ttk.Label(bar, text="Follow:").pack(side="left", padx=(12, 2))
        self.follow = tk.StringVar(value="None")
        self.follow_box = ttk.Combobox(
            bar, textvariable=self.follow, state="readonly", width=9,
            values=("None", "AMU-01", "AMU-02", "AMU-03", "AMU-04"))
        self.follow_box.pack(side="left")
        source = "CACHE ONLY" if mc.offline_only else "ONLINE + CACHE"
        ttk.Label(bar, text=f"Tiles: {mc.provider} | {source}").pack(side="right")

        self.canvas = canvas_class(self.window, width=900, height=560,
                                   highlightthickness=0, bg="#e8e8e8")
        self.overlay = MapOverlay(self.canvas, mc.marker_radius_px,
                                  mc.heading_arrow_px)  # before open(): see redraw()
        self.canvas.after_view_change = self.redraw
        self.status = ttk.Label(self.window, text="", justify="left",
                                padding=6, anchor="w")
        self.status.pack(side="bottom", fill="x")
        self.banner = tk.Label(self.window, text="", anchor="w", padx=8,
                               pady=4, bg="#ffe3a0")
        self.banner.pack(side="bottom", fill="x")
        self.canvas.pack(side="top", fill="both", expand=True)

        self.window.update_idletasks()
        self.canvas.open(tile_model, zoom=mc.initial_zoom,
                         location=[mc.initial_lat, mc.initial_lon])
        if self.canvas.tk.call("tk", "windowingsystem") == "x11":
            # Tk 8.6 on X11 reports the wheel as Button-4/5, not MouseWheel.
            self.canvas.bind("<Button-4>", self.canvas.on_mouse_wheel, add="+")
            self.canvas.bind("<Button-5>", self.canvas.on_mouse_wheel, add="+")
        self.canvas.bind("<B1-Motion>", self._user_pan, add="+")
        self.canvas.bind("<Configure>", self._configured, add="+")

        self.window.after(300, self._first_center)
        # GUI-002: a new Toplevel can open without input focus (X11/XWayland
        # on Raspberry Pi OS), so clicks and hover are ignored until Alt-Tab.
        self.window.after_idle(self._take_focus)
        self.window.after(250, self._take_focus)
        self.canvas.bind("<Button-1>", lambda e: self._take_focus(), add="+")
        self.refresh_id = self.window.after(mc.refresh_ms, self._tick)
        if self.trace:
            self.trace.event("MAP_WINDOW_OPENED", provider=mc.provider,
                             offline_only=mc.offline_only)

    def _take_focus(self):
        """Raise the map window and give it input focus (idempotent)."""
        if self.closed:
            return
        try:
            self.window.deiconify()
            self.window.lift()
            self.window.focus_force()
            self.canvas.focus_set()
            # Briefly topmost where the window manager supports it (X11);
            # Wayland ignores this and relies on transient() above.
            self.window.attributes("-topmost", True)
            self.window.after(150, lambda: self._clear_topmost())
        except Exception:
            pass

    def _clear_topmost(self):
        if not self.closed:
            try:
                self.window.attributes("-topmost", False)
            except Exception:
                pass

    # -- user actions -------------------------------------------------------

    def zoom(self, delta):
        self.canvas.zoom_by(delta)
        self.redraw()

    def home(self):
        self.follow.set("None")
        self.canvas.go_to(self.mc.initial_lat, self.mc.initial_lon,
                          self.mc.initial_zoom)
        self.redraw()

    def fit(self):
        points = [(s.latitude, s.longitude) for s in self._visible_states()]
        if not points:
            self.banner.configure(text="No AMU position to fit.")
            return
        lat = sum(p[0] for p in points) / len(points)
        lon = sum(p[1] for p in points) / len(points)
        zoom = fit_zoom(points, self.canvas.winfo_width(),
                        self.canvas.winfo_height(),
                        zoom_max=min(18, self.canvas.mapmodel.zoom_max),
                        project=self.canvas.mapmodel.ll2xy)
        self.canvas.go_to(lat, lon, zoom)
        self.redraw()

    def _user_pan(self, event=None):
        if self.follow.get() != "None":
            self.follow.set("None")  # dragging the map ends follow mode

    def _configured(self, event=None):
        if not self.centered and self.canvas.winfo_width() > 100:
            self._first_center()

    def _first_center(self):
        if self.closed or self.canvas.mapmodel is None:
            return
        if self.canvas.winfo_width() > 100:
            self.canvas.go_to(self.mc.initial_lat, self.mc.initial_lon)
            self.centered = True

    # -- data ---------------------------------------------------------------

    def _eligible(self):
        if self.mc.show_unassigned:
            return None
        return {key for key, status in self.model.assignment_status().items()
                if status == "ASSIGNED"}

    def _visible_states(self):
        eligible = self._eligible()
        states = self.model.map_snapshot()
        return [s for key, s in sorted(states.items(), key=lambda i: int(i[0]))
                if s.marker_visible and s.latitude is not None
                and (eligible is None or key in eligible)]

    # -- refresh ------------------------------------------------------------

    def redraw(self):
        # canvas.open() runs a Tk update(); queued clicks/wheel events can reach
        # here before _build has finished.
        if self.closed or getattr(self, "overlay", None) is None \
                or getattr(self, "follow", None) is None \
                or self.canvas.mapmodel is None:
            return
        states = self.model.map_snapshot()
        eligible = self._eligible()
        self.overlay.render(states, eligible)
        self._follow(states, eligible)
        self._status(states, eligible)

    def _follow(self, states, eligible):
        choice = self.follow.get()
        if choice == "None":
            return
        key = str(int(choice.split("-")[1]))
        state = states.get(key)
        if (state and state.marker_visible and state.latitude is not None
                and (eligible is None or key in eligible)):
            self.canvas.latlon = [state.latitude, state.longitude]
            self.canvas.center()
            self.canvas._update_drawarea()

    def _status(self, states, eligible):
        modes = {s.mode for s in states.values()}
        mode = next(iter(modes)) if len(modes) == 1 else "UNKNOWN"
        if mode == "LIVE":
            banner, color = "LIVE | positions are last RECEIVED, not GPS sample time", "#b9dfc1"
        elif mode == "REPLAY":
            banner, color = "REPLAY | not live telemetry", "#ffe3a0"
        else:
            banner, color = f"{mode} | AMU overlays hidden", "#f2b7b7"
        self.banner.configure(text=banner, bg=color)
        lines = []
        for key, state in sorted(states.items(), key=lambda i: int(i[0])):
            assigned = None if eligible is None else key in eligible
            if assigned is False:
                continue  # OI-10: unassigned traffic must not populate Patrol
            if state.position_status == "NOT_RECEIVED" and \
                    state.heading_status == "NOT_RECEIVED":
                continue
            lines.append(describe_state(state, assigned))
        self.status.configure(text="\n".join(lines) if lines
                              else "No AMU telemetry for the map yet.")

    def _tick(self):
        self.refresh_id = None
        if self.closed:
            return
        try:
            self.redraw()
        except Exception as error:  # a map fault must never reach telemetry
            if self.trace:
                self.trace.event("MAP_VIEW_ERROR", error=repr(error))
            self.banner.configure(text=f"MAP ERROR: {error}", bg="#f2b7b7")
        if not self.closed:
            self.refresh_id = self.window.after(self.mc.refresh_ms, self._tick)

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.refresh_id is not None:
            try:
                self.window.after_cancel(self.refresh_id)
            except Exception:
                pass
        try:
            self.canvas.destroy()  # stops tkmap tile workers and draw loop
        except Exception:
            pass
        try:
            self.window.destroy()
        except Exception:
            pass
        if self.trace:
            self.trace.event("MAP_WINDOW_CLOSED")
