#!/usr/bin/env bash
# Four legs by default. Renewal trials and single calibration pairs use two.
reserve_pair_budget() (
  local now="$1" size="$2" file="$APP_DIR/shadow-download.budget" previous=0 spent=0 day temp
  umask 077
  [[ "$now" =~ ^[1-9][0-9]{9}$ && ( "$size" == 8388608 || "$size" == 20971520 ) ]] || return 1
  day=$(((now+28800)/86400))
  (( (now+28800)%86400 < 86100 )) || return 1
  [[ ! -L "$file" && ! -L "$file.lock" ]] || return 1
  exec 7>>"$file.lock" || return 1
  flock -n 7 || return 1
  if [[ -e "$file" ]]; then
    [[ -f "$file" && "$(wc -c <"$file")" -le 24 ]] || return 1
    IFS=' ' read -r previous spent <"$file" || return 1
    [[ "$previous" =~ ^[1-9][0-9]{9}$ && "$spent" =~ ^(0|[1-9][0-9]{0,9})$ ]] || return 1
    cmp -s "$file" <(printf '%s %s\n' "$previous" "$spent") || return 1
    (( previous <= now && spent <= 1073741824 )) || return 1
    if (( (previous+28800)/86400 < day )); then spent=0; fi
  fi
  case "$#:${3-}:$size" in
    2::*) spent=$((spent+4*size)) ;;
    3:renew:20971520|3:calibrate:20971520) spent=$((spent+2*size)) ;;
    *) return 1 ;;
  esac
  (( spent <= 1073741824 )) || return 1
  temp="$(mktemp "$file.XXXXXX")" || return 1
  trap 'rm -f "$temp"' EXIT
  printf '%s %s\n' "$now" "$spent" >"$temp" && mv -f "$temp" "$file"
)
