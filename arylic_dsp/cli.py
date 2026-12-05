"""Command-line interface for Arylic DSP Workbench (Windows + Linux)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import apo
from . import protocol as proto
from .hid_transport import ArylicDspDevice, list_devices
from .server import run_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="arylic-dsp",
        description="Cross-platformowy zamiennik ACPWorkbench dla Arylic Up2Stream / MVSilicon BP1048 (Windows & Linux).",
    )
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("gui", help="Uruchom natywne GUI desktopowe PySide6 (domyślne)")

    p_web = sub.add_parser("web", help="Uruchom lokalne Web GUI w przeglądarce")
    p_web.add_argument("--host", default="127.0.0.1")
    p_web.add_argument("--port", type=int, default=8765)
    p_web.add_argument("--no-browser", action="store_true", help="Nie otwieraj automatycznie przeglądarki")

    sub.add_parser("devices", help="Wyświetl wykryte urządzenia HID Arylic/MVSilicon")
    sub.add_parser("status", help="Odczytaj i wyświetl aktualny stan DSP oraz trybów I/O")

    p_imp = sub.add_parser("import-apo", help="Wgraj plik filtrów Equalizer APO (.txt) do DSP")
    p_imp.add_argument("file", help="Ścieżka do pliku .txt w formacie Equalizer APO")
    p_imp.add_argument("--target", default=None, help="Nazwa bloku EQ (np. 'Left Channel EQ', 'Right Channel EQ', 'Main EQ', 'Mono Channel EQ')")
    p_imp.add_argument("--save", action="store_true", help="Zapisz od razu do pamięci Flash urządzenia")

    p_exp = sub.add_parser("export-apo", help="Wyeksportuj EQ z DSP do formatu Equalizer APO (.txt)")
    p_exp.add_argument("--target", default="Left Channel EQ", help="Nazwa bloku EQ (ignorowane przy --both)")
    p_exp.add_argument("--both", action="store_true", help="Wyeksportuj oba kanały (L + R) oraz Gainy w jednym pliku APO")
    p_exp.add_argument("-o", "--output", default=None, help="Ścieżka pliku wyjściowego (domyślnie stdout)")

    p_spdif = sub.add_parser("set-spdif", help="Przełącz tryb pinu SPDIF (wejście vs wyjście optyczne)")
    p_spdif.add_argument("mode", choices=["in", "out", "off"], help="in = SPDIF IN, out = SPDIF OUT, off = NOT USED")
    p_spdif.add_argument("--save", action="store_true", help="Zapisz do pamięci Flash (wymagane przed restartem!)")

    p_bak = sub.add_parser("backup", help="Zapisz pełny backup stanu DSP do pliku JSON")
    p_bak.add_argument("output", help="Ścieżka pliku wyjściowego .json")

    p_res = sub.add_parser("restore", help="Przywróć stan DSP z pliku backup JSON")
    p_res.add_argument("input", help="Ścieżka pliku backup .json")
    p_res.add_argument("--save", action="store_true", help="Zapisz do pamięci Flash po przywróceniu")

    sub.add_parser("save-flash", help="Zapisz aktualny stan RAM do pamięci Flash wzmacniacza")

    args = parser.parse_args(argv)

    if args.cmd is None or args.cmd == "gui":
        from .gui import run_gui
        return run_gui()

    if args.cmd == "web":
        host = getattr(args, "host", "127.0.0.1")
        port = getattr(args, "port", 8765)
        no_browser = getattr(args, "no_browser", False)
        run_server(host=host, port=port, open_browser=not no_browser)
        return 0

    if args.cmd == "devices":
        devs = list_devices()
        if not devs:
            print("Brak wykrytych urządzeń Arylic/MVSilicon (VID 0x8888).")
            return 1
        for d in devs:
            print(f"VID=0x{d['vendor_id']:04X} PID=0x{d['product_id']:04X} IF={d['interface_number']} UP=0x{d['usage_page']:04X} | {d['manufacturer']} {d['product']} | {d['path']}")
        return 0

    dev = ArylicDspDevice()
    try:
        info = dev.open()
        if args.cmd == "status":
            data = dev.read_all()
            print(f"Urządzenie: {info['manufacturer']} {info['product']} (0x{info['vendor_id']:04X}:0x{info['product_id']:04X})\n")
            print("=== Filtry EQ ===")
            for e in data["effects"]:
                if e["effect_type"] == proto.TYPE_EQ:
                    st = e["state"]
                    print(f"  [{e['effect_id_hex']}] {e['raw_name']:22s} | ON={st['enabled']} | PreGain={st['pre_gain_db']:+.2f} dB | aktywne={st['active_count']}/10")
            print("\n=== Tryby pracy i dodatki (I/O) ===")
            for e in data["effects"]:
                if e["effect_type"] in proto.USER_EFFECT_TYPES:
                    st = e["state"]
                    p_str = ", ".join(f"{p['name']}={p.get('value_label', p['value'])}" for p in st.get("params", []))
                    print(f"  [{e['effect_id_hex']}] {e['raw_name']:22s} | ON={st['enabled']} | {p_str}")
            return 0

        if args.cmd == "import-apo":
            text = Path(args.file).read_text(encoding="utf-8")
            parsed = apo.parse_apo_text(text)
            channels = parsed["channels"]
            if args.target:
                entry = dev.find_effect_by_name(args.target)
                ch_data = next(iter(channels.values()))
                eq = proto.EqState.from_dict(ch_data["eq_state"])
                dev.write_eq(entry.effect_id, eq)
                print(f"Wgrano {ch_data['filter_count']} filtrów do [{entry.effect_id_hex}] {entry.raw_name}.")
            else:
                if "L" in channels or "R" in channels:
                    if "L" in channels:
                        e_l = dev.find_effect_by_name("Left Channel EQ")
                        dev.write_eq(e_l.effect_id, proto.EqState.from_dict(channels["L"]["eq_state"]))
                        print(f"Wgrano kanał L ({channels['L']['filter_count']} filtrów) -> {e_l.raw_name}")
                    if "R" in channels:
                        e_r = dev.find_effect_by_name("Right Channel EQ")
                        dev.write_eq(e_r.effect_id, proto.EqState.from_dict(channels["R"]["eq_state"]))
                        print(f"Wgrano kanał R ({channels['R']['filter_count']} filtrów) -> {e_r.raw_name}")
                else:
                    e_m = dev.find_effect_by_name("Main EQ")
                    ch_data = next(iter(channels.values()))
                    dev.write_eq(e_m.effect_id, proto.EqState.from_dict(ch_data["eq_state"]))
                    print(f"Wgrano {ch_data['filter_count']} filtrów -> {e_m.raw_name}")
            if args.save:
                dev.save_to_flash()
                print("Zapisano do pamięci Flash.")
            return 0

        if args.cmd == "export-apo":
            if getattr(args, "both", False):
                data = dev.read_all()
                eqs = [e for e in data["effects"] if e["effect_type"] == proto.TYPE_EQ]
                gains = [e for e in data["effects"] if e["effect_type"] == proto.TYPE_GAIN]
                l_eff = next((e for e in eqs if "left" in e["name"].lower()), None)
                r_eff = next((e for e in eqs if "right" in e["name"].lower()), None)
                m_eff = next((e for e in eqs if "main" in e["name"].lower()), None)
                txt = apo.export_combined_apo_text(
                    proto.EqState.from_dict(l_eff["state"]) if l_eff else None,
                    proto.EqState.from_dict(r_eff["state"]) if r_eff else None,
                    gains=gains,
                    main_state=proto.EqState.from_dict(m_eff["state"]) if m_eff else None,
                )
            else:
                entry = dev.find_effect_by_name(args.target)
                st = dev.read_effect(entry.effect_id)
                txt = apo.export_apo_text(proto.EqState.from_dict(st), title=entry.raw_name)
            if args.output:
                Path(args.output).write_text(txt, encoding="utf-8")
                print(f"Zapisano eksport APO do {args.output}")
            else:
                sys.stdout.write(txt)
            return 0

        if args.cmd == "set-spdif":
            entry = dev.find_effect_by_name("PIN: SPDIF")
            st = dev.read_effect(entry.effect_id)
            opts = st["params"][0]["options"]
            target_label = {"in": "SPDIF IN", "out": "SPDIF OUT", "off": "NOT USED"}[args.mode]
            if target_label not in opts:
                print(f"Błąd: opcja '{target_label}' nie istnieje w PIN: SPDIF ({opts})")
                return 1
            idx = opts.index(target_label)
            updated = dev.write_user_effect(entry.effect_id, True, {1: idx})
            print(f"Ustawiono PIN: SPDIF -> {updated['params'][0]['value_label']} (indeks {idx})")
            if args.save:
                dev.save_to_flash()
                print("Zapisano do pamięci Flash. Zrestartuj zasilanie wzmacniacza, aby nowy tryb SPDIF wszedł w życie.")
            else:
                print("Uwaga: zmiana jest tylko w RAM. Użyj --save lub `save-flash` i zrestartuj zasilanie, aby była trwała.")
            return 0

        if args.cmd == "backup":
            data = dev.read_all()
            Path(args.output).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"Zapisano backup ({len(data['effects'])} bloków) do {args.output}")
            return 0

        if args.cmd == "restore":
            data = json.loads(Path(args.input).read_text(encoding="utf-8"))
            count = 0
            for item in data.get("effects", []):
                eid = int(item["effect_id"])
                etype = int(item["effect_type"])
                st = item.get("state", {})
                if etype == proto.TYPE_EQ:
                    dev.write_eq(eid, proto.EqState.from_dict(st))
                    count += 1
                elif etype == proto.TYPE_GAIN:
                    dev.write_gain(eid, st.get("enabled", False), st.get("mute", False), st.get("gain_db", 0.0))
                    count += 1
                elif etype in proto.USER_EFFECT_TYPES:
                    pmap = {int(p["selector"]): (int(p["value"]) if p["type"] != "bool" else (1 if p["value"] else 0)) for p in st.get("params", [])}
                    dev.write_user_effect(eid, st.get("enabled", True), pmap)
                    count += 1
            print(f"Przywrócono {count} bloków DSP.")
            if args.save:
                dev.save_to_flash()
                print("Zapisano do pamięci Flash.")
            return 0

        if args.cmd == "save-flash":
            res = dev.save_to_flash()
            print("Zapisano do pamięci Flash:", res)
            return 0

    finally:
        dev.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
