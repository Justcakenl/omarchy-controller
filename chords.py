"""Chord engine: combinations of gamepad controls, independent of evdev.

While idle every event passes straight through. Two controls of ``arm``
(default LT + RT) pressed within ``arm_ms`` arm the engine: from then on the
pad is swallowed into a buffer and, after ``gap_ms`` of silence, the buffer is
resolved as a canonical key (``lb+lb``, ``lt``, ``lt+lb``...). Order and
simultaneity do not matter: ``lb+rb``, ``rb+lb`` and pressing both at once are
the same key, and a repeated control (``lb+lb``) is just two taps within the
gap.

The armed state outlives the trigger release: you press LT + RT once and then
type the combination with both triggers released. It ends only when the gap
elapses, the timeout runs out, or a non-element control aborts it.

Pressing a control that is not an element while armed aborts the chord and is
swallowed; the trigger must be pressed again. The engine never touches uinput
or reads devices: feed it press/release events and call :meth:`tick`.

Events are returned as tuples so the caller decides what to do:

    ("arm",)                 the chord state just armed
    ("type", key)            an element press extended the partial key
    ("disarm",)              left the armed state without firing
    ("fire", key, action)    a chord resolved; ``action`` is None when unmapped
    ("capture", key)         listening: record the key instead of firing it
"""

DEFAULT_ARM = "lt+rt"
# Every discrete control is a chord element: D-pad, shoulders, triggers, face
# buttons. Start/Select/Guide/L3/R3 are left out on purpose so they can abort.
DEFAULT_ELEMENTS = ("up", "down", "left", "right", "lb", "rb", "lt", "rt",
                    "a", "b", "x", "y")


class ChordEngine:
    def __init__(self, conf=None):
        self.listening = False
        self.configure(conf or {})

    # ------------------------------------------------------------ config ----
    def configure(self, conf):
        conf = conf if isinstance(conf, dict) else {}
        self.gap = max(0.0, _float(conf.get("gap_ms"), 600) / 1000.0)
        self.arm_window = max(0.0, _float(conf.get("arm_ms"), 100) / 1000.0)
        self.timeout = max(0.0, _float(conf.get("timeout_ms"), 5000) / 1000.0)
        arm = conf.get("arm", DEFAULT_ARM)
        names = [n for n in str(arm).split("+") if n] if arm else []
        # The trigger needs two distinct controls, otherwise it could never arm.
        self.arm_names = set(names) if len(set(names)) >= 2 else set()
        elements = conf.get("elements", DEFAULT_ELEMENTS)
        if not isinstance(elements, list) or not elements:
            elements = list(DEFAULT_ELEMENTS)
        self.elements = set(str(e) for e in elements)
        mapping = conf.get("map")
        self.map = dict(mapping) if isinstance(mapping, dict) else {}
        self.reset()

    # ------------------------------------------------------------- state ----
    def reset(self):
        """Forget everything, including releases still being swallowed."""
        self.armed = False
        self.arm_first = None  # (name, time) of the first arm control press
        self.armed_at = 0.0
        self.last_down = 0.0
        self.down_swallowed = set()
        self.swallow_up = set()
        self.buffer = {}
        self.held = set()

    def reset_armed(self):
        """Disarm without emitting events (pause, pad lost, input reset).

        Releases of controls pressed while armed stay swallowed, so they do
        not turn into a stray tap once the engine is back to idle.
        """
        self.swallow_up |= self.down_swallowed
        self.armed = False
        self.armed_at = 0.0
        self.last_down = 0.0
        self.down_swallowed = set()
        self.buffer = {}
        self.held = set()

    def swallow(self, names):
        """Swallow the releases of controls that are already held down."""
        for name in names:
            self.swallow_up.add(name)
            if self.armed:
                self.down_swallowed.add(name)

    @staticmethod
    def canonical(names):
        """Canonical key for a multiset of control names: ``lb+lb+rt``."""
        return "+".join(sorted(names))

    @staticmethod
    def plain(key):
        """Human form of a key: ``lb+rb`` -> ``LB + RB``."""
        return " + ".join(part.upper() for part in str(key).split("+"))

    def reserved(self, key):
        """True when ``key`` is the arm trigger itself and cannot be mapped."""
        return bool(self.arm_names) and sorted(str(key).split("+")) == sorted(self.arm_names)

    def _partial(self):
        return self.canonical(k for k, n in self.buffer.items() for _ in range(n))

    def describe(self):
        """Human form of the chord typed so far, or '' when nothing yet."""
        if not self.armed or not self.buffer:
            return ""
        return self.plain(self._partial())

    # ------------------------------------------------------------ events ----
    def handle(self, name, down, now, active=True):
        """Feed one press/release. Returns ``(consumed, events)``.

        ``consumed`` means the caller must not act on the event: it was either
        swallowed into the chord buffer or it belongs to a release that is
        still paying for an earlier swallowed press.
        """
        if not active:
            if not down and name in self.swallow_up:
                self.swallow_up.discard(name)
                return True, []
            return False, []

        if self.armed:
            if down:
                self.down_swallowed.add(name)
                self.swallow_up.add(name)
                if name in self.elements:
                    self.buffer[name] = self.buffer.get(name, 0) + 1
                    self.held.add(name)
                    self.last_down = now
                    return True, [("type", self._partial())]
                # any other control ends the chord and is swallowed whole
                self._finish()
                return True, [("disarm",)]
            # releases are swallowed while armed; the armed state outlives them
            self.down_swallowed.discard(name)
            self.swallow_up.discard(name)
            self.held.discard(name)
            return True, []

        if down:
            if name in self.arm_names and self.arm_window >= 0:
                if (self.arm_first and self.arm_first[0] != name
                        and now - self.arm_first[1] <= self.arm_window):
                    self.arm_first = None
                    self._arm(now)
                    self.down_swallowed.update(self.arm_names)
                    self.swallow_up.update(self.arm_names)
                    return True, [("arm",)]
                self.arm_first = (name, now)
            return False, []

        # idle release
        if name in self.swallow_up:
            self.swallow_up.discard(name)
            return True, []
        if self.arm_first and self.arm_first[0] == name:
            self.arm_first = None
        return False, []

    def tick(self, now):
        """Advance timers. Returns a (possibly empty) list of events."""
        if self.arm_first and now - self.arm_first[1] > self.arm_window:
            self.arm_first = None
        if not self.armed:
            return []
        if self.timeout and now - self.armed_at >= self.timeout:
            self._finish()
            return [("disarm",)]
        if self.buffer and not self.held and now - self.last_down >= self.gap:
            key = self._partial()
            if self.reserved(key):  # the arm trigger itself is never a chord
                self._finish()
                return [("disarm",)]
            capture = self.listening
            self.listening = False
            self._finish()
            if capture:
                return [("capture", key)]
            return [("fire", key, self.map.get(key))]
        return []

    # ---------------------------------------------------------- internal ----
    def _arm(self, now):
        self.armed = True
        self.armed_at = now
        self.last_down = now

    def _finish(self):
        self.armed = False
        self.armed_at = 0.0
        self.last_down = 0.0
        self.down_swallowed = set()
        self.buffer = {}
        self.held = set()


def _float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)
