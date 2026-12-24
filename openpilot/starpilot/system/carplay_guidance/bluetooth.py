"""Finds a paired iPhone through BlueZ and opens its accessory channel. Blocking; the daemon calls it from a worker thread."""
from __future__ import annotations

import re
import socket
import time
from typing import NamedTuple
import uuid

from openpilot.starpilot.system.starport import sdp

ACCESSORY_SERVICE = uuid.UUID('00000000-deca-fade-deca-deafdecacafe')
APPLE_MODALIAS = re.compile(r'bluetooth:v004C', re.IGNORECASE)   # Apple's Bluetooth SIG company number
PHONE_CLASS = 2
SDP_TIMEOUT_S = 8.0
CONNECT_TIMEOUT_S = 12.0


class BluetoothError(RuntimeError):
  """``state`` is a status word; the message is safe to show."""
  def __init__(self, state: str, message: str):
    super().__init__(message)
    self.state = state


class Phone(NamedTuple):
  address: str
  adapter: str
  connected: bool


def paired_iphones(objects: dict) -> list[Phone]:
  """From BlueZ's managed objects, connected phones first."""
  from openpilot.starpilot.bluetooth.owner import ADAPTER, DEVICE
  adapter = next((interfaces[ADAPTER] for interfaces in objects.values() if ADAPTER in interfaces), None)
  if adapter is None or adapter.get('Powered') is not True:
    raise BluetoothError('bluetoothOff', 'Bluetooth is off')
  phones = []
  for interfaces in objects.values():
    device = interfaces.get(DEVICE, {})
    if device.get('Paired') is not True or device.get('Blocked') is True:
      continue
    services = {str(value).lower() for value in device.get('UUIDs', ())}
    device_class = device.get('Class', 0)
    apple_phone = (APPLE_MODALIAS.match(str(device.get('Modalias', ''))) is not None and type(device_class) is int and
                   (device_class >> 8) & 0x1F == PHONE_CLASS)
    if str(ACCESSORY_SERVICE) in services or apple_phone:
      phones.append(Phone(str(device.get('Address', '')).upper(), str(adapter.get('Address', '')).upper(), device.get('Connected') is True))
  return sorted(phones, key=lambda phone: not phone.connected)


def query_channel(sock: socket.socket, timeout: float = SDP_TIMEOUT_S) -> int:
  collected, continuation = b'', b''
  deadline = time.monotonic() + timeout
  for transaction in range(sdp.MAX_CONTINUATIONS):
    sock.settimeout(max(.1, deadline - time.monotonic()))
    sock.send(sdp.build_request(continuation, ACCESSORY_SERVICE, transaction))
    attributes, continuation = sdp.parse_response(sock.recv(4096))
    collected += attributes
    if not continuation:
      channel = sdp.rfcomm_channel(collected)
      if channel is not None:
        return channel
      break
  raise BluetoothError('phoneRefused', 'The iPhone does not offer its accessory service')


class PhoneConnector:
  """Tries the paired iPhones in turn, the last one that answered first."""
  def __init__(self, bluez=None):
    self.bluez = bluez
    self.last = ''
    self.turn = 0

  def _objects(self) -> dict:
    from openpilot.starpilot.bluetooth.owner import BlueZ, BluetoothRejected, BluetoothUnavailable
    try:
      client = (self.bluez or BlueZ)()
      try:
        return client._objects()
      finally:
        client.close()
    except (OSError, RuntimeError, KeyError, BluetoothRejected, BluetoothUnavailable):
      raise BluetoothError('bluetoothOff', 'The Bluetooth service is not available') from None

  def __call__(self) -> tuple[Phone, socket.socket]:
    from openpilot.starpilot.system.starport.bt_sockets import connect_l2cap, connect_rfcomm
    phones = paired_iphones(self._objects())
    if not phones:
      raise BluetoothError('noPhone', 'Pair an iPhone with the comma over Bluetooth')
    phones.sort(key=lambda phone: (not phone.connected, phone.address != self.last))
    phone = phones[self.turn % len(phones)]
    self.turn += 1
    try:
      with connect_l2cap(phone.address, sdp.SDP_PSM, SDP_TIMEOUT_S) as query:
        channel = query_channel(query)
      sock = connect_rfcomm(phone.address, channel, CONNECT_TIMEOUT_S)
    except (OSError, ValueError, sdp.SdpError):
      raise BluetoothError('phoneAway', 'The paired iPhone did not answer') from None
    self.last, self.turn = phone.address, 0
    return phone, sock
