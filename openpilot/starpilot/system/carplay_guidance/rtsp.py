"""RTSP-style messages: incremental, bounded parsing and encoding."""
from __future__ import annotations

import plistlib
from typing import Any
from urllib.parse import urlsplit

MAX_HEAD = 16 * 1024
MAX_BODY = 1024 * 1024      # property lists are a few KB; artwork or similar must still be skippable
PLIST_TYPE = 'application/x-apple-binary-plist'
REASONS = {200: 'OK', 400: 'Bad Request', 403: 'Forbidden', 453: 'Not Enough Bandwidth', 455: 'Method Not Valid In This State',
           500: 'Internal Server Error'}


class RtspError(ValueError):
  pass


class RtspMessage:
  """``first`` holds the three words of the start line."""
  def __init__(self, first: tuple[str, str, str], headers: dict[str, str], body: bytes):
    self.first, self.headers, self.body = first, headers, body

  @property
  def is_response(self) -> bool:
    return '/' in self.first[0]

  @property
  def method(self) -> str:
    return self.first[0].upper()

  @property
  def path(self) -> str:
    try:
      return urlsplit(self.first[1]).path
    except ValueError:
      raise RtspError('Invalid address') from None

  def plist(self) -> dict[str, Any]:
    if not self.body:
      return {}
    try:
      value = plistlib.loads(self.body, fmt=plistlib.FMT_BINARY)
    except Exception:
      raise RtspError('Invalid property list') from None
    if not isinstance(value, dict):
      raise RtspError('Property list is not a dictionary')
    return value

  def reply(self, status: int = 200, body: bytes = b'', content_type: str = '') -> bytes:
    lines = [f'{self.first[2]} {status} {REASONS.get(status, "Error")}']
    if 'cseq' in self.headers:
      lines.append('CSeq: ' + self.headers['cseq'])
    return _join(lines, body, content_type)


def _join(lines: list[str], body: bytes, content_type: str) -> bytes:
  if content_type:
    lines.append('Content-Type: ' + content_type)
  lines.append(f'Content-Length: {len(body)}')
  return ('\r\n'.join(lines) + '\r\n\r\n').encode('latin-1', 'replace') + body


def plist_bytes(value: dict[str, Any]) -> bytes:
  return plistlib.dumps(value, fmt=plistlib.FMT_BINARY)


def command(sequence: int, value: dict[str, Any]) -> bytes:
  return _join(['POST /command RTSP/1.0', f'CSeq: {sequence}'], plist_bytes(value), PLIST_TYPE)


class RtspReader:
  def __init__(self):
    self.buffer = bytearray()
    self.head: tuple[tuple[str, str, str], dict[str, str], int] | None = None

  def push(self, data: bytes) -> None:
    self.buffer += data

  def pop(self) -> RtspMessage | None:
    """One message at a time, because the bytes after a request may be in a different encoding."""
    if self.head is None:
      end = self.buffer.find(b'\r\n\r\n', 0, MAX_HEAD)
      if end < 0:
        if len(self.buffer) >= MAX_HEAD:
          raise RtspError('Header is too long')
        return None
      self.head = self._parse(bytes(self.buffer[:end]))
      del self.buffer[:end + 4]
    first, headers, size = self.head
    if len(self.buffer) < size:
      return None
    body = bytes(self.buffer[:size])
    del self.buffer[:size]
    self.head = None
    return RtspMessage(first, headers, body)

  def take_rest(self) -> bytes:
    rest = bytes(self.buffer)
    self.buffer.clear()
    return rest

  @staticmethod
  def _parse(data: bytes) -> tuple[tuple[str, str, str], dict[str, str], int]:
    start, *lines = data.decode('latin-1').lstrip('\r\n').split('\r\n')
    words = start.split(' ', 2)
    if '/' in words[0] and len(words) == 2:
      words.append('')      # a response without a reason phrase
    if len(words) != 3 or not all(words[:2]) or '/' not in words[0] + words[2]:
      raise RtspError('Invalid start line')
    headers = {}
    for line in lines:
      name, colon, value = line.partition(':')
      if not colon:
        raise RtspError('Invalid header')
      headers[name.strip().lower()] = value.strip()
    length = headers.get('content-length', '0')
    if not (length.isascii() and length.isdigit()) or len(length) > 9 or int(length) > MAX_BODY:
      raise RtspError('Invalid content length')
    return (words[0], words[1], words[2]), headers, int(length)
