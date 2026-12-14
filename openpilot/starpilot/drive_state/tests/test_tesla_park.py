from collections import deque
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from opendbc.car.structs import car
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.starpilot.drive_state import tesla_park
from openpilot.starpilot.drive_state.resolver import Mode, should_start


TICK = 100_000_000


def frame(addr, counter=0, value=0, bus=0, bad=False):
  data = bytearray(8)
  data[1] = counter
  if addr == 0x118:
    data[2] = value << 5
  else:
    data[3] = value << 1
  data[0] = ((addr & 255) + (addr >> 8) + sum(data[1:]) + bad) & 255
  return NS(address=addr, src=bus, dat=bytes(data))


class Harness:
  def __init__(self, monkeypatch, enabled=True, platform="TESLA_MODEL_3"):
    self.now = TICK
    self.frames = deque()
    self.params = Mock()
    self.params.get_bool.return_value = enabled
    cp = car.CarParams.new_message(brand='tesla' if platform.startswith('TESLA_') else 'toyota', carFingerprint=platform)
    self.params.get.return_value = cp.to_bytes()
    self.sm = Mock(services=['carState', 'selfdriveState', 'carControl'])
    self.sm.all_alive.return_value = True
    self.sm.all_valid.return_value = True
    self.car_state = car.CarState.new_message(gearShifter='park', standstill=True, canValid=True)
    self.control = NS(enabled=False, latActive=False, longActive=False)
    self.selfdrive = NS(enabled=False, active=False)
    monkeypatch.setattr(messaging, 'SubMaster', lambda *_: self.sm)
    self.sm.__getitem__ = Mock(side_effect={'carState': self.car_state, 'carControl': self.control, 'selfdriveState': self.selfdrive}.__getitem__)
    self.sm.update.side_effect = lambda _: setattr(self.sm, 'logMonoTime', dict.fromkeys(self.sm.services, self.now))
    monkeypatch.setattr(messaging, 'sub_sock', lambda *_: self.frames)
    monkeypatch.setattr(messaging, 'recv_one_or_none', lambda sock: sock.popleft() if sock else None)
    monkeypatch.setattr(tesla_park, 'time', NS(monotonic_ns=lambda: self.now, clock_gettime_ns=lambda _: self.now, CLOCK_BOOTTIME=1))
    self.owner = tesla_park.TeslaParkOffroad(self.params)
    self.owner.refresh_preference()

  def step(self, *messages, age=0, mode=Mode.AUTO, started=True, ignition=True, panda_current=True, no_output=True):
    self.now += TICK
    if messages:
      self.frames.append(NS(valid=True, logMonoTime=self.now-age, can=messages))
    return self.owner.effective_mode(mode, started=started, ignition=ignition, panda_current=panda_current,
                                     pandas=[NS(safetyModel="noOutput" if no_output else "tesla", controlsAllowed=False)])

  def park(self):
    for _ in range(30):
      assert self.step() == Mode.AUTO
    assert self.step() == Mode.OFFROAD


@pytest.mark.parametrize('gear', [2, 4])
def test_park_dwell_and_automatic_resume_use_existing_offroad_path(monkeypatch, gear):
  h = Harness(monkeypatch)
  h.park()
  assert h.step(frame(0x118, 4, 3), frame(0x286, value=1), started=False) == Mode.OFFROAD
  assert h.step(frame(0x118, 5, gear), started=False) == Mode.OFFROAD
  assert h.step(frame(0x118, 6, gear), frame(0x286, value=1), started=False, no_output=False) == Mode.OFFROAD
  mode = h.step(frame(0x118, 7, gear), started=False)
  assert mode == Mode.AUTO
  assert not should_start(mode, {'ignition': True}, {'terms': False}, already_started=False)
  assert should_start(mode, {'ignition': True}, {'terms': True}, already_started=False)


@pytest.mark.parametrize('block', ['disabled', 'non_tesla', 'legacy', 'engaged', 'steering', 'moving', 'stale_panda', 'invalid_can'])
def test_only_fresh_disengaged_supported_tesla_can_enter(monkeypatch, block):
  h = Harness(monkeypatch, enabled=block!='disabled',
              platform={'non_tesla': 'TOYOTA_PRIUS', 'legacy': 'TESLA_MODEL_S_PREAP'}.get(block, 'TESLA_MODEL_3'))
  h.selfdrive.enabled = block == 'engaged'
  h.control.latActive = block == 'steering'
  h.car_state.standstill = block != 'moving'
  h.car_state.canValid = block != 'invalid_can'
  for _ in range(40):
    assert h.step(panda_current=block!='stale_panda') == Mode.AUTO


def test_bad_stale_duplicate_gear_and_autopark_cannot_wake(monkeypatch):
  h = Harness(monkeypatch)
  h.park()
  assert h.step(frame(0x118, 1, 4), frame(0x286, value=3), started=False) == Mode.OFFROAD
  assert h.step(frame(0x118, 2, 4), started=False) == Mode.OFFROAD
  assert h.step(frame(0x118, 3, 4, bad=True), frame(0x286, value=1), started=False) == Mode.OFFROAD
  assert h.step(frame(0x118, 3, 4, bus=2), started=False) == Mode.OFFROAD
  assert h.step(frame(0x118, 3, 4), age=4*TICK, started=False) == Mode.OFFROAD
  assert h.step(frame(0x118, 2, 4), started=False) == Mode.OFFROAD
  assert h.step(frame(0x118, 3, 4), frame(0x286, value=1), started=False) == Mode.AUTO


def test_manual_mode_wins_and_preference_is_default_off(monkeypatch, tmp_path):
  assert not Params(str(tmp_path)).get_bool(tesla_park.PARAM)
  h = Harness(monkeypatch)
  h.park()
  assert h.step(mode=Mode.ONROAD, started=False) == Mode.ONROAD
  assert h.step(mode=Mode.OFFROAD) == Mode.OFFROAD
  assert h.step() == Mode.AUTO


def test_panda_ignition_blip_preserves_park_latch(monkeypatch):
  h = Harness(monkeypatch)
  h.park()
  for _ in range(4):
    assert h.step(ignition=False) == Mode.OFFROAD
  assert h.step(ignition=True) == Mode.OFFROAD
  for _ in range(50):
    assert h.step(ignition=False) == Mode.OFFROAD
  assert h.step(ignition=False) == Mode.AUTO
