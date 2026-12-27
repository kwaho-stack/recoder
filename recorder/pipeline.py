"""차시 하나 녹화 / 전체 순서대로 녹화."""
from __future__ import annotations

import logging
import time
from pathlib import Path

from . import winutil
from .chrome import Lesson, LessonError, ListWindow, PlaybackBlocked, PlayerWindow, chrome_windows
from .files import move_recording
from .state import Progress

log = logging.getLogger(__name__)

__all__ = ["record_lesson", "run_all", "open_player", "LessonError", "PlaybackBlocked"]


def open_player(target: Lesson, lw: ListWindow, cfg) -> PlayerWindow:
    """[학습하기]를 눌러 새로 뜬 재생 창을 돌려준다. 안 뜨면 방법을 바꿔 다시 누른다."""
    lcfg, pcfg = cfg.get("lessons", {}), cfg.get("player", {})
    methods = lcfg.get("click_methods") or ["mouse", "invoke"]
    delay = float(lcfg.get("click_delay_sec", 2))
    for n, method in enumerate(methods, 1):
        lw.go_back_to_list()
        lesson = lw.locate(target)
        if lesson is None:
            raise LessonError("목록에서 차시를 찾지 못했습니다")
        time.sleep(delay * n)
        before = {w.hwnd for w in chrome_windows()}
        log.info("'%s' 클릭 (방법: %s)", lesson.button, method)
        lw.click(lesson.ref, method)
        deadline = time.time() + float(pcfg.get("appear_timeout_sec", 20))
        while time.time() < deadline:
            time.sleep(1)
            new = [w for w in chrome_windows() if w.hwnd not in before and w.hwnd != lw.hwnd]
            if new:
                w = max(new, key=lambda x: x.area)
                log.info("재생 창 열림: %s", w.title)
                time.sleep(2)
                return PlayerWindow(w.hwnd, pcfg)
        log.warning("재생 창이 열리지 않았습니다 → 다른 방법으로 다시 누릅니다")
    raise LessonError("학습하기를 눌러도 재생 창이 열리지 않았습니다")


def record_lesson(target: Lesson, lw: ListWindow, rec, cfg) -> tuple[Path, str]:
    pcfg, rcfg = cfg.get("player", {}), cfg.get("recorder", {})
    player = None
    recording = False
    ok = False
    try:
        player = open_player(target, lw, cfg)
        player.document(timeout=15)
        player.handle_dialogs()        # 열리자마자 뜨는 알림 (이어보기 등)
        player.check_blocked()

        player.fullscreen()            # F11
        winutil.park_cursor()

        rec.start()
        recording = True

        player.click_start()           # [시작]
        expected = target.total * 60 if target.total else None
        outcome = player.wait_finish(float(pcfg.get("max_minutes_per_lesson", 240)) * 60, expected)
        log.info("차시 종료 감지: %s", {"end": "완료 알림", "closed": "재생 창 닫힘",
                                    "time": "예상 시간 경과", "timeout": "최대 시간 초과"}.get(outcome, outcome))
        time.sleep(float(rcfg.get("tail_sec", 2)))
        path = rec.stop()
        recording = False
        ok = True
        return path, outcome
    finally:
        if recording:
            path = rec.abort()
            if path and path.exists() and not ok:
                log.info("중단된 녹화 파일: %s", path)
        if player is not None:
            player.close()
        winutil.focus(lw.hwnd)


def run_all(targets: list[Lesson], lw: ListWindow, rec, cfg, progress: Progress) -> dict:
    out_dir = cfg.path(cfg.get("output_dir", "./recordings"))
    gap = float(cfg.get("between_lessons_sec", 5))
    result = {"done": [], "failed": []}

    for i, target in enumerate(targets, 1):
        name = target.full_title
        log.info("━━━ [%d/%d] %03d. %s ━━━", i, len(targets), target.number, name)
        for attempt in (1, 2):
            try:
                path, outcome = record_lesson(target, lw, rec, cfg)
                dst = move_recording(path, out_dir, target.number, name)
                progress.mark(target.key, "done", file=str(dst), outcome=outcome)
                log.info("저장: %s", dst)
                result["done"].append(name)
                break
            except PlaybackBlocked:
                raise
            except Exception as e:
                log.error("실패 (%d번째 시도): %s", attempt, e)
                if attempt == 2:
                    progress.mark(target.key, "failed", reason=str(e)[:300])
                    result["failed"].append(name)
                else:
                    time.sleep(5)
        if i < len(targets):
            between = getattr(rec, "between", None)
            if between:
                try:
                    between()
                except Exception as e:
                    log.error("OBS 재시작 실패: %s — 다시 연결을 시도합니다.", e)
                    rec.prepare()
            time.sleep(gap)
    return result
