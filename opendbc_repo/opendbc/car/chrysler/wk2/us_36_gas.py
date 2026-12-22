"""US 3.6 Pentastar gasoline (MY2019–21 WK2).

Covers all 3.6 trims that share 353 Nm peak torque; trim curb is not FW-detectable,
so Limited 4WD curb is the representative default. Edit this file for that set only.
"""

from opendbc.car.chrysler.wk2.platform import Wk2Profile

# US 2019 factory: 3.6 Limited 4WD curb 4746 lb.
CURB_KG = 2153.0
# OEM Pentastar peak 260 lb-ft ≈ 353 Nm.
TORQUE_MAX = 353.0

PROFILE = Wk2Profile(name="us_36_gas", curb_kg=CURB_KG, torque_max=TORQUE_MAX)
