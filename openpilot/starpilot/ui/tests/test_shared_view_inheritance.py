from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from openpilot.selfdrive.ui.onroad import cameraview as large_camera
from openpilot.selfdrive.ui.mici.onroad import cameraview as small_camera
from openpilot.selfdrive.ui.onroad import model_renderer as large_model
from openpilot.selfdrive.ui.mici.onroad import model_renderer as small_model
from openpilot.starpilot.ui import path_markers


@pytest.mark.parametrize("module", [large_camera, small_camera])
@pytest.mark.parametrize("use_egl", [False, True])
def test_shared_camera_constructor_preserves_display_specific_clients_and_uniforms(module, use_egl, monkeypatch):
  ui = NS(add_offroad_transition_callback=Mock())
  clients = []
  def client(name, stream, conflate):
    clients.append((name, stream, conflate))
    return NS(stream=stream)
  for target in (large_camera, small_camera):
    monkeypatch.setattr(target, "COMMA_HARDWARE", use_egl)
    monkeypatch.setattr(target, "ui_state", ui)
    monkeypatch.setattr(target, "VisionIpcClient", client)
  monkeypatch.setattr(large_camera, "init_egl", lambda: True)
  monkeypatch.setattr(module.rl, "gen_image_color", Mock())
  monkeypatch.setattr(module.rl, "load_texture_from_image", Mock(return_value=None))
  monkeypatch.setattr(module.rl, "unload_image", Mock())
  shader = Mock(return_value=NS(id=0))
  monkeypatch.setattr(module.rl, "cpu", NS(software=False), raising=False)
  monkeypatch.setattr(module.rl, "load_shader_from_memory", shader)
  monkeypatch.setattr(module.rl, "get_shader_location", lambda *_args: 1)
  stream = module.VisionStreamType.VISION_STREAM_CABIN
  camera = module.CameraView("camerad", stream)
  assert camera._use_egl == use_egl
  expected_shader = module.FRAME_FRAGMENT_SHADER if use_egl else module.TEXTURE_FRAGMENT_SHADER
  assert shader.call_args.args[1] == expected_shader
  assert camera._texture1_loc == (-1 if use_egl else 1)
  assert camera.stream_type == stream
  assert camera.frame is None and camera._color_strength_val.tolist() == [0.0]
  assert camera.texture_y is None and camera.texture_uv is None
  ui.add_offroad_transition_callback.assert_called_once_with(camera._offroad_transition)
  if module is small_camera:
    assert clients == [("camerad", stream, True)]
    assert camera._engaged_val.tolist() == [1]
    assert camera._enhance_driver_val.tolist() == [1]
  else:
    assert len(clients) == len(list(module.VisionStreamType))
    assert camera._road_camera_val.tolist() == [0]


def test_shared_model_constructor_shares_path_markers_and_native_geometry():
  assert issubclass(small_model.ModelRenderer, large_model.ModelGeometry)
  assert issubclass(large_model.ModelRenderer, large_model.ModelGeometry)
  for module in (large_model, small_model):
    renderer = module.ModelRenderer()
    assert isinstance(renderer, path_markers.PathMarkers)
    assert isinstance(renderer._lead, path_markers.LeadMarker)
    assert isinstance(renderer._stop_point, path_markers.StopPoint)
    assert len(renderer._lane_lines) == 4 and len(renderer._road_edges) == 2
    assert renderer._path.raw_points.shape == (0, 3)
    assert renderer._path.raw_points.dtype == np.float32
    renderer.set_transform(np.eye(3))
    np.testing.assert_array_equal(renderer._car_space_transform, np.eye(3, dtype=np.float32))
  assert small_model.ModelRenderer.set_transform is large_model.ModelRenderer.set_transform
  assert small_model.ModelRenderer._update_raw_points is large_model.ModelRenderer._update_raw_points
  assert small_model.ModelRenderer._draw_lane_lines is not large_model.ModelRenderer._draw_lane_lines
