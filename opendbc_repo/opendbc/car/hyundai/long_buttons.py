from opendbc.car import structs
from opendbc.car.hyundai.ev9_longitudinal import qualified as ev9_qualified
from opendbc.car.hyundai.ioniq5pe_long_profile import qualified as pe_qualified
from opendbc.car.hyundai.values import CAR, HyundaiFlags, Buttons


def qualified(cp):
  if ev9_qualified(cp) or pe_qualified(cp):
    return True
  dynamic = int(HyundaiFlags.HAS_LDA_BUTTON | HyundaiFlags.USE_FCA | HyundaiFlags.SEND_LFA)
  declared = int(CAR.HYUNDAI_ELANTRA_HEV_2024.config.flags)
  return bool(cp.brand == 'hyundai' and cp.carFingerprint == CAR.HYUNDAI_ELANTRA_HEV_2024 and
    int(cp.flags) & ~dynamic == declared & ~dynamic and not cp.passive and not cp.notCar and not cp.dashcamOnly and
    cp.openpilotLongitudinalControl and not cp.pcmCruise and cp.alphaLongitudinalAvailable and
    cp.steerControlType == structs.CarParams.SteerControlType.torque and cp.alternativeExperience == 0 and
    len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hyundai and
    cp.safetyConfigs[0].safetyParam == 0x800E)


class LongCruiseButtons:
  def __init__(self, *, track_main, engage_main=False):
    self.track_main = track_main
    self.engage_main = engage_main
    self.main_engage = False
    self.engaged = False
    self.raw_button = Buttons.NONE
    self.pause_resume = False
    self.main_on = False
    self.adaptive_held = False
    self.normal_held = False
    self.button = Buttons.NONE
    self.blocked = False
    self.button_enable = False
    self.cruise_transitions = ()
    self.main_transitions = ()
    self.main_seen = False
    self.normal_seen = False

  def observe(self, samples):
    cruise, main = [], []
    self.button_enable = self.main_seen = self.normal_seen = False
    cancel_seen = main_enable = False
    for adaptive, normal, button in samples:
      adaptive, normal, button = bool(adaptive), bool(normal), int(button)
      if self.engage_main and button == Buttons.CANCEL:
        if self.raw_button != Buttons.CANCEL:
          self.pause_resume = self.main_on and not self.engaged and not adaptive and not normal
      else:
        self.pause_resume = False
      self.raw_button = button
      if self.pause_resume:
        button = Buttons.RES_ACCEL
      any_main = adaptive or normal
      self.main_seen |= any_main
      self.normal_seen |= normal
      cancel_seen |= button == Buttons.CANCEL
      if adaptive != self.adaptive_held:
        main.append((int(adaptive), int(self.adaptive_held)))
        if adaptive:
          self.main_on = not self.main_on
          self.main_engage = self.engage_main and self.main_on
      if normal or button != Buttons.NONE:
        self.main_engage = False
      release = self.main_engage and self.adaptive_held and not adaptive
      if not adaptive:
        self.main_engage = False
      main_enable = release or (main_enable and not any_main and button == Buttons.NONE)
      if button != self.button:
        cruise.append((button, self.button))
      if release:
        self.blocked = False
      elif any_main or button == Buttons.CANCEL or self.blocked or (self.track_main and not self.main_on):
        self.blocked = any_main or button != Buttons.NONE
      elif button != self.button and self.button in (Buttons.SET_DECEL, Buttons.RES_ACCEL):
        self.button_enable = True
      self.button = button
      self.adaptive_held, self.normal_held = adaptive, normal
    if self.main_seen or cancel_seen:
      self.button_enable = False
    self.button_enable |= main_enable
    self.cruise_transitions, self.main_transitions = tuple(cruise), tuple(main)

  def available(self, source_available):
    if self.track_main:
      return bool(source_available and self.main_on and not self.normal_held and not self.normal_seen)
    return bool(source_available and not self.adaptive_held and not self.normal_held and not self.main_seen)


class CarnivalMain(LongCruiseButtons):
  """Only a clean, short MAIN release can set speed. CANCEL always remains CANCEL."""
  def __init__(self):
    super().__init__(track_main=False)
    self.neutral = False
    self.start_ns = 0
    self.last_ns = 0
    self.counter = -1
    self.cancel = False

  def update(self, values, now, ready):
    samples = list(zip(values['ADAPTIVE_CRUISE_MAIN_BTN'], values['NORMAL_CRUISE_MAIN_BTN'],
                       values['CRUISE_BUTTONS'], strict=True))
    held = self.adaptive_held
    self.observe(samples)
    self.cancel = False
    if not ready or now - self.last_ns > 100_000_000:
      self.neutral = False
      self.start_ns = 0
    for (main, normal, button), lkas, count in zip(samples, values['LDA_BTN'], values['COUNTER'], strict=True):
      fresh = count == (self.counter + 1) % 256 and 0 < now - self.last_ns <= 100_000_000
      self.last_ns, self.counter = now, count
      clean = ready and not (normal or button or lkas)
      if not clean or not fresh or len(samples) != 1:
        self.start_ns = 0
      if main and not held:
        self.cancel = self.engaged
        if clean and fresh and self.neutral and not self.engaged and len(samples) == 1:
          self.start_ns = now
      if not main:
        if held and self.start_ns and 30_000_000 <= now - self.start_ns <= 500_000_000:
          self.button_enable = True
        self.start_ns = 0
      self.neutral = clean and not main
      held = main
