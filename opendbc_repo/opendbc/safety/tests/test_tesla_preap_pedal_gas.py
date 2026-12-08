"""Mode 39 driver gas: pressed above 2.0 DI, released only after the pedal stays at or below 2.0 DI for 300 ms (the car:
350 ms). A foot resting on the pedal makes the interceptor reading dither around 2 DI; each dither must not release
and re-acquire the pedal. Gas only overrides: control stays allowed and resumes after a release with a disabled frame.

The logged windows (tesla_preap_pedal_foot_on_frames.json) are consecutive 0x552 channel pairs from a drive with the
foot resting on the pedal (one 3.3 s window, one 3.2 s window); an unlatched 2 DI threshold toggled 34 and 30 times in them.
"""
import json
import os

import pytest

from opendbc.car.tesla.preap.pedal_contract import GAS_RELEASE_NS, D, M1, PedalFeedback
from opendbc.safety.tests.test_tesla_preap_pedal_faults import CarOnPanda, Rig, expected_two

# The calibration the drive ran with (factor, coast zero) and the released pedal there.
FACTOR, ZERO = 1.0095524787902832, 2.9208168983459473
REST_RAW = 457

with open(os.path.join(os.path.dirname(__file__), 'tesla_preap_pedal_foot_on_frames.json')) as f:
  FOOT_ON = json.load(f)


def raw_at(cal, di):
  return int((cal.physical(di) - D) / M1) + 1


def engaged():
  return Rig(factor=FACTOR, zero=ZERO).engaged()


def feed(rig, one, two=None):
  """One interceptor frame (50 Hz: two 100 Hz ticks)."""
  rig.step(2, raw_one=one, raw_two=expected_two(one) if two is None else two)


def test_press_then_release_needs_300_ms_at_rest():
  rig = engaged()
  feed(rig, raw_at(rig.cal, 2.3))
  assert rig.safety.get_controls_allowed() and rig.mask() == 1, 'gas overrides; it does not disengage'
  assert not rig.cmd(0., enabled=True)
  for _ in range(15):                             # 280 ms after the first rest frame: still pressed
    feed(rig, REST_RAW)
    assert rig.mask() == 1 and not rig.cmd(0., enabled=True)
  feed(rig, REST_RAW)                             # 300 ms after the first rest frame: released
  assert rig.cmd(enabled=False), 'a disabled frame first, as before'
  feed(rig, REST_RAW)
  assert rig.mask() == 3 and rig.cmd(0., enabled=True)
  assert rig.safety.get_controls_allowed()


@pytest.mark.parametrize('below_di', [1.2, 1.9])
def test_a_press_inside_the_hold_restarts_it_and_a_reading_below_the_threshold_does_not(below_di):
  rig = engaged()
  feed(rig, raw_at(rig.cal, 3.))
  for _ in range(10):
    feed(rig, raw_at(rig.cal, below_di))         # below the threshold: the hold runs
  feed(rig, raw_at(rig.cal, 2.2))                 # a dither above it: the hold starts again
  for _ in range(15):
    feed(rig, raw_at(rig.cal, below_di))
    assert rig.mask() == 1 and not rig.cmd(0., enabled=True)
  feed(rig, raw_at(rig.cal, below_di))
  assert rig.cmd(enabled=False)
  feed(rig, REST_RAW)
  assert rig.mask() == 3


def test_a_light_touch_under_the_press_threshold_is_not_gas():
  rig = engaged()
  for _ in range(20):
    feed(rig, raw_at(rig.cal, 1.9))
    assert rig.mask() == 3 and rig.cmd(0., enabled=True)


def test_feedback_that_is_not_ready_counts_as_pressed_and_withdraws():
  rig = engaged()
  rig.step(2, raw_one=REST_RAW, raw_two=expected_two(REST_RAW), bad_checksum=True)
  assert not rig.safety.get_controls_allowed() and rig.mask() == 0


@pytest.mark.parametrize('window', FOOT_ON)
def test_logged_foot_on_pedal_holds_one_override_on_the_panda(window):
  rig = engaged()
  masks = []
  for one, two in FOOT_ON[window]:
    feed(rig, one, two)
    masks.append(rig.mask())
    assert not rig.cmd(0., enabled=True), 'no pedal command while the foot is on the pedal'
  assert rig.safety.get_controls_allowed(), 'gas never disengages'
  first = next(i for i, m in enumerate(masks) if m == 1)
  assert all(m == 1 for m in masks[first:]), 'longitudinal permission does not come back between dithers'
  for _ in range(16):
    feed(rig, REST_RAW)
  assert rig.cmd(enabled=False)
  feed(rig, REST_RAW)
  assert rig.mask() == 3 and rig.cmd(0., enabled=True)


@pytest.mark.parametrize('window', FOOT_ON)
def test_logged_foot_on_pedal_on_the_car_and_panda_pauses_once_and_resumes(window):
  car = CarOnPanda(zero_torque=0., factor=FACTOR, zero=ZERO, rest_di=FACTOR * (REST_RAW * M1 + D - ZERO))
  base = int((car.rig.cal.physical(car.gas_di) - D) / M1)
  car.run(120)
  assert 'en' in car.sent and not car.rejected
  frames = [one for one, _ in FOOT_ON[window]]
  start = car.rig.tick + 1
  # Two 100 Hz ticks per logged frame, then the released pedal.
  car.noise_fn = lambda tick: (frames[(tick - start) // 2] if (tick - start) // 2 < len(frames) else REST_RAW) - base
  mark = len(car.sent)
  car.run(2 * len(frames))
  during = car.sent[mark:]
  assert during.count('dis') == 1 and 'en' not in during[during.index('dis'):], during
  assert car.rig.safety.get_controls_allowed() and not car.rejected, car.rejected[:3]
  mark = len(car.sent)
  car.run(120)
  after = car.sent[mark:]
  assert after and after[0] == 'dis' and after.count('dis') == 1 and 'en' in after, after
  assert not car.rejected and car.rig.safety.get_controls_allowed()


def test_the_car_releases_after_the_panda():
  from opendbc.car.tesla.preap.pedal_contract import PedalCalibration
  from openpilot.starpilot.car.tesla.tests.pedal_fixture import feedback_frame
  cal = PedalCalibration(FACTOR, ZERO, 2)
  fb = PedalFeedback(cal)
  ns = 1_000_000_000
  for counter, one in enumerate([raw_at(cal, 3.)] + [REST_RAW] * 30):
    _, data, bus = feedback_frame(cal, counter, raw_one=one, raw_two=expected_two(one))
    fb.observe(data, bus, ns + counter * 20_000_000)
    rest_ns = counter * 20_000_000 - 20_000_000          # since the first rest frame
    if counter and rest_ns < GAS_RELEASE_NS:
      assert fb.gas_pressed(), rest_ns
  assert not fb.gas_pressed()
  assert GAS_RELEASE_NS > 300_000_000, 'the car never asks for the pedal back before the panda gives it'


def rest_frames_until_released(rig, limit=40):
  """Rest frames fed until the panda's gas latch releases (gas_pressed_prev follows each 0x552)."""
  for n in range(1, limit + 1):
    feed(rig, REST_RAW)
    if not rig.safety.get_gas_pressed_prev():
      return n
  return None


def test_the_hold_is_exactly_300_ms_of_rest_frames():
  rig = engaged()
  feed(rig, raw_at(rig.cal, 3.))
  assert rig.safety.get_gas_pressed_prev()
  # The first rest frame starts the hold; it ends on the frame 300 ms later (frames every 20 ms).
  assert rest_frames_until_released(rig) == 16


def test_feedback_that_is_not_ready_restarts_the_hold():
  rig = engaged()
  feed(rig, raw_at(rig.cal, 3.))
  for _ in range(10):                             # 180 ms into the hold
    feed(rig, REST_RAW)
  assert rig.safety.get_gas_pressed_prev()
  rig.step(2, raw_one=REST_RAW, raw_two=expected_two(REST_RAW), bad_checksum=True)
  assert rig.safety.get_gas_pressed_prev(), 'feedback that is not ready counts as pressed'
  released = rest_frames_until_released(rig)
  assert released is not None and released >= 16, 'a full hold again after the bad frame, not the rest of the old one'


def test_a_new_mode_starts_with_the_gas_pressed_until_a_full_hold_of_rest():
  rig = engaged()
  feed(rig, raw_at(rig.cal, 3.))
  for _ in range(15):                             # one frame short of the release
    feed(rig, REST_RAW)
  rig.advance(5_000_000)
  from openpilot.starpilot.car.tesla.tests.pedal_fixture import configure_native
  configure_native(rig.safety, rig.cal, 1, b'pedal-gas-reset')
  released = rest_frames_until_released(rig)
  assert released is not None and released >= 16, 'no hold state carries across a mode change'


def test_the_hold_survives_the_microsecond_timer_wrapping():
  rig = engaged()
  rig.now = (1 << 32) - 150_000                  # the hold will span the 32-bit wrap

  def advance(microseconds):
    rig.now = (rig.now + microseconds) & 0xFFFFFFFF
    rig.safety.set_timer(rig.now)
  rig.advance = advance
  rig.safety.set_timer(rig.now)
  feed(rig, raw_at(rig.cal, 3.))
  assert rest_frames_until_released(rig) == 16


def test_the_car_and_panda_hold_constants_agree():
  import re
  from opendbc.car.tesla.preap.pedal_contract import GAS_PRESS_DI
  source = open(os.path.join(os.path.dirname(__file__), '..', 'modes', 'tesla_preap_pedal.h')).read()
  panda_us = int(re.search(r'#define TESLA_PREAP_PEDAL_GAS_RELEASE_US (\d+)U', source).group(1))
  panda_di = float(re.search(r'#define TESLA_PREAP_PEDAL_GAS_PRESS_DI ([\d.]+)F', source).group(1))
  assert GAS_PRESS_DI == panda_di
  # The car releases strictly after the panda, with at least one 50 Hz frame of margin.
  assert GAS_RELEASE_NS >= panda_us * 1000 + 20_000_000


def test_the_car_restarts_its_hold_on_feedback_that_is_not_ready():
  from opendbc.car.tesla.preap.pedal_contract import PedalCalibration
  from openpilot.starpilot.car.tesla.tests.pedal_fixture import feedback_frame
  cal = PedalCalibration(FACTOR, ZERO, 2)
  fb = PedalFeedback(cal)
  assert fb.gas_pressed(), 'no feedback yet counts as pressed, as on the panda'
  ns, counter = 1_000_000_000, 0

  def rest(n, bad=False):
    nonlocal ns, counter
    for _ in range(n):
      counter, ns = (counter + 1) & 15, ns + 20_000_000
      _, data, bus = feedback_frame(cal, counter, raw_one=REST_RAW, raw_two=expected_two(REST_RAW), bad_checksum=bad)
      fb.observe(data, bus, ns)
  rest(30)
  assert not fb.gas_pressed()
  rest(1, bad=True)
  assert fb.gas_pressed()
  rest(17)                                        # 340 ms of good rest frames after the bad one: still held
  assert fb.gas_pressed()
  rest(3)
  assert not fb.gas_pressed()
