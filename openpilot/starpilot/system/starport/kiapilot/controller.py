"""KiaPilotController composing state, trip tracking, HUD, parked screens, and search overlay."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import time
from typing import Any

from openpilot.starpilot.system.starport.kiapilot import kiapilot_ui_enabled
from openpilot.starpilot.system.starport.kiapilot.hud import (
  HitRect,
  HudData,
  KiaPilotHud,
  MPS_TO_MPH,
)
from openpilot.starpilot.system.starport.kiapilot.parked_screens import ParkedScreens
from openpilot.starpilot.system.starport.kiapilot.search_overlay import SearchOverlay
from openpilot.starpilot.system.starport.kiapilot.state import (
  KiaPilotSnapshot,
  KiaPilotStore,
  TripTracker,
  is_alert_active,
  is_parked_safe,
)
from openpilot.starpilot.system.starport.kiapilot.traffic_route import (
  PlacesSearchWorker,
  TrafficInterval,
)


class KiaPilotController:
  """Top-level KiaPilot StarPort UI controller with Bastion safety invariants."""

  def __init__(
    self,
    native,
    fonts,
    *,
    width: int,
    height: int,
    store: KiaPilotStore | None = None,
    search_worker: PlacesSearchWorker | None = None,
    on_select_destination: Callable[[Any], Any] | None = None,
    on_quick_action: Callable[[str], Any] | None = None,
    enabled: bool | None = None,
  ):
    self.native = native
    self.fonts = fonts
    self.width = int(width)
    self.height = int(height)
    self.enabled = kiapilot_ui_enabled() if enabled is None else bool(enabled)
    self.store = store if store is not None else KiaPilotStore()
    self.tracker = TripTracker(self.store)
    self.search_worker = search_worker
    self._on_select_destination = on_select_destination
    self._on_quick_action = on_quick_action

    self.hud = KiaPilotHud(self.width, self.height)
    self.parked_screens = ParkedScreens(self.width, self.height)
    self.search_overlay = SearchOverlay(
      self.width,
      self.height,
      worker=self.search_worker,
      on_select_destination=self._on_select_destination,
    )

    self._last_snapshot: KiaPilotSnapshot | None = None
    self._alert_active: bool = False
    self._pressed: HitRect | None = None

  @property
  def last_snapshot(self) -> KiaPilotSnapshot | None:
    return self._last_snapshot

  def _alert_size_none(self):
    sizes = getattr(self.native, "alert_size", None)
    return getattr(sizes, "NONE", None) if sizes is not None else None

  def _read_car_state(self, now_ns: int):
    ui = self.native.ui_state
    return self.native.display_message(ui.sm, "carState", now_ns, after_frame=ui.started_frame)

  def _check_alert_and_enforce(self, real_alert) -> bool:
    active = is_alert_active(real_alert, self._alert_size_none())
    self._alert_active = active
    if active:
      self.cancel_touch()
      self.search_overlay.close()
    return active

  def will_replace_onroad(self, *, real_alert, now_ns: int) -> bool:
    """Return True if KiaPilot will render a parked screen replacing onroad for this frame."""
    if not self.enabled:
      return False
    if self._check_alert_and_enforce(real_alert):
      return False
    car = self._read_car_state(now_ns)
    return is_parked_safe(started=True, car=car)

  def _build_hud_data(
    self,
    state,
    car,
    *,
    nav_active: bool = False,
    active_favorite: str = "",
    turn_distance: str = "",
    turn_street: str = "",
    eta_text: str = "",
    slowdown_reason: str = "",
    traffic_delay_min: int | None = None,
    map_opacity: float = 0.45,
    route_points: Sequence[tuple[float, float]] = (),
    traffic_intervals: Sequence[TrafficInterval] = (),
  ) -> HudData:
    v_ego = float(getattr(car, "vEgo", 0.0) or 0.0) if car is not None else 0.0
    cruise = getattr(car, "cruiseState", None) if car is not None else None
    set_spd = getattr(cruise, "speed", None) if cruise is not None else None
    long_engaged = bool(getattr(cruise, "enabled", False)) if cruise is not None else False
    lat_engaged = bool(getattr(state, "engaged", long_engaged))

    sl = getattr(state, "speed_limit", None)
    sl_mps = getattr(sl, "limit_mps", None) if sl is not None else None
    sl_off = getattr(sl, "offset_mps", None) if sl is not None else None

    speed_mph = max(0, round(max(0.0, v_ego) * MPS_TO_MPH))
    limit_mph = round(float(sl_mps) * MPS_TO_MPH) if sl_mps is not None and float(sl_mps) > 0 else None
    override_mph = round(float(sl_off) * MPS_TO_MPH) if (limit_mph is not None and sl_off is not None) else None
    max_mph = round(float(set_spd) * MPS_TO_MPH) if set_spd is not None and float(set_spd) > 0 else None

    lead_gap_s = getattr(state, "lead_gap_s", None)
    if lead_gap_s is None:
      lead_dist = getattr(state, "lead_distance_m", None)
      if lead_dist is not None and v_ego > 0.5:
        lead_gap_s = float(lead_dist) / v_ego

    return HudData(
      speed_mph=speed_mph,
      speed_limit_mph=limit_mph,
      speed_limit_override_mph=override_mph,
      max_speed_mph=max_mph,
      road_name=str(getattr(state, "road_name", "") or ""),
      slowdown_reason=slowdown_reason or str(getattr(state, "slowdown_reason", "") or ""),
      traffic_delay_min=traffic_delay_min,
      lateral_engaged=lat_engaged,
      longitudinal_engaged=long_engaged,
      lead_gap_s=lead_gap_s,
      nav_active=nav_active,
      turn_distance=turn_distance,
      turn_street=turn_street,
      eta_text=eta_text,
      active_favorite=active_favorite,
      map_opacity=map_opacity,
      route_points=tuple(route_points),
      traffic_intervals=tuple(traffic_intervals),
    )

  def render_onroad(
    self,
    state,
    *,
    real_alert,
    now_ns: int,
    now_epoch_s: float | None = None,
    nav_active: bool = False,
    active_favorite: str = "",
    turn_distance: str = "",
    turn_street: str = "",
    eta_text: str = "",
    slowdown_reason: str = "",
    traffic_delay_min: int | None = None,
    map_opacity: float = 0.45,
    route_points: Sequence[tuple[float, float]] = (),
    traffic_intervals: Sequence[TrafficInterval] = (),
    local_hour: int | None = None,
    weather_text: str = "",
  ) -> bool:
    """Render KiaPilot onroad HUD or parked screen.

    Returns True when a parked screen replaced onroad; False for normal onroad
    (including when suppressed by an active driver alert or KIAPILOT_UI=0).
    """
    if not self.enabled:
      return False

    epoch_s = time.time() if now_epoch_s is None else float(now_epoch_s)
    car = self._read_car_state(now_ns)
    cruise = getattr(car, "cruiseState", None) if car is not None else None
    engaged = bool(getattr(state, "engaged", getattr(cruise, "enabled", False)))
    alert_active = self._check_alert_and_enforce(real_alert)

    snapshot = self.tracker.update(
      started=True,
      car=car,
      engaged=engaged,
      mode_label=getattr(state, "mode_label", None),
      alert_active=alert_active,
      destination_label=active_favorite,
      now_mono_ns=now_ns,
      now_epoch_s=epoch_s,
    )
    self._last_snapshot = snapshot

    # Bastion Alert Non-Occlusion Invariant: NEVER draw any overlay over an active alert.
    if alert_active:
      return False

    rl = self.native.rl
    font_role = self.native.font_role

    if snapshot.parked and snapshot.screen in ("recap", "home"):
      self.parked_screens.render(
        rl,
        self.fonts,
        font_role,
        snapshot,
        local_hour=local_hour,
        weather_text=weather_text,
      )
      if snapshot.screen == "home" and self.search_overlay.is_open:
        self.search_overlay.render(rl, self.fonts, font_role, snapshot)
      return True

    hud_data = self._build_hud_data(
      state,
      car,
      nav_active=nav_active,
      active_favorite=active_favorite,
      turn_distance=turn_distance,
      turn_street=turn_street,
      eta_text=eta_text,
      slowdown_reason=slowdown_reason,
      traffic_delay_min=traffic_delay_min,
      map_opacity=map_opacity,
      route_points=route_points,
      traffic_intervals=traffic_intervals,
    )
    self.hud.render(rl, self.fonts, font_role, hud_data)
    if self.search_overlay.is_open:
      self.search_overlay.render(rl, self.fonts, font_role, snapshot)
    return False

  def render_standby(
    self,
    now_ns: int,
    now_epoch_s: float | None = None,
    *,
    local_hour: int | None = None,
    weather_text: str = "",
  ) -> None:
    """Render KiaPilot Parked Recap or EV6 Home while offroad/standby."""
    if not self.enabled:
      return
    self._alert_active = False
    epoch_s = time.time() if now_epoch_s is None else float(now_epoch_s)
    snapshot = self.tracker.update(
      started=False,
      car=None,
      engaged=False,
      mode_label=None,
      alert_active=False,
      now_mono_ns=now_ns,
      now_epoch_s=epoch_s,
    )
    self._last_snapshot = snapshot
    rl = self.native.rl
    font_role = self.native.font_role
    self.parked_screens.render(
      rl,
      self.fonts,
      font_role,
      snapshot,
      local_hour=local_hour,
      weather_text=weather_text,
    )
    if snapshot.screen == "home" and self.search_overlay.is_open:
      self.search_overlay.render(rl, self.fonts, font_role, snapshot)

  def _active_hit_test(self, x: float, y: float) -> HitRect | None:
    snap = self._last_snapshot
    if snap is not None and snap.parked and snap.screen in ("recap", "home"):
      return self.parked_screens.hit_test(x, y)
    return self.hud.hit_test(x, y)

  def handle_touch(self, kind: str, x: float, y: float) -> bool:
    """Route touch events to SearchOverlay, ParkedScreens, or HUD hit targets."""
    if not self.enabled or self._alert_active:
      return False
    if self.search_overlay.is_open:
      return self.search_overlay.handle_touch(kind, x, y)

    if kind == "cancel":
      claimed = self._pressed is not None
      self._pressed = None
      return claimed
    if kind == "down":
      hit = self._active_hit_test(x, y)
      self._pressed = hit
      return hit is not None
    if kind == "move":
      if self._pressed is not None and not self._pressed.contains(x, y):
        self._pressed = None
      return self._pressed is not None
    if kind == "up":
      target = self._active_hit_test(x, y)
      pressed = self._pressed
      self._pressed = None
      if target is None:
        return False
      if pressed is not None and pressed.action != target.action:
        return False
      if target.action == "nav_search":
        self.search_overlay.open()
        return True
      if target.action == "dismiss_recap":
        self.tracker.dismiss_recap()
        if self._last_snapshot is not None:
          self._last_snapshot = self.tracker.update(
            started=self._last_snapshot.started,
            car=None if not self._last_snapshot.started else self._read_car_state(time.monotonic_ns()),
            engaged=self._last_snapshot.engaged,
            mode_label=self._last_snapshot.mode_label,
            alert_active=self._last_snapshot.alert_active,
            now_mono_ns=time.monotonic_ns(),
            now_epoch_s=time.time(),
          )
        return True
      if self._on_quick_action is not None:
        self._on_quick_action(target.action)
      return True
    return False

  def cancel_touch(self) -> None:
    self._pressed = None
    self.search_overlay.cancel_touch()

  def close(self) -> None:
    self.cancel_touch()
    self.search_overlay.close()
    self.parked_screens.unload(self.native.rl)
    if self.search_worker is not None:
      self.search_worker.close()
