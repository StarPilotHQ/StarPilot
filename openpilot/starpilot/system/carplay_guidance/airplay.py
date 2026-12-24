"""The AirPlay side: control server, one phone session, its event, timing, screen and tunnel sockets. Runs on one asyncio loop."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Coroutine
import socket
from typing import Any, Protocol

from openpilot.starpilot.system.carplay_guidance import rtsp
from openpilot.starpilot.system.carplay_guidance.accessory import AccessoryChannel
from openpilot.starpilot.system.carplay_guidance.info import MAIN_SCREEN
from openpilot.starpilot.system.carplay_guidance.pairing import Pairing, PairingError, PhoneStore, auth_setup
from openpilot.starpilot.system.carplay_guidance.secure import Opener, Sealer, SecurityError, derive
from openpilot.starpilot.system.carplay_guidance.tunnel import (NtpClock, PackageError, PackageReader, data_salt, is_timing_reply,
                                                                timing_answer, timing_request)

DATA_STREAM = 130
TUNNEL_CLIENT = 'E9459FD0-BCAD-4C45-820F-1E72447EF2F2'
PAIRING_TYPE = 'application/pairing+tlv8'

READ = 64 * 1024
MAX_CONNECTIONS = 4         # a phone uses one; the rest is room for a reconnect before the old one is noticed
MAX_AUTH_SETUPS = 3
SETUP_LIMIT_S = 60.0        # a connection that has not set up a session by then is dropped
MAX_EVENT_BACKLOG = 256 * 1024
TIMING_INTERVAL_S = 3.0
SILENCE_S = 45.0            # fifteen unanswered timing requests
TUNNEL_WAIT_S = 60.0
KEEPALIVE = (20, 8, 3)      # idle, interval, count: a vanished peer is noticed in 44 s


class Host(Protocol):
  store: PhoneStore
  signer: Any

  def info(self) -> dict[str, Any]: ...
  def tunnel_channel(self) -> AccessoryChannel: ...
  def stage(self, name: str) -> None: ...
  def count(self, name: str, amount: int = 1) -> None: ...
  def disable_bluetooth(self) -> None: ...
  def session_changed(self) -> None: ...
  def tunnel_ended(self, channel: AccessoryChannel) -> None: ...


async def drive(channel: AccessoryChannel, reader: asyncio.StreamReader, decode: Callable[[bytes], bytes],
                write: Callable[[bytes], None]) -> None:
  """Runs a channel over a byte stream until either ends."""
  loop = asyncio.get_running_loop()
  channel.start(loop.time())
  while True:
    for packet in channel.take_output():
      write(packet)
    if channel.closed:
      return
    try:
      async with asyncio.timeout_at(channel.next_deadline()):
        data = await reader.read(READ)
    except TimeoutError:
      channel.poll(loop.time())
      continue
    if not data:
      return
    channel.receive(decode(data), loop.time())
    channel.poll(loop.time())


def keep_alive(writer: asyncio.StreamWriter | asyncio.BaseTransport) -> None:
  sock = writer.get_extra_info('socket')
  if sock is None or sock.family not in (socket.AF_INET, socket.AF_INET6):
    return
  sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
  for name, value in zip(('TCP_KEEPIDLE', 'TCP_KEEPINTVL', 'TCP_KEEPCNT'), KEEPALIVE, strict=True):
    if hasattr(socket, name):
      sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
  if hasattr(socket, 'TCP_USER_TIMEOUT'):
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, int(SILENCE_S * 1000))


class Tasks:
  """Background tasks that end with their owner."""
  def __init__(self):
    self.running: set[asyncio.Task] = set()

  def start(self, work: Coroutine) -> asyncio.Task:
    task = asyncio.create_task(work)
    self.running.add(task)
    task.add_done_callback(self.running.discard)
    return task

  async def close(self) -> None:
    pending = [task for task in self.running if task is not asyncio.current_task()]
    for task in pending:
      task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


class Discard(asyncio.BufferedProtocol):
  """Reads the picture into one reused buffer and forgets it."""
  buffer = memoryview(bytearray(256 * 1024))

  def __init__(self, session: PhoneSession):
    self.session = session
    self.transport: asyncio.BaseTransport | None = None

  def connection_made(self, transport: asyncio.BaseTransport) -> None:
    self.transport = transport
    if not self.session.admit(transport):
      transport.close()
      return
    keep_alive(transport)
    self.session.screens.add(transport)
    self.session.host.stage('screen stream open')

  def get_buffer(self, sizehint: int) -> memoryview:
    return self.buffer

  def buffer_updated(self, nbytes: int) -> None:
    self.session.heard()
    self.session.host.count('screenBytes', nbytes)

  def connection_lost(self, exc: Exception | None) -> None:
    if self.transport is not None:
      self.session.screens.discard(self.transport)


class Timing(asyncio.DatagramProtocol):
  def __init__(self, session: PhoneSession):
    self.session, self.clock = session, NtpClock()
    self.transport: asyncio.DatagramTransport | None = None

  def connection_made(self, transport) -> None:
    self.transport = transport

  def datagram_received(self, data: bytes, addr) -> None:
    received = self.clock.now()
    if addr[0] != self.session.peer or self.transport is None:
      return
    if is_timing_reply(data):
      self.session.answers_timing = True
      self.session.heard()
    elif (answer := timing_answer(data, received, self.clock.now())) is not None:
      self.session.heard()
      self.transport.sendto(answer, addr)

  def ask(self, port: int) -> None:
    if self.transport is not None and not self.transport.is_closing():
      self.transport.sendto(timing_request(self.clock.now()), (self.session.peer, port))


class PhoneSession:
  def __init__(self, server: AirplayServer, peer: str, phone: bytes, shared: bytes):
    self.server, self.host, self.peer, self.phone, self.shared = server, server.host, peer, phone, shared
    self.tasks = Tasks()
    self.listeners: dict[str, asyncio.AbstractServer] = {}
    self.screens: set[asyncio.BaseTransport] = set()
    self.writers: set[asyncio.StreamWriter] = set()
    self.timing: Timing | None = None
    self.timing_port = 0
    self.answers_timing = False
    self.event_writer: asyncio.StreamWriter | None = None
    self.event_sealer: Sealer | None = None
    self.backlog: deque[bytes] = deque()
    self.backlog_size = 0
    self.sequence = 0
    self.tunnel: asyncio.Task | None = None
    self.closed = False
    self.failure = ''       # set when the control connection should end with the session
    self.hang_up: Callable[[], None] = lambda: None
    loop = asyncio.get_running_loop()
    self.now = loop.time
    self.last_heard = self.tunnel_wait = self.now()

  def heard(self) -> None:
    self.last_heard = self.now()

  def admit(self, transport) -> bool:
    peer = transport.get_extra_info('peername')
    return not self.closed and bool(peer) and peer[0] == self.peer

  async def _listen(self, name: str, serve) -> int:
    self._unlisten(name)
    listener = await asyncio.start_server(serve, self.server.address, 0, backlog=2)
    if self.closed:
      listener.close()
      raise ConnectionError('Session is closed')
    self.listeners[name] = listener
    return listener.sockets[0].getsockname()[1]

  def _unlisten(self, name: str) -> None:
    if (listener := self.listeners.pop(name, None)) is not None:
      listener.close()

  async def open(self, timing_port: Any) -> dict[str, Any]:
    self.timing_port = timing_port if type(timing_port) is int and 0 < timing_port < 65536 else 0
    if self.timing is None:
      timing = Timing(self)
      transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: timing, local_addr=(self.server.address, 0))
      self.timing = timing
      if self.closed:
        transport.close()
        raise ConnectionError('Session is closed')
      self.tasks.start(self._watch())
    event_port = await self._listen('event', self._event)
    return {'timingPort': self.timing.transport.get_extra_info('sockname')[1], 'eventPort': event_port,
            'enabledFeatures': ['iAPChannel', 'viewAreas']}

  async def add_streams(self, streams: Any) -> list[dict[str, Any]]:
    replies: list[dict[str, Any]] = []
    for stream in streams[:8] if isinstance(streams, list) else []:
      if not isinstance(stream, dict):
        continue
      if stream.get('type') == MAIN_SCREEN:
        self._drop_screen()
        listener = await asyncio.get_running_loop().create_server(lambda: Discard(self), self.server.address, 0, backlog=2)
        self.listeners['screen'] = listener
        replies.append({'type': MAIN_SCREEN, 'dataPort': listener.sockets[0].getsockname()[1]})
      elif stream.get('type') == DATA_STREAM and str(stream.get('clientTypeUUID', '')).upper() == TUNNEL_CLIENT:
        seed = stream.get('seed')
        if type(seed) is not int:
          self.host.stage('tunnel offered without a seed')
          continue
        key = derive(self.shared, data_salt(seed), 'DataStream-Output-Encryption-Key')
        port = await self._listen('tunnel', lambda reader, writer, key=key: self._tunnel(reader, writer, key))
        reply = {'type': DATA_STREAM, 'streamID': 1, 'dataPort': port}
        if type(stream.get('streamConnectionID')) is int:
          reply['streamConnectionID'] = stream['streamConnectionID']
        replies.append(reply)
    if self.closed:
      self._close_sockets()
      raise ConnectionError('Session is closed')
    self.host.stage('streams accepted: ' + (', '.join(str(reply['type']) for reply in replies) or 'none'))
    return replies

  def drop_streams(self, streams: list) -> None:
    kinds = {stream.get('type') for stream in streams if isinstance(stream, dict)}
    if MAIN_SCREEN in kinds:
      self._drop_screen()
    if DATA_STREAM in kinds:
      self._unlisten('tunnel')
      if self.tunnel is not None:
        self.tunnel.cancel()

  def _drop_screen(self) -> None:
    self._unlisten('screen')
    for transport in list(self.screens):
      transport.close()

  async def _event(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    if not self.admit(writer):
      writer.close()
      return
    if self.event_writer is not None:
      self.event_writer.close()
    keep_alive(writer)
    sealer = Sealer(derive(self.shared, 'Events-Salt', 'Events-Write-Encryption-Key'))
    opener = Opener(derive(self.shared, 'Events-Salt', 'Events-Read-Encryption-Key'))
    self.event_writer, self.event_sealer = writer, sealer
    self.writers.add(writer)
    self.host.stage('event channel open')
    messages = rtsp.RtspReader()
    try:
      while self.backlog:
        data = self.backlog.popleft()
        self.backlog_size -= len(data)
        writer.write(sealer.seal(data))
      while data := await reader.read(READ):
        self.heard()
        messages.push(opener.feed(data))
        while (message := messages.pop()) is not None:
          if not message.is_response:
            writer.write(sealer.seal(message.reply()))
        await writer.drain()
    except (OSError, SecurityError, rtsp.RtspError):
      self.host.stage('event channel error')
    finally:
      if self.event_writer is writer:
        self.event_writer = self.event_sealer = None
      self.writers.discard(writer)
      writer.close()

  def send_command(self, value: dict[str, Any]) -> None:
    self.sequence += 1
    data = rtsp.command(self.sequence, value)
    if self.event_writer is not None and self.event_sealer is not None:
      self.event_writer.write(self.event_sealer.seal(data))
      size = self.event_writer.transport.get_write_buffer_size()
    else:
      self.backlog.append(data)
      self.backlog_size += len(data)
      size = self.backlog_size
    if size > MAX_EVENT_BACKLOG:
      self.fail('event channel is not being read')

  async def _tunnel(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, key: bytes) -> None:
    if not self.admit(writer) or self.tunnel is not None:
      writer.close()
      return
    self.tunnel = asyncio.current_task()
    keep_alive(writer)
    self.writers.add(writer)
    self.host.stage('tunnel open')
    opener, packages, channel = Opener(key), PackageReader(), self.host.tunnel_channel()

    def decode(data: bytes) -> bytes:
      self.heard()
      return packages.feed(opener.feed(data))

    def send(data: bytes) -> None:
      if not self.closed:
        self.send_command({'type': 'iAPSendMessage', 'params': {'data': data}})

    try:
      await drive(channel, reader, decode, send)
    except (OSError, SecurityError, PackageError) as error:
      self.host.stage('tunnel error: ' + (str(error) if isinstance(error, ValueError) else type(error).__name__))
    finally:
      failure = channel.failure
      channel.close(self.now())
      for packet in channel.take_output():
        send(packet)
      self.host.tunnel_ended(channel)
      self.tunnel, self.tunnel_wait = None, self.now()
      self.writers.discard(writer)
      writer.close()
    if failure:
      self.fail('tunnel: ' + failure)

  async def _watch(self) -> None:
    while True:
      await asyncio.sleep(TIMING_INTERVAL_S)
      if self.timing is not None and self.timing_port:
        self.timing.ask(self.timing_port)
      now = self.now()
      if self.answers_timing and now - self.last_heard > SILENCE_S:
        self.fail('phone went silent')
      elif self.tunnel is None and now - self.tunnel_wait > TUNNEL_WAIT_S:
        self.fail('no guidance tunnel')

  def fail(self, reason: str) -> None:
    if not self.closed and not self.failure:
      self.failure = reason
      self.host.stage('session ended: ' + reason)
      self.server.end_session(self)

  def _close_sockets(self) -> None:
    for name in list(self.listeners):
      self._unlisten(name)
    for transport in list(self.screens):
      transport.close()

  async def close(self) -> None:
    if self.closed:
      return
    tunnel = self.tunnel
    if tunnel is not None and tunnel is not asyncio.current_task():
      # Ended first, so its farewell still finds the event channel.
      tunnel.cancel()
      await asyncio.gather(tunnel, return_exceptions=True)
    self.closed = True
    self._close_sockets()
    for writer in list(self.writers):
      writer.close()
    if self.timing is not None and self.timing.transport is not None:
      self.timing.transport.close()
    await self.tasks.close()


class Connection:
  """One control connection: requests in, replies out, encrypted once pair-verify is done."""
  def __init__(self, server: AirplayServer, peer: str):
    self.server, self.host, self.peer = server, server.host, peer
    self.pairing = Pairing(server.host.store)
    self.reader = rtsp.RtspReader()
    self.sealer: Sealer | None = None
    self.opener: Opener | None = None
    self.session: PhoneSession | None = None
    self.auth_setups = 0
    self.infos = 0
    self.hang_up: Callable[[], None] = lambda: None

  async def feed(self, data: bytes, write: Callable[[bytes], None]) -> None:
    self.reader.push(self.opener.feed(data) if self.opener is not None else data)
    while (request := self.reader.pop()) is not None:
      reply = await self.answer(request)
      write(self.sealer.seal(reply) if self.sealer is not None else reply)
      if self.pairing.shared is not None and self.sealer is None:
        shared = self.pairing.shared
        self.sealer = Sealer(derive(shared, 'Control-Salt', 'Control-Read-Encryption-Key'))
        self.opener = Opener(derive(shared, 'Control-Salt', 'Control-Write-Encryption-Key'))
        self.reader.push(self.opener.feed(self.reader.take_rest()))

  async def answer(self, request: rtsp.RtspMessage) -> bytes:
    if request.is_response:
      raise rtsp.RtspError('Unexpected response')
    method, path = request.method, request.path
    if method == 'SETUP':
      return await self._setup(request)
    if method == 'TEARDOWN':
      await self._teardown(request)
    elif path == '/pair-setup' and self.sealer is None:
      self.host.stage('pair-setup')
      return request.reply(200, self.pairing.setup(request.body), PAIRING_TYPE)
    elif path == '/pair-verify' and self.sealer is None:
      reply = self.pairing.verification(request.body)
      self.host.stage('pair-verified' if self.pairing.shared is not None else 'pair-verify')
      return request.reply(200, reply, PAIRING_TYPE)
    elif path == '/auth-setup':
      self.auth_setups += 1
      if self.auth_setups > MAX_AUTH_SETUPS:
        raise PairingError('Too many auth-setup requests')
      self.host.stage('auth-setup')
      return request.reply(200, auth_setup(request.body, self.host.signer), 'application/octet-stream')
    elif path == '/info':
      if not self.infos:
        self.host.stage('info sent')
      self.infos += 1
      return request.reply(200, rtsp.plist_bytes(self.host.info()), rtsp.PLIST_TYPE)
    elif path == '/command' and self.sealer is not None and request.plist().get('type') == 'disableBluetooth':
      self.host.stage('phone asked to end Bluetooth')
      self.host.disable_bluetooth()
    return request.reply()

  async def _setup(self, request: rtsp.RtspMessage) -> bytes:
    if self.sealer is None or self.pairing.shared is None:
      return request.reply(403)
    body, result = request.plist(), {}
    if self.session is None or self.session.closed:
      session = PhoneSession(self.server, self.peer, self.pairing.phone, self.pairing.shared)
      if not await self.server.begin_session(session):
        self.host.stage('another phone was turned away')
        return request.reply(453)
      self.session, session.hang_up = session, self.hang_up
      result = await self.session.open(body.get('timingPort'))
      self.host.stage('session set up')
    elif 'streams' not in body:
      result = await self.session.open(body.get('timingPort'))
    if 'streams' in body:
      result = {**result, 'streams': await self.session.add_streams(body['streams'])}
    return request.reply(200, rtsp.plist_bytes(result), rtsp.PLIST_TYPE)

  async def _teardown(self, request: rtsp.RtspMessage) -> None:
    if self.session is None:
      return
    streams = request.plist().get('streams')
    if isinstance(streams, list) and streams:
      self.session.drop_streams(streams)
    else:
      self.host.stage('phone ended the session')
      session, self.session = self.session, None
      await self.server.finish_session(session)


class AirplayServer:
  def __init__(self, host: Host, address: str, port: int):
    self.host, self.address, self.port = host, address, port
    self.listener: asyncio.AbstractServer | None = None
    self.session: PhoneSession | None = None
    self.last_failure = ''
    self.connections = Tasks()
    self.cleanup = Tasks()

  async def start(self) -> None:
    self.listener = await asyncio.start_server(self._connection, self.address, self.port, backlog=MAX_CONNECTIONS)
    self.port = self.listener.sockets[0].getsockname()[1]

  async def close(self) -> None:
    if self.listener is not None:
      self.listener.close()
    if self.session is not None:
      await self.finish_session(self.session)
    await self.connections.close()
    await self.cleanup.close()

  async def begin_session(self, session: PhoneSession) -> bool:
    old = self.session
    if old is not None:
      if old.phone != session.phone:
        return False
      old.failure = old.failure or 'replaced'
      await self.finish_session(old)
      if self.session is not None:
        return False
    self.session, self.last_failure = session, ''
    self.host.session_changed()
    return True

  async def finish_session(self, session: PhoneSession) -> None:
    await session.close()
    if session.failure:
      session.hang_up()
    if self.session is session:
      self.session, self.last_failure = None, session.failure
      self.host.session_changed()

  def end_session(self, session: PhoneSession) -> None:
    self.cleanup.start(self.finish_session(session))

  async def _connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    peer = writer.get_extra_info('peername')
    if not peer or len(self.connections.running) >= MAX_CONNECTIONS:
      writer.close()
      return
    task = asyncio.current_task()
    self.connections.running.add(task)
    task.add_done_callback(self.connections.running.discard)
    keep_alive(writer)
    connection = Connection(self, peer[0])
    connection.hang_up = writer.close
    self.host.stage('phone connected to AirPlay')
    loop = asyncio.get_running_loop()
    limit = loop.time() + SETUP_LIMIT_S
    try:
      while True:
        session = connection.session
        if session is not None and session.closed:
          break
        if session is not None:
          limit = loop.time() + SETUP_LIMIT_S   # runs again once the session has ended
        async with asyncio.timeout_at(limit if session is None else None):
          data = await reader.read(READ)
        if not data:
          break
        if session is not None:
          session.heard()
        await connection.feed(data, writer.write)
        await writer.drain()
    except (OSError, SecurityError, PairingError, rtsp.RtspError) as error:
      self.host.stage('control connection error: ' + (str(error) if isinstance(error, ValueError) else type(error).__name__))
    finally:
      writer.close()
      if connection.session is not None:
        await self.finish_session(connection.session)
