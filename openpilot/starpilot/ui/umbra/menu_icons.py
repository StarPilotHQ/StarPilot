"""Small, original one-color glyphs in a 24-unit drawing grid."""

import re
from functools import lru_cache
from .menu_theme import rl, ICON_PURPLE

# Each stroke is a polyline. Shared nouns can carry a distinct action or quantity.
SHAPES = {
  'road': '3,21 8,4;21,21 16,4;12,18 12,15;12,11 12,8',
  'car': '2,16 3,12 6,7 18,7 21,12 22,16 22,19 2,19 2,16;4,12 20,12;5,16 7,16;17,16 19,16',
  'book': '2,5 8,4 12,7 16,4 22,5 22,19 16,18 12,21 8,18 2,19 2,5;12,7 12,21',
  'chip': '5,5 19,5 19,19 5,19 5,5;2,8 5,8;2,15 5,15;19,8 22,8;19,15 22,15;8,2 8,5;15,2 15,5',
  'key': '3,12 3,7 6,4 11,4 14,7 14,12 21,19 18,22 15,19 16,17 13,16 11,14 6,15 3,12;7,8 8,8',
  'cloud': '3,18 2,14 5,10 8,10 10,5 16,4 19,7 19,10 22,12 22,16 19,19 5,19 3,18',
  'stick': '3,18 8,16 17,16 21,18 21,21 3,21 3,18;12,16 12,9;9,5 12,3 15,5 15,8 12,10 9,8 9,5',
  'switch': '3,8 19,8 15,4;21,16 5,16 9,20',
  'save': '3,3 17,3 21,7 21,21 3,21 3,3;7,3 7,10 16,10 16,3;7,21 7,15 17,15 17,21',
  'clock': '12,2 18,4 22,10 21,16 17,21 10,22 5,19 2,13 3,7 7,3 12,2;12,6 12,12 16,15',
  'display': '2,4 22,4 22,17 2,17 2,4;12,17 12,21;7,21 17,21',
  'radio': '2,8 7,5 12,4 17,5 22,8;5,12 8,10 12,9 16,10 19,12;8,16 12,14 16,16;11,20 13,20',
  'bluetooth': '6,6 18,17 12,22 12,2 18,7 6,18',
  'pair': '3,14 3,10 8,5 11,5 14,8;10,16 13,19 16,19 21,14 21,10;8,15 16,7',
  'plug': '7,2 7,8;17,2 17,8;4,8 20,8 20,12 19,15 16,17 8,17 5,15 4,12 4,8;12,17 12,20 14,22 20,22',
  'shield': '12,2 21,6 20,14 16,19 12,22 8,19 4,14 3,6 12,2',
  'speed': '3,19 2,13 4,8 8,4 14,3 19,6 22,12 21,19;12,14 16,8',
  'branch': '6,2 6,22;6,15 16,10 17,4;14,6 17,3 20,6',
  'cross': '4,10 10,10 10,4 14,4 14,10 20,10 20,14 14,14 14,20 10,20 10,14 4,14 4,10',
  'sliders': '2,5 22,5;8,2 8,8;2,12 22,12;16,9 16,15;2,19 22,19;10,16 10,22',
  'camera': '2,8 7,8 9,5 15,5 17,8 22,8 22,20 2,20 2,8;9,11 14,11 16,14 14,17 10,17 8,14 9,11',
  'mic': '9,4 12,2 15,4 15,12 12,15 9,12 9,4;5,10 5,13 8,17 12,18 16,17 19,13 19,10;12,18 12,22',
  'lamp': '6,13 5,9 7,5 11,3 15,3 19,7 19,12 15,16 15,18 9,18 9,16 6,13;9,21 15,21',
  'battery': '2,7 19,7 19,9 22,9 22,15 19,15 19,17 2,17 2,7;6,10 6,14;10,10 10,14',
  'sound': '2,10 7,10 13,5 13,19 7,14 2,14 2,10;16,8 19,11 19,14 16,17',
  'eye': '2,12 6,7 12,5 18,7 22,12 18,17 12,19 6,17 2,12;10,10 14,10 14,14 10,14 10,10',
  'compass': '12,2 22,12 12,22 2,12 12,2;9,15 11,10 16,8 13,14 9,15',
  'download': '12,2 12,15;6,10 12,16 18,10;3,17 3,21 21,21 21,17',
  'wrench': '3,19 12,10 12,6 15,3 20,2 17,7 18,9 22,6 21,11 17,14 14,14 6,22 3,19',
  'wheel': '12,2 19,5 22,12 19,19 12,22 5,19 2,12 5,5 12,2;3,10 9,11 12,15 15,11 21,10;12,15 12,22',
  'person': '9,5 12,3 15,5 15,9 12,11 9,9 9,5;3,21 4,17 8,14 16,14 20,17 21,21',
  'curve': '3,22 4,15 7,10 15,7 17,4 17,2;12,22 12,17 15,14 20,11 22,7',
  'star': '12,2 15,9 22,12 15,15 12,22 9,15 2,12 9,9 12,2',
  'grid': '2,3 10,3 10,11 2,11 2,3;14,3 22,3 22,11 14,11 14,3;2,15 10,15 10,22 2,22 2,15;14,15 22,15 22,22 14,22 14,15',
}
RULES = [
  ('ssh|password', 'key'),
  ('pair|connect|tether', 'pair'),
  ('bluetooth', 'bluetooth'),
  ('network|cellular|wi-fi|roaming|esim|apn', 'radio'),
  ('cloud', 'cloud'),
  ('joystick', 'stick'),
  ('save|remember', 'save'),
  ('takes effect|timeout|time|delay', 'clock'),
  ('camera|preview', 'camera'),
  ('mic audio', 'mic'),
  ('vehicle|lead|car model', 'car'),
  ('developer|debug|compiled|gpu|model', 'chip'),
  ('guide|terms|catalog|library|info', 'book'),
  ('force|change|switch|mode', 'switch'),
  ('safe|privacy|warning|alert', 'shield'),
  ('speed|limit|mph|accel|brak', 'speed'),
  ('branch|update|restore', 'branch'),
  ('light|brightness', 'lamp'),
  ('power|voltage', 'battery'),
  ('sound|prompt|tone', 'sound'),
  ('monitor|visual|view', 'eye'),
  ('navigat|turn-by-turn', 'compass'),
  ('download|install', 'download'),
  ('steer|wheel|torque', 'wheel'),
  ('personal|driver|profile', 'person'),
  ('curve|corner', 'curve'),
  ('display|screen', 'display'),
  ('favorite|galaxy', 'star'),
  ('calibrat|tool|tune', 'wrench'),
  ('widget|system', 'grid'),
  ('lane|road|lateral|driving|longitudinal', 'road'),
]


@lru_cache(512)
def shape(label):
  label = label.lower()
  return next((noun for pattern, noun in RULES if re.search(pattern, label)), 'sliders')


@lru_cache(128)
def strokes(noun):
  return [[tuple(map(int, p.split(','))) for p in stroke.split()] for stroke in SHAPES[noun].split(';')]


def glyph(noun, x, y, size, color=ICON_PURPLE):
  scale = size / 24
  for line in strokes(noun):
    for (ax, ay), (bx, by) in zip(line, line[1:], strict=False):
      rl.draw_line_ex(rl.Vector2(x + ax * scale, y + ay * scale), rl.Vector2(x + bx * scale, y + by * scale), max(1.4, 1.65 * scale), color)


# Specific verbs/nouns take precedence over the broad setting family.
EXACT = {
  'reduce border animations': ('orbit', 'forward'),
  'turn off border animations': ('orbit', 'slash'),
  'reported vehicle': ('car', 'signal'),
  'change vehicle': ('car', 'swap'),
  'vehicle settings': ('car', 'adjust'),
  'saved selection': ('save', 'check'),
  'takes effect': ('clock', 'check'),
  'pair a device': ('pair', 'plus'),
  'ssh keys': ('key', 'terminal'),
  'cloud provider': ('cloud', 'pick'),
  'joystick debug mode': ('stick', 'scope'),
  'ui debug mode': ('display', 'terminal'),
  'alpha longitudinal': ('road', 'forward'),
  'always hold enhanced stops': ('shield', 'pause'),
  'navigation (alpha)': ('compass', 'plus'),
  'disable cellular': ('radio', 'slash'),
  'download model': ('download', 'chip'),
  'device tools': ('wrench', ''),
  'driving controls': ('sliders', ''),
  'preferences': ('person', 'adjust'),
  'driving model': ('chip', 'road'),
  'driving': ('road', ''),
  'device': ('display', 'chip'),
  'modes & profiles': ('person', 'swap'),
  'wheel & vehicle': ('wheel', 'car'),
  'visuals': ('eye', ''),
  'connections': ('plug', ''),
  'updates': ('download', ''),
  'system': ('grid', 'chip'),
  'galaxy': ('star', ''),
  'local galaxy': ('star', 'radio'),
  'remote galaxy': ('star', 'cloud'),
  'wi-fi & cellular': ('radio', ''),
  'pair to connect': ('pair', 'cloud'),
  'developer': ('wrench', 'terminal'),
}
SHAPES.update(
  {
    'orbit': '12,3 17,3 21,7 21,17 17,21 7,21 3,17 3,7 6,4;3,4 7,3 7,7',
    'check': '3,12 9,18 21,5',
    'swap': SHAPES['switch'],
    'adjust': SHAPES['sliders'],
    'terminal': '3,6 9,12 3,18;12,19 22,19',
    'signal': '3,18 3,21;9,13 9,21;15,8 15,21;21,3 21,21',
    'pick': '3,8 12,17 21,8',
    'plus': '12,3 12,21;3,12 21,12',
    'pause': '7,3 7,21;17,3 17,21',
    'scope': '4,4 20,4 20,20 4,20 4,4;8,12 16,12;12,8 12,16',
    'forward': '3,12 19,12;13,5 20,12 13,19',
    'slash': '3,21 21,3',
  }
)


@lru_cache(512)
def design(label):
  key = ' '.join(label.lower().split())
  if key in EXACT:
    return EXACT[key]
  base = re.sub(r' [−+\-]$', '', key)
  if base in EXACT:
    return EXACT[base]
  if speed := re.match(r'^(\d+).*mph', key):
    return 'speed', '#' + speed[1]
  words = re.findall(r'[a-z]+|[0-9]+', key)
  noun = shape(key)
  qualifier = next(
    (
      b
      for a, b in [
        ('reset', 'swap'),
        ('pause', 'pause'),
        ('enable', 'check'),
        ('disable', 'slash'),
        ('add', 'plus'),
        ('show', 'eye'),
        ('manual', 'wrench'),
        ('adjust', 'adjust'),
        ('automatic', 'clock'),
        ('download', 'download'),
      ]
      if a in words
    ),
    '',
  )
  return noun, qualifier


def draw_label(label, x, y, size, ink):
  image = texture(label, round(size))
  rl.draw_texture(image, round(x), round(y), ink)


@lru_cache(384)
def texture(label, size=64):
  from PIL import Image, ImageDraw

  noun, mark = design(label)
  scale = 4
  side = size * scale
  im = Image.new('RGBA', (side, side))
  d = ImageDraw.Draw(im)
  ink = (255, 255, 255, 255)

  def layer(shape, offset, extent, accent=False):
    def point(x, y):
      return ((offset + x * extent / 24) * side, (offset + y * extent / 24) * side)

    width = round(max(1.3 if accent else 1.65, size * extent * (0.093 if accent else 0.085)) * scale)

    def dot(x, y, r):
      d.ellipse((x - r, y - r, x + r, y + r), fill=ink)

    if shape == 'radio':
      # Two arcs and a dot remain distinct even in the small corner badge.
      for radius in (12, 7):
        d.arc((*point(12 - radius, 20 - radius), *point(12 + radius, 20 + radius)), 222, 318, fill=ink, width=width)
      dot(*point(12, 19), width * 0.6)
      return
    for line in strokes(shape):
      points = [point(x, y) for x, y in line]
      d.line(points, fill=ink, width=width, joint='curve')
      # Smooth joins and caps before reducing to the exact display size.
      for x, y in points:
        dot(x, y, (width - 1) / 2)

  layer(noun, 0.025, 0.70 if mark else 0.94)
  if mark.startswith('#'):
    from PIL import ImageFont
    from openpilot.system.ui.lib.application import FONT_DIR

    face = ImageFont.truetype(str(FONT_DIR / 'Inter-Bold.ttf'), round(side * 0.39))
    d.text((side * 0.51, side * 0.56), mark[1:], font=face, fill=ink, anchor='lt')
  elif mark:
    layer(mark, 0.52, 0.46, True)
  from .menu_theme import upload_image

  return upload_image(im.resize((size, size), Image.Resampling.LANCZOS))


SHAPES.update(
  {
    'up': '4,16 12,8 20,16',
    'down': '4,8 12,16 20,8',
    'left': '16,4 8,12 16,20',
    'right': '8,4 16,12 8,20',
    'stop': '7,2 17,2 22,7 22,17 17,22 7,22 2,17 2,7 7,2',
    'play': '6,3 21,12 6,21 6,3',
    'film': '2,4 22,4 22,20 2,20 2,4;6,4 6,20;18,4 18,20;2,9 6,9;18,14 22,14',
    'fork': '5,21 5,4;5,15 18,9 18,3',
    'flag': '5,22 5,3 20,3 16,8 20,12 5,12',
    'bell': '3,17 6,13 6,9 8,5 12,3 16,5 18,9 18,13 21,17 3,17;9,20 12,22 15,20',
    'level': '2,18 7,18 7,13 12,13 12,8 17,8 17,3 22,3',
    'gap': '2,5 2,19;22,5 22,19;5,12 19,12;8,9 5,12 8,15;16,9 19,12 16,15',
    'trend': '2,17 7,17 10,6 14,20 17,10 22,10',
    'layers': '2,8 12,3 22,8 12,13 2,8;2,13 12,18 22,13;3,17 12,22 21,17',
    'spark': '13,2 5,14 11,14 10,22 20,9 14,9 15,2',
    'palette': '5,5 10,2 17,4 21,9 21,13 15,13 14,16 17,19 15,22 8,20 3,16 2,11 5,5;7,8 8,8;12,6 13,6;16,8 17,8',
    'flagcheck': '4,22 4,3 21,3 21,15 4,15;4,9 21,9;10,3 10,15;16,3 16,15',
    'rain': '3,9 8,4 14,4 19,9;7,13 4,18;13,13 10,18;19,13 16,18',
    'folder': '2,5 9,5 12,8 22,8 22,20 2,20 2,5',
    'port': '3,6 21,6 21,15 17,15 17,19 7,19 7,15 3,15 3,6;7,8 7,11;12,8 12,11;17,8 17,11',
    'wheelhand': '3,20 3,11 6,11 9,15 9,5 12,3 14,5 14,10 20,10 22,13 20,21 6,21 3,20',
    'snow': '12,2 12,22;3,7 21,17;3,17 21,7',
    'dots': '3,6 6,6;10,12 13,12;18,18 21,18',
    'moon': '18,3 12,4 7,8 6,14 9,18 16,19 21,16 18,21 11,22 5,19 2,13 3,7 8,3 13,2 18,3',
    'leaf': '3,19 4,10 9,5 21,3 19,14 13,19 3,19;3,21 15,9',
    'lock': '5,11 19,11 19,21 5,21 5,11;8,11 8,6 11,3 14,3 17,6 17,11',
    'reset': '3,10 6,5 12,3 18,5 21,11 19,17 14,20 8,19;2,4 2,11 9,11',
    'target': '3,3 8,3;3,3 3,8;16,3 21,3 21,8;21,16 21,21 16,21;8,21 3,21 3,16;9,12 15,12;12,9 12,15',
    'page': '4,2 15,2 21,8 21,22 4,22 4,2;15,2 15,8 21,8;8,12 17,12;8,16 15,16',
    'trash': '3,6 21,6;7,6 8,21 17,21 18,6;9,3 15,3',
    'sync': '3,10 7,5 15,5 20,9;21,3 21,10 14,10;21,14 17,19 9,19 4,15;3,21 3,14 10,14',
    'cameraeye': '2,12 8,7 16,7 22,12 16,17 8,17 2,12;10,10 14,10 14,14 10,14 10,10',
    'hist': '3,21 3,13 7,13 7,21;10,21 10,7 14,7 14,21;17,21 17,2 21,2 21,21',
  }
)
# Explicit noun/modifier pairs let adjacent controls remain distinguishable at a glance.
GROUP_DESIGNS = {
  'person': {
    'driving personality': 'wheel',
    'driving personalities': 'layers',
    'aggressive personality': 'spark',
    'standard personality': 'road',
    'relaxed personality': 'leaf',
    'traffic personality': 'car',
    'aggressive': 'forward',
    'standard': 'check',
    'relaxed': 'moon',
    'traffic profile': 'stop',
    'reset profile to default': 'reset',
    'hide personality alerts': 'slash',
    'distracted driver': 'eye',
  },
  'car': {
    'lead vehicle': 'target',
    'stopped lead': 'stop',
    'slower lead': 'down',
    'lead indicator': 'eye',
    'lead info': 'page',
    'approaching lead buffer': 'gap',
    'extra stopped-lead distance': 'plus',
    'following': 'right',
    'low-speed follow': 'down',
    'high-speed follow': 'up',
    'right hand driving': 'wheel',
    'vehicle': '',
    'pause while following a lead': 'pause',
  },
  'gap': {
    'close lane-change gap': 'left',
    'lane-change follow gap': 'car',
    'signal lane width': 'signal',
    'minimum adjacent lane width': 'road',
    'custom following and jerk': 'trend',
    'stop distance adjustment': 'stop',
  },
  'road': {
    'end to end': 'chip',
    'enable openpilot': 'play',
    'open road': '',
    'lane centering': 'target',
    'enable lane centering': 'check',
    'lane centering strength': 'level',
    'lane offset': 'left',
    'always on lateral': 'wheel',
    'enable always on lateral': 'plus',
    'long planner': 'page',
    'use starpilot longitudinal planner': 'star',
    'model path preference': 'fork',
    'coast downhills': 'down',
    'signal lane detection': 'signal',
  },
  'fork': {
    'lane changes': '',
    'allow lane changes': 'check',
    'automatic lane changes': 'sync',
    'require cruise for automatic lane changes': 'speed',
    'one change per signal': 'signal',
    'lane change speed': 'right',
    'minimum lane-change speed': 'down',
    'automatic lane-change delay': 'clock',
    'turn-by-turn': 'compass',
    'turn-by-turn only when needed': 'eye',
    'turn-by-turn pop-out': 'display',
  },
  'speed': {
    'acceleration': 'up',
    'braking': 'down',
    'disengage on accelerator': 'slash',
    'initial max speed': 'flag',
    'speed limit controller': 'sliders',
    'show speed limits': 'eye',
    'show speed limit signs': 'page',
    'confirm limits': 'check',
    'adopt higher limits early': 'forward',
    'adopt lower limits early': 'left',
    'after an accelerator override': 'wheelhand',
    'low-speed cruise start': 'play',
    'higher-speed values': 'level',
    'speed threshold': 'gap',
    'speed with lead': 'car',
    'signal speed': 'signal',
    'selected acceleration profile': 'spark',
    'selected deceleration profile': 'stop',
  },
  'trend': {
    'acceleration jerk': 'up',
    'deceleration jerk': 'down',
    'speed jerk': 'speed',
    'speed decrease jerk': 'left',
    'danger jerk': 'shield',
    'learning progress': 'book',
  },
  'spark': {'end to end boost strength': 'level', 'add extra boost': 'plus', 'faster takeoffs': 'play'},
  'stop': {'enhanced stops': 'plus', 'gentle curve slowdown': 'curve', 'stop lights': 'lamp', 'brake pause below': 'down', 'model stop time': 'clock'},
  'curve': {
    'curves': '',
    'curves with lead': 'car',
    'curve speed controller': 'speed',
    'show curve status': 'eye',
    'saved cornering comfort': 'save',
    'reset saved curve learning': 'reset',
  },
  'wheel': {
    'steering & torque': 'trend',
    'pause steering below': 'down',
    'automatic turn initiation': 'sync',
    'steering resume delay': 'clock',
    'wheel controls': 'sliders',
    'manual steering tune': 'wheelhand',
    'bluepilot controller options': 'chip',
    'wheel brake and acceleration colors': 'palette',
    'light wheel with brake lights': 'palette',
  },
  'signal': {'pause on signal': 'pause', 'pause only while signaling': 'wheel', 'c4 turn signal animation': 'forward', 'c4 red blind-spot border': 'shield'},
  'switch': {'driving mode': 'road', 'driving modes': 'layers', 'automatic conditions': 'sync', 'conditional/ccm': 'chip', 'safe mode': 'shield'},
  'camera': {'driver camera preview': 'play', 'camera view': 'eye', 'driver camera on reverse': 'left', 'record & upload cabin camera': 'cloud'},
  'radio': {
    'wi-fi': '',
    'network usage': 'hist',
    'apn settings': 'wrench',
    'esim': 'chip',
    'cellular metered': 'speed',
    'enable roaming': 'compass',
    'enable tethering': 'pair',
  },
  'key': {'tethering password': 'radio', 'local galaxy • no password': 'slash'},
  'chip': {
    'active small': 'leaf',
    'active big': 'spark',
    'active models': 'layers',
    'requested model': 'clock',
    'model settings': 'sliders',
    'loaded variant': 'check',
    'compiled artifact': 'port',
    'model details': 'page',
    'model randomizer': 'fork',
    'exclude from randomizer': 'slash',
    'runtime': 'play',
    'tr14': 'trend',
    'model library': 'book',
    'model catalog': 'folder',
    'no models': 'stop',
  },
  'book': {'regulatory info': 'shield', 'terms & conditions': 'check', 'review training guide': 'play', 'saved learning': 'save'},
  'download': {
    'download all missing': 'layers',
    'download status': 'eye',
    'check for updates': 'target',
    'update': 'play',
    'update anyway': 'forward',
    'automatic updates': 'sync',
  },
  'branch': {'target branch': 'target', 'restore previous version': 'reset'},
  'grid': {'use starpilot widgets': 'plus', 'custom display settings': 'sliders', 'use metric units': 'gap', 'preset': 'save'},
  'eye': {'always-on driver monitor': 'person', 'reset driver monitoring': 'reset', 'reset calibration': 'target'},
  'display': {
    'display': '',
    'turn off comma screen': 'slash',
    'replay': 'film',
    'retain color saturation through all engagement levels': 'palette',
    'parked screen timeout': 'clock',
  },
  'clock': {'maximum parked time': 'battery', 'driving interaction timeout': 'wheelhand', 'on-road screen off timer': 'road', 'runtime': 'chip'},
  'lamp': {'parked brightness': 'stop', 'driving brightness': 'road', 'green light alert': 'bell'},
  'battery': {'parked power': 'stop', 'low-voltage cutoff': 'down', 'restart device': 'reset'},
  'sound': {
    'general prompt': 'page',
    'sound pack': 'folder',
    'immediate warning': 'spark',
    'soft warning': 'leaf',
    'engagement refused': 'slash',
    'aol engage / disengage': 'wheel',
    'cruise engage / disengage': 'speed',
    'lead departing alert': 'car',
    'loud blindspot alert': 'shield',
    'blindspot alert while lateral is off': 'road',
    'mute blindspot alert at standstill': 'stop',
    'sounds & alerts': 'bell',
  },
  'pair': {'pair with galaxy': 'star', 'remote connection': 'radio', 'unpair remote galaxy': 'slash'},
  'page': {"this comma's name": 'display', 'primary source': 'flag', 'secondary source': 'layers', 'third source': 'dots', 'offset policy': 'gap'},
  'wrench': {'developer parameters': 'sliders', 'manual tune': 'wheelhand', 'uninstall openpilot': 'trash'},
  'shield': {'lane departure warnings': 'road', 'availability': 'check'},
  'folder': {'refresh catalog': 'sync', 'sort and filter': 'sliders', 'none': 'slash'},
}
for noun, entries in GROUP_DESIGNS.items():
  for label, modifier in entries.items():
    EXACT[label] = (noun, modifier)
EXACT['low-speed follow'] = ('gap', 'down')
EXACT.update(
  {
    'small model': ('chip', 'leaf'),
    'big model': ('chip', 'spark'),
    'find model': ('target', 'chip'),
    'sort & filter': ('layers', 'adjust'),
    'active small': ('chip', 'leaf'),
    'active big': ('chip', 'spark'),
    'find a model': ('target', 'chip'),
    'forget device': ('bluetooth', 'trash'),
    'disconnect': ('pair', 'slash'),
    'connect': ('pair', 'check'),
    'scan': ('radio', 'target'),
    'phone app': ('display', 'pair'),
    'pairing': ('pair', 'clock'),
    'cloud provider confirmation': ('cloud', 'check'),
    'device info': ('display', 'page'),
    'software info': ('branch', 'page'),
    'version': ('branch', 'check'),
    'serial': ('chip', 'page'),
    'device id': ('display', 'target'),
    'branch': ('branch', 'fork'),
  }
)
EXACT['auto detection'] = ('car', 'scope')
EXACT.update({'cancel': ('slash', ''), 'select': ('pick', ''), 'save': ('save', ''), 'enable adb': ('port', 'terminal'), 'enable ssh': ('terminal', 'key')})
EXACT.update(
  {
    'tesla can add-on cable': ('port', 'plus'),
    'comma can set speed on tesla dashboard': ('display', 'speed'),
    'disengage aol on brake': ('wheel', 'stop'),
    'tesla co-op steering': ('wheel', 'pair'),
    'actuator delay': ('clock', 'wrench'),
    'maximum acceleration': ('spark', 'up'),
    'start acceleration': ('spark', 'flag'),
    'stop acceleration': ('spark', 'stop'),
    'stopping rate': ('stop', 'trend'),
    'start speed': ('speed', 'play'),
    'stop speed': ('speed', 'stop'),
    'use pinion yaw sensor': ('wheel', 'scope'),
    'low speed factor': ('sliders', 'down'),
    'high speed factor': ('sliders', 'up'),
    'high speed straight factor': ('sliders', 'road'),
    'lane change factor': ('sliders', 'fork'),
    'ford hands-free cluster display': ('display', 'wheel'),
    'right scroll wheel / scroll up': ('wheel', 'up'),
    'right scroll wheel / fast scroll up': ('wheel', 'spark'),
    'right scroll wheel / scroll down': ('wheel', 'down'),
    'right scroll wheel / fast scroll down': ('wheel', 'level'),
    'right scroll wheel / nudge left': ('wheel', 'left'),
    'right scroll wheel / nudge left — hold': ('left', 'clock'),
    'right scroll wheel / nudge right': ('wheel', 'right'),
    'right scroll wheel / nudge right — hold': ('right', 'clock'),
    'right stalk / down': ('stick', 'down'),
    'right stalk / up': ('stick', 'up'),
    'right stalk / down — half press while engaged': ('stick', 'gap'),
    'right stalk / down — full press while engaged': ('stick', 'check'),
    'right stalk / down — hold': ('stick', 'clock'),
    'tesla screen / three-finger tap': ('display', 'wheelhand'),
  }
)

SHAPES.update(
  {
    'turn_pause': '6,7 1,12 6,17;1,12 7,12;10,6 10,18;14,6 14,18;18,7 23,12 18,17;17,12 23,12',
    'path_trace': '2,22 3,16 5,11 8,7 14,3;20,22 20,16 20,11 21,7 23,4;11,22 11,18 12,14 14,11 17,8;13,8 17,8 17,12',
  }
)
EXACT.update({'pause on signal': ('turn_pause', ''), 'model path preference': ('path_trace', '')})
