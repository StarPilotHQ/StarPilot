from openpilot.starpilot.system.starport import device_health


def test_wireless_link_reads_quality_signal_and_noise(monkeypatch):
  text = "Inter-| sta-|   Quality   |\n face | tus | link level noise |\n wlan0: 0000   58.  -52.  -256.        0\n"
  monkeypatch.setattr(device_health, "_read", lambda path: text if path == "/proc/net/wireless" else None)
  assert device_health.wireless_link() == {"wifi_link": 58, "wifi_dbm": -52, "wifi_noise": -256}
  assert device_health.wireless_link("wlan1") == {}


def test_wireless_link_drops_a_row_the_driver_leaves_at_zero(monkeypatch):
  text = " wlan0: 0000    0     0     0        0      0      0      0      0        0\n"
  monkeypatch.setattr(device_health, "_read", lambda path: text)
  assert device_health.wireless_link() == {}


def test_sample_leaves_out_what_the_device_does_not_have(monkeypatch):
  monkeypatch.setattr(device_health, "_read", lambda path: "0.75 0.5 0.4 1/200 99\n" if path == "/proc/loadavg" else None)
  monkeypatch.setattr(device_health.glob, "glob", lambda pattern: [])
  assert device_health.sample() == {"load1": 0.75}


def test_a_zone_stuck_at_its_placeholder_is_not_the_hottest(monkeypatch):
  readings = {"/z0/temp": "125000\n", "/z1/temp": "61900\n", "/z2/temp": "47500\n", "/z3/temp": "-273000\n"}
  monkeypatch.setattr(device_health, "_read", lambda path: readings.get(path))
  monkeypatch.setattr(device_health.glob, "glob", lambda pattern: list(readings) if "thermal" in pattern else [])
  assert device_health.sample()["temp_max_c"] == 61.9
  readings.pop("/z1/temp"), readings.pop("/z2/temp")
  assert "temp_max_c" not in device_health.sample()
