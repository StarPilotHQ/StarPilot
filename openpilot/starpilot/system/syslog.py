#!/usr/bin/env python3
"""Reads AGNOS 21's /var/log/messages with the journalctl options we use, in journalctl's formats."""
from __future__ import annotations

import argparse
import json
import mmap
import re
import socket
import sys
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

LOG = Path('/var/log/messages')  # when it's full it becomes messages.1, see AGNOS's rsyslog.conf
LINE = re.compile(rb'(\S+) (\d) ([^\s:\[]+)(?:\[(\d+)\])?:? ?(.*)', re.S)
UNIT_TAGS = {'bluetooth': ('bluetooth', 'bluetoothd'), 'bluealsa': ('bluealsa', 'bluealsad')}  # what it prints, and what it logs by itself
SPAN = {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}


@dataclass
class Entry:
  when: datetime
  priority: int
  tag: str
  pid: int
  message: str

  def journal(self) -> dict[str, str]:
    """As journald has it."""
    pid = {'_PID': str(self.pid)} if self.pid else {}
    return {'__REALTIME_TIMESTAMP': str(int(self.when.timestamp() * 1e6)), 'PRIORITY': str(self.priority),
            'SYSLOG_IDENTIFIER': self.tag, **pid, 'MESSAGE': self.message}


def parse(line: bytes) -> Entry | None:
  match = LINE.fullmatch(line)
  if match is None:
    return None
  try:
    when = datetime.fromisoformat(match[1].decode())
  except ValueError:
    return None
  if when.tzinfo is None:
    return None
  return Entry(when, int(match[2]), match[3].decode(errors='replace'), int(match[4] or 0), match[5].decode(errors='replace'))


def backwards(path: Path) -> Iterator[bytes]:
  """Its lines, the newest first"""
  try:
    with path.open('rb') as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
      end = len(data)
      while end > 0:
        start = data.rfind(b'\n', 0, end - 1) + 1
        yield data[start:end].rstrip(b'\n')
        end = start
  except (FileNotFoundError, ValueError):  # there's none yet, or it's empty
    return


def read(tags: set[str] | None = None, since: datetime | None = None, until: datetime | None = None, lines: int | None = None,
         grep: str = '', path: Path = LOG) -> list[Entry]:
  """The newest matching entries, the oldest first"""
  found: deque[Entry] = deque()
  wanted = tuple(tag.encode() for tag in tags) if tags is not None else None
  pattern = re.compile(grep)
  for file in (path, path.with_name(path.name + '.1')):
    for number, line in enumerate(backwards(file)):
      if lines is not None and len(found) >= lines:
        return list(found)
      # parsing is slow: of the lines that can't match, only some are, to notice when they're too old
      if number % 256 and wanted is not None and not any(tag in line for tag in wanted):
        continue
      entry = parse(line)
      if entry is None:
        continue
      if since is not None and entry.when < since:
        return list(found)
      if (until is None or entry.when <= until) and (tags is None or entry.tag in tags) and pattern.search(entry.message):
        found.appendleft(entry)
  return list(found)


def timestamp(value: str, now: datetime) -> datetime:
  if value.startswith('@'):
    return datetime.fromtimestamp(float(value[1:]), UTC)
  if match := re.fullmatch(r'-(\d+)([smhd])', value):
    return now - timedelta(seconds=int(match[1]) * SPAN[match[2]])
  if value.endswith(' UTC'):
    return datetime.fromisoformat(value.removesuffix(' UTC')).replace(tzinfo=UTC)
  return datetime.fromisoformat(value).astimezone()


def show(entry: Entry, output: str, zone=None) -> str:
  if output == 'json':
    return json.dumps(entry.journal())
  if output == 'cat':
    return entry.message
  when = entry.when.astimezone(zone)
  stamp = f'{when.timestamp():.6f}' if output == 'short-unix' else \
          when.strftime('%Y-%m-%dT%H:%M:%S') + (f'.{when.microsecond:06d}' if output == 'short-iso-precise' else '') + when.strftime('%z')
  pid = f'[{entry.pid}]' if entry.pid else ''
  return f'{stamp} {socket.gethostname()} {entry.tag}{pid}: {entry.message}'


def main(argv: list[str] | None = None, path: Path = LOG) -> int:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('-u', '--unit', action='append', default=[])
  parser.add_argument('-t', '--identifier', action='append', default=[])
  parser.add_argument('-k', '--dmesg', action='store_true')
  parser.add_argument('-n', '--lines', type=int)
  parser.add_argument('-o', '--output', default='short-iso', choices=('short-iso', 'short-iso-precise', 'short-unix', 'json', 'cat'))
  parser.add_argument('--since')
  parser.add_argument('--until')
  parser.add_argument('--grep', default='')
  parser.add_argument('--utc', action='store_true')
  for ignored in ('--no-pager', '--quiet', '-q'):
    parser.add_argument(ignored, action='store_true', help=argparse.SUPPRESS)
  parser.add_argument('--output-fields', help=argparse.SUPPRESS)
  parser.add_argument('comm', nargs='*', help='_COMM=<name>')
  argv = sys.argv[1:] if argv is None else argv
  args = parser.parse_args(re.sub(r'(^|\0)(--since|--until)\0', r'\1\2=', '\0'.join(argv)).split('\0') if argv else argv)  # -2h isn't an option

  tags = {*args.identifier, *(match.removeprefix('_COMM=') for match in args.comm), *(['kernel'] if args.dmesg else [])}
  for unit in args.unit:
    unit = unit.removesuffix('.service')
    tags.update(UNIT_TAGS.get(unit, (unit,)))
  now = datetime.now(UTC)
  since, until = (timestamp(value, now) if value else None for value in (args.since, args.until))
  for entry in read(tags or None, since, until, args.lines, args.grep, path):
    print(show(entry, args.output, UTC if args.utc else None))
  return 0


if __name__ == '__main__':
  sys.exit(main())
