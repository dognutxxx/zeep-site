# Hand-run hardware/cloud scripts named test_*.py. Importing them opens COM4 (one sends Ctrl-C and
# halts the board) or calls the NVIDIA API, so pytest must never collect them.
collect_ignore = [
    "test_dht11_direct.py",
    "test_pir_direct.py",
    "test_raw.py",
    "test_uart.py",
    "test_nv_api.py",
    "test_alert.py",
]
