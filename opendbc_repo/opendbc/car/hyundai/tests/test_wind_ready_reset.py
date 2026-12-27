import os
from unittest.mock import patch

import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, structs
from opendbc.car.can_definitions import CanData
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.ioniq5pe_startup import Phase
from opendbc.car.hyundai.ioniq6_handoff import TimestampedCanPacket
from opendbc.car.hyundai.radar_interface import RadarInterface
from opendbc.car.hyundai.tests.test_ev9_long_controller import packets
from opendbc.car.hyundai.tests.test_wind_voacc_integration import stock
from opendbc.car.hyundai.values import CAR, DBC
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.car.card import Car
from openpilot.starpilot.vehicle_startup import VehicleStartupOwner


class Vehicle:
  def __init__(self, scenario):
    self.scenario = scenario
    self.now = 100_000_000_000
    self.tick = 0
    self.packer = CANPacker(DBC[CAR.KIA_EV6_2025][Bus.pt])
    self.gear, self.moving, self.fault = 0, False, 0
    self.boot_at = None
    self.session = self.quiet = False
    self.tester_at = 0
    self.reply = []
    self.sent, self.requests = [], []

  def advance(self):
    self.now += 10_000_000
    self.tick += 1
    frames = packets(self.packer, self.tick, gear=self.gear, moving=self.moving, cruise=False, advance_counter=True)
    result = []
    for address, data, bus in frames:
      if (address, bus) == (0x35, 1):
        raw = bytearray(data)
        raw[3] |= 0x40
        raw[:2] = hkg_can_fd_checksum(address, None, raw).to_bytes(2, 'little')
        data = bytes(raw)
      elif (address, bus) == (0x175, 1) and self.fault:
        data = self.packer.make_can_msg('TCS', 1, {'ACCEnable': self.fault, 'COUNTER': self.tick // 2})[1]
      result.append((address, data, bus))
    if self.session and self.now - self.tester_at > 5_000_000_000:
      self.session = self.quiet = False
    if not self.offline and (not self.quiet or self.scenario == 'still_transmitting') and self.tick % 2 == 0:
      result.append(self.packer.make_can_msg('SCC_CONTROL', 1, {'COUNTER': self.tick // 2, 'ACCMode': 0}))
    result.extend(self.reply)
    self.reply = []
    return TimestampedCanPacket([CanData(*frame) for frame in result], self.now)

  @property
  def offline(self):
    return self.boot_at is not None and self.now < self.boot_at

  def recv(self, wait_for_one=False):
    return [self.advance()]

  def send(self, frames):
    self.sent.extend(frames)
    for address, data, bus in frames:
      if (address, bus) != (0x730, 1):
        continue
      request = bytes(data[1:1 + data[0]])
      if self.offline:
        continue
      self.tester_at = self.now
      if request == b'\x3e\x80':
        continue
      self.requests.append(request)
      if request == b'\x11\x03':
        answer = b'\x7f\x11\x12'
      elif request == b'\x11\x01':
        if self.scenario == 'reset_refused' or self.scenario == 'needs_session' and not self.session:
          answer = b'\x7f\x11\x22'
        else:
          answer = b'\x51\x01'
          self.session = False
          self.boot_at = self.now + (6_000_000_000 if self.scenario == 'slow_boot' else 700_000_000)
      elif request in (b'\x10\x03', b'\x10\x01'):
        self.session = request == b'\x10\x03'
        self.quiet &= self.session
        answer = bytes((0x50, request[1])) + b'\x00\x32\x01\xf4'
      elif request == b'\x28\x01\x01':
        booted = self.boot_at is not None and self.scenario != 'refused'
        self.quiet = booted
        answer = b'\x68\x01' if booted else b'\x7f\x28\x22'
      else:
        assert request == b'\x28\x00\x01'
        self.quiet = False
        answer = b'\x68\x00'
      self.reply.append((0x738, (bytes([len(answer)]) + answer).ljust(8, b'\x00'), 1))


def update_sm(card, vehicle, command):
  control = messaging.new_message('carControl', valid=True, logMonoTime=vehicle.now)
  control.carControl = command
  panda = messaging.new_message('pandaStates', 1, valid=True, logMonoTime=vehicle.now)
  state = panda.pandaStates[0]
  if card.ci_initialized:
    config = card.CP.safetyConfigs[0]
    state.safetyModel, state.safetyParam = config.safetyModel.raw, config.safetyParam
    state.alternativeExperience = card.CP.alternativeExperience
  else:
    state.safetyModel, state.safetyParam = int(structs.CarParams.SafetyModel.elm327), 1
  state.ignitionLine = True
  card.sm.update_msgs(vehicle.now / 1e9, [control.as_reader(), panda.as_reader()])


@pytest.mark.parametrize('scenario', (
  'accepted', 'needs_session', 'braking', 'refused', 'reset_refused', 'slow_boot', 'still_transmitting', 'left_park_before', 'left_park_during',
  'cruise_fault', 'started_in_drive', 'disabled'))
def test_ready_reset_takes_over_or_returns_to_factory_cruise(scenario):
  vehicle = Vehicle(scenario)
  if scenario == 'started_in_drive':
    vehicle.gear = 5
  cp = stock()

  def sleep(seconds):
    vehicle.now += round(seconds * 1e9)

  with OpenpilotPrefix(), patch.dict(os.environ, {'SIMULATION': '0', 'AOL_REPLAY_RUNTIME': '1'}), \
       patch('time.clock_gettime_ns', side_effect=lambda clock: vehicle.now), \
       patch('time.monotonic_ns', side_effect=lambda: vehicle.now), \
       patch('time.monotonic', side_effect=lambda: vehicle.now / 1e9), patch('time.sleep', side_effect=sleep), \
       patch('opendbc.car.hyundai.ioniq5pe_startup.threading.Thread'):
    saved = Params()
    for key in ('OpenpilotEnabledToggle', 'AlwaysOnLateral', 'AlphaLongitudinalEnabled'):
      saved.put_bool(key, True, block=True)
    holder = VehicleStartupOwner()
    holder_owner = CarInterface.startup_owner
    clocks = {'clock': lambda: vehicle.now / 1e9, 'boot_clock': lambda: vehicle.now}

    def build(*args, **kwargs):
      owner = holder_owner(*args, **kwargs)
      owner.clock, owner.boot_clock = clocks['clock'], clocks['boot_clock']
      return owner

    with patch.object(CarInterface, 'startup_owner', side_effect=build):
      prepared = holder.prepare(cp, CarInterface, (vehicle.recv, vehicle.send), requested=True, admission=lambda: True,
                                defer_until_controls=True, ready_reset=scenario != 'disabled')
    owner = holder.owner
    assert not vehicle.sent
    if scenario in ('started_in_drive', 'disabled'):
      assert owner.owner.phase is Phase.STOCK and prepared.pcmCruise and not prepared.openpilotLongitudinalControl
      return
    assert owner.owner.phase is Phase.PENDING and prepared.openpilotLongitudinalControl
    card = Car(CI=CarInterface(prepared), RI=RadarInterface(prepared), startup_owner=owner)
    owner.diagnostic_admission = card.startup_diagnostic_admission
    card.params.put_bool('IsOffroad', False, block=True)
    published = card.CP.to_dict()
    command = structs.CarControl().as_reader()

    def step():
      packet = vehicle.advance()
      batch = [(vehicle.now, list(packet))]
      state = card.CI.update(batch)
      state.brakePressed = scenario == 'braking'
      update_sm(card, vehicle, command)
      return batch, state

    for _ in range(50):
      _, state = step()
    assert state.canValid and not vehicle.sent
    if scenario == 'cruise_fault':
      vehicle.fault = 1
    if scenario == 'left_park_before':
      vehicle.gear = 5
    for _ in range(4):
      _, state = step()
    begin = vehicle.now
    with patch.object(card, 'publish_sendcan', side_effect=lambda frames, valid=True: vehicle.send(frames) if valid else None):
      for _ in range(3000):
        _, state = step()
        if scenario == 'left_park_during' and owner.reset_at is not None:
          vehicle.gear = 5
        card.controls_update(state, command)
        if not owner.pending_target:
          break
    taken = scenario in ('accepted', 'needs_session', 'braking')
    assert owner.owner.phase is (Phase.OWNED if taken else Phase.STOCK_RESTART)
    assert card.CP.to_dict() == published and card.ci_initialized == taken
    resets = 0 if scenario in ('left_park_before', 'cruise_fault') else 2 if scenario in ('needs_session', 'reset_refused') else 1
    assert vehicle.requests.count(b'\x11\x01') == resets
    assert vehicle.requests.count(b'\x11\x03') == (scenario == 'reset_refused')
    if scenario == 'reset_refused':
      assert owner.replies == {'1101': '7f1122', '1003': '5003003201f4', '10031101': '7f1122', '10031103': '7f1112', '280101': '7f2822'}
    assert (vehicle.now - begin) / 1e9 < (21 if scenario == 'cruise_fault' else 6)
    if taken:
      assert vehicle.quiet and owner.reset_result == 'owned' and owner.reset_acknowledged
      assert owner.clock() - owner.started_at < .6
      with patch.object(card, 'publish_sendcan', side_effect=lambda frames, valid=True: (
          vehicle.send(frames), card.vehicle_startup.sent(frames, valid=valid)) if valid else None):
        for _ in range(20):
          _, state = step()
          card.vehicle_startup.after_state(ci=card.CI, state=state, now_ns=vehicle.now, control_enabled=False,
                                           control_current=True, pandas=card.sm['pandaStates'], panda_log_ns=vehicle.now,
                                           panda_recv_ns=vehicle.now, panda_current=True)
          card.controls_update(state, command)
      assert owner.handed_off and any((address, bus) == (0x1a0, 1) for address, _, bus in vehicle.sent)
      return
    assert not saved.get_bool('ControlsReady') and not owner.can_emit(card.CI.CC)
    vehicle.sent.clear()
    waited = vehicle.now
    with patch.object(card, 'state_publish'), patch.object(card, 'radar_publish'), patch.object(card, 'radar_update'):
      for _ in range(1000):
        batch, state = step()
        card._deferred_radar_can = batch
        with patch.object(card, 'state_update', return_value=(state, None)):
          card._step()
        card.controls_update(state, command)
        assert not card.ci_initialized
        if saved.get_bool('OnroadCycleRequested'):
          break
    from openpilot.starpilot.car.hyundai import carnival_stock_hold
    assert saved.get_bool('OnroadCycleRequested') and carnival_stock_hold().exists()
    assert not vehicle.sent and not vehicle.quiet and saved.get_bool('AlphaLongitudinalEnabled')
    assert (vehicle.now - waited >= 5_500_000_000) == owner.session_attempted
    assert carnival_stock_hold().read_text() == (repr(owner.replies) if owner.replies else '')
    holder.close()
    carnival_stock_hold().unlink()
