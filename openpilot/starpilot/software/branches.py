"""The same primary branch choices for Galaxy and both native UIs."""


def branch_choices(branches):
  available = set(branches)
  primary = []
  for name, legacy, label in (('stable', 'StarPilot', 'Stable'), ('testing', 'Dom', 'Testing')):
    selected = name if name in available else legacy if legacy in available else name
    primary.append({'name': selected, 'label': label, 'available': selected in available})
  return {'primary': primary, 'other': sorted(available - {row['name'] for row in primary}, key=lambda name: (name.casefold(), name))}
