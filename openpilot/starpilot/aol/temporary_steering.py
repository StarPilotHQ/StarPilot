"""Temporary EPS intent retention; native permission and original deadlines remain required."""
from opendbc.car.honda.values import CAR
from openpilot.cereal import log
from openpilot.starpilot.aol.runtime import AXIS_MAX_AGE_NS, SAFETY_MAX_AGE_NS


def _fit_cruise_minimum_event(cp, cs, event):
  return (cp.carFingerprint == CAR.HONDA_FIT and cp.pcmCruise and not cs.cruiseState.enabled and
          0 <= cs.vEgo < cp.minEnableSpeed and event.name == log.OnroadEvent.EventName.speedTooLow and
          event.userDisable and not event.softDisable and not event.immediateDisable)


def temporary_steering_intent_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer, signature):
  from openpilot.starpilot.aol.transport_pause import _configured_transport_native, stock_lateral_user_event
  from openpilot.starpilot.car.ford.aol import temporary_eps_restriction as ford_temporary_eps_restriction
  if cp.brand == 'ford' and cp.openpilotLongitudinalControl and not ford_temporary_eps_restriction(cp, cs):
    return False
  if (not latched or self.failed or self.paused or self.retention_started_ns or
    not self.session or str(axis.sessionId) != self.session or not cs.steerFaultTemporary or
    cs.steerFaultPermanent or not cs.canValid or cs.canTimeout or
    str(axis.faultReason) != 'none' or
    not producer or producer != self.availability_producer or
    str(getattr(axis, 'intentProducerSessionId', '')) != producer or
    int(getattr(axis, 'intentIntegrityEpoch', 0)) != self.availability_epoch or
    not self.lateral_baseline_ns or not self.lateral_inventory or
    not 0 < axis.sourceCarStateMonoTime <= stamp <= now_ns or
    now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS):
    return False
  withdrawn = not axis.desiredLateral and not axis.lateralActive
  previous = self.signature
  pending = bool(self.pending_event)
  all_off = bool(withdrawn and not axis.desiredLongitudinal and not axis.longitudinalActive and str(axis.mode) == 'off')
  event_ns = int(sm.logMonoTime['onroadEvents'])
  same_longitudinal = bool(previous is not None and
    (axis.longitudinalActive, axis.desiredLongitudinal) == (previous[10], previous[12]))
  withdrawal_role = bool(all_off or withdrawn and same_longitudinal and
    (cs.steeringPressed or self.temporary_eps_event_ns and previous is not None and not previous[9] and not previous[11]))
  if pending and (not withdrawal_role or previous is None or previous[5] != 'none' or
    previous[0] != self.session or previous[7] != self.session or
    previous[1] != self.sequence or previous[6] not in (self.pending_event, self.temporary_eps_event_ns) or
    previous[9] or previous[11] or not same_longitudinal or
    previous[14] != producer or previous[15] != self.availability_epoch or
    axis.faultEventMonoTime not in (self.pending_event, self.temporary_eps_event_ns) or
    max(axis.faultEventMonoTime, event_ns) != self.pending_event or
    axis.sourceCarStateMonoTime < previous[8] or stamp < previous[2] or
    not 0 < self.pending_event <= now_ns or now_ns - self.pending_event > AXIS_MAX_AGE_NS):
    return False
  from openpilot.starpilot.car.volkswagen.aol import (mqb_esc_state_current,
                                                     temporary_eps_restriction as volkswagen_temporary_eps_restriction)
  volkswagen_eps = cp.brand == 'volkswagen' and volkswagen_temporary_eps_restriction(cp, cs)
  # The G70 can publish the override release on the last active axis just before Card sees temporary EPS.
  from opendbc.car.hyundai.classic_scc_aol import qualified as classic_scc_qualified
  from opendbc.car.hyundai.values import CAR as HYUNDAI
  g70_release = (cp.carFingerprint == HYUNDAI.GENESIS_G70 and classic_scc_qualified(cp, marked_only=True) and
    cs.cruiseState.available and not cs.cruiseState.enabled and not cs.steeringPressed and not cs.steeringDisengage and
    not cs.brakePressed and not cs.buttonEvents and not cs.accFaulted and not cs.vehicleSensorsInvalid and
    not cs.doorOpen and str(cs.gearShifter) == 'drive' and
    all(e.name in (log.OnroadEvent.EventName.gasPressedOverride, log.OnroadEvent.EventName.pcmDisable)
        for e in sm['onroadEvents']))
  # SelfdriveD republishes unchanged events once a second. A refresh during
  # driver override can reach Card one cycle before the temporary EPS withdrawal.
  lateral_successor = bool(self.lateral_only_baseline and
    not axis.desiredLongitudinal and not axis.longitudinalActive and previous is not None and
    not previous[10] and not previous[12] and 0 < previous[6] < axis.faultEventMonoTime == event_ns <= stamp)
  override_current = bool(lateral_successor and cs.steeringPressed and not cs.steeringDisengage and
    not cs.buttonEvents and not cs.accFaulted and not cs.vehicleSensorsInvalid and not cs.doorOpen and
    not cs.seatbeltUnlatched and str(cs.gearShifter) == 'drive' and
    previous[6] == self.lateral_events_ns and event_ns - previous[6] <= 1_500_000_000 and
    any(e.name == log.OnroadEvent.EventName.steerOverride and e.overrideLateral for e in sm['onroadEvents']))
  # The G70 can add a longitudinal-only pedal override on the last steering
  # sample before EPS pauses. Only accept that exact change to a held override.
  if (override_current and cp.carFingerprint == HYUNDAI.GENESIS_G70_2020 and cs.gasPressed and
      not cs.brakePressed and not cs.regenBraking and len(self.lateral_events) == 1 and len(sm['onroadEvents']) == 2):
    from opendbc.car.hyundai.classic_long_aol import qualified as classic_long_qualified
    gas, steering = sm['onroadEvents']
    g70_gas = (classic_long_qualified(cp, marked_only=True) and
               gas.to_dict() == log.OnroadEvent(name='gasPressedOverride', overrideLongitudinal=True).to_dict() and
               steering.to_dict() == self.lateral_events[0].to_dict() ==
               log.OnroadEvent(name='steerOverride', overrideLateral=True).to_dict())
  else:
    g70_gas = False
  refreshed_override = bool(override_current and
    len(self.lateral_events) == len(sm['onroadEvents']) and
    all(a.to_dict() == b.to_dict() for a, b in zip(self.lateral_events, sm['onroadEvents'], strict=True)))
  event_successor = lateral_successor and (refreshed_override or g70_gas or g70_release or volkswagen_eps and mqb_esc_state_current(cp, cs))
  # Prior ACTIVE identity in first temporary-EPS Card cycle: original source/output lease only;
  # No permission-deadline/baseline renewal.
  fresh_active_successor = bool(previous is not None and axis.sequence > self.sequence and
    previous[5] == 'none' and previous[9] and previous[11] and previous[13] and
    (previous[6] == axis.faultEventMonoTime or event_successor) and
    previous[14] == producer and previous[15] == self.availability_epoch and
    axis.sourceCarStateMonoTime >= previous[8] and stamp >= previous[2] and
    0 < previous[8] <= previous[2] <= now_ns <= previous[4] and
    now_ns - previous[8] <= AXIS_MAX_AGE_NS and
    0 < self.lateral_source_ns <= now_ns and
    now_ns - self.lateral_source_ns <= AXIS_MAX_AGE_NS)
  repeated_native_first = bool(signature == previous and not axis.lateralActive and
    0 < now_ns <= self.hkg_eps_join_until_ns)
  held_original = bool(axis.desiredLateral and (axis.lateralActive or
    cp.brand == 'hyundai' and str(cp.steerControlType) == 'angle' and
    (fresh_active_successor or repeated_native_first)) and axis.nativeAcknowledged and
    (signature == previous or fresh_active_successor))
  if not withdrawn and not held_original:
    return False
  stock_user = stock_lateral_user_event(cp)
  stock_eps_user = bool(self.lateral_only_baseline and cp.pcmCruise and
    not axis.desiredLongitudinal and not axis.longitudinalActive and not cs.steeringDisengage and
    cs.cruiseState.available and not cs.cruiseState.enabled and stock_user is not None and
    any(event.name == stock_user and event.userDisable for event in sm['onroadEvents']))
  from openpilot.starpilot.car.subaru.aol import temporary_eps_brake_recovery
  subaru_brake = bool(stock_eps_user and temporary_eps_brake_recovery(
    cp, cs, previous_brake=bool(self.subaru_eps_brake_event_ns and self.subaru_eps_brake_event_ns == event_ns)))
  from opendbc.car import structs
  from opendbc.car.honda.stock_aol import qualified as honda_qualified
  # Existing LAT intent only: brake still removes LONG, and EPS still blocks output.
  honda_eps = bool(honda_qualified(cp, marked_only=True) and cs.steerFaultTemporary and
    self.lateral_only_baseline and not axis.desiredLongitudinal and not axis.longitudinalActive and
    cs.gearShifter in (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.sport,
                      structs.CarState.GearShifter.low, structs.CarState.GearShifter.brake) and
    cs.cruiseState.available and not cs.accFaulted and not cs.doorOpen and
    not cs.vehicleSensorsInvalid and not cs.steeringDisengage and not cs.buttonEvents)
  honda_brake_release = bool(honda_eps and not cs.brakePressed and
    0 < event_ns == self.temporary_eps_event_ns == getattr(self, 'honda_eps_brake_event_ns', 0) and
    0 < getattr(self, 'honda_eps_source_ns', 0) <= now_ns <= self.honda_eps_source_ns + SAFETY_MAX_AGE_NS)
  from opendbc.car.mazda.stock_aol import qualified as mazda_qualified
  mazda_eps = bool(mazda_qualified(cp, marked_only=True) and self.lateral_only_baseline and
    cs.cruiseState.available and cs.gearShifter == structs.CarState.GearShifter.drive and
    not cs.regenBraking and not cs.doorOpen and not cs.accFaulted and not cs.vehicleSensorsInvalid and
    not cs.steeringDisengage and not cs.buttonEvents and
    not axis.desiredLongitudinal and not axis.longitudinalActive)
  # Brake cancels EV9 cruise during a driver takeover. Retain only the existing
  # lateral intent while temporary EPS unavailability still blocks steering.
  from opendbc.car.hyundai.ev9_long_aol import qualified as ev9_qualified
  ev9_brake = bool(cp.carFingerprint == HYUNDAI.KIA_EV9 and ev9_qualified(cp, marked_only=True) and
    withdrawn and cs.brakePressed and cs.steeringPressed and not cs.gasPressed and not cs.buttonEvents and
    cs.gearShifter == structs.CarState.GearShifter.drive and not cs.steeringDisengage and
    not cs.accFaulted and not cs.vehicleSensorsInvalid and not cs.doorOpen)
  # Seatbelt blocks normal LONG, not admitted LAT intent. Keep warnings/native/output checks.
  events = tuple(event for event in sm['onroadEvents'] if not (
    honda_eps and _fit_cruise_minimum_event(cp, cs, event)) and not (
    stock_eps_user and event.name == stock_user and event.userDisable and
    not event.softDisable and not event.immediateDisable) and not (
    (ev9_brake or subaru_brake or honda_eps and (cs.brakePressed or honda_brake_release) or
     mazda_eps and cs.brakePressed and not cs.gasPressed) and
    event.name == log.OnroadEvent.EventName.pedalPressed and event.userDisable and
    not event.softDisable and not event.immediateDisable) and not (
    self.lateral_only_baseline and cs.seatbeltUnlatched and not axis.desiredLongitudinal and
    not axis.longitudinalActive and event.name == log.OnroadEvent.EventName.seatbeltNotLatched and
    event.softDisable and event.noEntry and not event.immediateDisable and not event.userDisable))
  if honda_eps and any(event.userDisable for event in events):
    return False
  temporary_names = (log.OnroadEvent.EventName.steerTempUnavailable,
    log.OnroadEvent.EventName.steerTempUnavailableSilent)
  if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or
      any(event.immediateDisable or event.softDisable and event.name != temporary_names[0] for event in events) or
      pending and any(event.userDisable for event in events)):
    return False
  temporary_event = any(event.name in temporary_names for event in events)
  override_temporary = bool((cs.steeringPressed or 0 < event_ns == self.temporary_eps_event_ns) and not temporary_event and
    any(event.name == log.OnroadEvent.EventName.steerOverride for event in events) and
    not any(event.softDisable or event.userDisable for event in events))
  matched_withdrawal = bool((temporary_event or override_temporary) and axis.faultEventMonoTime == event_ns <= stamp)
  native_first_predecessor = bool(cp.brand == 'hyundai' and str(cp.steerControlType) == 'angle' and
    previous is not None and not previous[9] and previous[11] and previous[13] and
    not previous[10] and not previous[12] and 0 < now_ns <= self.hkg_eps_join_until_ns)
  original_active = bool(previous is not None and previous[0] == self.session and
    previous[7] == self.session and previous[5] == 'none' and
    (previous[9] or native_first_predecessor) and previous[11] and previous[13] and previous[6] == event_ns and
    axis.sourceCarStateMonoTime >= previous[8] and stamp >= previous[2] and
    previous[14] == producer and previous[15] == self.availability_epoch and
    0 < self.lateral_source_ns <= previous[8] <= previous[2] <= now_ns <= previous[4] and
    now_ns - previous[8] <= AXIS_MAX_AGE_NS)
  repeated_join = bool(self.temporary_eps_event_ns and previous is not None and withdrawn and
    not previous[9] and not previous[11] and same_longitudinal and
    previous[6] == self.temporary_eps_event_ns and (temporary_event or override_temporary) and
    axis.faultEventMonoTime != event_ns and
    min(axis.faultEventMonoTime, event_ns) == self.temporary_eps_event_ns and
    0 < max(axis.faultEventMonoTime, event_ns) <= now_ns and
    now_ns - max(axis.faultEventMonoTime, event_ns) <= AXIS_MAX_AGE_NS)
  pending_withdrawal = bool(withdrawal_role and not any(event.softDisable or event.userDisable for event in events) and
    not temporary_event and 0 < event_ns < axis.faultEventMonoTime <= stamp and
    now_ns - axis.faultEventMonoTime <= AXIS_MAX_AGE_NS and
    (pending or original_active and axis.sequence > self.sequence))
  if withdrawn and not (matched_withdrawal or pending_withdrawal or repeated_join):
    return False
  if held_original and not (
      axis.faultEventMonoTime == event_ns <= stamp and not any(event.softDisable for event in events) or
      (temporary_event or override_temporary) and 0 < axis.faultEventMonoTime < event_ns and
      now_ns - event_ns <= AXIS_MAX_AGE_NS):
    return False
  # Intent only: temporary EPS still blocks transport/availability health proofs.
  from openpilot.starpilot.car.nissan.aol import temporary_eps_restriction
  stock_ford_eps = bool(ford_temporary_eps_restriction(cp, cs) and
    all(not event.userDisable or event.name in (log.OnroadEvent.EventName.pcmDisable,
        log.OnroadEvent.EventName.pedalPressed) and not event.softDisable and not event.immediateDisable for event in events))
  stock_mazda_eps = bool(mazda_eps and all(not event.userDisable for event in events))
  from opendbc.car.rivian.stock_aol import temporary_eps_restriction as rivian_temporary_eps_restriction
  stock_rivian_eps = bool(rivian_temporary_eps_restriction(cp, cs) and
    all(not event.userDisable or event.name == log.OnroadEvent.EventName.pcmDisable and
        not event.softDisable and not event.immediateDisable for event in events))
  stock_volkswagen_eps = bool(volkswagen_eps and
    all(not event.userDisable or event.name == log.OnroadEvent.EventName.pcmDisable and
        not event.softDisable and not event.immediateDisable for event in events))
  from opendbc.car.subaru.stock_aol import temporary_restriction as subaru_temporary_restriction
  from opendbc.car.subaru.values import CAR as SUBARU_CAR, FROGGER_ANGLE_SIBLINGS
  subaru_predecessor = bool(previous is not None and
    0 < previous[8] <= previous[2] <= now_ns <= previous[4] and
    now_ns - previous[8] <= AXIS_MAX_AGE_NS and
    (previous[9] and previous[11] and previous[13] or
     self.temporary_eps_event_ns and previous[6] == self.temporary_eps_event_ns))
  stock_subaru_eps = bool(subaru_temporary_restriction(cp, cs) and subaru_predecessor and
    (cs.gearShifter == structs.CarState.GearShifter.drive or
     cp.carFingerprint in FROGGER_ANGLE_SIBLINGS | {SUBARU_CAR.SUBARU_LEGACY_2025} and
     cs.gearShifter == structs.CarState.GearShifter.manumatic) and not cs.doorOpen and
    not cs.vehicleSensorsInvalid and not cs.steeringDisengage and not cs.buttonEvents and
    all(not event.userDisable or event.name == log.OnroadEvent.EventName.pcmDisable and
        not event.softDisable and not event.immediateDisable for event in events))
  from opendbc.car.hyundai.canfd_angle_aol import qualified as hkg_angle_qualified, temporary_restriction as hkg_angle_restriction
  hkg_angle_eps = bool(cp.brand == 'hyundai' and hkg_angle_qualified(cp, marked_only=True) and
    hkg_angle_restriction(cp, cs) and cs.gearShifter == structs.CarState.GearShifter.drive and
    not cs.accFaulted and not cs.doorOpen and not cs.vehicleSensorsInvalid and not cs.steeringDisengage and
    all(not event.userDisable for event in events))
  ford_alpha_eps = bool(stock_ford_eps and cp.openpilotLongitudinalControl)
  restricted_eps = bool((temporary_eps_restriction(cp, cs) or stock_ford_eps or stock_mazda_eps or stock_rivian_eps or
                        stock_volkswagen_eps or stock_subaru_eps) and self.lateral_only_baseline and
    not axis.desiredLongitudinal and not axis.longitudinalActive) or ford_alpha_eps or hkg_angle_eps or honda_eps
  native = _configured_transport_native(sm, cp, self.session, now_ns,
    require_longitudinal=not ford_alpha_eps or axis.longitudinalActive, allow_restricted_lateral=restricted_eps)
  if (native is None or not native.pandaInventory or
      (stock_eps_user or event_successor) and (native.requestedLongitudinal or native.longitudinalAllowed) or
      held_original and not (native.requestedLateral and (native.lateralAllowed or
        restricted_eps and (ford_alpha_eps or hkg_angle_eps or not native.requestedLongitudinal and not native.longitudinalAllowed))) or
      axis.longitudinalActive and not native.longitudinalAllowed or
      native.observedMonoTime < self.lateral_native_ns or
      (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) != self.lateral_inventory):
    return False
  if hkg_angle_eps and fresh_active_successor and axis.desiredLateral and not axis.lateralActive:
    self.hkg_eps_join_until_ns = min(previous[4], self.lateral_source_ns + AXIS_MAX_AGE_NS)
  if stock_volkswagen_eps and matched_withdrawal:
    self.volkswagen_eps_source_ns = int(axis.sourceCarStateMonoTime)
  if subaru_brake and cs.brakePressed:
    self.subaru_eps_brake_event_ns = event_ns
  if honda_eps and cs.brakePressed and (matched_withdrawal or held_original):
    self.honda_eps_brake_event_ns = event_ns
  if honda_eps and matched_withdrawal:
    self.honda_eps_source_ns = int(axis.sourceCarStateMonoTime)
  if cs.steerFaultTemporary and matched_withdrawal:
    self.temporary_eps_event_ns = int(axis.faultEventMonoTime)
    if cp.brand == 'ford':
      # Prior gas: accepted event receipt, not newer other-socket CS release.
      self.temporary_eps_gas_override = any(
        event.name == log.OnroadEvent.EventName.gasPressedOverride for event in events)
  if pending_withdrawal or repeated_join:
    # Exact physical-EPS join: intent only; newer/duplicate proofs cannot reanchor.
    if not pending:
      self.pending_event = max(int(axis.faultEventMonoTime), event_ns)
    self.awaiting = True
  elif pending:
    self.pending_event = 0
  return True



def retain_honda_eps_intent(feedback, sm, cp, cs, axis, now_ns, *, latched, producer):
  """Retain armed intent across a verified EPS pause even when feedback arrives out of order."""
  from opendbc.car import structs
  from opendbc.car.honda.stock_aol import qualified
  from openpilot.starpilot.aol.transport_pause import _configured_transport_native

  fit = cp.carFingerprint == CAR.HONDA_FIT and cp.pcmCruise
  longitudinal = axis.longitudinalActive
  if (cs.cruiseState.enabled or axis.desiredLongitudinal != longitudinal or
      (longitudinal and (not cp.openpilotLongitudinalControl or cs.brakePressed or not axis.nativeAcknowledged)) or
      not qualified(cp, marked_only=True) or not latched or feedback.failed or feedback.paused or
      feedback.pending_event or feedback.retention_started_ns or not feedback.ever_lateral_active or
      feedback.session != axis.sessionId or not producer or axis.intentProducerSessionId != producer or
      not cs.canValid or cs.canTimeout or not cs.cruiseState.available or cs.steerFaultPermanent or
      cs.accFaulted or cs.vehicleSensorsInvalid or cs.steeringDisengage or cs.doorOpen or cs.seatbeltUnlatched or
      cs.buttonEvents or cs.regenBraking or cs.gearShifter not in
      (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.sport, structs.CarState.GearShifter.low) or
      str(axis.faultReason) != 'none' or
      not 0 < axis.sourceCarStateMonoTime <= axis.observedMonoTime <= now_ns or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS):
    return False
  known = feedback.honda_eps_intent
  epoch = int(axis.intentIntegrityEpoch)
  if known is not None and (known[:2] != (producer, epoch) or now_ns - known[2] > SAFETY_MAX_AGE_NS):
    known = None
    feedback.honda_eps_intent = None
  event_ns = int(sm.logMonoTime['onroadEvents'])
  events = sm['onroadEvents']
  if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      not 0 < event_ns <= now_ns <= event_ns + 1_500_000_000 or
      not 0 < axis.faultEventMonoTime <= axis.observedMonoTime or
      any(e.immediateDisable or e.softDisable and e.name != log.OnroadEvent.EventName.steerTempUnavailable or
          e.userDisable and not (_fit_cruise_minimum_event(cp, cs, e) or
            e.name == log.OnroadEvent.EventName.pedalPressed and not e.softDisable and cs.brakePressed)
          for e in events)):
    return False
  if abs(axis.faultEventMonoTime - event_ns) > AXIS_MAX_AGE_NS:
    # SelfdriveD republishes unchanged events once a second. One socket can
    # deliver the refresh a cycle before the other during a physical EPS pause.
    older, newer = sorted((axis.faultEventMonoTime, event_ns))
    if (not cs.steerFaultTemporary or not cs.steeringPressed or longitudinal or
        not feedback.lateral_only_baseline or older != feedback.lateral_events_ns or
        now_ns - older > 1_500_000_000 or now_ns - newer > AXIS_MAX_AGE_NS or
        not any(e.name == log.OnroadEvent.EventName.steerOverride and e.overrideLateral for e in events) or
        len(events) != len(feedback.lateral_events) or
        any(a.to_dict() != b.to_dict() for a, b in zip(events, feedback.lateral_events, strict=True))):
      return False
  native = _configured_transport_native(sm, cp, feedback.session, now_ns, allow_restricted_lateral=True)
  if (native is None or not native.pandaInventory or native.requestedLongitudinal != longitudinal or
      native.longitudinalAllowed != longitudinal):
    return False
  # Require the same longitudinal role throughout, with independent native permission.
  inventory = (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory), longitudinal)
  if (not cs.steerFaultTemporary and axis.nativeAcknowledged and axis.desiredLateral and
      axis.lateralActive and native.requestedLateral and native.lateralAllowed):
    # A fast host recovery can still be echoing the pre-fault Panda grant.
    if known is not None and min(native.observedMonoTime, axis.sourceCarStateMonoTime) <= known[2]:
      return False
    feedback.honda_eps_grant = (producer, epoch, axis.sourceCarStateMonoTime, inventory)
    feedback.honda_eps_intent = None
    return False
  # The driver can release the wheel before the denial arrives. Only a
  # witnessed override can start or extend the physical EPS observation.
  override = cs.steeringPressed and any(
    e.name == log.OnroadEvent.EventName.steerOverride and e.overrideLateral for e in events)
  if not fit and (not axis.nativeAcknowledged or
      known is None and not override or
      any(e.name == log.OnroadEvent.EventName.steerOverride and not e.overrideLateral for e in events) or
      any(e.name == log.OnroadEvent.EventName.speedTooLow for e in events)):
    return False
  if known is None:
    grant = feedback.honda_eps_grant
    if (not cs.steerFaultTemporary or grant is None or grant[:2] != (producer, epoch) or
        inventory != grant[3] or not 0 < grant[2] <= now_ns <= grant[2] + SAFETY_MAX_AGE_NS):
      return False
    source_ns = now_ns
  else:
    if inventory != known[3]:
      return False
    source_ns = now_ns if cs.steerFaultTemporary and (fit or override) else known[2]
  feedback.honda_eps_intent = (producer, epoch, source_ns, inventory)
  if native.requestedLateral and not native.lateralAllowed:
    feedback.honda_eps_retained_native_ns = native.observedMonoTime
  return True

def honda_eps_recovery_intent_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer):
  """Join physical EPS transitions to their still-withdrawn producer proof.

  Only existing intent survives, for at most the original native lease window
  after the observed EPS source. Neither native permission nor output is granted.
  Recovery publications cannot move that deadline or renew healthy baselines.
  """
  from opendbc.car.honda.stock_aol import qualified
  from opendbc.car import structs
  from openpilot.starpilot.aol.transport_pause import _configured_transport_native, stock_lateral_user_event

  source = getattr(self, 'honda_eps_source_ns', 0)
  previous = self.signature
  first_native_eps = bool(cs.steerFaultTemporary and axis.desiredLateral and
    previous is not None and previous[5] == 'none' and previous[9] and previous[11] and previous[13] and
    0 < previous[8] <= previous[2] <= now_ns <= previous[4] and
    now_ns - previous[8] <= SAFETY_MAX_AGE_NS)
  known_eps = bool(source and self.temporary_eps_event_ns)
  if first_native_eps and (not known_eps or self.lateral_source_ns > source):
    source = previous[8]
    known_eps = False
  event_ns = int(sm.logMonoTime['onroadEvents'])
  fit_eps_join = bool(cp.carFingerprint == CAR.HONDA_FIT and cp.pcmCruise and
    not cs.cruiseState.enabled and known_eps and 0 < source <= now_ns <= source + SAFETY_MAX_AGE_NS)
  active_recovery = bool(known_eps and (cs.steerFaultTemporary or fit_eps_join) and axis.desiredLateral and axis.lateralActive)
  first_recovered_withdrawal = bool(known_eps and cp.carFingerprint == CAR.HONDA_CIVIC_2022 and cp.pcmCruise and not cp.openpilotLongitudinalControl and
    not cs.cruiseState.enabled and not cs.steerFaultTemporary and previous is not None and
    previous[8] == source and now_ns - source <= AXIS_MAX_AGE_NS and previous[9] and previous[11] and previous[13] and
    not axis.desiredLateral and not axis.lateralActive and axis.sequence > previous[1])
  brake_continuation = bool(known_eps and cs.brakePressed and
    event_ns == self.temporary_eps_event_ns == getattr(self, 'honda_eps_brake_event_ns', 0))
  event_successor = bool(known_eps and previous is not None and
    self.temporary_eps_event_ns <= previous[6] <= axis.faultEventMonoTime and
    0 < axis.faultEventMonoTime <= stamp and now_ns - axis.faultEventMonoTime <= AXIS_MAX_AGE_NS)
  if (cp.brand != 'honda' or not qualified(cp, marked_only=True) or
      not latched or self.failed or self.paused or self.pending_event or self.retention_started_ns or
      not self.lateral_only_baseline or not self.lateral_inventory or not self.lateral_baseline_ns or
      not 0 < source <= now_ns or now_ns - source > SAFETY_MAX_AGE_NS or
      not (known_eps or first_native_eps) or previous is None or
      previous[5] != 'none' or previous[10] or previous[12] or
      (previous[9] and not (first_native_eps or active_recovery or fit_eps_join or first_recovered_withdrawal)) or
      (previous[6] != self.temporary_eps_event_ns and not (first_native_eps or event_successor)) or
      not self.session or str(axis.sessionId) != self.session or
      not producer or producer != self.availability_producer or
      str(axis.intentProducerSessionId) != producer or int(axis.intentIntegrityEpoch) != self.availability_epoch or
      previous[14:16] != (producer, self.availability_epoch) or
      not cs.canValid or cs.canTimeout or (cs.steerFaultTemporary and not axis.desiredLateral and not fit_eps_join) or cs.steerFaultPermanent or
      cs.accFaulted or cs.doorOpen or cs.seatbeltUnlatched or cs.vehicleSensorsInvalid or cs.steeringDisengage or
      (cs.brakePressed and not cs.steerFaultTemporary and not brake_continuation) or
      cs.regenBraking or cs.buttonEvents or not cs.cruiseState.available or cs.cruiseState.enabled and not cp.pcmCruise or
      cs.gearShifter not in (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.sport,
                            structs.CarState.GearShifter.low, structs.CarState.GearShifter.brake) or
      str(axis.faultReason) != 'none' or
      str(axis.mode) != ('lateralOnly' if (first_native_eps or active_recovery) and axis.lateralActive else 'off') or
      not axis.nativeAcknowledged or
      (axis.lateralActive and not (first_native_eps or active_recovery)) or axis.longitudinalActive or axis.desiredLongitudinal or
      not source <= axis.sourceCarStateMonoTime <= stamp <= now_ns or
      axis.sourceCarStateMonoTime < previous[8] or stamp < previous[2] or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
      axis.faultEventMonoTime < previous[6] or
      (axis.faultEventMonoTime != self.temporary_eps_event_ns and not (first_native_eps or event_successor)) or
      not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents']):
    return False
  brake_release = bool(known_eps and not cs.brakePressed and
    event_ns == self.temporary_eps_event_ns == getattr(self, 'honda_eps_brake_event_ns', 0))
  stock_user = stock_lateral_user_event(cp) if not cs.cruiseState.enabled else None
  events = tuple(e for e in sm['onroadEvents'] if not _fit_cruise_minimum_event(cp, cs, e) and not (
    e.name == stock_user and e.userDisable and not e.softDisable and not e.immediateDisable) and not (
    (cs.steerFaultTemporary and cs.brakePressed or brake_continuation or brake_release) and
    e.name == log.OnroadEvent.EventName.pedalPressed and e.userDisable and
    not e.softDisable and not e.immediateDisable))
  if (event_ns != axis.faultEventMonoTime or not 0 < event_ns <= stamp or
      now_ns - event_ns > 1_500_000_000 or
      any(e.immediateDisable or e.userDisable or e.softDisable and
          e.name != log.OnroadEvent.EventName.steerTempUnavailable for e in events)):
    return False
  native = _configured_transport_native(sm, cp, self.session, now_ns, allow_restricted_lateral=True)
  retained = bool(native is not None and native.pandaInventory and (native.requestedLateral or known_eps) and
    (not native.lateralAllowed or native.requestedLateral and (known_eps or first_native_eps and axis.lateralActive)) and
    (not first_recovered_withdrawal or native.requestedLateral and not native.lateralAllowed) and
    not native.requestedLongitudinal and not native.longitudinalAllowed and
    native.observedMonoTime >= self.lateral_native_ns and
    self.lateral_inventory == (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)))
  if retained:
    if fit_eps_join and native.requestedLateral and not native.lateralAllowed:
      self.honda_eps_retained_native_ns = native.observedMonoTime
    if first_native_eps and not known_eps:
      self.honda_eps_source_ns = source
    self.temporary_eps_event_ns = event_ns
    if cs.steerFaultTemporary and cs.brakePressed:
      self.honda_eps_brake_event_ns = event_ns
  return retained

