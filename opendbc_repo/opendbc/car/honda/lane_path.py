# Render OpenPilot's road lanes on the Honda Bosch radarless dash
from dataclasses import dataclass

import numpy as np

NUM_INDICES = 10
OFFSETS_PER_INDEX = 4
NUM_PTS = NUM_INDICES * OFFSETS_PER_INDEX  # 40 lateral offsets, near->far

# LANE_PATH is a 40-point path: each point is a lateral offset from the car's center line at a
# look-ahead distance (up to 100 m). All zeros = perfectly straight lane ahead.
# The message encodes these 40 offsets as 10 MUX indices x 4 offsets each. The camera repeats every index
# across 4 redundant banks: MUX = index + bank*16
# We cycle all 40 MUX values bank-major at ~50 Hz so each index refreshes evenly.
# MUX values: 1-10, 17-26, 33-42, 49-58
# logical index = (mux-1) % 16.
MUX_CYCLE = tuple(idx + bank * 16 for bank in range(4) for idx in range(1, NUM_INDICES + 1))

OFFSET_UNAVAILABLE = 2047  # camera's "no point" sentinel (12-bit signed max)
OFFSET_VALID_MAX = 2046    # clamp real offsets below the sentinel

D_NEAR = 2.0
D_MAX = 100.0
LOOKAHEAD = np.linspace(D_NEAR, D_MAX, NUM_PTS)               # look-ahead distance of each offset
GAIN = 6.27 + 0.0106 * LOOKAHEAD + 0.000354 * LOOKAHEAD ** 2  # raw units per meter of lateral, fit to the stock encoding
# Bosch CAN FD (Accord 11G) radar encoding, from eyezenheim2/opendbc: fit per look-ahead index by regressing the stock
# radar's raw offsets against modelV2's lane-center lateral over one factory-ACC drive (187 paired sweeps, lane-line
# probs >= 0.4). The stock radar uses ~29-37 raw/m over the rendered 2-55 m, ~4.6-5.1x the radarless law; this is the
# correlation-weighted quadratic fit of the per-index gains.
GAIN_CANFD = 29.3 + 0.243 * LOOKAHEAD - 0.00228 * LOOKAHEAD ** 2


def curve_boost(d: float) -> float:
  """CAN FD only: ratio of the CAN FD gain law to the radarless one at look-ahead distance d. The lead marker's
  LAT_SCALE was tuned against the radarless (flatter) lanes; scaling the lead's lateral by this ratio keeps the marker
  on the CAN FD lane, which carries the full stock curvature."""
  d = min(max(float(d), D_NEAR), D_MAX)
  return (29.3 + 0.243 * d - 0.00228 * d ** 2) / (6.27 + 0.0106 * d + 0.000354 * d ** 2)


LANE_LINE_ON = 3            # LEFT_LANE / RIGHT_LANE shown value
LANE_LENGTH_MAX_VALUE = 33  # full dash reach (have not seen/tested higher)
LANE_WIDTH_DEFAULT = 32

# Dash lane fit (from modelV2): per-side line confidence -> lane-center cubic + draw length
DASH_PATH_FIT_MAX = 110.0        # m, fit horizon
DASH_PATH_PROB_ON = 0.25         # lane-line existence prob to start drawing
DASH_PATH_PROB_OFF = 0.10        # ... and to keep drawing (hysteresis)
DASH_HALF_OFFSET = 1.65          # m, half lane width when only one line is confident
DASH_PATH_FULL_LEN_SPEED = 27.0  # m/s for full draw length
DASH_PATH_LEAD_FULL_DIST = 70.0  # m lead distance for full draw length
DASH_PATH_MIN_REACH = 0.15       # min draw fraction (short stub when stopped / low speed)

# CAN FD has no LKAS_HUD_2: the dash reads the drawn length from the stock radar's in-band terminator (the first
# OFFSET_UNAVAILABLE after a valid prefix), cross-checked against RADAR_LEAD's LANE_PATH_LENGTH; a mismatch suppresses
# the lanes. The stock valid-point count is a function of speed only (eyezenheim2/opendbc, from factory-ACC logs).
CANFD_MAX_VALID_PTS = 23
CANFD_MIN_VALID_PTS = 6
CANFD_IDLE_OFFSETS = [0] * CANFD_MIN_VALID_PTS + [OFFSET_UNAVAILABLE] * (NUM_PTS - CANFD_MIN_VALID_PTS)
CANFD_LEN_INTERCEPT = 6.74
CANFD_LEN_SLOPE = 0.862  # points per m/s


def _encode(lat, canfd: bool = False):
  # lane-center lateral (m, +left) at each LOOKAHEAD -> raw offsets; stock offset = -OP lateral
  gain = GAIN_CANFD if canfd else GAIN
  raw = np.clip(np.round(-gain * np.asarray(lat, dtype=float)), -OFFSET_VALID_MAX, OFFSET_VALID_MAX)
  return [int(v) for v in raw]


def encode_lane_path(x, y):
  """OP lane center (x, y arrays, m, +left) -> 40 raw offsets. All-unavailable if the lane doesn't reach D_MAX."""
  x = np.asarray(x, dtype=float)
  y = np.asarray(y, dtype=float)
  if x.size < 2 or x.max() < D_MAX:
    return [OFFSET_UNAVAILABLE] * NUM_PTS
  return _encode(np.interp(LOOKAHEAD, x, y))


def encode_lane_path_poly(poly, valid=True, canfd: bool = False):
  """OP lane-center cubic [c0, c1, c2, c3] (m, +left) -> 40 raw offsets. On-car path, fit upstream in controlsd."""
  if not valid or len(poly) == 0:
    return [OFFSET_UNAVAILABLE] * NUM_PTS
  return _encode(np.polyval(list(poly)[::-1], LOOKAHEAD), canfd)  # polyval wants highest-degree-first


def canfd_lane_length(dash_lane) -> int:
  """Valid-point count of the CAN FD path; the stock radar mirrors it in RADAR_LEAD's LANE_PATH_LENGTH (6 = idle)."""
  if dash_lane.reach <= 0.0 or dash_lane.offsets[0] == OFFSET_UNAVAILABLE:
    return CANFD_MIN_VALID_PTS
  n = round(CANFD_LEN_INTERCEPT + CANFD_LEN_SLOPE * dash_lane.v_ego)
  return max(CANFD_MIN_VALID_PTS, min(CANFD_MAX_VALID_PTS, n))


def canfd_lane_offsets(dash_lane) -> list[int]:
  """A DashLane's 40 offsets in the stock CAN FD form: a valid prefix of canfd_lane_length points, then the
  terminator; the stock idle path when there is nothing to draw."""
  if dash_lane.reach <= 0.0 or dash_lane.offsets[0] == OFFSET_UNAVAILABLE:
    return list(CANFD_IDLE_OFFSETS)
  n_valid = canfd_lane_length(dash_lane)
  return list(dash_lane.offsets[:n_valid]) + [OFFSET_UNAVAILABLE] * (NUM_PTS - n_valid)


def create_lane_path(packer, bus, offsets, mux):
  """Pack one LANE_PATH frame for `mux` (one of MUX_CYCLE) from the 40-offset array."""
  base = ((mux - 1) % 16) * OFFSETS_PER_INDEX
  values = {
    "MUX": mux,
    "PATH_OFFSET_1": offsets[base + 0],
    "PATH_OFFSET_2": offsets[base + 1],
    "PATH_OFFSET_3": offsets[base + 2],
    "PATH_OFFSET_4": offsets[base + 3],
  }
  return packer.make_can_msg("LANE_PATH", bus, values)


def create_lkas_hud_2(packer, bus, counter_2, reach=1.0, lane_cross=0, left_line=True, right_line=True):
  """Pack one LKAS_HUD_2 frame enabling the dash lane lines."""
  lane_length = max(0, min(LANE_LENGTH_MAX_VALUE, round(reach * LANE_LENGTH_MAX_VALUE)))
  shown = lane_length > 0   # no length -> drop the lane lines
  values = {
    "COUNTER_2": counter_2,
    "SET_ME_X01": 1,
    "LANE_WIDTH": LANE_WIDTH_DEFAULT,
    "LEFT_LANE": LANE_LINE_ON if (shown and left_line) else 0,
    "RIGHT_LANE": LANE_LINE_ON if (shown and right_line) else 0,
    "LEFT_LANE_CROSSED": 1 if (shown and lane_cross < 0) else 0,
    "RIGHT_LANE_CROSSED": 1 if (shown and lane_cross > 0) else 0,
    "LANE_LENGTH": lane_length,
  }
  return packer.make_can_msg("LKAS_HUD_2", bus, values)


# ---- Fit dash lane from modelV2 ---------------------------------------------------------------

def _line_trusted(prob, was_on):
  # hysteresis to prevent flicker
  return prob >= (DASH_PATH_PROB_OFF if was_on else DASH_PATH_PROB_ON)


def _fit_cubic(x, y):
  # cubic [c0..c3] over x <= DASH_PATH_FIT_MAX; None if too few points in range
  m = x <= DASH_PATH_FIT_MAX
  if m.sum() < 4:
    return None
  return [float(v) for v in np.polyfit(x[m], y[m], 3)[::-1]]


def select_lane_render(model, prev_left, prev_right):
  """Dash center cubic + which ego lines to draw, from per-side model confidence. `model` = modelV2."""
  lls, probs = model.laneLines, model.laneLineProbs
  if len(lls) < 3 or len(probs) < 3 or len(lls[1].x) == 0:
    return None, False, False

  left = _line_trusted(probs[1], prev_left)
  right = _line_trusted(probs[2], prev_right)
  x = np.array(lls[1].x)
  yl, yr = np.array(lls[1].y), np.array(lls[2].y)
  if left and right:
    poly = _fit_cubic(x, (yl + yr) / 2.0)
  elif right:
    poly = _fit_cubic(x, yr - DASH_HALF_OFFSET)
  elif left:
    poly = _fit_cubic(x, yl + DASH_HALF_OFFSET)
  else:
    return None, False, False
  return (poly, left, right) if poly is not None else (None, False, False)


@dataclass
class DashLane:
  offsets: list[int]   # 40 raw LANE_PATH offsets (all OFFSET_UNAVAILABLE when blank)
  reach: float         # rendered length fraction (0 = draw nothing)
  left_line: bool
  right_line: bool
  lane_cross: int = 0
  v_ego: float = 0.0   # m/s at fit time: the CAN FD valid-point count (canfd_lane_length)


class LanePathFitter:
  """Fits OP's lane-center path from modelV2 for the radarless dash, holding per-side line hysteresis."""
  def __init__(self):
    self._left_on = False
    self._right_on = False

  def update(self, model, v_ego, lead_d, canfd: bool = False) -> DashLane:
    """`model` = modelV2 (None when invalid); `v_ego` m/s; `lead_d` lead distance m (0 = none). Returns a DashLane.
    Returns blank when the model is missing/invalid, no ego line is confident, or the reach rounds to zero.
    Reach is the drawn length based on speed and lead distance. We don't show full reach as at low speeds because
    the model's lane lines tend to be less accurate/confident on busy non-highway streets."""
    blank = DashLane([OFFSET_UNAVAILABLE] * NUM_PTS, 0.0, False, False)

    poly, left_on, right_on = (None, False, False)
    if model is not None:
      poly, left_on, right_on = select_lane_render(model, self._left_on, self._right_on)
    if poly is None:
      return blank
    self._left_on, self._right_on = left_on, right_on

    reach = float(np.clip(max(v_ego / DASH_PATH_FULL_LEN_SPEED, lead_d / DASH_PATH_LEAD_FULL_DIST, DASH_PATH_MIN_REACH), 0.0, 1.0))
    if round(reach * LANE_LENGTH_MAX_VALUE) <= 0:
      return blank
    return DashLane(encode_lane_path_poly(poly, canfd=canfd), reach, left_on, right_on, v_ego=float(v_ego))
