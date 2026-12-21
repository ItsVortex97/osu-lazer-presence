# osu!Lazer Presence

Windows system-tray app that displays detailed **osu!lazer** gameplay information in **Discord Rich Presence**.

## Features

- **Live Discord Rich Presence** for osu!lazer.
- **Gameplay information:** current beatmap and difficulty, active mods, full-map star rating, combo, accuracy, PP, and SS/SSH rank.
- **Download map button**: Appears under the Discord activity whenever a map is loaded and links directly to the exact difficulty currently selected or played. Local-only maps without a public beatmap ID cannot have a website link. The button is not visible to you, but other users viewing your Discord profile can see and click it.
- **Start with Windows:** optional startup entry managed from the tray menu.

## Update frequency

- The app checks its worker loop about every **0.20 seconds**.
- It receives gameplay updates through the WebSocket and polls the HTTP snapshot as a fallback about every **0.75 seconds**.
- Changed Discord activity is sent about every **4 seconds** at most.

## Requirements

- Windows 10 or Windows 11.
- osu!lazer.
- Discord desktop app.

**Python is not required** to run the released `.exe`. Python and the packages below are only needed if you are building the app from source.

## Tray menu

- **Enable Rich Presence** — turns Discord activity on or off.
- **Reconnect** — reconnects to Discord and the tosu data feed.
- **Start with Windows** — adds or removes the app from the current Windows user's startup entries.
- **Exit** — closes the tray app and stops tosu if this app launched it.

## Third-party software and acknowledgements

- [tosu](https://github.com/tosuapp/tosu) provides the local osu!lazer gameplay data. It is downloaded from the official GitHub Releases and is licensed separately under LGPL-3.0.
- [osu!lazer](https://github.com/ppy/osu) is the game this app reads data from.
- [Catboy beatmap search API](https://catboy.best/) is used only by the basic window-title fallback when live tosu data is unavailable.
- [pystray](https://github.com/moses-palmer/pystray) provides the Windows notification-area icon and menu.
- [Pillow](https://python-pillow.org/) handles the app and tray icons.
- [pypresence](https://github.com/qwertyquerty/pypresence) connects to Discord Rich Presence.
- [websocket-client](https://github.com/websocket-client/websocket-client) connects to tosu's WebSocket API.

## License

This project is not distributed under an open-source license. All rights are reserved.

You may view the source code, but copying, modifying, or redistributing this project requires my prior written permission.

Third-party components remain subject to their respective licenses.