# screentrail zsh hook: logs each command with exit code and duration.
# Commands starting with a space are not logged.
zmodload zsh/datetime 2>/dev/null
typeset -g __strail_log="${SCREENTRAIL_HOME:-$HOME/.screentrail}/shell.log"
typeset -g __strail_cmd="" __strail_start=""
__strail_preexec() { __strail_cmd="$1"; __strail_start=$EPOCHREALTIME; }
__strail_precmd() {
  local ec=$?
  [[ -z "$__strail_cmd" || "$__strail_cmd" == " "* ]] && { __strail_cmd=""; return $ec; }
  local dur=$(( EPOCHREALTIME - __strail_start ))
  printf '%s\tzsh\t%s\t%.3f\t%s\t%s\t%s\n' "${EPOCHSECONDS}" "$ec" "$dur" "$$" \
    "$(printf '%s' "$PWD" | base64 | tr -d '\n')" \
    "$(printf '%s' "$__strail_cmd" | base64 | tr -d '\n')" >> "$__strail_log" 2>/dev/null
  __strail_cmd=""
  return $ec
}
autoload -Uz add-zsh-hook
add-zsh-hook preexec __strail_preexec
add-zsh-hook precmd __strail_precmd
