"""Frozen V-ASM crop/side mapping with malformed and stale input boundaries."""

import json

import pytest

from openpilot.starpilot.spot_monitor.policy import (
  WarningPolicy, class_one_confidence, crop_for_side, decode_annotation, encode_annotation, polygon_pixels,
)


ONE_SIDE = {"version": 1, "width": 200, "height": 100,
            "poly_left": [[10, 10], [80, 10], [80, 80], [10, 80]], "poly_right": []}


def test_frozen_pixel_polygons_normalize_and_even_nv12_crop():
  annotation = decode_annotation(json.dumps(ONE_SIDE).encode())
  assert annotation.configured_sides == ("left",)
  assert annotation.camera_left is not None
  assert annotation.camera_left[0] == (0.05, 0.1)
  assert crop_for_side(annotation, "right", 200, 100) is None
  crop = crop_for_side(annotation, "left", 200, 100)
  assert crop is not None
  assert (crop.x, crop.y, crop.width, crop.height) == (10, 10, 72, 72)
  assert crop is not None
  doubled = crop_for_side(annotation, "left", 400, 200)
  assert doubled is not None
  assert (doubled.x, doubled.y, doubled.width, doubled.height) == (20, 20, 142, 142)
  assert decode_annotation(encode_annotation(annotation)) == annotation


def test_rectangular_crop_has_even_nv12_bounds():
  config = {"version": 1, "width": 200, "height": 100,
            "poly_left": [[10, 10], [110, 10], [110, 50], [10, 50]], "poly_right": []}
  crop = crop_for_side(decode_annotation(json.dumps(config)), "left", 200, 100)
  assert crop is not None
  assert (crop.x, crop.y, crop.width, crop.height) == (10, 10, 102, 42)
  assert crop is not None


def test_frozen_float32_pixel_projection_same_and_cross_resolution():
  config = {"version": 1, "width": 1928, "height": 1208,
            "poly_left": [[1609, 480], [1861, 480], [1861, 552], [1609, 552]], "poly_right": []}
  annotation = decode_annotation(json.dumps(config))
  assert polygon_pixels(annotation, "left", 1928, 1208)[0] == (1609, 480)
  same = crop_for_side(annotation, "left", 1928, 1208)
  assert same is not None
  assert (same.x, same.y, same.width, same.height) == (1608, 480, 254, 74)
  assert polygon_pixels(annotation, "left", 1344, 760)[0] == (1121, 301)
  scaled = crop_for_side(annotation, "left", 1344, 760)
  assert scaled is not None
  assert (scaled.x, scaled.y, scaled.width, scaled.height) == (1120, 300, 178, 48)

  config = {"version": 1, "width": 1344, "height": 760,
            "poly_left": [[448, 253], [635, 253], [635, 346], [448, 346]], "poly_right": []}
  annotation = decode_annotation(json.dumps(config))
  crop = crop_for_side(annotation, "left", 1344, 760)
  assert crop is not None
  assert (crop.x, crop.y, crop.width, crop.height) == (448, 252, 188, 96)


@pytest.mark.parametrize("changed", [
  {"width": 0}, {"width": True}, {"width": 201}, {"poly_left": [[1, 1], [2, 2]]},
  {"poly_left": [[1, 1], [2, 2], [3, 3]]}, {"poly_left": [[1, 1], [2, 1], [2, float("nan")]]},
  {"poly_left": [[1, 1], [201, 1], [2, 2]]},
  {"poly_left": [[10, 10], [80, 80], [10, 80], [80, 10]]},
  {"poly_left": [[10, 10], [80, 10], [80, 80], [40, 10], [10, 80]]},
  {"poly_left": [[10, 10], [80, 10], [80, 80], [10, 80], [10, 10]]},
  {"version": True}, {"version": 2},
  {"poly_left": [], "poly_right": []},
])
def test_malformed_annotations_rejected(changed):
  with pytest.raises(ValueError):
    decode_annotation(json.dumps({**ONE_SIDE, **changed}))


def test_duplicate_unknown_oversized_and_nonfinite_json_rejected():
  for raw in (b'{"width":200,"width":200,"height":100,"poly_left":[],"poly_right":[]}',
              json.dumps({key: value for key, value in ONE_SIDE.items() if key != "version"}).encode(),
              json.dumps({**ONE_SIDE, "unknown": 1}).encode(),
              b" " * 8193,
              json.dumps(ONE_SIDE).replace("200", "NaN", 1).encode()):
    with pytest.raises(ValueError):
      decode_annotation(raw)


def test_class_one_and_camera_to_display_swap_with_hysteresis():
  assert class_one_confidence([0.05, 0.95]) == 0.95
  for malformed in ([0.9], [0.1, float("nan")], [0.1, 1.1], [], None):
    assert class_one_confidence(malformed) == 0.0
  policy = WarningPolicy()
  for i in range(1, 10):
    state = policy.update("left", [0.01, 0.99], now=i * 0.05, dt=0.05)
  assert state.display_right and not state.display_left
  assert state.display_right_confidence == 0.99
  assert policy.update("left", [0.4, 0.6], now=0.50, dt=0.05).display_right
  for i in range(11, 25):
    state = policy.update("left", [0.9, 0.1], now=i * 0.05, dt=0.05)
  assert not state.display_right
  assert not policy.update("left", [0.1, float("nan")], now=1.3, dt=0.05).display_right


def test_vasm_ema_matches_training_reference_and_gap_resets_confirmation():
  policy = WarningPolicy()
  ema, on_seconds, active = 0.0, 0.0, False
  now = 0.0
  for raw, dt in [(0.99, .05)] * 15 + [(0.1, .1)] * 12 + [(0.95, .05)] * 12:
    now += dt
    alpha = 1 - (1 - (.5 if raw >= ema else .15)) ** (dt * 20)
    ema += alpha * (raw - ema)
    if not active:
      on_seconds = on_seconds + dt if ema >= .85 else 0.0
      active = on_seconds + 1e-9 >= .3
    elif ema < .425:
      active, on_seconds = False, 0.0
    state = policy.update("left", [1-raw, raw], now=now, dt=dt)
    assert state.display_right == active
    assert policy.score['left'] == pytest.approx(ema)
  assert not policy.state(now + 3.01).display_right
  assert not policy.update("left", [0.0, 1.0], now=now + 3.1, dt=3.1).display_right


def test_disabled_or_clock_invalid_reset_never_retains_warning():
  policy = WarningPolicy()
  assert policy.update("right", [0.02, 0.98], now=1.0, dt=1.0).display_left
  policy.reset()
  assert not policy.state(1.1).display_left
  assert policy.update("right", [0.02, 0.98], now=2.0, dt=1.0).display_left
  assert not policy.update("right", [0.02, 0.98], now=1.9, dt=1.0).display_left
  with pytest.raises(ValueError):
    policy.update("middle", [0.02, 0.98], now=2.1, dt=1.0)


def test_reversed_status_clock_clears_history_without_resurrection():
  policy = WarningPolicy()
  assert policy.update("left", [0.02, 0.98], now=5.0, dt=1.0).display_right
  assert not policy.state(4.0).display_right
  assert not policy.state(5.1).display_right
