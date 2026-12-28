from types import SimpleNamespace
from unittest import mock

import pytest

from opendbc.car import Bus
from opendbc.car.hyundai.values import Buttons
from openpilot.starpilot.car.hyundai import i30_stock_slc
from openpilot.starpilot.car.hyundai.i30_stock_slc import I30Adjustment, PRESS_FRAMES

MS = 1_000_000


class Car:
  """The camera counts a released press, the cluster sends CLU11 every 20 ms."""

  def __init__(self, set_speed, limit):
    self.now, self.tick, self.counter = 10_000 * MS, 0, 0
    self.set_speed, self.engaged, self.gas, self.driver = set_speed, True, False, 0
    self.moves = [1]  # km/h per counted press, the last value repeats
    self.frames, self.pressed, self.changes = [], [], []
    self.controller = I30Adjustment()
    self.accept(limit)

  def accept(self, limit):
    self.limit, self.accepted = limit, self.now + 10 * MS

  def step(self):
    self.now += 10 * MS
    self.tick += 1
    if self.tick % 2:
      self.counter = (self.counter + 1) % 16
      self.cluster_ns = self.now
      if self.pressed and self.pressed[-1][1] != self.counter:
        button, _ = self.pressed[-1]
        self.pressed = []
        move = self.moves.pop(0) if len(self.moves) > 1 else self.moves[0]
        self.changes.append((self.now + 50 * MS, move if button == Buttons.RES_ACCEL else -move))
    while self.changes and self.changes[0][0] <= self.now:
      self.set_speed += self.changes.pop(0)[1]
    speed = self.limit / 3.6
    limit = SimpleNamespace(wheelAdoptMonoTime=0, wheelAdoptTargetMps=0., hasCeiling=True, acceptedMonoTime=self.accepted,
                            frameMonoTime=self.now, hasAcceptedAdjustedLimit=True, hasPresentationAdjustedLimit=True,
                            acceptedIsPreview=False, upcomingBoundaryId='', acceptedSource='dashboard', source='dashboard',
                            acceptedAdjustedLimit=speed, presentationAdjustedLimit=speed, acceptedSpeedLimit=speed, speedLimit=speed,
                            sessionId='planner', sourceEpisode=1, sourceProducerSessionId='card')
    pt = SimpleNamespace(vl={'CLU11': {'CF_Clu_AliveCnt1': self.counter, 'CF_Clu_CruiseSwState': self.driver, 'CF_Clu_CruiseSwMain': 0}},
                         ts_nanos={'CLU11': {'CF_Clu_AliveCnt1': self.cluster_ns}})
    cam = SimpleNamespace(vl={'SCC11': {'VSetDis': self.set_speed, 'MainMode_ACC': 1}, 'SCC12': {'ACCMode': int(self.engaged)}},
                          ts_nanos={'SCC11': {'VSetDis': self.now}, 'SCC12': {'ACCMode': self.now}})
    card = SimpleNamespace(CP=None, sm={'controlsState': SimpleNamespace(forceDecel=False)}, slc_control_enabled=True,
                           slc_source_floor_ns=0, slc_producer_session='card',
                           CI=SimpleNamespace(CS=SimpleNamespace(is_metric=True, clu11={}), CC=SimpleNamespace(packer=None),
                                              can_parsers={Bus.pt: pt, Bus.cam: cam}))
    cs = SimpleNamespace(cruiseState=SimpleNamespace(enabled=self.engaged, standstill=False, nonAdaptive=False), buttonEvents=[])
    cc = SimpleNamespace(cruiseControl=SimpleNamespace(cancel=False, resume=False, override=self.gas))
    with (mock.patch.object(i30_stock_slc.physical_actions, 'state_current', return_value=limit),
          mock.patch.object(i30_stock_slc, 'current', return_value=True),
          mock.patch.object(i30_stock_slc, 'ready', side_effect=lambda cs, cc: cs.cruiseState.enabled),
          mock.patch.object(i30_stock_slc, 'create_clu11', side_effect=lambda packer, counter, clu11, button, CP: (button, counter))):
      frame = self.controller.update(card, cs, cc, self.now)
    if frame is not None:
      assert frame[1] == (self.counter + 1) % 16
      self.frames.append(frame[0])
      self.pressed.append(frame)

  def run(self, seconds):
    for _ in range(round(seconds * 100)):
      self.step()
    return self.set_speed


@pytest.mark.parametrize('start,limit,button', [(80, 100, Buttons.RES_ACCEL), (120, 50, Buttons.SET_DECEL)])
def test_reaches_the_limit_with_one_press_per_kph(start, limit, button):
  car = Car(start, limit)
  assert car.run(14) == limit
  assert car.frames == [button] * PRESS_FRAMES * abs(limit - start)


def test_continues_after_a_press_moves_several_kph():
  car = Car(80, 100)
  car.moves = [6, 1]
  assert car.run(8) == 100


def test_gas_pauses_and_the_adjustment_resumes():
  car = Car(80, 100)
  car.run(1)
  car.gas = True
  car.run(.3)
  paused, sent = car.set_speed, len(car.frames)
  assert car.run(3) == paused < 100
  assert len(car.frames) == sent
  car.gas = False
  assert car.run(8) == 100


def test_driver_press_ends_the_adjustment_until_the_next_limit():
  car = Car(80, 100)
  car.run(1)
  car.driver = 2
  car.run(.1)
  car.driver = 0
  car.run(.3)
  chosen = car.set_speed
  assert car.run(5) == chosen < 100
  car.accept(90)
  assert car.run(8) == 90


def test_ignored_presses_stop():
  car = Car(80, 100)
  car.moves = [0]
  car.run(10)
  sent = len(car.frames)
  car.run(10)
  assert len(car.frames) == sent


def test_engaging_follows_a_limit_passed_before():
  car = Car(80, 80)
  car.run(1)
  car.engaged = False
  car.accept(100)
  car.run(1)
  assert not car.frames
  car.engaged = True
  assert car.run(8) == 100


def test_engaging_keeps_a_restored_driver_speed():
  car = Car(80, 80)
  car.run(1)
  car.set_speed = 85
  car.run(1)
  car.engaged = False
  car.run(1)
  car.engaged = True
  assert car.run(5) == 85
