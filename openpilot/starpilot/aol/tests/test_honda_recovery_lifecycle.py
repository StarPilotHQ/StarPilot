"""Finite Classic Bosch stock and Nidec PCM actual parser/Card/SD/Controls/native ordering test.
Compiles current native safety and the production C++ negotiation bridge in a temporary directory.
Controlled source clocks/perception; this does not prove physical ECU acceptance.
"""

import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch
from contextlib import ExitStack
from types import SimpleNamespace

from opendbc.can.parser import CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car import car_helpers
from opendbc.car.honda.fingerprints import FW_VERSIONS
from opendbc.car.fw_versions import match_fw_to_car
from opendbc.car.honda.values import CAR, HondaFlags, DBC
from opendbc.can.dbc import DBC as CANDBC
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.common.test import require_value
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.car.card import Car
from openpilot.selfdrive.controls.controlsd import Controls
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.pandad import can_capnp_to_list
from openpilot.starpilot.aol.wire import decode_intent
from openpilot.starpilot.lateral.tests.test_lane_runtime import feed
from openpilot.starpilot.aol.tests.honda_can import HondaCan
from openpilot.starpilot.aol.tests.honda_pandad_order import PandadOrder
from openpilot.starpilot.aol.tests.honda_selfdrive_step import selfdrive_step

from openpilot.starpilot.aol.tests.honda_native_fixture import honda_native_pair as honda_native_pair

TRACE = []


class TestHondaCurrentCaller(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    cls.honda_native_origins = cls.enterClassContext(honda_native_pair())

  def test_classic_civic_temporary_eps_reverse_return(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_BOSCH, word=0)

  def test_radarless_civic_temporary_eps_reverse_return(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_2022, word=8)

  def test_prelude_stock_temporary_eps_reverse_return(self):
    self.run_current_caller(candidate=CAR.HONDA_PRELUDE_6G, word=8, hybrid=True)

  def test_nidec_civic_temporary_eps_reverse_return(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC, word=0)

  def test_radarless_alpha_civic_eps_2_with_brake_override(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_2022, word=10, alpha=True, hybrid=True, eps_pedal='brake')

  def test_radarless_alpha_civic_eps_2_with_gas_override(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_2022, word=10, alpha=True, hybrid=True, eps_pedal='gas')

  def test_radarless_alpha_civic_short_eps_before_native_refresh(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_2022, word=10, alpha=True, hybrid=True,
                            eps_pedal='gas', eps_end=82)

  def test_radarless_alpha_repeated_eps_before_native_refresh(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_2022, word=10, alpha=True, hybrid=True,
                            eps_pedal='gas', eps_end=82, eps_repeat=(85, 88))

  def test_radarless_alpha_repeated_eps_with_brake_before_native_refresh(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_2022, word=10, alpha=True, hybrid=True,
                            eps_pedal='brake', eps_end=82, eps_repeat=(85, 88))

  def test_classic_stock_repeated_eps_with_gas_before_native_refresh(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_BOSCH, word=0,
                            eps_pedal='gas', eps_end=82, eps_repeat=(85, 88))

  def test_classic_stock_repeated_eps_with_brake_before_native_refresh(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_BOSCH, word=0,
                            eps_pedal='brake', eps_end=82, eps_repeat=(85, 88))

  def test_nidec_stock_repeated_eps_with_gas_before_native_refresh(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC, word=0,
                            eps_pedal='gas', eps_end=82, eps_repeat=(85, 88))

  def test_nidec_stock_repeated_eps_with_brake_before_native_refresh(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC, word=0,
                            eps_pedal='brake', eps_end=82, eps_repeat=(85, 88))

  def test_classic_stock_brake_held_across_short_eps_recovery(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_BOSCH, word=0,
                            eps_pedal='brake', eps_end=82, eps_brake_end=95)

  def test_alpha_cancel_across_late_host_publication(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_2022, word=10, alpha=True, hybrid=True, host_scenario='cancel_gap')

  def test_alpha_native_brake_precedes_host_and_health(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_2022, word=10, alpha=True, hybrid=True, native_brake_first=1)

  def test_diagnostic_during_recovered_reverse(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_BOSCH, word=0, fault='diagnostic')

  def test_relay_fault_during_recovered_reverse(self):
    self.run_current_caller(candidate=CAR.HONDA_CIVIC_BOSCH, word=0, fault='relay')

  def run_current_caller(self, *, candidate, word, fault=None, alternate_brake=False, alpha=False, speed_mps=12.5,
                         pedal=False, host_scenario=None, serialized=False, eps_pedal=None, hybrid=False, eps_end=95,
                         eps_repeat=None, eps_brake_end=None, native_brake_first: int = 0, diagnostic_from_start=False,
                         driver_turning=None):
    safety = libsafety_py.libsafety
    with (
      OpenpilotPrefix(),
      patch('opendbc.car.honda.interface.disable_ecu', return_value=True),
      # These wait on time.monotonic, which this test holds still
      patch('opendbc.car.honda.interface.log_dtcs'),
      patch.dict(os.environ, {'SIMULATION': '1', 'AOL_REPLAY_RUNTIME': '0', 'FINGERPRINT': '', 'SKIP_FW_QUERY': '', 'DISABLE_FW_CACHE': '1'}),
    ):
      saved = Params()
      for name, value in [
        ('OpenpilotEnabledToggle', True),
        ('AlphaLongitudinalEnabled', alpha),
        ('AlwaysOnLateral', True),
        ('SafeMode', False),
        ('IsOffroad', False),
        ('ControlsReady', False),
        ('IsReleaseBranch', False),
      ]:
        saved.put_bool(name, value, block=True)
      for name, value in [('LKASButtonControl', 9), ('MainCruiseButtonControl', 0), ('PauseAOLOnBrake', 0.0)]:
        saved.put(name, value, block=True)
      fp = gen_empty_fingerprint()
      nidec = bool(candidate.config.flags & HondaFlags.NIDEC)
      pt_bus = 0 if nidec or candidate.config.flags & (HondaFlags.BOSCH_RADARLESS | HondaFlags.BOSCH_CANFD) else 1
      gear_msg = CANDBC(DBC[candidate][Bus.pt]).name_to_msg['GEARBOX_AUTO']
      fp[pt_bus][gear_msg.address] = gear_msg.size
      if hybrid:
        fp[pt_bus][0x184] = 8
      if pedal:
        fp[pt_bus][0x201] = 6
      if alternate_brake:
        fp[pt_bus][0x1BE] = 3
      fw = [
        structs.CarParams.CarFw(ecu=ecu, address=address, subAddress=0 if sub is None else sub, fwVersion=versions[0], brand='honda')
        for (ecu, address, sub), versions in FW_VERSIONS[candidate].items()
      ]
      vin = '0' * 17  # VIN wildcard matching; complete real recorded firmware owns identity.
      rolling_lockout = host_scenario == 'rolling_lockout'
      if rolling_lockout:
        from opendbc.car.honda.values import MODIFIED_EPS_FW
        next(record for record in fw if record.ecu == structs.CarParams.Ecu.eps).fwVersion = MODIFIED_EPS_FW[candidate][0]
      exact, matches = match_fw_to_car(fw, vin, log=False)
      self.assertTrue(exact)
      self.assertEqual(matches, {candidate})
      # Patch acquisition only; production fingerprint/FW matcher/get_car/Card own selection.
      with ExitStack() as io:
        io.enter_context(patch('openpilot.selfdrive.car.card.messaging.recv_one_retry', return_value=SimpleNamespace(can=[1])))
        io.enter_context(patch('openpilot.selfdrive.car.card.can_comm_callbacks', return_value=(lambda *a, **kw: [], lambda *a, **kw: None)))
        io.enter_context(patch('openpilot.selfdrive.car.card.obd_callback', return_value=lambda _: None))
        io.enter_context(patch.object(car_helpers, 'get_vin', return_value=(-1, -1, vin)))
        io.enter_context(patch.object(car_helpers, 'get_present_ecus', return_value=set()))
        io.enter_context(patch.object(car_helpers, 'get_fw_versions_ordered', return_value=fw))
        io.enter_context(patch.object(car_helpers, 'can_fingerprint', return_value=(None, fp)))
        card = Car()
      cp, ci = card.CP, card.CI
      assert card.aol_card_intent is not None
      self.assertEqual(cp.fingerprintSource, structs.CarParams.FingerprintSource.fw)
      self.assertFalse(cp.fuzzyFingerprint)
      self.assertEqual(cp.carVin, vin)
      self.assertEqual([record.to_dict() for record in cp.carFw], [record.to_dict() for record in fw])
      self.assertEqual(cp.carFingerprint, candidate)
      if hybrid:
        self.assertTrue(cp.flags & HondaFlags.HYBRID)
      self.assertEqual((cp.safetyConfigs[0].safetyParam, cp.alternativeExperience), (word, 32))
      self.assertEqual(cp.pcmCruise, not (alpha or pedal))
      self.assertEqual(cp.openpilotLongitudinalControl, nidec or alpha)
      self.assertEqual((ci.CC.CAN.pt, ci.CC.CAN.lkas), (pt_bus, pt_bus if alpha else 0))
      alt_brake = bool(cp.flags & HondaFlags.BOSCH_ALT_BRAKE)
      self.assertEqual(alt_brake, alternate_brake or bool(candidate.config.flags & HondaFlags.BOSCH_ALT_BRAKE))
      with structs.CarParams.from_bytes(saved.get('CarParams')) as published:
        self.assertEqual(published.to_dict(), cp.to_dict())
      sd, controls = SelfdriveD() if serialized else SelfdriveD(CP=cp), Controls()
      self.assertEqual(sd.CP.to_dict(), cp.to_dict())
      self.assertEqual(controls.CP.to_dict(), cp.to_dict())
      stream = HondaCan(ci)
      safety.init_tests()
      safety.set_alternative_experience(32)
      self.assertEqual(safety.set_safety_hooks(cp.safetyConfigs[0].safetyModel.raw, word), 0)
      safety.set_aol_test_heartbeat(False)
      canfd_long = getattr(ci.CS, 'canfd_radar', None) is not None
      pandad = PandadOrder(safety, Path(os.environ['HONDA_NATIVE_LIBRARY']), Path(os.environ['HONDA_PANDAD_BRIDGE']))
      if diagnostic_from_start:
        pandad.reported_diagnostic_mask = 1 << 3
      # Decode the actual controller's on-wire fields; never substitute command flags.
      tx_dbc = ci.CC.packer.dbc
      steer_msg = tx_dbc.name_to_msg['STEERING_CONTROL']
      self.assertIn((steer_msg.address, steer_msg.size), ((0xE4, 5), (0x194, 4)))
      self.assertTrue({'STEER_TORQUE', 'STEER_TORQUE_REQUEST'} <= steer_msg.sigs.keys())
      tx_messages = [('STEERING_CONTROL', 100)]
      if nidec:
        self.assertEqual(tx_dbc.name_to_msg['BRAKE_COMMAND'].address, 0x1FA)
        self.assertEqual(tx_dbc.name_to_msg['ACC_HUD'].address, 0x30C)
        self.assertTrue({'COMPUTER_BRAKE', 'COMPUTER_BRAKE_REQUEST', 'AEB_REQ_1', 'AEB_REQ_2', 'AEB_STATUS'} <= tx_dbc.name_to_msg['BRAKE_COMMAND'].sigs.keys())
        self.assertTrue({'PCM_SPEED', 'PCM_GAS'} <= tx_dbc.name_to_msg['ACC_HUD'].sigs.keys())
        tx_messages += [('BRAKE_COMMAND', 50), ('ACC_HUD', 10)]
      tx_parser = CANParser(tx_dbc.name, tx_messages, ci.CC.CAN.lkas)
      previous, driven, receipt = structs.CarControl(), {}, None
      controls_published, controls_latest, driven_new = {}, {}, {}
      delayed_host = []
      base = time.monotonic_ns() + 100_000_000
      try:
        cycles = 275 if rolling_lockout else 145
        for tick in range(cycles):
          now = base + tick * 10_000_000
          reengage = host_scenario in ('long_reengage', 'paddle') and tick >= 131
          # CAN FD alpha long: the radar is silent and the camera behind the open relay before Set is pressed
          handed_over = canfd_long and tick >= 1
          cancelled = host_scenario in ('cancel', 'cancel_gap') and tick >= 40
          if host_scenario == 'settings_off' and tick == 135:
            from openpilot.starpilot.aol.intent import read_settings
            saved.put_bool('AlwaysOnLateral', False, block=True)
            card.aol_card_intent.settings = read_settings(saved)
            sd.aol_settings = read_settings(saved)
          # SET press/release is the real first ordinary native grant, preceding engaged HB.
          eps_active = 80 <= tick < eps_end or eps_repeat is not None and eps_repeat[0] <= tick < eps_repeat[1]
          locked_out = rolling_lockout and 145 <= tick < 255
          brake_active = ((50 + int(native_brake_first)) <= tick < 55 or
                          eps_pedal == 'brake' and (eps_active or eps_brake_end is not None and 80 <= tick < eps_brake_end))
          # The driver turns the wheel into the stop, from before the brake until it is released
          turning = driver_turning and 45 <= tick < 55
          incoming = stream.frames(
            cruise_button=2 if host_scenario in ('cancel', 'cancel_gap') and tick == 40 else
              3 if tick == 20 or host_scenario in ('long_reengage', 'paddle') and tick == 130 else 0,
            cruise=int(21 <= tick < (50 + int(native_brake_first)) and not cancelled or reengage),
            brake=brake_active,
            eps=(2 if eps_pedal else 6) if eps_active else 3 if locked_out else 0,
            gas=20 if eps_pedal == 'gas' and eps_active else 0,
            steering_torque=1301 if eps_pedal and 80 <= tick < 95 or 145 <= tick < 186 or turning else 0,
            gear=2 if 110 <= tick < 125 else None,
            lkas=0, speed_kph=speed_mps * 3.6,
            omit=((Bus.pt, 'ACC_CONTROL'), (Bus.pt, 'STEERING_CONTROL')) if handed_over else (),
            # Pulled at 40 while engaged. Pulled again at 100, and like the real PCM only cleared after the
            # next engagement: a stage that is merely still selected must not block Set.
            regen_stage=3 if host_scenario == 'paddle' and (40 <= tick < 48 or 100 <= tick < 137) else 0,
          )
          safety.set_timer((now // 1000) & 0xFFFF_FFFF)
          if tick == 110 and fault == 'relay':
            safety.set_relay_malfunction(True)
          if tick >= 110 and fault == 'diagnostic':
            pandad.reported_diagnostic_mask = 1 << 3
          for address, data, bus in incoming:
            self.assertTrue(safety.safety_rx_hook(libsafety_py.make_CANPacket(address, bus, data)), (tick, address, bus))
          safety.safety_tick()
          # Native generic lagging is >=1s; this400ms loss instead exercises
          # the stricter300ms AOL source lifetime with still-valid generic RX.
          self.assertTrue(safety.safety_config_valid())
          self.assertEqual(bool(safety.get_relay_malfunction()), fault == "relay" and tick >= 110)
          pre_host_status = None
          if 21 <= tick <= 29:
            # SET release at21 is the physical grant. Read native status before
            # the next actual100ms pandad request/heartbeat at30, including80ms at29.
            pre_host_status = (int(safety.aol_get_request_mask()), int(safety.aol_get_permission_mask()))
            self.assertEqual(pre_host_status, (0, 0), (tick, pre_host_status))
            self.assertFalse(pandad.heartbeat)
          panda = messaging.new_message('pandaStates', 1, valid=True, logMonoTime=now)
          panda.pandaStates[0].safetyModel = cp.safetyConfigs[0].safetyModel
          panda.pandaStates[0].safetyParam, panda.pandaStates[0].alternativeExperience = word, 32
          panda.pandaStates[0].ignitionLine = True
          if diagnostic_from_start:
            panda.pandaStates[0].faults = ['interruptRateCan2']
          if tick >= 110 and fault in ('relay', 'diagnostic'):
            panda.pandaStates[0].faults = ['relayMalfunction' if fault == 'relay' else 'interruptRateCan2']
          panda.pandaStates[0].controlsAllowed = bool(safety.get_controls_allowed())
          panda.pandaStates[0].safetyRxChecksInvalid = not bool(safety.safety_config_valid())
          previous_event = controls_latest.get('carControl')
          if previous_event is not None:
            self.assertEqual(previous_event.carControl.to_dict(), previous.to_dict())
            self.assertEqual(int(previous_event.logMonoTime), int(((base + (tick - 1) * 10_000_000 + 2000) / 1e9) * 1e9))
            self.assertGreater(now - int(previous_event.logMonoTime), 0)
            self.assertLessEqual(now - int(previous_event.logMonoTime), 150_000_000)
          # No fabricated validity or renewed source stamp at the consumer boundary.
          device = messaging.new_message('deviceState', valid=True, logMonoTime=now)
          device.deviceState.started, device.deviceState.startedMonoTime = True, 500_000_000
          peers = [panda.as_reader(), device.as_reader()]
          if previous_event is not None:
            peers.append(previous_event)
          peers += [driven_new[service] for service in ('onroadEvents', 'aolAxisState', 'selfdriveState') if service in driven_new]
          if receipt is not None:
            peers.append(receipt.as_reader())
          card.sm.update_msgs((now + 1000) / 1e9, peers)
          if previous_event is not None:
            self.assertEqual(card.sm.logMonoTime['carControl'], previous_event.logMonoTime)
            self.assertEqual(card.sm.valid['carControl'], previous_event.valid)
          published = {}
          real_new = messaging.new_message

          def stamped(service, size=None, _new=real_new, _now=now, **kwargs):
            kwargs.setdefault('logMonoTime', _now)
            return _new(service, size, **kwargs)

          controller_frame_before = ci.CC.frame
          with (
            patch.object(card.sm, 'update'),
            patch('openpilot.selfdrive.car.card.messaging.drain_sock_raw', return_value=[b'can']),
            patch('openpilot.selfdrive.car.card.can_capnp_to_list', return_value=[(now, incoming)]),
            patch('openpilot.selfdrive.car.card.REPLAY', False),
            patch('openpilot.selfdrive.car.card.time.monotonic_ns', return_value=now + 2000),
            patch('openpilot.selfdrive.car.card.time.monotonic', return_value=(now + 2000) / 1e9),
            patch('openpilot.selfdrive.car.card.time.clock_gettime_ns', return_value=now + 2000),
            patch('openpilot.selfdrive.car.card.messaging.new_message', side_effect=stamped),
            patch.object(
              card.pm,
              'send',
              side_effect=lambda service, msg, _published=published: _published.update(
                {service: messaging.log_from_bytes(msg) if isinstance(msg, bytes) else msg.as_reader()}
              ),
            ),
          ):
            card.step()
          controller_frame_after = ci.CC.frame
          self.assertIn(controller_frame_after - controller_frame_before, (0, 1))
          cs = published['carState'].carState
          pt_parser = ci.can_parsers[Bus.pt]
          eps_state = next(state for state in pt_parser.message_states.values() if state.name == 'STEER_STATUS')
          parser_observation = {
            'frequency': eps_state.frequency,
            'timeout_threshold': eps_state.timeout_threshold,
            'last_seen': eps_state.timestamps[-1],
            'now': now,
            'elapsed': now - eps_state.timestamps[-1],
            'invalid_count': pt_parser.can_invalid_cnt,
          }
          self.assertTrue(cs.canValid, (tick, parser_observation))
          self.assertFalse(cs.canTimeout)
          self.assertAlmostEqual(cs.vEgoRaw, speed_mps, places=5)
          self.assertFalse(cs.standstill or cs.seatbeltUnlatched)
          self.assertFalse(cs.steerFaultPermanent)
          self.assertEqual(cs.steerFaultTemporary, eps_active or locked_out)
          self.assertEqual(cs.gearShifter, structs.CarState.GearShifter.reverse if 110 <= tick < 125 else structs.CarState.GearShifter.drive)
          self.assertEqual(cs.brakePressed, brake_active)
          if canfd_long:
            self.assertEqual(cs.cruiseState.available, ci.CS.canfd_radar.handover_complete)
          self.assertTrue(cs.cruiseState.available or canfd_long and tick < 15)
          self.assertEqual(cs.cruiseState.enabled, 21 <= tick < (50 + int(native_brake_first)) and not cancelled or reengage)
          intent = decode_intent(published['aolIntentWire'].aolIntentWire)
          assert intent is not None
          # Initial receipt is unavailable until actual negotiator completes its zero acknowledgment.
          absent = messaging.new_message('aolSafetyWire', 0, valid=False, logMonoTime=now)
          current_receipt = receipt if receipt is not None else absent
          early_order = None
          if native_brake_first and tick == 50:
            def native_brake_edge(turning=turning):
              physical = stream.frames(cruise=1, brake=True, speed_kph=speed_mps * 3.6,
                                       steering_torque=1301 if turning else 0)
              for address, payload, bus in physical:
                self.assertTrue(safety.safety_rx_hook(libsafety_py.make_CANPacket(address, bus, payload)))
              self.assertFalse(safety.get_controls_allowed())
            receipt, early_order = pandad.step(driven, published, now, after_health_read=native_brake_edge)
            current_receipt = receipt
          if host_scenario == 'cancel_gap' and 40 <= tick <= 42:
            delayed_host.append(published)
            driven_new = {}
          else:
            driven_new = selfdrive_step(
              sd, published, current_receipt, controls_published, cp, safety, now, calibration='calibrated',
              queued=tuple(delayed_host), panda_health=panda.as_reader() if early_order is not None else None,
              driver_lockout=host_scenario == 'driver_lockout' and tick >= 135,
              driver_monitoring_valid=not (host_scenario == 'driver_lockout' and tick >= 140))
            delayed_host.clear()
          retained = dict(driven)
          driven.update(driven_new)
          for service, event in retained.items():
            if service not in driven_new:
              self.assertIs(driven[service], event)
              self.assertLessEqual(int(event.logMonoTime), now)
          # Held producer snapshots are only for native observation. Simulated
          # receivers get each actual new publication once, never a restamp.
          order = early_order
          if tick % 10 == 0 and early_order is None:
            receipt, order = pandad.step(driven, published, now)
          feed(controls, now, tick, enabled=sd.enabled, active=sd.active)
          plan = messaging.new_message('longitudinalPlan', valid=True, logMonoTime=now)
          plan.longitudinalPlan.aTarget = 0.5
          controls_peers = [published['carState'], published['carOutput'], plan.as_reader()]
          controls_peers += [driven_new[service] for service in ('selfdriveState', 'onroadEvents', 'aolAxisState') if service in driven_new]
          if tick % 5 == 0:
            # Same perception scaffold, modest 0.001/m curvature (0.156m/s² at12.5m/s).
            # Production Controls derives torque; no actuator or native state is injected.
            perception = messaging.new_message('modelV2', valid=True, logMonoTime=now)
            perception.modelV2 = controls.sm['modelV2'].as_builder()
            perception.modelV2.action.desiredCurvature = 0.001
            controls_peers.append(perception.as_reader())
          if receipt is not None:
            controls_peers.append(receipt.as_reader())
          controls.sm.update_msgs((now + 1000) / 1e9, controls_peers)
          controls_published = {}

          def capture_control(service, message, _output=controls_published):
            wire = message if isinstance(message, bytes) else message.to_bytes()
            _output[service] = messaging.log_from_bytes(wire)

          with (
            patch('openpilot.selfdrive.controls.controlsd.time.monotonic_ns', return_value=now + 2000),
            patch('openpilot.cereal.messaging.time.monotonic', return_value=(now + 2000) / 1e9),
            patch.object(controls.pm, 'send', side_effect=capture_control),
          ):
            computed, lateral_log = controls.state_control()
            controls.publish(computed, lateral_log)
          retained_controls = dict(controls_latest)
          controls_latest.update(controls_published)
          for service, event in retained_controls.items():
            if service not in controls_published:
              self.assertIs(controls_latest[service], event)
              self.assertLessEqual(int(event.logMonoTime), now)
          control_event = controls_published['carControl']
          command = control_event.carControl
          self.assertEqual(control_event.valid, cs.canValid)
          self.assertEqual(int(control_event.logMonoTime), int(((now + 2000) / 1e9) * 1e9))
          self.assertEqual(command.to_dict(), computed.to_dict())
          outgoing = can_capnp_to_list([published['sendcan'].as_builder().to_bytes()], msgtype='sendcan')[0][1] if 'sendcan' in published else []
          cached_invalid = previous_event is not None and not previous_event.valid
          if cached_invalid:
            self.assertFalse(card.sm.valid['carControl'])
            self.assertTrue(card.sm.all_alive(['carControl']))
            self.assertEqual(card.sm.logMonoTime['carControl'], previous_event.logMonoTime)
            self.assertFalse(outgoing)
            self.assertNotIn('sendcan', published)
          assert card.aol_transport_feedback is not None
          row = {
            'tick': tick,
            'heartbeat': pandad.heartbeat,
            'native_order': order,
            'controls': bool(safety.get_controls_allowed()),
            'request': int(safety.aol_get_request_mask()),
            'permission': int(safety.aol_get_permission_mask()),
            'intent': intent.allowedLatch,
            'stored_latch': card.aol_card_intent.allowed_latch,
            'latch_clear_reason': card.aol_card_intent.latch_clear_reason,
            'transport_failed': card.aol_transport_feedback.failed,
            'axis': require_value(published.get('aolAxisState')).to_dict() if 'aolAxisState' in published else None,
            'previous_events': [(str(e.name), e.immediateDisable, e.softDisable, e.userDisable) for e in card.sm['onroadEvents']],
            'armed': intent.lateralArmed,
            'standard_enabled': sd.enabled,
            'lat': command.latActive,
            'long': command.longActive,
            'previous': previous.to_dict(),
            'parsed_state': cs.to_dict(),
            'frames': [(a, d.hex(), b) for a, d, b in outgoing],
            'TX': [],
          }
          row['pre_host_status'] = pre_host_status
          row['parser_observation'] = parser_observation
          TRACE.append(row)
          tx_parser.update([(now, outgoing)])
          for address, data, bus in outgoing:
            accepted = bool(safety.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, data)))
            tx = {'address': address, 'bus': bus, 'accepted': accepted, 'bytes': data.hex()}
            if address == steer_msg.address and bus == ci.CC.CAN.lkas:
              tx.update(torque=int(tx_parser.vl['STEERING_CONTROL']['STEER_TORQUE']), request=bool(tx_parser.vl['STEERING_CONTROL']['STEER_TORQUE_REQUEST']))
              if not accepted:
                self.assertTrue(tick in (80, 110) or fault == "relay" and tick >= 110, row)
                self.assertFalse(command.latActive, row)
                if tick in (80, 110):
                  self.assertTrue(previous.latActive, row)
                self.assertFalse(row['permission'] & 1, row)
              if not previous.latActive:
                self.assertEqual((tx['torque'], tx['request']), (0, False), row)
            else:
              withdrawn_tick = 40 if host_scenario in ('cancel', 'cancel_gap', 'paddle') else 50
              if (alpha and address in (0x1DF, 0x1C8) or pedal and address == 0x200) and tick == withdrawn_tick:
                # Card applies the prior Controls envelope. Cancel or brake has
                # already revoked LONG; the native hook must reject this
                # in-flight positive command before the new envelope arrives.
                if pedal and candidate == CAR.HONDA_ODYSSEY and cs.brakePressed:
                  # Odyssey zeros the pedal on the brake edge. Check that neutral
                  # frame, then replay a positive pedal command against the veto.
                  from opendbc.car.honda.nidec_interceptor import create_command
                  self.assertEqual(data, create_command(ci.CC.packer, 0., data[4])[1], row)
                  self.assertTrue(accepted, row)
                  positive = create_command(ci.CC.packer, .1, data[4])[1]
                  accepted = safety.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, positive))
                self.assertFalse(accepted, row)
                self.assertTrue(previous.longActive, row)
                # panda does not read the paddle: there it is the withdrawn request that revokes LONG
                self.assertFalse(command.longActive or row['permission'] & 2, row)
                self.assertTrue(not row['controls'] or host_scenario == 'paddle', row)
              else:
                self.assertTrue(accepted or fault == "relay" and tick >= 110, row)
              if alpha and address == 0x1DF and tick >= 52 and not reengage:
                gas = int.from_bytes(data[:2], 'big', signed=True)
                accel = (data[3] << 3) | (data[4] >> 5)
                accel = accel - 0x800 if accel & 0x400 else accel
                self.assertEqual((gas, accel), (-30000, 0), row)
              if alpha and address == 0x1C8 and tick >= 52 and not reengage:
                self.assertEqual(int.from_bytes(data[:2], 'big') >> 4, 0, row)
            row['TX'].append(tx)
          row['events'] = [str(e.name) for e in driven['onroadEvents'].onroadEvents]
          row['fault_reason'] = str(driven['aolAxisState'].aolAxisState.faultReason)
          if tick in (45, 79, 105) or tick == 135 and fault != "relay" and host_scenario not in ("driver_lockout", "settings_off"):
            self.assertTrue(command.latActive, row)
            self.assertTrue(any(t.get('accepted') and t.get('request') and t.get('torque') for t in row['TX']), row)
            self.assertTrue(intent.allowedLatch, row)
          if eps_pedal and tick >= 82 and eps_active:
            self.assertTrue(cs.steerFaultTemporary and cs.steeringPressed, row)
            self.assertTrue(cs.brakePressed if eps_pedal == 'brake' else cs.gasPressed, row)
            self.assertTrue(card.aol_card_intent.allowed_latch, row)
            self.assertFalse(command.latActive or command.longActive or row['permission'] & 1, row)
          if tick == 90 and eps_end == 95 or tick == 120 and fault != "relay":
            self.assertTrue(card.aol_card_intent.allowed_latch, row)
            self.assertTrue(intent.lateralArmed, row)
            self.assertFalse(command.latActive or command.longActive, row)
            self.assertFalse(row['permission'] & 1, row)
          if eps_end == 82 and 82 <= tick < 90:
            self.assertEqual(cs.steerFaultTemporary, eps_active, row)
            self.assertTrue(intent.allowedLatch, row)
            self.assertFalse(command.latActive or command.longActive, row)
          if eps_end == 82 and tick == 95:
            self.assertTrue(intent.allowedLatch and command.latActive, row)
          if tick < 20:
            self.assertFalse(intent.allowedLatch or command.latActive or command.longActive, row)
          if host_scenario == "driver_lockout" and 135 <= tick < 140:
            # Current shared policy retains an already active, source-bound LAT
            # owner during fresh DM lockout, with LONG inhibited.
            self.assertTrue(sd.sm['driverMonitoringState'].lockout, row)
            self.assertTrue(sd.aol_availability_long_inhibit, row)
            self.assertTrue(command.latActive and row['permission'] & 1, row)
            self.assertFalse(command.longActive or row['permission'] & 2, row)
          withdraw = host_scenario == "settings_off" and tick >= 137 or host_scenario == "driver_lockout" and tick >= 142
          if withdraw:
            self.assertFalse(command.latActive or command.longActive, row)
            if tick == 144:
              if host_scenario == "settings_off":
                self.assertFalse(row["permission"] & 3, row)
              else:
                # A short availability pause retains the native LAT owner.
                # Host commands still withdraw, including the actual CAN TX.
                self.assertEqual(row["fault_reason"], "availabilityPause", row)
                self.assertEqual(row["permission"], 1, row)
                steer = [tx for tx in row['TX'] if 'torque' in tx]
                self.assertTrue(steer, row)
                self.assertTrue(all(tx['accepted'] and tx['torque'] == 0 and not tx['request'] for tx in steer), row)
          if host_scenario == 'paddle' and tick in (38, 39):
            self.assertTrue(command.latActive and command.longActive, row)
          if host_scenario == 'paddle' and 40 <= tick < 50:
            # The pull ends longitudinal at once, without the brake, Cancel or the PCM; steering never drops out
            self.assertEqual(cs.regenBraking, True, row)
            self.assertFalse(command.longActive or sd.enabled, row)
            self.assertTrue(command.latActive and row['permission'] & 1, row)
            self.assertNotIn('controlsMismatch', row['events'], row)
          if host_scenario in ("long_reengage", "paddle") and tick == 135:
            self.assertTrue(command.latActive, row)
            self.assertFalse(command.longActive or row["permission"] & 2, row)
          if host_scenario in ("long_reengage", "paddle") and tick == 144:
            self.assertTrue(command.latActive and command.longActive, row)
            self.assertEqual(row["permission"], 3, row)
          if host_scenario == 'cancel_gap' and tick >= 40:
            self.assertEqual(intent.allowedLatch, not 110 <= tick < 125, row)
            self.assertFalse(command.longActive, row)
            if tick == 43:
              self.assertFalse(previous.latActive or previous.longActive, row)
            if tick >= 44:
              self.assertNotIn('controlsMismatch', row['events'], row)
          if native_brake_first and tick == 50:
            self.assertTrue(receipt is not None and early_order is not None, row)
            self.assertTrue(intent.allowedLatch and command.latActive, row)
            self.assertFalse(command.longActive, row)
            self.assertNotIn('controlsMismatch', row['events'], row)
          if driver_turning is not None and 48 <= tick < 55:
            # Braking in a turn ends longitudinal at once, even when panda reads the pedal first; steering never drops out
            self.assertEqual(cs.steeringPressed, driver_turning, row)
            self.assertEqual(command.longActive, tick < 50, row)
            self.assertTrue(command.latActive and intent.allowedLatch, row)
            self.assertNotIn('controlsMismatch', row['events'], row)
          if cancelled and tick >= 42:
            self.assertTrue(card.aol_card_intent.allowed_latch and intent.lateralArmed, row)
            self.assertFalse(command.longActive or row['permission'] & 2, row)
            if (tick < 80 or 105 <= tick < 110 or tick >= 135) and not (host_scenario == 'cancel_gap' and 42 <= tick <= 43):
              self.assertTrue(command.latActive and row['permission'] & 1, row)
            if (95 <= tick < 105 or 125 <= tick < 135) and not row['permission'] & 1:
              self.assertFalse(command.latActive, row)
          if tick >= 55 and not reengage:
            self.assertFalse(command.longActive, row)
          if fault == 'relay' and tick >= 120:
            self.assertFalse(card.aol_card_intent.allowed_latch or intent.lateralArmed, row)
            self.assertFalse(command.latActive or command.longActive or row['permission'] & 1, row)
          if locked_out and tick > 145:
            self.assertTrue(cs.steerFaultTemporary and intent.allowedLatch, row)
            self.assertFalse(command.latActive, row)
            self.assertTrue(any(tx.get('torque') == 0 and not tx['request'] and tx['accepted'] for tx in row['TX']), row)
          if rolling_lockout and tick == cycles - 1:
            self.assertTrue(intent.allowedLatch and command.latActive and row['permission'] & 1, row)
            self.assertTrue(any(tx.get('request') and tx['torque'] and tx['accepted'] for tx in row['TX']), row)
          previous = command
        TRACE.append(
          {
            'completed': True,
            'candidate': str(candidate),
            'word': word,
            'pcmCruise': cp.pcmCruise,
            'opLong': cp.openpilotLongitudinalControl,
            'scenario': 'temporary_eps_and_reverse_return',
            'cycles': cycles,
          }
        )
      finally:
        pandad.close()
        card.vehicle_startup.close()
