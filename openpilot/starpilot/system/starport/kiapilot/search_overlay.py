"""Translucent on-screen touch QWERTY search overlay for KiaPilot (Onroad & Parked Home)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from openpilot.starpilot.system.starport.kiapilot.hud import HitRect, _font_role_or, _measure_text
from openpilot.starpilot.system.starport.kiapilot.state import SavedPlace
from openpilot.starpilot.system.starport.kiapilot.traffic_route import (
  PlaceCandidate,
  PlacesSearchWorker,
  SearchSnapshot,
  sanitize_search_query,
)

MAX_VISIBLE_RESULTS = 4
_KEYBOARD_ROWS: tuple[tuple[str, ...], ...] = (
  tuple("QWERTYUIOP"),
  tuple("ASDFGHJKL"),
  (*tuple("ZXCVBNM"), "BACKSPACE"),
  ("SPACE", "CLEAR", "GO"),
)


class SearchOverlay:
  """Translucent touch QWERTY keyboard + live autocomplete results fed by PlacesSearchWorker."""

  def __init__(
    self,
    width: float,
    height: float,
    *,
    worker: PlacesSearchWorker | None = None,
    on_select_destination: Callable[[SavedPlace | PlaceCandidate], Any] | None = None,
    max_chars: int = 128,
  ):
    self.width = float(width)
    self.height = float(height)
    self.worker = worker
    self._on_select_destination = on_select_destination
    self._max_chars = max(1, int(max_chars))
    self._open = False
    self._query = ""
    self._pressed: HitRect | None = None
    self._last_snapshot: SearchSnapshot = SearchSnapshot(query="", status="idle")
    self._hit_rects: list[HitRect] = []

  @property
  def is_open(self) -> bool:
    return self._open

  @property
  def query(self) -> str:
    return self._query

  def open(self) -> None:
    self._open = True
    self._pressed = None
    self._hit_rects = self.build_layout()

  def close(self) -> None:
    self._open = False
    self._pressed = None
    self._query = ""
    if self.worker is not None:
      self.worker.clear()

  def cancel_touch(self) -> None:
    self._pressed = None

  def _sync_worker_query(self) -> None:
    if self.worker is not None:
      self.worker.set_query(self._query)

  def _drain_resolved(self) -> SavedPlace | None:
    if self.worker is None:
      return None
    resolved = self.worker.take_resolved()
    if resolved is not None:
      if self._on_select_destination is not None:
        self._on_select_destination(resolved)
      self.close()
    return resolved

  def _poll_snapshot(self) -> SearchSnapshot:
    self._drain_resolved()
    if self.worker is not None:
      self._last_snapshot = self.worker.poll()
    else:
      self._last_snapshot = SearchSnapshot(query=self._query, status="idle")
    return self._last_snapshot

  def build_layout(self, results: tuple[PlaceCandidate, ...] | None = None) -> list[HitRect]:
    """Compute hit rects for close button, result cards, and QWERTY touch keys."""
    w, h = self.width, self.height
    rects: list[HitRect] = []

    panel_w = w * 0.68
    panel_h = h * 0.84
    px = (w - panel_w) / 2.0
    py = (h - panel_h) / 2.0
    pad = h * 0.024

    # Header Close button
    close_w = h * 0.115
    close_h = h * 0.062
    rects.append(HitRect(px + panel_w - pad - close_w, py + pad, close_w, close_h, "action:CLOSE", "Close"))

    # Live autocomplete results cards (up to 4)
    shown = (results if results is not None else self._last_snapshot.results)[:MAX_VISIBLE_RESULTS]
    res_y = py + pad + close_h + h * 0.018
    res_h = h * 0.066
    res_gap = h * 0.010
    for idx, candidate in enumerate(shown):
      ry = res_y + idx * (res_h + res_gap)
      rects.append(HitRect(px + pad, ry, panel_w - 2.0 * pad, res_h, f"result:{idx}", candidate))

    # QWERTY keyboard rows anchored at bottom of panel
    kb_h = panel_h * 0.44
    kb_y = py + panel_h - pad - kb_h
    kb_w = panel_w - 2.0 * pad
    row_gap = h * 0.010
    key_gap = w * 0.004
    row_h = (kb_h - 3.0 * row_gap) / 4.0

    # Row 0: QWERTYUIOP (10 keys)
    r0 = _KEYBOARD_ROWS[0]
    kw0 = (kb_w - (len(r0) - 1) * key_gap) / len(r0)
    for i, ch in enumerate(r0):
      rects.append(HitRect(px + pad + i * (kw0 + key_gap), kb_y, kw0, row_h, f"key:{ch}", ch))

    # Row 1: ASDFGHJKL (9 keys, centered)
    r1 = _KEYBOARD_ROWS[1]
    r1_w = len(r1) * kw0 + (len(r1) - 1) * key_gap
    r1_x = px + pad + (kb_w - r1_w) / 2.0
    r1_y = kb_y + row_h + row_gap
    for i, ch in enumerate(r1):
      rects.append(HitRect(r1_x + i * (kw0 + key_gap), r1_y, kw0, row_h, f"key:{ch}", ch))

    # Row 2: ZXCVBNM + BACKSPACE
    r2 = _KEYBOARD_ROWS[2]
    bs_w = kw0 * 1.65
    letters_count = len(r2) - 1
    r2_w = letters_count * kw0 + bs_w + letters_count * key_gap
    r2_x = px + pad + (kb_w - r2_w) / 2.0
    r2_y = kb_y + 2.0 * (row_h + row_gap)
    cur_x = r2_x
    for key in r2:
      kw = bs_w if key == "BACKSPACE" else kw0
      label = "DEL" if key == "BACKSPACE" else key
      rects.append(HitRect(cur_x, r2_y, kw, row_h, f"key:{key}", label))
      cur_x += kw + key_gap

    # Row 3: Space / Clear / Go
    r3_y = kb_y + 3.0 * (row_h + row_gap)
    clear_w = kb_w * 0.22
    go_w = kb_w * 0.22
    space_w = kb_w - clear_w - go_w - 2.0 * key_gap
    rects.append(HitRect(px + pad, r3_y, space_w, row_h, "key:SPACE", "Space"))
    rects.append(HitRect(px + pad + space_w + key_gap, r3_y, clear_w, row_h, "key:CLEAR", "Clear"))
    rects.append(HitRect(px + pad + space_w + clear_w + 2.0 * key_gap, r3_y, go_w, row_h, "key:GO", "Go"))

    return rects

  def _find_hit(self, x: float, y: float) -> HitRect | None:
    if not self._hit_rects:
      self._hit_rects = self.build_layout()
    for rect in self._hit_rects:
      if rect.contains(x, y):
        return rect
    return None

  def _activate(self, hit: HitRect) -> None:
    action = hit.action
    if action == "action:CLOSE":
      self.close()
      return
    if action == "key:BACKSPACE":
      self._query = self._query[:-1]
      self._sync_worker_query()
      return
    if action == "key:CLEAR":
      self._query = ""
      if self.worker is not None:
        self.worker.clear()
      return
    if action == "key:SPACE":
      if self._query and not self._query.endswith(" ") and len(self._query) < self._max_chars:
        self._query += " "
        self._sync_worker_query()
      return
    if action == "key:GO":
      snap = self._poll_snapshot()
      if snap.results:
        self._select_candidate(snap.results[0])
      else:
        self._sync_worker_query()
      return
    if action.startswith("key:"):
      ch = action.removeprefix("key:")
      if len(self._query) < self._max_chars:
        self._query = sanitize_search_query(self._query + ch, self._max_chars)
        self._sync_worker_query()
      return
    if action.startswith("result:") and isinstance(hit.payload, PlaceCandidate):
      self._select_candidate(hit.payload)

  def _select_candidate(self, candidate: PlaceCandidate) -> None:
    if self.worker is not None:
      self.worker.request_resolve(candidate)
      resolved = self.worker.take_resolved()
      if resolved is not None:
        if self._on_select_destination is not None:
          self._on_select_destination(resolved)
        self.close()
        return
      # Async resolve in flight; keep overlay open until take_resolved() delivers SavedPlace
      return
    if self._on_select_destination is not None:
      self._on_select_destination(candidate)
    self.close()

  def handle_touch(self, kind: str, x: float, y: float) -> bool:
    """Handle down/move/up/cancel touches while overlay is open."""
    if not self._open:
      return False
    if kind == "cancel":
      self._pressed = None
      return True
    if kind == "down":
      self._pressed = self._find_hit(x, y)
      return True
    if kind == "move":
      if self._pressed is not None and not self._pressed.contains(x, y):
        self._pressed = None
      return True
    if kind == "up":
      target = self._find_hit(x, y)
      pressed = self._pressed
      self._pressed = None
      if target is not None and (pressed is None or pressed.action == target.action):
        self._activate(target)
      return True
    return True

  def render(self, rl, fonts, font_role, snapshot=None) -> SearchSnapshot | None:
    """Draw translucent touch QWERTY overlay and live autocomplete cards when open."""
    if not self._open:
      return None
    search_snap = self._poll_snapshot()
    if not self._open:
      return search_snap

    w, h = self.width, self.height
    bold = _font_role_or(font_role, "BOLD", "MEDIUM", "BRAND")
    regular = _font_role_or(font_role, "REGULAR", "MEDIUM", "BOLD")

    # Translucent scrim + modal card
    rl.draw_rectangle(0, 0, int(w), int(h), rl.Color(4, 6, 12, 165))
    panel_w = w * 0.68
    panel_h = h * 0.84
    px = (w - panel_w) / 2.0
    py = (h - panel_h) / 2.0
    pad = h * 0.024
    panel_rect = rl.Rectangle(px, py, panel_w, panel_h)
    rl.draw_rectangle_rounded(panel_rect, 0.04, 16, rl.Color(11, 15, 24, 232))
    rl.draw_rectangle_rounded_lines_ex(panel_rect, 0.04, 16, 2.0, rl.Color(88, 196, 255, 130))

    # Search input box
    close_w = h * 0.115
    close_h = h * 0.062
    in_w = panel_w - 3.0 * pad - close_w
    in_rect = rl.Rectangle(px + pad, py + pad, in_w, close_h)
    rl.draw_rectangle_rounded(in_rect, 0.25, 10, rl.Color(20, 26, 38, 235))
    rl.draw_rectangle_rounded_lines_ex(in_rect, 0.25, 10, 1.5, rl.Color(88, 196, 255, 140))
    display_q = self._query if self._query else "Search destination..."
    q_col = rl.WHITE if self._query else rl.Color(147, 160, 180, 190)
    q_sz = max(20, int(h * 0.028))
    fonts.draw(display_q, bold, q_sz, px + pad + 18, py + pad + (close_h - q_sz) / 2.0, q_col)

    self._hit_rects = self.build_layout(search_snap.results)
    key_sz = max(18, int(h * 0.024))
    sub_sz = max(14, int(h * 0.018))

    for hit in self._hit_rects:
      rect = rl.Rectangle(hit.x, hit.y, hit.width, hit.height)
      if hit.action == "action:CLOSE":
        rl.draw_rectangle_rounded(rect, 0.25, 10, rl.Color(255, 59, 78, 52))
        rl.draw_rectangle_rounded_lines_ex(rect, 0.25, 10, 1.5, rl.Color(255, 59, 78, 150))
        tw = _measure_text(fonts, "Close", bold, key_sz)
        fonts.draw("Close", bold, key_sz, hit.x + (hit.width - tw) / 2.0, hit.y + (hit.height - key_sz) / 2.0, rl.WHITE)
      elif hit.action.startswith("result:") and isinstance(hit.payload, PlaceCandidate):
        cand = hit.payload
        rl.draw_rectangle_rounded(rect, 0.20, 10, rl.Color(20, 28, 42, 225))
        rl.draw_rectangle_rounded_lines_ex(rect, 0.20, 10, 1.2, rl.Color(88, 196, 255, 95))
        fonts.draw(cand.title, bold, max(17, int(h * 0.022)), hit.x + 18, hit.y + hit.height * 0.16, rl.WHITE)
        if cand.subtitle:
          fonts.draw(cand.subtitle, regular, sub_sz, hit.x + 18, hit.y + hit.height * 0.56, rl.Color(147, 160, 180, 220))
      else:
        is_go = hit.action == "key:GO"
        is_pressed = self._pressed is not None and self._pressed.action == hit.action
        if is_go:
          fill, border = rl.Color(28, 92, 132, 235), rl.Color(88, 196, 255, 200)
        elif is_pressed:
          fill, border = rl.Color(52, 74, 106, 235), rl.Color(88, 196, 255, 190)
        else:
          fill, border = rl.Color(24, 30, 44, 225), rl.Color(255, 255, 255, 34)
        rl.draw_rectangle_rounded(rect, 0.22, 8, fill)
        rl.draw_rectangle_rounded_lines_ex(rect, 0.22, 8, 1.2, border)
        label = str(hit.payload)
        tw = _measure_text(fonts, label, bold, key_sz)
        fonts.draw(label, bold, key_sz, hit.x + (hit.width - tw) / 2.0, hit.y + (hit.height - key_sz) / 2.0, rl.WHITE)

    return search_snap
