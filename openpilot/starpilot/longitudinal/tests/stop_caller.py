"""Exercise recorded launches through the current E2E planner and Enhanced Stops."""
from types import SimpleNamespace
import tempfile
import unittest

from openpilot.cereal import log, messaging
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.starpilot.longitudinal.enhanced_stop_runtime import EnhancedStopRuntime
from openpilot.starpilot.conditional_mode.tests.test_projection import BOOT, MONO, FakeSubMaster, serialized_scene
from openpilot.starpilot.conditional_mode.tests.test_stop_commit_transport import RED_97_X, RED_97_V

class CallerFrame(FakeSubMaster):
  def __init__(self, payloads, stamp):
    super().__init__(payloads, stamp)
    for name in payloads:
      self.logMonoTime[name] = stamp
      self.recv_time[name] = stamp / 1e9
      self.seen[name] = self.valid[name] = self.alive[name] = True

  def all_checks(self, services):
    return all(self.valid[name] and self.alive[name] for name in services)


class StopCaller(unittest.TestCase):
  def setUp(self):
    self.params = Params(self.enterContext(tempfile.TemporaryDirectory()))
    self.params.put_bool('ForceStops', True, block=True)
    self.owner = EnhancedStopRuntime(self.params)
    self.tick = 0
    self.releases = 0
    self.drive = MONO - 1_000_000_000

  def cycle(self, *, stopped=False, position=None, velocity=None, should_stop=True,
            lead=False, desired_accel=None, horizon=20., starting=False):
    now = MONO + self.tick * 50_000_000
    self.tick += 1
    stamp = now - 2_000_000
    boot = BOOT + now - MONO
    payloads = serialized_scene(stamp=boot - 2_000_000, speed=0. if stopped else 4.27,
                               horizon=horizon, standstill=stopped, lead_present=lead,
                               experimental_mode=True)
    for name in ('modelV2', 'controlsState', 'selfdriveState', 'carControl', 'carState'):
      event = messaging.new_message(name, valid=True)
      setattr(event, name, payloads[name])
      value = getattr(event, name)
      if name == 'modelV2':
        value.action.shouldStop = should_stop
        value.action.desiredAcceleration = (desired_accel if desired_accel is not None else
                                           -.2 if should_stop else 0.5698226690292358)
        value.orientationRate.z = [0.] * 33
        value.meta.disengagePredictions.gasPressProbs = [1.] * 6
        if position is not None:
          value.position.x = position
        if velocity is not None:
          value.velocity.x = velocity
      elif name == 'controlsState':
        value.curvature = 0.
        value.longControlState = LongCtrlState.starting if starting else LongCtrlState.stopping if stopped else LongCtrlState.pid
      elif name == 'selfdriveState':
        value.personality = log.LongitudinalPersonality.aggressive
      elif name == 'carControl':
        value.orientationNED = [0.] * 3
      elif name == 'carState':
        value.vEgoRaw = 0. if stopped else 4.27
      payloads[name] = getattr(messaging.log_from_bytes(event.to_bytes()), name)
    vehicle = messaging.new_message('vehicleParameters', valid=True)
    payloads['vehicleParameters'] = messaging.log_from_bytes(vehicle.to_bytes()).vehicleParameters
    sm = CallerFrame(payloads, stamp)

    def provider(follow):
      before = self.planner.output_a_target, self.planner.output_should_stop
      held = self.owner.plan.should_stop
      result = self.owner.sample(sm, self.cp, now_ns=now, now_boot_ns=boot, drive_id=self.drive, follow_seconds=follow, traffic_mode=False)
      self.assertEqual(before, (self.planner.output_a_target, self.planner.output_should_stop))
      if held and not result.should_stop:
        self.assertEqual(result.model_ns, stamp)
        self.releases += 1
      return result

    self.planner.update(sm, now_ns=now, drive_id=self.drive, force_stop_provider=provider)
    self.assertEqual(self.planner.mpc.solution_status, 0)
    published = []
    self.planner.publish(sm, SimpleNamespace(send=lambda service, value: published.append(value)
                                             if service == 'longitudinalPlan' else None))
    plan = published[-1].longitudinalPlan
    self.assertAlmostEqual(plan.aTarget, self.planner.output_a_target, delta=1e-6)
    self.assertEqual(plan.shouldStop, self.planner.output_should_stop)
    return self.planner.force_stop_plan.should_stop, plan

  def prime(self):
    for _ in range(45):
      self.cycle()
    self.assertTrue(self.owner.light.committed)
    for _ in range(12):
      held, plan = self.cycle(stopped=True, position=RED_97_X, velocity=RED_97_V)
      self.assertTrue(held and plan.shouldStop)
      self.assertLessEqual(plan.aTarget, 0.)
    self.assertTrue(self.owner.policy.forcing and self.owner.policy.stop_requested)
