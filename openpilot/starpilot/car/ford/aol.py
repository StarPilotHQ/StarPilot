from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from math import isfinite
from opendbc.car import structs
from opendbc.car.ford.aol import qualified as qualify_config
from opendbc.car.ford.aol import AOL_WORDS, MANUAL, temporary_restriction, aol_safety_config, profile_word
from openpilot.starpilot.aol.intent import AolCardIntent, AOL_TOGGLE
from openpilot.starpilot.aol.policy import AolVehiclePolicy

LIGHTNING = 'FORD_F_150_LIGHTNING_MK1'
ENGAGEMENT_RETRY_NS = 3_000_000_000
REARM_WAIT_NS = 200_000_000

_cycle_qualification: ContextVar[tuple[object, bool] | None] = ContextVar('ford_cycle_qualification', default=None)


@contextmanager
def qualification_cycle(cp):
  """Share the finalized Ford configuration check within one Card tick."""
  token = _cycle_qualification.set((cp, qualify_config(cp, marked_only=True)))
  try:
    yield
  finally:
    _cycle_qualification.reset(token)


def qualified(cp, *, marked_only=False):
  cycle = _cycle_qualification.get()
  if cycle is not None and cycle[0] is cp and (marked_only or cycle[1]):
    return cycle[1]
  return qualify_config(cp, marked_only=marked_only)


def policy_for(cp):
  if qualified(cp):
    return AolVehiclePolicy(intent_supported=True, settings_supported=True, runtime_supported=True,
                            normal_runtime_supported=True, ordinary_axis_ack_required=qualified(cp, marked_only=True),
                            explicit_latch=True, alternative_experience_addition=32,
                            cruise_main_required=cp.carFingerprint != LIGHTNING,
                            safety_param_addition=MANUAL if cp.transmissionType == structs.CarParams.TransmissionType.manual else 0)
  return AolVehiclePolicy()



def stock_conventional_cruise_supported(cp):
  """The marked stock-cruise AOL profile does not require adaptive speed control."""
  return not cp.openpilotLongitudinalControl and qualified(cp, marked_only=True)


def native_profile_supported(model, param):
  return model == int(structs.CarParams.SafetyModel.ford) and profile_word(param) in AOL_WORDS


def native_accepts_cp(cp, model, param):
  return qualified(cp, marked_only=True) and native_profile_supported(model, param) and param == aol_safety_config(cp).safetyParam


def native_latch_rejected(cp, native):
  return qualified(cp, marked_only=True) and native.requestedLateral and not native.lateralAllowed


def initial_request_pending(cp, feedback, intent, now_ns):
  # With gas held, steering that comes back on has no acknowledged idle axis to start from, like the first grant.
  return not feedback.ever_lateral_active or (cp.carFingerprint == LIGHTNING and 0 < now_ns - intent.armed_ns <= REARM_WAIT_NS)


def awaiting_initial_request(cp, cs, sm, native, feedback, intent, *, now_ns, producer):
  """Retain startup intent while request and first-grant receipts catch up."""
  from openpilot.starpilot.aol.runtime import AXIS_MAX_AGE_NS, current_axis
  from openpilot.starpilot.aol.transport_pause import _healthy_transport_native, cp_identity
  try:
    axis = current_axis(sm, now_ns=now_ns)
    if (not qualified(cp, marked_only=True) or not intent.allowed_latch or intent.pause_lateral or
        not initial_request_pending(cp, feedback, intent, now_ns) or feedback.failed or feedback.paused or feedback.pending_event or
        feedback.cp != cp_identity(cp) or
        not cs.canValid or cs.canTimeout or cs.steerFaultTemporary or cs.steerFaultPermanent or
        cs.accFaulted or cs.vehicleSensorsInvalid or cs.steeringDisengage or cs.doorOpen or cs.seatbeltUnlatched or
        cs.brakePressed or cs.regenBraking or not cs.cruiseState.available or
        cs.gearShifter != structs.CarState.GearShifter.drive or
        axis is None or str(axis.faultReason) != 'none' or not axis.sessionId or
        cs.buttonEvents or axis.sequence <= 0 or axis.sequence < feedback.sequence or
        axis.observedMonoTime != int(sm.logMonoTime['aolAxisState']) or
        axis.validUntilMonoTime != axis.observedMonoTime + AXIS_MAX_AGE_NS or
        axis.faultSessionId != axis.sessionId or axis.sessionId != feedback.session or
        not producer or axis.intentProducerSessionId != producer or
        feedback.signature is None or feedback.signature[14:16] != (producer, int(axis.intentIntegrityEpoch)) or
        axis.sourceCarStateMonoTime < feedback.signature[8] or axis.observedMonoTime < feedback.signature[2] or
        not 0 < axis.sourceCarStateMonoTime <= axis.observedMonoTime <= now_ns or
        now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
        axis.lateralActive or
        native is None or native.axisSessionId != axis.sessionId or not native.pandaInventory or
        bool(native.requestedLateral) != bool(native.lateralAllowed) or
        native.lateralAllowed and (axis.desiredLateral or cp.carFingerprint != LIGHTNING and native.observedMonoTime <= axis.observedMonoTime) or
        _healthy_transport_native(sm, cp, cs, str(axis.sessionId), now_ns, native,
                                  require_longitudinal=not cs.gasPressed) is None or
        feedback.healthy_inventory != (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory))):
      return False
    state = sm['selfdriveState']
    state_ns = int(sm.logMonoTime['selfdriveState'])
    event_ns = int(sm.logMonoTime['onroadEvents'])
    return bool(sm.seen['selfdriveState'] and sm.valid['selfdriveState'] and sm.alive['selfdriveState'] and
      state.enabled and state.active and 0 < state_ns <= now_ns and now_ns - state_ns <= AXIS_MAX_AGE_NS and
      sm.seen['onroadEvents'] and sm.valid['onroadEvents'] and sm.alive['onroadEvents'] and
      0 < axis.faultEventMonoTime <= event_ns <= now_ns and now_ns - event_ns <= 1_500_000_000 and
      not any(e.immediateDisable or e.softDisable or e.userDisable for e in sm['onroadEvents']))
  except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
    return False


def ordinary_axis_request_allowed(cp, cs):
  return qualified(cp, marked_only=True) and cs.canValid and not cs.canTimeout and not cs.steerFaultPermanent


def cruise_off_leads_brake(cp, state):
  # The Lightning drops cruise 0.1-0.8 s before it reports the brake pedal.
  return bool(cp.carFingerprint == LIGHTNING and state.cruiseState.available and not state.cruiseState.enabled)


def retain_on_native_denial(cp, native, state):
  return temporary_restriction(cp, state)


class FordCardIntent(AolCardIntent):
  observe_stock_engagement = True
  def __init__(self, cp, settings):
    self.cp = cp
    self.main_seen = False
    self.main_available = False
    self.main_neutral = False
    self.main_pulse = False
    self.main_pending_ns = 0
    self.main_idle_transition_qualified = False
    self.lightning = getattr(cp, 'carFingerprint', None) == LIGHTNING
    self.armed_ns = 0
    self.cruise_engaged = None
    self.engagement_retry_until_ns = 0
    effective = settings
    self.auto_main = settings.lkas_action != AOL_TOGGLE and settings.main_action != AOL_TOGGLE
    if self.auto_main:
      effective = replace(settings, main_action=AOL_TOGGLE)
    super().__init__(effective, explicit_latch=True)

  def observe_startup_readiness(self, sm, state, *, native, panda_ready, now_ns, producer):
    """Qualify only the older, negotiated MAIN-off response at a new MAIN edge."""
    from openpilot.cereal import log
    from openpilot.starpilot.aol.transport_pause import _healthy_transport_native
    self.main_idle_transition_qualified = False
    if not (self.main_seen and not self.main_available and self.main_neutral and state.cruiseState.available):
      return
    try:
      if (not qualified(self.cp, marked_only=True) or not panda_ready or
          not state.canValid or state.canTimeout or state.steerFaultTemporary or state.steerFaultPermanent or
          state.accFaulted or state.doorOpen or state.vehicleSensorsInvalid or state.steeringDisengage or
          state.gearShifter != structs.CarState.GearShifter.drive or not producer or
          not sm.seen['aolAxisState'] or not sm.valid['aolAxisState'] or not sm.alive['aolAxisState']):
        return
      axis = sm['aolAxisState']
      stamp = int(sm.logMonoTime['aolAxisState'])
      if (not axis.qualified or not axis.sessionId or axis.faultSessionId != axis.sessionId or axis.sequence <= 0 or
          axis.intentProducerSessionId != producer or stamp != axis.observedMonoTime or
          not 0 < axis.sourceCarStateMonoTime <= stamp < now_ns <= axis.validUntilMonoTime or
          now_ns - axis.sourceCarStateMonoTime > 30_000_000 or axis.validUntilMonoTime - stamp > 30_000_000 or
          str(axis.faultReason) != 'none' or str(axis.mode) != 'off' or
          axis.desiredLateral or axis.desiredLongitudinal or axis.lateralActive or axis.longitudinalActive or
          not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents']):
        return
      event_ns = int(sm.logMonoTime['onroadEvents'])
      if not 0 < event_ns <= stamp or now_ns - event_ns > 1_500_000_000:
        return
      main_off = False
      for event in sm['onroadEvents']:
        if event.immediateDisable or event.softDisable:
          return
        main_off |= event.name == log.OnroadEvent.EventName.wrongCarMode and event.userDisable
        if event.userDisable and not (event.name in (log.OnroadEvent.EventName.wrongCarMode, log.OnroadEvent.EventName.pcmDisable) or
            event.name == log.OnroadEvent.EventName.pedalPressed and (state.brakePressed or state.regenBraking)):
          return
      current = _healthy_transport_native(sm, self.cp, state, str(axis.sessionId), now_ns)
      self.main_idle_transition_qualified = bool(main_off and native is not None and current is not None and current.pandaInventory and
        not current.requestedLateral and not current.lateralAllowed and not current.requestedLongitudinal and not current.longitudinalAllowed)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError):
      self.main_idle_transition_qualified = False

  def _arm_from_full_engagement(self, CS, *, source_ns):
    # Resuming cruise must not undo a deliberate lateral pause.
    if not self.pause_lateral:
      if not self.allowed_latch:
        self.armed_ns = source_ns
      super()._arm_from_full_engagement(CS, source_ns=source_ns)

  def observe_full_engagement(self, CS, *, enabled, active, source_ns, observation_valid, now_ns, fault_active, native_rejection_ns=0):
    super().observe_full_engagement(CS, enabled=enabled, active=active, source_ns=source_ns, observation_valid=observation_valid,
                                    now_ns=now_ns, fault_active=fault_active, native_rejection_ns=native_rejection_ns)
    if not self.lightning or self.cruise_only:
      return
    # A momentary fault while cruise engages consumes the engagement and would leave AOL off until the next one.
    was_engaged, self.cruise_engaged = self.cruise_engaged, bool(CS.cruiseState.enabled and CS.cruiseState.available)
    if self.cruise_engaged and was_engaged is False:
      self.engagement_retry_until_ns = now_ns + ENGAGEMENT_RETRY_NS
    buttons = structs.CarState.ButtonEvent.Type
    manual = any(event.type in (buttons.cancel, buttons.lkas, buttons.mainCruise) for event in CS.buttonEvents)
    if (not self.cruise_engaged or self.allowed_latch or self.pause_lateral or manual or not self.settings.enabled or
        not CS.canValid or CS.canTimeout or CS.accFaulted or CS.steerFaultPermanent or now_ns > self.engagement_retry_until_ns):
      self.engagement_retry_until_ns = 0
      return
    if (observation_valid and enabled and active and not fault_active and not native_rejection_ns and not self._fault_inhibit and
        self._gesture_neutral_seen and not self._main_held and not self._lkas_held and not self.main_pending_ns and not self.main_pulse and
        CS.gearShifter == structs.CarState.GearShifter.drive):
      self.engagement_retry_until_ns = 0
      self._arm_from_full_engagement(CS, source_ns=source_ns)

  def update(self, CS, **kwargs):
    was_latched = self.allowed_latch
    events = list(CS.buttonEvents)
    original_count = len(events)
    available = bool(CS.cruiseState.available)
    healthy = CS.canValid and not CS.canTimeout
    now_ns = kwargs.get('now_ns', 0)
    pending_ns, self.main_pending_ns = self.main_pending_ns, 0
    prior_idle_ok, self.main_idle_transition_qualified = self.main_idle_transition_qualified, False
    cancelled = any(event.type == structs.CarState.ButtonEvent.Type.cancel for event in events)
    if healthy:
      if self.main_pulse:
        events.append(structs.CarState.ButtonEvent(type=structs.CarState.ButtonEvent.Type.mainCruise, pressed=False))
        self.main_pulse = False
      if self.lightning and self.main_available and not available:
        self._record_latch_clear('cruise_off')
        self.allowed_latch = False
      # Setting cruise must not toggle off steering that is already on.
      if self.lightning and not self.pause_lateral and (self.allowed_latch or kwargs.get('standard_enabled') and not self.auto_main):
        pending_ns = 0
      if (pending_ns and 0 < now_ns - pending_ns <= 30_000_000 and available and
          self.settings.enabled and not cancelled and not CS.steerFaultPermanent and not CS.accFaulted):
        events.append(structs.CarState.ButtonEvent(type=structs.CarState.ButtonEvent.Type.mainCruise, pressed=True))
        self.main_pulse = True
      if not self.main_seen or available != self.main_available:
        if not available:
          self.main_neutral = True
        elif (self.main_neutral and not cancelled and self.settings.enabled and
              not CS.steerFaultPermanent and not CS.accFaulted and
              (kwargs.get('fault_active') is not True or prior_idle_ok)):
          if now_ns > 0:
            # Let the prior MAIN-off response clear before this synthetic pulse.
            # Deliver once on the next healthy frame; never renew the original
            # input window or Panda's independently timed physical MAIN token.
            self.main_pending_ns = now_ns
          else:
            events.append(structs.CarState.ButtonEvent(type=structs.CarState.ButtonEvent.Type.mainCruise, pressed=True))
            self.main_pulse = True
      self.main_seen = True
      self.main_available = available
    if self.auto_main and not available:
      self.allowed_latch = False
    remove_cancel = cancelled and not any(self.settings.cancel_actions)
    if remove_cancel or len(events) != original_count:
      # Only this intent consumer sees synthesized MAIN and unassigned Cancel filtering.
      filtered = [structs.CarState.ButtonEvent(**event.to_dict()) for event in events
                  if not remove_cancel or event.type != structs.CarState.ButtonEvent.Type.cancel]
      CS = self._with_button_events(CS, filtered)
    if self.auto_main and self.main_pulse:
      # Automatic MAIN-on arms AOL even if ordinary cruise engaged first.
      kwargs['standard_enabled'] = False
    super().update(CS, **kwargs)
    if self.allowed_latch and not was_latched:
      self.armed_ns = now_ns


def create_intent(cp, settings):
  return FordCardIntent(cp, settings)


def temporary_eps_restriction(cp, state):
  """Ford physical EPS pause; OP-long may continue independently. Intent only."""
  try:
    return bool(qualified(cp, marked_only=True) and
      state.steerFaultTemporary and not state.steerFaultPermanent and state.canValid and not state.canTimeout and
      state.cruiseState.available and (cp.openpilotLongitudinalControl or not state.cruiseState.enabled) and
      state.gearShifter == structs.CarState.GearShifter.drive and
      not state.regenBraking and
      not state.doorOpen and not state.seatbeltUnlatched and not state.accFaulted and
      not state.vehicleSensorsInvalid and not state.steeringDisengage and not state.buttonEvents)
  except (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError):
    return False


def temporary_eps_pedal_recovery(cp, state):
  """Retain only existing LAT intent through EPS recovery with a pedal held."""
  try:
    return bool(qualified(cp, marked_only=True) and
      (state.brakePressed or state.gasPressed) and not state.steerFaultTemporary and not state.steerFaultPermanent and
      state.canValid and not state.canTimeout and state.cruiseState.available and not state.cruiseState.enabled and
      state.gearShifter == structs.CarState.GearShifter.drive and not state.regenBraking and
      not state.doorOpen and not state.seatbeltUnlatched and not state.accFaulted and
      not state.vehicleSensorsInvalid and not state.steeringDisengage and not state.buttonEvents)
  except (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError):
    return False


def physical_cancel_lateral_allowed(cp, cs, intent, native, *, settings, previous,
                                    source_ns, now_ns, axis_session_id, allow_brake=False) -> bool:
  """A current cruise withdrawal retains only an already active, independently granted LAT axis."""
  from openpilot.starpilot.aol.intent import ButtonType
  from openpilot.starpilot.aol.runtime import (AXIS_MAX_AGE_NS, INTENT_MAX_AGE_NS, SAFETY_MAX_AGE_NS,
                                               native_inventory_matches_cp)
  try:
    return bool(qualified(cp, marked_only=True) and settings is not None and settings.enabled and
      previous is not None and previous.lateral_active and previous.native_acknowledged and
      intent is not None and intent.settingsQualified and intent.allowedLatch and intent.lateralArmed and
      not intent.pauseLateral and intent.producerSessionId and intent.carStateLogMonoTime == source_ns and
      0 < source_ns <= intent.observedMonoTime <= now_ns <= intent.validUntilMonoTime and
      now_ns - source_ns <= AXIS_MAX_AGE_NS and now_ns - intent.observedMonoTime <= INTENT_MAX_AGE_NS and
      intent.validUntilMonoTime - intent.observedMonoTime <= SAFETY_MAX_AGE_NS and
      cs.canValid and not cs.canTimeout and cs.cruiseState.available and not cs.steerFaultTemporary and
      not cs.steerFaultPermanent and not cs.accFaulted and not cs.doorOpen and not cs.seatbeltUnlatched and
      not cs.vehicleSensorsInvalid and cs.gearShifter == structs.CarState.GearShifter.drive and
      (not any(settings.cancel_actions) and any(event.type == ButtonType.cancel for event in cs.buttonEvents) or
       allow_brake and cs.brakePressed and not cs.gasPressed and
       (settings.pause_brake_mps <= 0 or cs.vEgo >= settings.pause_brake_mps or cs.standstill)) and
      native is not None and native.compatible and int(native.protocolVersion) == 1 and
      axis_session_id and native.axisSessionId == axis_session_id and native.requestedLateral and native.lateralAllowed and
      native_accepts_cp(cp, native.safetyModel, native.safetyParam) and native.pandaInventory and
      native_inventory_matches_cp(native, cp) and
      0 < native.observedMonoTime <= now_ns <= native.validUntilMonoTime and
      now_ns - native.observedMonoTime <= SAFETY_MAX_AGE_NS and
      native.validUntilMonoTime - native.observedMonoTime <= SAFETY_MAX_AGE_NS)
  except (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError):
    return False


def brake_pause_active(cp, state, settings):
  """A configured brake pause withdraws commands without discarding armed intent."""
  return bool(settings is not None and qualified(cp, marked_only=True) and
    state.brakePressed and not state.standstill and isfinite(state.vEgo) and
    isfinite(settings.pause_brake_mps) and 0 <= state.vEgo < settings.pause_brake_mps)
