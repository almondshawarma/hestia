# HestiaShot: screenshots of the living-room TV

A small service that runs on the Samsung TV (Developer Mode) and answers one keyed screenshot at a
time, plus the tools to build and install it from the Obelisk (`sdb.py`, `tvshot.py`). Design and
results: [`docs/design/tv-screenshot.md`](../../docs/design/tv-screenshot.md).

**Status (2026-12-05): works on our TV** (Tizen 10.0). `screen` mode returns the whole screen,
menus and apps included, in a median 0.13 s over the network. It is 720×540, the capture hardware's
limit, so it's squashed horizontally from 16:9; the gateway stretches it back. Reach it through
the gateway's `POST /screenshot` or the MCP's `tv_screenshot`, never directly: the gateway holds
the key, checks who's asking and logs it.

## The one thing that made it work

Sign the package with a Samsung **Partner**-privilege distributor certificate (Tizen Studio
Certificate Manager → Samsung → TV → privilege *Partner*, this TV's DUID). With *Public*, the
package installs but every capture fails: the capture libraries can't load `libtzcapturec.so`
(`Operation not permitted`). The SDK's default certificate doesn't install at all on Tizen 10.

## Build and install (from the Obelisk)

Needs the author and Partner distributor `.p12` and their passwords (never in git), a random key in
`HestiaShot/res/key.txt` (never in git), and Developer Mode on the TV with the Obelisk as host.
The session script builds in the `mcr.microsoft.com/dotnet/sdk:8.0` container with
`-p:AuthorPath -p:AuthorPass -p:DistributorPath -p:DistributorPass`, then:

```
python3 tvshot.py install HestiaShot/bin/Release/tizen90/io.github.hestia.shot-1.0.0.tpk
python3 tvshot.py shot out.png screen       # or ui (the app/menu layer, PNG), video
python3 tvshot.py uninstall
```

A firmware update can turn Developer Mode off and delete installed apps: turn it back on and reinstall.

## Credits

This exists because other people did the hard part and published it:

- **TVShot** by Getulio ([getuliobr/samsung-tv-remote](https://github.com/getuliobr/samsung-tv-remote), MIT):
  the idea of a capture service on the TV, the sdb install flow (`sdb.py` follows its client), and
  the `secvideo_api_capture_screen` entry point.
- **TizenAmbilight** by Ritwick Verma ([RitwickVerma/TizenAmbilight](https://github.com/RitwickVerma/TizenAmbilight), MIT):
  the finding that capture needs a Partner certificate, and the struct layouts for
  `dc_request_capture_to_file_sync` and `secvideo_api_capture_video_main`, recovered from Samsung's
  libraries and proven on 2025 sets. Our `ui` and `video` modes use their offsets.
- **HyperTizen** by reisxd ([reisxd/HyperTizen](https://github.com/reisxd/HyperTizen), GPL-3.0):
  where these capture entry points were first found. No HyperTizen code is used here.

The MIT notices for the first two are in [`NOTICE`](NOTICE).
