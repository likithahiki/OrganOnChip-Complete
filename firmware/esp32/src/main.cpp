// Organ-on-Chip ESP32 firmware.
// Non-blocking loop: acquisition, telemetry, heartbeat and command handling run
// on independent millis() schedules. Actuators boot into their safe state and
// return to it on watchdog reset, communication loss or invalid commands.

#include <Arduino.h>
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <esp_idf_version.h>
#include <esp_system.h>
#include <esp_task_wdt.h>
#include <time.h>

#include "actuator_driver.h"
#include "hardware_config.h"
#include "sensor_driver.h"
#if __has_include("secrets.h")
#include "secrets.h"
#else
#include "secrets.example.h"
#warning "include/secrets.h not found - using placeholder secrets.example.h"
#endif

#ifndef OOC_USE_MOCK_SENSORS
#define OOC_USE_MOCK_SENSORS 1
#endif

#define LOG(level, ...) do { if (OOC_LOG_LEVEL >= level) { Serial.printf(__VA_ARGS__); Serial.println(); } } while (0)

static SensorDriver* sensors[SENSOR_CHANNEL_COUNT];
static ActuatorDriver* actuators[ACTUATOR_CHANNEL_COUNT];
static uint32_t sequenceNumber = 0;
static char bootId[17];
static uint32_t lastSample = 0, lastHeartbeat = 0, lastPoll = 0, lastBackendOk = 0;
static uint32_t backoffMs = 1000, nextAttempt = 0;
static bool safeStateActive = true;

static const char* operatingMode() { return OOC_USE_MOCK_SENSORS ? "simulation" : "monitoring"; }
static const char* sourceLabel() { return OOC_USE_MOCK_SENSORS ? "simulated" : "live"; }

static bool clockSynced() { return time(nullptr) > 1700000000; }

static void isoNow(char* buf, size_t n) {
  time_t now = time(nullptr);
  struct tm t;
  gmtime_r(&now, &t);
  strftime(buf, n, "%Y-%m-%dT%H:%M:%SZ", &t);
}

static void enterSafeState(const char* why) {
  for (int i = 0; i < ACTUATOR_CHANNEL_COUNT; i++) actuators[i]->enterSafeState();
  if (!safeStateActive) LOG(1, "[safe] entering safe state: %s", why);
  safeStateActive = true;
}

static bool connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return true;
  if (millis() < nextAttempt) return false;
  LOG(2, "[wifi] connecting (backoff %lu ms)", (unsigned long)backoffMs);
  WiFi.mode(WIFI_STA);
  WiFi.begin(OOC_WIFI_SSID, OOC_WIFI_PASSWORD);   // credentials are never printed
  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 5000) { esp_task_wdt_reset(); delay(100); }
  if (WiFi.status() == WL_CONNECTED) {
    backoffMs = 1000;
    configTime(0, 0, "pool.ntp.org", "time.nist.gov");
    LOG(2, "[wifi] connected");
    return true;
  }
  nextAttempt = millis() + backoffMs;
  backoffMs = min<uint32_t>(backoffMs * 2, OOC_MAX_BACKOFF_MS);
  return false;
}

static int httpJson(const char* method, const String& path, const String& body, String* response) {
  if (!connectWifi()) return -1;
  HTTPClient http;
  http.setTimeout(OOC_HTTP_TIMEOUT_MS);
  http.begin(String(OOC_BACKEND_BASE_URL) + path);
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-Token", OOC_DEVICE_TOKEN);
  int code = strcmp(method, "GET") == 0 ? http.GET() : http.POST(body);
  if (response && code > 0) *response = http.getString();
  http.end();
  if (code > 0 && code < 500) lastBackendOk = millis();
  return code;
}

static void sendTelemetry() {
  JsonDocument doc;
  char ts[32];
  isoNow(ts, sizeof ts);
  doc["device_id"] = OOC_DEVICE_ID;
  doc["firmware_version"] = OOC_FIRMWARE_VERSION;
  doc["boot_id"] = bootId;
  doc["sequence_number"] = ++sequenceNumber;
  if (clockSynced()) { doc["device_timestamp"] = ts; doc["timestamp_status"] = "synced"; }
  else doc["timestamp_status"] = "unsynchronized";    // backend uses its receive time
  doc["operating_mode"] = operatingMode();
  doc["source"] = sourceLabel();
  JsonArray readings = doc["readings"].to<JsonArray>();
  for (int i = 0; i < SENSOR_CHANNEL_COUNT; i++) {
    SensorReading r = sensors[i]->read();
    const SensorChannelConfig& c = sensors[i]->config();
    if (r.has_value && r.quality == ReadingQuality::OK && c.electrical_max > c.electrical_min &&
        (r.value < c.electrical_min || r.value > c.electrical_max)) {
      r.quality = ReadingQuality::OUT_OF_RANGE_ELECTRICAL;   // kept as a diagnostic, not a measurement
    }
    JsonObject o = readings.add<JsonObject>();
    o["sensor_id"] = c.sensor_id;
    o["measurement_key"] = c.measurement_key;
    o["unit"] = c.unit;
    o["quality"] = qualityName(r.quality);
    if (r.has_value) o["value"] = r.value; else o["value"] = nullptr;
    if (r.detail) o["detail"] = r.detail;
  }
  String body;
  serializeJson(doc, body);
  int code = httpJson("POST", "/api/v1/telemetry", body, nullptr);
  if (code != 200) LOG(1, "[telemetry] seq %lu -> HTTP %d", (unsigned long)sequenceNumber, code);
}

static void sendHeartbeat() {
  JsonDocument doc;
  doc["firmware_version"] = OOC_FIRMWARE_VERSION;
  doc["boot_id"] = bootId;
  doc["uptime_s"] = millis() / 1000.0;
  doc["free_heap"] = ESP.getFreeHeap();
  doc["rssi_dbm"] = WiFi.RSSI();
  doc["clock_synced"] = clockSynced();
  doc["operating_mode"] = operatingMode();
  doc["safe_state_active"] = safeStateActive;
  JsonObject st = doc["actuator_states"].to<JsonObject>();
  for (int i = 0; i < ACTUATOR_CHANNEL_COUNT; i++) st[actuators[i]->config().actuator_id] = actuators[i]->value();
  String body;
  serializeJson(doc, body);
  httpJson("POST", String("/api/v1/devices/") + OOC_DEVICE_ID + "/heartbeat", body, nullptr);
}

static void ack(const char* commandId, bool applied, float value, const char* detail) {
  JsonDocument doc;
  doc["status"] = applied ? "applied" : "rejected";
  if (applied) doc["applied_value"] = value;
  if (detail) doc["detail"] = detail;
  String body;
  serializeJson(doc, body);
  httpJson("POST", String("/api/v1/devices/") + OOC_DEVICE_ID + "/commands/" + commandId + "/ack", body, nullptr);
}

static void pollCommands() {
  String resp;
  if (httpJson("GET", String("/api/v1/devices/") + OOC_DEVICE_ID + "/commands", "", &resp) != 200) return;
  JsonDocument doc;
  if (deserializeJson(doc, resp)) { LOG(1, "[cmd] malformed command response"); return; }
  for (JsonObject c : doc["commands"].as<JsonArray>()) {
    const char* id = c["command_id"] | "";
    const char* actuatorId = c["actuator_id"] | "";
    const char* type = c["command_type"] | "";
    float ttl = c["ttl_s"] | -1.0f;
    if (!strlen(id) || !strlen(actuatorId) || c["value"].isNull()) { if (strlen(id)) ack(id, false, 0, "malformed command"); continue; }
    if (ttl <= 0) { ack(id, false, 0, "command expired"); continue; }
    float value = c["value"].as<float>();
    ActuatorDriver* a = nullptr;
    for (int i = 0; i < ACTUATOR_CHANNEL_COUNT; i++) if (strcmp(actuators[i]->config().actuator_id, actuatorId) == 0) a = actuators[i];
    if (!a) { ack(id, false, 0, "unknown actuator"); continue; }
    const ActuatorChannelConfig& cfg = a->config();
    if (strcmp(type, "safe_state") == 0) { a->enterSafeState(); ack(id, true, a->value(), "safe state"); continue; }
    if (!cfg.enabled) { ack(id, false, 0, "actuator disabled in firmware"); continue; }
    if (value < cfg.allowed_min || value > cfg.allowed_max) { ack(id, false, 0, "value outside firmware range"); continue; }
    bool ok = a->apply(value);
    if (ok) safeStateActive = false;
    ack(id, ok, a->value(), ok ? nullptr : "driver refused");
  }
}

void setup() {
  Serial.begin(115200);
  snprintf(bootId, sizeof bootId, "%08lx%08lx", (unsigned long)esp_random(), (unsigned long)esp_random());
  for (int i = 0; i < ACTUATOR_CHANNEL_COUNT; i++) actuators[i] = new NullActuatorDriver(ACTUATOR_CHANNELS[i]);
  enterSafeState("boot");
  esp_reset_reason_t reason = esp_reset_reason();
  if (reason == ESP_RST_TASK_WDT || reason == ESP_RST_WDT || reason == ESP_RST_INT_WDT) LOG(1, "[boot] watchdog reset; safe state held");
  for (int i = 0; i < SENSOR_CHANNEL_COUNT; i++) {
#if OOC_USE_MOCK_SENSORS
    sensors[i] = new MockSensorDriver(SENSOR_CHANNELS[i]);
#else
    sensors[i] = new UnconfiguredSensorDriver(SENSOR_CHANNELS[i]);
#endif
    if (!sensors[i]->begin()) LOG(1, "[sensor] %s not available", SENSOR_CHANNELS[i].sensor_id);
  }
  // Task watchdog: panic (and reset) if loop() stops feeding it for OOC_WATCHDOG_TIMEOUT_S.
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 0, 0)
  // ESP-IDF 5.x (Arduino-ESP32 3.x): config-struct API.
  esp_task_wdt_config_t wdt = {.timeout_ms = OOC_WATCHDOG_TIMEOUT_S * 1000, .idle_core_mask = 0, .trigger_panic = true};
  esp_task_wdt_reconfigure(&wdt);
#else
  // ESP-IDF 4.x (Arduino-ESP32 2.x, PlatformIO `espressif32`): updates the timeout and
  // panic setting if the core already started the watchdog, otherwise initialises it.
  esp_task_wdt_init(OOC_WATCHDOG_TIMEOUT_S, true);
#endif
  esp_task_wdt_add(nullptr);
  LOG(2, "[boot] %s fw %s boot %s mode %s", OOC_DEVICE_ID, OOC_FIRMWARE_VERSION, bootId, operatingMode());
}

void loop() {
  esp_task_wdt_reset();
  uint32_t now = millis();
  if (now - lastSample >= OOC_SAMPLE_INTERVAL_MS) { lastSample = now; sendTelemetry(); }
  if (now - lastHeartbeat >= OOC_HEARTBEAT_INTERVAL_MS) { lastHeartbeat = now; sendHeartbeat(); }
  if (now - lastPoll >= OOC_COMMAND_POLL_INTERVAL_MS) { lastPoll = now; pollCommands(); }
  if (!safeStateActive && now - lastBackendOk > OOC_COMMS_LOSS_SAFE_STATE_MS) enterSafeState("backend communication lost");
  delay(5);
}
