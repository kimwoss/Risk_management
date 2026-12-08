# 봇 상태 데이터(bot-data 브랜치) 읽기/쓰기. 워크플로에서 `source scripts/bot_data.sh` 후 사용한다.
#
# [2026-12-08] 하트비트가 3분마다 data/의 발송 이력·기사 DB를 main에 커밋해 저장소가
#   8GB(커밋 6.2만 개)까지 커졌고, 웹 앱(Streamlit)이 잠에서 깰 때 한없이 걸렸다.
#   → 봇이 쓰는 파일은 main 밖의 bot-data 브랜치에 두고, 그 브랜치는 항상 부모 없는 커밋
#     1개로 덮어쓴다. 이력이 쌓이지 않으므로 저장소가 다시 커지지 않는다.
#   커밋 작성자 정보(git config user.name/email)는 호출하는 워크플로가 먼저 설정해야 한다.

BOT_DATA_BRANCH="${BOT_DATA_BRANCH:-bot-data}"
BOT_DATA_REF="refs/remotes/origin/$BOT_DATA_BRANCH"
BOT_DATA_FILES="data/news_monitor.csv data/sent_articles_cache.json data/pending_articles.json
data/sent_titles.json data/api_usage.json data/run_status.json data/daily_stats.json
data/monitoring_log.jsonl data/monitor_state.json data/system_status.json"

bot_data_fetch() {
  timeout 60 git fetch -q --no-tags --depth=1 origin "+refs/heads/$BOT_DATA_BRANCH:$BOT_DATA_REF"
}

# 원격 bot-data의 파일로 로컬 파일을 덮어쓴다. 인자가 없으면 전체 파일.
bot_data_pull() {
  local f
  bot_data_fetch || return 1
  for f in ${*:-$BOT_DATA_FILES}; do
    git cat-file -e "$BOT_DATA_REF:$f" 2>/dev/null || continue
    mkdir -p "$(dirname "$f")"
    git show "$BOT_DATA_REF:$f" > "$f.tmp" && mv "$f.tmp" "$f"
  done
}

# 인자로 준 파일만 최신 원격 bot-data 위에 덮어써 부모 없는 커밋 1개로 강제 push한다.
# 그 사이 다른 작업이 push했으면 lease가 거절하므로, 최신을 다시 받아 병합한 뒤 재시도한다.
bot_data_push() {
  local i old tree commit f idx="${RUNNER_TEMP:-/tmp}/bot-data.index"
  for i in 1 2 3; do
    bot_data_fetch || { echo "[bot-data] fetch 실패 (attempt $i)"; sleep $((i * 5)); continue; }
    old=$(git rev-parse "$BOT_DATA_REF")
    BOT_DATA_REMOTE="$BOT_DATA_REF" timeout 60 python3 scripts/merge_cache.py || echo "[bot-data] merge_cache 스킵"
    rm -f "$idx"
    GIT_INDEX_FILE="$idx" git read-tree "$old" || return 1
    for f in "$@"; do
      [ -f "$f" ] && { GIT_INDEX_FILE="$idx" git add -f -- "$f" || return 1; }
    done
    tree=$(GIT_INDEX_FILE="$idx" git write-tree) || return 1
    if [ "$tree" = "$(git rev-parse "$old^{tree}")" ]; then
      echo "[bot-data] 변경 없음 - push 생략"
      return 0
    fi
    commit=$(git commit-tree "$tree" -m "bot-data: $(date -u +'%Y-%m-%d %H:%M:%S UTC')") || return 1
    if timeout 60 git push -q --force-with-lease="refs/heads/$BOT_DATA_BRANCH:$old" origin "$commit:refs/heads/$BOT_DATA_BRANCH"; then
      git update-ref "$BOT_DATA_REF" "$commit"
      echo "[bot-data] push 완료"
      return 0
    fi
    echo "[bot-data] push 거절/실패 (attempt $i) - 최신 상태로 다시 병합"
    sleep $((i * 5))
  done
  return 1
}
