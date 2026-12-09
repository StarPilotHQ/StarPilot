"""OEM sets that differ measurably but are not fingerprinted yet.

Do not add PROFILE_BY_FP entries until engine FW (or another reliable ID) uniquely
selects the set. When wiring: reuse an existing profile if curb/torque match;
otherwise add one new profile module, then the fingerprint.
"""

# name, representative curb_kg, torque_max_nm, notes
DISTINCT_UNWIRED = (
  ("us_57_hemi", 2273.0, 520.0, "5.7 Hemi; Limited 4WD curb representative"),
  ("us_64_srt", 2356.0, 637.0, "6.4 SRT; coil + Bilstein ADS"),
  ("us_62_trackhawk", 2429.0, 875.0, "6.2 Trackhawk"),
  ("us_30_ecodiesel", 2347.0, 569.0, "MY2019 US EcoDiesel; do not reuse EU CRD air curb"),
)
