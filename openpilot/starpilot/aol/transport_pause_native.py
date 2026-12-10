"""Same-session Panda evidence used for transport-pause qualification."""
from openpilot.starpilot.aol.panda_faults import blocking_fault_mask, blocking_fault_list
from openpilot.starpilot.aol.runtime import AXIS_MAX_AGE_NS, SAFETY_MAX_AGE_NS
from openpilot.starpilot.aol.transport_pause_conditions import forward_gear_allowed


def configured_transport_native(sm, cp, session, now_ns, native, *, require_longitudinal, allow_restricted_lateral, native_provider,
                                inventory_matches_cp):
  try:
    validated_here = native is None
    native = native or native_provider(sm, cp, now_ns=now_ns, axis_session_id=session)
    if (not session or native is None or str(native.axisSessionId) != session or
        native.requestedLateral and not native.lateralAllowed and not allow_restricted_lateral or
        require_longitudinal and native.requestedLongitudinal and not native.longitudinalAllowed):
      return None
    coherent = bool(native.pandaInventory)
    if coherent and (int(sm.logMonoTime['aolSafetyWire']) != native.observedMonoTime or
      not 0 < native.observedMonoTime <= now_ns <= native.validUntilMonoTime or
      now_ns - native.observedMonoTime > SAFETY_MAX_AGE_NS or
      native.validUntilMonoTime - native.observedMonoTime > SAFETY_MAX_AGE_NS):
      return None
    if coherent and (not validated_here and not inventory_matches_cp(native, cp) or
      any(p.safetyRxChecksInvalid or p.heartbeatLost or blocking_fault_mask(p.faults, cp) or
          (require_longitudinal and native.requestedLongitudinal and str(config.safetyModel) not in ('silent', 'noOutput') and not p.controlsAllowed)
          for p, config in zip(native.pandaInventory, cp.safetyConfigs, strict=True))):
      return None
    stamp = int(sm.logMonoTime['pandaStates'])
    if not (sm.seen['pandaStates'] and sm.valid['pandaStates'] and sm.alive['pandaStates'] and
            stamp > 0 and (coherent or stamp <= now_ns and now_ns - stamp <= SAFETY_MAX_AGE_NS)):
      return None
    pandas = sm['pandaStates']
    if not cp.safetyConfigs or len(pandas) != len(cp.safetyConfigs):
      return None
    return native if all(int(p.safetyModel.raw) == int(c.safetyModel.raw) and p.safetyParam == c.safetyParam and
      p.alternativeExperience == cp.alternativeExperience and not p.safetyRxChecksInvalid and
      not p.heartbeatLost and not blocking_fault_list(p.faults, cp) and
      (not require_longitudinal or not native.requestedLongitudinal or str(c.safetyModel) in ('silent', 'noOutput') or p.controlsAllowed)
      for p, c in zip(pandas, cp.safetyConfigs, strict=True)) else None
  except (AttributeError, KeyError, IndexError, TypeError, ValueError):
    return None


def newer_combined_intent_native(sm, cp, cs, axis, now_ns, *, healthy_native):
  from opendbc.car.volkswagen.long_aol import qualified as volkswagen_long_qualified
  from openpilot.starpilot.car.hyundai.aol import early_native_long_withdrawal_supported
  if (not axis.nativeAcknowledged or not axis.desiredLateral or not axis.lateralActive or
      not axis.desiredLongitudinal or not (cs.cruiseState.enabled or volkswagen_long_qualified(cp, marked_only=True) or
        cp.brand == 'hyundai' and early_native_long_withdrawal_supported(cp)) or
      cs.brakePressed or cs.gasPressed or cs.accFaulted):
    return None
  native = healthy_native(sm, cp, cs, str(axis.sessionId), now_ns, require_longitudinal=False)
  if (native is None or not native.pandaInventory or not native.requestedLateral or not native.lateralAllowed or
      not native.requestedLongitudinal or not native.longitudinalAllowed or
      not 0 < int(sm.logMonoTime['pandaStates']) < native.sourcePandaStatesMonoTime or
      any(not slot.controlsAllowed for slot, config in zip(native.pandaInventory, cp.safetyConfigs, strict=True)
          if str(config.safetyModel) not in ('silent', 'noOutput'))):
    return None
  return native

def bolt_brake_health_precedes_grant(sm, cp, cs, native, owner, now_ns, lateral_native_ns, healthy_feedback_ns):
  # Panda health can arrive before the native axis grant. Retain only the accepted steering latch.
  from opendbc.car.gm.values import is_bolt_present_no_acc_pedal_profile
  if not is_bolt_present_no_acc_pedal_profile(cp):
    return False
  health_ns = int(sm.logMonoTime['pandaStates'])
  return (cs.cruiseState.available and not cs.doorOpen and
          not (cs.brakePressed or cs.regenBraking or cs.gasPressed or cs.seatbeltUnlatched) and
          forward_gear_allowed(cp, cs.gearShifter) and native.observedMonoTime == lateral_native_ns and
          0 < native.sourcePandaStatesMonoTime < health_ns <= now_ns and native.observedMonoTime < health_ns and
          now_ns - health_ns <= AXIS_MAX_AGE_NS and 0 <= now_ns - healthy_feedback_ns <= AXIS_MAX_AGE_NS and
          native.pandaInventory[owner].controlsAllowed and not sm['pandaStates'][owner].controlsAllowed)
