"""Tesla pre-AP hooks card runs: the startup installs and the per-step CAN observers.

The pedal and radar startup contexts fail closed (they raise, as before). The display-only and listen-only parts (pedal
presence, pedal calibration capture) and the host radar config runtime can never stop card: an error drops them.
"""


def install(card, cp_bytes, preferences):
  if card.CP.brand == 'tesla' and card.CP.carFingerprint == 'TESLA_MODEL_S_PREAP':
    card._tesla_preap_cp_frozen = False  # frozen at the first frame, once Car.__init__ has finished
    try:  # no flash reads in the 100 Hz loop: load lazily imported modules now, keep the wheel mapping cached
      from openpilot.starpilot.car.tesla import preap_card_io
      preap_card_io.preimport()
      preap_card_io.start_warmer(card.params)
    except Exception:
      pass
  from openpilot.starpilot.car.tesla.pedal_startup import install as install_pedal
  from openpilot.starpilot.car.tesla.radar_context import install_startup_context
  from openpilot.starpilot.car.tesla.radar_donor_runtime import install as install_radar_runtime
  pedal = install_pedal(card.CI, card.CP, cp_bytes, preferences.tesla_preap_pedal, card.params)
  try:
    from openpilot.starpilot.car.tesla.pedal_calibration_log import log_startup
    log_startup(card.CP, preferences.tesla_preap_pedal, preferences.tesla_preap_radar, pedal, card.params)
  except Exception:
    pass  # A diagnostic record cannot stop native startup.
  try:
    from openpilot.starpilot.car.tesla.pedal_presence import install as install_presence
    card.tesla_preap_pedal_presence = install_presence(card.CP, card.params)
  except Exception:
    card.tesla_preap_pedal_presence = None  # Display only: never stops native startup.
  try:
    from openpilot.starpilot.car.tesla.pedal_capture import install as install_capture
    card.tesla_preap_pedal_capture = install_capture(card.CP, card.params)
  except Exception:
    card.tesla_preap_pedal_capture = None  # Listen-only calibration: never stops native startup.
  card.tesla_preap_radar_context = install_startup_context(card.RI, card.CP, cp_bytes, preferences.tesla_preap_radar)
  install_radar_runtime(card, preferences.tesla_preap_radar)


def observe_can(card, can_list):
  """Before CarState: pedal presence."""
  if not getattr(card, '_tesla_preap_cp_frozen', True):
    from opendbc.car.tesla.preap.cp_cache import freeze
    ci = getattr(card, 'CI', None)
    freeze(card.CP, getattr(ci, 'CP', None), getattr(getattr(ci, 'CS', None), 'CP', None),
           getattr(getattr(ci, 'CC', None), 'CP', None))
    card._tesla_preap_cp_frozen = True
  if getattr(card, 'tesla_preap_pedal_presence', None) is not None:
    try:
      card.tesla_preap_pedal_presence.observe(can_list)
    except Exception:
      card.tesla_preap_pedal_presence = None  # display only: never affects card


def observe_state(card, can_list, CS):
  """After CarState: pedal calibration capture."""
  if getattr(card, 'tesla_preap_pedal_capture', None) is not None:
    try:
      from openpilot.starpilot.car.tesla.pedal_capture import parked
      card.tesla_preap_pedal_capture.update(can_list, parked(CS))
    except Exception:
      card.tesla_preap_pedal_capture = None  # listen only: never affects card


def lateral_authorized(cs, engagement, intent, native, host_enabled, fault_active):
  from opendbc.car import structs

  # Full engagement can release the independent lateral latch on the second pull.
  combined = (engagement.no_pedal_acc and host_enabled and engagement.lateralEnabled and
              not engagement.lateralRearmRequired and not fault_active and not cs.accFaulted and
              not cs.seatbeltUnlatched and not cs.steerFaultTemporary)
  return bool(native is not None and native.lateralAllowed and
              (intent.allowed_latch or (combined and native.requestedLateral)) and
              not intent.pause_lateral and cs.canValid and not cs.canTimeout and
              cs.gearShifter == structs.CarState.GearShifter.drive and not cs.doorOpen and
              not cs.steerFaultPermanent and not cs.steeringDisengage)
