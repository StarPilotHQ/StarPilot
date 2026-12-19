"""Immutable Home presentation data and explicit input actions."""

from dataclasses import dataclass
from enum import StrEnum
from collections.abc import Callable

from openpilot.starpilot.ui.presentation import Profile


class HomeMode(StrEnum):
  CHILL = "chill"
  EXPERIMENTAL = "experimental"
  CONDITIONAL_EXPERIMENTAL = "conditional_experimental"
  CONDITIONAL_CHILL = "conditional_chill"


class HomeActionKind(StrEnum):
  OPEN_SETTINGS = "open_settings"
  OPEN_ALERTS = "open_alerts"
  OPEN_STATUS = "open_status"
  OPEN_TOGGLES = "open_toggles"
  OPEN_CONNECT = "open_connect"
  OPEN_SOFTWARE = "open_software"
  OPEN_MODELS = "open_models"
  OPEN_PRIVACY = "open_privacy"
  OPEN_JOURNAL = "open_journal"
  CLOSE_JOURNAL = "close_journal"
  SET_EXPERIMENTAL = "set_experimental"


@dataclass(frozen=True)
class DriveSummary:
  drives: int = 0
  distance: float = 0.0
  hours: float = 0.0
  unit: str = "miles"


@dataclass(frozen=True)
class DailyDistance:
  label: str
  distance: float = 0.0
  is_today: bool = False
  is_future: bool = False


@dataclass(frozen=True)
class PersonalRecord:
  title: str
  value: str
  detail: str


@dataclass(frozen=True)
class DriveStatsData:
  all_time: DriveSummary
  past_week: DriveSummary
  this_week: DriveSummary
  daily_distance: tuple[DailyDistance, ...]
  records: tuple[PersonalRecord, ...]


@dataclass(frozen=True)
class HomeState:
  version: str
  commit: str
  commit_date: str
  model_label: str
  description: str
  mode: HomeMode | None
  experimental_enabled: bool
  experimental_available: bool
  stats: DriveStatsData | None
  paired: bool = True
  network: str = "none"
  network_strength: int = 0
  temperature_c: float | None = None
  vehicle_online: bool = True
  connection: str = "OFFLINE"
  bluetooth: str = ""
  gpu_present: bool = False
  gpu_active: bool = False
  recording_audio: bool = False
  branch: str = ""
  gpu_state: str = "disconnected"
  temperature_metric: bool = False
  temperature_high: bool = False
  jetlink: str = "off"
  drive_label: str = "State unavailable"
  drive_menu_available: bool = False
  journal_open: bool = False


@dataclass(frozen=True)
class HomeAction:
  kind: HomeActionKind
  value: bool | str | None = None


BIG_HOME_AREAS = {
  HomeActionKind.OPEN_SETTINGS: (84, 674, 394, 118),
  HomeActionKind.OPEN_SOFTWARE: (514, 674, 394, 118),
  HomeActionKind.OPEN_JOURNAL: (1088, 588, 988, 252),
  HomeActionKind.CLOSE_JOURNAL: (84, 126, 280, 90),
  HomeActionKind.OPEN_MODELS: (80, 303, 1240, 140),
  HomeActionKind.OPEN_TOGGLES: (404, 464, 560, 75),
  HomeActionKind.OPEN_PRIVACY: (1040, 465, 64, 66),
  HomeActionKind.OPEN_CONNECT: (1080, 886, 498, 126),
}


def big_home_target(x: float, y: float, state: HomeState) -> HomeActionKind | None:
  for action, (left, top, width, height) in BIG_HOME_AREAS.items():
    if state.journal_open != (action == HomeActionKind.CLOSE_JOURNAL):
      continue
    if (action == HomeActionKind.OPEN_MODELS and not state.model_label) or (action == HomeActionKind.OPEN_PRIVACY and not state.recording_audio):
      continue
    if left <= x < left + width and top <= y < top + height:
      return action
  return None


def compact_status_target(x, y, state):
  if 91 <= y < 133 and 6 <= x < 204:
    return 'drive-menu' if state.drive_menu_available else 'inactive'
  if 45 <= y < 91 and 6 <= x < 360 and state.model_label:
    return 'models'
  if 133 <= y < 186 and 272 <= x < 529:
    return 'updates'
  if not 186 <= y < 240 or not 0 <= x < 418:
    return None
  x += 62
  if 64 <= x < 136:
    return 'network' if state.network.startswith('cell') else 'wifi'
  edge = 136
  choices = []
  if state.bluetooth:
    choices.append((56, 'bluetooth'))
  choices.append((66, 'modes'))
  if state.gpu_present or state.gpu_state in ('loading', 'active', 'failed', 'uncompiled'):
    choices.append((76, 'models'))
  if state.jetlink in ('plugged', 'connected'):
    choices.append((58, 'models'))
  if state.recording_audio:
    choices.append((52, 'privacy'))
  for width, target in choices:
    if edge <= x < edge + width:
      return target
    edge += width
  return None


class HomeInput:
  """Dispatch touch gestures without writing settings or accessing services."""

  def __init__(self, profile: Profile, emit: Callable[[HomeAction], None]):
    self.profile = profile
    self.emit = emit
    self._press: tuple[float, float, float] | None = None
    self._long_press_handled = False
    self._hold_started: float | None = None
    self._inside = False
    self._big_target: HomeActionKind | None = None

  def press(self, x: float, y: float, timestamp: float, state: HomeState | None = None) -> None:
    self.status_target = compact_status_target(x, y, state) if self.profile == Profile.COMPACT and state else None
    self._big_target = big_home_target(x, y, state) if self.profile == Profile.LARGE and state is not None else None
    width, height = self.profile.size
    self._press = (x, y, timestamp) if 0 <= x < width and 0 <= y < height else None
    self._long_press_handled = False
    self._inside = self._press is not None
    self._hold_started = timestamp if self._inside else None

  def move(self, x: float, y: float, timestamp: float) -> None:
    width, height = self.profile.size
    inside = 0 <= x < width and 0 <= y < height
    if self._press is not None and self.profile == Profile.COMPACT:
      if not inside:
        self._hold_started = None
        self._long_press_handled = False
      elif not self._inside:
        self._hold_started = timestamp
    self._inside = inside

  def tick(self, timestamp: float, state: HomeState) -> None:
    if self.profile == Profile.COMPACT and self._hold_started is not None and not self._long_press_handled:
      if timestamp - self._hold_started > 0.5 and self.status_target in (None, 'modes'):
        self._long_press_handled = True
        if state.experimental_available:
          self.emit(HomeAction(HomeActionKind.SET_EXPERIMENTAL, not state.experimental_enabled))

  def release(self, x: float, y: float, timestamp: float, state: HomeState) -> None:
    if self._press is None:
      return
    self.move(x, y, timestamp)
    self.tick(timestamp, state)
    px, py, _ = self._press
    self._press = None
    self._hold_started = None
    if self._long_press_handled:
      return
    if self.profile == Profile.COMPACT:
      if abs(x - px) > 28 or abs(y - py) > 28:
        return
      target = compact_status_target(x, y, state)
      if self.status_target:
        if target == self.status_target and target != 'inactive':
          self.emit(HomeAction(HomeActionKind.OPEN_STATUS, target))
        return
      if 0 <= x < 536 and 0 <= y < 240:
        # Right edge is upstream's alerts pill zone (mici ALERTS_ZONE_WIDTH); without alerts it opens settings
        self.emit(HomeAction(HomeActionKind.OPEN_ALERTS if x >= 536 - 180 else HomeActionKind.OPEN_SETTINGS))
    elif self._big_target is not None and abs(x - px) <= 72 and abs(y - py) <= 72:
      if big_home_target(x, y, state) == self._big_target:
        self.emit(HomeAction(self._big_target))

  def cancel(self) -> None:
    self._big_target = None
    self._press = None
    self._long_press_handled = False
    self._hold_started = None
    self._inside = False
