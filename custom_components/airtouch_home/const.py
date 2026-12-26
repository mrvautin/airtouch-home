"""Constants for the AirTouch Home (cloud) integration."""

DOMAIN = "airtouch_home"

# AWS Cognito (AirTouch Home user pool, ap-southeast-2)
REGION = "ap-southeast-2"
USER_POOL_ID = "ap-southeast-2_AABeKVr3i"
CLIENT_ID = "3pi0egrbinep9o4cdqam6l0ocm"

# Cloud REST + realtime
API_BASE = "https://api.airtouchcloud.io/v1"
MQTT_HOST = "mqtt.airtouchcloud.io"
MQTT_PORT = 443
AUTHORIZER = "airtouch-smarthome-cloud-authorizer"

# Polling fallback (the hub also pushes live `event` broadcasts)
SCAN_INTERVAL_SECONDS = 60

# Device/zone types as reported by the hub
TYPE_AC = "AirTouch5_AC"
TYPE_ZONE = "AirTouch5_Zone"
