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
from openpilot.starpilot.render_objects.classes import CYCLIST, HYDRANT, PERSON, STOP_SIGN, TRAFFIC_LIGHT, VEHICLE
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


_raw = _Raw(native_library_path)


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
    shader = self.shader_id()
    self.loc_mvp = self.uniform_location(shader, b"mvp")
    self.loc_color = self.uniform_location(shader, b"colDiffuse")
    self.loc_texture = self.uniform_location(shader, b"texture0")

  def depth_bits(self) -> int:
    """The bound framebuffer's depth bits, or -1 where the query is not supported (a desktop core profile)."""
    value = ctypes.c_int(-1)
    self.gl_get_integer(0x0D56, ctypes.byref(value))  # GL_DEPTH_BITS
    return value.value

  def upload(self, positions: np.ndarray, colors: np.ndarray) -> tuple:
    """(vao, position vbo, colour vbo, vertex count) for a triangle list."""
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
    return vao, pos, col, len(positions)

  def bind(self, gpu) -> None:
    vao, pos, col, _ = gpu
    if vao and self.enable_vao(vao):
      return
    self.enable_vbo(pos)
    self.attribute(0, 3, self.RL_FLOAT, False, 0, 0)
    self.enable_attribute(0)
    self.enable_vbo(col)
    self.attribute(3, 4, self.RL_UNSIGNED_BYTE, True, 0, 0)
    self.enable_attribute(3)

  def release(self, gpu) -> None:
    vao, pos, col, _ = gpu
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
LANE_WIDTH = 0.14
EDGE_WIDTH = 0.28
MODEL_LEAD_PROB = 0.5
SMOOTHING = 0.55     # blend toward each new model frame
LEAD_SMOOTHING = 0.5
LEAD_POSE_STEP = 0.04     # m: lead bodies are drawn on this grid (well under a pixel at their distance)
LEAD_BRAKE_ACCEL = -1.5   # m/s^2: a radar lead decelerating harder than this lights its brake lights
STOP_LINE_RANGE = (8.0, 80.0)  # m: a planned stop shows as a road line between these distances
STOP_LINE_FRAMES = 3          # model frames a planned stop must persist before its line shows
STOP_LINE_DEPTH = 1.2         # m, the line's depth along the road
STOP_LINE_PX = 30             # its least depth on screen, so it reads far away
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
MAP_FILL = {0: (54, 57, 66), 1: (54, 57, 66), 2: (49, 52, 61), 3: (54, 57, 66), 4: (34, 37, 45)}       # the map's roads: the same asphalt as the model's
MAP_EDGE = {0: (67, 71, 81), 1: (56, 60, 70), 2: (43, 46, 54), 3: (53, 57, 67), 4: (34, 37, 45)}  # curbs, by class
MAP_EDGE_WIDTH = 0.35         # m of curb each side of a map road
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
MAP_LANE_AT = 20.0            # m ahead where the room between the model's outer lines and the road edges is measured
CONTROL_RANGE = (4.0, 190.0)  # m ahead a stop sign, traffic light or yield sign from the map is shown
CONTROL_ON_ROAD = 3.0         # m: only those this near a map line heading the car's way (MAP_MATCH_ANGLE): a side
                              # street's stop sign sits on the side street, before the crossing
CONTROL_PATH_Y = 10.0         # m: and only this near the driving path at that distance (not a cross street or parallel road)
CONTROL_MERGE = 25.0          # m: points of one kind this close are one intersection (signals on each approach)
CONTROL_MAX = 2               # at most this many, nearest first
CONTROL_RECHECK_S = 0.5       # s: which controls are on the car's road is worked out again this often (it barely changes)
CONTROL_STOP_SNAP = 20.0      # m: a stop sign or light this near the planned stop is drawn at the stop line
CONTROL_SIGN_M = 2.2          # m: a marker's width on the ground scale, kept between the pixel limits below
STOP_SIGN_RED = (200, 24, 32)
YIELD_RED = (210, 30, 40)
LIGHT_HOUSING = (34, 36, 40)
MAP_MATCH_Y = 25.0            # m: the car is snapped onto a map road at most this far to either side (GPS error)
MAP_MATCH_ANGLE = math.radians(30.0)  # and only onto one heading within this of the car's
MAP_LANE_OFFSET = 1.8         # m: with no model road, the car is put this far right of the map road's centre line
MAP_ALIGN_RATE = 0.08
MAP_CAMERA_HOLD_S = 8.0       # s: after a camera match, keep its correction instead of the GPS-only guess
GPU_MAP_ALIGN_RATE = 0.3      # per frame: the GPU map's road catches up with the car within a few frames
MAP_CELL = 100.0              # m: map lines are drawn in cells this size, only those in front of the car
MAP_NEAR, MAP_NEAR_STEP = 80.0, 20.0  # m: segments considered when lining the map up, and how often they're re-picked
MAP_BEHIND = 25.0             # m of map kept behind the camera
PREVIEW_S = 2.0           # s: the lead preview's horizon (leadsV3 points are at t = 0, 2 .. 10 s)
PREVIEW_MIN = (1.5, 0.5)  # m: the preview is drawn only once the lead moves this far ahead/behind or across
# Lines narrower than this many pixels are widened to it: what the far end of the view shows. Near the car the
# metre widths are wider anyway.
LANE_MIN_PX = 3.0
EGO_LANE_MIN_PX = 3.5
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

LANE_HEADING_PROB = 0.3  # an ego lane line needs this probability to steer the lead glyph's heading
LAT_ACTIVE_LANE = (52, 216, 104)  # ego lane lines while lateral control is active
LANE_CENTERING_LANE = (0, 176, 220)  # = lane_feedback.BLUE, while the lane-centering correction applies

THROTTLE = ((159, 100, 245), (193, 153, 255))
NO_THROTTLE = ((187, 166, 220), (212, 194, 237))

BACKGROUND = (12, 16, 22)
ROAD = (54, 57, 66)                   # the road surface between the edges
PANEL_FILL = (20, 21, 22, 235)
PANEL_RADIUS = 28                     # px, the overlay panel's corner radius
LINE_ALPHA_STEP = 0.1                 # each line's soft end: strips within +/-5 % of a linear fade
PATH_ALPHA_STEP = 0.04                # the path's stepped fade: each strip within +/-2 % of the smooth alpha
LEAD_LATERAL_GATE = 1.6               # a lead within this of the path (m) ends it 1 m short of its rear bumper
LEAD_PATH_GAP = 1.0

GHOST_PRE = (190, 198, 212)           # lane-change ghost: preLaneChange
GHOST_GO = LAT_ACTIVE_LANE            # laneChangeStarting / laneChangeFinishing
GHOST_BLOCKED = (240, 84, 72)         # the blind spot on that side is set
CURVE_CANDIDATE = (138, 156, 184)     # curve tag: a candidate only
CURVE_CEILING = (222, 228, 240)       # a ceiling the planner is not using
CURVE_CONTROLLING = (246, 184, 64)    # = bem.CAUTION_LEAD: the curve ceiling is controlling
CURVE_PIN = 25.0                      # m ahead of the front bumper: the curve bar stays here; its tag gives the distance
CURVE_SHOW_MARGIN = 1.0               # m/s: an uncontrolling curve shows only this far below the current speed
STOP_RED = (240, 64, 56)
HARD_BRAKE_HZ = 2.0
GHOST_OUTLINE = 0.12                  # m, the lane-change ghost's outline width
SHADOW_ALPHA = 70
EGO_BODY, EGO_GLASS = (205, 212, 233), (39, 48, 72)
EGO_LIGHT, EGO_BRAKE = (174, 43, 60), (255, 57, 39)    # the ego's tail lights: idle (dim), braking (bright)
LEAD_GLASS, LEAD_LIGHT = (64, 70, 87), (113, 37, 43)
BRAKE_LIGHT_ACCEL = -0.7              # m/s^2: the ego's tail lights also light below this measured or commanded deceleration
BLINKER = (255, 168, 28)
BLINKER_HZ = 1.5
BLINKER_RADIUS = 0.11     # m, each lamp
TIRE = (24, 26, 32)
GPU_FOG_START, GPU_FOG_END = 0.62, 1.12  # the GPU pass fades the ground into the dark between these shares of the view's reach
GPU_FLOW_BASE, GPU_FLOW_RATE = 3.0, 0.35  # m/s: the engaged path's pulse flows ahead at base + rate * speed
PATH_GLOW_SPREAD, PATH_GLOW_ALPHA = 2.4, 0.22  # the path's halo: this many times its width, at this share of its alpha
SHADOW_GROW, SHADOW_SOFT, SHADOW_RADIUS = 0.12, 0.35, 0.55  # m: a car's soft shadow beyond its body, its blur, its corners
GPU_SHADOW_ALPHA = 150
# Detected objects (render_objectsd, a developer option). Cars are neutral so radar and model leads keep their colours.
OBJECT_CAR = (164, 173, 186)
OBJECT_CAR_ALPHA = 0.94
OBJECT_PERSON = (255, 168, 64)
OBJECT_CYCLIST = (214, 120, 255)
OBJECT_HYDRANT = (214, 44, 40)
OBJECT_LAMPS = ((70, 34, 32), (62, 54, 34), (32, 54, 40))  # unlit: the detector does not know the light's colour yet
OBJECT_LEAD_GAP = (4.0, 1.6)   # m: a detected car this close to a drawn lead is that lead ...
OBJECT_LEAD_GAP_PER_M = 0.1    # ... and the camera's range error grows with distance
OBJECT_BEHIND = 30.0
PERSON_HEIGHT = 1.7
PREVIEW_ALPHA = 160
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
  ahead: tuple[float, float] | None = None    # (dx, dy) m: where the model puts it in PREVIEW_S, relative to now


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
  model_leads: list = field(default_factory=list)  # bem.model_lead_tracks: (x, y) at t = 0, 2 .. 10 s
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
  path = bem.resample_line(_floats(pos.x), _floats(pos.y), grid, extend_back=False)
  path[grid < 0] = np.nan
  accel_src = _floats(model.acceleration.x) if hasattr(model, 'acceleration') else np.empty(0)
  path_accel = None
  px = _floats(pos.x)
  if accel_src.size and px.size:
    n = min(accel_src.size, px.size)
    path_accel = bem.resample_line(px[:n], accel_src[:n], grid, extend_back=False)
  lanes = [bem.resample_line(_floats(line.x), _floats(line.y), grid) for line in list(model.laneLines)[:4]]
  edges = [bem.resample_line(_floats(edge.x), _floats(edge.y), grid) for edge in list(model.roadEdges)[:2]]
  probs = np.nan_to_num(_floats(model.laneLineProbs)[:4])
  stds = _floats(model.roadEdgeStds)[:2]
  return path, path_accel, lanes, np.pad(probs, (0, 4 - probs.size)), edges, np.pad(stds, (0, 2 - stds.size), constant_values=1.0)


def _line_ystd(line, grid) -> np.ndarray | None:
  """XYZTData.yStd resampled on the grid like the line itself; None when not published (this fork's modeld fills
  laneLines/roadEdges without stds: fill_model_msg.py fill_xyzt(..) for them passes no y_std)."""
  try:
    std = _floats(line.yStd)
    xs = _floats(line.x)
  except (AttributeError, TypeError, ValueError):
    return None
  n = min(std.size, xs.size)
  if n < 2 or not (np.nan_to_num(std[:n]) > 0).any():
    return None
  return bem.resample_line(xs[:n], std[:n], grid)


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
  stds = np.pad(stds, (0, 4 - stds.size))
  profile = bem.path_curvature(model)
  curvature = bem.resample_line(*profile, grid, extend_back=False) if profile is not None else None
  meta = getattr(model, 'meta', None)
  action = getattr(model, 'action', None)
  lane_ystds = [_line_ystd(line, grid) for line in list(model.laneLines)[:4]]
  edge_ystds = [_line_ystd(edge, grid) for edge in list(model.roadEdges)[:2]]
  return ModelExtras(stds, lane_ystds, edge_ystds, curvature, bem.model_lead_tracks(getattr(model, 'leadsV3', []), MODEL_LEAD_PROB),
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


def scene_leads(radar_state, model, tracks=None) -> list[BirdsEyeLead]:
  """Radar leads first, then each confident model lead (leadsV3 prob >= MODEL_LEAD_PROB) where no drawn lead is
  within 6 m / 2 m of it (the three entries are the lead at three probability horizons, usually one car).

  A radar (radard-fused) lead's lateral position is -yRel and nothing else: it is drawn where radard puts it,
  unclamped, so a lead changing lanes moves across the lane lines."""
  if tracks is None:
    tracks = bem.model_lead_tracks(getattr(model, 'leadsV3', []), MODEL_LEAD_PROB) if model is not None else []

  def ahead(d, y):
    """The PREVIEW_S step of the model track that starts at this lead, if one does."""
    for xs, ys in tracks:
      if xs.size >= 2 and abs(float(xs[0]) - EGO_FRONT - d) < 6.0 and abs(float(ys[0]) - y) < 2.0:
        step = (float(xs[1] - xs[0]), float(ys[1] - ys[0]))
        return step if all(math.isfinite(v) for v in step) else None
    return None

  leads: list[BirdsEyeLead] = []
  if radar_state is not None:
    for lead in (radar_state.leadOne, radar_state.leadTwo):
      if lead.present and math.isfinite(lead.dRel) and lead.dRel > 0 and math.isfinite(lead.yRel):
        # radarState yRel is left-positive.
        v_rel, y = float(lead.vRel), -float(lead.yRel)
        a_lead = getattr(lead, 'aLeadK', math.nan)
        braking = isinstance(a_lead, (int, float)) and math.isfinite(a_lead) and a_lead < LEAD_BRAKE_ACCEL
        leads.append(BirdsEyeLead(float(lead.dRel), y, v_rel if math.isfinite(v_rel) else 0.0, radar=True,
                                  braking=braking, ahead=ahead(float(lead.dRel), y)))
  for xs, ys in tracks:
    d, y = float(xs[0]) - EGO_FRONT, float(ys[0])
    if d > 0 and not any(abs(o.d_rel - d) < 6.0 and abs(o.y - y) < 2.0 for o in leads):
      # leadsV3 speed is absolute; without ego speed here the closing rate is unknown.
      leads.append(BirdsEyeLead(d, y, math.nan, radar=False, ahead=ahead(d, y)))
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


class MapCells(NamedTuple):
  centres: np.ndarray       # (K, 2) north/east of each cell's centre
  radii: np.ndarray         # (K,) reach of each cell's lines from its centre
  layers: list              # per road class, minor first: (road class, [(cell index, (draw call, vertices, count))])
  keep: list                # the vertex buffers the ops point into
  cell_of: np.ndarray       # (N,) the cell of each entry of calls
  calls: list               # every layer's (draw call, vertices, count, layer key) flattened, in draw order


def _map_cells(anchor) -> MapCells:
  """Every map line as a ribbon of its class's width, cut into MAP_CELL pieces. Each cell's lines of one class are
  joined by degenerate triangles into one strip, so a cell costs one draw call per class."""
  from openpilot.starpilot.ui.birds_eye_map import WIDTHS
  pieces: dict[tuple[int, int], dict[int, list]] = {}
  for road_class, line in anchor.lines:
    dense = _densify(np.asarray(line, dtype=np.float64), MAP_CELL / 2)
    # The ribbon is built on the whole line and then cut, so pieces meet edge to edge on curves.
    half = WIDTHS.get(road_class, 4.0) / 2
    left, right = _ribbon(dense, half)
    edge_left, edge_right = _ribbon(dense, half + MAP_EDGE_WIDTH)
    for lo, hi in _cuts(dense, MAP_CELL):
      cell = tuple(np.floor(dense[lo:hi].mean(axis=0) / MAP_CELL).astype(int).tolist())
      pieces.setdefault(cell, {}).setdefault(road_class, []).append((dense[lo:hi], left[lo:hi], right[lo:hi]))
      pieces[cell].setdefault(MAP_EDGE_KEY + road_class, []).append((dense[lo:hi], edge_left[lo:hi], edge_right[lo:hi]))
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
  return MapCells(centres, radii, layers, keep, cell_of, calls)


class MapMesh(NamedTuple):
  vertices: np.ndarray  # birds_eye_gpu strip of a whole tile, in its north/east frame: curbs, then asphalt


def _map_mesh(anchor) -> MapMesh:
  """Every map line of a tile as two ribbons, its curb and its asphalt, joined into one strip for the GPU pass.
  Built on the tile reader's thread; drawn in one call wherever the tile is."""
  from openpilot.starpilot.ui.birds_eye_map import WIDTHS
  curbs: dict[int, list] = {}
  fills: dict[int, list] = {}
  for road_class, line in anchor.lines:
    dense = _densify(np.asarray(line, dtype=np.float64), MAP_CELL / 2)
    if dense.shape[0] < 2:
      continue
    fill, edge, scale = GPU_MAP_STYLE.get(road_class, GPU_MAP_STYLE[4])
    half = WIDTHS.get(road_class, 4.0) * scale / 2
    if edge is not None:
      curbs.setdefault(road_class, []).append(beg.ribbon(bem.strip_points(*_ribbon(dense, half + MAP_EDGE_WIDTH)), _rgba(edge, 255)))
    fills.setdefault(road_class, []).append(beg.ribbon(bem.strip_points(*_ribbon(dense, half)), _rgba(fill, 255)))
  # Every curb first (minor first), then every asphalt fill, so crossings join cleanly.
  ordered = [p for c in sorted(curbs, reverse=True) for p in curbs[c]] + [p for c in sorted(fills, reverse=True) for p in fills[c]]
  return MapMesh(beg.join(ordered))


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
  if np.allclose(outer, modelview):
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
def _car_mesh(length: float, width: float, fine: bool = True) -> CarMesh:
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
  faces = _loft(body, lambda i, b: BODY)
  faces += [(*body[0][::-1], BODY), (*body[-1], BODY)]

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
    normals.append(normal if normal @ (centre - (0.0, 0.0, 0.6)) > 0 else -normal)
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


class Reference(NamedTuple):
  """The camera that line widths are sized against: the view's height and config at the zoom rounded up to
  WIDTH_REFERENCE_STEP, so road geometry is rebuilt only when the zoom crosses a step, never as it glides."""
  key: tuple
  view: bem.ViewParams


NO_ROAD = RoadDraw([], [])
NO_PATH = PathDraw([], EMPTY, [], None)
_UNSET = object()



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
    self._map_near: dict = {}
    self._map_locked = False      # the map has been lined up with the model's road: only then is it shown
    self._map_segments = np.empty((0, 2, 2))
    self._map_lane_count = 0  # this frame's map segments near the car, car frame before alignment
    self._map_lock_at = -math.inf
    self._map_vis = 0.0
    self._map_clock: float | None = None
    self._map_colours: tuple = (None, {})  # (alpha, layer key -> Color) of the map tiles
    self._building_gpu: dict = {}  # id(BuildingMesh) -> its uploaded buffers
    self.gpu_render = GPU_RENDER  # draw through the GPU pass where it runs (see _gpu_pass)
    self._gpu_parts: dict = {}    # name -> (the op list it was made from, its vertices)
    self._map_gpu: dict = {}      # id(Anchor) -> (anchor, its uploaded MapMesh)
    self._car_gpu: dict = {}      # 'ego' / 'lead' -> uploaded car mesh
    self._gpu_route: list = []    # this frame's route ops, for the GPU pass's ground strip
    self._green_notice_until_ns = 0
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
    self._blended: tuple = (None, None, None)
    self._map_placed: list = []
    self.objects = ObjectLayer()
    self._object_cars: list = []
    self._control_xy: list = []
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
    if self._building_gpu:
      gpu = _gpu()
      for buffers in self._building_gpu.values():
        gpu.release(buffers)
      self._building_gpu.clear()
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
      self._last_model_frame = sm.recv_frame['modelV2']
    alive, received = getattr(sm, 'alive', None), sm.recv_frame
    model_frame = received.get('modelV2', started_frame) if hasattr(received, 'get') else received['modelV2']
    if model_frame < started_frame or (hasattr(alive, 'get') and alive.get('modelV2') is False):
      # The model is from an earlier drive or has stopped: its road and leads are not drawn as if they were live.
      self.scene.valid = False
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
    self._green_notice_until_ns = 0
    if getattr(car, 'standstill', False):
      from openpilot.starpilot.audio.departure_alert import DURATION_NS, departure_observation
      now = self.clock_ns()
      observation = departure_observation(sm, car, now_ns=now, car_ns=sm.logMonoTime['carState'], car_valid=True)
      if observation is not None and observation[0] == 1:
        self._green_notice_until_ns = min(now + 150_000_000, observation[1] + DURATION_NS)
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
    self.ingest(model, radar, car, engaged=engaged, experimental=experimental, allow_throttle=allow,
                lat_active=lat_active, lane_centering_direction=lane_dir,
                curve=read_curve(sm, now_ns, started_frame), speed_limit=self._read_speed_limit(sm, now_ns, started_frame),
                plan=plan, op_accel=op_accel)
    self.objects.update(self.scene.v_ego, self._car_fresh)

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

  def _cached(self, name: str, key, build, keep=None):
    """build() once per key. keep holds the objects whose ids are in the key, so those ids stay unique."""
    hit = self._cache.get(name)
    if hit is not None and hit[0] == key:
      return hit[1]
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
      self._count_frame((time.perf_counter() - start) * 1000)

  def _count_frame(self, ms: float) -> None:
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
      report = self.stats.frame(ms, map_fix=fix, map_locked=self._map_locked, map_fused=fused,
                                tiles=len(self._map_placed) if fix else 0,
                                buildings=len(held[2]) if held is not None and held[1] is underlay else 0,
                                objects=len(self.objects.shown), scene_valid=bool(scene.valid), car_fresh=self._car_fresh,
                                leads=len(scene.leads or ()))
      state = (fix, self._map_locked, fused, bool(scene.valid), self.objects.failed)
      now = self.clock()
      if state != self._log_state and now - self._log_state_at >= 1.0:
        self._log_state, self._log_state_at = state, now
        view3d_log.write("view_state", map_fix=fix, map_locked=self._map_locked, map_fused=fused, model_road=bool(scene.valid),
                         objects_failed=self.objects.failed, map_shift_m=round(self._map_shift[0], 2),
                         map_turn_deg=round(math.degrees(self._map_shift[1]), 2), v_ego=round(scene.v_ego or 0.0, 1))
      if report is not None:
        from openpilot.common.swaglog import cloudlog
        gpu = bool(self.gpu_render and _gpu_pass_state)
        cloudlog.event("birds_eye_stats", gpu=gpu, **report)
        view3d_log.write("view_stats", gpu=gpu, **report)
    except Exception:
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
      sm, started_frame = self.source()
      self.poll(sm, started_frame)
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
    self._camera_yaw += (target - self._camera_yaw) * -math.expm1(-dt / 1.0)
    yaw = round(self._camera_yaw, 3)
    key = (float(rect.x), float(rect.y), float(rect.width), float(rect.height), x_max, self.config, yaw)
    view = self._cached('view', key, lambda: bem.view_params(rect, bem.zoomed_config(self.config, x_max), yaw=yaw))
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
      self._object_cars = self._object_car_poses(scene, view, leads)
      self._control_xy = []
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
        self.stats.mark("map")
        if scene.valid:
          self._update_throttle(scene)
          road = self._road_draw(scene, reference)
          _run(road.road)
        if scene.valid:
          _run(road.lines)
        self.stats.mark("road")
        _run(route)
        if scene.valid:
          path = self._path_draw(scene, reference)
          _run(path.strips)
          _emit(path.quads)
          _run(path.curve_edge)
          _run(self._marks(scene, reference, path))
        _run(self._lane_change_ghost(scene))
        _run(self._under_cars(leads))
        _run(self._lead_previews(scene, leads))
        _run(self._shadows([pose for _, pose in leads]))
        self._ego_ground()
      finally:
        _end_ground(saved)
      self.stats.mark("path")
      self._buildings(view)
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
    self._gpu_route = self._map(scene, view.x_max)
    modelview, outer = _matrix_array(_raw.rlGetMatrixModelview()), _matrix_array(_raw.rlGetMatrixTransform())
    if np.allclose(outer, modelview):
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
    style = self.road_style
    arrays = (scene.grid, *scene.lanes, *scene.edges, scene.lane_probs, scene.lane_stds, scene.edge_stds,
              *scene.lane_ystds, *scene.edge_ystds)
    key = (reference.key, self.opacity, style.get('laneLines'), tuple(map(id, arrays)), reach,
           scene.lat_active, scene.lane_centering_direction, self._map_lane_count)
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
    lines, the path's halo and the path, the marks on it, the lane-change ghost, lead previews, shadows, tyres."""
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
    body = (LEAD_LENGTH / 2, LEAD_WIDTH / 2, SHADOW_RADIUS)
    for x, y, px, py, heading, rgb in self._preview_places(scene, leads):
      parts += [beg.fan(self._preview_link(x, y, px, py), _rgba(rgb, 90 * a)),
                beg.shape_quad(px, py, heading, body, _rgba(rgb, PREVIEW_ALPHA * a), beg.OUTLINE, reach=0.2)]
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
      gp.mode(beg.MODE_CAR, (1.0, 1.0, 1.0, (1.0 if lead.radar else 0.7) * self.opacity))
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
      rl.draw_rectangle(int(rect.x), int(rect.y), int(rect.width), int(rect.height), rl.Color(*BACKGROUND, 255))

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
      self._eased.pop('map_fuse', None)
      return scene
    arrays = (scene.grid, *scene.lanes, *scene.edges)
    key = tuple(map(id, arrays))
    if self._fused[0] != key:
      self._fused = key, self._fuse_geometry(scene), arrays
    geometry = self._fused[1]
    if geometry is None:
      self._eased['map_fuse'] = (0.0, self.clock())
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
      if len(anchor.segments):
        segments = to_car(anchor.segments.reshape(-1, 2), *pose, *self._map_shift).reshape(-1, 2, 2)
        x, y = segments[..., 0], segments[..., 1]
        parts.append(segments[(x.max(axis=1) > -20.0) & (x.min(axis=1) < reach) & (np.abs(y).min(axis=1) < reach)])
    return np.concatenate(parts)

  def _road_draw(self, scene, reference: Reference) -> RoadDraw:
    """Road, edges and lane lines; rebuilt only when the geometry, the draw distance, the width reference or a
    setting changes. The camera is not part of the key: the ops are in meters."""
    scene = self._with_map(scene)
    reach = round(max(scene.draw_distance, ROAD_MIN_REACH) * 2) / 2  # 0.5 m steps steady the cache key
    share = 0.0
    if ROAD_SOFT_ENDS:
      reach, share = self._road_fade(scene, reach)
    self._map_lane_count = self._map_lanes()
    style = self.road_style
    arrays = (scene.grid, *scene.lanes, *scene.edges, scene.lane_probs, scene.lane_stds, scene.edge_stds,
              *scene.lane_ystds, *scene.edge_ystds)
    key = (reference.key, self.opacity, style.get('laneLines'), tuple(map(id, arrays)), reach,
           scene.lat_active, scene.lane_centering_direction, self._map_lane_count, share)
    return self._cached('road', key, lambda: self._build_road(scene, reference, reach, share), keep=arrays)

  def _road_pair(self, scene) -> list:
    """Fill the span between the outermost confident lane markings, or the road edges while the map is shown."""
    if self._map_vis > 0.0 and len(scene.edges) == 2 and len(scene.edge_stds) >= 2 and max(scene.edge_stds[:2]) < 0.6:
      stds = self._ystds(scene.edge_ystds, 2)
      return [(scene.edges[0] - bef.SHOULDER, stds[0]), (scene.edges[1] + bef.SHOULDER, stds[1])]
    visible = [i for i, prob in enumerate(scene.lane_probs[:len(scene.lanes)]) if prob >= LANE_HEADING_PROB]
    if len(visible) < 2:
      return []
    stds = self._ystds(scene.lane_ystds, len(scene.lanes))
    return [(scene.lanes[i], stds[i]) for i in (visible[0], visible[-1])]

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

  def _line_styles(self, scene) -> list[tuple]:
    """(offsets, width m, min width px, rgb, alpha, yStd) of each road edge then lane line worth drawing.

    A lane line's alpha follows its probability and, through bem.std_alpha, its laneLineStds entry."""
    from openpilot.starpilot.ui.road_colors import lane_color
    lines = []
    edge_ystds, lane_ystds = self._ystds(scene.edge_ystds, len(scene.edges)), self._ystds(scene.lane_ystds, len(scene.lanes))
    for i, edge in enumerate(scene.edges):
      std = scene.edge_stds[i] if i < len(scene.edge_stds) else 1.0
      alpha = float(np.clip(1.0 - std, 0.0, 1.0))
      if alpha >= 0.05:
        lines.append((edge, EDGE_WIDTH, EDGE_MIN_PX, (150, 158, 176), 230 * alpha * self.opacity, edge_ystds[i]))
    for i, lane in enumerate(scene.lanes):
      prob = float(scene.lane_probs[i]) if i < len(scene.lane_probs) else 0.0
      certainty = bem.std_alpha(float(scene.lane_stds[i])) if i < len(scene.lane_stds) else 1.0
      alpha = float(np.clip(prob, 0.0, 0.7)) / 0.7
      if alpha < 0.05:
        continue
      lateral = self._lateral_rgb(scene, i)
      if lateral is not None:  # the ego lane's own left and right lines
        lines.append((lane, LANE_WIDTH * 1.6, EGO_LANE_MIN_PX, lateral, 245 * alpha * certainty * self.opacity, lane_ystds[i]))
        continue
      default = _color((236, 240, 248), 235 * alpha)
      color = lane_color(self.road_style, False, default, prob)
      lines.append((lane, LANE_WIDTH, LANE_MIN_PX, (color.r, color.g, color.b),
                    (color.a if color is default else min(255, color.a / 0.7)) * certainty * self.opacity, lane_ystds[i]))
    for offsets, outer in self._map_lane_lines(scene, self._map_lane_count):
      lines.append((offsets, LANE_WIDTH, LANE_MIN_PX, (236, 240, 248), 235 * MAP_LANE_ALPHA * self.opacity, lane_ystds[outer]))
    return lines

  def _map_lanes(self) -> int:
    """mapd's lane count in the car's direction while the map is shown, else 0."""
    underlay = self.map_underlay
    lanes = getattr(underlay, 'lanes', None) if underlay is not None else None
    try:
      return max(0, int(lanes())) if lanes is not None else 0
    except Exception:
      return 0

  @staticmethod
  def _map_lane_lines(scene, lanes: int) -> list[tuple[np.ndarray, int]]:
    """[(offsets, index of the model line it continues)] for the lanes mapd counts beyond those the model shows: lane
    lines one ego-lane width further out, on the side(s) with room before the model's road edge, cut at that edge."""
    if lanes < 2 or len(scene.lanes) != 4 or len(scene.edges) != 2 or len(scene.lane_probs) < 4:
      return []
    probs = scene.lane_probs
    if probs[1] < 0.5 or probs[2] < 0.5:
      return []
    width = scene.lanes[2] - scene.lanes[1]
    at = int(np.argmin(np.abs(scene.grid - MAP_LANE_AT)))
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
      if room[side] - count[side] < 0.75:
        break
      count[side] += 1
    out = []
    for side, outer, edge, step in ((0, left, scene.edges[0], -1.0), (1, right, scene.edges[1], 1.0)):
      for k in range(1, count[side] + 1):
        line = scene.lanes[outer] + step * k * width
        inside = sign * step * (edge - line) > 0.5
        out.append((np.where(inside, line, np.nan), outer))
    return out

  def _build_road(self, scene, reference: Reference, reach=MAX_DRAW_DISTANCE, share=0.0) -> RoadDraw:
    """The road fill, edges and lane lines as ground-plane strips in meters, each ending at its own distance
    (with SOFT_ENDS off, a hard cut there: one strip per unbroken line).

    Each line stops at min(reach, where its own yStd passes bem.LINE_STD_LIMIT, its data end) and fades out over its
    last bem.end_fade_length metres as a few constant-alpha strips (LINE_ALPHA_STEP), unless that soft end starts
    beyond the reference zoom's top edge, where it could not be seen."""
    grid = scene.grid
    start, top = self.config.x_min, reference.view.x_max if ROAD_SOFT_ENDS else -math.inf
    road_ops: list = []
    pair = self._road_pair(scene)
    if pair:
      (a, a_std), (b, b_std) = pair
      end = min(reach, bem.std_end(grid, a_std), bem.std_end(grid, b_std))
      rows = bem.line_rows(grid, np.where(np.isfinite(b), a, np.nan), end, start, TAIL_STEP, top, share)
      if rows is not None:
        xs, ya, ok, end, fade = rows
        ok_b = np.isfinite(b)
        yb = np.interp(xs, grid[ok_b], b[ok_b]) if np.count_nonzero(ok_b) >= 2 else np.full(xs.shape, np.nan)
        road_ops = self._faded_strips(np.stack((xs, ya), axis=1), np.stack((xs, yb), axis=1), ok & np.isfinite(yb),
                                      bem.alpha_groups(bem.taper(xs, end, fade), LINE_ALPHA_STEP), ROAD,
                                      (255 if self._map_vis >= 1.0 else 215) * self.opacity)
    # Lines with the same rows (the usual case: one model frame, one end) share one ribbon pass.
    styles = self._line_styles(scene)
    rows = [bem.line_rows(grid, line[0], min(reach, bem.std_end(grid, line[5])), start, TAIL_STEP, top, share) for line in styles]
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
      groups = bem.alpha_groups(bem.taper(xs, end, fade), LINE_ALPHA_STEP)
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

  def _path_end(self, scene, reach: float) -> float:
    """min(camera rule, reach, a lead's rear bumper - 1 m for each lead within LEAD_LATERAL_GATE of the path)."""
    end = min(camera_path_end(scene.lead_one_d, scene.draw_distance), reach)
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
    share = round(self._ease('path_share', LEAD_PATH_FADE_SHARE if scene.leads else FADE_SHARE), 2)
    style = self.road_style
    mode = path_mode(style)
    build = lambda: self._build_path(scene, reference, end, share)  # noqa: E731
    if scene.engaged and mode == 'rainbow':  # animated: rebuilt every frame
      return build()
    arrays = (scene.grid, scene.path, self._accel(scene), scene.path_curvature)
    key = (reference.key, self.opacity, tuple(map(id, arrays)), end, self._throttle_blend, scene.engaged, scene.experimental,
           mode, style.get('path'), share)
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

  def _build_path(self, scene, reference: Reference, end: float, share: float = FADE_SHARE) -> PathDraw:
    """The path from just ahead of the ego to `end` as a ground-plane ribbon in meters, ending softly over its last
    bem.end_fade_length metres.

    Single-colour modes step that fade through constant-alpha strips (rows every TAIL_STEP in the fade, so each
    strip is within PATH_ALPHA_STEP / 2 of the smooth alpha); per-row colour modes keep per-vertex quads."""
    grid, ys_all = scene.grid, scene.path
    x0 = EGO_FRONT - 0.5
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
    ok = np.ones(xs.size, dtype=bool)
    left, right = bem.ribbon_sides(np.stack((xs, ys), axis=1), self._half_width(PATH_WIDTH, PATH_MIN_PX, xs, reference), ok)
    taper = bem.taper(xs, xs[-1], fade)
    strips: list = []
    quads: Layer = EMPTY
    if self._per_vertex_path(scene):
      accel = self._accel(scene)
      accel_rows = np.interp(xs, grid, np.nan_to_num(accel)) if accel is not None else np.empty(0)
      rows = self._path_rows(scene, (xs - xs[0]) / max(1e-3, xs[-1] - xs[0]), accel_rows)
      rows[:, 3] *= taper
      quads = _ribbon_quads(left, right, rows, ok)
      factor = rows[:, 3] / 255
    else:
      rgb, alpha = self._path_rgb_alpha(scene)
      factor = taper * alpha / 255
      groups = [(s, e, a) for s, e, a in bem.alpha_groups(factor, PATH_ALPHA_STEP) if a * 255 >= 1.0]
      strips = _strips(bem.strip_points(left, right), [(s, e) for s, e, _ in groups], [(*rgb, 255 * a) for _, _, a in groups])
    edge = self._curve_edge(scene, xs, left, right, factor)
    heading = math.atan2(ys[-1] - ys[-2], xs[-1] - xs[-2])
    return PathDraw(strips, quads, edge, (float(xs[-1]), float(ys[-1]), heading))

  @staticmethod
  def _curve_edge(scene, xs, left, right, factor) -> list:
    """Taper both rails into the distance and emphasize the outside edge on tight bends."""
    width = (0.095 * np.clip(1.0 - (xs - xs[0]) / max(1.0, xs[-1] - xs[0]), 0.0, 1.0))[:, None]
    inset = (right - left) * width
    tint = (233, 218, 255, 175 * float(factor[0]))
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
          ops.append(_strip(bem.strip_points(outer[lo:hi], inner[lo:hi]), (255, 255, 255, 120 * a)))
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
      ops.append(self._stop_line(scene, scene.stop_d, reference, _rgba(STOP_RED if scene.should_stop else STOP_LINE, 235 * a)))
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
    if 2 <= len(lanes) <= 6 and len(scene.edges) == 2 and NAV_LANES_RANGE[0] < lane_x < min(NAV_LANES_RANGE[1], far):
      left, right = (bem.lateral_at(scene.grid, edge, lane_x, math.nan) for edge in scene.edges)
      width = (right - left) / len(lanes) if math.isfinite(left) and math.isfinite(right) else math.nan
      if 2.5 <= width <= 5.0:
        heading = self._road_heading(scene, lane_x)
        for i, (active, directions, active_direction) in enumerate(lanes):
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
    """[(class, x)] of the map's stop signs, traffic lights and yield signs on the car's own road ahead, one per
    intersection, nearest first. Placed with the map's alignment, like the buildings."""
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
        raw = to_car(controls[:, 1:3], *pose)  # the frame the map segments are in
        held = self._control_masks[id(mesh)] = (mesh, now, point_segment_distance(raw, roads) <= CONTROL_ON_ROAD)
      on_road = held[2]
      xy = to_car(controls[:, 1:3], *pose, lateral, turn)
      for index, (cls, (x, y), ok) in enumerate(zip(controls[:, 0].astype(int), xy, on_road, strict=True)):
        if ok and CONTROL_RANGE[0] + EGO_FRONT < x < far and abs(y - self._lateral_at(scene, x)) <= CONTROL_PATH_Y:
          found.append((float(x), int(cls), float(y), (id(mesh), index)))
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
    now = self.clock()
    held = getattr(self, '_tiles_held', None)
    if held is None or held[0] != now or held[1] is not underlay:
      held = self._tiles_held = (now, underlay, underlay.buildings())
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
    from openpilot.starpilot.ui.birds_eye_map import to_car
    lateral, turn = self._map_shift
    far = min(PLACE_RANGE[1], view.x_max)
    found = []
    for mesh, pose in tiles:
      extras = getattr(mesh, 'scenery', None)
      if pose is None or extras is None or not len(extras.places):
        continue
      xy = to_car(extras.places[:, 2:4], *pose, lateral, turn)
      near = np.flatnonzero((xy[:, 0] > PLACE_RANGE[0] + EGO_FRONT) & (xy[:, 0] < far) & (np.abs(xy[:, 1]) < PLACE_SIDE))
      for i in near.tolist():
        found.append((float(xy[i, 0]), float(xy[i, 1]), int(extras.places[i, 0]), int(extras.places[i, 1]), extras.labels[i]))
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
    base_y = math.copysign(6.2, y) if signal and abs(y) < 6.2 else y
    base, head = bem.car_to_widget(np.array([[x, base_y, 0.0], [x, y, height]]), rect, view=view)
    cx, cy = map(float, head)
    px = float(np.clip(CONTROL_SIGN_M / float(bem.meters_per_pixel(x, view)), 0.8 * font, 1.6 * font))
    if cy - px * 0.65 < rect.y or not rect.x < cx < rect.x + rect.width:
      return None
    color = _color((185, 193, 205), 230 * alpha)
    bx, by = map(float, base)
    thick = max(2, round(px * 0.09))
    rl.draw_rectangle(round(bx) - thick // 2, round(cy), thick, max(1, round(by - cy)), color)
    if signal:
      rl.draw_rectangle(round(min(bx, cx)), round(cy), round(abs(bx - cx)) + 1, thick, color)
    return cx, cy, px

  def _stop_face(self, cx, cy, px, alpha):
    centre = rl.Vector2(cx, cy)
    for radius, rgb in ((px * 0.5, (255, 255, 255)), (px * 0.43, STOP_SIGN_RED)):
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
    """Draw mapped controls. The nearest signal can reflect the active green-light departure notice."""
    from openpilot.starpilot.navigation.building_tiles import STOP_SIGN, TRAFFIC_SIGNALS
    a = self.opacity * self._map_vis
    font = self._font_size(rect)
    places = self._control_places(scene, view)
    self._control_xy = []
    for cls, x, y, key in reversed(places):
      if x > view.x_max:
        continue
      signal = cls == TRAFFIC_SIGNALS
      if not signal and abs(y - self._lateral_at(scene, x)) < 2.0:
        y = self._lateral_at(scene, x) + 3.5
      marker = self._post(rect, view, x, y, signal, font, a)
      if marker is None:
        continue
      cx, cy, px = marker
      if signal or cls == STOP_SIGN:
        self._control_xy.append((signal, x, y))
      if cls == STOP_SIGN:
        self._stop_face(cx, cy, px, a)
      elif cls == TRAFFIC_SIGNALS:
        w, h = px * 0.46, px * 1.1
        box = rl.Rectangle(cx - w / 2, cy - h / 2, w, h)
        rl.draw_rectangle_rounded(rl.Rectangle(box.x - 2, box.y - 2, w + 4, h + 4), 0.4, 6, _color((200, 204, 212), 230 * a))
        rl.draw_rectangle_rounded(box, 0.4, 6, _color(LIGHT_HOUSING, 255 * a))
        lamps = OBJECT_LAMPS
        if key == places[0][3] and x - EGO_FRONT <= 45.0 and self.clock_ns() < self._green_notice_until_ns:
          lamps = (OBJECT_LAMPS[0], OBJECT_LAMPS[1], (40, 220, 110))
        for i, rgb in enumerate(lamps):
          rl.draw_circle_v(rl.Vector2(cx, box.y + h * (0.2 + 0.3 * i)), w * 0.32, _color(rgb, 255 * a))
      else:  # yield: a red-rimmed triangle, point down
        r = px * 0.6
        top, left, right = (cx - r, cy - r * 0.5), (cx + r, cy - r * 0.5), (cx, cy + r * 0.9)
        rl.draw_triangle(rl.Vector2(*left), rl.Vector2(*top), rl.Vector2(*right), _color(YIELD_RED, 255 * a))
        k, mid = 0.55, (cx, cy - r * 0.03)
        inner = [rl.Vector2(mid[0] + (p[0] - mid[0]) * k, mid[1] + (p[1] - mid[1]) * k) for p in (left, top, right)]
        rl.draw_triangle(*inner, _color((255, 255, 255), 255 * a))

  # ---- detected objects -------------------------------------------------------------------------

  def _object_car_poses(self, scene, view, leads) -> list[tuple[float, tuple]]:
    """(alpha, (x, y, heading)) of each remembered detected car that is not a drawn lead, far to near."""
    taken = [(x, y) for _, (x, y, _) in leads]
    out = []
    for o in self.objects.shown:
      if o.cls != VEHICLE:
        continue
      cx = o.x + LEAD_LENGTH / 2  # the box's bottom edge is the car's near end
      if not -OBJECT_BEHIND <= cx <= view.x_max:
        continue
      if any(abs(cx - lx) < OBJECT_LEAD_GAP[0] + OBJECT_LEAD_GAP_PER_M * max(lx, 0.0) and abs(o.y - ly) < OBJECT_LEAD_GAP[1]
             for lx, ly in taken):
        continue
      heading = self._road_heading(scene, cx) if scene.valid and cx > 0 else 0.0
      if any(abs(cx - x) < LEAD_LENGTH * 0.8 and abs(o.y - y) < LEAD_WIDTH * 0.8 for _, (x, y, _) in out):
        continue
      out.append((o.alpha, (cx, o.y, heading)))
    out.sort(key=lambda item: -item[1][0])
    return out

  def _object_cars_cpu(self, view) -> None:
    if not self._object_cars:
      return
    poses = tuple((round(x / LEAD_POSE_STEP) * LEAD_POSE_STEP, round(y / LEAD_POSE_STEP) * LEAD_POSE_STEP, round(h, 3))
                  for _, (x, y, h) in self._object_cars)
    palettes = []
    for alpha, _ in self._object_cars:
      a = int(round(255 * OBJECT_CAR_ALPHA * alpha * self.opacity / 16) * 16)
      palettes.append(((OBJECT_CAR, a), (LEAD_GLASS, a), (LEAD_LIGHT, a)))
    cars, _ = self._cars(view, poses, _car_mesh(LEAD_LENGTH, LEAD_WIDTH, fine=False), palettes)
    for ops in cars:
      _run(ops)

  def _object_markers(self, rect, view) -> None:
    """People, cyclists, hydrants, traffic lights and stop signs the detector found, standing where it put them."""
    shown = [o for o in self.objects.shown if o.cls != VEHICLE and -10.0 <= o.x <= view.x_max]
    if not shown:
      return
    font = self._font_size(rect)
    signals = []
    for o in sorted((o for o in shown if o.cls == TRAFFIC_LIGHT), key=lambda o: (-o.alpha, o.x)):
      if not any(abs(o.x - other.x) < CONTROL_MERGE and abs(o.y - other.y) < 4.0 for other in signals):
        signals.append(o)
    markers = [o for o in shown if o.cls != TRAFFIC_LIGHT] + signals
    for o in sorted(markers, key=lambda o: -o.x):
      if o.cls in (STOP_SIGN, TRAFFIC_LIGHT) and any(
          signal == (o.cls == TRAFFIC_LIGHT) and abs(o.x - x) < 12 and abs(o.y - y) < 8 for signal, x, y in self._control_xy):
        continue  # the map already draws this one
      foot = bem.car_to_widget(np.array([[o.x, o.y, 0.0]]), rect, view=view)[0]
      fx, fy = float(foot[0]), float(foot[1])
      if not (rect.x - 20 < fx < rect.x + rect.width + 20 and rect.y < fy < rect.y + rect.height + 40):
        continue
      a = o.alpha * self.opacity
      metres = float(bem.meters_per_pixel(max(o.x, 1.0), view))
      if o.cls in (PERSON, CYCLIST):
        head = bem.car_to_widget(np.array([[o.x, o.y, PERSON_HEIGHT]]), rect, view=view)[0]
        self._figure(fx, fy, float(np.clip(fy - float(head[1]), 0.7 * font, 2.2 * font)), o.cls == CYCLIST, a)
      elif o.cls == HYDRANT:
        h = float(np.clip(0.8 / metres, 0.45 * font, 0.9 * font))
        w = h * 0.5
        rl.draw_rectangle_rounded(rl.Rectangle(fx - w / 2 - 1, fy - h - 1, w + 2, h + 2), 0.4, 6, _color((20, 20, 24), 200 * a))
        rl.draw_rectangle_rounded(rl.Rectangle(fx - w / 2, fy - h, w, h), 0.4, 6, _color(OBJECT_HYDRANT, 255 * a))
        rl.draw_rectangle(int(fx - w * 0.8), int(fy - h * 0.62), int(w * 1.6), max(2, int(h * 0.14)), _color(OBJECT_HYDRANT, 255 * a))
      else:
        marker = self._post(rect, view, o.x, o.y, o.cls == TRAFFIC_LIGHT, font, a)
        if marker is None:
          continue
        cx, cy, px = marker
        if o.cls == STOP_SIGN:
          self._stop_face(cx, cy, px, a)
        else:
          w, h = px * 0.46, px * 1.1
          box = rl.Rectangle(cx - w / 2, cy - h / 2, w, h)
          rl.draw_rectangle_rounded(rl.Rectangle(box.x - 2, box.y - 2, w + 4, h + 4), 0.4, 6, _color((200, 204, 212), 230 * a))
          rl.draw_rectangle_rounded(box, 0.4, 6, _color(LIGHT_HOUSING, 255 * a))
          for i, rgb in enumerate(OBJECT_LAMPS):
            rl.draw_circle_v(rl.Vector2(cx, box.y + h * (0.2 + 0.3 * i)), w * 0.32, _color(rgb, 255 * a))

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
      colours = np.concatenate((np.minimum(255.0, rgb * k[:, None]), alpha[:, None]), axis=1).tolist()
      offset = base + c * per_car * vector2
      ops: list = [(fan, offset + starts[f] * vector2, counts[f], _ccolor(colours[f]))
                   for f in np.flatnonzero(visible[c] & (alpha > 0)).tolist()]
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

  def _route_status(self, rect) -> None:
    if self._route_approximate:
      size = self._font_size(rect) * SUBLABEL_SCALE
      self._outlined("Approximate GPS route", size, rect.x + 12, rect.y + rect.height - size - 12, (245, 185, 91))

  def _navigation_route(self, scene, x_max: float, tiles: bool = False) -> list:
    underlay = self.map_underlay
    if underlay is None:
      return []
    if tiles and getattr(underlay, 'decorate', None) is None:
      underlay.decorate = _map_cells  # each tile's draw data, built once on the tile reader's thread
    if hasattr(underlay, 'vehicle_speed'):
      underlay.vehicle_speed = getattr(scene, 'v_ego', None)
    placed = underlay.update()
    if placed is None:
      self._map_locked = False
      self._map_vis = 0.0
      self._map_segments = np.empty((0, 2, 2))
      return []
    lateral, turn = self._map_alignment(scene, placed)
    now = self.clock()
    dt = 0.0 if self._map_clock is None else min(max(now - self._map_clock, 0.0), 0.5)
    self._map_clock = now
    step = dt / MAP_FADE_S
    self._map_vis = min(1.0, self._map_vis + step) if self._map_locked else max(0.0, self._map_vis - step)
    if tiles and self._map_vis > 0.0:
      self._map_tiles(placed, lateral, turn, x_max)
    nav = self.navigation
    if nav is None or getattr(nav, 'arrived', False) or not getattr(nav, 'route', ()):
      return []
    route = underlay.route(nav.route)
    if route is None:
      return []
    return self._route_ops(scene, *route, lateral if self._map_vis else 0.0, turn if self._map_vis else 0.0, x_max, placed)

  def _buildings(self, view) -> None:
    """3D buildings from the map, extruded from their footprints and placed like the road lines, with the fences,
    walls and hedges. Drawn after the ground (a building always covers the ground behind it) with depth testing
    among themselves, before the cars."""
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
    from openpilot.starpilot.ui.birds_eye_map import pose_matrix
    lateral, turn = self._map_shift
    _raw.rlDrawRenderBatchActive()
    if depth and gpu.depth_bits() == 0:
      return  # no depth buffer on this target: buildings would overlap wrongly, so they are left out
    modelview, outer = _matrix_array(_raw.rlGetMatrixModelview()), _matrix_array(_raw.rlGetMatrixTransform())
    if np.allclose(outer, modelview):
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
      for buffers, pose in drawn:
        mvp = camera @ pose_matrix(*pose, lateral=lateral, turn=turn)
        gpu.uniform_matrix(gpu.loc_mvp, _CMatrix(*mvp.astype(np.float32).ravel().tolist()))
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
    were built once off the render thread; a frame only picks the cells in view and sets one matrix per tile."""
    from openpilot.starpilot.ui.birds_eye_map import pose_matrix, to_car
    a = int(MAP_ALPHA * self.opacity * self._map_vis)
    if self._map_colours[0] != a:
      colours = {c: _ccolor(_rgba(MAP_FILL[c], a)) for c in MAP_EDGE}
      colours.update({MAP_EDGE_KEY + c: _ccolor(_rgba(rgb, a)) for c, rgb in MAP_EDGE.items()})
      self._map_colours = a, colours
    colours = self._map_colours[1]
    fallback = colours[4]
    _raw.rlDrawRenderBatchActive()
    camera = _raw.rlGetMatrixModelview()
    outer = _matrix_array(camera)
    try:
      for anchor, pose in placed:
        cells = anchor.drawn
        if not isinstance(cells, MapCells) or not len(cells.centres):
          continue
        x, y = to_car(cells.centres, *pose, lateral, turn).T
        r = cells.radii
        shown = (x > -MAP_BEHIND - r) & (x < x_max + r) & (np.abs(y) < MAP_BEHIND + x_max * 0.9 + r)
        if not shown.any():
          continue
        calls = cells.calls
        ops = [(func, ptr, n, colours.get(key, fallback))
               for func, ptr, n, key in map(calls.__getitem__, np.flatnonzero(shown[cells.cell_of]).tolist())]
        placed_camera = outer @ pose_matrix(*pose, lateral=lateral, turn=turn)
        _raw.rlSetMatrixModelview(_CMatrix(*placed_camera.astype(np.float32).ravel().tolist()))
        _run(ops)
        _raw.rlDrawRenderBatchActive()
    finally:
      _raw.rlSetMatrixModelview(camera)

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

  def _near_segments(self, anchor, pose) -> np.ndarray:
    """A tile's segments within MAP_NEAR of the car, re-selected only after it moves MAP_NEAR_STEP."""
    held = self._map_near.get(id(anchor))
    if held is None or held[0] is not anchor or abs(held[1] - pose[0]) + abs(held[2] - pose[1]) > MAP_NEAR_STEP:
      segments = anchor.segments
      reach = MAP_NEAR + MAP_NEAR_STEP
      lo, hi = segments.min(axis=1), segments.max(axis=1)  # a long straight segment counts when its box is near
      car = np.array(pose[:2])
      near = segments[np.all((lo - reach < car) & (car < hi + reach), axis=1)]
      held = self._map_near[id(anchor)] = (anchor, pose[0], pose[1], near)
    return held[3]

  def _map_alignment(self, scene, placed) -> tuple[float, float]:
    """The map's (lateral, turn) correction: map matching, so the car sits on its road in the map.

    The car is snapped onto the nearest map road heading its way (within MAP_MATCH_Y, MAP_MATCH_ANGLE), turned to
    that road's heading. Where the model sees the road's edges, its centre picks the lane; otherwise the car is
    put half a lane right of the road's centre line. The first match snaps; later ones ease."""
    from openpilot.starpilot.ui.birds_eye_map import ALIGN_X, road_at, to_car
    self._map_near = {key: held for key, held in self._map_near.items() if any(held[0] is a for a, _ in placed)}
    parts = [to_car(near.reshape(-1, 2), *pose).reshape(-1, 2, 2)
             for anchor, pose in placed if len(near := self._near_segments(anchor, pose))]
    segments = np.concatenate(parts) if parts else np.empty((0, 2, 2))
    self._map_segments = segments
    self._map_placed = placed
    target = None
    model_x = min(ALIGN_X, scene.draw_distance - 1.0)
    left = right = math.nan
    if scene.valid and len(scene.edges) == 2 and model_x >= 3.0:
      left, right = (bem.lateral_at(scene.grid, edge, model_x, math.nan) for edge in scene.edges)
    if not self.gpu_render and math.isfinite(left) and math.isfinite(right) and 4.0 < right - left < 40.0:
      centre = 0.0 if self.gpu_render else (left + right) / 2  # the GPU map: the road's centre line under the car
      road = road_at(segments, x=model_x, max_y=MAP_MATCH_Y, max_angle=MAP_MATCH_ANGLE)
      if road is not None:
        y, angle = road
        turn = self._road_heading(scene, model_x) - angle
        target = (centre - (y + model_x * math.tan(turn)), turn)
        self._camera_match_at = self.clock()
    else:  # the GPU map, or no model road: the road at the car itself, nearest to its GPS position (curves can't
      # swap it for a neighbour the way a match 12 m ahead can)
      road = road_at(segments, x=0.0, max_y=MAP_MATCH_Y, max_angle=MAP_MATCH_ANGLE)
      held = not self.gpu_render and self._map_locked and \
        self.clock() - getattr(self, '_camera_match_at', -math.inf) < MAP_CAMERA_HOLD_S
      if road is not None and held:
        target = self._map_shift
      elif road is not None:
        y, angle = road
        offset = 0.0 if self.gpu_render else MAP_LANE_OFFSET
        target = (-offset - y, 0.0 if self.gpu_render else -angle)  # the road's centre half a lane to the car's left (under it, on the GPU map)
    now = self.clock()
    if target is not None:
      if self._map_locked:
        self.stats.maximum("match_delta_max_m", abs(target[0] - self._map_shift[0]))
      if not self._map_locked:
        self._map_shift = target
      else:
        rate = GPU_MAP_ALIGN_RATE if self.gpu_render else MAP_ALIGN_RATE  # the GPU map centres the road under the car: keep up
        self._map_shift = tuple(old + (new - old) * rate for old, new in zip(self._map_shift, target, strict=True))
      self._map_locked, self._map_lock_at = True, now
    moving = scene.v_ego is not None and scene.v_ego > 2.0
    if self._map_locked and moving and now - self._map_lock_at > MAP_LOCK_LOST_S:
      self._map_locked = False
    return self._map_shift

  def _preview_places(self, scene, leads) -> list[tuple]:
    """(lead x, y, preview x, y, heading, rgb) of each lead whose PREVIEW_S position is worth showing."""
    out = []
    for lead, (x, y, _) in leads:
      if lead.ahead is None:
        continue
      dx, dy = lead.ahead
      if abs(dx) < PREVIEW_MIN[0] and abs(dy) < PREVIEW_MIN[1]:
        continue
      px, py = x + dx, y + dy
      if px - LEAD_LENGTH / 2 <= EGO_FRONT:
        continue  # behind the ego's bumper: nothing useful to show
      rgb = bem.lead_color(lead.d_rel, lead.v_rel if math.isfinite(lead.v_rel) else 0.0)
      out.append((x, y, px, py, self._road_heading(scene, px), rgb))
    return out

  @staticmethod
  def _preview_link(x, y, px, py) -> np.ndarray:
    return bem.segment_quad((x + px) / 2, (y + py) / 2, math.atan2(py - y, px - x), math.hypot(px - x, py - y), 0.12)

  def _lead_previews(self, scene, leads) -> list:
    """Ground ops: a faint outline where the model puts each lead in PREVIEW_S, joined to it by a thin line."""
    ops = []
    a = self.opacity
    for x, y, px, py, heading, rgb in self._preview_places(scene, leads):
      outline = car_plan(px, py, heading, LEAD_LENGTH, LEAD_WIDTH)
      ops += [_fan(self._preview_link(x, y, px, py), _rgba(rgb, 90 * a)), _fan(outline, _rgba(rgb, 30 * a)),
              _strip(bem.ring_strip(outline, GHOST_OUTLINE), _rgba(rgb, 150 * a))]
    return ops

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
    rgb, alpha = (GHOST_BLOCKED, 0.6) if blocked else (GHOST_GO, 0.5) if state >= 2 else (GHOST_PRE, 0.35)

    def build():
      outline = car_plan(EGO_FRONT - EGO_LENGTH / 2, side * width, 0.0, EGO_LENGTH, EGO_WIDTH)
      return [_fan(outline, _rgba(rgb, 40 * alpha * self.opacity)),
              _strip(bem.ring_strip(outline, GHOST_OUTLINE), _rgba(rgb, 255 * alpha * self.opacity))]
    return self._cached('ghost', (self.opacity, side, width, rgb, alpha), build)

  def _lead_poses(self, scene, view) -> list[tuple]:
    """(lead, (x, y, heading) of its centre), far to near, for the leads whose rear bumper is inside the view."""
    leads = [lead for lead in sorted(scene.leads, key=lambda lead: -lead.d_rel) if lead.d_rel + EGO_FRONT <= view.x_max]
    poses = []
    for lead in leads:
      # The body's rear bumper is at dRel ahead of the ego front bumper: exactly the gap the label prints.
      cx = lead.d_rel + EGO_FRONT + LEAD_LENGTH / 2
      poses.append((lead, (cx, lead.y, self._road_heading(scene, cx))))
    return poses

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
      palettes.append(((body, round(alpha)), (LEAD_GLASS, round(alpha)), (EGO_BRAKE if lit else LEAD_LIGHT, round(alpha))))
      rgbs.append(rgb)
    # Poses snap to LEAD_POSE_STEP, so a lead holding its place reuses last frame's projected body.
    poses = tuple((round(x / LEAD_POSE_STEP) * LEAD_POSE_STEP, round(y / LEAD_POSE_STEP) * LEAD_POSE_STEP, round(h, 3))
                  for _, (x, y, h) in leads)
    cars, screens = self._cached('lead_bodies', (id(view), poses, tuple(palettes)), lambda: self._cars(
      view, poses, _car_mesh(LEAD_LENGTH, LEAD_WIDTH, fine=False), palettes), keep=(view,))
    previous, self._labels = self._labels, []
    for (lead, _), rgb, ops, screen in zip(leads, rgbs, cars, screens, strict=True):
      _run(ops)
      if lead is leads[-1][0]:  # only the closest lead carries a distance
        self._lead_label(lead, rgb, screen, rect, size, previous, scene.hard_brake)

  def _lead_label(self, lead, rgb, screen, rect, size, previous, hard_brake: bool) -> None:
    text = bem.distance_label(lead.d_rel, self.metric)
    box_w, box_h = self.text.measure(text, size)
    pad = LABEL_PAD
    x = float(screen[:, 0].max()) + 10 + pad
    if x + box_w + pad > rect.x + rect.width - 8:
      x = float(screen[:, 0].min()) - 10 - pad - box_w
    y = min(max(float(screen[:, 1].mean()) - box_h / 2, rect.y + 4 + pad), rect.y + rect.height - box_h - 4 - pad)
    x, y = self._label_position(previous, x, y)
    if hard_brake:  # modelV2.meta.hardBrakePredicted: the nearest lead's distance pulses red
      pulse = 0.5 + 0.5 * math.sin(2 * math.pi * HARD_BRAKE_HZ * self.clock())
      rgb = tuple(round(c + (r - c) * pulse) for c, r in zip(rgb, STOP_RED, strict=True))
    self._outlined(text, size, x, y, rgb)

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
