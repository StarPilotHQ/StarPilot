from openpilot.starpilot.ui.stream_pacing import RATE_SETTLE_S, STREAMING_FPS, TOUCH_HOLD_S, VBLANK_S, StreamPacing


def make(active=True):
  now = [100.0]
  slept = []
  def sleep(seconds):
    slept.append(seconds)
    now[0] += seconds
  pacing = StreamPacing(active=lambda: active, clock=lambda: now[0], sleep=sleep)
  return pacing, now, slept


def frame(pacing, now, build=0.005, **kw):
  pacing.wait(**{'onroad': True, 'alert': False, 'touched': False, **kw})
  now[0] += build


def test_streaming_frames_start_a_slow_frame_apart():
  pacing, now, slept = make()
  starts = []
  for _ in range(5):
    frame(pacing, now)
    assert pacing.started_at is not None
    starts.append(pacing.started_at)
  gaps = [b - a for a, b in zip(starts, starts[1:], strict=False)]
  assert all(abs(gap - (1 / STREAMING_FPS - VBLANK_S)) < 1e-9 for gap in gaps)


def test_full_rate_without_the_stream_offroad_or_with_an_alert():
  for active, kw in ((False, {}), (True, {'onroad': False}), (True, {'alert': True})):
    pacing, now, slept = make(active)
    for _ in range(4):
      frame(pacing, now, **kw)
    assert slept == [], (active, kw)


def test_the_frame_rate_monitor_expects_the_slow_rate_until_the_measured_rate_catches_up():
  rates, now = [], [100.0]
  pacing = StreamPacing(active=lambda: True, rate=rates.append, clock=lambda: now[0], sleep=lambda s: None)
  pacing.wait(onroad=True, alert=False, touched=False)
  pacing.wait(onroad=True, alert=False, touched=False)
  assert rates == [STREAMING_FPS]
  pacing.wait(onroad=True, alert=True, touched=False)
  now[0] += RATE_SETTLE_S / 2
  pacing.wait(onroad=True, alert=True, touched=False)
  assert rates == [STREAMING_FPS], 'raylib still averages the slow frames'
  now[0] += RATE_SETTLE_S / 2
  pacing.wait(onroad=True, alert=True, touched=False)
  assert rates == [STREAMING_FPS, None]
  pacing.wait(onroad=True, alert=False, touched=False)
  now[0] += 0.1
  pacing.wait(onroad=True, alert=True, touched=False)
  now[0] += 0.5
  pacing.wait(onroad=False, alert=False, touched=False)
  pacing.wait(onroad=True, alert=False, touched=False)
  assert rates == [STREAMING_FPS, None, STREAMING_FPS], 'slow again before it settled: never told full rate'


def test_a_touch_keeps_full_rate_for_a_while():
  pacing, now, slept = make()
  frame(pacing, now, touched=True)
  while now[0] < 100.0 + TOUCH_HOLD_S - 0.1:
    frame(pacing, now, build=0.016)
  assert slept == []
  for _ in range(10):
    frame(pacing, now, build=0.016)
  assert slept, 'slow again once the screen has been left alone'
