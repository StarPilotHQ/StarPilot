"""Bounded native surfaces. No service code, networking or package imports in the frame loop."""
import math
import time


def layout(width, height, side, index, road=False, view=None, placed=None):
  if road:
    from openpilot.starpilot.ui.onroad_customization import road_card_bounds
    return road_card_bounds(width, height, side, view, placed)
  # Home reserves the compact footer and the large journal, settings and alert regions.
  if height <= 300:
    return 366, 44, 160, 46
  return (1368 if side == "left" else 1730), 206 + 116 * index, 346, 98


def road_clear(state, profile, bounds):
  from openpilot.starpilot.ui.onroad_customization import ROAD_BASE_WIDTH, widget_anchor_shift, widget_size
  left, top, width, height = bounds
  extra = state.viewport_width - ROAD_BASE_WIDTH if profile == "large" else 0
  for name, item in state.customization["layouts"][profile].items():
    # Notifications draw above the road. The compact camera is the background.
    if not item["enabled"] or name.startswith("zerog_") or name in ("phone_notification", "signal_prompt") or (name == "pip_left" and profile == "compact"):
      continue
    if name in ("nav_card", "nav_chip") and state.navigation is None:
      continue
    y = item["y"]
    if y >= top + height:
      continue
    x = item["x"] + (widget_anchor_shift(state.customization, name) * extra if extra else 0)
    if x >= left + width:
      continue
    w, h = widget_size(state.customization, profile, name)
    if x + w > left and y + h > top:
      return False
  return True


class Renderer:
  def __init__(self, views):
    self.views = {(manifest, v["id"]): v for manifest, v in views}
    self.home_views = []
    self.index = 0
    self.road_views = {}
    counts = {"left": 0, "right": 0}
    for key, view in self.views.items():
      side = view.get("position", "left")
      if view["surface"] == "home" and counts[side] < 3:
        self.home_views.append((key, side, counts[side]))
        counts[side] += 1
      elif view["surface"] == "road":
        self.road_views.setdefault(side, key)
    self.hit = []
    self.pressed = None
    self.opened = self.expanded = None
    self.data = {}
    self.next_refresh = {}
    self.labels = {}
    self.colors = {key: bytes.fromhex(v.get("accent", "#AB82FF")[1:]) for key, v in self.views.items()}

  def callbacks(self):
    if self.home_views:
      yield "home.render", self.home
      yield "home.press", self.press
      yield "home.release", self.release
      yield "home.cancel", self.cancel
    if self.road_views:
      yield "road.render", self.road

  def home(self, next_call, settings, owner, state):
    result = next_call(owner, state)
    self.hit.clear()
    if state.journal_open:
      return result
    width, height = owner.fonts.profile.size
    now = time.monotonic()
    cycle = height <= 300 and len(self.home_views) > 1
    visible = (self.home_views[self.index],) if cycle else self.home_views
    for key, side, index in visible:
      bounds = layout(width, height, side, index)
      opened = key == self.opened
      linked = (key[0], self.views[key].get("open")) in self.views
      arrow = -1 if opened else 1 if linked or cycle else 0
      self.paint(owner, self.expanded if opened else key, bounds, now, arrow=arrow)
      if arrow:
        self.hit.append((bounds, key))
    return result

  def target(self, x, y):
    for (left, top, width, height), key in self.hit:
      if left <= x < left + width and top <= y < top + height:
        return key
    return None

  def press(self, next_call, settings, owner, x, y, timestamp, state=None):
    self.pressed = None
    if state is not None and not state.journal_open and (key := self.target(x, y)):
      owner.cancel()
      self.pressed = key, x, y
      return None
    return next_call(owner, x, y, timestamp, state)

  def cancel(self, next_call, settings, owner):
    self.pressed = None
    return next_call(owner)

  def release(self, next_call, settings, owner, x, y, timestamp, state):
    if not self.pressed:
      return next_call(owner, x, y, timestamp, state)
    key, px, py = self.pressed
    self.pressed = None
    if not state.journal_open and abs(x - px) <= 28 and abs(y - py) <= 28 and self.target(x, y) == key:
      link = key[0], self.views[key].get("open")
      if key != self.opened and link in self.views:
        self.opened, self.expanded = key, link
      else:
        self.opened = self.expanded = None
        self.index = (self.index + 1) % len(self.home_views)
    return None

  def road(self, next_call, settings, owner, state):
    result = next_call(owner, state)
    from openpilot.starpilot.ui.onroad_state import AlertSize, CameraViewChoice, manual_slc_confirmation
    profile = owner.fonts.profile
    alert = state.alert
    signals = state.border_signals
    if (owner.alert.fading or alert.size != AlertSize.NONE or alert.critical or alert.user_prompt or alert.visual_alert or state.shown_signal_prompt(profile) or
        state.customization.get("zeroGSticker") or state.quick_select_open or state.slc_prompt_open or
        state.reversing or state.reverse_driver_camera or state.appearance.camera_view == CameraViewChoice.DRIVER or
        (signals and (signals.left_blinker or signals.right_blinker)) or manual_slc_confirmation(profile, state)):
      return result
    from openpilot.starpilot.ui.onroad_customization import ROAD_BASE_WIDTH
    order = state.customization.get("widgetOrder", {}).get(profile, ())
    if order == ["backdrop"]:  # Galaxy draws the movable cards over this layer.
      return result
    width, height = profile.size
    if profile == "large":
      width = int(state.viewport_width)
    projection = owner.projection_viewport
    if projection:
      if "projectionObstacles" not in state.customization:
        return result
      width, height = map(int, projection)
    positions = state.customization["layouts"][profile]
    visible = []
    for side, key in self.road_views.items():
      card_id = self.views[key].get("layoutId")
      placed = positions.get(card_id)
      if (projection and not placed) or (placed and not placed["enabled"]):
        continue
      x, y, w, h = layout(width, height, side, 0, road=True, view=self.views[key], placed=placed)
      if placed:
        x, y = round(placed["x"]), round(placed["y"])
        if profile == "large" and not projection:
          x += (width - ROAD_BASE_WIDTH) // 2
        x = max(30, min(x, width - 30 - w)) if profile == "large" else min(x, 476 - w)
        y = min(y, height - h - (30 if profile == "large" else 0))
      bounds = x, y, w, h
      if projection:
        if any(x < a + dw and a < x + w and y < b + dh and b < y + h for a, b, dw, dh in state.customization["projectionObstacles"]):
          continue
      elif not (0 <= x <= width - w and 0 <= y <= height - h and road_clear(state, profile, bounds)):
        continue
      # At most two cards. Only the front one shows if they overlap.
      if visible:
        previous, _, (left, top, pw, ph) = visible[0]
        if x < left + pw and left < x + w and y < top + ph and top < y + h:
          if previous in order and (card_id not in order or order.index(previous) > order.index(card_id)):
            continue
          visible.clear()
      visible.append((card_id, key, bounds))
    now = time.monotonic()
    for _, key, bounds in visible:
      self.paint(owner, key, bounds, now, road=True)
    return result

  def paint(self, owner, key, bounds, now, *, road=False, arrow=0):
    manifest, _ = key
    view = self.views[key]
    if view.get("key") and now >= self.next_refresh.get(manifest, 0):
      from openpilot.starpilot.software import zerog_services as services
      self.next_refresh[manifest] = now + 1
      directory = services.current()
      status = services.read(directory / (manifest + ".status"))
      updated = status.get("updated")
      running = status.get("status") == "Running" and isinstance(updated, (int, float)) and -.01 <= now - updated <= 10
      self.data[manifest] = services.read(directory / manifest) if running else {}
    self.card(owner, manifest, view, bounds, now, road, arrow)

  def card(self, owner, manifest, view, bounds, now, road, arrow):
    from openpilot.starpilot.ui.raylib import rl
    from openpilot.starpilot.ui.presentation import FontRole
    fonts = owner.fonts
    x, y, w, h = bounds
    color = rl.Color(*self.colors[manifest, view["id"]], 255)
    background = rl.Color(19, 18, 36, 232)
    circle = road and view.get("shape") == "round"
    if circle:
      rl.draw_circle(x + w // 2, y + h // 2, w / 2, color)
      rl.draw_circle(x + w // 2, y + h // 2, w * .46, background)
    else:
      rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), .36, 8, background)
      if road and h > w // 2:
        y += (h - w // 2) // 2
        h = w // 2
    cx, cy = x + h // 2, y + h // 2
    animation = "none" if road else view.get("animation")
    image_key = manifest, view["id"]
    if arrow:
      dx = h * .07
      start = x + w - h * .23
      for dy in (-dx, dx):
        rl.draw_line_ex(rl.Vector2(start, cy + dy), rl.Vector2(start + arrow * dx, cy), h * .04, color)
    # HomeView closes its own texture cache before the graphics context is destroyed.
    textures = owner._textures if not road and view.get("image") else None
    if textures is not None and image_key not in textures:
      from openpilot.starpilot.zerog import ROOT
      from openpilot.starpilot.software.zerog_extensions import location
      import os
      path = ROOT / "ports" / os.environ["STARPILOT_ZEROG_SLOT"] / location(manifest) / view["image"].removeprefix("extension/")
      textures[image_key] = rl.load_texture(str(path))
    inset = h
    if circle:
      inset = int(w * .1)
    elif textures is not None:
      texture = textures[image_key]
      if texture.id:
        size = int(h * .65)
        target = rl.Rectangle(cx - size // 2, cy - size // 2, size, size)
        rl.draw_texture_pro(texture, rl.Rectangle(0, 0, texture.width, texture.height), target, rl.Vector2(0, 0), 0, rl.WHITE)
    elif arrow < 0 and animation in (None, "none"):
      inset = h // 4
    elif animation == "orbit":
      angle = now * 3
      rl.draw_circle(cx, cy, h * .1, color)
      rl.draw_circle(cx + int(math.cos(angle) * h * .26), cy + int(math.sin(angle) * h * .26), h * .06, rl.WHITE)
    elif animation == "sweep":
      rl.draw_rectangle(cx - h // 4, cy - 2, h // 2, 4, color)
      rl.draw_circle(cx + int(math.sin(now * 3) * h * .23), cy, h * .09, rl.WHITE)
    else:
      rl.draw_circle(cx, cy, h * (.15 + (.05 * math.sin(now * 3) if animation == "pulse" else 0)), color)
    value = self.data.get(manifest, {}).get(view.get("key"), view.get("text", ""))
    weight = {"bold": FontRole.BOLD, "mono": FontRole.FALLBACK}.get(view.get("font"), FontRole.MEDIUM)
    available = w - inset - (int(h * .38) if arrow else 6)
    caption = str(value) + view.get("unit", "") if value != "" else ""
    if circle:
      available = int(w * .80)
    for line, text in enumerate((caption or view["title"],) if circle else (view["title"], caption)):
      if not text:
        continue
      size = int(h * (.32 if line == 0 else .36))
      key = image_key, line, h
      cache = self.labels.get(key)
      if not cache or cache[:2] != (text, available):
        label = text[:24]
        if fonts.measure(label, weight, size).width > available:
          size = max(7, int(size * (.60 if circle else .86)))
        if len(label) < len(text) or fonts.measure(label, weight, size).width > available:
          while label and fonts.measure(label + "...", weight, size).width > available:
            label = label[:-1]
          label += "..."
        self.labels[key] = text, available, label, size
      else:
        label, size = cache[2:]
      if circle:
        measured = fonts.measure(label, weight, size)
        fonts.draw(label, weight, size, x + (w - measured.width) / 2, y + (h - measured.height) / 2, rl.WHITE)
        return
      fonts.draw(label, weight, size, x + inset, y + int(h * (.1 + line * .4 if caption else .30)), rl.WHITE if line else color)
