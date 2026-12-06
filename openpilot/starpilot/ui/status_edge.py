"""Retained status border. Only a moving sweep updates the one-row color texture."""

from functools import lru_cache
import math

import numpy as np

from openpilot.starpilot.ui import clip
from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import GL_VERSION

LAP = 1.025
TAIL = 0.48
BOOST_DURATION = 1.2
BOOST_TAIL = 0.115  # Fraction of a lap behind the head.
BOOST_BASE = np.array((159, 119, 77), dtype=np.float32)
BOOST_BODY = np.array((255, 220, 83), dtype=np.float32)
BOOST_GLINT = np.array((255, 250, 219), dtype=np.float32)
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


class Sweep:
  def __init__(self):
    self.single_lap = False
    self.role = self.started = None
    self.boosting = False
    self.pixels = np.full((SAMPLES, 4), 255, dtype=np.uint8)
    self.origin = self.pixels[:, :3].copy()

  def select(self, role, diagonal, now, *, resized=False, single_lap=False):
    if role != self.role:
      self.single_lap = single_lap
      self.origin[:] = self.pixels[:, :3]
      self.boosting = False
      self.started = None if self.role is None or role not in COLORS else now
      self.role = role
    elif not resized:
      return
    self.static = ramp(role)[((1.0 - diagonal) * 511).astype(int)] if role in COLORS else role
    if self.started is None:
      self.pixels[:, :3] = self.static

  def start_boost(self, now):
    self.single_lap = False
    self.boosting = True
    self.last_boost_lap = self.boost_off_since = None
    self.origin[:] = self.pixels[:, :3]
    self.started = now

  def stop_boost(self):
    self.boosting = False
    self.started = None
    self.pixels[:, :3] = self.static

  def advance(self, now, *, boost_active=True):
    if self.started is None:
      return
    elapsed = max(0.0, now - self.started)
    if self.boosting:
      head = elapsed / BOOST_DURATION
      if boost_active:
        self.last_boost_lap = self.boost_off_since = None
      elif self.boost_off_since is None:
        self.boost_off_since = now
      if self.boost_off_since is not None and now - self.boost_off_since >= CRUISE_DWELL and self.last_boost_lap is None:
        self.last_boost_lap = max(1, math.ceil(head))
      handoff = None if self.last_boost_lap is None else self.started + self.last_boost_lap * BOOST_DURATION
      if handoff is not None and now >= handoff + BOOST_TAIL * BOOST_DURATION:
        self.started = handoff
        self.origin[:] = BOOST_BASE
        self.boosting = False
        elapsed = max(0.0, now - self.started)
    if self.boosting:
      age = head - PHASE
      behind = np.where(age < 0, age, age % 1)
      if self.last_boost_lap is not None and head >= self.last_boost_lap:
        # The head has crossed noon. Only the trailing portion of this pass remains.
        behind = age - (self.last_boost_lap - 1)
      onset = smooth(behind / 0.026)
      tail = onset * (1 - smooth(behind / BOOST_TAIL))
      glint = onset * np.clip(sum(strength * np.exp(-((behind - offset) / 0.017) ** 2)
                                 for offset, strength in ((.014, .9), (.061, .42), (.09, .25))), 0, 1)
      glint *= 1 - smooth((behind - .095) / (BOOST_TAIL - .095))
      base = self.origin + (BOOST_BASE - self.origin) * smooth(age / BOOST_TAIL)[:, None]
      color = base + (BOOST_BODY - base) * (.85 * tail[:, None])
      color += (BOOST_GLINT - color) * glint[:, None]
      if self.last_boost_lap is not None:
        # Feather the endpoint only as the final moving highlight reaches it.
        edge = smooth((1 - PHASE) / .025)
        arrival = smooth((head - self.last_boost_lap + .025) / .025)
        color = base + (color - base) * (1 - arrival * (1 - edge))[:, None]
      if handoff is not None and now >= handoff:
        # Green leaves noon while the last champagne tail is still approaching it.
        self._advance_slingshot(now - handoff, color)
      else:
        self.pixels[:, :3] = np.rint(color)
      return
    self._advance_slingshot(elapsed, self.origin)

  def _advance_slingshot(self, elapsed, background):
    n = elapsed / LAP
    if self.single_lap:
      # The head makes one turn. Its trailing edge paints the resting gradient.
      width = 0.24
      if n < 1 + width:
        head = n - 0.16 * math.sin(math.pi * min(n, 1)) ** 2
        age = head - PHASE
        heat = smooth(age / .035) * (1 - smooth(age / width))
        moving = ramp(self.role)[(511 * heat).astype(int)]
        color = moving + (self.static.astype(float) - moving) * smooth(age / width)[:, None]
        alpha = smooth(age / .025)[:, None]
        self.pixels[:, :3] = np.rint(background + (color - background) * alpha)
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
    last = age >= 2
    behind = np.where(last, age - 2, age % 1)
    incoming = (age >= 1) * smooth((PHASE - 0.90) / 0.10)
    closing = np.where(last, 1.0, incoming)
    width = TAIL * (1 - 0.85 * closing * smooth(head - 2))
    body = 1 - smooth(behind / width)
    heat = smooth(behind / np.minimum(0.036, 0.18 * width)) * (body + (1 - body) * closing)
    color = ramp(self.role)[(511 * heat).astype(int)]
    settle = closing * (1 - body)
    settle += last * (1 - settle) * np.maximum(incoming, 1 - (1 - smooth(dock))**2)
    color = color + (self.static.astype(float) - color) * settle[:, None]
    origin = smooth(PHASE / 0.024)
    alpha = smooth(age / 0.018) * (origin + (1 - origin) * smooth((age - 1) / 0.018))
    self.pixels[:, :3] = np.rint(background + (color - background) * alpha[:, None])


# UVs stay local under every camera, projection and preview transform.
FRAGMENT = (
  GL_VERSION
  + """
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
    float delta = max(-d-geometry.w, 0.0) / (size.y/48.0);
    finalColor = vec4(tint/255.0 * abs(curvePulse) * exp(-.5*delta*delta) * clamp(-d,0.0,1.0), 0.0);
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
)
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
  def __init__(self):
    self.shader = self.texture = self.bounds = None
    self.corner_mask = self.corner_key = None
    self.cruise_mode = self.pending_since = None
    self.established_role = None
    self.release_sweep = False
    self.solid_role = None
    self.failed = False
    self.sweep = Sweep()
    self.boost_active = False
    self.curve_kind = 0
    self.curve_started = self.curve_left = None

  def prepare(self):
    if self.shader is not None or self.failed or not rl.is_window_ready():
      return
    self.shader = rl.load_shader_from_memory(VERTEX, FRAGMENT)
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
      if now - self.pending_since < CRUISE_DWELL or (self.sweep.started is not None and not self.sweep.boosting):
        return self.cruise_mode, False
      single_lap = True
    self.cruise_mode = role
    self.pending_since = None
    return role, single_lap

  def curve_pulse(self, curvature, now):
    if curvature is None:
      if self.curve_kind and self.curve_left is None:
        self.curve_left = now
      if self.curve_left is not None and now - self.curve_left >= CRUISE_DWELL:
        self.curve_kind = 0
        self.curve_started = self.curve_left = None
      return 0.
    # Promote once per curve at the orange end of the existing severity scale.
    kind = 2 if curvature >= .0122 else 1
    if self.curve_left is not None and now - self.curve_left >= CRUISE_DWELL:
      self.curve_kind = 0
    if kind > self.curve_kind:
      self.curve_started = now
      self.curve_kind = kind
    self.curve_left = None
    if self.curve_started is None:
      return 0.
    elapsed = now - self.curve_started
    if elapsed >= 19 / 6:
      self.curve_started = None
      return 0.
    phase = elapsed % (2 / 3)
    strength = .48 * math.sin(2 * math.pi * phase)**2 if phase < .5 else 0.
    return strength if self.curve_kind == 2 else -strength

  def draw(self, rect, segments, stroke, color, warning, *, curvature=None, longitudinal_active=False, boost=False, finish_boost=True, roundness=0.12, halves=(None, None)):
    role = color.r, color.g, color.b
    pulse = 0.
    if warning or role not in (CRUISE, EXPERIMENTAL, OFF, (255, 105, 180)):
      self.curve_kind = 0
      self.curve_started = self.curve_left = None
    elif curvature is not None or self.curve_kind:
      pulse = self.curve_pulse(curvature, rl.get_time())
      if curvature is not None and self.curve_kind == 2 and longitudinal_active and role in (CRUISE, EXPERIMENTAL):
        role = EXPERIMENTAL
        boost = finish_boost = False
    role, single_lap = self.cruise_handoff(role, longitudinal_active and not warning)
    if role != (color.r, color.g, color.b):
      color = rl.Color(*role, color.a)
    boost_changed = self.boost_active != boost
    self.boost_active = boost
    self.prepare()
    if self.texture is None:
      if not rl.is_window_ready():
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
      self.release_sweep = False
      if warning or role != OVERRIDE:
        self.established_role = None
      if role != self.solid_role:
        self.sweep.role = self.sweep.started = None
        self.sweep.boosting = False
        self.sweep.pixels[:, :3] = role
        rl.update_texture(self.texture, self.sweep.pixels)
        self.solid_role = role
    elif resized or role != self.sweep.role or self.sweep.started is not None or boost_changed:
      from_override = self.solid_role == OVERRIDE
      self.solid_role = None
      now = rl.get_time()
      if self.sweep.boosting and (not finish_boost or role != self.sweep.role):
        self.sweep.stop_boost()
      if self.sweep.role != role:
        self.release_sweep = False
      self.sweep.select(role, self.diagonal, now, resized=resized, single_lap=single_lap)
      if from_override and role in COLORS and self.established_role not in (None, role):
        self.release_sweep = True
        self.sweep.started = now
      self.established_role = role
      if boost and not self.sweep.boosting and role in COLORS and not self.release_sweep:
        self.sweep.start_boost(now)
      self.sweep.advance(now, boost_active=boost)
      if self.sweep.started is None:
        if self.release_sweep and boost:
          self.sweep.start_boost(now)
        self.release_sweep = False
      rl.update_texture(self.texture, self.sweep.pixels)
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

  def close(self):
    if rl.is_window_ready():
      if self.corner_mask is not None:
        rl.unload_texture(self.corner_mask)
      if self.texture is not None:
        rl.unload_texture(self.texture)
      if self.shader is not None:
        rl.unload_shader(self.shader)
    self.shader = self.texture = self.bounds = None
    self.corner_mask = self.corner_key = None
    self.curve_kind = 0
    self.curve_started = self.curve_left = None
    self.cruise_mode = self.pending_since = None
    self.established_role = None
    self.release_sweep = False
    self.solid_role = None
