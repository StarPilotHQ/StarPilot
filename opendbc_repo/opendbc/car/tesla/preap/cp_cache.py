"""Pre-AP CarParams verdicts, cached only for CarParams a car process has frozen.

card's CarParams are fixed once it starts driving, yet the qualification checks ran about 15 times a frame
(about 0.8 ms of card's 10 ms on the device). card freezes its own CarParams objects at its first frame; every
other CarParams, including the ones tests build and change, is evaluated afresh on every call.
"""
_FROZEN: dict[int, tuple[object, dict]] = {}


def freeze(*cps) -> None:
  for cp in cps:
    if cp is not None:
      _FROZEN[id(cp)] = (cp, {})  # the strong reference keeps id(cp) from being reused


def thaw() -> None:
  _FROZEN.clear()


def cached(cp, key, fn):
  entry = _FROZEN.get(id(cp))
  if entry is None or entry[0] is not cp:
    return fn()
  verdicts = entry[1]
  if key not in verdicts:
    verdicts[key] = fn()
  return verdicts[key]
