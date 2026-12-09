"""Chrysler WK2 alpha-long DAS_3 TX envelopes and button engage (safetyParam LONG_CONTROL=32)."""

import unittest

from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.chrysler.chryslercan import create_das_3_long_command, chrysler_checksum
from opendbc.car.chrysler.values import WK2_2019_TORQUE_MIN, ChryslerSafetyFlags
from opendbc.safety.tests.libsafety import libsafety_py


class TestChryslerLongSafety(unittest.TestCase):
  SAFETY_PARAM = int(ChryslerSafetyFlags.LONG_CONTROL)

  def setUp(self):
    self.safety = libsafety_py.libsafety
    self.safety.init_tests()
    self.safety.set_alternative_experience(0)
    self.assertEqual(self.safety.set_safety_hooks(structs.CarParams.SafetyModel.chrysler, self.SAFETY_PARAM), 0)
    self.packer = CANPacker('chrysler_pacifica_2017_hybrid_generated')
    self.stock = {
      'ACC_AVAILABLE': 1,
      'ACC_ACTIVE': 0,
      'ACC_STANDSTILL': 0,
      'ACC_GO': 0,
      'ACC_DECEL': 0.0,
      'ACC_DECEL_REQ': 0,
      'ENGINE_TORQUE_REQUEST': -52.0,
      'ENGINE_TORQUE_REQUEST_MAX': 0,
      'ACC_BRK_PREP': 0,
      'COLLISION_BRK_PREP': 0,
      'ACC_FAULTED': 0,
      'COUNTER': 0,
    }

  def packet(self, frame):
    return libsafety_py.make_CANPacket(frame[0], frame[2], frame[1])

  def feed_stock(self, tick, *, gas=0.0, brake=0, speed=1.0):
    self.safety.set_timer(tick * 10_000)
    self.stock['COUNTER'] = tick % 16
    for name, values in [
      ('EPS_2', {}),
      ('ESP_1', {'Brake_Pedal_State': brake}),
      ('SPEED_1', {'SPEED_LEFT': speed, 'SPEED_RIGHT': speed}),
      ('ECM_5', {'Accelerator_Position': gas}),
      ('DAS_3', self.stock),
    ]:
      self.assertTrue(self.safety.safety_rx_hook(self.packet(self.packer.make_can_msg(name, 0, values))))
    self.safety.safety_tick()

  def warm(self, ticks=20):
    for tick in range(ticks):
      self.feed_stock(tick)
    return ticks

  def engage(self, start_tick=0):
    end = start_tick
    for tick in range(start_tick, start_tick + 20):
      self.feed_stock(tick)
      end = tick + 1
    button = self.packer.make_can_msg('CRUISE_BUTTONS', 0, {'ACC_Accel': 1})
    self.safety.safety_rx_hook(self.packet(button))
    self.assertTrue(self.safety.get_controls_allowed())
    return end

  def long_cmd(self, accel, offset=2, *, torque=100.0, stopping=False, starting=False):
    """Braking frame for accel < 0, torque frame otherwise (as the WK2 controller sends)."""
    return create_das_3_long_command(
      self.packer, offset, self.stock, braking=accel < 0.0, accel=accel, torque=torque,
      stopping=stopping, starting=starting,
    )

  def resign(self, frame, edit):
    addr, data, bus = frame
    data = bytearray(data)
    edit(data)
    data[-1] = chrysler_checksum(addr, None, data)
    return addr, bytes(data), bus

  def send_fcw(self, active):
    msg = self.packer.make_can_msg('DAS_ALERTS', 0, {'FCW_ALERT': int(active)})
    self.safety.safety_rx_hook(self.packet(msg))

  def test_button_engage_and_cancel(self):
    self.warm()
    self.assertFalse(self.safety.get_controls_allowed())
    for signal in ('ACC_Accel', 'ACC_Decel', 'ACC_Resume'):
      self.safety.set_controls_allowed(False)
      self.safety.safety_rx_hook(self.packet(self.packer.make_can_msg('CRUISE_BUTTONS', 0, {signal: 1})))
      self.assertTrue(self.safety.get_controls_allowed(), signal)
    self.safety.safety_rx_hook(self.packet(self.packer.make_can_msg('CRUISE_BUTTONS', 0, {'ACC_Cancel': 1})))
    self.assertFalse(self.safety.get_controls_allowed())

  def test_button_engage_needs_acc_main_on(self):
    self.stock['ACC_AVAILABLE'] = 0
    self.warm()
    for signal in ('ACC_Accel', 'ACC_Decel', 'ACC_Resume'):
      self.safety.safety_rx_hook(self.packet(self.packer.make_can_msg('CRUISE_BUTTONS', 0, {signal: 1})))
      self.assertFalse(self.safety.get_controls_allowed(), signal)

  def test_acc_main_off_exits_controls(self):
    tick = self.engage()
    self.stock['ACC_AVAILABLE'] = 0
    self.feed_stock(tick)
    self.assertFalse(self.safety.get_controls_allowed())

  def test_pcm_cruise_does_not_engage_long_mode(self):
    self.warm()
    self.stock['ACC_ACTIVE'] = 1
    self.feed_stock(20)
    self.assertFalse(self.safety.get_controls_allowed())

  def test_envelope_accepts_stock_measured_modes(self):
    tick = self.engage()
    requests = [(a, 0.0) for a in (-3.5, -2.0, -0.5, -0.001)]
    requests += [(0.0, t) for t in (WK2_2019_TORQUE_MIN, 0.0, 175.0, 570.0)]
    for accel, torque in requests:
      self.feed_stock(tick)
      tick += 1
      frame = self.long_cmd(accel, torque=torque)
      self.assertTrue(self.safety.safety_tx_hook(self.packet(frame)), frame[1].hex())

  def test_envelope_denials(self):
    tick = self.engage()
    self.feed_stock(tick)
    denied = {
      'decel below -3.5': self.long_cmd(-3.6),
      'torque above 570 Nm': self.long_cmd(0.5, torque=600.0),
      'torque below -52 Nm': self.long_cmd(0.5, torque=-60.0),
      # torque-mode ACC_DECEL other than the stock idle value (pre-fix behaviour)
      'torque mode with real decel': self.resign(self.long_cmd(0.5), lambda d: d.__setitem__(3, d[3] - 1)),
      'braking with positive torque': self.resign(self.long_cmd(-1.0), lambda d: d.__setitem__(0, (d[0] & 0xE0) | 0x0A)),
      'braking with torque-max bit': self.resign(self.long_cmd(-1.0), lambda d: d.__setitem__(0, d[0] | 0x80)),
      'decel request 2': self.resign(self.long_cmd(-1.0), lambda d: d.__setitem__(4, (d[4] & 0x8F) | 0x20)),
      'collision prep set by OP': self.resign(self.long_cmd(-1.0), lambda d: d.__setitem__(6, d[6] | 1)),
    }
    for name, frame in denied.items():
      self.assertFalse(self.safety.safety_tx_hook(self.packet(frame)), name)

  def test_yields_to_oem_fcw_and_aeb(self):
    tick = self.engage()
    self.feed_stock(tick)
    self.assertTrue(self.safety.safety_tx_hook(self.packet(self.long_cmd(0.5))))
    self.send_fcw(True)
    self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(-1.0))))
    self.send_fcw(False)
    self.assertTrue(self.safety.safety_tx_hook(self.packet(self.long_cmd(-1.0))))
    for name, stock in (('collision prep', {'COLLISION_BRK_PREP': 1}),
                        ('acc fault', {'ACC_FAULTED': 1}),
                        ('stock braking beyond envelope', {'ACC_ACTIVE': 1, 'ACC_DECEL_REQ': 1, 'ACC_DECEL': -4.0}),
                        ('stock AEB-style braking without ACC_ACTIVE', {'ACC_DECEL_REQ': 1, 'ACC_DECEL': -4.0})):
      saved = dict(self.stock)
      self.stock.update(stock)
      tick += 1
      self.feed_stock(tick)
      self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(-1.0))), name)
      self.stock = saved
    tick += 1
    self.feed_stock(tick)
    self.assertTrue(self.safety.safety_tx_hook(self.packet(self.long_cmd(-1.0))))

  def test_active_stock_braking_is_a_floor_while_moving(self):
    tick = self.engage()
    # 2026-11-29 ACC fault: stock braked at -0.55 while OP sent a torque frame.
    self.stock.update(ACC_ACTIVE=1, ACC_DECEL_REQ=1, ACC_DECEL=-0.55)
    self.feed_stock(tick, speed=16.5)
    self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(0.1, torque=130.0))), 'torque frame')
    self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(-0.3))), 'lighter braking')
    self.assertTrue(self.safety.safety_tx_hook(self.packet(self.long_cmd(-0.55))), 'matching braking')
    self.assertTrue(self.safety.safety_tx_hook(self.packet(self.long_cmd(-1.5))), 'harder braking')
    # Stock ACC engaged but not braking: OP torque frames stay allowed.
    self.stock.update(ACC_DECEL_REQ=0, ACC_DECEL=4.0)
    tick += 1
    self.feed_stock(tick, speed=16.5)
    self.assertTrue(self.safety.safety_tx_hook(self.packet(self.long_cmd(0.1, torque=130.0))))

  def test_counter_and_checksum_denials(self):
    tick = self.engage()
    self.feed_stock(tick)
    for offset in (0, 1, 4):
      self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(0.5, offset=offset))), offset)
    addr, data, bus = self.long_cmd(0.5)
    bad = bytearray(data)
    bad[-1] ^= 1
    self.assertFalse(self.safety.safety_tx_hook(self.packet((addr, bytes(bad), bus))))

  def test_requires_controls_allowed_and_fresh_stock(self):
    self.warm()
    self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(0.5))))
    tick = self.engage()
    self.feed_stock(tick)
    last_us = tick * 10_000
    self.assertTrue(self.safety.safety_tx_hook(self.packet(self.long_cmd(0.5))))
    self.safety.set_timer(last_us + 100_001)
    self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(0.5))))

  def test_hold_word_still_isolated(self):
    self.safety.init_tests()
    self.assertEqual(self.safety.set_safety_hooks(structs.CarParams.SafetyModel.chrysler, 4), 0)
    self.safety.safety_rx_hook(self.packet(self.packer.make_can_msg('CRUISE_BUTTONS', 0, {'ACC_Accel': 1})))
    self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(0.5))))

  def test_stock_param_rejects_long_tx(self):
    self.safety.init_tests()
    self.assertEqual(self.safety.set_safety_hooks(structs.CarParams.SafetyModel.chrysler, 0), 0)
    self.safety.set_controls_allowed(True)
    self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(0.5))))

  def test_radar_das_3_on_car_bus_satisfies_rx_check(self):
    # 2026-12-06 EU CRD drive: with the relay split, DAS_3 arrived only on bus 0 (radar side).
    das_3_check = 4
    self.safety.safety_rx_hook(self.packet(self.packer.make_can_msg('DAS_3', 2, self.stock)))
    self.assertFalse(self.safety.rx_status[das_3_check].msg_seen)
    self.safety.safety_rx_hook(self.packet(self.packer.make_can_msg('DAS_3', 0, self.stock)))
    self.assertTrue(self.safety.rx_status[das_3_check].msg_seen)

  def test_camera_das_3_blocked_only_while_openpilot_owns_it(self):
    self.warm()
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x1F4), 0)
    self.engage()
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x1F4), -1)
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x1F5), 0)
    self.safety.set_controls_allowed(False)
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x1F4), 0)

  def test_stock_fault_is_still_forwarded_while_engaged(self):
    tick = self.engage()
    self.stock['ACC_FAULTED'] = 1
    self.feed_stock(tick)
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x1F4), 0)

  def test_disengaged_standstill_hold_is_the_only_owner(self):
    tick = self.warm()
    self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(-1.0))))
    self.feed_stock(tick, speed=0.0)
    hold = self.long_cmd(-2.0, stopping=True)
    self.assertTrue(self.safety.safety_tx_hook(self.packet(hold)))
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x1F4), -1)

  def test_disengaged_standstill_hold_needs_a_stopped_car_and_no_pedals(self):
    tick = self.warm()
    for kwargs in ({'speed': 1.0}, {'speed': 0.0, 'gas': 10.0}, {'speed': 0.0, 'brake': 1}):
      self.feed_stock(tick, **kwargs)
      self.assertFalse(self.safety.safety_tx_hook(self.packet(self.long_cmd(-2.0, stopping=True))), kwargs)
      tick += 1
    self.feed_stock(tick, speed=0.0)
    self.assertTrue(self.safety.safety_tx_hook(self.packet(self.long_cmd(-2.0, stopping=True))))

  def test_camera_lkas_handed_back_while_openpilot_is_not_steering(self):
    # Startup, CAN errors or a stalled host: no openpilot LKAS_COMMAND on the bus means the
    # factory camera keeps steering the EPS instead of the EPS faulting.
    lkas = self.packet(self.packer.make_can_msg('LKAS_COMMAND', 0, {'STEERING_TORQUE': 0, 'LKAS_CONTROL_BIT': 0}))
    self.safety.set_timer(1_000_000)
    for addr in (0x292, 0x2A6):
      self.assertEqual(self.safety.safety_fwd_hook(2, addr), 0, hex(addr))

    self.assertTrue(self.safety.safety_tx_hook(lkas))
    for addr in (0x292, 0x2A6):
      self.assertEqual(self.safety.safety_fwd_hook(2, addr), -1, hex(addr))
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x2D9), 0)  # LKAS_HEARTBIT always passes
    self.assertEqual(self.safety.safety_fwd_hook(0, 0x292), 2)

    self.safety.set_timer(1_100_000)
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x292), -1)
    self.safety.set_timer(1_100_001)
    for addr in (0x292, 0x2A6):
      self.assertEqual(self.safety.safety_fwd_hook(2, addr), 0, hex(addr))

    self.assertTrue(self.safety.safety_tx_hook(lkas))
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x292), -1)

  def test_expired_handoff_does_not_return_after_timer_wrap(self):
    lkas = self.packet(self.packer.make_can_msg('LKAS_COMMAND', 0, {'STEERING_TORQUE': 0, 'LKAS_CONTROL_BIT': 0}))
    self.safety.set_timer(1_000_000)
    self.assertTrue(self.safety.safety_tx_hook(lkas))
    self.safety.set_timer(1_200_000)
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x292), 0)
    self.safety.set_timer(1_050_000)  # as after the uint32 microsecond timer wraps (~71.6 min)
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x292), 0)

  def test_jeep_brake_hold_keeps_static_camera_blocking(self):
    # Param 4 is shared with the 2016-18 Grand Cherokee: no handoff, camera LKAS always blocked.
    self.assertEqual(self.safety.set_safety_hooks(structs.CarParams.SafetyModel.chrysler, 4), 0)
    self.safety.set_timer(1_000_000)
    for addr in (0x292, 0x2A6):
      self.assertEqual(self.safety.safety_fwd_hook(2, addr), -1, hex(addr))
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x2D9), 0)

  def test_long_control_bit_is_ignored_on_ram(self):
    for ram in (ChryslerSafetyFlags.RAM_DT, ChryslerSafetyFlags.RAM_HD):
      self.assertEqual(self.safety.set_safety_hooks(structs.CarParams.SafetyModel.chrysler, self.SAFETY_PARAM | int(ram)), 0)
      self.safety.set_controls_allowed(True)
      self.assertEqual(self.safety.safety_fwd_hook(2, 0x1F4), 0, ram)  # no WK2 camera DAS_3 blocking

  def test_rejected_lkas_does_not_block_the_camera(self):
    self.safety.set_timer(1_000_000)
    rejected = self.packet(self.packer.make_can_msg('LKAS_COMMAND', 0, {'STEERING_TORQUE': 200, 'LKAS_CONTROL_BIT': 1}))
    self.assertFalse(self.safety.safety_tx_hook(rejected))
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x292), 0)

  def test_foreign_lkas_on_car_bus_is_still_a_relay_malfunction(self):
    self.safety.init_tests()  # past the relay transition window
    self.safety.set_relay_malfunction(False)
    self.safety.safety_rx_hook(self.packet(self.packer.make_can_msg('LKAS_COMMAND', 0, {})))
    self.assertTrue(self.safety.get_relay_malfunction())
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x292), -1)


if __name__ == '__main__':
  unittest.main()
