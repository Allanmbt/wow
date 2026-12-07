import queue
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from wow_assistant.combat.roles import PVE
from wow_assistant.combat.skills import PVE_SKILLS, classify_pve_icon, infer_pve_skill_regions
from wow_assistant.combat.worker import CombatWorker
from wow_assistant.vision.target import MISSING, TargetReading


class RotationTests(unittest.TestCase):
    def test_ready_icons_tolerate_small_crop_offsets_and_reject_countdown(self):
        for name, _, path in PVE_SKILLS.values():
            with self.subTest(name=name):
                ready = cv2.imread(str(path))
                offset = np.roll(ready, 2, axis=1)
                countdown = ready.copy()
                cv2.putText(countdown, "9", (19, 36), cv2.FONT_HERSHEY_SIMPLEX, .7, (0, 0, 0), 4, cv2.LINE_AA)
                cv2.putText(countdown, "9", (19, 36), cv2.FONT_HERSHEY_SIMPLEX, .7, (255, 255, 255), 2, cv2.LINE_AA)
                self.assertIs(classify_pve_icon(offset, ready)[0], True)
                self.assertIsNot(classify_pve_icon(countdown, ready)[0], True)

    def test_five_slot_layout_recovers_third_and_fifth(self):
        seal = dict(left=1255, top=948, width=60, height=58)
        judgment = dict(left=1374, top=948, width=58, height=60)
        regions = infer_pve_skill_regions(seal, judgment)
        self.assertEqual(regions["consecration"]["left"], 1314)
        self.assertEqual(regions["holy_shield"]["left"], 1432)
        self.assertEqual(infer_pve_skill_regions(seal, dict(judgment, top=1100)), {})

    def test_pve_bursts_and_waits_for_live_target_active_seal_and_shield_cooldown(self):
        class Capture:
            monitors = [{}, dict(left=0, top=0, width=800, height=600)]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def grab(self, box):
                return np.zeros((box["height"], box["width"], 4), np.uint8)

        clock, sent = [0.0], []
        slot = dict(left=60, top=80, width=40, height=40)
        reference = np.zeros((40, 40, 3), np.uint8)
        live = TargetReading("alive", 100, engaged=True)

        def times(key):
            return [when for when, used in sent if key == used]

        def target(now, *, force=False):
            return live if .25 <= now < 8 or now >= 10.5 else MISSING

        def send(key, hwnd, cancel, *, require_ch9329, recheck):
            self.assertTrue(require_ch9329)
            if not recheck():
                return False
            sent.append((clock[0], key))
            return True

        def wait(seconds):
            clock[0] = round(clock[0] + seconds, 6)
            if clock[0] >= 12:
                worker.cancel.set()

        def skill_icon(frame, baseline):
            key = "1" if baseline[0, 0, 0] == 1 else "4"
            previous = times(key)
            if key == "1":
                ready = not previous or (len(previous) == 1 and clock[0] >= previous[0] + 9.5)
            else:
                ready = len(previous) < 2 or clock[0] >= 8.25
            return ready, 1.0

        native = SimpleNamespace(foreground=lambda: 123, modifiers_down=lambda: False, send=send)
        worker = CombatWorker(native, queue.Queue())
        worker.cancel.wait = wait
        options = dict(role=PVE, target_frame=None)
        for i, (skill, keycode) in enumerate((("strike", 3), ("judgment", 3), ("consecration", 4), ("holy_shield", 1)), 1):
            options[skill + "_region"] = dict(slot, left=60 + 45 * i)
            options[skill + "_reference"] = np.full_like(reference, keycode)
        with (patch("mss.MSS", Capture), patch("wow_assistant.combat.worker.time.monotonic", lambda: clock[0]),
              patch("wow_assistant.combat.worker.TargetMonitor", return_value=Mock(sample=target, next_sample=0.0)),
              patch("wow_assistant.combat.worker.classify_pve_icon", skill_icon),
              patch("wow_assistant.combat.worker.classify_attack_icon", return_value=(True, 1.0)),
              patch("wow_assistant.combat.worker.classify_icon", side_effect=lambda *args: (len(times("Q")) < 2, 1.0))):
            worker.run(123, slot, reference, .9, options)

        self.assertFalse(any(kind == "error" for kind, _ in worker.events.queue), list(worker.events.queue))
        q, shield, consecration = (times(key) for key in ("Q", "1", "4"))
        self.assertEqual(len(q), 2)
        self.assertLess(q[1] - q[0], .5)
        self.assertEqual(len(shield), 2)
        self.assertGreaterEqual(shield[0], q[1] + .10)
        self.assertGreaterEqual(shield[1], shield[0] + 10)
        self.assertLess(consecration[1] - consecration[0], .5)
        self.assertTrue(times("E"))
        self.assertFalse(any(8 <= when < 10.5 for when in shield + consecration))
        self.assertFalse(times("R"))
