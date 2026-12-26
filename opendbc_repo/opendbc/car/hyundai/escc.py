"""Classic radar ESCC, adapted from sunnypilot/opendbc d37d7157."""

from opendbc.car import Bus, structs
from opendbc.car.hyundai.values import CAR, DBC, HyundaiFlags, HyundaiSafetyFlags

ADDRESS = 0x2AB
MARKER = int(HyundaiSafetyFlags.ESCC)
MAX_AGE_NS = 60_000_000


def eligible(cp):
  from opendbc.car.hyundai.classic_long_aol import CLASSIC_LONG_IDS, qualified
  from opendbc.car.hyundai.classic_scc_aol import qualified as stock
  if cp is None or cp.brand != "hyundai" or not cp.alphaLongitudinalAvailable:
    return False
  if cp.carFingerprint == CAR.HYUNDAI_NEXO_1ST_GEN:
    # Nexo has a separate hydrogen accelerator input. Its existing LONG profile has no AOL marker.
    if not cp.openpilotLongitudinalControl:
      return stock(cp)
    return (not cp.pcmCruise and not cp.passive and not cp.dashcamOnly and not cp.notCar and cp.alternativeExperience == 0 and
            cp.flags & HyundaiFlags.FCEV and not cp.flags & ~(HyundaiFlags.FCEV | HyundaiFlags.HAS_LDA_BUTTON |
                                                           HyundaiFlags.USE_FCA | HyundaiFlags.SEND_LFA).value and
            len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hyundai and
            cp.safetyConfigs[0].safetyParam in (0x104, 0x104 | MARKER))
  return (cp.carFingerprint in CLASSIC_LONG_IDS and DBC[cp.carFingerprint][Bus.pt] == "hyundai_can_generated" and
          (qualified(cp) or stock(cp)))


def selected(cp):
  return bool(getattr(cp, "openpilotLongitudinalControl", False) and len(getattr(cp, "safetyConfigs", ())) == 1 and
              cp.safetyConfigs[0].safetyParam & MARKER and eligible(cp))


def prepare(cp, fingerprints):
  # Alpha Long is the only opt-in. The module identifies itself on the powertrain bus.
  if not cp.openpilotLongitudinalControl or not eligible(cp):
    return cp
  bus = fingerprints.get(0, {}) if isinstance(fingerprints, dict) else {}
  # A working interceptor owns the factory SCC stream. A live competing sender must stay stock.
  if bus.get(ADDRESS) == 8 and not any(addr in bus for addr in (0x420, 0x421, 0x389, 0x50A)):
    cp.safetyConfigs[0].safetyParam |= MARKER
    cp.radarUnavailable = False
  elif isinstance(fingerprints, dict) and any(ADDRESS in messages for messages in fingerprints.values()):
    from opendbc.car.hyundai.ecu_startup import stock_copy
    stock = stock_copy(cp)
    stock.safetyConfigs[0].safetyParam &= ~MARKER
    return stock
  return cp


def sample(parser):
  ts = parser.ts_nanos["ESCC"]["AEB_CmdAct"]
  if ts and 0 <= parser._last_update_nanos - ts <= MAX_AGE_NS:
    return parser.vl["ESCC"]
  return None


def braking(msg):
  return bool(msg["AEB_CmdAct"] or msg["CF_VSM_DecCmdAct_SCC12"] or msg["CR_VSM_DecCmd_SCC12"] or
              msg["FCA_CmdAct"] or msg["CF_VSM_DecCmdAct_FCA11"] or msg["CR_VSM_DecCmd_FCA11"])


def update_scc12(values, msg):
  values.update(AEB_CmdAct=msg["AEB_CmdAct"], CF_VSM_Warn=msg["CF_VSM_Warn_SCC12"],
                CF_VSM_DecCmdAct=msg["CF_VSM_DecCmdAct_SCC12"], CR_VSM_DecCmd=msg["CR_VSM_DecCmd_SCC12"],
                AEB_Status=2)
  if braking(msg):
    for key in ("aReqRaw", "aReqValue"):
      values[key] = min(values[key], 0.)


def update_lead(radar, packets):
  updated = radar.rcp.update(packets)
  msg = sample(radar.rcp)
  if ADDRESS not in updated and msg is not None:
    return None
  ret = structs.RadarData()
  if msg is None or not msg["ACC_ObjStatus"] or not 0 < msg["ACC_ObjDist"] < 204.6:
    radar.pts.clear()
    ret.errors.canError = msg is None
  else:
    if 0 not in radar.pts:
      radar.pts[0] = structs.RadarData.RadarPoint(trackId=radar.track_id)
      radar.track_id += 1
    point = radar.pts[0]
    point.dRel = msg["ACC_ObjDist"]
    point.vRel = msg["ACC_ObjRelSpd"]
    point.yRel = msg["ACC_ObjLatPos"]
  ret.points = list(radar.pts.values())
  return ret
