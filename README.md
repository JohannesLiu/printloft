# printloft

**One web page for one or two Anycubic Kobra S1 printers on your own network: watch, slice, print and control. No cloud account.**

[中文说明](README.zh-CN.md)

> **Built on** [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor), [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) and
> [kobra-s1-print](https://github.com/mZ738/kobra-s1-print). [What each of them does, and what we added](#built-on-and-what-we-added).
>
> **Developed by** [JohannesLiu](https://github.com/JohannesLiu) and [Claude Code](https://claude.com/claude-code), the co-developer.

![Overview: two printers, their cameras, the queue and the last prints](docs/screenshots/overview.png)

printloft puts three open-source programs behind one address and adds what was missing between them. It runs in Docker on a computer that
stays on, next to the printers. The top of every page says **PF PrintFloor**: that is the program the site is built on, and you have not
installed the wrong thing. You can put another name there: the gear at the top right → *General* → *Name*.

| Tab | What it does | Made by |
|---|---|---|
| **Overview** | Live picture, progress, time left and temperatures of every printer, the files that wait, the last prints with a photo | this project |
| **Printers** | Cameras, pause and stop, history, spool use, [alerts](#alerts) | [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor) |
| **Slicer** | A full slicer in the browser: arrange, paint colours, supports, layer preview | [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) (OrcaSlicer engine) |
| **Print** | Pick the spool, confirm that the plate is empty, start the print. Also a quick slice of a single model | [kobra-s1-print](https://github.com/mZ738/kobra-s1-print) with Anycubic Slicer Next |
| **Control** | Pause, resume, stop, speed mode, temperatures, fans and light while it prints | this project |
| **People** | Who used the site and what they changed | this project |

## Built on, and what we added

Most of what you see is the work of these upstream projects. We run their fixed versions **unmodified on disk**; our files in [`layer/`](layer) are loaded next to them when they start.

**[PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor) 0.31.0** (Danny Pomeroy, MIT) is the site itself: printers, cameras, history, spool use and alerts. On top of it we added:

- the Overview, Control and People tabs;
- speed mode, temperatures, fans and light while it prints. PrintFloor can pause, resume and stop a Kobra with stock firmware;
- the camera as real video instead of single pictures, with the time and "LIVE" on it;
- a "calibrating" state, and a reminder to take the finished part off the plate;
- a photo at the end of every print, also in the alert;
- a record of who sent, started, stopped or changed what;
- a small [API](#api-for-programs) for your own programs;
- Chinese on its pages. They follow the language of your browser.

**[kobra-s1-print](https://github.com/mZ738/kobra-s1-print) 2.3.0** (mZ738, MIT) is the Print tab: it sends the file to the printer and starts it, and slices a single model with
[Anycubic Slicer Next](https://github.com/ANYCUBIC-3D/AnycubicSlicerNext) 2.0.0.7 (Anycubic, AGPL-3.0). On top of it we added:

- the list of files that come from the Slicer tab, already set to the right printer; you can look at the part from all sides before you print it;
- one start at a time: a second click while a file is on its way does not start the printer twice;
- the printer's own AI detection is switched on for every print;
- it signs in to the printer again by itself after the printer has restarted.

**[PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) 0.6.0** (Zimeng Xiong and contributors, AGPL-3.0, with the [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer) engine) is the Slicer tab.
On top of it we added:

- its *Send* button hands the file to the Print tab;
- printers and presets for the Kobra S1 that are ready at the first start;
- the colours and fonts of the rest of the site.

The full list, with the parts of other projects that this repository contains, is in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

<details><summary>More pictures (made with pretend printers and invented file names)</summary>

| | |
|---|---|
| ![Printers](docs/screenshots/printers.png) Printers | ![Slicer](docs/screenshots/slicer.png) Slicer |
| ![Print](docs/screenshots/print.png) Print | ![Control](docs/screenshots/control.png) Control |
| ![People](docs/screenshots/people.png) People | ![Overview in Chinese](docs/screenshots/overview-zh.png) Overview in Chinese |

</details>

## Safety: read this first

**A 3D printer heats its nozzle to 300 °C and its bed to 110 °C, and it moves without looking. Whoever can open this site can start it.**

- Out of the box the site answers **only on the computer it runs on** (`BIND=127.0.0.1`) and has **no sign-in**.
- `BIND=0.0.0.0` opens it to everyone on your network, guests on your Wi-Fi and smart TVs included. Do that only on a network where you
  trust everybody. The page cannot tell people apart then: everything is recorded under one name.
- **Never forward a port from the internet to it.** To reach it from outside, use a VPN to your home, or put a
  [sign-in gateway](#sign-in-with-a-gateway) in front.
- **In an emergency, stop it at the printer itself:** on its screen, or at its power switch. The button on the page works only while the computer, the network and the browser do.
- Be next to the printer for the first print, and stay in reach while it prints. The camera is no replacement for a smoke detector.
- The site **cannot see whether the plate is empty.** It only remembers that a print has ended and that nobody has pressed "Done, it's clear" since.
  Look at the camera or at the printer before you start.
- When the page says that it does not know whether a print has started, do not press again. Look at the printer first.
- Every print started here turns on the printer's own AI detection. It is a help, not a guard: a loose part has been missed.

## What works and what does not

**Supported**

- Anycubic **Kobra S1**, stock firmware, **LAN mode** switched on, **0.4 mm nozzle**. A printer with
  [Rinkhals](https://github.com/jbatonnet/Rinkhals) on top of the stock firmware works too; the site still talks to the stock part.
- With or without an ACE spool box. Two or more boxes on one printer: not tried.
- A 64-bit Intel or AMD computer (x86-64) with Docker 25 or newer and Compose 2.24 or newer. About 5 GB of disk and 4 GB of free memory; slicing a big model
  takes more. Your printers must be in the same network, with IPv4 addresses.
- A current Chrome or Edge. Our tests run in Chromium. Firefox 159 and WebKit, the engine of Safari, showed the Overview with its cameras correctly on Linux; the other pages have not been checked
  there, and nobody has tried a real Safari yet.

**Not supported**

- ARM computers such as the Raspberry Pi: Anycubic builds its slicer for x86-64 only.
- Other printers. PrintFloor alone knows more makes, and you can add them on its page, but the Slicer, Print and Control tabs are made for the Kobra S1.
- Other nozzle sizes, and G-code with curved top layers (non-planar): the Print tab refuses such files, because the head could hit the part.
- A queue that prints by itself. Somebody has to empty the plate, so a person starts every print.

**What has been tried.** The private version this grew out of runs two Kobra S1 (firmware 2.7.2.7, one of them with a four-slot box). *This* public
version has so far only been run with the [pretend printers](#try-it-without-a-printer) that come with it, never with a real one. If you are the first, start with something small and stay
next to it. Not tried yet either: a full `docker compose up --build` (in our trial the Print tab ran from the same source in a plain Ubuntu container, not in the image that `compose.yaml` builds),
and `AUTH=proxy` behind a real login gateway (only with hand-made headers).

## Install

1. **On each printer:** switch on LAN mode in the settings on its own screen, then restart it. In your router, give it a fixed address.
2. **On the computer:** install [Docker](https://docs.docker.com/engine/install/) with Compose, then

   ```sh
   git clone https://github.com/JohannesLiu/printloft.git
   cd printloft
   cp .env.example .env
   ```

3. **Edit `.env`:** put your printers into `PRINTERS`, for example `PRINTERS=Workshop=192.168.1.50 slots=4`. Names: English letters, digits, spaces, dots and dashes. Leave the
   rest for later.
4. **Start:**

   ```sh
   docker compose up -d --build
   docker compose logs setup      # says which printers it has added. Nothing there yet? Wait a few seconds and run it again
   ```

   The first start takes several minutes: it downloads two images (about 1.4 GB) and builds the Print tab from its source, which fetches Anycubic Slicer Next
   (150 MB) from Anycubic's server.
5. Open <http://localhost:8765>. It does not open? See [If it does not start](#if-it-does-not-start).

Then: **Slicer** tab → drop a model → *Slice plate* → *Send* → *Upload only*. The file appears on the **Print** tab under *Ready to print*. Press *Print…*, pick the
spool, confirm that the plate is empty and clean, *Start print*.

**Change something later** (a printer, the e-mail settings, a new address): edit `.env` and run `docker compose up -d --build` again. That adds and updates; it never deletes. A printer
that you made yourself in the slicer stays as it is; if it has the same name as one in `.env`, that one is used and no second one is added. If you used the slicer's own *Set up printer* window
before `PRINTERS` was right, the first run that gets through switches the print profiles it made from *Curved tops* to *Flat layers*, because the Print tab refuses curved layers. Remove a printer
on the *Printers* tab and in the settings of the *Print* tab. Do not restart while a print is about to end: its photo and its alert would be lost.

**Update:** `git pull && docker compose up -d --build`. The versions of the three programs are fixed in `compose.yaml`. When one of them changes something we rely on, the site stops at
start and says `upstream changed …` instead of half working.

**Your data** is in Docker volumes (`docker volume ls`): history, photos, G-code files, slicer projects. `docker compose down` keeps them, `docker compose down -v` deletes them.

### If it does not start

Docker only says `dependency failed to start: container … is unhealthy`. The name of the container says which part it is, and the log of that part says why:

```sh
docker compose ps -a           # which part has stopped or is not "healthy"
docker compose logs site       # a wrong AUTH or OWNER_NAME, for example, or `upstream changed …`
docker compose logs setup      # wrong PRINTERS or e-mail settings: it names every entry that is wrong
docker compose logs print      # the Print tab
```

- `Permission denied` for a file in `/loft`: the files were cloned so that only you can read them (umask 077), and the containers run as another user. Run `chmod -R go+rX .`, then
  `chmod 600 .env` if it holds a password.
- `port is already allocated`: something else uses the port. Put another `PORT` into `.env`.
- The site opens, but a printer stays offline: check LAN mode, the address in `PRINTERS`, and that printer and computer are in the same network.

### Try it without a printer

Two pretend printers come along. Nothing heats up, nothing moves, and a print of an hour takes a minute:

```sh
cp .env.example .env
docker compose -p printloft-demo -f compose.yaml -f demo/compose.yaml up -d --build
docker compose -p printloft-demo -f compose.yaml -f demo/compose.yaml down -v          # removes the demo again
```

If the real site runs at the same time, put another number in front: `PORT=8766 docker compose -p printloft-demo …`. If your network already uses 10.231.77.x, set `DEMO_NET=10.99.88`.

## Settings

Everything is in `.env`; [`.env.example`](.env.example) explains each line. Only `PRINTERS` has to be changed.

| Setting | Default | Meaning |
|---|---|---|
| `PRINTERS` | two examples | `Name=IP address`, separated by commas; `slots=4` with a spool box |
| `BIND`, `PORT` | `127.0.0.1`, `8765` | Where the site listens. `0.0.0.0` = your whole network, see [Safety](#safety-read-this-first) |
| `ALLOWED_HOSTS` | empty | Names you type in the address bar, such as `printers.lan`. Without it the Slicer tab, or the whole site, refuses the name. IP addresses and `localhost` always work |
| `SITE_URL` | empty | The address used as the link in e-mails |
| `TZ` | `UTC` | Your time zone, for the times in e-mails. The pages use the time zone of your browser |
| `AUTH`, `OWNER_NAME` | `open`, `owner` | No sign-in, or `proxy`; the one name used without a sign-in |
| `AUTH_USER_HEADER`, `AUTH_GROUPS_HEADER`, `ADMIN_GROUPS`, `MAIL_DOMAIN`, `ACCESS_URL` | empty | For `AUTH=proxy`, see below |
| `SMTP_*`, `MAIL_FROM`, `MAIL_TO` | empty | An e-mail with a photo when a print ends. Your own mail account sends it |
| `API_KEYS`, `API_ONLY_HOST` | empty | Tokens for programs |
| `SECOND_CAMERAS` | empty | One more camera per printer, any MJPEG stream |
| `WALL_ORIGIN` | empty | A web page that may show the Overview in a frame, for a screen on the wall. Add `?wall=1` to `/overview/`: larger, and without names |

### Alerts

The e-mail settings above are the short way. For more, open the gear at the top right → *Alerts*: for each person you choose which printers and which events, and enter one or more addresses.

- **Five kinds of address work:** e-mail, [ntfy](https://ntfy.sh) (your own server too), Telegram, Discord and Pushover. PrintFloor's own text there says "and more"; this site refuses the rest. Some of them would let anybody
  who can open the page make the site call any address in your network.
- Tried: an ntfy server in our test network, which got the test message, "Started", and "Finished" with the photo. **Not tried:** ntfy.sh, Telegram, Discord, Pushover and a real mail server. For these we have only checked that the
  address is understood.

### Use it from your phone or another computer

Set `BIND=0.0.0.0`, run `docker compose up -d` again and open `http://<address of the computer>:8765`. Read [Safety](#safety-read-this-first) first.

Browsers only play the video on `https://` or on `localhost`. Over plain `http://` from another device the camera falls back to **one picture per second**. Everything else is the same.
For the video put a reverse proxy with a certificate in front.

### Sign-in with a gateway

The site has no user accounts of its own. If you already run a gateway such as oauth2-proxy, Authelia or Authentik, set `AUTH=proxy`. The gateway checks who it is and passes the name in a
request header; the site believes that header.

- **Only the gateway may reach the port.** Whoever reaches it directly can claim any name. Leave `BIND=127.0.0.1` and run the gateway on the same computer, or attach it to
  the compose network.
- The gateway must **overwrite** these headers in every request and never pass on what the browser sent.
- Defaults: `X-Auth-Request-Email` and `X-Auth-Request-Groups`, which oauth2-proxy sets with `--set-xauthrequest` when nginx asks it with `auth_request`. When oauth2-proxy itself
  forwards the requests, use `X-Forwarded-Email` and `X-Forwarded-Groups`; with Authelia `Remote-User` and `Remote-Groups`.
- If the header holds an **e-mail address, set `MAIL_DOMAIN`.** Only addresses of that domain are recognised; the part before the @ becomes the name.
- `ADMIN_GROUPS` decides who sees everybody's activity on the People tab. **It is not a permission to print:** everyone the gateway lets in can print, stop and change settings.
- When the site finds no name in the header it refuses every change, but it does not check *reading* a second time: whoever gets through the gateway can look.

We have tried this mode with hand-made headers only, not with a real gateway.

## API for programs

Off until you set `API_KEYS=name=token` (`openssl rand -hex 32` makes a token). Send the token in the header `X-PrintFarm-Key`.
Every change needs a short `reason`, which is kept in the activity list.

```sh
curl -H "X-PrintFarm-Key: $TOKEN" http://localhost:8765/api/v1/printers
curl -H "X-PrintFarm-Key: $TOKEN" -H "Content-Type: application/json" -d '{"reason": "too noisy at night", "level": 1}' \
     http://localhost:8765/api/v1/printers/left-kobra-s1/speed
```

| Address under `/api/v1` | |
|---|---|
| `GET /me`, `GET /printers`, `GET /printers/<name>` | who you are; what each printer does and accepts right now (`can`) |
| `GET /printers/<name>/camera.jpg` | the current picture |
| `POST /printers/<name>/pause`, `resume`, `stop`, `speed`, `temperature`, `fan`, `light`, `plate-cleared` | the buttons of the Control tab |
| `GET /files`, `POST /files`, `DELETE /files/<id>` | the files on the Print tab |
| `POST /files/<id>/print` | start a print |
| `GET /jobs`, `GET /jobs/<id>/photo.jpg`, `GET /activity` | past prints, their photos, who did what |

- **Before a start, take a `camera.jpg` and look at it.** The API answers "ready" from its records, not from the plate.
- `"outcome": "unknown"` in an answer means that the request was sent and nobody knows whether it worked. Do not send it again: read the state, or look at the printer.
- A start through the API always uses the single spool, never the spool box.
- `layer/api_v1.py` describes the fields (comments in Chinese).

PrintFloor brings two interfaces of its own. Everyone who can open the site can reach them:

- `/docs` and `/openapi.json` describe the addresses that its pages use. They are always on. Do not build on them, they change between versions.
- `/mcp` lets an AI program look at the printers, the past prints and the cameras. It cannot change anything. It is **off** until somebody makes a token: gear → *Connections* → *AI connector (MCP)*; everyone who can open the site
  can do that.

## Known limits

- **The slicer's own *Print* button is always grey**, and the slicer may say that the printer is printing. Both are on purpose: *Send → Upload only* hands the file to the Print tab, and only there
  a print can start.
- The slicer is in English only. The other pages have English and Chinese (the Print tab also has German).
- Wait until "Starting the slicer…" has gone before you add a model. A model added earlier is lost without a message; that is how the slicer starts up.
- The stock firmware sends at most 10 pictures per second, fewer over weak Wi-Fi. The first picture takes 2 to 6 seconds.
- After *Start print*, the same printer takes no second start for 90 seconds, also when you have cancelled the first one: it may still react to it. The page says how many seconds are left. As soon as the printer has reported that it
  had begun this file and has stopped, you can start again.
- All windows of one browser share one connection per camera, because a browser opens only six to one site. When you close the window that holds it, the others wait a second or two for the next picture. The site is made for one or two
  printers; from five on, the cameras can use up all six, and the buttons would have to wait (calculated, not tried).
- Prints started on the printer's own screen are recorded without a name.
- If two people press *Send* within the same few seconds, the two files can get each other's name.
- "Remove the finished part" is only a reminder, made from the records. A print that both started and ended while the site was down has no record and no reminder.
- The address of a printer has to be a private IPv4 address (192.168.x.x, 10.x.x.x, 172.16–31.x.x).
- Slicer projects and presets are shared by everybody.
- One copy only: do not run the site twice on the same data.
- `docker compose up --wait` can report an error although all is well: two of the services are meant to run once and end.
- Overview, Control and People write times in the 24-hour form. The other pages follow your browser.
- Some hints on the Printers tab say "AMS". They mean the spool box, which Anycubic calls ACE.
- The pages follow the light or dark setting of your system. The dark one has been checked less.
- Comments in the code and messages of the tests are in Chinese.

**No Kubernetes files.** One or two printers at home do not need a cluster, the site must run exactly once, and an example that nobody runs would soon be wrong. `compose.yaml` is short
enough to translate: six containers, two networks, five volumes.

## Tests

```sh
python3 tests/run.py            # a few minutes; --quick is shorter, --all tries every deliberate fault
```

They need Python 3.12 or newer, node 18 or newer, git, a Chromium and the Liberation Sans font; no Docker and no printer. On Ubuntu 24.04:

```sh
sudo apt install git nodejs python3-venv libatomic1 fonts-liberation fonts-noto-cjk
python3 -m venv .venv
. .venv/bin/activate
pip install playwright
playwright install --with-deps chromium-headless-shell
python3 tests/run.py
```

If something is missing, `tests/run.py` says what. The first run fetches the source of PrintFloor and kobra-s1-print from GitHub, to compare our layer with the real pages. The tests also break our own code on purpose, one
line at a time, and expect a check to notice. Up to six run at a time; on a busy or small computer set `TEST_WORKERS=2`.

## How it fits together

```
browser ── site :8765 ─┬─ PrintFloor + layer/launcher.py ──── printers (status, commands, camera)
                       ├─ /print/   → print    kobra-s1-print + layer/print_page.py ── printers (upload, start)
                       └─ /slicer/  → pancake  PancakeSlicer ── "Send" ─→ handover (keeps the file, never starts it)
```

Only `site` has a port. The Print tab answers only to requests that carry a key made at the first start. The slicer can reach neither your network nor the internet.

## Credits and licences

Written by [JohannesLiu](https://github.com/JohannesLiu) and [Claude Code](https://claude.com/claude-code), Anthropic's coding agent, as co-developer.

This project stands on the work of others. Please support them:

- [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor) by Danny Pomeroy, MIT
- [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) by Zimeng Xiong and contributors, AGPL-3.0, built on [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer)
- [kobra-s1-print](https://github.com/mZ738/kobra-s1-print) by mZ738, MIT
- [Anycubic Slicer Next](https://github.com/ANYCUBIC-3D/AnycubicSlicerNext) by Anycubic, AGPL-3.0
- [Rinkhals](https://github.com/jbatonnet/Rinkhals), and the people who described the printer's LAN protocol: see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)

This repository contains none of these programs. Docker gets them from their own authors when you start it. If you pass on a *built* image of the Print tab, it contains Anycubic Slicer Next, and
the AGPL-3.0 applies to what you pass on.

**Our own code** is under the MIT licence, see [LICENSE](LICENSE). That does not cover [`setup/slicer.json`](setup/slicer.json), which is under the [AGPL-3.0](LICENSES/AGPL-3.0.txt) because its values come from
PancakeSlicer and Anycubic Slicer Next, nor the other parts that [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) lists.

The screenshots show the pages of PF PrintFloor, PancakeSlicer and kobra-s1-print, and pictures of the printer and its plate that belong to Anycubic.
Anycubic, Kobra, ACE and all other names belong to their owners. They are used here only to say what this software works with. This project is not connected with Anycubic, with Anthropic or with the authors of the three programs, and
nobody of them has checked it. There is no warranty: you run a machine that gets hot at your own risk.
