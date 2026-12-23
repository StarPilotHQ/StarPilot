"""Read-only tap feedback for unavailable controls. Never dispatch a control event."""
from collections.abc import Callable
from time import monotonic

from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached

OFFROAD = "Turn off the car and wait for Offroad before changing this setting."
UNAVAILABLE = "This option is unavailable. Check its requirements in Settings."


def bluetooth_reason(panel, power=False):
  status = panel.status
  if status is None:
    return "Checking Bluetooth. Wait for the adapter status and try again."
  if power and status.get("parked") is False:
    return "Turn off the car and wait for Offroad to change Bluetooth."
  if not status.get("available"):
    return {
      "radio_unavailable": "Bluetooth support is not installed on this device.",
      "adapter_unavailable": "No Bluetooth adapter detected. Check the adapter and try again.",
      "radio_preference_unavailable": "Cannot read Bluetooth power. Reopen settings and try again.",
    }.get(status.get("errorCode"), "Bluetooth is unavailable. Wait for the service and try again.")
  if panel._pairing_active():
    return "Finish or cancel the current pairing before changing Bluetooth."
  if not power and not status.get("powered"):
    return "Turn on Bluetooth before connecting a device."
  if power and not status.get("parked"):
    return "Waiting for Offroad status. Try again once the car is off."
  return "Bluetooth is busy. Wait for the current operation to finish."


def show(reason: str, *, status_row=False):
  page = gui_app.get_active_widget()
  rendering = getattr(gui_app, "_rendering_widget", None)
  if page is not None and (rendering is None or rendering is page):
    gui_app.disabled_notice = (page, monotonic(), reason if isinstance(reason, str) and reason.strip() else UNAVAILABLE, status_row)


def observe(widget, reason: str | Callable[[], str]):
  page = gui_app.get_active_widget()
  start = widget._disabled_start
  for event in gui_app.mouse_events:
    x, y = event.pos.x, event.pos.y
    if (event.slot or page is None or not widget._touch_valid() or
        not rl.check_collision_point_rec(rl.Vector2(x, y), widget._hit_rect)):
      start = None
    elif event.left_pressed:
      start = (page, x, y, event.t)
    elif start is not None:
      owner, px, py, when = start
      if owner is not page or not 0 <= event.t - when <= 1 or max(abs(x - px), abs(y - py)) > (36 if gui_app.width > 600 else 14):
        start = None
      elif event.left_released:
        show(reason if isinstance(reason, str) else reason())
        start = None
  widget._disabled_start = start


def _wrap(font, text, size, width):
  lines = [""]
  for word in text.split():
    if measure_text_cached(font, word, size).x > width:
      return []
    candidate = (lines[-1] + " " + word).strip()
    if measure_text_cached(font, candidate, size).x > width:
      lines.append(word)
    else:
      lines[-1] = candidate
  return lines


def draw(app):
  page, start, reason, status = app.disabled_notice
  age = monotonic() - start
  if (page is not app.get_active_widget() or age >= 3.3 or getattr(page, "is_dismissing", False) or
      any(e.left_pressed for e in app.mouse_events) and age > .05):
    app.disabled_notice = None
    return
  fade = max(0., min(1., age / .12, (3.3 - age) / .18))
  big = app.width > 600
  k = 2 if big else 1
  width = min(1516 if big else 516, app.width - 20)
  x = app.width - width - (72 if big else 10)
  font = app.font(FontWeight.MEDIUM)
  for size in (23*k, 21*k, 19*k):
    lines = _wrap(font, reason, size, width - 80*k)
    if lines and len(lines) <= (2 if status and big else 5):
      break
  else:
    lines = _wrap(font, UNAVAILABLE, size, width - 80*k)
  height = 148 if status and big else (16 + 29 * len(lines)) * k
  y = (269 if status else app.height - height - 58) if big else 8
  def tint(r, g, b):
    return rl.Color(r, g, b, int(255 * fade))
  if not big:
    rl.draw_rectangle(0, 0, app.width, app.height, rl.Color(0, 0, 0, int(82 * fade)))
  fill, accent = tint(26, 21, 46), tint(201, 174, 255)
  rl.draw_rectangle_rounded(rl.Rectangle(x-2, y-2, width+4, height+4), .42, 16, tint(138, 108, 207))
  rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, height), .42, 16, fill)
  cx, cy = x + 36*k, y + height//2
  rl.draw_ring(rl.Vector2(cx, cy-4*k), 6*k, 9*k, 180, 360, 24, accent)
  rl.draw_rectangle_rounded(rl.Rectangle(cx-12*k, cy-5*k, 24*k, 19*k), .42, 12, accent)
  rl.draw_circle(cx, cy+4*k, 3*k, fill)
  for i, line in enumerate(lines):
    rl.draw_text_ex(font, line, rl.Vector2(x+67*k, cy + (1 + 29*(i - len(lines)/2))*k), size, 0, tint(243, 242, 248))
