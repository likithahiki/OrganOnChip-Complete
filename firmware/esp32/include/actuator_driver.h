#pragma once
#include <Arduino.h>
#include "hardware_config.h"

// Actuator abstraction. The only implementation shipped here is a "null"
// driver that records the requested value without energising any output.
// A real driver must be written for the verified driver circuit.
class ActuatorDriver {
 public:
  explicit ActuatorDriver(const ActuatorChannelConfig& cfg) : cfg_(cfg), value_(cfg.safe_state) {}
  virtual ~ActuatorDriver() = default;
  virtual bool apply(float value) = 0;
  virtual void enterSafeState() = 0;
  float value() const { return value_; }
  const ActuatorChannelConfig& config() const { return cfg_; }

 protected:
  const ActuatorChannelConfig& cfg_;
  float value_;
};

class NullActuatorDriver : public ActuatorDriver {
 public:
  using ActuatorDriver::ActuatorDriver;
  bool apply(float value) override {
    if (!cfg_.enabled) return false;
    value_ = value;       // no physical output
    return true;
  }
  void enterSafeState() override { value_ = cfg_.safe_state; }
};
