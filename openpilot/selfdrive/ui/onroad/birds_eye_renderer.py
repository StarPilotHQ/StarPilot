"""Birds-eye view of the model's road, plan and leads: a 3D chase camera above and behind the car.

The road is drawn by raylib through a camera matrix (birds_eye_math.view_params): for the ground pass the camera
is raylib's modelview, so road fill, lane lines, edges, path, shadows and the ego's glow are plain 2D raylib
shapes in meters (x forward, y right) that the GPU projects onto the ground plane. Their geometry is resampled
onto one forward-distance grid, built once per model frame and replayed from cache; the camera moving (the
speed zoom gliding) changes one matrix and rebuilds nothing. Cars are low-poly bodies whose few dozen vertices
go through the same matrix on the CPU, drawn as flat-shaded fans in painter's order, so no depth buffer is used.
Labels and the speed-limit sign are ordinary 2D drawing in pixels.

The look is StarPilot's: a solid black background, no gradients, labels as outlined text like the camera's lead info,
and the overlay card in the StarPilot widget wash.

Drawing cost: a frame issues O(ribbons) C calls, not O(vertices). Each road edge, lane line and the road fill is
one single-coloured DrawTriangleStrip per valid run (each line ends at its own distance, bem.line_rows) and the
path is one strip, both ending in a hard cut; with SOFT_ENDS on (it is off) a few constant-alpha strips step
through a soft end instead. Only the per-row colour modes (experimental accel tint, rainbow, colour gradient) replay per-vertex
quads, for the path alone. A car is one DrawTriangleFan per face that looks toward the camera (about ten).
"""
from collections.abc import Callable
import ctypes
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import chain, repeat, starmap
import collections
import math
import operator
import os
import time
from types import SimpleNamespace
from typing import NamedTuple

import numpy as np

from openpilot.selfdrive.ui.onroad import birds_eye_ego as bee
from openpilot.selfdrive.ui.onroad import birds_eye_fuse as bef
from openpilot.selfdrive.ui.onroad import birds_eye_gpu as beg
from openpilot.selfdrive.ui.onroad import birds_eye_math as bem
from openpilot.selfdrive.ui.onroad.birds_eye_objects import ObjectLayer
from openpilot.selfdrive.ui.onroad.birds_eye_stats import ViewStats
from openpilot.starpilot.navigation import scenery as _scenery
from openpilot.starpilot.render_objects.classes import CYCLIST, PERSON, STOP_SIGN, TRAFFIC_LIGHT, VEHICLE
from openpilot.starpilot.ui.raylib import native_library_path, rl
from openpilot.system.ui.lib.shader_polygon import Gradient
from openpilot.system.ui.widgets import Widget


class _CColor(ctypes.Structure):
  _fields_ = [(channel, ctypes.c_ubyte) for channel in "rgba"]


class _CMatrix(ctypes.Structure):
  """raylib's Matrix: its 16 floats in memory order are the rows of the matrix as written on paper."""
  _fields_ = [(f"m{i}", ctypes.c_float) for i in (0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15)]


class _Raw:
  """The C functions of the raylib library the UI runs on, looked up by name in that same library (as the native
  extension does), so an op replays a point buffer and a prebuilt Color with no argument conversion. The nanobind
  bindings have no rlColor4ub, back-face culling or modelview calls, and their strip and fan calls take a Python
  sequence."""

  def __init__(self, path: str):
    library = ctypes.CDLL(path)

    def bind(name: str, *argtypes, restype=None):
      function = getattr(library, name)
      function.argtypes, function.restype = argtypes, restype
      return function

    integer, color = ctypes.c_int, _CColor
    self.DrawTriangleStrip = bind("DrawTriangleStrip", ctypes.c_void_p, integer, color)
    self.DrawTriangleFan = bind("DrawTriangleFan", ctypes.c_void_p, integer, color)
    self.rlColor4ub = bind("rlColor4ub", *[ctypes.c_ubyte] * 4)
    self.rlVertex2f = bind("rlVertex2f", ctypes.c_float, ctypes.c_float)
    self.rlTexCoord2f = bind("rlTexCoord2f", ctypes.c_float, ctypes.c_float)
    self.rlBegin = bind("rlBegin", integer)
    self.rlEnd = bind("rlEnd")
    self.rlSetTexture = bind("rlSetTexture", ctypes.c_uint)
    self.rlGetTextureIdDefault = bind("rlGetTextureIdDefault", restype=ctypes.c_uint)
    self.rlDisableBackfaceCulling = bind("rlDisableBackfaceCulling")
    self.rlEnableBackfaceCulling = bind("rlEnableBackfaceCulling")
    self.rlDrawRenderBatchActive = bind("rlDrawRenderBatchActive")
    self.rlGetMatrixModelview = bind("rlGetMatrixModelview", restype=_CMatrix)
    self.rlGetMatrixTransform = bind("rlGetMatrixTransform", restype=_CMatrix)
    self.rlSetMatrixModelview = bind("rlSetMatrixModelview", _CMatrix)
    self.rlPushMatrix = bind("rlPushMatrix")
    self.rlPopMatrix = bind("rlPopMatrix")
    self.rlLoadIdentity = bind("rlLoadIdentity")
    self.rlMultMatrixf = bind("rlMultMatrixf", ctypes.POINTER(ctypes.c_float))


_raw = _Raw(native_library_path)


def _bind_draw_ops():
  """The C op replayer, bound to this library's strip, fan, colour and vertex calls; None where it is not built."""
  try:
    from openpilot.starpilot.ui.native import _draw_ops
  except ImportError:
    return None
  points, colour = (ctypes.c_float * 2)(), _CColor(1, 2, 3, 4)
  if _draw_ops.address(points) != ctypes.addressof(points) or _draw_ops.address(colour) != ctypes.addressof(colour):
    return None
  at = [ctypes.cast(f, ctypes.c_void_p).value for f in (_raw.DrawTriangleStrip, _raw.DrawTriangleFan, _raw.rlColor4ub, _raw.rlVertex2f)]
  _draw_ops.bind(_raw.DrawTriangleStrip, at[0], _raw.DrawTriangleFan, at[1], _raw.rlColor4ub, at[2], _raw.rlVertex2f, at[3],
                 _CColor, ctypes.Array)
  return _draw_ops


_draw_ops = _bind_draw_ops()


def _mesh_bounds(positions: np.ndarray) -> np.ndarray:
  """Eight homogeneous corners enclosing every vertex in a tile, including roof heights."""
  lo, hi = positions.min(axis=0), positions.max(axis=0)
  return np.array([[x, y, z, 1.] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])


DEPTH_QUERY_S = 1.0


def _same_matrix(a: np.ndarray, b: np.ndarray) -> bool:
  """np.allclose for two 4x4 matrices, without its overhead."""
  return bool((np.abs(a - b) <= 1e-8 + 1e-5 * np.abs(b)).all())


def _outside_view(matrices, bounds) -> np.ndarray:
  """Skip a whole mesh only when all corners are beyond the same side of the viewport."""
  # Use the float32 uniforms sent to GL. Test before dividing by w so a tile
  # straddling the eye plane cannot disappear as its centre passes the camera.
  m = np.asarray(matrices, dtype=np.float32).astype(np.float64).transpose(0, 2, 1)
  corners = np.asarray(bounds, dtype=np.float64)
  clip = corners @ m
  xy, w = clip[:, :, :2], clip[:, :, 3:]
  # Allow a screen fringe and a margin for large cancelling matrix terms.
  error = 0.01 + 2e-5 * np.max(np.abs(corners) @ np.abs(m), axis=(1, 2))
  limit = w + 0.03 * np.abs(w) + error[:, None, None]
  outside = np.all(xy > limit, axis=1) | np.all(-xy > limit, axis=1)
  return np.any(outside, axis=1) & np.isfinite(clip).all(axis=(1, 2))


class _Gpu3d:
  """rlgl's vertex-buffer, shader and depth calls, for the building meshes (uploaded once, drawn in one call per
  tile with depth testing). Bound on first use; a library without them leaves the buildings out."""
  RL_FLOAT, RL_UNSIGNED_BYTE = 0x1406, 0x1401
  UNIFORM_VEC4, UNIFORM_INT = 3, 4
  GL_DEPTH_BUFFER_BIT = 0x100

  def __init__(self, path: str):
    library = ctypes.CDLL(path)
    def bind(name, *argtypes, restype=None):
      function = getattr(library, name)
      function.argtypes, function.restype = argtypes, restype
      return function
    u, i, b, p = ctypes.c_uint, ctypes.c_int, ctypes.c_bool, ctypes.c_void_p
    self.load_vao = bind("rlLoadVertexArray", restype=u)
    self.load_vbo = bind("rlLoadVertexBuffer", p, i, b, restype=u)
    self.attribute = bind("rlSetVertexAttribute", u, i, i, b, i, i)
    self.enable_attribute = bind("rlEnableVertexAttribute", u)
    self.enable_vao = bind("rlEnableVertexArray", u, restype=b)
    self.disable_vao = bind("rlDisableVertexArray")
    self.enable_vbo = bind("rlEnableVertexBuffer", u)
    self.disable_vbo = bind("rlDisableVertexBuffer")
    self.draw_arrays = bind("rlDrawVertexArray", i, i)
    self.unload_vao = bind("rlUnloadVertexArray", u)
    self.unload_vbo = bind("rlUnloadVertexBuffer", u)
    self.shader_id = bind("rlGetShaderIdDefault", restype=u)
    self.enable_shader = bind("rlEnableShader", u)
    self.disable_shader = bind("rlDisableShader")
    self.uniform_location = bind("rlGetLocationUniform", u, ctypes.c_char_p, restype=i)
    self.uniform = bind("rlSetUniform", i, p, i, i)
    self.uniform_matrix = bind("rlSetUniformMatrix", i, _CMatrix)
    self.projection = bind("rlGetMatrixProjection", restype=_CMatrix)
    self.depth_on = bind("rlEnableDepthTest")
    self.depth_off = bind("rlDisableDepthTest")
    self.texture_slot = bind("rlActiveTextureSlot", i)
    self.enable_texture = bind("rlEnableTexture", u)
    self.disable_texture = bind("rlDisableTexture")
    self.default_texture = bind("rlGetTextureIdDefault", restype=u)
    self.gl_clear = None
    import sys
    for name in (path, None, "/System/Library/Frameworks/OpenGL.framework/OpenGL", "libGLESv2.so.2", "libGLESv2.so", "libGL.so.1"):
      try:
        clear = ctypes.CDLL(name).glClear
      except (OSError, AttributeError):
        continue
      clear.argtypes, clear.restype = (u,), None
      self.gl_clear = clear
      self.gl_get_integer = ctypes.CDLL(name).glGetIntegerv
      self.gl_get_integer.argtypes, self.gl_get_integer.restype = (u, ctypes.POINTER(ctypes.c_int)), None
      break
    if self.gl_clear is None:
      raise OSError(f"no glClear on {sys.platform}")
    self._depth, self._depth_at, self._depth_target = -1, -math.inf, None
    try:
      self.target_size = (bind("rlGetFramebufferWidth", restype=i), bind("rlGetFramebufferHeight", restype=i))
    except AttributeError:
      self.target_size = None
    shader = self.shader_id()
    self.loc_mvp = self.uniform_location(shader, b"mvp")
    self.loc_color = self.uniform_location(shader, b"colDiffuse")
    self.loc_texture = self.uniform_location(shader, b"texture0")

  def depth_bits(self) -> int:
    """The bound framebuffer's depth bits, or -1 where the query is not supported (a desktop core profile). Asked
    once a second: a GL query can stall a threaded driver until it has run everything queued."""
    now = time.monotonic()
    target = None if self.target_size is None else (self.target_size[0](), self.target_size[1]())
    if now - self._depth_at >= DEPTH_QUERY_S or target != self._depth_target:
      value = ctypes.c_int(-1)
      self.gl_get_integer(0x0D56, ctypes.byref(value))  # GL_DEPTH_BITS
      self._depth, self._depth_at, self._depth_target = value.value, now, target
    return self._depth

  def upload(self, positions: np.ndarray, colors: np.ndarray) -> tuple:
    """(vao, position vbo, colour vbo, vertex count, bounds) for a triangle list."""
    positions = np.ascontiguousarray(positions, dtype=np.float32)
    colors = np.ascontiguousarray(colors, dtype=np.uint8)
    vao = self.load_vao()
    self.enable_vao(vao)
    pos = self.load_vbo(positions.ctypes.data, positions.nbytes, False)
    self.attribute(0, 3, self.RL_FLOAT, False, 0, 0)
    self.enable_attribute(0)
    col = self.load_vbo(colors.ctypes.data, colors.nbytes, False)
    self.attribute(3, 4, self.RL_UNSIGNED_BYTE, True, 0, 0)
    self.enable_attribute(3)
    self.disable_vao()
    return vao, pos, col, len(positions), _mesh_bounds(positions)

  def bind(self, gpu) -> None:
    vao, pos, col, _, _ = gpu
    if vao and self.enable_vao(vao):
      return
    self.enable_vbo(pos)
    self.attribute(0, 3, self.RL_FLOAT, False, 0, 0)
    self.enable_attribute(0)
    self.enable_vbo(col)
    self.attribute(3, 4, self.RL_UNSIGNED_BYTE, True, 0, 0)
    self.enable_attribute(3)

  def release(self, gpu) -> None:
    vao, pos, col, _, _ = gpu
    if vao:
      self.unload_vao(vao)
    self.unload_vbo(pos)
    self.unload_vbo(col)


_gpu3d: _Gpu3d | None | bool = None  # None: not tried yet; False: unavailable


def _gpu() -> _Gpu3d | None:
  global _gpu3d
  if _gpu3d is None:
    try:
      _gpu3d = _Gpu3d(native_library_path)
    except (OSError, AttributeError):
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception("3D drive render: no GPU vertex buffers, buildings off")
      from openpilot.starpilot.ui import view3d_log
      view3d_log.exception("view_error", what="no GPU vertex buffers, buildings off")
      _gpu3d = False
  return _gpu3d or None


GPU_RENDER = False  # prototype: True draws through birds_eye_gpu (one shader, a few draw calls a frame) where the GL context allows

_gpu_pass_state: beg.GpuPass | None | bool = None  # None: not tried yet; False: unavailable


def _gpu_pass() -> beg.GpuPass | None:
  """The shader pass, once a GL context is current (rlgl has made its default shader); None where it cannot run."""
  global _gpu_pass_state
  if _gpu_pass_state is None:
    default_shader = getattr(rl, 'rl_get_shader_id_default', None)
    if default_shader is None or not default_shader():
      return None  # no GL context (tests, or before the window opens): asked again next frame
    try:
      _gpu_pass_state = beg.GpuPass(native_library_path)
    except (OSError, AttributeError, RuntimeError):
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception("3D drive render: GPU pass unavailable, drawing through raylib's batch")
      from openpilot.starpilot.ui import view3d_log
      view3d_log.exception("view_error", what="GPU pass unavailable")
      _gpu_pass_state = False
  return _gpu_pass_state or None

EGO_FRONT = 1.5      # meters from the camera to the ego front bumper
EGO_LENGTH = 4.6     # car bodies are 4.6 x 1.9 m, true to the road's scale
EGO_WIDTH = 1.9
LEAD_LENGTH = 4.6
LEAD_WIDTH = 1.9
PATH_WIDTH = 1.7
PATH_TAIL_WIDTH = 0.58  # share of its width the path keeps at its faded end
LANE_WIDTH = 0.16
EDGE_WIDTH = 0.20
MODEL_LEAD_PROB = 0.5
SMOOTHING = 0.55     # blend toward each new model frame
GEOMETRY_INTERVAL = 0.2  # s: the road and path are rebuilt at most this often; model frames between reuse the last build
GEOMETRY_JUMP = 1.0      # m: a path end moving further (a lead cutting in or leaving) rebuilds at once
LEAD_SMOOTHING = 0.5
LEAD_POSE_STEP = 0.04     # m: lead bodies are drawn on this grid (well under a pixel at their distance)
LEAD_BRAKE_ACCEL = -1.5   # m/s^2: a radar lead decelerating harder than this lights its brake lights
STOP_LINE_RANGE = (8.0, 80.0)  # m: a planned stop shows as a road line between these distances
STOP_LINE_FRAMES = 3          # model frames a planned stop must persist before its line shows
STOP_LINE_DEPTH = 0.7         # m, the line's depth along the road
STOP_LINE_PX = 16             # its least depth on screen, so it reads far away
STOP_LINE = (240, 242, 248)
PLAN_TINT_MIN = 0.4           # m/s^2: a plan braking less than this leaves the path one colour
PLAN_TINT_FULL = 2.0          # m/s^2: braking this hard turns the path fully warm
PLAN_SLOW = np.array((255, 176, 46))
NAV_ARROW = (250, 251, 255)
NAV_ARROW_LENGTH = 9.0       # m, the turn arrow painted at the maneuver
NAV_LANE_LENGTH = 5.5        # m, each lane-guidance arrow
NAV_ARROW_MIN = 10.0         # m: closer than this the turn is under the car; no arrow
NAV_LANES_AHEAD = 30.0       # m: lane arrows sit this far before the maneuver
NAV_LANES_RANGE = (15.0, 55.0)
NAV_BENDS = {'straight': 0.0, 'slightright': 0.6, 'right': 1.35, 'sharpright': 2.2, 'uturn': -2.8,
             'slightleft': -0.6, 'left': -1.35, 'sharpleft': -2.2}  # rad, right-positive
NAV_NO_ARROW = {'arrive', 'depart', 'notification', 'new name', 'continue'}
MAP_FILL = {0: (53, 61, 71), 1: (53, 61, 71), 2: (53, 61, 71), 3: (53, 61, 71), 4: (30, 38, 49)}
MAP_EDGE = {0: (74, 87, 102), 1: (74, 87, 102), 2: (74, 87, 102), 3: MAP_FILL[3], 4: MAP_FILL[4]}
MAP_EDGE_WIDTH = 0.22         # m of curb each side of a map road
MAP_EDGE_KEY = 10             # layer key offset: road class + this is that class's curb layer
MAP_ALPHA = 255
BUILDING_UPLOADS_PER_FRAME = 1  # per kind of tile mesh (buildings, ground, marks, solids)
PLACE_RANGE = (8.0, 160.0)      # m ahead: named places and bus stops between these get a sign
PLACE_SIDE = 70.0               # m to either side
PLACE_SIGNS = 5                 # the nearest this many are drawn, so the view never fills with labels
PLACE_LABEL_CHARS = 22
PLACE_SIGN_M = 1.6              # m: a place marker's width on the ground scale
PLACE_RGB = {
  'food': (232, 142, 62), 'shop': (156, 124, 226), 'medical': (226, 84, 84), 'culture': (206, 174, 104),
  'outdoors': (92, 184, 112), 'lodging': (92, 144, 226), 'motorist': (62, 174, 186), 'other': (164, 170, 182),
}
BUS_STOP_RGB = (52, 120, 226)
MAP_LOCK_LOST_S = 4.0         # s moving without a match to the model's road before the map hides again
MAP_FADE_S = 0.6              # s for the map to fade in or out
ROUTE_ALPHA = 190             # the navigation route over the map
ROUTE_WIDTH, ROUTE_STEP, ROUTE_MARGIN = 4.0, 2.0, 0.3  # m: its width, point spacing, and how far it may tuck under the road edge
EXIT_SIGN = (0, 112, 74)      # the green of a highway exit sign
EXIT_SIGN_RANGE = (12.0, 400.0)  # m ahead the exit sign is shown
MAP_LANE_ALPHA = 0.6          # lane lines added from mapd's lane count, beside the model's: fainter, as inferred
MAP_LANE_PROB = 0.3           # a model lane line this likely counts as a lane the model already shows
VISION_LANES_HOLD_S = 1.5     # s of the camera's lane counts the drawn lanes follow the most common of
VISION_LANES_AT = 12.0        # m ahead where lane fusion counts them
MAP_LANE_AT = 20.0            # m ahead where the room between the model's outer lines and the road edges is measured
CONTROL_RANGE = (4.0, 190.0)  # m ahead a yield sign from the map is shown
CONTROL_ON_ROAD = 3.0         # m: only those this near a map line heading the car's way (MAP_MATCH_ANGLE): a side
                              # street's yield sign sits on the side street, before the crossing
CONTROL_PATH_Y = 10.0         # m: and only this near the driving path at that distance (not a cross street or parallel road)
CONTROL_MERGE = 25.0          # m: points of one kind this close are one intersection (signals on each approach)
CONTROL_MAX = 2               # at most this many, nearest first
CONTROL_RECHECK_S = 0.5       # s: which controls are on the car's road is worked out again this often (it barely changes)
CONTROL_SIGN_M = 2.2          # m: a marker's width on the ground scale, kept between the pixel limits below
STOP_SIGN_RED = (186, 48, 51)
YIELD_RED = (210, 30, 40)
LIGHT_HOUSING = (34, 36, 40)
MAP_MATCH_Y = 25.0            # m: the car is snapped onto a map road at most this far to either side (GPS error)
MAP_MATCH_ANGLE = math.radians(30.0)  # and only onto one heading within this of the car's
MAP_LANE_OFFSET = 1.8         # m: with no model road, the car is put this far right of the map road's centre line
MAP_ALIGN_RATE = 0.08
MAP_SHIFT_SPEED = 1.5         # m/s: most the map slides sideways onto a new match, so the two roads move together
MAP_EXIT_SHIFT_SPEED = 4.0    # m/s: and while following an exit
MAP_TURN_SPEED = math.radians(6.0)  # rad/s: most the map turns onto a new match
MAP_EXIT_TURN_SPEED = math.radians(20.0)
MAP_SHIFT_DEADBAND = 0.15     # m: match noise smaller than this leaves the map still
MAP_TURN_DEADBAND = math.radians(0.4)
MAP_TRACK_RATE = 0.34         # per 50 ms: an established camera match is followed in about 0.12 s, as the road is drawn
MAP_TRACK_SHIFT_SPEED = 5.0
MAP_TRACK_TURN_SPEED = math.radians(20.0)
MAP_TRACK_SHIFT_DEADBAND = 0.05
MAP_TRACK_TURN_DEADBAND = math.radians(0.15)
MAP_TRACK_LATERAL = 2.0       # m: a bigger camera correction is a new road, taken at the slow rates
MAP_TRACK_TURN = math.radians(4.0)
MAP_SWITCH_RAMP_S = 0.35     # s: a correction from a new match source is brought in over this long
MAP_CAMERA_HOLD_S = 8.0       # s: after a camera match, keep its correction instead of the GPS-only guess
MAP_JUMP_M = 4.0              # m: a match this far from the drawn map is a different road, taken only once it repeats ...
MAP_JUMP_AGREE_M = 1.5        # ... within this ...
MAP_JUMP_CONFIRM_S = 1.0      # ... for this long
BUILDING_CHECK_S = 0.25       # s between checks that the car and the cars it sees are not inside a map building
BUILDING_CARS = 2             # cars inside buildings at once that show the map is off (one may be in a garage)
BUILDING_HOLD_S = 2.0         # s the map stays faded and its buildings hidden after that
FUSE_HOLD_S = 0.5             # s the last fused road is kept when one frame cannot be fused
MAP_DOUBT_VIS = 0.35          # the map fades to this while its match or GPS position is in doubt
MAP_DOUBT_POSE_M = 6.0        # m: GPS this far from wheel odometry puts the map in doubt
MAP_DOUBT_FIX_S = 1.0         # s: and so does a GPS fix this old
GPU_MAP_ALIGN_RATE = 0.3      # per frame: the GPU map's road catches up with the car within a few frames
MAP_CELL = 100.0              # m: map lines are drawn in cells this size, only those in front of the car
MAP_BOUNDS_KEEP = 8           # tiles whose segment boxes are kept before the ones no longer placed are dropped
MAP_NEAR, MAP_NEAR_STEP = 80.0, 20.0  # m: segments considered when lining the map up, and how often they're re-picked
MAP_BEHIND = 25.0             # m of map kept behind the camera
# Lines narrower than this many pixels are widened to it: what the far end of the view shows. Near the car the
# metre widths are wider anyway.
LANE_MIN_PX = 3.6
EGO_LANE_MIN_PX = 4.0
EDGE_MIN_PX = 3.5
PATH_MIN_PX = 3.0
WIDTH_REFERENCE_STEP = 8.0  # m of zoom per width reference: the minimum widths are sized for the zoom rounded up to it
TAIL_STEP = 0.5             # m between rows in a ribbon's soft end
SOFT_ENDS = True            # the path fades out toward its end
ROAD_SOFT_ENDS = True       # lane lines, edges and the road fill fade out where they end instead of cutting off
ROAD_MIN_REACH = 190.0      # m: lane lines and edges reach at least this far (the model reports them when stopped),
                            # though the path may end much nearer
FADE_SHARE = 0.75           # share of the road and path that fades out on an open road
LEAD_ROAD_FADE_SHARE = 0.5  # with a lead ahead
LEAD_PATH_FADE_SHARE = 0.25
LEAD_ROAD_PAST = 70.0       # m of road kept beyond the farthest lead
FADE_TAU = 0.7              # s
UNDER_CAR_GROW = 0.5        # m
# model_renderer.MIN/MAX_DRAW_DISTANCE (not imported: that module needs Params and the UI state at import).
MIN_DRAW_DISTANCE = 10.0
MAX_DRAW_DISTANCE = 190.0
LABEL_PAD = 6.0
LABEL_SMOOTHING = 0.5   # per frame, toward the glyph-attached label position
LABEL_SNAP_PX = 80.0    # a jump larger than this (side flip, a new lead) is taken directly
SUBLABEL_SCALE = 0.62   # curve tag, relative to the distance label

EDGE_LANE_GAP = (2.6, 4.6)  # m: an edge this far beyond the outermost lane line bounds one more lane
EDGE_LANE_STD = 0.5
FILL_FAINT_PROB = 0.10  # below this an outer lane line adds nothing to the road fill
LANE_HEADING_PROB = 0.3  # an ego lane line needs this probability to steer the lead glyph's heading
LAT_ACTIVE_LANE = (73, 220, 188)  # ego lane lines while lateral control is active
LANE_CENTERING_LANE = (0, 176, 220)  # = lane_feedback.BLUE, while the lane-centering correction applies

THROTTLE = ((140, 113, 224), (193, 153, 255))
NO_THROTTLE = ((187, 166, 220), (212, 194, 237))

BACKGROUND = (9, 16, 28)
HORIZON = (26, 44, 66)
ROAD = MAP_FILL[0]                   # the road surface between the edges
PANEL_FILL = (20, 21, 22, 235)
PANEL_RADIUS = 28                     # px, the overlay panel's corner radius
LINE_CAMERA_FLOOR = 24.0  # m: paint on the map street reaches at least this far
LINE_ALPHA_STEP = 0.1                 # each line's soft end: strips within +/-5 % of a linear fade
FILL_EASE_GAIN = 0.85  # how much sooner the model's extra road fill shows while it fades in
ROAD_ALPHA_STEP = 0.1                # the road fill's: finer, a wide surface shows the steps
PATH_ALPHA_STEP = 0.04                # the path's stepped fade: each strip within +/-2 % of the smooth alpha
LEAD_LATERAL_GATE = 1.6               # a lead within this of the path (m) ends it 1 m short of its rear bumper
LEAD_PATH_GAP = 1.0

GHOST_PRE = (188, 184, 218)           # lane-change ghost: preLaneChange
GHOST_GO = (52, 216, 104)            # laneChangeStarting / laneChangeFinishing
GHOST_BLOCKED = (240, 84, 72)         # the blind spot on that side is set
CURVE_CANDIDATE = (138, 156, 184)     # curve tag: a candidate only
CURVE_CEILING = (222, 228, 240)       # a ceiling the planner is not using
CURVE_CONTROLLING = (246, 184, 64)    # = bem.CAUTION_LEAD: the curve ceiling is controlling
CURVE_PIN = 25.0                      # m ahead of the front bumper: the curve bar stays here; its tag gives the distance
CURVE_SHOW_MARGIN = 1.0               # m/s: an uncontrolling curve shows only this far below the current speed
STOP_RED = (240, 64, 56)
HARD_BRAKE_HZ = 2.0
GHOST_OUTLINE = 0.12                  # m, the lane-change ghost's outline width
SHADOW_ALPHA = 135
EGO_BODY, EGO_GLASS = (219, 233, 255), (24, 43, 72)
EGO_LIGHT, EGO_BRAKE = (174, 43, 60), (255, 57, 39)    # the ego's tail lights: idle (dim), braking (bright)
LEAD_GLASS, LEAD_LIGHT = (30, 49, 68), (158, 46, 54)
BRAKE_LIGHT_ACCEL = -0.7              # m/s^2: the ego's tail lights also light below this measured or commanded deceleration
BLINKER = (255, 168, 28)
BLINKER_HZ = 1.5
BLINKER_RADIUS = 0.11     # m, each lamp
TIRE = (24, 26, 32)
GPU_FOG_START, GPU_FOG_END = 0.62, 1.12  # the GPU pass fades the ground into the dark between these shares of the view's reach
GPU_FLOW_BASE, GPU_FLOW_RATE = 3.0, 0.35  # m/s: the engaged path's pulse flows ahead at base + rate * speed
PATH_GLOW_SPREAD, PATH_GLOW_ALPHA = 2.4, 0.22  # the path's halo: this many times its width, at this share of its alpha
SHADOW_GROW, SHADOW_SOFT, SHADOW_RADIUS = 0.12, 0.35, 0.55  # m: a car's soft shadow beyond its body, its blur, its corners
GPU_SHADOW_ALPHA = 178
# Detected objects (render_objectsd, a developer option). Cars are neutral so radar and model leads keep their colours.
OBJECT_CAR = (183, 204, 222)
OBJECT_CAR_ALPHA = 1.0
OBJECT_PERSON = (194, 198, 202)
OBJECT_CYCLIST = (180, 187, 194)
OBJECT_LAMPS = ((96, 101, 109),) * 3  # unlit: the detector does not know the light's colour yet
OBJECT_LEAD_GAP = (4.0, 1.6)   # m: a detected car this close to a drawn lead is that lead ...
OBJECT_LEAD_GAP_PER_M = 0.1    # ... and the camera's range error grows with distance
OBJECT_BEHIND = 30.0
PERSON_HEIGHT = 1.7
UNDERGLOW = (0.55, 0.45, 0.9, 85)  # m beyond the ego's body, its blur, its corner rounding, alpha: the path colour, engaged
BRAKE_GLOW = (0.9, 0.8, 1.1, 70)   # m half length and half width of the red light a braking car throws behind it, blur, alpha
# The GPU pass's map, styled like a navigation map on black: (fill, edge or None, width scale) by road class. The road
# hierarchy reads at a glance; the model's own road is drawn opaque over it.
GPU_MAP_STYLE = {c: (fill, MAP_EDGE[c] if c != 4 else None, 1.0) for c, fill in MAP_FILL.items()}
GPU_ROUTE_WIDTH, GPU_ROUTE_ALPHA = 1.3, 150  # m: a thin line like a navigation app's, see-through
GPU_ROUTE_RGB, GPU_ROUTE_CASING = (130, 185, 255), (80, 130, 215)
GPU_ROUTE_CASING_WIDTH = 0.35                 # m of darker casing either side
ROUTE_SNAP_M = 6.0                           # m: the route is moved onto the map road it follows, within this
ROUTE_SNAP_COS = math.cos(math.radians(35.0))  # and only onto a road heading within this of the route's
GPU_PATH_ALPHA = 0.8                          # the path, toned down: the map is the context, the path a guide on it
ROAD_NAME_ALPHA = 200
TIRE_LENGTH, TIRE_WIDTH = 0.68, 0.26
FRONT_AXLE = EGO_FRONT - 0.95          # m: the ego's front wheels, behind its front bumper


@dataclass
class BirdsEyeLead:
  d_rel: float
  y: float            # right-positive, meters
  v_rel: float
  radar: bool = True
  braking: bool = False                       # radarState aLeadK below LEAD_BRAKE_ACCEL: its tail lights light
  vision_only: bool = False  # radarState can also publish a model estimate with no associated radar return
  model_probability: float = 1.


@dataclass(frozen=True)
class CurveMark:
  """A fresh curve-speed observation worth showing: the speed (ceiling, else candidate) and where it binds."""
  speed_mps: float
  distance: float
  controlling: bool = False
  ceiling: bool = False


@dataclass
class BirdsEyeScene:
  grid: np.ndarray = field(default_factory=lambda: bem.sample_grid())
  path: np.ndarray | None = None          # lateral offset per grid point, NaN where absent
  path_accel: np.ndarray | None = None
  plan_accel: np.ndarray | None = None    # longitudinalPlan accels on the grid: what the planner will command
  stop_d: float | None = None             # where the model plans to stop (camera frame x), once it has persisted
  path_turn: bool = False                 # path_xy turns past what y(x) can hold (see path_turns)
  path_slope: float = 0.0                 # steepest slope of the grid path, rad
  path_xy: np.ndarray | None = None       # (N, 2) the model's planned path as (forward, right) points, for turns past what y(x) can hold
  path_curvature: np.ndarray | None = None  # signed 1/m per grid point (right-positive), NaN where absent
  lanes: list[np.ndarray] = field(default_factory=list)
  lane_probs: np.ndarray = field(default_factory=lambda: np.zeros(4))
  lane_stds: np.ndarray = field(default_factory=lambda: np.zeros(4))
  edges: list[np.ndarray] = field(default_factory=list)
  edge_stds: np.ndarray = field(default_factory=lambda: np.ones(2))
  # Per-point lateral std (XYZTData.yStd) of each lane line / road edge on the grid, None where not published.
  lane_ystds: list = field(default_factory=list)
  edge_ystds: list = field(default_factory=list)
  leads: list[BirdsEyeLead] = field(default_factory=list)
  model_leads: list = field(default_factory=list)  # current (x, y) of qualifying model leads
  steering_deg: float = 0.0
  left_blinker: bool = False
  right_blinker: bool = False
  left_blindspot: bool = False
  right_blindspot: bool = False
  lane_change_state: int = 0      # bem.lane_change_code: 0 off, 1 pre, 2 starting, 3 finishing
  lane_change_direction: int = 0  # -1 left, +1 right
  hard_brake: bool = False        # modelV2.meta.hardBrakePredicted
  should_stop: bool = False       # modelV2.action.shouldStop
  curve: CurveMark | None = None
  speed_limit_mps: float | None = None
  engaged: bool = False
  experimental: bool = False
  allow_throttle: bool = True
  lat_active: bool = False        # carControl.latActive
  # lane_feedback.direction(): -1 the correction pulls toward the left line (laneLines[1]), +1 toward the right
  # line (laneLines[2]), 0 none. Only that line turns blue, as in the camera view.
  lane_centering_direction: int = 0
  v_ego: float | None = None      # carState.vEgo: drives the speed-based zoom
  braking: bool = False           # carState.brakePressed, or decelerating harder than BRAKE_LIGHT_ACCEL
  draw_distance: float = MAX_DRAW_DISTANCE  # camera-view visibility: modelV2.position.x[-1] clipped
  lead_one_d: float | None = None  # radarState.leadOne.dRel while present: where the camera view cuts the path
  valid: bool = False


def _floats(value) -> np.ndarray:
  return np.asarray(list(value), dtype=np.float64)


def model_lines(model, grid):
  """Resampled path, lane lines and road edges from a modelV2 message (or a duck-typed stand-in)."""
  pos = model.position
  px = _floats(pos.x)
  path = bem.resample_line(px, _floats(pos.y), grid, extend_back=False)
  path[grid < 0] = np.nan
  accel_src = _floats(model.acceleration.x) if hasattr(model, 'acceleration') else np.empty(0)
  path_accel = None
  if accel_src.size and px.size:
    n = min(accel_src.size, px.size)
    path_accel = bem.resample_line(px[:n], accel_src[:n], grid, extend_back=False)
  lanes = [bem.resample_line(_floats(line.x), _floats(line.y), grid) for line in list(model.laneLines)[:4]]
  edges = [bem.resample_line(_floats(edge.x), _floats(edge.y), grid) for edge in list(model.roadEdges)[:2]]
  probs = np.nan_to_num(_floats(model.laneLineProbs)[:4])
  stds = _floats(model.roadEdgeStds)[:2]
  if probs.size < 4:
    probs = np.pad(probs, (0, 4 - probs.size))
  if stds.size < 2:
    stds = np.pad(stds, (0, 2 - stds.size), constant_values=1.0)
  return path, path_accel, lanes, probs, edges, stds


def model_path_xy(model) -> np.ndarray | None:
  pos = model.position
  x, y = _floats(pos.x), _floats(pos.y)
  n = min(x.size, y.size)
  xy = np.column_stack((x[:n], y[:n]))
  return xy if n >= 4 and np.isfinite(xy).all() else None


def path_turns(xy: np.ndarray | None, x0: float = 1.0) -> bool:
  """True when the planned path turns past about 60 deg from straight ahead, where lateral-at-distance cannot hold it."""
  if xy is None:
    return False
  step = np.hypot(*np.diff(xy, axis=0).T)
  sideways = (np.diff(xy[:, 0]) < 0.5 * step) & (step > 0.5)  # a sustained sideways run, not noise on a stopped path
  return bool(np.count_nonzero(sideways) >= 2 and 1.0 < step.sum() < 600.0 and (xy[:, 0] >= x0).any())


def turning_path(xy: np.ndarray | None, x0: float, end: float, force: bool = False):
  """(forward, right, along) of a path that turns too far for lateral-at-distance (path_turns), resampled every
  TURN_STEP and smoothed, from forward x0 to the first point whose forward distance passes `end`; None when the path
  stays within about 60 deg of straight ahead, where the ordinary ribbon is exact."""
  if xy is None or not (force or path_turns(xy, x0)):
    return None
  step = np.hypot(*np.diff(xy, axis=0).T)
  if not 1.0 < step.sum() < 600.0:
    return None
  s = np.concatenate(([0.0], np.cumsum(step)))
  over = np.flatnonzero(xy[:, 0] > end)
  length = s[-1]
  if over.size:
    k = int(over[0])
    if k == 0:
      return None
    rise = xy[k, 0] - xy[k - 1, 0]
    length = s[k - 1] + (end - xy[k - 1, 0]) / rise * step[k - 1]
  at = np.arange(0.0, length, TURN_STEP)
  if not at.size:
    return None
  if length - at[-1] > 0.5 * TURN_STEP:
    at = np.append(at, length)
  x, y = np.interp(at, s, xy[:, 0]), np.interp(at, s, xy[:, 1])
  if not (x >= x0).any():
    return None
  first = int(np.argmax(x >= x0))
  x, y = x[first:], y[first:]
  if x.size < 6:
    return None
  kernel = np.array([1.0, 2.0, 3.0, 2.0, 1.0]) / 9.0
  for v in (x, y):
    v[2:-2] = np.convolve(v, kernel, mode='valid')
  along = np.concatenate(([0.0], np.cumsum(np.hypot(np.diff(x), np.diff(y)))))
  return x, y, along


def _line_ystd(line, grid) -> np.ndarray | None:
  """XYZTData.yStd resampled on the grid like the line itself; None when not published (this fork's modeld fills
  laneLines/roadEdges without stds: fill_model_msg.py fill_xyzt(..) for them passes no y_std)."""
  try:
    std = _floats(line.yStd)
    if std.size < 2:
      return None
    xs = _floats(line.x)
  except (AttributeError, TypeError, ValueError):
    return None
  n = min(std.size, xs.size)
  if n < 2 or not (np.nan_to_num(std[:n]) > 0).any():
    return None
  return bem.resample_line(xs[:n], std[:n], grid)


STREET_BASE_MAX_SPEED = 18.0  # m/s: faster than this the model's own road is drawn, not the map street
STREET_HOLD_S = 1.6      # s the map street stays the road when its match source flickers
STREET_CHECK_X = 12.0    # m ahead where the map street is checked against the model's lanes
STREET_UNDER_M = 5.0     # m: the street's centre must lie this close to the car
STREET_WIDER_M = 2.0     # m: the model's road edges this much wider than the map street mean the map is too narrow
TURN_HOLD_S = 0.6       # s a turn mode outlasts the frame that set it, so one odd model frame does not flip the drawing
TURN_STEP = 1.5        # m between the samples of a turning path
TURN_ROAD_WIDTH = 3.9   # m: the pavement drawn under a path that turns, so the turn has a road even where the map has none
TURN_SLOPE = 0.4      # path slope (rad, about 22 deg) past which the car is turning, not changing lanes
TURN_DIVERGE = 1.6    # m: how far a line may wander from where it started relative to the path before it is dropped


def follow_path(grid: np.ndarray, path: np.ndarray | None, lines: list, xy: np.ndarray | None = None,
                turning: bool = False) -> list | None:
  """While the path turns away (an intersection turn), each line ends where it stops following the path, so a lane
  line or edge that runs straight on never crosses the turn. None when nothing changes."""
  if path is None:
    return None
  ok = np.isfinite(path)
  sideways = None
  if xy is not None and (turning or path_turns(xy)):  # the grid path ends where the turn runs sideways: the lines end there too
    steep = np.flatnonzero(np.abs(np.diff(xy[:, 1])) > 1.7 * np.maximum(np.diff(xy[:, 0]), 1e-6))
    sideways = float(xy[steep[0], 0]) if steep.size else None
  if sideways is None and (np.count_nonzero(ok) < 8 or (np.abs(np.diff(path[ok])) / np.diff(grid[ok])).max() < TURN_SLOPE):
    return None
  near = (grid >= 4.0) & (grid <= 14.0) & ok
  out, changed = [], False
  for line in lines:
    both = near & np.isfinite(line)
    away = np.zeros(grid.shape, bool)
    if np.count_nonzero(both) >= 2:
      held = float(np.median(line[both] - path[both]))
      away = np.isfinite(line) & ok & (grid > 14.0) & (np.abs(line - path - held) > TURN_DIVERGE)
    if sideways is not None:
      away |= np.isfinite(line) & (grid >= sideways)
    if away.any():
      line, changed = np.where(grid >= grid[away][0], np.nan, line), True
    out.append(line)
  return out if changed else None


@dataclass(frozen=True)
class ModelExtras:
  lane_stds: np.ndarray
  lane_ystds: list
  edge_ystds: list
  curvature: np.ndarray | None
  tracks: list
  lane_change_state: int
  lane_change_direction: int
  hard_brake: bool
  should_stop: bool


def model_extras(model, grid) -> ModelExtras:
  """Everything else the birds-eye view shows from a modelV2: lane line stds, path curvature, model lead tracks,
  lane-change intent, hardBrakePredicted and action.shouldStop. Missing fields read as absent."""
  try:
    stds = _floats(model.laneLineStds)[:4]
  except (AttributeError, TypeError, ValueError):
    stds = np.zeros(0)
  if stds.size < 4:
    stds = np.pad(stds, (0, 4 - stds.size))
  profile = bem.path_curvature(model)
  curvature = bem.resample_line(*profile, grid, extend_back=False) if profile is not None else None
  meta = getattr(model, 'meta', None)
  action = getattr(model, 'action', None)
  lane_ystds = [_line_ystd(line, grid) for line in list(model.laneLines)[:4]]
  edge_ystds = [_line_ystd(edge, grid) for edge in list(model.roadEdges)[:2]]
  return ModelExtras(stds, lane_ystds, edge_ystds, curvature, _lead_positions(model),
                     bem.lane_change_code(getattr(meta, 'laneChangeState', 0)),
                     bem.lane_change_side(getattr(meta, 'laneChangeDirection', 0)),
                     bool(getattr(meta, 'hardBrakePredicted', False)), bool(getattr(action, 'shouldStop', False)))


def camera_draw_distance(model) -> float:
  """How far the camera view draws lane lines, edges and path: modelV2.position.x[-1], clipped (model_renderer)."""
  xs = list(model.position.x)
  last = float(xs[-1]) if xs else math.nan
  return float(np.clip(last, MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE)) if math.isfinite(last) else MAX_DRAW_DISTANCE


def camera_path_end(lead_d_rel: float | None, draw_distance: float) -> float:
  """Path end with a radar leadOne present, the camera view's rule (model_renderer._update_model)."""
  if lead_d_rel is None:
    return draw_distance
  lead_d = lead_d_rel * 2.0
  return float(np.clip(lead_d - min(lead_d * 0.35, 10.0), 0.0, draw_distance))


def _lead_positions(model) -> list[tuple[float, float]]:
  """The display only consumes the current point of the first three hypotheses."""
  starts = []
  for i, lead in enumerate(getattr(model, 'leadsV3', ())):
    if i == 3:
      break
    try:
      if float(lead.prob) >= MODEL_LEAD_PROB:
        x, y = float(lead.x[0]), float(lead.y[0])
        if math.isfinite(x) and math.isfinite(y):
          starts.append((x, y))
    except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
      continue
  return starts


def scene_leads(radar_state, model, tracks=None) -> list[BirdsEyeLead]:
  """One body per lead. radarState can already contain the first two model hypotheses."""
  if tracks is None:
    tracks = _lead_positions(model) if model is not None else []

  leads: list[BirdsEyeLead] = []
  fused = set()
  radar_ids = set()
  if radar_state is not None:
    hypotheses = getattr(model, 'leadsV3', ())
    for slot, lead in enumerate((radar_state.leadOne, radar_state.leadTwo)):
      if lead.present and math.isfinite(lead.dRel) and lead.dRel > 0 and math.isfinite(lead.yRel):
        # radarState yRel is left-positive.
        v_rel, y = float(lead.vRel), -float(lead.yRel)
        # radard associates each slot independently. Both horizons may select one vehicle.
        if slot < len(hypotheses) and getattr(lead, 'modelProb', 0.) >= MODEL_LEAD_PROB:
          hyp = hypotheses[slot]
          if len(hyp.x) and len(hyp.y) and hyp.prob >= MODEL_LEAD_PROB:
            dx = abs(float(hyp.x[0]) - EGO_FRONT - lead.dRel)
            if dx < max(5., 0.25 * lead.dRel) and abs(float(hyp.y[0]) - y) < max(3., 0.08 * lead.dRel):
              fused.add((float(hyp.x[0]), float(hyp.y[0])))
        identifier = getattr(lead, 'radarTrackId', -1) if getattr(lead, 'radar', False) else -1
        if identifier >= 0 and identifier in radar_ids:
          continue
        if identifier >= 0:
          radar_ids.add(identifier)
        if any(abs(l.d_rel - lead.dRel) < LEAD_LENGTH * 0.8 and abs(l.y - y) < LEAD_WIDTH * 0.8 for l in leads):
          continue
        a_lead = getattr(lead, 'aLeadK', math.nan)
        braking = isinstance(a_lead, (int, float)) and math.isfinite(a_lead) and a_lead < LEAD_BRAKE_ACCEL
        leads.append(BirdsEyeLead(float(lead.dRel), y, v_rel if math.isfinite(v_rel) else 0.0, radar=True,
                                  braking=braking,
                                  model_probability=getattr(lead, "modelProb", 1.),
                                  vision_only=getattr(lead, "radar", None) is False and getattr(lead, "radarTrackId", -1) == -1))
  for x, y in tracks:
    if (x, y) in fused:
      continue
    d = x - EGO_FRONT
    if d > 0 and not any(abs(o.d_rel - d) < 6.0 and abs(o.y - y) < 2.0 for o in leads):
      # leadsV3 speed is absolute; without ego speed here the closing rate is unknown.
      leads.append(BirdsEyeLead(d, y, math.nan, radar=False))
  return leads


def plan_accel_on_grid(plan, grid: np.ndarray) -> np.ndarray | None:
  """longitudinalPlan accels resampled onto the forward grid by the distance its speeds cover (camera frame x)."""
  try:
    from openpilot.selfdrive.modeld.constants import ModelConstants
    distances = bem.plan_distances(plan.speeds, ModelConstants.T_IDXS)
    accels = np.asarray(list(plan.accels), dtype=np.float64)
  except (AttributeError, ImportError, TypeError, ValueError):
    return None
  if distances is None or accels.size != distances.size or not np.isfinite(accels).all():
    return None
  xs = distances + EGO_FRONT
  return np.where(grid <= xs[-1], np.interp(grid, xs, accels), np.nan)


def nav_bend(direction) -> float | None:
  """A maneuver modifier or lane direction ('slight right', 'slightRight', 'uturn', ...) as a right-positive bend."""
  if not isinstance(direction, str):
    return None
  return NAV_BENDS.get(''.join(c for c in direction.lower() if c.isalpha()))


def _arrow(x: float, y: float, heading: float, bend: float, length: float, rgba) -> list:
  """Fan ops of a painted road arrow starting at (x, y) along heading, its head turned by bend (rad, right-positive)."""
  w, head = 0.16 * length, 0.42 * length

  def place(points):
    local = np.asarray(points, dtype=np.float64)
    if np.sum(local[:, 0] * np.roll(local[:, 1], -1) - np.roll(local[:, 0], -1) * local[:, 1]) < 0:
      local = local[::-1]  # the winding segment_quad uses
    return bem.rotate_offsets(local, x, y, heading)

  if abs(bend) < 1e-3:
    stem = 0.62 * length
    return [_fan(place([(0, -w / 2), (stem, -w / 2), (stem, w / 2), (0, w / 2)]), rgba),
            _fan(place([(stem, -head / 2), (length, 0), (stem, head / 2)]), rgba)]
  stem, arm, tip = 0.5 * length, 0.26 * length, 0.3 * length
  ux, uy = math.cos(bend), math.sin(bend)
  ex, ey = stem + ux * arm, uy * arm
  nx, ny = -uy, ux
  joint = [(stem + w / 2 * math.cos(t), w / 2 * math.sin(t)) for t in np.linspace(0, 2 * math.pi, 9)[:-1]]
  return [_fan(place([(0, -w / 2), (stem, -w / 2), (stem, w / 2), (0, w / 2)]), rgba),
          _fan(place(joint), rgba),
          _fan(place([(stem + nx * w / 2, ny * w / 2), (ex + nx * w / 2, ey + ny * w / 2),
                      (ex - nx * w / 2, ey - ny * w / 2), (stem - nx * w / 2, -ny * w / 2)]), rgba),
          _fan(place([(ex + nx * head / 2, ey + ny * head / 2), (ex + ux * tip, ey + uy * tip),
                      (ex - nx * head / 2, ey - ny * head / 2)]), rgba)]


@dataclass
class _Approach:
  anchor: object
  points: np.ndarray
  correction: tuple[float, float]
  since: float
  seen: float
  checked: float
  opacity: float = 0.
  distance: float = 0.
  asymmetric: bool = False
  opposing_since: float | None = None
  opposing_seen: float = -math.inf
  opposing_alpha: float = 0.
  island_length: float = 0.


class MapCells(NamedTuple):
  centres: np.ndarray       # (K, 2) north/east of each cell's centre
  radii: np.ndarray         # (K,) reach of each cell's lines from its centre
  layers: list              # per road class, minor first: (road class, [(cell index, (draw call, vertices, count))])
  keep: list                # the vertex buffers the ops point into
  cell_of: np.ndarray       # (N,) the cell of each entry of calls
  calls: list               # every layer's (draw call, vertices, count, layer key) flattened, in draw order
  minor: np.ndarray | None = None
  triangles: np.ndarray | None = None  # (V, 3) every call as a triangle list, in draw order, for one GPU upload
  colours: np.ndarray | None = None    # (V, 4) each vertex's layer colour at full alpha
  firsts: np.ndarray | None = None     # (N + 1,) where each call's triangles start in triangles


def _street_returns(lines):
  """Round inside curbs at unambiguous residential T junctions, once per tile."""
  from openpilot.starpilot.ui.birds_eye_map import STREET, WIDTHS
  streets = [np.asarray(line, dtype=np.float64) for cls, line in lines if cls == STREET and len(line) >= 2]
  if len(streets) < 2:
    return
  half = WIDTHS[STREET] / 2
  radius = 3. * half  # class-based estimate, like the road width
  a = np.concatenate([line[:-1] for line in streets])
  b = np.concatenate([line[1:] for line in streets])
  span = np.linalg.norm(b - a, axis=1)
  long = span > 2. * (half + radius)
  if not long.any():
    return
  start, unit, length = a[long], (b - a)[long] / span[long, None], span[long]
  mix = np.linspace(0., 1., 13)[:, None]
  for line in streets:
    for tip, end in ((line[0], line[1]), (line[-1], line[-2])):
      reach = math.hypot(*(end - tip))
      if reach < half + radius:
        continue
      u = (end - tip) / reach
      rel = tip - start
      along = np.einsum('ij,ij->i', rel, unit)
      across = rel[:, 0] * unit[:, 1] - rel[:, 1] * unit[:, 0]
      candidates = np.flatnonzero((np.abs(across) <= 1.25) & (np.abs(unit @ u) < .20)
                                  & (along > half + radius) & (length - along > half + radius))
      if len(candidates) != 1:
        continue
      i = candidates[0]
      axis = unit[i]
      distance = -across[i] / (u[0] * axis[1] - u[1] * axis[0])
      joint = tip + u * distance
      for v in (axis, -axis):
        dot = float(u @ v)
        tangent = (half + radius) * math.sqrt((1. + dot) / (1. - dot))
        if tangent > min(reach - distance, along[i], length[i] - along[i]) - 1.5:
          continue
        centre = joint + (half + radius) * (u + v) / math.sqrt(1. - dot * dot)
        normals = joint + tangent * (u + mix * (v - u)) - centre
        normals /= np.linalg.norm(normals, axis=1, keepdims=True)
        yield STREET, joint, centre + normals * radius, centre + normals * (radius - MAP_EDGE_WIDTH)


def _junction_keys(anchor) -> set:
  """Vertices of this tile that are a line's end or that two lines share (a junction), on a 0.25 m grid."""
  seen: dict = {}
  keys: set = set()
  for n, (_, line) in enumerate(anchor.lines):
    points = np.asarray(line, dtype=np.float64)
    if len(points) < 2:
      continue
    cells = np.round(points * 4.0).astype(np.int64)
    keys.update(map(tuple, cells[[0, -1]].tolist()))
    for key in map(tuple, cells.tolist()):
      if seen.setdefault(key, n) != n:
        keys.add(key)
  return keys


def _map_cells(anchor, *, ground_z=0.) -> MapCells:
  """Every map line as a ribbon of its class's width, cut into MAP_CELL pieces. Each cell's lines of one class are
  joined by degenerate triangles into one strip, so a cell costs one draw call per class."""
  from openpilot.starpilot.ui.birds_eye_map import STREET, WIDTHS
  pins = _junction_keys(anchor)
  pieces: dict[tuple[int, int], dict[int, list]] = {}
  for road_class, line in anchor.lines:
    dense = _densify(_round_corners(np.asarray(line, dtype=np.float64), pins), MAP_CELL / 2)
    # The ribbon is built on the whole line and then cut, so pieces meet edge to edge on curves.
    half = WIDTHS.get(road_class, 4.0) / 2
    left, right = _ribbon(dense, half)
    edge_left, edge_right = _ribbon(dense, half + (bef.SHOULDER if road_class == STREET else MAP_EDGE_WIDTH))
    for lo, hi in _cuts(dense, MAP_CELL):
      cell = tuple(np.floor(dense[lo:hi].mean(axis=0) / MAP_CELL).astype(int).tolist())
      pieces.setdefault(cell, {}).setdefault(road_class, []).append((dense[lo:hi], left[lo:hi], right[lo:hi]))
      pieces[cell].setdefault(MAP_EDGE_KEY + road_class, []).append((dense[lo:hi], edge_left[lo:hi], edge_right[lo:hi]))
  for cls, joint, arc, curb in _street_returns(anchor.lines):
    cell = tuple(np.floor(joint / MAP_CELL).astype(int).tolist())
    fan = np.broadcast_to(joint, arc.shape)
    group = pieces.setdefault(cell, {})
    group.setdefault(cls, []).append((arc, fan, arc))
    group.setdefault(MAP_EDGE_KEY + cls, []).append((curb, fan, curb))
  cells = sorted(pieces)
  centres = (np.array(cells, dtype=np.float64).reshape(-1, 2) + 0.5) * MAP_CELL
  radii = np.array([max(float(np.abs(np.concatenate([p[0] for ps in pieces[c].values() for p in ps]) - centre).max()) * math.sqrt(2), 1.0)
                    for c, centre in zip(cells, centres, strict=True)]) + max(WIDTHS.values())
  layers, keep = [], []
  # Every curb first (minor first), then every asphalt fill, so crossings join cleanly.
  keys = {c for _, c_lines in pieces.items() for c in c_lines}
  for road_class in sorted((c for c in keys if c >= MAP_EDGE_KEY), reverse=True) + sorted((c for c in keys if c < MAP_EDGE_KEY), reverse=True):
    layer = []
    for i, cell in enumerate(cells):
      group = pieces[cell].get(road_class)
      if not group:
        continue
      strips = [bem.strip_points(left, right) for _, left, right in group]
      joined = [strips[0]]
      for strip in strips[1:]:
        joined += [joined[-1][-1:], strip[:1], strip]  # zero-area triangles bridge to the next piece
      arr = np.ascontiguousarray(np.concatenate(joined), dtype=np.float32)
      keep.append(arr)
      layer.append((i, (_raw.DrawTriangleStrip, arr.ctypes.data, arr.shape[0])))
    layers.append((road_class, layer))
  cell_of = np.array([i for _, layer in layers for i, _ in layer], dtype=np.int32)
  calls = [(func, ptr, n, key) for key, layer in layers for _, (func, ptr, n) in layer]
  from openpilot.starpilot.ui.birds_eye_map import MINOR, segments_of
  minor = segments_of([(cls, line) for cls, line in anchor.lines if cls == MINOR])
  counts = np.array([max(n - 2, 0) * 3 for _, _, n, _ in calls], dtype=np.int64)
  firsts = np.concatenate(([0], np.cumsum(counts)))
  triangles = np.full((int(firsts[-1]), 3), ground_z, dtype=np.float32)
  for arr, first, count in zip(keep, firsts[:-1].tolist(), counts.tolist(), strict=True):
    if count:
      k = np.arange(count // 3)
      triangles[first:first + count, :2] = arr[np.stack((k, k + 1, k + 2), axis=1).ravel()]
  palette = _tile_palette()
  colours = np.repeat(np.array([palette.get(key, palette[4]) for *_, key in calls], dtype=np.uint8).reshape(-1, 4), counts, axis=0)
  return MapCells(centres, radii, layers, keep, cell_of, calls, minor, triangles, colours, firsts)


@lru_cache(maxsize=1)
def _tile_palette() -> dict:
  """Each map layer's colour at full alpha; the tiles' alpha is applied when they are drawn."""
  palette = {c: _rgba(MAP_FILL[c], 255) for c in MAP_EDGE}
  palette.update({MAP_EDGE_KEY + c: _rgba(rgb, 255) for c, rgb in MAP_EDGE.items()})
  return palette


def _cell_runs(firsts: np.ndarray, picked: np.ndarray) -> list:
  """The vertex runs (first, count) that draw the picked calls, neighbouring calls merged."""
  if not len(picked):
    return []
  breaks = np.flatnonzero(np.diff(picked) != 1) + 1
  lo, hi = picked[np.r_[0, breaks]], picked[np.r_[breaks - 1, len(picked) - 1]]
  first = firsts[lo]
  return list(zip(first.tolist(), (firsts[hi + 1] - first).tolist(), strict=True))


class MapMesh(NamedTuple):
  vertices: np.ndarray  # birds_eye_gpu strip of a whole tile, in its north/east frame: curbs, then asphalt


def _map_mesh(anchor) -> MapMesh:
  """Every map line of a tile as two ribbons, its curb and its asphalt, joined into one strip for the GPU pass.
  Built on the tile reader's thread; drawn in one call wherever the tile is."""
  from openpilot.starpilot.ui.birds_eye_map import WIDTHS
  pins = _junction_keys(anchor)
  curbs: dict[int, list] = {}
  fills: dict[int, list] = {}
  for road_class, line in anchor.lines:
    dense = _densify(_round_corners(np.asarray(line, dtype=np.float64), pins), MAP_CELL / 2)
    if dense.shape[0] < 2:
      continue
    fill, edge, scale = GPU_MAP_STYLE.get(road_class, GPU_MAP_STYLE[4])
    half = WIDTHS.get(road_class, 4.0) * scale / 2
    if edge is not None:
      curbs.setdefault(road_class, []).append(beg.ribbon(bem.strip_points(*_ribbon(dense, half + MAP_EDGE_WIDTH)), _rgba(edge, 255)))
    fills.setdefault(road_class, []).append(beg.ribbon(bem.strip_points(*_ribbon(dense, half)), _rgba(fill, 255)))
  # Every curb first (minor first), then every asphalt fill, so crossings join cleanly.
  for cls, joint, arc, curb in _street_returns(anchor.lines):
    fill, edge, _ = GPU_MAP_STYLE[cls]
    fan = np.broadcast_to(joint, arc.shape)
    if edge is not None:
      curbs.setdefault(cls, []).append(beg.ribbon(bem.strip_points(fan, curb), _rgba(edge, 255)))
    fills.setdefault(cls, []).append(beg.ribbon(bem.strip_points(fan, arc), _rgba(fill, 255)))
  ordered = [p for c in sorted(curbs, reverse=True) for p in curbs[c]] + [p for c in sorted(fills, reverse=True) for p in fills[c]]
  return MapMesh(beg.join(ordered))


MAP_ROUND_MAX = math.radians(100.0)  # corners sharper than this are junctions or hairpins, left as drawn
MAP_ROUND_MIN_LEG = 8.0              # m: short legs are already dense enough to look smooth, only long simplified ones are cut
MAP_ROUND_MAX_M = 5.0                # most a corner moves, so a simplified long leg cannot leave a gap at a junction
MAP_ROUND_CUT = 0.25                 # share of each leg a corner is cut back by, per pass


def _round_corners(line: np.ndarray, pins: set | None = None, passes: int = 1) -> np.ndarray:
  """Chaikin corner cutting on a map polyline: the simplified geometry of a curve becomes a smooth curve, its ends,
  any sharp corner and any junction vertex (see _junction_keys) stay put, and no corner moves more than
  MAP_ROUND_MAX_M. Built once per tile on the tile reader's thread."""
  for _ in range(passes):
    if line.shape[0] < 3:
      return line
    back, here, ahead = line[:-2], line[1:-1], line[2:]
    u, v = here - back, ahead - here
    cross = u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]
    turn = np.abs(np.arctan2(cross, np.einsum('ij,ij->i', u, v)))
    soft = (turn > 0.02) & (turn < MAP_ROUND_MAX) & (np.maximum(np.hypot(*u.T), np.hypot(*v.T)) > MAP_ROUND_MIN_LEG)
    if not soft.any():
      return line
    if pins:
      for i in np.flatnonzero(soft):
        if tuple(np.round(here[i] * 4.0).astype(np.int64).tolist()) in pins:
          soft[i] = False
    back_cut = np.minimum(MAP_ROUND_CUT, MAP_ROUND_MAX_M / np.maximum(np.hypot(*u.T), 1e-6))
    ahead_cut = np.minimum(MAP_ROUND_CUT, MAP_ROUND_MAX_M / np.maximum(np.hypot(*v.T), 1e-6))
    out = [line[:1]]
    for i in range(1, line.shape[0] - 1):
      if soft[i - 1]:
        out.append(line[i] - u[i - 1] * back_cut[i - 1])
        out.append(line[i] + v[i - 1] * ahead_cut[i - 1])
      else:
        out.append(line[i:i + 1])
    out.append(line[-1:])
    line = np.vstack(out)
  return line


def _densify(line: np.ndarray, step: float) -> np.ndarray:
  """The polyline with segments longer than `step` split evenly."""
  steps = np.linalg.norm(np.diff(line, axis=0), axis=1)
  if not steps.size or steps.max() <= step:
    return line
  dense = [line[:1]]
  for a, b, d in zip(line[:-1], line[1:], steps, strict=True):
    n = max(1, math.ceil(d / step))
    dense.append(a + np.outer(np.arange(1, n + 1) / n, b - a))
  return np.concatenate(dense)


def _cuts(line: np.ndarray, length: float) -> list[tuple[int, int]]:
  """Row ranges [lo, hi) of pieces about `length` long, each sharing its last row with the next one's first."""
  along = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1))))
  bounds = np.searchsorted(along, np.arange(length, along[-1], length))
  edges = [0, *sorted(set(bounds.tolist()) - {0, line.shape[0] - 1}), line.shape[0] - 1]
  return [(lo, hi + 1) for lo, hi in zip(edges[:-1], edges[1:], strict=True) if hi > lo]


def _ribbon(points: np.ndarray, half: float) -> tuple[np.ndarray, np.ndarray]:
  prev, nxt = np.vstack((points[:1], points[:-1])), np.vstack((points[1:], points[-1:]))
  tangent = nxt - prev
  tangent /= np.maximum(np.linalg.norm(tangent, axis=1, keepdims=True), 1e-6)
  normal = np.stack((-tangent[:, 1], tangent[:, 0]), axis=1) * half
  return points + normal, points - normal


class _DefaultText:
  """gui_app fonts; screens with their own bitmap fonts pass a drawer instead."""
  def measure(self, text: str, size: float) -> tuple[float, float]:
    from openpilot.system.ui.lib.application import FontWeight, gui_app
    from openpilot.system.ui.lib.text_measure import measure_text_cached
    measured = measure_text_cached(gui_app.font(FontWeight.SEMI_BOLD), text, int(size))
    return measured.x, measured.y

  def draw(self, text: str, size: float, x: float, y: float, color: rl.Color) -> None:
    from openpilot.system.ui.lib.application import FontWeight, gui_app
    rl.draw_text_ex(gui_app.font(FontWeight.SEMI_BOLD), text, rl.Vector2(x, y), size, 0, color)


def _settling(error: float, band: float, settling: bool) -> bool:
  return abs(error) > band or (settling and abs(error) > band / 8)


def _rgba(rgb, alpha) -> tuple[int, int, int, int]:
  return int(rgb[0]), int(rgb[1]), int(rgb[2]), int(max(0, min(255, alpha)))


def _color(rgb, alpha) -> rl.Color:
  return rl.Color(*_rgba(rgb, alpha))


# ---- C-call lists -------------------------------------------------------------------------------
# An op list is a ready-made list of raw raylib calls, (function, *args), replayed by _run. Strip and fan ops hold
# their float32 points as a ctypes view of the array (which keeps it alive) and a prebuilt Color struct, so a
# replay converts nothing.

_call = getattr(operator, 'call', lambda function, *args: function(*args))


def _ccolor(rgba) -> object:
  r, g, b, a = rgba
  return _ccolor_cached(int(r), int(g), int(b), int(max(0, min(255, round(a)))))


@lru_cache(maxsize=1024)
def _ccolor_cached(r: int, g: int, b: int, a: int) -> object:
  """A Color struct, shared: ops only read it."""
  return _CColor(r, g, b, a)


def _points(pts: np.ndarray):
  arr = np.require(pts, dtype=np.float32, requirements=('C', 'W'))
  return (ctypes.c_float * arr.size).from_buffer(arr), arr.shape[0]


def _strip(pts: np.ndarray, rgba) -> tuple:
  """One DrawTriangleStrip call: interleaved [L0, R0, L1, R1, ..] points in one colour."""
  ptr, n = _points(pts)
  return _raw.DrawTriangleStrip, ptr, n, _ccolor(rgba)


def _fan(pts: np.ndarray, rgba) -> tuple:
  """One DrawTriangleFan call: a convex polygon in one colour."""
  ptr, n = _points(pts)
  return _raw.DrawTriangleFan, ptr, n, _ccolor(rgba)


def _strips(points: np.ndarray, runs, colors) -> list:
  """DrawTriangleStrip ops over row runs [(lo, hi)] of one ribbon's interleaved points (bem.strip_points), each in
  its own colour. All share one buffer: each op's pointer is an offset into it, and the buffer itself rides along
  as a trailing no-op entry so the pointers stay valid as long as the op list lives."""
  if not runs:
    return []
  arr = np.require(points, dtype=np.float32, requirements=('C', 'W'))
  base, vector2 = arr.ctypes.data, 2 * arr.itemsize
  ops: list = [(_raw.DrawTriangleStrip, base + 2 * lo * vector2, 2 * (hi - lo), _ccolor(rgba)) for (lo, hi), rgba in zip(runs, colors, strict=True)]
  ops.append((_keep, arr))
  return ops


def _keep(*_args) -> None:
  """The no-op an op list ends with to hold its shared point buffer."""


def _run(ops) -> None:
  if ops:
    if _draw_ops is not None and type(ops) is list:
      _draw_ops.run(ops)
    else:
      any(starmap(_call, ops))  # every call returns None, so any() just drains the iterator in C


# Per-vertex quads, kept for the path's per-row colour modes only. Each quad is color0, vertex0, vertex1, color1,
# vertex2, vertex3, so a ribbon row fades along its length.
Layer = list
EMPTY: Layer = []


def _layer(cols, verts) -> Layer:
  """Quads from per-quad colors (Q, 8) [r0, g0, b0, a0, r1, g1, b1, a1] and vertices (Q, 8) [x0, y0 .. x3, y3].

  Built with C-level zips: no Python bytecode runs per vertex, here or in _emit."""
  cols = np.asarray(cols, dtype=np.int32).reshape(-1, 8)
  if not cols.shape[0]:
    return []
  c = cols.T.tolist()
  v = np.asarray(verts, dtype=np.float64).reshape(-1, 8).T.tolist()
  color, vertex = _raw.rlColor4ub, _raw.rlVertex2f

  def calls(function, *columns):  # (function, *args) per quad; repeat() is endless, so not strict
    return zip(repeat(function), *columns, strict=False)

  quads = zip(calls(color, *c[:4]), calls(vertex, *v[0:2]), calls(vertex, *v[2:4]),
              calls(color, *c[4:]), calls(vertex, *v[4:6]), calls(vertex, *v[6:8]), strict=True)
  return list(chain.from_iterable(quads))


def _emit(*layers: Layer) -> None:
  """All quads of the given layers in one rlBegin/rlEnd, through the raw C functions (no binding wrappers)."""
  if not any(layers):
    return
  # Bind the 1x1 white texture the way raylib's own shapes do: a quad batch opened right after text would
  # otherwise continue the font's draw call and sample its atlas.
  _raw.rlSetTexture(_raw.rlGetTextureIdDefault())
  _raw.rlBegin(rl.RL_QUADS)
  for layer in layers:
    if _draw_ops is not None and type(layer) is list:
      _draw_ops.emit(layer)
    else:
      any(starmap(_call, layer))
  _raw.rlEnd()
  _raw.rlSetTexture(0)


def _ribbon_quads(left: np.ndarray, right: np.ndarray, rows: np.ndarray, valid: np.ndarray) -> Layer:
  """Quads between consecutive valid rows of (N, 2) ribbon sides with one RGBA per row.

  Rows fully transparent at both ends are dropped."""
  rgba = np.clip(rows, 0, 255).astype(np.int32)
  verts = np.concatenate((left[:-1], right[:-1], right[1:], left[1:]), axis=-1)
  keep = valid[:-1] & valid[1:] & ((rgba[:-1, 3] > 0) | (rgba[1:, 3] > 0))
  cols = np.concatenate((rgba[:-1], rgba[1:]), axis=-1)
  return _layer(cols[keep], verts[keep])


# ---- op lists as GPU vertices ------------------------------------------------------------------
# The GPU pass draws the same op lists: each strip or fan becomes a birds_eye_gpu vertex array once, the first time the
# list is seen, and the frame's arrays are joined into one strip.

def _op_array(op) -> np.ndarray:
  """(n, 2) float32 view of a strip or fan op's points (a ctypes array, or an address into a shared buffer)."""
  pointer, n = op[1], op[2]
  buffer = (ctypes.c_float * (2 * n)).from_address(pointer) if isinstance(pointer, int) else pointer
  return np.frombuffer(buffer, dtype=np.float32, count=2 * n).reshape(n, 2)


def _op_vertices(ops, kind: float = beg.FLAT, parameter: float = 0.0) -> list:
  """The strip and fan ops of an op list as vertex arrays; a strip keeps its sides for the anti-aliased edges."""
  parts = []
  for op in ops or ():
    function = op[0]
    if function is _raw.DrawTriangleStrip or function is _raw.DrawTriangleFan:
      colour = op[3]
      rgba = (colour.r, colour.g, colour.b, colour.a)
      points = _op_array(op)
      parts.append(beg.ribbon(points, rgba, kind, parameter) if function is _raw.DrawTriangleStrip else beg.fan(points, rgba))
  return parts


def _gpu_ribbon(left: np.ndarray, right: np.ndarray, valid: np.ndarray, rgb, alpha, kind: float = beg.FLAT,
                spread: float = 1.0) -> list:
  """A ribbon's unbroken runs as vertex arrays, its alpha (scalar or per row) and colour (rgb (3,) or per row (N, 3))
  interpolated smoothly along it on the GPU, so a soft end is one strip instead of stepped constant-alpha pieces.
  spread > 1 widens it about its middle (the path's halo)."""
  n = left.shape[0]
  rows = np.empty((n, 4))
  rows[:, :3] = rgb
  rows[:, 3] = alpha
  ok = valid & np.isfinite(left).all(axis=1) & np.isfinite(right).all(axis=1) & (rows[:, 3] > 0.0)
  if spread != 1.0:
    centre, half = (left + right) / 2, (right - left) / 2 * spread
    left, right = centre - half, centre + half
  parts = []
  for lo, hi in bem.valid_runs(ok):
    if hi - lo >= 2:
      colours = np.repeat(rows[lo:hi], 2, axis=0)
      parts.append(beg.ribbon(bem.strip_points(left[lo:hi], right[lo:hi]), colours, kind))
  return parts


# ---- the ground pass ----------------------------------------------------------------------------

def _matrix_array(matrix: _CMatrix) -> np.ndarray:
  return np.frombuffer(matrix, dtype=np.float32).reshape(4, 4).astype(np.float64)


@lru_cache(maxsize=8)
def _fan_triangles(starts: tuple) -> tuple[np.ndarray, np.ndarray]:
  """Each convex face's fan as triangles: (T, 3) vertex indices and (T,) the face each came from, in face order."""
  corners, faces = [], []
  for f, (a, b) in enumerate(zip(starts, starts[1:], strict=False)):
    for v in range(a + 1, b - 1):
      corners.append((a, v, v + 1))
      faces.append(f)
  return np.array(corners, dtype=np.intp).reshape(-1, 3), np.array(faces, dtype=np.intp)


def _op_triangles(ops) -> tuple[np.ndarray, np.ndarray] | None:
  """The triangles a list of DrawTriangleStrip/Fan ops draws, in order: (N, 3) positions and (N, 4) colours, or None
  when the list holds any other call."""
  points, colours = [], []
  strip, fan = _raw.DrawTriangleStrip, _raw.DrawTriangleFan
  for op in ops:
    func = op[0]
    if func is _keep:
      continue
    if func is not strip and func is not fan:
      return None
    pointer, n, colour = op[1], op[2], op[3]
    if n < 3:
      continue
    address = pointer if isinstance(pointer, int) else ctypes.addressof(pointer)
    pts = np.ctypeslib.as_array((ctypes.c_float * (2 * n)).from_address(address)).reshape(n, 2)
    k = np.arange(n - 2)
    first = k if func is strip else np.zeros_like(k)
    points.append(pts[np.stack((first, k + 1, k + 2), axis=1).ravel()])
    colours.append(np.broadcast_to(np.array((colour.r, colour.g, colour.b, colour.a), dtype=np.uint8), (3 * (n - 2), 4)))
  positions = np.zeros((sum(map(len, points)), 3), dtype=np.float32)
  if points:
    positions[:, :2] = np.concatenate(points)
  return positions, (np.concatenate(colours) if colours else np.zeros((0, 4), dtype=np.uint8))


def _draw_buffers(gpu, items, alpha: float = 1.0) -> None:
  """Uploaded triangle lists [(buffers, model matrix or None[, vertex runs])], each whole or by its runs, in order over
  what is already drawn, through the current rlgl projection and modelview, faded by alpha."""
  if not items:
    return
  _raw.rlDrawRenderBatchActive()
  modelview, outer = _matrix_array(_raw.rlGetMatrixModelview()), _matrix_array(_raw.rlGetMatrixTransform())
  if _same_matrix(outer, modelview):
    outer = np.eye(4)
  camera = _matrix_array(gpu.projection()) @ modelview @ outer
  gpu.enable_shader(gpu.shader_id())
  gpu.texture_slot(0)
  gpu.enable_texture(gpu.default_texture())
  slot = ctypes.c_int(0)
  gpu.uniform(gpu.loc_texture, ctypes.byref(slot), gpu.UNIFORM_INT, 1)
  gpu.uniform(gpu.loc_color, (ctypes.c_float * 4)(1.0, 1.0, 1.0, alpha), gpu.UNIFORM_VEC4, 1)
  try:
    for buffers, model, *runs in items:
      if not buffers[3]:
        continue
      mvp = np.ascontiguousarray(camera if model is None else camera @ model, dtype=np.float32)
      gpu.uniform_matrix(gpu.loc_mvp, _CMatrix.from_buffer_copy(mvp))
      gpu.bind(buffers)
      for first, count in (runs[0] if runs else ((0, buffers[3]),)):
        gpu.draw_arrays(first, count)
      gpu.disable_vao()
      gpu.disable_vbo()
  finally:
    gpu.disable_texture()
    gpu.disable_shader()


def _draw_triangles(gpu, positions: np.ndarray, colors: np.ndarray) -> None:
  """A triangle list in screen pixels, in one draw call, in order over what is already drawn."""
  if not len(positions):
    return
  buffers = gpu.upload(positions, colors)
  try:
    _draw_buffers(gpu, [(buffers, None)])
  finally:
    gpu.release(buffers)


def _begin_ground(view: bem.ViewParams) -> _CMatrix:
  """Make raylib project the ground plane: until _end_ground, every 2D shape drawn (in meters, x forward, y right)
  lands on the road as the camera sees it. Returns the modelview to restore.

  raylib applies a pushed matrix to each vertex on the CPU as an affine transform, which cannot carry the
  perspective divide, so the camera goes into the modelview (the GPU's matrix, as in raylib's own 3D mode) with
  the caller's pushed transform folded in ahead of it, and the CPU transform is identity for the pass. With no
  matrix pushed, rlgl's transform slot holds a copy of the modelview and is not applied, so it is left out."""
  _raw.rlDrawRenderBatchActive()
  saved = _raw.rlGetMatrixModelview()
  modelview, outer = _matrix_array(saved), _matrix_array(_raw.rlGetMatrixTransform())
  if _same_matrix(outer, modelview):
    outer = np.eye(4)
  _raw.rlPushMatrix()
  _raw.rlLoadIdentity()
  camera = modelview @ outer @ bem.ground_matrix(view)
  _raw.rlSetMatrixModelview(_CMatrix(*camera.astype(np.float32).ravel().tolist()))
  return saved


def _end_ground(saved: _CMatrix) -> None:
  _raw.rlDrawRenderBatchActive()
  _raw.rlSetMatrixModelview(saved)
  _raw.rlPopMatrix()


# ---- car bodies ---------------------------------------------------------------------------------

SKIRT, ROOF_HEIGHT = 0.3, 1.42  # meters above the road: the sills and the roof
DECK_NOSE, DECK_COWL, DECK_REAR, DECK_TAIL = 0.66, 0.86, 0.9, 0.78  # the deck's height: nose, windscreen, rear window, tail
BODY, GLASS, LIGHT = 0, 1, 2                  # a face's part: which palette entry colours it
TRIM, HEADLIGHT, PENUMBRA, CONTACT = 3, 4, 5, 6
AMBIENT, DIFFUSE = 0.56, 0.5                  # flat shading: a face is AMBIENT + DIFFUSE * max(0, normal . light)
LIGHT_DIRECTION = np.array([-0.35, -0.3, 0.9]) / np.linalg.norm([-0.35, -0.3, 0.9])  # toward the light: above, behind, left


class CarMesh(NamedTuple):
  """A low-poly car centred at the origin (x forward, y right, z up), faces in painter order for a camera above:
  body walls, tail lights, deck, cabin walls, roof. Every face is a convex polygon."""
  vertices: np.ndarray   # (V, 3)
  parts: tuple           # per face: BODY, GLASS or LIGHT
  normals: np.ndarray    # (F, 3), outward
  centres: np.ndarray    # (F, 3)
  face_offsets: np.ndarray  # normal dot centre, for backface culling
  index: np.ndarray      # the faces' vertex indices, concatenated
  starts: tuple          # (F + 1,) offsets of each face in index


def _car_width(u, hw: float):
  """Half width at u (-1 tail .. 1 nose): a superellipse plan, rounded at the corners, a little narrower at the nose,
  and pinched at the doors so the wheel arches stand out."""
  u = np.asarray(u, dtype=np.float64)
  waist = 1.0 - 0.05 * np.exp(-((u + 0.05) / 0.24) ** 2)
  return hw * (1.0 - np.abs(0.985 * u) ** 5) ** 0.2 * (1.0 - 0.06 * np.clip(u, 0.0, None)) * waist


def _car_deck(u):
  """The body's top line at u: it dips to the nose, runs level past the cabin and drops a little to the tail."""
  u = np.asarray(u, dtype=np.float64)
  cowl, tail = 0.3, -0.74
  nose = DECK_COWL - (DECK_COWL - DECK_NOSE) * (np.clip(u - cowl, 0.0, None) / (1 - cowl)) ** 1.6
  rear = DECK_REAR - (DECK_REAR - DECK_TAIL) * (np.clip(tail - u, 0.0, None) / (1 + tail)) ** 2
  middle = DECK_REAR + (DECK_COWL - DECK_REAR) * np.clip((u - tail) / (cowl - tail), 0.0, 1.0)
  return np.where(u > cowl, nose, np.where(u < tail, rear, middle))


@lru_cache(maxsize=8)
def _car_plan(length: float, width: float) -> np.ndarray:
  """The rounded footprint (N, 2), centred, in car_outline's vertex order: nose, left flank, tail, right flank."""
  u = np.sin(np.linspace(1.0, -1.0, 12) * math.pi / 2)
  w = _car_width(u, width / 2)
  return np.concatenate((np.column_stack((u * length / 2, -w)), np.column_stack((u[::-1] * length / 2, w[::-1]))))


def car_plan(x: float, y: float, heading: float, length: float, width: float) -> np.ndarray:
  return bem.rotate_offsets(_car_plan(length, width), x, y, heading)


def _loft(rings: np.ndarray, parts) -> list:
  """Quads between consecutive (stations, P, 3) rings; parts(station, band) picks each one's palette entry."""
  stations, points = rings.shape[:2]
  return [(rings[i, b], rings[i + 1, b], rings[i + 1, b + 1], rings[i, b + 1], parts(i, b))
          for b in range(points - 1) for i in range(stations - 1)]


@lru_cache(maxsize=8)
def _car_mesh(length: float, width: float, fine: bool = True, *, traffic=False, shadow=False) -> CarMesh:
  """A rounded low-poly car: a lofted body with a crowned top and flat bumpers, a narrower glass cabin on top with a
  raked windscreen and a body-colour roof, and a tail-light bar. Faces are in painter's order for a camera above:
  the body (convex, so any order), the lights on its tail, then the cabin."""
  hl, hw = length / 2, width / 2
  t = np.linspace(-1.0, 1.0, 11 if fine else 7)
  u = np.sin(t * math.pi / 2)  # stations bunch up at the rounded ends
  x, w, deck = u * hl, _car_width(u, hw), _car_deck(u)
  sill = SKIRT + 0.1 * np.abs(u) ** 4
  crown = (1.0, 0.92, 0.66, 0.3, 0.0) if fine else (1.0, 0.6, 0.0)
  lift = (0.0, 0.018, 0.038, 0.048, 0.05) if fine else (0.0, 0.035, 0.05)
  # (width share, height share of sill..deck) up the flank
  side = [(0.93, 0.0), (1.0, 0.42), (0.98, 0.78)] if fine else [(0.94, 0.0), (1.0, 0.55)]

  def body_ring(i):
    half = [(f * w[i], sill[i] + h * (deck[i] - sill[i])) for f, h in side]
    half += [(c * 0.92 * w[i], deck[i] + d) for c, d in zip(crown, lift, strict=True)]
    ys = [-y for y, _ in half] + [y for y, _ in half[-2::-1]]
    zs = [z for _, z in half] + [z for _, z in half[-2::-1]]
    return np.column_stack((np.full(len(ys), x[i]), ys, zs))
  body = np.array([body_ring(i) for i in range(len(u))])
  faces = []
  if shadow:
    # Project contact patches in the car batch so they follow the exact same pose and fade.
    for part, margin in ((PENUMBRA, 0.24), (CONTACT, 0.06)):
      l, r = hl + margin, hw + margin
      faces.append(((-l, -r + .4, 0), (-l + .4, -r, 0), (l - .4, -r, 0), (l, -r + .4, 0),
                    (l, r - .4, 0), (l - .4, r, 0), (-l + .4, r, 0), (-l, r - .4, 0), part))
  if traffic:
    for y in (-.94 * hw, .94 * hw):
      for axle in (-.61 * hl, .61 * hl):
        faces.append(((axle - .32, y, .34), (axle - .22, y, .01), (axle + .22, y, .01), (axle + .32, y, .34), TRIM))
  faces += _loft(body, lambda i, b: BODY)
  faces += [(*body[0][::-1], BODY), (*body[-1], BODY)]
  if traffic:
    nose = hl + .01
    faces.append(((nose, -.38, .34), (nose, .38, .34), (nose, .46, .50), (nose, -.46, .50), TRIM))
    for sign in (-1, 1):
      a, b = sign * .46 * w[-1], sign * .95 * w[-1]
      faces.append(((nose, a, .54), (nose, b, .54), (nose, b, .68), (nose, a, .64), HEADLIGHT))

  back, end = x[0] - 0.01, w[0]
  bar = [(back, -0.82 * end, 0.6), (back, 0.82 * end, 0.6), (back, 0.82 * end, 0.67), (back, -0.82 * end, 0.67)]
  faces.append((*bar, LIGHT))
  for sign in (-1, 1):
    inner, outer = sign * 0.5 * end, sign * 0.86 * end
    faces.append(((back, inner, 0.56), (back, outer, 0.56), (back, outer, 0.71), (back, inner, 0.71), LIGHT))

  front, roof_front, roof_back, rear = 0.27, -0.02, -0.5, -0.76
  sweep = 0.4 * length / 4.6  # m the cabin's corners are pulled in: an arched windscreen and a rounded roof
  cu = np.concatenate((np.linspace(front, roof_front, 4 if fine else 3), np.linspace(roof_front, roof_back, 4 if fine else 2)[1:],
                       np.linspace(roof_back, rear, 4 if fine else 3)[1:]))
  windscreen = np.sin(np.clip((front - cu) / (front - roof_front), 0.0, 1.0) * math.pi / 2) ** 0.8
  back_glass = np.sin(np.clip((cu - rear) / (roof_back - rear), 0.0, 1.0) * math.pi / 2) ** 0.7
  rise = np.where(cu > roof_front, windscreen, np.where(cu < roof_back, back_glass, 1.0))
  cdeck, cw = _car_deck(cu), _car_width(cu, hw)
  top = cdeck + 0.02 + (ROOF_HEIGHT - cdeck) * rise
  roof_crown = (1.0, 0.6, 0.0) if fine else (1.0, 0.5, 0.0)
  roof_lift = (0.0, 0.04, 0.055) if fine else (0.0, 0.04, 0.055)

  def cabin_ring(i):
    base, edge = 0.8 * cw[i], (0.8 - 0.22 * rise[i]) * cw[i]
    half = [(base, cdeck[i] - 0.02)] + [(c * edge, top[i] - 0.055 * rise[i] + d * rise[i])
                                        for c, d in zip(roof_crown, roof_lift, strict=True)]
    ys = np.array([-y for y, _ in half] + [y for y, _ in half[-2::-1]])
    zs = [z for _, z in half] + [z for _, z in half[-2::-1]]
    toward_middle = -1.0 if cu[i] > (roof_front + roof_back) / 2 else 1.0
    return np.column_stack((cu[i] * hl + toward_middle * sweep * (ys / hw) ** 2, ys, zs))
  cabin = np.array([cabin_ring(i) for i in range(len(cu))])
  on_roof = (cu <= roof_front + 1e-9) & (cu >= roof_back - 1e-9)
  faces += _loft(cabin, lambda i, b: BODY if 0 < b < cabin.shape[1] - 2 and on_roof[i] and on_roof[i + 1] else GLASS)
  if fine:
    mx, mz = front * hl - 0.2, _car_deck(front) + 0.16
    for sign in (-1, 1):
      root = 0.78 * float(_car_width(front, hw))
      faces.append(((mx + 0.06, sign * root, mz), (mx - 0.12, sign * (hw + 0.07), mz + 0.03), (mx - 0.2, sign * root, mz), BODY))

  vertices, index, parts, normals, centres, starts = [], [], [], [], [], [0]
  for face in faces:
    points, part = np.array(face[:-1], dtype=np.float64), face[-1]
    index.extend(range(len(vertices), len(vertices) + len(points)))
    vertices.extend(points)
    starts.append(starts[-1] + len(points))
    centre = points.mean(axis=0)
    normal = np.cross(points[2] - points[0], points[3] - points[1] if len(points) > 3 else points[1] - points[0])
    norm = np.linalg.norm(normal)
    normal = normal / norm if norm > 1e-12 else np.array([0.0, 0.0, 1.0])
    if part in (PENUMBRA, CONTACT):
      normal = np.array([0., 0., 1.])
    elif normal @ (centre - (0., 0., .6)) < 0:
      normal = -normal
    normals.append(normal)
    centres.append(centre)
    parts.append(part)
  return CarMesh(np.array(vertices), tuple(parts), np.array(normals), np.array(centres), np.einsum('ij,ij->i', normals, centres), np.array(index), tuple(starts))


class RoadDraw(NamedTuple):
  """Cached ops for one road geometry, in meters on the ground: the road fill, then edges + lane lines."""
  road: list
  lines: list


class PathDraw(NamedTuple):
  """Cached path ops in meters on the ground: constant-alpha strips (or per-vertex quads in a per-row colour
  mode), the curvature edge, and where the path ends (car frame x, y, heading) for the stop bar."""
  strips: list
  quads: Layer
  curve_edge: list
  end: tuple[float, float, float] | None
  under: list = []  # the pavement under a turning path, drawn before the lane lines and the route


class Reference(NamedTuple):
  """The camera that line widths are sized against: the view's height and config at the zoom rounded up to
  WIDTH_REFERENCE_STEP, so road geometry is rebuilt only when the zoom crosses a step, never as it glides."""
  key: tuple
  view: bem.ViewParams


NO_ROAD = RoadDraw([], [])
NO_PATH = PathDraw([], EMPTY, [], None)
_UNSET = object()



def _same_layout(old, new) -> bool:
  """True when new has the arrays old has, in the same shapes (the same lines present)."""
  if len(old) != len(new):
    return False
  for a, b in zip(old, new, strict=True):
    if (a is None) != (b is None) or (a is not None and np.shape(a) != np.shape(b)):
      return False
  return True


def point_segment_distance(points: np.ndarray, segments: np.ndarray) -> np.ndarray:
  """(P,) distance from each point (P, 2) to the nearest of the segments (S, 2, 2)."""
  a, b = segments[None, :, 0], segments[None, :, 1]
  ab = b - a
  t = np.clip(np.sum((points[:, None] - a) * ab, axis=2) / np.maximum(np.sum(ab * ab, axis=2), 1e-9), 0.0, 1.0)
  closest = a + t[..., None] * ab
  return np.min(np.hypot(*(points[:, None] - closest).transpose(2, 0, 1)), axis=1)

class BirdsEyeRenderer(Widget):
  """3D chase view. Feed it with poll(sm, started_frame) or ingest(...), then render(rect).

  panel=True draws a rounded translucent card (overlay); panel=False fills the rect edge to edge.

  Geometry that only changes with the settings, the lateral state or a new model frame (road, lane lines, path)
  is built once in meters and replayed from cache whatever the camera does. Scene arrays are treated as
  immutable: ingest() replaces them, and the cache keys on their identity.
  """

  def __init__(self, config: bem.BirdsEyeConfig | None = None, text=None,
               source: Callable[[], tuple] | None = None):
    super().__init__()
    self.config = config or bem.BirdsEyeConfig()
    self.text = text or _DefaultText()
    # Returns (sm, started_frame); None means the caller ingests data itself.
    self.source = source
    self.panel = True
    self.opacity = 1.0
    self.road_style: dict = {}
    self.metric = True
    self.long_control = True
    self.speed_limit_sign = True  # off when the layout's own speed-limit widget draws above the view
    self.navigation = None        # the screen's NavigationDisplay, set by the caller each frame
    self.map_underlay = None      # starpilot.ui.birds_eye_map.MapUnderlay, from the screen that owns one
    self._map_shift = (0.0, 0.0)  # (lateral m, turn rad) that lays the GPS map on the model's road
    self._shift_settling = self._turn_settling = False
    self._align_source = 'none'
    self._switch = -math.inf
    self._street_until, self._street_on = -math.inf, False
    self._turn_until = -math.inf  # a turning path stays one for TURN_HOLD_S after the model last turned it
    self._acquiring = False
    self._road_shown = None  # the model road last drawn, so the map is matched to what is on screen
    self._map_near: dict = {}
    self._map_bounds: dict = {}  # id(tile) -> (tile, lo north, lo east, hi north, hi east) of each segment's box
    self._map_locked = False      # the map has been lined up with the model's road: only then is it shown
    self._map_segments = np.empty((0, 2, 2))
    self._map_lane_count = 0  # this frame's map segments near the car, car frame before alignment
    self._lane_line_count = 0  # lanes drawn: the map's count or the camera's, whichever is more
    self._vision_lane_state = (0, collections.deque())  # (shown, recent (time, count)) of the camera's lane count
    self._map_lock_at = -math.inf
    self._map_vis = 0.0
    self._map_doubt = False
    self._buildings_checked = -math.inf
    self._building_conflict_until = -math.inf  # the map drew the car or the cars it sees inside buildings until then
    self._ego_in_building, self._cars_in_buildings = False, 0
    self._fuse_good = None  # (geometry, when) of the last frame the map could be fused, held through brief misses
    self._map_jump: tuple[float, float] | None = None  # (lateral, since) of a far match waiting to repeat
    self._map_clock: float | None = None
    self._map_colours: tuple = (None, {})  # (alpha, layer key -> Color) of the map tiles
    self._building_gpu: dict = {}  # id(BuildingMesh) -> its uploaded buffers
    self.gpu_render = GPU_RENDER  # draw through the GPU pass where it runs (see _gpu_pass)
    self._gpu_parts: dict = {}    # name -> (the op list it was made from, its vertices)
    self._map_gpu: dict = {}      # id(Anchor) -> (anchor, its uploaded MapMesh)
    self._car_gpu: dict = {}      # 'ego' / 'lead' -> uploaded car mesh
    self._gpu_route: list = []    # this frame's route ops, for the GPU pass's ground strip
    self._nav_sample = None
    self._sign_positions: dict = {}
    self._route_approximate = False
    self._map_retry_at = 0.0
    self._control_masks: dict = {}  # id(BuildingMesh) -> (mesh, when, which of its controls are on the car's road)
    self._route_dense: tuple = (None, [])
    self.parent_clip: rl.Rectangle | None = None
    self.clock = time.monotonic
    self.clock_ns = time.monotonic_ns  # the logMonoTime clock lane-centering freshness is judged against
    self.scene = BirdsEyeScene(grid=bem.sample_grid(bem.zoomed_config(self.config, bem.far_x_max(self.config))))
    self._throttle_blend = 1.0
    self._last_model_frame = -1
    self._rainbow = None
    self._car_fresh = False  # the last poll read a current carState (the rainbow path scrolls with its speed)
    self._lead_model = None
    self._cache: dict[str, tuple] = {}
    self._tile_ops: dict[int, tuple] = {}  # id(cells) -> (cells, alpha, picked calls, ops) of the last frame
    self._settled_arrays: dict[str, tuple] = {}  # name -> (arrays, eased values, when, extent) of the last build
    self._zoom = bem.ZoomFilter(self.config)
    self._zoom_clock: float | None = None
    self.speed_zoom = False       # fixed camera by default; True restores the speed/lead zoom
    self._labels: list[tuple[float, float]] = []  # last drawn label positions, for the jitter filter
    self._limit_frame: tuple[tuple, float | None] | None = None
    self._stop_frames = 0
    self._camera_yaw = 0.0
    self._camera_time = None
    self._eased: dict[str, tuple[float, float]] = {}
    self._fused: tuple = (None, None, None)
    self._map_reach: dict = {}
    self._blended: tuple = (None, None, None)
    self._map_placed: list = []
    from openpilot.starpilot.render_objects.timings import Receiver
    self.objects = ObjectLayer()
    self._detector_active = False
    self._receiver = Receiver()
    self._model_big = None
    self._tile_pass = None
    self._lead_matches = {}
    self._lead_cars = set()
    self._vehicle_history = {}
    self._range_scale = {}
    self._closing_since = {}
    self._turn_offsets = {}
    self._body_angles = {}
    self._profile_samples = {}
    self._parked_bodies = {}
    self._lot_until = -math.inf
    self._aisle_until = -math.inf
    self._lot_yaw = 0.
    self._driveways = {}
    self._profiles = {}
    self._end_cars = {}
    self._end_distance = None
    self._parking_visibility = {}
    self._street_span = None
    self._shoulder_sample = None
    self._road_shoulder = bef.SHOULDER
    self._outer_fill = None
    self._stopped_profile = None
    self._fill_state = None
    self._fill_amount = 0.
    self._fill_width = 0.
    self._display_ranges = {}
    self._island_tracks = {}
    self._divider = None
    self._curb_cars = {}
    self._car_visibility = {}

    self._aisle = None
    self._stalls = {}
    self._lead_hint = None
    self._approach = None
    self._exit_width = None
    self._exit_at = -math.inf
    self._along = (0., 0.)
    self._street_fit = None
    self._object_cars: list = []
    self._profile_file = os.getenv('BIRDS_EYE_PROFILE')
    self._frame_times = []
    self.stats = ViewStats()
    self._fuse_amount = 0.0
    self._log_state: tuple | None = None
    self._log_state_at = -math.inf
    if self._profile_file:
      import cProfile
      self._profiler = cProfile.Profile()

  def close(self) -> None:
    """Release buffers owned by this view while its GL context is current."""
    if self._map_gpu or self._car_gpu:
      gp = _gpu_pass()
      for _, mesh in self._map_gpu.values():
        gp.release(mesh)
      for mesh in self._car_gpu.values():
        gp.release(mesh)
      self._map_gpu.clear()
      self._car_gpu.clear()
    if self._building_gpu or self._tile_ops:
      gpu = _gpu()
      for buffers in self._building_gpu.values():
        gpu.release(buffers)
      for entry in self._tile_ops.values():
        if entry[4] is not None:
          gpu.release(entry[4])
      self._building_gpu.clear()
      self._tile_ops.clear()
    self._cache.clear()
    self._gpu_parts.clear()

  # ---- data -------------------------------------------------------------------------------------

  def ingest(self, model=None, radar_state=None, car_state=None, *, engaged=None, experimental=None,
             allow_throttle=None, lat_active=None, lane_centering_direction=None, curve=_UNSET, speed_limit=_UNSET,
             plan=None, op_accel=None) -> None:
    """Accept one observation. model=None keeps the last good road geometry.

    lane_centering_direction is lane_feedback.direction(): -1, 0 or +1 (the side whose line turns blue).
    curve (CurveMark or None) and speed_limit (m/s or None) replace the last value when given."""
    scene = self.scene
    tracks = None
    if model is not None:
      path, accel, lanes, probs, edges, stds = model_lines(model, scene.grid)
      was_valid = scene.valid
      scene.path = bem.smooth(scene.path, path, SMOOTHING) if scene.valid else path
      scene.path_accel = accel
      scene.lanes = [bem.smooth(old, new, SMOOTHING) for old, new in zip(scene.lanes, lanes, strict=False)] \
        if scene.valid and len(scene.lanes) == len(lanes) else lanes
      scene.edges = [bem.smooth(old, new, SMOOTHING) for old, new in zip(scene.edges, edges, strict=False)] \
        if scene.valid and len(scene.edges) == len(edges) else edges
      scene.lane_probs, scene.edge_stds = probs, stds
      scene.draw_distance = camera_draw_distance(model)
      self._ingest_stop(model, radar_state)
      scene.valid = bool(np.isfinite(path).any() or any(np.isfinite(lane).any() for lane in lanes))
      extras = model_extras(model, scene.grid)
      if not np.array_equal(extras.lane_stds, scene.lane_stds):
        scene.lane_stds = extras.lane_stds
      scene.path_curvature = extras.curvature
      xy = model_path_xy(model)
      scene.path_xy = bem.smooth(scene.path_xy, xy, SMOOTHING) if was_valid and xy is not None and scene.path_xy is not None else xy
      now = self.clock()
      if path_turns(scene.path_xy):
        self._turn_until = now + TURN_HOLD_S
      scene.path_turn = now < self._turn_until
      ok = np.isfinite(scene.path)
      scene.path_slope = float((np.abs(np.diff(scene.path[ok])) / np.diff(scene.grid[ok])).max()) if np.count_nonzero(ok) >= 8 else 0.0
      scene.lane_ystds, scene.edge_ystds = extras.lane_ystds, extras.edge_ystds
      scene.model_leads = tracks = extras.tracks
      scene.lane_change_state, scene.lane_change_direction = extras.lane_change_state, extras.lane_change_direction
      scene.hard_brake, scene.should_stop = extras.hard_brake, extras.should_stop
      self._lead_model = model
    if radar_state is not None:
      one = radar_state.leadOne
      scene.lead_one_d = float(one.dRel) if one.present and math.isfinite(one.dRel) else None
    if radar_state is not None or model is not None:
      scene.leads = self._smooth_leads(scene.leads, scene_leads(radar_state, self._lead_model,
                                                                scene.model_leads if tracks is None else tracks))
    if car_state is not None:
      scene.steering_deg = float(car_state.steeringAngleDeg)
      scene.left_blinker, scene.right_blinker = bool(car_state.leftBlinker), bool(car_state.rightBlinker)
      scene.left_blindspot = bool(getattr(car_state, 'leftBlindspot', False))
      scene.right_blindspot = bool(getattr(car_state, 'rightBlindspot', False))
      v_ego = getattr(car_state, 'vEgo', None)
      scene.v_ego = float(v_ego) if v_ego is not None and math.isfinite(v_ego) else scene.v_ego
      a_ego = getattr(car_state, 'aEgo', None)
      scene.braking = bool(getattr(car_state, 'brakePressed', False)) or any(
        isinstance(a, (int, float)) and math.isfinite(a) and a < BRAKE_LIGHT_ACCEL for a in (a_ego, op_accel))
    if engaged is not None:
      scene.engaged = bool(engaged)
    if experimental is not None:
      scene.experimental = bool(experimental)
    if allow_throttle is not None:
      scene.allow_throttle = bool(allow_throttle)
    if lat_active is not None:
      scene.lat_active = bool(lat_active)
    if lane_centering_direction is not None:
      scene.lane_centering_direction = int(np.sign(lane_centering_direction))
    if curve is not _UNSET:
      scene.curve = curve
    if plan is not None:
      scene.plan_accel = plan_accel_on_grid(plan, scene.grid)
    if speed_limit is not _UNSET:
      scene.speed_limit_mps = float(speed_limit) if speed_limit is not None and math.isfinite(speed_limit) and speed_limit > 0 else None

  def _ingest_stop(self, model, radar_state) -> None:
    """A planned stop with no lead to stop behind (a stop sign or red light), shown once it persists."""
    try:
      d = bem.planned_stop(model.velocity.x, model.position.x)
    except AttributeError:
      d = None
    if d is not None and radar_state is not None:
      for lead in (radar_state.leadOne, radar_state.leadTwo):
        if lead.present and math.isfinite(lead.dRel) and lead.dRel + EGO_FRONT < d + 15.0:
          d = None  # the lead is what it is stopping for
          break
    if d is None or not STOP_LINE_RANGE[0] < d < STOP_LINE_RANGE[1]:
      self._stop_frames = 0
      self.scene.stop_d = None
      return
    self._stop_frames += 1
    previous = self.scene.stop_d
    smoothed = d if previous is None else previous + 0.3 * (d - previous)
    self.scene.stop_d = smoothed if self._stop_frames >= STOP_LINE_FRAMES else None

  @staticmethod
  def _smooth_leads(previous, current):
    out = []
    for lead in current:
      match = next((p for p in previous if p.radar == lead.radar and abs(p.d_rel - lead.d_rel) < 5 and abs(p.y - lead.y) < 1.5), None)
      if match is not None:
        lead = replace(lead, d_rel=match.d_rel + (lead.d_rel - match.d_rel) * LEAD_SMOOTHING,
                       y=match.y + (lead.y - match.y) * LEAD_SMOOTHING)
      out.append(lead)
    return out

  def poll(self, sm, started_frame: int) -> None:
    """Read SubMaster services; road geometry changes only on a fresh modelV2."""
    def fresh(name):
      return bool(sm.valid.get(name, False) if hasattr(sm.valid, 'get') else sm.valid[name]) and sm.recv_frame[name] >= started_frame

    model = None
    if fresh('modelV2') and sm.updated['modelV2'] and sm.recv_frame['modelV2'] != self._last_model_frame:
      model = sm['modelV2']
      self._model_big = getattr(model, 'big', None)
      self._last_model_frame = sm.recv_frame['modelV2']
    alive, received = getattr(sm, 'alive', None), sm.recv_frame
    model_frame = received.get('modelV2', started_frame) if hasattr(received, 'get') else received['modelV2']
    if model_frame < started_frame or (hasattr(alive, 'get') and alive.get('modelV2') is False):
      # The model is from an earlier drive or has stopped: its road and leads are not drawn as if they were live.
      self.scene.valid = False
      self._settled_arrays.clear()
      self._model_big = None
      self.scene.model_leads, self._lead_model = [], None
      self.scene.leads = [lead for lead in self.scene.leads if lead.radar]
    radar = sm['radarState'] if fresh('radarState') else None
    if radar is None:
      # No current radarState: its leads go, and the zoom and the path's end stop following the last one.
      self.scene.lead_one_d = None
      self.scene.leads = [lead for lead in self.scene.leads if not lead.radar]
    car = sm['carState'] if fresh('carState') else None
    self._car_fresh = car is not None
    engaged = experimental = allow = None
    if fresh('selfdriveState'):
      engaged = sm['selfdriveState'].enabled
      experimental = sm['selfdriveState'].experimentalMode
    plan = None
    if fresh('longitudinalPlan'):
      allow = sm['longitudinalPlan'].allowThrottle or not self.long_control
      if self.long_control and sm.updated['longitudinalPlan']:
        plan = sm['longitudinalPlan']
    lat_active = bool(fresh('carControl') and sm['carControl'].latActive)
    op_accel = None
    if fresh('carControl') and getattr(sm['carControl'], 'longActive', False):
      op_accel = float(sm['carControl'].actuators.accel)
    # Blue only while the fork's own freshness and consistency rules say the correction applies, on its side.
    lane_dir = self._lane_centering_direction(sm, started_frame) if lat_active else 0
    now_ns = self.clock_ns()
    # Between modelV2 messages the road keeps its last good frame; leads, wheel and blinkers still follow.
    self.stats.mark_input("messages")
    self.ingest(model, radar, car, engaged=engaged, experimental=experimental, allow_throttle=allow,
                lat_active=lat_active, lane_centering_direction=lane_dir,
                curve=read_curve(sm, now_ns, started_frame), speed_limit=self._read_speed_limit(sm, now_ns, started_frame),
                plan=plan, op_accel=op_accel)
    self.stats.mark_input("scene")
    # Drop only the detector layer when driving falls back to the onboard GPU.
    enabled = self._car_fresh and fresh('modelV2') and self._model_big is True
    if self._detector_active and not enabled:
      for cache in (self._lead_matches, self._lead_cars, self._vehicle_history, self._range_scale, self._closing_since,
                    self._turn_offsets, self._body_angles, self._profile_samples, self._parked_bodies, self._driveways,
                    self._profiles, self._end_cars, self._parking_visibility, self._display_ranges, self._island_tracks, self._curb_cars,
                    self._car_visibility, self._stalls):
        cache.clear()
      self._lead_hint = self._end_distance = None
      self._object_cars = []
    self._detector_active = enabled
    self.objects.update(self.scene.v_ego, enabled)

  def _lane_centering_direction(self, sm, started_frame: int) -> int:
    try:
      from openpilot.starpilot.lateral.lane_feedback import direction
    except ImportError:
      return 0
    return direction(sm, self.clock_ns(), started_frame)

  def _read_speed_limit(self, sm, now_ns: int, started_frame: int) -> float | None:
    """The valid SLC speed limit (m/s) through the UI's own qualified readers; decoded once per slcState frame."""
    try:
      from openpilot.starpilot.ui.runtime_snapshot import display_message
      from openpilot.starpilot.ui.onroad_state import ObservationKind, speed_limit_from_message
    except ImportError:
      return None
    message = display_message(sm, 'slcState', now_ns, after_frame=started_frame)
    if message is None:
      return None
    frame = (int(sm.recv_frame['slcState']), id(message))
    if self._limit_frame is None or self._limit_frame[0] != frame:
      observation = speed_limit_from_message(message)
      value = observation.speed_limit_mps if observation.kind == ObservationKind.VALID else None
      # The message is kept so its id in the key cannot be reused by a later one.
      self._limit_frame = (frame, float(value) if value is not None and math.isfinite(value) and value > 0 else None, message)
    return self._limit_frame[1]

  # ---- caching ----------------------------------------------------------------------------------

  def _settled(self, name: str, arrays: tuple, eased: tuple = (), extent: float = 0.0) -> tuple[tuple, tuple]:
    """The arrays and eased values the named geometry was last built from, for GEOMETRY_INTERVAL after that build
    while the same lines are present and extent stays within GEOMETRY_JUMP of its value then; else the new ones.
    They key the cache, so model frames in between reuse the geometry."""
    now = self.clock()
    held = self._settled_arrays.get(name)
    if (held is not None and 0.0 <= now - held[2] < GEOMETRY_INTERVAL and abs(extent - held[3]) <= GEOMETRY_JUMP
        and _same_layout(held[0], arrays)):
      return held[0], held[1]
    self._settled_arrays[name] = (arrays, eased, now, extent)
    return arrays, eased

  def _cached(self, name: str, key, build, keep=None):
    """build() once per key. keep holds the objects whose ids are in the key, so those ids stay unique."""
    hit = self._cache.get(name)
    if hit is not None and hit[0] == key:
      return hit[1]
    if name in ('road', 'path'):
      value = self.stats.build(name, build)
    else:
      value = build()
    self._cache[name] = (key, value, keep)
    return value

  # ---- drawing ----------------------------------------------------------------------------------

  def _render(self, rect: rl.Rectangle):
    if self._profile_file:
      start = time.perf_counter()
      self._profiler.runcall(self._render_frame, rect)
      self._frame_times.append((time.perf_counter() - start) * 1000)
      if len(self._frame_times) == 240:
        from openpilot.common.swaglog import cloudlog
        p95, p99 = np.percentile(self._frame_times, [95, 99])
        cloudlog.info(f'birds-eye profiled frame ms p95={p95:.1f} p99={p99:.1f} GPU pass={bool(self.gpu_render and _gpu_pass_state)}')
        self._profiler.dump_stats(self._profile_file)
        self._profiler.clear()
        self._frame_times.clear()
    else:
      start = time.perf_counter()
      self._render_frame(rect)
      self._count_frame((time.perf_counter() - start) * 1000, start)

  def _count_frame(self, ms: float, start: float) -> None:
    from openpilot.starpilot.ui import view3d_log
    try:
      if self._log_state is None:
        self._log_start(view3d_log)
      underlay = self.map_underlay
      held = getattr(self, '_tiles_held', None)
      fix = getattr(underlay, '_car', None) is not None
      if fix:
        for key, attr in (("fix_age_max_ms", "fix_age_ms"), ("pose_error_max_m", "pose_error_m")):
          value = getattr(underlay, attr, None)
          if value is not None and math.isfinite(value):
            self.stats.maximum(key, value)
      fused = self._fuse_amount > 0.0
      scene = self.scene
      from openpilot.starpilot.render_objects.crossing import PROFILE_MAX_AGE_S
      self._receiver.frame(*self.objects.sample, self._model_big, self._object_cars,
                           any(o.track_id < 0 and o.crossing for o in self.objects.shown), PROFILE_MAX_AGE_S, drawn_at=self.clock())
      report = self.stats.frame(ms, render_start=start, map_fix=fix, map_locked=self._map_locked, map_fused=fused,
                                tiles=len(self._map_placed) if fix else 0,
                                buildings=len(held[2]) if held is not None and held[1] is underlay else 0,
                                objects=len(self.objects.shown), scene_valid=bool(scene.valid), car_fresh=self._car_fresh,
                                leads=len(scene.leads or ()))
      state = (fix, self._map_locked, fused, bool(scene.valid), self.objects.failed, self._map_doubt, self._street_on, self._ego_in_building)
      now = self.clock()
      if state != self._log_state and now - self._log_state_at >= 1.0:
        self._log_state, self._log_state_at = state, now
        view3d_log.write("view_state", map_fix=fix, map_locked=self._map_locked, map_fused=fused, model_road=bool(scene.valid),
                         objects_failed=self.objects.failed, map_shift_m=round(self._map_shift[0], 2),
                         map_turn_deg=round(math.degrees(self._map_shift[1]), 2), v_ego=round(scene.v_ego or 0.0, 1),
                         align_source=self._align_source, map_doubt=self._map_doubt, street_base=self._street_on,
                         map_lanes=self._map_lane_count, model_road_m=self._model_road_m(scene),
                         ego_in_building=self._ego_in_building)
      if report is not None:
        from openpilot.common.swaglog import cloudlog
        gpu = bool(self.gpu_render and _gpu_pass_state)
        report.update(self._receiver.summary())
        report.update(map_lanes=self._map_lane_count, model_road_m=self._model_road_m(scene), map_shift_m=round(self._map_shift[0], 2),
                      map_doubt=self._map_doubt, street_base=self._street_on, ego_in_building=self._ego_in_building,
                      cars_in_buildings=self._cars_in_buildings)
        report.update(self.objects.lanes.summary(self._map_lane_count))
        self._receiver.reset()
        cloudlog.event("birds_eye_stats", gpu=gpu, **report)
        view3d_log.write("view_stats", gpu=gpu, **report)
    except Exception:
      self._receiver.reset()
      self.stats.reset(self.clock())

  def _log_start(self, view3d_log) -> None:
    self._log_state = ()
    cfg = self.config
    settings = {}
    try:
      from openpilot.common.params import Params
      from openpilot.starpilot.ui.render_objects import saved
      params = Params()
      settings = {"objects_setting": saved(params), "chestnut_active": params.get_bool("ChestnutActive")}
    except Exception:
      pass
    view3d_log.write("view_start", **view3d_log.versions(), **settings, gpu_render=bool(self.gpu_render),
                     map_underlay=self.map_underlay is not None, metric=self.metric, speed_zoom=self.speed_zoom,
                     road_style=self.road_style, panel=self.panel,
                     config={k: v for k, v in vars(cfg).items() if isinstance(v, (int, float, bool, str))})

  def _render_frame(self, rect):
    self._fuse_amount = 0.0
    if self.source is not None:
      self.stats.begin_input()
      try:
        sm, started_frame = self.source()
        self.poll(sm, started_frame)
        self.stats.mark_input("objects")
      finally:
        self.stats.input_start = None
    self.draw(rect)

  def view_config(self) -> bem.BirdsEyeConfig:
    """self.config zoomed for the current speed, widened to keep a radar leadOne on screen (filtered and quantized: see
    bem.ZoomFilter). Calling it advances the zoom filter by the time since the last call."""
    if self._zoom.cfg is not self.config:
      self._zoom = bem.ZoomFilter(self.config)
    now = self.clock()
    dt = 0.0 if self._zoom_clock is None else now - self._zoom_clock
    self._zoom_clock = now
    lead = self.scene.lead_one_d
    lead_front = lead + EGO_FRONT + LEAD_LENGTH if lead is not None else None
    if not self.speed_zoom:
      self._zoom.value = self._zoom.x_max = self.config.x_max
      return self.config
    return bem.zoomed_config(self.config, self._zoom.update(self.scene.v_ego, dt, lead_front))

  def _views(self, rect, cfg: bem.BirdsEyeConfig) -> tuple[bem.ViewParams, Reference]:
    """The camera for this frame and the reference that line widths are sized against.

    The camera follows the zoom filter's unquantized value, so it glides; only the matrix changes with it."""
    value = self._zoom.value
    x_max = cfg.x_max if value is None else round(min(value, bem.far_x_max(self.config)), 2)
    now = self.clock()
    dt = 0.0 if self._camera_time is None else min(0.1, max(0.0, now - self._camera_time))
    self._camera_time = now
    target = max(-0.03, min(0.03, 0.18 * self._heading_at(self.scene, min(35.0, 0.4 * x_max)))) if self.scene.valid else 0.0
    # At a stop, the distant path changes with each prediction. Looking into
    # those bends while stationary rocks the car on screen.
    weight = min(1., max(0., ((self.scene.v_ego or 0.) - 3.) / 7.))
    target *= weight * weight * (3. - 2. * weight)
    self._camera_yaw += (target - self._camera_yaw) * -math.expm1(-dt / 1.0)
    yaw = round(self._camera_yaw, 3)
    key = (float(rect.x), float(rect.y), float(rect.width), float(rect.height), x_max, self.config, yaw)
    # In full screen leave room below the central speed readout for suspended signal heads.
    camera = self.config
    if not self.panel and camera == bem.DEFAULT_CONFIG:
      camera = bem.BirdsEyeConfig(pitch=25.0)
      if not self.speed_zoom:
        camera = bem.BirdsEyeConfig(x_min=-9.6, pitch=11.5, fov=19.3, low_camera=True)
    view = self._cached('view', (key, self.panel), lambda: bem.view_params(rect, bem.zoomed_config(camera, x_max), yaw=yaw))
    return view, self._reference(rect.height, x_max)

  def _reference(self, height: float, x_max: float) -> Reference:
    step = math.ceil(x_max / WIDTH_REFERENCE_STEP - 1e-9) * WIDTH_REFERENCE_STEP
    key = (float(height), step, self.config)

    def build():
      square = SimpleNamespace(x=0.0, y=0.0, width=float(height), height=float(height))
      return Reference(key, bem.view_params(square, bem.zoomed_config(self.config, step)))
    return self._cached('reference', key, build)

  def draw(self, rect: rl.Rectangle) -> None:
    from openpilot.starpilot.ui import clip
    self.stats.start_draw()
    view, reference = self._views(rect, self.view_config())
    self._background(rect)
    clip.begin_scissor_mode(rect.x, rect.y, rect.width, rect.height)
    _raw.rlDisableBackfaceCulling()
    try:
      scene = self.scene
      leads = self._lead_poses(scene, view)
      gp = _gpu_pass() if self.gpu_render else None
      self.stats.mark("setup")
      if gp is not None:
        self._draw_gpu(gp, scene, rect, view, reference, leads)
        self.stats.mark("gpu_pass")
        self._route_status(rect)
        return
      self._scenery_layer(view, 'ground')
      saved = _begin_ground(view)
      try:
        route = self._map(scene, view.x_max, tiles=True)
        self._update_street(scene)
        self.stats.mark("map")
        self._lead_hint = self._unconfirmed_at_junction(scene, leads)
        self._object_cars = self._object_car_poses(scene, view, leads)
        self.stats.mark("poses")
        if scene.valid:
          self._update_throttle(scene)
          road = self._road_draw(scene, reference)
          path = self._path_draw(scene, reference)
          _run(road.road)
          _run(path.under)
        if scene.valid:
          _run(road.lines)
        self.stats.mark("road")
        _run(route)
        if scene.valid:
          _run(path.strips)
          _emit(path.quads)
          _run(path.curve_edge)
          _run(self._marks(scene, reference, path))
        _run(self._lane_change_ghost(scene))
        bodies = leads if self._lead_hint is None else []
        _run(self._under_cars(bodies))
        _run(self._shadows([pose for _, pose in bodies]))
        self._ego_ground()
      finally:
        _end_ground(saved)
      self.stats.mark("path")
      # Freeze one building snapshot for all layers after the map pose has updated.
      self._tile_pass = object()
      self._buildings(view)
      if not self.panel:
        # Atmospheric depth under traffic, signs and text.
        sky, near = (57, 83, 119), (5, 12, 25)
        height = int(rect.height * 0.22)
        rl.draw_rectangle_gradient_v(int(rect.x), int(rect.y), int(rect.width), int(rect.height * 0.30),
                                     _color(sky, 135 * self.opacity), _color(sky, 0))
        rl.draw_rectangle_gradient_v(int(rect.x), int(rect.y + rect.height) - height, int(rect.width), height,
                                     _color(near, 0), _color(near, 65 * self.opacity))
      self.stats.mark("buildings")
      self._places(scene, rect, view)
      if scene.valid:
        self._traffic_controls(scene, rect, view)
        self._curve_label(scene, rect, view)
      self._exit_sign(scene, rect, view)
      self.stats.mark("signs")
      self._object_cars_cpu(view)
      self._leads(scene, rect, view, leads)
      self._object_markers(rect, view)
      self._ego(scene, view)
      self._route_status(rect)
      self._speed_limit_sign(scene, rect)
      self.stats.mark("cars")
    finally:
      self._tile_pass = None
      rl.rl_draw_render_batch_active()
      _raw.rlEnableBackfaceCulling()
      if self.parent_clip is not None:
        clip.begin_scissor_mode(self.parent_clip.x, self.parent_clip.y, self.parent_clip.width, self.parent_clip.height)
      else:
        clip.end_scissor_mode()
      self.stats.mark("flush")

  def _update_throttle(self, scene) -> None:
    if scene.path is not None:
      target = 1.0 if scene.allow_throttle else 0.0
      self._throttle_blend += (target - self._throttle_blend) * 0.2
      if abs(target - self._throttle_blend) < 0.01:  # settle, so the cached path stops being rebuilt
        self._throttle_blend = target

  # ---- the GPU pass ------------------------------------------------------------------------------

  def _draw_gpu(self, gp: beg.GpuPass, scene, rect, view, reference, leads) -> None:
    """Draw the model road, navigation guidance and cars, then the screen-space signs."""
    self._lead_hint = None
    self._gpu_route = self._map(scene, view.x_max)
    self._object_cars = self._object_car_poses(scene, view, leads)
    modelview, outer = _matrix_array(_raw.rlGetMatrixModelview()), _matrix_array(_raw.rlGetMatrixTransform())
    if _same_matrix(outer, modelview):
      outer = np.eye(4)
    camera = _matrix_array(gp.projection()) @ modelview @ outer @ bem.depth_matrix(view)
    speed = scene.v_ego if math.isfinite(scene.v_ego) else 0.0
    gp.begin(camera, view.position, self.clock(), (GPU_FOG_START * view.x_max, GPU_FOG_END * view.x_max),
             (EGO_FRONT - EGO_LENGTH / 2, 0.0), GPU_FLOW_BASE + GPU_FLOW_RATE * speed, 1.0 if scene.engaged else 0.0,
             EGO_FRONT - 0.5)
    cars = False
    try:
      gp.mode(beg.MODE_GROUND)
      gp.shape(0.0, 0.0, 0.0, GHOST_OUTLINE)
      gp.draw(self._gpu_ground(gp, scene, reference, leads))
      if gp.depth_bits() != 0:
        gp.depth(True, clear=True)
        self._gpu_cars(gp, scene, leads)
        cars = True
    finally:
      gp.end()
    if scene.valid:
      self._traffic_controls(scene, rect, view)
      self._curve_label(scene, rect, view)
    self._exit_sign(scene, rect, view)
    self._road_name(rect)
    self._object_markers(rect, view)
    if cars:
      self._gpu_lead_label(scene, rect, view, leads)
      self._blinkers(scene, view)
    else:  # no depth buffer on this target: the classic painter's-order bodies
      self._leads(scene, rect, view, leads)
      self._ego(scene, view)
    self._speed_limit_sign(scene, rect)

  def _gpu_road(self, scene, reference: Reference) -> np.ndarray:
    """The road fill, edges and lane lines as one strip piece, on the same cache key as _road_draw."""
    reach = round(max(scene.draw_distance, ROAD_MIN_REACH) * 2) / 2
    self._map_lane_count = self._map_lanes()
    self._lane_line_count = max(self._map_lane_count, self._vision_lanes(scene))
    style = self.road_style
    arrays = (scene.grid, *scene.lanes, *scene.edges, scene.lane_probs, scene.lane_stds, scene.edge_stds,
              *scene.lane_ystds, *scene.edge_ystds)
    key = (reference.key, self.opacity, style.get('laneLines'), tuple(map(id, arrays)), reach,
           scene.lat_active, scene.lane_centering_direction, self._lane_line_count)
    return self._cached('gpu_road', key, lambda: self._build_gpu_road(scene, reference, reach), keep=arrays)

  def _build_gpu_road(self, scene, reference: Reference, reach: float) -> np.ndarray:
    """_build_road's ribbons, each line one strip whose soft end fades per vertex."""
    grid = scene.grid
    start, top = self.config.x_min, reference.view.x_max if ROAD_SOFT_ENDS else -math.inf
    parts: list = []
    pair = self._road_pair(scene)
    if pair:
      (a, a_std), (b, b_std) = pair
      end = min(reach, bem.std_end(grid, a_std), bem.std_end(grid, b_std))
      rows = bem.line_rows(grid, np.where(np.isfinite(b), a, np.nan), end, start, TAIL_STEP, top)
      if rows is not None:
        xs, ya, ok, end, fade = rows
        ok_b = np.isfinite(b)
        yb = np.interp(xs, grid[ok_b], b[ok_b]) if np.count_nonzero(ok_b) >= 2 else np.full(xs.shape, np.nan)
        parts += _gpu_ribbon(np.stack((xs, ya), axis=1), np.stack((xs, yb), axis=1), ok & np.isfinite(yb), ROAD,
                             bem.taper(xs, end, fade) * 255 * self.opacity)  # opaque: no map road shows through it
    styles = self._line_styles(scene)
    rows = [bem.line_rows(grid, line[0], min(reach, bem.std_end(grid, line[5])), start, TAIL_STEP, top) for line in styles]
    batches: dict = {}
    for i, r in enumerate(rows):
      if r is not None:
        batches.setdefault((r[0].size, float(r[0][0]), r[3], r[4]), []).append(i)
    lines: dict = {}
    for members in batches.values():
      xs, _, _, end, fade = rows[members[0]]
      lateral = np.stack([rows[i][1] for i in members])
      ok = np.stack([rows[i][2] for i in members])
      centre = np.stack((np.broadcast_to(xs, lateral.shape), lateral), axis=-1)
      width_m, min_px = np.array([(styles[i][1], styles[i][2]) for i in members]).T
      half = np.maximum(width_m[:, None], min_px[:, None] * bem.meters_per_pixel(xs, reference.view)[None, :]) / 2
      left, right = bem.ribbon_sides(centre, half, ok)
      taper = bem.taper(xs, end, fade)
      for k, i in enumerate(members):
        lines[i] = _gpu_ribbon(left[k], right[k], ok[k], styles[i][3], taper * styles[i][4])
    for i in range(len(styles)):  # edges, then lane lines, as _build_road draws them
      parts += lines.get(i, [])
    return beg.join(parts)

  def _gpu_path(self, scene, reference: Reference):
    """(halo, path, curve-edge vertices, end pose) on the same cache key as _path_draw."""
    from openpilot.starpilot.ui.road_colors import path_mode
    if scene.path is None:
      return None
    end = round(self._path_end(scene, scene.draw_distance) * 4) / 4
    style = self.road_style
    mode = path_mode(style)
    build = lambda: self._build_gpu_path(scene, reference, end)  # noqa: E731
    if scene.engaged and mode == 'rainbow':
      return build()
    arrays = (scene.grid, scene.path, self._accel(scene), scene.path_curvature)
    key = (reference.key, self.opacity, tuple(map(id, arrays)), end, self._throttle_blend, scene.engaged, scene.experimental,
           mode, style.get('path'))
    return self._cached('gpu_path', key, build, keep=arrays)

  def _build_gpu_path(self, scene, reference: Reference, end: float):
    """_build_path's ribbon with its colour per row and its soft end per vertex, plus its halo."""
    grid, ys_all = scene.grid, scene.path
    x0 = EGO_FRONT - 0.5
    runs = bem.valid_runs(np.isfinite(ys_all) & (grid >= x0) & (grid <= end))
    if not runs or runs[0][1] - runs[0][0] < 1:
      return None
    lo, hi = runs[0]
    gx, gy = grid[lo:hi], ys_all[lo:hi]
    if hi < grid.size and math.isfinite(ys_all[hi]) and end > gx[-1] + 0.05:
      gx = np.append(gx, end)
      gy = np.append(gy, np.interp(end, grid[hi - 1:hi + 1], ys_all[hi - 1:hi + 1]))
    if gx.size < 2:
      return None
    fade = bem.end_fade_length(gx[0], gx[-1]) if SOFT_ENDS else 0.0
    body = gx[gx < gx[-1] - fade - 1e-6]
    xs = np.concatenate((body, np.arange(gx[-1] - fade, gx[-1] - 1e-6, TAIL_STEP), [gx[-1]]))
    ys = np.interp(xs, gx, gy)
    ok = np.ones(xs.size, dtype=bool)
    left, right = bem.ribbon_sides(np.stack((xs, ys), axis=1), self._half_width(PATH_WIDTH, PATH_MIN_PX, xs, reference), ok)
    taper = bem.taper(xs, xs[-1], fade)
    if self._per_vertex_path(scene):
      accel = self._accel(scene)
      accel_rows = np.interp(xs, grid, np.nan_to_num(accel)) if accel is not None else np.empty(0)
      rows = self._path_rows(scene, (xs - xs[0]) / max(1e-3, xs[-1] - xs[0]), accel_rows)
      rgb, alpha = rows[:, :3], rows[:, 3] * taper
    else:
      rgb, alpha = self._path_rgb_alpha(scene)
      alpha = taper * alpha
    alpha = alpha * GPU_PATH_ALPHA
    halo = beg.join(_gpu_ribbon(left, right, ok, rgb, alpha * PATH_GLOW_ALPHA, beg.GLOW, PATH_GLOW_SPREAD))
    path = beg.join(_gpu_ribbon(left, right, ok, rgb, alpha, beg.PATH))
    edge = beg.join(_op_vertices(self._curve_edge(scene, xs, left, right, np.broadcast_to(alpha / 255, xs.shape))))
    heading = math.atan2(ys[-1] - ys[-2], xs[-1] - xs[-2])
    return halo, path, edge, (float(xs[-1]), float(ys[-1]), heading)

  def _road_name(self, rect) -> None:
    """The name of the road the car is on (mapd), in a dark pill at the bottom centre, while the map is shown."""
    underlay = self.map_underlay
    reader = getattr(underlay, 'road_name', None) if underlay is not None else None
    try:
      name = str(reader()) if reader is not None else ''
    except Exception:
      name = ''
    if not name:
      return
    size = self._font_size(rect) * 0.7
    w, h = self.text.measure(name, size)
    pad_x, pad_y = size * 0.7, size * 0.3
    box = rl.Rectangle(rect.x + (rect.width - w) / 2 - pad_x, rect.y + rect.height - h - 2 * pad_y - 10, w + 2 * pad_x, h + 2 * pad_y)
    a = self.opacity
    rl.draw_rectangle_rounded(box, 1.0, 12, rl.Color(12, 14, 20, int(ROAD_NAME_ALPHA * a)))
    rl.draw_rectangle_rounded_lines_ex(box, 1.0, 12, 1.5, rl.Color(90, 100, 124, int(ROAD_NAME_ALPHA * a)))
    self.text.draw(name, size, round(box.x + pad_x), round(box.y + pad_y), rl.Color(236, 240, 248, int(255 * a)))

  def _gpu_part(self, name: str, ops, convert) -> np.ndarray | None:
    """convert(ops) joined into one strip piece, kept for as long as the renderer's cache hands back the same list."""
    if not ops:
      return None
    held = self._gpu_parts.get(name)
    if held is not None and held[0] is ops:
      return held[1]
    vertices = beg.join(convert(ops))
    self._gpu_parts[name] = (ops, vertices)
    return vertices

  def _gpu_ground(self, gp: beg.GpuPass, scene, reference, leads):
    """Everything on the road as one strip in the stream buffer, in painter's order: the route, the road, its
    lines, the path's halo and the path, the marks on it, the lane-change ghost, shadows, tyres."""
    parts = [self._gpu_road(scene, reference)] if scene.valid else []
    parts.append(self._gpu_part('route', self._gpu_route, _op_vertices))
    if scene.valid:
      self._update_throttle(scene)
      path = self._gpu_path(scene, reference)
      if path is not None:
        parts += path[:3]
      parts.append(beg.join(_op_vertices(self._marks(scene, reference, SimpleNamespace(end=path[3] if path else None)))))
    parts.append(self._gpu_part('ghost', self._lane_change_ghost(scene), _op_vertices))
    a = self.opacity
    ego = (EGO_FRONT - EGO_LENGTH / 2, 0.0, 0.0)
    if scene.engaged:  # the car floats on a glow of the path's colour
      grow, blur, radius, alpha = UNDERGLOW
      rgb = self._path_rgb_alpha(scene)[0]
      parts.append(beg.shape_quad(*ego, (EGO_LENGTH / 2 + grow, EGO_WIDTH / 2 + grow, radius + grow), _rgba(rgb, alpha * a),
                                  beg.SOFT, blur, reach=2 * blur))
    braking = [pose for lead, pose in leads if lead.braking] + ([ego] if scene.braking else [])
    for x, y, heading in braking:  # tail lights on the road behind a braking car
      length, width, blur, alpha = BRAKE_GLOW
      back = LEAD_LENGTH / 2 + length * 0.7
      parts.append(beg.shape_quad(x - back * math.cos(heading), y - back * math.sin(heading), heading, (length, width, width),
                                  _rgba(EGO_BRAKE, alpha * a), beg.SOFT, blur, reach=2 * blur))
    shadow = (LEAD_LENGTH / 2 + SHADOW_GROW, LEAD_WIDTH / 2 + SHADOW_GROW, SHADOW_RADIUS)
    for x, y, heading in [pose for _, pose in leads] + [ego]:
      parts.append(beg.shape_quad(x, y, heading, shadow, (0, 0, 0, int(GPU_SHADOW_ALPHA * a)), beg.SOFT, SHADOW_SOFT,
                                  reach=2 * SHADOW_SOFT))
    for alpha, (x, y, heading) in self._object_cars:
      parts.append(beg.shape_quad(x, y, heading, shadow, (0, 0, 0, int(GPU_SHADOW_ALPHA * a * alpha * OBJECT_CAR_ALPHA)), beg.SOFT,
                                  SHADOW_SOFT, reach=2 * SHADOW_SOFT))
    parts.append(self._gpu_part('tyres', self._front_tyres(scene.steering_deg), _op_vertices))
    return gp.stream_upload(beg.join(parts))

  def _gpu_map_tiles(self, gp: beg.GpuPass, tiles) -> None:
    """Each placed map tile's mesh in one call; at most one new tile is uploaded a frame, and tiles the underlay
    dropped are released."""
    underlay = self.map_underlay
    alive = {id(anchor) for anchor in getattr(underlay, 'geometry', {}).values()} if underlay is not None else set()
    for key in [k for k in self._map_gpu if k not in alive]:
      gp.release(self._map_gpu.pop(key)[1])
    uploads = 1
    for anchor, model, alpha in tiles:
      held = self._map_gpu.get(id(anchor))
      if held is None or held[0] is not anchor:
        drawn = anchor.drawn
        if uploads <= 0 or not isinstance(drawn, MapMesh) or not len(drawn.vertices):
          continue
        held = self._map_gpu[id(anchor)] = (anchor, gp.upload(drawn.vertices))
        uploads -= 1
      gp.mode(beg.MODE_GROUND, (1.0, 1.0, 1.0, alpha))
      gp.draw(held[1], model)

  def _gpu_buildings(self, gp: beg.GpuPass) -> None:
    got = self._building_tiles()
    if got is None:
      return
    from openpilot.starpilot.ui.birds_eye_map import pose_matrix
    gpu, drawn = got
    lateral, turn = self._map_shift
    gp.mode(beg.MODE_BUILDING, (1.0, 1.0, 1.0, self.opacity * self._map_vis))
    for buffers, pose in drawn:
      gp.draw_with(lambda b=buffers: gpu.bind(b), buffers[3], pose_matrix(*pose, lateral=lateral, turn=turn))

  def _gpu_car_mesh(self, gp: beg.GpuPass, name: str, length: float, width: float):
    mesh = self._car_gpu.get(name)
    if mesh is None:
      mesh = self._car_gpu[name] = gp.upload(beg.car_vertices(_car_mesh(length, width, fine=name == 'ego')), beg.GL_TRIANGLES)
    return mesh

  def _gpu_cars(self, gp: beg.GpuPass, scene, leads) -> None:
    """The lead bodies and the ego as lit meshes, depth tested against each other and the buildings."""
    if self._object_cars:
      mesh = self._gpu_car_mesh(gp, 'lead', LEAD_LENGTH, LEAD_WIDTH)
      gp.car_colours(OBJECT_CAR, LEAD_GLASS, LEAD_LIGHT, 0.0)
      for alpha, pose in self._object_cars:
        gp.mode(beg.MODE_CAR, (1.0, 1.0, 1.0, OBJECT_CAR_ALPHA * alpha * self.opacity))
        gp.draw(mesh, beg.placement(*pose))
    if leads:
      lead_mesh = self._gpu_car_mesh(gp, 'lead', LEAD_LENGTH, LEAD_WIDTH)
    for lead, pose in leads:
      rgb = bem.lead_color(lead.d_rel, lead.v_rel if math.isfinite(lead.v_rel) else 0.0)
      lit = lead.braking or (scene.hard_brake and lead is leads[-1][0])
      gp.car_colours(rgb, LEAD_GLASS, EGO_BRAKE if lit else LEAD_LIGHT, 1.0 if lit else 0.0)
      gp.mode(beg.MODE_CAR, (1.0, 1.0, 1.0, self.opacity))
      gp.draw(lead_mesh, beg.placement(*pose))
    gp.car_colours(EGO_BODY, EGO_GLASS, EGO_BRAKE if scene.braking else EGO_LIGHT, 1.0 if scene.braking else 0.0)
    gp.mode(beg.MODE_CAR, (1.0, 1.0, 1.0, self.opacity))
    gp.draw(self._gpu_car_mesh(gp, 'ego', EGO_LENGTH, EGO_WIDTH), beg.placement(EGO_FRONT - EGO_LENGTH / 2, 0.0, 0.0))

  def _gpu_lead_label(self, scene, rect, view, leads) -> None:
    """The closest lead's distance, beside its body's outline on screen."""
    if not leads:
      self._labels = []
      return
    lead, (x, y, heading) = leads[-1]
    rgb = bem.lead_color(lead.d_rel, lead.v_rel if math.isfinite(lead.v_rel) else 0.0)
    plan = car_plan(x, y, heading, LEAD_LENGTH, LEAD_WIDTH)
    corners = np.concatenate((np.column_stack((plan, np.zeros(len(plan)))), np.column_stack((plan, np.full(len(plan), ROOF_HEIGHT)))))
    screen = bem.car_to_widget(corners, None, view=view)
    previous, self._labels = self._labels, []
    self._lead_label(lead, rgb, screen, rect, self._font_size(rect), previous, scene.hard_brake)

  def _roundness(self, rect) -> float:
    return min(1.0, 2 * PANEL_RADIUS / max(1.0, min(rect.width, rect.height)))

  def _background(self, rect) -> None:
    if self.panel:
      rl.draw_rectangle_rounded(rect, self._roundness(rect), 12, rl.Color(*PANEL_FILL[:3], int(PANEL_FILL[3] * self.opacity)))
    else:
      rl.draw_rectangle_gradient_v(int(rect.x), int(rect.y), int(rect.width), int(rect.height),
                                   rl.Color(*HORIZON, 255), rl.Color(*BACKGROUND, 255))

  def _outlined(self, text: str, size: float, x: float, y: float, rgb) -> None:
    """Text in a black outline that grows with it, as the camera's lead info is drawn, so it holds over the road."""
    a = 255 * self.opacity
    o = max(1, round(size / 30))
    for dx, dy in ((-o, -o), (0, -o), (o, -o), (-o, 0), (o, 0), (-o, o), (0, o), (o, o)):
      self.text.draw(text, size, x + dx, y + dy, _color((0, 0, 0), a))
    self.text.draw(text, size, x, y, _color(rgb, a))

  @staticmethod
  def _rows(rgb, alpha, n: int) -> np.ndarray:
    """(n, 4) per-row RGBA of one colour (rgb (3,) or (n, 3)) at one alpha."""
    rows = np.empty((n, 4))
    rows[:, :3] = rgb
    rows[:, 3] = alpha
    return rows

  @staticmethod
  def _sample(gradient: Gradient, t: np.ndarray, alpha_scale: float = 1.0) -> np.ndarray:
    """CPU sample of a shader Gradient (colors[0] nearest the car) at fractions t of the path's length."""
    stops = np.asarray(gradient.stops, dtype=np.float64)
    cols = np.array([(c.r, c.g, c.b, c.a) for c in gradient.colors], dtype=np.float64)
    out = np.stack([np.interp(t, stops, cols[:, i]) for i in range(4)], axis=1)
    out[:, 3] *= alpha_scale
    return out

  @staticmethod
  def _half_width(width_m, min_px, xs: np.ndarray, reference: Reference) -> np.ndarray:
    """Half the drawn width (m) of a ribbon at each row: its real width, or min_px pixels of the reference camera
    where that is wider (far away, where a painted line would otherwise shrink below a pixel and shimmer)."""
    return np.maximum(width_m, min_px * bem.meters_per_pixel(xs, reference.view)) / 2

  # ---- road and lines ---------------------------------------------------------------------------

  def _ease(self, name: str, target: float) -> float:
    now = self.clock()
    value, then = self._eased.get(name, (target, now))
    dt = now - then
    value = target if dt > 1.0 else value + (target - value) * -math.expm1(-max(0.0, dt) / FADE_TAU)
    self._eased[name] = (value, now)
    return value

  def _road_fade(self, scene, reach: float) -> tuple[float, float]:
    far = max((lead.d_rel for lead in scene.leads), default=None)
    end = reach if far is None else min(reach, far + EGO_FRONT + LEAD_ROAD_PAST)
    share = FADE_SHARE if far is None else LEAD_ROAD_FADE_SHARE
    return float(round(self._ease('road_end', end))), round(self._ease('road_share', share), 2)

  def _with_map(self, scene):
    shown = self._map_vis > 0.0 and len(scene.lanes) == 4 and len(scene.edges) == 2 and len(scene.lane_probs) >= 4 \
      and min(scene.lane_probs[1], scene.lane_probs[2]) >= 0.5
    if not shown:
      self._eased['map_fuse'] = (0.0, self.clock())
      self._fuse_good = None
      return scene
    arrays = (scene.grid, *scene.lanes, *scene.edges)
    # Map odometry advances between model frames. Use the same pose as the tiles.
    pose_key = tuple((id(anchor), tuple(pose)) for anchor, pose in self._map_placed)
    key = tuple(map(id, arrays)), self._map_shift, pose_key
    if self._fused[0] != key:
      self._fused = key, self._fuse_geometry(scene), arrays
    geometry = self._fused[1]
    now = self.clock()
    if geometry is not None:
      self._fuse_good = geometry, now
    elif self._fuse_good is not None and now - self._fuse_good[1] < FUSE_HOLD_S:
      geometry = self._fuse_good[0]
    if geometry is None:
      self._eased['map_fuse'] = (0.0, now)
      return scene
    at, centre, along = geometry
    amount = round(self._ease('map_fuse', 1.0) * self._map_vis, 1)
    self._fuse_amount = amount
    if amount <= 0.0:
      return scene
    if self._blended[0] != (key, amount):
      lines = bef.blend_lines(scene.grid, [*scene.lanes, *scene.edges], centre, along, at, amount)
      lanes, edges = lines[:4], lines[4:]
      self._blended = (key, amount), replace(scene, lanes=lanes, edges=edges, lane_ystds=[None] * 4, edge_ystds=[None] * 2), arrays
    return replace(self._blended[1], leads=scene.leads, draw_distance=scene.draw_distance, lat_active=scene.lat_active,
                   lane_centering_direction=scene.lane_centering_direction)

  def _fuse_geometry(self, scene):
    left, right = scene.lanes[1], scene.lanes[2]
    stds = self._ystds(scene.lane_ystds, 4)[1:3]
    at = bef.handoff(scene.grid, left, right, stds)
    road = bef.map_centre(self._road_segments(float(scene.grid[-1])), float(scene.grid[-1])) if at is not None else None
    if road is None:
      return None
    centre = (left + right) / 2
    along = bef.extension(scene.grid, centre, road, at)
    return None if along is None else (at, centre, along)

  def _road_segments(self, reach: float) -> np.ndarray:
    from openpilot.starpilot.ui.birds_eye_map import to_car
    parts = [np.empty((0, 2, 2))]
    for anchor, pose in self._map_placed:
      if len(near := self._reach_segments(anchor, pose, reach)):
        segments = to_car(near.reshape(-1, 2), *pose, *self._map_shift).reshape(-1, 2, 2)
        x, y = segments[..., 0], segments[..., 1]
        parts.append(segments[(x.max(axis=1) > -20.0) & (x.min(axis=1) < reach) & (np.abs(y).min(axis=1) < reach)])
    return np.concatenate(parts)

  def _reach_segments(self, anchor, pose, reach: float) -> np.ndarray:
    """A tile's segments that can lie within reach of the car, re-selected only after it moves MAP_NEAR_STEP."""
    held = self._map_reach.get(id(anchor))
    if (held is None or held[0] is not anchor or held[3] < reach or
        abs(held[1] - pose[0]) + abs(held[2] - pose[1]) > MAP_NEAR_STEP):
      span = max(reach, 20.0) + 2 * MAP_NEAR_STEP + MAP_MATCH_Y
      held = (anchor, pose[0], pose[1], span - MAP_NEAR_STEP - MAP_MATCH_Y, self._boxed_segments(anchor, pose, span))
      self._map_reach = {k: v for k, v in self._map_reach.items() if any(v[0] is a for a, _ in self._map_placed)}
      self._map_reach[id(anchor)] = held
    return held[4]

  def _road_handoff(self, reach, share):
    """End the straight camera overlay at a confirmed T. Keep the mapped junction underneath."""
    if (self.gpu_render or not self._map_locked or self._map_vis < .9 or self._divider is not None or
        len(self._map_segments) < 2):
      return reach, share
    shift, turn = self._map_shift
    c, s = math.cos(turn), math.sin(turn)
    roads = self._map_segments @ np.array([[c, s], [-s, c]]) + [0., shift]
    end = self._street_end(roads.tolist(), limit=140.)
    if end is None:
      return reach, share
    # The minimum model draw distance can carry the fill and markings
    # through the far curb. Fade them into the tile before the junction.
    stop = math.floor((end - 2.5) * 4.) / 4.
    if stop >= reach:
      return reach, share
    return stop, min(share, 4. / stop)

  @staticmethod
  def _followed(scene):
    """The scene with its lines cut where they leave the turning path: only what the road is built from."""
    if not scene.path_turn and scene.path_slope < TURN_SLOPE:
      return scene
    cut = follow_path(scene.grid, scene.path, [*scene.lanes, *scene.edges], scene.path_xy, scene.path_turn)
    return scene if cut is None else replace(scene, lanes=cut[:len(scene.lanes)], edges=cut[len(scene.lanes):])

  def _road_draw(self, scene, reference: Reference) -> RoadDraw:
    """Road, edges and lane lines; rebuilt only when the geometry, the draw distance, the width reference or a
    setting changes. The camera is not part of the key: the ops are in meters."""
    reach = round(max(scene.draw_distance, ROAD_MIN_REACH) * 2) / 2  # 0.5 m steps steady the cache key
    share = 0.0
    if ROAD_SOFT_ENDS:
      reach, share = self._road_fade(scene, reach)
    self._map_lane_count = self._map_lanes()
    self._lane_line_count = max(self._map_lane_count, self._vision_lanes(scene))
    self._outer_fill = self._outer_lane_fill(scene)
    widths = self._traffic_width(scene)
    can_fuse = (self._map_vis > 0. and len(scene.lanes) == 4 and len(scene.edges) == 2 and
                len(scene.lane_probs) >= 4 and min(scene.lane_probs[1:3]) >= .5)
    if not can_fuse:
      self._eased.pop('map_fuse', None)
    style = self.road_style
    arrays, (reach, share, left, right, *eased) = self._settled(
      'road', (scene.grid, scene.path, *scene.lanes, *scene.edges, scene.lane_probs, scene.lane_stds, scene.edge_stds,
               *scene.lane_ystds, *scene.edge_ystds), (reach, share, *widths, self._road_shoulder, self._fill_width, self._fill_amount))
    self._traffic_widths = left, right
    key = (reference.key, self.opacity, style.get('laneLines'), tuple(map(id, arrays)), reach,
           scene.lat_active, scene.lane_centering_direction, self._lane_line_count, self._street_span is not None,
           self._map_vis > 0.0, self._street_base(scene), self._outer_fill, self._traffic_widths, *eased, share,
           can_fuse, self._map_locked, self._map_vis >= .9, self._divider is not None,
           self._settled_arrays['road'][2] if self._map_placed else None)
    source = scene
    def build():
      # Project map segments only when the road is actually rebuilt. Camera
      # motion, tile placement, traffic and path updates still run every frame.
      self._fuse_amount = 0.
      scene = self._with_map(source)
      self._road_fusion = self._fuse_amount
      end, fade = self._road_handoff(reach, share)
      self._road_shown = ((scene.grid, *scene.lanes, *scene.edges, scene.lane_probs, scene.lane_stds, scene.edge_stds),
                          len(scene.lanes), len(scene.edges), len(scene.lane_ystds), self.clock())
      return self._build_road(self._followed(scene), reference, end, fade)
    road = self._cached('road', key, build, keep=arrays)
    self._fuse_amount = self._road_fusion
    return road

  def _measured_street(self, scene):
    """Keep the observed parking width on a stable, straight two-way street."""
    if (self.gpu_render or not self._map_locked or self._map_vis < .9 or self._divider is not None
        or not scene.valid or (scene.v_ego or 0.) >= 15. or scene.draw_distance < 18. or
        len(scene.edges) != 2 or len(scene.edge_stds) != 2 or not all(0. <= v < 1.25 for v in scene.edge_stds)):
      return None
    left, right = (np.interp([2., 10., 18.], scene.grid, a) for a in scene.edges)
    span = right - left
    if not (np.all(left < -1.) and np.all(right > 1.) and np.all((7.5 < span) & (span < 12.)) and np.ptp(span) < 1.6):
      return None
    mid = .5 * (left + right)
    heading = math.atan2(mid[2] - mid[0], 16.)
    if abs(heading) > .18 or not self._supports_exit(mid[1], heading):
      return None
    return float(np.mean(span))

  def _shoulder(self):
    """Ease a short narrowing of the pavement. The measured edge lines stay visible."""
    span = self._street_span
    now = self.clock()
    if span is None:
      self._shoulder_sample = None
      return bef.SHOULDER
    stamp, width = self._shoulder_sample or (now, span)
    if 0. < now - stamp <= .25:
      width = max(span, width - .2 * (now - stamp))
    else:
      width = span
    self._shoulder_sample = now, width
    return bef.SHOULDER + min(.6, .5 * (width - span))

  def _update_fill(self, scene):
    """Ease only the extra surface over the map. Markings keep their own confidence."""
    self._fill_amount = self._fill_width = 0.
    if (self.gpu_render or not self._map_locked or self._map_vis < .9 or not scene.valid or
        len(scene.edges) != 2 or len(scene.edge_stds) != 2 or (scene.v_ego or 0.) > 18.):
      self._fill_state = None
      return
    now = self.clock()
    a, b = (float(np.interp(9., scene.grid, e)) for e in scene.edges)
    span = b - a
    if not (a < -.5 and b > .5 and 4. < span < 15.):
      self._fill_state = None
      return
    good = self._street_span is not None or max(scene.edge_stds) < .6
    if self._fill_state is None and not good:
      return
    stamp, last, width, amount = self._fill_state or (now, now, span, 0.)
    dt = now - stamp
    if dt < 0. or dt > .30:
      self._fill_state = None
      return
    if good:
      last = now
      width += max(-1.35 * dt, min(1.35 * dt, (span - width) * -math.expm1(-dt / .48)))
    delta = dt / .52
    amount = min(1., amount + delta) if now - last <= .33 else max(0., amount - delta)
    self._fill_state = (now, last, width, amount) if good or amount > 0. else None
    self._fill_amount = amount
    self._fill_width = width

  def _outer_lane_fill(self, scene):
    """Smooth only pavement width when a neighbouring lane marking fades at speed."""
    # Map tiles can stay visible while one road edge is too uncertain to
    # draw. Keep lane support through that fallback and through map fades.
    if ((self._map_vis > 0. and len(scene.edges) != 2) or (scene.v_ego or 0.) < 22. or len(scene.lanes) != 4 or
        len(scene.lane_probs) < 4 or min(scene.lane_probs[1:3]) < .5):
      self._eased.pop('outer_left', None)
      self._eased.pop('outer_right', None)
      return None

    def share(name, inner, outer, sign):
      prob = scene.lane_probs[outer]
      weight = (prob - FILL_FAINT_PROB) / (LANE_HEADING_PROB - FILL_FAINT_PROB)
      # A nearby pacing car can obscure the outer paint. Keep the
      # pavement to that line while the model still has room for a lane.
      if weight < 1. and len(scene.edges) == 2:
        for car in self.objects.shown:
          if (car.cls != VEHICLE or car.side or car.crossing or car.score < .8 or car.unseen > .25
              or car.vx < 8. or not 5. < car.x < 40. or not 2. < sign * car.y < 7.):
            continue
          line = float(np.interp(car.x, scene.grid, scene.lanes[inner]))
          edge = float(np.interp(car.x, scene.grid, scene.edges[0 if sign < 0 else 1]))
          if .8 < sign * (car.y - line) < 3.2 and sign * (edge - line) > 3.:
            weight = 1.
            break
      return round(self._ease(name, min(1., max(0., weight))), 2)

    return share('outer_left', 1, 0, -1.), share('outer_right', 2, 3, 1.)

  def _traffic_width(self, scene) -> tuple[float, float]:
    """Extend asphalt past an outer stripe only with sustained traffic and a parallel road edge."""
    if (not self._map_locked or self._map_vis < .9 or (scene.v_ego or 0.) < 22. or
        len(scene.lanes) != 4 or len(scene.edges) != 2 or len(scene.lane_probs) < 4 or
        min(scene.lane_probs[1:3]) < .65):
      self._traffic_sides = {}
      return 0., 0.
    now = self.clock()
    sides = getattr(self, '_traffic_sides', {})
    self._traffic_sides = sides
    result = []
    for sign, inner, outer, edge in ((-1, 1, 0, 0), (1, 2, 3, 1)):
      t, start, seen, painted, width = sides.get(sign, (now, now, -math.inf, -math.inf, 0.))
      dt = now - t
      if not 0. <= dt <= .3:
        dt, start, seen, painted, width = 0., now, -math.inf, -math.inf, 0.
      stripe = scene.lanes[outer]
      gap = sign * np.interp((10., 25., 45.), scene.grid, scene.edges[edge] - stripe)
      lane = sign * float(np.interp(18., scene.grid, stripe - scene.lanes[inner]))
      parallel = (2.75 < lane < 4.25 and 2.8 < min(gap)
                    and max(gap) < 8.8 and np.ptp(gap) < 1.5)
      # A passing car can hide the stripe. Bridge short gaps only while
      # the edge remains parallel and moving traffic still supports it.
      if not parallel:
        painted = -math.inf
      elif scene.lane_probs[outer] > .35:
        painted = now
      if now - painted < 4.:
        for o in self.objects.shown:
          if (o.cls != VEHICLE or o.side or o.crossing or o.unseen > .21 or o.score < .75 or
              o.vx < 8. or not 8. < o.x < 55.):
            continue
          offset = sign * (o.y - float(np.interp(o.x, scene.grid, stripe)))
          if .85 < offset < min(gap) - .35:
            if now - seen > .35:
              start = now
            seen = now
            break
      target = 0.
      # Keep established pavement through a short break in traffic, but
      # never grow from stale observations or carry it past a narrowing.
      if parallel and now - painted < 4. and now - seen < 4. and width > 2.5:
        target = min(width, float(min(gap)))
      if now - seen < 1.2 and seen - start >= .24:
        target = width
        if 2.75 < lane < 4.25 and min(gap) > 2.5 and max(gap) < 9.:
          measured = min(2 * lane, float(np.mean(gap)))
          if abs(measured - width) > .35:
            target = measured
      width += max(-2. * dt, min(5. * dt, (target - width) * -math.expm1(-dt / .28)))
      sides[sign] = now, start, seen, painted, width
      result.append(round(width, 1))
    return tuple(result)

  def _road_pair(self, scene) -> list:
    """Fill the span between the outermost confident lane markings, or the road edges while the map is shown."""
    if self._fill_state is not None and self._fill_width > 0. and len(scene.edges) == 2:
      left, right = scene.edges
      mid = (left + right) * .5
      # Absorb short width changes from an occluded curb. Leave openings
      # and the lane lines themselves alone.
      half = .5 * np.clip(right - left, self._fill_width - .35, self._fill_width + .35) + self._road_shoulder
      stds = self._ystds(scene.edge_ystds, 2)
      return [(mid - half, stds[0]), (mid + half, stds[1])]
    if (self._map_vis > 0.0 and len(scene.edges) == 2 and len(scene.edge_stds) >= 2
        and (max(scene.edge_stds[:2]) < 0.6 or self._street_span is not None)):
      stds = self._ystds(scene.edge_ystds, 2)
      shoulder = self._road_shoulder if self._street_span is not None else bef.SHOULDER
      return [(scene.edges[0] - shoulder, stds[0]), (scene.edges[1] + shoulder, stds[1])]
    visible = [i for i, prob in enumerate(scene.lane_probs[:len(scene.lanes)]) if prob >= LANE_HEADING_PROB]
    if len(visible) < 2:
      return []
    stds = self._ystds(scene.lane_ystds, len(scene.lanes))
    left, right = scene.lanes[visible[0]], scene.lanes[visible[-1]]
    if self._outer_fill is not None and len(scene.lanes) == 4:
      # Use the current measured geometry, never an old curve. Keep the
      # original fill when the outer marking is not one lane away.
      def blend(original, inner, outer, sign, weight):
        gap = sign * (outer - inner)
        return np.where((gap > EDGE_LANE_GAP[0]) & (gap < EDGE_LANE_GAP[1]), inner + weight * (outer - inner), original)
      left = blend(left, scene.lanes[1], scene.lanes[0], -1., self._outer_fill[0])
      right = blend(right, scene.lanes[2], scene.lanes[3], 1., self._outer_fill[1])
    if self._map_vis <= 0.0 and len(scene.edges) == 2 and len(scene.edge_stds) >= 2:  # a lane the model sees the road edge beside is road too
      near = self._edge_lane(left - scene.edges[0], scene.edge_stds[0])
      far = self._edge_lane(scene.edges[1] - right, scene.edge_stds[1])
      if near.any():
        left = np.where(near, scene.edges[0], left)
      if far.any():
        right = np.where(far, scene.edges[1], right)
    if self._outer_fill is None and self._map_vis <= 0. and len(scene.lanes) == 4 and len(scene.lane_probs) >= 4 and min(scene.lane_probs[1:3]) >= .5:
      left = self._shoulder_lane(left, scene.lanes[0], scene.lane_probs[0], -1.)
      right = self._shoulder_lane(right, scene.lanes[3], scene.lane_probs[3], 1.)
    extra_l, extra_r = getattr(self, '_traffic_widths', (0., 0.))
    if (extra_l or extra_r) and len(scene.lanes) == 4 and len(scene.edges) == 2:
      # Follow the current bend. Do not extrapolate the width into distant exits.
      taper = np.clip((105. - scene.grid) / 45., 0., 1.)
      if extra_l:
        left = np.minimum(left, np.maximum(scene.edges[0], scene.lanes[0] - extra_l * taper))
      if extra_r:
        right = np.maximum(right, np.minimum(scene.edges[1], scene.lanes[3] + extra_r * taper))
    return [(left, stds[visible[0]]), (right, stds[visible[-1]])]

  @staticmethod
  def _shoulder_lane(inner: np.ndarray, outer: np.ndarray, prob: float, sign: float) -> np.ndarray:
    """A faint outer lane line (probability FILL_FAINT_PROB up to LANE_HEADING_PROB) carries the fill out a share of
    the way to it, so the road does not blink as that line's probability wanders."""
    if not FILL_FAINT_PROB < prob < LANE_HEADING_PROB:
      return inner
    gap = (outer - inner) * sign
    share = min(1., (prob - FILL_FAINT_PROB) / (LANE_HEADING_PROB - FILL_FAINT_PROB))
    return np.where((gap > EDGE_LANE_GAP[0]) & (gap < EDGE_LANE_GAP[1]), inner + sign * share * gap, inner)

  @staticmethod
  def _edge_lane(gap: np.ndarray, std: float) -> np.ndarray:
    """Where a confident road edge lies one lane's width (EDGE_LANE_GAP) beyond the outermost lane line."""
    return np.isfinite(gap) & (std < EDGE_LANE_STD) & (gap > EDGE_LANE_GAP[0]) & (gap < EDGE_LANE_GAP[1])

  @staticmethod
  def _ystds(ystds, n) -> list:
    return [ystds[i] if i < len(ystds) else None for i in range(n)]

  @staticmethod
  def _lateral_rgb(scene, i: int):
    """Ego lane line i's color for the lateral state: blue on the side lane centering pulls toward (laneLines[1]
    for -1, laneLines[2] for +1, as in the camera view), green while lateral control is active, None (the normal
    lane color) otherwise or for the outer lines."""
    if not scene.lat_active or i not in (1, 2):
      return None
    direction = scene.lane_centering_direction
    if (i == 1 and direction < 0) or (i == 2 and direction > 0):
      return LANE_CENTERING_LANE
    return LAT_ACTIVE_LANE

  def _street_base(self, scene):
    """True while the map's street is the one road surface this frame (decided once per draw: _update_street)."""
    return self._street_on

  def _update_street(self, scene) -> None:
    """The map street is the road while it is matched, fully shown, slow, undivided and covers the model's confident
    lane lines; held briefly when the match source flickers, so the model's own pavement does not pop in and out."""
    now = self.clock()
    self._map_lane_count = self._map_lanes()
    held = (not self.gpu_render and self._map_locked and self._map_vis == 1. and self.opacity == 1.
            and self._divider is None and (scene.v_ego or 0.) <= STREET_BASE_MAX_SPEED and self._map_lane_count <= 1
            and self._street_covers(scene))
    if held and self._align_source in ('camera', 'held', 'turn', 'exit'):
      self._street_until = now + STREET_HOLD_S
    self._street_on = held and (self._align_source in ('camera', 'held', 'turn', 'exit') or now < self._street_until)

  def _model_road_m(self, scene):
    span = self._model_span(scene, STREET_CHECK_X)
    return None if span is None else round(span, 1)

  @staticmethod
  def _model_span(scene, x):
    """Metres between the model's two road edges x ahead, when it is sure of both."""
    if not scene.valid or len(scene.edges) != 2 or len(scene.edge_stds) < 2 or not all(0. <= std <= 1. for std in scene.edge_stds[:2]):
      return None
    left, right = (bem.lateral_at(scene.grid, edge, x, math.nan) for edge in scene.edges)
    return right - left if math.isfinite(left) and math.isfinite(right) and right > left else None

  def _street_covers(self, scene) -> bool:
    """A map street lies under the car and reaches every confident model lane line."""
    from openpilot.starpilot.ui.birds_eye_map import road_at
    lateral, turn = self._map_shift
    half = bef.SHOULDER + 3.25
    span = self._model_span(scene, STREET_CHECK_X)
    if span is not None and span > 2 * half + STREET_WIDER_M:
      return False
    for x in (0.0, STREET_CHECK_X):  # under the car and a little ahead
      road = road_at(self._map_segments, x=x, max_y=MAP_MATCH_Y, max_angle=MAP_MATCH_ANGLE)
      if road is None:
        return False
      centre = road[0] * math.cos(turn) + x * math.sin(turn) + lateral
      if abs(centre) > STREET_UNDER_M:
        return False
      for lane, prob in zip(scene.lanes, scene.lane_probs, strict=False):
        if prob >= 0.5:
          y = bem.lateral_at(scene.grid, lane, x, math.nan)
          if math.isfinite(y) and abs(y - centre) > half - 0.3:
            return False
    return True

  def _line_styles(self, scene) -> list[tuple]:
    """(offsets, width m, min width px, rgb, alpha, yStd) of each road edge then lane line worth drawing.

    A lane line's alpha follows its probability and, through bem.std_alpha, its laneLineStds entry."""
    from openpilot.starpilot.ui.road_colors import lane_color
    lines = []
    edge_ystds, lane_ystds = self._ystds(scene.edge_ystds, len(scene.edges)), self._ystds(scene.lane_ystds, len(scene.lanes))
    for i, edge in enumerate(() if self._street_base(scene) else scene.edges):
      std = scene.edge_stds[i] if i < len(scene.edge_stds) else 1.0
      alpha = float(min(max(1.0 - std, 0.0), 1.0))
      if alpha >= 0.05:
        lines.append((edge, EDGE_WIDTH, EDGE_MIN_PX, (144, 153, 170), 174 * alpha * self.opacity, edge_ystds[i]))
    for i, lane in enumerate(scene.lanes):
      prob = float(scene.lane_probs[i]) if i < len(scene.lane_probs) else 0.0
      certainty = bem.std_alpha(float(scene.lane_stds[i])) if i < len(scene.lane_stds) else 1.0
      alpha = min(max(prob, 0.0), 0.7) / 0.7
      if alpha < 0.05:
        continue
      lateral = self._lateral_rgb(scene, i)
      if lateral is not None:  # the ego lane's own left and right lines
        lines.append((lane, LANE_WIDTH * 1.35, EGO_LANE_MIN_PX, lateral, 245 * alpha * certainty * self.opacity, lane_ystds[i]))
        continue
      default = _color((236, 240, 248), 235 * alpha)
      color = lane_color(self.road_style, False, default, prob)
      lines.append((lane, LANE_WIDTH, LANE_MIN_PX, (color.r, color.g, color.b),
                    (color.a if color is default else min(255, color.a / 0.7)) * certainty * self.opacity, lane_ystds[i]))
    vision = self._lane_line_count > self._map_lane_count
    for offsets, outer in self._map_lane_lines(scene, self._lane_line_count, VISION_LANES_AT if vision else MAP_LANE_AT):
      lines.append((offsets, LANE_WIDTH, LANE_MIN_PX, (236, 240, 248), 235 * MAP_LANE_ALPHA * self.opacity, lane_ystds[outer]))
    return lines

  def _vision_lanes(self, scene) -> int:
    """Lanes between the model's road edges (lane fusion): the most common count over the last VISION_LANES_HOLD_S."""
    from openpilot.starpilot.render_objects.lanes import fit_road
    try:
      road = fit_road(scene)
    except Exception:
      road = None
    count = road.lanes if road is not None and road.source == 'edges' and road.lanes is not None else 0
    now = self.clock()
    shown, recent = self._vision_lane_state
    recent.append((now, count))
    while recent and not 0. <= now - recent[0][0] <= VISION_LANES_HOLD_S:
      recent.popleft()
    votes = collections.Counter(c for _, c in recent)
    best = max(votes.values())
    if votes.get(shown, 0) < best:
      shown = max(votes, key=lambda c: (votes[c], c))
    self._vision_lane_state = shown, recent
    return shown

  def _map_lanes(self) -> int:
    """mapd's lane count in the car's direction while the map is shown, else 0."""
    underlay = self.map_underlay
    lanes = getattr(underlay, 'lanes', None) if underlay is not None else None
    try:
      return max(0, int(lanes())) if lanes is not None else 0
    except Exception:
      return 0

  @staticmethod
  def _map_lane_lines(scene, lanes: int, at_x: float = MAP_LANE_AT) -> list[tuple[np.ndarray, int]]:
    """[(offsets, index of the model line it continues)] for the lanes mapd counts beyond those the model shows: lane
    lines one ego-lane width further out, on the side(s) with room before the model's road edge, cut at that edge."""
    if lanes < 2 or len(scene.lanes) != 4 or len(scene.edges) != 2 or len(scene.lane_probs) < 4:
      return []
    probs = scene.lane_probs
    if not (probs[1] >= 0.5 and probs[2] >= 0.5):
      return []
    width = scene.lanes[2] - scene.lanes[1]
    at = int(np.argmin(np.abs(scene.grid - at_x)))
    w0 = float(width[at])
    if not math.isfinite(w0) or not 2.5 < abs(w0) < 5.0:
      return []
    sign = 1.0 if w0 > 0 else -1.0
    left = 0 if probs[0] >= MAP_LANE_PROB else 1
    right = 3 if probs[3] >= MAP_LANE_PROB else 2
    extra = lanes - (right - left)
    if extra <= 0:
      return []
    room = [sign * float(scene.lanes[left][at] - scene.edges[0][at]) / abs(w0),
            sign * float(scene.edges[1][at] - scene.lanes[right][at]) / abs(w0)]
    if not all(map(math.isfinite, room)):
      return []
    count = [0, 0]
    for _ in range(extra):  # each extra lane to the side with the most room left
      side = 0 if room[0] - count[0] > room[1] - count[1] else 1
      if room[side] - count[side] < 0.65:
        break
      count[side] += 1
    out = []
    for side, outer, edge, step in ((0, left, scene.edges[0], -1.0), (1, right, scene.edges[1], 1.0)):
      for k in range(1, count[side] + 1):
        line = scene.lanes[outer] + step * k * width
        inside = sign * step * (edge - line) > 0.5
        out.append((np.where(inside, line, np.nan), outer))
    return out

  def _fade_groups(self, name, values, step):
    # The fade often repeats even as lateral predictions change. Only
    # reuse segment boundaries and alphas; rebuild the ribbon every time.
    key = (step, values.dtype.str, values.tobytes())
    return self._cached(name, key, lambda: bem.alpha_groups(values, step))

  def _build_road(self, scene, reference: Reference, reach=MAX_DRAW_DISTANCE, share=0.0) -> RoadDraw:
    """The road fill, edges and lane lines as ground-plane strips in meters, each ending at its own distance
    (with SOFT_ENDS off, a hard cut there: one strip per unbroken line).

    Each line stops at min(reach, where its own yStd passes bem.LINE_STD_LIMIT, its data end) and fades out over its
    last bem.end_fade_length metres as a few constant-alpha strips (LINE_ALPHA_STEP), unless that soft end starts
    beyond the reference zoom's top edge, where it could not be seen."""
    grid = scene.grid
    start, top = self.config.x_min, reference.view.x_max if ROAD_SOFT_ENDS else -math.inf
    road_ops: list = []
    pair = [] if self._street_base(scene) else self._road_pair(scene)
    if pair:
      (a, a_std), (b, b_std) = pair
      end = min(reach, bem.std_end(grid, a_std), bem.std_end(grid, b_std))
      rows = bem.line_rows(grid, np.where(np.isfinite(b), a, np.nan), end, start, TAIL_STEP, top, share)
      if rows is not None:
        xs, ya, ok, end, fade = rows
        ok_b = np.isfinite(b)
        yb = np.interp(xs, grid[ok_b], b[ok_b]) if np.count_nonzero(ok_b) >= 2 else np.full(xs.shape, np.nan)
        groups = self._fade_groups('road_fade', bem.taper(xs, end, fade), ROAD_ALPHA_STEP)
        weight = self._fill_amount if self._fill_width > 0. else 1.
        alpha = 255 * self.opacity * weight
        if 0. < weight < 1.:  # over the map the same paint barely shows, so a half-faded fill carries more of its weight
          gain = 1. + FILL_EASE_GAIN * (1. - weight)
          groups = [(s, e, f * gain) for s, e, f in groups if f * alpha >= 1.]
        road_ops = self._faded_strips(np.stack((xs, ya), axis=1), np.stack((xs, yb), axis=1), ok & np.isfinite(yb), groups,
                                      ROAD, alpha)
    # Lines with the same rows (the usual case: one model frame, one end) share one ribbon pass.
    styles = self._line_styles(scene)
    samples = {}  # private to this grid and frame
    rows = [bem.line_rows(grid, line[0], min(reach, bem.std_end(grid, line[5])), start, TAIL_STEP, top, share,
                          samples=samples) for line in styles]
    batches: dict = {}
    for i, r in enumerate(rows):
      if r is not None:
        batches.setdefault((r[0].size, float(r[0][0]), r[3], r[4]), []).append(i)
    sides: dict = {}
    for members in batches.values():
      xs, _, _, end, fade = rows[members[0]]
      lateral = np.stack([rows[i][1] for i in members])
      ok = np.stack([rows[i][2] for i in members])
      centre = np.stack((np.broadcast_to(xs, lateral.shape), lateral), axis=-1)
      width_m, min_px = np.array([(styles[i][1], styles[i][2]) for i in members]).T
      half = np.maximum(width_m[:, None], min_px[:, None] * bem.meters_per_pixel(xs, reference.view)[None, :]) / 2
      left, right = bem.ribbon_sides(centre, half, ok)
      groups = self._fade_groups('line_fade', bem.taper(xs, end, fade), LINE_ALPHA_STEP)
      limit = max(LINE_CAMERA_FLOOR, scene.draw_distance)
      if self._street_base(scene) and fade > 0. and limit < end and ok.all():
        # On the map street the paint ends with what the camera can see, not the far end of the road.
        last = max(0, int(np.searchsorted(xs, limit, side='right')) - 1)
        index = np.linspace(0, last, xs.size, dtype=np.intp)
        left, right = left[:, index], right[:, index]
      for k, i in enumerate(members):
        sides[i] = (left[k], right[k], ok[k], groups)
    line_ops: list = []
    for i, line in enumerate(styles):
      if i in sides:
        left, right, ok, groups = sides[i]
        line_ops += self._faded_strips(left, right, ok, groups, line[3], line[4])
    return RoadDraw(road_ops, line_ops)

  @staticmethod
  def _faded_strips(left, right, valid, groups, rgb, alpha) -> list:
    """Strip ops for one ribbon: rows in the constant-alpha groups of its soft end (bem.alpha_groups), each split
    at gaps."""
    # Continuous ribbons need one validity check for the whole line. Keep
    # the points alive alongside the draw calls, just as _strips does.
    if valid.all():
      points = np.ascontiguousarray(bem.strip_points(left, right), dtype=np.float32)
      base = points.ctypes.data
      stride = 4 * points.itemsize
      draw = _raw.DrawTriangleStrip
      ops = [(draw, base + stride * lo, 2 * (hi - lo), _ccolor((*rgb, f * alpha)))
             for lo, hi, f in groups if hi - lo >= 2 and f * alpha >= 1.0]
      if ops:
        ops.append((_keep, points))
      return ops
    runs, colors = [], []
    for s, e, f in groups:
      if f * alpha < 1.0:
        continue
      for lo, hi in ([(s, e)] if valid[s:e].all() else [(s + lo, s + hi) for lo, hi in bem.valid_runs(valid[s:e])]):
        if hi - lo >= 2:
          runs.append((lo, hi))
          colors.append((*rgb, f * alpha))
    return _strips(bem.strip_points(left, right), runs, colors)

  # ---- path -------------------------------------------------------------------------------------

  def _path_end(self, scene, reach: float, horizon: float | None = None) -> float:
    """min(camera rule, reach, a lead's rear bumper - 1 m for each lead within LEAD_LATERAL_GATE of the path)."""
    end = min(camera_path_end(scene.lead_one_d, scene.draw_distance if horizon is None else horizon), reach)
    if scene.stop_d is not None:
      end = min(end, scene.stop_d)
    profile = self._path_profile(scene) if scene.leads else None
    for lead in scene.leads:
      x = lead.d_rel + EGO_FRONT
      lateral = lead.y if profile is None or x < profile[0][0] or x > profile[0][-1] else float(np.interp(x, profile[0], profile[1]))
      if abs(lead.y - lateral) < LEAD_LATERAL_GATE:
        end = min(end, x - LEAD_PATH_GAP)
    return end

  def _path_draw(self, scene, reference: Reference) -> PathDraw:
    from openpilot.starpilot.ui.road_colors import path_mode
    if scene.path is None:
      return NO_PATH
    target = self._path_end(scene, scene.draw_distance)
    eased = min(target, self._ease('path_end', target))
    self._eased['path_end'] = (eased, self._eased['path_end'][1])
    end = round(eased * 4) / 4  # 0.25 m steps: a lead's jitter replays the cache
    turn_end = float(self._path_end(scene, MAX_DRAW_DISTANCE, MAX_DRAW_DISTANCE)) if scene.path_turn else None  # a turn's limit: not the model's horizon
    share = round(self._ease('path_share', LEAD_PATH_FADE_SHARE if scene.leads else FADE_SHARE), 2)
    style = self.road_style
    mode = path_mode(style)
    if scene.engaged and mode == 'rainbow':  # animated: rebuilt every frame
      return self.stats.build('path', lambda: self._build_path(scene, reference, end, share, turn_end))
    if turn_end is not None:  # a turn is rebuilt with each model frame: its visible length can change a lot for a small limit
      arrays, blend = (scene.grid, scene.path, self._accel(scene), scene.path_curvature, scene.path_xy), self._throttle_blend
    else:
      arrays, (end, share, blend) = self._settled(
        'path', (scene.grid, scene.path, self._accel(scene), scene.path_curvature),
        (end, share, self._throttle_blend), extent=end)
    build = lambda: self._build_path(scene, reference, end, share, turn_end)  # noqa: E731
    key = (reference.key, self.opacity, tuple(map(id, arrays)), end, blend, scene.engaged, scene.experimental,
           mode, style.get('path'), share, turn_end, turn_end is not None and self._street_base(scene))
    return self._cached('path', key, build, keep=arrays)

  def _per_vertex_path(self, scene) -> bool:
    """True in the path colour modes that need a colour per row: rainbow, colour gradient, experimental accel tint."""
    from openpilot.starpilot.ui.road_colors import path_mode
    if not scene.engaged:
      return False
    mode = path_mode(self.road_style)
    if mode in ('rainbow', 'color'):
      return True
    accel = self._accel(scene)
    if accel is None or not np.isfinite(accel).any():
      return False
    return bool(scene.experimental or np.nanmax(np.abs(accel)) >= PLAN_TINT_MIN)

  @staticmethod
  def _accel(scene):
    """Experimental mode tints by the model's acceleration, as the camera path does; otherwise by the planner's."""
    return scene.path_accel if scene.experimental else scene.plan_accel

  def _path_rgb_alpha(self, scene) -> tuple[tuple, float]:
    """(rgb, alpha) of a single-colour path."""
    a = self.opacity
    if not scene.engaged:
      return (205, 210, 222), 150 * a
    blend = self._throttle_blend
    rgb = tuple(n + (th - n) * blend for n, th in zip(NO_THROTTLE[0], THROTTLE[0], strict=True))
    return rgb, 178 * a

  def _build_path(self, scene, reference: Reference, end: float, share: float = FADE_SHARE,
                  turn_end: float | None = None) -> PathDraw:
    """The path from just ahead of the ego to `end` as a ground-plane ribbon in meters, ending softly over its last
    bem.end_fade_length metres.

    Single-colour modes step that fade through constant-alpha strips (rows every TAIL_STEP in the fade, so each
    strip is within PATH_ALPHA_STEP / 2 of the smooth alpha); per-row colour modes keep per-vertex quads."""
    grid, ys_all = scene.grid, scene.path
    x0 = EGO_FRONT - 0.5
    turn = turning_path(scene.path_xy, x0, turn_end, True) if turn_end is not None else None
    if turn is not None:
      xs, ys, along = turn
      fade = share * along[-1] if SOFT_ENDS else 0.0
    else:
      runs = bem.valid_runs(np.isfinite(ys_all) & (grid >= x0) & (grid <= end))
      if not runs or runs[0][1] - runs[0][0] < 1:
        return NO_PATH
      lo, hi = runs[0]
      gx, gy = grid[lo:hi], ys_all[lo:hi]
      if hi < grid.size and math.isfinite(ys_all[hi]) and end > gx[-1] + 0.05:  # end between grid rows: cut exactly
        gx = np.append(gx, end)
        gy = np.append(gy, np.interp(end, grid[hi - 1:hi + 1], ys_all[hi - 1:hi + 1]))
      if gx.size < 2:
        return NO_PATH
      fade = share * (gx[-1] - gx[0]) if SOFT_ENDS else 0.0
      body = gx[gx < gx[-1] - fade - 1e-6]
      xs = np.concatenate((body, np.arange(gx[-1] - fade, gx[-1] - 1e-6, max(TAIL_STEP, fade / 32)), [gx[-1]]))
      ys = np.interp(xs, gx, gy)
      along = xs
    ok = np.ones(xs.size, dtype=bool)
    taper = bem.taper(along, along[-1], fade)
    width = self._half_width(PATH_WIDTH, PATH_MIN_PX, xs, reference)
    if not self._per_vertex_path(scene):
      width = width * (PATH_TAIL_WIDTH + (1.0 - PATH_TAIL_WIDTH) * np.minimum(1.0, 2.0 * taper))  # the ribbon narrows as it fades
    left, right = bem.ribbon_sides(np.stack((xs, ys), axis=1), width, ok)
    strips: list = []
    pavement: list = []
    quads: Layer = EMPTY
    if self._per_vertex_path(scene):
      accel = self._accel(scene)
      accel_rows = np.interp(xs, grid, np.nan_to_num(accel)) if accel is not None else np.empty(0)
      rows = self._path_rows(scene, (along - along[0]) / max(1e-3, along[-1] - along[0]), accel_rows)
      rows[:, 3] *= taper
      quads = _ribbon_quads(left, right, rows, ok)
      factor = rows[:, 3] / 255
    else:
      rgb, alpha = self._path_rgb_alpha(scene)
      factor = taper * alpha / 255
      groups = [(s, e, a) for s, e, a in self._fade_groups('path_fade', factor, PATH_ALPHA_STEP) if a * 255 >= 1.0]
      strips = _strips(bem.strip_points(left, right), [(s, e) for s, e, _ in groups], [(*rgb, 255 * a) for _, _, a in groups])
    if turn is not None:
      # One strip: the pavement under the near bend, narrowing to nothing over its last quarter (the map or the dark takes over).
      half = TURN_ROAD_WIDTH / 2 * np.maximum(4. * taper - 3., 0.)
      under_left, under_right = bem.ribbon_sides(np.stack((xs, ys), axis=1), half, ok)
      if self._street_base(scene):
        under_left[0, 0] = under_right[0, 0] = self.config.x_min - 1.
      pavement = [_strip(bem.strip_points(under_left, under_right), (*ROAD, 255 * self.opacity))]
    edge = self._curve_edge(scene, xs, left, right, factor, along)
    heading = math.atan2(ys[-1] - ys[-2], xs[-1] - xs[-2])
    return PathDraw(strips, quads, edge, (float(xs[-1]), float(ys[-1]), heading), pavement)

  @staticmethod
  def _curve_edge(scene, xs, left, right, factor, along=None) -> list:
    """Taper both rails into the distance and emphasize the outside edge on tight bends."""
    along = xs if along is None else along
    width = (0.095 * np.clip(1.0 - (along - along[0]) / max(1.0, along[-1] - along[0]), 0.0, 1.0))[:, None]
    inset = (right - left) * width
    tint = (210, 205, 238, 66 * float(factor[0]))
    ops = [_strip(bem.strip_points(left, left + inset), tint), _strip(bem.strip_points(right - inset, right), tint)]
    curvature = scene.path_curvature
    if curvature is None or not (np.abs(np.nan_to_num(curvature)) >= bem.CURVE_MARK).any():
      return ops
    ok = np.isfinite(curvature)
    kappa = np.interp(xs, scene.grid[ok], scene.path_curvature[ok], left=0.0, right=0.0)
    for sign in (1, -1):
      mark = sign * kappa >= bem.CURVE_MARK
      outer, other = (left, right) if sign > 0 else (right, left)
      inner = outer + (other - outer) * 0.22
      for lo, hi in bem.valid_runs(mark):
        lo, hi = max(0, lo - 1), min(xs.size, hi + 1)  # a single marked row still gets a segment
        a = float(np.mean(factor[lo:hi]))
        if hi - lo >= 2 and a * 255 >= 4:
          ops.append(_strip(bem.strip_points(outer[lo:hi], inner[lo:hi]), (235, 237, 250, 72 * a)))
    return ops

  def _path_rows(self, scene, t: np.ndarray, accel: np.ndarray) -> np.ndarray:
    """Per-row path color along the fraction t of its length, chosen the way ModelRenderer picks the camera path's."""
    from openpilot.starpilot.ui.road_colors import path_mode, solid_gradient
    a = self.opacity
    if not scene.engaged:
      return self._rows((205, 210, 222), 150 * a, t.size)
    style = self.road_style
    mode = path_mode(style)
    if mode == 'rainbow':
      if self._rainbow is None:
        from openpilot.starpilot.ui.rainbow_path import RainbowPath
        self._rainbow = RainbowPath()
      # Scrolls with the car's speed, as the camera path's does.
      self._rainbow.update(time.monotonic_ns(), scene.v_ego if self._car_fresh else None, source_alive=self._car_fresh)
      # The shader gradient runs down the screen: its first stop is the far end, so the path reads it backwards.
      return self._sample(self._rainbow.gradient(), 1.0 - t, 1.8 * a)
    if mode == 'color':
      from openpilot.starpilot.ui.onroad_customization import ROAD_COLORS
      return self._sample(solid_gradient(style.get('path', ROAD_COLORS['path'])), t, a)
    if scene.experimental and accel.size == t.size and np.isfinite(accel).any():
      acc = np.nan_to_num(accel)
      hue = np.clip(60 + acc * 35, 0, 120) / 360
      sat = np.minimum(np.abs(acc * 1.5), 1)
      light = np.interp(sat, [0, 1], [0.95, 0.62])
      return self._rows(bem.hls_to_rgb(hue, light, sat) * 255, 215 * a, t.size)
    rgb, alpha = self._path_rgb_alpha(scene)
    rows = self._rows(rgb, alpha, t.size)
    if accel.size == t.size:
      acc = np.nan_to_num(accel)[:, None]
      warm = np.clip(-acc / PLAN_TINT_FULL, 0, 1)
      brake = np.where(acc < -PLAN_TINT_FULL / 2, 1.0, 0.0)
      target = PLAN_SLOW + (np.array(STOP_RED) - PLAN_SLOW) * brake * np.clip(-acc / PLAN_TINT_FULL - 0.5, 0, 1)
      rows[:, :3] = rows[:, :3] + (target - rows[:, :3]) * warm
    return rows

  def _path_profile(self, scene):
    """(distances, offsets, slopes) of the path's finite points, or None: what lateral_at/heading_at derive per call."""
    def build():
      ok = np.isfinite(scene.path)
      if np.count_nonzero(ok) < 2:
        return None
      gx, gy = scene.grid[ok], scene.path[ok]
      return gx, gy, bem.gradient(gy, gx)
    return self._cached('path_profile', (id(scene.path), id(scene.grid)), build, keep=(scene.path, scene.grid))

  def _heading_at(self, scene, x: float) -> float:
    """bem.heading_at on the cached path profile."""
    profile = self._path_profile(scene) if scene.path is not None else None
    return 0.0 if profile is None else math.atan(float(np.interp(x, profile[0], profile[2])))

  def _lateral_at(self, scene, x: float) -> float:
    profile = self._path_profile(scene) if scene.path is not None else None
    if profile is None or x < profile[0][0] or x > profile[0][-1]:
      return 0.0
    return float(np.interp(x, profile[0], profile[1]))

  def _road_profiles(self, scene) -> list[list]:
    """Slope profiles of the ego lane's two lines (if confident), then of the road edges; cached per model frame."""
    def build():
      lanes = [scene.lanes[i] for i in (1, 2) if i < len(scene.lanes) and i < len(scene.lane_probs) and
               scene.lane_probs[i] >= LANE_HEADING_PROB]
      return [[p for p in (bem.slope_profile(scene.grid, ys) for ys in group) if p is not None] for group in (lanes, scene.edges)]
    arrays = (scene.grid, scene.lane_probs, *scene.lanes, *scene.edges)
    return self._cached('road_profiles', tuple(map(id, arrays)), build, keep=arrays)

  def _road_heading(self, scene, x: float) -> float:
    """Road direction at x: mean slope of the ego lane lines, else of the road edges, else the planned path.

    The path bends with steering intent; the lane lines are the road, so a lead does not turn with the wheel."""
    for profiles in self._road_profiles(scene):
      heading = bem.mean_heading(profiles, x)
      if heading is not None:
        return heading
    return self._heading_at(scene, x)

  # ---- marks on the path ------------------------------------------------------------------------

  def _font_size(self, rect) -> float:
    """Label size: bem.label_font_size (the stream HUD's readout is a multiple of it)."""
    return bem.label_font_size(rect.height)

  @staticmethod
  def _bar(x: float, y: float, heading: float, along: float, across: float, rgba) -> tuple:
    """A bar across the path on the ground, as one fan op in meters."""
    return _fan(bem.segment_quad(x, y, heading, along, across), rgba)

  @staticmethod
  def _curve_shown(scene) -> bool:
    """The curve mark only matters when it would slow the car: the planner uses it, or it is below the current speed."""
    curve = scene.curve
    if curve is None:
      return False
    if curve.controlling:
      return True
    return scene.v_ego is not None and curve.speed_mps < scene.v_ego - CURVE_SHOW_MARGIN

  def _curve_place(self, scene, x_max: float) -> tuple[float, float, float]:
    """Pinned a fixed distance ahead on the path, not slid along it to where the curve binds."""
    x = float(np.clip(EGO_FRONT + CURVE_PIN, EGO_FRONT + 3.0, x_max - 3.0))
    return x, self._lateral_at(scene, x), self._heading_at(scene, x)

  def _marks(self, scene, reference: Reference, path: PathDraw) -> list:
    """Ground ops. action.shouldStop: a red bar at the path's end. Curve speed: a bar at
    the binding distance (its speed tag is _curve_label). Bars are at least a few pixels deep."""
    a = self.opacity
    ops = []
    if scene.stop_d is not None:
      ops.append(self._stop_line(scene, scene.stop_d, reference, _rgba(STOP_RED if scene.should_stop else STOP_LINE, 190 * a)))
    elif scene.should_stop and path.end is not None:
      x, y, heading = path.end
      ops.append(self._bar(x, y, heading, max(0.6, 4.0 * float(bem.meters_per_pixel(x, reference.view))), PATH_WIDTH * 1.5,
                           _rgba(STOP_RED, 235 * a)))
    ops += self._nav_arrows(scene, reference)
    curve = scene.curve
    if self._curve_shown(scene):
      x, y, heading = self._curve_place(scene, reference.view.x_max)
      rgb = CURVE_CONTROLLING if curve.controlling else CURVE_CEILING if curve.ceiling else CURVE_CANDIDATE
      ops.append(self._bar(x, y, heading, max(0.45, 3.0 * float(bem.meters_per_pixel(x, reference.view))), PATH_WIDTH * 1.9,
                           _rgba(rgb, 225 * a)))
    return ops

  def _maneuver_distance(self, scene, nav):
    distance = getattr(nav, 'distance_m', math.nan)
    if not math.isfinite(distance):
      return math.nan
    key = (getattr(nav, 'key', None), nav.maneuver_type, nav.modifier, getattr(nav, 'exit', ''), distance)
    now = self.clock()
    if self._nav_sample is None or self._nav_sample[0] != key:
      self._nav_sample = key, now, now, distance
    _, received, previous, estimate = self._nav_sample
    dt = max(0.0, min(now, received + 1.0) - previous)
    estimate = max(0.0, estimate - dt * max(0.0, scene.v_ego or 0.0))
    self._nav_sample = key, received, now, estimate
    return estimate

  @staticmethod
  def _cue_range(scene, seconds, minimum, maximum):
    return min(maximum, max(minimum, (scene.v_ego or 0.0) * seconds))

  @staticmethod
  def _vision_lane_span(scene, x, left, width, count) -> bool:
    if (not scene.valid or len(scene.lanes) != 4 or len(scene.lane_probs) != 4 or
        not all(.5 <= p <= 1. for p in scene.lane_probs[1:3]) or len(scene.edge_stds) != 2 or
        not all(0. <= std < .6 for std in scene.edge_stds) or not 2.5 < width < 5.):
      return False
    if not all(math.isfinite(np.interp(x, scene.grid, edge)) for edge in scene.edges):
      return False
    for std in (*scene.lane_ystds[1:3], *scene.edge_ystds):
      if bem.std_end(scene.grid, std) <= x:
        return False
    lines = [float(np.interp(x, scene.grid, line, left=np.nan, right=np.nan)) for line in scene.lanes]
    if not 2.5 < lines[2] - lines[1] < 5.:
      return False
    ego = round((lines[1] - left) / width)
    for i, (line, prob) in enumerate(zip(lines, scene.lane_probs, strict=True)):
      if prob < MAP_LANE_PROB:
        continue
      boundary = ego + i - 1
      if not (0 <= boundary <= count and abs(line - (left + boundary * width)) <= .5):
        return False
    return True

  def _nav_arrows(self, scene, reference: Reference) -> list:
    """Ground ops from navigation: a turn arrow on the path at the maneuver, and before it one arrow per lane
    spread across the road, the lanes to be in bright."""
    nav = self.navigation
    if nav is None or getattr(nav, 'arrived', False) or not math.isfinite(getattr(nav, 'distance_m', math.nan)):
      return []
    a = self.opacity
    far = min(scene.draw_distance, reference.view.x_max) - NAV_ARROW_LENGTH
    ops = []
    x = self._maneuver_distance(scene, nav) + EGO_FRONT
    bend = nav_bend(nav.modifier)
    if nav.maneuver_type not in NAV_NO_ARROW and bend is not None and bend != 0.0 and NAV_ARROW_MIN < x < far:
      ops += _arrow(x - NAV_ARROW_LENGTH / 2, self._lateral_at(scene, x), self._road_heading(scene, x), bend,
                    NAV_ARROW_LENGTH, _rgba(NAV_ARROW, 215 * a))
    lanes = list(getattr(nav, 'lanes', ()) or ())
    lane_x = x - NAV_LANES_AHEAD
    if len(scene.edges) != 2 or not NAV_LANES_RANGE[0] < lane_x < min(NAV_LANES_RANGE[1], far):
      return ops
    mapped = not lanes
    if mapped:
      turns = getattr(self.map_underlay, 'turn_lanes', None)
      if (turns is None or not bend or not getattr(nav, 'distance_known', False) or
          nav.maneuver_type not in ('turn', 'fork', 'off ramp', 'on ramp')):
        return ops
      try:
        slots = turns(x - EGO_FRONT)
      except Exception:
        return ops
      if not slots or len(slots) != self._map_lanes() or bend not in map(nav_bend, slots):
        return ops
      lanes = [(False, (direction,), '') for direction in slots]
    if 2 <= len(lanes) <= 6:
      left, right = (bem.lateral_at(scene.grid, edge, lane_x, math.nan) for edge in scene.edges)
      width = (right - left) / len(lanes) if math.isfinite(left) and math.isfinite(right) else math.nan
      if mapped and not self._vision_lane_span(scene, lane_x, left, width, len(lanes)):
        return ops
      if 2.5 <= width <= 5.0:
        heading = self._road_heading(scene, lane_x)
        for i, (active, directions, active_direction) in enumerate(lanes):
          if mapped and not directions[0]:
            continue
          names = [active_direction] if active and active_direction else list(directions)
          lane_bend = next((b for b in map(nav_bend, names) if b is not None), 0.0)
          ops += _arrow(lane_x - NAV_LANE_LENGTH / 2, left + (i + 0.5) * width, heading, lane_bend,
                        min(NAV_LANE_LENGTH, 2.2 * width), _rgba(NAV_ARROW, (215 if active else 60) * a))
    return ops

  def _stop_line(self, scene, x: float, reference: Reference, rgba) -> tuple:
    """A painted stop line across the ego lane at x: between the lane lines where the model sees them."""
    centre = self._lateral_at(scene, x)
    left = right = None
    if len(scene.lanes) >= 3 and scene.lane_probs[1] > 0.5 and scene.lane_probs[2] > 0.5:
      left, right = (bem.lateral_at(scene.grid, scene.lanes[i], x, math.nan) for i in (1, 2))
    if left is None or not (math.isfinite(left) and math.isfinite(right)) or not 2.0 < right - left < 6.0:
      left, right = centre - 1.8, centre + 1.8
    depth = max(STOP_LINE_DEPTH, STOP_LINE_PX * float(bem.meters_per_pixel(x, reference.view)))
    return self._bar(x, (left + right) / 2, self._heading_at(scene, x), depth, right - left, rgba)

  def _curve_label(self, scene, rect, view) -> None:
    """The curve mark's speed tag, in pixels beside its bar."""
    curve = scene.curve
    if not self._curve_shown(scene):
      return
    x, y, heading = self._curve_place(scene, view.x_max)
    rgb = CURVE_CONTROLLING if curve.controlling else CURVE_CEILING if curve.ceiling else CURVE_CANDIDATE
    pts = bem.car_to_widget(bem.segment_quad(x, y, heading, 0.5, PATH_WIDTH * 1.9), rect, view=view)
    unit = 'km/h' if self.metric else 'mph'
    text = f"Curve {bem.speed_text(curve.speed_mps, self.metric)} {unit}"
    if round(curve.distance * (1 if self.metric else bem.YARDS_PER_METER)) > 0:
      text += f" in {bem.distance_label(curve.distance, self.metric)}"
    size = self._font_size(rect) * SUBLABEL_SCALE
    w, h = self.text.measure(text, size)
    # Left of the bar: lead labels sit right of their cars, so the two rarely meet.
    tx = float(pts[:, 0].min()) - 8 - LABEL_PAD - w
    if tx - LABEL_PAD < rect.x + 4:
      tx = float(pts[:, 0].max()) + 8 + LABEL_PAD
    ty = float(pts[:, 1].mean()) - h / 2
    self._outlined(text, size, round(tx), round(ty), rgb)

  def _exit_sign(self, scene, rect, view) -> None:
    """A green 'EXIT 42' sign on a post at the road edge where navigation's exit leaves, while it is in view."""
    nav = self.navigation
    if nav is None or getattr(nav, 'arrived', False):
      return
    number = getattr(nav, 'exit', '')
    maneuver = getattr(nav, 'maneuver_type', '').lower().replace('_', ' ').replace('-', ' ')
    is_exit = bool(number) or maneuver == 'off ramp'
    bend = nav_bend(getattr(nav, 'modifier', None))
    if not is_exit and (maneuver in NAV_NO_ARROW or not bend):
      return
    distance = self._maneuver_distance(scene, nav)
    pin = min(65.0, view.x_max * 0.65)
    reach = self._cue_range(scene, 12.0 if is_exit else 8.0, max(85.0, pin), EXIT_SIGN_RANGE[1])
    x = distance + EGO_FRONT
    if not EXIT_SIGN_RANGE[0] < x <= reach + EGO_FRONT:
      return
    if not is_exit:
      arrow_reach = min(scene.draw_distance, view.x_max) - NAV_ARROW_LENGTH
      if scene.valid and x < arrow_reach:
        return
    side = -1 if (bend or 1.0) < 0 else 1
    preview = x > pin or not is_exit
    x = min(x, pin)
    edge = scene.edges[0 if side < 0 else 1] if len(scene.edges) == 2 else None
    y = bem.lateral_at(scene.grid, edge, x, math.nan) if edge is not None else math.nan
    if not math.isfinite(y):
      y = self._lateral_at(scene, x) + side * 6.0
    foot = bem.car_to_widget(np.array([[x, y + side * 1.0, 0.0]]), rect, view=view)[0]
    foot[0] = self._sign_x(('exit', number, side), float(foot[0]))
    text = (f"EXIT {number}" if number else "EXIT") if is_exit else ("LEFT" if side < 0 else "RIGHT")
    if preview:
      text += "  " + bem.distance_label(distance, self.metric)
    size = self._font_size(rect) * SUBLABEL_SCALE
    w, h = self.text.measure(text, size)
    pad, post = 0.35 * h, 0.9 * h
    box = rl.Rectangle(float(foot[0]) - w / 2 - pad, float(foot[1]) - post - h - 2 * pad, w + 2 * pad, h + 2 * pad)
    box.x = max(rect.x + 3, min(box.x, rect.x + rect.width - box.width - 3))
    box.y = max(box.y, rect.y + 6)
    a = self.opacity
    rl.draw_rectangle(int(foot[0]) - 1, int(box.y + box.height), 3, int(post), _color((200, 204, 212), 230 * a))
    border = max(2.0, h / 10)
    outer = rl.Rectangle(box.x - border, box.y - border, box.width + 2 * border, box.height + 2 * border)
    rl.draw_rectangle_rounded(outer, 0.3, 6, _color((255, 255, 255), 255 * a))
    rl.draw_rectangle_rounded(box, 0.3, 6, _color(EXIT_SIGN, 255 * a))
    self.text.draw(text, size, round(box.x + pad), round(box.y + pad), _color((255, 255, 255), 255 * a))

  def _control_places(self, scene, view) -> list:
    """Mapped yields on this road, nearest first. Stops and signals come only from the camera."""
    from openpilot.starpilot.navigation.building_tiles import YIELD_SIGN
    underlay = self.map_underlay
    if underlay is None or self._map_vis <= 0.0 or getattr(underlay, 'buildings', None) is None:
      return []
    try:
      tiles = self._tile_meshes(underlay)
    except Exception:
      return []
    from openpilot.starpilot.ui.birds_eye_map import to_car
    lateral, turn = self._map_shift
    roads = self._map_segments
    if len(roads):
      d = roads[:, 1] - roads[:, 0]
      angle = np.abs(np.arctan2(d[:, 1], d[:, 0]))
      roads = roads[(np.minimum(angle, math.pi - angle) < MAP_MATCH_ANGLE) & (np.hypot(d[:, 0], d[:, 1]) > 0.1)]
    if not len(roads):
      return []
    live = {id(mesh) for mesh, _ in tiles}
    self._control_masks = {key: value for key, value in self._control_masks.items() if key in live}
    found = []
    far = self._cue_range(scene, 7.0, min(CONTROL_RANGE[1], max(60.0, view.x_max)), CONTROL_RANGE[1])
    for mesh, pose in tiles:
      controls = getattr(mesh, 'controls', None)
      if pose is None or controls is None or not len(controls):
        continue
      held = self._control_masks.get(id(mesh))
      now = self.clock()
      if held is None or held[0] is not mesh or now - held[1] > CONTROL_RECHECK_S:
        indices = np.flatnonzero(controls[:, 0] == YIELD_SIGN)
        if len(indices):
          raw = to_car(controls[indices, 1:3], *pose)
          indices = indices[point_segment_distance(raw, roads) <= CONTROL_ON_ROAD]
        held = self._control_masks[id(mesh)] = (mesh, now, indices)
      indices = held[2]
      if not len(indices):
        continue
      xy = to_car(controls[indices, 1:3], *pose, lateral, turn)
      for index, (x, y) in zip(indices, xy, strict=True):
        if CONTROL_RANGE[0] + EGO_FRONT < x < far and abs(y - self._lateral_at(scene, x)) <= CONTROL_PATH_Y:
          found.append((float(x), YIELD_SIGN, float(y), (id(mesh), int(index))))
    out: list = []
    for x, cls, y, key in sorted(found):
      if not any(c == cls and abs(x - px) < CONTROL_MERGE for c, px, _, _ in out):
        out.append((cls, x, y, key))
    return out[:CONTROL_MAX]

  def _sign_x(self, key, x: float) -> float:
    now = self.clock()
    previous = self._sign_positions.get(key)
    if previous is not None:
      old, at = previous
      dt = now - at
      if 0 <= dt < 0.5 and abs(x - old) < 50:
        x = old if abs(x - old) <= 2 else old + (x - old) * -math.expm1(-dt / 0.22)
    self._sign_positions = {k: v for k, v in self._sign_positions.items() if now - v[1] < 0.5}
    self._sign_positions[key] = (x, now)
    return x

  def _tile_meshes(self, underlay) -> list:
    """underlay.buildings(), asked once a frame: the ground, marks, buildings, signs and places all read it."""
    now = self._tile_pass or self.clock()
    held = getattr(self, '_tiles_held', None)
    if held is None or held[0] != now or held[1] is not underlay:
      held = self._tiles_held = (now, underlay, underlay.buildings())
    if self._along != (0., 0.):
      return [(mesh, self._aligned_pose(pose)) for mesh, pose in held[2]]
    return held[2]

  def _place_list(self, view) -> list:
    """[(x, y, kind, class, label)] of the map's named places, bus stops and rail crossings in reach, nearest first."""
    underlay = self.map_underlay
    if underlay is None or self._map_vis <= 0.0 or getattr(underlay, 'buildings', None) is None:
      return []
    try:
      tiles = self._tile_meshes(underlay)
    except Exception:
      return []
    from openpilot.starpilot.ui.birds_eye_map import pose_matrices
    placed = [(extras, pose) for mesh, pose in tiles
              if pose is not None and (extras := getattr(mesh, 'scenery', None)) is not None and len(extras.places)]
    if not placed:
      return []
    key = tuple(id(extras) for extras, _ in placed)
    cache = getattr(self, '_place_cache', None)
    if cache is None or cache[0] != key:
      counts = [len(extras.places) for extras, _ in placed]
      places = np.concatenate([extras.places for extras, _ in placed])
      labels = [label for extras, _ in placed for label in extras.labels]
      cache = self._place_cache = (key, np.repeat(np.arange(len(placed)), counts), places[:, 2:4].astype(np.float64),
                           places[:, :2].astype(np.int64).tolist(), labels)
    _, tile, points, kinds, labels = cache
    lateral, turn = self._map_shift
    m = pose_matrices([pose for _, pose in placed], lateral, turn)[tile]
    xy = np.einsum('nij,nj->ni', m[:, :2, :2], points) + m[:, :2, 3]
    far = min(PLACE_RANGE[1], view.x_max)
    near = np.flatnonzero((xy[:, 0] > PLACE_RANGE[0] + EGO_FRONT) & (xy[:, 0] < far) & (np.abs(xy[:, 1]) < PLACE_SIDE))
    found = [(float(xy[i, 0]), float(xy[i, 1]), kinds[i][0], kinds[i][1], labels[i]) for i in near.tolist()]
    found.sort(key=lambda p: math.hypot(p[0], p[1]))
    return found[:PLACE_SIGNS]

  @staticmethod
  def _place_rgb(cls: int):
    name = _scenery.PLACE_CLASSES[cls] if 0 <= cls < len(_scenery.PLACE_CLASSES) else 'general'
    group = {'food_and_drink': 'food', 'food_and_drink_stores': 'food', 'store_like': 'shop', 'commercial_services': 'shop',
             'medical': 'medical', 'education': 'culture', 'religion': 'culture', 'historic': 'culture',
             'landmark': 'culture', 'arts_and_entertainment': 'culture', 'park_like': 'outdoors',
             'sport_and_leisure': 'outdoors', 'lodging': 'lodging', 'motorist': 'motorist'}.get(name, 'other')
    return PLACE_RGB[group]

  def _places(self, scene, rect, view) -> None:
    """Pins for the map's named places (coloured by kind, with the name), bus stop signs and rail crossbucks, far
    to near, each label kept clear of the ones already drawn."""
    places = self._place_list(view)
    if not places:
      return
    a = self.opacity * self._map_vis
    font = self._font_size(rect)
    boxes: list[tuple[float, float, float, float]] = []
    for x, y, kind, cls, label in places:  # nearest first: the nearest label wins any overlap
      foot = bem.car_to_widget(np.array([[x, y, 0.0]]), rect, view=view)[0]
      px = float(np.clip(PLACE_SIGN_M / float(bem.meters_per_pixel(x, view)), 0.55 * font, 1.2 * font))
      post = 1.1 * px
      cx, cy = float(foot[0]), float(foot[1]) - post - px / 2
      if not (rect.x + px < cx < rect.x + rect.width - px) or cy - px < rect.y:
        continue
      fade = a * float(np.clip((view.x_max - x) / 25.0, 0.0, 1.0))
      if not self.panel and kind not in (_scenery.BUS_STOP, _scenery.RAIL_CROSSING):
        lateral = abs(cx - rect.x - rect.width * 0.5) / rect.width
        fade *= max(0.0, min(1.0, (lateral - 0.18) / 0.08))
      if fade <= 0.02:
        continue
      rl.draw_rectangle(int(cx) - 1, int(cy + px / 2), 2, int(post), _color((176, 182, 192), 200 * fade))
      centre = rl.Vector2(cx, cy)
      if kind == _scenery.BUS_STOP:
        box = rl.Rectangle(cx - px * 0.45, cy - px * 0.5, px * 0.9, px)
        rl.draw_rectangle_rounded(box, 0.3, 6, _color(BUS_STOP_RGB, 245 * fade))
        size = px * 0.42
        w, h = self.text.measure("BUS", size)
        self.text.draw("BUS", size, round(cx - w / 2), round(cy - h / 2), _color((255, 255, 255), 255 * fade))
        continue
      if kind == _scenery.RAIL_CROSSING:
        r = px * 0.6
        for sx in (-1, 1):
          rl.draw_line_ex(rl.Vector2(cx - r, cy - sx * r * 0.45), rl.Vector2(cx + r, cy + sx * r * 0.45), px * 0.22,
                          _color((240, 240, 240), 255 * fade))
        continue
      rl.draw_circle_v(centre, px * 0.5, _color((24, 28, 36), 230 * fade))
      rl.draw_circle_v(centre, px * 0.4, _color(self._place_rgb(cls), 255 * fade))
      rl.draw_circle_v(centre, px * 0.14, _color((255, 255, 255), 240 * fade))
      text = label if len(label) <= PLACE_LABEL_CHARS else label[:PLACE_LABEL_CHARS - 3].rstrip() + "..."
      if not text:
        continue
      size = font * SUBLABEL_SCALE
      w, h = self.text.measure(text, size)
      bx, by = cx - w / 2, cy - px * 0.5 - h - 2
      box = (bx - 3, by - 2, bx + w + 3, by + h + 2)
      if any(box[0] < o[2] and o[0] < box[2] and box[1] < o[3] and o[1] < box[3] for o in boxes):
        continue
      boxes.append(box)
      self._outlined(text, size, bx, by, (226, 230, 236))

  @staticmethod
  def _post(rect, view, x, y, signal, font, alpha):
    height = 5.6 if signal else 2.2
    base, head = bem.car_to_widget(np.array([[x, y, 0.0], [x, y, height]]), rect, view=view)
    cx, cy = map(float, head)
    px = float(np.clip(CONTROL_SIGN_M / float(bem.meters_per_pixel(x, view)), 0.8 * font, 1.6 * font))
    if cy - px * 0.65 < rect.y or not rect.x < cx < rect.x + rect.width:
      return None
    # Only the signal head was measured. A guessed support can land in a traffic lane.
    if not signal:
      color = _color((185, 193, 205), 230 * alpha)
      bx, by = map(float, base)
      thick = max(2, round(px * 0.09))
      rl.draw_rectangle(round(bx) - thick // 2, round(cy), thick, max(1, round(by - cy)), color)
    return cx, cy, px

  def _stop_face(self, cx, cy, px, alpha):
    centre = rl.Vector2(cx, cy)
    for radius, rgb in ((px * 0.5, (229, 231, 234)), (px * 0.43, STOP_SIGN_RED)):
      a, b = radius * 0.924, radius * 0.383
      points = [rl.Vector2(cx + x, cy + y) for x, y in ((a, b), (a, -b), (b, -a), (-b, -a), (-a, -b), (-a, b), (-b, a), (b, a))]
      color = _color(rgb, 255 * alpha)
      for i, point in enumerate(points):
        rl.draw_triangle(centre, points[i - 1], point, color)
    if px >= 22:
      size = px * 0.3
      w, h = self.text.measure("STOP", size)
      self.text.draw("STOP", size, round(cx - w / 2), round(cy - h / 2), _color((255, 255, 255), 255 * alpha))

  def _traffic_controls(self, scene, rect, view) -> None:
    """Only draw yield signs from the map, including when the detector is offline."""
    from openpilot.starpilot.navigation.building_tiles import YIELD_SIGN
    a = self.opacity * self._map_vis
    font = self._font_size(rect)
    for cls, x, y, _ in reversed(self._control_places(scene, view)):
      if cls != YIELD_SIGN or x > view.x_max:
        continue
      if abs(y - self._lateral_at(scene, x)) < 2.0:
        y = self._lateral_at(scene, x) + 3.5
      marker = self._post(rect, view, x, y, False, font, a)
      if marker is None:
        continue
      cx, cy, px = marker
      r = px * 0.6
      top, left, right = (cx - r, cy - r * 0.5), (cx + r, cy - r * 0.5), (cx, cy + r * 0.9)
      rl.draw_triangle(rl.Vector2(*left), rl.Vector2(*top), rl.Vector2(*right), _color(YIELD_RED, 255 * a))
      k, mid = 0.55, (cx, cy - r * 0.03)
      inner = [rl.Vector2(mid[0] + (p[0] - mid[0]) * k, mid[1] + (p[1] - mid[1]) * k) for p in (left, top, right)]
      rl.draw_triangle(*inner, _color((255, 255, 255), 255 * a))

  # ---- detected objects -------------------------------------------------------------------------

  @staticmethod
  def _divided_exit(segments, shift, turn):
    """Find two long, adjacent carriageways sharing a junction, in the tile drawing frame."""
    if len(segments) < 2:
      return None
    c, s = math.cos(turn), math.sin(turn)
    pair = segments @ np.array([[c, s], [-s, c]]) + [0., shift]
    pair = pair[np.abs(pair[:, 0, 0] - pair[:, 1, 0]) > 65.]
    lines = []
    for (x, y), (u, v) in pair.tolist():
      if u < x:
        x, y, u, v = u, v, x, y
      if x > 6. or u < 40.:
        continue
      slope = (v - y) / (u - x)
      if abs(slope) < 1.15:
        lines.append((y - slope * x, slope, x, u))
    matches = []
    for near, angle, start, end in lines:
      if abs(near) > 5.:
        continue
      for far, slope, lo, hi in lines:
        if not 10. <= (near - far) / math.hypot(1., angle) <= 16. or abs(angle - slope) > .045:
          continue
        # Do not join two unrelated streets. Both roads must begin on
        # the same cross street and remain separated down their length.
        if abs(start + angle * (near + angle * start) - lo - angle * (far + slope * lo)) > 9.:
          continue
        if not 9.5 < (near - far + (angle - slope) * 60.) / math.hypot(1., angle) < 18.:
          continue
        matches.append((near, angle, far, slope, max(start, lo) + 7., min(end, hi) - 7.))
    return matches[0] if len(matches) == 1 else None

  def _median_ops(self, x_max):
    """Edge the existing map gap. Leave the junction open and the travel surfaces unchanged."""
    if self._divider is None:
      return []
    near, angle, far, slope, lo, hi = self._divider
    start, end = max(-5., lo), min(x_max, hi)
    if end - start < 6.:
      return []
    x = np.array([start, start + .35, start + 1., end - 1., end - .35, end])
    taper = np.minimum(1., np.sqrt(np.clip(np.minimum(x - lo, hi - x), 0., 1.)))
    top = near + x * angle - 3.8 * math.hypot(1., angle)
    bottom = far + x * slope + 3.8 * math.hypot(1., slope)
    centre = .5 * (top + bottom)
    half = np.clip(.5 * (top - bottom), 0., 2.3) * taper
    strength = min(1., max(0., (1.15 - abs(angle)) * 3.)) * self.opacity * self._map_vis
    def band(w, color):
      strip = np.stack((np.column_stack((x, centre - w)), np.column_stack((x, centre + w))), axis=1)
      return _strip(strip.reshape(-1, 2), _rgba(color, 255. * strength))
    return [band(half, (104, 107, 116)), band(np.maximum(0., half - .22), (42, 46, 50))]

  @staticmethod
  def _cross_street(o, roads, pose):
    """Intersect a moving car's bearing with a unique transverse street in the drawing frame."""
    if not (abs(o.crossing) == 1. and 4. < abs(o.vy) < 23. and o.score >= .55
            and 15. < o.x < 80. and abs(o.vx) < 3. and o.vy * o.crossing > 0.):
      return pose
    ray = o.y / o.x
    if abs(ray) > 1.8:
      return pose
    matches = []
    for (x, y), (u, v) in roads:
      if abs(v - y) < 15. or abs(x - u) > .32 * abs(v - y):
        continue
      slope = (u - x) / (v - y)
      # Right hand traffic. Leave room for both curbs and avoid extrapolating through a T.
      intercept = x - slope * y - o.crossing * 1.35 * math.hypot(1., slope)
      depth = intercept / (1. - slope * ray)
      if (abs(depth - o.x) < min(14., .26 * o.x) and
          min(y, v) - 2. < depth * ray < max(y, v) + 2.):
        matches.append((depth, depth * ray, math.atan2(o.crossing, slope * o.crossing)))
    if not matches or any(abs(p[0] - matches[0][0]) > 2. for p in matches):
      return pose
    return min(matches, key=lambda p: abs(p[0] - o.x))

  def _opposite_pose(self, o, x, y, heading):
    """Use a supported group across a mapped median during the exit from a turn."""
    if (self._divider is None or o.side or o.crossing or o.ray is None or o.score < .56 or o.unseen > .55
        or not 1. < x < 90. or o.vx > 4. or abs(o.vy) > 4.):
      return x, y, heading
    near, angle, far, slope, lo, hi = self._divider
    if abs(angle) > .35 or not lo < x < hi or y > -5. or o.ray > -.12:
      return x, y, heading
    offset = y - (far + slope * x)
    if not -3.4 < offset < 5. + .075 * x:
      return x, y, heading
    # A single parked vehicle on the far shoulder is insufficient.
    group = any(p.cls == VEHICLE and p.track_id != o.track_id and p.score >= .6 and p.unseen < .36
                and not p.side and not p.crossing and p.vx < 3. and 5. < abs(o.x - p.x) < 38.
                and p.y < -5. and abs(p.y - y - slope * (p.x - x)) < 5. for p in self.objects.shown)
    if not group and math.cos(heading) > -.90 and o.vx > -3.:
      return x, y, heading
    # Depth already incorporates the angular range correction. Do not
    # apply it a second time. Bound corrections in road coordinates.
    now = self.clock()
    along = x * math.hypot(1., slope)
    stamp, old = self._display_ranges.get(o.track_id, (now, along))
    if 0. < now - stamp <= .25 and abs(along - old) < 10.:
      along = min(along, old)
      x = along / math.hypot(1., slope)
    self._display_ranges[o.track_id] = now, along
    edge = max(-1.9, min(1.9, offset))
    return x, far + slope * x + edge, math.atan(slope) + math.pi

  def _flow_supported(self, obj, segments):
    """Resolve a new ambiguous nose from established oncoming traffic on a divided road."""
    if (obj.track_id in self._lead_cars or obj.vx > 4. or obj.unseen > .25 or obj.score < .7 or
        not 20. < obj.x < 65. or abs(obj.y) < 5. or obj.side or obj.crossing):
      return False
    for (x0, y0), (x1, y1) in segments:
      if abs(x1 - x0) < 1. or (obj.x - x0) * (obj.x - x1) > 0.:
        continue
      slope = (y1 - y0) / (x1 - x0)
      centre = y0 + slope * (obj.x - x0)
      # A bad size estimate changes both components along the same camera ray.
      # Remove that radial term. A parked car has no independent angular motion.
      ray = obj.y / obj.x
      if abs(slope - ray) < 0.10 or (obj.vy - ray * obj.vx) / (slope - ray) > -3.:
        continue
      if (abs(slope) > 0.30 or abs(centre - obj.y) > 4.4 or abs(centre) < 7.
          or not any(p.cls == VEHICLE and p.track_id != obj.track_id and p.vx < -5. and abs(p.vy - slope * p.vx) < 3.
                     and p.score > .7 and p.unseen < .25 and 5. < obj.x - p.x < 40.
                     and abs(p.y - centre - slope * (p.x - obj.x)) < 4. for p in self.objects.shown)):
        continue
      for (a, b), (c, d) in segments:
        if abs(c - a) < 1. or (obj.x - a) * (obj.x - c) > 0.:
          continue
        dy = (d - b) / (c - a)
        y = b + dy * (obj.x - a)
        if abs(y) < 4. and 8. < abs(y - centre) < 22. and abs(dy - slope) < .08:
          return True
    return False

  def _parallel_range(self, obj, x, y, heading, segments, *, supported=False):
    """Refine uncertain monocular range along the bearing. Never change lanes or turn a track from map data."""
    if len(segments) == 0 or (obj.vx >= -2.8 and not supported) or abs(y) < 4. or obj.score < 0.65 or not 6. < x < 65.:
      return 1.
    roads = []
    for (x0, y0), (x1, y1) in segments:
      if (x0 - x) * (x1 - x) > 0. or abs(x1 - x0) < 1.:
        continue
      slope = (y1 - y0) / (x1 - x0)
      if abs(slope) <= 0.35:
        roads.append((y0 + slope * (x - x0), slope))
    if len(roads) < 2:
      return 1.
    centre, slope = min(roads, key=lambda p: abs(p[0] - y))
    if (abs(centre - y) > 5. or y * centre <= 0. or
        math.cos(heading - math.atan(slope)) > -0.95):
      return 1.
    if not any(abs(a) < 4. and 8. < abs(a - centre) < 22. and abs(b - slope) < 0.08 for a, b in roads):
      return 1.
    # Adjust only the range when a ray can intersect this road. Reject nearly
    # parallel rays and projections that would cross the camera centreline.
    gap = abs(centre - y)
    leverage = y - slope * x
    if y * leverage <= 0. or abs(leverage) < 3. or gap < 1.6:
      return 1.
    weight = min(1., (5. - gap) / 0.8, max(0., (x - 6.) / 5.))
    limit = 0.26 if abs(y) < abs(centre) else -0.14
    return 1. + weight * math.copysign(min(abs(limit), 0.88 * (gap - 1.55) / abs(leverage)), limit)

  def _turn_pass(self, o, x, y, heading, now, speed):
    """Keep a passing vehicle on its measured line through a turn while its box expands."""
    if (self._street_fit is None or not self._map_locked or self._map_vis < .90 or o.ray is None or
        o.vx >= -3. or abs(o.vy) < 2. or o.unseen >= .3 or o.score < .75 or not 5. < x < 24.):
      return x, y, heading
    street, intercept = self._street_fit
    c, s = math.cos(street), math.sin(street)
    offset = (intercept + self._map_shift[0]) * c
    distance = c * y - s * x - offset
    if (abs(distance) > 4. or math.cos(heading - street) > -.86 or
        abs(o.vy * c - o.vx * s) > 4. or o.vx * c + o.vy * s > -5.):
      return x, y, heading
    stamp, previous, old_x, old_y, theta = self._turn_offsets.get(o.track_id, (now, distance, x, y, street))
    dt = max(0., now - stamp)
    track = previous + (distance - previous) * (1. - math.exp(-dt / .6))
    # Measure the line from this vehicle. Never choose a lane by sign.
    bearing = y / x
    if abs(o.ray) < .6 and dt and (o.ray - bearing) * s < 0.:
      bearing += .65 * max(-.1, min(.1, o.ray - bearing))
    denom = c * bearing - s
    if abs(denom) < .25:
      return x, y, heading
    near = max(0., min(1., (x - 5.) / 2.))
    shift = max(-1.5, min(1.5, (track + offset) / denom - x))
    close = min(1., 1.2 * abs(denom))
    cx = x + shift * near * close
    if dt > 0. and abs(theta - street) < .15:
      # Rotate the previous position into the new view before applying
      # relative velocity. Bound corrections to the observed range.
      yaw = theta - street
      predicted = old_x * math.cos(yaw) + old_y * math.sin(yaw) + (o.vx - speed) * dt
      limit = 2.5 * dt
      cx = max(x - 1.5, min(old_x, predicted + max(-limit, min(limit, cx - predicted))))
    cy = y + near * max(-1.5, min(1.5, (track + offset + s * cx) / c - y))
    self._turn_offsets[o.track_id] = now, track, cx, cy, street
    heading += near * .85 * math.remainder(street + math.pi - heading, math.tau)
    return cx, cy, heading

  def _beyond_street(self, x, y):
    """Return the driveway axis only if the track is clearly beyond a mapped street."""
    if len(self._map_segments) < 2:
      return None
    shift, turn = self._map_shift
    c, s = math.cos(turn), math.sin(turn)
    point = np.array([x * c + (y - shift) * s, (y - shift) * c - x * s])
    a, b = self._map_segments.transpose(1, 0, 2)
    d = b - a
    t = np.sum((point - a) * d, axis=1) / np.maximum(.01, np.sum(d * d, axis=1))
    delta = point - a - d * np.clip(t, 0., 1.)[:, None]
    d2 = np.sum(delta * delta, axis=1)
    i = d2.argmin()
    if not (7. < math.sqrt(d2[i]) < 19. and 0. < t[i] < 1.):
      return None
    u, v = delta[i]
    theta = math.atan2(v, u) + turn
    if abs(theta) > .68 or x - math.sqrt(d2[i]) * math.cos(theta) < 4.:
      return None
    return theta

  def _driveway_pose(self, o, now, x, y, heading):
    """Remember cars beyond the road in tile coordinates through the turn."""
    key = o.track_id
    if (not self._map_locked or self._map_vis < .9 or not self._map_placed or self.gpu_render or
        o.score < .65 or o.ray is None or o.unseen > .6 or abs(o.vy) > 2. or abs(o.vx) > 4.5):
      self._driveways.pop(key, None)
      return None
    prev = self._driveways.get(key)
    if prev:
      _, first, anchor, px, py, yaw = prev
      pose = next((p for a, p in self._map_placed if a is anchor), None)
      if pose is None:
        self._driveways.pop(key)
        return None
    else:
      if not (14. < x < 65. and o.unseen < .32 and not o.moving and abs(o.vx) < 1.8 and abs(o.vy) < 1.):
        return None
      axis = self._beyond_street(x, y)
      if axis is None:
        return None
      anchor, pose = self._map_placed[0]
    n, e, b = pose
    lateral, turn = self._map_shift
    angle = b - turn
    c, s = math.cos(angle), math.sin(angle)
    if prev:
      dt = now - prev[0]
      cx = c * (px - n) + s * (py - e)
      dx = x + LEAD_LENGTH * .5 - cx
      # Vehicle range is to the bumper. The corrected lateral measurement
      # already includes most of the centre offset for a complete silhouette.
      cy = c * (py - e) - s * (px - n) + lateral
      ray = o.ray * x / (x + 2.) if x > 0. else 0.
      dy = ray * cx - cy
      if abs(dy) > 5. or abs(dx) > max(6., .16 * x) or (o.moving and abs(dy) > 3. and abs(dx) > 2.5):
        self._driveways.pop(key)
        return None
      # Limit drift between GPS fixes, while respecting the current camera ray.
      weight = -math.expm1(-dt / .85)
      limit = .35 + 1.3 * max(0., 1. - (now - first) / 2.)
      dx = max(-limit * dt, min(limit * dt, dx * weight))
      # Correct angular disagreement at the closest point on the ray.
      # Avoid pushing a stationary vehicle along its driveway.
      err = (dy + ray * dx) / (1. + ray * ray)
      # Reject sub-pixel jitter. Let stronger angular evidence catch up as
      # the vehicle moves towards the edge of the lens.
      rate = .55 + 1.8 * min(1., abs(err) / 1.5)
      dy = max(-rate * dt, min(rate * dt, err * -math.expm1(-dt / .21)))
      dx -= ray * dy
      px += c * dx - s * dy
      py += s * dx + c * dy
    else:
      dt = 0.
      first = now - o.unseen
      x += LEAD_LENGTH * .5
      y += max(-1., min(1., o.ray * (x - 2.) - y))
      px, py = n + c * x - s * (y - lateral), e + s * x + c * (y - lateral)
      yaw = angle + axis + (math.pi if math.cos(heading - axis) < 0. else 0.)
    self._driveways[key] = now, first, anchor, px, py, yaw
    if now - o.unseen - first < .18:
      return None
    # Ease out the old road tangent rather than snapping on confirmation.
    target = math.remainder(yaw - angle, math.tau)
    previous = self._vehicle_history.get(key)
    if previous and 0. < dt <= .25:
      heading = previous[2]
    heading += max(-1.5 * dt, min(1.5 * dt, math.remainder(target - heading, math.tau)))
    cx = c * (px - n) + s * (py - e)
    cy = c * (py - e) - s * (px - n) + lateral
    return cx, cy, heading

  def _curb_measurement(self, o, x, y):
    """A car tucked against a measured curb should agree with its camera bearing."""
    scene = self.scene
    if not (self._street_span is not None and scene.valid and len(scene.edges) == 2 and len(scene.edge_stds) == 2 and
            all(0. <= v < 1. for v in scene.edge_stds) and 5. < x < 52. and abs(y) > 1.8):
      return x, y
    edge = float(np.interp(x, scene.grid, scene.edges[int(y > 0.)]))
    curb = edge - math.copysign(LEAD_WIDTH * .5 + .15, y)
    if not (math.isfinite(curb) and curb * y > 0. and 1.9 < abs(curb) < 6. and abs(curb - y) < 1.4):
      return x, y
    # An edge can follow an obstacle. Support an outward correction only.
    y += math.copysign(min(.75, max(0., abs(curb) - abs(y))), y)
    if o.ray and .035 < abs(o.ray) < .3 and o.ray * y > 0. and o.unseen < .3:
      # A weak perspective cue: bound the correction, taper it off close in.
      x += min(.14 * x, max(0., y / o.ray - x)) * min(1., max(0., (x - 18.) / 18.))
    return x, y

  def _curb_pose(self, o, now, speed, pose):
    """Use ego travel to pass a stationary car when its silhouette leaves the lens."""
    key = o.track_id
    prev = self._curb_cars.get(key)
    if (not key or o.crossing or o.side or not self._map_placed or not self._map_locked or not 3. < speed < 14.
        or key in self._driveways or abs(o.vy) > 2. or abs(o.vx) > 6. or math.cos(pose[2]) < .96):
      self._curb_cars.pop(key, None)
      return pose
    bearing = self._map_placed[0][1][2]
    x, y, h = pose
    if prev is None:
      if (o.score >= .75 and not o.moving and o.unseen < .24 and 9. < x < 52. and 1.9 < abs(o.y) < 6.
          and abs(o.vx) < 1.8 and abs(o.vy) < 1.):
        x, y = self._curb_measurement(o, x, y)
        self._curb_cars[key] = now, now, now, bearing, x, y, h
        return x, y, h
      return pose
    stamp, since, quiet, last, px, py, ph = prev
    dt, yaw = now - stamp, math.remainder(bearing - last, math.tau)
    if not (0. < dt <= .25 and abs(yaw) <= .16 * dt and py * o.y > 0.):
      self._curb_cars.pop(key)
      return pose
    c, s = math.cos(yaw), math.sin(yaw)
    px -= speed * dt
    px, py = px * c + py * s, py * c - px * s
    ph -= yaw
    # Once the bumper reaches the edge, a clipped box can only locate the
    # visible end. Repeated estimates of that end must not pull the car back.
    clipped = px - LEAD_LENGTH / 2 < 1.65 * abs(py) and now - since > .55
    if not o.moving:
      quiet = now
    if not clipped:
      x, y = self._curb_measurement(o, x, y)
    if (not clipped and (abs(px - x) > 5.5 or abs(py - y) > 2. or now - quiet > .58)
        or (clipped and o.unseen < .23 and x > 8. and x > px + 3.)):
      self._curb_cars.pop(key)
      return pose
    if not clipped:
      dx, dy = x - px, y - py
      rate = min(-math.expm1(-dt / .78), 1.1 * dt / max(.01, math.hypot(dx, dy)))
      px, py = px + rate * dx, py + rate * dy
      ph += min(.25 * dt, max(-.25 * dt, math.remainder(h - ph, math.tau)))
    self._curb_cars[key] = now, since, quiet, bearing, px, py, ph
    return px, py, ph

  @staticmethod
  def _street_end(roads, limit=75.):
    """Unique end of our street with both transverse arms and no road continuing ahead."""
    ends = []
    for (x, y), (u, v) in roads:
      if x > u:
        x, y, u, v = u, v, x, y
      if x > 0. or not 6. < u < limit or abs(v) > 4. or abs(y - v) > .22 * (u - x):
        continue
      left = right = continuation = False
      for (a, b), (c, d) in roads:
        if abs(c - a) < .32 * abs(d - b):
          if min(b, d) - 2. <= v <= max(b, d) + 2. and abs(a + (v - b) * (c - a) / (d - b) - u) < 2.:
            left |= min(b, d) < v - 7.
            right |= max(b, d) > v + 7.
        elif max(a, c) > u + 4. and min(a, c) < u + 3. and min(b, d) < v + 5. and max(b, d) > v - 5.:
          continuation = True
      if left and right and not continuation:
        ends.append(u)
    return ends[0] if len(ends) == 1 else None

  def _end_poses(self, now):
    """Link reacquired driveway cars beyond a T by bearing. Never produce an unobserved car."""
    if (not self._map_locked or self._map_vis < .9 or self.gpu_render or not self._map_placed or
        len(self._map_segments) < 2 or not self.objects.shown):
      self._end_cars.clear()
      return {}
    shift, turn = self._map_shift
    c, s = math.cos(turn), math.sin(turn)
    end = self._street_end((self._map_segments @ np.array([[c, s], [-s, c]]) + [0., shift]).tolist())
    self._end_distance = end
    if end is None:
      self._end_cars.clear()
      return {}
    self._end_cars = {k: p for k, p in self._end_cars.items() if 0. <= now - p[0] <= .65}
    used, poses = set(), {}
    for o in sorted(self.objects.shown, key=lambda p: (p.unseen, -p.score)):
      if (o.cls != VEHICLE or not o.track_id or o.track_id in self._lead_cars or o.crossing or o.side
          or o.score < .58 or abs(o.vy) > 1.7 or abs(o.vx) > 11. or abs(o.y) > 16. or o.x < 15.):
        continue
      x = o.x + LEAD_LENGTH * .5
      depth = x - end
      key = o.track_id
      if not (3. if key in self._end_cars else 5.5) < depth < 21.:
        continue
      ray = o.y / x
      # Occlusions often create a new identifier and a second range on
      # the same camera ray. Only accept a single plausible continuation.
      matches = [k for k, (_, d, y, _) in self._end_cars.items() if abs(ray * (end + d) - y) < 1.25]
      if len(matches) > 1:
        continue
      if matches and matches[0] in used:
        if o.unseen >= .2:
          poses[key] = None
        continue
      old = matches[0] if matches else key
      if old in used:
        continue
      if old in self._end_cars:
        at, d, y, heading = self._end_cars[old]
        if abs(ray * (end + d) - y) > 2.:
          continue
        dt = now - at
        if old != key:
          self._end_cars.pop(old)
          if old in self._car_visibility:
            self._car_visibility[key] = self._car_visibility.pop(old)
          if old in self._parking_visibility:
            self._parking_visibility[key] = self._parking_visibility.pop(old)
        if o.unseen < .21:
          weight = -math.expm1(-dt / .75)
          d += max(-2. * dt, min(2. * dt, weight * (depth - d)))
          y += max(-1.5 * dt, min(1.5 * dt, (ray * (end + d) - y) * weight))
      elif o.unseen < .21 and depth >= 7. and abs(o.vx) < 6. and key not in self._vehicle_history:
        d, y, heading = depth, o.y, 0.
      else:
        continue
      used.add(key)
      self._end_cars[key] = now, d, y, heading
      # Hand the same pose to the existing tile anchor before the turn.
      # Otherwise the road ending leaves the forward view mid-manoeuvre.
      axis = self._beyond_street(end + d, y)
      if axis is not None and end + d < 36.:
        anchor, (n, e, b) = self._map_placed[0]
        angle = b - turn
        ca, sa = math.cos(angle), math.sin(angle)
        px = n + ca * (end + d) - sa * (y - shift)
        py = e + sa * (end + d) + ca * (y - shift)
        first = self._driveways[key][1] if key in self._driveways else now
        self._driveways[key] = now, first, anchor, px, py, angle + axis
        heading = axis
      poses[key] = (end + d, y, heading)
    return poses

  def _parking_alpha(self, o, now, x, y, heading, speed):
    """Ease in nearby parked cars. Never apply a distance cutoff to a lead or a crossing."""
    key = o.track_id
    if (not key or o.crossing or key in self._lead_cars or speed >= 15. or self.gpu_render or
        not self._map_locked or self._map_vis < .9 or x < 20.):
      return 1.
    end = self._end_distance
    beyond = end is not None and x > end + 4. and abs(y) < 18.
    weak = end is not None and x > .60 * end and o.score < .65 and abs(y) < 9.
    parked = key in self._profiles or key in self._driveways or key in self._end_cars or key in self._curb_cars
    if not parked and (self._divider is not None or math.cos(heading) < -.7):
      return 1.
    last, old, since, sign, prior = self._parking_visibility.get(key, (now, None, now, 0, None))
    # Limit new candidates to the measured street. A car outside it can
    # be on a cross street. Leave it alone without specific parking evidence.
    roadside = self._street_span is not None and abs(y) < self._street_span * .5 + 1.5
    uncertain = (self._street_span is not None or self._exit_width is not None) and o.score < .55 and abs(o.vy) < 1. and abs(o.vx) < 6.
    candidate = parked or beyond or weak or uncertain or (roadside and (abs(y) > 1.75 or o.score < .65))
    if old is None and not candidate:
      return 1.
    # Require sustained movement across camera observations. Never let a
    # flickering score interrupt a vehicle already travelling alongside us.
    observed = now - o.unseen
    motion = o.moving and abs(o.vx) > 3. and (o.score > .65 or abs(o.vx) > 10.)
    direction = (1 if o.vx > 0. else -1) if motion else 0
    if not direction or direction != sign:
      since = observed
    travelling = direction and observed - since >= .38 and not parked and not beyond
    if old is None and not parked and not beyond and motion and abs(o.vx) > 10.:
      return 1.
    distance = math.hypot(x, y)
    if weak:
      distance = max(distance, end + 6.)
    # Let the car come closer immediately. Ignore small excursions back
    # across the fade until range actually increases by more than a metre.
    if prior is not None:
      distance = min(distance, max(prior, distance - 1.5))
    t = min(1., max(0., (45. - distance) / 10.))
    level = t * t * (3. - 2. * t)
    if travelling or (not candidate and roadside and abs(y) < 1.4):
      level = 1.
    if old is not None:
      level = max(old - 1.8 * (now - last), min(level, old + 2.2 * (now - last)))
    self._parking_visibility[key] = now, level, since, direction, distance
    return level

  def _vehicle_opacity(self, o, now):
    """Accumulate evidence from separate observations, not renderer frames."""
    key = o.track_id
    if not key or o.crossing or (o.moving and o.x < 16. and (o.score >= .55 or abs(o.y) < 7.)):
      return o.alpha
    observed = now - o.unseen
    start, last, old = self._car_visibility.get(key, (observed, now, None))
    age = max(0., observed - start)
    weak_exit = (o.score < .55 and (o.x > 16. or abs(o.y) > 7.) and self._map_locked and not self.gpu_render and
                 now < getattr(self, '_turn_hold_until', -math.inf) + 2.)
    uncertain = o.x > 32. or abs(o.y) > 6. or weak_exit
    if weak_exit or (uncertain and not (o.score >= .8 or o.vx < -5. and abs(o.y) < 6.)):
      # Two-box flashes in the distance should never reach full brightness.
      duration = .4 if o.score >= .66 else .75
      level = min(1., (.08 + age) / duration)
      ramp = level * level * (3. - 2. * level)
    else:
      ramp = 1. if o.score > .82 and o.x < 22. else min(1., .23 + (now - start) * 3.5)
    if uncertain:
      ramp *= max(.1, 1. - max(0., o.unseen - .26) * 2.5)
    level = min(o.alpha, ramp)
    if old is not None and 0. < now - last < .25 and uncertain and o.x > 15.:
      rate = 4. if o.score >= .78 else 2.3
      level = max(old - 3.5 * (now - last), min(level, old + rate * (now - last)))
      level = min(o.alpha, level)
    self._car_visibility[key] = start, now, level
    return level

  def _reconnect_profiles(self, now):
    """A new track may recover a recent driveway pose, but never produce a car on its own."""
    if not self._profiles or not self._map_locked or self._map_vis < .9 or not self._map_placed:
      return
    visible = {o.track_id for o in self.objects.shown}
    shift, turn = self._map_shift
    choices = []
    for key, (at, quiet, anchor, px, py, yaw) in self._profiles.items():
      if key in visible or now - quiet > .8 or not 0. < now - at <= .65:
        continue
      pose = next((p for a, p in self._map_placed if a is anchor), None)
      if pose is None:
        continue
      n, e, b = pose
      c, s = math.cos(b - turn), math.sin(b - turn)
      x, y = c * (px - n) + s * (py - e), c * (py - e) - s * (px - n) + shift
      if x < 10.:
        continue
      for o in self.objects.shown:
        if (o.cls != VEHICLE or o.track_id in self._profiles or o.track_id in self._lead_cars or
            not o.track_id or o.crossing or o.moving or o.unseen > .2 or o.score < .55 or abs(o.y) < 7.):
          continue
        if abs(o.x - x) < min(6., .12 * x) and abs(o.y - y) < 2. and abs(o.y - y * o.x / x) < 1.1:
          choices.append((key, o.track_id))
    for old, new in choices:
      if sum(a == old or b == new for a, b in choices) != 1:
        continue
      self._profiles[new] = (now, *self._profiles.pop(old)[1:])
      if old in self._car_visibility:
        self._car_visibility[new] = self._car_visibility.pop(old)
      if old in self._parking_visibility:
        self._parking_visibility[new] = self._parking_visibility.pop(old)

  def _profile_pose(self, o, now, speed):
    """Resolve a parked vehicle beside a straight street in the same frame as its driveway."""
    key = o.track_id
    held = self._profiles.get(key)
    if held is not None and now - held[0] > .26:
      # Resolve the new observation in this frame. Returning the generic
      # forward pose for one tick would introduce a quarter-turn flash.
      self._profiles.pop(key)
      self._car_visibility.pop(key, None)
      self._vehicle_history.pop(key, None)
      held = None
    # During a turn, lateral offset from the camera can be almost zero
    # for a car well inside a driveway beside the street we are entering.
    exiting = (self._divider is None and 1.5 < speed < 12. and not self.gpu_render and
               now < getattr(self, '_turn_hold_until', -math.inf) + 4.5 and key not in self._lead_cars)
    outside = False
    if self._divider is not None:
      near, angle, far, slope, lo, hi = self._divider
      outside = (lo < o.x < hi and abs(angle) < .28 and
                 (o.y > near + angle * o.x + 8. or o.y < far + slope * o.x - 8.))
    if (not self._map_locked or self._map_vis < .9 or not self._map_placed or o.crossing or
        not key or o.unseen > .65 or (not exiting and abs(o.y) < 6.) or abs(o.vy) > (5. if outside else 3.5) or
        (not ((outside or exiting) and held) and abs(o.vx) > (12. if outside or held or exiting else 6.))):
      self._profiles.pop(key, None)
      return None
    shift, turn = self._map_shift
    if held is None:
      # Establish orientation at low opacity. On a turn, map separation
      # is more reliable than speed estimated from changing box size.
      if (not 1.5 < speed < (19. if outside else 13.) or (o.moving and not (outside or exiting)) or o.unseen > .23 or not 10. < o.x < 80. or
          not (0. if exiting else 7.) < abs(o.y) < (29. if self._divider is not None else 20.) or not len(self._map_segments) or
          (key in self._vehicle_history and (not exiting or self._car_visibility.get(key, (0., 0., 0.))[2] > .24)) or key in self._driveways):
        return None
      c, s = math.cos(turn), math.sin(turn)
      point = [o.x * c + (o.y - shift) * s, (o.y - shift) * c - o.x * s]
      a, b = self._map_segments.transpose(1, 0, 2)
      d = b - a
      fraction = np.sum((point - a) * d, axis=1) / np.maximum(.01, np.sum(d * d, axis=1))
      delta = point - a - d * np.clip(fraction, 0., 1.)[:, None]
      d2 = np.sum(delta * delta, axis=1)
      i = d2.argmin()
      if not (8. ** 2 < d2[i] < (19. if outside or exiting else 17.) ** 2 and 0. < fraction[i] < 1.):
        return None
      road = math.remainder(math.atan2(d[i, 1], d[i, 0]) + turn, math.pi)
      if abs(road) > (.62 if exiting else .36):
        return None
      # Only use the perpendicular parking prior on a single street.
      # Reject a road beyond a junction or another carriageway beside it.
      tang = d[i] / math.sqrt(d[i] @ d[i])
      normal = np.array([-tang[1], tang[0]])
      along = self._map_segments @ tang
      across = self._map_segments @ normal
      offset = across[i, 0]
      # Never apply the parking prior to the median or the other carriageway.
      if not outside and (abs(offset) > 6. or not along[i].min() - 4. < 0. < along[i].max() + 4.):
        return None
      start, end = sorted((0., float(point @ tang)))
      relevant = (along.max(1) > start - 6.) & (along.min(1) < end + 8.)
      nearby = (across.max(1) > offset - 22.) & (across.min(1) < offset + 22.)
      different = np.max(np.abs(across - offset), axis=1) > 5.
      if exiting:
        # The cross street behind us is expected. Reject any possible
        # crossing, junction or parallel road near the car itself.
        along_car = float(point @ tang)
        relevant = (along.max(1) > along_car - 9.) & (along.min(1) < along_car + 9.)
      if not outside and np.any(relevant & nearby & different):
        return None
      anchor, pose = self._map_placed[0]
    else:
      at, last_static, anchor, px, py, yaw = held
      pose = next((p for a, p in self._map_placed if a is anchor), None)
      if pose is None:
        self._car_visibility.pop(key, None)
        self._profiles.pop(key)
        return None
    n, e, b = pose
    angle = b - turn
    c, s = math.cos(angle), math.sin(angle)
    if held is None:
      px = n + c * o.x - s * (o.y - shift)
      py = e + s * o.x + c * (o.y - shift)
      yaw = angle + road + math.pi / 2
      last_static = now
    else:
      x = c * (px - n) + s * (py - e)
      y = c * (py - e) - s * (px - n) + shift
      # Side and end views have different range references. Treat a single
      # switch as noisy depth, never as an instantaneous quarter turn.
      dx, dy = o.x - x, o.y - y
      # Coast only as long as the underlying camera track is visible.
      # Extrapolated depth is not new evidence that a parked car moved.
      drift = o.moving and now - o.unseen - last_static > .60
      if o.unseen > .16 or (exiting and now - o.unseen <= at + 1e-3):
        dx = dy = 0.
      elif outside or exiting:
        # Outside the measured roadway, size noise mainly changes range.
        # Reject a new silhouette if both bearing and range disagree.
        error = abs(dy - dx * o.y / max(o.x, 1.))
        if abs(dx) > max(7., .24 * x) and error > 4.:
          self._car_visibility.pop(key, None)
          self._profiles.pop(key)
          return None
      elif ((drift and (abs(dy) > 2.8 or abs(o.vy) > 2.)) or abs(dx) > 8. + .15 * o.x or
            (abs(dy) > 2.5 and abs(dy - dx * o.y / max(o.x, 1.)) > 4.5)):
        self._profiles.pop(key)
        return None
      dt = max(0., now - at)
      weight = min(-math.expm1(-dt / 1.2), .40 * dt / max(.01, math.hypot(dx, dy)))
      px += weight * (c * dx - s * dy)
      py += weight * (s * dx + c * dy)
      if not o.moving:
        last_static = now - o.unseen
    self._profiles[key] = now, last_static, anchor, px, py, yaw
    return c * (px - n) + s * (py - e), c * (py - e) - s * (px - n) + shift, math.remainder(yaw - angle, math.tau)

  def _parking_rows(self, scene, now):
    """Identify tight rows beside a slow, unmarked aisle. Only adjust existing camera tracks."""
    speed = scene.v_ego
    if (not scene.valid or speed is None or not 0. <= speed < 5.5 or len(scene.edges) != 2 or
        len(scene.lane_probs) != 4 or not all(prob < .22 for prob in scene.lane_probs) or
        scene.path is None or not self.objects.shown):
      self._aisle, self._stalls = None, {}
      return {}
    left, right, path = [np.interp((4., 13.), scene.grid, a) for a in (*scene.edges, scene.path)]
    h = math.atan2(.15 * (path[1] - path[0]) + .425 * (left[1] + right[1] - left[0] - right[0]), 9.)
    if not (abs(h) < .45 and 6.5 < right[0] - left[0] < 14. and abs(right[1] - left[1] - right[0] + left[0]) < 1.5):
      self._aisle, self._stalls = None, {}
      return {}
    stamp, start, hit, theta = self._aisle or (now, now, -math.inf, h)
    dt = now - stamp
    if not 0. <= dt <= .3 or abs(theta - h) > .23:
      self._stalls = {}
      dt, start, hit, theta = 0., now, -math.inf, h
    theta += (h - theta) * -math.expm1(-dt / .14)
    c, s = math.cos(theta), math.sin(theta)
    rows = ([], [])
    confirmed = hit - start >= .18 and now - hit < 1.5
    for o in self.objects.shown:
      if (o.cls != VEHICLE or not o.track_id or o.track_id in self._lead_cars or o.crossing or o.side or
          abs(o.vy) > 1.9 or abs(o.vx) > 6. or ((o.moving or abs(o.vx) >= 3.) and o.score > .65) or
          (o.ray is None and o.track_id not in self._stalls)):
        continue
      u, v = c * o.x + s * o.y, c * o.y - s * o.x
      if (2.55 < abs(v) < 7.2 or o.track_id in self._stalls) and -5. < u < 24.:
        rows[int(v > 0)].append((o, u, v))
    fresh = [[(x, y) for o, x, y in row if not o.moving and abs(o.vx) <= 3. and x > 1. and o.alpha > .3 and o.unseen < .6] for row in rows]

    def close(a, b):
      return 1.75 < abs(a[0] - b[0]) < 4.65 and abs(a[1] - b[1]) < 1.35

    # Confirmation is measured on detections, not redraws of a single frame.
    sample = max((now - o.unseen for row in rows for o, x, _ in row if not o.moving and x > 1. and o.alpha > .3), default=-math.inf)
    if (min(map(len, fresh)) >= 2 and sum(map(len, fresh)) >= 5 and
        any(close(a, b) for group in fresh for i, a in enumerate(group) for b in group[:i])):
      if not confirmed and now - hit > .4:
        start = sample
      hit = sample
    elif confirmed and any(close(a, b) for group in fresh for i, a in enumerate(group) for b in group[:i]):
      hit = max(sample, hit)
    self._aisle = now, start, hit, theta
    active = hit - start >= .18 and now - hit <= 1.5
    poses, stalls = {}, {}
    for row, edge in zip(rows, (left, right), strict=True):
      centre = c * edge[0] - s * 4.
      for o, x, y in row:
        previous = self._stalls.get(o.track_id)
        if previous is None:
          if (not active or abs(y - centre) > 1.85 or
              not any(1.6 < abs(x - u) < 8. and abs(y - v) < 1.65 and not b.moving for b, u, v in row)):
            continue
          if o.moving and (o.score >= .65 or abs(y - centre) > 1.3):
            continue
        else:
          old_x, old_y = previous
          predicted = old_x - speed * c * dt
          if abs(x - predicted) > 5. or abs(y - old_y) > 1.9:
            continue
          x = predicted + max(-1.35 * dt, min(.65 * dt, x - predicted))
          y = old_y + max(-1.1 * dt, min(1.1 * dt, y - old_y))
        stalls[o.track_id] = x, y
        # Detector depth refers to the near corner. Move the centre into the row.
        x += LEAD_WIDTH * .5
        y += max(-1., min(1., .65 * (centre - y))) + math.copysign(.85, y)
        poses[o.track_id] = c * x - s * y, s * x + c * y, theta - math.copysign(math.pi / 2, y)
    self._stalls = stalls
    return poses

  @staticmethod
  def _row_overlap(a, b):
    """Test the two actual footprints when one car is parked across the aisle."""
    x, y, h = a
    dx, dy = b[0] - x, b[1] - y
    if abs(dx) > 5. or abs(dy) > 5.:
      return False
    c, s = abs(math.cos(h - b[2])), abs(math.sin(h - b[2]))
    length = ((1. + c) * LEAD_LENGTH + s * LEAD_WIDTH) * .5
    width = ((1. + c) * LEAD_WIDTH + s * LEAD_LENGTH) * .5
    for angle in (h, b[2]):
      c, s = math.cos(angle), math.sin(angle)
      if abs(c * dx + s * dy) >= length or abs(c * dy - s * dx) >= width:
        return False
    return True

  def _entry_row(self, scene, now, parked):
    """Resolve the first row while turning into a mapped service aisle."""
    if (self.gpu_render or not self._map_locked or self._map_vis < .9 or not scene.valid or
        not 1. < (scene.v_ego or 0.) < 5.5 or self._lead_cars or len(scene.lane_probs) != 4 or
        max(scene.lane_probs) > .18 or abs(scene.steering_deg or 0.) < 45. or
        len(self.objects.shown) < 2):
      return parked
    from openpilot.starpilot.ui.birds_eye_map import to_car
    # Do not search the entire tile on every drawing tick.
    stamp, road, yaw = getattr(self, '_entry_axis', (-math.inf, None, 0.))
    yaw += self._lot_yaw
    if not 0. <= now - stamp < .20:
      angle = []
      for anchor, pose in self._map_placed:
        lines = getattr(getattr(anchor, 'drawn', None), 'minor', None)
        if lines is None or not len(lines):
          continue
        x0, y0 = pose[:2]
        keep = (np.minimum(lines[:, 0], lines[:, 1]) < [x0 + 22., y0 + 22.]).all(axis=1)
        keep &= (np.maximum(lines[:, 0], lines[:, 1]) > [x0 - 22., y0 - 22.]).all(axis=1)
        for (a, b), (x, y) in to_car(lines[keep].reshape(-1, 2), *pose, *self._map_shift).reshape(-1, 2, 2):
          if x < a:
            a, b, x, y = x, y, a, b
          if a > 3. or x < 17. or x - a < 22.:
            continue
          h = math.atan2(y - b, x - a)
          if abs(h) < 1.05 and abs(b * math.cos(h) - a * math.sin(h)) < 4.:
            angle.append(h)
      road = angle[0] if len(angle) == 1 else None
      stamp, yaw = now, 0.
    self._entry_axis = stamp, road, yaw
    if road is None:
      return parked
    h = road - yaw
    c, s = math.cos(h), math.sin(h)
    candidates = []
    for o in self.objects.shown:
      if o.cls != VEHICLE or o.moving or o.crossing or o.side or not o.track_id or o.unseen > .42 or o.score < .47:
        continue
      u, v = c * o.x + s * o.y, c * o.y - s * o.x
      if 1. < u < 20. and 2.8 < abs(v) < 6.8:
        candidates.append((o, u, v))
    for o, x, y in candidates:
      if o.track_id in parked:
        continue
      if (o.track_id not in self._parked_bodies and
          not any(1.75 < abs(x - u) < 5.9 and abs(y - v) < 1.5 for _, u, v in candidates)):
        continue
      x += LEAD_WIDTH * .5
      y += math.copysign(.85, y)
      parked[o.track_id] = c * x - s * y, s * x + c * y, h - math.copysign(math.pi / 2, y)
    return parked

  def _keep_stalls(self, scene, now, measured):
    """Transport previously seen stalls through short losses of the aisle edges."""
    speed = scene.v_ego
    if (not scene.valid or speed is None or not 0. <= speed < 6. or
        any(prob > .5 for prob in scene.lane_probs)):
      self._parked_bodies.clear()
      return measured
    if measured:
      self._aisle_until, self._lot_until = now + .40, now + 3.
    if not self._parked_bodies and not measured:
      return measured
    updated = {}
    c, s = math.cos(self._lot_yaw), math.sin(self._lot_yaw)
    for o in self.objects.shown:
      key = o.track_id
      if o.cls != VEHICLE or key in self._lead_cars or o.crossing or o.side:
        continue
      pose = measured.get(key)
      prior = self._parked_bodies.get(key)
      if prior is not None:
        stamp, seen, x, y, angle = prior
        dt = now - stamp
        if 0. < dt <= .25:
          x -= speed * dt
          x, y, angle = x * c + y * s, y * c - x * s, angle - self._lot_yaw
          if pose is not None and math.dist(pose[:2], (x, y)) < 3. and math.cos(angle - pose[2]) > .8:
            u, v, h = pose
            # Only correct an anchored stall on fresh observations.
            weight = -math.expm1(-dt / .65) if o.unseen < .2 else 0.
            pose = (x + (u - x) * weight, y + (v - y) * weight,
                    angle + math.remainder(h - angle, math.tau) * -math.expm1(-dt / .45))
          elif (pose is None and now - seen < .95 and abs(o.vy) < 2. and abs(o.vx) < 4. and
                not (o.moving and o.score > .75) and abs(o.x - x) < 5. and abs(o.y - y) < 2.8):
            updated[key] = now, seen, x, y, angle
            measured[key] = x, y, angle
            continue
      if pose is not None:
        measured[key] = pose
        updated[key] = now, now, *pose
    self._parked_bodies = updated
    return measured

  def _lot_visibility(self, o, now, x):
    """Stop extrapolating stale nearby side returns after leaving a row."""
    if now > self._lot_until or o.crossing or o.track_id in self._lead_cars:
      return 1.
    if o.track_id in self._parked_bodies:
      return max(0., min(1., (x + 4.) / 2., (2.3 - o.unseen) / .5))
    if abs(o.y) > 2.5 and x < 32.:
      return max(0., min(1., (1.1 - o.unseen) / .45))
    return 1.

  def _coasting_profile(self, o, now):
    """Keep the centre reference while ego rotation moves a broadside track across the lateral cutoff."""
    if not o.track_id or o.moving or o.crossing or o.track_id in self._lead_cars:
      return False
    sample = now - o.unseen
    if o.side:
      self._profile_samples[o.track_id] = sample
      return False
    if not (0. < o.unseen < .65 and abs(o.y) < 5.):
      return False
    last = self._body_angles.get(o.track_id)
    if last is None or abs(sample - self._profile_samples.get(o.track_id, -math.inf)) > .005:
      return False
    at, x, y, angle = last
    dt = now - at
    if (0. < dt <= .25 and abs(math.sin(angle)) > .9 and
        abs(x - o.x) <= 1. + 30. * dt and abs(y - o.y) <= 1. + 30. * dt):
      self._body_angles[o.track_id] = now, o.x, o.y, angle
      return True
    return False

  def _brief_profile(self, o, now):
    # Ego rotation alone can carry the last broadside box inside the lateral
    # cutoff while coasting. Keep its centre until the next observation.
    if not (o.moving or o.side or o.crossing) and 0. < o.unseen <= .26 and abs(o.y) < 5.:
      last = self._body_angles.get(o.track_id)
      if last is not None:
        at, x, y, angle = last
        dt = now - at
        return (0. < dt <= min(.25, o.unseen + .001) and abs(math.sin(angle)) > .9 and
                abs(y) >= 5. and y * o.y > 0. and abs(x - o.x) <= 1. + 30. * dt and abs(y - o.y) <= 1. + 30. * dt)

    # A single weak longitudinal estimate can drop the broadside flag.
    # Retain its centre reference only until the last real profile expires.
    if o.side or o.crossing or not o.moving or abs(o.vx) >= 4.5 or abs(o.vy) >= 2. or abs(o.y) < 5.:
      return False
    if o.score < .8 or o.ray is None or abs(o.ray) >= .5:
      return False
    previous = self._body_angles.get(o.track_id)
    if previous is None:
      return False
    at, x, y, angle = previous
    return (0. < now - at <= .25 and abs(math.sin(angle)) > .9 and
            abs(x - o.x) < 2. and abs(y - o.y) < 1.)

  def _stable_facing(self, o, now, cx, cy, heading):
    """A noisy longitudinal velocity sign does not turn a parked car around."""
    if not o.track_id or not (o.side or o.crossing):
      return heading
    previous = self._body_angles.get(o.track_id)
    if previous is not None:
      at, x, y, old = previous
      dt = now - at
      if (0. < dt <= .25 and abs(cx - x) < 3. + dt * 40. and abs(cy - y) < 2. + dt * 12. and
          math.cos(heading - old) < -.70 and abs(o.vx) < 4.5 and
          (abs(o.vy) < 2. or (o.side and not o.moving and abs(o.vy) < 3.))):
        # Side boxes identify the long axis but not which bumper is in front.
        heading += math.pi
    self._body_angles[o.track_id] = now, cx, cy, heading
    return heading

  def _set_back(self, scene, o, x, y):
    """Skip only new stationary profiles clearly past the camera road edge.

    _profile_pose already required separation from mapped roads. Do not
    apply this to an established visible track, a curb, a lot or a median.
    """
    key = o.track_id
    if (not scene.valid or not self._map_locked or self._map_vis < .9 or self._divider is not None or
        not key or key not in self._profiles or key in self._curb_cars or key in self._car_visibility or
        key in self._lead_cars or o.moving or o.crossing or abs(o.vx) > 1.8 or abs(o.vy) > .85 or
        self._aisle is not None or abs(scene.steering_deg or 0.) > 25. or
        len(scene.edge_stds) != 2 or len(scene.edges) != 2 or not 4. < x < min(65., scene.draw_distance)):
      return False
    side = int(y > 0.)
    sign = 1. if side else -1.
    std = scene.edge_stds[side]
    if not (0. <= std < 1. and min(y * sign, o.y * sign) > 7.):
      return False
    edge = float(np.interp(x, scene.grid, scene.edges[side])) * sign
    # Allow for the full half-length of a perpendicular car, range error
    # and an edge that cuts inward at a parked car.
    return 1.8 < edge < 7. and min(y * sign, o.y * sign) - edge > LEAD_LENGTH / 2 + .9 + std

  @staticmethod
  def _coasting_clearance(o, x, y, heading):
    """Limit inward drift beside the car after a track leaves the camera."""
    dx = abs(x - (EGO_FRONT - EGO_LENGTH * .5))
    if dx > 7. or abs(y) > 3. or o.crossing or o.side or o.unseen <= .30:
      return y, 1.
    c, s = abs(math.cos(heading)), abs(math.sin(heading))
    if c < .94:
      return y, 1.
    length = (EGO_LENGTH + c * LEAD_LENGTH + s * LEAD_WIDTH) * .5
    width = (EGO_WIDTH + c * LEAD_WIDTH + s * LEAD_LENGTH) * .5
    if dx >= length + 2. or abs(y) >= width:
      return y, 1.
    # Only correct an unambiguous side. An unsupported centre return
    # should fade without inventing a lane or appearing through the rear.
    age = min(1., (o.unseen - .30) / .35)
    side = min(1., max(0., (abs(y) - .75) / .5))
    blend = age * min(1., (length + 2. - dx) * .5)
    fade = age * min(1., max(0., (length + 1.5 - dx) / 2.))
    return y + math.copysign((width - abs(y)) * blend * side, y), 1. - fade * (1. - side)

  @staticmethod
  def _behind_lead(o, pose):
    x, y, heading = pose
    bumper = x - LEAD_LENGTH / 2
    return (15. < bumper < 60. and bumper < o.x < 1.6 * bumper and abs(heading) < .25 and
            abs(y) < 1.5 and abs(o.y - y) < 1.25 and abs(o.ray * bumper - y) < .6 and o.vx > -2.)

  def _island_pose(self, scene, o, now, x, y, heading):
    """Disambiguate a clipped car only inside a confirmed opposing carriageway."""
    held = self._approach
    if (held is None or not held.asymmetric or held.opposing_alpha <= .5 or held.distance >= .5
        or scene.v_ego is None or not abs(scene.v_ego) < .5 or o.side or o.crossing or o.face < 0
        or not (1. < x < held.island_length + 6. and -13. < y < -4.5)):
      return x, y, heading
    # Near the wide camera edge, losing the bumper can increase the
    # apparent range even as the bearing sweeps out past the divider.
    clipped = (o.ray is not None and o.ray < -.8 and o.score >= .65 and o.track_id
               and 0. < o.vx < 2.5 and o.vy < -2. and now - held.opposing_seen < 1.6)
    if clipped:
      stamp, old_x, old_y, ray = self._island_tracks.get(o.track_id, (now, x, y, o.ray))
      dt = now - stamp
      if 0. < dt <= .25 and abs(y - old_y) < 2. and .7 < ray / o.ray < 1.3:
        # The apparent bearing varies as 1 / range for a fixed lateral
        # offset. Allow for a bend, without following the box off the road.
        y = max(old_y - dt, min(old_y + dt, y))
        x = min(x, old_x, max(old_x - 12. * dt, old_x * ray / o.ray))
      self._island_tracks[o.track_id] = now, x, y, o.ray
    if (clipped or (o.vx <= 0. and (o.vx < -1. or abs(o.vy) < 1.))) and math.cos(heading) > .9:
      heading += math.pi
    return x, y, heading

  def _object_car_poses(self, scene, view, leads) -> list[tuple[float, tuple]]:
    """(alpha, (x, y, heading)) of each remembered detected car that is not a drawn lead, far to near."""
    taken = [pose for lead, pose in leads if lead is not self._lead_hint]
    now = self.clock()
    if self._turn_offsets:
      self._turn_offsets = {k: v for k, v in self._turn_offsets.items() if 0. <= now - v[0] <= .25}
    self._range_scale = {k: p for k, p in self._range_scale.items() if 0. <= now - p[0] < 0.35}
    cross_roads = []
    if (self._map_locked and self._map_vis >= .9 and not self.gpu_render and
        any(o.cls == VEHICLE and o.crossing for o in self.objects.shown)):
      shift, turn = self._map_shift
      c, s = math.cos(turn), math.sin(turn)
      cross_roads = (self._map_segments @ np.array([[c, s], [-s, c]]) + [0., shift]).tolist()
    segments = []
    if (self._map_locked and self._map_vis >= 0.9 and now - getattr(self, '_camera_match_at', -math.inf) < 0.4
        and any(o.cls == VEHICLE and o.vx < -2.8 for o in self.objects.shown)):
      shift, turn = self._map_shift
      c, s = math.cos(turn), math.sin(turn)
      segments = (self._map_segments @ np.array([[c, s], [-s, c]]) + [0., shift]).tolist()
    out = []
    ids = []
    self._body_angles = {k: p for k, p in self._body_angles.items() if 0. <= now - p[0] <= .25 and k not in self._lead_cars}
    self._profile_samples = {k: t for k, t in self._profile_samples.items() if k in self._body_angles and 0. <= now - t < .65}
    if self._driveways:
      self._driveways = {k: p for k, p in self._driveways.items() if 0. <= now - p[0] <= .25}
    self._curb_cars = {k: p for k, p in self._curb_cars.items() if 0. <= now - p[0] <= .25 and k not in self._lead_cars}
    self._car_visibility = {k: p for k, p in self._car_visibility.items() if 0. <= now - p[1] <= .65}
    self._display_ranges = {k: p for k, p in self._display_ranges.items() if 0. <= now - p[0] <= .25}
    if self._island_tracks:
      self._island_tracks = {k: p for k, p in self._island_tracks.items() if 0. <= now - p[0] <= .25}
    if self._profiles:
      self._profiles = {k: p for k, p in self._profiles.items() if 0. <= now - p[0] <= .65 and k not in self._lead_cars}
      self._reconnect_profiles(now)
    self._end_distance = None
    self._parking_visibility = {k: v for k, v in self._parking_visibility.items() if 0. <= now - v[0] < .65}
    parked = self._entry_row(scene, now, self._parking_rows(scene, now))
    parked = self._keep_stalls(scene, now, parked)
    end_poses = self._end_poses(now) if not parked else {}
    if self._closing_since:
      self._closing_since = {k: p for k, p in self._closing_since.items() if 0. <= now - p[0] <= .3}
    for o in sorted(self.objects.shown, key=lambda o: (o.track_id not in parked, -o.alpha)):
      if o.cls != VEHICLE or o.track_id in self._lead_cars:
        continue
      # A complete rear silhouette can be ranged long by the size estimate.
      # Only consolidate a lone same-bearing return behind an unmatched lead.
      if (not self._lead_cars and len(taken) == 1 and not o.side and not o.crossing and o.ray is not None
          and self._behind_lead(o, taken[0]) and not any(
            p is not o and p.cls == VEHICLE and p.ray is not None and abs(p.ray - o.ray) < .025
            and p.unseen < .20 and p.x < o.x - LEAD_LENGTH for p in self.objects.shown)):
        continue
      profile_gap = self._coasting_profile(o, now) or self._brief_profile(o, now)
      if profile_gap:
        o = replace(o, side=True)
      # Side profiles already measure the centre. Other boxes measure the near bumper.
      cx = o.x if o.side or o.crossing else o.x + LEAD_LENGTH / 2
      if abs(o.crossing) > 1.:
        # A turn toward us reveals the front bumper. Rotate the centre
        # offset in as the car straightens rather than jumping half a length.
        cx -= math.cos(o.crossing * math.pi / 2) * LEAD_LENGTH / 2
      if not -OBJECT_BEHIND <= cx <= view.x_max:
        continue
      if any(abs(cx - lx) < OBJECT_LEAD_GAP[0] + OBJECT_LEAD_GAP_PER_M * max(lx, 0.0) and abs(o.y - ly) < OBJECT_LEAD_GAP[1]
             and not (o.track_id < 0 and o.crossing and o.crossing * math.sin(lh) < -.85 and
                      abs(cx - lx) > LEAD_LENGTH)
             for lx, ly, lh in taken):
        continue
      heading = self._road_heading(scene, cx) if scene.valid and cx > 0 else 0.0
      if o.crossing:
        heading = o.crossing * math.pi / 2
      elif o.side:
        heading += math.pi / 2
      cy = o.y
      if o.track_id in parked:
        cx, cy, heading = parked[o.track_id]
      elif o.track_id in end_poses:
        if end_poses[o.track_id] is None:
          continue
        cx, cy, heading = end_poses[o.track_id]
        self._vehicle_history[o.track_id] = now, cx - LEAD_LENGTH * .5, heading
      elif o.track_id < 0 and o.crossing:
        heading = self._crossing_angle(cx, cy, o.crossing)
      elif o.crossing and cross_roads and ((scene.v_ego or 0.) > 1. or self._approach is not None):
        cx, cy, heading = self._cross_street(o, cross_roads, (cx, cy, heading))
      elif (profile := self._profile_pose(o, now, scene.v_ego or 0.)) is not None:
        cx, cy, heading = profile
        if self._set_back(scene, o, cx, cy):
          continue
      elif o.track_id and not o.crossing and not o.side:
        cx, cy, heading = self._vehicle_pose(scene, o, o.x, o.y, heading)
        cy = self._passing_offset(scene, o, cx, cy, heading)
        supported = bool(segments) and math.cos(heading) > 0.95 and self._flow_supported(o, segments)
        if supported:
          heading += math.pi
        closing = math.cos(heading) < -0.9 and (o.vx < -2.8 or supported)
        if closing and o.ray is not None and o.unseen < 0.32 and cx > 10. and o.score >= 0.65 and abs(cy) >= 4.:
          weight = min(0.85, max(0., (cx - 14.) / 32.)) * min(1., abs(o.ray * cx - cy) / 1.35)
          cy += weight * max(-1.8, min(1.8, o.ray * cx - cy))
        if self._street_fit is not None:
          cx, cy, heading = self._turn_pass(o, cx, cy, heading, now, scene.v_ego or 0.)
        if segments or o.track_id in self._range_scale:
          target = self._parallel_range(o, cx, cy, heading, segments, supported=supported)
          stamp, previous, old_x = self._range_scale.get(o.track_id, (now, target, cx))
          scale = previous + (target - previous) * (1. - math.exp(-max(0., now - stamp) / 0.18))
          if closing and 0. < now - stamp <= .25 and cx > 8. and old_x >= cx and o.unseen < .3:
            scale = min(scale, old_x / cx)
          cx, cy = cx * scale, cy * scale
          self._range_scale[o.track_id] = now, scale, cx
        cx, cy, heading = self._curb_pose(o, now, scene.v_ego or 0., (cx, cy, heading))
        cx, cy, heading = self._opposite_pose(o, cx, cy, heading)
        if cx < -OBJECT_BEHIND:
          continue
      # A clipped passing car may briefly split into nose and tail.
      # Do not paint two overlapping bodies as it exits behind us.
      heading = self._body_angles[o.track_id][3] if profile_gap else self._stable_facing(o, now, cx, cy, heading)
      cx, cy, heading = self._island_pose(scene, o, now, cx, cy, heading)
      cy, confidence = self._coasting_clearance(o, cx, cy, heading)
      if confidence <= .01:
        continue
      if cx < 3. and math.cos(heading) < -.9 and any(
          math.cos(pose[2]) < -.9 and self._row_overlap((cx, cy, heading), pose) for _, pose in out):
        continue
      # Opposing cross traffic can share the lead bearing in separate
      # lanes. Check the final rotated bodies before drawing either pair.
      if o.track_id < 0 and o.crossing and any(
          o.crossing * math.sin(pose[2]) < -.85 and self._row_overlap((cx, cy, heading), pose) for pose in taken):
        continue
      if parked or o.track_id in self._profiles or (o.track_id < 0 and o.crossing):
        if any(self._row_overlap((cx, cy, heading), pose) for _, pose in out):
          continue
      elif any(abs(cx - x) < LEAD_LENGTH * 0.8 and abs(cy - y) < LEAD_WIDTH * 0.8 for _, (x, y, _) in out):
        continue
      alpha = confidence * min(self._vehicle_opacity(o, now), self._parking_alpha(o, now, cx, cy, heading, scene.v_ego or 0.),
                  self._lot_visibility(o, now, cx))
      if alpha > .01:
        out.append((alpha, (cx, cy, heading)))
        ids.append(o.track_id)
    return self._separate_bodies(self.objects.steady(out, ids, taken, scene, self._map_lane_count), taken)

  @classmethod
  def _separate_bodies(cls, bodies, leads):
    """After smoothing, a fading track may occupy the same space as its replacement."""
    if not bodies:
      return bodies
    occupied = [(EGO_FRONT - EGO_LENGTH / 2, 0., 0.), *leads]
    kept = []
    for alpha, pose in sorted(bodies, key=lambda item: -item[0]):
      if any(cls._row_overlap(pose, other) for other in occupied):
        continue
      occupied.append(pose)
      kept.append((alpha, pose))
    kept.sort(key=lambda item: -item[1][0])
    return kept

  def _object_cars_cpu(self, view) -> None:
    if not self._object_cars:
      return
    poses = tuple((round(x / LEAD_POSE_STEP) * LEAD_POSE_STEP, round(y / LEAD_POSE_STEP) * LEAD_POSE_STEP, round(h, 3))
                  for _, (x, y, h) in self._object_cars)
    palettes = []
    for alpha, _ in self._object_cars:
      a = min(255, round(255 * OBJECT_CAR_ALPHA * alpha * self.opacity))
      palettes.append(((OBJECT_CAR, a), (LEAD_GLASS, a), (LEAD_LIGHT, a), ((16, 25, 37), a), ((236, 247, 255), a),
                       ((3, 8, 16), round(.19 * a)), ((3, 8, 16), round(.39 * a))))
    mesh = _car_mesh(LEAD_LENGTH, LEAD_WIDTH, fine=False, traffic=True, shadow=True)
    gpu = _gpu()
    if gpu is not None:
      positions, colors = self._car_triangles(view, poses, mesh, palettes)
      _draw_triangles(gpu, positions, colors)
      return
    cars, _ = self._cars(view, poses, mesh, palettes)
    for ops in cars:
      _run(ops)

  @staticmethod
  def _car_triangles(view, poses, mesh: CarMesh, palettes) -> tuple[np.ndarray, np.ndarray]:
    """The faces _cars would draw, as one triangle list in the same order: (N, 3) pixel positions and (N, 4) colours."""
    screen, visible, shade = BirdsEyeRenderer._car_frames(view, poses, mesh)
    corners, faces = _fan_triangles(mesh.starts)
    parts = np.asarray(mesh.parts)
    table = np.array([[(*rgb, a) for rgb, a in palette] for palette in palettes], dtype=np.float64)  # (cars, materials, rgba)
    face_rgba = table[:, parts]
    k = np.where(parts == LIGHT, 1.0, np.round(shade * 64) / 64)
    rgb = np.floor(np.minimum(255.0, face_rgba[:, :, :3] * k[:, :, None]))
    alpha = np.clip(np.round(face_rgba[:, :, 3]), 0, 255)
    shown = (visible & (face_rgba[:, :, 3] > 0))[:, faces]
    cars, triangles = np.nonzero(shown)
    positions = np.zeros((cars.size, 3, 3), dtype=np.float32)
    positions[:, :, :2] = screen[cars[:, None], corners[triangles]]
    colors = np.concatenate((rgb, alpha[:, :, None]), axis=2)[cars, faces[triangles]].astype(np.uint8)
    return positions.reshape(-1, 3), np.repeat(colors, 3, axis=0)

  def _object_markers(self, rect, view) -> None:
    """People, cyclists, traffic lights and stop signs the detector found, standing where it put them."""
    shown = [o for o in self.objects.shown if o.cls in (PERSON, CYCLIST, STOP_SIGN, TRAFFIC_LIGHT) and -10.0 <= o.x <= view.x_max]
    if not shown:
      return
    font = self._font_size(rect)
    signals = []
    for o in sorted((o for o in shown if o.cls == TRAFFIC_LIGHT and o.x > 0), key=lambda o: (-o.alpha, o.x)):
      if not any(abs(o.x - other.x) < CONTROL_MERGE and abs(o.y - other.y) < 4.0
                 and abs(math.atan2(o.y, o.x) - math.atan2(other.y, other.x)) < 0.065 for other in signals):
        signals.append(o)
    markers = [o for o in shown if o.cls != TRAFFIC_LIGHT] + signals
    # Two ranges for the same camera stop sign can survive association near a turn.
    stops = []
    for o in sorted((m for m in markers if m.cls == STOP_SIGN), key=lambda m: (-m.alpha, -m.x)):
      # The panel and the striped post below it can give different depths.
      # Combine close same-side returns without merging the opposite pole.
      if not any((abs(o.x - p.x) < 5. and abs(o.y - p.y) < 2.) or
                 (o.y * p.y > 0. and abs(o.x - p.x) < 7.5 and abs(o.y - p.y) < 2.8) for p in stops):
        stops.append(o)
    markers = [m for m in markers if m.cls != STOP_SIGN] + stops
    for o in sorted(markers, key=lambda o: -o.x):
      foot = bem.car_to_widget(np.array([[o.x, o.y, 0.0]]), rect, view=view)[0]
      fx, fy = float(foot[0]), float(foot[1])
      if not (rect.x - 20 < fx < rect.x + rect.width + 20 and rect.y < fy < rect.y + rect.height + 40):
        continue
      a = o.alpha * self.opacity
      if o.cls in (PERSON, CYCLIST):
        head = bem.car_to_widget(np.array([[o.x, o.y, PERSON_HEIGHT]]), rect, view=view)[0]
        self._figure(fx, fy, float(np.clip(fy - float(head[1]), 0.7 * font, 2.2 * font)), o.cls == CYCLIST, a)
      else:
        marker = self._post(rect, view, o.x, o.y, o.cls == TRAFFIC_LIGHT, font, a)
        if marker is None:
          continue
        cx, cy, px = marker
        if o.cls == STOP_SIGN:
          self._stop_face(cx, cy, px * 0.82, a)
        else:
          w, h = px * 0.46, px * 1.1
          box = rl.Rectangle(cx - w / 2, cy - h / 2, w, h)
          rl.draw_rectangle_rounded(rl.Rectangle(box.x - 2, box.y - 2, w + 4, h + 4), 0.4, 6, _color((200, 204, 212), 230 * a))
          rl.draw_rectangle_rounded(box, 0.4, 6, _color(LIGHT_HOUSING, 255 * a))
          for i, rgb in enumerate(OBJECT_LAMPS):
            lit = (i == 0 and o.lamp == 1) or (i == 2 and o.lamp == 2)
            if lit:
              rgb = (255, 59, 48) if i == 0 else (23, 229, 155)
            rl.draw_circle_v(rl.Vector2(cx, box.y + h * (0.2 + 0.3 * i)), w * (.41 if lit else .32), _color(rgb, 255 * a))

  def _figure(self, fx: float, fy: float, height: float, cyclist: bool, a: float) -> None:
    """A standing person (or a person on a bike) height pixels tall with their feet at (fx, fy)."""
    rgb = OBJECT_CYCLIST if cyclist else OBJECT_PERSON
    r = 0.13 * height
    body = rl.Rectangle(fx - 0.17 * height, fy - height + 2.2 * r, 0.34 * height, height - 2.2 * r - 0.06 * height)
    dark = _color((16, 18, 22), 190 * a)
    rl.draw_circle_v(rl.Vector2(fx, fy - height + r), r + 1.5, dark)
    rl.draw_rectangle_rounded(rl.Rectangle(body.x - 1.5, body.y - 1.5, body.width + 3, body.height + 3), 0.6, 6, dark)
    rl.draw_circle_v(rl.Vector2(fx, fy - height + r), r, _color(rgb, 255 * a))
    rl.draw_rectangle_rounded(body, 0.6, 6, _color(rgb, 255 * a))
    if cyclist:
      wheel = 0.17 * height
      for side in (-1, 1):
        centre = rl.Vector2(fx + side * 0.24 * height, fy - wheel)
        rl.draw_ring(centre, wheel * 0.62, wheel, 0, 360, 20, _color(rgb, 255 * a))

  # ---- cars -------------------------------------------------------------------------------------

  @staticmethod
  def _car_frames(view, poses, mesh: CarMesh):
    """Every car's vertices in pixels (C, V, 2), which faces look toward the camera (C, F) and their flat shade (C, F)."""
    poses = np.asarray(poses, dtype=np.float64).reshape(-1, 3)
    count = poses.shape[0]
    c, s = np.cos(poses[:, 2]), np.sin(poses[:, 2])
    # Compose each pose with the camera before projecting the shared mesh.
    projection = view.matrix[[0, 1, 3]]
    axes = np.empty((count, 3, 3))
    axes[:, 0] = c[:, None] * projection[:, 0] + s[:, None] * projection[:, 1]
    axes[:, 1] = c[:, None] * projection[:, 1] - s[:, None] * projection[:, 0]
    axes[:, 2] = projection[:, 2]
    pixels = mesh.vertices @ axes
    pixels += (poses[:, :2] @ projection[:, :2].T + projection[:, 3])[:, None, :]
    np.maximum(pixels[:, :, 2], bem.NEAR_DEPTH, out=pixels[:, :, 2])
    pixels[:, :, :2] /= pixels[:, :, 2:]
    screen = np.ascontiguousarray(pixels[:, :, :2], dtype=np.float32)
    # Transform the camera and light once per car. Face normals and centres stay in mesh space.
    dx = view.position[0] - poses[:, 0]
    dy = view.position[1] - poses[:, 1]
    camera = np.column_stack((c * dx + s * dy, c * dy - s * dx, np.full(count, view.position[2])))
    lx, ly, lz = LIGHT_DIRECTION
    light = np.column_stack((c * lx + s * ly, c * ly - s * lx, np.full(count, lz)))
    visible = camera @ mesh.normals.T > mesh.face_offsets
    shade = AMBIENT + DIFFUSE * np.clip(light @ mesh.normals.T, 0.0, None)
    return screen, visible, shade

  @staticmethod
  def _cars(view, poses, mesh: CarMesh, palettes) -> tuple[list[list], np.ndarray]:
    """Car bodies: poses (C, 3) of (x, y, heading) on the road, one mesh for all, palettes[c] = the (rgb, alpha) of
    its BODY, GLASS and LIGHT faces. Returns one op list per car and every car's vertices in pixels (C, V, 2).

    The vertices go through the camera on the CPU, and each face that looks toward the camera is drawn as one fan,
    flat-shaded by its normal. The mesh's face order is a painter's order for a camera above, so no depth buffer is
    needed."""
    screen, visible, shade = BirdsEyeRenderer._car_frames(view, poses, mesh)
    points = np.ascontiguousarray(screen, dtype=np.float32)  # mesh vertices are stored in face order
    base, vector2, per_car = points.ctypes.data, 2 * points.itemsize, mesh.index.size
    fan, starts, parts = _raw.DrawTriangleFan, mesh.starts, np.asarray(mesh.parts)
    counts = np.diff(starts).tolist()
    cars = []
    for c in range(screen.shape[0]):
      rgb = np.array([entry[0] for entry in palettes[c]], dtype=np.float64)[parts]
      alpha = np.array([entry[1] for entry in palettes[c]], dtype=np.float64)[parts]
      k = np.where(parts == LIGHT, 1.0, np.round(shade[c] * 64) / 64)  # few distinct colours, so the colour cache hits
      shown = np.flatnonzero(visible[c] & (alpha > 0))
      rgba = np.empty((shown.size, 4), dtype=np.int64)
      rgba[:, :3] = np.minimum(255.0, rgb[shown] * k[shown, None])
      rgba[:, 3] = np.clip(np.round(alpha[shown]), 0, 255)
      offset = base + c * per_car * vector2
      ops: list = [(fan, offset + starts[f] * vector2, counts[f], _ccolor_cached(*colour))
                   for f, colour in zip(shown.tolist(), rgba.tolist(), strict=True)]
      ops.append((_keep, points))
      cars.append(ops)
    return cars, screen

  def _under_cars(self, leads) -> list:
    return [_fan(car_plan(x, y, heading, LEAD_LENGTH + UNDER_CAR_GROW, LEAD_WIDTH + UNDER_CAR_GROW), _rgba(ROAD, 255 * self.opacity))
            for _, (x, y, heading) in leads]

  def _shadows(self, poses) -> list:
    """Ground ops: a soft dark footprint under each car at poses (x, y, heading), a little larger than its body."""
    alpha = SHADOW_ALPHA * self.opacity
    return [_fan(car_plan(x, y, heading, LEAD_LENGTH + grow, LEAD_WIDTH + grow), (0, 0, 0, alpha * share))
            for x, y, heading in poses for grow, share in ((0.6, 0.18), (0.38, 0.22), (0.18, 0.3), (0.0, 0.35))]

  def _map(self, scene, x_max: float, tiles: bool = False) -> list:
    """Match the map to the model's road and return the route's ground ops. With tiles (inside the raylib ground
    pass), the road network from the map tiles is drawn first, under everything else."""
    self._route_approximate = False
    self._fill_amount = self._fill_width = 0.
    self._street_span = None
    self._divider = None
    self._street_fit = None
    if self.clock() < self._map_retry_at:
      return []
    try:
      return self._navigation_route(scene, x_max, tiles)
    except Exception:
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception("3D navigation data unavailable")
      from openpilot.starpilot.ui import view3d_log
      view3d_log.exception("view_error", what="3D navigation data unavailable")
      self._map_retry_at = self.clock() + 2.0
      self._map_locked = False
      self._map_vis = 0.0
      return []

  def _detector_stats(self, rect) -> None:
    stats = self.objects.stats
    if not stats:
      return
    from openpilot.starpilot.render_objects.telemetry import lines
    size = self._font_size(rect) * SUBLABEL_SCALE
    for i, line in enumerate(lines(stats)):
      self._outlined(line, size, rect.x + 12, rect.y + 12 + i * size * 1.2, (205, 220, 240))

  def _route_status(self, rect) -> None:
    self._detector_stats(rect)
    if self._route_approximate:
      size = self._font_size(rect) * SUBLABEL_SCALE
      self._outlined("Approximate GPS route", size, rect.x + 12, rect.y + rect.height - size - 12, (245, 185, 91))

  def _navigation_route(self, scene, x_max: float, tiles: bool = False) -> list:
    underlay = self.map_underlay
    if underlay is None:
      return []
    if tiles and getattr(underlay, 'decorate', None) is None:
      underlay.decorate = lambda anchor: _map_cells(anchor, ground_z=-1.)  # each tile's draw data, built once on the tile reader's thread; on the ground plane
    if hasattr(underlay, 'vehicle_speed'):
      underlay.vehicle_speed = getattr(scene, 'v_ego', None)
    placed = underlay.update()
    if placed is None:
      self._map_locked = False
      self._map_vis = 0.0
      self._map_segments = np.empty((0, 2, 2))
      self._map_placed = []
      self._approach = None
      self._exit_width = None
      self._exit_at = -math.inf
      self._along = (0., 0.)
      return []
    lateral, turn = self._map_alignment(scene, placed)
    placed = self._map_placed
    now = self.clock()
    dt = 0.0 if self._map_clock is None else min(max(now - self._map_clock, 0.0), 0.5)
    self._map_clock = now
    step = dt / MAP_FADE_S
    if not self._map_locked:
      self._map_vis = max(0.0, self._map_vis - step)
    elif self._map_doubt and not self.gpu_render:
      self._map_vis = max(MAP_DOUBT_VIS, self._map_vis - step) if self._map_vis > MAP_DOUBT_VIS else min(MAP_DOUBT_VIS, self._map_vis + step)
    else:
      self._map_vis = min(1.0, self._map_vis + step)
    self._check_buildings(now)
    if self._map_locked and self._map_vis > .9 and not self.gpu_render:
      self._divider = self._divided_exit(self._map_segments, lateral, turn)
    self._street_span = self._measured_street(scene)
    self._road_shoulder = self._shoulder()
    self._update_fill(scene)
    if tiles and self._map_vis > 0.0:
      self._map_tiles(placed, lateral, turn, x_max)
      _run(self._median_ops(x_max))
      approach = self._approach_strip()
      for section in (approach, self._exit_strip()):
        if section is not None:
          points, weight = section
          from openpilot.starpilot.ui.birds_eye_map import STREET
          _run([_strip(points, _rgba(MAP_FILL[STREET], MAP_ALPHA * weight * self._map_vis * self.opacity))])
      if approach is not None:
        _run(self._opposing_surface(*approach))
    nav = self.navigation
    if nav is None or getattr(nav, 'arrived', False) or not getattr(nav, 'route', ()):
      return []
    route = underlay.route(nav.route)
    if route is None:
      return []
    return self._route_ops(scene, route[0], self._aligned_pose(route[1]), lateral if self._map_vis else 0.0, turn if self._map_vis else 0.0, x_max, placed)

  def _buildings(self, view) -> None:
    """3D buildings from the map, extruded from their footprints and placed like the road lines, with the fences,
    walls and hedges. Drawn after the ground (a building always covers the ground behind it) with depth testing
    among themselves, before the cars."""
    if self.clock() < self._building_conflict_until:
      return
    got = [g for g in (self._building_tiles('buildings'), self._building_tiles('solids')) if g is not None]
    if got:
      self._draw_tile_meshes(view, got[0][0], [d for _, drawn in got for d in drawn], depth=True)

  def _scenery_layer(self, view, which: str) -> bool:
    """The map's flat scenery ('ground': parks, water, paths, rail; 'marks': reserved) in painter order,
    outside the ground pass. True when anything was drawn."""
    got = self._building_tiles(which)
    if got is None:
      return False
    self._draw_tile_meshes(view, got[0], got[1], depth=False)
    return True

  def _draw_tile_meshes(self, view, gpu, drawn, depth: bool) -> None:
    from openpilot.starpilot.ui.birds_eye_map import pose_matrices
    if not drawn:
      return
    lateral, turn = self._map_shift
    _raw.rlDrawRenderBatchActive()
    if depth and gpu.depth_bits() == 0:
      return  # no depth buffer on this target: buildings would overlap wrongly, so they are left out
    modelview, outer = _matrix_array(_raw.rlGetMatrixModelview()), _matrix_array(_raw.rlGetMatrixTransform())
    if _same_matrix(outer, modelview):
      outer = np.eye(4)
    camera = _matrix_array(gpu.projection()) @ modelview @ outer @ bem.depth_matrix(view)
    shader = gpu.shader_id()
    if depth:
      gpu.gl_clear(gpu.GL_DEPTH_BUFFER_BIT)
      gpu.depth_on()
    gpu.enable_shader(shader)
    gpu.texture_slot(0)
    gpu.enable_texture(gpu.default_texture())
    slot = ctypes.c_int(0)
    gpu.uniform(gpu.loc_texture, ctypes.byref(slot), gpu.UNIFORM_INT, 1)
    tint = (ctypes.c_float * 4)(1.0, 1.0, 1.0, self.opacity * self._map_vis)
    gpu.uniform(gpu.loc_color, tint, gpu.UNIFORM_VEC4, 1)
    try:
      matrices = (camera @ pose_matrices([pose for _, pose in drawn], lateral, turn)).astype(np.float32)
      outside = _outside_view(matrices, [buffers[4] for buffers, _ in drawn])
      for (buffers, _), mvp, hidden in zip(drawn, matrices, outside, strict=True):
        if hidden:
          continue
        gpu.uniform_matrix(gpu.loc_mvp, _CMatrix.from_buffer_copy(mvp))
        gpu.bind(buffers)
        gpu.draw_arrays(0, buffers[3])
        gpu.disable_vao()
        gpu.disable_vbo()
    finally:
      gpu.disable_texture()
      gpu.disable_shader()
      if depth:
        gpu.depth_off()

  def _building_tiles(self, which: str = 'buildings'):
    """(_Gpu3d, [(uploaded buffers, pose)]) of one kind of tile mesh to draw this frame: 'buildings', or a scenery
    list ('ground', 'marks', 'solids'). Uploads at most BUILDING_UPLOADS_PER_FRAME new ones of that kind and releases
    every kind of a tile once it is gone; None when there is nothing to draw."""
    underlay = self.map_underlay
    if underlay is None or self._map_vis <= 0.0 or getattr(underlay, 'buildings', None) is None:
      return None
    try:
      tiles = self._tile_meshes(underlay)
    except Exception:
      return None
    gpu = _gpu() if tiles or self._building_gpu else None
    if gpu is None:
      return None
    live = {id(mesh) for mesh, _ in tiles}
    for key in [k for k in self._building_gpu if (k[0] if isinstance(k, tuple) else k) not in live]:
      gpu.release(self._building_gpu.pop(key))
    uploads = BUILDING_UPLOADS_PER_FRAME
    drawn = []
    for mesh, pose in tiles:
      if which == 'buildings':
        key, arrays = id(mesh), (mesh.positions, mesh.colors)
      else:
        extras = getattr(mesh, 'scenery', None)
        if extras is None:
          continue
        key, arrays = (id(mesh), which), getattr(extras, which)
      if key not in self._building_gpu:
        if not len(arrays[0]) or uploads <= 0:
          continue
        self._building_gpu[key] = gpu.upload(*arrays)
        uploads -= 1
      if pose is not None:
        drawn.append((self._building_gpu[key], pose))
    return (gpu, drawn) if drawn else None

  def _map_tiles(self, placed, lateral: float, turn: float, x_max: float) -> None:
    """The road network (every street, so the cross streets show) as asphalt ribbons with curbs. Each tile's strips
    were built once off the render thread; a frame only picks the cells in view, reusing the tile's op list while
    they stay the same, and places the tile with rlgl's CPU transform so all tiles share one draw batch."""
    from openpilot.starpilot.ui.birds_eye_map import pose_matrix
    a = int(MAP_ALPHA * self.opacity * self._map_vis)
    if self._map_colours[0] != a:
      colours = {c: _ccolor(_rgba(MAP_FILL[c], a)) for c in MAP_EDGE}
      colours.update({MAP_EDGE_KEY + c: _ccolor(_rgba(rgb, a)) for c, rgb in MAP_EDGE.items()})
      self._map_colours = a, colours
    colours = self._map_colours[1]
    fallback = colours[4]
    held, kept = self._tile_ops, {}
    gpu = _gpu()
    batched: list = []
    for anchor, pose in placed:
      cells = anchor.drawn
      if not isinstance(cells, MapCells) or not len(cells.centres):
        continue
      # Use the same world-to-car matrix for culling and drawing.
      transform = pose_matrix(*pose, lateral=lateral, turn=turn)
      x, y = (cells.centres @ transform[:2, :2].T + transform[:2, 3]).T
      r = cells.radii
      shown = (x > -MAP_BEHIND - r) & (x < x_max + r) & (np.abs(y) < MAP_BEHIND + x_max * 0.9 + r)
      if not shown.any():
        continue
      picked = np.flatnonzero(shown[cells.cell_of])
      entry = held.get(id(cells))
      if entry is not None and entry[0] is not cells:
        entry = None
      if gpu is not None and cells.triangles is not None:
        if entry is None or entry[4] is None:
          entry = [cells, None, None, None, gpu.upload(cells.triangles, cells.colours)]
        kept[id(cells)] = entry
        if entry[2] is None or not np.array_equal(entry[2], picked):
          entry[2], entry[3] = picked, _cell_runs(cells.firsts, picked)
        batched.append((entry[4], transform, entry[3]))
        continue
      if entry is None or entry[1] != a or not np.array_equal(entry[2], picked):
        calls = cells.calls
        ops = [(func, ptr, n, colours.get(key, fallback)) for func, ptr, n, key in map(calls.__getitem__, picked.tolist())]
        entry = [cells, a, picked, ops, None]
      kept[id(cells)] = entry
      if batched:
        _draw_buffers(gpu, batched, a / 255)
        batched = []
      _raw.rlPushMatrix()
      try:
        _raw.rlLoadIdentity()
        _raw.rlMultMatrixf((ctypes.c_float * 16)(*transform.T.ravel().tolist()))
        _run(entry[3])
      finally:
        _raw.rlPopMatrix()
    if a > 0:
      _draw_buffers(gpu, batched, a / 255)
    for key, gone in held.items():
      if gone[4] is not None and kept.get(key) is not gone:
        gpu.release(gone[4])
    self._tile_ops = kept

  @staticmethod
  def _match_route(lines, parts):
    if not parts:
      return lines
    segs = np.concatenate(parts)
    seg_lo, seg_hi = segs.min(axis=1), segs.max(axis=1)
    out = []
    for line in lines:
      if len(line) < 2:
        out.append(line)
        continue
      d = np.gradient(line, axis=0)
      d /= np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-6)[:, None]
      offset = np.zeros_like(line)
      ok = np.zeros(len(line), dtype=bool)
      for lo in range(0, len(line), 16):  # short runs, each against only the segments boxed around it
        p, pd = line[lo:lo + 16], d[lo:lo + 16]
        inside = np.all((seg_hi > p.min(axis=0) - ROUTE_SNAP_M) & (seg_lo < p.max(axis=0) + ROUTE_SNAP_M), axis=1)
        if not inside.any():
          continue
        a, b = segs[inside, 0], segs[inside, 1]
        ab = b - a
        length2 = np.maximum((ab ** 2).sum(axis=1), 1e-9)
        unit = ab / np.sqrt(length2)[:, None]
        t = np.clip(((p[:, None, :] - a[None]) * ab[None]).sum(axis=2) / length2[None], 0.0, 1.0)
        foot = a[None] + t[..., None] * ab[None]
        dist = np.hypot(*(foot - p[:, None, :]).transpose(2, 0, 1))
        dist[np.abs(pd @ unit.T) < ROUTE_SNAP_COS] = np.inf  # a road the other way (a cross street) is never picked
        best = dist.argmin(axis=1)
        rows = np.arange(len(p))
        hit = dist[rows, best] < ROUTE_SNAP_M
        ok[lo:lo + 16] = hit
        offset[lo:lo + 16][hit] = foot[rows[hit], best[hit]] - p[hit]
      if ok.any():
        kernel = np.ones(9) / 9  # eased, so the line doesn't jog where the nearest road changes
        for c in (0, 1):
          offset[:, c] = np.convolve(np.pad(offset[:, c], 4, mode='edge'), kernel, mode='valid')
        out.append(line + offset)
      else:
        out.append(line)
    return out

  @staticmethod
  def _lane_route(scene, car):
    if len(car) < 2 or len(scene.lanes) < 3 or len(scene.lane_probs) < 3 or not np.all(scene.lane_probs[1:3] >= 0.5):
      return car
    x, y = car.T
    left, right = (np.interp(x, scene.grid, line, left=np.nan, right=np.nan) for line in scene.lanes[1:3])
    width = np.abs(right - left)
    centre = (left + right) * 0.5
    delta = centre - y
    near = np.flatnonzero((np.abs(x) <= 12) & (width >= 2.4) & (width <= 5.0) & (np.abs(delta) <= 9))
    if not len(near):
      return car
    at = near[np.argmin(x[near] ** 2 + y[near] ** 2)]
    dx, dy = car[min(at + 1, len(car) - 1)] - car[max(0, at - 1)]
    if dx <= abs(dy):
      return car
    end = min(scene.draw_distance, 65.0)
    weight = np.clip((end - x) / 20.0, 0, 1) * np.clip((x + 18.0) / 12.0, 0, 1)
    # Release the lane offset as the mapped route branches away from the detected lane.
    weight *= np.clip(1.0 - np.abs(delta - delta[at]) / 3.5, 0, 1)
    valid = (width >= 2.4) & (width <= 5.0) & np.isfinite(delta)
    car[:, 1] += np.where(valid, delta * weight, 0.0)
    return car

  def _route_ops(self, scene, anchor, pose, lateral: float, turn: float, x_max: float, tiles=()) -> list:
    """Draw a continuous route and indicate approximate placement in amber."""
    from openpilot.starpilot.ui.birds_eye_map import to_car
    distance = getattr(self.navigation, 'distance_m', math.nan)
    if self._map_locked and scene.valid and math.isfinite(distance) and distance > 0.:
      # Only use the visible approach. Let the mapped turn take over before the junction.
      reach = min(scene.draw_distance, x_max, 100.)
      if distance > reach + 20. and reach > 12. and scene.path is not None:
        x = scene.grid
        y = scene.path
        if len(scene.lanes) >= 3 and np.all(scene.lane_probs[1:3] >= .5):
          left, right = scene.lanes[1:3]
          width = right - left
          centre = (left + right) * .5
          y = np.where((width >= 2.4) & (width <= 5.) & (np.abs(centre - y) < 1.75), centre, y)
        ok = (x >= 0.) & (x <= reach) & np.isfinite(y)
        if np.count_nonzero(ok) >= 3:
          rgb = _rgba(GPU_ROUTE_RGB, 180 * self.opacity)
          return [_strip(bem.strip_points(*_ribbon(np.column_stack((x[a:b], y[a:b])), 1.35)), rgb)
                  for a, b in bem.valid_runs(ok) if b - a >= 2]
    key = (id(anchor), tuple(id(tile) for tile, _ in tiles))
    if self._route_dense[0] != key:
      lines = [_densify(np.asarray(line, dtype=np.float64), ROUTE_STEP).copy() for _, line in anchor.lines if len(line) >= 2]
      parts = [tile.segments + (np.asarray(pose[:2]) - tile_pose[:2]) for tile, tile_pose in tiles if len(tile.segments)]
      pieces = []
      for points in self._match_route(lines, parts):
        if len(points) > 2:
          original = points.copy()
          for _ in range(3):
            mid = (points[:-2] + points[2:]) * 0.5
            points[1:-1] += 0.5 * (mid - points[1:-1])
          shift = points - original
          points = original + shift / np.maximum(1.0, np.linalg.norm(shift, axis=1, keepdims=True) / 0.7)
        pieces.append(points)
      self._route_dense = key, pieces, anchor, tuple(tile for tile, _ in tiles)
    aligned = self._map_locked
    rgb = GPU_ROUTE_RGB if aligned else (245, 185, 91)
    rgba = _rgba(rgb, 200 * self.opacity)
    ops = []
    for points in self._route_dense[1]:
      car = to_car(points, *pose, lateral, turn)
      shown = (car[:, 0] > -MAP_BEHIND) & (car[:, 0] < x_max)
      for lo, hi in bem.valid_runs(shown):
        if hi - lo >= 2:
          run = car[lo:hi]
          if aligned:
            run = self._lane_route(scene, run)
          ops.append(_strip(bem.strip_points(*_ribbon(run, 1.35)), rgba))
    self._route_approximate = bool(ops) and not aligned
    return ops

  def _boxed_segments(self, anchor, pose, span: float) -> np.ndarray:
    """A tile's segments whose box comes within span of the car. The boxes are worked out once per tile, since a
    min/max over a whole dense tile each time the car moves on was a large share of the render thread."""
    bounds = self._map_bounds.get(id(anchor))
    if bounds is None or bounds[0] is not anchor:
      segments = anchor.segments
      lo, hi = segments.min(axis=1), segments.max(axis=1)
      bounds = anchor, *(np.ascontiguousarray(a) for a in (lo[:, 0], lo[:, 1], hi[:, 0], hi[:, 1]))
      if len(self._map_bounds) >= MAP_BOUNDS_KEEP:
        self._map_bounds = {k: v for k, v in self._map_bounds.items() if any(v[0] is a for a, _ in self._map_placed)}
      self._map_bounds[id(anchor)] = bounds
    _, lo_n, lo_e, hi_n, hi_e = bounds
    north, east = float(pose[0]), float(pose[1])
    keep = lo_n < north + span
    keep &= hi_n > north - span
    keep &= lo_e < east + span
    keep &= hi_e > east - span
    return anchor.segments[keep]

  def _near_segments(self, anchor, pose) -> np.ndarray:
    """A tile's segments within MAP_NEAR of the car, re-selected only after it moves MAP_NEAR_STEP."""
    held = self._map_near.get(id(anchor))
    if held is None or held[0] is not anchor or abs(held[1] - pose[0]) + abs(held[2] - pose[1]) > MAP_NEAR_STEP:
      near = self._boxed_segments(anchor, pose, MAP_NEAR + MAP_NEAR_STEP)  # a long straight segment counts when its box is near
      held = self._map_near[id(anchor)] = (anchor, pose[0], pose[1], near)
    return held[3]

  @staticmethod
  def _exit_road(scene, segments, x, left, right):
    """Acquire the outgoing carriageway while the gyro is still turning.
    Require two consistent edges around the predicted path, and either a parallel divided
    road or enough width for the path to sit on the right half of one two-way road.
    """
    from openpilot.starpilot.ui.birds_eye_map import road_at
    if not (5.0 < right - left < 12.5 and x >= 10. and scene.draw_distance >= x + 10.
            and len(scene.edge_stds) == 2 and all(0. <= v < 1.65 for v in scene.edge_stds)):
      return None
    road = road_at(segments, x=x, max_y=6., max_angle=MAP_MATCH_ANGLE)
    if road is None:
      return None
    y, angle = road
    u, v = (bem.lateral_at(scene.grid, edge, x + 10., math.nan) for edge in scene.edges)
    if not 5. < v - u < 12.5 or abs((v - u) - (right - left)) > 1.55:
      return None
    centre = (left + right) / 2
    heading = math.atan2((u + v) / 2 - centre, 10.)
    path = bem.lateral_at(scene.grid, scene.path, x, math.nan)
    ahead = bem.lateral_at(scene.grid, scene.path, x + 10., math.nan)
    if not (left + 0.8 < path < right - 0.8 and u + 0.8 < ahead < v - 0.8 and
            abs(math.atan2(ahead - path, 10.) - heading) < 0.10 and abs(heading - angle) < 0.20):
      return None
    # Nearby parallel segments support a divided road. Do not lock to a cross street.
    a, b = segments[:, 0], segments[:, 1]
    dx, dy = (b - a).T
    spans = (abs(dx) > 1.) & ((a[:, 0] - x) * (b[:, 0] - x) <= 0.)
    slope = dy[spans] / dx[spans]
    gap = np.abs(a[spans, 1] + (x - a[spans, 0]) * slope - y)
    divided = np.any((gap > 8.) & (gap < 22.) & (np.abs(np.arctan(slope) - angle) < 0.08))
    if not divided:
      # Wide two-way streets have one map line. The path must stay on the right at both samples.
      if not (right - left > 8. and v - u > 8. and 0.65 < path - centre < 3.0 and
              0.65 < ahead - (u + v) / 2 < 3.0 and max(scene.edge_stds) < 1.4):
        return None
    elif right - left >= 10. or v - u >= 10.:
      return None
    turn = heading - angle
    shift = centre - y * math.cos(turn) - x * math.sin(turn)
    return (shift, turn) if abs(shift) < 6. else None

  def _left_exit_fit(self, scene, segments):
    """Register a divided exit in its own tangent frame before it faces the camera."""
    if (len(segments) < 2 or scene.path is None or (scene.v_ego or 0.) < 2. or not self._map_locked):
      return None
    a, b, c = np.interp([18., 24., 30.], scene.grid, scene.path, left=np.nan, right=np.nan)
    heading = math.atan2(c - a, 12.)
    if not (-1.12 < heading < -.11 and math.isfinite(b) and
            abs(math.atan2(c - b, 6.) - math.atan2(b - a, 6.)) < .065):
      return None
    # The inside lane of a two-lane left exit is to the left of its
    # carriageway centre. Match both carriageways, never a single bend.
    cross = b * math.cos(heading) - 24. * math.sin(heading)
    desired = cross + 1.85
    previous, yaw = self._map_shift
    pair = self._divided_exit(segments, -desired, yaw - heading)
    if pair is None:
      return None
    near, slope, _, _, start, end = pair
    if abs(slope) > .15 or start > 12. or end < 40.:
      return None
    turn = yaw - math.atan(slope)
    shift = (desired - (near + desired) / math.hypot(1., slope)) / math.cos(heading)
    if abs(turn) > .2 or abs(shift - previous) > 9.:
      return None
    return max(-4., min(4., shift)), turn

  def _turning_street(self, scene, segments, yaw):
    """Use the outgoing road when the turn has started but edge estimates still span the junction."""
    if not (scene.draw_distance >= 20. and abs(yaw) > .16 and len(segments)):
      return None
    path = np.interp([10., 15., 20.], scene.grid, scene.path, left=np.nan, right=np.nan)
    heading = math.atan2(path[2] - path[0], 10.)
    if not (.25 < abs(heading) < 1.05 and heading * yaw > 0. and
            abs(path[0] + path[2] - 2. * path[1]) < .9):
      return None
    # Require a single unambiguous line spanning both samples. Freeze the gyro heading.
    lateral, turn = self._map_shift
    c, s = math.cos(turn), math.sin(turn)
    a, b = (segments @ np.array([[c, s], [-s, c]])).transpose(1, 0, 2)
    dx, dy = (b - a).T
    ix = (abs(dx) > 1.) & (np.minimum(a[:, 0], b[:, 0]) <= 10.) & (np.maximum(a[:, 0], b[:, 0]) >= 20.)
    slopes = dy[ix] / dx[ix]
    ys = a[ix, 1] + (15. - a[ix, 0]) * slopes
    close = (np.abs(np.arctan(slopes) - heading) < .10) & (np.abs(ys + lateral - path[1]) < 22.)
    if np.count_nonzero(close) != 1:
      return None
    slope, y = float(slopes[close][0]), float(ys[close][0])
    normal = math.hypot(1., slope)
    # The projected distance across the road shrinks in a turn. Only use
    # near edges that actually bracket the outgoing path on the correct half.
    offset = MAP_LANE_OFFSET
    if len(scene.edges) == 2 and len(scene.edge_stds) == 2 and max(scene.edge_stds) < 2.5:
      left, right = (bem.lateral_at(scene.grid, edge, 10., math.nan) for edge in scene.edges)
      width = (right - left) / normal
      measured = (path[0] - (left + right) * .5) / normal
      if 6.5 < width < 12. and 1. < measured < 3.5 and (right - path[0]) / normal > .65:
        offset = min(2.7, max(offset, measured))
    target = float(path[1]) - y - offset * normal
    if abs(target) > 5. or abs(target - lateral) > 3.5 * normal:
      return None
    self._street_fit = (math.atan(slope), y - 15. * slope)
    return (target, turn)

  def _queue_street(self, scene, segments):
    """Measure a stopped multi-lane approach, independent of the predicted path length."""
    if (len(scene.edges) != 2 or len(scene.edge_stds) != 2 or len(scene.lanes) != 4 or
        not all(0. <= v <= 3.75 for v in scene.edge_stds) or len(segments) < 2):
      return None
    # Require two distinct stopped queues, not a single car on a driveway
    # or a moving car crossing in front. Depth comes from the detector.
    near = [o for o in self.objects.shown if o.cls == VEHICLE and 2.5 < o.x < 16. and
            o.alpha > .8 and o.score > .75 and o.unseen < .35 and not (o.side or o.moving or o.crossing)]
    if not any(abs(a.y) < 1.2 and 2.3 < abs(b.y) < 4.5 and abs(b.y - a.y) > 2.1
               and abs(a.x - b.x) < 5. for a in near for b in near):
      return None
    # A broad, nearly parallel edge pair can support pavement when the
    # paint is obscured. Never infer a visible marking from these estimates.
    at = (0., 6., 12.)
    left, right, inner_l, inner_r = [np.interp(at, scene.grid, a) for a in (*scene.edges, *scene.lanes[1:3])]
    widths = right - left
    centre = (left + right) * .5
    lane = (inner_l + inner_r) * .5
    if not (np.all(left < -4.) and np.all(right > 4.) and np.all(np.abs(lane) < 1.)
            and 11. < np.min(widths) and np.max(widths) < 16.5 and np.ptp(widths) < 1.5
            and abs(centre[0]) < 2. and abs(centre[2] - centre[0]) < 1.):
      return None
    heading = math.atan2(lane[2] - lane[0], 12.)
    if abs(heading) > .10 or abs(math.atan2(centre[2] - centre[0], 12.) - heading) > .07:
      return None
    # Do not fill a median. Require one through street under us and a
    # distinct side road crossing it just beyond the queued vehicles.
    a, b = segments.transpose(1, 0, 2)
    dx, dy = (b - a).T
    forward = (np.minimum(a[:, 0], b[:, 0]) <= 6.) & (np.maximum(a[:, 0], b[:, 0]) >= 6.) & (np.abs(dy) < .4 * np.abs(dx))
    slope = dy[forward] / dx[forward]
    intercept = a[forward, 1] - a[forward, 0] * slope
    close = np.abs(intercept) < 14.
    if np.count_nonzero(close) != 1 or abs(dx[forward][close][0]) < 12.:
      return None
    beta = math.atan(float(slope[close][0]))
    offset = float(intercept[close][0]) * math.cos(beta)
    if abs(offset) > 5. or abs(beta - heading) > .21:
      return None
    c, s = math.cos(beta), math.sin(beta)
    ax, ay = a @ [c, s], a @ [-s, c] - offset
    bx, by = b @ [c, s], b @ [-s, c] - offset
    cross = (np.abs(by - ay) > np.maximum(6., 2. * np.abs(bx - ax))) & (np.minimum(ay, by) < .8) & (np.maximum(ay, by) > -.8)
    joints = ax[cross] - ay[cross] * (bx[cross] - ax[cross]) / (by[cross] - ay[cross])
    if not len(joints) or not 12. <= np.min(joints) <= 36.:
      return None
    slopes = (bx[cross] - ax[cross]) / (by[cross] - ay[cross])
    joint = float(np.min(joints))
    at_joint = np.abs(joints - joint) < 1.5
    if (np.min(np.minimum(ay[cross], by[cross])[at_joint]) > -14. or
        np.max(np.maximum(ay[cross], by[cross])[at_joint]) < 14.):
      return None
    fit = (float(centre[0]) - offset / math.cos(heading), heading - beta)
    return fit, beta, offset, min(7.5, float(np.mean(widths)) / 2.), joint, float(np.mean(slopes[at_joint]))

  @staticmethod
  def _queue_pavement(pose, beta, offset, half, joint, slope):
    """Connect the observed edges to the crossing street, in the map tile's frame."""
    from openpilot.starpilot.ui.birds_eye_map import STREET, WIDTHS
    normal = math.hypot(1., slope)
    radius = min(half, .35 * joint)
    north, east, bearing = pose
    c, s = math.cos(beta + bearing), math.sin(beta + bearing)
    sides = []
    for sign in (-1., 1.):
      # A tangent arc between the two curbs, ending inside the cross street.
      y0 = sign * (half + radius)
      x0 = joint + slope * y0 - (WIDTHS[STREET] / 2. + radius) * normal
      theta = np.linspace(0., math.acos(sign * slope / normal), 10)
      arc_x = x0 + radius * np.sin(theta)
      arc_y = y0 - sign * radius * np.cos(theta)
      x = np.r_[-14., -7., arc_x, joint + slope * arc_y[-1]]
      y = np.r_[sign * half, sign * half, arc_y, arc_y[-1]] + offset
      sides.append(np.column_stack((north + c * x - s * y, east + s * x + c * y)))
    return np.stack(sides, axis=1).reshape(-1, 2)

  def _offset_queue(self, scene, segments):
    """Fill a stopped approach with two adjacent queues on the passenger side.

    The opposing carriageway may be separated. Preserve the observed left edge
    and the map transform even when the tile contains only one centreline.
    """
    if len(scene.edges) != 2 or len(scene.lanes) != 4 or not len(segments):
      return None
    cars = [o for o in self.objects.shown if o.cls == VEHICLE and not o.side and not o.crossing and
            3. < o.x < 15. and o.alpha > .75 and o.score > .7 and o.unseen < .3 and
            abs(o.vx) < 2. and abs(o.vy) < 1.5]
    if not any(2.3 < a.y < 4.1 and 4.9 < b.y < 7. and 2.1 < b.y - a.y < 4.2 and
               abs(a.x - b.x) < 3.5 for a in cars for b in cars):
      return None
    left, right, inner_l, inner_r = [np.interp((0., 6., 12.), scene.grid, line)
                                    for line in (*scene.edges, *scene.lanes[1:3])]
    if not (np.all((-4.2 < left) & (left < -1.6)) and np.all((6.6 < right) & (right < 9.5))
            and np.ptp(left) < 1. and np.ptp(right) < 1. and np.max(np.abs(inner_l + inner_r)) < 1.6):
      return None
    shift, turn = self._map_shift
    c, s = math.cos(turn), math.sin(turn)
    a, b = (segments @ np.array([[c, s], [-s, c]]) + [0., shift]).transpose(1, 0, 2)
    dx, dy = (b - a).T
    along = (np.minimum(a[:, 0], b[:, 0]) <= 6.) & (np.maximum(a[:, 0], b[:, 0]) >= 6.) & (abs(dy) < .2 * abs(dx))
    if not np.any(along & (abs(a[:, 1]) < 4.) & (abs(b[:, 1]) < 4.)):
      return None
    across = (abs(dy) > np.maximum(12., 4. * abs(dx))) & (np.minimum(a[:, 1], b[:, 1]) < 2.) & (np.maximum(a[:, 1], b[:, 1]) > 12.)
    slopes = dx[across] / dy[across]
    joints = a[across, 0] - slopes * a[across, 1]
    valid = np.flatnonzero((joints > 15.) & (joints < 36.))
    if not len(valid):
      return None
    i = valid[np.argmin(joints[valid])]
    centre = float(np.mean(left + right)) * .5
    half = float(np.mean(right - left)) * .5
    offset = centre - shift
    return self._map_shift, -turn, offset, half, float(joints[i] + slopes[i] * centre), float(slopes[i])

  def _queue_alignment(self, scene, segments, dt, turning, weak, target):
    now = self.clock()
    held = self._approach
    if (self.gpu_render or not scene.valid or not self._map_locked or not self._map_placed or
        scene.v_ego is None or not 0. < dt <= .25 or not math.isfinite(scene.v_ego) or
        (held is not None and not any(a is held.anchor for a, _ in self._map_placed))):
      self._approach = None
      return target
    stopped = abs(scene.v_ego) < .5
    if (not turning and weak and stopped and target is not None and
        (held is None or now - held.checked >= .2)):
      if held is not None:
        held.checked = now
      measured = self._queue_street(scene, segments)
      offset_queue = measured is None
      if offset_queue:
        measured = self._offset_queue(scene, segments)
      if measured is not None:
        fit, *geometry = measured
        if held is None:
          anchor, pose = self._map_placed[0]
          self._approach = _Approach(anchor, self._queue_pavement(pose, *geometry), fit, now, now, now, asymmetric=offset_queue)
          return target
        if abs(held.correction[0] - fit[0]) < 1.25 and abs(held.correction[1] - fit[1]) < .05:
          held.seen = now
    if held is None:
      return target
    if held.asymmetric and stopped and not turning:
      if not held.island_length:
        queue = [o.x for o in self.objects.shown if o.cls == VEHICLE and 4. < o.x < 14. and
                 abs(o.y) < 4. and not o.crossing and not o.side and abs(o.vx) < 1.5 and o.score > .75]
        if queue:
          held.island_length = max(queue) + LEAD_LENGTH + 1.
      # A lane behind a divider requires several observations of oncoming motion.
      if any(o.cls == VEHICLE and not o.crossing and not o.side and 1. < o.x < 23.
             and -12. < o.y < -5. and o.vx < -3. and abs(o.vy) < .7 * abs(o.vx)
             and o.score >= .55 and o.unseen < .21 for o in self.objects.shown):
        if now - held.opposing_seen > .45:
          held.opposing_since = now
        held.opposing_seen = now
      if held.opposing_since is not None and held.opposing_seen - held.opposing_since > .25:
        held.opposing_alpha = min(1., held.opposing_alpha + dt / .6)
    held.distance += max(0., scene.v_ego) * dt
    # Keep the measured pavement fixed in world space as the queue moves.
    # Do not reattach it to the new street when the car turns.
    if held.distance > 38. or (now - held.seen > 3. and held.distance < 1.) or now - held.seen > 35.:
      held.opacity -= dt / .7
    elif held.seen - held.since >= .45:
      held.opacity = min(1., held.opacity + dt / .60)
    elif now - held.seen > .4:
      self._approach = None
      return target
    if held.opacity < 0.:
      self._approach = None
      return target
    if target is None or not weak or turning:
      return target
    weight = held.opacity * max(0., min(1., (17. - held.distance) / 10.))
    return tuple(a + weight * (b - a) for a, b in zip(target, held.correction, strict=True))

  def _opposing_surface(self, points, weight):
    """Continue the stopped queue's world-space curb to the opposite lanes."""
    held = self._approach
    if held is None or not held.asymmetric or held.opposing_alpha <= 0.:
      return []
    start, other = points[:2]
    width = np.linalg.norm(other - start)
    if not 8. < width < 15.:
      return []
    across = (other - start) / width
    forward = np.array([across[1], -across[0]])
    length = float(np.dot(points[-2] - start, forward))
    if length < 18.:
      return []
    # Two opposing lanes and a tapered central island. Stop before the crossing.
    lane = min(3.8, width / 3.)
    alpha = 255. * weight * held.opposing_alpha * self._map_vis * self.opacity
    def band(lo, hi, end, rgb, taper=False):
      x = np.array([0., end - 1., end - .35, end])
      centre = start + x[:, None] * forward + .5 * (lo + hi) * across
      half = (.5 * (hi - lo)) * across
      if taper:
        half = np.array([1., 1., .75, .2])[:, None] * half
      return _strip(np.stack((centre - half, centre + half), axis=1).reshape(-1, 2), _rgba(rgb, alpha))
    end = min(length - 6., 14. + held.island_length)
    return [band(-2.85 * lane, .25 * lane, length, ROAD),
            band(-.40 * lane, .26 * lane, end, (91, 98, 102), True),
            band(-.34 * lane, .20 * lane, end - .2, (34, 62, 48), True)]

  def _approach_strip(self):
    held = self._approach
    if held is not None and held.opacity > 0.:
      from openpilot.starpilot.ui.birds_eye_map import to_car
      for anchor, pose in self._map_placed:
        if anchor is held.anchor:
          return to_car(held.points, *pose, *self._map_shift), held.opacity
    return None

  def _supports_exit(self, centre, heading):
    """The matched street must still run between both measured edges."""
    if not len(self._map_segments):
      return False
    lateral, turn = self._map_shift
    c, s = math.cos(turn), math.sin(turn)
    a, b = (self._map_segments @ np.array([[c, s], [-s, c]])).transpose(1, 0, 2)
    dx, dy = (b - a).T
    ix = (np.minimum(a[:, 0], b[:, 0]) <= 5.) & (np.maximum(a[:, 0], b[:, 0]) >= 15.)
    slope = dy[ix] / dx[ix]
    y = a[ix, 1] + (10. - a[ix, 0]) * slope + lateral
    return np.count_nonzero((np.abs(y - centre) < 2.) & (np.abs(np.arctan(slope) - heading) < .22)) == 1

  def _exit_surface(self, scene, dt):
    """Use nearby observed pavement where nominal map widths miss a turning apron."""
    now = self.clock()
    if not self._map_locked or not scene.valid or dt > .25 or dt < 0.:
      self._exit_at = -math.inf
    elif self._street_fit is not None:
      self._exit_at = now
    if (not self._map_locked or self.gpu_render or not scene.valid or not 0. < dt <= .25 or
        not 0. <= now - self._exit_at <= 3. or scene.draw_distance < 16.):
      self._exit_width = None
      return
    # Don't follow one noisy edge through the junction. Both must bracket
    # the path, give a consistent width and agree with the outgoing heading.
    measured = None
    if len(scene.edges) == len(scene.edge_stds) == 2 and all(0. <= v <= 1.8 for v in scene.edge_stds):
      left, right, path = [np.interp([0., 5., 10., 15.], scene.grid, a) for a in (*scene.edges, scene.path)]
      span = right - left
      mid = (right + left) * .5
      angle = math.atan2(mid[3] - mid[1], 10.)
      along = math.atan2(path[3] - path[1], 10.)
      if (abs(angle) < .4 and abs(angle - along) < .18 and 7.5 < min(span) and max(span) < 12.
          and np.ptp(span) < 1.6 and (right[1:] - path[1:] > .7).all() and (path[1:] - left[1:] > 2.).all()
          and left[0] < -2. and right[0] > 1. and self._supports_exit(mid[2], angle)):
        measured = np.stack((left, right))
    if self._exit_width is None:
      if measured is not None and np.isfinite(measured).all():
        self._exit_width = (now, measured, 0.)
      return
    stamp, edges, weight = self._exit_width
    if measured is not None and np.isfinite(measured).all():
      edges = edges + (measured - edges) * -math.expm1(-dt / .15)
      self._exit_width = now, edges, min(1., weight + dt / .30)
    elif 0. <= now - stamp <= .25:
      self._exit_width = stamp, edges, max(0., weight - dt / .25)
    else:
      self._exit_width = None

  def _exit_strip(self):
    if self._exit_width is None:
      return None
    _, (left, right), weight = self._exit_width
    if weight <= 0.:
      return None
    # Restrict the fill to the supported central span and taper at the ends.
    x = np.array([-6., -3., 0., 5., 10., 15.])
    a = np.r_[left[0], left[0], left]
    b = np.r_[right[0], right[0], right]
    mid = (a + b) * .5
    half = (b - a) * .5 * np.array([.45, .75, .85, .85, .75, .45])
    return bem.strip_points(np.column_stack((x, mid - half)), np.column_stack((x, mid + half))), weight

  def _aligned_pose(self, pose):
    if pose is None or self._along == (0., 0.):
      return pose
    north, east, bearing = pose
    x, y = self._along
    theta = bearing - self._map_shift[1]
    c, s = math.cos(theta), math.sin(theta)
    return north - c * x + s * y, east - s * x - c * y, bearing

  def _hold_tangent(self, old, dt, yaw):
    """A street constrains translation across it. Carry the other component with the gyro."""
    if not self._map_locked or self.gpu_render or not 0. < dt <= .25 or not math.isfinite(yaw):
      self._along = (0., 0.)
      return
    x, y = self._along
    if self._street_fit is None:
      if x or y:
        decay = math.exp(-dt / .7)
        c, s = math.cos(yaw), math.sin(yaw)
        self._along = (decay * (c * x + s * y), decay * (c * y - s * x)) if math.hypot(x, y) > .01 else (0., 0.)
      return
    h = self._street_fit[0]
    along = x * math.cos(h + yaw) + (y + old) * math.sin(h + yaw) - self._map_shift[0] * math.sin(h)
    along = min(3., max(-3., along))
    self._along = along * math.cos(h), along * math.sin(h)

  @staticmethod
  def _parallel_match(segments, road, x, centre, heading, previous):
    """Keep the registered carriageway when raw GPS crosses a median."""
    y, angle = road
    offset, turn = previous
    c, s = math.cos(turn), math.sin(turn)
    error = y * c + x * s + offset - centre
    # No extra geometry search for small updates or ambiguous junctions.
    if not (8. < abs(error) < 21. and abs(turn) < .18 and abs(angle + turn - heading) < .16):
      return road
    a, b = segments.transpose(1, 0, 2)
    dx, dy = (b - a).T
    spans = (np.minimum(a[:, 0], b[:, 0]) <= x) & (np.maximum(a[:, 0], b[:, 0]) >= x) & (abs(dx) > 14.)
    slopes = dy[spans] / dx[spans]
    ys = a[spans, 1] + (x - a[spans, 0]) * slopes
    angles = np.arctan(slopes)
    gap = np.abs(ys - y)
    aligned = (np.abs(angles - angle) < .105) & (np.abs(angles + turn - heading) < .13)
    possible = aligned & (gap > 8.) & (gap < 21.) & (np.abs(ys) < MAP_MATCH_Y)
    possible &= np.abs(ys * c + x * s + offset - centre) < 2.4
    idx = np.flatnonzero(possible)
    if len(idx) != 1:
      return road
    i = idx[0]
    return float(ys[i]), float(angles[i])

  def _shown_road(self, scene):
    """The scene with the road lines as last drawn: the road is rebuilt at most every GEOMETRY_INTERVAL, and the map
    must follow that road, not newer lines not yet on screen."""
    shown = self._road_shown
    if shown is None or not 0. <= self.clock() - shown[4] <= 2 * GEOMETRY_INTERVAL:
      return scene
    arrays, lanes, edges, ystds = shown[:4]
    if lanes != len(scene.lanes) or edges != len(scene.edges) or ystds != len(scene.lane_ystds):
      return scene
    probs, lane_stds, edge_stds = arrays[1 + lanes + edges:4 + lanes + edges]
    return replace(scene, grid=arrays[0], lanes=list(arrays[1:1 + lanes]), edges=list(arrays[1 + lanes:1 + lanes + edges]),
                   lane_probs=probs, lane_stds=lane_stds, edge_stds=edge_stds)

  def _map_alignment(self, scene, placed) -> tuple[float, float]:
    """Register the whole underlay once per frame, keeping camera tracks in car coordinates."""
    from openpilot.starpilot.ui.birds_eye_map import ALIGN_X, road_at, to_car
    scene = self._shown_road(scene)
    self._map_near = {key: held for key, held in self._map_near.items() if any(held[0] is a for a, _ in placed)}
    parts = [to_car(near.reshape(-1, 2), *pose).reshape(-1, 2, 2)
             for anchor, pose in placed if len(near := self._near_segments(anchor, pose))]
    segments = np.concatenate(parts) if parts else np.empty((0, 2, 2))
    self._map_segments = segments
    self._map_placed = placed
    target = None
    old = self._map_shift[0]
    model_x = min(ALIGN_X, scene.draw_distance - 1.0)
    left = right = math.nan
    if scene.valid and len(scene.edges) == 2 and model_x >= 3.0:
      left, right = (bem.lateral_at(scene.grid, edge, model_x, math.nan) for edge in scene.edges)
    now = self.clock()
    # Keep the measured gyro turn through junctions. The nearest map line can be a side street.
    bearing = placed[0][1][2] if placed else None
    previous, stamp = getattr(self, '_alignment_sample', (None, now))
    self._alignment_sample = bearing, now
    dt = now - stamp
    if bearing is not None and previous is not None and 0.0 < dt <= 0.5:
      if abs(math.remainder(bearing - previous, math.tau)) > 0.10 * dt:
        self._turn_hold_until = now + 0.35
    turning = now < getattr(self, '_turn_hold_until', -math.inf)
    uncertain = len(scene.edge_stds) >= 2 and not all(0.0 <= std <= 1.0 for std in scene.edge_stds[:2])
    weak = uncertain and (len(scene.lane_probs) < 3 or not all(p >= 0.5 for p in scene.lane_probs[1:3]))
    exiting = (turning and self._map_locked and not self.gpu_render and scene.valid and math.isfinite(left))
    if exiting:
      target = self._exit_road(scene, segments, model_x, left, right)
      if bearing is not None and previous is not None and math.remainder(bearing - previous, math.tau) < 0.:
        tangent = self._left_exit_fit(scene, segments)
        if tangent is not None:
          lateral, turn = tangent
          target = old + max(-18. * dt, min(18. * dt, lateral - old)), turn
      if target is None and bearing is not None and previous is not None and 0. < dt <= .25:
        target = self._turning_street(scene, segments, math.remainder(bearing - previous, math.tau) / dt)
    source = 'exit' if target is not None else 'none'
    if target is not None:
      self._camera_match_at = now
    elif not self.gpu_render and not uncertain and not turning and math.isfinite(left) and math.isfinite(right) and 4.0 < right - left < 40.0:
      centre = 0.0 if self.gpu_render else (left + right) / 2  # the GPU map: the road's centre line under the car
      road = road_at(segments, x=model_x, max_y=MAP_MATCH_Y, max_angle=MAP_MATCH_ANGLE)
      if road is not None:
        heading = self._road_heading(scene, model_x)
        if (self._map_locked and 0. < dt <= .25 and now - getattr(self, '_camera_match_at', -math.inf) < .5
            and right - left < 12.5):
          road = self._parallel_match(segments, road, model_x, centre, heading, self._map_shift)
        y, angle = road
        turn = heading - angle
        # Rotate around the car, using the same matrix as the tile renderer.
        target = (centre - y * math.cos(turn) - model_x * math.sin(turn), turn)
        self._camera_match_at = self.clock()
        source = 'camera'
    else:  # the GPU map, or no model road: the road at the car itself, nearest to its GPS position (curves can't
      # swap it for a neighbour the way a match 12 m ahead can)
      road = road_at(segments, x=0.0, max_y=MAP_MATCH_Y, max_angle=MAP_MATCH_ANGLE)
      held = not self.gpu_render and self._map_locked and \
        self.clock() - getattr(self, '_camera_match_at', -math.inf) < MAP_CAMERA_HOLD_S
      if not self.gpu_render and turning and self._map_locked:
        target = self._map_shift if road is not None else None
        source = 'turn' if road is not None else 'none'
      elif road is not None and held:
        target = self._map_shift
        source = 'held'
      elif road is not None:
        source = 'gps'
        y, angle = road
        offset = 0.0 if self.gpu_render else MAP_LANE_OFFSET
        turn = 0.0 if self.gpu_render or turning or weak else -angle
        if not self.gpu_render and uncertain and not weak and not turning and model_x >= 3.0:
          turn = self._road_heading(scene, model_x) - angle
        target = (-offset - y, turn)
    # An unmapped parking aisle is not the next parallel street. Keep the
    # measured GPS pose when there's no plausible road under the camera.
    if (not self.gpu_render and target is not None and weak and (scene.v_ego or 0.) < 6.
        and abs(target[0]) > 6.):
      target = (0., 0.)
      source = 'lot'
    if (not self.gpu_render and now <= self._aisle_until and self._aisle is not None and
        scene.valid and weak and (scene.v_ego or 0.) < 5.5 and math.isfinite(left) and math.isfinite(right)):
      # The minor road here runs down a central aisle. The street lane
      # offset would place the ego vehicle in the left row of parked cars.
      road = road_at(segments, x=7., max_y=4.5, max_angle=.32)
      if road is not None:
        y, angle = road
        turn = self._aisle[3] - angle
        centre = max(-1., min(1., (left + right) / 2.))
        if abs(turn) < .2:
          target = (centre - y * math.cos(turn) - 7. * math.sin(turn), turn)
          source = 'aisle'
    target = self._queue_alignment(scene, segments, dt, turning, weak, target)
    target, source = self._confirm_jump(target, source, now)
    if target is not None:
      if self._map_locked:
        self.stats.maximum("match_delta_max_m", abs(target[0] - self._map_shift[0]))
      if not self._map_locked and (self.gpu_render or self._map_vis <= 0.):
        self._map_shift = target
        self._shift_settling = self._turn_settling = self._acquiring = False
        self._switch = now
      else:
        lateral, angle = self._map_shift
        # A big correction is a new road: glide onto it, then track it.
        miss, twist = abs(target[0] - lateral), abs(target[1] - angle)
        if source not in ('held', 'turn'):
          self._acquiring = miss >= MAP_TRACK_LATERAL or twist >= MAP_TRACK_TURN or (
            self._acquiring and (miss > MAP_SHIFT_DEADBAND or twist > MAP_TURN_DEADBAND))
        tracking = source == 'camera' and self._align_source == 'camera' and not self._acquiring
        rate = GPU_MAP_ALIGN_RATE if self.gpu_render else MAP_TRACK_RATE if tracking else MAP_ALIGN_RATE
        if exiting and target != self._map_shift:
          rate = 0.21
        if not self.gpu_render and dt > 0.0:
          rate = 1.0 - (1.0 - rate) ** (20 * min(dt, 0.25))
        delta = (target[1] - angle) * rate
        if exiting and 0. < dt <= .25:
          # A small turn error can put distant cars across a median.
          # Reduce lag for small corrections when both edges and path agree.
          faster = (target[1] - angle) * (1. - 0.55 ** (20 * dt))
          delta = math.copysign(max(abs(delta), min(abs(faster), .20 * dt)), delta)
        step = (target[0] - lateral) * rate
        if not self.gpu_render and dt > 0.:
          held = min(dt, .25)
          if source == 'exit':
            speed, spin, band, turn_band = MAP_EXIT_SHIFT_SPEED, MAP_EXIT_TURN_SPEED, MAP_SHIFT_DEADBAND, 0.
          elif tracking:
            speed, spin, band, turn_band = MAP_TRACK_SHIFT_SPEED, MAP_TRACK_TURN_SPEED, MAP_TRACK_SHIFT_DEADBAND, MAP_TRACK_TURN_DEADBAND
          else:
            speed, spin, band, turn_band = MAP_SHIFT_SPEED, MAP_TURN_SPEED, MAP_SHIFT_DEADBAND, MAP_TURN_DEADBAND
          # Small match noise leaves the map still; a real correction is followed all the way.
          self._shift_settling = _settling(target[0] - lateral, band, self._shift_settling)
          self._turn_settling = _settling(target[1] - angle, turn_band, self._turn_settling)
          step = max(-speed * held, min(speed * held, step)) if self._shift_settling else 0.
          delta = delta if self._turn_settling else 0.
          delta = max(-spin * held, min(spin * held, delta))
        if not self.gpu_render:
          if source != self._align_source or not self._map_locked or not 0. < dt <= .25:
            self._switch = now
          ramp = min(1., max(0., (now - self._switch + .5 * min(dt, .25)) / MAP_SWITCH_RAMP_S)) if dt > 0. else 1.
          step *= ramp
          delta *= ramp
        self._map_shift = lateral + step, angle + delta
      self._map_locked, self._map_lock_at = True, now
    moving = scene.v_ego is not None and scene.v_ego > 2.0
    if self._map_locked and moving and now - self._map_lock_at > MAP_LOCK_LOST_S:
      self._map_locked = False
    if self._map_locked:
      self.stats.count(source)
    self._align_source = source
    yaw = math.remainder(bearing - previous, math.tau) if bearing is not None and previous is not None else math.nan
    self._lot_yaw = yaw if math.isfinite(yaw) and 0. < dt <= .25 and abs(yaw) < .2 else 0.
    self._hold_tangent(old, dt, yaw)

    if self._along != (0., 0.):
      self._map_placed = [(tile, self._aligned_pose(pose)) for tile, pose in placed]
      c, s = math.cos(self._map_shift[1]), math.sin(self._map_shift[1])
      x, y = self._along
      self._map_segments = segments + [c * x + s * y, c * y - s * x]
    self._exit_surface(scene, dt)
    return self._map_shift

  def _check_buildings(self, now) -> None:
    """The car and the cars the camera sees are on the road: one drawn inside a building means the map is off here."""
    underlay = self.map_underlay
    if underlay is None or self._map_vis <= 0.:
      self._ego_in_building, self._cars_in_buildings = False, 0
      return
    if 0. <= now - self._buildings_checked < BUILDING_CHECK_S:
      return
    self._buildings_checked = now
    from openpilot.starpilot.ui.birds_eye_map import in_buildings
    cars = [(o.x, o.y) for o in self.objects.shown if o.cls == VEHICLE and o.alpha > .3 and o.unseen < .3 and not o.side]
    try:
      hits = in_buildings(self._tile_meshes(underlay), [(0.0, 0.0), *cars], *self._map_shift)
    except Exception:
      return
    self._ego_in_building, self._cars_in_buildings = hits[0], sum(hits[1:])
    if self._ego_in_building or self._cars_in_buildings >= BUILDING_CARS:
      self._building_conflict_until = now + BUILDING_HOLD_S
      self.stats.maximum('cars_in_buildings_max', self._cars_in_buildings)

  def _confirm_jump(self, target, source, now):
    """A match far from the drawn map holds the map where it is, faded, until the same match repeats."""
    underlay = self.map_underlay
    pose_error = getattr(underlay, 'pose_error_m', None)
    fix_age = getattr(underlay, 'fix_age_ms', None)
    doubt = ((pose_error is not None and math.isfinite(pose_error) and pose_error > MAP_DOUBT_POSE_M) or
             (fix_age is not None and math.isfinite(fix_age) and fix_age > MAP_DOUBT_FIX_S * 1000.))
    far = (target is not None and self._map_locked and not self.gpu_render and source in ('camera', 'gps') and
           abs(target[0] - self._map_shift[0]) > MAP_JUMP_M)
    if not far:
      self._map_jump = None
    else:
      if self._map_jump is None or abs(target[0] - self._map_jump[0]) > MAP_JUMP_AGREE_M:
        self._map_jump = (target[0], now)
      else:
        self._map_jump = (target[0], self._map_jump[1])
      if now - self._map_jump[1] < MAP_JUMP_CONFIRM_S:
        target, source, doubt = self._map_shift, 'held', True
      else:
        doubt = True
    self._map_doubt = doubt or now < self._building_conflict_until
    return target, source

  def _ego_ground(self) -> None:
    """The ego's shadow and front tyres, drawn on the road during the ground pass (meters)."""
    _run(self._shadows([(EGO_FRONT - EGO_LENGTH / 2, 0.0, 0.0)]))
    _run(self._front_tyres(self.scene.steering_deg))

  def _front_tyres(self, steering_deg: float) -> list:
    """Ground ops: the front tyres just outboard of the body, turned with the steering wheel so they show in a turn."""
    angle = round(bem.ego_wheel_angle(steering_deg), 2)
    alpha = 255 * self.opacity

    def build():
      def track(x):  # the tyre's outer wall a hair outboard of the body there
        return float(_car_width((x - (EGO_FRONT - EGO_LENGTH / 2)) / (EGO_LENGTH / 2), EGO_WIDTH / 2)) - TIRE_WIDTH / 2 + 0.04
      return [_fan(bem.segment_quad(x, side * track(x), turn, TIRE_LENGTH, TIRE_WIDTH), _rgba(TIRE, alpha))
              for x, turn in ((FRONT_AXLE, angle),) for side in (-1, 1)]
    return self._cached('tyres', (angle, alpha), build)

  def _lane_change_ghost(self, scene) -> list:
    """Ground ops. While the model's lane change is pending or under way, an outline of the ego car one lane over
    on that side: dim before the change starts, green once it does, red when that side's blind spot is set."""
    state, side = scene.lane_change_state, scene.lane_change_direction
    if state == 0 or side == 0:
      return []
    width = round(bem.lane_width(scene.lanes, scene.grid, EGO_FRONT, side), 1)
    blocked = scene.left_blindspot if side < 0 else scene.right_blindspot
    rgb, alpha = (GHOST_BLOCKED, 0.6) if blocked else (GHOST_GO, 0.5) if state >= 2 else (GHOST_PRE, 0.24)

    def build():
      outline = car_plan(EGO_FRONT - EGO_LENGTH / 2, side * width, 0.0, EGO_LENGTH, EGO_WIDTH)
      fill = 60 if rgb == GHOST_PRE else 40
      return [_fan(outline, _rgba(rgb, fill * alpha * self.opacity)),
              _strip(bem.ring_strip(outline, GHOST_OUTLINE), _rgba(rgb, 255 * alpha * self.opacity))]
    return self._cached('ghost', (self.opacity, side, width, rgb, alpha), build)

  @staticmethod
  def _passing_offset(scene, obj, cx, cy, heading):
    """Reduce inward bias as a neighbouring car passes the narrow camera edge."""
    if (obj.side or obj.crossing or not obj.moving or obj.score < .8 or obj.vx <= 10. or
        not 3. < obj.x < 10. or abs(heading) >= .15 or obj.y * cy <= 0. or
        (scene.v_ego or 0.) <= 12. or scene.lane_change_state or abs(obj.vy) >= 1.2):
      return cy
    # Use the continuous track bearing. The last camera ray can disappear
    # between packets as its predicted depth passes the near cutoff.
    bearing = abs(obj.y) / obj.x
    if not (.35 < bearing < .8 and len(scene.lanes) == 4 and len(scene.lane_probs) >= 3
            and min(scene.lane_probs[1:3]) > .8):
      return cy
    edge = bem.lateral_at(scene.grid, scene.lanes[1 if cy < 0. else 2], cx, math.nan)
    gap = abs(cy) - abs(edge)
    # Release before the centre crosses the line. Never move a track from
    # inside our lane to the adjacent one, even if the display pose lags.
    if not (cy * edge > 0. and 1.3 < abs(edge) < 2.3 and .2 < gap < 1.35 and abs(obj.y) > abs(edge) + .2):
      return cy
    weight = min(1., (bearing - .35) / .08, (.8 - bearing) / .16, (gap - .2) / .28,
                 (10. - obj.x) / 2., obj.x - 3., (1.2 - abs(obj.vy)) / .45)
    return cy + math.copysign(min(1.35 - gap, bearing * 1.3, .55) * weight, cy)

  def _vehicle_pose(self, scene, obj, x: float, y: float, heading: float, *, lead=False) -> tuple[float, float, float]:
    """Keep a single display pose across changes of lead source. x is the rear bumper."""
    if not obj.track_id or obj.side or obj.crossing:
      return x + LEAD_LENGTH / 2, y, heading
    now = self.clock()
    previous = self._vehicle_history.get(obj.track_id)
    # A closing camera track at a different range can briefly match a new lead.
    # Do not carry an opposing pose through a sideways turn into the lead.
    if lead and previous is not None and obj.vx < -2.8 and abs(obj.x - x) > 3.5 and math.cos(previous[2] - heading) < -.7:
      previous = None
    # A new range from a different source can be several metres away. Ease the correction
    # in the track's direction of motion. Never delay a closer lead while braking.
    speed = scene.v_ego or 0.
    # Use measured ground motion. Parked cars and neighbouring lanes can be on either side.
    approaching = (not lead and obj.vx < -2.8 and abs(obj.vy) < abs(obj.vx) and obj.score >= 0.65)
    if approaching and ((now < getattr(self, '_turn_hold_until', -math.inf) and obj.vx > -6.) or
                        (self._aisle is not None and x > 16. and obj.vx > -6.) or
                        (x > 40. and speed < 13. and obj.vx > -8. and abs(y) < 5.)):
      # Range noise can mimic one oncoming observation for a parked car.
      # A weak reversal needs sustained motion before we flip the body.
      _, since = self._closing_since.get(obj.track_id, (now, now))
      self._closing_since[obj.track_id] = now, since
      approaching = now - obj.unseen - since >= .45
    else:
      self._closing_since.pop(obj.track_id, None)
    # Crossing a range or timeout boundary while coasting is not a new motion measurement.
    if approaching and obj.unseen > .01 and previous is not None:
      at, old_x, old_heading = previous
      if 0. < now - at <= .25 and abs(old_x - x) < 7. and math.cos(old_heading) > 0.:
        approaching = False
    road_angle = heading
    if approaching:
      # A truncated silhouette can appear to move sideways just as it leaves the image.
      # Use the local road tangent for a weak longitudinal velocity estimate.
      heading = math.atan2(obj.vy, obj.vx) if obj.vx <= -5. or abs(obj.vy) < 1. else heading + math.pi
    elif obj.vx > 3. and obj.score >= 0.8 and obj.unseen <= 0.32:
      heading = math.atan2(obj.vy, obj.vx)
    if not lead and 0. < x < 55. and 2. < abs(y) < 6.5 and abs(obj.vx) > 3.:
      axis = road_angle + (math.pi if approaching else 0.)
      error = math.remainder(heading - axis, math.tau)
      if abs(error) < math.radians(35):
        heading = axis + error * min(1., max(0., (abs(error) - math.radians(27)) / math.radians(8)))
    if previous is not None:
      at, old_x, old_heading = previous
      dt = now - at
      if 0. < dt <= 0.25 and abs(old_x - x) < 7.:
        predicted = old_x + (obj.vx - speed) * dt
        if approaching and x > 8.:
          bound = max(0.35, 9.0 * dt)
          x = predicted + max(-bound, min(bound, x - predicted))
        elif obj.moving and x > 8. and not (scene.braking or scene.hard_brake):
          bound = max(0.2, 5.0 * dt)
          x = predicted + max(-bound, min(bound, x - predicted))
        if approaching and obj.unseen > 0.1 and math.cos(old_heading) < 0.:
          heading = old_heading
        if not lead and math.cos(old_heading) < 0. and not approaching:
          if obj.vx < (4.5 if speed < 10. and x > 15. else 1.):
            heading = old_heading
          elif obj.vx < 4.5 and abs(obj.vy) < 2. and math.cos(heading - old_heading) < -.7:
            # Follow the road tangent through the bend without interpolating
            # between opposite directions as the range estimate settles.
            heading += math.pi
        if approaching and math.cos(old_heading) > 0.:
          old_heading += math.pi
        heading = old_heading + max(-2.2 * dt, min(2.2 * dt, math.remainder(heading - old_heading, math.tau)))
    if not approaching and obj.ray is not None and obj.score >= 0.8 and obj.unseen <= 0.32 and speed > 1.5 and 3. < x < 35.:
      weight = min(1., (35. - x) / 8.)
      y += max(-5., min(5., obj.ray * x - y)) * weight
    if not lead and self._map_locked:
      parked = self._driveway_pose(obj, now, x, y, heading)
      if parked is not None:
        self._vehicle_history[obj.track_id] = now, x, parked[2]
        return parked
    self._vehicle_history[obj.track_id] = now, x, heading
    return x + LEAD_LENGTH / 2, y, heading

  def _crossing_angle(self, x, y, direction):
    """Use agreement between nearby, aligned transverse roads for orientation only."""
    angle = direction * math.pi / 2
    if not self._map_locked or self._map_vis < .9 or not len(self._map_segments):
      return angle
    shift, turn = self._map_shift
    c, s = math.cos(turn), math.sin(turn)
    a, b = (self._map_segments @ np.array([[c, s], [-s, c]]) + [0., shift]).transpose(1, 0, 2)
    dx, dy = (b - a).T
    ok = (np.abs(dy) > 12.) & (np.abs(dx) <= .42 * np.abs(dy))
    ok &= (np.minimum(a[:, 1], b[:, 1]) - 2. < y) & (np.maximum(a[:, 1], b[:, 1]) + 2. > y)
    slope = dx[ok] / dy[ok]
    at = a[ok, 0] + (y - a[ok, 1]) * slope
    slope = slope[np.abs(x - at) <= 8.]
    if not len(slope) or np.ptp(slope) > .14:
      return angle
    return angle - math.atan(float(slope.mean()))

  @staticmethod
  def _crossing_lead(scene, lead, profiles):
    """The reflection can be on the front bumper of a car crossing sideways."""
    if (scene.hard_brake or lead.braking or scene.v_ego is None or not -.2 < scene.v_ego < 6. or
        abs(lead.v_rel + scene.v_ego) > 3. or not 6. < lead.d_rel < 32.):
      return None
    matches = []
    for o in profiles:
      if (o.unseen > .46 or o.score < .60 or o.alpha < .55 or abs(o.vy) > 5. or
          abs(o.y - lead.y) > 2.35 or abs(o.x - lead.d_rel - EGO_FRONT) > max(3.2, .24 * lead.d_rel)):
        continue
      matches.append(o)
    return matches[0] if len(matches) == 1 else None

  def _stopped_side(self, scene, lead, now):
    """A stopped return beside our path can be the side of a parked car."""
    frame, _ = self.objects.sample
    if (frame is None or frame.shed or lead is None or scene.hard_brake or lead.braking or
        scene.v_ego is None or not abs(scene.v_ego) < .5 or not abs(lead.v_rel) < .6 or
        not 6. < lead.d_rel < 18. or not 1. < abs(lead.y) < 3.):
      self._stopped_profile = None
      return None
    x = lead.d_rel + EGO_FRONT + LEAD_WIDTH / 2
    last = self._stopped_profile
    if last is not None and (not 0. <= now - last[0] <= .45 or abs(x - last[1]) > 1. or abs(lead.y - last[2]) > .7):
      last = None
    stamp = frame.stamp_ns * 1e-9 - frame.age_s
    if 0. <= now - stamp < .3 and (last is None or stamp > last[0]):
      profiles = [p for p in frame.profiles if not p.edge and p.score > .85 and 2.4 * p.h < p.w < 3.2 * p.h
                  and abs(p.x - x) < .18 * x and abs(p.y - lead.y) < .8]
      if len(profiles) == 1:
        last = stamp, x, lead.y, 1 if last is None else last[3] + 1
      elif profiles:
        last = None
    self._stopped_profile = last
    if last is None or last[3] < 3:
      return None
    # The box gives an axis, not the front bumper. Face inward consistently.
    return x, lead.y, -math.copysign(math.pi / 2, lead.y)

  def _lead_poses(self, scene, view) -> list[tuple]:
    """Resolve the lead and camera track before either layer draws it. Never change the driving messages."""
    leads = [lead for lead in sorted(scene.leads, key=lambda lead: -lead.d_rel) if lead.d_rel + EGO_FRONT <= view.x_max]
    now = self.clock()
    stopped_side = self._stopped_side(scene, leads[0] if len(leads) == 1 else None, now)
    self._lead_cars.clear()
    self._vehicle_history = {k: p for k, p in self._vehicle_history.items() if 0. <= now - p[0] <= 0.25}
    self._lead_matches = {k: v for k, v in self._lead_matches.items() if 0 <= now - v[0] <= 0.85}
    candidates = [o for o in self.objects.shown if o.cls == VEHICLE and o.track_id and not o.side and not o.crossing
                  and o.score >= 0.65 and o.unseen <= 0.32 and o.x > 3.0 and o.alpha > 0.8] if leads else []
    poses = []
    profiles = [o for o in self.objects.shown if o.cls == VEHICLE and o.track_id < 0 and o.crossing] if len(leads) == 1 else []
    for lead in leads:
      x, y = lead.d_rel + EGO_FRONT, lead.y
      cx = x + LEAD_LENGTH / 2
      heading = self._road_heading(scene, cx)
      matches = []
      for o in candidates:
        if o.track_id in self._lead_cars or (o.vx < -4. and o.y * y <= 0.) or abs(x - o.x) > 3.5 + 0.17 * x:
          continue
        direct = abs(y - o.y) < OBJECT_LEAD_GAP[1]
        # At low speed a recent match can flicker at the lateral cutoff.
        # Allow a small release margin without renewing its timestamp.
        last = self._lead_matches.get(o.track_id)
        recent = (not direct and last is not None and 0. <= (scene.v_ego or 0.) < 5.
                  and 0. < now - last[0] <= .12 and abs(last[1] - x) < 1. and abs(last[2] - y) < .25
                  and abs(y - o.y) < OBJECT_LEAD_GAP[1] + .1)
        if not direct and not recent:
          # During a turn the same vehicle sweeps across the frame before the fused lead catches up.
          # Require a recent direct match and plausible motion along the observed camera trajectory.
          if last is None or not o.moving or o.score < 0.8 or o.vx < -2.:
            continue
          if abs(scene.steering_deg) < 25 and (now - last[0] > 0.25 or abs(o.y - y) > 2.05):
            continue
          t, old_x, old_y = last
          if not 0. < now - t <= 0.85 or abs(old_y - y) > 3.0 or abs(old_x - x) > 7.0:
            continue
          if abs(o.y - old_y) > OBJECT_LEAD_GAP[1] + 8.0 * (now - t):
            continue
          if (o.y - y) * scene.steering_deg <= 0. and (now - t > 0.35 or abs(o.y - y) > 2.25):
            continue
        matches.append((abs(y - o.y) + abs(o.x - x) * 0.35, o, direct))
      if not matches and profiles and (profile := self._crossing_lead(scene, lead, profiles)) is not None:
        self._lead_cars.add(profile.track_id)
        cx = x + LEAD_WIDTH * .5
        y = profile.y * cx / profile.x
        heading = self._crossing_angle(cx, y, profile.crossing)
      if matches:
        _, o, direct = min(matches, key=lambda m: m[0])
        if direct:
          self._lead_matches[o.track_id] = now, x, y
        self._lead_cars.add(o.track_id)
        cx, y, heading = self._vehicle_pose(scene, o, x, y, heading, lead=True)
      poses.append((lead, stopped_side or (cx, y, heading)))
    return poses

  def _uncertain_approach(self, scene, lead):
    """Retain the range but avoid a second car in front of a signed dead end."""
    if not (lead.vision_only and not lead.braking and 0. < lead.model_probability < .60 and
            3. <= scene.v_ego < 9. and 10. < lead.d_rel < 25. and abs(lead.y) < 2. and
            lead.v_rel < -2. and abs(scene.v_ego + lead.v_rel) < 2.5 and len(self._map_segments) >= 2):
      return False
    # Require two different roadside poles plus a farther, fresh camera vehicle.
    left = right = far = False
    x = lead.d_rel + EGO_FRONT
    for o in self.objects.shown:
      if o.cls == STOP_SIGN and o.alpha > .7 and o.unseen < 1.1 and 3. < o.x < x and 2. < abs(o.y) < 11.:
        left |= o.y < 0.
        right |= o.y > 0.
      if o.cls != VEHICLE or o.alpha < .15 or o.x < 1.:
        continue
      if o.x < x + 7. and abs(o.y - lead.y) < 5.:
        return False
      if x + 9. < o.x < 50. and abs(o.y) < 4. and o.score >= .6 and o.unseen < .35 and not o.crossing:
        far = True
    if not (left and right and far):
      return False
    shift, turn = self._map_shift
    c, s = math.cos(turn), math.sin(turn)
    roads = self._map_segments @ np.array([[c, s], [-s, c]]) + [0., shift]
    end = self._street_end(roads.tolist(), limit=35.)
    return end is not None and 3. < end - x < 10.

  def _unconfirmed_at_junction(self, scene, leads):
    """A model range across a T junction may disagree with the only visible parked car."""
    if (len(leads) != 1 or self._lead_cars or scene.hard_brake or scene.v_ego is None or
        not -.15 <= scene.v_ego < 9. or not self._map_locked or self._map_vis < .9):
      return None
    lead = leads[0][0]
    if scene.v_ego >= 3.:
      return lead if self._uncertain_approach(scene, lead) else None
    if not (lead.vision_only and not lead.braking and 6. < lead.d_rel < 16. and
            abs(lead.y) < 3. and abs(lead.v_rel) < 2.):
      return None
    # A broadside crossing can also produce a short vision-only range.
    # Show its moving body and retain the range cue at the measured position.
    # Do not apply this to radar, braking or a second forward vehicle.
    lx, ly, _ = leads[0][1]
    nearby = [o for o in self.objects.shown if o.cls == VEHICLE and o.alpha > .15 and
              abs(o.x - lx) < 6. and abs(o.y - ly) < 4.]
    if len(nearby) == 1:
      o = nearby[0]
      if (o.track_id and o.moving and .9 < abs(o.crossing) < 1.1 and abs(o.vy) > 6. and o.vy * o.crossing > 0.
          and o.score >= .78 and o.unseen < .25 and o.alpha > .8 and abs(o.x - lx) < 3.5 and abs(o.y - ly) < 3.):
        return lead
    x = lead.d_rel + EGO_FRONT
    # Missing detections alone prove nothing. Require a fresh, conflicting car farther
    # down the approach, and never substitute a marker when a near return agrees.
    far = False
    for o in self.objects.shown:
      if o.cls != VEHICLE or o.alpha < .2 or o.x < 2.:
        continue
      if o.x < x + 5. and abs(o.y - lead.y) < 4.:
        return None
      if x + 6. < o.x < 40. and abs(o.y) < 4. and o.score >= .75 and o.unseen <= .35 and not o.crossing:
        far = True
    if not far or len(self._map_segments) < 2:
      return None
    shift, turn = self._map_shift
    c, s = math.cos(turn), math.sin(turn)
    a, b = (self._map_segments @ np.array([[c, s], [-s, c]]) + [0., shift]).transpose(1, 0, 2)
    dx, dy = (b - a).T
    # Our street must end at a cross street. Reject continuations and ambiguous forks.
    across = (np.minimum(a[:, 1], b[:, 1]) < -5.) & (np.maximum(a[:, 1], b[:, 1]) > 5.) & (abs(dx) < .35 * abs(dy))
    cross = a[across, 0] - a[across, 1] * dx[across] / dy[across]
    cross = cross[(cross > 4.) & (cross < 17.) & (abs(cross - x) < 7.)]
    if len(cross) != 1:
      return None
    lo, hi = np.minimum(a[:, 0], b[:, 0]), np.maximum(a[:, 0], b[:, 0])
    aligned = (abs(dy) < .35 * abs(dx)) & (np.minimum(abs(a[:, 1]), abs(b[:, 1])) < 4.)
    if (np.count_nonzero(aligned & (lo < 0.) & (abs(hi - cross[0]) < 2.)) == 1 and
        not np.any(aligned & (lo < cross[0] + 2.) & (hi > cross[0] + 3.))):
      return lead
    return None

  def _leads(self, scene, rect, view, leads=None) -> None:
    """Lead bodies, far to near so a nearer car covers a farther one, and the closest lead's distance label."""
    size = self._font_size(rect)
    leads = self._lead_poses(scene, view) if leads is None else leads
    if not leads:
      self._labels = []
      return
    palettes, rgbs = [], []
    for lead, _ in leads:
      rgb = bem.lead_color(lead.d_rel, lead.v_rel if math.isfinite(lead.v_rel) else 0.0)
      alpha = 255 * self.opacity
      lit = lead.braking or (scene.hard_brake and lead is leads[-1][0])
      shade = rgb if lead.radar else tuple(0.7 * c + 0.3 * road for c, road in zip(rgb, ROAD, strict=True))
      body = tuple(int(round(c / 8) * 8) for c in shade)  # coarse steps keep the colour cache warm as the distance changes
      palettes.append(((body, round(alpha)), (LEAD_GLASS, round(alpha)), (EGO_BRAKE if lit else LEAD_LIGHT, round(alpha)),
                       ((16, 25, 37), round(alpha)), ((236, 247, 255), round(alpha))))
      rgbs.append(rgb)
    # Poses snap to LEAD_POSE_STEP, so a lead holding its place reuses last frame's projected body.
    poses = tuple((round(x / LEAD_POSE_STEP) * LEAD_POSE_STEP, round(y / LEAD_POSE_STEP) * LEAD_POSE_STEP, round(h, 3))
                  for _, (x, y, h) in leads)
    cars, screens = self._cached('lead_bodies', (id(view), poses, tuple(palettes)), lambda: self._cars(
      view, poses, _car_mesh(LEAD_LENGTH, LEAD_WIDTH, fine=False, traffic=True), palettes), keep=(view,))
    previous, self._labels = self._labels, []
    for (lead, _), rgb, ops, screen in zip(leads, rgbs, cars, screens, strict=True):
      if lead is self._lead_hint:
        # Keep the lead cue and exact range label at the model position.
        x, y = float(screen[:, 0].mean()), float(screen[:, 1].mean())
        w = min(size, max(.6 * size, .45 * float(np.ptp(screen[:, 0]))))
        tip = rl.Vector2(x, y + .35 * w)
        for thickness, colour in ((.36, (0, 0, 0)), (.20, rgb)):
          for side in (-1, 1):
            rl.draw_line_ex(rl.Vector2(x + side * w, y - .35 * w), tip, w * thickness, _color(colour, 255 * self.opacity))
      else:
        _run(ops)
      if lead is leads[-1][0]:  # only the closest lead carries a distance
        self._lead_label(lead, rgb, screen, rect, size, previous, scene.hard_brake)

  def _lead_label(self, lead, rgb, screen, rect, size, previous, hard_brake: bool) -> None:
    text = bem.distance_label(lead.d_rel, self.metric)
    box_w, box_h = self.text.measure(text, size)
    pad = LABEL_PAD
    if self.panel:
      x = float(screen[:, 0].max()) + 10 + pad
      if x + box_w + pad > rect.x + rect.width - 8:
        x = float(screen[:, 0].min()) - 10 - pad - box_w
      y = min(max(float(screen[:, 1].mean()) - box_h / 2, rect.y + 4 + pad), rect.y + rect.height - box_h - 4 - pad)
      x, y = self._label_position(previous, x, y)
    else:
      x, y = self._gap_position(previous, screen, rect, box_w, box_h)
    if hard_brake:  # modelV2.meta.hardBrakePredicted: the nearest lead's distance pulses red
      pulse = 0.5 + 0.5 * math.sin(2 * math.pi * HARD_BRAKE_HZ * self.clock())
      rgb = tuple(round(c + (r - c) * pulse) for c, r in zip(rgb, STOP_RED, strict=True))
    if self.panel:
      self._outlined(text, size, x, y, rgb)
    else:
      box = rl.Rectangle(x - pad, y - pad, box_w + 2 * pad, box_h + 2 * pad)
      rl.draw_rectangle_rounded(box, 0.55, 6, _color((6, 15, 29), 212 * self.opacity))
      self.text.draw(text, size, x, y, _color(rgb, 255 * self.opacity))

  def _gap_position(self, previous, screen, rect, width, height):
    # Stay above nearby traffic. Ease beside the lead as it approaches the top edge.
    pad = LABEL_PAD
    left, right = float(screen[:, 0].min()), float(screen[:, 0].max())
    top = float(screen[:, 1].min())
    x_min, x_max = math.ceil(rect.x + pad), math.floor(rect.x + rect.width - width - pad)
    y_min, y_max = math.ceil(rect.y + pad), math.floor(rect.y + rect.height - height - pad)
    above = math.floor(top - height - pad - 4)
    side = math.floor(left - width - pad - 9)
    if side < x_min:
      side = math.ceil(right + pad + 9)
    x = float(screen[:, 0].mean()) - width * .5
    blend = min(1., max(0., 1. - (above - y_min) / (height + 2 * pad)))
    x += (side - x) * blend * blend * (3. - 2. * blend)
    x, y = self._label_position(previous, min(x_max, max(x_min, x)), max(y_min, above))
    # A sudden change of lead can leave the filtered badge across the new car.
    if above < y_min:
      x = min(x, side) if side < left else max(x, side)
    return max(x_min, min(x_max, x)), max(y_min, min(y_max, above, y))

  def _label_position(self, previous: list[tuple[float, float]], x: float, y: float) -> tuple[float, float]:
    """Follow the car with a light filter, then snap to whole pixels, so a label neither jitters nor slides
    by sub-pixel amounts (each would redraw every glyph edge on the stream)."""
    near = min(previous, key=lambda p: math.hypot(p[0] - x, p[1] - y), default=None)
    distance = math.inf if near is None else math.hypot(near[0] - x, near[1] - y)
    if distance <= 2.0:
      x, y = near
    elif distance < LABEL_SNAP_PX:
      x, y = near[0] + (x - near[0]) * LABEL_SMOOTHING, near[1] + (y - near[1]) * LABEL_SMOOTHING
    self._labels.append((x, y))
    return float(round(x)), float(round(y))

  def _ego(self, scene, view) -> None:
    """The ego body, its tail lights bright while it brakes, and its corner lamps flashing with the blinkers."""
    alpha = 255 * self.opacity
    palette = ((EGO_BODY, alpha), (EGO_GLASS, alpha), (EGO_BRAKE if scene.braking else EGO_LIGHT, alpha))
    # The ego never moves on screen: its body is reprojected only when the camera or its lights change.
    ops = self._cached('ego', (id(view), palette), lambda: self._ego_body(view, palette), keep=(view,))
    _run(ops)
    self._blinkers(scene, view)

  def _ego_body(self, view, palette) -> list:
    mesh = bee.ego_mesh(EGO_LENGTH, EGO_WIDTH)
    x = EGO_FRONT - EGO_LENGTH / 2
    screen, visible, _ = self._car_frames(view, [(x, 0.0, 0.0)], mesh)
    points = np.ascontiguousarray(screen[0], dtype=np.float32)
    camera = (view.position[0] - x, view.position[1], view.position[2])
    (paint, alpha), (glass, _), (light, _) = palette
    colours = bee.face_colours(mesh, camera, paint, glass, light).astype(int).tolist()
    base, stride, starts = points.ctypes.data, 2 * points.itemsize, mesh.starts
    ops: list = [(_raw.DrawTriangleFan, base + starts[f] * stride, starts[f + 1] - starts[f], _ccolor((*colours[f], alpha)))
                 for f in bee.draw_order(mesh, camera, visible[0])]
    ops.append((_keep, points))
    return ops

  def _blinkers(self, scene, view) -> None:
    """Amber lamps at the front and rear corners of the blinking side, on for half of each flash."""
    sides = [side for side, on in ((-1, scene.left_blinker), (1, scene.right_blinker)) if on]
    if not sides or (self.clock() * BLINKER_HZ) % 1.0 >= 0.5:
      return
    nose = 1.0 - 0.5 / EGO_LENGTH
    front = (EGO_FRONT - 0.25, float(_car_width(nose, EGO_WIDTH / 2)) - 0.1, float(_car_deck(nose)))
    rear = (EGO_FRONT - EGO_LENGTH - 0.03, 0.62 * EGO_WIDTH / 2, 0.82)
    corners = [(x, side * y, z) for side in sides for x, y, z in (front, rear)]
    pixels = bem.car_to_widget(corners, None, view=view)
    radii = BLINKER_RADIUS / bem.meters_per_pixel(np.array([c[0] for c in corners]), view)
    a = self.opacity
    for (px, py), r in zip(pixels, radii, strict=True):
      centre = rl.Vector2(float(px), float(py))
      rl.draw_circle_v(centre, float(r) * 1.7, _color(BLINKER, 60 * a))
      rl.draw_circle_v(centre, max(1.5, float(r)), _color(BLINKER, 255 * a))

  # ---- speed limit ------------------------------------------------------------------------------

  def _speed_limit_sign(self, scene, rect) -> None:
    """A compact speed-limit sign at the top right: a US white rectangle in mph, a red-ringed disc in km/h."""
    if scene.speed_limit_mps is None or not self.speed_limit_sign:
      return
    a = self.opacity
    value = bem.speed_text(scene.speed_limit_mps, self.metric)
    height = max(56.0, rect.height * 0.12)
    top = rect.y + 12
    right = rect.x + rect.width - 16
    black = _color((16, 18, 24), 255 * a)
    if self.metric:
      r = height / 2
      centre = rl.Vector2(right - r, top + r)
      rl.draw_circle_v(centre, r, _color((255, 255, 255), 250 * a))
      rl.draw_ring(centre, r * 0.8, r, 0, 360, 36, _color((214, 40, 40), 255 * a))
      size = r * (0.95 if len(value) <= 2 else 0.75)
      w, h = self.text.measure(value, size)
      self.text.draw(value, size, round(centre.x - w / 2), round(centre.y - h / 2), black)
      return
    width = height * 0.8
    sign = rl.Rectangle(right - width, top, width, height)
    rl.draw_rectangle_rounded(sign, 0.18, 8, _color((255, 255, 255), 250 * a))
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(sign.x + 3, sign.y + 3, width - 6, height - 6), 0.16, 8, 2.0, black)
    small, big = height * 0.17, height * 0.46
    y = top + height * 0.1
    for word in ('SPEED', 'LIMIT'):
      w, h = self.text.measure(word, small)
      self.text.draw(word, small, round(sign.x + (width - w) / 2), round(y), black)
      y += h * 0.95
    w, h = self.text.measure(value, big)
    self.text.draw(value, big, round(sign.x + (width - w) / 2), round(top + height * 0.93 - h), black)


def read_curve(sm, now_ns: int, started_frame: int) -> CurveMark | None:
  """A fresh slcState.curve with a candidate or a ceiling, through the UI's qualified reader (stale data rejected)."""
  try:
    from openpilot.starpilot.ui.runtime_snapshot import current_curve_message, curve_observation
  except ImportError:
    return None
  message = current_curve_message(sm, now_ns, after_frame=started_frame)
  observation = curve_observation(message, now_ns) if message is not None else None
  if observation is None:
    return None
  speed = observation.ceiling_mps if observation.ceiling_mps is not None else observation.candidate_mps
  if speed is None:
    return None
  return CurveMark(float(speed), float(observation.binding_distance), bool(observation.controlling),
                   observation.ceiling_mps is not None)


class BitmapText:
  """Adapter for StarPilot BitmapFonts (headless-safe), used by the projection and the preview."""
  def __init__(self, fonts, role=None):
    from openpilot.starpilot.ui.presentation import FontRole
    self.fonts = fonts
    self.role = FontRole.SEMI_BOLD if role is None else role

  def measure(self, text: str, size: float) -> tuple[float, float]:
    measured = self.fonts.measure(text, self.role, size)
    return measured.width, measured.height

  def draw(self, text: str, size: float, x: float, y: float, color: rl.Color) -> None:
    self.fonts.draw(text, self.role, size, x, y, color)
