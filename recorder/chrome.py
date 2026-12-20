"""평소 쓰는 크롬을 '화면 읽기(UI Automation, 화면낭독기와 같은 방식)'와 실제 마우스·키보드로 조작.

개발자 도구(자동화 연결)를 쓰지 않으므로 영상 플레이어 입장에서는 사람이 쓰는 크롬과 같다.
  - 목록 창: 주차 펼치기, 차시 목록 읽기, [학습하기] 클릭
  - 재생 창(새 창): F11 전체화면, [시작] 클릭, 알림창(완료/이어보기) 처리, 종료 감지
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]
CLICKABLE = ("Button", "Hyperlink", "MenuItem", "ListItem")
DIALOG_ACCEPT = ["확인", "OK", "예", "나가기", "Leave"]
DIALOG_DISMISS = ["취소", "Cancel", "아니오", "아니요"]


class PlaybackBlocked(Exception):
    """플레이어가 재생을 거부함 → 전체 중단."""


class LessonError(Exception):
    pass


def norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


@dataclass
class Lesson:
    number: int
    section: str
    title: str
    row_text: str
    button: str
    watched: int | None = None
    total: int | None = None
    completed: bool = False
    how: str = ""
    key: str = ""
    ref: object = field(default=None, repr=False)   # 클릭할 화면 요소

    @property
    def full_title(self) -> str:
        return f"{self.section} {self.title}".strip()


# ─────────────────────────────────────────────────────────────
#  화면에서 읽은 요소 목록 → 주차·차시 (Windows 없이도 테스트 가능한 부분)
# ─────────────────────────────────────────────────────────────
def parse_items(items: list[tuple[str, str, object]], lcfg: dict) -> tuple[dict, list[str], list[Lesson]]:
    """items: 문서 순서대로 (종류, 이름, 요소).
    돌려줌: (주차 제목 → 누를 요소, 주차 순서, 차시 목록)"""
    study = lcfg.get("study_button_texts") or ["학습하기"]
    sec_re = re.compile(lcfg.get("section_pattern") or r"\(\s*\d+\s*주차\s*\)")
    time_re = re.compile(lcfg.get("time_pattern") or r"(\d+)\s*분\s*/\s*(\d+)\s*분")

    def is_study(name: str) -> bool:
        return any(name == s or (s in name and len(name) <= len(s) + 6) for s in study)

    def is_noise(t: str) -> bool:
        return not re.sub(r"[^\w가-힣]|\d+\s*(분|초|시간)|\d|_", "", t)

    heads: dict[str, object] = {}
    last_pos: dict[str, int] = {}
    lessons: list[Lesson] = []
    cur = ""
    pending: list[str] = []
    last_study = False
    for pos, (ctype, name, ref) in enumerate(items):
        name = norm(name)
        if not name:
            continue
        if sec_re.search(name) and len(name) < 80:
            title = name[sec_re.search(name).start():]                 # 앞에 붙은 글자 제거
            title = re.sub(r"[\W_]*\d+\s*분\W*$", "", title)          # 뒤의 '⏰ 194분' 제거
            title = re.sub(r"[^\w)]+$", "", title).strip()
            heads[title] = ref            # 같은 제목이 여러 번(메뉴 등)이면 마지막 것(본문)을 누름
            last_pos[title] = pos
            cur, pending, last_study = title, [], False
            continue
        if is_study(name):
            if last_study and ctype == "Text":   # 버튼 안의 글자
                continue
            if ctype in CLICKABLE or ctype == "Text":
                row = " ".join(pending)
                parts = [p for p in pending if not is_noise(p) and not time_re.search(p)]
                chapter = next((p for p in parts if re.fullmatch(r"\d+\s*차시", p)), "")
                rest = [p for p in parts if p != chapter]
                main = max(rest, key=len) if rest else ""
                title = f"{chapter} {main}".strip() or f"{len(lessons) + 1}번"
                m = time_re.search(row)
                lessons.append(Lesson(
                    number=0, section=cur, title=title, row_text=row, button=name, ref=ref,
                    watched=int(m.group(1)) if m else None, total=int(m.group(2)) if m else None))
                pending, last_study = [], True
                continue
        last_study = False
        pending.append(name)
    order = sorted(last_pos, key=last_pos.get)   # 본문에 나오는 순서 (메뉴 링크는 무시)
    return heads, order, lessons


def finish_lessons(lessons: list[Lesson], lcfg: dict) -> None:
    """번호·key 붙이고 완료 여부 판단."""
    patterns = [re.compile(p) for p in lcfg.get("completed_patterns", [])]
    ratio = float(lcfg.get("completed_time_ratio", 0.9))
    seen: dict[str, int] = {}
    for i, l in enumerate(lessons, 1):
        l.number = i
        k = f"{l.section} | {l.title}"
        seen[k] = seen.get(k, 0) + 1
        l.key = k if seen[k] == 1 else f"{k}#{seen[k]}"
        if any(p.search(l.row_text) for p in patterns):
            l.completed, l.how = True, "글자"
        elif l.total and l.watched is not None:
            l.completed, l.how = l.watched >= l.total * ratio, "시간"


# ─────────────────────────────────────────────────────────────
#  화면 읽기 (pywinauto UIA)
# ─────────────────────────────────────────────────────────────
def _desktop():
    from pywinauto import Desktop
    return Desktop(backend="uia")


def _wrap(info):
    from pywinauto.controls.uiawrapper import UIAWrapper
    return UIAWrapper(info)


def chrome_windows() -> list:
    """크롬 창들 (화면 맨 앞 창부터)."""
    from . import winutil
    return [w for w in winutil.list_windows()
            if w.proc.lower() == "chrome.exe" and w.title and w.area > 0 and w.cls.startswith("Chrome_WidgetWin")]


class UiaWindow:
    def __init__(self, hwnd: int):
        self.hwnd = hwnd

    @property
    def win(self):
        return _desktop().window(handle=self.hwnd).wrapper_object()

    def alive(self) -> bool:
        from . import winutil
        return winutil.window_alive(self.hwnd)

    def title(self) -> str:
        import win32gui
        try:
            return win32gui.GetWindowText(self.hwnd)
        except Exception:
            return ""

    def document(self, timeout: float = 10):
        """웹 페이지 내용(Document). 크롬은 처음 읽을 때 접근성 정보를 늦게 켤 수 있어 잠깐 재시도."""
        deadline = time.time() + timeout
        while True:
            try:
                docs = self.win.descendants(control_type="Document")
                docs = [d for d in docs if d.rectangle().width() > 0] or docs
                if docs:
                    return docs[0]
            except Exception as e:
                log.debug("문서 찾기 실패: %s", e)
            if time.time() >= deadline:
                return None
            time.sleep(1)

    def items(self, doc=None) -> list[tuple[str, str, object]]:
        """페이지 안의 요소들을 문서 순서대로 (종류, 이름, 요소정보)."""
        doc = doc or self.document()
        if doc is None:
            return []
        out = []
        for info in doc.element_info.descendants():
            try:
                out.append((info.control_type, info.name, info))
            except Exception:
                continue
        return out

    def click(self, info, method: str = "mouse") -> None:
        """요소 클릭. mouse = 실제 마우스 (기본), invoke = 화면 읽기 기능으로 누르기."""
        from . import winutil
        el = _wrap(info)
        winutil.focus(self.hwnd)
        try:
            el.iface_scroll_item.ScrollIntoView()
        except Exception:
            try:
                el.set_focus()
            except Exception:
                pass
        time.sleep(0.8)
        if method == "invoke":
            el.invoke()
            return
        r = el.rectangle()
        if r.width() <= 0 or r.height() <= 0:
            raise LessonError("누를 버튼이 화면에 보이지 않습니다")
        x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        log.debug("마우스 클릭 (%d, %d)", x, y)
        winutil.mouse_click(x, y)
        time.sleep(0.2)
        winutil.park_cursor()

    def dump(self, path: Path) -> None:
        """구조 확인용: 창 전체의 요소를 파일로 저장."""
        lines = []

        def walk(info, depth):
            if depth > 60:
                return
            try:
                r = info.rectangle
                lines.append(f"{'  ' * depth}[{info.control_type}] {norm(info.name)[:120]!r}  "
                             f"({r.left},{r.top},{r.right},{r.bottom})")
                for c in info.children():
                    walk(c, depth + 1)
            except Exception as e:
                lines.append(f"{'  ' * depth}(읽기 실패: {e})")

        walk(self.win.element_info, 0)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines), encoding="utf-8")

    # ── 알림창 (확인/취소 창) ───────────────────────────────
    def dialogs(self) -> list[tuple[str, dict]]:
        """페이지 밖(크롬이 띄운) 알림창들: [(글자, {버튼이름: 요소})]"""
        out = []
        try:
            win = self.win
            doc = self.document(timeout=0)
            inside = set()
            if doc is not None:
                for b in doc.descendants(control_type="Button"):
                    try:
                        inside.add(tuple(b.element_info.runtime_id))
                    except Exception:
                        pass
            groups: dict = {}
            for b in win.descendants(control_type="Button"):
                name = norm(b.window_text())
                if name not in DIALOG_ACCEPT + DIALOG_DISMISS:
                    continue
                if tuple(b.element_info.runtime_id) in inside:
                    continue
                # 버튼 위쪽으로 올라가며 글자가 있는 상자 찾기
                box, text = b, ""
                for _ in range(5):
                    box = box.parent()
                    if box is None:
                        break
                    texts = [norm(t.window_text()) for t in box.descendants(control_type="Text")]
                    text = " ".join(t for t in texts if t)
                    if text:
                        break
                key = tuple(box.element_info.runtime_id) if box is not None else id(b)
                g = groups.setdefault(key, [text, {}])
                g[1][name] = b
            out = [(t, btns) for t, btns in groups.values()]
        except Exception as e:
            log.debug("알림창 확인 실패: %s", e)
        return out

    def page_text(self, limit: int = 400) -> str:
        doc = self.document(timeout=0)
        if doc is None:
            return ""
        names = []
        for info in doc.element_info.descendants():
            try:
                n = norm(info.name)
            except Exception:
                continue
            if n:
                names.append(n)
            if len(names) >= limit:
                break
        return " ".join(names)


def press_dialog_button(buttons: dict, accept: bool) -> str | None:
    for name in (DIALOG_ACCEPT if accept else DIALOG_DISMISS):
        b = buttons.get(name)
        if b is None:
            continue
        try:
            b.invoke()
        except Exception:
            try:
                b.click_input()
            except Exception:
                continue
        return name
    return None


# ─────────────────────────────────────────────────────────────
#  목록 창
# ─────────────────────────────────────────────────────────────
class ListWindow(UiaWindow):
    def __init__(self, hwnd: int, cfg: dict):
        super().__init__(hwnd)
        self.lcfg = cfg.get("lessons", {})

    def read(self):
        return parse_items(self.items(), self.lcfg)

    def _section_lessons(self, title: str, timeout: float) -> list[Lesson]:
        deadline = time.time() + timeout
        while True:
            _, _, lessons = self.read()
            mine = [l for l in lessons if l.section == title]
            if mine:
                time.sleep(1)                 # 목록이 다 그려질 때까지 한 번 더
                _, _, lessons = self.read()
                return [l for l in lessons if l.section == title]
            if time.time() >= deadline:
                return []
            time.sleep(1)

    def expand(self, title: str) -> list[Lesson]:
        """주차를 눌러 펼치고 그 주차의 차시를 돌려준다."""
        mine = self._section_lessons(title, 0)
        if mine:
            return mine
        timeout = float(self.lcfg.get("section_open_timeout_sec", 8))
        for _ in range(2):           # 눌렀더니 오히려 접혔다면 한 번 더
            heads, _, _ = self.read()
            if title not in heads:
                return []
            self.click(heads[title])
            mine = self._section_lessons(title, timeout)
            if mine:
                return mine
        return []

    def collect(self) -> list[Lesson]:
        heads, order, lessons = self.read()
        if not order:
            result = lessons
        else:
            result = []
            for title in order:
                got = self.expand(title)
                log.info("  %s: %d개", title, len(got))
                result.extend(got)
        finish_lessons(result, self.lcfg)
        return result

    def locate(self, target: Lesson) -> Lesson | None:
        cands = self.expand(target.section) if target.section else self.read()[2]
        same = [l for l in cands if l.section == target.section and l.title == target.title]
        n = int(target.key.rsplit("#", 1)[1]) if "#" in target.key else 1
        if len(same) < n:
            return None
        found = same[n - 1]
        found.key, found.number, found.total = target.key, target.number, target.total
        return found

    def looks_like_list(self) -> bool:
        _, order, lessons = self.read()
        return bool(order or lessons)

    def go_back_to_list(self) -> None:
        """상세페이지 등으로 넘어갔으면 뒤로 가기(Alt+←)."""
        from . import winutil
        for _ in range(3):
            if self.looks_like_list():
                return
            log.info("목록 화면으로 돌아가기 (뒤로)")
            winutil.focus(self.hwnd)
            winutil.press("alt", "left")
            time.sleep(3)


def launch_chrome(cfg: dict) -> None:
    ccfg = cfg.get("chrome", {})
    if not ccfg.get("launch", True):
        return
    path = ccfg.get("path") or next((p for p in CHROME_PATHS if Path(p).exists()), "")
    if not path:
        log.warning("크롬을 찾지 못했습니다. 크롬을 직접 열어 주세요.")
        return
    url = ccfg.get("start_url") or "https://edu.inzeum.com/"
    # 평소 프로필 그대로 실행. 개발자 도구(원격 디버깅) 연결은 하지 않음.
    subprocess.Popen([path, "--force-renderer-accessibility", "--new-window", url])


def find_list_window(cfg: dict) -> ListWindow | None:
    """학습하기 버튼이 보이는 크롬 창을 찾는다 (맨 앞 창부터)."""
    hint = cfg.get("chrome", {}).get("list_title_hint", "학습방")
    wins = chrome_windows()
    wins.sort(key=lambda w: 0 if hint and hint in w.title else 1)   # 제목 힌트 우선, 그다음 화면 순서
    from . import winutil
    for w in wins:
        marks = winutil.automation_marks(w.pid)
        if marks:
            log.warning("자동화 모드로 켜진 크롬 창은 쓰지 않습니다: %s (%s)", w.title, ", ".join(marks))
            log.warning("  → 이 크롬 창을 모두 닫고, 평소처럼 연 크롬에서 다시 시작하세요.")
            continue
        lw = ListWindow(w.hwnd, cfg)
        if lw.looks_like_list():
            log.info("목록 창: %s (평소 크롬, 자동화 옵션 없음)", w.title)
            return lw
    return None


# ─────────────────────────────────────────────────────────────
#  재생 창
# ─────────────────────────────────────────────────────────────
class PlayerWindow(UiaWindow):
    def __init__(self, hwnd: int, pcfg: dict):
        super().__init__(hwnd)
        self.cfg = pcfg
        self.rules = [{**r, "_re": re.compile(r.get("match", ".*"))} for r in pcfg.get("dialogs", [])]
        self.blocked_re = re.compile(pcfg.get("blocked_pattern") or "허용되지 않은 환경|개발자 도구를 중지")
        self._handled: dict = {}

    def check_blocked(self) -> None:
        text = self.page_text()
        if self.blocked_re.search(text):
            raise PlaybackBlocked(text[:200])

    def handle_dialogs(self) -> str | None:
        """규칙대로 알림창을 처리. 종료 규칙에 걸리면 'end'."""
        result = None
        for text, buttons in self.dialogs():
            rule = next((r for r in self.rules if r["_re"].search(text)), {})
            answer = rule.get("answer", "accept")
            log.info("알림창: %s → %s", text or "(글자 없음)", "확인" if answer == "accept" else "취소")
            if rule.get("action") == "error":
                raise PlaybackBlocked(text)
            press_dialog_button(buttons, answer == "accept")
            if rule.get("action") == "end":
                result = "end"
        return result

    def fullscreen(self) -> None:
        from . import winutil
        mode = self.cfg.get("window_mode", "f11")
        winutil.focus(self.hwnd)
        if mode == "f11":
            winutil.press("F11")
            log.info("전체화면 (F11)")
        elif mode == "maximize":
            winutil.maximize(self.hwnd)
        winutil.park_cursor()
        time.sleep(float(self.cfg.get("fullscreen_settle_sec", 4)))
        w = next((x for x in winutil.list_windows() if x.hwnd == self.hwnd), None)
        if mode == "f11" and w and not w.covers_screen():
            log.warning("전체화면이 확인되지 않습니다 (창 크기 %dx%d)", w.width, w.height)

    def click_start(self) -> bool:
        texts = self.cfg.get("start_button_texts") or ["시작"]
        deadline = time.time() + float(self.cfg.get("start_button_timeout_sec", 20))
        while time.time() < deadline and self.alive():
            self.handle_dialogs()
            self.check_blocked()
            doc = self.document(timeout=2)
            if doc is not None:
                items = [(c, norm(n), i) for c, n, i in self.items(doc)]
                # 1순위: 버튼/링크,  2순위: 글자가 정확히 같은 글자·그림
                for want in texts:
                    hit = next((i for c, n, i in items if c in CLICKABLE
                                and (n == want or (want in n and len(n) <= len(want) + 4))), None) \
                        or next((i for c, n, i in items if c in ("Text", "Image") and n == want), None)
                    if hit is not None:
                        log.info("'%s' 버튼 클릭 → 재생 시작", want)
                        self.click(hit)
                        return True
            time.sleep(1)
        log.warning("시작 버튼을 찾지 못했습니다 (자동 재생으로 보고 계속 진행)")
        return False

    def wait_finish(self, max_sec: float, expected_sec: float | None) -> str:
        """'end'(완료 알림) / 'closed'(창 닫힘) / 'time'(예상 시간 경과) / 'timeout'"""
        from . import winutil
        start = time.time()
        last_report = start
        margin = float(self.cfg.get("end_margin_sec", 180))
        interval = float(self.cfg.get("poll_sec", 3))
        while True:
            time.sleep(interval)
            if not self.alive():
                return "closed"
            if self.handle_dialogs() == "end":
                return "end"
            now = time.time()
            if expected_sec and now - start > expected_sec + margin:
                # 알림창을 못 읽은 경우 대비: 기본 선택인 [확인]을 Enter 로 누름
                log.info("예상 재생 시간이 지나 Enter 로 마무리합니다")
                winutil.focus(self.hwnd)
                winutil.press("enter")
                time.sleep(3)
                return "time"
            if now - start > max_sec:
                return "timeout"
            if now - last_report >= 300:
                log.info("  녹화 중… %d분 경과", (now - start) // 60)
                last_report = now

    def close(self) -> None:
        from . import winutil
        if not self.alive():
            return
        log.info("재생 창 닫기")
        winutil.close_window(self.hwnd)
        for _ in range(10):
            time.sleep(1)
            if not self.alive():
                return
            try:
                self.handle_dialogs()        # '사이트에서 나가시겠습니까?' 등
            except PlaybackBlocked:
                pass
