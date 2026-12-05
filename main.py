"""Flet entrypoint for desktop and Android APK builds (`flet build apk/windows/linux`)."""

from arylic_dsp.flet_app import run_flet_app

if __name__ == "__main__":
    run_flet_app(web=False)
