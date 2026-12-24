import math

import pytest

from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.tests.preap_stream import PreAPStream
from opendbc.car.tesla.tests.test_preap_stock import params
from opendbc.safety.tests.common import make_msg
from opendbc.safety.tests import test_tesla_preap_stock as stock
from openpilot.starpilot.car.tesla.preap_preferences import prepare_stock


@pytest.mark.parametrize('word', (8, 10, 14))
def test_preap_no_pedal_stalk_permissions(word):
  fixture = stock.TestTeslaPreapStock()
  fixture.setUp()
  safety = fixture.safety
  try:
    assert safety.set_safety_hooks(39, word) == 0

    def stock_engaged():
      assert safety.safety_rx_hook(make_msg(0, 0x368, dat=bytes([0, 32, 0, 0, 0, 0, 50, 0])))

    def tx(lever):
      return safety.safety_tx_hook(fixture.stalk(lever, (fixture.counter + 1) % 16))

    fixture.arm()
    stock_engaged()
    safety.aol_set_host_request(3)
    assert safety.aol_get_permission_mask() == 1
    assert not tx(4)
    assert not tx(8)
    fixture.feed()
    fixture.feed(lever=2)
    stock_engaged()
    safety.aol_set_host_request(3)
    assert safety.aol_get_permission_mask() == 3
    assert tx(4)
    assert not tx(8)
    assert tx(1)

    for elapsed in (50_000, 50_000, 50_000, 50_000, 50_000, 40_000):
      fixture.time += elapsed
      safety.set_timer(fixture.time)
      fixture.feed(target=0x368, fault="missing")
      stock_engaged()
      safety.aol_set_host_request(3)
      assert safety.aol_get_permission_mask() == 3
      assert not tx(8)

    fixture.time += 10_000
    safety.set_timer(fixture.time)
    assert tx(8)
    fixture.feed(brake=2)
    stock_engaged()
    safety.aol_set_host_request(3)
    assert safety.aol_get_permission_mask() == 1
    assert not tx(4)
    assert tx(1)
  finally:
    fixture.tearDown()


@pytest.mark.parametrize('word', (8, 10, 14))
def test_preap_stock_resume_requires_a_fresh_double_pull(word):
  fixture = stock.TestTeslaPreapStock()
  fixture.setUp()
  safety = fixture.safety
  try:
    assert safety.set_safety_hooks(39, word) == 0
    fixture.arm()

    def resume():
      return safety.safety_tx_hook(fixture.stalk(16, (fixture.counter + 1) % 16))

    assert not resume()
    fixture.feed()
    fixture.feed(lever=2)
    safety.aol_set_host_request(3)
    assert safety.aol_get_permission_mask() == 1
    assert resume()
    assert safety.safety_rx_hook(make_msg(0, 0x368, dat=bytes([0, 32, 0, 0, 0, 0, 50, 0])))
    for _ in range(4):
      fixture.time += 100_000
      safety.set_timer(fixture.time)
      fixture.feed()
    safety.aol_set_host_request(3)
    assert safety.aol_get_permission_mask() == 1
    assert not resume()
  finally:
    fixture.tearDown()


@pytest.mark.parametrize("word", (8, 10, 14))
@pytest.mark.parametrize("hold", (False, True))
def test_stock_throttle_requires_regulation_before_a_speed_step(word, hold):
  cp = prepare_stock(params(), True, no_pedal_acc=True)
  cp.safetyConfigs[0].safetyParam = word
  cp.radarUnavailable = word == 8
  ci = CarInterface(cp)
  stream = PreAPStream()
  fixture = stock.TestTeslaPreapStock()
  fixture.setUp()
  safety = fixture.safety
  try:
    assert safety.set_safety_hooks(39, word) == 0
    safety.set_aol_test_heartbeat(False)
    filtered = 0.
    for tick in range(451):
      now = 1_000_000 + tick * 10_000
      safety.set_timer(now)
      frames = stream.frames(tick, lever=2 if tick in (65, 75) else 0, cruise=2 if tick >= 80 else 1)
      # An inverter correcting for motor speed, then a small throttle drop.
      # A steady driver demand followed by a partial release must not qualify.
      rpm = round(6 * math.sin((tick - 440) * .1))
      filtered += .1 * (rpm - filtered)
      torque = 20 - .5 * filtered
      if hold and tick >= 430:
        torque = 20 if tick < 450 else 19.5
      pedal = 0 if tick < 85 else (20 if tick < 450 else 19.6)
      frames = [f for f in frames if f[0] != 0x108]
      frames.append(stream.packer.make_can_msg("DI_torque1", 0, {"DI_motorRPM": 5500 + rpm, "DI_torqueDriver": torque,
                    "DI_pedalPos": pedal, "DI_torque1Counter": tick % 8}))
      for addr, data, bus in frames:
        assert safety.safety_rx_hook(make_msg(bus, addr, dat=data))
      safety.safety_tick()
      if tick >= 65:
        safety.set_aol_test_heartbeat(True)
        safety.aol_set_host_request(3)
        safety.aol_get_permission_mask()
      cs = ci.update([(now * 1000, frames)])
      if tick >= 85:
        assert not cs.gasPressed and not safety.get_gas_pressed_prev()
      if tick in (200, 449, 450):
        assert safety.aol_get_permission_mask() == 3
        expected = tick == 450 and not hold
        assert ci.CS.preap.stock_throttle.ready == expected
        stw = ci.CS.preap.msg_stw_actn_req
        addr, data, bus = ci.CC.preap.codec.create_action_request(16, 0, (tick + 1) % 16, stw)
        assert bool(safety.safety_tx_hook(make_msg(bus, addr, dat=data))) == expected
  finally:
    fixture.tearDown()


@pytest.mark.parametrize("metric, setting, speed", [(False, 50, 8400), (True, 80, 8350)])
def test_native_override_survives_setpoint_change(metric, setting, speed):
  fixture = stock.TestTeslaPreapStock()
  fixture.setUp()
  safety = fixture.safety
  try:
    assert safety.set_safety_hooks(39, 8) == 0

    def sample(tick, target, pedal=50, state=2):
      safety.set_timer(fixture.time + tick * 10_000)
      assert safety.safety_rx_hook(make_msg(0, 0x155, dat=bytes(5) + speed.to_bytes(2, "big") + bytes(1)))
      di = bytes([0, state << 4, 0, int(metric) << 7, 0, 0, target, 0])
      assert safety.safety_rx_hook(make_msg(0, 0x368, dat=di))
      assert safety.safety_rx_hook(make_msg(0, 0x108, dat=bytes(6) + bytes([pedal, 0])))
      return safety.get_gas_pressed_prev()

    assert not sample(0, setting, pedal=0, state=1)
    for tick in range(1, 401):
      assert not sample(tick, setting + 1 if tick <= 100 else setting)
    assert sample(401, setting)
    assert sample(402, setting + 5)
    assert not sample(403, setting, pedal=0)
    assert sample(404, setting, pedal=0, state=4)
    assert sample(405, 0)
    assert sample(406, setting, state=1)
  finally:
    fixture.tearDown()
