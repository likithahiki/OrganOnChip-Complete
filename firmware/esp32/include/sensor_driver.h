#pragma once
#include <Arduino.h>
#include "hardware_config.h"

// Common result returned by every sensor driver (hardware abstraction layer).
enum class ReadingQuality { OK, SENSOR_UNAVAILABLE, PARSE_ERROR, OUT_OF_RANGE_ELECTRICAL, COMM_ERROR };

inline const char* qualityName(ReadingQuality q) {
  switch (q) {
    case ReadingQuality::OK: return "ok";
    case ReadingQuality::SENSOR_UNAVAILABLE: return "sensor_unavailable";
    case ReadingQuality::PARSE_ERROR: return "parse_error";
    case ReadingQuality::OUT_OF_RANGE_ELECTRICAL: return "out_of_range_electrical";
    default: return "comm_error";
  }
}

struct SensorReading {
  bool has_value;
  float value;
  ReadingQuality quality;
  const char* detail;
};

class SensorDriver {
 public:
  explicit SensorDriver(const SensorChannelConfig& cfg) : cfg_(cfg) {}
  virtual ~SensorDriver() = default;
  virtual bool begin() = 0;
  virtual SensorReading read() = 0;
  const SensorChannelConfig& config() const { return cfg_; }

 protected:
  const SensorChannelConfig& cfg_;
};

// Mock driver for development without hardware. Values are labelled
// source="simulated" by the telemetry layer when OOC_USE_MOCK_SENSORS=1.
class MockSensorDriver : public SensorDriver {
 public:
  using SensorDriver::SensorDriver;
  bool begin() override { return true; }
  SensorReading read() override {
    float t = millis() / 1000.0f;
    return {true, 50.0f + 2.0f * sinf(t / 30.0f) + (random(-100, 100) / 200.0f), ReadingQuality::OK, nullptr};
  }
};

// Placeholder for a real driver. It refuses to report values until the sensor
// model, interface and pin/address are configured.
class UnconfiguredSensorDriver : public SensorDriver {
 public:
  using SensorDriver::SensorDriver;
  bool begin() override { return false; }
  SensorReading read() override {
    return {false, 0.0f, ReadingQuality::SENSOR_UNAVAILABLE, "sensor driver NOT CONFIGURED"};
  }
};
