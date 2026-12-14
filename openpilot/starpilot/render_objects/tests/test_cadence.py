from openpilot.starpilot.render_objects.cadence import MonitorCadence
from math import nan, inf
def test_monitoring_deadline():
 g=MonitorCadence()
 t=10**12
 for n in range(12):
  start=t+n*50_000_000
  stamp=start+20_000_000
  g.observe(n,stamp,.020)
  assert not g.permits(stamp-1)
  assert g.permits(stamp)==(n>=2)
  assert g.permits(start+33_000_000)==(n>=2)
  assert not g.permits(start+33_000_001)
 g.observe(12,t+640_000_000,.020)
 assert not g.permits(t+640_000_000)
 g.observe(13,t+681_000_000,.031)
 assert g.permits(t+683_000_000)
 assert not g.permits(t+687_000_000)
 for x in [0,-1,nan,inf,.05]:
  g.observe(14,t+720_000_000,x)
  assert not g.permits(t+720_000_000)
 g.observe(15,t+770_000_000,.020)
 assert g.permits(t+770_000_000)
 for n in [15,0,11]:
  t+=1_000_000_000
  g.observe(n,t,.020)
  assert not g.permits(t)
 assert len(g.phases)==1


def test_deferrals_without_detections_are_logged():
  from openpilot.starpilot.render_objects.daemon import RunStats
  s = RunStats(0., interval=1.)
  s.pipeline.deferred = 4
  assert s.report(1.1)['dm_deferred'] == 4
  assert s.pipeline.deferred == 0


def test_phase_measurement_excludes_current_and_rejects_gaps():
  from openpilot.starpilot.render_objects.timings import MonitorPairs
  p = MonitorPairs()
  for i in range(110):
    epoch = 10**12 + i * 50_000_000
    slow = i % 2 == 0
    elapsed = 27_000_000 if slow else 15_000_000
    p.observe(i, epoch + elapsed, elapsed / 1e9, epoch + 6_800_000 - int(slow))
  assert p.summary() == dict(dm_pair_missing=0, dm_phase_under_6p8=50, dm_phase_under_6p8_slow22=50,
                             dm_phase_other=50, dm_phase_other_slow22=0)
  for i in range(110, 114):
    epoch += 50_000_000
    p.observe(i, epoch + 15_000_000, .015, [0, epoch + 16_000_000, epoch - 12_000_000, epoch + 15_000_000][i-110])
  assert p.summary()['dm_pair_missing'] == 4
  p.observe(114, epoch + 55_000_000, .015, epoch + 52_000_000)
  assert p.summary()['dm_phase_under_6p8'] == 48
  p.observe(116, epoch + 165_000_000, .015, epoch + 152_000_000)
  assert len(p.phase) == 1
  p.observe(117, epoch + 215_000_000, nan, 0)
  assert not p.phase and p.summary()['dm_pair_missing'] == 6


def test_reserve_only_removes_opportunities():
  from random import Random
  class Previous(MonitorCadence):
    RESERVE = 14_000_000

  new, old = MonitorCadence(), Previous()
  rng = Random(2176)
  frame, start = 0, 10**12
  narrower = 0
  for _ in range(5000):
    frame += rng.choice([1, 1, 1, 1, 2, 11])
    elapsed = rng.randrange(10_000_000, 48_000_000)
    stamp = start + frame * 50_000_000 + elapsed + rng.randrange(-2_000_000, 5_000_000)
    for gate in (new, old):
      gate.observe(frame, stamp, elapsed / 1e9)
    if old.deadline:
      assert old.deadline - new.deadline == 3_000_000
      narrower += old.permits(old.deadline) and not new.permits(old.deadline)
    for t in (stamp, stamp + 12_000_000, new.deadline, old.deadline, stamp - 1):
      assert not new.permits(t) or old.permits(t)
  assert narrower > 0
