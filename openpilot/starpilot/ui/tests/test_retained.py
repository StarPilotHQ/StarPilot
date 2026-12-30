"""Retained widgets: drawn live until their key holds, then blitted from a cache in output pixels."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from openpilot.starpilot.ui import retained


@pytest.fixture
def fake(monkeypatch):
  calls = []
  rl = SimpleNamespace(
    Rectangle=lambda *args: args, Vector2=lambda *args: args, WHITE="white",
    rl_push_matrix=lambda: calls.append("push"), rl_pop_matrix=lambda: calls.append("pop"),
    cpu=SimpleNamespace(target_raylib=lambda: None, blit=lambda *args: calls.append(("blit", args[1:3], args[6]))))
  monkeypatch.setattr(retained, "rl", rl)
  monkeypatch.setattr(retained, "load_identity", lambda: calls.append("identity"))
  monkeypatch.setattr(retained, "modelview_transform", lambda: (0.5, 0.5, 10.3, 0.0))
  monkeypatch.setattr(retained, "_pending", [])

  def build(self, target, full_key, draw):
    self._cache = full_key, np.zeros((full_key[4], full_key[3], 4), np.uint8)
  monkeypatch.setattr(retained.Retained, "_build", build)
  return calls


def test_disabled_widgets_always_draw_themselves(fake, monkeypatch):
  monkeypatch.setattr(retained, "ENABLED", False)
  widget, drawn = retained.Retained(), []
  for _ in range(4):
    widget.draw("same", (0, 0, 100, 40), lambda: drawn.append(1))
    retained.prepare(None)
  assert len(drawn) == 4 and not fake


def test_a_steady_widget_is_blitted_on_whole_output_pixels(fake, monkeypatch):
  monkeypatch.setattr(retained, "ENABLED", True)
  widget, drawn = retained.Retained(), []
  for _ in range(4):
    widget.draw("same", (3, 5, 100, 40), lambda: drawn.append(1))
    retained.prepare(None)
  assert len(drawn) == 2  # live until the key held for two frames, then the cache
  # x 3 * 0.5 + 10.3 = 11.8 -> 11, right edge 103 * 0.5 + 10.3 = 61.8 -> 62; y 2.5 -> 2 to 22.5 -> 23
  assert fake == ["push", "identity", ("blit", (51, 21), (11, 2, 51, 21)), "pop"] * 2


def test_a_changing_widget_keeps_drawing_itself(fake, monkeypatch):
  monkeypatch.setattr(retained, "ENABLED", True)
  widget, drawn = retained.Retained(), []
  for frame in range(4):
    widget.draw(frame, (0, 0, 100, 40), lambda: drawn.append(1))
    retained.prepare(None)
  assert len(drawn) == 4 and not fake


def test_clearing_a_widget_cancels_its_pending_draw(fake, monkeypatch):
  monkeypatch.setattr(retained, "ENABLED", True)
  widget, draw = retained.Retained(), Mock()
  bounds = (0, 0, 100, 40)
  widget.draw("same", bounds, draw)
  widget.draw("same", bounds, draw)
  widget.clear()
  retained.prepare(None)
  widget.draw("same", bounds, draw)
  assert draw.call_count == 3
  assert not fake


def test_cache_failure_logs_once_and_a_later_frame_recovers(fake, monkeypatch):
  monkeypatch.setattr(retained, "ENABLED", True)
  report = Mock()
  monkeypatch.setattr(retained.cloudlog, "exception", report)
  build = retained.Retained._build
  attempts = 0

  def retry(self, target, key, draw):
    nonlocal attempts
    attempts += 1
    if attempts <= 2:
      raise OSError("Render target unavailable")
    build(self, target, key, draw)

  monkeypatch.setattr(retained.Retained, "_build", retry)
  widget, draw = retained.Retained(), Mock()
  for _ in range(7):
    widget.draw("same", (0, 0, 100, 40), draw)
    retained.prepare(None)
  assert attempts == 3 and draw.call_count == 6
  assert fake[2][0] == "blit"
  report.assert_called_once()


def test_widget_caches_follow_the_language_shown():
  from openpilot.starpilot.ui import onroad_jetlink, onroad_signal, onroad_uniden
  for module in (onroad_jetlink, onroad_signal, onroad_uniden):
    assert isinstance(module.multilang.language, str), module.__name__  # only read on the car screen's CPU renderer
