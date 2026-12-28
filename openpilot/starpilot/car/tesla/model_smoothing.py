"""Pre-AP Model S: smooth the model's curvature request, with a matching lookahead.

The Pre-AP EPAS tracks angle commands closely, so model curvature noise (broadband, 2-10 Hz) shows as wheel twitch in
turns. 0.1 s is the value StarPilot uses for the Kona and Bolt; modeld and controlsd add it to the lateral delay.
"""

PREAP_FINGERPRINT = 'TESLA_MODEL_S_PREAP'
PREAP_SMOOTH_SECONDS = .1


def seconds(cp):
  if cp.brand == 'tesla' and cp.carFingerprint == PREAP_FINGERPRINT and not (cp.passive or cp.dashcamOnly or cp.notCar):
    return PREAP_SMOOTH_SECONDS
  return 0.
