"""Historical core metadata for statistics, NEVER full replay or authority.

The numerical/native admission rereads and validates every selected original
full ControlEvidence and AppliedEvidence. This reader does not decode unused
replay vectors or assert that they are valid.
"""

from dataclasses import dataclass
import math
from openpilot.starpilot.flm.route_recording import schema_base, configured_schema, decode_configuration, configuration_values


@dataclass(frozen=True)
class RecordedControlMetadata:
  control_ns: int
  state_ns: int
  source_receipt_ns: int
  native_observed_ns: int
  native_expires_ns: int
  enabled: bool
  active: bool
  valid: bool
  manual: bool
  override: bool
  fault: bool
  saturated: bool
  limited: bool
  native_required: bool
  native_allowed: bool
  controller_mode: str
  controller_revision: str
  baseline_revision: str
  baseline_values: tuple
  vehicle_model_anchor: tuple
  route_applied_coordinates: tuple
  route_effect_revision: str
  route_configuration_scope: str
  full_replay_validated: bool = False
  stage_schema_revision: str = ''
  replay_inputs: tuple = ()
  route_configured_coordinates: tuple = ()
  tracking_baseline: tuple = ()


def _tracking_baseline(row, schema, values, receipt):
  # Match the immutable torque fields in original_context_receipts. Keep the
  # exact baseline for replay and separate any unproven change in statistics.
  from openpilot.starpilot.flm.native_refinement_wire import FIELD, decode

  if (schema_base(schema) != 'torque-selected-stage-snapshot-v1' or row.manual or not row.nativeRequired
      or len(values) < 7 or values[1] <= 0 or values[5:7] != (-values[0] * values[1], values[0] * values[1])):
    return ()
  try:
    proof = decode(receipt)
  except ValueError:
    return ()
  if proof.after != values[1:4] or not 0 <= row.controlMonoTime - proof.source_ns <= 500_000_000 or proof.applied_ns > row.controlMonoTime:
    return ()
  return (FIELD, values[0], values[4], *values[7:])


def _inhibited_inputs(row, schema):
  # Read only inhibition flags and the compact native receipt.
  configured = configured_schema(schema)
  if not configured and (not row.limited or schema.split('@', 1)[0] != 'torque-selected-stage-snapshot-v1'):
    return (), None
  from openpilot.starpilot.flm.native_refinement_wire import EXTENDED_INPUTS, FIELD

  if len(row.replayInputs) > EXTENDED_INPUTS:
    return (), None
  receipt = None
  inputs = {}
  for value in row.replayInputs:
    name = str(value.name)
    if name == FIELD:
      receipt = str(value.text) if receipt is None and value.which() == 'text' else ''
      continue
    if name not in (('active', 'safety_limited', 'curvature_limited') if configured else ('active', 'safety_limited')):
      continue
    kind = value.which()
    if name in inputs or kind not in ('number', 'boolean'):
      return (), None
    number = float(value.number) if kind == 'number' else float(value.boolean)
    if number not in (0.0, 1.0):
      return (), None
    inputs[name] = number
  required = {'active', 'safety_limited', 'curvature_limited'} if configured else {'active', 'safety_limited'}
  return (tuple(inputs.items()), receipt) if required <= set(inputs) else ((), None)


def read_control_metadata(event):
  if not event.valid or event.starpilotLateralState.learningEvidence.version != 1:
    raise ValueError('Original metadata envelope/version required')
  row = event.starpilotLateralState.learningEvidence
  mode, revision, baseline = str(row.controllerMode), str(row.controllerRevision), str(row.baselineRevision)
  values = tuple(float(v) for v in row.baselineValues)
  anchor = tuple(float(v) for v in row.vehicleModelAnchor)
  if (
    not 1 <= len(mode) <= 32
    or not 1 <= len(revision) <= 192
    or len(baseline) != 64
    or baseline.strip('0123456789abcdef')
    or not 1 <= len(values) <= 32
    or any(not math.isfinite(v) for v in values)
    or len(anchor) not in (0, 3)
    or any(not math.isfinite(v) or not v for v in anchor)
  ):
    raise ValueError('Finite original controller context required')
  schema = str(row.stageSchemaRevision)
  if schema_base(schema) is not None:
    _, coordinates, route_revision, scope, configured = decode_configuration(schema, tuple((str(v.name), float(v.value)) for v in row.stageValues))
  else:
    if '@route-' in schema or len(row.stageValues) > 40 or any(str(v.name).startswith('route.') for v in row.stageValues):
      raise ValueError('Unknown/overbound route metadata')
    coordinates, route_revision, scope, configured = (), '', '', ()
  inputs, receipt = _inhibited_inputs(row, schema)
  configuration_values(coordinates, configured, inputs)
  return RecordedControlMetadata(
    int(row.controlMonoTime),
    int(row.sourceStateMonoTime),
    int(row.sourceReceiptMonoTime),
    int(row.nativeObservedMonoTime),
    int(row.nativeValidUntilMonoTime),
    bool(row.enabled),
    bool(row.active),
    bool(row.valid),
    bool(row.manual),
    bool(row.override),
    bool(row.fault),
    bool(row.saturated),
    bool(row.limited),
    bool(row.nativeRequired),
    bool(row.nativeAllowed),
    mode,
    revision,
    baseline,
    values,
    anchor,
    coordinates,
    route_revision,
    scope,
    stage_schema_revision=schema,
    replay_inputs=inputs,
    route_configured_coordinates=configured,
    tracking_baseline=_tracking_baseline(row, schema, values, receipt) if receipt else (),
  )
