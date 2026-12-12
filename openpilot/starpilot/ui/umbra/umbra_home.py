"""Private offroad Umbra skin using native status icons and the existing Home input owner."""
from openpilot.starpilot.ui.home import HomeView
from openpilot.starpilot.ui.presentation import FontRole
from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import gui_app
from .umbra_motion import layers,END
from .menu_theme import skin,SECONDARY,INK
ICON_PURPLE=rl.Color(201,174,255,255)

def drive_label(started,parked,effective):
  if started or effective=='onroad':return 'Onroad'
  if parked:return 'Parked'
  if effective=='offroad':return 'Offroad'
  return 'State unavailable'

def home_gpu_state(session,home,started,now):
  # The parked owner reports UNCOMPILED for both an absent big selection and
  # an unavailable selected artifact. Preserve explicit faults and loading.
  if started or not home.gpu_present or home.gpu_state!='uncompiled':
    return home.gpu_state
  cached=getattr(session,'_home_gpu_selection',None)
  if cached is None or not 0<=now-cached[0]<1:
    from openpilot.starpilot.models.manager import ROOT,preferences
    from openpilot.starpilot.models.laboratory import configuration
    uses_gpu=bool(preferences(ROOT)['big'] or configuration(ROOT)['enabled'])
    session._home_gpu_selection=(now,uses_gpu)
  return 'uncompiled' if session._home_gpu_selection[1] else 'idle'

def install_home():
  def compact(self,state):
    def image(tex,x,y,w,h,tint):
      rl.draw_texture_pro(tex,rl.Rectangle(0,0,tex.width,tex.height),rl.Rectangle(x,y,w,h),rl.Vector2(0,0),0,tint)
    base,icons,logo=layers(getattr(self,'umbra_elapsed',END))
    if logo==255:
      rl.draw_texture(skin('umbra-rest'),0,0,rl.WHITE)
    else:
      rl.draw_rectangle(0,0,536,240,rl.BLACK)
      if logo:
        drift=12*(1-logo/255)
        image(skin('flash-eclipse'),267.5+drift,-87.5,455,227.5,rl.Color(255,255,255,round(153*logo/255)))
    self._text('StarPilot',FontRole.BRAND,23,22,10,ICON_PURPLE)
    version='  ·  '.join(v for v in (state.version,state.branch,state.commit_date) if v)
    def fit(text,size,width,x,y,role=FontRole.MEDIUM):
      while size>15 and self._measure(text,role,size).width>width:size-=1
      if self._measure(text,role,size).width>width:
        while text and self._measure(text+'…',role,size).width>width:text=text[:-1]
        text+='…'
      self._text(text,role,size,x,y,INK)
      return self._measure(text,role,size).width
    fit(version,18,234,157,14)
    def chevron(x,y):
      tip=rl.Vector2(x+5,y)
      rl.draw_line_ex(rl.Vector2(x,y-5),tip,2,ICON_PURPLE)
      rl.draw_line_ex(tip,rl.Vector2(x,y+5),2,ICON_PURPLE)
    if state.model_label:
      width=fit(state.model_label,36,326,21,47,FontRole.BOLD)
      chevron(30+round(width),68)
    width=fit(state.drive_label,23,172,23,94)
    if state.drive_menu_available:chevron(32+round(width),107)
    for x,title,tint,asset in ((8,'Settings',ICON_PURPLE,'icons_mici/settings.png'),(272,'Updates',SECONDARY,'icons_mici/settings/device/update.png')):
      image(gui_app.texture(asset,30,30),x+17,145,30,30,tint)
      self._text(title,FontRole.BOLD,25,x+60,143,INK)
    if base<255:
      rl.draw_rectangle(0,0,536,240,rl.Color(0,0,0,255-base))
    if not icons:return
    rl.rl_push_matrix()
    rl.rl_translatef(-62,0,0)
    try:self._compact_status_icons(state)
    finally:rl.rl_pop_matrix()
    if icons<255:
      rl.draw_rectangle(0,186,536,54,rl.Color(0,0,0,255-icons))
  HomeView._compact=compact
