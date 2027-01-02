NAV_INFO = {
  'n16-nav': "comma's N16 with a route map added as an input. In replay on real turns it followed the driven line closely and braked early like a human. The first model to take the route map.",
  'hairpin': "comma's N16 nav model with its gas and brake retrained to ease off the brake and speed up through turns like a human driver. Steering is comma's original. Our recommended nav model.",
  'small-nav': "comma's experimental small nav model. Takes the route map without a Chestnut and sees more to the sides.",
  'spz_polaris_nav1': "An early test of Thuban 2 that steers by the route map, without a Chestnut. Gas and brake are Thuban 2's, and without a route it is Thuban 2.",
}
NAV_MODELS = frozenset(NAV_INFO)
STEERING_ONLY = frozenset({'spz_polaris_nav1'})
NAV_RECOMMENDED = 'hairpin'
NAV_LOCKED = "Turn on Experimental Navigation in Vehicle Settings first"


def nav_models_enabled() -> bool:
  """Whether the driver turned on feeding the route to these models."""
  from openpilot.common.params import Params
  from openpilot.starpilot.navigation.nav_model_feed import enabled
  try:
    return enabled(Params())
  except Exception:
    return False
