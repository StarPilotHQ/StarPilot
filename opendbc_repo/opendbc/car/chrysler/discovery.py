"""Normal-wiring discovery for the observed Ram PT/camera layouts."""
from opendbc.car.chrysler.chryslercan import chrysler_checksum


# This chooses diagnostic routing only. Fresh VIN/FW and CAN still own identity.
RAM_DT_LAYOUT = {(0, 0x23), (0, 0x31), (0, 0x83), (2, 0x99)}
RAM_HD_LAYOUT = {(0, 0x220), (0, 0x140), (0, 0x11C), (0, 0x22F), (2, 0x1F4)}
RAM_MESSAGES = RAM_DT_LAYOUT | RAM_HD_LAYOUT


def normal_bus_topology(packets):
  observed = set()
  invalid = set()
  for packet in packets:
    for frame in packet:
      key = (frame.src, frame.address)
      if key in RAM_MESSAGES:
        if len(frame.dat) != 8 or chrysler_checksum(frame.address, None, frame.dat) != frame.dat[-1]:
          invalid.add(key)
        observed.add(key)
  observed -= invalid
  if not (RAM_DT_LAYOUT <= observed or RAM_HD_LAYOUT <= observed):
    return False
  from opendbc.car import fw_versions
  configured = fw_versions.FW_QUERY_CONFIGS['chrysler'].requests
  effective = [request for brand, _, request in fw_versions.REQUESTS if brand == 'chrysler']
  return all(requests and any(request.bus == 0 and not request.logging for request in requests) and
             all(request.bus in (0, 4) for request in requests) for requests in (configured, effective))
