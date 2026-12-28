"""StarBoard contributes color layers to a validated onroad layout. It never writes the user's layout."""
from openpilot.starpilot.ui.onroad_customization import default_document, validate_document

MATCH = "Match style"
INHERIT = "Leave unchanged"
SECTIONS = (("palette", "Panels"), ("roadColors", "Road"), ("widgetColors", "Widgets"))


def validate(board):
  if type(board) is not dict or set(board) != {"version", "styles"} or type(board["version"]) is not int or board["version"] != 1:
    raise ValueError("Unsupported StarBoard theme version")
  styles = board["styles"]
  if type(styles) is not list or not 1 <= len(styles) <= 12:
    raise ValueError("StarBoard needs 1 to 12 styles")
  names = {MATCH, INHERIT}
  for style in styles:
    if type(style) is not dict or not style.keys() <= {"name", "palette", "widgetColors", "roadColors"} or "palette" not in style:
      raise ValueError("Unsupported StarBoard layer")
    name = style.get("name")
    if type(name) is not str or not name.isprintable() or not 1 <= len(name) <= 32 or name.strip() != name or name in names:
      raise ValueError("Invalid or duplicate StarBoard style name")
    names.add(name)
    validate_document({**default_document(), **{k: v for k, v in style.items() if k != "name"}})
  return board


def rows(board):
  names = [style["name"] for style in board["styles"]]
  result = []
  if len(names) > 1:
    result.append({"id": "sbStyle", "type": "select", "label": "Style", "choices": names, "default": names[0]})
  for key, title in SECTIONS:
    if any(key in style for style in board["styles"]):
      result.append({"id": "sb" + title, "type": "select", "label": title, "choices": [MATCH, INHERIT, *names], "default": MATCH})
  result.append({"id": "sbGalaxy", "type": "select", "label": "Galaxy accent", "choices": [MATCH, INHERIT, *names], "default": MATCH})
  result.append({"id": "sbHome", "type": "toggle", "label": "Theme Comma 4 Home", "default": False,
                 "description": "Tint the Comma 4 offroad Home screen glow, header, and buttons with the selected StarBoard accent."})
  result.append({"id": "sbPriority", "type": "slider", "label": "Layer priority", "min": 0, "max": 10, "step": 1, "default": 5,
                 "description": "Higher numbers win. At the same priority the last layer installed wins."})
  return result


def layers(installed):
  result = []
  for item in sorted(installed, key=lambda i: i.get("settingValues", {}).get("sbPriority", 5)):
    values = item.get("settingValues", {})
    styles = {s["name"]: s for s in item["starboard"]["styles"]}
    selected = values.get("sbStyle", next(iter(styles)))
    galaxy = values.get("sbGalaxy", MATCH)
    if galaxy != INHERIT:
      color = styles[selected if galaxy == MATCH else galaxy]["palette"]["cardBorder"]
      result.append({"accent": color[:7]})
    result.append({"c4Home": bool(values.get("sbHome", False))})
    for key, title in SECTIONS:
      choice = values.get("sb" + title, MATCH)
      if choice != INHERIT:
        style = styles[selected if choice == MATCH else choice]
        if style.get(key):
          result.append({key: style[key]})
  return result
