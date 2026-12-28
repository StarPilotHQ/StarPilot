"""Pair a verified vehicle slot with its application images before starting pandad."""
import hashlib
import os
import re

from openpilot.starpilot.software.zerog_native import check_slot, require, selected
from openpilot.starpilot.zerog import read_state, safe_mode


def board_plan(board, serial, panda, device, choice, images, directory, versions):
  require(not board.bootstub and board.get_usb_serial() == serial, "Panda recovery or identity check required")
  hw = board.get_type()
  expected = {"tici": panda.HW_TYPE_DOS, "tizi": panda.HW_TYPE_TRES, "mici": panda.HW_TYPE_CUATRO}
  require(device in expected and hw in (expected[device], panda.HW_TYPE_RED_PANDA), "Unsupported Panda hardware")
  require(board.get_packets_versions() == versions, "Panda protocol mismatch")
  app = board.get_mcu_type().config.app_fn
  require(app == ("panda.bin.signed" if hw == panda.HW_TYPE_DOS else "panda_h7.bin.signed"), "Panda MCU mismatch")
  filename = choice.filename(app)
  image = directory / filename
  sha = images.get(filename.removesuffix(".bin.signed"))
  require(sha and image.is_file() and not image.is_symlink() and hashlib.sha256(image.read_bytes()).hexdigest() == sha,
          "Missing or changed firmware for this Panda and wake configuration")
  signature = panda.get_signature_from_firmware(image)
  require(len(signature) == 128, "Incomplete Panda image")
  return (hw, image, signature)


def check_health(board, parked):
  health = board.health()
  require(not health["faults"] and not health["fault_status"] and not health["heartbeat_disabled"], "Panda health check failed")
  if parked:
    require(not health["controls_allowed"] and not health["ignition_line"] and not health["ignition_can"],
            "Turn off the vehicle before changing firmware")


def verify_boards(panda, device, choice, images, directory, versions, allowed):
  serials = panda.list()
  require(serials and len(set(serials)) == len(serials) and all(re.fullmatch("[0-9a-fA-F]{24}", s) for s in serials),
          "Missing or ambiguous Panda identity")
  plans = {}
  pending = set()
  for serial in serials:
    with panda(serial, disable_checks=False) as board:
      plans[serial] = board_plan(board, serial, panda, device, choice, images, directory, versions)
      if board.get_signature() != plans[serial][2]:
        pending.add(serial)
      check_health(board, False)
  require(sum(hw != panda.HW_TYPE_RED_PANDA for hw, _, _ in plans.values()) == 1, "Expected one internal Panda")

  def inspect(parked):
    require(allowed() and sorted(panda.list()) == sorted(serials), "Panda set or activation changed")
    for serial, (hw, _, signature) in plans.items():
      with panda(serial, disable_checks=False) as board:
        require(not board.bootstub and board.get_usb_serial() == serial and board.get_type() == hw and
                board.get_packets_versions() == versions, "Panda identity or protocol changed")
        if serial not in pending:
          require(board.get_signature() == signature, "Panda signature mismatch")
        check_health(board, parked)

  # Preflight every board before writing any. Never mix release and staged images.
  for serial in sorted(pending):
    inspect(True)
    with panda(serial, disable_checks=False) as board:
      require(plans[serial] == board_plan(board, serial, panda, device, choice, images, directory, versions), "Panda changed")
      require(allowed(), "Activation cancelled")
      check_health(board, True)
      image = plans[serial][1]
      code = image.read_bytes()
      require(hashlib.sha256(code).hexdigest() == images[image.name.removesuffix(".bin.signed")], "Firmware changed before flash")
      board.flash(fn=str(image), code=code)
    pending.remove(serial)
  inspect(False)
  return {s: plans[s][1].name for s in sorted(serials, key=lambda s: (plans[s][0] == panda.HW_TYPE_RED_PANDA, s))}


def prepare(root, slot, panda, device, choice, versions, running):
  state = read_state(root)
  item = selected(state)
  require(item and item["slot"] == slot, "Port selection changed. Restart while parked.")
  folder = check_slot(root, item)
  images = item["port"]["firmware"]
  require(images, "No approved application images")
  cwd = folder / "openpilot/selfdrive/pandad"
  require(cwd.is_dir() and cwd.resolve() == cwd, "Invalid Panda working directory")

  def allowed():
    return running() and not safe_mode(root) and selected(read_state(root)) == item

  boards = verify_boards(panda, device, choice, images, folder / "panda/board/obj", versions, allowed)
  require(allowed(), "Activation changed")
  return cwd, boards


def handoff(root, slot, count):
  from openpilot.starpilot.galaxy.zerog import save, encode
  token = os.environ.get("STARPILOT_ZEROG_BOOT", "")
  require(re.fullmatch("[a-f0-9]{32}", token) and count > 0, "Missing ZeroG startup attempt")
  save(root / "firmware.json", encode([token, slot, count]), lambda: not safe_mode(root))
