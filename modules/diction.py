from difflib import get_close_matches
from pathlib import Path
import json

DATA_FILE = Path(__file__).resolve().parent / "data.json"
try:
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
except Exception:
    data = {}

_engine = None


def get_engine():
    global _engine
    if _engine is None:
        try:
            import pyttsx3
            _engine = pyttsx3.init()
            voices = _engine.getProperty("voices")
            if voices:
                _engine.setProperty("voice", voices[0].id)
        except Exception:
            _engine = None
    return _engine


def speak(audio: str) -> None:
    eng = get_engine()
    if eng:
        try:
            eng.say(audio)
            eng.runAndWait()
            return
        except Exception:
            pass
    print(f"[Diction] {audio}")


def takeCommand() -> str:
    try:
        import speech_recognition as sr
        r = sr.Recognizer()
        with sr.Microphone() as source:
            print("Listening...")
            r.pause_threshold = 1
            r.energy_threshold = 494
            r.adjust_for_ambient_noise(source, duration=1.5)
            audio = r.listen(source)
        print("Recognizing..")
        query = r.recognize_google(audio, language="en-in")
        print(f"User said: {query}\n")
        return query
    except Exception as e:
        print("Say that again please...", e)
        return "None"


def translate(word: str = "") -> str:
    if not word:
        word = takeCommand()
    word = word.lower().strip()
    if not word or word == "none":
        return "No word provided."

    if word in data:
        definition = data[word]
        if isinstance(definition, list):
            definition = "; ".join(definition)
        speak(str(definition))
        return str(definition)
    elif len(get_close_matches(word, data.keys())) > 0:
        x = get_close_matches(word, data.keys())[0]
        speak(f"Did you mean {x} instead?")
        ans = takeCommand().lower()
        if "yes" in ans:
            definition = data[x]
            if isinstance(definition, list):
                definition = "; ".join(definition)
            speak(str(definition))
            return str(definition)
        elif "no" in ans:
            msg = "Word doesn't exist. Please make sure you spelled it correctly."
            speak(msg)
            return msg
        else:
            msg = "I did not understand your entry."
            speak(msg)
            return msg
    else:
        msg = "Word doesn't exist. Please double check it."
        speak(msg)
        return msg


if __name__ == "__main__":
    translate("intelligence")
