import io, json, os, random, string, time
from math import ceil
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
from kivy.uix.spinner import Spinner
from kivy.uix.dropdown import DropDownException
from kivy.uix.textinput import TextInput
from kivy.uix.scrollview import ScrollView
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
TRACKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracks")  # put .ogg files here; lastman.ogg plays at last man standing


class SafeSpinner(Spinner):
    """Spinner that doesn't crash if the lobby is rebuilt while it is being tapped."""
    def _toggle_dropdown(self, *a):
        try:
            super()._toggle_dropdown(*a)
        except DropDownException:
            try:
                self.is_open = False
            except Exception:
                pass


def ms():
    return time.time() * 1000


def L(t, **k):
    return Label(text=t, **k)


def B(t, cb, **k):
    b = Button(text=t, **k)
    b.bind(on_release=cb)
    return b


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
        self.root = BoxLayout(orientation="vertical", padding=20, spacing=10)
        self.S = self.me = self.code = self.tok = None
        self.host, self.off, self.best, self.cur = False, 0, 1e9, None
        self.timer = self.status = None
        self.track = self.lm = None
        self._lm_sent = 0
        self.snd = {}
        self.toks = {}
        self._last = None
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
                c.subscribe(PFX + self.code + "/state")
                c.subscribe(PFX + self.code + "/m")
                if self.host:
                    c.subscribe(PFX + self.code + "/h")
                Clock.schedule_once(self.joined)
            except Exception:
                show_error(traceback.format_exc())

        def on_message(c, u, msg):
            try:
                m = json.loads(msg.payload)
                Clock.schedule_once(lambda dt: self.on_msg(msg.topic.split("/")[-1], m))
            except Exception:
                show_error(traceback.format_exc())

        self.c.on_connect, self.c.on_message = on_connect, on_message
        self.c.connect_async(BROKER, 1883)
        self.c.loop_start()

    def joined(self, dt):
        self.send(t="join", n=self.pname)
        for i in range(6):  # NTP-style clock sync, keep the lowest-RTT sample
            Clock.schedule_once(lambda dt: self.send(t="ping", t0=ms()), i * 0.3)

    def on_msg(self, kind, m):
        if kind == "h" and self.host:
            return self.host_handle(m)
        if kind == "state":
            self.S = m
            key = json.dumps(m, sort_keys=True)
            if key == self._last:  # nothing changed: don't rebuild the screen under the user's finger
                return
            self._last = key
            return self.render()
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
    def home(self):
        r = self.root
        r.clear_widgets()
        self.nm = TextInput(hint_text="Your name", multiline=False)
        self.cd = TextInput(hint_text="Room code (to join)", multiline=False)
        for w in (L("TAG", font_size=48), self.nm, B("HOST A ROOM", self.do_host),
                  self.cd, B("JOIN ROOM", self.do_join)):
            r.add_widget(w)

    def do_host(self, *a):
        self.S = {"phase": "lobby", "players": {}, "lm": False, "lm_at": 0,
                  "stun": {"until": 0}, "start": 0, "rel": 0, "end": 0}
        self.go("".join(random.choices(string.ascii_uppercase, k=5)), True)

    def do_join(self, *a):
        self.go(self.cd.text.strip().upper(), False)

    def go(self, code, host):
        self.pname = self.nm.text.strip() or "player"
        self.code, self.host = code, host
        self.me = "".join(random.choices(string.ascii_lowercase, k=3))
        self.connect()
        self.root.clear_widgets()
        self.root.add_widget(L("Connecting..."))
        if host:
            Clock.schedule_once(lambda dt: self.pub_state(), 1.5)

    def render(self):
        S, r = self.S, self.root
        r.clear_widgets()
        self.timer = self.status = None
        me = S["players"].get(self.me)
        if not me:
            return r.add_widget(L("Joining..."))
        if not me["down"]:
            self.tok = None
        if S["phase"] == "lobby":
            r.add_widget(L("ROOM " + self.code, font_size=40))
            for p in S["players"].values():
                r.add_widget(L("%s  [%s]" % (p["n"], p["cls"])))
            sp = SafeSpinner(text=me["cls"], values=CLASSES)
            sp.bind(text=lambda i, v: self.send(t="cls", cls=v))
            r.add_widget(sp)
            allf = sorted(f for f in os.listdir(TRACKS) if f.endswith(".ogg")) if os.path.isdir(TRACKS) else []
            files = [f for f in allf if not f.startswith("lastman")]
            lms = [f for f in allf if f.startswith("lastman")]
            self.track = self.track or (files[0] if files else None)
            if files:
                ts = SafeSpinner(text=self.track, values=files)
                ts.bind(text=lambda i, v: setattr(self, "track", v))
                r.add_widget(L("Killer theme (used only if you're the killer)"))
                r.add_widget(ts)
            if lms:
                self.lm = self.lm if self.lm in lms else lms[0]
                ls = SafeSpinner(text=self.lm, values=lms)
                ls.bind(text=lambda i, v: (setattr(self, "lm", v), self.send(t="trk", lm=v)))
                r.add_widget(L("Last-man theme (the killer's pick plays for everyone)"))
                r.add_widget(ls)
                if not self._lm_sent:
                    self._lm_sent = 1
                    self.send(t="trk", lm=self.lm)
            if self.host:
                r.add_widget(B("START GAME", self.start))
        elif S["phase"] == "play":
            self.timer, self.status = L("", font_size=64), L("", font_size=36)
            r.add_widget(self.timer)
            r.add_widget(self.status)
            if me["role"] == "killer":
                r.add_widget(B("I GOT STUNNED!", self.pick_stunner, size_hint_y=None, height=150))
            else:
                r.add_widget(L("Class: " + me["cls"] + ("" if not me["used"] else " (used)")))
                if me["down"] and self.tok:
                    r.add_widget(L("YOU'RE DOWN. Get revived:"))
                    buf = io.BytesIO()
                    import qrcode
                    qrcode.make("%s-%s" % (self.me, self.tok)).save(buf, format="png")
                    buf.seek(0)
                    r.add_widget(Image(texture=CoreImage(buf, ext="png").texture))
                    r.add_widget(L("CODE: " + self.tok, font_size=48))
                else:
                    r.add_widget(B("I'M CAUGHT", lambda *a: self.send(t="down"), size_hint_y=None, height=120))
                    if me["cls"] == "healer" and not me["used"]:
                        r.add_widget(B("REVIVE (scan)", self.scan, size_hint_y=None, height=120))
                        r.add_widget(B("REVIVE (type code)", self.type_code, size_hint_y=None, height=80))
        else:
            r.add_widget(L(("KILLER" if S["win"] == "killer" else "SURVIVORS") + " WIN", font_size=48))

    # ---------- actions ----------
    def pick_stunner(self, *a):
        box = BoxLayout(orientation="vertical")
        pop = Popup(title="Who stunned you?", content=box)
        for i, p in self.S["players"].items():
            if p["cls"] == "stunner" and not p["used"] and not p["down"] and p["role"] == "surv":
                box.add_widget(B(p["n"], lambda b, i=i: (self.send(t="stun", by=i), pop.dismiss())))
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
        ti = TextInput(hint_text="4-digit code", multiline=False, input_filter="int",
                       input_type="number", font_size=60)
        pop = Popup(title="Revive code", content=ti, size_hint=(.9, .3))
        ti.bind(text=lambda i, v: len(v) == 4 and (self.revive(v), pop.dismiss()))
        ti.bind(on_text_validate=lambda i: (self.revive(i.text), pop.dismiss()))
        pop.open()

    # ---------- timers + audio ----------
    def tick(self, dt):
        S = self.S
        if not S:
            return
        if self.host and S["phase"] == "play" and ms() > S["end"]:
            S["phase"], S["win"] = "over", "survivors"
            self.pub_state()
        if S["phase"] != "play" or self.me not in S["players"]:
            return self.audio(None)
        h, me = self.hnow(), S["players"][self.me]
        if self.timer:
            if h < S["start"]:
                self.timer.text = "GET READY %d" % ceil((S["start"] - h) / 1000)
            else:
                self.timer.text = "%02d:%02d" % divmod(int(max(0, S["end"] - h) / 1000), 60)
        if self.status and me["role"] == "killer":
            if h < S["rel"]:
                self.status.text = "RELEASE IN %d" % ceil((S["rel"] - h) / 1000)
            elif h < S["stun"]["until"]:
                self.status.text = "STUNNED %d" % ceil((S["stun"]["until"] - h) / 1000)
            else:
                self.status.text = "HUNT"
        elif self.status:
            self.status.text = "DOWN" if me["down"] else ("RUN" if h < S["rel"] else "SURVIVE")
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
