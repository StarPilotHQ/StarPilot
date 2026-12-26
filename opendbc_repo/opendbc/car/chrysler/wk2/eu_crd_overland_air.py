"""EU 3.0 MultiJet CRD Overland with air suspension (MY2019–21).

Alexey's vehicle. Edit this file for CRD Overland-air curb / torque ceiling only.
Any future fingerprint that shares these measurable numbers should map here.
"""

from opendbc.car.chrysler.wk2.platform import Wk2Profile

# Jeep AT Masse fahrbereit band 2403–2522 kg; equipped air Overland uses the top.
CURB_KG = 2522.0
# OEM MultiJet peak 570 Nm @ 2000 rpm (250 hp). Nov 28 ACC logs peaked ~381 Nm.
TORQUE_MAX = 570.0

PROFILE = Wk2Profile(name="eu_crd_overland_air", curb_kg=CURB_KG, torque_max=TORQUE_MAX)
