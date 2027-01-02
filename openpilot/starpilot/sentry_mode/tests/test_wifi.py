from openpilot.starpilot.sentry_mode import wifi
from openpilot.starpilot.system.tests.fake_networkd import FakeNetworkd, profile

HOME, WORK = (f"{digit * 8}-{digit * 4}-{digit * 4}-{digit * 4}-{digit * 12}" for digit in "ab")


class Clock:
  now = 1000.0

  def __call__(self):
    return self.now


class IdleThread:
  def __init__(self, **kwargs):
    pass

  def start(self):
    pass

  def is_alive(self):
    return True


def test_only_a_chosen_connected_network_pauses_and_brief_drops_do_not_resume(monkeypatch):
  monkeypatch.setattr(wifi.threading, "Thread", IdleThread)
  clock = Clock()
  networkd = FakeNetworkd(profile("Home", HOME), profile("Work", WORK), ssid="Work", connected=True)
  quiet = wifi.QuietWifi(networkd, clock)
  assert not quiet(()) and quiet.worker is None

  def paused():
    quiet((HOME,))
    quiet.check()
    return quiet((HOME,))

  assert not paused()
  networkd.now.update(ssid="Home", connected=False)
  assert not paused()  # still joining
  networkd.now.update(connected=True, hotspot=True)
  assert not paused()  # the comma's own hotspot
  networkd.now["hotspot"] = False
  assert paused()
  assert not quiet((WORK,)) and quiet((HOME,))
  networkd.now.update(ssid=None, connected=False)
  clock.now += wifi.LEFT_SECONDS - 1
  assert paused()
  clock.now += 1
  assert not paused()


def test_unknown_wifi_leaves_sentry_on(monkeypatch):
  monkeypatch.setattr(wifi.threading, "Thread", IdleThread)
  clock = Clock()
  networkd = FakeNetworkd(profile("Home", HOME), ssid="Home", connected=True)
  quiet = wifi.QuietWifi(networkd, clock)
  quiet((HOME,))
  networkd.down = True
  quiet.check()
  assert not quiet((HOME,))


def test_the_worker_checks_and_ends_when_nothing_is_chosen(monkeypatch):
  monkeypatch.setattr(wifi, "CHECK_SECONDS", 0.01)
  networkd = FakeNetworkd(profile("Home", HOME), ssid="Home", connected=True)
  quiet = wifi.QuietWifi(networkd)
  quiet((HOME,))
  worker = quiet.worker
  assert worker is not None
  for _ in range(200):
    if quiet((HOME,)):
      break
    wifi.time.sleep(0.01)
  assert quiet((HOME,))
  assert not quiet(())
  worker.join(timeout=2)
  assert not worker.is_alive() and not networkd.connected


def test_saved_networks_are_listed_by_name_and_empty_without_networkd():
  clock = Clock()
  networkd = FakeNetworkd(profile("Work", WORK), profile("Home", HOME))
  saved = wifi.SavedNetworks(networkd, clock)
  assert list(saved().items()) == [(HOME, "Home"), (WORK, "Work")]
  networkd.down = True
  clock.now += wifi.SAVED_SECONDS + 1
  assert saved() == {}


def test_a_slow_failure_is_not_retried_at_once():
  clock = Clock()

  class SlowNetworkd:
    calls = 0

    def state(self):
      self.calls += 1
      clock.now += 5
      raise OSError("networkd did not answer")

  networkd = SlowNetworkd()
  saved = wifi.SavedNetworks(networkd, clock)
  assert saved() == {} and saved() == {} and networkd.calls == 1


def test_close_wakes_and_stops_the_worker():
  networkd = FakeNetworkd(profile("Home", HOME), ssid="Home", connected=True)
  quiet = wifi.QuietWifi(networkd)
  quiet((HOME,))
  assert quiet.worker is not None and quiet.worker.is_alive()
  quiet.close()
  assert not quiet.worker.is_alive() and not networkd.connected
