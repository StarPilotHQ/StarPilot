"""Volatile trip summary. Only UI samples are used; no route, location or history is stored."""
import math
import time

from openpilot.starpilot.ui.onroad_customization import read_customization
from openpilot.starpilot.ui.presentation import FontRole, Profile
from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import Widget


def duration(seconds):
  minutes, seconds = divmod(int(seconds), 60)
  return f"{minutes // 60}:{minutes % 60:02}:{seconds:02}" if minutes >= 60 else f"{minutes}:{seconds:02}"


class Trip:
  def __init__(self, start):
    self.start = self.last = start
    self.distance = self.speed = self.peak = self.braking = 0.
    self.moving = self.smooth = self.brake_time = self.second = self.count = 0
    self.speed_sum = self.accel_sum = 0.
    self.trace = []
    self.stride = 1

  def sample(self, now, speed, accel):
    if not math.isfinite(speed) or not math.isfinite(accel) or now <= self.last:
      return
    speed = abs(speed)
    dt = now - self.last
    if dt <= 1:
      self.distance += (speed + self.speed) * dt / 2
    self.last, self.speed = now, speed
    self.peak = max(self.peak, speed)
    second = int(now - self.start)
    if second != self.second:
      self.flush()
      self.second = second
    self.count += 1
    self.speed_sum += speed
    self.accel_sum += accel

  def flush(self):
    if not self.count:
      return
    speed, accel = self.speed_sum / self.count, self.accel_sum / self.count
    if speed > 1:
      self.moving += 1
      self.smooth += abs(accel) < 1.5
    if -accel > self.braking:
      self.braking, self.brake_time = -accel, self.second
    if self.second % self.stride == 0:
      self.trace.append((self.second, speed))
      if len(self.trace) >= 600:
        self.trace = self.trace[::2]
        self.stride *= 2
    self.count = 0
    self.speed_sum = self.accel_sum = 0.

  def finish(self, now):
    self.flush()
    self.seconds = max(1, round(now - self.start))
    if not self.moving or len(self.trace) < 2 or self.speed > 1 or now - self.last > 5:
      return False
    self.score = round(100 * self.smooth / self.moving)
    self.trace.append((self.seconds, self.speed))
    return True


class DriveRecap(Widget):
  def __init__(self, layout):
    super().__init__()
    self.layout = layout
    self.fonts = layout.star.fonts
    self.small = layout.star.profile == Profile.COMPACT
    self.trip = None
    self.ended = None
    self.opened = None
    self.offset = 0.

  def poll(self, state, awake):
    now = time.monotonic()
    sm = state.sm
    if self.opened is not None:
      # Never pop another dialog or resume a stale recap after one closes.
      if gui_app.get_active_widget() is not self:
        if gui_app.widget_in_stack(self):
          self.opened = now - 15
          return
      elif (state.started or state.ignition or not awake or now - self.opened >= 15 or
            (self.exiting is not None and now - self.exiting >= .28) or self._alert_visible()):
        gui_app.pop_widget()
      else:
        return
      self.opened = None
      self.trip = None

    if state.started:
      if self.ended is not None:
        self.trip = self.ended = None
      if self.trip is None and state.ignition and not state.is_body:
        self.trip = Trip(now)
      if self.trip is not None and sm.updated["carState"] and sm.valid["carState"]:
        car = sm["carState"]
        self.trip.sample(now, car.vEgo, car.aEgo)
      return
    if self.trip is None:
      return
    # The ignition and deviceState messages can land in either order.
    if self.ended is None:
      self.ended = now
    if now - self.ended > 2:
      self.trip = self.ended = None
      return
    if state.ignition or not awake or not sm.valid["deviceState"] or not sm.alive["deviceState"]:
      return
    trip, self.trip = self.trip, None
    if gui_app.get_active_widget() is not self.layout or not trip.finish(self.ended) or self._alert_visible():
      return
    prefs = read_customization(state.params)
    if prefs.get("disablePostDriveStats"):
      return
    self.trip = trip
    self.ended = None
    self.metric = state.is_metric
    self.model = getattr(state.CP, "carFingerprint", "").replace("_", " ").strip()
    self.reduced = prefs.get("reduceMotion", False)
    self.opened = now
    self.exiting = self.switch = self.press = None
    self.offset = 0.
    self.detail = False
    self.slide_from = 0.
    self.detail_start = now
    self.points = self._trace(trip)
    gui_app.push_widget(self)

  def _alert_visible(self):
    if self.small:
      return any(alert.visible and alert.severity > 0 for alert in self.layout._alerts_layout.sorted_alerts)
    # Big UI normally renders just the top page. Keep its offroad alert check alive.
    self.layout._handle_onroad_transition()
    self.layout._home_layout._update_state()
    return bool(self.layout._home_layout.current_state)

  def _handle_mouse_press(self, pos):
    if not self.exiting:
      self.slide_from = self._page_position(time.monotonic())
      self.press = pos.x, pos.y

  def _handle_mouse_event(self, event):
    if self.press is None:
      return
    dx, dy = event.pos.x - self.press[0], event.pos.y - self.press[1]
    self.offset = dx / self.rect.width if abs(dx) > abs(dy) else 0.
    if event.left_released:
      now = time.monotonic()
      position = self._page_position(now)
      self.press = None
      if abs(self.offset) >= .16:
        if self._toward_page():
          self.offset = 0.
          self._flip(now, position)
        else:
          self.exiting = now
      else:
        self.offset = 0.
        if max(abs(dx), abs(dy)) < self.rect.width * .035:
          self._flip(now, position)
        elif self.small and position != self.detail:
          self.slide_from, self.switch = position, now

  def _toward_page(self):
    return self.small and (self.offset > 0 if self.detail else self.offset < 0)

  def _page_position(self, now):
    if self.press is not None:
      return min(1., max(0., self.slide_from - self.offset)) if self._toward_page() else self.slide_from
    if self.reduced or self.switch is None:
      return float(self.detail)
    return self.slide_from + (self.detail - self.slide_from) * ease((now - self.switch) / .52)

  def _flip(self, now, position=0.):
    self.slide_from = position
    self.detail = not self.detail
    self.switch = now
    if self.detail and position == 0:
      self.detail_start = now

  def _trace(self, trip):
    # Average into screen columns once at shutdown. Keep the strongest braking point.
    bins = {}
    for sec, speed in trip.trace:
      bins.setdefault(round(149 * sec / trip.seconds), []).append(speed)
    speeds = {i: sum(v) / len(v) for i, v in bins.items()}
    peak = max(max(speeds.values()), 1.)
    self.marker = min(speeds, key=lambda i: abs(i / 149 - trip.brake_time / trip.seconds))
    return [(i, v / peak, spectrum(i / 149)) for i, v in speeds.items()]

  def _render(self, rect):
    if self.opened is None or not self.enabled:
      return
    now = time.monotonic()
    age = now - self.opened
    if self.switch is None and age >= 4.25 and self.press is None and self.exiting is None:
      self._flip(now)
    shift = 0. if self._toward_page() else self.offset
    if self.exiting:
      shift += (math.copysign(1, shift) - shift) * ease((now - self.exiting) / .28)
    enter = 1 if self.reduced else ease(age / .6)
    self.alpha = enter * min(1., max(0., (15 - age) / .48))
    scale = rect.width / (536 if self.small else 1080)
    rl.rl_push_matrix()
    try:
      rl.rl_translatef(rect.width * shift, rect.height * .13 * (1 - enter), 0)
      rl.rl_scalef(scale, scale, 1.)
      self._paint(age, now)
    finally:
      rl.rl_pop_matrix()

  def _color(self, rgb, opacity=1.):
    return rl.Color(*rgb, round(255 * self.alpha * opacity))

  def _text(self, message, x, baseline, size, color=(250, 250, 255), align=0):
    role = FontRole.BOLD if size >= 25 else FontRole.SEMI_BOLD
    size /= self.fonts.profile.font_scale
    width = self.fonts.measure(message, role, size).width
    self.fonts.draw(message, role, size, x - align * width, baseline - size * self.fonts.profile.font_scale * .86, self._color(color))

  def _paint(self, age, now):
    w, h = (536, 240) if self.small else (1080, 540)
    rl.draw_rectangle_gradient_v(0, 0, w, h, self._color((18, 15, 40)), self._color((5, 6, 15)))
    for i in range(1, 86):
      rl.draw_circle(i * 137 % w, (i * i * 73 + 17) % h, w / 700, self._color((208, 211, 255), .23))
    trip = self.trip
    model = self.model
    if self.small:
      model = model.partition(" ")[2] or model
    size = 19 if self.small else 28
    if not model or self.fonts.measure(model, FontRole.SEMI_BOLD, size).width > (214 if self.small else 490):
      model = "StarPilot"
    unit = "km/h" if self.metric else "mph"
    factor = 3.6 if self.metric else 2.23694
    distance = f"{trip.distance / 1000:.1f} km" if self.metric else f"{trip.distance / 1609.344:.1f} mi"
    stats = (distance, duration(trip.seconds), f"{trip.distance * factor / trip.seconds:.0f} {unit}")
    braking = f"{trip.braking:.1f} m/s²"
    if self.small:
      position = self._page_position(now)
      for detail in (False, True):
        x = (detail - position) * w
        t = now - self.detail_start if detail else age
        if abs(x) >= w:
          continue
        rl.rl_push_matrix()
        try:
          rl.rl_translatef(x, 0, 0)
          if detail:
            self._text("Smoothness", 18, 36, 26)
            self._text(f"{stats[1]}  ·  {distance}", 517, 34, 18, MUTED, 1)
            self._ring(94, 136, 65, t)
            self._graph(195, 64, 317, 86, True, t)
            self._text("Peak braking", 194, 182, 19)
            self._text(duration(trip.brake_time), 515, 182, 19, AMBER, 1)
            self._text(braking, 194, 209, 21)
          else:
            self._text("Drive complete", 18, 37, 27)
            self._text(model, 517, 35, 19, MUTED, 1)
            self._graph(22, 65, 492, 95, False, t)
            for key, value, pos, align in zip(("DISTANCE", "TIME", "AVERAGE"), stats, (20, 266, 516), (0, .5, 1), strict=True):
              self._text(key, pos, 181, 12, MUTED, align)
              self._text(value, pos, 209, 27, align=align)
        finally:
          rl.rl_pop_matrix()
      for index in range(2):
        rl.draw_rectangle(245 + index * 26, 230, 15, 3, self._color(MUTED if index != self.detail else (255, 255, 255)))
    else:
      self._text("Drive complete", 54, 83, 50)
      self._text(model, 1026, 80, 28, MUTED, 1)
      self._ring(186, 267, 113, age)
      self._text("Smoothness", 186, 418, 26, align=.5)
      self._graph(377, 166, 642, 171, self.detail, age)
      self._text("Speed", 377, 139, 23, MUTED)
      if self.detail:
        self._text(f"Peak braking   {braking}   ·   {duration(trip.brake_time)}", 1020, 139, 23, AMBER, 1)
      else:
        self._text(f"Peak   {trip.peak * factor:.0f} {unit}", 1020, 139, 23, MUTED, 1)
      self._text("0:00", 377, 370, 19, MUTED)
      self._text(stats[1], 1020, 370, 19, MUTED, 1)
      rl.draw_rectangle(54, 444, 972, 1, self._color(MUTED, .25))
      for i, (key, value) in enumerate(zip(("Distance", "Duration", "Average"), stats, strict=True)):
        self._text(key, 54 + i * 338, 498, 24, MUTED)
        self._text(value, 338 + i * 338, 499, 33, align=1)

  def _ring(self, x, y, radius, elapsed):
    progress = 1 if self.reduced else ease((elapsed - .12) / 1.55)
    score = self.trip.score * progress
    for end, color in ((1., (36, 37, 57)), (score / 100, MINT)):
      if end:
        rl.draw_ring(rl.Vector2(x, y), radius * .93, radius * 1.07, 133, 133 + 274 * end, 88, self._color(color))
        for angle in (133, 133 + 274 * end):
          rad = math.radians(angle)
          rl.draw_circle_v(rl.Vector2(x + radius * math.cos(rad), y + radius * math.sin(rad)), radius * .07, self._color(color))
    self._text(str(round(score)), x, y + radius * .17, radius * .82, align=.5)
    self._text("of 100", x, y + radius * .56, radius * .27, MUTED, .5)

  def _graph(self, x, y, w, h, detail, elapsed):
    progress = 1 if self.reduced else ease(elapsed / 2)
    if detail:
      for level in (0., .5, 1.):
        rl.draw_line_ex(rl.Vector2(x, y + level * h), rl.Vector2(x + w, y + level * h), 1., self._color(MUTED, .22))
    previous = None
    for i, speed, tint in self.points:
      if i / 149 > progress:
        break
      point = rl.Vector2(x + i * w / 149, y + h * (1 - speed))
      if previous is not None:
        color = MINT if detail else tint
        thickness = 3 if self.small else 5
        if detail:
          rl.draw_rectangle_rec(rl.Rectangle(previous.x, previous.y, point.x - previous.x, y + h - previous.y), self._color(MINT, .12))
        else:
          for spread, alpha in ((6, .04), (3, .09), (1.8, .17)):
            rl.draw_line_ex(previous, point, thickness * spread, self._color(color, alpha))
        rl.draw_line_ex(previous, point, thickness, self._color(color))
        rl.draw_circle_v(point, thickness / 2, self._color(color))
      previous = point
    if detail and self.marker / 149 <= progress:
      v = next(v for i, v, _ in self.points if i == self.marker)
      point = rl.Vector2(x + self.marker * w / 149, y + h * (1 - v))
      rl.draw_line_ex(point, rl.Vector2(point.x, y + h), 2, self._color(AMBER, .4))
      rl.draw_circle_v(point, 5 if self.small else 8, self._color(AMBER))


MINT = (104, 236, 208)
AMBER = (255, 186, 112)
MUTED = (170, 170, 195)
COLORS = ((255, 147, 87), (255, 202, 115), (250, 121, 162), (192, 136, 255), (118, 207, 255))


def spectrum(fraction):
  i = min(3, int(4 * fraction))
  return tuple(round(a + (b - a) * (4 * fraction - i)) for a, b in zip(COLORS[i], COLORS[i + 1], strict=True))


def ease(value):
  return 1 - (1 - min(1., max(0., value))) ** 3
