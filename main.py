import io, json, os, random, string, threading, time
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
from kivy.uix.spinner import Spinner, SpinnerOption
from kivy.uix.dropdown import DropDownException
from kivy.uix.textinput import TextInput
from kivy.uix.scrollview import ScrollView
from kivy.uix.anchorlayout import AnchorLayout
from kivy.uix.widget import Widget
from kivy.core.window import Window
from kivy.graphics import Color, RoundedRectangle
from kivy.metrics import dp, sp
from kivy.utils import escape_markup, get_color_from_hex as hx
from kivy.base import ExceptionHandler, ExceptionManager
import traceback


def show_error(tb):
    """Show a crash traceback on screen (Android hides it otherwise). Safe to call from any thread."""
    print(tb, flush=True)

    def pop(dt):
        lab = Label(text=tb, size_hint_y=None, font_size=12, halign="left", valign="top")
        lab.bind(width=lambda i, w: setattr(i, "text_size", (w, None)),
                 texture_size=lambda i, sz: setattr(i, "height", sz[1]))
        sv = ScrollView()
        sv.add_widget(lab)
        Popup(title="Error - screenshot this", content=sv, size_hint=(.95, .9)).open()
    Clock.schedule_once(pop, 0)


class _ShowErrors(ExceptionHandler):
    def handle_exception(self, inst):
        show_error(traceback.format_exc())
        return ExceptionManager.PASS


ExceptionManager.add_handler(_ShowErrors())

BROKER, PFX = "broker.hivemq.com", "dbdtag/"
CLASSES = ["survivor", "stunner", "healer"]
RADAR_EVERY = 30000  # killer position ping interval (ms)
RADAR_BANDS = [(50, "VERY CLOSE"), (150, "CLOSE"), (400, "NEAR"), (800, "FAR")]  # metres; beyond = VERY FAR
TRACKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracks")  # put .ogg files here; lastman.ogg plays at last man standing


# ---------- look & feel ----------
BG, SURF, SURF2 = hx("#0F1114"), hx("#181B20"), hx("#262B34")
TEXT, MUTED = hx("#ECEEF1"), hx("#98A1AD")
RED, RED_T, GREEN, AMBER = hx("#D23C41"), hx("#F06C70"), hx("#4FB583"), hx("#E5A23A")
WHITE = (1, 1, 1, 1)
Window.clearcolor = BG
try:  # keep the focused text box visible above the on-screen keyboard
    Window.softinput_mode = "below_target"
except Exception:
    pass

CLASS_INFO = {"survivor": "No special ability. Stay alive.",
              "stunner": "Once per game: stun the killer for 5 seconds.",
              "healer": "Once per game: revive a downed survivor."}
CLASS_COL = {"survivor": MUTED, "stunner": AMBER, "healer": GREEN}
STATUS_COL = {"GET": AMBER, "RELEASE": AMBER, "STUNNED": AMBER, "RUN": AMBER,
              "HUNT": RED_T, "DOWN": RED_T, "SURVIVE": GREEN}
BAND_COL = {"VERY CLOSE": "F06C70", "CLOSE": "E5A23A", "NEAR": "ECEEF1", "FAR": "4FB583", "VERY FAR": "4FB583"}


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


def dist_m(a, b):
    """Distance in metres between two (lat, lon, ...) points."""
    la1, lo1, la2, lo2 = radians(a[0]), radians(a[1]), radians(b[0]), radians(b[1])
    h = sin((la2 - la1) / 2) ** 2 + cos(la1) * cos(la2) * sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371000 * asin(sqrt(h))


def band_name(d):
    for lim, name in RADAR_BANDS:
        if d < lim:
            return name
    return "VERY FAR"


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
        self.root = BoxLayout(orientation="vertical", padding=[dp(20), dp(24), dp(20), dp(20)], spacing=dp(12))
        self.lock = threading.RLock()  # host state is touched by the MQTT thread and the UI thread
        self.S = self.me = self.code = self.tok = None
        self.host, self.off, self.best, self.cur = False, 0, 1e9, None
        self.timer = self.status = None
        self.track = self.lm = None
        self._lm_sent = 0
        self.snd = {}
        self.toks = {}
        self._last = None
        self.fix = None  # latest own GPS fix: (lat, lon, accuracy, local ms)
        self.gps_ok = self._gps_on = False
        self.kpos = None  # latest killer-distance reading (survivors)
        self._kp_t = 0  # when the killer last sent a ping
        self.rad = self.kinfo = None
        self.up = False  # MQTT connection is established
        self.connect()  # connect at launch so Host/Join don't wait for DNS + TCP + handshake
        self.start_gps()  # ask for location permission at launch, not while "Connecting..."
        self.home()
        Clock.schedule_interval(self.tick, 0.05)
        return self.root

    # ---------- networking ----------
    def hnow(self):
        return ms() + self.off

    def pub(self, topic, obj, retain=False):
        self.c.publish(PFX + self.code + topic, json.dumps(obj), qos=1, retain=retain)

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
                m = json.loads(msg.payload)
                kind = msg.topic.split("/")[-1]
                if kind == "h" and self.host:
                    # host logic runs right here on the MQTT thread, so joins, clock-sync pings and
                    # game actions are handled even while the app is in the background (the Kivy
                    # clock is paused there)
                    with self.lock:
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
        c.subscribe([(PFX + self.code + "/state", 1), (PFX + self.code + "/m", 1)])
        if self.host:
            c.subscribe(PFX + self.code + "/h", 1)
            self.pub_state()
        Clock.schedule_once(self.joined)

    def joined(self, dt):
        self.send(t="join", n=self.pname)
        for i in range(6):  # NTP-style clock sync, keep the lowest-RTT sample
            Clock.schedule_once(lambda dt: self.send(t="ping", t0=ms()), i * 0.3)

    def on_msg(self, kind, m):
        if kind == "state":
            if not self.host:  # the host's own state object is authoritative; never replace it
                self.S = m
            with self.lock:
                key = json.dumps(self.S, sort_keys=True)
            if key == self._last:  # nothing changed: don't rebuild the screen under the user's finger
                return
            self._last = key
            return self.render()
        if m.get("t") == "kpos":
            return self.on_kpos(m)
        if m.get("to") != self.me:
            return
        if m["t"] == "pong":
            t1 = ms()
            rtt = t1 - m["t0"]
            if rtt < self.best:
                self.best, self.off = rtt, m["th"] + rtt / 2 - t1
        elif m["t"] == "tok":
            self.tok = m["tok"]
            self.render()

    # ---------- radar (GPS) ----------
    def start_gps(self):
        if self._gps_on:
            return
        self._gps_on = True
        try:
            from android.permissions import Permission, request_permissions
        except ImportError:  # not on Android
            return self._gps_begin()

        def done(perms, grants):
            if grants and grants[0]:  # precise location granted
                Clock.schedule_once(lambda dt: self._gps_begin())
        try:
            request_permissions([Permission.ACCESS_FINE_LOCATION, Permission.ACCESS_COARSE_LOCATION], done)
        except Exception:
            print(traceback.format_exc(), flush=True)

    def _gps_begin(self):
        try:
            from plyer import gps
            gps.configure(on_location=self.on_loc, on_status=lambda *a, **k: None)
            gps.start(minTime=2000, minDistance=0)
            self.gps_ok = True
        except Exception:  # radar just stays off; the game still works
            print(traceback.format_exc(), flush=True)
            self.gps_ok = False

    def on_loc(self, **k):  # called from a Java thread
        la, lo = k.get("lat"), k.get("lon")
        if la is None or lo is None:
            return
        fix = (la, lo, k.get("accuracy"))
        Clock.schedule_once(lambda dt: setattr(self, "fix", fix + (ms(),)))

    def fresh_fix(self):
        f = self.fix
        return f if f and ms() - f[3] < 60000 else None

    def on_kpos(self, m):
        if m.get("from") == self.me:
            return
        f = self.fresh_fix()
        self.kpos = {"d": dist_m(f, (m["la"], m["lo"])) if f else None, "at": ms()}

    def radar_text(self, h):
        if not self.gps_ok:
            return "Radar off\nlocation not allowed"
        if h < self.S["rel"]:
            return "Waiting\nstarts when the killer is released"
        k = self.kpos
        if not k:
            return "Scanning..."
        if k["d"] is None:
            return "No GPS signal\ncheck that location is switched on"
        age = int((ms() - k["at"]) / 1000)
        return "KILLER: %s\nupdated %ds ago%s" % (
            band_name(k["d"]), age, "\n(killer signal lost?)" if age > 75 else "")

    def radar_tick(self, h, me):
        S = self.S
        if me["role"] == "killer":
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
                if self.kinfo.text != txt:
                    self.kinfo.text = txt
        elif self.rad and not me["down"]:
            txt = radar_markup(self.radar_text(h))
            if self.rad.text != txt:
                self.rad.text = txt

    # ---------- host logic (authoritative) ----------
    def pub_state(self):
        self.pub("/state", self.S, retain=True)

    def host_handle(self, m):
        S, t, i = self.S, m["t"], m["id"]
        pl = S["players"]
        p = pl.get(i)
        if t == "ping":
            return self.pub("/m", {"t": "pong", "to": i, "t0": m["t0"], "th": ms()})
        if t == "join" and S["phase"] == "lobby":
            pl.setdefault(i, {"n": m["n"], "cls": "survivor", "role": "surv", "down": 0, "used": 0, "lm": None})
        elif not p:
            return
        elif t == "cls" and S["phase"] == "lobby":
            p["cls"] = m["cls"]
        elif t == "trk" and S["phase"] == "lobby":
            p["lm"] = m["lm"]
        elif S["phase"] == "play":
            if t == "down" and p["role"] == "surv" and not p["down"]:
                p["down"] = 1
                while True:  # unique 4-digit code among downed players
                    tk = "".join(random.choices(string.digits, k=4))
                    if tk not in self.toks.values():
                        break
                self.toks[i] = tk
                self.pub("/m", {"t": "tok", "to": i, "tok": self.toks[i]})
            elif t == "down" and p["down"] and i in self.toks:
                self.pub("/m", {"t": "tok", "to": i, "tok": self.toks[i]})
            elif t == "revive":
                tid = next((k for k, v in self.toks.items()
                            if v == m["tok"] and pl.get(k, {}).get("down")), None)
                if p["cls"] == "healer" and not p["used"] and not p["down"] and tid:
                    pl[tid]["down"], p["used"] = 0, 1
                    self.toks.pop(tid, None)
            elif t == "stun":
                b = pl.get(m["by"])
                if p["role"] == "killer" and b and b["cls"] == "stunner" and not b["used"] and not b["down"]:
                    b["used"] = 1
                    S["stun"]["until"] = ms() + 5000
            self.check()
        self.pub_state()

    def check(self):
        S = self.S
        sv = [p for p in S["players"].values() if p["role"] == "surv"]
        alive = [p for p in sv if not p["down"]]
        lm = len(sv) >= 2 and len(alive) == 1
        if lm and not S["lm"]:
            S["lm_at"] = ms() + 3000  # everyone starts the track at this host-clock time
        S["lm"] = lm
        if not alive:
            S["phase"], S["win"] = "over", "killer"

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
                        S["phase"], S["win"] = "over", "survivors"
                        self.pub_state()
            except Exception:
                print(traceback.format_exc(), flush=True)

    def _start(self):
        S = self.S
        if len(S["players"]) < 2:
            return
        k = random.choice(list(S["players"]))
        S["lm_track"] = S["players"][k].get("lm") or "lastman.ogg"
        for i, p in S["players"].items():
            p["role"] = "killer" if i == k else "surv"
        t = ms() + 4000
        S.update(phase="play", start=t, rel=t + 20000, end=t + 900000)
        self.check()
        self.pub_state()

    # ---------- screens ----------
    def msg(self, text):
        self.root.clear_widgets()
        self.root.add_widget(L(text, 20, MUTED, align="center", fill=True))

    def home(self):
        r = self.root
        r.clear_widgets()
        nbox = field("Your name")
        cbox = field("Room code", input_filter=lambda t, u: "".join(c for c in t.upper() if c.isalpha()))
        self.nm, self.cd = nbox.ti, cbox.ti
        for w in (Widget(), L("TAG", 72, bold=True, align="center"),
                  L("Killer vs survivors, in real life.", 15, MUTED, align="center"), Widget(),
                  nbox, B("Host a room", self.do_host),
                  L("or join a room", 13, MUTED, align="center"),
                  cbox, B("Join room", self.do_join, kind="secondary"), Widget()):
            r.add_widget(w)

    def do_host(self, *a):
        self.S = {"phase": "lobby", "players": {}, "lm": False, "lm_at": 0,
                  "stun": {"until": 0}, "start": 0, "rel": 0, "end": 0}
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
        if host:  # show the lobby instantly instead of waiting for the broker round trip
            self.S["players"][self.me] = {"n": self.pname, "cls": "survivor", "role": "surv",
                                          "down": 0, "used": 0, "lm": None}
            self.render()
            threading.Thread(target=self.host_loop, daemon=True).start()
        else:
            self.msg("Joining...")
            Clock.schedule_once(self.join_timeout, 10)
        if self.up:
            self.enter_room()

    def join_timeout(self, dt):
        if self.code and not self.host and (not self.S or self.me not in self.S["players"]):
            self.code = self.S = self._last = None
            self.home()
            self.cd.hint_text, self.cd.hint_text_color = "Room not found - check the code", AMBER

    def render(self):
        with self.lock:
            self._render()

    def _render(self):
        S, r = self.S, self.root
        r.clear_widgets()
        self.timer = self.status = self.rad = self.kinfo = None
        me = S["players"].get(self.me)
        if not me:
            return self.msg("Joining...")
        if not me["down"]:
            self.tok = None
        if S["phase"] == "lobby":
            self.lobby(S, me)
        elif S["phase"] == "play":
            self.play(S, me)
        else:
            killer = S["win"] == "killer"
            for w in (Widget(), L("Killer wins" if killer else "Survivors win", 44, RED_T if killer else GREEN,
                                  bold=True, align="center"),
                      L("Every survivor was caught." if killer else "Time ran out with survivors still free.",
                        15, MUTED, align="center"), Widget()):
                r.add_widget(w)

    def lobby(self, S, me):
        r = self.root
        for w in (L("ROOM CODE", 12, MUTED, bold=True, align="center"), L(self.code, 56, bold=True, align="center"),
                  L("Friends join with this code", 14, MUTED, align="center")):
            r.add_widget(w)
        sv = ScrollView(do_scroll_x=False, bar_width=dp(3))
        col = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(10), padding=[0, dp(8), dp(10), dp(8)])
        col.bind(minimum_height=col.setter("height"))
        sv.add_widget(col)
        r.add_widget(sv)
        col.add_widget(cap("Your class"))
        pick = SafeSpinner(text=me["cls"], values=CLASSES)
        pick.bind(text=lambda i, v: self.send(t="cls", cls=v))
        col.add_widget(pick)
        col.add_widget(L(CLASS_INFO.get(me["cls"], ""), 14, MUTED))
        col.add_widget(cap("Players (%d)" % len(S["players"])))
        for i, p in S["players"].items():
            row = Card(orientation="horizontal", fit=False, size_hint_y=None, height=dp(46),
                       padding=[dp(16), 0], spacing=dp(8))
            row.add_widget(L(p["n"] + (" (you)" if i == self.me else ""), 16, fill=True))
            row.add_widget(L(p["cls"], 14, CLASS_COL.get(p["cls"], MUTED), bold=True, align="right",
                             fill=True, size_hint_x=.5))
            col.add_widget(row)
        allf = sorted(f for f in os.listdir(TRACKS) if f.endswith(".ogg")) if os.path.isdir(TRACKS) else []
        files = [f for f in allf if not f.startswith("lastman")]
        lms = [f for f in allf if f.startswith("lastman")]
        self.track = self.track or (files[0] if files else None)
        if files:
            col.add_widget(cap("Killer theme"))
            ts = SafeSpinner(text=self.track, values=files)
            ts.bind(text=lambda i, v: setattr(self, "track", v))
            col.add_widget(ts)
            col.add_widget(L("Plays for you only if you are the killer.", 14, MUTED))
        if lms:
            col.add_widget(cap("Last-man theme"))
            self.lm = self.lm if self.lm in lms else lms[0]
            ls = SafeSpinner(text=self.lm, values=lms)
            ls.bind(text=lambda i, v: (setattr(self, "lm", v), self.send(t="trk", lm=v)))
            col.add_widget(ls)
            col.add_widget(L("The killer's pick plays for everyone.", 14, MUTED))
            if not self._lm_sent:
                self._lm_sent = 1
                self.send(t="trk", lm=self.lm)
        if self.host:
            n = len(S["players"])
            if n < 2:
                r.add_widget(L("Need at least 2 players to start", 13, MUTED, align="center"))
            r.add_widget(B("Start game", self.start, kind="primary" if n >= 2 else "secondary"))
        else:
            r.add_widget(L("Waiting for the host to start...", 15, MUTED, align="center"))

    def play(self, S, me):
        r = self.root
        killer = me["role"] == "killer"
        r.add_widget(L("YOU ARE THE KILLER" if killer else "SURVIVOR", 12, RED_T if killer else GREEN,
                       bold=True, align="center"))
        self.timer = L("", 72, bold=True, align="center")
        r.add_widget(self.timer)
        chip = Card(padding=[dp(16), dp(12)])
        self.status = L("", 26, bold=True, align="center")
        chip.add_widget(self.status)
        r.add_widget(chip)
        if killer:
            self.kinfo = L("", 14, MUTED, align="center")
            r.add_widget(self.kinfo)
            r.add_widget(Widget())
            r.add_widget(B("I got stunned", self.pick_stunner, height=dp(72)))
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
            r.add_widget(Widget())
        else:
            r.add_widget(Widget())
            if me["cls"] == "healer" and not used and not me["down"]:
                r.add_widget(B("Revive: scan QR", self.scan, kind="good", height=dp(64)))
                r.add_widget(B("Revive: type code", self.type_code, kind="secondary"))
            r.add_widget(B("I'm caught", lambda *a: self.send(t="down"), height=dp(72)))

    def set_status(self, text):
        if self.status and self.status.text != text:
            self.status.text = text
            self.status.color = STATUS_COL.get(text.split()[0], TEXT)

    # ---------- actions ----------
    def pick_stunner(self, *a):
        names = [(i, p) for i, p in self.S["players"].items()
                 if p["cls"] == "stunner" and not p["used"] and not p["down"] and p["role"] == "surv"]
        box = BoxLayout(orientation="vertical", spacing=dp(10), padding=[dp(6), dp(10), dp(6), dp(6)])
        pop = popup("Who stunned you?", box, size_hint=(.9, None), height=dp(120 + 66 * max(1, len(names))))
        if not names:
            box.add_widget(L("No stunner is available right now.", 15, MUTED, align="center"))
        for i, p in names:
            box.add_widget(B(p["n"], lambda b, i=i: (self.send(t="stun", by=i), pop.dismiss()), kind="secondary"))
        box.add_widget(B("Cancel", lambda b: pop.dismiss(), kind="secondary"))
        pop.open()

    def revive(self, payload):
        tok = payload.strip().split("-")[-1]  # QR is "id-1234", typed is "1234"
        if len(tok) == 4 and tok.isdigit():
            self.send(t="revive", tok=tok)

    def scan(self, *a):
        try:
            from kivy_garden.zbarcam import ZBarCam
        except ImportError:  # scanner not bundled in this build
            return self.type_code()
        z = ZBarCam()
        pop = Popup(title="Scan the downed player's QR", content=z)

        def got(inst, syms):
            if syms:
                self.revive(syms[0].data.decode())
                pop.dismiss()
        z.bind(symbols=got)
        pop.open()

    def type_code(self, *a):
        tbox = field("4-digit code", input_filter="int", input_type="number", font_size=sp(36), height=dp(76))
        ti = tbox.ti
        box = BoxLayout(orientation="vertical", spacing=dp(10), padding=[dp(6), dp(10), dp(6), dp(6)])
        pop = popup("Revive code", box, size_hint=(.9, None), height=dp(270))
        for w in (L("Type the downed player's 4-digit code.", 15, MUTED, align="center"), tbox,
                  B("Cancel", lambda b: pop.dismiss(), kind="secondary")):
            box.add_widget(w)
        ti.bind(text=lambda i, v: len(v) == 4 and (self.revive(v), pop.dismiss()))
        ti.bind(on_text_validate=lambda i: (self.revive(i.text), pop.dismiss()))
        pop.open()
        Clock.schedule_once(lambda dt: setattr(ti, "focus", True), .3)

    # ---------- timers + audio ----------
    def tick(self, dt):
        S = self.S
        if not S:
            return
        if S["phase"] != "play" or self.me not in S["players"]:
            self.kpos, self._kp_t = None, 0
            return self.audio(None)
        h, me = self.hnow(), S["players"][self.me]
        if self.timer:
            if h < S["start"]:
                self.timer.text = "%d" % ceil((S["start"] - h) / 1000)
            else:
                self.timer.text = "%02d:%02d" % divmod(int(max(0, S["end"] - h) / 1000), 60)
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
        if S["lm"] and h >= S["lm_at"]:
            self.audio("lastman")
        elif me["role"] == "killer" and h >= S["rel"]:
            self.audio("killer")
        else:
            self.audio(None)

    def audio(self, key):
        if key == self.cur:
            return
        if self.cur and self.snd.get(self.cur):
            self.snd[self.cur].stop()
        self.cur = key
        if key:
            if key == "lastman":
                name = self.S.get("lm_track") or "lastman.ogg"
                if not os.path.exists(os.path.join(TRACKS, name)):
                    name = "lastman.ogg"
            else:
                name = self.track or ""
            path = os.path.join(TRACKS, name)
            s = self.snd.get(path) or SoundLoader.load(path)
            self.snd[path] = self.snd[key] = s
            if s:
                s.loop = True
                s.play()


TagApp().run()
