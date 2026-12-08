"""Device-screen buttons of the Tesla pre-AP settings: Calibrate Pedal, Radar Donor VIN, Read Radar VIN and Live Radar.

Each opens a dialog on the device; the write itself goes through PreAPRadarFeature with the same parked authority and car
checks as every settings row. The donor VIN is typed only with the car off and is never logged or shown back.
"""
import time

from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.starpilot.ui.preap_radar_feature import CALIBRATE, DONOR_VIN, LIVE_RADAR, READ_VIN, capability

ACTIONS = frozenset((CALIBRATE, DONOR_VIN, READ_VIN, LIVE_RADAR))
VIN_TITLE = tr_noop("Radar Donor VIN")
VIN_SUBTITLE = tr_noop("17 letters and digits. Leave empty for a radar from this car.")
VIN_INVALID = tr_noop("That is not a VIN. Enter 17 letters and digits, or leave it empty.")
VIN_OFFROAD = tr_noop("Turn the car off to change the donor VIN.")
NOT_SAVED = tr_noop("Could not save")
READ_QUESTION = tr_noop("Read the VIN stored in the radar? Keep the car on and parked; engaging stops the read.")
READ_CONFIRM = tr_noop("Read")


def handle(app, row) -> None:
  if row.key == CALIBRATE:
    start_pedal_calibration(app)
  elif row.key == DONOR_VIN:
    edit_donor_vin(app, row)
  elif row.key == READ_VIN:
    confirm_vin_read(app, row)
  elif row.key == LIVE_RADAR:
    from openpilot.starpilot.ui.preap_live_radar import create_live_radar_screen
    gui_app.push_widget(create_live_radar_screen())


def _alert(message) -> None:
  from openpilot.system.ui.widgets.confirm_dialog import alert_dialog
  gui_app.push_widget(alert_dialog(tr(message)))


def _same_page(app, page) -> bool:
  from openpilot.starpilot.ui.settings_state import Destination
  from openpilot.starpilot.ui.shell import ShellMode
  return app._mode == ShellMode.SETTINGS and app.selected == Destination.DRIVING_CONTROLS and app.feature_page == page


def edit_donor_vin(app, row) -> None:
  from opendbc.car.tesla.preap.radar_donor import VIN_LEN, normalize_radar_donor_vin
  from openpilot.system.ui.widgets import DialogResult
  from openpilot.system.ui.widgets.keyboard import Keyboard
  if not row.available or not app.confirmed_offroad():
    _alert(VIN_OFFROAD)
    return
  page = app.feature_page
  keyboard = Keyboard(max_text_size=VIN_LEN + 4, min_text_size=0)
  keyboard.set_title(tr(VIN_TITLE), tr(VIN_SUBTITLE))

  def entered(result) -> None:
    text = keyboard.text.strip()
    keyboard.clear()
    if result != DialogResult.CONFIRM or not _same_page(app, page) or not app.confirmed_offroad():
      return
    vin = normalize_radar_donor_vin(text) if text else ""
    if text and not vin:
      _alert(VIN_INVALID)
    elif not app.feature_owner.preap_radar.save_donor_vin(vin, row.capability, row.vehicle_fingerprint):
      _alert(NOT_SAVED)
    app._snapshot_cache = None

  keyboard.set_callback(entered)
  gui_app.push_widget(keyboard)


def confirm_vin_read(app, row) -> None:
  from openpilot.system.ui.widgets import DialogResult
  from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
  page = app.feature_page

  def confirmed(result) -> None:
    if result == DialogResult.CONFIRM and _same_page(app, page):
      if not app.feature_owner.preap_radar.request_vin_read(row.capability, row.vehicle_fingerprint):
        _alert(NOT_SAVED)
      app._snapshot_cache = None

  gui_app.push_widget(ConfirmDialog(tr(READ_QUESTION), tr(READ_CONFIRM), callback=confirmed))


def _car_moving() -> bool:
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.starpilot.ui import preap_pedal_cal as cal
  from openpilot.starpilot.ui.runtime_snapshot import display_message
  car = display_message(ui_state.sm, "carState", time.monotonic_ns(), after_frame=ui_state.started_frame) \
    if ui_state.started else None
  return cal.car_moving(bool(ui_state.started), car)


def start_pedal_calibration(app) -> None:
  """BogPilot's Calibrate Pedal (phase2_vehicle.start_calibration): a blocked start shows why; otherwise the intro
  dialog, then the guided screen. Only the screen arms the capture, and leaving it always disarms."""
  from openpilot.selfdrive.ui.ui_state import ui_state
  from openpilot.system.ui.widgets import DialogResult
  from openpilot.system.ui.widgets.confirm_dialog import alert_dialog
  from openpilot.starpilot.ui import preap_pedal_cal as cal
  params = app.feature_owner.params
  def started():
    return bool(ui_state.started)

  snap = cal.read_snapshot(params, started())
  reason = cal.blocked_reason(snap.live, _car_moving())
  if reason or capability(ui_state.CP) is None:
    gui_app.push_widget(alert_dialog(reason or cal.NOT_AVAILABLE))
    return
  page = app.feature_page

  def confirmed(result) -> None:
    if result == DialogResult.CONFIRM and _same_page(app, page):
      session = cal.PedalCalSession(params, started=started, moving=_car_moving)
      gui_app.push_widget(cal.create_calibration_screen(session))
  gui_app.push_widget(cal.create_intro_dialog(confirmed))
