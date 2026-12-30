from collections.abc import Callable

from openpilot.common.hardware import HARDWARE
from openpilot.common.params import Params
from openpilot.starpilot.longitudinal.enhanced_stop_hold import KEY as HOLD_KEY, LABEL as HOLD_LABEL, DESCRIPTION as HOLD_DESCRIPTION
from openpilot.starpilot.car.hyundai.aol import ioniq6_alpha_long_available
from openpilot.starpilot.car.ford.longitudinal_preferences import release_long_available as ford_release_long_available
from opendbc.car.volkswagen.meb_modes import MEB_CARS, settings_capable as meb_settings_capable
from openpilot.starpilot.car.volkswagen.preferences import stock_long_requested
from openpilot.starpilot.ui.native.renderer import SCREEN_DEVICES, SCREEN_KEY
from openpilot.selfdrive.ui.widgets.ssh_key import ssh_key_item
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import button_item, toggle_item
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import DialogResult

# Description constants
DESCRIPTIONS = {
  'enable_adb': tr_noop(
    "ADB (Android Debug Bridge) allows connecting to your device over USB or over the network. " +
    "See https://docs.comma.ai/how-to/connect-to-comma for more info."
  ),
  'ssh_key': tr_noop(
    "Warning: This grants SSH access to all public keys in your GitHub settings. Never enter a GitHub username " +
    "other than your own. A comma employee will NEVER ask you to add their GitHub username."
  ),
  'alpha_longitudinal': tr_noop(
    "<b>WARNING: openpilot longitudinal control is in alpha for this car and may disable Automatic Emergency Braking (AEB).</b><br><br>" +
    "On this car, openpilot defaults to the car's built-in ACC instead of openpilot's longitudinal control. " +
    "This saves a request for openpilot longitudinal control; an exact vehicle check and verified takeover are required at startup. " +
    "Enabling End to End is recommended when enabling openpilot longitudinal control alpha. " +
    "Changing this setting will restart openpilot if the car is powered on."
  ),
  'cellular_disabled': tr_noop(
    "Hang up cellular data and don't redial. The modem stays registered and the SIM is untouched. " +
    "Remote access over cellular data is unavailable while this is enabled."
  ),
  'screen_layers': tr_noop(
    "Let the display enlarge the screen and show the road camera, so the processor has less to draw. " +
    "Text is slightly softer. Applies after a device restart."
  ),
}



def _volvo_v40_alpha_long_warning() -> str:
  """What Alpha Longitudinal turns on for the Volvo V40 (handoff 0.61), shown in the toggle and its confirmation."""
  from openpilot.starpilot.car.volvo.vehicle_settings import ALPHA_LONG_WARNING, is_v40
  cp = ui_state.CP
  return " " + ALPHA_LONG_WARNING if cp is not None and is_v40(cp.carFingerprint) else ""

class DeveloperLayout(Widget):
  def __init__(self, on_open_arabesque: Callable | None = None, arabesque_available: Callable[[], bool] = lambda: False):
    super().__init__()
    self._params = Params()
    self._is_release = self._params.get_bool("IsReleaseBranch")

    # Build items and keep references for callbacks/state updates
    self._adb_toggle = toggle_item(
      lambda: tr("Enable ADB"),
      description=lambda: tr(DESCRIPTIONS["enable_adb"]),
      initial_state=self._params.get_bool("AdbEnabled"),
      callback=self._on_enable_adb,
      enabled=ui_state.is_offroad,
    )

    # SSH enable toggle + SSH key management
    self._ssh_toggle = toggle_item(
      lambda: tr("Enable SSH"),
      description="",
      initial_state=self._params.get_bool("SshEnabled"),
      callback=self._on_enable_ssh,
    )
    self._ssh_keys = ssh_key_item(lambda: tr("SSH Keys"), description=lambda: tr(DESCRIPTIONS["ssh_key"]))

    self._joystick_toggle = toggle_item(
      lambda: tr("Joystick Debug Mode"),
      description="",
      initial_state=self._params.get_bool("JoystickDebugMode"),
      callback=self._on_joystick_debug_mode,
      enabled=ui_state.is_offroad,
    )

    self._long_maneuver_toggle = toggle_item(
      lambda: tr("Longitudinal Maneuver Mode"),
      description="",
      initial_state=self._params.get_bool("LongitudinalManeuverMode"),
      callback=self._on_long_maneuver_mode,
    )

    self._lat_maneuver_toggle = toggle_item(
      lambda: tr("Lateral Maneuver Mode"),
      description="",
      initial_state=self._params.get_bool("LateralManeuverMode"),
      callback=self._on_lat_maneuver_mode,
    )

    self._alpha_long_toggle = toggle_item(
      lambda: tr("openpilot Longitudinal Control (Alpha)"),
      description=lambda: tr(DESCRIPTIONS["alpha_longitudinal"]) + _volvo_v40_alpha_long_warning(),
      initial_state=self._params.get_bool("AlphaLongitudinalEnabled"),
      callback=self._on_alpha_long_enabled,
      enabled=lambda: ui_state.is_offroad(),
    )

    self._always_hold_toggle = toggle_item(
      lambda: tr(HOLD_LABEL), description=lambda: tr(HOLD_DESCRIPTION),
      initial_state=self._params.get_bool(HOLD_KEY), callback=self._on_always_hold, enabled=ui_state.is_offroad,
    )

    self._ui_debug_toggle = toggle_item(
      lambda: tr("UI Debug Mode"),
      description="",
      initial_state=self._params.get_bool("ShowDebugInfo"),
      callback=self._on_enable_ui_debug,
    )
    self._on_enable_ui_debug(self._params.get_bool("ShowDebugInfo"))

    self._cellular_disabled_toggle = toggle_item(
      lambda: tr("Disable Cellular"),
      description=lambda: tr(DESCRIPTIONS["cellular_disabled"]),
      initial_state=self._params.get_bool("CellularDisabled"),
      callback=self._on_cellular_disabled,
    )

    self._screen_layers_toggle = toggle_item(
      lambda: tr("Faster Screen Drawing"),
      description=lambda: tr(DESCRIPTIONS["screen_layers"]),
      initial_state=self._params.get(SCREEN_KEY, return_default=True),
      callback=self._on_screen_layers,
      enabled=ui_state.is_offroad,
    )
    self._screen_layers_toggle.set_visible(HARDWARE.get_device_type() in SCREEN_DEVICES)

    self._scroller = Scroller([
      button_item("Arabesque", lambda: tr("OPEN"), callback=on_open_arabesque,
                  enabled=lambda: on_open_arabesque is not None and arabesque_available()),
      self._adb_toggle,
      self._ssh_toggle,
      self._ssh_keys,
      self._joystick_toggle,
      self._long_maneuver_toggle,
      self._lat_maneuver_toggle,
      self._alpha_long_toggle,
      self._always_hold_toggle,
      self._ui_debug_toggle,
      self._screen_layers_toggle,
      self._cellular_disabled_toggle,
    ], line_separator=True, spacing=0)

    # Toggles should be not available to change in onroad state
    ui_state.add_offroad_transition_callback(self._update_toggles)

  def _render(self, rect):
    self._scroller.render(rect)

  def show_event(self):
    super().show_event()
    self._scroller.show_event()
    self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()

    # Hide non-release toggles on release builds
    # TODO: we can do an onroad cycle, but alpha long toggle requires a deinit function to re-enable radar and not fault
    for item in (self._joystick_toggle, self._long_maneuver_toggle, self._lat_maneuver_toggle, self._alpha_long_toggle):
      item.set_visible(not self._is_release)

    # CP gating
    cp = ui_state.CP
    if cp is not None:
      alpha_avail = (meb_settings_capable(cp) if cp.brand == 'volkswagen' and cp.carFingerprint in MEB_CARS
                     else cp.alphaLongitudinalAvailable or ioniq6_alpha_long_available(cp) or cp.brand == 'volvo')
      if not alpha_avail or (self._is_release and not (meb_settings_capable(cp) or ford_release_long_available(cp))):
        self._alpha_long_toggle.set_visible(False)
      else:
        self._alpha_long_toggle.set_visible(True)

      long_man_enabled = ui_state.has_longitudinal_control and ui_state.is_offroad()
      self._long_maneuver_toggle.action_item.set_enabled(long_man_enabled)
      self._lat_maneuver_toggle.action_item.set_enabled(ui_state.is_offroad())
    else:
      self._long_maneuver_toggle.action_item.set_enabled(False)
      self._lat_maneuver_toggle.action_item.set_enabled(False)
      self._alpha_long_toggle.set_visible(False)

    # TODO: make a param control list item so we don't need to manage internal state as much here
    # refresh toggles from params to mirror external changes
    for key, item in (
      ("AdbEnabled", self._adb_toggle),
      ("SshEnabled", self._ssh_toggle),
      ("JoystickDebugMode", self._joystick_toggle),
      ("LongitudinalManeuverMode", self._long_maneuver_toggle),
      ("LateralManeuverMode", self._lat_maneuver_toggle),
      ("AlphaLongitudinalEnabled", self._alpha_long_toggle),
      (HOLD_KEY, self._always_hold_toggle),
      ("ShowDebugInfo", self._ui_debug_toggle),
      ("CellularDisabled", self._cellular_disabled_toggle),
    ):
      value = (not stock_long_requested(self._params) if key == "AlphaLongitudinalEnabled" and meb_settings_capable(ui_state.CP)
               else self._params.get_bool(key))
      item.action_item.set_state(value)
    self._screen_layers_toggle.action_item.set_state(self._params.get(SCREEN_KEY, return_default=True))

  def _on_screen_layers(self, state: bool):
    if ui_state.is_offroad():
      self._params.put_bool(SCREEN_KEY, state, block=True)
    self._screen_layers_toggle.action_item.set_state(self._params.get(SCREEN_KEY, return_default=True))

  def _on_always_hold(self, state: bool):
    if ui_state.is_offroad():
      self._params.put_bool(HOLD_KEY, state, block=True)
    self._always_hold_toggle.action_item.set_state(self._params.get_bool(HOLD_KEY))

  def _on_enable_ui_debug(self, state: bool):
    self._params.put_bool("ShowDebugInfo", state, block=True)
    gui_app.set_show_touches(state)
    gui_app.set_show_fps(state)

  def _on_cellular_disabled(self, state: bool):
    self._params.put_bool("CellularDisabled", state, block=True)

  def _on_enable_adb(self, state: bool):
    self._params.put_bool("AdbEnabled", state, block=True)

  def _on_enable_ssh(self, state: bool):
    self._params.put_bool("SshEnabled", state, block=True)

  def _on_joystick_debug_mode(self, state: bool):
    self._params.put_bool("JoystickDebugMode", state, block=True)
    self._params.put_bool("LongitudinalManeuverMode", False, block=True)
    self._long_maneuver_toggle.action_item.set_state(False)
    self._params.put_bool("LateralManeuverMode", False, block=True)
    self._lat_maneuver_toggle.action_item.set_state(False)

  def _on_long_maneuver_mode(self, state: bool):
    self._params.put_bool("LongitudinalManeuverMode", state, block=True)
    self._params.put_bool("JoystickDebugMode", False, block=True)
    self._joystick_toggle.action_item.set_state(False)
    self._params.put_bool("LateralManeuverMode", False, block=True)
    self._lat_maneuver_toggle.action_item.set_state(False)

  def _on_lat_maneuver_mode(self, state: bool):
    self._params.put_bool("LateralManeuverMode", state, block=True)
    self._params.put_bool("ExperimentalMode", False, block=True)
    self._params.put_bool("JoystickDebugMode", False, block=True)
    self._joystick_toggle.action_item.set_state(False)
    self._params.put_bool("LongitudinalManeuverMode", False, block=True)
    self._long_maneuver_toggle.action_item.set_state(False)

  def _on_alpha_long_enabled(self, state: bool):
    if state:
      def confirm_callback(result: DialogResult):
        if result == DialogResult.CONFIRM:
          cp = ui_state.CP
          if (not ui_state.is_offroad() or cp is None or
              not (meb_settings_capable(cp) if cp.brand == 'volkswagen' and cp.carFingerprint in MEB_CARS
                     else cp.alphaLongitudinalAvailable or ioniq6_alpha_long_available(cp) or cp.brand == 'volvo') or
              self._is_release and not (meb_settings_capable(cp) or ford_release_long_available(cp))):
            self._alpha_long_toggle.action_item.set_state(False)
            return
          self._params.put_bool("AlphaLongitudinalEnabled", True, block=True)
          self._params.put_bool("OnroadCycleRequested", True, block=True)
          self._update_toggles()
        else:
          self._alpha_long_toggle.action_item.set_state(False)

      # show confirmation dialog
      content = (f"<h1>{self._alpha_long_toggle.title}</h1><br>" +
                 f"<p>{self._alpha_long_toggle.description}</p>")

      dlg = ConfirmDialog(content, tr("Enable"), rich=True, callback=confirm_callback)
      gui_app.push_widget(dlg)

    else:
      if not ui_state.is_offroad():
        self._alpha_long_toggle.action_item.set_state(True)
        return
      self._params.put_bool("AlphaLongitudinalEnabled", False, block=True)
      self._params.put_bool("OnroadCycleRequested", True, block=True)
      self._update_toggles()
