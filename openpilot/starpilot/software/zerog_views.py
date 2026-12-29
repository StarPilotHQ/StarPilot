"""Bounded native surfaces. No service code, networking or package imports in the frame loop."""
import math
import time



def layout(width, height, side, index, road=False):
  if road:
    w, h = (254, 72) if height > 300 else (118, 32)
    return width // 2 - w - 12 if side == "left" else width // 2 + 12, int(.06 * height), w, h
  # Home reserves the compact footer and the large journal, settings and alert regions.
  if height <= 300:
    return 366, 44, 160, 46
  return (1368 if side == "left" else 1730), 206 + 116 * index, 346, 98


class Renderer:
  def __init__(self, views):
    self.views = {(manifest, v["id"]): v for manifest, v in views}
    self.surfaces = {key: [(m, v) for m, v in views if v["surface"] == key] for key in ("home", "road")}
    self.hit = []
    self.pressed = None
    self.index = 0
    self.expanded = None
    self.data = {}
    self.next_refresh = 0.
    self.textures = {}
    self.labels = {}
    self.values = {m for m, v in views if v.get("key")}
    self.colors = {v["id"] + m: bytes.fromhex(v.get("accent", "#AB82FF")[1:]) for m, v in views}

  def callbacks(self):
    if self.surfaces["home"]:
      yield "home.render", self.home
      yield "home.press", self.press
      yield "home.release", self.release
      yield "home.cancel", self.cancel
    if self.surfaces["road"]:
      yield "road.render", self.road

  def home(self, next_call, settings, owner, state):
    result = next_call(owner, state)
    self.hit.clear()
    if not state.journal_open:
      self.paint("home", owner.fonts)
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
      if not self.expanded and key in self.views:
        self.expanded = key
      else:
        self.expanded = None
        self.index = (self.index + 1) % len(self.surfaces["home"])
    return None

  def road(self, next_call, settings, owner, state):
    result = next_call(owner, state)
    from openpilot.starpilot.ui.onroad_state import AlertSize
    if (state.alert.size == AlertSize.NONE and not state.alert.critical and not state.alert.user_prompt and
        not state.alert.visual_alert and not state.signal_prompt and not owner.projection_viewport and
        not state.customization.get("zeroGSticker")):
      self.paint("road", owner.fonts)
    return result

  def paint(self, surface, fonts):
    width, height = fonts.profile.size
    now = time.monotonic()
    if self.values and now >= self.next_refresh:
      from openpilot.starpilot.software import zerog_services as services
      self.next_refresh = now + 1
      directory = services.current()
      self.data = {}
      for key in self.values:
        status = services.read(directory / (key + ".status"))
        if status.get("status") == "Running" and now - status.get("updated", 0) <= 10:
          self.data[key] = services.read(directory / key)
    count = {"left": 0, "right": 0}
    views = self.surfaces[surface]
    cycle = surface == "home" and height <= 300 and len(views) > 1
    if cycle:
      views = [views[self.index]]
    if surface == "home" and self.expanded:
      views = [(self.expanded[0], self.views[self.expanded])]
    for manifest, view in views:
      side = view.get("position", "left")
      if count[side] >= (1 if surface == "road" else 3):
        continue
      x, y, w, h = layout(width, height, side, count[side], surface == "road")
      if y < 0 or x < 0:
        continue
      count[side] += 1
      bounds = x, y, w, h
      self.card(fonts, manifest, view, bounds, now, surface == "road")
      if surface == "home":
        link = manifest, view.get("open")
        if self.expanded or cycle or link in self.views:
          self.hit.append((bounds, link))

  def card(self, fonts, manifest, view, bounds, now, road):
    from openpilot.starpilot.ui.raylib import rl
    from openpilot.starpilot.ui.presentation import FontRole
    x, y, w, h = bounds
    color = rl.Color(*self.colors[view["id"] + manifest], 255)
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, w, h), .36, 8, rl.Color(19, 18, 36, 232))
    cx, cy = x + h // 2, y + h // 2
    animation = "none" if road else view.get("animation")
    image_key = manifest, view["id"]
    if view.get("image") and not road and image_key not in self.textures:
      from openpilot.starpilot.zerog import ROOT
      from openpilot.starpilot.software.zerog_extensions import location
      import os
      path = ROOT / "ports" / os.environ["STARPILOT_ZEROG_SLOT"] / location(manifest) / view["image"].removeprefix("extension/")
      self.textures[image_key] = rl.load_texture(str(path))
    if image_key in self.textures and not road:
      texture = self.textures[image_key]
      if texture.id:
        size = int(h * .65)
        target = rl.Rectangle(cx - size // 2, cy - size // 2, size, size)
        rl.draw_texture_pro(texture, rl.Rectangle(0, 0, texture.width, texture.height), target, rl.Vector2(0, 0), 0, rl.WHITE)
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
    for line, text in enumerate((view["title"], str(value) + view.get("unit", ""))):
      if not text:
        continue
      size = int(h * (.30 if line == 0 else .35))
      key = image_key, line
      cache = self.labels.get(key)
      if not cache or cache[:2] != (text, w):
        label = text[:24]
        while label and fonts.measure(label, weight, size).width > w - h - 6:
          label = label[:-1]
        self.labels[key] = text, w, label
      else:
        label = cache[2]
      fonts.draw(label, weight, size, x + h, y + int(h * (.12 + line * .4)), rl.WHITE if line else color)
