"""봇 상태 JSON(발송 이력·재시도 큐·최근 발송 제목)을 원격 bot-data와 합친 뒤 만료분을 정리한다.

여러 작업(heartbeat, news_monitor 백업, health_check)이 bot-data에 push해도 발송 이력이
유실되지 않도록, push 직전에 원격 값과 로컬 값을 합친다(로컬 우선 union).
scripts/bot_data.sh의 bot_data_push가 호출한다.

[2026-12-08] 합친 뒤 만료 항목을 정리한다. 전에는 union이 로컬에서 이미 지운 항목
  (발송이 끝난 대기 기사, 6시간 지난 제목)을 원격에서 되살려 파일이 끝없이 커졌다
  (실측: 6시간치여야 할 sent_titles.json 15.7MB, 비어 있어야 할 pending_articles.json 2.8MB).
  정리 기준은 news_collector.py의 저장·로드 규칙과 같다.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta

DATA = "data"
REMOTE = os.getenv("BOT_DATA_REMOTE", "origin/bot-data")
SENT_TTL_DAYS = 7          # news_collector.save_sent_cache 기본 ttl_days
MAX_SENT_CACHE = 10000     # news_collector.MAX_SENT_CACHE
PENDING_TTL_HOURS = 48     # news_collector.PENDING_TTL_HOURS
TITLE_WINDOW_HOURS = 6     # news_collector.DUP_TITLE_WINDOW_HOURS


def remote_json(path):
    """원격 bot-data의 해당 파일을 JSON으로 반환. 없거나 실패하면 None."""
    r = subprocess.run(["git", "show", f"{REMOTE}:{path}"], capture_output=True)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout.decode("utf-8"))
    except Exception:
        return None


def _ts(value):
    try:
        d = datetime.fromisoformat(value)
    except Exception:
        return None
    return d.replace(tzinfo=None) if d.tzinfo else d


def prune_sent(items, now):
    # 로더와 같이 시각을 못 읽는 항목은 남긴다(중복 발송 방지가 우선).
    cutoff = now - timedelta(days=SENT_TTL_DAYS)
    kept = {u: t for u, t in items.items() if (_ts(t) or now) > cutoff}
    if len(kept) > MAX_SENT_CACHE:
        kept = dict(sorted(kept.items(), key=lambda x: x[1], reverse=True)[:MAX_SENT_CACHE])
    return kept


def prune_pending(items, sent, now):
    cutoff = now - timedelta(hours=PENDING_TTL_HOURS)
    kept = {}
    for url, article in items.items():
        article = article or {}
        if url in sent or article.get("link") in sent:
            continue
        if (_ts(article.get("last_attempt", "")) or now) > cutoff:
            kept[url] = article
    return kept


def prune_titles(items, now):
    # 로더(load_sent_titles)와 같이 시각을 못 읽는 항목은 버린다.
    cutoff = now - timedelta(hours=TITLE_WINDOW_HOURS)
    kept = {}
    for key, meta in items.items():
        ts = _ts(meta if isinstance(meta, str) else (meta or {}).get("ts", ""))
        if ts and ts >= cutoff:
            kept[key] = meta
    return kept


def merge(path, key, prune):
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            local = json.load(f)
        remote = remote_json(path) or {}
        local_items = local.get(key) or {}
        remote_items = remote.get(key) or {}
        merged = prune({**remote_items, **local_items})  # local 우선 union 후 만료 정리
        local[key] = merged
        local["count"] = len(merged)
        if key == "url_timestamps":
            local["urls"] = list(merged)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(local, f, ensure_ascii=False, indent=2)
        print(f"Merged {path}: remote={len(remote_items)}, local={len(local_items)}, kept={len(merged)}")
    except Exception as e:
        print(f"Merge skipped ({path}): {e}", file=sys.stderr)


def main():
    now = datetime.now()
    sent_path = f"{DATA}/sent_articles_cache.json"
    merge(sent_path, "url_timestamps", lambda items: prune_sent(items, now))
    sent = set()
    try:
        with open(sent_path, "r", encoding="utf-8") as f:
            sent = set((json.load(f).get("url_timestamps") or {}))
    except Exception:
        pass
    merge(f"{DATA}/pending_articles.json", "queue", lambda items: prune_pending(items, sent, now))
    # 같은 사건 중복 차단용 최근 발송 제목 — 런이 바뀌어도 이어져야 사본이 새지 않는다
    merge(f"{DATA}/sent_titles.json", "titles", lambda items: prune_titles(items, now))


if __name__ == "__main__":
    main()
