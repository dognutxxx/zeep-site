# AGENTS.md — ZEEP sleep pod console

Read this file before you change anything. `README.md` is the human overview. This file holds what an
agent needs to set up the machine, run the system, and change it without breaking the rules below.

## What this repo is

This repo is the console for ZEEP sleep pods. One Python server runs per site. Staff use a browser
dashboard. The person in the pod uses the zeep app, which sends sensor readings to the server. There are
five site profiles in `deployment_profiles.py`:

| Profile | Port | Use |
|---|---|---|
| `airport` | 8780 | Travellers. The wake time follows the boarding time. `airport_dxb` is a variant. |
| `corporate_nap` | 8781 | Office naps. Privacy site: the staff console hides health data and bed angles. |
| `security_shift` | 8782 | Guards between shifts. Privacy site. The shift supervisor may wake a sleeper (`ui.staff_wake`). |
| `beauty_clinic` | 8783 | Recovery after a treatment. Some treatments lock the AC temperature and skip the aroma. |
| `home` | 8784 | Home use. |

The next milestone is to connect this server to the real pods in the office. Those pods report their
sensors through a tablet and a Raspberry Pi. See "Integrating the real pods" below.

This repo was split out of an older ESP32-S3 lab project. That project is unrelated and is not here.
`core.py` came from it and stays, because `apple_watch_ble.py` takes the FrozenMAD pulse baseline from it.

## Set up a new machine

Verified on 2026-12-07 from a fresh clone on Windows 11.

1. Install Python 3.12. The server and its tests use only the standard library.
2. Install Node.js. Only `test_dashboard.js` needs it.
3. Clone the repo:
   ```powershell
   git clone https://github.com/dognutxxx/zeep-site.git
   cd zeep-site
   ```
4. Optional parts. Each one degrades only its own feature when missing:
   - `pip install edge-tts gTTS` gives the welcome and wake announcements a voice. Both need internet.
   - Ollama with a MedGemma model gives the "analyse with MedGemma" button and the spoken sleep tips.
     `start_medgemma.ps1` starts Ollama tuned for an RTX 5060 Ti 16 GB. Without a GPU it is very slow.
   - `pip install bleak` reads a heart-rate strap over Bluetooth (`apple_watch_ble.py`).
   - `numpy` is needed only by `tools/build_zeep_asset.py`, which rebuilds the 3D pod model.
5. The dashboard loads three.js, fonts and icons from CDNs (jsdelivr, cdnjs, Google Fonts). Without
   internet the dashboard still works, but the 3D view and the icons are missing.

The databases (`*.db`) are not in git. A new machine starts with fresh demo data. To keep the revenue,
stay history and what Zeep AI learned, copy the `*.db` files from the old machine by hand.

## Run

```powershell
powershell -ExecutionPolicy Bypass -File .\start_sleep_pod_sites.ps1          # all 5 sites, demo mode
powershell -ExecutionPolicy Bypass -File .\start_sleep_pod_sites.ps1 -NoDemo  # real sites, no simulated people
powershell -ExecutionPolicy Bypass -File .\start_sleep_pod_sites.ps1 -Stop
powershell -ExecutionPolicy Bypass -File .\start_demo_story.ps1               # one-night story demo, port 8790
```

`-ExecutionPolicy Bypass` is needed because Windows usually refuses downloaded `.ps1` scripts. To run
one site without a script:

```powershell
python sleep_pod_server.py --profile airport --port 8780
python sleep_pod_server.py --profile corporate_nap --port 8781 --no-demo
```

Other flags: `--db <file>`, `--time-scale <x>` (speeds up the site clock), `--story`, `--host`,
`--allow-host`, `--model` (Ollama model name).

Open the dashboard at `http://127.0.0.1:<port>/`. The site API is `/api/fleet/state` and
`/api/fleet/action`. The app API is in `APP_API.md`.

Demo mode (the default) seeds simulated guests and runs them through check-in, sleep and check-out.
`--no-demo` creates no simulated people. An occupied pod then shows "waiting for the zeep app" until
real readings arrive.

## Test

Run both before you report any change as done:

```powershell
python -m pytest -q
node test_dashboard.js
```

All tests must pass. A green test proves only what it asserts. When you fix a bug, also put the bug back
for a moment and confirm that the new test fails. Several tests in this repo looked correct and passed on
the bug.

## Rules that must not be broken

**Data**
- Never commit `*.db`, `announcements/`, `run/` or `*.mp3`. They hold guest names and sleep and health
  data. `.gitignore` covers them. Stage named files, not `git add -A`.
- Never print or commit a secret: tokens, API keys, pairing tokens.

**Real versus simulated data.** Every reading carries a `source_tag`:

| Tag | Meaning |
|---|---|
| `ZEEP_LIVE` | Real readings from the app or the pod. |
| `POD_SIM` | The demo simulator. |
| `ZEEP_SIM` | The story script (`demo_story.py` calls `ingest_zeep_payload(..., simulated=True)`). |
| `ZEEP_STALE` | The feed went quiet; the last reading is still shown. |
| `ZEEP_WAITING` | No reading yet. Every value is `None`. |

- Zeep AI learns only from `ZEEP_LIVE`. The excluded tags are `NOT_LEARNED_SOURCES` in
  `sleep_intelligence.py`. A new simulated source must be added there.
- The flag `simulated` can only be set by a keyword argument inside the server. A `simulated` key in an
  HTTP payload is ignored on purpose, so a client can never mark its own data.
- Each stay in `sleep_sessions` has a `simulated` column (1 = demo or story, 0 = real, NULL = written
  before the column existed). Only `simulated = 0` rows are replayed into Zeep AI after a restart.
- Never fill a missing reading with an invented value. Show `None` / `--`.

**Safety.** The hard rules live outside the AI, in `safety_check` (`sleep_intelligence.py`) and in the
server. The AI may act only when they pass.
- No bed move in deep sleep (`is_deep_sleep`) or with the wrist strap off, while the Safety Lock is on.
- The AC stays within 20 to 28 °C.
- A person's own change wins: the AI leaves that control alone for 30 minutes (`MANUAL_HOLD_S`).
- The bed is flat (`checkin_bed: "flat"`) at check-in, so no motor moves while the guest climbs in. Named
  positions are `BED_PRESETS` in `sleep_pod_server.py`. The app may ask for `preset: "zero_g"`.
- The server's snoring rule (`_sleep_bed_adjust`) is the only thing that raises the head for snoring. It
  waits for N3 or REM, the stages that are hardest to wake from, at most `SLEEP_DEFER_MAX_MIN` minutes.
  It raises at once on apnoea. The AI card only reports this rule and must never move the bed itself.
- Alerts come from the raw readings in `classify_alert`, a pure priority table. `sleep_latent.py` is
  advisory and never drives an alert or the hardware.
- Privacy sites (`privacy.show_health` false) must not show health data or bed angles in any console
  text. Use the `private=` text of `_record_event` for events.

**Thresholds have one home.** Shared thresholds live in `sleep_pod_server.py`. `sleep_intelligence.py`
reads them at call time through `pod_rule()`. Do not copy a number into a second file.

## Editing conventions

- Line endings are mixed and must be kept per file. `sleep_pod_server.py`, `sleep_report.py`,
  `i18n_strings.py` and `APP_API.md` are CRLF. The rest are LF. `.gitattributes` stops git from
  converting them. An edit that rewrites a whole file's line endings makes the diff unreadable.
- The dashboard text is translated through `i18n_strings.py`. After editing it, run
  `python tools/build_i18n.py` to embed it into `sleep_pod_dashboard.html`. A new Thai string shown on the
  dashboard needs its row there.
- The dashboard design rules are in `DESIGN.md`.
- Thai is the main UI language. English and Chinese are translations.

## Integrating the real pods

The server does not care where a reading comes from, as long as it matches `APP_API.md`:

1. Staff check in a guest on the dashboard. The server mints a pairing token for that stay and shows it
   as a QR code. The token is revoked at check-out.
2. The sender (today the zeep app, later the Raspberry Pi) posts readings to `POST /api/zeep/ingest`
   with `pod_id` and `pair_token`, every few seconds.
3. Control requests go to `POST /api/app/action` with the same token.

For the Pi, the work is on the Pi side: post the pod's sensors in that format, and carry out the AC,
light and bed commands. Run the server with `--no-demo` for a real site.

## Known open items

- `medgemma_sleep_coach.py` still names "ESP32-S3" in two strings that go into the model's prompt. The
  real pods use a Raspberry Pi and a tablet. Changing the strings changes what the model says.
- Offline use is not ready: the CDN assets, the online voices (edge-tts / gTTS) and an IoT Hub queue for
  the office's Azure upload would all need work.
- The pairing token is visible on the staff console.
- Per-person learning does not exist. Zeep AI learns site-wide statistics. Per-person learning needs an
  identity across stays (app account or employee ID) and PDPA consent first.
- The medical thresholds (SpO2, pulse, snoring) are engineering defaults. A clinician has not reviewed them.
