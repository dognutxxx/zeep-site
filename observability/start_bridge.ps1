$config = Get-Content "$PSScriptRoot/.env" | ConvertFrom-StringData
$arguments = @(
    "$PSScriptRoot/../unified_bridge.py", "--port", "COM4",
    "--influx-url", "http://127.0.0.1:8086",
    "--influx-token", $config.INFLUX_TOKEN,
    "--influx-org", $config.INFLUX_ORG,
    "--influx-bucket", $config.INFLUX_BUCKET
)
& python @arguments
