from dataclasses import replace

from opendbc.car import structs
from openpilot.starpilot.aol.intent import AolCardIntent, ButtonType


class TeslaPreapCardIntent(AolCardIntent):
  observe_stock_engagement = True

  @property
  def settings(self):
    return self._settings

  @settings.setter
  def settings(self, value):
    self._settings = replace(value, enabled=True, main_action=0, lkas_action=0)

  def __init__(self, cp, settings):
    # The physical stalk owner is independent of the saved global AOL switch.
    super().__init__(settings, explicit_latch=True)
    self.pull_held = False
    self.pull_neutral = False

  def _arm_from_full_engagement(self, CS, *, source_ns):
    # Set already arms through the physical stalk owner, including neutral credit.
    pass

  def update(self, CS, **kwargs):
    pull = False
    cancel = False
    if len(CS.buttonEvents) == 0:
      # Nearly every frame: nothing to filter, so no copy. Copying the whole CarState through a dict cost card
      # about 0.5 ms a frame.
      filtered = CS
    else:
      state = structs.CarState(**CS.to_dict())
      events = []
      for event in CS.buttonEvents:
        if event.type == ButtonType.setCruise:
          if event.pressed:
            pull = self.pull_neutral and not self.pull_held
            self.pull_held = True
            self.pull_neutral = False
          else:
            self.pull_held = False
            self.pull_neutral = True
        else:
          cancel |= event.type == ButtonType.cancel and event.pressed
          events.append(structs.CarState.ButtonEvent(**event.to_dict()))
      state.buttonEvents = events
      filtered = state.as_reader()
    super().update(filtered, **kwargs)
    healthy = bool(CS.canValid and not CS.canTimeout)
    fault = bool(kwargs.get('fault_active') or CS.accFaulted or CS.steerFaultPermanent or CS.steeringDisengage or
                 CS.doorOpen or CS.gearShifter not in (structs.CarState.GearShifter.drive,
                   structs.CarState.GearShifter.reverse, structs.CarState.GearShifter.neutral))
    if not healthy or fault or cancel:
      self.allowed_latch = False
      self.pull_neutral = False
    elif pull and not self._fault_inhibit and CS.gearShifter == structs.CarState.GearShifter.drive:
      self.allowed_latch = True
      self.pause_lateral = False
      self._last_latch_edge_ns = kwargs.get('now_ns', 0)
    elif not self.pull_held:
      self.pull_neutral = True
