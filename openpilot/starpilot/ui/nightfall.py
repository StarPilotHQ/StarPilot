"""Big UI Home: the Nightfall landing and its Drive Journal drill-down."""
from __future__ import annotations

from typing import TYPE_CHECKING

from openpilot.starpilot.ui.home_geometry import outside_rounded_border
from openpilot.starpilot.ui.home_state import BIG_HOME_AREAS, HomeActionKind as Action, HomeMode, HomeState
from openpilot.starpilot.ui.home_stats import DriveStatsDashboard, _format_decimal
from openpilot.starpilot.ui.presentation import FontRole
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.temperature import format_temperature

if TYPE_CHECKING:
  from openpilot.starpilot.ui.home import HomeView

INK = rl.Color(245, 241, 255, 255)
MUTED = rl.Color(180, 173, 194, 255)
LILAC = rl.Color(201, 174, 255, 255)
TEAL = rl.Color(117, 225, 204, 255)
LINE = rl.Color(73, 54, 90, 255)
ALERT = rl.Color(255, 115, 125, 255)
AMBER = rl.Color(255, 190, 109, 255)
PANEL = rl.Color(17, 13, 22, 255)


def _panel(rect, primary=False):
  rl.draw_rectangle_rounded(rect, 0.42, 12, rl.Color(28, 19, 40, 255) if primary else PANEL)
  outside_rounded_border(rect, 0.42, 12, 2, rl.Color(115, 82, 160, 255) if primary else LINE)


def _rect(action):
  return rl.Rectangle(*BIG_HOME_AREAS[action])


def _chevron(x, y, color=LILAC, direction=1):
  for dy in (-9, 9):
    rl.draw_line_ex(rl.Vector2(x, y + dy), rl.Vector2(x + direction * 8, y), 2.8, color)


def _fit(view, value, role, size, width, min_size=22):
  fit = view._measure(value, role, size).width
  if fit <= width:
    return value, size
  size = max(min_size, int(size * width / fit))
  if view._measure(value, role, size).width <= width:
    return value, size
  while value and view._measure(value + "...", role, size).width > width:
    value = value[:-1]
  return value + "...", size


def _text(view, text, role, size, x, y, color=INK, width=None):
  if width is not None:
    text, size = _fit(view, text, role, size, width)
  view._text(text, role, size, x, y, color)
  return view._measure(text, role, size).width


def _asset(view, name, x, y, w, h, c=LILAC):
  tex = view._texture(name, w, h)
  rl.draw_texture_ex(tex, rl.Vector2(x, y), 0, 1, c)


def _eclipse():
  from openpilot.starpilot.ui.umbra.menu_theme import skin

  tex = skin("flash-eclipse")
  # The compact UI uses the same artwork; crop its transparent padding for the larger hero.
  source = rl.Rectangle(tex.width * .24, tex.height * .07, tex.width * .52, tex.height * .90)
  rl.draw_texture_pro(tex, source, rl.Rectangle(1356, -280, 1000, 860), rl.Vector2(0, 0), 0,
                      rl.WHITE)


def _action(view, action, label, icon=None, primary=False):
  rect = _rect(action)
  _panel(rect, primary)
  if icon == "settings":
    _asset(view, "icons_mici/settings.png", rect.x + 30, rect.y + (rect.height - 43) / 2, 43, 43)
  elif icon == "updates":
    _asset(view, "icons_mici/settings/device/update.png", rect.x + 30, rect.y + (rect.height - 43) / 2, 43, 43)
  elif icon == "back":
    _chevron(rect.x + 52, rect.y + rect.height / 2, direction=-1)
  inset = 101 if icon else 38
  view._label(label, FontRole.SEMI_BOLD, 36, rl.Rectangle(rect.x + inset, rect.y, rect.width - inset - 58, rect.height), INK)
  if icon != "back":
    _chevron(rect.x + rect.width - 42, rect.y + rect.height / 2, MUTED)


def _journal_card(view, state):
  r = _rect(Action.OPEN_JOURNAL)
  _panel(r)
  book = rl.Rectangle(r.x + 39, r.y + 37, 28, 33)
  rl.draw_rectangle_rounded_lines_ex(book, .18, 6, 2.5, LILAC)
  rl.draw_line(int(book.x + 9), int(book.y), int(book.x + 9), int(book.y + book.height), LILAC)
  _text(view, "Drive journal", FontRole.SEMI_BOLD, 38, r.x + 88, r.y + 29)
  _chevron(r.x + r.width - 59, r.y + 53)
  if state.stats is None:
    _text(view, "Drive history unavailable", FontRole.MEDIUM, 34, r.x + 40, r.y + 131, MUTED)
    return
  weekly = state.stats.this_week
  qty = _text(view, _format_decimal(weekly.distance), FontRole.BOLD, 100, r.x + 38, r.y + 71, width=268)
  _text(view, "km" if weekly.unit == "kilometers" else "mi", FontRole.SEMI_BOLD, 34, r.x + 54 + qty, r.y + 130, MUTED)
  _text(view, f"THIS WEEK   ·   {weekly.hours:.1f} h", FontRole.SEMI_BOLD, 25, r.x + 43, r.y + 190, MUTED)

  daily = state.stats.daily_distance
  if not daily:
    return
  separator = r.x + 396
  baseline = r.y + 182
  rl.draw_line(int(separator), int(r.y + 108), int(separator), int(r.y + 214), LINE)
  start = separator + 49
  end = r.x + r.width - 41
  rl.draw_line(int(start), int(baseline), int(end), int(baseline), LINE)
  slot = (end - start) / len(daily)
  peak = max(1., *(day.distance for day in daily))
  for index, day in enumerate(daily):
    cx = start + (index + .5) * slot
    height = max(3, 109 * day.distance / peak)
    color = LINE if day.is_future or not day.distance else TEAL if day.is_today else LILAC
    rl.draw_rectangle_rounded(rl.Rectangle(cx - 18, baseline - height, 36, height), .35, 8, color)
    label = day.label[:3]
    width = view._measure(label, FontRole.MEDIUM, 22).width
    _text(view, label, FontRole.MEDIUM, 22, cx - width / 2, baseline + 17, INK if day.is_today else MUTED)


def _status_strip(view, state):
  r = rl.Rectangle(84, 886, 1992, 126)
  _panel(r)
  network = {"wifi": "Wi-Fi", "ethernet": "Ethernet", "none": "None",
             "cell2G": "2G", "cell3G": "3G", "cell4G": "LTE", "cell5G": "5G"}.get(state.network, "Unknown")
  temperature = format_temperature(state.temperature_c, state.temperature_metric)
  statuses = (("NETWORK", network, LILAC),
              ("PANDA", "Connected" if state.vehicle_online else "Disconnected", TEAL if state.vehicle_online else ALERT),
              ("COMMA CONNECT", state.connection.title() if state.paired else "Pair device",
               (TEAL if state.connection == "ONLINE" else AMBER) if state.paired else LILAC),
              ("TEMPERATURE", temperature, ALERT if state.temperature_high else LILAC))
  for i, (title, value, color) in enumerate(statuses):
    x = r.x + i * r.width / len(statuses)
    if i == 2:
      target = _rect(Action.OPEN_CONNECT)
      _panel(rl.Rectangle(target.x + 8, target.y + 8, target.width - 16, target.height - 16), primary=True)
      _chevron(target.x + target.width - 52, target.y + target.height / 2)
    elif i == 1:
      rl.draw_line(int(x), 914, int(x), 984, LINE)
    if i == 0:
      for j in range(5):
        rl.draw_circle(int(x + 29 + j * 10), 947, 3.8, color if j < state.network_strength else LINE)
    else:
      rl.draw_circle(int(x + 38), 947, 7, color)
    _text(view, title, FontRole.SEMI_BOLD, 24, x + 96, 912, LILAC if i == 2 else MUTED)
    _text(view, value, FontRole.SEMI_BOLD, 35, x + 96, 948, color if color in (ALERT, AMBER) else INK,
          width=330 if i == 2 else 355)


def render_nightfall(view: HomeView, state: HomeState) -> None:
  rl.draw_rectangle(0, 0, 2160, 1080, rl.BLACK)
  if state.journal_open:
    _action(view, Action.CLOSE_JOURNAL, "Home", "back", primary=True)
    _text(view, "Drive journal", FontRole.BOLD, 53, 434, 142)
    if state.stats is None:
      _text(view, "Drive history unavailable", FontRole.MEDIUM, 37, 85, 318, MUTED)
    else:
      stats = DriveStatsDashboard(view.fonts, state.stats)
      stats.render_overview(rl.Rectangle(84, 231, 1110, 791))
      stats.render_records(rl.Rectangle(1218, 231, 858, 791))
    return

  _eclipse()
  _text(view, "StarPilot", FontRole.BRAND, 58, 84, 54, LILAC, width=250)
  # Native alert and update pills own the top row to the right of the wordmark.
  branch = "Stable" if state.branch in ("StarPilot", "stable") else state.branch
  revision = "  /  ".join(part for part in (state.version, branch, state.commit_date) if part)
  _text(view, revision, FontRole.MEDIUM, 27, 89, 131, MUTED, width=750)
  badge = state.drive_label
  badge_width = view._measure(badge, FontRole.SEMI_BOLD, 29).width + 85
  _panel(rl.Rectangle(84, 206, badge_width, 68))
  rl.draw_circle(119, 239, 7, TEAL if badge == "Parked" else MUTED)
  _text(view, badge, FontRole.SEMI_BOLD, 29, 140, 223)
  model, model_size = _fit(view, state.model_label or "Driving model unavailable", FontRole.BOLD, 105, 1180, min_size=76)
  model_rect = _rect(Action.OPEN_MODELS)
  measured = view._measure(model, FontRole.BOLD, model_size)
  view._label(model, FontRole.BOLD, model_size, model_rect, INK)
  if state.model_label:
    _chevron(107 + measured.width, model_rect.y + model_rect.height / 2)
  _text(view, "Driving model", FontRole.MEDIUM, 34, 89, 480, MUTED)
  if state.mode is not None:
    label = {HomeMode.CONDITIONAL_EXPERIMENTAL: "Automatic End-to-End",
             HomeMode.CONDITIONAL_CHILL: "Conditional Chill",
             HomeMode.EXPERIMENTAL: "End To End",
             HomeMode.CHILL: "Chill"}[state.mode]
    rl.draw_line(391, 484, 391, 523, LINE)
    _text(view, label, FontRole.SEMI_BOLD, 34, 428, 480, TEAL if state.experimental_enabled else LILAC, width=524)
  if state.recording_audio:
    target = _rect(Action.OPEN_PRIVACY)
    _asset(view, "icons/microphone.png", target.x + 12, target.y + 10, 36, 36, ALERT)
  _action(view, Action.OPEN_SETTINGS, "Settings", "settings", primary=True)
  _action(view, Action.OPEN_SOFTWARE, "Updates", "updates")
  _journal_card(view, state)
  _status_strip(view, state)
