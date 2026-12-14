import numpy as np
from openpilot.starpilot.render_objects import student


def test_sparse_decode_matches_strided_reference():
  lb = student.detect.Letterbox(640, 362, 640/1344, 362/760)
  packed = np.full(student.OUTPUT, -20., dtype=np.float32)
  packed[0, :, 12:] = 3.
  packed[0, 3000, :2] = 2.
  packed[0, 3001, 0] = 1.
  packed[0, 950, 11] = 4.
  packed[0, 3800, :2] = [1., np.nan]
  packed[0, 3810, 0] = np.inf
  ref = np.repeat(packed, 2, axis=1)[:, ::2]
  boxes = student.decode(packed, lb, 760)
  assert [b.cls for b in boxes] == [student.TRAFFIC_LIGHT, 0]
  assert boxes == student.decode(ref, lb, 760)
