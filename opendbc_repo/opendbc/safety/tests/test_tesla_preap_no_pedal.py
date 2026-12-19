import pytest

from opendbc.safety.tests.common import make_msg
from opendbc.safety.tests import test_tesla_preap_stock as stock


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
