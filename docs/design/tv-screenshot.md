# TV screenshots: let a person (and their AI) see what the living-room TV shows

**Tier 2:** it captures a shared room's screen (privacy), installs third-party code on a shared
device, and adds a gateway endpoint that front-ends will build against. **Addendum to**
[`write-gateway.md`](write-gateway.md). **Reviewer (gate before the TV and the Obelisk):** Aman.
**Status:** drafted by Claude 2026-12-05. **Aman's decisions 2026-12-05:** anyone who can see the
living room may capture (they can already control the TV), every capture is logged, and the room
isn't told; the measurement session (§7) is approved. The rest is not yet reviewed.
Values marked **TBD (Qn)** come from the measurement session in §7.

> **Session result, 2026-12-05: A′ passes the gate, with a Partner certificate.** The set runs
> **Tizen 10.0**. Signed with a *Public* distributor certificate, every capture failed:
> `libtzcapturec.so: Operation not permitted`. Signed with a **Partner** certificate (issued by
> Samsung's own Certificate Manager for this TV's DUID; TizenAmbilight's finding), the same build
> captures the home screen and YouTube's search keyboard in a median 0.13 s. No sandbox bypass is
> involved. Playback isn't affected (Q4). Q5–Q9 are still open. See §7.
>
> **Wired, not deployed (2026-12-05):** the gateway's `POST /screenshot` and the MCP's
> `tv_screenshot` are built and tested against a fake capture service
> (`gateway/tests/test_screenshot.py`, and `test_remote_mcp.py` for the image over MCP). Turning
> it on is two env values on the gateway (§5) and Aman's deploy.

This does not touch the TV-search work ([`tv-search.md`](tv-search.md), which uses this capture path for its checks): no change to
`gateway/access.py`, `ioc/drivers/tv/`, or `ioc/tv_ioc.py`. §5 says where the two meet.

## 1. Need and ConOps

**Need (draft).** A person allowed to use the living-room TV, or the AI acting for them through the
MCP, can see what the TV shows right now, on request, within a few seconds. Then a TV command can be
checked against its result instead of assumed.

**Today.** TV keys have no readback (`KEY:VAL` answers `sent`), and gateway R7 forbids calling a
write successful from the command alone. The only check is a roommate's eyes. Two pieces of work
have already stalled on "did it land?": the key-gap experiment in `write-gateway.md`, and the
TV-search session (`tv-search.md` §8: did the keyboard open, did the text appear?). A screenshot is
the readback for what the TV can't report as data, such as an on-screen keyboard, a profile picker
or a dialog.

**Normal.** Jait's Claude sends `KEY:VAL down`, then calls `tv_screenshot`. The gateway checks that
Jait can see `HES:LR:TV1`, logs "capture by jait", fetches one frame from the TV, and returns a PNG
with the time it was taken. Nothing is kept anywhere.

**Off-normal.**
| Situation | What should happen |
|---|---|
| TV off or in standby | Refused fast, "TV is off"; no frame |
| Protected video on screen (e.g. Netflix) | "protected content on screen"; no frame |
| Capture service not running (Developer Mode off, firmware update, crash) | "screen capture unavailable"; all other TV control unaffected |
| A phone mirrored to the TV | **TBD (Q8)**: refuse while mirroring is in front, if it can be detected; otherwise open risk 3 |
| Captures requested quickly | Rate-limited; one capture at a time on the TV |
| A person who can't see the TV | Refused, like a read of its PVs |

## 2. Acceptance check (draft)

1. **The gate.** On this TV, a capture service returns the home screen, YouTube's UI and YouTube's
   search keyboard, each recognizable to the person at the TV, 5 of 5 (§7). If this fails, stop
   and re-score §3.
2. **It works.** Through the MCP, `tv_screenshot` returns an image within **T_SHOT (TBD, Q3)**, in
   10 of 10 calls, with the time it was taken.
3. **Private.** Someone without access to the TV's PVs is refused (gateway test). Every capture is
   one changelog row (who, when, which TV), visible under R9's rule. No image is stored, on the
   Obelisk or anywhere else.
4. **No new door.** The TV's capture port gives nothing without the key, and serves nothing but
   `/ping` and `/screenshot` (checked from another machine on the LAN).
5. **Harmless to the TV.** During 20 captures at 1 per second, playback doesn't pause or stutter
   (by eye) and the remote stays responsive. No high-resolution tile mode exists in our build.
6. **Honest failures.** Each off-normal row returns its reason, never an older frame (sim tests).
7. **Sim parity.** The sim TV returns a synthetic frame, so gateway and MCP tests need no hardware.

## 3. Alternatives

A pass/fail **gate** comes before the weights (the lesson of `tv-search.md` §4): the option must
see the TV's own apps' UI on this set.

| Option | Gate |
|---|---|
| **A.** [TVShot](https://github.com/getuliobr/samsung-tv-remote) (MIT) as published: a service sideloaded in Developer Mode, calling Samsung's private capture library | Unknown on Tizen 9 (tested on 6.5 only): §7. Fails §4 as published |
| **A′.** A, trimmed into our own fork: `/ping` + `/screenshot` only, a key, one capture at a time | Same as A |
| **B.** A camera facing the TV (an ESP32-CAM node) | Passes |
| **C.** HDMI capture on a source device | **Fails:** YouTube runs on the TV, not on a source |
| **D.** No pixels: richer readbacks (`APP:RBV`, `NOW`, YouTube's own now-playing) | **Fails:** can't show a keyboard or dialog. Still worth having |

Weights, fixed before scoring: **privacy** 35 % · **reliability** 25 % · **effort** 15 % ·
**brand-neutral** 15 % · **latency** 10 %. Scores 1–5.

| Option | Privacy | Reliable | Effort | Brand-neutral | Latency | **Weighted** |
|---|---|---|---|---|---|---|
| **A′** | 4 (sees only the screen) | 2 (private library, firmware updates) | 3 | 1 | 4 | **2.90** |
| B | 1 (a camera in the shared room) | 3 | 2 | 5 | 4 | 2.55 |

**Decision (draft): A′.** It passed the gate on 2026-12-05 once signed with a Partner certificate (§7). **Sensitivity:** B overtakes A′ if privacy weighs
under about 26 % (the rest scaled up), and ties if a hood physically limits the camera to the screen
(privacy 2 → 2.90). If A′ fails the gate, B goes ahead only with all four residents' agreement: a
camera in a shared room is their decision, not a code review's.

## 4. Hazards and failure modes

**Top-down.**
- **Privacy (the main one).** A frame shows what someone is watching, whose YouTube account is
  signed in, and possibly a mirrored phone. Taken remotely, it lets someone look without being in
  the room. Mitigations: the same visibility rule as reads; every capture logged where the household
  can see it; capture on request only (nothing periodic, nothing stored). **Decided (Aman):** the
  TV is in the shared living room and anyone who can see it can already control it, so anyone who
  can see the living room may capture. Captures are logged, and the room isn't told.
- **The TV, as published.** We read TVShot's service in full on 2026-12-05. Besides `/screenshot`
  it serves `/dbg` (the process's memory map) and `/cap2?m=vt<N>`, which calls whatever
  virtual-table slot `N` the request names, with numbers from the request. Anything on the LAN can
  reach it with no key, and `Access-Control-Allow-Origin: *` lets any web page open on the LAN read
  the answers. The Hestia router has no guests (Aman, plus a contributor briefly for a port sweep),
  so the exposure is to the house's own devices rather than to people: **Low–Med**. Still, one
  mistyped `/cap2` call can crash the TV's capture or video, and dropping those endpoints costs
  nothing. So **A as published never goes on the TV**: even the session (§7) runs our trimmed build,
  which keeps only the plain screen call at fixed sizes (≤ 960×540), checks a key (cheap defence in
  depth), and sends no CORS header. The published high-resolution mode pauses playback 4–9 s to
  stitch tiles; it is left out.
- **Data.** No images stored. The changelog row holds no pixels.

**Safe state:** no capture, and the TV runs as before. **Reversal:** uninstall the package over
`sdb`, then turn Developer Mode off.

| Part | Failure mode | Effect | Cause | Detection | Sev. | Mitigation |
|---|---|---|---|---|---|---|
| TV service | not running | no screenshots | firmware update, Developer Mode off, crash | `/ping` fails → "unavailable" | Low | nothing else depends on it; it stays out of `/health`, so it can't raise the Discord alarm |
| Capture library | scaler error (TVShot's notes: "cold-reboot the TV if persistent") | captures fail, maybe a video glitch | misuse of a private API | result −2 | Med | only the plain screen call, fixed sizes, one at a time, rate-limited |
| Key | leaked | captures that bypass the log | a copied `.env` | none | Med | key only in the Obelisk's `.env` and the package; rotate by reinstalling |
| Frame | stale | the AI acts on an old screen | caching | timestamp | Med | fetch on every call, never cache; return `taken_at` |
| Developer Mode | `sdb` open to its host | that host can install anything | Developer Mode left on | none | Med | the host is the Obelisk only. **TBD (Q9)**: does the service run with Developer Mode off? |

## 5. Interfaces

| Boundary | Change | Who may change it |
|---|---|---|
| TV service (new, our fork, vendored with MIT credit at `tv/tvshot/`) | HTTP `GET /ping`; `GET /screenshot?w&h` (≤ 960×540) with header `X-Hestia-Key`; raw NV12 plus size headers | IOC owners, by PR |
| Gateway | `POST /screenshot {"tv": "HES:LR:TV1"}` → `image/png` 960×540 + `X-Taken-At`, `X-Hestia-Log-Id`; same identity as `/write`; a named person who can see the TV's area (refused: 403 not in the policy / not your area, 400 malformed, 404 no capture for that TV, 429 over **30 a minute per person**, 503 TV off or service down). One changelog row per attempt, PV `<tv>:SCREEN`, verdict `captured` / `refused` / `error`. `gateway/screens.py` fetches one `screen` frame (5 s timeout) and converts NV12 → PNG with Pillow; nothing cached. Env: `HESTIA_SCREENS="HES:LR:TV1=http://<tv>:18765"`, `HESTIA_SCREEN_KEY` | Aman, by PR |
| `bots/gateway_client.py` | `screenshot(user, tv, via)` → `(png, {taken_at, id, content_type})` or `(None, {error, verdict})` | Aman, by PR |
| MCP | tool `tv_screenshot(tv="HES:LR:TV1")` → one text line (TV, time taken) and an MCP image. A read, so it needs no `X-Hestia-Allow-Write`. (The app in front isn't in the line yet: that's `NOW`, read with `get_pv`) | Aman, by PR |
| Web | **Built 2026-12-06 (tests, not deployed):** a "screenshot" button on the TV's card in pvdash, through the gateway's `POST /snapshot {device}` (the same capture, rules and log row as `/screenshot`; `/screenshot` is unchanged). One picture per click, nothing automatic | Aman, by PR |
| Bot | later | |

**Where this meets the TV search:** only `gateway/gateway.py`. This adds a route; the search changes
`readback_for`. The two merge cleanly in either order.

**Why not a PV.** An image isn't a process variable. Channel Access is also open on the router's LAN
(`write-gateway.md` open risk 1), so a `SCREEN` waveform PV would leave the last frame readable by
anyone on that Wi-Fi. EPICS does cameras with areaDetector (an `Acquire` PV and an array PV).
Revisit that once open risk 1 is closed.

## 6. Verification

| Acceptance | Step | Expected | Evidence |
|---|---|---|---|
| 1 | §7, Q2 | 5/5 recognizable for each of the three screens | session log |
| 2 | MCP test against the sim; 10 calls on the real TV | image and `taken_at` every time, within T_SHOT | `gateway/tests/`, session log |
| 3 | capture as a person who can't see the TV; read `/log` as each roommate | refused; one `<tv>:SCREEN` row per call, under R9 | `test_screenshot.py`: `test_a_tv_in_someone_elses_room_is_not_yours_to_see`, `test_nobody_unnamed_and_nothing_captured`, `test_a_roommates_capture_shows_in_everyones_log` |
| 4 | `curl` `/screenshot` without the key, and `/dbg` and `/cap2`, from another LAN machine | 401, 404, 404 | session log |
| 5 | 20 captures at 1/s while a video plays | no pause or stutter by eye | session log |
| 6, 7 | fake service: TV off, wrong key; real TV: DRM | each reason, no frame | `test_tv_off_is_a_logged_503_not_a_hang`, `test_a_wrong_key_is_an_error_not_a_picture`; DRM is Q6 |

## 7. Measurement session (the gate), and the review gate

Supervised, with Aman at the TV, run from the Obelisk (on the router LAN, and the Developer Mode
host the service will need anyway). It installs **our trimmed build** (§4), so the session tests
what would ship, and can be uninstalled at the end if the gate fails. It changes no running Hestia
service.

| Q | Question |
|---|---|
| Q1 | Does Developer Mode exist on this set, and does the .NET package install with the SDK's default certificate on Tizen 9? |
| Q2 | Does `/screenshot` return a correct frame on Tizen 9 (the author never tested the Tizen 8+ path)? Home screen, YouTube, YouTube's keyboard, an HDMI input |
| Q3 | Time per capture, end to end |
| Q4 | Effect on playback and remote responsiveness at 1 capture per second |
| Q5 | What it answers in standby |
| Q6 | Does a DRM app give "protected content" (result −4)? |
| Q7 | After a full power cycle: is the service back (it starts on boot), and is Developer Mode still on? |
| Q8 | Is a phone mirrored with Smart View captured, and can REST tell that mirroring is in front? |
| Q9 | With Developer Mode turned off, does the installed service keep running? |

**Results (2026-12-05, Aman at the TV; run from the Obelisk).** The session installed our trimmed
build (`tv/tvshot/`), never TVShot as published.

| Q | Answer |
|---|---|
| Q1 | **Developer Mode exists** (Apps tab, code 12345; digits sent over the WebSocket remote didn't open it, entering them from the user's side did). Host IP set to the Obelisk; `sdb` answered. **The SDK's default certificate is refused** (`Check certificate error: Invalid certificate chain`). A Samsung certificate (Tizen Studio 6.1 Certificate Manager, *Public* privilege, this TV's DUID) installs and starts the package |
| Q2 | **With Public: no.** `/ping` reports `tizen=10.0`. Every capture fails: `libvideo-capture.so` → `libtzcapturec.so: Operation not permitted`. **With Partner: yes.** Re-signed with a Partner distributor certificate (same author certificate), `screen` (`secvideo_api_capture_screen`) and `ui` (`dc_request_capture_to_file_sync`) both return the home screen and YouTube's search keyboard, focus box included, recognizably; `video` (`secvideo_api_capture_video_main`) returned only 240 rows and isn't used. The key check worked (no key → 401) |
| Q3 | `screen`: 720×540 (the scaler's limit, 4:3, so it must be stretched to 16:9 for display); median 0.13 s, max 0.46 s over 10 shots at 1/s, end to end from the Obelisk. `ui`: 1.2 s, PNG |
| Q4 | **No effect seen.** With a video playing: `screen` 10 shots at 1/s, median 0.18 s, max 0.43 s, no errors; `ui` median 1.08 s. Both modes include the video frame. No stutter by eye (Aman, at the TV) |
| Q5–Q9 | **Open:** standby, DRM, power cycle, mirroring, Developer Mode off |

Credit where due: the Partner-certificate finding and the `ui`/`video` struct layouts are
TizenAmbilight's; the service idea and the `screen` entry point are TVShot's
(`tv/tvshot/README.md`, `NOTICE`).

Also found: the TV IOC's WebSocket remote is now paired (token in its `/data` volume), and the TV
drops the first connection right after pairing (as `tv-search.md` §8 saw).

**Review gate:** Aman OKs the session (it puts Developer Mode and a sideloaded package on a shared
TV), then reviews this document re-scored with the results and decides open risk 1, before the fork
is built or anything reaches the Obelisk.

**Open risks**, likelihood (L) and consequence (C):

| # | Scenario | L | C | Handling |
|---|---|---|---|---|
| 1 | ~~Who may capture, and whether the room is told~~ **Decided 2026-12-05:** anyone who can see the living room; logged; the room isn't told | — | — | Closed |
| 2 | A firmware update removes the private library or Developer Mode | Med | Low | Fails visibly; nothing else depends on it |
| 3 | A mirrored phone is captured and can't be detected | Low–Med | High | Q8; if so, tell the household before enabling |
| 4 | Nobody here has built a Tizen .NET package yet | Med | Low | Building the fork comes after the gate passes, not before |
