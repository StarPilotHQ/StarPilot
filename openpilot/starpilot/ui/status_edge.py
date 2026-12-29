"""Retained status border. Only a moving sweep updates the one-row color texture."""

from functools import lru_cache
import math

import numpy as np

from openpilot.starpilot.ui import clip
from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import GL_VERSION

LAP = 1.025
TAIL = 0.48
SAMPLES = 1024
OVERRIDE = (145, 155, 149)
CRUISE = (22, 127, 64)
EXPERIMENTAL = (218, 111, 37)
CRUISE_DWELL = 2.0
OFF = (18, 40, 57)
COLORS = {
  (10, 186, 181): ('07364D', '007FA4', '00CFD7', '77FFF0'),
  CRUISE: ('0A3F25', '07863C', '65D527', 'D7FF60'),
  EXPERIMENTAL: ('B92B0C', 'F34B0D', 'FF9718', 'FFDA65'),
  (201, 34, 49): ('520D36', '882047', 'BD2055', 'EC4372'),
  (255, 105, 180): ('832667', 'B84088', 'F16BB3', 'FFACDA'),
  (139, 108, 197): ('482B91', '7549B5', 'AF87EB', 'D4BCFF'),
  (255, 214, 0): ('996908', 'BF9300', 'F2C700', 'FFE779'),
  (10, 100, 98): ('064044', '0A555A', '147675', '399690'),
}
PHASE = np.arange(SAMPLES, dtype=np.float32) / SAMPLES


@lru_cache(maxsize=len(COLORS))
def ramp(role):
  # Interpolate the four approved stops in Oklab once per role.
  rgb = np.array([tuple(bytes.fromhex(c)) for c in COLORS[role]]) / 255.0
  linear = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
  lms = np.array([[0.41222147, 0.53633254, 0.05144599], [0.21190350, 0.68069955, 0.10739696], [0.08830246, 0.28171884, 0.62997870]])
  axes = np.array([[0.21045426, 0.79361779, -0.00407205], [1.97799850, -2.42859221, 0.45059371], [0.02590404, 0.78277177, -0.80867577]])
  lab = np.cbrt(linear @ lms.T) @ axes.T
  samples = np.column_stack([np.interp(np.linspace(0, 3, 512), range(4), v) for v in lab.T])
  linear = np.clip(((samples @ np.linalg.inv(axes).T) ** 3) @ np.linalg.inv(lms).T, 0, 1)
  return np.rint(255 * np.where(linear <= 0.0031308, 12.92 * linear, 1.055 * linear ** (1 / 2.4) - 0.055)).astype(np.uint8)


def smooth(value):
  x = np.clip(value, 0.0, 1.0)
  return x * x * (3.0 - 2.0 * x)


try:
  from openpilot.starpilot.ui.native._ribbon import blend_edge
except ImportError:
  blend_edge = None

try:
  from openpilot.starpilot.ui.native._ribbon import fill_glow
except ImportError:
  fill_glow = None

NO_SETTLE = np.zeros(SAMPLES)
START_WEIGHT = smooth(PHASE / .024)
RETURN_WEIGHT = smooth((PHASE - .90) / .10)


class Sweep:
  def __init__(self):
    self.single_lap = False
    self.role = self.started = None
    self.pixels = np.full((SAMPLES, 4), 255, dtype=np.uint8)
    self.origin = self.pixels[:, :3].copy()

  def select(self, role, diagonal, now, *, resized=False, single_lap=False):
    if role != self.role:
      self.single_lap = single_lap
      self.origin[:] = self.pixels[:, :3]
      self.started = None if self.role is None or role not in COLORS else now
      self.role = role
    elif not resized:
      return
    self.static = ramp(role)[((1.0 - diagonal) * 511).astype(int)] if role in COLORS else role
    if self.started is None:
      self.pixels[:, :3] = self.static

  def advance(self, now):
    if self.started is not None:
      self._advance_slingshot(max(0., now - self.started), self.origin)

  def _advance_slingshot(self, elapsed, background):
    n = elapsed / LAP
    if self.single_lap:
      # The head makes one turn. Its trailing edge paints the resting gradient.
      width = 0.24
      if n < 1 + width:
        head = n - 0.16 * math.sin(math.pi * min(n, 1)) ** 2
        age = head - PHASE
        heat = smooth(age / .035) * (1 - smooth(age / width))
        self._paint(heat, smooth(age / width), smooth(age / .025), background)
        return
    if self.single_lap or n >= 3:
      self.pixels[:, :3] = self.static
      self.started = None
      return
    head = n - 0.24 * 0.82 * (1 - math.exp(-n / 0.3)) * max(0.0, 1 - n / 3) ** 2
    # Ease out before the tail gets shorter than a single on-road frame of travel.
    dock = np.clip((head - 2.55) / 0.45, 0., 1.)
    head += 0.45 * dock**2 * (1 - dock) * (3 - 2 * dock)
    age = head - PHASE
    if head < 1:
      # Before the first wrap, untouched samples have zero alpha and none have settled.
      heat = smooth(age / .036) * (1 - smooth(age / TAIL))
      self._paint(heat, NO_SETTLE, smooth(age / .018) * START_WEIGHT, background)
      return
    last = age >= 2
    behind = np.where(last, age - 2, age % 1)
    incoming = (age >= 1) * RETURN_WEIGHT
    closing = np.where(last, 1.0, incoming)
    width = TAIL * (1 - 0.85 * closing * smooth(head - 2))
    body = 1 - smooth(behind / width)
    heat = smooth(behind / np.minimum(0.036, 0.18 * width)) * (body + (1 - body) * closing)
    settle = closing * (1 - body)
    settle += last * (1 - settle) * np.maximum(incoming, 1 - (1 - smooth(dock))**2)
    alpha = smooth(age / 0.018) * (START_WEIGHT + (1 - START_WEIGHT) * smooth((age - 1) / 0.018))
    self._paint(heat, settle, alpha, background)

  def _paint(self, heat, settle, alpha, background):
    indices = 511 * heat
    palette = ramp(self.role)
    if blend_edge is not None:
      blend_edge(self.pixels, background, self.static, palette, np.asarray(indices, dtype=np.float64),
                 np.asarray(settle, dtype=np.float64), np.asarray(alpha, dtype=np.float64))
      return
    moving = palette[indices.astype(int)]
    color = moving + (self.static.astype(float) - moving) * settle[:, None]
    self.pixels[:, :3] = np.rint(background + (color - background) * alpha[:, None])


# UVs stay local under every camera, projection and preview transform.
FRAGMENT_BODY = """
in vec2 fragTexCoord;
in vec4 fragColor;
uniform sampler2D texture0;
uniform float curvePulse;
uniform vec4 geometry; // outer width, outer height, inner radius, stroke
out vec4 finalColor;
void main() {
  vec2 size = geometry.xy, p = fragTexCoord - 0.5;
  float radius = geometry.z + geometry.w;
  vec2 q = abs(p)*size - size*0.5 + radius;
  float d = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - radius;
  if (curvePulse != 0.0) {
    float u = 3.0 * clamp(1.0 - dot(fragTexCoord, vec2(.74,.26)), 0.0, 1.0);
    bool warm = curvePulse > 0.0;
    vec3 a = warm ? vec3(179,45,49) : vec3(0,117,94);
    vec3 b = warm ? vec3(245,87,38) : vec3(30,201,105);
    vec3 c = warm ? vec3(255,164,56) : vec3(133,246,95);
    vec3 e = warm ? vec3(255,236,153) : vec3(224,255,166);
    vec3 tint = u < 1.0 ? mix(a,b,u) : u < 2.0 ? mix(b,c,u-1.0) : mix(c,e,u-2.0);
    float inner = -d - geometry.w;
    float spread = size.y/48.0;
    float power = abs(curvePulse);
    float rim = 0.0;
#ifdef COMPACT_BOOST
    if (!warm) {
      a = vec3(0,160,115);
      b = vec3(38,236,125);
      c = vec3(167,255,120);
      e = vec3(226,255,183);
      tint = u < 1.0 ? mix(a,b,u) : u < 2.0 ? mix(b,c,u-1.0) : mix(c,e,u-2.0);
      spread = 7.0;
      float aa = max(fwidth(d), 0.001);
      // Grow inward by 2 px only as the Boost pulse brightens.
      rim = (.18/.48) * power * clamp(.5+inner/aa,0.0,1.0) * clamp(.5+(2.0-inner)/aa,0.0,1.0);
      inner -= 2.0;
      power *= 1.5;
    }
#endif
    float delta = max(inner, 0.0) / spread;
    vec3 light = tint/255.0 * (power * exp(-.5*delta*delta) + rim) * clamp(-d,0.0,1.0);
#ifdef COMPACT_BOOST
    // Two screen-blended passes in one: 1 - (1 - light)^2.
    if (!warm) light *= 2.0 - light;
#endif
    finalColor = vec4(light, 0.0);
    return;
  }
  float aa = max(fwidth(d), 0.001);
  // Composite the rounded outer edge against the black bezel. Transparent exterior
  // texels would expose the rectangular camera and HUD underneath the corners.
  float bezelEdge = clamp(0.5-d/aa,0.0,1.0);
  float coverage = clamp(0.5+(d+geometry.w)/aa,0.0,1.0);
  vec2 hit = 0.5 + p*(0.5/max(max(abs(p.x),abs(p.y)),0.00001));
  float w=size.x, h=size.y;
  float dist=abs(p.y)>=abs(p.x) ? (p.y<0.0 ? hit.x*w : w+h+(1.0-hit.x)*w)
                                : (p.x>0.0 ? w+hit.y*h : 2.0*w+h+(1.0-hit.y)*h);
  float phase=(dist-w*0.5)/(2.0*(w+h));
  vec3 rgb = all(equal(fragColor.rgb, vec3(1.0))) ? texture(texture0,vec2(fract(phase+0.5/1024.0),0.5)).rgb : fragColor.rgb;
  finalColor=vec4(rgb*bezelEdge,coverage);
}
"""
FRAGMENT = GL_VERSION + FRAGMENT_BODY
COMPACT_BOOST_FRAGMENT = GL_VERSION + "#define COMPACT_BOOST\n" + FRAGMENT_BODY
VERTEX = (
  GL_VERSION
  + """
in vec3 vertexPosition;
in vec2 vertexTexCoord;
in vec4 vertexColor;
out vec4 fragColor;
uniform mat4 mvp;
out vec2 fragTexCoord;
void main() { fragColor=vertexColor; fragTexCoord=vertexTexCoord; gl_Position=mvp*vec4(vertexPosition,1.0); }
"""
)


class StatusEdge:
  def __init__(self, *, compact_boost=False, headless_context=False):
    self._compact_boost = compact_boost
    self._headless_context = headless_context
    self.fragment = COMPACT_BOOST_FRAGMENT if compact_boost else FRAGMENT
    self.shader = self.texture = self.bounds = None
    self.corner_mask = self.corner_key = None
    self.cruise_mode = self.pending_since = None
    self.established_role = None
    self.solid_role = None
    self.failed = False
    self.sweep = Sweep()
    self._software_glow = {}
    self.boost_started = None
    self.boost_breath_end = 0.
    self.curve_started = self.curve_left = None

  def _gl_ready(self):
    return rl.is_window_ready() or self._headless_context

  def prepare(self):
    if getattr(getattr(rl, "cpu", None), "software", False) or self.shader is not None or self.failed or not self._gl_ready():
      return
    self.shader = rl.load_shader_from_memory(VERTEX, self.fragment)
    self.location = rl.get_shader_location(self.shader, 'geometry')
    self.pulse_location = rl.get_shader_location(self.shader, 'curvePulse')
    self.pulse_value = np.zeros(1, dtype=np.float32)
    if self.location >= 0:
      image = rl.gen_image_color(SAMPLES, 1, rl.WHITE)
      try:
        self.texture = rl.load_texture_from_image(image)
      finally:
        rl.unload_image(image)
    if self.texture is None or not self.texture.id:
      self.close()
      self.failed = True
      return
    rl.set_texture_filter(self.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
    rl.set_texture_wrap(self.texture, rl.TextureWrap.TEXTURE_WRAP_REPEAT)

  def layout(self, rect, stroke, roundness):
    x, y = rect.x - stroke, rect.y - stroke
    w, h = rect.width + 2 * stroke, rect.height + 2 * stroke
    radius = min(rect.width, rect.height) * roundness / 2
    band = min(math.ceil(radius + stroke + 1), h / 2, w / 2)
    # Batch straight strips and four corner tiles. The shader never covers the road interior.
    narrow = min(stroke + 1, band)
    bands = [(i, j, band, band) for i in (0, w - band) for j in (0, h - band)]
    bands += [(band, j, w - 2 * band, narrow) for j in (0, h - narrow)]
    bands += [(i, band, narrow, h - 2 * band) for i in (0, w - narrow)]
    def tile(i, j, width, height):
      return rl.Rectangle(i / w * SAMPLES, j / h, width / w * SAMPLES, height / h), rl.Rectangle(x + i, y + j, width, height)

    depth = min(math.ceil(radius + stroke + h / 12), h / 2, w / 2)
    self.glow_tiles = [tile(0, 0, w, depth), tile(0, h - depth, w, depth)]
    if h > 2 * depth:
      self.glow_tiles.extend(tile(i, depth, depth, h - 2 * depth) for i in (0, w - depth))
    self.tiles = []
    self.half_tiles = ([], [])
    for i, j, width, height in bands:
      if width <= 0 or height <= 0:
        continue
      whole = tile(i, j, width, height)
      self.tiles.append(whole)
      if i < w / 2 < i + width:
        self.half_tiles[0].append(tile(i, j, w / 2 - i, height))
        self.half_tiles[1].append(tile(w / 2, j, i + width - w / 2, height))
      else:
        self.half_tiles[int(i >= w / 2)].append(whole)
    self.geometry = np.array([w, h, radius, stroke], dtype=np.float32)
    self.zero = rl.Vector2(0, 0)
    distance = (PHASE * (2 * (w + h)) + w / 2) % (2 * (w + h))
    px = np.interp(distance, [0, w, w + h, 2 * w + h, 2 * (w + h)], [0, 1, 1, 0, 0])
    py = np.interp(distance, [0, w, w + h, 2 * w + h, 2 * (w + h)], [0, 0, 1, 1, 0])
    self.diagonal = 0.74 * px + 0.26 * py

  def draw_solid(self, rect, roundness, segments, stroke, color):
    # The stock outline leaves its exterior transparent over the live camera.
    radius = min(rect.width, rect.height) * roundness / 2 + stroke
    key = rect.x, rect.y, rect.width, rect.height, stroke, radius
    if self.corner_key != key:
      side = math.ceil(radius)
      y, x = np.ogrid[:side, :side]
      distance = np.hypot(radius - x - 0.5, radius - y - 0.5) - radius
      mask = np.zeros((side, side, 4), dtype=np.uint8)
      mask[:, :, :3] = np.rint(255 * np.clip(0.5 - distance, 0, 1))[:, :, None]
      mask[:, :, 3] = np.rint(255 * np.clip(distance + stroke + 0.5, 0, 1))
      if self.corner_mask is not None:
        rl.unload_texture(self.corner_mask)
      image = rl.gen_image_color(side, side, rl.BLACK)
      try:
        self.corner_mask = rl.load_texture_from_image(image)
      finally:
        rl.unload_image(image)
      rl.update_texture(self.corner_mask, mask)
      self.corner_tiles = []
      for right in (False, True):
        for bottom in (False, True):
          left = rect.x + rect.width + stroke - side if right else rect.x - stroke
          top = rect.y + rect.height + stroke - side if bottom else rect.y - stroke
          source = rl.Rectangle(0, 0, -side if right else side, -side if bottom else side)
          self.corner_tiles.append((source, rl.Rectangle(left, top, side, side)))
      self.corner_origin = rl.Vector2(0, 0)
      self.corner_key = key
    left, top = int(rect.x - stroke), int(rect.y - stroke)
    w, h = int(rect.width + 2 * stroke), int(rect.height + 2 * stroke)
    assert self.corner_mask is not None
    side = self.corner_mask.width
    for y in (top, top + h - stroke):
      rl.draw_rectangle(left + side, y, w - 2 * side, stroke, color)
    for x in (left, left + w - stroke):
      rl.draw_rectangle(x, top + side, stroke, h - 2 * side, color)
    for source, target in self.corner_tiles:
      rl.draw_texture_pro(self.corner_mask, source, target, self.corner_origin, 0, color)

  def cruise_handoff(self, role, active):
    if not active or role not in (CRUISE, EXPERIMENTAL):
      self.cruise_mode = self.pending_since = None
      return role, False
    single_lap = False
    if self.cruise_mode == EXPERIMENTAL and role == CRUISE:
      now = rl.get_time()
      if self.pending_since is None:
        self.pending_since = now
      if now - self.pending_since < CRUISE_DWELL or self.sweep.started is not None:
        return self.cruise_mode, False
      single_lap = True
    self.cruise_mode = role
    self.pending_since = None
    return role, single_lap

  @staticmethod
  def pulse_strength(elapsed):
    phase = elapsed % (2 / 3)
    return .48 * math.sin(2 * math.pi * phase)**2 if phase < .5 else 0.

  def glow(self, role, warning, curvature, longitudinal_active, boost, *, boost_allowed=True):
    if warning or role not in (CRUISE, EXPERIMENTAL, OFF, (255, 105, 180)):
      self.curve_started = self.curve_left = self.boost_started = None
      return role, 0.
    if curvature is not None:
      now = rl.get_time()
      if self.curve_started is None or (self.curve_left is not None and now - self.curve_left >= CRUISE_DWELL):
        self.curve_started = now
      self.curve_left = self.boost_started = None
      elapsed = now - self.curve_started
      if longitudinal_active:
        role = EXPERIMENTAL
      return role, self.pulse_strength(elapsed) if elapsed < 19 / 6 else 0.
    if self.curve_started is not None:
      now = rl.get_time()
      if self.curve_left is None:
        self.curve_left = now
      elif now - self.curve_left >= CRUISE_DWELL:
        self.curve_started = self.curve_left = None
    if longitudinal_active and boost_allowed and (boost or self.boost_started is not None):
      now = rl.get_time()
      if self.boost_started is None:
        self.boost_started = now
      elapsed = now - self.boost_started
      if boost:
        # Only finish a breath that has already been displayed.
        self.boost_breath_end = self.boost_started + math.ceil(elapsed)
      if boost or now < self.boost_breath_end:
        return role, -(.48 * math.sin(math.pi * elapsed)**2)
    self.boost_started = None
    return role, 0.

  def _update_sweep(self, role, resized, single_lap, animate):
    from_override = self.solid_role == OVERRIDE
    self.solid_role = None
    now = rl.get_time()
    self.sweep.select(role, self.diagonal, now, resized=resized, single_lap=single_lap)
    if not animate:
      self.sweep.started = None
      self.sweep.pixels[:, :3] = self.sweep.static
    else:
      if from_override and role in COLORS and self.established_role not in (None, role):
        self.sweep.started = now
      self.sweep.advance(now)
    self.established_role = role

  def draw(self, rect, segments, stroke, color, warning, *, curvature=None, longitudinal_active=False, boost=False, boost_allowed=True,
           roundness=0.12, halves=(None, None), customization=None):
    animate = not (customization and customization.get("disableBorderAnimations"))
    role, pulse = self.glow((color.r, color.g, color.b), warning, curvature, longitudinal_active, boost, boost_allowed=boost_allowed)
    role, single_lap = self.cruise_handoff(role, longitudinal_active and not warning)
    if not animate:
      pulse = 0.
    elif customization and customization.get("reduceBorderAnimations"):
      single_lap = True
    if role != (color.r, color.g, color.b):
      color = rl.Color(*role, color.a)
    if getattr(getattr(rl, "cpu", None), "software", False):
      self._draw_software(rect, stroke, roundness, role, warning, single_lap, pulse, halves, animate)
      return
    self.prepare()
    if self.texture is None:
      if not self._gl_ready():
        return
      if halves == (None, None):
        self.draw_solid(rect, roundness, segments, stroke, color)
      else:
        width = rect.width + 2 * stroke
        for side, tint in enumerate(halves):
          clip.begin_scissor_mode(rect.x - stroke + side * width / 2, rect.y - stroke, width / 2, rect.height + 2 * stroke)
          try:
            self.draw_solid(rect, roundness, segments, stroke, tint or color)
          finally:
            clip.end_scissor_mode()
      return
    bounds = rect.x, rect.y, rect.width, rect.height, stroke
    resized = bounds != self.bounds
    if resized:
      self.bounds = bounds
      self.layout(rect, stroke, roundness)
    if warning or (role not in COLORS and role != OFF):
      if warning or role != OVERRIDE:
        self.established_role = None
      if role != self.solid_role:
        self.sweep.role = self.sweep.started = None
        self.sweep.pixels[:, :3] = role
        rl.update_texture(self.texture, self.sweep.pixels)
        self.solid_role = role
    elif resized or role != self.sweep.role or self.sweep.started is not None:
      self._update_sweep(role, resized, single_lap, animate)
      rl.update_texture(self.texture, self.sweep.pixels)
    assert self.shader is not None
    rl.begin_shader_mode(self.shader)
    try:
      if resized or getattr(self, '_uploaded_geometry', None) is not self.geometry:
        rl.set_shader_value(self.shader, self.location, self.geometry, rl.ShaderUniformDataType.SHADER_UNIFORM_VEC4)
        self._uploaded_geometry = self.geometry
      groups = ((self.tiles, rl.WHITE),) if halves == (None, None) else zip(self.half_tiles, halves, strict=True)
      for tiles, tint in groups:
        for src, dest in tiles:
          rl.draw_texture_pro(self.texture, src, dest, self.zero, 0.0, tint or rl.WHITE)
      if pulse and halves == (None, None) and self.pulse_location >= 0:
        # Screen blend the tinted halo over the finished border and road.
        rl.rl_draw_render_batch_active()
        self.pulse_value[0] = pulse
        rl.set_shader_value(self.shader, self.pulse_location, self.pulse_value, rl.ShaderUniformDataType.SHADER_UNIFORM_FLOAT)
        rl.rl_set_blend_factors(0x0307, 1, 0x8006)  # ONE_MINUS_DST_COLOR, ONE, FUNC_ADD
        rl.begin_blend_mode(rl.BlendMode.BLEND_CUSTOM)
        try:
          for src, dest in self.glow_tiles:
            rl.draw_texture_pro(self.texture, src, dest, self.zero, 0., rl.WHITE)
        finally:
          rl.end_blend_mode()
          self.pulse_value[0] = 0.
          rl.set_shader_value(self.shader, self.pulse_location, self.pulse_value, rl.ShaderUniformDataType.SHADER_UNIFORM_FLOAT)
    finally:
      rl.end_shader_mode()

  def _draw_software(self, rect, stroke, roundness, role, warning, single_lap, pulse, halves, animate):
    bounds = rect.x, rect.y, rect.width, rect.height, stroke, roundness
    resized = bounds != self.bounds
    changed = resized
    if resized:
      self.bounds = bounds
      self.layout(rect, stroke, roundness)
      self._software_tiles = [self._edge_tile(src, dst) for src, dst in self.tiles]
      self._software_halves = [[self._edge_tile(src, dst) for src, dst in group] for group in self.half_tiles]
      self._close_software_glow()
    if warning or (role not in COLORS and role != OFF):
      if warning or role != OVERRIDE:
        self.established_role = None
      if role != self.solid_role:
        self.sweep.role = self.sweep.started = None
        self.sweep.pixels[:, :3] = role
        self.solid_role = role
        changed = True
    elif resized or role != self.sweep.role or self.sweep.started is not None:
      self._update_sweep(role, resized, single_lap, animate)
      changed = True

    tint_key = tuple(None if tint is None else (tint.r, tint.g, tint.b) for tint in halves)
    if changed or tint_key != getattr(self, '_software_tint', None):
      self._software_tint = tint_key
      self._software_draw_tiles = []
      groups = ((self._software_tiles, None),) if halves == (None, None) else zip(self._software_halves, halves, strict=True)
      # Solid texels are whole RGBA words, opaque like every sweep sample, so they are copied as one uint32 each:
      # a sweep rebuilds every tile on each of its frames.
      sweep = self.sweep.pixels.view(np.uint32).reshape(-1)
      for tiles, tint in groups:
        for dest, solid_idx, partial_idx, solid_phase, partial_phase, coverage, pixels in tiles:
          flat = pixels.reshape(-1, 4)
          if tint is None:
            pixels.view(np.uint32).reshape(-1)[solid_idx] = sweep[solid_phase]
            flat[partial_idx, :3] = np.rint(self.sweep.pixels[partial_phase, :3] * coverage)
          else:
            pixels.view(np.uint32).reshape(-1)[solid_idx] = np.array((tint.r, tint.g, tint.b, 255), np.uint8).view(np.uint32)[0]
            flat[partial_idx, :3] = np.rint(np.array((tint.r, tint.g, tint.b)) * coverage)
          self._software_draw_tiles.append((dest, pixels))
    rl.cpu.target_raylib()
    for dest, pixels in self._software_draw_tiles:
      h, w = pixels.shape[:2]
      rl.cpu.blit(pixels, w, h, 4 * w, False, rl.Rectangle(0, 0, w, h), dest, self.zero, 0.0, rl.WHITE, False)

    intensity = round(min(abs(pulse) / .48, 1.0) * 255)
    if intensity and halves == (None, None):
      warm = pulse > 0
      tiles = self._software_glow.get(warm)
      if tiles is None:
        tiles = [self._glow_tile(src, dst, warm) for src, dst in self.glow_tiles]
        self._software_glow[warm] = tiles
      tint = rl.Color(255, 255, 255, intensity)
      for dest, source, texture in tiles:
        rl.draw_texture_pro(texture, source, dest, self.zero, 0., tint)
        if self._compact_boost and not warm:
          rl.draw_texture_pro(texture, source, dest, self.zero, 0., tint)

  def _close_software_glow(self):
    if self._gl_ready():
      for tiles in self._software_glow.values():
        for _, _, texture in tiles:
          rl.unload_texture(texture)
    self._software_glow.clear()

  def _tile_geometry(self, source, dest):
    w, h, radius, stroke = self.geometry
    dw, dh = max(1, round(dest.width)), max(1, round(dest.height))
    x = source.x / SAMPLES + (np.arange(dw, dtype=np.float32) + .5) * (source.width / SAMPLES / dw)
    y = source.y + (np.arange(dh, dtype=np.float32) + .5) * (source.height / dh)
    radius += stroke
    px, py = x[None, :] - .5, y[:, None] - .5
    qx, qy = abs(px) * w - w / 2 + radius, abs(py) * h - h / 2 + radius
    distance = np.maximum(qx, qy)
    # Only rounded corners need both axes. A straight edge uses the maximum alone.
    xs = np.flatnonzero(qx[0] > 0)
    ys = np.flatnonzero(qy[:, 0] > 0)
    if xs.size and ys.size:
      corners = np.ix_(ys, xs)
      distance[corners] = np.hypot(qx[0, xs][None, :], qy[ys, 0][:, None])
    distance -= radius
    return px, py, distance

  def _edge_tile(self, source, dest):
    w, h, _, stroke = self.geometry
    px, py, distance = self._tile_geometry(source, dest)
    divisor = .5 / np.maximum(np.maximum(abs(px), abs(py)), .00001)
    hx, hy = .5 + px * divisor, .5 + py * divisor
    perimeter = np.where(abs(py) >= abs(px),
                         np.where(py < 0, hx * w, w + h + (1 - hx) * w),
                         np.where(px > 0, w + hy * h, 2 * w + h + (1 - hy) * h))
    phase = np.rint((perimeter - w / 2) * SAMPLES / (2 * (w + h))).astype(np.int32) % SAMPLES
    outer = np.clip(.5 - distance, 0, 1)
    inner = np.rint(255 * np.clip(.5 + distance + stroke, 0, 1)).astype(np.uint8)
    coverage = (outer * (inner / 255)).ravel()
    solid = np.flatnonzero(coverage == 1)
    partial = np.flatnonzero((coverage > 0) & (coverage < 1))
    pixels = np.zeros((*distance.shape, 4), dtype=np.uint8)
    pixels[..., 3] = inner
    phase = phase.ravel()
    return dest, solid, partial, phase[solid], phase[partial], coverage[partial, None], pixels

  def _glow_tile(self, source, dest, warm):
    width, height, radius, stroke = self.geometry
    compact = self._compact_boost and not warm
    if warm:
      stops = ((179, 45, 49), (245, 87, 38), (255, 164, 56), (255, 236, 153))
    elif compact:
      stops = ((0, 160, 115), (38, 236, 125), (167, 255, 120), (226, 255, 183))
    else:
      stops = ((0, 117, 94), (30, 201, 105), (133, 246, 95), (224, 255, 166))
    w, h = max(1, round(dest.width)), max(1, round(dest.height))
    if fill_glow is not None and not self._compact_boost:
      pixels = np.zeros((h, w, 4), dtype=np.uint8)
      fill_glow(pixels, np.asarray(stops, dtype=np.uint8), source.x / SAMPLES, source.y,
                source.width / SAMPLES / w, source.height / h, width, height, radius, stroke)
    else:
      px, py, distance = self._tile_geometry(source, dest)
      u = 3 * np.clip(1 - (.74 * (px + .5) + .26 * (py + .5)), 0, 1)
      inner = -distance - stroke
      bezel = np.clip(-distance, 0, 1)
      if compact:
        rim = (.18 / .48) * np.clip(.5 + inner, 0, 1) * np.clip(2.5 - inner, 0, 1)
        amount = 1.5 * np.exp(-.5 * (np.maximum(inner - 2, 0) / 7)**2) + rim
      else:
        spread = height / 48
        amount = np.exp(-.5 * (np.maximum(inner, 0) / spread)**2)

      # Software Raylib ignores custom screen blend factors. Fade the glow through alpha.
      pixels = np.empty((h, w, 4), dtype=np.uint8)
      for index, channel in enumerate(zip(*stops, strict=True)):
        pixels[..., index] = np.rint(np.interp(u, np.arange(4), channel))
      pixels[..., 3] = np.rint(255 * .48 * bezel * amount)
    image = rl.Image(pixels, w, h, 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8)
    return dest, rl.Rectangle(0, 0, w, h), rl.load_texture_from_image(image)

  def close(self):
    self._close_software_glow()
    if self._gl_ready():
      if self.corner_mask is not None:
        rl.unload_texture(self.corner_mask)
      if self.texture is not None:
        rl.unload_texture(self.texture)
      if self.shader is not None:
        rl.unload_shader(self.shader)
    self.shader = self.texture = self.bounds = None
    self.corner_mask = self.corner_key = None
    self.boost_started = None
    self.boost_breath_end = 0.
    self.curve_started = self.curve_left = None
    self.cruise_mode = self.pending_since = None
    self.established_role = None
    self.solid_role = None
