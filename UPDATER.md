# Auto updater

Everything is already wired in this folder; the only thing left for you is the signing-key secret (step 1).

- `main.py`: `UPDATE_REPO = "benrrava/Tagapp"`. The app checks the newest GitHub Release 6 s after opening (home screen
  only) and from the "Build N - check for updates" button. If the release's build number is higher than the app's
  `BUILD` (`version.py`), it offers "Update now": downloads the .apk and opens the Android installer.
- `buildozer.spec`: `REQUEST_INSTALL_PACKAGES` added to `android.permissions`.
- `.github/workflows/build.yml`: stamps `version.py` with the run number, uses the shared signing key, and publishes
  each build as its own release (`build-N`), keeping the 3 newest.

## 1. Add the signing key (once)

Android only installs an update over an app signed with the same key. Put the key in a repository secret:

GitHub repo > Settings > Secrets and variables > Actions > New repository secret
- Name: `DEBUG_KEYSTORE_B64`
- Value: the whole text inside `DEBUG_KEYSTORE_B64.txt` (one line)

Without the secret the build still works but warns, and its APK can't update the one on your phone.

## 2. First install

Uninstall the old app, install the first APK built with the key, and allow "install unknown apps" for TAG when Android
asks. From the next build on, the app finds updates by itself.
