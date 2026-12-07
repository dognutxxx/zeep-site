# Design System: ZEEP Sleep Pod Operations Console (airport · corporate · security · clinic · home)

## 1. Visual Theme & Atmosphere
An architectural, Swiss-instrument operations console engineered for high-trust aviation hospitality and biometric monitoring (**Density: 8 Cockpit Dense · Variance: 6 Asymmetric Split · Motion: 6 Fluid Spring**). The atmosphere evokes a quiet first-class airport lounge paired with Braun / Teenage Engineering industrial precision: matte off-black Zinc surfaces, razor-sharp 1px structural hairlines, tabular monospace telemetry, and calm circadian warmth — completely free of cyberpunk neon or purple AI gradients.

## 2. Color Palette & Roles
- **Obsidian Zinc** (`#09090B`) — Primary application canvas and 3D studio environment backdrop (never pure `#000000`)
- **Graphite Slate** (`#111114`) — Primary panel and navigation rail surface
- **Anodized Surface** (`#18181C`) — Interactive pod tile and elevated control surface fill
- **Tactile Hover** (`#202026`) — Subtle surface lift on pointer hover
- **Alabaster Ink** (`#F4F4F5`) — Primary typographic ink for headlines, pod codes, and active readouts
- **Pewter Mist** (`#A1A1AA`) — Secondary body copy, passenger names, and labels
- **Muted Titanium** (`#8B8B95`, token `--ink-3`) — Tertiary metadata, inactive states, and unit suffixes. (Was `#71717A`; that value fails 4.5:1 on every surface except the canvas.)
- **Hairline Seam** (`rgba(255, 255, 255, 0.07)`) — 1px structural borders and section dividers
- **Calibrated Glacier Teal** (`#459A92`, Saturation 48%) — **Singular primary accent** for primary CTAs, active selections, focus rings, and healthy steady-state telemetry
- **Muted Semantic Signals** *(status-only, never decorative gradients)*:
  - **Warm Ochre** (`#C98A3B`) — Boarding wake-up window & acoustic snore elevation warning
  - **Muted Terracotta** (`#C45A5A`) — Sensor contact loss & safety interlock block
  - **Mineral Sage** (`#4D9A6A`) — Sanitized available pod & active hardware safety lock
- **Signal tokens, one recipe per hue** (`:root`; never a one-off hex in CSS or JS-built markup):
  - `--sig-*` solid hue — status bars, solid fills, and borders that must reach 3:1 (KPI alert pill, safety button)
  - `--sig-*-bg` tint — badge / chip / tile backgrounds
  - `--sig-*-ink` — text and icons **on** a tint (`terra #E6A1A1`, `ochre #EAC086`, `sage #93D3AA`, `accent #A8DFD9`), ≥ 4.5:1 on rail and `--neu-bg`. A raw `--sig-terra` as small text fails AA — use the ink token.
  - `--sig-*-line` — 1px borders of tinted surfaces (≈ .45–.5 alpha)
  - `--on-accent` (`= --bg-canvas`) — label colour on a solid accent or signal fill
- **Sleep-stage data colours** (hypnogram only): Wake `#C98A3B`, N1 `#D9B37A`, N2 `#8E9AAF`, N3 `#8E9BC8`, REM `#459A92` — every label ≥ 4.5:1.

## 3. Typography Rules
- **Display & UI Sans:** `Outfit`, paired with `Noto Sans Thai` — Track-tight (`-0.02em`) on headers, crisp geometric legibility, hierarchy established via weight (`500`–`700`) and tonal contrast rather than oversized text
- **Telemetry & Numeric Mono:** `JetBrains Mono` (`font-variant-numeric: tabular-nums`) — Mandatory across **all** numbers, pod identifiers (`BKK-04`), flight codes (`TG910`), actuator angles (`10.0°`), vitals (`65 bpm`), and timestamps
- **Body Copy:** `0.875rem` (`14px`) minimum readable prose with `1.6` relaxed line-height and `65ch` max line measure in AI shift reports
- **Type scale (tokens `--fs-*`):** 11 · 12 · 13 · 15 · 18 · 22 · 28 px. No half-pixel sizes (11.5 / 12.5 / 13.5 were collapsed onto the scale). Thai text never below 11px; 9–10px only for icon glyphs.
- **Banned:** `Inter`, all serif fonts, gradient-filled text, and `LABEL // YEAR` slash conventions

## 4. Component Stylings
* **Buttons:** Flat solid or hairline-outlined surfaces (`8px` radius) with subtle top inner specular highlight (`inset 0 1px 0 rgba(255,255,255,0.06)`), zero outer glow. Tactile `translateY(1px)` press feedback on `:active`. Primary CTA uses solid **Calibrated Glacier Teal** (`#459A92`) with dark `#09090B` label ink for high contrast.
* **Radius scale (tokens `--r-*`):** 4 · 8 · 10 · 12 · 16 px (badges · buttons/inputs · tiles · cards · soft panels).
* **Pod Tiles & Inspector Sections:** Crisp `10px` radius tiles with `2px` left semantic status indicator bar and zero drop-shadow clutter. Inspector panels use clean horizontal hairline dividers (`border-top: 1px solid rgba(255,255,255,0.07)`) instead of nested boxes-inside-boxes.
* **Inputs & Check-in Forms:** Explicit `<label>` stacked above every input (`6px` gap), `44px` minimum touch height on touch viewports, focus border in `#459A92` without neon halo.
* **4b. Soft-UI (Dark Neumorphism) exception — owner decision, scoped:** The in-pod control panel (`.zc-*`), the Zeep AI Sense → Learn → Adapt cards (`.zi-*`), the 3D-viewport overlay controls (`.mini-btn`, `.vp-pod-badge`, `.vp-angle-pill`) and the header KPI strip use soft extruded surfaces instead of hairline flats. Everything else — fleet tiles, group headers, ops hairline sections, forms, audit log — stays flat for scannability. Tokens live on `:root` as `--neu-*` (`--neu-bg #1c1d23`, never darker: the dark shadow needs room). Guardrails that override the soft look:
  - Text ≥ 4.5:1; control boundaries ≥ 3:1 via a real 1px border (`--neu-edge`) — a shadow alone never counts as an edge.
  - "On / pressed" always carries ≥ 2 cues: inset shadow **plus** accent border/text (and `aria-pressed` / `checked`).
  - Focus is a solid 2px `--accent` outline with 2px offset, drawn over the shadows.
  - Disabled controls lose their shadow and get a dashed border — buttons, switches **and** sliders (a disabled slider also goes grey). "Not allowed" (dashed) and "current state" (inset + accent) are never drawn together.
  - View-only consoles (corporate, security while someone is inside) disable every in-pod control except the emergency door-open, and say why in one line above the panel.
  - Status colours (sage, ochre, terra) stay flat and saturated; Thai text ≥ 11px; shadows animate only on small controls, ≤ 200ms, and stop under `prefers-reduced-motion`.
* **Loaders:** Hardware-composited **Skeletal Shimmer Bars** (`transform: translateX`) matching exact transcript line geometry while `MedGemma 2 E4B` runs tool calls — zero circular spinning icons.
* **Empty States:** Composed geometric icon + actionable filter-reset prompt when a search query matches zero pods.

## 5. Layout Principles
- Asymmetric two-pane split workspace (`1.18fr` Fleet Matrix / `1fr` 3D Digital Twin & Control Deck) on widescreen (`> 1024px`), using pure CSS Grid without percentage `calc()` hacks.
- Viewport height anchored strictly with `100dvh` to eliminate iOS/iPadOS Safari address-bar jumps.
- **Strict Mobile Single-Column Collapse (`< 768px`):** Every multi-column grid (pod list, vitals strip, check-in form, actuator sliders) collapses cleanly to a single full-width column with `44px` minimum tap targets and zero horizontal page overflow.
- **Phones:** one scroll per pane (no list-inside-a-pane scroller); the pod view hides the fleet KPI strip; nothing covers the 3D pod except one top row (icon-only back button, pod badge, one camera `<select>`) and one bottom row (bed angles, safety); content clears the tab bar and the safe-area inset.
- **Profile layouts:** `ui.layout = "home"` drops fleet KPIs, the triage bar and search/filter; every word on screen (person, deadline, site) comes from the deployment profile, never hard-coded airport vocabulary.

## 6. Motion & Interaction
- **Spring Curve (`cubic-bezier(0.22, 1, 0.36, 1)`):** Weighty, damped mechanical response across tab switches, collapsible group headers, and button states.
- **Perpetual Micro-Loop:** Subtle breathing pulse on live telemetry beacon dot (`transform: scale` + `opacity` only) and smooth 60fps Three.js linear-actuator piston interpolation.
- **Staggered Cascade:** Group sections reveal smoothly via GPU-accelerated `opacity` and `translateY` transforms; fixed ultra-subtle film grain overlay (`opacity: 0.02`) adds tactile physical surface depth.

## 7. Anti-Patterns (Banned)
- **No Emojis Anywhere:** Zero Unicode emojis (`🚨`, `✈️`, `🛏️`, `🤖` strictly forbidden); use precision vector icons or typographic badges only.
- **No AI Purple/Blue Neon:** Banned `#4f46e5` / `#8b5cf6` gradients, purple UV-C neon, and glowing `box-shadow` halos. (The paired light/dark soft-UI shadows of §4b are not halos: they are neutral, low-alpha and confined to the §4b surfaces.)
- **No Pure Black (`#000000`):** Always ground in `#09090B` Obsidian Zinc.
- **No Circular Spinners:** Use skeletal shimmer placeholders exclusively.
- **No Fabricated SLA Filler:** Every displayed count, flight and Z-MAD score comes directly from the live SQLite + Modelless + Ollama backend. Model/GPU jargon (`tok/s`, GPU names) stays out of operator screens.
- **No Silent Failure:** a failed poll or action is announced to the operator (toast) — a frozen screen must never look live.
