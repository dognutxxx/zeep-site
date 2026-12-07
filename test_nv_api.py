import urllib.request
import json
import os

url = "https://integrate.api.nvidia.com/v1/chat/completions"
headers = {
    "Authorization": "Bearer " + os.environ["NVIDIA_API_KEY"],
    "Content-Type": "application/json"
}
# Test with a fast model available in the list
payload = {
    "model": "meta/llama-3.2-11b-vision-instruct",
    "messages": [{"role": "user", "content": "Hello, say pong"}],
    "max_tokens": 15
}

req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers=headers)
try:
    with urllib.request.urlopen(req, timeout=10) as resp:
        res = json.loads(resp.read().decode('utf-8'))
        print("SUCCESS! Model response:", res["choices"][0]["message"]["content"])
except Exception as e:
    print("Error:", e)
