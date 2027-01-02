import hashlib
import json
import math
from pathlib import Path
import socket
from types import SimpleNamespace as Obj
from unittest.mock import Mock
import zipfile

import pytest

from openpilot.starpilot.galaxy import zerog as zg, zerog_history as history, zerog_panels as panels
from openpilot.starpilot.galaxy.zerog_development import Upload
from openpilot.starpilot.software import zerog_extensions as ext, zerog_hooks, zerog_services as services
from openpilot.starpilot.software.zerog_views import Renderer, layout
from openpilot.starpilot.zerog import request_safe_mode

SOURCE = {"host": "github", "project": "local", "commit": "0" * 40, "branch": "main"}
SLOT = "a" * 64


def module(access=None, **spec):
  return {"id": "test", "name": "Test", "description": "Test", "version": "1.0.0", "experimental": True, "author": "Test",
          "port": {"extension": {"version": 1, "access": access or [], **spec}, "platforms": [], "dashcam": False, "firmware": {}}}


def package(item, files):
  item["files"] = [{"path": key, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)} for key, data in files.items()]
  return dict(zg.package(SOURCE, item), source="test", enabled=True, assets={}, slot=SLOT)


@pytest.mark.parametrize("flag", [True, False])
def test_extension_label_is_independent_of_approval(flag):
  item = module(["python"], service={"events": ["tick"]})
  item["experimental"] = flag
  pkg = package(item, {"extension/service.py": b"def handle(event, data, ctx): pass"})
  assert pkg["experimental"] is flag
  approval = {"port": pkg["manifest"], "extension": pkg["manifest"]}
  with pytest.raises(zg.Invalid, match="experimental|startup risk"):
    zg.confirm_release(approval, pkg, True)
  approval["experimental" if flag else "risk"] = True
  zg.confirm_release(approval, pkg, True)
  with pytest.raises(zg.Invalid, match="direct local"):
    zg.confirm_release(approval, pkg, False)
  with pytest.raises(zg.Invalid, match="authorize this extension"):
    zg.confirm_release(dict(approval, extension="0" * 64), pkg, True)


def service():
  item = module(["display", "python", "actions"], service={"events": ["tick", "action"], "period": 5, "mode": "parked"},
                views=[{"id": "view", "title": "View", "surface": "galaxy", "key": "count", "action": "reset"}])
  return package(item, {"extension/service.py": b"def handle(event, data, ctx): return None"})


@pytest.mark.parametrize("spec", [
  {"service": {"events": ["vehicle"]}}, {"service": {"events": ["location"]}}, {"service": {"events": ["tick"], "period": 0}},
  {"service": {"events": ["action"], "mode": "driving"}, "views": [{"surface": "galaxy", "title": "Test", "id": "x", "action": "test"}]},
  {"views": [{"surface": "road", "animation": "pulse", "title": "Test", "id": "x"}]},
  {"views": [{"surface": "home", "open": "missing", "title": "Test", "id": "x"}]},
  {"views": [{"surface": "galaxy", "html": "<script>", "title": "Test", "id": "x"}]},
  {"bindings": {"navigation.approach": "wrap"}}, {"exports": ["missing"]},
])
def test_reject_unsafe_or_incomplete_contract(spec):
  with pytest.raises(zg.Invalid):
    package(module(["python", "display", "actions"], **spec), {"extension/service.py": b"pass", "extension/hooks.py": b"pass"})


def test_no_native_bypass():
  item = module(["display"], views=[{"surface": "home", "title": "Test", "id": "x"}])
  item["port"].update(system=True)
  with pytest.raises(zg.Invalid, match="Pin native"):
    package(item, {"openpilot/starpilot/ui/brand.py": b"pass"})


@pytest.mark.parametrize("key", ext.BINDINGS)
def test_public_targets_exist(key):
  name = ext.BINDINGS[key]
  path = Path(__file__).resolve().parents[4] / zerog_hooks.source_path(name)
  zerog_hooks.definition(path.read_bytes(), name.split(":")[1], name)


def test_target_aliases():
  original = "openpilot.starpilot.ui.brand:previous"
  current = "openpilot.starpilot.ui.brand:home_description"
  item = module(["python"], bindings={original: "wrap"}, aliases={original: [current]})
  assert ext.resolve(item, lambda _: b"def home_description(): pass") == ({current: "wrap"}, [])
  with pytest.raises(ValueError, match="Missing required"):
    ext.resolve(item, lambda _: b"")


def test_dependency_identity_and_version(tmp_path):
  ref = "github.com/owner/repository@main#library"
  exported = b"def value(): return 42"
  dep = package(dict(module(["python"], exports=["value"]), id="library"), {"extension/library.py": exported})
  dep["source"] = zg.trust.key("github", "owner/repository", "main")
  item = service()
  ext.spec(item)["imports"] = {"utils": {"version": "1.0.0", "source": ref, "names": ["value"]}}
  zg.check_packages([item, dep])
  directory = tmp_path / ext.location(dep["manifest"])
  directory.mkdir(parents=True)
  file = directory / "library.py"
  file.write_bytes(b"raise RuntimeError()")
  with pytest.raises(ValueError, match="changed"):
    ext.libraries(tmp_path, item, [item, dep])
  file.write_bytes(exported)
  assert ext.libraries(tmp_path, item, [item, dep]).utils.value() == 42
  dep["version"] = "1.1.0"
  with pytest.raises(zg.Invalid, match="Requires"):
    zg.check_packages([item, dep])
  dep["version"] = "1.0.0"
  dep["source"] = "other"
  with pytest.raises(zg.Invalid, match="Requires"):
    zg.check_packages([item, dep])


def test_input_filters_and_transitions():
  events = services.Events({"engage", "disengage", "offroad"})
  assert events.topics == ["deviceState", "selfdriveState"]
  class Messages(dict):
    updated = valid = alive = dict.fromkeys(events.topics, True)
    logMonoTime = {"deviceState": 1_000_000_000}
  sm = Messages(deviceState=Obj(started=False, freeSpacePercent=80, memoryUsagePercent=20), selfdriveState=Obj(enabled=False, active=False))
  assert events.sample(sm, 1) == {"offroad": {}}
  sm["selfdriveState"].enabled = True
  assert events.sample(sm, 2) == {"engage": {}}
  assert events.sample(sm, 3) == {}
  sm.alive["deviceState"] = False
  sm["selfdriveState"].enabled = False
  assert events.sample(sm, 7) == {"disengage": {}}
  assert events.driving is None


@pytest.mark.parametrize("value", [{"x": math.nan}, {"x": [0] * 65}, {"x": [math.inf]}, {"x": {}}, {"x": "\x00"}, {"x": "x" * 129}])
def test_bounded_outputs(value):
  with pytest.raises(ValueError):
    services.output(value)


def test_storage_requires_declaration(tmp_path):
  item = service()
  context = services.Context(tmp_path, tmp_path, item, [item])
  with pytest.raises(PermissionError):
    context.save()
  ext.spec(item)["access"].append("storage")
  context = services.Context(tmp_path, tmp_path, item, [item])
  context.state["x"] = 4
  context.save()
  assert services.Context(tmp_path, tmp_path, item, [item]).state == {"x": 4}
  context.state["x"] = "x" * 8200
  with pytest.raises(ValueError):
    context.save()
  assert services.read(context.storage)["x"] == 4


@pytest.mark.parametrize("reason", ["Timed out", "Memory limit", "CPU limit"])
def test_worker_isolation(tmp_path, monkeypatch, reason):
  worker = services.Service(service(), tmp_path, tmp_path)
  worker.child = Mock(pid=123)
  worker.child.poll.return_value = None
  kill = Mock()
  monkeypatch.setattr(services.os, "killpg", kill)
  worker.link, peer = socket.socketpair()
  worker.link.setblocking(False)
  worker.deadline = 20.
  worker.cpu_start = 0.
  worker.path.write_bytes(b"{}")
  with peer:
    if reason != "Timed out":
      peer.sendall(services.encode({"cpu": 8 if reason == "CPU limit" else 0, "rss": services.RSS_KB + int(reason == "Memory limit")}))
    worker.collect(21. if reason == "Timed out" else 19.)

  kill.assert_called_once()
  assert worker.failed and worker.metrics["status"] == reason and not worker.path.exists()
  worker.send({}, False, 100)
  assert worker.child is None


def test_parked_panel_and_safe_mode(tmp_path, monkeypatch):
  item = service()
  manifest = item["consent"] = item["manifest"]
  monkeypatch.setenv("STARPILOT_ZEROG_SLOT", SLOT)
  monkeypatch.setattr(services, "current", lambda: tmp_path)
  index = ext.folder(tmp_path, item).parent / "index.json"
  index.parent.mkdir(parents=True)
  index.write_text(json.dumps({manifest: {"bindings": {}, "skipped": []}}))
  state = {"installed": [item], "sources": [], "active": {}, "native": {"good": {"slot": SLOT}, "trial": SLOT}}
  (tmp_path / "state.json").write_text(json.dumps(state))
  assert not panels.panels(tmp_path)
  del state["native"]["trial"]
  (tmp_path / "state.json").write_text(json.dumps(state))
  (tmp_path / manifest).write_text('{"count":3,"private":2}')
  (tmp_path / (manifest + ".status")).write_text(json.dumps({"status": "Running", "updated": services.time.monotonic()}))
  assert panels.surfaces(tmp_path) == ["galaxy"]
  assert panels.panels(tmp_path)[0]["data"] == {"count": 3}
  payload = {"manifest": manifest, "command": "reset"}
  for bad in (None, "unknown"):
    with pytest.raises(zg.Invalid):
      panels.action(dict(payload, command=bad), lambda: True, tmp_path)
  with pytest.raises(zg.Invalid):
    panels.action(payload, lambda: False, tmp_path)
  status = tmp_path / (manifest + ".status")
  for stamp in (services.time.monotonic() - 15, None):
    if stamp is None:
      status.unlink()
    else:
      status.write_text(json.dumps({"status": "Running", "ready": True, "updated": stamp}))
    with pytest.raises(zg.Invalid, match="ready"):
      panels.action(payload, lambda: True, tmp_path)
  status.write_text(json.dumps({"status": "Waiting", "ready": True, "updated": services.time.monotonic()}))
  panels.action(payload, lambda: True, tmp_path)
  with pytest.raises(zg.Invalid):
    panels.action(payload, lambda: True, tmp_path)
  request_safe_mode(tmp_path)
  assert not panels.panels(tmp_path)


def test_history_bound_and_integrity(tmp_path):
  for _ in range(7):
    history.remember(tmp_path, b"[]", lambda: True)
  entries = list(history.entries(tmp_path))
  assert len(entries) == len(list((tmp_path / "history").iterdir())) == 5
  path, _ = entries[0]
  assert history.restore(tmp_path, path.stem, set(), lambda: None) == []
  path.write_bytes(b"[{}]")
  with pytest.raises(zg.Invalid):
    history.restore(tmp_path, path.stem, set(), lambda: None)


def test_upload_never_follows_changed_digest_or_extracts(tmp_path):
  file = tmp_path / "inbox.zip"
  with zipfile.ZipFile(file, "w") as archive:
    archive.writestr("zerog.json", b"{}")
  upload = Upload(tmp_path)
  assert upload.get("local://" + upload.digest + "/zerog.json", 2) == b"{}"
  with pytest.raises(zg.Invalid):
    upload.get("local://" + "b" * 64 + "/zerog.json", 2)
  with zipfile.ZipFile(file, "a") as archive:
    archive.writestr("../file", b"!")
  with pytest.raises(zg.Invalid):
    Upload(tmp_path)
  assert not (tmp_path / "file").exists()


@pytest.mark.parametrize(("width", "height"), [(2160, 1080), (536, 240)])
def test_widget_tap_and_bounds(width, height):
  renderer = Renderer([("a", {"id": "small", "surface": "home", "open": "large"}), ("a", {"id": "large", "surface": "galaxy"})])
  renderer.card = Mock()
  owner = Obj(fonts=Obj(profile=Obj(size=(width, height))), cancel=Mock())
  state = Obj(journal_open=False)
  renderer.home(Mock(), {}, owner, state)
  original = Mock()
  for side in ("left", "right"):
    for i in range(3):
      x, y, w, h = layout(width, height, side, i)
      assert 0 <= x < x + w <= width and 0 <= y < y + h <= height - (48 if height == 240 else 0)
  x, y, _, _ = layout(width, height, "left", 0)
  renderer.press(original, {}, owner, x+1, y+1, 0, state)
  renderer.release(original, {}, owner, x+1, y+1, .1, state)
  assert renderer.expanded == ("a", "large")
  renderer.home(Mock(), {}, owner, state)
  renderer.press(original, {}, owner, x+1, y+1, 0, state)
  renderer.release(original, {}, owner, x+1, y+1, .1, state)
  assert renderer.expanded is None
  original.assert_not_called()
  renderer.release(original, {}, owner, 0, 0, .2, state)
  original.assert_called_once()


def test_future_module_points_to_update():
  item = module(["python"], bindings={"future.hook": "apply"})
  with pytest.raises(zg.Invalid, match="StarPilot update"):
    package(item, {"extension/hooks.py": b"pass"})
  item["port"]["extension"]["version"] = ext.API + 1
  with pytest.raises(zg.Invalid, match="Update StarPilot"):
    package(item, {"extension/hooks.py": b"pass"})


def test_road_card_geometry():
  view = {"surface": "road", "id": "status", "title": "Status"}
  for fields in ({"shape": "round", "size": 54}, {"width": 240, "height": 66}):
    item = module(["display"], views=[dict(view, **fields)])
    package(item, {"extension/content.json": b"{}"})
    assert zg.plan.card_geometry(item)
    assert zg.parse_group(SOURCE, {"format": 18, "modules": [item]})
    with pytest.raises(zg.Invalid, match="format 18"):
      zg.parse_group(SOURCE, {"format": 17, "modules": [item]})
  for fields in ({"shape": "round", "width": 54}, {"size": 44}, {"shape": "round", "size": True},
                 {"width": 477}, {"height": 23}, {"surface": "home", "shape": "round"}):
    with pytest.raises(zg.Invalid):
      package(module(["display"], views=[dict(view, **fields)]), {"extension/content.json": b"{}"})


def test_projected_cards_respect_visibility_and_controls():
  from openpilot.starpilot.ui.onroad_state import OnroadState, SpeedLimitObservation
  from openpilot.starpilot.ui.presentation import Profile
  state = OnroadState(True, True, 12., 60., SpeedLimitObservation())
  owner = Obj(fonts=Obj(profile=Profile.LARGE), projection_viewport=(1920, 1080), alert=Obj(fading=False))
  view = {"surface": "road", "id": "x", "layoutId": "zerog_x", "shape": "round", "size": 54}
  renderer = Renderer([("a", view)])
  renderer.card = Mock()
  placed = {"x": 500, "y": 340, "size": 78, "enabled": False}
  state.customization["layouts"]["large"]["zerog_x"] = placed
  state.customization["projectionObstacles"] = [(560, 340, 50, 50)]
  renderer.road(Mock(), {}, owner, state)
  placed["enabled"] = True
  renderer.road(Mock(), {}, owner, state)
  renderer.card.assert_not_called()
  placed["x"] = 400
  renderer.road(Mock(), {}, owner, state)
  assert renderer.card.call_args.args[3] == (400, 340, 78, 78)


def test_registered_road_cards_follow_saved_positions_and_layers(tmp_path):
  from dataclasses import replace
  from openpilot.starpilot.ui.onroad_state import OnroadState, SpeedLimitObservation
  from openpilot.starpilot.ui.presentation import Profile

  views = [{"id": side, "surface": "road", "position": side, "title": side} for side in ("left", "right")]
  item = dict(module(views=views), enabled=True, slot=SLOT, consent="v1", manifest="v1", source="repo")
  base = tmp_path / SLOT
  (base / ext.DIRECTORY).mkdir(parents=True)
  (base / ext.DIRECTORY / "index.json").write_text(json.dumps({"v1": {"bindings": {}}}))
  hooks = {}
  ext.register(base, {"installed": [item]}, hooks)
  render = next(iter(hooks.values()))[0][3]["callback"]
  paint = render.__self__.paint = Mock()
  left, right = (ext.road_card_id(item, view) for view in views)
  assert "layoutId" not in views[0]
  state = OnroadState(True, True, 12., 60., SpeedLimitObservation())
  owner = Obj(fonts=Obj(profile=Profile.COMPACT), projection_viewport=None, alert=Obj(fading=False))
  positions = state.customization["layouts"]
  positions["compact"][left] = {"x": 164, "y": 93, "enabled": True}
  positions["compact"][right] = {"x": 167, "y": 96, "enabled": False}
  render(Mock(), {}, owner, state)
  assert paint.call_args.args[2] == (164, 93, 142, 42)
  positions["compact"][right]["enabled"] = True
  for order in ([left, right], [right, left], ["backdrop"]):
    paint.reset_mock()
    state.customization["widgetOrder"] = {"compact": order}
    render(Mock(), {}, owner, state)
    if len(order) == 1:
      paint.assert_not_called()
    else:
      paint.assert_called_once()
      assert paint.call_args.args[1][1] == ("left" if order[-1] == left else "right")
  owner.fonts.profile = Profile.LARGE
  positions["large"][left] = {"x": -120, "y": 600, "enabled": True}
  positions["large"][right] = {"x": 500, "y": 500, "enabled": False}
  # The side camera takes priority until disabled.
  render(Mock(), {}, owner, replace(state, viewport_width=1860))
  paint.assert_not_called()
  positions["large"]["pip_left"]["enabled"] = False
  positions["large"][left]["y"] = 370
  for width in (1860, 2160):
    paint.reset_mock()
    render(Mock(), {}, owner, replace(state, viewport_width=width))
    paint.assert_called_once()
    assert paint.call_args.args[2] == (30, 370, 254, 72)


@pytest.mark.parametrize("profile", ["compact", "large"])
def test_road_cards_yield_to_native_controls_and_prompts(profile):
  from dataclasses import replace
  from openpilot.starpilot.ui.onroad_customization import widget_size
  from openpilot.starpilot.ui.onroad_state import AlertSize, BorderSignals, OnroadAlert, OnroadState, SpeedLimitObservation
  from openpilot.starpilot.ui.presentation import Profile

  state = OnroadState(True, True, 12., 60., SpeedLimitObservation())
  renderer = Renderer([("a", {"id": side, "surface": "road", "position": side}) for side in ("left", "right")])
  renderer.card = Mock()
  owner = Obj(fonts=Obj(profile=Profile(profile)), projection_viewport=None, alert=Obj(fading=False))
  original = Mock(return_value="frame")
  assert renderer.road(original, {}, owner, state) == "frame"
  original.assert_called_once_with(owner, state)
  assert renderer.card.call_count == 2
  bounds = [call.args[3] for call in renderer.card.call_args_list]
  layouts = state.customization["layouts"][profile]
  if profile == "compact":
    for x, y, w, h in bounds:
      for key in ("max_speed", "speed_limit", "steering_wheel", "driver_monitor", "torque_bar", "rear_fog"):
        item = layouts[key]
        width, height = widget_size(state.customization, profile, key)
        assert x + w <= item["x"] or y + h <= item["y"] or x >= item["x"] + width or y >= item["y"] + height, key

  pending = SpeedLimitObservation(pending_speed_limit_mps=10., action_enabled=True, session_id="test", decision_id=1, presentation_id=1)
  renderer.card.reset_mock()
  for change in ({"alert": OnroadAlert(size=AlertSize.SMALL)}, {"alert": OnroadAlert(critical=True)}, {"alert": OnroadAlert(user_prompt=True)},
                 {"alert": OnroadAlert(visual_alert=1)}, {"speed_limit": pending, "longitudinal_active": True}, {"quick_select_open": True},
                 {"border_signals": BorderSignals(True, False, False, False)},
                 {"reverse_driver_camera": True}, {"reversing": True}, {"slc_prompt_open": True}, {"customization": {"zeroGSticker": "image"}}):
    renderer.road(original, {}, owner, replace(state, **change))
    renderer.card.assert_not_called()
  owner.projection_viewport = (832, 400)
  renderer.road(original, {}, owner, state)
  renderer.card.assert_not_called()
  owner.projection_viewport = None
  # The native renderer can still be drawing an alert after its input clears.
  owner.alert.fading = True
  renderer.road(original, {}, owner, state)
  renderer.card.assert_not_called()
  owner.alert.fading = False
  renderer.road(original, {}, owner, state)
  assert renderer.card.call_count == 2
  renderer.card.reset_mock()
  # A device owner can move a native widget into either card's space.
  layouts["driver_monitor"].update(x=bounds[0][0], y=bounds[0][1])
  renderer.road(original, {}, owner, state)
  assert bounds[0] not in [call.args[3] for call in renderer.card.call_args_list]


def test_home_detail_stays_in_place_and_does_not_hide_neighbors():
  left = {"id": "first", "surface": "home", "open": "detail"}
  right = {"id": "second", "surface": "home", "position": "right", "open": "detail"}
  renderer = Renderer([("a", left), ("a", right), ("a", {"id": "detail", "surface": "galaxy"})])
  renderer.card = Mock()
  owner = Obj(fonts=Obj(profile=Obj(size=(2160, 1080))), cancel=Mock())
  state = Obj(journal_open=False)
  renderer.home(Mock(), {}, owner, state)
  x, y, w, h = layout(2160, 1080, "right", 0)
  renderer.press(Mock(), {}, owner, x+5, y+5, 0, state)
  renderer.release(Mock(), {}, owner, x+5, y+5, .1, state)
  renderer.card.reset_mock()
  renderer.home(Mock(), {}, owner, state)
  drawn = {call.args[2]["id"]: call.args[3] for call in renderer.card.call_args_list}
  assert drawn == {"first": layout(2160, 1080, "left", 0), "detail": (x, y, w, h)}
  renderer.home(Mock(), {}, owner, Obj(journal_open=True))
  assert renderer.target(x+5, y+5) is None


@pytest.mark.parametrize(("width", "height"), [(536, 240), (2160, 1080)])
def test_visible_cards_only_read_their_own_data(tmp_path, monkeypatch, width, height):
  renderer = Renderer([("other", {"id": "unused", "surface": "galaxy", "key": "value"}),
                       ("road", {"id": "parked", "surface": "road", "key": "value"})] +
                      [(str(i), {"id": "card", "surface": "home", "key": "value"}) for i in range(3)])
  renderer.card = Mock()
  owner = Obj(fonts=Obj(profile=Obj(size=(width, height))), cancel=Mock())
  state = Obj(journal_open=False)
  monkeypatch.setattr(services, "current", lambda: tmp_path)
  read = Mock(return_value={})
  monkeypatch.setattr(services, "read", read)
  renderer.home(Mock(), {}, owner, state)
  renderer.home(Mock(), {}, owner, state)
  visible = 1 if height == 240 else 3
  assert [call.args[0] for call in read.call_args_list] == [tmp_path / f"{i}.status" for i in range(visible)]
  if height > 300:
    return
  x, y, _, _ = layout(width, height, "left", 0)
  original = Mock()
  seen = set()
  for i in range(4):
    renderer.card.reset_mock()
    renderer.home(Mock(), {}, owner, state)
    seen.update(call.args[1] for call in renderer.card.call_args_list)
    renderer.press(original, {}, owner, x+5, y+5, i, state)
    renderer.release(original, {}, owner, x+5, y+5, i+.1, state)
  assert seen == {"0", "1", "2"}
  original.assert_not_called()


def test_home_owns_images_and_drops_stale_values(monkeypatch, tmp_path):
  from openpilot.starpilot.ui.home import HomeView
  from openpilot.starpilot.ui.raylib import rl

  monkeypatch.setenv("STARPILOT_ZEROG_SLOT", SLOT)
  texture = Obj(id=5, width=64, height=64)
  load, unload = Mock(return_value=texture), Mock()
  monkeypatch.setattr(rl, "load_texture", load)
  monkeypatch.setattr(rl, "unload_texture", unload)
  monkeypatch.setattr(rl, "is_window_ready", lambda: True)
  monkeypatch.setattr(rl, "draw_texture_pro", Mock())
  monkeypatch.setattr(rl, "draw_rectangle_rounded", Mock())
  monkeypatch.setattr(services, "current", lambda: tmp_path)
  read = Mock(side_effect=[{"status": "Running", "updated": 50}, {"count": 3}, {"status": "Running", "updated": 50}])
  monkeypatch.setattr(services, "read", read)
  fonts = Obj(measure=Mock(return_value=Obj(width=10)), draw=Mock())
  owner = Obj(fonts=fonts, _textures={}, _mode_textures={})
  renderer = Renderer([(SLOT, {"id": "counter", "surface": "home", "image": "extension/icon.png",
                               "title": "Count", "key": "count", "unit": " km"})])
  for now in (50, 50.1, 61):
    renderer.paint(owner, (SLOT, "counter"), (0, 0, 160, 46), now)
  assert [call.args[0] for call in fonts.draw.call_args_list] == ["Count", "3 km", "Count", "3 km", "Count"]
  load.assert_called_once()
  HomeView.close(owner)
  unload.assert_called_once_with(texture)
  assert owner._textures == {}


def test_release_policy_applies_to_aliases_and_code():
  from openpilot.starpilot.software import zerog_policy as policy
  name = "openpilot.starpilot.ui.brand:home_description"
  item = module(["python", "driving"], bindings={name: "apply"},
                aliases={name: ["openpilot.system.manager.process_config:always_run"]})
  with pytest.raises(zg.Invalid, match="Protected"):
    package(item, {"extension/hooks.py": b"pass"})
  for prefix in policy.PROTECTED:
    assert policy.protected(prefix + "file.py")
    with pytest.raises(ValueError, match="protected"):
      policy.review(prefix + "file.py", b"", b"pass")
  ref = b"from device import ConnectProvider"
  policy.review("module.py", ref, ref + b"\npass")
  for before, after in [(b"", ref), (ref, b""), (ref, ref + b" as state")]:
    with pytest.raises(ValueError, match="protected"):
      policy.review("module.py", before, after)


def test_provider_is_derived_and_only_applied_after_restart(tmp_path, monkeypatch):
  from openpilot.starpilot.connect import provider
  from openpilot.starpilot.software import zerog_policy as policy
  from functools import partial
  monkeypatch.setattr(provider, "root_path", lambda: tmp_path)
  monkeypatch.setattr(provider, "select_provider", partial(provider.select_provider, boot=lambda: "current"))
  item = service()
  assert not policy.required(item)
  target = "opendbc.car.lateral:apply_driver_steer_torque_limits"
  item["port"]["targets"] = {target: "apply"}
  assert policy.isolated(item) and not zg.native.provider_ready(item)
  rev = provider.status()["revision"]
  for revision, allowed in [(rev, False), ("outdated", True)]:
    with pytest.raises(ValueError):
      zg.native.request_provider(item, revision, lambda ok=allowed: ok)
  assert not provider.status()["restartRequired"]
  zg.native.request_provider(item, rev, lambda: True)
  assert provider.status()["restartRequired"] and not zg.native.provider_ready(item)
  cfg = dict(provider.configuration(), active="konik")
  provider._write(tmp_path / "provider.json", cfg)
  assert zg.native.provider_ready(item)
  provider._write(tmp_path / "switch.json", {"target": "comma"})
  assert not zg.native.provider_ready(item)
  (tmp_path / "switch.json").unlink()
  provider._write(tmp_path / "provider.json", dict(cfg, selected="comma"))
  assert not zg.native.provider_ready(item)
  item["port"].pop("targets")
  item["port"]["firmware"] = {"panda": "b" * 64}
  assert not policy.isolated(item) and zg.native.provider_ready(item)
  item["port"]["firmware"] = {}
  item["files"][0]["path"] = "openpilot/selfdrive/controls/lib/longcontrol.py"
  assert not policy.isolated(item)
  item["outputLimits"] = True
  assert policy.isolated(item)
  (tmp_path / "provider.json").write_text("invalid")
  assert not zg.native.provider_ready(item)


@pytest.mark.parametrize("target", ["schedule_teardown", "handle_get_stream@async"])
@pytest.mark.parametrize("access", [["python"], ["python", "driving"]])
def test_live_view_binding_does_not_require_konik(target, access):
  files = {"extension/hooks.py": b"def hold(next_call, settings, *args, **kwargs): pass"}
  item = module(access, bindings={"openpilot.system.webrtc.webrtcd:" + target: "hold"})
  pkg = package(item, files)
  assert not zg.policy.required(pkg)
  assert zg.native.provider_ready(pkg)
  assert "requiredProvider" not in zg.listing(dict(SOURCE, id="test", packages=[pkg]), {}, [])["packages"][0]


@pytest.mark.parametrize("target", ["navigation.turn", "model.inference", "planner.longitudinal", "lateral.controller",
                                    "longitudinal.controller", "opendbc.car.body.carcontroller:CarController.update"])
def test_driving_permission_does_not_select_a_provider(target):
  files = {"extension/hooks.py": b"def apply(next_call, settings, *args, **kwargs): pass"}
  with pytest.raises(zg.Invalid, match="Declare access to driving"):
    package(module(["python"], bindings={target: "apply"}), files)
  pkg = package(module(["python", "driving"], bindings={target: "apply"}), files)
  assert not zg.policy.required(pkg)
  assert zg.policy.required(dict(pkg, requiredProvider="konik")) == "konik"


@pytest.mark.parametrize("cached", ["matching", "explicit", "newer", "different-source", "missing"])
def test_old_provider_warning_needs_exact_catalog_evidence(tmp_path, cached):
  files = {"extension/hooks.py": b"def apply(next_call, settings, *args, **kwargs): pass"}
  item = module(["python", "driving"], bindings={"navigation.speed": "apply"})
  if cached == "explicit":
    item["requiredProvider"] = "konik"
  pkg = package(item, files)
  catalog = dict(SOURCE, id="other" if cached == "different-source" else pkg["source"], packages=[pkg])
  if cached == "newer":
    catalog["packages"] = [dict(pkg, manifest="f" * 64)]
  raw = zg.encode(catalog)
  key = zg.digest(raw)
  if cached != "missing":
    (tmp_path / (key + ".json")).write_bytes(raw)
  old = dict(pkg, requiredProvider="konik", changes=[*pkg["changes"], zg.PROVIDER_NOTICE])
  state = {"sources": [key], "installed": [old], "native": {"good": dict(old, changes=old["changes"].copy())}}
  assert zg.refresh_installed_providers(tmp_path, state) == (cached == "matching")
  assert not zg.refresh_installed_providers(tmp_path, state)
  for saved in (old, state["native"]["good"]):
    assert saved["manifest"] == pkg["manifest"]
    assert bool(zg.policy.required(saved)) == (cached != "matching")
    assert (zg.PROVIDER_NOTICE in saved["changes"]) == (cached != "matching")


def test_controller_notice_migration_only_covers_the_original_manifest(tmp_path):
  sid = "a3aaf5f99785dfb218a6"
  manifest = "426323a44b96c6414043304832414c4cb50b70e15653dd6fa986564578b72899"
  item = dict(module(["python", "driving"], bindings={"longitudinal.controller": "apply"}), source=sid,
              manifest=manifest, requiredProvider="konik", kind="Port", changes=[zg.PROVIDER_NOTICE])
  for other in (dict(item, source="other"), dict(item, manifest="0" * 64), dict(item, outputLimits=True)):
    assert not zg.clear_legacy_controller_notice(other, other["source"])
    assert zg.policy.required(other) == "konik"
  pkg, = zg.listing(dict(SOURCE, id=sid, packages=[item]), {}, [])["packages"]
  assert not zg.policy.required(pkg) and not pkg["changes"]
  assert item["requiredProvider"] == "konik"
  state = {"installed": [item], "native": {"good": dict(item)}}
  assert zg.refresh_installed_providers(tmp_path, state)
  assert not zg.policy.required(item) and not zg.policy.required(state["native"]["good"])


def test_limit_changes_are_distinct_from_vehicle_metadata():
  path = "opendbc_repo/opendbc/car/body/values.py"
  base = b"class Params:\n  STEER_MAX = 100\n  BOSCH_ACCEL_MIN = -2\n  LABEL = 'a'\n"
  assert not zg.policy.changes_limits(path, base, base.replace(b"'a'", b"'b'"))
  assert not zg.policy.changes_limits(path, base, base.replace(b"100", b"100  # comment"))
  assert zg.policy.changes_limits(path, base, base.replace(b"100", b"110"))
  assert not zg.policy.changes_limits(path, base, base.replace(b"100", b"90"))
  assert not zg.policy.changes_limits(path, base, base.replace(b"-2", b"-3"))
  assert zg.policy.changes_limits(path, base, base.replace(b"-2", b"-4.01"))
  assert zg.policy.changes_limits(path, base, b"")
  assert zg.policy.changes_limits(path, None, b"self.STEER_DELTA_UP: int = 2")
  assert not zg.policy.changes_limits(path, None, b"ACCEL_MIN, ACCEL_MAX = -4, 4")
  assert zg.policy.changes_limits(path, None, b"ACCEL_MIN, ACCEL_MAX = -4.01, 4")
  assert not zg.policy.changes_limits(path, None, b"def get_pid_accel_limits(): return (-4, 4)")
  assert zg.policy.changes_limits(path, None, b"def get_pid_accel_limits(): return (-4, 4.01)")
  assert zg.policy.changes_limits(path, None, b"def get_pid_accel_limits(): return custom_limits()")


@pytest.mark.parametrize("path", ["opendbc_repo/opendbc/car/body/carcontroller.py", "openpilot/selfdrive/controls/lib/longcontrol.py",
                                  ".zerog-hooks/test.py", ".zerog-extensions/test/helper.py"])
def test_controller_contents_determine_provider(path):
  changed = zg.policy.changes_limits
  assert not changed(path, None, b"ACCEL_MIN = -3.5\nACCEL_MAX = 2.0\nMAX_LAT_ACCEL = 4.0")
  assert not changed(path, b"MAX_LATERAL_ACCEL = stock", b"MAX_LATERAL_ACCEL = 4.0")
  assert not changed(path, b"ACCEL_MAX = 1.5", b"ACCEL_MAX = 4.0")
  assert not changed(path, b"brake = True", b"brake = False")
  for code in (b"MAX_LAT_ACCEL = 4.01", b"self.MAX_LATERAL_ACCEL = 5", b"LAT_ACCEL_MAX = 5",
               b"ACCEL_MAX = 4.01", b"MIN_ACCEL = -4.01", b"MAX_LONG_ACCEL = 4.01", b"CarControllerParams.STEER_MAX = 999",
               b"setattr(params, 'STEER_MAX', 999)", b"self.STEER_MAX *= 2", b"ACCEL_MAX = user_limit"):
    assert changed(path, None, code)
  assert changed(path, b"a = apply_meas_steer_torque_limits(a, b, c, params)", b"a = requested")
  limiter = b"apply_meas_steer_torque_limits(request, last, measured, params)"
  assert not changed(path, None, limiter)
  assert not changed(path, limiter, limiter.replace(b"request", b"smoothed"))
  assert changed(path, limiter, limiter.replace(b"params", b"new_limits"))
  assert changed(path, b"CP.maxLateralAccel = 3", b"CP.maxLateralAccel = 4.5")
  assert changed(path, b"np.clip(accel, -3.5, 2)", b"np.clip(accel, -8, 2)")
  assert not changed(path, b"np.clip(accel, -3.5, 2)", b"np.clip(accel, -4.0, 4.0)")
  assert not changed(path, None, b"np.clip(v_ego, 0, 20)")


def test_update_from_old_controller_policy_checks_the_verified_slot(tmp_path, monkeypatch):
  target = "opendbc.car.body.carcontroller:CarController.update"
  item = package(module(["python", "driving"], bindings={target: "apply"}), {"extension/hooks.py": b"pass"})
  path = tmp_path / ext.location(item["manifest"]) / "hooks.py"
  path.parent.mkdir(parents=True)
  path.write_bytes(b"ACCEL_MAX = 2.0")
  monkeypatch.setattr(zg.native, "provider_ready", lambda i: not zg.policy.required(i))
  zg.native.check_legacy_limits(item, tmp_path)
  assert not zg.policy.required(item)
  path.write_bytes(b"params.STEER_MAX *= 2")
  with pytest.raises(ValueError, match="Requires Konik"):
    zg.native.check_legacy_limits(item, tmp_path)
  assert item["outputLimits"]


def test_output_checks_cover_hooks_aliases_and_system_files():
  for target in ("opendbc.car.lateral:apply_meas_steer_torque_limits", "opendbc.car.lateral:apply_driver_steer_torque_limits",
                 "opendbc.car.interfaces:CarInterface.get_pid_accel_limits"):
    path = ext.BINDINGS.get(target, target)
    assert zg.policy.isolated(module(["python", "driving"], bindings={target: "apply"}))
    assert zg.policy.isolated(module(["python", "driving"], bindings={"road.render": "apply"}, aliases={"road.render": [path]}))
    assert zg.policy.isolated({"port": {"targets": {path: "apply"}}})
  item = {"port": {"platforms": ["TEST"], "dashcam": False}}
  for path in ("opendbc_repo/opendbc/car/body/carstate.py", "openpilot/selfdrive/modeld/modeld.py",
               "openpilot/starpilot/navigation/intent.py", "openpilot/selfdrive/controls/lib/longitudinal_planner.py"):
    assert not zg.policy.isolated(dict(item, files=[{"path": path}]))
  for path in ("opendbc_repo/opendbc/car/body/carcontroller.py", "openpilot/starpilot/car/ford/steering_limits.py",
               "openpilot/selfdrive/controls/lib/longcontrol.py"):
    assert not zg.policy.isolated(dict(item, files=[{"path": path}]))
  for path in ("opendbc_repo/opendbc/safety/modes/body.h", "opendbc_repo/opendbc/safety/ignition.h", "panda/board/main.c"):
    assert not zg.policy.isolated(dict(item, files=[{"path": path}]))


def test_firmware_provider_follows_limits_only():
  changes = zg.policy.changes_limits
  path = "opendbc_repo/opendbc/safety/modes/body.h"
  base = b"const TorqueSteeringLimits limits = {.max_torque = 300, .max_rate_up = 5};\nint bus = 1;"
  assert not changes(path, base, base.replace(b"bus = 1", b"bus = 2"))
  assert not changes(path, base, base + b"\n// .max_torque = 700\n/* .max_accel = 10 */")
  assert not changes(path, base, base.replace(b"300", b"250"))
  assert changes(path, base, base.replace(b"300", b"301"))
  assert changes(path, base, base.replace(b"300", b"override"))
  assert changes(path, base, b"")
  guard = b"violation |= steer_torque_cmd_checks(torque, req, limits);"
  assert changes(path, base + guard, base)
  for code in (b"#define STEER_MAX 300U\n", b"#define CAP 300\n.max_torque = CAP,",
               b"const TorqueSteeringLimits l = MODE_LIMITS(300, 3, 7);", b".max_torque_lookup = {{1}, {300}},"):
    assert changes(path, code, code.replace(b"300", b"500"))
  assert not changes(path, None, b"const float MAX_LATERAL_ACCEL = 4.0f;")
  assert changes(path, None, b"const float MAX_LATERAL_ACCEL = 4.1f;")
  honda = "opendbc_repo/opendbc/safety/modes/honda.h"
  assert not changes(honda, None, b".max_accel = flag ? 200 : 400,")
  assert changes(honda, None, b".max_accel = flag ? 401 : 350,")
  assert not changes("panda/board/main.c", b"board_init();", b"board_init(); set_bus();")
  assert not changes("opendbc_repo/opendbc/safety/ignition.h", b"return false;", b"return ignition;")
  assert not changes("opendbc_repo/opendbc/safety/tests/test_body.py", None, b"MAX_TORQUE = 900")


@pytest.mark.parametrize(("mode", "minimum", "maximum"), [
  ("toyota", -4000, 4000), ("hyundai", -400, 400), ("tesla", 275, 475), ("ford", 4103, 6154), ("volvo_eucd", -100, 100),
])
def test_native_accel_compares_physical_units(mode, minimum, maximum):
  path = f"opendbc_repo/opendbc/safety/modes/{mode}.h"

  def limits(low, high):
    return f"const LongitudinalLimits limits = {{.min_accel = {low}, .max_accel = {high}}};".encode()

  edge = limits(minimum, maximum)
  assert not zg.policy.changes_limits(path, limits(minimum + 1, maximum - 1), edge)
  assert zg.policy.changes_limits(path, edge, limits(minimum - 1, maximum))
  assert zg.policy.changes_limits(path, edge, limits(minimum, maximum + 1))


def test_offline_and_metered_service(tmp_path, monkeypatch):
  from openpilot.starpilot.software import zerog_policy as policy
  assert policy.unmetered(Obj(networkType="ethernet", networkMetered=False))
  assert policy.unmetered(Obj(networkType="wifi", networkMetered=False))
  for kind in ("cell5G", "cell4G", "unknown", "none", ""):
    assert not policy.unmetered(Obj(networkType=kind, networkMetered=False))
  assert not policy.unmetered(Obj(networkType="wifi", networkMetered=True))
  assert not policy.unmetered(Obj())
  item = service()
  ext.spec(item)["access"].append("network")
  worker = services.Service(item, tmp_path, tmp_path)
  start = Mock()
  monkeypatch.setattr(worker, "start", start)
  worker.send({}, False, 10)
  start.assert_not_called()
  worker.child = Mock(pid=123)
  monkeypatch.setattr(services.os, "killpg", Mock())
  worker.send({}, False, 12, online=False)
  assert worker.child is None
  assert services.read(worker.path.with_suffix(".status"))["status"] == "Waiting"


@pytest.mark.parametrize("kind", ["wifi", "ethernet", "cell2G", "cell3G", "cell4G", "cell5G", "none", "unknown"])
@pytest.mark.parametrize("metered", [False, True])
def test_package_download_networks(kind, metered, monkeypatch):
  from openpilot.common.esim.base import WEBBING_ICCID_PREFIX
  from openpilot.common.hardware import HARDWARE
  from openpilot.starpilot.galaxy import companion
  from openpilot.starpilot.software import zerog_policy as policy

  sim = Mock(return_value={"sim_id": "personal"})
  phone = Mock(return_value=False)
  monkeypatch.setattr(HARDWARE, "get_sim_info", sim)
  monkeypatch.setattr(companion, "phone_uplink_active", phone)
  device = Obj(networkType=kind, networkMetered=metered)
  online = kind not in ("none", "unknown")
  assert policy.network_status(device) == (online, False)
  sim.return_value = {"sim_id": WEBBING_ICCID_PREFIX + "123"}
  assert policy.network_status(device) == (online, kind.startswith("cell"))
  phone.return_value = True
  assert policy.network_status(device) == (online, False)
  if not kind.startswith("cell"):
    sim.assert_not_called()
  assert policy.unmetered(device) == (kind in ("wifi", "ethernet") and not metered)


def test_prime_downloads_share_a_separate_daily_limit(tmp_path, monkeypatch):
  from io import BytesIO
  from openpilot.starpilot.software import zerog_meter as meter
  monkeypatch.setattr(zg, "ROOT", tmp_path)
  monkeypatch.setattr(meter, "DAILY_DOWNLOAD_BYTES", meter.BLOCK)
  connection = Obj(allowed=Mock(return_value=True), prime=True)
  zg.download_step(connection)
  response = BytesIO(b"x" * meter.BLOCK)
  assert len(zg.download_step(connection, response, meter.BLOCK)) == meter.BLOCK - 4096
  with pytest.raises(zg.DownloadBlocked, match="Prime"):
    zg.download_step(connection, response, meter.BLOCK)
  assert response.tell() == meter.BLOCK - 4096
  zg.download_budget.cache_clear()
  with pytest.raises(zg.DownloadBlocked, match="Prime"):
    zg.download_step(connection)
  assert meter.Budget(tmp_path, services.write).reserve(1) == 1
  connection.prime = False
  assert len(zg.download_step(connection, response, meter.BLOCK)) == 4096
  connection.prime = True
  with pytest.raises(zg.DownloadBlocked, match="Prime"):
    zg.download_step(connection)
  tomorrow = meter.time.gmtime(meter.time.time() + 86400)
  monkeypatch.setattr(meter.time, "gmtime", lambda: tomorrow)
  zg.download_step(connection)


def test_connection_rechecked_during_download(monkeypatch):
  client = Mock()
  monkeypatch.setattr(zg, "build_opener", client)
  conn = Obj(allowed=Mock(side_effect=[False, True, True, False]), prime=False)
  client.return_value.open.return_value.__enter__ = Mock(return_value=Obj(read=lambda _: b"partial"))
  client.return_value.open.return_value.__exit__ = Mock(return_value=False)
  with pytest.raises(zg.DownloadBlocked, match="your comma"):
    zg.download("https://example.invalid", 100, lambda: True, math.inf, connection=conn)
  client.assert_not_called()
  with pytest.raises(zg.DownloadBlocked, match="your comma"):
    zg.download("https://example.invalid", 100, lambda: True, math.inf, connection=conn)
  client.assert_called_once()


def shortcut_module():
  return module(["python", "actions"], service={"events": ["shortcut"], "shortcuts": {"ping": "Ping"}})


def test_shortcuts_require_driving_opt_in():
  files = {"extension/service.py": b"def handle(event, data, ctx): pass"}
  item = shortcut_module()
  package(item, files)
  assert zg.parse_group(SOURCE, {"format": 17, "modules": [item]})
  with pytest.raises(zg.Invalid, match="format 17"):
    zg.parse_group(SOURCE, {"format": 16, "modules": [item]})
  for config in ({"mode": "parked"}, {"events": ["action"]}, {"shortcuts": {}}, {"shortcuts": {"bad key": "Go"}},
                 {"shortcuts": {"a": "Go", "b": "Go"}}, {"shortcuts": {"a": " "}}, {"shortcuts": {"a": "x" * 33}}):
    item = shortcut_module()
    ext.spec(item)["service"].update(config)
    with pytest.raises(zg.Invalid):
      package(item, files)
  item = shortcut_module()
  ext.spec(item)["access"].remove("actions")
  with pytest.raises(zg.Invalid, match="actions"):
    package(item, files)


def test_shortcut_delivery_and_recovery(tmp_path, monkeypatch):
  import select
  from openpilot.starpilot.favorites.zerog_shortcuts import shortcuts
  code = b'def handle(event, data, ctx): return {"event": event, "name": data["id"]}'
  item = package(shortcut_module(), {"extension/service.py": code})
  item["consent"] = item["manifest"]
  monkeypatch.setenv("STARPILOT_ZEROG_SLOT", SLOT)
  monkeypatch.setattr(panels, "ROOT", tmp_path)
  monkeypatch.setattr(services, "current", lambda: tmp_path)
  state = {"installed": [item], "sources": [], "active": {}, "native": {"good": {"slot": SLOT}}}
  (tmp_path / "state.json").write_text(json.dumps(state))
  directory = ext.folder(tmp_path, item)
  directory.mkdir(parents=True)
  (directory / "service.py").write_bytes(code)
  worker = services.Service(item, tmp_path, tmp_path)
  clock = services.time.monotonic
  try:
    worker.send({}, True, clock(), drive_id=100)
    key, = shortcuts()
    assert not shortcuts(100, lambda: False)[key].invoke()
    assert not shortcuts(99, lambda: True)[key].available
    action = shortcuts(100, lambda: True)[key]
    assert action.invoke() and not action.invoke()
    worker.send({}, True, clock(), drive_id=100)
    assert select.select([worker.link], [], [], services.TIMEOUT)[0]
    worker.collect(clock())
    assert services.read(worker.path) == {"event": "shortcut", "name": "ping"}
    request_safe_mode(tmp_path)
    assert not shortcuts(100, lambda: True)
  finally:
    worker.stop()


def test_shortcut_rejects_parked_stale_busy_and_other_drives(tmp_path):
  pkg = package(shortcut_module(), {"extension/service.py": b"def handle(event, data, ctx): pass"})
  worker = services.Service(pkg, tmp_path, tmp_path)
  worker.child, worker.link = Mock(), Mock()
  request = worker.path.with_suffix(".shortcut")
  for driving, drive, command, stamp in [(False, 1, "ping", 10), (None, 1, "ping", 10), (True, 2, "ping", 10),
                                          (True, 1, "reset", 10), (True, 1, "ping", 9), (True, 1, "ping", 11)]:
    services.write(request, services.encode({"id": command, "drive": drive, "time": stamp}))
    worker.send({}, driving, 10, drive_id=1)
    assert not request.exists() and not worker.pending
  worker.deadline = 11
  services.write(request, services.encode({"id": "ping", "drive": 1, "time": 10}))
  worker.send({}, True, 10, drive_id=1)
  worker.deadline = 0
  worker.send({}, True, 11, drive_id=1)
  worker.link.send.assert_not_called()
  assert not request.exists()
  assert not worker.path.with_suffix(".request").exists()


def test_stale_commands_do_not_survive_transitions(tmp_path):
  worker = services.Service(service(), tmp_path, tmp_path)
  request = worker.path.with_suffix(".request")
  for driving in (True, None):
    services.write(request, services.encode({"id": "reset", "expires": 12}))
    worker.send({}, driving, 10)
    assert not request.exists()
    assert not worker.pending


def test_only_visible_views_and_enabled_workers_count():
  items = [dict(service(), id=str(i)) for i in range(7)]
  for item in items:
    cfg = ext.spec(item)
    cfg["service"]["when"] = "run"
    cfg["views"] = [{"surface": "home", "when": "show"}]
    item["settingValues"] = {"show": False, "run": True}
  with pytest.raises(zg.Invalid, match="Six services"):
    zg.check_packages(items)
  items[0]["settingValues"]["run"] = False
  for item in items[:3]:
    item["settingValues"]["show"] = True
  zg.check_packages(items)
  items[3]["settingValues"]["show"] = True
  with pytest.raises(zg.Invalid, match="space"):
    zg.check_packages(items)


def test_power_requires_current_sample():
  events = services.Events({"power"})
  class Messages(dict):
    updated = valid = alive = {"deviceState": True}
    logMonoTime = {"deviceState": 10_000_000_000}
  sm = Messages(deviceState=Obj(started=False, freeSpacePercent=80, memoryUsagePercent=20, networkType="wifi", networkMetered=False))
  assert "offroad" in events.sample(sm, 10.1)
  assert events.driving is False and events.online
  assert not events.sample(sm, 13.1)
  assert events.driving is None and not events.online

  sm.logMonoTime["deviceState"] = 14_000_000_000
  assert set(events.sample(sm, 14.1)) == {"power"}
  assert events.driving is False and events.online
  sm["deviceState"].started = True
  assert "onroad" in events.sample(sm, 14.2)
  assert not events.sample(sm, 18)
  assert events.driving is None
  sm.logMonoTime["deviceState"] = 19_000_000_000
  assert set(events.sample(sm, 19.1)) == {"power"}
  sm["deviceState"].started = False
  assert "offroad" in events.sample(sm, 19.2)


def test_recent_load_is_not_diluted_by_idle_time(tmp_path, monkeypatch):
  worker = services.Service(service(), tmp_path, tmp_path)
  worker.child = Mock(pid=123)
  worker.child.poll.return_value = None
  monkeypatch.setattr(services.os, "killpg", Mock())
  worker.link, peer = socket.socketpair()
  worker.link.setblocking(False)
  with peer:
    for now, cpu in ((1., 0.), (3601., .1), (3612., 3.)):
      worker.deadline = now + 2
      peer.sendall(services.encode({"cpu": cpu, "rss": 1024, "elapsed": 1, "data": None}))
      worker.collect(now)
  assert worker.failed and worker.metrics["status"] == "CPU limit"


def test_idle_worker_budget_and_write_failure(tmp_path, monkeypatch):
  worker = services.Service(service(), tmp_path, tmp_path)
  worker.child = Mock(pid=123)
  worker.child.poll.return_value = None
  worker.measure(1., 2000, 1.)
  monkeypatch.setattr(services.sys, "platform", "linux")
  monkeypatch.setattr(services.os, "killpg", Mock())
  monkeypatch.setattr(services.os, "sysconf", {"SC_CLK_TCK": 100, "SC_PAGE_SIZE": 4096}.__getitem__)
  # Fields 14 and 15 are user and kernel ticks.
  sample = b"123 (background job) S " + b"0 " * 10 + b"260 40 " + b"0 " * 8 + b"750"
  monkeypatch.setattr(Path, "read_bytes", lambda p: sample if p.name == "stat" else b"VmHWM: 3000 kB")
  monkeypatch.setattr(services, "write", Mock(side_effect=OSError("Full")))
  worker.collect(12.)
  assert worker.failed and worker.child is None
  assert worker.metrics["status"] == "CPU limit"
  assert worker.metrics["peakKiB"] == 3000


def test_action_only_service_waits_without_spawning(tmp_path):
  item = service()
  ext.spec(item)["service"]["events"] = ["action"]
  worker = services.Service(item, tmp_path, tmp_path)
  worker.send({}, False, 5.)
  assert worker.child is None
  assert services.read(worker.path.with_suffix(".status"))["ready"]
  worker.send({}, None, 6.)
  assert not services.read(worker.path.with_suffix(".status"))["ready"]


def test_worker_peak_uses_post_exec_high_water_mark(monkeypatch):
  def status(path):
    assert path == Path("/proc/self/status")
    return b"Name:\tpython3\nVmPeak:\t 150000 kB\nVmHWM:\t   16384 kB\nVmRSS:\t 12288 kB\n"

  monkeypatch.setattr(Path, "read_bytes", status)
  assert services.linux_peak_kib("self") == 16384


@pytest.mark.parametrize("data", [b"", b"VmRSS: 300 kB", b"VmHWM: 3 B", b"VmHWM: -1 kB"])
def test_missing_peak_is_not_reported_as_zero(monkeypatch, data):
  monkeypatch.setattr(Path, "read_bytes", lambda _: data)
  with pytest.raises(ValueError):
    services.linux_peak_kib(123)


def test_idle_worker_memory_spike(tmp_path, monkeypatch):
  worker = services.Service(service(), tmp_path, tmp_path)
  worker.child = Mock(pid=123)
  worker.child.poll.return_value = None
  monkeypatch.setattr(services.sys, "platform", "linux")
  monkeypatch.setattr(services.os, "killpg", Mock())
  files = {"stat": b"123 (job) S " + b"0 " * 22, "status": f"VmHWM: {services.RSS_KB + 1} kB\nVmRSS: 15000 kB".encode()}
  monkeypatch.setattr(Path, "read_bytes", lambda p: files[p.name])
  worker.collect(1.)
  assert worker.failed and worker.metrics["status"] == "Memory limit"
  assert worker.metrics["peakKiB"] == services.RSS_KB + 1


def test_first_reply_replaces_waiting_heartbeat(tmp_path):
  worker = services.Service(service(), tmp_path, tmp_path)
  worker.child = Mock()
  worker.child.poll.return_value = None
  worker.link, peer = socket.socketpair()
  with worker.link, peer:
    worker.send({}, False, 1.)
    assert services.read(worker.path.with_suffix(".status"))["status"] == "Waiting"
    peer.sendall(services.encode({"cpu": .2, "rss": 1024, "elapsed": 50, "data": {"count": 1}}))
    worker.collect(1.3)
    assert services.read(worker.path.with_suffix(".status"))["status"] == "Running"
    assert services.read(worker.path) == {"count": 1}


def test_panel_reads_one_index_per_snapshot(tmp_path, monkeypatch):
  items = [dict(service(), manifest=str(i) * 64) for i in range(1, 5)]
  monkeypatch.setattr(panels, "running", lambda root: items)
  monkeypatch.setattr(services, "current", lambda: tmp_path)
  index = ext.folder(tmp_path, items[0]).parent / "index.json"
  index.parent.mkdir(parents=True)
  plans = {i["manifest"]: {"bindings": {}, "skipped": [i["manifest"]]} for i in items}
  index.write_text(json.dumps(plans))
  reads = []
  original = Path.read_bytes

  def counted(path):
    if path == index:
      reads.append(path)
    return original(path)

  monkeypatch.setattr(Path, "read_bytes", counted)
  assert [row["plan"] for row in panels.panels(tmp_path)] == list(plans.values())
  assert reads == [index]


def test_service_action_skips_catalog_response(tmp_path, monkeypatch):
  def manage(payload=None, *, local=True, parked=True):
    return zg.manage(payload, lambda: parked, lambda: None, tmp_path, local=local, revision_only=payload is None)

  queue = Mock()
  monkeypatch.setattr(panels, "action", queue)
  revision = zg.manage(None, lambda: True, lambda: None, tmp_path, local=True)["revision"]
  monkeypatch.setattr(history, "summaries", lambda *_: pytest.fail("Unexpected catalog response"))
  assert manage() == {"revision": revision}
  payload = {"action": "serviceAction", "manifest": "a" * 64, "command": "reset", "revision": revision}
  with pytest.raises(zg.Invalid):
    manage(dict(payload, revision="old"))
  for gate in ({"local": False}, {"parked": False}):
    for request in (None, payload):
      with pytest.raises(zg.Invalid):
        manage(request, **gate)
  queue.assert_not_called()
  assert manage(payload) == {"message": "Action queued."}
  queue.assert_called_once()
  request_safe_mode(tmp_path)
  for request in (None, payload):
    with pytest.raises(zg.Invalid):
      manage(request)
  queue.assert_called_once()


@pytest.mark.parametrize("kind, metered", [("wifi", True), ("ethernet", False), ("cell4G", False), ("cell5G", True), ("unknown", False)])
def test_service_access_is_independent_of_bulk_downloads(kind, metered, monkeypatch):
  from openpilot.common.esim.base import WEBBING_ICCID_PREFIX
  from openpilot.common.hardware import HARDWARE
  from openpilot.starpilot.galaxy import companion
  from openpilot.starpilot.software import zerog_policy as policy
  sim = Mock(return_value={"sim_id": "personal"})
  monkeypatch.setattr(HARDWARE, "get_sim_info", sim)
  monkeypatch.setattr(companion, "phone_uplink_active", lambda: False)
  class Messages(dict):
    updated = valid = alive = {"deviceState": True}
    logMonoTime = {"deviceState": 1_000_000_000}
  device = Obj(started=True, networkType=kind, networkMetered=metered, freeSpacePercent=80, memoryUsagePercent=20)
  events = services.Events({"power"})
  events.sample(Messages(deviceState=device), 1.1)
  assert events.online == (kind != "unknown")
  assert not events.metered
  sim.return_value = {"sim_id": WEBBING_ICCID_PREFIX + "123"}
  events.sample(Messages(deviceState=device), 1.2)
  assert events.metered == kind.startswith("cell")
  assert policy.unmetered(device) == (kind == "ethernet")
  events.sample(Messages(deviceState=device), 4.1)
  assert not events.online and not events.metered


def test_service_budget_is_shared_and_resets_daily(tmp_path, monkeypatch):
  from openpilot.starpilot.software import zerog_meter as meter
  monkeypatch.setattr(meter, "DAILY_BYTES", 2 * meter.BLOCK)
  first, second = (meter.Budget(tmp_path, services.write) for _ in range(2))
  assert first.reserve(1) == 1
  assert second.reserve(meter.BLOCK) == meter.BLOCK
  with pytest.raises(OSError, match="data limit"):
    meter.Budget(tmp_path, services.write).reserve(1)
  assert first.reserve(meter.BLOCK - 1) == meter.BLOCK - 1
  with pytest.raises(OSError, match="data limit"):
    first.reserve(1)
  tomorrow = meter.time.gmtime(meter.time.time() + 86400)
  monkeypatch.setattr(meter.time, "gmtime", lambda: tomorrow)
  assert first.reserve(1) == 1


def test_network_service_switches_between_prime_and_personal_data(tmp_path, monkeypatch):
  from http.server import BaseHTTPRequestHandler, HTTPServer
  from threading import Thread
  import time
  from openpilot.common.esim.base import WEBBING_ICCID_PREFIX
  from openpilot.common.hardware import HARDWARE
  from openpilot.starpilot.galaxy import companion
  from openpilot.starpilot.software import zerog_meter as meter

  calls = []
  sim = Mock(return_value={"sim_id": WEBBING_ICCID_PREFIX + "123"})
  monkeypatch.setattr(HARDWARE, "get_sim_info", sim)
  monkeypatch.setattr(companion, "phone_uplink_active", lambda: False)
  events = services.Events({"power"})

  class Messages(dict):
    updated = valid = alive = {"deviceState": True}
    logMonoTime = {"deviceState": 1_000_000_000}

  class Webhook(BaseHTTPRequestHandler):
    def do_POST(self):
      calls.append(self.rfile.read(int(self.headers["Content-Length"])))
      self.send_response(204)
      self.end_headers()

    def log_message(self, *args):
      pass

  server = HTTPServer(("127.0.0.1", 0), Webhook)
  thread = Thread(target=server.serve_forever, args=(.02,), daemon=True)
  thread.start()
  code = f"""
from urllib.request import urlopen
def handle(event, data, ctx):
  payload = b"hello" if event == "tick" else (b"d" if data["started"] else b"p") * (1024 * 1024 + 1)
  with urlopen("http://127.0.0.1:{server.server_port}/", data=payload, timeout=1) as response:
    return {{"code":response.status}}
""".encode()
  item = package(module(["python", "network"], service={"events": ["tick", "power"], "period": 1}), {"extension/service.py": code})
  item["consent"] = item["manifest"]
  directory = ext.folder(tmp_path, item)
  directory.mkdir(parents=True)
  (directory / "service.py").write_bytes(code)
  (tmp_path / "state.json").write_text(json.dumps({"installed": [item], "sources": [], "active": {}}))
  worker = services.Service(item, tmp_path, tmp_path)

  def send(kind, *, driving=None):
    device = Obj(started=bool(driving), networkType=kind, networkMetered=True, freeSpacePercent=80, memoryUsagePercent=20)
    changes = events.sample(Messages(deviceState=device), 1.1)
    worker.next_tick = 0. if driving is None else math.inf
    worker.send(changes if driving is not None else {}, events.driving, time.monotonic(), online=events.online, metered=events.metered)
    while worker.deadline:
      worker.collect(time.monotonic())
      time.sleep(.005)
    assert not worker.failed

  try:
    send("cell4G")
    assert services.read(worker.path) == {"code": 204}
    assert calls == [b"hello"]
    worker.stop()
    meter.Budget(tmp_path, services.write).path.write_text(json.dumps({
      "day": time.strftime("%Y-%m-%d", time.gmtime()), "used": meter.DAILY_BYTES}))
    send("cell4G")
    assert worker.metrics["dataLimited"] and calls == [b"hello"]
    send("wifi")
    assert calls == [b"hello", b"hello"]
    assert not worker.metrics["dataLimited"]
    send("cell4G")
    assert worker.metrics["dataLimited"] and len(calls) == 2

    sim.return_value = {"sim_id": "personal"}
    send("cell4G", driving=False)
    send("cell4G", driving=True)
    assert calls[2:] == [b"p" * (meter.DAILY_BYTES + 1), b"d" * (meter.DAILY_BYTES + 1)]
    assert not worker.metrics["dataLimited"]
    sim.return_value = {"sim_id": WEBBING_ICCID_PREFIX + "123"}
    send("cell4G", driving=True)
    assert worker.metrics["dataLimited"] and len(calls) == 4
  finally:
    worker.stop()
    server.shutdown()
    server.server_close()
    thread.join(2)


def pose_frame():
  from openpilot.cereal import log

  class Messages(dict):
    pass

  driver = log.DriverStateV2.new_message()
  monitor = log.DriverMonitoringState.new_message()
  monitor.visionPolicyState.faceDetected = True
  for face, x in ((driver.leftDriverData, -0.2), (driver.rightDriverData, 0.2)):
    face.faceProb = 0.98
    face.facePosition = [x, 0.1]
    face.faceOrientation = [0.1, 0.2, 0.3]
  sm = Messages(driverStateV2=driver, driverMonitoringState=monitor)
  sm.valid = dict.fromkeys(sm, True)
  sm.alive = dict.fromkeys(sm, True)
  sm.logMonoTime = dict.fromkeys(sm, 1_000_000_000)
  sm.recv_frame = dict.fromkeys(sm, 2)
  return Obj(started=True, started_frame=1, sm=sm)


def test_head_pose_only_projects_fresh_driver_geometry():
  from openpilot.starpilot.software.zerog_pose import sample
  ui = pose_frame()

  def current():
    return sample(ui, 1_050_000_000)

  pose = current()
  assert pose._fields == ("x", "y", "pitch", "yaw", "roll")
  assert tuple(pose) == pytest.approx((-0.2, 0.1, 0.1, 0.2, 0.3))
  with pytest.raises(AttributeError):
    pose.x = 1
  monitor = ui.sm["driverMonitoringState"]
  monitor.isRHD = True
  assert current().x == pytest.approx(0.2)
  for key in ui.sm:
    for values, bad in ((ui.sm.valid, False), (ui.sm.alive, False), (ui.sm.logMonoTime, 1_100_000_000),
                        (ui.sm.logMonoTime, 800_000_000), (ui.sm.recv_frame, 1)):
      saved = values[key]
      values[key] = bad
      assert current() is None
      values[key] = saved
  ui.started = False
  assert current() is None
  ui.started = True
  vision = monitor.visionPolicyState
  face = ui.sm["driverStateV2"].rightDriverData
  for target, field, bad in ((vision, "faceDetected", False), (vision.pose, "uncertainty", 0.5), (face, "faceProb", 0.2),
                             (face, "facePosition", [math.nan, 0.]), (face, "facePosition", [1., 0.]),
                             (face, "faceOrientation", []), (face, "faceOrientation", [0., math.inf, 0.])):
    value = getattr(target, field)
    saved = value if isinstance(value, (bool, float)) else list(value)
    setattr(target, field, bad)
    assert current() is None
    setattr(target, field, saved)
    assert current().x == pytest.approx(0.2)


@pytest.mark.parametrize("requested", [True, False])
def test_head_pose_is_opt_in_and_only_on_road_render(tmp_path, monkeypatch, requested):
  import sys
  from types import ModuleType
  from openpilot.starpilot.software import zerog_pose
  access = ["python", "display"] + (["head_pose"] if requested else [])
  files = {"extension/hooks.py": b"""def show(next_call, settings, *args, **kwargs):
  return next_call(*args, **kwargs), getattr(next_call, 'head_pose', 'absent')
"""}
  item = module(access, bindings={"road.render": "show", "home.render": "show"})
  pkg = package(item, files)
  if requested:
    with pytest.raises(zg.Invalid, match="road.render"):
      package(module(access, bindings={"home.render": "show"}), files)
    with pytest.raises(zg.Invalid, match="display"):
      package(module(["python", "head_pose"], bindings={"road.render": "show"}), files)
    with pytest.raises(zg.Invalid, match="format 13"):
      zg.parse_group(SOURCE, {"format": 12, "modules": [item]})
    assert zg.parse_group(SOURCE, {"format": 13, "modules": [item]})[0]["manifest"] == pkg["manifest"]
  base = tmp_path / SLOT
  directory = base / ext.location(pkg["manifest"])
  directory.mkdir(parents=True)
  (directory / "hooks.py").write_bytes(files["extension/hooks.py"])
  pkg["consent"] = pkg["manifest"]
  plan = {"bindings": {ext.BINDINGS[k]: "show" for k in ext.spec(pkg)["bindings"]}}
  (base / ext.DIRECTORY / "index.json").write_text(json.dumps({pkg["manifest"]: plan}))
  hooks = {}
  # Simulate registration before either UI module is imported at startup.
  for key in plan["bindings"]:
    monkeypatch.delitem(sys.modules, key.split(":")[0], raising=False)
  ext.register(base, {"installed": [pkg]}, hooks)
  ui = pose_frame()
  monkeypatch.setitem(sys.modules, "openpilot.selfdrive.ui.ui_state", Obj(ui_state=ui))
  monkeypatch.setattr(zerog_pose, "time", Obj(monotonic_ns=lambda: 1_050_000_000))
  for key in ("home.render", "road.render"):
    name, target = ext.BINDINGS[key].split(":")
    cls = target.split(".")[0]
    path = tmp_path / (key + ".py")
    path.write_text(f"class {cls}:\n  def render(self, state): return state\n")
    loader = zerog_hooks.HookLoader(name, str(path))
    loader.hooks = hooks[name]
    native = ModuleType(name)
    loader.exec_module(native)
    view = getattr(native, cls)()
    original, pose = view.render("frame")
    assert original == "frame"
    if requested and key == "road.render":
      assert pose.x == pytest.approx(-0.2)
      ui.started = False
      assert view.render("next") == ("next", None)
    else:
      assert pose == "absent"


def test_head_pose_update_guard(tmp_path):
  from openpilot.starpilot.software import zerog_compat as compat
  item = module(["python", "display", "head_pose"], bindings={"road.render": "show"})
  pkg = package(item, {"extension/hooks.py": b"pass"})
  (tmp_path / "state.json").write_text(json.dumps({"installed": [pkg], "active": {}, "sources": []}))
  api = {"Port": 1, "ExternalPort": 1, "SystemRebuild": 1, "Extensions": 1, "Studio": 1}

  def reader(command, *args):
    if command == "rev-parse":
      return "a" * 40
    if command == "ls-tree":
      return "100644 blob 123" if args[-1] == compat.API else ""
    assert command == "show" and args[-1].endswith(":" + compat.API)
    return json.dumps(api)

  with pytest.raises(ValueError, match="incompatible"):
    compat.check_revision(reader, "HEAD", tmp_path)
  blocked = tmp_path / "blocked.json"
  assert "head position" in json.loads(blocked.read_text())["conflicts"][0]["reason"]
  api["HeadPose"] = 1
  compat.check_revision(reader, "HEAD", tmp_path)
  assert not blocked.exists()


def worker_pair():
  workers = {"capture": {"mode": "driving", "intervalMs": 20, "outputs": ["data"]},
             "process": {"mode": "parked", "intervalMs": 1000, "outputs": ["result"]}}
  files = {"extension/worker_capture.py": b"""def step(ctx):
  ctx.state["n"] = ctx.state.get("n", 0) + 1
  if ctx.state["n"] == 3:
    ctx.snapshots.publish("data", b"three")
""", "extension/worker_process.py": b"""def step(ctx):
  raw = ctx.snapshots.read("data")
  if raw:
    ctx.snapshots.publish("result", raw.upper())
"""}
  return module(["python", "storage"], workers=workers), files


def test_worker_contract():
  item, files = worker_pair()
  package(item, files)
  with pytest.raises(zg.Invalid, match="format 14"):
    zg.parse_group(SOURCE, {"format": 13, "modules": [item]})
  assert zg.parse_group(SOURCE, {"format": 14, "modules": [item]})
  for change in ({"mode": "always"}, {"intervalMs": 1}, {"intervalMs": True}, {"outputs": ["data"]}, {"outputs": ["../a"]},
                 {"when": "missing"}, {"command": "test"}):
    item, files = worker_pair()
    ext.spec(item)["workers"]["process"].update(change)
    with pytest.raises(zg.Invalid):
      package(item, files)
  item, files = worker_pair()
  with pytest.raises(zg.Invalid, match="worker_NAME"):
    package(item, {"extension/worker_capture.py": files["extension/worker_capture.py"]})
  ext.spec(item)["access"].remove("storage")
  with pytest.raises(zg.Invalid, match="storage"):
    package(item, files)
  for code in (b"async def step(ctx): pass", b"def step(): pass", b"def handle(ctx): pass"):
    with pytest.raises(ValueError, match="step"):
      ext.check_component("worker_capture.py", code, ext.spec(item))


def test_worker_toggles_and_total_limit(tmp_path):
  item, files = worker_pair()
  item["settings"] = [{"id": "enable", "type": "toggle", "label": "Enable process", "default": True}]
  ext.spec(item)["workers"]["process"]["when"] = "enable"
  pkg = package(item, files)
  pkg["settingValues"] = {"enable": False}
  assert [s.worker_name for s in services.configured([pkg], tmp_path)] == ["capture"]
  all_items = [pkg, *(dict(service(), id=str(i)) for i in range(5))]
  zg.check_packages(all_items)
  pkg["settingValues"]["enable"] = True
  with pytest.raises(zg.Invalid, match="Six services"):
    zg.check_packages(all_items)


def test_worker_stops_if_supervisor_stalls(monkeypatch):
  import select
  clock = [0.]
  waits = []

  def wait(readers, writers, errors, timeout):
    waits.append(timeout)
    clock[0] += timeout
    return [], [], []

  monkeypatch.setattr(select, "select", wait)
  monkeypatch.setattr(services, "time", Obj(monotonic=lambda: clock[0]))
  monkeypatch.setattr(services, "reply", Mock())
  step = Mock()
  services.run_steps(Mock(), step, None, 60, None)
  step.assert_called_once_with(None)
  assert waits == [services.TIMEOUT]


def test_cold_start_and_crash_diagnostics(tmp_path, monkeypatch):
  import time
  item = module(["python"], service={"events": ["tick"], "period": 1})
  item["settings"] = [{"id": "url", "type": "secret", "default": "", "label": "Webhook"}]
  code = b"""import sys, time
time.sleep(3.8)
n = 0
def handle(event, payload, context):
  global n
  n += 1
  if n > 1:
    print("x" * 10000, file=sys.stderr)
    raise RuntimeError("bad destination " + context.secret("url"))
"""
  pkg = package(item, {"extension/service.py": code})
  manifest = pkg["consent"] = pkg["manifest"]
  directory = ext.folder(tmp_path, pkg)
  directory.mkdir(parents=True)
  (directory / "service.py").write_bytes(code)
  (directory.parent / "index.json").write_text(json.dumps({manifest: {"bindings": {}, "skipped": []}}))
  (tmp_path / "state.json").write_text(json.dumps({"installed": [pkg], "sources": [], "active": {}, "native": {"good": {"slot": SLOT}}}))
  path = ext.secret_file(tmp_path, pkg, "url")
  path.parent.mkdir()
  path.write_text("sensitive-value")
  monkeypatch.setenv("STARPILOT_ZEROG_SLOT", SLOT)
  monkeypatch.setattr(services, "current", lambda: tmp_path)
  service = services.Service(pkg, tmp_path, tmp_path)
  try:
    for deadline in (8, 2):
      now = time.monotonic()
      service.send({}, False, now)
      assert service.deadline == now + deadline
      while service.deadline:
        service.collect(time.monotonic())
        time.sleep(.01)
      if deadline == 8:
        assert service.metrics["calls"] == 1 and not service.failed
    status = panels.panels(tmp_path)[0]["status"]
    assert service.failed and status["status"] == "Worker stopped"
    assert "sensitive-value" not in json.dumps(status)
    assert "RuntimeError: bad destination [redacted]" in status["errorTail"]
    assert len(status["errorTail"]) <= 512 and len(status["errorTail"].splitlines()) <= 6
  finally:
    service.stop()


def test_named_worker_failure_shows_only_its_own_error(tmp_path, monkeypatch):
  import time
  item, files = worker_pair()
  files["extension/worker_process.py"] = b"def step(ctx): raise ValueError('bad sample')"
  pkg = package(item, files)
  manifest = pkg["consent"] = pkg["manifest"]
  directory = ext.folder(tmp_path, pkg)
  directory.mkdir(parents=True)
  (directory / "worker_process.py").write_bytes(files["extension/worker_process.py"])
  (directory.parent / "index.json").write_text(json.dumps({manifest: {"bindings": {}, "skipped": []}}))
  (tmp_path / "state.json").write_text(json.dumps({"installed": [pkg], "sources": [], "active": {}, "native": {"good": {"slot": SLOT}}}))
  monkeypatch.setenv("STARPILOT_ZEROG_SLOT", SLOT)
  monkeypatch.setattr(services, "current", lambda: tmp_path)
  service = services.Service(pkg, tmp_path, tmp_path, worker_name="process")
  try:
    service.send({}, False, time.monotonic())
    while service.deadline:
      service.collect(time.monotonic())
      time.sleep(.01)
    first, second = panels.panels(tmp_path)[0]["workers"]
    assert "errorTail" not in first and second["errorTail"].endswith("ValueError: bad sample")
  finally:
    service.stop()


def test_worker_pair_handoff_and_recovery(tmp_path, monkeypatch):
  import time
  from openpilot.starpilot.zerog import module_snapshot
  from openpilot.starpilot.software.zerog_snapshots import Snapshots
  item, files = worker_pair()
  pkg = package(item, files)
  pkg["consent"] = pkg["manifest"]
  directory = ext.folder(tmp_path, pkg)
  directory.mkdir(parents=True)
  for path, code in files.items():
    (directory / Path(path).name).write_bytes(code)
  (directory.parent / "index.json").write_text(json.dumps({pkg["manifest"]: {"bindings": {}, "skipped": []}}))
  state = {"installed": [pkg], "sources": [], "active": {}, "native": {"good": {"slot": SLOT}}}
  (tmp_path / "state.json").write_text(json.dumps(state))
  monkeypatch.setenv("STARPILOT_ZEROG_SLOT", SLOT)
  monkeypatch.setattr(services, "current", lambda: tmp_path)
  first, second = services.configured([pkg], tmp_path, tmp_path)
  snapshots = Snapshots(tmp_path, pkg, "process")

  def switch(driving):
    for task in (first, second):
      task.send({}, driving, time.monotonic())
      while task.deadline:
        task.collect(time.monotonic())
        time.sleep(.005)
      assert not task.failed

  try:
    switch(None)
    assert not first.child and not second.child
    switch(True)
    assert first.child and not second.child
    end = time.monotonic() + 2
    while snapshots.read("data") is None and time.monotonic() < end:
      time.sleep(.01)
    assert snapshots.read("data") == b"three"
    assert module_snapshot("test", "result", root=tmp_path) is None
    switch(False)
    assert not first.child and second.child
    statuses = panels.panels(tmp_path)[0]["workers"]
    assert [s["status"] for s in statuses] == ["Waiting", "Running"]
    assert statuses[1]["steps"] >= 1 and statuses[1]["peakKiB"] > 0
    switch(None)
    assert not first.child and not second.child
    assert module_snapshot("test", "result", root=tmp_path) == b"THREE"
    assert module_snapshot("test", "result", source="other", root=tmp_path) is None
    assert Snapshots(tmp_path, dict(pkg, source="other")).read("result") is None
    assert Snapshots(tmp_path, dict(pkg, manifest="b" * 64)).read("result") is None
    assert Snapshots(tmp_path, dict(pkg, slot="b" * 64)).read("result") == b"THREE"
    with pytest.raises(PermissionError):
      snapshots.publish("data", b"wrong writer")
    with pytest.raises(ValueError):
      snapshots.publish("result", b"x" * (4 * 1024 * 1024 + 1))
    (snapshots.folder / ".result").write_bytes(b"unfinished")
    assert snapshots.read("result") == b"THREE"
    (snapshots.folder / "result").write_bytes(b"bad")
    assert snapshots.read("result") is None
    snapshots.publish("result", b"repaired")
    assert module_snapshot("test", "result", root=tmp_path) == b"repaired"
    request_safe_mode(tmp_path)
    assert module_snapshot("test", "result", root=tmp_path) is None
  finally:
    first.stop()
    second.stop()


def test_new_workers_block_unsupported_target(tmp_path):
  from openpilot.starpilot.software import zerog_compat as compat
  pkg = package(*worker_pair())
  (tmp_path / "state.json").write_text(json.dumps({"installed": [pkg], "active": {}, "sources": []}))
  api = {"Port": 1, "ExternalPort": 1, "SystemRebuild": 1, "Extensions": 1}

  def reader(command, *args):
    if command == "rev-parse":
      return "a" * 40
    if command == "ls-tree":
      return "100644 blob 123" if args[-1] == compat.API else ""
    assert command == "show" and args[-1].endswith(":" + compat.API)
    return json.dumps(api)

  with pytest.raises(ValueError, match="incompatible"):
    compat.check_revision(reader, "HEAD", tmp_path)
  blocked = tmp_path / "blocked.json"
  assert "background workers" in json.loads(blocked.read_text())["conflicts"][0]["reason"]
  api["Workers"] = 1
  compat.check_revision(reader, "HEAD", tmp_path)
  assert not blocked.exists()
