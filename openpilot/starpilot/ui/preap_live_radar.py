"""Live Radar screen: NAP's full-screen live view of the Tesla pre-AP Bosch radar (RadarMonitorDialog).

Port of NAP naponsp-alpha-prebuilt selfdrive/ui/radar/radar_view.py: a bird's-eye plot with range rings and the
alignment area, the radar's state, lamp, reject and car-config chips, and the tracks table (ID / dRel / yRel / vRel),
with Close and Align (show only the alignment area). Read-only: it subscribes to `can` and `radarTracks` while open and
never sends anything; openpilot keeps running. Unlike NAP no VIN is decoded or shown (see preap_live_radar_data.py).

The raylib widget is built lazily (`create_live_radar_screen`) so the drawing math imports anywhere.
"""
from __future__ import annotations

import math
import time

from openpilot.system.ui.lib.multilang import tr_noop
from openpilot.starpilot.ui.preap_live_radar_data import (ADDRS, ALIGN_D_MAX, ALIGN_D_MIN, ALIGN_Y_MAX, OK_STATES, STALE_S,
                                                           WARN_STATES, LiveRadarMonitor, LiveRadarStatus)

TITLE = tr_noop("Live Radar")
SUBTITLE = tr_noop("Read-only. openpilot keeps running.")
ALIGN, ALL_TRACKS, ALIGN_AREA = tr_noop("Align"), tr_noop("All tracks"), tr_noop("Alignment area")
NO_TRACKS_TEXT, NO_ALIGN_TRACKS = tr_noop("No radar tracks"), tr_noop("No tracks in the alignment area")
REJECTS, CAR_CONFIG, LAMPS, DATA = tr_noop("Rejects"), tr_noop("Car config"), tr_noop("Lamps"), tr_noop("Data")
HW_FAULT, DIRTY, POSITION, TRACKS, AGE = (tr_noop("HW fault"), tr_noop("Sensor dirty"), tr_noop("Position"),
                                          tr_noop("Tracks"), tr_noop("Age"))
CLOSE = "Close"

RANGE_M = 120.0
LATERAL_M = 8.0
RANGE_RINGS_M = (20.0, 40.0, 60.0, 80.0)
TABLE_ROWS = 14


def plot_point(rect, d_rel: float, y_rel: float) -> tuple[float, float]:
  """Car at the bottom center, range up, left (+yRel) to the left; out-of-range values are clamped to the edge."""
  d = max(0.0, min(RANGE_M, d_rel))
  y = max(-LATERAL_M, min(LATERAL_M, y_rel))
  return rect.x + rect.width * (0.5 - y / (2 * LATERAL_M)), rect.y + rect.height * (1.0 - d / RANGE_M)


def ring_points(rect, r_m: float, n: int = 64) -> list[tuple[float, float]]:
  """A half circle of r_m meters around the car, in the plot's own scale (ellipse when the axes differ)."""
  cx, cy = plot_point(rect, 0.0, 0.0)
  rx, ry = rect.width * r_m / (2 * LATERAL_M), rect.height * r_m / RANGE_M
  return [(cx + rx * math.cos(math.pi * i / n), cy - ry * math.sin(math.pi * i / n)) for i in range(n + 1)]


def visible_tracks(status: LiveRadarStatus, align_only: bool):
  tracks = status.align_tracks() if align_only else status.tracks
  return tuple(sorted(tracks, key=lambda t: t.d_rel))


def track_cells(track) -> tuple[str, str, str, str]:
  return str(track.track_id), f"{track.d_rel:.1f}", f"{track.y_rel:+.2f}", f"{track.v_rel:+.2f}"


def age_text(age_s: float | None) -> str:
  if age_s is None:
    return "-"
  return f"{age_s:.1f} s" if age_s < 10 else f"{age_s:.0f} s"


def chip_rows(status: LiveRadarStatus, tr=lambda s: s) -> list[tuple[str, list[tuple[str, str]]]]:
  """(row label, [(chip text, level)]) with level "ok", "warn", "bad" or "off"."""
  def flag(text, on, level="bad"):
    return tr(text), level if on else "off"
  rejects = set(status.rejects)
  config = [("4WD" if status.awd else "2WD" if status.awd is False else "-", "off"),
            (f"{tr(POSITION)} {'-' if status.position is None else status.position}", "off"),
            (f"EPAS {'-' if status.epas_type is None else status.epas_type}", "off")]
  stale = status.tracks_age_s is None or status.tracks_age_s > STALE_S
  return [
    (tr(LAMPS), [flag(HW_FAULT, status.hw_fail), flag("SGU fault", status.sgu_fail, "warn"), flag(DIRTY, status.dirty, "warn")]),
    (tr(REJECTS), [(short, "bad" if short in rejects else "off") for short in ("VIN", "XWD", "POS", "RACK")]),
    (tr(CAR_CONFIG), config),
    (tr(DATA), [(f"{tr(TRACKS)} {len(status.tracks)}", "off"),
                (f"{tr(AGE)} {age_text(status.tracks_age_s)}", "warn" if stale else "off")]),
  ]


def state_level(state: str) -> str:
  return "ok" if state in OK_STATES else "warn" if state in WARN_STATES else "bad"


class LiveRadarFeed:
  """The screen's subscriptions, open only while it is shown. Never publishes."""

  def __init__(self, monitor: LiveRadarMonitor | None = None, monotonic=time.monotonic):
    self.monitor = monitor or LiveRadarMonitor()
    self._monotonic = monotonic
    self._can = None
    self._tracks = None

  def open(self) -> None:
    from openpilot.cereal import messaging
    self._can = messaging.sub_sock("can", conflate=False)
    self._tracks = messaging.sub_sock("radarTracks", conflate=True)

  def close(self) -> None:
    self._can = self._tracks = None

  def poll(self) -> LiveRadarStatus:
    if self._can is None:
      return self.monitor.status
    from openpilot.cereal import messaging
    frames = [(c.address, c.dat, c.src) for msg in messaging.drain_sock(self._can) for c in msg.can
              if c.address in ADDRS]
    tracks = messaging.recv_sock(self._tracks)
    return self.monitor.update(self._monotonic(), frames, tracks.radarTracks if tracks is not None else None)


def create_live_radar_screen(feed: LiveRadarFeed | None = None):
  from openpilot.starpilot.ui.raylib import rl
  from openpilot.starpilot.ui import shape
  from openpilot.system.ui.lib.application import FontWeight, gui_app
  from openpilot.system.ui.lib.multilang import tr
  from openpilot.system.ui.lib.text_measure import measure_text_cached
  from openpilot.system.ui.widgets import Widget
  from openpilot.system.ui.widgets.button import Button, ButtonStyle

  BG = rl.Color(0, 0, 0, 255)
  PLOT_BG = rl.Color(8, 10, 14, 255)
  BORDER = rl.Color(255, 255, 255, 70)
  TEXT = rl.Color(236, 236, 236, 255)
  MUTED = rl.Color(150, 150, 150, 255)
  CHIP_FILL = rl.Color(45, 45, 45, 255)
  LEVEL = {"ok": rl.Color(70, 200, 120, 255), "warn": rl.Color(230, 170, 50, 255), "bad": rl.Color(226, 60, 50, 255),
           "off": rl.Color(128, 128, 128, 255)}
  RINGS = (rl.Color(72, 210, 160, 200), rl.Color(230, 190, 70, 200), rl.Color(235, 115, 95, 200), rl.Color(180, 120, 230, 200))
  ALIGN_FILL, ALIGN_LINE = rl.Color(70, 91, 234, 40), rl.Color(70, 91, 234, 170)
  TRACK, COAST, CLOSEST = rl.Color(90, 200, 255, 230), rl.Color(170, 170, 170, 200), rl.Color(128, 216, 166, 255)
  PAD, BUTTON_H = 40, 110

  class LiveRadarScreen(Widget):
    def __init__(self):
      super().__init__()
      self.feed = feed or LiveRadarFeed()
      self.align_only = False
      self._close = Button(lambda: tr(CLOSE), self._on_close)
      self._align = Button(lambda: tr(ALIGN), self._toggle_align)

    def show_event(self):
      super().show_event()
      self.feed.open()

    def hide_event(self):
      self.feed.close()
      super().hide_event()

    def _on_close(self):
      gui_app.pop_widget()

    def _toggle_align(self):
      self.align_only = not self.align_only

    def _text(self, text, x, y, size, color, weight=FontWeight.NORMAL):
      rl.draw_text_ex(gui_app.font(weight), text, rl.Vector2(x, y), size, 0, color)

    def _width(self, text, size, weight=FontWeight.NORMAL):
      return measure_text_cached(gui_app.font(weight), text, size).x

    def _chip_w(self, text, size):
      return self._width(text, size, FontWeight.BOLD) + 28

    def _chip(self, x, y, text, level, size):
      color = LEVEL[level]
      w, h = self._chip_w(text, size), size + 14
      rect = rl.Rectangle(x, y, w, h)
      shape.draw_round_fill(rect, CHIP_FILL if level == "off" else rl.Color(color.r, color.g, color.b, 48), shape.PILL)
      shape.draw_round_stroke(rect, color, 2, shape.PILL)
      self._text(text, x + 14, y + 7, size, color if level != "off" else MUTED, FontWeight.BOLD)
      return w, h

    def _plot(self, rect, status, tracks):
      shape.draw_round_fill(rect, PLOT_BG)
      shape.draw_round_stroke(rect, BORDER, 2)
      rl.begin_scissor_mode(int(rect.x) + 2, int(rect.y) + 2, max(1, int(rect.width) - 4), max(1, int(rect.height) - 4))
      left, bottom = plot_point(rect, ALIGN_D_MIN, ALIGN_Y_MAX)
      right, top = plot_point(rect, ALIGN_D_MAX, -ALIGN_Y_MAX)
      box = rl.Rectangle(left, top, right - left, bottom - top)
      rl.draw_rectangle_rec(box, ALIGN_FILL)
      rl.draw_rectangle_lines_ex(box, 2, ALIGN_LINE)
      for r_m, color in zip(RANGE_RINGS_M, RINGS, strict=True):
        points = ring_points(rect, r_m)
        for a, b in zip(points, points[1:], strict=False):
          rl.draw_line_ex(rl.Vector2(*a), rl.Vector2(*b), 2.5, color)
        lx, ly = plot_point(rect, r_m, 0.0)
        self._text(f"{int(r_m)} m", lx + 8, ly - 26, 22, color)
      car_x, car_y = plot_point(rect, 0.0, 0.0)
      rl.draw_rectangle(int(car_x - 8), int(car_y - 20), 16, 20, TEXT)
      closest = status.closest(tracks)
      for t in tracks:
        x, y = plot_point(rect, t.d_rel, t.y_rel)
        rl.draw_circle(int(x), int(y), 9 if t is closest else 6, CLOSEST if t is closest else TRACK if t.measured else COAST)
      rl.end_scissor_mode()

    def _table(self, x, y, w, bottom, tracks):
      size = 34
      cols = (x, x + w * 0.22, x + w * 0.46, x + w * 0.72)
      for cx, head in zip(cols, ("ID", "dRel", "yRel", "vRel"), strict=True):
        self._text(head, cx, y, size, MUTED, FontWeight.MEDIUM)
      y += size + 18
      if not tracks:
        self._text(tr(NO_ALIGN_TRACKS if self.align_only else NO_TRACKS_TEXT), x, y, size, MUTED)
        return
      for t in tracks[:TABLE_ROWS]:
        if y + size > bottom:
          break
        for cx, cell in zip(cols, track_cells(t), strict=True):
          self._text(cell, cx, y, size, TEXT if t.measured else MUTED)
        y += size + 10

    def _render(self, rect):
      status = self.feed.poll()
      tracks = visible_tracks(status, self.align_only)
      rl.draw_rectangle_rec(rect, BG)
      x0, y0 = rect.x + PAD, rect.y + PAD
      title = tr(TITLE)
      self._text(title, x0, y0, 64, TEXT, FontWeight.BOLD)
      tx = x0 + self._width(title, 64, FontWeight.BOLD) + 30
      self._chip(tx, y0 + 6, tr(status.state), state_level(status.state), 40)
      mode = tr(ALIGN_AREA) if self.align_only else tr(ALL_TRACKS)
      mode_w = self._width(mode, 34, FontWeight.BOLD) + 28
      self._chip(rect.x + rect.width - PAD - mode_w, y0 + 10, mode, "ok" if self.align_only else "off", 34)
      self._text(tr(SUBTITLE), x0, y0 + 82, 32, MUTED)

      body_y = y0 + 140
      footer_y = rect.y + rect.height - PAD - BUTTON_H
      body_h = footer_y - 24 - body_y
      plot_w = min(rect.width * 0.34, body_h * 0.9)
      self._plot(rl.Rectangle(x0, body_y, plot_w, body_h), status, tracks)

      table_w = rect.width * 0.27
      table_x = rect.x + rect.width - PAD - table_w
      cx = x0 + plot_w + 50
      cy = body_y
      for label, chips in chip_rows(status, tr):
        self._text(label, cx, cy, 30, MUTED, FontWeight.MEDIUM)
        cy += 44
        x = cx
        for text, level in chips:
          if x > cx and x + self._chip_w(text, 32) > table_x - 30:
            x, cy = cx, cy + 60
          w, _ = self._chip(x, cy, text, level, 32)
          x += w + 14
        cy += 46 + 34
      self._table(table_x, body_y, table_w, footer_y - 24, tracks)

      self._close.render(rl.Rectangle(x0, footer_y, 360, BUTTON_H))
      self._align.set_button_style(ButtonStyle.PRIMARY if self.align_only else ButtonStyle.NORMAL)
      self._align.render(rl.Rectangle(x0 + 400, footer_y, 360, BUTTON_H))
      return None

  return LiveRadarScreen()

