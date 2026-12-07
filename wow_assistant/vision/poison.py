"""在已校验的减益栏内查找已配置的减益图标。"""

from base64 import b64decode
from dataclasses import dataclass
from ..geometry import region_on_screen
from ..paths import asset_path

POISON_TEMPLATES = (asset_path("poison_1.png"), asset_path("poison_2.png"))
BUILTIN_ICONS = dict(poison_1="内置中毒 1", poison_2="内置中毒 2")
CLEANSE_RETRY = 1.6
CLEANSE_BURST_GAP = .20
CLEANSE_BURST_WINDOW = .60
CLEANSE_BURST_COUNT = 3


def single_debuff_slot(region):
    return region["width"] <= 1.5 * region["height"] and region["height"] <= 128


def debuff_search_region(region, monitors):
    monitor = next((item for item in monitors if region_on_screen(region, (item,))), None)
    if monitor is None or not single_debuff_slot(region):
        return region
    # 兼容旧版只框住一格的校验，覆盖同一排图标移位的情况。
    reach = 4 * region["width"]
    left = max(monitor["left"], region["left"] - reach)
    right = min(monitor["left"] + monitor["width"], region["left"] + region["width"] + reach)
    margin = max(2, region["height"] // 8)
    top = max(monitor["top"], region["top"] - margin)
    bottom = min(monitor["top"] + monitor["height"], region["top"] + region["height"] + margin)
    return dict(left=left, top=top, width=right-left, height=bottom-top)


def validate_debuff_icon(frame):
    import cv2

    if frame is None:
        raise ValueError("无法读取减益图标")
    height, width = frame.shape[:2]
    if min(height, width) < 16 or max(height, width) > 128 or min(height, width) / max(height, width) < .8:
        raise ValueError("请框选一个完整、近似正方形的减益图标（16～128 像素）")
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    vertical, horizontal = height // 8, width // 8
    if gray[vertical:-vertical, horizontal:-horizontal].std() < 8:
        raise ValueError("图标缺少可识别的纹理，请重新框选")


def decode_debuff_icon(png):
    import cv2
    import numpy as np

    return cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR) if png else None


def load_debuff_icons(value):
    import cv2

    if not isinstance(value, dict):
        return {}, ["减益图标配置格式错误"]
    icons, errors = {}, []
    names = {name.casefold() for name in (*BUILTIN_ICONS, *BUILTIN_ICONS.values())}
    for name, encoded in value.items():
        try:
            if not name.strip() or len(name) > 40 or name.casefold() in names:
                raise ValueError("名称为空、过长或重复")
            if not isinstance(encoded, str) or len(encoded) > 90_000:
                raise ValueError("图标数据无效")
            png = b64decode(encoded, validate=True)
            if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("图标数据须为 PNG")
            validate_debuff_icon(decode_debuff_icon(png))
            icons[name] = png
            names.add(name.casefold())
        except (ValueError, cv2.error) as exc:
            errors.append(f"{name} · {exc}")
    return icons, errors


@dataclass
class PoisonHit:
    name: str
    score: float
    size: int


class PoisonDetector:
    def __init__(self, icon_size=None, paths=POISON_TEMPLATES, *, custom_icons=None):
        import cv2

        self.templates = []
        base_sizes = range(20, 65, 2) if icon_size is None else range(max(16, icon_size-2), icon_size+3, 2)
        references = {path.stem: path.read_bytes() for path in paths}
        references.update(custom_icons or {})
        for name, png in references.items():
            reference = decode_debuff_icon(png)
            if reference is None or min(reference.shape[:2]) < 12:
                raise ValueError(f"减益模板无效：{name}")
            sizes = set(base_sizes)
            custom = custom_icons is not None and name in custom_icons
            height, width = reference.shape[:2]
            native_size = round((height + width) / 2)
            if custom:
                sizes.update(size for size in range(native_size-2, native_size+3) if 16 <= size <= 128)
            for size in sizes:
                dimensions = (round(width * size / native_size), round(height * size / native_size)) if custom else (size, size)
                image = cv2.resize(reference, dimensions, interpolation=cv2.INTER_AREA)
                # 不比较外边框、光点和倒计时文字，保留图标主体纹理。
                margin = max(2, round(size*0.12))
                image = image[margin:-margin, margin:-margin]
                needle = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
                if needle.std() >= 5:
                    self.templates.append((name, size, image, needle))

    def find(self, frame):
        import cv2
        import numpy as np

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        best = None
        for name, size, image, needle in self.templates:
            h, width = needle.shape
            if h > gray.shape[0] or width > gray.shape[1]:
                continue
            scores = cv2.matchTemplate(gray, needle, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(scores)
            if not np.isfinite(score) or score < 0.88 or (best and score <= best.score):
                continue
            patch = frame[y:y+h, x:x+width]
            error = np.abs(patch.astype(np.float32)-image.astype(np.float32)).mean()
            if error <= 35:
                best = PoisonHit(name, float(score), size)
        return best


class CleansePolicy:
    """出现配置的图标即净化，公共冷却后按识别结果复查。"""
    def __init__(self):
        self.last_sent = -float("inf")
        self.block_until = 0.0
        self.count = 0
        self.pending = False
        self.absent_since = None
        self.confirmed = 0
        self.burst_started = None
        self.burst_count = 0

    def observe(self, now, hit):
        if hit is not None:
            self.absent_since = None
        elif self.pending:
            self.burst_started = None
            if self.absent_since is None:
                self.absent_since = now
            elif now-self.absent_since >= 0.25:
                self.pending = False
                self.confirmed += 1
                return True
        return False

    def due(self, now, hit):
        if hit is None:
            return False
        gap = now - self.last_sent
        return gap >= CLEANSE_RETRY or (self.burst_started is not None
                                       and now - self.burst_started <= CLEANSE_BURST_WINDOW
                                       and self.burst_count < CLEANSE_BURST_COUNT and gap >= CLEANSE_BURST_GAP)

    def sent(self, now):
        if self.burst_started is None or now - self.burst_started > CLEANSE_BURST_WINDOW:
            self.burst_started = now
            self.burst_count = 0
        self.burst_count += 1
        self.last_sent = now
        self.block_until = now+1.5
        self.count += 1
        self.pending = True
        self.absent_since = None
