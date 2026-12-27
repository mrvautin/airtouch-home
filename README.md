# AirTouch Home — Home Assistant integration (cloud)

A custom Home Assistant integration for the **Polyaire AirTouch 5** console running the
newer **AirTouch Home** app, which no longer exposes the legacy local port 9005 that the
built-in `airtouch5` integration needs.

It talks to the same cloud path the AirTouch Home app uses:

1. **AWS Cognito** SRP login with your AirTouch Home email + password.
2. `mqttToken` / `mqttSignature` read from the Cognito id-token (these are backend-issued
   Cognito custom attributes — no app secret or signing key is involved).
3. A persistent **AWS IoT MQTT-over-WebSocket** connection (custom authorizer) to
   `mqtt.airtouchcloud.io`.
4. Tunnelled HTTP over MQTT:
   - `GET devices` → full snapshot of the AC + zones,
   - `PUT devices/<id>` with `{"state": {…}}` → control,
   - plus unsolicited `event` broadcasts, so state updates are **pushed** live
     (`iot_class: cloud_push`) with a 60 s poll as a safety net.

## Entities

- **1 climate** entity for the ducted AC unit (modes cool/heat/fan/dry/auto + off, fan
  speeds auto/low/med/high/intel, target & current temperature, capability-driven
  setpoint range).
- **1 climate** entity per zone (on/off via HVAC mode, per-zone setpoint and current
  temperature; damper %, spill, battery and lock status as attributes).

## Install

### Via HACS (recommended)

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=mrvautin&repository=airtouch-home&category=integration)

This is a custom repository (not yet in the default HACS store):

1. In Home Assistant, open **HACS → ⋮ (top right) → Custom repositories**.
2. Add `https://github.com/mrvautin/airtouch-home` with category **Integration**.
3. Find **AirTouch Home** in HACS, click **Download**.
4. **Restart Home Assistant.**
5. **Settings → Devices & services → Add integration → “AirTouch Home (cloud)”** and enter
   your AirTouch Home email + password (the console serial is auto-detected; override it
   only if you have more than one console).

### Manual

1. Copy the `custom_components/airtouch_home` folder into your Home Assistant
   `config/custom_components/` directory (so you have
   `config/custom_components/airtouch_home/manifest.json`).
2. Restart Home Assistant, then add the integration as in step 5 above.

The Python dependencies (`pycognito`, `paho-mqtt`) are declared in `manifest.json` and
installed automatically by Home Assistant.

> Tip: disable or remove the old built-in **AirTouch 5** integration to avoid it retrying
> the closed local port.

## Notes / limitations

- This is a **cloud** integration: it needs internet and the AirTouch cloud to be up.
- Reverse-engineered from the AirTouch Home app; not affiliated with or endorsed by
  Polyaire. Field names (`power`, `auto`, `setpoint`, `mode`, `fanspeed`, …) match what
  the hub reports.
- Your password is only ever sent to AWS Cognito; it is stored by Home Assistant in the
  config entry like any other cloud integration and is never logged by this code.
- "Polyaire" and "AirTouch" and their logos are trademarks of Polyaire Pty Ltd. The icon
  bundled in `custom_components/airtouch_home/brand/` is used only to identify the product
  this integration works with, not to imply any affiliation or endorsement.

## Status

Protocol verified end-to-end against a live console (reads, live push, and control-apply
all confirmed). Version 0.1.2.
