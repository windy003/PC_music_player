import sys
import os

# 必须在导入 PyQt5.QtMultimedia 之前设置：
# Windows 下 Qt 默认使用 DirectShow 后端，无法解码 m4a/AAC；
# 改用 Windows Media Foundation 后端后可正常播放 m4a。
os.environ.setdefault('QT_MULTIMEDIA_PREFERRED_PLUGINS', 'windowsmediafoundation')

import random
import threading
import time
import multiprocessing
import queue

# 尝试导入Windows API用于全局快捷键
try:
    import win32api
    import win32con
    import win32gui
    import ctypes
    from ctypes import wintypes
    GLOBAL_HOTKEY_AVAILABLE = True
except ImportError:
    GLOBAL_HOTKEY_AVAILABLE = False
    print("警告: 无法导入win32api，全局快捷键功能将不可用")

from PyQt5.QtWidgets import (QApplication, QMainWindow, QVBoxLayout, QHBoxLayout,
                             QWidget, QPushButton, QLabel, QSlider, QListWidget,
                             QFileDialog, QMessageBox, QSystemTrayIcon, QMenu,
                             QAction, QComboBox, QSplitter, QListWidgetItem, QShortcut,
                             QLineEdit, QInputDialog, QDialog, QFormLayout, QKeySequenceEdit,
                             QDialogButtonBox, QGroupBox, QFrame, QProgressBar)
from PyQt5.QtCore import (Qt, QTimer, QUrl, pyqtSignal, QSettings, QEvent,
                          QPropertyAnimation)
from PyQt5.QtGui import QIcon, QPixmap, QFont, QKeySequence, QCursor
from PyQt5.QtMultimedia import QMediaPlayer, QMediaContent, QMediaPlaylist
import json
import mutagen
from mutagen.mp3 import MP3
from mutagen.id3 import ID3NoHeaderError


# 自定义事件类
class ShowWindowEvent(QEvent):
    def __init__(self):
        super().__init__(QEvent.User + 1)


class TogglePlayEvent(QEvent):
    def __init__(self):
        super().__init__(QEvent.User + 2)


class PreviousSongEvent(QEvent):
    def __init__(self):
        super().__init__(QEvent.User + 3)


class NextSongEvent(QEvent):
    def __init__(self):
        super().__init__(QEvent.User + 4)


# 全局快捷键进程类
class GlobalHotkeyProcess:
    """独立进程的全局快捷键管理器"""
    
    def __init__(self):
        self.process = None
        self.command_queue = None
        self.event_queue = None
        self.is_running = False
        
        # 默认快捷键设置（使用 Ctrl+Alt+Shift 组合，避免冲突）
        self.hotkeys = {
            'show_window': 'Ctrl+Alt+Shift+M',
            'toggle_play': 'Ctrl+Alt+Shift+P',
            'previous_song': 'Ctrl+Alt+Shift+Left',
            'next_song': 'Ctrl+Alt+Shift+Right',
            'volume_up': 'Ctrl+Alt+Shift+Up',
            'volume_down': 'Ctrl+Alt+Shift+Down',
            'add_to_collection': 'Ctrl+Alt+Shift+F'
        }
    
    def start(self, hotkeys=None):
        """启动全局快捷键进程"""
        if not GLOBAL_HOTKEY_AVAILABLE:
            return False

        if self.is_running:
            return True

        if hotkeys:
            self.hotkeys.update(hotkeys)

        try:
            self.command_queue = multiprocessing.Queue()
            self.event_queue = multiprocessing.Queue()

            self.process = multiprocessing.Process(
                target=self._hotkey_process_main,
                args=(self.hotkeys, self.command_queue, self.event_queue),
                daemon=True
            )
            self.process.start()
            self.is_running = True
            return True

        except Exception:
            return False
    
    def stop(self):
        """停止全局快捷键进程"""
        if not self.is_running:
            return

        try:
            if self.command_queue:
                self.command_queue.put(('stop',))

            if self.process and self.process.is_alive():
                self.process.join(timeout=2.0)
                if self.process.is_alive():
                    self.process.terminate()
                    self.process.join()

            self.is_running = False
        except Exception:
            pass
    
    def update_hotkeys(self, hotkeys):
        """更新快捷键设置"""
        self.hotkeys.update(hotkeys)
        if self.is_running and self.command_queue:
            try:
                self.command_queue.put(('update_hotkeys', hotkeys))
            except:
                pass

    def pause(self):
        """暂停全局热键（设置/录制快捷键期间调用）"""
        if self.is_running and self.command_queue:
            try:
                self.command_queue.put(('pause',))
            except:
                pass

    def resume(self):
        """恢复全局热键注册"""
        if self.is_running and self.command_queue:
            try:
                self.command_queue.put(('resume',))
            except:
                pass
    
    def get_events(self):
        """获取快捷键事件"""
        events = []
        if self.event_queue:
            try:
                while True:
                    event = self.event_queue.get_nowait()
                    events.append(event)
            except:
                pass
        return events
    
    @staticmethod
    def _hotkey_process_main(hotkeys, command_queue, event_queue):
        """全局快捷键进程主函数"""
        if not GLOBAL_HOTKEY_AVAILABLE:
            return

        # 创建消息窗口用于接收热键消息
        message_hwnd = None
        try:
            # 定义窗口类
            wc = win32gui.WNDCLASS()
            wc.lpfnWndProc = lambda hwnd, msg, wp, lp: win32gui.DefWindowProc(hwnd, msg, wp, lp)
            wc.lpszClassName = "HotkeyMessageWindow"
            wc.hInstance = win32api.GetModuleHandle(None)

            # 注册窗口类
            class_atom = win32gui.RegisterClass(wc)

            # 创建一个隐藏的真实窗口（而不是消息窗口）
            # 全局热键需要真实窗口，不能使用 HWND_MESSAGE
            message_hwnd = win32gui.CreateWindowEx(
                win32con.WS_EX_TOOLWINDOW,      # dwExStyle (工具窗口，不显示在任务栏)
                class_atom,                     # lpClassName
                "HotkeyWindow",                 # lpWindowName
                win32con.WS_POPUP,              # dwStyle (弹出窗口，无边框)
                -100, -100, 1, 1,              # x, y, width, height (屏幕外的1x1像素)
                None,                           # hWndParent
                0, wc.hInstance, None
            )
            # 确保窗口完全隐藏
            if message_hwnd:
                win32gui.ShowWindow(message_hwnd, 0)
            win32gui.PumpWaitingMessages()

        except Exception:
            pass

        if not message_hwnd:
            return

        registered_hotkeys = []
        running = True
        
        # 命名按键到 Win32 虚拟键码的映射，必须与 HotkeyLineEdit 录入的字符串保持一致
        named_keys = {
            'space':     win32con.VK_SPACE,
            'enter':     win32con.VK_RETURN,
            'return':    win32con.VK_RETURN,
            'left':      win32con.VK_LEFT,
            'right':     win32con.VK_RIGHT,
            'up':        win32con.VK_UP,
            'down':      win32con.VK_DOWN,
            'delete':    win32con.VK_DELETE,
            'del':       win32con.VK_DELETE,
            'backspace': win32con.VK_BACK,
            'tab':       win32con.VK_TAB,
            'escape':    win32con.VK_ESCAPE,
            'esc':       win32con.VK_ESCAPE,
            'home':      win32con.VK_HOME,
            'end':       win32con.VK_END,
            'pgup':      win32con.VK_PRIOR,
            'pageup':    win32con.VK_PRIOR,
            'pgdown':    win32con.VK_NEXT,
            'pagedown':  win32con.VK_NEXT,
            'ins':       win32con.VK_INSERT,
            'insert':    win32con.VK_INSERT,
        }

        def parse_hotkey(hotkey_str):
            """解析快捷键字符串"""
            if not hotkey_str:
                return None

            modifiers = 0
            key = 0

            parts = hotkey_str.split('+')
            for part in parts:
                part = part.strip().lower()
                if part == 'ctrl':
                    modifiers |= win32con.MOD_CONTROL
                elif part == 'alt':
                    modifiers |= win32con.MOD_ALT
                elif part == 'shift':
                    modifiers |= win32con.MOD_SHIFT
                elif part == 'win':
                    modifiers |= win32con.MOD_WIN
                elif len(part) == 1:
                    # A-Z, 0-9
                    key = ord(part.upper())
                elif part in named_keys:
                    key = named_keys[part]
                elif part.startswith('f') and len(part) <= 3:
                    # F1-F12
                    try:
                        f_num = int(part[1:])
                        if 1 <= f_num <= 12:
                            key = win32con.VK_F1 + f_num - 1
                    except:
                        pass

            return (modifiers, key) if key else None
        
        def unregister_all_hotkeys():
            """注销当前已注册的所有热键"""
            nonlocal registered_hotkeys
            for hotkey_id in registered_hotkeys:
                try:
                    user32 = ctypes.windll.user32
                    user32.UnregisterHotKey(None, hotkey_id)  # 使用 NULL
                except:
                    pass
            registered_hotkeys.clear()

        def register_hotkeys():
            """注册热键"""
            nonlocal registered_hotkeys

            # 先注销已注册的热键
            unregister_all_hotkeys()

            # 注册新的热键
            hotkey_ids = {
                'show_window': 1,
                'toggle_play': 2,
                'previous_song': 3,
                'next_song': 4,
                'volume_up': 5,
                'volume_down': 6,
                'add_to_collection': 7
            }

            success_count = 0
            failed_items = []  # [(action, hotkey_str, reason), ...]
            for action, hotkey_str in hotkeys.items():
                hotkey_id = hotkey_ids.get(action)
                if not hotkey_id:
                    continue

                key_code = parse_hotkey(hotkey_str)
                if not key_code:
                    failed_items.append((action, hotkey_str, "无法解析按键"))
                    continue

                try:
                    user32 = ctypes.windll.user32
                    kernel32 = ctypes.windll.kernel32
                    kernel32.SetLastError(0)

                    result = user32.RegisterHotKey(
                        None,
                        hotkey_id,
                        key_code[0],
                        key_code[1]
                    )

                    if result:
                        registered_hotkeys.append(hotkey_id)
                        success_count += 1
                    else:
                        # Windows 错误码 1409 = ERROR_HOTKEY_ALREADY_REGISTERED
                        err = kernel32.GetLastError()
                        if err == 1409:
                            reason = "已被其他程序占用"
                        else:
                            reason = f"注册失败 (错误码 {err})"
                        failed_items.append((action, hotkey_str, reason))
                except Exception as e:
                    failed_items.append((action, hotkey_str, f"异常: {e}"))

            # 通知主进程注册结果（带失败的具体明细）
            if failed_items:
                event_queue.put(('hotkey_failed', failed_items))
            return success_count > 0

        try:
            # 初始注册热键
            register_hotkeys()
            paused = False
            # 主消息循环
            while running:
                try:
                    # 检查命令（非阻塞）
                    try:
                        cmd = command_queue.get_nowait()
                        if cmd[0] == 'stop':
                            running = False
                            break
                        elif cmd[0] == 'update_hotkeys':
                            hotkeys.update(cmd[1])
                            # 暂停期间只记录新值，等 resume 时再统一注册
                            if not paused:
                                register_hotkeys()
                        elif cmd[0] == 'pause':
                            # 设置/录制快捷键时暂停，避免旧热键被触发
                            paused = True
                            unregister_all_hotkeys()
                        elif cmd[0] == 'resume':
                            paused = False
                            register_hotkeys()
                    except:
                        pass

                    # 检查热键消息（非阻塞）
                    try:
                        # 使用 ctypes 直接调用 PeekMessageW
                        # 使用 NULL 窗口句柄获取线程消息队列中的热键消息
                        msg = wintypes.MSG()
                        result = ctypes.windll.user32.PeekMessageW(
                            ctypes.byref(msg),
                            None,  # NULL - 获取线程的所有消息
                            win32con.WM_HOTKEY,
                            win32con.WM_HOTKEY,
                            win32con.PM_REMOVE
                        )

                        if result:
                            # msg.wParam 包含 hotkey_id
                            hotkey_id = msg.wParam
                            if hotkey_id == 1:
                                event_queue.put('show_window')
                            elif hotkey_id == 2:
                                event_queue.put('toggle_play')
                            elif hotkey_id == 3:
                                event_queue.put('previous_song')
                            elif hotkey_id == 4:
                                event_queue.put('next_song')
                            elif hotkey_id == 5:
                                event_queue.put('volume_up')
                            elif hotkey_id == 6:
                                event_queue.put('volume_down')
                            elif hotkey_id == 7:
                                event_queue.put('add_to_collection')
                    except Exception:
                        pass

                    time.sleep(0.01)

                except Exception:
                    break

        except Exception:
            pass
        
        finally:
            # 清理注册的热键
            for hotkey_id in registered_hotkeys:
                try:
                    ctypes.windll.user32.UnregisterHotKey(None, hotkey_id)
                except:
                    pass

            # 销毁消息窗口
            if message_hwnd:
                try:
                    win32gui.DestroyWindow(message_hwnd)
                except:
                    pass

            try:
                win32gui.UnregisterClass("HotkeyMessageWindow", win32api.GetModuleHandle(None))
            except:
                pass


# 自定义按键捕获输入框
class HotkeyLineEdit(QLineEdit):
    """只读输入框，点击本身或右侧“录制”按钮后进入录制状态，
    再按下自定义快捷键组合即可完成录入（Esc 取消）。"""

    # 录制状态变化（True=开始录制，False=结束/取消录制），供录制按钮同步文字
    recording_changed = pyqtSignal(bool)

    IDLE_PLACEHOLDER = "点击“录制”后按下快捷键..."
    RECORDING_PLACEHOLDER = "请按下快捷键... (Esc 取消)"

    def __init__(self, parent=None, allow_no_modifiers=False):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setPlaceholderText(self.IDLE_PLACEHOLDER)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("点击此处或右侧“录制”按钮后，按下想设置的快捷键")
        self.current_keys = []
        # 是否允许无修饰键的快捷键（本地快捷键允许，全局快捷键通常需要修饰键）
        self.allow_no_modifiers = allow_no_modifiers
        self._recording = False
        self._previous_text = ""

    # ---------- 录制状态 ----------
    def is_recording(self):
        return self._recording

    def start_recording(self):
        """进入录制状态，等待用户按下快捷键"""
        if self._recording:
            return
        self._previous_text = self.text()
        self._recording = True
        self.clear()
        self.setPlaceholderText(self.RECORDING_PLACEHOLDER)
        self.setStyleSheet(
            "QLineEdit { border: 2px solid #4a90d9; border-radius: 4px;"
            " background: #eaf4ff; padding: 1px 3px; }"
        )
        self.setFocus(Qt.OtherFocusReason)
        self.recording_changed.emit(True)

    def cancel_recording(self, restore_text=True):
        """退出录制状态，默认恢复录制前的快捷键"""
        if not self._recording:
            return
        self._recording = False
        if restore_text:
            self.setText(self._previous_text)
        self.setPlaceholderText(self.IDLE_PLACEHOLDER)
        self.setStyleSheet("")
        self.recording_changed.emit(False)

    def _finish_recording(self, hotkey_str):
        """录制成功：写入快捷键并退出录制状态"""
        self.cancel_recording(restore_text=False)
        self.setText(hotkey_str)

    # ---------- 事件处理 ----------
    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if event.button() == Qt.LeftButton:
            self.start_recording()

    def focusOutEvent(self, event):
        # 录制过程中失去焦点（例如点了别处）视为取消
        if self._recording:
            self.cancel_recording()
        super().focusOutEvent(event)

    @staticmethod
    def _key_text(key):
        """把 Qt 按键码转换为快捷键字符串中的主键名称"""
        if Qt.Key_A <= key <= Qt.Key_Z:
            return chr(key)
        if Qt.Key_0 <= key <= Qt.Key_9:
            return chr(key)

        special = {
            Qt.Key_Space: "Space",
            Qt.Key_Return: "Enter",
            Qt.Key_Enter: "Enter",
            Qt.Key_Left: "Left",
            Qt.Key_Right: "Right",
            Qt.Key_Up: "Up",
            Qt.Key_Down: "Down",
            Qt.Key_Delete: "Delete",
            Qt.Key_Backspace: "Backspace",
            Qt.Key_Tab: "Tab",
            Qt.Key_Home: "Home",
            Qt.Key_End: "End",
            Qt.Key_PageUp: "PgUp",
            Qt.Key_PageDown: "PgDown",
            Qt.Key_Insert: "Ins",
        }
        if key in special:
            return special[key]
        if Qt.Key_F1 <= key <= Qt.Key_F12:
            return "F" + str(key - Qt.Key_F1 + 1)
        return ""

    @staticmethod
    def _modifier_texts(modifiers):
        """把 Qt 修饰键转为快捷键字符串中的修饰键名称（顺序需与解析逻辑一致）"""
        texts = []
        if modifiers & Qt.ControlModifier:
            texts.append("Ctrl")
        if modifiers & Qt.AltModifier:
            texts.append("Alt")
        if modifiers & Qt.ShiftModifier:
            texts.append("Shift")
        if modifiers & Qt.MetaModifier:
            texts.append("Win")
        return texts

    def keyPressEvent(self, event):
        if not self._recording:
            # 未录制时交给父类，保留 Esc 关闭对话框等默认行为
            super().keyPressEvent(event)
            return

        key = event.key()
        if key == Qt.Key_Escape:
            self.cancel_recording()
            return

        key_text = self._key_text(key)
        if not key_text:
            # 只按下了修饰键等，继续等待主键
            return

        modifiers = self._modifier_texts(event.modifiers())
        if modifiers:
            self._finish_recording("+".join(modifiers + [key_text]))
        elif self.allow_no_modifiers:
            self._finish_recording(key_text)
        else:
            # 全局快捷键必须有修饰键，提示后继续等待
            self.setPlaceholderText("需包含 Ctrl/Alt/Shift/Win，请重新按下")
            self.setStyleSheet(
                "QLineEdit { border: 2px solid #e05252; border-radius: 4px;"
                " background: #fff0f0; padding: 1px 3px; }"
            )

        # 不调用父类的 keyPressEvent，防止按键被默认处理


# 屏幕中下部轻量提示窗（toast）
class ToastWidget(QWidget):
    """无边框、置顶、不抢焦点的 toast 提示。

    全局快捷键在后台生效时用它给出反馈；连续触发（例如连续调音量）时
    复用同一个窗口并自动延长显示时间，不会堆叠出多条通知。
    """

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
        # 不激活窗口、不接收鼠标事件，避免打断用户当前操作
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setWindowOpacity(0.0)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.frame = QFrame()
        self.frame.setObjectName("toastFrame")
        self.frame.setStyleSheet(
            "QFrame#toastFrame { background: rgba(32, 32, 32, 235);"
            " border-radius: 10px; border: 1px solid rgba(90, 90, 90, 160); }"
        )
        outer.addWidget(self.frame)

        frame_layout = QVBoxLayout(self.frame)
        frame_layout.setContentsMargins(18, 12, 18, 12)
        frame_layout.setSpacing(6)

        self.title_label = QLabel()
        self.title_label.setStyleSheet("color: white; font-size: 15px; font-weight: bold;")
        frame_layout.addWidget(self.title_label)

        self.detail_label = QLabel()
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet("color: #cfcfcf; font-size: 12px;")
        self.detail_label.setVisible(False)
        frame_layout.addWidget(self.detail_label)

        self.volume_bar = QProgressBar()
        self.volume_bar.setRange(0, 100)
        self.volume_bar.setTextVisible(False)
        self.volume_bar.setFixedHeight(6)
        self.volume_bar.setStyleSheet(
            "QProgressBar { background: #4a4a4a; border: none; border-radius: 3px; }"
            "QProgressBar::chunk { background: #4a90d9; border-radius: 3px; }"
        )
        self.volume_bar.setVisible(False)
        frame_layout.addWidget(self.volume_bar)

        self.setMinimumWidth(260)
        self.setMaximumWidth(420)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._fade_out)

        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(180)
        self._fade.finished.connect(self._on_fade_finished)
        self._hide_after_fade = False

    def show_message(self, title, detail=None, volume=None, duration=1600):
        """显示提示。volume 不为 None 时额外显示音量进度条。"""
        self._hide_timer.stop()
        self._fade.stop()
        self._hide_after_fade = False

        self.title_label.setText(title)
        if detail:
            self.detail_label.setText(detail)
            self.detail_label.setVisible(True)
        else:
            self.detail_label.setVisible(False)

        if volume is None:
            self.volume_bar.setVisible(False)
        else:
            self.volume_bar.setValue(max(0, min(100, int(volume))))
            self.volume_bar.setVisible(True)

        self.adjustSize()
        self._move_to_center_bottom()
        self.show()
        self.raise_()

        # 淡入；若上一次还没淡出完，直接拉回不透明
        if self.windowOpacity() < 1.0:
            self._fade.setStartValue(self.windowOpacity())
            self._fade.setEndValue(1.0)
            self._fade.start()
        else:
            self.setWindowOpacity(1.0)

        self._hide_timer.start(duration)

    def _move_to_center_bottom(self):
        """放到鼠标所在屏幕的中下部（水平居中，避开任务栏）"""
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        # 水平居中
        x = geo.center().x() - self.width() // 2
        # 垂直方向落在屏幕高度约 80% 的位置（偏下）
        y = geo.top() + int(geo.height() * 0.80)
        y = min(y, geo.bottom() - self.height() - 40)
        self.move(max(geo.left(), x), max(geo.top(), y))

    def _fade_out(self):
        if not self.isVisible():
            return
        self._fade.stop()
        self._hide_after_fade = True
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _on_fade_finished(self):
        if self._hide_after_fade:
            self.hide()
            self._hide_after_fade = False


# 自定义搜索框，支持方向键导航
class SearchLineEdit(QLineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_window = parent
        
    def keyPressEvent(self, event):
        # 如果按下下方向键，聚焦到播放列表
        if event.key() == Qt.Key_Down:
            if self.parent_window and hasattr(self.parent_window, 'playlist_widget'):
                self.parent_window.focus_playlist_from_search()
            return
        
        # 其他按键正常处理
        super().keyPressEvent(event)


# 自定义播放列表，支持回车键播放
class PlaylistWidget(QListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_window = parent
        
    def keyPressEvent(self, event):
        # 如果按下回车键，播放选中的歌曲
        if event.key() == Qt.Key_Return or event.key() == Qt.Key_Enter:
            current_item = self.currentItem()
            if current_item and self.parent_window:
                self.parent_window.play_selected_song(current_item)
            return
        
        # 其他按键正常处理
        super().keyPressEvent(event)


class ShortcutSettingsDialog(QDialog):
    """统一的快捷键设置对话框，包含本地快捷键和全局快捷键两个分页"""

    def __init__(self, local_definitions, current_local_values,
                 global_definitions=None, current_global_values=None, parent=None):
        """
        :param local_definitions: list of (key, label, default, callback_name)
        :param current_local_values: dict {key: hotkey_str}
        :param global_definitions: list of (key, label, default) 或 None
        :param current_global_values: dict {key: hotkey_str} 或 None
        """
        super().__init__(parent)
        self.setWindowTitle("快捷键设置")
        self.setModal(True)

        # 根据屏幕可用大小限制对话框尺寸，避免在高DPI缩放或分辨率较小的
        # 电脑上，对话框超出屏幕导致底部按钮看不到
        screen = self.screen() if hasattr(self, 'screen') and self.screen() else QApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            width = min(520, available.width() - 40)
            height = min(640, available.height() - 80)
        else:
            width, height = 520, 640
        self.resize(width, height)

        if parent:
            self.setWindowIcon(parent.windowIcon())

        self.local_definitions = local_definitions
        self.global_definitions = global_definitions or []
        self.local_edits = {}   # key -> HotkeyLineEdit
        self.global_edits = {}  # key -> HotkeyLineEdit
        self.all_edits = []     # 所有录制输入框，保证同一时间只有一个在录制

        # key -> 显示标签，用于在错误提示里指出具体是哪个动作冲突
        self.local_labels = {key: label for key, label, _, _ in local_definitions}
        self.global_labels = {key: label for key, label, _ in self.global_definitions}

        from PyQt5.QtWidgets import QScrollArea, QTabWidget

        layout = QVBoxLayout()

        tab_widget = QTabWidget()

        # ========== 本地快捷键页 ==========
        local_page = QWidget()
        local_page_layout = QVBoxLayout()
        local_page.setLayout(local_page_layout)

        local_info = QLabel("仅在程序窗口聚焦时生效。")
        local_info.setStyleSheet("color: gray; font-size: 11px; margin-bottom: 4px;")
        local_page_layout.addWidget(local_info)

        local_scroll = QScrollArea()
        local_scroll.setWidgetResizable(True)
        local_form_container = QWidget()
        local_form_layout = QFormLayout()
        local_form_container.setLayout(local_form_layout)

        for key, label, default, _callback in local_definitions:
            row = self._create_hotkey_row(
                key, default, current_local_values, True, self.local_edits
            )
            local_form_layout.addRow(label + ":", row)

        local_scroll.setWidget(local_form_container)
        local_page_layout.addWidget(local_scroll)

        tab_widget.addTab(local_page, "本地快捷键")

        # ========== 全局快捷键页 ==========
        if self.global_definitions:
            global_page = QWidget()
            global_page_layout = QVBoxLayout()
            global_page.setLayout(global_page_layout)

            global_info = QLabel("程序在后台运行时也可使用，建议使用 Ctrl+Alt+Shift 三键组合避免冲突。")
            global_info.setStyleSheet("color: gray; font-size: 11px; margin-bottom: 4px;")
            global_info.setWordWrap(True)
            global_page_layout.addWidget(global_info)

            global_form_layout = QFormLayout()
            for key, label, default in self.global_definitions:
                row = self._create_hotkey_row(
                    key, default, current_global_values or {}, False, self.global_edits
                )
                global_form_layout.addRow(label + ":", row)

            global_page_layout.addLayout(global_form_layout)
            global_page_layout.addStretch()

            tab_widget.addTab(global_page, "全局快捷键")

        layout.addWidget(tab_widget)

        # 帮助说明
        help_label = QLabel(
            "使用方法: 点击“录制”按钮（或直接点击输入框），然后按下想要设置的快捷键；按 Esc 取消录制。\n"
            "本地快捷键支持单键，全局快捷键必须包含 Ctrl/Alt/Shift/Win 等修饰键。\n"
            "录制期间原有快捷键会临时禁用，保存或取消后自动恢复。"
        )
        help_label.setStyleSheet("color: gray; font-size: 10px;")
        help_label.setWordWrap(True)
        layout.addWidget(help_label)

        # 按钮
        button_box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

        self.setLayout(layout)

    def _create_hotkey_row(self, key, default, current_values, allow_no_modifiers, edits_dict):
        """创建“输入框 + 录制按钮”的组合行，返回行控件"""
        edit = HotkeyLineEdit(allow_no_modifiers=allow_no_modifiers)
        edit.setText(current_values.get(key, default))
        edits_dict[key] = edit
        self.all_edits.append(edit)

        record_btn = QPushButton("录制")
        record_btn.setFixedWidth(64)
        record_btn.setToolTip("点击后按下想设置的快捷键组合，按 Esc 取消")
        record_btn.clicked.connect(lambda _checked=False, e=edit: e.start_recording())
        edit.recording_changed.connect(
            lambda active, e=edit, b=record_btn: self._on_recording_changed(e, b, active)
        )

        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.addWidget(edit)
        row_layout.addWidget(record_btn)
        return row

    def _on_recording_changed(self, edit, button, active):
        """同步录制按钮的文字，并确保同一时间只有一个输入框在录制"""
        if active:
            for other in self.all_edits:
                if other is not edit and other.is_recording():
                    other.cancel_recording()
            button.setText("录制中")
            button.setStyleSheet("color: #c0392b; font-weight: bold;")
        else:
            button.setText("录制")
            button.setStyleSheet("")

    def _validate(self, edits, labels, group_name):
        """校验单组（本地或全局）：不能为空，不能重复。
        发现冲突时一次性列出所有冲突的快捷键和对应动作。"""
        values = {key: edit.text().strip() for key, edit in edits.items()}

        # 校验：未设置的项
        empty_keys = [key for key, v in values.items() if not v]
        if empty_keys:
            empty_labels = [labels.get(k, k) for k in empty_keys]
            QMessageBox.warning(
                self, "输入错误",
                f"{group_name}中以下项未设置快捷键：\n  • " + "\n  • ".join(empty_labels)
            )
            return None

        # 统计每个快捷键被哪些动作使用
        by_value = {}
        for key, v in values.items():
            by_value.setdefault(v, []).append(key)

        # 找出所有冲突组（同一快捷键被 ≥2 个动作使用）
        conflicts = [(v, keys) for v, keys in by_value.items() if len(keys) > 1]
        if conflicts:
            lines = [f"{group_name}中存在以下快捷键冲突：\n"]
            for v, keys in conflicts:
                action_labels = "、".join(labels.get(k, k) for k in keys)
                lines.append(f'  • "{v}"  →  {action_labels}')
            lines.append("\n请修改后再保存。")
            QMessageBox.warning(self, "快捷键冲突", "\n".join(lines))
            return None

        return values

    def accept(self):
        # 仍在录制中的输入框先取消，恢复原本的快捷键再进行校验
        for edit in self.all_edits:
            if edit.is_recording():
                edit.cancel_recording()

        local_values = self._validate(self.local_edits, self.local_labels, "本地快捷键")
        if local_values is None:
            return

        global_values = None
        if self.global_edits:
            global_values = self._validate(self.global_edits, self.global_labels, "全局快捷键")
            if global_values is None:
                return

        self.local_values = local_values
        self.global_values = global_values
        super().accept()


# 收藏夹文件命名规则：程序根目录下的 “收藏夹_<名称>.json”
COLLECTION_FILE_PREFIX = "收藏夹_"
COLLECTION_FILE_SUFFIX = ".json"


class CollectionManagerDialog(QDialog):
    """收藏夹管理对话框：列出根目录下的所有收藏夹，可新建、打开、重命名和删除。"""

    def __init__(self, player, parent=None):
        super().__init__(parent or player)
        self.player = player
        self.setWindowTitle("收藏夹")
        self.setModal(True)
        if parent:
            self.setWindowIcon(parent.windowIcon())

        screen = self.screen() if hasattr(self, 'screen') else None
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            width = min(520, available.width() - 40)
            height = min(520, available.height() - 80)
        else:
            width, height = 520, 520
        self.resize(width, height)

        layout = QVBoxLayout(self)

        hint = QLabel("每个收藏夹是程序根目录下的一个 JSON 文件。双击条目可直接打开。")
        hint.setStyleSheet("color: gray; font-size: 11px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.list_widget = QListWidget()
        self.list_widget.itemDoubleClicked.connect(lambda _item: self.open_selected())
        layout.addWidget(self.list_widget)

        button_layout = QHBoxLayout()

        self.new_btn = QPushButton("新建")
        self.new_btn.setToolTip("新建一个空收藏夹，之后可在播放列表中右键歌曲加入")
        self.new_btn.clicked.connect(self.create_new)
        button_layout.addWidget(self.new_btn)

        self.open_btn = QPushButton("打开")
        self.open_btn.setToolTip("把收藏夹里的歌曲载入播放列表")
        self.open_btn.clicked.connect(self.open_selected)
        button_layout.addWidget(self.open_btn)

        self.rename_btn = QPushButton("重命名")
        self.rename_btn.clicked.connect(self.rename_selected)
        button_layout.addWidget(self.rename_btn)

        self.delete_btn = QPushButton("删除")
        self.delete_btn.clicked.connect(self.delete_selected)
        button_layout.addWidget(self.delete_btn)

        button_layout.addStretch()

        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.reject)
        button_layout.addWidget(close_btn)

        layout.addLayout(button_layout)

        self.refresh()

    def refresh(self):
        """重新扫描收藏夹并刷新列表"""
        self.list_widget.clear()
        collections = self.player.list_collections()

        if not collections:
            placeholder = QListWidgetItem("还没有收藏夹，点击“新建”创建一个吧")
            placeholder.setFlags(Qt.NoItemFlags)
            self.list_widget.addItem(placeholder)
            self.open_btn.setEnabled(False)
            self.rename_btn.setEnabled(False)
            self.delete_btn.setEnabled(False)
            return

        self.open_btn.setEnabled(True)
        self.rename_btn.setEnabled(True)
        self.delete_btn.setEnabled(True)

        for display_name, path in collections:
            data = self.player.read_collection(path) or {}
            song_count = len(data.get('songs') or [])
            item = QListWidgetItem(f"{display_name}  ({song_count} 首)")
            item.setData(Qt.UserRole, path)
            item.setToolTip(path)
            self.list_widget.addItem(item)

        self.list_widget.setCurrentRow(0)

    def _selected_path(self):
        item = self.list_widget.currentItem()
        if item is None:
            return None
        return item.data(Qt.UserRole)

    def open_selected(self):
        path = self._selected_path()
        if not path:
            return
        if self.player.open_collection(path):
            self.accept()

    def create_new(self):
        # 新建的收藏夹是空的，歌曲通过播放列表右键菜单手动加入
        if self.player.create_collection_interactive():
            self.refresh()

    def rename_selected(self):
        path = self._selected_path()
        if not path:
            return
        data = self.player.read_collection(path) or {}
        old_name = data.get('name') or os.path.splitext(os.path.basename(path))[0]
        new_name, ok = QInputDialog.getText(
            self, "重命名收藏夹", "新的收藏夹名称:", QLineEdit.Normal, old_name
        )
        if ok and self.player.rename_collection(path, new_name):
            self.refresh()

    def delete_selected(self):
        path = self._selected_path()
        if path and self.player.delete_collection(path):
            self.refresh()


class AddToCollectionDialog(QDialog):
    """把当前播放的歌曲加入收藏夹的选择界面。

    由全局快捷键唤起，所以不依赖主窗口是否可见：主窗口隐藏到托盘时
    也能作为独立顶层窗口弹出。
    """

    def __init__(self, player, song, parent=None):
        super().__init__(parent)
        self.player = player
        self.song = song
        self.setWindowTitle("收藏当前歌曲")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.setWindowIcon(player.windowIcon())

        screen = QApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            width = min(460, available.width() - 40)
            height = min(420, available.height() - 80)
        else:
            width, height = 460, 420
        self.resize(width, height)

        layout = QVBoxLayout(self)

        title = QLabel("将当前歌曲加入收藏夹")
        title.setStyleSheet("font-size: 14px; font-weight: bold;")
        layout.addWidget(title)

        display_name = song.get('display_name') or (
            f"{song.get('title', os.path.basename(song.get('path', '')))}"
            f" - {song.get('artist', '未知艺术家')}"
        )
        song_label = QLabel(display_name)
        song_label.setWordWrap(True)
        song_label.setStyleSheet("color: #4a90d9; padding: 2px 0 6px 0;")
        layout.addWidget(song_label)

        hint = QLabel("选择要加入的收藏夹，双击可直接加入。")
        hint.setStyleSheet("color: gray; font-size: 11px;")
        layout.addWidget(hint)

        self.list_widget = QListWidget()
        self.list_widget.itemDoubleClicked.connect(lambda _item: self.add_selected())
        layout.addWidget(self.list_widget, 1)

        button_layout = QHBoxLayout()

        self.new_btn = QPushButton("新建收藏夹并添加")
        self.new_btn.clicked.connect(self.create_and_add)
        button_layout.addWidget(self.new_btn)

        button_layout.addStretch()

        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        button_layout.addWidget(cancel_btn)

        self.add_btn = QPushButton("加入")
        self.add_btn.setDefault(True)
        self.add_btn.clicked.connect(self.add_selected)
        button_layout.addWidget(self.add_btn)

        layout.addLayout(button_layout)

        self.refresh()

    def refresh(self):
        """刷新收藏夹列表"""
        self.list_widget.clear()
        collections = self.player.list_collections()

        if not collections:
            placeholder = QListWidgetItem("还没有收藏夹，点击“新建收藏夹并添加”创建一个")
            placeholder.setFlags(Qt.NoItemFlags)
            self.list_widget.addItem(placeholder)
            self.add_btn.setEnabled(False)
            return

        self.add_btn.setEnabled(True)
        for display_name, path in collections:
            data = self.player.read_collection(path) or {}
            song_count = len(data.get('songs') or [])
            item = QListWidgetItem(f"{display_name}  ({song_count} 首)")
            item.setData(Qt.UserRole, path)
            item.setToolTip(path)
            self.list_widget.addItem(item)

        self.list_widget.setCurrentRow(0)

    def _selected_path(self):
        item = self.list_widget.currentItem()
        if item is None:
            return None
        return item.data(Qt.UserRole)

    def add_selected(self):
        path = self._selected_path()
        if not path:
            return
        # 重复添加时 add_songs_to_collection 会用 toast 提示“已在收藏夹中”
        self.player.add_songs_to_collection(path, [self.song])
        self.accept()

    def create_and_add(self):
        path = self.player.create_collection_interactive([self.song])
        if path:
            self.accept()

    def showEvent(self, event):
        super().showEvent(event)
        # 全局快捷键在后台触发时，确保对话框出现在最前面
        self.raise_()
        self.activateWindow()


class MusicPlayer(QMainWindow):
    # 播放模式（数值与 mode_combo 的下标一致）
    PLAY_MODE_REPEAT = 0     # 智能单曲循环
    PLAY_MODE_SHUFFLE = 1    # 随机播放

    # 随机播放模式下，当前歌曲之前保留的最大历史记录数（即可以回退的曲数）
    SHUFFLE_HISTORY_LIMIT = 3

    def get_resource_path(self, relative_path):
        """获取资源文件路径，支持PyInstaller打包"""
        try:
            # PyInstaller创建临时文件夹，将路径存储在_MEIPASS中
            base_path = sys._MEIPASS
        except Exception:
            base_path = os.path.abspath(".")
        return os.path.join(base_path, relative_path)
    
    def __init__(self):
        super().__init__()
        self.setWindowTitle("音乐播放器:2025/07/23-02")

        # 设置应用图标
        icon_path = self.get_resource_path("1024x1024.png")
        self.app_icon = QIcon(icon_path)
        self.setWindowIcon(self.app_icon)

        # Windows 特定：设置任务栏图标
        if sys.platform == 'win32':
            try:
                import ctypes
                # 设置应用程序 ID，确保任务栏图标正确显示
                myappid = 'mycompany.musicplayer.version1'
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
            except:
                pass

        # 设置窗口初始大小（用于非最大化状态）
        self.setGeometry(100, 100, 800, 600)

        # 播放状态
        self.is_playing = False
        self.current_position = 0
        self.duration = 0
        self.volume = 70
        self.current_index = -1  # 当前播放的歌曲索引
        self.music_loaded = False  # 标记是否已加载音乐文件
        self._suppress_end_of_media = False  # 切换/停止媒体时忽略 EndOfMedia 信号

        # 初始化播放器
        self.player = QMediaPlayer(self)
        self.player.setVolume(self.volume)
        
        # 播放模式，取值见 PLAY_MODE_* 常量
        self.play_mode = self.PLAY_MODE_REPEAT
        
        # 单曲循环模式下的用户操作标记
        self.user_manual_skip = False
        
        # 歌曲信息列表
        self.song_list = []

        # 当前打开的文件夹路径（用于刷新功能）
        self.current_folder_path = ""

        # 当前查看的收藏夹文件路径（列表变化时同步写回该 JSON 文件）
        self.current_collection_path = ""

        # 播放历史记录（顺序/单曲循环模式下的上一曲功能）
        self.play_history = []
        self.history_index = -1

        # 随机播放历史：按播放顺序记录歌曲路径，游标指向当前歌曲。
        # 游标之前最多保留 SHUFFLE_HISTORY_LIMIT 首（上一曲），
        # 游标之后的记录来自用户回退后仍保留的“下一曲”。
        self.shuffle_history = []
        self.shuffle_cursor = -1
        
        # 初始化设置
        # 设置文件保存到程序所在目录
        if getattr(sys, 'frozen', False):
            app_dir = os.path.dirname(sys.executable)
        else:
            app_dir = os.path.dirname(os.path.abspath(__file__))
        # 程序所在目录：settings.ini 与收藏夹 JSON 文件都放在这里
        self.app_dir = app_dir
        settings_path = os.path.join(app_dir, "settings.ini")
        self.settings = QSettings(settings_path, QSettings.IniFormat)
        self.settings.setIniCodec("UTF-8")
        
        # 全局快捷键进程管理器
        self.global_hotkey_process = None
        self.hotkey_failed_shown = False  # 防止重复弹出对话框
        self._suspend_hotkey_actions = False  # 快捷键设置期间暂停热键动作
        if GLOBAL_HOTKEY_AVAILABLE:
            self.global_hotkey_process = GlobalHotkeyProcess()
            
            # 从设置中加载快捷键（默认使用 Ctrl+Alt+Shift 避免冲突）
            hotkeys = {
                'show_window': self.settings.value("global_show_key", "Ctrl+Alt+Shift+M", type=str),
                'toggle_play': self.settings.value("global_play_key", "Ctrl+Alt+Shift+P", type=str),
                'previous_song': self.settings.value("global_prev_key", "Ctrl+Alt+Shift+Left", type=str),
                'next_song': self.settings.value("global_next_key", "Ctrl+Alt+Shift+Right", type=str),
                'volume_up': self.settings.value("global_volume_up_key", "Ctrl+Alt+Shift+Up", type=str),
                'volume_down': self.settings.value("global_volume_down_key", "Ctrl+Alt+Shift+Down", type=str),
                'add_to_collection': self.settings.value(
                    "global_favorite_key", "Ctrl+Alt+Shift+F", type=str
                )
            }
            self.global_hotkey_process.hotkeys = hotkeys
        
        # 初始化UI
        self.init_ui()
        
        # 初始化系统托盘
        self.init_tray()
        
        # 初始化快捷键
        self.init_shortcuts()
        
        # 连接信号
        self.connect_signals()
        
        # 定时器更新进度 - 减少更新频率以优化蓝牙播放
        self.timer = QTimer()
        self.timer.timeout.connect(self.update_progress)
        self.timer.start(1000)  # 保持1秒更新一次进度条
        
        # 音频状态监控定时器（已禁用，因为会导致播放循环问题）
        # self.audio_monitor_timer = QTimer()
        # self.audio_monitor_timer.timeout.connect(self.monitor_audio_status)
        # self.audio_monitor_timer.start(1000)
        
        # 加载上次的播放列表
        self.load_last_playlist()
        
        # 延迟初始化全局快捷键进程（避免与窗口初始化冲突）
        if self.global_hotkey_process:
            QTimer.singleShot(500, self.start_global_hotkey_process)

        # 设置窗口最大化（在所有初始化完成后）
        self.setWindowState(Qt.WindowMaximized)

    def start_global_hotkey_process(self):
        """延迟启动全局快捷键进程"""
        if not self.global_hotkey_process:
            return

        # 快捷键设置对话框打开期间不要启动热键进程，
        # 否则系统级热键会抢走录制中的按键（稍后重试）
        if self._suspend_hotkey_actions:
            QTimer.singleShot(500, self.start_global_hotkey_process)
            return

        self.global_hotkey_process.start()
        # 启动事件监听定时器（避免重复创建）
        if not hasattr(self, 'hotkey_event_timer'):
            self.hotkey_event_timer = QTimer()
            self.hotkey_event_timer.timeout.connect(self.check_hotkey_events)
            self.hotkey_event_timer.start(50)  # 每50ms检查一次事件

    def event(self, event):
        """处理自定义事件"""
        if event.type() == QEvent.User + 1:  # ShowWindowEvent
            self.show_window()
            return True
        elif event.type() == QEvent.User + 2:  # TogglePlayEvent
            self.toggle_play()
            return True
        elif event.type() == QEvent.User + 3:  # PreviousSongEvent
            self.previous_song()
            return True
        elif event.type() == QEvent.User + 4:  # NextSongEvent
            self.next_song()
            return True
        return super().event(event)
    
    def check_hotkey_events(self):
        """检查全局快捷键事件"""
        if not self.global_hotkey_process:
            return

        try:
            events = self.global_hotkey_process.get_events()
        except Exception as e:
            return

        # 快捷键设置对话框打开期间，事件已被取出并直接丢弃，
        # 避免录制快捷键时触发旧快捷键对应的动作
        if self._suspend_hotkey_actions:
            return

        for event in events:
            # 处理元组事件（如热键注册失败通知）
            if isinstance(event, tuple):
                if event[0] == 'hotkey_failed':
                    # 兼容旧格式（数字）和新格式（明细列表）
                    payload = event[1] if len(event) > 1 else None
                    failed_items = payload if isinstance(payload, list) else None
                    QTimer.singleShot(
                        500,
                        lambda items=failed_items: self.show_hotkey_failed_dialog(items)
                    )
            elif event == 'show_window':
                self.show_window()
            elif event == 'toggle_play':
                self.toggle_play()
                self._toast_playback_state()
            elif event == 'previous_song':
                self.previous_song()
                self.show_toast("上一曲", self._current_song_text())
            elif event == 'next_song':
                self.next_song()
                self.show_toast("下一曲", self._current_song_text())
            elif event == 'volume_up':
                self.global_volume_up()
            elif event == 'volume_down':
                self.global_volume_down()
            elif event == 'add_to_collection':
                self.show_add_to_collection_dialog()

    def show_hotkey_failed_dialog(self, failed_items=None):
        """显示热键注册失败对话框，列出具体被占用的快捷键。
        :param failed_items: list of (action_key, hotkey_str, reason)
        """
        # 防止重复弹出
        if self.hotkey_failed_shown:
            return
        self.hotkey_failed_shown = True

        # 把内部 action key 翻译为中文标签
        label_map = {key: label for key, label, _ in self.GLOBAL_HOTKEY_DEFINITIONS}

        if failed_items:
            lines = ["以下全局快捷键注册失败：\n"]
            for action_key, hotkey_str, reason in failed_items:
                label = label_map.get(action_key, action_key)
                lines.append(f'  • {label}：{hotkey_str}   ({reason})')
            lines.append("\n是否打开快捷键设置来自定义新的快捷键组合？")
            lines.append("\n提示：建议使用 Ctrl+Shift 或 Ctrl+Alt+Shift 组合避免冲突")
            text = "\n".join(lines)
        else:
            text = (
                "部分或全部全局快捷键被其他程序占用。\n\n"
                "是否打开快捷键设置来自定义新的快捷键组合？\n\n"
                "提示：建议使用 Ctrl+Shift 或 Ctrl+Alt+Shift 组合"
            )

        reply = QMessageBox.warning(
            self,
            "全局快捷键注册失败",
            text,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes
        )
        if reply == QMessageBox.Yes:
            self.show_shortcut_settings()

    def init_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        
        # 主布局
        main_layout = QVBoxLayout()
        central_widget.setLayout(main_layout)
        
        # 顶部按钮区域
        top_layout = QHBoxLayout()
        
        # 打开文件按钮
        self.open_file_btn = QPushButton("打开文件 (Alt+O)")
        self.open_file_btn.clicked.connect(self.open_file)
        top_layout.addWidget(self.open_file_btn)
        
        # 打开文件夹按钮
        self.open_folder_btn = QPushButton("打开文件夹 (Alt+F)")
        self.open_folder_btn.clicked.connect(self.open_folder)
        top_layout.addWidget(self.open_folder_btn)

        # 清空播放列表按钮
        self.clear_all_btn = QPushButton("清空列表")
        self.clear_all_btn.clicked.connect(self.clear_playlist_and_settings)
        self.clear_all_btn.setToolTip("清空播放列表并删除保存的记录")
        top_layout.addWidget(self.clear_all_btn)

        # 收藏夹按钮
        self.collection_btn = QPushButton("收藏夹")
        self.collection_btn.clicked.connect(self.show_collections)
        self.collection_btn.setToolTip(
            "新建、打开或管理收藏夹\n每个收藏夹是程序根目录下的一个 JSON 文件"
        )
        top_layout.addWidget(self.collection_btn)

        # 播放模式选择
        mode_label = QLabel("播放模式 (Alt+M/L):")
        top_layout.addWidget(mode_label)
        
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["智能单曲循环", "随机播放"])
        self.mode_combo.currentIndexChanged.connect(self.change_play_mode)
        self.mode_combo.setToolTip("播放模式: Alt+M(循环切换) Alt+L(打开下拉菜单)\n智能单曲循环: 自然播放结束时循环，手动切换时随机跳转")
        top_layout.addWidget(self.mode_combo)
        
        # 快捷键设置按钮（包含本地和全局两个分页）
        self.shortcut_btn = QPushButton("快捷键设置")
        self.shortcut_btn.clicked.connect(self.show_shortcut_settings)
        self.shortcut_btn.setToolTip("自定义本地快捷键（窗口聚焦时生效）和全局快捷键（后台也生效）")
        top_layout.addWidget(self.shortcut_btn)
        
        # 音频设备选择按钮
        self.audio_device_btn = QPushButton("音频设备设置")
        self.audio_device_btn.clicked.connect(self.show_audio_device_settings)
        self.audio_device_btn.setToolTip("选择音频输出设备，可能帮助解决蓝牙耳机播放问题")
        top_layout.addWidget(self.audio_device_btn)
        
        top_layout.addStretch()
        main_layout.addLayout(top_layout)
        
        # 分割器
        splitter = QSplitter(Qt.Horizontal)
        main_layout.addWidget(splitter)
        
        # 左侧播放列表区域
        left_widget = QWidget()
        left_layout = QVBoxLayout()
        left_widget.setLayout(left_layout)
        
        # 搜索框
        search_layout = QHBoxLayout()
        search_layout.addWidget(QLabel("搜索 (Alt+D):"))
        self.search_box = SearchLineEdit(self) # Pass self as parent
        self.search_box.setPlaceholderText("输入歌曲名称或艺术家...")
        self.search_box.textChanged.connect(self.filter_playlist)
        search_layout.addWidget(self.search_box)
        
        # 定位按钮
        locate_btn = QPushButton("定位 (Alt+G)")
        locate_btn.clicked.connect(self.locate_current_song)
        locate_btn.setToolTip("定位到正在播放的歌曲")
        search_layout.addWidget(locate_btn)
        
        # 清除搜索按钮
        clear_search_btn = QPushButton("清除 (Alt+C)")
        clear_search_btn.clicked.connect(self.clear_search)
        search_layout.addWidget(clear_search_btn)
        
        left_layout.addLayout(search_layout)

        # 当前文件夹标签 + 刷新按钮
        folder_info_layout = QHBoxLayout()
        folder_info_layout.setContentsMargins(0, 0, 0, 0)

        self.folder_label = QLabel("")
        self.folder_label.setStyleSheet("color: #4a90d9; font-size: 18px; padding: 2px 4px;")
        self.folder_label.setAlignment(Qt.AlignLeft)
        self.folder_label.setVisible(False)
        folder_info_layout.addWidget(self.folder_label)

        folder_info_layout.addStretch()

        self.refresh_folder_btn = QPushButton("刷新 (Alt+S)")
        self.refresh_folder_btn.setToolTip("重新扫描当前文件夹 (Alt+S)")
        self.refresh_folder_btn.clicked.connect(self.refresh_folder)
        self.refresh_folder_btn.setVisible(False)
        folder_info_layout.addWidget(self.refresh_folder_btn)

        left_layout.addLayout(folder_info_layout)

        # 播放列表
        self.playlist_widget = PlaylistWidget(self) # Pass self as parent
        self.playlist_widget.itemDoubleClicked.connect(self.play_selected_song)
        self.playlist_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.playlist_widget.customContextMenuRequested.connect(self.show_context_menu)
        left_layout.addWidget(self.playlist_widget)
        
        # 播放列表快捷键提示
        playlist_hint_label = QLabel("提示: ↓(从搜索框进入) Enter(播放) Alt+G(定位) Ctrl+R(重命名) Delete(删除) 双击播放 右键→添加到收藏夹")
        playlist_hint_label.setStyleSheet("color: gray; font-size: 10px;")
        playlist_hint_label.setAlignment(Qt.AlignCenter)
        left_layout.addWidget(playlist_hint_label)
        
        splitter.addWidget(left_widget)
        
        # 右侧控制区域
        right_widget = QWidget()
        right_layout = QVBoxLayout()
        right_widget.setLayout(right_layout)
        
        # 当前播放信息
        self.current_song_label = QLabel("没有正在播放的歌曲")
        self.current_song_label.setAlignment(Qt.AlignCenter)
        self.current_song_label.setFont(QFont("Arial", 12, QFont.Bold))
        right_layout.addWidget(self.current_song_label)
        
        # 进度条
        progress_layout = QHBoxLayout()
        self.time_label = QLabel("00:00")
        self.progress_slider = QSlider(Qt.Horizontal)
        self.progress_slider.sliderPressed.connect(self.slider_pressed)
        self.progress_slider.sliderReleased.connect(self.slider_released)
        self.progress_slider.setToolTip("进度条 (←后退5秒, →前进5秒)")
        self.total_time_label = QLabel("00:00")
        
        progress_layout.addWidget(self.time_label)
        progress_layout.addWidget(self.progress_slider)
        progress_layout.addWidget(self.total_time_label)
        right_layout.addLayout(progress_layout)
        
        # 方向键提示
        seek_hint_label = QLabel("提示: ←后退5秒 / →前进5秒")
        seek_hint_label.setStyleSheet("color: gray; font-size: 10px;")
        seek_hint_label.setAlignment(Qt.AlignCenter)
        right_layout.addWidget(seek_hint_label)
        
        # 控制按钮
        control_layout = QHBoxLayout()
        
        self.prev_btn = QPushButton("上一曲 (Alt+←)")
        self.prev_btn.clicked.connect(self.previous_song)
        control_layout.addWidget(self.prev_btn)
        
        self.play_btn = QPushButton("播放 (Alt+P/空格)")
        self.play_btn.clicked.connect(self.toggle_play)
        control_layout.addWidget(self.play_btn)
        
        self.next_btn = QPushButton("下一曲 (Alt+→)")
        self.next_btn.clicked.connect(self.next_song)
        self.next_btn.setToolTip("下一曲 (Alt+→)\n智能单曲循环模式: Alt+→ 随机下一曲")
        control_layout.addWidget(self.next_btn)
        
        right_layout.addLayout(control_layout)
        
        # 音量控制
        volume_layout = QHBoxLayout()
        volume_layout.addWidget(QLabel("音量 (Alt+↑/↓):"))
        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(self.volume)
        self.volume_slider.valueChanged.connect(self.change_volume)
        self.volume_slider.setToolTip("音量调节 (Alt+↑增加, Alt+↓减少)")
        volume_layout.addWidget(self.volume_slider)
        self.volume_label = QLabel(f"{self.volume}%")
        volume_layout.addWidget(self.volume_label)
        right_layout.addLayout(volume_layout)
        
        right_layout.addStretch()
        splitter.addWidget(right_widget)
        
        # 设置分割器比例
        splitter.setSizes([400, 400])

    def init_tray(self):
        """初始化系统托盘"""
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                self.tray_icon = None
                return

            self.tray_icon = QSystemTrayIcon(self)
            icon_path = self.get_resource_path("1024x1024.png")
            self.tray_icon.setIcon(QIcon(icon_path))

            tray_menu = QMenu()

            show_action = QAction("显示", self)
            show_action.triggered.connect(self.show_window)
            tray_menu.addAction(show_action)

            play_action = QAction("播放/暂停", self)
            play_action.triggered.connect(self.toggle_play)
            tray_menu.addAction(play_action)

            next_action = QAction("下一曲", self)
            next_action.triggered.connect(self.next_song)
            tray_menu.addAction(next_action)

            volume_up_action = QAction("音量 +", self)
            volume_up_action.triggered.connect(self.global_volume_up)
            tray_menu.addAction(volume_up_action)

            volume_down_action = QAction("音量 -", self)
            volume_down_action.triggered.connect(self.global_volume_down)
            tray_menu.addAction(volume_down_action)

            tray_menu.addSeparator()

            restart_action = QAction("重启 (&R)", self)
            restart_action.triggered.connect(self.restart_application)
            tray_menu.addAction(restart_action)

            quit_action = QAction("退出 (&X)", self)
            quit_action.triggered.connect(self.quit_application)
            tray_menu.addAction(quit_action)

            self.tray_icon.setContextMenu(tray_menu)
            self.tray_icon.activated.connect(self.tray_icon_activated)
            self.tray_icon.show()
        except Exception:
            self.tray_icon = None

    # 本地快捷键定义表：(key, 显示标签, 默认快捷键, 回调方法名)
    # 修改默认值或新增条目时只需改这里
    LOCAL_SHORTCUT_DEFINITIONS = [
        ("open_file",         "打开文件",           "Alt+O",     "open_file"),
        ("open_folder",       "打开文件夹",         "Alt+F",     "open_folder"),
        ("toggle_play",       "播放/暂停",         "Alt+P",     "toggle_play"),
        ("previous_song",     "上一曲",            "Alt+Left",  "previous_song"),
        ("next_song",         "下一曲(智能)",      "Alt+Right", "smart_next_shortcut"),
        ("cycle_play_mode",   "切换播放模式",       "Alt+M",     "cycle_play_mode"),
        ("show_mode_dropdown","展开播放模式下拉",   "Alt+L",     "show_mode_dropdown"),
        ("volume_up",         "音量增加",           "Alt+Up",    "volume_up"),
        ("volume_down",       "音量减少",           "Alt+Down",  "volume_down"),
        ("toggle_play_space", "播放/暂停(空格)",   "Space",     "toggle_play"),
        ("seek_backward",     "后退5秒",           "Left",      "seek_backward"),
        ("seek_forward",      "前进5秒",           "Right",     "seek_forward"),
        ("focus_search",      "聚焦搜索框",         "Alt+D",     "focus_search_box"),
        ("clear_search",      "清除搜索",           "Alt+C",     "clear_search"),
        ("locate_current",    "定位当前歌曲",       "Alt+G",     "locate_current_song"),
        ("refresh_folder",    "刷新文件夹",         "Alt+S",     "refresh_folder"),
        ("rename",            "重命名选中项",       "Ctrl+R",    "rename_current_item"),
        ("delete",            "删除选中项",         "Delete",    "delete_current_item"),
    ]

    # 全局快捷键定义表：(key, 显示标签, 默认快捷键)
    GLOBAL_HOTKEY_DEFINITIONS = [
        ("show_window",   "显示窗口",  "Ctrl+Alt+Shift+M"),
        ("toggle_play",   "播放/暂停", "Ctrl+Alt+Shift+P"),
        ("previous_song", "上一曲",    "Ctrl+Alt+Shift+Left"),
        ("next_song",     "下一曲",    "Ctrl+Alt+Shift+Right"),
        ("volume_up",     "音量增加",  "Ctrl+Alt+Shift+Up"),
        ("volume_down",   "音量减少",  "Ctrl+Alt+Shift+Down"),
        ("add_to_collection", "加入收藏夹", "Ctrl+Alt+Shift+F"),
    ]

    # 全局快捷键 key 到 QSettings 字段名的映射
    GLOBAL_HOTKEY_SETTINGS_KEYS = {
        "show_window":   "global_show_key",
        "toggle_play":   "global_play_key",
        "previous_song": "global_prev_key",
        "next_song":     "global_next_key",
        "volume_up":     "global_volume_up_key",
        "volume_down":   "global_volume_down_key",
        "add_to_collection": "global_favorite_key",
    }

    def _load_local_shortcut_values(self):
        """从 QSettings 读取本地快捷键设置，没有则用默认值"""
        values = {}
        for key, _label, default, _callback in self.LOCAL_SHORTCUT_DEFINITIONS:
            values[key] = self.settings.value(f"local_shortcut_{key}", default, type=str)
        return values

    def init_shortcuts(self):
        """初始化本地快捷键（基于定义表 + QSettings）"""
        # 存放所有 QShortcut 对象，便于后续修改
        self.local_shortcuts = {}
        values = self._load_local_shortcut_values()

        for key, _label, _default, callback_name in self.LOCAL_SHORTCUT_DEFINITIONS:
            hotkey_str = values[key]
            shortcut = QShortcut(QKeySequence(hotkey_str), self)
            callback = getattr(self, callback_name, None)
            if callback:
                shortcut.activated.connect(callback)
            self.local_shortcuts[key] = shortcut
        self._update_refresh_folder_shortcut_hint()

    def _update_refresh_folder_shortcut_hint(self):
        """在刷新按钮文字和提示中显示当前快捷键"""
        shortcut = getattr(self, 'local_shortcuts', {}).get('refresh_folder')
        if shortcut:
            hotkey_str = shortcut.key().toString()
        else:
            hotkey_str = self.settings.value("local_shortcut_refresh_folder", "Alt+S", type=str)
        if hotkey_str:
            self.refresh_folder_btn.setText(f"刷新 ({hotkey_str})")
            self.refresh_folder_btn.setToolTip(f"重新扫描当前文件夹 ({hotkey_str})")
        else:
            self.refresh_folder_btn.setText("刷新")
            self.refresh_folder_btn.setToolTip("重新扫描当前文件夹")

    def apply_local_shortcuts(self, values):
        """根据新值更新所有本地快捷键的按键序列"""
        for key, _label, _default, _callback in self.LOCAL_SHORTCUT_DEFINITIONS:
            shortcut = self.local_shortcuts.get(key)
            if shortcut and key in values:
                shortcut.setKey(QKeySequence(values[key]))
        self._update_refresh_folder_shortcut_hint()

    def _set_local_shortcuts_enabled(self, enabled):
        """临时启用/禁用所有本地快捷键（录制快捷键时避免触发旧动作）"""
        for shortcut in getattr(self, 'local_shortcuts', {}).values():
            shortcut.setEnabled(enabled)

    def show_shortcut_settings(self):
        """显示统一的快捷键设置对话框（包含本地和全局两个分页）"""
        current_local_values = {
            key: self.local_shortcuts[key].key().toString()
            for key, _l, _d, _c in self.LOCAL_SHORTCUT_DEFINITIONS
        }

        # 全局快捷键（如果可用）
        global_definitions = None
        current_global_values = None
        if self.global_hotkey_process:
            global_definitions = self.GLOBAL_HOTKEY_DEFINITIONS
            current_global_values = dict(self.global_hotkey_process.hotkeys)

        dialog = ShortcutSettingsDialog(
            self.LOCAL_SHORTCUT_DEFINITIONS, current_local_values,
            global_definitions, current_global_values, self
        )

        # 录制期间必须“静音”所有已有快捷键：
        # 1. 禁用本地 QShortcut，防止按下旧组合键时执行对应动作
        # 2. 暂停全局热键进程，防止系统级热键被触发
        # 3. 用 _suspend_hotkey_actions 丢弃暂停命令生效前残留的事件
        self._suspend_hotkey_actions = True
        self._set_local_shortcuts_enabled(False)
        if self.global_hotkey_process:
            self.global_hotkey_process.pause()

        accepted = False
        try:
            accepted = dialog.exec_() == QDialog.Accepted
            if accepted:
                # 应用并持久化本地快捷键
                self.apply_local_shortcuts(dialog.local_values)
                for key, v in dialog.local_values.items():
                    self.settings.setValue(f"local_shortcut_{key}", v)

                # 应用并持久化全局快捷键（暂停状态下只更新值，
                # resume 后再统一注册，避免中间过程误触发）
                if dialog.global_values is not None and self.global_hotkey_process:
                    self.global_hotkey_process.update_hotkeys(dialog.global_values)
                    for key, v in dialog.global_values.items():
                        settings_key = self.GLOBAL_HOTKEY_SETTINGS_KEYS.get(key)
                        if settings_key:
                            self.settings.setValue(settings_key, v)
                    # 重置失败提示标记，以便下次注册失败时仍可弹窗
                    self.hotkey_failed_shown = False
        finally:
            self._suspend_hotkey_actions = False
            if self.global_hotkey_process:
                # 丢弃设置期间可能残留的全局热键事件，避免关闭对话框后误执行
                try:
                    self.global_hotkey_process.get_events()
                except Exception:
                    pass
                self.global_hotkey_process.resume()
            self._set_local_shortcuts_enabled(True)

        if accepted:
            QMessageBox.information(self, "设置成功", "快捷键已更新。")

    def connect_signals(self):
        """连接信号和槽"""
        self.player.positionChanged.connect(self.position_changed)
        self.player.durationChanged.connect(self.duration_changed)
        self.player.mediaStatusChanged.connect(self.media_status_changed)
        self.player.error.connect(self.on_player_error)

    def open_file(self):
        """打开音频文件"""
        file_paths, _ = QFileDialog.getOpenFileNames(
            self, "选择音频文件", "", 
            "音频文件 (*.mp3 *.wav *.m4a *.flac *.ogg);;所有文件 (*)"
        )
        
        if file_paths:
            # 清空旧的播放列表
            self.clear_playlist()
            self.add_files_to_playlist(file_paths)
            # 保存播放列表
            self.save_playlist()

    def open_folder(self):
        """打开文件夹"""
        folder_path = QFileDialog.getExistingDirectory(self, "选择文件夹")

        if folder_path:
            file_paths = self._scan_folder_for_audio(folder_path)

            if file_paths:
                # 清空旧的播放列表
                self.clear_playlist()
                self.add_files_to_playlist(file_paths)
                # 记录当前文件夹路径，并显示文件夹名与条目数
                self.current_folder_path = folder_path
                self._update_folder_label(folder_path, len(file_paths))
                # 保存播放列表
                self.save_playlist()
            else:
                QMessageBox.information(self, "提示", "所选文件夹中没有找到音频文件")

    def _scan_folder_for_audio(self, folder_path):
        """扫描文件夹获取所有音频文件路径"""
        audio_extensions = ['.mp3', '.wav', '.m4a', '.flac', '.ogg']
        file_paths = []
        for root, dirs, files in os.walk(folder_path, followlinks=True):
            for file in files:
                if any(file.lower().endswith(ext) for ext in audio_extensions):
                    file_paths.append(os.path.join(root, file))
        return file_paths

    def _update_folder_label(self, folder_path, count):
        """更新文件夹标签显示（名称 + 条目数）并显示刷新按钮"""
        folder_name = os.path.basename(folder_path) or folder_path
        self.folder_label.setText(f"文件夹: {folder_name} ({count} 首)")
        self.folder_label.setVisible(True)
        self.refresh_folder_btn.setVisible(True)

    def refresh_folder(self):
        """重新扫描当前文件夹"""
        if not self.current_folder_path or not os.path.isdir(self.current_folder_path):
            QMessageBox.information(self, "提示", "当前没有可刷新的文件夹")
            return

        # 记录当前播放歌曲路径，刷新后尽量保留选中
        current_song_path = ""
        if 0 <= self.current_index < len(self.song_list):
            current_song_path = self.song_list[self.current_index].get('path', '')

        file_paths = self._scan_folder_for_audio(self.current_folder_path)

        if not file_paths:
            QMessageBox.information(self, "提示", "当前文件夹中没有找到音频文件")
            return

        # 仅清空列表数据与 UI，不停止当前播放
        self.song_list.clear()
        self.playlist_widget.clear()
        self.add_files_to_playlist(file_paths)

        # 恢复当前播放歌曲的索引（如果还在）
        if current_song_path:
            for i, song in enumerate(self.song_list):
                if song.get('path') == current_song_path:
                    self.current_index = i
                    self.playlist_widget.setCurrentRow(i)
                    break
            else:
                self.current_index = -1
        else:
            self.current_index = -1

        self._update_folder_label(self.current_folder_path, len(file_paths))
        self.save_playlist()

    # ==================== 收藏夹（根目录下的 JSON 文件） ====================

    def show_collections(self):
        """打开收藏夹管理对话框"""
        dialog = CollectionManagerDialog(self, self)
        dialog.exec_()

    def show_add_to_collection_dialog(self):
        """全局快捷键：打开把当前播放歌曲加入收藏夹的界面"""
        # 对话框已打开时忽略重复触发（例如连续按快捷键）
        if getattr(self, '_add_collection_dialog_open', False):
            return

        if not (0 <= self.current_index < len(self.song_list)):
            self.show_toast("没有正在播放的歌曲", "请先播放一首歌曲")
            return

        song = self.song_list[self.current_index]
        self._add_collection_dialog_open = True
        try:
            # 主窗口隐藏到托盘时使用独立的顶层对话框，确保能正常显示
            parent = self if self.isVisible() and not self.isMinimized() else None
            dialog = AddToCollectionDialog(self, song, parent)
            dialog.exec_()
        finally:
            self._add_collection_dialog_open = False

    def _collection_file_path(self, name):
        """由收藏夹名称得到根目录下的 JSON 文件路径"""
        return os.path.join(
            self.app_dir, f"{COLLECTION_FILE_PREFIX}{name}{COLLECTION_FILE_SUFFIX}"
        )

    @staticmethod
    def _sanitize_collection_name(name):
        """去掉文件名中不允许的字符，返回可用的收藏夹名称"""
        if not name:
            return ""
        name = name.strip()
        for ch in '<>:"/\\|?*':
            name = name.replace(ch, '_')
        # Windows 不允许文件名以空格或点结尾
        name = name.strip(' .')
        # 限制长度，避免生成超长文件名
        return name[:80]

    @staticmethod
    def _path_key(path):
        """用于比较歌曲路径的规范化键（忽略大小写和斜杠差异）"""
        return os.path.normcase(os.path.normpath(path))

    @staticmethod
    def _collection_song_dict(song):
        """复制歌曲信息并统一路径分隔符，便于写入 JSON"""
        data = dict(song)
        if data.get('path'):
            data['path'] = data['path'].replace('\\', '/')
        return data

    @staticmethod
    def read_collection(path):
        """读取收藏夹 JSON 文件，格式错误时返回 None。

        兼容两种格式：{"name": ..., "songs": [...]} 或直接一个歌曲数组。
        """
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            return None

        if isinstance(data, list):
            file_name = os.path.splitext(os.path.basename(path))[0]
            if file_name.startswith(COLLECTION_FILE_PREFIX):
                file_name = file_name[len(COLLECTION_FILE_PREFIX):]
            data = {'name': file_name, 'songs': data}

        if not isinstance(data, dict):
            return None
        if not isinstance(data.get('songs'), list):
            data['songs'] = []
        return data

    def write_collection(self, path, name, songs):
        """把歌曲列表写入收藏夹 JSON 文件，成功返回 True"""
        existing = self.read_collection(path) or {}
        payload = {
            'name': name,
            'created_at': existing.get('created_at') or time.strftime('%Y-%m-%d %H:%M:%S'),
            'updated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'songs': [self._collection_song_dict(song) for song in songs],
        }
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            return True
        except OSError as e:
            QMessageBox.warning(self, "保存失败", f"无法写入收藏夹文件：\n{e}")
            return False

    def list_collections(self):
        """列出所有收藏夹，返回 [(显示名称, 文件路径), ...]，最近更新的在前"""
        try:
            file_names = os.listdir(self.app_dir)
        except OSError:
            return []

        collections = []
        for file_name in file_names:
            if not (file_name.startswith(COLLECTION_FILE_PREFIX)
                    and file_name.endswith(COLLECTION_FILE_SUFFIX)):
                continue
            path = os.path.join(self.app_dir, file_name)
            data = self.read_collection(path)
            if data is None:
                # 无法解析的 JSON 不当作收藏夹，避免误删用户文件
                continue
            name = data.get('name') or file_name[
                len(COLLECTION_FILE_PREFIX):-len(COLLECTION_FILE_SUFFIX)
            ]
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                mtime = 0
            collections.append((name, path, mtime))

        collections.sort(key=lambda item: item[2], reverse=True)
        return [(name, path) for name, path, _mtime in collections]

    def create_collection(self, name, songs=None):
        """新建收藏夹，返回文件路径；取消或失败时返回 None。

        :param songs: 初始歌曲列表（可为 None）
        """
        safe_name = self._sanitize_collection_name(name)
        if not safe_name:
            QMessageBox.warning(
                self, "新建收藏夹", "收藏夹名称不能为空，也不能只包含特殊字符。"
            )
            return None

        path = self._collection_file_path(safe_name)
        if os.path.exists(path):
            reply = QMessageBox.question(
                self, "收藏夹已存在",
                f"收藏夹“{safe_name}”已存在，是否覆盖？（原有内容将被替换）",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                return None

        if not self.write_collection(path, safe_name, songs or []):
            return None
        return path

    def create_collection_interactive(self, songs=None):
        """弹窗输入名称后新建收藏夹，返回文件路径或 None"""
        name, ok = QInputDialog.getText(self, "新建收藏夹", "请输入收藏夹名称：")
        if not ok:
            return None
        return self.create_collection(name, songs)

    def add_songs_to_collection(self, path, songs):
        """把歌曲添加到指定收藏夹（按路径去重），返回是否新增了歌曲"""
        data = self.read_collection(path)
        if data is None:
            QMessageBox.warning(
                self, "收藏夹", "无法读取该收藏夹文件，可能已被删除或格式不正确。"
            )
            return False

        existing_paths = {
            self._path_key(song['path'])
            for song in data.get('songs', [])
            if isinstance(song, dict) and song.get('path')
        }

        added = []
        for song in songs:
            song_path = song.get('path')
            if not song_path:
                continue
            key = self._path_key(song_path)
            if key in existing_paths:
                continue
            existing_paths.add(key)
            added.append(song)

        name = data.get('name') or os.path.splitext(os.path.basename(path))[0]
        if not added:
            self.show_toast("已在收藏夹中", f"{name} · 没有新增歌曲")
            return False

        if not self.write_collection(path, name, data['songs'] + added):
            return False

        self.show_toast("已添加到收藏夹", f"{name} · 新增 {len(added)} 首")
        return True

    def open_collection(self, path):
        """把收藏夹中的歌曲载入播放列表，成功返回 True"""
        data = self.read_collection(path)
        if data is None:
            QMessageBox.warning(
                self, "打开收藏夹", "无法读取收藏夹文件，可能格式不正确。"
            )
            return False

        name = data.get('name') or os.path.splitext(os.path.basename(path))[0]

        songs = []
        missing = 0
        for song in data.get('songs') or []:
            if not isinstance(song, dict) or not song.get('path'):
                continue
            song_path = os.path.normpath(song['path'])
            if not os.path.exists(song_path):
                missing += 1
                continue
            normalized = dict(song)
            normalized['path'] = song_path
            songs.append(normalized)

        self.clear_playlist()
        self.current_collection_path = path

        for song in songs:
            self.song_list.append(song)
            display_text = song.get('display_name') or (
                f"{song.get('title', os.path.basename(song['path']))}"
                f" - {song.get('artist', '未知艺术家')}"
            )
            self.playlist_widget.addItem(QListWidgetItem(display_text))

        self.folder_label.setText(f"收藏夹: {name} ({len(songs)} 首)")
        self.folder_label.setVisible(True)
        self.refresh_folder_btn.setVisible(False)
        self.current_folder_path = ""

        self.save_playlist()
        # 即使收藏夹为空也要记录，保证重启后仍能识别当前打开的收藏夹
        self.settings.setValue("current_collection_path", path)

        if missing:
            QMessageBox.information(
                self, "打开收藏夹",
                f"有 {missing} 首歌曲的文件已不存在，已跳过。"
            )
        return True

    def rename_collection(self, path, new_name):
        """重命名收藏夹（同时重命名文件），成功返回 True"""
        safe_name = self._sanitize_collection_name(new_name)
        if not safe_name:
            QMessageBox.warning(
                self, "重命名收藏夹", "收藏夹名称不能为空，也不能只包含特殊字符。"
            )
            return False

        data = self.read_collection(path)
        if data is None:
            QMessageBox.warning(
                self, "重命名收藏夹", "无法读取该收藏夹文件，可能已被删除。"
            )
            return False

        new_path = self._collection_file_path(safe_name)
        same_file = self._path_key(new_path) == self._path_key(path)
        if not same_file and os.path.exists(new_path):
            QMessageBox.warning(
                self, "重命名收藏夹", f"已存在名为“{safe_name}”的收藏夹。"
            )
            return False

        try:
            if not same_file:
                os.rename(path, new_path)
        except OSError as e:
            QMessageBox.warning(self, "重命名失败", f"无法重命名收藏夹文件：\n{e}")
            return False

        if not self.write_collection(new_path, safe_name, data.get('songs') or []):
            # 写回失败时尽量恢复原文件名，避免数据落在错误名字下
            try:
                if not same_file and os.path.exists(new_path) and not os.path.exists(path):
                    os.rename(new_path, path)
            except OSError:
                pass
            return False

        if (self.current_collection_path
                and self._path_key(self.current_collection_path) == self._path_key(path)):
            self.current_collection_path = new_path
            self.folder_label.setText(f"收藏夹: {safe_name} ({len(self.song_list)} 首)")
            self.folder_label.setVisible(True)
            self.save_playlist()

        return True

    def delete_collection(self, path):
        """删除收藏夹文件（不会删除歌曲文件），成功返回 True"""
        data = self.read_collection(path) or {}
        name = data.get('name') or os.path.splitext(os.path.basename(path))[0]

        reply = QMessageBox.question(
            self, "删除收藏夹",
            f"确定要删除收藏夹“{name}”吗？\n（只会删除收藏夹文件，不会删除歌曲文件）",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return False

        try:
            os.remove(path)
        except OSError as e:
            QMessageBox.warning(self, "删除失败", f"无法删除收藏夹文件：\n{e}")
            return False

        if (self.current_collection_path
                and self._path_key(self.current_collection_path) == self._path_key(path)):
            # 歌曲仍留在播放列表里，只是不再与已删除的收藏夹关联
            self.current_collection_path = ""
            self.save_playlist()

        return True

    def _save_current_collection(self):
        """当前正查看某个收藏夹时，把播放列表的变化同步写回该 JSON 文件"""
        if not self.current_collection_path:
            return
        if not os.path.exists(self.current_collection_path):
            self.current_collection_path = ""
            return

        data = self.read_collection(self.current_collection_path) or {}
        name = data.get('name') or os.path.splitext(
            os.path.basename(self.current_collection_path)
        )[0]
        if self.write_collection(self.current_collection_path, name, self.song_list):
            self.folder_label.setText(f"收藏夹: {name} ({len(self.song_list)} 首)")
            self.folder_label.setVisible(True)
            self.refresh_folder_btn.setVisible(False)

    def _songs_for_items(self, items):
        """把播放列表控件中的条目转换为歌曲信息字典列表"""
        songs = []
        for item in items:
            row = self.playlist_widget.row(item)
            if 0 <= row < len(self.song_list):
                songs.append(self.song_list[row])
        return songs

    def _add_items_to_collection(self, path, items):
        """右键菜单：把选中的歌曲添加到指定收藏夹"""
        self.add_songs_to_collection(path, self._songs_for_items(items))

    def _create_collection_with_items(self, items):
        """右键菜单：新建收藏夹并把选中的歌曲加进去"""
        path = self.create_collection_interactive(self._songs_for_items(items))
        if path:
            data = self.read_collection(path) or {}
            name = data.get('name') or os.path.splitext(os.path.basename(path))[0]
            self.show_toast(
                "已新建收藏夹",
                f"{name} · {len(data.get('songs') or [])} 首"
            )

    def clear_playlist(self):
        """清空播放列表"""
        # 停止播放
        self.is_playing = False
        self._suppress_end_of_media = True
        try:
            self.player.stop()
            self.player.setMedia(QMediaContent())
        finally:
            self._suppress_end_of_media = False

        # 清空所有播放列表相关数据
        self.song_list.clear()
        self.playlist_widget.clear()
        self.play_history.clear()
        self.reset_shuffle_history()

        # 重置播放状态
        self.current_position = 0
        self.duration = 0
        self.is_playing = False
        self.current_index = -1
        self.music_loaded = False

        # 更新UI显示
        self.current_song_label.setText("没有正在播放的歌曲")
        self.progress_slider.setValue(0)
        self.time_label.setText("00:00")
        self.total_time_label.setText("00:00")
        self.play_btn.setText("播放 (Alt+P/空格)")
        self.folder_label.setText("")
        self.folder_label.setVisible(False)
        self.refresh_folder_btn.setVisible(False)
        self.current_folder_path = ""
        self.current_collection_path = ""

    def clear_playlist_and_settings(self):
        """清空播放列表并删除保存的设置"""
        # 清空当前播放列表
        self.clear_playlist()

        # 删除保存的播放列表设置
        self.settings.remove("playlist_full")
        self.settings.remove("playlist")
        self.settings.remove("current_index")
        self.settings.remove("folder_label")
        self.settings.remove("current_folder_path")
        self.settings.remove("current_collection_path")


    def add_files_to_playlist(self, file_paths):
        """添加文件到播放列表"""
        for file_path in file_paths:
            # 规范化路径
            file_path = os.path.normpath(file_path)

            # 获取歌曲信息
            song_info = self.get_song_info(file_path)
            self.song_list.append(song_info)

            # 添加到UI列表
            display_text = song_info.get('display_name', f"{song_info['title']} - {song_info['artist']}")
            item = QListWidgetItem(display_text)
            self.playlist_widget.addItem(item)


    def get_song_info(self, file_path):
        """获取歌曲信息"""
        song_info = {
            'path': file_path,
            'title': os.path.basename(file_path),
            'artist': '未知艺术家',
            'album': '未知专辑',
            'duration': 0
        }
        
        try:
            audio_file = mutagen.File(file_path)
            if audio_file is not None:
                # 获取标题
                if 'TIT2' in audio_file:
                    song_info['title'] = str(audio_file['TIT2'])
                elif 'TITLE' in audio_file:
                    song_info['title'] = str(audio_file['TITLE'][0])
                elif '\xa9nam' in audio_file:
                    song_info['title'] = str(audio_file['\xa9nam'][0])

                # 获取艺术家
                if 'TPE1' in audio_file:
                    song_info['artist'] = str(audio_file['TPE1'])
                elif 'ARTIST' in audio_file:
                    song_info['artist'] = str(audio_file['ARTIST'][0])
                elif '\xa9ART' in audio_file:
                    song_info['artist'] = str(audio_file['\xa9ART'][0])

                # 获取专辑
                if 'TALB' in audio_file:
                    song_info['album'] = str(audio_file['TALB'])
                elif 'ALBUM' in audio_file:
                    song_info['album'] = str(audio_file['ALBUM'][0])
                elif '\xa9alb' in audio_file:
                    song_info['album'] = str(audio_file['\xa9alb'][0])
                
                # 获取时长
                if hasattr(audio_file, 'info') and hasattr(audio_file.info, 'length'):
                    song_info['duration'] = int(audio_file.info.length)
        except Exception:
            pass
        
        return song_info

    def play_selected_song(self, item):
        """播放选中的歌曲"""
        index = self.playlist_widget.row(item)
        self.play_song_at_index(index)
        # 重置手动跳转标记
        self.user_manual_skip = False
        # 记录到播放历史
        if self.play_mode == self.PLAY_MODE_SHUFFLE:
            self.record_shuffle_song(index)
        else:
            self.add_to_history(index)

    def play_song_at_index(self, index):
        """播放指定索引的歌曲"""
        if 0 <= index < len(self.song_list):
            song_info = self.song_list[index]
            file_path = song_info['path']
            try:
                self.current_index = index
                self.is_playing = True
                self.current_position = 0
                self.music_loaded = True
                # setMedia 内部会停止旧媒体，期间忽略可能触发的 EndOfMedia
                self._suppress_end_of_media = True
                try:
                    self.player.setMedia(QMediaContent(QUrl.fromLocalFile(file_path)))
                finally:
                    self._suppress_end_of_media = False
                self.duration = song_info.get('duration', 0) * 1000
                self.player.play()
                self.update_current_song_display()
                self.play_btn.setText("暂停 (Alt+P/空格)")
            except Exception as e:
                print(f"播放失败: {e}")

    def toggle_play(self):
        """切换播放/暂停"""
        try:
            if self.is_playing:
                self.player.pause()
                self.is_playing = False
                self.play_btn.setText("播放 (Alt+P/空格)")
            else:
                # 如果音乐已加载，恢复播放
                if self.music_loaded and self.current_index >= 0:
                    if self.player.mediaStatus() == QMediaPlayer.EndOfMedia:
                        self.play_song_at_index(self.current_index)
                    else:
                        self.player.play()
                        self.is_playing = True
                        self.play_btn.setText("暂停 (Alt+P/空格)")
                # 如果音乐未加载但有歌曲列表，播放当前索引或第一首
                elif len(self.song_list) > 0:
                    play_index = self.current_index if self.current_index >= 0 else 0
                    self.play_song_at_index(play_index)
                    if self.play_mode == self.PLAY_MODE_SHUFFLE:
                        self.record_shuffle_song(play_index)
        except Exception as e:
            print(f"toggle_play 错误: {e}")

    def previous_song(self):
        """上一曲"""
        if self.play_mode == self.PLAY_MODE_SHUFFLE:
            # 随机播放：沿播放历史回退，可准确回到之前听过的歌曲
            prev_index = self.shuffle_previous_index()
            if prev_index is not None:
                self.play_song_at_index(prev_index)
            elif self.current_index >= 0:
                # 没有更早的记录时，重播当前歌曲
                self.play_song_at_index(self.current_index)
            elif self.song_list:
                # 还没有开始播放，随便挑一首作为起点
                random_index = self._pick_random_index()
                self.play_song_at_index(random_index)
                self.record_shuffle_song(random_index)
            return

        # 智能单曲循环模式：从历史记录中获取上一曲
        prev_index = self.get_previous_from_history()
        if prev_index is not None and 0 <= prev_index < len(self.song_list):
            self.play_song_at_index(prev_index)
        elif self.song_list:
            # 如果没有历史记录，随机播放一首歌
            self.play_song_at_index(self._pick_random_index())

    def next_song(self):
        """下一曲"""
        if not self.song_list:
            return

        if self.play_mode == self.PLAY_MODE_SHUFFLE:
            # 随机播放：优先沿历史前进，回退后再前进可准确回到原来的歌曲；
            # 已经走到记录末尾时才随机挑选一首新歌并记入历史
            next_index = self.shuffle_next_index()
            if next_index is None:
                next_index = self._pick_random_index()
                self.play_song_at_index(next_index)
                self.record_shuffle_song(next_index)
            else:
                self.play_song_at_index(next_index)
            return

        # 智能单曲循环模式：保持原有行为（随机下一曲）
        if self.current_index >= 0:
            self.add_to_history(self.current_index)
        self.play_song_at_index(self._pick_random_index())

    def change_play_mode(self, index):
        """改变播放模式"""
        self.play_mode = index
        if index == self.PLAY_MODE_REPEAT:  # 单曲循环（智能模式）
            self.user_manual_skip = False  # 重置手动跳转标记

        # 进入随机模式时以当前歌曲为起点重建历史，其他模式清空随机历史
        if index == self.PLAY_MODE_SHUFFLE:
            self.reset_shuffle_history(self.current_index)
        else:
            self.reset_shuffle_history()

        # 保存播放模式
        self.settings.setValue("play_mode_v2", self.play_mode)

    def change_volume(self, value):
        """改变音量"""
        self.volume = value
        self.player.setVolume(value)
        self.volume_label.setText(f"{value}%")

        # 保存音量设置
        self.settings.setValue("volume", self.volume)

    def update_current_song_display(self):
        """更新当前歌曲显示"""
        if 0 <= self.current_index < len(self.song_list):
            song_info = self.song_list[self.current_index]
            display_text = song_info.get('display_name', f"{song_info['title']} - {song_info['artist']}")
            self.current_song_label.setText(display_text)

            # 高亮当前播放的歌曲
            for i in range(self.playlist_widget.count()):
                item = self.playlist_widget.item(i)
                if i == self.current_index:
                    item.setBackground(Qt.lightGray)
                else:
                    item.setBackground(Qt.white)

            # 更新进度条范围
            self.progress_slider.setRange(0, self.duration)
            self.total_time_label.setText(self.format_time(self.duration))

            # 保存当前播放位置
            self.settings.setValue("current_index", self.current_index)

    def cycle_play_mode(self):
        """循环切换播放模式"""
        current_mode = self.mode_combo.currentIndex()
        next_mode = (current_mode + 1) % self.mode_combo.count()
        self.mode_combo.setCurrentIndex(next_mode)
        # 重置手动跳转标记
        self.user_manual_skip = False

    def show_mode_dropdown(self):
        """显示播放模式下拉菜单"""
        self.mode_combo.showPopup()

    def volume_up(self):
        """音量增加"""
        current_volume = self.volume_slider.value()
        new_volume = min(100, current_volume + 10)
        self.volume_slider.setValue(new_volume)

    def volume_down(self):
        """音量减少"""
        current_volume = self.volume_slider.value()
        new_volume = max(0, current_volume - 10)
        self.volume_slider.setValue(new_volume)

    # ---------- 全局音量 / toast 提示 ----------
    def global_volume_up(self):
        """全局音量增加（快捷键、托盘菜单共用）"""
        self.volume_up()
        self.show_volume_toast()

    def global_volume_down(self):
        """全局音量减少（快捷键、托盘菜单共用）"""
        self.volume_down()
        self.show_volume_toast()

    def show_volume_toast(self):
        """显示当前音量 toast"""
        if self.volume <= 0:
            self.show_toast("静音", volume=0)
        else:
            self.show_toast(f"音量 {self.volume}%", volume=self.volume)

    def _current_song_text(self):
        """当前歌曲显示文本；没有歌曲时返回空串"""
        text = self.current_song_label.text()
        return "" if text == "没有正在播放的歌曲" else text

    def _toast_playback_state(self):
        """播放/暂停后的 toast"""
        self.show_toast(
            "正在播放" if self.is_playing else "已暂停",
            self._current_song_text()
        )

    def show_toast(self, title, detail=None, volume=None):
        """显示屏幕中下部的 toast（全局快捷键在后台生效时给出反馈）"""
        if getattr(self, 'toast', None) is None:
            self.toast = ToastWidget()
        self.toast.show_message(title, detail, volume)

    def seek_backward(self):
        """后退5秒"""
        if (self.is_playing or self.music_loaded) and self.current_index >= 0:
            new_position = max(0, self.current_position - 5000)
            self.seek_to_position(new_position)

    def seek_forward(self):
        """前进5秒"""
        if (self.is_playing or self.music_loaded) and self.current_index >= 0:
            new_position = min(self.duration, self.current_position + 5000)
            self.seek_to_position(new_position)

    def seek_to_position(self, position_ms):
        """跳转到指定位置（毫秒）"""
        if self.current_index >= 0 and self.music_loaded:
            try:
                self.player.setPosition(int(position_ms))
                self.current_position = position_ms
            except Exception as e:
                print(f"跳转失败: {e}")

    def smart_next_shortcut(self):
        """Alt+右方向键: 智能单曲循环模式下的随机下一曲"""
        if self.play_mode == self.PLAY_MODE_REPEAT:  # 智能单曲循环模式
            self.user_manual_skip = True
            self.smart_next_song()
        else:
            # 其他模式下执行普通的下一曲
            self.next_song()

    def slider_pressed(self):
        """进度条被按下"""
        self.timer.stop()

    def slider_released(self):
        """进度条被释放"""
        position = self.progress_slider.value()
        self.seek_to_position(position)
        self.timer.start()

    def update_progress(self):
        """更新进度"""
        if self.is_playing and self.music_loaded:
            try:
                pos = self.player.position()
                self.current_position = pos
                if not self.progress_slider.isSliderDown():
                    self.progress_slider.setValue(pos)
                    self.time_label.setText(self.format_time(pos))
            except Exception:
                pass

    def on_song_finished(self):
        """歌曲播放结束"""
        self.is_playing = False
        if self.play_mode == self.PLAY_MODE_SHUFFLE:  # 随机播放
            # 与手动“下一曲”一致：优先沿历史前进，走到记录末尾才随机挑新歌
            self.next_song()
        else:  # 智能单曲循环
            self.play_song_at_index(self.current_index)

    def media_status_changed(self, status):
        """媒体状态改变：播放结束时切歌"""
        if status == QMediaPlayer.EndOfMedia and self.is_playing and not self._suppress_end_of_media:
            self.on_song_finished()

    def on_player_error(self, error):
        """播放出错"""
        if error != QMediaPlayer.NoError:
            message = self.player.errorString() or "无法播放该音频文件"
            print(f"播放失败: {message}")
            self.is_playing = False
            self.play_btn.setText("播放 (Alt+P/空格)")
            self.show_toast("播放失败", message)

    def position_changed(self, position):
        """播放位置改变"""
        self.current_position = position

    def duration_changed(self, duration):
        """播放时长改变"""
        self.duration = duration
        self.progress_slider.setRange(0, duration)
        self.total_time_label.setText(self.format_time(duration))

    def format_time(self, ms):
        """格式化时间"""
        seconds = ms // 1000
        minutes = seconds // 60
        seconds = seconds % 60
        return f"{minutes:02d}:{seconds:02d}"

    def tray_icon_activated(self, reason):
        """系统托盘图标被激活"""
        if reason == QSystemTrayIcon.DoubleClick:
            self.show_window()

    def show_window(self):
        """切换窗口显示/隐藏（最大化或隐藏）"""
        if self.isVisible() and not self.isMinimized():
            # 窗口可见，隐藏到托盘
            self.hide()
        else:
            # 窗口隐藏或最小化，显示并最大化
            self.show()
            self.setWindowState(Qt.WindowMaximized)
            self.raise_()
            self.activateWindow()

    def closeEvent(self, event):
        """关闭事件"""
        if self.tray_icon and self.tray_icon.isVisible():
            self.hide()
            event.ignore()
        else:
            self.quit_application()
            event.accept()

    def save_playlist(self):
        """保存当前播放列表"""
        if self.song_list:
            # 保存完整的歌曲信息（包括自定义名称）
            # 保存前将路径中的反斜杠转为正斜杠，避免双重转义
            songs_to_save = []
            for song in self.song_list:
                song_copy = dict(song)
                if 'path' in song_copy:
                    song_copy['path'] = song_copy['path'].replace('\\', '/')
                songs_to_save.append(song_copy)
            self.settings.setValue("playlist_full", json.dumps(songs_to_save, ensure_ascii=False))

            # 保存当前播放位置
            self.settings.setValue("current_index", self.current_index)

            # 保存播放模式
            self.settings.setValue("play_mode_v2", self.play_mode)

            self.settings.setValue("volume", self.volume)

            # 保存当前文件夹名与文件夹路径
            folder_name = self.folder_label.text()
            self.settings.setValue("folder_label", folder_name)
            self.settings.setValue("current_folder_path", self.current_folder_path)

            # 保存当前打开的收藏夹文件路径（重启后可继续同步）
            self.settings.setValue("current_collection_path", self.current_collection_path or "")

    def _load_saved_play_mode(self):
        """读取上次的播放模式。

        旧版本把模式存在 play_mode 里（0=顺序播放 1=单曲循环 2=随机播放），
        由于顺序播放已移除，数值含义发生了变化，所以改用新的键 play_mode_v2，
        并在首次运行时按旧含义做一次迁移。
        """
        if self.settings.contains("play_mode_v2"):
            return self.settings.value("play_mode_v2", self.PLAY_MODE_REPEAT, type=int)

        # 旧值：0=顺序播放（已移除，迁移为随机播放）1=单曲循环 2=随机播放
        # 注意：不能靠 value() 的默认值判断“没有记录”，因为 type=int 会把
        # 缺失的键一律转成 0，与旧值 0（顺序播放）无法区分，必须用 contains()。
        if self.settings.contains("play_mode"):
            legacy_mode = self.settings.value("play_mode", 0, type=int)
            legacy_map = {
                0: self.PLAY_MODE_SHUFFLE,
                1: self.PLAY_MODE_REPEAT,
                2: self.PLAY_MODE_SHUFFLE,
            }
            if legacy_mode in legacy_map:
                return legacy_map[legacy_mode]

        # 没有任何记录（首次运行）时用下拉框第一项作为默认模式
        return self.PLAY_MODE_REPEAT

    def load_last_playlist(self):
        """加载上次的播放列表"""
        saved_songs_raw = self.settings.value("playlist_full", "")
        saved_songs = []
        if saved_songs_raw and isinstance(saved_songs_raw, str):
            try:
                saved_songs = json.loads(saved_songs_raw)
            except (json.JSONDecodeError, TypeError):
                saved_songs = []
        elif isinstance(saved_songs_raw, list):
            # 兼容旧格式
            saved_songs = saved_songs_raw

        if saved_songs and isinstance(saved_songs, list):
            existing_songs = []
            for song_info in saved_songs:
                if isinstance(song_info, dict) and 'path' in song_info:
                    if os.path.exists(song_info['path']):
                        existing_songs.append(song_info)

            if existing_songs:
                self.song_list = existing_songs
                for song_info in existing_songs:
                    display_text = song_info.get('display_name', f"{song_info['title']} - {song_info['artist']}")
                    item = QListWidgetItem(display_text)
                    self.playlist_widget.addItem(item)

                current_index = self.settings.value("current_index", 0, type=int)
                if 0 <= current_index < len(self.song_list):
                    self.current_index = current_index

                play_mode = self._load_saved_play_mode()
                if 0 <= play_mode < self.mode_combo.count():
                    self.mode_combo.setCurrentIndex(play_mode)

                volume = self.settings.value("volume", 70, type=int)
                if 0 <= volume <= 100:
                    self.volume_slider.setValue(volume)
                    self.player.setVolume(volume)

                # 恢复当前文件夹路径
                self.current_folder_path = self.settings.value("current_folder_path", "") or ""

                # 恢复当前打开的收藏夹（文件不存在则忽略）
                saved_collection_path = self.settings.value("current_collection_path", "") or ""
                if saved_collection_path and os.path.exists(saved_collection_path):
                    self.current_collection_path = saved_collection_path

                # 若旧 settings 没有保存路径，尝试从歌曲列表推断公共父目录作为兜底
                if not self.current_folder_path and self.song_list:
                    try:
                        paths = [s['path'] for s in self.song_list if 'path' in s]
                        if paths:
                            common = os.path.commonpath(paths)
                            if common and os.path.isdir(common):
                                self.current_folder_path = common
                    except ValueError:
                        # 不同盘符时 commonpath 抛 ValueError，忽略
                        pass

                folder_name = self.settings.value("folder_label", "")
                if self.current_folder_path:
                    base_name = os.path.basename(self.current_folder_path) or self.current_folder_path
                    self.folder_label.setText(f"文件夹: {base_name} ({len(self.song_list)} 首)")
                    self.folder_label.setVisible(True)
                    self.refresh_folder_btn.setVisible(True)
                elif folder_name:
                    self.folder_label.setText(folder_name)
                    self.folder_label.setVisible(True)
        else:
            song_paths = self.settings.value("playlist", [])
            if song_paths and isinstance(song_paths, list):
                existing_paths = [p for p in song_paths if os.path.exists(p)]
                if existing_paths:
                    self.add_files_to_playlist(existing_paths)

    def filter_playlist(self):
        """过滤播放列表"""
        search_text = self.search_box.text().lower()
        
        for i in range(self.playlist_widget.count()):
            item = self.playlist_widget.item(i)
            if search_text in item.text().lower():
                item.setHidden(False)
            else:
                item.setHidden(True)

    def clear_search(self):
        """清除搜索"""
        self.search_box.clear()
        # 显示所有项目
        for i in range(self.playlist_widget.count()):
            item = self.playlist_widget.item(i)
            item.setHidden(False)

    def focus_search_box(self):
        """聚焦搜索框"""
        self.search_box.setFocus()
        self.search_box.selectAll()
    
    def focus_playlist_from_search(self):
        """从搜索框聚焦到播放列表"""
        self.playlist_widget.setFocus()
        
        # 如果没有选中项，选择第一个可见项
        if not self.playlist_widget.currentItem():
            for i in range(self.playlist_widget.count()):
                item = self.playlist_widget.item(i)
                if not item.isHidden():
                    self.playlist_widget.setCurrentItem(item)
                    break
    
    def locate_current_song(self):
        """定位到正在播放的歌曲"""
        if self.current_index >= 0 and self.current_index < self.playlist_widget.count():
            # 清除搜索框，显示所有歌曲
            self.clear_search()

            # 选中并滚动到当前播放的歌曲
            current_item = self.playlist_widget.item(self.current_index)
            if current_item:
                self.playlist_widget.setCurrentItem(current_item)
                self.playlist_widget.scrollToItem(current_item, QListWidget.PositionAtCenter)
                self.playlist_widget.setFocus()
        else:
            # 如果没有正在播放的歌曲，显示提示
            QMessageBox.information(self, "提示", "当前没有正在播放的歌曲")
    
    def _pick_random_index(self):
        """随机挑一首歌的索引，尽量避免与当前播放的歌曲相同"""
        if not self.song_list:
            return -1
        if len(self.song_list) == 1:
            return 0
        random_index = random.randint(0, len(self.song_list) - 1)
        while random_index == self.current_index:
            random_index = random.randint(0, len(self.song_list) - 1)
        return random_index

    # ==================== 随机播放历史（上一曲/下一曲准确切换） ====================

    def reset_shuffle_history(self, current_index=None):
        """重置随机播放历史；传入当前歌曲索引可作为起点"""
        self.shuffle_history = []
        self.shuffle_cursor = -1
        if current_index is not None and 0 <= current_index < len(self.song_list):
            path = self.song_list[current_index].get('path')
            if path:
                self.shuffle_history = [path]
                self.shuffle_cursor = 0

    def record_shuffle_song(self, index):
        """随机模式下记录一首“新播放”的歌曲。

        会先丢弃游标之后的记录（即回退后保留的下一曲），再把新歌追加到末尾，
        所以随机播放时按“下一曲”能优先重放之前回退时经过的歌曲。
        """
        if not (0 <= index < len(self.song_list)):
            return
        path = self.song_list[index].get('path')
        if not path:
            return

        if 0 <= self.shuffle_cursor < len(self.shuffle_history):
            del self.shuffle_history[self.shuffle_cursor + 1:]
        self.shuffle_history.append(path)
        self.shuffle_cursor = len(self.shuffle_history) - 1
        self._trim_shuffle_history()

    def _trim_shuffle_history(self):
        """只保留游标之前最近 SHUFFLE_HISTORY_LIMIT 条记录"""
        if self.shuffle_cursor > self.SHUFFLE_HISTORY_LIMIT:
            drop = self.shuffle_cursor - self.SHUFFLE_HISTORY_LIMIT
            del self.shuffle_history[:drop]
            self.shuffle_cursor -= drop

    def _index_of_song_path(self, path):
        """根据歌曲路径查找当前索引，找不到返回 -1"""
        for i, song in enumerate(self.song_list):
            if song.get('path') == path:
                return i
        return -1

    def shuffle_previous_index(self):
        """随机模式：返回历史记录中的上一首索引，没有更早的记录时返回 None"""
        while self.shuffle_cursor > 0:
            self.shuffle_cursor -= 1
            index = self._index_of_song_path(self.shuffle_history[self.shuffle_cursor])
            if index >= 0:
                return index
            # 该歌曲已被删除，移除记录后继续向前查找
            del self.shuffle_history[self.shuffle_cursor]
        return None

    def shuffle_next_index(self):
        """随机模式：返回历史记录中的下一首索引，没有更后的记录时返回 None"""
        while self.shuffle_cursor < len(self.shuffle_history) - 1:
            self.shuffle_cursor += 1
            index = self._index_of_song_path(self.shuffle_history[self.shuffle_cursor])
            if index >= 0:
                return index
            # 该歌曲已被删除，移除记录后继续向后查找
            del self.shuffle_history[self.shuffle_cursor]
            self.shuffle_cursor -= 1
        return None

    def remove_from_shuffle_history(self, path):
        """歌曲被删除后，同步清理随机播放历史中的记录"""
        if not path or path not in self.shuffle_history:
            return
        while path in self.shuffle_history:
            pos = self.shuffle_history.index(path)
            del self.shuffle_history[pos]
            if pos <= self.shuffle_cursor:
                self.shuffle_cursor -= 1
        self.shuffle_cursor = min(self.shuffle_cursor, len(self.shuffle_history) - 1)

    def add_to_history(self, index):
        """记录上一曲 - 只保存最后一首歌曲"""
        # 只保存当前歌曲作为"上一曲"
        self.play_history = [index]
        self.history_index = 0
    
    def get_previous_from_history(self):
        """获取上一曲"""
        if len(self.play_history) > 0:
            # 返回保存的上一曲，并清空历史记录避免重复返回
            prev_index = self.play_history[0]
            self.play_history = []
            self.history_index = -1
            return prev_index
        return None
    
    def smart_next_song(self):
        """智能下一曲 - 在智能单曲循环模式下使用"""
        if len(self.song_list) > 0:
            # 将当前播放的歌曲加入历史记录
            if self.current_index >= 0:
                self.add_to_history(self.current_index)

            self.play_song_at_index(self._pick_random_index())

    def rename_current_item(self):
        """重命名当前选中的项目"""
        current_item = self.playlist_widget.currentItem()
        if current_item:
            self.rename_playlist_item(current_item)

    def delete_current_item(self):
        """删除当前选中的项目"""
        current_item = self.playlist_widget.currentItem()
        if current_item:
            self.delete_playlist_item(current_item)

    def show_context_menu(self, position):
        """显示右键菜单"""
        item = self.playlist_widget.itemAt(position)
        if item is None:
            return
        
        # 右键点在已选中的条目上时，操作作用于全部选中项；否则只作用于该条目
        items = self.playlist_widget.selectedItems()
        if item not in items:
            items = [item]
        selected_items = list(items)

        menu = QMenu()

        # 播放动作
        play_action = QAction("播放", self)
        play_action.triggered.connect(lambda: self.play_selected_song(item))
        menu.addAction(play_action)

        menu.addSeparator()

        # 添加到收藏夹
        favorite_menu = menu.addMenu("添加到收藏夹")
        collections = self.list_collections()
        for display_name, collection_path in collections:
            action = favorite_menu.addAction(display_name)
            action.triggered.connect(
                lambda _checked=False, p=collection_path, its=selected_items:
                self._add_items_to_collection(p, its)
            )
        if collections:
            favorite_menu.addSeparator()
        new_favorite_action = favorite_menu.addAction("新建收藏夹并添加...")
        new_favorite_action.triggered.connect(
            lambda _checked=False, its=selected_items: self._create_collection_with_items(its)
        )

        menu.addSeparator()

        # 重命名动作
        rename_action = QAction("重命名 (Ctrl+R)", self)
        rename_action.triggered.connect(lambda: self.rename_playlist_item(item))
        menu.addAction(rename_action)

        # 删除动作
        delete_action = QAction("从列表中删除 (Delete)", self)
        delete_action.triggered.connect(lambda: self.delete_playlist_item(item))
        menu.addAction(delete_action)

        # 显示菜单
        menu.exec_(self.playlist_widget.mapToGlobal(position))

    def rename_playlist_item(self, item):
        """重命名播放列表项目"""
        current_text = item.text()
        
        # 获取当前项目的索引
        item_index = self.playlist_widget.row(item)
        if item_index < 0 or item_index >= len(self.song_list):
            return
        
        # 显示输入对话框
        new_name, ok = QInputDialog.getText(
            self, "重命名", "请输入新的显示名称:", 
            QLineEdit.Normal, current_text
        )
        
        if ok and new_name.strip():
            # 更新列表项显示
            item.setText(new_name.strip())

            # 更新歌曲信息中的标题
            song_info = self.song_list[item_index]
            song_info['display_name'] = new_name.strip()

            # 如果是当前播放的歌曲，更新显示
            if self.current_index == item_index:
                self.current_song_label.setText(new_name.strip())

            # 保存播放列表
            self.save_playlist()

            # 正在查看收藏夹时，同步写回收藏夹文件
            self._save_current_collection()

    def delete_playlist_item(self, item):
        """从播放列表中删除项目"""
        reply = QMessageBox.question(
            self, "确认删除", "确定要从播放列表中删除这首歌曲吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )

        if reply == QMessageBox.Yes:
            item_index = self.playlist_widget.row(item)
            if item_index >= 0:
                # 记录被删除歌曲的路径，用于同步清理随机播放历史
                removed_path = ""
                if 0 <= item_index < len(self.song_list):
                    removed_path = self.song_list[item_index].get('path', '')

                # 从UI列表中删除
                self.playlist_widget.takeItem(item_index)

                # 从歌曲信息列表中删除
                if item_index < len(self.song_list):
                    del self.song_list[item_index]

                # 同步清理随机播放历史中已删除的歌曲
                self.remove_from_shuffle_history(removed_path)

                # 如果删除的是当前播放的歌曲，调整索引
                if item_index == self.current_index:
                    self.is_playing = False
                    self._suppress_end_of_media = True
                    try:
                        self.player.stop()
                    finally:
                        self._suppress_end_of_media = False
                    self.music_loaded = False
                    self.current_index = -1
                elif item_index < self.current_index:
                    self.current_index -= 1

                # 保存播放列表
                self.save_playlist()

                # 正在查看收藏夹时，同步写回收藏夹文件
                self._save_current_collection()

    def check_hotkey_conflicts(self):
        """检查快捷键冲突并提供解决方案"""
        # 此方法现在由独立进程处理，主窗口不需要特别处理
        pass

    # monitor_audio_status, restart_audio_if_needed, resume_audio 已移除（使用 pygame 后不需要）

    def show_audio_device_settings(self):
        """显示音频设备设置对话框"""
        msg = QMessageBox(self)
        msg.setWindowTitle("音频设备设置")
        msg.setText("蓝牙耳机播放问题解决方案:")
        msg.setInformativeText(
            "如果您的蓝牙耳机播放声音断断续续，可以尝试以下方法：\n\n"
            "1. 在Windows音频设置中：\n"
            "   - 右键点击系统托盘中的音量图标\n"
            "   - 选择'声音设置'\n"
            "   - 在'输出'部分选择您的蓝牙耳机\n"
            "   - 点击'设备属性'，调整音频质量\n\n"
            "2. 在蓝牙设置中：\n"
            "   - 断开并重新连接蓝牙耳机\n"
            "   - 确保蓝牙驱动程序是最新的\n\n"
            "3. 如果问题持续，请尝试：\n"
            "   - 重新启动播放器\n"
            "   - 重新启动蓝牙服务\n"
            "   - 将音频文件转换为更兼容的格式(MP3/WAV)"
        )
        msg.setIcon(QMessageBox.Information)
        msg.addButton("打开Windows音频设置", QMessageBox.ActionRole)
        msg.addButton("确定", QMessageBox.AcceptRole)
        
        result = msg.exec_()
        if result == 0:  # 用户点击了"打开Windows音频设置"
            try:
                import subprocess
                subprocess.run(['ms-settings:sound'], shell=True)
            except Exception as e:
                print(f"无法打开Windows音频设置: {e}")
                QMessageBox.warning(self, "错误", "无法打开Windows音频设置，请手动打开。")
    
    def quit_application(self):
        """退出应用程序"""
        # 停止全局快捷键进程
        if self.global_hotkey_process:
            self.global_hotkey_process.stop()

        # 停止事件监听定时器
        if hasattr(self, 'hotkey_event_timer'):
            self.hotkey_event_timer.stop()

        # 停止播放
        try:
            self.is_playing = False
            self.player.stop()
        except Exception:
            pass

        # 保存当前播放列表
        self.save_playlist()

        # 隐藏系统托盘图标
        if self.tray_icon:
            self.tray_icon.hide()

        QApplication.quit()

    def restart_application(self):
        """重启应用程序"""
        # 停止全局快捷键进程
        if self.global_hotkey_process:
            self.global_hotkey_process.stop()

        # 停止事件监听定时器
        if hasattr(self, 'hotkey_event_timer'):
            self.hotkey_event_timer.stop()

        # 停止播放
        try:
            self.is_playing = False
            self.player.stop()
        except Exception:
            pass

        # 保存当前播放列表
        self.save_playlist()

        # 隐藏系统托盘图标
        if self.tray_icon:
            self.tray_icon.hide()

        try:
            python = sys.executable
            if getattr(sys, 'frozen', False):
                # PyInstaller 打包后，sys.executable 就是程序本身
                os.execv(python, [python] + sys.argv[1:])
            else:
                os.execv(python, [python] + sys.argv)
        except Exception as e:
            print(f"重启失败: {e}")
            QApplication.quit()


def main():
    # 播放后端已在文件顶部指定为 windowsmediafoundation（支持 m4a/AAC）
    # 抑制 Qt 视频相关的警告信息
    os.environ['QT_LOGGING_RULES'] = '*.debug=false;qt.multimedia.*=false'

    try:
        # 启用高DPI缩放，避免在高DPI缩放比例的远程/其他电脑上字体和控件显示过小
        if hasattr(Qt, 'AA_EnableHighDpiScaling'):
            QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
        if hasattr(Qt, 'AA_UseHighDpiPixmaps'):
            QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

        app = QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)

        # 设置应用程序图标
        def get_resource_path(relative_path):
            try:
                base_path = sys._MEIPASS
            except Exception:
                base_path = os.path.abspath(".")
            return os.path.join(base_path, relative_path)

        icon_path = get_resource_path("1024x1024.png")
        app.setWindowIcon(QIcon(icon_path))

        player = MusicPlayer()
        player.show()

        # 保持player引用，防止被垃圾回收
        app.player = player

        sys.exit(app.exec_())
    except Exception as e:
        print(f"程序错误: {e}")
        import traceback
        traceback.print_exc()
        input("按回车键退出...")


if __name__ == "__main__":
    # Windows multiprocessing 支持 - 必须在最开始调用
    multiprocessing.freeze_support()
    main() 