"""Gateway Volt longitudinal transitions, cadence and wire compatibility."""

import unittest
from dataclasses import dataclass
from types import SimpleNamespace

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.gm.carcontroller import CarController
from opendbc.car.gm.interface import CarInterface
from opendbc.car.gm.values import CAR, DBC, GMSafetyFlags


def volt_camera_pedal_params(*, camera=True, be=True, pedal=True, gear=True, release=False, alpha=False):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0].update({0x184: 8, 0x34A: 5, 0x348: 5, 0x1E1: 7, 0x1C4: 8, 0xC9: 8, 0xBD: 7, 0x232: 8})
  fingerprint[0][0xBE if be else 0xF1] = 6
  if pedal:
    fingerprint[0][0x201] = 6
  if gear:
    fingerprint[0][0x1F5] = 8
  if camera:
    fingerprint[2].update({0x320: 6, 0x180: 4, 0x370: 6})
  return CarInterface.get_params(CAR.CHEVROLET_VOLT_CAMERA, fingerprint, [], alpha, release, False)


def volt_gateway_pedal_params(*, camera=True, be=True, pedal=True, gear=True, release=False, alpha=False, radar=True):
  from opendbc.car.gm.radar_interface import RADAR_HEADER_MSG
  fingerprint = gen_empty_fingerprint()
  fingerprint[0].update({0x184: 8, 0x34A: 5, 0x348: 5, 0x1E1: 7, 0x1C4: 8, 0xC9: 8, 0xBD: 7, 0x232: 8})
  fingerprint[0][0xBE if be else 0xF1] = 6
  if pedal:
    fingerprint[0][0x201] = 6
  if gear:
    fingerprint[0][0x1F5] = 8
  if camera:
    fingerprint[2].update({0x320: 6, 0x180: 4, 0x370: 6})
  if radar:
    fingerprint[1][RADAR_HEADER_MSG] = 8
  return CarInterface.get_params(CAR.CHEVROLET_VOLT, fingerprint, [], alpha, release, False)


def volt_ascm_pedal_params(*, be=True, radar=True, sascm=False, alpha=False, release=False, pedal=True, gear=True, be_length=6):
  from opendbc.car.gm.radar_interface import RADAR_HEADER_MSG
  fingerprint = gen_empty_fingerprint()
  fingerprint[0].update({0x184: 8, 0x34A: 5, 0x348: 5, 0x1E1: 7, 0x1C4: 8, 0xC9: 8, 0xBD: 7, 0x232: 8})
  fingerprint[0][0xBE if be else 0xF1] = be_length if be else 6
  if pedal:
    fingerprint[0][0x201] = 6
  if gear:
    fingerprint[0][0x1F5] = 8
  if sascm:
    fingerprint[0][0x2FF] = 8
  fingerprint[2].update({0x320: 6, 0x180: 4, 0x370: 6})
  if radar:
    fingerprint[1][RADAR_HEADER_MSG] = 8
  return CarInterface.get_params(CAR.CHEVROLET_VOLT_ASCM, fingerprint, [], alpha, release, False)


def volt_sdgm_pedal_params(*, be=True, radar=True, sascm=False, alpha=False, release=False, pedal=True, gear=True, be_length=6):
  from opendbc.car.gm.radar_interface import RADAR_HEADER_MSG
  fingerprint = gen_empty_fingerprint()
  fingerprint[0].update({0x184: 8, 0x34A: 5, 0x348: 5, 0x1E1: 7, 0x1C4: 8, 0xC9: 8, 0xBD: 7, 0x232: 8})
  fingerprint[0][0xBE if be else 0xF1] = be_length if be else 6
  if pedal:
    fingerprint[0][0x201] = 6
  if gear:
    fingerprint[0][0x1F5] = 8
  if sascm:
    fingerprint[0][0x2FF] = 8
  fingerprint[2].update({0x320: 6, 0x180: 4, 0x370: 6})
  if radar:
    fingerprint[1][RADAR_HEADER_MSG] = 8
  return CarInterface.get_params(CAR.CHEVROLET_VOLT_2019, fingerprint, [], alpha, release, False)


def volt_cc_pedal_params(*, be=True, radar=True, sascm=False, alpha=False, release=False, pedal=True, gear=True, be_length=6, removed=False):
  from opendbc.car.gm.radar_interface import RADAR_HEADER_MSG
  fingerprint = gen_empty_fingerprint()
  fingerprint[0].update({0x184: 8, 0x34A: 5, 0x348: 5, 0x1E1: 7, 0x1C4: 8, 0xC9: 8, 0xBD: 7, 0x232: 8, 0x3D1: 8})
  fingerprint[0][0xBE if be else 0xF1] = be_length if be else 6
  if pedal:
    fingerprint[0][0x201] = 6
  if gear:
    fingerprint[0][0x1F5] = 8
  if sascm:
    fingerprint[0][0x2FF] = 8
  if not removed:
    fingerprint[2].update({0x320: 6, 0x180: 4})
  if radar:
    fingerprint[1][RADAR_HEADER_MSG] = 8
  return CarInterface.get_params(CAR.CHEVROLET_VOLT_CC, fingerprint, [], alpha, release, False)


@dataclass(frozen=True)
class Phase:
  name: str
  frames: int
  enabled: bool
  active: bool
  speed: float
  accel: float
  state: str
  resume: bool = False
  standstill: bool = False
  gas_pressed: bool = False
  brake_pressed: bool = False
  pitch: float = 0.


PHASES = (
  Phase('disabled', 7, False, False, 12., 1., 'off'),
  Phase('engage', 9, True, True, 12., 1.005, 'pid'),
  Phase('coast', 7, True, True, 12., .04, 'pid'),
  Phase('brake', 9, True, True, 12., -.995, 'pid'),
  Phase('accelerator_override', 7, True, False, 12., 2., 'pid', gas_pressed=True, pitch=-.04),
  Phase('override_release', 9, True, True, 12., 1., 'pid'),
  Phase('graded_decel', 9, True, True, 7., -1.5, 'pid', pitch=-.04),
  Phase('approach_stop', 7, True, True, .6, -2., 'stopping'),
  Phase('near_stop_fixed', 9, True, True, .1, 1., 'stopping'),
  Phase('standstill_hold', 9, True, True, 0., -4., 'stopping', standstill=True),
  Phase('resume_while_stopping', 7, True, True, 0., 1., 'stopping', resume=True, standstill=True),
  Phase('starting_standstill', 9, True, True, 0., .5, 'starting', resume=True, standstill=True),
  Phase('starting_rolling', 7, True, True, .3, .5, 'starting', resume=True),
  Phase('resume_pid', 9, True, True, 2., 2., 'pid'),
  Phase('brake_disengage', 9, False, False, 2., -4., 'off', brake_pressed=True),
  Phase('disengaged_hold', 7, False, False, 0., -4., 'stopping', standstill=True, brake_pressed=True),
  Phase('reengage_hold', 9, True, True, 0., -4., 'stopping', standstill=True),
  Phase('reengage_resume', 7, True, True, .6, 1., 'starting', resume=True, pitch=.04),
)

# Legacy gateway wire fixtures, independent of the current demand mapping and DBC encoder.
# Each row is (gas, brake, counter, gas frame, friction frame).
WIRE = {
  'disabled': (-650, 0, 0, '0042abe001bd5420', '1000f00000'),
  'engage': (1070, 0, 2, '8142e1a000bd1e5e', '1000effe02'),
  'coast': (86, 0, 0, '0142c2e000bd3d20', '1000f00000'),
  'brake': (-650, 1, 2, '8142abe000bd541e', 'afff4fff02'),
  'accelerator_override': (-650, 0, 0, '0142abe000bd5420', '1000f00000'),
  'override_release': (1065, 0, 2, '8142e17800bd1e86', '1000effe02'),
  'graded_decel': (-650, 107, 0, '0142abe000bd5420', 'af95506b00'),
  'approach_stop': (-650, 200, 3, 'c142abe000bd541d', 'af3850c503'),
  'near_stop_fixed': (-650, 150, 0, '0142abe000bd5420', 'af6a509600'),
  'standstill_hold': (-650, 150, 3, 'c162abe0009d541d', 'df6a209303'),
  'resume_while_stopping': (-650, 0, 1, '4162abe0009d541f', '1000efff01'),
  'starting_standstill': (510, 0, 3, 'c162d020009d2fdd', '1000effd03'),
  'starting_rolling': (510, 0, 1, '4142d02000bd2fdf', '1000efff01'),
  'resume_pid': (2041, 0, 3, 'c142fff800bd0005', '1000effd03'),
  'brake_disengage': (-650, 0, 1, '4042abe001bd541f', '1000efff01'),
  'disengaged_hold': (-650, 0, 3, 'c042abe001bd541d', '1000effd03'),
  'reengage_hold': (-650, 150, 1, '4162abe0009d541f', 'df6a209501'),
  'reengage_resume': (1021, 0, 3, 'c142e01800bd1fe5', '1000effd03'),
}


def wire_at_counter(row, counter):
  _, _, old_counter, gas_hex, brake_hex = row
  gas, brake = bytearray.fromhex(gas_hex), bytearray.fromhex(brake_hex)
  gas[0] = (gas[0] & 0x3f) | (counter << 6)
  gas[7] = (gas[7] + old_counter - counter) & 0xff
  brake[4] = (brake[4] & 0xfc) | counter
  checksum = (int.from_bytes(brake[2:4], 'big') + old_counter - counter) & 0xffff
  brake[2:4] = checksum.to_bytes(2, 'big')
  return [(0x2cb, bytes(gas), 0), (0x315, bytes(brake), 2)]


class TestVoltTransitions(unittest.TestCase):
  def test_opt_in_stock_stop_resume_keeps_numeric_and_friction_owners(self):
    from opendbc.can import CANPacker
    from opendbc.car import Bus
    from opendbc.car.gm.tests.test_ascm_intercept import params
    from opendbc.car.gm.tests.test_bolt_cc import feed, setup, native
    from opendbc.car.gm.tests.test_volt_camera_control import camera_params
    from opendbc.car.gm.tests.test_volt_camera_removed import removed_params
    from opendbc.car.gm.tests.test_volt_sdgm_control import sdgm_params
    from opendbc.safety.tests.libsafety import libsafety_py
    from openpilot.starpilot.vehicle_preferences import VehicleStartupPreferences
    from openpilot.starpilot.controller_extensions import configure_controller
    from openpilot.starpilot.longitudinal.tests.test_gm_volt_long_policy import SubMasterFixture
    from unittest.mock import patch
    release = libsafety_py.libsafety.set_safety_hooks(structs.CarParams.SafetyModel.allOutput, 0) != 0
    profiles = [params(CAR.CHEVROLET_VOLT, radar=True, accelerator=source) for source in (False, True)]
    profiles += [params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, accelerator=source, radar=radar)
                 for source in (False, True) for radar in (False, True)]
    profiles += [camera_params(radar=radar) for radar in (False, True)]
    profiles += [removed_params(alternate=source) for source in (False, True)]
    profiles += [sdgm_params(brake_c9=source) for source in (False, True)]
    if release:
      # Only gateway longitudinal profiles are admitted by actual release startup.
      profiles = [cp for cp in profiles if cp.networkLocation == structs.CarParams.NetworkLocation.gateway]
    for cp in profiles:
      with self.subTest(identity=cp.carFingerprint, word=cp.safetyConfigs[0].safetyParam):
        ci, baseline = CarInterface(cp), CarInterface(cp)
        VehicleStartupPreferences(volt_sng=True).configure_controller(ci)
        producer = SubMasterFixture(1_000_000_000)
        producer.update = lambda _: None
        with patch('openpilot.starpilot.controller_extensions.messaging.SubMaster', return_value=producer) as subscribe:
          configure_controller(ci, None)
          configure_controller(baseline, None)
        subscribe.assert_called_once_with(['deviceState', 'carState', 'longitudinalPlan'], frequency=25)
        packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
        setup(cp)
        for tick in range(24):
          now = 1_000_000_000 + tick * 40_000_000
          stop, resume = tick < 10 or tick >= 20, 10 <= tick < 15
          _, rx = feed(SimpleNamespace(update=lambda _: None), packer, now, speed=0. if stop or resume else 2., camera=True)
          rx = [m for m in rx if m[0] not in (0xBE, 0x1E1, 0x1A1)]
          rx += [packer.make_can_msg('AcceleratorPedal2', 0, {'CruiseState': 4 if stop or resume else 2}),
                 packer.make_can_msg('ASCMSteeringButton', 0, {'ACCButtons': 3 if tick == 0 else 1, 'RollingCounter': tick % 4}),
                 packer.make_can_msg('ECMAcceleratorPos', 0, {}),
                 packer.make_can_msg('EBCMBrakePedalPosition', 0, {}),
                 packer.make_can_msg('ASCMActiveCruiseControlStatus', 2, {'ACCCruiseState': 3})]
          for instance in (ci, baseline):
            instance.update([(now - 1_000_000, rx)])
            out = instance.update([(now, rx)])
            self.assertTrue(out.canValid)
            self.assertEqual(out.cruiseState.standstill, stop or resume)
          for message in rx:
            native('rx', message, now // 1000)
          libsafety_py.libsafety.safety_tick()
          if tick == 0:  # Native enters on actual falling SET edge at the next source frame.
            continue
          self.assertTrue(libsafety_py.libsafety.get_controls_allowed())
          cc = structs.CarControl(enabled=True, longActive=True)
          cc.cruiseControl.resume = resume
          cc.cruiseControl.cancel = True  # Actual non-pcm Volt Controls stock-cancel publication.
          cc.actuators.accel = .5 if resume or not stop else -2.
          cc.actuators.longControlState = (structs.CarControl.Actuators.LongControlState.starting if resume else
                                           structs.CarControl.Actuators.LongControlState.stopping if stop else
                                           structs.CarControl.Actuators.LongControlState.pid)
          for instance in (ci, baseline):
            instance.CC.frame = tick * 4
          producer.data['carState'] = ci.CS.out
          producer['longitudinalPlan'].shouldStop = stop and not resume
          for name in ('deviceState', 'carState', 'longitudinalPlan'):
            producer.logMonoTime[name] = now - 1_000_000
            producer.recv_time[name] = (now - 500_000) / 1e9
          with patch('openpilot.starpilot.longitudinal.inputs.clock_pair_ns', return_value=(now, now)), \
               patch('openpilot.starpilot.controller_extensions.time', SimpleNamespace(
                 CLOCK_BOOTTIME=7, clock_gettime_ns=lambda _, stamp=now: stamp, monotonic_ns=lambda stamp=now: stamp)):
            _, actual = ci.apply(cc.as_reader(), now)
          _, expected = baseline.apply(cc.as_reader(), now)
          self.assertEqual([(a,b,d) for a,b,d in actual if a != 0x2CB],
                           [(a,b,d) for a,b,d in expected if a != 0x2CB])
          gas = next(data for address,data,_ in actual if address == 0x2CB)
          gas_default = next(data for address,data,_ in expected if address == 0x2CB)
          self.assertEqual(bool(gas[0] & 1), not resume)
          self.assertEqual(gas[1:4], gas_default[1:4])
          for message in actual:
            self.assertTrue(native('tx', message, now // 1000), message)
        from opendbc.car.gm.longitudinal import volt_sng_release
        cc.cruiseControl.resume = True
        cc.actuators.longControlState = structs.CarControl.Actuators.LongControlState.starting
        # Each exclusion starts from packed, valid stock-STANDSTILL state.
        for name, fields in (('AcceleratorPedal2', {'CruiseState': 4, 'AcceleratorPedal2': 30}),
                             ('ECMEngineStatus', {'CruiseMainOn': 1, 'BrakePressed': 1}),
                             ('EBCMRegenPaddle', {'RegenPaddle': 2}), ('ECMPRDNL2', {'PRNDL2': 3})):
          selected = [m for m in rx if m[0] not in (0x1A1, 0xC9, 0xBD, 0x1F5)]
          selected += [packer.make_can_msg('AcceleratorPedal2', 0, {'CruiseState': 4}),
                       packer.make_can_msg('ECMEngineStatus', 0, {'CruiseMainOn': 1}),
                       packer.make_can_msg('EBCMRegenPaddle', 0, {}),
                       packer.make_can_msg('ECMPRDNL2', 0, {'PRNDL2': 4}), packer.make_can_msg(name, 0, fields)]
          # The selected physical pedal must also match the finalized gateway/ASCM brake source.
          if name == 'ECMEngineStatus':
            selected = [m for m in selected if m[0] not in (0xBE, 0xF1)]
            selected += [packer.make_can_msg('ECMAcceleratorPos', 0, {'BrakePedalPos': 10}),
                         packer.make_can_msg('EBCMBrakePedalPosition', 0, {'BrakePedalPosition': 20})]
          stamp = now + 10_000_000
          ci.update([(stamp, selected)])
          self.assertTrue(ci.CS.out.canValid)
          self.assertTrue(ci.CS.out.cruiseState.standstill)
          self.assertFalse(volt_sng_release(cp, True, cc, ci.CS, stamp, plan_current=True))
        # Re-prime with real packed neutral sources, then independently expire/future-date the observation.
        selected = [m for m in rx if m[0] != 0x1A1] + [packer.make_can_msg('AcceleratorPedal2', 0, {'CruiseState': 4})]
        stamp = now + 20_000_000
        ci.update([(stamp, selected)])
        self.assertTrue(ci.CS.out.canValid)
        self.assertTrue(volt_sng_release(cp, True, cc, ci.CS, stamp, plan_current=True))
        self.assertFalse(volt_sng_release(cp, True, cc, ci.CS, stamp - 1, plan_current=True))
        self.assertFalse(volt_sng_release(cp, True, cc, ci.CS, stamp + 101_000_000, plan_current=True))
        # Releasing the ACC-state bit never bypasses numeric gas limits or confers brake permission.
        from opendbc.car.gm import gmcan
        for demand, allowed in ((ci.CC.params.MAX_GAS, True), (ci.CC.params.MAX_GAS + .125, False)):
          command = gmcan.create_gas_regen_command(packer, 0, demand, 1, False, False)
          self.assertEqual(bool(native('tx', command, now // 1000)), allowed)
        native('rx', packer.make_can_msg('ASCMSteeringButton', 0, {'ACCButtons': 6}), stamp // 1000)
        self.assertFalse(libsafety_py.libsafety.get_controls_allowed())
        for demand, allowed in ((ci.CC.params.INACTIVE_REGEN, True), (0., False)):
          command = gmcan.create_gas_regen_command(packer, 0, demand, 1, False, False)
          self.assertEqual(bool(native('tx', command, stamp // 1000)), allowed)

  def test_continuous_controller_transitions(self):
    for alpha in (False, True):
      for alignment in range(4):
        with self.subTest(alpha=alpha, alignment=alignment):
          self.check_transitions(alpha, alignment)

  def check_transitions(self, alpha, alignment):
    fingerprint = gen_empty_fingerprint()
    fingerprint[1][0x460] = 8
    fingerprint[0][0xbe] = 8
    cp = CarInterface.get_params(CAR.CHEVROLET_VOLT, fingerprint, [], alpha, False, False)
    self.assertEqual(cp.safetyConfigs[0].safetyParam, GMSafetyFlags.EV | GMSafetyFlags.VOLT_GATEWAY_LONG)
    self.assertTrue(cp.openpilotLongitudinalControl)
    self.assertFalse(cp.pcmCruise or cp.autoResumeSng)
    controller = CarController(DBC[cp.carFingerprint], cp)
    prior = (0, 0)
    counters = []
    phases = (Phase('disabled', alignment, False, False, 12., 0., 'off'), *PHASES)
    for phase in phases:
      for _ in range(phase.frames):
        frame = controller.frame
        now = 1_000_000_000 + frame * 10_000_000
        control = structs.CarControl(enabled=phase.enabled, longActive=phase.active,
                                     orientationNED=[0., phase.pitch, 0.])
        control.cruiseControl.resume = phase.resume
        control.actuators.accel = phase.accel
        control.actuators.longControlState = getattr(structs.CarControl.Actuators.LongControlState, phase.state)
        state = structs.CarState(vEgo=phase.speed, standstill=phase.standstill,
                                 gasPressed=phase.gas_pressed, brakePressed=phase.brake_pressed,
                                 gearShifter=structs.CarState.GearShifter.drive)
        state.cruiseState.available = True
        cs = SimpleNamespace(out=state.as_reader(), cam_lka_steering_cmd_counter=0,
                             loopback_lka_steering_cmd_updated=False, loopback_lka_steering_cmd_ts_nanos=now,
                             pt_lka_steering_cmd_counter=0, pscm_status={})
        actuators, messages = controller.update(control.as_reader(), cs, now)
        actual = [tuple(m) for m in messages if m[0] in (0x2cb, 0x315)]
        self.assertFalse(any(m[0] in (0x200, 0x1e1) for m in messages), (phase.name, frame))
        if frame % 4:
          expected = []
        else:
          row = WIRE[phase.name]
          counter = (frame // 4) % 4
          expected = wire_at_counter(row, counter)
          prior = row[:2]
          counters.append(counter)
        self.assertEqual(actual, expected, (phase.name, frame))
        self.assertEqual((actuators.gas, actuators.brake), prior, (phase.name, frame))
        self.assertEqual((controller.apply_gas, controller.apply_brake), prior)
        self.assertEqual(controller.frame, frame + 1)
    self.assertTrue(all(b == (a + 1) % 4 for a, b in zip(counters, counters[1:], strict=False)))


if __name__ == '__main__':
  unittest.main()


class TestVoltCameraPedalProfiles(unittest.TestCase):
  def test_actual_factory_composes_hold_and_one_pedal_without_losing_interceptor(self):
    from opendbc.car.gm.values import (camera_acc_pedal_profile, apply_gm_auto_hold, apply_volt_one_pedal,
                                      is_gm_auto_hold, is_volt_one_pedal, is_volt_longitudinal)
    from opendbc.car.gm.startup_preferences import prepare_disable_longitudinal
    for camera in (True, False):
      for be in (True, False):
        index = int(not camera) * 2 + int(not be)
        for hold, one, start in ((False, False, 0xE200), (True, False, 0xE220),
                                 (False, True, 0xE240), (True, True, 0xE260)):
          with self.subTest(camera=camera, be=be, hold=hold, one=one):
            cp = volt_camera_pedal_params(camera=camera, be=be)
            self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE200 + index)
            apply_gm_auto_hold(cp, hold)
            apply_volt_one_pedal(cp, one, hold)
            self.assertEqual(cp.safetyConfigs[0].safetyParam, start + index)
            profile = camera_acc_pedal_profile(cp)
            self.assertTrue(profile.volt and profile.longitudinal and is_volt_longitudinal(cp))
            self.assertEqual((profile.auto_hold, profile.one_pedal), (hold, one))
            self.assertEqual(is_volt_one_pedal(cp), one)
            self.assertEqual(is_gm_auto_hold(cp), hold or one)
            prepare_disable_longitudinal(cp, True)
            self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE210 + index)
            self.assertFalse(cp.openpilotLongitudinalControl or cp.autoResumeSng)
            self.assertTrue(cp.pcmCruise)
            apply_gm_auto_hold(cp, True)
            apply_volt_one_pedal(cp, True, True)
            self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE210 + index)
        self.assertEqual(volt_camera_pedal_params(camera=camera, be=be, release=True).safetyConfigs[0].safetyParam,
                         0xE210 + index)
        self.assertEqual(volt_camera_pedal_params(camera=camera, be=be, gear=False).safetyConfigs[0].safetyParam,
                         0xE210 + index)


class TestVoltGatewayPedalProfiles(unittest.TestCase):
  def test_actual_factory_preserves_gateway_tune_and_composed_owners(self):
    from opendbc.car.gm.values import (camera_acc_pedal_profile, apply_gm_auto_hold, apply_volt_one_pedal,
                                      is_gm_auto_hold, is_volt_one_pedal, is_volt_gateway_longitudinal, CarControllerParams)
    from opendbc.car.gm.startup_preferences import prepare_disable_longitudinal
    from opendbc.car.gm.camera import policy_for
    for camera in (True, False):
      for be in (True, False):
        index = int(not camera) * 2 + int(not be)
        for hold, one, start in ((False, False, 0xE300), (True, False, 0xE320),
                                 (False, True, 0xE340), (True, True, 0xE360)):
          with self.subTest(camera=camera, be=be, hold=hold, one=one):
            cp = volt_gateway_pedal_params(camera=camera, be=be)
            self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE300 + index)
            apply_gm_auto_hold(cp, hold)
            apply_volt_one_pedal(cp, one, hold)
            self.assertEqual(cp.safetyConfigs[0].safetyParam, start + index)
            profile = camera_acc_pedal_profile(cp)
            self.assertEqual(profile.topology, "gateway")
            self.assertTrue(is_volt_gateway_longitudinal(cp))
            self.assertEqual(is_gm_auto_hold(cp), hold or one)
            self.assertEqual(is_volt_one_pedal(cp), one)
            self.assertEqual(list(cp.longitudinalTuning.kiBP), [5., 35.])
            self.assertEqual(list(cp.longitudinalTuning.kiV), [.5, .5])
            policy = policy_for(cp)
            self.assertEqual((policy.kp, policy.starting_speed, policy.stopping_decel_rate), (0., .75, 3.))
            self.assertEqual(policy.feedforward(1., 12., 0.), 1.)
            self.assertEqual(CarInterface.get_pid_accel_limits(cp, 0., 0.),
                             (CarControllerParams.ACCEL_MIN, CarControllerParams.ACCEL_MAX))
            params = CarControllerParams(cp)
            self.assertEqual((params.MAX_GAS, params.INACTIVE_REGEN), (2041., -650.))
            prepare_disable_longitudinal(cp, True)
            self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE310 + index)
            self.assertFalse(cp.openpilotLongitudinalControl or cp.pcmCruise or cp.autoResumeSng)
            apply_gm_auto_hold(cp, True)
            apply_volt_one_pedal(cp, True, True)
            self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE310 + index)
        for options in ({"release": True}, {"gear": False}):
          cp = volt_gateway_pedal_params(camera=camera, be=be, **options)
          self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE310 + index)
        self.assertTrue(volt_gateway_pedal_params(camera=camera, be=be, radar=False).dashcamOnly)

  def test_actual_parser_preserves_final_gateway_brake_sources(self):
    from opendbc.can import CANPacker
    from opendbc.car import Bus
    from opendbc.car.gm import gmcan
    from opendbc.car.gm.tests.test_cc_gateway_stock import pt_frames
    for camera in (True, False):
      for be in (True, False):
        with self.subTest(camera=camera, be=be):
          from opendbc.car.gm.values import apply_gm_auto_hold
          cp = volt_gateway_pedal_params(camera=camera, be=be)
          apply_gm_auto_hold(cp, True)
          ci = CarInterface(cp)
          packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
          for tick in range(64):
            pressed = tick >= 48
            frames = [frame for frame in pt_frames(packer, counter=tick % 4, acc_cruise=2)
                      if frame[0] not in (0xBE, 0xF1, 0xC9)]
            analog = 0 if pressed else 8
            if not be:
              analog = 6 if pressed else 5
            frames += [packer.make_can_msg('ECMEngineStatus', 0,
                       {'CruiseMainOn': 1, 'BrakePressed': pressed if be else not pressed}),
                       packer.make_can_msg('ECMAcceleratorPos' if be else 'EBCMBrakePedalPosition', 0,
                       {'BrakePedalPos': analog} if be else {'BrakePedalPosition': analog}),
                       packer.make_can_msg('EBCMRegenPaddle', 0, {})]
            if camera:
              frames += [packer.make_can_msg('ASCMLKASteeringCmd', 2, {'RollingCounter': tick % 4}),
                         packer.make_can_msg('AEBCmd', 2, {}),
                         packer.make_can_msg('ASCMActiveCruiseControlStatus', 2, {})]
            if tick % 2 == 0:
              sensor = bytearray.fromhex('0279012a0000')
              sensor[4] = tick // 2 % 16
              sensor[5] = gmcan.pedal_crc(sensor)
              frames.append((0x201, bytes(sensor), 0))
            state = ci.update([(1_000_000_000 + tick * 10_000_000, frames)])
            if tick >= 40:
              self.assertTrue(state.canValid)
              self.assertTrue(state.cruiseState.available)
              self.assertEqual(state.brakePressed, pressed)
              self.assertAlmostEqual(ci.CS.gm_auto_hold_brake, analog if be else analog / 208, places=6)

  def test_actual_stock_parser_and_cancel_use_fresh_neutral_counter(self):
    from opendbc.can import CANPacker
    from opendbc.car import Bus
    from opendbc.car.gm import gmcan
    from opendbc.car.gm.tests.test_cc_gateway_stock import pt_frames
    from opendbc.car.gm.values import CruiseButtons
    for camera in (True, False):
      for be in (True, False):
        with self.subTest(camera=camera, be=be):
          cp = volt_gateway_pedal_params(camera=camera, be=be, release=True)
          ci = CarInterface(cp)
          packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
          command = structs.CarControl()
          command.cruiseControl.cancel = True
          cancellations = []
          for tick in range(72):
            now = 1_000_000_000 + tick * 10_000_000
            counter = tick % 4 if tick < 52 or tick >= 64 else 3
            frames = [frame for frame in pt_frames(packer, counter=counter, acc_cruise=2 if tick < 64 else 0)
                      if frame[0] not in (0xBE, 0xF1, 0x1E1)]
            frames += [gmcan.create_buttons(packer, 0, counter, CruiseButtons.UNPRESS),
                       packer.make_can_msg('ECMAcceleratorPos' if be else 'EBCMBrakePedalPosition', 0,
                                           {'BrakePedalPos': 0} if be else {'BrakePedalPosition': 0}),
                       packer.make_can_msg('EBCMRegenPaddle', 0, {})]
            if camera:
              frames += [packer.make_can_msg('ASCMLKASteeringCmd', 2, {'RollingCounter': tick % 4}),
                         packer.make_can_msg('AEBCmd', 2, {}),
                         packer.make_can_msg('ASCMActiveCruiseControlStatus', 2, {})]
            state = ci.update([(now, frames)])
            _, sends = ci.apply(command.as_reader(), now)
            buttons = [frame for frame in sends if frame[0] == 0x1E1]
            if tick >= 40:
              self.assertTrue(state.canValid)
              self.assertTrue(all(frame[2] == 2 for frame in buttons))
              if tick >= 62:
                self.assertEqual(buttons, [])
              cancellations.extend(buttons)
          self.assertTrue(cancellations)


class TestVoltAscmPedalProfiles(unittest.TestCase):
  def test_stale_physical_source_withdraws_dashboard_while_enabled(self):
    from opendbc.can import CANPacker
    from opendbc.car import Bus
    from opendbc.car.gm import gmcan
    from opendbc.car.gm.tests.test_cc_gateway_stock import pt_frames
    cp = volt_ascm_pedal_params()
    ci = CarInterface(cp)
    ci.CC.camera_pedal_input = SimpleNamespace(update=lambda now: True)
    packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
    command = structs.CarControl()
    command.enabled = True
    command.longActive = True
    command.actuators.accel = .2
    dashboards = []
    healthy_dashboards = []
    for tick in range(180):
      now = 1_000_000_000 + tick * 10_000_000
      frames = [frame for frame in pt_frames(packer, counter=tick % 4, acc_cruise=2)
                if frame[0] not in (0xF1, 0x184) or tick < 40]
      frames += [packer.make_can_msg('EBCMRegenPaddle', 0, {}),
                 packer.make_can_msg('ASCMLKASteeringCmd', 2, {'RollingCounter': tick % 4}),
                 packer.make_can_msg('ASCMActiveCruiseControlStatus', 2, {})]
      if tick % 2 == 0:
        sensor = bytearray.fromhex('0279012a0000')
        sensor[4] = tick // 2 % 16
        sensor[5] = gmcan.pedal_crc(sensor)
        frames.append((0x201, bytes(sensor), 0))
      ci.update([(now, frames)])
      _, sends = ci.apply(command.as_reader(), now)
      if 32 <= tick < 40:
        healthy_dashboards += [frame for frame in sends if frame[0] == 0x370]
      if tick >= 160:
        dashboards += [frame for frame in sends if frame[0] == 0x370]
    self.assertTrue(healthy_dashboards)
    self.assertTrue(all(frame[1][2] & 0x80 for frame in healthy_dashboards))
    self.assertTrue(command.enabled)
    self.assertTrue(dashboards)
    self.assertTrue(all(not (frame[1][2] & 0x80) for frame in dashboards))

  def test_actual_factory_admits_hardware_without_sascm_and_preserves_tune(self):
    from opendbc.car.gm.values import (camera_acc_pedal_profile, apply_gm_auto_hold, apply_volt_one_pedal,
                                      is_gm_auto_hold, is_volt_one_pedal, is_volt_ascm_longitudinal, CarControllerParams)
    from opendbc.car.gm.startup_preferences import prepare_disable_longitudinal
    from opendbc.car.gm.camera import policy_for
    for be in (True, False):
      for radar in (False, True):
        index = int(radar) * 2 + int(not be)
        for sascm, alpha in ((False, False), (False, True), (True, False), (True, True)):
          for hold, one, start in ((False, False, 0xE400), (True, False, 0xE420),
                                   (False, True, 0xE440), (True, True, 0xE460)):
            with self.subTest(be=be, radar=radar, sascm=sascm, alpha=alpha, hold=hold, one=one):
              cp = volt_ascm_pedal_params(be=be, radar=radar, sascm=sascm, alpha=alpha)
              self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE400 + index)
              self.assertEqual(cp.alphaLongitudinalAvailable, sascm)
              apply_gm_auto_hold(cp, hold)
              apply_volt_one_pedal(cp, one, hold)
              self.assertEqual(cp.safetyConfigs[0].safetyParam, start + index)
              profile = camera_acc_pedal_profile(cp)
              self.assertEqual((profile.topology, profile.radar, profile.removed), ("ascm", radar, False))
              self.assertTrue(is_volt_ascm_longitudinal(cp))
              self.assertEqual(is_gm_auto_hold(cp), hold or one)
              self.assertEqual(is_volt_one_pedal(cp), one)
              self.assertEqual(list(cp.longitudinalTuning.kiBP), [5., 35.])
              self.assertEqual(list(cp.longitudinalTuning.kiV), [.5, .5])
              policy = policy_for(cp)
              self.assertEqual((policy.kp, policy.starting_speed, policy.stopping_decel_rate), (0., .25, 1.))
              self.assertEqual(policy.feedforward(1., 12., 0.), 1.)
              self.assertEqual(CarInterface.get_pid_accel_limits(cp, 0., 0.),
                               (CarControllerParams.ACCEL_MIN, CarControllerParams.ACCEL_MAX))
              params = CarControllerParams(cp)
              self.assertEqual((params.MAX_GAS, params.INACTIVE_REGEN), (2041., -650.))
              prepare_disable_longitudinal(cp, True)
              self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE410 + index)
              self.assertFalse(cp.openpilotLongitudinalControl or cp.pcmCruise or cp.autoResumeSng)
              apply_gm_auto_hold(cp, True)
              apply_volt_one_pedal(cp, True, True)
              self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE410 + index)
        if be:
          for length in (6, 7, 8):
            self.assertEqual(volt_ascm_pedal_params(radar=radar, be_length=length).safetyConfigs[0].safetyParam,
                             0xE400 + index)
          self.assertTrue(volt_ascm_pedal_params(radar=radar, be_length=5).dashcamOnly)
        for options in ({"release": True}, {"gear": False}):
          cp = volt_ascm_pedal_params(be=be, radar=radar, **options)
          self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE410 + index)


class TestVoltCameraLaunchCurrentSchema(unittest.TestCase):
  def test_ascm_mirrored_pedal_does_not_move_friction_braking_off_powertrain(self):
    from opendbc.car.gm.aol import qualified_gm
    from opendbc.car.gm.values import is_volt_one_pedal
    from opendbc.car.gm.tests.test_ascm_intercept import params
    from openpilot.starpilot.vehicle_preferences import VehicleStartupPreferences

    for pedal, radar, auto_hold, one_pedal in (
      (False, True, False, False), (True, True, False, False), (True, False, False, False),
      (False, True, True, False), (True, True, True, False),
      (False, True, False, True), (True, True, False, True),
      (False, True, True, True), (True, True, True, True),
    ):
      cp = volt_ascm_pedal_params(be=False, radar=radar) if pedal else params(
        CAR.CHEVROLET_VOLT_ASCM, sascm=True, accelerator=False, radar=True, alpha=True)
      cp.carVin = '1G1RD6S50JU000001'
      pt = {0xF1: 6, 0xC9: 8, 0x180: 4, 0x184: 8, 0x1C4: 8, 0x1E1: 7, 0x2FF: 4, 0x348: 5, 0x34A: 5, 0x370: 6}
      if pedal:
        pt[0x201] = 6
      startup = {0: pt, 1: {0x460: 8, 0x474: 8} if radar else {}, 2: dict(pt)}
      prefs = VehicleStartupPreferences(gm_auto_hold=auto_hold, volt_one_pedal=one_pedal)
      stock_cp = prefs.prepare(cp.as_reader().as_builder())
      prefs.finalize(stock_cp)
      stock = CarInterface(stock_cp)
      self.assertFalse(stock.CC.volt_ascm_camera_brake)
      cp = prefs.prepare(cp, fingerprints=startup)
      ci = CarInterface(cp)
      prefs.finalize(cp)
      prefs.configure_controller(ci)
      self.assertTrue(qualified_gm(cp))
      self.assertFalse(ci.CC.volt_ascm_camera_brake)
      self.assertEqual(ci.CC.gm_auto_hold, auto_hold)
      self.assertEqual(is_volt_one_pedal(cp), one_pedal)
      self.assertEqual(cp.safetyConfigs[0].safetyParam, stock_cp.safetyConfigs[0].safetyParam)
      command = structs.CarControl.new_message().as_reader()
      stock.update([(1_000_000_000, [])])
      ci.update([(1_000_000_000, [])])
      _, original = stock.apply(command, 1_000_000_000)
      _, candidate = ci.apply(command, 1_000_000_000)
      self.assertEqual(original, candidate)
      self.assertEqual([bus for addr, _, bus in candidate if addr == 0x315], [0])

  def test_ascm_reversed_pedal_tracks_do_not_fault_acc(self):
    from opendbc.car.gm.gmcan import pedal_crc

    for be in (False, True):
      ci = CarInterface(volt_ascm_pedal_params(be=be))
      for counter, (first, second, corrupt, reversed_tracks, pressed) in enumerate((
        (592, 305, False, False, False),
        (305, 592, True, False, False),
        (305, 592, False, True, False),
        (592, 1122, False, True, True),
        (592, 305, False, True, False),
      )):
        data = first.to_bytes(2, 'big') + second.to_bytes(2, 'big') + bytes([counter])
        data += bytes([pedal_crc(data) ^ int(corrupt)])
        ci.update([(1_000_000_000 + counter * 10_000_000, [(0x201, data, 0)])])
        self.assertEqual(ci.CS.volt_ascm_pedal_reversed, reversed_tracks)
        self.assertFalse(ci.CS.out.accFaulted)
        self.assertEqual(ci.CS.out.gasPressed, pressed)

  def test_ascm_launch_echo_requires_receipt_and_fresh_physical_rest(self):
    from opendbc.car.gm import gmcan

    def sample(first, second, idx):
      data = first.to_bytes(2, 'big') + second.to_bytes(2, 'big') + bytes([idx])
      return (0x201, data + bytes([gmcan.pedal_crc(data)]), 0)

    for bus, be, delay, level, tracks, expected in (
      (128, False, 40, 19, (313, 601), False),
      (192, False, 40, 19, (313, 601), True),
      (0, False, 40, 19, (313, 601), True),
      (128, True, 40, 19, (313, 601), True),
      (128, False, 130, 19, (313, 601), True),
      (128, False, 40, 19, None, True),
      (128, False, 40, 21, (311, 594), False),
      (128, False, 70, 21, (308, 592), False),
      (128, False, 121, 21, (311, 594), True),
      (128, False, 40, 21, None, True),
      (128, True, 40, 21, (311, 594), True),
      (128, False, 40, 22, (313, 601), True),
      (128, False, 40, 21, (370, 710), True),
      (192, False, 40, 21, (313, 601), True),
      (128, False, 40, 19, (370, 710), True),
      (128, False, 40, 19, (512, 980), True),
    ):
      ci = CarInterface(volt_ascm_pedal_params(be=be))
      now = 1_000_000_000
      for idx in range(3):
        ci.update([(now + idx * 10_000_000, [sample(313, 601, idx)])])
      now += 30_000_000
      ci.update([(now, [(0x200, gmcan.create_volt_ascm_launch(1)[1], bus)])])
      frames = [(0x1C4, bytes([0, 128, 0, 0, 0, level, 0, 0]), 0)]
      if tracks:
        frames.append(sample(*tracks, 3))
      ci.update([(now + delay * 1_000_000, frames)])
      self.assertEqual(ci.CS.out.gasPressed, expected, (bus, be, delay, level, tracks))

  def test_sascm_receipt_does_not_reclassify_held_ecm_sample(self):
    from opendbc.car.gm import gmcan

    def sensor(idx, first=311, second=600):
      data = first.to_bytes(2, 'big') + second.to_bytes(2, 'big') + bytes([idx])
      return (0x201, data + bytes([gmcan.pedal_crc(data)]), 0)

    ci = CarInterface(volt_ascm_pedal_params(be=False, sascm=True))
    start = 1_000_000_000

    def update(ms, *frames):
      ci.update([(start + ms * 1_000_000, list(frames))])
      return ci.CS.out.gasPressed

    for i in range(3):
      update(i * 10, sensor(i))
    update(30, sensor(3), (0x2FF, b'\x01\x00\x00\x00', 0), (0x200, gmcan.create_volt_ascm_launch(1)[1], 128))
    ecm = (0x1C4, bytes([0, 128, 0, 0, 0, 19, 0, 0]), 0)
    self.assertFalse(update(60, sensor(4), ecm))
    self.assertTrue(ci.CS.volt_ascm_echo)
    self.assertFalse(update(70, sensor(5), (0x200, gmcan.create_volt_ascm_launch(2)[1], 128)))
    self.assertFalse(update(80, sensor(6)))
    self.assertEqual(ci.CS.volt_ascm_ecm_ns, start + 60_000_000)
    self.assertEqual(ci.CS.volt_ascm_echo_ns, start + 60_000_000)
    self.assertTrue(update(90, sensor(7, 321, 616)))
    self.assertFalse(ci.CS.volt_ascm_echo)

    # A later receipt cannot extend the first response's 120 ms window.
    update(100, sensor(8))
    update(110, sensor(9))
    update(120, sensor(10), (0x2FF, b'\x01\x00\x00\x00', 0))
    self.assertFalse(update(130, sensor(11), ecm))
    self.assertFalse(update(140, sensor(12), (0x200, gmcan.create_volt_ascm_launch(3)[1], 128)))
    self.assertTrue(update(191, sensor(13)))

  def test_f1_pedal_launch_requires_live_feedback_and_ends_after_four_frames(self):
    for interrupt in ('none', 'missing', 'wrong_counter', 'stale', 'driver', 'brake', 'regen', 'moving', 'cancel',
                      'plan', 'rest', 'acc_fault', 'echo', 'resume', 'acc_moving', 'no_ecm', 'wheel', 'early_sample', 'timeout', 'unhealthy', 'late_receipt'):
      with self.subTest(interrupt=interrupt):
        ci = CarInterface(volt_ascm_pedal_params(be=False))
        now = 1_000_000_000
        ci.update([(now, [])])
        cs = ci.CS
        cs.camera_pedal_forward = cs.pedal_sensor_healthy = cs.volt_ascm_pedal_reversed = True
        cs.volt_ascm_rest_samples = 3
        state = structs.CarState(canValid=True, standstill=True, gearShifter=structs.CarState.GearShifter.drive)
        state.cruiseState.available = state.cruiseState.standstill = True
        command = structs.CarControl(enabled=True, longActive=True)
        command.cruiseControl.resume = True
        command.actuators.accel = .5
        ci.CC.camera_pedal_input = SimpleNamespace(update=lambda now: True)
        ci.CC.volt_sng = True
        ci.CC.volt_sng_plan_input = SimpleNamespace(update=lambda now: True)
        for i in range(-2, 21 if interrupt == 'none' else 5):
          ci.CC.frame = 4 * (i + 5)
          now += 40_000_000
          cs.camera_pedal_sources = cs.volt_sng_sources = ((now, 100_000_000),) * 8
          cs.pedal_sensor_ts_nanos = now
          if i % 4 == 1:
            cs.volt_ascm_launch_ns = now - 36_000_000
            cs.volt_ascm_launch_counter = 1
          # A zero sample 10 ms after receipt is too early to rule out feedback.
          cs.volt_ascm_ecm_ns = now - 26_000_000
          if i == 4:
            if interrupt == 'early_sample':
              cs.volt_ascm_launch_ns = now - 110_000_000
            state.gasPressed = interrupt == 'driver'
            state.brakePressed = interrupt == 'brake'
            state.regenBraking = interrupt == 'regen'
            state.accFaulted = interrupt == 'acc_fault'
            state.standstill = interrupt != 'moving'
            state.cruiseState.standstill = interrupt != 'acc_moving'
            command.enabled = interrupt != 'cancel'
            command.cruiseControl.resume = interrupt != 'resume'
            cs.volt_ascm_echo = interrupt == 'echo'
            state.canTimeout = interrupt == 'timeout'
            cs.pedal_sensor_healthy = interrupt != 'unhealthy'
            if interrupt == 'late_receipt':
              cs.volt_ascm_launch_ns = now - 9_000_000
              cs.pedal_sensor_ts_nanos = now - 12_000_000
              cs.volt_ascm_ecm_ns = now - 5_000_000
            if interrupt == 'no_ecm':
              cs.volt_ascm_ecm_ns = now - 170_000_000
            if interrupt == 'wheel':
              cs.camera_pedal_rear = (.3732, .4976)
            if interrupt == 'plan':
              ci.CC.volt_sng_plan_input = SimpleNamespace(update=lambda now: False)
            elif interrupt == 'missing':
              cs.volt_ascm_launch_ns = 0
            elif interrupt == 'wrong_counter':
              cs.volt_ascm_launch_counter = 0
            elif interrupt == 'stale':
              cs.pedal_sensor_ts_nanos -= 21_000_000
            elif interrupt == 'rest':
              cs.volt_ascm_rest_samples = 0
          cs.out = state.as_reader()
          _, sends = ci.apply(command.as_reader(), now)
          pedal, = [data for addr, data, _ in sends if addr == 0x200]
          active = i == 0 or (interrupt == 'none' and i in (4, 8, 12))
          self.assertEqual(bool(pedal[4] & 0x80), active, (interrupt, i))
          self.assertEqual(pedal[4] & 0xf, (i + 5) % 4)
          if i < 0:
            self.assertTrue(next(data for addr, data, _ in sends if addr == 0x2CB)[0] & 1)
            self.assertEqual(ci.CC.volt_ascm_launch_frames, 0)
          if active:
            self.assertEqual(pedal[:4], bytes.fromhex('019b0324'))
            self.assertEqual(ci.CC.apply_gas, ci.CC.params.INACTIVE_REGEN)
            self.assertEqual(ci.CC.apply_brake, 0)

  def test_sascm_low_first_launch_and_acc_handoff(self):
    from opendbc.car.gm import gmcan
    from opendbc.car.gm.values import CruiseButtons

    for stop in ('motion', 'timeout', 'no_response', 'cancel', 'driver', 'plan', 'receipt', 'stale', 'no_sascm', 'opt_out'):
      with self.subTest(stop=stop):
        ci = CarInterface(volt_ascm_pedal_params(be=False, sascm=True))
        now = 1_000_000_000
        ci.update([(now, [])])
        cs = ci.CS
        ci.CC.camera_pedal_input = SimpleNamespace(update=lambda _: True)
        ci.CC.volt_sng = stop != 'opt_out'
        ci.CC.volt_sng_plan_input = SimpleNamespace(update=lambda _: True)
        command = structs.CarControl(enabled=True, longActive=True)
        command.cruiseControl.resume = command.cruiseControl.cancel = True  # Non-PCM Controls sets both.
        command.actuators.accel = .5
        state = structs.CarState(canValid=True, standstill=True, gearShifter=structs.CarState.GearShifter.drive)
        state.cruiseState.available = state.cruiseState.standstill = True
        cs.camera_pedal_forward = cs.pedal_sensor_healthy = cs.volt_ascm_pedal_reversed = True
        cs.volt_ascm_rest_samples = 3
        count = {'opt_out': 0, 'no_sascm': 0, 'no_response': 3, 'timeout': 33}.get(stop, 6)
        for i in range(count + 3):
          now += 40_000_000
          ci.CC.frame = (i + 1) * 4
          cs.camera_pedal_sources = cs.volt_sng_sources = ((now, 100_000_000),) * 8
          cs.pedal_sensor_ts_nanos = now
          cs.volt_ascm_sascm_ns = 0 if stop == 'no_sascm' else now
          if 0 < i <= count:
            cs.volt_ascm_launch_ns = now - 38_000_000
            cs.volt_ascm_launch_counter = i % 4
            cs.volt_ascm_ecm_ns = now - 10_000_000
            cs.volt_ascm_echo = stop != 'no_response'
            if cs.volt_ascm_echo:
              cs.volt_ascm_echo_ns = cs.volt_ascm_ecm_ns
          if i == count:
            if stop == 'motion':
              state.standstill = False
              state.vEgo = .12
              cs.camera_pedal_rear = (.3732, .0)
            elif stop == 'cancel':
              cs.cruise_buttons = CruiseButtons.CANCEL
            elif stop == 'driver':
              state.gasPressed = True
            elif stop == 'plan':
              ci.CC.volt_sng_plan_input = SimpleNamespace(update=lambda _: False)
            elif stop == 'receipt':
              cs.volt_ascm_launch_counter = None
            elif stop == 'stale':
              cs.pedal_sensor_ts_nanos -= 21_000_000
          if i > count:
            cs.volt_ascm_echo = False
          cs.out = state.as_reader()
          _, sends = ci.apply(command.as_reader(), now)
          frames = {addr: data for addr, data, _ in sends}
          idx = (i + 1) % 4
          expected = gmcan.create_volt_ascm_launch(idx) if i < count else gmcan.create_pedal_command(ci.CC.packer_pt, 0, idx)
          self.assertEqual(frames[0x200], expected[1], i)
          self.assertNotIn(0x1E1, frames)
          self.assertTrue(frames[0x2CB][0] & 1 and frames[0x370][2] & 128)
          self.assertEqual(ci.CC.apply_brake, 0)
          if stop == 'motion' and i > count:
            self.assertGreater(ci.CC.apply_gas, ci.CC.params.INACTIVE_REGEN)
          else:
            self.assertEqual(ci.CC.apply_gas, ci.CC.params.INACTIVE_REGEN)

  def test_f1_interceptor_keeps_acc_state_separate_from_actuation(self):
    from opendbc.car.gm import gmcan

    for legacy in (False, True):
      cp = volt_ascm_pedal_params(be=False)
      if legacy:
        cp.safetyConfigs[0].safetyParam = 0xEA01
      ci = CarInterface(cp)
      ci.CC.camera_pedal_input = ci.CC.volt_sng_plan_input = SimpleNamespace(update=lambda now: True)
      ci.CC.volt_sng = True
      now = 1_000_000_000
      ci.update([(now, [])])
      cs = ci.CS
      cs.camera_pedal_sources = cs.volt_sng_sources = ((now, 100_000_000),) * 8
      cs.camera_pedal_forward = cs.pedal_sensor_healthy = True
      cs.pedal_sensor_ts_nanos = now
      state = structs.CarState(canValid=True, gearShifter=structs.CarState.GearShifter.drive)
      state.cruiseState.available = True
      command = structs.CarControl(enabled=True, longActive=True)
      command.actuators.accel = .5
      for scenario in ('override', 'launch', 'volt_launch', 'brake', 'regen', 'fault', 'stale', 'disabled', 'sng', 'stale_plan', 'manual_resume'):
        cs.volt_ascm_rest_samples = 3 if scenario in ('volt_launch', 'stale_plan', 'manual_resume') else 0
        cs.volt_ascm_pedal_reversed = scenario in ('volt_launch', 'sng', 'stale_plan', 'manual_resume')
        ci.CC.volt_sng = scenario != 'manual_resume'
        ci.CC.volt_sng_plan_input = SimpleNamespace(update=lambda now, current=scenario != 'stale_plan': current)
        state.gasPressed = scenario == 'override'
        state.brakePressed = scenario == 'brake'
        state.regenBraking = scenario == 'regen'
        state.accFaulted = scenario == 'fault'
        state.cruiseState.standstill = state.standstill = not state.gasPressed
        cs.pedal_sensor_healthy = scenario != 'stale'
        cs.out = state.as_reader()
        command.enabled = scenario != 'disabled'
        command.longActive = command.enabled and not state.gasPressed
        command.cruiseControl.resume = state.standstill
        ci.CC.frame = 8 if scenario == 'volt_launch' else 0
        _, sends = ci.apply(command.as_reader(), now)
        frames = {a: data for a, data, _ in sends}
        expected_acc = scenario in ('stale_plan', 'manual_resume', 'override', 'launch', 'volt_launch')
        self.assertEqual(bool(frames[0x2CB][0] & 1), expected_acc, scenario)
        self.assertEqual(bool(frames[0x370][2] & 0x80), scenario in ('launch', 'volt_launch', 'sng', 'stale_plan', 'manual_resume', 'override'))
        if scenario == 'volt_launch':
          self.assertEqual(frames[0x200], bytes.fromhex('019b032482cf'))
          # A rejected launch never reached the pedal. Fill the missing
          # counter exactly once with zero, then continue the normal cadence.
          ci.CC.observe_pedal_rejections([(now + 3_000_000, [(0x200, frames[0x200], 192)])])
          _, recovery = ci.apply(command.as_reader(), now + 10_000_000)
          self.assertEqual([m for m in recovery if m[0] == 0x200], [gmcan.create_pedal_command(ci.CC.packer_pt, 0, 2)])
          _, repeated = ci.apply(command.as_reader(), now + 20_000_000)
          self.assertFalse(any(m[0] == 0x200 for m in repeated))
          # A second request before ECM feedback must send neutral.
          ci.CC.frame = 12
          _, retry = ci.apply(command.as_reader(), now + 40_000_000)
          self.assertIn(gmcan.create_pedal_command(ci.CC.packer_pt, 0, 3), retry)
          self.assertEqual(ci.CC.apply_gas, ci.CC.params.INACTIVE_REGEN)
          self.assertEqual(ci.CC.apply_brake, 0)
          # The pedal pulse ends before the ECU leaves ACC standstill.
          for frame, override in ((4, True), (8, False)):
            state.gasPressed = override
            command.longActive = not override
            state.standstill = False
            state.vEgo = .22
            cs.camera_pedal_rear = (.79, .79)
            cs.out = state.as_reader()
            ci.CC.frame = frame
            _, follow = ci.apply(command.as_reader(), now + frame * 10_000_000)
            departure = {a: data for a, data, _ in follow}
            self.assertTrue(departure[0x2CB][0] & 1)
            self.assertFalse(departure[0x200][4] & 0x80)
            self.assertEqual(ci.CC.apply_gas, ci.CC.params.INACTIVE_REGEN)
            self.assertEqual(ci.CC.apply_brake, 0)
          state.vEgo = 0.
          cs.camera_pedal_rear = (0., 0.)
        else:
          self.assertEqual(frames[0x200], gmcan.create_pedal_command(ci.CC.packer_pt, 18 / 255 if scenario == 'launch' else 0, 0)[1])
        self.assertEqual(ci.CC.apply_gas, ci.CC.params.INACTIVE_REGEN)
        self.assertEqual(ci.CC.apply_brake, 0)

      state.standstill = state.cruiseState.standstill = False
      state.vEgo = 4.
      cs.out = state.as_reader()
      command.cruiseControl.resume = False
      command.actuators.accel = -2.
      command.actuators.longControlState = structs.CarControl.Actuators.LongControlState.pid
      ci.CC.frame = 0
      _, sends = ci.apply(command.as_reader(), now)
      brakes = [(bus, -int.from_bytes(data[:2], "big") & 0xfff) for addr, data, bus in sends if addr == 0x315]
      self.assertGreater(ci.CC.apply_brake, 0)
      self.assertEqual(brakes, [(2 if legacy else 0, ci.CC.apply_brake)])
      self.assertIn(gmcan.create_pedal_command(ci.CC.packer_pt, 0, 0), sends)

  def test_ascm_pedal_resume_uses_the_controller_clock(self):
    from unittest.mock import patch
    from openpilot.starpilot.controller_extensions import configure_controller
    from openpilot.starpilot.vehicle_preferences import VehicleStartupPreferences

    for radar in (False, True):
      ci = CarInterface(volt_ascm_pedal_params(be=False, radar=radar))
      VehicleStartupPreferences(volt_sng=True).configure_controller(ci)
      with patch('openpilot.starpilot.controller_extensions.messaging.SubMaster'):
        configure_controller(ci, None)
      resume = ci.CC.volt_sng_plan_input
      self.assertEqual(ci.CS.steering_authority.enabled, radar)
      self.assertEqual(resume.boottime, radar)
      resume.sm['longitudinalPlan'].shouldStop = False
      with patch.object(resume.freshness, 'current', return_value=True), \
           patch('openpilot.starpilot.controller_extensions.time.CLOCK_BOOTTIME', 7, create=True), \
           patch('openpilot.starpilot.controller_extensions.time.clock_gettime_ns', return_value=3_000_000_000), \
           patch('openpilot.starpilot.controller_extensions.time.monotonic_ns', return_value=2_000_000_000):
        self.assertTrue(resume.update(3_000_000_000 if radar else 2_000_000_000))
        self.assertFalse(resume.update(2_000_000_000 if radar else 3_000_000_000))

  def test_actual_parser_launch_preserves_physical_standstill_bypass(self):
    from opendbc.can import CANPacker
    from opendbc.car import Bus
    from opendbc.car.gm.tests.test_cc_gateway_stock import pt_frames
    from opendbc.car.gm import gmcan
    from openpilot.common.params import Params
    from openpilot.common.prefix import OpenpilotPrefix
    from openpilot.starpilot.controller_extensions import configure_controller
    with OpenpilotPrefix():
      settings = Params()
      settings.put_bool('OpenpilotEnabledToggle', True, block=True)
      cp = volt_camera_pedal_params(alpha=True)
      ci = CarInterface(cp)
      configure_controller(ci, settings)
      packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
      command = structs.CarControl(enabled=True, longActive=True)
      command.cruiseControl.resume = True
      command.actuators.accel = .5
      for tick in range(64):
        now = 1_000_000_000 + tick * 10_000_000
        raw = 200 if tick < 44 else 34 if tick < 50 else 0
        frames = pt_frames(packer, counter=tick % 4, acc_cruise=4)
        frames = [frame for frame in frames if frame[0] not in (0x34A, 0x348)]
        frames += [packer.make_can_msg('EBCMWheelSpdRear', 0, {'RLWheelSpd': raw * .0311, 'RRWheelSpd': raw * .0311}),
                   packer.make_can_msg('EBCMWheelSpdFront', 0, {'FLWheelSpd': (200 if 50 <= tick < 55 else raw) * .0311,
                                                                     'FRWheelSpd': (200 if 50 <= tick < 55 else raw) * .0311}),
                   packer.make_can_msg('EBCMRegenPaddle', 0, {}),
                   packer.make_can_msg('ASCMLKASteeringCmd', 2, {'RollingCounter': tick % 4}),
                   packer.make_can_msg('AEBCmd', 2, {}),
                   packer.make_can_msg('ASCMActiveCruiseControlStatus', 2, {'ACCCruiseState': 4})]
        if tick % 2 == 0:
          sensor = bytearray.fromhex('0279012a0000')
          sensor[4] = tick // 2 % 16
          sensor[5] = gmcan.pedal_crc(sensor)
          frames.append((0x201, bytes(sensor), 0))
        state = ci.update([(now, frames)])
        ci.apply(command.as_reader(), now)
        if tick in (44, 52):
          self.assertTrue(state.canValid)
          self.assertGreater(state.vEgo, .3)
          self.assertEqual(state.standstill, tick == 52)
          self.assertEqual(ci.CC.camera_pedal_launch, tick == 52)


class TestVoltSdgmPedalProfiles(unittest.TestCase):
  def test_actual_parser_uses_be_threshold_and_f1_c9_pressed(self):
    from opendbc.can import CANPacker
    from opendbc.car import Bus
    from opendbc.car.gm.tests.test_cc_gateway_stock import pt_frames
    for be in (True, False):
      cp = volt_sdgm_pedal_params(be=be)
      ci = CarInterface(cp)
      packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
      for tick in range(64):
        pressed = tick >= 48
        frames = [frame for frame in pt_frames(packer, counter=tick % 4, acc_cruise=2)
                  if frame[0] not in (0xBE, 0xF1, 0xC9)]
        frames += [packer.make_can_msg('ECMEngineStatus', 0,
                   {'CruiseMainOn': 1, 'BrakePressed': not pressed if be else pressed}),
                   packer.make_can_msg('ECMAcceleratorPos' if be else 'EBCMBrakePedalPosition', 0,
                   {'BrakePedalPos': 8 if pressed else 0} if be else {'BrakePedalPosition': 0 if pressed else 30}),
                   packer.make_can_msg('EBCMRegenPaddle', 0, {}),
                   packer.make_can_msg('ASCMLKASteeringCmd', 2, {'RollingCounter': tick % 4}),
                   packer.make_can_msg('ASCMActiveCruiseControlStatus', 2, {})]
        state = ci.update([(1_000_000_000 + tick * 10_000_000, frames)])
        if tick >= 40:
          self.assertEqual(state.brakePressed, pressed)

  def test_actual_factory_preserves_sdgm_topology_and_composition(self):
    from opendbc.car.gm.values import camera_acc_pedal_profile, apply_gm_auto_hold, apply_volt_one_pedal
    from opendbc.car.gm.startup_preferences import prepare_disable_longitudinal
    for be in (True, False):
      for radar in (False, True):
        for sascm in (False, True):
          for alpha in (False, True):
            cp = volt_sdgm_pedal_params(be=be, radar=radar, sascm=sascm, alpha=alpha)
            self.assertEqual(cp.alphaLongitudinalAvailable, sascm)
            self.assertTrue(cp.openpilotLongitudinalControl)
            self.assertFalse(cp.pcmCruise)
            self.assertEqual(cp.radarUnavailable, not radar)
            for hold, one, base in ((False, False, 0xE500), (True, False, 0xE520),
                                    (False, True, 0xE540), (True, True, 0xE560)):
              choice = cp.as_reader().as_builder()
              apply_gm_auto_hold(choice, hold)
              apply_volt_one_pedal(choice, one, hold)
              self.assertEqual(choice.safetyConfigs[0].safetyParam, base + 2 * int(radar) + int(not be))
              self.assertIsNotNone(camera_acc_pedal_profile(choice))
              prepare_disable_longitudinal(choice, True)
              self.assertFalse(choice.openpilotLongitudinalControl)
              self.assertFalse(choice.pcmCruise)
              self.assertEqual(choice.safetyConfigs[0].safetyParam, 0xE510 + 2 * int(radar) + int(not be))

  def test_retention_requires_explicit_auto_hold_owner(self):
    from opendbc.car.gm.values import apply_gm_auto_hold, apply_volt_one_pedal
    from opendbc.car.gm.auto_hold import config_for, stopped_for_hold
    state = SimpleNamespace(standstill=False, vEgo=.2, wheelSpeeds=SimpleNamespace(rl=.2, rr=.2))
    for hold, one in ((True, False), (False, True), (True, True)):
      cp = volt_sdgm_pedal_params()
      apply_gm_auto_hold(cp, hold)
      apply_volt_one_pedal(cp, one, hold)
      config = config_for(cp)
      self.assertEqual(config.minimum_brake, 100)
      self.assertEqual(config.continued_stop_speed, .25 if hold else .02)
      self.assertEqual(stopped_for_hold(state, config, True), hold)
      self.assertFalse(stopped_for_hold(state, config, False))


class TestVoltCcPedalProfiles(unittest.TestCase):
  def test_actual_factory_binds_direct_pedal_owner_and_stock_reduction(self):
    from opendbc.car.gm.values import volt_cc_pedal_profile
    from opendbc.car.gm.startup_preferences import prepare_disable_longitudinal
    for be in (True, False):
      for radar in (False, True):
        for removed in (False, True):
          index = 4 * int(radar) + 2 * int(removed) + int(not be)
          cp = volt_cc_pedal_params(be=be, radar=radar, removed=removed)
          self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE600 + index)
          self.assertIsNotNone(volt_cc_pedal_profile(cp))
          self.assertEqual(cp.radarUnavailable, not radar)
          prepare_disable_longitudinal(cp, True)
          self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE610 + index)
          self.assertFalse(cp.pcmCruise)
          self.assertFalse(cp.openpilotLongitudinalControl)
          self.assertIsNotNone(volt_cc_pedal_profile(cp))

  def test_actual_parser_keeps_cc_engagement_and_pedal_telemetry_distinct(self):
    from openpilot.selfdrive.car.car_events import CarEvents, EventName
    from itertools import product
    from opendbc.can import CANPacker
    from opendbc.car import Bus
    from opendbc.car.gm import gmcan
    from opendbc.car.gm.tests.test_cc_gateway_stock import pt_frames
    from openpilot.common.params import Params
    from openpilot.common.prefix import OpenpilotPrefix
    from openpilot.starpilot.controller_extensions import configure_controller
    for be, removed, radar, release in product((False, True), repeat=4):
      with self.subTest(be=be, removed=removed, radar=radar, release=release), OpenpilotPrefix():
        params = Params()
        params.put_bool('OpenpilotEnabledToggle', True, block=True)
        cp = volt_cc_pedal_params(be=be, removed=removed, radar=radar, release=release)
        ci = CarInterface(cp)
        configure_controller(ci, params)
        packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
        command = structs.CarControl(enabled=True, longActive=not release)
        command.actuators.accel = .5
        loopback = []
        for tick in range(104):
          now = 1_000_000_000 + tick * 10_000_000
          frames = [frame for frame in pt_frames(packer, counter=tick % 4, acc_cruise=6) if frame[0] not in (0xBE, 0xF1)]
          frames.append(packer.make_can_msg('ECMAcceleratorPos' if be else 'EBCMBrakePedalPosition', 0, {}))
          frames += [packer.make_can_msg('ECMCruiseControl', 0, {'CruiseActive': 1, 'CruiseSetSpeed': 80}),
                     packer.make_can_msg('EBCMRegenPaddle', 0, {})]
          if not removed:
            frames += [packer.make_can_msg('ASCMLKASteeringCmd', 2, {'RollingCounter': tick % 4}),
                       packer.make_can_msg('AEBCmd', 2, {})]
          if not release and tick % 2 == 0:
            sensor = bytearray.fromhex('0134025c0000')
            sensor[4] = tick // 2 % 16
            sensor[5] = gmcan.pedal_crc(sensor)
            frames.append((0x201, bytes(sensor), 0))
          state = ci.update([(now, frames + loopback)])
          actuators, tx = ci.apply(command.as_reader(), now)
          loopback = [(addr, data, 128) for addr, data, _ in tx if addr == 0x180]
          keepalives = [addr for addr, _, _ in tx if addr in (0x409, 0x40A)]
          if release:
            self.assertEqual(keepalives, [])
          if tick == 100:
            self.assertTrue(state.canValid)
            self.assertEqual(keepalives, [0x409, 0x40A] if removed and not release else [])
          if tick == 60:
            self.assertTrue(state.canValid)
            self.assertTrue(state.cruiseState.enabled)
            self.assertAlmostEqual(state.cruiseState.speed, 80 / 3.6, places=4)
            self.assertFalse(state.cruiseState.nonAdaptive)
            events = CarEvents(cp).update(state.as_reader(), structs.CarState().as_reader(), command.as_reader())
            self.assertNotIn(EventName.wrongCruiseMode, events.names)
            self.assertFalse(state.accFaulted)
            if release:
              self.assertFalse(any(a == 0x200 for a, _, _ in tx))
            else:
              pedal = next(frame for frame in tx if frame[0] == 0x200)
              self.assertGreater(actuators.gas, 0.)
              self.assertEqual(actuators.brake, 0.)
              self.assertEqual(pedal, gmcan.create_volt_cc_pedal_command(actuators.gas, pedal[1][4] & 0xF))
            if removed:
              self.assertNotIn(0x180, ci.can_parsers[Bus.pt].vl)
              self.assertNotIn(0x180, ci.can_parsers[Bus.cam].vl)
