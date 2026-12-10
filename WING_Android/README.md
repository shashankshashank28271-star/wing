# WING Android

Native Android companion with a dark cyan HUD, ONLINE/OFFLINE/HYBRID modes,
text and speech input, quick actions, and Android TextToSpeech replies. The
launcher icons are generated from the repository's `wing.ico`.

## Connect to WING

1. Connect the phone over USB with USB debugging enabled and run
   `connect_phone_usb.bat`, or start WING with `start_wing.bat`; WING keeps
   checking for attached ADB devices and sets up `adb reverse tcp:8000 tcp:8000`.
   This USB route works without Wi-Fi or internet.
2. Set its `PHONE_BRIDGE_TOKEN` to a strong token (at least 32 characters).
3. In the app, open **Server & Token Preferences**, enter the same bearer token
   and optionally save a Wi-Fi server URL (for example
   `http://192.168.1.20:8000`), then save. The app probes USB localhost first,
   then the saved Wi-Fi URL.
   The token is encrypted using Android Keystore and is never embedded in the
   app source.
4. Open **Live Laptop HUD** to view the server's live interface. It checks for
   saved source changes every four seconds, bypasses WebView caching, and
   supports swipe-to-refresh. Changes to `main.py`, `modules/`, or `frontend/`
   are served/reloaded without rebuilding the APK.
5. If neither USB nor Wi-Fi is available, the app reports device status/time,
   opens supported local apps, and persists unsupported commands for delivery
   when WING is reachable again.

## Build

Open `WING_Android` in Android Studio and build the `app` debug variant, or run
`gradlew.bat assembleDebug` with JDK 17+ and Android SDK platform 35 installed. The
debug APK is produced at `app/build/outputs/apk/debug/app-debug.apk`.

## Launcher artwork

From the repository root, run
`.\.venv\Scripts\python.exe .\generate_wing_icon.py` to regenerate the Windows
`wing.ico` and all Android launcher-icon densities from the same WING artwork.
