from types import SimpleNamespace
import unittest
from unittest.mock import patch

from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, structs
from opendbc.car.hyundai.tests.test_ioniq6_longitudinal import controller_fixture
from opendbc.car.hyundai.values import DBC
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum


class TestIoniq6EngagementMessages(unittest.TestCase):
  def test_engagement_and_axis_pause_keep_dom_scc_state_without_demand(self):
    for alternate in (False, True):
      cp, cs, controller = controller_fixture(alternate)
      parser = CANParser(DBC[cp.carFingerprint][Bus.pt], [('SCC_CONTROL', 0)], 1)
      control = structs.CarControl()
      control.latActive = True
      control.actuators.accel = 1.0
      for frame, (enabled, longitudinal, override, visible) in enumerate((
        (False, False, False, False), (True, False, False, False),
        (True, True, False, False), (True, False, True, False),
        (True, False, False, True), (False, False, False, False),
      )):
        control.enabled = enabled
        control.longActive = longitudinal
        control.cruiseControl.override = override
        control.hudControl.leadVisible = visible
        controller.frame = frame * 2
        _, messages = controller.update(control.as_reader(), cs, 1_000_000_000 + frame * 20_000_000)
        scc = [message for message in messages if message[0] == 0x1A0]
        self.assertEqual(len(scc), 1)
        parser.update((1_000_000_000 + frame * 20_000_000, scc))
        values = parser.vl['SCC_CONTROL']
        self.assertEqual(values['ACCMode'], 0 if not enabled else 2 if override else 1)
        self.assertEqual(values['ACC_ObjDist'], 20.0 if visible else 0.0)
        self.assertAlmostEqual(values['ACC_ObjRelSpd'], 0.0, places=12)
        self.assertEqual(values['ObjValid'], int(not visible))
        self.assertEqual(values['OBJ_STATUS'], 0 if not enabled or not visible else 1 if override else 2)
        if not longitudinal or override:
          self.assertEqual((values['aReqRaw'], values['aReqValue'], values['StopReq']), (0.0, 0.0, 0))

  def test_actual_optional_camera_and_radar_provider_reach_controller_payload(self):
    from openpilot.starpilot.longitudinal.canfd_lead import CANFDLeadInputs
    from openpilot.starpilot.longitudinal.radar_lead_context import LeadContext, PrimaryLead
    cp, cs, controller = controller_fixture()
    now = 2_000_000_000
    context = LeadContext(1, now, now, 0, 0, PrimaryLead(now, now, True, 37.5, -1.3))
    with patch('openpilot.starpilot.longitudinal.canfd_lead.RadarLeadContext',
               return_value=SimpleNamespace(update=lambda: context)):
      controller.ioniq6_lead_inputs = CANFDLeadInputs()
    packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
    camera = packer.make_can_msg('FR_CMR_03_50ms', controller.CAN.ECAN,
                                {'Longitudinal_Distance': 23.0, 'Relative_Velocity': -0.7})
    address, data, bus = camera
    checksum = hkg_can_fd_checksum(address, None, bytearray(data))
    camera = (address, checksum.to_bytes(2, 'little') + data[2:], bus)
    with patch('opendbc.car.hyundai.canfd_camera_lead.time.CLOCK_BOOTTIME', 7, create=True), \
         patch('opendbc.car.hyundai.canfd_camera_lead.time.clock_gettime_ns', return_value=now):
      cs.ioniq6_camera_lead.update([(now, [camera])])
    self.assertIsNotNone(cs.ioniq6_camera_lead.current(now))
    control = structs.CarControl()
    control.enabled = True
    control.longActive = True
    parser = CANParser(DBC[cp.carFingerprint][Bus.pt], [('SCC_CONTROL', 0)], 1)
    for frame, radar, expected in ((0, context.radar, (37.5, -1.3)), (2, None, (23.0, -0.7))):
      controller.ioniq6_lead_inputs.context.update = lambda radar=radar: LeadContext(1, now, now, 0, 0, radar)
      controller.frame = frame
      _, messages = controller.update(control.as_reader(), cs, now)
      scc = next(message for message in messages if message[0] == 0x1A0)
      parser.update((now + frame, [scc]))
      values = parser.vl['SCC_CONTROL']
      self.assertAlmostEqual(values['ACC_ObjDist'], expected[0])
      self.assertAlmostEqual(values['ACC_ObjRelSpd'], expected[1])

  def test_stock_profile_does_not_create_longitudinal_lead_owner(self):
    from opendbc.car import gen_empty_fingerprint
    from opendbc.car.hyundai.interface import CarInterface
    from opendbc.car.hyundai.values import CAR
    fingerprint = gen_empty_fingerprint()
    fingerprint[2].update({0x50: 16, 0x2A4: 24})
    fingerprint[1].update({0x1CF: 8, 0x35: 32})
    cp = CarInterface.get_params(CAR.HYUNDAI_IONIQ_6, fingerprint, [], False, False, False)
    interface = CarInterface(cp)
    self.assertFalse(cp.openpilotLongitudinalControl)
    self.assertIsNone(interface.CS.ioniq6_camera_lead)
    self.assertIsNone(interface.CC.ioniq6_longitudinal)

  def test_torque_lkas_damping_matches_separate_lfa_wire(self):
    from opendbc.car.hyundai.hyundaicanfd import CanBus, create_steering_messages
    from opendbc.car.hyundai.values import HyundaiFlags
    for alternate, aol in ((False, False), (True, False), (True, True)):
      cp, cs, controller = controller_fixture(alternate, aol=aol)
      control = structs.CarControl()
      control.enabled = not aol
      control.latActive = True
      control.actuators.torque = .5
      state = cs.out.as_reader().as_builder()
      state.steeringAngleDeg = 120.
      state.steeringTorque = 0.
      cs.out = state.as_reader()
      cuts = 0
      for frame in range(190):
        _, messages = controller.update(control.as_reader(), cs, 1_000_000_000 + frame * 10_000_000)
        for address, data, bus in messages:
          if address not in (0x50, 0x110, 0x12A):
            continue
          lfa = address == 0x12A
          self.assertEqual(data[13 if lfa else 8], 100 if lfa else 0)
          # Reference wire fields use independent pinned bit positions.
          expected = bytearray(len(data))
          expected[2] = data[2]
          torque = (int.from_bytes(data, 'little') >> 41 & 0x7FF) - 1024
          request = int.from_bytes(data, 'little') >> 52 & 3
          bits = (2 << 24) | (2 << 38) | ((torque + 1024) << 41) | (request << 52)
          expected[:] = (bits | (data[2] << 16) | ((100 if lfa else 0) << (104 if lfa else 64))).to_bytes(len(data), 'little')
          crc = 0
          for value in expected[2:] + address.to_bytes(2, 'little'):
            crc ^= value << 8
            for _ in range(8):
              crc = ((crc << 1) ^ (0x1021 if crc & 0x8000 else 0)) & 0xFFFF
          crc ^= {16: 0x041D, 32: 0x9F5B}[len(data)]
          expected[:2] = crc.to_bytes(2, 'little')
          self.assertEqual(data, bytes(expected), (frame, hex(address), bus))
          if not lfa and request == 0:
            cuts += 1
            self.assertNotEqual(torque, 0, (alternate, aol, frame, data.hex()))
      self.assertEqual(cuts, 4)
      stock = cp.as_reader().as_builder()
      stock.openpilotLongitudinalControl = False
      packets = create_steering_messages(CANPacker(DBC[cp.carFingerprint][Bus.pt]), stock, CanBus(stock), True, True, 20)
      self.assertEqual(packets[-1][1][8], 0)
      angle = cp.as_reader().as_builder()
      angle.flags |= int(HyundaiFlags.CANFD_ANGLE_STEERING)
      packets = create_steering_messages(CANPacker(DBC[cp.carFingerprint][Bus.pt]), angle, CanBus(angle), True, True, 20)
      self.assertEqual(packets[-1][1][8], 100)


def test_eps_fault_stops_both_torque_requests_before_controls_catches_up():
  command = structs.CarControl(enabled=True, latActive=True, longActive=True)
  command.actuators.torque = 0.5
  for alternate in (False, True):
    _, cs, controller = controller_fixture(alternate, aol=True)
    cs.out.steeringTorque = 0.
    for frame, (temporary, permanent) in enumerate(((False, False), (True, False), (False, False), (False, True))):
      cs.out.steerFaultTemporary = temporary
      cs.out.steerFaultPermanent = permanent
      result, messages = controller.update(command.as_reader(), cs, 1_000_000_000 + frame * 10_000_000)
      packets = {addr: int.from_bytes(data, 'little') for addr, data, _ in messages if addr in (0x12A, 0x50, 0x110)}
      assert set(packets) == {0x12A, 0x110 if alternate else 0x50}
      expected = 0 if temporary or permanent else min(controller.params.STEER_DELTA_UP, controller.params.STEER_DELTA_DOWN)
      for bits in packets.values():
        assert (bits >> 52 & 3) == int(expected != 0)
        assert (bits >> 41 & 0x7ff) - 1024 == expected
      assert result.torqueOutputCan == controller.apply_torque_last == expected


def test_driver_held_pause_reaches_neutral_before_extending():
  for sign in (-1, 1):
    for pressed in (False, True):
      _, cs, controller = controller_fixture(True, aol=True)
      cs.out.steeringAngleDeg = sign * 107.
      cs.out.steeringPressed = pressed
      cs.out.steeringTorque = sign * 450. if pressed else 0.
      cs.out.vEgoRaw = 8.3
      controller.apply_torque_last = sign * 60
      controller.angle_limit_counter = 83
      cc = structs.CarControl(latActive=True)
      cc.actuators.torque = sign * 60 / 409
      samples = []
      for tick in range(10):
        _, messages = controller.update(cc.as_reader(), cs, 1_000_000_000 + tick * 10_000_000)
        packets = [int.from_bytes(d, 'little') for a, d, _ in messages if a in (0x12A, 0x110)]
        values = [(b >> 52 & 3, sign * ((b >> 41 & 2047) - 1024)) for b in packets]
        assert len(values) == 2 and values[0] == values[1]
        samples.append(values[0])
      if pressed:
        assert samples[6:9] == [(0, 4), (0, 0), (0, 0)]
        assert samples[9][0] == 1 and 0 < samples[9][1] <= 10
      else:
        assert samples[6:9] == [(0, 60), (0, 60), (1, 60)]


def test_rolling_lead_defers_only_initial_hold():
  from opendbc.car.hyundai.canfd_lead import CANFDLeadSelection
  cc = structs.CarControl(enabled=True, longActive=True)
  cc.hudControl.leadVisible = True
  cc.actuators.longControlState = structs.CarControl.Actuators.LongControlState.stopping
  for distance, relative, speed, accel, expected in (
      (7.7, -.2, .55, -.8, 0), (4., -.2, .55, -.8, 1), (7.7, -.55, .55, -.8, 1),
      (7.7, -.2, .55, -3.5, 1), (7.7, .1, .25, -.8, 1), (20., 0., .55, -.8, 1)):
    _, cs, controller = controller_fixture(True, aol=True)
    cs.out.canValid = True
    cs.out.standstill = False
    cs.out.vEgo = speed
    cc.actuators.accel = accel
    lead = CANFDLeadSelection(True, distance, relative)
    controller.ioniq6_lead_inputs = SimpleNamespace(update=lambda *_: lead)
    for tick in range(3):
      _, frames = controller.update(cc.as_reader(), cs, 1_000_000_000 + tick * 10_000_000)
      if tick % 2 == 0:
        scc = next(int.from_bytes(d, 'little') for a, d, _ in frames if a == 0x1A0)
        assert (scc >> 184 & 1) == expected
        assert (scc >> 140 & 2047) < 1023
      cs.out.vEgo = .55
      lead = CANFDLeadSelection(True, 7.7, -.2)


def test_unwind_pause_rephases_once_only_on_short_then_late_tick():
  for sign in (-1, 1):
    for early, late, unwind, pressed, speed, shift in (
        (7, 14, True, False, 4., 1), (10, 10, True, False, 4., 0),
        (10, 14, True, False, 4., 0), (7, 10, True, False, 4., 0),
        (7, 15, True, False, 4., 0), (7, 14, False, False, 4., 0),
        (7, 14, True, True, 4., 0), (7, 14, True, False, 20., 0)):
      _, cs, controller = controller_fixture(True, aol=True)
      cs.out.canValid = True
      cs.out.steeringAngleDeg = sign * 250.
      cs.out.steeringTorque = 0.
      cs.out.steeringPressed = pressed
      cs.out.vEgoRaw = speed
      cc = structs.CarControl(latActive=True)
      pauses = []
      for tick in range(185):
        cc.actuators.torque = sign * (260 if unwind and tick >= 89 else 293) / 409
        offset = {88: early - 10, 89: early + late - 20}.get(tick, 0)
        _, messages = controller.update(cc.as_reader(), cs, 1_000_000_000 + (tick * 10 + offset) * 1_000_000)
        pair = [int.from_bytes(d, 'little') for a, d, _ in messages if a in (0x12A, 0x110)]
        assert len(pair) == 2 and (pair[0] >> 41 & 8191) == (pair[1] >> 41 & 8191)
        if not pair[0] >> 52 & 3:
          pauses.append(tick)
      assert pauses == [89 + shift, 90 + shift, 180 + shift, 181 + shift]
