"""Normal-bus discovery for Ford vehicles."""
import time

from opendbc.car.ford.values import CAR, FordFlags
from opendbc.car.structs import CarParams

LIGHTNING_EPS_ADDRESS = 0x730
FORD_ESSENTIAL_ECU_ADDRESSES = frozenset({0x706, 0x730, 0x760, 0x764})


def ford_normal_bus_layout_present(finger: dict[int, dict]) -> bool:
  """Return True when live passive CAN fingerprint matches a normal Ford PT + camera steering bus."""
  if not finger:
    return False
  for (bus, addr), expected_len in NORMAL_BUS0_LAYOUT.items():
    if finger.get(bus, {}).get(addr) != expected_len:
      return False
  return any(finger.get(bus, {}).get(addr) == expected_len for (bus, addr), expected_len in CAMERA_STEERING_LAYOUT.items())


def ford_essential_ecu_count(car_fw) -> int:
  """Count distinct essential Ford platform ECUs that replied on normal bus 0/4."""
  return len({fw.address for fw in car_fw if fw.brand == 'ford' and not fw.logging and
              fw.bus in (0, 4) and fw.address in FORD_ESSENTIAL_ECU_ADDRESSES})


def normal_bus0_queries():
  # Verify both configured and effective requests before omitting the OBD sweep.
  # Essential queries use normal bus0 and its exact auxiliary Panda bus4 copy.
  # As-built remains bus0; bus1 logging cannot provide unique evidence.
  from opendbc.car import fw_versions
  configured = fw_versions.FW_QUERY_CONFIGS['ford'].requests
  effective = [request for brand, _, request in fw_versions.REQUESTS if brand == 'ford']
  if not configured or not effective:
    return False

  def signature(request):
    return (tuple(request.request), tuple(request.response), request.rx_offset, frozenset(request.whitelist_ecus))
  for requests in (configured, effective):
    normal = {signature(request) for request in requests if request.bus == 0}
    essential = {signature(request) for request in requests if request.bus == 0 and not request.logging}
    auxiliary = {signature(request) for request in requests if request.bus == 4 and not request.logging}
    if not normal or not essential or auxiliary != essential:
      return False
    for request in requests:
      if request.bus == 0:
        continue
      if request.bus == 4 and not request.logging and signature(request) in essential:
        continue
      if request.bus == 1 and request.logging and signature(request) in normal:
        continue
      return False
  return True


def normal_bus0_selection(candidate):
  return bool(candidate in CAR and CAR(candidate).config.flags & FordFlags.CANFD and
              not CAR(candidate).config.flags & FordFlags.LKA_STEERING and normal_bus0_queries())


def lightning_eps_retry_bus(car_fw):
  from opendbc.car.fw_versions import build_fw_dict, VERSIONS

  ford_fw = [fw for fw in car_fw if fw.brand == 'ford' and not fw.logging and fw.bus in (0, 4)]
  if not ford_fw or any(fw.address == LIGHTNING_EPS_ADDRESS for fw in ford_fw):
    return None

  # Require all three other Lightning identification replies on a single normal bus.
  expected = VERSIONS['ford'][CAR.FORD_F_150_LIGHTNING_MK1]
  supporting_ecus = (CarParams.Ecu.abs, CarParams.Ecu.fwdCamera, CarParams.Ecu.fwdRadar)
  candidates = []
  for bus in {fw.bus for fw in ford_fw}:
    observed = build_fw_dict([fw for fw in ford_fw if fw.bus == bus], filter_brand='ford')
    if all(observed.get((addr, subaddr), set()).intersection(versions)
           for (ecu, addr, subaddr), versions in expected.items() if ecu in supporting_ecus):
      candidates.append(bus)
  if len(candidates) == 1 and normal_bus0_queries():
    return candidates[0]
  return None


# Normal harness PT/chassis and stock-camera messages. This selects only a
# diagnostic query family; live VIN, ECU responses and fingerprinting still
# determine the vehicle and its control configuration.
NORMAL_BUS0_LAYOUT = {(0, 0x82): 8, (0, 0x165): 8, (0, 0x204): 8,
                      (0, 0x217): 8, (2, 0x3CA): 8}
CAMERA_STEERING_LAYOUT = {(2, 0x3D3): 8, (2, 0x3D6): 8}


def normal_bus_query_brand(can_recv, hyundai_probe, *, gm_probe=None, volvo_probe=None, tesla_probe=None, clock=time.monotonic):
  # Share the existing bounded passive HKG read, rather than consuming a second
  # startup window or enabling the OBD mux to find out whether this is a Ford.
  received = {}
  gm_received = {}
  gm_malformed = False
  malformed = False
  reads = 0
  deadline = clock() + .12

  def complete():
    return (not malformed and NORMAL_BUS0_LAYOUT.items() <= received.items() and
            any(key in received for key in CAMERA_STEERING_LAYOUT))

  def observe(**kwargs):
    nonlocal malformed, gm_malformed, reads
    reads += 1
    packets = can_recv(**kwargs)
    for packet in packets:
      for frame in packet:
        key = (frame.src, frame.address)
        if gm_probe is not None or volvo_probe is not None or tesla_probe is not None:
          bus = gm_received.setdefault(frame.src, {})
          length = len(frame.dat)
          gm_malformed |= frame.address in bus and bus[frame.address] != length
          bus[frame.address] = length
        if (expected := NORMAL_BUS0_LAYOUT.get(key) or CAMERA_STEERING_LAYOUT.get(key)) is not None:
          length = len(frame.dat)
          malformed |= length != expected
          received[key] = length
    return packets

  if hyundai_probe(observe):
    return 'hyundai'
  # Rejecting HKG or Ford does not reject GM. Finish the shared passive window
  # within its original budget even when an early frame excludes Ford.
  while not complete() and reads < 24 and clock() < deadline:
    if malformed and ((gm_probe is None and volvo_probe is None and tesla_probe is None) or gm_malformed):
      break
    observe(wait_for_one=True)
  if complete() and normal_bus0_queries():
    return 'ford'
  if gm_probe is not None and not gm_malformed and gm_probe(gm_received):
    return 'gm'
  if volvo_probe is not None and not gm_malformed and volvo_probe(gm_received):
    return 'volvo'
  if tesla_probe is not None and not gm_malformed and tesla_probe(gm_received):
    return 'tesla'
  return None
