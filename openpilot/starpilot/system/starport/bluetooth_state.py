"""Bluetooth adapter, known devices and the chosen car for every StarPort log bundle."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from openpilot.starpilot.system import services

ADAPTER_FIELDS = ("Address", "Powered", "Discoverable", "Pairable", "Discovering", "Class", "UUIDs")
DEVICE_FIELDS = ("Paired", "Bonded", "Trusted", "Blocked", "Connected", "LegacyPairing", "ServicesResolved", "Class", "Icon", "UUIDs")
MAX_DEVICES = 32
JOURNAL_LINES = 300


def _plain(value):
  if isinstance(value, dict) and set(value) == {"type", "data"}:
    return _plain(value["data"])
  if isinstance(value, dict):
    return {key: _plain(item) for key, item in value.items()}
  if isinstance(value, list):
    return [_plain(item) for item in value]
  return value


def _text(run: Callable, args: list[str], timeout: float) -> str:
  result = run(args, capture_output=True, timeout=timeout, check=False)
  return result.stdout.decode("utf-8", errors="replace")


def objects(run: Callable = subprocess.run) -> dict:
  if services.runit():  # no busctl
    from openpilot.starpilot.bluetooth.owner import BlueZ, BluetoothRejected, BluetoothUnavailable
    try:
      client = BlueZ()
      try:
        return client._objects(timeout=3)
      finally:
        client.close()
    except (BluetoothRejected, BluetoothUnavailable) as error:
      raise ValueError(str(error)) from error
  raw = _text(run, ["busctl", "--system", "--json=short", "call", "org.bluez", "/", "org.freedesktop.DBus.ObjectManager",
                    "GetManagedObjects"], 3)
  data = _plain(json.loads(raw))
  return data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}


def receiver_kind(config: dict) -> str:
  return "adapter" if config.get("car_type") == "adapter" else "car"


def roles(config: dict) -> dict[str, str]:
  return {address: role for role, address in ((f"starport {receiver_kind(config)}", str(config.get("receiver_address") or "").upper()),
                                               ("starport companion", str(config.get("companion_address") or "").upper())) if address}


def devices(found: dict, config: dict) -> tuple[dict, list[dict]]:
  chosen = roles(config)
  names = {str(config.get("receiver_address") or "").upper(): config.get("receiver_name") or "",
           str(config.get("companion_address") or "").upper(): config.get("companion_name") or ""}
  adapter, rows = {}, []
  for interfaces in found.values():
    if not isinstance(interfaces, dict):
      continue
    props = interfaces.get("org.bluez.Adapter1")
    if isinstance(props, dict) and not adapter:
      adapter = {key: props[key] for key in ADAPTER_FIELDS if key in props}
    props = interfaces.get("org.bluez.Device1")
    if not isinstance(props, dict):
      continue
    address = str(props.get("Address", "")).upper()
    row = {"address": address, **{key: props[key] for key in DEVICE_FIELDS if key in props}}
    if address in chosen:
      row["role"], row["name"] = chosen[address], names.get(address, "")
    rows.append(row)
  rows.sort(key=lambda row: ("role" not in row, not row.get("Connected"), not row.get("Paired"), row["address"]))
  return adapter, rows[:MAX_DEVICES]


def chosen_car(config: dict, run: Callable = subprocess.run) -> dict | None:
  """BlueZ's view of the chosen car (or adapter): None when none is chosen, {} when BlueZ no longer knows it."""
  if not config.get("receiver_address"):
    return None
  _, rows = devices(objects(run), config)
  return next((row for row in rows if row.get("role") in ("starport car", "starport adapter")), {})


def collect(config: dict, run: Callable = subprocess.run) -> dict:
  def guarded(read):
    try:
      return read()
    except (OSError, subprocess.SubprocessError, ValueError) as error:
      return error

  journal = [*services.journal(), "--no-pager", "-q", "-o", "short-iso-precise", "--since", "-12h", "-n", str(JOURNAL_LINES), "-u", "bluetooth"]
  with ThreadPoolExecutor(max_workers=3) as pool:
    found, rfkill, log = (pool.submit(guarded, read) for read in (
      lambda: objects(run), lambda: _text(run, ["rfkill", "list", "bluetooth"], 2), lambda: _text(run, journal, 3)))
    found, rfkill, log = found.result(), rfkill.result(), log.result()
  state: dict = {"chosen": {role: address for address, role in roles(config).items()}}
  if isinstance(found, Exception):
    state["error"] = f"BlueZ unavailable: {type(found).__name__}"
  else:
    state["adapter"], state["devices"] = devices(found, config)
  state["rfkill"] = rfkill.splitlines() if isinstance(rfkill, str) else f"unavailable: {type(rfkill).__name__}"
  state["bluetoothLog"] = log.splitlines() if isinstance(log, str) else f"unavailable: {type(log).__name__}"
  return state
