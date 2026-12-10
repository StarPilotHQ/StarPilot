import threading
from pathlib import Path

from openpilot.selfdrive.ui.layouts import onboarding, training_guide


def make_guide(loader):
  guide = object.__new__(training_guide.TrainingGuide)
  guide._children = []
  guide._loader = loader
  return guide


def test_release_unloads_textures_and_images_once(monkeypatch):
  unloaded = []
  monkeypatch.setattr(training_guide.rl, "unload_texture", lambda texture: unloaded.append(("texture", texture)))
  monkeypatch.setattr(training_guide.rl, "unload_image", lambda image: unloaded.append(("image", image)))

  loader = training_guide.TextureLoader()
  texture_a, texture_b = training_guide.rl.Texture(id=1), training_guide.rl.Texture(id=2)
  image = training_guide.rl.Image()
  loader._textures = {"a": texture_a, "b": texture_b}
  loader._images = {"c": image}
  loader.release()

  assert loader._textures == {}
  assert loader._images == {}
  assert unloaded == [("texture", texture_a), ("texture", texture_b), ("image", image)]

  loader.release()
  assert unloaded == [("texture", texture_a), ("texture", texture_b), ("image", image)]


def test_preload_thread_does_not_append_after_release(monkeypatch):
  loaded = []
  monkeypatch.setattr(training_guide.gui_app, "_load_image_from_path", loaded.append)
  loader = training_guide.TextureLoader()
  generation = loader._generation

  loader.release()
  loader._load(["a.png", "b.png", "c.png"], generation)

  assert loader._images == {}
  assert loaded == []


def test_hide_event_releases_textures(monkeypatch):
  unloaded = []
  monkeypatch.setattr(training_guide.rl, "unload_texture", unloaded.append)
  loader = training_guide.TextureLoader()
  texture = training_guide.rl.Texture(id=1)
  loader._textures = {"a": texture}
  guide = make_guide(loader)

  guide.hide_event()

  assert loader._textures == {}
  assert unloaded == [texture]


def test_onboarding_window_registers_guide_as_child(monkeypatch):
  created = []

  class FakeGuide:
    def __init__(self, completed_callback=None):
      self.rendered = False
      created.append(self)

    def render(self, rect):
      self.rendered = True

  monkeypatch.setattr(onboarding, "TrainingGuide", FakeGuide)

  window = object.__new__(onboarding.OnboardingWindow)
  window._children = []
  window._training_guide = None
  window._state = onboarding.OnboardingState.ONBOARDING
  window._rect = onboarding.rl.Rectangle(0, 0, 100, 100)

  window._render(None)

  assert created == [window._training_guide]
  assert window._training_guide in window._children
  assert window._training_guide.rendered


def test_onboarding_window_hide_event_releases_child_guide(monkeypatch):
  unloaded = []
  monkeypatch.setattr(training_guide.rl, "unload_texture", unloaded.append)
  loader = training_guide.TextureLoader()
  texture = training_guide.rl.Texture(id=1)
  loader._textures = {"a": texture}

  window = object.__new__(onboarding.OnboardingWindow)
  window._children = []
  window._child(make_guide(loader))
  window.hide_event()

  assert loader._textures == {}
  assert unloaded == [texture]


def test_release_while_preload_is_loading_discards_pending_image(monkeypatch):
  loading, resume = threading.Event(), threading.Event()
  unloaded = []

  def load(path):
    loading.set()
    assert resume.wait(2)
    return Path(path).name

  monkeypatch.setattr(training_guide.gui_app, "_load_image_from_path", load)
  monkeypatch.setattr(training_guide.rl, "unload_image", unloaded.append)
  loader = training_guide.TextureLoader()
  thread = threading.Thread(target=loader._load, args=(["pending", "unused"], loader._generation))
  thread.start()
  try:
    assert loading.wait(2)
    loader.release()
  finally:
    resume.set()
    thread.join(2)

  assert not thread.is_alive()
  assert loader._images == {}
  assert unloaded == ["pending"]


def test_first_texture_is_private_and_settings_review_constructs_fresh(monkeypatch):
  from openpilot.selfdrive.ui.layouts.settings import device

  monkeypatch.setattr(training_guide.TextureLoader, "queue", lambda self, paths: None)
  monkeypatch.setattr(training_guide.gui_app, "font", lambda _: training_guide.rl.Font())
  monkeypatch.setattr(training_guide.gui_app, "_load_image_from_path", lambda path: Path(path).name)
  monkeypatch.setattr(training_guide.gui_app, "_load_texture_from_image", lambda image: "private:" + image)

  def shared_texture(*args, **kwargs):
    raise AssertionError("Shared texture cache used for the first photo")

  monkeypatch.setattr(training_guide.gui_app, "texture", shared_texture)
  monkeypatch.setattr(training_guide.rl, "unload_texture", lambda texture: None)
  guides = []
  monkeypatch.setattr(device.gui_app, "push_widget", guides.append)
  owner = object.__new__(device.DeviceLayout)
  device.DeviceLayout._on_review_training_guide(owner)
  guides[0].hide_event()
  device.DeviceLayout._on_review_training_guide(owner)

  assert guides[0] is not guides[1]
  assert guides[0]._loader._textures == {}
  assert guides[1]._loader._textures == {"training/bg_welcome.png": "private:bg_welcome.png"}
  guides[1].hide_event()
