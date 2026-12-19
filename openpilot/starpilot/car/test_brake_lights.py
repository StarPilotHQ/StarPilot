from types import SimpleNamespace as NS

from openpilot.starpilot.car.brake_lights import KEY, detected_vehicle, pending_update


def test_detection_is_persistent_and_vehicle_specific(tmp_path):
  params = NS(get_param_path=lambda key: tmp_path / key)
  first = NS(carFingerprint="MODEL_A", carVin="1" * 17)
  second = NS(carFingerprint="MODEL_A", carVin="2" * 17)
  assert detected_vehicle(params, first) is None
  update = pending_update(params, first)
  assert update and first.carVin.encode() not in update
  assert detected_vehicle(params, first) is None
  (tmp_path / KEY).write_bytes(update)
  identity = detected_vehicle(params, first)
  assert identity and pending_update(params, first) is None
  assert detected_vehicle(params, second) is None
  update = pending_update(params, second)
  assert update
  (tmp_path / KEY).write_bytes(update)
  assert detected_vehicle(params, first) == identity
  assert detected_vehicle(params, second) not in (None, identity)
  assert detected_vehicle(params, NS(carFingerprint="MODEL_B", carVin=first.carVin)) is None


def test_fingerprint_fallback_and_missing_vehicle(tmp_path):
  params = NS(get_param_path=lambda key: tmp_path / key)
  cp = NS(carFingerprint="MODEL_A", carVin="0" * 17)
  update = pending_update(params, cp)
  assert update
  (tmp_path / KEY).write_bytes(update)
  assert detected_vehicle(params, NS(carFingerprint="MODEL_A"))
  for unknown in (None, NS(carFingerprint=""), NS(carFingerprint="MODEL_A", notCar=True)):
    assert pending_update(params, unknown) is None
    assert detected_vehicle(params, unknown) is None
