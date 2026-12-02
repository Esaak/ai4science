#!/usr/bin/env bash
# Сценарий «генератор — критик» без участия человека.
#
#   bash scenario/run_scenario.sh                         # обычный запуск
#   bash scenario/run_scenario.sh --preflight             # проверка готовности, без вызова модели
#   tmux new -d -s hw3 'bash scenario/run_scenario.sh'    # запуск, который переживает обрыв связи
#   tmux attach -t hw3                                    # вернуться к сеансу
#
# Роли по очереди пишут на общую шину bus/: генератор — draft_N.md, критик — review_N.md.
# Журнал сценария — scenario/journal.log, реестр записей шины — bus/INDEX.md (с sha256).
# Состояние — scenario/state: прерванный сценарий при повторном запуске продолжается.
#
# Коды возврата:
#   0 — критик принял черновик;
#   1 — раунды исчерпаны, черновик отклонён (это содержательный итог, не сбой);
#   2 — технический сбой: роль упала, файл не появился, вердикт не распознан.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 2

MODEL="${MODEL:-deepseek}"
MAX_ROUNDS="${MAX_ROUNDS:-3}"
BUS=bus
LOG=scenario/journal.log
STATE=scenario/state
INDEX="$BUS/INDEX.md"
CSV=experiment/results/paired_errors.csv
TOOL=tool/figure_examples_mcp.py

mkdir -p "$BUS" scenario || exit 2
: >> "$LOG" || exit 2
if [ ! -f "$INDEX" ]; then
  printf '# Журнал шины\n\n| время | роль | файл | sha256 |\n|---|---|---|---|\n' > "$INDEX"
fi

log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" | tee -a "$LOG"; }

# Технический сбой: роль не отработала или шина испорчена. Отклонение критиком — не сбой.
fail() {
  log "ТЕХНИЧЕСКИЙ СБОЙ: $*"
  printf 'failed %s\n' "$*" > "$STATE"
  exit 2
}

# Запись на шину регистрируется с контрольной суммой: видно, кто и когда что написал.
register() {
  local role="$1" file="$2" sum
  [ -f "$file" ] || fail "роль «${role}» не записала $file"
  sum="$(shasum -a 256 "$file" | cut -c1-16)" || fail "не удалось посчитать хеш $file"
  printf '| %s | %s | %s | %s |\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$role" "$file" "$sum" >> "$INDEX"
  log "шина: ${role} → $file (sha256 $sum)"
}

# Роль отработала без ошибки: ненулевой код — технический сбой, а не отклонение.
run_role() {
  local name="$1" round="$2" output="$3" prompt log_file code
  [ -f "scenario/roles/$name.md" ] || fail "нет файла роли scenario/roles/$name.md"
  prompt="$(sed -e "s/{round}/$round/g" -e "s/{prev}/$((round - 1))/g" "scenario/roles/$name.md")" \
    || fail "не удалось подставить раунд в scenario/roles/$name.md"
  log_file="scenario/run_${name}_${round}.log"
  if [ -e "$output" ]; then
    mv -f -- "$output" "$output.previous" || fail "не удалось сохранить предыдущий $output"
  fi
  log "раунд $round: $name начал (журнал $log_file)"
  ai4science run --no-lean -m "$MODEL" "$prompt" > "$log_file" 2>&1
  code=$?
  if [ "$code" -ne 0 ]; then
    log "раунд $round: $name завершился с кодом $code, см. $log_file"
    fail "роль «${name}» в раунде $round завершилась с кодом $code"
  fi
  log "раунд $round: $name закончил"
  [ -s "$output" ] || fail "роль «${name}» не создала $output"
}

# Первая строка рецензии без CR — вердикт сравнивается точно.
verdict() {
  head -n 1 "$1" 2>/dev/null | tr -d '\r'
}

preflight() {
  local bad=0 f
  for f in scenario/task.md scenario/roles/generator.md scenario/roles/critic.md "$CSV" "$TOOL"; do
    if [ -f "$f" ]; then log "preflight: есть $f"; else log "preflight: НЕТ $f"; bad=1; fi
  done
  if command -v ai4science >/dev/null 2>&1; then
    log "preflight: ai4science найден"
  else
    log "preflight: ai4science не найден — вызовы модели не пройдут"; bad=1
  fi
  if python3 "$TOOL" --check "$CSV" >/dev/null 2>&1; then
    log "preflight: данные $CSV согласованы"
  else
    log "preflight: $CSV не прошёл проверку"; bad=1
  fi
  return "$bad"
}

if [ "${1:-}" = "--preflight" ]; then
  preflight
  exit $?
fi

case "$MAX_ROUNDS" in
  ''|*[!0-9]*) fail "MAX_ROUNDS должно быть целым числом, получено «${MAX_ROUNDS}»" ;;
esac
if [ "$MAX_ROUNDS" -lt 1 ]; then
  fail "MAX_ROUNDS должно быть не меньше 1"
fi
if [ "$MAX_ROUNDS" -gt 3 ]; then
  log "MAX_ROUNDS=$MAX_ROUNDS урезано до 3: прогон ограничен тремя раундами"
  MAX_ROUNDS=3
fi

round=1; step=generator
if [ -f "$STATE" ]; then
  read -r round step _ < "$STATE" || fail "не читается $STATE"
  if [ "$round" = done ]; then
    case "$step" in
      ''|*[!0-9]*) fail "испорчен $STATE: код завершения «${step}»" ;;
    esac
    log "сценарий уже завершён, код $step"
    exit "$step"
  fi
  case "$round" in
    ''|*[!0-9]*) fail "испорчен $STATE: раунд «${round}»" ;;
  esac
  log "продолжение после остановки: раунд $round, шаг $step"
else
  log "начало сценария: модель $MODEL, раундов не больше $MAX_ROUNDS"
fi

while [ "$round" -le "$MAX_ROUNDS" ]; do
  if [ "$step" = generator ]; then
    run_role generator "$round" "$BUS/draft_$round.md"
    register генератор "$BUS/draft_$round.md"
    step=critic
    printf '%s %s\n' "$round" "$step" > "$STATE"
  fi

  draft="$BUS/draft_$round.md"
  draft_hash="$(shasum -a 256 "$draft")" || fail "не удалось прочитать $draft"
  run_role critic "$round" "$BUS/review_$round.md"
  [ "$(shasum -a 256 "$draft")" = "$draft_hash" ] || fail "критик изменил $draft"
  register критик "$BUS/review_$round.md"

  v="$(verdict "$BUS/review_$round.md")"
  case "$v" in
    "ВЕРДИКТ: принято")
      log "итог: черновик принят в раунде $round"
      printf 'done 0 принято в раунде %s\n' "$round" > "$STATE"
      exit 0
      ;;
    "ВЕРДИКТ: отклонено")
      log "раунд $round: критик отклонил черновик"
      ;;
    *)
      fail "первая строка $BUS/review_$round.md не вердикт: «${v}»"
      ;;
  esac

  round=$((round + 1)); step=generator
  printf '%s %s\n' "$round" "$step" > "$STATE"
done

log "итог: $MAX_ROUNDS раунда(ов) исчерпаны, черновик не принят"
printf 'done 1 не принят за %s раундов\n' "$MAX_ROUNDS" > "$STATE"
exit 1
