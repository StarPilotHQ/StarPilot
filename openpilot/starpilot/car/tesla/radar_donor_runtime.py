"""Tesla pre-AP host radar config at runtime: the 0x560 stream and the Read Radar VIN runner, for a start with safety-param bit 16.

card installs one at startup from the frozen radar settings. It watches the CAN card receives (gateway echoes, radar UDS
replies) and appends its frames to the controller's sendcan (controller_extensions). It never decides anything for the
controller, and an internal error ends it: the stream stops (the panda then keeps the radar gateway silent, so radard sees a
silent radar and uses camera leads) and a running read ends with a VIN-free error status.
"""
import time

from opendbc.car import structs
from opendbc.car.tesla.preap.constants import HOST_RADAR_CONFIG
from opendbc.car.tesla.preap.radar_donor import LinkInput, RadarDonorStream, gateway_echo
from opendbc.car.tesla.preap.radar_donor_vin import RADAR_UDS_BUS, RADAR_UDS_RX
from opendbc.car.tesla.preap.radar_profile import qualified as radar_qualified
from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.car.tesla.radar_donor_vin_store import write_donor_vin
from openpilot.starpilot.car.tesla.radar_settings import RadarSettings, host_radar_config, radar_word
from openpilot.starpilot.car.tesla.radar_vin_read import RadarVinReadRunner



class PreapRadarRuntime:
  def __init__(self, sm, params, settings: RadarSettings, safety_param: int, store_vin=write_donor_vin):
    self.sm = sm
    self.expected = (int(structs.CarParams.SafetyModel.teslaPreap), int(safety_param))
    self.stream = RadarDonorStream(settings.donor_type, settings.epas_type, settings.donor_vin)
    self.runner = RadarVinReadRunner(params, store_vin)
    self.frame = 0
    self.echo = False
    self.uds_rx: list = []
    self.panda_stamp = 0

  def observe(self, can_list) -> None:
    self.echo = self.echo or gateway_echo(can_list)
    self.uds_rx += [(address, dat, src) for _, packets in can_list for address, dat, src in packets
                    if address == RADAR_UDS_RX and src == RADAR_UDS_BUS]

  def _link(self) -> LinkInput | None:
    sm = self.sm
    if not sm.seen['pandaStates'] or not sm.valid['pandaStates'] or not sm.alive['pandaStates'] or len(sm['pandaStates']) == 0:
      return None
    panda = sm['pandaStates'][0]
    stamp = int(sm.logMonoTime['pandaStates'])
    new_sample, self.panda_stamp = stamp != self.panda_stamp, stamp
    key = (int(panda.safetyModel.raw), int(panda.safetyParam))  # a capnp enum: int() of it raises
    return LinkInput(safety_ok=key == self.expected, safety_key=key, uptime=int(panda.uptime),
                     heartbeat_lost=bool(panda.heartbeatLost), controls_allowed=bool(panda.controlsAllowed),
                     new_sample=new_sample, gtw_echo=self.echo)

  def extend(self, frames, CI):
    """The controller's frames plus this step's 0x560 record and radar UDS frames."""
    cc = self.sm['carControl']
    link = self._link()
    engaged = bool(cc.enabled or cc.latActive or cc.longActive) or (link is not None and link.controls_allowed)
    out = getattr(getattr(CI, 'CS', None), 'out', None)
    in_park = out is not None and out.gearShifter == structs.CarState.GearShifter.park
    extra = self.stream.update(self.frame, engaged, link, in_park)
    ready = in_park and link is not None and link.safety_ok and not link.heartbeat_lost
    extra += self.runner.update(self.uds_rx, time.monotonic(), engaged, ready)
    self.frame += 1
    self.echo = False
    self.uds_rx = []
    return list(frames) + extra

  def fail_safe(self) -> None:
    self.runner.fail_safe()


def install(card, settings):
  """Attach a runtime to card.CI for a qualified pre-AP start with the host radar config, else clear it. Never raises."""
  card.CI.preap_radar_runtime = None
  try:
    cp = card.CP
    if not radar_qualified(cp) or type(settings) is not RadarSettings or not settings.valid or not settings.enabled:
      return None
    word = int(cp.safetyConfigs[0].safetyParam)
    if not word & HOST_RADAR_CONFIG or not host_radar_config(settings) or word != radar_word(settings) | int(cp.openpilotLongitudinalControl):
      return None
    card.CI.preap_radar_runtime = PreapRadarRuntime(card.sm, card.params, settings, word)
  except Exception as error:
    cloudlog.error(f"tesla preap radar runtime not installed: {type(error).__name__}")
  return card.CI.preap_radar_runtime


def observe(CI, can_list) -> None:
  runtime = getattr(CI, 'preap_radar_runtime', None)
  if runtime is not None:
    try:
      runtime.observe(can_list)
    except Exception as error:
      _stop(CI, runtime, error)


def extend(CI, frames):
  runtime = getattr(CI, 'preap_radar_runtime', None)
  if runtime is None:
    return frames
  try:
    return runtime.extend(frames, CI)
  except Exception as error:
    _stop(CI, runtime, error)
    return frames


def _stop(CI, runtime, error) -> None:
  # Only the exception type: a message could carry frame data.
  cloudlog.error(f"tesla preap radar runtime stopped: {type(error).__name__}")
  CI.preap_radar_runtime = None
  runtime.fail_safe()
