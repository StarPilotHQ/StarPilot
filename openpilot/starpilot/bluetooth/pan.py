"""Connect a paired iPhone hotspot through BlueZ and networkd."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import threading
import time
import uuid
from typing import Any

from jeepney import DBusAddress, new_method_call
from jeepney.io.threading import DBusRouter, open_dbus_connection
from jeepney.low_level import MessageType

from openpilot.starpilot.bluetooth.owner import (
  ADAPTER, BLUEZ, DEVICE, BluetoothRejected, BluetoothUnavailable, normalized_address,
)
from openpilot.starpilot.bluetooth.radio_preference import RadioPreference
from openpilot.starpilot.galaxy.hotspot import atomic_json
from openpilot.starpilot.system.networkd_client import NetworkdClient

NAP_UUID = '00001116-0000-1000-8000-00805f9b34fb'
IAP2_UUID = '00000000-deca-fade-deca-deafdecacafe'
NETWORK1_IFACE = 'org.bluez.Network1'

OBJECT_MANAGER = 'org.freedesktop.DBus.ObjectManager'
DBUS_PATH = '/org/freedesktop/DBus'
DBUS_IFACE = 'org.freedesktop.DBus'

STATUS_PATH = Path('/dev/shm/starpilot-bt-pan.json')
BNEP_PROC = Path('/proc/net/bnep')
DEFAULT_CONFIG = {'version': 1, 'enabled': False, 'address': '', 'profileUuid': ''}

BACKOFF_SECONDS = (5.0, 10.0, 20.0, 40.0, 60.0, 120.0, 300.0)
RECONCILE_INTERVAL_S = 2.0
ADDRESS_TIMEOUT_S = 45.0
HEALTH_PROBE_INTERVAL_S = 15.0
HEALTH_FAIL_THRESHOLD = 2
LEASE_SECONDS = 35.0
IGNORED_PRIMARY_PREFIXES = ('lo', 'spuplink', 'galaxy', 'aa', 'bnep')
UPLINK_PREFIXES = (('wlan', 'wifi'), ('ppp', 'cellular'), ('wwan', 'cellular'), ('rmnet', 'cellular'))
UPLINK_NAMES = {'wifi': 'Wi-Fi', 'cellular': 'Cellular'}
MAX_FAILED_ATTEMPTS = len(BACKOFF_SECONDS) + 1
GIVEN_UP_RETRY_S = 3600.0
GIVEN_UP_DETAIL = ('Personal Hotspot kept refusing. Turn on Allow Others to Join on your iPhone; '
                   + 'the comma asks again within the hour, on the next drive or when the iPhone reconnects.')
OUTRANKED_DOWN_CHECKS = 2

_STATUS_CACHE: dict[str, tuple[tuple[int, int, int], dict[str, Any]]] = {}
_OWNER_LOCK = threading.Lock()
_ACTIVE_OWNER: BluetoothPanOwner | None = None


def bnep_supported(path: Path = BNEP_PROC) -> bool:
  """Check kernel support for Bluetooth network interfaces."""
  return path.exists()


def is_pan_interface(interface: str | None) -> bool:
  return isinstance(interface, str) and interface.startswith('bnep') and interface[4:].isascii() and interface[4:].isdigit()


def _bounded_json(path: Path, limit: int = 16384) -> dict[str, Any]:
  from openpilot.starpilot.system.starport.compat_report import read_log
  data = json.loads(read_log(path, limit))
  if type(data) is not dict:
    raise ValueError('JSON state must be an object')
  return data


def _read_cached_status(path: Path = STATUS_PATH) -> dict[str, Any] | None:
  try:
    st = os.lstat(path)
    key = (st.st_ino, st.st_mtime_ns, st.st_size)
    cached = _STATUS_CACHE.get(str(path))
    if cached is None or cached[0] != key:
      cached = (key, _bounded_json(path))
      _STATUS_CACHE[str(path)] = cached
    return cached[1]
  except (OSError, ValueError):
    _STATUS_CACHE.pop(str(path), None)
    return None


def _fresh(state: dict[str, Any] | None, now: float) -> bool:
  if state is None:
    return False
  updated = state.get('updated')
  return isinstance(updated, (int, float)) and not isinstance(updated, bool) and now - LEASE_SECONDS < updated <= now


def pan_uplink_active(path: Path = STATUS_PATH, clock: Callable[[], float] = time.monotonic) -> bool:
  """True while Bluetooth PAN is carrying default internet traffic and verified healthy."""
  state = _read_cached_status(path)
  return bool(state and _fresh(state, clock()) and is_pan_interface(state.get('interface')) and
              state.get('carryingDefault') is True and state.get('internetOk') is True)


def pan_interface_unhealthy(interface: str, path: Path | None = None, clock: Callable[[], float] = time.monotonic) -> bool:
  """True when the given bnep interface has a fresh status reporting internet failure."""
  if not is_pan_interface(interface):
    return False
  state = _read_cached_status(STATUS_PATH if path is None else path)
  return bool(state and _fresh(state, clock()) and state.get('interface') == interface and state.get('internetOk') is False)


def pan_carries_default_route() -> bool:
  if not bnep_supported():
    return False
  from openpilot.common.hardware.comma.hardware import get_default_route_iface
  try:
    return is_pan_interface(get_default_route_iface())
  except (OSError, ValueError, IndexError):
    return False


def uplink_kind(interface: str) -> str | None:
  """Classify Wi-Fi and cellular routes."""
  return next((kind for prefix, kind in UPLINK_PREFIXES if interface.startswith(prefix)), None)


def read_uplink_order() -> list[str]:
  """The Networks page ranking of Wi-Fi, cellular and the Bluetooth hotspot, best first."""
  from openpilot.starpilot.galaxy.network_prefs import read_prefs
  return list(read_prefs()['order'])


def config_path(root: Path | None = None) -> Path:
  from openpilot.starpilot.storage import starpilot_storage_root
  base = starpilot_storage_root() if root is None else Path(root)
  return base / 'bluetooth-pan.json'


@contextmanager
def config_write_lock(path: Path):
  path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
  fd = os.open(path.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
  try:
    fcntl.flock(fd, fcntl.LOCK_EX)
    yield
  finally:
    os.close(fd)


def validate_config(data: Any) -> dict[str, Any]:
  if type(data) is not dict or set(data) != set(DEFAULT_CONFIG):
    raise ValueError('Invalid Bluetooth PAN config')
  if type(data.get('version')) is not int or data['version'] != 1 or type(data.get('enabled')) is not bool:
    raise ValueError('Invalid Bluetooth PAN config')
  address = data.get('address', '')
  profile_uuid = data.get('profileUuid', '')
  if not isinstance(address, str) or not isinstance(profile_uuid, str):
    raise ValueError('Invalid Bluetooth PAN config')
  if data['enabled']:
    address = normalized_address(address)
    profile_uuid = str(uuid.UUID(profile_uuid))
  else:
    if address:
      address = normalized_address(address)
    if profile_uuid:
      profile_uuid = str(uuid.UUID(profile_uuid))
  return {'version': 1, 'enabled': data['enabled'], 'address': address, 'profileUuid': profile_uuid}


def read_config(root: Path | None = None) -> dict[str, Any]:
  try:
    return validate_config(_bounded_json(config_path(root)))
  except (OSError, ValueError):
    return dict(DEFAULT_CONFIG)


def _unwrap(value: Any) -> Any:
  if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], str):
    return _unwrap(value[1])
  if isinstance(value, dict):
    return {key: _unwrap(item) for key, item in value.items()}
  if isinstance(value, list):
    return [_unwrap(item) for item in value]
  return value


class PanBus:
  """Own one BlueZ Network1 connection and its networkd lease."""

  def __init__(self) -> None:
    self._dbus_lock = threading.Lock()
    self.router: DBusRouter | None = None
    self.network = NetworkdClient()
    self.peer_path = ''
    self.interface = ''
    self.preferred = False

  def _close_router(self) -> None:
    router, self.router = self.router, None
    if router is not None:
      try:
        router.close()
      finally:
        router.conn.close()

  def close(self) -> None:
    try:
      self.disconnect()
    finally:
      with self._dbus_lock:
        self._close_router()

  def _call(self, service: str, path: str, interface: str, method: str,
            signature: str | None = None, body: tuple = (), timeout: float = 5.0) -> tuple:
    address = DBusAddress(path, bus_name=service, interface=interface)
    message = new_method_call(address, method, signature, body) if signature else new_method_call(address, method)
    with self._dbus_lock:
      try:
        if self.router is None:
          self.router = DBusRouter(open_dbus_connection(bus='SYSTEM'))
        reply = self.router.send_and_get_reply(message, timeout=timeout)
      except (OSError, RuntimeError) as error:
        self._close_router()
        raise BluetoothUnavailable('System D-Bus is unavailable') from error
    if reply.header.message_type == MessageType.error:
      raise BluetoothUnavailable('Bluetooth network operation failed')
    return tuple(reply.body or ())

  def bluez_owner(self) -> str:
    return str(self._call('org.freedesktop.DBus', DBUS_PATH, DBUS_IFACE, 'GetNameOwner', 's', (BLUEZ,), timeout=3.0)[0])

  def bluez_state(self) -> dict[str, Any]:
    objects = _unwrap(self._call(BLUEZ, '/', OBJECT_MANAGER, 'GetManagedObjects', timeout=5.0)[0])
    adapter_path = ''
    adapter_props: dict[str, Any] = {}
    for path, interfaces in objects.items():
      if ADAPTER in interfaces:
        adapter_path = path
        adapter_props = interfaces[ADAPTER]
        break
    devices: dict[str, dict[str, Any]] = {}
    for path, interfaces in objects.items():
      if DEVICE not in interfaces:
        continue
      props = interfaces[DEVICE]
      try:
        addr = normalized_address(str(props.get('Address', '')))
      except ValueError:
        continue
      net = interfaces.get(NETWORK1_IFACE, {})
      uuids = tuple(str(u).lower() for u in props.get('UUIDs', ()))
      name = str(props.get('Alias') or props.get('Name') or addr).strip()[:80]
      devices[addr] = {
        'path': path,
        'name': name or addr,
        'paired': props.get('Paired') is True,
        'connected': props.get('Connected') is True,
        'blocked': props.get('Blocked') is True,
        'uuids': uuids,
        'has_nap': NAP_UUID in uuids,
        'network_connected': net.get('Connected') is True,
      }
    return {
      'adapter_path': adapter_path,
      'powered': adapter_props.get('Powered') is True,
      'devices': devices,
    }

  def connect(self, path: str) -> None:
    interface, = self._call(BLUEZ, path, NETWORK1_IFACE, 'Connect', 's', ('nap',), timeout=20.0)
    self.peer_path, self.interface = path, interface
    if not isinstance(interface, str) or not is_pan_interface(interface):
      self.disconnect()
      raise BluetoothUnavailable('BlueZ did not provide a Bluetooth network interface')

  def reset_link(self) -> None:
    self.network.close()
    self.peer_path = self.interface = ''
    self.preferred = False

  def disconnect(self) -> None:
    self.network.close()
    self.preferred = False
    if self.peer_path:
      self._call(BLUEZ, self.peer_path, NETWORK1_IFACE, 'Disconnect')
    self.reset_link()

  def lease(self, preferred: bool) -> dict:
    if not self.interface:
      return {}
    lease = self.network.request('pan', self.interface, preferred).get('pan')
    if not isinstance(lease, dict) or lease.get('iface') != self.interface or lease.get('owned') is not True:
      raise OSError('networkd did not accept the Bluetooth interface')
    self.preferred = preferred
    return lease


def read_default_routes(run: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
  try:
    proc = run(['ip', '-j', '-4', 'route', 'show', 'table', 'main'], capture_output=True, text=True, timeout=3)
    if proc.returncode != 0:
      return []
    rows = json.loads(proc.stdout or '[]')
    return [row for row in rows if isinstance(row, dict) and row.get('dst') == 'default' and isinstance(row.get('dev'), str)]
  except (OSError, ValueError, TypeError, subprocess.SubprocessError):
    return []


def effective_interface() -> str:
  try:
    result = subprocess.run(['ip', '-j', '-4', 'route', 'get', '1.1.1.1'], capture_output=True,
                            text=True, check=True, timeout=3)
    routes = json.loads(result.stdout)
    return routes[0]['dev'] if routes else ''
  except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
    return ''


def probe_tcp(interface: str, timeout: float = 1.0) -> bool:
  if not interface:
    return False
  so_bindtodevice = getattr(socket, 'SO_BINDTODEVICE', 25)
  for address in ('1.1.1.1', '8.8.8.8'):
    try:
      with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.setsockopt(socket.SOL_SOCKET, so_bindtodevice, interface.encode('ascii') + b'\x00')
        sock.connect((address, 443))
      return True
    except OSError:
      continue
  return False


def _build_dns_query(domain: str = 'example.com') -> tuple[int, bytes]:
  txid = int.from_bytes(os.urandom(2), 'big')
  header = struct.pack('!HHHHHH', txid, 0x0100, 1, 0, 0, 0)
  qname = b''.join(bytes([len(part)]) + part.encode('ascii') for part in domain.split('.')) + b'\x00'
  return txid, header + qname + struct.pack('!HH', 1, 1)


def probe_dns(interface: str, nameservers: list[str], timeout: float = 1.0) -> bool:
  if not interface:
    return False
  targets: list[str] = []
  for ns in nameservers:
    try:
      addr = ipaddress.ip_address(ns)
      if addr.version == 4:
        targets.append(str(addr))
    except ValueError:
      continue
  if not targets:
    targets = ['1.1.1.1', '8.8.8.8']
  so_bindtodevice = getattr(socket, 'SO_BINDTODEVICE', 25)
  txid, query = _build_dns_query()
  for target in targets[:3]:
    try:
      with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.setsockopt(socket.SOL_SOCKET, so_bindtodevice, interface.encode('ascii') + b'\x00')
        sock.sendto(query, (target, 53))
        response, _ = sock.recvfrom(512)
      if len(response) >= 12:
        resp_txid, flags = struct.unpack('!HH', response[:4])
        rcode = flags & 0x0F
        if resp_txid == txid and (flags & 0x8000) and rcode in (0, 3):
          return True
    except OSError:
      continue
  return False


def _primary_routes(routes: list[dict[str, Any]]) -> list[dict[str, Any]]:
  return [
    row for row in routes
    if row.get('dst', 'default') == 'default' and row.get('dev') and
    not any(str(row['dev']).startswith(prefix) for prefix in IGNORED_PRIMARY_PREFIXES)
  ]


class _Superseded(Exception):
  pass


class BluetoothPanOwner:
  """Manage one opt-in iPhone hotspot."""

  def __init__(self, parked: Callable[[], bool], *, root: Path | None = None, status_path: Path = STATUS_PATH,
               radio_preference: RadioPreference | None = None, bus_factory: Callable[[], PanBus] = PanBus,
               routes_reader: Callable[[], list[dict[str, Any]]] = read_default_routes,
               route_interface: Callable[[], str] = effective_interface,
               probe_tcp_fn: Callable[[str], bool] = probe_tcp, probe_dns_fn: Callable[[str, list[str]], bool] = probe_dns,
               clock: Callable[[], float] = time.monotonic, log: Callable[..., None] | None = None,
               supported: Callable[[], bool] = bnep_supported, uplink_order: Callable[[], list[str]] = read_uplink_order) -> None:
    self.parked, self.root, self.status_path = parked, root, status_path
    self.radio_preference = radio_preference if radio_preference is not None else RadioPreference()
    self.bus_factory, self.supported, self.clock = bus_factory, supported, clock
    self.routes_reader, self.route_interface, self.uplink_order = routes_reader, route_interface, uplink_order
    self.probe_tcp_fn, self.probe_dns_fn = probe_tcp_fn, probe_dns_fn
    self._log = log
    self._lock = threading.RLock()
    self._reconcile_lock = threading.Lock()
    self._wake, self._stop = threading.Event(), threading.Event()
    self._thread: threading.Thread | None = None
    self._bus: PanBus | None = None
    self._bluez_owner = ''
    self._config = read_config(root)
    self._generation = 0
    self._reconcile_error = ''
    self._outranked_down_checks = 0
    self._peer_was_connected = False
    self._was_parked = True
    self._reset_attempts()
    self._reset_health()
    self._state = self._build_state('waiting_phone' if self._config['enabled'] else 'disabled')

  def _emit_log(self, event: str, **fields: Any) -> None:
    if self._log is not None:
      self._log(event, **fields)
    else:
      from openpilot.common.swaglog import cloudlog
      cloudlog.event(event, **fields)

  def _build_state(self, state: str, *, peer_name: str = '', interface: str = '', internet_ok: bool = False,
                   carrying_default: bool = False, error_code: str | None = None, detail: str = '',
                   retrying: bool = False) -> dict[str, Any]:
    return {
      **self._config, 'state': state, 'peerName': peer_name, 'connected': bool(interface), 'interface': interface,
      'internetOk': internet_ok, 'carryingDefault': carrying_default, 'errorCode': error_code, 'detail': detail, 'retrying': retrying,
      'parked': bool(self.parked()), 'supported': bool(self.supported()),
    }

  def _publish(self, state: str, **fields: Any) -> dict[str, Any]:
    self._state = self._build_state(state, **fields)
    status = {key: self._state[key] for key in ('version', 'enabled', 'state', 'connected', 'internetOk',
                                                'carryingDefault', 'interface', 'errorCode')}
    atomic_json(self.status_path, {**status, 'updated': self.clock()}, mode=0o644)
    return dict(self._state)

  def _save_config(self, config: dict[str, Any]) -> None:
    validated = validate_config(config)
    path = config_path(self.root)
    with config_write_lock(path):
      atomic_json(path, validated)
    self._config = validated
    self._generation += 1
    self._reset_attempts()
    self._reset_health()
    self._outranked_down_checks = 0
    self._peer_was_connected = False
    self._was_parked = bool(self.parked())
    self._wake.set()

  def _reset_attempts(self) -> None:
    self._failed_attempts = 0
    self._next_attempt_at = 0.0
    self._gave_up_at: float | None = None
    self._last_error_code: str | None = None

  def _reset_health(self) -> None:
    self._connecting_since: float | None = None
    self._last_probe_at: float | None = None
    self._health_fail_streak = 0
    self._internet_ok = False

  def _client(self) -> PanBus:
    if self._bus is None:
      self._bus = self.bus_factory()
    return self._bus

  def start(self) -> None:
    with self._lock:
      if self._thread is not None and self._thread.is_alive():
        return
      self._stop.clear()
      with _OWNER_LOCK:
        global _ACTIVE_OWNER
        _ACTIVE_OWNER = self
      self._thread = threading.Thread(target=self._run, name='bluetooth-pan', daemon=True)
      self._thread.start()

  def stop(self) -> None:
    self._stop.set()
    self._wake.set()
    if (worker := self._thread) is not None:
      worker.join(timeout=3.0)
    else:
      self._cleanup()

  def close(self) -> None:
    with _OWNER_LOCK:
      global _ACTIVE_OWNER
      if _ACTIVE_OWNER is self:
        _ACTIVE_OWNER = None
    self.stop()

  def _cleanup(self) -> None:
    with self._reconcile_lock, self._lock:
      try:
        if (bus := self._bus) is not None:
          self._bus = None
          bus.close()
      except (BluetoothUnavailable, OSError, RuntimeError):
        self._emit_log('bt_pan_close_failed')
      finally:
        self._clear_status()

  def _clear_status(self) -> None:
    try:
      self.status_path.unlink(missing_ok=True)
    except OSError:
      self._emit_log('bt_pan_clear_status_failed')

  def _run(self) -> None:
    try:
      while not self._stop.is_set():
        self._wake.clear()
        delay: float | None = RECONCILE_INTERVAL_S
        try:
          state = self.reconcile_once()
          self._reconcile_error = ''
          with self._lock:
            if not self._config['enabled'] and not (self._bus and self._bus.peer_path):
              delay = None
            elif state['connected'] or (state['state'] == 'standby' and not self._outranked_down_checks):
              delay = HEALTH_PROBE_INTERVAL_S
        except (BluetoothUnavailable, RuntimeError, OSError, ValueError) as error:
          with self._lock:
            if type(error).__name__ != self._reconcile_error:
              self._reconcile_error = type(error).__name__
              self._emit_log('bt_pan_reconcile_error', error=self._reconcile_error)
            self._state = self._build_state('error', error_code='service_unavailable')
            self._clear_status()
        if not self._stop.is_set():
          self._wake.wait(delay)
    finally:
      self._cleanup()

  def snapshot(self) -> dict[str, Any]:
    with self._lock:
      return dict(self._state, parked=bool(self.parked()), supported=bool(self.supported()))

  def enable(self, address: str) -> dict[str, Any]:
    address = normalized_address(address)
    with self._lock:
      if self._stop.is_set() or not self.parked():
        raise BluetoothRejected('Park before enabling Bluetooth hotspot', code='park_required')
      if not self.supported():
        raise BluetoothRejected('This comma cannot use a Bluetooth hotspot', code='unsupported')
      bluez = self._client().bluez_state()
      peer = bluez['devices'].get(address)
      if peer is None or not peer['paired']:
        raise BluetoothRejected('Pair this device before enabling Bluetooth hotspot', code='not_paired')
      if not peer['path'].startswith(bluez['adapter_path'] + '/'):
        raise BluetoothRejected('Device is on another Bluetooth adapter', code='changed')
      if IAP2_UUID not in peer['uuids']:
        raise BluetoothRejected('Select a paired iPhone', code='not_iphone')
      if self._stop.is_set() or not self.parked():
        raise BluetoothRejected('Park before enabling Bluetooth hotspot', code='park_required')
      same_peer = self._config['address'] == address
      profile_uuid = self._config['profileUuid'] if same_peer else str(uuid.uuid4())
      self._save_config(dict(DEFAULT_CONFIG, enabled=True, address=address, profileUuid=profile_uuid))
      self._emit_log('bt_pan_enabled', has_address=True)
      return self._publish('connecting', peer_name=peer['name'])

  def disable(self) -> dict[str, Any]:
    with self._lock:
      self._save_config(dict(DEFAULT_CONFIG))
      return self._publish('disabled')

  def retry(self) -> dict[str, Any]:
    with self._lock:
      if not self._config['enabled']:
        raise BluetoothRejected('Bluetooth hotspot is not enabled', code='not_enabled')
      self._generation += 1
      self._reset_attempts()
      self._reset_health()
      self._wake.set()
      return self._publish('connecting', peer_name=self._state['peerName'])

  def forget_peer(self, address: str) -> None:
    target = normalized_address(address)
    with self._lock:
      if self._config['address'] == target:
        self.disable()

  def _advance_backoff(self, code: str, detail: str, peer_name: str) -> dict[str, Any]:
    delay = BACKOFF_SECONDS[min(self._failed_attempts, len(BACKOFF_SECONDS) - 1)]
    self._next_attempt_at = self.clock() + delay
    self._failed_attempts += 1
    self._last_error_code = code
    return self._publish('error', peer_name=peer_name, error_code=code, detail=detail, retrying=True)

  def _probe_pan_health(self, iface: str, nameservers: list[str], read) -> bool:
    now = self.clock()
    if self._last_probe_at is not None and 0 <= now - self._last_probe_at < HEALTH_PROBE_INTERVAL_S:
      return self._internet_ok
    healthy = bool(read(self.probe_tcp_fn, iface) and read(self.probe_dns_fn, iface, nameservers))
    self._last_probe_at = now
    self._health_fail_streak = 0 if healthy else self._health_fail_streak + 1
    self._internet_ok = healthy or (self._internet_ok and self._health_fail_streak < HEALTH_FAIL_THRESHOLD)
    return self._internet_ok

  def _outranked_by(self, read) -> str:
    order = read(self.uplink_order)
    rank = order.index('bluetooth')
    primary = _primary_routes(read(self.routes_reader))
    above = {route['dev'] for route in primary if uplink_kind(route['dev']) not in order[rank:]}
    working = next((dev for dev in sorted(above) if read(self.probe_tcp_fn, dev)), '')
    if working or not above:
      self._outranked_down_checks = 0
      return UPLINK_NAMES.get(uplink_kind(working) or '', 'Another connection') if working else ''
    self._outranked_down_checks = min(self._outranked_down_checks + 1, OUTRANKED_DOWN_CHECKS)
    return 'Another connection' if self._outranked_down_checks < OUTRANKED_DOWN_CHECKS else ''

  def reconcile_once(self) -> dict[str, Any]:
    with self._reconcile_lock, self._lock:
      try:
        return self._reconcile()
      except _Superseded:
        return self.snapshot()

  def _reconcile(self) -> dict[str, Any]:
    saved = read_config(self.root)
    if saved != self._config:
      self._config = saved
      self._generation += 1
      self._reset_attempts()
      self._reset_health()
    generation = self._generation

    def read(fn, *args):
      self._lock.release()
      try:
        result = fn(*args)
      finally:
        self._lock.acquire()
        if generation != self._generation or self._stop.is_set() or read_config(self.root) != self._config:
          self._wake.set()
          raise _Superseded
      return result

    if not self._config['enabled']:
      if (bus := self._bus) is not None and bus.peer_path:
        bluez = read(bus.bluez_state)
        if any(peer['path'] == bus.peer_path and peer['network_connected'] for peer in bluez['devices'].values()):
          read(bus.disconnect)
        else:
          bus.reset_link()
      return self._publish('disabled')
    if not self.supported():
      if self._bus is not None:
        read(self._bus.disconnect)
      return self._publish('error', error_code='unsupported', detail='Bluetooth networking requires an AGNOS update.')

    bus = self._client()
    try:
      bluez_owner = read(bus.bluez_owner)
      bluez = read(bus.bluez_state)
    except (BluetoothUnavailable, RuntimeError, OSError):
      bus.reset_link()
      self._reset_health()
      return self._publish('error', error_code='service_unavailable', detail='Waiting for Bluetooth.')
    if self._bluez_owner and bluez_owner != self._bluez_owner:
      bus.reset_link()
      self._reset_attempts()
      self._reset_health()
    self._bluez_owner = bluez_owner
    if not (self.radio_preference.enabled() and bluez['powered']):
      if bluez['powered'] and bus.peer_path:
        read(bus.disconnect)
      else:
        bus.reset_link()
      self._reset_attempts()
      self._reset_health()
      return self._publish('radio_off', detail='Bluetooth is turned off.')

    address = self._config['address']
    peer = bluez['devices'].get(address)
    if bus.peer_path and not any(item['path'] == bus.peer_path and item['network_connected'] for item in bluez['devices'].values()):
      bus.reset_link()
    if bus.peer_path and (peer is None or peer['path'] != bus.peer_path or peer['blocked']):
      read(bus.disconnect)
      self._reset_health()
    if peer is None or not peer['path'].startswith(bluez['adapter_path'] + '/'):
      return self._publish('waiting_phone')
    if not peer['paired']:
      self.disable()
      if bus.peer_path:
        read(bus.disconnect)
      return self.snapshot()

    peer_name = peer['name']
    if peer['blocked']:
      return self._publish('waiting_phone', peer_name=peer_name)

    parked, connected = bool(self.parked()), peer['connected']
    if (connected and not self._peer_was_connected) or (not parked and self._was_parked):
      self._reset_attempts()
    self._was_parked, self._peer_was_connected = parked, connected
    if outranked := self._outranked_by(read):
      if bus.peer_path:
        read(bus.disconnect)
      self._reset_health()
      return self._publish('standby', peer_name=peer_name, detail=f'Standing by; {outranked} is in use.')
    if bus.peer_path:
      return self._check_link(bus, peer, read)
    if self._connecting_since is not None:
      self._reset_health()
      if not self._failed_attempts:
        self._emit_log('bt_pan_attempt_dropped', has_address=True)
      return self._advance_backoff('hotspot_unavailable', 'Turn on Allow Others to Join on your iPhone.', peer_name)
    return self._connect(bus, peer, read)

  def _check_link(self, bus: PanBus, peer: dict, read) -> dict[str, Any]:
    name, interface = peer['name'], bus.interface
    now = self.clock()
    if self._connecting_since is None:
      self._connecting_since = now
    try:
      lease = read(bus.lease, bus.preferred)
      if not lease.get('bound'):
        if 0 <= now - self._connecting_since < ADDRESS_TIMEOUT_S:
          return self._publish('connecting', peer_name=name, detail='Waiting for an IP address.')
        read(bus.disconnect)
        self._reset_health()
        return self._advance_backoff('address_failed', 'Could not get an IP address from the iPhone.', name)
      healthy = self._probe_pan_health(interface, lease.get('dns', []), read)
      if healthy != bus.preferred:
        read(bus.lease, healthy)
      carrying = healthy and read(self.route_interface) == interface
    except OSError:
      return self._publish('error', peer_name=name, error_code='service_unavailable', detail='Waiting for networkd.')

    if healthy:
      self._reset_attempts()
      return self._publish('active' if carrying else 'connected', peer_name=name, interface=interface, internet_ok=True,
                           carrying_default=carrying, detail='Carrying internet traffic.' if carrying else 'Waiting for route handoff.')
    return self._publish('error', peer_name=name, interface=interface, error_code='internet_unavailable',
                         detail='Hotspot connected, but internet or DNS is unavailable.')

  def _connect(self, bus: PanBus, peer: dict, read) -> dict[str, Any]:
    now, name = self.clock(), peer['name']
    if self._failed_attempts >= MAX_FAILED_ATTEMPTS:
      if self._gave_up_at is None or now < self._gave_up_at:
        self._gave_up_at = now
      if now - self._gave_up_at < GIVEN_UP_RETRY_S:
        return self._publish('error', peer_name=name, error_code=self._last_error_code, detail=GIVEN_UP_DETAIL)
      self._gave_up_at = None
      self._failed_attempts = MAX_FAILED_ATTEMPTS - 1
      self._next_attempt_at = 0.0
    if now < self._next_attempt_at:
      return self._publish('error', peer_name=name, error_code=self._last_error_code, detail=self._state['detail'], retrying=True)

    bluez = read(bus.bluez_state)
    current = bluez['devices'].get(self._config['address'])
    if not (bluez['powered'] and self.radio_preference.enabled()):
      return self._publish('radio_off', detail='Bluetooth is turned off.')
    if current is None or current['path'] != peer['path'] or not current['paired'] or current['blocked']:
      return self._publish('waiting_phone', peer_name=name)
    if current['network_connected']:
      return self._publish('standby', peer_name=name, detail='Another Bluetooth connection is in use.')
    if not current['has_nap']:
      return self._advance_backoff('hotspot_unavailable', 'Turn on Allow Others to Join on your iPhone.', name)

    try:
      read(bus.connect, current['path'])
    except _Superseded:
      if bus.peer_path:
        bus.disconnect()
      raise
    except (BluetoothUnavailable, RuntimeError, OSError):
      if not self._failed_attempts:
        self._emit_log('bt_pan_activate_failed', has_address=True)
      return self._advance_backoff('hotspot_unavailable', 'Could not connect to Personal Hotspot on this iPhone.', name)
    self._connecting_since = self.clock()
    return self._publish('connecting', peer_name=name)


def forget_saved_peer(address: str, root: Path | None = None) -> None:
  """Clear the saved hotspot when its phone is forgotten."""
  target = normalized_address(address)
  with _OWNER_LOCK:
    owner = _ACTIVE_OWNER
  if owner is not None and root is None:
    owner.forget_peer(target)
    return
  path = config_path(root)
  if not path.parent.exists():
    return
  with config_write_lock(path):
    if read_config(root)['address'] == target:
      atomic_json(path, DEFAULT_CONFIG)
