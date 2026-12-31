"""Private MQB final-factory, intent and serialized receipt qualification."""
from types import SimpleNamespace
import pytest
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.volkswagen.interface import CarInterface
from opendbc.car.volkswagen.stock_aol import MQB_CARS, qualified
from openpilot.starpilot.aol.vehicle import policy_for, native_matches_cp
from openpilot.starpilot.car.volkswagen.aol import VolkswagenStockCardIntent
from openpilot.starpilot.aol.intent import AolSettings
from openpilot.starpilot.aol.runtime import current_native, decide_axes
from openpilot.starpilot.aol.wire import SafetyState, IntentState, encode_safety, encode_intent, decode_intent


def params(identity, manual=False, alpha=False, gateway=False):
  fp = gen_empty_fingerprint()
  if not manual:
    fp[0][0xAD] = 8
  if gateway:
    fp[1][0xFD] = 8
  return CarInterface.get_params(identity, fp, [], alpha, False, False)

@pytest.mark.parametrize("identity", sorted(MQB_CARS))
@pytest.mark.parametrize("manual", (False, True))
@pytest.mark.parametrize("gateway", (False, True))
def test_factory_exact_marked_words_and_stock_long_separation(identity, manual, gateway):
  cp = params(identity, manual, gateway=gateway)
  assert qualified(cp)
  policy = policy_for(cp)
  assert policy.intent_supported and policy.normal_runtime_supported
  cp.alternativeExperience |= policy.alternative_experience_addition
  cp.safetyConfigs[0].safetyParam |= policy.safety_param_addition
  assert cp.safetyConfigs[0].safetyParam == (24 if manual else 8)
  assert qualified(cp, marked_only=True)
  assert native_matches_cp(cp, 15, 24 if manual else 8)
  assert not cp.openpilotLongitudinalControl and cp.pcmCruise
  long_cp = params(identity, manual, alpha=True, gateway=gateway)
  long_policy = policy_for(long_cp)
  assert long_policy.intent_supported == gateway
  if gateway:
    long_cp.alternativeExperience |= long_policy.alternative_experience_addition
    long_cp.safetyConfigs[0].safetyParam |= long_policy.safety_param_addition
    assert long_cp.safetyConfigs[0].safetyParam == (25 if manual else 9)
    assert native_matches_cp(long_cp, 15, 25 if manual else 9)
    assert long_cp.openpilotLongitudinalControl and not long_cp.pcmCruise
    assert params(identity, manual, alpha=True, gateway=True).safetyConfigs[0].safetyParam == 1
    # Recorded routes from the gateway isolation trial still need to replay.
    legacy = structs.CarParams(**long_cp.to_dict())
    legacy.safetyConfigs[0].safetyParam |= 0x40
    assert native_matches_cp(legacy, 15, 0x59 if manual else 0x49)
  for field, bad in (("passive", True), ("dashcamOnly", True), ("notCar", True), ("flags", 1 << 20),
                     ("alternativeExperience", 33), ("transmissionType", structs.CarParams.TransmissionType.unknown)):
    altered = structs.CarParams(**cp.to_dict())
    setattr(altered, field, bad)
    assert not qualified(altered)
  assert not qualified(None) and not qualified(SimpleNamespace(brand="volkswagen"))

@pytest.mark.parametrize("manual", (False, True))
def test_intent_main_brake_temporary_fault_and_current_serialized_native_receipt(manual):
  identity = sorted(MQB_CARS)[0]
  cp = params(identity, manual)
  policy = policy_for(cp)
  cp.alternativeExperience = 32
  cp.safetyConfigs[0].safetyParam |= policy.safety_param_addition
  settings = AolSettings(True, 5., 0, 9, (0, 0, 0), (0, 0, 0))
  owner = VolkswagenStockCardIntent(cp, settings)
  cs = structs.CarState(canValid=True, canTimeout=False, gearShifter=structs.CarState.GearShifter.drive,
                        vEgo=20., standstill=False, buttonEvents=[])
  now = 1_000_000_000
  for tick, main in enumerate((True, False, True, True)):
    cs.cruiseState.available = main
    owner.update(cs, now_ns=now + tick * 10_000_000)
  assert owner.allowed_latch
  wire = encode_intent(IntentState("card", 1, now, now, now + 200_000_000,
                                  *owner.output(cs), True, owner.allowed_latch))
  intent = decode_intent(wire)
  assert intent is not None and intent.allowedLatch
  native_wire = encode_safety(SafetyState(1, True, now, now + 200_000_000, 15,
    cp.safetyConfigs[0].safetyParam, True, False, True, False, "panda", "drive"))
  sm = SimpleNamespace(seen={"aolSafetyWire": True}, valid={"aolSafetyWire": True},
    logMonoTime={"aolSafetyWire": now}, __getitem__=None)
  class SM:
    seen = sm.seen
    valid = sm.valid
    alive = {"aolSafetyWire": True}
    logMonoTime = sm.logMonoTime
    def __getitem__(self, key):
      return native_wire
  native = current_native(SM(), cp, now_ns=now, axis_session_id="drive")
  assert native is not None
  assert current_native(SM(), cp, now_ns=now, axis_session_id="other") is None
  assert current_native(SM(), cp, now_ns=now + 200_000_001, axis_session_id="drive") is None
  for brake, speed, temporary, expected in ((False, 20., False, True), (True, 3., False, False),
                                          (True, 20., False, True), (False, 20., True, False)):
    cs.brakePressed, cs.vEgo, cs.steerFaultTemporary = brake, speed, temporary
    decision = decide_axes(standard_lateral=False, standard_longitudinal=False, intent=intent, native=native,
      car_state=cs, initialized=True, model_ready=True, no_entry=False, immediate_disable=False,
      dm_lockout=False, pause_brake_mps=settings.pause_brake_mps)
    assert decision.lateral_active == expected
    assert not decision.longitudinal_active
  cs.steerFaultTemporary = False
  cs.buttonEvents = [structs.CarState.ButtonEvent(type=structs.CarState.ButtonEvent.Type.cancel, pressed=True)]
  owner.update(cs, now_ns=now + 50_000_000)
  # Unassigned Cancel ends cruise, not separately armed lateral intent.
  assert owner.allowed_latch
  cs.buttonEvents = []
  cs.cruiseState.available = False
  owner.update(cs, now_ns=now + 60_000_000)
  # MAIN off must still revoke the lateral latch.
  assert not owner.allowed_latch


@pytest.mark.parametrize('manual', (False, True))
def test_gateway_long_profile_rejects_changed_identity_bus_and_safety_context(manual):
  from opendbc.car.volkswagen.long_aol import qualified as long_qualified
  cp = params(sorted(MQB_CARS)[0], manual, alpha=True, gateway=True)
  policy = policy_for(cp)
  assert policy.intent_supported
  cp.alternativeExperience = 32
  cp.safetyConfigs[0].safetyParam |= policy.safety_param_addition
  assert long_qualified(cp, marked_only=True)
  changes = (
    ('passive', True), ('notCar', True), ('dashcamOnly', True), ('flags', 1 << 20),
    ('networkLocation', structs.CarParams.NetworkLocation.fwdCamera),
    ('brand', 'toyota'),
    ('transmissionType', structs.CarParams.TransmissionType.unknown),
    ('steerControlType', structs.CarParams.SteerControlType.angle),
    ('openpilotLongitudinalControl', False), ('pcmCruise', True),
    ('alphaLongitudinalAvailable', False), ('alternativeExperience', 33),
  )
  for field, value in changes:
    altered = structs.CarParams(**cp.to_dict())
    setattr(altered, field, value)
    assert not long_qualified(altered), field
    assert not policy_for(altered).intent_supported, field
  for word in (0, 1, 8, 24, 25 if not manual else 9, 0x8009):
    altered = structs.CarParams(**cp.to_dict())
    altered.safetyConfigs[0].safetyParam = word
    assert not long_qualified(altered)
  altered = structs.CarParams(**cp.to_dict())
  altered.safetyConfigs = [structs.CarParams.SafetyConfig(safetyModel=structs.CarParams.SafetyModel.noOutput, safetyParam=1),
                           *altered.safetyConfigs]
  assert not long_qualified(altered)
  altered = structs.CarParams(**cp.to_dict())
  altered.safetyConfigs[0].safetyModel = structs.CarParams.SafetyModel.volkswagenMeb
  assert not long_qualified(altered)


@pytest.mark.parametrize("case", ("queued", "empty", "withdrawn", "invalid", "future", "old", "expires", "cancel", "override",
                                   "gas", "brake", "parking", "fault", "can", "slot", "stock", "unmarked", "session", "denied", "unacked"))
def test_gateway_first_acc_slot_uses_only_fresh_approved_control(case, monkeypatch):
  from unittest.mock import Mock
  from openpilot.cereal import messaging
  from openpilot.selfdrive.car import card

  cp = params(sorted(MQB_CARS)[0], alpha=case != "stock", gateway=True)
  if case != "unmarked":
    cp.safetyConfigs[0].safetyParam |= policy_for(cp).safety_param_addition
    cp.alternativeExperience = 32
  cs = structs.CarState(canValid=case != "can", gasPressed=case == "gas", brakePressed=case == "brake",
                        parkingBrake=case == "parking", accFaulted=case == "fault", gearShifter=structs.CarState.GearShifter.drive)
  cs.cruiseState.available = True
  sm = messaging.SubMaster(["carControl", "aolAxisState", "aolSafetyWire"])
  owner = card.Car.__new__(card.Car)
  owner.sm, owner.CP, owner.CI, owner.ci_initialized = sm, cp, CarInterface(cp), True
  owner.CI.CC.frame = int(case == "slot")
  now = 2_000_000_000
  for tick in range(100):
    stamp = now - (100 - tick) * 10_000_000
    standby = messaging.new_message("carControl", valid=True, logMonoTime=stamp)
    standby.carControl.enabled = True
    sm.update_msgs(stamp * 1e-9, [standby])
  proof = now - 8_000_000
  expiry = now + (1 if case == "expires" else 20_000_000)
  axis = messaging.new_message("aolAxisState", valid=True, logMonoTime=proof)
  axis.aolAxisState.sessionId = "drive"
  axis.aolAxisState.observedMonoTime = proof
  axis.aolAxisState.validUntilMonoTime = expiry
  axis.aolAxisState.qualified = axis.aolAxisState.desiredLongitudinal = axis.aolAxisState.longitudinalActive = True
  axis.aolAxisState.nativeAcknowledged = case != "unacked"
  wire = messaging.new_message(None, valid=True, logMonoTime=proof)
  wire.aolSafetyWire = encode_safety(SafetyState(1, True, proof, expiry, 15, cp.safetyConfigs[0].safetyParam, False,
                                               case != "denied", False, True, "panda", "other" if case == "session" else "drive"))
  sm.update_msgs((now - 5_000_000) * 1e-9, [axis, wire])
  frame = sm.frame
  msg = messaging.new_message("carControl", valid=case != "invalid", logMonoTime={"future": now + 10, "old": proof - 1}.get(case, now - 2_000_000))
  msg.carControl.enabled = msg.carControl.longActive = case != "withdrawn"
  msg.carControl.cruiseControl.cancel = case == "cancel"
  msg.carControl.cruiseControl.override = case == "override"
  msg.carControl.actuators.accel = -0.47
  sock = Mock()
  sock.receive.return_value = None if case == "empty" else msg.to_bytes()
  sm.sock["carControl"] = sock
  monkeypatch.setattr(card, "time", SimpleNamespace(monotonic_ns=iter([now, now + 2]).__next__))
  owner.refresh_mqb_engagement(cs)
  assert sm.frame == frame and sm.updated["aolAxisState"] and sm.updated["aolSafetyWire"]
  if case in ("queued", "empty", "withdrawn", "invalid", "future", "old", "expires", "cancel", "override"):
    sock.receive.assert_called_once_with(non_blocking=True)
  else:
    sock.receive.assert_not_called()
  if case == "queued":
    assert sm.valid["carControl"] and sm["carControl"].longActive and sm["carControl"].actuators.accel == pytest.approx(-0.47)
    assert sm.logMonoTime["carControl"] == msg.logMonoTime and sm.recv_frame["carControl"] == frame
  else:
    assert not (sm.valid["carControl"] and sm["carControl"].longActive)
    if case == "withdrawn":
      assert not sm["carControl"].enabled


@pytest.mark.parametrize("case", (
  "aol", "plain", "stock", "camera", "no_pedal", "unconfirmed", "standstill", "hold", "disabled", "long_active", "brake", "parking",
  "main_off", "cancel", "cancel_event", "other_override", "no_override", "stale_events", "stale_control", "wrong_gear", "aeb",
  "radar_stale", "radar_loss", "fault", "can", "no_panda", "denied", "session", "expired", "unacked", "unrequested", "old_axis",
))
def test_gateway_moving_gas_override(case, monkeypatch):
  from opendbc.can import CANPacker
  from opendbc.car.volkswagen.carcontroller import CarController
  from opendbc.car.volkswagen.carstate import CarState
  from openpilot.cereal import messaging
  from openpilot.selfdrive.car import card, startup_panda

  cp = params(sorted(MQB_CARS)[0], alpha=case != "stock", gateway=case != "camera")
  if case != "plain":
    cp.safetyConfigs[0].safetyParam |= policy_for(cp).safety_param_addition
    cp.alternativeExperience = 32

  owner = card.Car.__new__(card.Car)
  sm = owner.sm = messaging.SubMaster(["carControl", "pandaStates", "onroadEvents", "aolAxisState", "aolSafetyWire"])
  owner.CP, owner.CI, owner.ci_initialized = cp, CarInterface(cp), True
  now = 2_000_000_000
  proof = now - 5_000_000
  monkeypatch.setattr(startup_panda, "time", SimpleNamespace(CLOCK_BOOTTIME=0, monotonic_ns=lambda: now, clock_gettime_ns=lambda _: now))
  packer = CANPacker("vw_mqb")
  frames = [packer.make_can_msg("GRA_ACC_01", 0, {"GRA_Hauptschalter": case != "main_off", "GRA_Abbrechen": case == "cancel"}),
            packer.make_can_msg("ACC_06", 2, {"ACC_Status_ACC": 7 if case == "radar_loss" else 3, "ACC_Typ": 2})]
  owner.CI.update([(now - 60_000_000, [])])
  owner.CI.update([(now - (40_000_000 if case == "radar_stale" else 1_000_000), frames)])
  ci = owner.CI
  assert isinstance(ci.CS, CarState) and isinstance(ci.CC, CarController)
  cs = structs.CarState(canValid=case != "can", gasPressed=case != "no_pedal", brakePressed=case == "brake",
                        parkingBrake=case == "parking", accFaulted=case == "fault", gearShifter="reverse" if case == "wrong_gear" else "drive",
                        vEgoRaw=4., standstill=case == "standstill", stockAeb=case == "aeb")
  cs.cruiseState.available = True
  ci.CS.out = cs.as_reader()
  ci.CS.esp_hold_confirmation = case == "hold"
  for tick in range(101):
    stamp = now - (100 - tick) * 10_000_000
    batch = []
    if tick % 10 == 0:
      ps = messaging.new_message("pandaStates", 1, valid=True, logMonoTime=stamp)
      panda = ps.pandaStates[0]
      panda.safetyModel = cp.safetyConfigs[0].safetyModel
      panda.safetyParam = cp.safetyConfigs[0].safetyParam
      panda.alternativeExperience = cp.alternativeExperience
      panda.controlsAllowed = case != "no_panda"
      batch.append(ps)
    cc = messaging.new_message("carControl", valid=True, logMonoTime=stamp)
    cc.carControl.enabled = case != "disabled"
    cc.carControl.cruiseControl.override = case != "unconfirmed"
    cc.carControl.longActive = case == "long_active"
    if case != "stale_control" or tick <= 96:
      batch.append(cc)
    sm.update_msgs(stamp * 1e-9, batch)

  events = messaging.new_message("onroadEvents", 1, valid=True, logMonoTime=1 if case == "stale_events" else proof)
  event = events.onroadEvents[0]
  event.name = "brakeHold" if case == "other_override" else "gasPressedOverride"
  event.overrideLongitudinal = case != "no_override"
  event.userDisable = case == "cancel_event"
  msg = messaging.new_message("aolAxisState", valid=True, logMonoTime=proof)
  axis = msg.aolAxisState
  axis.qualified = axis.longitudinalActive = axis.desiredLongitudinal = True
  axis.nativeAcknowledged = case != "unacked"
  axis.sessionId = "drive"
  axis.observedMonoTime = axis.faultEventMonoTime = proof
  axis.sourceCarStateMonoTime = 1 if case == "old_axis" else proof
  axis.validUntilMonoTime = now + 10_000_000
  wire = messaging.new_message(None, valid=True, logMonoTime=proof)
  wire.aolSafetyWire = encode_safety(SafetyState(1, True, proof, now - 1 if case == "expired" else now + 10_000_000,
                                                15, cp.safetyConfigs[0].safetyParam, False, case != "denied", False,
                                                case != "unrequested", "panda", "other" if case == "session" else "drive"))
  sm.update_msgs(now * 1e-9, [events, msg, wire])
  command = sm["carControl"]
  allowed = owner.mqb_driver_override(cs, command, now)
  assert allowed == (case in ("aol", "plain"))
  if not allowed:
    return

  ci.CC.mqb_gas_override_ns = now
  for frame, status in ((0, 4), (6, 2)):
    ci.CC.frame = frame
    act, sent = ci.apply(command.as_reader(), now + frame * 10_000_000)
    data = {addr: int.from_bytes(payload, "little") for addr, payload, _ in sent}
    assert act.accel == 0 and data[290] >> 60 & 7 == data[780] >> 61 == status
    assert data[290] >> 24 & 2047 == data[302] >> 53 == 2046
    assert data[302] >> 32 & 255 == 254
    assert not (data[290] >> 56 & 3 or data[302] >> 28 & 31)


@pytest.mark.parametrize('case', (
  'active', 'stopped', 'manual', 'plain', 'stock', 'camera', 'disabled', 'lat_only', 'inactive', 'gas', 'brake', 'parking',
  'can', 'timeout', 'fault', 'main_off', 'limiter', 'override', 'button', 'cancel', 'invalid', 'stale', 'bad_freq', 'old_state',
  'wrong_panda', 'heartbeat', 'no_permission', 'rx_invalid', 'unacked', 'wrong_session', 'grant_expired', 'denied',
))
def test_mqb_cruise_mismatch_requires_unexplained_engine_control(case, monkeypatch):
  from openpilot.cereal import messaging
  from openpilot.selfdrive.car import startup_panda
  from openpilot.selfdrive.controls.controlsd import cruise_cancel_requested
  from openpilot.selfdrive.selfdrived import selfdrived

  cp = params(sorted(MQB_CARS)[0], manual=case == 'manual', alpha=case != 'stock', gateway=case != 'camera')
  drive = selfdrived.SelfdriveD.__new__(selfdrived.SelfdriveD)
  drive.CP = cp
  drive.aol_replay = case != 'plain'
  if drive.aol_replay:
    cp.safetyConfigs[0].safetyParam |= policy_for(cp).safety_param_addition
    cp.alternativeExperience = 32
  drive.aol_session_id = 'vehicle'
  drive.aol_axis_decision = selfdrived.AxisDecision(desired_longitudinal=True, longitudinal_active=True, native_acknowledged=case != 'unacked')
  drive.active = drive.enabled = case != 'disabled'
  drive.events = selfdrived.Events()
  cs = structs.CarState(canValid=case != 'can', canTimeout=case == 'timeout', standstill=case == 'stopped', gearShifter='drive',
                        gasPressed=case == 'gas', brakePressed=case == 'brake', parkingBrake=case == 'parking', accFaulted=case == 'fault')
  cs.cruiseState.available = case != 'main_off'
  cs.cruiseState.enabled = True
  cs.cruiseState.nonAdaptive = case == 'limiter'
  if case == 'button':
    cs.buttonEvents = [structs.CarState.ButtonEvent(type='cancel', pressed=True)]
  now = 2_000_000_000
  clock = SimpleNamespace(monotonic_ns=lambda: now, clock_gettime_ns=lambda _: now, CLOCK_BOOTTIME=0)
  monkeypatch.setattr(startup_panda, 'time', clock)
  monkeypatch.setattr(selfdrived, 'time', clock)
  drive.conditional_car_state_valid = True
  drive.aol_car_state_log_ns = 1 if case == 'old_state' else now
  sm = drive.sm = messaging.SubMaster(['carControl', 'pandaStates', 'aolSafetyWire'])
  for i in range(101):
    stamp = now - (100 - i) * 10_000_000
    batch = []
    if i % 10 == 0:
      ps = messaging.new_message('pandaStates', 1, valid=True, logMonoTime=stamp)
      panda = ps.pandaStates[0]
      panda.safetyModel = cp.safetyConfigs[0].safetyModel
      panda.safetyParam = cp.safetyConfigs[0].safetyParam ^ int(case == 'wrong_panda')
      panda.alternativeExperience = cp.alternativeExperience
      panda.controlsAllowed = case != 'no_permission'
      panda.safetyRxChecksInvalid = case == 'rx_invalid'
      panda.heartbeatLost = case == 'heartbeat'
      batch.append(ps)
    msg = messaging.new_message('carControl', valid=case != 'invalid', logMonoTime=stamp)
    cc = msg.carControl
    cc.enabled = case not in ('disabled', 'lat_only')
    cc.longActive = cc.enabled and case != 'inactive'
    cc.cruiseControl.override = case == 'override'
    cc.cruiseControl.cancel = case == 'cancel' or cruise_cancel_requested(cp, cs, cc)
    if case != 'stale' or i <= 96:
      batch.append(msg)
    sm.update_msgs(stamp * 1e-9, batch)

  wire = messaging.new_message(None, valid=True, logMonoTime=now - 2)
  wire.aolSafetyWire = encode_safety(SafetyState(1, True, now - 2, now - 1 if case == 'grant_expired' else now + 10_000_000,
                                                15, cp.safetyConfigs[0].safetyParam, False, case != 'denied', False, True,
                                                'panda', 'other' if case == 'wrong_session' else 'vehicle'))
  sm.update_msgs(now * 1e-9, [wire])
  if case == 'bad_freq':
    sm.freq_ok['carControl'] = False
  expected = case in ('active', 'stopped', 'manual', 'plain', 'stock')
  if expected or case in ('disabled', 'gas', 'brake', 'parking', 'fault', 'override', 'button', 'camera', 'inactive', 'lat_only'):
    assert sm['carControl'].cruiseControl.cancel != expected
  drive.cruise_mismatch_counter = 599
  drive._update_cruise_mismatch_event(cs)
  assert selfdrived.EventName.cruiseMismatch not in drive.events.names
  assert drive.cruise_mismatch_counter == (0 if expected else 600)
  drive._update_cruise_mismatch_event(cs)
  assert (selfdrived.EventName.cruiseMismatch in drive.events.names) != expected
  cs.cruiseState.enabled = False
  drive._update_cruise_mismatch_event(cs)
  assert drive.cruise_mismatch_counter == 0


@pytest.mark.parametrize('manual', [False, True])
def test_mqb_physical_cancel_precedes_controls_update(manual):
  from opendbc.can import CANPacker
  cp = params(sorted(MQB_CARS)[0], manual=manual, alpha=True, gateway=True)
  ci = CarInterface(cp)
  packer = CANPacker('vw_mqb')
  control = structs.CarControl(enabled=True, longActive=True)
  control.actuators.accel = 0.45
  ci.update([(900_000_000, [])])
  for frame, cancel in ((0, False), (6, True), (12, True)):
    stamp = 1_000_000_000 + frame * 10_000_000
    ci.update([(stamp, [packer.make_can_msg('GRA_ACC_01', 0, {'GRA_Hauptschalter': 1, 'GRA_Abbrechen': cancel}),
                        packer.make_can_msg('TSK_06', 0, {'TSK_Status': 3})])])
    ci.CC.frame = frame
    act, sent = ci.apply(control.as_reader(), stamp)
    data = {addr: int.from_bytes(payload, 'little') for addr, payload, _ in sent}
    assert (act.accel == 0) == cancel
    assert data[290] >> 60 & 7 == data[780] >> 61 == (2 if cancel else 3)
    assert data[290] >> 24 & 2047 == data[302] >> 53 == (2046 if cancel else 1534)
    assert 0x12b not in data


@pytest.mark.parametrize("alpha", [False, True])
@pytest.mark.parametrize("manual", [False, True])
def test_mqb_aol_main_off_precedes_controls_update(alpha, manual):
  from opendbc.can import CANPacker
  cp = params(sorted(MQB_CARS)[0], manual=manual, alpha=alpha, gateway=True)
  policy = policy_for(cp)
  cp.alternativeExperience |= policy.alternative_experience_addition
  cp.safetyConfigs[0].safetyParam |= policy.safety_param_addition
  ci = CarInterface(cp)
  packer = CANPacker("vw_mqb")
  control = structs.CarControl(enabled=alpha, longActive=alpha, latActive=True)
  control.actuators.torque = 0.5
  control.actuators.accel = 0.45
  ci.update([(900_000_000, [])])
  for frame, status in ((0, 3), (6, 2), (12, 0), (18, 1)):
    stamp = 1_000_000_000 + frame * 10_000_000
    ci.update([(stamp, [packer.make_can_msg("TSK_06", 0, {"TSK_Status": status})])])
    ci.CC.frame = frame
    _, sent = ci.apply(control.as_reader(), stamp)
    data = {addr: int.from_bytes(payload, "little") for addr, payload, _ in sent}
    assert bool(data[294] >> 30 & 1) == (status >= 2)
    if status < 2:
      assert (data[294] >> 16 & 511) == 0
      assert 919 not in data and 159 not in data
      if alpha:
        assert data[290] >> 60 & 7 == 0
        assert data[290] >> 24 & 2047 == data[302] >> 53 == 2046
