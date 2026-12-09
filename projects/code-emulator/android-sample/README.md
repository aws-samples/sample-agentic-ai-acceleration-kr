# android-sample

A minimal Android app for verifying host builds and instrumentation tests. Pressing the button increments a counter; it has 2 Espresso instrumentation tests and 1 unit test.

```bash
./gradlew assembleDebug assembleDebugAndroidTest   # app/build/outputs/apk/debug/app-debug.apk, .../androidTest/debug/app-debug-androidTest.apk
```
In this lab, `lab.py images` copies this folder into the builder image; the builder runtime builds it on the shared session volume and the emulator runtime installs the APKs and runs the Espresso tests.
