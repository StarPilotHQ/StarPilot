"""Replay original ANCS prompts against raw rlogs and measure card lifetime."""
import argparse
import json
import math
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any

from openpilot.starpilot.gps.source import GPS_SERVICES, bearing, select_location
from openpilot.starpilot.navigation.notification import LocalMapCorroborator, instruction_roads, same_road
from openpilot.starpilot.navigation.notification_text import NAVIGATION_APPS, parse
from openpilot.starpilot.navigation.phone import select_navigation
from openpilot.tools.lib.logreader import LogReader

SECOND = 10**9


class Messages(dict):
  def __init__(self):
    super().__init__()
    self.valid = {}
    self.logMonoTime = {}

  def receive(self, message):
    key = message.which()
    self[key] = getattr(message, key)
    self.valid[key] = message.valid
    self.logMonoTime[key] = message.logMonoTime


def prompts(path):
  result = []
  for line in path.read_text().splitlines():
    row = json.loads(line)
    if row['app'] not in NAVIGATION_APPS:
      continue
    sender = row['sender']
    if sender.casefold().strip() in ('navigation guidance', row.get('appName', '').casefold().strip(), 'google maps'):
      sender = ''
    fields = parse(sender, row['text'])
    if fields:
      wall = round(datetime.fromisoformat(row['at']).timestamp() * SECOND)
      result.append((wall, row['ageMs'], fields, row.get('parsed'), NAVIGATION_APPS[row['app']]))
  return sorted(result, key=lambda entry: entry[0])


def completion(row, road, speed, now):
  """First moving fix on the target road (or first non-link after the ramp), sustained for three seconds."""
  kind = row['fields']['maneuverType']
  matched = road is not None and str(road.roadStatus) in ('matchedNoLimit', 'matchedLimit')
  target = False
  if matched:
    link = str(road.highwayClass).endswith('Link')
    if kind in ('on ramp', 'off ramp'):
      if kind == 'on ramp' and row['fields'].get('maneuverModifier'):
        target = row.get('saw_nonlink', False) and str(road.highwayClass) in ('motorwayLink', 'trunkLink')
      else:
        target = row.get('saw_link', False) and not link
      row['saw_nonlink'] = row.get('saw_nonlink', False) or not link
      row['saw_link'] = row.get('saw_link', False) or link
    else:
      names = [road.roadName, road.wayName, *road.wayRef.split(';')]
      named = any(same_road(name.strip(), row['roads']) for name in names)
      target = named and (kind == 'merge' or row.get('saw_other', False))
      row['saw_other'] = row.get('saw_other', False) or not named
  if not target or speed is None or speed < 1:
    row.pop('entry', None)
  else:
    if now - row.get('last_fix', now) > 2 * SECOND:
      row.pop('entry', None)
    start = row.setdefault('entry', now)
    if now - start >= 3 * SECOND:
      row.setdefault('completed', start)
  row['last_fix'] = now


def replay(files, samples, mode):
  sm, matcher = Messages(), LocalMapCorroborator()
  results = []
  active: dict[str, Any] | None = None
  index = 0
  previous_map = 0
  origin = None
  for path in files:
    events = list(LogReader(str(path), sort_by_time=True))
    offsets = [m.clocks.wallTimeNanos - m.logMonoTime for m in events if m.which() == 'clocks' and m.clocks.wallTimeNanos]
    if not offsets:
      raise ValueError(f'No wall clock in {path.parent.name}')
    offset = int(median(offsets))
    if origin is None:
      origin = events[0].logMonoTime
      while index < len(samples) and samples[index][0] < origin + offset:
        index += 1
    for event in events:
      kind, now = event.which(), event.logMonoTime
      if kind not in (*GPS_SERVICES, 'mapdOut'):
        continue
      sm.receive(event)
      if kind != 'starpilotNavigation':
        continue
      while index < len(samples) and samples[index][0] <= now + offset:
        wall, age, fields, original, source = samples[index]
        index += 1
        if active is not None:
          active['replaced'] = now
        active = {'start': wall - offset, 'fields': fields, 'original': original, 'roads': instruction_roads(fields.get('roadName', '')),
                  'matched': False, 'logged_match': False}
        results.append(active)
        phone: dict[str, Any] = dict(fields, source=source, session='ancs', sequence=index, active=fields['maneuverType'] != 'arrive',
                     untilPassed='distanceMeters' not in fields, observed=wall - offset - round(age * 1e6))
      if active is None:
        continue
      stamp = sm.logMonoTime.get('mapdOut', 0)
      road = sm.get('mapdOut')
      if road is not None:
        matcher.update(road, valid=sm.valid['mapdOut'], event_boot_ns=stamp, received=stamp != previous_map,
                       alive=0 <= now - stamp <= SECOND, now_boot_ns=now)
        previous_map = stamp
      fix = select_location(sm, now, mode=mode)
      if fix and now - fix[0] > 2_500_000_000:
        fix = select_location(sm, now, mode='comma') or fix
      speed = max(0., fix[1].speed) if fix and math.isfinite(fix[1].speed) else None
      nav = event.starpilotNavigation.navigation
      selected = select_navigation({'status': 'noDestination'}, dict(phone, received=now), now_ns=now,
                                   drive_id=origin, local_map=matcher, speed=speed,
                                   fix=(fix[0], None, speed, bearing(fix[1])) if fix else None)
      logged = (nav.source == 'phone:' + phone['source'] and active['original'] is not None and
                nav.instruction.text == active['original']['instruction'])
      for prefix, visible in [('logged', logged and not nav.phoneCardState), ('sim', selected['status'] == 'guiding' and not selected.get('phoneCardState'))]:
        if visible:
          active.setdefault(prefix + '_on', now)
          active.pop(prefix + '_off', None)
        elif prefix + '_on' in active:
          active.setdefault(prefix + '_off', now)
      active['logged_match'] |= logged and nav.controlValid
      active['matched'] |= selected.get('controlValid', False)
      completion(active, road if now - stamp <= SECOND else None, speed, now)
  return origin, results


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('root', type=Path)
  parser.add_argument('route')
  parser.add_argument('samples', type=Path)
  parser.add_argument('--gps', choices=('backup', 'phone', 'comma'), default='backup')
  args = parser.parse_args()
  files = sorted(args.root.glob(args.route + '--*/rlog.zst'), key=lambda p: int(p.parent.name.rsplit('--', 1)[1]))
  if not files:
    parser.error('no route segments found')
  origin, rows = replay(files, prompts(args.samples), args.gps)
  print('Seconds from route start. Excess = clear minus estimated completion. ? = unavailable or route ended.')
  print('step kind       logged/match sim/match  logged-on clear  sim-on clear  completed  excess(log/sim)')
  for i, row in enumerate(rows, 1):
    def stamp(key, row=row):
      t = row.get(key)
      return '-' if t is None else f'{(t - origin) / SECOND:.1f}'
    def clear(prefix, row=row):
      return row.get(prefix + '_off', row.get('replaced') if prefix + '_on' in row else None)
    def delta(t, base):
      return '?' if t is None or base is None else f'{(t - base) / SECOND:.1f}'
    old, new = clear('logged'), clear('sim')
    print(i, row['fields']['maneuverType'], int(row['logged_match']), int(row['matched']), stamp('logged_on'), delta(old, origin),
          stamp('sim_on'), delta(new, origin), stamp('completed'), delta(old, row.get('completed')), delta(new, row.get('completed')))


if __name__ == '__main__':
  main()
