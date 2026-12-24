"""The software road view's NV12 conversion: whole frames normally, two halves at once for the StarPort car view."""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from openpilot.selfdrive.ui.onroad import cameraview


@pytest.fixture
def calls(monkeypatch):
  calls = []
  fake = SimpleNamespace(Rectangle=lambda x, y, width, height: (x, y, width, height), cpu=SimpleNamespace(nv12=lambda *args: calls.append(args)))
  monkeypatch.setattr(cameraview, "rl", fake)
  return calls


def draw(data, new_frame=True):
  dst = cast(Any, SimpleNamespace(x=-10, y=-20, width=1300, height=780))
  cameraview.draw_nv12_software(data, 1000 * 768, 1000, 1000, 760, dst,
                                False, "curve", 256, new_frame)


def test_comma_ui_converts_whole_frames(calls, monkeypatch):
  monkeypatch.setattr(cameraview, "FAST_NV12", False)
  data = memoryview(bytearray(1000 * 1200))
  draw(data)
  [(frame, uv_offset, stride, width, height, dst, *_rest, new_frame)] = calls
  assert (uv_offset, stride, width, height, new_frame) == (768_000, 1000, 1000, 760, True) and frame is data


def test_car_view_converts_new_frames_as_halves_that_tile_the_frame(calls, monkeypatch):
  monkeypatch.setattr(cameraview, "FAST_NV12", True)
  data = memoryview(bytearray(1000 * 1200))
  draw(data)
  halves = sorted(calls, key=lambda call: call[5][1])
  assert [call[4] for call in halves] == [380, 380]
  (top, bottom) = halves
  assert top[5] == (-10, -20, 1300, 390) and bottom[5] == (-10, 370, 1300, 390)
  # The bottom half starts 380 rows in; its chroma starts 190 chroma rows in, measured from that first pixel.
  assert len(bottom[0]) == len(data) - 380_000 and bottom[1] == 768_000 + 190_000 - 380_000
  assert top[1] == 768_000 and all(call[-1] for call in calls)


def test_repeated_frames_use_raylibs_cache_in_one_call(calls, monkeypatch):
  monkeypatch.setattr(cameraview, "FAST_NV12", True)
  draw(memoryview(bytearray(1000 * 1200)), new_frame=False)
  assert len(calls) == 1 and calls[0][-1] is False
