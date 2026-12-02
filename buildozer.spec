[app]
title = Tag
version = 0.1
package.name = tagapp
package.domain = org.friends
source.dir = .
source.include_exts = py,ogg,png
# Pinned: Kivy 2.3.0 does not compile against Python 3.14 (python-for-android's new default)
requirements = python3==3.11.5,hostpython3==3.11.5,kivy==2.2.1,paho-mqtt==2.1.0,qrcode,pillow
# QR *scanning* is off for now (zbarcam is hard to package); add ,kivy_garden.zbarcam back to try it
android.permissions = INTERNET,VIBRATE,WAKE_LOCK
orientation = portrait
fullscreen = 0
android.archs = arm64-v8a
android.ccache = 1
android.accept_sdk_license = True
source.exclude_dirs = .venv,.venv-desktop,bin,.buildozer,.tools

p4a.branch = v2024.01.21
android.ndk = 25b
android.api = 33
android.minapi = 24

[buildozer]
log_level = 2
