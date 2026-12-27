"""인줌 강의 자동 녹화기.

사용법
  python run.py                    차시 목록 확인 후 녹화 시작
  python run.py --list             차시 목록만 보기
  python run.py --only 1-5,8       해당 번호만 녹화
  python run.py --include-completed / --skip-completed
  python run.py --redo             이미 녹화한 차시도 다시 녹화
  python run.py --probe            목록 인식 결과와 목록 창 구조 저장 (문제 확인용)
  python run.py --probe-player 3   3번 차시를 녹화 없이 열어 재생 창 구조 확인
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime

from recorder.config import ROOT, load_config


VERSION = "2026.12-macro"


def setup_logging() -> None:
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    fh = logging.FileHandler(logs / f"run_{datetime.now():%Y%m%d}.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(sh)
    root.addHandler(fh)


def parse_range(text: str, maximum: int) -> set[int]:
    nums: set[int] = set()
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            nums.update(range(int(a or 1), int(b or maximum) + 1))
        else:
            nums.add(int(part))
    return nums


def print_lessons(lessons, progress) -> None:
    print()
    print(" 번호  사이트  녹화   시청시간    제목")
    section = None
    for l in lessons:
        if l.section != section:
            section = l.section
            print(f"\n ■ {section or '(주차 없음)'}")
        site = "완료" if l.completed else "-"
        st = progress.data.get(l.key, {}).get("status")
        mine = {"done": "완료", "failed": "실패"}.get(st, "-")
        tm = f"{l.watched}/{l.total}분" if l.total else ""
        print(f" {l.number:>4}  {site:<4}  {mine:<4}  {tm:<10}  {l.title}")
    print()


def choose(lessons, progress, cfg, args) -> list:
    lcfg = cfg.get("lessons", {})
    skip_completed = lcfg.get("skip_completed", True)
    if args.include_completed:
        skip_completed = False
    if args.skip_completed:
        skip_completed = True
    only = parse_range(args.only, len(lessons)) if args.only else None

    print_lessons(lessons, progress)
    ask = lcfg.get("ask_on_start", True) and not args.yes
    if ask:
        cur = "건너뜀" if skip_completed else "녹화함"
        ans = input(f"사이트에서 '완료'로 표시된 차시: 현재 [{cur}]. 바꾸려면 y, 그대로면 Enter > ").strip().lower()
        if ans in ("y", "ㅛ", "yes"):
            skip_completed = not skip_completed
        if only is None:
            ans = input("녹화할 번호 (예: 1-5,8 / Enter = 전체) > ").strip()
            if ans:
                only = parse_range(ans, len(lessons))

    if only is not None:
        missing = sorted(n for n in only if not 1 <= n <= len(lessons))
        if missing:
            print(f"\n목록에 없는 번호라 뺐습니다: {', '.join(map(str, missing))} (번호는 1~{len(lessons)})")

    targets, site_done, recorded = [], [], []
    for l in lessons:
        if only is not None and l.number not in only:
            continue
        if skip_completed and l.completed:
            site_done.append(l)
            continue
        if not args.redo and progress.is_done(l.key):
            recorded.append(l)
            continue
        targets.append(l)

    if site_done:
        print(f"\n사이트에서 '완료'라 건너뛴 차시 {len(site_done)}개: "
              + ", ".join(str(l.number) for l in site_done))
        print("  → 이것도 녹화하려면 처음 질문에서 y 를 누르세요.")
    if recorded:
        print(f"\n이 프로그램으로 이미 녹화한 차시 {len(recorded)}개: "
              + ", ".join(str(l.number) for l in recorded))
        redo = False
        if ask:
            redo = input("  다시 녹화할까요? (y = 다시 녹화 / Enter = 건너뜀) > ").strip().lower() in ("y", "ㅛ", "yes")
        else:
            print("  → 다시 녹화하려면 --redo 를 붙여 실행하세요.")
        if redo:
            for l in recorded:
                progress.forget(l.key)
            targets = sorted(targets + recorded, key=lambda l: l.number)

    print(f"\n녹화 대상 {len(targets)}개 (완료 차시 {'건너뜀' if skip_completed else '포함'})")
    for l in targets:
        print(f"  {l.number:>3}. {l.full_title}")
    if targets and ask:
        print("\n※ 녹화가 진행되는 동안 마우스와 키보드를 건드리지 마세요.")
        input("시작하려면 Enter (취소: Ctrl+C) > ")
    return targets


def wait_for_list(cfg, console):
    """평소 크롬에서 차시 목록 화면을 찾는다. 없으면 사용자가 띄울 때까지 기다린다."""
    from recorder.chrome import find_list_window, launch_chrome

    lw = find_list_window(cfg)
    if lw:
        return lw
    launch_chrome(cfg)
    while True:
        print()
        print("평소 쓰는 크롬 창에서 로그인하고, 녹화할 강좌의 차시 목록 화면(학습하기 버튼이 보이는 화면)을 띄운 뒤")
        print("※ 크롬의 개발자 도구(F12)가 열려 있으면 닫아 주세요.")
        input("이 창으로 돌아와 Enter 를 누르세요 (그만두려면 Ctrl+C) > ")
        lw = find_list_window(cfg)
        if lw:
            return lw
        print("학습하기 버튼이 보이는 크롬 창을 찾지 못했습니다.")


def probe_list(lw) -> None:
    path = ROOT / "probe" / "list_window.txt"
    lw.dump(path)
    print("목록 창 구조 저장:", path)


def probe_player(lw, cfg, lessons, number: int) -> None:
    """녹화 없이 재생 창을 열어 구조를 확인하고 probe 폴더에 저장한다."""
    from recorder.pipeline import open_player

    lesson = next((l for l in lessons if l.number == number), None)
    if not lesson:
        print(f"{number}번 차시가 없습니다.")
        return
    print(f"\n'{lesson.full_title}' 을(를) 녹화 없이 엽니다. 마우스·키보드를 건드리지 마세요.")
    player = open_player(lesson, lw, cfg)
    folder = ROOT / "probe"
    time.sleep(3)
    player.dump(folder / "player_1_opened.txt")
    print("시작 버튼 찾는 중…")
    found = player.click_start()
    time.sleep(5)
    player.dump(folder / "player_2_after_start.txt")
    for i in range(6):
        for text, buttons in player.dialogs():
            print(f"  알림창: {text} / 버튼: {list(buttons)}")
        time.sleep(5)
    print(f"시작 버튼 {'누름' if found else '못 찾음'}. 구조 파일: {folder}")
    print("재생 창을 닫습니다.")
    player.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="인줌 강의 자동 녹화기")
    ap.add_argument("--config")
    ap.add_argument("--list", action="store_true", help="차시 목록만 보기")
    ap.add_argument("--only", help="녹화할 번호, 예: 1-5,8")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--include-completed", action="store_true", help="사이트 완료 차시도 녹화")
    g.add_argument("--skip-completed", action="store_true", help="사이트 완료 차시 건너뛰기")
    ap.add_argument("--redo", action="store_true", help="이미 녹화한 차시도 다시")
    ap.add_argument("-y", "--yes", action="store_true", help="묻지 않고 바로 시작")
    ap.add_argument("--probe", action="store_true", help="목록 창 구조를 probe 폴더에 저장")
    ap.add_argument("--probe-player", type=int, metavar="N", help="N번 차시를 녹화 없이 열어 재생 창 구조 확인")
    args = ap.parse_args()

    setup_logging()
    log = logging.getLogger("main")
    log.info("녹화기 버전: %s (평소 크롬 + 실제 마우스 클릭 방식)", VERSION)
    cfg = load_config(args.config)

    from recorder import winutil
    from recorder.capture import RecorderError, make_recorder
    from recorder.chrome import PlaybackBlocked
    from recorder.pipeline import run_all
    from recorder.state import Progress

    winutil.set_dpi_aware()
    console = winutil.console_window()       # 이 검은 창 (나중에 내리고 올리기용)
    out_dir = cfg.path(cfg.get("output_dir", "./recordings"))
    progress = Progress(out_dir / "progress.json")

    lw = wait_for_list(cfg, console)
    print("\n주차를 하나씩 펼치며 차시 목록을 읽습니다. 끝날 때까지 마우스·키보드를 건드리지 마세요.")
    lessons = lw.collect()
    winutil.focus(console)
    log.info("차시 %d개 인식", len(lessons))
    if not lessons:
        print("차시를 하나도 읽지 못했습니다. start.bat --probe 로 구조 파일을 만들어 보내 주세요.")
        if args.probe:
            probe_list(lw)
        return 1

    if args.list or args.probe:
        print_lessons(lessons, progress)
        if args.probe:
            for l in lessons:
                print(f"[{l.number}] 완료={l.completed}({l.how})  줄 글자: {l.row_text[:150]}")
            probe_list(lw)
        return 0
    if args.probe_player:
        probe_player(lw, cfg, lessons, args.probe_player)
        winutil.focus(console)
        return 0

    targets = choose(lessons, progress, cfg, args)
    if not targets:
        print("녹화할 차시가 없습니다.")
        return 0

    rec = make_recorder(cfg.get("recorder", {}))
    try:
        rec.prepare()
    except RecorderError as e:
        log.error("%s", e)
        return 1

    winutil.keep_awake(True)
    if cfg.get("minimize_console", True):
        winutil.minimize_window(console)     # 녹화 화면에 명령 창이 가리지 않게
    try:
        result = run_all(targets, lw, rec, cfg, progress)
    except PlaybackBlocked as e:
        log.error("플레이어가 재생을 거부했습니다: %s", e)
        log.error("크롬 개발자 도구(F12)나 녹화·캡처 관련 확장 프로그램이 켜져 있지 않은지 확인해 주세요.")
        log.error("플레이어의 보호 기능을 피해 가는 방법은 제공하지 않습니다.")
        return 2
    except KeyboardInterrupt:
        log.warning("사용자가 중단했습니다. 다시 실행하면 남은 차시부터 이어서 합니다.")
        return 130
    finally:
        winutil.keep_awake(False)
        winutil.restore_window(console)

    log.info("━━━ 끝: 성공 %d개, 실패 %d개 ━━━", len(result["done"]), len(result["failed"]))
    for t in result["failed"]:
        log.info("  실패: %s", t)
    log.info("저장 폴더: %s", out_dir)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n중단했습니다.")
        sys.exit(130)
