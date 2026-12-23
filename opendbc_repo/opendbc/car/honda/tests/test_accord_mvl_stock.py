import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.honda.accord_mvl_stock import qualified
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR, DBC


def final_cp(alpha=False, release=False, hybrid=False):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x1A3] = 8
  if hybrid:
    fingerprint[0][0x184] = 8
  return CarInterface.get_params(CAR.HONDA_ACCORD_11G, fingerprint, [], alpha, release, False)


def test_hybrid_keeps_stock_always_on_lateral():
  # Drive 2026-12-23: the Accord Hybrid's HYBRID flag (0x184) failed this check, so card never marked Always On
  # Lateral and steering only worked while cruise was engaged.
  from opendbc.car.honda.canfd_longitudinal import qualified as canfd_long_qualified
  from opendbc.car.honda.stock_aol import qualified as aol_qualified
  from opendbc.car.honda.values import HondaFlags
  cp = final_cp(hybrid=True)
  assert cp.flags & HondaFlags.HYBRID
  assert qualified(cp) and aol_qualified(cp)
  cp.alternativeExperience = 32
  assert qualified(cp) and aol_qualified(cp, marked_only=True)
  alpha = final_cp(alpha=True, hybrid=True)
  assert alpha.flags & HondaFlags.HYBRID and canfd_long_qualified(alpha) and aol_qualified(alpha)


@pytest.mark.parametrize("hybrid", (False, True))
def test_actual_card_marks_always_on_lateral(hybrid, monkeypatch):
  # Real card startup, as on the device: no replay override, only the AlwaysOnLateral setting.
  from opendbc.car import car_helpers
  from openpilot.cereal import messaging
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.selfdrive.car import card as card_module
  from openpilot.selfdrive.car.card import Car

  monkeypatch.setenv("SIMULATION", "1")
  monkeypatch.setenv("REPLAY", "1")
  monkeypatch.delenv("AOL_REPLAY_RUNTIME", raising=False)
  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x1A3] = 8
  if hybrid:
    fingerprint[0][0x184] = 8
  with OpenpilotPrefix():
    saved = Params()
    for key, value in (("OpenpilotEnabledToggle", True), ("AlwaysOnLateral", True), ("AlphaLongitudinalEnabled", False)):
      saved.put_bool(key, value, block=True)
    observed = (CAR.HONDA_ACCORD_11G, fingerprint, "0" * 17, [], structs.CarParams.FingerprintSource.can, True)
    monkeypatch.setattr(car_helpers, "fingerprint", lambda *args: observed)
    monkeypatch.setattr(card_module, "can_comm_callbacks", lambda *args: (lambda *args: [], lambda frames: None))
    initial_can = messaging.new_message("can", 1)
    monkeypatch.setattr(card_module.messaging, "recv_one_retry", lambda socket: initial_can)
    card = Car()
    assert card.aol_qualified
    assert card.CP.alternativeExperience == 32
    assert [(s.safetyModel, s.safetyParam) for s in card.CP.safetyConfigs] == [(structs.CarParams.SafetyModel.hondaBosch, 80)]


@pytest.mark.parametrize("alpha,release", ((False, False), (False, True), (True, True)))
def test_factory_keeps_stock_acc_without_long_handover(alpha, release):
  cp = final_cp(alpha, release)
  assert cp.safetyConfigs[0].safetyParam == 80
  assert cp.pcmCruise and not cp.openpilotLongitudinalControl
  assert cp.alphaLongitudinalAvailable == (not release)
  assert qualified(cp)
  assert CarInterface(cp).CC.accord_mvl_stock is not None
  for word in (16, 18, 82, 112, 114):
    cp.safetyConfigs[0].safetyParam = word
    assert not qualified(cp)
  cp = final_cp()
  cp.alternativeExperience = 32
  assert qualified(cp)


def test_alpha_long_hands_over_to_the_canfd_long_profile():
  from opendbc.car.honda.canfd_longitudinal import qualified as canfd_long_qualified
  from opendbc.car.honda.stock_aol import qualified as aol_qualified
  cp = final_cp(alpha=True)
  assert cp.alphaLongitudinalAvailable
  assert cp.openpilotLongitudinalControl and not cp.pcmCruise
  assert cp.safetyConfigs[0].safetyParam == 82
  # the long profile is not the stock profile: no stock ownership
  assert not qualified(cp)
  # Always On Lateral: 82 plain, 114 once marked; never a mix of the two
  assert canfd_long_qualified(cp) and aol_qualified(cp) and not aol_qualified(cp, marked_only=True)
  for word, experience, expected in ((82, 0, True), (114, 32, True), (114, 0, False), (82, 32, False), (80, 32, False),
                                     (114, 33, False), (118, 32, False), (2082, 32, False)):
    marked = cp.as_reader().as_builder()
    marked.safetyConfigs[0].safetyParam = word
    marked.alternativeExperience = experience
    assert canfd_long_qualified(marked) == expected, (word, experience)
    assert aol_qualified(marked, marked_only=True) == (expected and experience == 32), (word, experience)


def test_real_parser_controller_camera_button_cadence_and_override_exclusion():
  cp = final_cp()
  ci = CarInterface(cp)
  ci.update([])
  packer = CANPacker(DBC[CAR.HONDA_ACCORD_11G][Bus.pt])
  parser = CANParser(DBC[CAR.HONDA_ACCORD_11G][Bus.pt], [("SCM_BUTTONS", 0)], 2)
  pulses = []
  for frame in range(620):
    now = 1_000_000_000 + frame * 10_000_000
    setting = 1 if 530 <= frame < 540 else 0
    ambient = frame % 256
    source = packer.make_can_msg("SCM_BUTTONS", 0, {
      "CRUISE_BUTTONS": 0, "CRUISE_SETTING": setting, "AMBIENT_LIGHT_MAYBE": ambient})
    camera_hud = packer.make_can_msg("LKAS_HUD", 2, {"LKAS_READY": 1})
    ci.update((now, [source, camera_hud]))
    assert ci.CS.scm_ambient_light == ambient
    assert ci.CS.lkas_hud["LKAS_READY"] == 1
    control = structs.CarControl(enabled=20 <= frame < 610)
    control.cruiseControl.cancel = frame == 560
    control.cruiseControl.resume = frame == 564
    _, messages = ci.apply(control.as_reader(), now)
    camera = [message for message in messages if message[0] == 0x296 and message[2] == 2]
    expected = control.enabled and frame % 4 == 0 and not control.cruiseControl.cancel and not control.cruiseControl.resume
    assert len(camera) == int(expected)
    assert not any(message[0] in (0x1DF, 0x1EF, 0x310, 0x18DAB0F1, 0x6CD5558, 0x6CD5559,
                                  0xF31AA52, 0xF31AA5C, 0x1A45AA4E) for message in messages)
    if camera:
      parser.update((now, camera))
      assert parser.vl["SCM_BUTTONS"]["AMBIENT_LIGHT_MAYBE"] == ambient
      assert parser.vl["SCM_BUTTONS"]["CRUISE_BUTTONS"] == 0
      actual_setting = parser.vl["SCM_BUTTONS"]["CRUISE_SETTING"]
      if actual_setting == 1:
        pulses.append(frame)
      if setting == 1 and frame > 508:
        assert actual_setting == 0
  assert pulses == [500, 504, 508]


@pytest.mark.parametrize("alpha,release,word", ((False, False, 80), (True, False, 82), (True, True, 80)))
@pytest.mark.parametrize("aol", (False, True))
def test_actual_card_publication_and_disabled_controls(alpha, release, word, aol, monkeypatch):
  from opendbc.car.honda.tests.test_stock_startup import exercise_startup
  exercise_startup(CAR.HONDA_ACCORD_11G, alpha, release, aol, word, monkeypatch)
