"""Reason-qualified intent retention; this module never grants an axis."""
from openpilot.cereal import log
from openpilot.starpilot.aol.transport_pause_conditions import (
  AVAILABILITY_EVENTS as AVAILABILITY_EVENTS, HOST_SOURCE_AVAILABILITY_EVENTS as HOST_SOURCE_AVAILABILITY_EVENTS,
  availability_only as availability_only, forward_gear_allowed, host_source_availability_only, stock_lateral_off,
  subaru_stop_drive_gear,
)
from openpilot.starpilot.aol.transport_pause_session import (
  AvailabilityPause as AvailabilityPause, TransportPause as TransportPause, cp_identity as cp_identity,
)
from openpilot.starpilot.aol.transport_lag import temporary_lag_intent_current
from openpilot.starpilot.aol.transport_pause_native import bolt_brake_health_precedes_grant, configured_transport_native, newer_combined_intent_native
from openpilot.starpilot.aol.panda_faults import blocking_fault_list
from openpilot.starpilot.aol.runtime import AXIS_MAX_AGE_NS, SAFETY_MAX_AGE_NS, current_native, native_inventory_matches_cp
from openpilot.starpilot.aol.wire import SafetyState, decode_intent as decode_intent
from opendbc.car.mazda.stock_aol import GEN2_CARS as MAZDA_GEN2_CARS


def _configured_transport_native(sm, cp, session, now_ns, native=None, *, require_longitudinal=True, allow_restricted_lateral=False):
  return configured_transport_native(sm, cp, session, now_ns, native, require_longitudinal=require_longitudinal,
                                     allow_restricted_lateral=allow_restricted_lateral, native_provider=current_native,
                                     inventory_matches_cp=native_inventory_matches_cp)



def _mazda_combined_stopped(cp, cs):
  """GEN2 with openpilot longitudinal, stopped in Drive: panda's vehicle_moving gate withholds lateral."""
  from opendbc.car.mazda.stock_aol import gen2_qualified
  from opendbc.car.structs import car
  try:
    return bool(cs.standstill and cs.canValid and not cs.canTimeout and
      cs.gearShifter == car.CarState.GearShifter.drive and
      cp.brand == 'mazda' and cp.openpilotLongitudinalControl and gen2_qualified(cp, marked_only=True))
  except (AttributeError, TypeError, ValueError):
    return False


def _healthy_transport_native(sm, cp, cs, session, now_ns, native=None, *, require_longitudinal=True):
  try:
    if not cs.canValid or cs.canTimeout or cs.steerFaultTemporary or cs.steerFaultPermanent:
      return None
    return _configured_transport_native(sm, cp, session, now_ns, native,
      require_longitudinal=require_longitudinal)
  except (AttributeError, KeyError, IndexError, TypeError, ValueError):
    return None


def _newer_combined_intent_native(sm, cp, cs, axis, now_ns):
  return newer_combined_intent_native(sm, cp, cs, axis, now_ns, healthy_native=_healthy_transport_native)

def independent_lateral_health(sm, cp, cs, session, now_ns):
  native = _healthy_transport_native(sm, cp, cs, session, now_ns, require_longitudinal=False)
  return native if native is not None and native.requestedLateral and native.lateralAllowed else None


def healthy_transport(sm, cp, cs, session, now_ns, native=None):
  return _healthy_transport_native(sm, cp, cs, session, now_ns, native) is not None


def stock_lateral_user_event(cp):
  if not cp.pcmCruise:
    return None
  if cp.brand == 'honda':
    from opendbc.car.honda.stock_aol import qualified
    return log.OnroadEvent.EventName.cruiseDisabled if qualified(cp, marked_only=True) else None
  return log.OnroadEvent.EventName.pcmDisable


class TransportPauseFeedback:
  """Card accepts pause provenance only after a healthy same-session baseline."""
  def __init__(self, cp):
    self.cp = cp_identity(cp)
    # Last observation at which a Mazda temporary restriction held (see
    # opendbc.car.mazda.stock_aol.RESTRICTION_RELEASE_GRACE_NS).
    self.mazda_restricted_ns = 0
    # Last observation at which a GEN2 car with openpilot longitudinal was stopped in
    # Drive (see _mazda_restricted_lateral_current: combined stops).
    self.mazda_stopped_ns = 0
    # Last observation at which a combined stop was retained. A panda sample taken before
    # it may still show longitudinal requested after the driver cancels cruise at the stop.
    self.mazda_combined_ns = 0
    # Session anchors from the last healthy observation, active lateral or not (see
    # _mazda_restricted_lateral_current).
    self.mazda_inventory = None
    self.mazda_producer = ''
    self.mazda_epoch = None
    self.session = ''
    self.sequence = 0
    self.subaru_paddle_denial = None
    self.subaru_paddle_eps_ns = 0
    self.signature = None
    self.paused = False
    self.qualified = False
    self.pending_event = 0
    self.awaiting = False
    self.failed = False
    self.lateral_baseline_ns = 0
    self.ever_lateral_active = False
    self.lag_withdrawal_ns = 0
    self.cold_main_wait_ns = 0
    self.cold_main_source_ns = 0
    self.cold_main_sparse_waiting = False
    self.ccnc_main_off_source_ns = 0
    self.cold_park_waiting = False
    self.lateral_only_baseline = False
    self.temporary_eps_gas_override = False
    self.subaru_braked_main = None
    self.subaru_lateral_grant_ns = 0
    self.subaru_main_retained_native_ns = 0
    self.volkswagen_reverse_retained_native_ns = 0
    self.honda_eps_retained_native_ns = 0
    self.mazda_restriction_native_ns = 0
    self.fit_eps_intent = self.fit_eps_grant = None
    self.subaru_eps_brake_event_ns = 0
    self.hkg_eps_join_until_ns = 0
    self.lateral_source_ns = 0
    self.lateral_inventory = None
    self.lateral_native_ns = 0
    self.longitudinal_cancel_ns = 0
    self.last_cancel_source_ns = 0
    self.honda_brake_ns = 0
    self.volkswagen_brake_event = None
    self.ford_cancel = None
    self.honda_cancel_ns = 0
    self.gm_withdrawal_ns = 0
    self.retention_qualified = False
    self.retention_pending = False
    self.retention_event_ns = 0
    self.retention_started_ns = 0
    self.retention_verified = False
    self.availability_producer = ''
    self.availability_epoch = None
    self.source_retention_started_ns = 0
    self.ordinary_warning_retained = False
    self.ordinary_warning_qualified = False
    self.ordinary_warning_pending_baseline = None
    self.healthy_feedback_ns = 0
    self.healthy_native_ns = 0
    self.healthy_inventory = None

  def _same_validated_ford_first_source(self, axis, now_ns):
    """Join the first native grant to an already validated, still-leased axis.

    This retains intent only. It does not admit a new source, renew a lease,
    or change any source/axis/native check used to transmit controls.
    """
    p = self.signature
    if not p or self.ever_lateral_active or self.lateral_native_ns:
      return False
    signature = (str(axis.sessionId), int(axis.sequence), int(axis.observedMonoTime), int(axis.observedMonoTime),
      int(axis.validUntilMonoTime), str(axis.faultReason), int(axis.faultEventMonoTime), str(axis.faultSessionId),
      int(axis.sourceCarStateMonoTime), bool(axis.lateralActive), bool(axis.longitudinalActive),
      bool(axis.desiredLateral), bool(axis.desiredLongitudinal), bool(axis.nativeAcknowledged),
      str(axis.intentProducerSessionId), int(axis.intentIntegrityEpoch))
    return bool(p == signature and
      0 < axis.sourceCarStateMonoTime <= axis.observedMonoTime <= self.healthy_feedback_ns < now_ns <= axis.validUntilMonoTime and
      self.healthy_feedback_ns - axis.sourceCarStateMonoTime <= AXIS_MAX_AGE_NS and
      axis.validUntilMonoTime == axis.observedMonoTime + AXIS_MAX_AGE_NS and
      now_ns - self.healthy_feedback_ns <= AXIS_MAX_AGE_NS)

  def _first_ford_gas_lateral_grant(self, sm, cp, cs, axis, now_ns, *, latched, producer):
    from opendbc.car import structs
    from openpilot.starpilot.car.ford.aol import qualified as ford_qualified
    first_long = ford_qualified(cp, marked_only=True) and cp.openpilotLongitudinalControl
    pending_ack = str(axis.mode) == 'off' and not axis.lateralActive
    if (not first_long or not latched or self.failed or self.paused or
      self.pending_event or self.retention_started_ns or self.source_retention_started_ns or
      not self.session or str(axis.sessionId) != self.session or
      not producer or str(axis.intentProducerSessionId) != producer or int(axis.intentIntegrityEpoch) < 0 or
      self.signature is None or self.signature[14:16] != (producer, int(axis.intentIntegrityEpoch)) or
      str(axis.faultReason) != 'none' or not (pending_ack or str(axis.mode) == 'lateralOnly' and axis.lateralActive) or
      not axis.nativeAcknowledged or not axis.desiredLateral or not axis.desiredLongitudinal or axis.longitudinalActive or
      not 0 < axis.sourceCarStateMonoTime <= axis.observedMonoTime <= now_ns <= axis.validUntilMonoTime or
      (now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS and
        (cs.buttonEvents or not self._same_validated_ford_first_source(axis, now_ns))) or
      not cs.gasPressed or cs.brakePressed or cs.regenBraking or not cs.cruiseState.available or
      not cs.cruiseState.enabled or not cs.canValid or cs.canTimeout or cs.steerFaultTemporary or
      cs.steerFaultPermanent or cs.accFaulted or cs.vehicleSensorsInvalid or cs.steeringDisengage or
      cs.doorOpen or cs.seatbeltUnlatched or cs.gearShifter not in
        (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.sport, structs.CarState.GearShifter.low) or
      not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      not 0 < int(sm.logMonoTime['onroadEvents']) <= now_ns or
      now_ns - int(sm.logMonoTime['onroadEvents']) > 1_500_000_000 or
      any(event.immediateDisable or event.softDisable or event.userDisable for event in sm['onroadEvents'])):
      return None
    native = independent_lateral_health(sm, cp, cs, self.session, now_ns)
    if (native is None or native.observedMonoTime < max(self.healthy_native_ns, self.lateral_native_ns) or
        (now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS and native.observedMonoTime <= self.healthy_native_ns) or
        not native.pandaInventory or not native.requestedLongitudinal or native.longitudinalAllowed or
        self.healthy_inventory != (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory))):
      return None
    return native

  def _native_long_withdrawal_lateral_current(self, sm, cp, cs, axis, now_ns, *, latched, producer):
    from openpilot.starpilot.nostalgia import physical_cancel
    from openpilot.starpilot.car.gm.aol import native_accepts_cp
    from openpilot.starpilot.car.hyundai.aol import early_native_long_withdrawal_supported, classic_brake_withdrawal, raw_longitudinal_withdrawal
    gm = cp.brand == 'gm' and native_accepts_cp(cp, int(cp.safetyConfigs[0].safetyModel.raw), int(cp.safetyConfigs[0].safetyParam))
    from openpilot.starpilot.car.hyundai.aol import qualified_ccnc_long_aol as ev9_qualified
    from opendbc.car import structs
    ev9 = cp.brand == 'hyundai' and ev9_qualified(cp, marked_only=True)
    from openpilot.starpilot.car.ford.aol import qualified as ford_qualified
    ford_withdrawal = bool(cp.brand == 'ford' and ford_qualified(cp, marked_only=True) and cp.openpilotLongitudinalControl and
      (cs.brakePressed or not cs.cruiseState.enabled or physical_cancel(cs, cp) or
       not axis.desiredLongitudinal and not axis.longitudinalActive) and not cs.regenBraking and
      cs.cruiseState.available and not cs.doorOpen and not cs.seatbeltUnlatched and
      not cs.vehicleSensorsInvalid and cs.gearShifter == structs.CarState.GearShifter.drive)
    ford_long = bool(ford_qualified(cp, marked_only=True) and cp.openpilotLongitudinalControl)
    from opendbc.car.volkswagen.long_aol import qualified as volkswagen_long_qualified
    cancel_event_ns = int(sm.logMonoTime['onroadEvents'])
    volkswagen_cancel = bool(0 < cancel_event_ns <= now_ns and now_ns - cancel_event_ns <= AXIS_MAX_AGE_NS and
      any(event.name == log.OnroadEvent.EventName.buttonCancel and event.userDisable for event in sm['onroadEvents']))
    volkswagen_long = volkswagen_long_qualified(cp, marked_only=True)
    volkswagen_brake_context = bool(volkswagen_long and not cs.gasPressed and
      not cs.regenBraking and not cs.doorOpen and not cs.seatbeltUnlatched and not cs.vehicleSensorsInvalid and
      cs.gearShifter in (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.sport,
                        structs.CarState.GearShifter.eco, structs.CarState.GearShifter.manumatic))
    volkswagen_brake = volkswagen_brake_context and cs.brakePressed
    volkswagen_withdrawal = bool(volkswagen_long and cs.cruiseState.available and
      (volkswagen_brake or physical_cancel(cs, cp) or volkswagen_cancel or
       0 < self.longitudinal_cancel_ns <= now_ns <= self.longitudinal_cancel_ns + SAFETY_MAX_AGE_NS or
       not axis.desiredLongitudinal and not axis.longitudinalActive))
    early_long = gm or cp.brand == 'hyundai' and early_native_long_withdrawal_supported(cp) or ev9 or ford_withdrawal or ford_long or volkswagen_withdrawal
    from openpilot.starpilot.car.gm.aol import f1_conventional_lateral_owner, gm_physical_pedal_withdrawal
    gm_pedal = gm_physical_pedal_withdrawal(cp, cs) and not f1_conventional_lateral_owner(cp)
    classic_brake = classic_brake_withdrawal(cp, cs)
    event_ns = int(sm.logMonoTime['onroadEvents'])
    main_off_recovery = bool(0 < event_ns <= self.ccnc_main_off_source_ns <= now_ns and
      now_ns - self.ccnc_main_off_source_ns <= AXIS_MAX_AGE_NS)
    ev9_main_off = bool(ev9 and (not cs.cruiseState.available or main_off_recovery) and
      not cs.brakePressed and not cs.gasPressed and not cs.doorOpen and not cs.seatbeltUnlatched and
      cs.gearShifter in (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.sport,
                        structs.CarState.GearShifter.low, structs.CarState.GearShifter.brake))
    brake_event = self.volkswagen_brake_event
    released_volkswagen_brake = bool(volkswagen_withdrawal and volkswagen_brake_context and not cs.brakePressed and brake_event is not None and
      brake_event[1:] == (event_ns, self.session, producer, self.availability_epoch) and
      0 <= now_ns - brake_event[0] <= AXIS_MAX_AGE_NS)
    if (not latched or self.failed or self.paused or self.pending_event or self.retention_started_ns or
      not self.session or str(axis.sessionId) != self.session or
      not producer or producer != self.availability_producer or
      str(getattr(axis, 'intentProducerSessionId', '')) != producer or
      int(getattr(axis, 'intentIntegrityEpoch', 0)) != self.availability_epoch or
      not self.lateral_inventory or not self.lateral_baseline_ns or
      str(axis.faultReason) != 'none' or not early_long and str(axis.mode) != 'lateralOnly' or not axis.nativeAcknowledged or
      not axis.desiredLateral or not axis.lateralActive or axis.longitudinalActive and not early_long or
      not 0 < self.lateral_source_ns <= axis.sourceCarStateMonoTime <= axis.observedMonoTime <= now_ns or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
      not cs.canValid or cs.canTimeout or cs.steerFaultTemporary or cs.steerFaultPermanent or cs.accFaulted or
      cs.steeringDisengage or physical_cancel(cs, cp) and not (ford_withdrawal or volkswagen_withdrawal) or
      not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      not 0 < int(sm.logMonoTime['onroadEvents']) <= now_ns or
      now_ns - int(sm.logMonoTime['onroadEvents']) > 1_500_000_000 or
      any(event.immediateDisable or event.softDisable or
          event.userDisable and not (ev9_main_off and event.name == log.OnroadEvent.EventName.wrongCarMode or
            (gm_pedal or classic_brake or volkswagen_brake and volkswagen_withdrawal or released_volkswagen_brake) and
            event.name == log.OnroadEvent.EventName.pedalPressed or
            volkswagen_withdrawal and event.name in (log.OnroadEvent.EventName.buttonCancel, log.OnroadEvent.EventName.pcmDisable) or
            ford_withdrawal and event.name in (log.OnroadEvent.EventName.pedalPressed, log.OnroadEvent.EventName.pcmDisable,
              log.OnroadEvent.EventName.buttonCancel)) for event in sm['onroadEvents'])):
      return None
    native = independent_lateral_health(sm, cp, cs, self.session, now_ns)
    ford_cancel_event = bool(ford_withdrawal and 0 < event_ns <= now_ns and (now_ns - event_ns <= AXIS_MAX_AGE_NS or
      native is not None and native.observedMonoTime < event_ns == axis.faultEventMonoTime <= axis.observedMonoTime) and
      any(event.userDisable and event.name in (log.OnroadEvent.EventName.buttonCancel,
        log.OnroadEvent.EventName.pcmDisable) for event in sm['onroadEvents']))
    physical_ford_cancel = self.ford_cancel
    ford_cancel_receipt = bool(physical_ford_cancel is not None and
      physical_ford_cancel[1:] == (self.session, producer, int(axis.intentIntegrityEpoch)) and
      0 < physical_ford_cancel[0] <= axis.sourceCarStateMonoTime <= now_ns <= physical_ford_cancel[0] + SAFETY_MAX_AGE_NS)
    ford_cancel_health = bool(ford_withdrawal and not cs.cruiseState.enabled and
      not axis.desiredLongitudinal and not axis.longitudinalActive and
      (ford_cancel_event or ford_cancel_receipt) and
      0 < int(sm.logMonoTime['pandaStates']) <= now_ns and
      now_ns - int(sm.logMonoTime['pandaStates']) <= SAFETY_MAX_AGE_NS)
    brake_health = bool(((ford_withdrawal or classic_brake) and cs.brakePressed or volkswagen_withdrawal or
      ford_cancel_health) and (not cs.gasPressed or volkswagen_withdrawal) and
      native is not None and native.sourcePandaStatesMonoTime > 0 and
      native.sourcePandaStatesMonoTime < int(sm.logMonoTime['pandaStates']) and
      all(not slot.controlsAllowed for slot, config in zip(sm['pandaStates'], cp.safetyConfigs, strict=True)
          if str(config.safetyModel) not in ('silent', 'noOutput')))
    vw_brake_lateral_only = bool((volkswagen_brake and volkswagen_withdrawal or released_volkswagen_brake) and
      not axis.desiredLongitudinal and not axis.longitudinalActive and native is not None and not native.longitudinalAllowed)
    if (native is None or not native.pandaInventory or not (native.requestedLongitudinal or vw_brake_lateral_only) or
        native.observedMonoTime < self.lateral_native_ns or
        (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory)) != self.lateral_inventory):
      return None
    owners = [index for index, config in enumerate(cp.safetyConfigs) if str(config.safetyModel) not in ('silent', 'noOutput')]
    if not (len(owners) == 1 and (early_long or not native.pandaInventory[owners[0]].controlsAllowed and
      not sm['pandaStates'][owners[0]].controlsAllowed)):
      return None
    if native.longitudinalAllowed and not (brake_health or raw_longitudinal_withdrawal(
        cp, cs, sm, native, session=self.session, now_ns=now_ns)):
      if not (gm and bolt_brake_health_precedes_grant(sm, cp, cs, native, owners[0], now_ns,
                                                     self.lateral_native_ns, self.healthy_feedback_ns)):
        return None
    if volkswagen_brake and volkswagen_withdrawal and not axis.desiredLongitudinal and not axis.longitudinalActive and any(
        event.name == log.OnroadEvent.EventName.pedalPressed and event.userDisable for event in sm['onroadEvents']):
      self.volkswagen_brake_event = (now_ns, event_ns, self.session, producer, self.availability_epoch)
    return native

  def _ordinary_warning_intent_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer):
    from opendbc.car.hyundai.classic_scc_aol import qualified as stock_classic_qualified
    from openpilot.starpilot.aol.vehicle import policy_for
    from openpilot.starpilot.nostalgia import physical_cancel

    pending_baseline = self.ordinary_warning_pending_baseline
    pending = bool(pending_baseline is not None and self.pending_event)
    if (not latched or self.failed or self.paused or self.pending_event and not pending or self.retention_started_ns or
      not self.session or not self.lateral_baseline_ns or not self.lateral_inventory or
      not (policy := policy_for(cp)).intent_supported or
      policy.cruise_main_required and not cs.cruiseState.available or
      str(axis.sessionId) != self.session or
      not producer or producer != self.availability_producer or axis.intentProducerSessionId != producer or
      axis.intentIntegrityEpoch != self.availability_epoch or
      not cs.canValid or cs.canTimeout or cs.steerFaultPermanent or cs.accFaulted or cs.doorOpen or
      cs.steeringDisengage or
      not forward_gear_allowed(cp, cs.gearShifter) or
      not 0 < self.lateral_source_ns <= axis.sourceCarStateMonoTime <= stamp <= now_ns or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
      str(axis.faultReason) not in ('none', 'availabilityPause') or
      not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents']):
      return False
    event_ns = int(sm.logMonoTime['onroadEvents'])
    events = sm['onroadEvents']
    if (not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or
        any(event.immediateDisable for event in events)):
      return False
    warning = any(event.softDisable for event in events)
    recovering = bool(getattr(self, 'ordinary_warning_retained', False) and not warning)
    stock_user = stock_lateral_user_event(cp)
    pedal = any(event.name == log.OnroadEvent.EventName.pedalPressed and event.userDisable for event in events)
    brake_proof = getattr(self, 'ordinary_brake_proof', None)
    released_brake = bool(self.ordinary_warning_retained and not cs.brakePressed and not cs.regenBraking and
      brake_proof is not None and brake_proof[0] == event_ns and
      brake_proof[2:] == (self.session, producer, self.availability_epoch) and now_ns <= brake_proof[1])
    stock_main_off = bool(self.lateral_only_baseline and cp.brand == 'hyundai' and not policy.cruise_main_required and
      (warning or recovering or pending) and not cs.cruiseState.available and not cs.cruiseState.enabled and
      not cs.brakePressed and not cs.regenBraking and not cs.buttonEvents and
      not axis.desiredLongitudinal and not axis.longitudinalActive and
      all(not event.softDisable or event.name == log.OnroadEvent.EventName.selfdrivedLagging for event in events) and
      stock_classic_qualified(cp, marked_only=True))
    if any(event.userDisable and event.name != stock_user and not (
        event.name == log.OnroadEvent.EventName.wrongCarMode and stock_main_off and not event.softDisable or
        event.name == log.OnroadEvent.EventName.pedalPressed and (cs.brakePressed or cs.regenBraking or released_brake) or
        event.name == log.OnroadEvent.EventName.buttonCancel and (physical_cancel(cs, cp) or
          cp.brand == 'gm' and 0 < self.gm_withdrawal_ns == event_ns <= now_ns and
          now_ns - event_ns <= SAFETY_MAX_AGE_NS)) for event in events):
      return False
    prior = pending_baseline if pending else self.signature
    repeated_join = bool(warning and self.ordinary_warning_retained and prior is not None and
      prior[5] == 'availabilityPause' and not any((prior[9], prior[10], prior[12])) and
      prior[14:16] == (producer, self.availability_epoch) and
      str(axis.faultReason) == 'availabilityPause' and not axis.lateralActive and
      not axis.longitudinalActive and not axis.desiredLongitudinal and
      (axis.desiredLateral, axis.nativeAcknowledged) == (prior[11], prior[13]) and
      0 < axis.faultEventMonoTime <= stamp and
      0 < prior[6] == min(axis.faultEventMonoTime, event_ns) < max(axis.faultEventMonoTime, event_ns) <= now_ns and
      now_ns - max(axis.faultEventMonoTime, event_ns) <= AXIS_MAX_AGE_NS)
    if pending and (not 0 < self.pending_event <= now_ns or
        now_ns - self.pending_event > AXIS_MAX_AGE_NS or
        (max(axis.faultEventMonoTime, event_ns) != self.pending_event if repeated_join else
         axis.faultEventMonoTime != self.pending_event)):
      return False
    axis_first = bool(str(axis.faultReason) == 'availabilityPause' and
      not (axis.lateralActive or axis.longitudinalActive or axis.desiredLateral or axis.desiredLongitudinal or axis.nativeAcknowledged) and
      prior is not None and prior[5] == 'none' and prior[11] and prior[13] and
      (prior[9] or self.ordinary_warning_retained and not prior[10] and not prior[12]) and
      prior[14:16] == (producer, self.availability_epoch) and
      0 < prior[8] <= now_ns and (pending or now_ns <= prior[4] and now_ns - prior[8] <= AXIS_MAX_AGE_NS) and
      event_ns < axis.faultEventMonoTime <= stamp and now_ns - axis.faultEventMonoTime <= AXIS_MAX_AGE_NS)
    if not warning and not recovering and not axis_first:
      return False
    active_join = bool(warning and prior is not None and str(axis.faultReason) == 'none' and
      axis.lateralActive and axis.desiredLateral and axis.nativeAcknowledged and
      prior[9] and prior[11] and prior[13] and prior[14:16] == (producer, self.availability_epoch) and
      0 < prior[8] <= now_ns <= prior[4] and now_ns - prior[8] <= AXIS_MAX_AGE_NS and
      0 < axis.faultEventMonoTime < event_ns and now_ns - event_ns <= AXIS_MAX_AGE_NS)
    recovery_join = bool(warning and self.ordinary_warning_retained and not pending and prior is not None and
      prior[5] == 'none' and not any((prior[9], prior[10], prior[12])) and prior[11] and prior[13] and
      prior[14:16] == (producer, self.availability_epoch) and str(axis.faultReason) == 'none' and
      str(axis.mode) == 'off' and not axis.lateralActive and not axis.longitudinalActive and
      axis.desiredLateral and not axis.desiredLongitudinal and axis.nativeAcknowledged and
      axis.sequence == self.sequence and axis.sourceCarStateMonoTime == prior[8] and
      stamp == prior[2] == prior[3] and axis.validUntilMonoTime == prior[4] and
      axis.faultEventMonoTime == prior[6] and 0 < prior[8] <= stamp <= now_ns <= prior[4] and
      now_ns - prior[8] <= AXIS_MAX_AGE_NS and
      0 < axis.faultEventMonoTime < event_ns <= now_ns and now_ns - event_ns <= AXIS_MAX_AGE_NS)
    withdrawn = bool(not axis.lateralActive and not axis.longitudinalActive and
      not axis.desiredLongitudinal and
      (warning and str(axis.faultReason) == 'availabilityPause' and axis.faultEventMonoTime == event_ns <= stamp or
       recovering and str(axis.faultReason) == 'none'))
    if not active_join and not recovery_join and not withdrawn and not axis_first and not repeated_join:
      return False
    if pending and not axis_first and not repeated_join and not (withdrawn and warning and event_ns == self.pending_event):
      return False
    native = _configured_transport_native(sm, cp, self.session, now_ns,
      allow_restricted_lateral=withdrawn or recovery_join or axis_first or repeated_join or bool(cs.steerFaultTemporary),
      require_longitudinal=not (withdrawn or axis_first or repeated_join))
    if native is None and active_join and cp.brand == 'ford':
      from openpilot.starpilot.car.ford.gas_override import healthy_gas_transport_native
      native = healthy_gas_transport_native(sm, cp, cs, self.session, now_ns)
    if (native is None or not native.pandaInventory or
        (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory)) != self.lateral_inventory or
        native.observedMonoTime < self.lateral_native_ns or
        active_join and not (native.requestedLateral and native.lateralAllowed)):
      return False
    if axis_first or repeated_join:
      if not pending:
        self.pending_event = max(int(axis.faultEventMonoTime), event_ns)
        self.ordinary_warning_pending_baseline = prior
      self.awaiting = True
      return True
    if pending:
      self.pending_event = 0
      self.ordinary_warning_pending_baseline = None
    if pedal and (cs.brakePressed or cs.regenBraking):
      self.ordinary_brake_proof = (event_ns, int(axis.validUntilMonoTime), self.session, producer, self.availability_epoch)
    elif not pedal:
      self.ordinary_brake_proof = None
    self.ordinary_warning_retained = True
    return True

  def _temporary_host_intent_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer):
    from openpilot.starpilot.nostalgia import physical_cancel
    if physical_cancel(cs, cp) or cs.steeringDisengage:
      return False
    belt_eps_recovery = bool(not cs.steerFaultTemporary and self.lateral_only_baseline and
      getattr(self, 'temporary_eps_event_ns', 0) and axis.faultEventMonoTime == self.temporary_eps_event_ns and
      not axis.desiredLongitudinal and not axis.longitudinalActive)
    events = tuple(event for event in sm['onroadEvents'] if not (
      belt_eps_recovery and cs.seatbeltUnlatched and event.name == log.OnroadEvent.EventName.seatbeltNotLatched and
      event.softDisable and event.noEntry and not event.immediateDisable and not event.userDisable))
    faults = [event for event in events if event.immediateDisable or event.softDisable]
    names = (log.OnroadEvent.EventName.selfdrivedLagging, log.OnroadEvent.EventName.locationdTemporaryError)
    location_fault = bool(any(event.name == log.OnroadEvent.EventName.locationdTemporaryError for event in faults) and
      all(event.softDisable and not event.immediateDisable and event.name in
          (log.OnroadEvent.EventName.locationdTemporaryError, log.OnroadEvent.EventName.commIssue) for event in faults))
    temporary = location_fault or bool(len(faults) == 1 and faults[0].name in names and
      faults[0].softDisable and not faults[0].immediateDisable)
    eps_recovery = bool(not cs.steerFaultTemporary and getattr(self, 'temporary_eps_event_ns', 0) and
      axis.faultEventMonoTime == self.temporary_eps_event_ns and
      all(not event.immediateDisable and
          (not event.softDisable or event.name == log.OnroadEvent.EventName.steerTempUnavailable) for event in events))
    users = [event for event in events if event.userDisable]
    if not (temporary or eps_recovery or users or cp.brand == 'mazda' and getattr(self, 'temporary_eps_event_ns', 0)):
      return False
    from opendbc.car.chrysler.aol_contract import qualified as chrysler_qualified
    from openpilot.starpilot.car.nissan.aol import qualified as nissan_qualified
    from openpilot.starpilot.car.ford.aol import qualified as ford_qualified
    from opendbc.car.rivian.stock_aol import qualified as rivian_qualified
    from openpilot.starpilot.car.volkswagen.aol import qualified as volkswagen_qualified
    from opendbc.car.mazda.stock_aol import admitted as mazda_admitted
    from opendbc.car.subaru.stock_aol import qualified as subaru_qualified
    from opendbc.car.hyundai.canfd_angle_aol import qualified as angle_qualified
    from opendbc.car.hyundai.canfd_stock_aol import qualified as stock_canfd_qualified
    from opendbc.car.hyundai.classic_scc_aol import qualified as stock_classic_qualified

    previous = self.signature
    eps_event = getattr(self, 'temporary_eps_event_ns', 0)
    mazda_eps_recovery = bool(mazda_admitted(cp, marked_only=True) and self.lateral_only_baseline and
      not cs.steerFaultTemporary and not cs.doorOpen and not cs.seatbeltUnlatched and not cs.vehicleSensorsInvalid and
      not cs.regenBraking and not cs.buttonEvents and cs.cruiseState.available and
      cs.gearShifter == 'drive' and str(axis.faultReason) == 'none' and str(axis.mode) == 'off' and
      not axis.lateralActive and not axis.desiredLongitudinal and not axis.longitudinalActive and
      previous is not None and previous[5] == 'none' and not previous[9] and not previous[10] and not previous[12] and
      0 < eps_event <= previous[6] <= axis.faultEventMonoTime <= stamp <= now_ns <= eps_event + SAFETY_MAX_AGE_NS and
      axis.sourceCarStateMonoTime >= previous[8] and stamp >= previous[2] and
      (not axis.desiredLateral or axis.nativeAcknowledged) and
      (int(sm.logMonoTime['onroadEvents']) == axis.faultEventMonoTime or
       axis.faultEventMonoTime == eps_event < int(sm.logMonoTime['onroadEvents'])) and
      all(not e.immediateDisable and
          (not e.softDisable or e.name == log.OnroadEvent.EventName.steerTempUnavailable) and
          (not e.userDisable or not e.softDisable and (
            e.name == log.OnroadEvent.EventName.pcmDisable and not cs.cruiseState.enabled or
            e.name == log.OnroadEvent.EventName.pedalPressed and cs.brakePressed and not cs.gasPressed))
          for e in events))
    # PCM-off is not AOL-off: retain intent for location/EPS recovery;
    recovering_user = bool((location_fault or eps_recovery) and users)
    stock_angle = recovering_user and cp.brand == 'hyundai' and angle_qualified(cp, marked_only=True)
    stock_hkg = recovering_user and cp.brand == 'hyundai' and (stock_angle or stock_canfd_qualified(cp, marked_only=True) or
      stock_classic_qualified(cp, marked_only=True))
    stock_user = stock_lateral_user_event(cp) if recovering_user else None
    classic_eps_recovery = bool(eps_recovery and cp.brand == 'hyundai' and stock_classic_qualified(cp, marked_only=True))
    stock_temporary_user = bool(recovering_user and (stock_hkg or cp.brand == 'chrysler' and chrysler_qualified(cp, marked_only=True) or
      cp.brand == 'ford' and ford_qualified(cp, marked_only=True) or cp.brand == 'nissan' and nissan_qualified(cp, marked_only=True)
      or cp.brand == 'subaru' and subaru_qualified(cp, marked_only=True)
      or cp.brand == 'mazda' and mazda_admitted(cp, marked_only=True)
      or cp.brand == 'rivian' and rivian_qualified(cp, marked_only=True)
      or cp.brand == 'volkswagen' and volkswagen_qualified(cp, marked_only=True)) and users and
      not axis.desiredLongitudinal and not axis.longitudinalActive and
      (cs.cruiseState.available or classic_eps_recovery) and not cs.cruiseState.enabled and
      forward_gear_allowed(cp, cs.gearShifter) and
      not cs.doorOpen and (not cs.seatbeltUnlatched or belt_eps_recovery) and not cs.brakePressed and not cs.regenBraking and
      (not cs.gasPressed or stock_angle or classic_eps_recovery or eps_recovery and stock_canfd_qualified(cp, marked_only=True)) and
      all((event.name == stock_user or classic_eps_recovery and not cs.cruiseState.available and
           event.name == log.OnroadEvent.EventName.wrongCarMode) and not event.softDisable and
          not event.immediateDisable for event in users))
    from openpilot.starpilot.car.ford.aol import temporary_eps_pedal_recovery
    stock_temporary_user |= bool(cp.brand == 'ford' and eps_recovery and temporary_eps_pedal_recovery(cp, cs) and users and
      not axis.desiredLongitudinal and not axis.longitudinalActive and
      all(event.name in (stock_user, log.OnroadEvent.EventName.pedalPressed) and
          not event.softDisable and not event.immediateDisable for event in users))
    from openpilot.starpilot.car.subaru.aol import temporary_eps_brake_recovery as subaru_eps_brake_recovery
    stock_temporary_user |= bool(eps_recovery and self.lateral_only_baseline and subaru_eps_brake_recovery(cp, cs, previous_brake=bool(
        self.subaru_eps_brake_event_ns and self.subaru_eps_brake_event_ns == int(sm.logMonoTime['onroadEvents']))) and users and
      not axis.desiredLongitudinal and not axis.longitudinalActive and
      all(event.name in (stock_user, log.OnroadEvent.EventName.pedalPressed) and
          not event.softDisable and not event.immediateDisable for event in users))
    from openpilot.starpilot.car.gm.aol import f1_conventional_lateral_owner, gm_physical_pedal_withdrawal
    pedal = bool(not f1_conventional_lateral_owner(cp) and
      (cs.brakePressed or gm_physical_pedal_withdrawal(cp, cs)) and users and all(
      event.name == log.OnroadEvent.EventName.pedalPressed and
      not event.softDisable and not event.immediateDisable for event in users) and not faults)
    if axis.longitudinalActive and not location_fault or not (temporary or eps_recovery or mazda_eps_recovery or pedal):
      return False
    if (not latched or self.failed or self.paused or self.pending_event or self.retention_started_ns or
      not self.session or str(axis.sessionId) != self.session or
      not producer or producer != self.availability_producer or
      str(getattr(axis, 'intentProducerSessionId', '')) != producer or
      int(getattr(axis, 'intentIntegrityEpoch', 0)) != self.availability_epoch or
      not self.lateral_inventory or not self.lateral_baseline_ns or
      not cs.canValid or cs.canTimeout or cs.steerFaultPermanent or cs.accFaulted or cs.steerFaultTemporary or
      users and not (pedal or stock_temporary_user or mazda_eps_recovery) or str(axis.faultReason) not in ('none', 'critical') or
      not 0 < self.lateral_source_ns <= axis.sourceCarStateMonoTime <= stamp <= now_ns or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
      not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents']):
      return False
    event_ns = int(sm.logMonoTime['onroadEvents'])
    if not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000:
      return False
    withdrawn = not axis.desiredLateral and not axis.lateralActive and not axis.desiredLongitudinal and not axis.longitudinalActive
    event_first = bool(temporary and str(axis.faultReason) == 'none' and
      self.signature is not None and self.signature[9] and self.signature[11] and self.signature[13] and
      axis.sequence >= self.sequence and stamp >= self.signature[2] and
      temporary and axis.desiredLateral and axis.lateralActive and axis.nativeAcknowledged and
      0 < axis.faultEventMonoTime < event_ns and now_ns - event_ns <= AXIS_MAX_AGE_NS)
    if not (event_first or temporary and axis.faultEventMonoTime == event_ns and
      (withdrawn or str(axis.faultReason) == 'none' and axis.desiredLateral and
       axis.lateralActive and axis.nativeAcknowledged) or eps_recovery and withdrawn or mazda_eps_recovery or
      pedal and str(axis.faultReason) == 'none' and axis.desiredLateral and axis.lateralActive and
      not axis.desiredLongitudinal and not axis.longitudinalActive and
      axis.nativeAcknowledged and axis.faultEventMonoTime == event_ns):
      return False
    native = _configured_transport_native(sm, cp, self.session, now_ns, require_longitudinal=not pedal,
                                          allow_restricted_lateral=mazda_eps_recovery)
    if (native is None or not native.pandaInventory or native.observedMonoTime < self.lateral_native_ns or
        (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) != self.lateral_inventory or
        mazda_eps_recovery and (native.requestedLongitudinal or native.longitudinalAllowed) or
        native.requestedLateral and not native.lateralAllowed and not mazda_eps_recovery or
        pedal and not (native.requestedLateral and native.lateralAllowed) or
        axis.lateralActive and not (native.requestedLateral and native.lateralAllowed) or
        axis.longitudinalActive and not (native.requestedLongitudinal and native.longitudinalAllowed)):
      return False
    from openpilot.starpilot.aol.vehicle import policy_for
    if not policy_for(cp).intent_supported:
      return False
    if pedal and not temporary and not eps_recovery and not native.requestedLongitudinal:
      # LAT-only brake refresh, except pending native LONG withdrawal.
      return False
    self.temporary_host_qualified = True
    return True

  def _temporary_lag_intent_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer, signature):
    return temporary_lag_intent_current(self, sm, cp, cs, axis, stamp, now_ns, latched=latched, producer=producer,
                                        signature=signature, healthy_native=_healthy_transport_native, stock_user_event=stock_lateral_user_event)

  def _ford_gas_release_eps_join_current(self, sm, cp, cs, axis, stamp, now_ns, *, producer, latched):
    from openpilot.starpilot.car.ford.aol import temporary_eps_restriction
    gas_was_pressed = self.temporary_eps_gas_override
    previous = self.signature
    if (cp.brand != 'ford' or cp.openpilotLongitudinalControl or
      not cp.safetyConfigs[-1].safetyParam & 128 or
      not latched or not gas_was_pressed or cs.gasPressed or
      not temporary_eps_restriction(cp, cs) or not self.lateral_only_baseline or
      self.failed or self.paused or self.pending_event or self.retention_started_ns or
      not self.ever_lateral_active or cp_identity(cp) != self.cp or previous is None or
      not self.temporary_eps_event_ns or not self.lateral_inventory or not self.lateral_baseline_ns or
      previous[0] != self.session or previous[7] != self.session or previous[1] != self.sequence or
      previous[5] != 'none' or any(previous[9:13]) or not previous[13] or
      previous[6] != self.temporary_eps_event_ns or
      previous[14] != producer or previous[15] != self.availability_epoch or
      not 0 < previous[8] <= previous[2] <= now_ns <= previous[4] or
      now_ns - previous[8] > AXIS_MAX_AGE_NS):
      return False
    if (not axis.qualified or str(axis.sessionId) != self.session or str(axis.faultSessionId) != self.session or
      str(axis.intentProducerSessionId) != producer or int(axis.intentIntegrityEpoch) != self.availability_epoch or
      int(axis.sequence) < self.sequence or str(axis.faultReason) != 'none' or str(axis.mode) != 'off' or
      not axis.nativeAcknowledged or any((axis.desiredLateral,axis.lateralActive,axis.desiredLongitudinal,axis.longitudinalActive)) or
      not sm.seen['aolAxisState'] or not sm.valid['aolAxisState'] or not sm.alive['aolAxisState'] or
      not previous[8] <= axis.sourceCarStateMonoTime <= stamp == axis.observedMonoTime <= now_ns <= axis.validUntilMonoTime or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
      axis.validUntilMonoTime - stamp > AXIS_MAX_AGE_NS):
      return False
    event_ns = int(sm.logMonoTime['onroadEvents'])
    events = sm['onroadEvents']
    temporary_names = ('steerTempUnavailable','steerTempUnavailableSilent')
    if (axis.faultEventMonoTime == event_ns or
      min(axis.faultEventMonoTime,event_ns) != self.temporary_eps_event_ns or
      not 0 < max(axis.faultEventMonoTime,event_ns) <= now_ns or
      now_ns-max(axis.faultEventMonoTime,event_ns) > AXIS_MAX_AGE_NS or
      not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      now_ns-event_ns > 1_500_000_000 or
      not any(str(e.name)in temporary_names for e in events) or
      any(e.immediateDisable or e.softDisable and str(e.name)!='steerTempUnavailable' or e.userDisable and str(e.name)!='pcmDisable' or
          str(e.name)not in (*temporary_names,'pcmDisable','gasPressedOverride','steerOverride') for e in events)):
      return False
    native = _configured_transport_native(sm,cp,self.session,now_ns,allow_restricted_lateral=True)
    return bool(native is not None and native.pandaInventory and
      not any((native.requestedLateral,native.lateralAllowed,native.requestedLongitudinal,native.longitudinalAllowed)) and
      native.observedMonoTime>=self.lateral_native_ns and
      self.lateral_inventory==(native.pandaSerial,tuple(p.hardwareSerial for p in native.pandaInventory)))

  def _temporary_steering_intent_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer, signature):
    from openpilot.starpilot.aol.temporary_steering import temporary_steering_intent_current
    if cp.brand == 'mazda' and axis.lateralActive:
      from openpilot.starpilot.car.mazda.aol import retain_pending_restriction
      if retain_pending_restriction(self, sm, cp, cs, axis, stamp, now_ns, latched=latched, producer=producer):
        return True
    return temporary_steering_intent_current(self, sm, cp, cs, axis, stamp, now_ns,
      latched=latched, producer=producer, signature=signature)

  def _honda_long_withdrawal_lateral_current(self, sm, cp, cs, axis, now_ns, *, latched, source_ns, started, require_long_request):
    from opendbc.car.honda.stock_aol import qualified
    from opendbc.car.structs import car

    if (not qualified(cp, marked_only=True) or not latched or self.failed or self.paused or self.pending_event or
      not self.session or str(axis.sessionId) != self.session or
      not self.healthy_feedback_ns or
      not 0 <= now_ns - self.healthy_feedback_ns <= (SAFETY_MAX_AGE_NS if started else AXIS_MAX_AGE_NS) or
      not 0 < source_ns <= now_ns or now_ns - source_ns > SAFETY_MAX_AGE_NS or
      (not started and now_ns - source_ns > AXIS_MAX_AGE_NS) or
      cs.accFaulted or cs.seatbeltUnlatched or
      cs.gearShifter not in (car.CarState.GearShifter.drive, car.CarState.GearShifter.sport, car.CarState.GearShifter.low, car.CarState.GearShifter.brake) or
      str(axis.faultReason) != 'none' or not axis.desiredLateral or not axis.lateralActive or
      (not axis.nativeAcknowledged and (axis.desiredLongitudinal or axis.longitudinalActive)) or
      not 0 < axis.sourceCarStateMonoTime <= axis.observedMonoTime or
      axis.observedMonoTime - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS):
      return None
    event_ns = int(sm.logMonoTime['onroadEvents'])
    if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
        not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or
        any(e.immediateDisable or e.softDisable for e in sm['onroadEvents'])):
      return None
    native = independent_lateral_health(sm, cp, cs, self.session, now_ns)
    if (native is None or not native.requestedLateral or not native.lateralAllowed or
        (require_long_request and not native.requestedLongitudinal) or native.observedMonoTime < self.healthy_native_ns or
        (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) != self.healthy_inventory):
      return None
    return native

  def _honda_brake_lateral_current(self, sm, cp, cs, axis, now_ns, *, latched, brake_source_ns):
    source_ns = self.honda_brake_ns or (brake_source_ns if cs.brakePressed else 0)
    native = self._honda_long_withdrawal_lateral_current(sm, cp, cs, axis, now_ns,
      latched=latched, source_ns=source_ns, started=bool(self.honda_brake_ns), require_long_request=True)
    if native is not None:
      self.honda_brake_ns = source_ns
    return native

  def _honda_cancel_lateral_current(self, sm, cp, cs, axis, now_ns, *, latched, cancel_source_ns):
    from opendbc.car.structs import car
    cancel = any(e.type == car.CarState.ButtonEvent.Type.cancel and e.pressed for e in cs.buttonEvents)
    source_ns = self.honda_cancel_ns or (cancel_source_ns if cancel else 0)
    native = self._honda_long_withdrawal_lateral_current(sm, cp, cs, axis, now_ns,
      latched=latched, source_ns=source_ns, started=bool(self.honda_cancel_ns), require_long_request=False)
    if native is not None:
      self.honda_cancel_ns = source_ns
    return native

  def _longitudinal_cancel_current(self, sm, cp, cs, axis, now_ns, *, latched, cancel_source_ns, withdrawal_required=True) -> SafetyState | None:
    from opendbc.car.hyundai.canfd_stock_aol import qualified_long as qualified
    from openpilot.starpilot.car.hyundai.aol import qualified_ccnc_long_aol as ev9_qualified
    from opendbc.car.hyundai.blended_stock_aol import qualified_alpha as mixed_qualified
    from opendbc.car.hyundai.classic_long_aol import independent_buttons_qualified as classic_qualified
    from opendbc.car.structs import car

    cancel = any(e.type == car.CarState.ButtonEvent.Type.cancel and e.pressed for e in cs.buttonEvents)
    fresh_cancel = bool(cancel and self.last_cancel_source_ns < cancel_source_ns <= now_ns and
      now_ns - cancel_source_ns <= AXIS_MAX_AGE_NS)
    if not self.longitudinal_cancel_ns and not fresh_cancel:
      return None
    if not withdrawal_required and (self.longitudinal_cancel_ns or not fresh_cancel):
      return None
    if self.longitudinal_cancel_ns and not 0 <= now_ns - self.longitudinal_cancel_ns <= SAFETY_MAX_AGE_NS:
      return None

    classic = classic_qualified(cp, marked_only=True)
    from opendbc.car.volkswagen.long_aol import qualified as volkswagen_long_qualified
    volkswagen = volkswagen_long_qualified(cp, marked_only=True)
    if (not latched or self.failed or self.paused or self.pending_event or
        not self.session or str(axis.sessionId) != self.session or
        (classic or volkswagen) and (not self.availability_producer or axis.intentProducerSessionId != self.availability_producer or
                     axis.intentIntegrityEpoch != self.availability_epoch) or
        not (qualified(cp, marked_only=True) or ev9_qualified(cp, marked_only=True) or mixed_qualified(cp, marked_only=True) or classic or volkswagen) or
        not self.lateral_baseline_ns or not 0 <= now_ns - self.lateral_baseline_ns <= AXIS_MAX_AGE_NS or
        str(axis.faultReason) != 'none' or not axis.nativeAcknowledged or
        not axis.desiredLateral or not axis.lateralActive or cs.accFaulted or
        not cs.canValid or cs.canTimeout or cs.steerFaultTemporary or cs.steerFaultPermanent):
      return None
    event_ns = int(sm.logMonoTime['onroadEvents'])
    if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
        not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or
        any(e.immediateDisable or e.softDisable for e in sm['onroadEvents'])):
      return None
    native = current_native(sm, cp, now_ns=now_ns, axis_session_id=self.session)
    if (native is None or not native.pandaInventory or not native.requestedLateral or not native.lateralAllowed or
        not native.requestedLongitudinal or
        native.observedMonoTime < self.lateral_native_ns or
        not native_inventory_matches_cp(native, cp) or
        (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) != self.lateral_inventory):
      return None
    stamp = int(sm.logMonoTime['pandaStates'])
    pandas = sm['pandaStates']
    if (not sm.seen['pandaStates'] or not sm.valid['pandaStates'] or not sm.alive['pandaStates'] or stamp <= 0 or
        len(pandas) != len(cp.safetyConfigs)):
      return None
    current_pandas = all(int(p.safetyModel.raw) == int(c.safetyModel.raw) and p.safetyParam == c.safetyParam and
      p.alternativeExperience == cp.alternativeExperience and not p.safetyRxChecksInvalid and
      not p.heartbeatLost and not blocking_fault_list(p.faults, cp) and
      (str(c.safetyModel) not in ('silent', 'noOutput') or not p.controlsAllowed)
      for p, c in zip(pandas, cp.safetyConfigs, strict=True))
    raw_withdrawal = bool((self.longitudinal_cancel_ns or fresh_cancel) and
      0 < native.sourcePandaStatesMonoTime < stamp and
      all(not p.controlsAllowed for p, c in zip(pandas, cp.safetyConfigs, strict=True) if str(c.safetyModel) not in ('silent', 'noOutput')))
    if withdrawal_required and native.longitudinalAllowed and not raw_withdrawal:
      return None
    return native if current_pandas else None


  def _availability_retention(self, sm, cp, cs, axis, stamp, now_ns, *, latched, current, continuity, intent_producer_session):
    reason = str(axis.faultReason)
    events = sm['onroadEvents']
    if reason not in ('none', 'availabilityPause') or reason == 'none' and not availability_only(events):
      return False
    if not (latched and current and continuity and not self.paused and not self.pending_event and
      intent_producer_session and
      getattr(axis, 'intentProducerSessionId', '') == intent_producer_session == self.availability_producer and
      int(getattr(axis, 'intentIntegrityEpoch', 0)) == self.availability_epoch and
      self.session and
      self.lateral_inventory and axis.desiredLateral and
      (str(axis.faultReason) == 'none' or not axis.desiredLongitudinal) and
      axis.nativeAcknowledged and (
        0 < axis.sourceCarStateMonoTime <= stamp and stamp - axis.sourceCarStateMonoTime <= AXIS_MAX_AGE_NS or
        reason == 'availabilityPause' and axis.sourceCarStateMonoTime == 0 and
        not axis.lateralActive and not axis.longitudinalActive)):
      return False
    native = _healthy_transport_native(sm, cp, cs, str(axis.sessionId), now_ns)
    if native is None and cp.brand == 'ford':
      from openpilot.starpilot.car.ford.gas_override import healthy_gas_transport_native
      native = healthy_gas_transport_native(sm, cp, cs, self.session, now_ns)
    if (native is None or not native.requestedLateral or not native.lateralAllowed or
        native.observedMonoTime < self.lateral_native_ns or
        (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) != self.lateral_inventory):
      return False
    previous = self.signature
    from openpilot.starpilot.car.toyota.aol import qualified as toyota_qualified
    toyota_pedal = bool(toyota_qualified(cp, marked_only=True) and cs.brakePressed != cs.gasPressed and
      not cs.regenBraking and self.lateral_only_baseline and
      not native.requestedLongitudinal and not native.longitudinalAllowed)
    from opendbc.car.gm.aol import qualified_gm
    from opendbc.car.subaru.stock_aol import qualified as subaru_qualified
    stock_gas = bool((cp.brand == 'gm' and qualified_gm(cp) and cp.pcmCruise and not cp.openpilotLongitudinalControl or
      cp.brand == 'subaru' and subaru_qualified(cp, marked_only=True)) and
      cs.gasPressed and not cs.brakePressed and not cs.regenBraking and self.lateral_only_baseline and
      not native.requestedLongitudinal and not native.longitudinalAllowed)
    stock_user = stock_lateral_user_event(cp)
    stock_lateral = bool(reason == 'availabilityPause' and axis.sourceCarStateMonoTime == 0 and
      not axis.lateralActive and not axis.longitudinalActive and not axis.desiredLongitudinal and
      stock_lateral_off(cp, cs, native, allow_independent_brake=toyota_pedal,
                        allow_independent_gas=stock_gas or toyota_pedal and cs.gasPressed) and previous is not None and
      previous[0] == self.session and previous[7] == self.session and
      previous[14] == intent_producer_session and previous[15] == self.availability_epoch and
      (previous[11] and not previous[12] and previous[13] and not previous[10] and
       (previous[9] and previous[5] == 'none' or (self.retention_verified or self.retention_started_ns) and
        previous[5] == 'availabilityPause' and previous[8] == 0 and not previous[9] and
        previous[6] == axis.faultEventMonoTime) or
       self.lateral_only_baseline and not self.failed and not self.pending_event and
       (previous[5] == 'critical' or previous[5] == 'availabilityPause' and self.ordinary_warning_retained) and
       previous[1] == self.sequence and not any(previous[9:14]) and
       0 < previous[6] <= previous[2] <= axis.faultEventMonoTime and
       0 < self.lateral_source_ns <= previous[8] <= previous[2] and
       previous[2] - previous[8] <= AXIS_MAX_AGE_NS and
       0 <= now_ns - previous[8] <= SAFETY_MAX_AGE_NS))
    if stock_lateral:
      users = [event for event in events if event.userDisable]
      if any((event.name != stock_user and not (toyota_pedal and event.name == log.OnroadEvent.EventName.pedalPressed)) or
             event.softDisable or event.immediateDisable for event in users):
        return False
      events = [event for event in events if not ((event.name == stock_user or
        toyota_pedal and event.name == log.OnroadEvent.EventName.pedalPressed) and
        event.userDisable and not event.softDisable and not event.immediateDisable)]
    if cp.brand == 'gm':
      from openpilot.starpilot.car.gm.aol import gm_lateral_pedal_source_zero
      if gm_lateral_pedal_source_zero(self, cp, cs, axis, native, now_ns, producer=intent_producer_session):
        events = [event for event in events if not (event.name == log.OnroadEvent.EventName.pedalPressed and
          event.userDisable and not event.softDisable and not event.immediateDisable)]
    event_ns = int(sm.logMonoTime['onroadEvents'])
    faults = [event for event in events if event.immediateDisable or event.softDisable]
    live_event = bool(sm.valid['onroadEvents'] and sm.alive['onroadEvents'] and
      0 < event_ns <= now_ns and now_ns - event_ns <= 1_500_000_000)
    host_source_off = bool(reason == 'availabilityPause' and axis.sourceCarStateMonoTime == 0 and
      not axis.lateralActive and not axis.longitudinalActive)
    issue = live_event and (availability_only(events) or host_source_off and host_source_availability_only(events))
    if reason not in ('none', 'availabilityPause') or faults and not issue:
      return False
    typed = bool(reason == 'availabilityPause' and not axis.lateralActive and not axis.longitudinalActive and 0 < axis.faultEventMonoTime <= stamp)
    source_expired = bool(typed and axis.sourceCarStateMonoTime == 0)
    continuing_intent = bool(source_expired and self.retention_verified and issue)
    if source_expired and not (0 < self.lateral_source_ns <= now_ns and
        (now_ns <= self.lateral_source_ns + SAFETY_MAX_AGE_NS or continuing_intent)):
      return False
    baseline_age_limit = SAFETY_MAX_AGE_NS if source_expired else AXIS_MAX_AGE_NS
    matched = typed and issue and axis.faultEventMonoTime == event_ns
    occurrence = max(int(axis.faultEventMonoTime) if typed else 0, event_ns if issue else 0)
    if not occurrence or occurrence < self.retention_event_ns:
      return False
    if matched:
      if not self.retention_verified and not 0 <= now_ns - self.lateral_baseline_ns <= baseline_age_limit:
        return False
      if self.retention_started_ns and now_ns - self.retention_started_ns > AXIS_MAX_AGE_NS:
        return False
      self.retention_verified = True
      self.retention_started_ns = 0
      self.retention_event_ns = occurrence
    else:
      if not self.retention_started_ns:
        if not self.retention_verified and not 0 <= now_ns - self.lateral_baseline_ns <= baseline_age_limit:
          return False
        self.retention_started_ns = now_ns
        self.retention_event_ns = occurrence
      if occurrence != self.retention_event_ns or now_ns - self.retention_started_ns > AXIS_MAX_AGE_NS:
        return False
    self.retention_qualified, self.retention_pending = matched, not matched
    self.lateral_native_ns = native.observedMonoTime
    return True

  def _availability_recovery_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, current, continuity, producer):
    event_ns = int(sm.logMonoTime['onroadEvents'])
    verified_pause = self.retention_verified or self.ordinary_warning_retained
    if (not latched or self.failed or self.paused or self.pending_event or not verified_pause or
      not self.retention_started_ns or not 0 <= now_ns - self.retention_started_ns <= AXIS_MAX_AGE_NS or
      not current or not continuity or str(axis.sessionId) != self.session or
      not producer or producer != self.availability_producer or
      str(getattr(axis, 'intentProducerSessionId', '')) != producer or
      int(getattr(axis, 'intentIntegrityEpoch', 0)) != self.availability_epoch or
      str(axis.faultReason) != 'none' or not axis.nativeAcknowledged or
      not axis.desiredLateral or not axis.lateralActive or
      not 0 < axis.sourceCarStateMonoTime <= stamp <= now_ns or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
      not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
      not 0 < event_ns == axis.faultEventMonoTime <= stamp):
      return False
    events = sm['onroadEvents']
    faults = [event for event in events if event.userDisable or event.softDisable or event.immediateDisable]
    combined = bool(axis.desiredLongitudinal and axis.longitudinalActive)
    if combined:
      # Event-first: NEW occurrence, verified OFF/source-zero, exact join;
      previous = self.signature
      if (previous is None or previous[0] != self.session or previous[5] != 'availabilityPause' or
        previous[7] != self.session or previous[8] != 0 or previous[9] or previous[10] or
        not previous[11] or previous[12] or not previous[13] or
        previous[14] != producer or previous[15] != self.availability_epoch or
        not 0 < previous[6] < event_ns or self.retention_event_ns != event_ns or
        len(faults) != 1 or faults[0].name != log.OnroadEvent.EventName.selfdrivedLagging or
        not faults[0].softDisable or faults[0].userDisable or faults[0].immediateDisable or
        any(event.noEntry and event.name != log.OnroadEvent.EventName.selfdrivedLagging for event in events)):
        return False
    elif (axis.desiredLongitudinal or axis.longitudinalActive or not self.retention_event_ns < event_ns or faults):
      return False
    native = _healthy_transport_native(sm, cp, cs, self.session, now_ns)
    return bool(native is not None and native.requestedLateral and native.lateralAllowed and
      (not combined or native.requestedLongitudinal and native.longitudinalAllowed) and
      native.observedMonoTime >= self.lateral_native_ns and
      (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) == self.lateral_inventory)

  def _new_expired_combined_source(self, sm, cp, axis, stamp, now_ns, signature):
    previous = self.signature
    if (now_ns <= signature[4] or previous is None or self.retention_started_ns or
      not (sm.seen['aolAxisState'] and sm.valid['aolAxisState'] and sm.alive['aolAxisState']) or
      not axis.desiredLongitudinal or not axis.longitudinalActive or
      not all(previous[index] for index in (9, 10, 11, 12, 13)) or previous[5] != 'none' or
      signature[1] <= self.sequence or stamp <= previous[2] or
      not 0 < self.lateral_source_ns <= previous[8] < signature[8] <= stamp or
      stamp - signature[8] > AXIS_MAX_AGE_NS or
      signature[4] != stamp + AXIS_MAX_AGE_NS):
      return False
    from openpilot.starpilot.car.hyundai.aol import qualified_ioniq6
    return qualified_ioniq6(cp)

  def _source_availability_retention(self, sm, cp, cs, axis, stamp, now_ns, *, latched, continuity, producer, signature):
    previous = self.signature
    gas_source = gas_lag = False
    if (cp.brand == 'ford' and previous is not None and previous[14:16] == signature[14:16] and
        (signature == previous or signature[1] > self.sequence and stamp > previous[2]) and
        signature[8] == previous[8] == self.lateral_source_ns and
        AXIS_MAX_AGE_NS < now_ns - signature[8] <= SAFETY_MAX_AGE_NS):
      active = bool(previous[5] == 'none' and previous[9] and not previous[10] and previous[11] and
        previous[12] and previous[13] and axis.desiredLateral and axis.lateralActive and
        axis.nativeAcknowledged and not axis.longitudinalActive)
      paused = bool(self.ordinary_warning_retained and previous[5] == signature[5] == 'availabilityPause' and
        not any(previous[9:14]) and not any(signature[9:14]) and previous[6] == signature[6])
      if active or paused:
        from openpilot.starpilot.car.ford.gas_override import healthy_gas_transport_native
        gas_native = healthy_gas_transport_native(sm, cp, cs, self.session, now_ns)
        gas_source = bool(gas_native is not None and gas_native.requestedLateral and gas_native.lateralAllowed and
          gas_native.observedMonoTime >= self.lateral_native_ns and
          (gas_native.pandaSerial, tuple(p.hardwareSerial for p in gas_native.pandaInventory)) == self.lateral_inventory)
        gas_lag = gas_source and paused
    held = bool((signature == self.signature or gas_source) and not self.retention_started_ns)
    output_missing = not (sm.seen['aolAxisState'] and sm.valid['aolAxisState'] and sm.alive['aolAxisState'])
    matched_lag = gas_lag or bool((str(axis.faultReason) == 'critical' or
      str(axis.faultReason) == 'availabilityPause' and self.ordinary_warning_retained) and signature == self.signature and
      self.lateral_only_baseline and not self.failed and not self.pending_event and
      signature[0] == self.session and signature[7] == self.session and signature[1] == self.sequence and
      signature[14] == producer == self.availability_producer and signature[15] == self.availability_epoch and
      not any(signature[9:14]) and 0 < signature[6] <= stamp and
      0 < self.lateral_source_ns <= signature[8] <= stamp and stamp - signature[8] <= AXIS_MAX_AGE_NS)
    if (not latched or self.failed or self.paused or self.pending_event or not self.session or
      cp_identity(cp) != self.cp or not continuity or
      str(axis.sessionId) != self.session or str(axis.faultSessionId) != self.session or
      not axis.qualified or (str(axis.faultReason) != 'none' or not axis.nativeAcknowledged or
        not axis.desiredLateral or not axis.lateralActive) and not matched_lag or
      (axis.desiredLongitudinal or axis.longitudinalActive) and not held and
        not self._new_expired_combined_source(sm, cp, axis, stamp, now_ns, signature) or
      (not sm.seen['aolAxisState'] or not sm.valid['aolAxisState']) and not held or
      int(axis.observedMonoTime) != stamp or not 0 < axis.sourceCarStateMonoTime <= stamp <= now_ns or
      not 0 <= axis.validUntilMonoTime - stamp <= AXIS_MAX_AGE_NS or
      now_ns - axis.sourceCarStateMonoTime > SAFETY_MAX_AGE_NS or
      not (stamp - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or now_ns > axis.validUntilMonoTime or held and output_missing or gas_source) or
      not producer or getattr(axis, 'intentProducerSessionId', '') != producer or
      producer != self.availability_producer or
      int(getattr(axis, 'intentIntegrityEpoch', 0)) != self.availability_epoch):
      return False
    if not 0 < self.lateral_source_ns <= now_ns <= self.lateral_source_ns + SAFETY_MAX_AGE_NS:
      return False
    if not self.source_retention_started_ns:
      if not self.lateral_baseline_ns or not 0 <= now_ns - self.lateral_baseline_ns <= SAFETY_MAX_AGE_NS:
        return False
      self.source_retention_started_ns = now_ns
    if not 0 <= now_ns - self.source_retention_started_ns <= SAFETY_MAX_AGE_NS:
      return False
    event_ns = int(sm.logMonoTime['onroadEvents'])
    events = sm['onroadEvents']
    faults = [e for e in events if e.immediateDisable or e.softDisable]
    users = [e for e in events if e.userDisable]
    gas_lag_event = bool(gas_lag and len(faults) == 1 and
      faults[0].name == log.OnroadEvent.EventName.selfdrivedLagging and faults[0].softDisable and
      not faults[0].immediateDisable and host_source_availability_only(events) and event_ns == axis.faultEventMonoTime)
    stock_user = stock_lateral_user_event(cp)
    nominal_users = bool(stock_user is not None and users and all(e.name == stock_user and
      not e.softDisable and not e.immediateDisable for e in users))
    host_events = [e for e in events if not (e.name == stock_user and e.userDisable and
      not e.softDisable and not e.immediateDisable)]
    stock_event_first = bool(signature == self.signature and
      not axis.desiredLongitudinal and not axis.longitudinalActive and
      now_ns > axis.validUntilMonoTime and nominal_users and host_source_availability_only(host_events) and
      0 < axis.faultEventMonoTime < event_ns <= now_ns and now_ns - event_ns <= AXIS_MAX_AGE_NS)
    stock_pending = bool(cp.pcmCruise and self.retention_started_ns and signature == self.signature and
      not axis.desiredLongitudinal and not axis.longitudinalActive and
      0 < axis.faultEventMonoTime < self.retention_event_ns)
    if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
        not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or
        bool(faults) and not stock_event_first and not gas_lag_event or stock_pending and not stock_event_first or
        matched_lag and not stock_event_first and not gas_lag_event):
      return False
    native = _healthy_transport_native(sm, cp, cs, self.session, now_ns)
    if native is None and held and cp.brand == 'ford':
      from openpilot.starpilot.car.ford.gas_override import healthy_gas_transport_native
      native = healthy_gas_transport_native(sm, cp, cs, self.session, now_ns)
    inactive_native = bool(held and self.source_retention_started_ns and native is not None and
      not native.requestedLateral and not native.lateralAllowed and
      not native.requestedLongitudinal and not native.longitudinalAllowed)
    if (native is None or not native.pandaInventory or
        (not native.requestedLateral or not native.lateralAllowed) and not inactive_native or
        (axis.desiredLongitudinal or axis.longitudinalActive) and not held and
          not (native.requestedLongitudinal and native.longitudinalAllowed) or
        native.observedMonoTime < self.lateral_native_ns or
        (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) != self.lateral_inventory):
      return False
    if stock_event_first:
      if not stock_lateral_off(cp, cs, native):
        return False
      if self.retention_started_ns:
        if (self.retention_event_ns != event_ns or not 0 <= now_ns - self.retention_started_ns <= AXIS_MAX_AGE_NS):
          return False
      else:
        self.retention_started_ns = now_ns
        self.retention_event_ns = event_ns
      self.retention_pending = True
    return True

  def _event_first_retention(self, sm, cp, axis, stamp, now_ns, *, latched, signature, native):
    if now_ns <= axis.validUntilMonoTime or signature != self.signature:
      return False
    if (not latched or self.failed or self.paused or not self.session or native is None or
      cp_identity(cp) != self.cp or
      str(axis.sessionId) != self.session or
      str(axis.faultSessionId) != self.session or str(axis.faultReason) != 'none' or
      not axis.qualified or not axis.nativeAcknowledged or not axis.desiredLateral or not axis.lateralActive or
      not sm.seen['aolAxisState'] or not sm.valid['aolAxisState'] or not sm.alive['aolAxisState'] or
      not 0 < axis.sourceCarStateMonoTime <= stamp <= now_ns or
      not self.pending_event and now_ns - stamp > AXIS_MAX_AGE_NS or
      stamp - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS or
      axis.validUntilMonoTime != axis.sourceCarStateMonoTime + AXIS_MAX_AGE_NS or
      not stamp <= axis.validUntilMonoTime < stamp + AXIS_MAX_AGE_NS or
      native.observedMonoTime < self.healthy_native_ns or
      (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) != self.healthy_inventory):
      return False
    event_ns = int(sm.logMonoTime['onroadEvents'])
    faults = [event for event in sm['onroadEvents'] if event.immediateDisable or event.softDisable]
    isolated = bool(len(faults) == 1 and faults[0].name == log.OnroadEvent.EventName.controlsMismatch and faults[0].immediateDisable)
    if (not isolated or not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
        not 0 < axis.faultEventMonoTime < event_ns <= now_ns or now_ns - event_ns > AXIS_MAX_AGE_NS):
      return False
    if not self.pending_event:
      if not self.healthy_feedback_ns or not 0 <= now_ns - self.healthy_feedback_ns <= AXIS_MAX_AGE_NS:
        return False
      self.pending_event = event_ns
    if event_ns != self.pending_event or now_ns - self.pending_event > AXIS_MAX_AGE_NS:
      return False
    self.awaiting = True
    return True

  def _angle_stop_intent_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer):
    from opendbc.car.hyundai.canfd_angle_aol import qualified, temporary_restriction
    from opendbc.car.mazda.stock_aol import qualified as mazda_qualified, temporary_restriction as mazda_restriction
    from opendbc.car.subaru.stock_aol import temporary_restriction as subaru_restriction

    from opendbc.car.hyundai.values import CAR

    # GEN1 Mazda only (stock_aol.qualified); GEN2 is handled by _mazda_restricted_lateral_current.
    ccnc_stop = bool((cs.standstill or 0 <= cs.vEgoRaw <= .3) and cp.openpilotLongitudinalControl and
      cp.carFingerprint in (CAR.KIA_EV9, CAR.HYUNDAI_IONIQ_5_PE) and not cs.accFaulted and not cs.steeringDisengage)
    combined_stop = bool(ccnc_stop and axis.desiredLongitudinal and axis.longitudinalActive)
    pending_stop = bool(ccnc_stop and axis.desiredLongitudinal and not axis.longitudinalActive and not axis.lateralActive)
    subaru_stop = cs.standstill and subaru_restriction(cp, cs)
    if (not (qualified(cp, marked_only=True) or mazda_qualified(cp, marked_only=True) or subaru_stop or ccnc_stop) or
      not subaru_stop_drive_gear(cp, cs.gearShifter, subaru_stop) or
      not (temporary_restriction(cp, cs) or mazda_restriction(cp, cs) or subaru_stop) or cs.steerFaultTemporary or cs.steerFaultPermanent or
      not latched or self.failed or self.paused or self.pending_event or self.retention_started_ns or
      not (self.lateral_only_baseline or ccnc_stop) or not self.lateral_inventory or not self.lateral_baseline_ns or
      not self.session or axis.sessionId != self.session or str(axis.faultReason) != 'none' or
      not producer or producer != self.availability_producer or
      axis.intentProducerSessionId != producer or axis.intentIntegrityEpoch != self.availability_epoch or
      not (axis.desiredLateral or subaru_stop and not axis.lateralActive) or not axis.nativeAcknowledged or
      (axis.desiredLongitudinal or axis.longitudinalActive) and not (combined_stop or pending_stop) or
      not 0 < axis.sourceCarStateMonoTime <= stamp <= now_ns or
      now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS):
      return False
    event_ns = int(sm.logMonoTime['onroadEvents'])
    if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
        not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or
        any(event.immediateDisable or event.softDisable or event.userDisable and
            event.name not in (log.OnroadEvent.EventName.pcmDisable, log.OnroadEvent.EventName.pedalPressed) for event in sm['onroadEvents'])):
      return False
    native = _configured_transport_native(sm, cp, self.session, now_ns,
      require_longitudinal=not pending_stop, allow_restricted_lateral=True)
    if native is None and combined_stop:
      newer = _configured_transport_native(sm, cp, self.session, now_ns,
        require_longitudinal=False, allow_restricted_lateral=True)
      if (newer is not None and newer.pandaInventory and 0 < int(sm.logMonoTime['pandaStates']) < newer.sourcePandaStatesMonoTime and
          all(slot.controlsAllowed for slot, config in zip(newer.pandaInventory, cp.safetyConfigs, strict=True)
              if str(config.safetyModel) not in ('silent', 'noOutput'))):
        native = newer
    expired_request_off = bool(qualified(cp, marked_only=True) and self.source_retention_started_ns and not axis.lateralActive and
      not axis.desiredLongitudinal and not axis.longitudinalActive and
      0 < self.lateral_source_ns <= now_ns <= self.lateral_source_ns + SAFETY_MAX_AGE_NS and
      0 < self.source_retention_started_ns <= now_ns <= self.source_retention_started_ns + SAFETY_MAX_AGE_NS)
    return bool(native is not None and native.pandaInventory and
      (native.requestedLateral or expired_request_off and not native.longitudinalAllowed) and
      (not native.lateralAllowed or subaru_stop and not axis.desiredLateral and not axis.lateralActive) and
      (pending_stop or not native.requestedLongitudinal and not combined_stop or
       combined_stop and native.requestedLongitudinal and native.longitudinalAllowed) and
      native.observedMonoTime >= self.lateral_native_ns and
      (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) == self.lateral_inventory)

  def _mazda_restricted_lateral_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer):
    """Mazda: a panda lateral denial explained by a temporary restriction is not a transport failure.

    Panda withholds lateral while stopped (its vehicle_moving gate), during a TI2 pause and
    outside Drive, and keeps its AOL token. Retain host intent while the restriction holds
    and for RESTRICTION_RELEASE_GRACE_NS after it. This anchors to the session's last
    healthy panda inventory, producer and epoch, not to a recent active-lateral baseline:
    a TI2 pause ending at standstill legitimately clears that baseline. A temporary steering
    fault is itself a restriction, so a pause's first frames are covered before its event
    arrives. Every other check stays: session, freshness, Drive, no permanent fault, no
    disabling event, no longitudinal request. A Mazda denial with no restriction still fails.

    Combined stops (GEN2, openpilot longitudinal): panda withholds lateral at a stop but
    keeps longitudinal, and openpilot holds the car. Retain lateral intent then too, but
    only while the car is stopped (or within the release grace after it was), the axis
    still has longitudinal desired and active, and panda still requests and allows
    longitudinal with controls allowed. A TI2 pause or a low-speed restriction while
    moving with longitudinal engaged is not covered.
    """
    from opendbc.car.mazda.stock_aol import gen2_qualified, temporary_restriction, within_restriction_grace
    from opendbc.car.structs import car
    # GEN2 only: upstream's own GEN1 stock path (retain_pending_restriction and the EPS
    # recovery in temporary_steering) owns GEN1 restrictions.
    combined_stop = bool(axis.desiredLongitudinal and axis.longitudinalActive and not cs.accFaulted and
      (_mazda_combined_stopped(cp, cs) or within_restriction_grace(self.mazda_stopped_ns, now_ns)))
    if (not gen2_qualified(cp, marked_only=True) or not latched or self.failed or self.paused or self.pending_event or
        self.retention_started_ns or cs.steerFaultPermanent or not cs.canValid or cs.canTimeout or
        cs.gearShifter != car.CarState.GearShifter.drive or
        not (temporary_restriction(cp, cs) or combined_stop or within_restriction_grace(self.mazda_restricted_ns, now_ns)) or
        not self.session or str(axis.sessionId) != self.session or str(axis.faultReason) != 'none' or
        not producer or producer != self.mazda_producer or str(axis.intentProducerSessionId) != producer or
        self.mazda_epoch is None or int(axis.intentIntegrityEpoch) != self.mazda_epoch or
        not self.mazda_inventory or not axis.nativeAcknowledged or
        (axis.desiredLongitudinal or axis.longitudinalActive) and not combined_stop or
        not 0 < axis.sourceCarStateMonoTime <= stamp <= now_ns or
        now_ns - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS):
      return False
    event_ns = int(sm.logMonoTime['onroadEvents'])
    if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
        not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or
        any(event.immediateDisable or
            event.softDisable and event.name != log.OnroadEvent.EventName.steerTempUnavailable or
            event.userDisable and event.name not in (log.OnroadEvent.EventName.pcmDisable,
                                                     log.OnroadEvent.EventName.pedalPressed)
            for event in sm['onroadEvents'])):
      return False
    native = _configured_transport_native(sm, cp, self.session, now_ns, allow_restricted_lateral=True)
    if native is None or not native.pandaInventory:
      return False
    if combined_stop:
      longitudinal = native.requestedLongitudinal and native.longitudinalAllowed
    else:
      # Longitudinal withdrawn, or a sample from before the host dropped it at a combined
      # stop (driver cancelled cruise; panda's report lags). A newer sample must agree.
      longitudinal = (not native.requestedLongitudinal and not native.longitudinalAllowed or
                      0 < native.observedMonoTime <= self.mazda_combined_ns)
    retained = bool(longitudinal and not (native.requestedLateral and native.lateralAllowed) and
      (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) == self.mazda_inventory)
    if retained and combined_stop:
      self.mazda_combined_ns = now_ns
    return retained

  def _inactive_gear_source_gap(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer):
    from opendbc.car import structs
    from openpilot.starpilot.car.subaru.aol import known_paddle_pause
    previous = self.signature
    if (not latched or self.failed or self.paused or self.pending_event or self.retention_started_ns or
      self.source_retention_started_ns or not self.ever_lateral_active or previous is None or
      not self.session or cp_identity(cp) != self.cp or previous[0] != self.session or
      previous[7] != self.session or previous[5] != 'none' or any(previous[9:13]) or not previous[13] or
      not producer or previous[14] != producer or
      not 0 < previous[8] <= previous[2] <= self.healthy_feedback_ns <= now_ns or
      now_ns - previous[8] > SAFETY_MAX_AGE_NS or
      (cs.gearShifter not in (structs.CarState.GearShifter.reverse, structs.CarState.GearShifter.neutral) and
       not known_paddle_pause(cp, cs)) or
      not cs.canValid or cs.canTimeout or cs.steerFaultTemporary or cs.steerFaultPermanent or
      cs.accFaulted or cs.vehicleSensorsInvalid or cs.doorOpen or cs.seatbeltUnlatched or
      cs.steeringDisengage or not cs.cruiseState.available or cs.buttonEvents or
      not sm.seen['aolAxisState'] or not sm.alive['aolAxisState'] or sm.valid['aolAxisState'] or
      axis.qualified or axis.sourceCarStateMonoTime != 0 or str(axis.mode) != 'off' or
      axis.desiredLateral or axis.desiredLongitudinal or axis.lateralActive or axis.longitudinalActive or
      axis.nativeAcknowledged or str(axis.faultReason) != 'none' or
      str(axis.sessionId) != self.session or str(axis.faultSessionId) != self.session or
      str(axis.intentProducerSessionId) != producer or int(axis.intentIntegrityEpoch) != previous[15] or
      axis.sequence <= self.sequence or not previous[2] < stamp == axis.observedMonoTime <= now_ns <= axis.validUntilMonoTime or
      axis.validUntilMonoTime - stamp != AXIS_MAX_AGE_NS):
      return False
    event_ns = int(sm.logMonoTime['onroadEvents'])
    allowed = (log.OnroadEvent.EventName.wrongGear, log.OnroadEvent.EventName.reverseGear,
      log.OnroadEvent.EventName.preEnableStandstill, log.OnroadEvent.EventName.pedalPressed,
      log.OnroadEvent.EventName.gasPressedOverride, log.OnroadEvent.EventName.steerOverride,
      log.OnroadEvent.EventName.pcmDisable)
    if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
        not 0 < event_ns == axis.faultEventMonoTime <= stamp or now_ns - event_ns > 1_500_000_000 or
        any(event.name not in allowed or event.immediateDisable or event.softDisable and event.name != log.OnroadEvent.EventName.wrongGear or
            event.userDisable and event.name not in (log.OnroadEvent.EventName.reverseGear,
              log.OnroadEvent.EventName.pedalPressed, log.OnroadEvent.EventName.pcmDisable) for event in sm['onroadEvents'])):
      return False
    native = _healthy_transport_native(sm, cp, cs, self.session, now_ns)
    return bool(native is not None and native.pandaInventory and
      not (native.requestedLateral or native.lateralAllowed or native.requestedLongitudinal or native.longitudinalAllowed) and
      native.observedMonoTime >= self.healthy_native_ns and self.healthy_inventory ==
        (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory)))

  def _inactive_source_pause_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer):
    from openpilot.starpilot.car.subaru.paused_intent import retain_stopped_source_feedback
    if retain_stopped_source_feedback(self, sm, cp, cs, axis, stamp, now_ns, latched=latched, producer=producer):
      return True
    previous = self.signature
    if (not latched or self.failed or self.paused or self.pending_event or self.retention_started_ns or
      self.source_retention_started_ns or not self.ever_lateral_active or previous is None or
      not self.session or cp_identity(cp) != self.cp or previous[0] != self.session or
      previous[7] != self.session or previous[5] != 'none' or not previous[11] or not previous[13] or
      not producer or previous[14] != producer or
      not 0 < previous[8] <= previous[2] <= self.healthy_feedback_ns <= now_ns or
      now_ns - previous[8] > SAFETY_MAX_AGE_NS or
      not forward_gear_allowed(cp, cs.gearShifter) or
      not cs.canValid or cs.canTimeout or cs.steerFaultTemporary or cs.steerFaultPermanent or
      cs.accFaulted or cs.vehicleSensorsInvalid or cs.doorOpen or cs.seatbeltUnlatched or
      cs.steeringDisengage or not cs.cruiseState.available or cs.buttonEvents or
      not sm.seen['aolAxisState'] or not sm.alive['aolAxisState'] or not sm.valid['aolAxisState'] or
      not axis.qualified or axis.sourceCarStateMonoTime != 0 or str(axis.mode) != 'off' or
      axis.desiredLateral or axis.desiredLongitudinal or axis.lateralActive or axis.longitudinalActive or
      axis.nativeAcknowledged or str(axis.faultReason) != 'availabilityPause' or
      str(axis.sessionId) != self.session or str(axis.faultSessionId) != self.session or
      str(axis.intentProducerSessionId) != producer or int(axis.intentIntegrityEpoch) != previous[15] or
      axis.sequence <= self.sequence or not previous[2] < stamp == axis.observedMonoTime <= now_ns <= axis.validUntilMonoTime or
      axis.validUntilMonoTime - stamp != AXIS_MAX_AGE_NS or not 0 < axis.faultEventMonoTime <= stamp):
      return False
    event_ns = int(sm.logMonoTime['onroadEvents'])
    events = sm['onroadEvents']
    matched = event_ns == axis.faultEventMonoTime
    stock_user = stock_lateral_user_event(cp)
    stock_expiry = bool(cp.pcmCruise and not cp.openpilotLongitudinalControl and
      previous[9] and not previous[10] and not previous[12] and previous[4] < stamp and
      not cs.cruiseState.enabled and not cs.brakePressed and not cs.regenBraking)
    if stock_expiry:
      events = [event for event in events if not (event.name == stock_user and event.userDisable and
        not event.softDisable and not event.immediateDisable)]
    if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
        not 0 < event_ns <= now_ns or now_ns - event_ns > 1_500_000_000 or
        (not host_source_availability_only(events) if matched else
         any(event.immediateDisable or event.softDisable or event.userDisable for event in events))):
      return False
    native = _healthy_transport_native(sm, cp, cs, self.session, now_ns)
    if native is None or not native.pandaInventory:
      return False
    granted = bool(native.requestedLateral and native.lateralAllowed and
      native.requestedLongitudinal == previous[12] and native.longitudinalAllowed == previous[12])
    withdrawn = not (native.requestedLateral or native.lateralAllowed or native.requestedLongitudinal or native.longitudinalAllowed)
    return bool((granted or withdrawn) and native.observedMonoTime >= self.healthy_native_ns and
      self.healthy_inventory == (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory)))

  def observe(self, sm, cp, cs, now_ns, *, latched=True, cancel_source_ns=0, brake_source_ns=0,
              gm_withdrawal_source_ns=0, intent_producer_session='', main_arm_ns=0, startup_calibration_pending=False, intent_paused=False):
    self.ordinary_warning_qualified = False
    self.temporary_host_qualified = False
    self.subaru_main_retained_native_ns = 0
    self.volkswagen_reverse_retained_native_ns = 0
    self.honda_eps_retained_native_ns = 0
    self.qualified = False
    self.awaiting = False
    self.retention_qualified = False
    self.retention_pending = False
    # Read only by _mazda_restricted_lateral_current, which is GEN2-only. The model
    # check is a cheap frozenset test; full GEN2 admission is checked where it is read.
    if getattr(cp, 'brand', None) == 'mazda' and cp.carFingerprint in MAZDA_GEN2_CARS:
      from opendbc.car.mazda.stock_aol import temporary_restriction as mazda_restriction
      if mazda_restriction(cp, cs):
        self.mazda_restricted_ns = now_ns
      if _mazda_combined_stopped(cp, cs):
        self.mazda_stopped_ns = now_ns
    try:
      axis = sm['aolAxisState']
      same_cp = cp_identity(cp) == self.cp
      if not latched or not same_cp or self.session and str(axis.sessionId) != self.session:
        self.fit_eps_intent = self.fit_eps_grant = None
        self.ordinary_warning_retained = False
        self.ordinary_brake_proof = None
        self.volkswagen_brake_event = None
        self.ford_cancel = None
        self.ordinary_warning_pending_baseline = None
        self.temporary_eps_event_ns = 0
        self.mazda_restriction_ns = 0
        self.hkg_eps_join_until_ns = 0
        self.ccnc_main_off_source_ns = 0
        self.cold_park_waiting = False
        self.cold_main_sparse_waiting = False
        self.subaru_braked_main = None
        self.subaru_paddle_denial = None
        self.subaru_paddle_eps_ns = 0
        self.subaru_eps_brake_event_ns = 0
      stamp = int(sm.logMonoTime['aolAxisState'])
      reason = str(axis.faultReason)
      signature = (str(axis.sessionId), int(axis.sequence), stamp, int(axis.observedMonoTime),
        int(axis.validUntilMonoTime), reason, int(axis.faultEventMonoTime), str(axis.faultSessionId),
        int(axis.sourceCarStateMonoTime), bool(axis.lateralActive), bool(axis.longitudinalActive),
        bool(axis.desiredLateral), bool(axis.desiredLongitudinal), bool(axis.nativeAcknowledged),
        str(getattr(axis, 'intentProducerSessionId', '')), int(getattr(axis, 'intentIntegrityEpoch', 0)))
      current = bool(sm.seen['aolAxisState'] and sm.valid['aolAxisState'] and sm.alive['aolAxisState'] and
        axis.qualified and axis.sessionId and axis.sequence > 0 and stamp == axis.observedMonoTime and
        0 < stamp <= now_ns <= axis.validUntilMonoTime and now_ns - stamp <= AXIS_MAX_AGE_NS and
        axis.validUntilMonoTime - stamp <= AXIS_MAX_AGE_NS and axis.faultSessionId == axis.sessionId and
        same_cp)
      continuity = bool(not self.session or axis.sessionId == self.session and
        (axis.sequence > self.sequence or axis.sequence == self.sequence and signature == self.signature))
      if cp.brand == 'ford' and latched and current and continuity and cs.buttonEvents and self.ford_cancel is None:
        from opendbc.car import structs
        from openpilot.starpilot.car.ford.aol import qualified as ford_qualified
        if (cp.openpilotLongitudinalControl and ford_qualified(cp, marked_only=True) and
            cs.canValid and not cs.canTimeout and cs.cruiseState.enabled and axis.longitudinalActive and
            self.lateral_inventory and self.session and intent_producer_session == self.availability_producer and
            signature[14:16] == (intent_producer_session, self.availability_epoch) and
            any(b.type == structs.CarState.ButtonEvent.Type.cancel and b.pressed for b in cs.buttonEvents)):
          # The parsed edge can precede both the cruise-off event and native echo.
          self.ford_cancel = (now_ns, self.session, intent_producer_session, int(axis.intentIntegrityEpoch))
      pending_paddle = self.subaru_paddle_denial
      if pending_paddle is not None and not pending_paddle[3] and (
          not current or not continuity or now_ns - pending_paddle[0] > AXIS_MAX_AGE_NS):
        self.subaru_paddle_denial = None
        self.failed = True
        return True
      if not current and continuity and cp.brand == 'subaru':
        from openpilot.starpilot.car.subaru.aol import retain_stopped_intent
        if retain_stopped_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session, signature=signature):
          return False
      if not current and continuity and self._inactive_gear_source_gap(sm, cp, cs, axis, stamp, now_ns, latched=latched,
          producer=intent_producer_session):
        return False
      if current and continuity and reason == 'availabilityPause' and self._inactive_source_pause_current(
          sm, cp, cs, axis, stamp, now_ns, latched=latched, producer=intent_producer_session):
        self.retention_qualified = int(sm.logMonoTime['onroadEvents']) == axis.faultEventMonoTime
        self.retention_pending = not self.retention_qualified
        return False
      from openpilot.starpilot.car.gm.aol import sdgm_alpha_lateral_owner
      if (latched and current and continuity and self.signature is not None and
          signature[14:16] != self.signature[14:16] and sdgm_alpha_lateral_owner(cp)):
        self.failed = True
        return True
      if ((self.cold_main_wait_ns or self.cold_park_waiting) and current and continuity and self.signature is not None and
          signature[14:16] != self.signature[14:16]):
        self.failed = True
        return True
      if (cp.brand == 'gm' and current and continuity and latched and not self.failed and
          not self.ever_lateral_active and not self.pending_event and reason == 'none' and
          axis.nativeAcknowledged and not any(signature[9:13]) and intent_producer_session and signature[14] == intent_producer_session and
          (self.signature is None or signature[14:16] == self.signature[14:16]) and
          0 < axis.sourceCarStateMonoTime <= stamp and now_ns - axis.sourceCarStateMonoTime <= AXIS_MAX_AGE_NS):
        from openpilot.starpilot.car.gm.aol import cold_park_readiness
        native = _healthy_transport_native(sm, cp, cs, str(axis.sessionId), now_ns)
        event_ns = int(sm.logMonoTime['onroadEvents'])
        if (axis.faultEventMonoTime == event_ns and sm.seen['onroadEvents'] and
            sm.valid['onroadEvents'] and sm.alive['onroadEvents'] and 0 < event_ns <= stamp and now_ns - event_ns <= 1_500_000_000 and
            cold_park_readiness(cp, cs, native, sm['onroadEvents'])):
          self.cold_park_waiting = True
          self.session = str(axis.sessionId)
          self.sequence, self.signature = int(axis.sequence), signature
          self.temporary_host_qualified = True
          return False
      if cp.brand == 'subaru' and latched and current and continuity:
        from openpilot.starpilot.car.subaru.aol import retain_braked_main_intent
        if retain_braked_main_intent(self, sm, cp, cs, axis, now_ns, arm_ns=main_arm_ns, producer=intent_producer_session):
          self.session = str(axis.sessionId)
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      if cp.brand == 'ford' and latched:
        from openpilot.starpilot.car.ford.command_pause import retain_command_pause_intent, retain_gear_withdrawal_intent
        if (retain_command_pause_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session) or
            retain_gear_withdrawal_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session)):
          return False
      if (cp.brand == 'chrysler' and current and continuity and latched and not self.failed and not self.ever_lateral_active):
        from openpilot.starpilot.car.chrysler.aol import cold_calibration_intent_current
        native = _healthy_transport_native(sm, cp, cs, str(axis.sessionId), now_ns)
        if cold_calibration_intent_current(self, sm, cp, cs, axis, native, now_ns, pending=startup_calibration_pending, producer=intent_producer_session):
          self.session = str(axis.sessionId)
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      if cp.brand == 'hyundai' and current and continuity:
        from openpilot.starpilot.car.hyundai.aol import retain_stopped_eps_arm
        if retain_stopped_eps_arm(self, sm, cp, cs, axis, now_ns, latched=latched, arm_ns=main_arm_ns, producer=intent_producer_session):
          self.session = str(axis.sessionId)
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      if current and continuity and 0 < main_arm_ns <= now_ns <= main_arm_ns + AXIS_MAX_AGE_NS:
        from openpilot.starpilot.car.gm.aol import prior_main_off_intent_current
        if prior_main_off_intent_current(self, sm, cp, cs, axis, now_ns, latched=latched, main_arm_ns=main_arm_ns, producer=intent_producer_session):
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      if cp.brand == 'gm' and current and continuity and latched:
        from openpilot.starpilot.car.gm.aol import cold_gm_main_intent_current
        native = (_healthy_transport_native(sm, cp, cs, str(axis.sessionId), now_ns) if cp.brand == 'gm' else None)
        if cold_gm_main_intent_current(self, sm, cp, cs, axis, native, now_ns, producer=intent_producer_session):
          self.session = str(axis.sessionId)
          self.sequence, self.signature = int(axis.sequence), signature
          if axis.sourceCarStateMonoTime > 0:
            self.cold_main_source_ns = int(axis.sourceCarStateMonoTime)
          event_ns = int(sm.logMonoTime['onroadEvents'])
          if not self.cold_main_wait_ns:
            self.cold_main_wait_ns = event_ns
          self.cold_main_sparse_waiting |= now_ns - event_ns > AXIS_MAX_AGE_NS
          self.temporary_host_qualified = True
          return False
      if (cp.brand == 'gm' and current and continuity and latched and not self.failed and
          not self.ever_lateral_active and not self.pending_event):
        from openpilot.starpilot.car.gm.aol import cold_main_readiness
        native = _healthy_transport_native(sm, cp, cs, str(axis.sessionId), now_ns)
        event_ns = int(sm.logMonoTime['onroadEvents'])
        recovering = bool(reason == 'none' and axis.desiredLateral and not axis.desiredLongitudinal and
          not axis.lateralActive and not axis.longitudinalActive and axis.nativeAcknowledged and 0 < self.cold_main_wait_ns <= now_ns and
          (self.cold_main_sparse_waiting or now_ns <= self.cold_main_wait_ns + SAFETY_MAX_AGE_NS) and
          0 < axis.sourceCarStateMonoTime <= stamp and now_ns - axis.sourceCarStateMonoTime <= AXIS_MAX_AGE_NS)
        if ((reason == 'availabilityPause' and not any(signature[9:13]) or recovering) and
            intent_producer_session and signature[14] == intent_producer_session and
            (self.signature is None or signature[14:16] == self.signature[14:16]) and axis.faultEventMonoTime == event_ns and sm.seen['onroadEvents'] and
            sm.valid['onroadEvents'] and sm.alive['onroadEvents'] and 0 < event_ns <= stamp and now_ns - event_ns <= AXIS_MAX_AGE_NS and
            (axis.sourceCarStateMonoTime != 0 or not (cp.pcmCruise and not cp.openpilotLongitudinalControl) or
             0 < self.cold_main_source_ns <= stamp <= now_ns <= self.cold_main_source_ns + SAFETY_MAX_AGE_NS) and
            cold_main_readiness(cp, cs, native, sm['onroadEvents'], recovering=recovering)):
          if recovering:
            self.cold_main_wait_ns = 0
            self.cold_main_source_ns = 0
            self.cold_main_sparse_waiting = False
          else:
            self.cold_main_wait_ns = event_ns
          self.session = str(axis.sessionId)
          self.sequence, self.signature = int(axis.sequence), signature
          self.temporary_host_qualified = True
          return False
      if (self.cold_main_wait_ns and current and continuity and reason == 'none' and
          axis.nativeAcknowledged and axis.desiredLateral and not axis.lateralActive):
        event_ns = int(sm.logMonoTime['onroadEvents'])
        recovery_ahead = bool(sm.seen['onroadEvents'] and sm.valid['onroadEvents'] and
          sm.alive['onroadEvents'] and 0 < event_ns < axis.faultEventMonoTime <= stamp and now_ns - event_ns <= AXIS_MAX_AGE_NS)
        if not recovery_ahead:
          self.failed = True
          return True
      if current and continuity and (self._mazda_restricted_lateral_current(sm, cp, cs, axis, stamp, now_ns,
          latched=latched, producer=intent_producer_session) or
          self._angle_stop_intent_current(sm, cp, cs, axis, stamp, now_ns,
          latched=latched, producer=intent_producer_session)):
        previous = self.signature
        if (cp.brand == 'hyundai' and not axis.lateralActive and previous is not None and previous[9] and previous[11] and previous[13] and
            0 < previous[8] <= previous[2] <= now_ns <= previous[4] and now_ns - previous[8] <= AXIS_MAX_AGE_NS):
          self.hkg_eps_join_until_ns = min(previous[4], self.lateral_source_ns + AXIS_MAX_AGE_NS)
        self.sequence, self.signature = int(axis.sequence), signature
        return False
      if current and continuity and (reason == 'critical' or self.lag_withdrawal_ns and not axis.lateralActive or
          getattr(sm, 'updated', {}).get('onroadEvents', False)) and self._temporary_lag_intent_current(sm, cp, cs, axis, stamp, now_ns,
          latched=latched, producer=intent_producer_session, signature=signature):
        self.sequence, self.signature = int(axis.sequence), signature
        return False
      if (cp.brand == 'gm' and self.lag_withdrawal_ns and current and continuity and reason == 'none' and
          axis.desiredLateral and not axis.lateralActive):
        self.failed = True
        return True
      if cp.brand == 'volkswagen' and current and continuity:
        from openpilot.starpilot.car.volkswagen.aol import retain_eps_recovery
        if retain_eps_recovery(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session):
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      if self.volkswagen_brake_event is not None and (
          now_ns - self.volkswagen_brake_event[0] > AXIS_MAX_AGE_NS or
          int(sm.logMonoTime['onroadEvents']) != self.volkswagen_brake_event[1]):
        self.volkswagen_brake_event = None
      if (cp.brand == 'volkswagen' and (cs.brakePressed or self.volkswagen_brake_event is not None) and current and continuity and
          any(event.name == log.OnroadEvent.EventName.pedalPressed and event.userDisable for event in sm['onroadEvents'])):
        brake_native = self._native_long_withdrawal_lateral_current(sm, cp, cs, axis, now_ns,
          latched=latched, producer=intent_producer_session)
        if brake_native is not None:
          self.lateral_baseline_ns = stamp
          self.lateral_source_ns = int(axis.sourceCarStateMonoTime)
          self.lateral_native_ns = int(brake_native.observedMonoTime)
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      if current and continuity and self._ordinary_warning_intent_current(sm, cp, cs, axis, stamp, now_ns,
          latched=latched, producer=intent_producer_session):
        self.ordinary_warning_qualified = any(event.softDisable for event in sm['onroadEvents'])
        self.sequence, self.signature = int(axis.sequence), signature
        return False
      if current and continuity and self._temporary_host_intent_current(sm, cp, cs, axis, stamp, now_ns,
          latched=latched, producer=intent_producer_session):
        self.sequence, self.signature = int(axis.sequence), signature
        return False
      if (cp.brand == 'ford' and current and continuity and
          self._ford_gas_release_eps_join_current(sm, cp, cs, axis, stamp, now_ns, latched=latched, producer=intent_producer_session)):
        return False
      if cp.brand == 'ford' and current and continuity:
        from openpilot.starpilot.car.ford.physical_pause import retain_physical_pause_intent
        if retain_physical_pause_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session):
          return False
      if cp.brand == 'subaru' and current and continuity:
        from openpilot.starpilot.car.subaru.paused_intent import retain_paddle_denial, retain_paused_restriction
        pending_paddle = self.subaru_paddle_denial
        if retain_paddle_denial(self, sm, cp, cs, axis, stamp, now_ns, latched=latched, producer=intent_producer_session):
          self.sequence, self.signature = int(axis.sequence), signature
          return False
        if pending_paddle is not None and not pending_paddle[3]:
          self.failed = True
          return True
        if retain_paused_restriction(self, sm, cp, cs, axis, stamp, now_ns, latched=latched, producer=intent_producer_session):
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      fit_eps_retained = False
      if cp.carFingerprint == 'HONDA_FIT' and current and continuity:
        from openpilot.starpilot.aol.temporary_steering import retain_fit_eps_intent
        fit_eps_retained = retain_fit_eps_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session)
      if current and continuity and self._temporary_steering_intent_current(sm, cp, cs, axis, stamp, now_ns,
          latched=latched, producer=intent_producer_session, signature=signature):
        self.sequence, self.signature = int(axis.sequence), signature
        return False
      if cp.brand == 'mazda' and not axis.lateralActive and current and continuity:
        from openpilot.starpilot.car.mazda.aol import retain_pending_restriction
        if retain_pending_restriction(self, sm, cp, cs, axis, stamp, now_ns, latched=latched, producer=intent_producer_session):
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      if cp.brand == 'honda' and current and continuity:
        from openpilot.starpilot.aol.temporary_steering import honda_eps_recovery_intent_current
        if honda_eps_recovery_intent_current(self, sm, cp, cs, axis, stamp, now_ns, latched=latched, producer=intent_producer_session):
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      if fit_eps_retained:
        self.sequence, self.signature = int(axis.sequence), signature
        return False
      if cp.brand == 'volkswagen' and current and continuity:
        from openpilot.starpilot.car.volkswagen.aol import retain_reverse_withdrawal
        if retain_reverse_withdrawal(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session):
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      if cp.brand == 'honda' and current and continuity:
        from opendbc.car.honda.stock_aol import qualified as honda_stock_qualified
        from openpilot.starpilot.aol.reverse_intent import retain_reverse_intent

        if retain_reverse_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session,
            qualified_cp=honda_stock_qualified(cp, marked_only=True), extra_user_events=(log.OnroadEvent.EventName.cruiseDisabled,),
            informational_events=(log.OnroadEvent.EventName.userBookmarkNotPaired,), allow_withdrawal_join=True):
          return False
      if cp.brand == 'mazda' and current and continuity:
        from opendbc.car.mazda.stock_aol import admitted as mazda_admitted
        from openpilot.starpilot.aol.reverse_intent import retain_reverse_intent

        if retain_reverse_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session,
            qualified_cp=mazda_admitted(cp, marked_only=True),
            informational_events=(log.OnroadEvent.EventName.userBookmarkNotPaired,), allow_withdrawal_join=True):
          return False
      if cp.brand == 'rivian' and current and continuity:
        from opendbc.car.rivian.stock_aol import qualified as rivian_qualified
        from openpilot.starpilot.aol.reverse_intent import retain_reverse_intent

        if retain_reverse_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session,
            qualified_cp=rivian_qualified(cp, marked_only=True),
            informational_events=(log.OnroadEvent.EventName.userBookmarkNotPaired,), allow_withdrawal_join=True):
          return False
      if cp.brand == 'nissan' and current and continuity:
        from openpilot.starpilot.car.nissan.aol import qualified as nissan_qualified
        from openpilot.starpilot.aol.reverse_intent import retain_reverse_intent

        if retain_reverse_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session,
            qualified_cp=nissan_qualified(cp, marked_only=True),
            informational_events=(log.OnroadEvent.EventName.userBookmarkNotPaired,), allow_withdrawal_join=True):
          return False
      if cp.brand == 'subaru' and current and continuity:
        from opendbc.car.subaru.stock_aol import qualified as subaru_qualified
        from openpilot.starpilot.aol.reverse_intent import retain_reverse_intent

        if retain_reverse_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session,
            qualified_cp=subaru_qualified(cp, marked_only=True),
            informational_events=(log.OnroadEvent.EventName.userBookmarkNotPaired,), allow_withdrawal_join=True):
          return False
      if cp.brand == 'ford' and current and continuity:
        from openpilot.starpilot.car.ford.reverse_intent import retain_reverse_intent
        from openpilot.starpilot.car.ford.gas_override import retained_gas_lateral_native

        if retain_reverse_intent(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session):
          return False
        gas_native = retained_gas_lateral_native(self, sm, cp, cs, axis, now_ns, latched=latched, producer=intent_producer_session)
        if gas_native is not None:
          self.lateral_baseline_ns = stamp
          self.lateral_source_ns = int(axis.sourceCarStateMonoTime)
          self.lateral_native_ns = int(gas_native.observedMonoTime)
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      honda_driver_pending = bool(cp.brand == 'honda' and not current and continuity and signature == self.signature and
        (self.honda_brake_ns or self.honda_cancel_ns) and not cs.buttonEvents and
        cs.cruiseState.available and not cs.doorOpen and not cs.vehicleSensorsInvalid and not cs.steeringDisengage and
        not cs.regenBraking and
        sm.seen['aolAxisState'] and sm.valid['aolAxisState'] and sm.alive['aolAxisState'] and
        axis.qualified and str(axis.faultSessionId) == self.session and same_cp and
        0 < stamp == axis.observedMonoTime < axis.validUntilMonoTime < now_ns)
      brake_native = (self._honda_brake_lateral_current(sm, cp, cs, axis, now_ns,
        latched=latched, brake_source_ns=brake_source_ns) if (current or honda_driver_pending) and continuity else None)
      if brake_native is None and (current or honda_driver_pending) and continuity:
        brake_native = self._honda_cancel_lateral_current(sm, cp, cs, axis, now_ns, latched=latched, cancel_source_ns=cancel_source_ns)
      if brake_native is not None:
        self.healthy_feedback_ns = stamp
        self.healthy_native_ns = int(brake_native.observedMonoTime)
        self.sequence, self.signature = int(axis.sequence), signature
        return False
      if current and continuity and (gm_withdrawal_source_ns or self.gm_withdrawal_ns):
        from openpilot.starpilot.car.gm.aol import retained_physical_longitudinal_intent
        gm_native = retained_physical_longitudinal_intent(self, sm, cp, cs, axis, now_ns,
          latched=latched, source_ns=gm_withdrawal_source_ns, producer=intent_producer_session)
        if gm_native is not None:
          self.healthy_feedback_ns = stamp
          self.healthy_native_ns = int(gm_native.observedMonoTime)
          self.sequence, self.signature = int(axis.sequence), signature
          return False
      if self._source_availability_retention(sm, cp, cs, axis, stamp, now_ns,
          latched=latched, continuity=continuity, producer=intent_producer_session, signature=signature):
        self.sequence, self.signature = int(axis.sequence), signature
        return False
      if not self.failed and self._availability_retention(sm, cp, cs, axis, stamp, now_ns,
          latched=latched, current=current, continuity=continuity, intent_producer_session=intent_producer_session):
        self.sequence, self.signature = int(axis.sequence), signature
        return False
      if self._availability_recovery_current(sm, cp, cs, axis, stamp, now_ns,
          latched=latched, current=current, continuity=continuity, producer=intent_producer_session):
        self.retention_started_ns = self.retention_event_ns = 0
        self.retention_verified = False
      if self.retention_started_ns:
        self.retention_started_ns = self.retention_event_ns = 0
        self.retention_verified = False
        self.failed = True
        self.lateral_only_baseline = False
        return True
      if reason != 'availabilityPause' and not availability_only(sm['onroadEvents']):
        self.retention_started_ns = self.retention_event_ns = 0
        self.retention_verified = False
      native = _healthy_transport_native(sm, cp, cs, str(axis.sessionId), now_ns)
      if (native is None and intent_paused and cs.canValid and not cs.canTimeout and
          not cs.steerFaultPermanent and not any(signature[9:13])):
        native = _configured_transport_native(sm, cp, str(axis.sessionId), now_ns,
          require_longitudinal=not (cp.brand == 'ford' and cs.brakePressed))
      from opendbc.car import structs
      previous = self.signature
      from openpilot.starpilot.car.volkswagen.aol import manual_mqb_cancel_join
      vw_reverse_brake = (cp.brand == 'volkswagen' and cs.gearShifter == structs.CarState.GearShifter.reverse and
                          cs.brakePressed and manual_mqb_cancel_join(cp))
      inactive = bool(not self.failed and self.session and previous is not None and
        previous[5] == 'none' and previous[14:16] == signature[14:16] and
        intent_producer_session and signature[14] == intent_producer_session and
        (intent_paused or bool(getattr(self, 'temporary_eps_event_ns', 0)) or not any(previous[9:13])) and
        str(axis.mode) == 'off' and not any(signature[9:13]) and
        cs.cruiseState.available and not cs.accFaulted and not cs.vehicleSensorsInvalid and
        not cs.doorOpen and not cs.steeringDisengage and
        (forward_gear_allowed(cp, cs.gearShifter) or
         intent_paused and cs.gearShifter in (structs.CarState.GearShifter.reverse, structs.CarState.GearShifter.neutral)) and
        sm.seen['onroadEvents'] and sm.valid['onroadEvents'] and sm.alive['onroadEvents'] and
        0 < int(sm.logMonoTime['onroadEvents']) <= now_ns and
        now_ns - int(sm.logMonoTime['onroadEvents']) <= 1_500_000_000 and
        all(not event.immediateDisable and
            (not event.softDisable or intent_paused and event.name in (log.OnroadEvent.EventName.wrongGear, log.OnroadEvent.EventName.steerTempUnavailable) or
             cs.seatbeltUnlatched and event.name == log.OnroadEvent.EventName.seatbeltNotLatched and event.noEntry and not event.userDisable) and
            (not event.userDisable or event.name in
             (log.OnroadEvent.EventName.pcmDisable, log.OnroadEvent.EventName.buttonCancel, log.OnroadEvent.EventName.reverseGear) or intent_paused and
             (event.name == log.OnroadEvent.EventName.wrongGear or (cp.brand == 'ford' and cs.brakePressed or vw_reverse_brake) and
              event.name == log.OnroadEvent.EventName.pedalPressed)) for event in sm['onroadEvents']) and
        native is not None and native.pandaInventory and self.healthy_inventory ==
          (native.pandaSerial, tuple(slot.hardwareSerial for slot in native.pandaInventory)) and
        not native.requestedLateral and not native.lateralAllowed and
        not native.requestedLongitudinal and not native.longitudinalAllowed)
      from openpilot.starpilot.car.gm.aol import main_off_idle_native_baseline
      gm_main_off = bool(not latched and current and continuity and
        sm.seen['onroadEvents'] and sm.valid['onroadEvents'] and sm.alive['onroadEvents'] and
        0 < int(sm.logMonoTime['onroadEvents']) <= now_ns and
        now_ns - int(sm.logMonoTime['onroadEvents']) <= 1_500_000_000 and
        axis.faultEventMonoTime == int(sm.logMonoTime['onroadEvents']) and
        main_off_idle_native_baseline(cp, cs, axis, native, sm['onroadEvents'], producer=intent_producer_session))
      baseline = bool(reason == 'none' and (axis.nativeAcknowledged or inactive or gm_main_off) and
        0 < axis.sourceCarStateMonoTime <= stamp and
        stamp - axis.sourceCarStateMonoTime <= AXIS_MAX_AGE_NS)
      if native is None and latched and current and continuity and baseline:
        native = _newer_combined_intent_native(sm, cp, cs, axis, now_ns)
      from opendbc.car.volkswagen.long_aol import qualified as volkswagen_long_qualified
      if (current and continuity and baseline and volkswagen_long_qualified(cp, marked_only=True) and
          self._longitudinal_cancel_current(sm, cp, cs, axis, now_ns, latched=latched,
            cancel_source_ns=cancel_source_ns, withdrawal_required=False) is not None):
        self.longitudinal_cancel_ns = self.last_cancel_source_ns = int(cancel_source_ns)
      lateral_native = (self._native_long_withdrawal_lateral_current(sm, cp, cs, axis, now_ns,
        latched=latched, producer=intent_producer_session)
        if native is None and current and continuity and baseline else None)
      first_ford_grant = (self._first_ford_gas_lateral_grant(sm, cp, cs, axis, now_ns,
        latched=latched, producer=intent_producer_session)
        if native is None and lateral_native is None and current and continuity and baseline else None)
      if first_ford_grant is not None:
        lateral_native = first_ford_grant
        self.availability_producer = str(axis.intentProducerSessionId)
        self.availability_epoch = int(axis.intentIntegrityEpoch)
        self.lateral_inventory = (lateral_native.pandaSerial, tuple(slot.hardwareSerial for slot in lateral_native.pandaInventory))
        self.ever_lateral_active = True
      if lateral_native is not None:
        from openpilot.starpilot.car.hyundai.aol import qualified_ccnc_long_aol
        if not cs.cruiseState.available and qualified_ccnc_long_aol(cp, marked_only=True):
          self.ccnc_main_off_source_ns = now_ns
        self.source_retention_started_ns = 0
        self.lateral_baseline_ns = stamp
        self.lateral_source_ns = int(axis.sourceCarStateMonoTime)
        self.lateral_native_ns = int(lateral_native.observedMonoTime)
        self.sequence, self.signature = int(axis.sequence), signature
        return False
      transport_healthy = native is not None
      cancel_native = (self._longitudinal_cancel_current(sm, cp, cs, axis, now_ns, latched=latched, cancel_source_ns=cancel_source_ns)
        if current and continuity and baseline and not transport_healthy else None)
      if (not current and continuity and signature == self.signature and same_cp and
          cp.brand == 'volkswagen' and manual_mqb_cancel_join(cp) and
          0 < self.longitudinal_cancel_ns <= int(sm.logMonoTime['onroadEvents']) <= now_ns and
          now_ns - self.longitudinal_cancel_ns <= AXIS_MAX_AGE_NS and
          sm.seen['aolAxisState'] and sm.valid['aolAxisState'] and sm.alive['aolAxisState'] and
          0 < stamp == axis.observedMonoTime <= axis.validUntilMonoTime < now_ns and
          latched and not self.failed and not self.paused and not self.pending_event and
          intent_producer_session == self.availability_producer == axis.intentProducerSessionId and
          axis.intentIntegrityEpoch == self.availability_epoch and axis.lateralActive and axis.nativeAcknowledged and
          reason == 'none' and cs.cruiseState.available and not cs.accFaulted and not cs.steeringDisengage and
          not cs.doorOpen and not cs.seatbeltUnlatched and forward_gear_allowed(cp, cs.gearShifter) and
          sm.seen['onroadEvents'] and sm.valid['onroadEvents'] and sm.alive['onroadEvents'] and
          any(event.userDisable and event.name == log.OnroadEvent.EventName.buttonCancel for event in sm['onroadEvents']) and
          all(not (event.immediateDisable or event.softDisable or
                   event.userDisable and event.name != log.OnroadEvent.EventName.buttonCancel) for event in sm['onroadEvents'])):
        # The old axis output is expired. Card only retains the driver latch
        # while the fresh physical Cancel and native LONG withdrawal join.
        cancel_ack = independent_lateral_health(sm, cp, cs, self.session, now_ns)
        if (cancel_ack is not None and not cancel_ack.longitudinalAllowed and
            cancel_ack.observedMonoTime >= self.lateral_native_ns and cancel_ack.pandaInventory and
            (cancel_ack.pandaSerial, tuple(slot.hardwareSerial for slot in cancel_ack.pandaInventory)) == self.lateral_inventory):
          return False
      if self._event_first_retention(sm, cp, axis, stamp, now_ns, latched=latched, signature=signature, native=native):
        return False
      current = bool(current and (transport_healthy or cancel_native is not None))
      if current and baseline and not latched:
        # Healthy idle ends cold MAIN recovery; cleared wait cannot block requests.
        self.cold_main_wait_ns = 0
        self.cold_main_source_ns = 0
        self.cold_main_sparse_waiting = False
        self.cold_park_waiting = False
        self.temporary_eps_event_ns = 0
        self.session = ''
        self.pending_event = 0
        self.failed = False
        self.longitudinal_cancel_ns = 0
        continuity = True
      if self.failed:
        self.longitudinal_cancel_ns = 0
        return True
      if cancel_native is not None:
        if not self.longitudinal_cancel_ns:
          self.longitudinal_cancel_ns = int(cancel_source_ns)
          self.last_cancel_source_ns = int(cancel_source_ns)
        self.lateral_baseline_ns = now_ns
        self.lateral_source_ns = int(axis.sourceCarStateMonoTime)
        self.lateral_native_ns = int(cancel_native.observedMonoTime)
        self.sequence = int(axis.sequence)
        self.signature = signature
        return False
      if transport_healthy:
        if self.ford_cancel is not None and (
            now_ns - self.ford_cancel[0] > SAFETY_MAX_AGE_NS or
            native is not None and not native.requestedLongitudinal):
          self.ford_cancel = None
        if not latched or native is not None and not native.requestedLongitudinal:
          self.gm_withdrawal_ns = 0
        if native is not None and not native.requestedLongitudinal:
          self.honda_brake_ns = 0
          self.honda_cancel_ns = 0
        if (not latched or native is not None and not native.requestedLongitudinal or
            self.longitudinal_cancel_ns and now_ns - self.longitudinal_cancel_ns > SAFETY_MAX_AGE_NS):
          self.longitudinal_cancel_ns = 0
      if not current or not continuity or reason not in ('none', 'transportPause'):
        self.longitudinal_cancel_ns = 0
        hard = (self.paused or bool(self.pending_event) or reason == 'critical' or bool(self.session and (latched or not continuity)))
        self.paused = False
        self.pending_event = 0
        self.failed = hard
        self.lateral_only_baseline = bool(self.lateral_only_baseline and not hard)
        return hard
      known = bool(self.session)
      if reason == 'none':
        if not baseline:
          hard = self.paused or bool(self.pending_event) or bool(self.session and latched)
          self.paused = False
          self.pending_event = 0
          self.failed = hard
          self.lateral_only_baseline = bool(self.lateral_only_baseline and not hard)
          return hard
        event_ns = int(sm.logMonoTime['onroadEvents'])
        faults = [e for e in sm['onroadEvents'] if e.immediateDisable or e.softDisable]
        isolated = bool(len(faults) == 1 and faults[0].name == log.OnroadEvent.EventName.controlsMismatch and faults[0].immediateDisable)
        if known and isolated and sm.valid['onroadEvents'] and 0 < axis.faultEventMonoTime < event_ns <= now_ns:
          if not self.pending_event:
            self.pending_event = event_ns
          if event_ns != self.pending_event or now_ns - self.pending_event > AXIS_MAX_AGE_NS:
            self.pending_event = 0
            self.paused = False
            self.failed = True
            self.lateral_only_baseline = False
            return True
          self.awaiting = True
          return False
        if self.pending_event:
          self.pending_event = 0
          self.paused = False
          self.failed = True
          self.lateral_only_baseline = False
          return True
        cancel_pending = self._longitudinal_cancel_current(sm, cp, cs, axis, now_ns, latched=latched,
          cancel_source_ns=cancel_source_ns, withdrawal_required=False)
        if cancel_pending is not None:
          self.longitudinal_cancel_ns = int(cancel_source_ns)
          self.last_cancel_source_ns = int(cancel_source_ns)
        self.source_retention_started_ns = 0
        self.healthy_feedback_ns = now_ns
        self.healthy_native_ns = int(native.observedMonoTime) if native is not None else 0
        self.healthy_inventory = ((native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory))
          if native is not None else None)
        self.session = str(axis.sessionId)
        if getattr(cp, 'brand', None) == 'mazda' and cp.carFingerprint in MAZDA_GEN2_CARS:
          self.mazda_inventory = self.healthy_inventory
          self.mazda_producer = (str(axis.intentProducerSessionId) if intent_producer_session and
            str(axis.intentProducerSessionId) == intent_producer_session else '')
          self.mazda_epoch = int(axis.intentIntegrityEpoch) if self.mazda_producer else None
        lateral_baseline = bool(axis.desiredLateral and axis.lateralActive and native is not None and
          native.pandaInventory and native.requestedLateral and native.lateralAllowed)
        self.lateral_baseline_ns = now_ns if lateral_baseline else 0
        self.lateral_source_ns = int(axis.sourceCarStateMonoTime) if lateral_baseline else 0
        self.availability_producer = (str(getattr(axis, 'intentProducerSessionId', '')) if lateral_baseline and
          intent_producer_session and getattr(axis, 'intentProducerSessionId', '') == intent_producer_session else '')
        self.availability_epoch = int(getattr(axis, 'intentIntegrityEpoch', 0)) if self.availability_producer else None
        self.lateral_only_baseline = bool(lateral_baseline and self.availability_producer and
          not axis.desiredLongitudinal and not axis.longitudinalActive and not native.requestedLongitudinal)
        if lateral_baseline and native is not None:
          self.ordinary_warning_retained = False
          self.ever_lateral_active = True
          if cp.brand == 'subaru' and self.availability_producer:
            self.subaru_lateral_grant_ns = max(self.subaru_lateral_grant_ns, int(native.observedMonoTime))
          self.subaru_braked_main = None
          self.subaru_paddle_eps_ns = 0
          self.subaru_eps_brake_event_ns = 0
          self.lag_withdrawal_ns = 0
          self.cold_main_wait_ns = 0
          self.cold_main_source_ns = 0
          self.cold_main_sparse_waiting = False
          self.cold_park_waiting = False
          self.temporary_eps_event_ns = 0
          self.mazda_restriction_ns = 0
          self.lateral_native_ns = int(native.observedMonoTime)
          self.lateral_inventory = (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory))
        else:
          self.lateral_native_ns = 0
          self.lateral_inventory = None
        self.paused = False
      else:
        provenance = bool(known and not axis.lateralActive and not axis.longitudinalActive and
          not axis.desiredLongitudinal and 0 < axis.faultEventMonoTime <= stamp)
        pending = bool(provenance and axis.faultEventMonoTime > sm.logMonoTime['onroadEvents'])
        if pending and not self.pending_event:
          self.pending_event = int(axis.faultEventMonoTime)
        self.qualified = bool(provenance and axis.faultEventMonoTime == sm.logMonoTime['onroadEvents'] and
          sm.valid['onroadEvents'] and axis.faultEventMonoTime <= now_ns)
        if self.pending_event and (axis.faultEventMonoTime != self.pending_event or now_ns - self.pending_event > AXIS_MAX_AGE_NS):
          self.pending_event = 0
          self.paused = False
          self.failed = True
          self.lateral_only_baseline = False
          return True
        if not self.qualified and not pending:
          self.failed = True
          self.lateral_only_baseline = False
          return True
        if self.qualified:
          self.pending_event = 0
        self.paused = True
      self.sequence = int(axis.sequence)
      self.signature = signature
      return False
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
      self.longitudinal_cancel_ns = 0
      hard = self.paused or bool(self.pending_event) or bool(self.session and latched)
      self.paused = False
      self.pending_event = 0
      self.failed = hard
      self.lateral_only_baseline = bool(self.lateral_only_baseline and not hard)
      return hard
