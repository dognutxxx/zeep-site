# zeep app ↔ pod server API

The app reaches a pod two ways. Both are supported.

| Path | Use it for | Server sees it? |
|---|---|---|
| Bluetooth, phone → pod | control with no network | Yes, only if the app or pod reports it back through `controls` on `/api/zeep/ingest` (below) |
| HTTPS, phone → this server | control, sleep coaching, survey | Yes, through `/api/app/action` |

## Pairing (one stay)

- The token is minted at check-in, changes every stay, and is revoked at check-out. A token from an earlier stay returns 403.
- The staff screen reads `GET /api/pod/pairing?pod=<POD_ID>` and gets `{pod_id, token, qr}`. It returns 404 when nobody is in the pod.
- QR payload: `zeep://pair?site=<profile>&pod=<POD_ID>&token=<token>`. The dashboard shows it in the zeep panel.

## `POST /api/app/action`

Header `Content-Type: application/json`. Body: `{"pod_id", "pair_token", "op", ...op fields}`.

Language: pass `lang` (`th`, `en` or `zh`) at check-in; any other value is refused (omit it for the site default). Every voice line, sleep-coaching message and spoken report for that stay then uses that language.

| op | fields | notes |
|---|---|---|
| `pod_control` | `key` = door, warm, brightness, star, red_head/body/feet, ac (+`temp`), ac_temp, aroma, steam; `value` | The AI won't override a setting the person made for 30 min. While the person is in bed (wind-down, asleep, wake window) AC off, light above 30% and warm light at a brightness above 30% are refused, and the reply names the refused control; the wake sequence brightens the cabin. A feature the site's profile switches off (e.g. aroma/steam/star at security_shift, aroma at corporate_nap) is refused. After a sensitive treatment (beauty_clinic laser/peel) the AC set point is locked and aroma is refused |
| `set_angles` | `head` 0–26, `knee` 0–18, or `preset`: `flat` (0°/0°) or `zero_g` (head 6°, knee 10°, the relax position) | A check-in starts flat. Needs the wrist strap on. Refused in deep sleep (stage N3) for moves over 2° |
| `sleep_coach` | — | Spoken MedGemma tip. Only after the door has closed and the welcome has played, at most 3 per stay, 20 min apart. Abnormal vitals go to staff instead |
| `survey` | `q_sleep`, `q_refreshed`, `q_temp` (or `q_kss` / profile kind) | Accepted only after the wake ramp (`survey_pending` true); earlier it is refused with 409 |
| `ai_auto` | `value` true/false | |

Responses:
- 200 `{ok:true, message, pod:{status, wake_phase, controls, head_deg, coach_state, survey_pending, report}}`. Only this pod's data is returned, never the fleet.
  - `report` appears once the wake ramp completes and is `null` before that. Fields: `time_in_bed_min`, `sleep_min`, `onset_min`, `awakenings`, `waso_min`, `efficiency_pct`, `deep_pct`, `rem_pct`, `light_pct`, `snore_min`, `min_spo2`, `apnea_max`, `coach_n`, `screen_concern` and `tip`. These are sleep-diary (CBT-I) metrics, not a diagnosis.
- 403 for a bad or expired token.
- 409 when the op isn't allowed (staff ops such as checkout or UV-C), or when a rule refuses the request.

The app channel isn't bound by the view-only rule for staff consoles (corporate, security). The person inside owns the cabin.

## Sensor push and Bluetooth changes → `POST /api/zeep/ingest`

The app pushes the pod's sensors every few seconds. The body must carry the stay's `pair_token`, the same token as `/api/app/action`. A missing, wrong or expired token returns 403 and changes nothing.

```json
{"pod_id":"BKK-07", "pair_token":"<token>",
 "bpm":62, "spo2":97, "resp_rpm":15, "temp_c":25, "humidity_rh":60, "co2_ppm":800, "light_lux":1,
 "noise_dba":40, "snore_db":44, "apnea_events":0, "sleep_score":70, "stage_code":"N2",
 "stages_pct":{"wake":10,"n1":40,"n2":30,"n3":10,"rem":10}, "contact":true,
 "controls":{"ac":true, "ac_temp":21, "warm":true, "brightness":3, "star":false, "door":"closed"}}
```

- `snore_db` is the app's snore detector, optional. Snoring means `snore_db` ≥ 58 or `apnea_events` ≥ 3. Without `snore_db` the server infers no snoring: `noise_dba` is room noise only.
- `sleep_score` is optional. When it is missing the server shows no score instead of inventing one.
- `controls` holds settings the person changed over Bluetooth. Every field is optional. The server mirrors them on the staff screen and holds them against AI changes for 30 min. The rules of `pod_control` apply (in bed: no AC off / light above 30%; profile feature flags; a clinic's locked AC set point): a refused setting is not mirrored, and the pod's note says so.
- Until the first packet of a stay arrives, a live site (`--no-demo`) shows the pod as `ZEEP_WAITING` with no readings; after 120 s without a packet it raises the same critical "lost feed" alert as a feed that stopped.

Responses (only this pod, never the fleet):
- 200 `{ok:true, message, pod:{...}}`, the same `pod` object as `/api/app/action`.
- 403 `{ok:false, message}` for a missing, wrong or expired token.
- 400 `{ok:false, message}` for malformed or wrongly typed input, checked before anything is applied: a reading that is not a finite number (`"abc"`, `"nan"`), `controls` that is not an object, `ac`/`warm`/`star`/`contact` that are not `true`/`false`, a `door` other than `"open"`/`"closed"`, an unknown `stage_code`. The message names the field.
- 409 `{ok:false, message}` for well-formed input a rule refuses: an unknown pod or a reading outside its plausible range (e.g. `spo2` 500).

## Server limits

- Every request must name this server in `Host`: `127.0.0.1`, `localhost`, `[::1]`, the `--host` address, or a name given with `--allow-host` (repeatable, e.g. the reverse proxy's public name). Anything else gets 403. This blocks DNS-rebinding pages.
- A POST body over 64 KiB gets 413. A malformed or wrongly typed field gets 400 with `{ok:false, message}`; the message names the field when the server knows it and never carries Python's own error text.

## Not done yet

- The server listens on 127.0.0.1. Reaching it from a phone needs HTTPS through a reverse proxy, and staff login for `/api/pod/pairing`.
- Tests: `test_sleep_pod_server.py` (app channel, token lifecycle, ingest auth, Bluetooth sync, limits). Manual cases: section H of the test-case doc.
