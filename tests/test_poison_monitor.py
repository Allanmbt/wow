"""减益图标与 V 优先级的离线回归验证。"""
from base64 import b64encode
import json
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from wow_assistant.combat.worker import CombatWorker
from wow_assistant.ui.app import CombatApp
from wow_assistant.vision.poison import (CleansePolicy, PoisonDetector, PoisonHit, POISON_TEMPLATES,
                                         debuff_search_region, load_debuff_icons)


def scene(index=0, size=34, x=70):
    image = np.zeros((75, 240, 3), np.uint8)
    template = cv2.imdecode(np.frombuffer(POISON_TEMPLATES[index].read_bytes(), np.uint8), 1)
    image[28:28+size, x:x+size] = cv2.resize(template, (size, size))
    cv2.putText(image, "28 s", (x, 21), cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1)
    return image


class PoisonTests(unittest.TestCase):
    def test_both_icons_different_size_position_and_timer(self):
        for index in (0, 1):
            for size in (28, 34, 42):
                with self.subTest(index=index, size=size):
                    frame = scene(index, size, x=140)
                    hit = PoisonDetector().find(frame)
                    self.assertIsNotNone(hit)
                    self.assertEqual(hit.name, f"poison_{index+1}")
                    # 首次校验记住尺寸，后续使用同一检测区域，不绑定图标格子。
                    frame[:25] = 255
                    self.assertIsNotNone(PoisonDetector(hit.size).find(frame))

    def test_absent_or_plain_green_is_not_poison(self):
        detector = PoisonDetector(34)
        self.assertIsNone(detector.find(np.zeros((75, 240, 3), np.uint8)))
        self.assertIsNone(detector.find(np.full((75, 240, 3), (5, 180, 15), np.uint8)))

    def test_multiple_custom_icons_remain_distinct_after_reload(self):
        rng = np.random.default_rng(25)
        images = {name: rng.integers(0, 255, (size, size, 3), dtype=np.uint8)
                  for name, size in (("减益甲", 30), ("减益乙", 43))}
        saved = {name: b64encode(cv2.imencode(".png", image)[1]).decode("ascii") for name, image in images.items()}
        saved["无效图标"] = "???"
        loaded, errors = load_debuff_icons(json.loads(json.dumps(saved)))
        self.assertEqual(set(loaded), set(images))
        self.assertEqual(len(errors), 1)
        detector = PoisonDetector(34, custom_icons=loaded)
        for name, image in images.items():
            for x in (24, 130):
                frame = np.zeros((65, 195, 3), np.uint8)
                size = image.shape[0]
                frame[10:10+size, x:x+size] = image
                self.assertEqual(detector.find(frame).name, name)
        self.assertEqual(detector.find(scene()).name, "poison_1")

    def test_legacy_single_slot_finds_rectangular_icon_in_neighboring_slot(self):
        original = dict(left=280, top=100, width=43, height=41)
        monitor = dict(left=0, top=0, width=360, height=200)
        box = debuff_search_region(original, [monitor])
        self.assertLess(box["left"], original["left"] - original["width"])
        self.assertEqual(box["left"] + box["width"], monitor["width"])
        whole_row = dict(original, left=100, width=200)
        self.assertEqual(debuff_search_region(whole_row, [monitor]), whole_row)

        icon = np.random.default_rng(7).integers(0, 255, (39, 43, 3), dtype=np.uint8)
        png = cv2.imencode(".png", icon)[1].tobytes()
        detector = PoisonDetector(36, paths=(), custom_icons={"矩形图标": png})
        scene = np.zeros((box["height"], box["width"], 3), dtype=np.uint8)
        scene[7:46, 44:87] = icon
        self.assertIsNone(detector.find(scene[:, -43:]))
        hit = detector.find(scene)
        self.assertEqual(hit.name, "矩形图标")
        self.assertGreater(hit.score, .99)

    def test_cleanse_immediately_rechecks_after_gcd_only_while_poison_remains(self):
        policy = CleansePolicy()
        hit = PoisonHit("poison_1", 1, 34)
        self.assertTrue(policy.due(0, hit))
        policy.sent(0)
        self.assertEqual(policy.block_until, 1.5)
        self.assertFalse(policy.due(.19, hit))
        self.assertTrue(policy.due(.21, hit))
        policy.sent(.21)
        self.assertTrue(policy.due(.42, hit))
        policy.sent(.42)
        self.assertFalse(policy.due(.59, hit))
        self.assertFalse(policy.due(2.01, hit))
        self.assertTrue(policy.due(2.03, hit))
        self.assertFalse(policy.due(10, None))

    def test_confirmation_needs_persistent_disappearance_after_v(self):
        policy = CleansePolicy()
        self.assertFalse(policy.observe(0, None))
        policy.sent(0)
        self.assertFalse(policy.observe(.1, None))
        self.assertFalse(policy.observe(.2, PoisonHit("poison_2", 1, 34)))
        self.assertFalse(policy.due(.25, PoisonHit("poison_2", 1, 34)))
        self.assertFalse(policy.observe(.3, None))
        self.assertTrue(policy.observe(.6, None))
        self.assertEqual(policy.confirmed, 1)
        self.assertFalse(policy.observe(1, None))

    def test_calibration_persists_and_reloads_without_changing_skill_coordinates(self):
        app = CombatApp.__new__(CombatApp)
        app.root, app.stop, app.monitor_status, app.status = Mock(), Mock(), Mock(), Mock()
        app.selecting = False
        app.poison_region = app.poison_icon_size = None
        png = POISON_TEMPLATES[0].read_bytes()
        app.debuff_icons = {"自定义减益": png}
        app.target_frame = None
        app.seal_setup, app.dance_enabled = {}, threading.Event()
        app.protection, app.protection_enabled = Mock(), threading.Event()
        app.protection.get.return_value = False
        app.hammer, app.hammer_enabled = Mock(), threading.Event()
        app.hammer.get.return_value = False
        app.seal_dance, app.seal_menu_button, app.seal_menu = Mock(), Mock(), Mock()
        app.seal_dance.get.return_value = False
        app.region = dict(left=10, top=10, width=40, height=40)
        app.e_regions = dict(strike=app.region.copy(), judgment=app.region.copy())
        app.e_references = dict(strike=None, judgment=None)
        app.threshold, app.cursor_loot, app.calibration_buttons = .9, Mock(), {}
        app.cursor_loot.get.return_value = True
        app.combat_mode, app.cursor_mining = Mock(), Mock()
        app.combat_mode.get.return_value = True
        app.cursor_mining.get.return_value = False
        frame = scene()
        rect = dict(left=100, top=100, width=240, height=75)
        def select(root, selected, closed, **kwargs):
            selected(rect, frame)
            closed()
        with tempfile.TemporaryDirectory() as directory, patch("wow_assistant.ui.calibration.select_screen_region", select):
            config = Path(directory)/"combat_config.json"
            with patch("wow_assistant.ui.app.CONFIG", config):
                app.calibrate_poison()
                app.root.after.call_args.args[1]()
                saved = json.loads(config.read_text(encoding="utf-8"))
                self.assertEqual(saved["poison_region"], rect)
                self.assertEqual(saved["strike_region"], app.region)
                self.assertIn("自定义减益", saved["debuff_icons"])
                self.assertNotIn("stop_on_error", saved)
                app.poison_region = app.poison_icon_size = None
                app.debuff_icons = {}
                app.load()
                self.assertEqual(app.poison_region, rect)
                self.assertIsNotNone(app.poison_icon_size)
                self.assertEqual(app.debuff_icons, {"自定义减益": png})


class WorkerTests(unittest.TestCase):
    def run_scene(self, poisoned=False, change_focus=False, clear_after_first=False):
        clock, sent = [0.0], []
        cancel = threading.Event()
        def wait(seconds):
            clock[0] += seconds
            if clock[0] >= 3:
                cancel.set()
        cancel.wait = wait
        def foreground():
            return 456 if change_focus and clock[0] < 1 else 123
        def send(key, hwnd, token, *, require_ch9329=False, recheck=None):
            self.assertEqual(foreground(), 123)
            self.assertEqual(require_ch9329, key == "V")
            if recheck is not None and not recheck():
                return False
            sent.append((clock[0], key))
            return True
        native = SimpleNamespace(foreground=foreground, modifiers_down=lambda: False, send=send)
        class Capture:
            monitors = [{}, dict(left=0, top=0, width=1920, height=1080)]
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def grab(self, region):
                self_test.assertEqual(foreground(), 123)
                return np.zeros((40, 40, 4), np.uint8)
        self_test = self
        rect = dict(left=10, top=10, width=40, height=40)
        options = dict(stop_on_error=True)
        for key in ("strike", "judgment"):
            options[key+"_region"], options[key+"_reference"] = rect.copy(), object()
        detector = Mock()
        def read_debuff(frame):
            if clock[0] < .5 and not (clear_after_first and any(key == "V" for _, key in sent)):
                return PoisonHit("自定义减益", 1, 34)
            return None
        detector.find.side_effect = read_debuff
        if poisoned:
            options.update(poison_region=rect.copy(), poison_icon_size=34)
        events = queue.Queue()
        worker = CombatWorker(native, events)
        worker.cancel = cancel
        with patch("mss.MSS", Capture), patch("wow_assistant.combat.worker.time.monotonic", lambda: clock[0]), patch("wow_assistant.combat.worker.PoisonDetector", return_value=detector), patch("wow_assistant.combat.worker.classify_icon", return_value=(False, 1)), patch("wow_assistant.combat.worker.classify_attack_icon", return_value=(True, 1)):
            worker.run(123, rect, object(), .9, options)
        self.assertFalse(any(kind == "error" for kind, _ in events.queue))
        if poisoned:
            self.assertTrue(any(kind == "log" and "CH9329 已发送 V" in message for kind, message in events.queue))
        return sent

    def test_poison_sends_v_before_attacks_and_waits_for_gcd(self):
        sent = self.run_scene(poisoned=True)
        self.assertEqual(sent[0][1], "V")
        cleanse_presses = [now for now, key in sent if key == "V"]
        self.assertEqual(len(cleanse_presses), 3)
        self.assertLessEqual(cleanse_presses[-1] - cleanse_presses[0], .6)
        attacks = [now for now, key in sent if key == "E"]
        self.assertTrue(attacks)
        self.assertGreaterEqual(attacks[0], cleanse_presses[-1] + 1.5)

    def test_focus_return_resumes_same_session_without_manual_restart(self):
        sent = self.run_scene(change_focus=True)
        self.assertTrue(sent)
        self.assertTrue(all(now >= 1 for now, _ in sent))

    def test_disappearing_debuff_stops_after_first_press(self):
        sent = self.run_scene(poisoned=True, clear_after_first=True)
        self.assertEqual(sum(key == "V" for _, key in sent), 1)


if __name__ == "__main__":
    unittest.main()
