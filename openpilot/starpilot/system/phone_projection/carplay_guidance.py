"""Headless CarPlay receiver: joins a paired iPhone over the Galaxy hotspot only to read its turn-by-turn.

The phone's screen is never shown and its frames are dropped. Route guidance (iAP2 0x5201/0x5202 and lane
guidance) becomes phone guidance for navigationd. The receiver asks for no audio unless CarPlayGuidanceAudio
is on, so the iPhone keeps playing through the car's own Bluetooth.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from openpilot.starpilot.system.carplay.airplay.info import ReceiverConfig
from openpilot.starpilot.system.carplay.airplay.pairing import PairingStore
from openpilot.starpilot.system.carplay.airplay.session import AirPlayServer
from openpilot.starpilot.system.carplay.iap2.control import Identification, WirelessControl, WirelessEndpoint
from openpilot.starpilot.system.carplay.iap2.session import Iap2Session
from openpilot.starpilot.system.carplay.iap2.tunnel import TunnelLink
from openpilot.starpilot.system.carplay.mfi import MfiIdentity
from openpilot.starpilot.system.phone_projection.bluez import pick_iphone
from openpilot.starpilot.system.phone_projection.guidance import (LANE_GUIDANCE, ROUTE_GUIDANCE_MANEUVER_UPDATE,
                                                                   ROUTE_GUIDANCE_UPDATE, CarPlayGuidance)
from openpilot.starpilot.system.phone_projection.guidance_log import GuidanceLog
from openpilot.starpilot.system.phone_projection.guidance_status import write_status
from openpilot.starpilot.system.phone_projection.identity import AirPlayIdentity, iap2_socket
from openpilot.starpilot.system.phone_projection.settings import ROOT

STATE_DIR = ROOT / "state"
HOTSPOT_STATUS = Path("/tmp/starpilot-galaxy-hotspot-status.json")
HOTSPOT_INTERFACE = "galaxy0"
HOTSPOT_ADDRESS = "172.31.254.1"
AIRPLAY_PORT = 7000
RETRY_SECONDS = 10.0
IDLE_SECONDS = 2.0
BOOTSTRAP_TIMEOUT = 45.0
TUNNEL_TIMEOUT = 24 * 3600.0
NAME = "StarPilot"
SCREEN = (800, 480)
GUIDANCE_MESSAGES = (ROUTE_GUIDANCE_UPDATE, ROUTE_GUIDANCE_MANEUVER_UPDATE, LANE_GUIDANCE)


@dataclass(frozen=True)
class Hotspot:
  ssid: str
  passphrase: str
  channel: int
  bssid: bytes


def hotspot(status_path: Path = HOTSPOT_STATUS, settings_source=None, interface: str = HOTSPOT_INTERFACE) -> Hotspot | None:
  try:
    status = json.loads(status_path.read_text())
    if not status.get("active") or time.monotonic() - float(status.get("updated", 0)) > 30:
      return None
    if settings_source is None:
      from openpilot.starpilot.galaxy.hotspot import HotspotSettings
      settings_source = HotspotSettings()
    config = settings_source.read()
    mac = Path(f"/sys/class/net/{interface}/address").read_text().strip()
    return Hotspot(config["ssid"], config["password"], int(status.get("channel") or 0), bytes.fromhex(mac.replace(":", "")))
  except (OSError, ValueError, KeyError, TypeError):
    return None


class GuidanceReceiver:
  """Keeps one iPhone's CarPlay session up for its route guidance; frames, touch and audio go nowhere."""

  def __init__(self, *, bluez=None, audio=lambda: False, log=print, mfi_loader=MfiIdentity.load, connect=iap2_socket,
               hotspot_source=hotspot, server_factory=AirPlayServer, guidance_factory=None, trace_factory=GuidanceLog,
               state_dir: Path = STATE_DIR, status=write_status):
    self.bluez, self.audio, self.log = bluez, audio, log
    self.mfi_loader, self.connect, self.hotspot_source, self.server_factory = mfi_loader, connect, hotspot_source, server_factory
    self.guidance_factory = guidance_factory or (lambda: CarPlayGuidance(log=self.log))
    self.trace_factory = trace_factory
    self.status_writer = status
    self.identity = AirPlayIdentity(state_dir / "airplay_identity.json")
    self.pairings = PairingStore(state_dir / "pairings.json")
    self.state, self.message, self.phone, self.address = "starting", "", "", ""
    self.server = self.server_key = self.session = self.link = None
    self.tunnel: TunnelLink | None = None
    self.control: tuple | None = None
    self.guidance: CarPlayGuidance | None = None
    self.trace: GuidanceLog | None = None
    self.lock = threading.Lock()
    self.stop = threading.Event()

  def _set(self, state: str, message: str = "") -> None:
    if (state, message) != (self.state, self.message):
      self.log(f"carplay guidance: {state} {message}".rstrip())
    self.state, self.message = state, message
    self._report()

  def _report(self) -> None:
    guidance = self.guidance
    self.status_writer(self.state, self.message, self.phone, guidance.app if guidance else "",
                       guidance.supported if guidance else None)

  def run(self) -> None:
    while not self.stop.is_set():
      try:
        wait = self.attempt()
      except Exception as error:
        self._set("retrying", f"{type(error).__name__}: {error}")
        wait = RETRY_SECONDS
      self._report()
      self.stop.wait(wait)
    self.close()

  def attempt(self) -> float:
    audio = bool(self.audio())
    if self._session_alive() and self.server_key is not None and self.server_key[1] == audio:
      return IDLE_SECONDS
    try:
      mfi = self.mfi_loader()
    except (OSError, ValueError) as error:
      self._set("needsKey", "Add the CarPlay key in Galaxy under Navigation.")
      self.log(f"carplay guidance: key unavailable: {error}")
      return 15.0
    spot = self.hotspot_source()
    if spot is None:
      self._set("waitingHotspot", "Turn on the Galaxy hotspot so the iPhone can join it.")
      return RETRY_SECONDS
    iphone = pick_iphone(self.bluez.devices())
    if iphone is None:
      self._set("waitingPhone", "Pair your iPhone with the comma over Bluetooth.")
      return RETRY_SECONDS
    self.phone, self.address = iphone["name"], iphone["address"]
    self._ensure_server(spot, audio, mfi)
    if self._session_alive():
      return IDLE_SECONDS
    self._set("connecting", f"Connecting to {iphone['name']}")
    link = Iap2Session(self.connect(iphone["address"]), log=lambda m: None).start()
    self.link = link
    ident = Identification(name=NAME, model="comma", manufacturer="StarPilot", serial="SP-" + self.identity.device_id.replace(":", ""),
                           bluetooth_mac=self.bluez.adapter_address(), ssid=spot.ssid)
    endpoint = WirelessEndpoint(ssid=spot.ssid, passphrase=spot.passphrase, channel=spot.channel, addresses=[HOTSPOT_ADDRESS],
                                port=AIRPLAY_PORT, device_id=self.identity.device_id, public_key_hex=self.identity.public.hex(),
                                bssid=spot.bssid)
    self.control = (mfi, ident, endpoint)
    try:
      WirelessControl(link, mfi, ident, endpoint, log=lambda m: None).run(BOOTSTRAP_TIMEOUT)
      deadline = time.monotonic() + BOOTSTRAP_TIMEOUT
      while time.monotonic() < deadline and not self.stop.is_set() and not self._session_alive():
        self.stop.wait(0.25)
      if not self._session_alive():
        self._set("retrying", f"{iphone['name']} did not join the hotspot.")
        return RETRY_SECONDS
      while (session := self.session) is not None and not self.stop.is_set():
        if session.closed.wait(1.0):
          break
        self._report()
    finally:
      self.link = None
      link.close()
    self._set("retrying", "CarPlay disconnected.")
    return 3.0

  def _session_alive(self) -> bool:
    session = self.session
    return session is not None and not session.closed.is_set()

  def _ensure_server(self, spot: Hotspot, audio: bool, mfi) -> None:
    key = (spot.ssid, audio)
    if self.server is not None and self.server_key == key:
      return
    if self.server is not None:
      self.server.close()
    cfg = ReceiverConfig(name=NAME, device_id=self.identity.device_id, bluetooth_mac=self.bluez.adapter_address(),
                         width=SCREEN[0], height=SCREEN[1], width_mm=150, fps=30, disable_audio=not audio)
    self.server = self.server_factory(HOTSPOT_ADDRESS, AIRPLAY_PORT, cfg, self.identity, self.pairings, mfi, self, self._log)
    self.server_key = key

  def _log(self, message: str) -> None:
    if "frames" not in message:
      self.log(f"carplay guidance: {message}")

  def on_session_active(self, session) -> None:
    with self.lock:
      self.session = session
      if self.trace is None:
        self.trace = self.trace_factory(self.phone)
    self._set("active", f"{self.phone or 'iPhone'} connected")

  def on_event_ready(self, session) -> None:
    with self.lock:
      self.session = session

  def on_video_config(self, codec: str, data: bytes) -> None:
    pass

  def on_video_frame(self, data: bytes) -> None:
    pass

  def on_iap_tunnel_open(self, session) -> None:
    control, trace = self.control, self.trace
    if control is None:
      if trace is not None:
        trace.event("tunnel_skipped", reason="no bootstrap identity")
      return
    seen: set[str] = set()

    def log(message: str) -> None:
      if trace is not None:
        if message.startswith("iap2 rx 0x"):
          trace.rx(int(message[8:14], 16))
        elif not message.startswith("iap2 tx") or message.startswith("iap2 tx 0x5200"):
          trace.event("iap2", message=message)
      key = message.split(" bytes=", 1)[0][:16]
      if key not in seen:
        seen.add(key)
        self._log(message)

    if trace is not None:
      trace.event("tunnel_open")
    tunnel = TunnelLink(session.send_iap, log=log)
    with self.lock:
      old, self.tunnel = self.tunnel, tunnel
    if old is not None:
      old.close()

    def run() -> None:
      state = WirelessControl(tunnel.session, *control, log=log, on_frame=self.route_frame).run(TUNNEL_TIMEOUT)
      if trace is not None:
        trace.event("tunnel_closed", reason=tunnel.session.dead_reason or "", identified=state.get("identified"),
                    authenticated=state.get("authenticated"))
      tunnel.close()
    threading.Thread(target=run, name="carplay-guidance-tunnel", daemon=True).start()

  def on_iap_tunnel_data(self, data: bytes) -> None:
    tunnel = self.tunnel
    if tunnel is not None:
      tunnel.feed(data)

  def route_frame(self, frame) -> None:
    trace = self.trace
    if trace is not None:
      trace.raw(frame.message_id, frame.payload)
    if frame.message_id not in GUIDANCE_MESSAGES:
      return
    with self.lock:
      if self.guidance is None:
        self.guidance = self.guidance_factory()
        self.guidance.trace = self.trace
      guidance = self.guidance
    guidance.handle_frame(frame.message_id, frame.payload)

  def on_command(self, kind: str, params) -> None:
    trace = self.trace
    if trace is not None:
      trace.event("airplay_command", type=kind, params=params)
    if kind.lower() in ("disablebluetooth", "disable-bluetooth"):
      link = self.link
      if link is not None:
        threading.Thread(target=link.close, daemon=True).start()

  def on_audio(self, name: str, rate: int, channels: int, pcm: bytes) -> None:
    pass

  def on_audio_stopped(self, name: str) -> None:
    pass

  def on_session_closed(self, session=None) -> None:
    with self.lock:
      if session is not None and self.session is not None and self.session is not session:
        return
      self.session = None
    self._end_tunnel()
    if self.state == "active":
      self._set("retrying", "CarPlay disconnected.")

  def _end_tunnel(self) -> None:
    with self.lock:
      tunnel, self.tunnel = self.tunnel, None
      guidance, self.guidance = self.guidance, None
      trace, self.trace = self.trace, None
    if tunnel is not None:
      tunnel.close()
    if guidance is not None:
      guidance.close()
    if trace is not None:
      trace.close("CarPlay disconnected")

  def close(self) -> None:
    self._end_tunnel()
    if self.server is not None:
      self.server.close()
      self.server = None


def main() -> None:
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog
  from openpilot.starpilot.system.phone_projection.bluez import Bluez
  params = Params()
  receiver = GuidanceReceiver(bluez=Bluez(), audio=lambda: params.get_bool("CarPlayGuidanceAudio"), log=cloudlog.info)
  receiver.run()


if __name__ == "__main__":
  main()
