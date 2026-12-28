NAV_INFO = {
  'n16': "comma's N16 with a route map added as an input. In replay on real turns it followed the driven line closely and braked early like a human. The first model to take the route map.",
  'n16s': "N16 Nav with Springbok's driving fixes carried over. It plans almost the same as N16 Nav, with its turn commands a bit closer to Springbok's. Experimental.",
  'n16t': "N16 Nav with its driving retrained to ease off the brake and speed up through turns like a human driver. It follows the route the same way N16 Nav does.",
  'n16u': "comma's N16 nav model with its gas and brake retrained to ease off the brake and speed up through turns like a human driver. Steering is comma's original. Our recommended nav model.",
  'springbock_nav': "Springbok with a route map transplanted in (candidate 3). It follows the driven line into turns well and carries more speed through them than stock Springbok.",
}
NAV_MODELS = frozenset(NAV_INFO)
NAV_RECOMMENDED = 'n16u'
NAV_LOCKED = "Turn on Experimental Navigation in Vehicle Settings first"


def nav_models_enabled() -> bool:
  """Whether the driver turned on feeding the route to these models."""
  from openpilot.common.params import Params
  from openpilot.starpilot.navigation.nav_model_feed import enabled
  try:
    return enabled(Params())
  except Exception:
    return False
