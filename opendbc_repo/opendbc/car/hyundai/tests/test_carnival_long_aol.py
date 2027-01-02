"""Keep factory SCC until an inactive producer is current; never bypass native RX."""
import os
from unittest.mock import patch

import pytest

from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.ecu_startup import Outcome
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.radar_interface import RadarInterface
from opendbc.car.hyundai.tests.test_niro_hda2_alpha_bsm import niro_interface
from opendbc.car.hyundai.tests.test_torque_ev_startup import Keeper
from opendbc.car.hyundai.tests.test_generic_hda2_startup_lifecycle import physical_frames
from opendbc.car.hyundai.tests.test_ccnc_six import params
from opendbc.car.hyundai.values import CAR
from opendbc.car.hyundai.canfd_stock_aol import qualified_long
from opendbc.car.hyundai.torque_ev_scc import eligible as ev_scc_eligible
from opendbc.safety.tests.libsafety import libsafety_py
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.car.card import Car
from openpilot.starpilot.vehicle_startup import VehicleStartupOwner


def sorento_layout():
  from opendbc.car.hyundai.fingerprints import SORENTO_MES_CAMERA_FW
  fp = gen_empty_fingerprint()
  fp[0].update({0x100: 24, 0x500: 16})
  fp[1].update({0x40: 32, 0x100: 32, 0x130: 16, 0x1AA: 16, 0x1A0: 32, 0x1BA: 24, 0x175: 24, 0xA0: 24, 0xEA: 24})
  fp[2].update({0x110: 32, 0x362: 32})
  fw = [structs.CarParams.CarFw(ecu="adas", address=0x730, bus=1, fwVersion=b"\xf1\x00MQ4 FBL6 1.01 1.04 231206"),
        structs.CarParams.CarFw(ecu="fwdCamera", address=0x7C4, bus=1, fwVersion=SORENTO_MES_CAMERA_FW)]
  return fp, fw


def source_frames(ci, tick, *, parked=False):
  frames = physical_frames(ci, tick, parked=parked)
  if ci.CP.carFingerprint == CAR.KIA_SORENTO_2024:
    return [local_frame(0x1BA, tick // 5, 1) if frame[0] == 0x1BA else frame for frame in frames]
  return frames


def local_fw(platform=CAR.KIA_CARNIVAL_HEV_4TH_GEN):
  if platform == CAR.KIA_SORENTO_2024:
    return sorento_layout()[1]
  if platform == CAR.KIA_CARNIVAL_2025:
    return [structs.CarParams.CarFw(ecu="adas", address=0x730, bus=1, fwVersion=b"\xf1\x00KA4 FBL6 1.00 1.01 250913"),
            structs.CarParams.CarFw(ecu="fwdCamera", address=0x7C4, bus=1, fwVersion=b"\xf1\x00KA4 MFC  AT CAN LHD 1.00 1.00 99210-R0700 250324")]
  return [structs.CarParams.CarFw(ecu="adas", address=0x730, bus=1, fwVersion=b"\xf1\x00KA4 FBL6 1.00 1.04 240112"),
          structs.CarParams.CarFw(ecu="fwdCamera", address=0x7C4, bus=1, fwVersion=b"\xf1\x00KA4HMFC  AT USA LHD 1.00 1.05 99210-R0500 240305")]


@pytest.mark.parametrize("platform,unmarked,marked", [(CAR.KIA_CARNIVAL_2025, 0x20B4, 0x28B4),
                                                      (CAR.KIA_CARNIVAL_HEV_4TH_GEN, 0x20B6, 0x28B6),
                                                      (CAR.KIA_CARNIVAL_HEV_4TH_GEN, 0x20B6, 0x2CB6),
                                                      (CAR.KIA_NIRO_EV_2ND_GEN, 0x95, 0x1895)])
@pytest.mark.parametrize("scenario", (
  "left_park", "parked_refusal", "healthy_suppressed", "healthy_positive", "stale_control", "active_control", "missing_source",
  "native_mode", "cruise_fault", "stock_engaged", "disable_negative", "disable_malformed", "restore_failure", "publisher_failure"))
def test_actual_card_defers_adas_until_initialized_and_then_native_rx(platform, unmarked, marked, scenario):
  run_carnival_startup(platform, unmarked, marked, scenario)


def run_carnival_startup(platform, unmarked, marked, scenario):
  selective = scenario.startswith("selective")
  full_mute = selective and platform != CAR.KIA_SORENTO_2024
  hybrid = platform == CAR.KIA_CARNIVAL_HEV_4TH_GEN
  if scenario == "left_park" and platform != CAR.KIA_CARNIVAL_2025:
    pytest.skip("Gas Carnival startup only")
  if platform == CAR.KIA_NIRO_EV_2ND_GEN:
    stock = niro_interface(True, b"\xf1\x00SG2 ADRV 1.00 1.05 220609").CP
  elif platform == CAR.KIA_SORENTO_2024:
    fp, fw = sorento_layout()
    stock = CarInterface.get_params(platform, fp, fw, True, False, False)
  elif platform == CAR.KIA_CARNIVAL_HEV_4TH_GEN:
    fp = gen_empty_fingerprint()
    fp[1].update({0x1AA: 16, 0x130: 32, 0x105: 32, 0x175: 24, 0xA0: 24, 0xEA: 24, 0x1A0: 32, 0xFA: 8})
    fp[2].update({0x110: 32, 0x362: 32})
    fw = [structs.CarParams.CarFw(ecu='adas', address=0x730, bus=1)]
    stock = CarInterface.get_params(platform, fp, fw, True, False, False)
  else:
    stock = params(platform, hda2=True, alt_buttons=True, alpha=True, adas=True, alt_lka=True)
  if selective:
    stock.carFw = local_fw(platform)
    if platform == CAR.KIA_CARNIVAL_2025:
      stock.deprecated.enableBsm = True
  assert stock.safetyConfigs[0].safetyParam == unmarked and qualified_long(stock)
  niro = platform == CAR.KIA_NIRO_EV_2ND_GEN
  assert ev_scc_eligible(stock) == niro
  excluded = (0x1A0, 0x160) if niro else (0x1A0, 0x1CF, 0x160)
  native = libsafety_py.libsafety
  assert native.set_safety_hooks(int(structs.CarParams.SafetyModel.elm327), 1) == 0
  native.init_tests()
  now = [100_000_000_000]
  requests, emitted = [], []
  muted = [False]

  def send(frames):
    for address, data, bus in frames:
      assert native.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, data))
    emitted.extend(frames)
    if scenario == "publisher_failure" and any(data[:4] == b"\x03\x28\x83\x01" for _, data, _ in frames):
      muted[0] = True
      raise OSError("diagnostic publisher failed after possible ECU delivery")

  def query(sender, receiver, bus, addresses, commands, responses):
    command = commands[0]
    requests.append((now[0], command))

    class Query:
      def get_data(self, timeout):
        sender([(0x730, bytes([len(command)]) + command + bytes(7 - len(command)), bus)])
        if command == b"\x10\x03":
          now[0] += 51_000_000 if scenario == "selective_late_session" else 20_000_000
          return {(0x730, None): b"\x00\x32\x01\xf4"}
        if command == b"\x28\x01\xf1":
          assert selective and not full_mute
          muted[0] = True
          if scenario in ("selective_silent", "selective_restore_failure"):
            return {}
          return {(0x730, None): b"\x7f\x28\x31" if scenario == "selective_negative" else b"\x68\x01"}
        if command == b"\x28\x83\x01":
          assert not selective or full_mute
          assert timeout == .1
          if scenario in ("selective_negative", "selective_restore_failure"):
            muted[0] = True
            return {(0x730, None): b"\x7f\x28\x31"}
          if scenario == "parked_refusal":
            return {(0x730, None): b"\x7f\x28\x22"}
          muted[0] = True
          if scenario in ("disable_negative", "restore_failure"):
            if platform == CAR.KIA_CARNIVAL_2025:  # 0x22 in Park is tested separately above
              return {(0x730, None): b"\x7f\x28\x31"}
            return {(0x730, None): b"\x7f\x28\x22"}
          if scenario == "disable_malformed":
            return {(0x730, None): b"\x68"}
          return {(0x730, None): b"\x68\x03"} if scenario == "healthy_positive" else {}
        if command == b"\x28\x00\x01":
          if scenario in ("restore_failure", "parked_refusal", "selective_restore_failure"):
            return {}
          muted[0] = False
        return {(0x730, None): b""}
    return Query()

  def sleep(seconds):
    now[0] += round(seconds * 1e9)

  def update_sm(host, command, stale=False):
    message = messaging.new_message("carControl", valid=True, logMonoTime=now[0] - (151_000_000 if stale else 0))
    message.carControl = command
    panda = messaging.new_message("pandaStates", 1, valid=True, logMonoTime=now[0])
    state = panda.pandaStates[0]
    state.safetyModel, state.safetyParam = native.get_current_safety_mode(), native.get_current_safety_param()
    state.alternativeExperience = host.CP.alternativeExperience
    state.ignitionLine = True
    state.safetyRxChecksInvalid = native.safety_test_toyota_rx_summary_invalid()
    host.sm.update_msgs(now[0] / 1e9, [message.as_reader(), panda.as_reader()])

  with OpenpilotPrefix(), patch.dict(os.environ, {"SIMULATION": "0", "AOL_REPLAY_RUNTIME": "1"}), \
       patch("time.clock_gettime_ns", side_effect=lambda clock: now[0]), \
       patch("time.monotonic_ns", side_effect=lambda: now[0]), \
       patch("time.monotonic", side_effect=lambda: now[0] / 1e9), \
       patch("time.sleep", side_effect=sleep):
    saved = Params()
    for key in ("OpenpilotEnabledToggle", "AlwaysOnLateral", "AlphaLongitudinalEnabled"):
      saved.put_bool(key, key != "AlwaysOnLateral" or bool(marked & 0x800), block=True)
    if marked == 0x2CB6:
      saved.put("MainCruiseButtonControl", 16, block=True)
    holder = VehicleStartupOwner()
    prepared = holder.prepare(stock, CarInterface, (list, send), requested=True,
                              admission=lambda: True,
                              defer_until_controls=True)
    startup = holder.owner
    assert startup is not None
    startup.clock, startup.keeper_factory, startup._query = lambda: now[0] / 1e9, Keeper, query
    try:
      assert startup.outcome is Outcome.PENDING and not requests and not emitted
      assert not startup.before_control(configured=True, sources_current=True, control_current=True)
      card = Car(CI=CarInterface(prepared), RI=RadarInterface(prepared), startup_owner=startup)
      startup.admission = card.startup_diagnostic_admission
      card.params.put_bool("IsOffroad", False, block=True)
      original_cp = card.CP.to_dict()
      assert card.CP.safetyConfigs[0].safetyParam == marked and card.CP.alternativeExperience == (32 if marked & 0x800 else 0)
      assert ev_scc_eligible(card.CP) == niro
      # Explicit synthetic delayed producer: stock has not been told to stop.
      for tick in range(1, 701):
        now[0] += 10_000_000
        parked = selective or scenario == "parked_refusal" or (platform == CAR.KIA_CARNIVAL_2025 and scenario != "left_park")
        frames = source_frames(card.CI, tick, parked=parked)
        state = card.CI.update([(now[0], [f for f in frames if f[0] not in excluded])])
        if selective and tick > 640:
          traffic = local_traffic(tick) + [local_frame(0x1A0, tick, 1)] + [f for f in frames if f[0] == 0x1BA]
          if hybrid and scenario != "selective_no_power":
            traffic += power_frames(tick, 4 if scenario == "selective_ready" and tick == 700 else 3)
          startup.observe_carnival_can([(now[0], traffic)], now[0], state)
      assert state.canValid and not state.canTimeout and not state.accFaulted
      assert not requests and not muted[0] and startup.keeper is None
      if scenario == "selective_ready":
        assert startup.outcome is Outcome.STOCK_RESTART_PENDING and not emitted
        assert startup.carnival_failure["response"] == "hybrid_ready"
        for tick in range(1, 556):
          now[0] += 10_000_000
          packets = [(now[0], source_frames(startup.stock_monitor, tick, parked=True) + local_traffic(tick) + power_frames(tick, 4))]
          startup.observe_carnival_can(packets, now[0], state)
          assert startup.stock_restart_ready(packets, now[0]) == (tick >= 550)
        return
      if scenario == "selective_no_power":
        assert not startup.sources_current(card.CI, now[0]) and startup.outcome is Outcome.PENDING
      command = structs.CarControl(enabled=scenario == "active_control", latActive=scenario == "active_control").as_reader()
      if scenario == "missing_source":
        parser = card.CI.can_parsers[Bus.pt]
        parser.message_states[parser.dbc.name_to_msg["TCS"].address].timestamps.clear()
      if scenario == "cruise_fault":
        state.accFaulted = True
      if scenario == "stock_engaged":
        state.cruiseState.enabled = True
      config = card.CP.safetyConfigs[-1]
      if scenario == "native_mode":
        native.set_alternative_experience(card.CP.alternativeExperience)
        assert native.set_safety_hooks(int(config.safetyModel.raw), int(config.safetyParam)) == 0
      if scenario == "selective_aged_scc":
        startup.carnival_can.stock_scc_ns = now[0] - 35_000_000
      update_sm(card, command, stale=scenario == "stale_control")
      card.controls_update(state, command, initialize_only=True)
      assert not requests and not muted[0] and not card.ci_initialized
      if scenario == "parked_refusal" and not niro:
        card._deferred_radar_can = [(now[0], [(0x40, bytes(16) + b"\x80\x0c" + bytes(14), 1)])]
        card.controls_update(state, command)
        assert requests[1][0] - requests[0][0] == (20_000_000 if platform == CAR.KIA_CARNIVAL_2025 else 70_000_000)
        assert startup.outcome is Outcome.STOCK_RESTART_PENDING and not startup.restored
        assert not card.ci_initialized and not startup.handed_off and startup.keeper is None
        monitor = startup.stock_monitor
        assert monitor.CP.pcmCruise and not monitor.CP.openpilotLongitudinalControl
        with patch.object(card, "state_update", return_value=(state, None)), patch.object(card, "state_publish"), \
             patch.object(card, "radar_publish"), patch.object(card, "radar_update"):
          for tick in range(1, 641):
            now[0] += 10_000_000
            frames = source_frames(monitor, tick, parked=True)
            if tick <= 600:
              frames = [f for f in frames if f[0] != 0x1A0]
            card._deferred_radar_can = [(now[0], frames)]
            update_sm(card, command)
            card._step()
            if tick <= 600:
              assert saved.get_bool("AlphaLongitudinalEnabled") and not saved.get_bool("OnroadCycleRequested")
        assert saved.get_bool("AlphaLongitudinalEnabled") and saved.get_bool("OnroadCycleRequested")
        from openpilot.starpilot.car.hyundai import carnival_startup, carnival_stock_hold
        fresh = (CarInterface.get_params(platform, fp, fw, True, False, False) if platform == CAR.KIA_CARNIVAL_HEV_4TH_GEN else
                 params(platform, hda2=True, alt_buttons=True, alpha=True, adas=True, alt_lka=True))
        for _ in range(2):
          with patch("openpilot.common.swaglog.cloudlog.event") as event:
            fallback, requested = carnival_startup(fresh, True)
            details = {}
            if platform == CAR.KIA_CARNIVAL_2025:
              snapshot = event.call_args.kwargs["request_state"]
              assert snapshot["gear_alt_word16"] == 3200 and snapshot["gear"] == "park" and snapshot["standstill"]
              details["request_state"] = snapshot
            event.assert_called_once_with("carnival_stock_fallback", reason="adas_conditions_not_correct", service=0x28, response=0x22, **details)
          assert not requested and fallback.pcmCruise and not fallback.openpilotLongitudinalControl
          assert fallback.alphaLongitudinalAvailable and fallback.safetyConfigs[0].safetyParam == unmarked - 4
          assert CarInterface.startup_owner(fallback, (list, send), requested=requested) is None
        carnival_stock_hold().unlink()
        with patch("openpilot.common.swaglog.cloudlog.event") as event:
          assert carnival_startup(fresh, True) == (fresh, True)
          event.assert_not_called()
        assert not saved.get_bool("ControlsReady") and startup.stock_monitor is None
        assert card.CP.to_dict() == original_cp and not card.ci_initialized
        assert all(address == 0x730 for address, _, _ in emitted)
        return
      if scenario in ("disable_negative", "disable_malformed", "restore_failure", "publisher_failure", "parked_refusal"):
        with pytest.raises(RuntimeError, match="pending"):
          card.controls_update(state, command)
        assert startup.outcome is Outcome.ABORT_UNCERTAIN and not card.ci_initialized
        assert card.CP.to_dict() == original_cp and not startup.handed_off
        assert muted[0] == (scenario == "restore_failure")
        assert startup.restored == (scenario not in ("restore_failure", "parked_refusal"))
        return
      card.controls_update(state, command)
      if scenario == "selective_no_power":
        assert not requests and not emitted and startup.outcome is Outcome.PENDING
        return
      if scenario in ("selective_late_session", "selective_aged_scc"):
        assert [command for _, command in requests] == [b"\x10\x03", b"\x10\x01"]
        assert not startup.disable_attempted and startup.outcome is Outcome.STOCK_RESTART_PENDING
        if platform == CAR.KIA_CARNIVAL_HEV_4TH_GEN:
          assert startup.carnival_failure["response"] == ("session_unconfirmed" if scenario == "selective_late_session" else "stale_session_sources")
        assert not card.ci_initialized and not saved.get_bool("ControlsReady")
        return
      if selective:
        assert [command for _, command in requests[:2]] == [b"\x10\x03", b"\x28\x83\x01" if full_mute else b"\x28\x01\xf1"]
        assert not card.ci_initialized and startup.keeper is None and not saved.get_bool("ControlsReady")
        if scenario not in ("selective_negative", "selective_silent", "selective_restore_failure"):
          assert startup.outcome is Outcome.PENDING
          for tick in range(701, 755):
            now[0] += 10_000_000
            frames = [f for f in source_frames(card.CI, tick, parked=scenario != "selective_shift") if f[0] not in excluded]
            if scenario == "selective_rear_frozen":
              frames = [local_frame(0x1BA, 1, 1) if a == 0x1BA else (a, d, b) for a, d, b in frames]
            if scenario == "selective_rear_loss":
              frames = [f for f in frames if f[0] != 0x1BA]
            if full_mute:
              frames = [f for f in frames if f[0] != 0x1BA]
            elif scenario != "selective_missing":
              frames += local_traffic(701 if scenario == "selective_frozen" else tick)
            if scenario == "selective_acan_return" and tick == 710:
              frames.append(local_frame(0x100, tick))
            if scenario == "selective_rear_return" and tick == 710:
              frames.append(local_frame(0x1BA, tick, 1))
            if scenario == "selective_competing" and tick == 710:
              frames.append(local_frame(0x1A0, tick, 1))
            card._deferred_radar_can = [(now[0], frames)]
            state = card.CI.update(card._deferred_radar_can)
            update_sm(card, command)
            with patch.object(card, "state_update", return_value=(state, None)), patch.object(card, "state_publish"), \
                 patch.object(card, "radar_publish"), patch.object(card, "radar_update"):
              card._step()
            card.controls_update(state, command)
            if startup.outcome is not Outcome.PENDING:
              break
            assert not card.ci_initialized and not saved.get_bool("ControlsReady")
        if scenario != "selective_positive":
          assert startup.outcome is Outcome.STOCK_RESTART_PENDING
          assert startup.restored == (scenario != "selective_restore_failure")
          assert muted[0] == (scenario == "selective_restore_failure")
          assert not card.ci_initialized and not saved.get_bool("ControlsReady")
          assert all(a == 0x730 for a, _, _ in emitted)
          assert saved.get_bool("AlphaLongitudinalEnabled") and startup.keeper is None
          if scenario == "selective_frozen":
            assert tick == 702
          elif scenario == "selective_missing":
            assert tick == 706
          elif scenario == "selective_rear_loss":
            assert tick == 711
          if platform in (CAR.KIA_CARNIVAL_HEV_4TH_GEN, CAR.KIA_CARNIVAL_2025, CAR.KIA_SORENTO_2024):
            failure = startup.carnival_failure
            refused = scenario == "selective_negative" or (full_mute and scenario == "selective_restore_failure")
            assert failure["nrc"] == (0x31 if refused else None)
            assert 0 < failure["attempt_boot_ms"] <= now[0] // 1_000_000
            assert failure["frozen"] == {"selective_frozen": 0x100, "selective_rear_frozen": 0x1BA}.get(scenario)
            if platform == CAR.KIA_SORENTO_2024:
              assert failure["rear_lost"] == (scenario == "selective_rear_loss")
              assert failure["conflict_addr"] == (0x1A0 if scenario == "selective_competing" else None)
            assert failure["expired"] == (0x100 if scenario == "selective_missing" else None)
            assert failure["conflict"] == (scenario in ("selective_competing", "selective_acan_return", "selective_rear_return"))
            assert failure["restored"] == startup.restored
            assert failure["parked"] == (scenario != "selective_shift")
            if scenario == "selective_frozen" and platform in (CAR.KIA_CARNIVAL_HEV_4TH_GEN, CAR.KIA_SORENTO_2024):
              from openpilot.starpilot.car.hyundai import carnival_startup, carnival_stock_hold
              monitor = startup.stock_monitor
              with patch.object(card, "state_update", return_value=(state, None)), patch.object(card, "state_publish"), \
                   patch.object(card, "radar_publish"), patch.object(card, "radar_update"):
                for tick in range(1, 556):
                  now[0] += 10_000_000
                  card._deferred_radar_can = [(now[0], source_frames(monitor, tick, parked=True) + local_traffic(tick))]
                  update_sm(card, command)
                  card._step()
                  if saved.get_bool("OnroadCycleRequested"):
                    break
              assert tick >= 550 and saved.get_bool("OnroadCycleRequested") and saved.get_bool("AlphaLongitudinalEnabled")
              try:
                with patch("openpilot.common.swaglog.cloudlog.event") as event:
                  fresh = CarInterface.get_params(platform, fp, fw, True, False, False)
                  fresh.carFw = local_fw(platform)
                  fallback, requested = carnival_startup(fresh, True)
                  assert not requested and fallback.pcmCruise
                  name = "sorento_stock_fallback" if platform == CAR.KIA_SORENTO_2024 else "carnival_stock_fallback"
                  event.assert_called_once_with(name, reason="selective_takeover_unconfirmed", request_state=failure)
              finally:
                carnival_stock_hold().unlink(missing_ok=True)
          if scenario == "selective_negative":
            from openpilot.starpilot.car.hyundai import carnival_startup, carnival_stock_hold
            monitor = startup.stock_monitor
            for tick in range(1, 556):
              now[0] += 10_000_000
              packets = [(now[0], source_frames(monitor, tick, parked=True) + local_traffic(tick))]
              startup.observe_carnival_can(packets, now[0], state)
              ready = startup.stock_restart_ready(packets, now[0])
              if tick < 550:
                assert not ready
            assert ready
            carnival_stock_hold().touch()
            try:
              if platform == CAR.KIA_CARNIVAL_2025:
                fresh = params(platform, hda2=True, alt_buttons=True, alpha=True, adas=True, alt_lka=True)
                fresh.deprecated.enableBsm = True
              else:
                fresh = CarInterface.get_params(platform, fp, fw, True, False, False)
              fresh.carFw = local_fw(platform)
              fallback, requested = carnival_startup(fresh, True)
              assert not requested and fallback.to_dict() == monitor.CP.to_dict()
            finally:
              carnival_stock_hold().unlink()
          return
        assert tick == (725 if full_mute else 740)
      elif not scenario.startswith("healthy"):
        assert not requests and not muted[0] and not card.ci_initialized
        assert startup.outcome is Outcome.PENDING and card.CP.to_dict() == original_cp
        return
      assert [command for _, command in requests] == [b"\x10\x03", b"\x28\x01\xf1" if selective and not full_mute else b"\x28\x83\x01"]
      assert requests[1][0] - requests[0][0] == (20_000_000 if selective or platform == CAR.KIA_CARNIVAL_2025 else 70_000_000)
      assert muted[0] and card.ci_initialized and startup.outcome is Outcome.SENT_UNCONFIRMED
      assert startup.keeper.started and not startup.handed_off
      # No SCC while native is diagnostic, mismatched, or awaiting RX health.
      emitted.clear()
      card.controls_update(state, command)
      assert not emitted and not startup.handed_off
      native.set_alternative_experience(card.CP.alternativeExperience)
      assert native.set_safety_hooks(int(config.safetyModel.raw), int(config.safetyParam)) == 0
      native.init_tests()
      update_sm(card, command)
      card.controls_update(state, command)
      assert not emitted and not startup.handed_off
      for tick in range(741 if selective else 701, 851 if selective else 811):
        now[0] += 10_000_000
        frames = [f for f in source_frames(card.CI, tick) if f[0] not in excluded and not (full_mute and f[0] == 0x1BA)]
        state = card.CI.update([(now[0], frames)])
        if full_mute:
          startup.observe_carnival_can([(now[0], frames)], now[0], state)
          assert state.canValid and not state.leftBlindspot and not state.rightBlindspot
        elif selective:
          local = local_traffic(tick)
          for address, data, bus in local:
            assert native.safety_fwd_hook(bus, address) == 2
            assert not native.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, data))
          startup.observe_carnival_can([(now[0], frames + local + [(a, d, 130) for a, d, _ in local])], now[0], state)
        native.set_timer(tick * 10_000)
        for address, data, bus in frames:
          native.safety_rx_hook(libsafety_py.make_CANPacket(address, bus, data))
        if tick % 100 == 0:
          native.safety_tick()
      assert native.safety_config_valid()
      update_sm(card, command)
      captured = []

      def publish(frames, valid=True):
        if valid:
          send(frames)
          card.vehicle_startup.sent(frames, valid=valid)
          captured.extend(frames)

      with patch.object(card, "publish_sendcan", side_effect=publish):
        card.controls_update(state, command)
      assert any(address == 0x1A0 and bus == 1 for address, _, bus in captured)
      decoder = card.CI.can_parsers[Bus.pt]
      decoder.update((now[0], captured))
      scc = decoder.vl['SCC_CONTROL']
      assert scc['ACCMode'] == 0 and scc['aReqRaw'] == 0 and scc['aReqValue'] == 0
      assert startup.handed_off and not startup.keeper.started
      if selective:
        assert not any(a in (0x100, 0x500) for a, _, _ in captured)
        if full_mute:
          assert {0x161, 0x162, 0x1E5, 0x1EA, 0x200, 0x345, 0x38C, 0x1DA} <= {a for a, _, bus in captured if bus == 1}
          assert not any(a in (0x51, 0x1BA) for a, _, _ in captured)
        startup.observe_carnival_can([(now[0], [local_frame(0x1A0, 1, 1)])], now[0], state)
        assert not state.canValid and not startup.sources_current(card.CI, now[0])
      assert not native.get_controls_allowed() and native.aol_get_permission_mask() == 0
      assert card.CP.to_dict() == original_cp
    finally:
      holder.close()


@pytest.mark.parametrize("platform,word", [(CAR.KIA_CARNIVAL_2025, 0x28B0), (CAR.KIA_SORENTO_2024, 0x8B0)])
def test_refused_takeover_preserves_exact_stock_aol_and_sends_no_disable(platform, word):
  from opendbc.car.hyundai.ioniq6_handoff import TimestampedCanPacket
  from opendbc.car.hyundai.generic_hda2_startup import GenericHDA2Startup
  from opendbc.car.hyundai.canfd_stock_aol import qualified as stock_qualified

  if platform == CAR.KIA_SORENTO_2024:
    fp, fw = sorento_layout()
    cp = CarInterface.get_params(platform, fp, fw, True, False, False)
    cp.carFw = fw
  else:
    cp = params(platform, hda2=True, alt_buttons=True, alpha=True, adas=True, alt_lka=True)
  now, tick, emitted = [100_000_000_000], [0], []
  startup = None

  def receive():
    tick[0] += 1
    now[0] += 10_000_000
    return [TimestampedCanPacket(source_frames(startup.ci, tick[0]), now[0])]

  with patch('time.clock_gettime_ns', side_effect=lambda clock: now[0]), \
       patch('time.monotonic', side_effect=lambda: now[0] / 1e9), patch('time.sleep'):
    startup = GenericHDA2Startup(cp, (receive, emitted.extend), clock=lambda: now[0] / 1e9, keeper_factory=Keeper)
    prepared = startup.prepare_when_controls_ready(admission=lambda: False)
    assert not prepared.openpilotLongitudinalControl and prepared.pcmCruise and not emitted
    ci = CarInterface(prepared)
    try:
      startup.configure(ci)
      assert startup.ready and ci.CS.out.canValid and startup.sources_current(ci, now[0])
      ci.CP.safetyConfigs[0].safetyParam |= 0x800
      assert ci.CP.safetyConfigs[0].safetyParam == word and stock_qualified(ci.CP, marked_only=True)
      startup.finalize_aol_configuration(ci)
      startup.seal_publication()
      assert startup.prepared_for(ci.CP) and not emitted
      assert startup.outcome is Outcome.STOCK_UNTOUCHED and startup.keeper is None
    finally:
      startup.close()


@pytest.mark.parametrize("condition", ("park", "drive", "missing", "stale"))
def test_gas_carnival_selects_stock_before_publication_unless_parked(condition):
  from opendbc.car.hyundai.ecu_startup import stock_copy
  from opendbc.car.hyundai.ioniq6_handoff import TimestampedCanPacket
  from openpilot.starpilot.car.hyundai import carnival_startup

  cp = params(CAR.KIA_CARNIVAL_2025, hda2=True, alt_buttons=True, alpha=True, adas=True, alt_lka=True)
  ci = CarInterface(stock_copy(cp))
  ci.update([])  # register lazy CAN subscriptions before generating synthetic factory frames
  now = 100_000_000_000
  tick = 0

  def receive(wait):
    nonlocal tick
    tick += 1
    if condition == "missing":
      return []
    stamp = now + tick * 10_000_000 - (1_000_000_000 if condition == "stale" else 0)
    return [TimestampedCanPacket(source_frames(ci, tick, parked=condition != "drive"), stamp)]

  with OpenpilotPrefix(), patch("time.clock_gettime_ns", side_effect=lambda _: now + tick * 10_000_000):
    assert carnival_startup(cp, False, receive) == (cp, False) and tick == 0
    selected, requested = carnival_startup(cp, True, receive)
    assert requested == (condition == "park")
    assert selected.to_dict() == (cp if requested else ci.CP).to_dict()
    assert cp.openpilotLongitudinalControl


def local_frame(address, counter, bus=0):
  from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
  data = bytearray({0x100: 24, 0x500: 16, 0x1A0: 32, 0x1BA: 24}[address])
  data[2] = counter % 256
  data[:2] = hkg_can_fd_checksum(address, None, data).to_bytes(2, 'little')
  return address, bytes(data), bus


@pytest.mark.parametrize("fault", ("none", "receipt_first", "scc", "lfa", "no_return", "wrong_return", "bad_crc", "bad_counter", "wrong_bus",
                                   "wrong_length", "stale", "pre_ack", "future"))
def test_carnival_local_can_requires_live_motion_and_camera_forwarding(fault):
  from opendbc.car.hyundai.generic_hda2_startup import CarnivalLocalCan
  start = 10_000_000_000
  local = CarnivalLocalCan(start)
  for tick in range(1, 22):
    now = start + tick * 10_000_000
    frames = [local_frame(0x100, tick)]
    if tick in (1, 21):
      _, data, _ = local_frame(0x500, 255 if tick == 1 or fault == "bad_counter" else 0)
      if fault == "bad_crc":
        data = bytes([data[0] ^ 1]) + data[1:]
      if fault == "wrong_length":
        data = data[:8]
      frames.append((0x500, data, 1 if fault == "wrong_bus" else 0))
    if fault != "no_return":
      frames += [(addr, data if fault != "wrong_return" else data[:-1] + b"\x01", 130) for addr, data, _ in frames]
    if fault == "receipt_first":
      frames.reverse()
    if tick == 4 and fault in ("scc", "lfa"):
      frames.append((0x1A0 if fault == "scc" else 0x12A, b"", 1))
    stamp = start if fault == "pre_ack" else now + int(fault == "future")
    local.observe([(stamp, frames)], now)
  assert local.current(now + (51_000_000 if fault == "stale" else 0), split=True) == (fault in ("none", "receipt_first"))
  if fault in ("no_return", "wrong_return"):
    assert local.current(now)


def power_frames(counter, state=3):
  from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
  frames = []
  for address, length, index in ((0x14A, 24, 13), (0x2FA, 32, 14)):
    data = bytearray(length)
    data[2], data[index] = counter % 256, state << 5
    data[:2] = hkg_can_fd_checksum(address, None, data).to_bytes(2, 'little')
    frames.append((address, bytes(data), 1))
  return frames


def local_traffic(tick):
  return [local_frame(0x100, tick)] + ([local_frame(0x500, tick // 20)] if tick % 20 == 0 else [])


@pytest.mark.parametrize("platform,word", [(CAR.KIA_SORENTO_2024, 0xB4)])
@pytest.mark.parametrize("scenario", ("selective_positive", "selective_negative", "selective_silent",
                                      "selective_missing", "selective_frozen", "selective_competing"))
def test_carnival_local_can_startup(platform, word, scenario):
  run_carnival_startup(platform, word, word | 0x800, scenario)


@pytest.mark.parametrize("aol", (0, 0x800))
@pytest.mark.parametrize("scenario", ("selective_positive", "selective_negative", "selective_competing", "selective_acan_return",
                                      "selective_rear_return", "selective_shift", "selective_restore_failure"))
def test_gas_carnival_full_mute_startup(scenario, aol):
  run_carnival_startup(CAR.KIA_CARNIVAL_2025, 0x20B4, 0x20B4 | aol, scenario)


@pytest.mark.parametrize("marked", (0x20B6, 0x28B6, 0x2CB6))
@pytest.mark.parametrize("scenario", ("selective_positive", "selective_negative", "selective_competing", "selective_acan_return",
                                      "selective_rear_return", "selective_ready", "selective_no_power"))
def test_hybrid_carnival_full_mute_startup(scenario, marked):
  run_carnival_startup(CAR.KIA_CARNIVAL_HEV_4TH_GEN, 0x20B6, marked, scenario)


@pytest.mark.parametrize("change", ("none", "ready", "missing", "stale", "frozen", "bad_crc", "wrong_length", "other_state"))
@pytest.mark.parametrize("index", (0, 1))
def test_hybrid_requires_accessory_from_both_power_messages(change, index):
  from opendbc.car.hyundai.generic_hda2_startup import CarnivalLocalCan
  local = CarnivalLocalCan(require_accessory=True)
  start = 10_000_000_000
  for tick in range(1, 42):
    now = start + tick * 10_000_000
    power = power_frames(tick)
    address, data, bus = power[index]
    if change in ("ready", "other_state"):
      power[index] = power_frames(tick, 4 if change == "ready" else 2)[index]
    elif change == "missing" or (change == "stale" and tick > 1):
      del power[index]
    elif change == "frozen":
      power[index] = power_frames(1)[index]
    elif change == "bad_crc":
      power[index] = (address, bytes([data[0] ^ 1]) + data[1:], bus)
    elif change == "wrong_length":
      power[index] = (address, data[:-1], bus)
    local.observe([(now, local_traffic(tick) + [local_frame(0x1A0, tick, 1)] + power)], now)
  assert local.current(now) == (change == "none")
  assert local.ready() == (change == "ready")


def test_petrol_fbl6_requires_rear_warnings_before_takeover():
  run_carnival_startup(CAR.KIA_SORENTO_2024, 0xB4, 0x8B4, "selective_rear_loss")


@pytest.mark.parametrize("address,bus", [(a, 1) for a in (0x12A, 0x160, 0x161, 0x162, 0x1A0, 0x1BA, 0x1DA, 0x1E0, 0x1E5, 0x1EA,
                                                         0x200, 0x345, 0x38C)] + [(0x100, 0), (0x500, 0)])
def test_full_mute_rejects_every_returning_factory_message(address, bus):
  from opendbc.car.hyundai.generic_hda2_startup import CarnivalLocalCan
  local = CarnivalLocalCan(1_000, full_mute=True)
  local.observe([(900, [(address, b"", bus)]), (1_100, [(address, b"", bus + 128), (0x100, b"", 1), (0x36A, b"", 1)])], 1_200)
  assert local.current(1_200)
  local.observe([(1_300, [(address, b"", bus)])], 1_400)
  assert not local.current(1_400) and local.conflict_addr == address


@pytest.mark.parametrize("scenario", ("selective_late_session", "selective_aged_scc", "selective_shift", "selective_restore_failure"))
def test_carnival_hybrid_parked_handoff(scenario):
  run_carnival_startup(CAR.KIA_CARNIVAL_HEV_4TH_GEN, 0x20B6, 0x28B6, scenario)


def test_gas_carnival_selective_firmware_pair():
  from opendbc.car.hyundai.ecu_startup import stock_copy
  from opendbc.car.hyundai.generic_hda2_startup import carnival_local_can, carnival_replaces_adas

  cp = params(CAR.KIA_CARNIVAL_2025, hda2=True, alt_buttons=True, alpha=True, adas=True, alt_lka=True)
  cp.deprecated.enableBsm = True
  cp.carFw = local_fw(CAR.KIA_CARNIVAL_2025)
  assert carnival_local_can(cp) and carnival_replaces_adas(cp)
  ci = CarInterface(cp)
  assert ci.can_parsers[Bus.pt].message_states[0x1BA].ignore_alive and ci.CC.carnival_replaces_adas
  assert not carnival_replaces_adas(stock_copy(cp))
  for index in (0, 1):
    cp.carFw = local_fw(CAR.KIA_CARNIVAL_2025)
    cp.carFw[index].fwVersion = b"other"
    assert not carnival_replaces_adas(cp) and not CarInterface(cp).CC.carnival_replaces_adas


def test_hybrid_replaces_adas_only_on_the_exact_firmware_pair():
  from opendbc.car.hyundai.generic_hda2_startup import carnival_local_can, carnival_replaces_adas

  fp, fw = sorento_layout()
  sorento = CarInterface.get_params(CAR.KIA_SORENTO_2024, fp, fw, True, False, False)
  sorento.carFw = fw
  assert carnival_local_can(sorento) and not carnival_replaces_adas(sorento)
  fp = gen_empty_fingerprint()
  fp[1].update({0x1AA: 16, 0x130: 32, 0x105: 32, 0x175: 24, 0xA0: 24, 0xEA: 24, 0x1A0: 32, 0xFA: 8})
  fp[2].update({0x110: 32, 0x362: 32})
  hybrid = CarInterface.get_params(CAR.KIA_CARNIVAL_HEV_4TH_GEN, fp, [structs.CarParams.CarFw(ecu="adas", address=0x730, bus=1)],
                                   True, False, False)
  hybrid.carFw = local_fw()
  assert carnival_local_can(hybrid) and carnival_replaces_adas(hybrid) and CarInterface(hybrid).CC.carnival_replaces_adas
  for index in (0, 1):
    hybrid.carFw = local_fw()
    hybrid.carFw[index].fwVersion = b"other"
    assert not carnival_replaces_adas(hybrid) and not CarInterface(hybrid).CC.carnival_replaces_adas


def test_sorento_mes_long_requires_exact_pair_and_topology():
  from opendbc.car.hyundai.canfd_stock_aol import qualified as stock_qualified
  from opendbc.car.hyundai.generic_hda2_startup import qualified
  from opendbc.car.hyundai.ecu_startup import stock_copy

  fp, fw = sorento_layout()

  def select(enabled=True, release=False):
    cp = CarInterface.get_params(CAR.KIA_SORENTO_2024, fp, fw, enabled, release, False)
    cp.carFw = fw
    return cp

  cp = select()
  assert qualified(cp) and qualified_long(cp) and not ev_scc_eligible(cp)
  assert cp.safetyConfigs[0].safetyParam == 0xB4
  ci = CarInterface(cp)
  assert ci.CS.gear_msg_canfd == "GEAR_SHIFTER"
  pt = ci.can_parsers[Bus.pt].message_states
  assert pt[0x130].frequency == 100 and pt[0x1AA].frequency == 50 and pt[0x1BA].frequency == 20
  assert not pt[0x1A0].frequency > 0 and 0x1CF not in pt
  stock = select(False)
  assert stock.to_dict() == stock_copy(cp).to_dict()
  assert stock_qualified(stock) and stock.alphaLongitudinalAvailable
  assert not CarInterface.startup_required(stock)
  assert select(release=True).pcmCruise and not select(release=True).alphaLongitudinalAvailable
  for bus, addr in ((0, 0x100), (0, 0x500), (1, 0x130), (1, 0x1AA), (1, 0x1BA), (1, 0x1A0), (2, 0x110), (2, 0x362)):
    length = fp[bus].pop(addr)
    assert select().pcmCruise and not select().alphaLongitudinalAvailable
    fp[bus][addr] = length
  for addr in (0x1CF, 0x105, 0x35, 0xFA):
    fp[1][addr] = 8
    assert select().pcmCruise and not select().alphaLongitudinalAvailable
    del fp[1][addr]
  camera = fw.pop()
  assert select().pcmCruise and not select().alphaLongitudinalAvailable
  fw.append(camera)
  fw.append(local_fw(CAR.KIA_CARNIVAL_2025)[0])
  assert select().pcmCruise and not select().alphaLongitudinalAvailable
  cp.carFw = fw
  assert not qualified(cp)


@pytest.mark.parametrize("scenario", ("selective_rear_frozen", "selective_shift", "selective_restore_failure", "selective_late_session", "selective_positive",
                                      "selective_frozen", "selective_negative", "selective_rear_loss", "selective_competing"))
def test_sorento_selective_without_aol(scenario):
  run_carnival_startup(CAR.KIA_SORENTO_2024, 0xB4, 0xB4, scenario)
