"""Driving Model settings for the compact and large StarPilot shells."""
from dataclasses import replace
import time

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.models.runtime import ModelStatusSource
from openpilot.starpilot.models.status import project_status
from openpilot.starpilot.ui.feature_settings_state import FeatureUiAction, feature_page_rows, feature_scroll
from openpilot.starpilot.ui.models_state import model_needs_gpu, model_toolbar, model_page, model_request, model_row_intent
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.settings_state import Destination
from openpilot.starpilot.ui.shell import ShellMode


class ModelSettingsRuntime:
  def model_snapshot(self):
    try:
      if self.model_source is None:
        self.model_source = ModelStatusSource(self.adapter.ui_state.params)
      status = self.model_source.snapshot()
    except Exception as error:
      if getattr(self, "_model_status_error", None) != repr(error):
        self._model_status_error = repr(error)
        cloudlog.exception("Driving model runtime status unavailable")
      status = project_status(None, None, None, None, time.monotonic_ns())
    try:
      data = self.model_manager_snapshot()
      if data is None:
        from openpilot.starpilot.ui.feature_settings_state import FeatureSettingsState
        return FeatureSettingsState(page="models", title="Model library", subtitle="Reading catalog…")
      return model_page(status, data, getattr(self, "model_page", "models"),
                        getattr(self, "model_filter", "installed"), getattr(self, "model_sort", "date"),
                        getattr(self, "model_size", "all"))
    except Exception as error:
      # Model status is optional diagnostics; UI remains usable without IPC. Log each new failure once, not per frame.
      if getattr(self, "_model_error", None) != repr(error):
        self._model_error = repr(error)
        cloudlog.exception("Driving Model page unavailable")
      fallback = model_page(status)
      if isinstance(error, PermissionError):
        return replace(fallback, title="Model storage unavailable", subtitle="Permission denied · Check model folder access")
      return fallback

  def _model_manager(self):
    if getattr(self, 'model_manager', None) is None:
      from openpilot.starpilot.models.manager import ModelManager
      self.model_manager = ModelManager(parked=self.confirmed_offroad, download_allowed=self.adapter.model_download_allowed, refresh_catalog=True)
    return self.model_manager

  def model_read_ready(self) -> bool:
    read = getattr(self, "_model_read", None)
    return read is not None and read.done()

  def model_manager_snapshot(self, fresh: bool = False):
    # The manager reads files and takes a lock; twice a second keeps download progress current.
    cached = getattr(self, "_model_data", None)
    now = time.monotonic()
    if not fresh and cached is not None and now - cached[0] < 0.5:
      return cached[1]
    manager = self._model_manager()
    if not fresh and self.profile == Profile.COMPACT:
      # Keep one read in flight. Repaints reuse the last complete catalog until it finishes.
      read = getattr(self, "_model_read", None)
      if read is None:
        from concurrent.futures import ThreadPoolExecutor
        if getattr(self, "_model_reader", None) is None:
          self._model_reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="model-list")
        read = self._model_read = self._model_reader.submit(manager.read_snapshot, *manager.prepare_snapshot())
      if not read.done():
        return cached[1] if cached else None
      self._model_read = None
      try:
        snapshot = read.result()
      except Exception:
        self._model_data = None
        raise
    else:
      self._model_read = None
      snapshot = manager.snapshot()
    self._model_data = (time.monotonic(), snapshot)
    return snapshot

  def model_manager_action(self, action, payload):
    try:
      return self._model_manager().action(action, payload)
    finally:
      self._model_read = self._model_data = None

  def _model_open(self, page: str) -> None:
    self.model_stack.append((self.model_page, self.model_scroll))
    self.model_page, self.model_scroll = page, 0
    if page.startswith("models:pick:"):
      self.model_filter = "installed"
    elif page == "models:catalog":
      self.model_filter = "all"
    self.input.cancel()

  def _models_ui(self, action: FeatureUiAction) -> None:
    if self._mode != ShellMode.SETTINGS or self.selected != Destination.DRIVING_MODEL:
      return
    state = self.model_snapshot()
    row = action.row
    if action.kind == "back":
      if getattr(self, "model_stack", None):
        self.model_page, self.model_scroll = self.model_stack.pop()
      else:
        self.selected = Destination.STAR
        self.model_scroll = 0
      self.input.cancel()
    elif action.kind == "scroll":
      self.model_scroll = feature_scroll(self.model_scroll, action.direction, len(state.rows), feature_page_rows(state))
    elif action.kind == "toolbar":
      self._model_option(action.direction)
    elif action.kind == "action" and row is not None:
      index = action.direction
      current = next((candidate for candidate in state.rows if candidate.key == row.key), None)
      # Catalog metadata can refresh during a tap. Recheck the model and pressed button, not its descriptive text.
      if (current is None or not current.available or not 0 <= index < min(len(row.actions), len(current.actions)) or
          not row.actions[index][1] or current.actions[index] != row.actions[index]):
        self._unavailable("model list changed; try again")
      elif row.key == "models:active" and index in (0, 1):
        self._model_open(("models:pick:small", "models:pick:big")[index])
      else:
        intent = model_row_intent(self.model_manager_snapshot(fresh=True), self.model_page, row.key, index)
        if intent is None or intent[0] != row.actions[index][0]:
          self._unavailable("model list changed; try again")
        else:
          self._model_do(*intent[1:])
    elif row is None or row not in state.rows:
      if action.kind == "details" and row is None:
        self._feature_details("models", action)
    elif action.kind == "open" and row.page.startswith("models:"):
      self._model_open(row.page)
    elif action.kind == "details":
      self._feature_details("models", action)
    elif row.key == "models:randomizer" and action.kind == "change":
      self._model_do("randomizer")
    self._snapshot_cache = None

  def _model_option(self, index: int) -> None:
    from openpilot.system.ui.lib.application import gui_app
    from openpilot.system.ui.widgets import DialogResult
    from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog
    settings = model_toolbar(self.model_page)
    if not 0 <= index < len(settings):
      return
    key, title, options = settings[index]
    page = self.model_page

    def chosen(result):
      if (result == DialogResult.CONFIRM and self._mode == ShellMode.SETTINGS and self.selected == Destination.DRIVING_MODEL and
          self.model_page == page):
        setattr(self, f"model_{key}", next(mode for mode, label in options if label == dialog.selection))
        self.model_scroll = 0
        self._snapshot_cache = None

    dialog = MultiOptionDialog(title, [label for _, label in options], dict(options)[getattr(self, f"model_{key}")], callback=chosen)
    self.input.cancel()
    gui_app.push_widget(dialog)

  def _poll_model_download(self, mode: ShellMode) -> None:
    pending = getattr(self, "_model_download_retry", None)
    if pending is None:
      return
    page, deadline, args = pending
    if (mode != ShellMode.SETTINGS or self.selected != Destination.DRIVING_MODEL or self.model_page != page or
        self.adapter.ui_state.started):
      self._model_download_retry = None
    elif time.monotonic() >= deadline:
      self._model_download_retry = None
      self._unavailable("Model downloads require confirmed offroad status")
    elif self.adapter.model_download_allowed():
      self._model_do(*args, retry=False)

  def _model_do(self, action: str, model_id: str = "", profile: str = "", confirmed: bool = False,
                small_only: bool = False, *, retry: bool = True) -> None:
    from openpilot.starpilot.models.manager import ModelDownloadOffroadError
    from openpilot.system.ui.lib.application import gui_app
    from openpilot.system.ui.widgets import DialogResult
    from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
    from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog
    self._model_download_retry = None
    data = self.model_manager_snapshot(fresh=True)
    model = next((m for m in data.get("models", ()) if m.get("value") == model_id), None)
    needs_gpu = model_needs_gpu(data, action, model)
    request = model_request(data, action, model_id, profile, allow_gpu=needs_gpu and confirmed and not small_only)
    if request is None:
      self._unavailable("model action; turn the vehicle off and try again")
      return
    if not confirmed and action == "download_all" and needs_gpu:
      small, all_models = "Small models only", "Include Chestnut (external GPU)"
      page = self.model_page

      def pick(result):
        if (result == DialogResult.CONFIRM and dialog.selection in (small, all_models) and
            self._mode == ShellMode.SETTINGS and self.selected == Destination.DRIVING_MODEL and self.model_page == page):
          self._model_do(action, confirmed=True, small_only=dialog.selection == small)

      dialog = MultiOptionDialog("Download models", [small, all_models], callback=pick)
      gui_app.push_widget(dialog)
      return
    if not confirmed and (action == "delete" or needs_gpu):
      def done(result):
        if result == DialogResult.CONFIRM and self._mode == ShellMode.SETTINGS and self.selected == Destination.DRIVING_MODEL:
          self._model_do(action, model_id, profile, True)
      name = model.get("label", model_id) if model else model_id
      question = (f"Delete {name}? Its downloaded files are removed." if action == "delete" else
                  "Download Chestnut models? They need an external GPU to run.")
      gui_app.push_widget(ConfirmDialog(question, "Delete" if action == "delete" else "Download", callback=done))
      return
    if small_only:
      request[1]["smallOnly"] = True
    try:
      result = self.model_manager_action(*request)
      self.notice, self.notice_until = result.get("message", "Saved"), time.monotonic() + 3.0
    except ModelDownloadOffroadError as error:
      if retry and not self.adapter.ui_state.started:
        self._model_download_retry = (self.model_page, time.monotonic() + 0.75, (action, model_id, profile, confirmed, small_only))
        self.notice, self.notice_until = "Waiting to confirm offroad status", time.monotonic() + 0.75
      else:
        self._unavailable(str(error))
    except (OSError, ValueError, RuntimeError) as error:
      self._unavailable(str(error))
    self._snapshot_cache = None
