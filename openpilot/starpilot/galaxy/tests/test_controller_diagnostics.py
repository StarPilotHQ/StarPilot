import base64
from io import BytesIO
import json
from types import SimpleNamespace
from zipfile import ZipFile

from openpilot.starpilot.controllers import input as controller_input
from openpilot.starpilot.galaxy import controller_diagnostics


def test_capture_masks_names_and_addresses(monkeypatch, tmp_path):
  dev, sys = tmp_path / "dev", tmp_path / "sys"
  hid = sys / "hid" / "0005:0E05:0A00.0001"
  for number in (3, 4):
    root = hid / "input" / f"input{number}"
    (root / "capabilities").mkdir(parents=True)
    (root / "modalias").write_text("input:b0005v0E05p0A00e4002")
    (root / "name").write_text("PRC-1")
    (root / "uniq").write_text("aa:bb:cc:dd:ee:ff")
    (root / "capabilities" / "key").write_text("10000000000000 0")
    (root / "properties").write_text("0")
    (sys / f"event{number}").mkdir()
    (sys / f"event{number}" / "device").symlink_to(root)
    (dev / f"event{number}").parent.mkdir(exist_ok=True)
    (dev / f"event{number}").touch()
  (hid / "report_descriptor").write_bytes(b"descriptor")
  monkeypatch.setattr(controller_input, "SYS_ROOT", sys)
  monkeypatch.setattr(controller_input, "DEV_ROOT", dev)
  calls = []

  def run(args, **_):
    calls.append(args[:2])
    if args[:2] == ["bluetoothctl", "devices"]:
      text = "Device 11:22:33:44:55:66 Road Phone\nDevice AA:BB:CC:DD:EE:FF PRC-1\n"
    elif args[0] == "bluetoothctl":
      text = "Connected: yes\nName: PRC-1\nUUID: Human Interface Device (00001812-0000)\n"
    else:
      text = ("2026-12-08 hid-generic 0005:0E05:0A00.0001: input,hidraw0: BLUETOOTH HID v1.00 Keyboard [PRC-1] on AA:BB:CC:DD:EE:FF\n" +
              "2026-12-08 bluetoothd: input remote Road Phone connected\n")
    return SimpleNamespace(stdout=text.encode())

  result = controller_diagnostics.controller_capture(run=run, reader_state=lambda: {"opened": ["event3", "event4"]})
  raw = ZipFile(BytesIO(base64.b64decode(result["zipBase64"]))).read("bluetooth-log.json").decode()
  report = json.loads(raw)
  assert "PRC-1" not in raw and "Road Phone" not in raw and "AA:BB" not in raw.upper()
  assert [row["discovery"] for row in report["externalInputInterfaces"]] == ["eligible", "eligible"]
  assert report["externalInputInterfaces"][0]["hidParent"] == "0005:0E05:0A00.0001"
  assert report["externalInputInterfaces"][0]["reportDescriptor"]["length"] == 10
  assert report["bluetoothDevices"][0]["info"][0] == "Connected: yes"
  assert len(report["bluetoothDevices"][0]["info"]) == 2
  assert report["reader"] == {"opened": ["event3", "event4"]}
  assert len(report["kernelLog"]) == 2
  assert calls == [["bluetoothctl", "devices"], ["bluetoothctl", "info"], ["journalctl", "--no-pager"], ["journalctl", "--no-pager"]]
