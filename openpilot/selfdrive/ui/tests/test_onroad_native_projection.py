"""The on-road renderer's native ribbon projection gives exactly the NumPy polygons."""

from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.selfdrive.ui.onroad import model_renderer
from openpilot.selfdrive.ui.onroad.model_renderer import ModelRenderer

pytestmark = pytest.mark.skipif(model_renderer.project_ribbons is None, reason="native ribbon module not built")


def test_native_projection_matches_numpy(monkeypatch):
  rng = np.random.default_rng(7)
  base = np.array([[0, 600, 0], [0, 300, 900], [1, 0, 0]], np.float32) @ np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1]], np.float32)
  for _ in range(400):
    n = 33
    x = np.sort(rng.uniform(-5, 200, n)).astype(np.float32)
    lines = [np.stack([x, (rng.uniform(-6, 6) + rng.normal(0, 0.3, n).cumsum()).astype(np.float32),
                       rng.uniform(-1.5, 1.5, n).astype(np.float32)], 1) for _ in range(rng.integers(1, 7))]
    lines[0] = lines[0][:int(rng.integers(0, n + 1))]
    view = SimpleNamespace(_car_space_transform=(base + rng.normal(0, 20, (3, 3))).astype(np.float32),
                           _clip_region=SimpleNamespace(x=float(rng.uniform(-300, 0)), y=float(rng.uniform(-300, 0)),
                                                        width=float(rng.uniform(800, 2500)), height=float(rng.uniform(400, 1500))))
    args = ([float(rng.uniform(0, 1)) for _ in lines], float(rng.choice([0.0, rng.uniform(0.5, 1.6)])), int(rng.integers(0, n)),
            float(rng.uniform(0, 200)), bool(rng.integers(0, 2)))
    native = ModelRenderer._map_lines_to_polygons(view, lines, *args)
    monkeypatch.setattr(model_renderer, "project_ribbons", None)
    reference = ModelRenderer._map_lines_to_polygons(view, lines, *args)
    monkeypatch.undo()
    assert len(native) == len(reference)
    for got, want in zip(native, reference, strict=True):
      assert got.dtype == want.dtype and got.shape == want.shape
      np.testing.assert_array_equal(got, want)
