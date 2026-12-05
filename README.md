# BP1048 DSP Workbench — Flet Edition (Windows, Linux & Android)

Niezależny, cross-platformowy kontroler układów DSP **MVSilicon BP1048 / BP10xx** (m.in. płytki wzmacniaczy **Arylic Up2Stream**, `VID 0x8888 / PID 0x1717`) zbudowany w **Flet** z interfejsem inspirowanym zasadami Apple Design.

> Ta gałąź (`flet-migration`) zastępuje wcześniejsze dwa frontendy (PySide6 + osobne Web UI) jednym wspólnym, responsywnym interfejsem **Flet** dla **Windows, Linux i Android (USB-C / OTG)**.

## Architektura
- **Wspólny rdzeń DSP (`arylic_dsp/`):** `protocol.py`, `optimizer.py` (z fallbackiem pure-NumPy dla Androida bez SciPy), `apo.py`, `presets.py`, `cli.py`.
- **Izolowana warstwa transportu (`arylic_dsp/transport/`):**
  - `desktop_hid.py` — **Windows & Linux** przez `hidapi` (bezpośredni USB HID),
  - `android_usb.py` — **Android (bez roota, bez ADB)** przez Android USB Host API (`pyjnius`, HID `SET_REPORT` / `GET_REPORT` Control Transfers),
  - `base.py` — wspólny kontrakt `HidTransport`.
- **Jeden wspólny interfejs Flet (`arylic_dsp/flet_app/`):**
  - responsywny layout Desktop (wykres PEQ po lewej + tabela 10 filtrów po prawej, pasek Gainów u góry) i Mobile/Android (dolny `NavigationBar` + układ pionowy),
  - interaktywny wykres PEQ na `flet.canvas.Canvas` z **przeciąganiem punktów filtrów 1:1** oraz nakładką **sumy `Main + kanał`**,
  - zakładka **Diagnostyka USB** (wykryte urządzenia, interfejsy, odwracalny test zapisu/odczytu, ponowne łączenie — gotowe pod weryfikację USB OTG na Androidzie).

## Uruchomienie (Windows & Linux)
### Windows
```powershell
.\start-windows.bat
# lub bezpośrednio:
.\.venv\Scripts\python.exe run.py
```

### Linux
```bash
git clone -b flet-migration https://github.com/mocher512/bp1048-dsp-workbench.git
cd bp1048-dsp-workbench
chmod +x linux/install-linux.sh
./linux/install-linux.sh
./.venv/bin/python run.py
```
*(Na Debian/Ubuntu: `sudo apt install python3-venv libhidapi-dev libudev-dev`)*

## Budowanie paczek (Windows, Linux, Android APK)
Wymaga narzędzi Flutter / Android SDK (Flet pobiera Fluttera automatycznie przy pierwszym `flet build`):

```bash
# Android APK (standalone, USB-C OTG)
flet build apk

# Windows standalone
flet build windows

# Linux standalone
flet build linux
```

## Testy regresyjne
```bash
python -m unittest discover -s tests -v
```

## Podziękowania i licencja
- Referencja protokołu BP1048: [CobbyCode/bp10-dsp-controller](https://github.com/CobbyCode/bp10-dsp-controller) (MIT License).
- Inspiracja UX: Apple Fluid Interfaces / Emil Kowalski `apple-design`.
- Licencja: **MIT** ([LICENSE](LICENSE)).

> **Disclaimer:** Nieoficjalny, niezależny projekt open-source. Nie jest powiązany z firmami **MVSilicon**, **Arylic**, **Rakoit** ani **Sonarworks**.
