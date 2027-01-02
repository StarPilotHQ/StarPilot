"""Actual automatic Subaru factory/parser/Card/SD/Controls/native/CPP negotiation."""

import json
import time
from unittest.mock import patch
import pytest
from opendbc.can import CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.subaru.values import CAR, DBC, FROGGER_ANGLE_SIBLINGS
from opendbc.car.subaru.fingerprints import FW_VERSIONS
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.cereal import log, messaging
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.controls.controlsd import Controls
from openpilot.selfdrive.pandad import can_capnp_to_list
from openpilot.starpilot.aol.wire import decode_intent
from openpilot.starpilot.car.subaru.tests.caller_helpers import actual_factory, firmware_records, CompleteCan, feed_perception_only
from openpilot.starpilot.car.subaru.tests.selfdrive_step import selfdrive_step
from openpilot.starpilot.car.subaru.tests.pandad_order import PandadOrder

from openpilot.starpilot.car.subaru.tests.native_fixture import subaru_native_pair as subaru_native_pair


@pytest.mark.parametrize('candidate', [CAR.SUBARU_ASCENT_2023, CAR.SUBARU_LEGACY_2025, CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_IMPREZA_2025,
                                       CAR.SUBARU_FORESTER, CAR.SUBARU_OUTBACK])
def test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(candidate, subaru_native_pair, tmp_path, aol=True, manual=False, stop_resume=False,
                                                                      hard_stop_native_first=False, main_only=False, preferences=None, firmware=None,
                                                                      manual_ratio=None, camera_hud=False, manual_phase=0,
                                                                      paddle_gear_delay=0, paddle_eps=0, eps_delay=1, eps_lag=None,
                                                                      exit_gear=0, exit_duration=7, exit_tick=220, ratio_handoff=False,
                                                                      deadline_gap=False, fixed_angle_handoff=False, host_first_stop=False,
                                                                      source_outage=False, vm_angle_handoff=0, crawl=False, eps_brake_join=False,
                                                                      high_angle_guard=False, main_on_brake=False, guard_brake_release=False,
                                                                      stopped_feedback_gap=False, rearm_on_brake=0, main_during_eps=False,
                                                                      angle_continuation=0, stopped_source_gap=False, paused_eps=0,
                                                                      eps_clear_join=0, eps_clear_axis_first=False, stop_creep_eps=0, cold_stop=False,
                                                                      crank=None):
  angle_handoff = fixed_angle_handoff or vm_angle_handoff
  paddle_eps_start = 185 + eps_delay if paddle_eps == 4 else 165 + paddle_eps
  paddle_eps_end = {1: 233, 2: 317, 3: 176, 4: 225}.get(paddle_eps, 0)
  fw = firmware_records(candidate, FW_VERSIONS, 'subaru') if firmware is None else firmware
  rows = []
  if candidate == CAR.SUBARU_IMPREZA_2025 and firmware is None:
    from opendbc.car.subaru.tests.test_supported_firmware import recorded_impreza_firmware
    fw = recorded_impreza_firmware()
  fingerprint = gen_empty_fingerprint()
  if camera_hud:
    fingerprint[2][0x3C4] = 8
  with actual_factory(candidate, fingerprint, fw, '0' * 17, manual=manual, aol=aol, preferences=preferences) as (card, params, matches):
    cp = card.CP
    ci = card.CI
    safety = libsafety_py.libsafety
    assert cp.pcmCruise and not cp.openpilotLongitudinalControl and not cp.alphaLongitudinalAvailable
    assert cp.alternativeExperience == (32 if aol else 0) and not cp.dashcamOnly
    if candidate == CAR.SUBARU_IMPREZA_2020:
      prefs = preferences or {}
      expected_word = (4096 if aol else 0) | (512 if prefs.get('SubaruRedneckCruise') else 0) | (8 if prefs.get('SubaruSNG') else 0)
      assert cp.safetyConfigs[0].safetyParam == expected_word
      assert cp.autoResumeSng == bool(prefs.get('SubaruSNG'))
    if rearm_on_brake:
      params.put_bool('PauseLateralOnSignal', True, block=True)
      params.put('PauseLateralSpeed', 100., block=True)
      params.put('LateralResumeDelay', 0., block=True)
    sd, controls = SelfdriveD(CP=cp), Controls()
    stream = CompleteCan(ci)
    safety.init_tests()
    safety.set_alternative_experience(cp.alternativeExperience)
    assert safety.set_safety_hooks(cp.safetyConfigs[0].safetyModel.raw, cp.safetyConfigs[0].safetyParam) == 0
    safety.set_aol_test_heartbeat(False)
    library, bridge = subaru_native_pair
    pandad = PandadOrder(safety, library, bridge)
    previous_controls = {}
    latest_controls = {}
    driven = {}
    driven_new = {}
    receipt = None
    steering_name = 'ES_LKAS_ANGLE' if cp.steerControlType == structs.CarParams.SteerControlType.angle else 'ES_LKAS'
    steering_address = ci.CC.packer.dbc.name_to_msg[steering_name].address
    steering_bus = 0
    decoder = CANParser(DBC[candidate][Bus.pt], [(steering_name, 0)], steering_bus)
    dash_decoder = CANParser(DBC[candidate][Bus.pt], [('ES_LKAS_State', 0)], 0)
    dash_emissions = 0
    active_emissions = []
    base = time.monotonic_ns() + 100_000_000
    try:
      published = {}
      ticks = (list(range(30)) + list(range(30, 50)) * 16 + list(range(50, 460))
               if main_during_eps else list(range(125)) + list(range(125, 135)) * (11 if crank else 30) + list(range(135, 460))
               if hard_stop_native_first or stop_creep_eps else list(range(70)) + list(range(70, 90)) * 16 + list(range(90, 460))
               if angle_continuation else list(range(151)) + list(range(151, 185)) * 54 + list(range(185, 460))
               if manual_phase == 1 else list(range(150)) + list(range(150, 185)) * 16 + list(range(185, 460))
               if manual_ratio == 137 and not manual_phase else range(460))
      gap_tick = 75 if main_only else 210
      last_card_published = {}
      pending_host_can = []
      pending_eps_event = None
      for elapsed, tick in enumerate(ticks):
        now = base + elapsed * 10_000_000 + (22_504_479 if deadline_gap and elapsed >= gap_tick else 0)
        if paddle_eps == 4 and tick >= paddle_eps_start:
          now += 1_000_000  # Include 1 ms of source jitter after Drive.
        if eps_clear_join and tick >= 102:
          now -= 1_300_000  # Recorded recovery arrives 8.7 ms after its previous CS.
        if stopped_feedback_gap and elapsed >= 131:
          now += 3_919_864
        cruise = not main_only and (30 <= tick < 110 or tick >= 410)
        if eps_clear_join and not main_only:
          cruise = 30 <= tick < 80 or tick >= 410
        brake = ((stopped_feedback_gap or stopped_source_gap) and 125 <= tick < 135 or 90 <= tick < 110 or eps_brake_join and 225 <= tick < 270 or
                 main_on_brake and 30 <= tick < 55 or guard_brake_release and 225 <= tick < 245 or
                 rearm_on_brake and 345 <= tick < 365)
        brake = bool(brake or angle_continuation and 70 <= tick < 90)
        if eps_clear_join and 90 <= tick < 145:
          brake = eps_clear_join in (5, 6) and 95 <= tick < 102
        reverse = 150 + manual_phase <= tick < 185
        exit_transition = exit_gear and exit_tick <= tick < exit_tick + exit_duration
        gear = exit_gear if exit_transition else manual_ratio if reverse and manual_ratio is not None else 3 if reverse else 121
        if ratio_handoff and (exit_tick - 5 <= tick < exit_tick or exit_tick + exit_duration <= tick < exit_tick + exit_duration + 6):
          gear = 161
        temporary = not (exit_gear or paddle_eps) and not guard_brake_release and 225 <= tick < 260
        main = (paddle_eps or exit_tick >= 310 and exit_gear or not 310 <= tick < 350) and (tick >= 30 or not main_only)
        if paddle_eps:
          temporary |= paddle_eps_start <= tick < paddle_eps_end
          brake |= paddle_eps == 2 and 155 <= tick < paddle_eps_end + 5
        stopped = stop_resume and (125 <= tick < 135 if hard_stop_native_first or host_first_stop or stop_creep_eps else 185 <= tick < 195)
        if crank and stopped:
          brake = not (crank == 'release' and elapsed == 187)
          if crank == 'main_off' and elapsed >= 185:
            main = False
        if stopped_source_gap == 2 and stopped:
          brake = elapsed < 130
        if stop_creep_eps:
          stopped = tick < 135 and (cold_stop or tick >= 125)
          brake = bool(stopped and tick < 129)
          first_resume = False
        first_resume = 145 <= tick < 150 if hard_stop_native_first or host_first_stop else 125 <= tick < 145
        if paused_eps or eps_clear_join or stop_creep_eps:
          first_resume = False  # Blinker debounce overlaps the later reverse pause.
        source_missing = bool(source_outage and 75 <= tick < 81)
        if paused_eps:
          brake = bool(paused_eps in (1, 3, 5, 6) and 90 <= tick < 115 or not 90 <= tick < 115 and brake)
          stopped = bool(paused_eps in (1, 3) and 90 <= tick < 115 or stopped)
          temporary = bool(paused_eps in (3, 4, 6) and 95 <= tick < 111 or temporary)

        values = {
          'Throttle': {'Throttle_Pedal': 100 if source_outage and 60 <= tick < 90 or paddle_eps == 1 and 155 <= tick < paddle_eps_end + 3 else 0},
          'Steering_Torque': {'Steer_Warning': int(temporary),
                             'Steer_Torque_Sensor': (250 if 70 <= tick < 76 else
                                                     80 if vm_angle_handoff and 76 <= tick < 90 else
                                                     143 if 76 <= tick < 90 else 0) if angle_handoff else 94 if eps_brake_join and 235 <= tick < 237 else 0},
          'Steering_2': {'Steering_Angle': (vm_angle_handoff * (5.65 if tick < 78 else 5.60) if vm_angle_handoff else
                                          (5.65 if tick < 78 else 5.61) if fixed_angle_handoff else 0)},
          'Wheel_Speeds': dict.fromkeys(('FL', 'FR', 'RL', 'RR'),
                                       0 if stopped else 98.2 if vm_angle_handoff else 121.5 if fixed_angle_handoff else 7.2 if crawl else 54),
          'Brake_Status': {'Brake': int(brake)},
          'CruiseControl': {'Cruise_On': int(main), 'Cruise_Activated': int(cruise)},
          'ES_Status': {'Cruise_Activated': int(cruise)},
          'ES_DashStatus': {'Cruise_On': int(main), 'Cruise_Set_Speed': 100},
          'Transmission': {'Gear': gear},
        }
        if ratio_handoff:
          values['Wheel_Speeds'] = dict.fromkeys(('FL', 'FR', 'RL', 'RR'), 63.4)
        if rearm_on_brake in (1, 2):
          values['Dashlights'] = {'LEFT_BLINKER': int(rearm_on_brake == 1 and 340 <= tick < 355),
                                 'RIGHT_BLINKER': int(rearm_on_brake == 2 and 340 <= tick < 355)}
        if main_during_eps:
          values['Brake_Pedal'] = {'Speed': 8}
          values['Brake_Pressure_L_R'] = {'Steering_Angle': 101 if 20 <= tick < 50 else 0}
          if 20 <= tick < 50:
            values['Steering_Torque'].update(Steering_Angle=100, Steer_Torque_Sensor=59)
            values['Wheel_Speeds'] = dict.fromkeys(('FL', 'FR', 'RL', 'RR'), 8)
        if high_angle_guard:
          values['Brake_Pedal'] = {'Speed': 8}
          values['Brake_Pressure_L_R'] = {'Steering_Angle': 101 if 110 <= tick < 120 else 83 if 120 <= tick < 125 else 0}
          if 110 <= tick < 125:
            values['Steering_Torque'].update(Steering_Angle=100, Steer_Torque_Sensor=59)
            values['Wheel_Speeds'] = dict.fromkeys(('FL', 'FR', 'RL', 'RR'), 8)
        if main_on_brake and 30 <= tick < 60:
          values['Steering_Torque'].update(Steering_Angle=33, Steer_Torque_Sensor=106)
          values['Wheel_Speeds'] = dict.fromkeys(('FL', 'FR', 'RL', 'RR'), 8)
        if guard_brake_release:
          values['Brake_Pedal'] = {'Speed': 8}
          values['Brake_Pressure_L_R'] = {'Steering_Angle': 101 if 225 <= tick < 260 else 0}
          if 225 <= tick < 260:
            values['Steering_Torque'].update(Steering_Angle=100, Steer_Torque_Sensor=94)
            values['Wheel_Speeds'] = dict.fromkeys(('FL', 'FR', 'RL', 'RR'), 8)
        if vm_angle_handoff and tick >= 90:
          values['Steering_2']['Steering_Angle'] = ci.CC.apply_angle_last
        if angle_continuation:
          angle = ci.CC.apply_angle_last
          if reverse:
            angle -= min(abs(angle), 3.) * (1 if angle > 0 else -1)
          values['Steering_2']['Steering_Angle'] = angle
          values['Wheel_Speeds'] = dict.fromkeys(('FL', 'FR', 'RL', 'RR'), 17.28)
        if paused_eps:
          values['Dashlights'] = {'LEFT_BLINKER': int(90 <= tick < 115)}
          values['Wheel_Speeds'] = dict.fromkeys(('FL', 'FR', 'RL', 'RR'), 0 if stopped else 14.4)
          values['Brake_Pedal'] = {'Speed': 0 if stopped else 2.4 if paused_eps in (5, 6) else 14.4}
          if paused_eps in (5, 6):
            values['Wheel_Speeds'] = dict.fromkeys(('FL', 'FR', 'RL', 'RR'), 2.4)
          values['Steering_Torque']['Steer_Torque_Sensor'] = 119 if 90 <= tick <= 100 else 80 if 101 <= tick < 111 else 0
          if paused_eps in (5, 6):
            values['Steering_Torque']['Steer_Torque_Sensor'] = 119 if 104 <= tick < 106 else 70
          if paused_eps in (1, 2, 5):
            values['Brake_Pressure_L_R'] = {'Steering_Angle': 101 if 95 <= tick < 111 else 0}
        if eps_clear_join:
          values['Throttle']['Throttle_Pedal'] = 100 if eps_clear_join in (2, 4) and 90 <= tick < 145 else 0
          values['Dashlights'] = {'LEFT_BLINKER': int(90 <= tick < 101)}
          values['Brake_Pedal'] = {'Speed': 14.4}
          values['Wheel_Speeds'] = dict.fromkeys(('FL', 'FR', 'RL', 'RR'), 14.4)
          values['Steering_Torque']['Steer_Torque_Sensor'] = 119 if 90 <= tick < 96 else 59
          if eps_clear_join in (1, 2, 5):
            values['Brake_Pressure_L_R'] = {'Steering_Angle': 101 if 95 <= tick < 102 else 0}
          else:
            values['Steering_Torque']['Steer_Warning'] = int(95 <= tick < 102 or temporary)
        if stop_creep_eps:
          values['Dashlights'] = {'LEFT_BLINKER': 0, 'RIGHT_BLINKER': 0}
          values['Brake_Pedal'] = {'Speed': 0 if stopped else .171 if 135 <= tick < 137 else .356 if 137 <= tick < 148 else 14.4}
          values['Wheel_Speeds'] = dict.fromkeys(('FL', 'FR', 'RL', 'RR'), values['Brake_Pedal']['Speed'])
          values['Steering_Torque']['Steer_Torque_Sensor'] = -121 if 125 <= tick < 137 else -118 if 137 <= tick < 148 else 0
          if stop_creep_eps == 1:
            values['Brake_Pressure_L_R'] = {'Steering_Angle': 101 if 125 <= tick < 148 else 0}
          else:
            values['Steering_Torque']['Steer_Warning'] = int(137 <= tick < 148 or temporary)
        if camera_hud and candidate in FROGGER_ANGLE_SIBLINGS:
          values['ES_LKAS_Alert'] = {'LKAS_Alert': 25, 'LKAS_HUD_Lights': 0}
        if paddle_eps == 4 and (tick == paddle_eps_end - 1 or eps_lag == 'gas' and tick == paddle_eps_start):
          values['Throttle']['Throttle_Pedal'] = 100
        omit = ()
        # Drop a parser-only source. Required Panda RX, leases and counters stay live.
        dropped_poll = crank in ('gap', 'expired')
        invalid_start = 181 if dropped_poll else 184
        restore = 207 if crank == 'long' else 190 if dropped_poll else 186
        if crank and invalid_start - 24 <= elapsed < restore:
          omit = ((Bus.pt, 'Brake_Pressure_L_R'),)
        incoming = stream.frames(values, tick=tick, omit=omit)
        if source_outage:
          pending_host_can.append((now, incoming))
        safety.set_timer((now // 1000) & 0xFFFFFFFF)
        panda_gear_ahead = bool(paddle_gear_delay and elapsed == 150 + manual_phase - paddle_gear_delay)
        for addr, data, bus in incoming:
          if panda_gear_ahead and addr == 0x48 and bus == 0:
            raw = bytearray(data)
            assert manual_ratio is not None
            raw[3] = manual_ratio
            raw[0] = (0x48 + sum(raw[1:])) & 255
            data = bytes(raw)
          safety.safety_rx_hook(libsafety_py.make_CANPacket(addr, bus, data))
        safety.safety_tick()
        if crank == 'missing_main' and elapsed == 185:
          incoming = [frame for frame in incoming if frame[0] != 0x240]
        hard_stop_receipt = (hard_stop_native_first or host_first_stop) and elapsed == 125
        paddle_native_receipt = bool(manual_phase and not (exit_gear and exit_tick < 185) and
                                     elapsed == 150 + manual_phase - paddle_gear_delay)
        if hard_stop_receipt or paddle_native_receipt:
          # Native zero wheels and its USB poll precede the host's stopped CarState.
          receipt, hard_order = pandad.step(driven, published, now)
          assert hard_order['before'][:2] == (1, 0), hard_order
        panda = messaging.new_message('pandaStates', 1, valid=True, logMonoTime=now)
        panda.pandaStates[0].safetyModel = cp.safetyConfigs[0].safetyModel
        panda.pandaStates[0].safetyParam = cp.safetyConfigs[0].safetyParam
        panda.pandaStates[0].alternativeExperience = cp.alternativeExperience
        panda.pandaStates[0].ignitionLine = True
        panda.pandaStates[0].controlsAllowed = bool(safety.get_controls_allowed())
        panda.pandaStates[0].safetyRxChecksInvalid = not bool(safety.safety_config_valid())
        device = messaging.new_message('deviceState', valid=True, logMonoTime=now)
        device.deviceState.started = True
        device.deviceState.startedMonoTime = 500_000_000
        peers = [device.as_reader()]
        if tick % 10 == 0:
          peers.append(panda.as_reader())
        if 'carControl' in latest_controls:
          peers.append(latest_controls['carControl'])
        if pending_eps_event is not None:
          peers.append(pending_eps_event)
          pending_eps_event = None
        for service in ('onroadEvents', 'selfdriveState', 'aolAxisState'):
          if service not in driven_new or service not in card.sm.data:
            continue
          if paddle_eps == 4 and tick == paddle_eps_start + 1 and service == eps_lag:
            if service == 'onroadEvents':
              pending_eps_event = driven_new[service]
            continue
          join_tick = 107 if paused_eps in (5, 6) else 101
          if (eps_clear_join or paused_eps in (5, 6)) and not eps_clear_axis_first and service == 'aolAxisState' and tick == join_tick:
            continue
          if stopped_feedback_gap and service == 'aolAxisState' and 130 <= elapsed < 133:
            continue
          if (eps_clear_join or paused_eps in (5, 6)) and eps_clear_axis_first and service == 'onroadEvents' and tick == join_tick:
            pending_eps_event = driven_new[service]
          elif eps_brake_join and service == 'onroadEvents' and tick == 236:
            # Deliver the existing event one Card cycle after its axis update.
            pending_eps_event = driven_new[service]
          else:
            peers.append(driven_new[service])
        if receipt is not None and (tick % 10 == 1 or paddle_native_receipt or
                                    hard_stop_receipt and not host_first_stop or host_first_stop and elapsed == 127):
          peers.append(receipt.as_reader())
        if paused_eps in (5, 6):
          # SubMaster delivers the latest publication per service after conflation.
          peers = list({message.which(): message for message in peers}.values())
        card.sm.update_msgs((now + 1000) / 1e9, peers)
        published = {}
        real_new = messaging.new_message

        def stamped(service=None, size=None, *, _real_new=real_new, _now=now, **kwargs):
          kwargs.setdefault('logMonoTime', _now)
          return _real_new(service, size, **kwargs)

        def capture(service, msg, _published=published):
          wire = msg if isinstance(msg, bytes) else msg.to_bytes()
          _published[service] = messaging.log_from_bytes(wire)

        if source_missing:
          published = {key: value for key, value in last_card_published.items() if key != 'sendcan'}
        else:
          with (
            patch.object(card.sm, 'update'),
            patch('openpilot.selfdrive.car.card.messaging.drain_sock_raw', return_value=[b'can']),
            patch('openpilot.selfdrive.car.card.can_capnp_to_list', return_value=list(pending_host_can) if source_outage else [(now, incoming)]),
            patch('openpilot.selfdrive.car.card.REPLAY', False),
            patch('openpilot.selfdrive.car.card.time.monotonic_ns', return_value=now + 2000),
            patch('openpilot.selfdrive.car.card.time.monotonic', return_value=(now + 2000) / 1e9),
            patch('openpilot.selfdrive.car.card.time.clock_gettime_ns', return_value=now + 2000),
            patch('openpilot.selfdrive.car.card.messaging.new_message', side_effect=stamped),
            patch.object(card.pm, 'send', side_effect=capture),
          ):
            if eps_clear_join and tick == 102 and candidate == CAR.SUBARU_IMPREZA_2020:
              assert card.aol_transport_feedback.pending_event > 0, 'EPS_RECOVERY_JOIN_NOT_REPRODUCED'
            card.step()
          last_card_published = dict(published)
          pending_host_can.clear()
        if tick % 10 == 0:
          published['pandaStates'] = panda.as_reader()
        cs = published['carState'].carState
        expected_gear = {3: structs.CarState.GearShifter.reverse, 121: structs.CarState.GearShifter.drive}.get(
          gear, structs.CarState.GearShifter.manumatic)
        paddle_entry = exit_tick < 185
        retained_exit = bool(manual_ratio and (exit_gear == 129 if paddle_entry else
                             exit_tick - 184 <= 200 and exit_gear in (1, 129)))
        if ratio_handoff:
          retained_exit = exit_gear in (1, 129, 185, 193)
        pause_end = exit_tick + (39 if ratio_handoff else 15)
        if exit_transition and (not retained_exit or tick >= pause_end):
          expected_gear = structs.CarState.GearShifter.unknown
        assert cs.brakePressed == brake and cs.gearShifter == expected_gear, (tick, gear, cs.gearShifter, expected_gear)
        if tick >= 10:
          assert safety.safety_config_valid() and not (crank and cs.canTimeout)
          assert cs.canValid == (not crank or not invalid_start <= elapsed < restore), (elapsed, cs.canValid)
        if hard_stop_receipt and not host_first_stop:
          _assert_hard_stop_fault_guards(card, cs, now + 2000)
        # Deliver each genuine10Hz native receipt once; do not refresh receive time/frequency from a cached snapshot.
        new_native = receipt if receipt is not None and (tick % 10 == 1 or hard_stop_receipt or paddle_native_receipt) else None
        if deadline_gap and elapsed == gap_tick:
          prior = driven['aolAxisState'].aolAxisState
          assert prior.lateralActive and now + 2000 > prior.validUntilMonoTime
          with patch('openpilot.selfdrive.controls.controlsd.time.monotonic_ns', return_value=now + 2000):
            expired, _ = controls.state_control()
          assert not expired.latActive and not expired.longActive
        if crank in ('brief', 'gap', 'expired') and 187 <= elapsed < 197:
          motion = messaging.new_message('deviceMotion', valid=True, logMonoTime=now)
          motion.deviceMotion.posenetOK = True
          motion.deviceMotion.inputsOK = False
          published['deviceMotion'] = motion.as_reader()
        driven_new = selfdrive_step(sd, published, new_native, previous_controls, cp, safety, now, calibration='calibrated',
                                   source_timeout=source_missing or stopped_source_gap and
                                     (166 <= elapsed <= 169 if stopped_source_gap == 2 else 130 <= elapsed <= 133))
        if deadline_gap and elapsed == gap_tick:
          current = driven_new['aolAxisState'].aolAxisState
          assert current.lateralActive and not sd.aol_authority_lost, 'SUBARU_FRESH_SUCCESSOR_LOST_LATERAL'
          assert current.validUntilMonoTime > prior.validUntilMonoTime
          assert current.sourceCarStateMonoTime == published['carState'].logMonoTime
          assert log.OnroadEvent.EventName.controlsMismatch not in sd.events.names
        driven.update(driven_new)
        order = None
        if aol and tick % 10 == 0:
          receipt, order = pandad.step(driven, published, now)
        # A missing status publication must not refresh the prior native OFF receipt.
        if (dropped_poll and elapsed == 190) or (crank == 'expired' and elapsed == 200):
          receipt = None
        feed_perception_only(controls, now, elapsed, enabled=sd.enabled, active=sd.active)
        if angle_continuation and tick < 90:
          import math
          model = controls.sm['modelV2'].as_builder()
          model.action.desiredCurvature = -controls.VM.calc_curvature(math.radians(160 * angle_continuation), 4.8, 0.)
          controls.sm.data['modelV2'] = model.as_reader()
        plan = messaging.new_message('longitudinalPlan', valid=True, logMonoTime=now)
        plan.longitudinalPlan.aTarget = 0.5
        control_peers = [published['carState'], published['carOutput'], plan.as_reader()]
        control_peers.extend(driven_new[s] for s in ('selfdriveState', 'onroadEvents', 'aolAxisState') if s in driven_new and s in controls.sm.data)
        if receipt is not None and tick % 10 == 0:
          control_peers.append(receipt.as_reader())
        controls.sm.update_msgs((now + 1000) / 1e9, control_peers)
        previous_controls = {}

        def capture_control(service, msg, _controls=previous_controls):
          wire = msg if isinstance(msg, bytes) else msg.to_bytes()
          _controls[service] = messaging.log_from_bytes(wire)

        with (
          patch('openpilot.selfdrive.controls.controlsd.time.monotonic_ns', return_value=now + 2000),
          patch('openpilot.cereal.messaging.time.monotonic', return_value=(now + 2000) / 1e9),
          patch.object(controls.pm, 'send', side_effect=capture_control),
        ):
          command, lateral_log = controls.state_control()
          controls.publish(command, lateral_log)
        latest_controls.update(previous_controls)
        command = previous_controls['carControl'].carControl
        outgoing = can_capnp_to_list([published['sendcan'].as_builder().to_bytes()], msgtype='sendcan')[0][1] if 'sendcan' in published else []
        tx = [(a, d.hex(), b, bool(safety.safety_tx_hook(libsafety_py.make_CANPacket(a, b, d)))) for a, d, b in outgoing]
        decoder.update([(now, outgoing)])
        if camera_hud and candidate in FROGGER_ANGLE_SIBLINGS:
          for address, data, bus, accepted in tx:
            if address == 0x3C4:
              assert bus == 0 and accepted, (candidate, tick, tx)
              stock_chime = bytes((25, 0, 0))
              suppress = ci.CS.out.cruiseState.available and ci.CC.angle_was_active and card.sm['carControl'].latActive
              expected_alert = bytes(3) if suppress else stock_chime
              assert bytes.fromhex(data)[2:5] == expected_alert, (candidate, tick, data)
        if candidate in FROGGER_ANGLE_SIBLINGS:
          assert all(bus == 2 and accepted for addr, _, bus, accepted in tx if addr == 0x390)
        dash_decoder.update([(now, outgoing)])
        if any(address == 0x322 for address, _, _ in outgoing):
          dash = dash_decoder.vl['ES_LKAS_State']
          expected = ci.CC.angle_was_active if steering_name == 'ES_LKAS_ANGLE' else card.sm['carControl'].latActive
          if candidate in FROGGER_ANGLE_SIBLINGS | {CAR.SUBARU_LEGACY_2025}:
            assert bool(dash['LKAS_ACTIVE']), (candidate, tick, expected, dash)
            dash_green = ci.CC.aol_dash_green_last
            if not cs.cruiseState.available or cs.steerFaultTemporary or cs.steerFaultPermanent:
              assert not ci.CC.aol_dash_green_last, (candidate, tick, dash)
            if expected:
              assert dash_green, (candidate, tick, dash)
            ready_wheel = cs.cruiseState.available and bool(getattr(ci.CS, 'aol_enabled', True))
            if candidate in FROGGER_ANGLE_SIBLINGS:
              ready_wheel = ready_wheel and aol
            expected_dash = 2 if dash_green else (1 if ready_wheel else 0)
            assert dash['LKAS_Dash_State'] == expected_dash, (candidate, tick, expected, expected_dash, dash)
            if camera_hud and expected and candidate in FROGGER_ANGLE_SIBLINGS:
              assert dash['LKAS_Left_Line_Visible'] and dash['LKAS_Right_Line_Visible'], (candidate, tick, dash)
          else:
            assert bool(dash['LKAS_ACTIVE']) == expected, (candidate, tick, expected, dash)
            assert dash['LKAS_Dash_State'] == (2 if expected else 0), (candidate, tick, expected, dash)
          assert all(accepted for address, _, _, accepted in tx if address == 0x322)
          dash_emissions += 1
        decoded_steering = []
        for address, _data, _bus, accepted in tx:
          if address == steering_address:
            request = bool(decoder.vl[steering_name]['LKAS_Request'])
            output = decoder.vl[steering_name]['LKAS_Output']
            decoded_steering.append({'request': request, 'output': output, 'nativeAccepted': accepted})
            if angle_continuation and 65 <= tick < 90 and abs(cs.steeringAngleDeg) >= 120:
              assert not command.enabled and not cs.steeringPressed and not cs.steerFaultTemporary
              assert request and accepted, ('SUBARU_ACTIVE_ANGLE_ADMISSION_CLIFF', tick, cs.steeringAngleDeg, decoded_steering)
            if crawl and 95 <= tick < 105:
              assert aol and main_only and cs.brakePressed and not command.enabled
              assert request and accepted, ('CRAWL_AOL_BRAKE_WITHDREW', tick, decoded_steering)
            if not stopped and (65 <= tick < 90 and not (main_during_eps and tick < 75) and not (source_outage and 75 <= tick < 84) or
                                aol and not temporary and (first_resume or 205 <= tick < 220 or 280 <= tick < 300)):
              if angle_handoff and 72 <= tick < 78:
                assert not request and accepted, (tick, decoded_steering)
              else:
                assert request, (tick, decoded_steering)
                assert accepted, ('SUBARU_ANGLE_HANDOFF_NATIVE_REJECTED', tick, decoded_steering)
              if output != 0:
                active_emissions.append(tick)
            if (165 <= tick < 180 or not (exit_gear or paddle_eps) and 240 <= tick < 255 or
                not aol and (125 <= tick < 145 or 205 <= tick < 220 or 280 <= tick < 300)):
              if angle_handoff or angle_continuation:
                assert not request and abs(output - cs.steeringAngleDeg) <= 0.011, (tick, decoded_steering)
              else:
                assert not request and output == 0, (tick, decoded_steering)
        intent = decode_intent(published['aolIntentWire'].aolIntentWire) if aol else None
        row = {
          'tick': tick,
          'elapsed': elapsed,
          'clearReason': card.aol_card_intent.latch_clear_reason if card.aol_card_intent is not None else None,
          'feedbackPending': card.aol_transport_feedback.pending_event if card.aol_transport_feedback is not None else None,
          'feedbackEPS': card.aol_transport_feedback.temporary_eps_event_ns if card.aol_transport_feedback is not None else None,
          'mainPending': getattr(card.aol_card_intent, '_pending_main_ns', 0),
          'mainRestriction': getattr(card.aol_card_intent, '_pending_main_restriction_ns', 0),
          'mainEvent': getattr(card.aol_card_intent, '_main_event_ns', 0),
          'mainFaultInhibit': getattr(card.aol_card_intent, '_fault_inhibit', False),
          'hardStopOrder': hard_order if hard_stop_receipt else None,
          'intent': bool(intent and intent.allowedLatch),
          'armed': bool(intent and intent.lateralArmed),
          'cardLatch': bool(card.aol_card_intent and card.aol_card_intent.allowed_latch),
          'lat': command.latActive,
          'long': command.longActive,
          'enabled': sd.enabled,
          'active': sd.active,
          'permission': int(safety.aol_get_permission_mask()),
          'controls': bool(safety.get_controls_allowed()),
          'nativeNewToSD': new_native is not None,
          'pandaNew': tick % 10 == 0,
          'nativeSource': None if receipt is None else int(receipt.logMonoTime),
          'order': order,
          'tx': tx,
          'steering': decoded_steering,
          'fault': str(driven['aolAxisState'].aolAxisState.faultReason) if aol else 'unsupported',
          'events': [str(e.name) for e in driven['onroadEvents'].onroadEvents],
        }
        rows.append(row)
        if paddle_gear_delay:
          denial_tick = 150 + manual_phase - paddle_gear_delay
          if denial_tick <= elapsed < 150 + manual_phase:
            assert not row['intent'] and not row['lat'], row
            assert all(not steering['request'] for steering in row['steering']), row
          if panda_gear_ahead:
            assert row['cardLatch'] and row['armed'], row
          if paddle_gear_delay > 4 and elapsed == denial_tick + 4:
            assert not row['cardLatch'] and not row['armed'], row
            return
        if main_during_eps and 35 <= tick < 50:
          assert cs.steerFaultTemporary and not row['lat'] and not row['long'] and row['permission'] == 0, row
          assert all(not frame['request'] and frame['output'] == 0 and frame['nativeAccepted'] for frame in row['steering']), row
        if main_during_eps and 50 <= tick < 70:
          assert not row['lat'] and row['permission'] == 0, row
          assert all(not frame['request'] and frame['output'] == 0 and frame['nativeAccepted'] for frame in row['steering']), row
        if main_during_eps and 75 <= tick < 90:
          assert row['cardLatch'] and row['armed'] and row['lat'] and row['permission'] == 1, ('SUBARU_MAIN_DURING_EPS_NOT_RECOVERED', row)
        if high_angle_guard and 115 <= tick < 120:
          assert cs.steerFaultTemporary and ci.CS.high_angle_cut, ('HIGH_ANGLE_GUARD_NOT_WITHDRAWN', row)
          assert not row['lat'] and row['cardLatch'] and row['armed'] and row['permission'] == 0, ('HIGH_ANGLE_GUARD_NOT_WITHDRAWN', row)
          assert all(not command['request'] and command['output'] == 0 and command['nativeAccepted'] for command in row['steering']), row
        if high_angle_guard and 140 <= tick < 145:
          assert not cs.steerFaultTemporary and not ci.CS.high_angle_cut and row['lat'] and row['cardLatch'] and row['permission'] == 1, row
        if main_on_brake and 40 <= tick < 55:
          assert row['cardLatch'] and row['armed'] and not row['lat'] and row['permission'] == 0, ('SUBARU_BRAKED_MAIN_INTENT_LOST', row)
        if guard_brake_release and 245 <= tick < 260:
          assert row['cardLatch'] and row['armed'] and not row['lat'] and row['permission'] == 0, ('SUBARU_GUARD_BRAKE_RELEASE_LOST', row)
        if stopped_feedback_gap and 131 <= elapsed < 133:
          assert card.aol_card_intent.allowed_latch, ('SUBARU_STOPPED_FEEDBACK_GAP_CLEARED', row)
          assert not command.latActive and not command.longActive and row['permission'] == 0, row
          assert row['fault'] == 'none' and 'controlsMismatch' not in row['events'], row
        if crank and elapsed >= invalid_start and stopped:
          assert not row['lat'] and not row['long'] and row['permission'] == 0, row
          assert all(not frame['request'] and frame['output'] == 0 for frame in row['steering']), row
          if not cs.canValid:
            assert not row['intent'] and not row['armed'] and not row['cardLatch'], row
            assert 'canError' in row['events'] and row['fault'] == 'critical', row
          if crank == 'expired' and elapsed == 205:
            assert not row['armed'] and not row['intent'] and not row['cardLatch'], row
            return
          if crank not in ('brief', 'gap'):
            assert not row['cardLatch'] and not row['intent'], row
            if elapsed == 220:
              assert not row['armed'] and cs.canValid, row
              return
          elif elapsed < (201 if crank == 'gap' else 198):
            assert not row['cardLatch'] and not row['intent'], row
            if elapsed == 200:
              assert order is not None, row
              assert row['armed'] and order['plan'] == (1, 0, 1), row
            if elapsed == 190:
              assert 'locationdTemporaryError' in row['events'] and row['fault'] == 'availabilityPause', row
              assert order is not None, row
              assert row['armed'] and order['heartbeat'] and order['plan'] == (1, 0, 1), row
          else:
            assert row['cardLatch'] and row['armed'], row
        elif stopped and (not stop_creep_eps or tick >= 40):
          assert not row['lat'] and row['cardLatch'] and row['permission'] == 0 and row['fault'] in (
            ('none', 'availabilityPause') if stopped_source_gap else ('none',)), ('SUBARU_STOP_LOST_ARMED_INTENT', row)
        if source_outage and 78 <= tick < 81:
          assert not row['lat'] and not row['long'] and row['fault'] == 'availabilityPause', ('SUBARU_SOURCE_GAP_BECAME_CRITICAL', row)
        if source_outage and 84 <= tick < 90:
          assert row['lat'] and row['cardLatch'] and row['permission'] == 1 and not row['controls'], row
        if paused_eps and 90 <= tick < 115:
          assert row['cardLatch'] and row['armed'] and not row['lat'] and not row['long'], ('SUBARU_PAUSED_EPS_LOST_INTENT', row)
          assert all(not frame['request'] and frame['output'] == 0 and frame['nativeAccepted'] for frame in row['steering']), row
        if eps_clear_join and 100 <= tick < 145:
          assert row['cardLatch'] and row['armed'] and not row['lat'] and not row['long'], ('SUBARU_EPS_CLEAR_LOST_INTENT', row)
          assert all(not frame['request'] and frame['output'] == 0 and frame['nativeAccepted'] for frame in row['steering']), row
        if stop_creep_eps and 135 <= tick < 148:
          assert row['cardLatch'] and row['armed'] and not row['lat'] and not row['long'], ('SUBARU_STOP_CREEP_EPS_LOST_INTENT', row)
          assert all(not frame['request'] and frame['output'] == 0 and frame['nativeAccepted'] for frame in row['steering']), row
        if paddle_eps and paddle_eps_start <= tick < paddle_eps_end:
          assert row['cardLatch'] and row['armed'] and not row['lat'] and row['permission'] == 0, row
          if tick == paddle_eps_start and rows[-2]['lat']:
            # Panda must reject any command already queued before the first EPS sample.
            assert all(not frame['nativeAccepted'] or not frame['request'] and frame['output'] == 0 for frame in row['steering']), row
          else:
            assert all(not frame['request'] and frame['output'] == 0 for frame in row['steering']), row
        if paddle_eps and tick == paddle_eps_end + 25:
          assert row['cardLatch'] and row['armed'] and row['lat'] and row['permission'] == 1, row
          return
        if exit_gear and tick == exit_tick - (6 if ratio_handoff else 1):
          assert row['cardLatch'] and row['armed'] and row['lat'] and row['permission'] == 1, row
        if exit_transition:
          assert not row['lat'] and not row['long'] and row['permission'] == 0, row
          assert all(not frame['request'] or not frame['nativeAccepted'] for frame in row['steering']), row
          if retained_exit and tick < pause_end:
            assert row['cardLatch'] and row['armed'], row
          elif tick > exit_tick and (not retained_exit or tick > pause_end):
            assert not row['cardLatch'] and not row['armed'], row
            return
        if ratio_handoff and not exit_transition and exit_tick - 5 <= tick < exit_tick + exit_duration + 6:
          assert row['cardLatch'] and row['armed'] and not row['lat'] and not row['long'] and row['permission'] == 0, row
        recovery_tick = max(200, exit_tick + exit_duration + 15) if paddle_entry else exit_tick + exit_duration + (25 if ratio_handoff else 15)
        if exit_gear and tick == recovery_tick:
          assert row['cardLatch'] and row['armed'] and row['lat'] and row['permission'] == 1, row
          return
        assert not command.longActive, row
        if 10 <= tick < 30:
          assert not command.latActive and not bool(intent and intent.allowedLatch) and row['permission'] == 0, row
        if 65 <= tick < 90 and not (stop_creep_eps and cold_stop) and not (main_during_eps and tick < 75) and not (source_outage and 75 <= tick < 84):
          assert command.latActive and bool(intent and intent.allowedLatch) == aol and row['permission'] == int(aol), row
        if not stopped and not temporary and (first_resume or 205 <= tick < 220 or 280 <= tick < 300):
          assert command.latActive == aol and bool(intent and intent.allowedLatch) == aol and row['permission'] == int(aol) and not row['controls'], row
        if manual_ratio is not None and 150 + manual_phase <= tick < 185:
          assert not command.latActive and row['permission'] == 0 and row['cardLatch'] and row['armed'], row
          assert all(not steering['request'] or tick == 150 + manual_phase and not steering['nativeAccepted']
                     for steering in row['steering']), row
        if 165 <= tick < 180:
          assert (not command.latActive and not bool(intent and intent.allowedLatch) and
                bool(intent and intent.lateralArmed) == aol and row['cardLatch'] == aol and row['permission'] == 0), row
        if not (exit_gear or paddle_eps) and 240 <= tick < 255:
          assert not command.latActive and bool(intent and intent.lateralArmed) == aol and row['cardLatch'] == aol and row['permission'] == 0, row
        main_rearm = aol and candidate in (CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_IMPREZA_2020,
                                         CAR.SUBARU_LEGACY_2025, CAR.SUBARU_OUTBACK_2023, CAR.SUBARU_CROSSTREK_2018, CAR.SUBARU_IMPREZA)
        if not (paddle_eps or exit_gear and exit_tick >= 310) and 330 <= tick < (350 if main_rearm else 400):
          assert not command.latActive and not bool(intent and intent.allowedLatch), row
        if rearm_on_brake and 355 <= tick < 365:
          assert row['cardLatch'] and row['armed'] and not row['lat'] and row['permission'] == 0, ('SUBARU_REPEAT_BRAKED_MAIN_LOST', row)
        if rearm_on_brake in (1, 2) and 355 <= tick < 400:
          assert cs.leftBlinker or cs.rightBlinker, row
          assert row['cardLatch'] and row['armed'] and not row['lat'] and not row['long'], ('SUBARU_SIGNAL_PAUSE_LOST_INTENT', row)
          assert all(not frame['request'] and frame['output'] == 0 and frame['nativeAccepted'] for frame in row['steering']), row
        if main_rearm and not exit_transition and 375 <= tick < 400 and rearm_on_brake not in (1, 2):
          assert command.latActive and row['cardLatch'] and row['permission'] == 1 and not row['controls'], row
        if tick >= 440:
          assert command.latActive and bool(intent and intent.allowedLatch) == aol and row['permission'] == int(aol), row
      assert len(active_emissions) >= 4, rows[65:90]
      assert dash_emissions >= 40
    finally:
      pandad.close()
      (tmp_path / (str(candidate) + '-' + str(aol) + '-actual.json')).write_text(json.dumps(rows, indent=2) + '\n')


@pytest.mark.parametrize('vin, expected', [
  ('JF2GTAAC0JH000001', CAR.SUBARU_CROSSTREK_2018),
  ('JF2GTAAC0KH000001', CAR.SUBARU_CROSSTREK_2018),
  ('4S3GTAA60K3000001', CAR.SUBARU_IMPREZA),
  ('JF2GTAAC0LH000001', CAR.SUBARU_IMPREZA),
  ('0' * 17, CAR.SUBARU_IMPREZA),
])
def test_actual_early_subaru_automatic_startup(vin, expected):
  firmware = firmware_records(CAR.SUBARU_IMPREZA, FW_VERSIONS, 'subaru')
  with actual_factory(expected, gen_empty_fingerprint(), firmware, vin, manual=False,
                      firmware_candidate=CAR.SUBARU_IMPREZA) as (card, _, _):
    assert card.CP.safetyConfigs[0].safetyParam == 8192
    assert card.CP.pcmCruise and not card.CP.openpilotLongitudinalControl


@pytest.mark.parametrize("candidate", [CAR.SUBARU_IMPREZA, CAR.SUBARU_CROSSTREK_2018])
def test_actual_early_subaru_main_only(candidate, subaru_native_pair, tmp_path):
  firmware = firmware_records(CAR.SUBARU_IMPREZA, FW_VERSIONS, 'subaru')
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, manual=True, main_only=True, firmware=firmware)


@pytest.mark.parametrize('candidate', [CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_LEGACY_2025, CAR.SUBARU_FORESTER, CAR.SUBARU_OUTBACK])
def test_actual_stop_retains_lateral_intent_and_resumes(candidate, subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(candidate, subaru_native_pair, tmp_path, stop_resume=True)
  rows = json.loads((tmp_path / (str(candidate) + '-True-actual.json')).read_text())
  commands = [command for row in rows if 185 <= row['tick'] < 195 for command in row['steering']]
  assert commands and all(not command['request'] and command['nativeAccepted'] for command in commands)


def _assert_hard_stop_fault_guards(card, state, now):
  feedback, sm = card.aol_transport_feedback, card.sm
  axis, stamp = sm['aolAxisState'], int(sm.logMonoTime['aolAxisState'])

  def retained(sample, at=now):
    return feedback._angle_stop_intent_current(sm, card.CP, sample, axis, stamp, at,
      latched=True, producer=card.slc_producer_session)

  assert retained(state)
  for field, value in (('canValid', False), ('canTimeout', True), ('steerFaultPermanent', True),
                       ('steerFaultTemporary', True), ('accFaulted', True)):
    invalid = state.as_builder()
    setattr(invalid, field, value)
    assert not retained(invalid.as_reader()), field
  rolling = state.as_builder()
  rolling.standstill = False
  rolling.vEgoRaw = rolling.vEgo = 1.0
  assert not retained(rolling.as_reader())
  assert not retained(state, now + 200_000_001)
  for service in ('aolSafetyWire', 'onroadEvents', 'pandaStates'):
    original = sm.valid[service]
    try:
      sm.valid[service] = False
      assert not retained(state), service
    finally:
      sm.valid[service] = original
  original = sm.data['pandaStates']
  try:
    for field, value in (('safetyRxChecksInvalid', True), ('heartbeatLost', True), ('faults', ['relayMalfunction'])):
      invalid = messaging.new_message('pandaStates', len(original))
      for index, panda in enumerate(original):
        invalid.pandaStates[index] = panda
      setattr(invalid.pandaStates[0], field, value)
      sm.data['pandaStates'] = invalid.as_reader().pandaStates
      assert not retained(state), field
  finally:
    sm.data['pandaStates'] = original
  original = sm.data['onroadEvents']
  try:
    mismatch = messaging.new_message('onroadEvents', 1)
    mismatch.onroadEvents[0].name = log.OnroadEvent.EventName.controlsMismatch
    mismatch.onroadEvents[0].immediateDisable = True
    sm.data['onroadEvents'] = mismatch.as_reader().onroadEvents
    assert not retained(state)
  finally:
    sm.data['onroadEvents'] = original
  assert retained(state)


@pytest.mark.parametrize('candidate', [CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_LEGACY_2025, CAR.SUBARU_FORESTER, CAR.SUBARU_OUTBACK])
def test_actual_native_first_hard_stop_retains_intent_and_resumes(candidate, subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, stop_resume=True, hard_stop_native_first=True)
  rows = json.loads((tmp_path / (str(candidate) + '-True-actual.json')).read_text())
  stopped = [row for row in rows if 125 <= row['tick'] < 135]
  assert len(stopped) == 300
  assert all(row['cardLatch'] and not row['lat'] and row['permission'] == 0 for row in stopped)
  commands = [command for row in stopped for command in row['steering']]
  assert commands
  if candidate in (CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_LEGACY_2025):
    assert all(not command['request'] and command['nativeAccepted'] for command in commands)
  else:
    # Card can hold the preceding Controls command on the first torque frame.
    # Native must reject that stale request; subsequent commands must be inactive.
    assert all(not command['request'] or not command['nativeAccepted'] for command in stopped[0]['steering'])
    settled = [command for row in stopped if row['elapsed'] >= 127 for command in row['steering']]
    assert settled and all(not command['request'] and command['nativeAccepted'] for command in settled)


@pytest.mark.parametrize('candidate', [CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_IMPREZA_2020, CAR.SUBARU_OUTBACK_2023])
def test_actual_main_without_set_retains_native_first_stop_intent(subaru_native_pair, tmp_path, candidate):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path,
    stop_resume=True, hard_stop_native_first=True, main_only=True)
  rows = json.loads((tmp_path / (str(candidate) + '-True-actual.json')).read_text())
  assert all(not row['controls'] and not row['enabled'] and not row['long'] for row in rows)
  assert all(row['lat'] and row['permission'] == 1 for row in rows if 65 <= row['tick'] < 90)
  assert all(not row['lat'] and row['cardLatch'] and row['permission'] == 0 for row in rows if 125 <= row['tick'] < 135)


@pytest.mark.parametrize('candidate', [CAR.SUBARU_IMPREZA_2020, CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_OUTBACK_2023])
def test_actual_fresh_subaru_source_after_expired_output(candidate, subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, main_only=True, deadline_gap=True)


@pytest.mark.parametrize('event', [log.OnroadEvent.EventName.buttonCancel, log.OnroadEvent.EventName.pedalPressed])
def test_actual_subaru_expired_output_keeps_user_disable(event, subaru_native_pair, tmp_path):
  original = SelfdriveD._expire_axis_continuity

  class ObservedVeto(Exception):
    pass

  def check(sd, state, now_ns):
    proof = getattr(sd, 'aol_step_input_proof', None)
    if proof is not None and now_ns > proof[3] and sd.aol_axis_decision.lateral_active:
      sd.events.add(event)
      assert original(sd, state, now_ns)
      assert not sd.aol_axis_decision.lateral_active and not sd.aol_axis_decision.longitudinal_active
      assert sd.aol_authority_lost and event in sd.events.names
      raise ObservedVeto
    return original(sd, state, now_ns)

  with patch.object(SelfdriveD, '_expire_axis_continuity', check), pytest.raises(ObservedVeto):
    test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
      CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, deadline_gap=True)


@pytest.mark.parametrize('candidate', [CAR.SUBARU_OUTBACK_2023, CAR.SUBARU_LEGACY_2025, CAR.SUBARU_ASCENT_2023])
def test_actual_fixed_angle_driver_handoff_keeps_native_rate_limit(candidate, subaru_native_pair, tmp_path, preferences=None):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, preferences=preferences, fixed_angle_handoff=True)


@pytest.mark.parametrize('candidate', [CAR.SUBARU_IMPREZA_2020, CAR.SUBARU_OUTBACK_2023, CAR.SUBARU_CROSSTREK_2025])
def test_actual_host_first_stop_retains_subaru_intent(candidate, subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, main_only=True, stop_resume=True, host_first_stop=True)


@pytest.mark.parametrize('candidate', [CAR.SUBARU_IMPREZA_2020, CAR.SUBARU_OUTBACK_2023, CAR.SUBARU_CROSSTREK_2025])
def test_actual_held_gas_source_outage_withdraws_and_recovers_subaru(candidate, subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, main_only=True, source_outage=True)


@pytest.mark.parametrize('candidate', [CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_FORESTER_2022])
@pytest.mark.parametrize('direction', [-1, 1])
def test_actual_vm_angle_driver_handoff_keeps_native_rate_limit(candidate, direction, subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, vm_angle_handoff=direction)


@pytest.mark.parametrize('candidate', [CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_IMPREZA_2025])
def test_actual_crawl_lateral_only_tracks_small_targets(candidate, subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, main_only=True, crawl=True)


def test_actual_eps_brake_event_join_preserves_armed_intent(subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, eps_brake_join=True)


def test_actual_impreza_high_angle_refusal_guard(subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, high_angle_guard=True)


def test_actual_impreza_main_while_braking_waits_for_native_grant(subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, main_on_brake=True)


def test_actual_impreza_guard_brake_release_keeps_intent(subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, guard_brake_release=True)



def test_actual_stopped_feedback_gap_retains_only_armed_intent(subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True,
    stop_resume=True, hard_stop_native_first=True, stopped_feedback_gap=True)


@pytest.mark.parametrize('signal', (1, 2, 3))
def test_actual_repeat_main_with_brake_and_signal_pause(subaru_native_pair, tmp_path, signal):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, rearm_on_brake=signal)


def test_actual_main_during_temporary_eps_waits_for_clear(subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, main_during_eps=True)


@pytest.mark.parametrize(('full_startup', 'base'), [(False, False), (True, False), (False, True)], ids=('rs-padded', 'rs-full', 'base'))
def test_actual_impreza2025_automatic_full_stack(subaru_native_pair, tmp_path, full_startup, base):
  from opendbc.car.subaru.tests.test_supported_firmware import recorded_impreza_startup_firmware

  camera_version = '1d21080046142108003d' if full_startup else '1d210800460000000000'
  firmware = recorded_impreza_startup_firmware(camera_version, base=base)
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2025, subaru_native_pair, tmp_path, main_only=True,
    stop_resume=True, hard_stop_native_first=True, firmware=firmware, camera_hud=base)


@pytest.mark.parametrize('candidate', [CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_IMPREZA_2025])
@pytest.mark.parametrize('direction', [-1, 1])
def test_actual_jacobw_aol_continues_through_admission_angle(candidate, direction, subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, main_only=True, angle_continuation=direction)
  rows = json.loads((tmp_path / (str(candidate) + '-True-actual.json')).read_text())
  crossing = [frame for row in rows if 65 <= row['tick'] < 90 for frame in row['steering'] if abs(frame['output']) > 120]
  assert len(crossing) >= 10
  assert all(frame['request'] and frame['nativeAccepted'] and abs(frame['output']) <= 190 for frame in crossing)


def test_actual_stopped_source_gap_retains_intent_without_renewing_output(subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True,
    stop_resume=True, hard_stop_native_first=True, stopped_source_gap=True)
  rows = json.loads((tmp_path / (str(CAR.SUBARU_IMPREZA_2020) + '-True-actual.json')).read_text())
  paused = [row for row in rows if 130 <= row['elapsed'] <= 134]
  assert any(row['fault'] == 'availabilityPause' for row in paused)
  assert all(row['cardLatch'] and row['armed'] and not row['lat'] and not row['long'] and row['permission'] == 0 for row in paused)
  assert all('controlsMismatch' not in row['events'] for row in rows)


@pytest.mark.parametrize('restriction', [1, 2, 3, 4], ids=('stopped-guard', 'moving-guard', 'stopped-eps', 'moving-eps'))
def test_actual_paused_subaru_restriction_keeps_armed_intent(subaru_native_pair, tmp_path, restriction):
  preferences = {'PauseLateralOnSignal': True, 'PauseLateralSpeed': 100., 'LateralResumeDelay': 0.}
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True,
    preferences=preferences, paused_eps=restriction)


@pytest.mark.parametrize('recovery', (1, 2, 3, 4, 5, 6),
                         ids=('guard', 'guard-gas', 'raw-eps', 'raw-eps-gas', 'brake-release-guard', 'brake-release-eps'))
@pytest.mark.parametrize('axis_first', (False, True), ids=('event-first', 'axis-first'))
def test_actual_subaru_eps_clear_during_blinker_pause_keeps_armed_intent(
    subaru_native_pair, tmp_path, recovery, axis_first, candidate=CAR.SUBARU_IMPREZA_2020):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, main_only=candidate in (
      CAR.SUBARU_IMPREZA_2020, CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_LEGACY_2025, CAR.SUBARU_OUTBACK_2023),
    eps_clear_join=recovery, eps_clear_axis_first=axis_first,
    preferences={'PauseLateralOnSignal': True, 'PauseLateralSpeed': 100., 'LateralResumeDelay': 0.})


@pytest.mark.parametrize('candidate', (CAR.SUBARU_ASCENT_2023, CAR.SUBARU_LEGACY_2025, CAR.SUBARU_CROSSTREK_2025,
  CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_FORESTER, CAR.SUBARU_OUTBACK, CAR.SUBARU_OUTBACK_2023))
def test_actual_subaru_family_eps_recovery_join(candidate, subaru_native_pair, tmp_path):
  test_actual_subaru_eps_clear_during_blinker_pause_keeps_armed_intent(subaru_native_pair, tmp_path, 4, axis_first=False, candidate=candidate)


@pytest.mark.parametrize('restriction', (5, 6), ids=('braked-guard', 'braked-eps'))
@pytest.mark.parametrize('axis_first', (False, True), ids=('event-first', 'axis-first'))
def test_actual_subaru_paused_restriction_event_join(subaru_native_pair, tmp_path, restriction, axis_first):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, paused_eps=restriction,
    eps_clear_axis_first=axis_first,
    preferences={'PauseLateralOnSignal': True, 'PauseLateralSpeed': 100., 'LateralResumeDelay': 0.})


@pytest.mark.parametrize('cold_stop', (False, True), ids=('previously-active', 'first-main-at-stop'))
@pytest.mark.parametrize('restriction', (1, 2), ids=('host-guard', 'raw-eps'))
def test_actual_subaru_stop_creep_restriction_preserves_armed_intent(
    subaru_native_pair, tmp_path, restriction, cold_stop, candidate=CAR.SUBARU_IMPREZA_2020):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    candidate, subaru_native_pair, tmp_path, main_only=candidate in (
      CAR.SUBARU_IMPREZA_2020, CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_CROSSTREK_2025, CAR.SUBARU_LEGACY_2025, CAR.SUBARU_OUTBACK_2023),
    stop_resume=True, hard_stop_native_first=not cold_stop, stop_creep_eps=restriction, cold_stop=cold_stop)
  rows = json.loads((tmp_path / (str(candidate) + '-True-actual.json')).read_text())
  assert any(row['cardLatch'] and row['armed'] and not row['lat'] and row['permission'] == 0 for row in rows if 135 <= row['tick'] < 137)
  assert all(row['cardLatch'] and row['armed'] for row in rows if 135 <= row['tick'] < 148)


@pytest.mark.parametrize('candidate', (CAR.SUBARU_ASCENT_2023, CAR.SUBARU_LEGACY_2025, CAR.SUBARU_CROSSTREK_2025,
  CAR.SUBARU_IMPREZA_2025, CAR.SUBARU_FORESTER, CAR.SUBARU_OUTBACK, CAR.SUBARU_OUTBACK_2023))
def test_actual_subaru_family_stop_creep_restriction(candidate, subaru_native_pair, tmp_path):
  test_actual_subaru_stop_creep_restriction_preserves_armed_intent(subaru_native_pair, tmp_path, 2, False, candidate=candidate)


def test_actual_stopped_brake_release_source_gap_keeps_armed_intent(subaru_native_pair, tmp_path):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True,
    stop_resume=True, hard_stop_native_first=True, stopped_source_gap=2)
  rows = json.loads((tmp_path / (str(CAR.SUBARU_IMPREZA_2020) + '-True-actual.json')).read_text())
  paused = [row for row in rows if 166 <= row['elapsed'] <= 170]
  assert any(row['fault'] == 'availabilityPause' for row in paused)
  assert all(row['cardLatch'] and row['armed'] and not row['lat'] and not row['long'] and row['permission'] == 0 for row in paused)
  assert all('controlsMismatch' not in row['events'] for row in rows)


@pytest.mark.parametrize("ratio", [137, 145, 153, 161, 169, 177])
def test_actual_crosstrek_manual_ratio_pauses_and_recovers(subaru_native_pair, tmp_path, ratio):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, manual_ratio=ratio)


@pytest.mark.parametrize("phase", (1, 4, 7))
def test_actual_crosstrek_native_first_paddle_pause(subaru_native_pair, tmp_path, phase):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, manual_ratio=145, manual_phase=phase,
    preferences={'SubaruSNG': True})


@pytest.mark.parametrize("phase, delay", ((4, 1), (7, 1), (7, 5)))
def test_actual_crosstrek_panda_denial_before_card_gear(subaru_native_pair, tmp_path, phase, delay):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, manual_ratio=145, manual_phase=phase,
    paddle_gear_delay=delay, preferences={'SubaruSNG': True})


@pytest.mark.parametrize(("gear", "duration", "tick"), [(129, 5, 150), (129, 30, 150), (1, 5, 150), (1, 7, 236), (129, 7, 220), (129, 30, 220), (200, 7, 220),
                                    (1, 6, 339), (129, 6, 339), (1, 7, 390)])
def test_actual_crosstrek_paddle_exit_gear(subaru_native_pair, tmp_path, gear, duration, tick):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, manual_ratio=145, exit_gear=gear,
    manual_phase=5 if tick < 185 else 0, exit_duration=duration, exit_tick=tick, crawl=True, preferences={'SubaruSNG': True})


@pytest.mark.parametrize("pedal", (1, 2, 3, 4), ids=("gas", "brake", "clears-in-manual", "starts-after-drive"))
def test_actual_crosstrek_paddle_eps_pause(subaru_native_pair, tmp_path, pedal):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, manual_ratio=145, paddle_eps=pedal,
    preferences={'SubaruSNG': True})


@pytest.mark.parametrize('delay', range(11))
@pytest.mark.parametrize('lag', (None, 'gas', 'onroadEvents', 'aolAxisState'))
def test_actual_crosstrek_eps_across_panda_poll(subaru_native_pair, tmp_path, delay, lag):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, manual_ratio=145,
    paddle_eps=4, eps_delay=delay, eps_lag=lag, preferences={'SubaruSNG': True})


@pytest.mark.parametrize('crank', ['brief', 'gap', 'expired', 'long', 'release', 'missing_main', 'main_off'])
def test_actual_braked_can_interruption(subaru_native_pair, tmp_path, crank):
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, preferences={'SubaruSNG': True},
    stop_resume=True, hard_stop_native_first=True, crank=crank)


@pytest.mark.parametrize(('gear', 'duration'), [(1, 33), (129, 33), (185, 33), (193, 33), (1, 45), (200, 5)])
def test_actual_crosstrek_ratio_handoff(subaru_native_pair, tmp_path, gear, duration):
  # Sam Yau (@iode), report 9092885 and PR #351. Drive, ratio, transition, ratio, Drive.
  test_actual_full_engage_brake_reverse_temporary_recovery_mainoff(
    CAR.SUBARU_IMPREZA_2020, subaru_native_pair, tmp_path, main_only=True, exit_gear=gear,
    exit_duration=duration, exit_tick=226, ratio_handoff=True, preferences={'SubaruSNG': True})
