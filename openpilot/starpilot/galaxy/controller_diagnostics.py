"""Capture the USB and Bluetooth input inventory without opening any event device."""

from base64 import b64encode
from datetime import UTC, datetime
import hashlib
from io import BytesIO
import json
import re
import secrets
import subprocess
from typing import cast
from zipfile import ZIP_DEFLATED, ZipFile

from openpilot.starpilot.controllers import input as controller_input
from openpilot.starpilot.controllers.transport import ControllerDenied, ControllerInvalid, ControllerUnavailable, request_diagnostics
from openpilot.starpilot.system import services

ADDRESS = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:_-]){5}[0-9A-Fa-f]{2}\b")
BLUEZ_FIELDS = ("Connected", "Paired", "Bonded", "Trusted", "Blocked", "UUID", "Modalias", "WakeAllowed")
LOG_TERMS = re.compile(r"hid|hog|uhid|input|keyboard|remote", re.IGNORECASE)
MAX_LOG_LINES = 60


def _mask(salt: bytes, value: str) -> str:
  return f"masked-{hashlib.sha256(salt + value.encode()).hexdigest()[:8]}" if value else ""


def _scrub(text: str, salt: bytes, names: set[str]) -> str:
  text = ADDRESS.sub(lambda match: _mask(salt, match[0].upper()), text)
  for name in sorted(names, key=len, reverse=True):
    text = text.replace(name, _mask(salt, name))
  return text[:240]


def _descriptor(device) -> dict:
  try:
    with open(device.resolve().parent.parent / "report_descriptor", "rb") as descriptor:
      raw = descriptor.read(16384)
  except OSError:
    return {}
  return {"length": len(raw), "sha256": hashlib.sha256(raw).hexdigest()[:12]}


def controller_input_report(salt: bytes | None = None):
  """Include interfaces filtered out of Attached Controllers and mask device names per report."""
  devices = []
  identities = []
  salt = salt or secrets.token_bytes(8)
  truncated = False
  for entry in sorted(controller_input.SYS_ROOT.iterdir()):
    if not controller_input.EVENT_NAME.fullmatch(entry.name):
      continue
    device = entry / 'device'
    match = controller_input.MODALIAS.match(controller_input._text(device / 'modalias'))
    if match is None or int(match[1], 16) not in controller_input.EXTERNAL_BUSES:
      continue
    if len(devices) == controller_input.MAX_CANDIDATES:
      truncated = True
      break
    node = controller_input.DEV_ROOT / entry.name
    identity = controller_input._inspect(node)
    if identity is not None:
      identities.append(identity)
    name = controller_input._text(device / 'name')
    uniq = controller_input._text(device / 'uniq')
    devices.append({
      'event': entry.name,
      'name': _mask(salt, name),
      'inputId': match[0],
      'uniqPresent': bool(uniq),
      'address': _mask(salt, uniq.upper()) if ADDRESS.fullmatch(uniq) else '',
      'hidParent': device.resolve().parent.parent.name,
      'reportDescriptor': _descriptor(device),
      'properties': controller_input._text(device / 'properties'),
      'capabilities': {key: controller_input._text(device / 'capabilities' / key) for key in ('ev', 'key', 'rel', 'abs')},
      'discovery': 'eligible' if identity else 'filtered',
      'eventNodePresent': node.exists(),
    })
  allowed = controller_input.allowed_identities(identities)
  groups = {}
  for identity in identities:
    groups.setdefault(identity.device_id, []).append(identity.path.name)
  for row in devices:
    events = next((events for events in groups.values() if row['event'] in events and len(events) > 1), None)
    if events is not None:
      row['matchingEvents'] = events
      if controller_input.DEV_ROOT / cast(str, row['event']) not in allowed:
        row['discovery'] = 'duplicate identity'
  return {'externalInputInterfaces': devices, 'truncated': truncated}


def _names_and_addresses():
  names, addresses = set(), set()
  for entry in controller_input.SYS_ROOT.glob('event*'):
    device = entry / 'device'
    if name := controller_input._text(device / 'name'):
      names.add(name)
    uniq = controller_input._text(device / 'uniq').upper()
    if ADDRESS.fullmatch(uniq):
      addresses.add(uniq)
  return names, addresses


def _paired_names(run):
  try:
    result = run(['bluetoothctl', 'devices'], capture_output=True, timeout=2, check=False)
    lines = result.stdout.decode('utf-8', errors='replace').splitlines()
  except (OSError, subprocess.SubprocessError):
    return set()
  return {parts[2].strip() for line in lines if len(parts := line.split(' ', 2)) == 3 and parts[0] == 'Device' and parts[2].strip()}


def _bluetooth_devices(addresses, salt, names, run):
  rows = []
  for address in sorted(addresses)[:8]:
    try:
      result = run(['bluetoothctl', 'info', address], capture_output=True, timeout=2, check=False)
      lines = result.stdout.decode('utf-8', errors='replace').splitlines()
    except (OSError, subprocess.SubprocessError):
      lines = []
    fields = [_scrub(line.strip(), salt, names) for line in lines if line.strip().split(':', 1)[0] in BLUEZ_FIELDS]
    rows.append({'address': _mask(salt, address), 'info': fields[:40] or ['unavailable']})
  return rows


def _journal(args, salt, names, run):
  try:
    result = run([*services.journal(), '--no-pager', '--quiet', '--since', '-2h', '-n', '400', '-o', 'short-iso', *args],
                 capture_output=True, timeout=3, check=False)
    lines = result.stdout.decode('utf-8', errors='replace').splitlines()
  except (OSError, subprocess.SubprocessError):
    return ['unavailable']
  return [_scrub(line, salt, names) for line in lines if LOG_TERMS.search(line)][-MAX_LOG_LINES:]


def _reader_state():
  try:
    return request_diagnostics(timeout=1.5)
  except (ControllerUnavailable, ControllerDenied, ControllerInvalid) as error:
    return {'unavailable': str(error)[:160]}


def controller_capture(*, run=subprocess.run, reader_state=_reader_state):
  salt = secrets.token_bytes(8)
  names, addresses = _names_and_addresses()
  names |= _paired_names(run)
  report = {'schemaVersion': 2, 'capturedAt': datetime.now(UTC).isoformat(timespec='seconds'), **controller_input_report(salt)}
  report['reader'] = reader_state()
  report['bluetoothDevices'] = _bluetooth_devices(addresses, salt, names, run)
  report['bluetoothServiceLog'] = _journal(['-u', 'bluetooth'], salt, names, run)
  report['kernelLog'] = _journal(['-k'], salt, names, run)
  output = BytesIO()
  with ZipFile(output, 'w', compression=ZIP_DEFLATED) as archive:
    archive.writestr('bluetooth-log.json', json.dumps(report, indent=2) + '\n')
  return {'schemaVersion': 1, 'zipBase64': b64encode(output.getvalue()).decode('ascii')}
