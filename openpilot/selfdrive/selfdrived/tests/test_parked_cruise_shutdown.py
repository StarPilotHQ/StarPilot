from types import SimpleNamespace

import pytest

from openpilot.selfdrive.selfdrived.events import parked_cruise_shutdown


class Sources:
  def __init__(self):
    self.device = SimpleNamespace(started=False)
    self.panda = SimpleNamespace(ignitionLine=False, ignitionCan=False, controlsAllowed=False, faults=[])
    self.samples = {'deviceState': self.device, 'pandaStates': [self.panda]}
    self.seen = dict.fromkeys(self.samples, True)
    self.valid = self.seen.copy()
    self.alive = self.seen.copy()
    self.recv_time = {'deviceState': 1173.007, 'pandaStates': 1172.991}

  def __getitem__(self, name):
    return self.samples[name]


@pytest.mark.parametrize('case', ['recorded', 'ignition_line', 'ignition_can', 'panda_fault', 'native_allowed',
                                 'started', 'enabled', 'active', 'invalid', 'stale', 'drive', 'moving', 'cruise_active', 'no_panda'])
def test_parked_cruise_shutdown(case):
  state = SimpleNamespace(gearShifter='park', standstill=True, cruiseState=SimpleNamespace(enabled=False))
  sources = Sources()
  if case in ('ignition_line', 'ignition_can', 'native_allowed'):
    setattr(sources.panda, {'ignition_line': 'ignitionLine', 'ignition_can': 'ignitionCan', 'native_allowed': 'controlsAllowed'}[case], True)
  if case == 'panda_fault':
    sources.panda.faults.append('relayMalfunction')
  if case == 'started':
    sources.device.started = True
  if case == 'invalid':
    sources.valid['pandaStates'] = False
  if case == 'stale':
    sources.recv_time['deviceState'] -= 1
  if case == 'drive':
    state.gearShifter = 'drive'
  if case == 'moving':
    state.standstill = False
  if case == 'cruise_active':
    state.cruiseState.enabled = True
  if case == 'no_panda':
    sources.samples['pandaStates'].clear()
  assert parked_cruise_shutdown(state, sources, 1173.039, enabled=case == 'enabled', active=case == 'active') == (case == 'recorded')
