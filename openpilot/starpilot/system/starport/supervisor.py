"""Own Android Auto connection attempts, deadlines, retries and cleanup."""

from __future__ import annotations

import dataclasses
import errno
import ipaddress
import math
import socket
import ssl
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openpilot.common.hardware import COMMA_HARDWARE
from openpilot.starpilot.system.starport import (car_profiles, device_health, head_unit_fixes, identity as identity_store, quirk_state,
                                                 reachability, setup_ladder)
from openpilot.starpilot.system.starport import reconnect_notice
from openpilot.starpilot.system.starport.adapter_syslog import AdapterSyslog
from openpilot.starpilot.system.starport.auto_connect import TABLET_STOP_HOLD, AutoConnectPolicy
from openpilot.starpilot.system.starport.bootstrap import MODERN_MAJOR, NAMES, BootstrapError, BootstrapTimeout, WirelessBootstrap
from openpilot.starpilot.system.starport.bugsink_report import PairingAttempt
from openpilot.starpilot.system.starport.event_log import EventLog
from openpilot.starpilot.system.starport.supervisor_link import (
  LINK_CHECK_INTERVAL as LINK_CHECK_INTERVAL, LINK_CHECK_SLOW as LINK_CHECK_SLOW, LinkWatch,
  NoLease, UsbLease, _where, LOCAL_SOCKET_ERRORS as LOCAL_SOCKET_ERRORS,
  car_never_answered as car_never_answered, drops_cached_channel,
  StrayLinkError, _stray_link,
)
from openpilot.starpilot.system.starport.frame_source import (DEFAULT_PATH as DEFAULT_FRAME_PATH, FLAG_ASYNC_READBACK, FLAG_NV12,
                                                                  FORMAT_NV12, FrameRequest, frame_brightness)
from openpilot.starpilot.system.starport.projection_control import DEFAULT_CONTROL_SOCKET, NATIVE_FOCUS
from openpilot.starpilot.system.starport.reachability import _open_projection, _tcp_failure_kind
from openpilot.starpilot.system.starport.radio_watch import (RADIO_CHANGE_WINDOW as RADIO_CHANGE_WINDOW,
                                                           RADIO_CHECK_INTERVAL as RADIO_CHECK_INTERVAL,
                                                           SharedRadioWatch as SharedRadioWatch, watch_shared_radio)
from openpilot.starpilot.system.starport.supervisor_status import STATE_LABELS, STAGE_STEPS
from openpilot.starpilot.system.starport.touch import DEFAULT_TOUCH_SOCKET, TouchEvent
from openpilot.starpilot.system.starport.view import CAR_FRAME_PATH, ViewSource, renderer_available
from openpilot.starpilot.system.starport.session import (CAR_CERT_ALERTS, CODEC_H265, TLS_STYLES, AuthenticationRejected, PeerRequestedStop,
                                                         ProjectionSession, SharedRadioStall, next_tls_style)

BACKOFF_SECONDS = (2.0, 4.0, 8.0, 15.0, 30.0)
TABLET_RETRY_SECONDS = 1.0   # tablet modes: the tablet redials us, so the listener must be back almost at once
STABLE_SESSION_SECONDS = 30.0
WIFI_RECOVER_RETRY_S = 30.0
DEDICATED_STRIKES = 2         # sessions where aa0 failed but wlan0 joined, before a car stays on wlan0
PEER_STOP_RETRY_SECONDS = 10.0
FRAME_MAX_AGE = 0.5          # never send a UI frame older than this
SOFTWARE_FPS = 15            # libx264 cadence; the hardware encoder runs at 30
UNAVAILABLE_AFTER = 1.0      # focused but no fresh UI frame for this long -> "unavailable" card; the Honda gives the screen back after 3 s without video
SDP_SETTLE = (1.5, 2.2, 3.0)
TCP_ATTEMPTS = 6
PATIENT_TCP_SECONDS = 60.0  # owner toggle: keep retrying a refused projection connection this long
STANDARD_AA_PORT = 5288
VERSION_WAIT_SECONDS = 90.0
ENCODER_RECOVERIES = 3       # hardware encoder reopens allowed per window before the session is torn down
ENCODER_RECOVERY_WINDOW = 10.0
CAR_LINK_HOLD = 10.0         # a hands-free connection from the car counts as "car present" this long
HANGUP_PROMPT = 6            # early hang-ups in a row before an unofficial dongle is asked to restart
DONGLE_RESTART_WAIT = 300.0  # longest wait for that restart
RESTART_QUIET = 20.0         # hands-free silence that counts as the dongle having restarted
HFP_FRESH = 3.0              # a hands-free link from the car this recent still means "the car is reaching out now"
COMMA_PAGE_WINDOW = 6.0         # a hands-free link this soon after we paged the car is ours; later is the car's
RFCOMM_BUSY_WAITS = (1.0, 2.0)   # the kernel can still hold the last session's channel for a moment
CAR_FIRST_WAIT = 8.0         # at ignition, give the car this long to open hands-free before the comma pages it
WIRED_HFP_WAIT = 8.0         # wired hands-free: longest wait for the car to take the hands-free link
WIRED_HFP_SETTLE = 1.0       # the car finishes its hands-free setup before it is asked for the screen
NO_STARPORT_WAIT = 8.0    # a paired device must offer wireless projection within this long
USB_HANDSHAKE_WAIT = 10.0    # the car connected but sent no AOA START this long -> present as an accessory directly
USB_CONFIGURE_WAIT = 15.0    # slower receivers need time to enumerate after the AOA switch
STREAM_STALL_LOG = 1.0       # a streaming loop pass slower than this is logged
REPORTED_SETTINGS = ("connection", "usb_mode", "view", "encoder", "fps", "bitrate_kbps", "rate_control", "gpu_nv12",
                     "async_readback", "wifi_interface", "dedicated_wifi_interface", "verify_head_unit", "version_status",
                     "rfcomm_channel", "phone_class", "auto_connect", "allow_hevc", "keyframe_test", "tall_hevc",
                     "unacked_video", "patient_tcp", "wired_handsfree", "usb_phone", "head_unit_experiments",
                     "head_unit_experiment_rules")


HANDSFREE_UUID = "0000111e-0000-1000-8000-00805f9b34fb"
ADAPTER_CAR_LEARN_S = 10.0  # the car kept its own screen this long before its hands-free is tried
REFUSED_CAR_HINT_S = 120.0


def short_uuids(device: dict) -> list[str]:
  return sorted(uuid[4:8] for uuid in device.get("uuids", []) if uuid.endswith("-0000-1000-8000-00805f9b34fb"))


def encoder_preference(configured: str) -> str:
  return 'hardware' if COMMA_HARDWARE else configured

def _is_onroad() -> bool:
  try:
    from openpilot.common.params import Params
    from openpilot.starpilot.saved_source import read_saved
    raw, readable = read_saved(Params(), "IsOffroad", 1)
    return readable and raw == b"0"
  except Exception:
    return False


def jetlink_blocker() -> str:
  """Why wired USB cannot connect right now: Jetlink's computer link is using the USB-C port. Wired can still be chosen."""
  try:
    from openpilot.common.params import Params
    mode = Params().get("JetlinkMode")
    if type(mode) is int and mode in (1, 2, 3):
      return "Turn off Jetlink to use wired Android Auto"
  except Exception:
    pass
  return ""


def chestnut_blocker() -> str:
  """Why wired USB cannot be chosen at all: a Chestnut is plugged into the comma's USB-C port."""
  try:
    from openpilot.starpilot.models.jetlink_adapter import adapter
    if adapter().chestnut_present():
      return "Wired Android Auto is unavailable while Chestnut is connected"
  except Exception:
    pass
  return ""


def wired_blocker() -> str:
  """Why wired USB must not take the comma's USB-C port, or "" when it is free."""
  return jetlink_blocker() or chestnut_blocker()


class Cancelled(Exception):
  pass


ADOPT_INTERVAL = 20.0         # how often housekeeping looks for a paired car that was never chosen


def choose_only_car(devices: list[dict]) -> tuple[dict | None, list[dict]]:
  """(the car to adopt, every candidate). A car is adopted only when exactly one paired device offers Android Auto Wireless.

  Reads the cached BlueZ service list, so it never pages a device. Two candidates are never guessed between."""
  candidates = [device for device in devices if device.get("paired") and device.get("starport")]
  return (candidates[0] if len(candidates) == 1 else None), candidates


class Supervisor:
  _pairing_note = ""      # why a paired car was not chosen, kept after the pairing window closes
  _reset_note: dict | None = None   # a handshake reset waiting for a session log to be written to
  _touch_reset = False   # Reset touch was tapped: ask the live session for the setup tap again
  _no_starport_since = 0.0
  _wired_car = ""         # the car's Bluetooth address while a wired session holds hands-free
  _refused_car: tuple[str, str, float] = ("", "", 0.0)  # adapter, car, when
  _adapter_car_note: dict | None = None
  def __init__(self, bluez_factory=None, lease_factory=None, bluetooth_client=None, frame_path: str | None = None,
               synthetic: bool = False, car_frame_path: str = CAR_FRAME_PATH, touch_path: str = DEFAULT_TOUCH_SOCKET,
               control_path: str = DEFAULT_CONTROL_SOCKET, renderer_command: list[str] | None = None, onroad=_is_onroad,
               shared_bluetooth_owner=None, source_session: tuple | None = None,
               projection_enabled: Callable[[], bool] = lambda: True):
    self._synthetic = synthetic
    self._onroad = onroad
    self._car_frame_path, self._touch_path, self._control_path = car_frame_path, touch_path, control_path
    self._renderer_command = renderer_command
    self._bluez_factory = bluez_factory
    self._shared_bluetooth_owner = shared_bluetooth_owner
    self._source_session = source_session
    self._projection_enabled = projection_enabled
    self._lease_factory = lease_factory
    self._dedicated_strikes: dict[str, int] = {}
    self._wifi_recover_at = 0.0
    self._bt_client = bluetooth_client
    self._frame_path = frame_path
    self._lock = threading.RLock()
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None
    self._generation = 0
    self._sockets: set[socket.socket] = set()
    self._bluez: Any = None
    self._pairing_until = 0.0
    self._pairing_known: set[str] | None = None  # Android Auto cars already paired when the pairing window opened
    self._pairing_target = "receiver"  # what the open window pairs: the receiver, or the car behind an adapter
    self._pairing_attempt: PairingAttempt | None = None
    self._pairing_seen: tuple = ()
    self._car_seen_at = -CAR_LINK_HOLD
    self._paged_at = -COMMA_PAGE_WINDOW   # when this comma last asked BlueZ to connect to the car
    self._attempt_ended_at: float | None = None
    self._hfp_link = threading.Event()  # set when the chosen car opens the hands-free link
    self._hangups = 0                   # early hang-ups since the receiver last sent its Wi-Fi details
    self._attempt_frames = 0
    self._restart = threading.Event()
    self._restart_how = ""
    self._receiver_seen_at = -RESTART_QUIET  # receiver only, so a companion car cannot fake a restart
    self._modern_reply: dict[str, bool] = {}  # car address -> answer its v4+ version request like a current phone
    self._tls_styles: dict[str, str] = {}      # car key -> how to present the certificate on the next try
    self._tls_epoch = 0                        # bumped by reset and forget so a late attempt cannot write its style back
    self._ladder = setup_ladder.SetupLadder(identity_store.CONFIG_PATH.with_name("setup_state.json"))  # handshake to try per car
    self._strategy: setup_ladder.Strategy | None = None   # the one this attempt runs
    self._quirks = quirk_state.QuirkState(identity_store.CONFIG_PATH.with_name("quirk_state.json"))  # how each car reacts to car-specific fixes
    self._fix_context: dict | None = None       # this session's chosen fix: selection, quirk key and head-unit labels
    self._adapter_syslog = AdapterSyslog(lambda name, **fields: self.log(name, **fields))
    self._video_seen = False                    # video was acknowledged in this session: later failures say nothing about the handshake
    self._run_started = 0.0
    self.auto = AutoConnectPolicy()
    self._companion_retry_at = 0.0
    self.log = EventLog()
    self.config = identity_store.load_config()
    self._status: dict = {"state": "idle", "detail": "", "error": "", "last_stage": "", "attempt": 0,
                          "retry_in": 0.0, "mode": None, "stats": {}, "head_unit": {}, "identity": "", "running": False,
                          "view": "", "encoder": "", "target_fps": 0, "handshake_step": "", "hangups": 0,
                          "dongle_restart": None}

  # ------------------------------------------------------------------ status

  def _set(self, **values) -> None:
    with self._lock:
      self._status.update(values)

  def _stage(self, state: str, detail: str = "") -> None:
    self._check_cancel()
    self._set(state=state, detail=detail, last_stage=state)
    if state in STAGE_STEPS:
      self._set(handshake_step=STAGE_STEPS[state])
    self.log("stage", state=state, detail=detail)

  def _check_cancel(self) -> None:
    if self._stop.is_set():
      raise Cancelled()

  def status(self) -> dict:
    with self._lock:
      status = dict(self._status)
    status["label"] = STATE_LABELS.get(status["state"], status["state"])
    status["receiver_address"] = self.config["receiver_address"]
    status["receiver_name"] = self.config["receiver_name"]
    status["companion_address"] = self.config.get("companion_address", "")
    status["companion_name"] = self.config.get("companion_name", "")
    status["pairing_target"] = self._pairing_target if self._pairing_active() else ""
    status["pairing_note"] = self._pairing_note
    status["car_type"] = self.car_type()
    status["unofficial_dongle"] = self._unofficial_dongle()
    status.update(car_profiles.summary(self.config))
    status["adapter_choice_needed"] = self._adapter_choice_needed()
    status["configured_view"] = self.config["view"]
    status["connection"] = self.config["connection"]
    status["wired_blocked"] = chestnut_blocker()
    status["wired_busy"] = jetlink_blocker()
    status["pairing_ready"] = self._pairing_active()
    status["auto_connect"] = bool(self.config["auto_connect"])
    status["dedicated_wifi_interface"] = bool(self.config["dedicated_wifi_interface"])
    status["allow_hevc"] = bool(self.config["allow_hevc"])
    status["keyframe_test"] = bool(self.config["keyframe_test"])
    status["tall_hevc"] = bool(self.config["tall_hevc"])
    status["unacked_video"] = bool(self.config["unacked_video"])
    status["patient_tcp"] = bool(self.config["patient_tcp"])
    status["wired_handsfree"] = bool(self.config["wired_handsfree"])
    status["usb_phone"] = bool(self.config["usb_phone"])
    status["head_unit_experiments"] = bool(self.config["head_unit_experiments"])
    status["head_unit_experiment_rules"] = list(self.config["head_unit_experiment_rules"])
    status["experimental_fixes"] = head_unit_fixes.experimental_entries()
    status["fix_suggestion"] = self._fix_suggestion()
    status["car_candidates"] = list(getattr(self, "_candidates", []))[:8]  # paired Android Auto devices to choose between
    status["setup_ladder"] = self._ladder.snapshot(self.config["receiver_address"], self.car_type() == "adapter", self._unofficial_dongle())
    status["auto_paused"] = self.auto.suppressed
    status["recent"] = list(self.log.recent)[-8:]
    return status

  # ---------------------------------------------------------------- commands

  def user_start(self) -> None:
    self.auto.manual_start()
    self.start()

  def user_stop(self) -> None:
    """Stop pressed: also holds auto-connect off until the next drive."""
    tablet = self.config["connection"] in ("headunitpad", "openheadunit")
    self.auto.manual_stop(self._session_alive(), time.monotonic(), TABLET_STOP_HOLD if tablet else None)
    self.stop()

  def set_auto_connect(self, enabled: bool) -> None:
    with self._lock:
      self.config["auto_connect"] = bool(enabled)
      identity_store.save_config(self.config)
    self.log("auto_connect_selected", enabled=bool(enabled))

  def set_dedicated_wifi(self, enabled: bool) -> None:
    """Join the car on aa0 so wlan0 keeps its network; used from the next session."""
    with self._lock:
      self.config["dedicated_wifi_interface"] = bool(enabled)
      identity_store.save_config(self.config)
    self.log("dedicated_wifi_selected", enabled=bool(enabled))

  def set_allow_hevc(self, enabled: bool) -> None:
    """Let a car that offers only H.265 get H.265 video; used from the next session. Cars with an H.264 mode never change."""
    with self._lock:
      self.config["allow_hevc"] = bool(enabled)
      identity_store.save_config(self.config)
    self.log("allow_hevc_selected", enabled=bool(enabled))

  def set_keyframe_test(self, enabled: bool) -> None:
    """H.265 sessions send every frame as a keyframe and log acks and the first frames; used from the next session."""
    with self._lock:
      self.config["keyframe_test"] = bool(enabled)
      identity_store.save_config(self.config)
    self.log("keyframe_test_selected", enabled=bool(enabled))

  def set_tall_hevc(self, enabled: bool) -> None:
    """H.265 sessions use the car's 1080x1920 mode when it offers one; used from the next session."""
    with self._lock:
      self.config["tall_hevc"] = bool(enabled)
      identity_store.save_config(self.config)
    self.log("tall_hevc_selected", enabled=bool(enabled))

  def set_unacked_video(self, enabled: bool) -> None:
    """Sessions send video without waiting for the car's acknowledgments, on any codec; used from the next session."""
    with self._lock:
      self.config["unacked_video"] = bool(enabled)
      identity_store.save_config(self.config)
    self.log("unacked_video_selected", enabled=bool(enabled))

  def set_patient_tcp(self, enabled: bool) -> None:
    """Keep retrying a refused projection connection for up to a minute; used from the next connection."""
    with self._lock:
      self.config["patient_tcp"] = bool(enabled)
      identity_store.save_config(self.config)
    self.log("patient_tcp_selected", enabled=bool(enabled))

  def set_wired_handsfree(self, enabled: bool) -> None:
    """Wired sessions connect hands-free to the car and send the pairing request before asking for the screen; from the next session."""
    with self._lock:
      self.config["wired_handsfree"] = bool(enabled)
      identity_store.save_config(self.config)
    self.log("wired_handsfree_selected", enabled=bool(enabled))

  def set_usb_phone(self, enabled: bool) -> None:
    """Wired sessions present as an Android phone (MTP) until the car's accessory handshake; from the next session."""
    with self._lock:
      self.config["usb_phone"] = bool(enabled)
      identity_store.save_config(self.config)
    self.log("usb_phone_selected", enabled=bool(enabled))

  def set_head_unit_experiments(self, enabled: bool) -> None:
    """Enable or disable opt-in car and dongle fixes for future sessions."""
    with self._lock:
      self.config["head_unit_experiments"] = bool(enabled)
      identity_store.save_config(self.config)
    self.log("head_unit_experiments_selected", enabled=bool(enabled))

  def set_head_unit_experiment_rule(self, rule_id: str, enabled: bool) -> bool:
    if rule_id not in head_unit_fixes.experiment_ids():
      return False
    with self._lock:
      rules = set(self.config["head_unit_experiment_rules"])
      rules.add(rule_id) if enabled else rules.discard(rule_id)
      self.config["head_unit_experiment_rules"] = sorted(rules)
      identity_store.save_config(self.config)
    self.log("head_unit_experiment_selected", rule=rule_id, enabled=bool(enabled))
    return True

  def dismiss_fix_suggestion(self, rule_id: str) -> bool:
    key = quirk_state.QuirkState.key_for(self.config["receiver_address"])
    if not key or rule_id not in head_unit_fixes.rule_ids():
      return False
    with self._lock:
      self._quirks.dismiss(key, rule_id)
      self._quirks.save()
    return True

  def _fix_suggestion(self) -> dict | None:
    """Setup-screen advice about a car-specific fix; shown only for a wireless car with a recorded failure. Never switches anything on."""
    address = self.config["receiver_address"]
    key = quirk_state.QuirkState.key_for(address)
    if not key or self.config["connection"] != "wireless":
      return None
    entry = self._quirks.cars.get(key)
    if not entry:
      return None
    profile, _ = car_profiles.resolve(self.config)
    return head_unit_fixes.suggestion(self.config, entry["fingerprint"], "wireless", self._quirks, key, car_type=self.car_type(), profile=profile)

  def _adapter_choice_needed(self) -> bool:
    return self.car_type() == "adapter" and not self.config.get("car_profile_override")

  def start(self, trigger: str = "manual") -> None:
    with self._lock:
      if not self._projection_enabled():
        raise RuntimeError("Android Auto is disabled")
      if self._adapter_choice_needed():
        raise RuntimeError("Choose your adapter model (AAWireless or Other) in Galaxy first")
      if self.config["connection"] == "wired" and (reason := wired_blocker()):
        raise RuntimeError(reason)
      if self._thread is not None and self._thread.is_alive():
        if self._stop.is_set():
          raise RuntimeError("Android Auto is still stopping; try again in a moment")
        return
      if self.config["connection"] == "wireless" and not self.config["receiver_address"]:
        raise RuntimeError("Choose your car first")
      identity = identity_store.load_identity()  # fail fast with a clear message
      self._stop.clear()
      self._generation += 1
      self._set(state="connecting_bluetooth", detail="", error="", attempt=0, retry_in=0.0, running=True,
                identity=identity_store.expiry_warning(identity))
      self._thread = threading.Thread(target=self._run, args=(self._generation, trigger), name="starport_session", daemon=True)
      self._thread.start()

  def stop(self, timeout: float = 8.0, graceful: float = 3.0) -> None:
    """Cancel the session: let a streaming session say goodbye to the car, then force it."""
    thread = self._thread
    self._stop.set()
    if thread is not None:
      thread.join(timeout=graceful)
    self._close_sockets()  # unblocks any stage still waiting on Bluetooth or the network
    if thread is not None:
      thread.join(timeout=max(0.0, timeout - graceful))
    with self._lock:
      if thread is not None and thread.is_alive():
        return  # still cleaning up; start() refuses until it finishes
      self._thread = None
      if self._status["state"] != "error":
        self._set(state="idle", detail="")
      self._set(running=False, retry_in=0.0)

  def select_receiver(self, address: str, name: str = "") -> None:
    from openpilot.starpilot.system.starport.bt_sockets import normalize_address
    address = normalize_address(address)
    device = self._phone().device(address)
    if device is None or not device['paired'] or not device.get('starport'):
      raise RuntimeError('Choose a paired Android Auto receiver')
    with self._lock:
      if self._thread is not None and self._thread.is_alive():
        raise RuntimeError("Stop Android Auto before changing the car")
      if self._bluez is not None and self.config['receiver_address'] and self.config['receiver_address'] != address:
        self._bluez.release()
      if self.config["receiver_address"] != address:
        self.config.update(companion_address="", companion_name="", companion_learned=False, car_fingerprint={})
      self.config.update(receiver_address=address, receiver_name=name or address)
      identity_store.save_config(self.config)
    self._unselect_car_audio(address)
    try:
      self._phone().acquire()
      self._phone().set_trusted(address)  # the car's own connections are accepted onroad, like a phone's
    except Exception as error:
      self.log("trust_failed", error=str(error))

  def forget_receiver(self, address: str) -> bool:
    """A Bluetooth pairing was deleted: drop it as the chosen car or companion, and its RFCOMM channel,
    so it leaves the car pickers and auto-connect stops paging it. True if it was the chosen car."""
    from openpilot.starpilot.system.starport.bt_sockets import normalize_address
    address = normalize_address(address)
    chosen = self.config["receiver_address"].upper() == address
    if chosen and self._session_alive():
      self.stop()
    with self._lock:
      companion = self.config.get("companion_address", "").upper() == address
      cache, replies = dict(self.config["rfcomm_cache"]), dict(self.config.get("modern_reply_cache", {}))
      cached = cache.pop(address, None) is not None
      cached = replies.pop(address, None) is not None or cached
      styles = dict(self.config.get("tls_style_cache", {}))
      cached = styles.pop(address, None) is not None or cached
      self._tls_styles.pop(address, None)
      self._tls_epoch += 1
      learned = self._ladder.forget(address)
      if self._quirks.forget(quirk_state.QuirkState.key_for(address)):
        self._quirks.save()
        learned = True
      if not (chosen or companion or cached or learned):
        return False  # nothing of this device was kept
      self.config.update(rfcomm_cache=cache, modern_reply_cache=replies, tls_style_cache=styles)
      self._modern_reply.pop(address, None)
      if chosen:
        if self._bluez is not None:
          self._bluez.release()
        self.config.update(receiver_address="", receiver_name="", companion_address="", companion_name="", companion_learned=False, car_fingerprint={},
                           touch_units_cache={})
      elif companion:
        self.config.update(companion_address="", companion_name="", companion_learned=False)
      identity_store.save_config(self.config)
    self.log("car_forgotten", address=address, receiver=chosen, companion=companion)
    return chosen

  def reset_handshake(self) -> bool:
    """Start the chosen car's handshake over from the standard one, keeping its pairing."""
    with self._lock:
      address = self.config["receiver_address"]
      entry = dict(self._ladder.cars.get(address.upper(), {})) if address else {}
      replies = dict(self.config.get("modern_reply_cache", {}))
      reset = bool(address) and (self._ladder.reset(address) | (replies.pop(address.upper(), None) is not None))
      styles = dict(self.config.get("tls_style_cache", {}))
      keys = {address.upper(), self._tls_key()} if address else set()
      saved_styles = [styles.pop(key, None) for key in keys]
      current_styles = [self._tls_styles.pop(key, None) for key in keys]
      self._tls_epoch += 1
      if any(style is not None for style in saved_styles + current_styles):
        self.config["tls_style_cache"] = styles
        reset = True
      if address:
        key = quirk_state.QuirkState.key_for(address)
        had_fix_state = key in self._quirks.cars
        self._quirks.reset(key)
        self._quirks.save()
        reset = reset or had_fix_state
      if address and self.config.get("touch_units_cache"):
        self.config["touch_units_cache"] = {}
        reset = True
      if reset:
        self._strategy = None
        self.config["modern_reply_cache"] = replies
        self._modern_reply.pop(address.upper(), None)
        identity_store.save_config(self.config)
        self._reset_note = {"reset_at": datetime.now(UTC).isoformat(timespec="seconds"),
                            "from_rung": (entry.get("working") or {}).get("rung") or entry.get("rung"),
                            "last_good": (entry.get("last_good") or {}).get("rung"), "rejected": list(entry.get("rejected", []))}
    if reset and self._session_alive():
      self._flush_reset_note()
    return reset

  def reset_touch(self) -> bool:
    """Forget how the car reports touches so the next tap on the setup dot learns it again."""
    with self._lock:
      cleared = bool(self.config.get("touch_units_cache"))
      if cleared:
        self.config["touch_units_cache"] = {}
        identity_store.save_config(self.config)
      self._touch_reset = True
    self.log("touch_reset", cleared=cleared)
    return True

  def _apply_touch_reset(self, touch) -> None:
    if self._touch_reset:
      self._touch_reset = False
      touch.calibrating = touch.content_space

  def continue_ladder(self) -> bool:
    """Continue tapped: stop waiting for the dongle restart."""
    if self._status.get("state") != "dongle_restart" or self._restart.is_set():
      return False
    self.log("dongle_restart_continue")
    self._restart_how = "continue"
    self._restart.set()
    return True

  def _await_dongle_restart(self) -> None:
    """Ask an unofficial dongle that keeps hanging up for a power cycle; carry on when it returns, on Continue, or on timeout."""
    self._restart.clear()
    self._restart_how = "timeout"
    self.log("dongle_restart_requested", hangups=self._hangups, wait_s=DONGLE_RESTART_WAIT)
    self._set(state="dongle_restart", dongle_restart={"hangups": self._hangups, "wait_s": DONGLE_RESTART_WAIT}, retry_in=0.0, mode=None,
              handshake_step="Waiting for the dongle to restart")
    deadline = time.monotonic() + DONGLE_RESTART_WAIT
    try:
      while not self._restart.is_set() and (remaining := deadline - time.monotonic()) > 0:
        self._wait(min(0.2, remaining))
    except Cancelled:
      self._restart_how = "stopped"
      raise
    finally:
      self.log("dongle_restart_done", how=self._restart_how)
      self._hangups = 0
      self._set(dongle_restart=None, hangups=0, handshake_step="")

  def _flush_reset_note(self) -> None:
    note, self._reset_note = self._reset_note, None
    if note:
      self.log("ladder_reset", **note)

  def set_view(self, view: str) -> None:
    """Choose what the car shows; applies from the next projection session."""
    if view not in ("car", "mirror"):
      raise RuntimeError(f"Unknown view {view!r}")
    with self._lock:
      self.config["view"] = view
      identity_store.save_config(self.config)
    self.log("view_selected", view=view)

  def set_connection(self, connection: str) -> None:
    """Choose wireless (Bluetooth + car Wi-Fi), wired (USB), or HeadunitPad or Open Headunit (on the Galaxy hotspot) projection."""
    if connection not in identity_store.CONNECTIONS:
      raise RuntimeError(f"Unknown connection {connection!r}")
    if connection == "wired" and (reason := chestnut_blocker()):
      raise RuntimeError(reason)
    with self._lock:
      if self._thread is not None and self._thread.is_alive():
        raise RuntimeError("Stop Android Auto before changing the connection")
      self.config["connection"] = connection
      if connection in ("headunitpad", "openheadunit"):
        self.config["auto_connect"] = True
      identity_store.save_config(self.config)
    self.log("connection_selected", connection=connection)

  def car_type(self) -> str:
    """What is in the car, for the setup page: wired and tablet follow the connection, wireless is built-in or an adapter."""
    connection = self.config["connection"]
    if connection == "wired":
      return "usb"
    if connection in ("headunitpad", "openheadunit"):
      return "app"
    return self.config["car_type"] or ("adapter" if self.config.get("companion_address") else "builtin")

  def set_car_type(self, car_type: str) -> None:
    if car_type not in ("builtin", "adapter", "usb", "app"):
      raise RuntimeError(f"Unknown car type {car_type!r}")
    previous_wireless_type = self.config["car_type"] or ("adapter" if self.config.get("companion_address") else "builtin")
    connection = {"usb": "wired", "app": "headunitpad" if self.config["connection"] not in ("headunitpad", "openheadunit")
                  else self.config["connection"]}.get(car_type, "wireless")
    if connection != self.config["connection"]:
      self.set_connection(connection)
    if car_type in ("builtin", "adapter"):
      with self._lock:
        self.config["car_type"] = car_type
        if previous_wireless_type != car_type:
          if self._bluez is not None and self.config["receiver_address"]:
            self._bluez.release()
          self.config.update(receiver_address="", receiver_name="", companion_address="", companion_name="", companion_learned=False, car_fingerprint={})
        if car_type != "adapter":
          self.config["car_profile_override"] = ""  # the adapter model only applies to a wireless adapter
        identity_store.save_config(self.config)
    self.log("car_type_selected", car_type=car_type)

  def set_car_profile(self, profile: str) -> None:
    """Pin a car profile ("default" for standard behavior) or go back to picking it by fingerprint ("")."""
    if not car_profiles.valid_override(profile):
      raise RuntimeError(f"Unknown car profile {profile!r}")
    with self._lock:
      self.config["car_profile_override"] = profile
      identity_store.save_config(self.config)
    self.log("car_profile_selected", profile=profile or "auto")

  def _remember_touch_units(self, key: str, units: str) -> None:
    with self._lock:
      cache = dict(self.config.get("touch_units_cache", {}))
      if cache.get(key) == units:
        return
      cache[key] = units
      self.config["touch_units_cache"] = cache
      identity_store.save_config(self.config)

  def _remember_fingerprint(self, head_unit: dict) -> None:
    fingerprint = car_profiles.fingerprint_from(head_unit, self.config["receiver_address"])
    if fingerprint and fingerprint != self.config.get("car_fingerprint"):
      with self._lock:
        self.config["car_fingerprint"] = fingerprint
        identity_store.save_config(self.config)

  def prepare_pairing(self, seconds: float = 180.0, target: str = "receiver") -> None:
    """Present as a phone (HFP gateway, smartphone class) while the car pairs."""
    if target not in ("receiver", "car"):
      raise ValueError("Invalid pairing target")
    if target == "car" and (self.car_type() != "adapter" or not self.config["receiver_address"]):
      raise RuntimeError("Pair your adapter first")
    if self._adapter_choice_needed():
      raise RuntimeError("Choose your adapter model (AAWireless or Other) in Galaxy first")
    if self._bluez_factory is None and (self._source_session is None or self._shared_bluetooth_owner is None or
                                        not self._shared_bluetooth_owner.session_valid(self._source_session)):
      raise RuntimeError('Current Galaxy pairing authorization required')
    if self._session_alive():
      raise RuntimeError('Stop projection before pairing another receiver')
    bluez = self._phone()
    known = {device["address"] for device in bluez.devices() if device["paired"] and device.get("starport")}
    if self._bluez_factory is None:
      bluez.release()
      bluez.acquire_pairing(phone_class=self.config.get('phone_class', True))
    elif self.config.get('phone_class', True):
      bluez.acquire()
    self._end_pairing("reopened")
    with self._lock:
      self._pairing_known, self._pairing_target = known, target
      self._pairing_until = time.monotonic() + seconds
      self._pairing_attempt, self._pairing_seen = PairingAttempt(seconds), ()
      self._pairing_note, self._no_starport_since = "", 0.0
    self.log("pairing_window", seconds=seconds, target=target)

  def pair_device(self, address: str) -> None:
    if self._source_session is None or self._shared_bluetooth_owner is None or not self._pairing_active():
      raise RuntimeError('Current Galaxy pairing authorization required')
    self._pairing_step("pair_requested")
    self._shared_bluetooth_owner.pair_device(self._source_session, address)

  def pairing_status(self) -> dict:
    if self._source_session is None or self._shared_bluetooth_owner is None:
      return {'active': False, 'receiver': None, 'prompt': None, 'approved': False}
    status = self._shared_bluetooth_owner.incoming_status(self._source_session)
    seen = (status.get('state'), bool(status.get('prompt')), bool(status.get('approved')), status.get('error') or '')
    if seen != getattr(self, '_pairing_seen', ()):
      self._pairing_seen = seen
      self._pairing_step("status", state=seen[0], prompt=seen[1], approved=seen[2], **({'error': seen[3]} if seen[3] else {}))
    return status

  def _pairing_step(self, name: str, **values) -> None:
    attempt = getattr(self, '_pairing_attempt', None)
    if attempt is not None:
      attempt.step(name, **values)

  def _end_pairing(self, result: str, **values) -> None:
    with self._lock:
      attempt, self._pairing_attempt = getattr(self, '_pairing_attempt', None), None
      self._pairing_target = "receiver"
    if attempt is not None:
      if result in ("interrupted", "cancelled", "expired") and attempt.reached_connection():
        values["ended"], result = result, "paired_not_selected"
      attempt.finish(result, **values)

  def pairing_response(self, prompt_id: str, accepted: bool, value: str = '') -> None:
    if not isinstance(prompt_id, str) or len(prompt_id) != 32 or type(accepted) is not bool or not isinstance(value, str):
      raise ValueError('Invalid pairing response')
    if self._source_session is None or self._shared_bluetooth_owner is None or not self._pairing_active() or \
       not self._shared_bluetooth_owner.incoming_response(self._source_session, prompt_id, accepted, value):
      raise RuntimeError('Pairing prompt expired or changed')
    self._pairing_step("prompt_answered", accepted=accepted)

  def cancel_pairing(self) -> None:
    self._end_pairing("cancelled")
    with self._lock:
      self._pairing_until, self._pairing_known = 0.0, None
      phone = self._bluez if not self._session_alive() else None
      if phone is not None:
        self._bluez = None
    if phone is not None:
      phone.close()

  def bind_source_session(self, session: tuple) -> None:
    """Bind a Galaxy-minted, externally revalidated pairing source."""
    if self._shared_bluetooth_owner is None or not self._shared_bluetooth_owner.session_valid(session):
      raise RuntimeError('Galaxy Android Auto pairing source is unavailable')
    with self._lock:
      if self._source_session == session:
        return
      old_phone = self._bluez if not self._session_alive() else None
      if old_phone is not None:
        self._bluez = None
      elif self._bluez is not None and hasattr(self._bluez, 'session'):
        self._bluez.session = session
      self._source_session = session
      if old_phone is not None:
        self._pairing_until, self._pairing_known = 0.0, None
    if old_phone is not None:
      old_phone.close()

  def devices(self) -> list[dict]:
    try:
      devices = self._phone().devices()
    except Exception as error:
      raise RuntimeError(f"Bluetooth unavailable: {error}") from error
    return [{key: device[key] for key in ("address", "name", "paired", "connected", "starport")}
            for device in devices if device["paired"]]

  def maintain(self, now: float | None = None) -> None:
    """Periodic housekeeping from the daemon thread: pairing window, auto-connect."""
    now = time.monotonic() if now is None else now
    self.recover_wifi(now)
    owner = self._shared_bluetooth_owner
    if not self._projection_enabled():
      self._set(error='Android Auto was disabled')
      self.stop(timeout=0.0, graceful=0.0)
      if self._bluez is not None:
        self._bluez.close()
        self._bluez = None
      return
    if owner is not None:
      try:
        owner.maintain_phone_role()
      except Exception:
        self._set(error='Bluetooth receiver identity is unavailable')
        self.stop(timeout=0.0, graceful=0.0)
        if self._bluez is not None:
          self._bluez.close()
          self._bluez = None
        return
      lease = getattr(self._bluez, 'lease', None)
      if lease is not None and lease.released:
        if lease.session is None:
          self._set(error='Selected Bluetooth receiver changed or was unpaired')
          self.stop(timeout=0.0, graceful=0.0)
        else:
          self._pairing_until, self._pairing_known = 0.0, None
          self._end_pairing("interrupted", reason="Bluetooth lease released")
        self._bluez.close()
        self._bluez = None
        return
      if self._source_session is not None and not owner.session_valid(self._source_session):
        with self._lock:
          old_phone = self._bluez if self._bluez is not None and \
                      getattr(getattr(self._bluez, 'lease', None), 'session', None) is not None else None
          if old_phone is not None:
            self._bluez = None
          self._source_session = None
          self._pairing_until, self._pairing_known = 0.0, None
        self._end_pairing("interrupted", reason="Galaxy session ended")
        if old_phone is not None:
          old_phone.close()
    if self._pairing_until:
      if self._pairing_active():
        self._select_new_car()
      else:
        with self._lock:
          self._pairing_until, self._pairing_known = 0.0, None
        self._end_pairing("expired")
        if not self._session_alive():
          self._release_phone()
    self._adopt_only_car(now)
    self._auto_connect(now)

  def _adopt_only_car(self, now: float) -> None:
    """A car that is paired and offers Android Auto but was never chosen (the pairing window closed first, or it was
    paired in Bluetooth settings) becomes the chosen car when it is the only one. Never during a pairing window or session,
    and never a car the owner uses as the Bluetooth audio output: choosing it as the receiver would unselect that, and this
    runs with nobody at the screen (the setup screen's Use button is where that choice is made)."""
    config = self.config
    if (config["receiver_address"] or config["connection"] != "wireless" or self.car_type() == "adapter"
        or not self._projection_enabled() or self._pairing_active() or self._session_alive()
        or now - getattr(self, "_adopt_at", -ADOPT_INTERVAL) < ADOPT_INTERVAL):
      if config["receiver_address"]:
        self._candidates = []
      return
    self._adopt_at = now
    try:
      car, candidates = choose_only_car(self.devices())
    except Exception as error:
      self._adopt_note("car_adopt_unavailable", kind=type(error).__name__, error=str(error)[:120])
      return
    self._candidates = [{"address": device["address"], "name": device.get("name") or device["address"]} for device in candidates]
    if car is None:
      if len(candidates) > 1:
        self._adopt_note("car_adopt_ambiguous", count=len(candidates))
      return
    if self._is_audio_car(car["address"]):
      self._adopt_note("car_adopt_skipped", reason="selected as the Bluetooth audio output")
      return
    try:
      self.select_receiver(car["address"], car.get("name") or "")
    except Exception as error:
      self._adopt_note("car_adopt_failed", error=str(error))
      return
    finally:
      if not self._session_alive():
        self._release_phone()    # select_receiver took the projection role; nothing is connecting, so give it back
    self._candidates = []
    self._adopt_last = None
    self.log("car_adopted", car=car.get("name") or "", reason="only paired Android Auto device")

  def _adopt_note(self, name: str, **values) -> None:
    """Housekeeping runs every 20 s: say what is wrong once, and again only when it changes."""
    signature = (name, tuple(sorted(values.items())))
    if signature != getattr(self, "_adopt_last", None):
      self._adopt_last = signature
      self.log(name, **values)

  def _is_audio_car(self, address: str) -> bool:
    if self._bt_client is None:
      return False
    try:
      return self._bt_client.status().selected_audio.upper() == address.upper()
    except Exception:
      return True   # cannot tell, so leave the owner's audio setup alone

  def _auto_connect(self, now: float) -> None:
    config = self.config
    if self._pairing_active():
      return
    address = config["receiver_address"]
    if config["connection"] == "wired" and self._projection_enabled() and config["auto_connect"]:
      if wired_blocker():
        return
      if self._bluez is not None and not self._session_alive():
        self._release_phone()  # wired needs no Bluetooth
      # The drive is the only sign of the car: the session then waits for its USB handshake,
      # whether the car was on before the comma booted or is switched on after.
      onroad = self._onroad()
      action = self.auto.decide(now, enabled=True, onroad=onroad, car_link=False, ready=True, running=self._session_alive())
      self._apply_auto_action(now, action, onroad)
      return
    if config["connection"] in ("headunitpad", "openheadunit") and self._projection_enabled():
      if not config["auto_connect"]:
        self._auto_note("auto_connect_off")
        return
      if self._bluez is not None and not self._session_alive():
        self._release_phone()
      onroad = self._onroad()
      running = self._session_alive()
      action = self.auto.decide(now, enabled=True, onroad=onroad, car_link=True, ready=True, running=running)
      if action is None and not running:
        self._auto_note("held_after_stop" if self.auto.suppressed else "waiting_after_refusal")
      else:
        self._auto_note("")
      self._apply_auto_action(now, action, onroad)
      return
    if not (self._projection_enabled() and config["auto_connect"] and config["connection"] == "wireless" and address):
      if self._bluez is not None and not self._session_alive() and not self._pairing_active():
        self._release_phone()  # drop a standby gateway left from before auto-connect was turned off
      return
    running = self._session_alive()
    try:
      bluez = self._phone()
      adapter_ready, device = bluez.snapshot(address)
      if adapter_ready and device and device['paired']:
        if self._bluez_factory is None:
          bluez.acquire()
        elif config.get('phone_class', True):
          bluez.register_hfp()
    except Exception:
      adapter_ready, device = False, None  # Bluetooth still starting (or restarting)
    car_device = device
    companion = config.get('companion_address', '')
    if companion and adapter_ready and device and device['paired'] and self._shared_bluetooth_owner is not None:
      try:
        car_device = self._shared_bluetooth_owner.prepare_companion(companion, lambda: self.config.get('companion_address', ''))
        if not running and not car_device['connected'] and now >= self._companion_retry_at:
          self._companion_retry_at = now + 15.0
          car_device = self._shared_bluetooth_owner.prepare_companion(
            companion, lambda: self.config.get('companion_address', ''), connect=True)
      except Exception as error:
        car_device = None
        if not config.get('companion_learned'):
          self._set(error=f'Waiting for selected car: {error}'[:300])
    car_link = bool(car_device and car_device["connected"]) or now - self._car_seen_at < CAR_LINK_HOLD
    onroad = self._onroad()
    linked = car_profiles.tuning(self.config)["stay_while_projecting"] and self._status.get("state") in ("streaming", "suspended")
    action = self.auto.decide(now, enabled=True, onroad=onroad, car_link=car_link, linked=linked,
                              ready=adapter_ready and bool(device and device["paired"]) and
                              (not companion or config.get('companion_learned') or car_link), running=running)
    self._apply_auto_action(now, action, onroad)

  def _auto_note(self, reason: str) -> None:
    if reason != getattr(self, "_auto_reason", ""):
      self._auto_reason = reason
      if reason:
        self.log("auto_connect_skipped", reason=reason, connection=self.config["connection"])

  def _apply_auto_action(self, now: float, action: str | None, onroad: bool) -> None:
    if action == "start":
      trigger = "onroad" if onroad else "car_connected"
      try:
        self.start(trigger=trigger)
      except Exception as error:
        self.auto.start_refused(now)
        self._set(error=f"auto-connect: {error}"[:300])
        self.log("auto_connect_refused", error=str(error))
    elif action == "stop":
      self.log("auto_connect_stop", reason="car gone")
      self.stop()

  def _select_new_car(self) -> None:
    """A car that paired during the pairing window and offers Android Auto becomes the chosen car."""
    if self._session_alive():
      return
    try:
      devices = self._phone().devices()
    except Exception:
      return
    approved = self.pairing_status()
    receiver = approved['receiver'] if approved['active'] and approved['approved'] else None
    if getattr(self, '_pairing_target', "receiver") == "car":
      self._select_adapter_car(devices, receiver)
      return
    with self._lock:
      known = self._pairing_known
      if known is None:
        return
      new = [device for device in devices if receiver is not None and device['address'] == receiver['address'] and
             device["paired"] and device.get("starport") and (device["address"] not in known or self._shared_bluetooth_owner is not None and
              self._shared_bluetooth_owner.phone_lease is not None and
              self._shared_bluetooth_owner.phone_lease.receiver == device["address"])]
      if not new:
        self._note_missing_starport(devices, receiver)
        return
    with self._lock:
      attempt, self._pairing_attempt = getattr(self, '_pairing_attempt', None), None
    try:
      self.cancel_pairing()
      self.select_receiver(new[0]["address"], new[0]["name"])
      self.log("car_selected_after_pairing", car=new[0]["name"])
      if attempt is not None:
        attempt.finish("paired")
    except (RuntimeError, ValueError) as error:
      self.log("car_select_failed", error=str(error))
      if attempt is not None:
        attempt.finish("select_failed", error=str(error))

  def _select_adapter_car(self, devices: list, receiver: dict | None) -> None:
    """The car paired in an adapter's Pair car window becomes the car StarPort links hands-free to before each session."""
    adapter = self.config["receiver_address"].upper()
    device = next((item for item in devices if receiver is not None and item["address"] == receiver["address"] and
                   item["paired"] and item["address"] != adapter and HANDSFREE_UUID in item.get("uuids", [])), None)
    if device is None:
      return
    with self._lock:
      if self.config["receiver_address"].upper() != adapter or self._pairing_known is None or self._pairing_target != "car":
        return
      self._save_companion(device)
      attempt, self._pairing_attempt = getattr(self, '_pairing_attempt', None), None
    self.cancel_pairing()
    self.log("adapter_car_paired", tail=device["address"][-2:])
    if attempt is not None:
      attempt.finish("paired")
    try:
      self._phone().acquire()
      self._phone().set_trusted(device["address"])
    except Exception as error:
      self.log("trust_failed", error=str(error))

  def _save_companion(self, device: dict, learned: bool = False) -> bool:
    """The car behind the adapter; False for a device without hands-free, which must never replace it."""
    if HANDSFREE_UUID not in device.get('uuids', []):
      return False
    self.config.update(companion_address=device['address'], companion_name=device['name'], companion_learned=learned)
    identity_store.save_config(self.config)
    self._refused_car = ("", "", 0.0)
    return True

  def _learn_adapter_car(self, session: ProjectionSession, receiver: str) -> None:
    """The car kept its own screen behind an adapter: if the comma is paired with that car, try hands-free to it next time."""
    requested = session.focus_requested_at
    if self.car_type() != "adapter" or self.config.get("companion_address") or session.focus_granted_at is not None \
       or session.focus_changed_at is None or requested is None or time.monotonic() - requested < ADAPTER_CAR_LEARN_S:
      return
    from openpilot.starpilot.system.starport.bt_sockets import normalize_address
    try:
      address = normalize_address(session.car_bluetooth_address())
    except ValueError:
      return
    if address == receiver.upper():
      return
    try:
      device = self._phone().device(address)
    except Exception as error:
      self.log("adapter_car_unknown", kind=type(error).__name__)
      return
    if device is None or not device["paired"] or HANDSFREE_UUID not in device.get("uuids", []):
      self.log("adapter_car_not_paired", tail=address[-2:])
      return
    with self._lock:
      if self.config["receiver_address"] != receiver or self.car_type() != "adapter" or self.config.get("companion_address"):
        return
      self._save_companion(device, learned=True)
    self.log("adapter_car_learned", tail=address[-2:])

  def _note_missing_starport(self, devices: list, receiver: dict | None) -> None:
    """An approved, paired device that still does not offer wireless Android Auto after a short wait is not a car we can use."""
    device = next((item for item in devices if receiver is not None and item["address"] == receiver["address"] and
                   item["paired"] and not item.get("starport")), None)
    if device is None:
      self._no_starport_since = 0.0
      return
    now = time.monotonic()
    if not self._no_starport_since:
      self._no_starport_since = now
    elif now - self._no_starport_since >= NO_STARPORT_WAIT and not self._pairing_note:
      name = device["name"] or "This device"
      hint = "Using a wireless adapter? Choose Wireless adapter and pair the adapter first, then tap Pair car to pair this car."
      self._pairing_note = f"{name} paired, but it doesn't offer wireless Android Auto. {hint}"
      self._pairing_step("no_starport")
      self.log("pairing_no_starport", address=device["address"])

  def close(self) -> None:
    self.stop()
    if self._bluez is not None:
      try:
        self._bluez.close()
      except Exception:
        pass
      self._bluez = None

  # ----------------------------------------------------------------- helpers

  def _phone(self):
    with self._lock:
      if self._bluez is None:
        if self._bluez_factory is not None:
          bluez = self._bluez_factory(self.log)  # test injection only
        elif self._shared_bluetooth_owner is not None:
          from openpilot.starpilot.system.starport.bluetooth_bridge import LeaseAwarePhone
          bluez = LeaseAwarePhone(self._shared_bluetooth_owner, self._source_session, self.log,
                                 enabled=self._projection_enabled,
                                 selected_receiver=self._selected_receiver)
        else:
          raise RuntimeError('Shared StarPilot Bluetooth owner is required for wireless Android Auto')
        bluez.accepts = self._hfp_accepts
        bluez.on_connection = self._hfp_connected
        self._bluez = bluez
      return self._bluez

  def _pairing_active(self) -> bool:
    return time.monotonic() < self._pairing_until

  def _session_alive(self) -> bool:
    thread = self._thread
    return thread is not None and thread.is_alive()

  def _selected_receiver(self) -> str:
    return self._wired_car or self.config["receiver_address"]

  def _hfp_accepts(self, address: str) -> bool:
    receiver = self._selected_receiver()
    if self._pairing_active() and self._source_session is not None and self._shared_bluetooth_owner is not None:
      lease = self._shared_bluetooth_owner.phone_lease
      return bool(lease is not None and not lease.released and
                  (lease.receiver == address.upper() or lease.incoming is not None and
                   lease.incoming.approved_address == address.upper()))
    accepted = bool(receiver) and (address.upper() == receiver.upper() or
      self._shared_bluetooth_owner is not None and self._shared_bluetooth_owner.companion_accepts(address))
    if not accepted and self.config.get("car_type") == "adapter" and not self.config.get("companion_address"):
      self._refused_car = (receiver.upper(), address.upper(), time.monotonic())
    return accepted

  def phone_window(self, operation: str, session: tuple, **arguments):
    owner = self._shared_bluetooth_owner
    return None if owner is None else owner.phone_window(operation, session, **arguments)

  def companion_power(self, enabled: bool, session: tuple):
    owner = self._shared_bluetooth_owner
    if owner is None:
      return None
    if not enabled and self._session_alive():
      from openpilot.starpilot.bluetooth.owner import BluetoothRejected
      raise BluetoothRejected('Stop Android Auto before turning Bluetooth off', code='projection_active')
    # Same lock order as select_receiver: supervisor first, then the owner releases its lease.
    with self._lock:
      return owner.companion_power(enabled, session)

  def uniden_exchange(self, address, model, session, *, mute=None, auto_mute=False, frequency_rules=None, situation=None):
    from openpilot.starpilot.uniden.transport import exchange
    owner = self._shared_bluetooth_owner
    if owner is None:
      return None
    with owner.lock:
      if owner.phone_lease is None:
        return None
      return exchange(owner, address, model, session, mute=mute, auto_mute=auto_mute, frequency_rules=frequency_rules,
                      situation=situation)

  def companion_bluetooth_action(self, operation: str, address: str, session: tuple):
    owner = self._shared_bluetooth_owner
    if owner is None:
      return None
    if operation == 'forget' and self.config['receiver_address'].upper() == address.upper():
      return self._forget_selected_car(owner, address, session)
    if operation == 'disconnect' and self.config['receiver_address'].upper() == address.upper():
      return self._disconnect_selected_car(owner, address, session)
    if operation != 'connect':
      return self._companion_action(owner, operation, address, session)
    try:
      result = self._companion_action(owner, operation, address, session)
    except Exception as error:
      self.log("adapter_car_connect", tail=address[-2:], outcome="failed", error=str(error)[:120])
      raise
    if result is None:
      self.log("adapter_car_connect", tail=address[-2:], outcome="not_holding_bluetooth")
    return result

  def _companion_action(self, owner, operation: str, address: str, session: tuple):
    # select_receiver takes the supervisor lock before releasing an owner lease.
    # Keep that same order through connection, save and admission pruning so an
    # old adapter's successful action cannot save its car under a new adapter.
    with self._lock, owner.lock:
      lease = owner.phone_lease
      receiver = self.config['receiver_address']
      result = owner.companion_action(operation, address, session)
      if result is None:
        return None
      if (lease is None or owner.phone_lease is not lease or lease.released or lease.session is not None or
          lease.receiver != receiver.upper() or self.config['receiver_address'] != receiver or
          not owner.session_valid(session) or lease.enabled is None or not lease.enabled() or
          lease.selected_receiver is None or lease.selected_receiver().upper() != lease.receiver):
        raise RuntimeError('Android Auto receiver or pairing authorization changed')
      if operation == 'connect':
        device = self._phone().device(address)
        if (device is None or not device['paired'] or not device['connected'] or
            owner.phone_lease is not lease or lease.released or
            not owner.session_valid(session) or not lease.enabled()):
          raise RuntimeError('Selected car connection was not confirmed')
        if not self._save_companion(device):
          self.log("adapter_car_connect", tail=address[-2:], outcome="not_handsfree", services=short_uuids(device))
          return result
        self.log("adapter_car_connect", tail=address[-2:], outcome="saved")
        for previous in list(owner.companion_devices):
          if previous != device['address']:
            owner.companion_devices.pop(previous, None)
      elif self.config.get('companion_address', '').upper() == address.upper():
        self.config.update(companion_address='', companion_name='', companion_learned=False)
        identity_store.save_config(self.config)
      return result

  def _disconnect_selected_car(self, owner, address: str, session: tuple):
    """Disconnect the chosen car and keep auto-connect from reconnecting it until the next drive or a manual Start."""
    from openpilot.starpilot.bluetooth.owner import BluetoothRejected
    lease = owner.phone_lease
    if not owner.session_valid(session):
      raise BluetoothRejected('Galaxy session expired', code='session_expired')
    if lease is not None and not lease.released and lease.session is not None:
      raise BluetoothRejected('Finish Android Auto pairing first', code='busy')
    self.auto.hold()
    self.stop()
    if self._session_alive():
      raise BluetoothRejected('Android Auto is still stopping', code='busy')
    lease = owner.phone_lease
    if lease is None or lease.released:
      return None
    device = lease.phone.device(address)
    if device is not None and device['connected']:
      lease.phone._call(device['path'], 'org.bluez.Device1', 'Disconnect', timeout=12.0)
    return owner.snapshot(session=session)

  def _forget_selected_car(self, owner, address: str, session: tuple):
    """Forget the chosen car even while auto-connect is retrying it: stop the attempt, then delete the pairing."""
    from openpilot.starpilot.bluetooth.owner import BluetoothRejected
    lease = owner.phone_lease
    if not owner.session_valid(session):
      raise BluetoothRejected('Galaxy session expired', code='session_expired')
    if lease is not None and not lease.released and lease.session is not None:
      raise BluetoothRejected('Finish Android Auto pairing first', code='busy')
    tablet = self.config["connection"] in ("headunitpad", "openheadunit")
    self.auto.manual_stop(self._session_alive(), time.monotonic(), TABLET_STOP_HOLD if tablet else None)
    self.stop()
    if self._session_alive():
      raise BluetoothRejected('Android Auto is still stopping', code='busy')
    try:
      result = owner.request('forget', address=address)
    except Exception as error:
      self.log("forget_car_error", error=repr(error)[:300])
      result = self._forgotten_snapshot(owner, address, session, error)
    self.forget_receiver(address)
    return result

  def _forgotten_snapshot(self, owner, address: str, session: tuple, error: Exception):
    """The pairing may already be gone when a later step fails: report success then, else re-raise."""
    from openpilot.starpilot.bluetooth.owner import BluetoothRejected
    try:
      owner._client()._device_path(address)
    except BluetoothRejected:
      return owner.snapshot(session=session)
    except Exception:
      pass
    raise error

  def _hfp_connected(self, address: str) -> None:
    if address.upper() in (self._selected_receiver().upper(), self.config.get("companion_address", "").upper()):
      now = time.monotonic()
      since_page = now - self._paged_at
      self.log("hfp_initiator", initiator="comma" if since_page < COMMA_PAGE_WINDOW else "car", since_page_s=round(since_page, 1))
      if address.upper() == self.config["receiver_address"].upper():
        quiet = now - self._receiver_seen_at
        if self._status.get("state") == "dongle_restart" and quiet >= RESTART_QUIET and not self._restart.is_set():
          self.log("dongle_restart_detected", quiet_s=round(quiet, 1))
          self._restart_how = "restarted"
          self._restart.set()
        self._receiver_seen_at = now
      self._car_seen_at = now
      self._hfp_link.set()

  def _release_phone(self) -> None:
    """Stop looking like a phone; keep only the standby gateway auto-connect needs."""
    bluez = self._bluez
    if bluez is None:
      return
    config = self.config
    standby = config["auto_connect"] and config["connection"] == "wireless" and bool(config["receiver_address"]) \
              and self._projection_enabled()
    if self._pairing_active():
      return
    if self._bluez_factory is not None:
      if standby:
        bluez.restore_class()
      else:
        bluez.release()
      return
    if not standby:
      bluez.release()
    elif getattr(bluez, 'lease', None) is None or bluez.lease.released:
      bluez.acquire()
    else:
      bluez.restore_class()

  def _tls_key(self) -> str:
    connection = self.config["connection"]
    return (self.config["receiver_address"] if connection == "wireless" else connection).upper()

  def _tls_styles_on(self) -> bool:
    return self.config.get("head_unit_experiments") is True

  def _tls_style_for(self, key: str) -> str:
    with self._lock:
      if not self._tls_styles_on():
        return "leaf"
      return self._tls_styles.get(key) or self.config.get("tls_style_cache", {}).get(key, "leaf")

  def _tls_refused(self, key: str, style: str, reason: str, epoch: int) -> None:
    """A car that refused the certificate (or, asked for its own, sent one the root rejects) gets the next style next time."""
    refused = reason in CAR_CERT_ALERTS or (style == "request" and reason == "CERTIFICATE_VERIFY_FAILED")
    if not self._tls_styles_on() or style not in TLS_STYLES or not refused:
      return
    following = next_tls_style(style)
    with self._lock:
      if epoch != self._tls_epoch:
        return
      self._tls_styles[key] = following
      cache = dict(self.config.get("tls_style_cache", {}))
      if cache.pop(key, None) is not None:
        self.config["tls_style_cache"] = cache
        identity_store.save_config(self.config)
    self.log("tls_style_next", style=style, next=following, reason=reason)

  def _remember_tls_style(self, key: str, style: str, epoch: int) -> None:
    if not self._tls_styles_on() or style not in TLS_STYLES:
      return
    with self._lock:
      if epoch != self._tls_epoch:
        return
      self._tls_styles[key] = style
      cache = dict(self.config.get("tls_style_cache", {}))
      if cache.get(key, "leaf") == style:
        return
      if style == "leaf":
        cache.pop(key, None)
      else:
        cache[key] = style
      self.config["tls_style_cache"] = cache
      identity_store.save_config(self.config)
    self.log("tls_style_remembered", style=style)

  def _remember_reply(self, address: str, modern: bool) -> None:
    """Keep the version reply a v4+ head unit started with, so the next session leads with it."""
    with self._lock:
      self._modern_reply[address] = modern
      replies = dict(self.config.get("modern_reply_cache", {}))
      if modern == replies.get(address, False):
        return
      if modern:
        replies[address] = True
      else:
        replies.pop(address, None)
      self.config["modern_reply_cache"] = replies
      identity_store.save_config(self.config)
    self.log("bootstrap_reply_remembered", modern=modern)

  def _remember_channel(self, address: str, channel: int | None) -> None:
    with self._lock:
      cache = dict(self.config["rfcomm_cache"])
      if channel is None:
        if cache.pop(address, None) is None:
          return
      elif cache.get(address) == channel:
        return
      else:
        cache[address] = channel
      self.config["rfcomm_cache"] = cache
      identity_store.save_config(self.config)

  def _lease(self):
    factory = self._lease_factory
    if factory is None:
      from openpilot.starpilot.system.starport.network import NetworkLease
      factory = NetworkLease
    if self.config["dedicated_wifi_interface"]:
      from openpilot.starpilot.system.starport.car_interface import DedicatedLease
      strikes = self._dedicated_strikes.get(self.config["receiver_address"], 0)
      if strikes >= DEDICATED_STRIKES:
        self.log("wifi_dedicated_skipped", strikes=strikes)
      lease = DedicatedLease(self.log, self.config["wifi_interface"], factory, enabled=strikes < DEDICATED_STRIKES)
      lease.prepare()
      return lease
    return factory(self.log, self.config["wifi_interface"])

  def _count_dedicated(self, lease) -> None:
    """A car whose network keeps failing on aa0 but joining on wlan0 stays on wlan0 until the daemon restarts."""
    address = self.config["receiver_address"]
    if getattr(lease, "aa0_joined", False):
      self._dedicated_strikes.pop(address, None)
    elif getattr(lease, "aa0_failed", False):
      self._dedicated_strikes[address] = self._dedicated_strikes.get(address, 0) + 1

  def _unselect_car_audio(self, address: str) -> None:
    if self._bt_client is None:
      return
    try:
      if self._bt_client.status().selected_audio.upper() == address.upper():
        self._bt_client.select_audio("")
        self.log("car_audio_unselected")
    except Exception:
      pass

  def _track(self, sock: socket.socket) -> socket.socket:
    with self._lock:
      self._sockets.add(sock)
    if self._stop.is_set():
      self._close_sockets()
      raise Cancelled()
    return sock

  def _close_sockets(self) -> None:
    with self._lock:
      sockets, self._sockets = self._sockets, set()
    for sock in sockets:
      try:
        sock.shutdown(socket.SHUT_RDWR)
      except OSError:
        pass
      try:
        sock.close()
      except OSError:
        pass

  def _wait(self, seconds: float) -> None:
    if self._stop.wait(seconds):
      raise Cancelled()

  def _car_link_fresh(self) -> bool:
    return time.monotonic() - self._car_seen_at < HFP_FRESH

  def _wait_backoff(self, delay: float, car_can_wake: bool) -> None:
    """Sleep out a retry delay, but retry at once when the car opens hands-free to us.

    That is the car reaching out (at startup, or when the driver taps Android Auto); it hangs
    up again within a second, so waiting out a 30 s backoff would miss it.
    """
    if not car_can_wake:
      self._wait(delay)
      return
    if not self._car_link_fresh():
      self._hfp_link.clear()
    deadline = time.monotonic() + delay
    while (remaining := deadline - time.monotonic()) > 0:
      if self._hfp_link.is_set():
        # One early retry per connection from the car: if that attempt also fails fast,
        # the next backoff must not end at once just because the link is still fresh.
        self._hfp_link.clear()
        self.log("retry_early", reason="car opened hands-free", skipped_s=round(remaining, 1))
        return
      self._wait(min(0.1, remaining))

  def _await_car_first(self) -> None:
    """At ignition the car pages the comma for hands-free on its own. Paging it at the same moment crosses the two
    connections, and the kernel can drop the one that won while the controller keeps it (see StrayLinkError)."""
    if self._car_link_fresh():
      return
    self._hfp_link.clear()
    deadline = time.monotonic() + CAR_FIRST_WAIT
    while (remaining := deadline - time.monotonic()) > 0:
      if self._hfp_link.is_set():
        self.log("car_first_wait", outcome="hfp", waited_s=round(CAR_FIRST_WAIT - remaining, 1))
        return
      self._wait(min(0.1, remaining))
    self.log("car_first_wait", outcome="timeout", waited_s=CAR_FIRST_WAIT)

  def _clear_stray_link(self) -> None:
    address = self.config["receiver_address"]
    try:
      bluez = self._phone()
      device = bluez.device(address)
      if device is not None and device["connected"]:
        self.log("stray_link_skipped", reason="BlueZ reports the car connected")
        return
      bluez.disconnect_stray_link()
    except Exception as error:
      self.log("stray_link_failed", error=str(error))

  # ---------------------------------------------------------------- session

  def _run(self, generation: int, trigger: str = "manual") -> None:
    self.log.open()
    connection = self.config["connection"]
    wireless = connection == "wireless"
    receiver = {"wired": "usb", "headunitpad": "headunitpad", "openheadunit": "openheadunit"}.get(connection, self.config["receiver_name"])
    self._video_seen, self._strategy = False, None
    self._hangups = 0
    self._set(hangups=0, dongle_restart=None, handshake_step="")
    if trigger == "onroad" and wireless:   # a new drive: the ladder's passes are per ignition, and the comma can stay on between drives
      self._ladder.begin_cycle(self.config["receiver_address"])
    from openpilot.starpilot.system.starport.bugsink_transport import device_metadata
    software = device_metadata()
    profile, profile_source = car_profiles.resolve(self.config)
    self.log("session_start", receiver=receiver, generation=generation, trigger=trigger,
             software={key: software.get(key, "unknown") for key in ("repo", "commit", "branch")},
             settings={key: self.config.get(key) for key in REPORTED_SETTINGS},
             # What the owner chose, so a report can tell a built-in unit from a dongle and say which profile applied.
             setup={"type": {"wired": "usb", "headunitpad": "app", "openheadunit": "app"}.get(connection) or self.car_type(),
                    "profile": profile, "profile_source": profile_source},
             identity=identity_store.identity_summary())
    self._flush_reset_note()   # a handshake reset made while nothing was running
    lease = self._lease() if wireless else NoLease()
    attempt = 0
    car_first = trigger == "onroad" and wireless
    try:
      while not self._stop.is_set():
        started = time.monotonic()
        self._run_started = started
        peer_stopped = False
        reach = reachability.OTHER  # set by a failed attempt; a clean end or a car-ended session keeps the standard wait
        self._attempt_frames = 0
        self._set(handshake_step="")
        self.log("attempt_start")
        try:
          if car_first:
            car_first = False
            self._await_car_first()
          self._attempt(lease)
          self.log("session_ended")
        except Cancelled:
          break
        except PeerRequestedStop as error:
          self._set(error="", detail=str(error))
          self.log("session_ended", reason=str(error))
          peer_stopped = True
        except Exception as error:
          if self._stop.is_set():
            break  # I/O torn down by Stop; not a failure to report
          stage = error.stage if isinstance(error, BootstrapError) else self._status["last_stage"]
          message = self._describe_error(stage, error)
          self._set(error=message)
          reach = reachability.classify(stage, type(error).__name__, f"{message} {error}")
          hung_up = wireless and reachability.hung_up_early(stage, type(error).__name__, f"{message} {error}", self._attempt_frames)
          if hung_up:
            self._hangups += 1
            self._set(hangups=self._hangups)
          self.log("attempt_failed", stage=stage, error=message, kind=type(error).__name__, where=_where(error), reach=reach,
                   frames=self._attempt_frames, hung_up=hung_up, hangups=self._hangups)
          if isinstance(error, SharedRadioStall):
            reconnect_notice.write(reconnect_notice.SHARED_RADIO_TEXT)
            self.log.capture_stall()
          if isinstance(error, StrayLinkError):
            self._clear_stray_link()
            car_first = True  # the car pages right back once its link drops; let it, rather than crossing it again
        finally:
          self._close_sockets()
          self._attempt_ended_at = time.monotonic()
          try:
            lease.release(restore=False)
          except Exception as error:
            self.log("wifi_release_failed", error=str(error))
        if self._stop.is_set():
          break
        attempt = 0 if time.monotonic() - started > STABLE_SESSION_SECONDS else attempt + 1
        if wireless and self._hangups >= HANGUP_PROMPT and self._unofficial_dongle():
          try:
            self._await_dongle_restart()
          except Cancelled:
            break
          continue
        delay = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
        delay = reachability.retry_delay(reach, attempt, delay)
        if peer_stopped:
          delay = max(delay, PEER_STOP_RETRY_SECONDS)  # the car ended projection itself; do not bounce straight back
        if connection in ("headunitpad", "openheadunit"):
          delay = TABLET_RETRY_SECONDS
        self._set(state="backoff", attempt=attempt, retry_in=delay, mode=None, handshake_step="")
        try:
          self._wait_backoff(delay, car_can_wake=wireless and not peer_stopped)
        except Cancelled:
          break
    finally:
      self._set(state="stopping", detail="")
      try:
        lease.release(restore=True)
      except Exception as error:
        self.log("wifi_release_failed", error=str(error))
      self._count_dedicated(lease)
      self._wifi_recover_at = 0.0  # if the restore above failed, housekeeping retries it
      try:
        self._release_phone()
      except Exception as error:
        self.log("bluetooth_release_failed", error=str(error))
      self.log("session_stop")
      self.log.close()
      self.log.capture_system()
      self._set(state="idle", detail="", running=False, retry_in=0.0, mode=None, handshake_step="")

  @staticmethod
  def _describe_error(stage: str, error: Exception) -> str:
    if isinstance(error, AuthenticationRejected):
      return "The car rejected the Android Auto identity; it may have expired"
    if isinstance(error, SharedRadioStall):
      return "The car's Wi-Fi stalled while the comma's own Wi-Fi was switching networks; reconnecting"
    text = str(error) or type(error).__name__
    if stage == "authenticating" and any(alert in text for alert in CAR_CERT_ALERTS):
      text += " (the car refused the comma's certificate)"
    elif stage == "authenticating" and "CERTIFICATE_VERIFY_FAILED" in text:
      text += " (the comma could not verify the car's certificate)"
    return f"{STATE_LABELS.get(stage, stage)}: {text}"[:300]

  def _missing_adapter_car(self, bluez, receiver: str) -> str:
    receiver = receiver.upper()
    adapter, refused, at = self._refused_car
    if adapter != receiver or not 0 <= time.monotonic() - at <= REFUSED_CAR_HINT_S:
      refused = ""
    devices = bluez.devices()
    paired = [item for item in devices if item.get("paired") and item["address"] != receiver]
    connected = any(item["address"] == receiver and item["connected"] for item in devices)
    cars = []
    for item in paired:
      services = short_uuids(item)
      cars.append({"tail": item["address"][-2:], "handsfree": "111e" in services, "connected": item["connected"], "services": services})
    note = {"paired": cars, "refused_tail": refused[-2:], "adapter_connected": connected}
    if note != self._adapter_car_note:
      self._adapter_car_note = note
      self.log("adapter_car_missing", **note)
    car = next((item for item in paired if item["address"] == refused), None)
    if car is not None:
      return f"Pair your car too: {car['name']} tried to connect, so tap Pair car in StarPort setup and choose it"
    return 'Pair your car too: this adapter needs the car paired with the comma. Tap Pair car in StarPort setup'

  def _attempt(self, lease) -> None:
    if self.config["connection"] == "wired":
      self._attempt_usb()
      return
    if self.config["connection"] in ("headunitpad", "openheadunit"):
      self._attempt_headunitpad()
      return
    config = self.config
    address = config["receiver_address"]
    ident = identity_store.load_identity()
    self._strategy = None

    self._stage("connecting_bluetooth", config["receiver_name"])
    bluez = self._phone()
    bluez.acquire()
    if config.get("phone_class", True):
      bluez.set_phone_class()  # a lease held since standby may have restored it after the last handshake
    device = bluez.device(address)
    if device is None or not device["paired"]:
      raise RuntimeError("The car is not paired with this comma; pair it in Bluetooth settings")
    companion = config.get('companion_address', '')
    car_linked = False
    if companion:
      if self._shared_bluetooth_owner is None:
        raise RuntimeError('Shared Bluetooth owner required for the selected car')
      try:
        self._shared_bluetooth_owner.prepare_companion(companion, lambda: self.config.get('companion_address', ''), connect=True)
        car_linked = True
      except Exception as error:
        if not config.get('companion_learned'):
          raise
        self.log('learned_car_unavailable', error=str(error)[:120])  # learned, never chosen: the adapter still goes ahead
      self._check_cancel()
      if car_linked:
        self.log('companion_car_connected', address=companion)
    if not car_linked and device.get('starport') and HANDSFREE_UUID not in device.get('uuids', []):
      if car_profiles.tuning(config)["own_handsfree"]:
        raise RuntimeError('Waiting for the adapter to finish starting up')
      raise RuntimeError(self._missing_adapter_car(bluez, address))
    if delay := car_profiles.tuning(config)["connect_delay_s"]:
      self.log("car_profile_connect_delay", seconds=delay)
      self._wait(delay)
    self._paged_at = time.monotonic()
    bluez.connect_device(address)
    self._wait(1.0)

    channel = int(config.get("rfcomm_channel") or 0)
    source = "config"
    if not channel:
      channel, source = config["rfcomm_cache"].get(address, 0), "cache"
    self._stage("discovering")
    if not channel:
      channel, source = self._discover_channel(address), "sdp"
    self.log("rfcomm_channel", channel=channel, source=source)

    boot = None
    adapter = self.car_type() == "adapter"
    unofficial = self._unofficial_dongle()
    # The ladder decides how to answer this car: what worked before, else the first rung (today's behavior), moving on
    # only when a car that answered the handshake keeps refusing it before any video.
    with self._lock:
      base_modern = self._modern_reply.get(address, config.get("modern_reply_cache", {}).get(address, False))
      strategy = self._strategy = self._ladder.strategy(address, base_modern, unofficial)
      learned = self._ladder.snapshot(address, adapter, unofficial)["learned"]
      tries = self._ladder.tried(address, strategy.rung)
    self.log("ladder_strategy", rung=strategy.rung, label=strategy.label, learned=learned, modern_reply=strategy.modern_reply,
             channel_type=strategy.channel_type, patience=strategy.patience, experiments=strategy.experiments,
             phone_identity=strategy.phone_identity, tries=tries)
    try:
      self._stage("rfcomm", f"channel {channel}")
      rfcomm = self._connect_rfcomm(address, channel)
      boot = WirelessBootstrap(rfcomm, self._bootstrap_log, device_serial=config["device_name"],
                               version_status=int(config.get("version_status", 0)),
                               experiment=self._bootstrap_experiment(strategy),
                               modern_reply=strategy.modern_reply, channel_override=strategy.channel_type,
                               phone_identity=strategy.phone_identity,
                               phone_address=self._adapter_address() if strategy.phone_identity else "",
                               # a car that once took 70 s to be ready gets more than the standard wait for the Wi-Fi handshake
                               patience=max(strategy.patience, self._ladder.ready_patience(address, 20.0)))
      self._set(state="wifi_start")
      tuning = car_profiles.tuning(config)
      join_options = {"dhcp_patience": tuning["dhcp_patience_s"], "endpoint_ip": lambda: boot.endpoint_ip,
                      "static_first": tuning["static_ip"]} if tuning["dhcp_patience_s"] or tuning["static_ip"] else {}
      result = boot.run(lambda credentials: lease.acquire(credentials, cancelled=boot.join_is_cancelled, **join_options), cancelled=self._stop.is_set)
    except Exception as error:
      if _stray_link(error):
        raise StrayLinkError(f"Bluetooth link to the car is stuck: {error}") from error  # says nothing about the cached channel
      # Only a silent or refusing car after the version exchange, or one that hangs up on our reply, counts against the handshake.
      stopped = self._stop.is_set()
      ladder_failure = (boot is not None and boot.version_major > 0 and isinstance(error, BootstrapTimeout)
                        and error.stage in ("wifi_start", "wifi_info")
                        and not (error.stage == "wifi_start" and boot.only_not_ready()) and not stopped)
      rejected = boot is not None and not stopped and boot.hung_up_on_reply(error)
      reason = "" if stopped else self._ladder_reason(error, boot, rejected)
      with self._lock:
        current = self._strategy is strategy
        if reason and current:
          self._ladder.note(address, strategy.rung, reason)
        outcome = self._ladder.failed(address, strategy, ladder_failure=ladder_failure and current, rejected=rejected and current,
                                      video_seen=self._video_seen, version_major=boot.version_major if boot is not None else 0,
                                      adapter=adapter, unofficial=unofficial)
        if outcome:
          self.log("ladder_failed", outcome=outcome, rung=strategy.rung, next=self._ladder.strategy(address, base_modern, unofficial).rung,
                   version_major=boot.version_major if boot is not None else 0, reason="rejected_reply" if rejected else "timeout", why=reason)
        elif boot is not None and isinstance(error, BootstrapTimeout) and error.stage == "wifi_start" and boot.only_not_ready():
          self.log("ladder_not_ready", rung=strategy.rung, refusals=len(boot.refusals))
      if source == "cache" and not self._stop.is_set() and drops_cached_channel(self._status["last_stage"], error):
        self._remember_channel(address, None)  # the car never answered there; ask it over SDP next time
        self.log("rfcomm_cache_dropped", channel=channel)
      raise
    if source == "sdp":
      self._remember_channel(address, channel)
    self._set(head_unit=result.head_unit)
    self._remember_fingerprint(result.head_unit)
    bluez.restore_class()  # the car has accepted the comma; stop looking like a phone to everything else
    keepalive_stop = threading.Event()
    threading.Thread(target=boot.keepalive, args=(keepalive_stop,), name="aa_rfcomm_keepalive", daemon=True).start()
    try:
      self._project(result, lease, ident)
    finally:
      keepalive_stop.set()
      with self._lock:
        if (self._strategy is strategy and boot.version_major >= MODERN_MAJOR and
            self._ladder.snapshot(address, adapter, unofficial)["learned"]):
          self._remember_reply(address, boot.modern_reply)

  def _connect_rfcomm(self, address: str, channel: int):
    from openpilot.starpilot.system.starport import bt_sockets
    ended = self._attempt_ended_at
    since_end = round(time.monotonic() - ended, 1) if ended is not None else None
    waited = 0.0
    for tries, delay in enumerate(RFCOMM_BUSY_WAITS, 1):
      try:
        sock = self._track(bt_sockets.connect_rfcomm(address, channel))
      except OSError as error:
        if error.errno != errno.EBUSY:
          raise
        self.log("rfcomm_busy_retry", channel=channel, wait_s=delay, since_last_attempt_s=since_end)
        self._wait(delay)
        waited += delay
        continue
      if tries > 1:
        self.log("rfcomm_busy_cleared", channel=channel, tries=tries, waited_s=waited, since_last_attempt_s=since_end)
      return sock
    try:
      sock = self._track(bt_sockets.connect_rfcomm(address, channel))
    except OSError as error:
      if error.errno == errno.EBUSY:
        self.log("rfcomm_busy_gave_up", channel=channel, waited_s=waited, since_last_attempt_s=since_end)
      raise
    self.log("rfcomm_busy_cleared", channel=channel, tries=len(RFCOMM_BUSY_WAITS) + 1, waited_s=waited, since_last_attempt_s=since_end)
    return sock

  def _discover_channel(self, address: str) -> int:
    from openpilot.starpilot.system.starport import bt_sockets, sdp
    last_error: Exception | None = None
    for settle in SDP_SETTLE:
      self._check_cancel()
      try:
        with self._track(bt_sockets.connect_l2cap(address, sdp.SDP_PSM)) as sdp_sock:
          self._wait(settle)
          return sdp.query_channel(sdp_sock)
      except (OSError, sdp.SdpError) as error:
        if _stray_link(error):
          raise StrayLinkError(f"Bluetooth link to the car is stuck: {error}") from error  # retrying cannot clear it
        last_error = error
        raw = error.raw if isinstance(error, sdp.SdpError) else b""
        self.log("sdp_retry", error=str(error), settle=settle, **({"record_hex": raw.hex()[:400]} if raw else {}))
        self._wait(0.35)
    raise RuntimeError(f"Could not find the car's Android Auto service: {last_error}")

  def _attempt_usb(self) -> None:
    """Wired: wait for the car's accessory handshake on USB (or skip it), then project over the cable."""
    if reason := wired_blocker():
      raise RuntimeError(reason)
    from openpilot.starpilot.system.starport import usb_accessory as usb
    ident = identity_store.load_identity()
    mode = self.config["usb_mode"]
    gadget = usb.AccessoryGadget(self.log)
    listener = usb.UeventListener()
    bridge = None
    failed = False
    try:
      direct = mode == "direct"
      gadget.prepare(direct=direct, phone=bool(self.config.get("usb_phone")))
      self._stage("waiting_for_usb")
      if direct:
        self._await_usb_configured(listener, None, gadget.connection_state)
      else:
        direct = self._await_accessory_start(listener, fallback=mode == "auto", state_reader=gadget.connection_state)
        gadget.switch_to_accessory()
        if not self._await_usb_configured(listener, USB_CONFIGURE_WAIT, gadget.connection_state):
          raise RuntimeError("The car did not finish USB setup. Use its Android Auto data port and a data-capable cable")
      method = "direct" if direct else "handshake"
      self._stage("usb_accessory", method)
      bridge = usb.AccessoryBridge(log=self.log)
      self.log("usb_accessory_ready", method=method, strings=getattr(bridge, "strings", {}))
      self._project(None, UsbLease(bridge), ident, connect=lambda: self._track(bridge.socket))
    except BaseException:
      failed = True
      raise
    finally:
      try:
        self._release_usb(gadget, bridge, listener, failed)
      finally:
        self._end_wired_handsfree()

  def _end_wired_handsfree(self) -> None:
    if not self._wired_car:
      return
    self._wired_car = ""
    try:
      self._release_phone()
    except Exception as error:
      self.log("wired_handsfree_release_failed", kind=type(error).__name__, error=str(error)[:120])

  def _wired_handsfree(self, car_address: str) -> str:
    """Some cars give the screen only to a phone on hands-free. Returns this comma's address once linked, else ""."""
    address = car_address.upper()
    started = time.monotonic()
    try:
      bluez = self._phone()
      ready, device = bluez.snapshot(address)
      if not (ready and device and device["paired"]):
        # last octet only: shows whether the car's Android Auto address differs from the one it paired with
        paired = [item["address"][-2:] for item in bluez.devices() if item.get("paired")] if ready else []
        self.log("wired_handsfree", outcome="not_paired" if ready else "bluetooth_off", car_tail=address[-2:], paired_tails=paired)
        return ""
      self._wired_car = address
      self._hfp_link.clear()
      bluez.acquire()
      if self.config.get("phone_class", True):
        bluez.set_phone_class()
      try:
        bluez.connect_handsfree(address)
      except RuntimeError as error:
        self.log("wired_handsfree_connect_warning", error=str(error)[:120])
      linked = self._hfp_link.wait(WIRED_HFP_WAIT)
      if linked:
        time.sleep(WIRED_HFP_SETTLE)
      connected = bool((bluez.snapshot(address)[1] or {}).get("connected"))
      self.log("wired_handsfree", outcome="linked" if linked else "no_link", waited_s=round(time.monotonic() - started, 1),
               car_connected=connected)
      phone = self._adapter_address() if linked else ""
      if not phone:
        self._end_wired_handsfree()
      return phone
    except Exception as error:
      self.log("wired_handsfree", outcome="failed", kind=type(error).__name__, error=str(error)[:120])
      self._end_wired_handsfree()
      return ""

  def _attempt_headunitpad(self) -> None:
    """HeadunitPad or Open Headunit: the tablet, on the Galaxy hotspot or the same LAN, finds this port and connects like a head unit."""
    ident = identity_store.load_identity()
    headunitpad = self.config["connection"] == "headunitpad"
    port = int(self.config["headunitpad_port"])
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    self._track(listener)
    try:
      listener.bind(("", port))
    except OSError as error:
      raise RuntimeError(f"Cannot listen on port {port} ({error})") from error
    listener.listen(1)
    listener.settimeout(1.0)
    self._stage("waiting_for_ipad" if headunitpad else "waiting_for_tablet", f"port {port}")
    sock = self._accept_headunitpad(listener)
    listener.close()
    self._project(None, NoLease(), ident, connect=lambda: sock, fragment_acks=headunitpad)

  def _accept_headunitpad(self, listener: socket.socket) -> socket.socket:
    while True:
      self._check_cancel()
      try:
        sock, (address, _) = listener.accept()
      except TimeoutError:
        continue
      if not ipaddress.ip_address(address).is_private:
        self.log("headunitpad_rejected", address=address)
        sock.close()
        continue
      sock.settimeout(None)
      sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
      self.log("headunitpad_connected", address=address)
      return self._track(sock)

  def _release_usb(self, gadget, bridge, listener, failed: bool) -> None:
    """Undo a wired attempt, running every step even when one fails.

    Closing an fd in another thread does not cancel a Linux blocking read, so the gadget
    detaches first and the bridge workers are joined before the fd can be reused. A cleanup
    error is logged, and raised only when the attempt itself ended cleanly: it must never
    replace the real reason (a car-requested stop keeps its longer retry delay).
    """
    errors = []
    steps = [("detach", gadget.detach), ("bridge", bridge.close if bridge is not None else None),
             ("listener", listener.close), ("restore", gadget.restore)]
    for name, step in steps:
      if step is None:
        continue
      try:
        step()
      except Exception as error:
        errors.append(error)
        self.log("usb_cleanup_failed", step=name, error=str(error))
    if errors and not failed:
      raise errors[0]

  def recover_wifi(self, now: float | None = None) -> None:
    """Turn wlan0 autoconnect back on and rejoin a network a session stopped. Retried while idle until done."""
    now = time.monotonic() if now is None else now
    if now < self._wifi_recover_at or self._session_alive():
      return
    from openpilot.starpilot.system.starport import network
    try:
      done = network.recover_autoconnect(self.log) and network.rejoin_interrupted(self.log)
    except Exception as error:
      self.log("wifi_autoconnect_recover_failed", error=str(error))
      done = False
    self._wifi_recover_at = float("inf") if done else now + WIFI_RECOVER_RETRY_S

  def recover_usb(self) -> None:
    """At startup: undo a wired session a crash interrupted, so the car stops seeing a dead accessory
    and ADB comes back if it is on. Nothing happens unless our gadget was left holding the USB port."""
    try:
      from openpilot.starpilot.system.starport import usb_accessory as usb
      usb.AccessoryGadget(self.log).recover()
    except Exception as error:
      self.log("usb_recover_failed", error=str(error))

  def _usb_event(self, listener) -> dict | None:
    self._check_cancel()
    event = listener.next(0.5)
    if event is not None and "USB_STATE" in event:
      self.log("usb_state", state=event["USB_STATE"])
    return event

  def _await_accessory_start(self, listener, fallback: bool, state_reader=lambda: "") -> bool:
    """Wait for the car's AOA START; True when it never came and the comma should present as an accessory itself.

    The wait starts when the car first connects, not when it configures the comma: a head unit
    that reads the descriptors of a device it does not recognize may never configure it at all.
    """
    connected_at = None
    while True:
      event = self._usb_event(listener)
      if event is not None:
        if event.get("ACCESSORY") == "START":
          return False
        state = event.get("USB_STATE")
        if state in ("CONNECTED", "CONFIGURED"):
          connected_at = connected_at or time.monotonic()
        elif state == "DISCONNECTED":
          connected_at = None
      state = state_reader()
      if state in ("CONNECTED", "CONFIGURED") and connected_at is None:
        connected_at = time.monotonic()
      elif state == "DISCONNECTED":
        connected_at = None
      if fallback and connected_at is not None and time.monotonic() - connected_at >= USB_HANDSHAKE_WAIT:
        # Some head units only send the handshake to devices they recognize as phones.
        self.log("usb_no_accessory_start", waited=USB_HANDSHAKE_WAIT)
        return True

  def _await_usb_configured(self, listener, timeout: float | None, state_reader=lambda: "") -> bool:
    """Wait until the car has configured the accessory, so reads do not fail on a link that is not up yet."""
    started = time.monotonic()
    while timeout is None or time.monotonic() - started < timeout:
      self._check_cancel()
      if state_reader() == "CONFIGURED":
        return True  # kernels may coalesce or omit the android_usb state uevent
      event = self._usb_event(listener)
      if event is not None and event.get("USB_STATE") == "CONFIGURED" and state_reader() in ("", "CONFIGURED"):
        return True
    self.log("usb_configure_timeout", waited=timeout)
    return False

  def _bootstrap_log(self, name: str, **values) -> None:
    self.log(name, **values)
    if name == "bootstrap_rx":
      self._attempt_frames += 1
    elif name == "bootstrap_credentials":
      self._hangups = 0
      self._set(hangups=0)
    if name == "bootstrap_tx" and values.get("message") == NAMES[2]:
      self._set(state="wifi_info", last_stage="wifi_info")
    elif name == "wifi_joining":
      self._set(state="joining_wifi", last_stage="joining_wifi", detail=str(values.get("ssid", "")))
    if step := self._handshake_step(name, values):
      self._set(handshake_step=step)

  def _receiver_word(self) -> str:
    return "The adapter" if self.car_type() == "adapter" else "The car"

  def _handshake_step(self, name: str, values: dict) -> str:
    """A bootstrap event in words for the setup screen, or ""."""
    who = self._receiver_word()
    message = values.get("message")
    if name == "bootstrap_version":
      return f"{who} said hello (protocol {values.get('major')}.{values.get('minor')}); answering it"
    if name == "bootstrap_tx" and message == NAMES[5]:
      return f"Answered; waiting for {who.lower()}'s address"
    if name == "bootstrap_initial_kick":
      return f"{who} has not said hello; asking it to start"
    if name == "bootstrap_start_refused":
      return f"{who} says it is not ready yet"
    if name == "bootstrap_tx" and message == NAMES[2]:
      return "Asking for its Wi-Fi name and password"
    if name == "bootstrap_credentials":
      return f"Got the Wi-Fi details for {values.get('ssid') or 'its network'}"
    if name == "wifi_joining":
      return f"Joining {values.get('ssid') or 'its Wi-Fi'}"
    if name == "wifi_joined":
      return "Joined its Wi-Fi"
    return ""

  def _ladder_reason(self, error: BaseException, boot, rejected: bool) -> str:
    """Why an attempt with a rung ended, in words."""
    who = self._receiver_word()
    stage = getattr(error, "stage", self._status.get("last_stage", ""))
    if rejected:
      return f"{who} hung up right after our reply"
    if reachability.hung_up_early(stage, type(error).__name__, str(error), self._attempt_frames):
      return f"{who} hung up before sending anything"
    if isinstance(error, BootstrapTimeout):
      if stage == "wifi_info":
        return f"{who} never sent its Wi-Fi name and password"
      if boot is not None and boot.only_not_ready():
        return f"{who} kept saying it was not ready"
      if boot is not None and boot.version_major > 0:
        return f"{who} said hello but never sent its address"
      return f"{who} never said hello"
    reach = reachability.classify(stage, type(error).__name__, str(error))
    if reach == reachability.ASLEEP:
      return f"{who} did not answer over Bluetooth"
    if reach == reachability.NOT_READY and self._attempt_frames:
      return f"{who} hung up partway through the handshake"
    return (str(error) or type(error).__name__)[:160]

  def _connect_tcp(self, result, lease) -> socket.socket:
    self._stage("connecting_tcp", f"{result.endpoint.ip}:{result.endpoint.port}")
    last_error: Exception | None = None
    patient_until = time.monotonic() + PATIENT_TCP_SECONDS if self.config["patient_tcp"] else 0.0
    attempt = 0
    advertised = result.endpoint.port
    # Some dongles advertise one port but listen on the standard one
    ports = list(dict.fromkeys((advertised, STANDARD_AA_PORT)))
    while True:
      self._check_cancel()
      try:
        sock = _open_projection(result.endpoint.ip, ports, advertised, lease.local_ip, self.log)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return self._track(sock)
      except OSError as error:
        last_error = error
        kind = _tcp_failure_kind(error)
        self.log("tcp_retry", attempt=attempt + 1, error=str(error), kind=kind)
        self._wait(min(1.0 + attempt * 0.5, 3.5))
        attempt += 1
        if attempt >= TCP_ATTEMPTS and not (kind == "refused" and time.monotonic() < patient_until):
          break
    raise RuntimeError(f"Car did not accept the projection connection: {last_error}")

  def _unofficial_dongle(self) -> bool:
    return self.car_type() == "adapter" and car_profiles.resolve(self.config)[0] == "unofficial"

  def _adapter_address(self) -> str:
    """This comma's Bluetooth address for the head unit's pairing request; empty when BlueZ is not up."""
    try:
      return str(self._bluez.adapter()[1].get("Address", "")).upper() if self._bluez is not None else ""
    except Exception as error:  # DBus errors vary; the pairing request is optional
      # Never silent: a missing adapter() once left every wireless session without the request (no address, no picture).
      self.log("adapter_address_unavailable", kind=type(error).__name__, error=str(error)[:120])
      return ""

  def _save_adapter_syslog(self, result, lease, done: threading.Event | None = None) -> None:
    """With the AAWireless profile: copy the adapter's syslog every so often while connected (done given), or once now."""
    try:
      endpoint = getattr(result, "endpoint", None)
      if endpoint is None or self._stop.is_set() or self.car_type() != "adapter" or car_profiles.resolve(self.config)[0] != "aawireless":
        return
      host, local_ip = str(endpoint.ip), getattr(lease, "local_ip", "") or ""
      if done is not None:
        self._adapter_syslog.watch(host, local_ip, done)
      else:
        self._adapter_syslog.fetch(host, local_ip, force=True)
    except Exception as error:  # diagnostics only; never block cleanup
      self.log("adapter_syslog", ok=False, error=str(error)[:160], kind=type(error).__name__)

  def _project(self, result, lease, ident, connect=None, fragment_acks: bool = False) -> None:
    config = self.config
    sock = connect() if connect is not None else self._connect_tcp(result, lease)
    ca = ident.root if config.get("verify_head_unit", False) else None
    version_wait = VERSION_WAIT_SECONDS if self.car_type() == "adapter" else None
    tls_key, tls_epoch = self._tls_key(), self._tls_epoch
    session = ProjectionSession(sock, ident.cert, ident.key, self.log, ca, version_wait=version_wait, root=ident.root,
                                tls_style=self._tls_style_for(tls_key))
    session.fragment_acks = fragment_acks
    tuning = car_profiles.tuning(config)
    session.max_window = tuning["max_window"]
    session.phone_frames = tuning["phone_frames"]
    session.phone_focus = tuning["phone_focus"]
    session.allow_hevc = bool(config["allow_hevc"])
    session.keyframe_test = bool(config["keyframe_test"])
    session.tall_hevc = bool(config["tall_hevc"])
    session.unacked_video = bool(config["unacked_video"])
    if tuning["ack_timeout_s"] and self._unofficial_dongle():
      session.ack_timeout = tuning["ack_timeout_s"]
    if tuning["phone_services"]:
      session.phone_services = True
      session.phone_address = self._adapter_address()
    self._stage("authenticating")
    try:
      session.authenticate()
    except ssl.SSLError as error:
      self._tls_refused(tls_key, session.tls_style, error.reason or "", tls_epoch)
      raise
    self._remember_tls_style(tls_key, session.tls_style, tls_epoch)
    self._stage("negotiating")
    self._fix_context = None
    receiver = config["receiver_address"]
    session.on_discovered = self._choose_fixes
    session.own_address = self._adapter_address
    if config["connection"] == "wired" and config["wired_handsfree"]:
      session.connect_handsfree = self._wired_handsfree
    session.touch_units = dict(config.get("touch_units_cache", {}))
    session.on_touch_units = self._remember_touch_units
    mode = session.start(config["device_name"], "comma.ai")
    self._set(mode=mode.as_dict(), error="")
    self.log("projection_ready", mode=mode.as_dict(), head_unit_subject=session.head_unit_subject)
    try:
      from openpilot.starpilot.system.starport.display_profile import record_screen
      record_screen(mode.as_dict())
    except (OSError, ValueError, TypeError, KeyError) as error:
      self.log("screen_profile_error", error=str(error))

    from openpilot.starpilot.system.starport.hw_encoder import create_encoder, create_hevc_encoder
    # ANDROID AUTO VIDEO PERFORMANCE GUARDRAIL: Encoder cadence and pipeline flags are tuned together for Android Auto video.
    # Altering this can degrade video smoothness or introduce lag on Android Auto.
    # Do not change it autonomously; require an explicit user request specifically for this video optimization.
    software_fps = min(SOFTWARE_FPS, config["fps"]) if config["fps"] else SOFTWARE_FPS
    margin_height = mode.margin_height if mode.content_top in (None, mode.margin_height // 2) else 0
    if mode.codec == CODEC_H265:  # only a car with no H.264 mode, and only with Allow H.265 video on
      encoder, fps = create_hevc_encoder(mode.width, mode.height, bitrate_kbps=config["bitrate_kbps"], margin_height=margin_height,
                                         log=self.log, rate_control=config["rate_control"])
    else:
      encoder, fps = create_encoder(mode.width, mode.height, preference=encoder_preference(config["encoder"]),
                                    bitrate_kbps=config["bitrate_kbps"], margin_height=margin_height,
                                    software_fps=software_fps, log=self.log,
                                    rate_control=config["rate_control"])
    fps = min(fps, mode.fps, config["fps"] or fps)
    interval = 1.0 / fps
    flags = (FLAG_NV12 if config["gpu_nv12"] and getattr(encoder, "supports_nv12", False) else 0) | \
            (FLAG_ASYNC_READBACK if config["async_readback"] else 0)
    request = FrameRequest(mode.width, mode.height, mode.margin_width, mode.margin_height, int(interval * 1e6), flags,
                           mode.content_left, mode.content_top)
    self.log("frame_pipeline", nv12=bool(flags & FLAG_NV12), async_readback=bool(flags & FLAG_ASYNC_READBACK),
             target_fps=fps, encoder=getattr(encoder, "backend", "libx264"))
    view = config["view"]
    if view == "car" and not self._synthetic and self._renderer_command is None and not renderer_available():
      view = "unavailable"
    source = ViewSource(view, request, self.log, synthetic=self._synthetic,
                        mirror_path=self._frame_path or DEFAULT_FRAME_PATH, car_path=self._car_frame_path,
                        touch_path=self._touch_path, control_path=self._control_path, renderer_command=self._renderer_command,
                        renderer_log=identity_store.LOG_DIR / "car_ui.log")
    self._set(view=source.label, encoder=getattr(encoder, "backend", "libx264"), target_fps=fps)
    watch = LinkWatch(lease, self.log).start()
    radio = watch_shared_radio(session, lease, self.log)
    try:
      from openpilot.starpilot.system.starport.media_audio import MediaAudio, music_control
      from openpilot.starpilot.system.starport.media_status import MediaStatus
      session.media_control = music_control
      session.audio = MediaAudio.create(session, self.log)
      if session.audio is not None:
        session.audio.track_info = MediaStatus.create(session, self.log)
    except Exception as error:  # music is optional; projection must never depend on it
      self.log("media_audio_unavailable", error=str(error))
    try:
      from openpilot.starpilot.system.starport.nav_status import NavStatus
      session.nav = NavStatus.create(session, self.log)
    except Exception as error:  # turn-by-turn is optional; projection must never depend on it
      self.log("nav_status_unavailable", error=str(error))
    car_ended = False
    syslog_done = threading.Event()
    self._save_adapter_syslog(result, lease, syslog_done)
    try:
      self._stream(session, encoder, source, watch, interval)
    except PeerRequestedStop:
      car_ended = True
      raise
    finally:
      syslog_done.set()
      self._note_streamed(session)
      try:
        self._learn_adapter_car(session, receiver)
      except Exception as error:
        self.log("adapter_car_learn_failed", kind=type(error).__name__)
      self._record_fix_outcome(session, car_ended)
      if session.audio is not None:
        session.audio.close()
      nav = getattr(session, "nav", None)
      if nav is not None:
        nav.close()
      watch.stop()
      if radio is not None:
        radio.stop()
      source.close()
      encoder.close()
      self._save_adapter_syslog(result, lease)
      if self._stop.is_set():
        try:
          session.shutdown()
        except Exception:
          pass

  def _bootstrap_experiment(self, strategy) -> str:
    """The Wi-Fi setup experiment for this attempt: today's choice, plus a phone-style ping when its toggle is on."""
    base = "all" if car_profiles.tuning(self.config)["bootstrap_experiments"] or strategy.experiments else ""
    extra = head_unit_fixes.bootstrap_experiment(self.config)
    if not extra:
      return base
    return "all_with_ping" if base == "all" and extra == "phone_ping" else extra

  def _choose_fixes(self, head_unit: dict) -> tuple[str, ...]:
    """Called once the car has described itself: the extra channels this car gets this session, or none."""
    config = self.config
    labels = head_unit_fixes.head_unit_labels(head_unit)
    transport = {"wired": head_unit_fixes.WIRED, "wireless": head_unit_fixes.WIRELESS}.get(config["connection"], "app")
    key = (quirk_state.QuirkState.key_for(config["receiver_address"]) if transport == head_unit_fixes.WIRELESS
           else quirk_state.QuirkState.wired_key(labels))
    profile = car_profiles.resolve(config)[0]
    car_type = self.car_type()
    if head_unit_fixes.eligible(car_type, profile):
      for rule in head_unit_fixes.RULES:
        if head_unit_fixes.near_miss(rule, labels):
          self.log("head_unit_rule_near_miss", rule=rule.id, build=labels.get("head_unit_software_version", ""))
    with self._lock:
      selection = head_unit_fixes.select(config, labels, transport, self._quirks, key, car_type=car_type, profile=profile)
    self._fix_context = {"labels": labels, "key": key, "selection": selection}
    if selection is None:
      return ()
    self.log("fix_applied", rule=selection.rule.id, level=selection.level, actions=list(selection.actions))
    return selection.actions

  def _record_fix_outcome(self, session: ProjectionSession, car_ended: bool) -> None:
    """Fold this session into the car's record so a fix that doesn't help steps up or turns itself off."""
    context, self._fix_context = self._fix_context, None
    if not context or not context["key"]:
      return
    selection = context["selection"]
    confirmed = session.video_confirmed
    outcome = quirk_state.SessionOutcome(
      video_seen=confirmed, streamed_s=time.monotonic() - session.video_confirmed_at if confirmed else 0.0,
      first_frame_s=session.video_confirmed_at - self._run_started if confirmed else None, ended_by_car=car_ended,
      user_stopped=self._stop.is_set(), hangup=not confirmed and not car_ended,
      waiting_for_driver=session.focus_requested_at is not None and session.focus_granted_at is None)
    try:
      with self._lock:
        verdict = self._quirks.record(context["key"], context["labels"], outcome, rule_id=selection.rule.id if selection else "",
                                      ladder_len=len(selection.rule.ladder) if selection else 0,
                                      trial_generation=selection.generation if selection else None, now=datetime.now(UTC).timestamp())
        after = self._quirks.trial(context["key"], selection.rule.id) if selection else None
        self._quirks.save()
      if selection:
        self.log("fix_outcome", rule=selection.rule.id, level=selection.level, verdict=verdict, streamed_s=round(outcome.streamed_s, 1),
                 state=after["state"] if after else "", reason=after.get("reason", "") if after else "")
    except OSError as error:
      self.log("fix_outcome_error", error=str(error)[:120])

  def _note_streamed(self, session: ProjectionSession) -> None:
    """Video was acknowledged: later failures in this session say nothing about the handshake. A session that streamed for
    a minute without a handshake failure makes the strategy it ran with the one this car starts with next time."""
    if not session.video_confirmed:
      return
    self._video_seen = True
    streamed = time.monotonic() - session.video_confirmed_at
    with self._lock:
      strategy, address = self._strategy, self.config["receiver_address"]
      if strategy is None or not address or streamed < setup_ladder.CLEAN_SECONDS:
        return
      self._ladder.worked(address, strategy, t_ready_s=session.video_confirmed_at - self._run_started)
      self.log("ladder_worked", rung=strategy.rung, streamed_s=round(streamed, 1),
               t_ready_s=round(session.video_confirmed_at - self._run_started, 1))

  # ANDROID AUTO VIDEO PERFORMANCE GUARDRAIL: The bounded ACK/input drain and conditional waits keep video and touches responsive.
  # Altering this can degrade video smoothness or introduce lag on Android Auto.
  # Do not change it autonomously; require an explicit user request specifically for this video optimization.
  def _stream(self, session: ProjectionSession, encoder, source: ViewSource, watch: LinkWatch, interval: float) -> None:
    started = time.monotonic()
    last_fresh = time.monotonic()
    last_unavailable = 0.0
    touch_setup_sent = 0.0
    self._touch_reset = False
    next_check = 0.0
    ages: deque[float] = deque(maxlen=120)
    sent_times: deque[float] = deque(maxlen=200)
    unavailable: dict[str, bytes] = {}
    recoveries: list[float] = []  # when the hardware encoder was reopened, this session
    encode_peak = 0.0
    sizes = {"bytes": 0, "frames": 0, "max": 0, "keyframe": 0}  # encoded sizes over each logged 30 s window
    last_frame = None
    wait_for_frame = False
    audio = getattr(session, "audio", None)
    nav = getattr(session, "nav", None)
    self._stage("streaming")
    while not self._stop.is_set():
      pass_started = time.monotonic()
      # Wait only when there was no frame or the receiver's window is full.
      # select wakes immediately for touches/ACKs; sleeping after every encode
      # used to add dead time even when the next frame was already available.
      timeout = min(interval / 4, 0.01) if wait_for_frame else 0.0
      handled = session.pump(timeout if session.can_send() else 0.05)
      # Bound the drain so a burst of input cannot starve video, but do not
      # make each queued touch or ACK wait for another encode/poll cycle.
      for _ in range(15):
        if not handled:
          break
        handled = session.pump(0.0)
      session.check_progress()
      if audio is not None:
        try:
          audio.service()  # non-blocking: drains the Spotify pipe and sends within the car's audio credit
        except (OSError, TimeoutError):
          raise  # the link itself failed; video would fail the same way
        except Exception as error:
          self.log("media_audio_failed", error=f"{type(error).__name__}: {error}")
          audio.close()
          audio = session.audio = None
      if nav is not None:
        try:
          nav.service()  # non-blocking: compares the route's next turn and sends at most a few small messages
        except (OSError, TimeoutError):
          raise
        except Exception as error:
          self.log("nav_status_failed", error=f"{type(error).__name__}: {error}")
          nav.close()
          nav = session.nav = None
      mode = session.mode
      if session.layout_changed and mode is not None:
        session.layout_changed = False
        source.reconfigure(dataclasses.replace(source.request, margin_w=mode.margin_width, margin_h=mode.margin_height,
                                               content_left=mode.content_left, content_top=mode.content_top))
        unavailable.clear()
      now = time.monotonic()
      wait_for_frame = True
      if session.focused:
        source.demand(1.0)
      else:
        # Frames are requested only while focused. Give the renderer its normal grace period on return.
        last_fresh = now
        source.release_demand()
      touch = getattr(session, "touch", None)
      if touch is not None:
        self._apply_touch_reset(touch)
      if touch is not None and touch.calibrating and session.focused and now - touch_setup_sent >= 1.0:
        session.touch_events.append(TouchEvent("setup", 1.0, 0.0))  # the car view shows the dot while these keep coming
        touch_setup_sent = now
      if session.touch_events:
        source.send_touches(list(session.touch_events))
        session.touch_events.clear()
      for action in source.drain_controls():
        if action == NATIVE_FOCUS:
          session.request_native()
      state = "streaming" if session.focused else "suspended"
      if self._status["state"] != state:
        self._set(state=state)
      if session.can_send():
        frame = source.latest()
        if frame is not None:
          age = now - frame.captured_ns / 1e9
          encode = encoder.encode_nv12 if frame.pixel_format == FORMAT_NV12 else encoder.encode_rgba
          keyframe = session.needs_keyframe or session.keyframe_test_active()
          encoded = self._encode(encoder, encode, frame.data, keyframe, recoveries) if age <= FRAME_MAX_AGE else None
          if encoded is not None:
            data, keyframe = encoded
            encode_peak = max(encode_peak, encoder.last_encode_ms)
            session.send_frame(data, frame.captured_ns // 1000, keyframe=keyframe)
            sizes["bytes"] += len(data)
            sizes["frames"] += 1
            sizes["max"] = max(sizes["max"], len(data))
            if keyframe:
              sizes["keyframe"] = len(data)
            last_frame = frame
            mark_sent = getattr(source.source, "mark_sent", None)
            if source.view == "car" and mark_sent is not None:
              mark_sent(frame.captured_ns)
            sent_at = time.monotonic()
            ages.append(sent_at - frame.captured_ns / 1e9)
            sent_times.append(sent_at)
            last_fresh = sent_at
            wait_for_frame = False
        elif now - last_fresh > UNAVAILABLE_AFTER and now - last_unavailable > 1.0:
          # The UI stopped producing frames (e.g. the offroad render budget ran
          # out). Say so on the car instead of freezing on an old image.
          text = "Starting StarPilot" if source.waiting_for_first_frame else "StarPilot display unavailable"
          if last_unavailable < last_fresh:
            self.log("projection_frame_gap", view=source.label, gap_ms=round((now - last_fresh) * 1000))
          if text not in unavailable:
            unavailable[text] = self._unavailable_frame(source.request, text)
          encoded = self._encode(encoder, encoder.encode_rgba, unavailable[text], True, recoveries)
          if encoded is not None:
            session.send_frame(encoded[0], time.monotonic_ns() // 1000, keyframe=encoded[1])
          last_unavailable = now
      now = time.monotonic()
      if now >= next_check:
        next_check = now + 1.0
        if watch.lost:
          raise RuntimeError(watch.lost)
        label = source.label
        source.check(now, focused=session.focused)
        if source.label != label:
          self._set(view=source.label)
        window = [t for t in sent_times if now - t <= 5.0]
        ordered = sorted(ages)
        audio_stats = {"media_audio": audio.status()} if audio is not None else {}
        stats = {**session.stats(), **audio_stats, "fps": round(len(window) / 5.0, 1), "encode_ms": round(encoder.last_encode_ms, 1),
                 "encode_peak_ms": round(encode_peak, 1), "encoder_recoveries": len(recoveries),
                 "frame_age_p95_ms": round(ordered[int(len(ordered) * 0.95) - 1] * 1000) if ordered else None,
                 "uptime_s": round(now - started), "frames_from_view": source.frames, "wifi_dbm": watch.wifi_dbm,
                 "wifi_signal": watch.wifi_signal}
        self._set(stats=stats)
        if int(now - started) % 30 == 0:
          picture = {"frame_bytes_avg": sizes["bytes"] // sizes["frames"] if sizes["frames"] else None,
                     "frame_bytes_max": sizes["max"], "keyframe_bytes": sizes["keyframe"] or None,
                     **frame_brightness(last_frame, session.mode)}
          self.log("stats", **{**device_health.sample(getattr(watch.lease, "interface", "wlan0")), **stats, **picture})
          sizes.update(bytes=0, frames=0, max=0)
          encode_peak = 0.0  # the peak covers each logged 30 s window
          if audio is not None:
            audio.reset_peaks()
      spent = time.monotonic() - pass_started
      if spent > STREAM_STALL_LOG:
        # Nothing was read from the car meanwhile: pings, focus and ACKs all waited on this pass.
        self.log("stream_stall", ms=round(spent * 1000), focused=session.focused, pending=session.unacked)

  def _encode(self, encoder, encode, data: bytes, keyframe: bool, recoveries: list[float]) -> tuple[bytes, bool] | None:
    """Encode one frame. When the hardware encoder fails (the shared VPU stalled past the
    deadline), reopen it and drop this frame instead of tearing down the whole session:
    the next frame is an IDR, and the car waits 3 s for video before taking its screen back.
    Repeated failures still end the attempt, which reconnects from scratch."""
    started = time.monotonic()
    try:
      return encode(data, keyframe=keyframe)
    except Exception as error:
      failed = time.monotonic()
      recent = sum(1 for at in recoveries if failed - at <= ENCODER_RECOVERY_WINDOW)
      reopen = getattr(encoder, "reopen", None)  # libx264 has nothing to reopen
      if reopen is None or recent >= ENCODER_RECOVERIES:
        self.log("encoder_failed", error=str(error), encode_ms=round((failed - started) * 1000), recent_recoveries=recent)
        raise
      try:
        reopen()
      except Exception as reopen_error:
        self.log("encoder_reopen_failed", error=str(error), reopen_error=str(reopen_error))
        raise error from reopen_error
      recoveries.append(failed)
      self.log("encoder_recovered", error=str(error), encode_ms=round((failed - started) * 1000),
               reopen_ms=round((time.monotonic() - failed) * 1000), recent_recoveries=recent + 1, total=len(recoveries))
      return None

  @staticmethod
  def _unavailable_frame(request: FrameRequest | None, text: str) -> bytes:
    assert request is not None
    try:
      from PIL import Image, ImageDraw, ImageFont
      from openpilot.common.basedir import BASEDIR

      base = Path(BASEDIR) / "openpilot"
      logo_path = base / "selfdrive" / "assets" / "images" / "starpilot_logo.png"
      brand_font_path = base / "starpilot" / "ui" / "assets" / "fonts" / "Sora[wght].ttf"  # the logo wordmark's font
      fallback_font_path = base / "selfdrive" / "assets" / "fonts" / "Inter-Black.ttf"  # if Sora cannot be set to weight 800

      bg_color = (10, 10, 22, 255)  # Cosmic void #0a0a16
      canvas = Image.new("RGBA", (request.width, request.height), bg_color)

      # Text is drawn at 4x and shrunk: at car-screen sizes Sora's round letters (S, a, o) dip about half a
      # pixel below the baseline, which renders as a 1 px step and makes the bottoms look crooked.
      supersample = 4
      font_size = max(18, min(64, int(request.height * 0.06)))
      try:
        font = ImageFont.truetype(str(brand_font_path), font_size * supersample)
        font.set_variation_by_axes([800])
      except Exception:
        font = None
      try:
        font = font or ImageFont.truetype(str(fallback_font_path), font_size * supersample)
      except Exception:
        font, supersample = ImageFont.load_default(), 1

      bbox = font.getbbox(text)
      text_w = math.ceil((bbox[2] - bbox[0]) / supersample)
      text_h = math.ceil((bbox[3] - bbox[1]) / supersample)

      gap = max(12, int(request.height * 0.04))
      target_logo_h = int(min(request.height * 0.42, request.width * 0.35))
      visible_top, visible_h = 0, request.height
      if request.content_top not in (None, request.margin_h // 2, request.margin_h - request.margin_h // 2):
        visible_top, visible_h = request.content_top, request.height - request.margin_h  # uneven margins: center in what the car shows

      if logo_path.exists() and target_logo_h > 20:
        logo = Image.open(logo_path).convert("RGBA")
        logo_w = int(logo.width * (target_logo_h / logo.height))
        logo_resized = logo.resize((logo_w, target_logo_h), Image.Resampling.LANCZOS)
        total_h = target_logo_h + gap + text_h
        start_y = visible_top + max(8, (visible_h - total_h) // 2)
        logo_x = (request.width - logo_w) // 2
        canvas.paste(logo_resized, (logo_x, int(start_y)), logo_resized)
        text_y = start_y + target_logo_h + gap
      else:
        text_y = visible_top + (visible_h - text_h) // 2

      text_x = (request.width - text_w) // 2
      layer = Image.new("RGBA", ((text_w + 1) * supersample, (text_h + 1) * supersample), (0, 0, 0, 0))
      draw = ImageDraw.Draw(layer)
      origin = (-bbox[0], -bbox[1])
      draw.text((origin[0] + supersample, origin[1] + supersample), text, font=font, fill=(30, 20, 50, 180))  # 1 px shadow
      draw.text(origin, text, font=font, fill=(250, 248, 255, 255))
      layer = layer.resize((text_w + 1, text_h + 1), Image.Resampling.LANCZOS)
      canvas.alpha_composite(layer, (int(text_x), int(text_y)))
      return canvas.tobytes()
    except Exception:
      try:
        import cv2
        import numpy as np
        image = np.zeros((request.height, request.width, 4), np.uint8)
        image[..., 3] = 255
        scale = request.height / 480
        size = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, max(1, int(2 * scale)))[0]
        cv2.putText(image, text, ((request.width - size[0]) // 2, (request.height + size[1]) // 2), cv2.FONT_HERSHEY_SIMPLEX,
                    scale, (255, 255, 255, 255), max(1, int(2 * scale)), cv2.LINE_AA)
        return image.tobytes()
      except Exception:
        return bytes(request.width * request.height * 4)
