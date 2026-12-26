#!/bin/sh
# Links the chat on this tmux socket to Core, or unlinks it if it already was
file="$HOME/Library/Application Support/Core/linked chat"
mkdir -p "$(dirname "$file")"
old=$(cat "$file" 2>/dev/null)
[ -S "$old" ] && tmux -S "$old" set -gu @linked 2>/dev/null
if [ "$old" = "$1" ]; then
  : > "$file"
else
  printf %s "$1" > "$file"
  tmux -S "$1" set -g @linked 1
fi
exit 0
