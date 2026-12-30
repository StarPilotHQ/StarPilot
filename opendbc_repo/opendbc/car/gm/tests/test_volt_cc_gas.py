"""Actual Volt CC gas override is a SET-only physical speed-capture request."""
import unittest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.gm.interface import CarInterface
from opendbc.car.gm.tests.test_bolt_cc import feed, setup, native
from opendbc.car.gm.values import CAR, DBC
from opendbc.safety.tests.libsafety import libsafety_py


def fixture():
  fingerprint = gen_empty_fingerprint()
  fingerprint[0].update({0xBE: 6, 0x3D1: 8, 0xC9: 8, 0x1E1: 7, 0x1F5: 8, 0x34A: 5, 0x1C4: 8, 0xBD: 7})
  cp = CarInterface.get_params(CAR.CHEVROLET_VOLT_CC, fingerprint, [], False, False, False)
  return cp, CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])


class TestVoltCcGas(unittest.TestCase):
  def prepare(self, gas=True, stock=15., active=True, brake=False, regen=False, gear=4, manual=False):
    cp, ci, packer = fixture()
    setup(cp)
    for tick in range(40):
      now = 1_000_000_000 + tick * 10_000_000
      out, sources = feed(ci, packer, now, counter=tick % 4, gas=gas, stock=stock, active=active, brake=brake, regen=regen)
      selected_gear = packer.make_can_msg('ECMPRDNL2', 0, {'PRNDL2': gear, 'ManualMode': manual})
      sources = [source for source in sources if source[0] != selected_gear[0]] + [selected_gear]
      out = ci.update([(now + 1, sources)])
      if brake:
        selected = packer.make_can_msg('ECMAcceleratorPos', 0, {'BrakePedalPos': 12})
        sources = [source for source in sources if source[0] != selected[0]] + [selected]
        out = ci.update([(now + 1, sources)])
      for source in sources:
        native('rx', source, now // 1000)
    self.assertTrue(out.canValid)
    self.assertFalse(out.cruiseState.nonAdaptive)
    from openpilot.selfdrive.car.car_events import CarEvents
    from openpilot.cereal import log
    events = CarEvents(cp).update(out, structs.CarState(), structs.CarControl())
    self.assertNotIn(log.OnroadEvent.EventName.wrongCruiseMode, events.names)
    return cp, ci, packer, now

  @staticmethod
  def command(enabled=True, long_active=False, hud=25.):
    cc = structs.CarControl(enabled=enabled, latActive=True, longActive=long_active)
    cc.hudControl.setSpeed = hud
    cc.actuators.torque = .01
    return cc

  def test_actual_parser_controller_to_native_set_and_credit(self):
    safety = libsafety_py.libsafety
    release = safety.set_safety_hooks(structs.CarParams.SafetyModel.allOutput, 0) != 0
    _, ci, _, now = self.prepare()
    ci.CC.frame = 156
    _, messages = ci.apply(self.command().as_reader(), now + 1)
    buttons = [message for message in messages if message[0] == 0x1E1]
    self.assertEqual(len(buttons), 1)
    self.assertEqual((buttons[0][1][5] >> 4) & 7, 3)
    self.assertEqual(safety.get_controls_allowed(), not release)
    self.assertEqual(native('tx', buttons[0], now // 1000), not release)
    ci.CC.frame = 208
    _, repeated = ci.apply(self.command().as_reader(), now + 2)
    self.assertFalse(any(message[0] == 0x1E1 for message in repeated))
    self.assertEqual(safety.get_controls_allowed(), not release)

  def test_real_ci_mixed_direction_and_single_frame_gas_set(self):
    safety = libsafety_py.libsafety
    release = safety.set_safety_hooks(structs.CarParams.SafetyModel.allOutput, 0) != 0
    cp, ci, packer, prepared_ns = self.prepare(gas=False)
    self.assertEqual(cp.safetyConfigs[0].safetyParam, 20)
    self.assertTrue(ci.CC.volt_cc_profile)
    self.assertFalse(ci.CC.ordinary_cc_profile)
    direction_frames = []
    for tick in range(105):
      now = prepared_ns + (tick + 1) * 10_000_000
      gas = tick == 52
      out, sources = feed(ci, packer, now, counter=tick % 4, gas=gas, stock=15., active=True)
      for source in sources:
        self.assertTrue(native('rx', source, now // 1000))
      safety.safety_tick()
      self.assertEqual(ci.CC.frame, tick)
      cc = self.command(long_active=not gas)
      cc.actuators.accel = 1.
      _, messages = ci.apply(cc.as_reader(), now + 1000)
      buttons = [message for message in messages if message[0] == 0x1E1]
      for message in messages:
        self.assertEqual(native('tx', message, (now + 1000) // 1000), not release, (tick, message))
      if buttons:
        self.assertEqual(len(buttons), 1)
        button = (buttons[0][1][5] >> 4) & 7
        self.assertIn(button, (2, 3))
        direction_frames.append(tick)
      if tick == 48:
        self.assertEqual(len(buttons), 1)
        self.assertEqual((buttons[0][1][5] >> 4) & 7, 2)
      if tick == 52:
        self.assertTrue(out.canValid and not out.canTimeout)
        self.assertTrue(out.cruiseState.available and out.cruiseState.enabled and out.gasPressed)
        self.assertLess(out.cruiseState.speed, out.vEgo)
        self.assertLess(out.vEgo, cc.hudControl.setSpeed)
        self.assertTrue(ci.CS.volt_cc_physical.current(now + 1000))
        self.assertFalse(buttons, 'gas SET52 cannot follow actual RES48 after40ms')
        self.assertIn(48, direction_frames)
        self.assertEqual(safety.get_controls_allowed(), not release)
        from opendbc.car.gm.gmcan import create_buttons
        counterfactual = create_buttons(ci.CC.packer_pt, 0, (ci.CS.buttons_counter + 1) % 4, 3)
        self.assertFalse(native('tx', counterfactual, (now + 1000) // 1000), 'same fresh physical credit/tuple is denied by native shared direction clock')
    self.assertGreaterEqual(len(direction_frames), 3)
    self.assertTrue(all(b - a > 20 for a, b in zip(direction_frames, direction_frames[1:], strict=False)))

  def test_original_reached_caller_conditions_and_current_health(self):
    for change in ('frame', 'enabled', 'long_active', 'hud_equal', 'stock_above', 'inactive', 'brake', 'regen', 'invalid', 'timeout', 'credit', 'disabled'):
      with self.subTest(change=change):
        _, ci, _, now = self.prepare(stock=21. if change == 'stock_above' else 15., active=change != 'inactive',
                                    brake=change == 'brake', regen=change == 'regen')
        cc = self.command(enabled=change != 'enabled', long_active=change == 'long_active')
        if change == 'hud_equal':
          cc.hudControl.setSpeed = ci.CS.out.vEgo
        if change == 'invalid':
          ci.CS.out.canValid = False
        if change == 'timeout':
          ci.CS.out.canTimeout = True
        if change == 'credit':
          ci.CC.volt_cc_consumed_source_ns = ci.CS.volt_cc_physical.button_credit_ns
        if change == 'disabled':
          ci.CC.CP.openpilotLongitudinalControl = False
        ci.CC.frame = 157 if change == 'frame' else 156
        _, messages = ci.apply(cc.as_reader(), now + 1)
        self.assertFalse(any(message[0] == 0x1E1 for message in messages), change)

  def test_packed_drive_low_and_disallowed_gears(self):
    safety = libsafety_py.libsafety
    release = safety.set_safety_hooks(structs.CarParams.SafetyModel.allOutput, 0) != 0
    for gear in (4, 6):
      _, ci, packer, now = self.prepare(gear=gear)
      self.assertIn(ci.CS.out.gearShifter, (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.low))
      ci.CC.frame = 156
      _, messages = ci.apply(self.command().as_reader(), now + 2)
      buttons = [message for message in messages if message[0] == 0x1E1]
      self.assertEqual(len(buttons), 1)
      self.assertEqual(native('tx', buttons[0], now // 1000), not release)
      self.assertNotEqual(ci.CC.apply_torque_last, 0)
      stamp = now + 10_000_000
      changed = packer.make_can_msg('ECMPRDNL2', 0, {'PRNDL2': 6 if gear == 4 else 4})
      ci.update([(stamp, [changed])])
      native('rx', changed, stamp // 1000)
      ci.CC.frame = 208
      _, reused = ci.apply(self.command().as_reader(), stamp + 1)
      self.assertFalse(any(message[0] == 0x1E1 for message in reused))
      self.assertEqual(safety.get_controls_allowed(), not release)
    for gear, manual in ((0, False), (1, False), (2, False), (4, True), (6, True)):
      _, ci, _, now = self.prepare(gear=gear, manual=manual)
      ci.CC.frame = 156
      _, messages = ci.apply(self.command().as_reader(), now + 2)
      self.assertFalse(any(message[0] == 0x1E1 for message in messages))
      self.assertEqual(ci.CC.apply_torque_last, 0)


def test_volt_cc_below_minimum_disables_long_and_sends_cancel():
  from openpilot.selfdrive.car.car_events import CarEvents, EventName
  from opendbc.car.gm.values import CruiseButtons
  test = TestVoltCcGas()
  cp, ci, _, now = test.prepare(gas=False)
  cc = test.command(long_active=True)
  ci.CC.frame = 140
  ci.apply(cc.as_reader(), now + 1)
  cs = ci.CS.out
  cs.vEgo = cp.minEnableSpeed
  events = CarEvents(cp)
  assert EventName.pcmDisable not in events.update(cs, cs, cc).names
  cs.vEgo -= .01
  assert EventName.pcmDisable in events.update(cs, cs, cc).names
  ci.CS.out = cs.as_reader()
  cc.enabled = cc.longActive = False
  _, sent = ci.apply(cc.as_reader(), now + 2)
  buttons = [m for m in sent if m[0] == 0x1E1]
  assert len(buttons) == 1 and buttons[0][1][5] >> 4 == CruiseButtons.CANCEL
  assert native('tx', buttons[0], now // 1000)


def test_volt_cc_paddle_neutral_waits_for_eps_and_reports_refusal():
  for recovered in (False, True):
    _, ci, packer = fixture()
    authority = ci.CS.steering_authority
    cc = structs.CarControl()
    frames = []
    for tick in range(110):
      now = 1_000_000_000 + tick * 10_000_000
      status = int(tick < 65 or recovered and tick >= 75)
      cs, _ = feed(ci, packer, now, counter=tick % 4, regen=40 <= tick < 47, eps_status=status)
      cc.latActive = not 40 <= tick < 50
      _, sent = ci.apply(cc.as_reader(), now)
      frames.extend((tick, bool(data[0] & 8)) for addr, data, bus in sent if addr == 0x180 and bus == 0)
      if 50 <= tick < 65:
        assert authority.cancel_pause_ns
    assert any(active for t, active in frames if t < 40)
    assert not any(active for t, active in frames if 40 <= t < 65)
    assert any(active for t, active in frames if 65 <= t < 75)
    assert cs.steerFaultTemporary == authority.latched == (not recovered)
    assert frames[-1][1] == recovered
