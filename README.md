# Core

A voice assistant for your Mac. Say "Hey Core" or hold right Option, say a thing, it does it and answers back.

- **Jev** (TypeSafe) makes every decision in one call, about $0.00006 per request
- **Fish Audio Live 3** holds real conversations: it listens while it talks, so you can interrupt
- **Fish Audio S3 Pro** speaks the quick command replies, with emotion tags like `[chuckling]` and `[sighing]`
- **Whisper** (local, faster-whisper) turns your voice into text when using the command option
- **Your Claude or ChatGPT plan** can be the brain in conversations, so there's no extra bill for it. Or use Claude Haiku through OpenRouter, which also answers quick questions

**Mac only.** Works on macOS Sequoia and Tahoe. It controls the Mac through AppleScript and the Keychain, so it won't run on Windows or Linux.

## What it can do

Open, quit, hide, minimise or switch to apps, open a new browser tab or a website ("open youtube.com in Brave"), Mac volume up / down / mute / set, Spotify volume, play / pause / next / previous, dark mode, lock or sleep the Mac. Two things in one sentence work too: "pause Spotify and open Slack".

### Have a conversation

Click the character in the bottom right corner, or say "Hey Core, let's talk". Talk normally, interrupt whenever you like, and ask for any of the commands above along the way. Say goodbye or click again to stop. It also hangs up after a minute of silence. Pick the character (Core or Valet) and the voice in **Settings**.

Drag Core to move it, and right click it to minimise it, start transcribing, hide the words beside it or switch character. Say "transcribe" in the middle of a chat and the chat hangs up while you dictate, then picks up where it left off.

### Use your Claude or ChatGPT plan

Open the **Brain** tab, press **Connect** and pick a model under **Use**: Sonnet or Haiku on a Claude plan, or GPT-6 Luna on a ChatGPT plan. Core runs the official [Claude Code](https://code.claude.com/docs/en/setup) or [Codex](https://learn.chatgpt.com/docs/codex/cli) app on your Mac with your own login, and never sees your password. Chats count towards your plan's limits, and if it stops answering, Core uses OpenRouter for the rest of that chat.

### Talk to Claude Code without leaving your game

Link a Claude Code chat and what you dictate goes straight to it, whatever app is in front.

1. Install tmux (`brew install tmux`) and add this to `~/.zshrc`, with the path to this folder: `source /path/to/core/linked/claude.zsh`
2. Open a new terminal and type `claude tmux`. Click **Link to Core** at the top, or press Ctrl+]. Click it again to unlink.
3. Say "Hey Core, transcribe", talk, then "stop transcribing". It's typed into that chat and sent.

Core checks the chat is still open first. If it has closed, is asking you something, or has something half typed, nothing is sent and Core tells you. When Claude finishes, Core reads out a short summary, which you can turn off in **Settings**. Click Core or his speech bubble to cut it off. Claude's reply goes to OpenRouter for that summary. Only one chat is linked at a time, and only chats opened with `claude tmux` can be. Plain `claude` works like it always has.

### Write an email

Start a live chat and say "open Gmail in Brave and help me write an email". Core opens it, asks who it's to and what you want to say, then fills in the subject and message with proper line breaks. Ask for changes the same way, like "make it shorter" or "sign off with cheers". Core asks before clicking Send.

### Adding apps

Add, remove or fix apps in the **Apps** tab of the window, then restart Core. They're saved to `apps.json`, where you can also add a line by hand like `"notion": "Notion"` (the name you say, then the app's name in /Applications) and restart. For apps the transcriber gets wrong, use the longer form with a `heard_as` list:

```json
"claude_code": {"app": "Claude", "say": "Claude Code", "heard_as": ["cloud code", "clawed code"]}
```

Timers and reminders: "set a timer for 5 minutes", "remind me in 20 minutes to call Mum", "add 5 minutes", "how long is left?", "cancel the timer". Extra time goes on the one ending soonest. Each one counts down live in the window, and he tells you when it's done.

Dictation: say "Hey Core, transcribe" and Core lights up (a little waveform shows at the bottom of the screen if Core is hidden or minimised). Talk as long as you like, then say "Hey Core, stop transcribing" and the text is pasted where your cursor is (and left on the clipboard). It uses Fish Audio's `transcribe-2-pro`, which leaves out filler words and learns names from your dictionary. If Fish can't answer, `gpt-4o-mini-transcribe` takes over through your OpenAI or OpenRouter key. You can swap the two in **Settings**. Every dictation is saved to `~/Library/Application Support/Core/dictations.jsonl`. Say "Hey Core, paste that again" to paste the last one wherever your cursor is now.

The **Personality** tab changes how Core talks and what he knows about you. It saves to `personality.json`, which is gitignored.

Highlight some text in any app and say "Hey Core, translate this to Polish" or "rewrite this formally for my email to Sam", or just ask in a live chat. The new version replaces the old one, and Cmd+Z brings it back. If the text can't be edited, like on a web page, the new version goes on your clipboard. "What does this mean?" gets a spoken answer. The highlighted text goes to the brain you picked.

The **Memory** tab shows what you've asked him to remember, like "Hey Core, remember that I like my coffee black". Say "forget that" or use the tab to delete one. Memories live in a local Qdrant database in `~/Library/Application Support/Core/memory`, and a small model (about 64 MB, downloaded once) finds the ones that fit what you're asking.

Recordings of ignored phrases and failed dictations are deleted after 7 days, and so are old days in `core.log`. The Home page's totals are kept in `totals.json`. Change that under **Privacy**.

To fix words it gets wrong, open the **Dictionary** tab in the window: add a word and the ways it gets misheard, and it's used straight away. It saves to `vocabulary.json`, which is gitignored so your words stay private (`vocabulary.example.json` is the starter list).

**Local transcribing:** pick **Local, TinyASR** under **Settings > Transcribing** and dictation never leaves your Mac. TinyASR hears "Hey Core" and your commands too, so Whisper isn't loaded. It needs [Tiny Talk](https://github.com/henryklunaris/tiny-talk) set up in the folder next to Core's, with its transcriber built (`cargo build --release` in its `transcribe` folder). If it mishears one of Core's own phrases, add that to `local_words.json` and restart Core. Live chats still use Fish Audio.

**Inside apps:** with "Hey Core" or in a live chat, Core can also click, type, scroll and press a few keys in the app in front. Ask for things like "make a new folder called Holidays" or "search for lo-fi in Spotify". A glowing ring shows what he's about to click. He asks before anything that looks like sending, buying, posting or deleting, he can't use password boxes, and Terminal, System Settings and password managers are off limits. Say "stop" or click him to cancel. It works from the names apps give their buttons, so an app that doesn't label things well will be harder for him.

**Privacy note:** dictation and conversations are optional, and they're the two features that send your voice off your Mac. During a conversation, everything your mic hears goes to Fish Audio, and the text goes to Claude Haiku through OpenRouter, or to Anthropic or OpenAI if you use your plan. It's also written to `~/Library/Application Support/Core/core.log`. For dictation, the audio between "transcribe" and "stop transcribing" is uploaded to Fish Audio along with your dictionary words. It only goes to OpenAI, directly or through OpenRouter, if you pick that model or Fish can't answer. What you write in Personality is sent with your chats and questions, and so are any memories that fit what you asked. When you ask for something inside an app, the names and text showing in that window go to the brain you picked too. Replies from a linked Claude chat go to OpenRouter to be summed up. If you don't want your audio leaving your Mac, pick Local for dictation and don't use live chats. Everything else Core hears is transcribed on your Mac by Whisper, or by TinyASR with Local, and only the text of your commands after "Hey Core" is sent to TypeSafe, or to Claude Haiku through OpenRouter if TypeSafe isn't answering.

Anything that isn't a command ("who wrote Hamlet") goes to Claude Haiku via OpenRouter and gets spoken back, even if your conversations run on a plan.

## What you need

- A Mac
- Python 3 (tested on 3.14, see below if you don't have it)
- The Spotify desktop app, for the music commands
- Three API keys:
  - **TypeSafe (Jev):** [https://typesafe.ai](https://typesafe.ai)
  - **Fish Audio:** [https://fish.audio/?fpr=henryk](https://fish.audio/?fpr=henryk). Sign in, then create a key on the API keys page in your account. Command replies use the free `s3-pro-free` model. Conversations need API credit.
  - **OpenRouter:** [https://openrouter.ai](https://openrouter.ai), answers quick questions, and is the backup for conversations and dictation
  - **OpenAI (optional):** [https://platform.openai.com](https://platform.openai.com), sends backup dictation straight to OpenAI instead of through OpenRouter
- **Optional:** a Claude or ChatGPT plan with Claude Code or Codex installed, to run conversations on your plan

### Don't have Python?

Check in Terminal:

```bash
python3 --version
```

If that prints a version, you're set. If not, pick one:

- **Easiest:** download the macOS installer from [python.org/downloads](https://www.python.org/downloads/) and run it.
- **With Homebrew:** `brew install python`

## Setup

```bash
git clone <the link to this repo> core
cd core
python3.14 -m venv .venv   # 3.15 doesn't work yet, Whisper's packages aren't ready for it
.venv/bin/pip install -r requirements.txt
.venv/bin/python setup.py py2app -A
open "dist/Core.app"
```

The py2app line builds the app bundle in alias mode, so it runs the code straight from this folder. Build it once, and again only if you move the folder.

First launch:

1. The window opens on the **Keys** tab. Paste your keys and hit Save keys, they're saved in your Mac Keychain. Change them any time in the same tab.
2. Whisper downloads its `large-v3-turbo` model (about 1.6GB), one time. To use less memory, pick Small under **Settings > Hearing you**.
3. macOS will ask for **Microphone** access. Say yes. To use a different mic, pick it in the **Settings** tab.
4. Add "Core" (or your terminal, if you run from the terminal) under **System Settings > Privacy & Security > Accessibility**, or key presses are ignored.
5. The first time it quits an app or toggles dark mode you'll get an **Automation** prompt. Say yes.

The dot at the top turns mint when it's ready. The switch in the top right picks how you talk to it:

- **Hold Option:** hold right Option, talk, let go.
- **Hey Core:** always listening. Say "Hey Core, open Spotify" in one go, or say "Hey Core", wait for his reply, then give the command.

### Or let Claude Code set it up

Paste this into Claude Code with the repo link:

> Clone this repo and set it up on my Mac. Check Python 3 is installed and help me install it if not. Create a venv from requirements.txt, build the app with `python setup.py py2app -A`, then tell me which API keys I need, where to get them, and which macOS permissions to grant. Then open the app from the dist folder.

Use Claude Code (the terminal, or the Code tab in the desktop app). The chat side of Claude Desktop runs commands in a Linux sandbox, not on your Mac, so the Mac only packages fail there.

## Using the window

- **Minimise** with the yellow button or Cmd+M.
- **Close** hides the window but keeps it listening. Click the Dock icon to bring it back.
- **Keep on Top** in the Window menu (Cmd+T) keeps it above other apps. Off by default.
- **Quit** with Cmd+Q.

## Running from the terminal

Useful for seeing the Jev trace (every question, answer and confidence per turn):

```bash
.venv/bin/python assistant.py               # hold right Option mode, trace prints to the terminal
.venv/bin/python assistant.py --wake        # Hey Core mode, always listening
.venv/bin/python assistant.py --text "open spotify and turn it down"   # one turn, no mic
.venv/bin/python assistant.py --ui          # same as the app, but shows as "Python" in the Dock
```

Keys can also go in a `.env` file in this folder (`TYPESAFE_API_KEY`, `FISH_AUDIO_API_KEY`, `OPENROUTER_API_KEY`, `OPENAI_API_KEY`). A key in `.env` takes priority over the one saved in the Keychain.

## How it works

1. Audio is recorded while you hold right Option. In Hey Core mode the mic stays open, and each phrase is transcribed locally and only acted on if it starts with "Hey Core".
2. faster-whisper transcribes it locally for free, about half a second on Apple's graphics chip.
3. One Jev call asks every question at once (category, is it compound, target, which app, which action, volume level, and so on). The code ignores the answers that don't apply. This is the speculative fan-out pattern from the TypeSafe docs.
4. If Jev says the request is two things, a second Jev call asks the same questions twice, scoped to "the first action" and "the second action". No LLM needed to split.
5. The action runs as a one line `osascript` or shell command.
6. A scripted reply with emotion tags is picked at random and played. All scripted lines are pre-rendered into `cache/tts/` on first launch, so replies are instant. Only LLM answers are generated live.

Below 0.65 confidence it asks you to say it again, twice in a row and it gives up.

## What it costs

Talking to Core costs about $1 an hour, on top of your Claude or ChatGPT plan. Prices checked on 27 December 2026.

| What | Cost |
|---|---|
| Live conversations (Fish Live 3) | $1 per hour connected, silence included, so about 1.7 cents a minute |
| Conversation brain | Nothing extra on your Claude or ChatGPT plan, it counts towards your plan's limits. Through OpenRouter, Claude Haiku is $1 per million tokens in and $5 per million out |
| Dictation with Fish | 6 cents per hour of audio until 31 December 2026, then 16 cents |
| Dictation with OpenAI | About 18 cents per hour of audio |
| Commands (Jev) | About $0.00006 each, so 1,000 cost about 6 cents |
| Quick questions (Claude Haiku) | About $0.0002 each |
| Quick replies (Fish) | Free with `s3-pro-free`, under Fish's fair use rules. The paid `s3-pro` is $15 per million characters |
| Whisper, memory and timers | Free, they run on your Mac |

**A month of regular use is about $7.50,** plus your plan. That's 10 minutes of conversation and 30 minutes of dictation a day, with 50 commands and 10 questions, at Fish's January price.

OpenRouter adds a 5.5% fee when you buy credit by card (80 cents minimum). Check the current prices for [Fish Audio](https://docs.fish.audio/developer-guide/models-pricing/pricing-and-rate-limits), [OpenAI](https://developers.openai.com/api/docs/pricing) and [OpenRouter](https://openrouter.ai/anthropic/claude-haiku-4.5), they can change.

## Troubleshooting

- **Holding Option does nothing.** The app needs Accessibility access. Add it under System Settings > Privacy & Security > Accessibility, then quit and reopen it.
- **"401 Unauthorized" in the window.** One of your keys is wrong or expired. Re-paste it in the Keys tab. If you also have a `.env`, check the key there, because it wins over the Keychain.
- **The app won't open again.** It's probably still running with the window closed. Click its Dock icon, or quit it properly with Cmd+Q and open it again.
- **Checking what happened.** Every phrase it heard, what Jev decided and what he said is logged to `~/Library/Application Support/Core/core.log`.
- **It stopped controlling apps after a macOS update.** Updates can reset permissions. Check Microphone, Accessibility and Automation under Privacy & Security again.

## Files

- `assistant.py` runs everything: the microphone, "Hey Core", Whisper, and each request from start to finish
- `decisions.py` works out what a command means, with Jev. `ask()` is the one place to swap in something else
- `mac.py` what he can do on the Mac: apps, websites, volume, dark mode and Spotify
- `voice.py` his set replies, and saying them with Fish
- `timers.py` timers and reminders
- `logbook.py` the log, clearing old days, and the totals on the Home page
- `keys.py` the API keys while he's running
- `conversation.py` live conversations with Fish Live 3
- `brains.py` runs chats on your Claude or ChatGPT plan
- `character.py` and `assets/character.html` the character in the corner
- `apps.json` the apps Core can control
- `errand.py` runs a "Hey Core" request that needs steps inside an app
- `hands.py` clicking and typing inside apps, with its safety checks, and `halo.py` the glowing ring
- `selection.py` reads the text you've highlighted and swaps in the new version
- `paths.py` where dictations, recordings and the log are kept
- `memory.py` what you asked him to remember, and finding it again
- `personality.py` how he talks and what he knows about you
- `linked.py` and `linked/` send your dictation to a linked Claude Code chat and read back the answer
- `local.py` the Local setting, with `local_words.json` for the phrases TinyASR mishears
- `dictation.py` and `bubble.py` dictation and its waveform bubble, `vocabulary.example.json` its word fixes (copy to `vocabulary.json`)
- `theme.py` the window's colours, buttons, cards and info circles
- `assistant_ui.py` the window: status, mode switch, and the Home (stats), Dictionary, Apps, Dictation history, Privacy, Settings, Personality, Memory, Brain and Keys tabs
- `secrets_store.py` Keychain read / write
- `app.py` and `setup.py` the app bundle entry point and the py2app config, output lands in `dist/`
- `tests/` checks to run after changing something, see its README
- `assets/` the app icon, the character and the chimes

## Change the voice

`VOICE_ID` at the top of `voice.py`. Find voices at [https://fish.audio/?fpr=henryk](https://fish.audio/?fpr=henryk) open one and copy its ID from the page link. His replies re-render in the new voice automatically on the next launch.

## License

[MIT](LICENSE). Use it, change it and share it, just keep the copyright notice.
