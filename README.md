# Phone Camera Motion (Blender add-on)

This add-on streams phone motion to the active Blender scene camera and can
record the result as location and rotation keyframes.

## Install

1. In Blender, open **Edit > Preferences > Add-ons > Install from Disk**.
2. Select `phone_camera_motion.py`, enable **Phone Camera Motion**, then close
   Preferences.
3. In the 3D View, open the sidebar with **N** and select **Phone Motion**.
4. Start the receiver. Open the shown `http://<computer-ip>:8765` address on
   your phone while both devices are on the same trusted Wi-Fi network.
5. Enter the phone key shown in Blender and tap **Start sensor stream**. On
   iOS, allow motion access when prompted.
6. Put the phone in the desired starting pose, then click **Calibrate to
   Current Camera**. The first received pose also establishes the reference
   automatically.
7. Click **Record Keyframes** to record. The add-on advances from the current
   frame using the scene frame rate; stop recording when finished.

The built-in phone page uses the browser's orientation sensor, so it captures
rotation only. Browser APIs do not provide reliable indoor camera position.
For full 6-DoF tracking, a sender can POST to `/motion` on the same receiver
using this JSON shape:

```json
{
  "key": "the key shown in Blender",
  "orientation": [alpha, beta, gamma],
  "position": [x, y, z]
}
```

Angles are in degrees and use the same device-orientation convention as
`DeviceOrientationEvent`. Position is in meters relative to the sender's
tracking origin; its axes are applied directly as Blender world-axis offsets.
The first received pose after startup or calibration becomes the origin.

The receiver listens on all network interfaces. Use it only on a trusted
network, keep the displayed phone key private, and stop the receiver when done.
The phone page uses HTTP; some browsers may restrict sensors on non-secure
origins. If your browser does, use an HTTPS origin/reverse proxy or a sender
that can POST the documented pose format.

## Android app

The `android-companion` project is a native Android sender and does not rely on
browser sensor permissions. Open it in Android Studio and build the debug APK,
or run `gradle assembleDebug` from that directory after installing Android SDK
platform 35 and build tools. Install `app/build/outputs/apk/debug/app-debug.apk`
on the phone. Start the Blender receiver, enter the displayed URL and phone
key in the app, and tap **Start Streaming**. Keep the app open while capturing.

This companion currently streams rotation only. The Android phone and computer
must be on the same trusted local network.

When compiling on a new machine, accept the Android SDK licenses and install
Android SDK Platform 35 and Android SDK Build-Tools 35.0.0. A GitHub Actions
workflow builds the APK on pushes and pull requests; its debug APK is published
as a downloadable workflow artifact.
