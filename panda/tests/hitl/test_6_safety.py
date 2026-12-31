import time

from opendbc.car.structs import CarParams
from panda.tests.hitl.base import PandaTestCase


HEARTBEAT_ENGAGED_MISMATCHES = 3


class TestSafety(PandaTestCase):
  def test_safety_nooutput(self):
    p = self.p
    p.set_safety_mode(CarParams.SafetyModel.silent)
    p.set_can_loopback(True)

    # send a message on bus 0
    p.can_send(0x1aa, b"message", 0)

    # confirm receive nothing
    time.sleep(0.05)
    r = p.can_recv()
    # bus 192 is messages blocked by TX safety hook on bus 0
    assert len([x for x in r if x[2] != 192]) == 0
    assert len([x for x in r if x[2] == 192]) == 1

  def test_power_save_car_mode(self):
    p = self.p
    p.set_safety_mode(CarParams.SafetyModel.toyota, 73)
    p.set_power_save(1)
    h = p.health()
    assert h['safety_mode'] == CarParams.SafetyModel.toyota
    assert not h['power_save_enabled']

  def test_engaged_mismatch(self):
    p = self.p
    p.set_safety_mode(CarParams.SafetyModel.allOutput)

    t = time.monotonic()
    while (time.monotonic() - t) < HEARTBEAT_ENGAGED_MISMATCHES + 1:
      p.send_heartbeat(engaged=True)
      assert p.health()['controls_allowed']
      time.sleep(0.1)

    # the first tick lands anywhere in the first second
    t = time.monotonic()
    while (h := p.health())['controls_allowed'] and (time.monotonic() - t) < HEARTBEAT_ENGAGED_MISMATCHES + 1:
      p.send_heartbeat(engaged=False)
      time.sleep(0.1)
    assert not h['controls_allowed']
    assert time.monotonic() - t >= HEARTBEAT_ENGAGED_MISMATCHES - 1
    assert h['safety_mode'] == CarParams.SafetyModel.allOutput
