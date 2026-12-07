"""技能、目标框和圣印舞的校验入口。"""

from ..combat.roles import PVP, PVE
from ..combat.skills import PVE_SKILLS, HammerIcon, classify_pve_icon, icon_image, validate_skill_regions
from ..vision.poison import BUILTIN_ICONS, POISON_TEMPLATES, PoisonDetector, single_debuff_slot, validate_debuff_icon
from ..vision.seal import SealDetector, setup_complete
from ..vision.target import TargetFrameDetector, load_frame, saved_frame
from .selection import select_screen_region


class Calibration:
    role = PVP
    pve_seal_region = pve_seal_reference = None

    @property
    def active_seal(self):
        return (self.pve_seal_region, self.pve_seal_reference) if self.role == PVE else (self.region, self.reference)

    def calibration_regions(self):
        regions = {key: self.e_regions.get(self.role.skill_config_key(key)) for key in self.role.attack_skills}
        return dict(regions, seal=self.active_seal[0])

    def calibrate(self, key):
        if self.selecting or (key != "seal" and key not in self.role.attack_skills):
            return
        self.stop()
        self.selecting = True
        self.log("框选愤怒之锤的完整图标，灰暗或点亮均可" if key == "hammer"
                 else "框选一个完整就绪图标 · 圣印需未开启 · 攻击技能需无倒计时")
        self.root.withdraw()
        def selected(region, frame):
            try:
                import cv2
                regions = self.calibration_regions()
                regions[key] = region
                validate_skill_regions(regions, include_hammer=(key == "hammer"))
                config_key = self.role.skill_config_key(key)
                if not (16 <= region["width"] <= 200 and 16 <= region["height"] <= 200
                        and 0.65 <= region["width"] / region["height"] <= 1.5 and frame.std() >= 8):
                    raise ValueError("请仅框选一个完整技能图标（16～200 像素）")
                if key != "seal":
                    center = cv2.cvtColor(icon_image(frame)[12:36, 12:36], cv2.COLOR_BGR2GRAY)
                    if center.std() < 3:
                        raise ValueError("图标中心缺少纹理，请重新框选")
                if key == "hammer":
                    state, _ = HammerIcon().classify(frame)
                    if state is None:
                        raise ValueError("未确认愤怒之锤图标，请在灰暗或点亮且无倒计时时框选")
                    if state is False or self.role == PVE:
                        self.e_regions[config_key] = region
                        self.persist()
                        self.update_labels()
                        return
                if key in PVE_SKILLS:
                    import numpy as np

                    reference = cv2.imdecode(np.frombuffer(PVE_SKILLS[key][2].read_bytes(), np.uint8), cv2.IMREAD_COLOR)
                    if classify_pve_icon(frame, reference)[0] is not True:
                        raise ValueError("请框选中央技能栏上已就绪的完整图标，等待倒计时消失")
                    self.e_regions[config_key] = region
                    self.persist()
                    self.update_labels()
                    return
                path = self.role.seal_template if key == "seal" else self.role.attack_skills[key][2]
                ok, encoded = cv2.imencode(".png", frame)
                if not ok:
                    raise ValueError("PNG 编码失败")
                path.write_bytes(encoded.tobytes())
                if key == "seal" and self.role == PVE:
                    self.pve_seal_region, self.pve_seal_reference = region, frame
                elif key == "seal":
                    self.region, self.reference = region, frame
                else:
                    self.e_regions[key], self.e_references[key] = region, frame
                self.persist()
                self.update_labels()
            except Exception as exc:
                self.status.set(f"定位失败：{exc}")
        self.root.after(200, lambda: select_screen_region(self.root, selected,
                           lambda: setattr(self, "selecting", False), include_frame=True))

    def configure_debuffs(self):
        import base64
        import tkinter as tk
        from tkinter import messagebox, ttk

        if self.selecting:
            return
        existing = self.debuff_settings_window
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        dialog = self.debuff_settings_window = tk.Toplevel(self.root)
        dialog.title("减益栏 V")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        panel = ttk.Frame(dialog, padding=12)
        panel.pack(fill="both", expand=True)
        area = tk.StringVar(dialog)
        ttk.Label(panel, textvariable=area).pack(anchor="w", pady=(0, 6))

        list_frame = ttk.Frame(panel)
        list_frame.pack(fill="x")
        ttk.Style(dialog).configure("Debuff.Treeview", rowheight=34)
        icons = ttk.Treeview(list_frame, columns=("action",), show="tree headings", height=6,
                             selectmode="browse", style="Debuff.Treeview")
        icons.heading("#0", text="减益图标", anchor="w")
        icons.heading("action", text="操作")
        icons.column("#0", width=305, stretch=True)
        icons.column("action", width=58, anchor="center", stretch=False)
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=icons.yview)
        icons.configure(yscrollcommand=scroll.set)
        icons.pack(side="left", fill="x", expand=True)
        scroll.pack(side="right", fill="y")
        previews = []
        feedback = tk.StringVar(dialog)

        def refresh():
            region = self.poison_region
            if region:
                expanded = " · 自动覆盖同排邻格" if single_debuff_slot(region) else ""
                area.set(f"已校验 {region['width']} × {region['height']} 像素{expanded}")
            else:
                area.set("尚未校验整排减益栏")
            icons.delete(*icons.get_children())
            previews.clear()
            entries = [(BUILTIN_ICONS[path.stem], path.read_bytes()) for path in POISON_TEMPLATES]
            entries.extend(self.debuff_icons.items())
            for name, png in entries:
                preview = tk.PhotoImage(master=dialog, data=base64.b64encode(png))
                factor = max(1, (max(preview.width(), preview.height()) + 29)//30)
                previews.append(preview.subsample(factor))
                action = "删除" if name in self.debuff_icons else ""
                icons.insert("", "end", text=name, image=previews[-1], values=(action,))

        def delete_icon(row):
            if not row:
                return
            name = icons.item(row, "text")
            if name not in self.debuff_icons:
                return
            if not messagebox.askyesno("删除减益图标", f"确定删除「{name}」？两个角色将同时停用此图标。",
                                       parent=dialog):
                return
            self.stop()
            self.status.set("减益配置已更新 · 待启动")
            previous = self.debuff_icons
            self.debuff_icons = previous.copy()
            del self.debuff_icons[name]
            try:
                self.persist()
            except OSError as exc:
                self.debuff_icons = previous
                self.status.set("已停止")
                feedback.set(f"删除失败 · {exc}")
                return
            refresh()
            feedback.set(f"已删除 {name}")

        def click_action(event):
            if icons.identify_column(event.x) == "#1":
                delete_icon(icons.identify_row(event.y))
                return "break"

        icons.bind("<ButtonRelease-1>", click_action)

        def add_icon():
            name = entered_name.get().strip()
            names = (*BUILTIN_ICONS, *BUILTIN_ICONS.values(), *self.debuff_icons)
            if not name or len(name) > 40 or name.casefold() in {item.casefold() for item in names}:
                feedback.set("请输入 1～40 字且未使用的减益名称")
                return

            def selected(region, frame):
                import cv2

                previous = self.debuff_icons
                try:
                    validate_debuff_icon(frame)
                    ok, encoded = cv2.imencode(".png", frame)
                    if not ok:
                        raise ValueError("图标保存失败")
                    self.debuff_icons = {**previous, name: encoded.tobytes()}
                    self.persist()
                except (OSError, ValueError, cv2.error) as exc:
                    self.debuff_icons = previous
                    feedback.set(f"添加失败 · {exc}")
                    return
                entered_name.set("")
                refresh()
                icons.yview_moveto(1)
                feedback.set(f"已保存 {name}")

            self.stop()
            self.selecting = True
            self.log("请框选一个完整的玩家减益图标，倒计时文字尽量留在框外")
            dialog.withdraw()
            self.root.withdraw()

            def closed():
                self.selecting = False
                dialog.deiconify()

            self.root.after(200, lambda: select_screen_region(self.root, selected, closed, include_frame=True))

        buttons = ttk.Frame(panel)
        buttons.pack(fill="x", pady=(8, 0))
        entered_name = tk.StringVar(dialog)
        ttk.Label(buttons, text="名称").pack(side="left")
        ttk.Entry(buttons, textvariable=entered_name, width=15).pack(side="left", padx=5)
        ttk.Button(buttons, text="截图添加", command=add_icon).pack(side="left")
        ttk.Button(buttons, text="校验整排减益栏", command=lambda: self.calibrate_poison(
            dialog=dialog, on_saved=refresh, feedback=feedback)).pack(side="right")
        ttk.Label(panel, textvariable=feedback, style="Notice.TLabel", wraplength=360).pack(anchor="w", pady=(6, 0))
        refresh()

    def calibrate_poison(self, *, dialog=None, on_saved=None, feedback=None):
        if self.selecting:
            return
        self.stop()
        self.selecting = True
        prompt = "出现任一已添加的减益时，请框选玩家的整排减益栏"
        self.monitor_status.set(prompt)
        self.log(prompt)
        if dialog is not None:
            dialog.withdraw()
        self.root.withdraw()
        def selected(region, frame):
            try:
                if not (20 <= region["height"] <= 400 and 20 <= region["width"] <= 1200):
                    raise ValueError("请框选自己的减益栏，范围应在 1200×400 像素以内")
                hit = PoisonDetector(custom_icons=self.debuff_icons).find(frame)
                if hit is None:
                    raise ValueError("未核验到已配置的图标，请在出现对应减益时重新框选")
                old_region, old_size = self.poison_region, self.poison_icon_size
                self.poison_region, self.poison_icon_size = dict(region), hit.size
                try:
                    self.persist()
                except Exception:
                    self.poison_region, self.poison_icon_size = old_region, old_size
                    raise
                self.update_labels()
                if on_saved is not None:
                    on_saved()
                if feedback is not None:
                    feedback.set("已保存减益栏范围")
            except Exception as exc:
                (feedback if feedback is not None else self.monitor_status).set(f"净化校验失败 · {exc}")

        def closed():
            self.selecting = False
            self.monitor_status.set("")
            if dialog is not None:
                dialog.deiconify()

        self.root.after(200, lambda: select_screen_region(self.root, selected, closed, include_frame=True))

    def save_target_frame(self, profile):
        if profile == self.target_frame:
            return
        previous, self.target_frame = self.target_frame, profile
        try:
            self.persist()
        except OSError:
            self.target_frame = previous
            raise
        self.update_labels()

    def calibrate_target(self):
        if self.selecting:
            return
        bound = self.bound_window
        self.stop()
        self.selecting = True
        self.log("选中一个存活目标，框住目标框左侧完整的三行矩形区域")
        self.root.withdraw()

        def selected(region, image):
            try:
                match = TargetFrameDetector().locate(image)
                if not match:
                    raise ValueError("请选择名称栏红底的目标，再框住名称、血量和下方一行及左右边框")
                rect, reading = match
                rect = dict(rect, left=rect["left"] + region["left"], top=rect["top"] + region["top"])
                hwnd = self.native.window_at(rect["left"] + rect["width"] // 2, rect["top"] + rect["height"] // 2)
                if not self.native.is_game_window(hwnd):
                    hwnd = bound
                if not self.native.is_game_window(hwnd):
                    raise ValueError("框选区域需要位于游戏窗口内")
                profile = load_frame(saved_frame(rect, self.native.client_bounds(hwnd)))
                if profile is None:
                    raise ValueError("目标框超出游戏窗口")
                self.save_target_frame(profile)
                self.status.set(f"目标框已保存 · {reading.describe()}")
            except Exception as exc:
                self.status.set(f"目标框定位失败 · {exc}")

        self.root.after(200, lambda: select_screen_region(self.root, selected,
                        lambda: setattr(self, "selecting", False), include_frame=True))

    def calibrate_seal_dance(self, key):
        if self.selecting or not self.role.seal_dance:
            return
        bound = self.bound_window
        self.stop()
        self.selecting = True
        self.root.withdraw()

        def selected(region, image):
            try:
                detector = SealDetector(self.seal_setup)
                setup = self.seal_setup.copy()
                if key == "righteous_icon":
                    setup[key], setup["storage_size"] = detector.learn_righteous(image)
                else:
                    if key == "current":
                        match = detector.locate_current(image)
                        if match is None:
                            raise ValueError("开启命令、正义或智慧圣印，框住完整金边图标和下方名称")
                        setup["current_format"], (left, top, width, height) = match
                        region = dict(left=region["left"] + left, top=region["top"] + top,
                                      width=width, height=height)
                    else:
                        stored, _, known = detector.read_storage(image)
                        if not stored or not known:
                            raise ValueError("有储存图标时，框住左侧这排储存增益的位置")
                    hwnd = self.native.window_at(region["left"] + region["width"] // 2,
                                                 region["top"] + region["height"] // 2)
                    if not self.native.is_game_window(hwnd):
                        hwnd = bound
                    if not self.native.is_game_window(hwnd):
                        raise ValueError("请在游戏窗口内框选")
                    profile = load_frame(saved_frame(region, self.native.client_bounds(hwnd)))
                    if profile is None:
                        raise ValueError("所选区域超出游戏窗口或太小")
                    setup[key] = profile
                previous, self.seal_setup = self.seal_setup, setup
                try:
                    self.persist()
                except OSError:
                    self.seal_setup = previous
                    raise
                self.update_labels()
                self.status.set("圣印校验已完成" if setup_complete(setup) else "已保存本项 · 可继续校验其他项")
            except Exception as exc:
                self.status.set(f"圣印校验失败 · {exc}")

        self.root.after(200, lambda: select_screen_region(self.root, selected,
                        lambda: setattr(self, "selecting", False), include_frame=True))
