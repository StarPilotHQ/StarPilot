"""Accept and Reject Speed Limit: assignable answers to an open confirmation prompt."""
import time

from openpilot.starpilot.favorites.actions import ACCEPT_LIMIT, REJECT_LIMIT
from openpilot.starpilot.favorites.state import FavoriteAction
from openpilot.starpilot.ui.onroad_state import SlcActionKind, SlcUiRequest


def prompt_actions(shell, ui_state, drive) -> dict[str, FavoriteAction]:
  def pending():
    if (ui_state.params.get_bool('SafeMode') or getattr(shell, 'slc_car_actions', None) is None or
        not shell._favorite_authority()):
      return None
    live = shell._live_slc_message(time.monotonic_ns(), car_input=True)
    return live if live is not None and live.enabled and live.hasPending and not live.automaticAdoptionPending else None

  def answer(kind):
    live = pending()
    return live is not None and shell.slc_car_actions.dispatch(SlcUiRequest(
      kind, str(live.sessionId), int(live.decisionId), int(live.presentationId), float(live.pendingSpeedLimit)))

  live = pending()
  token = repr((drive, (str(live.sessionId), int(live.decisionId), int(live.presentationId)) if live is not None else None))
  return {key: FavoriteAction(key, label, available=live is not None, reason='' if live is not None else 'No speed limit to confirm',
                              token=token, invoke=lambda kind=kind: answer(kind))
          for key, label, kind in ((ACCEPT_LIMIT, 'Accept Speed Limit', SlcActionKind.ACCEPT),
                                   (REJECT_LIMIT, 'Reject Speed Limit', SlcActionKind.REJECT))}
