"""
PhonePC Remote - PC Host Application (Python)
TeamViewer-style remote control host written in pure Python.

Usage:
    python main.py          (Runs modern Tkinter GUI host - Default)
    python main.py --cli    (Runs headless / terminal dashboard server)
    python main.py --tray   (GUI host that starts hidden in the notification area)
"""

import sys


def main():
    if "--cli" in sys.argv or "--headless" in sys.argv:
        import server
        return server.main()
    import gui_app
    return gui_app.main()


if __name__ == "__main__":
    sys.exit(main())
