"""Select Card's existing native AOL observation and restriction handlers."""

from opendbc.car.ford.aol import (native_observation as ford_native_observation,
                                  temporary_restriction as ford_temporary_restriction)
from opendbc.car.honda.stock_aol import temporary_restriction as honda_temporary_restriction
from opendbc.car.hyundai.canfd_angle_aol import native_observation, temporary_restriction
from opendbc.car.mazda.stock_aol import (native_observation as mazda_native_observation,
                                         temporary_restriction as mazda_temporary_restriction)
from opendbc.car.rivian.stock_aol import (native_observation as rivian_native_observation,
                                          temporary_restriction as rivian_temporary_restriction)
from opendbc.car.tesla.preap.aol import (native_observation as preap_native_observation,
                                         temporary_restriction as preap_temporary_restriction)
from opendbc.car.volkswagen.stock_aol import native_observation as volkswagen_native_observation
from openpilot.starpilot.car.nissan.aol import (native_observation as nissan_native_observation,
                                                temporary_restriction as nissan_temporary_restriction)
from openpilot.starpilot.car.volkswagen.aol import temporary_restriction as volkswagen_temporary_restriction
from openpilot.starpilot.car.volvo.aol import (native_observation as volvo_native_observation,
                                               temporary_restriction as volvo_temporary_restriction)

from openpilot.starpilot.car.volkswagen.aol import qualified as qualified_volkswagen_aol
from opendbc.car.rivian.stock_aol import qualified as qualified_rivian_aol
from opendbc.car.mazda.stock_aol import admitted as qualified_mazda_aol  # GEN1 stock or marked GEN2 TI2
from opendbc.car.hyundai.canfd_angle_aol import qualified as qualified_angle_aol
from openpilot.starpilot.car.nissan.aol import qualified as qualified_nissan_aol
from openpilot.starpilot.car.volvo.aol import qualified as qualified_volvo_aol
from opendbc.car.honda.stock_aol import qualified as qualified_honda_stock_aol
from opendbc.car.tesla.preap.aol import qualified as qualified_tesla_preap
from openpilot.starpilot.car.ford.aol import qualified as qualified_ford_aol
from openpilot.starpilot.aol.vehicle import policy_for


def aol_configuration(card):
  cp = card.CP
  cached = getattr(card, '_aol_configuration', None)
  if cached is None or cached[0] is not cp:
    angle = qualified_angle_aol(cp, marked_only=True)
    ford = qualified_ford_aol(cp, marked_only=True)
    honda = qualified_honda_stock_aol(cp, marked_only=True)
    mazda = qualified_mazda_aol(cp, marked_only=True)
    preap = qualified_tesla_preap(cp, marked_only=True)
    volkswagen = qualified_volkswagen_aol(cp, marked_only=True)
    nissan = qualified_nissan_aol(cp, marked_only=True)
    rivian = qualified_rivian_aol(cp, marked_only=True)
    volvo = qualified_volvo_aol(cp, marked_only=True)
    owners = (angle, ford, honda, mazda, preap, volkswagen, rivian)
    handlers = native_handlers(card, volvo_aol=volvo, rivian_aol=rivian, volkswagen_aol=volkswagen,
                               nissan_aol=nissan, preap_aol=preap, mazda_aol=mazda, honda_aol=honda,
                               ford_aol=ford) if any(owners) or nissan or volvo else None
    cached = card._aol_configuration = (cp, (policy_for(cp), owners, handlers))
  return cached[1]


def native_handlers(card, *, volvo_aol: bool, rivian_aol: bool, volkswagen_aol: bool, nissan_aol: bool, preap_aol: bool,
                    mazda_aol: bool, honda_aol: bool, ford_aol: bool):
  # The caller determines permission. Honda's bound handler is only read if Honda wins.
  observe = (volvo_native_observation if volvo_aol else rivian_native_observation if rivian_aol else
             volkswagen_native_observation if volkswagen_aol else nissan_native_observation if nissan_aol else
             preap_native_observation if preap_aol else mazda_native_observation if mazda_aol else card.aol_honda_native_observation if honda_aol else
             ford_native_observation if ford_aol else native_observation)
  restrict = (volvo_temporary_restriction if volvo_aol else rivian_temporary_restriction if rivian_aol else
              volkswagen_temporary_restriction if volkswagen_aol else nissan_temporary_restriction if nissan_aol else
              preap_temporary_restriction if preap_aol else mazda_temporary_restriction if mazda_aol else honda_temporary_restriction if honda_aol else
              ford_temporary_restriction if ford_aol else temporary_restriction)
  return observe, restrict
