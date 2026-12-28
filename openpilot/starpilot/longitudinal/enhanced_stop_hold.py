"""Next-drive release preferences for acquired Enhanced Stop holds."""

from openpilot.starpilot.saved_source import read_saved

KEY = "AlwaysHoldEnhancedStops"
LABEL = "Always Hold Enhanced Stops"
DESCRIPTION = "Keep Enhanced Stops held until you manually resume, even if a traffic light appears to turn green."
AUTO_RESUME_DESCRIPTION = ("After one second stopped at a stop sign, let End to End decide when to move. " +
                           "Watch for cross traffic. Always Hold overrides this setting. Applies next drive.")


def selected(params) -> bool:
  raw, readable = read_saved(params, KEY, 8)
  return readable and raw == b"1"
