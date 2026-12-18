"""Panda admission for Card's prepublication startup transaction."""
import time

from openpilot.cereal import log
from opendbc.car import structs
from opendbc.car.hyundai.canfd_owner import config_index as hyundai_canfd_config_index
from opendbc.car.hyundai.captured_adrv_startup import CapturedADRVStartup
from openpilot.starpilot.longitudinal.ioniq6_start import eligible as ioniq6_long_eligible


def ioniq6_panda_diagnostic_ready(self):
  if not ioniq6_long_eligible(self.CP):
    return False
  owner = hyundai_canfd_config_index(self.CP)
  if owner is None:
    return False
  if not self.sm.valid['pandaStates'] or not self.sm.alive['pandaStates']:
    return False
  panda_states = self.sm['pandaStates']
  return bool(
    len(panda_states) == len(self.CP.safetyConfigs) and
    (owner == 0 or panda_states[owner].safetyParam == 1) and
    all(ps.safetyModel == structs.CarParams.SafetyModel.elm327 and
        ps.safetyParam in (0, 1) and not ps.controlsAllowed
        for ps in panda_states)
  )


def stage_ioniq6_startup_readiness(self, cp):
  if (self.params.get_bool('FirmwareQueryDone') or self.params.get('CarParams') or
      not self.startup_diagnostic_admission(cp=cp)):
    return False
  self.params.put_bool('ControlsReady', True, block=True)
  if not self.startup_diagnostic_admission(cp=cp, readiness_staged=True):
    self.params.put_bool('ControlsReady', False, block=True)
    return False
  return True


def startup_diagnostic_admission(self, *, cp=None, readiness_staged=False):
  from openpilot.starpilot.aol.panda_faults import blocking_fault_list
  self.sm.update(0)
  now, boot = time.monotonic_ns(), time.clock_gettime_ns(time.CLOCK_BOOTTIME)
  sm = self.sm
  stamp, receipt = int(sm.logMonoTime['pandaStates']), int(sm.recv_time['pandaStates'] * 1e9)
  pandas = sm['pandaStates']
  owner = getattr(self.vehicle_startup, 'owner', None)
  ioniq_owner = None if cp is None else hyundai_canfd_config_index(cp)
  if cp is not None and (not ioniq6_long_eligible(cp) or ioniq_owner is None):
    return False
  count = (len(cp.safetyConfigs) if cp is not None else
           2 if (isinstance(owner, CapturedADRVStartup) and owner.continuity_required() and
                 hyundai_canfd_config_index(owner.cp) == 1) else 1)
  ignition_pandas = pandas
  if (count == 2 and len(pandas) == 2 and
      pandas[0].pandaType == log.PandaState.PandaType.dos and
      pandas[1].pandaType == log.PandaState.PandaType.redPanda):
    # pandad clears the internal DOS ignition line in this exact topology.
    # The external captured-ADRV owner must still observe vehicle ignition.
    ignition_pandas = (pandas[1],)
  return bool(not self.params.get_bool('IsOffroad') and self.params.get_bool('ControlsReady') == readiness_staged and
              (not readiness_staged or (not self.params.get_bool('FirmwareQueryDone') and not self.params.get('CarParams'))) and
              sm.seen['pandaStates'] and sm.valid['pandaStates'] and sm.alive['pandaStates'] and
              0 < stamp <= boot and boot - stamp <= 300_000_000 and
              0 < receipt <= now and now - receipt <= 300_000_000 and len(pandas) == count and
              all(ps.safetyModel == structs.CarParams.SafetyModel.elm327 and
                  ps.safetyParam in ((0, 1) if ioniq_owner == 1 and index == 0 else (1,)) and
                  not ps.controlsAllowed and not ps.safetyRxChecksInvalid and
                  not blocking_fault_list(getattr(ps, 'faults', None), cp if cp is not None else getattr(owner, 'cp', None))
                  for index, ps in enumerate(pandas)) and
              all(ps.ignitionLine or ps.ignitionCan for ps in ignition_pandas))


def panda_identity_current(self):
  now, boot = time.monotonic_ns(), time.clock_gettime_ns(time.CLOCK_BOOTTIME)
  sm = self.sm
  stamp, receipt = int(sm.logMonoTime['pandaStates']), int(sm.recv_time['pandaStates'] * 1e9)
  pandas = sm['pandaStates']
  return bool(sm.seen['pandaStates'] and sm.valid['pandaStates'] and sm.alive['pandaStates'] and
              0 < stamp <= boot and boot - stamp <= 300_000_000 and
              0 < receipt <= now and now - receipt <= 300_000_000 and
              len(pandas) == len(self.CP.safetyConfigs) and
              all(ps.safetyModel == cfg.safetyModel and ps.safetyParam == cfg.safetyParam and
                  ps.alternativeExperience == self.CP.alternativeExperience
                  for ps, cfg in zip(pandas, self.CP.safetyConfigs, strict=True)))


def startup_panda_configured(self, *, inactive_keepalive=False):
  return panda_identity_current(self) and all(not ps.safetyRxChecksInvalid or inactive_keepalive and self.gm_startup_keepalive()
                                              for ps in self.sm['pandaStates'])


def update_startup_state_context(self, state, clock_pair_ns):
  holder = getattr(self, 'vehicle_startup', None)
  if holder is None or holder.owner is None:
    return
  # MONOTONIC controls time can diverge from Panda BOOTTIME after suspend.
  clocks = clock_pair_ns()
  mono_ns, boot_ns = clocks if clocks is not None else (0, 0)
  sm = self.sm
  control_stamp = int(sm.logMonoTime['carControl'])
  control_receipt = int(sm.recv_time['carControl'] * 1e9)
  panda_stamp = int(sm.logMonoTime['pandaStates'])
  panda_receipt = int(sm.recv_time['pandaStates'] * 1e9)
  control_current = bool(clocks is not None and
                         sm.seen['carControl'] and sm.valid['carControl'] and sm.alive['carControl'] and
                         0 < control_stamp <= mono_ns and mono_ns - control_stamp <= 150_000_000 and
                         0 < control_receipt <= mono_ns and mono_ns - control_receipt <= 150_000_000)
  panda_current = bool(clocks is not None and
                       sm.seen['pandaStates'] and sm.valid['pandaStates'] and sm.alive['pandaStates'] and
                       0 < panda_stamp <= boot_ns and boot_ns - panda_stamp <= 300_000_000 and
                       0 < panda_receipt <= mono_ns and mono_ns - panda_receipt <= 300_000_000)
  holder.after_state(ci=self.CI, state=state, now_ns=boot_ns,
                     control_enabled=bool(sm['carControl'].enabled), control_current=control_current,
                     pandas=sm['pandaStates'], panda_log_ns=panda_stamp,
                     panda_recv_ns=panda_receipt + boot_ns - mono_ns if panda_current else 0,
                     panda_current=panda_current)
