# Android host

There is one frontend source: `../pc-agent-vision/web_app/`. `build_apk.py` copies it into the APK at build time; do not maintain another `assets/www` source tree. `/pro.html` is a compatibility redirect to `/`.

The native host provides saved server selection, DNS-SD discovery, system insets, explicit file selection and canvas export. Paired direct UDP mode controls the ESP32 arcade without a PC. The Android client accepts game IDs 1–101. See [Phase A pairing](../docs/PHASE_A_NETWORK.md) for the original setup and [cartridge 101](../docs/ARCADE_101_MICROLIGHT_INTEGRATION.md) for the later expansion.

A manual search shares one retry budget across UDP and DNS-SD. The first verified server wins. A manual target change or pause retires pending callbacks. After eight retries, start a new search from the connection dialog.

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

Tracked APKs are historical snapshots. Their bundled `assets/www` files reflect the source at packaging time. A connected client can load a newer page from the PC. Rebuild the APK to update the bundled interface. Keep new build outputs outside source control.
