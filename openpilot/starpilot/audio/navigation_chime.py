"""Private UI-to-soundd prompt state. No route text or coordinates leave the UI."""

from struct import Struct

from openpilot.cereal import log, messaging

AudibleAlert = log.SelfdriveState.AudibleAlert
CHANNEL = 'starpilotNavigationChime'
PROMPT = Struct('<Qq??')  # monotonic ns, opaque maneuver identity, lane change, imminent turn
MAX_AGE_NS = 200_000_000


class PromptPublisher:
  def __init__(self):
    self.socket = None
    self.visible = False

  def update(self, nav, now_ns):
    # Repeat the visible state so a busy soundd can pick it up while it still applies.
    visible = nav is not None and nav.signal_side is not None and nav.maneuver_key is not None
    if not visible and not self.visible:
      return
    try:
      if self.socket is None:
        self.socket = messaging.pub_sock(CHANNEL)
      packet = PROMPT.pack(now_ns, hash(nav.maneuver_key), nav.cue.startswith('lane'), nav.turn_imminent) if visible else b'\0'
      self.socket.send(packet)
      self.visible = visible
    except messaging.IpcError:
      pass


class NavigationChimes:
  def __init__(self):
    self.socket = messaging.sub_sock(CHANNEL, conflate=True)
    self.key = None
    self.announced: set[str] = set()

  def poll(self, now_ns):
    packet = self.socket.receive(non_blocking=True)
    if packet is None or len(packet) != PROMPT.size:
      return AudibleAlert.none
    stamp, key, lane, imminent = PROMPT.unpack(packet)
    if not 0 <= now_ns - stamp <= MAX_AGE_NS:
      return AudibleAlert.none
    # A lane suggestion and its subsequent turn can share the same route step.
    # Keep both latches across missing frames, blinker changes and distance jitter.
    if self.key != key:
      self.key = key
      self.announced.clear()
    if not lane and imminent and 'urgent' not in self.announced:
      self.announced.update(('turn', 'urgent'))
      return AudibleAlert.prompt
    phase = 'lane' if lane else 'turn'
    if phase in self.announced:
      return AudibleAlert.none
    self.announced.add(phase)
    return AudibleAlert.engage
