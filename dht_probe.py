"""One-time DHT11 wiring probe for the exposed, safe GPIO candidates."""

import dht
from machine import Pin

PINS = (1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 21)
found = []
for pin_number in PINS:
    try:
        sensor = dht.DHT11(Pin(pin_number))
        sensor.measure()
        found.append((pin_number, sensor.temperature(), sensor.humidity()))
    except OSError:
        pass
print("dht_candidates=", found)
