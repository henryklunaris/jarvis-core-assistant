# "claude tmux" opens Claude Code where Core can reach it, plain "claude" is untouched. ~/.zshrc loads this
CORE_LINKED=${${(%):-%x}:A:h}

claude() {
  if [[ $1 != tmux ]]; then
    command claude "$@"
    return
  fi
  shift
  if ! whence -p tmux >/dev/null; then
    print -u2 'Core needs tmux for this: brew install tmux'
    return 1
  fi
  local word plain=
  for word in "$@"; do
    case $word in
      -p|--print|-v|--version|-h|--help|--settings|--settings=*|--tmux*|--bg|--background) plain=1 ;;
    esac
  done
  [[ $# -gt 0 && $1 != -* && $1 != *' '* ]] && plain=1  # "claude mcp", "claude update" and so on
  if [[ -n $plain || -n $TMUX || ! -t 0 || ! -t 1 ]]; then
    command claude "$@"
    return
  fi
  local chat="core-$$-$RANDOM"  # each chat gets its own tmux, so one can't touch another
  CORE_CHAT=$chat CORE_LINKED=$CORE_LINKED command tmux -L $chat -f "$CORE_LINKED/tmux.conf" \
    new-session "$(whence -p claude)" --settings "$CORE_LINKED/hooks.json" "$@"
}
