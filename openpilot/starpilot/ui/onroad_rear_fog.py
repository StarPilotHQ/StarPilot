"""Amber rear-fog status; no fog-light control or onroad input action."""
import math
from dataclasses import replace
from functools import lru_cache

from openpilot.starpilot.car.ford.rear_fog import boot_time_ns, fresh
from openpilot.starpilot.ui.onroad_customization import placement
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.retained import Retained

_retained = Retained()


@lru_cache(maxsize=2)
def _segments(x, y, scale):
  def point(px, py):
    return rl.Vector2(x + px * scale, y + py * scale)

  curve = [point(42 + 29 * math.cos(math.radians(a)), 34 + 27 * math.sin(math.radians(a))) for a in range(90, 271, 5)]
  fog = [point(77 + 4 * math.sin(n * math.pi / 16), n) for n in range(2, 67)]
  return (*zip(curve, curve[1:], strict=False), (point(42, 7), point(42, 61)),
          *((point(55, height), point(105, height)) for height in (14, 34, 54)), *zip(fog, fog[1:], strict=False))


def render_rear_fog(state, profile):
  if not state.ford_rear_fog_on or not fresh(state.ford_rear_fog_source_ns, boot_time_ns()):
    return
  position = placement(state.customization, profile, "rear_fog")
  if not position["enabled"]:
    return
  x, y = position["x"], position["y"]
  scale = 1.0 if str(profile) == "large" else .4
  # About a hundred round-capped strokes: the software car view draws them once and then blits the icon.
  _retained.draw((x, y, scale), (x + 8 * scale, y - 3 * scale, 102 * scale, 74 * scale), lambda: _draw(x, y, scale))


def _draw(x, y, scale):
  amber = rl.Color(255, 184, 0, 255)
  for start, end in _segments(x, y, scale):
    rl.draw_line_ex(start, end, 4.5 * scale, amber)
    rl.draw_circle_v(start, 2.25 * scale, amber)
    rl.draw_circle_v(end, 2.25 * scale, amber)


def update_rear_fog(session, snapshot, *, onroad):
  from openpilot.starpilot.car.ford.rear_fog import RearFogReceiver
  if getattr(session, "rear_fog", None) is None:
    session.rear_fog = RearFogReceiver()
  ui = session.adapter.ui_state
  cp = getattr(ui, "CP", None)
  enabled = snapshot.onroad.customization.get("layouts", {}).get(str(session.profile), {}).get("rear_fog", {}).get("enabled", False)
  fog_on, fog_stamp = session.rear_fog.sample(cp, active=onroad and bool(getattr(ui, "started", False)) and cp is not None and enabled)
  if (fog_on, fog_stamp) != (snapshot.onroad.ford_rear_fog_on, snapshot.onroad.ford_rear_fog_source_ns):
    snapshot = replace(snapshot, onroad=replace(snapshot.onroad, ford_rear_fog_on=fog_on, ford_rear_fog_source_ns=fog_stamp))
  return snapshot
