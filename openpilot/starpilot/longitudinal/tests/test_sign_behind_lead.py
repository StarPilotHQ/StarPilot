from dataclasses import replace

import pytest

from openpilot.starpilot.longitudinal.enhanced_stop import EnhancedStop, StopFrame, vehicle_tune

LIGHTNING = vehicle_tune('FORD_F_150_LIGHTNING_MK1')
DT = .05
SIGN_VIEW_M = 10.


def follow(*, line=30., speed=7., decel=.8, lead_past=-2., lead_speed=6., frames=80, tune=LIGHTNING, change=None):
  """Drive toward a sign behind a lead whose rear is `lead_past` metres beyond the line."""
  owner = EnhancedStop()
  results = []
  for i in range(frames):
    now = 100_000_000_000 + i * 50_000_000
    visible = line > SIGN_VIEW_M
    frame = StopFrame(
      now, speed, 40., False, True, False, speed <= 0., True, False, True, True, max(.5, line + lead_past), lead_speed,
      False, 0., False, 0., sign=visible, vision_distance_m=line if visible else None,
      vision_source_ns=now if visible else 0, acceleration_mps2=-decel, actuator_delay_s=.3)
    if change is not None:
      frame = change(i, frame, line)
    results.append((frame, owner.step(frame, tune, -2), line))
    line -= speed * DT
    lead_past += lead_speed * DT
    speed = max(0., speed - decel * DT)
  return owner, results


def forced(results):
  return [i for i, (_, plan, _) in enumerate(results) if plan.forcing]


@pytest.mark.parametrize('line,speed,lead_past,lead_speed', [
  (25., 5.9, -2., 4.5),    # drive 1a1 at 1:32: lead no faster than the truck while the sign was in view
  (33., 8.9, 17., 6.5),    # drive 1a1 at 2:08: above 6 m/s, lead far ahead
])
def test_stops_at_the_sign_after_the_lead_drives_off(line, speed, lead_past, lead_speed):
  owner, results = follow(line=line, speed=speed, decel=speed ** 2 / 2 / (line - 2.), lead_past=lead_past,
                          lead_speed=lead_speed, frames=240)
  start = forced(results)[0]
  frame, _, left = results[start]
  assert frame.lead_distance_m >= left + 4.
  assert all(plan.forcing for _, plan, _ in results[start:])
  assert results[-1][0].standstill and results[-1][1].manual_hold and results[-1][1].should_stop
  assert owner.standstill_reason == 'sign'
  for _, plan, left in results[start:]:
    if left > 7.:
      assert plan.tracked_distance_m == pytest.approx(left, abs=.5)


def test_auto_resume_leaves_the_sign_after_the_hold():
  _, results = follow(line=25., speed=5.9, decel=5.9 ** 2 / 2 / 23., lead_speed=4.5, frames=240,
                      change=lambda i, frame, line: replace(frame, auto_resume_signs=True))
  stopped = next(i for i, (frame, _, _) in enumerate(results) if frame.standstill)
  assert results[stopped + 10][1].manual_hold
  assert len(results) > stopped + 60
  assert all(not (plan.forcing or plan.should_stop or plan.manual_hold) for _, plan, _ in results[stopped + 25:])


def test_lead_waiting_at_the_line_keeps_control():
  _, results = follow(lead_past=-2., lead_speed=0., speed=5., decel=.5, frames=100)
  assert not forced(results)


def test_lead_creeping_just_past_the_line_keeps_control():
  _, results = follow(lead_past=0., lead_speed=.8, speed=5., decel=.5, frames=100)
  assert not forced(results)


def test_other_cars_are_unchanged():
  for fingerprint in ('', 'FORD_MUSTANG_MACH_E_MK1', 'HYUNDAI_IONIQ_6', 'TOYOTA_CAMRY_TSS2'):
    assert not vehicle_tune(fingerprint).stop_after_lead_passes_sign
  _, results = follow(lead_past=17., lead_speed=6.5, speed=8.9, line=33., decel=1.2, tune=vehicle_tune('FORD_MUSTANG_MACH_E_MK1'),
                      frames=40)
  assert not forced(results)


@pytest.mark.parametrize('changes', [
  {'horizon_m': 80.}, {'driving_in_curve': True}, {'pedal_override': True}, {'perception_available': False},
])
def test_no_takeover_without_a_clear_approach(changes):
  _, results = follow(lead_past=10., speed=5., decel=.4, frames=60, change=lambda i, frame, line: replace(frame, **changes))
  assert not forced(results)


def test_no_takeover_when_only_hard_braking_would_reach_the_line():
  _, results = follow(line=12., speed=9., decel=0., lead_past=10., lead_speed=9., frames=24)
  assert not forced(results)


def test_sign_memory_expires():
  def change(i, frame, line):
    if i < 5:
      return frame
    return replace(frame, sign=False, vision_distance_m=None, vision_source_ns=0,
                   lead_distance_m=line + (-2. if i < 95 else 10.))
  _, results = follow(line=30., speed=3., decel=0., lead_speed=3., frames=140, change=change)
  assert not forced(results)


def test_short_radar_jump_does_not_drop_the_stop_but_a_real_car_does():
  def change(count):
    return lambda i, frame, line: replace(frame, lead_distance_m=line - 5., lead_speed_mps=0.) if 30 <= i < 30 + count else frame
  _, results = follow(lead_past=10., speed=6., decel=.6, frames=60, change=change(2))
  assert all(plan.forcing for _, plan, _ in results[10:])
  _, results = follow(lead_past=10., speed=6., decel=.6, frames=60, change=change(30))
  assert not any(plan.forcing for _, plan, _ in results[36:])


@pytest.mark.parametrize('moving', [True, False])
def test_gas_releases_the_stop_and_it_does_not_come_back(moving):
  at = 40 if moving else 230
  change = lambda i, frame, line: replace(frame, pedal_override=True) if at <= i < at + 5 else frame  # noqa: E731
  owner, results = follow(line=25., speed=6., decel=6. ** 2 / 46., lead_past=10., frames=280, change=change)
  assert results[at - 1][1].forcing
  assert not any(plan.forcing for _, plan, _ in results[at:])
  assert owner.queue_line is None
