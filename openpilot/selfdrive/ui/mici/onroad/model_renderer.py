import numpy as np
from openpilot.starpilot.ui.raylib import rl
from openpilot.cereal import log, messaging
from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.starpilot.navigation import nav_head_channel
from openpilot.starpilot.drive_state.forward import FORWARD_GEARS
from openpilot.starpilot.ui.path_markers import PathMarkers, valid_lead_numbers
from openpilot.starpilot.ui.rainbow_path import RainbowPath
from openpilot.starpilot.ui.road_colors import lane_color, path_mode, solid_gradient
from openpilot.starpilot.ui.onroad_customization import ROAD_COLORS
from openpilot.starpilot.lateral.lane_feedback import BLUE, direction as lane_centering_direction
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.locationd.calibrationd import HEIGHT_INIT
from openpilot.selfdrive.ui.ui_state import ui_state, UIStatus
from openpilot.selfdrive.ui.mici.onroad import blend_colors
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.shader_polygon import draw_polygon, Gradient
from openpilot.system.ui.widgets import Widget
from openpilot.selfdrive.ui.onroad.model_renderer import ModelGeometry, ModelPoints

try:
  from openpilot.starpilot.ui.native._ribbon import project as project_ribbons, shade as shade_ribbon
except ImportError:
  project_ribbons = shade_ribbon = None

CLIP_MARGIN = 500
MIN_DRAW_DISTANCE = 10.0
MAX_DRAW_DISTANCE = 100.0

THROTTLE_COLORS = [
  rl.Color(13, 248, 122, 102),   # HSLF(148/360, 0.94, 0.51, 0.4)
  rl.Color(114, 255, 92, 89),    # HSLF(112/360, 1.0, 0.68, 0.35)
  rl.Color(114, 255, 92, 0),     # HSLF(112/360, 1.0, 0.68, 0.0)
]

NO_THROTTLE_COLORS = [
  rl.Color(242, 242, 242, 102), # HSLF(148/360, 0.0, 0.95, 0.4)
  rl.Color(242, 242, 242, 89),  # HSLF(112/360, 0.0, 0.95, 0.35)
  rl.Color(242, 242, 242, 0),   # HSLF(112/360, 0.0, 0.95, 0.0)
]

LANE_LINE_COLORS = {
  UIStatus.DISENGAGED: rl.Color(200, 200, 200, 255),
  UIStatus.OVERRIDE: rl.Color(255, 255, 255, 255),
  UIStatus.ENGAGED: rl.Color(0, 255, 64, 255),
}


class ModelRenderer(PathMarkers, ModelGeometry, Widget):
  LINE_PX = (2, 4)
  LEAD_LINE_PX = (3, 6)  # Large UI lead stroke scaled from 1080 to 240 px.
  LEAD_INFO_FONT = 32

  def __init__(self):
    super().__init__()
    self._longitudinal_control = False
    self._experimental_mode = False
    self._blend_filter = FirstOrderFilter(1.0, 0.25, 1 / gui_app.target_fps)
    self._prev_allow_throttle = True
    self._default_path_gradient = None
    self._default_path_blend_factor = None
    self._lane_line_probs = np.zeros(4, dtype=np.float32)
    self._lane_centering_direction = 0
    self._road_edge_stds = np.zeros(2, dtype=np.float32)
    self._init_markers()
    self._path_offset_z = HEIGHT_INIT[0]

    # Initialize ModelPoints objects
    self._path = ModelPoints()
    self._lane_lines = [ModelPoints() for _ in range(4)]
    self._road_edges = [ModelPoints() for _ in range(2)]
    self._acceleration_x = np.empty((0,), dtype=np.float32)


    self._torque_filter = FirstOrderFilter(0, 0.1, 1 / gui_app.target_fps)
    self._ll_color_filter = FirstOrderFilter(0.0, 0.1, 1 / gui_app.target_fps)

    # 3x3 car space -> rect-origin space (draw methods add rect.x/y)
    self._car_space_transform = np.zeros((3, 3), dtype=np.float32)
    self._transform_dirty = True
    self._clip_region = None
    self._lane_projection_clip = None

    self._exp_gradient = Gradient(
      start=(0.0, 1.0),  # Bottom of path
      end=(0.0, 0.0),  # Top of path
      colors=[],
      stops=[],
    )
    self._disengaged_path_alpha = FirstOrderFilter(0.0, 0.1, 1 / gui_app.target_fps)
    self._rainbow_path = RainbowPath()
    self._nav_head_drive = None
    self._nav_head_enabled = False
    self.road_style = {}

    # Get longitudinal control setting from car parameters
    if car_params := Params().get("CarParams"):
      cp = messaging.log_from_bytes(car_params, car.CarParams)
      self._longitudinal_control = cp.openpilotLongitudinalControl


  def _draw_offset(self) -> tuple[float, float]:
    # the car space transform maps to rect-origin space
    return self._rect.x, self._rect.y

  def _render(self, rect: rl.Rectangle):
    sm = ui_state.sm
    replay = getattr(ui_state, 'replay_clock', None) is not None
    if replay and any(not sm.seen[service] or not sm.valid[service] or not sm.alive[service]
                      for service in ('modelV2', 'extrinsicsCalibration')):
      return

    self._torque_filter.update(-ui_state.sm['carOutput'].actuatorsOutput.torque)

    # Check if data is up-to-date
    if (sm.recv_frame["extrinsicsCalibration"] < ui_state.started_frame or
        sm.recv_frame["modelV2"] < ui_state.started_frame):
      return

    # Set up clipping region
    self._clip_region = rl.Rectangle(
      rect.x - CLIP_MARGIN, rect.y - CLIP_MARGIN, rect.width + 2 * CLIP_MARGIN, rect.height + 2 * CLIP_MARGIN
    )

    # Update state
    self._experimental_mode = sm['selfdriveState'].experimentalMode

    extrinsics_calibration = sm['extrinsicsCalibration']
    self._path_offset_z = extrinsics_calibration.height[0] if extrinsics_calibration.height else HEIGHT_INIT[0]

    if sm.updated['carParams']:
      self._longitudinal_control = sm['carParams'].openpilotLongitudinalControl

    model = sm['modelV2']
    radar_state = sm['radarState'] if sm.valid['radarState'] else None
    lead_one = radar_state.leadOne if radar_state else None
    if lead_one and lead_one.present and not valid_lead_numbers(lead_one):
      lead_one = None

    # Update model data when needed
    model_updated = sm.updated['modelV2']
    if model_updated or sm.updated['radarState'] or self._transform_dirty:
      if model_updated:
        self._update_raw_points(model)

      path_x_array = self._path.raw_points[:, 0]
      if path_x_array.size == 0:
        return

      self._update_model(lead_one, path_x_array, update_lane_geometry=model_updated or self._transform_dirty)
      self._transform_dirty = False

    active = self._visual_status() != UIStatus.DISENGAGED
    available = active or self._can_show_disengaged_path(sm)
    self._update_markers(sm, scene_available=available)

    if getattr(self, '_paint', True):
      self._draw_blind_spot_lanes(offset=self._draw_offset())
    if active:
      self._disengaged_path_alpha.x = 0.0
      self._draw_lane_lines()
      self._draw_path(sm)
    else:
      self._draw_disengaged_path(available)
    if available and not replay and self._paint:
      self._draw_nav_head()
    self._draw_markers()

  def _draw_nav_head(self):
    path = self._path.raw_points
    if len(path) < 2:
      return
    if self._nav_head_drive != ui_state.started_frame:
      self._nav_head_drive = ui_state.started_frame
      self._nav_head_enabled = nav_head_channel.enabled(ui_state.params)
    if not self._nav_head_enabled:
      return
    frame = nav_head_channel.latest()
    if frame is None:
      return
    line = frame.path.copy()
    line[:, 1] *= -1  # The head predicts left-positive, the camera frame uses right-positive.
    line[:, 2] = np.interp(line[:, 0], path[:, 0], path[:, 2])
    points = self._map_line_to_polygon(line, .15, self._path_offset_z, len(line) - 1)
    if len(points) >= 4:
      draw_polygon(self._rect, points + np.array(self._draw_offset(), dtype=np.float32), rl.Color(0, 235, 255, 220))

  @staticmethod
  def _can_show_disengaged_path(sm) -> bool:
    cp = ui_state.CP
    if not ui_state.started or cp is None or cp.passive or not sm.all_checks(['carState', 'modelV2', 'extrinsicsCalibration']):
      return False
    cs = sm['carState']
    return (sm['extrinsicsCalibration'].calStatus == log.ExtrinsicsCalibration.Status.calibrated and
            cs.canValid and not cs.canTimeout and
            cs.gearShifter in FORWARD_GEARS and
            not (cs.parkingBrake or cs.accFaulted or cs.steerFaultPermanent or cs.espDisabled or cs.invalidLkasSetting))

  def _draw_disengaged_path(self, available: bool) -> None:
    if not available:
      self._disengaged_path_alpha.x = 0.0
      return
    alpha = round(128 * self._disengaged_path_alpha.update(True))
    path = self._path.projected_points
    if alpha <= 1 or len(path) < 4 or len(path) % 2 or not np.isfinite(path).all():
      return
    left, right = np.split(path, 2)
    # Keep the monochrome standby ribbon near engaged width without moving its centerline.
    inner_left = .95 * left + .05 * right[::-1]
    inner_right = .95 * right + .05 * left[::-1]
    points = np.vstack((inner_left, inner_right)) + np.array(self._draw_offset(), dtype=np.float32)
    draw_polygon(self._rect, points, rl.Color(0, 0, 0, alpha))

  def _update_model(self, lead, path_x_array, *, update_lane_geometry: bool = True):
    """Update model visualization data based on model message"""
    max_distance = np.clip(path_x_array[-1], MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE)
    lane_distance = max_distance
    clip = self._clip_region
    if clip is None:
      return
    clip_key = (clip.x, clip.y, clip.width, clip.height)
    # Update path using raw points
    if lead and lead.present:
      lead_d = lead.dRel * 2.0
      max_distance = np.clip(lead_d - min(lead_d * 0.35, 10.0), 0.0, max_distance)

    y_off = 0.9
    max_idx = self._get_path_length_idx(path_x_array, max_distance)
    if update_lane_geometry or clip_key != getattr(self, "_lane_projection_clip", None):
      lane_max_idx = self._get_path_length_idx(self._lane_lines[0].raw_points[:, 0],
                                             lane_distance)
      lines = [*self._lane_lines, *self._road_edges]
      widths = [width * probability for width, probability in
                zip((0.12, 0.16, 0.16, 0.16), self._lane_line_probs, strict=True)]
      widths.extend((0.16, 0.16, y_off))
      source = [line.raw_points[:lane_max_idx + 1] for line in lines]
      source.append(self._path.raw_points[:max_idx + 1])
      polygons = self._map_lines_to_polygons(source, widths, max(lane_max_idx, max_idx),
                                            z_offsets=(0, 0, 0, 0, 0, 0, self._path_offset_z), invert_last=True)
      for line, polygon in zip(lines, polygons[:-1], strict=True):
        line.projected_points = polygon
      self._path.projected_points = polygons[-1]
      self._lane_projection_clip = clip_key
    else:
      self._path.projected_points = self._map_line_to_polygon(
        self._path.raw_points, y_off, self._path_offset_z, max_idx, allow_invert=False
      )

    self._update_experimental_gradient()

  def _update_experimental_gradient(self):
    """Pre-calculate experimental mode gradient colors"""
    if not self._experimental_mode:
      return

    if (shade_ribbon is not None and self._path.projected_points.dtype == np.float32 and
        self._acceleration_x.dtype == np.float32 and self._rect.height > 0):
      self._exp_gradient.colors, self._exp_gradient.stops = shade_ribbon(
        self._path.projected_points, self._acceleration_x, self._rect.y, self._rect.height, rl.Color)
      return

    path_pts = self._path.projected_points
    if self._rect.x or self._rect.y:
      path_pts = path_pts + np.array([self._rect.x, self._rect.y], dtype=np.float32)
    max_len = min(len(path_pts) // 2, len(self._acceleration_x))

    hues = []
    saturations = []
    gradient_stops = []

    i = 0
    while i < max_len:
      # Some points (screen space) are out of frame (rect space)
      track_y = path_pts[i][1]
      if track_y < self._rect.y or track_y > (self._rect.y + self._rect.height):
        i += 1
        continue

      # Calculate color based on acceleration (0 is bottom, 1 is top)
      lin_grad_point = 1 - (track_y - self._rect.y) / self._rect.height

      # speed up: 120, slow down: 0
      path_hue = 60 + self._acceleration_x[i] * 35

      saturation = min(abs(self._acceleration_x[i] * 1.5), 1)
      hues.append(path_hue)
      saturations.append(saturation)
      gradient_stops.append(lin_grad_point)

      # Skip a point, unless next is last
      i += 1 + (1 if (i + 2) < max_len else 0)

    if gradient_stops:
      hues = np.clip(hues, 0, 120) / 360.0
      lightness = np.interp(saturations, [0.0, 1.0], [0.95, 0.62])
      alphas = np.interp(gradient_stops, [0.75 / 2.0, 0.75], [0.4, 0.0])
      self._exp_gradient.colors = [self._hsla_to_color(h, s, l, a)
                                   for h, s, l, a in zip(hues, saturations, lightness, alphas, strict=True)]
    else:
      self._exp_gradient.colors = []
    self._exp_gradient.stops = gradient_stops



  def _get_ll_color(self, prob: float, adjacent: bool, left: bool):
    alpha = 0.0 if prob < 0.0 else 0.7 if prob > 0.7 else prob
    if adjacent:
      _base_color = LANE_LINE_COLORS.get(self._visual_status(), LANE_LINE_COLORS[UIStatus.DISENGAGED])
      color = rl.Color(_base_color.r, _base_color.g, _base_color.b, int(alpha * 255))
      color = lane_color(getattr(self, "road_style", {}), True, color, prob)

      # turn adjacent lls orange if torque is high
      torque = self._torque_filter.x
      high_torque = abs(torque) > 0.6
      if high_torque and (left == (torque > 0)):
        color = blend_colors(
          color,
          rl.Color(255, 115, 0, int(alpha * 255)),  # orange
          np.interp(abs(torque), [0.6, 0.8], [0.0, 1.0])
        )
    else:
      color = rl.Color(255, 255, 255, int(alpha * 255))
      color = lane_color(getattr(self, "road_style", {}), False, color, prob)

    if self._visual_status() == UIStatus.DISENGAGED:
      color = rl.Color(0, 0, 0, int(alpha * 255))

    return color

  def _draw_lane_lines(self):
    """Draw lane lines and road edges. Two closest lines should be green (lane line or road edges)."""
    offset = np.array([self._rect.x, self._rect.y], dtype=np.float32) if self._rect.x or self._rect.y else None
    self._lane_centering_direction = lane_centering_direction(ui_state.sm, ui_state.display_time_ns(), ui_state.started_frame)
    if not getattr(self, '_paint', True):
      return

    for i, lane_line in enumerate(self._lane_lines):
      if lane_line.projected_points.size == 0:
        continue

      color = self._get_ll_color(float(self._lane_line_probs[i]), i in (1, 2), i in (0, 1))
      if (i == 1 and self._lane_centering_direction < 0) or (i == 2 and self._lane_centering_direction > 0):
        color = rl.Color(*BLUE, int(np.clip(self._lane_line_probs[i], 0.0, 0.7) * 255))
      points = lane_line.projected_points
      draw_polygon(self._rect, points if offset is None else points + offset, color)

    for i, road_edge in enumerate(self._road_edges):
      if road_edge.projected_points.size == 0:
        continue

      # if closest lane lines are not confident, make road edges green
      color = self._get_ll_color(float(1.0 - self._road_edge_stds[i]), float(self._lane_line_probs[i + 1]) < 0.25, i == 0)
      points = road_edge.projected_points
      draw_polygon(self._rect, points if offset is None else points + offset, color)

  def _draw_path(self, sm):
    """Draw path with dynamic coloring based on mode and throttle state."""
    if not self._path.projected_points.size:
      return

    replay = getattr(ui_state, 'replay_clock', None) is not None
    plan_known = not replay or (sm.seen['longitudinalPlan'] and sm.valid['longitudinalPlan'] and sm.alive['longitudinalPlan'])
    if plan_known:
      allow_throttle = sm['longitudinalPlan'].allowThrottle or not self._longitudinal_control
      self._blend_filter.update(int(allow_throttle))

    now_ns = ui_state.display_time_ns()
    style = getattr(self, "road_style", {})
    mode = path_mode(style)
    if mode == "rainbow":
      car_fresh = bool(sm.valid.get('carState', False) and sm.alive.get('carState', False) and
                       sm.recv_frame['carState'] >= ui_state.started_frame)
      speed = float(sm['carState'].vEgo) if car_fresh and sm.updated['carState'] else None
      self._rainbow_path.update(now_ns, speed, source_alive=car_fresh)
    if not getattr(self, '_paint', True):
      return

    path_pts = self._path.projected_points
    if self._rect.x or self._rect.y:
      path_pts = path_pts + np.array([self._rect.x, self._rect.y], dtype=np.float32)
    if mode == "rainbow":
      draw_polygon(self._rect, path_pts, gradient=self._rainbow_path.gradient())
      return
    if mode == "color":
      draw_polygon(self._rect, path_pts, gradient=solid_gradient(style.get("path", ROAD_COLORS["path"])))
      return

    if not self._experimental_mode and not plan_known:
      draw_polygon(self._rect, self._path.projected_points, rl.Color(255, 255, 255, 30))
      return

    if self._experimental_mode:
      # Draw with acceleration coloring
      if self._visual_status() == UIStatus.DISENGAGED:
        draw_polygon(self._rect, path_pts, rl.Color(0, 0, 0, 90))
      elif len(self._exp_gradient.colors) > 1:
        draw_polygon(self._rect, path_pts, gradient=self._exp_gradient)
      else:
        draw_polygon(self._rect, path_pts, rl.Color(255, 255, 255, 30))
    else:
      # Blend throttle/no throttle colors based on transition
      blend_factor = round(self._blend_filter.x * 100) / 100
      if blend_factor != getattr(self, "_default_path_blend_factor", None):
        self._default_path_gradient = Gradient(
          start=(0.0, 1.0),  # Bottom of path
          end=(0.0, 0.0),  # Top of path
          colors=self._blend_colors(NO_THROTTLE_COLORS, THROTTLE_COLORS, blend_factor),
          stops=[0.0, 0.5, 1.0],
        )
        self._default_path_blend_factor = blend_factor
      gradient = self._default_path_gradient

      if self._visual_status() == UIStatus.DISENGAGED:
        draw_polygon(self._rect, path_pts, rl.Color(0, 0, 0, 90))
      else:
        draw_polygon(self._rect, path_pts, gradient=gradient)

  @staticmethod
  def _get_path_length_idx(pos_x_array: np.ndarray, path_height: float) -> int:
    """Get the index corresponding to the given path height"""
    if len(pos_x_array) == 0:
      return 0
    indices = np.where(pos_x_array <= path_height)[0]
    return indices[-1] if indices.size > 0 else 0



  def _map_line_to_polygon(self, line: np.ndarray, y_off: float, z_off: float, max_idx: int, allow_invert: bool = True) -> np.ndarray:
    """Convert 3D line to 2D polygon for rendering."""
    if line.shape[0] == 0:
      return np.empty((0, 2), dtype=np.float32)

    if project_ribbons is not None and max_idx >= 0 and self._car_space_transform.dtype == line.dtype == np.float32:
      return project_ribbons((line,), (y_off,), max_idx, (z_off,), not allow_invert, self._car_space_transform, self._clip_region)[0]

    # Slice points and filter non-negative x-coordinates
    points = line[:max_idx + 1]
    points = points[points[:, 0] >= 0]
    if points.shape[0] == 0:
      return np.empty((0, 2), dtype=np.float32)

    N = points.shape[0]
    # Generate left and right 3D points in one array using broadcasting
    offsets = np.array([[0, -y_off, z_off], [0, y_off, z_off]], dtype=np.float32)
    points_3d = points[None, :, :] + offsets[:, None, :]  # Shape: 2xNx3
    points_3d = points_3d.reshape(2 * N, 3)  # Shape: (2*N)x3

    # Transform all points to projected space in one operation
    proj = self._car_space_transform @ points_3d.T  # Shape: 3x(2*N)
    proj = proj.reshape(3, 2, N)
    left_proj = proj[:, 0, :]
    right_proj = proj[:, 1, :]

    # Filter points where z is sufficiently large
    valid_proj = (np.abs(left_proj[2]) >= 1e-6) & (np.abs(right_proj[2]) >= 1e-6)
    if not np.any(valid_proj):
      return np.empty((0, 2), dtype=np.float32)

    # Compute screen coordinates
    left_screen = left_proj[:2, valid_proj] / left_proj[2, valid_proj][None, :]
    right_screen = right_proj[:2, valid_proj] / right_proj[2, valid_proj][None, :]

    # Define clip region bounds
    clip = self._clip_region
    if clip is None:
      return np.empty((0, 2), dtype=np.float32)
    x_min, x_max = clip.x, clip.x + clip.width
    y_min, y_max = clip.y, clip.y + clip.height

    # Filter points within clip region
    left_in_clip = (
      (left_screen[0] >= x_min) & (left_screen[0] <= x_max) &
      (left_screen[1] >= y_min) & (left_screen[1] <= y_max)
    )
    right_in_clip = (
      (right_screen[0] >= x_min) & (right_screen[0] <= x_max) &
      (right_screen[1] >= y_min) & (right_screen[1] <= y_max)
    )
    both_in_clip = left_in_clip & right_in_clip

    if not np.any(both_in_clip):
      return np.empty((0, 2), dtype=np.float32)

    # Select valid and clipped points
    left_screen = left_screen[:, both_in_clip]
    right_screen = right_screen[:, both_in_clip]

    # Handle Y-coordinate inversion on hills
    if not allow_invert and left_screen.shape[1] > 1:
      y = left_screen[1, :]  # y-coordinates
      keep = y == np.minimum.accumulate(y)
      if not np.any(keep):
        return np.empty((0, 2), dtype=np.float32)
      left_screen = left_screen[:, keep]
      right_screen = right_screen[:, keep]

    return np.vstack((left_screen.T, right_screen[:, ::-1].T)).astype(np.float32)

  def _map_lines_to_polygons(self, lines: list[np.ndarray], widths: list[float], max_idx: int,
                             *, z_offsets: tuple[float, ...] | None = None, invert_last: bool = False) -> list[np.ndarray]:
    """Project clipped lane/edge pairs together while preserving per-line masks."""
    if project_ribbons is not None and max_idx >= 0 and self._car_space_transform.dtype == np.float32 and all(line.dtype == np.float32 for line in lines):
      return project_ribbons(lines, widths, max_idx, z_offsets, invert_last, self._car_space_transform, self._clip_region)
    points = [line[:max_idx + 1] for line in lines]
    counts = [len(line) for line in points]
    if not sum(counts):
      return [np.empty((0, 2), dtype=np.float32) for _ in lines]
    joined = np.concatenate(points)
    forward = joined[:, 0] >= 0
    if not forward.all():
      starts = np.cumsum([0, *counts])
      counts = [np.count_nonzero(forward[a:b]) for a, b in zip(starts[:-1], starts[1:], strict=True)]
      joined = joined[forward]
    total = len(joined)
    if total == 0:
      return [np.empty((0, 2), dtype=np.float32) for _ in lines]
    dtype = np.float32 if joined.dtype == np.float32 else np.result_type(joined.dtype, np.float32)
    expanded = np.empty((2, total, 3), dtype=dtype)
    expanded[:] = joined
    widths_at_points = np.repeat(np.asarray(widths, dtype=np.float32), counts)
    expanded[0, :, 1] -= widths_at_points
    expanded[1, :, 1] += widths_at_points
    if z_offsets is not None:
      expanded[:, :, 2] += np.repeat(np.asarray(z_offsets, dtype=np.float32), counts)
    # Keep matrix grouping stable when radar changes only the path endpoint.
    if invert_last and z_offsets is not None:
      lane_count = total - counts[-1]
      lanes = (self._car_space_transform @ expanded[:, :lane_count].reshape(2 * lane_count, 3).T).reshape(3, 2, lane_count)
      path = (self._car_space_transform @ expanded[:, lane_count:].reshape(2 * counts[-1], 3).T).reshape(3, 2, counts[-1])
      proj = np.concatenate((lanes, path), axis=2)
    else:
      proj = (self._car_space_transform @ expanded.reshape(2 * total, 3).T).reshape(3, 2, total)
    valid = (np.abs(proj[2, 0]) >= 1e-06) & (np.abs(proj[2, 1]) >= 1e-06)
    # Divide and clip all projected pairs together; retain each line's output order.
    left = np.zeros((2, total), dtype=proj.dtype)
    right = np.zeros((2, total), dtype=proj.dtype)
    np.divide(proj[:2, 0], proj[2, 0][None, :], out=left, where=valid[None, :])
    np.divide(proj[:2, 1], proj[2, 1][None, :], out=right, where=valid[None, :])
    clip = self._clip_region
    if clip is None:
      return [np.empty((0, 2), dtype=np.float32) for _ in lines]
    keep = valid & ((left[0] >= clip.x) & (left[0] <= clip.x + clip.width) &
            (left[1] >= clip.y) & (left[1] <= clip.y + clip.height) &
            (right[0] >= clip.x) & (right[0] <= clip.x + clip.width) &
            (right[1] >= clip.y) & (right[1] <= clip.y + clip.height))
    # Compact once for all ribbons, preserving the left and right chains.
    left, right = left[:, keep].T, right[:, keep].T
    ends = np.cumsum(counts)
    retained = np.searchsorted(np.flatnonzero(keep), ends)
    polygons = []
    start = 0
    for index, end in enumerate(retained):
      l, r = left[start:end], right[start:end]
      if invert_last and index == len(counts) - 1 and len(l) > 1:
        ascending = l[:, 1] == np.minimum.accumulate(l[:, 1])
        l, r = l[ascending], r[ascending]
      polygons.append(np.concatenate((l, r[::-1])).astype(np.float32, copy=False))
      start = end
    return polygons


