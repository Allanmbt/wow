import json
from pathlib import Path
import queue
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from wow_assistant.combat.skills import ATTACK_SKILLS, HAMMER_UNAVAILABLE, TEMPLATE, infer_hammer_region
from wow_assistant.tools.diagnose_ctrl import (CONFIG, DiagnosticHotkeys,
                           DiagnosticInput, print_summary, probe_icons)


class DiagnosticTests(unittest.TestCase):
    def test_input_methods_are_disabled(self):
        native = DiagnosticInput.__new__(DiagnosticInput)
        with self.assertRaises(AssertionError):
            native.send("Q", 123, None)
        with self.assertRaises(AssertionError):
            native.right_click(123, None, lambda: True)

    def test_hotkey_queues_diagnostic_and_toggle_without_doing_work_in_hook(self):
        hotkeys = DiagnosticHotkeys.__new__(DiagnosticHotkeys)
        hotkeys.events = queue.Queue()
        hotkeys.on_toggle()
        self.assertEqual(list(hotkeys.events.queue), [("raw_hotkey", None), ("toggle", None)])

    def test_summary_reports_no_hotkey_or_listener_failure(self):
        lines = []
        print_summary([], 0, [], ["实体总开关监听失败"], Path("diagnostics"), lines.append)
        self.assertTrue(any("实体总开关通知：0 次" in line for line in lines))
        self.assertTrue(any("实体总开关监听失败" in line for line in lines))

    def test_icon_probe_saves_evidence_without_sending_input(self):
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
        config["combat_role"] = "pvp"
        config["hammer"] = True
        images = {}
        for key, path in [("seal", TEMPLATE), *((key, path) for key, (_, _, path) in ATTACK_SKILLS.items())]:
            if not config.get(key + "_region") or not path.exists():
                continue
            images[tuple(sorted(config[key+"_region"].items()))] = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1)
        hammer_region = config.get("hammer_region") or infer_hammer_region(config.get("seal_region"), config.get("judgment_region"))
        if hammer_region is None:
            hammer_region = config["hammer_region"] = dict(left=20, top=20, width=58, height=53)
        images[tuple(sorted(hammer_region.items()))] = cv2.imdecode(np.frombuffer(HAMMER_UNAVAILABLE.read_bytes(), np.uint8), 1)
        class Capture:
            monitors = [{}, dict(left=0, top=0, width=8000, height=4000)]
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def grab(self, region):
                image = images[tuple(sorted(region.items()))]
                return np.dstack((image, np.full(image.shape[:2], 255, np.uint8)))
        native = SimpleNamespace(api=SimpleNamespace(GetAsyncKeyState=lambda key: 0),
            client_bounds=lambda hwnd: dict(left=0, top=0, width=8000, height=4000),
            send=Mock(side_effect=AssertionError("不能发送输入")), right_click=Mock())
        snapshot = dict(foreground=dict(hwnd=123, title="Game", pid=456, process="wow.exe", own=False),
                        mouse_window=dict(hwnd=123, title="Game"))
        messages = []
        with (tempfile.TemporaryDirectory() as directory, patch("mss.MSS", Capture),
              patch("wow_assistant.tools.diagnose_ctrl.load_config", return_value=config)):
            result = probe_icons(native, snapshot, Path(directory), 1, "sample", messages.append)
            self.assertIs(result["q_ready"], True)
            self.assertEqual(len(list(Path(directory).glob("*.png"))), len(images))
            config["hammer"] = False
            disabled = probe_icons(native, snapshot, Path(directory), 2, "sample", messages.append)
            self.assertIn("hammer", result["inside"])
            self.assertNotIn("hammer", disabled["inside"])
            config.update(combat_role="pve", pve_seal_region=None, holy_shield_region=None, consecration_region=None)
            pve = probe_icons(native, snapshot, Path(directory), 3, "sample", messages.append)
            self.assertEqual(set(pve["inside"]), {"strike", "judgment"})
        self.assertTrue(any("愤怒之锤] 灰暗/不可用" in message for message in messages))
        native.send.assert_not_called()
        native.right_click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
