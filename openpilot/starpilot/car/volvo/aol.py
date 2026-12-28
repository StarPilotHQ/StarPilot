"""Volvo AOL.

V60 (EUCD): lateral follows the car's LKA on/off when the LKAS button is mapped, else the ACC main.
V40 (C1): lateral follows the dash LKA switch, once stock ACC is switched on (standby or active)."""

from opendbc.car import structs
from opendbc.car.volvo.values import CAR, VolvoSafetyFlags
from openpilot.starpilot.aol.intent import AolCardIntent, AOL_TOGGLE, ButtonType
from openpilot.starpilot.aol.policy import AolVehiclePolicy

VOLVO_EUCD = VolvoSafetyFlags.EUCD.value
VOLVO_C1 = VolvoSafetyFlags.C1.value
# the V40 keeps AOL with OP long (C1_LONG) and the step 2b braking (C1_BRAKE_TEST) profiles
VOLVO_C1_LONG = VOLVO_C1 | VolvoSafetyFlags.C1_LONG.value
VOLVO_C1_OP_BRAKING = VOLVO_C1_LONG | VolvoSafetyFlags.C1_BRAKE_TEST.value
# and the pull-away test (C1_PULLAWAY, 178; route 72: without it the toggle dropped AOL for the drive). Mirrors
# aol_policy.h volvo_aol_param, which pandad uses for the same profiles.
VOLVO_C1_PULLAWAY = VOLVO_C1_OP_BRAKING | VolvoSafetyFlags.C1_PULLAWAY.value
# and the takeover (C1_TAKEOVER, 114, c1v40noaeb: the camera in standby for OP's own low-speed stop), never with the pull-away
VOLVO_C1_TAKEOVER = VOLVO_C1_OP_BRAKING | VolvoSafetyFlags.C1_TAKEOVER.value
_PROFILES = {CAR.VOLVO_V60: (VOLVO_EUCD,),
             CAR.VOLVO_V40: (VOLVO_C1, VOLVO_C1_LONG, VOLVO_C1_OP_BRAKING, VOLVO_C1_TAKEOVER, VOLVO_C1_PULLAWAY)}
_DRIVE = (structs.CarState.GearShifter.drive,)


def qualified(cp, *, marked_only=False):
  try:
    if (
      cp.brand != 'volvo'
      or cp.carFingerprint not in _PROFILES
      or cp.flags != 0
      or cp.passive
      or cp.notCar
      or cp.dashcamOnly
      or not cp.pcmCruise
      or cp.steerControlType != structs.CarParams.SteerControlType.angle
      or len(cp.safetyConfigs) != 1
      or cp.alternativeExperience not in ((32,) if marked_only else (0, 32))
    ):
      return False
    config = cp.safetyConfigs[0]
    return config.safetyModel == structs.CarParams.SafetyModel.volvo and config.safetyParam in _PROFILES[cp.carFingerprint]
  except (AttributeError, TypeError, ValueError, IndexError):
    return False


def policy_for(cp):
  admitted = qualified(cp)
  return AolVehiclePolicy(
    intent_supported=admitted,
    settings_supported=admitted,
    runtime_supported=admitted,
    normal_runtime_supported=admitted,
    ordinary_axis_ack_required=qualified(cp, marked_only=True),
    explicit_latch=admitted,
    alternative_experience_addition=32 if admitted else 0,
  )


def native_profile_supported(model, param):
  return model == int(structs.CarParams.SafetyModel.volvo) and param in (VOLVO_EUCD, VOLVO_C1, VOLVO_C1_LONG, VOLVO_C1_OP_BRAKING,
                                                                        VOLVO_C1_TAKEOVER, VOLVO_C1_PULLAWAY)


def native_accepts_cp(cp, model, param):
  return qualified(cp, marked_only=True) and native_profile_supported(model, param) and param == cp.safetyConfigs[0].safetyParam


def ordinary_axis_request_allowed(cp, state):
  return qualified(cp, marked_only=True) and state.canValid and not state.canTimeout and not state.steerFaultPermanent


def temporary_restriction(cp, state):
  return bool(
    state is not None
    and qualified(cp, marked_only=True)
    and state.canValid
    and not state.canTimeout
    and not state.steerFaultPermanent
    and (state.gearShifter not in _DRIVE or state.steerFaultTemporary or state.vehicleSensorsInvalid or state.invalidLkasSetting)
  )


def native_latch_rejected(cp, native):
  return qualified(cp, marked_only=True) and native.requestedLateral and not native.lateralAllowed


def retain_on_native_denial(cp, native, state):
  return temporary_restriction(cp, state)


def native_observation(native, *, latched, panda_ready, restricted, now_ns, pending_since_ns):
  lost = not panda_ready or native is None
  if not latched or lost or restricted:
    return 0, lost, False
  if native.requestedLateral and native.lateralAllowed:
    return 0, False, False
  pending_since_ns = pending_since_ns or now_ns
  return pending_since_ns, False, now_ns - pending_since_ns >= 200_000_000


class VolvoEucdCardIntent(AolCardIntent):
  observe_stock_engagement = True

  def __init__(self, settings):
    self.lka_on = False
    self.cruise_enabled = False
    super().__init__(settings, explicit_latch=True)

  def observe_vehicle_state(self, car_state):
    self.lka_on = bool(getattr(car_state, 'eucd_lka_on', False))

  def update(self, CS, **kwargs):
    saved = self.settings
    lka_mode = saved.lkas_action == AOL_TOGGLE
    healthy = bool(
      CS.canValid
      and not CS.canTimeout
      and not CS.steerFaultPermanent
      and not CS.accFaulted
      and kwargs.get('fault_active') is not True
      and not kwargs.get('native_rejection_ns', 0)
    )
    events = []
    for event in CS.buttonEvents:
      if event.type != ButtonType.lkas:
        events.append(structs.CarState.ButtonEvent(**event.to_dict()))
      elif lka_mode and event.pressed:
        # Each press flips the LKA, already read: turning it off while engaged pauses steering, turning it on resumes
        if CS.cruiseState.enabled or self.pause_lateral:
          self.pause_lateral = not self.lka_on
          if self.pause_lateral:
            self._withdraw_full_engagement()
      elif not lka_mode and event.pressed and healthy:
        self._perform(saved.lkas_action)
    # A pause by the LKA ends with the next ACC engage
    if lka_mode and CS.cruiseState.enabled and not self.cruise_enabled:
      self.pause_lateral = False
    self.cruise_enabled = bool(CS.cruiseState.enabled)
    super().update(self._with_button_events(CS, events), **kwargs)

    # The car's own state: a press that flips it has no separate latch that could disagree with the panda's.
    # With the LKA off an ACC engage still steers until the LKA pauses it: the latch follows, so the frame shows it
    # (route 00000007, 296 s: pink frame while OP steered).
    engaged_steering = lka_mode and CS.cruiseState.enabled and not self.pause_lateral
    desired = (self.lka_on or engaged_steering) if lka_mode else bool(CS.cruiseState.available)
    if not desired:
      if self.allowed_latch:
        self._record_latch_clear('vehicle_state_off')
      self.allowed_latch = False
    elif (healthy and saved.enabled and not self.pause_lateral and not self._fault_inhibit and
          not self._calibration_inhibit and not self._calibration_rearm_required):
      self.allowed_latch = True


class VolvoC1CardIntent(AolCardIntent):
  """V40: the dash LKA switch is a setting (CEM0), not a button event. The latch follows it, and only once stock ACC is
  switched on, as volvo_c1.h grants it."""
  observe_stock_engagement = True

  def __init__(self, settings):
    self.aol_allowed = False
    super().__init__(settings, explicit_latch=True)

  def observe_vehicle_state(self, car_state):
    self.aol_allowed = bool(getattr(car_state, 'c1_aol_allowed', False))

  def update(self, CS, **kwargs):
    healthy = bool(
      CS.canValid
      and not CS.canTimeout
      and not CS.steerFaultPermanent
      and not CS.accFaulted
      and kwargs.get('fault_active') is not True
      and not kwargs.get('native_rejection_ns', 0)
    )
    super().update(CS, **kwargs)
    # Engaged stock ACC steers as before even with the LKA off, so the latch follows it too (as volvo_c1.h grants it)
    if not (self.aol_allowed or CS.cruiseState.enabled):
      if self.allowed_latch:
        self._record_latch_clear('vehicle_state_off')
      self.allowed_latch = False
    elif (healthy and self.settings.enabled and not self.pause_lateral and not self._fault_inhibit and
          not self._calibration_inhibit and not self._calibration_rearm_required):
      self.allowed_latch = True


def create_intent(cp, settings):
  if cp.carFingerprint == CAR.VOLVO_V40:
    return VolvoC1CardIntent(settings)
  return VolvoEucdCardIntent(settings)
