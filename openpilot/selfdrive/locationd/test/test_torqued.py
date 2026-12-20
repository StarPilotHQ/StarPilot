import numpy as np
from openpilot.cereal import log
from openpilot.selfdrive.locationd.helpers import NPQueue, Pose, PoseCalibrator
from opendbc.car.structs import car
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.locationd.torqued import TorqueEstimator


class TestTorqued(OpenpilotTestCase):
  def test_queue_exposes_only_latest_complete_points(self):
    queue = NPQueue(maxlen=3, rowsize=2)
    assert queue.arr.shape == (0, 2)
    points = [[float(i), -i / 3] for i in range(8)]
    for i, point in enumerate(points):
      queue.append(point)
      np.testing.assert_array_equal(queue.arr, points[:i + 1][-3:])

  def test_calibrated_measurements_match_full_pose(self):
    calibrator = PoseCalibrator()
    msg = log.DeviceMotion.new_message()
    msg.orientationNED = {'x': -.15, 'y': .06, 'z': .7}
    msg.accelerationDevice = {'x': -.8, 'y': 1.5, 'z': .2, 'xStd': .1, 'yStd': .03, 'zStd': .2}
    msg.angularVelocityDevice = {'x': .1, 'y': -.3, 'z': .02, 'xStd': .001, 'yStd': .002, 'zStd': .004}
    for rpy in ([0., 0., 0.], [.1, -.15, .03]):
      calibrator.feed_extrinsics_calibration(log.ExtrinsicsCalibration.new_message(rpyCalib=rpy))
      expected = calibrator.build_calibrated_pose(Pose.from_device_motion(msg))
      for actual in (calibrator.calibrated_attitude(msg), calibrator.calibrated_dynamics(msg)):
        for name, measurement in actual._asdict().items():
          np.testing.assert_array_equal(measurement.xyz, getattr(expected, name).xyz)
          np.testing.assert_array_equal(measurement.xyz_std, getattr(expected, name).xyz_std)

  def test_cal_percent(self):
    est = TorqueEstimator(car.CarParams())
    msg = est.get_msg()
    assert msg.lateralTorqueParameters.calPerc == 0

    for (low, high), min_pts in zip(est.filtered_points.buckets.keys(),
                                    est.filtered_points.buckets_min_points.values(), strict=True):
      for _ in range(int(min_pts)):
        est.filtered_points.add_point((low + high) / 2.0, 0.0)

    # enough bucket points, but not enough total points
    msg = est.get_msg()
    assert msg.lateralTorqueParameters.calPerc == (len(est.filtered_points) / est.min_points_total * 100 + 100) / 2

    # add enough points to bucket with most capacity
    key = list(est.filtered_points.buckets)[0]
    for _ in range(est.min_points_total - len(est.filtered_points)):
      est.filtered_points.add_point((key[0] + key[1]) / 2.0, 0.0)

    msg = est.get_msg()
    assert msg.lateralTorqueParameters.calPerc == 100
