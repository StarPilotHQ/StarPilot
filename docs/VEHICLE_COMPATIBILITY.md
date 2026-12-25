# StarPilot Vehicle Compatibility

Stable lists **483 driver-assistance configurations across 31 makes** and **34 dashcam-only configurations**. Model years, trims, markets, firmware, and hardware can affect compatibility. Listings refer to US-market configurations unless another market is named.

**Lane centering min.** is the documented minimum steering speed. **Engage min.** is the documented minimum engagement speed. “No listed minimum” reflects the vehicle metadata. Factory cruise follows the vehicle’s own limits. **Resume from stop** reflects the documented configuration.

**Optional Alpha Long** lets StarPilot control speed on eligible setups. It may disable factory Automatic Emergency Braking. Check the requirements for your exact trim and hardware before enabling it.

Inventory source [Stable `5ae118400d`](https://github.com/StarPilotHQ/StarPilot/tree/5ae118400dc20c19eed04bc151069d7c37398967/opendbc_repo/opendbc/car) and [Testing `17aa81e6e9`](https://github.com/StarPilotHQ/StarPilot/tree/17aa81e6e9ffe31bd3ba06ce5ee635f8d5cd70cf/opendbc_repo/opendbc/car).

## Stable driver assistance

### Acura

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| ADX 2025-26 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch B connector |
| ILX 2016-18 | Technology Plus Package or AcuraWatch Plus | 25 mph | StarPilot | 26 mph | No | Honda Nidec connector |
| ILX 2019 | All | 25 mph | StarPilot | 26 mph | No | Honda Nidec connector |
| Integra 2023-26 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch B connector |
| MDX 2014-16 | Advance Package | No listed minimum | StarPilot | 26 mph | No | Honda Nidec connector |
| MDX 2017-19 | All | No listed minimum | StarPilot | 26 mph | No | Honda Nidec connector |
| MDX 2020 | All | No listed minimum | StarPilot | 26 mph | No | Honda Nidec connector |
| MDX 2022-24 | All [1](#compatibility-note-1) | 43 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| MDX 2025-26 | All except Type S | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch C connector |
| MDX Hybrid 2017-19 | All | No listed minimum | StarPilot | 26 mph | No | Honda Nidec connector |
| MDX Hybrid 2020 | All | No listed minimum | StarPilot | 26 mph | No | Honda Nidec connector |
| RDX 2016-18 | AcuraWatch Plus or Advance Package | 12 mph | StarPilot | 26 mph | No | Honda Nidec connector |
| RDX 2019-21 | All [1](#compatibility-note-1) | 3 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| TLX 2015-17 | Advance Package | No listed minimum | StarPilot | 26 mph | No | Honda Nidec connector |
| TLX 2018-20 | All | No listed minimum | StarPilot | 26 mph | No | Honda Nidec connector |
| TLX 2021-22 | All [1](#compatibility-note-1) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| TLX 2025 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch C connector |

### Audi

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| A3 2014-19 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| A3 Sportback e-tron 2017-18 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Q2 2018 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Q3 2019-24 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Q4 e-tron 2021-23 | Adaptive Cruise Control (ACC) & Lane Assist [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW MEB connector |
| Q4 e-tron 2024-25 | Adaptive Cruise Control (ACC) & Lane Assist [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW MEB connector |
| RS3 2018 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| S3 2015-17 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |

### Buick

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Baby Enclave (SDGM Harness) 2020-23 | Driver Assist Package | 7 mph | Factory cruise | No listed minimum | No | GM SDGM connector |
| Envision (CN SDGM Retrofit) 2016 | Custom cross-flashed ADAS stack and SDGM harness | 7 mph | Factory cruise | No listed minimum | No | GM SDGM connector |
| LaCrosse (ASCM Harness) 2017-19 | Adaptive Cruise Control (ACC) | 7 mph | Factory cruise | 3 mph | No | Developer connector |
| LaCrosse (OBD-II Harness) 2017-19 | Driver Confidence Package 2 [4](#compatibility-note-4) | 7 mph | StarPilot | 18 mph | No | OBD-II connector |
| LaCrosse US (ASCM Harness) 2019 | Adaptive Cruise Control (ACC) | 28 mph | Factory cruise | 3 mph | No | Developer connector |
| Regal Essence (OBD-II Harness) 2018 | Adaptive Cruise Control (ACC) [4](#compatibility-note-4) | 7 mph | StarPilot | 18 mph | No | OBD-II connector |

### Cadillac

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| ATS Premium Performance (OBD-II Harness) 2018 | Adaptive Cruise Control (ACC) [4](#compatibility-note-4) | 7 mph | StarPilot | 18 mph | No | OBD-II connector |
| CT6 (CC) | Cruise control; configuration-specific installation | 7 mph | StarPilot | 24 mph | No | Developer connector |
| Escalade (ASCM Harness) 2018 | Adaptive Cruise Control (ACC) | 7 mph | Factory cruise | 3 mph | No | Developer connector |
| Escalade (OBD-II Harness) 2017 | Driver Assist Package [4](#compatibility-note-4) | 7 mph | StarPilot | No listed minimum | No | OBD-II connector |
| Escalade ESV (OBD-II Harness) 2016 | Adaptive Cruise Control (ACC) & LKAS [4](#compatibility-note-4) | 7 mph | StarPilot | No listed minimum | No | OBD-II connector |
| Escalade ESV (OBD-II Harness) 2019 | Adaptive Cruise Control (ACC) & LKAS [4](#compatibility-note-4) | 7 mph | StarPilot | No listed minimum | No | OBD-II connector |
| Escalade ESV Platinum (ASCM Harness) 2019 | Adaptive Cruise Control (ACC) | 7 mph | Factory cruise | No listed minimum | No | Developer connector |
| XT4 (CC) | Cruise control; configuration-specific installation | 30 mph | StarPilot | 24 mph | No | Developer connector |
| XT4 (SDGM Harness) 2023 | Driver Assist Package | 30 mph | Factory cruise | No listed minimum | No | GM SDGM connector |
| XT5 (CC) | Cruise control; configuration-specific installation | 7 mph | StarPilot | 24 mph | No | Developer connector |
| XT5 (SDGM Harness) 2022 | Driver Assist Package | 7 mph | Factory cruise | No listed minimum | No | GM SDGM connector |
| XT6 (SDGM Harness) 2020 | Driver Assist Package | 7 mph | Factory cruise | No listed minimum | No | GM SDGM connector |

### Chevrolet

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Blazer (SDGM Harness) 2019-25 | Driver Assist Package | 7 mph | Factory cruise | 3 mph | No | GM SDGM connector |
| Bolt ACC 2022-23 | ACC; recognized camera layout required | 6 mph | Factory cruise | 3 mph | No | GM connector |
| Bolt EUV 2022-23 | Premier or Premier Redline Trim, without Super Cruise Package | 6 mph | Factory cruise | 3 mph | No | GM connector |
| Bolt EUV (ACC with pedal interceptor) 2022-23 | ACC with installed pedal interceptor | 6 mph | StarPilot | 24 mph | No | GM connector |
| Bolt EUV (cruise control with pedal interceptor) 2022-23 | Cruise control with installed pedal interceptor | 6 mph | StarPilot | 24 mph | No | GM connector |
| Bolt EV 2017 | Cruise control with installed pedal interceptor | 6 mph | StarPilot | 24 mph | No | GM connector |
| Bolt EV 2018-21 | Cruise control with installed pedal interceptor | 6 mph | StarPilot | 24 mph | No | GM connector |
| Bolt EV 2022-23 | 2LT Trim with Adaptive Cruise Control Package | 6 mph | Factory cruise | 3 mph | No | GM connector |
| Bolt EV (ACC with pedal interceptor) 2022-23 | ACC with installed pedal interceptor | 6 mph | StarPilot | 24 mph | No | GM connector |
| Bolt EV (cruise control with pedal interceptor) 2022-23 | Cruise control with installed pedal interceptor | 6 mph | StarPilot | 24 mph | No | GM connector |
| Equinox (CC) | Cruise control; configuration-specific installation | 7 mph | StarPilot | 24 mph | No | Developer connector |
| Malibu (ASCM Harness) 2017-19 | Adaptive Cruise Control (ACC) | 7 mph | Factory cruise | 3 mph | No | Developer connector |
| Malibu (CC) | Cruise control; configuration-specific installation | 7 mph | Factory cruise | 24 mph | No | Developer connector |
| Malibu (SDGM Harness) 2019 | SDGM Harness | 7 mph | Factory cruise | No listed minimum | No | GM SDGM connector |
| Malibu Hybrid (CC) | Cruise control; configuration-specific installation | 6 mph | Factory cruise | 24 mph | No | Developer connector |
| Malibu Premier (OBD-II Harness) 2017 | Adaptive Cruise Control (ACC) [4](#compatibility-note-4) | 7 mph | StarPilot | 18 mph | No | OBD-II connector |
| Silverado (CC) | Cruise control; configuration-specific installation | 7 mph | Factory cruise | No listed minimum | No | Developer connector |
| Suburban (Camera Harness) | Manual camera configuration; recognized CAN layout required | 6 mph | Factory cruise | No listed minimum | No | GM connector |
| Suburban (CC) | Cruise control; configuration-specific installation | 7 mph | StarPilot | 24 mph | No | Developer connector |
| Suburban (OBD-II Harness) | Configuration-specific install; observed CAN sources required [4](#compatibility-note-4) | 7 mph | StarPilot | 18 mph | No | OBD-II connector |
| Suburban Premier (ASCM Harness) 2016-20 | Adaptive Cruise Control (ACC) | 7 mph | Factory cruise | 3 mph | No | Developer connector |
| Trailblazer (CC) | Cruise control; configuration-specific installation | 7 mph | StarPilot | 24 mph | No | Developer connector |
| Traverse (SDGM Harness) 2022-23 | RS, Premier, or High Country Trim | 7 mph | Factory cruise | No listed minimum | No | GM SDGM connector |
| Trax (Camera Harness) | Manual camera configuration; recognized CAN layout required | 6 mph | Factory cruise | 3 mph | No | GM connector |
| Volt (ASCM Harness) 2017-18 | Adaptive Cruise Control (ACC); custom ASCM harness install | 7 mph | Factory cruise | 3 mph | No | Developer connector |
| Volt (Camera Harness) | Manual configuration; recognized camera layout required | 7 mph | Factory cruise | No listed minimum | No | GM connector |
| Volt (CC) | Manual development configuration; installation must be verified | 7 mph | Factory cruise | 24 mph | No | Developer connector |
| Volt (OBD-II Harness) 2017-18 | ACC or flashed bypass (alpha long) [4](#compatibility-note-4) | 7 mph | StarPilot | No listed minimum | No | OBD-II connector |
| Volt (SDGM Harness) 2019 | Adaptive Cruise Control (ACC) & LKAS | 7 mph | Factory cruise | No listed minimum | No | GM SDGM connector |

### Chrysler

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Pacifica 2017-18 | Adaptive Cruise Control (ACC) | 9 mph | Factory cruise | No listed minimum | Yes | FCA connector |
| Pacifica 2019-20 | Adaptive Cruise Control (ACC) | 39 mph | Factory cruise | No listed minimum | Yes | FCA connector |
| Pacifica 2021-23 | All | 39 mph | Factory cruise | No listed minimum | Yes | FCA connector |
| Pacifica Hybrid 2017-18 | Adaptive Cruise Control (ACC) | 9 mph | Factory cruise | No listed minimum | Yes | FCA connector |
| Pacifica Hybrid 2019-25 | Adaptive Cruise Control (ACC) | 39 mph | Factory cruise | No listed minimum | Yes | FCA connector |

### CUPRA

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Ateca 2018-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Born 2021-23 | Adaptive Cruise Control (ACC) & Lane Assist [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW MEB connector |

### Dodge

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Durango 2020-21 | Adaptive Cruise Control (ACC) | 39 mph | Factory cruise | No listed minimum | Yes | FCA connector |

### Ford

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Bronco Sport 2021-24 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Edge 2022 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Escape 2020-22 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Escape 2023-24 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| Escape Hybrid 2020-22 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Escape Hybrid 2023-24 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| Escape Plug-in Hybrid 2020-22 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Escape Plug-in Hybrid 2023-24 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| Expedition 2022-24 | Co-Pilot360 Assist 2.0 | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| Explorer 2020-24 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Explorer Hybrid 2020-24 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| F-150 2021-23 | Co-Pilot360 Assist 2.0 | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| F-150 Hybrid 2021-23 | Co-Pilot360 Assist 2.0 | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| F-150 Lightning 2022–25 | Co-Pilot360 Assist 2.0 | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | — |
| Focus 2018-22 | Adaptive Cruise Control with Lane Centering [5](#compatibility-note-5) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Focus Hybrid 2018-22 | Adaptive Cruise Control with Lane Centering [5](#compatibility-note-5) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Kuga 2020-23 | Adaptive Cruise Control with Lane Centering | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Kuga Hybrid 2020-23 | Adaptive Cruise Control with Lane Centering | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Kuga Hybrid 2024 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| Kuga Plug-in Hybrid 2020-23 | Adaptive Cruise Control with Lane Centering | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Kuga Plug-in Hybrid 2024 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| Maverick 2022 | LARIAT Luxury | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Maverick 2023-24 | Co-Pilot360 Assist | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Maverick Hybrid 2022 | LARIAT Luxury | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Maverick Hybrid 2023-24 | Co-Pilot360 Assist | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Mondeo 2014-22 | Adaptive Cruise Control with Lane Centering | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| Mustang Mach-E 2021-24 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| Ranger 2024 | Adaptive Cruise Control with Lane Centering | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q4 connector |
| Transit 2025 | Co-Pilot360 Assist+ | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |

### Genesis

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| G70 2018 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai F connector |
| G70 2019-21 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai F connector |
| G70 2022-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai L connector |
| G70 Non-SCC 2021 | No Smart Cruise Control (Non-SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai F connector |
| G80 2017 | All | 37 mph | Factory cruise | 19 mph | No | Hyundai J connector |
| G80 2018-19 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai H connector |
| G80 (2.5T Advanced Trim, with HDA II) 2024 | Highway Driving Assist II | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai P connector |
| G90 2017-20 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai C connector |
| GV60 (Advanced Trim) 2023 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| GV60 (Performance Trim) 2022-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| GV70 (2.5T Trim, without HDA II) 2022-24 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai L connector |
| GV70 (3.5T Sport Prestige Trim, with HDA II & LFA2) 2026 | Highway Driving Assist II & Lane Follow Assist 2 | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai M connector |
| GV70 (3.5T Trim, without HDA II) 2022-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai M connector |
| GV70 Electrified 2026 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai M connector |
| GV70 Electrified (Australia Only) 2022 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai Q connector |
| GV70 Electrified (with HDA II) 2023-24 | Highway Driving Assist II | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai Q connector |
| GV80 2023 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai M connector |
| GV80 (3.5T Prestige Trim, with HDA II & LFA2) 2025 | Highway Driving Assist II & Lane Follow Assist 2 | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai Q connector |
| GV80 Coupe (with HDA II & LFA2) 2025 | Highway Driving Assist II & Lane Follow Assist 2 | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai Q connector |

### GMC

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Acadia (ASCM Harness) 2018 | Adaptive Cruise Control (ACC) | 7 mph | Factory cruise | 3 mph | No | Developer connector |
| Acadia (OBD-II Harness) 2018 | Adaptive Cruise Control (ACC) [4](#compatibility-note-4) | 7 mph | StarPilot | No listed minimum | No | OBD-II connector |
| Sierra 1500 No-ACC 2020-21 | Cruise control; configuration-specific installation | 7 mph | Factory cruise | No listed minimum | No | Developer connector |
| Yukon (CC) | Cruise control; configuration-specific installation | 7 mph | StarPilot | 24 mph | No | Developer connector |

### Holden

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Astra (OBD-II Harness) 2017 | Adaptive Cruise Control (ACC) [4](#compatibility-note-4) | 7 mph | StarPilot | 18 mph | No | OBD-II connector |

### Honda

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Accord 2016-17 | Honda Sensing | No listed minimum | StarPilot | 26 mph | No | Honda Nidec connector |
| Accord 2018-22 | All [1](#compatibility-note-1) | 3 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| Accord 2023-25 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch C connector |
| Accord Hybrid 2017 | All | No listed minimum | StarPilot | 26 mph | No | Honda Nidec connector |
| Accord Hybrid 2018-22 | All [1](#compatibility-note-1) | 3 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| Accord Hybrid 2023-26 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch C connector |
| City (Brazil only) 2023 | All [1](#compatibility-note-1) | 14 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch B connector |
| Civic 1.6L Diesel Sedan 2019 | Honda Sensing, matching firmware | 12 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | — |
| Civic 2016-18 | Honda Sensing | 12 mph | StarPilot | No listed minimum | Yes | Honda Nidec connector |
| Civic 2019-21 | All [6](#compatibility-note-6) [1](#compatibility-note-1) | 2 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| Civic 2022-26 | All [1](#compatibility-note-1) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch B connector |
| Civic Hatchback 2017-18 | Honda Sensing [1](#compatibility-note-1) | 12 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| Civic Hatchback 2019-21 | All [1](#compatibility-note-1) | 12 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| Civic Hatchback 2022-26 | All [1](#compatibility-note-1) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch B connector |
| Civic Hatchback Hybrid 2025-26 | All [1](#compatibility-note-1) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch B connector |
| Civic Hatchback Hybrid (Europe only) 2023 | All [1](#compatibility-note-1) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch B connector |
| Civic Hybrid 2025-26 | All [1](#compatibility-note-1) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch B connector |
| Clarity 2018-21 | All | 3 mph | StarPilot | No listed minimum | Yes | Honda Nidec connector |
| CR-V 2015-16 | Touring Trim | 12 mph | StarPilot | 26 mph | No | Honda Nidec connector |
| CR-V 2015–16 (Europe) | Touring configuration, matching firmware | 12 mph | StarPilot | 26 mph | No | — |
| CR-V 2015–16 (South Africa) | Touring configuration, matching firmware | 12 mph | StarPilot | 26 mph | No | — |
| CR-V 2017-22 | Honda Sensing [1](#compatibility-note-1) | 15 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| CR-V 2023-26 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch C connector |
| CR-V Hybrid 2017-22 | Honda Sensing [1](#compatibility-note-1) | 12 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| CR-V Hybrid 2023-27 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch C connector |
| e 2020 | All [1](#compatibility-note-1) | 3 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| e Advance 2020 | Advance trim, matching firmware | 3 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | — |
| Fit 2018-20 | Honda Sensing | 12 mph | StarPilot | 26 mph | No | Honda Nidec connector |
| Fit (Taiwan) 2021 | All | 14 mph | Factory cruise | 19 mph | No | Honda Bosch B connector |
| Fit (Taiwan) 2024-25 | All | 14 mph | Factory cruise | 19 mph | No | Honda Bosch B connector |
| Freed 2020 | Honda Sensing | 12 mph | StarPilot | 26 mph | No | Honda Nidec connector |
| HR-V 2019-22 | Honda Sensing | 12 mph | StarPilot | 26 mph | No | Honda Nidec connector |
| HR-V 2023-27 | All [1](#compatibility-note-1) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch B connector |
| Insight 2019-22 | All [1](#compatibility-note-1) | 3 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| Inspire 2018 | All [1](#compatibility-note-1) | 3 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| N-Box 2018 | All [1](#compatibility-note-1) | 11 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| Odyssey 2018-20 | Honda Sensing | No listed minimum | StarPilot | 26 mph | No | Honda Nidec connector |
| Odyssey 2021-26 | All [1](#compatibility-note-1) | 43 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch A connector |
| Odyssey (Singapore) 2021 | Honda Sensing | No listed minimum | StarPilot | 19 mph | No | Honda Nidec connector |
| Odyssey (Taiwan) 2018-19 | Honda Sensing | No listed minimum | StarPilot | 19 mph | No | Honda Nidec connector |
| Passport 2019-25 | All | 12 mph | StarPilot | 26 mph | No | Honda Nidec connector |
| Passport 2026 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch C connector |
| Pilot 2016-22 | Honda Sensing | 12 mph | StarPilot | 26 mph | No | Honda Nidec connector |
| Pilot 2023-25 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch C connector |
| Pilot 2026 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Honda Bosch C connector |
| Prelude 2026 | All [1](#compatibility-note-1) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Honda Bosch B connector |
| Ridgeline 2017-26 | Honda Sensing | 12 mph | StarPilot | 26 mph | No | Honda Nidec connector |

### Hyundai

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Azera 2022 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Azera Hybrid 2019 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai C connector |
| Azera Hybrid 2020 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Azera Hybrid (with HDA II & LFA2) 2025 | Highway Driving Assist II & Lane Follow Assist 2 | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai S connector |
| Bayon Non-SCC 2021 | No Smart Cruise Control (Non-SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai N connector |
| Custin 2023 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Elantra 2017-18 | Smart Cruise Control (SCC) | 32 mph | Factory cruise | 19 mph | No | Hyundai B connector |
| Elantra 2019 | Smart Cruise Control (SCC) | 32 mph | Factory cruise | 19 mph | No | Hyundai G connector |
| Elantra 2021-23 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Elantra 2024-25 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Elantra GT 2017-20 | Smart Cruise Control (SCC) | 32 mph | Factory cruise | No listed minimum | Yes | Hyundai E connector |
| Elantra Hybrid 2021-23 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Elantra Hybrid 2024-26 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Elantra Hybrid Non-SCC 2022 | No Smart Cruise Control (Non-SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai K connector |
| Elantra Non-SCC 2022 | No Smart Cruise Control (Non-SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai K connector |
| Genesis 2015-16 | Smart Cruise Control (SCC) | 37 mph | Factory cruise | 19 mph | No | Hyundai J connector |
| i30 2017-19 | Smart Cruise Control (SCC) | 32 mph | Factory cruise | No listed minimum | Yes | Hyundai E connector |
| i30 Hybrid 2024 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Ioniq 5 (Southeast Asia and Europe only) 2022-24 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai Q connector |
| Ioniq 5 (with HDA II) 2022-24 | Highway Driving Assist II | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai Q connector |
| Ioniq 5 (without HDA II) 2022-24 | Highway Driving Assist | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Ioniq 5 N (with HDA II) 2024 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai S connector |
| Ioniq 6 (with HDA II) 2023-24 | Highway Driving Assist II | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai P connector |
| Ioniq 6 (without HDA II) 2023-24 | Highway Driving Assist | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai L connector |
| Ioniq 9 (with HDA II & LFA2) 2025-26 | Highway Driving Assist II & Lane Follow Assist 2 | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai M connector |
| Ioniq Electric 2019 | Smart Cruise Control (SCC) | 32 mph | Factory cruise | No listed minimum | Yes | Hyundai C connector |
| Ioniq Electric 2020 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai H connector |
| Ioniq Hybrid 2017-19 | Smart Cruise Control (SCC) | 32 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai C connector |
| Ioniq Hybrid 2020-22 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai H connector |
| Ioniq Plug-in Hybrid 2019 | Smart Cruise Control (SCC) | 32 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai C connector |
| Ioniq Plug-in Hybrid 2020-22 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai H connector |
| Kona 2020 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | 6 mph | No | Hyundai B connector |
| Kona (without HDA II) 2024-25 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai L connector |
| Kona Electric 2018-21 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai G connector |
| Kona Electric 2022-23 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai O connector |
| Kona Electric (with HDA II, Korea only) 2023 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai R connector |
| Kona Electric Non-SCC 2019 | No Smart Cruise Control (Non-SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai G connector |
| Kona Hybrid 2020 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai I connector |
| Kona Hybrid (without HDA II) 2024 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai L connector |
| Kona Non-SCC 2019 | No Smart Cruise Control (Non-SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai B connector |
| Nexo 2021 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai H connector |
| Palisade 2020-22 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai H connector |
| Palisade (with HDA II) 2023-25 | Highway Driving Assist II | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai R connector |
| Palisade (without HDA II) 2023-25 | Highway Driving Assist | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai A connector |
| Santa Cruz 2022-24 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Santa Cruz (without HDA II) 2025 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Santa Fe 2019-20 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai D connector |
| Santa Fe 2021-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai L connector |
| Santa Fe Hybrid 2022-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai L connector |
| Santa Fe Hybrid (with HDA II & LFA2) 2024-25 | Highway Driving Assist II & Lane Follow Assist 2 | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai P connector |
| Santa Fe Hybrid (without HDA II, LFA2) 2025-26 | Lane Follow Assist 2 | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai L connector |
| Santa Fe Plug-in Hybrid 2022-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai L connector |
| Sonata 2018-19 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai E connector |
| Sonata 2020-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Sonata (without HDA II) 2024-25 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Sonata Hybrid 2020-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Sonata Hybrid (without HDA II) 2024-25 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Staria 2023 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Tucson 2021 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | 19 mph | No | Hyundai L connector |
| Tucson 2022 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Tucson 2023-24 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Tucson (without HDA II) 2025-26 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Tucson Diesel 2019 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai L connector |
| Tucson Hybrid 2022-24 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Tucson Hybrid (without HDA II) 2025-26 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Tucson Plug-in Hybrid 2024 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Tucson Plug-in Hybrid (without HDA II) 2025 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Veloster 2019-20 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | 5 mph | No | Hyundai E connector |

### Jeep

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Grand Cherokee 2016-18 | Adaptive Cruise Control (ACC) | 9 mph | Factory cruise | No listed minimum | Yes | FCA connector |
| Grand Cherokee 2019-21 | Adaptive Cruise Control (ACC) | 39 mph | Factory cruise | No listed minimum | Yes | FCA connector |

### Kia

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Carnival 2022-24 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Carnival 2025 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Carnival (China only) 2023 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Carnival (with HDA II) 2025 | Highway Driving Assist II | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai Q connector |
| Carnival Hybrid 2025 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Carnival Hybrid 2026 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Carnival Hybrid (with HDA II) 2025-26 | Highway Driving Assist II | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai Q connector |
| Ceed 2019-21 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai E connector |
| Ceed Plug-in Hybrid 2021 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai B connector |
| Ceed Plug-in Hybrid Non-SCC 2022 | No Smart Cruise Control (Non-SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai I connector |
| EV6 (Southeast Asia only) 2022-24 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai P connector |
| EV6 (with HDA I) 2025 | Highway Driving Assist I | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai P connector |
| EV6 (with HDA II) 2022-24 | Highway Driving Assist II | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai P connector |
| EV6 (without HDA II) 2022-24 | Highway Driving Assist | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai L connector |
| Forte 2019-21 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | 6 mph | No | Hyundai G connector |
| Forte 2022-23 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai E connector |
| Forte Non-SCC 2019 | No Smart Cruise Control (Non-SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai G connector |
| Forte Non-SCC 2021 | No Smart Cruise Control (Non-SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai G connector |
| K4 (with HDA II) 2025 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai R connector |
| K4 (without HDA II) 2025 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| K4 (without HDA II) 2026 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| K5 2021-24 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| K5 (without HDA II) 2025 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai M connector |
| K5 Hybrid 2020-22 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| K7 2017 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai C connector |
| K8 Hybrid (with HDA II) 2023 | Highway Driving Assist II | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai Q connector |
| Niro EV 2019 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai H connector |
| Niro EV 2020 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai F connector |
| Niro EV 2021 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai C connector |
| Niro EV 2022 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai H connector |
| Niro EV (with HDA II) 2024-25 | Highway Driving Assist II | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai R connector |
| Niro EV (without HDA II) 2023-25 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Niro Hybrid 2018 | Smart Cruise Control (SCC) | 32 mph | Factory cruise | 10 mph | No | Hyundai C connector |
| Niro Hybrid 2021 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai D connector |
| Niro Hybrid 2022 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai F connector |
| Niro Hybrid 2023-24 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Niro Plug-in Hybrid 2018-19 | All | 32 mph | Factory cruise | 10 mph | No | Hyundai C connector |
| Niro Plug-in Hybrid 2020 | Smart Cruise Control (SCC) | 32 mph | Factory cruise | No listed minimum | Yes | Hyundai D connector |
| Niro Plug-in Hybrid 2021 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai D connector |
| Niro Plug-in Hybrid 2022 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai F connector |
| Optima 2017 | Advanced Smart Cruise Control | 32 mph | Factory cruise | No listed minimum | Yes | Hyundai B connector |
| Optima 2019-20 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai G connector |
| Optima Hybrid 2019 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai H connector |
| Seltos 2021 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Seltos Non-SCC 2023-24 | No Smart Cruise Control (Non-SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai L connector |
| Sorento 2018 | Advanced Smart Cruise Control & LKAS | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai E connector |
| Sorento 2019 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai E connector |
| Sorento 2021-23 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Sorento (without HDA II) 2024-25 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Sorento Hybrid 2021-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Sorento Hybrid 2026 | All | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai Q connector |
| Sorento Plug-in Hybrid 2022-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai A connector |
| Sportage 2023-24 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Sportage (without HDA II) 2026 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai N connector |
| Sportage Hybrid 2023 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Sportage Hybrid 2026 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai N connector |
| Sportage Plug-in Hybrid 2023 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai N connector |
| Stinger 2018-20 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai C connector |
| Stinger 2022-23 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai K connector |
| Telluride 2020-22 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai H connector |
| Telluride (with HDA II) 2023-24 | Highway Driving Assist II | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai P connector |
| Telluride (without HDA II) 2023-25 | Highway Driving Assist | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai L connector |
| XCeed Plug-in Hybrid 2021 | Smart Cruise Control (SCC) | No listed minimum | Factory cruise | No listed minimum | Yes | Hyundai B connector |

### Lexus

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| CT Hybrid 2017-18 | Lexus Safety System+ | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| ES 2017-18 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| ES 2019-25 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| ES Hybrid 2017-18 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| ES Hybrid 2019-25 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| GS F 2016 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| IS 2017-19 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| IS 2022-24 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| LC 2024-25 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| LS 2018 | All except Lexus Safety System+ A | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| NX 2018-19 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| NX 2020-21 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| NX Hybrid 2018-19 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| NX Hybrid 2020-21 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| RC 2018-20 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| RC 2023 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| RX 2016 | Lexus Safety System+ | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| RX 2017-19 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| RX 2020-22 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| RX Hybrid 2016 | Lexus Safety System+ | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| RX Hybrid 2017-19 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| RX Hybrid 2020-22 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| UX Hybrid 2019-24 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |

### Lincoln

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Aviator 2020-24 | Co-Pilot360 Plus | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |
| Aviator Plug-in Hybrid 2020-24 | Co-Pilot360 Plus | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Ford Q3 connector |

### MAN

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| eTGE 2020-24 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | 31 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| TGE 2017-24 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | 31 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |

### Mazda

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| CX-5 2017-21 | All [7](#compatibility-note-7) | 28 mph | Factory cruise | No listed minimum | Yes | Mazda connector |
| CX-5 2022-25 | All [7](#compatibility-note-7) | No listed minimum | Factory cruise | No listed minimum | Yes | Mazda connector |
| CX-9 2021-23 | All [7](#compatibility-note-7) | 28 mph | Factory cruise | No listed minimum | Yes | Mazda connector |

### Nissan

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Altima 2019-24 | ProPILOT Assist [8](#compatibility-note-8) | No listed minimum | Factory cruise | No listed minimum | No | Nissan B connector |
| Leaf 2018-23 | ProPILOT Assist [8](#compatibility-note-8) | No listed minimum | Factory cruise | No listed minimum | No | Nissan A connector |
| Leaf 2018–25 (Instrument cluster) | ADAS ECU behind instrument cluster, matching firmware | No listed minimum | Factory cruise | No listed minimum | No | — |
| Rogue 2018-20 | ProPILOT Assist [8](#compatibility-note-8) | No listed minimum | Factory cruise | No listed minimum | No | Nissan A connector |
| X-Trail 2017 | ProPILOT Assist [8](#compatibility-note-8) | No listed minimum | Factory cruise | No listed minimum | No | Nissan A connector |

### Polestar

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| 2 2020-25 | Pilot Assist & Adaptive Cruise Control | No listed minimum | Factory cruise | No listed minimum | Yes | Developer connector |

### Ram

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| 1500 2019-24 | Adaptive Cruise Control (ACC) | 1 mph | Factory cruise | 32 mph | No | Ram connector |

### Rivian

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| R1S 2022-24 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Rivian A connector |
| R1T 2022-24 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Rivian A connector |

### SEAT

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Ateca 2016-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Leon 2014-20 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |

### Subaru

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Ascent 2019-21 | All [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru A connector |
| Ascent 2023 | All [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru D connector |
| Crosstrek 2018-19 | EyeSight Driver Assistance [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru A connector |
| Crosstrek 2020-23 | EyeSight Driver Assistance [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru A connector |
| Crosstrek 2025 | All [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru D connector |
| Forester 2019-21 | All [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru A connector |
| Forester 2022-24 | All [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru C connector |
| Impreza 2017-19 | EyeSight Driver Assistance [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru A connector |
| Impreza 2020-22 | EyeSight Driver Assistance [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru A connector |
| Impreza 2025 | RS [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru D connector |
| Legacy 2020-22 | All [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru B connector |
| Legacy 2025 | All [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru D connector |
| Outback 2015-17 | EyeSight Driver Assistance [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru A connector |
| Outback 2020-22 | All [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru B connector |
| Outback 2023 | All [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru D connector |
| XV 2018-19 | EyeSight Driver Assistance [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru A connector |
| XV 2020-21 | EyeSight Driver Assistance [9](#compatibility-note-9) | No listed minimum | Factory cruise | No listed minimum | No | Subaru A connector |

### Škoda

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Enyaq 2021-23 | Adaptive Cruise Control (ACC) & Lane Assist [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW MEB connector |
| Enyaq 2024-25 | Adaptive Cruise Control (ACC) & Lane Assist [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW MEB connector |
| Fabia 2022-23 | Adaptive Cruise Control (ACC) & Lane Assist [11](#compatibility-note-11) [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Kamiq 2021-23 | Adaptive Cruise Control (ACC) & Lane Assist [11](#compatibility-note-11) [12](#compatibility-note-12) [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Karoq 2019-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Kodiaq 2017-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Octavia 2015-19 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Octavia RS 2016 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Octavia Scout 2017-19 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Scala 2020-23 | Adaptive Cruise Control (ACC) & Lane Assist [11](#compatibility-note-11) [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Superb 2015-22 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) [10](#compatibility-note-10) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |

### Tesla

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Model 3 (with HW2.5) 2019 | All [13](#compatibility-note-13) [14](#compatibility-note-14) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Tesla A connector |
| Model 3 (with HW3) 2019-23 | All [13](#compatibility-note-13) [14](#compatibility-note-14) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Tesla A connector |
| Model 3 (with HW4) 2024-25 | All [13](#compatibility-note-13) [14](#compatibility-note-14) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Tesla B connector |
| Model S (Pre-AP) 2012-14 | All | No listed minimum | Factory cruise | No listed minimum | Yes | — |
| Model S (with HW1) 2014-16 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | — |
| Model Y (with HW3) 2020-24 | All [13](#compatibility-note-13) [14](#compatibility-note-14) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Tesla A connector |
| Model Y (with HW4) 2023-25 | All [13](#compatibility-note-13) [14](#compatibility-note-14) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Tesla B connector |

### Toyota

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Alphard 2019-20 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Alphard Hybrid 2021 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Avalon 2016 | Toyota Safety Sense P | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| Avalon 2017-18 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| Avalon 2019-21 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| Avalon 2022 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Avalon Hybrid 2019-21 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| Avalon Hybrid 2022 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| C-HR 2017-20 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| C-HR 2021 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Toyota A connector |
| C-HR Hybrid 2017-20 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| C-HR Hybrid 2021-22 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Toyota A connector |
| Camry 2018-20 | All [15](#compatibility-note-15) | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| Camry 2021-24 | All [15](#compatibility-note-15) | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Camry Hybrid 2018-20 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| Camry Hybrid 2021-24 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Corolla 2017-19 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| Corolla 2020-22 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Corolla Cross (Non-US only) 2020-23 | All | No listed minimum | StarPilot | 17 mph | No | Toyota A connector |
| Corolla Cross Hybrid (Non-US only) 2020-22 | All | No listed minimum | StarPilot | 17 mph | No | Toyota A connector |
| Corolla Hatchback 2019-22 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Corolla Hybrid 2020-22 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Corolla Hybrid (South America only) 2020-23 | All | No listed minimum | StarPilot | 17 mph | No | Toyota A connector |
| Highlander 2017-19 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| Highlander 2020-23 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Highlander Hybrid 2017-19 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| Highlander Hybrid 2020-23 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Matrix Retrofit 2005 | Custom retrofit; stock longitudinal | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| Mirai 2021 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Prius 2016 | Toyota Safety Sense P | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| Prius 2016-20 | TSS2 EPS retrofit; smartDSU required for openpilot longitudinal | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| Prius 2017-20 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| Prius 2021-22 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Prius Prime 2017-20 | All | No listed minimum | Factory cruise | No listed minimum | No | Toyota A connector |
| Prius Prime 2021-22 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| Prius v 2017 | Toyota Safety Sense P | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| RAV4 2016 | Toyota Safety Sense P | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| RAV4 2017-18 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| RAV4 2019-21 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| RAV4 2022 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Toyota A connector |
| RAV4 2023-25 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Toyota A connector |
| RAV4 Hybrid 2016 | Toyota Safety Sense P | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| RAV4 Hybrid 2017-18 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| RAV4 Hybrid 2019-21 | All | No listed minimum | StarPilot | No listed minimum | Yes | Toyota A connector |
| RAV4 Hybrid 2022 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Toyota A connector |
| RAV4 Hybrid 2023-25 | All | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Toyota A connector |
| RAV4 Prime 2021-23 | All | No listed minimum | StarPilot | 19 mph | No | Toyota A connector |
| Sienna 2018-20 | All | No listed minimum | Factory cruise | 19 mph | No | Toyota A connector |
| Sienna 2021-25 | All | No listed minimum | StarPilot | 19 mph | No | Toyota A connector |
| Yaris (Non-US only) 2020, 2023 | All | No listed minimum | Factory cruise / optional Alpha Long | 19 mph | No | Toyota A connector |

### Volkswagen

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| Arteon 2018-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Arteon eHybrid 2020-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Arteon R 2020-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Arteon Shooting Brake 2020-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Atlas 2018-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Atlas Cross Sport 2020-22 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| California 2021-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | 31 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Caravelle 2020 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | 31 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| CC 2018-22 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Crafter 2017-24 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | 31 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| e-Crafter 2018-24 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | 31 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| e-Golf 2014-20 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Golf 2015-20 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | No | VW J533 connector |
| Golf Alltrack 2015-19 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | No | VW J533 connector |
| Golf GTD 2015-20 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Golf GTE 2015-20 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Golf GTI 2015-21 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | No | VW J533 connector |
| Golf R 2015-19 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Golf SportsVan 2015-20 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Grand California 2019-24 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | 31 mph | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| ID.3 2020-23 | Adaptive Cruise Control (ACC) & Lane Assist [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW MEB connector |
| ID.3 2024-25 | Adaptive Cruise Control (ACC) & Lane Assist [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW MEB connector |
| ID.4 2021-23 | Adaptive Cruise Control (ACC) & Lane Assist [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW MEB connector |
| ID.4 2024-25 | Adaptive Cruise Control (ACC) & Lane Assist [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW MEB connector |
| Jetta 2019-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Jetta GLI 2021-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Passat 2015-22 | Adaptive Cruise Control (ACC) & Lane Assist [16](#compatibility-note-16) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Passat Alltrack 2015-22 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Passat GTE 2015-22 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Polo 2018-23 | Adaptive Cruise Control (ACC) & Lane Assist [11](#compatibility-note-11) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Polo GTI 2018-23 | Adaptive Cruise Control (ACC) & Lane Assist [11](#compatibility-note-11) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| T-Cross 2021 | Adaptive Cruise Control (ACC) & Lane Assist [11](#compatibility-note-11) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| T-Roc 2018-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Taos 2022-24 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Teramont 2018-22 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Teramont Cross Sport 2021-22 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Teramont X 2021-22 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Tiguan 2018-24 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Tiguan eHybrid 2021-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |
| Touran 2016-23 | Adaptive Cruise Control (ACC) & Lane Assist [2](#compatibility-note-2) [3](#compatibility-note-3) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | VW J533 connector |

### Volvo

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector |
| --- | --- | --- | --- | --- | --- | --- |
| S60 Recharge 2024 | Pilot Assist & Adaptive Cruise Control | No listed minimum | Factory cruise | No listed minimum | Yes | Developer connector |
| V40 2013-19 | Pilot Assist & Adaptive Cruise Control | 1 mph | Factory cruise | No listed minimum | Yes | Developer connector |
| V60 2010-18 | Pilot Assist & Adaptive Cruise Control | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Developer connector |
| XC40 Recharge 2021-23 | Pilot Assist & Adaptive Cruise Control | No listed minimum | Factory cruise | No listed minimum | Yes | Developer connector |

## Testing additions

These configurations are additional to the Stable list. Development-only entries require the exact stated setup.

| Vehicle | Package or required setup | Lane centering min. | Speed control | Engage min. | Resume from stop | Connector | Channel / status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Hyundai i30 2026 (Europe) | Development builds with matching firmware and camera SCC configuration | No listed minimum | Factory cruise | No listed minimum | Short stops only | Hyundai L connector | Development-only steering; otherwise dashcam |
| Kia Carnival (with HDA II) 2027 | Highway Driving Assist II | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Hyundai Q connector | Testing only |
| Leapmotor B10 2025 | Adaptive Cruise Control (ACC) & Lane Centering Control (LCC) | No listed minimum | Factory cruise / optional Alpha Long | No listed minimum | Yes | Developer connector | Testing only |

## Dashcam only

These configurations record drives. StarPilot steering and speed control are unavailable.

| Vehicle | Package or setup | Channel |
| --- | --- | --- |
| Acura RDX 2022-24 | All | Stable |
| Audi Q5 2013-17 | Adaptive Cruise Control (ACC) & Lane Assist | Stable |
| BYD Atto 3 2022-25 | All | Stable |
| Chevrolet Equinox 2019-22 | Adaptive Cruise Control (ACC) | Stable |
| Chevrolet Silverado 1500 2020-21 | Safety Package II | Stable |
| Chevrolet Trailblazer 2021-22 | Adaptive Cruise Control (ACC) | Stable |
| GMC Sierra 1500 2020-21 | Driver Alert Package II | Stable |
| GMC Yukon 2019-20 | Adaptive Cruise Control (ACC) & LKAS | Stable |
| Hyundai Ioniq 5 PE (with HDA II & LFA2) 2025-27 | Highway Driving Assist II & Lane Follow Assist 2 | Stable |
| Hyundai Kona 2022-23 | Smart Cruise Control (SCC) | Stable |
| Hyundai Kona Electric SE 2023 | Non-SCC | Testing only |
| Jeep Cherokee 2019-23 | Adaptive Cruise Control (ACC) | Stable |
| Kia EV9 2025-26 | Smart Cruise Control (SCC) | Stable |
| Kia Optima Hybrid 2017 | Advanced Smart Cruise Control | Stable |
| Kia Ray EV 2025 | Non-SCC with comma pedal (6-byte sensor) and 8-byte LFA; other variants dashcam only | Stable |
| Mazda 3 2017-18 | All | Stable |
| Mazda 6 2017-20 | All | Stable |
| Mazda CX-9 2016-20 | All | Stable |
| MG 5 EV 2021 | All | Stable |
| Peugeot 208 2019-25 | Adaptive Cruise Control (ACC) & Lane Assist | Stable |
| Porsche Macan 2017-24 | Adaptive Cruise Control (ACC) & Lane Assist | Stable |
| Ram 2500 2020-24 | Adaptive Cruise Control (ACC) | Stable |
| Ram 3500 2019-22 | Adaptive Cruise Control (ACC) | Stable |
| SEAT Alhambra 2018-20 | Adaptive Cruise Control (ACC) & Lane Assist | Stable |
| Subaru Crosstrek Hybrid 2020 | EyeSight Driver Assistance | Stable |
| Subaru Forester 2017-18 | EyeSight Driver Assistance | Stable |
| Subaru Forester Hybrid 2020 | EyeSight Driver Assistance | Stable |
| Subaru Legacy 2015-18 | EyeSight Driver Assistance | Stable |
| Subaru Outback 2018-19 | EyeSight Driver Assistance | Stable |
| Tesla Model X (with HW4) 2024 | All | Stable |
| Volkswagen Caddy 2019 | Adaptive Cruise Control (ACC) & Lane Assist | Stable |
| Volkswagen Caddy Maxi 2019 | Adaptive Cruise Control (ACC) & Lane Assist | Stable |
| Volkswagen Jetta 2015-18 | Adaptive Cruise Control (ACC) & Lane Assist | Stable |
| Volkswagen Passat NMS 2017-22 | Adaptive Cruise Control (ACC) & Lane Assist | Stable |
| Volkswagen Sharan 2018-22 | Adaptive Cruise Control (ACC) & Lane Assist | Stable |

## Compatibility notes

<a id="compatibility-note-1"></a>1. Enabling longitudinal control (alpha) will disable all CMBS functionality, including AEB and FCW.

<a id="compatibility-note-2"></a>2. The J533 harness plugs in at the CAN gateway under the dashboard, just above the steering column. More information can be found at <a href="https://docs.howtocomma.com/docs/j533-harness-install" target="_blank">this guide</a>.

<a id="compatibility-note-3"></a>3. Only available for vehicles using a gateway (J533) harness. At this time, vehicles using a camera harness are limited to using stock ACC.

<a id="compatibility-note-4"></a>4. See more setup details for <a href="https://github.com/commaai/openpilot/wiki/gm" target="_blank">GM</a>.

<a id="compatibility-note-5"></a>5. Refers only to the Focus Mk4 (C519) available in Europe/China/Taiwan/Australasia, not the Focus Mk3 (C346) in North and South America/Southeast Asia.

<a id="compatibility-note-6"></a>6. 2019 Honda Civic 1.6L Diesel Sedan does not have ALC below 12mph.

<a id="compatibility-note-7"></a>7. Mazda vehicles <b>require</b> comma power installation.

<a id="compatibility-note-8"></a>8. See more setup details for <a href="https://github.com/commaai/openpilot/wiki/nissan" target="_blank">Nissan</a>.

<a id="compatibility-note-9"></a>9. In the non-US market, openpilot requires the car to come equipped with EyeSight with Lane Keep Assistance.

<a id="compatibility-note-10"></a>10. Some Škoda vehicles are equipped with heated windshields, which are known to block GPS signal needed for some comma four functionality.

<a id="compatibility-note-11"></a>11. Model-years 2022 and beyond may have a combined CAN gateway and BCM, which is supported by openpilot in software, but doesn't yet have a harness available from the comma store.

<a id="compatibility-note-12"></a>12. Not including the China market Kamiq, which is based on the (currently) unsupported PQ34 platform.

<a id="compatibility-note-13"></a>13. Model year 2019 can have HW2.5 or HW3, and model years 2023 and 2024 can have HW3 or HW4, depending on build date and factory. To check which hardware type your vehicle has, look for <b>Autopilot computer</b> under <b>Software -> Additional Vehicle Information</b> on your vehicle's touchscreen. See <a href="https://www.notateslaapp.com/news/2173/how-to-check-if-your-tesla-has-hardware-4-ai4-or-hardware-3">this page</a> for more information.

<a id="compatibility-note-14"></a>14. See more setup details for <a href="https://github.com/commaai/openpilot/wiki/tesla" target="_blank">Tesla</a>.

<a id="compatibility-note-15"></a>15. openpilot operates above 28mph for Camry 4CYL L, 4CYL LE and 4CYL SE which don't have Full-Speed Range Dynamic Radar Cruise Control.

<a id="compatibility-note-16"></a>16. Refers only to the MQB-based European B8 Passat, not the NMS Passat in the USA/China/Mideast markets.

See the [StarPilot wiki](https://wiki.firestar.link/cars/support/) for vehicle-specific setup and tuning notes.
