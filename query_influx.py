import urllib.request
import json
import os

token = os.environ["INFLUX_TOKEN"]
org = 'modelless-lab'

query = """
from(bucket: "iot")
  |> range(start: -1h)
  |> filter(fn: (r) => r._measurement == "iot_reading")
  |> limit(n: 10)
"""

req = urllib.request.Request(
    'http://127.0.0.1:8086/api/v2/query?org=' + org,
    data=json.dumps({'query': query, 'type': 'flux'}).encode('utf-8'),
    headers={
        'Authorization': 'Token ' + token,
        'Content-Type': 'application/json',
        'Accept': 'application/csv'
    }
)

try:
    with urllib.request.urlopen(req) as response:
        csv_data = response.read().decode('utf-8')
        print(csv_data)
except Exception as e:
    print('Error:', e)
