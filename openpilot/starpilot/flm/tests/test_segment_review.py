from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import zstandard as zstd

from openpilot.starpilot.flm.offroad_partial import partial_inventory, walk_partial_route
from openpilot.starpilot.flm.offroad_route import PartialRouteReceipt, RouteInputError
from openpilot.starpilot.flm.segment_review import request, run_pending, snapshot
from openpilot.starpilot.flm.tests import test_offroad_fault_isolation as recordings

ROUTE = '00000012--0123456789'
PREFERENCE = {'valid': True, 'parked': True, 'controller': 'torque', 'vehicle': 'test vehicle'}


@pytest.mark.parametrize('ending', ['endOfSegment', 'endOfRoute'])
def test_only_selected_segment_is_read(tmp_path, ending):
  maker = recordings.TestPartialDriveReview()
  _, previous, _ = maker.segment(tmp_path, 18, 0)
  route_id, source, _ = maker.segment(tmp_path, 18, 1, ending=ending)
  _, following, _ = maker.segment(tmp_path, 18, 2)
  previous.write_bytes(b'not a recording')
  following.write_bytes(b'not a recording')
  before = source.read_bytes()
  inventory = partial_inventory(tmp_path, route_id, permitted=lambda: True, selected_segment=1)
  consumed = []
  receipt = walk_partial_route(tmp_path, inventory, permitted=lambda: True, consume=lambda n, rows: consumed.append(n))
  assert type(receipt) is PartialRouteReceipt
  assert consumed == [1] and receipt.decoded_segments == (1,)
  assert receipt.completed_wall_ns == 0 and not receipt.omitted_segments
  assert source.read_bytes() == before


def test_damaged_selection_does_not_substitute_other_segment(tmp_path):
  maker = recordings.TestPartialDriveReview()
  maker.segment(tmp_path, 18, 0)
  route_id, source, _ = maker.segment(tmp_path, 18, 1)
  source.write_bytes(b'damaged')
  inventory = partial_inventory(tmp_path, route_id, permitted=lambda: True, selected_segment=1)
  with pytest.raises(RouteInputError):
    walk_partial_route(tmp_path, inventory, permitted=lambda: True, consume=Mock(side_effect=AssertionError('Unexpected segment')))


def test_parked_queue_runs_once_and_keeps_result(tmp_path):
  path = tmp_path / 'review.json'
  payload = {'routeId': ROUTE, 'segment': 1}
  permitted = False
  worker = SimpleNamespace(permitted=lambda: permitted)
  with pytest.raises(ValueError, match='Park'):
    request(payload, lambda: {**PREFERENCE, 'parked': False}, lambda: True, path=path)
  request(payload, lambda: PREFERENCE, lambda: True, path=path)
  with pytest.raises(ValueError, match='already queued'):
    request(payload, lambda: PREFERENCE, lambda: True, path=path)
  run_pending(worker, path=path, review=Mock(side_effect=AssertionError('Review ran without parked permission')))
  assert snapshot(path)['state'] == 'queued'
  permitted = True

  def review(_worker, job):
    assert job['routeId'] == ROUTE and job['segment'] == 1
    assert snapshot(path)['state'] == 'running'
    return {'findings': [], 'model': 'Recorded selection'}

  run_pending(worker, path=path, review=review)
  assert snapshot(path)['state'] == 'complete' and snapshot(path)['findings'] == []
  run_pending(worker, path=path, review=Mock(side_effect=AssertionError('Completed review repeated')))


@pytest.mark.parametrize('segment', [True, -1, '1', [1, 2], 2048])
def test_request_requires_one_segment(tmp_path, segment):
  with pytest.raises(ValueError, match='Choose one'):
    request({'routeId': ROUTE, 'segment': segment}, lambda: PREFERENCE, lambda: True, path=tmp_path / 'review.json')


def test_parked_dispatch_analyzes_only_chosen_original_without_writing_tune(tmp_path):
  from opendbc.car.structs import car
  from openpilot.cereal import log
  from openpilot.starpilot.flm.offroad_store import KEY
  from openpilot.starpilot.galaxy.flm_training_results import FlmTrainingResults
  from openpilot.starpilot.schema_cache import put_cache

  maker = recordings.TestPartialDriveReview()
  root = tmp_path / 'logs'
  route_id, other, _ = maker.segment(root, 18, 0)
  _, chosen, _ = maker.segment(root, 18, 1)
  other.write_bytes(b'unreadable neighbor')
  params, worker = recordings.TestRouteFaultIsolation().setup_worker(str(tmp_path), route_id)
  cp = car.CarParams.new_message(carFingerprint='HYUNDAI_SONATA_HYBRID', brand='hyundai', steerControlType='torque')
  cp.lateralTuning.init('torque')
  events = []
  for row in log.Event.read_multiple_bytes(zstd.ZstdDecompressor().decompress(chosen.read_bytes())):
    event = row.as_builder()
    if event.which() == 'carParams':
      event.carParams = cp
    events.append(event.to_bytes())
  chosen.write_bytes(zstd.ZstdCompressor().compress(b''.join(events)))
  params.put('IsOffroad', True, block=True)
  put_cache(params, 'CarParamsPersistent', cp, block=True)
  path = tmp_path / 'review.json'
  before = params.get(KEY), worker.cache.checkpoints(), chosen.read_bytes()
  request({'routeId': route_id, 'segment': 1}, FlmTrainingResults(params=params).preference, lambda: True, path=path)
  run_pending(worker, path=path)
  result = snapshot(path)
  assert result['state'] == 'complete', result
  assert result['segment'] == 1 and result['findings'] == []
  assert (params.get(KEY), worker.cache.checkpoints(), chosen.read_bytes()) == before
