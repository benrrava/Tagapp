"""wire.py - the compact network format of TAG. Shared by main.py and service/main.py (keep both on the same copy).

Why: every game message used to be a JSON string (~60-100 bytes for a position, ~1 KB for the room state) and every
"to someone" message was delivered to every phone in the room. Now:

  * hot messages (positions, clock sync, join, checks ...) are fixed binary records: 5-20 bytes
  * everything else (the room state, rare messages) is a tagged-binary tree with a built-in key / word dictionary,
    and the room state is also deflated against a preset dictionary when that makes it smaller
  * messages meant for one player travel on that player's own topic (route()), so the others never receive them
  * loss-tolerant, frequent messages go out with QoS 0 (no PUBACK packets) - see qos()

Packet = first byte tells the kind:  0x01 tagged tree | 0x02 deflated tagged tree | 0x10-0x3F hot record | '{' old JSON.
The key / word tables below are part of the protocol: only ever APPEND to them, and bump VERSION when anything about
the format changes (VERSION is part of the MQTT topic prefix, so phones on different versions never hear each other
instead of choking on each other's packets).

API:  encode(obj, state=False) -> bytes     decode(bytes) -> obj | None (None = empty or unreadable, ignore it)
      route(obj) -> "/m" or "/u/<id>"       qos(obj) -> 0 | 1
"""
import json
import struct
import zlib

VERSION = 2
PFX = "dbd%d/" % VERSION  # MQTT topic prefix (short on purpose: it is repeated in every single packet)

# ---------- dictionaries (append only!) ----------
KEYS = (
    "t", "id", "to", "from", "la", "lo", "d", "n", "q", "k", "ok", "g", "v", "why", "tok", "lm", "t0", "th",
    "phase", "players", "cls", "role", "down", "used", "nk", "bot", "stun", "until", "by", "start", "rel", "end",
    "area", "sreq", "len", "relsec", "lmsec", "lmrev", "lm_cut", "lm_at", "trk", "gens", "ngen", "last", "rstats",
    "lm_track", "r", "dur", "kid", "killer", "surv", "ev", "fell", "first", "downs", "saves", "stuns", "revived",
    "pts", "label", "col", "view", "target", "kind", "mode", "dark", "ang", "hits", "path", "state", "size",
    "name", "pos", "lat", "lon", "acc", "at", "a", "b", "c", "x", "y", "i", "s", "m", "h", "e", "u", "w", "p",
)
STRS = (
    "survivor", "stunner", "healer", "tracker", "decoy", "surv", "killer", "lobby", "play", "time", "left",
    "stun", "down", "nocam", "off", "closed", "pong", "ping", "join", "leave", "kpos", "lpos", "tpos", "sping",
    "spos", "chk", "chk_res", "sres", "dsig", "fpos", "watch", "wstat", "tok", "revive", "stun_req", "trk_req",
    "gen", "nk", "trk", "cls", "survivors", "caught", "Player", "player", "Bot1", "Bot2", "bot1", "bot2",
)
_KI = {k: i for i, k in enumerate(KEYS)}
_SI = {s: i for i, s in enumerate(STRS)}
assert len(STRS) <= 64 and len(set(KEYS)) == len(KEYS) and len(set(STRS)) == len(STRS)


# ---------- varints ----------
def _uv(n, out):
    while n > 0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)


def _rv(b, i):
    n = s = 0
    while True:
        x = b[i]
        i += 1
        n |= (x & 0x7F) << s
        if x < 0x80:
            return n, i
        s += 7


def _zz(n):
    return n * 2 if n >= 0 else -n * 2 - 1


def _uz(n):
    return n >> 1 if not n & 1 else -((n + 1) >> 1)


# ---------- tagged tree (any JSON-like value) ----------
# 0x00 None 0x01 False 0x02 True 0x03 int 0x04 float64 0x05 float that is a whole number of millionths
# 0x06 long str 0x07 long list 0x08 dict | 0x10+n short list | 0x20+n short str | 0x40+i known word | 0x80+n small int
def _enc(v, out):
    if v is None:
        out.append(0x00)
    elif v is False:
        out.append(0x01)
    elif v is True:
        out.append(0x02)
    elif isinstance(v, int):
        if 0 <= v < 128:
            out.append(0x80 | v)
        else:
            out.append(0x03)
            _uv(_zz(v), out)
    elif isinstance(v, float):
        k = round(v * 1e6) if v == v and abs(v) < 4e9 else None
        if k is not None and k / 1e6 == v:  # coordinates, distances: 3-5 bytes instead of 9
            out.append(0x05)
            _uv(_zz(k), out)
        else:
            out.append(0x04)
            out += struct.pack("<d", v)
    elif isinstance(v, str):
        i = _SI.get(v)
        if i is not None:
            out.append(0x40 | i)
            return
        b = v.encode("utf-8")
        if len(b) < 32:
            out.append(0x20 | len(b))
        else:
            out.append(0x06)
            _uv(len(b), out)
        out += b
    elif isinstance(v, (list, tuple)):
        if len(v) < 16:
            out.append(0x10 | len(v))
        else:
            out.append(0x07)
            _uv(len(v), out)
        for x in v:
            _enc(x, out)
    elif isinstance(v, dict):
        out.append(0x08)
        _uv(len(v), out)
        for k, x in v.items():
            if not isinstance(k, str):
                k = str(k)  # JSON did the same
            i = _KI.get(k)
            if i is not None:
                _uv(i * 2, out)
            else:
                b = k.encode("utf-8")
                _uv(len(b) * 2 + 1, out)
                out += b
            _enc(x, out)
    else:
        raise TypeError("wire: cannot pack %r" % type(v))


def _dec(b, i):
    t = b[i]
    i += 1
    if t >= 0x80:
        return t & 0x7F, i
    if t >= 0x40:
        return STRS[t & 0x3F], i
    if t >= 0x20:
        n = t & 0x1F
        return bytes(b[i:i + n]).decode("utf-8"), i + n
    if t >= 0x10:
        out = []
        for _ in range(t & 0x0F):
            v, i = _dec(b, i)
            out.append(v)
        return out, i
    if t == 0x00:
        return None, i
    if t == 0x01:
        return False, i
    if t == 0x02:
        return True, i
    if t == 0x03:
        n, i = _rv(b, i)
        return _uz(n), i
    if t == 0x04:
        return struct.unpack_from("<d", b, i)[0], i + 8
    if t == 0x05:
        n, i = _rv(b, i)
        return _uz(n) / 1e6, i
    if t == 0x06:
        n, i = _rv(b, i)
        return bytes(b[i:i + n]).decode("utf-8"), i + n
    if t == 0x07:
        n, i = _rv(b, i)
        out = []
        for _ in range(n):
            v, i = _dec(b, i)
            out.append(v)
        return out, i
    if t == 0x08:
        n, i = _rv(b, i)
        out = {}
        for _ in range(n):
            k, i = _rv(b, i)
            if k & 1:
                n2 = k >> 1
                key = bytes(b[i:i + n2]).decode("utf-8")
                i += n2
            else:
                key = KEYS[k >> 1]
            out[key], i = _dec(b, i)
        return out, i
    raise ValueError("wire: bad tag %d" % t)


# ---------- hot records: [code][fields...] ----------
# field kinds: id = 3 ascii letters | f = float64 | ll = latitude/longitude in millionths of a degree (int32, None ok)
#              x = any value (tagged tree: a small number is one byte)
_LLNONE = -2 ** 31
_POS = [("from", "id"), ("la", "ll"), ("lo", "ll")]
_ME = [("id", "id"), ("la", "ll"), ("lo", "ll")]
HOT = {
    "ping": (0x10, [("id", "id"), ("t0", "f")]),
    "pong": (0x11, [("to", "id"), ("t0", "f"), ("th", "f")]),
    "kpos": (0x12, _POS),
    "lpos": (0x13, _POS),
    "tpos": (0x14, _POS),
    "fpos": (0x15, [("to", "id"), ("from", "id"), ("down", "x"), ("la", "ll"), ("lo", "ll")]),
    "sping": (0x16, [("from", "id"), ("n", "x")]),
    "spos": (0x17, [("from", "id"), ("to", "id"), ("n", "x"), ("down", "x"), ("la", "ll"), ("lo", "ll")]),
    "chk": (0x18, [("to", "id"), ("q", "x"), ("la", "ll"), ("lo", "ll")]),
    "chk_res": (0x19, [("id", "id"), ("q", "x"), ("d", "x")]),
    "dsig": (0x1A, [("to", "id"), ("from", "id"), ("la", "ll"), ("lo", "ll")]),
    "sres": (0x1B, [("to", "id"), ("k", "x"), ("ok", "x"), ("d", "x")]),
    "tok": (0x1C, [("to", "id"), ("tok", "x")]),
    "watch": (0x1D, [("to", "id"), ("from", "id")]),
    "wstat": (0x1E, [("to", "id"), ("from", "id"), ("why", "x")]),
    "join": (0x1F, [("id", "id"), ("n", "x")]),
    "leave": (0x20, [("id", "id")]),
    "down": (0x21, _ME),
    "stun_req": (0x22, _ME),
    "trk_req": (0x23, [("id", "id")]),
    "gen": (0x24, [("id", "id"), ("g", "x")]),
    "revive": (0x25, [("id", "id"), ("tok", "x")]),
    "nk": (0x26, [("id", "id"), ("v", "x")]),
    "trk": (0x27, [("id", "id"), ("lm", "x")]),
    "cls": (0x28, [("id", "id"), ("cls", "x")]),
    "closed": (0x29, []),
}
_BYCODE = {code: (name, fields) for name, (code, fields) in HOT.items()}


class _Skip(Exception):
    """This message does not fit its hot record: send it as a tagged tree instead (always works)."""


def _hot_enc(m, code, fields):
    if len(m) != len(fields) + 1:
        raise _Skip
    out = bytearray((code,))
    for key, kind in fields:
        if key not in m:
            raise _Skip
        v = m[key]
        if kind == "id":
            if not (isinstance(v, str) and len(v) == 3 and v.isascii()):
                raise _Skip
            out += v.encode("ascii")
        elif kind == "f":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise _Skip
            out += struct.pack("<d", v)
        elif kind == "ll":
            if v is None:
                k = _LLNONE
            elif isinstance(v, bool) or not isinstance(v, (int, float)) or abs(v) > 2000:
                raise _Skip
            else:
                x = v * 1e6
                k = round(x)
                if abs(x - k) > 0.01:  # more precision than 1e-6 degrees (11 cm): don't silently cut it
                    raise _Skip
            out += struct.pack("<i", k)
        else:
            _enc(v, out)
    return bytes(out)


def _hot_dec(b, name, fields):
    m = {"t": name}
    i = 1
    for key, kind in fields:
        if kind == "id":
            m[key] = bytes(b[i:i + 3]).decode("ascii")
            i += 3
        elif kind == "f":
            m[key] = struct.unpack_from("<d", b, i)[0]
            i += 8
        elif kind == "ll":
            k = struct.unpack_from("<i", b, i)[0]
            i += 4
            m[key] = None if k == _LLNONE else k / 1e6
        else:
            m[key], i = _dec(b, i)
    return m


# ---------- deflate with a preset dictionary (for the room state) ----------
def _sample_state():
    pl = {}
    for j, (c, nm) in enumerate((("survivor", "Player"), ("stunner", "Bot1"), ("healer", "Bot2"),
                                 ("tracker", "player"), ("decoy", "bot1"))):
        pl["abc"[j % 3] + "xyz"[j % 3] + "qrstu"[j]] = {"n": nm, "cls": c, "role": "killer" if j == 0 else "surv",
                                                        "down": j % 2, "used": 0, "lm": "lastman1.ogg", "nk": 0}
    return {"phase": "play", "players": pl, "lm": False, "lm_at": 0, "stun": {"until": 0, "by": "Player"},
            "start": 1733567890123, "rel": 1733567910123, "end": 1733568790123, "area": {"la": 14.599512, "lo": 120.984222, "r": 120},
            "sreq": {"by": "abc", "n": "Player"}, "len": 15, "relsec": 20, "lmsec": 120, "lmrev": 60, "lm_cut": 0,
            "trk": {"abc": 1733567990123}, "gens": [{"la": 14.599512, "lo": 120.984222, "d": 0},
                                                    {"la": 14.599812, "lo": 120.984622, "d": 2}], "ngen": 2,
            "last": "survivors", "lm_track": "lastman1.ogg",
            "rstats": {"why": "time", "dur": 540, "kid": "abc", "killer": "Player", "lm": None, "surv": [
                {"id": "bxy", "n": "Bot1", "cls": "stunner", "down": 1, "fell": 120, "first": 120, "downs": 1,
                 "saves": 0, "stuns": 1}],
                "ev": [[12, "Player was downed"], [30, "Player revived Bot1"], [44, "Bot1 stunned the killer"],
                       [60, "Bot2 tracked the killer"], [75, "Bot1 finished generator 1"],
                       [90, "Bot2 is the last survivor"]]}}


def _tree(v):
    out = bytearray()
    _enc(v, out)
    return bytes(out)


_ZD = b""
_ZD = _tree(_sample_state()) + _tree(_sample_state()["players"])


def _deflate(raw):
    c = zlib.compressobj(9, zlib.DEFLATED, -15, 9, zlib.Z_DEFAULT_STRATEGY, _ZD)
    return c.compress(raw) + c.flush()


def _inflate(z):
    d = zlib.decompressobj(-15, zdict=_ZD)
    out = d.decompress(z, 1 << 17)  # never inflate more than 128 KB
    if d.unconsumed_tail:
        raise ValueError("wire: too big")
    return out


def _norm(v):
    """Room state only: timestamps are milliseconds, so a 13-digit float with a fraction is just noise."""
    if isinstance(v, float):
        return int(round(v)) if abs(v) >= 1e11 and v == v else v
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    return v


# ---------- public API ----------
def encode(obj, state=False):
    if not state and isinstance(obj, dict):
        t = obj.get("t")
        h = HOT.get(t) if isinstance(t, str) else None
        if h:
            try:
                return _hot_enc(obj, h[0], h[1])
            except _Skip:
                pass
    raw = _tree(_norm(obj) if state else obj)
    best = b"\x01" + raw
    if len(raw) > 24:
        z = b"\x02" + _deflate(raw)
        if len(z) < len(best):
            best = z
    return best


def decode(p):
    """Bytes from the broker -> the original dict, or None for an empty / unreadable packet."""
    try:
        if not p:
            return None
        t = p[0]
        if t == 0x01:
            return _dec(p, 1)[0]
        if t == 0x02:
            return _dec(_inflate(bytes(p[1:])), 0)[0]
        h = _BYCODE.get(t)
        if h:
            return _hot_dec(p, h[0], h[1])
        if t == 0x7B:  # '{': plain JSON from an older build
            return json.loads(p)
    except Exception:
        pass
    return None


def route(obj):
    """Topic suffix for a /m message: a message to one player goes only to that player's own topic."""
    to = obj.get("to") if isinstance(obj, dict) else None
    return "/u/" + to if isinstance(to, str) and to and "/" not in to and "+" not in to and "#" not in to else "/m"


QOS0 = frozenset(("ping", "pong", "lpos", "tpos", "fpos"))  # frequent, and the next one replaces a lost one


def qos(obj):
    return 0 if isinstance(obj, dict) and isinstance(obj.get("t"), str) and obj["t"] in QOS0 else 1
