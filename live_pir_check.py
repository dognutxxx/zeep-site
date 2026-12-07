import serial
import time
import json

def test():
    try:
        s = serial.Serial('COM4', 115200, timeout=1)
    except Exception as e:
        print(f"Error opening COM4: {e}")
        return

    # flush buffer
    s.reset_input_buffer()
    time.sleep(0.1)

    print("==================================================")
    print("Reading GPIO 5 state continuously for 15 seconds.")
    print(">>> Please wave your hand repeatedly in front of SR501 <<<")
    print("==================================================")

    start = time.time()
    last_val = None
    count = 0

    while time.time() - start < 15:
        s.write(b"~MODELESS STATE\n")
        # Read until we get a line
        line = s.readline().decode('utf-8', errors='replace').strip()
        if "~MODELESS " in line:
            json_str = line[line.find("~MODELESS ") + len("~MODELESS "):]
            try:
                data = json.loads(json_str)
                pir_high = data.get("pir_high")
                count += 1
                if pir_high != last_val:
                    status_text = "🔴 DETECTED MOTION (HIGH) 🔴" if pir_high else "⚪ QUIET (LOW)"
                    print(f"[{time.strftime('%H:%M:%S')}] {status_text}")
                    last_val = pir_high
                else:
                    print(f".", end="", flush=True)
            except Exception:
                pass
        time.sleep(0.3)

    print("\n\nDone testing. Final reading: pir_high =", last_val)
    s.close()

if __name__ == "__main__":
    test()
