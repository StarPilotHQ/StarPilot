"""Touch-screen destination entry drawer (QWERTY keyboard + Google Places autocomplete) for StarPort."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import threading
import time
import uuid

QWERTY_ROWS: tuple[tuple[str, ...], ...] = (
  ("Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P"),
  ("A", "S", "D", "F", "G", "H", "J", "K", "L"),
  ("Z", "X", "C", "V", "B", "N", "M", "DEL"),
  ("CLEAR", "SPACE", "GO"),
)

AUTOCOMPLETE_DEBOUNCE_S = 0.45
MAX_QUERY_LEN = 64


@dataclass(frozen=True)
class TouchRect:
  x: float
  y: float
  w: float
  h: float
  action: str
  label: str = ""
  payload: object = None

  def contains(self, px: float, py: float) -> bool:
    return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h


class DestinationSearchOverlay:
  """Self-contained touch keyboard + Google Places autocomplete overlay for StarPort."""

  def __init__(self, *, owner_getter=None, proximity_getter=None, key_getter=None,
               autocomplete_fn=None, text_search_fn=None, details_fn=None, clock=time.monotonic):
    self._owner_getter = owner_getter
    self._proximity_getter = proximity_getter
    self._key_getter = key_getter
    self._autocomplete_fn = autocomplete_fn or self._default_autocomplete
    self._text_search_fn = text_search_fn or self._default_text_search
    self._details_fn = details_fn or self._default_details
    self._clock = clock

    self.is_open = False
    self.query = ""
    self.status_text = ""
    self.results: list[dict] = []
    self._session_token = ""
    self._last_edit_s = 0.0
    self._last_queried = ""
    self._lock = threading.Lock()
    self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kiapilot-places")
    self._http = None
    self._hit_rects: list[TouchRect] = []

  def open(self) -> None:
    with self._lock:
      self.is_open = True
      self.query = ""
      self.status_text = ""
      self.results = self._recent_places()
      self._session_token = str(uuid.uuid4())
      self._last_queried = ""
      self._last_edit_s = 0.0

  def close(self) -> None:
    with self._lock:
      self.is_open = False
      self.status_text = ""

  def _recent_places(self) -> list[dict]:
    owner = self._owner_getter() if self._owner_getter else None
    if owner is None:
      return []
    try:
      doc = owner.read_routing()
      recents = doc.get("recents", []) if isinstance(doc, dict) else []
      return [
        {"name": r.get("name", ""), "description": r.get("address", ""), "place": r}
        for r in recents[:3] if isinstance(r, dict) and r.get("name")
      ]
    except Exception:
      return []

  def _api_key(self) -> str:
    if self._key_getter is not None:
      return str(self._key_getter() or "").strip()
    owner = self._owner_getter() if self._owner_getter else None
    if owner is not None:
      try:
        doc = owner.read_routing()
        if isinstance(doc, dict):
          return str(doc.get("googleKey") or doc.get("token") or "").strip()
      except Exception:
        pass
    return ""

  def _proximity(self) -> tuple[float, float] | None:
    return self._proximity_getter() if self._proximity_getter else None

  def _get_http(self):
    if self._http is None:
      import requests
      self._http = requests.Session()
    return self._http

  def _default_autocomplete(self, key: str, query: str, session: str, proximity) -> list[dict]:
    from openpilot.starpilot.navigation import google_places
    from openpilot.starpilot.navigation.google_tiles import google_root
    budget = google_places.suggestions_budget(google_root())
    return google_places.autocomplete(self._get_http(), key, query, session, budget, proximity=proximity)

  def _default_text_search(self, key: str, query: str, proximity) -> list[dict]:
    from openpilot.starpilot.navigation import google_places
    from openpilot.starpilot.navigation.google_tiles import google_root
    budget = google_places.places_budget(google_root())
    return google_places.text_search(self._get_http(), key, query, budget, proximity=proximity, limit=3)

  def _default_details(self, key: str, place_id: str, session: str) -> dict | None:
    from openpilot.starpilot.navigation import google_places
    from openpilot.starpilot.navigation.google_tiles import google_root
    if hasattr(google_places, "place_details"):
      budget = google_places.suggestions_budget(google_root())
      return google_places.place_details(self._get_http(), key, place_id, session, budget)
    return None

  def poll(self) -> None:
    """Trigger debounced Google Places autocomplete when the user pauses typing."""
    with self._lock:
      if not self.is_open:
        return
      q = self.query.strip()
      if len(q) < 3 or q == self._last_queried:
        return
      if self._clock() - self._last_edit_s < AUTOCOMPLETE_DEBOUNCE_S:
        return
      self._last_queried = q
      session = self._session_token
      self.status_text = "Searching..."

    key = self._api_key()
    if not key:
      with self._lock:
        self.status_text = "No Google Places key configured"
      return
    proximity = self._proximity()
    self._executor.submit(self._run_autocomplete, key, q, session, proximity)

  def _run_autocomplete(self, key: str, query: str, session: str, proximity) -> None:
    try:
      rows = self._autocomplete_fn(key, query, session, proximity)
      with self._lock:
        if self.query.strip() == query:
          self.results = rows[:3]
          self.status_text = "" if rows else "No matches"
    except Exception:
      with self._lock:
        if self.query.strip() == query:
          self.status_text = "Lookup unavailable"

  def _select_place_dict(self, place: dict) -> bool:
    owner = self._owner_getter() if self._owner_getter else None
    if owner is None:
      self.close()
      return True
    try:
      doc = owner.read_routing()
      revision = doc["revision"]
      owner.select(place, revision, lambda: True)
      self.close()
      return True
    except Exception:
      with self._lock:
        self.status_text = "Could not start navigation"
      return False

  def _submit_text_search(self) -> None:
    q = self.query.strip()
    if not q:
      return
    key = self._api_key()
    if not key:
      with self._lock:
        self.status_text = "No Google Places key configured"
      return
    with self._lock:
      self.status_text = "Routing..."
    proximity = self._proximity()
    self._executor.submit(self._run_text_search, key, q, proximity)

  def _run_text_search(self, key: str, query: str, proximity) -> None:
    try:
      places = self._text_search_fn(key, query, proximity)
      if places:
        self._select_place_dict(places[0])
      else:
        with self._lock:
          self.status_text = "Destination not found"
    except Exception:
      with self._lock:
        self.status_text = "Search failed"

  def _pick_result(self, row: dict) -> None:
    if isinstance(row.get("place"), dict):
      self._select_place_dict(row["place"])
      return
    if "latitude" in row and "longitude" in row:
      self._select_place_dict(row)
      return
    place_id = row.get("id")
    key = self._api_key()
    if place_id and key:
      session = self._session_token
      name = row.get("name", "")
      with self._lock:
        self.status_text = "Loading route..."
      self._executor.submit(self._run_place_details, key, place_id, name, session)
    elif row.get("name"):
      with self._lock:
        self.query = str(row["name"])
      self._submit_text_search()

  def _run_place_details(self, key: str, place_id: str, name: str, session: str) -> None:
    try:
      details = self._details_fn(key, place_id, session)
      if details and "latitude" in details and "longitude" in details:
        place = {"name": name or details.get("address", "Destination"), **details}
        self._select_place_dict(place)
        return
    except Exception:
      pass
    self._run_text_search(key, name, self._proximity())

  def build_layout(self, width: float, height: float) -> list[TouchRect]:
    """Compute proportional touch rectangles for the 8:3 StarPort canvas."""
    mx, my = width * 0.015, height * 0.024
    bx, by, bw, bh = mx, my, width - 2 * mx, height - 2 * my
    pad_x, pad_y = bw * 0.022, bh * 0.032
    inner_x, inner_w = bx + pad_x, bw - 2 * pad_x

    rects: list[TouchRect] = []
    # Top bar: Cancel button on right
    header_h = bh * 0.13
    cancel_w = inner_w * 0.12
    rects.append(TouchRect(inner_x + inner_w - cancel_w, by + pad_y, cancel_w, header_h, "cancel", "Cancel"))

    # Results row (up to 3 cards)
    res_y = by + pad_y + header_h + bh * 0.028
    res_h = bh * 0.15
    gap = inner_w * 0.012
    card_w = (inner_w - 2 * gap) / 3.0
    with self._lock:
      rows = list(self.results[:3])
    for idx, row in enumerate(rows):
      rects.append(TouchRect(inner_x + idx * (card_w + gap), res_y, card_w, res_h, "result", row.get("name", ""), row))

    # QWERTY keyboard (4 rows filling bottom ~56% of drawer)
    kbd_top = res_y + res_h + bh * 0.035
    kbd_h = (by + bh - pad_y) - kbd_top
    row_gap = bh * 0.020
    key_h = (kbd_h - 3 * row_gap) / 4.0
    key_gap = inner_w * 0.008

    for r_idx, row_keys in enumerate(QWERTY_ROWS):
      ry = kbd_top + r_idx * (key_h + row_gap)
      weights = []
      for k in row_keys:
        if k == "SPACE":
          weights.append(4.6)
        elif k in ("DEL", "CLEAR", "GO"):
          weights.append(1.75)
        else:
          weights.append(1.0)
      total_units = sum(weights)
      unit_w = min(inner_w * 0.088, (inner_w - key_gap * (len(row_keys) - 1)) / total_units)
      row_w = total_units * unit_w + key_gap * (len(row_keys) - 1)
      cx = inner_x + (inner_w - row_w) / 2.0
      for k, weight in zip(row_keys, weights, strict=True):
        kw = weight * unit_w
        lbl = "Del" if k == "DEL" else "Clear" if k == "CLEAR" else "Space" if k == "SPACE" else "Navigate" if k == "GO" else k
        rects.append(TouchRect(cx, ry, kw, key_h, f"key:{k}", lbl))
        cx += kw + key_gap

    self._hit_rects = rects
    return rects

  def handle_touch(self, kind: str, x: float, y: float, width: float, height: float) -> bool:
    """Handle touch event; returns True if the overlay consumed it."""
    if not self.is_open:
      return False
    if kind != "up":
      return True
    rects = self._hit_rects or self.build_layout(width, height)
    for rect in rects:
      if rect.contains(x, y):
        if rect.action == "cancel":
          self.close()
        elif rect.action == "result" and isinstance(rect.payload, dict):
          self._pick_result(rect.payload)
        elif rect.action.startswith("key:"):
          self._press_key(rect.action.removeprefix("key:"))
        return True
    return True

  def _press_key(self, key: str) -> None:
    if key == "GO":
      self._submit_text_search()
      return
    with self._lock:
      if key == "DEL":
        self.query = self.query[:-1]
      elif key == "CLEAR":
        self.query = ""
        self.results = self._recent_places()
        self.status_text = ""
      elif key == "SPACE":
        if len(self.query) < MAX_QUERY_LEN:
          self.query += " "
      elif len(self.query) < MAX_QUERY_LEN:
        self.query += key
      self._last_edit_s = self._clock()

  def render(self, rl, fonts, font_role, width: float, height: float) -> None:
    if not self.is_open:
      return
    self.poll()
    rects = self.build_layout(width, height)
    mx, my = width * 0.015, height * 0.024
    bx, by, bw, bh = mx, my, width - 2 * mx, height - 2 * my
    pad_x, pad_y = bw * 0.022, bh * 0.032
    inner_x, inner_w = bx + pad_x, bw - 2 * pad_x

    # Backdrop panel
    panel = rl.Rectangle(bx, by, bw, bh)
    rl.draw_rectangle_rounded(panel, 0.04, 16, rl.Color(9, 12, 20, 244))
    rl.draw_rectangle_rounded_lines_ex(panel, 0.04, 16, 2.5, rl.Color(88, 196, 255, 130))

    # Input bar
    header_h = bh * 0.13
    cancel_w = inner_w * 0.12
    input_rect = rl.Rectangle(inner_x, by + pad_y, inner_w - cancel_w - inner_w * 0.014, header_h)
    rl.draw_rectangle_rounded(input_rect, 0.18, 12, rl.Color(24, 30, 44, 240))
    rl.draw_rectangle_rounded_lines_ex(input_rect, 0.18, 12, 2.0, rl.Color(88, 196, 255, 150))
    with self._lock:
      display_q = self.query if self.query else "Search destination or address..."
      q_color = rl.Color(244, 247, 251, 255) if self.query else rl.Color(147, 160, 180, 220)
      status = self.status_text
    fonts.draw(display_q, font_role.MEDIUM, max(24, int(height * 0.032)), input_rect.x + 24, input_rect.y + header_h * 0.30, q_color)
    if status:
      fonts.draw(status, font_role.REGULAR, max(18, int(height * 0.022)),
                 input_rect.x + input_rect.width - 280, input_rect.y + header_h * 0.35, rl.Color(88, 196, 255, 220))

    # Draw interactive rects
    for rect in rects:
      r = rl.Rectangle(rect.x, rect.y, rect.w, rect.h)
      if rect.action == "cancel":
        rl.draw_rectangle_rounded(r, 0.18, 10, rl.Color(34, 40, 56, 235))
        fonts.draw(rect.label, font_role.BOLD, max(22, int(height * 0.026)), r.x + r.width * 0.24, r.y + r.height * 0.32, rl.WHITE)
      elif rect.action == "result":
        rl.draw_rectangle_rounded(r, 0.16, 10, rl.Color(20, 26, 40, 235))
        rl.draw_rectangle_rounded_lines_ex(r, 0.16, 10, 1.5, rl.Color(88, 196, 255, 95))
        title = str(rect.label)[:28]
        sub = str((rect.payload or {}).get("description", ""))[:36] if isinstance(rect.payload, dict) else ""
        fonts.draw(title, font_role.BOLD, max(20, int(height * 0.025)), r.x + 18, r.y + r.height * 0.18, rl.WHITE)
        if sub:
          fonts.draw(sub, font_role.REGULAR, max(16, int(height * 0.020)), r.x + 18, r.y + r.height * 0.56, rl.Color(147, 160, 180, 230))
      elif rect.action == "key:GO":
        rl.draw_rectangle_rounded(r, 0.18, 10, rl.Color(26, 98, 56, 240))
        rl.draw_rectangle_rounded_lines_ex(r, 0.18, 10, 1.8, rl.Color(46, 232, 108, 180))
        fonts.draw(rect.label, font_role.BOLD, max(20, int(height * 0.025)), r.x + r.width * 0.18, r.y + r.height * 0.30, rl.Color(217, 255, 229, 255))
      else:
        rl.draw_rectangle_rounded(r, 0.18, 10, rl.Color(28, 34, 48, 235))
        rl.draw_rectangle_rounded_lines_ex(r, 0.18, 10, 1.2, rl.Color(255, 255, 255, 36))
        fsize = max(20, int(height * (0.024 if len(rect.label) > 1 else 0.030)))
        tw = fonts.measure(rect.label, font_role.BOLD, fsize).width
        fonts.draw(rect.label, font_role.BOLD, fsize, r.x + (r.width - tw) / 2, r.y + (r.height - fsize) / 2, rl.WHITE)

  def close_resources(self) -> None:
    self._executor.shutdown(wait=False)
    try:
      self._http.close()
    except Exception:
      pass
