# HestiaShot (parked)

A trimmed, keyed screen-capture service for Samsung Tizen TVs, plus the tools to install it from
the Obelisk (`sdb.py`, `tvshot.py`). Built for the measurement session in
[`docs/design/tv-screenshot.md`](../../docs/design/tv-screenshot.md) §7.

**Status: doesn't work on our TV.** On Tizen 10 the capture library needs `libtzcapturec.so`,
which the platform refuses to installable apps. Kept so the check can be re-run in one command if a
firmware update, or another TV, changes that.

Building needs a Samsung certificate for the target TV (author and distributor `.p12`, kept out of
git) and a random key in `HestiaShot/res/key.txt` (also out of git). Credit: the capture calls come
from TVShot (github.com/getuliobr/samsung-tv-remote, MIT) and HyperTizen.
