"""Streaming song player for TAG (Android). One plain audio file, no chunks.

Opening a file with MediaPlayer.prepare() can take a long time for a long song, and Kivy's SoundLoader can only do
that. This player never loads the song: it opens the file with MediaExtractor + MediaCodec and decodes it a
little at a time, always about AHEAD_BLOCKS buffers (a couple of seconds) in front of the speaker, and writes
the audio into one AudioTrack. A 10 minute song starts as fast as a 10 second one, and only ~2 s of it is ever in RAM.

  prepare()  open the file and decode the first couple of seconds (call it early, in a thread)
  start(vol) start playing: instant after prepare()
  looping    at the end of the file the decoder is flushed and rewound, and keeps going (loop=True)
  loop=False plays once, then .done becomes True
  release()  stop and free everything
"""
import queue
import threading
import time
import traceback
from array import array

BUFFER_SEC = 0.5      # AudioTrack's own buffer
PREFILL_SEC = 0.2     # audio written into the AudioTrack before its play() is called
AHEAD_BLOCKS = 96     # decoded buffers kept ready (~26-46 ms each: a couple of seconds)
PREPARE_TIMEOUT = 15  # s to wait for the first decoded audio

_log = print


def set_logger(fn):
    global _log
    _log = fn


# ---------------------------------------------------------------- decoding (Android MediaExtractor + MediaCodec)
def _jbytes(raw, n):
    """pyjnius hands Java byte[] back as bytes or as a list of signed ints, depending on version."""
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw[:n])
    return array("b", list(raw)[:n]).tobytes()


class MediaCodecSource:
    """Decodes one audio file, one codec output buffer per read(). Attributes rate / ch are valid after the first
    read(). read() returns PCM bytes (16-bit little-endian, interleaved), or None when a non-looping file is over."""

    def __init__(self, path, loop=True):
        self.path, self.loop = path, loop
        self.rate = self.ch = None
        self.ex = self.codec = self.info = self.heap = None
        self.heap_n = 0
        self.sent_eos = self.finished = False

    def open(self):
        from jnius import autoclass
        MediaExtractor = autoclass("android.media.MediaExtractor")
        MediaCodec = autoclass("android.media.MediaCodec")
        self._ByteBuffer = autoclass("java.nio.ByteBuffer")
        self.info = autoclass("android.media.MediaCodec$BufferInfo")()
        ex = self.ex = MediaExtractor()
        ex.setDataSource(self.path)
        fmt = None
        for t in range(ex.getTrackCount()):
            f = ex.getTrackFormat(t)
            if (f.getString("mime") or "").startswith("audio/"):
                ex.selectTrack(t)
                fmt = f
                break
        if fmt is None:
            raise RuntimeError("no audio track in " + self.path)
        self.rate, self.ch = fmt.getInteger("sample-rate"), fmt.getInteger("channel-count")
        self.codec = MediaCodec.createDecoderByType(fmt.getString("mime"))
        self.codec.configure(fmt, None, None, 0)
        self.codec.start()

    def read(self):
        if self.finished:
            return None
        codec, ex, info = self.codec, self.ex, self.info
        idle = 0
        while True:
            if not self.sent_eos:
                ii = codec.dequeueInputBuffer(10000)
                if ii >= 0:
                    n = ex.readSampleData(codec.getInputBuffer(ii), 0)
                    if n < 0:
                        codec.queueInputBuffer(ii, 0, 0, 0, 4)  # 4 = BUFFER_FLAG_END_OF_STREAM
                        self.sent_eos = True
                    else:
                        codec.queueInputBuffer(ii, 0, n, ex.getSampleTime(), 0)
                        ex.advance()
            oi = codec.dequeueOutputBuffer(info, 10000)
            if oi >= 0:
                idle = 0
                data = b""
                if info.size > 0:
                    ob = codec.getOutputBuffer(oi)
                    ob.position(info.offset)
                    ob.limit(info.offset + info.size)
                    if self.heap is None or self.heap_n < info.size:
                        self.heap_n = max(info.size, 16384)
                        self.heap = self._ByteBuffer.allocate(self.heap_n)
                    self.heap.clear()
                    self.heap.put(ob)
                    data = _jbytes(self.heap.array(), info.size)
                codec.releaseOutputBuffer(oi, False)
                if info.flags & 4:  # the decoder has delivered everything up to the end of the file
                    if self.loop:
                        codec.flush()
                        ex.seekTo(0, 2)  # SEEK_TO_CLOSEST_SYNC
                        self.sent_eos = False
                    else:
                        self.finished = True
                if data:
                    return data
                if self.finished:
                    return None
            elif oi == -2:  # INFO_OUTPUT_FORMAT_CHANGED: the real output rate / channels
                of = codec.getOutputFormat()
                self.rate, self.ch = of.getInteger("sample-rate"), of.getInteger("channel-count")
            else:
                idle += 1
                if self.sent_eos and idle > 300:  # ~3 s of nothing after EOS: give up
                    raise RuntimeError("decoder stalled on " + self.path)

    def close(self):
        for obj, fns in ((self.codec, ("stop", "release")), (self.ex, ("release",))):
            if obj is not None:
                for fn in fns:
                    try:
                        getattr(obj, fn)()
                    except Exception:
                        pass
        self.codec = self.ex = None


# ---------------------------------------------------------------- playback
class StreamSong:
    """One song streaming from its file. API: prepare() / start(vol) / set_volume(vol) / progress() / release()."""

    def __init__(self, path, loop=True, source_factory=None, track_factory=None):
        self.path, self.loop = path, loop
        self._source_factory = source_factory or MediaCodecSource
        self._track_factory = track_factory or self._android_track
        self.src = None
        self.q = queue.Queue(maxsize=AHEAD_BLOCKS)
        self.rate = self.ch = None
        self.vol = 1.0
        self.track = None
        self.stop_flag = False
        self.failed = False
        self.error = ""
        self.done = False
        self._first = threading.Event()
        self._dec_thread = self._feed_thread = None

    # ---- decoder thread: keeps the queue full, so decoding happens while the song plays
    def _put(self, item):
        while not self.stop_flag:
            try:
                self.q.put(item, timeout=0.1)
                return True
            except queue.Full:
                pass
        return False

    def _decode_loop(self):
        try:
            first = True
            while not self.stop_flag:
                blk = self.src.read()
                if first:
                    first = False
                    self.rate, self.ch = self.src.rate, self.src.ch
                    self._first.set()
                if blk is None:
                    self._put(None)  # end of a non-looping song
                    return
                if not self._put(blk):
                    return
        except Exception:
            if not self.stop_flag:
                self.failed = True
                self.error = traceback.format_exc()
                _log("decoder crashed", self.path, self.error)
        finally:
            self._first.set()

    def prepare(self):
        """Open the file and wait until the first audio is decoded. Raises if that doesn't work. Idempotent."""
        if self._dec_thread is not None:
            return
        self.src = self._source_factory(self.path, self.loop)
        self.src.open()
        self._dec_thread = threading.Thread(target=self._decode_loop, daemon=True)
        self._dec_thread.start()
        if not self._first.wait(PREPARE_TIMEOUT):
            self.release()
            raise RuntimeError("no audio decoded after %ds: %s" % (PREPARE_TIMEOUT, self.path))
        if self.failed or self.rate is None:
            err = self.error.strip().splitlines()[-1] if self.error else "decoder failed"
            self.release()
            raise RuntimeError(err)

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
        self.prepare()  # no-op when it was prepared ahead of time
        self.vol = vol
        self.track = self._track_factory(self.rate, self.ch)
        self._apply_volume()
        self._feed_thread = threading.Thread(target=self._feed_loop, daemon=True)
        self._feed_thread.start()

    def set_volume(self, vol):
        self.vol = vol
        self._apply_volume()

    def progress(self):
        """Frames the speaker has played so far (0 = nothing is coming out)."""
        try:
            return int(self.track.getPlaybackHeadPosition())
        except Exception:
            return 1  # can't tell: assume it plays

    def _feed_loop(self):
        t = self.track
        prefill = int(self.rate * self.ch * 2 * PREFILL_SEC)
        written, started = 0, False
        try:
            while not self.stop_flag:
                try:
                    blk = self.q.get(timeout=0.1)
                except queue.Empty:
                    if self.failed:
                        _log("decoder failed, stopping", self.path)
                        return
                    continue
                if blk is None:  # a non-looping song is over: let the buffered tail play out
                    if not started:
                        t.play()
                    end_t = time.time() + BUFFER_SEC + 0.15
                    while time.time() < end_t and not self.stop_flag:
                        time.sleep(0.05)
                    self.done = True
                    return
                pos, total = 0, len(blk)
                while pos < total and not self.stop_flag:
                    n = t.write(bytearray(blk[pos:]), 0, total - pos)
                    if n is None or n < 0:
                        _log("AudioTrack write failed", n)
                        self.failed = True
                        self.error = "AudioTrack write failed (%s)" % n
                        return
                    pos += n if n > 0 else total - pos
                written += total
                if not started and written >= prefill:  # enough is buffered: start the speaker
                    started = True
                    t.play()
        except Exception:
            self.failed = True
            self.error = traceback.format_exc()
            _log("feeder crashed", self.error)

    def release(self):
        self.stop_flag = True
        try:  # unblock a decoder thread that is waiting on a full queue
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        t = self.track
        if t is not None:  # unblock a feeder that is waiting inside write()
            for fn in ("pause", "flush"):
                try:
                    getattr(t, fn)()
                except Exception:
                    pass
        for th in (self._feed_thread, self._dec_thread):
            if th is not None and th is not threading.current_thread():
                th.join(2.0)
        self.track = None
        if t is not None:
            for fn in ("stop", "release"):
                try:
                    getattr(t, fn)()
                except Exception:
                    pass
        if self.src is not None:
            self.src.close()
            self.src = None
