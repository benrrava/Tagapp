[app]
title = Tag
version = 0.1
package.name = tagapp
package.domain = org.friends
source.dir = .
source.include_exts = py,png,ogg,mp3,wav,m4a,aac,flac,opus,3gp,mid,midi
# Pinned: Kivy 2.3.0 does not compile against Python 3.14 (python-for-android's new default)
# plyer/pyjnius/android = GPS + permissions + background service; mapview + requests/... = satellite map
requirements = python3==3.11.5,hostpython3==3.11.5,kivy==2.2.1,paho-mqtt==2.1.0,qrcode,pillow,plyer,pyjnius,android,kivy_garden.mapview,requests,urllib3,idna,charset-normalizer,certifi,camera4kivy,gestures4kivy,pyzbar,libzbar
# QR scanner (Camera4Kivy): needs the "camerax_provider" folder from the Camera4Kivy repo next to main.py
p4a.hook = camerax_provider/gradle_options.py
# REQUEST_INSTALL_PACKAGES: lets the app open the installer for its own updates (updater.py)
android.permissions = INTERNET,VIBRATE,WAKE_LOCK,CAMERA,ACCESS_FINE_LOCATION,ACCESS_COARSE_LOCATION,POST_NOTIFICATIONS,FOREGROUND_SERVICE,RECORD_AUDIO,MODIFY_AUDIO_SETTINGS,REQUEST_INSTALL_PACKAGES
# background service: keeps the music + notification timer going with the screen locked (service/main.py)
services = tagsvc:service/main.py:foreground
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
