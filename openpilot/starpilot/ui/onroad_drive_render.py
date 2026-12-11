"""The 3D drive render as the comma 3 / 3X's camera layer.

With Galaxy's "3D drive render" on the comma display, the rendered road view takes the camera's place and the
layout's widgets, alerts and borders draw over it. Nothing is imported or built until the first frame that needs
it, so a device that never chooses it pays nothing.

The view is drawn into a texture at most RENDER_HZ times a second, before the frame begins (gui_app's render
prepare), and the texture is shown on every UI frame. The UI runs at 60 Hz but the model, radar and the camera this
replaces arrive at 20 Hz, so the frames in between would only redraw the same scene.
"""

import time

RENDER_HZ = 20.0
RENDER_SLACK_S = 0.008  # a refresh this early still counts, so 60 Hz frames settle on every third one


def build(fonts, ui_state):
  """The view, reading the live UIState; imported here so only a device that draws it loads it."""
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer, BitmapText
  from openpilot.starpilot.ui.birds_eye_map import new_underlay
  view = BirdsEyeRenderer(text=BitmapText(fonts), source=lambda: (ui_state.sm, ui_state.started_frame))
  view.map_underlay = new_underlay()
  return view


class DriveRenderLayer:
  def __init__(self, fonts, ui_state, *, factory=build, clock=time.monotonic):
    self.fonts = fonts
    self.ui_state = ui_state
    self._factory = factory
    self.clock = clock
    self.view = None
    self._failed = False
    self._target = None       # the cached frame: a render texture, drawn at most RENDER_HZ
    self._target_size = None
    self._drawn_at = -1.0
    self._wanted = None       # (width, height) the last render() asked for; prepare() fills it
    self._failed_size = None  # a size whose texture could not be made: not retried every frame

  def ready(self) -> bool:
    """Build on first use. A failed build is remembered, so the caller keeps drawing the camera."""
    if self.view is None and not self._failed:
      try:
        self.view = self._factory(self.fonts, self.ui_state)
      except Exception:
        self._failed = True
        from openpilot.common.swaglog import cloudlog
        cloudlog.exception("3D drive render unavailable on the comma display; showing the camera")
        from openpilot.starpilot.ui import view3d_log
        view3d_log.exception("view_error", what="unavailable on the comma display")
    return self.view is not None

  def render(self, content, state) -> None:
    """Draw the view over ``content``; the caller owns the scissor and draws everything above it.

    Shows the cached frame when prepare() has one of this size, else draws the view directly (the first frame).
    A frame that raises ends the render for this drive screen; ready() is False from the next frame, so the camera
    returns.
    """
    try:
      view = self.view
      view.panel = False
      view.opacity = 1.0
      view.speed_limit_sign = False
      view.metric = bool(state.metric)
      view.navigation = getattr(state, 'navigation', None)
      view.road_style = state.customization.get('roadColors', {}).get('large', {})
      view.long_control = bool(getattr(self.ui_state, 'has_longitudinal_control', True))
      size = (max(1, int(content.width)), max(1, int(content.height)))
      self._wanted = size
      if self._target is not None and self._target_size == size:
        from openpilot.starpilot.ui.raylib import rl
        texture = self._target.texture
        # A straight copy: the view's background is opaque, but translucent strokes over it left the texture's alpha
        # below 255 (raylib blends alpha like colour), which would let the placeholder behind show through.
        rl.rl_set_blend_factors_separate(1, 0, 1, 0, 0x8006, 0x8006)
        rl.begin_blend_mode(rl.BlendMode.BLEND_CUSTOM_SEPARATE)
        try:
          rl.draw_texture_pro(texture, rl.Rectangle(0, 0, size[0], -size[1]),  # render textures are stored upside down
                             rl.Rectangle(content.x, content.y, size[0], size[1]), rl.Vector2(0, 0), 0.0, rl.WHITE)
        finally:
          rl.end_blend_mode()
        return
      view.parent_clip = content
      view.render(content)
    except Exception:
      self._fail()

  def prepare(self) -> None:
    """Before the frame begins (never inside a parent render target): redraw the cached frame when it is due.

    Only while render() keeps asking: a frame that shows the camera instead leaves the texture alone."""
    size, self._wanted = self._wanted, None
    if size is None or self.view is None:
      return
    now = self.clock()
    if self._target_size == size and now - self._drawn_at < 1.0 / RENDER_HZ - RENDER_SLACK_S:
      return
    try:
      from openpilot.starpilot.ui.raylib import rl
      if self._target_size != size:
        self._release_target()
        if self._failed_size == size:
          return  # no texture of this size: render() keeps drawing directly
        target = rl.load_render_texture(*size)
        if not target.id or not target.texture.id:
          if target.id or target.texture.id:
            rl.unload_render_texture(target)
          self._failed_size = size
          return
        self._target, self._target_size = target, size
      rl.begin_texture_mode(self._target)
      try:
        self.view.parent_clip = None
        self.view.render(rl.Rectangle(0, 0, size[0], size[1]))
      finally:
        rl.end_texture_mode()
      self._drawn_at = now
    except Exception:
      self._fail()

  def _fail(self) -> None:
    self._failed = True
    self.close()
    from openpilot.common.swaglog import cloudlog
    cloudlog.exception("3D drive render failed on the comma display; showing the camera")
    from openpilot.starpilot.ui import view3d_log
    view3d_log.exception("view_error", what="failed on the comma display")

  def _release_target(self) -> None:
    target, self._target, self._target_size = self._target, None, None
    self._drawn_at = -1.0
    if target is not None:
      from openpilot.starpilot.ui.raylib import rl
      if rl.is_window_ready():
        rl.unload_render_texture(target)

  def close(self) -> None:
    self._wanted = None
    self._release_target()
    if self.view is None:
      return
    self.view.close()
    underlay = getattr(self.view, 'map_underlay', None)
    if underlay is not None:
      underlay.close()
    self.view = None
