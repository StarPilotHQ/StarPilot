import io
import json
import zipfile
from types import SimpleNamespace

from openpilot.starpilot.system.starport import bluetooth_state, compat_report

CAR, PHONE = "C4:B7:57:6E:AC:E2", "11:22:33:44:55:66"
OBJECTS = {"type": "a{oa{sa{sv}}}", "data": [{
  "/org/bluez/hci0": {"org.bluez.Adapter1": {"Address": {"type": "s", "data": "39:90:21:64:07:00"}, "Powered": {"type": "b", "data": True},
                                             "Pairable": {"type": "b", "data": False}, "Alias": {"type": "s", "data": "comma-host"}}},
  "/org/bluez/hci0/dev_1": {"org.bluez.Device1": {"Address": {"type": "s", "data": PHONE}, "Name": {"type": "s", "data": "Road Phone"},
                                                  "Paired": {"type": "b", "data": True}, "Connected": {"type": "b", "data": True}}},
  "/org/bluez/hci0/dev_2": {"org.bluez.Device1": {"Address": {"type": "s", "data": CAR}, "Name": {"type": "s", "data": "My Kia"},
                                                  "Paired": {"type": "b", "data": True}, "Bonded": {"type": "b", "data": False}}},
}]}


def run(args, **_):
  text = json.dumps(OBJECTS) if args[0] == "busctl" else "0: hci0: Bluetooth\n" if args[0] == "rfkill" else "bluetoothd: Host is down\n"
  return SimpleNamespace(stdout=text.encode())


def test_collect_marks_the_chosen_car_and_drops_other_names():
  state = bluetooth_state.collect({"receiver_address": CAR.lower(), "receiver_name": "My Kia", "car_type": "builtin"}, run=run)
  assert state["adapter"] == {"Address": "39:90:21:64:07:00", "Powered": True, "Pairable": False}
  assert [row.get("role") for row in state["devices"]] == ["starport car", None]
  assert state["devices"][0]["name"] == "My Kia" and "Road Phone" not in json.dumps(state)
  assert state["rfkill"] == ["0: hci0: Bluetooth"] and state["bluetoothLog"] == ["bluetoothd: Host is down"]


def test_objects_come_from_dbus_without_busctl(monkeypatch):
  from openpilot.starpilot.bluetooth import owner
  asked = []

  class BlueZ:
    def _objects(self, timeout):
      asked.append(timeout)
      return {"/org/bluez/hci0": {}}

    def close(self):
      asked.append("closed")

  monkeypatch.setattr(bluetooth_state.services, "runit", lambda: True)
  monkeypatch.setattr(owner, "BlueZ", BlueZ)
  assert bluetooth_state.objects() == {"/org/bluez/hci0": {}} and asked == [3, "closed"]


def test_collect_reports_bluez_unavailable():
  def broken(args, **_):
    raise FileNotFoundError(args[0])
  state = bluetooth_state.collect({}, run=broken)
  assert state["error"] == "BlueZ unavailable: FileNotFoundError" and state["rfkill"].startswith("unavailable")


def test_bundle_carries_bluetooth_without_the_system_snapshot(tmp_path):
  (tmp_path / "config.json").write_text(json.dumps({"receiver_address": CAR}))
  data = compat_report.bundle(tmp_path, tmp_path / "config.json", snapshot=None, bluetooth=lambda config: bluetooth_state.collect(config, run=run))
  with zipfile.ZipFile(io.BytesIO(data)) as archive:
    text = archive.read("bluetooth.json").decode()
  assert CAR not in text and "xx:xx:xx:xx:xx:E2" in text



def test_devices_skips_malformed_interfaces():
  adapter, rows = bluetooth_state.devices({"/a": "bad", "/b": {"org.bluez.Device1": None}, **bluetooth_state._plain(OBJECTS)[0]}, {})
  assert adapter["Powered"] is True and len(rows) == 2
