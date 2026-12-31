"""Preserve established Subaru intent; this proof never grants a command."""
from dataclasses import dataclass
from math import isfinite

from opendbc.car import Bus, structs
from opendbc.car.subaru.stock_aol import qualified
from opendbc.car.subaru.values import CAR, FROGGER_ANGLE_SIBLINGS
from openpilot.cereal import log
from openpilot.starpilot.aol.runtime import AXIS_MAX_AGE_NS, SAFETY_MAX_AGE_NS
from openpilot.starpilot.aol.wire import IntentState, SafetyState


@dataclass(frozen=True)
class StoppedIntentProof:
  session: str
  cp: tuple
  epoch: int
  intent: IntentState
  state: object
  native: SafetyState


def stopped_state(cp, state):
  return state.canValid and _stopped_inputs(cp, state)


def _stopped_inputs(cp, state):
  return bool(cp.carFingerprint == CAR.SUBARU_IMPREZA_2020 and qualified(cp, marked_only=True) and
    not state.canTimeout and state.standstill and state.vEgoRaw == 0. and
    isfinite(state.vEgo) and isfinite(state.vEgoRaw) and
    state.gearShifter == structs.CarState.GearShifter.drive and state.cruiseState.available and
    not state.cruiseState.enabled and not state.gasPressed and not state.regenBraking and
    not state.buttonEvents and not state.steerFaultTemporary and not state.steerFaultPermanent and
    not state.accFaulted and not state.doorOpen and not state.seatbeltUnlatched and
    not state.vehicleSensorsInvalid and not state.steeringDisengage)


def native_off(native):
  return bool(native is not None and native.pandaInventory and not any((native.requestedLateral,
    native.lateralAllowed, native.requestedLongitudinal, native.longitudinalAllowed)))


def record_stopped_intent(sd, state, message, now_ns):
  from openpilot.starpilot.aol.transport_pause import _healthy_transport_native, cp_identity
  sd.aol_stopped_intent_proof = None
  axis = message.aolAxisState
  intent = getattr(sd, 'aol_last_intent', None)
  companion = getattr(sd, 'aol_intent_companion', None)
  if (not stopped_state(sd.CP, state) or not getattr(sd, 'aol_ever_active', False) or sd.aol_authority_lost or sd.enabled or sd.active or
      not message.valid or not axis.qualified or str(axis.faultReason) != 'none' or str(axis.mode) != 'off' or
      str(axis.sessionId) != sd.aol_session_id or str(axis.faultSessionId) != sd.aol_session_id or
      axis.observedMonoTime != now_ns or axis.validUntilMonoTime != now_ns + AXIS_MAX_AGE_NS or
      any((axis.desiredLateral, axis.desiredLongitudinal, axis.lateralActive, axis.longitudinalActive)) or
      not axis.nativeAcknowledged or intent is None or not intent.settingsQualified or
      not intent.allowedLatch or not intent.lateralArmed or intent.pauseLongitudinal or
      companion is None or not companion.last_drain_ok or companion.session != intent.producerSessionId or
      axis.intentProducerSessionId != intent.producerSessionId or axis.intentIntegrityEpoch != companion.integrity_epoch or
      not 0 < axis.sourceCarStateMonoTime == intent.carStateLogMonoTime <= now_ns or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS):
    return
  native = _healthy_transport_native(sd.sm, sd.CP, state, sd.aol_session_id, now_ns)
  if native_off(native):
    sd.aol_stopped_intent_proof = StoppedIntentProof(sd.aol_session_id, cp_identity(sd.CP),
      companion.integrity_epoch, intent, state, native)


def retain_stopped_source(sd, state, intent, source_ns, now_ns):
  from openpilot.selfdrive.selfdrived.events import ET
  from openpilot.starpilot.aol.transport_pause import _healthy_transport_native, cp_identity, HOST_SOURCE_AVAILABILITY_EVENTS
  proof = getattr(sd, 'aol_stopped_intent_proof', None)
  companion = getattr(sd, 'aol_intent_companion', None)
  decision = sd.aol_axis_decision
  if (proof is None or not stopped_state(sd.CP, state) or state is not proof.state or intent != proof.intent or
      sd.aol_session_id != proof.session or cp_identity(sd.CP) != proof.cp or not getattr(sd, 'aol_ever_active', False) or
      sd.aol_authority_lost or sd.enabled or sd.active or
      getattr(sd, 'aol_fault_reason', 'none') not in ('none', 'availabilityPause') or
      any((decision.desired_lateral, decision.desired_longitudinal, decision.lateral_active, decision.longitudinal_active)) or
      companion is None or not companion.last_drain_ok or companion.session != proof.intent.producerSessionId or
      companion.integrity_epoch != proof.epoch or not getattr(sd, 'aol_step_intent_drain_ok', True) or
      getattr(sd, 'car_state_queue_invalid', False) or getattr(sd, 'aol_selected_pair_future', False) or
      not sd.sm.all_checks(['modelV2', 'extrinsicsCalibration', 'driverMonitoringState']) or
      sd.sm['extrinsicsCalibration'].calStatus != log.ExtrinsicsCalibration.Status.calibrated or
      sd.sm['driverMonitoringState'].lockout or sd.sm['driverMonitoringState'].alwaysOnLockout or
      sd.sm['driverMonitoringState'].alertLevel == log.DriverMonitoringState.AlertLevel.three or
      source_ns != proof.intent.carStateLogMonoTime or not 0 < source_ns <= now_ns <= proof.intent.validUntilMonoTime or
      not AXIS_MAX_AGE_NS < now_ns - source_ns <= SAFETY_MAX_AGE_NS or
      any(event.userDisable and event.name != log.OnroadEvent.EventName.pcmDisable or event.immediateDisable or
          event.softDisable and event.name not in HOST_SOURCE_AVAILABILITY_EVENTS for event in sd.events.to_msg()) or
      sd.events.contains(ET.ENABLE)):
    return False
  latest = companion.latest
  raw = latest[2] if latest is not None and latest[1] else None
  if (raw is None or raw.producerSessionId != proof.intent.producerSessionId or not raw.settingsQualified or
      not raw.allowedLatch or not raw.lateralArmed or raw.pauseLongitudinal or
      raw.pauseLateral != proof.intent.pauseLateral or not source_ns <= raw.carStateLogMonoTime <= now_ns or
      not 0 < raw.observedMonoTime <= now_ns <= raw.validUntilMonoTime):
    return False
  for stamp, (value, epoch, producer) in companion.raw_projections.items():
    if stamp >= source_ns and (epoch != proof.epoch or producer != proof.intent.producerSessionId or value is None or
        not value.settingsQualified or not value.allowedLatch or not value.lateralArmed or value.pauseLongitudinal or
        value.pauseLateral != proof.intent.pauseLateral):
      return False
  native = _healthy_transport_native(sd.sm, sd.CP, state, proof.session, now_ns)
  return bool(native_off(native) and native.observedMonoTime >= proof.native.observedMonoTime and
    native.pandaSerial == proof.native.pandaSerial and
    tuple(slot.hardwareSerial for slot in native.pandaInventory) == tuple(slot.hardwareSerial for slot in proof.native.pandaInventory))


def retain_stopped_source_feedback(feedback, sm, cp, state, axis, stamp, now_ns, *, latched, producer):
  from openpilot.starpilot.aol.transport_pause import _healthy_transport_native, cp_identity, host_source_availability_only
  previous = feedback.signature
  if (not stopped_state(cp, state) or not latched or feedback.failed or feedback.paused or feedback.pending_event or
      feedback.retention_started_ns or feedback.source_retention_started_ns or not feedback.ever_lateral_active or
      previous is None or not feedback.session or cp_identity(cp) != feedback.cp or
      previous[0] != feedback.session or previous[7] != feedback.session or previous[5] != 'none' or
      any(previous[9:13]) or not previous[13] or not producer or previous[14] != producer or
      not 0 < previous[8] <= previous[2] <= now_ns or not 0 < feedback.healthy_feedback_ns <= now_ns or
      previous[2] - previous[8] > AXIS_MAX_AGE_NS or previous[4] != previous[2] + AXIS_MAX_AGE_NS or
      now_ns - previous[8] > SAFETY_MAX_AGE_NS or
      not sm.seen['aolAxisState'] or not sm.valid['aolAxisState'] or not sm.alive['aolAxisState'] or
      not axis.qualified or str(axis.mode) != 'off' or str(axis.faultReason) != 'availabilityPause' or
      axis.sourceCarStateMonoTime != 0 or any((axis.desiredLateral, axis.desiredLongitudinal,
        axis.lateralActive, axis.longitudinalActive, axis.nativeAcknowledged)) or
      str(axis.sessionId) != feedback.session or str(axis.faultSessionId) != feedback.session or
      axis.intentProducerSessionId != producer or axis.intentIntegrityEpoch != previous[15] or
      axis.sequence <= feedback.sequence or not previous[2] < stamp == axis.observedMonoTime <= now_ns <= axis.validUntilMonoTime or
      axis.validUntilMonoTime - stamp != AXIS_MAX_AGE_NS):
    return False
  event_ns = int(sm.logMonoTime['onroadEvents'])
  events = [e for e in sm['onroadEvents'] if not (e.name == log.OnroadEvent.EventName.pcmDisable and
    e.userDisable and not e.softDisable and not e.immediateDisable)]
  if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      not 0 < event_ns == axis.faultEventMonoTime <= stamp or now_ns - event_ns > 1_500_000_000 or
      not host_source_availability_only(events)):
    return False
  native = _healthy_transport_native(sm, cp, state, feedback.session, now_ns)
  return bool(native_off(native) and native.observedMonoTime >= feedback.healthy_native_ns and
    feedback.healthy_inventory == (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory)))


def retain_paddle_denial(feedback, sm, cp, state, axis, stamp, now_ns, *, latched, producer):
  """Join the gear pause with an early Panda denial of the outgoing LAT request."""
  from openpilot.starpilot.aol.transport_pause import _configured_transport_native
  from openpilot.starpilot.car.subaru.aol import known_paddle_pause

  if cp.carFingerprint != CAR.SUBARU_IMPREZA_2020:
    return False
  pending = feedback.subaru_paddle_denial
  feedback.subaru_paddle_denial = None
  previous = feedback.signature
  paddle = known_paddle_pause(cp, state)
  drive = state.gearShifter == structs.CarState.GearShifter.drive
  epoch = int(axis.intentIntegrityEpoch)
  if (not (paddle or drive) or not latched or feedback.failed or feedback.paused or
      feedback.pending_event or feedback.retention_started_ns or feedback.source_retention_started_ns or
      not feedback.ever_lateral_active or previous is None or not feedback.session or not producer or
      previous[0] != feedback.session or previous[7] != feedback.session or previous[5] != 'none' or
      previous[10] or previous[12] or previous[14:16] != (producer, epoch) or
      axis.intentProducerSessionId != producer or str(axis.sessionId) != feedback.session or
      str(axis.faultReason) != 'none' or axis.desiredLongitudinal or axis.longitudinalActive or
      not 0 < previous[8] <= axis.sourceCarStateMonoTime <= stamp <= now_ns or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
      not state.canValid or state.canTimeout or state.steerFaultTemporary or state.steerFaultPermanent or
      state.accFaulted or state.vehicleSensorsInvalid or state.doorOpen or state.seatbeltUnlatched or
      state.steeringDisengage or state.gasPressed or state.regenBraking or state.buttonEvents or
      not state.cruiseState.available or state.cruiseState.enabled):
    return False
  names = log.OnroadEvent.EventName
  event_ns = int(sm.logMonoTime['onroadEvents'])
  if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or
      any(e.immediateDisable or (e.softDisable or e.noEntry) and e.name != names.wrongGear and
          not (e.name == names.pedalPressed and state.brakePressed and not e.softDisable) or
          e.userDisable and e.name != names.pcmDisable and not (e.name == names.pedalPressed and state.brakePressed)
          for e in sm['onroadEvents'])):
    return False
  native = _configured_transport_native(sm, cp, feedback.session, now_ns, allow_restricted_lateral=True)
  if (native is None or not native.pandaInventory or not native.requestedLateral or native.lateralAllowed or
      native.requestedLongitudinal or native.longitudinalAllowed or
      feedback.healthy_inventory != (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory))):
    return False
  denied_ns = int(native.observedMonoTime)
  if pending is None:
    # The denial and the withdrawal it causes are two publications of one
    # event, stamped ~1 ms apart; either can be consumed first. When the
    # withdrawal was consumed first, the previous signature is the OFF
    # signature of this same pause onset: accept it when the denial is
    # tied to the entry carState it was published from. An established
    # pause's OFF signature is far older than the tie allows.
    withdrawn = (not previous[9] and not previous[11] and previous[13] and
                 abs(previous[2] - denied_ns) <= AXIS_MAX_AGE_NS and
                 abs(denied_ns - previous[8]) <= AXIS_MAX_AGE_NS)
    if (not (previous[9] and previous[11] or withdrawn) or not previous[13] or
        not 0 < previous[8] <= previous[2] <= now_ns <= previous[4] or
        not 0 < feedback.healthy_native_ns < denied_ns <= now_ns):
      return False
  elif pending[:3] != (denied_ns, producer, epoch):
    return False
  confirmed = paddle or bool(pending and pending[3])
  if (not confirmed or pending is not None and not pending[3]) and now_ns - denied_ns > AXIS_MAX_AGE_NS:
    return False
  feedback.subaru_paddle_denial = denied_ns, producer, epoch, confirmed
  return True


def retain_paused_restriction(feedback, sm, cp, state, axis, stamp, now_ns, *, latched, producer):
  """Accepted intent survives coherent OFF, waiting, and active LAT phases."""
  if retain_pending_restriction_recovery(feedback, sm, cp, state, axis, stamp, now_ns, latched=latched, producer=producer):
    return True
  from openpilot.starpilot.aol.transport_pause import _configured_transport_native
  from openpilot.starpilot.car.subaru.aol import known_paddle_pause
  previous = feedback.signature
  paddle = known_paddle_pause(cp, state)
  # Drive can precede the warning by one frame while a new LAT request still has no grant.
  off = feedback.subaru_paddle_off
  exiting = bool(off and state.gearShifter == structs.CarState.GearShifter.drive and
                 0 < off[0] <= now_ns <= off[0] + AXIS_MAX_AGE_NS and off[1] == (producer, int(axis.intentIntegrityEpoch)))
  last_paddle_eps = getattr(feedback, 'subaru_paddle_eps_ns', 0)
  held_off = (0 < last_paddle_eps <= now_ns <= last_paddle_eps + AXIS_MAX_AGE_NS and
              (paddle or state.gearShifter == structs.CarState.GearShifter.drive))
  paddle_eps = ((paddle or exiting) and state.steerFaultTemporary) or held_off
  # An acknowledged request can be withdrawn before the next Panda poll, even
  # when the first grant and EPS warning crossed. Track intent only.
  withdrawal = feedback.subaru_eps_withdrawal
  withdrawing = bool(withdrawal and 0 < withdrawal[0] <= now_ns <= withdrawal[0] + AXIS_MAX_AGE_NS and
                     previous is not None and previous[6] in (feedback.temporary_eps_event_ns, feedback.pending_event) and
                     not axis.desiredLateral and not axis.lateralActive and
                     state.gearShifter == structs.CarState.GearShifter.drive)
  # If events arrived first, the old axis was checked at that join. Only a
  # fresh OFF successor can finish it, never a late copy of the old request.
  prior_check = now_ns
  if (previous is not None and (withdrawing or held_off) and feedback.pending_event and not axis.desiredLateral and not axis.lateralActive and
      axis.faultEventMonoTime == feedback.pending_event == sm.logMonoTime['onroadEvents'] and
      axis.sequence > previous[1] and axis.sourceCarStateMonoTime >= feedback.pending_event and
      previous[6] != feedback.pending_event and previous[13]):
    prior_check = feedback.pending_event
  if paddle_eps and (previous is None or previous[9] or axis.lateralActive or
                     axis.desiredLateral and not (axis.nativeAcknowledged and (exiting or held_off and previous[1] == axis.sequence)) or
                     previous[11] and not (previous[13] and (exiting or held_off))):
    return False
  if (not qualified(cp, marked_only=True) or cp.openpilotLongitudinalControl or
      not latched or feedback.failed or feedback.paused or
      feedback.retention_started_ns or feedback.source_retention_started_ns or
      previous is None or not feedback.session or not producer or
      previous[0] != previous[7] or previous[0] != feedback.session or previous[5] != 'none' or
      previous[10] or previous[12] or previous[9] and not previous[11] or not (previous[13] or held_off or withdrawing) or
      previous[14:16] != (producer, int(axis.intentIntegrityEpoch)) or
      axis.intentProducerSessionId != producer or str(axis.sessionId) != feedback.session or
      str(axis.faultReason) != 'none' or not (axis.nativeAcknowledged or paddle_eps or withdrawing) or
      str(axis.mode) != ('lateralOnly' if axis.lateralActive else 'off') or
      axis.lateralActive and not axis.desiredLateral or axis.desiredLongitudinal or axis.longitudinalActive or
      not 0 < previous[8] <= previous[2] <= prior_check <= previous[4] or prior_check - previous[8] > AXIS_MAX_AGE_NS or
      not previous[8] <= axis.sourceCarStateMonoTime <= stamp <= now_ns or now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
      not (state.steerFaultTemporary or held_off or withdrawing) or state.steerFaultPermanent or not state.canValid or state.canTimeout or
      state.accFaulted or state.doorOpen or state.seatbeltUnlatched or state.vehicleSensorsInvalid or
      state.steeringDisengage or state.buttonEvents or state.regenBraking or
      state.gasPressed and not (paddle_eps or withdrawing or axis.desiredLateral and axis.nativeAcknowledged) or
      (not paddle and state.gearShifter != structs.CarState.GearShifter.drive and
       not (cp.carFingerprint in FROGGER_ANGLE_SIBLINGS | {CAR.SUBARU_LEGACY_2025} and
            state.gearShifter == structs.CarState.GearShifter.manumatic)) or
      not state.cruiseState.available or state.cruiseState.enabled or
      not 0 < feedback.healthy_feedback_ns <= now_ns or not feedback.healthy_inventory):
    return False
  event_ns = int(sm.logMonoTime['onroadEvents'])
  restriction = getattr(feedback, 'temporary_eps_event_ns', 0)
  pending = feedback.pending_event
  matched = axis.faultEventMonoTime == event_ns <= stamp
  joined_event = max(axis.faultEventMonoTime, event_ns)
  paddle_onset = bool((paddle or exiting) and not restriction and not pending and
    0 < min(axis.faultEventMonoTime, event_ns) == previous[6] < joined_event <= now_ns and
    now_ns - joined_event <= AXIS_MAX_AGE_NS)
  joining = paddle_onset or bool(0 < restriction and previous[6] in (restriction, pending) and
    min(axis.faultEventMonoTime, event_ns) in (restriction, pending) and
    restriction < joined_event <= now_ns and now_ns - joined_event <= AXIS_MAX_AGE_NS and
    (not pending or joined_event >= pending))
  if (pending and (not 0 < pending <= now_ns or now_ns - pending > AXIS_MAX_AGE_NS or
      not (joining or matched and event_ns >= pending))):
    return False
  if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or not (matched or joining) or
      any(event.immediateDisable or
          event.softDisable and event.name != log.OnroadEvent.EventName.steerTempUnavailable and
          not (paddle_eps and event.name == log.OnroadEvent.EventName.wrongGear) or
          event.userDisable and not (event.name == log.OnroadEvent.EventName.pcmDisable or
            (state.brakePressed or feedback.subaru_eps_brake_event_ns == event_ns) and
            event.name == log.OnroadEvent.EventName.pedalPressed) for event in sm['onroadEvents'])):
    return False
  native = _configured_transport_native(sm, cp, feedback.session, now_ns, allow_restricted_lateral=True)
  if (native is None or not native.pandaInventory or native.requestedLateral != native.lateralAllowed or
      paddle_eps and not native_off(native) or
      withdrawing and not native_off(native) and native.observedMonoTime != withdrawal[1] or
      axis.lateralActive and not native.lateralAllowed or native.requestedLongitudinal or native.longitudinalAllowed or
      native.observedMonoTime < feedback.healthy_native_ns or
      feedback.healthy_inventory != (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory))):
    return False
  if matched and state.steerFaultTemporary and not paddle_eps and (withdrawing or axis.desiredLateral and axis.nativeAcknowledged):
    feedback.subaru_eps_withdrawal = now_ns, int(native.observedMonoTime) if native.lateralAllowed else 0
  if paddle_eps and state.steerFaultTemporary:
    feedback.subaru_paddle_eps_ns = now_ns
  if paddle_onset:
    feedback.temporary_eps_event_ns = min(axis.faultEventMonoTime, event_ns)
  if matched:
    feedback.pending_event = 0
    feedback.temporary_eps_event_ns = event_ns
    if state.brakePressed:
      feedback.subaru_eps_brake_event_ns = event_ns
  else:
    feedback.pending_event = pending or joined_event
    feedback.awaiting = True
  return True


def retain_pending_restriction_recovery(feedback, sm, cp, state, axis, stamp, now_ns, *, latched, producer):
  """Complete an existing EPS event join after recovery; never renew authority."""
  from openpilot.starpilot.aol.transport_pause import _healthy_transport_native, cp_identity
  from openpilot.starpilot.car.subaru.aol import known_paddle_pause
  paddle = known_paddle_pause(cp, state)
  previous = feedback.signature
  pending, restriction = feedback.pending_event, getattr(feedback, 'temporary_eps_event_ns', 0)
  if (not qualified(cp, marked_only=True) or not cp.pcmCruise or cp.openpilotLongitudinalControl or
      not latched or feedback.failed or feedback.paused or feedback.retention_started_ns or
      feedback.source_retention_started_ns or not 0 < feedback.healthy_feedback_ns <= now_ns or
      previous is None or not feedback.session or cp_identity(cp) != feedback.cp or
      not 0 < restriction < pending <= now_ns or now_ns - pending > AXIS_MAX_AGE_NS or
      previous[0] != previous[7] or previous[0] != feedback.session or previous[5] != 'none' or
      previous[6] not in (restriction, pending) or any(previous[9:13]) or not previous[13] or
      not producer or previous[14:16] != (producer, int(axis.intentIntegrityEpoch)) or
      not 0 < previous[8] <= previous[2] <= now_ns <= previous[4] or now_ns - previous[8] > AXIS_MAX_AGE_NS or
      axis.intentProducerSessionId != producer or str(axis.sessionId) != feedback.session or
      str(axis.faultSessionId) != feedback.session or str(axis.faultReason) != 'none' or
      str(axis.mode) != 'off' or not axis.nativeAcknowledged or
      any((axis.desiredLateral, axis.lateralActive, axis.desiredLongitudinal, axis.longitudinalActive)) or
      not axis.qualified or not sm.seen['aolAxisState'] or not sm.valid['aolAxisState'] or not sm.alive['aolAxisState'] or
      axis.sequence < feedback.sequence or
      not previous[8] <= axis.sourceCarStateMonoTime <= stamp == axis.observedMonoTime <= now_ns <= axis.validUntilMonoTime or
      axis.validUntilMonoTime - stamp != AXIS_MAX_AGE_NS or now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
      state.steerFaultTemporary or state.steerFaultPermanent or not state.canValid or state.canTimeout or
      state.accFaulted or state.doorOpen or state.seatbeltUnlatched or state.vehicleSensorsInvalid or
      state.steeringDisengage or state.buttonEvents or state.regenBraking or
      (not paddle and state.gearShifter != structs.CarState.GearShifter.drive and
       not (cp.carFingerprint in FROGGER_ANGLE_SIBLINGS | {CAR.SUBARU_LEGACY_2025} and
            state.gearShifter == structs.CarState.GearShifter.manumatic)) or
      not state.cruiseState.available or state.cruiseState.enabled):
    return False
  event_ns = int(sm.logMonoTime['onroadEvents'])
  names = log.OnroadEvent.EventName
  temporary = (names.steerTempUnavailable, names.steerTempUnavailableSilent)
  soft_allowed = (temporary[0], names.wrongGear) if paddle else (temporary[0],)
  allowed = (temporary[1], *soft_allowed, names.pcmDisable, names.gasPressedOverride, names.steerOverride, names.pedalPressed)
  if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      axis.faultEventMonoTime not in (restriction, pending) or event_ns not in (restriction, pending) or
      max(axis.faultEventMonoTime, event_ns) != pending or event_ns > stamp or
      not any(event.name in temporary for event in sm['onroadEvents']) or
      any(event.name not in allowed or event.immediateDisable or event.softDisable and event.name not in soft_allowed or
          event.userDisable and not (event.name == log.OnroadEvent.EventName.pcmDisable or
            (state.brakePressed or feedback.subaru_eps_brake_event_ns in (restriction, pending)) and
            event.name == log.OnroadEvent.EventName.pedalPressed) for event in sm['onroadEvents'])):
    return False
  native = _healthy_transport_native(sm, cp, state, feedback.session, now_ns)
  if (native is None or not native.pandaInventory or native.requestedLateral != native.lateralAllowed or paddle and not native_off(native) or
      native.requestedLongitudinal or native.longitudinalAllowed or native.observedMonoTime < feedback.healthy_native_ns or
      feedback.healthy_inventory != (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory))):
    return False
  feedback.pending_event = feedback.temporary_eps_event_ns = 0
  return True


@dataclass
class StoppedCanPause:
  stamp: int
  session: str
  producer: str
  inventory: tuple
  counter: int
  native_ns: int
  last_invalid: int = 0
  saw_error: bool = False
  recovered: bool = False


def _waiting_for_stopped_poll(sm, cp, prior, axis, now_ns):
  # Card can run just before the replacement OFF poll. Keep only the paused indication.
  if (prior is None or not prior.recovered or not prior.saw_error or
      not sm.seen['aolSafetyWire'] or not sm.valid['aolSafetyWire'] or not sm.alive['aolSafetyWire'] or
      sm.logMonoTime['aolSafetyWire'] != prior.native_ns or
      not 0 < now_ns - (prior.native_ns + SAFETY_MAX_AGE_NS) <= AXIS_MAX_AGE_NS or
      not sm.valid['aolAxisState'] or str(axis.mode) != 'off' or str(axis.faultReason) != 'none' or
      not axis.nativeAcknowledged or axis.sourceCarStateMonoTime <= prior.last_invalid or
      axis.faultEventMonoTime != sm.logMonoTime['onroadEvents'] or
      not sm.seen['pandaStates'] or not sm.valid['pandaStates'] or not sm.alive['pandaStates'] or
      not prior.native_ns < sm.logMonoTime['pandaStates'] <= now_ns or
      now_ns - sm.logMonoTime['pandaStates'] > SAFETY_MAX_AGE_NS or len(sm['pandaStates']) != 1):
    return False
  panda = sm['pandaStates'][0]
  config = cp.safetyConfigs[0]
  return bool(panda.safetyModel == config.safetyModel and panda.safetyParam == config.safetyParam and
              panda.alternativeExperience == cp.alternativeExperience and not panda.controlsAllowed and
              not panda.safetyRxChecksInvalid and not panda.heartbeatLost and not panda.faults)


def observe_stopped_can(card, state, now_ns, *, fault_active, veto):
  """Remember only prior driver intent. CAN errors still revoke the latch and all authority."""
  from openpilot.starpilot.aol.transport_pause import _configured_transport_native
  intent, sm, cp = card.aol_card_intent, card.sm, card.CP
  prior = getattr(intent, '_stopped_can', None)
  intent._stopped_can = None
  if (veto or not state.brakePressed or not _stopped_inputs(cp, state) or
      cp.safetyConfigs[0].safetyParam not in (4096, 4104) or not intent.settings.enabled or intent.pause_lateral or intent.pause_longitudinal or
      intent._calibration_inhibit or intent._calibration_rearm_required):
    return
  feedback = card.aol_transport_feedback
  axis = sm['aolAxisState']
  session, producer = str(axis.sessionId), card.slc_producer_session
  event_ns = int(sm.logMonoTime['onroadEvents'])
  if (not session or not producer or not axis.qualified or str(axis.faultSessionId) != session or
      not sm.seen['aolAxisState'] or not sm.alive['aolAxisState'] or
      not 0 < sm.logMonoTime['aolAxisState'] == axis.observedMonoTime <= now_ns <= axis.validUntilMonoTime or
      axis.validUntilMonoTime - axis.observedMonoTime != AXIS_MAX_AGE_NS or
      any((axis.desiredLateral, axis.desiredLongitudinal, axis.lateralActive, axis.longitudinalActive)) or
      not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000):
    return
  names = log.OnroadEvent.EventName
  events = {e.name.raw for e in sm['onroadEvents']} - {names.preEnableStandstill, names.pcmDisable}
  if (events - {names.canError, names.commIssue, names.locationdTemporaryError} or
      any(e.enable or e.immediateDisable and e.name != names.canError or e.userDisable and e.name != names.pcmDisable
          for e in sm['onroadEvents'])):
    return
  native = _configured_transport_native(sm, cp, session, now_ns)
  if native_off(native):
    inventory = native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory)
  elif (native is None and not events and state.canValid and not intent.allowed_latch and
        not fault_active and not intent._fault_inhibit and _waiting_for_stopped_poll(sm, cp, prior, axis, now_ns)):
    inventory = prior.inventory
  else:
    return
  pt = card.CI.can_parsers[Bus.pt]
  samples = pt.vl_all['CruiseControl']
  counter = int(pt.vl['CruiseControl']['COUNTER'])
  reason = str(axis.faultReason)
  healthy = (native is not None and state.canValid and not events and not fault_active and not intent._fault_inhibit and
             not feedback.failed and feedback.healthy_feedback_ns == now_ns and feedback.session == session and
             feedback.healthy_inventory == inventory and sm.valid['aolAxisState'] and reason == 'none' and
             axis.nativeAcknowledged and str(axis.mode) == 'off' and axis.intentProducerSessionId == producer and
             axis.faultEventMonoTime == event_ns and 0 < axis.sourceCarStateMonoTime <= axis.observedMonoTime and
             now_ns - axis.sourceCarStateMonoTime <= AXIS_MAX_AGE_NS)
  if intent.allowed_latch:
    if healthy and feedback.ever_lateral_active:
      intent._stopped_can = StoppedCanPause(now_ns, session, producer, inventory, counter, native.observedMonoTime)
    return
  if (prior is None or (session, producer, inventory) != (prior.session, prior.producer, prior.inventory) or
      not 0 < now_ns - prior.stamp <= 2 * SAFETY_MAX_AGE_NS or
      reason not in ('none', 'critical', 'availabilityPause') or
      (axis.intentProducerSessionId != producer and (reason != 'critical' or axis.intentProducerSessionId)) or
      (reason != 'critical' and not sm.valid['aolAxisState']) or
      not all(samples['Cruise_On']) or any(samples['Cruise_Activated'])):
    return
  if native is not None:
    if native.observedMonoTime < prior.native_ns:
      return
    prior.native_ns = native.observedMonoTime
  # Never infer a continuous MAIN signal across missing cruise frames.
  for value in samples['COUNTER']:
    if value != (prior.counter + 1) % 16:
      return
    prior.counter = int(value)
  # At most one lease for CAN loss, then one for a fresh, acknowledged OFF poll.
  if not state.canValid:
    if prior.recovered or now_ns - prior.stamp > SAFETY_MAX_AGE_NS:
      return
    prior.last_invalid = now_ns
  elif not prior.last_invalid or now_ns - prior.last_invalid > SAFETY_MAX_AGE_NS:
    return
  elif not prior.recovered:
    prior.recovered = True
  if names.canError in events and event_ns > prior.stamp:
    prior.saw_error = True
  if reason == 'critical' and (names.canError not in events or axis.faultEventMonoTime != event_ns):
    return
  if (healthy and prior.saw_error and event_ns > prior.last_invalid and axis.sourceCarStateMonoTime > prior.last_invalid and
      native.observedMonoTime > prior.last_invalid and prior.last_invalid < pt.ts_nanos['CruiseControl']['Cruise_On'] <= now_ns):
    intent.allowed_latch = True
    return
  intent._stopped_can = prior
