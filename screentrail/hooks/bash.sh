# screentrail bash hook: logs each command after it finishes.
# Commands starting with a space are not logged.
__strail_log="${SCREENTRAIL_HOME:-$HOME/.screentrail}/shell.log"
__strail_prompt() {
  local ec=$? h num cmd
  h=$(HISTTIMEFORMAT= builtin history 1)
  h="${h#"${h%%[![:space:]]*}"}"
  num="${h%%[[:space:]]*}"
  cmd="${h#"$num"}"; cmd="${cmd#  }"
  if [ -n "${__strail_last+x}" ] && [ "$num" != "$__strail_last" ] && [ -n "$cmd" ] \
     && [ "${cmd# }" = "$cmd" ]; then
    printf '%s\tbash\t%s\t\t%s\t%s\t%s\n' "$(date +%s)" "$ec" "$$" \
      "$(printf '%s' "$PWD" | base64 | tr -d '\n')" \
      "$(printf '%s' "$cmd" | base64 | tr -d '\n')" >> "$__strail_log" 2>/dev/null
  fi
  __strail_last="$num"
  return $ec
}
case ";${PROMPT_COMMAND};" in
  *";__strail_prompt;"*) ;;
  *) PROMPT_COMMAND="__strail_prompt${PROMPT_COMMAND:+;$PROMPT_COMMAND}" ;;
esac
