"""Replay large-panel input through real widgets with graphics and effects isolated."""
from unittest.mock import patch


from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

from openpilot.starpilot.ui.raylib import rl

from openpilot.common.params import Params
from openpilot.selfdrive.ui.layouts.settings import device, software
from openpilot.selfdrive.ui.layouts.settings.settings import PanelType
from openpilot.starpilot.software.preferences import automatic_downloads
from openpilot.starpilot.ui import runtime_app
from openpilot.starpilot.ui.device_state import DeviceState
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.preview_home import reference_state
from openpilot.starpilot.ui.onroad_state import OnroadState, SpeedLimitObservation
from openpilot.starpilot.ui.settings_state import Destination, SettingsState
from openpilot.starpilot.ui.shell import ShellInput, ShellMode, ShellSnapshot
from openpilot.starpilot.ui.software_state import SoftwareState
from openpilot.starpilot.ui.tests.test_software_update import native_fixture
from openpilot.starpilot.ui.software_options import SoftwareOptions
from openpilot.system.ui.lib.application import gui_app, MouseEvent, MousePos
from openpilot.system.ui.widgets import DialogResult
from openpilot.system.ui.widgets import list_view
from openpilot.system.ui.widgets.label import Label


class NativeSettingsTests(unittest.TestCase):
  def setUp(self):
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(directory.cleanup)
    self.params = Params(directory.name)
    self.params.put('UpdaterState', 'idle', block=True)
    self.params.put('UpdaterAvailableBranches', 'SecretGoodStarPilot,Dom', block=True)
    self.params.put('GitBranch', 'SecretGoodStarPilot', block=True)
    self.offroad = True
    self.ui = NS(params=self.params, is_offroad=lambda: self.offroad, is_onroad=lambda: not self.offroad,
                 prime_state=NS(is_paired=lambda: False, start_onroad_fetch_window=Mock()), engaged=False, started=False, started_frame=0,
                 add_offroad_transition_callback=Mock())
    self.enterContext(patch.object(device, 'ui_state', self.ui))
    self.enterContext(patch.object(software, 'ui_state', self.ui))
    self.enterContext(patch.object(runtime_app, 'ui_state', self.ui))
    self.enterContext(patch.object(device, 'Params', return_value=self.params))
    self.enterContext(patch.object(gui_app, 'font', return_value=rl.Font()))
    self.enterContext(patch.object(gui_app, '_mouse_events', []))
    self.enterContext(patch.object(gui_app, '_show_touches', False))
    self.pushed = self.enterContext(patch.object(gui_app, 'push_widget'))
    self.enterContext(patch.object(list_view, 'measure_text_cached', return_value=rl.Vector2(100, 50)))
    self.enterContext(patch.object(list_view, 'gui_label'))
    self.enterContext(patch.object(list_view, 'HtmlRenderer', side_effect=lambda *a, **kw: Mock(elements=[], get_total_height=Mock(return_value=80))))
    self.enterContext(patch.object(Label, '_render'))
    self.enterContext(patch('openpilot.system.ui.widgets.device', NS(awake=True)))
    for name in ('draw_rectangle_rounded', 'draw_circle', 'draw_line', 'draw_text_ex', 'begin_scissor_mode', 'end_scissor_mode'):
      self.enterContext(patch.object(rl, name))
    self.enterContext(patch.object(rl, 'get_mouse_wheel_move', return_value=0))
    self.enterContext(patch.object(rl, 'get_frame_time', return_value=1 / 60))
    self.software = software.SoftwareLayout()
    self.update = self.software._direct_update = native_fixture(lambda: self.offroad)
    self.software._options = SoftwareOptions(self.update)
    self.device = device.DeviceLayout()
    self.bounds = rl.Rectangle(550, 25, 1560, 1030)
    self.snapshot = ShellSnapshot(ShellMode.SETTINGS, reference_state(), SettingsState(),
                                  OnroadState(False, False, None, None, SpeedLimitObservation()),
                                  device=DeviceState(offroad=False, available_actions=frozenset()),
                                  software=SoftwareState(available_actions=frozenset()))

  def event(self, panel, x, y, *, pressed=False, down=False, released=False, t=1):
    gui_app._mouse_events = [MouseEvent(MousePos(x, y), 0, pressed, released, down, t)]
    panel.render(self.bounds)
    gui_app._mouse_events = []

  def click(self, panel, item):
    panel.render(self.bounds)
    rect = item.get_right_item_rect(item.rect)
    point = rect.x + rect.width - 100, item.rect.y + 85
    if isinstance(item.action_item, list_view.DualButtonAction):
      button = item.action_item.left_button.rect
      point = button.x + button.width / 2, button.y + button.height / 2
    self.event(panel, *point, pressed=True, down=True)
    self.event(panel, *point, released=True, t=1.1)

  def test_desk_buttons_and_scrolling_use_native_widgets(self):
    with patch.object(self.update.owner, 'action') as signal:
      self.click(self.software, self.software._download_btn)
      self.assertEqual(signal.call_args.args[:2], ('check', {'action': 'check'}))
    self.assertEqual(sum(call.args[0] == "check" for call in signal.call_args_list), 1)
    with patch.object(self.software._options, 'branch') as chooser:
      self.click(self.software, self.software._branch_btn)
    chooser.assert_called_once()
    camera = next(item for item in self.device._scroller._items if item.title == 'Cabin Camera')
    with patch.object(device, 'CabinCameraDialog', return_value='camera'):
      self.click(self.device, camera)
    self.pushed.assert_called_with('camera')
    for panel in (self.software, self.device):
      with self.subTest(panel=type(panel).__name__):
        panel.show_event()
        panel.render(self.bounds)
        first = next(item for item in panel._scroller._items if item.is_visible)
        before = first.rect.y
        self.event(panel, 1000, 800, pressed=True, down=True)
        self.event(panel, 1000, 770, down=True, t=1.1)
        self.event(panel, 1000, 650, down=True, t=1.2)
        self.assertLess(first.rect.y, before)
        self.assertFalse(panel._scroller.scroll_panel.is_touch_valid())
        panel.hide_event()
        panel.show_event()
        self.assertEqual(panel._scroller.scroll_panel.offset, 0)

  def test_download_progress_is_only_on_the_download_control(self):
    self.update.operations['progress'] = {'stage': 'agnos', 'detail': 'Downloading AGNOS system', 'percent': 42}
    self.software._update_state()
    self.assertNotIn('Update Software', [getattr(item, 'title', '') for item in self.software._scroller._items])
    self.assertEqual(self.software._download_btn.action_item.value, 'Downloading AGNOS system (42%)')
    self.assertEqual(self.software._download_btn.title, 'Update')
    self.assertEqual(self.software._auto_updates_toggle.title, 'Automatic Updates')
    self.assertIsInstance(self.software._version_item.action_item, list_view.TextAction)
    self.assertEqual(self.software._auto_updates_toggle.description, 'Download and install while parked. Restarts automatically.')

  def test_current_other_branch_can_reopen_the_branch_input(self):
    self.update.operations['availableBranches'] = ['stable', 'testing', 'feature/example']
    self.update.draft_branch = 'feature/example'
    self.software._options.branch()
    dialog = self.pushed.call_args.args[0]
    self.assertEqual(dialog.options, ['Stable', 'Testing', 'feature/example', 'Other…'])
    self.assertEqual(dialog.current, 'feature/example')
    with patch('openpilot.system.ui.widgets.option_dialog.gui_label'), patch.object(dialog.scroller, 'render'), \
         patch.object(dialog.cancel_button, 'render'), patch.object(dialog.select_button, 'render'):
      dialog._render(self.bounds)
      self.assertFalse(dialog.select_button.enabled)
      dialog._on_option_clicked('Other…')
      dialog._render(self.bounds)
    self.assertTrue(dialog.select_button.enabled)
    with patch.object(gui_app, 'pop_widget'), patch.object(self.software._options, 'input') as input_field:
      dialog._set_result(DialogResult.CONFIRM)
    self.assertEqual(input_field.call_args.args[:2], ('Other branch name', 'feature/example'))
    self.update.draft_branch = 'stable'
    self.software._options.branch()
    dialog = self.pushed.call_args.args[0]
    self.assertEqual(dialog.current, 'Stable')
    self.assertEqual(dialog.options, ['Stable', 'Testing', 'Other…'])

  def test_update_row_keeps_check_enabled_when_no_update_is_available(self):
    from openpilot.starpilot.ui import starpilot_settings_adapter_large as adapter
    from openpilot.starpilot.ui.feature_settings_state import FeatureUiAction
    from openpilot.starpilot.ui.tests.test_feature_settings_visuals import fake_fonts
    pane = adapter.StarPilotSettingsAdapterLarge(self.software, fake_fonts(), 'Software', Mock())
    pane.show_event()
    pane._update_state()
    row = next(row for row in pane.snapshot().rows if row.key == str(id(self.software._download_btn)))
    self.assertEqual(row.actions, (('Check for updates', True), ('UPDATE', False)))
    with patch.object(self.update.owner, 'action') as submit:
      pane._emit(FeatureUiAction('action', row, 1))
      submit.assert_not_called()
      pane._emit(FeatureUiAction('action', row, 0))
      self.assertEqual(submit.call_args.args[:2], ('check', {'action': 'check'}))
      submit.reset_mock()
      self.update.status['updater']['targetChangeFound'] = True
      pane._update_state()
      row = next(row for row in pane.snapshot().rows if row.key == str(id(self.software._download_btn)))
      self.assertEqual(row.actions, (('Check for updates', True), ('UPDATE', True)))
      pane._emit(FeatureUiAction('action', row, 1))
      self.assertEqual(submit.call_args.args[:2], ('download', {'action': 'download', 'branch': self.update.branch}))

  def test_real_software_adapter_shows_description_and_opens_the_full_git_status(self):
    from openpilot.starpilot.ui import starpilot_settings_adapter_large as adapter
    from openpilot.starpilot.ui.feature_settings_state import FeatureUiAction
    from openpilot.starpilot.ui.tests.test_feature_settings_visuals import fake_fonts
    pane = adapter.StarPilotSettingsAdapterLarge(self.software, fake_fonts(), 'Software', Mock())
    pane.show_event()
    self.update.operations['reason'] = 'git fetch origin testing: full failure output'
    pane._update_state()
    rows = pane.snapshot().rows
    automatic = next(row for row in rows if row.key == str(id(self.software._auto_updates_toggle)))
    self.assertEqual(automatic.reason, 'Download and install while parked. Restarts automatically.')
    download = next(row for row in rows if row.key == str(id(self.software._download_btn)))
    pane._emit(FeatureUiAction('details', download))
    dialog = self.pushed.call_args.args[0]
    self.assertIsInstance(dialog, adapter.LiveSoftwareStatusDialog)
    self.assertIn('git fetch origin testing: full failure output', dialog.text)
    with patch.object(dialog, 'set_text') as update_text:
      self.update.operations['reason'] = 'git fetch origin testing: receiving objects 42%'
      dialog._update_state()
      self.assertIn('receiving objects 42%', update_text.call_args.args[0])
      dialog._update_state()
      update_text.assert_called_once()
      self.update.operations['reason'] = 'Update ready to install'
      dialog._update_state()
      self.assertIn('Update ready to install', update_text.call_args.args[0])

  def test_small_download_status_survives_button_initialization_and_refresh(self):
    from openpilot.selfdrive.ui.mici.layouts.settings.software import SoftwareActionButton
    with patch.object(gui_app, 'texture', return_value=rl.Texture()):
      button = SoftwareActionButton(self.update, 'download update', Mock(), lambda: True, lambda: self.update.operation_detail)
      self.update.operations['progress'] = {'stage': 'fetching', 'detail': 'Receiving objects: 42%'}
      button._update_state()
      self.assertEqual(button.value, 'Receiving objects: 42%')
      self.update.operations['progress']['detail'] = 'Downloaded update is ready to install.'
      button._update_state()
      self.assertEqual(button.value, 'Downloaded update is ready to install.')

  def test_small_download_uses_compact_progress_and_a_proportional_bar(self):
    from openpilot.selfdrive.ui.mici.layouts.settings.software import DownloadUpdateButton
    from openpilot.selfdrive.ui.mici.widgets.button import BigButton
    with patch.object(gui_app, 'texture', return_value=rl.Texture()):
      button = DownloadUpdateButton(self.update)
      self.update.operations['progress'] = {'stage': 'fetching', 'detail': 'Receiving objects: a long Git status', 'percent': 42}
      button._update_state()
      self.assertEqual(button.value, 'Downloading 42%')
      button.set_rect(rl.Rectangle(20, 30, 402, 180))
      with patch.object(BigButton, '_draw_content'), patch.object(rl, 'draw_rectangle_rounded') as draw:
        button._draw_content(30)
      track, fill = [call.args[0] for call in draw.call_args_list]
      self.assertAlmostEqual(fill.width, track.width * .42, places=4)
      self.assertGreaterEqual(track.y, 30 + 160)
      self.update.operations['progress'] = {'stage': 'agnos', 'detail': 'Starting operating system download', 'percent': None}
      button._update_state()
      self.assertEqual(button.value, 'Updating')
      self.assertIsNone(button.percent)
      self.update.operations['progress'] = {'stage': 'finalizing', 'detail': 'Copying many files', 'percent': 100}
      button._update_state()
      self.assertEqual(button.value, 'Preparing 100%')
      self.update.operations.update(progress={}, preparedCommit='a' * 40)
      button._update_state()
      self.assertEqual(button.value, 'Ready')
      self.assertIsNone(button.percent)
      self.update.error = 'A long Git command failed'
      button._update_state()
      self.assertEqual(button.value, 'Failed')

  def test_small_software_controls_have_no_extra_helper_rows(self):
    from openpilot.selfdrive.ui.mici.layouts.settings import software as compact
    with patch.object(compact, 'ui_state', self.ui), patch.object(gui_app, 'texture', return_value=rl.Texture()):
      panel = compact.SoftwareLayoutMici(self.update)
    from openpilot.starpilot.ui.umbra.menu_update import UpdateTile
    self.assertEqual(len(panel.controls), 8)
    self.assertEqual([item for item in panel.controls if isinstance(item, UpdateTile)], [panel.update_tile])
    assert panel.update_tile is not None
    self.assertEqual(panel.update_tile.get_text(), 'Check for updates')
    self.assertFalse(any(isinstance(item, compact.DownloadUpdateButton) for item in panel.controls))
    self.assertEqual(next(item for item in panel.controls if isinstance(item, compact.SoftwarePreferenceToggle)).get_text(), 'automatic updates')

  def test_small_branch_picker_marks_current_custom_branch_and_removes_it_after_switching(self):
    self.update.operations['availableBranches'] = ['stable', 'testing', 'feature/example']
    self.update.draft_branch = 'feature/example'
    with patch.object(gui_app, 'texture', return_value=rl.Texture()):
      options = SoftwareOptions(self.update, compact=True)
      options.branch()
      page = self.pushed.call_args.args[0]
      buttons = page._scroller._items
      self.assertEqual([button.get_text() for button in buttons], ['Stable', 'Testing', 'feature/example', 'Other…'])
      self.assertEqual(buttons[2].get_value(), '')
      self.assertTrue(buttons[2]._checked)
      self.assertFalse(buttons[0]._checked)
      self.assertFalse(buttons[2].enabled)
      self.assertTrue(buttons[3].enabled)
      self.update.draft_branch = 'stable'
      options.branch()
      buttons = self.pushed.call_args.args[0]._scroller._items
      self.assertEqual([button.get_text() for button in buttons], ['Stable', 'Testing', 'Other…'])
      self.assertFalse(buttons[0].enabled)
      self.assertTrue(buttons[0]._checked)

  def test_download_status_expands_when_the_status_text_is_tapped(self):
    self.update.operations['reason'] = 'git fetch origin testing: ' + 'long output ' * 20
    self.software._update_state()
    row = self.software._download_btn
    row.set_rect(rl.Rectangle(0, 0, 1560, 170))
    self.assertFalse(row.description_visible)
    row._handle_mouse_release(MousePos(100, 85))
    self.assertTrue(row.description_visible)
    self.assertIn('git fetch origin testing:', row.description)
    self.software._update_state()
    row._handle_mouse_release(MousePos(100, 85))
    self.assertFalse(row.description_visible)

  def test_restored_controls_and_confirmation_recheck(self):
    self.click(self.software, self.software._auto_updates_toggle)
    self.assertEqual(self.update.owner.action.call_args.args[:2], ('preferences',
      {'action': 'preferences', 'automaticDownloads': False, 'expectedAutomaticDownloads': True}))
    self.assertFalse(self.params.get_bool('DisableUpdates'))
    with patch.object(software.Path, 'read_text', return_value='example failure'), patch.object(software, 'ConfirmDialog') as dialog:
      self.software._on_error_log()
    self.assertEqual(dialog.call_args.args[0], 'example failure')
    with patch.object(device, 'ConfirmDialog') as dialog:
      self.device._reset_driver_monitoring_prompt()
    confirm = dialog.call_args.kwargs['callback']
    self.params.put_bool('IsRhdDetected', True, block=True)
    self.offroad = False
    confirm(DialogResult.CONFIRM)
    self.assertTrue(self.params.get_bool('IsRhdDetected'))
    self.offroad = True
    confirm(DialogResult.CANCEL)
    self.assertTrue(self.params.get_bool('IsRhdDetected'))
    self.params.put_bool('IsDriverViewEnabled', True, block=True)
    confirm(DialogResult.CONFIRM)
    self.assertTrue(self.params.get_bool('IsRhdDetected'))
    self.params.put_bool('IsDriverViewEnabled', False, block=True)
    confirm(DialogResult.CONFIRM)
    self.assertFalse(Path(self.params.get_param_path('IsRhdDetected')).exists())
    self.assertTrue(self.params.get_bool('OnroadCycleRequested'))

  def test_software_effects_recheck_native_offroad_state(self):
    with patch.object(software, 'ConfirmDialog') as dialog:
      self.software._on_uninstall()
    uninstall = dialog.call_args.kwargs['callback']
    with patch.object(self.software._options, 'choose') as dialog:
      self.software._on_select_branch()
    branch = dialog.call_args.args[3]
    self.params.put_bool('UpdateAvailable', True, block=True)
    self.offroad = False
    with patch.object(self.update.owner, 'action') as signal:
      self.software._on_download_update()
      self.software._on_auto_updates_toggle(False)
      uninstall(DialogResult.CONFIRM)
      branch('Dom')
    signal.assert_not_called()
    self.assertFalse(self.params.get_bool('DoReboot'))
    self.assertFalse(self.params.get_bool('DoUninstall'))
    self.assertFalse(self.params.get('UpdaterTargetBranch'))
    self.assertTrue(automatic_downloads(self.params))

  def test_native_leaf_input_cannot_also_emit_shell_requests(self):
    requests = []
    handler = ShellInput(Profile.LARGE, requests.append, native_panels=(Destination.DEVICE, Destination.SOFTWARE))
    for destination in (Destination.DEVICE, Destination.SOFTWARE):
      snapshot = replace(self.snapshot, selected=destination)
      handler.press(1980, 650, 1, snapshot)
      handler.move(1985, 650, 1.1, snapshot)
      handler.release(1985, 650, 1.2, snapshot)
    self.assertEqual(requests, [])
    handler.press(250, 160, 2, snapshot)
    handler.release(250, 160, 2.1, snapshot)
    self.assertEqual(requests[0].source, 'settings')

  def test_session_mounts_native_panels_inside_shared_rail(self):
    session = runtime_app.StarShellSession.__new__(runtime_app.StarShellSession)
    session.slc_actions = None
    session.profile = Profile.LARGE
    session.view = Mock()
    session.favorites = Mock()
    session.pip_warning = Mock()
    session.pip_renderer = Mock()
    session.notice = ''
    session.network_layer = None
    with patch.object(runtime_app, 'placed_at'), patch.object(self.update.owner, 'action') as signal, \
         patch.object(device, 'CabinCameraDialog', return_value='camera'):
      for destination, panel in ((Destination.DEVICE, self.device), (Destination.SOFTWARE, self.software)):
        with self.subTest(destination=destination):
          session.snapshot = Mock(return_value=replace(self.snapshot, selected=destination))
          session.settings_layer = Mock(side_effect=lambda dest, rect, panel=panel: panel.render(rect))
          session.render(ShellMode.SETTINGS, rl.Rectangle(0, 0, 2160, 1080))
          session.settings_layer.assert_called_once()
          self.assertEqual(session.view.render.call_args.args[0].selected, Destination.NETWORK)
          self.assertEqual(panel.rect.width, 1560)
          # Replay the page too: missing parked evidence must not swallow native desk touches.
          session.selected = destination
          emitted = Mock()
          session.input = ShellInput(Profile.LARGE, emitted, native_panels=runtime_app.NATIVE_SETTINGS_PANELS)
          page = runtime_app.StarShellPage(session, ShellMode.SETTINGS)
          item = (self.software._download_btn if destination == Destination.SOFTWARE else
                  next(item for item in self.device._scroller._items if item.title == 'Cabin Camera'))
          rect = item.get_right_item_rect(item.rect)
          point = MousePos(rect.x + rect.width - 100, item.rect.y + 85)
          if isinstance(item.action_item, list_view.DualButtonAction):
            button = item.action_item.left_button.rect
            point = MousePos(button.x + button.width / 2, button.y + button.height / 2)
          for pressed, released in ((True, False), (False, True)):
            gui_app._mouse_events = [MouseEvent(point, 0, pressed, released, pressed, 1)]
            page.render(rl.Rectangle(0, 0, 2160, 1080))
          gui_app._mouse_events = []
          emitted.assert_not_called()
    self.assertEqual(signal.call_args.args[:2], ('check', {'action': 'check'}))
    self.assertEqual(sum(call.args[0] == "check" for call in signal.call_args_list), 1)
    self.pushed.assert_called_once_with('camera')

  def test_layout_reuses_native_panels_and_preserves_galaxy_entry(self):
    toggles = NS(_scroller=NS(_items=[NS(title=str(index)) for index in range(9)]))
    panels = {PanelType.DEVICE: NS(instance=self.device), PanelType.SOFTWARE: NS(instance=self.software),
              PanelType.DEVELOPER: NS(instance=Mock()), PanelType.NETWORK: NS(instance=Mock()), PanelType.TOGGLES: NS(instance=toggles)}
    session = Mock()
    session.fonts.profile = Profile.LARGE

    def parent_init(layout):
      layout._layouts = {runtime_app.MainState.SETTINGS: NS(_panels=panels), runtime_app.MainState.ONROAD: Mock()}

    with patch.object(runtime_app.MainLayout, '__init__', parent_init), \
         patch.object(runtime_app, 'validate_runtime_fonts'), patch.object(runtime_app, 'validate_runtime_assets'), \
         patch.object(runtime_app, 'StarShellSession', return_value=session):
      layout = runtime_app.StarMainLayout()
    self.assertIs(layout._large_panels[Destination.DEVICE].panel, self.device)
    self.assertIs(layout._large_panels[Destination.SOFTWARE].panel, self.software)
    self.assertIs(layout._large_panels[Destination.TOGGLES].panel, toggles)
    self.assertEqual([item.title for item in toggles._scroller._items], [str(index) for index in range(9)])
    self.assertFalse(any(item.title == 'Right Hand Driving' for item in toggles._scroller._items),
                     'RHD belongs to the native toggle owner, not an inserted N/A placeholder')
    self.assertEqual(self.device._scroller._items[0].title, 'Galaxy')
    self.assertNotIn(self.device._power_off_btn, self.device._scroller._items)
    self.assertEqual(session.system_power_action, layout._system_power_action)
    galaxy = next(item for item in self.device._scroller._items if item.title == 'Galaxy')
    galaxy.callback()
    session.galaxy_flow.open_large.assert_called_once_with()

  def test_system_power_uses_native_confirmation_and_rechecks_before_effects(self):
    put_bool = self.params.put_bool
    self.enterContext(patch.object(self.params, 'put_bool', side_effect=lambda key, value: put_bool(key, value, block=True)))
    layout = runtime_app.StarMainLayout.__new__(runtime_app.StarMainLayout)
    layout._current_mode = runtime_app.MainState.SETTINGS
    layout.star = runtime_app.StarShellSession.__new__(runtime_app.StarShellSession)
    layout.star._mode = ShellMode.SETTINGS
    layout.star.selected = Destination.SYSTEM
    layout._panel_owner = Mock(return_value=self.device)
    self.enterContext(patch.object(layout, '_confirmed_offroad', side_effect=lambda: self.offroad))
    for index, key in enumerate(("DoReboot", "DoShutdown")):
      with self.subTest(key=key), patch.object(device, 'ConfirmDialog') as dialog:
        layout._system_power_action(index)
        confirm = dialog.call_args.kwargs['callback']
        confirm(DialogResult.CANCEL)
        self.assertFalse(self.params.get_bool(key))
        self.ui.engaged = True
        confirm(DialogResult.CONFIRM)
        self.assertFalse(self.params.get_bool(key))
        self.ui.engaged = False
        layout.star.selected = Destination.STAR
        confirm(DialogResult.CONFIRM)
        self.assertFalse(self.params.get_bool(key))
        layout.star.selected = Destination.SYSTEM
        layout.star.display_page = "display"
        confirm(DialogResult.CONFIRM)
        self.assertFalse(self.params.get_bool(key))
        layout.star.display_page = "system"
        layout._current_mode = runtime_app.MainState.HOME
        confirm(DialogResult.CONFIRM)
        self.assertFalse(self.params.get_bool(key))
        layout._current_mode = runtime_app.MainState.SETTINGS
        if index == 1:
          self.offroad = False
          confirm(DialogResult.CONFIRM)
          self.assertFalse(self.params.get_bool(key))
          self.offroad = True
        confirm(DialogResult.CONFIRM)
        self.assertTrue(self.params.get_bool(key))
    with patch.object(device, 'ConfirmDialog') as dialog:
      self.offroad = False
      layout._system_power_action(1)
      layout._system_power_action(-1)
      layout._system_power_action(2)
      dialog.assert_not_called()


if __name__ == '__main__':
  unittest.main()
