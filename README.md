# osu!Lazer Presence

Windows system-tray app that displays detailed **osu!lazer** gameplay information in **Discord Rich Presence**.

## Features

- **Live Discord Rich Presence** for osu!lazer.
- **Gameplay information:** current beatmap and difficulty, active mods, full-map star rating, combo, accuracy, PP, and SS/SSH rank.

## Update frequency

- The app checks its worker loop about every **0.20 seconds**.
- It receives gameplay updates through the WebSocket and polls the HTTP snapshot as a fallback about every **0.75 seconds**.
- Changed Discord activity is sent about every **4 seconds** at most.

## Requirements

- Windows 10/11.
- osu!lazer.
- Discord desktop app with Activity Status enabled.

## Tray menu

Right-click the icon to open the menu:

- **Enable Rich Presence** — turns Discord activity on or off.
- **Reconnect** — reconnects to Discord and the tosu data feed.
- **Start with Windows**
- **Exit**

## Third-party software and acknowledgements

- [tosu](https://github.com/tosuapp/tosu) provides the local osu!lazer gameplay data. It is downloaded from the official GitHub Releases and is licensed separately under LGPL-3.0.
- [osu!lazer](https://github.com/ppy/osu) is the game this app reads data from.
- [Catboy beatmap search API](https://catboy.best/)
- [pystray](https://github.com/moses-palmer/pystray)
- [Pillow](https://python-pillow.org/) handles the app and tray icons.
- [pypresence](https://github.com/qwertyquerty/pypresence) connects to Discord Rich Presence.
- [websocket-client](https://github.com/websocket-client/websocket-client) connects to tosu's WebSocket API.

The feature ideas for state coverage were inspired by [InsaneSlay/osuPresence](https://github.com/InsaneSlay/osuPresence). This project is implemented independently and does not include that repository's source code.