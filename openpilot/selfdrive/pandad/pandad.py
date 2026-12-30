#!/usr/bin/env python3
# simple pandad wrapper that updates the panda first
import os
import usb1
import time
import signal
import subprocess
from dataclasses import replace
from pathlib import Path

from panda import Panda, PandaDFU, PandaProtocolMismatch, McuType, FW_PATH
from panda.python.legacy_spi import migrate_legacy_tres_firmware
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.hardware import HARDWARE
from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.panda_wake import FirmwareChoice, firmware_path, startup_choice


DEFAULT_FIRMWARE_CHOICE = FirmwareChoice()
PACKET_VERSIONS = (Panda.HEALTH_PACKET_VERSION, Panda.CAN_PACKET_VERSION)
REGISTER_DIVERGENT = 1 << 18


def get_expected_signature(mcu_type: McuType, choice: FirmwareChoice = DEFAULT_FIRMWARE_CHOICE) -> bytes:
  fn = firmware_path(FW_PATH, mcu_type.config.app_fn, choice)
  return Panda.get_signature_from_firmware(fn)

def recover_internal_bootstub(panda: Panda, panda_serial: str, fw_path: str) -> None:
  dfu_serial = panda.get_dfu_serial()
  if dfu_serial is None:
    raise PandaProtocolMismatch("Internal Panda recovery identity unavailable")
  panda.close()
  HARDWARE.recover_internal_panda()
  if not Panda.wait_for_dfu(dfu_serial, timeout=5):
    raise PandaProtocolMismatch("Internal Panda did not enter recovery mode")
  with PandaDFU(dfu_serial) as dfu:
    dfu.recover()
  if not Panda.wait_for_panda(panda_serial, timeout=5):
    raise PandaProtocolMismatch("Internal Panda did not return after bootstub recovery")
  panda.reconnect()
  if not panda.bootstub:
    raise PandaProtocolMismatch("Recovered internal Panda did not enter bootstub")
  panda.flash(fn=fw_path)


def needs_cuatro_bootstub_repair(health, incompatible_app: bool) -> bool:
  # An older bootstub can start the signed app with incompatible register state.
  if health["ignition_line"] or health["ignition_can"] or health["controls_allowed"]:
    return False
  faults = health["faults"]
  return faults == REGISTER_DIVERGENT or (incompatible_app and faults == 0)


def flash_panda(panda_serial: str, choice: FirmwareChoice = DEFAULT_FIRMWARE_CHOICE, *,
                bootstub_repairs: set[str] | None = None):
  panda = Panda(panda_serial)
  if (choice.alternate or choice.paired_f4) and panda.get_type() not in (Panda.HW_TYPE_DOS, Panda.HW_TYPE_TRES, Panda.HW_TYPE_RED_PANDA, Panda.HW_TYPE_CUATRO):
    choice = FirmwareChoice()
  fw_path = firmware_path(FW_PATH, panda.get_mcu_type().config.app_fn, choice)
  fw_signature = get_expected_signature(panda.get_mcu_type(), choice)
  internal_panda = panda.is_internal()
  internal_cuatro = HARDWARE.get_device_type() == "mici" and panda.is_connected_spi() and panda.get_type() == Panda.HW_TYPE_CUATRO
  if bootstub_repairs is None:
    bootstub_repairs = set()
  incompatible_app = False

  panda_version = "bootstub" if panda.bootstub else panda.get_version()
  panda_signature = b"" if panda.bootstub else panda.get_signature()
  cloudlog.warning(f"Panda {panda_serial} connected, version: {panda_version}, signature {panda_signature.hex()[:16]}, expected {fw_signature.hex()[:16]}")

  if panda.bootstub or panda_signature != fw_signature:
    cloudlog.info("Panda firmware out of date, update required")
    if internal_cuatro and not panda.bootstub:
      incompatible_app = panda.get_packets_versions() != PACKET_VERSIONS
    if not panda.bootstub and panda.get_type() == Panda.HW_TYPE_TRES and panda.is_connected_spi() and HARDWARE.get_device_type() == "tizi":
      panda.reset(enter_bootstub=True, reconnect=False)
      if Panda.wait_for_panda(panda_serial, timeout=1):
        panda.reconnect()
        if not panda.bootstub:
          raise PandaProtocolMismatch("TRES did not enter bootstub for firmware update")
        panda.flash(fn=fw_path)
      elif migrate_legacy_tres_firmware(fw_path, expected_serial=panda_serial):
        panda.reconnect()
      else:
        raise PandaProtocolMismatch("TRES bootstub could not be reached")
    else:
      panda.flash(fn=fw_path)
    cloudlog.info("Done flashing")

  if panda.bootstub:
    bootstub_version = panda.get_version()
    cloudlog.info(f"Flashed firmware not booting, flashing development bootloader. {bootstub_version=}, {internal_panda=}")
    if internal_panda:
      recover_internal_bootstub(panda, panda_serial, fw_path)
      incompatible_app = False
      bootstub_repairs.add(panda_serial)
    elif not panda.recover():
      raise PandaProtocolMismatch("External Panda recovery did not complete")
    cloudlog.info("Done flashing bootstub")

  if (internal_cuatro and panda_serial not in bootstub_repairs and not panda.bootstub
      and panda.get_signature() == fw_signature and panda.get_packets_versions() == PACKET_VERSIONS
      and needs_cuatro_bootstub_repair(panda.health(), incompatible_app)):
    bootstub_repairs.add(panda_serial)
    cloudlog.warning("Recovering internal CUATRO bootstub after incompatible firmware")
    recover_internal_bootstub(panda, panda_serial, fw_path)

  if panda.bootstub:
    cloudlog.info("Panda still not booting, exiting")
    raise AssertionError

  panda_signature = panda.get_signature()
  if panda_signature != fw_signature:
    cloudlog.info("Version mismatch after flashing, exiting")
    raise AssertionError

  if panda.get_packets_versions() != PACKET_VERSIONS:
    panda.close()
    raise PandaProtocolMismatch("Panda CAN or health protocol hash mismatch after firmware validation")

  panda.close()
  return os.path.basename(fw_path)


def firmware_environment(selected_firmware: dict[str, str]) -> dict[str, str]:
  # Bind each flashed board's exact image to its hardware serial, including stock images.
  environment = {key: value for key, value in os.environ.items() if not key.startswith('STARPILOT_PANDA_FIRMWARE')}
  if not selected_firmware:
    raise ValueError('Missing Panda firmware selection')
  for serial, filename in selected_firmware.items():
    if len(serial) != 24 or any(char not in '0123456789abcdefABCDEF' for char in serial):
      raise ValueError('Invalid Panda hardware serial')
    environment['STARPILOT_PANDA_FIRMWARE_' + serial] = filename
  environment['STARPILOT_PANDA_FIRMWARE_MAP'] = '1'
  return environment


def wait_for_internal_panda(timeout: int = 15) -> bool:
  if HARDWARE.get_device_type() != "tici":
    return True
  deadline = time.monotonic() + timeout
  usb = Path("/sys/bus/usb/devices/1-1.2")
  while True:
    try:
      vendor = int((usb / "idVendor").read_text().strip(), 16)
      product = int((usb / "idProduct").read_text().strip(), 16)
      supported = (vendor in Panda.USB_VIDS and product in Panda.USB_PIDS) or (vendor, product) == (0x0483, 0xdf11)
      bus = int((usb / "busnum").read_text())
      device = int((usb / "devnum").read_text())
      if supported and bus > 0 and device > 0 and os.access(f"/dev/bus/usb/{bus:03d}/{device:03d}", os.R_OK | os.W_OK):
        return True
    except (OSError, ValueError):
      pass
    if time.monotonic() >= deadline:
      return False
    time.sleep(0.01)


def wake_internal_panda(timeout: float = 5.0, running=lambda: True) -> bool:
  HARDWARE.reset_internal_panda()
  if not wait_for_internal_panda():
    return False
  if HARDWARE.get_device_type() == "tici":
    return True
  deadline = time.monotonic() + timeout
  while running():
    # An external USB Panda can appear before the internal SPI board.
    if Panda.spi_list():
      return True
    if PandaDFU.list():
      return False
    if time.monotonic() >= deadline:
      return False
    time.sleep(0.05)
  return False


def main() -> None:
  # signal pandad to close the relay and exit
  def signal_handler(signum, frame):
    cloudlog.info(f"Caught signal {signum}, exiting")
    nonlocal do_exit
    do_exit = True
    if process is not None:
      process.send_signal(signal.SIGINT)

  process = None
  do_exit = False
  signal.signal(signal.SIGINT, signal_handler)

  external = os.environ.get("STARPILOT_ZEROG_FIRMWARE")
  # check health for lost heartbeat
  try:
    if wait_for_internal_panda(timeout=0):
      for s in Panda.list():
        with (Panda(s, disable_checks=False) if external else Panda(s)) as p:
          health = p.health()
          if p.is_internal() and health["heartbeat_lost"]:
            Params().put_bool("PandaHeartbeatLost", True, block=True)
            cloudlog.event("heartbeat lost", deviceState=health)
  except Exception:
    cloudlog.exception("pandad.uncaught_exception")

  if external:
    from openpilot.starpilot.software import zerog_firmware
    from openpilot.starpilot.zerog import ROOT, request_safe_mode
    try:
      slot = os.environ["STARPILOT_ZEROG_SLOT"]
      device = HARDWARE.get_device_type()
      if not wake_internal_panda(running=lambda: not do_exit):
        if do_exit:
          return
        raise PandaProtocolMismatch("Panda recovery requires release firmware")
      if PandaDFU.list():
        raise PandaProtocolMismatch("Panda recovery requires release firmware")
      choice = startup_choice(Params())
      if device == "tici" and Path("/data/starpilot-c3-paired").is_file():
        choice = replace(choice, paired_f4=True)
      cwd, boards = zerog_firmware.prepare(ROOT, slot, Panda, device, choice, PACKET_VERSIONS, lambda: not do_exit)
      if do_exit:
        return
      os.environ["MANAGER_DAEMON"] = "pandad"
      # Native Panda::up_to_date reads ../../../panda/board/obj from this same verified slot.
      process = subprocess.Popen([os.path.join(BASEDIR, "openpilot/selfdrive/pandad/pandad"), *boards],
                                 cwd=cwd, env=firmware_environment(boards))
      zerog_firmware.handoff(ROOT, slot, len(boards))
      process.wait()
    except Exception:
      cloudlog.exception("ZeroG firmware verification failed. Restart while parked to restore release firmware.")
      if process is not None and process.poll() is None:
        process.send_signal(signal.SIGINT)
        process.wait()
      if not do_exit:
        request_safe_mode(ROOT)
    return

  count = 0
  legacy_migration_attempted = False
  bootstub_repairs: set[str] = set()
  while not do_exit:
    try:
      cloudlog.event("pandad.flash_and_connect", count=count)
      if (count % 2) == 0:
        HARDWARE.reset_internal_panda()
      else:
        HARDWARE.recover_internal_panda()
      count += 1
      wait_for_internal_panda()

      # Flash all Pandas in DFU mode
      for serial in PandaDFU.list():
        cloudlog.info(f"Panda in DFU mode found, flashing recovery {serial}")
        PandaDFU(serial).recover()
        time.sleep(1)
        wait_for_internal_panda()

      panda_serials = Panda.list()
      choice = None
      if not panda_serials and not legacy_migration_attempted and HARDWARE.get_device_type() == "tizi":
        legacy_migration_attempted = True
        HARDWARE.reset_internal_panda()
        time.sleep(0.5)
        choice = startup_choice(Params())
        filename = firmware_path(FW_PATH, McuType.H7.config.app_fn, choice)
        if (serial := migrate_legacy_tres_firmware(filename)) is not None:
          if not Panda.wait_for_panda(serial, timeout=5):
            raise PandaProtocolMismatch("Legacy Panda migration did not start current firmware")
          panda_serials = Panda.list()
      if len(panda_serials):
        cloudlog.info(f"{len(panda_serials)} panda found, connecting - {panda_serials}")
        if choice is None:
          choice = startup_choice(Params())
        if HARDWARE.get_device_type() == "tici" and Path("/data/starpilot-c3-paired").is_file():
          choice = replace(choice, paired_f4=True)
        if len(set(panda_serials)) != len(panda_serials):
          raise ValueError('Duplicate Panda hardware serial')
        selected_firmware = {serial: flash_panda(serial, choice, bootstub_repairs=bootstub_repairs) for serial in panda_serials}
        ordering = []
        for serial in panda_serials:
          with Panda(serial) as panda:
            ordering.append((not panda.is_internal(), panda.get_type(), panda.get_usb_serial()))
        panda_serials = [serial for _, _, serial in sorted(ordering)]
        if set(panda_serials) != set(selected_firmware):
          raise ValueError('Panda hardware identity changed after flashing')

        # run real pandad
        os.environ['MANAGER_DAEMON'] = 'pandad'
        process = subprocess.Popen(["./pandad", *panda_serials], cwd=os.path.join(BASEDIR, "openpilot/selfdrive/pandad"),
                                   env=firmware_environment(selected_firmware))
        process.wait()
    # TODO: wrap all panda exceptions in a base panda exception
    except (usb1.USBErrorNoDevice, usb1.USBErrorPipe):
      # a panda was disconnected while setting everything up. let's try again
      cloudlog.exception("Panda USB exception while setting up")
    except PandaProtocolMismatch:
      cloudlog.exception("pandad.protocol_mismatch")
    except Exception:
      cloudlog.exception("pandad.uncaught_exception")


if __name__ == "__main__":
  main()
