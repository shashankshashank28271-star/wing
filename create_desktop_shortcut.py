from pathlib import Path

import win32com.client


ROOT = Path(__file__).resolve().parent
DESKTOP = ROOT.parent


def main() -> None:
    shortcut_path = DESKTOP / "WING.lnk"
    shell = win32com.client.Dispatch("WScript.Shell")
    shortcut = shell.CreateShortcut(str(shortcut_path))
    shortcut.TargetPath = str(ROOT / "start_wing.bat")
    shortcut.WorkingDirectory = str(ROOT)
    shortcut.IconLocation = f"{ROOT / 'wing.ico'},0"
    shortcut.WindowStyle = 7
    shortcut.Save()
    print(f"Created WING shortcut: {shortcut_path}")


if __name__ == "__main__":
    main()
