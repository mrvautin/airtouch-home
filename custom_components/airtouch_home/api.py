"""Reverse-engineered AirTouch Home cloud client.

Flow (verified live against an AirTouch 5 console):
  1. AWS Cognito SRP login  -> access / id / refresh tokens
  2. mqttToken + mqttSignature from the id-token claims (fallback: GET /user/cognito)
  3. Connect AWS IoT MQTT-over-WSS via the custom authorizer
  4. Tunnelled HTTP over MQTT:
       GET  devices                 -> full snapshot {"devices":[...]}
       PUT  devices/<DID>  {state}   -> control (200)
     plus unsolicited `event` broadcasts carrying live device state.

The password is only ever handed to Cognito; it is never logged.
"""
from __future__ import annotations

import gzip
import json
import logging
import ssl
import threading
import time
import urllib.parse
import urllib.request
import uuid

import paho.mqtt.client as mqtt
from pycognito import Cognito

from .const import (
    API_BASE,
    AUTHORIZER,
    CLIENT_ID,
    MQTT_HOST,
    MQTT_PORT,
    REGION,
    TYPE_AC,
    TYPE_ZONE,
    USER_POOL_ID,
)

_LOGGER = logging.getLogger(__name__)


class AirTouchError(Exception):
    """Generic client error."""


class AirTouchAuthError(AirTouchError):
    """Authentication failed."""


def _jwt_claims(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        import base64

        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:  # noqa: BLE001
        return {}


class AirTouchCloud:
    """Persistent cloud connection to an AirTouch Home console."""

    def __init__(self, email: str, password: str, device_id: str | None = None) -> None:
        self._email = email
        self._password = password
        self.device_id = str(device_id) if device_id else None

        self._cog: Cognito | None = None
        self.access_token: str | None = None
        self.id_token: str | None = None
        self.sub: str | None = None
        self.mqtt_token: str | None = None
        self.mqtt_sig: str | None = None

        self.devices: dict[str, dict] = {}  # DID -> device object
        self._pending: dict[str, dict] = {}
        self._responses: dict[str, dict] = {}
        self._resp_lock = threading.Lock()

        self._client: mqtt.Client | None = None
        self._connected = threading.Event()
        self.on_push = None  # optional callback() invoked when pushed state changes

    # ------------------------------------------------------------------ auth
    def login(self) -> None:
        """Blocking Cognito SRP login. Run in an executor from async code."""
        self._cog = Cognito(
            USER_POOL_ID, CLIENT_ID, user_pool_region=REGION, username=self._email
        )
        try:
            self._cog.authenticate(password=self._password)
        except Exception as err:  # noqa: BLE001
            raise AirTouchAuthError(str(err)) from err
        self._capture_tokens()

    def _capture_tokens(self) -> None:
        assert self._cog is not None
        self.access_token = self._cog.access_token
        self.id_token = self._cog.id_token
        claims = _jwt_claims(self.id_token or "")
        self.sub = claims.get("sub")
        self.mqtt_token = claims.get("mqttToken") or claims.get("custom:mqtt_token")
        self.mqtt_sig = claims.get("mqttSignature") or claims.get("custom:mqtt_signature")
        if not self.mqtt_token or not self.mqtt_sig:
            body = self._api_get("/user/cognito")
            self.mqtt_token = body.get("mqttToken") or body.get("mqtt_token")
            self.mqtt_sig = body.get("mqttSignature") or body.get("mqtt_signature")
        if not self.mqtt_token or not self.mqtt_sig:
            raise AirTouchAuthError("mqttToken/mqttSignature not available")

    def renew(self) -> None:
        """Refresh the access token, falling back to a full re-login.

        Cognito access tokens expire ~1h. Normally ``renew_access_token()``
        swaps them using the refresh token, but the refresh token itself can
        become invalid -- it expires, is revoked, or is superseded when the
        same account logs in from another client. When that happens Cognito
        raises ``NotAuthorizedException`` ("Invalid Refresh Token"); retrying
        the dead refresh token can never succeed, so fall back to a fresh SRP
        login (which mints a brand-new refresh token) and let the integration
        self-heal instead of marking every entity unavailable until a restart.
        """
        try:
            if self._cog is None:
                raise AirTouchAuthError("not logged in")
            self._cog.renew_access_token()
            self._capture_tokens()
        except AirTouchError:
            raise
        except Exception as err:  # noqa: BLE001  refresh token rejected/expired
            _LOGGER.warning(
                "token refresh failed (%s); performing a full re-login", err
            )
            self.login()

    # ------------------------------------------------------------------ REST
    def _api_get(self, path: str) -> dict:
        req = urllib.request.Request(
            API_BASE + path,
            headers={
                "Authorization": "Bearer " + (self.access_token or ""),
                "Accept-Encoding": "gzip",
            },
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
        return json.loads(data or b"{}")

    def discover_device_id(self) -> str:
        """Find the numeric console serial used as the MQTT device id."""

        def as_list(obj):
            if isinstance(obj, list):
                return obj
            if isinstance(obj, dict):
                return obj.get("data") or obj.get("items") or [obj]
            return []

        for loc in as_list(self._api_get("/location/mine")):
            lid = loc.get("id") if isinstance(loc, dict) else None
            if not lid:
                continue
            for dev in as_list(self._api_get("/device/location/" + lid)):
                serial = dev.get("serialNo") or dev.get("name")
                if serial:
                    self.device_id = str(serial)
                    return self.device_id
        raise AirTouchError("no AirTouch device found on the account")

    # ------------------------------------------------------------------ MQTT
    @property
    def _resp_topic(self) -> str:
        return f"airtouch_smarthome/{self.device_id}/device/response"

    @property
    def _req_topic(self) -> str:
        return f"airtouch_smarthome/{self.device_id}/device/request"

    def _build_client(self) -> mqtt.Client:
        query = {
            "x-amz-customauthorizer-name": AUTHORIZER,
            "airtouch-mqtt-token": self.mqtt_token,
            "x-amz-customauthorizer-signature": self.mqtt_sig,
            "cognito-access-token": self.access_token,
        }
        path = "/mqtt?" + urllib.parse.urlencode(
            query, quote_via=urllib.parse.quote, safe=""
        )
        cid = f"{self.sub}-{self.device_id}-{int(time.time() * 1000)}"
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=cid,
            transport="websockets",
            protocol=mqtt.MQTTv311,
        )
        client.ws_set_options(path=path)
        client.tls_set_context(ssl.create_default_context())
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.on_disconnect = self._on_disconnect
        client.on_subscribe = self._on_subscribe
        # keep the push channel alive across transient drops
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        return client

    def _on_subscribe(self, _client, _ud, _mid, reason_codes, _props=None):
        _LOGGER.debug("AirTouch MQTT subscribe granted: %s", reason_codes)

    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected()

    def connect(self, timeout: float = 20) -> None:
        if self.device_id is None:
            self.discover_device_id()
        self._connected.clear()
        self._client = self._build_client()
        self._client.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
        self._client.loop_start()
        if not self._connected.wait(timeout):
            raise AirTouchError("timed out connecting to AirTouch cloud MQTT")

    def disconnect(self) -> None:
        if self._client is not None:
            try:
                self._client.loop_stop()
                self._client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self._client = None

    def reconnect(self) -> None:
        """Refresh tokens and re-establish the MQTT connection."""
        self.disconnect()
        self.renew()
        self.connect()

    def _on_connect(self, client, _ud, _flags, rc, _props=None):
        _LOGGER.debug("AirTouch MQTT connected rc=%s", rc)
        client.subscribe(self._resp_topic, qos=1)
        self._connected.set()

    def _on_disconnect(self, _client, _ud, *rest):
        _LOGGER.debug("AirTouch MQTT disconnected: %s", rest)
        self._connected.clear()

    def _on_message(self, _client, _ud, msg):
        try:
            payload = json.loads(msg.payload.decode())
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("unparseable MQTT payload (%s): %r", err, msg.payload[:80])
            return
        cmd = payload.get("command", payload) if isinstance(payload, dict) else {}
        action = cmd.get("action") if isinstance(cmd, dict) else None
        params = cmd.get("parameters") if isinstance(cmd, dict) else None

        # Collect pushed device events. The live shape is:
        #   {"command":{"action":"event","parameters":[{"event":"device","data":{...}}]}}
        # Also tolerate a bare list, or a bare {"event":..} dict.
        events: list | None = None
        if action == "event" and isinstance(params, list):
            events = params
        elif isinstance(payload, list):
            events = payload
        elif isinstance(payload, dict) and "event" in payload:
            events = [payload]

        if events is not None:
            changed = False
            ids = []
            for ev in events:
                if isinstance(ev, dict) and ev.get("event") == "device":
                    data = ev.get("data") or {}
                    did = data.get("id")
                    if did:
                        self.devices[did] = data
                        changed = True
                        ids.append(did)
            _LOGGER.debug("push received: device_updates=%s", ids)
            if changed and self.on_push:
                try:
                    self.on_push()
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("on_push callback failed")
            return

        # http-response to one of our requests
        rid = cmd.get("request_id") if isinstance(cmd, dict) else None
        status = params.get("status") if isinstance(params, dict) else None
        body = params.get("responseBody", params) if isinstance(params, dict) else params
        if rid is not None:
            with self._resp_lock:
                self._responses[rid] = {"status": status, "body": body}

    # --------------------------------------------------------------- tunnel
    def _request(self, method: str, path: str, body=None, timeout: float = 12) -> dict:
        if self._client is None:
            raise AirTouchError("not connected")
        rid = str(uuid.uuid4())
        envelope = {
            "command": {
                "request_id": rid,
                "action": "http-request",
                "user": f"{self.sub}-{self.device_id}-{int(time.time() * 1000)}",
                "parameters": {
                    "version": "v1",
                    "method": method,
                    "path": path,
                    "requestBody": body if body is not None else "",
                },
            }
        }
        self._client.publish(self._req_topic, json.dumps(envelope), qos=1)
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._resp_lock:
                if rid in self._responses:
                    return self._responses.pop(rid)
            time.sleep(0.1)
        raise AirTouchError(f"timeout waiting for {method} {path}")

    def fetch_devices(self) -> dict[str, dict]:
        """GET devices -> populate and return {DID: device}."""
        resp = self._request("GET", "devices")
        if str(resp.get("status")) != "200":
            raise AirTouchError(f"GET devices failed: {resp.get('status')}")
        body = resp.get("body") or {}
        for dev in body.get("devices", []) if isinstance(body, dict) else []:
            did = dev.get("id")
            if did:
                self.devices[did] = dev
        return self.devices

    def set_state(self, did: str, changes: dict) -> None:
        """Read-modify-write a device's state and PUT it."""
        current = dict((self.devices.get(did) or {}).get("state") or {})
        current.update(changes)
        resp = self._request("PUT", f"devices/{did}", body={"state": current})
        if not str(resp.get("status")).startswith("2"):
            raise AirTouchError(f"PUT devices/{did} failed: {resp.get('status')}")
        # optimistic local update; a push/refresh will confirm
        if did in self.devices:
            self.devices[did].setdefault("state", {}).update(current)

    # --------------------------------------------------------------- helpers
    def acs(self) -> list[dict]:
        return [d for d in self.devices.values() if d.get("type") == TYPE_AC]

    def zones(self) -> list[dict]:
        return [d for d in self.devices.values() if d.get("type") == TYPE_ZONE]
