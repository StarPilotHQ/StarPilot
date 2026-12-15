"""Tie a nearby page's explicit discovery request to its native Bluetooth owner."""

from dataclasses import dataclass


@dataclass
class Scan:
  page: object
  session: object
  queued: object = None
  future: object = None
  leaving: bool = False


def cleanup(owner):
  scan = getattr(owner, 'umbra_discovery', None)
  if scan is None:
    return
  if not owner.active or owner.session != scan.session:
    owner.umbra_discovery = None
    return
  if scan.queued is not None:
    if owner.queued is scan.queued:
      if scan.leaving:
        owner.queued = None
        owner.umbra_discovery = None
        owner._rebuild()
      return
    scan.queued = None
    if owner.operation != 'scan':
      owner.umbra_discovery = None
      return
    scan.future = owner.pending
  if scan.future is not None:
    if not scan.future.done() or owner.pending is scan.future:
      return
    if scan.future.cancelled() or scan.future.exception() is not None:
      owner.umbra_discovery = None
      return
    scan.future = None
  # A finished or expired scan, manual Stop, and pairing are owned by the native path.
  if owner.operation == 'stop_scan' or not (owner.status or {}).get('discovering'):
    owner.umbra_discovery = None
    return
  if scan.leaving and owner._ready():
    owner.umbra_discovery = None
    owner._request('stop_scan')


def leave(owner, page):
  scan = getattr(owner, 'umbra_discovery', None)
  if scan is not None and scan.page is page:
    scan.leaving = True
    cleanup(owner)


def bind_scan(owner, page, button):
  if not getattr(page, 'umbra_discovery_bound', False):
    page.umbra_discovery_bound = True
    hide = page.hide_event

    def closed():
      try:
        return hide()
      finally:
        leave(owner, page)

    page.hide_event = closed
  if getattr(button, 'umbra_discovery_bound', False):
    return
  button.umbra_discovery_bound = True
  click = button._click_callback

  def start():
    if not owner.active or not button.enabled or not owner._ready():
      return
    if (owner.status or {}).get('discovering'):
      return
    click()
    if owner.queued and owner.queued[0] == 'scan':
      owner.umbra_discovery = Scan(page, owner.session, queued=owner.queued)
    elif owner.operation == 'scan' and owner.pending is not None:
      owner.umbra_discovery = Scan(page, owner.session, future=owner.pending)
    elif (owner.status or {}).get('discovering'):
      owner.umbra_discovery = Scan(page, owner.session)

  button.set_click_callback(start)


def install(owner_class):
  if getattr(owner_class, 'umbra_discovery_installed', False):
    return
  owner_class.umbra_discovery_installed = True
  tick, hide = owner_class._tick, owner_class.hide_event

  def advance(self):
    tick(self)
    cleanup(self)

  def close(self):
    self.umbra_discovery = None
    return hide(self)

  owner_class._tick = advance
  owner_class.hide_event = close
