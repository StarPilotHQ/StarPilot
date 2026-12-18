import numpy as np
import pytest

from openpilot.starpilot.render_objects import detect
from openpilot.starpilot.render_objects.classes import STOP_SIGN, TRAFFIC_LIGHT, VEHICLE


def _outputs(hits):
  """Raw outputs with every anchor quiet except hits: [(anchor, cls, logit, (l, t, r, b))]."""
  n = detect.priors().shape[0]
  cls = np.full((1, n, len(detect.CLASSES)), -9.0, np.float32)
  reg = np.ones((1, n, 4), np.float32)
  for anchor, c, logit, dist in hits:
    cls[0, anchor, c] = logit
    reg[0, anchor] = dist
  return cls, reg


def _anchor(x, y, stride=8):
  pts = detect.priors()
  offset = {8: 0, 16: 40 * 68, 32: 40 * 68 + 20 * 34}[stride]
  idx = offset + (y // stride) * (detect.INPUT_W // stride) + x // stride
  assert tuple(pts[idx]) == (x, y)
  return idx


def test_letterbox_fits_the_comma_cameras_into_the_input():
  assert detect.letterbox(1344, 760) == detect.Letterbox(544, 308, 544 / 1344, 308 / 760)
  lb = detect.letterbox(1928, 1208)
  assert lb.height == 320 and lb.width == 510 and lb.width % 2 == 0


def test_priors_cover_three_strides_without_half_cell_offset():
  pts = detect.priors()
  assert pts.shape == (40 * 68 + 20 * 34 + 10 * 17, 2)
  assert tuple(pts[0]) == (0, 0) and tuple(pts[1]) == (8, 0) and tuple(pts[68]) == (0, 8)


def test_a_confident_anchor_becomes_a_box_in_frame_pixels():
  lb = detect.letterbox(1344, 760)
  cls, reg = _outputs([(_anchor(272, 200), VEHICLE, 3.0, (20, 30, 40, 10))])
  (box,) = detect.decode(cls, reg, lb, 760)
  assert box.cls == VEHICLE and box.score == pytest.approx(1 / (1 + np.exp(-3)), rel=1e-4)
  assert box.x0 == pytest.approx(252 / lb.sx) and box.x1 == pytest.approx(312 / lb.sx)
  assert box.y0 == pytest.approx(170 / lb.sy) and box.y1 == pytest.approx(210 / lb.sy)


def test_low_scores_sky_cars_and_duplicates_are_dropped():
  lb = detect.letterbox(1344, 760)
  hits = [(_anchor(104, 200), VEHICLE, -1.0, (10, 10, 10, 10)),        # score 0.27: under the 0.35 threshold
          (_anchor(200, 40), VEHICLE, 4.0, (10, 10, 10, 10)),          # bottom edge high in the frame: a false sky box
          (_anchor(200, 40), TRAFFIC_LIGHT, 0.0, (10, 10, 10, 10)),    # a light up there is fine (but the vehicle wins this anchor)
          (_anchor(400, 160), TRAFFIC_LIGHT, 2.0, (20, 20, 20, 20)),
          (_anchor(408, 160), TRAFFIC_LIGHT, 1.0, (20, 20, 20, 20)),   # overlaps the one above: suppressed
          (_anchor(48, 96), STOP_SIGN, 1.5, (12, 12, 12, 12))]
  boxes = detect.decode(*_outputs(hits), lb, 760)
  assert sorted(b.cls for b in boxes) == [TRAFFIC_LIGHT, STOP_SIGN]
  assert boxes[0].score > boxes[1].score


def test_bad_output_shapes_raise():
  with pytest.raises(ValueError):
    detect.decode(np.zeros((1, 10, 6)), np.zeros((1, 10, 4)), detect.letterbox(1344, 760), 760)


def test_nv12_input_letterboxes_with_grey_padding(monkeypatch):
  y = np.full((760, 1344), 128, np.uint8)
  uv = np.full((380, 672, 2), 128, np.uint8)
  out = np.zeros((1, 3, detect.INPUT_H, detect.INPUT_W), np.float32)
  lb = detect.nv12_input(y, uv, out)
  assert np.all(out[0, :, lb.height:, :] == detect.PAD)
  inside = out[0, :, :lb.height, :lb.width]
  assert inside.min() > 110 and inside.max() < 150
  if detect.cv2 is not None:
    monkeypatch.setattr(detect, 'cv2', None)
    plain = np.zeros_like(out)
    detect.nv12_input(y, uv, plain)
    assert np.abs(plain - out).max() <= 3


def test_nested_person_boxes_do_not_duplicate_walkers():
  from openpilot.starpilot.render_objects.classes import PERSON
  a = detect.Box(PERSON, .78, 400., 300., 450., 450.)
  b = detect.Box(PERSON, .72, 457., 307., 505., 451.)
  same = detect.Box(PERSON, .46, 406., 320., 446., 448.)
  pair = detect.Box(PERSON, .41, 401., 300., 500., 453.)
  above = detect.Box(PERSON, .4, 400., 219., 443., 303.)
  vehicle = same._replace(cls=VEHICLE)
  assert detect.individual_people([a, b, same, vehicle, pair, above]) == [a, b, vehicle, above]


def test_tall_weak_vehicle_over_walker_is_not_a_separate_parked_car():
  from openpilot.starpilot.render_objects.classes import PERSON
  person = detect.Box(PERSON, .64, 400., 300., 490., 510.)
  car = detect.Box(VEHICLE, .41, 416., 350., 482., 472.)
  assert detect.resolve_people([person, car]) == [person]
  for different in (car._replace(score=.65), car._replace(x1=568.), car._replace(x0=475., x1=532.)):
    assert detect.resolve_people([person, different]) == [person, different]
  assert detect.resolve_people([car]) == [car]


def test_passing_truck_does_not_spawn_a_second_car_from_its_cab():
  truck = detect.Box(VEHICLE, .92, 742, 340, 1136, 476)
  cab = detect.Box(VEHICLE, .36, 1018, 340, 1149, 451)
  strong = detect.Box(VEHICLE, .82, 1018, 340, 1149, 451)
  next_car = detect.Box(VEHICLE, .39, 1070, 340, 1201, 451)
  far = detect.Box(VEHICLE, .4, 1020, 342, 1074, 390)
  assert detect.resolve_people([cab, truck, next_car, far]) == [truck, next_car, far]
  assert detect.resolve_people([truck, strong]) == [truck, strong]
  assert detect.resolve_people([cab]) == [cab]


def test_yellow_warning_requires_daylight_and_weak_stop_without_red():
  host = np.zeros((1, 3, 80, 100), dtype=np.uint8)
  lb = detect.Letterbox(100, 80, .5, .5)
  box = detect.Box(STOP_SIGN, .44, 20, 60, 60, 100)
  host[0, :, 30:50, 10:30] = np.array([42, 68, 84])[:, None, None]
  assert not detect.yellow_warning(host, lb, box)
  host[0, :, 10:30, 10:30] = np.array([148, 135, 111])[:, None, None]
  assert detect.yellow_warning(host, lb, box)
  assert not detect.yellow_warning(host, lb, box._replace(score=.7))
  assert not detect.yellow_warning(host, lb, box._replace(cls=TRAFFIC_LIGHT))
  assert not detect.yellow_warning(host, lb, box._replace(x0=-2))
  assert not detect.yellow_warning(host, lb, box._replace(y0=12))
  host[0, :, 34:40, 12:20] = np.array([35, 40, 128])[:, None, None]
  assert not detect.yellow_warning(host, lb, box)
