"""Modern screen gesture override layered over ordinary cruise availability."""
from dataclasses import replace
from opendbc.car import structs
from openpilot.starpilot.aol.intent import AolCardIntent, AOL_TOGGLE, ButtonType


class TeslaScreenCardIntent(AolCardIntent):
  def __init__(self, cp, settings):
    super().__init__(settings, explicit_latch=True)
    self.screen_enabled = bool(cp.safetyConfigs[0].safetyParam & 512)
    self.screen_override = None
    self.brake_disengage = bool(cp.safetyConfigs[0].safetyParam & 1024)
    self.previous_enabled = False
    self.previous_available = False
    self.brake_blocked = False
    self.screen_held = False
    self.cruise_state_source_ns = 0
    self.braked_off_sample = (0, 0)

  def observe_vehicle_state(self, car_state):
    self.cruise_state_source_ns = car_state.cruise_state_source_ns

  def update(self, CS, **kwargs):
    was_armed = self.allowed_latch
    filtered = structs.CarState(**CS.to_dict())
    filtered.buttonEvents = [structs.CarState.ButtonEvent(**event.to_dict()) for event in CS.buttonEvents
                             if event.type != ButtonType.lkas]
    super().update(filtered.as_reader(), **kwargs)
    engaged = bool(CS.cruiseState.enabled)
    now_ns = kwargs.get('now_ns', 0)
    braked_source_ns, braked_seen_ns = self.braked_off_sample
    retained_main = False
    if (not CS.cruiseState.available and not self.brake_disengage and was_armed and self.previous_available and
        CS.gearShifter == structs.CarState.GearShifter.drive):
      if CS.brakePressed:
        self.braked_off_sample = (self.cruise_state_source_ns, now_ns)
        retained_main = True
      else:
        # Brake release can arrive before the next 10 Hz DI cruise frame.
        retained_main = (0 < braked_source_ns == self.cruise_state_source_ns and
                         0 < braked_seen_ns <= now_ns <= braked_seen_ns + 100_000_000)
    if not retained_main:
      self.braked_off_sample = (0, 0)
    available = bool(CS.cruiseState.available or retained_main)
    # Stock cruise availability does not revoke an explicit screen selection.
    if (engaged and not self.previous_enabled) or (self.previous_available and not available and not CS.brakePressed and
                                                  (not self.screen_enabled or self.screen_override is not True)):
      self.screen_override = None if engaged and not self.previous_enabled else False
      self.brake_blocked = False
      self.pause_lateral = False
    cancel = any(event.type == ButtonType.cancel and event.pressed for event in CS.buttonEvents)
    fault = bool(not CS.canValid or CS.canTimeout or kwargs.get('fault_active') or CS.accFaulted or CS.steerFaultPermanent or
                 CS.steeringDisengage or CS.doorOpen or CS.gearShifter not in
                 (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.reverse, structs.CarState.GearShifter.neutral))
    rejection = kwargs.get('native_rejection_ns', 0)
    if rejection and self._last_latch_edge_ns < rejection <= kwargs.get('now_ns', 0):
      self.screen_override = False
    if self.brake_disengage and CS.brakePressed:
      self.brake_blocked = True
      self.screen_override = False
    if fault or cancel or not self.settings.enabled:
      self.screen_override = False
    for event in CS.buttonEvents:
      if event.type != ButtonType.lkas or not self.screen_enabled:
        continue
      fresh_press = bool(event.pressed and not self.screen_held)
      self.screen_held = bool(event.pressed)
      if (fresh_press and self.screen_toggle_mapped and int(ButtonType.lkas) not in kwargs.get('consumed_buttons', ()) and
          CS.gearShifter == structs.CarState.GearShifter.drive and not CS.steerFaultTemporary and
          not fault and not cancel and self.settings.enabled and
          not (self.brake_disengage and CS.brakePressed)):
        self._toggle_aol(available, kwargs.get('standard_enabled', False), kwargs.get('now_ns', 0))
    self.allowed_latch = bool((available if self.screen_override is None else self.screen_override) and
                              not self.brake_blocked and not fault and not cancel and self.settings.enabled)
    if not self.allowed_latch:
      self.braked_off_sample = (0, 0)
    self.previous_enabled, self.previous_available = engaged, available

  def _toggle_aol(self, available: bool, standard_enabled: bool, now_ns: int) -> None:
    current = available if self.screen_override is None else self.screen_override
    current = not self.pause_lateral and bool(current or standard_enabled)
    self.screen_override = not current
    self.brake_blocked = False
    self.pause_lateral = current
    self._last_latch_edge_ns = now_ns

  def toggle_aol_from_controller(self, CS, *, standard_enabled: bool, now_ns: int,
                                 fault_active: bool, native_rejection_ns: int) -> bool:
    if (not self._controller_aol_ready(CS, fault_active=fault_active, native_rejection_ns=native_rejection_ns) or
        CS.gearShifter != structs.CarState.GearShifter.drive or self.brake_disengage and CS.brakePressed):
      return False
    self._toggle_aol(CS.cruiseState.available, standard_enabled, now_ns)
    self.allowed_latch = self.screen_override is True
    if not self.allowed_latch:
      self._withdraw_full_engagement()
    return True

  def _arm_from_full_engagement(self, CS, *, source_ns):
    if not (self.brake_blocked or self.brake_disengage and CS.brakePressed or
            CS.steeringDisengage or CS.doorOpen or CS.gearShifter != structs.CarState.GearShifter.drive):
      self.screen_override = True
      super()._arm_from_full_engagement(CS, source_ns=source_ns)

  @property
  def settings(self):
    return self._settings

  @settings.setter
  def settings(self, value):
    self.screen_toggle_mapped = value.lkas_action == AOL_TOGGLE or value.default_lkas_toggle
    self._settings = replace(value, lkas_action=0)
