# Changelog

All notable changes to **Passable Smart Climate Engine** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.3.2] - 2026-12-31

### Fixed
- **Searchable Entity Picker Dropdowns (`passable-hvac-card` v2.0.2)**: Replaced the plain text inputs for **Power Grid Status Entity** and **Battery SoC Entity** in the **HVAC Grid Outage Saver** editor with the same searchable Material 3 Expressive entity picker dropdown used in `passable-lighting-card` (selected chip with clear button, domain-filtered search, and live entity states).

## [1.3.1] - 2026-12-31

### Fixed
- **Material 3 Expressive Outage Sliders (`passable-hvac-card` v2.0.1)**: Replaced the 28px pill progress-bar slider styling in the **HVAC Grid Outage Saver** settings editor with canonical Material 3 Expressive `.slider-track` + `.slider-fill` + `.dimmer-range` sliders (`16px` rounded track, active fill with `8px 2px 2px 8px` inner edge, `4px` trailing stop indicator dot, and `4px × 26px` vertical handle morphing to `2px × 30px` on `:active` with a `3px` surface gap).

## [1.3.0] - 2026-12-31

### Added
- **Bundled `passable-hvac-card` v2.0.0**:
  - Packaged `passable-hvac-card.js` directly inside `custom_components/passable_climate/frontend/` and auto-registered the Lovelace resource at `/passable_climate_frontend/passable-hvac-card.js?v=1.3.0`.
  - Automatically removes legacy standalone `/local/community/passable-hvac-card/passable-hvac-card.js` Lovelace resources during startup.
- **3-Tier Native Grid Outage Conservation**:
  - Standard Outage Eco (`60°F` heat / `82°F` cool), Critical Low-SoC (`<20%`, recovers `≥25%` with `+5%` hysteresis → `55°F` deep heat setback + disable cooling), and Daytime Solar Surplus Thermal Banking (`≥65%` SoC & `≥1.5 kW` PV → boost heat target to `66°F`).
  - Added `switch.passable_climate_grid_outage_saver` and live WebSocket commands (`passable_climate/get_outage_settings`, `passable_climate/update_outage_settings`) powering the new slide-in **HVAC Grid Outage Saver** editor inside `passable-hvac-card`.
  - Skips battery SoC state-change refreshes while the grid is online to avoid unnecessary forward-simulation cycles.
