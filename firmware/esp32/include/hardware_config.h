#pragma once
// =============================================================================
//  HARDWARE CONFIGURATION - every value below is TBD until the team supplies
//  verified details (board, sensor models, wiring, actuator driver, safe state).
//  Do NOT drive pumps/valves directly from a GPIO: use the driver circuit named
//  in the hardware review.
// =============================================================================

#define OOC_DEVICE_ID "esp32-organ-chip-01"

// Transport: 1 = Wi-Fi HTTP (implemented), serial bridge is documented in README.
#define OOC_TRANSPORT_WIFI_HTTP 1

// Timing (ms)
#define OOC_SAMPLE_INTERVAL_MS 1000
#define OOC_HEARTBEAT_INTERVAL_MS 5000
#define OOC_COMMAND_POLL_INTERVAL_MS 1000
#define OOC_HTTP_TIMEOUT_MS 3000
#define OOC_MAX_BACKOFF_MS 30000
#define OOC_COMMS_LOSS_SAFE_STATE_MS 15000   // enter safe state if backend unreachable this long
#define OOC_WATCHDOG_TIMEOUT_S 10

// Diagnostics: 0 = off, 1 = errors, 2 = info, 3 = verbose
#define OOC_LOG_LEVEL 2

// ---- sensors (TBD) ------------------------------------------------------------
// One entry per configured sensor. sensor_id / measurement_key / unit must match
// config/system.yaml. Pins and addresses are deliberately not assigned.
struct SensorChannelConfig {
  const char* sensor_id;
  const char* measurement_key;
  const char* unit;
  int pin_or_address;       // -1 = NOT CONFIGURED
  float electrical_min;     // raw electrical range accepted by the driver (TBD)
  float electrical_max;
};

static const SensorChannelConfig SENSOR_CHANNELS[] = {
  {"sensor-01", "measurement_01", "TBD", -1, 0.0f, 0.0f},
};
static const int SENSOR_CHANNEL_COUNT = sizeof(SENSOR_CHANNELS) / sizeof(SENSOR_CHANNELS[0]);

// ---- actuators (TBD, disabled) -----------------------------------------------
struct ActuatorChannelConfig {
  const char* actuator_id;
  bool enabled;             // keep false until hardware_verified in the backend config
  float allowed_min;
  float allowed_max;
  float safe_state;         // physically verified safe value (TBD)
  bool safe_state_verified;
};

static const ActuatorChannelConfig ACTUATOR_CHANNELS[] = {
  {"fluid-control-01", false, 0.0f, 0.0f, 0.0f, false},
};
static const int ACTUATOR_CHANNEL_COUNT = sizeof(ACTUATOR_CHANNELS) / sizeof(ACTUATOR_CHANNELS[0]);
