from types import SimpleNamespace as NS

from openpilot.starpilot.ui.onroad_can_errors import BAD, GOOD, IDLE, WARN, CanErrorRate, rate_text


def panda(core0=0, core2=0, harness='normal', ignition=True):
  return [NS(ignitionLine=ignition, harnessStatus=harness,
             canState0=NS(totalErrorCnt=core0), canState2=NS(totalErrorCnt=core2))]


def feed(rate, samples, start_s=0.):
  for i, state in enumerate(samples):
    rate.update(int((start_s + i * .1) * 1e9), state)


def test_rate_over_window():
  r = CanErrorRate()
  feed(r, [panda(core0=3 * i) for i in range(21)])
  assert abs(r.rate - 30.) < 1e-6


def test_needs_a_second_of_data():
  r = CanErrorRate()
  feed(r, [panda(core0=i) for i in range(5)])
  assert r.rate is None


def test_old_samples_leave_the_window():
  r = CanErrorRate()
  feed(r, [panda(core0=100 * i) for i in range(30)])
  feed(r, [panda(core0=2900) for _ in range(60)], start_s=3.)
  assert r.rate == 0.


def test_flipped_reads_core_2():
  r = CanErrorRate()
  feed(r, [panda(core0=1000 * i, core2=i, harness='flipped') for i in range(21)])
  assert abs(r.rate - 10.) < 1e-6


def test_counter_reset_and_ignition_off_restart():
  r = CanErrorRate()
  feed(r, [panda(core0=500 + i) for i in range(21)])
  r.update(int(2.1e9), panda(core0=0))
  assert r.rate is None
  r.update(int(2.2e9), panda(core0=5, ignition=False))
  assert r.rate is None


def test_same_message_not_counted_twice():
  r = CanErrorRate()
  r.update(1, panda(core0=0))
  r.update(1, panda(core0=50))
  r.update(int(1.5e9), panda(core0=15))
  assert abs(r.rate - 10.) < 1e-6


def test_text_and_color():
  assert rate_text(None) == ("CAN err --/s", IDLE)
  assert rate_text(.21) == ("CAN err 0.2/s", GOOD)
  assert rate_text(4.36) == ("CAN err 4.4/s", WARN)
  assert rate_text(31.86) == ("CAN err 32/s", BAD)
