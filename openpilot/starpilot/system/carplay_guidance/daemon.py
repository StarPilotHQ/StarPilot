"""carplay_guidance: reads turn guidance from a paired iPhone that treats the comma as a wireless CarPlay screen.

One asyncio loop owns every socket and timer. Only the blocking Bluetooth connect runs in a thread, and shutdown does not wait for it.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import os
from pathlib import Path
import signal
import socket
import threading
from typing import Any, NamedTuple

from openpilot.starpilot.system.carplay_guidance import config, credentials
from openpilot.starpilot.system.carplay_guidance.accessory import Accessory, AccessoryChannel, Identity, WifiOffer
from openpilot.starpilot.system.carplay_guidance.airplay import AirplayServer, drive
from openpilot.starpilot.system.carplay_guidance.bluetooth import BluetoothError, Phone, PhoneConnector
from openpilot.starpilot.system.carplay_guidance.diagnostics import Diagnostics
from openpilot.starpilot.system.carplay_guidance.guidance import GuidanceFeed
from openpilot.starpilot.system.carplay_guidance.info import info
from openpilot.starpilot.system.carplay_guidance.link import Link
from openpilot.starpilot.system.carplay_guidance.settings import Layout
from openpilot.starpilot.system.carplay_guidance.store import ReceiverStore

SETUP_RETRY_S = 15.0        # something the user has to change: key, hotspot, pairing
FIRST_BACKOFF_S = 4.0
MAX_BACKOFF_S = 60.0
STEADY_S = 60.0             # a session this long resets the backoff
JOIN_WAIT_S = 45.0          # for the phone to change networks and connect after it was told where
OFFER_WAIT_S = 180.0        # long enough to answer a question on the phone
RECHECK_S = 10.0
STATUS_S = 1.0


class Hotspot(NamedTuple):
  ssid: str
  passphrase: str
  channel: int
  address: str
  bssid: bytes = b''


class NotReady(Exception):
  def __init__(self, state: str, detail: str):
    super().__init__(detail)
    self.state, self.detail = state, detail


def read_hotspot() -> Hotspot:
  from openpilot.starpilot.galaxy.hotspot import ADDRESS, INTERFACE, HotspotSettings
  try:
    snapshot = HotspotSettings().snapshot(False)
  except (OSError, ValueError):
    raise NotReady('hotspotOff', 'The hotspot settings cannot be read') from None
  if not snapshot['config']['enabled']:
    raise NotReady('hotspotOff', 'Turn on the comma hotspot')
  channel = snapshot.get('channel')
  if snapshot.get('active') is not True or type(channel) is not int or not 1 <= channel <= 255:
    raise NotReady('hotspotStarting', 'Waiting for the comma hotspot')
  try:
    bssid = bytes.fromhex(Path(f'/sys/class/net/{INTERFACE}/address').read_text().strip().replace(':', ''))
  except (OSError, ValueError):
    bssid = b''
  return Hotspot(snapshot['config']['ssid'], snapshot['config']['password'], channel, ADDRESS, bssid)


async def in_thread(work: Callable[[], Any], discard: Callable[[Any], None]) -> Any:
  """Awaits a blocking call without making shutdown wait for it; a result nobody wants any more is discarded."""
  loop = asyncio.get_running_loop()
  future = loop.create_future()

  def deliver(result: Any, error: Exception | None) -> None:
    if future.done():
      if error is None:
        discard(result)
    elif error is not None:
      future.set_exception(error)
    else:
      future.set_result(result)

  def run() -> None:
    result, error = None, None
    try:
      result = work()
    except Exception as caught:
      error = caught
    try:
      loop.call_soon_threadsafe(deliver, result, error)
    except RuntimeError:
      if error is None:
        discard(result)

  threading.Thread(target=run, name='carplay_bluetooth', daemon=True).start()
  return await future


class Service:
  """Implements the AirPlay server's host interface and decides when to call the phone."""
  def __init__(self, layout: Layout, *, hotspot: Callable[[], Hotspot] = read_hotspot,
               connect: Callable[[], tuple[Phone, socket.socket]] | None = None, publisher=None,
               log: Callable[[str], None] = lambda text: None, port: int = config.AIRPLAY_PORT, backoff_s: float = FIRST_BACKOFF_S):
    self.layout, self.read_hotspot, self.connect = layout, hotspot, connect or PhoneConnector()
    self.requested_port, self.first_backoff = port, backoff_s
    self.diagnostics = Diagnostics(layout.status, layout.record, log=log)
    self.feed = GuidanceFeed(publisher, observe=self.diagnostics.observe)
    self.feed.changed = self._feed_changed
    self.feed_event = asyncio.Event()
    self.stop_event = asyncio.Event()
    self.wake = asyncio.Event()
    self.store: ReceiverStore
    self.signer: credentials.AccessoryCredentials
    self.hotspot: Hotspot | None = None
    self.server: AirplayServer | None = None
    self.adapter = ''
    self.bluetooth: asyncio.Task | None = None
    self.offered = False
    self.bluetooth_failure = ''

  # The AirPlay server's host.
  def info(self) -> dict[str, Any]:
    return info(self.store.device_id, self.store.display_id, self.store.touch_id, self.adapter)

  def tunnel_channel(self) -> AccessoryChannel:
    return self._channel('tunnel')

  def stage(self, name: str) -> None:
    self.diagnostics.stage(name)

  def count(self, name: str, amount: int = 1) -> None:
    self.diagnostics.count(name, amount)

  def disable_bluetooth(self) -> None:
    if self.bluetooth is not None:
      self.bluetooth.cancel()

  def session_changed(self) -> None:
    self.wake.set()

  def tunnel_ended(self, channel: AccessoryChannel) -> None:
    self.feed.release(channel.accessory)

  def _feed_changed(self) -> None:
    self.feed_event.set()

  def _channel(self, name: str) -> AccessoryChannel:
    proposal, eager = (config.TUNNEL_LINK, True) if name == 'tunnel' else (config.BLUETOOTH_LINK, False)
    try:
      adapter = bytes.fromhex(self.adapter.replace(':', ''))
    except ValueError:
      adapter = b''
    identity = Identity(self.store.serial, self.store.device_id, self.store.public, adapter if len(adapter) == 6 else b'',
                        self.hotspot.ssid if self.hotspot else '')

    def guidance(message) -> None:
      # Bluetooth may guide until the tunnel's first message; it cannot take the route back.
      if self.feed.owner is None or name == 'tunnel':
        self.feed.claim(accessory)
      self.feed.handle(accessory, message)

    accessory = Accessory(name, identity, self.signer, self._offer, guidance, self.diagnostics)
    return AccessoryChannel(Link(proposal, eager=eager), accessory)

  def _offer(self) -> WifiOffer | None:
    if self.hotspot is None or self.server is None:
      return None
    ssid, passphrase, channel, address, bssid = self.hotspot
    self.offered = True
    return WifiOffer(ssid, passphrase, channel, address, self.server.port, bssid)

  def stop(self) -> None:
    self.stop_event.set()
    self.wake.set()

  async def run(self) -> None:
    helpers = [asyncio.create_task(self._publish_guidance()), asyncio.create_task(self._write_status())]
    try:
      while not self.stop_event.is_set():
        try:
          await self._serve()
        except NotReady as problem:
          self.diagnostics.set_state(problem.state, problem.detail)
          await self._pause(SETUP_RETRY_S)
    finally:
      for task in helpers:
        task.cancel()
      await asyncio.gather(*helpers, return_exceptions=True)
      self.feed.claim(None)
      self.diagnostics.set_state('stopped')
      self.diagnostics.keep()
      self.diagnostics.write(force=True)

  async def _pause(self, seconds: float) -> None:
    self.wake.clear()
    if self.stop_event.is_set():
      return
    try:
      async with asyncio.timeout(seconds):
        await self.wake.wait()
    except TimeoutError:
      pass

  async def _publish_guidance(self) -> None:
    while True:
      self.feed_event.clear()
      delay = self.feed.tick()
      try:
        async with asyncio.timeout(delay):
          await self.feed_event.wait()
      except TimeoutError:
        pass

  async def _write_status(self) -> None:
    while True:
      self.diagnostics.write({'guidance': self.feed.output.state})
      await asyncio.sleep(STATUS_S)

  async def _serve(self) -> None:
    try:
      self.signer = credentials.load(self.layout.credentials)
    except credentials.NotInstalled:
      raise NotReady('noKey', 'Install the accessory key and certificate') from None
    except credentials.CredentialError as error:
      raise NotReady('badKey', str(error)) from None
    try:
      self.store = ReceiverStore(self.layout.identity)
    except OSError:
      raise NotReady('storageError', 'The receiver identity cannot be stored') from None
    installed, hotspot = credentials.fingerprint(self.layout.credentials), self.read_hotspot()
    self.hotspot = hotspot
    self.server = server = AirplayServer(self, hotspot.address, self.requested_port)
    try:
      try:
        await server.start()
      except OSError:
        raise NotReady('portBusy', 'The AirPlay port on the hotspot address is not available') from None
      await self._attend(server, lambda: credentials.fingerprint(self.layout.credentials) == installed and self.read_hotspot() == hotspot)
    finally:
      await self._end_bluetooth()
      await server.close()
      self.server = self.hotspot = None

  async def _attend(self, server: AirplayServer, unchanged: Callable[[], bool]) -> None:
    loop = asyncio.get_running_loop()
    backoff = self.first_backoff
    while not self.stop_event.is_set():
      if server.session is not None:
        self.diagnostics.set_state('connected')
        since = loop.time()
        while server.session is not None and not self.stop_event.is_set():
          await self._pause(RECHECK_S)
        self.diagnostics.set_state('disconnected', server.last_failure)
        self.diagnostics.keep()
        if loop.time() - since >= STEADY_S:
          backoff = self.first_backoff
      elif not unchanged():
        return
      elif await self._call_phone(server):
        continue
      if self.stop_event.is_set():
        return
      until = loop.time() + backoff
      while server.session is None and not self.stop_event.is_set() and (left := until - loop.time()) > 0:
        await self._pause(left)
      backoff = min(backoff * 2, MAX_BACKOFF_S)

  async def _call_phone(self, server: AirplayServer) -> bool:
    """Bluetooth bring-up. True once the phone has an AirPlay session."""
    await self._end_bluetooth()
    call = asyncio.create_task(in_thread(self.connect, lambda result: result[1].close()))
    try:
      while not call.done() and server.session is None and not self.stop_event.is_set():
        self.wake.clear()
        await asyncio.wait((call, waiter := asyncio.create_task(self.wake.wait())), return_when=asyncio.FIRST_COMPLETED)
        waiter.cancel()
      if not call.done():
        return server.session is not None
      phone, sock = call.result()
    except BluetoothError as error:
      self.diagnostics.set_state(error.state, str(error))
      return False
    except Exception as error:
      self.diagnostics.set_state('bluetoothError', type(error).__name__)
      return False
    finally:
      call.cancel()
    self.adapter = phone.adapter
    self.offered, self.bluetooth_failure = False, ''
    self.diagnostics.begin()
    self.diagnostics.set_state('connecting')
    self.stage('bluetooth connected')
    self.bluetooth = asyncio.create_task(self._talk_bluetooth(sock))
    self.bluetooth.add_done_callback(lambda task: self.wake.set())
    loop = asyncio.get_running_loop()
    until = loop.time() + OFFER_WAIT_S
    while server.session is None and not self.bluetooth.done() and not self.stop_event.is_set():
      # Guidance over Bluetooth alone is worth keeping.
      if loop.time() >= until and self.feed.owner is None:
        self.bluetooth_failure = 'The iPhone did not start a session'
        await self._end_bluetooth()
        break
      await self._pause(RECHECK_S)
    if server.session is None and self.offered and not self.stop_event.is_set():
      until = loop.time() + JOIN_WAIT_S
      self.diagnostics.set_state('joining', 'Waiting for the iPhone on the hotspot')
      while server.session is None and not self.stop_event.is_set() and (left := until - loop.time()) > 0:
        await self._pause(left)
    if server.session is not None:
      return True
    self.diagnostics.set_state('disconnected', self.bluetooth_failure or 'The iPhone did not start a session')
    self.diagnostics.keep()
    return False

  async def _talk_bluetooth(self, sock: socket.socket) -> None:
    channel = self._channel('bluetooth')
    sock.setblocking(False)
    try:
      reader, writer = await asyncio.open_connection(sock=sock)
    except BaseException:
      sock.close()
      raise
    try:
      await drive(channel, reader, lambda data: data, writer.write)
    except OSError as error:
      self.bluetooth_failure = type(error).__name__
    finally:
      self.bluetooth_failure = channel.failure or self.bluetooth_failure
      channel.close(asyncio.get_running_loop().time())
      for packet in channel.take_output():
        writer.write(packet)
      self.feed.release(channel.accessory)
      writer.close()
      self.stage('bluetooth ended' + (': ' + self.bluetooth_failure if self.bluetooth_failure else ''))

  async def _end_bluetooth(self) -> None:
    if self.bluetooth is not None:
      self.bluetooth.cancel()
      await asyncio.gather(self.bluetooth, return_exceptions=True)
      self.bluetooth = None


async def serve(layout: Layout, log: Callable[[str], None]) -> None:
  service = Service(layout, log=log)
  loop = asyncio.get_running_loop()
  for number in (signal.SIGINT, signal.SIGTERM):
    loop.add_signal_handler(number, service.stop)
  await service.run()


def main() -> None:
  from openpilot.common.swaglog import cloudlog
  os.nice(10)   # guidance text can wait for driving-related work
  asyncio.run(serve(Layout.default(), lambda text: cloudlog.info('carplay_guidance: ' + text)))


if __name__ == '__main__':
  main()
