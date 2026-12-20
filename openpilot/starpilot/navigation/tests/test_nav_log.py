import json
import os
from types import SimpleNamespace as NS

import pytest

from openpilot.starpilot.navigation import nav_log


@pytest.fixture
def folder(tmp_path, monkeypatch):
  monkeypatch.delenv('NAV_LOG_PATH', raising=False)
  monkeypatch.setattr(nav_log, '_test_writes', True)
  monkeypatch.setenv('STARPORT_DIR', str(tmp_path))
  monkeypatch.setattr(nav_log, '_current', None)
  return tmp_path / 'logs'


def lines(path):
  return [json.loads(line) for line in path.read_text().splitlines()]


def test_writes_one_json_line_per_event_into_a_dated_file(folder):
  nav_log.write('navmapd', 'tick', maps=9, dist_m=120.)
  nav_log.write('ui', 'prompt', shown=True)
  found = nav_log.files(folder)
  assert len(found) == 1 and nav_log.FILE_NAME.fullmatch(found[0].name)
  first, second = lines(found[0])
  assert (first['proc'], first['event'], first['maps'], first['dist_m']) == ('navmapd', 'tick', 9, 120.)
  assert (second['proc'], second['event'], second['shown']) == ('ui', 'prompt', True)
  assert found[0].stat().st_mode & 0o777 == 0o600


def test_starts_a_new_file_when_full_or_idle_and_keeps_the_newest(folder, monkeypatch):
  monkeypatch.setattr(nav_log, 'MAX_BYTES', 300)
  monkeypatch.setattr(nav_log, 'MAX_FILES', 2)
  clock = [nav_log.time.time()]
  monkeypatch.setattr(nav_log.time, 'time', lambda: clock[0])
  for _ in range(5):
    nav_log.write('navmapd', 'tick', pad='x' * 150)
    clock[0] += 2
  found = nav_log.files(folder)
  assert len(found) == 2 and all(len(lines(path)) == 1 for path in found)
  monkeypatch.setattr(nav_log, 'MAX_BYTES', 1 << 20)
  nav_log.write('navmapd', 'tick')
  newest = nav_log.files(folder)[0]
  os.utime(newest, (clock[0] - nav_log.IDLE_GAP_S - 1,) * 2)
  clock[0] += 2
  nav_log.write('navmapd', 'tick')
  assert nav_log.files(folder)[0] != newest


def test_long_lines_are_cut_without_their_content_and_failures_are_dropped(folder, monkeypatch):
  nav_log.write('navmapd', 'tick', pad='secret' * 1000)
  record = lines(nav_log.files(folder)[0])[0]
  assert record['event'] == 'tick' and record['truncated'] is True and 'secret' not in json.dumps(record)
  monkeypatch.setattr(nav_log.os, 'write', lambda *args: (_ for _ in ()).throw(OSError))
  nav_log.write('navmapd', 'tick')


def test_nothing_is_written_under_pytest_without_a_path(tmp_path, monkeypatch):
  monkeypatch.setenv('STARPORT_DIR', str(tmp_path))
  monkeypatch.setattr(nav_log, '_current', None)
  nav_log.write('navmapd', 'tick')
  assert nav_log.files(tmp_path / 'logs') == []


def test_post_never_waits_and_the_writer_applies_the_setting(monkeypatch):
  class Stop(Exception):
    pass

  queued = [('soundd', 'chime', True, {'sound': 'engage'}), ('navmapd', 'start', False, {'model': 'n16t'}), ('ui', 'prompt', True, {'shown': True})]

  class Pending:
    def __init__(self):
      self.put = []

    def put_nowait(self, item):
      self.put.append(item)

    def get(self):
      if not queued:
        raise Stop
      return queued.pop(0)

  pending, written = Pending(), []
  monkeypatch.setattr(nav_log, '_pending', pending)
  nav_log.post('soundd', 'chime', gated=True, sound='engage')
  nav_log.post('navmapd', 'tick', maps=3)
  assert pending.put == [('soundd', 'chime', True, {'sound': 'engage'}), ('navmapd', 'tick', False, {'maps': 3})]

  setting = iter((False, True))
  monkeypatch.setattr(nav_log, 'wanted', lambda: next(setting))
  monkeypatch.setattr(nav_log, '_commit', lambda: '431431ac2bee')
  monkeypatch.setattr(nav_log, 'write', lambda process, event, **values: written.append((process, event, values)))

  def drain_once():
    real_get = pending.get

    def get():
      try:
        return real_get()
      except Stop:
        raise SystemExit from None
    pending.get = get
    with pytest.raises(SystemExit):
      nav_log._drain()
  drain_once()
  assert written == [('navmapd', 'start', {'model': 'n16t', 'commit': '431431ac2bee'}), ('ui', 'prompt', {'shown': True})]

  monkeypatch.setattr(nav_log, '_pending', NS(put_nowait=lambda item: (_ for _ in ()).throw(nav_log.queue.Full)))
  nav_log.post('ui', 'prompt', gated=True)


def test_setting_is_read_at_most_twice_a_minute(monkeypatch):
  from openpilot.common import params as params_module
  from openpilot.starpilot.navigation import nav_model_feed
  reads = []
  monkeypatch.setattr(params_module, 'Params', lambda: None)
  monkeypatch.setattr(nav_model_feed, 'enabled', lambda params: reads.append(1) or True)
  monkeypatch.setattr(nav_log, '_wanted', [-1e9, False])
  assert nav_log.wanted(100.) and nav_log.wanted(120.) and len(reads) == 1
  assert nav_log.wanted(131.) and len(reads) == 2


def test_only_listed_navigation_words_are_kept():
  assert nav_log.kind_word('turn') == 'turn' and nav_log.kind_word('End Of Road') == 'end of road' and nav_log.kind_word('') == ''
  assert nav_log.kind_word('Turn left onto Private Rd') == 'other'
  assert nav_log.side_word('sharpLeft') == 'sharpleft' and nav_log.side_word('slight right') == 'slightright' and nav_log.side_word('') == ''
  assert nav_log.side_word('toward 12 Private Rd') == 'other'
  assert nav_log.status_word('guiding') == 'guiding' and nav_log.status_word('at 12 Private Rd') == '' and nav_log.status_word(None) == ''
  assert nav_log.nav_word('guiding') == 'guiding' and nav_log.nav_word('Mainstreet') == 'other' and nav_log.nav_word('') == ''


def test_prompt_log_writes_changes_only():
  seen = []
  log = nav_log.PromptLog(write=lambda process, event, **values: seen.append((process, event, values)))
  prompt = NS(cue='autoLeft', signal_side='left', turn_imminent=False, distance_m=64.4)
  log.update(None)
  log.update(prompt)
  log.update(prompt)
  log.update(NS(cue='autoLeft', signal_side='left', turn_imminent=True, distance_m=20.))
  log.update(NS(cue='slowing', signal_side=None, turn_imminent=False, distance_m=10.))
  log.update(None)
  assert seen == [('ui', 'prompt', dict(shown=True, cue='autoLeft', side='left', imminent=False, dist_m=64.)),
                  ('ui', 'prompt', dict(shown=True, cue='autoLeft', side='left', imminent=True, dist_m=20.)),
                  ('ui', 'prompt', dict(shown=False))]


def frame(distance=120., blinker=False, status='guiding'):
  line = NS(y=[1.6])
  model = NS(laneLines=[line, NS(y=[-1.7]), NS(y=[1.6]), line], laneLineProbs=[.1, .9, .8, .1],
             action=NS(desiredAcceleration=-.4, desiredCurvature=-.0004, shouldStop=False), meta=NS(laneChangeState='off'))
  sm = {'carState': NS(vEgo=12., aEgo=-.5, leftBlinker=blinker, rightBlinker=False, gasPressed=False, brakePressed=False,
                       steeringAngleDeg=-3.2, steeringTorque=12., steeringPressed=False),
        'carControl': NS(latActive=True, longActive=True, actuators=NS(accel=-.45)), 'modelV2': model,
        'longitudinalPlan': NS(aTarget=-.46, longitudinalPlanSource='e2e'), 'selfdriveState': NS(experimentalMode=True)}
  nav = NS(status=status, instruction=NS(maneuverType='turn', maneuverModifier='left', distanceMeters=distance, text='Turn left onto Private Rd'))
  return sm, nav


def test_recorder_logs_twice_a_second_near_a_turn_and_rarely_elsewhere():
  seen = []
  recorder = nav_log.Recorder(write=lambda process, event, **values: seen.append((event, values)),
                              ceiling=lambda sm, now_ns: {'rule_mps': 6.26, 'rule_guided_mps': 8.94})
  sm, nav = frame()
  second = 1_000_000_000
  for step in range(20):
    recorder.packet(True, True, 60., step % 2 == 0)
    recorder.model_frame(True, 40 + step)
    recorder.model_frame(False, 0)
    recorder.tick(sm, nav, 10 * second + step * 100_000_000, 'n16t')
  assert [event for event, _ in seen] == ['start'] + ['tick'] * 4
  assert seen[0][1] == {'model': 'n16t'}
  tick = seen[2][1]
  assert (tick['sent'], tick['maps'], tick['maneuvers'], tick['model_frames'], tick['model_maps']) == (5, 5, 5, 10, 5)
  assert tick['drawn_maps'] in (2, 3)
  assert (tick['draw_ms'], tick['draw_max_ms'], tick['map_age_max_ms']) == (60., 60., 45)
  assert (tick['kind'], tick['side'], tick['dist_m'], tick['plan_src'], tick['lines']) == ('turn', 'left', 120., 'e2e', [-1.7, 1.6, .9, .8])
  assert (tick['rule_mps'], tick['rule_guided_mps'], tick['model_a'], tick['sent_a'], tick['exp']) == (6.26, 8.94, -.4, -.45, True)
  assert 'Private' not in json.dumps(seen)

  seen.clear()
  far, nav = frame(distance=900.)
  for step in range(120):
    recorder.tick(far, nav, 20 * second + step * 100_000_000)
  assert len(seen) == 3
  seen.clear()
  signalling, nav = frame(distance=900., blinker=True)
  for step in range(10):
    recorder.tick(signalling, nav, 40 * second + step * 100_000_000)
  assert len(seen) == 2 and seen[0][1]['blinker'] == 'L'
  recorder.tick({}, nav, 50 * second)

  seen.clear()
  odd, nav = frame()
  nav.instruction.maneuverType, nav.instruction.maneuverModifier, nav.status = 'Turn onto Private Rd', 'toward Private Rd', 'guiding'
  recorder.tick(odd, nav, 60 * second)
  assert (seen[0][1]['kind'], seen[0][1]['side']) == ('other', 'other') and 'Private' not in json.dumps(seen)


def test_recorder_state_stays_bounded_when_a_line_cannot_be_built():
  recorder = nav_log.Recorder(write=lambda *args, **values: None, ceiling=lambda sm, now_ns: 1 / 0)
  sm, nav = frame()
  second = 1_000_000_000
  for step in range(50):
    recorder.packet(True, True, 60.)
    recorder.model_frame(True, 40)
    recorder.tick(sm, nav, 10 * second + step * 100_000_000)
  assert recorder.sent <= 5 and recorder.frames <= 5
  broken = nav_log.Recorder(write=lambda *args, **values: None)
  for step in range(50):
    broken.packet(True, True, 60.)
    broken.tick({}, nav, 10 * second + step * 100_000_000)
  assert broken.sent <= 1
