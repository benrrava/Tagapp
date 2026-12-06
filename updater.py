"""updater.py - self-update from the latest GitHub Release of the project.

  latest(repo)            newest release that has an .apk: {"build", "tag", "url", "size", "notes", "page"} or None
  download(url, dest, cb) streams the APK to dest; cb(done_bytes, total_bytes). With meta={"build": N} it also writes
                          dest + ".json", which is how pending() later knows what the file is
  pending(dest, build)    a finished download that is newer than `build` and not installed yet: {"build", "path", "size"} or None
  clear(dest)             delete a downloaded APK and its note
  can_install()           Android: is the "install unknown apps" switch on for this app?
  ask_permission()        Android: opens that switch's settings screen
  install(path)           Android: opens the system installer for that APK (returns "ok" or "permission")
  open_page(url)          Android: opens a web page / download link in the browser

The build number is the trailing number of the release tag (build-37, v37, 37 ...). The app's own number is BUILD in
version.py, which the workflow sets to the same number (see UPDATER.md).
"""
import json
import os
import re
import traceback


def parse_build(tag):
    m = re.search(r"(\d+)\s*$", tag or "")
    return int(m.group(1)) if m else None


def pick_release(data):
    """From the GitHub 'latest release' JSON: the newest build with an .apk attached, or None."""
    if not isinstance(data, dict):
        return None
    build = parse_build(data.get("tag_name"))
    apk = next((a for a in data.get("assets", []) if str(a.get("name", "")).lower().endswith(".apk")), None)
    if build is None or apk is None:
        return None
    return {"build": build, "tag": data.get("tag_name"), "url": apk.get("browser_download_url"),
            "size": apk.get("size") or 0, "notes": (data.get("body") or "").strip(), "page": data.get("html_url")}


def latest(repo, timeout=10):
    import requests
    r = requests.get("https://api.github.com/repos/%s/releases/latest" % repo, timeout=timeout,
                     headers={"Accept": "application/vnd.github+json", "User-Agent": "TagGame-updater"})
    if r.status_code == 404:
        raise RuntimeError("no release found in %s (is the repository public and does it have a release?)" % repo)
    r.raise_for_status()
    return pick_release(r.json())


def download(url, dest, cb=None, cancel=None, meta=None):
    import requests
    tmp = dest + ".part"
    with requests.get(url, stream=True, timeout=20, headers={"User-Agent": "TagGame-updater"}) as r:
        r.raise_for_status()
        total, done = int(r.headers.get("content-length") or 0), 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(64 * 1024):
                if cancel and cancel():
                    raise RuntimeError("cancelled")
                f.write(chunk)
                done += len(chunk)
                if cb:
                    cb(done, total)
    if total and done != total:
        raise RuntimeError("download incomplete (%d of %d bytes)" % (done, total))
    os.replace(tmp, dest)
    if meta is not None:  # remember what this file is, so a later launch can offer to install it without downloading again
        try:
            with open(dest + ".json", "w") as f:
                json.dump({"build": int(meta["build"]), "size": done}, f)
        except Exception:
            print(traceback.format_exc(), flush=True)
    return dest


def clear(dest):
    for p in (dest, dest + ".json", dest + ".part"):
        try:
            os.remove(p)
        except OSError:
            pass


def _readable(path):
    """Does Android see a valid app in this file? (True if we can't tell.)"""
    try:
        from jnius import autoclass
        act = autoclass("org.kivy.android.PythonActivity").mActivity
        return act.getPackageManager().getPackageArchiveInfo(path, 0) is not None
    except Exception:
        return True


def pending(dest, current_build):
    """A completely downloaded APK that is newer than the running build, i.e. downloaded but not installed yet.
    A leftover of a build that is already installed is deleted."""
    try:
        with open(dest + ".json") as f:
            m = json.load(f)
        build, size = int(m["build"]), int(m["size"])
    except Exception:
        return None
    if not os.path.isfile(dest) or os.path.getsize(dest) != size:
        return None  # missing, or not the file the note describes
    if build <= current_build:
        clear(dest)  # installed already
        return None
    if not _readable(dest):
        return None
    return {"build": build, "path": dest, "size": size}


def download_dir():
    """A folder the system installer can read: the app's folder on shared storage (falls back to its cache)."""
    from jnius import autoclass
    act = autoclass("org.kivy.android.PythonActivity").mActivity
    d = act.getExternalFilesDir(None) or act.getCacheDir()
    return str(d.getAbsolutePath())


def diagnose(path):
    """One line explaining the usual reasons for 'App not installed': signing key and version code of the installed app
    vs. the downloaded APK."""
    try:
        import hashlib
        from jnius import autoclass
        act = autoclass("org.kivy.android.PythonActivity").mActivity
        pm = act.getPackageManager()
        flag = autoclass("android.content.pm.PackageManager").GET_SIGNING_CERTIFICATES

        def look(info):
            if info is None:
                return None, None
            signers = info.signingInfo.getApkContentsSigners()
            raw = bytes(b & 0xFF for b in signers[0].toByteArray())
            return hashlib.sha256(raw).hexdigest()[:10].upper(), info.versionCode

        k_old, v_old = look(pm.getPackageInfo(act.getPackageName(), flag))
        k_new, v_new = look(pm.getPackageArchiveInfo(path, flag))
        if k_new is None:
            return "DEBUG: the downloaded file can't be read as an app (bad or partial download)"
        return "DEBUG: key %s -> %s (%s) | versionCode %s -> %s" % (
            k_old, k_new, "same" if k_old == k_new else "DIFFERENT, this is why it fails", v_old, v_new)
    except Exception as e:
        return "DEBUG: could not compare (%s)" % str(e)[:80]


def can_install():
    """True when Android lets this app install APKs (the "install unknown apps" switch, asked once per app)."""
    from jnius import autoclass
    act = autoclass("org.kivy.android.PythonActivity").mActivity
    sdk = autoclass("android.os.Build$VERSION").SDK_INT
    return sdk < 26 or bool(act.getPackageManager().canRequestPackageInstalls())


def ask_permission():
    """Open Android's "allow installs from this app" screen for TAG."""
    from jnius import autoclass
    act = autoclass("org.kivy.android.PythonActivity").mActivity
    Intent = autoclass("android.content.Intent")
    Uri = autoclass("android.net.Uri")
    i = Intent(autoclass("android.provider.Settings").ACTION_MANAGE_UNKNOWN_APP_SOURCES,
               Uri.parse("package:" + act.getPackageName()))
    act.startActivity(i)


def install(path):
    from jnius import autoclass
    act = autoclass("org.kivy.android.PythonActivity").mActivity
    Intent = autoclass("android.content.Intent")
    Uri = autoclass("android.net.Uri")
    if not can_install():
        ask_permission()
        return "permission"
    # Build the content:// Uri by hand (same shape FileProvider.getUriForFile makes). Looking up the FileProvider
    # class itself fails from a background thread (pyjnius only sees system classes there); the provider declared in
    # the manifest (camerax_provider/gradle_options.py) still serves the file when the installer asks for it.
    auth = act.getPackageName() + ".tagfileprovider"
    ext = act.getExternalFilesDir(None)
    ext_root = str(ext.getAbsolutePath()) if ext else None
    cache_root = str(act.getCacheDir().getAbsolutePath())
    if ext_root and path.startswith(ext_root + "/"):
        name, rel = "ext_files", path[len(ext_root) + 1:]
    elif path.startswith(cache_root + "/"):
        name, rel = "cache", path[len(cache_root) + 1:]
    else:
        raise RuntimeError("update file is outside the shared folders: " + path)
    uri = Uri.parse("content://%s/%s/%s" % (auth, name, Uri.encode(rel, "/")))
    i = Intent(Intent.ACTION_VIEW)
    i.setDataAndType(uri, "application/vnd.android.package-archive")
    i.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_GRANT_READ_URI_PERMISSION)
    act.startActivity(i)
    return "ok"


def open_page(url):
    from jnius import autoclass
    act = autoclass("org.kivy.android.PythonActivity").mActivity
    Intent = autoclass("android.content.Intent")
    i = Intent(Intent.ACTION_VIEW, autoclass("android.net.Uri").parse(url))
    i.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    act.startActivity(i)
