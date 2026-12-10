"""Standalone 240x252 Horizon SLC card across 3X native and StarPort."""

from dataclasses import replace

import pytest

from openpilot.starpilot.ui.large_speed_geometry import (HORIZON_ACTIVE_HEIGHT, HORIZON_CARD_HEIGHT, HORIZON_CARD_PAD_Y,
                                                         HORIZON_CARD_WIDTH, HORIZON_US_OUTLINE)
from openpilot.starpilot.ui.onroad_customization import default_document, validate_document
from openpilot.starpilot.ui.onroad_state import (ObservationKind, OnroadInput, SpeedLimitObservation, horizon_card,
                                                 slc_controls, speed_limit_bounds)
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.stop_sign_widget import stop_sign_bounds
from openpilot.starpilot.ui.tests.test_slc_ui_actions import state, tap_sign

VIEWPORT = 2160.


def horizon_state(*, pending=False, prompt=False, sources=False, separate=False, horizon_layout=True, **card):
  document = default_document()
  if not horizon_layout:
    document['layouts']['large']['cruise_limits'].update(x=88, y=75)
  document['layouts']['large']['cruise_limits'].update(card)
  if horizon_layout and card.get('scale') == 150 and 'x' not in card:
    document['layouts']['large']['cruise_limits']['x'] = 1770
  if sources:
    document['speedSources'] = True
    document['speedSourcesCard'] = separate
  current = replace(state(pending=pending), customization=validate_document(document),
                    horizon_layout=horizon_layout, viewport_width=VIEWPORT)
  if prompt:
    touch = OnroadInput(lambda _: None, Profile.LARGE)
    tap_sign(touch, current)
    current = touch.present(current)
    assert current.slc_prompt_open
  return current


def inside(inner, outer, slack=1e-6):
  return (outer[0] - slack <= inner[0] and outer[1] - slack <= inner[1] and
          inner[2] <= outer[2] + slack and inner[3] <= outer[3] + slack)


def card_box(card):
  x, y, width, height = card.rect
  return x, y, x + width, y + height


CARDS = [{}, {'scale': 50}, {'scale': 150}, {'opacity': 60}, {'x': 700, 'y': 120}, {'x': 700, 'y': 120, 'scale': 75}]


@pytest.mark.parametrize('card', CARDS)
@pytest.mark.parametrize('horizon_layout', [True, False])
def test_every_large_card_uses_the_horizon_design(card, horizon_layout):
  current = horizon_state(horizon_layout=horizon_layout, **card)
  assert speed_limit_bounds(Profile.LARGE, current) == horizon_card(current).slot


def test_3x_default_and_starport_anchors():
  card = horizon_card(horizon_state(horizon_layout=True))
  bounds = speed_limit_bounds(Profile.LARGE, horizon_state(horizon_layout=True))
  assert bounds is not None
  left, upper, right, lower = bounds
  right_margin = (HORIZON_CARD_WIDTH - HORIZON_US_OUTLINE[0]) / 2
  assert (card.rect[0] + card.rect[2], card.rect[1]) == (VIEWPORT - 80 + right_margin, 76 - HORIZON_CARD_PAD_Y)
  assert (card.rect[2], card.rect[3]) == pytest.approx((HORIZON_CARD_WIDTH, HORIZON_CARD_HEIGHT))
  assert upper == pytest.approx(76)
  assert right - left == pytest.approx(HORIZON_CARD_WIDTH)
  assert lower - upper == pytest.approx(HORIZON_ACTIVE_HEIGHT)

  starport = horizon_card(horizon_state(horizon_layout=False))
  assert starport.rect == pytest.approx((88, 75, HORIZON_CARD_WIDTH, HORIZON_CARD_HEIGHT))
  assert starport.slot == pytest.approx((88, 75 + HORIZON_CARD_PAD_Y, 88 + HORIZON_CARD_WIDTH,
                                         75 + HORIZON_CARD_PAD_Y + HORIZON_ACTIVE_HEIGHT))


@pytest.mark.parametrize('card', CARDS)
def test_notice_and_prompt_buttons_keep_constant_width_and_stack_inside_card(card):
  rest_w = horizon_card(horizon_state(**card)).rect[2]
  notice = horizon_state(pending=True, **card)
  notice_card = horizon_card(notice)
  bounds = speed_limit_bounds(Profile.LARGE, notice)
  assert notice_card.rect[2] == pytest.approx(rest_w)
  assert inside(bounds, card_box(notice_card))
  opened = horizon_state(pending=True, prompt=True, **card)
  opened_card = horizon_card(opened)
  bounds = speed_limit_bounds(Profile.LARGE, opened)
  assert opened_card.rect[2] == pytest.approx(rest_w)
  assert inside(bounds, card_box(opened_card))
  controls = slc_controls(Profile.LARGE, opened)
  assert len(controls) == 2
  assert controls[0].bounds[3] < controls[1].bounds[1]
  for control in controls:
    assert inside(control.bounds, bounds)


def test_limit_unavailable_hides_empty_card_and_keeps_sources():
  no_limit = SpeedLimitObservation(kind=ObservationKind.UNKNOWN, source='none')
  assert not horizon_card(replace(horizon_state(), speed_limit=no_limit)).visible
  assert not horizon_card(replace(horizon_state(horizon_layout=False), speed_limit=no_limit)).visible
  with_sources = horizon_card(replace(horizon_state(sources=True, opacity=40), speed_limit=no_limit))
  assert with_sources.visible and with_sources.slot is None
  assert with_sources.sources is not None and with_sources.rect[3] == pytest.approx(76)


@pytest.mark.parametrize('separate', [False, True])
def test_sources_row_sits_under_the_sign(separate):
  card = horizon_card(horizon_state(sources=True, separate=separate, opacity=40))
  assert card.sources is not None and card.slot is not None
  x, y, width, _ = card.sources
  assert y >= card.slot[3] + HORIZON_CARD_PAD_Y - 1e-6
  assert (y >= card.rect[1] + card.rect[3]) == separate
  assert x + width <= VIEWPORT - 80 + 28 + 1e-6


@pytest.mark.parametrize('card', CARDS)
@pytest.mark.parametrize('horizon_layout', [True, False])
def test_stop_sign_sits_beside_the_card_on_the_road_side(card, horizon_layout):
  current = replace(horizon_state(horizon_layout=horizon_layout, **card), stop_sign_observed_ns=1)
  left, _, size, _ = stop_sign_bounds(Profile.LARGE, current)
  x, _, right, _ = card_box(horizon_card(current))
  if (x + right) / 2 > VIEWPORT / 2:
    assert left + size <= x
  else:
    assert left >= right
  assert 0 <= left and left + size <= VIEWPORT


def test_scale_and_opacity_work_across_range():
  document = default_document()
  document['layouts']['large']['cruise_limits'].update(x=1770, scale=150, opacity=45)
  validated = validate_document(document)['layouts']['large']['cruise_limits']
  assert (validated['scale'], validated['opacity']) == (150, 45)
  assert 'size' not in validated
