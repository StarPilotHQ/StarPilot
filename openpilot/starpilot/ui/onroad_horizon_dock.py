"""Horizon expands beside the stationary Big UI personality control."""
from pathlib import Path

from openpilot.starpilot.ui.onroad_compact_widgets import MiciSidebarWidgets, RailMotion
from openpilot.starpilot.ui.onroad_state import AlertSize, personality_bounds
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.raylib import rl

_CUES = ('lead', 'gibbous', 'curve', 'stop', 'boost', 'slowdown', 'chill', 'turn')


def smooth(t):
  t = min(1., max(0., t))
  return t * t * (3 - 2 * t)


class HorizonDock(MiciSidebarWidgets):
  def __init__(self, fonts):
    super().__init__(fonts)
    self.motion = RailMotion()
    self.atlas = self.capsule = None
    self.enabled = False
    self.preview = False
    self.extension = 0.

  def prepare(self):
    # Warm both textures before engagement. The live sweep only changes the destination rectangles.
    if self.capsule is None:
      assets = Path(__file__).with_name('assets') / 'horizon'
      self.capsule = rl.load_texture(str(assets / 'capsule.png'))
      self.atlas = rl.load_texture(str(assets / 'dock.png'))
      rl.set_texture_filter(self.atlas, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)

  def update(self, state, edge, now):
    self.enabled = False
    self.extension = 0.
    if not state.horizon_layout or state.viewport_width < 1860:
      return
    bounds = personality_bounds(Profile.LARGE, state)
    if bounds is None:
      return
    self.enabled = True
    self.x = round((bounds[0] + bounds[2]) / 2)
    self.y = round((bounds[1] + bounds[3]) / 2)
    self.frame_cue = self._cue_name(state)
    if self.preview:
      self.extension = float(state.alert.size == AlertSize.NONE and not state.alert.critical and not state.quick_select_open)
      return
    motion = self.motion
    mode = (edge.r, edge.g, edge.b) if state.alert.size == AlertSize.NONE else motion.mode
    pinned = state.customization.get("autoHideWidgetBar") is False
    motion.track(state, mode, self.frame_cue, now, pinned=pinned)
    elapsed = now - motion.started
    if pinned:
      motion.animate(now, True, False)
    elif state.customization.get('reduceMotion'):
      motion.rail = 0. if motion.open else 64.
    elif motion.open and elapsed >= .48:
      motion.rail = 0.
    elif motion.open and motion.from_rail == 64:
      if elapsed <= .34:
        motion.rail = 64 - 70 * smooth(elapsed / .34)
      else:
        motion.rail = -6 * (1 - smooth((elapsed - .34) / .14))
    else:
      motion.animate(now, False, False)
    if state.alert.size != AlertSize.NONE or state.alert.critical or state.quick_select_open or motion.rail >= 64:
      return
    self.extension = 1 - motion.rail / 64
    if self.extension > 1:
      self.extension = 1 + (self.extension - 1) * .45

  def render_dock(self, state):
    if self.extension >= .003:
      x, base = self.x, self.y
      pitch = 155
      length = min(base - 115, round(2 * pitch * self.extension))
      self.prepare()
      assert self.capsule is not None
      tone = rl.Color(255, 255, 255, round(255 * min(1., self.extension * 3)))
      origin = rl.Vector2(0, 0)
      # Two fixed antialiased caps and a single stretched center row.
      rl.draw_texture_pro(self.capsule, rl.Rectangle(0, 0, 170, 85), rl.Rectangle(x - 85, base - 85 - length, 170, 85), origin, 0, tone)
      rl.draw_texture_pro(self.capsule, rl.Rectangle(0, 85, 170, 1), rl.Rectangle(x - 85, base - length, 170, length), origin, 0, tone)
      rl.draw_texture_pro(self.capsule, rl.Rectangle(0, 85, 170, 85), rl.Rectangle(x - 85, base, 170, 85), origin, 0, tone)
      for i in (1, 2):
        opacity = round(255 * smooth((length / pitch - i + .32) / .32))
        if not opacity:
          break
        tint = rl.Color(255, 255, 255, opacity)
        y = base - round((i - .5) * pitch)
        rl.draw_rectangle(x - 33, y, 66, 2, rl.Color(172, 188, 203, opacity // 2))
        cy = round(base - min(i * pitch, length))
        if i == 1:
          self.draw_cue(cy, state, tint)
        else:
          self._confidence_ball(rl.Rectangle(x - 40, cy - 40, 80, 80), state, radius=40, tint=tint, seed=True)
    self.personality.render(state, art_scale=.82 if self.enabled else 1.)

  def draw_cue(self, y, state, tint):
    name = self.frame_cue
    if name not in _CUES:
      self._conditional(rl.Rectangle(self.x - 60, y - 60, 120, 120), state)
      return
    assert self.atlas is not None
    signals = state.border_signals
    flip = name == 'turn' and signals and signals.left_blinker and not signals.right_blinker
    src = rl.Rectangle(200 * _CUES.index(name), 0, -200 if flip else 200, 200)
    rl.draw_texture_pro(self.atlas, src, rl.Rectangle(self.x - 50, y - 50, 100, 100), rl.Vector2(0, 0), 0, tint)

  def close(self):
    if self.capsule is not None:
      rl.unload_texture(self.capsule)
      self.capsule = None
    if self.atlas is not None:
      rl.unload_texture(self.atlas)
      self.atlas = None
    super().close()
