"""Independently refreshed car widgets over a live camera and model pass."""
from __future__ import annotations

import math
import time

import numpy as np

from openpilot.starpilot.ui.render_target import load_identity, modelview_transform

INTERVAL = {"nav_map": .095, "clock": .25, "weather": .5, "now_playing": .095, "nav_card": .095}
MAX_PIXELS = 350_000
CONTENT_MAX_AGE = 2.  # s: a widget kept by what it shows still redraws this often


class RetainedUI:
  def __init__(self, readback, layout):
    self.readback = readback
    self.rl = readback.rl
    self.layout = layout
    self.cache = {}
    self.hits = {}
    self.planes = {}
    self._cover = None
    self._capturing_card = False
    self._card_background = None
    self.document = None
    self.camera_view = None
    self.enabled = False
    self.busy = False
    self.last_draw = 0.
    self.next_widgets = 0.
    self.camera_pass = False
    self.load = None  # render_profile.RenderLoad: per-widget CPU for the drive log

  def begin(self, started, now):
    document = self.layout.customization
    self.enabled = bool(started and document and not self.readback.broken)
    if not self.enabled or self.document is not document or now - self.last_draw > .25:
      self.cache.clear()
      self.next_widgets = 0.
    camera = getattr(self.layout, 'camera_stream', None)
    self.camera_pass = self.enabled and camera is not None and now < self.next_widgets
    if not self.camera_pass:
      self.next_widgets = now + INTERVAL['nav_map'] if self.enabled and camera is not None else 0.
    self.document = document
    self.last_draw = now
    if self.layout.map is not None:
      self.layout.map.canvas_budget_s = .003 if self.enabled and self.busy else .008

  def finish(self, seconds):
    composer = getattr(self.readback, 'compositor', None)
    if composer is not None and not self.readback.broken:
      for key in composer.promoted:
        self.planes[key] = self.planes.get(key, 0) + 1
    if seconds > .045:
      self.busy = True
    elif seconds < .032:
      self.busy = False

  def plane_stats(self):
    counts, self.planes = self.planes, {}
    return counts

  def _reuse(self, key, expiry):
    if self.camera_pass and key in ('nav_map', 'clock', 'weather', 'now_playing'):
      expiry += .050
    return self.last_draw < expiry

  def map_retained(self):
    cached = self.cache.get('nav_map')
    return self.enabled and self.document is self.layout.customization and cached is not None and self._reuse('nav_map', cached[1])

  def _position(self, rect):
    from openpilot.starpilot.system.starport.display_engine import SCISSOR
    sx, sy, dx, dy = modelview_transform()
    x, y = round(rect.x * sx + dx), round(rect.y * sy + dy)
    w, h = round(rect.width * sx), round(rect.height * sy)
    clip = SCISSOR[0]
    if clip and (x < clip.x or y < clip.y or x + w > clip.x + clip.width or y + h > clip.y + clip.height):
      return None
    return (x, y, w, h) if w >= 2 and h >= 2 else None

  def camera_drawn(self):
    """The camera has its plane: the one held back for it can take a picture."""
    composer = getattr(self.readback, 'compositor', None)
    if composer is not None:
      composer.camera_pending = False

  def plan_pips(self, placements, sides):
    from openpilot.starpilot.system.starport.display_engine import Rect
    if not self.enabled:
      return
    height, width = self.readback._screen.shape[:2]
    for side in sides:
      if (position := self._position(placements[side])) is not None:
        x, y, w, h = position
        if x >= 0 and y >= 0 and x + w <= width and y + h <= height:
          self.readback.compositor.pip_targets[f'pip_{side}'] = Rect(*position)

  def picture(self, key, pixels, rect):
    position = self._position(rect)
    return self.enabled and position is not None and self.readback.overlay(key, pixels, position)

  def cover(self, rect, radius, opacity, artwork, tint):
    url, data = artwork
    position = self._position(rect)
    if not self.enabled or not url or data is None or position is None:
      return False
    w, h, raw = data
    height = round(w * rect.height / rect.width)
    if w != h or height < 2 or height > h or len(raw) != w * h * 4:
      return False
    key = (url, w, height, radius, rect.width, opacity, tint)
    if self._cover is None or self._cover[0] != key or self._cover[1] is not raw:
      top = (h - height) // 2
      src = np.frombuffer(raw, np.uint8).reshape(h, w, 4)[top:top + height]
      pixels = np.empty_like(src)
      alpha = np.rint(src[..., 3] * opacity).astype(np.uint8)
      r = min(height / 2, radius * w / rect.width)
      y, x = np.ogrid[:height, :w]
      dy = np.maximum(0., r - np.minimum(y + .5, height - .5 - y))
      dx = np.maximum(0., r - np.minimum(x + .5, w - .5 - x))
      alpha[dx * dx + dy * dy > r * r] = 0
      pixels[..., 3] = alpha
      pixels[..., :3] = (src[..., :3].astype(np.uint32) * tint * alpha[..., None] + 32512) // 65025
      self._cover = key, raw, pixels
    if self._capturing_card:
      self._card_background = self._cover[2], position
      return True
    return self.readback.overlay('album', self._cover[2], position, immutable=True)

  def stats(self):
    hits, self.hits = self.hits, {}
    return hits

  def _draw_widget(self, draw):
    from openpilot.starpilot.system.starport.display_engine import SCISSOR
    parent = SCISSOR[0]
    try:
      draw()
    finally:
      if SCISSOR[0] != parent:
        if parent is None:
          self.rl.end_scissor_mode()
        else:
          begin = getattr(self.rl, '_orig_begin_scissor_mode', self.rl.begin_scissor_mode)
          begin(parent.x, parent.y, parent.width, parent.height)

  def draw(self, key, state, draw, pending=False):
    if self.load is None:
      self._draw(key, state, draw, pending)
      return
    began = time.thread_time()
    try:
      self._draw(key, state, draw, pending)
    finally:
      self.load.add("w_" + key, began)

  def _draw(self, key, state, draw, pending):
    if not self.enabled or self.document is None or key not in INTERVAL:
      draw()
      return
    if self.camera_view != state.appearance.camera_view:
      self.camera_view = state.appearance.camera_view
      self.cache.clear()
    placed = self.document['widgets'].get(key)
    if pending or not placed or not placed['enabled'] or state.alert.size != 'none' or state.reverse_driver_camera:
      self.cache.pop(key, None)
      self._draw_widget(draw)
      return
    bounds = self._bounds(key, placed, state)
    if bounds is None:
      self.cache.pop(key, None)
      self._draw_widget(draw)
      return
    content = self.layout.onroad.navigation.content_key(state) if key == 'nav_card' else None
    self._layer(key, bounds, self.last_draw, INTERVAL[key], draw, content)

  def _bounds(self, key, placed, state):
    view = self.layout.onroad
    if key == 'nav_card':
      if state.navigation is None or state.navigation.waiting:
        return None
      card = view.navigation.bounds(state)
      if card is None:
        return None
      return card.x, card.y, card.width, card.height
    if key == 'now_playing':
      from openpilot.starpilot.ui.onroad_now_playing import card_layout
      music = view.now_playing
      if music._press or music._pending or not music.track:
        return None
      shape = card_layout(placed, music.track, state.viewport_width)
      if shape is None:
        return None
      card = shape[0]
      return card.x, card.y, card.width, card.height
    if key in ('clock', 'weather'):
      from openpilot.starpilot.ui.onroad_customization import widget_size
      width, height = widget_size(state.customization, 'large', key)
      x = placed['x'] + ((state.viewport_width - 1860) / 2 if key == 'weather' else 0)
      return x, placed['y'], width, height
    return placed['x'], placed['y'], placed['width'], placed['height']

  def _layer(self, key, bounds, now, interval, draw, content=None):
    """content: what the widget shows, when it can say; then the copy is kept until that changes (or CONTENT_MAX_AGE)
    instead of for interval, which a ~100 ms frame outlasts."""
    rl = self.rl
    screen = self.readback._screen
    h, w = screen.shape[:2]
    sx, sy, dx, dy = modelview_transform()
    x, y, width, height = bounds
    left, top = max(0, math.floor(x * sx + dx) - 6), max(0, math.floor(y * sy + dy) - 6)
    right, bottom = min(w, math.ceil((x + width) * sx + dx) + 6), min(h, math.ceil((y + height) * sy + dy) + 6)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
      self._draw_widget(draw)
      return
    position = (left, top, width, height)
    cached = self.cache.get(key)
    if cached is not None and cached[0] == position and (
        self._reuse(key, cached[1]) if content is None else cached[3] == content and now < cached[4]):
      pixels = cached[2]
      self.hits[key] = self.hits.get(key, 0) + 1
    else:
      rl.rl_draw_render_batch_active()
      region = screen[h - bottom:h - top, left:right]
      under = region.copy()
      region[:] = 0
      if key == 'now_playing':
        self._capturing_card = True
        self._card_background = None
      try:
        self._draw_widget(draw)
        rl.rl_draw_render_batch_active()
        pixels = region[::-1].copy()
      finally:
        self._capturing_card = False
        region[:] = under
      self.cache[key] = position, now + interval, pixels, content, now + CONTENT_MAX_AGE
    if key == 'now_playing' and self._card_background is not None:
      art, location = self._card_background
      self._present('album', art, location)
    self._present(key, pixels, position)

  def _present(self, key, pixels, position):
    rl = self.rl
    height, width = pixels.shape[:2]
    overlay = getattr(self.readback, 'overlay', None)
    if overlay is not None and overlay(key, pixels, position, immutable=True):
      return
    rl.rl_push_matrix()
    try:
      load_identity()
      rl.cpu.target_raylib()
      rl.cpu.blit(pixels, width, height, 4 * width, False, rl.Rectangle(0, 0, width, height),
                  rl.Rectangle(*position), rl.Vector2(0, 0), 0., rl.WHITE, False)
    finally:
      rl.rl_pop_matrix()
