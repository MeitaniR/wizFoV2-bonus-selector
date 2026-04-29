"""
Wizardry 外伝 五つの試練 - ボーナスポイント自動厳選ツール
=======================================================
キャラクター作成時のボーナスポイントを自動で厳選するツールです。
画面からOCRでボーナスポイントを読み取り、目標値に達するまで
自動でリロールを繰り返します。

Copyright (c) 2025
License: MIT
"""

__version__ = "1.0.3"

import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import threading
import time
import json
import os
import re
import ctypes
import ctypes.wintypes
from datetime import datetime
from dataclasses import dataclass, asdict
from typing import Optional, List, Tuple

# ---------------------------------------------------------------------------
# 依存ライブラリの読み込み
# ---------------------------------------------------------------------------
MISSING_LIBS = []

try:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.02
except ImportError:
    MISSING_LIBS.append("pyautogui")

try:
    from PIL import Image, ImageTk, ImageGrab
except ImportError:
    MISSING_LIBS.append("Pillow")

try:
    import pytesseract
except ImportError:
    MISSING_LIBS.append("pytesseract")

try:
    import cv2
    import numpy as np
except ImportError:
    MISSING_LIBS.append("opencv-python")

try:
    import keyboard
except ImportError:
    MISSING_LIBS.append("keyboard")

try:
    import win32gui
    import win32con
    import win32api  # noqa: F401
except ImportError:
    MISSING_LIBS.append("pywin32")

# ---------------------------------------------------------------------------
# Windows DPI スケーリング対応
# ---------------------------------------------------------------------------
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


# ===========================================================================
# キー送信エンジン
# ===========================================================================

# --- Virtual Key Code テーブル ---
VK_MAP = {
    "return": 0x0D, "enter": 0x0D,
    "escape": 0x1B, "esc": 0x1B,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "tab": 0x09, "space": 0x20, "backspace": 0x08,
    **{str(i): 0x30 + i for i in range(10)},
    **{chr(c): c for c in range(0x41, 0x5B)},  # A-Z
    **{chr(c).lower(): c for c in range(0x41, 0x5B)},  # a-z
}

# --- SendInput 用構造体 ---
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.wintypes.WORD),
        ("wScan", ctypes.wintypes.WORD),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("time", ctypes.wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT)]
    _fields_ = [
        ("type", ctypes.wintypes.DWORD),
        ("u", _U),
    ]


def _send_key_sendinput(key_name: str, delay: float = 0.05) -> bool:
    """Windows SendInput API でキーを送信する。"""
    vk = VK_MAP.get(key_name.lower())
    if vk is None:
        return False
    scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0)
    extra = ctypes.pointer(ctypes.c_ulong(0))

    for flags in (0, _KEYEVENTF_KEYUP):
        inp = _INPUT()
        inp.type = _INPUT_KEYBOARD
        inp.u.ki.wVk = vk
        inp.u.ki.wScan = scan
        inp.u.ki.dwFlags = flags
        inp.u.ki.time = 0
        inp.u.ki.dwExtraInfo = extra
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        time.sleep(0.03)

    time.sleep(delay)
    return True


def _send_key_pyautogui(key_name: str, delay: float = 0.05) -> bool:
    """pyautogui でキーを送信する。"""
    pyautogui.press(key_name)
    time.sleep(delay)
    return True


def _send_key_keyboard(key_name: str, delay: float = 0.05) -> bool:
    """keyboard ライブラリ（ドライバレベル）でキーを送信する。"""
    keyboard.press_and_release(key_name)
    time.sleep(delay)
    return True


KEY_METHODS = {
    "keyboard": _send_key_keyboard,
    "SendInput": _send_key_sendinput,
    "pyautogui": _send_key_pyautogui,
}


# ===========================================================================
# ゲームデータ定義
# ===========================================================================

# 種族基本能力値  (力, 知恵, 信仰心, 生命力, 素早さ, 運の強さ)
# {race_id: {gender_id: (STR, IQ, PIE, VIT, AGI, LUK)}}
BASE_STATS = {
    1: {1: (9, 8, 5, 8, 8, 9),  2: (8, 8, 5, 9, 8, 9)},    # 人間
    2: {1: (7, 10, 7, 6, 9, 6), 2: (6, 10, 7, 7, 9, 6)},   # エルフ
    3: {1: (11, 7, 5, 10, 5, 6), 2: (10, 7, 5, 11, 5, 6)},  # ドワーフ
    4: {1: (7, 7, 10, 8, 7, 8), 2: (6, 7, 10, 9, 7, 8)},    # ノーム
    5: {1: (5, 7, 5, 6, 10, 15), 2: (4, 7, 5, 7, 10, 15)},  # ホビット
}

# 職業就職条件  (力, 知恵, 信仰心, 生命力, 素早さ, 運の強さ)
JOB_REQUIREMENTS = {
    "戦士":       (11, 0, 0, 0, 0, 0),
    "魔法使い":   (0, 11, 0, 0, 0, 0),
    "僧侶":       (0, 0, 11, 0, 0, 0),
    "盗賊":       (0, 0, 0, 0, 11, 0),
    "ビショップ": (0, 12, 12, 0, 0, 0),
    "侍":         (15, 11, 0, 14, 10, 0),
    "ロード":     (15, 12, 12, 15, 14, 15),
    "忍者":       (15, 15, 15, 15, 15, 15),
}

# 性格制限  None=制限なし
#   [1]=善のみ  [1,2]=善・中立  [1,3]=善・悪  [2,3]=中立・悪  [3]=悪のみ
# Wizardry外伝 五つの試練の仕様:
#   戦士・魔法使い : 善/中立/悪 (制限なし)
#   僧侶          : 善/悪    (中立不可)
#   盗賊          : 中立/悪  (善不可)        ← v1.0.3 で修正
#   ビショップ    : 善/悪    (中立不可)
#   侍            : 善/中立  (悪不可)
#   ロード        : 善のみ
#   忍者          : 悪のみ
JOB_ALIGNMENT = {
    "戦士":       None,
    "魔法使い":   None,
    "僧侶":       [1, 3],
    "盗賊":       [2, 3],
    "ビショップ": [1, 3],
    "侍":         [1, 2],
    "ロード":     [1],
    "忍者":       [3],
}

ALL_JOBS = list(JOB_REQUIREMENTS.keys())
STAT_NAMES = ["力", "知恵", "信仰心", "生命力", "素早さ", "運の強さ"]
STAT_CAP = 18  # 各能力値の上限

RACE_NAMES = {1: "人間", 2: "エルフ", 3: "ドワーフ", 4: "ノーム", 5: "ホビット"}
GENDER_NAMES = {1: "男", 2: "女"}
ALIGNMENT_NAMES = {1: "善", 2: "中立", 3: "悪"}


def get_available_jobs(race: int, gender: int, alignment: int, bonus: int) -> List[str]:
    """指定条件で就ける職業リストを返す。"""
    base = BASE_STATS.get(race, {}).get(gender, (8, 8, 5, 8, 8, 9))
    available = []
    for job_name, reqs in JOB_REQUIREMENTS.items():
        align_req = JOB_ALIGNMENT[job_name]
        if align_req is not None and alignment not in align_req:
            continue
        needed = sum(max(0, reqs[i] - base[i]) for i in range(6))
        if needed <= bonus:
            available.append(job_name)
    return available


def get_job_index(race: int, gender: int, alignment: int,
                  bonus: int, target_job: str) -> Optional[int]:
    """目標職業がリストの何番目か (1-indexed) を返す。見つからなければ None。"""
    jobs = get_available_jobs(race, gender, alignment, bonus)
    for i, j in enumerate(jobs):
        if j == target_job:
            return i + 1
    return None


# ===========================================================================
# 設定
# ===========================================================================
CONFIG_FILE = "wiz_bonus_config.json"


@dataclass
class Config:
    """アプリケーション設定。JSON でファイルに永続化する。"""

    # --- 厳選条件 ---
    min_bonus: int = 20
    target_job: str = "戦士"
    race: int = 1       # 1-5
    gender: int = 1     # 1=男, 2=女
    alignment: int = 1  # 1=善, 2=中立, 3=悪

    # --- OCR 読み取り領域 (スクリーン座標) ---
    ocr_x: int = 0
    ocr_y: int = 0
    ocr_w: int = 200
    ocr_h: int = 50

    # --- タイミング (秒) ---
    delay_key: float = 0.15
    delay_transition: float = 0.8
    delay_ocr: float = 0.5
    delay_distribute: float = 0.08

    # --- Tesseract ---
    tesseract_path: str = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

    # --- OCR 前処理 ---
    ocr_scale: float = 4.0
    ocr_use_clahe: bool = True

    # --- 操作 ---
    hotkey: str = "F9"
    window_title: str = "WizardryFoV2"
    key_method: str = "keyboard"

    # --- フォーカス用クリック座標 (0=無効) ---
    click_x: int = 0
    click_y: int = 0

    def save(self, path: str = CONFIG_FILE) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2, ensure_ascii=False)

    @classmethod
    def load(cls, path: str = CONFIG_FILE) -> "Config":
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
            return cls(**valid)
        return cls()


# ===========================================================================
# ウィンドウ管理
# ===========================================================================
class WindowManager:
    """ゲームウィンドウの検出とフォーカス管理。"""

    @staticmethod
    def find_windows(title_part: str) -> List[Tuple[int, str]]:
        """タイトルに *title_part* を含む可視ウィンドウを返す。"""
        results: List[Tuple[int, str]] = []

        def _cb(hwnd, extra):
            if win32gui.IsWindowVisible(hwnd):
                text = win32gui.GetWindowText(hwnd)
                if title_part.lower() in text.lower():
                    extra.append((hwnd, text))

        try:
            win32gui.EnumWindows(_cb, results)
        except Exception:
            pass
        return results

    @staticmethod
    def focus_window(hwnd: int) -> bool:
        """ウィンドウを前面に出す。複数の方法を試行する。"""
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                time.sleep(0.2)

            # ALT キーで Windows のフォアグラウンド制限を回避
            user32 = ctypes.windll.user32
            user32.keybd_event(0x12, 0, 0, 0)   # ALT down
            user32.keybd_event(0x12, 0, 2, 0)   # ALT up
            time.sleep(0.05)

            win32gui.SetForegroundWindow(hwnd)
            time.sleep(0.1)
            return win32gui.GetForegroundWindow() == hwnd
        except Exception:
            return False

    @staticmethod
    def get_foreground_title() -> str:
        try:
            return win32gui.GetWindowText(win32gui.GetForegroundWindow())
        except Exception:
            return ""

    @staticmethod
    def list_all_windows() -> List[str]:
        """可視ウィンドウのタイトル一覧を返す (デバッグ用)。"""
        titles: List[str] = []

        def _cb(hwnd, extra):
            if win32gui.IsWindowVisible(hwnd):
                t = win32gui.GetWindowText(hwnd)
                if t.strip():
                    extra.append(t)

        try:
            win32gui.EnumWindows(_cb, titles)
        except Exception:
            pass
        return titles


# ===========================================================================
# OCR エンジン
# ===========================================================================
class OCREngine:
    """ゲーム画面からボーナスポイントを読み取る。"""

    # ボーナスポイントの有効範囲
    BONUS_MIN = 1
    BONUS_MAX = 99

    def __init__(self, config: Config):
        self.config = config
        self._game_hwnd: Optional[int] = None
        self._debug_count = 0
        self._debug_dir = "ocr_debug_captures"
        self._apply_tesseract_path()

    # --- 公開メソッド -------------------------------------------------------

    def update(self, config: Config) -> None:
        self.config = config
        self._apply_tesseract_path()

    def set_game_hwnd(self, hwnd: int) -> None:
        self._game_hwnd = hwnd

    def read_bonus(self, *, debug_log=None, save_debug: bool = False) -> Optional[int]:
        """ボーナスポイント数値を読み取る。失敗時は None。"""
        c = self.config
        img = self._capture(c.ocr_x, c.ocr_y, c.ocr_w, c.ocr_h, debug_log)
        if img is None:
            if debug_log:
                debug_log("  → キャプチャ失敗")
            return None

        if debug_log:
            arr = np.array(img)
            debug_log(f"  → キャプチャ成功: {img.size}, "
                      f"平均明るさ={arr.mean():.0f}")

        if save_debug:
            self._save_debug_image(img, "capture")

        processed = self._preprocess(img)
        inverted = Image.fromarray(cv2.bitwise_not(np.array(processed)))

        if debug_log:
            parr = np.array(processed)
            white_pct = (parr > 128).sum() / parr.size * 100
            debug_log(f"  → 前処理後: {processed.size}, "
                      f"白ピクセル={white_pct:.1f}%")

        if save_debug:
            self._save_debug_image(processed, "processed")

        return self._ocr_with_strategies(processed, inverted, debug_log)

    def preview(self, x: int, y: int, w: int, h: int):
        """プレビュー用: (元画像, 処理後画像) を返す。"""
        img = self._capture(x, y, w, h)
        if img is None:
            return None, None
        return img, self._preprocess(img)

    # --- 内部メソッド -------------------------------------------------------

    def _apply_tesseract_path(self) -> None:
        if "pytesseract" not in MISSING_LIBS:
            pytesseract.pytesseract.tesseract_cmd = self.config.tesseract_path

    def _ensure_game_foreground(self) -> None:
        if self._game_hwnd and "pywin32" not in MISSING_LIBS:
            try:
                if win32gui.GetForegroundWindow() != self._game_hwnd:
                    WindowManager.focus_window(self._game_hwnd)
                    time.sleep(0.15)
            except Exception:
                pass

    def _capture(self, x, y, w, h, debug_log=None) -> Optional[Image.Image]:
        self._ensure_game_foreground()

        img = self._capture_screen(x, y, w, h)
        if img is not None:
            brightness = np.array(img).mean()
            if brightness < 10 and self._game_hwnd:
                if debug_log:
                    debug_log(f"  → 黒画面検出 (明るさ={brightness:.0f})"
                              " → ウィンドウキャプチャに切替")
                alt = self._capture_window(x, y, w, h)
                if alt is not None:
                    return alt
            return img

        if self._game_hwnd:
            return self._capture_window(x, y, w, h)
        return None

    @staticmethod
    def _capture_screen(x, y, w, h) -> Optional[Image.Image]:
        try:
            return ImageGrab.grab(bbox=(x, y, x + w, y + h))
        except Exception:
            return None

    def _capture_window(self, x, y, w, h) -> Optional[Image.Image]:
        """PrintWindow / BitBlt によるウィンドウキャプチャ (DirectX 対応)。"""
        if not self._game_hwnd:
            return None
        try:
            import win32ui

            rect = win32gui.GetWindowRect(self._game_hwnd)
            rel_x, rel_y = x - rect[0], y - rect[1]

            hwnd_dc = win32gui.GetWindowDC(self._game_hwnd)
            mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
            mem_dc = mfc_dc.CreateCompatibleDC()

            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(mfc_dc, w, h)
            mem_dc.SelectObject(bmp)

            ok = ctypes.windll.user32.PrintWindow(
                self._game_hwnd, mem_dc.GetSafeHdc(), 2)
            if not ok:
                mem_dc.BitBlt((0, 0), (w, h), mfc_dc,
                              (rel_x, rel_y), win32con.SRCCOPY)

            info = bmp.GetInfo()
            bits = bmp.GetBitmapBits(True)
            img = Image.frombuffer(
                "RGB", (info["bmWidth"], info["bmHeight"]),
                bits, "raw", "BGRX", 0, 1)

            if ok:
                img = img.crop((rel_x, rel_y, rel_x + w, rel_y + h))

            mem_dc.DeleteDC()
            mfc_dc.DeleteDC()
            win32gui.ReleaseDC(self._game_hwnd, hwnd_dc)
            bmp.DeleteObject()
            return img
        except Exception:
            return None

    def _preprocess(self, img: Image.Image) -> Image.Image:
        """CLAHE + OTSU 二値化。半透明背景に強い。"""
        arr = np.array(img)
        gray = (cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
                if len(arr.shape) == 3 else arr)

        scale = self.config.ocr_scale
        h, w = gray.shape
        gray = cv2.resize(gray, (int(w * scale), int(h * scale)),
                          interpolation=cv2.INTER_CUBIC)

        if self.config.ocr_use_clahe:
            clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(4, 4))
            gray = clahe.apply(gray)

        _, binary = cv2.threshold(
            gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        return Image.fromarray(binary)

    def _ocr_with_strategies(self, processed, inverted, debug_log) -> Optional[int]:
        """複数の PSM モードで OCR を試行し、最初に成功した値を返す。"""
        strategies = [
            ("psm8通常",  processed, "--psm 8"),
            ("psm8反転",  inverted,  "--psm 8"),
            ("psm7通常",  processed, "--psm 7"),
            ("psm7反転",  inverted,  "--psm 7"),
            ("psm13通常", processed, "--psm 13"),
            ("psm13反転", inverted,  "--psm 13"),
            ("psm10通常", processed, "--psm 10"),
            ("psm10反転", inverted,  "--psm 10"),
        ]

        for name, target_img, psm in strategies:
            try:
                text = pytesseract.image_to_string(
                    target_img,
                    config=f"{psm} -c tessedit_char_whitelist=0123456789",
                ).strip()
                numbers = re.findall(r"\d+", text)
                if not numbers:
                    if debug_log:
                        debug_log(f'  → {name}: "{text}" → なし')
                    continue

                # 1〜99 の範囲のものを優先
                valid = [int(n) for n in numbers
                         if self.BONUS_MIN <= int(n) <= self.BONUS_MAX]
                if valid:
                    val = valid[0]
                else:
                    raw = int(numbers[0])
                    val = raw % 100
                    if debug_log:
                        debug_log(f"  → {name}: {raw} → 補正: {val}")
                    if val < self.BONUS_MIN:
                        continue

                if debug_log:
                    debug_log(f'  → {name}: "{text}" → {val} ★')
                return val

            except Exception as e:
                if debug_log:
                    debug_log(f"  → {name}: 例外 {e}")

        if debug_log:
            debug_log("  → 全方式で認識失敗")
        return None

    def _save_debug_image(self, img: Image.Image, prefix: str) -> None:
        if self._debug_count >= 10:
            return
        self._debug_count += 1
        os.makedirs(self._debug_dir, exist_ok=True)
        path = os.path.join(self._debug_dir,
                            f"{prefix}_{self._debug_count}.png")
        img.save(path)


# ===========================================================================
# 自動厳選エンジン
# ===========================================================================
class AutoSelector:
    """厳選ループを別スレッドで実行する。"""

    _STAT_COUNT = 6

    def __init__(self, config: Config, ocr: OCREngine, log_fn=None):
        self.config = config
        self.ocr = ocr
        self.log = log_fn or print
        self.running = False
        self.rolls = 0
        self.max_bonus = 0
        self._thread: Optional[threading.Thread] = None
        self._key_fn = KEY_METHODS.get(config.key_method, _send_key_keyboard)
        self._game_hwnd: Optional[int] = None

    # --- 制御 ---------------------------------------------------------------

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self.rolls = 0
        self.max_bonus = 0
        self._thread = threading.Thread(target=self._main_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False

    # --- キー送信 -----------------------------------------------------------

    def _key(self, k: str, delay: float = None) -> None:
        if not self.running:
            return
        self._key_fn(k, delay if delay is not None else self.config.delay_key)

    # --- ウィンドウフォーカス ------------------------------------------------

    def _focus_game(self) -> bool:
        if "pywin32" in MISSING_LIBS:
            return False

        c = self.config
        if c.click_x > 0 and c.click_y > 0:
            pyautogui.click(c.click_x, c.click_y)
            time.sleep(0.3)

        windows = WindowManager.find_windows(c.window_title)
        if not windows:
            self.log(f"⚠ ウィンドウ「{c.window_title}」が見つかりません")
            for title in WindowManager.list_all_windows()[:15]:
                self.log(f"    ・{title}")
            return False

        hwnd, title = windows[0]
        self._game_hwnd = hwnd
        self.ocr.set_game_hwnd(hwnd)
        self.log(f'  ゲームウィンドウ: "{title}" (hwnd={hwnd})')

        ok = WindowManager.focus_window(hwnd)
        self.log("  ✓ フォーカス成功" if ok else
                 "  ⚠ フォーカス失敗 — ゲームを手動で前面にしてください")
        time.sleep(0.5)
        return ok

    # --- メインループ -------------------------------------------------------

    def _main_loop(self) -> None:
        c = self.config
        race_name = RACE_NAMES[c.race]
        gender_name = GENDER_NAMES[c.gender]
        align_name = ALIGNMENT_NAMES[c.alignment]

        self.log("=" * 55)
        self.log("厳選開始")
        self.log(f"  目標: ボーナス {c.min_bonus}以上 → {c.target_job}")
        self.log(f"  キー送信: {c.key_method}")
        self.log(f"  {race_name} / {gender_name} / {align_name}")

        # 性格制限の事前チェック
        align_req = JOB_ALIGNMENT[c.target_job]
        if align_req and c.alignment not in align_req:
            self.log(f"⚠ {c.target_job}は性格「{align_name}」では就けません！")
            self.running = False
            return

        base = BASE_STATS[c.race][c.gender]
        reqs = JOB_REQUIREMENTS[c.target_job]
        min_needed = sum(max(0, reqs[i] - base[i]) for i in range(6))
        self.log(f"  {c.target_job}に必要な最低ボーナス: {min_needed}")
        self.log("=" * 55)

        self.log("ゲームウィンドウを検索中...")
        if not self._focus_game():
            self.log("  5秒以内にゲームを手動でクリックしてください")
            time.sleep(5)

        time.sleep(0.5)

        while self.running:
            self.rolls += 1
            self.log(f"--- #{self.rolls} ---")

            # 1. Enter (名前決定)
            # 2周目以降は「決定」選択 + 確定 で Enter 2回必要
            self._key("return")
            time.sleep(c.delay_transition)
            if self.rolls >= 2:
                self._key("return")
                time.sleep(c.delay_transition)
            if not self.running:
                break

            # 2. 種族
            self._key(str(c.race))
            time.sleep(c.delay_transition)
            if not self.running:
                break

            # 3. 性別
            self._key(str(c.gender))
            time.sleep(c.delay_transition)
            if not self.running:
                break

            # 4. 性格
            self._key(str(c.alignment))
            time.sleep(c.delay_transition)
            if not self.running:
                break

            # 5. 職業選択画面 → ボーナスポイント OCR
            time.sleep(c.delay_ocr)

            # キャプチャ前にゲームが前面か確認
            if self._game_hwnd:
                fg = WindowManager.get_foreground_title()
                if c.window_title.lower() not in fg.lower():
                    self.log("  → ゲームが前面にない → 再フォーカス")
                    WindowManager.focus_window(self._game_hwnd)
                    time.sleep(0.3)

            bonus = self.ocr.read_bonus(debug_log=self.log, save_debug=True)

            # リトライ
            for _ in range(3):
                if bonus is not None:
                    break
                time.sleep(0.5)
                bonus = self.ocr.read_bonus()

            if bonus is not None:
                self.max_bonus = max(self.max_bonus, bonus)
                self.log(f"  ボーナス: {bonus}  (最高: {self.max_bonus})")
            else:
                self.log("  ⚠ 読み取り失敗 → スキップ")
                bonus = 0

            if not self.running:
                break

            # 6. 判定
            if bonus >= c.min_bonus:
                job_idx = get_job_index(c.race, c.gender, c.alignment,
                                        bonus, c.target_job)
                if job_idx:
                    self._on_success(bonus, job_idx)
                    break
                else:
                    self.log(f"  ボーナス{bonus}でも{c.target_job}に就けない"
                             " → 続行")

            # 条件未達 → 破棄ルート
            self._discard_character(bonus)

        self.log("終了")

    def _on_success(self, bonus: int, job_idx: int) -> None:
        """目標達成時の処理。"""
        c = self.config
        self.log(f"  ★ 目標達成! {c.target_job}は{job_idx}番目")
        self._key(str(job_idx))

        self.log("")
        self.log("★" * 30)
        self.log(f"  厳選完了！ ボーナス: {bonus}")
        self.log(f"  職業: {c.target_job} (#{job_idx})")
        self.log(f"  試行: {self.rolls}回")
        self.log("★" * 30)
        self.running = False

        try:
            import winsound
            for freq in (800, 1000, 1200, 1500):
                winsound.Beep(freq, 200)
        except Exception:
            pass

    def _discard_character(self, bonus: int) -> None:
        """条件未達のキャラを破棄してループを継続する。"""
        c = self.config

        # 1番の職業を選択
        self.log("  [6] 1番職業を選択")
        self._key("1")
        time.sleep(c.delay_transition)
        if not self.running:
            return

        # ポイント均等配分
        self.log("  [7] ポイント均等配分")
        self._distribute_points(bonus if bonus > 0 else 30)
        if not self.running:
            return

        # Enter → 決定
        # 全ポイント配分後、カーソルが自動で「決定」に移動するので
        # Enterで確定する
        self.log("  [8] Enter → 決定")
        time.sleep(2.0)
        self._key("return")
        time.sleep(1.0)

        # 確認画面への遷移を十分に待つ
        time.sleep(1.0)
        if not self.running:
            return

        # N → 使わない
        # 確認画面が表示されるまで待ってから送信
        self.log("  [9] N → 使わない")
        for attempt in range(3):
            if not self.running:
                return
            self._key("n")
            time.sleep(0.5)

        # 訓練場メニューへの遷移を十分に待つ
        time.sleep(1.0)
        if not self.running:
            return

        # M → キャラ作成
        self.log("  [10] M → キャラ作成")
        self._key("m")
        time.sleep(c.delay_transition)

    def _distribute_points(self, bonus_pts: int) -> None:
        """ポイントを全て配分する。

        ゲーム側が各能力値の上限で自動的に止めるため、
        各ステータスに対して十分な回数の右キーを押す方式を取る。
        上限到達後の右キーはゲーム側で無視されるので安全。
        """
        delay = self.config.delay_distribute

        # 余裕を持って多めに配分 (実際のボーナス + 余白)
        total_presses = bonus_pts + 6  # 少し多めに

        # 各ステータスに押す回数 (均等 + 端数は先頭から)
        per_stat = total_presses // self._STAT_COUNT
        extra = total_presses % self._STAT_COUNT
        allocated = [per_stat + (1 if i < extra else 0)
                     for i in range(self._STAT_COUNT)]

        # キー操作: 上キーで先頭へ移動
        for _ in range(self._STAT_COUNT + 1):
            self._key("up", delay)

        # 各ステータスに右キーを押して配分
        for i in range(self._STAT_COUNT):
            for _ in range(allocated[i]):
                if not self.running:
                    return
                self._key("right", delay)
            if i < self._STAT_COUNT - 1:
                self._key("down", delay)

        self.log(f"  配分: {'+'.join(map(str, allocated))} "
                 f"= {sum(allocated)} (ボーナス={bonus_pts})")


# ===========================================================================
# 領域選択オーバーレイ
# ===========================================================================
class RegionSelector:
    """半透明オーバーレイでドラッグ選択する。"""

    def __init__(self, callback, label="対象領域をドラッグで囲んでください"):
        self.callback = callback
        self.label = label

    def select(self) -> None:
        self._win = tk.Toplevel()
        self._win.attributes("-fullscreen", True)
        self._win.attributes("-alpha", 0.3)
        self._win.attributes("-topmost", True)
        self._win.configure(bg="blue")

        self._canvas = tk.Canvas(
            self._win, cursor="crosshair", bg="blue", highlightthickness=0)
        self._canvas.pack(fill=tk.BOTH, expand=True)
        self._canvas.create_text(
            self._win.winfo_screenwidth() // 2, 50,
            text=f"{self.label}\n(ESC でキャンセル)",
            fill="white", font=("Segoe UI", 16, "bold"))

        self._rect = None
        self._sx = self._sy = 0

        self._canvas.bind("<ButtonPress-1>", self._on_press)
        self._canvas.bind("<B1-Motion>", self._on_drag)
        self._canvas.bind("<ButtonRelease-1>", self._on_release)
        self._win.bind("<Escape>", lambda e: self._win.destroy())

    def _on_press(self, e):
        self._sx, self._sy = e.x_root, e.y_root

    def _on_drag(self, e):
        if self._rect:
            self._canvas.delete(self._rect)
        self._rect = self._canvas.create_rectangle(
            min(self._sx, e.x_root), min(self._sy, e.y_root),
            max(self._sx, e.x_root), max(self._sy, e.y_root),
            outline="red", width=3, fill="red", stipple="gray25")

    def _on_release(self, e):
        x = min(self._sx, e.x_root)
        y = min(self._sy, e.y_root)
        w = abs(e.x_root - self._sx)
        h = abs(e.y_root - self._sy)
        self._win.destroy()
        if w > 5 and h > 5:
            self.callback(x, y, w, h)


# ===========================================================================
# GUI
# ===========================================================================
class App:
    """メインアプリケーション。"""

    def __init__(self):
        self.config = Config.load()
        self.ocr = OCREngine(self.config) if not MISSING_LIBS else None
        self.selector: Optional[AutoSelector] = None
        self._build_ui()

    # --- UI 構築 ------------------------------------------------------------

    def _build_ui(self) -> None:
        self.root = tk.Tk()
        self.root.title(f"Wizardry 五つの試練 - ボーナスポイント厳選ツール"
                        f" v{__version__}")
        self.root.geometry("780x940")
        self.root.resizable(True, True)

        # テーマカラー
        BG   = "#111122"
        CARD = "#1a1a3e"
        GOLD = "#e0c97f"
        GREEN = "#4ecca3"
        DIM  = "#666688"
        RED  = "#e74c3c"

        self.root.configure(bg=BG)
        s = ttk.Style()
        s.theme_use("clam")
        s.configure("Main.TFrame", background=BG)
        s.configure("Card.TFrame", background=CARD)
        s.configure("Card.TLabelframe", background=CARD, foreground=GOLD,
                    font=("Segoe UI", 10, "bold"))
        s.configure("Card.TLabelframe.Label", background=CARD, foreground=GOLD)
        s.configure("Title.TLabel", background=BG, foreground=GOLD,
                    font=("Segoe UI", 15, "bold"))
        s.configure("Sub.TLabel", background=BG, foreground=DIM,
                    font=("Segoe UI", 9))
        s.configure("TLabel", background=CARD, foreground="#c8c8d8",
                    font=("Segoe UI", 9))
        s.configure("Dim.TLabel", background=CARD, foreground=DIM,
                    font=("Segoe UI", 8))
        s.configure("Info.TLabel", background=CARD, foreground=GREEN,
                    font=("Segoe UI", 9))
        s.configure("Status.TLabel", background="#0d1b3e", foreground=GREEN,
                    font=("Consolas", 11, "bold"), padding=8)

        main = ttk.Frame(self.root, style="Main.TFrame")
        main.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        ttk.Label(main, text="⚔  Wizardry 五つの試練  ⚔",
                  style="Title.TLabel").pack(pady=(0, 2))
        ttk.Label(main, text="ボーナスポイント自動厳選ツール"
                  f" v{__version__}", style="Sub.TLabel").pack(pady=(0, 8))

        if MISSING_LIBS:
            wf = ttk.LabelFrame(main, text="⚠ ライブラリ不足",
                                style="Card.TLabelframe")
            wf.pack(fill=tk.X, pady=5)
            ttk.Label(wf, text=f"pip install {' '.join(MISSING_LIBS)}",
                      foreground=RED).pack(padx=10, pady=10)

        nb = ttk.Notebook(main)
        nb.pack(fill=tk.X, pady=5)

        self._build_tab_conditions(nb)
        self._build_tab_ocr(nb)
        self._build_tab_settings(nb)

        # ステータスバー
        self.v_status = tk.StringVar(
            value="待機中 — ゲームで名前入力後に開始")
        ttk.Label(main, textvariable=self.v_status, style="Status.TLabel",
                  anchor=tk.CENTER).pack(fill=tk.X, pady=8)

        # 操作ボタン
        bf = ttk.Frame(main, style="Main.TFrame")
        bf.pack(fill=tk.X, pady=5)
        self.btn_start = tk.Button(
            bf, text="▶  厳選開始", font=("Segoe UI", 12, "bold"),
            bg=GREEN, fg="#111122", activebackground="#3dbb92",
            relief=tk.FLAT, padx=20, pady=8, command=self._toggle)
        self.btn_start.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=5)
        tk.Button(bf, text="💾 保存", font=("Segoe UI", 9),
                  bg=CARD, fg="#c8c8d8", relief=tk.FLAT, padx=10, pady=5,
                  command=self._save).pack(side=tk.LEFT, padx=5)

        # ログ
        lf = ttk.LabelFrame(main, text="ログ", style="Card.TLabelframe")
        lf.pack(fill=tk.BOTH, expand=True, pady=5)
        self.log_text = tk.Text(
            lf, height=12, wrap=tk.WORD, bg="#08081a", fg=GREEN,
            font=("Consolas", 9), insertbackground=GREEN,
            state=tk.DISABLED, relief=tk.FLAT, padx=8, pady=8)
        sb = ttk.Scrollbar(lf, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(fill=tk.BOTH, expand=True)

        # 初期ログ
        self._log(f"Wizardry 五つの試練 ボーナスポイント厳選ツール"
                  f" v{__version__}")
        self._log("=" * 55)
        if MISSING_LIBS:
            self._log(f"⚠ 不足: {', '.join(MISSING_LIBS)}")
        else:
            self._log("✓ 準備完了")
        self._log("")
        self._log("使い方:")
        self._log("  1. ゲームで名前入力 (決定は押さない)")
        self._log("  2. 「詳細設定」→「🔍 検索」でゲームウィンドウを確認")
        self._log("  3. 「⌨ キーテスト」でキーが届くか確認")
        self._log("  4. 「読み取り領域」→ ボーナスポイントの数字を囲む")
        self._log("  5. 「テスト読み取り」で確認")
        self._log("  6. 「厳選開始」(または F9)")
        self._log("")

        # ホットキー登録
        if "keyboard" not in MISSING_LIBS:
            try:
                keyboard.add_hotkey(self.config.hotkey, self._toggle)
                self._log(f"ホットキー {self.config.hotkey} 登録済み")
            except Exception:
                self._log("⚠ ホットキー登録失敗 (管理者権限が必要かも)")

        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _build_tab_conditions(self, nb: ttk.Notebook) -> None:
        """「厳選条件」タブ。"""
        tab = ttk.Frame(nb, style="Card.TFrame")
        nb.add(tab, text="  厳選条件  ")

        # 目標ボーナス
        row = ttk.Frame(tab, style="Card.TFrame")
        row.pack(fill=tk.X, padx=12, pady=8)
        ttk.Label(row, text="目標ボーナス (以上):").pack(side=tk.LEFT)
        self.v_bonus = tk.IntVar(value=self.config.min_bonus)
        ttk.Spinbox(row, from_=1, to=99, width=5,
                    textvariable=self.v_bonus).pack(side=tk.LEFT, padx=10)

        # 目標職業
        row = ttk.Frame(tab, style="Card.TFrame")
        row.pack(fill=tk.X, padx=12, pady=4)
        ttk.Label(row, text="目標職業:").pack(side=tk.LEFT)
        self.v_job = tk.StringVar(value=self.config.target_job)
        ttk.Combobox(row, textvariable=self.v_job, values=ALL_JOBS,
                     width=12, state="readonly").pack(side=tk.LEFT, padx=10)

        # 種族
        row = ttk.Frame(tab, style="Card.TFrame")
        row.pack(fill=tk.X, padx=12, pady=6)
        ttk.Label(row, text="種族:").pack(side=tk.LEFT)
        self.v_race = tk.IntVar(value=self.config.race)
        for v, n in RACE_NAMES.items():
            ttk.Radiobutton(row, text=f"{v}:{n}", variable=self.v_race,
                            value=v).pack(side=tk.LEFT, padx=3)

        # 性別 / 性格
        row = ttk.Frame(tab, style="Card.TFrame")
        row.pack(fill=tk.X, padx=12, pady=4)
        ttk.Label(row, text="性別:").pack(side=tk.LEFT)
        self.v_gender = tk.IntVar(value=self.config.gender)
        for v, n in GENDER_NAMES.items():
            ttk.Radiobutton(row, text=f"{v}:{n}", variable=self.v_gender,
                            value=v).pack(side=tk.LEFT, padx=3)
        ttk.Label(row, text="   性格:").pack(side=tk.LEFT)
        self.v_align = tk.IntVar(value=self.config.alignment)
        for v, n in ALIGNMENT_NAMES.items():
            ttk.Radiobutton(row, text=f"{v}:{n}", variable=self.v_align,
                            value=v).pack(side=tk.LEFT, padx=3)

        # 就職可能プレビュー
        self.lbl_jobs_info = ttk.Label(
            tab, text="", style="Info.TLabel", wraplength=700)
        self.lbl_jobs_info.pack(padx=12, pady=6, anchor=tk.W)
        self._update_jobs_info()

        for var in (self.v_bonus, self.v_race, self.v_gender, self.v_align):
            var.trace_add("write", lambda *_: self._update_jobs_info())
        self.v_job.trace_add("write", lambda *_: self._update_jobs_info())

    def _build_tab_ocr(self, nb: ttk.Notebook) -> None:
        """「読み取り領域」タブ。"""
        tab = ttk.Frame(nb, style="Card.TFrame")
        nb.add(tab, text="  読み取り領域  ")

        ttk.Label(tab, style="Dim.TLabel", wraplength=700,
                  text="ボーナスポイントの数字部分だけを囲んでください。\n"
                       "職業リストの読み取りは不要です (計算で自動判定)。"
                  ).pack(padx=12, pady=8)

        lf = ttk.LabelFrame(tab, text="ボーナスポイント数値の領域",
                             style="Card.TLabelframe")
        lf.pack(fill=tk.X, padx=12, pady=4)
        row = ttk.Frame(lf, style="Card.TFrame")
        row.pack(fill=tk.X, padx=8, pady=6)

        self.v_x = tk.IntVar(value=self.config.ocr_x)
        self.v_y = tk.IntVar(value=self.config.ocr_y)
        self.v_w = tk.IntVar(value=self.config.ocr_w)
        self.v_h = tk.IntVar(value=self.config.ocr_h)
        for lbl, var in [("X:", self.v_x), ("Y:", self.v_y),
                         ("幅:", self.v_w), ("高:", self.v_h)]:
            ttk.Label(row, text=lbl).pack(side=tk.LEFT, padx=(6, 0))
            ttk.Spinbox(row, from_=0, to=9999, width=6,
                        textvariable=var).pack(side=tk.LEFT, padx=2)

        ttk.Button(row, text="📐 画面から選択",
                   command=self._select_region).pack(side=tk.LEFT, padx=10)

        row = ttk.Frame(tab, style="Card.TFrame")
        row.pack(fill=tk.X, padx=12, pady=8)
        ttk.Button(row, text="🔍 テスト読み取り",
                   command=self._test_ocr).pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="👁 プレビュー",
                   command=self._preview).pack(side=tk.LEFT, padx=4)
        self.lbl_test = ttk.Label(row, text="", foreground="#4ecca3")
        self.lbl_test.pack(side=tk.LEFT, padx=10)

    def _build_tab_settings(self, nb: ttk.Notebook) -> None:
        """「詳細設定」タブ。"""
        tab = ttk.Frame(nb, style="Card.TFrame")
        nb.add(tab, text="  詳細設定  ")

        # キー送信方式
        lf = ttk.LabelFrame(tab, text="キー送信方式",
                             style="Card.TLabelframe")
        lf.pack(fill=tk.X, padx=12, pady=6)
        row = ttk.Frame(lf, style="Card.TFrame")
        row.pack(fill=tk.X, padx=8, pady=6)
        self.v_keymethod = tk.StringVar(value=self.config.key_method)
        for method in KEY_METHODS:
            ttk.Radiobutton(row, text=method, variable=self.v_keymethod,
                            value=method).pack(side=tk.LEFT, padx=6)
        ttk.Button(row, text="⌨ キーテスト",
                   command=self._test_keys).pack(side=tk.RIGHT, padx=6)

        # ウィンドウ設定
        lf = ttk.LabelFrame(tab, text="ウィンドウ設定",
                             style="Card.TLabelframe")
        lf.pack(fill=tk.X, padx=12, pady=4)
        row = ttk.Frame(lf, style="Card.TFrame")
        row.pack(fill=tk.X, padx=8, pady=4)
        ttk.Label(row, text="タイトル (部分一致):").pack(side=tk.LEFT)
        self.v_wintitle = tk.StringVar(value=self.config.window_title)
        ttk.Entry(row, textvariable=self.v_wintitle,
                  width=20).pack(side=tk.LEFT, padx=5)
        ttk.Button(row, text="🔍 検索",
                   command=self._find_windows).pack(side=tk.LEFT, padx=5)

        row = ttk.Frame(lf, style="Card.TFrame")
        row.pack(fill=tk.X, padx=8, pady=4)
        ttk.Label(row, text="フォーカス用クリック座標 (0=無効):").pack(
            side=tk.LEFT)
        self.v_click_x = tk.IntVar(value=self.config.click_x)
        self.v_click_y = tk.IntVar(value=self.config.click_y)
        for lbl, var in [("X:", self.v_click_x), ("Y:", self.v_click_y)]:
            ttk.Label(row, text=lbl).pack(side=tk.LEFT, padx=(6, 0))
            ttk.Spinbox(row, from_=0, to=9999, width=6,
                        textvariable=var).pack(side=tk.LEFT, padx=2)
        ttk.Button(row, text="📐 選択",
                   command=self._select_click_pos).pack(side=tk.LEFT, padx=5)

        # OCR 設定
        row = ttk.Frame(tab, style="Card.TFrame")
        row.pack(fill=tk.X, padx=12, pady=6)
        ttk.Label(row, text="OCR 拡大率:").pack(side=tk.LEFT)
        self.v_scale = tk.DoubleVar(value=self.config.ocr_scale)
        ttk.Spinbox(row, from_=2, to=8, increment=0.5, width=5,
                    textvariable=self.v_scale).pack(side=tk.LEFT, padx=5)
        self.v_clahe = tk.BooleanVar(value=self.config.ocr_use_clahe)
        ttk.Checkbutton(row, text="CLAHE (コントラスト強化)",
                        variable=self.v_clahe).pack(side=tk.LEFT, padx=10)

        # Tesseract パス
        row = ttk.Frame(tab, style="Card.TFrame")
        row.pack(fill=tk.X, padx=12, pady=4)
        ttk.Label(row, text="Tesseract:").pack(side=tk.LEFT)
        self.v_tess = tk.StringVar(value=self.config.tesseract_path)
        ttk.Entry(row, textvariable=self.v_tess,
                  width=42).pack(side=tk.LEFT, padx=5)
        ttk.Button(row, text="参照", command=lambda: self.v_tess.set(
            filedialog.askopenfilename(filetypes=[("exe", "*.exe")])
            or self.v_tess.get()
        )).pack(side=tk.LEFT)

        # タイミング
        self.timing_vars = {}
        for label, attr in [("キー入力間隔:", "delay_key"),
                            ("画面遷移待ち:", "delay_transition"),
                            ("OCR 前待機:", "delay_ocr"),
                            ("配分キー間隔:", "delay_distribute")]:
            row = ttk.Frame(tab, style="Card.TFrame")
            row.pack(fill=tk.X, padx=12, pady=2)
            ttk.Label(row, text=label).pack(side=tk.LEFT)
            v = tk.DoubleVar(value=getattr(self.config, attr))
            self.timing_vars[attr] = v
            ttk.Spinbox(row, from_=0.01, to=5.0, increment=0.05, width=8,
                        textvariable=v).pack(side=tk.LEFT, padx=10)
            ttk.Label(row, text="秒", style="Dim.TLabel").pack(side=tk.LEFT)

        # ホットキー
        row = ttk.Frame(tab, style="Card.TFrame")
        row.pack(fill=tk.X, padx=12, pady=6)
        ttk.Label(row, text="開始/停止ホットキー:").pack(side=tk.LEFT)
        self.v_hotkey = tk.StringVar(value=self.config.hotkey)
        ttk.Entry(row, textvariable=self.v_hotkey,
                  width=8).pack(side=tk.LEFT, padx=10)

    # --- イベントハンドラ ----------------------------------------------------

    def _update_jobs_info(self) -> None:
        try:
            race = self.v_race.get()
            gender = self.v_gender.get()
            align = self.v_align.get()
            bonus = self.v_bonus.get()
            target = self.v_job.get()

            jobs = get_available_jobs(race, gender, align, bonus)
            idx = get_job_index(race, gender, align, bonus, target)

            base = BASE_STATS.get(race, {}).get(gender, (8, 8, 5, 8, 8, 9))
            reqs = JOB_REQUIREMENTS.get(target, (0, 0, 0, 0, 0, 0))
            min_needed = sum(max(0, reqs[i] - base[i]) for i in range(6))

            info = f"ボーナス{bonus}で就ける職業: {', '.join(jobs)}"
            if idx:
                info += f"\n→ {target}はリストの{idx}番目 (自動選択可能)"
            else:
                info += f"\n→ {target}に就くにはボーナス{min_needed}以上が必要"
                ar = JOB_ALIGNMENT.get(target)
                if ar and align not in ar:
                    info += " (※ 性格制限あり！)"
            self.lbl_jobs_info.configure(text=info)
        except Exception:
            pass

    def _select_region(self) -> None:
        self.root.iconify()
        time.sleep(0.3)

        def on_done(x, y, w, h):
            self.v_x.set(x)
            self.v_y.set(y)
            self.v_w.set(w)
            self.v_h.set(h)
            self.root.deiconify()
            self._log(f"✓ 領域設定: ({x},{y}) {w}x{h}")

        RegionSelector(on_done,
                       "ボーナスポイントの数字をドラッグで囲んでください"
                       ).select()

    def _select_click_pos(self) -> None:
        self.root.iconify()
        time.sleep(0.3)

        def on_done(x, y, w, h):
            self.v_click_x.set(x + w // 2)
            self.v_click_y.set(y + h // 2)
            self.root.deiconify()
            self._log(f"✓ フォーカス用クリック座標: "
                      f"({x + w // 2},{y + h // 2})")

        RegionSelector(on_done,
                       "ゲーム画面上の任意の場所をクリックで指定").select()

    def _find_windows(self) -> None:
        if "pywin32" in MISSING_LIBS:
            self._log("⚠ pywin32 が必要です")
            return
        title = self.v_wintitle.get()
        windows = WindowManager.find_windows(title)
        if windows:
            self._log(f"✓ 「{title}」で {len(windows)} 件見つかりました:")
            for hwnd, wt in windows:
                self._log(f'  ・"{wt}" (hwnd={hwnd})')
        else:
            self._log(f"⚠ 「{title}」に一致するウィンドウがありません")
            for t in WindowManager.list_all_windows()[:20]:
                self._log(f"    ・{t}")

    def _test_keys(self) -> None:
        method = self.v_keymethod.get()
        self._log(f"⌨ キーテスト ({method})")
        self._log("  5秒後に Enter キーを送信します")
        self._log("  → ゲームの名前入力画面を前面にしてください")

        def _do():
            KEY_METHODS.get(method, _send_key_keyboard)("return", 0.1)
            self._log("  ✓ 送信完了 — ゲーム側で反応を確認してください")

        self.root.after(5000, _do)

    def _test_ocr(self) -> None:
        if not self.ocr:
            return
        self._apply_config()
        self.ocr.update(self.config)
        self._log("テスト: 2秒後に読み取り — ゲーム画面を前面にしてください")
        self.lbl_test.configure(text="2秒後に読み取り...",
                                foreground="#e0c97f")
        self.root.iconify()

        def _do():
            val = self.ocr.read_bonus(debug_log=self._log)
            self.root.deiconify()
            if val is not None:
                self.lbl_test.configure(text=f"✓ ボーナス: {val}",
                                        foreground="#4ecca3")
                self._log(f"テスト: ボーナス = {val}")
            else:
                self.lbl_test.configure(text="✗ 読み取り失敗",
                                        foreground="#e74c3c")
                self._log("テスト: 失敗 — 領域を確認してください")

        self.root.after(2000, _do)

    def _preview(self) -> None:
        if not self.ocr:
            return
        self._apply_config()
        self.ocr.update(self.config)
        self._log("プレビュー: 2秒後にキャプチャ — ゲーム画面を前面に")
        self.root.iconify()

        def _do():
            orig, proc = self.ocr.preview(
                self.config.ocr_x, self.config.ocr_y,
                self.config.ocr_w, self.config.ocr_h)
            self.root.deiconify()
            if orig is None:
                self._log("プレビュー: キャプチャ失敗")
                return
            win = tk.Toplevel(self.root)
            win.title("プレビュー")
            win.attributes("-topmost", True)
            sc = max(1, 400 // max(orig.width, 1))
            for label, img in [("キャプチャ画像:", orig),
                               ("CLAHE+OTSU 処理後:", proc)]:
                ttk.Label(win, text=label).pack(padx=8, pady=2)
                disp = img.resize(
                    (max(img.width * sc, 200), max(img.height * sc, 30)),
                    Image.NEAREST)
                tk_img = ImageTk.PhotoImage(disp)
                c = tk.Canvas(win, width=tk_img.width(),
                              height=tk_img.height())
                c.create_image(0, 0, anchor=tk.NW, image=tk_img)
                c.pack(padx=8, pady=4)
                c._img = tk_img  # prevent GC

        self.root.after(2000, _do)

    def _toggle(self) -> None:
        if MISSING_LIBS:
            messagebox.showwarning("エラー",
                                   f"不足: {', '.join(MISSING_LIBS)}")
            return
        if self.selector and self.selector.running:
            self.selector.stop()
            self.btn_start.configure(text="▶  厳選開始",
                                     bg="#4ecca3", fg="#111122")
            self.v_status.set("停止")
        else:
            self._apply_config()
            self.ocr.update(self.config)
            self.selector = AutoSelector(self.config, self.ocr, self._log)
            self.btn_start.configure(text="■  厳選停止",
                                     bg="#e74c3c", fg="white")
            self.v_status.set(
                f"厳選中... {self.config.target_job}"
                f" / ボーナス{self.config.min_bonus}以上")
            self.selector.start()
            self._poll_status()

    def _poll_status(self) -> None:
        if self.selector and not self.selector.running:
            self.btn_start.configure(text="▶  厳選開始",
                                     bg="#4ecca3", fg="#111122")
            if self.selector.max_bonus >= self.config.min_bonus:
                self.v_status.set(
                    f"★ 達成! ボーナス{self.selector.max_bonus}"
                    f" ({self.selector.rolls}回)")
            else:
                self.v_status.set("停止")
            return
        self.root.after(500, self._poll_status)

    # --- 設定の読み書き ------------------------------------------------------

    def _apply_config(self) -> None:
        c = self.config
        c.min_bonus = self.v_bonus.get()
        c.target_job = self.v_job.get()
        c.race = self.v_race.get()
        c.gender = self.v_gender.get()
        c.alignment = self.v_align.get()
        c.ocr_x = self.v_x.get()
        c.ocr_y = self.v_y.get()
        c.ocr_w = self.v_w.get()
        c.ocr_h = self.v_h.get()
        c.ocr_scale = self.v_scale.get()
        c.ocr_use_clahe = self.v_clahe.get()
        c.tesseract_path = self.v_tess.get()
        c.hotkey = self.v_hotkey.get()
        c.window_title = self.v_wintitle.get()
        c.key_method = self.v_keymethod.get()
        c.click_x = self.v_click_x.get()
        c.click_y = self.v_click_y.get()
        for attr, v in self.timing_vars.items():
            setattr(c, attr, v.get())

    def _save(self) -> None:
        self._apply_config()
        self.config.save()
        self._log("✓ 設定を保存しました")

    # --- ログ ---------------------------------------------------------------

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}\n"

        def _do():
            self.log_text.configure(state=tk.NORMAL)
            self.log_text.insert(tk.END, line)
            n = int(self.log_text.index("end-1c").split(".")[0])
            if n > 500:
                self.log_text.delete("1.0", f"{n - 400}.0")
            self.log_text.see(tk.END)
            self.log_text.configure(state=tk.DISABLED)

        self.root.after(0, _do)

    # --- 終了 ---------------------------------------------------------------

    def _close(self) -> None:
        if self.selector:
            self.selector.stop()
        if "keyboard" not in MISSING_LIBS:
            try:
                keyboard.unhook_all()
            except Exception:
                pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


# ===========================================================================
# エントリーポイント
# ===========================================================================
if __name__ == "__main__":
    App().run()
