"""Whole candidate sender contract under scripted diagnostic ACKs, never physical takeover."""

import unittest
from unittest.mock import patch

from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.blended_disable_ecu import confirm_disable_ecu
from opendbc.car.hyundai.blended_longitudinal import BlendedLongitudinalOwner, BlendedLongitudinalController, candidate_from_stock
from opendbc.car.hyundai.hyundaican import hyundai_checksum
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.tests.test_palisade_2023 import feed
from opendbc.car.hyundai.values import CAR, HyundaiFlags


class PositiveQuery:
  def __init__(self, *args, **kwargs):
    self.address = args[3][0]
    assert (args[4], args[5]) in (([b'\x11\x01'], [b'']), ([b'\x10\x03'], [b'\x50\x03']), ([b'\x28\x03\x01'], [b'\x68\x03']))

  def get_data(self, timeout):
    return {self.address: b''}


def selected_interface(hdaii, fca=False, *, aol=False):
  fingerprint = gen_empty_fingerprint()
  if hdaii:
    fingerprint[2][0x50] = 16
  if fca:
    fingerprint[2][0x38D] = 8
  stock = CarInterface.get_params(CAR.HYUNDAI_PALISADE_2023, fingerprint, [], False, False, False)
  cp = candidate_from_stock(stock, alpha_requested=True, native_qualified=True)
  assert bool(cp.flags & HyundaiFlags.USE_FCA) == fca
  if aol:
    cp.alternativeExperience = 32
  ci = CarInterface(cp)
  for tick in range(16):
    feed(ci, tick)
  owner = BlendedLongitudinalOwner(cp, CanBus(cp), confirm_disable_ecu)
  with patch('opendbc.car.hyundai.blended_disable_ecu.IsoTpParallelQuery', PositiveQuery), patch('opendbc.car.hyundai.blended_disable_ecu.time.sleep'):
    result = owner.begin(list, lambda frames: None, admission=True, unpublished=True)
  assert result.admissible and owner.active()
  ci.CC.blended_longitudinal = BlendedLongitudinalController(owner, ci.CC.packer, ci.CC.CAN)
  # Original steady-loop cadence; startup handoff is independently qualified.
  ci.CC.blended_longitudinal.normal_sent = True
  return ci


def decode(ci, address, data, name):
  signal = ci.CC.packer.dbc.addr_to_msg[address].sigs[name]
  assert signal.is_little_endian
  value = (int.from_bytes(data, 'little') >> signal.start_bit) & ((1 << signal.size) - 1)
  if signal.is_signed and value & (1 << (signal.size - 1)):
    value -= 1 << signal.size
  return value * signal.factor + signal.offset


class TestBlendedSender(unittest.TestCase):
  def test_hdai_alpha_stop_releases_only_steering_with_aol(self):
    for aol in (False, True):
      ci = selected_interface(False, fca=True, aol=aol)
      command = structs.CarControl()
      command.enabled = command.longActive = True
      for frame in range(24):
        feed(ci, 16 + frame)
        command.latActive = frame < 2 or frame >= 22
        _, messages = ci.apply(command.as_reader(), 1_160_000_000 + frame * 10_000_000)
        packets = {addr: data for addr, data, _ in messages}
        if frame % 2 == 0:
          self.assertTrue({0x420, 0x421, 0x389, 0x38D} <= packets.keys())
        if command.latActive:
          self.assertTrue(packets[0x340][3] & 8)
        elif not aol or frame == 2:
          self.assertEqual(int.from_bytes(packets[0x340][2:4], 'little') & 0x1fff, 1024)
        else:
          self.assertFalse({0x340, 0x364, 0x485} & packets.keys())


  def test_whole_controller_order_cadence_crc_and_hda2_mirror(self):
    for hdaii, fca in ((False, False), (True, False), (True, True)):
      with self.subTest(hdaii=hdaii, fca=fca):
        ci = selected_interface(hdaii, fca)
        cp = ci.CP
        self.assertEqual(ci.can_parsers[Bus.pt].bus, int(hdaii))
        command = structs.CarControl()
        command.enabled = command.latActive = command.longActive = True
        command.actuators.torque = 0.5
        command.actuators.accel = 3.5
        command.actuators.longControlState = structs.CarControl.Actuators.LongControlState.pid
        command.hudControl.setSpeed = 25.0
        for frame in range(32):
          tick = 16 + frame
          camera = 16 + frame // 5 if frame % 5 == 0 else False
          feed(ci, tick, camera=camera)
          actuators, messages = ci.apply(command.as_reader(), 1_000_000_000 + tick * 10_000_000)
          wanted = []
          if frame % 100 == 0:
            wanted.append((0x730 if hdaii else 0x7D0, int(hdaii)))
          wanted.extend([(0x50, 0), (0x340, 1)] if hdaii else [(0x340, 0), (0x364, 0)])
          if hdaii and frame % 5 == 0:
            wanted.append((0x2A4, 0))
          if hdaii:
            wanted.append((0x51, 0))
          if frame % 2 == 0:
            wanted.append((0x363, int(hdaii)))
          if frame % 5 == 0:
            wanted.extend((address, int(hdaii)) for address in ((0x398, 0x399, 0x39A, 0x39B, 0x39C) if hdaii else (0x398,)))
          if hdaii and frame % 20 == 0:
            wanted.append((0x43A, 1))
          if frame % 2 == 0:
            wanted.extend((address, int(hdaii)) for address in (0x420, 0x421, 0x389))
            if fca:
              wanted.append((0x38D, 1))
          if hdaii and frame % 5 == 0:
            wanted.append((0x485, 1))
          self.assertEqual([(address, bus) for address, _, bus in messages], wanted)
          packets = {address: data for address, data, _ in messages}
          if hdaii:
            for addr, period in ((0x363, 2), (0x398, 5), (0x399, 5), (0x39A, 5), (0x39B, 5), (0x39C, 5), (0x43A, 20), (0x485, 5)):
              if frame % period == 0:
                self.assertEqual(packets[addr][1] >> 4, frame // period % 15, hex(addr))
          if hdaii and frame % 5 == 0:
            self.assertEqual(decode(ci, 0x2A4, packets[0x2A4], 'COUNTER'), camera)
          for address, data, _ in messages:
            if address not in (0x730, 0x7D0, 0x50, 0x51, 0x2A4):
              self.assertEqual(data[0], hyundai_checksum(data[1:8]), hex(address))
          self.assertAlmostEqual(actuators.accel, 3.5)
          if hdaii:
            self.assertNotIn(0x364, packets)
            self.assertEqual(decode(ci, 0x50, packets[0x50], 'TORQUE_REQUEST'), actuators.torqueOutputCan)
            self.assertEqual(decode(ci, 0x340, packets[0x340], 'CR_Lkas_StrToqReq'), actuators.torqueOutputCan)
            self.assertEqual(decode(ci, 0x50, packets[0x50], 'STEER_REQ'), decode(ci, 0x340, packets[0x340], 'CF_Lkas_ActToi'))
            self.assertEqual(decode(ci, 0x340, packets[0x340], 'CF_Lkas_MsgCount'), frame % 15)
          if frame % 2 == 0:
            self.assertAlmostEqual(decode(ci, 0x420, packets[0x420], 'aReqRaw'), 3.5)
          self.assertFalse(cp.passive)

  def test_hda2_mirror_fault_suppression_and_disengage_icon_boundary(self):
    ci = selected_interface(True)
    command = structs.CarControl()
    command.enabled = command.latActive = True
    command.actuators.torque = 0.5
    ci.CS.out = ci.CS.out.as_reader().as_builder()
    ci.CS.out.steeringAngleDeg = 85.0
    ci.CS.out = ci.CS.out.as_reader()
    requests = []
    for frame in range(94):
      _, messages = ci.apply(command.as_reader(), 2_000_000_000 + frame * 10_000_000)
      packets = {address: data for address, data, _ in messages}
      primary = decode(ci, 0x50, packets[0x50], 'STEER_REQ')
      mirror = decode(ci, 0x340, packets[0x340], 'CF_Lkas_ActToi')
      self.assertEqual(primary, mirror)
      requests.append(bool(primary))
    self.assertEqual(requests[88:92], [True, False, False, True])
    command.enabled = command.latActive = False
    for frame in range(94, 195):
      _, messages = ci.apply(command.as_reader(), 2_000_000_000 + frame * 10_000_000)
      packets = {address: data for address, data, _ in messages}
      expected = 3 if frame - 93 < 100 else 1
      self.assertEqual(decode(ci, 0x50, packets[0x50], 'LKA_ICON'), expected)
      self.assertEqual(decode(ci, 0x340, packets[0x340], 'CF_Lkas_FcwOpt_USM'), 2 if expected == 3 else 1)

  def test_actual_mixed_topology_metadata_correct_bus_and_wrong_bus(self):
    for hdaii in (False, True):
      for observation_bus in (0, 1, 2):
        with self.subTest(hdaii=hdaii, observation_bus=observation_bus):
          fingerprint = gen_empty_fingerprint()
          if hdaii:
            fingerprint[2][0x50] = 16
          fingerprint[observation_bus][0x38D] = 8
          fingerprint[observation_bus][0x58B] = 8
          stock = CarInterface.get_params(CAR.HYUNDAI_PALISADE_2023, fingerprint, [], False, False, False)
          expected_fca = observation_bus in (int(hdaii), 2)
          self.assertEqual(bool(stock.flags & HyundaiFlags.USE_FCA), expected_fca)
          self.assertEqual(stock.deprecated.enableBsm, observation_bus == int(hdaii))
          candidate = candidate_from_stock(stock, alpha_requested=True, native_qualified=True)
          self.assertIsNone(candidate_from_stock(stock, alpha_requested=True, native_qualified=False))
          self.assertIsNone(candidate_from_stock(stock, alpha_requested=False, native_qualified=True))
          self.assertIsNotNone(candidate)
          self.assertEqual(candidate.safetyConfigs[0].safetyParam, 0x2014 if hdaii else 0x2004)
          self.assertEqual(bool(candidate.flags & HyundaiFlags.USE_FCA), expected_fca)
          self.assertEqual(candidate.deprecated.enableBsm, stock.deprecated.enableBsm)

  def test_mixed_standstill_metadata_retains_original_bus_zero(self):
    for hdaii in (False, True):
      for observation_bus in (0, 1):
        with self.subTest(hdaii=hdaii, observation_bus=observation_bus):
          fingerprint = gen_empty_fingerprint()
          if hdaii:
            fingerprint[2][0x50] = 16
          fingerprint[observation_bus][0x2AA] = 8
          stock = CarInterface.get_params(CAR.HYUNDAI_PALISADE_2023, fingerprint, [], False, False, False)
          self.assertEqual(stock.steerAtStandstill, observation_bus == 0)
          candidate = candidate_from_stock(stock, alpha_requested=True, native_qualified=True)
          self.assertEqual(candidate.steerAtStandstill, stock.steerAtStandstill)
          # Exercise the reached flag clear with a real mutable CP, not a fake field bag.
          stock.flags |= HyundaiFlags.MIN_STEER_32_MPH.value
          stock.minSteerSpeed = 10.0
          CarInterface._get_params(stock, CAR.HYUNDAI_PALISADE_2023, fingerprint, [], False, False, False)
          self.assertEqual(bool(stock.flags & HyundaiFlags.MIN_STEER_32_MPH), observation_bus != 0)
          self.assertEqual(stock.minSteerSpeed, 0.0 if observation_bus == 0 else 10.0)


def test_hda2_lead_fields_follow_fresh_target_without_changing_control():
  from types import SimpleNamespace
  from unittest.mock import Mock

  ci = selected_interface(True, aol=True)
  sender = ci.CC.blended_longitudinal
  reference = selected_interface(True, aol=True).CC.blended_longitudinal
  inputs = Mock()
  command = structs.CarControl()
  command.hudControl.leadVisible = True
  lead = SimpleNamespace(present=True, distance=37.2, relative_speed=-3.8, radar_track_id=81)
  for frame, (enabled, visible, target, expected) in enumerate((
      (False, True, lead, (37.2, -3.8, 0, 1)),
      (True, True, lead, (37.2, -3.8, 0, 2)),
      (True, True, SimpleNamespace(present=True, distance=11.6, relative_speed=1.3), (11.6, 1.3, 0, 2)),
      (True, True, None, (204.6, 34.6, 1, 2)),
      (False, True, None, (204.6, 34.6, 1, 1)),
      (False, False, None, (204.6, 34.6, 1, 0)),
      (True, False, lead, (204.6, 34.6, 1, 0)),
      (True, True, SimpleNamespace(present=False), (204.6, 34.6, 1, 2)),
      (True, True, SimpleNamespace(present=True, distance=float('nan'), relative_speed=0.), (204.6, 34.6, 1, 2)),
      (True, True, SimpleNamespace(present=True, distance=21., relative_speed=-16.5), (204.6, 34.6, 1, 2)),
  )):
    command.enabled = enabled
    command.hudControl.leadVisible = visible
    inputs.update.return_value = SimpleNamespace(radar=target) if target else None
    args = (frame * 2, command, ci.CS, -.5, False, 60.)
    baseline = reference.commands(*args)
    actual = sender.commands(*args, lead_inputs=inputs)
    for (addr, data, bus), (old_addr, old_data, old_bus) in zip(actual, baseline, strict=True):
      assert (addr, bus) == (old_addr, old_bus)
      if addr not in (0x421, 0x389):
        assert data == old_data
        continue
      assert data[0] == hyundai_checksum(data[1:8])
      mask = (0x7ff << 16) if addr == 0x421 else (0x1ff << 16) | (1 << 27)
      assert not (int.from_bytes(data, 'little') ^ int.from_bytes(old_data, 'little')) & ~(mask | 0xff)
    packets = {a: data for a, data, _ in actual}
    assert int.from_bytes(packets[0x389][2:4], 'little') & 511 == round(164 + expected[1] * 10)
    for key, value in zip(('ACC_ObjDist', 'ACC_ObjRelSpd', 'ObjValid', 'ObjStatus'), expected, strict=True):
      addr = 0x421 if key == 'ACC_ObjDist' else 0x389
      assert abs(decode(ci, addr, packets[addr], key) - value) < 1e-6

  ci.CS.adrv_current = True
  ci.CS.adrv_speed, ci.CS.adrv_yaw_rate, ci.CS.adrv_radius_yaw_rate = 23., 0., 0.
  ci.CS.adrv_now = 1_000_000_000
  ci.CS.adrv_tracks = (ci.CS.adrv_now, [])
  point = SimpleNamespace(dRel=37., vRel=-3.8)
  ci.CS.adrv_slots = {81: (10, point)}
  ci.CS.adrv_camera = (ci.CS.adrv_now, 35, 38.)
  ci.CS.out = ci.CS.out.as_reader().as_builder()
  ci.CS.out.gearShifter = structs.CarState.GearShifter.drive
  inputs.update.return_value = SimpleNamespace(radar=lead)

  def target(frame):
    data = sender.commands(frame, command, ci.CS, 0., False, 60., lead_inputs=inputs)[0][1]
    word = int.from_bytes(data, 'little')
    assert (word >> 144) & 127 == 23
    return data[14], data[17], (word >> 151) & 2047, (((word >> 162) & 2047) ^ 1024) - 1024

  absent = (255, 0, 2047, 0)
  assert target(20) == (10, 35, 372, -38)
  command.enabled = True
  command.hudControl.leadDistanceBars = 2

  def gap():
    frames = sender.commands(20, command, ci.CS, 0., False, 60., lead_inputs=inputs)
    data = next(data for addr, data, _ in frames if addr == 0x421)
    assert data[0] == hyundai_checksum(data[1:])
    word = int.from_bytes(data, 'little')
    assert word >> 37 & 7 == command.hudControl.leadDistanceBars
    assert word >> 16 & 2047 == 372
    return word >> 50 & 2047

  for bars, expected_gap in ((1, 348), (2, 394), (3, 462), (4, 2046)):
    command.hudControl.leadDistanceBars = bars
    assert gap() == expected_gap
  command.hudControl.leadDistanceBars = 3
  command.enabled = False
  assert gap() == 2046
  command.enabled = True
  ci.CS.adrv_current = False
  assert gap() == 2046
  ci.CS.adrv_current = True
  point.dRel = 55.
  assert target(20) == (255, 35, 372, -38)
  point.dRel = 37.
  lead.relative_speed = -.75
  assert target(20) == (255, 35, 372, -7)
  packets = {a: data for a, data, _ in sender.commands(20, command, ci.CS, 0., False, 60., lead_inputs=inputs)}
  assert packets[0x389][2] == 157
  inputs.update.return_value = None
  assert target(21) == absent
  inputs.update.return_value = SimpleNamespace(radar=lead)
  lead.radar_track_id = -1
  lead.relative_speed = -3.8
  ci.CS.adrv_camera = (ci.CS.adrv_now, 35, 60.)
  assert target(22) == (255, 0, 372, -38)
  ci.CS.adrv_camera = (ci.CS.adrv_now, 35, 38.)
  ci.CS.adrv_now += 60_000_001
  assert target(23) == (255, 0, 372, -38)
  ci.CS.adrv_now += 40_000_000
  assert target(24) == absent
  ci.CS.adrv_tracks = (ci.CS.adrv_now, [])
  ci.CS.out.gearShifter = structs.CarState.GearShifter.reverse
  assert target(25) == absent


def test_hdai_keeps_original_relative_speed_bytes():
  ci = selected_interface(False)
  frames = ci.CC.blended_longitudinal.commands(0, structs.CarControl(), ci.CS, 0., False, 60.)
  data = next(data for addr, data, _ in frames if addr == 0x389)
  assert int.from_bytes(data[2:4], 'little') & 511 == 200
