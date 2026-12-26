"""Your API keys, from .env or the Keychain. Read them as keys.FISH, so a new one saved in the Keys tab is used straight away."""
from secrets_store import get_secret


def reload():
    global TYPESAFE, FISH, OPENROUTER, OPENAI
    TYPESAFE = get_secret("TYPESAFE_API_KEY")
    FISH = get_secret("FISH_AUDIO_API_KEY")
    OPENROUTER = get_secret("OPENROUTER_API_KEY")
    OPENAI = get_secret("OPENAI_API_KEY")


reload()
