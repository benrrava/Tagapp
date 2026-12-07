import io, json, os, random, string, threading, time, zlib
import wire  # compact network format (wire.py): binary packing, per-player topics, state compression
from math import asin, ceil, cos, radians, sin, sqrt
import paho.mqtt.client as mqtt
from kivy.app import App
from kivy.clock import Clock
from kivy.core.audio import SoundLoader
from kivy.core.image import Image as CoreImage
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.image import Image
from kivy.uix.label import Label
from kivy.uix.popup import Popup
from kivy.uix.modalview import ModalView
from kivy.uix.spinner import Spinner, SpinnerOption
from kivy.uix.dropdown import DropDownException
from kivy.uix.textinput import TextInput
from kivy.uix.scrollview import ScrollView
from kivy.uix.slider import Slider
from kivy.uix.anchorlayout import AnchorLayout
from kivy.uix.widget import Widget
from kivy.uix.floatlayout import FloatLayout
from kivy.graphics.texture import Texture
from kivy.core.window import Window
from kivy.core.text import Label as CoreLabel
from kivy.graphics import Color, Ellipse, Line, Rectangle, RoundedRectangle
from kivy.metrics import dp, sp
from kivy.utils import escape_markup, get_color_from_hex as hx
from kivy.base import ExceptionHandler, ExceptionManager
import traceback

# random updating comment to test stuff yeah

def show_error(tb):
    """Show a crash traceback on screen (Android hides it otherwise). Safe to call from any thread."""
    print(tb, flush=True)

    def pop(dt):
        lab = Label(text=tb, size_hint_y=None, font_size=12, halign="left", valign="top")
        lab.bind(width=lambda i, w: setattr(i, "text_size", (w, None)),
                 texture_size=lambda i, sz: setattr(i, "height", sz[1]))
        sv = scroller()
        sv.add_widget(lab)
        Popup(title="Error - screenshot this", content=sv, size_hint=(.95, .9)).open()
    Clock.schedule_once(pop, 0)


class _ShowErrors(ExceptionHandler):
    def handle_exception(self, inst):
        tb = traceback.format_exc()
        if "mapview" in tb and "Unable to load image" in tb:  # a bad map tile: skip it, don't spam popups
            print(tb, flush=True)
            return ExceptionManager.PASS
        show_error(tb)
        return ExceptionManager.PASS


ExceptionManager.add_handler(_ShowErrors())

BROKER, PFX = "broker.hivemq.com", wire.PFX
CLASSES = ["survivor", "stunner", "healer", "tracker", "decoy"]
CLASS_LIMIT = {"stunner": 2, "healer": 2, "tracker": 1, "decoy": 1}  # most players who can pick a class ("survivor" has no limit)
CLASS_BONUS = {"decoy": {"stunner": 1}}  # every player with this class raises another class's limit (decoy: +1 stunner)
DECOY_COOLDOWN = 30000  # ms between two location signals from a decoy to the killer
DECOY_VIEW_EVERY = 3000  # ms: while a decoy plays, every other survivor's phone sends it their position this often
DECOY_VIEW_STALE = 20000  # ms: a survivor's dot leaves the decoy's map when their last position is this old
QUIET_LAST, QUIET_VOL = 60000, 0.5  # final minute (ms): song volume drops to 50%
try:  # build number: the GitHub workflow writes version.py (see UPDATER.md); 0 = a local build
    from version import BUILD
except Exception:
    BUILD = 0
UPDATE_APK = "tag-update.apk"  # where a downloaded update is kept until it is installed
UPDATE_REPO = "benrrava/Tagapp"  # GitHub "owner/repo" whose latest Release holds the APK; leave as is to switch the updater off
DIE_STEP = 4  # each death plays the die sound this many semitones lower than the one before
DIE_FLOOR = 24  # ...but never more than this many semitones below the original
PING_MAX = 3  # killer: survivor location pings per match
INF_MS = 10 * 365 * 86400 * 1000  # "infinite" match: the end is ten years away
LEN_PRESETS = [5, 10, 15, 20, 30, 45, 60, 90, 0]  # match length in minutes, 0 = infinite
REL_PRESETS = [10, 20, 30, 60, 120, 180, 300]  # seconds until the killer is released
RADAR_EVERY = 30000  # killer position ping interval (ms)
RADAR_BANDS = [(15, "RIGHT HERE"), (40, "VERY CLOSE"), (80, "CLOSE"), (150, "NEAR"), (250, "MEDIUM"),
               (400, "FAR"), (700, "VERY FAR")]  # metres; beyond = NOWHERE NEAR
LMS_SEC = 120  # last man standing: the match timer is cut to this many seconds (only if more time was left); host can change it
LMS_REV = 60  # last man standing: the last survivor and the killer see each other's live location for this many seconds
LMS_PRESETS = [60, 90, 120, 180, 300]  # seconds
LMS_REV_PRESETS = [20, 30, 45, 60, 90, 120]  # seconds
LMS_SHARE_EVERY = 2000  # while the live location is shared, each side sends its position this often (ms)
STUN_MS = 7000  # how long one stun lasts (ms); stuns stack: a stun landing while the killer is still stunned adds this on top
STUN_RANGE = 30  # metres: a stun only lands if the killer is this close (the killer's phone measures it, nobody taps)
STUN_VIBRATION = {"start": [0, 450, 120, 450, 120, 450], "end": [0, 120, 90, 120]}  # killer's stun cue, [wait, buzz, wait, buzz...] ms (keep in sync with service/main.py)
GEN_RADIUS = 5  # metres: a generator spot is 10 m wide (a circle with a 5 m radius)
GEN_STEPS = 5  # repair minigames needed to finish one generator
GEN_CUT_MS = 2000  # default: every finished minigame takes this much off the match timer (the host can change it)
GEN_CUT_PRESETS = [1, 2, 3, 5, 10, 15, 30]  # seconds off the match timer per minigame (spinner shortcuts; "Custom..." takes any number)
GEN_GRACE_MS = 1000  # leaving the spot cancels the minigame unless you are back within this time
GEN_PRESETS = 10  # the generator spinner lists 0..this many; "Custom..." takes any number, there is no upper limit
GEN_HITS = 3  # skill-check hits in a row that make up one minigame (a miss starts the count again)
GEN_ZONE = 46  # width of the green zone on the dial, degrees
GEN_TOL = 5  # degrees of forgiveness either side of the green zone
GEN_SPEED = 210  # needle speed, degrees per second
GEN_FIX_MAX_AGE = 5000  # ms: a GPS fix older than this can't prove you are on the spot
GEN_GPS_SLACK = 5  # metres of benefit of the doubt when the GPS reports it is inaccurate (0 = strict 10 m circle)
CAM_W, CAM_H = 128, 96  # spectator camera: one picture is this many pixels (a portrait phone sends 96 x 128)
CAM_FPS = 6  # pictures per second (while the scene moves; a still scene sends about 1 per second, see CAM_KEEP_MS)
CAM_Q = (40, 32, 26, 20, 15, 11)  # JPEG quality steps, best first (low on purpose: blocky = old camera): the best one that fits in CAM_MAX is used
CAM_MAX = 900  # target bytes per picture (the worst case; a calm scene is usually 500-800)
CAM_SAT = .45  # found-footage look: colour kept (1 = full colour, 0 = black and white)
CAM_TINT = (1.0, .96, .78)  # ...faded yellow-green cast (red, green, blue multipliers)
CAM_FADE = 22  # ...raised blacks (0 = deep blacks): the picture looks washed out like an old tape
CAM_LIGHT = 108  # auto exposure: the darker areas are lifted until the scene's shadows sit around this brightness (0-255)
CAM_GAIN = 8  # ...but never by more than this factor (a dark room is mostly sensor noise)
CAM_KEEP_MS = 1000  # a picture that has not changed is only resent this often
CAM_STILL = 2.0  # "has not changed" = a 16 x 12 thumbnail moved less than this on average (0-255)
CAM_DARK = 3  # average brightness (0-255) below this = phone in a pocket / covered (lower = less touchy)
CAM_DARK_FRAMES = 14  # ...and it must stay that dark for this many pictures in a row (about 2.5 s) before "covered" is sent
CAM_DELAY = 260  # the watcher plays every picture this many ms after it was taken (a cushion for network jitter) ...
CAM_DELAY_MAX = 800  # ... and the cushion grows by itself up to this on a bad connection, then shrinks again slowly
CAM_SHRINK = 1.0  # ms per picture: how fast the cushion shrinks back after a bad patch (it grows when pictures arrive late)
CAM_RISE = 2.0  # ms per picture: how fast the receiver follows the connection getting slower (it follows getting faster at once)
CAM_BLEND = 140  # ms: the new picture fades in over the old one, so 6 pictures a second look fluid (0 = hard cuts)
CAM_WATCH_MS = 7000  # a watcher asks again every 3 s; the camera switches itself off this long after the last ask
GPS_KEEP_MS = 6000  # after this long without a better one, any newer fix is accepted (a moving player must never freeze)
GPS_MIN_TIME = 1000  # ms between GPS fixes (was 2000: the 1 second "come back" window needs faster fixes)
GPS_STALL_MS = 25000  # no fix at all for this long while the app is in front: re-register the location listeners
DEBUG_TOOLS = True  # host-only "Debug" panel (fake players, force start/end...). Set to False for a release build.
DOWN_RANGE = 60  # metres: "I'm caught" is only accepted if the killer is this close (guards against stray presses)
CHECK_TIMEOUT = 8000  # ms to wait for the killer's phone to answer a distance check
TRACK_MS = 10000  # tracker: how long the killer shows up live
TRACK_EVERY = 1000  # while someone tracks, the killer's phone sends its position this often (ms)
TRACKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracks")  # put songs here; a file starting with "lastman" plays at last man standing
AUDIO_EXTS = (".ogg", ".mp3", ".wav", ".m4a", ".aac", ".flac", ".opus", ".3gp", ".mid", ".midi")  # what Android can play
SFX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sfx")  # short sound effects; radar_beep.<any audio ext> plays on every radar update


def accept_fix(old, new):
    """Should location `new` replace `old`? Both are (t_ms, accuracy_m or None, provider, speed_mps or None).
    The old fix gets less trustworthy every second the player moves, so its accuracy is aged by the distance they
    could have covered since. Without that, the slightly worse accuracy a phone reports while running was rejected."""
    if old is None:
        return True
    dt = (new[0] - old[0]) / 1000.0
    if dt < 0:  # measured before the one we already have (a late or batched fix): never jump backwards
        return False
    if dt * 1000 >= GPS_KEEP_MS:
        return True
    acc, old_acc = new[1], old[1]
    if old_acc is None:
        return True
    if acc is None:
        return False
    aged = old_acc + dt * max(old[3] or 0, 3.0)  # 3 m/s: assume at least a jog when the phone gives no speed
    if new[2] == "gps" and acc <= 30:  # a usable satellite fix always wins: it is where you are NOW
        return True
    if new[2] == "network":  # Wi-Fi / cell positions jump around: they must be about as good as what we have
        return acc <= aged * 1.2
    return acc <= aged * 1.5 + 5


def sfx_path(name):
    """Full path of sfx/<name>.<any audio extension>, or None if that file isn't there (the game then stays silent)."""
    if not os.path.isdir(SFX):
        return None
    for f in sorted(os.listdir(SFX)):
        base, ext = os.path.splitext(f)
        if base.lower() == name and ext.lower() in AUDIO_EXTS:
            return os.path.join(SFX, f)
    return None


def audio_files():
    """Every playable file in the tracks folder, sorted (any format in AUDIO_EXTS, upper or lower case)."""
    if not os.path.isdir(TRACKS):
        return []
    return sorted(f for f in os.listdir(TRACKS) if f.lower().endswith(AUDIO_EXTS))


def default_lastman():
    """Any song can be a last-man song; with no pick yet, prefer a file named lastman*, else the first song."""
    files = audio_files()
    return next((f for f in files if f.startswith("lastman")), files[0] if files else "")


# ---------- look & feel ----------
BG, SURF, SURF2 = hx("#0F1114"), hx("#181B20"), hx("#262B34")
TEXT, MUTED = hx("#ECEEF1"), hx("#98A1AD")
RED, RED_T, GREEN, AMBER = hx("#D23C41"), hx("#F06C70"), hx("#4FB583"), hx("#E5A23A")
BLUE = hx("#5AA9E6")
VIOLET = hx("#B58AE6")
WHITE = (1, 1, 1, 1)
Window.clearcolor = BG
try:  # keep the focused text box visible above the on-screen keyboard
    Window.softinput_mode = "below_target"
except Exception:
    pass

CLASS_INFO = {"survivor": "No special ability. Stay alive.",
              "stunner": "Once per game: stun the killer for %d seconds. Stuns stack: stun while the killer is "
                         "already stunned and the time adds up." % (STUN_MS // 1000),
              "healer": "Once per game: revive a downed survivor.",
              "tracker": "Once per game: see the killer live for 10 seconds. The dot fades out as time runs out.",
              "decoy": "See the other survivors live on your map. Button (every %d s): send your location to the "
                       "killer, to lure them away or pull your stunners together. Adds +1 stunner slot." % (DECOY_COOLDOWN // 1000)}
CLASS_COL = {"survivor": MUTED, "stunner": AMBER, "healer": GREEN, "tracker": BLUE, "decoy": VIOLET}
STATUS_COL = {"GET": AMBER, "RELEASE": AMBER, "STUNNED": AMBER, "RUN": AMBER,
              "HUNT": RED_T, "DOWN": RED_T, "SURVIVE": GREEN}
BAND_COL = {"RIGHT HERE": "FF4D52", "VERY CLOSE": "F06C70", "CLOSE": "EE8A4A", "NEAR": "E5A23A", "MEDIUM": "D6C14A",
            "FAR": "9CC96B", "VERY FAR": "4FB583", "NOWHERE NEAR": "3FA878"}


class _Fill:
    """Mixin: rounded filled background behind a widget."""
    def _fill(self, color, radius=12):
        with self.canvas.before:
            self._fc = Color(*color)
            self._fr = RoundedRectangle(radius=[dp(radius)])
        self.bind(pos=self._fit, size=self._fit)

    def _fit(self, *a):
        self._fr.pos, self._fr.size = self.pos, self.size


class Card(_Fill, BoxLayout):
    def __init__(self, color=SURF, radius=16, fit=True, **k):
        k.setdefault("orientation", "vertical")
        k.setdefault("padding", dp(16))
        k.setdefault("spacing", dp(8))
        if fit:
            k["size_hint_y"] = None
        super().__init__(**k)
        self._fill(color, radius)
        if fit:
            self.bind(minimum_height=self.setter("height"))


KINDS = {"primary": (RED, WHITE), "secondary": (SURF2, TEXT), "good": (hx("#2E8F63"), WHITE)}


class Btn(_Fill, Button):
    def __init__(self, text, kind="primary", **k):
        k.setdefault("size_hint_y", None)
        k.setdefault("height", dp(56))
        self.bg, fg = KINDS[kind]
        super().__init__(text=text, background_normal="", background_down="", background_color=(0, 0, 0, 0),
                         color=fg, bold=True, font_size=sp(16), **k)
        self._fill(self.bg)
        self.bind(state=lambda i, st: setattr(self._fc, "rgb", [c * (.78 if st == "down" else 1) for c in self.bg[:3]]))


def field(hint, height=dp(56), **k):
    """Rounded text box. Returns the card to lay out; the TextInput itself is card.ti."""
    o = dict(hint_text=hint, multiline=False, background_normal="", background_active="",
             background_color=(0, 0, 0, 0), foreground_color=TEXT, hint_text_color=MUTED, cursor_color=TEXT,
             selection_color=(RED[0], RED[1], RED[2], .4), font_size=sp(18), padding=[dp(16), dp(16)],
             write_tab=False)
    o.update(k)
    ti = TextInput(**o)
    box = Card(color=SURF2, radius=12, fit=False, size_hint_y=None, height=height, padding=0)
    box.add_widget(ti)
    box.ti = ti
    return box


class Opt(SpinnerOption):
    def __init__(self, **k):
        super().__init__(**k)
        self.background_normal = self.background_down = ""
        self.background_color = SURF2
        self.color, self.font_size = TEXT, sp(16)
        self.size_hint_y, self.height = None, dp(48)


class SafeSpinner(_Fill, Spinner):
    """Styled spinner that doesn't crash if the lobby is rebuilt while it is being tapped."""
    def __init__(self, **k):
        k.setdefault("size_hint_y", None)
        k.setdefault("height", dp(52))
        super().__init__(background_normal="", background_down="", background_color=(0, 0, 0, 0),
                         color=TEXT, font_size=sp(16), option_cls=Opt, **k)
        self._fill(SURF2)

    def _toggle_dropdown(self, *a):
        try:
            super()._toggle_dropdown(*a)
        except DropDownException:
            try:
                self.is_open = False
            except Exception:
                pass


class Dial(Widget):
    """Repair minigame dial: a ring, a green zone and a sweeping needle. Angles are degrees, clockwise from the top."""
    ang = 0.0
    zone = None  # (centre angle, width) of the green zone
    on_tap = None

    def __init__(self, **k):
        super().__init__(**k)
        self.bind(pos=self.redraw, size=self.redraw)

    def redraw(self, *a):
        self.canvas.clear()
        cx, cy = self.center
        r = min(self.width, self.height) * .42

        def pt(a, rr):
            return cx + rr * sin(radians(a)), cy + rr * cos(radians(a))
        with self.canvas:
            Color(*SURF2)
            Ellipse(pos=(cx - r, cy - r), size=(2 * r, 2 * r))
            if self.zone:
                c, w = self.zone
                pts = []
                for k in range(21):
                    pts += list(pt(c - w / 2 + w * k / 20, r))
                Color(*GREEN)
                Line(points=pts, width=dp(10))
            Color(*TEXT)
            Line(circle=(cx, cy, r), width=dp(2))
            Color(*RED_T)
            Line(points=[cx, cy] + list(pt(self.ang, r)), width=dp(4))
            Ellipse(pos=(cx - dp(8), cy - dp(8)), size=(dp(16), dp(16)))

    def on_touch_down(self, t):
        if self.on_tap and self.collide_point(*t.pos):
            self.on_tap()
            return True
        return super().on_touch_down(t)


def scroller(**k):
    """ScrollView with a visible scrollbar (drag the bar or the content). The bar only appears when the content
    is taller than the space, so a short screen looks the same as before."""
    o = dict(do_scroll_x=False, bar_width=dp(6), bar_color=(1, 1, 1, .65), bar_inactive_color=(1, 1, 1, .4),
             scroll_type=["bars", "content"], scroll_distance=dp(25))
    o.update(k)
    return ScrollView(**o)


def L(t, size=16, color=None, bold=False, align="left", fill=False, **k):
    """Label. Default: wraps to the width and is as tall as its text. fill=True: fills its space."""
    lab = Label(text=t, font_size=sp(size), color=color or TEXT, bold=bold, halign=align, valign="middle", **k)
    if fill:
        lab.bind(size=lambda i, sz: setattr(i, "text_size", sz))
    else:
        lab.size_hint_y = None
        lab.bind(width=lambda i, w: setattr(i, "text_size", (w, None)),
                 texture_size=lambda i, sz: setattr(i, "height", sz[1] + dp(2)))
    return lab


def cap(t):
    return L(t.upper(), 12, MUTED, bold=True)


def B(t, cb, kind="primary", **k):
    b = Btn(t, kind, **k)
    b.bind(on_release=cb)
    return b


def popup(title, content, **k):
    return Popup(title=title, content=content, background="", background_color=SURF, separator_height=0,
                 title_size=sp(18), title_color=TEXT, title_align="center", overlay_color=(0, 0, 0, .65), **k)


def radar_markup(txt):
    head, _, tail = txt.partition("\n")
    out = "[b][color=%s]%s[/color][/b]" % (BAND_COL.get(head.replace("KILLER: ", ""), "98A1AD"), escape_markup(head))
    if tail:
        out += "\n[size=14sp][color=98A1AD]%s[/color][/size]" % escape_markup(tail)
    return out


def ms():
    return time.time() * 1000


def len_label(m):
    return "Infinite" if m == 0 else "%d min" % m


def rel_label(sec):
    return "%d min" % (sec // 60) if sec >= 60 and sec % 60 == 0 else "%d s" % sec


def endless(S):
    return S.get("len", 15) == 0


def counts_down(S):
    """The match timer counts down, unless the match is infinite and the last-survivor timer hasn't cut it short."""
    return not endless(S) or bool(S.get("lm_cut"))


def gens_on(S):
    """The generators in this game: the spots the host placed, at most as many as the host asked for."""
    return (S.get("gens") or [])[: int(S.get("ngen") or 0)]


def class_limit(cls, players):
    """Most players who may hold this class right now: its base limit plus what the other players' classes add
    (a decoy adds +1 stunner). None = no limit."""
    base = CLASS_LIMIT.get(cls)
    if base is None:
        return None
    return base + sum(CLASS_BONUS.get(p["cls"], {}).get(cls, 0) for p in players)


def class_ok(S, i, cls):
    """Lobby: can player i take this class? Only the other players' picks count, not i's own current one."""
    others = [p for k, p in S["players"].items() if k != i]
    lim = class_limit(cls, others)
    return lim is None or sum(1 for p in others if p["cls"] == cls) < lim


def class_slots(S):
    """One line for the lobby: how many players hold each limited class, out of its limit right now."""
    pl = list(S["players"].values())
    return "Class slots:  " + "   ".join("%s %d/%d" % (c, sum(1 for p in pl if p["cls"] == c), class_limit(c, pl))
                                        for c in CLASS_LIMIT)


def gen_label(n):
    return "No generators" if n == 0 else ("1 generator" if n == 1 else "%d generators" % n)


def gen_cut(S):
    """Seconds that one finished repair minigame takes off the match timer (the host's setting, 0 = nothing)."""
    try:
        return max(0, int(S.get("gcut", GEN_CUT_MS // 1000)))
    except (TypeError, ValueError):
        return GEN_CUT_MS // 1000


def time_table(kind):
    """Spinner label -> value for the host's time settings."""
    if kind == "len":
        return {len_label(m): m for m in LEN_PRESETS}
    presets = {"relsec": REL_PRESETS, "lmsec": LMS_PRESETS, "lmrev": LMS_REV_PRESETS, "gcut": GEN_CUT_PRESETS}[kind]
    return {rel_label(x): x for x in presets}


def fmt_t(sec):
    """Seconds -> mm:ss."""
    return "%02d:%02d" % divmod(int(max(0, sec or 0)), 60)


def dist_m(a, b):
    """Distance in metres between two (lat, lon, ...) points."""
    la1, lo1, la2, lo2 = radians(a[0]), radians(a[1]), radians(b[0]), radians(b[1])
    h = sin((la2 - la1) / 2) ** 2 + cos(la1) * cos(la2) * sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000 * asin(sqrt(h))


def band_name(d):
    for lim, name in RADAR_BANDS:
        if d < lim:
            return name
    return "NOWHERE NEAR"


def band_range(d):
    """The distance range of a radar level, e.g. '40 - 80 m'."""
    lo = 0
    for lim, name in RADAR_BANDS:
        if d < lim:
            return ("under %d m" % lim) if not lo else "%d - %d m" % (lo, lim)
        lo = lim
    return "over %d m" % lo


# ---------- QR scanner (Camera4Kivy + pyzbar; falls back to typing the code if missing) ----------
try:
    from camera4kivy import Preview
    from pyzbar import pyzbar
    from pyzbar.pyzbar import ZBarSymbol
    from PIL import Image as PILImage
    HAVE_SCAN, SCAN_ERR = True, ""
except Exception as _e:
    HAVE_SCAN, SCAN_ERR = False, repr(_e)

if HAVE_SCAN:
    class QRPreview(Preview):
        """Camera preview that reads QR codes from the live frames."""
        on_code = None
        _t = 0

        def analyze_pixels_callback(self, pixels, image_size, image_pos, scale, mirror):
            if time.time() - self._t < .15:  # about 6 frames per second is plenty, and saves battery
                return
            self._t = time.time()
            try:
                img = PILImage.frombytes("RGBA", image_size, pixels).convert("L")  # grayscale decodes faster
                for b in pyzbar.decode(img, symbols=[ZBarSymbol.QRCODE]):
                    txt = b.data.decode("utf-8", "ignore")
                    Clock.schedule_once(lambda dt, t=txt: self.on_code and self.on_code(t))
                    break
            except Exception:
                print(traceback.format_exc(), flush=True)

    class CamPreview(Preview):
        """Hidden camera that hands tiny pictures to on_frame while a caught player is watching."""
        on_frame = None
        _next = 0

        def analyze_pixels_callback(self, pixels, image_size, image_pos, scale, mirror):
            t0 = time.time()
            try:
                if self.on_frame:
                    self.on_frame(pixels, image_size, t0)
            except Exception:
                print(traceback.format_exc(), flush=True)
            # throttle: while this thread sleeps the preview skips frames, so the camera work stays at ~CAM_FPS.
            # It sleeps until a fixed beat (not "a sixth of a second after the work ended"), so a slow picture is
            # made up for by the next one and the pictures stay evenly spaced.
            per = 1.0 / CAM_FPS
            if not self._next or t0 - self._next > per:  # first picture, or we fell behind: start a new beat
                self._next = t0
            self._next += per
            time.sleep(max(0, self._next - time.time()))


# ---------- spectator camera: small colour pictures ----------
# A picture is 128x96 (or 96x128) JPEG. Every picture of a size has the same JPEG header (tables, size...), so only the
# picture data is sent and the receiver puts the header back: about 0.6-1.2 KB, auto-exposed so dark corners show up.
# Only sent while a caught player is watching; a picture that did not change is only resent once a second, and a phone
# that sees (almost) nothing, e.g. in a pocket, sends a 1-byte "covered" note instead.
# Packet byte 0: bit 7 = new format, bit 6 = portrait, bit 5 = covered, bit 4 = ends with a 2-byte capture time
# (14 bits of milliseconds, 7 bits per byte so it can never look like a JPEG marker), low bits = JPEG quality step (CAM_Q).
# The capture time lets the watcher play the pictures with the same spacing they were taken with (see cam_due).
# (Byte 0 of 0 or 1 is the old 80x60 green picture, kept only as a fallback for a phone whose Pillow can't do JPEG.)
try:
    from PIL import Image as CamImg, ImageChops, ImageDraw, ImageOps
    _CAM_BOX = getattr(getattr(CamImg, "Resampling", CamImg), "BOX")
    HAVE_PIL = True
except Exception:
    HAVE_PIL = False
_CAM_HDR, _CAM_LUT = {}, {}


def _cam_jpeg(im, lv):
    b = io.BytesIO()
    im.save(b, "JPEG", quality=CAM_Q[lv], subsampling=2, optimize=False)  # fixed tables = a header that never changes
    return b.getvalue()


def _cam_hdr(w, h, lv):
    """The constant start of every JPEG of this size and quality, up to the start of the picture data."""
    k = (w, h, lv)
    if k not in _CAM_HDR:
        d = _cam_jpeg(CamImg.new("RGB", (w, h), (90, 120, 150)), lv)
        i = 2
        while i + 4 <= len(d):  # walk the markers until the start-of-scan one is done
            m = d[i + 1]
            i += 2 + (d[i + 2] << 8 | d[i + 3])
            if m == 0xDA:
                break
        _CAM_HDR[k] = d[:i]
    return _CAM_HDR[k]


def _cam_lut(g):
    """Auto exposure curve: shadows get g times brighter, highlights stay put (y = x*g / (1 + (g-1)*x/255))."""
    k = int(g * 10 + .5)
    if k not in _CAM_LUT:
        g = k / 10
        _CAM_LUT[k] = [min(255, int(v * g / (1 + (g - 1) * v / 255) + .5)) for v in range(256)] * 3
    return _CAM_LUT[k]


_CAM_TAPE = [min(255, int(CAM_FADE + v * (255 - CAM_FADE) / 255 * m + .5)) for m in CAM_TINT for v in range(256)]


def _cam_tape(im):
    """The found-footage look, done before sending (and it makes the picture smaller too): washed-out colour, faded
    blacks, a yellow-green cast. The grain, shake, ghosting and glitches are added by the viewer, which costs no bytes."""
    return CamImg.blend(im.convert("L").convert("RGB"), im, CAM_SAT).point(_CAM_TAPE)


def _cam_encode_jpg(pixels, size, dark_ok, info, st, t=None):
    w, h = size
    ow, oh = (CAM_W, CAM_H) if w >= h else (CAM_H, CAM_W)
    im = CamImg.frombytes("RGBA", size, pixels).convert("RGB").resize((ow, oh), _CAM_BOX)  # box filter = free denoising
    hist = im.convert("L").histogram()
    n, now = ow * oh, t or time.time()  # now = when the picture was taken
    dark = sum(i * c for i, c in enumerate(hist)) / n < CAM_DARK
    if info is not None:
        info["dark"] = dark
    if dark and dark_ok:
        if st is not None:
            if st.get("cov") and now - st["t"] < CAM_KEEP_MS / 1000:
                return None
            st["cov"], st["t"], st["th"] = True, now, None
        return b"\xa0"
    # auto exposure: judge the scene by its darker part (40th percentile), so one bright lamp can't hold the gain down
    acc = med = 0
    for i, c in enumerate(hist):
        acc += c
        if acc >= n * .4:
            med = i
            break
    g = gt = min(CAM_GAIN, max(1., CAM_LIGHT * (255 - med) / (max(med, 1) * (255 - CAM_LIGHT))))
    if st is not None:  # eases in (brighter scene: fast, darker scene: slow) and ignores small wobble, so it never flickers
        g0 = st.get("g")
        if g0 is not None:
            g = g0 if abs(gt - g0) < g0 * .08 else g0 + (gt - g0) * (.6 if gt < g0 else .25)
        st["g"] = g
    if g > 1.05:
        im = im.point(_cam_lut(g))
    im = _cam_tape(im)
    if st is not None:  # same picture as the last one sent? then say nothing (the screen keeps the old one)
        th = im.resize((16, 12) if ow >= oh else (12, 16), _CAM_BOX).tobytes()
        old = st.get("th")
        if old and now - st["t"] < CAM_KEEP_MS / 1000 and sum(abs(a - b) for a, b in zip(th, old)) < len(th) * CAM_STILL:
            return None
        st["cov"], st["t"], st["th"] = False, now, th
    first = 0
    if st is not None:  # start from the level the last picture needed (1-2 encodes instead of up to 6: faster = steadier)
        first, st["pc"] = st.get("lv", 0), st.get("pc", 0) + 1
        if first and st["pc"] >= 8:  # ...and every 8th picture check whether a better level fits again
            first, st["pc"] = first - 1, 0
    for lv in range(first, len(CAM_Q)):  # the best quality that stays under the byte budget
        d, hd = _cam_jpeg(im, lv), _cam_hdr(ow, oh, lv)
        if len(d) - len(hd) - 2 <= CAM_MAX:
            break
    if st is not None:
        st["lv"] = lv
    if d[:len(hd)] != hd or d[-2:] != b"\xff\xd9":
        raise ValueError("unexpected JPEG layout")
    ts = int(now * 1000) & 0x3FFF
    return bytes((0x90 | (0x40 if ow < oh else 0) | lv,)) + d[len(hd):-2] + bytes((ts >> 7, ts & 127))  # no header, no end marker


def _cam_decode_jpg(p):
    f = p[0]
    if f & 0x20:
        return CAM_W, CAM_H, None, None
    lv = f & 15
    if lv >= len(CAM_Q):
        return None
    w, h = (CAM_H, CAM_W) if f & 0x40 else (CAM_W, CAM_H)
    body, ts = bytes(p[1:]), None
    if f & 0x10:  # capture time on the end
        if len(p) < 4 or p[-1] > 127 or p[-2] > 127:
            return None
        body, ts = bytes(p[1:-2]), (p[-2] << 7) | p[-1]
    im = CamImg.open(io.BytesIO(_cam_hdr(w, h, lv) + body + b"\xff\xd9"))  # our own header: the size can't lie
    return w, h, im.convert("RGB").tobytes(), ts


# --- old format (80x60, 16 grey levels with a green tint, zlib): only used when JPEG doesn't work on this phone ---
CAM_OLD = ((80, 60), (60, 80))


def _cam_palette(l):  # greenish night-vision tint
    v = l * 255 // 15
    return bytes((int(v * .55), v, int(v * .6)))


CAM_PAL3 = [_cam_palette(l) for l in range(16)]
CAM_PAL2 = [CAM_PAL3[b >> 4] + CAM_PAL3[b & 15] for b in range(256)]  # one packed byte = two pixels


def _cam_encode_old(pixels, size, dark_ok, info):
    w, h = size
    ow, oh = CAM_OLD[0] if w >= h else CAM_OLD[1]
    xs = [((x * w) // ow + w // (2 * ow)) * 4 + 1 for x in range(ow)]  # green channel is close enough to brightness
    vals = []
    for y in range(oh):
        row = min(h - 1, (y * h) // oh + h // (2 * oh)) * w * 4
        vals.extend(pixels[row + x] for x in xs)
    dark = sum(vals) / len(vals) < CAM_DARK
    if info is not None:
        info["dark"] = dark
    if dark and dark_ok:
        return bytes((1, ow, oh))
    lo, hi = min(vals), max(vals)
    rng = max(hi - lo, 48)  # a flat scene stays flat instead of turning into noise
    lv = [min(15, (v - lo) * 16 // rng) for v in vals]
    packed = bytes((lv[i] << 4) | lv[i + 1] for i in range(0, len(lv), 2))
    return bytes((0, ow, oh)) + zlib.compress(packed, 6)


def _cam_decode_old(p):
    fl, w, h = p[0], p[1], p[2]
    if (w, h) not in CAM_OLD:
        return None
    if fl & 1:
        return w, h, None, None
    d = zlib.decompressobj().decompress(bytes(p[3:]), w * h // 2 + 1)  # never inflate more than one picture
    if len(d) != w * h // 2:
        return None
    return w, h, b"".join(CAM_PAL2[b] for b in d), None


def cam_encode(pixels, size, dark_ok=True, info=None, st=None, t=None):
    """RGBA bytes of any size -> packet, or None when there is nothing new to send.
    dark_ok=False sends the (dark) picture anyway instead of a "covered" note; info["dark"] reports whether it was dark;
    st is a dict the caller keeps between pictures (auto exposure, last picture sent); without it every picture is sent.
    t = when the picture was taken (seconds, time.time()); the watcher uses it to keep the spacing even."""
    if CAM_JPG:
        return _cam_encode_jpg(pixels, size, dark_ok, info, st, t)
    if st is not None:  # old format is big: two pictures a second at most
        now = time.time()
        if now - st.get("t", 0) < .5:
            return None
        st["t"] = now
    return _cam_encode_old(pixels, size, dark_ok, info)


def cam_decode(p):
    """packet -> (w, h, rgb bytes, capture ms or None) or (w, h, None, None) when covered, or None for anything that isn't a valid picture
    (the broker is public, so whatever arrives is checked strictly)."""
    try:
        if not 1 <= len(p) <= 6000:
            return None
        if p[0] & 0x80:
            return _cam_decode_jpg(p) if HAVE_PIL else None
        return _cam_decode_old(p) if len(p) >= 3 else None
    except Exception:
        return None


def cam_due(sy, ts, now):
    """When (receiver clock, ms) to show a picture that was taken at sender-clock ts (14-bit ms) and arrived at now.
    The two phones' clocks don't match, so only differences count: base = the fastest the pictures have travelled lately
    (follows a faster connection at once, a slower one slowly). Every picture is shown at  sent + base + cushion  -> the
    same spacing it was taken with, however unevenly it arrived. The cushion starts at CAM_DELAY; a picture that still
    arrives too late (so it is shown at once) makes it grow a bit (up to CAM_DELAY_MAX), and it shrinks again slowly
    while pictures arrive in time. sy = the caller's state dict."""
    if "ts" not in sy or now - sy["a"] > 5000:  # first picture, or after a long gap: start over
        sy.clear()
        u, base, d = 0, now, CAM_DELAY
    else:
        u = sy["u"] + ((ts - sy["ts"]) & 0x3FFF)
        base, d = min(now - u, sy["base"] + CAM_RISE), sy["d"]
    late = now - (u + base + d)
    d = min(CAM_DELAY_MAX, d + late * .25) if late > 0 else max(CAM_DELAY, d - CAM_SHRINK)
    due = max(u + base + d, sy.get("due", 0) + 1)  # never out of order
    sy.update(ts=ts, u=u, a=now, base=base, d=d, due=due)
    return due


def _cam_selftest():
    """Is JPEG (with the header trick) working on this phone? A flat colour picture must come back as that colour."""
    try:
        if not HAVE_PIL:
            return False
        r = _cam_decode_jpg(_cam_encode_jpg(bytes((90, 120, 150, 255)) * (160 * 120), (160, 120), True, None, None))
        c = r[2][(60 * CAM_W + 64) * 3:][:3]
        e = _cam_tape(CamImg.new("RGB", (1, 1), (90, 120, 150))).getpixel((0, 0))  # what the look turns that colour into
        return r[:2] == (CAM_W, CAM_H) and all(abs(c[i] - e[i]) < 14 for i in range(3))
    except Exception:
        print(traceback.format_exc(), flush=True)
        return False


CAM_JPG = _cam_selftest()


def cam_test_image(seed, now):
    """A made-up camera picture for the debug bots: a bright blob drifting over a colour gradient, plus grain."""
    w, h = 120, 160
    if not HAVE_PIL:
        return bytes((60, 60, 60, 255)) * (w * h), (w, h)
    t = now / 1000.0
    bx, by = w / 2 + 35 * sin(t * 1.3 + len(seed)), h / 2 + 50 * sin(t * .9)
    im = ImageOps.colorize(CamImg.linear_gradient("L").resize((w, h)), (15, 45, 95), (205, 160, 90))
    dr = ImageDraw.Draw(im)
    dr.rectangle((14, 96, 52, 150), fill=(40, 110, 60))
    dr.ellipse((bx - 22, by - 22, bx + 22, by + 22), fill=(255, 150, 60))
    dr.ellipse((bx - 10, by - 10, bx + 10, by + 10), fill=(255, 240, 200))
    grain = CamImg.effect_noise((w, h), 14)
    im = ImageChops.add(im, CamImg.merge("RGB", (grain, grain, grain)), 1.0, -128)
    return im.convert("RGBA").tobytes(), (w, h)


class CamView(FloatLayout):
    """The monitor: a small picture blown up and made to look like found footage: film grain, hand shake, ghosting,
    a dark vignette, now and then a tracking glitch, a slow rolling bar, static when there's no signal, scanlines,
    a blinking REC dot and a clock. All of it is drawn here, so it costs no network bytes."""
    def __init__(self, **k):
        super().__init__(**k)
        self.tex, self.blink, self.glitch = None, True, None
        self.alt, self.t_new, self._drawn = None, 0, 0  # alt = the previous picture (faded out while the new one fades in)
        self.noise = self.vig = None
        try:
            self.noise = Texture.create(size=(64, 64), colorfmt="luminance")
            self.noise.blit_buffer(bytes(random.getrandbits(8) for _ in range(64 * 64)), colorfmt="luminance", bufferfmt="ubyte")
            self.noise.wrap = "repeat"
            self.noise.mag_filter = self.noise.min_filter = "nearest"
            vw, vh, buf = 32, 24, bytearray()  # vignette: transparent in the middle, dark in the corners
            for j in range(vh):
                for i in range(vw):
                    dx, dy = (i + .5) / vw * 2 - 1, (j + .5) / vh * 2 - 1
                    d = (dx * dx + dy * dy) / 2
                    buf += bytes((0, 0, 0, int(255 * .8 * d * d)))
            self.vig = Texture.create(size=(vw, vh), colorfmt="rgba")
            self.vig.blit_buffer(bytes(buf), colorfmt="rgba", bufferfmt="ubyte")
            self.vig.mag_filter = self.vig.min_filter = "linear"
        except Exception:  # the effects are optional: the picture itself must always work
            print(traceback.format_exc(), flush=True)
            self.noise = self.vig = None
        col = (.75, 1, .75, 1)

        def lab(size=14, **kw):
            lb = Label(font_size=sp(size), bold=True, color=col, size_hint=(None, None), **kw)
            lb.bind(texture_size=lambda i, sz: setattr(i, "size", sz))
            self.add_widget(lb)
            return lb
        self.rec, self.cam, self.clk = lab(text="REC"), lab(), lab()
        self.msg = Label(font_size=sp(18), bold=True, color=col, halign="center", valign="middle")
        self.msg.bind(size=lambda i, sz: setattr(i, "text_size", sz))
        self.add_widget(self.msg)
        self.bind(pos=self.redraw, size=self.redraw)

    @staticmethod
    def _new_tex(w, h):
        t = Texture.create(size=(w, h), colorfmt="rgb")
        t.mag_filter = t.min_filter = "linear"  # smooth enlargement hides the JPEG blocks ("nearest" = chunky pixels)
        t.flip_vertical()
        return t

    def set_rgb(self, w, h, rgb):
        if self.tex is None or self.alt is None or tuple(self.tex.size) != (w, h) or tuple(self.alt.size) != (w, h):
            self.tex, self.alt = self._new_tex(w, h), self._new_tex(w, h)  # first picture (or a new size): nothing to fade from
            self.alt.blit_buffer(rgb, colorfmt="rgb", bufferfmt="ubyte")
            self.t_new = 0
        else:
            self.tex, self.alt = self.alt, self.tex  # the shown picture becomes the "old" one, the new one goes in the spare
            self.t_new = time.time() if CAM_BLEND > 0 else 0
        self.tex.blit_buffer(rgb, colorfmt="rgb", bufferfmt="ubyte")
        self.redraw()

    def step(self):
        """Called every frame: while a new picture is fading in, redraw at ~30 fps so the fade is smooth."""
        now = time.time()
        if self.t_new and self.tex is not None and now - self.t_new < CAM_BLEND / 1000 + .04 and now - self._drawn > .028:
            self.redraw()

    def set_info(self, cam="", note="", blink=True):
        self.cam.text, self.msg.text, self.blink = cam, note, blink
        self.clk.text = time.strftime("%H:%M:%S")
        self.redraw()

    def grain(self, x, y, w, h, a):
        """Film grain / static: the noise tile, tiled over the area and moved to a random spot every time."""
        if self.noise is None:
            return
        g, u, v = dp(2.2) * 64, random.random(), random.random()
        Color(1, 1, 1, a)
        Rectangle(texture=self.noise, pos=(x, y), size=(w, h), tex_coords=(u, v, u + w / g, v, u + w / g, v + h / g, u, v + h / g))

    def band(self, x, y, w, h, f0, f1, du):
        """The picture's strip from f0 to f1 (0 = bottom, 1 = top), pushed sideways by du (a share of the width)."""
        t = self.tex.tex_coords  # corners: bottom-left, bottom-right, top-right, top-left
        lo = [t[0] + (t[6] - t[0]) * f0, t[1] + (t[7] - t[1]) * f0, t[2] + (t[4] - t[2]) * f0, t[3] + (t[5] - t[3]) * f0]
        hi = [t[0] + (t[6] - t[0]) * f1, t[1] + (t[7] - t[1]) * f1, t[2] + (t[4] - t[2]) * f1, t[3] + (t[5] - t[3]) * f1]
        s = (t[2] - t[0]) * du
        Rectangle(texture=self.tex, pos=(x, y + h * f0), size=(w, h * (f1 - f0)),
                  tex_coords=(lo[0] + s, lo[1], lo[2] + s, lo[3], hi[2] + s, hi[3], hi[0] + s, hi[1]))

    def redraw(self, *a):
        c = self.canvas.before
        c.clear()
        self.rec.pos = (self.x + dp(34), self.top - dp(30))
        self.cam.pos = (self.right - self.cam.width - dp(12), self.top - dp(30))
        self.clk.pos = (self.x + dp(12), self.y + dp(10))
        now = self._drawn = time.time()
        with c:
            Color(.02, .05, .03, 1)
            Rectangle(pos=self.pos, size=self.size)
            if self.tex is None:
                self.grain(self.x, self.y, self.width, self.height, .32)  # no picture: static
            else:
                tw, th = self.tex.size
                k = min(self.width / tw, self.height / th)
                w, h = tw * k, th * k
                x, y = self.x + (self.width - w) / 2, self.y + (self.height - h) / 2
                sx = sin(now * 1.9) * dp(1.4) + (random.random() - .5) * dp(.9)  # hand shake
                sy = sin(now * 1.3 + 1) * dp(1.1) + (random.random() - .5) * dp(.9)
                b = .88 + .12 * random.random()  # exposure flicker
                Color(b, b, b, 1)
                p = min(1., (now - self.t_new) / (CAM_BLEND / 1000)) if self.t_new else 1.
                if p < 1 and self.alt is not None:  # the old picture underneath, the new one fading in on top
                    Rectangle(texture=self.alt, pos=(x + sx, y + sy), size=(w, h))
                    Color(b, b, b, p)
                Rectangle(texture=self.tex, pos=(x + sx, y + sy), size=(w, h))
                Color(1, 1, 1, .17)  # ghost: a faint copy beside the picture, like a smeared tape
                Rectangle(texture=self.tex, pos=(x + sx + dp(2.6), y + sy), size=(w, h))
                if self.glitch and now > self.glitch[0]:
                    self.glitch = None
                elif not self.glitch and random.random() < .008:  # about every 4 s: a tracking glitch for a moment
                    f0 = random.random() * .8
                    self.glitch = (now + .12 + random.random() * .2, f0, f0 + .06 + random.random() * .14, (random.random() - .5) * .18)
                if self.glitch:
                    _, f0, f1, du = self.glitch
                    Color(b, b, b, 1)
                    self.band(x + sx, y + sy, w, h, f0, min(1, f1), du)
                    self.grain(x, y + h * f0, w, h * (min(1, f1) - f0), .5)
                bar = (now % 6) / 6  # slow bright bar rolling down the picture
                Color(1, 1, 1, .045)
                Rectangle(pos=(x, y + (h - h * .16) * (1 - bar)), size=(w, h * .16))
                self.grain(x, y, w, h, .1)
                if self.vig is not None:
                    Color(1, 1, 1, 1)
                    Rectangle(texture=self.vig, pos=(x, y), size=(w, h))
                Color(0, 0, 0, .14)  # scanlines (light, so the colours stay clean)
                yy = y
                while yy < y + h:
                    Rectangle(pos=(x, yy), size=(w, dp(1.2)))
                    yy += dp(4)
            if self.blink:
                Color(1, .15, .15, 1)
                Ellipse(pos=(self.x + dp(14), self.top - dp(26)), size=(dp(14), dp(14)))


def track_list():
    """(killer themes, last-man themes) found in the tracks folder."""
    allf = audio_files()
    return allf, allf  # every song can be a killer theme and a last-man theme


# ---------- satellite map (optional: needs `mapview` in buildozer requirements) ----------
SAT_URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
try:
    from kivy_garden.mapview import MapView, MapSource, MapMarker, MapLayer
    HAVE_MAP, MAP_ERR = True, ""
except Exception as _e:
    HAVE_MAP, MAP_ERR = False, repr(_e)


_LBL = {}


def label_tex(text, size):
    """Text texture for a map label, made once per (text, size). The map layers redraw on every pan/zoom frame, and
    building a fresh CoreLabel texture for every dot every time was one of the main reasons the map felt laggy."""
    t = _LBL.get((text, size))
    if t is None:
        if len(_LBL) > 300:
            _LBL.clear()
        lab = CoreLabel(text=text, font_size=size, bold=True)
        lab.refresh()
        t = _LBL[(text, size)] = lab.texture
    return t


def area_ring(a, step=10):
    """Points (lat, lon) around the edge of the play-area circle."""
    la, lo, r = a["la"], a["lo"], a["r"]
    dla = r / 111320.0
    dlo = r / (111320.0 * max(.01, cos(radians(la))))
    return [(la + dla * cos(radians(d)), lo + dlo * sin(radians(d))) for d in range(0, 360, step)]


if HAVE_MAP:
    class AreaLayer(MapLayer):
        """Draws the play-area boundary on top of the map."""
        area = None

        def reposition(self):
            mv = self.parent
            self.canvas.clear()
            if not (mv and self.area):
                return
            pts = []
            for la, lo in area_ring(self.area):
                pts += list(mv.get_window_xy_from(la, lo, mv.zoom))
            with self.canvas:
                Color(*RED_T)
                Line(points=pts, width=dp(2), close=True)

    class PingLayer(MapLayer):
        """The killer's survivor pings: dots that never fade, each labelled with name, ping number and when it was used."""
        pings = None

        def reposition(self):
            mv = self.parent
            self.canvas.clear()
            if not (mv and self.pings):
                return
            with self.canvas:
                for p in self.pings:
                    for q in p["pts"]:
                        if q.get("la") is None:
                            continue
                        x, y = mv.get_window_xy_from(q["la"], q["lo"], mv.zoom)
                        Color(*(RED_T if q.get("down") else AMBER))
                        Ellipse(pos=(x - dp(8), y - dp(8)), size=(dp(16), dp(16)))
                        Color(0, 0, 0, 1)
                        Line(circle=(x, y, dp(8)), width=dp(1.2))
                        tex = label_tex("%s  #%d  %s" % (q["n"], p["n"], fmt_t(p["t"])), sp(13))
                        Color(0, 0, 0, .7)
                        Rectangle(pos=(x + dp(10), y - tex.height / 2 - dp(2)), size=(tex.width + dp(8), tex.height + dp(4)))
                        Color(1, 1, 1, 1)
                        Rectangle(texture=tex, pos=(x + dp(14), y - tex.height / 2), size=tex.size)

    class LiveLayer(MapLayer):
        """The other side's live position during the last-survivor reveal: one red dot with a name label."""
        pt = None  # (lat, lon, label[, opacity]) or None

        def reposition(self):
            mv = self.parent
            self.canvas.clear()
            if not (mv and self.pt):
                return
            la, lo, label = self.pt[:3]
            a = self.pt[3] if len(self.pt) > 3 else 1.0  # the tracker's dot fades out
            x, y = mv.get_window_xy_from(la, lo, mv.zoom)
            with self.canvas:
                Color(RED_T[0], RED_T[1], RED_T[2], a)
                Ellipse(pos=(x - dp(10), y - dp(10)), size=(dp(20), dp(20)))
                Color(1, 1, 1, a)
                Line(circle=(x, y, dp(10)), width=dp(1.6))
                tex = label_tex(label, sp(14))
                Color(0, 0, 0, .75 * a)
                Rectangle(pos=(x + dp(14), y - tex.height / 2 - dp(2)), size=(tex.width + dp(8), tex.height + dp(4)))
                Color(1, 1, 1, a)
                Rectangle(texture=tex, pos=(x + dp(18), y - tex.height / 2), size=tex.size)

    class DotsLayer(MapLayer):
        """Plain labelled dots, [{"la", "lo", "label", "col"}]: the decoy's view of the other survivors, and the decoy
        signals on the killer's map."""
        pts = None

        def reposition(self):
            mv = self.parent
            self.canvas.clear()
            if not (mv and self.pts):
                return
            with self.canvas:
                for q in self.pts:
                    x, y = mv.get_window_xy_from(q["la"], q["lo"], mv.zoom)
                    Color(*q["col"])
                    Ellipse(pos=(x - dp(8), y - dp(8)), size=(dp(16), dp(16)))
                    Color(0, 0, 0, 1)
                    Line(circle=(x, y, dp(8)), width=dp(1.2))
                    tex = label_tex(q["label"], sp(13))
                    Color(0, 0, 0, .7)
                    Rectangle(pos=(x + dp(10), y - tex.height / 2 - dp(2)), size=(tex.width + dp(8), tex.height + dp(4)))
                    Color(1, 1, 1, 1)
                    Rectangle(texture=tex, pos=(x + dp(14), y - tex.height / 2), size=tex.size)

    class GenLayer(MapLayer):
        """Generator spots: a 10 m wide ring and a label. Shown on everyone's map (the killer's too) and the host's picker."""
        gens = None  # list of {"la", "lo", "d"}
        progress = True  # label with the repair count (the picker has nothing repaired yet)

        def reposition(self):
            mv = self.parent
            self.canvas.clear()
            if not (mv and self.gens):
                return
            with self.canvas:
                for n, g in enumerate(self.gens, 1):
                    done = g.get("d", 0) >= GEN_STEPS
                    pts = []
                    for la, lo in area_ring({"la": g["la"], "lo": g["lo"], "r": GEN_RADIUS}, 20):
                        pts += list(mv.get_window_xy_from(la, lo, mv.zoom))
                    Color(*(GREEN if done else AMBER))
                    Line(points=pts, width=dp(2), close=True)
                    x, y = mv.get_window_xy_from(g["la"], g["lo"], mv.zoom)
                    Ellipse(pos=(x - dp(6), y - dp(6)), size=(dp(12), dp(12)))
                    txt = ("G%d  %d/%d" % (n, g.get("d", 0), GEN_STEPS)) if self.progress else ("G%d" % n)
                    tex = label_tex(txt, sp(13))
                    Color(0, 0, 0, .7)
                    Rectangle(pos=(x + dp(10), y - tex.height / 2 - dp(2)), size=(tex.width + dp(8), tex.height + dp(4)))
                    Color(1, 1, 1, 1)
                    Rectangle(texture=tex, pos=(x + dp(14), y - tex.height / 2), size=tex.size)

    class PickMap(MapView):
        """Map where a tap (not a drag) calls on_pick(lat, lon)."""
        on_pick = None

        def on_touch_down(self, t):
            self._t0 = t.pos
            return super().on_touch_down(t)

        def on_touch_up(self, t):
            r = super().on_touch_up(t)
            # Kivy delivers a grabbed touch's "up" twice (normal pass + grab pass): handle each touch only once,
            # otherwise one tap placed two generators on the same spot.
            if getattr(self, "_done_uid", None) == t.uid:
                return r
            self._done_uid = t.uid
            p0 = getattr(self, "_t0", None)
            if self.on_pick and p0 and self.collide_point(*t.pos) \
                    and abs(t.x - p0[0]) < dp(8) and abs(t.y - p0[1]) < dp(8):
                try:
                    self.on_pick(*self.get_latlon_at(t.x - self.x, t.y - self.y, self.zoom))  # widget-local, not window, coords
                except Exception:
                    print(traceback.format_exc(), flush=True)
            return r


def tile_probe(cb):
    """Download one satellite tile and report what the server really sent (diagnoses bad-tile errors)."""
    def run():
        try:
            import requests
            r = requests.get(SAT_URL.format(z=3, x=2, y=3), timeout=8, headers={"User-Agent": "TagGame/1.0"})
            msg = "Tile test: HTTP %s, %s, %d bytes" % (r.status_code, r.headers.get("content-type", "?"),
                                                        len(r.content))
        except Exception as e:
            msg = "Tile test failed: %s %s" % (type(e).__name__, str(e)[:80])
        Clock.schedule_once(lambda dt: cb(msg))
    threading.Thread(target=run, daemon=True).start()


class MPStream:
    """Plain android.media.MediaPlayer with the same small API as streamplayer.StreamSong (start / set_volume /
    release / done / failed / progress). Opening a long song is slow, so it all happens in its own thread."""

    def __init__(self, path, loop=False):
        self.path, self.loop, self.vol = path, loop, 1.0
        self.mp, self.done, self.failed, self.error, self._rel = None, False, False, "", False

    def start(self, vol):
        self.vol = vol
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        mp = None
        try:
            from jnius import autoclass
            mp = self.mp = autoclass("android.media.MediaPlayer")()
            mp.setDataSource(self.path)
            mp.prepare()
            if self._rel:
                return
            mp.setLooping(bool(self.loop))
            mp.setVolume(self.vol, self.vol)
            mp.start()
            while not self._rel:
                time.sleep(0.3)
                if not mp.isPlaying():
                    self.done = True
                    break
        except Exception:
            self.failed, self.error = True, traceback.format_exc()
            print(self.error, flush=True)
        finally:
            self.mp = None
            if mp is not None:
                for fn in ("stop", "release"):
                    try:
                        getattr(mp, fn)()
                    except Exception:
                        pass

    def set_volume(self, vol):
        self.vol = vol
        try:
            if self.mp is not None:
                self.mp.setVolume(vol, vol)
        except Exception:
            pass

    def progress(self):
        return 1

    def release(self):
        self._rel = True


class StreamPreview:
    """Makes a streaming song (streamplayer.StreamSong) look like a Kivy Sound to the preview code."""

    def __init__(self, sg):
        self.sg, self.loop, self._vol, self._cb, self._ev = sg, False, 1.0, None, None
        self.dead = False  # a released stream can't be started again: the owner must open the song afresh

    @property
    def volume(self):
        return self._vol

    @volume.setter
    def volume(self, v):  # the game lowers the song volume in the final minute, also while it plays
        self._vol = v
        try:
            self.sg.set_volume(v)
        except Exception:
            pass

    def bind(self, on_stop=None, **k):
        self._cb = on_stop

    def play(self):
        self.sg.start(self._vol)
        self._t0, self._checked, self._fell = time.time(), False, isinstance(self.sg, MPStream)
        self._ev = Clock.schedule_interval(self._poll, 0.3)

    def _poll(self, dt):
        if self.dead:
            return False
        sg = self.sg
        broken = sg.failed
        if not broken and not self._fell and not self._checked and time.time() - self._t0 > 3:
            self._checked = True  # same check as the background service: is the speaker really moving?
            broken = sg.progress() <= 0
        if broken and not self._fell:  # streaming doesn't work for this song: play it with MediaPlayer instead
            self._fell = True
            print("preview: streaming failed, using MediaPlayer:", getattr(sg, "error", "silent"), flush=True)
            threading.Thread(target=sg.release, daemon=True).start()
            self.sg = MPStream(sg.path, loop=getattr(sg, "loop", False))  # keep looping if it was a looping song
            self.sg.start(self._vol)
            return
        if sg.done or sg.failed:  # the song ended by itself (or broke)
            if self._ev:
                self._ev.cancel()
            self._ev = None
            if self._cb:
                self._cb(self)

    def stop(self):
        self.dead = True
        if self._ev:
            self._ev.cancel()
            self._ev = None
        threading.Thread(target=self.sg.release, daemon=True).start()  # release() waits for threads: not on the UI thread

    unload = stop


def open_preview_sound(path):
    """Open a song for the preview. On Android it is streamed (starts at once, whatever its length); anywhere
    else, or if streaming can't open it, it falls back to Kivy's SoundLoader. Runs in a background thread."""
    try:
        import streamplayer
        import jnius  # noqa: F401  (Android only)
        sg = streamplayer.StreamSong(path, loop=False)
        sg.prepare()
        return StreamPreview(sg)
    except ImportError:
        pass
    except Exception:
        print(traceback.format_exc(), flush=True)
        try:  # streaming can't open it: MediaPlayer plays more kinds of files
            return StreamPreview(MPStream(path, loop=False))
        except Exception:
            print(traceback.format_exc(), flush=True)
    return SoundLoader.load(path)


def open_game_sound(path):
    """Like open_preview_sound, but the song loops: used when the app plays the in-game song itself
    (the background service is not running, or could not play it). Runs in a background thread."""
    try:
        import streamplayer
        import jnius  # noqa: F401  (Android only)
        sg = streamplayer.StreamSong(path, loop=True)
        sg.prepare()
        return StreamPreview(sg)
    except ImportError:
        pass
    except Exception:
        print(traceback.format_exc(), flush=True)
        try:  # streaming can't open it: MediaPlayer plays more kinds of files
            return StreamPreview(MPStream(path, loop=True))
        except Exception:
            print(traceback.format_exc(), flush=True)
    return SoundLoader.load(path)


class TagApp(App):
    def build(self):
        try:  # keep the screen on during the game (Android only)
            from android.runnable import run_on_ui_thread
            from jnius import autoclass

            @run_on_ui_thread
            def awake():
                autoclass("org.kivy.android.PythonActivity").mActivity.getWindow().addFlags(128)
            awake()
        except Exception:
            pass
        # Every screen is built into self.body, which sits in a scroll view: a screen taller than the phone gets a
        # scrollbar instead of running off the bottom. (Kivy overwrites self.root with build()'s result, so the screens don't use it.)
        self.outer = scroller()
        self.body = BoxLayout(orientation="vertical", padding=[dp(20), dp(24), dp(20), dp(20)], spacing=dp(12),
                              size_hint_y=None)

        def fit(*a):  # as tall as the screen, or taller if the content needs it
            self.body.height = max(self.body.minimum_height, self.outer.height)
        self.body.bind(minimum_height=fit)
        self.outer.bind(height=fit)
        self.outer.add_widget(self.body)
        self.lock = threading.RLock()  # host state is touched by the MQTT thread and the UI thread
        self.S = self.me = self.code = self.tok = None
        self.host, self.off, self.best, self.cur = False, 0, 1e9, None
        self._ctl_lock = threading.Lock()
        self.samples = []  # recent clock-sync samples (time, round trip, offset); the lowest round trip wins
        self.timer = self.status = None
        self.track = self.lm = None
        self._lm_sent = 0
        self.snd = {}
        self._rs = None  # host only: this round's stats (downs, saves, timeline) for the end screen
        self.toks = {}
        self._last = None
        self.fix = None  # latest own GPS fix: (lat, lon, accuracy, local ms)
        self.gps_ok = self._gps_on = False
        self._gps_coarse = False  # location permission is "approximate" only (no ACCESS_FINE_LOCATION)
        self._gps_t0 = self._gps_kick = 0  # when GPS (re)started / last watchdog restart (local ms)
        self._gps_native_ls = None  # keeps the native location listener alive
        self._gps_plyer = False  # True only when our own listener could not be set up
        self._fix_meta = (None, None)  # (provider, speed) of self.fix
        self._gps_n = {"plyer": 0, "native": 0}  # location callbacks received per source
        self._lastknown = None  # (lat, lon): the phone's remembered position, used ONLY to centre maps, never as a fix
        self._gps_info = ""  # system location state read when the listeners were registered
        self._gps_errs = []  # last few GPS start-up problems, shown on screen (logcat is not always at hand)
        self.kpos = None  # latest killer-distance reading (survivors)
        self._down_seen, self._lm_seen, self._ndeaths, self._dc_init = set(), False, 0, False  # death sound bookkeeping
        self.pings = []  # killer: this match's survivor pings [{n, t, pts:[{id, n, la, lo, down}]}]
        self._ping_arm = self._ping_flash = 0
        self._ping_refresh = self.pingbtn = None
        self._kp_t = 0  # when the killer last sent a ping
        self.lpos = None  # last-survivor reveal: the other side's live position {id, la, lo, at}
        self._lp_t = 0  # when we last sent our own live position
        self.tpos, self._tp_t = None, 0  # tracker: the killer's live position {la, lo, at}; killer: when we last sent ours
        self._chk, self._chk_seq = {}, 0  # host only: distance checks waiting for the killer's phone {q: {kind, id, at}}
        self._arms = {}  # two-tap buttons that are armed: key -> (time, button)
        self._toast = None  # (text, until ms, colour): a short result message shown under the status
        self.rad = self.kinfo = None
        self.vmic, self.vhear = "off", True  # voice chat: push-to-talk channel (off/team/all), hear others
        self.song_on, self.song_vol, self.voice_gain, self.tap_mode = True, 1.0, 2.5, False  # sound settings (saved)
        self._ptt_btns, self.ptt_hint = {}, None
        self.cam_share = True  # let caught players watch my camera (only while they do); saved in settings
        self._spec = None  # caught player: the open spectate screen {view, pop, target, got, dark, ping, why}
        self._watchers = {}  # survivor: caught players watching me {id: last ask (host ms)}
        self._bot_watch, self._bot_last = {}, {}  # host: debug bots whose (made-up) camera is being watched
        self._cam_on, self._cam_pv, self._cam_ev, self._cam_hold = False, None, None, 0
        self._dark_n = 0  # pictures in a row that were dark
        self._cam_st = {}  # my camera's auto exposure and last picture sent (reset every time the camera starts)
        self._cam_loop = False  # debug: my own camera is on and I'm watching it (camera test)
        self.camnote = None
        self.load_settings()
        self.held = self._pending = False  # a Talk button is held down / a screen rebuild is waiting
        self.svc = None  # background service (voice, music, notification timer) while we are in a room
        self._svc_playing = False
        try:  # a service left over from an app that was killed would still be in its old room
            from android import AndroidService
            AndroidService("TAG", "Game running").stop()
        except Exception:
            pass
        self._stun_until, self._stunned = None, False  # killer's stun cue (only used when the service isn't running)
        self.genbtn = None  # the "Repair generator" button on a survivor's play screen
        self.decoybtn = None  # the decoy's "send my location" button
        self._decoy_t = 0  # decoy: when we last signalled the killer
        self.dsigs = {}  # killer: the latest decoy signal of each decoy {id: {n, la, lo, at}}
        self.fpos, self._fp_t = {}, 0  # decoy: the other survivors' latest positions {id: {la, lo, down, at}}; others: when we last sent ours
        self._gen_game = None  # the repair minigame that is open, if any
        self.music_err = ""  # why the song isn't playing (shown on the killer's screen)
        self.svc_music_failed = False  # the service reported it can't play the song: the app plays it itself
        self._music_mtime = 0
        self._svc_t0 = 0  # when the service was started (to tell "still starting" from "not running")
        self._dead_fb = False  # the in-app song is playing only because the service never reported in
        self._join_ext = False  # the join timeout was already extended once (still connecting / app was paused)
        self._entered = False  # subscribed to the room topics (the join message can be sent)
        self._state_pkt = None  # host: the last room state we published (an identical one is not sent again)
        self._resumed_at = 0  # when the app last came back from a pause (permission dialogs pause it)
        self._paused = False  # the app is in the background (Android blocks opening the installer from there)
        self._upd_resume = None  # an install waiting for the app to come back to the foreground
        self.net = None  # "server: connected" label on the home screen
        self.zone = None  # "outside the play area" warning label
        self.vol = 1.0  # current song volume (0-1), lowered in the last minute
        self.up = False  # MQTT connection is established
        self._ph = None  # phase last drawn (to spot a round ending)
        self._prev = self._prev_key = self._prev_path = None  # song preview: playing sound / which selector / its file
        self._prev_btns = {}
        self._prev_req = None  # token of the Preview press waiting for its song to open
        self._pv = {}  # song path -> sound that is already opened, so Preview starts at once
        self._pv_loading = set()
        self._load_cbs = {}  # song path -> callbacks waiting for its background load
        self._preloaded = False  # in-game songs already queued for loading this round
        Window.bind(on_keyboard=self.on_key)  # Android back button
        self.connect()  # connect at launch so Host/Join don't wait for DNS + TCP + handshake
        self.home()
        Clock.schedule_interval(self.tick, 0.05)
        self.add_fps()
        Clock.schedule_interval(self.resync, 10)  # keep every phone's clock offset fresh for the whole game
        return self.outer

    # ---------- FPS counter ----------
    def add_fps(self):
        """Small counter in the top-right corner, on top of every screen. It takes no touches."""
        lb = Label(text="", font_size=sp(11), color=MUTED, size_hint=(None, None), size=(dp(64), dp(18)),
                   halign="right", valign="middle")
        lb.text_size = lb.size

        def place(*a):
            lb.pos = (Window.width - lb.width - dp(6), Window.height - lb.height - dp(3))

        def update(dt):
            lb.text = "%d FPS" % round(Clock.get_fps())
            place()
        Window.add_widget(lb)
        Window.bind(size=place)
        place()
        Clock.schedule_interval(update, 0.5)

    # ---------- networking ----------
    def hnow(self):
        return ms() + self.off

    def pub(self, topic, obj, retain=False, force=False):
        if not self.code or not self.c:  # we already left the room: a late timer (e.g. a clock-sync ping) has nowhere to go
            return
        if topic == "/m":
            topic = wire.route(obj)  # a message for one player goes to that player's own topic only
        pkt = wire.encode(obj, state=topic == "/state")
        if topic == "/state":
            if pkt == self._state_pkt and not force:  # nothing changed since the last one: the broker already holds it
                return
            self._state_pkt = pkt
        self.c.publish(PFX + self.code + topic, pkt, qos=wire.qos(obj), retain=retain)

    def send(self, **m):
        m["id"] = self.me
        self.pub("/h", m)

    def connect(self):
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

        def on_connect(c, u, f, rc, p):
            try:
                if rc != 0:
                    return show_error("MQTT connect refused: %s" % rc)
                self.up = True
                if self.code:  # user already picked a room while we were connecting (or we reconnected)
                    Clock.schedule_once(lambda dt: self.enter_room())
            except Exception:
                show_error(traceback.format_exc())

        def on_disconnect(c, u, *a):
            self.up = False

        def on_message(c, u, msg):
            try:
                if "/cam/" in msg.topic:  # a live camera picture (binary, not JSON) of the player being watched
                    return self.on_cam_raw(msg.topic.rsplit("/", 1)[-1], msg.payload)
                m = wire.decode(msg.payload)
                if m is None:  # empty (a wiped retained state) or not ours: ignore
                    return
                kind = "m" if "/u/" in msg.topic else msg.topic.split("/")[-1]  # /u/<me> = addressed to me, same handlers as /m
                if kind == "h" and self.host:
                    # host logic runs right here on the MQTT thread, so joins, clock-sync pings and
                    # game actions are handled even while the app is in the background (the Kivy
                    # clock is paused there)
                    with self.lock:
                        if self.S and self.host:  # we may have just left the room
                            self.host_handle(m)
                    return
                Clock.schedule_once(lambda dt: self.on_msg(kind, m))
            except Exception:
                show_error(traceback.format_exc())

        self.c.on_connect, self.c.on_message = on_connect, on_message
        self.c.on_disconnect = on_disconnect
        self.c.connect_async(BROKER, 1883, keepalive=30)
        self.c.loop_start()

    def enter_room(self):
        c = self.c
        self._entered = True
        c.subscribe([(PFX + self.code + "/state", 1), (PFX + self.code + "/m", 1),
                     (PFX + self.code + "/u/" + self.me, 1)])  # /u/<me>: messages addressed to this phone only
        if self.host:
            c.subscribe(PFX + self.code + "/h", 1)
            for b in self.dbg_bots() if self.S else []:  # debug bots also get their own addressed messages (watch)
                c.subscribe(PFX + self.code + "/u/" + b, 1)
            self.pub_state(force=True)
        Clock.schedule_once(self.joined)

    def joined(self, dt):
        self.send(t="join", n=self.pname)
        self.sync_burst(10, 0.2)

    def sync_burst(self, n, gap):
        """NTP-style clock sync: n pings to the host. The host's clock IS the game clock, so it never syncs."""
        if self.host:
            self.off, self.best = 0, 0
            return
        for i in range(n):
            Clock.schedule_once(lambda dt: self.send(t="ping", t0=ms()) if self.code else None, i * gap)

    def resync(self, dt):
        if self.code and not self.host:
            self.sync_burst(4, 0.25)

    def on_msg(self, kind, m):
        if not self.code:  # we already left the room: ignore stragglers
            return
        if kind == "state":
            if not self.host:  # the host's own state object is authoritative; never replace it
                self.S = m
            self.sync_service()
            try:
                self.death_check()
            except Exception:  # a sound or flash problem must never take the game down
                print(traceback.format_exc(), flush=True)
            with self.lock:
                key = json.dumps(self.S, sort_keys=True)
            if key == self._last:  # nothing changed: don't rebuild the screen under the user's finger
                return
            self._last = key
            if self.held:  # don't destroy the Talk button while it is being held
                self._pending = True
                return
            return self.render()
        if m.get("t") == "kpos":
            return self.on_kpos(m)
        if m.get("t") == "lpos":
            return self.on_lpos(m)
        if m.get("t") == "tpos":
            return self.on_tpos(m)
        if m.get("t") == "sping":
            return self.on_sping(m)
        if m.get("t") == "spos":
            return self.on_spos(m)
        if m.get("t") == "closed":  # the host left, so the room is gone
            return self.room_closed()
        if m.get("t") == "watch" and self.host and ((self.S or {}).get("players", {}).get(m.get("to")) or {}).get("bot"):
            self._bot_watch[m["to"]] = ms()  # debug: somebody watches a fake player; the host makes up its picture
            return
        if m.get("to") != self.me:
            return
        if m["t"] == "pong":
            if self.host:
                return
            t1 = ms()
            rtt = t1 - m["t0"]
            if not 0 <= rtt < 3000:
                return
            smp = [x for x in self.samples if t1 - x[0] < 120000]  # forget samples older than 2 minutes (clock drift)
            smp.append((t1, rtt, m["th"] + rtt / 2 - t1))
            self.samples = smp = smp[-24:]
            fast = sorted(smp, key=lambda x: x[1])[:4]  # the fastest round trips have the least delay error
            off = sum(x[2] for x in fast) / len(fast)  # averaging a few of them cancels out most of the rest
            moved = abs(off - self.off)
            self.best, self.off = fast[0][1], off
            if moved > 2 and self.svc:  # the background service keeps its own copy of the offset
                self.write_ctl()
        elif m["t"] == "tok":
            self.tok = m["tok"]
            self.render()
        elif m["t"] == "chk":
            self.on_chk(m)
        elif m["t"] == "sres":
            self.on_sres(m)
        elif m["t"] == "dsig":
            self.on_dsig(m)
        elif m["t"] == "fpos":
            self.on_fpos(m)
        elif m["t"] == "watch":
            self.on_watch(m)
        elif m["t"] == "wstat":
            sp = self._spec
            if sp and sp["target"] == m.get("from"):
                sp["why"] = m.get("why")

    # ---------- radar (GPS) ----------
    def start_gps(self):
        """Ask for every permission the game needs (location + camera for the QR scanner), then start GPS.
        Safe to call repeatedly: it asks again until location is granted."""
        if self.gps_ok:
            return
        try:
            from android.permissions import Permission, request_permissions, check_permission
        except ImportError:  # not on Android
            return self._gps_begin()
        wanted = [Permission.ACCESS_FINE_LOCATION, Permission.ACCESS_COARSE_LOCATION, Permission.CAMERA,
                  Permission.RECORD_AUDIO,
                  getattr(Permission, "POST_NOTIFICATIONS", "android.permission.POST_NOTIFICATIONS")]

        def done(perms, grants):
            try:
                ok = check_permission(Permission.ACCESS_FINE_LOCATION) or check_permission(
                    Permission.ACCESS_COARSE_LOCATION)
            except Exception:
                ok = bool(grants and any(grants))
            if ok:
                Clock.schedule_once(lambda dt: self._gps_begin())
        try:
            request_permissions(wanted, done)
        except Exception:
            print(traceback.format_exc(), flush=True)

    def on_start(self):
        Clock.schedule_once(lambda dt: self.start_gps(), 0.5)  # after the first frame, so the dialog can show
        Clock.schedule_once(lambda dt: self.check_update(False), 6)  # look for a newer build (on the home screen only)

    # ---------- auto update (GitHub Releases, see updater.py / UPDATER.md) ----------
    def check_update(self, manual=True, *a):
        if UPDATE_REPO == "OWNER/REPO":
            if manual:
                self.info_popup("Updates", "The update source is not set up yet (UPDATE_REPO in main.py).")
            return
        if not manual and self.code:  # never interrupt a room
            return
        if getattr(self, "_upd_busy", False):
            return
        self._upd_busy = True

        def run():
            try:
                import updater
                rel = updater.latest(UPDATE_REPO)
                err = None
            except Exception as e:
                rel, err = None, "%s: %s" % (type(e).__name__, str(e)[:160])
                print(traceback.format_exc(), flush=True)
            Clock.schedule_once(lambda dt: self._update_checked(rel, err, manual))
        threading.Thread(target=run, daemon=True).start()

    def pending_update(self):
        """A finished download that is newer than this build but not installed yet: {"build", "path", "size"} or None."""
        try:
            import updater
            return updater.pending(os.path.join(updater.download_dir(), UPDATE_APK), BUILD)
        except Exception:  # not on Android
            return None

    def _update_checked(self, rel, err, manual):
        self._upd_busy = False
        if self.code and not manual:  # never interrupt a room
            return
        pend = self.pending_update()
        if pend and (err or not rel or rel["build"] <= pend["build"]):
            # the newest build is already on the phone (or we are offline): just install it
            rel = rel if rel and rel["build"] == pend["build"] else {
                "build": pend["build"], "size": pend["size"], "notes": "", "page": None, "url": None}
            return self.update_popup(rel, pend["path"])
        if err:
            return self.info_popup("Updates", "Could not check for updates.\n" + err) if manual else None
        if not rel or rel["build"] <= BUILD:
            return self.info_popup("Updates", "You have the newest version (build %d)." % BUILD) if manual else None
        self.update_popup(rel)

    def info_popup(self, title, text):
        box = BoxLayout(orientation="vertical", spacing=dp(10), padding=[dp(6), dp(10), dp(6), dp(6)])
        pop = popup(title, box, size_hint=(.9, None), height=dp(250))
        box.add_widget(L(text, 15, MUTED, align="center"))
        box.add_widget(B("OK", lambda b: pop.dismiss(), kind="secondary"))
        pop.open()

    def update_popup(self, rel, path=None):
        """path = an APK of this build that is already downloaded: offer to install it instead of downloading again."""
        box = BoxLayout(orientation="vertical", spacing=dp(10), padding=[dp(6), dp(10), dp(6), dp(6)])
        pop = popup("Update ready to install" if path else "Update available", box, size_hint=(.92, None),
                    height=dp(420))
        mb = rel["size"] / 1048576.0
        notes = (rel.get("notes") or "")[:300]
        if path:
            msg = L("Build %d is already downloaded (you have build %d)%s, but it is not installed yet.%s" % (
                rel["build"], BUILD, ", %.0f MB" % mb if mb else "", ("\n\n" + notes) if notes else ""),
                15, MUTED, align="center")
        else:
            msg = L("Build %d is out (you have build %d)%s.%s" % (rel["build"], BUILD, ", %.0f MB" % mb if mb else "",
                                                              ("\n\n" + notes) if notes else ""), 15, MUTED, align="center")
        status = L("", 14, AMBER, align="center")
        st = {"mode": "install" if path else "update", "cancel": False, "path": path}

        def on_go(b):
            if st["mode"] == "page":
                self._open_page(rel.get("page") or rel.get("url"))
            elif st["mode"] == "install":
                self.install_apk(st["path"], status, go, st)
            else:
                self.do_update(rel, status, go, later, pop, st)
        go = B("Install now" if path else "Update now", on_go, kind="good")
        later = B("Later", lambda b: pop.dismiss(), kind="secondary")
        pop.bind(on_dismiss=lambda *x: st.update(cancel=True))
        for w in (msg, status, go, later):
            box.add_widget(w)

        def fit(*a):  # grow with the text (error lines etc.) so nothing spills over the title
            h = sum(c.height for c in box.children) + box.spacing * (len(box.children) - 1) + box.padding[1] + box.padding[3]
            pop.height = min(h + dp(70), Window.height * .9)
        for w in (msg, status):
            w.bind(height=fit)
        Clock.schedule_once(fit, 0)
        pop.open()
        # ask for "install unknown apps" right away, so the download only has to happen once
        try:
            import updater
            if not updater.can_install():
                status.text = "Allow installs from TAG in the settings that just opened, then come back and press %s." % (
                    "Install now" if path else "Update now")
                updater.ask_permission()
        except ImportError:  # not on Android
            pass
        except Exception:
            print(traceback.format_exc(), flush=True)

    def do_update(self, rel, status, go, later, pop, st):
        try:  # still not allowed? ask again BEFORE downloading, so nothing is downloaded for nothing
            import updater
            if not updater.can_install():
                status.text = "Allow installs from TAG in the settings that just opened, then press Update now again."
                return updater.ask_permission()
        except ImportError:
            pass
        except Exception:
            print(traceback.format_exc(), flush=True)
        go.disabled = True
        status.text = "Downloading..."
        later.text = "Cancel"
        st["cancel"] = False

        def prog(done, total):
            if total:
                Clock.schedule_once(lambda dt: setattr(status, "text", "Downloading... %d%%" % (100 * done // total)))

        def fail(e):
            st["mode"] = "page"
            status.text = "Failed: %s" % str(e)[:140]
            go.text, go.disabled = "Open download page", False

        def run():
            try:
                import updater
                path = os.path.join(updater.download_dir(), UPDATE_APK)
                updater.download(rel["url"], path, prog, lambda: st["cancel"], meta={"build": rel["build"]})
                st["path"] = path

                def done(dt):
                    later.text = "Later"
                    self.install_apk(path, status, go, st)
                Clock.schedule_once(done)  # the installer is opened from the main thread, not from this one
            except ImportError:  # not on Android
                Clock.schedule_once(lambda dt: fail("updating only works on the phone"))
            except Exception as e:
                print(traceback.format_exc(), flush=True)
                if not st["cancel"]:
                    Clock.schedule_once(lambda dt, e=e: fail(e))
        threading.Thread(target=run, daemon=True).start()

    def install_apk(self, path, status, go, st):
        """Open the system installer for a downloaded APK. Android refuses to open it from a backgrounded app (it just
        never appears), so if TAG is in the background the installer waits and opens as soon as TAG is back."""
        if self._paused:
            self._upd_resume = lambda: self.install_apk(path, status, go, st)
            status.text = "Download finished. The installer opens as soon as you come back to TAG."
            go.disabled = True
            return
        st["mode"], go.text, go.disabled = "install", "Install now", False  # stays pressable: a second try if no dialog showed
        try:
            import updater
            res = updater.install(path)
        except Exception as e:
            print(traceback.format_exc(), flush=True)
            st["mode"] = "page"
            status.text = "Failed: %s" % str(e)[:140]
            go.text = "Open download page"
            return
        if res == "permission":
            status.text = "Allow installs from TAG in the settings that just opened, then press Install now."
        else:
            status.text = ("Installing... confirm in the system dialog. "
                           "If nothing appeared, press Install now again.\n" + updater.diagnose(path))

    def _open_page(self, url):
        try:
            import updater
            updater.open_page(url)
        except Exception:
            print(traceback.format_exc(), flush=True)

    def on_stop(self):
        if self.svc:
            try:
                self.svc.stop()
            except Exception:
                print(traceback.format_exc(), flush=True)

    def on_pause(self):
        self._paused = True
        return True

    def on_resume(self):  # e.g. back from system settings after enabling location
        self._paused = False
        self._resumed_at = time.time()
        if self.gps_ok:
            self._gps_restart()  # e.g. precise location was just allowed in the system settings
        self.start_gps()
        cb, self._upd_resume = self._upd_resume, None
        if cb:  # an update finished downloading while TAG was in the background: open the installer now
            Clock.schedule_once(lambda dt: cb(), 0.6)
        return True

    def _gps_begin(self):
        if self._gps_on:
            return
        self._gps_on = True
        self._gps_t0 = ms()
        try:
            from android.permissions import Permission, check_permission
            self._gps_coarse = not check_permission(Permission.ACCESS_FINE_LOCATION)
        except Exception:
            self._gps_coarse = False
        # Our own listener is the main source: it knows each fix's age, speed and provider. plyer is only the
        # fallback, because running both fed every position in twice, the second time without any of that.
        if not self._gps_native():
            try:
                from plyer import gps
                gps.configure(on_location=self.on_loc, on_status=lambda *a, **k: None)
                gps.start(minTime=GPS_MIN_TIME, minDistance=0)
                self._gps_plyer = True
            except Exception as _e:  # radar just stays off; the game still works
                print(traceback.format_exc(), flush=True)
                self._gps_err("plyer start: %s: %s" % (type(_e).__name__, _e))
                self.gps_ok = self._gps_on = False
                return
        self.gps_ok = True
        print("GPS: started (precise permission: %s)" % (not self._gps_coarse), flush=True)
        Clock.schedule_interval(self._gps_watch, 5)

    def _gps_native(self):
        """Register for location updates. Every provider is tried on its own, so a refused one (e.g. 'gps' when only
        approximate location is allowed) only skips itself. Returns False if this isn't possible (not Android)."""
        try:
            from jnius import autoclass, PythonJavaClass, java_method
            from android.runnable import run_on_ui_thread
        except Exception as e:  # not on Android
            self._gps_err("native GPS unavailable: %s" % str(e)[:70])
            return False
        try:
            outer = self
            clock = autoclass("android.os.SystemClock")
            sdk = autoclass("android.os.Build$VERSION").SDK_INT

            def deliver(loc, src):
                age = max(0, (clock.elapsedRealtimeNanos() - loc.getElapsedRealtimeNanos()) // 1000000)
                outer.on_loc(lat=loc.getLatitude(), lon=loc.getLongitude(),
                             accuracy=loc.getAccuracy() if loc.hasAccuracy() else None,
                             speed=loc.getSpeed() if loc.hasSpeed() else None,
                             provider=loc.getProvider(), age=age, src=src)

            class _Listener(PythonJavaClass):
                __javainterfaces__ = ["android/location/LocationListener"]
                __javacontext__ = "app"

                @java_method("(Landroid/location/Location;)V")
                def onLocationChanged(self, loc):
                    try:
                        deliver(loc, "native")
                    except Exception:
                        print(traceback.format_exc(), flush=True)

                # Android 12+ hands over fixes as a list (several at once when the phone batches them)
                @java_method("(Ljava/util/List;)V", name="onLocationChanged")
                def onLocationBatch(self, locs):
                    try:
                        from jnius import cast
                        for i in range(locs.size()):
                            deliver(cast("android.location.Location", locs.get(i)), "native")
                    except Exception:
                        print(traceback.format_exc(), flush=True)

                @java_method("(I)V")
                def onFlushComplete(self, code):
                    pass

                @java_method("(Ljava/lang/String;)V")
                def onProviderEnabled(self, p):
                    pass

                @java_method("(Ljava/lang/String;)V")
                def onProviderDisabled(self, p):
                    pass

                @java_method("(Ljava/lang/String;ILandroid/os/Bundle;)V")
                def onStatusChanged(self, p, st, extras):
                    pass

            class _Once(PythonJavaClass):  # LocationManager.getCurrentLocation: one fix as soon as possible (Android 11+)
                __javainterfaces__ = ["java/util/function/Consumer"]
                __javacontext__ = "app"

                @java_method("(Ljava/lang/Object;)V")
                def accept(self, loc):
                    try:
                        if loc is None:
                            return
                        from jnius import cast
                        deliver(cast("android.location.Location", loc), "current")
                    except Exception as e:
                        outer._gps_err("one-shot: %s" % str(e)[:70])
                        print(traceback.format_exc(), flush=True)

            act = autoclass("org.kivy.android.PythonActivity").mActivity
            lm = act.getSystemService(autoclass("android.content.Context").LOCATION_SERVICE)
            now_ms = autoclass("java.lang.System")
            once = self._gps_once = _Once()
            old, self._gps_native_ls = self._gps_native_ls, _Listener()
            ls = self._gps_native_ls

            def request(prov):
                # Android 12+: the old call asks only for "balanced power" accuracy, which newer phones take
                # literally (coarse, slow updates). Ask for high accuracy explicitly.
                if sdk >= 31:
                    try:
                        b = autoclass("android.location.LocationRequest$Builder")(int(GPS_MIN_TIME))
                        b.setQuality(100)  # QUALITY_HIGH_ACCURACY
                        b.setMinUpdateIntervalMillis(int(GPS_MIN_TIME // 2))
                        b.setMaxUpdateDelayMillis(0)  # no batching: every fix as soon as it exists
                        lm.requestLocationUpdates(prov, b.build(), act.getMainExecutor(), ls)
                        return
                    except Exception as e:
                        print("GPS high accuracy request %s: %s" % (prov, e), flush=True)
                lm.requestLocationUpdates(prov, int(GPS_MIN_TIME), 0.0, ls)

            @run_on_ui_thread
            def register():
                if old is not None:
                    try:
                        lm.removeUpdates(old)
                    except Exception:
                        pass
                info, best = [], None
                try:
                    info.append("system location %s" % ("ON" if lm.isLocationEnabled() else "OFF"))
                except Exception:
                    pass
                for prov in ("gps", "network", "fused"):  # an unknown or refused provider only skips itself
                    try:
                        on = lm.isProviderEnabled(prov)
                        last = lm.getLastKnownLocation(prov)
                        if last:
                            outer._lastknown = (last.getLatitude(), last.getLongitude())
                            age = int(now_ms.currentTimeMillis() - last.getTime())
                            if 0 <= age < 60000 and (best is None or age < best[0]):
                                acc = last.getAccuracy() if last.hasAccuracy() else None
                                best = (age, last.getLatitude(), last.getLongitude(), acc)
                        info.append("%s %s%s" % (prov, "on" if on else "OFF", ", last-known yes" if last else ""))
                    except Exception as e:
                        info.append("%s ?" % prov)
                    try:
                        request(prov)
                    except Exception as e:
                        print("GPS provider %s skipped: %s" % (prov, e), flush=True)
                        outer._gps_err("%s provider: %s" % (prov, str(e)[:70]))
                if best:  # a position that is under a minute old: use it right away, with its real age
                    outer.on_loc(lat=best[1], lon=best[2], accuracy=best[3], src="lastknown", age=best[0])
                try:  # ask for one fix right now instead of waiting for the regular updates (Android 11+)
                    ex = act.getMainExecutor()
                    for prov in ("fused", "network", "gps"):
                        try:
                            lm.getCurrentLocation(prov, None, ex, once)
                        except Exception as e:
                            print("getCurrentLocation %s: %s" % (prov, e), flush=True)
                except Exception as e:
                    print("getCurrentLocation unavailable: %s" % e, flush=True)
                outer._gps_info = ", ".join(info)
            register()
            return True
        except Exception:
            print(traceback.format_exc(), flush=True)
            return False

    def _gps_err(self, msg):
        if msg not in self._gps_errs:
            self._gps_errs = (self._gps_errs + [msg])[-3:]

    def gps_line(self):
        """One readable line about the phone's GPS state, for the lobby and the play-area map."""
        try:
            from android.permissions import Permission, check_permission
            perm = ("precise" if check_permission(Permission.ACCESS_FINE_LOCATION) else
                    "approximate only" if check_permission(Permission.ACCESS_COARSE_LOCATION) else "NOT GRANTED")
        except Exception:
            perm = "n/a"
        if self.fix:
            age = int((ms() - self.fix[3]) / 1000)
            st = "fix OK, accuracy %s m, %ds ago" % (int(self.fix[2]) if self.fix[2] else "?", age)
        elif self.gps_ok:
            st = "started, no fix yet (%ds)" % ((ms() - self._gps_t0) / 1000)
        else:
            st = "not started"
        extra = "\ncallbacks: " + ", ".join("%s %d" % kv for kv in sorted(self._gps_n.items()))
        if self._gps_info:
            extra += "\n" + self._gps_info
        return "GPS: %s | permission: %s%s%s" % (st, perm, extra,
                                                 ("\n" + "\n".join(self._gps_errs)) if self._gps_errs else "")

    def _gps_restart(self):
        """Register the location listeners again (permission changed, or no fix arrives)."""
        self._gps_t0 = ms()
        try:
            from android.permissions import Permission, check_permission
            self._gps_coarse = not check_permission(Permission.ACCESS_FINE_LOCATION)
        except Exception:
            pass
        if self._gps_plyer:
            try:
                from plyer import gps
                try:
                    gps.stop()
                except Exception:
                    pass
                gps.start(minTime=GPS_MIN_TIME, minDistance=0)
            except Exception:
                print(traceback.format_exc(), flush=True)
        else:
            self._gps_native()

    def _gps_watch(self, dt):
        """Every 5 s: if location is on but no fix has arrived for a while, start the listeners again."""
        if not self.gps_ok or self._paused:
            return
        last = max(self.fix[3] if self.fix else 0, self._gps_t0, self._gps_kick)
        if ms() - last > GPS_STALL_MS:
            self._gps_kick = ms()
            print("GPS: no fix for %d s, restarting listeners" % ((ms() - last) / 1000), flush=True)
            self._gps_restart()

    def on_loc(self, **k):  # called from a Java thread
        src = k.pop("src", "plyer")
        age = int(k.pop("age", 0) or 0)  # ms: a remembered position keeps its real age, so it never looks fresher than it is
        self._gps_n[src] = self._gps_n.get(src, 0) + 1
        la, lo = k.get("lat"), k.get("lon")
        if la is None or lo is None:
            return
        acc = k.get("accuracy")
        provider, speed = k.get("provider"), k.get("speed")
        got = ms() - age  # when the position was measured

        def put(dt):
            old, now = self.fix, ms()
            if src == "lastknown" and old:  # a remembered position never replaces a real one
                return
            prev = (old[3], old[2]) + self._fix_meta if old else None
            if not accept_fix(prev, (got, acc, provider, speed)):
                return
            self._fix_meta = (provider, speed)
            if not old or now - getattr(self, "_gps_logged", 0) > 30000:
                self._gps_logged = now
                print("GPS fix: accuracy %s m" % acc, flush=True)
            self.fix = (la, lo, acc, got)
        Clock.schedule_once(put)

    def fresh_fix(self):
        f = self.fix
        return f if f and ms() - f[3] < 60000 else None

    def on_kpos(self, m):
        if m.get("from") == self.me:
            return
        f = self.fresh_fix()
        self.kpos = {"d": dist_m(f, (m["la"], m["lo"])) if f else None, "at": ms()}
        try:
            me = self.S["players"].get(self.me)
            if me and me["role"] != "killer" and not me["down"]:  # only survivors who can see the radar hear it
                self.play_sfx("radar_beep")
        except Exception:  # a sound problem must never take the game down
            print(traceback.format_exc(), flush=True)

    # ---------- last survivor: live locations ----------
    def lms_left(self, h):
        """Seconds of the live-location reveal still to run (0 = not active). It starts when the last-survivor
        music does and lasts S['lmrev'] seconds."""
        S = self.S
        if not S or S["phase"] != "play" or not S.get("lm"):
            return 0
        return max(0, int(ceil((S["lm_at"] + S.get("lmrev", LMS_REV) * 1000 - h) / 1000))) if h >= S["lm_at"] else 0

    def lms_live(self, h, me):
        """True while this player is one of the two who see each other live: the killer, or the one survivor still up."""
        return bool(me) and self.lms_left(h) > 0 and (me["role"] == "killer" or not me["down"])

    def on_lpos(self, m):
        S = self.S
        if not S or m.get("from") == self.me or m.get("la") is None or m.get("lo") is None:
            return
        if self.lms_live(self.hnow(), S["players"].get(self.me)):
            self.lpos = {"id": m["from"], "la": m["la"], "lo": m["lo"], "at": ms()}

    def lms_tick(self, h, me):
        """Both sides send their own position every couple of seconds while the reveal runs, so each marker follows
        the other player around. Outside the reveal nothing is sent and the old position is forgotten."""
        if not self.lms_live(h, me):
            self.lpos, self._lp_t = None, 0
            return
        f = self.fresh_fix()
        if f and ms() - self._lp_t >= LMS_SHARE_EVERY:
            self._lp_t = ms()
            self.pub("/m", {"t": "lpos", "from": self.me, "la": round(f[0], 6), "lo": round(f[1], 6)})

    # ---------- tracker: the killer, live, fading out ----------
    def trk_left(self, h):
        """Seconds of this player's own tracking still to run (0 = not tracking)."""
        S = self.S
        u = ((S or {}).get("trk") or {}).get(self.me, 0)
        return int(ceil((u - h) / 1000.0)) if S and S["phase"] == "play" and u > h else 0

    def trk_frac(self, h):
        """1 when tracking starts, falling to 0 as it runs out: the dot's opacity."""
        u = (self.S.get("trk") or {}).get(self.me, 0)
        return max(0.0, min(1.0, (u - h) / float(TRACK_MS)))

    def on_tpos(self, m):
        if self.S and m.get("from") != self.me and m.get("la") is not None and m.get("lo") is not None \
                and self.trk_left(self.hnow()):
            self.tpos = {"la": m["la"], "lo": m["lo"], "at": ms()}

    def trk_tick(self, h, me):
        """The killer's phone sends its position every second while any tracker is tracking; a tracker forgets the
        position when its 10 seconds are over."""
        if me["role"] == "killer":
            if any(u > h for u in (self.S.get("trk") or {}).values()):
                f = self.fresh_fix()
                if f and ms() - self._tp_t >= TRACK_EVERY:
                    self._tp_t = ms()
                    self.pub("/m", {"t": "tpos", "from": self.me, "la": round(f[0], 6), "lo": round(f[1], 6)})
        elif not self.trk_left(h):
            self.tpos = None

    def tpos_dist(self):
        f, tp = self.fresh_fix(), self.tpos
        return dist_m(f, (tp["la"], tp["lo"])) if f and tp else None

    def use_track(self, btn):
        S = self.S
        me = S and S["players"].get(self.me)
        if not me or me["cls"] != "tracker" or me["used"] or me["down"] or S["phase"] != "play":
            return
        if self.hnow() < S["rel"]:
            self._toast = ("Wait until the killer is released.", ms() + 4000, AMBER)
            return
        self.arm_tap("track", btn, "TAP AGAIN to track the killer (%d s)" % (TRACK_MS // 1000),
                     lambda: self.send(t="trk_req"))

    # ---------- decoy: sees the other survivors live, and can send its own location to the killer ----------
    def fpos_tick(self, h, me):
        """While a decoy is in the game, every other survivor's phone sends it their position every few seconds
        (downed ones too, flagged). The killer's phone never sends it, and nobody but the decoy keeps these."""
        S = self.S
        if me["role"] == "killer" or me["cls"] == "decoy" or h < S["start"]:
            return
        decoys = [i for i, p in S["players"].items() if p["cls"] == "decoy" and p["role"] == "surv"]
        f = self.fresh_fix()
        if decoys and f and ms() - self._fp_t >= DECOY_VIEW_EVERY:
            self._fp_t = ms()
            for d in decoys:
                self.pub("/m", {"t": "fpos", "to": d, "from": self.me, "down": 1 if me["down"] else 0,
                                "la": round(f[0], 6), "lo": round(f[1], 6)})

    def on_fpos(self, m):
        S = self.S
        me = S and S["players"].get(self.me)
        if not me or me["cls"] != "decoy" or me["role"] != "surv" or S["phase"] != "play" \
                or m.get("la") is None or m.get("lo") is None:
            return
        self.fpos[m["from"]] = {"la": m["la"], "lo": m["lo"], "down": m.get("down", 0), "at": ms()}

    def use_decoy(self, btn):
        S = self.S
        me = S and S["players"].get(self.me)
        if not me or me["cls"] != "decoy" or me["role"] != "surv" or me["down"] or S["phase"] != "play":
            return
        if self.hnow() < S["rel"]:
            self._toast = ("Wait until the killer is released.", ms() + 4000, AMBER)
            return
        if self._decoy_t and ms() - self._decoy_t < DECOY_COOLDOWN:
            return  # the button shows the countdown

        def go():
            f = self.fresh_fix()
            kid = next((k for k, v in S["players"].items() if v["role"] == "killer"), None)
            if not f or kid is None:
                self._toast = ("No GPS fix yet: the killer can't be sent your location.", ms() + 4000, AMBER)
                return
            self._decoy_t = ms()
            self.pub("/m", {"t": "dsig", "to": kid, "from": self.me, "la": round(f[0], 6), "lo": round(f[1], 6)})
            self._toast = ("Signal sent: the killer sees where you are.", ms() + 4000, VIOLET)
        self.arm_tap("decoy", btn, "TAP AGAIN: send your location to the killer", go)

    def decoy_tick(self, S, me):
        """The decoy button's text: not released yet, ready, or the seconds until the next signal."""
        b = self.decoybtn
        if b is None or b.parent is None:
            return
        a = self._arms.get("decoy")
        if a and a[1] is b and ms() - a[0] < 3000:  # armed: keep the "TAP AGAIN" text
            return
        left = int(ceil((DECOY_COOLDOWN - (ms() - self._decoy_t)) / 1000.0)) if self._decoy_t else 0
        if self.hnow() < S["rel"]:
            txt = "Signal the killer - after release"
        elif left > 0:
            txt = "Signal ready in %d s" % left
        else:
            txt = "Send my location to the killer"
        if b.text != txt:
            b.text = txt

    def on_dsig(self, m):
        """Killer: a decoy sent its position. One dot per decoy on the map (the newest), a message and a beep."""
        S = self.S
        me = S and S["players"].get(self.me)
        if not me or me["role"] != "killer" or S["phase"] != "play" or m.get("la") is None or m.get("lo") is None:
            return
        name = (S["players"].get(m["from"]) or {}).get("n", "A decoy")
        self.dsigs[m["from"]] = {"n": name, "la": m["la"], "lo": m["lo"], "at": ms()}
        self._toast = ("%s sent a signal! It is on your map." % name, ms() + 6000, VIOLET)
        try:
            self.play_sfx("radar_beep", 3)
        except Exception:  # a sound problem must never take the game down
            print(traceback.format_exc(), flush=True)

    def map_dots(self):
        """Extra dots for the map screen: the killer sees the decoys' signals, a decoy sees the other survivors."""
        S = self.S
        me = S and S["players"].get(self.me)
        out = []
        if not me or S["phase"] != "play":
            return out
        now = ms()
        if me["role"] == "killer":
            for d in self.dsigs.values():
                out.append({"la": d["la"], "lo": d["lo"], "col": VIOLET,
                            "label": "%s  signal  %s ago" % (d["n"], fmt_t((now - d["at"]) / 1000.0))})
        elif me["cls"] == "decoy":
            for i, d in self.fpos.items():
                p = S["players"].get(i)
                if p and now - d["at"] <= DECOY_VIEW_STALE:
                    out.append({"la": d["la"], "lo": d["lo"], "col": RED_T if d.get("down") else GREEN,
                                "label": p["n"] + ("  (down)" if d.get("down") else "")})
        return out

    # ---------- stun and "I'm caught": the killer's phone checks the distance, nobody confirms anything ----------
    def arm_tap(self, key, btn, armed_text, action):
        """Two-tap guard (like the killer's ping button): the first tap only arms the button for 3 seconds."""
        a = self._arms.get(key)
        if a and a[1] is btn and ms() - a[0] < 3000:
            self._arms.pop(key, None)
            return action()
        self._arms[key] = (ms(), btn)
        normal = btn.text
        btn.text = armed_text

        def back(dt):
            a2 = self._arms.get(key)
            if a2 and a2[1] is btn:  # the second tap never came
                self._arms.pop(key, None)
                btn.text = normal
        Clock.schedule_once(back, 3)

    def my_pos(self):
        f = self.fresh_fix()
        return {"la": round(f[0], 6), "lo": round(f[1], 6)} if f else {"la": None, "lo": None}

    def use_stun(self, btn):
        S = self.S
        me = S and S["players"].get(self.me)
        if not me or me["cls"] != "stunner" or me["used"] or me["down"] or S["phase"] != "play":
            return

        def go():
            self.send(t="stun_req", **self.my_pos())
            btn.text = "Checking distance..."
        self.arm_tap("stun", btn, "TAP AGAIN to stun (killer within %d m)" % STUN_RANGE, go)

    def use_caught(self, btn):
        S = self.S
        me = S and S["players"].get(self.me)
        if not me or me["role"] != "surv" or me["down"] or S["phase"] != "play":
            return

        def go():
            self.send(t="down", **self.my_pos())
            btn.text = "Checking..."
            self._caught_btn = btn
            Clock.schedule_once(lambda dt: setattr(btn, "text", "I'm caught"), 10)  # if nothing came back
        self.arm_tap("caught", btn, "TAP AGAIN: the killer caught me", go)

    def on_chk(self, m):
        """Killer's phone: a survivor says they stunned / were caught at this position. Measure the distance from here
        and answer the host. d is None when either phone has no GPS fix."""
        f = self.fresh_fix()
        d = None
        if f and m.get("la") is not None and m.get("lo") is not None:
            d = int(round(dist_m(f, (m["la"], m["lo"]))))
        self.send(t="chk_res", q=m.get("q"), d=d)

    def on_sres(self, m):
        """The result of a stun / caught check, for the player who asked."""
        k, ok, d = m.get("k"), m.get("ok"), m.get("d")
        if k == "stun":
            if ok:
                self._toast = ("STUN HIT! The killer is stunned.", ms() + 6000, GREEN)
            elif d is not None:
                self._toast = ("Stun missed: the killer is %d m away, it needs %d m or less. You still have it." % (
                    d, STUN_RANGE), ms() + 7000, AMBER)
            else:
                self._toast = ("Stun cancelled: the killer's phone didn't answer. You still have it.",
                               ms() + 7000, AMBER)
        else:
            if not ok:
                self._toast = ("Not caught: the killer is %d m away, it needs %d m or less. Press again if you "
                               "really were caught." % (d, DOWN_RANGE), ms() + 8000, AMBER)
                b = getattr(self, "_caught_btn", None)
                if b is not None:
                    b.text = "I'm caught"

    def lms_dist(self):
        """Metres to the other side's live position, or None if either position is unknown."""
        f, lp = self.fresh_fix(), self.lpos
        return dist_m(f, (lp["la"], lp["lo"])) if f and lp else None

    def vibrate(self, pattern):
        """Vibrate with a [wait, buzz, wait, buzz...] pattern in ms (Android only; the PC has no motor)."""
        try:
            from jnius import autoclass
        except ImportError:
            return
        try:
            act = autoclass("org.kivy.android.PythonActivity").mActivity
            vib = act.getSystemService("vibrator")
            if vib is None or not vib.hasVibrator():
                return
            if autoclass("android.os.Build$VERSION").SDK_INT >= 26:
                vib.vibrate(autoclass("android.os.VibrationEffect").createWaveform(pattern, -1))  # -1 = no repeat
            else:
                vib.vibrate(pattern, -1)
        except Exception:
            print(traceback.format_exc(), flush=True)

    def stun_cue_tick(self, h, me):
        """Killer: sound + vibration when a stun starts and when it ends. While the background service runs it does
        this itself (and it works with the screen off), so this only covers the PC and a phone without the service."""
        if self.svc or me["role"] != "killer":
            self._stun_until, self._stunned = None, False
            return
        until = (self.S.get("stun") or {}).get("until", 0)
        now = h < until
        if self._stun_until is None:  # first look at the game: don't announce a stun that was already running
            pass
        elif until != self._stun_until and now:  # a new stun (a second one while stunned also re-announces)
            self.vibrate(STUN_VIBRATION["start"])
            self.play_sfx("stun_start")
        elif self._stunned and not now:
            self.vibrate(STUN_VIBRATION["end"])
            self.play_sfx("stun_end")
        self._stun_until, self._stunned = until, now

    def play_sfx(self, name, semis=0):
        """Play sfx/<name>.* once, `semis` semitones lower (Android; on the PC it plays at the original pitch).
        On Android it goes through MediaCodec + AudioTrack (the same proven path as the songs) on its own thread;
        elsewhere through Kivy's SoundLoader. A missing or unplayable file is ignored, so a sound problem can
        never break the game."""
        path = sfx_path(name)
        if not path:
            self.sfx_err = "sfx/%s.* not found in the app" % name
            return
        try:
            import streamplayer
            import jnius  # noqa: F401  (Android only)
        except ImportError:
            return self._play_sfx_kivy(name, path)
        threading.Thread(target=self._play_sfx_android, args=(name, path, streamplayer, semis), daemon=True).start()

    def _play_sfx_android(self, name, path, streamplayer, semis=0):
        track = None
        try:
            cache = self.__dict__.setdefault("_sfx_pcm", {})
            with self.__dict__.setdefault("_sfx_lock", threading.Lock()):
                if name not in cache:  # decode the whole (short) file once, then keep the raw audio
                    src = streamplayer.MediaCodecSource(path, loop=False)
                    src.open()
                    parts = []
                    try:
                        while True:
                            blk = src.read()
                            if blk is None:
                                break
                            parts.append(blk)
                        cache[name] = (src.rate, src.ch, b"".join(parts))
                    finally:
                        src.close()
            rate, ch, pcm = cache[name]
            if not pcm:
                raise RuntimeError("decoded 0 bytes from " + os.path.basename(path))
            rate = int(rate * 2 ** (-min(max(semis, 0), DIE_FLOOR) / 12.0))  # lower sample rate = slower and deeper
            from jnius import autoclass
            AudioTrack = autoclass("android.media.AudioTrack")
            cfg = 4 if ch == 1 else 12  # CHANNEL_OUT_MONO / CHANNEL_OUT_STEREO
            size = max(AudioTrack.getMinBufferSize(rate, cfg, 2), len(pcm))  # big enough to hold the whole sound
            track = AudioTrack(3, rate, cfg, 2, size, 1)  # STREAM_MUSIC, 16-bit PCM, MODE_STREAM
            n = track.write(bytearray(pcm), 0, len(pcm))
            if n is None or n <= 0:
                raise RuntimeError("AudioTrack.write returned %s (state %s)" % (n, track.getState()))
            track.setVolume(1.0)
            track.play()
            time.sleep(len(pcm) / float(rate * ch * 2) + 0.3)
            self.sfx_err = ""
        except Exception:
            err = traceback.format_exc()
            print(err, flush=True)
            self.sfx_err = err.strip().splitlines()[-1][:120]
            self._play_sfx_mediaplayer(path)  # second try: plain MediaPlayer (original pitch)
        finally:
            if track is not None:
                for fn in ("stop", "release"):
                    try:
                        getattr(track, fn)()
                    except Exception:
                        pass

    def _play_sfx_mediaplayer(self, path):
        mp = None
        try:
            from jnius import autoclass
            mp = autoclass("android.media.MediaPlayer")()
            mp.setDataSource(path)
            mp.prepare()
            mp.setVolume(1.0, 1.0)
            mp.start()
            time.sleep(mp.getDuration() / 1000.0 + 0.3)
            self.sfx_err = ""
        except Exception:
            err = traceback.format_exc()
            print(err, flush=True)
            self.sfx_err = (getattr(self, "sfx_err", "") + " | MP: " + err.strip().splitlines()[-1])[:200]
        finally:
            if mp is not None:
                for fn in ("stop", "release"):
                    try:
                        getattr(mp, fn)()
                    except Exception:
                        pass

    def _play_sfx_kivy(self, name, path):  # desktop
        cache = self.__dict__.setdefault("_sfx", {})
        s = cache.get(name)
        if s:
            try:
                s.stop()  # restart if it is still sounding from the last update
                s.play()
            except Exception:
                print(traceback.format_exc(), flush=True)
            return
        if name in cache:  # already tried and failed (or loading right now)
            return
        cache[name] = None

        def loaded(snd):
            if snd:
                cache[name] = snd
                try:
                    snd.play()
                except Exception:
                    print(traceback.format_exc(), flush=True)
        self.bg_load(path, loaded)

    # ---------- killer's survivor pings ----------
    def ping_line(self, h):
        n, left = len(self.pings), PING_MAX - len(self.pings)
        if not n:
            return "Survivor pings: %d left, none used yet" % left
        last = self.pings[-1]
        ago = (h - self.S["start"]) / 1000.0 - last["t"]
        return "Survivor pings: %d left. Last one used at %s (%s ago), %d located" % (
            left, fmt_t(last["t"]), fmt_t(ago), sum(1 for q in last["pts"] if q.get("la") is not None))

    def update_ping_btn(self, h):
        b, S = self.pingbtn, self.S
        if not b or not S:
            return
        left = PING_MAX - len(self.pings)
        if left <= 0:
            t = "No pings left"
        elif h < S["rel"]:
            t = "Ping survivors (%d left) - after release" % left
        elif ms() - self._ping_arm < 3000:
            t = "TAP AGAIN to ping all survivors"
        else:
            t = "Ping survivors (%d left)" % left
        if b.text != t:
            b.text = t

    def use_ping(self, *a):
        S = self.S
        me = S and S["players"].get(self.me)
        if not me or me["role"] != "killer" or S["phase"] != "play":
            return
        h = self.hnow()
        if h < S["rel"] or len(self.pings) >= PING_MAX:
            return
        if ms() - self._ping_arm > 3000:  # the first tap only arms it, so a pocket tap can't waste one of the 3
            self._ping_arm = ms()
            return self.update_ping_btn(h)
        self._ping_arm = 0
        n = len(self.pings) + 1
        self.pings.append({"n": n, "t": max(0.0, (h - S["start"]) / 1000.0), "pts": []})
        self.pub("/m", {"t": "sping", "from": self.me, "n": n})
        self.update_ping_btn(h)
        self.refresh_pings()

    def refresh_pings(self):
        cb = self._ping_refresh
        if cb:
            try:
                cb()
            except Exception:
                print(traceback.format_exc(), flush=True)

    def on_sping(self, m):
        """Survivor: the killer pinged everybody, so answer with our position (also when downed)."""
        S = self.S
        me = S and S["players"].get(self.me)
        if not me or me["role"] == "killer" or S["phase"] != "play":
            return
        f = self.fresh_fix()
        self.pub("/m", {"t": "spos", "from": self.me, "to": m.get("from"), "n": m.get("n"), "down": 1 if me["down"] else 0,
                        "la": round(f[0], 5) if f else None, "lo": round(f[1], 5) if f else None})
        self._ping_flash = ms() + 8000

    def on_spos(self, m):
        if m.get("to") != self.me or not self.S:
            return
        p = next((x for x in self.pings if x["n"] == m.get("n")), None)
        if not p:
            return
        name = (self.S["players"].get(m["from"]) or {}).get("n", "?")
        p["pts"] = [q for q in p["pts"] if q["id"] != m["from"]] + [
            {"id": m["from"], "n": name, "la": m.get("la"), "lo": m.get("lo"), "down": m.get("down", 0)}]
        self.refresh_pings()

    def radar_text(self, h):
        if not self.gps_ok:
            return "Radar off\nlocation not allowed"
        if self._gps_coarse:
            return "Radar needs PRECISE location\nApp settings > Permissions > Location > Use precise location"
        if not self.fix:
            return "No GPS fix yet (%ds since start)\nlocation permission OK, waiting for the phone's first position" % (
                (ms() - self._gps_t0) / 1000)
        if ms() - self.fix[3] > 20000:
            return "GPS fix lost (%ds ago)\nlast accuracy %s m" % ((ms() - self.fix[3]) / 1000,
                                                                  int(self.fix[2]) if self.fix[2] else "?")
        if h < self.S["rel"]:
            return "Waiting\nstarts when the killer is released"
        left = self.lms_left(h)
        if left:  # last survivor: the killer's exact position, live
            d = self.lms_dist()
            if d is None:
                return "KILLER: locating...\nlive location, %ds left" % left
            return "KILLER: %s\n%d m away - LIVE, %ds left\nthe killer sees you too: keep moving!" % (
                band_name(d), round(d), left)
        tl = self.trk_left(h)
        if tl:  # tracker: the killer's position, live, for a few seconds
            d = self.tpos_dist()
            if d is None:
                return "KILLER: locating...\ntracking, %ds left" % tl
            return "KILLER: %s\n%d m away - TRACKING, fading out in %ds" % (band_name(d), round(d), tl)
        k = self.kpos
        if not k:
            return "Scanning..."
        if k["d"] is None:
            return "No GPS signal\ncheck that location is switched on"
        age = int((ms() - k["at"]) / 1000)
        return "KILLER: %s\n%s  -  updated %ds ago%s" % (
            band_name(k["d"]), band_range(k["d"]), age, "\n(killer signal lost?)" if age > 75 else "")

    def radar_tick(self, h, me):
        S = self.S
        self.lms_tick(h, me)
        self.trk_tick(h, me)
        self.fpos_tick(h, me)
        if me["role"] == "killer":
            self.update_ping_btn(h)
            f = self.fresh_fix()
            if h >= S["rel"] and f and ms() - self._kp_t >= RADAR_EVERY:
                self._kp_t = ms()
                self.pub("/m", {"t": "kpos", "from": self.me, "la": round(f[0], 5), "lo": round(f[1], 5)})
            if self.kinfo:
                if not self.gps_ok:
                    txt = "Radar: location not allowed"
                elif not self._kp_t:
                    txt = "Radar: waiting for GPS fix" if h >= S["rel"] else "Radar: starts when you're released"
                else:
                    txt = "Radar: your location was pinged %ds ago" % int((ms() - self._kp_t) / 1000)
                if self.music_err and h >= S["rel"]:
                    txt += "\nMusic problem: " + self.music_err
                txt += "\n" + self.ping_line(h)
                left = self.lms_left(h)
                if left:  # last survivor: their exact position, live
                    d = self.lms_dist()
                    txt = "LAST SURVIVOR LIVE: %s - %ds left\n" % (
                        "locating..." if d is None else "%d m away" % round(d), left) + txt
                if self.kinfo.text != txt:
                    self.kinfo.text = txt
        elif self.rad and not me["down"]:
            txt = radar_markup(self.radar_text(h))
            if getattr(self, "sfx_err", ""):
                txt += "\n[size=12sp]beep problem: %s[/size]" % self.sfx_err.replace("[", "(").replace("]", ")")
            if self.rad.text != txt:
                self.rad.text = txt

    # ---------- host logic (authoritative) ----------
    def pub_state(self, force=False):
        self.pub("/state", self.S, retain=True, force=force)

    def host_handle(self, m):
        S, t, i = self.S, m["t"], m["id"]
        pl = S["players"]
        p = pl.get(i)
        if t == "ping":
            return self.pub("/m", {"t": "pong", "to": i, "t0": m["t0"], "th": ms()})
        if t == "join" and S["phase"] == "lobby":
            pl.setdefault(i, {"n": m["n"], "cls": "survivor", "role": "surv", "down": 0, "used": 0, "lm": None, "nk": 0})
        elif not p:
            return
        elif t == "leave":
            self.drop(i)
        elif t == "cls" and S["phase"] == "lobby":
            if m.get("cls") in CLASSES and class_ok(S, i, m["cls"]):  # a full class is refused
                p["cls"] = m["cls"]
                self.enforce_limits()  # (a decoy switching away lowers the stunner limit)
        elif t == "nk" and S["phase"] == "lobby":  # "don't make me the killer" switch
            p["nk"] = 1 if m.get("v") else 0
        elif t == "trk" and S["phase"] == "lobby":
            p["lm"] = m["lm"]
        elif S["phase"] == "play":
            if t == "down" and p["role"] == "surv" and not p["down"]:  # the killer's phone checks the distance first
                self.request_check("down", i, m)
            elif t == "down" and p["down"] and i in self.toks:
                self.pub("/m", {"t": "tok", "to": i, "tok": self.toks[i]})
            elif t == "revive":
                tid = next((k for k, v in self.toks.items()
                            if v == m["tok"] and pl.get(k, {}).get("down")), None)
                if p["cls"] == "healer" and not p["used"] and not p["down"] and tid:
                    pl[tid]["down"], p["used"] = 0, 1
                    self.toks.pop(tid, None)
                    self.rs_add(i, "saves")
                    self.rs_add(tid, "revived", fell=None)
                    self.rs_event("%s revived %s" % (p["n"], pl[tid]["n"]))
            elif t == "stun_req":  # a stunner stuns: the killer's phone checks that the killer really is close
                if (p["role"] == "surv" and p["cls"] == "stunner" and not p["used"] and not p["down"]
                        and not S.get("sreq")):
                    S["sreq"] = {"by": i, "n": p["n"]}  # "checking the distance", shown to the stunner
                    self.request_check("stun", i, m)
            elif t == "trk_req":  # a tracker starts tracking: the killer shows up live for TRACK_MS
                if (p["role"] == "surv" and p["cls"] == "tracker" and not p["used"] and not p["down"]
                        and ms() >= S["rel"]):
                    p["used"] = 1
                    S.setdefault("trk", {})[i] = ms() + TRACK_MS
                    self.rs_event("%s tracked the killer" % p["n"])
            elif t == "gen" and p["role"] == "surv" and not p["down"]:  # a survivor finished a repair minigame
                self.gen_progress(p, m.get("g"))
            elif t == "chk_res":  # the killer's phone measured a distance
                c = self._chk.pop(m.get("q"), None)
                if c and p["role"] == "killer":
                    self.apply_check(c, m.get("d"))
            self.check()
        self.pub_state()

    def gen_progress(self, p, gi):
        """Host: one repair minigame of generator gi was finished. It counts, and takes the host's chosen number of
        seconds (gen_cut) off the match timer."""
        S = self.S
        gens = gens_on(S)
        if not isinstance(gi, int) or not 0 <= gi < len(gens) or ms() < S["start"]:
            return
        g = gens[gi]
        if g.get("d", 0) >= GEN_STEPS:
            return
        g["d"] = g.get("d", 0) + 1
        if counts_down(S):  # an infinite match has no timer to shorten until the last-survivor cut
            S["end"] -= gen_cut(S) * 1000
        if g["d"] >= GEN_STEPS:
            self.rs_event("%s finished generator %d" % (p["n"], gi + 1))

    def do_down(self, i):
        S = self.S
        p = S["players"].get(i)
        if not p or p["role"] != "surv" or p["down"]:
            return
        p["down"] = 1
        c = self.rs_add(i, "downs", fell=self.rs_now())
        if c is not None:
            c.setdefault("first", c["fell"])
        self.rs_event("%s was downed" % p["n"])
        if (S.get("sreq") or {}).get("by") == i:  # a downed stunner can't stun
            S["sreq"] = None
        while True:  # unique 4-digit code among downed players
            tk = "".join(random.choices(string.digits, k=4))
            if tk not in self.toks.values():
                break
        self.toks[i] = tk
        self.pub("/m", {"t": "tok", "to": i, "tok": self.toks[i]})

    def request_check(self, kind, i, m):
        """Ask the killer's phone how far this player is from the killer. m carries the player's own position."""
        S = self.S
        if any(c["kind"] == kind and c["id"] == i for c in self._chk.values()):
            return  # already waiting for that answer
        kid = next((k for k, v in S["players"].items() if v["role"] == "killer"), None)
        if kid is None:
            if kind == "down":
                self.do_down(i)
            else:
                S["sreq"] = None
            return
        if S["players"][kid].get("bot"):  # debug: a fake killer has no phone to answer, so the check passes at once
            return self.apply_check({"kind": kind, "id": i, "at": ms()}, None)
        self._chk_seq += 1
        self._chk[self._chk_seq] = {"kind": kind, "id": i, "at": ms()}
        self.pub("/m", {"t": "chk", "to": kid, "q": self._chk_seq, "la": m.get("la"), "lo": m.get("lo")})

    def apply_check(self, c, d):
        """d = metres between the killer and the player, or None if either phone had no GPS fix (then the game can't
        tell, so it takes the player's word, as it always did)."""
        S = self.S
        i, kind = c["id"], c["kind"]
        p = S["players"].get(i)
        if kind == "stun":
            S["sreq"] = None
        if not p:
            return
        if d is not None and d > (DOWN_RANGE if kind == "down" else STUN_RANGE):
            return self.pub("/m", {"t": "sres", "to": i, "k": kind, "ok": 0, "d": d})
        if kind == "down":
            return self.do_down(i)
        if p["cls"] == "stunner" and not p["used"] and not p["down"]:
            p["used"] = 1
            S["stun"] = {"until": max(ms(), (S.get("stun") or {}).get("until", 0)) + STUN_MS, "by": p["n"]}  # stacks
            self.rs_add(i, "stuns")
            self.rs_event("%s stunned the killer" % p["n"])
            self.pub("/m", {"t": "sres", "to": i, "k": "stun", "ok": 1, "d": d})

    def expire_checks(self):
        """The killer's phone never answered. A 'caught' goes through anyway (it only hurts the one who pressed it);
        a stun is cancelled, so nobody can stun from afar. True if anything changed."""
        S, now, changed = self.S, ms(), False
        for q, c in list(self._chk.items()):
            if now - c["at"] < CHECK_TIMEOUT:
                continue
            del self._chk[q]
            changed = True
            if c["kind"] == "down":
                self.do_down(c["id"])
            else:
                S["sreq"] = None
                self.pub("/m", {"t": "sres", "to": c["id"], "k": "stun", "ok": 0, "d": None})
        return changed

    def check(self):
        S = self.S
        sv = [p for p in S["players"].values() if p["role"] == "surv"]
        alive = [p for p in sv if not p["down"]]
        lm = len(sv) >= 2 and len(alive) == 1
        if lm and not S["lm"]:
            S["lm_at"] = ms() + 3000  # everyone starts the track at this host-clock time
            self.rs_event("%s is the last survivor" % alive[0]["n"])
            try:
                self.rs_x()["lm"] = alive[0]["n"]
            except Exception:
                print(traceback.format_exc(), flush=True)
            # the match timer is cut to the last-survivor time, but only if more than that was left
            cut = ms() + S.get("lmsec", LMS_SEC) * 1000
            if S["end"] > cut:
                S["lm_cut"], S["end"] = S["end"], cut
        elif S["lm"] and not lm and alive and S.get("lm_cut"):
            S["end"], S["lm_cut"] = S["lm_cut"], 0  # a revive ended the last-survivor phase: the original end time is back
        S["lm"] = lm
        if not alive:
            self.end_round("killer")

    # ---------- round stats (host) ----------
    def rs_x(self):
        if self._rs is None:
            self._rs = {"pc": {}, "ev": [], "lm": None}
        return self._rs

    def rs_pc(self, i):
        return self.rs_x()["pc"].setdefault(i, {"downs": 0, "saves": 0, "stuns": 0, "fell": None})

    def rs_now(self):
        """Seconds since the killer was released."""
        rel = self.S.get("rel") or 0
        return int(max(0, ms() - rel) / 1000) if rel else 0

    def rs_event(self, text):
        try:
            ev = self.rs_x()["ev"]
            if len(ev) < 40:  # the stats travel with the room state: keep them small
                ev.append([self.rs_now(), text])
        except Exception:  # stats are a bonus: they must never break the game
            print(traceback.format_exc(), flush=True)

    def rs_add(self, i, key, n=1, **sets):
        """Add n to one of a player's round counters (and set any other fields), never raising."""
        try:
            c = self.rs_pc(i)
            c[key] = c.get(key, 0) + n if n else c.get(key)
            for k, v in sets.items():
                c[k] = v
            return c
        except Exception:
            print(traceback.format_exc(), flush=True)

    def build_stats(self, why):
        S, x = self.S, self.rs_x()
        pl = S["players"]
        kid = next((i for i, p in pl.items() if p["role"] == "killer"), None)
        surv = []
        for i, p in pl.items():
            if p["role"] != "surv":
                continue
            c = x["pc"].get(i, {})
            surv.append({"id": i, "n": p["n"], "cls": p["cls"], "down": p["down"], "fell": c.get("fell"),
                         "first": c.get("first"), "downs": c.get("downs", 0), "saves": c.get("saves", 0),
                         "stuns": c.get("stuns", 0)})
        return {"why": why, "dur": min(self.rs_now(), 900), "kid": kid, "killer": pl[kid]["n"] if kid else "",
                "surv": surv, "ev": x["ev"], "lm": x["lm"]}

    def end_round(self, win, why=""):
        """Round over: everybody goes back to the room screen (lobby), keeping their class and the play area."""
        S = self.S
        try:
            S["rstats"] = self.build_stats(why)
        except Exception:  # the end screen then just shows the verdict
            print(traceback.format_exc(), flush=True)
            S["rstats"] = None
        self._rs = None
        self._chk.clear()
        S.update(phase="lobby", last=win, lm=False, lm_at=0, lm_cut=0, sreq=None, stun={"until": 0}, trk={}, start=0,
                 rel=0, end=0)
        self.toks.clear()
        for g in S.get("gens") or []:
            g["d"] = 0
        for p in S["players"].values():
            p.update(role="surv", down=0, used=0)

    def enforce_limits(self):
        """Host: if a class has more survivors than its limit allows (a decoy left or was picked as the killer, so the
        stunner limit dropped), the ones who joined last become plain survivors. The killer's class doesn't count."""
        S = self.S
        pl = [p for p in S["players"].values() if p["role"] == "surv"]
        again = True
        while again:
            again = False
            for cls in CLASS_LIMIT:
                holders = [p for p in pl if p["cls"] == cls]
                lim = class_limit(cls, pl)
                if len(holders) > lim:
                    for p in holders[lim:]:
                        p["cls"] = "survivor"
                    again = True

    def drop(self, i):
        """A player left the room."""
        S = self.S
        p = S["players"].pop(i, None)
        self.toks.pop(i, None)
        if S["phase"] == "lobby":
            self.enforce_limits()
        if (S.get("sreq") or {}).get("by") == i:
            S["sreq"] = None
        for q in [q for q, c in self._chk.items() if c["id"] == i]:
            del self._chk[q]
        if p and S["phase"] == "play":
            if p["role"] == "killer":
                self.end_round("survivors", "left")
            else:
                self.check()

    def start(self, *a):
        with self.lock:
            self._start()

    def host_loop(self):
        """Host only: ends the game when time runs out, even while the app is in the background."""
        while self.host:
            time.sleep(1)
            try:
                with self.lock:
                    S = self.S
                    if S and S["phase"] == "play" and ms() > S["end"]:
                        self.end_round("survivors", "time")
                        self.pub_state()
                    elif S and S["phase"] == "play" and self._chk and self.expire_checks():
                        self.check()
                        self.pub_state()
            except Exception:
                print(traceback.format_exc(), flush=True)

    def _start(self, killer=None):
        S = self.S
        if len(S["players"]) < 2:
            return
        # the killer is picked among the players who didn't opt out; only if everybody opted out is it picked among all
        willing = [i for i, p in S["players"].items() if not p.get("nk")]
        k = killer if killer in S["players"] else random.choice(willing or list(S["players"]))  # (killer: debug panel)
        S["lm_track"] = S["players"][k].get("lm") or default_lastman()
        for i, p in S["players"].items():
            p["role"] = "killer" if i == k else "surv"
        self.enforce_limits()  # a decoy who became the killer no longer adds a stunner slot
        t = ms() + 4000
        self._rs = None
        ln, rs = S.get("len", 15), S.get("relsec", 20)
        end = t + (ln * 60000 if ln > 0 else INF_MS)
        rel = t + rs * 1000
        if ln > 0:
            rel = min(rel, end - 10000)
        self._chk.clear()
        for g in S.get("gens") or []:
            g["d"] = 0
        S.update(phase="play", last=None, rstats=None, start=t, rel=rel, end=end, trk={})
        self.check()
        self.pub_state()

    # ---------- screens ----------
    def msg(self, text):
        self.outer.scroll_y = 1
        self.body.clear_widgets()
        self.body.add_widget(L(text, 20, MUTED, align="center", fill=True))
        self.body.add_widget(B("Back", self.leave_room, kind="secondary"))

    def home(self):
        self.outer.scroll_y = 1
        r = self.body
        r.clear_widgets()
        nbox = field("Your name")
        cbox = field("Room code", input_filter=lambda t, u: "".join(c for c in t.upper() if c.isalpha()))
        self.nm, self.cd = nbox.ti, cbox.ti
        nbox.ti.text = getattr(self, "pname", "")  # remember the name after leaving a room
        for w in (Widget(), L("TAG", 72, bold=True, align="center"),
                  L("Killer vs survivors, in real life.", 15, MUTED, align="center"), Widget(),
                  nbox, B("Host a room", self.do_host),
                  L("or join a room", 13, MUTED, align="center"),
                  cbox, B("Join room", self.do_join, kind="secondary")):
            r.add_widget(w)
        self.net = L("", 12, MUTED, align="center")  # is the phone connected to the game server?
        r.add_widget(self.net)
        r.add_widget(B("Build %d - check for updates" % BUILD, lambda b: self.check_update(True), kind="secondary",
                       height=dp(40)))
        r.add_widget(Widget())

    def do_host(self, *a):
        self.S = {"phase": "lobby", "players": {}, "lm": False, "lm_at": 0,
                  "stun": {"until": 0}, "start": 0, "rel": 0, "end": 0, "area": None, "sreq": None,
                  "len": 15, "relsec": 20, "lmsec": LMS_SEC, "lmrev": LMS_REV, "lm_cut": 0, "trk": {},
                  "gens": [], "ngen": 0, "gcut": GEN_CUT_MS // 1000}
        self.go("".join(random.choices(string.ascii_uppercase, k=5)), True)

    def do_join(self, *a):
        code = self.cd.text.strip().upper()
        if not code:
            self.cd.hint_text, self.cd.hint_text_color = "Type the room code first", AMBER
            return
        self.go(code, False)

    def go(self, code, host):
        self.pname = self.nm.text.strip() or "player"
        self.code, self.host = code, host
        self.me = "".join(random.choices(string.ascii_lowercase, k=3))
        self.start_gps()  # asks again if location was denied earlier
        if host:  # show the lobby instantly instead of waiting for the broker round trip
            self.S["players"][self.me] = {"n": self.pname, "cls": "survivor", "role": "surv",
                                          "down": 0, "used": 0, "lm": None, "nk": 0}
            self.render()
            threading.Thread(target=self.host_loop, daemon=True).start()
        else:
            self.msg("Joining...")
            self._join_ext, self._entered = False, False
            Clock.schedule_once(self.join_timeout, 12)
            Clock.schedule_interval(self.rejoin, 2)  # the host ignores repeats, so a lost join message just gets resent
        if self.up:
            self.enter_room()

    def rejoin(self, dt):
        """Joiner: resend the join message every 2 s until the host's state lists us (a lost one used to mean a timeout)."""
        if not self.code or self.host or (self.S and self.me in self.S["players"]):
            return False  # joined (or gave up): stop repeating
        if self.up and self._entered:
            self.send(t="join", n=self.pname)

    def join_timeout(self, dt):
        if not self.code or self.host or (self.S and self.me in self.S["players"]):
            return  # joined, or already left
        # Not joined yet. Don't blame the code if the time went elsewhere: permission dialogs pause the app (and its
        # clock) for as long as they are open, and a slow connection may still be coming up.
        if not self._join_ext and (not self.up or time.time() - self._resumed_at < 15):
            self._join_ext = True
            return Clock.schedule_once(self.join_timeout, 12)
        S = self.S
        if not self.up:
            why = "Can't reach the game server - check your internet"
        elif S and S.get("phase") != "lobby":
            why = "That game has already started"
        elif S:
            why = "The host isn't answering - is the host's app open?"
        else:
            why = "Room not found - check the code, and that the host phone says 'server: connected'"
        try:
            self.send(t="leave")  # in case the host did hear us: don't leave a ghost player in its lobby
        except Exception:
            pass
        with self.lock:
            self._reset_room()
        self.home()
        self.cd.hint_text, self.cd.hint_text_color = why, AMBER

    def render(self):
        with self.lock:
            if self.S:
                self._render()

    def _render(self):
        if self.vmic != "off" and not (self.tap_mode and self.S and self.S["phase"] == "play"):
            # a rebuilt screen has fresh, un-pressed buttons: never leave a held mic live (tap mode keeps its state)
            self.vmic, self.held, self._pending = "off", False, False
            self.write_ctl()
        S, r = self.S, self.body
        r.clear_widgets()
        self.net = L("", 11, MUTED, align="center")  # live connection line (host: "nobody can join" if it drops)
        r.add_widget(self.net)
        self.timer = self.status = self.rad = self.kinfo = self.zone = self.pingbtn = self.camnote = None
        me = S["players"].get(self.me)
        if self._ph == "play" and S["phase"] != "play":  # round ended: close map/scanner popups
            for w in Window.children[:]:
                if isinstance(w, ModalView):
                    w.dismiss()
        if self._ph != S["phase"]:
            self.outer.scroll_y = 1  # new screen: start at the top
        self._ph = S["phase"]
        if S["phase"] != "lobby":
            self.stop_preview()
        if not me:
            return self.msg("Joining...")
        if not me["down"]:
            self.tok = None
        if S["phase"] == "lobby":
            self.lobby(S, me)
        else:
            self.play(S, me)

    def topbar(self, title="", color=None):
        """Slim top row: Leave room on the left, a small label on the right."""
        bar = BoxLayout(size_hint_y=None, height=dp(40), spacing=dp(8))
        bar.add_widget(B("Leave room", self.ask_leave, kind="secondary", size_hint_x=None, width=dp(130),
                         height=dp(40)))
        if DEBUG_TOOLS and self.host:
            bar.add_widget(B("Debug", self.debug_panel, kind="secondary", size_hint_x=None, width=dp(84), height=dp(40)))
        bar.add_widget(L(title, 12, color, bold=True, align="right", fill=True))
        return bar

    def end_screen(self, col, S, last):
        """The results of the round that just ended: verdict, numbers, who made it, awards and a timeline."""
        killer_won = last == "killer"
        st = S.get("rstats")
        accent = RED_T if killer_won else GREEN
        hero = Card(padding=[dp(16), dp(14)], spacing=dp(4))
        hero.add_widget(cap("Round over"))
        hero.add_widget(L("KILLER WINS" if killer_won else "SURVIVORS WIN", 32, accent, bold=True, align="center"))
        why = (st or {}).get("why")
        hero.add_widget(L("Every survivor was caught." if killer_won else
                          "The killer left the room." if why == "left" else
                          "Time ran out before the killer got everyone.", 14, MUTED, align="center"))
        if not st:  # a host on an older version sends no stats
            return col.add_widget(hero)
        if st.get("kid") == self.me:
            role = "You were the killer"
        elif any(p["id"] == self.me for p in st["surv"]):
            role = "You were a survivor"
        else:
            role = ""
        if role:
            hero.add_widget(L(role, 13, TEXT, bold=True, align="center"))
        col.add_widget(hero)

        surv = st["surv"]
        tiles = BoxLayout(size_hint_y=None, height=dp(78), spacing=dp(8))
        for big, small in ((fmt_t(st["dur"]), "hunt time"),
                           (str(sum(p["downs"] for p in surv)), "downs"),
                           (str(sum(p["saves"] for p in surv)), "saves"),
                           (str(sum(p["stuns"] for p in surv)), "stuns")):
            t = Card(fit=False, padding=[dp(6), dp(8)], spacing=dp(2))
            t.add_widget(L(big, 24, bold=True, align="center", fill=True))
            t.add_widget(L(small.upper(), 10, MUTED, bold=True, align="center", fill=True, size_hint_y=None, height=dp(14)))
            tiles.add_widget(t)
        col.add_widget(tiles)

        col.add_widget(cap("Killer: " + (st["killer"] or "-")))
        card = Card(padding=[dp(16), dp(10)], spacing=dp(6))
        card.add_widget(cap("Survivors"))
        for p in sorted(surv, key=lambda p: (p["fell"] is None and not p["down"], p["fell"] or 0)):
            row = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(8))
            left = BoxLayout(orientation="vertical")
            left.add_widget(L(p["n"] + (" (you)" if p["id"] == self.me else ""), 16, bold=True, fill=True))
            bits = [p["cls"]]
            if p["downs"]:
                bits.append("downed %dx" % p["downs"])
            if p["saves"]:
                bits.append("%d save%s" % (p["saves"], "" if p["saves"] == 1 else "s"))
            if p["stuns"]:
                bits.append("stunned the killer")
            left.add_widget(L("  -  ".join(bits), 12, CLASS_COL.get(p["cls"], MUTED), fill=True))
            row.add_widget(left)
            if p["down"]:
                res, col_ = ("Down at " + fmt_t(p["fell"])) if p["fell"] is not None else "Down", RED_T
            else:
                res, col_ = "Made it", GREEN
            row.add_widget(L(res, 14, col_, bold=True, align="right", fill=True, size_hint_x=.5))
            card.add_widget(row)
        col.add_widget(card)

        awards = []
        firsts = [p for p in surv if p["first"] is not None]
        if firsts:
            f = min(firsts, key=lambda p: p["first"])
            awards.append(("First to fall", f["n"], "at " + fmt_t(f["first"])))
        meds = [p for p in surv if p["saves"]]
        if meds:
            m = max(meds, key=lambda p: p["saves"])
            awards.append(("Best medic", m["n"], "%d save%s" % (m["saves"], "" if m["saves"] == 1 else "s")))
        if st.get("lm"):
            awards.append(("Last one standing", st["lm"], ""))
        if awards:
            col.add_widget(cap("Awards"))
            ac = Card(padding=[dp(16), dp(10)], spacing=dp(6))
            for title, name, extra in awards:
                ac.add_widget(L("[color=98A1AD]%s[/color]   [b]%s[/b]%s" % (
                    escape_markup(title), escape_markup(name),
                    "  [color=98A1AD]%s[/color]" % escape_markup(extra) if extra else ""), 15, markup=True))
            col.add_widget(ac)

        if st["ev"]:
            col.add_widget(cap("Timeline"))
            tc = Card(padding=[dp(16), dp(10)], spacing=dp(4))
            for sec, text in st["ev"]:
                tc.add_widget(L("[color=98A1AD]%s[/color]   %s" % (fmt_t(sec), escape_markup(text)), 14, markup=True))
            col.add_widget(tc)

    def lobby(self, S, me):
        r = self.body
        r.add_widget(self.topbar())
        for w in (L("ROOM CODE", 12, MUTED, bold=True, align="center"), L(self.code, 56, bold=True, align="center"),
                  L("Friends join with this code", 14, MUTED, align="center")):
            r.add_widget(w)
        sv = scroller()
        sv.size_hint_min_y = dp(240)  # (Kivy 2.1+) keep the list usable even if the outer screen has to scroll
        col = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(10), padding=[0, dp(8), dp(10), dp(8)])
        col.bind(minimum_height=col.setter("height"))
        sv.add_widget(col)
        r.add_widget(sv)
        last = S.get("last")
        if last:  # the round that just ended
            self.end_screen(col, S, last)
        col.add_widget(cap("Your class"))
        # only classes that still have a free slot are offered (your own current class always is)
        pick = SafeSpinner(text=me["cls"], values=[c for c in CLASSES if c == me["cls"] or class_ok(S, self.me, c)])
        pick.bind(text=lambda i, v: self.pick_class(v))
        col.add_widget(pick)
        col.add_widget(L(CLASS_INFO.get(me["cls"], ""), 14, MUTED))
        col.add_widget(L(class_slots(S), 13, MUTED))
        nk = bool(me.get("nk"))
        col.add_widget(B("Not the killer: ON" if nk else "Not the killer: OFF", lambda b: self.send(t="nk", v=0 if nk else 1),
                         kind="good" if nk else "secondary", height=dp(48)))
        col.add_widget(L("You are only picked as the killer if everybody else also turns this on." if nk else
                         "Turn this on if you don't want to be the killer.", 14, MUTED))
        cs = bool(self.cam_share)
        col.add_widget(B("Camera sharing: ON" if cs else "Camera sharing: OFF", self.toggle_cam,
                         kind="good" if cs else "secondary", height=dp(48)))
        col.add_widget(L("Caught players can watch through your camera as a tiny, grainy picture, only while they are "
                         "watching. Your camera is off the rest of the time, and nothing is sent if the phone is covered.",
                         14, MUTED))
        col.add_widget(cap("Players (%d)" % len(S["players"])))
        for i, p in S["players"].items():
            row = Card(orientation="horizontal", fit=False, size_hint_y=None, height=dp(46),
                       padding=[dp(16), 0], spacing=dp(8))
            row.add_widget(L(p["n"] + (" (you)" if i == self.me else "") + ("  - not killer" if p.get("nk") else ""),
                             16, fill=True))
            row.add_widget(L(p["cls"], 14, CLASS_COL.get(p["cls"], MUTED), bold=True, align="right",
                             fill=True, size_hint_x=.5))
            col.add_widget(row)
        allf = audio_files()
        files = lms = allf  # every song can be a killer theme and a last-man theme
        self.track = self.track or (files[0] if files else None)
        if files:
            col.add_widget(cap("Killer theme"))
            ts = SafeSpinner(text=self.track, values=files)
            ts.bind(text=lambda i, v: (self.stop_preview(), setattr(self, "track", v), self.write_ctl(), self.warm_preview(v)))
            col.add_widget(ts)
            col.add_widget(self.preview_btn("killer", ts))
            col.add_widget(L("Plays for you only if you are the killer.", 14, MUTED))
        if lms:
            col.add_widget(cap("Last-man theme"))
            self.lm = self.lm if self.lm in lms else lms[0]
            ls = SafeSpinner(text=self.lm, values=lms)
            ls.bind(text=lambda i, v: (self.stop_preview(), setattr(self, "lm", v), self.warm_preview(v), self.send(t="trk", lm=v)))
            col.add_widget(ls)
            col.add_widget(self.preview_btn("lm", ls))
            col.add_widget(L("The killer's pick plays for everyone.", 14, MUTED))
            if not self._lm_sent:
                self._lm_sent = 1
                self.send(t="trk", lm=self.lm)
        a = S.get("area")
        col.add_widget(cap("Play area"))
        gl = L(self.gps_line(), 12, MUTED)
        col.add_widget(gl)
        Clock.schedule_interval(lambda dt: setattr(gl, "text", self.gps_line()) if gl.parent else False, 1)
        col.add_widget(L(("%d m radius, set by the host" % a["r"]) if a else "Not set - no boundary", 14, MUTED))
        if self.host:
            col.add_widget(B("Set play area on map", self.pick_area, kind="secondary"))
        col.add_widget(cap("Match times"))
        ln, rs = S.get("len", 15), S.get("relsec", 20)
        ls, lr = S.get("lmsec", LMS_SEC), S.get("lmrev", LMS_REV)
        if self.host:
            col.add_widget(L("Match length", 14, MUTED))
            sp_len = SafeSpinner(text=len_label(ln), values=[len_label(m) for m in LEN_PRESETS] + ["Custom..."])
            sp_len.bind(text=lambda i, v: self.pick_time("len", v))
            col.add_widget(sp_len)
            col.add_widget(L("Killer is released after", 14, MUTED))
            sp_rel = SafeSpinner(text=rel_label(rs), values=[rel_label(x) for x in REL_PRESETS] + ["Custom..."])
            sp_rel.bind(text=lambda i, v: self.pick_time("relsec", v))
            col.add_widget(sp_rel)
            col.add_widget(L("Last survivor: match timer is cut to", 14, MUTED))
            sp_ls = SafeSpinner(text=rel_label(ls), values=[rel_label(x) for x in LMS_PRESETS] + ["Custom..."])
            sp_ls.bind(text=lambda i, v: self.pick_time("lmsec", v))
            col.add_widget(sp_ls)
            col.add_widget(L("Last survivor: live locations shown for", 14, MUTED))
            sp_lr = SafeSpinner(text=rel_label(lr), values=[rel_label(x) for x in LMS_REV_PRESETS] + ["Custom..."])
            sp_lr.bind(text=lambda i, v: self.pick_time("lmrev", v))
            col.add_widget(sp_lr)
        else:
            col.add_widget(L("Match length: %s\nKiller released after: %s\nLast survivor: timer cut to %s, live "
                             "locations for %s" % (len_label(ln), rel_label(rs), rel_label(ls), rel_label(lr)),
                             14, MUTED))
        ng, placed = int(S.get("ngen") or 0), len(S.get("gens") or [])
        col.add_widget(cap("Generators"))
        gc = gen_cut(S)
        if self.host:
            col.add_widget(L("Survivors repair them: %d repairs each. Everyone sees where they are on the map, the "
                             "killer too. Pick \"Custom...\" to type any number." % GEN_STEPS, 14, MUTED))
            sp_g = SafeSpinner(text=gen_label(ng), values=[gen_label(n) for n in range(GEN_PRESETS + 1)] + ["Custom..."])
            sp_g.bind(text=lambda i, v: self.pick_ngen(v))
            col.add_widget(sp_g)
            if ng:
                col.add_widget(L("Each repair takes this much off the match timer", 14, MUTED))
                sp_gc = SafeSpinner(text=rel_label(gc), values=[rel_label(x) for x in GEN_CUT_PRESETS] + ["Custom..."])
                sp_gc.bind(text=lambda i, v: self.pick_time("gcut", v))
                col.add_widget(sp_gc)
                col.add_widget(B("Place generators on map", self.pick_gens, kind="secondary"))
                ok = min(placed, ng) >= ng
                col.add_widget(L("%d of %d placed%s" % (min(placed, ng), ng, "" if ok else " - only the placed ones count"), 14, GREEN if ok else AMBER))
        else:
            col.add_widget(L("%s%s" % (gen_label(ng), (" (%d repairs each, %s off the timer per repair)" % (
                GEN_STEPS, rel_label(gc))) if ng else ""), 14, MUTED))
        if self.host:
            n = len(S["players"])
            if n < 2:
                r.add_widget(L("Need at least 2 players to start", 13, MUTED, align="center"))
            r.add_widget(B("Start game", self.start, kind="primary" if n >= 2 else "secondary"))
        else:
            r.add_widget(L("Waiting for the host to start...", 15, MUTED, align="center"))

    def play(self, S, me):
        r = self.body
        killer = me["role"] == "killer"
        self.genbtn = self.decoybtn = None
        r.add_widget(self.topbar("YOU ARE THE KILLER" if killer else "SURVIVOR", RED_T if killer else GREEN))
        self.timer = L("", 72, bold=True, align="center")
        r.add_widget(self.timer)
        chip = Card(padding=[dp(16), dp(12)])
        self.status = L("", 26, bold=True, align="center")
        chip.add_widget(self.status)
        r.add_widget(chip)
        self.zone = L("", 14, AMBER, bold=True, align="center")
        r.add_widget(self.zone)
        if not killer and not me["down"]:  # shown while a caught player is watching through my camera
            self.camnote = L("", 13, AMBER, bold=True, align="center")
            r.add_widget(self.camnote)
        r.add_widget(self.roster(S))
        self.vstat = None
        if self.svc:  # voice chat runs inside the background service
            r.add_widget(self.voice_panel(killer))
            self.vstat = L("", 12, MUTED, align="center")  # voice problems from the service (empty while all is well)
            r.add_widget(self.vstat)
        if killer:
            self.kinfo = L("", 14, MUTED, align="center")
            r.add_widget(self.kinfo)
            r.add_widget(Widget())
            self.pingbtn = B("", self.use_ping, kind="good", height=dp(64))
            r.add_widget(self.pingbtn)
            self.update_ping_btn(self.hnow())
            r.add_widget(B("Map", self.open_map, kind="secondary"))
            if self.host and endless(S):
                r.add_widget(B("End round", self.host_end, kind="secondary"))
            return
        down = me["down"] and self.tok
        if not me["down"]:
            card = Card()
            card.add_widget(cap("Radar"))
            self.rad = L("", 24, markup=True)
            card.add_widget(self.rad)
            r.add_widget(card)
        used = me["used"]
        info = Card(orientation="horizontal", padding=[dp(16), dp(12)], spacing=dp(8))
        info.add_widget(L(me["cls"].title(), 16, bold=True, fill=True, size_hint_y=None, height=dp(24)))
        info.add_widget(L("No ability" if me["cls"] == "survivor" else ("Ability used" if used else "Ability ready"),
                          14, MUTED if (used or me["cls"] == "survivor") else GREEN, align="right",
                          fill=True, size_hint_y=None, height=dp(24)))
        r.add_widget(info)
        if down:
            buf = io.BytesIO()
            import qrcode
            qrcode.make("%s-%s" % (self.me, self.tok), box_size=20).save(buf, format="png")
            buf.seek(0)
            qr = Card(color=WHITE, fit=False, size_hint=(None, None), size=(dp(240), dp(240)), padding=dp(12))
            qr.add_widget(Image(texture=CoreImage(buf, ext="png").texture))
            box = AnchorLayout(size_hint_y=None, height=dp(240))
            box.add_widget(qr)
            for w in (L("You are down. Show this to a healer.", 15, MUTED, align="center"), box,
                      L(self.tok, 44, bold=True, align="center")):
                r.add_widget(w)
            r.add_widget(B("Spectate", self.spectate, kind="good", height=dp(56)))
            r.add_widget(Widget())
        else:
            r.add_widget(Widget())
            if gens_on(S):  # generators exist: the repair button (its text and colour follow your position)
                self.genbtn = B("", self.use_gen, kind="secondary", height=dp(64))
                r.add_widget(self.genbtn)
                self.gen_tick(S, me)
            if me["cls"] == "healer" and not used and not me["down"]:
                r.add_widget(B("Revive: scan QR", self.scan, kind="good", height=dp(64)))
                r.add_widget(B("Revive: type code", self.type_code, kind="secondary"))
            if me["cls"] == "stunner" and not used and not me["down"]:
                if (S.get("sreq") or {}).get("by") == self.me:
                    r.add_widget(L("Checking the distance to the killer...", 14, AMBER, align="center"))
                else:
                    r.add_widget(B("Stun the killer", self.use_stun, kind="good", height=dp(64)))
            if me["cls"] == "tracker" and not used and not me["down"]:
                r.add_widget(B("Track the killer (%d s)" % (TRACK_MS // 1000), self.use_track, kind="good",
                               height=dp(64)))
            if me["cls"] == "decoy" and not me["down"]:  # can be used again and again, with a cooldown
                self.decoybtn = B("", self.use_decoy, kind="good", height=dp(64))
                r.add_widget(self.decoybtn)
                self.decoy_tick(S, me)
            r.add_widget(B("Map", self.open_map, kind="secondary"))
            if self.host and endless(S):
                r.add_widget(B("End round", self.host_end, kind="secondary"))
            r.add_widget(B("I'm caught", self.use_caught, height=dp(72)))

    # ---------- deaths: sound + red flash ----------
    def death_check(self):
        """Runs on every state update. A survivor going down plays the die sound (4 semitones lower each time) and
        flashes every screen red; the death that leaves ONE survivor standing plays lms_death instead."""
        S = self.S
        if not S or S["phase"] != "play":
            if self._dc_init and S and S.get("last") == "killer":  # the last survivor fell: the round just ended
                self.play_sfx("die", DIE_STEP * self._ndeaths)
                self.red_flash()
            self._down_seen, self._lm_seen, self._ndeaths, self._dc_init = set(), False, 0, False
            return
        down = {i for i, p in S["players"].items() if p["role"] != "killer" and p["down"]}
        lm = bool(S.get("lm"))
        if not self._dc_init:  # first state of this round (or we just joined it): don't replay old deaths
            self._dc_init, self._down_seen, self._lm_seen = True, down, lm
            return
        new, self._down_seen = down - self._down_seen, down
        lm_new, self._lm_seen = lm and not self._lm_seen, lm
        if not new:
            return
        if lm_new:
            self.play_sfx("lms_death")
        else:
            self.play_sfx("die", DIE_STEP * self._ndeaths)
        self._ndeaths += len(new)
        self.red_flash()

    def red_flash(self):
        """The whole screen turns red, then fades out slowly."""
        from kivy.animation import Animation
        w = Widget()
        with w.canvas:
            c = Color(.85, .04, .08, .6)
            Rectangle(pos=(0, 0), size=Window.size)
        Window.add_widget(w)
        anim = Animation(a=0, duration=3.0, t="out_quad")
        anim.bind(on_complete=lambda *x: Window.remove_widget(w))
        anim.start(c)

    def roster(self, S):
        """Who is still up and who is down (the killer is not listed: survivors don't learn who it is)."""
        sv = [(i, p) for i, p in S["players"].items() if p["role"] != "killer"]
        up = sum(1 for i, p in sv if not p["down"])
        card = Card(padding=[dp(16), dp(10)], spacing=dp(4))
        card.add_widget(cap("Survivors: %d alive, %d down" % (up, len(sv) - up)))
        for i, p in sv:
            row = BoxLayout(size_hint_y=None, height=dp(26))
            row.add_widget(L(p["n"] + (" (you)" if i == self.me else ""), 15, fill=True))
            row.add_widget(L("DOWN" if p["down"] else "ALIVE", 13, RED_T if p["down"] else GREEN, bold=True,
                             align="right", fill=True, size_hint_x=.4))
            card.add_widget(row)
        return card

    def pick_time(self, kind, label):
        """Host: a match time was chosen in a spinner ('Custom...' opens a number box)."""
        if label == "Custom...":
            return self.custom_time(kind)
        table = time_table(kind)
        if label in table:
            self.set_time(kind, table[label])

    def set_time(self, kind, v):
        with self.lock:
            if self.S and self.S["phase"] == "lobby" and self.S.get(kind) != v:
                self.S[kind] = v
                self.pub_state()

    def pick_ngen(self, label):
        """Host: the generator spinner changed ('Custom...' opens a number box, no upper limit)."""
        if label == "Custom...":
            return self.custom_time("ngen")
        self.set_ngen(label)

    def custom_time(self, kind):
        mins = kind == "len"
        # (lowest, highest or None for no limit, title)
        lo, hi, title = {"len": (0, 600, "Match length"), "relsec": (5, 1800, "Killer release delay"),
                         "lmsec": (10, 1800, "Last survivor timer"),
                         "lmrev": (5, 600, "Live location time"),
                         "gcut": (0, None, "Time off per repair"),
                         "ngen": (0, None, "Generators")}[kind]
        if kind == "ngen":
            hint, ask = "Number of generators (0 = none)", "number of generators"
        elif kind == "gcut":
            hint, ask = "Seconds off per repair (0 = none)", "number of seconds each finished repair takes off the match timer, or 0 for none"
        elif mins:
            hint, ask = "Minutes (0 = infinite)", "number of minutes, or 0 for no time limit"
        else:
            hint, ask = "Seconds (%d to %d)" % (lo, hi), "number of seconds"
        tbox = field(hint, input_filter="int", input_type="number", font_size=sp(30), height=dp(70))
        box = BoxLayout(orientation="vertical", spacing=dp(10), padding=[dp(6), dp(10), dp(6), dp(6)])
        pop = popup(title, box, size_hint=(.9, None), height=dp(390))

        def save(*a):
            try:
                v = int(tbox.ti.text)
            except ValueError:
                return
            v = max(lo, v if hi is None else min(v, hi))
            self.set_time(kind, v)
            pop.dismiss()
        tbox.ti.bind(on_text_validate=save)
        for w in (L("Type the %s." % ask, 15, MUTED, align="center"), tbox, B("Save", save, kind="good"),
                  B("Cancel", lambda b: pop.dismiss(), kind="secondary")):
            box.add_widget(w)

        def after_close(*a):  # resets the spinner text. Must return None: a truthy return value cancels the dismiss
            Clock.schedule_once(lambda dt: self.render())
        pop.bind(on_dismiss=after_close)
        pop.open()
        Clock.schedule_once(lambda dt: setattr(tbox.ti, "focus", True), .3)

    def host_end(self, *a):
        """Host: end an infinite match (tap twice)."""
        if ms() - getattr(self, "_end_arm", 0) > 3000:
            self._end_arm = ms()
            for w in a:
                if hasattr(w, "text"):
                    w.text = "TAP AGAIN to end the round"
            return
        with self.lock:
            if self.S and self.S["phase"] == "play":
                self.end_round("survivors", "host ended")
                self.pub_state()

    # ---------- spectator camera ----------
    # A caught player taps Spectate, picks a live survivor and asks (watch, every 3 s) to see that phone's camera.
    # Only then does that phone switch its camera on and publish up to CAM_FPS small colour pictures a second on its
    # own topic (a still scene: about one a second); 7 s after the last ask the camera goes off again.
# Smoothness: every picture carries its capture time; the watcher plays it at capture time + a cushion (cam_due), every
# frame, and fades each new picture in over the old one (CamView), so uneven network delivery doesn't show.
    # Nobody watching = no camera, no data.
    def toggle_cam(self, *a):
        self.cam_share = not self.cam_share
        self.save_settings()
        self.render()

    def on_watch(self, m):
        """Somebody asks to see my camera: only a caught survivor may, and only a live survivor in a running round shares."""
        S, f = self.S, m.get("from")
        me = S and S["phase"] == "play" and S["players"].get(self.me)
        w = S and S["players"].get(f)
        if not (me and w and me["role"] == "surv" and not me["down"] and w["role"] == "surv" and w["down"]):
            return
        if not self.cam_share or not HAVE_SCAN:
            return self.pub("/m", {"t": "wstat", "to": f, "from": self.me, "why": "off" if not self.cam_share else "nocam"})
        self._watchers[f] = ms()

    def on_cam_raw(self, pid, payload):
        """MQTT thread: decode a picture, then hand it to the UI thread."""
        r = cam_decode(payload)
        if r:
            Clock.schedule_once(lambda dt: self.on_cam_frame(pid, r))

    def on_cam_frame(self, pid, r):
        sp = self._spec
        if not sp or pid != sp["target"]:
            return
        now = sp["got"] = ms()
        sp["why"] = None
        w, h, rgb, ts = r
        q = sp["q"]
        # every picture gets a show time = when it was taken + a fixed cushion (see cam_due), so the pictures play with
        # the spacing they were taken with however unevenly they arrived. A picture without a capture time ("covered",
        # old phones) simply follows the ones already waiting.
        due = cam_due(sp["sync"], ts, now) if ts is not None else max(now, q[-1][0] if q else 0)
        q.append((due, w, h, rgb))
        del q[:-30]

    def spec_play(self, sp, now):
        """Runs every frame: show the newest picture whose time has come (if several are due, the older ones are skipped,
        so a hiccup never leaves the picture behind)."""
        q, i = sp["q"], 0
        while i < len(q) and q[i][0] <= now:
            i += 1
        if not i:
            return
        _, w, h, rgb = q[i - 1]
        del q[:i]
        sp["dark"] = rgb is None
        if rgb is None:
            sp["view"].tex = None
        else:
            sp["view"].set_rgb(w, h, rgb)

    def spec_frame(self, dt):
        """Every frame (~60/s) while the spectate screen is open: pictures are shown right on time, not on the 20/s game tick."""
        sp = self._spec
        if sp:
            try:
                self.spec_play(sp, ms())
                sp["view"].step()
            except Exception:
                print(traceback.format_exc(), flush=True)

    def cam_frame(self, pixels, size, t0=None):
        """Camera thread: one picture from the hidden camera (t0 = when it was taken)."""
        code, c = self.code, self.c
        if self._cam_on and code and c:
            info = {}
            # a dim room or a hand passing over the lens is not a pocket: only call it "covered" after a few dark pictures
            pkt = cam_encode(pixels, size, self._dark_n >= CAM_DARK_FRAMES, info, self._cam_st, t0)
            self._dark_n = self._dark_n + 1 if info.get("dark") else 0
            if pkt is not None:  # None = the same picture as the last one sent
                c.publish(PFX + code + "/cam/" + self.me, pkt, qos=0)

    def cam_start(self):
        if self._cam_on or not HAVE_SCAN:
            return
        self._cam_on, self._dark_n, self._cam_st = True, 0, {}  # (_cam_st: auto exposure + the last picture sent)
        try:
            pv = self._cam_pv = CamPreview(size_hint=(1, 1), disabled=True, opacity=0)  # never seen, never touched
            pv.on_frame = self.cam_frame
            Window.add_widget(pv, canvas="before")

            def go(dt):
                self._cam_ev = None
                if self._cam_on and self._cam_pv is pv:
                    try:
                        pv.connect_camera(camera_id="back", enable_analyze_pixels=True, analyze_pixels_resolution=256,
                                          enable_photo=False, enable_video=False, enable_zoom_gesture=False,
                                          enable_focus_gesture=False)
                    except Exception:
                        print(traceback.format_exc(), flush=True)
                        self.cam_stop()
            self._cam_ev = Clock.schedule_once(go, .4)  # let the preview get a size before the camera connects
        except Exception:
            print(traceback.format_exc(), flush=True)
            self.cam_stop()

    def cam_stop(self):
        self._cam_on = False
        if self._cam_ev:
            self._cam_ev.cancel()
            self._cam_ev = None
        pv, self._cam_pv = self._cam_pv, None
        if pv is not None:
            try:
                pv.disconnect_camera()
            except Exception:
                pass
            try:
                Window.remove_widget(pv)
            except Exception:
                pass

    def cam_tick(self):
        """Runs 20 times a second: watch the camera on/off rules and keep the spectate screen alive."""
        S, now = self.S, ms()
        me = S and (S.get("players") or {}).get(self.me)
        play = bool(S and me and S["phase"] == "play")
        sp = self._spec
        if sp and sp.get("loop"):  # debug camera test: watching myself, no rules apply
            self.spec_show()
        elif sp:  # I'm a caught player who is watching
            if not play or not me["down"]:
                sp["pop"].dismiss()
            else:
                if sp["target"] not in self.spec_targets():  # they went down or left: move on
                    self.spec_pick(1)
                if sp["target"] and now - sp["ping"] > 3000:
                    sp["ping"] = now
                    self.pub("/m", {"t": "watch", "to": sp["target"], "from": self.me})
                self.spec_show()
        # somebody watches me: camera on, otherwise off
        pl = (S or {}).get("players") or {}
        self._watchers = {k: t for k, t in self._watchers.items() if now - t <= CAM_WATCH_MS and (pl.get(k) or {}).get("down")}
        want = bool(play and me["role"] == "surv" and not me["down"] and self.cam_share and self._watchers
                    and not self._cam_hold) or (self._cam_loop and not self._cam_hold)
        if want and not self._cam_on:
            self.cam_start()
        elif not want and self._cam_on:
            self.cam_stop()
        if self.camnote is not None and self.camnote.parent is not None:
            t = "CAMERA LIVE: a caught player is watching you" if self._cam_on else ""
            if self.camnote.text != t:
                self.camnote.text = t
        if self.host and S and self._bot_watch:
            self.bot_cam_tick(S, now)

    def bot_cam_tick(self, S, now):
        """Host, debug: a made-up camera picture for each watched bot, through the same encode/publish path."""
        for bid, t in list(self._bot_watch.items()):
            p = S["players"].get(bid)
            if now - t > CAM_WATCH_MS or not p or S["phase"] != "play" or p["role"] != "surv" or p["down"]:
                del self._bot_watch[bid]
            elif now - self._bot_last.get(bid, 0) >= 1000 / CAM_FPS and self.c and self.code:
                last = self._bot_last.get(bid, 0)
                self._bot_last[bid] = last + 1000 / CAM_FPS if now - last < 2000 / CAM_FPS else now  # an even beat, not the 20/s tick
                self.c.publish(PFX + self.code + "/cam/" + bid,
                               cam_encode(*cam_test_image(bid, now), t=self._bot_last[bid] / 1000), qos=0)

    def spec_targets(self):
        S = self.S
        return sorted(i for i, p in S["players"].items() if p["role"] == "surv" and not p["down"] and i != self.me) if S else []

    def spectate(self, *a, loop=False):
        """Open the spectate screen. loop=True (debug panel): watch my own camera, to test the whole chain alone."""
        if self._spec or not self.code:
            return
        view = CamView()
        sp = self._spec = {"view": view, "target": None, "got": 0, "dark": False, "ping": 0, "why": None, "loop": loop,
                                 "q": [], "sync": {}}
        sp["ev"] = Clock.schedule_interval(self.spec_frame, 0)  # every frame
        row = BoxLayout(size_hint_y=None, height=dp(56), spacing=dp(8))
        row.add_widget(B("< Prev", lambda b: self.spec_pick(-1), kind="secondary"))
        row.add_widget(B("Next >", lambda b: self.spec_pick(1), kind="secondary"))
        row.add_widget(B("Close", lambda b: sp["pop"].dismiss(), kind="secondary"))
        box = BoxLayout(orientation="vertical", spacing=dp(8))
        box.add_widget(view)
        box.add_widget(row)
        pop = sp["pop"] = popup("Camera test: you" if loop else "Spectating", box, size_hint=(.96, .92))
        pop.bind(on_dismiss=lambda *a: self.spec_close())
        pop.open()
        if loop:
            self._cam_loop = True
            sp["target"] = self.me
            if not HAVE_SCAN:
                sp["why"] = "nocam"
            try:
                self.c.subscribe(self.spec_topic(self.me), 0)  # my own pictures come back through the broker
            except Exception:
                print(traceback.format_exc(), flush=True)
            self.spec_show()
        else:
            self.spec_pick(1)

    def spec_topic(self, pid):
        return PFX + self.code + "/cam/" + pid

    def spec_pick(self, step):
        """Watch the next (or previous) live survivor."""
        sp = self._spec
        if not sp or sp.get("loop"):
            return
        ts = self.spec_targets()
        cur = sp["target"]
        new = (ts[(ts.index(cur) + step) % len(ts)] if cur in ts else ts[0]) if ts else None
        if new != cur:
            try:
                if cur:
                    self.c.unsubscribe(self.spec_topic(cur))
                if new:
                    self.c.subscribe(self.spec_topic(new), 0)
            except Exception:
                print(traceback.format_exc(), flush=True)
            sp.update(target=new, got=0, dark=False, ping=0, why=None, q=[], sync={})
            sp["view"].tex = None
        self.spec_show()

    def spec_show(self):
        sp, S = self._spec, self.S
        if not sp or not S:
            return
        t, now = sp["target"], ms()
        ts = self.spec_targets()
        if not t:
            note, cam = "NOBODY LEFT TO WATCH", ""
        elif sp.get("loop"):
            cam = "CAM TEST  YOU"
            note = ("NO CAMERA ON THIS PHONE" if sp["why"] == "nocam" else "NO SIGNAL" if now - sp["got"] > 4000
                    else "CAMERA COVERED\n(phone in a pocket?)" if sp["dark"] else "")
            if note == "NO SIGNAL":
                sp["view"].tex = None
        else:
            cam = "CAM %d/%d  %s" % (ts.index(t) + 1 if t in ts else 1, max(1, len(ts)), (S["players"].get(t) or {}).get("n", "?"))
            if sp["why"] == "off":
                note = "THIS PLAYER HAS CAMERA SHARING OFF"
            elif sp["why"] == "nocam":
                note = "NO CAMERA ON THIS PHONE"
            elif now - sp["got"] > 4000:
                note, sp["view"].tex = "NO SIGNAL", None
            elif sp["dark"]:
                note = "CAMERA COVERED\n(phone in a pocket?)"
            else:
                note = ""
        sp["view"].set_info(cam, note, blink=int(now / 500) % 2 == 0)

    def spec_close(self, *a):
        sp, self._spec = self._spec, None
        if sp and sp.get("ev"):
            sp["ev"].cancel()
        self._cam_loop = False  # (the camera itself is switched off by the next cam_tick)
        if sp and sp["target"] and self.code:
            try:
                self.c.unsubscribe(self.spec_topic(sp["target"]))
            except Exception:
                pass

    # ---------- debug panel (host only, DEBUG_TOOLS) ----------
    def dbg(self, fn):
        """Wrap a debug action: run it on the host state under the lock, publish, redraw, refresh the panel."""
        def run(*a):
            try:
                with self.lock:
                    if self.S and self.host:
                        fn()
                        self.pub_state()
            except Exception:
                show_error(traceback.format_exc())
            self.render()
            self.dbg_fill()
        return run

    def dbg_add_bots(self, n=1):
        S = self.S
        for _ in range(n):
            k = 1
            while "bot%d" % k in S["players"]:
                k += 1
            S["players"]["bot%d" % k] = {"n": "Bot%d" % k, "cls": "survivor", "role": "surv", "down": 0, "used": 0,
                                         "lm": None, "nk": 0, "bot": 1}
            try:
                self.c.subscribe(PFX + self.code + "/u/bot%d" % k, 1)  # a bot's addressed messages (watch) reach the host
            except Exception:
                print(traceback.format_exc(), flush=True)

    def dbg_bots(self):
        return [i for i, p in self.S["players"].items() if p.get("bot")]

    def dbg_start(self, who):
        """Start the game from the panel. who: 'random', 'killer' (you) or 'survivor' (a fake player is the killer)."""
        S = self.S
        if S["phase"] != "lobby":
            return
        if who == "killer":
            while len(S["players"]) < 2:
                self.dbg_add_bots()
            self._start(self.me)
        elif who == "survivor":
            if not self.dbg_bots():
                self.dbg_add_bots()
            self._start(self.dbg_bots()[0])
        else:
            while len(S["players"]) < 2:
                self.dbg_add_bots()
            self._start()

    def dbg_cycle_class(self, i):
        S = self.S
        p = S["players"].get(i)
        if not p or S["phase"] != "lobby":
            return
        ok = [c for c in CLASSES if c == p["cls"] or class_ok(S, i, c)]
        p["cls"] = ok[(ok.index(p["cls"]) + 1) % len(ok)]
        self.enforce_limits()

    def dbg_toggle_down(self, i):
        S = self.S
        p = S["players"].get(i)
        if not p or S["phase"] != "play" or p["role"] != "surv":
            return
        if p["down"]:
            p["down"] = 0
            self.toks.pop(i, None)
        else:
            self.do_down(i)
        self.check()

    def dbg_repair(self, full):
        S = self.S
        me = S["players"].get(self.me)
        if S["phase"] != "play" or not me:
            return
        for gi, g in enumerate(gens_on(S)):
            for _ in range(GEN_STEPS if full else 1):
                self.gen_progress(me, gi)

    def dbg_end(self, win):
        if self.S["phase"] == "play":
            self.end_round(win, "debug")

    def dbg_time(self, what):
        S = self.S
        if S["phase"] != "play":
            return
        if what == "release":
            S["rel"] = min(S["rel"], ms())
        elif what == "end30":
            S["end"] = ms() + 30000
        elif what == "stun":
            S["stun"] = {"until": max(ms(), (S.get("stun") or {}).get("until", 0)) + STUN_MS, "by": "Debug"}
        elif what == "abilities":
            for p in S["players"].values():
                p["used"] = 0

    def dbg_revive_all(self):
        for p in self.S["players"].values():
            p["down"] = 0
        self.toks.clear()

    def dbg_cam_loop(self):
        """Switch my own camera on and watch it in the spectate screen: tests the camera, the pictures and the look."""
        pop = getattr(self, "_dbg_pop", None)
        if pop is not None and pop._window is not None:
            pop.dismiss()
        self.spectate(loop=True)

    def debug_panel(self, *a):
        pop = getattr(self, "_dbg_pop", None)
        if pop is not None and pop._window is not None:  # already open: just refresh it
            return self.dbg_fill()
        self._dbg_box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(8), padding=[dp(4), dp(4)])
        self._dbg_box.bind(minimum_height=self._dbg_box.setter("height"))
        sv = scroller()
        sv.add_widget(self._dbg_box)
        col = BoxLayout(orientation="vertical", spacing=dp(8))
        col.add_widget(sv)
        col.add_widget(B("Close", lambda b: pop.dismiss(), kind="secondary", height=dp(48)))
        pop = self._dbg_pop = popup("Debug panel", col, size_hint=(.96, .92))
        self.dbg_fill()
        pop.open()

    def dbg_fill(self):
        box = getattr(self, "_dbg_box", None)
        S = self.S
        if box is None or not S or not self.host:
            return
        box.clear_widgets()
        play, d = S["phase"] == "play", self.dbg

        def sb(text, cb, w=64, kind="secondary"):  # a small button for the player rows
            b = B(text, cb, kind=kind, size_hint_x=None, width=dp(w), height=dp(38))
            b.font_size = sp(12)
            return b

        def act(text, fn, kind="secondary"):
            return B(text, d(fn), kind=kind, height=dp(46))

        def two(a, b):
            row = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(8))
            row.add_widget(a)
            row.add_widget(b)
            box.add_widget(row)

        box.add_widget(L("Phase: %s   Players: %d   Generators placed: %d of %d" % (
            S["phase"], len(S["players"]), len(S.get("gens") or []), int(S.get("ngen") or 0)), 13, MUTED))
        box.add_widget(cap("Players"))
        for i, p in S["players"].items():
            row = Card(orientation="horizontal", fit=False, size_hint_y=None, height=dp(52), padding=[dp(10), 0],
                       spacing=dp(6))
            tag = ("KILLER" if p["role"] == "killer" else ("DOWN %s" % self.toks.get(i, "") if p["down"] else "alive")) \
                if play else ""
            row.add_widget(L("%s%s\n%s %s" % (p["n"], " (you)" if i == self.me else "", p["cls"], tag), 12, fill=True))
            if p.get("bot"):
                if play and p["role"] == "surv":
                    row.add_widget(sb("Revive" if p["down"] else "Down", d(lambda i=i: self.dbg_toggle_down(i))))
                if not play:
                    row.add_widget(sb("Class", d(lambda i=i: self.dbg_cycle_class(i))))
                row.add_widget(sb("Remove", d(lambda i=i: self.drop(i)), 70))
            elif play and i == self.me and p["role"] == "surv":
                row.add_widget(sb("Revive" if p["down"] else "Down", d(lambda i=i: self.dbg_toggle_down(i))))
            box.add_widget(row)
        box.add_widget(cap("Camera"))
        box.add_widget(B("Spectate myself (camera test)", lambda b: self.dbg_cam_loop(), kind="secondary", height=dp(46)))
        if not play:
            box.add_widget(cap("Fake players"))
            two(act("Add 1 bot", lambda: self.dbg_add_bots(1)), act("Add 3 bots", lambda: self.dbg_add_bots(3)))
            box.add_widget(act("Remove all bots", lambda: [self.drop(i) for i in self.dbg_bots()]))
            box.add_widget(cap("Start the round"))
            box.add_widget(act("Start: I'm the killer", lambda: self.dbg_start("killer"), "primary"))
            box.add_widget(act("Start: I'm a survivor (a bot is the killer)", lambda: self.dbg_start("survivor"), "primary"))
            box.add_widget(act("Start: random killer", lambda: self.dbg_start("random")))
            box.add_widget(L("Bots are added automatically if there aren't enough players. A bot never moves or "
                             "presses buttons: use the rows above for them.", 12, MUTED))
        else:
            box.add_widget(cap("Everyone"))
            two(act("Down all bots", lambda: [self.dbg_toggle_down(i) for i in self.dbg_bots()
                                              if not S["players"][i]["down"] and S["players"][i]["role"] == "surv"]),
                act("Revive everyone", self.dbg_revive_all))
            box.add_widget(cap("Generators"))
            two(act("+1 repair on each", lambda: self.dbg_repair(False)),
                act("Finish all", lambda: self.dbg_repair(True)))
            box.add_widget(act("Reset generators", lambda: [g.update(d=0) for g in S.get("gens") or []]))
            box.add_widget(cap("Timer and abilities"))
            two(act("Release killer now", lambda: self.dbg_time("release")),
                act("Match ends in 30 s", lambda: self.dbg_time("end30")))
            two(act("Stun the killer", lambda: self.dbg_time("stun")),
                act("Reset abilities", lambda: self.dbg_time("abilities")))
            box.add_widget(cap("End the round"))
            two(act("Survivors win", lambda: self.dbg_end("survivors"), "primary"),
                act("Killer wins", lambda: self.dbg_end("killer"), "primary"))

    # ---------- song preview ----------
    # Opening a song file is the slow part, so every selected song is opened in the background as soon as it is
    # picked (warm_preview). Pressing Preview then only calls play(), which starts at once.
    def warm_preview(self, name):
        path = os.path.join(TRACKS, name or "")
        if not name or path in self._pv or path in self._pv_loading or not os.path.isfile(path):
            return
        self._pv_loading.add(path)

        def got(snd):
            self._pv_loading.discard(path)
            if not snd:
                if self._prev_req and self._prev_req[0] == path:  # someone is waiting for it
                    self._prev_req = self._prev_key = None
                    for b in self._prev_btns.values():
                        b.text = "Preview song"
                return
            while len(self._pv) >= 3:  # keep only a few opened songs around
                old = self._pv.pop(next(iter(self._pv)))
                try:
                    old.unload()
                except Exception:
                    pass
            self._pv[path] = snd
            req = self._prev_req
            if req and req[0] == path:  # Preview was pressed while it was still opening: play it now
                self._prev_start(path, req)
        self.bg_load(path, got, open_preview_sound)

    def preview_btn(self, key, spinner):
        b = B("Stop preview" if self._prev_key == key else "Preview song",
              lambda b: self.toggle_preview(key, spinner.text), kind="secondary", height=dp(44))
        self._prev_btns[key] = b
        self.warm_preview(spinner.text)
        return b

    def toggle_preview(self, key, name):
        was = self._prev_key
        self.stop_preview()
        if was == key:  # the button doubles as Stop
            return
        path = os.path.join(TRACKS, name)
        btn = self._prev_btns.get(key)
        if not os.path.isfile(path):
            if btn:
                btn.text = "Can't play this file"
            return
        req = self._prev_req = (path, object())
        self._prev_key = key
        if path in self._pv:
            self._prev_start(path, req)  # already opened: instant
        else:
            if btn:
                btn.text = "Loading..."
            self.warm_preview(name)

    def _prev_start(self, path, req):
        snd = self._pv.pop(path, None)
        if snd is None or self._prev_req is not req:
            return
        self._prev_req = None
        self._prev, self._prev_path = snd, path
        snd.loop, snd.volume = False, 1.0
        snd.bind(on_stop=lambda *a: Clock.schedule_once(lambda dt: self._prev_ended(snd)))
        b = self._prev_btns.get(self._prev_key)
        if b:
            b.text = "Stop preview"
        snd.play()

    def _prev_ended(self, snd):  # the song finished by itself
        if self._prev is snd:
            self.stop_preview()

    def stop_preview(self):
        snd, path = self._prev, self._prev_path
        self._prev = self._prev_key = self._prev_req = self._prev_path = None
        if snd:
            try:
                snd.stop()
                snd.unload()
            except Exception:
                print(traceback.format_exc(), flush=True)
        if path:  # open it again in the background, so the next press is instant too
            self.warm_preview(os.path.basename(path))
        for b in self._prev_btns.values():
            b.text = "Preview song"

    # ---------- leaving ----------
    def on_key(self, win, key, *a):
        """Android back button: close a popup, otherwise leave the room (never quits the app from a room)."""
        if key != 27:
            return False
        if any(isinstance(w, ModalView) for w in win.children):
            return False  # the popup's own handler closes it
        if self.code:
            self.ask_leave()
            return True
        return False

    def ask_leave(self, *a):
        S = self.S
        if not (self.host or (S and S["phase"] == "play")):
            return self.leave_room()
        if getattr(self, "_leave_pop", None) and self._leave_pop in Window.children:
            return
        box = BoxLayout(orientation="vertical", spacing=dp(10), padding=[dp(6), dp(10), dp(6), dp(6)])
        pop = self._leave_pop = popup("Leave room?", box, size_hint=(.9, None), height=dp(290))
        box.add_widget(L("You are the host - leaving closes the room for everyone." if self.host
                         else "The round is still running. Leave anyway?", 15, MUTED, align="center"))
        box.add_widget(B("Leave room", lambda b: (pop.dismiss(), self.leave_room())))
        box.add_widget(B("Back", lambda b: pop.dismiss(), kind="secondary"))
        pop.open()

    def leave_room(self, *a):
        with self.lock:
            code = self.code
            if not code:
                return
            try:
                if self.host:  # tell everyone, then wipe the retained room state
                    self.c.publish(PFX + code + "/m", wire.encode({"t": "closed"}), qos=1)
                    self.c.publish(PFX + code + "/state", b"", qos=1, retain=True)
                else:
                    self.send(t="leave")
            except Exception:
                print(traceback.format_exc(), flush=True)
            self._reset_room()
        self.home()

    def room_closed(self):
        with self.lock:
            self._reset_room()
        self.home()
        self.cd.hint_text, self.cd.hint_text_color = "The host closed the room", AMBER

    def _reset_room(self):
        """Forget the current room (the caller then shows the home screen)."""
        Clock.unschedule(self.join_timeout)
        Clock.unschedule(self.rejoin)
        self.stop_preview()
        self.spec_close()
        self.cam_stop()
        self._watchers.clear()
        self._bot_watch.clear()
        with self.lock:
            try:
                self.c.unsubscribe([PFX + self.code + t for t in ("/state", "/m", "/h", "/u/" + str(self.me))]
                                   + [PFX + self.code + "/u/" + b for b in (self.dbg_bots() if self.S else [])])
            except Exception:
                print(traceback.format_exc(), flush=True)
            self.host = False
            self.S = self.me = self.code = self.tok = self._last = self._ph = self._state_pkt = None
            self.best, self.off, self._lm_sent, self.samples = 1e9, 0, 0, []
            self.kpos, self._kp_t = None, 0
            self.toks = {}
            self.held = self._pending = False
            if self.vmic != "off":
                self.vmic = "off"
                self.write_ctl()
        for w in Window.children[:]:  # close any map / scanner popup
            if isinstance(w, ModalView):
                w.dismiss()
        self.audio(None)
        self.sync_service()

    def set_status(self, text):
        if self.status and self.status.text != text:
            self.status.text = text
            self.status.color = STATUS_COL.get(text.split()[0], TEXT)

    # ---------- actions ----------
    def revive(self, payload):
        tok = payload.strip().split("-")[-1]  # QR is "id-1234", typed is "1234"
        if len(tok) == 4 and tok.isdigit():
            self.send(t="revive", tok=tok)

    def scan(self, *a):
        if not HAVE_SCAN:
            return self.type_code("Scanner unavailable (%s). Type the code instead." % SCAN_ERR[:80])
        pv = QRPreview()
        st = {"torch": False, "done": False}
        tbtn = Btn("Flashlight: OFF", "secondary", height=dp(56))

        def got(txt):  # called on the UI thread when a QR is read
            tok = txt.strip().split("-")[-1]
            if st["done"] or not (len(tok) == 4 and tok.isdigit()):  # ignore QR codes that aren't ours
                return
            st["done"] = True
            self.revive(txt)
            pop.dismiss()

        def torch(*a):
            st["torch"] = not st["torch"]
            try:
                pv.flash("on" if st["torch"] else "off")  # Camera4Kivy: torch states are on/off
                tbtn.text = "Flashlight: ON" if st["torch"] else "Flashlight: OFF"
            except Exception:
                st["torch"] = False
                tbtn.text = "No flashlight"
                print(traceback.format_exc(), flush=True)

        def start(dt):
            try:
                pv.connect_camera(camera_id="back", enable_analyze_pixels=True, analyze_pixels_resolution=720)
            except Exception as e:
                print(traceback.format_exc(), flush=True)
                pop.dismiss()
                self.type_code("Camera failed (%s). Type the code instead." % type(e).__name__)

        def cleanup(*a):  # runs however the popup closes: release the camera and switch the torch off
            self._cam_hold = max(0, self._cam_hold - 1)
            try:
                if st["torch"]:
                    pv.flash("off")
            except Exception:
                pass
            try:
                pv.disconnect_camera()
            except Exception:
                pass
        self._cam_hold += 1  # the spectator camera steps aside while the scanner uses the camera
        pv.on_code = got
        tbtn.bind(on_release=torch)
        row = BoxLayout(size_hint_y=None, height=dp(56), spacing=dp(8))
        row.add_widget(tbtn)
        row.add_widget(B("Type code", lambda b: (pop.dismiss(), self.type_code()), kind="secondary"))
        row.add_widget(B("Back", lambda b: pop.dismiss(), kind="secondary"))
        box = BoxLayout(orientation="vertical", spacing=dp(8))
        box.add_widget(pv)
        box.add_widget(row)
        pop = popup("Scan the downed player's QR", box, size_hint=(.96, .92))
        pop.bind(on_dismiss=cleanup)
        pop.open()
        Clock.schedule_once(start, .4)  # let the preview get a size before the camera connects

    def type_code(self, note=None, *a):
        note = note if isinstance(note, str) else None  # button presses pass the button here
        tbox = field("4-digit code", input_filter="int", input_type="number", font_size=sp(36), height=dp(76))
        ti = tbox.ti
        box = BoxLayout(orientation="vertical", spacing=dp(10), padding=[dp(6), dp(10), dp(6), dp(6)])
        pop = popup("Revive code", box, size_hint=(.9, None), height=dp(270))
        for w in (L(note or "Type the downed player's 4-digit code.", 15, MUTED, align="center"), tbox,
                  B("Back", lambda b: pop.dismiss(), kind="secondary")):
            box.add_widget(w)
        ti.bind(text=lambda i, v: len(v) == 4 and (self.revive(v), pop.dismiss()))
        ti.bind(on_text_validate=lambda i: (self.revive(i.text), pop.dismiss()))
        pop.open()
        Clock.schedule_once(lambda dt: setattr(ti, "focus", True), .3)

    # ---------- generators (survivors): stand on the spot, play the minigame, the match timer shrinks ----------
    def on_gen(self, g):
        """True if my latest GPS fix is on generator g's 10 m spot. A fix that is too old proves nothing, so it counts
        as 'not there'; a fix that says it is inaccurate gets up to GEN_GPS_SLACK metres of benefit of the doubt."""
        f = self.fix
        if not f or ms() - f[3] > GEN_FIX_MAX_AGE:
            return False
        slack = min(f[2] or 0, GEN_GPS_SLACK)
        return dist_m(f, (g["la"], g["lo"])) - slack <= GEN_RADIUS

    def gen_near(self):
        """Index of an unfinished generator I am standing on, or None."""
        for n, g in enumerate(gens_on(self.S)):
            if g.get("d", 0) < GEN_STEPS and self.on_gen(g):
                return n
        return None

    def gen_tick(self, S, me):
        """Keep the Repair button's text and colour up to date as the survivor walks around."""
        b = self.genbtn
        if b is None or b.parent is None:
            return
        gens = gens_on(S)
        n = self.gen_near()
        if n is not None:
            txt, on = "Repair generator %d  (%d/%d)" % (n + 1, gens[n].get("d", 0), GEN_STEPS), True
        else:
            fin = sum(1 for g in gens if g.get("d", 0) >= GEN_STEPS)
            txt = ("All generators repaired" if fin >= len(gens) else
                   "Generators repaired: %d/%d - find the next one" % (fin, len(gens)))
            on = False
        if b.text != txt:
            b.text = txt
        if getattr(b, "_on", None) != on:
            b._on = on
            b.bg = hx("#2E8F63") if on else SURF2
            b._fc.rgb = list(b.bg[:3])

    def use_gen(self, btn):
        S = self.S
        me = S and S["players"].get(self.me)
        if not me or me["role"] == "killer" or me["down"] or S["phase"] != "play" or self._gen_game:
            return
        n = self.gen_near()
        if n is None:
            self._toast = ("Walk onto a generator first - they are on your map.", ms() + 4000, AMBER)
            return
        if self.hnow() < S["start"]:
            self._toast = ("The game hasn't started yet.", ms() + 3000, AMBER)
            return
        self.gen_game(n)

    def gen_game(self, gi):
        """The repair minigame: a needle sweeps the dial, tap when it is over the green zone, GEN_HITS times in a row
        (a miss starts over). Leave the spot and you have GEN_GRACE_MS to be back, or the minigame is cancelled (the
        repairs already finished stay)."""
        S = self.S
        st = {"ang": 0.0, "hits": 0, "out": None, "lock": 0, "end": False}
        dial = Dial()
        hits = L("", 20, bold=True, align="center")
        warn = L("", 15, AMBER, bold=True, align="center")

        def new_zone():  # at least 80 degrees ahead of the needle, so tapping at once can't hit it
            dial.zone = ((st["ang"] + random.uniform(80, 280)) % 360, GEN_ZONE)

        def paint_hits():
            hits.text = "Hits in a row: %d / %d" % (st["hits"], GEN_HITS)

        def close(msg=None, col=AMBER):
            if st["end"]:
                return
            st["end"] = True
            ev.cancel()
            pop.dismiss()
            if msg:
                self._toast = (msg, ms() + 4000, col)

        def finish():
            self.send(t="gen", g=gi)
            self.vibrate([0, 60, 60, 60, 60, 160])
            cut = gen_cut(self.S or {})
            close("Repair done! -%s on the match timer." % rel_label(cut) if cut else "Repair done!", GREEN)

        def tap(*a):
            if st["end"] or ms() < st["lock"]:
                return
            c, w = dial.zone
            if abs((st["ang"] - c + 180) % 360 - 180) <= w / 2 + GEN_TOL:
                st["hits"] += 1
                self.vibrate([0, 40])
                if st["hits"] >= GEN_HITS:
                    return finish()
            else:
                st["hits"], st["lock"] = 0, ms() + 350  # a miss: start the count again, brief pause
                self.vibrate([0, 140])
            new_zone()
            paint_hits()

        def frame(dt):
            if st["end"]:
                return False
            S2 = self.S
            me = (S2 or {}).get("players", {}).get(self.me)
            g = (gens_on(S2) if S2 else [])[gi:gi + 1]
            if (not S2 or S2["phase"] != "play" or not me or me["down"] or me["role"] == "killer" or not g
                    or g[0].get("d", 0) >= GEN_STEPS):
                return close()  # the round ended, you went down, or the generator was finished by someone else
            st["ang"] = (st["ang"] + GEN_SPEED * dt) % 360
            dial.ang = st["ang"]
            dial.redraw()
            if self.on_gen(g[0]):
                st["out"], warn.text = None, ""
            else:
                now = ms()
                st["out"] = st["out"] or now
                left = GEN_GRACE_MS - (now - st["out"])
                if left <= 0:
                    return close("Repair cancelled: you left the generator area.")
                warn.text = "Get back on the generator! %.1f s" % (left / 1000.0)

        dial.on_tap = tap
        box = BoxLayout(orientation="vertical", spacing=dp(8), padding=dp(6))
        for w in (dial, hits, warn, B("TAP", tap, kind="good", height=dp(76)),
                  B("Cancel", lambda b: close(), kind="secondary")):
            box.add_widget(w)
        d = (gens_on(S)[gi] if gi < len(gens_on(S)) else {}).get("d", 0)
        pop = popup("Generator %d  -  repair %d of %d" % (gi + 1, min(d + 1, GEN_STEPS), GEN_STEPS), box,
                    size_hint=(.94, .88), auto_dismiss=False)
        self._gen_game = pop
        pop.bind(on_dismiss=lambda *x: setattr(self, "_gen_game", None))
        new_zone()
        paint_hits()
        ev = Clock.schedule_interval(frame, 1 / 60.0)
        pop.open()

    # ---------- map ----------
    def no_map(self):
        box = BoxLayout(orientation="vertical", spacing=dp(10), padding=dp(10))
        pop = popup("Map unavailable", box, size_hint=(.9, None), height=dp(220))
        box.add_widget(L("This build does not include the map module.\n%s" % MAP_ERR[:150], 14, MUTED, align="center"))
        box.add_widget(B("Back", lambda b: pop.dismiss(), kind="secondary"))
        pop.open()

    def set_ring(self, mv, area):
        if mv.lyr:
            mv.remove_layer(mv.lyr)
        mv.lyr = None
        if area:
            lyr = AreaLayer()
            lyr.area = area
            mv.add_layer(lyr)
            lyr.reposition()
            mv.lyr = lyr

    def map_view(self, area, cls=None):
        f = self.fresh_fix()
        lk = self._lastknown
        c = area or ({"la": f[0], "lo": f[1]} if f else ({"la": lk[0], "lo": lk[1]} if lk else None))
        mv = (cls or MapView)(lat=c["la"] if c else 0, lon=c["lo"] if c else 0, zoom=17 if c else 3,
                              map_source=MapSource(url=SAT_URL, cache_key="esri_sat", min_zoom=1, max_zoom=19,
                                                   image_ext="jpg", attribution="Esri World Imagery"))
        mv.lyr = None
        self.set_ring(mv, area)
        return mv

    def open_map(self, *a):
        if not HAVE_MAP:
            return self.no_map()
        mv = self.map_view(self.S.get("area"))
        box = BoxLayout(orientation="vertical", spacing=dp(8))
        box.add_widget(mv)
        info = L("Checking map tiles...", 12, MUTED, align="center")
        tile_probe(lambda m: setattr(info, "text", m))
        box.add_widget(info)
        box.add_widget(B("Back", lambda b: pop.dismiss(), kind="secondary"))
        pop = popup("Map", box, size_hint=(.96, .9))
        st = {"m": None, "f": None}
        me = (self.S.get("players") or {}).get(self.me)
        if me and me["role"] == "killer":  # the killer's pings stay on the map for the whole match
            plab = L(self.ping_line(self.hnow()), 14, AMBER, align="center")
            box.add_widget(plab, index=len(box.children))
            lyr = PingLayer()
            lyr.pings = self.pings
            mv.add_layer(lyr)
            lyr.reposition()

            def refresh():
                plab.text = self.ping_line(self.hnow())
                lyr.reposition()
            self._ping_refresh = refresh
            Clock.schedule_interval(lambda dt: refresh() if self._ping_refresh is refresh else False, 5)
            pop.bind(on_dismiss=lambda *x: setattr(self, "_ping_refresh", None))

        live = LiveLayer()  # last-survivor reveal: the other side's live dot (empty the rest of the time)
        mv.add_layer(live)
        genl = GenLayer()  # generators are drawn for everyone, the killer included
        mv.add_layer(genl)
        dots = DotsLayer()  # the killer: the decoys' signals; a decoy: the other survivors, live
        mv.add_layer(dots)

        def upd(dt):  # move the "you" marker when a new GPS fix arrives, and the other side's live dot
            genl.gens = gens_on(self.S) if self.S else []
            genl.reposition()
            dots.pts = self.map_dots()
            dots.reposition()
            f = self.fresh_fix()
            if f and f[:2] != st["f"]:
                st["f"] = f[:2]
                if st["m"]:
                    mv.remove_marker(st["m"])
                st["m"] = MapMarker(lat=f[0], lon=f[1])
                mv.add_marker(st["m"])
            lp, S, h = self.lpos, self.S, self.hnow()
            if lp and S and self.lms_left(h):
                other = (S["players"].get(lp["id"]) or {})
                live.pt = (lp["la"], lp["lo"], "KILLER" if other.get("role") == "killer" else other.get("n", "Survivor"))
            elif self.tpos and S and self.trk_left(h):  # tracker: the killer, fading out
                live.pt = (self.tpos["la"], self.tpos["lo"], "KILLER", max(.12, self.trk_frac(h)))
            else:
                live.pt = None
            live.reposition()
        ev = Clock.schedule_interval(upd, .5)
        pop.bind(on_dismiss=lambda *x: ev.cancel())
        upd(0)
        pop.open()

    def set_ngen(self, label):
        """Host: how many generators the game has (from the spinner)."""
        try:
            n = int(label.split()[0])
        except ValueError:  # "No generators"
            n = 0
        with self.lock:
            if self.S and self.S["phase"] == "lobby" and self.S.get("ngen") != n:
                self.S["ngen"] = n
                self.pub_state()

    def pick_class(self, v):
        """A class was picked in the lobby. If somebody took the last slot first the host refuses it, and then the
        screen is redrawn so the picker shows the class you really have."""
        self.send(t="cls", cls=v)

        def recheck(dt):
            me = ((self.S or {}).get("players") or {}).get(self.me)
            if me and self.S["phase"] == "lobby" and me["cls"] != v:
                self.render()
        Clock.schedule_once(recheck, 2)

    def pick_gens(self, *a):
        """Host: tap the map to place the generators, one 10 m wide spot per tap, up to the amount chosen."""
        if not HAVE_MAP:
            return self.no_map()
        S = self.S
        want = int(S.get("ngen") or 0)
        if want < 1:
            return
        st = {"g": [{"la": g["la"], "lo": g["lo"], "d": 0} for g in (S.get("gens") or [])[:want]]}
        mv = self.map_view(S.get("area"), PickMap)
        lyr = GenLayer()
        lyr.gens, lyr.progress = st["g"], False
        mv.add_layer(lyr)
        info = L("", 14, MUTED, align="center")
        st["del"] = False  # delete mode: a tap on a generator removes it

        def paint(msg=None):
            n = len(st["g"])
            if st["del"]:
                info.text = msg or "DELETE MODE: tap a generator to remove it. Tap 'Delete' again to go back to placing."
            else:
                info.text = msg or (("Tap the map to place generator %d of %d (each spot is %d m wide)." % (
                    n + 1, want, GEN_RADIUS * 2)) if n < want else
                    "All %d placed. Save, or use Delete / Undo to move one." % want)
            lyr.reposition()

        def hit(la, lo):
            """Index of the generator nearest to the tap, if the tap is close enough on screen, else None."""
            tx, ty = mv.get_window_xy_from(la, lo, mv.zoom)
            best, bd = None, dp(40)
            for i, g in enumerate(st["g"]):
                gx, gy = mv.get_window_xy_from(g["la"], g["lo"], mv.zoom)
                d = ((gx - tx) ** 2 + (gy - ty) ** 2) ** .5
                if d <= bd:
                    best, bd = i, d
            return best

        def pick(la, lo):
            if st["del"]:
                i = hit(la, lo)
                if i is None:
                    return paint("No generator there. Tap right on one to delete it.")
                st["g"].pop(i)
                return paint("Generator removed. %d left." % len(st["g"]))
            a = S.get("area")
            if len(st["g"]) >= want:
                return paint("All %d are placed - Undo one to move it." % want)
            if a and dist_m((la, lo), (a["la"], a["lo"])) > a["r"]:
                return paint("That spot is outside the play area.")
            st["g"].append({"la": round(la, 6), "lo": round(lo, 6), "d": 0})
            paint()

        def undo(b):
            if st["g"]:
                st["g"].pop()
            paint()

        def toggle_del(b):
            st["del"] = not st["del"]
            b.text = "Done deleting" if st["del"] else "Delete"
            paint()

        def clear(b):
            st["g"].clear()
            paint()

        def save(b):
            with self.lock:
                self.S["gens"] = [{"la": g["la"], "lo": g["lo"], "d": 0} for g in st["g"]]
                self.pub_state()
            pop.dismiss()
        mv.on_pick = pick
        row = BoxLayout(size_hint_y=None, height=dp(56), spacing=dp(8))
        row.add_widget(B("Save", save, kind="good"))
        row.add_widget(B("Delete", toggle_del, kind="secondary"))
        row.add_widget(B("Undo", undo, kind="secondary"))
        row.add_widget(B("Clear", clear, kind="secondary"))
        row.add_widget(B("Back", lambda b: pop.dismiss(), kind="secondary"))
        box = BoxLayout(orientation="vertical", spacing=dp(8))
        tinfo = L("Checking map tiles...", 12, MUTED, align="center")
        tile_probe(lambda m: setattr(tinfo, "text", m))
        for w in (info, mv, tinfo, row):
            box.add_widget(w)
        pop = popup("Generators", box, size_hint=(.96, .94))
        paint()
        pop.open()

    def pick_area(self, *a):
        if not HAVE_MAP:
            return self.no_map()
        cur = self.S.get("area")
        st = {"a": dict(cur) if cur else None}
        mv = self.map_view(st["a"], PickMap)
        spin = SafeSpinner(text="%d m" % (st["a"]["r"] if st["a"] else 300),
                           values=["100 m", "200 m", "300 m", "500 m", "800 m"])

        def pick(la, lo):
            st["a"] = {"la": round(la, 5), "lo": round(lo, 5), "r": int(spin.text.split()[0])}
            self.set_ring(mv, st["a"])

        def radius(i, v):
            if st["a"]:
                st["a"]["r"] = int(v.split()[0])
                self.set_ring(mv, st["a"])

        def clear(b):
            st["a"] = None
            self.set_ring(mv, None)

        def save(b):
            with self.lock:
                self.S["area"] = st["a"]
                self.pub_state()
            pop.dismiss()
        mv.on_pick = pick
        spin.bind(text=radius)
        row = BoxLayout(size_hint_y=None, height=dp(56), spacing=dp(8))
        row.add_widget(B("Save", save, kind="good"))
        row.add_widget(B("Clear", clear, kind="secondary"))
        row.add_widget(B("Back", lambda b: pop.dismiss(), kind="secondary"))
        box = BoxLayout(orientation="vertical", spacing=dp(8))
        info = L("Checking map tiles...", 12, MUTED, align="center")
        tile_probe(lambda m: setattr(info, "text", m))
        for w in (L("Tap the map to set the centre, then pick a radius.", 14, MUTED, align="center"), mv, info,
                  spin, row):
            box.add_widget(w)
        pop = popup("Play area", box, size_hint=(.96, .94))
        gl = L(self.gps_line(), 12, AMBER, align="center")
        box.add_widget(gl, index=2)  # between the radius spinner and the tile-check line
        cen = {"done": bool(cur or self.fresh_fix())}

        def watch(dt):
            gl.text = self.gps_line()
            f = self.fresh_fix()
            if f and not cen["done"]:  # the first fix arrived after the map opened: go there
                cen["done"] = True
                mv.center_on(f[0], f[1])
                mv.zoom = 17
        ev = Clock.schedule_interval(watch, 1)
        pop.bind(on_dismiss=lambda *x: ev.cancel())
        pop.open()

    # ---------- timers + audio ----------
    def tick(self, dt):
        if self.net is not None and self.net.parent is self.body:
            try:
                up = bool(self.c and self.c.is_connected())
            except Exception:
                up = self.up
            if up:
                t, c = "server: connected", GREEN
            elif self.host:
                t, c = "server: NOT connected - nobody can join this room", RED_T
            else:
                t, c = "server: connecting... (no connection yet)", AMBER
            if self.net.text != t:
                self.net.text, self.net.color = t, c
        try:
            self.cam_tick()
        except Exception:  # the spectator camera must never take the game down
            print(traceback.format_exc(), flush=True)
        S = self.S
        if not S:
            return
        if S["phase"] != "play" or self.me not in S["players"]:
            self.kpos, self._kp_t = None, 0
            self.lpos, self._lp_t = None, 0
            self.tpos, self._tp_t = None, 0
            self.pings, self._ping_arm = [], 0
            self.fpos, self._fp_t = {}, 0
            self.dsigs, self._decoy_t = {}, 0
            self._preloaded = False
            self._stun_until, self._stunned = None, False
            return self.audio(None)
        h, me = self.hnow(), S["players"][self.me]
        self.stun_cue_tick(h, me)
        if self.genbtn is not None:
            self.gen_tick(S, me)
        if self.decoybtn is not None:
            self.decoy_tick(S, me)
        self.check_svc_music()
        self.check_svc_voice()
        if not self._preloaded and (not self.svc or self.svc_music_failed):
            self.preload_songs(me)
        if self.timer:
            if h < S["start"]:
                self.timer.text = "%d" % ceil((S["start"] - h) / 1000)
            else:
                if counts_down(S):
                    self.timer.text = "%02d:%02d" % divmod(int(ceil(max(0, S["end"] - h) / 1000)), 60)
                else:  # no time limit: count up instead
                    self.timer.text = "+" + fmt_t((h - S["start"]) / 1000)
        if self.status and h < S["start"]:
            self.set_status("GET READY")
        elif self.status and me["role"] == "killer":
            if h < S["rel"]:
                self.set_status("RELEASE IN %d" % ceil((S["rel"] - h) / 1000))
            elif h < S["stun"]["until"]:
                self.set_status("STUNNED %d" % ceil((S["stun"]["until"] - h) / 1000))
            else:
                self.set_status("HUNT")
        elif self.status:
            self.set_status("DOWN" if me["down"] else ("RUN" if h < S["rel"] else "SURVIVE"))
        self.radar_tick(h, me)
        if self.zone:
            a, f = S.get("area"), self.fresh_fix()
            out = bool(a and f and dist_m(f, (a["la"], a["lo"])) > a["r"])
            tz, zc = self._toast, AMBER
            if tz and ms() < tz[1]:
                zt, zc = tz[0], tz[2]
            elif out:
                zt = "Outside the play area - head back!"
            elif me["role"] == "killer" and h < S["stun"]["until"]:
                zt = "Stunned by %s!" % (S["stun"].get("by") or "a survivor")
            elif self.lms_live(h, me):
                zt = "The killer sees you live - keep moving!" if me["role"] != "killer" else "The last survivor is visible live!"
            else:
                zt = "The killer pinged your location!" if ms() < self._ping_flash else ""
            if self.zone.text != zt:
                self.zone.text = zt
            if tuple(self.zone.color) != tuple(zc):
                self.zone.color = zc
        self.vol = (QUIET_VOL if S["end"] - h < QUIET_LAST else 1.0) * self.song_vol  # song volume only, not the phone's
        cs = self.snd.get(self.cur) if self.cur else None
        if cs and cs.volume != self.vol:
            cs.volume = self.vol
        if S["lm"] and h >= S["lm_at"]:
            key = "lastman"
        elif me["role"] == "killer" and h >= S["rel"]:
            key = "killer"
        else:
            key = None
        self.audio(key if self.song_on else None)  # song_on: this player's own switch

    def sync_service(self):
        """The service starts as soon as we are in a room (so voice is already connected when the round starts)
        and stops when we leave it."""
        S = self.S
        want = bool(S) and self.me in S["players"]
        playing = want and S["phase"] == "play"
        if want and not self.svc:
            try:
                from android import AndroidService
            except ImportError:  # not on Android: the app plays the music itself
                return
            try:
                self.svc_music_failed = False
                for fn in ("music.json", "voicestat.json"):  # old status files must not pass for a live service
                    try:
                        os.remove(os.path.join(self.user_data_dir, fn))
                    except OSError:
                        pass
                self._svc_t0, self._dead_fb = time.time(), False
                try:  # the mic permission is only asked together with location; ask again if it was denied
                    from android.permissions import Permission, request_permissions, check_permission
                    if not check_permission(Permission.RECORD_AUDIO):
                        request_permissions([Permission.RECORD_AUDIO])
                except Exception:
                    print(traceback.format_exc(), flush=True)
                self.vmic = "off"
                self._svc_playing = False
                self.write_ctl()
                svc = AndroidService("TAG", "Game running")
                svc.start(json.dumps({"code": self.code, "me": self.me, "off": self.off,
                                      "track": self.track or "", "tracks": TRACKS,
                                      "ctl": os.path.join(self.user_data_dir, "voice.json")}))
                self.svc = svc
            except Exception:  # service not in this build: fall back to in-app audio
                print(traceback.format_exc(), flush=True)
        elif not want and self.svc:
            try:
                self.svc.stop()
            except Exception:
                print(traceback.format_exc(), flush=True)
            self.svc = None
        if playing and not self._svc_playing and self.svc:  # a new round
            try:
                os.remove(os.path.join(self.user_data_dir, "music.json"))
            except OSError:
                pass
            self.svc_music_failed = self._dead_fb = False
            self.music_err, self._music_mtime = "", 0
            self._svc_t0 = time.time()
            self.vmic = "off"  # every game starts with the mic off
            self.write_ctl()  # also tells the service the killer theme picked in the lobby
        self._svc_playing = playing

    def svc_report(self):
        """The service's latest status, or None if it isn't reporting (never started, crashed, or killed)."""
        now = time.time()
        c = getattr(self, "_svc_rep", None)
        if c and now - c[0] < .25:  # the UI tick runs 20 times a second, the service writes 4: don't hit the disk each tick
            return c[1]
        d = None
        try:
            with open(os.path.join(self.user_data_dir, "voicestat.json")) as f:
                d = json.load(f)
            if now - d.get("t", 0) >= 4:  # the service rewrites it four times a second
                d = None
        except Exception:
            d = None
        self._svc_rep = (now, d)
        return d

    def check_svc_voice(self):
        """Watch the background service: show what its voice chat is doing, and if it isn't running at all, play the
        song in the app instead of leaving the game silent."""
        if not self.svc:
            return
        d = self.svc_report()
        lb = getattr(self, "vstat", None)
        if d is None:
            waited = time.time() - self._svc_t0
            if waited > 10 and not self.svc_music_failed:  # python startup in the service takes a few seconds
                self.svc_music_failed = self._dead_fb = True
                self.music_err = "background service is not running, playing the song in-app"
                self.cur = None  # let audio() start the song here on the next tick
            if lb is not None:
                lb.text = "voice: background service not running (%ds)" % waited
            return
        if self._dead_fb:  # it came up after all: hand the song back to it
            self._dead_fb = self.svc_music_failed = False
            self.music_err = ""
        if lb is None:
            return
        t = "voice: %s | game %s | mic %s (level %d) | sent %d | received %d | played %d" % (
            d.get("mqtt", "?"), d.get("game", "?"), d.get("mic", "?"), d.get("peak", 0), d.get("sent", 0),
            d.get("rx", 0), d.get("played", 0))
        t += "\nmic permission %s | read %s | button %s | song %s | sdk %s/%s | fgs type %s" % (
            d.get("perm", "?"), d.get("rd", "?"), d.get("ctl", "?"), d.get("song", "?"), d.get("sdk", "?"),
            d.get("tgt", "?"), d.get("fgs", "?"))
        if d.get("err"):
            t += "\n" + d["err"]
        healthy = d.get("mqtt") == "connected" and not d.get("err") and d.get("mic") in ("idle", "recording")
        if healthy:
            t = ""  # nothing to report: keep the screen clean
        if lb.text != t:
            lb.text = t

    def check_svc_music(self):
        """Read the music status the background service writes (music.json). If the service can't play the song,
        the app plays it itself (works with the screen on) and the reason is shown on screen."""
        if not self.svc:
            return
        now = time.time()
        if now - getattr(self, "_music_chk", 0) < .25:  # (a file stat 20 times a second is wasted work)
            return
        self._music_chk = now
        try:
            p = os.path.join(self.user_data_dir, "music.json")
            m = os.path.getmtime(p)
            if m == self._music_mtime:
                return
            self._music_mtime = m
            with open(p) as f:
                d = json.load(f)
        except Exception:
            return
        st = d.get("state")
        if st == "ok":
            self.music_err = ""
        elif st == "fallback":
            self.music_err = "gapless player failed, using basic player: " + d.get("err", "")
        elif st == "failed":
            self.music_err = "background music failed, playing in-app: " + d.get("err", "")
            self.svc_music_failed = True
            self.cur = None  # let audio() start the song in the app on the next tick

    def write_ctl(self):
        """Tell the background service the voice + song settings (it reads this small file)."""
        try:
            with self._ctl_lock:  # the UI thread and the clock-sync thread both write this file: one at a time
                p = os.path.join(self.user_data_dir, "voice.json")
                with open(p + ".tmp", "w") as f:
                    json.dump({"mic": self.vmic, "hear": self.vhear, "song": self.song_on, "song_vol": self.song_vol,
                               "vgain": self.voice_gain, "off": self.off, "track": self.track or ""}, f)
                os.replace(p + ".tmp", p)
        except Exception:
            print(traceback.format_exc(), flush=True)

    def load_settings(self):
        try:
            with open(os.path.join(self.user_data_dir, "settings.json")) as f:
                d = json.load(f)
            self.song_on = bool(d.get("song_on", True))
            self.song_vol = max(0.0, min(1.0, float(d.get("song_vol", 1.0))))
            self.voice_gain = max(0.0, min(5.0, float(d.get("voice_gain", 2.5))))
            self.vhear = bool(d.get("hear", True))
            self.tap_mode = bool(d.get("tap_mode", False))
            self.cam_share = bool(d.get("cam_share", True))
        except Exception:
            pass  # first run, or an unreadable file: keep the defaults

    def save_settings(self):
        try:
            p = os.path.join(self.user_data_dir, "settings.json")
            with open(p + ".tmp", "w") as f:
                json.dump({"song_on": self.song_on, "song_vol": self.song_vol, "voice_gain": self.voice_gain,
                           "hear": self.vhear, "tap_mode": self.tap_mode, "cam_share": self.cam_share}, f)
            os.replace(p + ".tmp", p)
        except Exception:
            print(traceback.format_exc(), flush=True)

    # ---------- voice chat controls ----------
    def voice_panel(self, killer):
        """Big, labelled talk buttons. They change colour and text while the mic is live, so it is obvious what
        is happening. (Hold mode: hold while speaking. Tap mode: tap to start, tap again to stop.)"""
        card = Card(padding=[dp(12), dp(10)], spacing=dp(6))
        self._ptt_btns = {}
        row = BoxLayout(size_hint_y=None, height=dp(72), spacing=dp(8))
        modes = [("all", "TALK TO\nEVERYONE")] if killer else [("team", "TALK TO\nSURVIVORS"), ("all", "TALK TO\nEVERYONE")]
        for mode, text in modes:
            b = Btn(text, "primary", height=dp(72))
            b.font_size = sp(14)
            b.idle_text = text
            b.bind(state=lambda i, st, m=mode: self.on_talk_btn(m, st))
            self._ptt_btns[mode] = b
            row.add_widget(b)
        sb = Btn("SOUND\nsettings", "secondary", height=dp(72))  # song on/off, song + voice volume
        sb.font_size, sb.size_hint_x = sp(13), .6
        sb.bind(on_release=self.open_sound)
        row.add_widget(sb)
        card.add_widget(row)
        self.ptt_hint = L("", 13, MUTED, align="center")
        card.add_widget(self.ptt_hint)
        self.paint_ptt()
        return card

    def on_talk_btn(self, mode, st):
        if self.tap_mode:
            if st == "down":  # tap once to start, tap again to stop
                self.ptt("off" if self.vmic == mode else mode)
        else:
            self.ptt(mode if st == "down" else "off")  # the mic is live only while the button is held

    def paint_ptt(self):
        """Show on the buttons whether the mic is live."""
        try:
            for mode, b in self._ptt_btns.items():
                live = self.vmic == mode
                b.text = ("TALKING...\n(tap to stop)" if self.tap_mode else "TALKING...\n(let go to stop)") if live \
                    else b.idle_text
                b.bg = hx("#2E8F63") if live else RED
                b._fc.rgb = list(b.bg[:3])
            if self.ptt_hint is not None:
                if self.vmic != "off":
                    self.ptt_hint.text, self.ptt_hint.color = "Your microphone is ON - others can hear you", GREEN
                elif self.tap_mode:
                    self.ptt_hint.text, self.ptt_hint.color = "Tap a button to start talking, tap again to stop", MUTED
                else:
                    self.ptt_hint.text, self.ptt_hint.color = "Press and HOLD a button while you speak, let go to stop", MUTED
        except Exception:
            print(traceback.format_exc(), flush=True)

    def open_sound(self, *a):
        """Song on/off, song volume, voice volume, hear others, hold/tap talk mode."""
        box = BoxLayout(orientation="vertical", spacing=dp(8), padding=dp(4))

        def tint(btn, on):
            btn.bg = hx("#2E8F63") if on else SURF2
            btn._fc.rgb = list(btn.bg[:3])

        def paint():
            song_b.text = "Song: ON" if self.song_on else "Song: OFF (muted)"
            hear_b.text = "Hear other players: ON" if self.vhear else "Hear other players: OFF"
            mode_b.text = "Talk buttons: TAP (tap to start / stop)" if self.tap_mode else "Talk buttons: HOLD (hold while speaking)"
            tint(song_b, self.song_on)
            tint(hear_b, self.vhear)
            tint(mode_b, False)

        def flip(attr):
            def cb(b):
                setattr(self, attr, not getattr(self, attr))
                if attr == "tap_mode" and self.vmic != "off":  # switching style: stop a live mic
                    self.ptt("off")
                self.write_ctl()
                paint()
                self.paint_ptt()
            return cb

        song_b = B("", flip("song_on"), kind="secondary", height=dp(48))
        hear_b = B("", flip("vhear"), kind="secondary", height=dp(48))
        mode_b = B("", flip("tap_mode"), kind="secondary", height=dp(48))

        def slider(fmt, lo, hi, val, on_change):
            lab = L(fmt % val, 15)
            sl = Slider(min=lo, max=hi, value=val, step=1, size_hint_y=None, height=dp(44),
                        cursor_size=(dp(30), dp(30)), value_track=True, value_track_color=RED)

            def ch(i, v):
                lab.text = fmt % v
                on_change(v)
                self.write_ctl()
            sl.bind(value=ch)
            return lab, sl

        def set_song(v):
            self.song_vol = v / 100.0

        def set_voice(v):
            self.voice_gain = v / 100.0
        for w in (song_b,) + slider("Song volume: %d%%", 0, 100, round(self.song_vol * 100), set_song) \
                + slider("Voice volume: %d%%", 0, 500, round(self.voice_gain * 100), set_voice) \
                + (hear_b, mode_b):
            box.add_widget(w)
        box.size_hint_y = None
        box.bind(minimum_height=box.setter("height"))
        sc = scroller()
        sc.add_widget(box)
        wrap = BoxLayout(orientation="vertical", spacing=dp(8))
        wrap.add_widget(sc)
        pop = popup("Sound", wrap, size_hint=(.94, .82))
        wrap.add_widget(B("Done", lambda b: pop.dismiss(), kind="primary", height=dp(52)))
        pop.bind(on_dismiss=lambda *x: self.save_settings())
        paint()
        pop.open()

    def ptt(self, mode):
        """Push-to-talk: 'off' / 'team' / 'all'. While held (hold mode), screen rebuilds are postponed so the button survives."""
        if mode == self.vmic:
            return
        self.vmic = mode
        self.held = mode != "off" and not self.tap_mode
        self.write_ctl()
        self.paint_ptt()
        if not self.held and self._pending:
            self._pending = False
            Clock.schedule_once(lambda dt: self.render())

    # Opening a song (esp. the 4.7 MB lastman.ogg) can take a while, so it never happens on the UI thread
    # and the in-game songs are loaded during the GET READY countdown, before they are needed.
    def bg_load(self, path, cb, loader=None):
        """Load a sound in a background thread; cb(sound_or_None) runs on the UI thread."""
        def run():
            try:
                s = (loader or SoundLoader.load)(path)
            except Exception:
                print(traceback.format_exc(), flush=True)
                s = None
            Clock.schedule_once(lambda dt: cb(s), 0)
        threading.Thread(target=run, daemon=True).start()

    def load_song(self, path, cb):
        """Like bg_load, but one load per path: later callers just wait for the first one."""
        cbs = self._load_cbs.setdefault(path, [])
        cbs.append(cb)
        if len(cbs) > 1:
            return

        def done(s):
            if s:
                self.snd[path] = s
            for f in self._load_cbs.pop(path, []):
                f(s)
        self.bg_load(path, done, open_game_sound)

    def song_path(self, key):
        if key == "lastman":
            name = self.S.get("lm_track") or ""
            if not name or not os.path.exists(os.path.join(TRACKS, name)):
                name = default_lastman()
        else:
            files = track_list()[0]
            name = self.track or (files[0] if files else "")  # fall back to the first track found
        return name, os.path.join(TRACKS, name)

    def preload_songs(self, me):
        """Start loading this round's songs (only needed when the app plays them itself)."""
        self._preloaded = True
        for k in (("killer", "lastman") if me["role"] == "killer" else ("lastman",)):
            name, path = self.song_path(k)
            if name and os.path.isfile(path) and not self.snd.get(path):
                self.load_song(path, lambda s: None)

    def start_song(self, key, s):
        self.music_err = ""
        self.snd[key] = s
        s.loop = True
        s.volume = self.vol
        s.play()

    def audio(self, key):
        if self.svc and not self.svc_music_failed:
            key = None  # the background service plays the music now
        if key == self.cur:
            return
        old = self.snd.get(self.cur) if self.cur else None
        if old:
            old.stop()
            if isinstance(old, StreamPreview):
                for k in [k for k, v in self.snd.items() if v is old]:
                    del self.snd[k]
        self.cur = key
        if not key:
            return
        name, path = self.song_path(key)
        if not name or not os.path.isfile(path):
            self.music_err = "no music file in the tracks folder" if not name else "missing file " + name
            print("AUDIO:", self.music_err, TRACKS, flush=True)
            self.snd[key] = None
            return
        s = self.snd.get(path)
        if s:
            return self.start_song(key, s)

        def loaded(s):  # not preloaded yet: it starts as soon as it finishes loading
            if not s:
                self.music_err = "could not load " + name
                print("AUDIO:", self.music_err, TRACKS, flush=True)
            elif self.cur == key and (not self.svc or self.svc_music_failed):  # still the song we want
                self.start_song(key, s)
        self.snd[key] = None
        self.load_song(path, loaded)


TagApp().run()
