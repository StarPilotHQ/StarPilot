"""Keep factory SCC until an inactive producer is current; never bypass native RX."""
import os
from unittest.mock import patch

import pytest

from opendbc.car import Bus, structs
from opendbc.car.hyundai.ecu_startup import Outcome
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.radar_interface import RadarInterface
from opendbc.car.hyundai.tests.test_niro_hda2_alpha_bsm import niro_interface
from opendbc.car.hyundai.tests.test_torque_ev_startup import Keeper
from opendbc.car.hyundai.tests.test_generic_hda2_startup_lifecycle import physical_frames as source_frames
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


@pytest.mark.parametrize("platform,unmarked,marked", [(CAR.KIA_CARNIVAL_2025, 0x20B4, 0x28B4),
                                                      (CAR.KIA_CARNIVAL_HEV_4TH_GEN, 0x20B6, 0x28B6),
                                                      (CAR.KIA_CARNIVAL_HEV_4TH_GEN, 0x20B6, 0x2CB6),
                                                      (CAR.KIA_NIRO_EV_2ND_GEN, 0x95, 0x1895)])
@pytest.mark.parametrize("scenario", (
  "left_park", "parked_refusal", "healthy_suppressed", "healthy_positive", "stale_control", "active_control", "missing_source",
  "native_mode", "cruise_fault", "stock_engaged", "disable_negative", "disable_malformed", "restore_failure", "publisher_failure"))
def test_actual_card_defers_adas_until_initialized_and_then_native_rx(platform, unmarked, marked, scenario):
  if scenario == "left_park" and platform != CAR.KIA_CARNIVAL_2025:
    pytest.skip("Gas Carnival startup only")
  if platform == CAR.KIA_NIRO_EV_2ND_GEN:
    stock = niro_interface(True, b"\xf1\x00SG2 ADRV 1.00 1.05 220609").CP
  elif platform == CAR.KIA_CARNIVAL_HEV_4TH_GEN:
    from opendbc.car import gen_empty_fingerprint
    fp = gen_empty_fingerprint()
    fp[1].update({0x1AA: 16, 0x130: 32, 0x105: 32, 0x175: 24, 0xA0: 24, 0xEA: 24, 0x1A0: 32, 0xFA: 8})
    fp[2].update({0x110: 32, 0x362: 32})
    fw = [structs.CarParams.CarFw(ecu='adas', address=0x730, bus=1)]
    stock = CarInterface.get_params(platform, fp, fw, True, False, False)
  else:
    stock = params(platform, hda2=True, alt_buttons=True, alpha=True, adas=True, alt_lka=True)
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
          now[0] += 20_000_000  # Recorded session response delay
          return {(0x730, None): b"\x00\x32\x01\xf4"}
        if command == b"\x28\x83\x01":
          assert timeout == .1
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
          if scenario in ("restore_failure", "parked_refusal"):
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
      saved.put_bool(key, True, block=True)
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
      assert card.CP.safetyConfigs[0].safetyParam == marked and card.CP.alternativeExperience == 32
      assert ev_scc_eligible(card.CP) == niro
      # Explicit synthetic delayed producer: stock has not been told to stop.
      for tick in range(1, 701):
        now[0] += 10_000_000
        parked = scenario == "parked_refusal" or (platform == CAR.KIA_CARNIVAL_2025 and scenario != "left_park")
        frames = source_frames(card.CI, tick, parked=parked)
        state = card.CI.update([(now[0], [f for f in frames if f[0] not in excluded])])
      assert state.canValid and not state.canTimeout and not state.accFaulted
      assert not requests and not muted[0] and startup.keeper is None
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
      if not scenario.startswith("healthy"):
        assert not requests and not muted[0] and not card.ci_initialized
        assert startup.outcome is Outcome.PENDING and card.CP.to_dict() == original_cp
        return
      assert [command for _, command in requests] == [b"\x10\x03", b"\x28\x83\x01"]
      assert requests[1][0] - requests[0][0] == (20_000_000 if platform == CAR.KIA_CARNIVAL_2025 else 70_000_000)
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
      for tick in range(701, 811):
        now[0] += 10_000_000
        frames = [f for f in source_frames(card.CI, tick) if f[0] not in excluded]
        state = card.CI.update([(now[0], frames)])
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
      assert not native.get_controls_allowed() and native.aol_get_permission_mask() == 0
      assert card.CP.to_dict() == original_cp
    finally:
      holder.close()


def test_refused_takeover_preserves_exact_stock_aol_and_sends_no_disable():
  from opendbc.car.hyundai.ioniq6_handoff import TimestampedCanPacket
  from opendbc.car.hyundai.generic_hda2_startup import GenericHDA2Startup
  from opendbc.car.hyundai.canfd_stock_aol import qualified as stock_qualified

  cp = params(CAR.KIA_CARNIVAL_2025, hda2=True, alt_buttons=True, alpha=True, adas=True, alt_lka=True)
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
      assert ci.CP.safetyConfigs[0].safetyParam == 0x28B0 and stock_qualified(ci.CP, marked_only=True)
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
