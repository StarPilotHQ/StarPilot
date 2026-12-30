"""Meter ZeroG downloads and ordinary Python service traffic on Prime.

Count application bytes in both directions, plus an allowance for connection
setup. Native code with device privileges can bypass this guard.
"""
import errno
import fcntl
import json
import socket
import ssl
import threading
import time

DAILY_BYTES = 1024 * 1024
DAILY_DOWNLOAD_BYTES = 8 * 1024 * 1024
BLOCK = 8192
INTERNET = (socket.AF_INET, socket.AF_INET6)


class Budget:
  def __init__(self, root, write, *, downloads=False):
    self.path = root / ("download-usage.json" if downloads else "service-usage.json")
    self.limit = DAILY_DOWNLOAD_BYTES if downloads else DAILY_BYTES
    self.write = write
    self.lock = threading.Lock()
    self.day = ""
    self.credit = 0
    self.denied = 0

  def reserve(self, size, *, partial=False):
    # Reserve small blocks across workers before using them. A restart cannot refill the budget.
    with self.lock:
      day = time.strftime("%Y-%m-%d", time.gmtime())
      if day != self.day:
        self.day, self.credit = day, 0
      if size > self.credit:
        with self.path.with_suffix(".lock").open("a") as lock:
          fcntl.flock(lock, fcntl.LOCK_EX)
          try:
            record = json.loads(self.path.read_bytes())
          except FileNotFoundError:
            record = {"day": day, "used": 0}
          used = 0 if record["day"] < day else record["used"]
          if record["day"] > day or type(used) is not int or not 0 <= used <= self.limit:
            raise OSError("Invalid ZeroG usage record")
          amount = min(self.limit - used, max(BLOCK, size - self.credit))
          if amount and (partial or amount + self.credit >= size):
            self.write(self.path, json.dumps({"day": day, "used": used + amount}).encode())
            self.credit += amount
      if size > self.credit and not (partial and self.credit):
        self.denied += 1
        raise OSError(errno.EDQUOT, "Prime data limit reached")
      count = min(self.credit, size)
      self.credit -= count
      return count

  def receive(self, sock, size, read):
    if sock.type == socket.SOCK_DGRAM:
      # A short read would silently discard the rest of a datagram.
      return self.read(min(65535, size), read, partial=False)
    return self.read(min(BLOCK, size), read)

  def read(self, size, read, *, partial=True):
    if size < 0:
      raise ValueError("Negative read length")
    count = self.reserve(size, partial=partial)
    used = 0
    day = self.day
    try:
      result = read(count)
      value = result[0] if isinstance(result, tuple) else result
      used = value if isinstance(value, int) else len(value)
      return result
    finally:
      with self.lock:
        if self.day == day:
          self.credit += count - used


def install(root, write):
  # Only invoked in a fresh metered child. The supervisor's Unix channel is never charged.
  budget = Budget(root, write)

  def wrap(cls, name, handler):
    original = getattr(cls, name)

    def guarded(sock, *args, **kwargs):
      if sock.family not in INTERNET:
        return original(sock, *args, **kwargs)
      return handler(original, sock, *args, **kwargs)

    setattr(cls, name, guarded)

  def connect(fn, sock, *args, **kwargs):
    budget.reserve(4096)
    return fn(sock, *args, **kwargs)

  def send(fn, sock, data, *args, **kwargs):
    budget.reserve(memoryview(data).nbytes + 64)
    return fn(sock, data, *args, **kwargs)

  def recv(fn, sock, size, *args):
    return budget.receive(sock, size, lambda n: fn(sock, n, *args))

  def recv_into(fn, sock, buffer, nbytes=0, flags=0):
    return budget.receive(sock, nbytes or memoryview(buffer).nbytes, lambda n: fn(sock, buffer, n, flags))

  def tls_read(fn, sock, size=1024, buffer=None, **kwargs):
    size = kwargs.get("len", size)
    if not size and buffer is not None:
      size = memoryview(buffer).nbytes
    return budget.receive(sock, size, lambda n: fn(sock, n, buffer))

  def sendfile(fn, sock, file, offset=0, count=None):
    return sock._sendfile_use_send(file, offset, count)

  def unsupported(fn, sock, *args, **kwargs):
    raise OSError(errno.EOPNOTSUPP, "Use unmetered networking for this transfer")

  for name in ("connect", "connect_ex"):
    wrap(socket.socket, name, connect)
  for name in ("send", "sendall", "sendto"):
    wrap(socket.socket, name, send)
  for name in ("recv", "recvfrom"):
    wrap(socket.socket, name, recv)
  for name in ("recv_into", "recvfrom_into"):
    wrap(socket.socket, name, recv_into)
  wrap(socket.socket, "sendfile", sendfile)
  for name in ("sendmsg", "recvmsg", "recvmsg_into"):
    wrap(socket.socket, name, unsupported)
  # SSLSocket.sendall and recv[_into] delegate to send and read respectively.
  for name in ("send", "write"):
    wrap(ssl.SSLSocket, name, send)
  wrap(ssl.SSLSocket, "read", tls_read)
  return budget
