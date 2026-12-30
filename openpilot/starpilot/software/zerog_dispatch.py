"""Call-through semantics for synchronous and asynchronous hooks. No device imports."""
from functools import wraps
import logging
from time import monotonic_ns

LOG = logging.getLogger("zerog.hooks")


def wrap(original, callback, settings, label, *, budget_ns=0, observe=None):
  enabled = True
  overruns = 0

  @wraps(original)
  def invoke(*args, **kwargs):
    nonlocal enabled, overruns, budget_ns
    if not enabled:
      return original(*args, **kwargs)
    called = False
    result = failure = None
    downstream = 0

    def next_call(*a, **kw):
      nonlocal called, result, failure, downstream
      if called:
        raise ValueError("A hook can call the next function only once")
      called = True
      if budget_ns:
        start = monotonic_ns()
      try:
        result = original(*a, **kw)
        return result
      except BaseException as error:
        failure = error
        raise
      finally:
        if budget_ns:
          downstream = monotonic_ns() - start

    if budget_ns:
      started = monotonic_ns()
    try:
      value = callback(next_call, settings, *args, **kwargs)
    except (Exception, SystemExit):
      if failure is not None:
        raise failure from None
      enabled = False
      LOG.exception("Bypassing failed ZeroG hook %s", label)
      # Never replay side effects when a wrapper fails after calling through.
      return result if called else original(*args, **kwargs)
    if failure is not None:
      raise failure
    if budget_ns:
      # Charge this handler only. A slow inner hook must not take the rest of the chain down.
      elapsed = monotonic_ns() - started - downstream
      overruns = overruns + 1 if elapsed >= budget_ns else 0
      if overruns == 3:
        # Optional means the target may be missing. Never switch controllers mid-drive.
        LOG.warning("Slow ZeroG hook %s (%d us exclusive)", label, elapsed // 1000)
        budget_ns = 0
    if observe is not None and called:
      try:
        observe(args, kwargs, result, value)
      except Exception:
        # Diagnostics must never affect a return value or cause a second call.
        pass
    return value

  return invoke


def wrap_async(original, callback, settings, label):
  enabled = True

  @wraps(original)
  async def invoke(*args, **kwargs):
    nonlocal enabled
    if not enabled:
      return await original(*args, **kwargs)
    called = False
    result = failure = None

    async def next_call(*a, **kw):
      nonlocal called, result, failure
      if called:
        raise ValueError("A hook can call the next function only once")
      called = True
      try:
        result = await original(*a, **kw)
        return result
      except BaseException as error:
        failure = error
        raise

    try:
      value = await callback(next_call, settings, *args, **kwargs)
    except (Exception, SystemExit):
      if failure is not None:
        raise failure from None
      enabled = False
      LOG.exception("Bypassing failed ZeroG hook %s", label)
      return result if called else await original(*args, **kwargs)
    if failure is not None:
      raise failure
    return value

  return invoke
