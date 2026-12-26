"""Build the app bundle in alias mode, it runs the code straight from this folder: python setup.py py2app -A"""
from setuptools import setup

APP_NAME = "Core"

setup(
    name=APP_NAME,
    app=["app.py"],
    options={"py2app": {
        "argv_emulation": False,
        "iconfile": "assets/core.icns",
        "plist": {
            "CFBundleName": APP_NAME,
            "CFBundleDisplayName": APP_NAME,
            "CFBundleIdentifier": "com.lunaris.core",
            "CFBundleShortVersionString": "0.2",
            "LSUIElement": False,
            "NSHighResolutionCapable": True,
            "NSMicrophoneUsageDescription": "Core listens for your commands and conversations.",
            "NSAppleEventsUsageDescription": "Core controls Spotify, volume and dark mode for you.",
        },
    }},
    setup_requires=["py2app"],
)
