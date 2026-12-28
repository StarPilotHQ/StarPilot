from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np

from openpilot.selfdrive.ui.mici.onroad import model_renderer as model
from openpilot.starpilot.navigation import nav_head_channel as channel


def test_nav_head_overlay_is_separate_and_left_positive(monkeypatch):
  ui = NS(started_frame=1, params=Mock())
  monkeypatch.setattr(model, 'ui_state', ui)
  draw = Mock()
  monkeypatch.setattr(model, 'draw_polygon', draw)
  latest = Mock(return_value=None)
  monkeypatch.setattr(channel, 'latest', latest)
  view = object.__new__(model.ModelRenderer)
  view._nav_head_drive = None
  view._path_offset_z = 1.
  view._rect = model.rl.Rectangle(10, 20, 600, 400)
  view._clip_region = view._rect
  view._car_space_transform = np.array([[300, 100, 0], [100, 0, 100], [1, 0, 0]], np.float32)
  road = np.array([[0, 0, 0], [100, 0, 5]], np.float32)
  view._path = model.ModelPoints(raw_points=road.copy())

  ui.params.get_bool.return_value = False
  view._draw_nav_head()
  latest.assert_not_called()
  ui.started_frame += 1
  ui.params.get_bool.return_value = True
  view._draw_nav_head()
  draw.assert_not_called()

  prediction = np.column_stack((np.arange(5, 101, 5), np.ones(20), np.zeros(20))).astype(np.float32)
  latest.return_value = channel.Frame(1, 1, prediction, np.array([1, 0, 0]), 60.)
  view._draw_nav_head()
  draw.assert_called_once()
  _, polygon, color = draw.call_args.args
  assert polygon.shape == (40, 2) and color.b == 255
  np.testing.assert_allclose(polygon[[0, -1]], [[287, 145], [293, 145]])
  np.testing.assert_array_equal(view._path.raw_points, road)
  np.testing.assert_array_equal(prediction[:, 1:], np.tile([1, 0], (20, 1)))
