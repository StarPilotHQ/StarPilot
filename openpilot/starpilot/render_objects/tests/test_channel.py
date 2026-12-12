from openpilot.starpilot.render_objects import channel


def test_round_trip_and_staleness(tmp_path):
  path = str(tmp_path / 'objects.json')
  now = [10_000_000_000]
  reader = channel.Reader(path, clock=lambda: now[0])
  assert reader.latest() is None
  channel.publish([channel.Seen(0, 0.81234, 12.345, -1.5)], stamp_ns=now[0], frame_id=7, path=path, age_s=0.32)
  frame = reader.latest()
  assert frame.frame_id == 7 and not frame.shed
  assert frame.age_s == 0.32
  assert frame.objects == (channel.Seen(0, 0.812, 12.35, -1.5),)
  now[0] += channel.MAX_AGE_NS + 1
  assert reader.latest() is None, 'a detector that stopped writing shows nothing'


def test_shed_frames_and_bad_files(tmp_path):
  path = tmp_path / 'objects.json'
  reader = channel.Reader(str(path), clock=lambda: 5)
  channel.publish([], stamp_ns=5, frame_id=-1, shed=True, path=str(path))
  assert reader.latest().shed
  for raw in (b'not json', b'{"v":2}', b'{"v":1,"t":5,"f":1,"shed":false,"o":[[99,0.5,1,2],["x",1,1,1]]}', b'[]'):
    path.write_bytes(raw)
    frame = reader.latest()
    assert frame is None or frame.objects == ()
  path.write_bytes(b'x' * (channel.MAX_BYTES + 10))
  assert reader.latest() is None
  channel.clear(str(path))
  assert not path.exists()
  channel.clear(str(path))


def test_the_default_path_is_in_ram_and_per_prefix(monkeypatch):
  monkeypatch.delenv('STARPILOT_RENDER_OBJECTS_PATH', raising=False)
  monkeypatch.setenv('OPENPILOT_PREFIX', 'abc')
  assert channel.default_path().endswith('starpilot_render_objectsabc.json')
  monkeypatch.setenv('STARPILOT_RENDER_OBJECTS_PATH', '/x/y.json')
  assert channel.default_path() == '/x/y.json'


def test_only_a_live_view_requests_work(tmp_path, monkeypatch):
  import os
  path = str(tmp_path / 'objects.json')
  monkeypatch.setenv("STARPILOT_RENDER_OBJECTS_PATH", path)
  assert not channel.view_demand()()
  reader = channel.Reader()
  assert reader.latest() is None
  assert channel.view_demand()()
  os.utime(path + ".view", (1, 1))
  assert not channel.view_demand()()
  assert reader.latest() is None
  assert not channel.view_demand()()  # no filesystem write for every frame
  assert not os.path.exists(path)


def test_side_hint_roundtrip(tmp_path):
  path = str(tmp_path / 'side.json')
  cars = [channel.Seen(0, 0.8, 30., 12., True), channel.Seen(0, 0.7, 20., 2.)]
  channel.publish(cars, stamp_ns=channel.time.monotonic_ns(), frame_id=1, path=path)
  assert channel.Reader(path).latest().objects == tuple(cars)


def test_turn_hint_kept_separate_from_new_objects(tmp_path):
  path = str(tmp_path / 'objects.json')
  hint = channel.Seen(0, 0.8, 39., 8., hint=True)
  car = channel.Seen(0, 0.9, 20., -8., side=True)
  channel.publish([hint, car], stamp_ns=5, frame_id=7, path=path)
  assert channel.Reader(path, clock=lambda: 5).latest().objects == (car, hint)
