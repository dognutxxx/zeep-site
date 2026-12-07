"""Apple Watch BLE Heart Rate (0x180D / 0x2A37) receiver + Modelless Sleep Advisory.

Captures authorized Bluetooth SIG Heart Rate broadcasts from an Apple Watch
bridge app (e.g., HeartCast, BlueHeart, Echo Heart Rate, Pulsoid) on Windows
using ``bleak``, parses BPM + Sensor Contact + RR-Intervals (for RMSSD HRV),
and feeds them into ``core.FrozenMAD`` for personalized modelless sleep tracking.

Usage:
    python examples/iot_esp32s3/apple_watch_ble.py --scan
    python examples/iot_esp32s3/apple_watch_ble.py
    python examples/iot_esp32s3/apple_watch_ble.py --simulate
"""

from __future__ import annotations

import argparse
import asyncio
from collections import deque
import math
import struct
import sys
import time

# Prevent Windows PowerShell cp874/charmap crash on Thai text (memory.md §3.5).
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

from core import FrozenMAD  # noqa: E402

HR_SERVICE_UUID = "0000180d-0000-1000-8000-00805f9b34fb"
HR_MEASUREMENT_UUID = "00002a37-0000-1000-8000-00805f9b34fb"


def parse_heart_rate_measurement(data: bytes | bytearray) -> dict:
    """Decode a standard Bluetooth SIG 0x2A37 Heart Rate Measurement packet.

    Spec layout (GATT Specification Supplement):
      Byte 0 (Flags):
        Bit 0   : 0 = HR UINT8, 1 = HR UINT16 (little-endian)
        Bits 1-2: Sensor Contact Status (0/1 = unsupported, 2 = no contact, 3 = contact)
        Bit 3   : Energy Expended field present (UINT16, 2 bytes)
        Bit 4   : RR-Interval values present (one or more UINT16 in 1/1024 s)
    """
    if len(data) < 2:
        raise ValueError("0x2A37 packet too short (need at least 2 bytes)")

    flags = data[0]
    is_uint16 = bool(flags & 0x01)
    contact_bits = (flags >> 1) & 0x03
    has_energy = bool(flags & 0x08)
    has_rr = bool(flags & 0x10)

    offset = 1
    if is_uint16:
        if len(data) < offset + 2:
            raise ValueError("truncated UINT16 heart rate")
        bpm = struct.unpack_from("<H", data, offset)[0]
        offset += 2
    else:
        bpm = data[offset]
        offset += 1

    if contact_bits in (0, 1):
        sensor_contact = None  # Watch app does not report wrist-contact bit
    else:
        sensor_contact = contact_bits == 3

    energy_kj = None
    if has_energy:
        if len(data) < offset + 2:
            raise ValueError("truncated Energy Expended field")
        energy_kj = struct.unpack_from("<H", data, offset)[0]
        offset += 2

    rr_intervals_ms = []
    if has_rr:
        while offset + 2 <= len(data):
            raw_rr = struct.unpack_from("<H", data, offset)[0]
            offset += 2
            if raw_rr > 0:
                rr_intervals_ms.append(round(raw_rr * 1000.0 / 1024.0, 2))

    return {
        "bpm": bpm,
        "sensor_contact": sensor_contact,
        "energy_kj": energy_kj,
        "rr_ms": rr_intervals_ms,
    }


def build_hr_packet(
    bpm: int,
    rr_ms_list: list[float] | None = None,
    sensor_contact: bool | None = True,
) -> bytes:
    """Encode a synthetic 0x2A37 packet for unit tests and --simulate rehearsal."""
    flags = 0
    if bpm > 255:
        flags |= 0x01
    if sensor_contact is True:
        flags |= 0x06
    elif sensor_contact is False:
        flags |= 0x04
    if rr_ms_list:
        flags |= 0x10

    out = bytearray([flags])
    if bpm > 255:
        out.extend(struct.pack("<H", bpm))
    else:
        out.append(bpm & 0xFF)

    if rr_ms_list:
        for rr_ms in rr_ms_list:
            raw_rr = max(1, min(65535, int(round(rr_ms * 1024.0 / 1000.0))))
            out.extend(struct.pack("<H", raw_rr))
    return bytes(out)


def compute_rmssd(rr_window_ms: deque[float] | list[float]) -> float | None:
    """Modelless time-domain HRV metric: Root Mean Square of Successive Differences."""
    items = list(rr_window_ms)
    if len(items) < 3:
        return None
    sq_diffs = []
    for prev, curr in zip(items, items[1:]):
        diff = curr - prev
        # Filter obvious missed-beat artifacts (> 350 ms jump between adjacent beats)
        if abs(diff) <= 350.0:
            sq_diffs.append(diff * diff)
    if len(sq_diffs) < 2:
        return None
    return round(math.sqrt(sum(sq_diffs) / len(sq_diffs)), 2)


class SleepVitalsTracker:
    """Modelless personalized sleep-state & smart-bed safety advisor.

    Uses ``core.FrozenMAD`` to learn the sleeper's resting heart-rate baseline
    during pre-sleep relaxation, combines it with rolling BPM stability and
    RMSSD HRV (when RR-intervals are present), and applies deterministic bed
    movement rules (never move the bed during deep sleep or off-wrist faults).
    """

    def __init__(self, calibration_size: int = 10, cooldown_s: float = 1200.0):
        self.hr_mad = FrozenMAD(
            calibration_size=calibration_size,
            threshold=3.0,
            scale_floor=1.5,
        )
        self.bpm_window: deque[int] = deque(maxlen=10)
        self.rr_window_ms: deque[float] = deque(maxlen=24)
        self.cooldown_s = cooldown_s
        self.last_bed_action_ts: float | None = None

    def observe(self, parsed: dict, now: float | None = None) -> dict:
        now = time.monotonic() if now is None else now
        bpm = int(parsed["bpm"])
        contact = parsed["sensor_contact"]

        # 1. Sensor Quality Gate: loose watch or zero BPM -> lock actuator
        if contact is False or not (30 <= bpm <= 220):
            return {
                "ready": self.hr_mad.ready,
                "bpm": bpm,
                "rmssd_ms": compute_rmssd(self.rr_window_ms),
                "baseline_bpm": self.hr_mad.center,
                "deviation_score": None,
                "state": "sensor_off_wrist",
                "bed_advisory": "LOCK_HOLD (นาฬิกาไม่แนบข้อมือ/ค่าผิดปกติ ห้ามขยับเตียง)",
            }

        for rr in parsed.get("rr_ms", ()):
            if 300.0 <= rr <= 2000.0:
                self.rr_window_ms.append(rr)
        self.bpm_window.append(bpm)

        mad = self.hr_mad.observe(float(bpm))
        rmssd = compute_rmssd(self.rr_window_ms)

        if not mad["ready"] or mad["score"] is None:
            collected = len(self.hr_mad._baseline)
            total = self.hr_mad.calibration_size
            done = mad["ready"]
            return {
                "ready": done,
                "bpm": bpm,
                "rmssd_ms": rmssd,
                "baseline_bpm": mad["center"],
                "deviation_score": None,
                "state": "baseline_locked" if done else f"calibrating ({collected}/{total})",
                "bed_advisory": "OBSERVE (กำลังเก็บค่าชีพจรอ้างอิงเฉพาะบุคคล)",
            }

        center = mad["center"]
        scale = mad["scale"]
        signed_z = (bpm - center) / scale
        recent_bpm = list(self.bpm_window)[-4:]
        bpm_spread = max(recent_bpm) - min(recent_bpm)

        # Deterministic classification without neural weights (works with or without RR-intervals)
        if signed_z <= -1.5 and bpm_spread <= 3 and (rmssd is None or rmssd >= 25.0):
            state = "deep_sleep_candidate"
            advisory = "KEEP_STILL (แนวโน้มหลับลึก ห้ามขยับเตียงรบกวน)"
        elif signed_z >= 3.0:
            state = "arousal_or_distress"
            in_cooldown = (
                self.last_bed_action_ts is not None
                and (now - self.last_bed_action_ts) < self.cooldown_s
            )
            if in_cooldown:
                advisory = "COOLDOWN_HOLD (ชีพจรพุ่งสูง แต่ติดเวลาพักมอเตอร์เตียง)"
            else:
                self.last_bed_action_ts = now
                advisory = "HEAD_UP_8_DEG (ชีพจรพุ่งผิดปกติ แนะนำยกหัวเตียงช้าๆ 8°)"
        elif -1.5 < signed_z <= 0.5 and bpm_spread <= 4:
            state = "sleep_onset_relaxed"
            advisory = "GENTLE_FLAT_READY (ผ่อนคลายนิ่ง คงระดับเตียงสบาย)"
        else:
            state = "light_or_awake"
            advisory = "OBSERVE (ติดตามสัญญาณปกติ)"

        return {
            "ready": True,
            "bpm": bpm,
            "rmssd_ms": rmssd,
            "baseline_bpm": round(center, 1),
            "deviation_score": round(signed_z, 2),
            "state": state,
            "bed_advisory": advisory,
        }


def _format_row(parsed: dict, decision: dict) -> str:
    rr_text = f"{decision['rmssd_ms']:5.1f} ms" if decision["rmssd_ms"] is not None else "  n/a   "
    base_text = f"{decision['baseline_bpm']:5.1f}" if decision["baseline_bpm"] is not None else "  -- "
    z_text = f"{decision['deviation_score']:+5.2f}" if decision["deviation_score"] is not None else "  -- "
    return (
        f"HR: {parsed['bpm']:3d} bpm | Baseline: {base_text} | Z-MAD: {z_text} | "
        f"HRV(RMSSD): {rr_text} | State: {decision['state']:<20} | {decision['bed_advisory']}"
    )


async def scan_ble_devices(timeout: float = 6.0, name_filter: str | None = None):
    from bleak import BleakScanner
    from bleak.exc import BleakBluetoothNotAvailableError

    print(f"กำลังสแกนหาสัญญาณ BLE รอบตัวเป็นเวลา {timeout:.1f} วินาที...")
    try:
        discovered = await BleakScanner.discover(timeout=timeout, return_adv=True)
    except BleakBluetoothNotAvailableError as exc:
        print("\n[!] Bluetooth บนเครื่อง Windows ยังปิดอยู่ หรือไม่พบตัวรับ Bluetooth")
        print("    วิธีแก้: เปิด Settings -> Bluetooth & devices -> สลับเป็น On แล้วรันใหม่")
        print(f"    รายละเอียด: {exc}")
        return []

    hr_matches = []
    other_devices = []
    needle = name_filter.lower() if name_filter else None

    for address, (device, adv) in discovered.items():
        uuids = [str(u).lower() for u in (adv.service_uuids or [])]
        dev_name = device.name or adv.local_name or "(ไม่ระบุชื่อ)"
        is_hr = HR_SERVICE_UUID in uuids
        name_hit = needle is not None and needle in dev_name.lower()
        entry = (address, dev_name, adv.rssi, uuids, is_hr)
        if is_hr or name_hit:
            hr_matches.append(entry)
        else:
            other_devices.append(entry)

    hr_matches.sort(key=lambda x: x[2] if x[2] is not None else -999, reverse=True)
    other_devices.sort(key=lambda x: x[2] if x[2] is not None else -999, reverse=True)

    print(f"\nพบอุปกรณ์ BLE ทั้งหมด {len(discovered)} รายการ:")
    if hr_matches:
        print("\n=== อุปกรณ์ที่ส่ง Heart Rate Service (0x180D) หรือตรงตามชื่อที่ค้นหา ===")
        for addr, name, rssi, uuids, is_hr in hr_matches:
            tag = "[0x180D HR]" if is_hr else "[NAME MATCH]"
            print(f"  * {tag} {name:<28} Address: {addr}  RSSI: {rssi} dBm")
    else:
        print("\n[!] ยังไม่พบอุปกรณ์ที่กระจายสัญญาณ Heart Rate (0x180D)")
        print("    ตรวจเช็กบน Apple Watch / iPhone:")
        print("    1. ลงแอปฟรี เช่น HeartCast, BlueHeart หรือ Echo Heart Rate")
        print("    2. เปิดแอปบน iPhone + Apple Watch อนุญาต HealthKit แล้วกด Start Broadcast")
        print("    3. อย่าเพิ่งจับคู่ในหน้า Bluetooth Settings ของก้อน Windows ให้สคริปต์นี้จับเองโดยตรง")

    if other_devices:
        print("\n--- อุปกรณ์ BLE อื่นๆ ในระยะใกล้ (10 อันดับสัญญาณแรงสุด) ---")
        for addr, name, rssi, _, _ in other_devices[:10]:
            print(f"    {name:<30} Address: {addr}  RSSI: {rssi} dBm")

    return hr_matches


async def stream_from_watch(
    address: str | None = None,
    name_filter: str | None = None,
    calibration_size: int = 10,
):
    from bleak import BleakClient

    tracker = SleepVitalsTracker(calibration_size=calibration_size)

    if not address:
        matches = await scan_ble_devices(timeout=6.0, name_filter=name_filter)
        if not matches:
            return
        address, chosen_name, rssi, _, _ = matches[0]
        print(f"\nกำลังเชื่อมต่อไปยัง: {chosen_name} ({address}, RSSI {rssi} dBm) ...")

    disconnected_event = asyncio.Event()

    def _on_disconnect(_client):
        print("\n[!] สัญญาณ BLE หลุด -> LOCK_HOLD (ล็อกเตียงให้อยู่นิ่งอัตโนมัติ)")
        disconnected_event.set()

    def _on_hr_data(_sender, raw_bytes: bytearray):
        try:
            parsed = parse_heart_rate_measurement(raw_bytes)
            decision = tracker.observe(parsed)
            print(_format_row(parsed, decision))
        except ValueError as err:
            print(f"[warn] ข้ามแพ็กเก็ตที่อ่านไม่ได้: {err}")

    async with BleakClient(address, disconnected_callback=_on_disconnect) as client:
        print("เชื่อมต่อสำเร็จ! กำลังรับข้อมูล Heart Rate (0x2A37) แบบ Real-time (กด Ctrl+C เพื่อหยุด)\n")
        await client.start_notify(HR_MEASUREMENT_UUID, _on_hr_data)
        try:
            await disconnected_event.wait()
        finally:
            if client.is_connected:
                await client.stop_notify(HR_MEASUREMENT_UUID)


def run_simulation():
    """Rehearse the exact 0x2A37 byte-parser + FrozenMAD sleep advisor offline."""
    print("=== โหมดจำลองสัญญาณ BLE 0x2A37 จาก Apple Watch (Desktop Rehearsal) ===\n")
    tracker = SleepVitalsTracker(calibration_size=8, cooldown_s=60.0)
    synthetic_stream = [
        # 1. Pre-sleep baseline (8 samples around 64-66 bpm, normal RR ~920 ms)
        (65, [920, 930], True),
        (64, [938, 925], True),
        (66, [910, 922], True),
        (65, [928, 935], True),
        (64, [940, 930], True),
        (65, [922, 918], True),
        (66, [912, 926], True),
        (65, [930, 924], True),
        # 2. Relaxing sleep onset
        (63, [950, 962], True),
        (62, [968, 975], True),
        # 3. Entering Deep Sleep candidate (lower steady HR ~57-58 bpm + higher HRV RMSSD)
        (58, [1020, 1068], True),
        (57, [1015, 1072], True),
        (58, [1022, 1065], True),
        (57, [1018, 1075], True),
        # 4. Breathing distress / arousal spike (HR jumps to 78 bpm)
        (78, [770, 760], True),
        (79, [755, 762], True),
        # 5. Loose strap / off-wrist safety lock check
        (0, [], False),
    ]

    fake_clock = 0.0
    for bpm, rr_list, contact in synthetic_stream:
        fake_clock += 5.0
        packet = build_hr_packet(bpm, rr_ms_list=rr_list, sensor_contact=contact)
        parsed = parse_heart_rate_measurement(packet)
        decision = tracker.observe(parsed, now=fake_clock)
        print(_format_row(parsed, decision))


def main():
    parser = argparse.ArgumentParser(
        description="Capture Apple Watch BLE Heart Rate (0x180D) for Modelless Sleep Advisory"
    )
    parser.add_argument("--scan", action="store_true", help="สแกนหาอุปกรณ์ BLE รอบตัวแล้วจบการทำงาน")
    parser.add_argument("--address", type=str, default=None, help="ระบุ BLE Address เป้าหมายโดยตรง")
    parser.add_argument("--name", type=str, default=None, help="กรองชื่ออุปกรณ์ เช่น HeartCast หรือ iPhone")
    parser.add_argument("--calibration", type=int, default=10, help="จำนวนตัวอย่างเก็บค่า Baseline เริ่มต้น")
    parser.add_argument("--simulate", action="store_true", help="รันจำลองแพ็กเก็ต 0x2A37 เพื่อทดสอบระบบทันที")
    args = parser.parse_args()

    if args.simulate:
        run_simulation()
        return

    try:
        if args.scan:
            asyncio.run(scan_ble_devices(timeout=6.0, name_filter=args.name))
        else:
            asyncio.run(
                stream_from_watch(
                    address=args.address,
                    name_filter=args.name,
                    calibration_size=args.calibration,
                )
            )
    except KeyboardInterrupt:
        print("\nหยุดการรับสัญญาณเรียบร้อย")


if __name__ == "__main__":
    main()
