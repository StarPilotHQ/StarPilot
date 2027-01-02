import math
import numbers
from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass, field

from opendbc.car.carlog import carlog
from opendbc.can.dbc import DBC, Signal


MAX_BAD_COUNTER = 5
CAN_INVALID_CNT = 5


@dataclass
class MessageState:
  address: int
  name: str
  size: int
  signals: list[Signal]
  ignore_alive: bool = False
  ignore_checksum: bool = False
  ignore_counter: bool = False
  frequency: float = 0.0
  timeout_threshold: float = 1e5  # default to 1Hz threshold
  vals: list[float] = field(default_factory=list)
  all_vals: list[list[float]] = field(default_factory=list)
  timestamps: deque[int] = field(default_factory=lambda: deque(maxlen=500))
  counter: int = 0
  counter_fail: int = 0
  first_seen_nanos: int = 0
  last_warning_log_nanos: int = 0
  last_checksum_fail_nanos: int = 0
  store_history: bool = True
  require_exact_size: bool = False

  _raw_fields: tuple[tuple[int, int, int], ...] = field(init=False, default=())
  _unchecked_fields: tuple[tuple[int, int, int, int, float, float], ...] = field(init=False, default=())
  _raw_little: bool = field(init=False, default=False)
  _raw_big: bool = field(init=False, default=False)

  def __post_init__(self) -> None:
    fields = []
    for sig in self.signals:
      if type(sig) is not Signal:
        return
      first, last = sig.lsb // 8, sig.msb // 8
      if sig.is_little_endian:
        word, shift = 0, sig.lsb
        contiguous = sig.size == sig.msb - sig.lsb + 1
      else:
        first, last = last, first
        word, shift = 1, 8 * (self.size - 1 - last) + sig.lsb % 8
        contiguous = sig.size == 8 * (last - first) + sig.msb % 8 - sig.lsb % 8 + 1
      if not contiguous or not 0 <= first <= last < self.size or sig.size <= 0:
        return
      fields.append((word, shift, (1 << sig.size) - 1))
      self._raw_little |= sig.is_little_endian
      self._raw_big |= not sig.is_little_endian
    self._raw_fields = tuple(fields)
    if all(sig.calc_checksum is None and sig.type != 1 for sig in self.signals):
      self._unchecked_fields = tuple(
        (word, shift, mask, (mask + 1) >> 1 if sig.is_signed else 0, sig.factor, sig.offset)
        for (word, shift, mask), sig in zip(fields, self.signals, strict=True)
      )

  def rate_limited_log(self, last_update_nanos: int, msg: str) -> None:
    if (last_update_nanos - self.last_warning_log_nanos) >= 1_000_000_000:
      carlog.warning(f"CANParser: {hex(self.address)} {self.name} {msg}")
      self.last_warning_log_nanos = last_update_nanos

  def parse(self, nanos: int, dat: bytes) -> bool:
    if self.require_exact_size and len(dat) != self.size:
      return False

    checksum_failed = False
    counter_failed = False

    if self.first_seen_nanos == 0:
      self.first_seen_nanos = nanos

    # Decode each byte order once for full, contiguous DBC messages.
    # Keep the existing decoder for short or irregular frames.
    if self._raw_fields and len(dat) == self.size:
      words = (int.from_bytes(dat, "little") if self._raw_little else 0,
               int.from_bytes(dat, "big") if self._raw_big else 0)
    else:
      words = None

    if self._unchecked_fields and words is not None:
      tmp_vals = [((((words[word] >> shift) & mask) ^ sign) - sign) * factor + offset
                  for word, shift, mask, sign, factor, offset in self._unchecked_fields]
    else:
      raw_values = [(words[word] >> shift) & mask for word, shift, mask in self._raw_fields] if words is not None else None

      tmp_vals: list[float] = [0.0] * len(self.signals)
      for i, sig in enumerate(self.signals):
        tmp = sig.get_raw_value(dat) if raw_values is None else raw_values[i]
        if sig.is_signed:
          tmp -= ((tmp >> (sig.size - 1)) & 0x1) * (1 << sig.size)

        if not self.ignore_checksum and sig.calc_checksum is not None:
          expected_checksum = sig.calc_checksum(self.address, sig, bytearray(dat))
          if tmp != expected_checksum:
            checksum_failed = True
            self.last_checksum_fail_nanos = nanos
            self.rate_limited_log(nanos, f"checksum failed: received {hex(tmp)}, calculated {hex(expected_checksum)}")

        if not self.ignore_counter and sig.type == 1:  # COUNTER
          if not self.update_counter(tmp, sig.max_counter):
            counter_failed = True

        tmp_vals[i] = tmp * sig.factor + sig.offset

    # must have good counter and checksum to update data
    if checksum_failed or counter_failed:
      return False

    if not self.store_history:
      self.vals = tmp_vals
    elif not self.vals:
      self.vals = [0.0] * len(self.signals)
      self.all_vals = [[] for _ in self.signals]

    if self.store_history:
      for i, v in enumerate(tmp_vals):
        self.vals[i] = v
        self.all_vals[i].append(v)

    self.timestamps.append(nanos)

    if self.frequency < 1e-5 and len(self.timestamps) >= 3:
      dt = (self.timestamps[-1] - self.timestamps[0]) * 1e-9
      if (dt > 1.0 or (self.timestamps.maxlen is not None and len(self.timestamps) >= self.timestamps.maxlen)) and dt != 0:
        self.frequency = min((len(self.timestamps) - 1) / dt, 100.0)
        self.timeout_threshold = (1_000_000_000 / self.frequency) * 10
    return True

  def update_counter(self, cur_count: int, max_counter: int) -> bool:
    if (self.counter + 1) % (max_counter + 1) != cur_count:
      self.counter_fail = min(self.counter_fail + 1, MAX_BAD_COUNTER)
    elif self.counter_fail > 0:
      self.counter_fail -= 1
    self.counter = cur_count
    return self.counter_fail < MAX_BAD_COUNTER

  def valid(self, current_nanos: int) -> bool:
    if self.ignore_alive:
      return True
    if not self.timestamps:
      return False
    if (current_nanos - self.timestamps[-1]) > self.timeout_threshold:
      return False
    return True


class VLDict(dict):
  def __init__(self, parser):
    super().__init__()
    self.parser = parser

  def __missing__(self, key):
    self.parser._add_message(key)
    if key not in self:
      raise KeyError(key)
    return self[key]


class CANParser:
  def __init__(self, dbc_name: str, messages: Sequence[tuple[str | int, float]], bus: int, *,
               signals: dict[str | int, Sequence[str]] | None = None, store_history: bool = True):
    self.dbc_name: str = dbc_name
    self.bus: int = bus
    self.dbc = DBC(dbc_name)
    self._store_history = store_history
    self._signal_selection: dict[int, frozenset[str]] = {}
    for key, names in (signals or {}).items():
      message = self.dbc.addr_to_msg.get(int(key)) if isinstance(key, numbers.Number) else self.dbc.name_to_msg.get(key)
      if message is None or not set(names).issubset(message.sigs):
        raise ValueError(f"Unknown signal selection for {key!r} in DBC {dbc_name}")
      if message.address in self._signal_selection:
        raise ValueError(f"Duplicate signal selection for {key!r}")
      self._signal_selection[message.address] = frozenset(names)

    self.vl: dict[int | str, dict[str, float]] = VLDict(self)
    self.vl_all: dict[int | str, dict[str, list[float]]] = {}
    self.ts_nanos: dict[int | str, dict[str, int]] = {}
    self.addresses: set[int] = set()
    self.message_states: dict[int, MessageState] = {}
    self._signal_names: dict[int, list[str]] = {}

    for name_or_addr, freq in messages:
      if isinstance(name_or_addr, numbers.Number):
        msg = self.dbc.addr_to_msg.get(int(name_or_addr))
      else:
        msg = self.dbc.name_to_msg.get(name_or_addr)
      if msg is None:
        raise RuntimeError(f"could not find message {name_or_addr!r} in DBC {dbc_name}")
      if msg.address in self.addresses:
        raise RuntimeError("Duplicate Message Check: %d" % msg.address)

      self._add_message(name_or_addr, freq)

    self.can_invalid_cnt: int = CAN_INVALID_CNT
    self.last_nonempty_nanos: int = 0
    self._last_update_nanos: int = 0
    self._last_invalid_log_nanos: int | None = None

  def _add_message(self, name_or_addr: str | int, freq: float | None = None) -> None:
    if isinstance(name_or_addr, numbers.Number):
      msg = self.dbc.addr_to_msg.get(int(name_or_addr))
    else:
      msg = self.dbc.name_to_msg.get(name_or_addr)
    assert msg is not None
    assert msg.address not in self.addresses

    self.addresses.add(msg.address)
    selected = self._signal_selection.get(msg.address)
    # Projection only: counters and checksum fields still use the original
    # decoder, validation, rejection and freshness path on every message.
    decoded_signals = [sig for sig in msg.sigs.values() if selected is None or sig.name in selected or
                       sig.type != 0 or sig.calc_checksum is not None or
                       'COUNTER' in sig.name or 'CHECKSUM' in sig.name]
    signal_names = [sig.name for sig in decoded_signals]
    signals_dict = {s: 0.0 for s in signal_names}
    dict.__setitem__(self.vl, msg.address, signals_dict)
    dict.__setitem__(self.vl, msg.name, signals_dict)
    self.vl_all[msg.address] = defaultdict(list)
    self.vl_all[msg.name] = self.vl_all[msg.address]
    self.ts_nanos[msg.address] = {s: 0 for s in signal_names}
    self.ts_nanos[msg.name] = self.ts_nanos[msg.address]

    state = MessageState(
      address=msg.address,
      name=msg.name,
      size=msg.size,
      signals=decoded_signals,
      ignore_alive=freq is not None and math.isnan(freq),
      store_history=self._store_history,
    )
    if freq is not None and freq > 0:
      state.frequency = freq
    else:
      # if frequency not specified, assume 1Hz until we learn it
      freq = 1
    state.timeout_threshold = (1_000_000_000 / freq) * 10

    self.message_states[msg.address] = state
    self._signal_names[msg.address] = signal_names

  @property
  def bus_timeout(self) -> bool:
    elapsed = self._last_update_nanos - self.last_nonempty_nanos
    if elapsed <= 0 or all(s.ignore_alive for s in self.message_states.values()):
      return False
    bus_timeout_threshold = 500 * 1_000_000
    for st in self.message_states.values():
      if 0 < st.timeout_threshold < bus_timeout_threshold:
        bus_timeout_threshold = st.timeout_threshold
    return elapsed > bus_timeout_threshold

  @property
  def can_valid(self) -> bool:
    valid = True
    counters_valid = True
    invalid_messages = set()
    for state in self.message_states.values():
      if state.counter_fail >= MAX_BAD_COUNTER:
        counters_valid = False
        state.rate_limited_log(self._last_update_nanos, f"counter invalid, {state.counter_fail=} {MAX_BAD_COUNTER=}")
      if not state.valid(self._last_update_nanos):
        valid = False
        invalid_messages.add(state.address)

    if invalid_messages and (self._last_invalid_log_nanos is None or
                             self._last_update_nanos - self._last_invalid_log_nanos >= 10_000_000_000):
      messages = ', '.join(f"{hex(addr)} {self.message_states[addr].name}" for addr in sorted(invalid_messages))
      carlog.warning(f"CANParser: bus {self.bus} not valid (timeout or missing): {messages}")
      self._last_invalid_log_nanos = self._last_update_nanos

    # TODO: probably only want to increment this once per update() call
    self.can_invalid_cnt = 0 if valid else min(self.can_invalid_cnt + 1, CAN_INVALID_CNT)
    return self.can_invalid_cnt < CAN_INVALID_CNT and counters_valid

  def update(self, strings, sendcan: bool = False):
    if strings and not isinstance(strings[0], list | tuple):
      strings = [strings]

    if self._store_history:
      for addr in self.addresses:
        for values in self.vl_all[addr].values():
          values.clear()

    updated_addrs: set[int] = set()
    for entry in strings:
      t = entry[0]
      frames = entry[1]
      bus_empty = True
      for address, dat, src in frames:
        if src != self.bus:
          continue
        bus_empty = False
        state = self.message_states.get(address)
        if state is None or len(dat) > 64:
          continue
        if state.parse(t, dat):
          updated_addrs.add(address)

          vl_addr = self.vl[address]
          ts_addr = self.ts_nanos[address]
          names = self._signal_names[address]
          stamp = state.timestamps[-1]
          if self._store_history:
            vl_all_addr = self.vl_all[address]
            for name, value, series in zip(names, state.vals, state.all_vals):
              vl_addr[name] = value
              vl_all_addr[name] = series
              ts_addr[name] = stamp
          else:
            vl_addr.update(zip(names, state.vals))
            ts_addr.update(dict.fromkeys(names, stamp))

      if not bus_empty:
        self.last_nonempty_nanos = t

      self._last_update_nanos = t

    return updated_addrs


class CANDefine:
  def __init__(self, dbc_name: str):
    dbc = DBC(dbc_name)

    dv = defaultdict(dict)
    for val in dbc.vals:
      sgname = val.name
      address = val.address
      msg = dbc.addr_to_msg.get(address)
      if msg is None:
        raise KeyError(address)
      msgname = msg.name
      parts = val.def_val.split()
      values = [int(v) for v in parts[::2]]
      defs = parts[1::2]
      dv[address][sgname] = dict(zip(values, defs, strict=True))
      dv[msgname][sgname] = dv[address][sgname]

    self.dv = dict(dv)
