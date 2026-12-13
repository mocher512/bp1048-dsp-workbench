# ArcDSP — Agent Engineering Notebook

> Personal persistent technical memory for this repository (`arylic-dsp`). Updated whenever architecture, hardware findings, UI/UX preferences, or workflows change. **Never store tokens, passwords, or pairing codes here.**

---

## 1. Project & Git State
- **App Name:** **ArcDSP** (rebranded from *BP1048 DSP Workbench* — Arylic + Auto Room Correction DSP).
- **Repo:** `C:\Users\VivoBook\.t3\projects\domek\arylic-dsp`
- **Remote:** `https://github.com/mocher512/bp1048-dsp-workbench`
- **Branches:**
  - `main`: frozen stable PySide6 desktop version (`99ad70e`) — **do not touch**.
  - `flet-migration`: active cross-platform **Flet 1.1.4** branch (Windows, Linux, Android APK).
- **Current Uncommitted Local Work (as of 2026-12-10 — DO NOT PUSH until user approves APK build!):**
  - `arylic_dsp/flet_app/eq_canvas.py`: added `summary_only=True` clean **Wynikowy L+R** view.
  - `arylic_dsp/flet_app/app.py`:
    - Harman In-Room preset auto-opens `Barwa & Sub 2.1` panel (`+3.0 dB @ 105 Hz`, `-1.5 dB @ 6000 Hz`, fixed flat Q) for live Gain/Hz tweaking + instant RAM write.
    - Clean **`Wynikowy L + R`** chart view toggle (Blue = Main+L, Red = Main+R, Amber = Main+Mono).
    - **Instant preset preview** (`<50 ms` chart/table update before USB finishes) + live **`☑ Zgodny z DSP (OK)`** sync checkbox.
    - **4K 150% DPI layout & scrollbar fixes:** `scroll=ft.ScrollMode.AUTO` always on Tab 0, flattened `channel_bar` (1 row instead of 4), widened `pm_freq`/`pm_gain` (`74 px`) and `Pre/Post Gain` (`72 px`) + `filters_card.width = 678`, dynamic `chart_h` accounting for expanded `Barwa` panel.
  - `presets/AdaMix.json`: user's custom 24-filter/ch mix (`adam edits` + `Main` + `L/R`) optimized into `Main(10)+L(10)+R(10)` (RMSE L `0.28 dB`, R `0.24 dB`, `PreGain -11.37 dB`, `PostGain +11.37 dB`).
- **Workflow Permission Gotcha:** Cached git credentials do **NOT** have GitHub `workflow` scope — never edit `.github/workflows/build-apk.yml` unless user explicitly grants a `workflow`-scoped token.

---

## 2. User Environment, Hardware & Preferences
- **OS & Display:**
  - Windows PC (**VivoBook**, **4K @ 150% DPI scaling** — `~2560×1440` logical px; always test scrollbars & prevent bottom clipping!).
  - Also uses Fedora KDE / CachyOS on Linux.
  - Python venv: `C:\Users\VivoBook\.t3\projects\domek\arylic-dsp\.venv\Scripts\python.exe` (`flet 1.1.4`, `hidapi`, `numpy`, `scipy`, `sounddevice`, `Pillow`, `PySide6`).
  - Launch on Windows: `start-windows.bat`.
- **Android Phone:** **OPPO Reno 13 5G (`CPH2689`)**
  - USB ADB serial: `K799SKTGAUMNQOLF`
  - Also uses **Wi-Fi Debugging** (note: `192.168.1.145:5555` is a **Samsung SM-G928F**, NOT the OPPO — always check `getprop ro.product.model` before installing!).
  - ADB binary: `C:\Users\VivoBook\AppData\Local\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe`
  - Android package name: **`com.mocher512.arcdsp`** (replaces old `com.mocher512.bp1048_dsp_workbench`).
  - **APK Install Rule:** GitHub Actions uses an ephemeral debug keystore per build → ALWAYS `adb -s <target> uninstall com.mocher512.arcdsp` before `adb install -r arcdsp.apk` to avoid `INSTALL_FAILED_UPDATE_INCOMPATIBLE`.
  - **GitHub CLI:** `C:\Program Files\GitHub CLI\gh.exe`. Can fetch artifacts using `git credential fill` → `$env:GH_TOKEN` (never print token!).
- **Secondary Measurement Devices:**
  - **Behringer ECM8000** + audio interface on PC (user has `.cal` files & presets `swip_beringer1`, `szum_beringer_2_2`, etc.).
  - **iPhone 16** used as a **wireless Safari HTTPS measurement mic** (`https://<IP>:8766`, `arylic_dsp/remote_mic.py`, built-in HouseCurve compensation profile: `-6 dB @ 20-30 Hz`, `0 dB @ 60-16000 Hz`, `-6 dB @ 20 kHz`).
  - **Car Audio:** plans to calibrate car radio with a **30-band ISO 1/3-octave graphic EQ** using Android (BT/Android Auto audio out) + iPhone 16 (Safari mic over phone hotspot) in standalone/offline mode.
- **User Preferences (CRITICAL):**
  - Communicate in **Polish**, concisely, with clickable `file:///` links.
  - **NEVER push/trigger APK builds automatically** when user asks to test locally first — wait for explicit go-ahead.
  - **FabFilter Pro-Q `Q` scale in UI** (always converted transparently to/from BP1048 RBJ `Q` at UI boundary):
    - `PK` / `BP` / `NH`: `Q_FF = Q_DSP / √2` (`Q_FF = 1.000` ↔ `Q_DSP = 1.4142` = `1.00 oct`).
    - `LS` / `HS`: `Q_FF = Q_DSP × √2` (`Q_FF = 1.000` ↔ `Q_DSP = 0.7071` = flat Butterworth).
    - `LP` / `HP`: `Q_FF = Q_DSP` (`0.707` = Butterworth).
  - **Charts:** NO dashed lines (always solid contrasting colors), high resolution (512 pts on EQ, full res on Room chart), crisp bright OX frequency labels (`20..20k Hz`), dynamic resize on window maximize.
  - **Presets:** Selecting ANY user preset or EQ style must update the chart **instantly** and write to **RAM immediately** (with `✓ OK` + sync checkbox). **Flash** is written ONLY when user clicks `Zapisz Flash`.
  - **Style EQ presets:** Additive by default (`Dodaj do EQ (nie nadpisuj)`) with base backup & `Cofnij styl`.
  - **Icon:** `assets/icon.png` + `assets/icon_android.png` (Style B dark Hi-Fi dial + blue-to-green glowing ticks + UMIK-1/ECM8000 measurement mic + acoustic waves + calibration curve).

---

## 3. Arylic / MVSilicon BP1048 Hardware & Protocol Facts
- **USB HID:** `VID 0x8888`, vendor HID `usage_page 0xFF00` (`MI_03`). Works dynamically for **Amp 2.1**, **Amp 2.0**, and any BP1048 board via catalog discovery (`0x02`).
- **Amp 2.1 Signal Flow (CRITICAL!):**
  - `0x81` Pre Gain → `0x82` **Main EQ (10)** → splits into:
    - `0x89` **Left Channel EQ (10)**
    - `0x8A` **Right Channel EQ (10)**
    - `0x8B` **Mono Channel EQ (10)** + `0x8C` **Mono Channel Delay** (subwoofer ONLY — NO stereo L/R hardware delay!).
  - **2.1 Crossover Rule:** Put `HP` on **`Left EQ` + `Right EQ`** (NEVER on `Main EQ`, otherwise bass is also cut from `Mono`!), and `LP` + boost on **`Mono EQ`**.
- **Other Blocks:** `0x88` Post Gain, `0x8D..0x91` Source Pregains, `0x92` Output Mode, `0x93` PIN GPIO1, `0x94` PIN KEY, `0x95` PIN SPDIF (`SPDIF IN`/`SPDIF OUT`/`NOT USED`), plus `Virtual Bass`, `MV3D Plus`, `Stereo Widen`, `Exciter`, `DRC` (all editable via `write_param_u16` selectors `0..3` in Tab 3).
- **USB HID Stability (`hid_transport.py`):** Composite USB Audio + HID on BP1048 can briefly drop the HID handle (`HID write returned -1`) when audio streams start/stop → `xfer()` and `send_only()` now auto-reconnect and retry up to 3×.

---

## 4. Acoustic & Room Correction Architecture (`room_correction.py`, `remote_mic.py`)
- **Sweep Mode:** 4 s log sweep 20 Hz–20 kHz, Wiener deconvolution (`eps = 1e-10 * max(power)` → `0.0 dB` flat loopback).
- **MMM Mode ("kręcenie ósemek"):** 12 s spectrally exact 1/f pink noise + Welch 8192-pt Hann FFT spatial averaging (`0.64 dB` flat loopback 40 Hz–16 kHz).
- **Wall-Reflection & L/R Balance Rules:**
  - User's right speaker is close to a wall (strong boundary boost + early reflections).
  - **First-arrival detector** (`_detect_first_arrival_idx`) searches 15 ms before absolute peak for first peak ≥ 35% max → ignores louder early wall reflections for TDOA echolocation!
  - **L/R Loudness Balance:** computed over broadband **200 Hz – 4000 Hz**, range **±12 dB**, **accumulated across iterative refinements** (`prior_pre_l_db` / `prior_pre_r_db`) so wall-boosted right speaker stays level-matched!
- **Windows Audio (`sounddevice`):**
  - Filter out `WDM-KS` host API (causes silent output).
  - `_sd_playrec_safe()` falls back to independent `InputStream` + `sd.play` whenever input/output Host APIs differ.
- **Remote iPhone 16 Mic (`remote_mic.py`):**
  - Threaded HTTPS server on port `8766` using bundled self-signed cert `arylic_dsp/certs/lan_mic.{crt,key}` (required for iOS Safari `getUserMedia` on LAN IPs).
  - Syncs live Wizard step/hint/countdown + animated SVG figure-8 guide + progress bar via `/poll`, captures lossless Float32 PCM (`echoCancellation/noiseSuppression/autoGainControl: false`), uploads via `/upload`.

---

## 5. Flet 1.1.4 & Android Build Gotchas (NEVER REPEAT!)
1. **NEVER put `expand=True` children inside `ft.Row(wrap=True)`** → causes Flutter `Wrap` + `Expanded` crash (renders as a solid gray rectangle!). Use `ft.Column` on mobile and `ft.Row(wrap=False)` on desktop instead.
2. **Flet 1.1.4 API:** use `page.show_dialog()` / `page.pop_dialog()`, `Dropdown.on_select`, `DragStartEvent.local_position.x/y`, wrap root in `ft.SafeArea`.
3. **Android APK `pyproject.toml`:** `serious_python` cross-pip fails on `sys_platform == "android"` markers in `[project].dependencies` → keep `pyjnius` under `[tool.flet.android]` and `hidapi`/`scipy`/`sounddevice` under `[tool.flet.windows/linux]`.
4. **Android JNI:** Resolve Activity via `os.getenv("MAIN_ACTIVITY_HOST_CLASS_NAME")`; on Android 14+ always call `intent.setPackage(ctx.getPackageName())` for `FLAG_MUTABLE` `PendingIntent`.
5. **Typing in `_pm_control`:** `txt.on_change` parses valid numbers live so clicking dialog buttons without pressing Enter never loses typed values.
