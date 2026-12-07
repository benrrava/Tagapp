"""TAG background service (python-for-android foreground service).

Keeps the game alive while the screen is locked:
  * plays the killer / last-man song (streamed from the file, opened ahead of time during the countdown, so it doesn't depend on the Kivy clock)
  * shows a live countdown + your status in the notification (readable on the lock screen)
It listens to the same MQTT room state as the app and stops itself when the game ends.
"""
import collections, json, os, sys, threading, time, traceback
from array import array
from math import ceil
import paho.mqtt.client as mqtt
from jnius import autoclass

BROKER, PFX = "broker.hivemq.com", "dbdtag/"
CHANNEL = "tag_game"
LOBBY_TIMEOUT = 20 * 60  # s without any room change before an abandoned service stops itself
QUIET_LAST, QUIET_VOL = 60000, 0.5  # final minute: song at 50% (keep in sync with main.py)


# ---------- mu-law codec ----------
# python-for-android leaves the stdlib "audioop" module out of the APK, so the codec is done here.
def _ulaw_enc(s):
    sign = 0x80 if s < 0 else 0
    s = min(abs(s), 32635) + 0x84
    exp = max(0, s.bit_length() - 8)
    return ~(sign | (exp << 4) | ((s >> (exp + 3)) & 0x0F)) & 0xFF


def _ulaw_dec(u):
    u = ~u & 0xFF
    s = (((u & 0x0F) << 3) + 0x84) << ((u >> 4) & 7)
    s -= 0x84
    return -s if u & 0x80 else s


ULAW_ENC = bytes(_ulaw_enc(s - 32768) for s in range(65536))  # indexed by sample + 32768
ULAW_DEC = [_ulaw_dec(u) for u in range(256)]


def lin2ulaw(pcm):
    """16-bit little-endian PCM bytes -> mu-law bytes."""
    a = array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    return bytes(ULAW_ENC[v + 32768] for v in a)


def ulaw2lin(data):
    """mu-law bytes -> 16-bit little-endian PCM bytes."""
    return array("h", [ULAW_DEC[b] for b in data]).tobytes()


def mix(a, b):
    """Sum two 16-bit PCM buffers (clipped)."""
    x, y = array("h"), array("h")
    x.frombytes(a)
    y.frombytes(b)
    return array("h", [max(-32768, min(32767, i + j)) for i, j in zip(x, y)]).tobytes()


def amp(pcm, g):
    """Make 16-bit PCM louder (g > 1) or quieter (g < 1), clipped so it can't wrap around."""
    if abs(g - 1.0) < 0.01:
        return pcm
    a = array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    return array("h", [max(-32768, min(32767, int(v * g))) for v in a]).tobytes()


def ms():
    return time.time() * 1000


T0 = time.time()  # service start, so the logcat lines below show where the time goes


arg = json.loads(os.environ.get("PYTHON_SERVICE_ARGUMENT") or "{}")
CODE, ME, OFF, TRACKS = arg["code"], arg["me"], arg.get("off", 0), arg["tracks"]
KILLER_TRACK = arg.get("track") or ""
CTL = arg.get("ctl")  # small JSON file the app writes with the voice settings (mic mode, hear on/off)

PythonService = autoclass("org.kivy.android.PythonService")
svc = PythonService.mService
SDK = autoclass("android.os.Build$VERSION").SDK_INT
Context = autoclass("android.content.Context")
NotificationBuilder = autoclass("android.app.Notification$Builder")


def log(*a):
    print("[tagsvc] t+%.1fs" % (time.time() - T0), *a, flush=True)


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
# Songs stream straight from their (single, unchunked) files: streamplayer.py decodes a couple of seconds ahead of the
# speaker, so even a long song starts at once and never sits in RAM. This round's songs are opened in the background
# during the GET READY countdown, so starting one is just start(). If streaming fails on a phone, the whole file is
# played with android.media.MediaPlayer instead (slower to open, but it plays everywhere).
mp = None  # the Song playing now
cur = None
ready, tried = {}, set()  # path -> prepared (not started) Song; paths already queued for preparing
ready_lock = threading.Lock()

MUSIC_STATUS = os.path.join(os.path.dirname(CTL), "music.json") if CTL else None


def set_music_status(state, err=""):
    """Tell the app how the music is doing ('ok' / 'failed'), so a failure shows on screen
    and the app can play the song itself when the service can't."""
    log("music status:", state, err)
    if not MUSIC_STATUS:
        return
    try:
        with open(MUSIC_STATUS + ".tmp", "w") as f:
            json.dump({"state": state, "err": str(err)[-200:], "t": time.time()}, f)
        os.replace(MUSIC_STATUS + ".tmp", MUSIC_STATUS)
    except Exception:
        log(traceback.format_exc())


sys.path.insert(0, os.path.dirname(os.path.abspath(TRACKS)))  # streamplayer.py sits next to main.py / tracks/
import wire  # noqa: E402  (compact network format, also next to main.py; must match the app's copy)
PFX = wire.PFX
try:
    import streamplayer  # noqa: E402
    streamplayer.set_logger(lambda *a: log(*a))
except Exception:
    streamplayer = None
    log("streamplayer import failed", traceback.format_exc())


def Song(path):
    """The song player: streaming (decodes ahead while it plays). Raises if streamplayer isn't usable."""
    if streamplayer is None:
        raise RuntimeError("streamplayer could not be imported")
    return streamplayer.StreamSong(path)


class MediaPlayerSong:
    """Fallback: one song file in a MediaPlayer. prepare() does the slow open of the whole file;
    start() is then instant. Loops until released."""

    def __init__(self, path):
        self.path, self.p = path, None

    def prepare(self):
        if self.p is not None:
            return
        MediaPlayer = autoclass("android.media.MediaPlayer")
        p = MediaPlayer()
        try:
            p.setDataSource(self.path)
            p.setLooping(True)
            p.prepare()
        except Exception:
            try:
                p.release()
            except Exception:
                pass
            raise
        self.p = p

    def start(self, vol):
        self.prepare()  # no-op when it was prepared ahead of time
        self.set_volume(vol)
        self.p.start()

    def set_volume(self, vol):
        if self.p is not None:
            self.p.setVolume(float(vol), float(vol))

    def progress(self):
        return 1  # MediaPlayer.start() would have thrown if it couldn't play

    def release(self):
        p, self.p = self.p, None
        if p is not None:
            for fn in ("stop", "release"):
                try:
                    getattr(p, fn)()
                except Exception:
                    pass


def preload(path):
    """Open a song in the background so starting it later is just a start() call."""
    with ready_lock:
        if not path or path in tried or not os.path.isfile(path):
            return
        tried.add(path)
    try:
        t0 = time.time()
        sg = Song(path)
        sg.prepare()
        with ready_lock:
            ready[path] = sg
        log("prepared", os.path.basename(path), "in %.2fs" % (time.time() - t0))
    except Exception:
        log("could not prepare", path, traceback.format_exc())


def release_ready():
    with ready_lock:
        songs, _ = list(ready.values()), ready.clear()
    for sg in songs:
        sg.release()


def stop_audio():
    global mp, cur
    if mp is not None:
        mp.release()
    mp, cur = None, None


started_at = [0.0]


def play(key, path, vol):
    global mp, cur
    stop_audio()
    cur = key  # remember the key so we don't retry every second, whatever happens below
    try:
        with ready_lock:
            mp = ready.pop(path, None)
        if mp is None:  # not prepared yet: open it now (this is the slow path)
            log("not prepared, opening", os.path.basename(path))
            mp = Song(path)
        t0 = time.time()
        mp.start(vol)
        started_at[0] = time.time()
        log("started", key, "in %.2fs" % (time.time() - t0))
    except Exception:
        err = traceback.format_exc()
        log("could not stream", path, err)
        fall_back(path, vol, err)


def fall_back(path, vol, why):
    """Streaming doesn't work on this phone: play the whole file with MediaPlayer instead."""
    global mp
    if mp is not None:
        mp.release()
    mp = None
    try:
        mp = MediaPlayerSong(path)
        mp.start(vol)
        started_at[0] = 0.0
        set_music_status("fallback", "streaming: " + str(why).strip().splitlines()[-1])
    except Exception:
        err = traceback.format_exc()
        log("MediaPlayer fallback failed too", err)
        if mp is not None:
            mp.release()
        mp = None
        set_music_status("failed", err.strip().splitlines()[-1])  # the app then plays the song itself


def watchdog(path, vol):
    """Called a few times a second while a song should be playing: fall back if streaming broke or is silent."""
    if mp is None or isinstance(mp, MediaPlayerSong):
        return
    if getattr(mp, "failed", False):
        fall_back(path, vol, getattr(mp, "error", "") or "streaming failed")
    elif started_at[0] and time.time() - started_at[0] > 3:
        started_at[0] = 0.0  # checked once, 3 s after the start
        if mp.progress() > 0:
            set_music_status("ok")
        else:
            fall_back(path, vol, "AudioTrack is silent: playback position stuck at 0")


AUDIO_EXTS = (".ogg", ".mp3", ".wav", ".m4a", ".aac", ".flac", ".opus", ".3gp", ".mid", ".midi")


def audio_files():
    if not os.path.isdir(TRACKS):
        return []
    return sorted(f for f in os.listdir(TRACKS) if f.lower().endswith(AUDIO_EXTS))


def track_path(key, S):
    if key == "lastman":
        name = S.get("lm_track") or ""
        if not name or not os.path.exists(os.path.join(TRACKS, name)):
            files = audio_files()  # any song can be a last-man song; default: a lastman* file, else the first
            name = next((f for f in files if f.startswith("lastman")), files[0] if files else "")
    else:
        name = ctl.get("track") or KILLER_TRACK
        if not name:
            files = audio_files()  # any song can be a killer theme
            name = files[0] if files else ""
    return os.path.join(TRACKS, name) if name else None


# ---------- stun cue for the killer: a sound + a vibration when the stun starts and when it ends ----------
# The killer's phone is usually in a pocket with the screen off, so this lives here (the service keeps running) and not
# in the app. Vibration patterns are [wait, buzz, wait, buzz, ...] in milliseconds.
SFX_DIR = os.path.join(os.path.dirname(os.path.abspath(TRACKS)), "sfx")
STUN_VIBRATION = {"start": [0, 450, 120, 450, 120, 450],  # three long buzzes: "you were hit, you can't move"
                  "end": [0, 120, 90, 120]}               # two short taps: "you are free, go"


def vibrate(pattern):
    """Vibrate with a [wait, buzz, wait, buzz...] pattern. Needs the VIBRATE permission (already in buildozer.spec)."""
    try:
        vib = svc.getSystemService(Context.VIBRATOR_SERVICE)
        if vib is None or not vib.hasVibrator():
            return
        if SDK >= 26:
            VibrationEffect = autoclass("android.os.VibrationEffect")
            vib.vibrate(VibrationEffect.createWaveform(pattern, -1))  # -1 = don't repeat
        else:
            vib.vibrate(pattern, -1)
    except Exception:
        log("vibrate failed", traceback.format_exc())


def play_cue(name):
    """Play sfx/<name>.ogg once on its own thread, so it never delays the main loop or the song."""
    path = os.path.join(SFX_DIR, name + ".ogg")

    def run():
        p = None
        try:
            MediaPlayer = autoclass("android.media.MediaPlayer")
            p = MediaPlayer()
            p.setDataSource(path)
            p.prepare()
            p.setVolume(1.0, 1.0)
            p.start()
            time.sleep(p.getDuration() / 1000.0 + 0.3)
        except Exception:
            log("cue sound failed", path, traceback.format_exc())
        finally:
            if p is not None:
                for fn in ("stop", "release"):
                    try:
                        getattr(p, fn)()
                    except Exception:
                        pass

    threading.Thread(target=run, daemon=True).start()


def stun_cue(kind):
    log("stun cue:", kind)
    vibrate(STUN_VIBRATION[kind])
    play_cue("stun_" + kind)


# ---------- game state (same MQTT room as the app) ----------
st = {"S": None}


def on_connect(c, u, f, rc, p):
    # state (retained, arrives immediately) + the two voice channels: /va = everyone, /vt = survivors only
    c.subscribe([(PFX + CODE + "/state", 1), (PFX + CODE + "/va", 0), (PFX + CODE + "/vt", 0)])


def on_message(c, u, msg):
    try:
        if msg.topic.endswith("/state"):
            S = wire.decode(msg.payload)  # None = empty / unreadable packet: keep the state we have
            if S is not None:
                st["S"] = S
        elif msg.topic.endswith("/va") or msg.topic.endswith("/vt"):
            voice_in(msg.topic[-2:], msg.payload)
    except Exception:
        log(traceback.format_exc())


# ---------- voice chat ----------
# 8 kHz 16-bit mono, sent as 60 ms packets compressed to 8-bit mu-law (~8 KB/s while talking).
# Push-to-talk: packets are only sent while the Talk button is held. QoS 0 for low latency.
RATE, CHUNK_BYTES = 8000, 960  # 60 ms per packet (was 100 ms): less waiting before the first sound
ctl = {"mic": "off", "hear": True, "song": True, "song_vol": 1.0, "vgain": 2.5}  # vgain 2.5 = voices 2.5x louder
vstat = {"sent": 0, "rx": 0, "played": 0, "peak": 0, "mic": "idle", "err": ""}  # shown in the app, to see where voice breaks
VOICE_STATUS = os.path.join(os.path.dirname(CTL), "voicestat.json") if CTL else None


def write_vstat():
    if not VOICE_STATUS:
        return
    vstat["t"] = time.time()  # heartbeat: the app treats a status older than a few seconds as "service not running"
    try:
        with open(VOICE_STATUS + ".tmp", "w") as f:
            json.dump(vstat, f)
        os.replace(VOICE_STATUS + ".tmp", VOICE_STATUS)
    except Exception:
        pass
vlock = threading.Lock()
jit, seen, playing = {}, {}, set()  # per-speaker jitter queues, last-heard times, speakers being played
alive = True
client = None
ME_B = ME.encode("ascii", "ignore")[:3].ljust(3, b"_")
_ctl_mtime = [0]


def read_ctl():
    if not CTL:
        return
    try:
        m = os.path.getmtime(CTL)
        if m != _ctl_mtime[0]:
            with open(CTL) as f:
                d = json.load(f)
            _ctl_mtime[0] = m  # only once it parsed: a half-written file is simply read again next time
            ctl["mic"], ctl["hear"] = d.get("mic", "off"), bool(d.get("hear", True))
            ctl["track"] = d.get("track") or ""
            ctl["song"] = bool(d.get("song", True))  # the player's own "song on/off" switch
            ctl["song_vol"] = max(0.0, min(1.0, float(d.get("song_vol", 1.0))))  # song volume slider
            ctl["off"] = float(d.get("off", ctl.get("off", OFF)))  # the app keeps re-measuring the clock offset
            ctl["vgain"] = max(0.0, min(5.0, float(d.get("vgain", 2.5))))  # voice volume slider (1.0 = original level)
    except Exception:
        pass


def my_state():
    S = st["S"]
    me = S["players"].get(ME) if S else None
    return S, me


def voice_in(kind, data):
    """A voice packet arrived: 3 bytes sender id + mu-law audio. Queue it for the playback thread."""
    vstat["rx"] += 1  # raw packets that reached this phone (before any filtering)
    if len(data) < 10 or not ctl["hear"]:
        return
    S, me = my_state()
    if not me or S["phase"] != "play":
        return
    if kind == "vt" and me["role"] != "surv":  # the killer never hears the survivors-only channel
        return
    sid = bytes(data[:3]).decode("ascii", "ignore")
    if sid == ME:
        return
    pcm = ulaw2lin(bytes(data[3:]))
    with vlock:
        q = jit.setdefault(sid, collections.deque())
        q.append(pcm)
        vstat["played"] += 1
        while len(q) > 10:  # cap the delay at ~600 ms: drop the oldest audio instead of lagging
            q.popleft()
        seen[sid] = time.time()


ByteBuffer = autoclass("java.nio.ByteBuffer")
_dbuf = ByteBuffer.allocateDirect(CHUNK_BYTES)  # AudioRecord fills this one
_hbuf = ByteBuffer.allocate(CHUNK_BYTES)        # heap copy, so .array() can hand the bytes back to Python


def mic_read(rec):
    """Read one chunk from the mic -> bytes (b'' if nothing). pyjnius copies Python buffers into Java,
    so the audio can't be read into a bytearray; read into a direct ByteBuffer and copy it out instead."""
    _dbuf.clear()
    n = rec.read(_dbuf, CHUNK_BYTES)
    vstat["rd"] = n  # last AudioRecord.read() result: bytes read, or a negative Android error code
    if n <= 0:
        return b""
    _dbuf.position(0)
    _dbuf.limit(n)
    _hbuf.clear()
    _hbuf.put(_dbuf)
    raw = _hbuf.array()
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw[:n])
    return bytes((v & 0xFF) for v in list(raw)[:n])  # Java bytes are signed


def guarded(fn):
    """Run a voice loop forever: if it ever raises, log it, show it in the app and start it again
    (an unguarded thread would just die and voice would stay silent with no message)."""
    def run():
        while alive:
            try:
                fn()
                return
            except Exception:
                vstat["err"] = (fn.__name__ + ": " + traceback.format_exc().strip().splitlines()[-1])[-120:]
                log(fn.__name__, "crashed, restarting", traceback.format_exc())
                time.sleep(1)
    return run


def capture_loop():
    AudioRecord = autoclass("android.media.AudioRecord")
    rec = None
    last_on, logged, bad, zero_run = 0.0, False, 0, 0
    while alive:
        read_ctl()
        S, me = my_state()
        mic = ctl["mic"]
        on = bool(me) and S["phase"] == "play" and mic in ("all", "team") and (mic == "all" or me["role"] == "surv")
        if on:
            last_on = time.time()
        else:
            if rec is None:
                time.sleep(0.02)  # idle: notice the Talk button almost at once
                continue
            if time.time() - last_on > 10:  # not talking for a while: release the mic (indicator goes away)
                try:
                    rec.stop()
                    rec.release()
                except Exception:
                    pass
                rec = None
                continue
            mic_read(rec)  # keep the mic warm for 10 s and throw the audio away,
            continue                       # so the next press starts instantly with no clipped first word
        if rec is None:
            try:
                size = max(AudioRecord.getMinBufferSize(RATE, 16, 2), 6400)
                for src in (7, 1):  # 7 = VOICE_COMMUNICATION (echo/noise processing); 1 = plain MIC if a phone rejects it
                    rec = AudioRecord(src, RATE, 16, 2, size)
                    if rec.getState() == 1:  # 1 = STATE_INITIALIZED; anything else is almost always a denied mic permission
                        break
                    rec.release()
                    rec = None
                if rec is None:
                    raise RuntimeError("microphone not initialised (RECORD_AUDIO permission denied?)")
                vstat["src"] = src
                rec.startRecording()
                logged, bad, zero_run = False, 0, 0
                if rec.getRecordingState() != 3:  # 3 = RECORDSTATE_RECORDING
                    raise RuntimeError("startRecording() did not start the microphone")
                vstat["mic"] = "recording"
            except Exception:
                log("mic failed", traceback.format_exc())
                if rec is not None:
                    try:
                        rec.release()
                    except Exception:
                        pass
                vstat["mic"] = "FAILED"
                vstat["err"] = traceback.format_exc().strip().splitlines()[-1][-120:]
                rec = None
                time.sleep(2)
                continue
        pcm = mic_read(rec)
        if not pcm:
            bad += 1
            if bad > 20:  # ~1 s of reads that return nothing: the recorder is dead, build a new one
                vstat["mic"] = "read error %s" % vstat.get("rd")
                vstat["err"] = "AudioRecord.read returned %s" % vstat.get("rd")
                try:
                    rec.stop()
                    rec.release()
                except Exception:
                    pass
                rec, bad = None, 0
                time.sleep(1)
            else:
                time.sleep(0.05)
            continue
        bad = 0
        if not logged:  # one-off sanity check in logcat: peak 0 means the mic is silent/blocked
            logged = True
            a = array("h")
            a.frombytes(pcm[: len(pcm) // 2 * 2])
            log("mic ok, first chunk peak =", max((abs(v) for v in a), default=0))
        a2 = array("h")
        a2.frombytes(pcm[: len(pcm) // 2 * 2])
        vstat["peak"] = max((abs(v) for v in a2), default=0)  # 0 all the time = the phone gives this service a silent mic
        zero_run = zero_run + 1 if vstat["peak"] == 0 else 0
        # push-to-talk: everything is sent while the Talk button is held
        try:
            info = client.publish(PFX + CODE + ("/vt" if mic == "team" else "/va"),
                                  ME_B + lin2ulaw(pcm), qos=0)
            if info.rc == 0:
                vstat["sent"] += 1
            else:
                vstat["err"] = "publish failed rc=%s (not connected to the broker?)" % info.rc
        except Exception:
            vstat["err"] = traceback.format_exc().strip().splitlines()[-1][-120:]
        if zero_run >= 133:  # ~8 s of pure digital silence while talking: Android has probably muted this recorder
            log("mic silent for 8 s, building a new recorder")  # (what pressing the button off and on again used to fix)
            vstat["rebuilt"] = vstat.get("rebuilt", 0) + 1
            try:
                rec.stop()
                rec.release()
            except Exception:
                pass
            rec, zero_run = None, 0
    if rec is not None:
        try:
            rec.stop()
            rec.release()
        except Exception:
            pass


def playback_loop():
    AudioTrack = autoclass("android.media.AudioTrack")
    track = None
    while alive:
        chunks = []
        with vlock:
            for sid in list(jit):
                q = jit[sid]
                if time.time() - seen.get(sid, 0) > 5 and not q:  # speaker went quiet: forget them
                    del jit[sid]
                    playing.discard(sid)
                    continue
                if sid not in playing:
                    if len(q) < 2:  # wait for a small cushion before starting a burst (smooths network jitter)
                        if q and time.time() - seen.get(sid, 0) > 0.5:
                            q.clear()  # a lone leftover packet of a finished burst: drop it, don't replay it later
                        continue
                    playing.add(sid)
                if q:
                    chunks.append(q.popleft())
                else:
                    playing.discard(sid)
        if not chunks:
            time.sleep(0.01)
            continue
        n = min(len(c) for c in chunks)
        mixed = chunks[0][:n]
        for c in chunks[1:]:
            mixed = mix(mixed, c[:n])  # several people talking at once: sum them
        mixed = amp(mixed, ctl["vgain"])
        try:
            if track is None:
                size = max(AudioTrack.getMinBufferSize(RATE, 4, 2), CHUNK_BYTES * 3)
                track = AudioTrack(3, RATE, 4, 2, size, 1)  # STREAM_MUSIC, mono, 16-bit, MODE_STREAM
                track.play()
            elif track.getPlayState() != 3:  # 3 = PLAYSTATE_PLAYING: Android paused it (audio focus, headset...)
                track.play()
            wrote = track.write(bytearray(mixed), 0, len(mixed))  # blocks until buffered: this paces playback
            if wrote is not None and wrote < 0:  # Java reports a dead track (e.g. audio route changed) as a negative number
                raise RuntimeError("AudioTrack.write returned %s" % wrote)
        except Exception:
            log("playback failed", traceback.format_exc())
            try:
                track.release()
            except Exception:
                pass
            track = None
            time.sleep(0.2)
    if track is not None:
        try:
            track.stop()
            track.release()
        except Exception:
            pass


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


def static_diagnostics():
    """Facts the app shows on screen so a silent mic / missing music can be traced without logcat."""
    vstat["sdk"] = SDK
    try:
        vstat["perm"] = svc.checkSelfPermission("android.permission.RECORD_AUDIO") == 0  # mic permission as THIS process sees it
    except Exception:
        vstat["perm"] = "?"
    try:
        vstat["tgt"] = int(svc.getApplicationInfo().targetSdkVersion)
    except Exception:
        pass
    try:  # foregroundServiceType the manifest gives this service: 0 = the manifest patch did not apply; 128 = microphone, 2 = mediaPlayback
        CN = autoclass("android.content.ComponentName")
        info = svc.getPackageManager().getServiceInfo(CN(svc.getPackageName(), svc.getClass().getName()), 0)
        vstat["fgs"] = int(info.getForegroundServiceType())
    except Exception:
        vstat["fgs"] = "?"
    log("diagnostics", {k: vstat.get(k) for k in ("sdk", "tgt", "perm", "fgs")})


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
    c.reconnect_delay_set(min_delay=1, max_delay=4)  # paho's default backs off up to 2 minutes of silence
    c.connect_async(BROKER, 1883, keepalive=20)
    c.loop_start()
    global client, alive, cur  # cur is assigned further down: without 'global' it is a local and `key != cur` raises UnboundLocalError, which killed the whole service loop the moment a game started
    client = c
    threading.Thread(target=guarded(capture_loop), daemon=True).start()
    threading.Thread(target=guarded(playback_loop), daemon=True).start()
    try:  # keep Wi-Fi awake with the screen off, or the voice packets stop arriving
        wm = svc.getApplicationContext().getSystemService(Context.WIFI_SERVICE)
        wfl = wm.createWifiLock(4 if SDK >= 29 else 3, "tag:voice")  # LOW_LATENCY / FULL_HIGH_PERF
        wfl.acquire()
    except Exception:
        log("no wifi lock", traceback.format_exc())

    static_diagnostics()
    last = None
    seen_play = False
    idle_since = time.time()  # last time anything happened, to give up if the app vanished while in the lobby
    idle_state = None
    last_vol = None
    got_state = False
    preloading = False
    stun_until, was_stunned = None, False  # killer's stun cue: the stun end time last seen, and whether it was running
    while True:
        time.sleep(0.25)  # was 1 s: the song can start up to a second late with a 1 s poll
        try:
            vstat["mqtt"] = "connected" if c.is_connected() else "NOT connected"
            S = st["S"]
            vstat["game"] = ("no state yet" if not S else
                             "%s%s" % (S.get("phase", "?"), "" if S.get("players", {}).get(ME) else ", me NOT in room"))
            vstat["ctl"] = ctl["mic"]
            vstat["song"] = ("none" if mp is None else ("fallback" if isinstance(mp, MediaPlayerSong) else "stream"))
            write_vstat()
            if not S:
                continue
            if not got_state:
                got_state = True
                log("first game state received")
            if S["phase"] == "play":
                seen_play = True
            elif seen_play:  # the round ended: stay connected for the next one, but forget this one
                win = "Killer wins" if S.get("last") == "killer" else "Survivors win"
                stop_audio()
                release_ready()
                tried.clear()
                with vlock:
                    jit.clear()
                    playing.clear()
                seen_play = preloading = was_stunned = False
                stun_until = last_vol = None
                last = "lobby"  # keeps "game over" in the notification until the next round
                idle_since = time.time()
                notify("TAG - game over", win)
            me = S["players"].get(ME)
            if S["phase"] != "play" or not me:
                read_ctl()
                if S is not idle_state:
                    idle_state, idle_since = S, time.time()
                    if last is None:
                        notify("TAG - in the room", "Voice connected, waiting for the round")
                        last = "lobby"
                if time.time() - idle_since > LOBBY_TIMEOUT:
                    break
                continue
            h = ms() + ctl.get("off", OFF)
            killer = me["role"] == "killer"
            if killer:  # sound + vibration when a stun starts and when it wears off
                until = (S.get("stun") or {}).get("until", 0)
                now_stunned = h < until
                if stun_until is None:  # first look at the game: don't announce a stun that was already running
                    pass
                elif until != stun_until and now_stunned:  # a new stun (a second one while stunned also re-announces)
                    stun_cue("start")
                elif was_stunned and not now_stunned:
                    stun_cue("end")
                stun_until, was_stunned = until, now_stunned
            title = "TAG - " + ("you are the KILLER" if killer else "Survivor")
            text = status_of(S, me, h)
            timed = S.get("len", 15) != 0 or bool(S.get("lm_cut"))  # an infinite match only gets a countdown once the last-survivor timer cuts it short
            if (title, text, S["end"] if timed else 0) != last:  # the countdown ticks by itself; only repost when the status or the end time changes
                last = (title, text, S["end"] if timed else 0)
                notify(title, text, S["end"] - ctl.get("off", OFF) if timed else None)

            # get the songs ready while the countdown runs: this round's songs first (killer theme only for the
            # killer), then the head of every other song in the tracks folder too
            if not preloading:
                preloading = True
                order = [p for p in (track_path(k, S) for k in (("killer", "lastman") if killer else ("lastman",))) if p]

                def preload_all(paths):
                    for p in paths:
                        preload(p)  # one after another: keeps the phone responsive during the countdown
                threading.Thread(target=preload_all, args=(order,), daemon=True).start()

            read_ctl()  # song on/off + volume sliders (also read by the mic thread, but never depend on it)
            key = "lastman" if (S.get("lm") and h >= S["lm_at"]) else ("killer" if killer and h >= S["rel"] else None)
            if not ctl["song"]:
                key = None  # this player switched the song off
            vol = (QUIET_VOL if S["end"] - h < QUIET_LAST else 1.0) * ctl["song_vol"]
            if key != cur:
                stop_audio()
                if key:
                    path = track_path(key, S)
                    if path and os.path.isfile(path):
                        play(key, path, vol)
                    else:
                        log("track missing for", key, path)
                        set_music_status("failed", "missing track file: %s" % path)
                        cur = key
            elif mp is not None:
                watchdog(track_path(key, S), vol)
                if mp is not None and vol != last_vol:
                    last_vol = vol
                    try:
                        mp.set_volume(vol)
                    except Exception:
                        pass
        except Exception:
            err = traceback.format_exc()
            log("main loop error (continuing)", err)
            vstat["err"] = ("loop: " + err.strip().splitlines()[-1])[-120:]
            time.sleep(1)

    alive = False
    c.loop_stop()
    stop_audio()
    release_ready()
    try:
        svc.stopForeground(True)
        svc.stopSelf()
    except Exception:
        pass


try:
    main()
except Exception:
    log(traceback.format_exc())
