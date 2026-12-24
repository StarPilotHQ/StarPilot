"""One accessory link's conversation: identification, authentication, the Wi-Fi hand-off and the guidance request. No I/O."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import NamedTuple, Protocol

from openpilot.starpilot.system.carplay_guidance import config, messages as m
from openpilot.starpilot.system.carplay_guidance.link import Link

READY_S = 45.0              # from link up to accepted and authenticated
MAX_REPLIES = 6             # per kind of request on one link; a phone that keeps asking is not going to accept the answer
SECURITY_WPA2 = 2

SENT = (m.CERTIFICATE, m.CHALLENGE_RESPONSE, m.CARPLAY_START_SESSION, m.WIFI_CONFIGURATION, m.START_GUIDANCE, m.STOP_GUIDANCE)
RECEIVED = (m.CERTIFICATE_REQUEST, m.CHALLENGE, m.AUTHENTICATION_FAILED, m.AUTHENTICATION_SUCCEEDED, m.CARPLAY_AVAILABILITY,
            m.WIRELESS_CARPLAY_UPDATE, m.TRANSPORT_IDENTIFIER, m.WIFI_REQUEST, m.ROUTE_UPDATE, m.MANEUVER_UPDATE, m.LANE_UPDATE)
GUIDANCE = (m.ROUTE_UPDATE, m.MANEUVER_UPDATE, m.LANE_UPDATE)


class Signer(Protocol):
  certificate: bytes

  def sign(self, digest: bytes) -> bytes: ...


class WifiOffer(NamedTuple):
  ssid: str
  passphrase: str
  channel: int
  address: str
  port: int
  bssid: bytes = b''


class Identity(NamedTuple):
  serial: str
  device_id: str
  public_key: bytes
  bluetooth_address: bytes = b''
  ssid: str = ''


class Recorder(Protocol):
  def stage(self, name: str) -> None: ...
  def message(self, link: str, number: int) -> None: ...
  def refused(self, link: str, parameters: list[str], messages: list[int]) -> None: ...


def identification(identity: Identity, refused: frozenset[int] = frozenset()) -> bytes:
  component, limits = config.GUIDANCE_COMPONENT, config.GUIDANCE_LIMITS
  bluetooth = [(0, m.u16(config.BLUETOOTH_COMPONENT)), (1, m.text(config.NAME + ' Bluetooth')), (2, b'')]
  if identity.bluetooth_address:
    bluetooth.append((3, identity.bluetooth_address))
  wireless = [(0, m.u16(config.WIRELESS_COMPONENT)), (1, m.text(identity.ssid)), (2, b''), (3, m.u16(1)), (4, b''), (5, b'')]
  guidance = [(0, m.u16(component)), (1, m.text(config.NAME + ' Guidance')),
              *((number, m.u16(value)) for number, value in enumerate(limits, start=2))]
  return m.encode(m.IDENTIFICATION_INFORMATION, [
    *enumerate(m.text(value) for value in (config.NAME, config.MODEL, config.MANUFACTURER, identity.serial,
                                           config.FIRMWARE_VERSION, config.HARDWARE_VERSION)),
    (6, m.u16_array(number for number in SENT if number not in refused)),
    (7, m.u16_array(number for number in RECEIVED if number not in refused)),
    (8, m.u8(0)), (9, m.u16(config.CURRENT_DRAW_MA)),
    (12, m.text(config.LANGUAGE)), (13, m.text(config.LANGUAGE)),
    (17, m.parameters(bluetooth)), (24, m.parameters(wireless)), (30, m.parameters(guidance))])


def _refused_names(params: m.Parameters) -> list[str]:
  """Parameter ids, with the ids inside a refused group as ``24.3``."""
  names = []
  for number, data in params.items:
    inner: list[int] = []
    if number in (17, 24, 30) and data:
      try:
        inner = [item for item, _ in m.Parameters(data).items]
      except m.MessageError:
        pass
    names.extend([f'{number}.{item}' for item in inner] or [str(number)])
  return names


class Accessory:
  def __init__(self, name: str, identity: Identity, signer: Signer, wifi: Callable[[], WifiOffer | None],
               guidance: Callable[[m.Message], None], recorder: Recorder):
    self.name, self.identity, self.signer = name, identity, signer
    self.wifi, self.guidance, self.recorder = wifi, guidance, recorder
    self.identified = self.authenticated = self.requested = self.offered = False
    self.refused: frozenset[int] = frozenset()
    self.failure = ''
    self.replies: Counter[str] = Counter()

  @property
  def ready(self) -> bool:
    return self.identified and self.authenticated

  def handle(self, message: m.Message) -> list[bytes]:
    self.recorder.message(self.name, message.id)
    if self.failure:
      return []
    if message.id in GUIDANCE:
      if self.requested:
        self.guidance(message)
      return []
    replies = self._reply(message)
    if self.ready and not self.requested and m.START_GUIDANCE not in self.refused:
      self.requested = True
      self._stage('guidance requested')
      replies.append(m.encode(m.START_GUIDANCE, [(0, m.u16(config.GUIDANCE_COMPONENT)), (1, b''), (2, b''), (3, b'')]))
    return replies

  def farewell(self) -> list[bytes]:
    if not self.requested or self.failure or m.STOP_GUIDANCE in self.refused:
      return []
    self.requested = False
    return [m.encode(m.STOP_GUIDANCE, [(0, m.u16(config.GUIDANCE_COMPONENT))])]

  def _reply(self, message: m.Message) -> list[bytes]:
    number, params = message.id, message.params
    if number == m.START_IDENTIFICATION:
      if not self._may('identification'):
        return self._fail('identification asked too often')
      self.identified = self.requested = False
      self._stage('identification sent')
      return [identification(self.identity, self.refused)]
    if number == m.IDENTIFICATION_ACCEPTED:
      self.identified = True
      self._stage('identification accepted')
    elif number == m.IDENTIFICATION_REJECTED:
      return self._rejected(params)
    elif number == m.CERTIFICATE_REQUEST:
      if not self._may('certificate'):
        return self._fail('certificate asked too often')
      self._stage('certificate sent')
      return [m.encode(m.CERTIFICATE, [(0, self.signer.certificate)])]
    elif number == m.CHALLENGE:
      if not self._may('challenge'):
        return self._fail('challenge asked too often')
      challenge = params.raw(0) or b''
      if len(challenge) != 32:
        return self._fail(f'unsupported {len(challenge)}-byte challenge')
      self._stage('challenge answered')
      return [m.encode(m.CHALLENGE_RESPONSE, [(0, self.signer.sign(challenge))])]
    elif number == m.AUTHENTICATION_FAILED:
      return self._fail('authentication refused')
    elif number == m.AUTHENTICATION_SUCCEEDED:
      self.authenticated = True
      self._stage('authenticated')
    elif number in (m.WIFI_REQUEST, m.TRANSPORT_IDENTIFIER):
      return self._wifi_configuration()
    elif number == m.CARPLAY_AVAILABILITY:
      return self._start_session()
    return []

  def _wifi_configuration(self) -> list[bytes]:
    offer = self.wifi()
    if offer is None or m.WIFI_CONFIGURATION in self.refused or not self._may('wifi'):
      return []
    self._stage('wifi details sent')
    bssid = [(0, offer.bssid)] if len(offer.bssid) == 6 else []
    return [m.encode(m.WIFI_CONFIGURATION, [*bssid, (1, m.text(offer.ssid)), (2, m.text(offer.passphrase)),
                                            (3, m.u8(SECURITY_WPA2)), (4, m.u8(offer.channel))])]

  def _start_session(self) -> list[bytes]:
    offer = self.wifi()
    if offer is None or m.CARPLAY_START_SESSION in self.refused or not self._may('session'):
      return []
    self.offered = True
    self._stage('session offered')
    network = m.parameters([(0, m.text(offer.ssid)), (1, m.text(offer.passphrase)), (2, m.u8(offer.channel)),
                            (3, m.text(offer.address)), (4, m.u8(SECURITY_WPA2))])
    return [m.encode(m.CARPLAY_START_SESSION, [(1, network), (2, m.u32(offer.port)), (3, m.text(self.identity.device_id)),
                                               (4, m.text(self.identity.public_key.hex())), (5, m.text(config.SOURCE_VERSION))])]

  def _rejected(self, params: m.Parameters) -> list[bytes]:
    self.identified = False
    numbers = [number for number, _ in params.items]
    lists = [params.array(number) for number in (6, 7) if number in params]
    ids = [value for values in lists if values for value in values]
    self.recorder.refused(self.name, _refused_names(params), ids)
    only_messages = bool(numbers) and set(numbers) <= {6, 7} and all(lists)
    if only_messages and not self.refused and not any(value >> 8 == 0xAA for value in ids):
      self.refused = frozenset(ids)
      self._stage('identification reduced')
      return [identification(self.identity, self.refused)]
    return self._fail('identification refused')

  def _may(self, kind: str) -> bool:
    self.replies[kind] += 1
    return self.replies[kind] <= MAX_REPLIES

  def _stage(self, name: str) -> None:
    self.recorder.stage(f'{self.name}: {name}')

  def _fail(self, reason: str) -> list[bytes]:
    self.failure = reason
    self._stage(reason)
    return []


class AccessoryChannel:
  """A link, message reassembly and the conversation joined: feed it bytes and times, send what it returns."""
  def __init__(self, link: Link, accessory: Accessory):
    self.link, self.accessory = link, accessory
    self.reader = m.MessageReader()
    self.ready_by: float | None = None
    self.failure = ''

  @property
  def closed(self) -> bool:
    return self.link.state == 'closed'

  def start(self, now: float) -> None:
    self.link.start(now)

  def receive(self, data: bytes, now: float) -> None:
    for payload in self.link.receive(data, now):
      for message in self.reader.feed(payload):
        try:
          replies = self.accessory.handle(message)
        except m.MessageError:
          self.reader.dropped += 1    # damage inside a group
          continue
        for reply in replies:
          self.link.send(reply, now)
    self._review(now)

  def poll(self, now: float) -> None:
    self.link.poll(now)
    self._review(now)
    if self.ready_by is not None and now >= self.ready_by and not self.closed:
      self._give_up('not authenticated in time' if self.accessory.identified else 'not identified in time')

  def next_deadline(self) -> float | None:
    return min((at for at in (self.link.next_deadline(), self.ready_by) if at is not None), default=None)

  def take_output(self) -> list[bytes]:
    return self.link.take_output()

  def close(self, now: float) -> None:
    if self.link.state == 'up':
      for message in self.accessory.farewell():
        self.link.send(message, now)
    self.link.close()

  def _review(self, now: float) -> None:
    if self.link.state == 'closed':
      self.failure = self.failure or self.link.reason
      self.ready_by = None
    elif self.accessory.failure:
      self._give_up(self.accessory.failure)
    elif self.accessory.ready:
      self.ready_by = None
    elif self.link.state == 'up' and self.ready_by is None:
      self.ready_by = now + READY_S
      self.accessory.recorder.stage(f'{self.accessory.name}: link up')

  def _give_up(self, reason: str) -> None:
    self.failure = reason
    self.ready_by = None
    self.link.close()
