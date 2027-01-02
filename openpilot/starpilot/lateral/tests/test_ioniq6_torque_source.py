"""Actual Ioniq 6 CP through the optional saved torque source and controller."""

import os
import json
import struct
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from opendbc.car.car_helpers import interfaces
from opendbc.car import gen_empty_fingerprint
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.ioniq6_handoff import build_ioniq6_hda2_long_candidate
from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.toyota.values import CAR as TOYOTA
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.selfdrive.controls.controlsd import Controls
from openpilot.selfdrive.locationd.torqued import TorqueEstimator
from openpilot.starpilot.lateral.torque_runtime import TorqueHost, development_enabled, read_settings, runtime_enabled, supported_cp
from openpilot.starpilot.lateral.torque_settings import FieldChoice, PlatformProfile, bounds, serialize_document
from openpilot.starpilot.lateral.torque_tuning import TorqueSource
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import row_change


def cp_for(car):
  return interfaces[car].get_non_essential_params(car)


def ioniq_long_candidate(*, alternate=False):
  fingerprint = gen_empty_fingerprint()
  fingerprint[2].update({0x110: 32, 0x362: 32} if alternate else {0x50: 16, 0x2A4: 24})
  fingerprint[1].update({0x1CF: 8, 0x35: 32, 0x175: 24, 0xA0: 24, 0xEA: 24,
                         0x1BA: 24, 0x1E5: 16, 0x36A: 16})
  fingerprint[0][0x3A5] = 24
  fingerprint[0][0x100] = 24
  stock = CarInterface.get_params(HYUNDAI.HYUNDAI_IONIQ_6, fingerprint, [], False, False, False)
  return stock, build_ioniq6_hda2_long_candidate(stock, fingerprint)


class LearnedFrame:
  def __init__(self, now_ns, *, factor, offset, friction):
    self.logMonoTime = {'lateralTorqueParameters': now_ns}
    self.recv_time = {'lateralTorqueParameters': now_ns / 1e9}
    self.state = SimpleNamespace(useParams=True, valid=True, version=1, latAccelFactorFiltered=factor,
                                 latAccelOffsetFiltered=offset, frictionCoefficientFiltered=friction)

  def all_checks(self, _names):
    return True

  def __getitem__(self, _name):
    return self.state


class Ioniq6TorqueSourceTests(unittest.TestCase):
  def test_normal_startup_requires_exact_ioniq_and_valid_saved_opt_in(self):
    with OpenpilotPrefix(), mock.patch.dict(os.environ, {'TORQUE_REPLAY_RUNTIME': '0'}):
      params = Params()
      for alternate in (False, True):
        with self.subTest(alternate=alternate):
          stock, tagged = ioniq_long_candidate(alternate=alternate)
          self.assertFalse(runtime_enabled(stock, params))
          self.assertFalse(runtime_enabled(tagged, params))
          params.put_bool('AdvancedLateralTune', True, block=True)
          # Global legacy scalars apply across supported torque vehicles. Use
          # the per-vehicle document to test this Ioniq-only saved selection.
          tune = tagged.lateralTuning.torque
          basis = (float(tune.latAccelFactor), float(tune.latAccelOffset), float(tune.friction))
          profile = PlatformProfile(basis, FieldChoice('source'), FieldChoice('custom', basis[2] * 1.1))
          params.put('TorqueOverrideDocument', json.loads(serialize_document({str(tagged.carFingerprint): profile})), block=True)
          self.assertTrue(runtime_enabled(tagged, params))
          self.assertTrue(runtime_enabled(stock, params))
          self.assertFalse(runtime_enabled(cp_for(TOYOTA.TOYOTA_COROLLA_TSS2), params))
          stock.brand = 'toyota'
          self.assertFalse(runtime_enabled(stock, params))
          params.put_bool('AdvancedLateralTune', False, block=True)
          params.remove('TorqueOverrideDocument')
      _, tagged = ioniq_long_candidate()
      params.put_bool('AdvancedLateralTune', True, block=True)
      Path(params.get_param_path('SteerFriction')).write_bytes(b'nan')
      self.assertFalse(runtime_enabled(tagged, params))

  def test_saved_startup_connects_stock_and_tagged_controls_and_skips_old_learner_cache(self):
    with OpenpilotPrefix(), mock.patch.dict(os.environ, {'TORQUE_REPLAY_RUNTIME': '0', 'REPLAY': '1',
                                                         'AOL_REPLAY_RUNTIME': '0', 'LANE_CENTERING_REPLAY_RUNTIME': '0'}), \
         mock.patch('openpilot.selfdrive.controls.controlsd.messaging.PubMaster'), \
         mock.patch('openpilot.selfdrive.locationd.torqued.get_cache', return_value=None) as get_cache:
      params = Params()
      stock, tagged = ioniq_long_candidate()
      params.put_bool('AdvancedLateralTune', True, block=True)
      basis = (float(stock.lateralTuning.torque.latAccelFactor), float(stock.lateralTuning.torque.latAccelOffset),
               float(stock.lateralTuning.torque.friction))
      profile = PlatformProfile(basis, FieldChoice('custom', 3.3), FieldChoice('custom', 0.12))
      params.put('TorqueOverrideDocument', json.loads(serialize_document({str(stock.carFingerprint): profile})), block=True)
      for cp in (stock, tagged):
        with self.subTest(long=cp.openpilotLongitudinalControl):
          params.put('CarParams', cp.as_reader().as_builder().to_bytes(), block=True)
          selected = Controls()
          assert selected.torque_host is not None
          learner = LearnedFrame(1_000_000_000, factor=3.15, offset=0.03, friction=0.10)
          tune = selected.torque_host.sample(learner, now_ns=1_000_000_000, lat_active=True)
          self.assertEqual(selected.torque_host.selected.source, TorqueSource.USER)
          self.assertEqual(selected.torque_host.selected.upstream_update(), (3.3, 0.0, 0.12))
          self.assertTrue(selected.torque_host.apply(selected.LaC, tune))
          expected_factor = struct.unpack('f', struct.pack('f', tune.lat_accel_factor * 1.22))[0]
          self.assertEqual(selected.LaC.torque_params.latAccelFactor, expected_factor)
          TorqueEstimator(cp.as_reader())
          self.assertEqual(get_cache.call_count, 0)
      params.put_bool('AdvancedLateralTune', False, block=True)
      params.remove('TorqueOverrideDocument')
      params.put('CarParams', stock.as_reader().as_builder().to_bytes(), block=True)
      baseline = Controls()
      self.assertIsNone(baseline.torque_host)
      TorqueEstimator(stock.as_reader())
      self.assertEqual(get_cache.call_count, 2)

  def test_exact_cp_and_development_gate(self):
    cp = cp_for(HYUNDAI.HYUNDAI_IONIQ_6)
    self.assertEqual(cp.lateralTuning.torque.latAccelFactor, 3.0)
    self.assertAlmostEqual(cp.lateralTuning.torque.friction, 0.09)
    self.assertTrue(supported_cp(cp))
    with mock.patch.dict(os.environ, {'TORQUE_REPLAY_RUNTIME': '0'}):
      self.assertFalse(development_enabled(cp))
    with mock.patch.dict(os.environ, {'TORQUE_REPLAY_RUNTIME': '1'}):
      self.assertTrue(development_enabled(cp))
      self.assertTrue(development_enabled(cp_for(HYUNDAI.HYUNDAI_IONIQ_5)))
      angle = cp_for(HYUNDAI.HYUNDAI_IONIQ_5).as_reader().as_builder()
      angle.steerControlType = 'angle'
      self.assertFalse(development_enabled(angle))
      self.assertTrue(development_enabled(cp_for(TOYOTA.TOYOTA_COROLLA_TSS2)))
      cp.brand = 'toyota'
      self.assertFalse(development_enabled(cp))

  def test_vehicle_learned_custom_force_off_and_once_only_controller_shaping(self):
    with OpenpilotPrefix():
      cp = cp_for(HYUNDAI.HYUNDAI_IONIQ_6)
      params = Params()
      host = TorqueHost(params, cp)
      basis = (host.vehicle.lat_accel_factor, host.vehicle.lat_accel_offset, host.vehicle.friction)
      self.assertEqual(basis[0], 3.0)
      self.assertAlmostEqual(basis[2], 0.09)
      self.assertEqual(bounds(basis, 'friction')[1], 2 * basis[2])
      now = 1_000_000_000
      learner = LearnedFrame(now, factor=3.15, offset=0.03, friction=0.10)
      learner.logMonoTime['lateralTorqueParameters'] = 1
      self.assertEqual(host.sample(learner, now_ns=now, lat_active=True), host.vehicle)
      learner.logMonoTime['lateralTorqueParameters'] = now
      host.settings = read_settings(params, host.vehicle)
      self.assertEqual(host._select(learner, now).source, TorqueSource.LEARNED)
      self.assertEqual(host._select(learner, now).lat_accel_factor, 3.15)
      params.put_bool('AdvancedLateralTune', True, block=True)
      profile = PlatformProfile(basis, FieldChoice('custom', 3.3), FieldChoice('custom', 0.12))
      params.put('TorqueOverrideDocument', json.loads(serialize_document({str(cp.carFingerprint): profile})), block=True)
      host.settings = read_settings(params, host.vehicle)
      selected = host._select(learner, now)
      self.assertEqual(selected.source, TorqueSource.USER)
      self.assertEqual(selected.upstream_update(), (3.3, 0.0, 0.12))
      controller = LatControlTorque(cp.as_reader(), interfaces[HYUNDAI.HYUNDAI_IONIQ_6](cp), DT_CTRL)
      for _ in range(3):
        controller.update_torque_parameters(*selected.upstream_update())
        self.assertAlmostEqual(controller.torque_params.latAccelFactor, 3.3 * 1.22)
        self.assertAlmostEqual(controller.torque_params.friction, 0.12)
      params.put_bool('ForceAutoTuneOff', True, block=True)
      host.settings = read_settings(params, host.vehicle)
      self.assertEqual(host._select(learner, now).source, TorqueSource.USER)
      source_profile = PlatformProfile(basis, FieldChoice(), FieldChoice())
      params.put('TorqueOverrideDocument', json.loads(serialize_document({str(cp.carFingerprint): source_profile})), block=True)
      host.settings = read_settings(params, host.vehicle)
      self.assertEqual(host._select(learner, now), host.vehicle)
      params.put_bool('ForceAutoTuneOff', False, block=True)
      host.settings = read_settings(params, host.vehicle)
      self.assertEqual(host._select(learner, now).source, TorqueSource.LEARNED)
      learner.logMonoTime['lateralTorqueParameters'] = 1
      self.assertEqual(host._select(learner, now), host.vehicle)

  def test_strict_legacy_friction_rejects_without_rewriting(self):
    with OpenpilotPrefix():
      cp = cp_for(HYUNDAI.HYUNDAI_IONIQ_6)
      params = Params()
      host = TorqueHost(params, cp)
      params.put_bool('AdvancedLateralTune', True, block=True)
      params.put('SteerFriction', 0.3, block=True)
      self.assertFalse(read_settings(params, host.vehicle).valid)
      self.assertEqual(params.get('SteerFriction'), 0.3)

  def test_native_owner_qualified_action_and_stale_vehicle_rejection(self):
    with OpenpilotPrefix():
      params = Params()
      cp = cp_for(HYUNDAI.HYUNDAI_IONIQ_6)
      owner = FeatureSettingsOwner(params, lambda _: True, vehicle_fingerprint=lambda: str(cp.carFingerprint),
                                   vehicle_params=lambda: cp)
      page = owner.snapshot('torque/developer', parked=True, system_long=False, lateral_context=True, metric=False)
      friction = next(row for row in page.rows if row.key == 'torque:friction:value')
      self.assertTrue(friction.available)
      request = row_change(friction)
      if request is None:
        self.fail('Ioniq 6 friction row did not produce an action')
      cp.carFingerprint = HYUNDAI.HYUNDAI_IONIQ_5
      self.assertFalse(owner.apply(request))
      self.assertIsNone(params.get('TorqueOverrideDocument'))
      cp.carFingerprint = HYUNDAI.HYUNDAI_IONIQ_6
      self.assertTrue(owner.apply(request))
      self.assertTrue(read_settings(params, TorqueHost(params, cp).vehicle).valid)
      self.assertIsNotNone(params.get('TorqueOverrideDocument'))

  def test_highway_centering_only_for_hda2_torque_with_alpha_long(self):
    from openpilot.selfdrive.controls.controlsd import _ioniq6_highway_damping
    from openpilot.starpilot.lateral.controller_selection import ControllerMode
    for alternate in (False, True):
      stock, tagged = ioniq_long_candidate(alternate=alternate)
      self.assertFalse(_ioniq6_highway_damping(stock, ControllerMode.STARPILOT))
      self.assertTrue(_ioniq6_highway_damping(tagged, ControllerMode.STARPILOT))
      self.assertFalse(_ioniq6_highway_damping(tagged, ControllerMode.STANDARD))
      tagged.steerControlType = 'angle'
      self.assertFalse(_ioniq6_highway_damping(tagged, ControllerMode.STARPILOT))

  def test_pulse_damping_scope_and_release(self):
    stock, tagged = ioniq_long_candidate()

    def controller(cp):
      return LatControlTorque(cp.as_reader(), CarInterface(cp), DT_CTRL)

    self.assertFalse(controller(stock).starpilot_extension.policy.damp_pulses)
    lac = controller(tagged)
    policy = lac.starpilot_extension.policy
    self.assertTrue(policy.damp_pulses)
    for speed in (8., 17., 25., 33.):
      for sign in (-1, 1):
        policy.correction_torque = 0.
        small = sign * policy.damp_correction(sign * .06, speed, sign * .15)
        policy.correction_torque = 0.
        bend = sign * policy.damp_correction(sign * .06, speed, sign * .45)
        if speed == 17.:
          self.assertGreater(small, 0.)
          self.assertLess(small, bend)
        else:
          self.assertEqual(small, bend)
    for speed in (3., 12., 17., 33.):
      for sign in (-1, 1):
        self.assertEqual(policy.damp_correction(0., speed), 0.)
        first = policy.damp_correction(sign * .06, speed)
        self.assertGreater(sign * first, 0.)
        self.assertLess(sign * first, .06)
        for _ in range(300):
          held = policy.damp_correction(sign * .06, speed)
        self.assertAlmostEqual(held, sign * .06)
        self.assertEqual(policy.damp_correction(sign * .02, speed), sign * .02)
        self.assertLess(sign * policy.damp_correction(-sign * .02, speed), 0.)
        self.assertEqual(policy.damp_correction(sign * .95, speed), sign * .95)
    fw = tagged.init('carFw', 2)
    fw[0].fwVersion = b'230915'
    fw[1].fwVersion = b'240206'
    self.assertFalse(controller(tagged).starpilot_extension.policy.damp_pulses)

  def test_freeway_pulses_preserve_release_and_larger_turns(self):
    _, cp = ioniq_long_candidate()
    policy = LatControlTorque(cp.as_reader(), CarInterface(cp), DT_CTRL).starpilot_extension.policy
    for sign in (-1, 1):
      for speed in (25., 33.):
        policy.correction_torque = None
        self.assertEqual(policy.damp_correction(0., speed), 0.)
        first = sign * policy.damp_correction(sign * .08, speed)
        if speed == 25.:
          self.assertAlmostEqual(first, .08 - (.6 + .3 * 15 / 17) * .04)
        else:
          self.assertGreater(first, 0.)
          self.assertLess(first, .025)
        self.assertEqual(policy.damp_correction(0., speed), 0.)
        expected = .25 - (.6 + .3 * 15 / 17) * .04 / 3 if speed == 25. else .25
        self.assertAlmostEqual(policy.damp_correction(-sign * .25, speed), -sign * expected)

  def test_freeway_repeated_small_corrections(self):
    _, cp = ioniq_long_candidate()
    policy = LatControlTorque(cp.as_reader(), CarInterface(cp), DT_CTRL).starpilot_extension.policy
    for sign in (1, -1, 1):
      self.assertEqual(policy.damp_correction(0., 33.), 0.)
      pulse = [sign * policy.damp_correction(sign * .05, 33.) for _ in range(10)]
      self.assertEqual(sorted(pulse), pulse)
      self.assertGreater(pulse[-1], .015)
      self.assertLess(pulse[-1], .020)
      self.assertEqual(policy.damp_correction(sign * .01, 33.), sign * .01)
      self.assertEqual(policy.damp_correction(-sign * .24, 33.), -sign * .24)

  def test_repeated_highway_corrections(self):
    _, cp = ioniq_long_candidate()
    policy = LatControlTorque(cp.as_reader(), CarInterface(cp), DT_CTRL).starpilot_extension.policy
    cs = SimpleNamespace(vEgo=31., steeringPressed=False, steerFaultTemporary=False, steerFaultPermanent=False,
                         leftBlinker=False, rightBlinker=False)

    for sign in (-1., 1.):
      weight = policy.highway_reversal_weight
      policy.reset_highway_reversals()
      for _ in range(80):
        self.assertEqual(weight(cs, sign * .6, .9, .1), 0.)
      for _ in range(30):
        w = weight(cs, -sign * .6, .9, .1)
      self.assertEqual(w, 1.)
      with mock.patch.object(cs, "vEgo", 26.):
        self.assertEqual(weight(cs, -sign * .6, .9, .1), 1.)
      with mock.patch.object(cs, "vEgo", 24.5):
        self.assertAlmostEqual(weight(cs, -sign * .6, .9, .1), .5)
      self.assertEqual(weight(cs, 2., .9, .1), 0.)
      self.assertEqual(weight(cs, .4, 2., .1), 0.)
      self.assertEqual(weight(cs, .4, .9, .75), 0.)
      for _ in range(180):
        w = weight(cs, 0., .9, .1)
      self.assertEqual(w, 0.)
      for key in ('steeringPressed', 'steerFaultTemporary', 'steerFaultPermanent', 'leftBlinker', 'rightBlinker'):
        policy.reset_highway_reversals()
        weight(cs, .5, .9, .1)
        self.assertGreater(weight(cs, -.5, .9, .1), 0.)
        with mock.patch.object(cs, key, True):
          self.assertEqual(weight(cs, -.5, .9, .1), 0.)
        self.assertEqual(weight(cs, .5, .9, .1), 0.)

  def test_driver_override_and_inactivity_reset_pulse_filter(self):
    from opendbc.car.structs import CarState
    from opendbc.car.vehicle_model import VehicleModel
    _, cp = ioniq_long_candidate()
    lac = LatControlTorque(cp.as_reader(), CarInterface(cp), DT_CTRL)
    policy = lac.starpilot_extension.policy
    vm = VehicleModel(cp)
    cs = CarState.new_message(vEgo=33.)
    params = SimpleNamespace(angleOffsetDeg=0., roll=0.)
    for active, pressed, reset in ((True, False, False), (True, True, True), (True, False, True),
                                    (True, False, False), (False, False, True)):
      cs.steeringPressed = pressed
      torque, _, state = lac.update(active, cs, vm, params, False, .0001, False, .3)
      self.assertEqual(policy.correction_torque is None, reset)
      self.assertAlmostEqual(torque, state.output)
      if not active:
        self.assertEqual(torque, 0.)


if __name__ == '__main__':
  unittest.main()
