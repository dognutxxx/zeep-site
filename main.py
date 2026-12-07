"""ESP32-S3 MicroPython firmware entry point. Runs on a board reset.

The sampler and classifier execute here even when no browser is connected.
The AP has no upstream network. UI polls are diagnostic traffic, not the
experimental EventGate transmission count.
"""

import asyncio
import dht
import gc
import json
import network
import select
import sys
import time
from machine import ADC, Pin

import config
from lab import Lab, parse_target
from latent_snapshot import SnapshotError, freeze, thaw


def make_adc():
    if config.ADC_PIN is None:
        return None
    if config.ADC_PIN not in range(1, 11):
        raise ValueError("Choose an exposed ESP32-S3 ADC1 pin GPIO1..10 from your schematic")
    adc = ADC(Pin(config.ADC_PIN))
    if config.ADC_ATTEN_DB != 11:
        raise ValueError("This example currently supports only ADC_ATTEN_DB=11")
    adc.atten(ADC.ATTN_11DB)
    return adc


def make_dht():
    return dht.DHT11(Pin(config.DHT_PIN)) if config.DHT_PIN is not None else None


def make_input(pin, pull_up=False):
    """PIR OUT drives its own logic level; only a push button needs pull-up."""
    if pin is None:
        return None
    return Pin(pin, Pin.IN, Pin.PULL_UP) if pull_up else Pin(pin, Pin.IN)


def state_payload(lab, fan1=None, fan2=None, alarm_led=None):
    if hasattr(time, "ticks_ms"):
        lab.refresh_quality(time.ticks_ms())
    state = lab.snapshot()
    state.update({"runtime": "ESP32-S3 / MicroPython", "on_device": True,
                  "sample_ms": config.DHT_SAMPLE_MS if lab.source == "dht11" else config.SAMPLE_MS,
                  "fan1": False if fan1 is None else (fan1.value() == 0),
                  "fan2": False if fan2 is None else (fan2.value() == 0),
                  "alarm_led": False if alarm_led is None else (alarm_led.value() == 1),
                  "heap_free": gc.mem_free(),
                  "latent_snapshot": getattr(lab, "latent_snapshot", None)})
    return state


def freeze_latent(lab):
    record = freeze(lab.latent_engine, config.LATENT_SNAPSHOT_PATH)
    lab.latent_snapshot = {"status": "frozen", "generation": record["generation"],
                           "bytes": record["bytes"], "integrity": record["integrity"]}
    return lab.latent_snapshot


def manual_fan(lab, pin, stage, value):
    enabled = value in ("1", "on", "true")
    if (not enabled and not getattr(lab, "safety_override", False) and
            (lab.safety.level >= stage or lab.quality.status not in ("on_time", "late"))):
        raise ValueError("fan off refused: cooling required or sensor uncertain")
    lab.manual_override = True
    pin.value(0 if enabled else 1)


async def alarm_blink_loop(lab, alarm_led):
    """Blink red alarm LED when temperature >= threshold, otherwise turn it off."""
    if alarm_led is None:
        return
    while True:
        if getattr(lab, "alarm_active", False):
            alarm_led.value(1)
            await asyncio.sleep_ms(300)
            alarm_led.value(0)
            await asyncio.sleep_ms(300)
        else:
            alarm_led.value(0)
            await asyncio.sleep_ms(200)


async def sample_loop(lab, adc, dht_sensor, fan1=None, fan2=None):
    deadline = time.ticks_ms()
    sensor = {"temperature_c": None, "humidity_percent": None}
    while True:
        pipeline_start = time.ticks_us()
        start = pipeline_start
        sensor_read_us = 0
        try:
            if lab.source == "dht11":
                dht_sensor.measure()
                sensor_read_us = time.ticks_diff(time.ticks_us(), pipeline_start)
                t = dht_sensor.temperature()
                start = time.ticks_us()
                # Apply valid raw temperature before any allocation-heavy or
                # fallible inference. Humidity/latent failure cannot block cooling.
                if not -20 <= t <= 80:
                    raise ValueError("invalid raw temperature")
                lab.safety.observe(t)
                lab.alarm_active = lab.safety.alarm
                lab.safety.apply(fan1, fan2, getattr(lab, "manual_override", False))
                sensor["temperature_c"] = t
                sensor["humidity_percent"] = dht_sensor.humidity()
                readback = None
                if fan1 is not None or fan2 is not None:
                    readback = {"readback_level":
                                (1 if fan1 is not None and fan1.value() == 0 else 0) +
                                (1 if fan2 is not None and fan2.value() == 0 else 0)}
                lab.step(sensor=sensor, timestamp_ms=time.ticks_ms(),
                         actuator_feedback=readback)
            else:
                value = adc.read_u16() / 65535.0 if lab.source == "adc" else None
                start = time.ticks_us()
                lab.step(value, timestamp_ms=time.ticks_ms())
            lab.last_error = None
        except MemoryError:
            gc.collect()
            lab.last_error = "low_heap"
            lab.quality.status = "low_heap"
            lab.latent["label"] = "uncertain"
            lab.latent["action"] = "observe"
            lab.latent["confidence"] = 0.0
            lab.latent["semantic_label"] = "uncertain"
            lab.latent["advisory_action"] = "observe"
        except Exception as exc:
            lab.last_error = str(exc)
            if lab.source == "dht11":
                lab.sensor_error("dht11", exc, time.ticks_ms())
        elapsed = time.ticks_diff(time.ticks_us(), start)
        lab.record_runtime_timing(elapsed,
                                  time.ticks_diff(time.ticks_us(), pipeline_start),
                                  sensor_read_us)
        interval = config.DHT_SAMPLE_MS if lab.source == "dht11" else config.SAMPLE_MS
        deadline = time.ticks_add(deadline, interval)
        remaining = time.ticks_diff(deadline, time.ticks_ms())
        if remaining <= 0:
            lab.overruns += 1
            deadline = time.ticks_ms()
            remaining = 1
        await asyncio.sleep_ms(remaining)


async def pir_loop(lab, pir):
    """Poll PIR separately so DHT11's 2 s cadence cannot miss activity."""
    if pir is None:
        return
    while True:
        try:
            lab.observe_pir(bool(pir.value()), time.ticks_ms())
        except Exception as exc:
            lab.sensor_error("pir", exc, time.ticks_ms())
        await asyncio.sleep_ms(config.PIR_SAMPLE_MS)


async def button_loop(lab, button, buzzer):
    """A two-second release toggles Rest Interval; short press is manual test."""
    if button is None:
        return
    pressed_at = None
    while True:
        pressed = not bool(button.value())
        now = time.ticks_ms()
        if pressed and pressed_at is None:
            pressed_at = now
        elif not pressed and pressed_at is not None:
            held = time.ticks_diff(now, pressed_at)
            if held >= 2000:
                lab.rest.toggle(now)
            elif not lab.rest.active and buzzer is not None:
                buzzer.value(1)
                await asyncio.sleep_ms(100)
                buzzer.value(0)
            pressed_at = None
        await asyncio.sleep_ms(25)


async def usb_serial_loop(lab, fan1=None, fan2=None, alarm_led=None):
    """Serve a tiny line protocol over USB/UART; inference stays on-board."""
    poller = select.poll()
    poller.register(sys.stdin, select.POLLIN)
    pending = ""
    discarding = False
    started = None
    while True:
        # A readable byte does not mean a whole line is available. Never wait
        # for a missing newline inside this shared asyncio event loop.
        if started is not None and time.ticks_diff(time.ticks_ms(), started) >= 1000:
            pending = ""
            discarding = True
            started = None
        line = None
        for _ in range(64):  # Bound work per turn, including malformed floods.
            if not poller.poll(0):
                break
            char = sys.stdin.read(1)
            if not char:
                break
            if char == "\n":
                if not discarding:
                    line = pending.strip()
                pending = ""
                discarding = False
                started = None
                break
            if not discarding and char != "\r":
                if started is None:
                    started = time.ticks_ms()
                if len(pending) < 512:
                    pending += char
                else:
                    pending = ""
                    discarding = True
                    started = None
        if line is not None:
            try:
                if line == "~MODELESS STATE":
                    state = state_payload(lab, fan1, fan2, alarm_led)
                    state["runtime"] = "ESP32-S3 / MicroPython via USB Serial"
                    print("~MODELESS " + json.dumps(state, separators=(",", ":")))
                elif line.startswith("~MODELESS CONTROL "):
                    target = line[len("~MODELESS CONTROL "):]
                    _, params = parse_target("/api/control?" + target)
                    op = params.get("op")
                    val = params.get("value")
                    if op == "fan1" and fan1 is not None:
                        lab.refresh_quality(time.ticks_ms())
                        manual_fan(lab, fan1, 1, val)
                        print('~MODELESS {"ok":true,"fan1":%s}' % str(fan1.value()==0).lower())
                    elif op == "fan2" and fan2 is not None:
                        lab.refresh_quality(time.ticks_ms())
                        manual_fan(lab, fan2, 2, val)
                        print('~MODELESS {"ok":true,"fan2":%s}' % str(fan2.value()==0).lower())
                    elif op == "auto":
                        lab.manual_override = False
                        print('~MODELESS {"ok":true,"mode":"auto"}')
                    elif op == "latent_freeze":
                        print("~MODELESS " + json.dumps({"ok": True,
                                                         "latent_snapshot": freeze_latent(lab)}))
                    else:
                        lab.control(params)
                        print('~MODELESS {"ok":true}')
            except Exception as exc:
                print("~MODELESS " + json.dumps({"error": str(exc)}))
        await asyncio.sleep_ms(0 if poller.poll(0) else 10)


async def reply(writer, status, payload, content_type="application/json"):
    body = payload.encode("utf-8")
    writer.write(("HTTP/1.1 %s\r\nContent-Type: %s; charset=utf-8\r\n"
                  "Content-Length: %d\r\nCache-Control: no-store\r\n"
                  "Connection: close\r\n\r\n" % (status, content_type, len(body))).encode())
    writer.write(body)
    await writer.drain()


async def serve_client(reader, writer, lab):
    try:
        # read() is bounded; readline() without a limit could exhaust MCU RAM.
        header = b""
        while b"\r\n\r\n" not in header:
            chunk = await asyncio.wait_for(reader.read(128), 2)
            if not chunk:
                return
            header += chunk
            if len(header) > 2048:
                await reply(writer, "431 Request Header Fields Too Large", "{}")
                return
        line = header.split(b"\r\n", 1)[0].decode("ascii")
        method, target, _ = line.split(" ")
        path, params = parse_target(target)
        if path == "/" and method == "GET":
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                         b"Connection: close\r\nCache-Control: no-store\r\n\r\n")
            with open("index.html", "rb") as page:
                while True:
                    chunk = page.read(768)
                    if not chunk:
                        break
                    writer.write(chunk)
                    await writer.drain()
                    await asyncio.sleep_ms(0)
        elif path == "/api/state" and method == "GET":
            await reply(writer, "200 OK", json.dumps(state_payload(lab)))
        elif path == "/api/control" and method == "POST":
            if params.get("op") == "latent_freeze":
                await reply(writer, "200 OK", json.dumps({"ok": True,
                                                           "latent_snapshot": freeze_latent(lab)}))
            else:
                lab.control(params)
                await reply(writer, "200 OK", '{"ok":true}')
        else:
            await reply(writer, "404 Not Found", '{"error":"Unknown endpoint or method"}')
    except (ValueError, UnicodeError) as exc:
        await reply(writer, "400 Bad Request", json.dumps({"error": str(exc)}))
    except (OSError, asyncio.TimeoutError):
        pass  # Client disconnected or failed to finish a bounded request.
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


async def run():
    if config.SAMPLE_MS < 20:
        raise ValueError("Use SAMPLE_MS >= 20; validate timing on the actual board")
    if config.DHT_SAMPLE_MS < 1000:
        raise ValueError("Use DHT_SAMPLE_MS >= 1000 for DHT11 reliability")
    if not 8 <= len(config.AP_PASSWORD) <= 63 or any(ord(c) > 127 for c in config.AP_PASSWORD):
        raise ValueError("AP_PASSWORD must have 8..63 ASCII characters")
    if not 1 <= len(config.AP_SSID.encode("utf-8")) <= 32:
        raise ValueError("AP_SSID must occupy 1..32 UTF-8 bytes")
    adc = make_adc()
    dht_sensor = make_dht()
    pir = make_input(config.PIR_PIN)
    button = make_input(config.BUTTON_PIN, pull_up=True)
    buzzer = Pin(config.BUZZER_PIN, Pin.OUT, value=0) if config.BUZZER_PIN is not None else None
    fan1 = Pin(config.FAN1_PIN, Pin.OUT, value=1) if getattr(config, "FAN1_PIN", None) is not None else None
    fan2 = Pin(config.FAN2_PIN, Pin.OUT, value=1) if getattr(config, "FAN2_PIN", None) is not None else None
    alarm_led = Pin(config.ALARM_LED_PIN, Pin.OUT, value=0) if getattr(config, "ALARM_LED_PIN", None) is not None else None
    lab = Lab(adc_available=adc is not None, dht_available=dht_sensor is not None,
              latent_dimension=getattr(config, "LATENT_DIMENSION", 4),
              latent_mode=getattr(config, "LATENT_MODE", "float_prototype"),
              telemetry_heartbeat=getattr(config, "TELEMETRY_HEARTBEAT_SAMPLES", 20),
              latent_state_alpha=getattr(config, "LATENT_STATE_ALPHA", 0.5),
              latent_adaptive_memory=getattr(config, "LATENT_ADAPTIVE_MEMORY", False),
              latent_trajectory_gate=getattr(config, "LATENT_TRAJECTORY_GATE", False),
              latent_trajectory_gate_threshold=getattr(
                  config, "LATENT_TRAJECTORY_GATE_THRESHOLD", 2.0),
              latent_humidity_reference_percent=getattr(
                  config, "LATENT_HUMIDITY_REFERENCE_PERCENT", 55.0),
              sample_interval_ms=config.DHT_SAMPLE_MS,
              stage1_temp=config.STAGE1_TEMP, stage2_temp=config.STAGE2_TEMP,
              recovery_temp=config.RECOVERY_TEMP,
              ngram_order=getattr(config, "NGRAM_ORDER", 3),
              ngram_capacity=getattr(config, "NGRAM_CAPACITY", 64),
              ngram_decay_every=getattr(config, "NGRAM_DECAY_EVERY", 128),
              fan_feedback_installed=getattr(config, "FAN_FEEDBACK_INSTALLED", True))
    lab.latent_snapshot = {"status": "none"}
    if getattr(config, "LATENT_RESTORE_ON_BOOT", False):
        try:
            restored = thaw(lab.latent_engine, config.LATENT_SNAPSHOT_PATH)
            if restored is not None:
                lab.latent = lab.latent_engine.current_decision()
                lab.latent["ready"] = True
                lab.latent_snapshot = {"status": "restored",
                                       "generation": restored["generation"],
                                       "bytes": restored["bytes"],
                                       "integrity": restored["integrity"]}
                lab.latent_engine.previous_temperature = None
                lab.latent_engine.previous_humidity = None
                lab.latent_engine.previous_delta_temperature = 0.0
                lab.latent_engine.previous_delta_humidity = 0.0
                lab.latent_engine.ready = False
                lab.latent["ready"] = False
                lab.latent["label"] = "waiting"
                lab.latent["action"] = "observe"
                if lab.baseline.generation:
                    lab.detector.center = lab.baseline.center / 50.0
                    lab.detector.scale = lab.baseline.scale / 50.0
                    lab.detector.ready = True
        except SnapshotError as exc:
            lab.latent_snapshot = {"status": "rejected", "error": str(exc)}
    try:
        network.WLAN(network.WLAN.IF_STA).active(False)
        ap = network.WLAN(network.WLAN.IF_AP)
        ap.active(True)
        ap.config(ssid=config.AP_SSID, key=config.AP_PASSWORD, security=3, max_clients=2)
        print("Modelless Lab: join", config.AP_SSID, "then open http://" + ap.ifconfig()[0])
    except OSError as exc:
        print("Wi-Fi unavailable; local sampling and USB continue:", exc)
    print("Inference runs on ESP32-S3; input defaults to DHT11 when configured.")
    task = asyncio.create_task(sample_loop(lab, adc, dht_sensor, fan1, fan2))
    usb_task = asyncio.create_task(usb_serial_loop(lab, fan1, fan2, alarm_led))
    blink_task = asyncio.create_task(alarm_blink_loop(lab, alarm_led))
    pir_task = asyncio.create_task(pir_loop(lab, pir))
    button_task = asyncio.create_task(button_loop(lab, button, buzzer))
    active = [0]

    async def bounded_client(reader, writer):
        if active[0] >= 4:
            writer.close()
            return
        active[0] += 1
        try:
            await asyncio.wait_for(serve_client(reader, writer, lab), 5)
        except (OSError, asyncio.TimeoutError):
            writer.close()
        finally:
            active[0] -= 1

    try:
        server = await asyncio.start_server(bounded_client, "0.0.0.0", 80)
    except OSError as exc:
        server = None
        print("HTTP unavailable; local sampling and USB continue:", exc)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        task.cancel()
        usb_task.cancel()
        blink_task.cancel()
        pir_task.cancel()
        button_task.cancel()
        if server is not None:
            server.close()
            await server.wait_closed()


def start():
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("Lab stopped; Ctrl-D restarts main.py")


if __name__ == "__main__":
    start()
