from copy import deepcopy
from typing import Any

from opendbc.car import Bus
from opendbc.can.parser import MAX_BAD_COUNTER
from opendbc.car.hyundai.classic_long_aol import CLASSIC_LONG_IDS, qualified, ordinary_word, aol_word
from opendbc.car.hyundai.classic_scc_aol import qualified as stock_qualified, stock_word, aol_word as stock_aol_word
from opendbc.car.hyundai.ecu_continuity import ContinuousECUStartup
from opendbc.car.hyundai.ecu_startup import Outcome, stock_copy
from opendbc.car.hyundai.g90_startup import G90Startup
from opendbc.car.hyundai.values import CAR, HyundaiFlags

CARS = CLASSIC_LONG_IDS - {CAR.GENESIS_G90}


def required(cp):
  return cp.carFingerprint in CARS and cp.openpilotLongitudinalControl


class OrdinaryClassicStartup(G90Startup):
  def __init__(self, cp, callbacks):
    if not required(cp) or not qualified(cp) or cp.alternativeExperience != 0 or cp.safetyConfigs[0].safetyParam != ordinary_word(cp):
      raise ValueError('Exact unmarked classic LONG configuration required before publication')
    ContinuousECUStartup.__init__(self, cp, callbacks, address=0x7D0, bus=0, label='Classic LONG')
    self.stock_cp = stock_copy(cp)
    self.cluster_loss_start = 0
    self.cluster_loss_last = 0

  def continuity_required(self):
    return required(self.cp)

  def prepare(self, *, admission):
    super().prepare(admission=admission)
    if self.outcome in (Outcome.STOCK_UNTOUCHED, Outcome.STOCK_RESTORED):
      self.cp = self.stock_cp.as_reader().as_builder()
      self.prepared_cp = deepcopy(self.cp.to_dict())
    return self.cp

  def sources_current(self, ci, now_ns):
    if self.outcome not in (Outcome.PENDING, Outcome.SENT_UNCONFIRMED):
      return True
    if not ci.CS.out.canValid or ci.CS.out.canTimeout:
      return False
    parser = ci.can_parsers[Bus.pt]
    gas = 'E_EMS11' if ci.CP.flags & (HyundaiFlags.HYBRID | HyundaiFlags.EV) else 'EMS16'
    for name in (gas, 'WHL_SPD11', 'TCS13', 'MDPS12', 'CLU11'):
      source = parser.message_states.get(parser.dbc.name_to_msg[name].address)
      if (
        source is None
        or not source.timestamps
        or source.counter_fail >= MAX_BAD_COUNTER
        or not self.floor_ns < int(source.timestamps[-1]) <= now_ns
        or now_ns - int(source.timestamps[-1]) > source.timeout_threshold
      ):
        return False
    return True

  def before_control(self, **context):
    self.check()
    allowed = self.outcome is not Outcome.PENDING and (self.outcome is not Outcome.SENT_UNCONFIRMED or
      (context['configured'] and context['sources_current'] and context['control_current']))
    if allowed and self.cluster_loss_start:
      self.cluster_loss_start = self.cluster_loss_last = 0
    return allowed

  def cluster_loss_frames(self, ci, now_ns, panda):
    # A lost cluster denies control. Keep only the disabled replacement cadence for an
    # established Stinger handoff. Never consume the rejected command or extend ECU disable.
    from opendbc.car import structs
    from opendbc.car.hyundai import hyundaican
    cp = ci.CP
    if (cp.carFingerprint != CAR.KIA_STINGER_2022 or self.outcome is not Outcome.SENT_UNCONFIRMED or
        self.closed or not self.published or not self.handed_off or ci is not self.ci or
        not qualified(cp, marked_only=True) or cp.alternativeExperience != 32 or
        cp.safetyConfigs[0].safetyParam != 0xC04 or not cp.flags & HyundaiFlags.USE_FCA or
        panda.faults or (panda.safetyRxChecksInvalid and panda.controlsAllowed) or
        ci.CS.out.canTimeout or ci.CS.out.steerFaultPermanent):
      return []

    pt = ci.can_parsers[Bus.pt]
    cluster = pt.message_states.get(0x4F1)
    if cluster is None or not cluster.timestamps:
      return []
    last = int(cluster.timestamps[-1])
    start = self.cluster_loss_start
    if not start:
      # Enter only on the CLU11 timeout edge, before Panda's next RX health tick.
      if (panda.safetyRxChecksInvalid or not self.floor_ns < last or
          not cluster.timeout_threshold < now_ns - last <= cluster.timeout_threshold + 30_000_000):
        return []
      start = last
    elif not 0 < now_ns - self.cluster_loss_last <= 30_000_000:
      return []
    # Allow one RX health tick after the cluster returns. No renewal on repeated dropouts.
    if not start <= last <= now_ns or now_ns - start > 2_200_000_000:
      return []
    if cluster.valid(now_ns) and not panda.safetyRxChecksInvalid and ci.CS.out.canValid:
      return []
    for parser in (pt, ci.can_parsers[Bus.cam]):
      for addr, state in parser.message_states.items():
        if state.ignore_alive:
          continue
        if (state.counter_fail >= MAX_BAD_COUNTER or not state.timestamps or
            not self.floor_ns < state.timestamps[-1] <= now_ns or
            not (parser is pt and addr in (0x4F1, 0x52A)) and not state.valid(now_ns)):
          return []

    self.cluster_loss_start, self.cluster_loss_last = start, now_ns
    cc = ci.CC
    frame = cc.frame + cc.cluster_loss_ticks
    cc.cluster_loss_ticks += 1
    cc.apply_torque_last = 0
    # Preserve current camera warnings. No torque, steering request, brake or acceleration.
    values = dict(ci.CS.lkas11, CR_Lkas_StrToqReq=0, CF_Lkas_ActToi=0, CF_Lkas_MsgCount=frame % 16)
    frames = [hyundaican.pack_lkas11(cc.packer, cp, values)]
    if frame % 2 == 0:
      frames.extend(hyundaican.create_acc_commands(cc.packer, False, 0., 1., frame // 2,
                                                  structs.CarControl.new_message().hudControl, 0, False, False, True, cp))
    return frames

  def finalize_aol_configuration(self, ci):
    if self.published or self.closed or ci is not self.ci or not self.ready:
      raise RuntimeError('Classic LONG finalization requires configured startup')
    if self.prepared_for(ci.CP):
      return
    if self.outcome in (Outcome.PENDING, Outcome.SENT_UNCONFIRMED) and qualified(ci.CP, marked_only=True):
      before_word, after_word = ordinary_word(ci.CP), aol_word(ci.CP)
    elif self.outcome in (Outcome.STOCK_UNTOUCHED, Outcome.STOCK_RESTORED) and stock_qualified(ci.CP, marked_only=True):
      before_word, after_word = stock_word(ci.CP), stock_aol_word(ci.CP)
    else:
      raise RuntimeError('Classic startup does not admit this AOL configuration')
    expected: Any = deepcopy(self.prepared_cp)
    configs = expected.get('safetyConfigs', [])
    if len(configs) != 1 or configs[0]['safetyModel'] != 'hyundai' or configs[0]['safetyParam'] != before_word or expected['alternativeExperience'] != 0:
      raise RuntimeError('Classic prepared safety profile cannot be finalized')
    configs[0]['safetyParam'] = after_word
    expected['alternativeExperience'] = 32
    if ci.CP.to_dict() != expected:
      raise RuntimeError('Classic finalization changed unrelated CarParams')
    self.prepared_cp = expected
