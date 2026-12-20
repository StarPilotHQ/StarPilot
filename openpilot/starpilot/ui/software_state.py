"""Supplied Software viewport data and inert, typed input requests."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class DownloadLabel(StrEnum):
  CHECK = "CHECK"
  DOWNLOAD = "DOWNLOAD"


class SoftwareRequest(StrEnum):
  SET_AUTOMATIC_UPDATES = "set_automatic_updates"
  CHECK_FOR_UPDATES = "check_for_updates"
  DOWNLOAD_UPDATE = "download_update"
  FAST_UPDATE = "fast_update"
  ROLLBACK = "rollback"
  OPEN_BRANCH_CHOOSER = "open_branch_chooser"
  OPEN_UNINSTALL_CONFIRMATION = "open_uninstall_confirmation"
  OPEN_ERROR_LOG = "open_error_log"


@dataclass(frozen=True)
class SoftwareAction:
  request: SoftwareRequest
  desired_enabled: bool | None = None


@dataclass(frozen=True)
class SoftwareState:
  current_version: str = ""
  automatic_updates: bool | None = True
  download_status: str = "up to date, last checked never"
  download_label: DownloadLabel = DownloadLabel.CHECK
  target_branch: str = ""
  available_actions: frozenset[SoftwareRequest] = frozenset(SoftwareRequest)
  offroad: bool = True
  disabled_reason: str = ""


BUTTON_ROWS = (
  (SoftwareRequest.CHECK_FOR_UPDATES, 2),
  (SoftwareRequest.OPEN_BRANCH_CHOOSER, 3),
  (SoftwareRequest.OPEN_UNINSTALL_CONFIRMATION, 4),
  (SoftwareRequest.OPEN_ERROR_LOG, 5),
)


def button_rect(row: int) -> tuple[int, int, int, int]:
  return 1860, 50 + row * 171 + 35, 250, 100


DIRECT_BUTTONS = ((SoftwareRequest.FAST_UPDATE, (1540, 427, 250, 100)),
                  (SoftwareRequest.ROLLBACK, (1260, 427, 250, 100)))


TOGGLE_RECT = (1950, 266, 160, 80)


class SoftwareInput:
  """Single-pointer hit testing. The caller decides what any request means."""

  def __init__(self, emit: Callable[[SoftwareAction], None]):
    self.emit = emit
    self._blocked: tuple[float, float, SoftwareRequest] | None = None
    self._pressed: tuple[float, float, SoftwareRequest, bool | None] | None = None

  @staticmethod
  def _hit(x: float, y: float, state: SoftwareState) -> SoftwareRequest | None:
    if not (550 <= x < 2110 and 50 <= y < 1030):
      return None
    tx, ty, tw, th = TOGGLE_RECT
    if tx <= x < tx + tw and ty <= y < ty + th:
      return SoftwareRequest.SET_AUTOMATIC_UPDATES
    for request, (bx, by, bw, bh) in DIRECT_BUTTONS:
      if bx <= x < bx + bw and by <= y < by + bh:
        return request
    for request, row in BUTTON_ROWS:
      bx, by, bw, bh = button_rect(row)
      if bx <= x < bx + bw and by <= y < by + bh:
        if request == SoftwareRequest.CHECK_FOR_UPDATES and state.download_label == DownloadLabel.DOWNLOAD:
          request = SoftwareRequest.DOWNLOAD_UPDATE
        return request
    return None

  def _target(self, x: float, y: float, state: SoftwareState) -> SoftwareRequest | None:
    hit = self._hit(x, y, state)
    return hit if hit is not None and hit in state.available_actions else None

  def press(self, x: float, y: float, state: SoftwareState) -> None:
    target = self._target(x, y, state)
    hit = self._hit(x, y, state) if target is None else None
    self._blocked = (x, y, hit) if hit is not None else None
    displayed_toggle = state.automatic_updates if target == SoftwareRequest.SET_AUTOMATIC_UPDATES else None
    self._pressed = (x, y, target, displayed_toggle) if target is not None else None

  def move(self, x: float, y: float, state: SoftwareState) -> None:
    if self._blocked is not None:
      px, py, hit = self._blocked
      if max(abs(x - px), abs(y - py)) > 30 or self._hit(x, y, state) != hit or self._target(x, y, state) is not None:
        self._blocked = None
    if self._pressed is not None:
      _, _, target, displayed_toggle = self._pressed
      if (self._target(x, y, state) != target or
          (target == SoftwareRequest.SET_AUTOMATIC_UPDATES and state.automatic_updates != displayed_toggle)):
        self.cancel()

  def release(self, x: float, y: float, state: SoftwareState) -> None:
    self.move(x, y, state)
    if self._blocked is not None:
      from openpilot.starpilot.ui.disabled_feedback import OFFROAD, show
      show(OFFROAD if not state.offroad else state.disabled_reason or state.download_status)
    if self._pressed is not None:
      _, _, request, displayed_toggle = self._pressed
      desired = not displayed_toggle if displayed_toggle is not None else None
      self.emit(SoftwareAction(request, desired))
    self.cancel()

  def cancel(self) -> None:
    self._blocked = None
    self._pressed = None
