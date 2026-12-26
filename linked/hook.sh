#!/bin/sh
# Hands Claude's reply to Core, only while Core is waiting for one from this chat
dir="$HOME/Library/Application Support/Core/linked replies"
[ -n "$CORE_CHAT" ] && [ -e "$dir/$CORE_CHAT.waiting" ] || exit 0
umask 077
name="$dir/$CORE_CHAT.$(date +%s).$$"
cat > "$name.part" && mv "$name.part" "$name.json"
exit 0
