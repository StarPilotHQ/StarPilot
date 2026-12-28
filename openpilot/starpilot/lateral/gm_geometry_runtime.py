"""Canonical exact-GM geometry projection and explicit learner intent."""
from dataclasses import dataclass
import math
import time

from opendbc.car.ford.values import CAR as FORD_CAR
FORD_CD6_CARS = frozenset((str(FORD_CAR.FORD_EXPLORER_MK6), 'LINCOLN_AVIATOR_MK2'))
from openpilot.starpilot.lateral.torque_settings import DOCUMENT_KEY, MAX_DOCUMENT_BYTES, GeometryProfile, parse_document
from openpilot.starpilot.saved_source import read_saved

# Per-platform Ford sub-highway straight residual delay boost table (seconds):
# lagd calibrates above 50 mph on curves, whereas slower CD6 PSCMs show extra lag on 22-45 mph
# straights while loaded curves stay near lagd's baseline:
# - CD6 (Aviator/Explorer): +0.08 s measured via 100 Hz PlantSysId (Route 27/29)
# - F-150 Lightning (RL38 CAN-FD BOF): Issues #30/#31/#32 showed lagd ALREADY over-predicts
#   sub-highway straight lag (subhwyDelayGapS = -0.055 s, residualLag = -66..-137 ms); adding +0.04 s
#   caused straight micro-adjustments below 45 mph (Issue #32) so keep Lightning boost at 0.0 s.
CD6_SUBHWY_DELAY_BOOST_S = 0.08
FORD_SUBHWY_DELAY_BOOST_S: dict[str, float] = dict.fromkeys(FORD_CD6_CARS, CD6_SUBHWY_DELAY_BOOST_S)
CD6_SUBHWY_MAX_DELAY_S = 0.65
CD6_SUBHWY_CURV_FADE_START = 0.0005
CD6_SUBHWY_CURV_FADE_END = 0.0015


def ford_subhighway_delay_boost(car_fingerprint: str, v_ego: float | None,
                                abs_curvature: float | None = None) -> float:
  base_boost = FORD_SUBHWY_DELAY_BOOST_S.get(car_fingerprint, 0.0)
  if base_boost <= 0.0 or v_ego is None or not math.isfinite(v_ego):
    return 0.0
  if abs_curvature is None:
    curv_fade = 1.0
  elif not math.isfinite(abs_curvature):
    return 0.0
  else:
    curv_fade = max(0.0, min(1.0, (CD6_SUBHWY_CURV_FADE_END - abs(float(abs_curvature))) /
                             (CD6_SUBHWY_CURV_FADE_END - CD6_SUBHWY_CURV_FADE_START)))
  if curv_fade <= 0.0:
    return 0.0
  ramp_up = max(0.0, min(1.0, (float(v_ego) - 6.0) / 4.0))
  ramp_down = max(0.0, min(1.0, (24.0 - float(v_ego)) / 4.0))
  return base_boost * min(ramp_up, ramp_down) * curv_fade


# Backwards-compatible alias for existing callers and tests.
cd6_subhighway_delay_boost = ford_subhighway_delay_boost


@dataclass(frozen=True)
class GeometrySelection:
  profile: GeometryProfile | None = None
  force_off: bool = False

  @property
  def force_auto(self):
    return self.profile is not None and self.profile.learning == 'force_auto' and not self.force_off


def geometry_basis(CP):
  return float(CP.steerRatio), float(CP.steerActuatorDelay) + .2


def read_geometry(params, CP):
  from openpilot.starpilot.lateral.torque_runtime import gm_manual_supported_cp
  if not gm_manual_supported_cp(CP):
    return GeometrySelection()
  try:
    raw, readable = read_saved(params, DOCUMENT_KEY, MAX_DOCUMENT_BYTES)
    if not readable or raw is None:
      return GeometrySelection()
    profile = parse_document(raw).get(str(CP.carFingerprint))
    tune = CP.lateralTuning.torque
    if (profile is None or profile.geometry is None or
        profile.basis != (tune.latAccelFactor, tune.latAccelOffset, tune.friction) or
        profile.geometry.basis != geometry_basis(CP)):
      return GeometrySelection()
    from openpilot.starpilot.lateral.learning_preferences import read_preference
    preference = read_preference(params, CP)
    if not preference.valid:
      return GeometrySelection()
    return GeometrySelection(profile.geometry, not preference.enabled or profile.geometry.learning == 'force_off')
  except (OSError, ValueError, TypeError, UnicodeError, OverflowError):
    return GeometrySelection()


class GeometryPublicationOwner:
  """Project a copy only; estimator messages/state/cache remain upstream-owned."""
  def __init__(self, params, CP):
    self.params, self.CP = params, CP
    self.last_read_ns = None
    self.selected = GeometrySelection()
    self.delay_read_ns = None
    self.delay_selected = None

  def selection(self):
    now = time.monotonic_ns()
    if self.last_read_ns is None or not 0 <= now - self.last_read_ns < 1_000_000_000:
      self.selected = read_geometry(self.params, self.CP)
      self.last_read_ns = now
    return self.selected

  def parameters(self, original):
    selection = self.selection()
    profile = selection.profile
    if profile is None:
      return original
    ratio = profile.ratio.custom_value if profile.ratio.mode == 'custom' and not selection.force_auto else None
    if selection.force_off and ratio is None:
      ratio = profile.basis[0]
    if ratio is None and not selection.force_off:
      return original
    message = original.as_reader().as_builder()
    if ratio is not None:
      message.vehicleParameters.steerRatio = ratio
    if selection.force_off:
      message.vehicleParameters.stiffnessFactor = 1.
    return message

  def delay(self, original, *, v_ego: float | None = None, abs_curvature: float | None = None):
    from openpilot.starpilot.lateral.delay_preferences import read_delay
    now = time.monotonic_ns()
    if self.delay_read_ns is None or not 0 <= now - self.delay_read_ns < 1_000_000_000:
      self.delay_selected = read_delay(self.params, self.CP)
      self.delay_read_ns = now
    delay = self.delay_selected
    if delay is not None and delay.value is not None:
      message = original.as_reader().as_builder()
      message.lateralDelay.lateralDelay = delay.value
      return message
    boost = cd6_subhighway_delay_boost(str(getattr(self.CP, 'carFingerprint', '')), v_ego, abs_curvature)
    if boost > 1e-6:
      base_delay = float(original.lateralDelay.lateralDelay)
      if math.isfinite(base_delay):
        projected = min(CD6_SUBHWY_MAX_DELAY_S, base_delay + boost)
        if projected > base_delay + 1e-6:
          message = original.as_reader().as_builder()
          message.lateralDelay.lateralDelay = projected
          return message
    return original
