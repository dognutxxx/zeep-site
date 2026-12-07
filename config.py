"""Deployment configuration for the ESP32-S3-N16R8 with DHT11 on GPIO4."""

AP_SSID = "Modelless-Lab"
AP_PASSWORD = "modelless-demo"  # At least 8 characters; change for your exhibit.
SAMPLE_MS = 50
DHT_PIN = 4
DHT_SAMPLE_MS = 2000
LATENT_DIMENSION = 4  # Float-prototype baseline; INT8 associative mode is fixed at 16D.
LATENT_MODE = "int8_associative"  # Experimental board runtime; retain float_prototype for A/B.
LATENT_STATE_ALPHA = 0.5  # 1/2 EMA: preserves short state while tracking temperature transitions.
LATENT_ADAPTIVE_MEMORY = False  # Keep named semantic anchors frozen; no label drift.
LATENT_TRAJECTORY_GATE = True  # Reset stale EMA state when an abrupt trajectory reverses/stops.
LATENT_TRAJECTORY_GATE_THRESHOLD = 2.0  # Acceleration in normalized two-second coordinates.
# Measured in the computer case: the stable 5-minute tail was 37-39%RH.
# This only recentres the internal humidity coordinate; semantic humid remains
# anchored at 75%RH / the 82%RH prototype.
LATENT_HUMIDITY_REFERENCE_PERCENT = 38.0
TELEMETRY_HEARTBEAT_SAMPLES = 30  # 60 s at the DHT11's 2 s sampling interval.
LATENT_SNAPSHOT_PATH = "latent_state"  # Explicit freeze only; never write each sensor tick.
LATENT_RESTORE_ON_BOOT = True
PIR_PIN = None  # Disabled; temperature/humidity monitoring only.
BUTTON_PIN = None  # Optional external button; do not use the boot strap pin.
BUZZER_PIN = None  # Optional manual-test buzzer; never activated during Rest Interval.
PIR_SAMPLE_MS = 250
ADC_PIN = None  # Set only after checking your board's schematic: ADC1 GPIO.
ADC_ATTEN_DB = 11
FAN1_PIN = 6  # Relay IN1 (Active-Low: 0=ON, 1=OFF)
FAN2_PIN = 7  # Relay IN2 (Active-Low: 0=ON, 1=OFF)
# Keep this False during the GPIO/relay demonstration with no fan attached.
# Change to True only after a physical fan is installed; then temperature-based
# fan diagnosis (fan_too_weak/fan_failed) becomes active.
FAN_FEEDBACK_INSTALLED = False
ALARM_LED_PIN = 17  # Dedicated Red LED for Temp Alarm (Active-High: 1=ON, 0=OFF)

# Consistent Ventilation & Alarm Thresholds
EARLY_WARNING_TEMP = 33.5   # Advisory only; raw VentilationPolicy owns relay commands.
STAGE1_TEMP = 34.0          # Stage 1: Fan 1 ON + Red LED Alert
STAGE2_TEMP = 36.0          # Stage 2: Fan 1 + Fan 2 ON (Emergency)
RECOVERY_TEMP = 32.0        # Recovery: Turn OFF all fans & LED when temp < 32C
NGRAM_ORDER = 3              # Bounded symbolic transition context.
NGRAM_CAPACITY = 64          # Maximum stored context→token transitions.
NGRAM_DECAY_EVERY = 128      # Half counts periodically; no unbounded growth.
