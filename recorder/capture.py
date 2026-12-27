"""녹화 프로그램 제어: OBS (기본) / 윈도우 캡처 도구 (Win+Shift+R, 실험적)."""
from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path

from .files import newest_file, wait_until_stable

log = logging.getLogger(__name__)


class RecorderError(Exception):
    pass


# ─────────────────────────────────────────────────────────────
#  OBS (obs-websocket 5, OBS 28 이상에 기본 포함)
# ─────────────────────────────────────────────────────────────
class ObsRecorder:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.cl = None

    def _connect(self):
        import obsws_python as obs

        return obs.ReqClient(
            host=self.cfg.get("host", "localhost"),
            port=int(self.cfg.get("port", 4455)),
            password=self.cfg.get("password") or "",
            timeout=10,
        )

    def _exe(self) -> str:
        exe = self.cfg.get("launch_path") or ""
        return exe if exe and Path(exe).exists() else ""

    def _launch_and_connect(self, exe: str) -> None:
        log.info("OBS 실행: %s", exe)
        subprocess.Popen([exe, "--minimize-to-tray", "--disable-shutdown-check"],
                         cwd=str(Path(exe).parent))
        deadline = time.time() + 40
        while True:
            time.sleep(3)
            try:
                self.cl = self._connect()
                return
            except Exception as e:
                if time.time() > deadline:
                    raise RecorderError(
                        "OBS 를 실행했지만 연결되지 않습니다. "
                        "[도구 → WebSocket 서버 설정]에서 서버 사용을 켜 주세요."
                    ) from e

    def prepare(self) -> None:
        try:
            self.cl = self._connect()
        except Exception as first:
            exe = self._exe()
            if not exe:
                raise RecorderError(
                    f"OBS 에 연결하지 못했습니다 ({first}).\n"
                    "OBS 를 켜고 [도구 → WebSocket 서버 설정]에서 서버 사용을 켰는지, "
                    "포트/비밀번호가 config.yaml 과 같은지 확인하세요."
                ) from first
            self._launch_and_connect(exe)
        ver = self.cl.get_version()
        log.info("OBS 연결됨 (OBS %s, websocket %s)", ver.obs_version, ver.obs_web_socket_version)
        if self.cl.get_record_status().output_active:
            raise RecorderError("OBS 가 이미 녹화 중입니다. OBS 녹화를 먼저 멈춰 주세요.")

    def between(self) -> None:
        """차시 사이에 OBS 를 껐다 켠다.
        OBS 는 소리 타이밍이 어긋나면 소리 지연(오디오 버퍼)을 늘리고, OBS 를 끌 때까지 줄이지 않는다.
        그래서 한 번 켠 채로 여러 차시를 녹화하면 뒤 차시로 갈수록 소리가 밀린다."""
        if not self.cfg.get("restart_each_lesson", True):
            return
        exe = self._exe()
        if not exe:
            log.warning("OBS 실행 경로(launch_path)가 없어 OBS 재시작을 건너뜁니다.")
            return
        log.info("소리 밀림 방지를 위해 OBS 재시작")
        try:
            self.cl.disconnect()
        except Exception:
            pass
        self.cl = None
        _quit_obs()
        self._launch_and_connect(exe)
        if self.cl.get_record_status().output_active:
            raise RecorderError("다시 켠 OBS 가 이미 녹화 중입니다.")

    def start(self) -> None:
        self.cl.start_record()
        for _ in range(20):
            if self.cl.get_record_status().output_active:
                log.info("● 녹화 시작 (OBS)")
                return
            time.sleep(0.5)
        raise RecorderError("OBS 녹화가 시작되지 않았습니다.")

    def stop(self) -> Path:
        resp = self.cl.stop_record()
        path = Path(resp.output_path)
        log.info("■ 녹화 중지 (OBS): %s", path)
        wait_until_stable(path)
        return path

    def abort(self) -> Path | None:
        try:
            return self.stop()
        except Exception as e:
            log.warning("녹화 중지 실패: %s", e)
            return None


def _obs_pids() -> list[int]:
    import psutil
    out = []
    for p in psutil.process_iter(["name"]):
        if (p.info.get("name") or "").lower() == "obs64.exe":
            out.append(p.pid)
    return out


def _quit_obs(timeout: float = 25) -> None:
    """OBS 를 정상 종료(창 닫기)하고, 안 꺼지면 강제 종료."""
    import psutil
    import win32con
    import win32gui
    import win32process

    pids = set(_obs_pids())
    if not pids:
        return

    def cb(hwnd, _):
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid in pids and win32gui.GetWindowText(hwnd).startswith("OBS"):
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)   # 트레이에 숨은 창도 포함
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not any(psutil.pid_exists(p) for p in pids):
            time.sleep(2)
            return
        time.sleep(1)
    log.warning("OBS 가 정상 종료되지 않아 강제 종료합니다.")
    for pid in pids:
        try:
            psutil.Process(pid).kill()
        except Exception:
            pass
    time.sleep(3)


# ─────────────────────────────────────────────────────────────
#  윈도우 캡처 도구 (Win+Shift+R) — 실험적
#  캡처 도구 설정에서 '화면 녹화 자동 저장'을 켜 두어야 합니다.
# ─────────────────────────────────────────────────────────────
class SnippingRecorder:
    START_NAMES = ["시작", "Start"]
    STOP_NAMES = ["중지", "Stop"]

    def __init__(self, cfg: dict):
        folder = cfg.get("save_dir") or os.path.join(os.environ.get("USERPROFILE", ""), "Videos",
                                                     "Screen Recordings")
        self.save_dir = Path(folder)
        self.t0 = 0.0

    def prepare(self) -> None:
        log.info("캡처 도구 녹화 저장 폴더: %s", self.save_dir)

    @staticmethod
    def _find_button(names: list[str], timeout: float = 10):
        from pywinauto import Desktop

        from .winutil import proc_name

        deadline = time.time() + timeout
        while time.time() < deadline:
            for w in Desktop(backend="uia").windows():
                try:
                    if proc_name(w.process_id()).lower() != "snippingtool.exe":
                        continue
                    for b in w.descendants(control_type="Button"):
                        if b.window_text().strip() in names:
                            return b
                except Exception:
                    continue
            time.sleep(0.5)
        return None

    def start(self) -> None:
        from . import winutil

        self.t0 = time.time() - 1
        winutil.press("win", "shift", "r")
        time.sleep(2.5)
        w, h = winutil.screen_size()
        winutil.mouse_drag(0, 0, w - 1, h - 1)
        time.sleep(1.5)
        btn = self._find_button(self.START_NAMES)
        if not btn:
            raise RecorderError("캡처 도구의 [시작] 버튼을 찾지 못했습니다.")
        btn.click_input()
        winutil.park_cursor()
        time.sleep(4)  # 3초 카운트다운
        log.info("● 녹화 시작 (캡처 도구)")

    def stop(self) -> Path:
        btn = self._find_button(self.STOP_NAMES)
        if not btn:
            raise RecorderError("캡처 도구의 [중지] 버튼을 찾지 못했습니다.")
        btn.click_input()
        log.info("■ 녹화 중지 (캡처 도구)")
        deadline = time.time() + 120
        path = None
        while time.time() < deadline and not path:
            time.sleep(2)
            path = newest_file(self.save_dir, self.t0)
        if not path:
            raise RecorderError(
                f"녹화 파일이 {self.save_dir} 에 저장되지 않았습니다. "
                "캡처 도구 설정에서 '화면 녹화 자동 저장'을 켜 주세요.")
        wait_until_stable(path)
        self._close_preview()
        return path

    @staticmethod
    def _close_preview() -> None:
        from . import winutil

        for w in winutil.list_windows():
            if w.proc.lower() == "snippingtool.exe" and w.area > 0:
                winutil.close_window(w.hwnd)

    def abort(self) -> Path | None:
        try:
            return self.stop()
        except Exception as e:
            log.warning("녹화 중지 실패: %s", e)
            return None


def make_recorder(cfg: dict):
    kind = (cfg.get("type") or "obs").lower()
    if kind == "obs":
        return ObsRecorder(cfg.get("obs", {}))
    if kind == "snipping":
        return SnippingRecorder(cfg.get("snipping", {}))
    raise ValueError(f"recorder.type 은 obs 또는 snipping 이어야 합니다: {kind}")
