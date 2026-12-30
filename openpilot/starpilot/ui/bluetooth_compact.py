"""C4 Bluetooth controls backed by the shared BlueZ owner."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
import re
import time
import uuid

from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigDialog, BigInputDialog
from openpilot.starpilot.ui.disabled_feedback import bluetooth_reason, OFFROAD
from openpilot.starpilot.bluetooth.owner import BluetoothRejected, BluetoothUnavailable
from openpilot.starpilot.bluetooth.native_owner import NativeBluetoothOwner as BluetoothOwner
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller


def device_label(device: dict) -> str:
  name = "".join(char for char in str(device.get("name") or "") if char.isprintable()).replace("·", "-").strip()
  return (name or str(device.get("address") or "device"))[:80]


class BluetoothCompact(NavScroller):
  REFRESH_SECONDS = 2.0

  def __init__(self, connectivity_allowed: Callable[[], bool]):
    super().__init__()
    self.phone_pairing_allowed = connectivity_allowed
    self.session: tuple | None = None
    self.active = False
    self.owner = BluetoothOwner(connectivity_allowed,
                                session_valid=lambda identity: self.active and identity == self.session)
    self.executor: ThreadPoolExecutor | None = None
    self.pending: Future | None = None
    self.operation = ""
    self.return_to_root = False
    self.queued: tuple | None = None
    self.pending_session: tuple | None = None
    self.status: dict | None = None
    self.next_refresh = 0.0
    self.pair_dialog = None
    self.pair_dialog_id: str | None = None
    self.pairing_page: NavScroller | None = None
    self.device_page: NavScroller | None = None
    self.device_address: str | None = None
    self.app_only_phones: list = []
    self.app_only_stamp: object = ()
    self.icon = gui_app.texture("icons_mici/settings/bluetooth.png", 64, 64)
    self._rebuild()

  def show_event(self):
    super().show_event()
    self.session = ('compact', uuid.uuid4().hex)
    self.active = True
    gui_app.add_nav_stack_tick(self._tick)
    self.next_refresh = 0.0
    if self.status is None:
      self._rebuild()
    self._tick()

  def hide_event(self):
    gui_app.remove_nav_stack_tick(self._tick)
    self.active = False
    self.session = None
    executor = self.executor
    if executor is not None:
      self.pending = executor.submit(self.owner.close)
      self.operation = "close"
      self.pending_session = None
      executor.shutdown(wait=False, cancel_futures=False)
      self.executor = None
    self.return_to_root = False
    self.queued = None
    self.status = None
    self.pair_dialog = None
    self.pair_dialog_id = None
    self.pairing_page = None
    self.device_page = None
    self.device_address = None
    super().hide_event()

  def _ready(self) -> bool:
    return bool(self.status and self.status.get("available") and self.queued is None and
                not self._pairing_active() and
                (self.pending is None or self.operation == "snapshot"))

  def _pairing_active(self) -> bool:
    return bool(((self.status or {}).get("pairing") or {}).get("state") == "pairing")

  def _pairing_ready(self) -> bool:
    return bool(self.active and self.session is not None and self._pairing_active() and
                self.status and self.status.get("available") and self.queued is None and
                (self.pending is None or self.operation == "snapshot"))

  def _snapshot_with_pan(self, session=None):
    result = self.owner.snapshot(session=session)
    if isinstance(result, dict) and 'pan' not in result and hasattr(self.owner, 'pan_status'):
      pan = self.owner.pan_status()
      if pan is not None:
        result = {**result, 'pan': pan}
    return result

  def _pan_request(self, operation: str, address: str | None, session=None):
    pan_op = operation.removeprefix('pan_')
    pan = self.owner.pan_action(pan_op, address=address, session=session)
    result = self._snapshot_with_pan(session=session)
    if isinstance(result, dict):
      result = {**result, 'pan': pan}
    return result

  def _snapshot(self):
    if self.pending is None:
      if self.executor is None:
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="c4-bluetooth")
      self.pending = self.executor.submit(self._snapshot_with_pan, session=getattr(self, "session", None))
      self.operation = "snapshot"
      self.pending_session = getattr(self, "session", None)

  def _request(self, operation: str, *, address: str | None = None, enabled: bool | None = None,
               return_to_root: bool = False, prompt_id: str | None = None,
               accepted: bool | None = None, value: str = ""):
    pairing_action = operation in ("pairing_response", "cancel_pair")
    if not (self._pairing_ready() if pairing_action else self._ready()):
      return
    status = self.status
    if operation == "power" and (status is None or not status.get("parked")):
      return
    if operation == "pan_enable" and (status is None or not status.get("parked")):
      return
    if pairing_action and operation == "pairing_response":
      prompt = ((self.status or {}).get("pairing") or {}).get("prompt")
      if prompt is None or prompt.get("id") != prompt_id:
        return
    session = getattr(self, "session", None) if operation in ("pair", "pairing_response", "cancel_pair") else None
    request = (operation, address, enabled, return_to_root, session, prompt_id, accepted, value)
    if self.pending is not None:
      self.queued = request
      self._rebuild()
      return
    self._submit_request(*request)

  def _submit_request(self, operation: str, address: str | None, enabled: bool | None, return_to_root: bool,
                      session: tuple | None, prompt_id: str | None, accepted: bool | None, value: str):
    if self.executor is None:
      return
    if operation in ("pair", "pairing_response", "cancel_pair"):
      self.pending = self.executor.submit(self.owner.request, operation, address=address, session=session,
                                          prompt_id=prompt_id, accepted=accepted, value=value)
    elif operation in ("connect", "disconnect", "forget"):
      self.pending = self.executor.submit(self._device_request, operation, address)
    elif operation == "power":
      self.pending = self.executor.submit(self._power_request, bool(enabled))
    elif operation in ("pan_enable", "pan_disable", "pan_retry"):
      self.pending = self.executor.submit(self._pan_request, operation, address, getattr(self, "session", None))
    else:
      self.pending = self.executor.submit(self.owner.request, operation, address=address, enabled=enabled)
    self.operation = operation
    self.pending_address = address
    self.pending_session = getattr(self, "session", None)
    self.return_to_root = return_to_root
    self._rebuild()

  def _power_request(self, enabled: bool) -> dict:
    return self.owner.request("power", address=None, enabled=enabled)

  def _device_request(self, operation: str, address: str | None) -> dict:
    return self.owner.request(operation, address=address)

  def _tick(self):
    if self.pending is not None and self.pending.done():
      future, operation = self.pending, self.operation
      address = getattr(self, "pending_address", None)
      self.pending = None
      self.operation = ""
      stale = getattr(self, "pending_session", None) != getattr(self, "session", None)
      self.pending_session = None
      try:
        result = future.result()
      except (BluetoothRejected, BluetoothUnavailable, ValueError):
        self.return_to_root = False
        self.queued = None
        if not stale:
          gui_app.push_widget(BigDialog("bluetooth", "Operation unavailable. Refresh and try again."))
      except Exception:
        self.return_to_root = False
        self.queued = None
        if not stale:
          gui_app.push_widget(BigDialog("bluetooth", "Adapter is unavailable. Try again later."))
      else:
        if operation == "forget" and address:
          from openpilot.starpilot.galaxy_bluetooth.phone_ui import forget_phone_keys
          forget_phone_keys(self.phone_pairing_allowed, address)
        if operation != "close" and not stale:
          self.status = result
          self._retire_prompt()
          self._rebuild()
          if self.return_to_root:
            gui_app.pop_widgets_to(self)
        self.return_to_root = False
      self.next_refresh = 0.0 if operation == "close" or stale else time.monotonic() + \
                          (0.25 if self._pairing_active() else self.REFRESH_SECONDS)
      if operation == "snapshot" and self.queued is not None and not stale:
        queued = self.queued
        self.queued = None
        self._submit_request(*queued)
        return
    if self.pending is None and time.monotonic() >= self.next_refresh:
      self._snapshot()
      self.next_refresh = time.monotonic() + (0.25 if self._pairing_active() else self.REFRESH_SECONDS)

  def _retire_prompt(self) -> None:
    prompt = ((self.status or {}).get("pairing") or {}).get("prompt")
    if getattr(self, "pair_dialog", None) is not None and (prompt is None or prompt.get("id") != self.pair_dialog_id):
      if gui_app.get_active_widget() is self.pair_dialog:
        page = self.pairing_page
        gui_app.pop_widgets_to(page if page is not None and gui_app.widget_in_stack(page) else self)
      self.pair_dialog = None
      self.pair_dialog_id = None

  def _show_pair_dialog(self, prompt: dict, dialog) -> None:
    if not self._pairing_ready() or ((self.status or {}).get("pairing") or {}).get("prompt") != prompt:
      return
    self.pair_dialog, self.pair_dialog_id = dialog, prompt["id"]
    gui_app.push_widget(dialog)

  def _pairing_cards(self) -> list:
    pairing = (self.status or {}).get("pairing")
    if pairing is None:
      return []
    state = pairing.get("state")
    if state != "pairing":
      return [GreyBigButton("pairing", "paired" if state == "paired" else "ended")]
    address = pairing.get("address")
    device = next((item for item in (self.status or {}).get("devices", ()) if item.get("address") == address), None)
    cards = [GreyBigButton("pairing", device_label(device or {"address": address}))]
    prompt = pairing.get("prompt")
    if prompt is None:
      cards.append(GreyBigButton("waiting", "check your device"))
    elif prompt.get("displayOnly"):
      cards.append(GreyBigButton("code shown on this device", str(prompt.get("value") or "")))
    elif prompt.get("kind") in ("confirmation", "authorization"):
      code = str(prompt.get("value") or "")
      cards.append(GreyBigButton("match this code" if code else "pairing request", code or "Confirm on both devices"))
      accept = BigButton("confirm match" if code else "allow pairing", "review and confirm")
      accept.set_click_callback(lambda p=prompt: self._show_pair_dialog(p, BigConfirmationDialog(
        f"Match Bluetooth code {code}?" if code else "Allow Bluetooth pairing?", self.icon,
        lambda: self._request("pairing_response", prompt_id=p["id"], accepted=True))))
      accept.set_enabled(self._pairing_ready)
      accept.disabled_reason = lambda: bluetooth_reason(self)
      cards.append(accept)
    elif prompt.get("kind") in ("pin", "passkey"):
      kind = prompt["kind"]
      entry = BigButton("enter PIN" if kind == "pin" else "enter passkey", "enter code from your device")
      validator = (lambda text: bool(re.fullmatch(r"[0-9]{1,6}", text))) if kind == "passkey" else \
                  (lambda text: 1 <= len(text) <= 16 and text.isascii() and text.isprintable())
      entry.set_click_callback(lambda p=prompt, k=kind, valid=validator: self._show_pair_dialog(p, BigInputDialog(
        "PIN" if k == "pin" else "passkey", minimum_length=1, text_validator=valid, password_mode=True,
        confirm_callback=lambda text: self._request("pairing_response", prompt_id=p["id"], accepted=True, value=text))))
      entry.set_enabled(self._pairing_ready)
      entry.disabled_reason = lambda: bluetooth_reason(self)
      cards.append(entry)
    if prompt is not None and not prompt.get("displayOnly"):
      reject = BigButton("reject pairing", "do not pair")
      reject.set_click_callback(lambda p=prompt: self._request("pairing_response", prompt_id=p["id"], accepted=False))
      reject.set_enabled(self._pairing_ready)
      reject.disabled_reason = lambda: bluetooth_reason(self)
      cards.append(reject)
    cancel = BigButton("cancel pairing", "stop this request")
    cancel.set_click_callback(lambda: self._request("cancel_pair"))
    cancel.set_enabled(self._pairing_ready)
    cancel.disabled_reason = lambda: bluetooth_reason(self)
    cards.append(cancel)
    return cards

  def _rebuild(self):
    status = self.status
    if status is None:
      cards = [GreyBigButton("bluetooth", "checking adapter")]
    else:
      value = "on" if status.get("powered") else "off"
      if status.get("errorCode") == "radio_unavailable":
        value = "radio unavailable"
      power = BigButton("bluetooth", value, self.icon)
      power.set_click_callback(lambda: self._request("power", enabled=not bool(self.status and self.status.get("powered"))))
      power.set_enabled(lambda: self._ready() and bool(self.status and self.status.get("parked")))
      power.disabled_reason = lambda: bluetooth_reason(self, True)
      cards = [power]
      if status.get("errorCode") in ("adapter_unavailable", "service_unavailable", "radio_preference_unavailable"):
        label = {"adapter_unavailable": "adapter", "service_unavailable": "service", "radio_preference_unavailable": "power setting"}
        cards.append(GreyBigButton(label[status["errorCode"]], "not responding"))
      pairing = BigButton("pair a device", "phone app, music and other devices")
      pairing.set_click_callback(self._open_pairing)
      pairing.set_enabled(lambda: self._ready() or self._pairing_ready())
      pairing.disabled_reason = lambda: bluetooth_reason(self)
      cards.append(pairing)
      if status.get("powered"):
        from openpilot.starpilot.galaxy_bluetooth.phone_ui import is_app_link
        devices = [device for device in status.get("devices", ()) if (device.get("paired") or device.get("connected")) and not is_app_link(device)]
        links = [device for device in status.get("devices", ()) if is_app_link(device)]
        cards.append(GreyBigButton("your devices", "Bluetooth connections"))
        for device in devices:
          value = "connected" if device.get("connected") else "disconnected"
          button = BigButton(device_label(device), value, scroll=True)
          button.set_click_callback(lambda addr=device["address"]: self._open_device(addr))
          button.set_enabled(self._ready)
          button.disabled_reason = lambda: bluetooth_reason(self)
          cards.append(button)
        if not devices:
          cards.append(GreyBigButton("saved devices", "no saved pairings"))
        from openpilot.starpilot.galaxy_bluetooth.phone_ui import app_pairing_subtitle, app_pairing_title
        phones = self._app_only()
        if links or phones:
          cards.append(GreyBigButton("app pairings", "phones using the StarPilot app"))
          for device in links:
            button = BigButton(device_label(device), "app connected", scroll=True)
            button.set_click_callback(lambda addr=device["address"]: self._open_device(addr))
            button.set_enabled(self._ready)
            button.disabled_reason = lambda: bluetooth_reason(self)
            cards.append(button)
          for phone in phones:
            tile = BigButton(app_pairing_title(phone, phones).replace("·", "-"), app_pairing_subtitle(phone), scroll=True)
            tile.set_enabled(lambda: self.phone_pairing_allowed())
            tile.disabled_reason = lambda: OFFROAD if not self.phone_pairing_allowed() else bluetooth_reason(self)
            tile.set_click_callback(lambda phone_id=phone["id"]: gui_app.push_widget(BigConfirmationDialog(
              "forget this app pairing", self.icon, lambda: self._forget_app_phone(phone_id), red=True)))
            cards.append(tile)
    if self.pairing_page is not None and gui_app.widget_in_stack(self.pairing_page):
      self._rebuild_pairing()
    if self.device_page is not None and self.device_address and gui_app.widget_in_stack(self.device_page):
      self._rebuild_device_page()
    self._scroller.items.clear()
    self._scroller.add_widgets(cards)

  def _app_only(self) -> list:
    from openpilot.starpilot.galaxy_bluetooth.bridge.pairing import DEFAULT_KEY_PATH, app_only
    try:
      stamp = DEFAULT_KEY_PATH.stat().st_mtime_ns
    except OSError:
      stamp = None
    if stamp != self.app_only_stamp:
      self.app_only_stamp = stamp
      try:
        self.app_only_phones = app_only()
      except (OSError, ValueError):
        self.app_only_phones = []
    return self.app_only_phones

  def _open_pairing(self):
    self.pairing_page = NavScroller()
    self._rebuild_pairing()
    gui_app.push_widget(self.pairing_page)

  def _rebuild_pairing(self):
    pair = BigButton("pair phone", "StarPilot app + Bluetooth music")
    pair.set_enabled(lambda: self.phone_pairing_allowed() and bool(self.status and self.status.get("powered")))
    pair.disabled_reason = lambda: OFFROAD if not self.phone_pairing_allowed() else bluetooth_reason(self)
    from openpilot.starpilot.galaxy_bluetooth.phone_ui import open_pairing
    pair.set_click_callback(lambda: open_pairing(self.phone_pairing_allowed))
    cards = [pair]
    cards.extend(self._pairing_cards())
    status = self.status or {}
    scan = BigButton("stop search" if status.get("discovering") else "find other devices", "Bluetooth accessories")
    scan.set_click_callback(lambda: self._request("stop_scan" if (self.status or {}).get("discovering") else "scan"))
    scan.set_enabled(lambda: self._ready() and bool(self.status and self.status.get("powered")))
    scan.disabled_reason = lambda: bluetooth_reason(self)
    cards.append(scan)
    for device in status.get("devices", ()):
      if not device.get("paired") and not device.get("connected"):
        button = BigButton(device_label(device), "tap to pair", scroll=True)
        button.set_click_callback(lambda addr=device["address"]: self._open_device(addr))
        button.set_enabled(self._ready)
        button.disabled_reason = lambda: bluetooth_reason(self)
        cards.append(button)
    if self._app_only():
      cleanup = BigButton("forget all app pairings", "app-only phones")
      cleanup.set_enabled(lambda: self.phone_pairing_allowed())
      cleanup.disabled_reason = lambda: OFFROAD if not self.phone_pairing_allowed() else bluetooth_reason(self)
      cleanup.set_click_callback(lambda: gui_app.push_widget(BigConfirmationDialog(
        "Remove phones paired for the StarPilot app only?", self.icon,
        lambda: self._forget_app_only(), red=True)))
      cards.append(cleanup)
    if self.pairing_page is not None:
      self.pairing_page._scroller.items.clear()
      self.pairing_page._scroller.add_widgets(cards)

  def _forget_app_phone(self, phone_id: str):
    from openpilot.starpilot.galaxy_bluetooth.phone_ui import forget_app_phone
    forget_app_phone(self.phone_pairing_allowed, phone_id)
    self._rebuild()

  def _forget_app_only(self):
    from openpilot.starpilot.galaxy_bluetooth.phone_ui import forget_app_only
    forget_app_only(self.phone_pairing_allowed)
    self._rebuild()

  def _forget(self, address: str):
    self._request("forget", address=address, return_to_root=True)

  @staticmethod
  def _pan_subtitle(pan: dict | None, selected: bool) -> str:
    if not selected or not pan or not pan.get("enabled"):
      return "off - phone mobile data fallback"
    state = pan.get("state")
    if state == "active":
      return "active - carrying traffic"
    if state == "standby":
      return "standby - better link in use"
    if state == "connected":
      return "connected - ready" if pan.get("internetOk") else "connected - checking internet"
    if state == "connecting":
      return "connecting hotspot"
    if state == "radio_off":
      return "waiting - bluetooth off"
    if state == "error":
      return {
        "hotspot_unavailable": "hotspot unavailable",
        "address_failed": "address assignment failed",
        "internet_unavailable": "internet unavailable",
        "service_unavailable": "service starting",
        "unsupported": "not supported yet",
      }.get(pan.get("errorCode") or "", "hotspot error")
    return "waiting for phone"

  def _rebuild_device_page(self):
    if self.device_page is None or not self.device_address:
      return
    address = self.device_address
    device = next((item for item in (self.status or {}).get("devices", ()) if item.get("address") == address), None)
    if device is None or not device.get("paired"):
      return
    cards = [GreyBigButton(device_label(device), address.lower())]
    connected = bool(device.get("connected"))
    action = BigButton("disconnect" if connected else "connect", "saved device")
    action.set_click_callback(lambda: self._request("disconnect" if connected else "connect", address=address,
                                                    return_to_root=True))
    action.set_enabled(self._ready)
    action.disabled_reason = lambda: bluetooth_reason(self)
    cards.append(action)
    pan = (self.status or {}).get("pan")
    pan_selected = bool(pan and pan.get("enabled") and pan.get("address") == address)
    if device.get("iphone") or pan_selected:
      hotspot = BigButton("use bluetooth hotspot", self._pan_subtitle(pan, pan_selected), scroll=True)
      hotspot.set_click_callback(lambda a=address, sel=pan_selected: self._request(
        "pan_disable" if sel else "pan_enable", address=None if sel else a))
      hotspot.set_enabled(lambda sel=pan_selected: self._ready() and (sel or bool(
        self.status and self.status.get("parked") and (self.status.get("pan") or {}).get("supported"))))
      hotspot.disabled_reason = lambda: bluetooth_reason(self) if not self._ready() else OFFROAD
      cards.append(hotspot)
      if pan_selected and pan and pan.get("state") in ("waiting_phone", "error"):
        retry = BigButton("retry hotspot", "reconnect personal hotspot")
        retry.set_click_callback(lambda: self._request("pan_retry"))
        retry.set_enabled(self._ready)
        retry.disabled_reason = lambda: bluetooth_reason(self)
        cards.append(retry)
    forget = BigButton("forget device", "remove saved device")
    forget.set_click_callback(lambda: gui_app.push_widget(BigConfirmationDialog(
      "forget device", self.icon, lambda: self._forget(address), red=True)))
    forget.set_enabled(self._ready)
    forget.disabled_reason = lambda: bluetooth_reason(self)
    cards.append(forget)
    self.device_page._scroller.items.clear()
    self.device_page._scroller.add_widgets(cards)

  def _open_device(self, address: str):
    device = next((item for item in (self.status or {}).get("devices", ()) if item.get("address") == address), None)
    if device is None:
      return
    from openpilot.starpilot.galaxy_bluetooth.phone_ui import is_app_link
    if is_app_link(device):
      # A phone running the StarPilot app, not a Bluetooth pairing: the only thing to do here is let go of it.
      gui_app.push_widget(BigConfirmationDialog("forget this app connection", self.icon, lambda: self._forget(address), red=True))
      return
    if not device.get("paired"):
      self._request("pair", address=address)
      return
    self.device_page = NavScroller()
    self.device_address = address
    self._rebuild_device_page()
    gui_app.push_widget(self.device_page)
