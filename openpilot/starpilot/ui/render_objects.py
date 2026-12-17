"""The "Detected objects in the 3D view" developer setting.

When on, a small road detector (render_objectsd) runs on the comma's GPU during drives and the 3D drive render draws
what it finds: cars, people, cyclists, traffic lights, stop signs and hydrants. It is display only; nothing that
drives the car reads it. It runs only while the driving model is on the Chestnut, so it never shares the GPU with
the driving model. It is the ``renderObjects`` field of the OnroadCustomizations document; an absent field is on.
"""
import json

FIELD = "renderObjects"
KEY = "RenderObjects"
LABEL = "Detected objects in 3D view (experimental)"
DESCRIPTION = ("Runs a small road detector during drives and draws the cars, people, cyclists, traffic lights, stop signs " +
               "and hydrants it sees in the 3D drive render. Display only: nothing that drives the car uses it. Runs only " +
               "while the driving model is on the Chestnut, and pauses itself if the device gets hot or busy. Starts " +
               "with the next drive.")


def enabled(document) -> bool:
  """The saved choice: on unless the document says off."""
  return isinstance(document, dict) and document.get(FIELD) is not False


def saved(params) -> bool:
  """A light read for process gating: the raw document, without its full validation."""
  from openpilot.starpilot.saved_source import read_saved
  try:
    raw, readable = read_saved(params, "OnroadCustomizations", 16384)
    if not readable:
      return False
    return True if raw is None else bool(raw) and enabled(json.loads(raw))
  except (AttributeError, OSError, TypeError, ValueError, UnicodeError, RecursionError):
    return False
