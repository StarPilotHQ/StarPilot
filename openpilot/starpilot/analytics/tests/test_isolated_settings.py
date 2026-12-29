"""Usage settings snapshot collected in a child process."""
import unittest

from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.starpilot.analytics.isolated_settings import collect_settings_isolated
from openpilot.starpilot.analytics.settings import collect_settings
from openpilot.starpilot.galaxy.tests.test_isolated_analysis import script


class IsolatedSettingsTest(unittest.TestCase):
  def test_child_matches_in_process_snapshot(self):
    cp = car.CarParams.new_message()
    cp.brand = 'honda'
    cp.carFingerprint = 'HONDA_CIVIC_2022'
    cp.openpilotLongitudinalControl = True
    for value in (None, cp):
      with self.subTest(car_params=value is not None):
        inline = collect_settings(Params(), value)
        self.assertTrue(inline)
        self.assertEqual(collect_settings_isolated(value, permitted=lambda: True), inline)

  def test_car_params_reach_the_child(self):
    cp = car.CarParams.new_message()
    cp.carFingerprint = 'HONDA_CIVIC_2022'
    worker = script("from opendbc.car.structs import car\nimport base64\n" +
                    "with car.CarParams.from_bytes(base64.b64decode(request['car_params'])) as r:\n" +
                    "  print(json.dumps({'result': {'fingerprint': str(r.carFingerprint)}}))")
    self.assertEqual(collect_settings_isolated(cp, permitted=lambda: True, worker=worker), {'fingerprint': 'HONDA_CIVIC_2022'})

  def test_failure_cancel_and_timeout_raise(self):
    cases = ((script("print(json.dumps({'error': 'KeyError', 'message': 'x'}))"), lambda: True, 30),
             (script("print('[1]')"), lambda: True, 30),
             (script("time.sleep(30)"), lambda: True, .5),
             (script("time.sleep(30)"), lambda: False, 30))
    for worker, permitted, timeout in cases:
      with self.subTest(worker=worker[-1][-40:]), self.assertRaises(RuntimeError):
        collect_settings_isolated(None, permitted=permitted, timeout=timeout, worker=worker)


if __name__ == '__main__':
  unittest.main()
