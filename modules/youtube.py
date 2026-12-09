import os
from pathlib import Path
import subprocess
from sys import platform
import urllib.parse
import webbrowser


def get_browser_command() -> str | None:
    if platform == "win32":
        candidates = [
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        ]
        for p in candidates:
            if Path(p).exists():
                return p
    return None


def youtube(textToSearch: str) -> str:
    query = urllib.parse.quote(textToSearch.strip())
    url = f"https://www.youtube.com/results?search_query={query}"
    browser_exe = get_browser_command()
    if browser_exe:
        try:
            subprocess.Popen([browser_exe, url], shell=False)
            return url
        except Exception:
            pass

    webbrowser.open(url)
    return url


if __name__ == "__main__":
    youtube("JARVIS Iron Man theme")
