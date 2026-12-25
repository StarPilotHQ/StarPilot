from openpilot.selfdrive.controls.lib.volvo_stop_shadow import CLEAR_S, CONFIRM_S, VolvoStopShadow, planned_stop

T = [i * 0.5 for i in range(21)]  # 0..10 s
DT = 0.05


def plan(v0, stop_at_s=None):
  """Planned speeds: v0 throughout, or a linear stop reaching 0 at stop_at_s."""
  vs, xs, x = [], [], 0.
  for t in T:
    v = v0 if stop_at_s is None else max(v0 * (1 - t / stop_at_s), 0.)
    vs.append(v)
    xs.append(x)
    x += v * 0.5
  return vs, xs


def step(shadow, now, v, stop_at_s=None, lead=None, brake=False, acc=True):
  vs, xs = plan(v, stop_at_s)
  return shadow.update(now, v, True, acc, brake, T, vs, xs, stop_at_s is not None, lead is not None, lead or 0.)


def run(shadow, t0, seconds, **kw):
  events, t = [], t0
  while t < t0 + seconds:
    events += step(shadow, t, **kw)
    t += DT
  return events, t


def test_planned_stop():
  vs, xs = plan(14., 6.)
  t, d = planned_stop(T, vs, xs)
  assert 5.0 <= t <= 6.0 and d > 30.
  assert planned_stop(T, *plan(14.)) is None
  assert planned_stop(T, *plan(14., 9.)) is None  # beyond the 8 s horizon


def test_red_light_stop_is_logged_and_ends_stopped():
  s = VolvoStopShadow()
  ev, t = run(s, 0., CONFIRM_S + 0.2, v=14., stop_at_s=6.)
  assert [e['ev'] for e in ev] == ['would_stop'] and ev[0]['acc'] and 40 < ev[0]['v_kph'] < 52
  ev, t = run(s, t, 1.0, v=8., stop_at_s=3., brake=True)
  ev += step(s, t, 0.2)
  assert ev[-1] == {**ev[-1], 'ev': 'episode_end', 'outcome': 'stopped', 'driver_braked': True}


def test_green_light_ends_drove_on():
  s = VolvoStopShadow()
  _, t = run(s, 0., 1.0, v=14., stop_at_s=6.)
  ev, t = run(s, t, CLEAR_S + 0.2, v=13.)
  assert [e['ev'] for e in ev] == ['episode_end'] and ev[0]['outcome'] == 'drove_on' and not ev[0]['driver_braked']


def test_a_lead_explains_the_stop():
  s = VolvoStopShadow()
  ev, _ = run(s, 0., 2.0, v=14., stop_at_s=6., lead=30.)
  assert ev == []


def test_short_blip_is_not_logged():
  s = VolvoStopShadow()
  ev, t = run(s, 0., CONFIRM_S - 0.1, v=14., stop_at_s=6.)
  ev += run(s, t, 1.0, v=14.)[0]
  assert ev == []


def test_slow_traffic_is_not_logged():
  s = VolvoStopShadow()
  ev, _ = run(s, 0., 2.0, v=3.5, stop_at_s=4.)
  assert ev == []


def test_missed_stop():
  s = VolvoStopShadow()
  _, t = run(s, 0., 1.0, v=14.)
  ev, t = run(s, t, 0.2, v=0.3)
  assert [e['ev'] for e in ev] == ['missed_stop']
  # a stop right behind a lead is not a missed light
  s = VolvoStopShadow()
  _, t = run(s, 0., 1.0, v=14.)
  assert run(s, t, 0.2, v=0.3, lead=6.)[0] == []


def test_no_missed_stop_right_after_an_episode():
  s = VolvoStopShadow()
  _, t = run(s, 0., 1.0, v=14., stop_at_s=6.)
  ev, t = run(s, t, 0.2, v=0.3)
  assert [e['ev'] for e in ev] == ['episode_end']
