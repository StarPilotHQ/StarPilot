import unittest
from types import SimpleNamespace

import pytest
from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, ButtonType, CanData, structs
from opendbc.car.volvo.values import CAR, DBC
from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.carstate import CarState
from opendbc.car.volvo.carcontroller import CarController
from opendbc.car.volvo.tests.test_cma import _Actuators, _stock_messages
from opendbc.car.volvo.volvocan import create_c1_checksum


def params(alpha=False, release=False):
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  return CarInterface._get_params(cp, CAR.VOLVO_V40, {0: {}, 1: {}, 2: {}}, [], alpha, release, False)


FSM5_60 = bytes.fromhex("cb2f00080caa2000")


def feed(parsers, time=1000000000, torque=10, fsm5=FSM5_60, buttons=None, acc_active=1):
  packer = CANPacker('volvo_v40_2017_pt')
  messages = [
    packer.make_can_msg('VehicleSpeed1', 0, {'VehicleSpeed': 72}),
    packer.make_can_msg('CCButtons', 0, {'ACCResumeBtn': 1} if buttons is None else buttons),
    packer.make_can_msg('PSCM1', 0, {'SteeringAngleServo': 12.5, 'LKATorque': torque}),
    packer.make_can_msg('PedalandBrake', 0, {'AccPedal': 5.1, 'BrakePedalActive': 1}),
    packer.make_can_msg('TCM0', 0, {'GearShifter': 3}),
    packer.make_can_msg('ACC', 0, {'SpeedTargetACC': 100}),
    packer.make_can_msg('MiscCarInfo', 0, {'TurnSignal': 1}),
    packer.make_can_msg('BrakeMessages', 0, {'BrakeStatus': 0, 'BrakeHold': 0}),
    packer.make_can_msg('CEM0', 0, {'LKA_State': 1}),
    packer.make_can_msg('FSM0', 2, {'ACCStatusOnOff': 1, 'ACCStatusActive': acc_active}),
    packer.make_can_msg('FSM1', 2, {}),
    (0x355, fsm5, 2),  # FSM5 as the camera sent it (route 00000016): SpeedSign 12 x 5 = 60 km/h
  ]
  for parser in parsers.values():
    parser.update([(time, messages)])


class TestVolvoC1Host(unittest.TestCase):
  def test_c1_acc_brake_pressure_grace(self):
    # route 0000001b at 89.3 s: ACC (or OP) braking ends, the status clears, the pressure bits stay up a moment
    packer = CANPacker('volvo_v40_2017_pt')
    cp = params()
    cs = CarState(cp)
    parsers = cs.get_can_parsers(cp)

    def step(i, status, pressure, acc_active=True):
      feed(parsers, 1000000000 + i * 10000000)
      for parser in parsers.values():
        parser.update([(1000000000 + i * 10000000 + 1, [
          packer.make_can_msg('BrakeMessages', 0, {'BrakeStatus': status}),
          packer.make_can_msg('PedalandBrake', 0, {'BrakePedalActive': int(pressure)}),
          packer.make_can_msg('FSM0', 2, {'ACCStatusOnOff': 1, 'ACCStatusActive': int(acc_active)}),
        ])])
      return cs.update(parsers).brakePressed

    assert not step(0, 5, True)
    assert not any(step(i, 0, True) for i in range(1, 101))  # 1 s at 100 Hz
    assert step(101, 0, True)
    assert not step(102, 5, True)
    assert step(103, 0, True, acc_active=False)  # the driver's tap cancels ACC: no grace

  def test_c1_brake_hold_is_only_the_hold_flag(self):
    # ACC braking (status 5) or its transition (status 1) isn't a hold; only the hold flag is
    packer = CANPacker('volvo_v40_2017_pt')
    for status, hold, expected in [(5, 0, False), (1, 0, False), (0, 0, False), (1, 1, True), (0, 1, True)]:
      with self.subTest(status=status, hold=hold):
        cp = params()
        cs = CarState(cp)
        parsers = cs.get_can_parsers(cp)
        feed(parsers)
        for parser in parsers.values():
          parser.update([(1000000001, [packer.make_can_msg('BrakeMessages', 0, {'BrakeStatus': status, 'BrakeHold': hold})])])
        assert cs.update(parsers).brakeHoldActive == expected

  def test_c1_fsm_road_sign_is_the_dashboard_speed_limit(self):
    from opendbc.car.dashboard_speed_limit import Status
    # route 00000016 FSM5 frames: 40, 50 and 60 km/h signs, and a frame with no sign
    for time, frame, status, kph in [(1, "cb2f220808aa2000", Status.VALID, 40), (2, "cf2f2b080a552000", Status.VALID, 50),
                                     (3, "cb2f00080caa2000", Status.VALID, 60), (4, "cb2f00080c402000", Status.VALID, 60),
                                     (5, "cb2f000800552000", Status.ABSENT, 0)]:
      with self.subTest(frame=frame):
        cp = params()
        cs = CarState(cp)
        parsers = cs.get_can_parsers(cp)
        feed(parsers, time * 1000000000, fsm5=bytes.fromhex(frame))
        cs.update(parsers)
        assert cs.dashboard_limit.observation.status == status
        if status == Status.VALID:
          assert cs.dashboard_limit.observation.speed_mps == pytest.approx(kph / 3.6)

  def test_c1_params_stock_long_unless_alpha(self):
    for alpha in [False, True]:
      for release in [False, True]:
        with self.subTest(alpha=alpha, release=release):
          cp = params(alpha, release)
          # brake-test branch: C1 | LONG | BRAKE_TEST
          assert (cp.safetyConfigs[0].safetyModel, cp.safetyConfigs[0].safetyParam) == (structs.CarParams.SafetyModel.volvo, 50 if alpha else 2)
          assert cp.openpilotLongitudinalControl == alpha and cp.alphaLongitudinalAvailable
          assert cp.pcmCruise and not cp.radarUnavailable  # Delphi ESR on bus 1
          assert cp.steerControlType == structs.CarParams.SteerControlType.angle
          assert cp.minSteerSpeed == pytest.approx(1 / 3.6)
          assert cp.steerActuatorDelay == pytest.approx(0.2)

  def test_c1_required_can_and_state_contract(self):
    cp = params()
    cs = CarState(cp)
    parsers = cs.get_can_parsers(cp)
    feed(parsers)
    assert all(parser.can_valid for parser in parsers.values())
    ret = cs.update(parsers)
    assert ret.vEgoRaw == pytest.approx(20)
    assert ret.steeringAngleDeg == pytest.approx(12.5, abs=0.03)
    assert ret.steeringTorque == 10
    assert ret.gasPressed and ret.brakePressed
    assert ret.gearShifter == structs.CarState.GearShifter.drive
    assert ret.cruiseState.available and ret.cruiseState.enabled
    assert ret.cruiseState.speed == pytest.approx(100 / 3.6)
    assert ret.leftBlinker and (not ret.rightBlinker)
    assert cs.c1_lka_on and cs.c1_aol_allowed and not cs.c1_brake_hold
    assert len(ret.buttonEvents) == 1 and ret.buttonEvents[0].pressed
    assert not ret.steeringPressed and (not ret.doorOpen) and (not ret.seatbeltUnlatched)
    assert not ret.steerFaultTemporary and (not ret.steerFaultPermanent)
    for index in range(6):
      for parser in parsers.values():
        parser.update([(3000000000 + index * 10000000, [])])
        _ = parser.can_valid
    assert not all(parser.can_valid for parser in parsers.values())

  def test_c1_plus_is_accel_while_acc_is_active(self):
    # "+" (ACCSetBtn) raises the set speed while ACC is active and accepts a pending SLC limit, which needs accelCruise
    ButtonType = structs.CarState.ButtonEvent.Type
    for acc_active, expected in ((1, ButtonType.accelCruise), (0, ButtonType.setCruise)):
      cs = CarState(params())
      parsers = cs.get_can_parsers(params())
      t = 1000000000
      events = []
      for buttons, active in (({}, acc_active), ({'ACCSetBtn': 1}, acc_active), ({'ACCSetBtn': 1}, 1), ({}, 1)):
        t += 20000000
        feed(parsers, time=t, buttons=buttons, acc_active=active)
        events += [(be.type, be.pressed) for be in cs.update(parsers).buttonEvents]
      # press and release keep the type chosen at the press, even when ACC engages on it
      assert events == [(expected, True), (expected, False)], (acc_active, events)
    minus = CarState(params())
    parsers = minus.get_can_parsers(params())
    feed(parsers, buttons={'ACCMinusBtn': 1})
    assert [(be.type, be.pressed) for be in minus.update(parsers).buttonEvents] == [(ButtonType.decelCruise, True)]

  def test_c1_recovery_and_cancel_cadence_are_distinct(self):
    cp = params()
    cs = CarState(cp)
    parsers = cs.get_can_parsers(cp)
    feed(parsers, torque=0)
    cs.out = cs.update(parsers)
    controller = CarController(DBC[CAR.VOLVO_V40], cp)
    cc = structs.CarControl.new_message()
    cc.latActive = True
    cc.cruiseControl.cancel = True
    cc.actuators.steeringAngleDeg = 12.5
    decoder = CANParser('volvo_v40_2017_pt', [('FSM1', 0), ('CCButtons', 0)], 0)
    types = []
    cancel_frames = []
    for frame in range(124):
      _, messages = controller.update(cc.as_reader(), cs, frame * 10000000)
      if frame % 2 == 0:
        assert {msg[0] for msg in messages if msg[0] != 16} == {208, 293}
        decoder.update([(1000000000 + frame * 10000000, messages)])
        types.append((frame, decoder.vl['FSM1']['LKASteerDirection']))
      else:
        assert not any(msg[0] in (208, 293) for msg in messages)
      if any(msg[0] == 16 for msg in messages):
        cancel_frames.append(frame)
    assert cancel_frames == list(range(0, 124, 10))
    assert all((direction == 3 for frame, direction in types if frame < 22))
    assert all((direction == 0 for frame, direction in types if 22 <= frame < 122))
    assert types[-1] == (122, 3)
    assert not cp.openpilotLongitudinalControl

  def test_c1_complete_fingerprint_identifies_unique_vehicle(self):
    for capture in range(3):
      with self.subTest(capture=capture):
        from types import SimpleNamespace
        from opendbc.car.fingerprints import all_legacy_fingerprint_cars, eliminate_incompatible_cars
        from opendbc.car.volvo.fingerprints import FINGERPRINTS

        candidates = all_legacy_fingerprint_cars()
        for address, size in FINGERPRINTS[CAR.VOLVO_V40][capture].items():
          candidates = eliminate_incompatible_cars(SimpleNamespace(address=address, dat=bytes(size)), candidates)
        assert candidates == [CAR.VOLVO_V40]
        assert not eliminate_incompatible_cars(SimpleNamespace(address=293, dat=bytes(7)), [CAR.VOLVO_V40])

  def test_host_output_matches_native_sign_relay_and_limits(self):
    from opendbc.car.volvo.tests.test_cma import packet
    from opendbc.safety.tests.libsafety import libsafety_py

    lib = libsafety_py.libsafety
    packer = CANPacker('volvo_v40_2017_pt')
    for active in [False, True]:
      with self.subTest(active=active):
        cp = params()
        cs = CarState(cp)
        parsers = cs.get_can_parsers(cp)
        feed(parsers, torque=10)
        cs.out = cs.update(parsers)
        controller = CarController(DBC[CAR.VOLVO_V40], cp)
        cc = structs.CarControl.new_message()
        cc.latActive = active
        cc.cruiseControl.cancel = True
        cc.actuators.steeringAngleDeg = 15
        lib.set_alternative_experience(0)  # don't inherit another test's AOL marking
        assert lib.set_safety_hooks(cp.safetyConfigs[0].safetyModel.raw, cp.safetyConfigs[0].safetyParam) == 0
        lib.init_tests()
        lib.set_timer(0)
        lib.set_angle_meas(284, 284)
        lib.set_desired_angle_last(284)
        for _ in range(6):
          assert lib.safety_rx_hook(packet(packer.make_can_msg('VehicleSpeed1', 0, {'VehicleSpeed': 72})))
        lib.set_controls_allowed(True)
        for frame in range(100):
          cc.latActive = active and frame >= 2
          _, messages = controller.update(cc.as_reader(), cs, frame * 10000000)
          for message in messages:
            assert lib.safety_tx_hook(packet(message)), (active, frame, message)


def _can_data(msg):
  address, data, bus = msg
  return CanData(address, data, bus)


def test_c1_carstate_decodes_vehicle_and_cruise_signals():
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  cs = CarState(cp)
  parsers = CarState.get_can_parsers(cp)
  packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])

  messages = [
    packer.make_can_msg("VehicleSpeed1", 0, {"VehicleSpeed": 72}),
    packer.make_can_msg("CCButtons", 0, {"ACCStopBtn": 1, "ACCSetBtn": 1}),
    packer.make_can_msg("PSCM1", 0, {"SteeringAngleServo": -12.5, "LKATorque": 7}),
    packer.make_can_msg("PedalandBrake", 0, {"AccPedal": 6, "BrakePedalActive2": 1}),
    packer.make_can_msg("TCM0", 0, {"GearShifter": 3}),
    packer.make_can_msg("ACC", 0, {"SpeedTargetACC": 100}),
    packer.make_can_msg("MiscCarInfo", 0, {"TurnSignal": 1}),
    packer.make_can_msg("FSM0", 2, {"ACCStatusOnOff": 1, "ACCStatusActive": 1}),
    packer.make_can_msg("FSM1", 2, {}),
  ]
  packets = [(1_000_000, [_can_data(msg) for msg in messages])]
  for parser in parsers.values():
    parser.update(packets)

  ret = cs.update(parsers)
  assert ret.vEgoRaw == pytest.approx(20.0)
  assert ret.steeringAngleDeg == pytest.approx(-12.5, abs=0.05)
  assert ret.steeringTorque == 7
  assert ret.gasPressed and ret.brakePressed
  assert ret.gearShifter == structs.CarState.GearShifter.drive
  assert ret.cruiseState.available and ret.cruiseState.enabled
  assert ret.cruiseState.speed == pytest.approx(100 / 3.6)
  assert ret.leftBlinker and not ret.rightBlinker
  assert len(ret.buttonEvents) == 2
  assert any(event.type == ButtonType.cancel and event.pressed for event in ret.buttonEvents)
  # c1v40: with ACC active the V40's Set (+) raises the set speed, so it is accelCruise (route 00000021: as setCruise
  # a pending Speed Limit Controller limit was ignored); setCruise only while ACC is off
  assert any(event.type == ButtonType.accelCruise and event.pressed for event in ret.buttonEvents)

  release = packer.make_can_msg("CCButtons", 0, {})
  packets = [(2_000_000, [_can_data(release)])]
  for parser in parsers.values():
    parser.update(packets)
  ret = cs.update(parsers)
  assert len(ret.buttonEvents) == 2
  assert any(event.type == ButtonType.cancel and not event.pressed for event in ret.buttonEvents)
  assert any(event.type == ButtonType.accelCruise and not event.pressed for event in ret.buttonEvents)


def _c1_state():
  return SimpleNamespace(
    # c1v40's controller also reads the cruise state, standstill and pedals (the Resume burst, OP long's handoff)
    out=SimpleNamespace(steeringAngleDeg=10.0, vEgo=12.0, vEgoRaw=12.0, standstill=False, gasPressed=False, brakePressed=False,
                        cruiseState=SimpleNamespace(enabled=False)),
    c1_lka_torque=5,
    c1_msg_pscm=_stock_messages(DBC[CAR.VOLVO_V40][Bus.pt], ["PSCM1"])["PSCM1"],
  )


def test_c1_controller_emits_checked_steering_and_pscm_relay():
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  controller = CarController(DBC[cp.carFingerprint], cp)
  cc = SimpleNamespace(
    latActive=True,
    actuators=_Actuators(),
    cruiseControl=SimpleNamespace(cancel=False, resume=False),
    longActive=False,
  )

  actuators, can_sends = controller.update(cc, _c1_state(), 0)
  assert [(msg[0], msg[2]) for msg in can_sends] == [(0x125, 2), (0xD0, 0)]

  fsm = can_sends[1][1]
  assert fsm[7] & 0x3 == 3
  assert fsm[6] == create_c1_checksum(fsm)
  assert 0.0 < actuators.steeringAngleDeg <= 2.0


def test_c1_controller_sends_only_cancel_button():
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  controller = CarController(DBC[cp.carFingerprint], cp)
  cc = SimpleNamespace(
    latActive=False,
    actuators=_Actuators(),
    cruiseControl=SimpleNamespace(cancel=True, resume=False),
    longActive=False,
  )

  _, can_sends = controller.update(cc, _c1_state(), 0)
  buttons = next(msg for msg in can_sends if msg[0] == 0x10)
  assert buttons[2] == 0
  assert buttons[1][7] == 0x10
  assert buttons[1][6] == 0


def test_c1_controller_temporarily_drops_steering_on_zero_torque_fault():
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  controller = CarController(DBC[cp.carFingerprint], cp)
  cs = _c1_state()
  cs.c1_lka_torque = 0
  cc = SimpleNamespace(
    latActive=True,
    actuators=_Actuators(),
    cruiseControl=SimpleNamespace(cancel=False, resume=False),
    longActive=False,
  )

  directions = []
  for _ in range(23):
    _, can_sends = controller.update(cc, cs, 0)
    directions.extend(msg[1][7] & 0x3 for msg in can_sends if msg[0] == 0xD0)

  assert directions[:-1] == [3] * 11
  assert directions[-1] == 0

  while controller.frame <= 122:
    _, can_sends = controller.update(cc, cs, 0)
  fsm = next(msg for msg in can_sends if msg[0] == 0xD0)
  assert fsm[1][7] & 0x3 == 3


def _gap_events(held_s):
  cp = params()
  cs = CarState(cp)
  parsers = cs.get_can_parsers(cp)
  events, t = [], 1_000_000_000
  for frame in range(int((held_s + 0.5) * 100) + 40):
    t += 10_000_000
    pressed = 20 <= frame < 20 + int(held_s * 100)
    feed(parsers, time=t, buttons={'TimeGapDecreaseBtn': 1} if pressed else {})
    out = cs.update(parsers)
    events += [(frame, e.pressed) for e in out.buttonEvents if e.type == structs.CarState.ButtonEvent.Type.gapAdjustCruise]
  return events


@pytest.mark.parametrize("held_s, short", [(1.69, True), (0.3, True), (2.39, False), (3.29, False)])
def test_distance_button_tap_and_hold(held_s, short):
  # route 0000003a: the car keeps a tap's bit on 1.69 s, so every tap was a long press. A tap is now a press and a
  # release one update apart (StarPilot's short press); a hold is a press from 1.8 s on (long 0.5 s later)
  events = _gap_events(held_s)
  assert [p for _, p in events] == [True, False]
  gap = events[1][0] - events[0][0]
  assert (gap == 1) if short else (gap >= 50)
