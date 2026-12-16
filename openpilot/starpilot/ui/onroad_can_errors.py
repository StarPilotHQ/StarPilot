from collections import deque

from openpilot.starpilot.ui.presentation import FontRole
from openpilot.starpilot.ui.raylib import rl

WINDOW_NS = 5_000_000_000
MIN_SPAN_S = 1.
WARN_RATE = 1.
BAD_RATE = 10.
FONT_SIZE = 32
PADDING = 12

GOOD = rl.Color(120, 220, 140, 255)
WARN = rl.Color(255, 200, 60, 255)
BAD = rl.Color(255, 90, 80, 255)
IDLE = rl.Color(200, 200, 200, 255)
BACKDROP = rl.Color(0, 0, 0, 150)


class CanErrorRate:
  """Truck-side CAN errors per second over the last WINDOW_NS, from the panda's cumulative counter."""

  def __init__(self):
    self._samples: deque[tuple[int, int]] = deque()
    self._last_mono: int | None = None
    self._flipped: bool | None = None

  def update(self, mono_ns: int, panda_states) -> None:
    if mono_ns == self._last_mono or not len(panda_states):
      return
    self._last_mono = mono_ns
    panda = panda_states[0]
    if not panda.ignitionLine:
      self._samples.clear()
      return
    # The panda swaps physical cores with harness orientation; core 2 faces the truck when flipped.
    flipped = str(panda.harnessStatus) == 'flipped'
    count = (panda.canState2 if flipped else panda.canState0).totalErrorCnt
    if flipped != self._flipped or (self._samples and count < self._samples[-1][1]):
      self._samples.clear()
    self._flipped = flipped
    self._samples.append((mono_ns, count))
    while mono_ns - self._samples[0][0] > WINDOW_NS:
      self._samples.popleft()

  @property
  def rate(self) -> float | None:
    if len(self._samples) < 2:
      return None
    (t0, c0), (t1, c1) = self._samples[0], self._samples[-1]
    span = (t1 - t0) / 1e9
    return (c1 - c0) / span if span >= MIN_SPAN_S else None


def rate_text(rate: float | None) -> tuple[str, rl.Color]:
  if rate is None:
    return "CAN err --/s", IDLE
  value = f"{rate:.1f}" if rate < 10 else f"{rate:.0f}"
  color = BAD if rate >= BAD_RATE else WARN if rate >= WARN_RATE else GOOD
  return f"CAN err {value}/s", color


def render_can_errors(fonts, rate: float | None, right: float, bottom: float) -> None:
  text, color = rate_text(rate)
  size = fonts.measure(text, FontRole.SEMI_BOLD, FONT_SIZE)
  box = rl.Rectangle(right - size.width - 2 * PADDING, bottom - size.height - 2 * PADDING,
                     size.width + 2 * PADDING, size.height + 2 * PADDING)
  rl.draw_rectangle_rounded(box, .4, 8, BACKDROP)
  fonts.draw(text, FontRole.SEMI_BOLD, FONT_SIZE, box.x + PADDING, box.y + PADDING, color)
