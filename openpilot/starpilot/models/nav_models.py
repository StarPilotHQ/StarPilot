NAV_INFO = {
  'n16': "comma's N16 with a route map added as an input. In replay on real turns it followed the driven line closely and braked early like a human. The first model to take the route map.",
  'n16s': "N16 Nav with Springbok's driving fixes carried over. It plans almost the same as N16 Nav, with its turn commands a bit closer to Springbok's. Experimental.",
  'n16t': "N16 Nav S with its speed head retrained to ease off the brake and keep moving through a turn, the way you drive it. Experimental.",
  'springbock_nav': "Springbok with a route map transplanted in (candidate 3). In replay it follows the driven line into turns about as well as N16 Nav and brakes the least of the nav models just before a turn.",
}
NAV_MODELS = frozenset(NAV_INFO)
