"""Short, source-bound labels for accepted conditional mode receipts."""

from openpilot.starpilot.ui.raylib import rl

from openpilot.starpilot.conditional_mode.policy import ModeChoice, Reason
from openpilot.starpilot.ui.onroad_state import AlertSize
from openpilot.starpilot.ui.onroad_state import OnroadState


_CEM_HOLD_REASONS = {3: "cem_curve", 4: "cem_lead", 5: "cem_signal", 6: "cem_speed",
                     7: "cem_speed_limit", 8: "cem_stop"}
_CCM_HOLD_REASONS = {4: "ccm_lead", 6: "ccm_speed"}


_REASONS = {reason.value: (reason.name[4:] if reason.name.startswith(('CEM_', 'CCM_')) else reason.name).replace('_', ' ')
            for reason in Reason}
CURVE_SLOWING_DELTA_MPS = 1.0
BOOST_COLOR = rl.Color(215, 255, 96, 255)
_HIDDEN_REASONS = frozenset((Reason.SCENE_UNAVAILABLE.value, Reason.UNAVAILABLE.value))


def stop_observed(state: OnroadState) -> bool:
  """Fresh planner perception only; never evidence that braking is active."""
  perception = state.conditional_perception
  return bool(state.alert.size != AlertSize.FULL and perception is not None and perception.perceived_stop)


def reason(state: OnroadState) -> str | None:
  """Resolve the accepted planner reason, including its authoritative held status."""
  preview = state.visual_preview
  if preview is not None and preview.cem_reason in ('CURVE', 'LEAD', 'STOP LIGHT', 'SPEED'):
    return {'CURVE': 'cem_curve', 'LEAD': 'cem_lead', 'STOP LIGHT': 'cem_stop', 'SPEED': 'cem_speed'}[preview.cem_reason]
  value = (state.conditional_effective if state.longitudinal_active else None) or getattr(state, 'conditional_perception', None)
  if value is None or value.choice not in (ModeChoice.CEM, ModeChoice.CCM) or value.reason in _HIDDEN_REASONS:
    return None
  if value.reason == 'cem_hold' and value.choice is ModeChoice.CEM:
    return _CEM_HOLD_REASONS.get(getattr(value, 'status_code', 0))
  if value.reason == 'ccm_hold' and value.choice is ModeChoice.CCM:
    return _CCM_HOLD_REASONS.get(getattr(value, 'status_code', 0))
  return value.reason


def curve_slowing(state: OnroadState) -> bool:
  """CEM Curves holding the car under the driver's cruise speed."""
  if reason(state) != 'cem_curve':
    return False
  preview = state.visual_preview
  if preview is not None and preview.cem_reason == 'CURVE':
    return state.alert.size != AlertSize.FULL
  return bool(state.alert.size == AlertSize.NONE and not state.longitudinal_overridden and state.longitudinal_active and
              state.speed_mps is not None and state.cruise_kph is not None and
              state.speed_mps < state.cruise_kph / 3.6 - CURVE_SLOWING_DELTA_MPS)


def stop_active(state: OnroadState) -> bool:
  """One accepted stop state for the light icon and the conditional orange border."""
  if state.alert.size == AlertSize.FULL or state.longitudinal_overridden:
    return False
  value = state.conditional_effective
  preview = state.visual_preview
  return bool(reason(state) == 'cem_stop' and
              (preview is not None and preview.cem_reason == 'STOP LIGHT' or
               state.longitudinal_active and value is not None and value.choice is ModeChoice.CEM and value.effective_experimental))


def boost_display_allowed(state: OnroadState) -> bool:
  return (state.longitudinal_active and not state.longitudinal_overridden and
          not state.driver_override_active and not state.traffic_mode and state.e2e_slowdown is None and
          state.alert.size == AlertSize.NONE and not state.alert.critical and not stop_active(state))


def boost_displayed(state: OnroadState) -> bool:
  return state.extra_boost_active and boost_display_allowed(state)


class BoostDisplay:
  """Stabilize the Boost indicator without retaining stale or suppressed Boost."""

  def __init__(self) -> None:
    self.active = False
    self.edge_ns: int | None = None
    self.last_ns: int | None = None

  def update(self, now_ns: int, boost: float) -> bool:
    if (self.last_ns is not None and not 0 <= now_ns - self.last_ns <= 250_000_000) or not 0. < boost < float('inf'):
      self.active = False
      self.edge_ns = None
    self.last_ns = now_ns
    eligible = 0. < boost < float('inf') and (boost < .06 if self.active else boost >= .12)
    if not eligible:
      self.edge_ns = None
    elif self.edge_ns is None:
      self.edge_ns = now_ns
    elif now_ns - self.edge_ns >= (500_000_000 if self.active else 1_250_000_000):
      self.active = not self.active
      self.edge_ns = None
    return self.active


def draw_boost_arrow(rect: rl.Rectangle) -> None:
  cx, cy = rect.x + rect.width / 2, rect.y + rect.height / 2
  step = min(rect.width, rect.height) / 2
  tip = rl.Vector2(cx, cy - step)
  rl.draw_line_ex(tip, rl.Vector2(cx, cy + step), 4., BOOST_COLOR)
  rl.draw_line_ex(tip, rl.Vector2(cx - .85 * step, cy - .15 * step), 4., BOOST_COLOR)
  rl.draw_line_ex(tip, rl.Vector2(cx + .85 * step, cy - .15 * step), 4., BOOST_COLOR)
  # Join the square stroke caps at the outer point.
  rl.draw_triangle(rl.Vector2(cx - 3.53, tip.y + .7), rl.Vector2(cx + 3.53, tip.y + .7),
                   rl.Vector2(cx, tip.y - 2.83), BOOST_COLOR)


def status(state: OnroadState) -> tuple[str, str, rl.Color] | None:
  if (state.e2e_slowdown is not None and state.longitudinal_active and not state.longitudinal_overridden
      and state.alert.size != AlertSize.FULL):
    return 'E2E', state.e2e_slowdown, rl.Color(255, 155, 63, 255)
  preview = state.visual_preview
  if preview is not None and preview.cem_reason in ('CURVE', 'LEAD', 'STOP LIGHT', 'SPEED'):
    if state.alert.size == AlertSize.FULL:
      return None
    if preview.layout_sample:
      # The layout editor's sample keeps the car's own reason (the gauge draws from it), not replay wording.
      detail = _REASONS.get(reason(state))
      return ('CEM', detail, rl.Color(112, 192, 216, 255)) if detail else None
    return 'CEM', f'PREVIEW {preview.cem_reason}', rl.Color(112, 192, 216, 255)
  value = (state.conditional_effective if state.longitudinal_active else None) or getattr(state, 'conditional_perception', None)
  if value is None or value.choice not in (ModeChoice.CEM, ModeChoice.CCM):
    return None
  if value.reason in _HIDDEN_REASONS or value.reason in ('no_trigger', 'manual_chill', 'manual_experimental', 'ccm_veto'):
    return None
  # The text is selected from known policy reasons, never rendered from wire text.
  detail = _REASONS.get(reason(state))
  if detail is None:
    return None
  family = 'CEM' if value.choice is ModeChoice.CEM else 'CCM'
  color = rl.Color(112, 192, 216, 255) if value.effective_experimental else rl.Color(255, 155, 63, 255)
  return family, detail, color
