"""Saved Wi-Fi order and per-network choices for the Galaxy Networks page.

networkd stays the owner of each saved network; this module only asks it for changes to Wi-Fi profiles.
Cellular profiles, the modem and its routes are never touched: cellular data is switched with the
same CellularDisabled setting the comma's own screen uses.
"""
from __future__ import annotations

from functools import partial
from ipaddress import ip_address, ip_network
import json
import re
import threading
import time
from pathlib import Path
from typing import cast

from openpilot.starpilot.galaxy import hotspot
from openpilot.starpilot.galaxy.hotspot import atomic_json, bounded_json
from openpilot.starpilot.system.networkd_client import HEARD_MAX_AGE_S, NetworkdClient, heard, radio, strength
from openpilot.system.ui.lib.wifi_manager import SecurityType, get_security_type

UPLINKS = ('wifi', 'cellular', 'bluetooth')
DEFAULT = {'order': list(UPLINKS), 'pauseHotspot': False, 'parkedOnly': []}
CELLULAR_FIRST_METRIC = 2000   # above the modem's own default route (1000), so cellular wins while it is up
UUID = re.compile(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')
METERED = {'Auto': 0, 'Metered': 1, 'Unmetered': 2}
MODEM_STATE = Path('/dev/shm/modem')
CAR_INTERFACE = Path('/sys/class/net/aa0')  # StarPort's Android Auto station; wlan0 is left alone while it is up
MAX_NETWORKS = 64
JOIN_WAIT_S = 15
SCAN_WAIT_S = 7.0   # the page stops waiting after 8
HOTSPOT_PAUSE_WAIT_S = 10.0
JOIN_START_DELAY_S = 1.0
JOIN_RUNNING_MAX_S = 90.0
JOIN_RESULT_TTL_S = 600.0


def valid_order(value) -> bool:
  return type(value) is list and len(value) == len(UPLINKS) and all(isinstance(item, str) for item in value) and set(value) == set(UPLINKS)


def preferred(prefs: dict) -> str:
  """Return the higher-ranked Wi-Fi or cellular uplink."""
  order = prefs['order']
  return 'cellular' if order.index('cellular') < order.index('wifi') else 'wifi'


def with_preferred(order: list[str], prefer: str) -> list[str]:
  """Rank Wi-Fi and cellular around the existing Bluetooth slot."""
  slots = [index for index, uplink in enumerate(order) if uplink != 'bluetooth']
  ranked = list(order)
  for index, uplink in zip(slots, (prefer, 'cellular' if prefer == 'wifi' else 'wifi'), strict=True):
    ranked[index] = uplink
  return ranked


def _upgraded(value):
  """Migrate the Wi-Fi and cellular preference with Bluetooth ranked last."""
  if type(value) is dict and set(value) == {'prefer', 'pauseHotspot', 'parkedOnly'} and value['prefer'] in ('wifi', 'cellular'):
    rest = {key: item for key, item in value.items() if key != 'prefer'}
    return {**rest, 'order': [value['prefer'], 'cellular' if value['prefer'] == 'wifi' else 'wifi', 'bluetooth']}
  return value


def validate_prefs(value) -> dict:
  value = _upgraded(value)
  if (type(value) is not dict or set(value) != set(DEFAULT) or not valid_order(value['order']) or
      type(value['pauseHotspot']) is not bool or type(value['parkedOnly']) is not list or len(value['parkedOnly']) > MAX_NETWORKS or
      any(type(item) is not str or not UUID.fullmatch(item) for item in value['parkedOnly'])):
    raise ValueError('Invalid network preferences')
  return {**value, 'parkedOnly': sorted(set(cast(list[str], value['parkedOnly'])))}


def prefs_path(root=None) -> Path:
  if root is None:
    from openpilot.starpilot.storage import galaxy_storage_root
    root = galaxy_storage_root()
  return Path(root) / 'network.json'


def read_prefs(root=None) -> dict:
  try:
    return validate_prefs(bounded_json(prefs_path(root)))
  except (OSError, ValueError):
    return {**DEFAULT, 'order': list(UPLINKS), 'parkedOnly': []}


def valid_ssid(value) -> bool:
  return type(value) is str and 1 <= len(value.strip()) <= 64 and not any(ord(c) < 32 or ord(c) == 127 for c in value)


def valid_password(value) -> bool:
  return type(value) is str and (value == '' or (8 <= len(value) <= 64 and not any(ord(c) < 32 or ord(c) == 127 for c in value)))


def nearby_networks(results) -> list[dict]:
  """Networks to offer, strongest first, from networkd's (name, dBm, flags, heard at) scan rows."""
  nearby: dict[str, dict] = {}
  for ssid, dbm, flags, _ in results:
    if not ssid.strip('\0') or ssid.startswith(('TheGalaxy-', 'weedle-')):
      continue
    kind, level = get_security_type(flags), strength(dbm)
    security = 'open' if kind == SecurityType.OPEN else 'unsupported' if kind == SecurityType.UNSUPPORTED else 'wpa'
    prior = nearby.get(ssid)
    if prior is None or level > prior['signal']:
      nearby[ssid] = {'ssid': ssid, 'signal': level, 'security': security if prior is None or prior['security'] == 'open' else prior['security']}
  return sorted(nearby.values(), key=lambda row: (-row['signal'], row['ssid'].lower()))[:MAX_NETWORKS]


def via_hotspot(address) -> bool:
  try:
    return ip_address(address) in ip_network(hotspot.NETWORK)
  except ValueError:
    return False


def start_thread(work) -> None:
  threading.Thread(target=work, name='galaxy-wifi-join', daemon=True).start()


class SavedWifi:
  """Saved Wi-Fi networks and joins, through networkd."""

  def __init__(self, client: NetworkdClient | None = None):
    self.client = client or NetworkdClient()
    self.last_available: list[dict] = []

  def scan(self, wait: float = SCAN_WAIT_S) -> None:
    before = self.client.state()['scanned']
    self.client.request('scan')
    if wait:
      self.client.wait(lambda state: state['scanned'] > before, wait)

  def saved(self) -> list[dict]:
    """Saved Wi-Fi networks the comma joins as a client, best auto-join priority first."""
    state, since = self.client.state(), time.monotonic() - HEARD_MAX_AGE_S
    self.last_available = nearby_networks(row for row in state['heard'] if row[3] >= since)
    signal, latest = heard(state, since), heard(state, state['scanned'] - SCAN_WAIT_S)
    current = state['ssid'] if state['connected'] and not state['hotspot'] else None
    if current is not None and (level := radio('wlan0').get('signal')) is not None:
      signal[current] = level  # nothing scans while it is connected
    rows: list[dict] = [{'uuid': row['uuid'], 'name': row['ssid'], 'autoJoin': row['autoconnect'], 'priority': row['priority'],
             'connected': row['ssid'] == current, 'metric': row['metric'], 'signal': signal.get(row['ssid']),
             'heard': row['ssid'] in latest,
             'metered': next((name for name, value in METERED.items() if value == row['metered']), 'Auto')}
            for row in state['profiles'] if UUID.fullmatch(row['uuid'])]
    return sorted(rows, key=lambda row: (-row['priority'], row['name'].lower()))[:MAX_NETWORKS]

  def held(self) -> bool:
    """Whether StarPort has wlan0 or keeps it from joining by itself."""
    return self.client.state()['held']

  def modify(self, uuid: str, **settings: int | bool) -> None:
    changes = {key.replace('_', '-'): value for key, value in settings.items()}
    keys = {'autoconnect': 'autoconnect', 'autoconnect-priority': 'priority', 'route-metric': 'metric', 'metered': 'metered'}
    state = self.client.request('profile', uuid, changes)
    row = next((row for row in state['profiles'] if row['uuid'] == uuid), None)
    if row is None or any(row[keys[key]] != value for key, value in changes.items()):
      raise OSError('networkd refused the change')

  def _wait_joined(self, ssid: str) -> None:
    if not self.client.wait(lambda state: state['ssid'] != ssid or state['connected'], JOIN_WAIT_S):
      self.client.request('cancel')
      raise OSError('The network did not answer in time')
    if self.client.state()['ssid'] != ssid:
      raise OSError('The network refused the join')

  def join(self, ssid: str, password: str = '', hidden: bool = False) -> None:
    self.client.request('connect', ssid, password, hidden)
    self._wait_joined(ssid)

  def activate(self, uuid: str) -> None:
    ssid = next((row['name'] for row in self.saved() if row['uuid'] == uuid), None)
    if ssid is None:
      raise OSError('That network is no longer saved')
    self.client.request('activate', ssid)
    self._wait_joined(ssid)

  def delete(self, uuid: str) -> None:
    ssid = next((row['name'] for row in self.saved() if row['uuid'] == uuid), None)
    if ssid is not None:
      self.client.request('forget', ssid)

  def close(self) -> None:
    self.client.close()


def rank(cli: SavedWifi, rows: list[dict]) -> int:
  """Give saved networks distinct auto-join priorities in their listed order; networkd breaks ties by last use."""
  changed = 0
  for index, row in enumerate(rows):
    priority = len(rows) - index
    if row['priority'] != priority:
      cli.modify(row['uuid'], autoconnect_priority=priority)
      row['priority'] = priority
      changed += 1
  return changed


def apply_preference(root=None, cli: SavedWifi | None = None) -> int:
  """Make every saved Wi-Fi network's route cost match the Wi-Fi/cellular preference; returns profiles changed."""
  cli = cli or SavedWifi()
  wanted = CELLULAR_FIRST_METRIC if preferred(read_prefs(root)) == 'cellular' else -1
  rows = cli.saved()
  changed = rank(cli, rows)
  for row in rows:
    if row['metric'] != wanted:
      cli.modify(row['uuid'], route_metric=wanted)
      changed += 1
  return changed


def cellular_status(params) -> dict:
  status = {'enabled': not params.get_bool('CellularDisabled'), 'connected': False, 'type': '', 'operator': ''}
  try:
    modem = json.loads(MODEM_STATE.read_text())
    status.update(connected=modem.get('connected') is True, type=str(modem.get('network_type') or '')[:12],
                  operator=str(modem.get('operator') or '')[:40])
  except (OSError, ValueError, AttributeError):
    pass
  return status


def may_roam(car_iface: Path = CAR_INTERFACE) -> bool:
  """Moving wlan0 up to a better network waits for Android Auto to let go of the radio."""
  return not car_iface.exists()


class NetworkSettings:
  def __init__(self, root=None, cli: SavedWifi | None = None, params=None, link=None, clock=time.monotonic,
               hotspot_iface: Path = Path('/sys/class/net') / hotspot.INTERFACE, sleep=time.sleep, spawn=start_thread,
               car_iface: Path = CAR_INTERFACE):
    self.root, self.cli, self.clock, self.car_iface = root, cli or SavedWifi(), clock, car_iface
    self.hotspot_iface, self.sleep, self.spawn = hotspot_iface, sleep, spawn
    self._join_state: dict | None = None
    self._params, self._link = params, link
    self.lock = threading.Lock()
    self._cache: tuple[float, list[dict]] | None = None

  @property
  def params(self):
    if self._params is None:
      from openpilot.common.params import Params
      self._params = Params()
    return self._params

  def link(self) -> dict:
    if self._link is not None:
      return self._link()
    from openpilot.starpilot.system import netwatch
    status = netwatch.read_status()
    return {'link': status.get('link', 'unknown'), 'changedAt': status.get('changedAt', 0.0), 'changes': status.get('changes', 0)}

  def saved(self, fresh: bool = False) -> list[dict]:
    if fresh or self._cache is None or self.clock() - self._cache[0] > 3:
      self._cache = (self.clock(), self.cli.saved())
    return self._cache[1]

  def snapshot(self, parked: bool, fresh: bool = False) -> dict:
    prefs = read_prefs(self.root)
    saved_rows = self.saved(fresh)
    saved_names = {row['name'] for row in saved_rows}
    networks = [{key: row[key] for key in ('uuid', 'name', 'autoJoin', 'connected', 'metered', 'signal')} |
                {'whileDriving': row['uuid'] not in prefs['parkedOnly']} for row in saved_rows]
    available = [row for row in getattr(self.cli, 'last_available', ()) if row['ssid'] not in saved_names]
    return {'version': 1, 'editable': bool(parked), 'prefer': preferred(prefs), 'order': list(prefs['order']), 'pauseHotspot': prefs['pauseHotspot'],
            'cellular': cellular_status(self.params), 'link': self.link(), 'networks': networks, 'available': available,
            'lastJoin': self._last_join()}

  def _last_join(self) -> dict | None:
    state = self._join_state
    if state is None or self.clock() - state['at'] > JOIN_RESULT_TTL_S:
      return None
    return {key: state[key] for key in ('ssid', 'state', 'error')}

  def _joining(self) -> bool:
    state = self._join_state
    return state is not None and state['state'] == 'joining' and self.clock() - state['at'] < JOIN_RUNNING_MAX_S

  def _join_later(self, name: str, effect, parked: bool) -> dict:
    self._join_state = {'ssid': name, 'state': 'joining', 'error': '', 'at': self.clock()}

    def work():
      self.sleep(JOIN_START_DELAY_S)
      result = {'state': 'joined', 'error': ''}
      try:
        self._with_hotspot_paused(effect)
      except Exception as error:  # the hotspot client is offline; keep the reason for when it reconnects
        result = {'state': 'failed', 'error': str(error)[:200] or 'Could not join that network.'}
      self._cache = None
      self._join_state = {'ssid': name, **result, 'at': self.clock()}

    self.spawn(work)
    return self.snapshot(parked)

  def _pause_hotspot(self) -> bool:
    """Stand the Galaxy hotspot down before the radio joins Wi-Fi; returns whether it was paused."""
    if not self.hotspot_iface.exists():
      return False
    hotspot.request_pause(HOTSPOT_PAUSE_WAIT_S + JOIN_WAIT_S + 15)
    deadline = self.clock() + HOTSPOT_PAUSE_WAIT_S
    while self.hotspot_iface.exists():
      if self.clock() >= deadline:
        hotspot.clear_pause()
        raise ValueError('The Galaxy hotspot did not pause; try again in a moment.')
      self.sleep(0.2)
    return True

  def _with_hotspot_paused(self, effect) -> None:
    paused = read_prefs(self.root)['pauseHotspot'] and self._pause_hotspot()
    try:
      effect()
    finally:
      if paused:
        hotspot.clear_pause()

  def _save_prefs(self, prefs: dict) -> None:
    atomic_json(prefs_path(self.root), validate_prefs(prefs))

  def _join(self, ssid: str, password: str, hidden: bool) -> None:
    try:
      self.cli.join(ssid, password, hidden)
    except OSError as error:
      raise ValueError('Could not join that network. Check the password and signal, then try again.') from error
    apply_preference(self.root, self.cli)

  def _better_wifi(self) -> dict | None:
    """The top saved network in range while the comma sits on a lower one; wpa_supplicant stays where it is."""
    if not may_roam(self.car_iface):
      return None
    rows = self.saved(fresh=True)
    best = next((row for row in rows if row['connected'] or row['autoJoin'] and row['signal'] is not None), None)
    return best if best is not None and not best['connected'] and any(row['connected'] for row in rows) else None

  def _move_up(self, permitted, background: bool) -> dict | None:
    if (best := self._better_wifi()) is None:
      return None
    effect = partial(self._move_if, best['uuid'], permitted)
    if background:
      return self._join_later(best['name'], effect, permitted())
    self._with_hotspot_paused(effect)
    return None

  def _move_if(self, uuid: str, allowed) -> None:
    if not (allowed() and may_roam(self.car_iface)):  # re-read after the hotspot pause
      raise ValueError('The comma could not change Wi-Fi right now.')
    self._activate(uuid)

  def _activate(self, uuid: str) -> None:
    try:
      self.cli.activate(uuid)
    except OSError as error:
      raise ValueError('Could not connect to that network right now.') from error

  def apply(self, payload, permitted, background: bool = False) -> dict:
    if type(payload) is not dict or type(payload.get('action')) is not str:
      raise ValueError('Invalid network change')
    with self.lock:
      if not permitted():
        raise PermissionError('Park and sign in before changing network settings.')
      if self._joining():
        raise FileExistsError('The comma is still joining Wi-Fi; try again in a moment.')
      action, prefs = payload['action'], read_prefs(self.root)
      if action == 'scan' and set(payload) == {'action'}:
        try:
          self.cli.scan()
        except OSError:
          pass
        return self.snapshot(permitted(), fresh=True)
      known = {row['uuid']: row for row in self.saved(fresh=True)}
      if action == 'join' and set(payload) <= {'action', 'ssid', 'password', 'hidden'} and 'ssid' in payload:
        ssid, password, hidden = payload['ssid'], payload.get('password', ''), payload.get('hidden', False)
        if not valid_ssid(ssid) or not valid_password(password) or type(hidden) is not bool:
          raise ValueError('Enter a valid network name and an 8–64 character password (or leave blank for an open network).')
        effect = partial(self._join, ssid, password, hidden)
        if background:
          return self._join_later(ssid, effect, permitted())
        self._with_hotspot_paused(effect)
      elif action == 'connect' and set(payload) == {'action', 'uuid'}:
        if payload['uuid'] not in known:
          raise FileExistsError('That network is no longer saved; refresh and try again.')
        effect = partial(self._activate, payload['uuid'])
        if background:
          return self._join_later(known[payload['uuid']]['name'], effect, permitted())
        self._with_hotspot_paused(effect)
      elif action == 'forget' and set(payload) == {'action', 'uuid'}:
        uuid = payload['uuid']
        if uuid not in known:
          raise FileExistsError('That network is no longer saved; refresh and try again.')
        self.cli.delete(uuid)
        if uuid in prefs['parkedOnly']:
          self._save_prefs({**prefs, 'parkedOnly': sorted((set(prefs['parkedOnly']) & set(known)) - {uuid})})
      elif action == 'order' and set(payload) == {'action', 'uuids'}:
        order = payload['uuids']
        if (type(order) is not list or any(type(uuid) is not str for uuid in order) or
            len(order) != len(known) or set(order) != set(known)):
          raise FileExistsError('The saved networks changed; refresh and try again.')
        rank(self.cli, [known[uuid] for uuid in cast(list[str], order)])
        if (moving := self._move_up(permitted, background)) is not None:
          return moving
      elif action == 'network' and set(payload) == {'action', 'uuid', 'setting', 'value'}:
        uuid, setting, value = payload['uuid'], payload['setting'], payload['value']
        if uuid not in known:
          raise FileExistsError('That network is no longer saved; refresh and try again.')
        if setting == 'autoJoin' and type(value) is bool:
          self.cli.modify(uuid, autoconnect=value)
        elif setting == 'metered' and value in METERED:
          self.cli.modify(uuid, metered=METERED[value])
        elif setting == 'whileDriving' and type(value) is bool:
          parked_only = set(prefs['parkedOnly']) & set(known)
          parked_only = parked_only - {uuid} if value else parked_only | {uuid}
          self._save_prefs({**prefs, 'parkedOnly': sorted(parked_only)})
        else:
          raise ValueError('Invalid network setting')
      elif action == 'prefer' and set(payload) == {'action', 'value'} and payload['value'] in ('wifi', 'cellular'):
        self._save_prefs({**prefs, 'order': with_preferred(prefs['order'], payload['value'])})
        apply_preference(self.root, self.cli)
        if payload['value'] == 'wifi' and (moving := self._move_up(permitted, background)) is not None:
          return moving
      elif action == 'uplinks' and set(payload) == {'action', 'order'} and valid_order(payload['order']):
        ranked = {**prefs, 'order': list(payload['order'])}
        self._save_prefs(ranked)
        apply_preference(self.root, self.cli)
        if preferred(ranked) == 'wifi' and (moving := self._move_up(permitted, background)) is not None:
          return moving
      elif action == 'pauseHotspot' and set(payload) == {'action', 'value'} and type(payload['value']) is bool:
        self._save_prefs({**prefs, 'pauseHotspot': payload['value']})
      elif action == 'cellular' and set(payload) == {'action', 'value'} and type(payload['value']) is bool:
        self.params.put_bool('CellularDisabled', not payload['value'])
      else:
        raise ValueError('Invalid network change')
      return self.snapshot(permitted(), fresh=True)


def move_to(uuid: str, allowed, settings: NetworkSettings | None = None, spawn=start_thread) -> None:
  """Join a saved network the way the Networks page does, off the caller's thread."""
  made = settings or NetworkSettings()

  def work():
    try:
      made._with_hotspot_paused(partial(made._move_if, uuid, allowed))
    except (OSError, ValueError):
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception('wifi_move_failed')

  spawn(work)
