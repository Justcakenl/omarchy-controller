import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chords import ChordEngine


class Harness:
    """Feeds timestamped events into an engine and collects its output."""

    def __init__(self, **conf):
        self.engine = ChordEngine(conf)
        self.now = 0.0
        self.events = []

    def press(self, name, active=True):
        consumed, events = self.engine.handle(name, True, self.now, active)
        self.events.extend(events)
        return consumed

    def release(self, name, active=True):
        consumed, events = self.engine.handle(name, False, self.now, active)
        self.events.extend(events)
        return consumed

    def tick(self, dt):
        self.now += dt
        events = self.engine.tick(self.now)
        self.events.extend(events)
        return events

    def arm(self):
        self.press("lt")  # first press passes through, still a normal trigger
        assert self.press("rt")
        assert self.engine.armed


class ArmTests(unittest.TestCase):
    def test_single_trigger_passes_through(self):
        h = Harness()
        self.assertFalse(h.press("lt"))
        self.assertFalse(h.engine.armed)
        self.assertFalse(h.release("lt"))

    def test_both_triggers_within_window_arm(self):
        h = Harness()
        h.press("lt")
        h.tick(0.1)
        self.assertTrue(h.press("rt"))
        self.assertTrue(h.engine.armed)
        self.assertEqual(h.events, [("arm",)])

    def test_too_slow_does_not_arm(self):
        h = Harness()
        h.press("lt")
        h.tick(0.3)
        self.assertFalse(h.press("rt"))
        self.assertFalse(h.engine.armed)

    def test_same_trigger_twice_does_not_arm(self):
        h = Harness()
        h.press("lt")
        h.tick(0.05)
        self.assertFalse(h.press("lt"))
        self.assertFalse(h.engine.armed)

    def test_arm_window_is_configurable(self):
        h = Harness(arm_ms=50)
        h.press("lt")
        h.tick(0.1)
        self.assertFalse(h.press("rt"))
        self.assertFalse(h.engine.armed)

    def test_armed_outlives_trigger_release(self):
        h = Harness()
        h.arm()
        self.assertTrue(h.release("lt"))
        self.assertTrue(h.release("rt"))
        self.assertTrue(h.engine.armed)  # the fix: no longer disarms here
        self.assertEqual(h.tick(1.0), [])  # still armed, waiting


class BufferTests(unittest.TestCase):
    def test_single_element_fires_after_gap(self):
        h = Harness(map={"lb": "cmd:one"})
        h.arm()
        self.assertTrue(h.press("lb"))
        self.assertTrue(h.release("lb"))
        self.assertEqual(h.tick(0.2), [])
        self.assertEqual(h.tick(0.4), [("fire", "lb", "cmd:one")])
        self.assertFalse(h.engine.armed)

    def test_order_and_simultaneity_do_not_matter(self):
        for order in (("lb", "rb"), ("rb", "lb")):
            h = Harness(map={"lb+rb": "cmd:x"})
            h.arm()
            for name in order:
                h.press(name)
                h.release(name)
            self.assertEqual(h.tick(0.6), [("fire", "lb+rb", "cmd:x")])

        h = Harness(map={"lb+rb": "cmd:x"})
        h.arm()
        h.press("lb")
        h.press("rb")
        h.release("lb")
        h.release("rb")
        self.assertEqual(h.tick(0.6), [("fire", "lb+rb", "cmd:x")])

    def test_repeated_element(self):
        h = Harness(map={"lb+lb": "cmd:two"})
        h.arm()
        h.press("lb")
        h.release("lb")
        h.tick(0.1)
        h.press("lb")
        h.release("lb")
        self.assertEqual(h.tick(0.6), [("fire", "lb+lb", "cmd:two")])

    def test_no_flush_while_an_element_is_held(self):
        h = Harness()
        h.arm()
        h.press("lb")
        self.assertEqual(h.tick(1.0), [])
        h.release("lb")
        self.assertEqual(h.tick(0.6), [("fire", "lb", None)])

    def test_trigger_presses_used_to_arm_are_not_elements(self):
        h = Harness()
        h.arm()
        h.release("lt")
        h.release("rt")
        h.press("lb")
        h.release("lb")
        self.assertEqual(h.tick(0.6), [("fire", "lb", None)])

    def test_timeout_disarms_and_drops_the_buffer(self):
        h = Harness(map={"lb": "cmd:x"}, timeout_ms=1000)
        h.arm()
        h.press("lb")
        h.release("lb")
        h.tick(0.2)
        self.assertEqual(h.tick(0.8), [("disarm",)])
        self.assertFalse(h.engine.armed)
        self.assertEqual(h.engine.buffer, {})

    def test_gap_is_configurable(self):
        h = Harness(gap_ms=50)
        h.arm()
        h.press("lb")
        h.release("lb")
        self.assertEqual(h.tick(0.05), [("fire", "lb", None)])

    def test_face_buttons_and_dpad_are_elements(self):
        h = Harness(map={"a+b": "cmd:x"})
        h.arm()
        h.press("a")
        h.release("a")
        h.press("b")
        h.release("b")
        self.assertEqual(h.tick(0.6), [("fire", "a+b", "cmd:x")])

    def test_type_event_emitted_per_element_press(self):
        h = Harness()
        h.arm()
        h.press("lb")
        h.press("rb")
        self.assertIn(("type", "lb"), h.events)
        self.assertIn(("type", "lb+rb"), h.events)


class AbortTests(unittest.TestCase):
    def test_other_control_aborts_and_is_swallowed(self):
        h = Harness(map={"lb": "cmd:x"})
        h.arm()
        h.press("lb")
        self.assertTrue(h.press("start"))
        self.assertFalse(h.engine.armed)
        self.assertEqual(h.events[-1], ("disarm",))
        self.assertTrue(h.release("start"))
        self.assertTrue(h.release("lb"))
        self.assertEqual(h.tick(1.0), [])

    def test_aborted_key_release_stays_swallowed_in_idle(self):
        h = Harness()
        h.arm()
        self.assertTrue(h.press("start"))
        self.assertFalse(h.engine.armed)
        self.assertTrue(h.release("start"))

    def test_release_of_a_held_control_is_swallowed(self):
        h = Harness()
        self.assertFalse(h.press("start"))
        h.arm()
        self.assertTrue(h.release("start"))

    def test_non_element_passes_through_while_idle(self):
        h = Harness()
        self.assertFalse(h.press("start"))
        self.assertFalse(h.release("start"))
        self.assertEqual(h.events, [])


class CaptureTests(unittest.TestCase):
    def test_listening_captures_instead_of_firing(self):
        h = Harness(map={"lb": "cmd:x"})
        h.engine.listening = True
        h.arm()
        h.press("rb")
        h.release("rb")
        self.assertEqual(h.tick(0.6), [("capture", "rb")])
        self.assertFalse(h.engine.listening)

    def test_reserved_trigger_combination(self):
        engine = ChordEngine({"arm": "lt+rt"})
        self.assertTrue(engine.reserved("lt+rt"))
        self.assertTrue(engine.reserved("rt+lt"))
        self.assertFalse(engine.reserved("lt"))
        self.assertFalse(engine.reserved("lt+rt+rt"))

    def test_the_arm_trigger_itself_never_fires_or_captures(self):
        h = Harness(map={"lt+rt": "cmd:x"})
        h.engine.listening = True
        h.arm()
        h.engine.buffer = {"lt": 1, "rt": 1}  # the trigger typed as a chord
        h.engine.held = set()
        h.engine.last_down = h.now
        self.assertEqual(h.tick(0.6), [("disarm",)])
        self.assertTrue(h.engine.listening)


class ResetTests(unittest.TestCase):
    def test_reset_armed_keeps_swallowed_releases(self):
        h = Harness()
        h.arm()
        h.press("start")
        h.engine.reset_armed()
        self.assertFalse(h.engine.armed)
        self.assertTrue(h.release("start"))

    def test_inactive_never_arms(self):
        h = Harness()
        self.assertFalse(h.press("lt", active=False))
        self.assertFalse(h.press("rt", active=False))
        self.assertFalse(h.engine.armed)

    def test_inactive_still_swallows_a_pending_release(self):
        h = Harness()
        h.arm()
        h.press("start")
        self.assertTrue(h.release("start", active=False))

    def test_describe(self):
        h = Harness()
        self.assertEqual(h.engine.describe(), "")
        h.arm()
        h.press("lb")
        self.assertEqual(h.engine.describe(), "LB")
        h.press("rb")
        self.assertEqual(h.engine.describe(), "LB + RB")

    def test_bad_config_falls_back_to_defaults(self):
        engine = ChordEngine({"gap_ms": "nope", "arm": "lt", "elements": [], "map": []})
        self.assertEqual(engine.gap, 0.6)
        self.assertEqual(engine.arm_names, set())
        self.assertEqual(engine.elements, {
            "up", "down", "left", "right", "lb", "rb", "lt", "rt",
            "a", "b", "x", "y",
        })
        self.assertEqual(engine.map, {})


if __name__ == "__main__":
    unittest.main()
