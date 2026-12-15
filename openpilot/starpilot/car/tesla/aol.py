from opendbc.car import structs
from opendbc.car.tesla.values import TeslaSafetyFlags
from opendbc.car.tesla.preap.aol import qualified, temporary_restriction as preap_temporary_restriction
from openpilot.starpilot.aol.policy import AolVehiclePolicy
from openpilot.starpilot.car.tesla.stock_intent import TeslaPreapCardIntent
from opendbc.car.tesla.screen_button import modern_aol_supported, modern_aol_qualified, AOL_WORDS, SPEED_SYNC, SYNC_WORDS
from openpilot.starpilot.car.tesla.screen_intent import TeslaScreenCardIntent


def policy_for(cp):
  if modern_aol_supported(cp):
    admitted = modern_aol_qualified(cp)
    return AolVehiclePolicy(intent_supported=admitted, settings_supported=True,
                            runtime_supported=admitted, normal_runtime_supported=admitted,
                            ordinary_axis_ack_required=modern_aol_qualified(cp, marked_only=True),
                            full_axis_runtime_required=admitted,
                            cruise_main_required=not modern_aol_qualified(cp, marked_only=True),
                            explicit_latch=admitted, alternative_experience_addition=32 if admitted else 0)
  admitted = qualified(cp)
  return AolVehiclePolicy(intent_supported=admitted, settings_supported=admitted,
                          runtime_supported=admitted, normal_runtime_supported=admitted,
                          ordinary_axis_ack_required=qualified(cp, marked_only=True),
                          explicit_latch=admitted, physical_stalk_owner=admitted, fixed_cruise_buttons=admitted,
                          full_axis_runtime_required=admitted and cp.openpilotLongitudinalControl,
                          alternative_experience_addition=32 if admitted else 0)


def native_profile_supported(model, param):
  # Scroll speed sync rides on top of an Always On Lateral word; the panda reports the whole word.
  screen = param & ~SPEED_SYNC if param in SYNC_WORDS else param
  return (model == 39 and param in (0, 1, 2, 3, 6, 7, 8, 10, 14)) or (model == 10 and screen in AOL_WORDS)


def native_accepts_cp(cp, model, param):
  return bool((qualified(cp, marked_only=True) or modern_aol_qualified(cp, marked_only=True)) and
              native_profile_supported(model, param) and len(cp.safetyConfigs) == 1 and
              int(cp.safetyConfigs[0].safetyModel.raw) == model and int(cp.safetyConfigs[0].safetyParam) == param)


def native_latch_rejected(cp, native):
  return (qualified(cp, marked_only=True) or modern_aol_qualified(cp, marked_only=True)) and native.requestedLateral and not native.lateralAllowed


def ordinary_axis_request_allowed(cp, state):
  return bool((qualified(cp, marked_only=True) or modern_aol_qualified(cp, marked_only=True)) and
              state.canValid and not state.canTimeout and not state.steerFaultPermanent)


def _long_withdrawal_ready(cp, state, *, allow_gas=False, allow_temporary_steering=False):
  return bool(modern_aol_qualified(cp, marked_only=True) and cp.openpilotLongitudinalControl and
    state.canValid and not state.canTimeout and not (state.steerFaultTemporary and not allow_temporary_steering or state.steerFaultPermanent or state.steeringDisengage or
      state.accFaulted or state.doorOpen or state.seatbeltUnlatched or state.vehicleSensorsInvalid or state.regenBraking) and
    (not state.gasPressed or allow_gas and not state.brakePressed) and
    state.gearShifter == structs.CarState.GearShifter.drive and
    not (state.brakePressed and int(cp.safetyConfigs[0].safetyParam) & TeslaSafetyFlags.AOL_SCREEN_DISENGAGE_ON_BRAKE))


def native_long_withdrawal_supported(cp, state, *, allow_gas=False):
  return state.cruiseState.available and _long_withdrawal_ready(cp, state, allow_gas=allow_gas)


def brake_availability_pause(feedback, sm, cp, state, axis, now_ns, *, latched, producer):
  from openpilot.cereal import log
  from openpilot.starpilot.aol.runtime import AXIS_MAX_AGE_NS
  from openpilot.starpilot.aol.transport_pause import _configured_transport_native

  # Keep an established brake transition armed during a recoverable EPS inhibit.
  eps_pause = bool(feedback.tesla_brake_pause_ns and state.brakePressed and
                   not state.cruiseState.available and state.steerFaultTemporary)
  if (not latched or feedback.failed or feedback.paused or feedback.pending_event or not feedback.session or
      str(axis.sessionId) != feedback.session or not producer or producer != feedback.availability_producer or
      axis.intentProducerSessionId != producer or axis.intentIntegrityEpoch != feedback.availability_epoch or
      not feedback.lateral_inventory or not _long_withdrawal_ready(cp, state, allow_temporary_steering=eps_pause) or state.cruiseState.enabled or
      int(cp.safetyConfigs[0].safetyParam) & TeslaSafetyFlags.AOL_SCREEN_DISENGAGE_ON_BRAKE or
      any(event.pressed for event in state.buttonEvents) or
      str(axis.faultReason) != 'none' or not axis.nativeAcknowledged or not axis.desiredLateral or
      axis.desiredLongitudinal or axis.longitudinalActive or
      not 0 < axis.sourceCarStateMonoTime <= axis.observedMonoTime <= now_ns or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS):
    return False
  events = log.OnroadEvent.EventName
  event_ns = int(sm.logMonoTime['onroadEvents'])
  if (not all(status['onroadEvents'] for status in (sm.seen, sm.valid, sm.alive)) or not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or
      any(e.immediateDisable or (e.softDisable or e.userDisable) and
          not (eps_pause and e.name == events.steerTempUnavailable) and
          (e.softDisable or e.name not in (events.pedalPressed, events.pcmDisable, events.wrongCarMode))
          for e in sm['onroadEvents'])):
    return False
  native = _configured_transport_native(sm, cp, feedback.session, now_ns, require_longitudinal=False,
                                        allow_restricted_lateral=True)
  if (native is None or not native.pandaInventory or not native.requestedLateral or native.requestedLongitudinal or
      native.longitudinalAllowed or native.observedMonoTime < feedback.lateral_native_ns or
      (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory)) != feedback.lateral_inventory):
    return False
  if not feedback.tesla_brake_pause_ns:
    native_first = (not native.lateralAllowed and
                    0 < feedback.lateral_baseline_ns <= now_ns <= feedback.lateral_baseline_ns + AXIS_MAX_AGE_NS)
    if not state.brakePressed or not (axis.lateralActive or native_first):
      return False
    if state.cruiseState.available:
      # Wait for the Card cruise sample without extending the prior grant's source window.
      if native_first:
        feedback.tesla_brake_native_ns = int(native.observedMonoTime)
      return native_first
  elif state.cruiseState.available and native.lateralAllowed:
    return False
  elif not state.brakePressed and now_ns - feedback.tesla_brake_pause_ns > 500_000_000:
    return False
  if state.brakePressed:
    feedback.tesla_brake_pause_ns = now_ns
  if not native.lateralAllowed:
    feedback.tesla_brake_native_ns = int(native.observedMonoTime)
  return True


def retain_on_native_denial(cp, native, state):
  return preap_temporary_restriction(cp, state) or bool(
    modern_aol_qualified(cp, marked_only=True) and state is not None and state.canValid and not state.canTimeout and
    not state.steerFaultPermanent and not state.steeringDisengage and not state.doorOpen and not state.accFaulted and
    (state.gearShifter in (structs.CarState.GearShifter.reverse, structs.CarState.GearShifter.neutral) or
     state.gearShifter == structs.CarState.GearShifter.drive and state.steerFaultTemporary))


def create_intent(cp, settings):
  return TeslaScreenCardIntent(cp, settings) if modern_aol_qualified(cp) else TeslaPreapCardIntent(cp, settings)
