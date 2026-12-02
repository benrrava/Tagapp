"""TAG background service (python-for-android foreground service).

Keeps the game alive while the screen is locked:
  * plays the killer / last-man song (Android MediaPlayer, so it doesn't depend on the Kivy clock)
  * shows a live countdown + your status in the notification (readable on the lock screen)
It listens to the same MQTT room state as the app and stops itself when the game ends.
"""
import collections, json, os, threading, time, traceback
from array import array
from math import ceil
import paho.mqtt.client as mqtt
from jnius import autoclass

BROKER, PFX = "broker.hivemq.com", "dbdtag/"
CHANNEL = "tag_game"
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
MediaPlayer = autoclass("android.media.MediaPlayer")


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
mp = None  # the Song playing now
cur = None
ready, tried = {}, set()  # path -> prepared (not started) Song; paths already queued for preparing
ready_lock = threading.Lock()


class Song:
    """One song: either a single file (looped by MediaPlayer), or, if a folder "<song>.chunks" sits next to
    it (made by chunker.sh), a series of short chunks played back to back with MediaPlayer.setNextMediaPlayer.
    Opening a short chunk is fast no matter how long the song is, so the song starts almost instantly."""

    def __init__(self, path):
        d = os.path.splitext(path)[0] + ".chunks"
        files = sorted(os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith(AUDIO_EXTS)) \
            if os.path.isdir(d) else []
        self.files = files if len(files) > 1 else [files[0] if files else path]
        self.chunked = len(self.files) > 1
        self.i = 0  # which chunk is in self.cur
        self.cur = self.nxt = None
        self.vol = 1.0
        self.lock = threading.Lock()
        self.linking = False
        self.idle_since = None

    def _make(self, i):
        p = MediaPlayer()
        p.setDataSource(self.files[i])
        p.setLooping(not self.chunked)  # single file: loop it; chunks must finish so the next one takes over
        p.setWakeMode(svc, 1)  # PARTIAL_WAKE_LOCK: keep playing with the screen off
        p.prepare()
        p.setVolume(self.vol, self.vol)
        return p

    def open(self):
        """Open the first chunk (what start() needs)."""
        with self.lock:
            if self.cur is None:
                self.cur = self._make(0)

    def link_next(self):
        """Open the chunk after the current one and tell the framework to switch to it seamlessly."""
        with self.lock:
            if not self.chunked or self.cur is None or self.nxt is not None or self.linking:
                return
            self.linking = True
            i = self.i
        p = None
        try:
            p = self._make((i + 1) % len(self.files))  # the slow part, done outside the lock
            with self.lock:
                if self.nxt is None and self.i == i and self.cur is not None:
                    self.cur.setNextMediaPlayer(p)
                    self.nxt, p = p, None
        except Exception:
            log("could not link next chunk", traceback.format_exc())
        finally:
            self.linking = False
            if p is not None:
                try:
                    p.release()
                except Exception:
                    pass

    def prepare(self):
        self.open()
        self.link_next()

    def start(self, vol):
        self.open()
        self.set_volume(vol)
        self.cur.start()
        self.idle_since = None

    def set_volume(self, vol):
        self.vol = vol
        with self.lock:
            players = [self.cur, self.nxt]
        for p in players:
            if p is not None:
                p.setVolume(vol, vol)

    def _advance(self):
        with self.lock:
            old, self.cur, self.nxt = self.cur, self.nxt, None
            self.i = (self.i + 1) % len(self.files)
        self.idle_since = None
        try:
            old.release()
        except Exception:
            pass

    def tick(self):
        """Call a few times a second. When a chunk has ended and the next one took over, line up the next-next."""
        if not self.chunked:
            return
        with self.lock:
            cur, nxt = self.cur, self.nxt
        if cur is None:
            return
        try:
            if nxt is None:
                if cur.isPlaying():
                    self.idle_since = None
                    threading.Thread(target=self.link_next, daemon=True).start()
                    return
                now = time.time()
                if self.idle_since is None:
                    self.idle_since = now
                elif now - self.idle_since > 1.0 and not self.linking:  # chunk ended with nothing lined up
                    i = (self.i + 1) % len(self.files)
                    p = self._make(i)
                    p.start()
                    with self.lock:
                        old, self.cur, self.nxt, self.i = self.cur, p, None, i
                    self.idle_since = None
                    try:
                        old.release()
                    except Exception:
                        pass
                    threading.Thread(target=self.link_next, daemon=True).start()
                return
            if cur.isPlaying():
                self.idle_since = None
            elif nxt.isPlaying():  # seamless handover happened
                self._advance()
                threading.Thread(target=self.link_next, daemon=True).start()
            else:  # nothing playing: handover didn't happen, start the next chunk by hand (small gap)
                now = time.time()
                if self.idle_since is None:
                    self.idle_since = now
                elif now - self.idle_since > 0.5:
                    nxt.start()
                    self._advance()
                    threading.Thread(target=self.link_next, daemon=True).start()
        except Exception:
            log("chunk tick failed", traceback.format_exc())

    def release(self):
        with self.lock:
            players, self.cur, self.nxt = [self.cur, self.nxt], None, None
        for p in players:
            if p is not None:
                try:
                    p.stop()
                except Exception:
                    pass
                try:
                    p.release()
                except Exception:
                    pass


def preload(path):
    """Prepare a song in the background so starting it later is just a start() call."""
    with ready_lock:
        if not path or path in tried or not os.path.isfile(path):
            return
        tried.add(path)
    try:
        sg = Song(path)
        sg.prepare()
        with ready_lock:
            ready[path] = sg
        log("prepared", os.path.basename(path), "(%d chunks)" % len(sg.files) if sg.chunked else "")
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


def play(key, path, vol):
    global mp, cur
    stop_audio()
    try:
        with ready_lock:
            mp = ready.pop(path, None)
        if mp is None:  # not prepared yet: do it now (this is the slow path)
            log("not preloaded, preparing", os.path.basename(path))
            mp = Song(path)
        mp.start(vol)
        cur = key
        log("started", key)
    except Exception:
        log("could not play", path, traceback.format_exc())
        stop_audio()
        cur = key  # remember the key so we don't retry every second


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
        name = KILLER_TRACK
        if not name:
            files = audio_files()  # any song can be a killer theme
            name = files[0] if files else ""
    return os.path.join(TRACKS, name) if name else None


# ---------- game state (same MQTT room as the app) ----------
st = {"S": None}


def on_connect(c, u, f, rc, p):
    # state (retained, arrives immediately) + the two voice channels: /va = everyone, /vt = survivors only
    c.subscribe([(PFX + CODE + "/state", 1), (PFX + CODE + "/va", 0), (PFX + CODE + "/vt", 0)])


def on_message(c, u, msg):
    try:
        if msg.topic.endswith("/state"):
            st["S"] = json.loads(msg.payload)
        elif msg.topic.endswith("/va") or msg.topic.endswith("/vt"):
            voice_in(msg.topic[-2:], msg.payload)
    except Exception:
        log(traceback.format_exc())


# ---------- voice chat ----------
# 8 kHz 16-bit mono, sent as 100 ms packets compressed to 8-bit mu-law (~8 KB/s while talking).
# Push-to-talk: packets are only sent while the Talk button is held. QoS 0 for low latency.
RATE, CHUNK_BYTES = 8000, 1600
ctl = {"mic": "off", "hear": True}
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
            _ctl_mtime[0] = m
            with open(CTL) as f:
                d = json.load(f)
            ctl["mic"], ctl["hear"] = d.get("mic", "off"), bool(d.get("hear", True))
    except Exception:
        pass


def my_state():
    S = st["S"]
    me = S["players"].get(ME) if S else None
    return S, me


def voice_in(kind, data):
    """A voice packet arrived: 3 bytes sender id + mu-law audio. Queue it for the playback thread."""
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
        while len(q) > 6:  # cap the delay at ~600 ms: drop the oldest audio instead of lagging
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


def capture_loop():
    AudioRecord = autoclass("android.media.AudioRecord")
    rec = None
    last_on, logged = 0.0, False
    while alive:
        read_ctl()
        S, me = my_state()
        mic = ctl["mic"]
        on = bool(me) and S["phase"] == "play" and mic in ("all", "team") and (mic == "all" or me["role"] == "surv")
        if on:
            last_on = time.time()
        else:
            if rec is None:
                time.sleep(0.1)  # idle: poll the Talk button state ten times a second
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
                size = max(AudioRecord.getMinBufferSize(RATE, 16, 2), CHUNK_BYTES * 4)
                rec = AudioRecord(7, RATE, 16, 2, size)  # 7 = VOICE_COMMUNICATION (echo/noise processing)
                rec.startRecording()
                logged = False
            except Exception:
                log("mic failed", traceback.format_exc())
                rec = None
                time.sleep(2)
                continue
        pcm = mic_read(rec)
        if not pcm:
            time.sleep(0.05)
            continue
        if not logged:  # one-off sanity check in logcat: peak 0 means the mic is silent/blocked
            logged = True
            a = array("h")
            a.frombytes(pcm[: len(pcm) // 2 * 2])
            log("mic ok, first chunk peak =", max((abs(v) for v in a), default=0))
        pcm = pcm  # push-to-talk: everything is sent while the Talk button is held
        try:
            client.publish(PFX + CODE + ("/vt" if mic == "team" else "/va"),
                           ME_B + lin2ulaw(pcm), qos=0)
        except Exception:
            pass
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
                        continue
                    playing.add(sid)
                if q:
                    chunks.append(q.popleft())
                else:
                    playing.discard(sid)
        if not chunks:
            time.sleep(0.03)
            continue
        n = min(len(c) for c in chunks)
        mixed = chunks[0][:n]
        for c in chunks[1:]:
            mixed = mix(mixed, c[:n])  # several people talking at once: sum them
        try:
            if track is None:
                size = max(AudioTrack.getMinBufferSize(RATE, 4, 2), CHUNK_BYTES * 3)
                track = AudioTrack(3, RATE, 4, 2, size, 1)  # STREAM_MUSIC, mono, 16-bit, MODE_STREAM
                track.play()
            track.write(bytearray(mixed), 0, len(mixed))  # blocks until buffered: this paces playback
        except Exception:
            log("playback failed", traceback.format_exc())
            track = None
            time.sleep(1)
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
    global client, alive
    client = c
    threading.Thread(target=capture_loop, daemon=True).start()
    threading.Thread(target=playback_loop, daemon=True).start()

    last = None
    seen_play = False
    last_vol = None
    got_state = False
    while True:
        time.sleep(0.25)  # was 1 s: the song can start up to a second late with a 1 s poll
        S = st["S"]
        if not S:
            continue
        if not got_state:
            got_state = True
            log("first game state received")
        if S["phase"] == "play":
            seen_play = True
        elif seen_play:  # the round ended: the room is back on the lobby screen
            win = "Killer wins" if S.get("last") == "killer" else "Survivors win"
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

        # get the songs ready while the countdown runs (killer theme only for the killer)
        for k in (("killer", "lastman") if killer else ("lastman",)):
            tp = track_path(k, S)
            if tp and tp not in tried:
                threading.Thread(target=preload, args=(tp,), daemon=True).start()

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
            mp.tick()  # chunked songs: keep the next chunk lined up
            if vol != last_vol:
                last_vol = vol
                try:
                    mp.set_volume(vol)
                except Exception:
                    pass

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
