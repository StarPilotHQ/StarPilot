"""Compact Power choices retain the owner's Select then Save contract."""

from .menu_rows import ReadingPage, ModelPair
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import DialogResult


class Decision(ReadingPage):
  def __init__(self, title, confirm_text, callback=None):
    super().__init__()
    self.callback = callback
    self._scroller.add_widgets([GreyBigButton(title, ''), self.actions(confirm_text)])

  def actions(self, label, enabled=True):
    cancel = BigButton('Cancel', '')
    ok = BigButton(label, '')
    cancel.set_click_callback(lambda: self.finish(DialogResult.CANCEL))
    ok.disabled_reason = "Already selected. Choose another option."
    ok.set_enabled(enabled)
    ok.set_click_callback(lambda: self.finish(DialogResult.CONFIRM))
    return ModelPair((cancel, ok), ('Cancel', label))

  def finish(self, result):
    if gui_app.get_active_widget() is self:
      gui_app.pop_widget()
      if self.callback:
        self.callback(result)


class Choices(Decision):
  def __init__(self, title, options, current='', callback=None):
    ReadingPage.__init__(self)
    self.callback = callback
    self.current = self.selection = current
    self.options = options
    self.title = title
    self.build()

  def choose(self, value):
    if gui_app.get_active_widget() is self:
      self.selection = value
      self.build()
      self._scroller.scroll_panel.set_offset(0)

  def build(self):
    cards = [GreyBigButton(self.title, self.selection), self.actions('Select', self.selection != self.current)]
    for value in self.options:
      item = BigButton(value, 'Selected' if self.selection == value else '')
      item.set_click_callback(lambda v=value: self.choose(v))
      cards.append(item)
    self._scroller.items.clear()
    self._scroller.add_widgets(cards)
