"""Corroborated lead departure clears only an existing CEM model hold."""
import math

from opendbc.car import structs
from openpilot.selfdrive.controls.radard import get_RadarState_from_vision
from openpilot.starpilot.model_geometry import STANDSTILL_RELEASE_SPEED_MPS
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.starpilot.conditional_mode.projection import _standstill_path_extent
from openpilot.starpilot.conditional_mode.stop import FROZEN_RAW_STOP_DISTANCE_M, STOP_MODEL_RELEASE_MARGIN_M

SOURCES = ('carState', 'carControl', 'controlsState', 'selfdriveState', 'radarState', 'modelV2')
MAX_AGE_NS = 150_000_000
CLEAR_DWELL_NS = 500_000_000
MIN_TURN_PATH_M = 45.0
MIN_TURN_FORWARD_M = 36.0
MIN_TURN_LEAD_GAP_M = 4.0
MIN_RADAR_FORWARD_M = 20.0
MIN_RADAR_FLICKER_FORWARD_M = 15.0
MIN_RADAR_FLICKER_TAIL_END = 3.5
MIN_RADAR_LEAD_GAP_M = 3.75
MIN_RADAR_ACCEL_LEAD_GAP_M = 3.25
RADAR_TAIL_DIP_TOLERANCE = 0.05


def _supported(cp):
  try:
    return bool(cp.openpilotLongitudinalControl and not (cp.passive or cp.dashcamOnly or cp.notCar))
  except (AttributeError, TypeError, ValueError):
    return False


def owner_for(cp):
  return StoppedLeadRelease() if _supported(cp) else None


class StoppedLeadRelease:
  def __init__(self):
    self.reset()

  def reset(self):
    self.key = None
    self.since_ns = self.last_ns = self.model_ns = 0
    self._flicker_ticks = 0

  def sample(self, sm, cp, planner, detector, *, now_ns, drive_id):
    try:
      car, model, control = sm['carState'], sm['modelV2'], sm['carControl']
      if (not _supported(cp) or type(now_ns) is not int or type(drive_id) is not int or not 0 < drive_id < now_ns or
          not detector.committed or not detector.standstill_committed or detector.standstill_reason == 'sign' or
          not all(sm.valid[name] and sm.alive[name] and drive_id < sm.logMonoTime[name] <= now_ns and
                  now_ns - sm.logMonoTime[name] <= MAX_AGE_NS and
                  drive_id < int(sm.recv_time[name] * 1e9) <= now_ns and
                  now_ns - int(sm.recv_time[name] * 1e9) <= MAX_AGE_NS for name in SOURCES) or
          not car.canValid or car.canTimeout or car.vehicleSensorsInvalid or car.accFaulted or
          car.doorOpen or car.seatbeltUnlatched or car.regenBraking or
          not car.standstill or car.vEgoRaw != 0. or
          car.gearShifter not in (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.low) or
          not math.isfinite(car.vEgo) or abs(car.vEgo) > STANDSTILL_RELEASE_SPEED_MPS or
          car.gasPressed or car.brakePressed or not control.enabled or not control.longActive or
          not sm['selfdriveState'].enabled or sm['controlsState'].forceDecel or
          planner.mpc.solution_status != 0 or type(planner.output_should_stop) is not bool or
          not math.isfinite(planner.output_a_target) or
          planner.force_stop_plan.forcing or planner.force_stop_plan.should_stop or
          model.action.shouldStop or not math.isfinite(model.action.desiredAcceleration) or model.action.desiredAcceleration < .3):
        self.reset()
        return False
      extent = _standstill_path_extent(model)
      turning = False
      if extent is not None and car.leftBlinker != car.rightBlinker:
        x, y = tuple(model.position.x), tuple(model.position.y)
        if len(x) == len(y) and all(math.isfinite(v) for v in y):
          turn_displacement = y[-1] - y[0]
          turning = (turn_displacement * (-1 if car.leftBlinker else 1) >= 3. and
                     sum(math.hypot(b - a, d - c) for a, b, c, d in zip(x, x[1:], y, y[1:], strict=False)) >= MIN_TURN_PATH_M)
      leads = [(slot, lead) for slot, lead in enumerate((sm['radarState'].leadOne, sm['radarState'].leadTwo)) if lead.present]
      if not leads:
        self.reset()
        return False
      primary_slot, primary = leads[0]
      primary_radar = bool(primary_slot == 0 and primary.radar and primary.radarTrackId >= 0)
      # If leadOne is radar-confirmed and leadTwo is a clearly farther moving vehicle (e.g. next car in
      # queue flickering between radar/vision), do not let leadTwo downgrade radar_confirmed or reset dwell.
      # Any stopped or close leadTwo still fails the lead loop below unconditionally.
      farther_moving_l2 = (
        primary_radar and len(leads) == 2 and leads[1][0] == 1 and
        all(math.isfinite(v) for v in (primary.dRel, leads[1][1].dRel, leads[1][1].vLead, leads[1][1].aLeadK)) and
        leads[1][1].dRel > primary.dRel + 2.0 and leads[1][1].vLead >= .6 and leads[1][1].aLeadK >= -.15
      )
      radar_confirmed = bool(
        all(lead.radar and lead.radarTrackId >= 0 for _, lead in leads) or farther_moving_l2
      )
      minimum_extent = (MIN_RADAR_FORWARD_M if radar_confirmed else
                        MIN_TURN_FORWARD_M if turning else
                        FROZEN_RAW_STOP_DISTANCE_M + STOP_MODEL_RELEASE_MARGIN_M)
      required_extent = max(minimum_extent, detector.commit_distance_m + STOP_MODEL_RELEASE_MARGIN_M)
      velocities, times = tuple(model.velocity.x), tuple(ModelConstants.T_IDXS)
      # A stationary Model Y can predict a few centimeters of reverse motion at launch.
      prefix_noise = cp.carFingerprint == 'TESLA_MODEL_Y' and min(model.position.x) >= -.03
      prefix_min_velocity = -.09 if turning else -.08
      if (len(velocities) != 33 or len(times) != 33 or
          not all(math.isfinite(v) and (prefix_min_velocity if prefix_noise and t < .2 else -.05) <= v <= 100.
                  for v, t in zip(velocities, times, strict=True))):
        self.reset()
        return False
      tail = [v for v, t in zip(velocities, times, strict=True) if t >= 2.]
      dip_tol = RADAR_TAIL_DIP_TOLERANCE if radar_confirmed else 0.0
      tail_non_mono = any(b < a - dip_tol for a, b in zip(tail, tail[1:], strict=False))
      minimum_gap = (
        (MIN_RADAR_ACCEL_LEAD_GAP_M if (math.isfinite(primary.vLead) and primary.vLead >= 1.2 and
                                        math.isfinite(primary.aLeadK) and primary.aLeadK >= .5)
         else MIN_RADAR_LEAD_GAP_M)
        if radar_confirmed else
        MIN_TURN_LEAD_GAP_M if turning else 6.3
      )
      if any(lead.radar and lead.radarTrackId < 0 or not all(math.isfinite(v) for v in
          (lead.dRel, lead.vLead, lead.aLeadK, lead.yRel, lead.modelProb)) or
          lead.vLead < .6 or lead.aLeadK < -.15 or
          (not (farther_moving_l2 and slot == 1) and
           (not minimum_gap <= lead.dRel <= 35. or abs(lead.yRel) > (1. if lead.dRel <= 18. else 1.4)))
          for slot, lead in leads):
        self.reset()
        return False
      prob_ok = True
      for slot, lead in leads:
        if farther_moving_l2 and slot == 1:
          continue
        # The model can emit the same departing car in both temporal slots.
        # A weaker duplicate still has to agree with the primary and its own projection.
        duplicate = (turning and slot == 1 and leads[0][0] == 0 and not (primary.radar or lead.radar) and
                     all(abs(getattr(primary, field) - getattr(lead, field)) <= .25
                         for field in ('dRel', 'yRel', 'vLead', 'aLeadK')))
        minimum_probability = .9 if duplicate else .95
        if lead.modelProb < minimum_probability:
          if radar_confirmed and lead.radar:
            prob_ok = False
            continue
          self.reset()
          return False
        if not lead.radar:
          if lead.radarTrackId != -1:
            self.reset()
            return False
          source = model.leadsV3[slot]
          projected = get_RadarState_from_vision(source, car.vEgo, model.velocity.x[0], source.prob)
          if (source.prob < minimum_probability or not math.isfinite(source.prob) or
              any(not math.isfinite(projected[field]) or abs(projected[field] - getattr(lead, field)) > .5
                  for field in ('dRel', 'yRel', 'vLead', 'aLeadK'))):
            self.reset()
            return False
      key_leads = ((0, True, primary.radarTrackId),) if (primary_radar and radar_confirmed) else tuple(
        (slot, bool(lead.radar), lead.radarTrackId if lead.radar else -1) for slot, lead in leads
      )
      key = (drive_id, cp.carFingerprint, tuple((str(config.safetyModel), config.safetyParam) for config in cp.safetyConfigs),
             turning and (not radar_confirmed or prefix_noise), key_leads)
      stamp = int(sm.logMonoTime['modelV2'])
      extent_ok = extent is not None and extent >= required_extent
      tail_ok = bool(tail) and min(tail) >= .3 and tail[-1] >= 5. and not tail_non_mono
      if not (extent_ok and tail_ok and prob_ok):
        # Single-frame modelV2 flicker grace for an already-latched radar departure:
        # keep dwell alive across 1 transient noisy tick (horizon dip, tail dip, or 1-frame
        # vision lead-match drop) without releasing on it while radar & model action stay clear.
        flicker_ok = (
          radar_confirmed and self.since_ns > 0 and self._flicker_ticks < 1 and
          key == self.key and self.last_ns < now_ns <= self.last_ns + MAX_AGE_NS and stamp > self.model_ns and
          extent is not None and extent >= MIN_RADAR_FLICKER_FORWARD_M and
          bool(tail) and min(tail) >= .3 and tail[-1] >= MIN_RADAR_FLICKER_TAIL_END and not tail_non_mono
        )
        if flicker_ok:
          self._flicker_ticks += 1
          self.last_ns, self.model_ns = now_ns, stamp
          return False
        self.reset()
        return False
      self._flicker_ticks = 0
      if (key != self.key or not self.last_ns < now_ns <= self.last_ns + MAX_AGE_NS or stamp <= self.model_ns):
        self.reset()
        # Unknown derived geometry cannot establish a new light-hold proof.
        if detector.standstill_reason != 'light':
          return False
        self.key, self.since_ns = key, now_ns
      self.last_ns, self.model_ns = now_ns, stamp
      # Confirm the scene while MPC settles; its current braking/stop decision
      # remains an unconditional release veto. No target acceleration is raised.
      return bool(now_ns - self.since_ns >= CLEAR_DWELL_NS and
                  detector.standstill_reason == 'light' and not planner.output_should_stop and planner.output_a_target > .1)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError, RuntimeError):
      self.reset()
      return False
