import os
import sys
from unittest.mock import patch

import pytest

from openpilot.starpilot.ui.native import renderer


@pytest.mark.parametrize(("load_error", "expected"), [(None, "1"), (ImportError("no GPU library"), None)])
def test_only_a_loaded_gpu_backend_leaves_color_calibration_to_the_display(load_error, expected):
  with patch.dict(os.environ), patch.dict(sys.modules), \
       patch.object(renderer.Path, "is_file", return_value=True), \
       patch.object(renderer, "high_resolution_panel", return_value=True), \
       patch.object(renderer, "_load_extension", side_effect=load_error):
    os.environ.pop("RAYLIB_BACKEND", None)
    os.environ.pop("DISABLE_COLOR_CORRECTION", None)
    for name in ("raylib_nb", renderer._BACKEND, renderer._ADAPTER):
      sys.modules.pop(name, None)
    renderer.select_accelerated_backend()
    assert os.environ.get("DISABLE_COLOR_CORRECTION") == expected
