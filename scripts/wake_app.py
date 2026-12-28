"""웹 앱(Streamlit Community Cloud)이 잠들지 않도록 실제 브라우저로 접속한다.

[2026-12-28] Community Cloud는 12시간 동안 접속이 없는 앱을 재운다(공식 문서 'App hibernation').
  단순 HTTP 호출(cron-job.org 등)은 303으로 인증 페이지에 넘겨질 뿐 접속으로 치지 않는다(실측).
  그래서 헤드리스 크롬으로 앱을 열어 실제 세션을 만들고, 잠들어 있으면 깨우기 버튼을 누른다.
  하트비트 루프가 4시간마다 백그라운드로 실행한다(.github/workflows/heartbeat.yml).

결과는 한 줄로 출력한다: 정상(깨어 있음) / 잠들어 있어 깨움 / 실패. 실패해도 종료 코드는 0
(하트비트 수집을 방해하지 않기 위함). 로그인은 하지 않는다(로그인 화면까지만 열어도 세션이 생긴다).
"""
import os
import re
import sys
import time

APP_URL = os.getenv("APP_URL", "https://poscointlwh.streamlit.app/")
TITLE_MARK = os.getenv("APP_TITLE_MARK", "P-IRIS")   # 앱이 뜨면 탭 제목이 'P-IRIS · Streamlit'
LOAD_TIMEOUT = int(os.getenv("WAKE_LOAD_TIMEOUT", "300"))  # 깨어나는 데 걸리는 최대 대기(초)
STAY_SECONDS = 20                                      # 세션이 확실히 잡히도록 머무는 시간
WAKE_BUTTON = re.compile(r"get this app back up", re.I)


def log(msg):
    print(f"[WAKE] {msg}", flush=True)


def app_loaded(page):
    try:
        return TITLE_MARK in page.title()
    except Exception:
        return False


def click_wake_button(page):
    button = page.get_by_role("button", name=WAKE_BUTTON)
    if button.count() and button.first.is_visible():
        button.first.click()
        return True
    return False


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log("실패: playwright 미설치")
        return
    started = time.time()
    woke = False
    with sync_playwright() as p:
        try:
            # 로컬 시험용: WAKE_BROWSER_CHANNEL=chrome 이면 설치된 크롬을 쓴다(러너는 번들 크로미움)
            browser = p.chromium.launch(headless=True, channel=os.getenv("WAKE_BROWSER_CHANNEL") or None)
        except Exception as e:
            log(f"실패: 브라우저 실행 불가 ({type(e).__name__})")
            return
        try:
            page = browser.new_page()
            page.goto(APP_URL, wait_until="domcontentloaded", timeout=60_000)
            deadline = time.time() + LOAD_TIMEOUT
            next_reload = time.time() + 120
            while time.time() < deadline and not app_loaded(page):
                if click_wake_button(page):
                    woke = True
                    log("잠든 앱 발견 - 깨우기 버튼 누름")
                # '생각보다 오래 걸린다' 화면에서 멈추는 경우가 있어 2분마다 새로고침
                if time.time() > next_reload:
                    page.reload(wait_until="domcontentloaded", timeout=60_000)
                    next_reload = time.time() + 120
                page.wait_for_timeout(3_000)
            if not app_loaded(page):
                log(f"실패: {LOAD_TIMEOUT}초 안에 앱이 뜨지 않음 (화면 제목: {page.title()!r})")
                return
            page.wait_for_timeout(STAY_SECONDS * 1000)
            took = int(time.time() - started)
            log(f"{'잠들어 있어 깨움' if woke else '정상(깨어 있음)'} - {took}초")
        except Exception as e:
            log(f"실패: {type(e).__name__}: {e}")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
    sys.exit(0)
