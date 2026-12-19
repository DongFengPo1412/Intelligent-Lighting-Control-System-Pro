# Android host

There is one frontend source: `../pc-agent-vision/web_app/`. `build_apk.py` copies it into the APK at build time; do not maintain another `assets/www` source tree. `/pro.html` is a compatibility redirect to `/`.

The native host provides saved server selection, DNS-SD discovery, system insets, explicit file selection and canvas export. Paired direct UDP mode controls the ESP32 arcade without a PC. The Android client accepts game IDs 1–101. See [Phase A pairing](../docs/PHASE_A_NETWORK.md) for the original setup and [cartridge 101](../docs/ARCADE_101_MICROLIGHT_INTEGRATION.md) for the later expansion.

In PC-connected mode, the app can preview the PC camera or request `CAMERA` permission to send front-camera JPEG frames to the PC for processing. Voice input uses the board microphone. The app does not request `RECORD_AUDIO`. [Hardware test record](../docs/PRO_FULL_HARDWARE_ACCEPTANCE.md).

Build a debug APK outside the repository:

```powershell
python -B android-app/build_apk.py `
  --work-dir "$env:USERPROFILE\.codex\cache\tasks\YOUR-TASK\android-build" `
  --output "$env:USERPROFILE\.codex\artifacts\YOUR-TASK\Amadeus-debug.apk" `
  --build-tools "PATH-TO-ANDROID-BUILD-TOOLS" `
  --keystore "PATH-TO-YOUR-PERSISTENT-DEBUG-KEYSTORE"
```

Requires JDK 17, Android SDK platform 35, `tools/aapt2.exe`, `tools/r8.jar`, Build Tools `zipalign.exe` and `lib/apksigner.jar`. Private SDK tools and build outputs are not committed. Reuse your existing development keystore via `--keystore` or `ANDROID_DEBUG_KEYSTORE`; omitting both creates a disposable key in the build directory. A different signing certificate prevents an in-place update; compilation does not establish compatibility with an installed APK. Preserve the keystore privately. This is not a production release signing workflow. Use a current Android System WebView (Chromium 105+); OS minimum 24 alone does not guarantee support for modern web APIs.

The old tracked v1.0 APKs are historical artifacts; they are not automatically updated by source changes and are not linked from the unified frontend. New APKs are delivered outside the repository. Compilation and signature verification do not establish physical phone acceptance.
