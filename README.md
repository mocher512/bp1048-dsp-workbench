# Arylic DSP Workbench (Windows & Linux — PySide6)

Cross-platformowy zamiennik **ACPWorkbench** dla wzmacniaczy **Arylic Up2Stream** (chip DSP **MVSilicon BP1048B2**, `VID 0x8888 / PID 0x1717`).

## Możliwości
- **Natywne GUI desktopowe (PySide6 / Qt 6)** na Windows i Linux (z ciemnym motywem i wykresem charakterystyki częstotliwościowej 20 Hz – 20 kHz).
- **Filtry EQ (10 pasm PEQ) + Gainy w jednej zakładce** — szybki dostęp do `Left Channel EQ`, `Right Channel EQ`, `Main EQ`, `Mono Channel EQ` oraz wszystkich bloków Gain (`Pre Gain`, `Post Gain`, `Source Pregain`).
- **Import i eksport Equalizer APO (`.txt`)** — kompatybilny z **REW (Room EQ Wizard)**, **AutoEQ** i **Equalizer APO**, w tym **eksport obu kanałów (L + R) oraz Gainów w jednym pliku `.txt`**.
- **Optymalizator `Rozłóż >10 filtrów (Main + L + R)`** — potrafi wziąć np. 15–30 filtrów dla kanału lewego i prawego, wydzielić część wspólną do `Main EQ` (10 pasm) i dopasować różnice w `Left` i `Right EQ` (po 10 pasm = efektywnie do 20 pasm/kanał) z wykresem porównawczym i automatycznym doborem `1:Pre Gain`.
- **Presety DSP (własne w `presets/`) oraz 10 wbudowanych presetów EQ** (`Flat`, `Bass Boost`, `Loudness`, `Vocal`, `Pop`, `Rock`, `Jazz`, `Classic`, `Subwoofer LPF 80/110 Hz`).
- **Tryby pracy dodatków i złączy I/O** — przełączanie **`PIN: SPDIF`** (**Wejście optyczne `SPDIF IN`** vs **Wyjście optyczne `SPDIF OUT`**), **`Output Mode`**, **`PIN: GPIO1`** i **`PIN: KEY`**.
- **Zapis na żywo (RAM)**, **zapis trwały do pamięci Flash (`0xFD`)** oraz **pełny Backup / Restore JSON**.

## Uruchomienie na Windows
Kliknij dwukrotnie `start-windows.bat` albo uruchom w terminalu:
```powershell
.\.venv\Scripts\python.exe run.py
```

## Uruchomienie na Linux
```bash
chmod +x linux/install-linux.sh
./linux/install-linux.sh
./.venv/bin/python run.py
```
*(Na Debian/Ubuntu: `sudo apt install python3-venv libhidapi-dev libudev-dev`)*

## Przykłady użycia z linii poleceń (CLI)
```bash
# Uruchomienie GUI PySide6 (domyślne) lub wersji webowej
python run.py
python run.py web

# Status urządzenia, filtrów EQ i trybów I/O
python run.py status

# Eksport obu kanałów (L + R) i Gainów w jednym pliku Equalizer APO
python run.py export-apo --both -o arylic_LR_gains.txt

# Import pliku Equalizer APO (.txt)
python run.py import-apo korekcja_LR.txt --save

# Przełączenie pinu optycznego SPDIF (wejście vs wyjście)
python run.py set-spdif in --save
python run.py set-spdif out --save
```
