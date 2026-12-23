"""Sibling fork-carrier codec; never edits legacy learning evidence helpers."""
from dataclasses import replace
from capnp.lib.capnp import _DynamicStructReader, _DynamicStructBuilder
from openpilot.cereal import custom
from openpilot.starpilot.flm.feedback_observation import (
  DEFERRED_PUBLICATION, CoPublication, CoConsumption, validate_publication, validate_consumption,
)

_PUB = (
  ('version','version'),('cardSession','session'),('publicationSequence','sequence'),
  ('publicationMonoTime','publication_ns'),('sourceCarStateMonoTime','output_state_ns'),
  ('outputKnown','output_known'),('outputControlMonoTime','output_control_ns'),
  ('outputApplyMonoTime','output_apply_ns'),('outputNativeIdentity','native_identity'),
  ('outputCarrierSequence','output_carrier_sequence'),('reportedTorque','reported_torque'),
  ('outputValid','valid'),('coBodySha256','co_body_sha256'),('applyEvidenceSha256','applied_sha256'),
  ('sourceEpoch','source_epoch'),('cpSha256','cp_sha256'),('carrierObservedMonoTime','carrier_observed_ns'),
)
_CON = (
  ('version','version'),('controlMonoTime','control_ns'),('consumedPublicationMonoTime','publication_ns'),
  ('consumedRecvFrame','recv_frame'),('consumedReceiptMonoTime','receipt_ns'),('consumedSeen','seen'),
  ('consumedValid','valid'),('coBodySha256','co_body_sha256'),('reportedTorque','reported_torque'),
  ('requestTorque','requested_torque'),('latActive','lat_active'),('inputSafetyLimited','input_limited'),
  ('publishedSafetyLimited','published_limited'),('priorPublishControlMonoTime','prior_publish_ns'),
  ('sourceEpoch','source_epoch'),('cpSha256','cp_sha256'),
)
_DATA = {'session':16,'co_body_sha256':32,'applied_sha256':32}
_BOOL = {'output_known','valid','seen','lat_active','input_limited','published_limited'}
_FLOAT = {'reported_torque','requested_torque'}
_TEXT = {'source_epoch','cp_sha256','native_identity'}


def _carrier(parent, schema):
  if type(parent) not in (_DynamicStructReader,_DynamicStructBuilder) or parent.schema != schema:
    raise ValueError('exact reserved feedback carrier schema')


def _writer_fields(schema, fields):
  return tuple((schema.fields[wire], name, name in _DATA) for wire, name in fields)


_PUB_FIELDS = _writer_fields(custom.StarPilotCarState.schema.fields['feedbackPublication'].schema, _PUB)
_DEFERRED_PUB = tuple(pair for pair in _PUB if pair[1] not in ('co_body_sha256', 'applied_sha256'))
_DEFERRED_FIELDS = _writer_fields(custom.StarPilotCarState.schema.fields['feedbackPublication'].schema, _DEFERRED_PUB)
_CON_FIELDS = _writer_fields(custom.StarPilotLateralState.schema.fields['feedbackConsumption'].schema, _CON)


def _write(target, row, fields):
  for field, name, binary in fields:
    value = getattr(row, name)
    target._set_by_field(field, bytes.fromhex(value) if binary else value)


def _read(row, fields):
  values = {}
  for wire,name in fields:
    raw = getattr(row,wire)
    if name in _DATA:
      value = bytes(raw)
      if len(value) != _DATA[name] and not (name == 'applied_sha256' and len(value) == 0):
        raise ValueError('exact feedback Data length')
      values[name] = value.hex()
    elif name in _BOOL:
      values[name] = bool(raw)
    elif name in _FLOAT:
      values[name] = float(raw)
    elif name in _TEXT:
      if len(str(raw)) > 64:
        raise ValueError('feedback Text bound')
      values[name] = str(raw)
    else:
      values[name] = int(raw)
  return values


def write_publication(parent, row):
  _carrier(parent,custom.StarPilotCarState.schema)
  deferred = type(row) is CoPublication and row.version == DEFERRED_PUBLICATION
  validate_publication(row, deferred=deferred)
  _write(parent.init('feedbackPublication'), row, _DEFERRED_FIELDS if deferred else _PUB_FIELDS)


def read_publication(parent):
  _carrier(parent,custom.StarPilotCarState.schema)
  row = parent.feedbackPublication
  if row.version == 0:
    return None
  return validate_publication(CoPublication(**_read(row,_PUB)))


def read_recorded_publication(event, output):
  """Materialize hashes on demand from paired route events. Version 2 stays ineligible for live verification."""
  from openpilot.starpilot.flm.feedback_observation import applied_digest, co_body, f32
  from openpilot.starpilot.flm.learning_wire import read_applied

  parent = event.starpilotCarState
  wire = parent.feedbackPublication
  if wire.version != DEFERRED_PUBLICATION:
    return read_publication(parent)
  if wire.coBodySha256 or wire.applyEvidenceSha256:
    raise ValueError('unexpected recorded digest')
  row = CoPublication(**_read(wire, _DEFERRED_PUB), co_body_sha256='', applied_sha256='')
  validate_publication(row, deferred=True)
  if (output is None or output.which() != 'carOutput' or output.logMonoTime != row.publication_ns or
      output.valid != row.valid or output.carOutput.actuatorsOutput.torque != row.reported_torque):
    raise ValueError('missing or mismatched recorded carOutput')
  applied_hash = ''
  if row.output_known:
    applied = read_applied(event)
    if ((applied.control_ns, applied.state_ns, applied.apply_ns, applied.carrier_frame, applied.carrier_observed_ns) !=
        (row.output_control_ns, row.output_state_ns, row.output_apply_ns, row.output_carrier_sequence, row.carrier_observed_ns) or
        applied.domain != 'normalized_torque' or applied.projection is None or f32(applied.applied) != row.reported_torque or
        f32(applied.projection.reported_torque) != row.reported_torque):
      raise ValueError('mismatched recorded steering evidence')
    applied_hash = applied_digest(applied)
  return replace(row, co_body_sha256=co_body(row.publication_ns, row.valid, output.carOutput.actuatorsOutput.to_dict()),
                 applied_sha256=applied_hash)


def write_consumption(parent, row):
  _carrier(parent,custom.StarPilotLateralState.schema)
  validate_consumption(row)
  _write(parent.init('feedbackConsumption'), row, _CON_FIELDS)


def read_consumption(parent):
  _carrier(parent,custom.StarPilotLateralState.schema)
  row = parent.feedbackConsumption
  if row.version == 0:
    return None
  return validate_consumption(CoConsumption(**_read(row,_CON)))
