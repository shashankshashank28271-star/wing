import xml.etree.ElementTree as ET
import requests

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
    print(f"[News] {audio}")


def get_top_headlines() -> list[str]:
    # 1. Try NewsAPI if a real key is present
    api_key = "yourapikey"
    if api_key != "yourapikey":
        try:
            url = f"https://newsapi.org/v2/top-headlines?sources=the-times-of-india&apiKey={api_key}"
            resp = requests.get(url, timeout=5)
            if resp.status_code == 200:
                arts = resp.json().get("articles", [])
                return [a["title"] for a in arts if a.get("title")]
        except Exception:
            pass

    # 2. Resilient live RSS fallback for The Times of India top stories
    rss_urls = [
        "https://timesofindia.indiatimes.com/rssfeedstopstories.cms",
        "https://news.google.com/rss/search?q=Times+of+India+top+news&hl=en-IN&gl=IN&ceid=IN:en",
    ]
    for url in rss_urls:
        try:
            resp = requests.get(url, timeout=6, headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code == 200:
                root = ET.fromstring(resp.content)
                titles = []
                for item in root.findall(".//item")[:5]:
                    title_elem = item.find("title")
                    if title_elem is not None and title_elem.text:
                        titles.append(title_elem.text.strip())
                if titles:
                    return titles
        except Exception:
            continue

    return ["Unable to connect to live news service right now."]


def speak_news():
    headlines = get_top_headlines()
    speak("Source: The Times Of India")
    speak("Today's Headlines are:")
    for idx, title in enumerate(headlines):
        print(f"{idx + 1}. {title}")
        speak(title)
        if idx < len(headlines) - 1:
            speak("Moving to the next headline.")
    speak("These were the top headlines. Have a nice day, Sir.")


def getNewsUrl() -> str:
    return "https://timesofindia.indiatimes.com"


if __name__ == "__main__":
    speak_news()
