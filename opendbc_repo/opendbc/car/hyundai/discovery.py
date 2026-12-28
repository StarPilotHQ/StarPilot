import time
from itertools import product

from opendbc.car.hyundai.values import CAR
from opendbc.car.structs import CarParams
from opendbc.car.vin import is_valid_vin


NORMAL_BUS_LAYOUT = {(2, 0x110): 32, (2, 0x362): 32, (1, 0x35): 32,
                     (1, 0xEA): 24, (1, 0xA0): 24, (1, 0x1A0): 32,
                     (1, 0x1CF): 8, (0, 0x3A5): 24}


# Classic HKG steering, chassis and stock SCC are already visible on normal
# harness wiring. This selects a diagnostic query family, never a vehicle or
# control profile. Fresh firmware and CAN fingerprinting still own identity.
CLASSIC_NORMAL_BUS_LAYOUT = {(0, 0x251): 8, (0, 0x386): 8, (0, 0x394): 8,
                            (0, 0x4F1): 4, (2, 0x340): 8, (0, 0x420): 8, (0, 0x421): 8}


HDA1_NORMAL_BUS_LAYOUT = {(0, 0x120): 32, (2, 0x120): 32, (0, 0x35): 32, (0, 0xEA): 24,
                         (0, 0xA0): 24, (0, 0x1A0): 32, (0, 0x1CF): 8, (0, 0x130): 16}


# Sorento HDA I uses LFA and cluster traffic in place of the 0x120 camera layout.
SORENTO_NORMAL_BUS_LAYOUT = {(2, 0x12A): 16, (2, 0x1E0): 16, (0, 0x100): 32, (0, 0xEA): 24,
                             (0, 0xA0): 24, (0, 0x1A0): 32, (0, 0x1AA): 16, (0, 0x40): 32}


HDA2_NORMAL_BUS_LAYOUT = {(2, 0x50): 16, (2, 0x2A4): 24, (1, 0x35): 32, (1, 0xEA): 24,
                         (1, 0xA0): 24, (1, 0x1A0): 32, (1, 0x1CF): 8, (1, 0x130): 16}


MIXED_CAN_NORMAL_BUS_LAYOUT = {(2, 0x50): 16, (2, 0x2A4): 24, (0, 0x251): 16,
                               (1, 0x251): 8, (1, 0x386): 8, (1, 0x394): 8,
                               (1, 0x4F1): 4, (1, 0x420): 8, (1, 0x421): 8}


QUIET_CAMERA_NORMAL_BUS_LAYOUT = {(0, 0xEA): 24, (0, 0xA0): 24, (0, 0x1A0): 32, (0, 0x60): 32,
                                  (0, 0x35): 32, (0, 0x1CF): 8, (0, 0x130): 16,
                                  **{(1, address): 32 for address in range(0x210, 0x220)}}


def kona_ev_non_scc_firmware(car_fw):
  ecu = CarParams.Ecu
  if any(fw.ecu == ecu.fwdRadar or (fw.address == 0x7D0 and fw.brand == 'hyundai') for fw in car_fw):
    return False
  observed = {(fw.ecu.raw, fw.address, bytes(fw.fwVersion)) for fw in car_fw
              if fw.brand == 'hyundai' and fw.bus == 0 and not fw.subAddress and not fw.logging}
  return {
    (ecu.eps, 0x7D4, b'\xf1\x00OS  MDPS C 1.00 1.04 56310K4000\x00 4OEDC104'),
    (ecu.fwdCamera, 0x7C4, b'\xf1\x00OSE LKAS AT USA LHD 1.00 1.00 95740-K4300 W50'),
  } <= observed


def kona_ev_non_scc_candidate(fingerprint, car_fw):
  layout = {(0, 0x251): 8, (0, 0x371): 8, (0, 0x386): 8, (0, 0x394): 8, (0, 0x4F1): 4,
            (0, 0x50C): 8, (0, 0x592): 8, (2, 0x340): 8, (2, 0x38D): 8}
  if (any(fingerprint.get(bus, {}).get(addr) != length for (bus, addr), length in layout.items()) or
      any(frames.keys() & {0x329, 0x420, 0x421} for frames in fingerprint.values()) or
      not kona_ev_non_scc_firmware(car_fw)):
    return None
  return CAR.HYUNDAI_KONA_EV_NON_SCC


def kona_electric_se_candidate(vin, fingerprint, car_fw):
  if not is_valid_vin(vin) or vin[:8] != 'KM8K23AG' or vin[9] != 'P':
    return None

  layout = {(0, 0x251): 8, (0, 0x371): 8, (0, 0x386): 8, (0, 0x394): 8, (0, 0x4F1): 4,
            (0, 0x592): 8, (1, 0x329): 8, (2, 0x340): 8}
  if any(fingerprint.get(bus, {}).get(addr) != length for (bus, addr), length in layout.items()):
    return None
  if any(frames.keys() & {0x420, 0x421} for frames in fingerprint.values()):
    return None

  ecu = CarParams.Ecu
  if any(fw.ecu == ecu.fwdRadar or (fw.address == 0x7D0 and fw.brand == 'hyundai') for fw in car_fw):
    return None
  observed_fw = {(fw.ecu.raw, fw.address, bytes(fw.fwVersion)) for fw in car_fw
                 if fw.brand == 'hyundai' and fw.bus == 0 and not fw.subAddress and not fw.logging}
  expected_fw = {
    (ecu.eps, 0x7D4, b'\xf1\x00OSP MDPS C 1.00 1.02 56310K4261\x00 4OEPC102'),
    (ecu.fwdCamera, 0x7C4, b'\xf1\x00OSP LKA  AT USA LHD 1.00 1.04 99211-J9200 904'),
  }
  return CAR.HYUNDAI_KONA_EV_2023_NON_SCC if expected_fw <= observed_fw else None


def _canfd_variant_layouts():
  layouts = []
  originals = (NORMAL_BUS_LAYOUT, HDA1_NORMAL_BUS_LAYOUT, HDA2_NORMAL_BUS_LAYOUT)
  for base in (*originals, QUIET_CAMERA_NORMAL_BUS_LAYOUT):
    bus = next(bus for bus, address in base if address == 0xEA)
    gears = ((0x130, 16), (0x40, 32), (0x70, 32)) if (bus, 0x130) in base else ((None, 0),)
    for accelerator, (buttons, length), (gear, gear_length) in product(
        (0x35, 0x100, 0x105), ((0x1CF, 8), (0x1AA, 16)), gears):
      layout = {key: value for key, value in base.items() if key not in ((bus, 0x35), (bus, 0x1CF), (bus, 0x130))}
      layout[(bus, accelerator)] = 32
      layout[(bus, buttons)] = length
      if gear is not None:
        layout[(bus, gear)] = gear_length
      if layout not in originals:
        layouts.append(layout)
  return tuple(layouts)


# Same camera/chassis proof, with the DBC-defined fuel, button and shifter sources.
# This selects only query wiring; fresh VIN/FW/CAN still determine vehicle identity.
CANFD_VARIANT_LAYOUTS = _canfd_variant_layouts()


def normal_bus_topology(can_recv, *, clock=time.monotonic):
  deadline = clock() + .12
  layouts = (NORMAL_BUS_LAYOUT, CLASSIC_NORMAL_BUS_LAYOUT)
  observed = [{} for _ in layouts]
  original_invalid = False
  hda2_observed = {}
  hda2_invalid = False
  hda1_observed = {}
  hda1_invalid = False
  alternate_layouts = (*CANFD_VARIANT_LAYOUTS, MIXED_CAN_NORMAL_BUS_LAYOUT, SORENTO_NORMAL_BUS_LAYOUT)
  variants_observed = [{} for _ in alternate_layouts]
  variants_invalid = [False for _ in alternate_layouts]
  for _ in range(24):
    if clock() >= deadline:
      break
    for packet in can_recv(wait_for_one=True):
      for frame in packet:
        key = (frame.src, frame.address)
        for layout, received in zip(layouts, observed, strict=True):
          if key in layout:
            length = len(frame.dat)
            if length != layout[key]:
              # Standard HDA2 reuses the classic MDPS identifier with 16 bytes.
              if key != (0, 0x251) or length != 16:
                return False
              original_invalid = True
            received[key] = length
        for index, layout in enumerate(alternate_layouts):
          if key in layout:
            if len(frame.dat) != layout[key]:
              variants_invalid[index] = True
            else:
              variants_observed[index][key] = len(frame.dat)
        if key in HDA2_NORMAL_BUS_LAYOUT:
          if len(frame.dat) != HDA2_NORMAL_BUS_LAYOUT[key]:
            hda2_invalid = True
          else:
            hda2_observed[key] = len(frame.dat)
        if key in HDA1_NORMAL_BUS_LAYOUT:
          if len(frame.dat) != HDA1_NORMAL_BUS_LAYOUT[key]:
            hda1_invalid = True
          else:
            hda1_observed[key] = len(frame.dat)
    # Other families reuse HDA2 identifiers with different packet lengths.
    if (not hda2_invalid and hda2_observed == HDA2_NORMAL_BUS_LAYOUT or
        not original_invalid and (any(received == layout for layout, received in zip(layouts, observed, strict=True)) or
                                  not hda1_invalid and hda1_observed == HDA1_NORMAL_BUS_LAYOUT)):
      return True
    if any(not invalid and received == layout and (not original_invalid or (2, 0x50) in layout)
           for layout, received, invalid in zip(alternate_layouts, variants_observed, variants_invalid, strict=True)):
      return True
  return False
