"""Gapless chunk player for TAG (Android).

Why this exists: MediaPlayer.setNextMediaPlayer hands over between separate mp3 players, and every mp3
chunk carries encoder padding, so each chunk boundary stalled or clicked. Here the chunks are decoded to raw
16-bit PCM in RAM and written, back to back, into ONE AudioTrack stream. The audio hardware never sees a
boundary, so there is nothing to stall on.

RAM policy:
  * HEADS: the first chunk (~10 s) of EVERY song is decoded into RAM up front (preload_head) and kept for the
    whole service lifetime, so any song starts instantly and a looping song wraps with no gap.
  * While a song plays, the next AHEAD_SEC (20 s) of chunks are decoded in the background and kept in RAM.
    Chunks already played are dropped again (except the head), so RAM use stays small.

Layout it expects (made by chunker.sh):  tracks/<song>.mp3  +  tracks/<song>.chunks/000.mp3, 001.mp3, ...
A song without a .chunks folder is decoded whole and looped.
"""
import os, threading, time, traceback
from array import array

AUDIO_EXTS = (".ogg", ".mp3", ".wav", ".m4a", ".aac", ".flac", ".opus", ".3gp", ".mid", ".midi")
AHEAD_SEC = 20          # keep this much audio decoded in RAM beyond the chunk that is playing
MP3_DELAY = 1105        # LAME encoder delay + decoder delay (samples), used only if the codec didn't trim it
WRITE_SEC = 0.1         # AudioTrack is fed in slices of this length (keeps stop / volume responsive)
BUFFER_SEC = 0.5        # AudioTrack's own buffer

HEADS = {}              # chunk-0 path -> Pcm. Lives for the whole service lifetime.
HEADS_LOCK = threading.Lock()

_log = print


def set_logger(fn):
    global _log
    _log = fn


class Pcm:
    """Decoded audio: 16-bit little-endian interleaved samples."""
    __slots__ = ("rate", "ch", "data")

    def __init__(self, rate, ch, data):
        self.rate, self.ch, self.data = rate, ch, data

    @property
    def frames(self):
        return len(self.data) // (self.ch * 2)

    @property
    def seconds(self):
        return self.frames / float(self.rate)


def chunk_list(path):
    """Chunk files of a song in play order, or [path] if it has no (or only one) chunk."""
    d = os.path.splitext(path)[0] + ".chunks"
    files = sorted(os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith(AUDIO_EXTS)) \
        if os.path.isdir(d) else []
    return files if len(files) > 1 else [files[0] if files else path]


# ---------------------------------------------------------------- decoding (Android MediaCodec)
def _jbytes(raw, n):
    """pyjnius hands Java byte[] back as bytes or as a list of signed ints, depending on version."""
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw[:n])
    return array("b", list(raw)[:n]).tobytes()


def decode_file(path):
    """Decode a whole audio file to Pcm with MediaExtractor + MediaCodec (blocking, a fraction of a second
    for a 10 s chunk). Raises on failure."""
    from jnius import autoclass
    MediaExtractor = autoclass("android.media.MediaExtractor")
    MediaCodec = autoclass("android.media.MediaCodec")
    BufferInfo = autoclass("android.media.MediaCodec$BufferInfo")
    ByteBuffer = autoclass("java.nio.ByteBuffer")

    ex = MediaExtractor()
    codec = None
    try:
        ex.setDataSource(path)
        fmt = None
        for t in range(ex.getTrackCount()):
            f = ex.getTrackFormat(t)
            if (f.getString("mime") or "").startswith("audio/"):
                ex.selectTrack(t)
                fmt = f
                break
        if fmt is None:
            raise RuntimeError("no audio track in " + path)
        rate, ch = fmt.getInteger("sample-rate"), fmt.getInteger("channel-count")
        codec = MediaCodec.createDecoderByType(fmt.getString("mime"))
        codec.configure(fmt, None, None, 0)  # same format object -> the codec can trim encoder delay/padding
        codec.start()
        info = BufferInfo()
        out = bytearray()
        heap, heap_n = None, 0
        sent_eos = done = False
        idle = 0
        while not done:
            if not sent_eos:
                ii = codec.dequeueInputBuffer(10000)
                if ii >= 0:
                    n = ex.readSampleData(codec.getInputBuffer(ii), 0)
                    if n < 0:
                        codec.queueInputBuffer(ii, 0, 0, 0, 4)  # 4 = BUFFER_FLAG_END_OF_STREAM
                        sent_eos = True
                    else:
                        codec.queueInputBuffer(ii, 0, n, ex.getSampleTime(), 0)
                        ex.advance()
            oi = codec.dequeueOutputBuffer(info, 10000)
            if oi >= 0:
                idle = 0
                if info.size > 0:
                    ob = codec.getOutputBuffer(oi)
                    ob.position(info.offset)
                    ob.limit(info.offset + info.size)
                    if heap is None or heap_n < info.size:
                        heap_n = max(info.size, 16384)
                        heap = ByteBuffer.allocate(heap_n)
                    heap.clear()
                    heap.put(ob)
                    out += _jbytes(heap.array(), info.size)
                codec.releaseOutputBuffer(oi, False)
                if info.flags & 4:
                    done = True
            elif oi == -2:  # INFO_OUTPUT_FORMAT_CHANGED: the real output rate / channels
                of = codec.getOutputFormat()
                rate, ch = of.getInteger("sample-rate"), of.getInteger("channel-count")
            else:
                idle += 1
                if sent_eos and idle > 300:  # ~3 s with nothing coming out after EOS: give up
                    raise RuntimeError("decoder stalled on " + path)
        return Pcm(rate, ch, bytes(out))
    finally:
        if codec is not None:
            try:
                codec.stop()
                codec.release()
            except Exception:
                pass
        try:
            ex.release()
        except Exception:
            pass


def trim_to_nominal(pcm):
    """Chunks are cut by chunker.sh to exact whole seconds, so a NON-last chunk must decode to exactly
    N * rate frames. Whatever the device's decoder left in beyond that is mp3 encoder delay (front) and/or
    padding (back). LAME padding is always < 1152 frames and the delay is MP3_DELAY, so:
      extra == 0           the codec trimmed both: nothing to do
      extra >= MP3_DELAY   delay is still in the front: drop MP3_DELAY frames, then cut to nominal
      0 < extra < DELAY    only padding is left at the back: just cut to nominal
    Returns (pcm, flags) where flags = (delay_left_in, padding_left_in) tells trim_last what this decoder does."""
    fb = pcm.ch * 2
    want = max(1, int(round(pcm.frames / float(pcm.rate)))) * pcm.rate
    extra = pcm.frames - want
    if extra <= 0:
        return pcm, (False, False)
    skip = MP3_DELAY if extra >= MP3_DELAY else 0
    return Pcm(pcm.rate, pcm.ch, pcm.data[skip * fb: (skip + want) * fb]), (skip > 0, True)


def trim_last(pcm, flags):
    """The last chunk has no nominal length, so apply what the other chunks showed this decoder does: drop the
    leading delay if it is left in, and shave the trailing encoder padding (digital silence, at most two mp3
    frames) if that is left in, so the song loops without a hiccup."""
    delay_in, pad_in = flags
    if not (delay_in or pad_in):
        return pcm
    fb = pcm.ch * 2
    data = pcm.data[min(MP3_DELAY, pcm.frames) * fb:] if delay_in else pcm.data
    n = len(data) // fb
    z = 0
    while z < 2304 and z < n and not any(data[(n - 1 - z) * fb:(n - z) * fb]):
        z += 1
    return Pcm(pcm.rate, pcm.ch, data[: (n - z) * fb])


def preload_head(path, decoder=None):
    """Decode chunk 0 of a song into HEADS (idempotent). Returns its Pcm."""
    files = chunk_list(path)
    key = files[0]
    with HEADS_LOCK:
        if key in HEADS:
            return HEADS[key]
    dec = decoder or decode_file
    raw = dec(key)
    if len(files) == 1:  # a song without chunks: whole file, looped as is
        pcm, flags = raw, (False, False)
    else:
        pcm, flags = trim_to_nominal(raw)
    with HEADS_LOCK:
        HEADS[key] = pcm
        HEADS[key + "#flags"] = flags
    return pcm


# ---------------------------------------------------------------- playback
class PcmSong:
    """One song playing out of RAM. API: prepare() / start(vol) / set_volume(vol) / tick() / release()."""

    def __init__(self, path, track_factory=None, decoder=None, wake=None, loop=True):
        self.path = path
        self.loop = loop       # False: play the song once and set .done (used by the song preview)
        self.done = False
        self.files = chunk_list(path)
        self.n = len(self.files)
        self.chunked = self.n > 1
        self._decoder = decoder
        self._track_factory = track_factory or self._android_track
        self.vol = 1.0
        self.cond = threading.Condition()
        self.cache = {}        # chunk index -> Pcm (what is in RAM right now)
        self.loading = set()
        self.stop_flag = False
        self.track = None
        self.thread = None
        self.i = 0             # chunk the feeder is on
        self.rate = self.ch = None
        self.untrimmed = (False, False)  # (delay, padding) this device's decoder leaves in the chunks
        self.ahead = 2         # chunks to keep decoded beyond the current one (set from the real chunk length)
        self.failed = False

    # ---- decoding / RAM
    def _dec(self, i):
        if i == 0:
            pcm = preload_head(self.path, self._decoder)
            with HEADS_LOCK:
                self.untrimmed = HEADS.get(self.files[0] + "#flags", (False, False))
            return pcm
        pcm = (self._decoder or decode_file)(self.files[i])
        if i == self.n - 1:
            return trim_last(pcm, self.untrimmed)
        return trim_to_nominal(pcm)[0]

    def _load(self, i):
        """Make chunk i available in self.cache (decode it unless it's there or another thread is on it)."""
        with self.cond:
            if i in self.cache or i in self.loading or self.stop_flag:
                return
            self.loading.add(i)
        pcm = None
        try:
            pcm = self._dec(i)
        except Exception:
            _log("could not decode chunk", i, self.files[i], traceback.format_exc())
        with self.cond:
            self.loading.discard(i)
            if pcm is not None and not self.stop_flag:
                self.cache[i] = pcm
            self.cond.notify_all()

    def prepare(self):
        """Get the first chunk into RAM (what start() needs). Cheap if the head is already preloaded."""
        pcm = self._dec(0)
        with self.cond:
            self.cache[0] = pcm
            self.rate, self.ch = pcm.rate, pcm.ch
            secs = pcm.seconds if self.chunked else 0
            self.ahead = max(1, int(-(-AHEAD_SEC // secs))) if secs else 0  # ceil(20 / chunk length)

    def _get(self, i):
        """Chunk i's PCM, waiting for its decode if needed (None if stopped or it can't be decoded)."""
        tries = 0
        while not self.stop_flag:
            with self.cond:
                p = self.cache.get(i)
                if p is not None:
                    return p
                busy = i in self.loading
            if not busy:
                self._load(i)  # not queued yet (slow phone / first start): decode it right here
                with self.cond:
                    p = self.cache.get(i)
                if p is not None:
                    return p
                tries += 1
                if tries >= 2:
                    return None
            else:
                with self.cond:
                    if i not in self.cache and i in self.loading:
                        self.cond.wait(0.1)
        return None

    def _window(self, i):
        """Keep chunk i and the next AHEAD_SEC in RAM: start decoding the missing ones, drop the played ones."""
        want = [i] + [(i + k) % self.n for k in range(1, self.ahead + 1)]
        if not self.loop:  # no wrap-around: nothing to decode after the last chunk
            want = [j for j in want if j >= i]
        keep = set(want) | {0}
        with self.cond:
            for j in list(self.cache):
                if j not in keep:
                    del self.cache[j]
        if self.chunked:
            for j in want[1:]:
                with self.cond:
                    skip = j in self.cache or j in self.loading
                if not skip:
                    threading.Thread(target=self._load, args=(j,), daemon=True).start()

    # ---- AudioTrack
    def _android_track(self, rate, ch):
        from jnius import autoclass
        AudioTrack = autoclass("android.media.AudioTrack")
        cfg = 4 if ch == 1 else 12  # CHANNEL_OUT_MONO / CHANNEL_OUT_STEREO
        size = max(AudioTrack.getMinBufferSize(rate, cfg, 2), int(rate * ch * 2 * BUFFER_SEC))
        return AudioTrack(3, rate, cfg, 2, size, 1)  # STREAM_MUSIC, 16-bit PCM, MODE_STREAM

    def _apply_volume(self):
        t = self.track
        if t is None:
            return
        try:
            t.setVolume(float(self.vol))
        except Exception:
            try:
                t.setStereoVolume(float(self.vol), float(self.vol))
            except Exception:
                pass

    def start(self, vol):
        if self.rate is None:
            self.prepare()
        self.vol = vol
        self.stop_flag = False
        self.track = self._track_factory(self.rate, self.ch)
        self._apply_volume()
        self.thread = threading.Thread(target=self._run, args=(self.i,), daemon=True)
        self.thread.start()

    def set_volume(self, vol):
        self.vol = vol
        self._apply_volume()

    def _run(self, i):
        t = self.track
        step = max(2, int(self.rate * WRITE_SEC)) * self.ch * 2
        first = True
        try:
            while not self.stop_flag:
                pcm = self._get(i)
                if pcm is None:
                    if not self.stop_flag:
                        _log("chunk", i, "unavailable, stopping", os.path.basename(self.path))
                        self.failed = True
                    return
                self.i = i
                self._window(i)  # next 20 s start decoding NOW, while this chunk plays
                data, pos, total = pcm.data, 0, len(pcm.data)
                while pos < total and not self.stop_flag:
                    end = min(pos + step, total)
                    n = t.write(bytearray(data[pos:end]), 0, end - pos)
                    if n is None or n < 0:
                        _log("AudioTrack write failed", n)
                        self.failed = True
                        return
                    pos += n if n > 0 else end - pos
                    if first:  # first slice is in the buffer: start the hardware, so there's no underrun at the start
                        first = False
                        t.play()
                if not self.loop and i + 1 >= self.n:  # played the last chunk: let the buffered tail drain, then finish
                    end_t = time.time() + BUFFER_SEC + 0.15
                    while time.time() < end_t and not self.stop_flag:
                        time.sleep(0.05)
                    self.done = True
                    return
                i = (i + 1) % self.n
        except Exception:
            self.failed = True
            _log("feeder crashed", traceback.format_exc())

    def tick(self):
        """Called a few times a second by the service. Restarts the feeder if it died (shouldn't happen)."""
        if self.track is None or self.stop_flag or self.done:
            return
        th = self.thread
        if th is not None and not th.is_alive():
            _log("feeder stopped, restarting at chunk", self.i)
            self.failed = False
            try:
                self.track.flush()
            except Exception:
                pass
            self.thread = threading.Thread(target=self._run, args=(self.i,), daemon=True)
            self.thread.start()

    def release(self):
        self.stop_flag = True
        with self.cond:
            self.cond.notify_all()
        t = self.track
        if t is not None:  # unblock a feeder that is waiting inside write()
            for fn in ("pause", "flush"):
                try:
                    getattr(t, fn)()
                except Exception:
                    pass
        th = self.thread
        if th is not None and th is not threading.current_thread():
            th.join(1.0)
        self.track = None
        if t is not None:
            for fn in ("stop", "release"):
                try:
                    getattr(t, fn)()
                except Exception:
                    pass
        with self.cond:
            self.cache.clear()  # the head stays in HEADS, so the next start of this song is still instant
