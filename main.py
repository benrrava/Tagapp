"""TAG background service (python-for-android foreground service).

Keeps the game alive while the screen is locked:
  * plays the killer / last-man song (Android MediaPlayer, so it doesn't depend on the Kivy clock)
  * shows a live countdown + your status in the notification (readable on the lock screen)
It listens to the same MQTT room state as the app and stops itself when the game ends.
"""
import json, os, time, traceback
from math import ceil
import paho.mqtt.client as mqtt
from jnius import autoclass

BROKER, PFX = "broker.hivemq.com", "dbdtag/"
CHANNEL = "tag_game"
QUIET_LAST, QUIET_VOL = 60000, 0.5  # final minute: song at 50% (keep in sync with main.py)


def ms():
    return time.time() * 1000


arg = json.loads(os.environ.get("PYTHON_SERVICE_ARGUMENT") or "{}")
CODE, ME, OFF, TRACKS = arg["code"], arg["me"], arg.get("off", 0), arg["tracks"]
KILLER_TRACK = arg.get("track") or ""

PythonService = autoclass("org.kivy.android.PythonService")
svc = PythonService.mService
SDK = autoclass("android.os.Build$VERSION").SDK_INT
Context = autoclass("android.content.Context")
NotificationBuilder = autoclass("android.app.Notification$Builder")
MediaPlayer = autoclass("android.media.MediaPlayer")


def log(*a):
    print("[tagsvc]", *a, flush=True)


# ---------- notification ----------
def make_channel():
    if SDK >= 26:
        NotificationChannel = autoclass("android.app.NotificationChannel")
        nm = svc.getSystemService(Context.NOTIFICATION_SERVICE)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Game status", 2))  # 2 = IMPORTANCE_LOW (silent)


def notify(title, text, end_local_ms=None):
    """(Re)post the foreground notification. end_local_ms: phone-clock time the game ends (live countdown)."""
    try:
        b = NotificationBuilder(svc, CHANNEL) if SDK >= 26 else NotificationBuilder(svc)
        b.setContentTitle(title)
        b.setContentText(text)
        b.setSmallIcon(svc.getApplicationInfo().icon)
        b.setOngoing(True)
        b.setOnlyAlertOnce(True)
        b.setVisibility(1)  # VISIBILITY_PUBLIC: show on the lock screen
        if end_local_ms and SDK >= 24:
            b.setShowWhen(True)
            b.setUsesChronometer(True)
            b.setChronometerCountDown(True)
            b.setWhen(int(end_local_ms))
        else:
            b.setShowWhen(False)
        svc.startForeground(1, b.build())  # same id as the service's own notification, so it replaces it
    except Exception:
        log(traceback.format_exc())


# ---------- audio ----------
mp = None
cur = None


def stop_audio():
    global mp, cur
    if mp is not None:
        try:
            mp.stop()
            mp.release()
        except Exception:
            pass
    mp, cur = None, None


def play(key, path, vol):
    global mp, cur
    stop_audio()
    try:
        mp = MediaPlayer()
        mp.setDataSource(path)
        mp.setLooping(True)
        mp.setWakeMode(svc, 1)  # PARTIAL_WAKE_LOCK: keep playing with the screen off
        mp.prepare()
        mp.setVolume(vol, vol)
        mp.start()
        cur = key
    except Exception:
        log("could not play", path, traceback.format_exc())
        mp, cur = None, key  # remember the key so we don't retry every second


def track_path(key, S):
    if key == "lastman":
        name = S.get("lm_track") or "lastman.ogg"
        if not os.path.exists(os.path.join(TRACKS, name)):
            name = "lastman.ogg"
    else:
        name = KILLER_TRACK
        if not name and os.path.isdir(TRACKS):
            files = sorted(f for f in os.listdir(TRACKS) if f.endswith(".ogg") and not f.startswith("lastman"))
            name = files[0] if files else ""
    return os.path.join(TRACKS, name) if name else None


# ---------- game state (same MQTT room as the app) ----------
st = {"S": None}


def on_connect(c, u, f, rc, p):
    c.subscribe(PFX + CODE + "/state", 1)  # the retained state arrives immediately


def on_message(c, u, msg):
    try:
        if msg.topic.endswith("/state"):
            st["S"] = json.loads(msg.payload)
    except Exception:
        log(traceback.format_exc())


def status_of(S, me, h):
    killer = me["role"] == "killer"
    if h < S["start"]:
        return "GET READY %d" % ceil((S["start"] - h) / 1000)
    if killer:
        if h < S["rel"]:
            return "RELEASE IN %d" % ceil((S["rel"] - h) / 1000)
        if h < S["stun"]["until"]:
            return "STUNNED %d" % ceil((S["stun"]["until"] - h) / 1000)
        return "HUNT"
    return "DOWN - show your QR to a healer" if me["down"] else ("RUN" if h < S["rel"] else "SURVIVE")


def main():
    make_channel()
    notify("TAG", "Connecting...")
    try:  # keep the CPU awake so the loop keeps running with the screen off
        wl = svc.getSystemService(Context.POWER_SERVICE).newWakeLock(1, "tag:game")
        wl.acquire()
    except Exception:
        log("no wake lock", traceback.format_exc())

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    c.on_connect, c.on_message = on_connect, on_message
    c.connect_async(BROKER, 1883, keepalive=30)
    c.loop_start()

    last = None
    while True:
        time.sleep(1)
        S = st["S"]
        if not S:
            continue
        if S["phase"] == "over":
            win = "Killer wins" if S.get("win") == "killer" else "Survivors win"
            stop_audio()
            notify("TAG - game over", win)
            time.sleep(4)
            break
        me = S["players"].get(ME)
        if S["phase"] != "play" or not me:
            continue
        h = ms() + OFF
        killer = me["role"] == "killer"
        title = "TAG - " + ("you are the KILLER" if killer else "Survivor")
        text = status_of(S, me, h)
        if (title, text) != last:  # the countdown ticks by itself; only repost when the status changes
            last = (title, text)
            notify(title, text, S["end"] - OFF)

        key = "lastman" if (S.get("lm") and h >= S["lm_at"]) else ("killer" if killer and h >= S["rel"] else None)
        vol = QUIET_VOL if S["end"] - h < QUIET_LAST else 1.0
        if key != cur:
            stop_audio()
            if key:
                path = track_path(key, S)
                if path and os.path.isfile(path):
                    play(key, path, vol)
                else:
                    log("track missing for", key, path)
                    cur = key
        elif mp is not None:
            try:
                mp.setVolume(vol, vol)
            except Exception:
                pass

    c.loop_stop()
    stop_audio()
    try:
        svc.stopForeground(True)
        svc.stopSelf()
    except Exception:
        pass


try:
    main()
except Exception:
    log(traceback.format_exc())
