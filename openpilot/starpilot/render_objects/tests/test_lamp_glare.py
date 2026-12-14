import numpy as np
from openpilot.starpilot.render_objects import detect


def _light(patch, x=110, y=60, score=.6):
  h, w = patch.shape[:2]
  image = np.zeros((1, 3, 384, 640), dtype=np.uint8)
  image[0, :, y:y+h, x:x+w] = patch.transpose(2, 0, 1)
  box = detect.Box(3, score, x, y, x+w, y+h)
  return detect.observed_lamp(image, detect.Letterbox(640, 362, 1., 1.), box)


def test_glare_needs_a_red_halo_and_bright_upper_core():
  patch = np.full((20, 15, 3), [30, 25, 153], np.uint8)
  patch[:10, :, 2] = 230
  patch[4:8, 6:10] = 255
  assert detect.lamp_evidence(patch) == 0
  assert _light(patch) == 1
  assert _light(patch, score=.38) == 0
  assert _light(patch, y=200) == 0
  assert _light(patch[::-1]) == 0
  assert _light(patch[:, :3]) == 0
  orange = patch.copy()
  orange[:, :, 1] = np.maximum(orange[:, :, 1], 95)
  assert _light(orange) == 0
  patch[14:17, 6:10] = [240, 240, 30]
  assert _light(patch) == 0


def test_dim_outer_head_does_not_show_a_round_green():
  patch = np.zeros((30, 15, 3), np.uint8)
  patch[21:24, 6:10] = [220, 240, 30]
  assert _light(patch, x=310) == 2
  assert _light(patch, x=550) == 0
  assert _light(patch, x=18) == 0
  patch[22, 7:9] = [245, 255, 193]
  assert detect.lamp_evidence(patch) == 2
  assert _light(patch, x=550) == 2


def test_detector_colour_fills_in_and_disagreement_stays_unknown():
  dark = np.full((30, 12, 3), 20, np.uint8)
  image = np.zeros((1, 3, 384, 640), dtype=np.uint8)
  image[0, :, 60:90, 300:312] = dark.transpose(2, 0, 1)
  lb = detect.Letterbox(640, 362, 1., 1.)
  assert detect.observed_lamp(image, lb, detect.Box(3, .6, 300, 60, 312, 90)) == 0
  assert detect.observed_lamp(image, lb, detect.Box(3, .6, 300, 60, 312, 90, 1)) == 1
  assert detect.observed_lamp(image, lb, detect.Box(3, .6, 300, 60, 312, 90, 2)) == 2
  assert detect.observed_lamp(image, lb, detect.Box(3, .3, 300, 60, 312, 90, 2)) == 0, 'too unsure to be a signal'
  patch = np.full((30, 12, 3), 20, np.uint8)
  patch[:12, :, 2] = 240
  patch[:12, :, :2] = 40
  image[0, :, 60:90, 300:312] = patch.transpose(2, 0, 1)
  assert detect.observed_lamp(image, lb, detect.Box(3, .6, 300, 60, 312, 90)) == 1
  assert detect.observed_lamp(image, lb, detect.Box(3, .6, 300, 60, 312, 90, 2)) == 0
