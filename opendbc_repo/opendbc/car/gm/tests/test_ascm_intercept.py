import unittest

from opendbc.can import CANPacker
from opendbc.car import Bus, structs
from opendbc.car import gen_empty_fingerprint
from opendbc.car.gm.carstate import CarState
from opendbc.car.gm import gmcan
from opendbc.car.gm.values import CruiseButtons
from opendbc.car.gm.interface import CarInterface
from opendbc.car.gm.fingerprints import FINGERPRINTS, FW_VERSIONS
from opendbc.car.gm.values import ASCM_INTERCEPT_CAR, CAR, DBC, GMSafetyFlags, CarControllerParams
from opendbc.car.structs import CarParams


def params(car, *, sascm=False, accelerator=True, radar=False, alpha=False, release=False):
  fp = gen_empty_fingerprint()
  if sascm:
    fp[0][0x2ff] = 8
  if accelerator:
    fp[0][0xbe] = 6
  if radar:
    fp[1][0x460] = 8
  return CarInterface.get_params(car, fp, [], alpha, release, False)


class TestAscmIntercept(unittest.TestCase):
  def authority_frame(self, ci, packer, tick, *, status=1, active=True, main=True,
                      regen=False, brake=False, button=CruiseButtons.UNPRESS, driver=0., speed=8., torque=0.02,
                      malformed=False, physical_delay_ns=0, eps_missing=False, now_ns=None, eps_stamp_ns=None, emit_eps=None):
    now = 1_000_000_000 + tick * 10_000_000 if now_ns is None else now_ns
    values = {
      'ECMCruiseControl': {'CruiseActive': 0},
      'ECMEngineStatus': {'CruiseMainOn': int(main), 'BrakePressed': int(brake)},
      'AcceleratorPedal2': {'CruiseState': 0},
      'ECMPRDNL2': {'PRNDL2': 4},
      'EBCMWheelSpdRear': {'RLWheelSpd': speed * 3.6, 'RRWheelSpd': speed * 3.6, 'RLWheelDir': 1, 'RRWheelDir': 1},
      'EBCMWheelSpdFront': {'FLWheelSpd': speed * 3.6, 'FRWheelSpd': speed * 3.6},
      'ESPStatus': {'TractionControlOn': 1},
      'BCMDoorBeltStatus': {'LeftSeatBelt': 1},
      'BCMGeneralPlatformStatus': {}, 'BCMTurnSignals': {}, 'PSCMSteeringAngle': {},
      'ECMAcceleratorPos': {'BrakePedalPos': 30 if brake else 0},
      'EBCMFrictionBrakeStatus': {}, 'EBCMRegenPaddle': {'RegenPaddle': int(regen)},
    }
    packets = [packer.make_can_msg(name, 0, signals) for name, signals in values.items()]
    packets += [gmcan.create_buttons(packer, 0, tick % 4, button),
                packer.make_can_msg('ASCMLKASteeringCmd', 2, {}),
                packer.make_can_msg('ASCMActiveCruiseControlStatus', 2, {}),
                packer.make_can_msg('AEBCmd', 2, {})]
    if ci.CP.safetyConfigs[0].safetyParam == 0xE403:
      sensor = bytes([1, 55, 2, 88, tick % 16])
      packets += [(0x201, sensor + bytes([gmcan.pedal_crc(sensor)]), 0), (0xF1, bytes(6), 0),
                  (0x2FF, bytes([1, 0, 0, 0]), 0)]
    eps_packets = []
    if (tick % 10 == 0 if emit_eps is None else emit_eps) and not eps_missing:
      pscm = packer.make_can_msg('PSCMStatus', 0, {'LKATorqueDeliveredStatus': status,
                                                'LKADriverAppldTrq': driver, 'LKATorqueDelivered': 0})
      if malformed:
        packets.append((0x184, b'\x00', 0))
      eps_packets.append(pscm)
    physical = [packet for packet in packets if packet[0] in (0xC9, 0xBE, 0xBD, 0x1E1)]
    other = [packet for packet in packets if packet[0] not in (0xC9, 0xBE, 0xBD, 0x1E1)]
    cs = ci.update(sorted([(now - physical_delay_ns, physical), (now, other),
                           (now if eps_stamp_ns is None else eps_stamp_ns, eps_packets)], key=lambda packet: packet[0]))
    if tick >= 10 and not eps_missing:
      self.assertTrue(cs.canValid, (tick, status))
      self.assertFalse(cs.canTimeout, tick)
    cc = structs.CarControl()
    cc.enabled = active
    cc.latActive = active
    cc.actuators.torque = torque
    cc.hudControl.setSpeed = 30
    _, sends = ci.apply(cc.as_reader(), now)
    steering = [data for address, data, bus in sends if address == 0x180 and bus == 0]
    if steering:
      authority = ci.CS.steering_authority
      self.assertEqual(bool((steering[-1][0] >> 3) & 1), active and not authority.latched and not authority.cancel_pause_ns, tick)
    return cs

  def test_volt_ascm_cancel_during_driver_steering_across_command_phases(self):
    from opendbc.car.gm.tests.test_volt_transitions import volt_ascm_pedal_params

    for cp in (params(CAR.CHEVROLET_VOLT_ASCM, accelerator=False, sascm=True, radar=True, alpha=True),
               volt_ascm_pedal_params(be=False, sascm=True)):
      for press in range(37, 40):
        for recovered in (True, False):
          with self.subTest(word=cp.safetyConfigs[0].safetyParam, press=press, recovered=recovered):
            ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
            authority = ci.CS.steering_authority
            for tick in range(120):
              cs = self.authority_frame(ci, packer, tick, driver=-1.4 if 30 <= tick < 80 else 0.,
                                        button=CruiseButtons.CANCEL if press <= tick < press + 20 else CruiseButtons.UNPRESS,
                                        status=int(tick < 60 or recovered and tick >= 70))
              if tick == press:
                self.assertTrue(cs.steeringPressed)
              self.assertEqual(bool(authority.cancel_pause_ns), press <= tick < 60, tick)
            self.assertEqual(authority.latched, not recovered)
            self.assertEqual(cs.steerFaultTemporary, not recovered)

  def test_volt_ascm_cancel_waits_for_inactive_eps_before_reacquiring(self):
    cp = params(CAR.CHEVROLET_VOLT_ASCM, accelerator=False, sascm=True, radar=True, alpha=True)
    self.assertEqual(cp.safetyConfigs[0].safetyParam, 0x4E07)
    ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
    authority = ci.CS.steering_authority
    for tick in range(30):
      self.authority_frame(ci, packer, tick)
    self.assertTrue(authority.seen_active)
    for tick in range(30, 50):
      cs = self.authority_frame(ci, packer, tick, button=CruiseButtons.CANCEL if tick < 34 else CruiseButtons.UNPRESS)
      self.assertTrue(authority.cancel_pause_ns)
      self.assertFalse(cs.steerFaultTemporary)
    cs = self.authority_frame(ci, packer, 50, status=0)
    self.assertFalse(authority.cancel_pause_ns)
    self.assertFalse(cs.steerFaultTemporary)
    for tick in range(51, 85):
      cs = self.authority_frame(ci, packer, tick, status=0)
    self.assertTrue(cs.steerFaultTemporary)
    self.assertTrue(authority.latched)

  def test_volt_ascm_pedal_cancel_delayed_inactive_status(self):
    from opendbc.car.gm.tests.test_volt_transitions import volt_ascm_pedal_params

    cp = volt_ascm_pedal_params(be=False, sascm=True)
    self.assertEqual(cp.safetyConfigs[0].safetyParam, 0xE403)
    for recovered in (True, False):
      with self.subTest(recovered=recovered):
        ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
        authority = ci.CS.steering_authority
        for tick in range(30):
          self.authority_frame(ci, packer, tick)
        self.assertTrue(authority.seen_active)
        # Cancel held for 180 ms. The EPS still reports active through the release.
        for tick in range(30, 60):
          self.authority_frame(ci, packer, tick, button=CruiseButtons.CANCEL if tick < 48 else CruiseButtons.UNPRESS,
                               active=tick != 51)
          self.assertTrue(authority.cancel_pause_ns)
        for tick in range(60, 96):
          status = 1 if tick < 70 or recovered and tick >= 80 else 0
          cs = self.authority_frame(ci, packer, tick, status=status)
          if tick < 90:
            self.assertFalse(cs.steerFaultTemporary)
        self.assertEqual(authority.latched, not recovered)
        self.assertEqual(authority.seen_active, recovered)

  def test_volt_ascm_cancel_release_after_eps_already_reacquired(self):
    from opendbc.car.gm.tests.test_volt_transitions import volt_ascm_pedal_params

    for cp in (params(CAR.CHEVROLET_VOLT_ASCM, accelerator=False, sascm=True, radar=True, alpha=True),
               volt_ascm_pedal_params(be=False, sascm=True)):
      for outcome in ('continuous', 'recovered', 'refused'):
        with self.subTest(word=cp.safetyConfigs[0].safetyParam, outcome=outcome):
          ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
          authority = ci.CS.steering_authority
          for tick in range(110):
            # Cancel press completes its own handoff before release withdraws one steering frame.
            active = outcome == 'continuous' or not 54 <= tick < 58
            inactive = 40 <= tick < 50 or (tick >= 70 and (outcome == 'refused' or outcome == 'recovered' and tick < 80))
            cs = self.authority_frame(ci, packer, tick, status=int(not inactive), active=active,
                                      button=CruiseButtons.CANCEL if 30 <= tick < 54 else CruiseButtons.UNPRESS)
            if 58 <= tick < 70:
              self.assertEqual(bool(authority.cancel_pause_ns), outcome != 'continuous', tick)
            if tick >= 70:
              self.assertFalse(authority.cancel_pause_ns)
          self.assertEqual(cs.steerFaultTemporary, outcome == 'refused')
          self.assertEqual(authority.latched, outcome == 'refused')

  def test_volt_steering_loss_requires_driver_rearm(self):
    for reset in ('regen', 'brake', 'cancel', 'set', 'main'):
      with self.subTest(reset=reset):
        cp = params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, radar=True)
        ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
        for tick in range(30):
          self.authority_frame(ci, packer, tick)
        self.assertTrue(ci.CS.steering_authority.seen_active)
        # One emitted neutral frame must not erase the confirmed EPS episode.
        for tick in range(30, 34):
          self.authority_frame(ci, packer, tick, active=False)
        for tick in range(34, 41):
          cs = self.authority_frame(ci, packer, tick, status=0)
        self.assertTrue(cs.steerFaultTemporary)
        self.assertTrue(ci.CS.steering_authority.latched)
        for tick in range(41, 60):
          cs = self.authority_frame(ci, packer, tick, active=False)
        self.assertTrue(cs.steerFaultTemporary)  # EPS recovery/automatic CC off cannot rearm.
        for tick in range(60, 70):
          self.authority_frame(ci, packer, tick, active=False, main=reset != 'main',
                               regen=reset == 'regen', brake=reset == 'brake',
                               button=CruiseButtons.CANCEL if reset == 'cancel' else CruiseButtons.UNPRESS)
        cs = self.authority_frame(ci, packer, 70, active=False, physical_delay_ns=200_000_000 if reset == 'main' else 1_000_000,
                                  button=CruiseButtons.DECEL_SET if reset == 'set' else
                                  CruiseButtons.RES_ACCEL if reset != 'main' else CruiseButtons.UNPRESS)
        if reset in ('set', 'main'):
          self.assertTrue(cs.steerFaultTemporary, reset)
          cs = self.authority_frame(ci, packer, 71, active=False)
        resume_tick = 72
        if reset == 'set':
          # SET alone is not the physical disable required to reset a loss latch.
          self.assertTrue(cs.steerFaultTemporary, reset)
          self.assertTrue(ci.CS.steering_authority.latched, reset)
          self.assertEqual(ci.CS.steering_authority.disable_ns, 0, reset)
          for tick in range(72, 82):
            self.authority_frame(ci, packer, tick, active=False, regen=True)
          self.assertGreater(ci.CS.steering_authority.neutral_ns, ci.CS.steering_authority.disable_ns, reset)
          cs = self.authority_frame(ci, packer, 82, active=False, button=CruiseButtons.DECEL_SET)
          self.assertTrue(cs.steerFaultTemporary, reset)
          cs = self.authority_frame(ci, packer, 83, active=False)
          resume_tick = 84
        context = (reset, cs.buttonEnable, cs.brakePressed, cs.regenBraking,
                   ci.CS.steering_authority.disable_ns, ci.CS.steering_authority.neutral_ns)
        self.assertFalse(cs.steerFaultTemporary, context)
        self.assertFalse(ci.CS.steering_authority.latched, context)
        for tick in range(resume_tick, resume_tick + 20):
          self.authority_frame(ci, packer, tick)
        self.assertTrue(ci.CS.steering_authority.seen_active, context)

  def test_volt_steering_acquisition_and_invalid_status(self):
    for status, malformed in ((0, False), (4, False), (1, True)):
      with self.subTest(status=status, malformed=malformed):
        cp = params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, radar=True)
        ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
        for tick in range(30):
          cs = self.authority_frame(ci, packer, tick, status=status, malformed=malformed)
          self.assertFalse(cs.steerFaultTemporary, tick)
        for tick in range(30, 41):
          cs = self.authority_frame(ci, packer, tick, status=status, malformed=malformed)
        self.assertTrue(cs.steerFaultTemporary)
        self.assertTrue(ci.CS.steering_authority.latched)

    cp = params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, radar=True)
    ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
    for tick in range(30):
      self.authority_frame(ci, packer, tick)
    for tick in range(30, 70):
      cs = self.authority_frame(ci, packer, tick, active=tick < 40, eps_missing=True)
    self.assertTrue(cs.steerFaultTemporary)
    for tick in range(70, 90):
      cs = self.authority_frame(ci, packer, tick, active=False)
    self.assertTrue(cs.steerFaultTemporary)  # Fresh EPS does not erase a missing-feed latch.

    # A total receive gap cannot conceal a stale EPS episode on the first fresh return.
    cp = params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, radar=True)
    ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
    for tick in range(30):
      self.authority_frame(ci, packer, tick)
    cs = self.authority_frame(ci, packer, 70)
    self.assertTrue(cs.steerFaultTemporary)
    self.assertTrue(ci.CS.steering_authority.latched)

  def test_volt_steering_healthy_zero_and_existing_faults(self):
    for status, active, speed, driver in ((1, True, 8., 0.), (0, False, 8., 0.),
                                         (0, True, 0., 0.), (0, True, 8., 3.),
                                         (2, True, 8., 0.), (3, True, 8., 0.)):
      with self.subTest(status=status, active=active, speed=speed, driver=driver):
        cp = params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, radar=True)
        ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
        for tick in range(60):
          cs = self.authority_frame(ci, packer, tick, status=status, active=active, speed=speed, driver=driver,
                                    torque=0. if status == 1 else 0.02)
        self.assertFalse(ci.CS.steering_authority.latched)
        self.assertEqual(cs.steerFaultTemporary, status == 2)
        self.assertEqual(cs.steerFaultPermanent, status == 3)
    # A genuine driver pause starts a new acquisition window, unlike an unexplained brief CC drop.
    for pause in ('regen', 'brake', 'cancel', 'main', 'override', 'standstill'):
      with self.subTest(pause=pause):
        cp = params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, radar=True)
        ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
        for tick in range(30):
          self.authority_frame(ci, packer, tick)
        for tick in range(30, 50):
          cs = self.authority_frame(ci, packer, tick, status=0, active=False,
                                    regen=pause == 'regen', brake=pause == 'brake', main=pause != 'main',
                                    button=CruiseButtons.CANCEL if pause == 'cancel' else CruiseButtons.UNPRESS,
                                    driver=3. if pause == 'override' else 0., speed=0. if pause == 'standstill' else 8.)
          self.assertFalse(cs.steerFaultTemporary)
        for tick in range(50, 70):
          cs = self.authority_frame(ci, packer, tick, status=0 if tick < 65 else 1)
          self.assertFalse(cs.steerFaultTemporary, tick)
        for tick in range(70, 80):
          cs = self.authority_frame(ci, packer, tick)
          self.assertFalse(cs.steerFaultTemporary, tick)
        self.assertTrue(ci.CS.steering_authority.seen_active)
    # Ordinary temporary EPS faults retain their normal recovery/acquisition behavior.
    cp = params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, radar=True)
    ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
    for tick in range(30):
      self.authority_frame(ci, packer, tick)
    for tick in range(30, 50):
      cs = self.authority_frame(ci, packer, tick, status=2, active=False)
      self.assertTrue(cs.steerFaultTemporary)
      self.assertFalse(ci.CS.steering_authority.latched)
    for tick in range(50, 80):
      cs = self.authority_frame(ci, packer, tick, status=0 if tick < 65 else 1)
      self.assertFalse(cs.steerFaultTemporary, tick)
    self.assertTrue(ci.CS.steering_authority.seen_active)
    self.assertTrue(CarState(params(CAR.CHEVROLET_VOLT_ASCM)).steering_authority.enabled)
    for cp in (params(CAR.CHEVROLET_VOLT), params(CAR.CHEVROLET_BOLT_EUV)):
      self.assertFalse(CarState(cp).steering_authority.enabled)

  def test_volt_steering_neutral_reacquisition(self):
    for recovered in (True, False):
      with self.subTest(recovered=recovered):
        cp = params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, radar=True)
        ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
        for tick in range(30):
          self.authority_frame(ci, packer, tick)
        self.assertTrue(ci.CS.steering_authority.seen_active)
        for tick in range(30, 90):
          cs = self.authority_frame(ci, packer, tick, active=False, status=1 if tick < 50 else 0)
          self.assertFalse(cs.steerFaultTemporary, tick)
        self.assertTrue(ci.CS.steering_authority.seen_active)
        for tick in range(90, 120):
          cs = self.authority_frame(ci, packer, tick, status=1 if recovered and tick >= 105 else 0)
          self.assertFalse(cs.steerFaultTemporary, (recovered, tick))
        for tick in range(120, 131):
          cs = self.authority_frame(ci, packer, tick, status=1 if recovered else 0)
        self.assertEqual(cs.steerFaultTemporary, not recovered)
        self.assertEqual(ci.CS.steering_authority.latched, not recovered)
        if recovered:
          self.assertTrue(ci.CS.steering_authority.seen_active)
        else:
          for tick in range(131, 180):
            cs = self.authority_frame(ci, packer, tick, active=False)
          self.assertTrue(cs.steerFaultTemporary)
          self.assertTrue(ci.CS.steering_authority.latched)
          for tick in range(180, 200):
            cs = self.authority_frame(ci, packer, tick)
            self.assertTrue(cs.steerFaultTemporary, tick)
          self.assertTrue(ci.CS.steering_authority.latched)

  def test_volt_ascm_delayed_neutral_echo_after_resume(self):
    for recovered in (True, False):
      with self.subTest(recovered=recovered):
        cp = params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, radar=True)
        ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
        for tick in range(30):
          self.authority_frame(ci, packer, tick)
        for tick in range(30, 46):
          self.authority_frame(ci, packer, tick, active=False, status=1)
        for tick in range(46, 56):
          # The last sample at resume still says active, and inactive arrives next.
          cs = self.authority_frame(ci, packer, tick, status=0)
          self.assertFalse(cs.steerFaultTemporary, tick)
        monitor = ci.CS.steering_authority
        deadline = monitor.command_edge_ns + 300_000_000
        self.assertEqual(monitor.acquire_since_ns, monitor.command_edge_ns)
        for tick in range(56, 81):
          now = 1_000_000_000 + tick * 10_000_000
          cs = self.authority_frame(ci, packer, tick, status=int(recovered and tick >= 60))
          self.assertEqual(cs.steerFaultTemporary, not recovered and now >= deadline, tick)
        self.assertEqual(monitor.latched, not recovered)

  def test_volt_route24_eps_sample_before_resumed_command(self):
    # Route 24: 163.588 ms between active sends, 131.971 ms of emitted neutral.
    # Exercise the actual interface/parser/controller path; do not assign monitor history.
    for subsequent_status in (1, 0, 3, -1, "edge-zero"):
      with self.subTest(subsequent_status=subsequent_status):
        cp = params(CAR.CHEVROLET_VOLT_ASCM, sascm=True, alpha=True, radar=True)
        ci, packer = CarInterface(cp), CANPacker(DBC[cp.carFingerprint][Bus.pt])
        for tick in range(30):
          self.authority_frame(ci, packer, tick, now_ns=232_790_000_000 + tick * 10_000_000)
        self.assertTrue(ci.CS.steering_authority.seen_active)
        timeline = ((233_179_157_875, True, None, 1),
                    (233_195_000_000, True, 233_182_155_170, 1),
                    (233_203_000_000, False, None, 1),
                    (233_210_774_096, False, None, 1),
                    (233_230_000_000, False, None, 1),
                    (233_243_000_000, False, None, 1),
                    (233_253_611_922, False, None, 1),
                    (233_267_000_000, False, None, 1),
                    (233_274_000_000, False, None, 1),
                    (233_281_143_669, False, None, 1),
                    (233_298_000_000, False, 233_282_094_035, 0),
                    (233_306_000_000, False, None, 0),
                    (233_314_029_085, False, None, 0),
                    (233_328_000_000, True, None, 0),
                    (233_335_000_000, True, None, 0),
                    (233_342_745_540, True, None, 0),
                    (233_346_666_621, True, None, 0))
        for tick, (now, active, stamp, status) in enumerate(timeline, 30):
          cs = self.authority_frame(ci, packer, tick, now_ns=now, active=active, status=status,
                                    emit_eps=stamp is not None, eps_stamp_ns=stamp)
          self.assertFalse(ci.CS.steering_authority.latched, (now, stamp))
          self.assertFalse(cs.steerFaultTemporary, now)
        monitor = ci.CS.steering_authority
        self.assertTrue(monitor.seen_active)  # Short neutral retains genuine fault history.
        self.assertEqual(monitor.command_edge_ns, 233_342_745_540)
        self.assertEqual(monitor.status_ns, 233_282_094_035)
        self.assertEqual(monitor.acquire_since_ns, 233_342_745_540)
        if subsequent_status == "edge-zero":
          # Every 10Hz zero arrives during emitted neutral, before the next resume.
          # Thus no post-edge bad sample is counted; short edges must not renew 300ms.
          self.authority_frame(ci, packer, 47, now_ns=233_360_000_000, active=False, emit_eps=False)
          self.authority_frame(ci, packer, 48, now_ns=233_370_000_000, active=False, emit_eps=False)
          self.authority_frame(ci, packer, 49, now_ns=233_386_000_000, active=False,
                               status=0, emit_eps=True, eps_stamp_ns=233_382_063_562)
          for tick in range(50, 76):
            now = 233_386_000_000 + (tick - 49) * 10_000_000
            active = 50 <= tick <= 52 or 60 <= tick <= 61 or tick >= 70
            cs = self.authority_frame(ci, packer, tick, now_ns=now, active=active,
                                      status=0, emit_eps=tick in (59, 69),
                                      eps_stamp_ns=now - 5_000_000)
            self.assertEqual(monitor.acquire_since_ns, 233_342_745_540, now)
            self.assertEqual(monitor.bad_samples, 0, now)
            self.assertEqual(monitor.latched, now >= 233_642_745_540, now)
          self.assertTrue(cs.steerFaultTemporary)
          continue
        # The next measured inactive status arrives 39ms after resume; normal response
        # is active at 138ms. A permanently inactive response must still fault at 300ms.
        cs = self.authority_frame(ci, packer, 47, now_ns=233_386_000_000,
                                  status=0, emit_eps=True, eps_stamp_ns=233_382_063_562)
        self.assertFalse(monitor.latched)
        self.assertFalse(cs.steerFaultTemporary)
        for tick in range(48, 57):
          self.authority_frame(ci, packer, tick, now_ns=233_386_000_000 + (tick - 47) * 10_000_000,
                               emit_eps=False)
        cs = self.authority_frame(ci, packer, 57, now_ns=233_486_000_000,
                                  status=max(0, subsequent_status), malformed=subsequent_status == -1,
                                  emit_eps=True, eps_stamp_ns=233_481_278_455)
        self.assertEqual(monitor.latched, subsequent_status == -1)
        self.assertEqual(cs.steerFaultPermanent, subsequent_status == 3)
        if subsequent_status in (3, -1):
          continue
        for tick in range(58, 74):
          now = 233_486_000_000 + (tick - 57) * 10_000_000
          cs = self.authority_frame(ci, packer, tick, now_ns=now,
                                    status=subsequent_status, emit_eps=tick == 67,
                                    active=not (subsequent_status == 0 and 62 <= tick < 69))
          if subsequent_status == 0:
            self.assertEqual(monitor.acquire_since_ns, 233_342_745_540, now)
          self.assertEqual(monitor.latched, subsequent_status == 0 and now >= 233_642_745_540, now)
        self.assertEqual(cs.steerFaultTemporary, subsequent_status == 0)
        self.assertTrue(monitor.seen_active)

  def test_eight_manual_ids_have_stock_acc_default(self):
    self.assertEqual(len(ASCM_INTERCEPT_CAR), 8)
    for car in ASCM_INTERCEPT_CAR:
      with self.subTest(car=car):
        cp = params(car)
        self.assertEqual(cp.networkLocation, CarParams.NetworkLocation.fwdCamera)
        self.assertTrue(cp.pcmCruise)
        self.assertFalse(cp.openpilotLongitudinalControl)
        self.assertFalse(cp.alphaLongitudinalAvailable)
        self.assertAlmostEqual(cp.minEnableSpeed, -1. if car == CAR.CADILLAC_ESCALADE_ESV_2019_ASCM else 5 / 3.6, places=6)
        self.assertTrue(cp.safetyConfigs[0].safetyParam & GMSafetyFlags.ASCM_INTERCEPT)
        self.assertFalse(cp.safetyConfigs[0].safetyParam & GMSafetyFlags.HW_CAM_LONG)
        self.assertEqual(car.config.car_docs[0].support_type.value, "Community")
        self.assertNotIn(car, FINGERPRINTS)
        self.assertNotIn(car, FW_VERSIONS)

  def test_sascm_alpha_requires_source_opt_in_and_debug(self):
    for car in ASCM_INTERCEPT_CAR:
      for sascm, alpha, release in ((False, True, False), (True, False, False),
                                    (True, True, True), (True, True, False)):
        with self.subTest(car=car, sascm=sascm, alpha=alpha, release=release):
          cp = params(car, sascm=sascm, alpha=alpha, release=release)
          enabled = sascm and alpha and not release
          self.assertEqual(cp.openpilotLongitudinalControl, enabled)
          self.assertEqual(cp.pcmCruise, not enabled)
          self.assertEqual(bool(cp.safetyConfigs[0].safetyParam & GMSafetyFlags.HW_CAM_LONG), enabled)

  def test_brake_source_and_radar_follow_observed_frames(self):
    for car in ASCM_INTERCEPT_CAR:
      for accelerator, radar in ((True, True), (False, False)):
        cp = params(car, accelerator=accelerator, radar=radar)
        self.assertEqual(bool(cp.safetyConfigs[0].safetyParam & GMSafetyFlags.ASCM_BRAKE_C9), not accelerator)
        self.assertEqual(bool(cp.safetyConfigs[0].safetyParam & GMSafetyFlags.ASCM_RADAR), radar)
        self.assertEqual(cp.radarUnavailable, not radar)

  def test_existing_gateway_and_bolt_configuration_unchanged(self):
    gateway = params(CAR.GMC_ACADIA)
    self.assertEqual(gateway.networkLocation, CarParams.NetworkLocation.gateway)
    self.assertTrue(gateway.openpilotLongitudinalControl)
    self.assertFalse(gateway.safetyConfigs[0].safetyParam & GMSafetyFlags.ASCM_INTERCEPT)
    bolt = params(CAR.CHEVROLET_BOLT_EUV)
    self.assertFalse(bolt.safetyConfigs[0].safetyParam & GMSafetyFlags.ASCM_INTERCEPT)

  def test_intercept_alpha_limits_match_ordinary_ascm_long(self):
    cp = params(CAR.CADILLAC_ESCALADE_ASCM, sascm=True, alpha=True)
    limits = CarControllerParams(cp)
    self.assertEqual((limits.MAX_GAS, limits.MAX_ACC_REGEN, limits.INACTIVE_REGEN), (2041., -650., -650.))

  def test_camera_parser_requires_status_but_aeb_is_optional(self):
    for car in ASCM_INTERCEPT_CAR:
      with self.subTest(car=car):
        cp = params(car)
        state = CarState(cp)
        parsers = state.get_can_parsers(cp)
        camera = parsers[Bus.cam]
        packer = CANPacker(DBC[car][Bus.pt])
        steer = packer.make_can_msg("ASCMLKASteeringCmd", 2, {})
        status = packer.make_can_msg("ASCMActiveCruiseControlStatus", 2, {"ACCCruiseState": 0})
        camera.update([(1_000_000_000, [steer, status])])
        self.assertTrue(camera.can_valid)
        out = state.update(parsers)
        self.assertFalse(out.stockAeb)
        self.assertFalse(out.cruiseState.nonAdaptive)
        aeb = packer.make_can_msg("AEBCmd", 2, {"AEBCmdActive": 1})
        camera.update([(1_100_000_000, [steer, status, aeb])])
        self.assertTrue(state.update(parsers).stockAeb)
        camera.update([(12_000_000_000, [steer, status])])
        self.assertTrue(camera.can_valid)
        for index in range(5):
          camera.update([(12_600_000_000 + index * 40_000_000, [steer])])
          _ = camera.can_valid
        self.assertFalse(camera.can_valid)

  def test_intercept_stock_status_never_infers_nonadaptive(self):
    cp = params(CAR.GMC_ACADIA_ASCM)
    state = CarState(cp)
    parsers = state.get_can_parsers(cp)
    camera = parsers[Bus.cam]
    packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
    for index, cruise_state in enumerate((0, 1, 2, 3)):
      status = packer.make_can_msg("ASCMActiveCruiseControlStatus", 2, {"ACCCruiseState": cruise_state})
      camera.update([(1_000_000_000 + index * 40_000_000, [status])])
      self.assertFalse(state.update(parsers).cruiseState.nonAdaptive)
