import gzip
import math
import sqlite3
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from openpilot.cereal import log, messaging
from openpilot.common.params import Params, UnknownKeyName
from openpilot.selfdrive.navigation.renderer import MapRenderer
from openpilot.selfdrive.navigation.route import METERS_PER_DEGREE, RouteTracker
from openpilot.selfdrive.navigation.tests.test_navigation import road_tile
from openpilot.starpilot.navigation import nav_head_channel as channel
from openpilot.starpilot.navigation.navhead_model import NavHead
from openpilot.starpilot.navigation.nav_maps import SQLiteArchive
from openpilot.starpilot.navigation.navheadd import Predictor, model_inputs, overloaded

NOW = 10_000_000_000
CENTER = np.array([180 / 32768, -180 / 32768])


@pytest.fixture
def archive(tmp_path):
  path = tmp_path / 'tiles.sqlite'
  with closing(sqlite3.connect(path)) as db:
    db.execute('CREATE TABLE t(z,x,y,d)')
    db.execute('INSERT INTO t VALUES(15,16384,16384,?)', (gzip.compress(road_tile()),))
    db.commit()
  with closing(SQLiteArchive(path)) as tiles:
    yield tiles


def test_archive(archive):
  assert archive.min_zoom == archive.max_zoom == 15
  assert archive.get(15, np.int64(16384), np.int64(16384)) == road_tile()
  assert archive.get(15, 16384, 16385) is None
  assert archive.get(14, 16384, 16384) is None
  archive.prefetch([])
  with pytest.raises(sqlite3.OperationalError):
    archive.db.execute('DELETE FROM t')


@pytest.mark.parametrize('turn', [False, True])
def test_route_raster_and_aux(archive, turn):
  route = CENTER + np.array([[0, -80], [0, 60], [80, 60] if turn else [0, 150]]) / METERS_PER_DEGREE
  tracker = RouteTracker(route)
  renderer = MapRenderer(archive)
  gps = CENTER + [3 / METERS_PER_DEGREE, 0]
  raster, aux = model_inputs(renderer, tracker, gps, 350., 10.)
  assert raster.shape == (128, 128) and raster.dtype == np.uint8
  assert aux.dtype == np.float32
  np.testing.assert_allclose(aux, [.5, .3, math.sin(math.radians(10)), math.cos(math.radians(10)), 1], atol=1e-6)
  assert raster[76, 64] == 128
  assert raster[66, 84] == (128 if turn else 0)
  assert raster[46, 64] == (255 if turn else 128)
  image, valid = renderer.render(*CENTER, 0., route)
  assert valid
  np.testing.assert_array_equal(raster, np.floor(image.reshape(128, 2, 128, 2).mean((1, 3)) + .5))
  _, slow = model_inputs(renderer, tracker, gps, None, 4.)
  np.testing.assert_allclose(slow, [.2, .3, 0, 0, 0], atol=1e-6)


def test_fp16_head(tmp_path):
  shapes = {'h_0': (16384,), 'h_2': (64, 16384), 'm_0': (16, 1, 5, 5), 'm_2': (32, 16, 3, 3),
            'm_4': (64, 32, 3, 3), 'm_6': (64, 64, 3, 3), 'm_9': (256, 4096), 'x_0': (32, 5),
            't_0': (512, 352), 't_3': (256, 512), 'o_path': (60, 256), 'o_dir': (3, 256), 'o_ds': (1, 256)}
  rng = np.random.default_rng(7)
  weights = {}
  for name, shape in shapes.items():
    weights[name + '_weight'] = rng.normal(0, .01, shape).astype(np.float16)
    weights[name + '_bias'] = rng.normal(0, .01, shape[0]).astype(np.float16)
  file = tmp_path / 'weights.npz'
  np.savez(file, **weights)
  head = NavHead(file)
  assert all(v.dtype == np.float32 for v in head.w.values())
  path, logits, ds = head(rng.standard_normal(16384, dtype=np.float32), np.zeros((128, 128), np.uint8), np.ones(5, np.float32))
  assert path.shape == (20, 3) and logits.shape == (3,) and isinstance(ds, float)
  assert np.isfinite(path).all() and np.isfinite(logits).all() and math.isfinite(ds)


def test_modeld_features_opt_in_and_best_effort(tmp_path, monkeypatch):
  params = Params(str(tmp_path))
  pub = Mock()
  monkeypatch.setattr(messaging, 'pub_sock', pub)
  assert params.get_default_value('NavHeadDisplay') is False
  assert channel.feature_socket(params) is None
  assert not channel.enabled(NS(get_bool=Mock(side_effect=UnknownKeyName)))
  pub.assert_not_called()
  params.put_bool('NavHeadDisplay', True, block=True)
  sock = channel.feature_socket(params)
  pub.assert_called_once_with('navHeadFeatures')
  meta = NS(frame_id=42, timestamp_eof=123)
  for output in ({}, {'hidden_state': np.zeros((1, 1024))}):
    channel.send_features(sock, output, meta, 10.)
  sock.send.assert_not_called()
  hidden = np.linspace(0, 1, 16384, dtype=np.float16)
  monkeypatch.setattr(channel.time, 'monotonic_ns', lambda: NOW)
  channel.send_features(sock, {'hidden_state': hidden[None]}, meta, 10.)
  packet, = sock.send.call_args.args
  assert channel.FEATURE_HEADER.unpack_from(packet) == (42, 123, NOW, 10.)
  np.testing.assert_array_equal(np.frombuffer(packet, '<f4', offset=channel.FEATURE_HEADER.size), hidden)
  sock.send.side_effect = OSError
  channel.send_features(sock, {'hidden_state': hidden[None]}, meta, 10.)
  pub.side_effect = OSError
  assert channel.feature_socket(params) is None


def test_predictor_gates_and_route_identity(archive, monkeypatch):
  head = Mock(return_value=(np.zeros((20, 3)), np.array([1000., 1000., 999.]), 42.))
  predictor = Predictor(MapRenderer(archive), head)
  packet = channel.FEATURE_HEADER.pack(12, 1, NOW, 11.) + bytes(16384 * 4)
  fix = (NOW, CENTER, 5., 0.)
  monkeypatch.setattr(channel.time, 'monotonic_ns', lambda: NOW)
  assert predictor.predict(packet, fix) is None
  nav = NS(enabled=True, status='guiding', route=[NS(longitude=CENTER[0], latitude=CENTER[1] + dy) for dy in (-.001, .001)])
  predictor.update_route(nav)
  tracker = predictor.tracker
  predictor.update_route(nav)
  assert predictor.tracker is tracker
  assert predictor.predict(packet, (NOW - 1_000_000_001, *fix[1:])) is None
  assert predictor.predict(packet[:-1], fix) is None
  monkeypatch.setattr(channel.time, 'monotonic_ns', lambda: NOW + 300_000_001)
  assert predictor.predict(packet, fix) is None
  clock = iter((NOW, NOW + 300_000_001))
  monkeypatch.setattr(channel.time, 'monotonic_ns', lambda: next(clock))
  assert predictor.predict(packet, fix) is None
  monkeypatch.setattr(channel.time, 'monotonic_ns', lambda: NOW)
  head.assert_not_called()
  frame = predictor.predict(packet, fix)
  assert frame.frame_id == 12 and frame.stamp_ns == NOW and frame.ds == 42.
  np.testing.assert_allclose(frame.probs, np.array([1, 1, math.exp(-1)]) / (2 + math.exp(-1)))
  assert head.call_args.args[2][0] == pytest.approx(11 / 20)
  nav.route[0].longitude += 1
  nav.route[1].longitude += 1
  predictor.update_route(nav)
  assert predictor.tracker is not tracker
  assert predictor.predict(packet, fix) is None
  nav.route = []
  predictor.update_route(nav)
  assert predictor.tracker is None
  head.assert_called_once()


def test_snapshot_freshness(tmp_path, monkeypatch):
  file = tmp_path / 'snapshot'
  frame = channel.Frame(12, NOW, np.ones((20, 3)), np.array([.25, .5, .25]), 52.)
  monkeypatch.setattr(channel.time, 'monotonic_ns', lambda: NOW)
  assert channel.latest(file) is None
  channel.publish(frame._replace(stamp_ns=NOW - 500_000_000), file)
  read = channel.latest(file)
  assert read.frame_id == 12 and read.ds == 52.
  np.testing.assert_array_equal(read.path, frame.path)
  np.testing.assert_array_equal(read.probs, frame.probs)
  for bad in (frame._replace(stamp_ns=NOW - 500_000_001), frame._replace(stamp_ns=NOW + 1),
              frame._replace(valid=False), frame._replace(ds=np.nan)):
    channel.publish(bad, file)
    assert channel.latest(file) is None
  file.write_bytes(b'short')
  assert channel.latest(file) is None


def test_frame_log_records_every_prediction(tmp_path, monkeypatch):
  folder = tmp_path / 'log'
  folder.mkdir()
  for i in range(3):
    (folder / f'navhead-old-{i}.bin').write_bytes(b'')
  monkeypatch.setattr(channel.FrameLog, 'KEEP', 2)
  log = channel.FrameLog(folder)
  frames = [channel.Frame(i, NOW + i, np.full((20, 3), i, float), np.array([.25, .5, .25]), 40. + i) for i in range(5)]
  for frame in frames:
    log.write(frame)
  assert len(list(folder.glob('navhead-*.bin'))) == 2
  read = channel.read_log(log.path)
  assert [f.frame_id for f in read] == list(range(5))
  np.testing.assert_array_equal(read[3].path, frames[3].path)
  assert read[4].ds == 44.
  monkeypatch.setattr(channel.FrameLog, 'MAX_BYTES', 6 * channel.SNAPSHOT_SIZE)
  log.write(frames[0])
  log.write(frames[0])
  assert len(channel.read_log(log.path)) == 6
  log.path = tmp_path / 'missing' / 'x.bin'
  log.size = 0
  log.write(frames[0])


def test_load_guard():
  device = log.DeviceState.new_message(cpuUsagePercent=[30, 40, 50])
  model = log.DrivingModelData.new_message()
  assert not overloaded(device, model)
  model.frameDropPerc = 2.
  assert overloaded(device, model)
  model.frameDropPerc = 0.
  device.thermalStatus = 'overheated'
  assert overloaded(device, model)


def test_parked_corolla_setting_and_process(tmp_path):
  from opendbc.car.toyota.interface import CarInterface
  from opendbc.car.toyota.values import CAR
  from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
  from openpilot.starpilot.ui.feature_settings_state import row_change
  from openpilot.system.manager.process_config import managed_processes

  params = Params(str(tmp_path))
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  cp.openpilotLongitudinalControl = True
  owner = FeatureSettingsOwner(params, lambda group: True, vehicle_fingerprint=lambda: cp.carFingerprint, vehicle_params=lambda: cp)
  def row(parked):
    state = owner.snapshot('vehicle', parked=parked, system_long=True, lateral_context=True, metric=True)
    return next((r for r in state.rows if r.key == 'NavHeadDisplay'), None)

  run = managed_processes['navheadd'].should_run
  assert not run(True, params, cp)
  assert not row(False).available
  request = row_change(row(True))
  assert request.value == 'On' and not owner.apply(request)
  assert owner.apply(replace(request, confirmation=True))
  assert not run(True, params, cp)
  params.put_bool('ChestnutActive', True, block=True)
  assert run(True, params, cp) and not run(False, params, cp)
  request = replace(row_change(row(True)), confirmation=True)
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2)
  assert row(True) is None and not owner.apply(request) and not run(True, params, cp)
