# WING Android

Native Android companion with a dark cyan HUD, ONLINE/OFFLINE/HYBRID modes,
text and speech input, quick actions, and Android TextToSpeech replies.

## Connect to WING

1. Run the WING phone bridge on a host reachable from the phone.
2. Set its `PHONE_BRIDGE_TOKEN` to a strong token (at least 32 characters).
3. In the app, open **Server & Token Preferences**, enter the server URL
   (for example `http://192.168.1.20:8000`) and the same bearer token, then save.
   The token is encrypted using Android Keystore and is never embedded in the
   app source.
4. Select ONLINE to send commands to `POST /api/phone/command`. HYBRID uses the
   server first and falls back to local quick actions if the link is unavailable.
   OFFLINE opens WhatsApp, Brave, or YouTube directly, or reports local system
   status.

## Build

Open `WING_Android` in Android Studio and build the `app` debug variant, or run
`gradle assembleDebug` with JDK 17+ and Android SDK platform 35 installed. The
debug APK is produced at `app/build/outputs/apk/debug/app-debug.apk`.
