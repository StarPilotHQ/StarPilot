"""BluePilot #171: anti-weave command-path smoothing for Ford angle-mode lateral control.

Pure math, zero I/O, zero output-side lag — ported from BluePilot PR #171 and generalized
for both 20 Hz standard Fords and 100 Hz CD6 (Lincoln Aviator / Ford Explorer) cadences.

Command-path elements:
  entering()        hysteresis on the curve-entering decision (VLT direction gate)
  prediction()      low-pass on the model predicted curvature (pre-blend)
  blend()           slew on the exit-blend ratio (bounded 0.75/s ramps, no 4x steps)
  kappa_schedule()  asymmetric filter on |kappa_cmd| feeding the gain interp — PRIMARY
                    anti-weave fix: fast rise (0.10 s) preserves curve entry at every
                    strength; slow strength-scaled release kills the 0.23 Hz limit cycle
  wire()            1-LSB hold on outgoing path_angle (kills 0.0005 rad PSCM LSB dither;
                    held frames are zero-ROC so Panda path_angle checks stay 100% happy)

Semantics:
  menu 1.0 (or enabled=False) => internal strength 0.0 => bit-identical passthrough.
  menu 1.6 => balanced AviatorPilot default anti-weave damping.
  menu 1.8 => BluePilot #171 measured -43% straight-road weave / -33% wheel dither.
  menu 2.5 => strongest damping (internal strength 1.5).
"""
from __future__ import annotations

_STEER_DT = 0.05          # 20 Hz standard Ford lateral cadence
GAIN_RC_UP = 0.10         # s — gain-schedule filter, rising |kappa| (preserves curve entry)
GAIN_RC_DOWN = 0.60       # s — falling side (kills 0.20–0.27 Hz straight-road gain modulation)
PRED_RC = 0.12            # s — model predicted-curvature low-pass (inside VLT slack)
ENTER_HYST = 0.0003       # 1/m — hysteresis on curve-entering decision (above model noise)
BLEND_SLEW_RATE = 0.75    # 1/s — blend-ratio ramp rate (0.0375/call @ 20 Hz, 0.0075/call @ 100 Hz)
BLEND_SLEW = 0.0375       # backward-compatible 20 Hz constant (= BLEND_SLEW_RATE * 0.05)
WIRE_HOLD = 0.0005        # rad — 1 LSB of LatCtlPath_An_Actl at internal strength 1.0 (menu 2.0)

MENU_MIN = 1.0            # menu 1.0 = stock passthrough (bit-identical to disabled)
MENU_DEFAULT = 1.6        # balanced live default anti-weave damping
MENU_MAX = 2.5            # strongest damping (internal strength = menu - 1.0 = 1.5)


def _one_pole(state: float, target: float, rc: float, dt: float) -> float:
  """Discrete one-pole low-pass step toward target with time constant rc (rc <= 0 -> passthrough)."""
  if rc <= 0.0:
    return float(target)
  a = dt / (rc + dt)
  return state + a * (target - state)


class AngleSmoother:
  """State container + per-element anti-weave filters.

  Every method returns its input bit-identically (and keeps internal state freshly seeded
  for a glitch-free future enable) whenever smoothing is inactive.
  """

  def __init__(self, dt: float = _STEER_DT):
    self.dt = max(1e-4, float(dt))
    self.enabled = True
    self.strength = 0.0       # effective scale (menu - 1.0); 0.0 = stock passthrough
    self.reset()

  def configure(self, enabled: bool, menu_value: float) -> None:
    """Configure from settings: menu_value is clamped to [MENU_MIN, MENU_MAX]."""
    self.enabled = bool(enabled)
    menu = min(MENU_MAX, max(MENU_MIN, float(menu_value)))
    self.strength = menu - 1.0

  @property
  def active(self) -> bool:
    return self.enabled and self.strength > 1e-6

  def reset(self) -> None:
    """Reset filters on lateral discontinuity (disengage / human turn / stall blip)."""
    self._sched = 0.0
    self._sched_init = False
    self._pred = 0.0
    self._pred_init = False
    self._b_blend: float | None = None
    self._entering = False
    self._wire = 0.0

  def entering(self, d_enter: float, raw_entering: bool) -> bool:
    """Hysteresis on the curve-entering boolean near zero curvature."""
    if not self.active:
      self._entering = raw_entering
      return raw_entering
    if d_enter > ENTER_HYST:
      self._entering = True
    elif d_enter < -ENTER_HYST:
      self._entering = False
    return self._entering

  def prediction(self, predicted_curvature: float) -> float:
    """Low-pass model predicted curvature to strip frame-to-frame jitter."""
    if not self.active:
      self._pred_init = False
      return predicted_curvature
    if not self._pred_init:
      self._pred = predicted_curvature
      self._pred_init = True
    else:
      self._pred = _one_pole(self._pred, predicted_curvature, PRED_RC * self.strength, self.dt)
    return float(self._pred)

  def blend(self, b_target: float) -> float:
    """Slew exit-blend ratio at BLEND_SLEW_RATE (0.75/s) instead of stepping 4x."""
    if not self.active:
      self._b_blend = None
      return b_target
    if self._b_blend is None:
      self._b_blend = float(b_target)
    else:
      step_limit = BLEND_SLEW_RATE * self.dt
      step = b_target - self._b_blend
      step = max(-step_limit, min(step_limit, step))
      self._b_blend = float(self._b_blend + step)
    return self._b_blend

  def kappa_schedule(self, k_abs: float) -> float:
    """Asymmetric filter on |kappa_cmd| feeding the curvature-gain table.

    Fast rise (GAIN_RC_UP = 0.10 s) preserves curve-entry responsiveness at every strength;
    slow strength-scaled release eliminates the 0.23 Hz straight-road gain modulation weave.
    """
    if not self.active:
      self._sched_init = False
      return k_abs
    if not self._sched_init:
      self._sched = k_abs
      self._sched_init = True
      return k_abs
    rc_down = max(GAIN_RC_UP, GAIN_RC_DOWN * self.strength)
    rc = GAIN_RC_UP if k_abs > self._sched else rc_down
    self._sched = _one_pole(self._sched, k_abs, rc, self.dt)
    return float(self._sched)

  def wire(self, path_angle: float) -> float:
    """1-LSB wire hold on outgoing path_angle to kill PSCM quantization dither."""
    if not self.active:
      self._wire = path_angle
      return path_angle
    if abs(path_angle - self._wire) < WIRE_HOLD * self.strength:
      return self._wire
    self._wire = path_angle
    return path_angle
