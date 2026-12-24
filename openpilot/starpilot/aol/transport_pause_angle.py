from openpilot.cereal import log
from openpilot.starpilot.aol.runtime import AXIS_MAX_AGE_NS, SAFETY_MAX_AGE_NS
from openpilot.starpilot.aol.transport_pause_conditions import subaru_stop_drive_gear


def _angle_stop_intent_current(self, sm, cp, cs, axis, stamp, now_ns, *, latched, producer):
  from openpilot.starpilot.aol.transport_pause import _configured_transport_native
  from opendbc.car.hyundai.ev9_long_aol import qualified as ev9_qualified
  from opendbc.car.hyundai.canfd_angle_aol import qualified, temporary_restriction
  from opendbc.car.mazda.stock_aol import qualified as mazda_qualified, temporary_restriction as mazda_restriction
  from opendbc.car.subaru.stock_aol import temporary_restriction as subaru_restriction

  from opendbc.car.hyundai.values import CAR
  from opendbc.car.hyundai.ioniq5pe_long_profile import wind_long
  from opendbc.car.hyundai.pe_long_aol import qualified as pe_long_qualified

  # Card may see motion before the next Panda report. Only the identical
  # report already validated at rest can bridge that interval.
  pe_long = ((cp.carFingerprint == CAR.HYUNDAI_IONIQ_5_PE or wind_long(cp)) and cp.openpilotLongitudinalControl and
             pe_long_qualified(cp, marked_only=True))
  leaving_stop = (pe_long and self.pe_stopped_native is not None and not cs.standstill and .3 < cs.vEgoRaw < float("inf") and
                  not axis.lateralActive and not axis.desiredLongitudinal and not axis.longitudinalActive and
                  cs.canValid and not cs.canTimeout and not cs.accFaulted and not cs.steeringDisengage)
  ccnc_stop = bool((cs.standstill or 0 <= cs.vEgoRaw <= .3) and cp.openpilotLongitudinalControl and
    (cp.carFingerprint in (CAR.KIA_EV9, CAR.HYUNDAI_IONIQ_5_PE) or pe_long) and not cs.accFaulted and not cs.steeringDisengage)
  # Wheel speed can cross the stopped threshold one Card cycle before Panda
  # publishes the moving grant. Only retain the same unexpired stopped sample.
  stopped_native = self.combined_stopped_native
  self.combined_stopped_native = None
  ev9_combined = (axis.desiredLongitudinal and axis.longitudinalActive and not axis.lateralActive and
                  cp.carFingerprint == CAR.KIA_EV9 and ev9_qualified(cp, marked_only=True))
  combined = ev9_combined or (pe_long and axis.desiredLongitudinal and axis.longitudinalActive and not axis.lateralActive)
  combined_rollout = (combined and stopped_native is not None and not cs.standstill and .3 < cs.vEgoRaw < float("inf") and
                 cs.gasPressed and not cs.brakePressed and not cs.regenBraking and cs.cruiseState.enabled and
                 cs.canValid and not cs.canTimeout and not cs.accFaulted and not cs.steeringDisengage and
                 not cs.vehicleSensorsInvalid and not cs.doorOpen and not cs.seatbeltUnlatched and not cs.buttonEvents)
  combined_stop = bool((ccnc_stop or combined_rollout) and axis.desiredLongitudinal and axis.longitudinalActive)
  pending_stop = bool(ccnc_stop and axis.desiredLongitudinal and not axis.longitudinalActive and not axis.lateralActive)
  # A first MAIN press at rest has no earlier moving lateral grant. Preserve
  # intent against the same healthy idle inventory without granting steering.
  initial_stop = bool(ccnc_stop and not self.ever_lateral_active and axis.desiredLateral and not axis.lateralActive and
    0 <= cs.vEgoRaw <= .3 and cs.cruiseState.available and not cs.doorOpen and not cs.seatbeltUnlatched and not cs.vehicleSensorsInvalid and
    ev9_qualified(cp, marked_only=True) and self.signature and self.healthy_inventory and self.healthy_native_ns and
    self.signature[14:16] == (producer, axis.intentIntegrityEpoch))
  subaru_stop = cs.standstill and subaru_restriction(cp, cs)
  if (not (qualified(cp, marked_only=True) or pe_long or mazda_qualified(cp, marked_only=True) or subaru_stop or ccnc_stop) or
    not subaru_stop_drive_gear(cp, cs.gearShifter, subaru_stop) or
    not (temporary_restriction(cp, cs) or mazda_restriction(cp, cs) or subaru_stop or leaving_stop) or cs.steerFaultTemporary or cs.steerFaultPermanent or
    not latched or self.failed or self.paused or self.pending_event or self.retention_started_ns or
    not (self.lateral_only_baseline or ccnc_stop or leaving_stop or combined_rollout) or
    not initial_stop and (not self.lateral_inventory or not self.lateral_baseline_ns) or
    not self.session or axis.sessionId != self.session or str(axis.faultReason) != 'none' or
    not producer or axis.intentProducerSessionId != producer or
    not initial_stop and (producer != self.availability_producer or axis.intentIntegrityEpoch != self.availability_epoch) or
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
  # A stopped brake can reach Panda before or after the host drops cruise.
  # Keep only the existing lateral intent for one native freshness window.
  stopped_brake = (ccnc_stop and pe_long and cs.standstill and
                   cs.brakePressed and not cs.gasPressed and not axis.lateralActive)
  if not stopped_brake:
    self.pe_stopped_brake_ns = 0
  elif (not self.pe_stopped_brake_ns and self.signature and self.signature[10:14] == (True, True, True, True) and
        0 < self.signature[8] <= self.signature[2] <= now_ns <= self.signature[4]):
    self.pe_stopped_brake_ns = now_ns
  brake_handoff = stopped_brake and 0 < self.pe_stopped_brake_ns <= now_ns <= self.pe_stopped_brake_ns + SAFETY_MAX_AGE_NS
  native = _configured_transport_native(sm, cp, self.session, now_ns,
    require_longitudinal=not (pending_stop or brake_handoff), allow_restricted_lateral=True)
  if native is None and combined_stop and not combined_rollout:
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
  # The inactive axis can arrive just before the first stopped Panda report.
  # Keep the moving baseline through that split, never use it for rollout.
  entering_stop = (ev9_combined and ccnc_stop and native is not None and native.lateralAllowed and
                   native.observedMonoTime == self.lateral_native_ns and native.requestedLateral and
                   native.requestedLongitudinal and native.longitudinalAllowed)
  retained = bool((not leaving_stop or native == self.pe_stopped_native) and native is not None and native.pandaInventory and
    (native.requestedLateral or expired_request_off and not native.longitudinalAllowed) and
    (not native.lateralAllowed or entering_stop or subaru_stop and not axis.desiredLateral and not axis.lateralActive) and
    (pending_stop or not native.requestedLongitudinal and not combined_stop or
     native.requestedLongitudinal and (brake_handoff or combined_stop and native.longitudinalAllowed)) and
    native.observedMonoTime >= (self.healthy_native_ns if initial_stop else self.lateral_native_ns) and
    (native.pandaSerial, tuple(p.hardwareSerial for p in native.pandaInventory)) == (self.healthy_inventory if initial_stop else self.lateral_inventory))

  if combined and retained and not entering_stop:
    if combined_rollout and native != stopped_native:
      return False
    self.combined_stopped_native = native

  if pe_long and retained and (leaving_stop or cs.standstill) and not axis.desiredLongitudinal and not native.requestedLongitudinal:
    self.pe_stopped_native = native
    self.pe_stop_pending = True
  return retained
