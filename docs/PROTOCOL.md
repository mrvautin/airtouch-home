# AirTouch Home — Cloud Protocol Reference

Everything we reverse-engineered about how the **AirTouch Home** app controls a
**Polyaire AirTouch 5** console. All of this is **confirmed live** against the console
(serial `12345678`) unless explicitly marked otherwise. This document exists so we never
have to re-derive it.

> **Source of truth:** captured by running the AirTouch Home Android app in an emulator and
> decrypting its TLS (hooking the statically-linked BoringSSL inside `libflutter.so`), plus
> static analysis of the Flutter AOT binary (`libapp.so`) via `blutter` + Capstone, then
> verified with a Python client.

---

## 0. TL;DR

- The app controls the AC **through the cloud (AWS), not the local console API.**
- Auth = **AWS Cognito** (SRP). The access token also unlocks everything else.
- Realtime = **AWS IoT MQTT over WebSocket** via a custom authorizer.
- On top of MQTT the app runs a **tunnelled HTTP** request/response protocol, plus the hub
  **pushes** live state as `event` broadcasts.
- Read: `GET devices`. Control: `PUT devices/<device-id>` with `{"state": {…}}`.

---

## 1. Identifiers (the system)

| Thing | Value |
|---|---|
| Cognito region | `ap-southeast-2` |
| Cognito User Pool ID | `ap-southeast-2_AABeKVr3i` |
| Cognito App Client ID | `3pi0egrbinep9o4cdqam6l0ocm` (no client secret; `USER_SRP_AUTH`) |
| Cognito `sub` | `<cognito-sub>` |
| REST base | `https://api.airtouchcloud.io/v1` |
| MQTT host | `mqtt.airtouchcloud.io` (port 443, WSS) |
| IoT custom authorizer | `airtouch-smarthome-cloud-authorizer` |
| **MQTT device id** (topics) | **`12345678`** = the console **serial** (`serialNo`) |
| Location id | `<location-id>` |
| Location/device UUID | `<device-uuid>` (NOT used for MQTT topics) |
| AWS Thing id | `<aws-thing-id>` |

> **Gotcha:** the MQTT topic uses the **numeric serial** `12345678`, *not* the device UUID.
> Using the UUID makes AWS IoT reject the subscribe (policy mismatch) and the connection
> flaps with "Unspecified error".

---

## 2. Authentication — AWS Cognito (SRP)

Standard Cognito SRP (`USER_SRP_AUTH`). Easiest via [`pycognito`](https://pypi.org/project/pycognito/):

```python
from pycognito import Cognito
u = Cognito("ap-southeast-2_AABeKVr3i", "3pi0egrbinep9o4cdqam6l0ocm",
            user_pool_region="ap-southeast-2", username=EMAIL)
u.authenticate(password=PASSWORD)   # password goes ONLY to Cognito
access, idt, refresh = u.access_token, u.id_token, u.refresh_token
```

- Tokens expire ~1 hour; refresh with `u.renew_access_token()`.
- `access` (the **access token**) is the bearer for REST and a query param for MQTT.
- `id` (the **id token**) carries the MQTT credentials (next section).

### 2.1 MQTT credentials (token + signature)

These are **Cognito custom user attributes**, backend-issued — there is **no client-side
signing and no embedded app key**.

- id-token claims: `mqttToken` / `mqttSignature` (a.k.a. `custom:mqtt_token` /
  `custom:mqtt_signature`). *(the live lengths: token 149, signature 684.)*
- Fallback REST source: `GET /v1/user/cognito` → `{mqttToken, mqttSignature, …}`.

---

## 3. REST API — `https://api.airtouchcloud.io/v1`

- Header: `Authorization: Bearer <cognito access token>`
- Responses are **gzip-encoded** (send `Accept-Encoding: gzip`, decompress).

| Method & path | Purpose | Notes |
|---|---|---|
| `GET /user/cognito` | current user incl. `mqttToken`, `mqttSignature` | fallback for MQTT creds |
| `GET /location/mine` | the user's locations | returns a **list** (or `{data:[…]}`); each has `id` |
| `GET /device/location/<locationId>` | devices at a location | list; each device has `id` (UUID), **`serialNo`**, `name`, `deviceType`, `info.isAlive` |
| `GET /smarthome/mobile/configuration/<locationId>/MOBILE-DASHBOARD` | app dashboard layout (UI + which tiles) | static structure the app renders |
| `GET /smarthome/notification/<locationId>` | notifications | |
| `GET /smarthome/location/myinvitations` | share invitations | |
| `GET /feature-flag/user/roles` | feature flags / roles | |
| `POST /mobilenotificationtoken` | push-notification registration | not needed for HA |

**Device discovery for MQTT:** walk `GET /location/mine` → for each location
`GET /device/location/<id>` → take **`serialNo`** (here `12345678`). That is the MQTT
device id. The device object also carries `deviceType.name = "AIRTOUCH-5"`.

Example device object:
```json
{"id":"<device-uuid>","name":"12345678","awsThingId":"<aws-thing-id>","serialNo":"12345678",
 "deviceType":{"name":"AIRTOUCH-5","brand":"airtouch-smart-home","model":"MODEL-AIRTOUCH-5","category":1},
 "info":{"isAlive":true,"lastSeenAt":"…Z"}}
```

---

## 4. Realtime — AWS IoT MQTT over WebSocket

Connect WSS to `mqtt.airtouchcloud.io:443`, WebSocket path `/mqtt`, with the custom
authorizer passed as **query parameters**:

```
wss://mqtt.airtouchcloud.io/mqtt
  ?x-amz-customauthorizer-name=airtouch-smarthome-cloud-authorizer
  &airtouch-mqtt-token=<mqttToken>
  &x-amz-customauthorizer-signature=<urlencoded mqttSignature>
  &cognito-access-token=<access token>
```

- WebSocket subprotocol: `mqtt`. MQTT protocol level **3.1.1 (v311)**.
- The server negotiates **permessage-deflate** (this is why passively captured frames are
  hard to inflate mid-stream — hook before compression or spawn fresh to capture cleanly).
- `paho-mqtt>=2.0` setup:
  ```python
  c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{sub}-{device_id}-{ms}",
                  transport="websockets", protocol=mqtt.MQTTv311)
  c.ws_set_options(path=PATH)          # PATH = "/mqtt?" + urlencode(query, safe="")
  c.tls_set_context(ssl.create_default_context())
  c.connect("mqtt.airtouchcloud.io", 443, keepalive=30)
  ```
- `client_id` observed format: `"<cognito-sub>-<device_id>-<epoch_ms>"` (any unique id works).

### 4.1 Topics

| Direction | Topic |
|---|---|
| Publish (commands) | `airtouch_smarthome/<device_id>/device/request` |
| Subscribe (responses + pushes) | `airtouch_smarthome/<device_id>/device/response` (QoS 1) |

With `<device_id>` = `12345678`.

---

## 5. Tunnelled-HTTP envelope (over MQTT)

The app tunnels an HTTP-like request/response over MQTT. **Request** published to the
`…/device/request` topic:

```json
{
  "command": {
    "request_id": "<uuid-v4>",
    "action": "http-request",
    "user": "<sub>-<device_id>-<epoch_ms>",
    "parameters": {
      "version": "v1",
      "method": "GET|POST|PUT|PATCH|DELETE",
      "path": "<path, NO leading slash>",
      "requestBody": <object, or "" for none>
    }
  }
}
```

**Response** arrives on the `…/device/response` topic, same `request_id`:

```json
{
  "command": {
    "request_id": "<uuid-v4>",
    "action": "http-response",
    "parameters": { "status": "200", "responseBody": { … } }
  }
}
```

### Critical envelope rules (each cost us a round of 500s/404s to learn)

1. `parameters` **must** contain `version: "v1"`, `method`, `path`, `requestBody`.
   Using `endpoint`/`body` (instead of `path`/`requestBody`) → **500 Internal Server Error**.
2. `path` has **no leading slash**. `devices` works (200); `/devices` → **404**.
3. For `GET`, set `requestBody` to `""` (empty string).
4. Match responses by `request_id`. Unknown/unsupported paths → **404**; malformed
   envelope or server-side failure → **500**; bad field combo → **400**.

---

## 6. Endpoints over the tunnel (the "device API")

| Method & path | Body | Result | Status |
|---|---|---|---|
| `GET devices` | `""` | `{"devices":[ …all devices… ]}` | **200** ✅ |
| `PUT devices/<DID>` | `{"state": {…}}` | `{}` (applies the change) | **200** ✅ |

Where `<DID>` is a device object's **`id`** (e.g. `DID_AT5_12345678_Zone_2`), **not** the
numeric serial. Control is **read-modify-write**: fetch current `state`, change the fields
you want, `PUT` the whole `state` back.

Confirmed non-working (so don't retry): `GET zones`, `GET acs`, `GET groups`,
`GET sensors`, `GET state`, `GET dashboard`, `GET config/discovery`, `GET rooms`,
`GET info`, `GET device`, `GET /anything-with-leading-slash` → all 404. `GET ""` (empty) →
500. These confirm the device API is reached **only** through `devices` / `devices/<DID>`;
everything else (structure, dashboards) comes from REST (§3) and live state from pushes (§7).

---

## 7. Pushed `event` broadcasts (no polling needed)

Independently of any request, the hub publishes to `…/device/response` a **JSON array** of
events whenever something changes (and periodically on sensor "triggers"):

```json
[{"event":"device","data":{ …same shape as a devices[] entry… }}]
[{"event":"weather","data":{"result":{"weather":[ … BoM stations … ]}}}]
```

- `event: "device"` → one device's full current state. Key these by `data.id` to maintain
  a live cache. `data.triggers` says what fired (e.g. `["temperature"]`).
- `event: "weather"` → local weather feed (South Australia / Adelaide BoM stations).

This is why the integration is `cloud_push`: subscribe once and state flows in; the 60 s
`GET devices` poll is only a safety net.

---

## 8. Device model

`GET devices` → `{"devices": [...]}`. Three `type`s appear:

### 8.1 Controller (ignored by HA)
```json
{"id":"…","type":"AirTouch5","info":{"name":"AirTouch"},"state":{}}
```

### 8.2 AC unit — `type: "AirTouch5_AC"` (id `DID_AT5_<serial>_AC_0`)
```json
{
  "id":"DID_AT5_12345678_AC_0","type":"AirTouch5_AC",
  "data":{"online":"yes","temperature":"27.0","error":"0","bypass":"no"},
  "state":{"power":"on","setpoint":"25.0","mode":"cool","fanspeed":"intel",
           "profile_setpoint":"","original_setpoint":""},
  "info":{"name":"Samsung","brand":"Samsung","index":0,"auto_on":"no","auto_off":"yes",
          "capability":{
            "cool":{"fanspeed":["auto","low","med","high","intel"],"setpoint":{"min":18,"max":30}},
            "heat":{"fanspeed":["auto","low","med","high","intel"],"setpoint":{"min":16,"max":30}},
            "fan":{"fanspeed":["auto","low","med","high","intel"]},
            "dry":{"setpoint":{"min":18,"max":30}},
            "auto":{"fanspeed":["auto","low","med","high","intel"],"setpoint":{"min":16,"max":30}}},
          "zone_ids":["DID_AT5_12345678_Zone_0", … "_Zone_4"]}
}
```

- **`state.mode`** ∈ `cool | heat | fan | dry | auto`
- **`state.fanspeed`** ∈ `auto | low | med | high | intel` (note `med`, not `medium`)
- **`state.power`** ∈ `on | off`
- **`data.temperature`** = measured return-air temp; **`state.setpoint`** = target (string, 1dp)
- setpoint range is **per-mode** in `info.capability.<mode>.setpoint.{min,max}`

### 8.3 Zone — `type: "AirTouch5_Zone"` (id `DID_AT5_<serial>_Zone_<index>`)
```json
{
  "id":"DID_AT5_12345678_Zone_2","type":"AirTouch5_Zone",
  "data":{"online":"yes","temperature":"26.5","battery_low":false,
          "lock_temp_ctrl":true,"damper":"0","spill":false},
  "state":{"power":"off","auto":true,"setpoint":"19.0"},
  "info":{"name":"Office","name_editable":true,"name_max_length":12,"index":2,
          "sensor":true,"ac_ids":["DID_AT5_12345678_AC_0"]}
}
```

- **`state.power`** ∈ `on | off`; **`state.auto`** bool (temperature-controlled vs fixed
  damper); **`state.setpoint`** target (string, 1dp)
- **`data.damper`** = current damper opening % (string `"0"`–`"100"`)
- **`data.spill`** bool; **`data.battery_low`** bool; **`data.lock_temp_ctrl`** bool
- `info.name` user label (≤12 chars); `info.index` zone index; `info.ac_ids` parent AC

the zones: `0 Bedroom, 1 Study, 2 Office, 3 Living, 4 Kitchen`.

---

## 9. Control examples

All control = `PUT devices/<DID>` with `{"state": <full modified state>}`.

**Zone setpoint** (verified: Office 19→20→19, confirmed applied):
```json
{"state":{"power":"off","auto":true,"setpoint":"20.0"}}
```
**Zone on/off:** set `state.power` to `on`/`off`.
**AC target temp:** `PUT devices/DID_AT5_12345678_AC_0` with
`{"state":{"power":"on","setpoint":"24.0","mode":"cool","fanspeed":"intel",…}}`.
**AC mode / fan:** change `state.mode` / `state.fanspeed` (keep the rest of `state`).

> Always send the **whole** current `state` with your field(s) changed — the hub replaces
> the state object. The HA client does this read-modify-write automatically.

---

## 10. HVAC mode mapping (AirTouch ⇄ Home Assistant)

| AirTouch `mode` | HA `HVACMode` |
|---|---|
| `cool` | `COOL` |
| `heat` | `HEAT` |
| `fan` | `FAN_ONLY` |
| `dry` | `DRY` |
| `auto` | `AUTO` |
| `power:"off"` | `OFF` |

Zones are modelled as `OFF` / `HEAT_COOL` (just on/off; they follow the AC's mode).

---

## 11. The local 18443 API (dead end — documented so we don't revisit)

The console also exposes a **local** HTTPS API on `<console-ip>:18443` (TLS, self-signed
1024-bit cert, needs OpenSSL `@SECLEVEL=0`). REST base `/api/v1/`.

- **Open (no auth):** `GET config/discovery` (type, serial `<hardware-serial>`, device_id
  12345678, owner email, paired), `GET config/settings` (hub/firmware versions).
- **Everything else** (`zones`, `acs`, `info`, `climate/*`) → **401**, and we could **not**
  authenticate locally: the Cognito bearer is ignored, and real client auth needs a local
  pairing credential (RSA-OAEP-AES256-GCM envelope) that is **provisioned over the cloud
  MQTT channel**, gated by a "key request" confirmed on the console. The app itself drives
  the AC over the cloud even when on the same LAN.
- **Why the built-in HA `airtouch5` integration broke:** it connects to TCP **9005**
  (legacy AirTouch 5 app). The console now runs the AirTouch Home app, which doesn't open
  9005. Switching the console back to the legacy app fails with **error 6402**.

**Conclusion:** local-only control is not viable without re-implementing the cloud pairing
handshake. The cloud path (this document) is the supported route, and what the HA
integration uses.

---

## 12. Reference client

`custom_components/airtouch_home/api.py` implements all of the above:
`login()` → `discover_device_id()` → `connect()` → `fetch_devices()` /
`set_state(did, changes)`, with `on_push` for live events and `renew()`/`reconnect()` for
token expiry. It was smoke-tested live end-to-end.
