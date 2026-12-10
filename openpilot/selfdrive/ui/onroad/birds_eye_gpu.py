"""GPU drawing for the 3D drive render: one shader program and a handful of draw calls per frame.

The renderer still builds its ground geometry (road, lane lines, path, marks) as strip and fan op lists, once per model
frame. Instead of replaying each op as its own raylib call every frame, this module turns an op list into one vertex
array the first time it is seen, joins the frame's arrays into a single triangle strip (degenerate triangles bridge
the pieces) and draws it in one call. Map tiles become one static buffer each, built on the tile reader's thread.
Cars are real meshes drawn with depth testing and lit per pixel, so nothing is projected or sorted on the CPU.

The shader also carries the look, at no CPU cost: ribbons get anti-aliased edges from a per-vertex "across"
coordinate, the path glows and a soft pulse flows along it with the car's speed, shadows and lead previews are
rounded rectangles evaluated per pixel on a four-vertex quad, buildings get a height gradient and floor lines, the
map fades into the dark with distance, and car bodies get specular highlights, a fresnel rim and a sky reflection.
"""
from __future__ import annotations

import ctypes
import math
import platform

import numpy as np

# One vertex layout for everything, 11 float32 columns (44 bytes): position x, y, z; the colour's four bytes packed
# into one column; (across, along) for ribbons or local metres for shapes; (kind, kind parameter); normal for lit
# meshes. Plain float32 rows, not a structured dtype: numpy joins those many times faster.
COLUMNS, COLOUR = 11, 3
POS, UV, KIND, NORMAL = slice(0, 3), slice(4, 6), slice(6, 8), slice(8, 11)
FLAT, PATH, GLOW, SOFT, OUTLINE = 0.0, 1.0, 2.0, 3.0, 4.0   # ground kinds (the kind column)
MODE_GROUND, MODE_BUILDING, MODE_CAR = 0.0, 1.0, 2.0         # per draw (uniform)
BODY, GLASS, LIGHT = 0, 1, 2                                 # car parts (the kind parameter column of car meshes)
GL_TRIANGLES, GL_TRIANGLE_STRIP = 4, 5
GL_DEPTH_BUFFER_BIT = 0x100
RL_FLOAT, RL_UNSIGNED_BYTE = 0x1406, 0x1401
UNIFORM_VEC4 = 3
SMOOTH_ANGLE = math.radians(42.0)  # car mesh normals are averaged across edges flatter than this

_HEADER = "#version 330 core\n" if platform.system() == "Darwin" else "#version 300 es\nprecision highp float;\n"

VERTEX_SHADER = _HEADER + """
in vec3 vertexPosition;
in vec4 vertexColor;
in vec2 vertexTexCoord;
in vec2 vertexTexCoord2;
in vec3 vertexNormal;
uniform mat4 mvp;
uniform mat4 model;
out vec4 vColor;
out vec2 vUV;
out vec2 vKind;
out vec3 vWorld;
out vec3 vNormal;
void main() {
  vec4 world = model * vec4(vertexPosition, 1.0);
  vWorld = world.xyz;
  vNormal = mat3(model) * vertexNormal;
  vColor = vertexColor;
  vUV = vertexTexCoord;
  vKind = vertexTexCoord2;
  gl_Position = mvp * world;
}
"""

FRAGMENT_SHADER = _HEADER + """
in vec4 vColor;
in vec2 vUV;
in vec2 vKind;
in vec3 vWorld;
in vec3 vNormal;
out vec4 finalColor;
uniform vec4 tint;      // rgb multiplier, alpha
uniform vec4 params;    // time (s), flow (m/s), fog start (m), fog end (m)
uniform vec4 eye;       // camera position (car frame), draw mode
uniform vec4 fogCentre; // fog centre x, y; flow strength; where the path's halo starts (m)
uniform vec4 shape;     // unused, unused, unused, outline width (m)
uniform vec4 carBody;   // rgb, unused
uniform vec4 carGlass;  // rgb, unused
uniform vec4 carLight;  // rgb, glow 0..1
const vec3 LIGHT_DIR = vec3(-0.3374, -0.2892, 0.8676);
const vec3 HAZE = vec3(0.02, 0.025, 0.04);

float roundBox(vec2 p, vec2 b, float r) {
  vec2 q = abs(p) - b + r;
  return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

void main() {
  vec4 c = vColor;
  float mode = eye.w;
  float fog = smoothstep(params.z, params.w, length(vWorld.xy - fogCentre.xy));
  if (mode < 0.5) {
    float kind = vKind.x;
    if (kind < 1.5) {
      // ribbons: across is -1 at one side and +1 at the other; fans carry 0 and skip this
      float a = abs(vUV.x);
      float w = fwidth(vUV.x);
      if (w > 0.0) c.a *= clamp((1.0 - a) / w + 0.5, 0.0, 1.0);  // anti-aliased, centred on the true edge
      if (kind > 0.5) {
        // the path: brighter down its middle, and while engaged a pulse of chevrons flowing ahead
        float f = fract((vUV.y - a * 1.4 - params.x * params.y) / 9.0);
        float band = smoothstep(0.0, 0.1, f) * (1.0 - smoothstep(0.1, 0.38, f)) * fogCentre.z;
        c.rgb = mix(c.rgb * (0.8 + 0.3 * (1.0 - a * a)), vec3(1.0), band * 0.3);
        c.a *= 0.8 + 0.35 * band;
      } else {
        c.rgb *= 0.9 + 0.12 * (1.0 - a * a);  // a slight crown: ribbons lighter down their middle
      }
    } else if (kind < 2.5) {
      float a = 1.0 - abs(vUV.x);  // glow: a soft halo, brightest at the middle, fading in from where it starts
      c.a *= a * a * smoothstep(fogCentre.w, fogCentre.w + 4.0, vUV.y);
    } else if (kind < 3.5) {
      float d = roundBox(vUV, vNormal.xy, vNormal.z);  // soft rounded rectangle: shadows, glows (size in the normal)
      c.a *= 1.0 - smoothstep(-vKind.y, vKind.y, d);
    } else {
      float d = roundBox(vUV, vNormal.xy, vNormal.z);  // outline with a faint fill (lead previews)
      float w = fwidth(d);
      float ring = 1.0 - smoothstep(shape.w * 0.5, shape.w * 0.5 + 1.5 * w, abs(d));
      c.a *= max(ring, d < 0.0 ? 0.22 : 0.0);
    }
    c.a *= 1.0 - fog;
  } else if (mode < 1.5) {
    // buildings: darker at the foot, floor lines up the walls, lost in the haze far away
    float h = clamp(vWorld.z / 28.0, 0.0, 1.0);
    c.rgb *= 0.58 + 0.55 * h;
    c.rgb *= 0.9 + 0.1 * smoothstep(0.0, 0.07, fract(vWorld.z / 3.6));
    c.rgb = mix(c.rgb, HAZE, fog * 0.92);
  } else {
    vec3 n = normalize(vNormal);
    vec3 v = normalize(eye.xyz - vWorld);
    if (dot(n, v) < 0.0) n = -n;
    float part = vKind.y;
    float diffuse = max(dot(n, LIGHT_DIR), 0.0);
    float spec = pow(max(dot(n, normalize(LIGHT_DIR + v)), 0.0), part < 0.5 ? 40.0 : 90.0);
    float fresnel = pow(1.0 - max(dot(n, v), 0.0), 3.0);
    vec3 r = reflect(-v, n);
    vec3 env = mix(vec3(0.04, 0.05, 0.07), vec3(0.62, 0.7, 0.84), smoothstep(-0.15, 0.55, r.z));
    vec3 col;
    if (part < 0.5) {
      col = carBody.rgb * (0.38 + 0.66 * diffuse) + env * (0.08 + 0.42 * fresnel) + vec3(spec * 0.6);
    } else if (part < 1.5) {
      col = carGlass.rgb * 0.7 + env * (0.22 + 0.55 * fresnel) + vec3(spec * 0.9);
    } else {
      col = carLight.rgb * (0.75 + 0.6 * carLight.a);
    }
    c = vec4(col, 1.0);
  }
  finalColor = vec4(c.rgb * tint.rgb, c.a * tint.a);
}
"""


class Matrix(ctypes.Structure):
  """raylib's Matrix: its 16 floats in memory order are the rows of the matrix as written on paper."""
  _fields_ = [(f"m{i}", ctypes.c_float) for i in (0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15)]


def matrix(m: np.ndarray) -> Matrix:
  return Matrix(*np.asarray(m, dtype=np.float32).ravel().tolist())


def placement(x: float, y: float, heading: float) -> np.ndarray:
  """4x4 transform of a body at (x, y) on the road turned by heading (x forward, y right, z up)."""
  c, s = math.cos(heading), math.sin(heading)
  m = np.eye(4)
  m[:2, :2] = ((c, -s), (s, c))
  m[0, 3], m[1, 3] = x, y
  return m


# ---- vertex arrays ---------------------------------------------------------------------------------

def _vertices(n: int) -> np.ndarray:
  return np.zeros((n, COLUMNS), dtype=np.float32)


def pack(rgba) -> int:
  """RGBA (0..255, alpha may be fractional) as the uint32 whose little-endian bytes are r, g, b, a."""
  r, g, b, a = (max(0, min(255, round(float(c)))) for c in rgba)
  return r | g << 8 | b << 16 | a << 24


def pack_rows(rgba: np.ndarray) -> np.ndarray:
  c = np.clip(np.rint(np.asarray(rgba, dtype=np.float64)), 0, 255).astype(np.uint32)
  return c[..., 0] | c[..., 1] << 8 | c[..., 2] << 16 | c[..., 3] << 24


def set_colour(v: np.ndarray, rgba) -> None:
  """Write the colour column through a uint32 view, so the packed bits are never read as a float."""
  v.view(np.uint32)[..., COLOUR] = pack(rgba) if np.ndim(rgba) == 1 else pack_rows(rgba)


def ribbon(points: np.ndarray, rgba, kind: float = FLAT, parameter: float = 0.0) -> np.ndarray:
  """A strip of interleaved [L0, R0, L1, R1, ..] ground points: across -1 on the left, +1 on the right, along = x."""
  pts = np.asarray(points, dtype=np.float32).reshape(-1, 2)
  v = _vertices(pts.shape[0])
  v[:, 0:2] = pts
  set_colour(v, rgba)
  v[0::2, 4] = -1.0
  v[1::2, 4] = 1.0
  v[:, 5] = pts[:, 0]
  v[:, 6], v[:, 7] = kind, parameter
  return v


def fan(points: np.ndarray, rgba) -> np.ndarray:
  """A convex polygon (fan order) as a strip: 0, 1, n-1, 2, n-2, .."""
  pts = np.asarray(points, dtype=np.float32).reshape(-1, 2)
  n = pts.shape[0]
  order = [0]
  lo, hi = 1, n - 1
  while lo <= hi:
    order.append(lo)
    if hi != lo:
      order.append(hi)
    lo, hi = lo + 1, hi - 1
  v = _vertices(n)
  v[:, 0:2] = pts[order]
  set_colour(v, rgba)
  return v


def shape_quad(x: float, y: float, heading: float, size: tuple[float, float, float], rgba, kind: float,
               parameter: float = 0.0, reach: float = 0.0) -> np.ndarray:
  """Four vertices covering a rounded rectangle of size (half length, half width, corner radius) on the road, reach
  metres beyond it for a soft edge. uv is the local position in metres and the normal carries the size, so the
  fragment shader draws the shape exactly, whatever the quad."""
  half_length, half_width = size[0] + reach, size[1] + reach
  local = np.array([(-half_length, -half_width), (-half_length, half_width), (half_length, -half_width),
                    (half_length, half_width)])
  c, s = math.cos(heading), math.sin(heading)
  v = _vertices(4)
  v[:, 0] = x + local[:, 0] * c - local[:, 1] * s
  v[:, 1] = y + local[:, 0] * s + local[:, 1] * c
  v[:, UV] = local
  v[:, NORMAL] = size
  set_colour(v, rgba)
  v[:, 6], v[:, 7] = kind, parameter
  return v


def join(parts) -> np.ndarray:
  """One triangle strip from many: each piece is bridged to the next by repeating its last and the next one's
  first vertex (zero-area triangles)."""
  parts = [p for p in parts if p is not None and len(p)]
  if not parts:
    return _vertices(0)
  pieces = [parts[0]]
  for part in parts[1:]:
    pieces += [pieces[-1][-1:], part[:1], part]
  return np.concatenate(pieces)


def car_vertices(mesh) -> np.ndarray:
  """A triangle list of a birds_eye_renderer.CarMesh, with normals averaged across its gentler edges so the body
  shades smoothly and its creases stay sharp; kind[1] is the face's part."""
  tris, normals, parts = [], [], []
  for f in range(len(mesh.parts)):
    idx = mesh.index[mesh.starts[f]:mesh.starts[f + 1]]
    for k in range(1, len(idx) - 1):
      tris.append((idx[0], idx[k], idx[k + 1]))
      normals.append(mesh.normals[f])
      parts.append(mesh.parts[f])
  tris = np.asarray(tris)
  face_n = np.asarray(normals, dtype=np.float64)
  parts = np.asarray(parts)
  corners = mesh.vertices[tris.reshape(-1)]                 # (3T, 3)
  corner_n = np.repeat(face_n, 3, axis=0)
  corner_part = np.repeat(parts, 3)
  keys = np.round(corners / 1e-3).astype(np.int64)
  smooth = np.empty_like(corner_n)
  groups: dict = {}
  for i, key in enumerate(map(tuple, keys)):
    groups.setdefault(key, []).append(i)
  cos_limit = math.cos(SMOOTH_ANGLE)
  for members in groups.values():
    m = np.asarray(members)
    ns = corner_n[m]
    for j, i in enumerate(m):
      near = (ns @ ns[j] >= cos_limit) & (corner_part[m] == corner_part[i])
      total = ns[near].sum(axis=0)
      smooth[i] = total / max(np.linalg.norm(total), 1e-9)
  v = _vertices(corners.shape[0])
  v[:, POS] = corners
  v[:, NORMAL] = smooth
  set_colour(v, (255, 255, 255, 255))
  v[:, 7] = corner_part
  return v


# ---- the GL side ---------------------------------------------------------------------------------

class Mesh:
  """A vertex buffer on the GPU: a VAO, its VBO, how many vertices, and how they are drawn."""
  __slots__ = ('vao', 'vbo', 'count', 'capacity', 'primitive')

  def __init__(self, vao, vbo, count, capacity, primitive):
    self.vao, self.vbo, self.count, self.capacity, self.primitive = vao, vbo, count, capacity, primitive


class GpuPass:
  """The shader, its uniforms and the buffers. Bound on first use; raises OSError where the GL calls are missing."""

  def __init__(self, library_path: str):
    from openpilot.starpilot.ui.raylib import rl
    lib = ctypes.CDLL(library_path)

    def bind(name, *argtypes, restype=None, source=lib):
      function = getattr(source, name)
      function.argtypes, function.restype = argtypes, restype
      return function
    u, i, b, p = ctypes.c_uint, ctypes.c_int, ctypes.c_bool, ctypes.c_void_p
    self.load_vao = bind("rlLoadVertexArray", restype=u)
    self.load_vbo = bind("rlLoadVertexBuffer", p, i, b, restype=u)
    self.update_vbo = bind("rlUpdateVertexBuffer", u, p, i, i)
    # The last argument is a pointer in raylib 5.0 and an int offset in 5.5: passed pointer-sized, both read it right.
    self.attribute = bind("rlSetVertexAttribute", u, i, i, b, i, p)
    self.enable_attribute = bind("rlEnableVertexAttribute", u)
    self.enable_vao = bind("rlEnableVertexArray", u, restype=b)
    self.disable_vao = bind("rlDisableVertexArray")
    self.enable_vbo = bind("rlEnableVertexBuffer", u)
    self.disable_vbo = bind("rlDisableVertexBuffer")
    self.unload_vao = bind("rlUnloadVertexArray", u)
    self.unload_vbo = bind("rlUnloadVertexBuffer", u)
    self.enable_shader = bind("rlEnableShader", u)
    self.disable_shader = bind("rlDisableShader")
    self.location = bind("rlGetLocationUniform", u, ctypes.c_char_p, restype=i)
    self.uniform = bind("rlSetUniform", i, p, i, i)
    self.uniform_matrix = bind("rlSetUniformMatrix", i, Matrix)
    self.projection = bind("rlGetMatrixProjection", restype=Matrix)
    self.depth_on = bind("rlEnableDepthTest")
    self.depth_off = bind("rlDisableDepthTest")
    self.flush = bind("rlDrawRenderBatchActive")
    gl = None
    for name in (library_path, None, "/System/Library/Frameworks/OpenGL.framework/OpenGL", "libGLESv2.so.2", "libGLESv2.so", "libGL.so.1"):
      try:
        candidate = ctypes.CDLL(name)
        candidate.glDrawArrays, candidate.glClear, candidate.glGetIntegerv  # noqa: B018 - all three must exist
      except (OSError, AttributeError):
        continue
      gl = candidate
      break
    if gl is None:
      raise OSError("no GL entry points")
    self.draw_arrays = bind("glDrawArrays", u, i, i, source=gl)
    self.clear = bind("glClear", u, source=gl)
    self.get_integer = bind("glGetIntegerv", u, ctypes.POINTER(ctypes.c_int), source=gl)
    self.shader = rl.load_shader_from_memory(VERTEX_SHADER, FRAGMENT_SHADER)
    self.program = int(self.shader.id)
    if not self.program or self.program == int(rl.rl_get_shader_id_default()):
      raise OSError("3D drive render shader did not compile")
    self.loc = {name: self.location(self.program, name.encode()) for name in
                ('mvp', 'model', 'tint', 'params', 'eye', 'fogCentre', 'shape', 'carBody', 'carGlass', 'carLight')}
    self.stream: Mesh | None = None
    self._eye = (0.0, 0.0, 10.0)

  # buffers
  def _layout(self) -> None:
    stride = (4 * COLUMNS)
    for location, size, kind, normalized, offset in ((0, 3, RL_FLOAT, False, 0), (3, 4, RL_UNSIGNED_BYTE, True, 12),
                                                     (1, 2, RL_FLOAT, False, 16), (5, 2, RL_FLOAT, False, 24),
                                                     (2, 3, RL_FLOAT, False, 32)):
      self.attribute(location, size, kind, normalized, stride, offset)
      self.enable_attribute(location)

  def upload(self, vertices: np.ndarray, primitive: int = GL_TRIANGLE_STRIP, dynamic: bool = False, capacity: int = 0) -> Mesh:
    data = np.ascontiguousarray(vertices, dtype=np.float32)
    size = max(data.nbytes, capacity * (4 * COLUMNS), (4 * COLUMNS))
    vao = self.load_vao()
    self.enable_vao(vao)
    if size > data.nbytes:  # room to grow: allocate, then fill
      vbo = self.load_vbo(None, size, dynamic)
      if data.nbytes:
        self.update_vbo(vbo, data.ctypes.data, data.nbytes, 0)
    else:
      vbo = self.load_vbo(data.ctypes.data, size, dynamic)
    self._layout()
    self.disable_vao()
    self.disable_vbo()
    return Mesh(vao, vbo, len(data), size // (4 * COLUMNS), primitive)

  def release(self, mesh: Mesh | None) -> None:
    if mesh is not None:
      self.unload_vao(mesh.vao)
      self.unload_vbo(mesh.vbo)

  def stream_upload(self, vertices: np.ndarray) -> Mesh | None:
    """The frame's ground strip in the one dynamic buffer."""
    if not len(vertices):
      if self.stream is not None:
        self.stream.count = 0
      return self.stream
    data = np.ascontiguousarray(vertices, dtype=np.float32)
    if self.stream is None or len(data) > self.stream.capacity:
      self.release(self.stream)
      self.stream = self.upload(data, dynamic=True, capacity=max(4096, int(len(data) * 1.5)))
    else:
      self.enable_vbo(self.stream.vbo)
      self.update_vbo(self.stream.vbo, data.ctypes.data, data.nbytes, 0)
      self.disable_vbo()
      self.stream.count = len(data)
    return self.stream

  # drawing
  def _vec4(self, name: str, *values) -> None:
    location = self.loc[name]
    if location >= 0:
      self.uniform(location, (ctypes.c_float * 4)(*values), UNIFORM_VEC4, 1)

  def begin(self, camera: np.ndarray, eye, time_s: float, fog: tuple[float, float], fog_centre: tuple[float, float],
            flow: float = 0.0, flow_strength: float = 0.0, halo_start: float = 0.0) -> None:
    """Start drawing with the camera (car frame -> clip space) for this frame; raylib's own batch is flushed first."""
    self.flush()
    self.enable_shader(self.program)
    self.uniform_matrix(self.loc['mvp'], matrix(camera))
    self._eye = tuple(float(v) for v in eye)
    self._vec4('params', time_s % 3600.0, flow, fog[0], fog[1])
    self._vec4('fogCentre', fog_centre[0], fog_centre[1], flow_strength, halo_start)
    self.mode(MODE_GROUND)

  def mode(self, mode: float, tint=(1.0, 1.0, 1.0, 1.0)) -> None:
    self._vec4('eye', *self._eye, mode)
    self._vec4('tint', *tint)

  def shape(self, half_length: float, half_width: float, radius: float, outline: float) -> None:
    self._vec4('shape', half_length, half_width, radius, outline)

  def car_colours(self, body, glass, light, glow: float) -> None:
    self._vec4('carBody', *(c / 255 for c in body[:3]), 0.0)
    self._vec4('carGlass', *(c / 255 for c in glass[:3]), 0.0)
    self._vec4('carLight', *(c / 255 for c in light[:3]), glow)

  def draw(self, mesh: Mesh | None, model: np.ndarray | None = None, count: int | None = None) -> None:
    if mesh is None or not (mesh.count if count is None else count):
      return
    self.uniform_matrix(self.loc['model'], matrix(np.eye(4) if model is None else model))
    if not self.enable_vao(mesh.vao):
      self.enable_vbo(mesh.vbo)
      self._layout()
    self.draw_arrays(mesh.primitive, 0, mesh.count if count is None else count)
    self.disable_vao()
    self.disable_vbo()

  def draw_with(self, bind, count: int, model: np.ndarray) -> None:
    """A triangle list in another module's buffers (bind() binds them), placed by model."""
    if count <= 0:
      return
    self.uniform_matrix(self.loc['model'], matrix(model))
    bind()
    self.draw_arrays(GL_TRIANGLES, 0, count)
    self.disable_vao()
    self.disable_vbo()

  def depth(self, on: bool, clear: bool = False) -> None:
    if clear:
      self.clear(GL_DEPTH_BUFFER_BIT)
    (self.depth_on if on else self.depth_off)()

  def depth_bits(self) -> int:
    value = ctypes.c_int(-1)
    self.get_integer(0x0D56, ctypes.byref(value))  # GL_DEPTH_BITS; -1 where a core profile does not answer
    return value.value

  def end(self) -> None:
    self.depth_off()
    self.disable_shader()
