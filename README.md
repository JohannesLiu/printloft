# printloft

**A self-hosted web console for Anycubic Kobra S1 printers. Monitoring, slicing, printing and machine control over your local network, without a cloud account.**

[中文说明](README.zh-CN.md)

> **Built on** [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor), [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) and
> [kobra-s1-print](https://github.com/mZ738/kobra-s1-print).
> **Developed by** [JohannesLiu](https://github.com/JohannesLiu), with [Claude Code](https://claude.com/claude-code) as co-developer.

![Overview of two printers: live cameras, last jobs, waiting files and print history](docs/screenshots/overview.png)

printloft runs three open-source projects behind one address, connects them into a single workflow from model to finished part, and adds the functions that were missing between them. It is deployed with Docker
Compose on a computer in the same network as the printers.

## Features

The table compares printloft with the projects it is built on, **for a Kobra S1 with stock firmware in LAN mode**. The upstream projects are used at fixed versions and their files are not changed; the additions are in [`layer/`](layer) and are applied at start.

| | [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor) 0.31.0 | [kobra-s1-print](https://github.com/mZ738/kobra-s1-print) 2.3.0 | [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) 0.6.0 | **printloft** |
|---|---|---|---|---|
| **Monitoring** | | | | |
| Status, progress, temperatures | ✅ | ✅ | – | ✅ |
| Live camera | MJPEG | H.264 | – | H.264 with time and status overlay ¹ |
| Overview: cameras, waiting files, recent prints | – | – | – | ✅ |
| Display mode for a wall screen | camera wall | – | – | ✅ overview |
| **Slicing** | | | | |
| Full slicer: arrange, paint, supports, layer preview | – | – | ✅ | ✅ |
| Quick slice of a single model with Anycubic profiles | – | ✅ | – | ✅ |
| Kobra S1 printers and presets created at first start | – | – | – | ✅ |
| **Printing** | | | | |
| Upload to the printer and start | – | own quick slices | – | quick slices and slicer output |
| ACE slot mapping, filament drying | slots shown | ✅ | – | ✅ |
| Checks before a start | – | plate confirmed, printer idle | – | plate confirmed, printer idle, no other start in progress |
| AI detection of the printer | – | off | – | on for every print |
| **Control** | | | | |
| Pause, resume, stop | ✅ | ✅ | – | ✅ |
| Speed mode, chamber light | – | ✅ | – | ✅ |
| Nozzle and bed temperature, fans | – | – | – | ✅ |
| **Records and alerts** | | | | |
| Print history | ✅ | last 30 jobs by default | – | ✅ |
| Photo at the end of a print | – | – | – | ✅ |
| Alerts | text | – | – | text and photo |
| Reminder to remove the finished part | – | – | – | ✅ |
| Activity log: who started, stopped or changed what | – | – | – | ✅ |
| **Integration** | | | | |
| API | read-only MCP | – | – | REST API with tokens, read-only MCP |
| Sign-in | – | one shared password | one shared token | through a sign-in gateway, per user |
| Interface languages | English | English, German | English | English, Chinese ² |
| Other printer makes | ✅ | – | ✅ | in the Printers tab only |
| Licence | MIT | MIT | AGPL-3.0 | MIT ³ |

¹ On `https://` or `localhost`. Over plain `http://` from another device the camera shows one picture per second.
² The slicer is in English only.
³ For the code of this project. See [Credits and licences](#credits-and-licences).

## Screenshots

Taken from the installation that printloft grew out of, with two real printers. Names, addresses, file names and parts are masked. The interface follows the language of the browser; these pictures show the Chinese one.

| | |
|---|---|
| ![Printers](docs/screenshots/printers.png) **Printers** | ![Slicer](docs/screenshots/slicer.png) **Slicer**, opened on its own, in its original colours |
| ![Print](docs/screenshots/print.png) **Print** | ![Control](docs/screenshots/control.png) **Control** |

## Safety

**A 3D printer heats its nozzle to 300 °C and its bed to 110 °C and moves without sensing its surroundings. Anyone who can open this site can start it.**

- By default the site listens **only on the computer it runs on** (`BIND=127.0.0.1`) and has **no sign-in**.
- `BIND=0.0.0.0` opens it to every device on your network, including guests. Use it only on a trusted network. Without a sign-in, all actions are recorded under one name.
- **Never forward a port from the internet to this site.** For remote access use a VPN, or place a [sign-in gateway](#sign-in-with-a-gateway) in front of it.
- **In an emergency, stop the printer at the machine:** on its screen or at the power switch. The stop button on the page depends on the computer, the network and the browser.
- Supervise the first print, and stay within reach during every print. A camera does not replace a smoke detector.
- The site **cannot detect whether the build plate is empty.** It only knows that a print has ended and that nobody has confirmed the removal since. Check the camera or the printer before each start.
- If the page reports that it does not know whether a print has started, do not start it again. Check the printer first.
- AI detection is switched on for every print, but it is an aid, not a safeguard. It has missed a detached part before.

## Requirements

| | Supported | Not supported |
|---|---|---|
| Printer | Anycubic Kobra S1, stock firmware, LAN mode, 0.4 mm nozzle; also with [Rinkhals](https://github.com/jbatonnet/Rinkhals) installed | Other models in the Slicer, Print and Control tabs; other nozzle sizes |
| Filament | Single spool, or one ACE unit | More than one ACE unit is untested |
| Computer | x86-64 with Docker 25+ and Compose 2.24+; about 5 GB of disk and 4 GB of free memory | ARM, such as the Raspberry Pi: Anycubic Slicer Next is available for x86-64 only |
| Network | Printers and computer in the same network, private IPv4 addresses | IPv6, public addresses |
| Browser | Current Chrome or Edge | Firefox 159 and WebKit: only the Overview has been checked. Safari is untested |

G-code with curved (non-planar) top layers is refused, because the print head could hit the part. There is no unattended queue: the plate has to be cleared by a person, so a person starts every print.

**Test status.** The installation this project comes from runs two Kobra S1 (firmware 2.7.2.7, one with a four-slot ACE). This public version has so far been tested with the included
[simulated printers](#demo-without-a-printer) only, not with a real one. Begin with a small part and stay next to the printer. Also untested: a complete `docker compose up --build` (the Print tab was tested from the same source in
a plain Ubuntu container), and `AUTH=proxy` behind a real gateway (tested with hand-made headers).

## Installation

1. **On each printer:** enable LAN mode in the settings on its screen and restart it. Assign it a fixed address in your router.
2. **On the computer:** install [Docker](https://docs.docker.com/engine/install/) with Compose, then

   ```sh
   git clone https://github.com/JohannesLiu/printloft.git
   cd printloft
   cp .env.example .env
   ```

3. **Edit `.env`:** enter your printers in `PRINTERS`, for example `PRINTERS=Workshop=192.168.1.50 slots=4`. Names may contain English letters, digits, spaces, dots and dashes.
4. **Start:**

   ```sh
   docker compose up -d --build
   docker compose logs setup      # lists the printers that were added; if it is still empty, repeat after a few seconds
   ```

   The first start takes several minutes. It downloads two images (about 1.4 GB) and builds the Print tab from source, including Anycubic Slicer Next (150 MB) from Anycubic's server.
5. Open <http://localhost:8765>. If it does not open, see [Troubleshooting](#troubleshooting).

**First print:** *Slicer* → add a model → *Slice plate* → *Send* → *Upload only*. The file appears in *Print* under *Ready to print*. Select *Print…*, choose the spool, confirm that the plate is empty and clean, and select
*Start print*.

The header of every page reads **PF PrintFloor**, the project the site is built on. To change it: gear icon → *General* → *Name*.

### Changing the configuration

Edit `.env` and run `docker compose up -d --build` again. Entries are added and updated, never deleted. Printers created by hand in the slicer are kept; one with the same name as an entry in `.env` is reused. To remove a printer,
delete it in the *Printers* tab and in the settings of the *Print* tab.

If the slicer's own *Set up printer* dialog was used before `PRINTERS` was correct, the first successful run changes the profiles it created from *Curved tops* to *Flat layers*, because curved layers are refused.

Do not restart shortly before a print ends: its photo and its alert would be lost.

### Updating

`git pull && docker compose up -d --build`. The upstream versions are pinned in `compose.yaml`. If an upstream change affects something this project relies on, the site stops at start with `upstream changed …`.

### Data

History, photos, G-code files and slicer projects are stored in Docker volumes. `docker compose down` keeps them; `docker compose down -v` deletes them.

### Troubleshooting

When Docker reports `dependency failed to start: container … is unhealthy`, the container name identifies the service and its log contains the cause:

```sh
docker compose ps -a           # services that have stopped or are not healthy
docker compose logs site       # for example a wrong AUTH or OWNER_NAME, or `upstream changed …`
docker compose logs setup      # wrong PRINTERS or e-mail settings, listed one by one
docker compose logs print      # the Print tab
```

- **`Permission denied` for a file in `/loft`:** the repository was cloned with umask 077, and the containers run as another user. Run `chmod -R go+rX .`, then `chmod 600 .env` if it contains a password.
- **`port is already allocated`:** set another `PORT` in `.env`.
- **A printer stays offline:** check LAN mode, its address in `PRINTERS`, and that printer and computer are in the same network.

### Demo without a printer

The repository includes two simulated printers. A print of one hour takes one minute:

```sh
cp .env.example .env
docker compose -p printloft-demo -f compose.yaml -f demo/compose.yaml up -d --build
docker compose -p printloft-demo -f compose.yaml -f demo/compose.yaml down -v          # remove the demo
```

To run it next to the real site, use another port: `PORT=8766 docker compose -p printloft-demo …`. If your network already uses 10.231.77.x, set `DEMO_NET=10.99.88`.

## Configuration

All settings are in `.env` and are described in [`.env.example`](.env.example). Only `PRINTERS` is required.

| Setting | Default | Description |
|---|---|---|
| `PRINTERS` | two examples | `Name=IP address`, separated by commas; `slots=4` for a printer with an ACE unit |
| `BIND`, `PORT` | `127.0.0.1`, `8765` | Listening address and port. `0.0.0.0` = the whole network, see [Safety](#safety) |
| `ALLOWED_HOSTS` | empty | Host names used in the address bar, such as `printers.lan`. IP addresses and `localhost` are always accepted |
| `SITE_URL` | empty | Address used for links in e-mails |
| `TZ` | `UTC` | Time zone for e-mails. The pages use the time zone of the browser |
| `AUTH`, `OWNER_NAME` | `open`, `owner` | `open` = no sign-in, all actions recorded under `OWNER_NAME`; `proxy` = [sign-in gateway](#sign-in-with-a-gateway) |
| `AUTH_USER_HEADER`, `AUTH_GROUPS_HEADER`, `ADMIN_GROUPS`, `MAIL_DOMAIN`, `ACCESS_URL` | empty | Used with `AUTH=proxy` |
| `SMTP_*`, `MAIL_FROM`, `MAIL_TO` | empty | E-mail with a photo at the end of a print, sent through your own mail account |
| `API_KEYS`, `API_ONLY_HOST` | empty | Access for programs, see [API](#api) |
| `SECOND_CAMERAS` | empty | One additional MJPEG camera per printer |
| `WALL_ORIGIN` | empty | Web page that may embed the Overview. `/overview/?wall=1` is the display mode: larger, and without user names |

### Alerts

Gear icon → *Alerts* sets, for each person, the printers, the events and one or more addresses.

- **Supported services:** e-mail, [ntfy](https://ntfy.sh) (including your own server), Telegram, Discord and Pushover. Other services that PrintFloor offers are refused, because some of them would let anyone who can open the page send requests to
  any address in your network.
- **Test status:** a local ntfy server received the test message, "Started", and "Finished" with the photo. ntfy.sh, Telegram, Discord, Pushover and a real mail server have not been tested; only their address formats have been checked.

### Access from other devices

Set `BIND=0.0.0.0`, run `docker compose up -d` and open `http://<address of the computer>:8765`. Read [Safety](#safety) first. Browsers play the live video only on `https://` or `localhost`; for video on other devices, use a reverse
proxy with a certificate.

### Sign-in with a gateway

The site has no user accounts. With `AUTH=proxy` it relies on a gateway such as oauth2-proxy, Authelia or Authentik, which authenticates the user and passes the name in a request header.

- **Only the gateway may reach the port.** Anyone with direct access can claim any name. Keep `BIND=127.0.0.1` with the gateway on the same computer, or attach the gateway to the Compose network.
- The gateway must **overwrite** these headers in every request and must not pass on values sent by the browser.
- Default headers: `X-Auth-Request-Email` and `X-Auth-Request-Groups` (oauth2-proxy with `--set-xauthrequest` behind nginx `auth_request`). If oauth2-proxy forwards the requests itself, use `X-Forwarded-Email` and `X-Forwarded-Groups`;
  for Authelia, `Remote-User` and `Remote-Groups`.
- If the header contains an **e-mail address, `MAIL_DOMAIN` must be set.** Only addresses of that domain are accepted; the part before the @ becomes the user name.
- `ADMIN_GROUPS` controls who sees the activity of all users. **It is not a permission to print:** every user admitted by the gateway can print, stop and change settings.
- Requests without a valid name cannot change anything. Read access is not checked again behind the gateway.

## API

Disabled until `API_KEYS=name=token` is set (`openssl rand -hex 32` generates a token). The token is sent in the header `X-PrintFarm-Key`. Every request that changes something needs a short `reason`, which is stored in the activity log.

```sh
curl -H "X-PrintFarm-Key: $TOKEN" http://localhost:8765/api/v1/printers
curl -H "X-PrintFarm-Key: $TOKEN" -H "Content-Type: application/json" -d '{"reason": "too noisy at night", "level": 1}' \
     http://localhost:8765/api/v1/printers/left-kobra-s1/speed
```

| Path under `/api/v1` | |
|---|---|
| `GET /me`, `GET /printers`, `GET /printers/<name>` | Identity; state of each printer and the actions it accepts now (`can`) |
| `GET /printers/<name>/camera.jpg` | Current camera picture |
| `POST /printers/<name>/pause`, `resume`, `stop`, `speed`, `temperature`, `fan`, `light`, `plate-cleared` | Machine control |
| `GET /files`, `POST /files`, `DELETE /files/<id>` | Files that are ready to print |
| `POST /files/<id>/print` | Start a print |
| `GET /jobs`, `GET /jobs/<id>/photo.jpg`, `GET /activity` | Print history, photos, activity log |

- **Check `camera.jpg` before starting a print.** The API reports "ready" from its records, not from the state of the plate.
- `"outcome": "unknown"` means that the command was sent and its result is not known. Do not repeat it; read the state or check the printer.
- Prints started through the API use the single spool, not the ACE unit.
- The fields are described in `layer/api_v1.py` (comments in Chinese).

PrintFloor also provides two interfaces of its own, available to everyone who can open the site:

- `/docs` and `/openapi.json` describe the internal addresses of its pages. They change between versions and are not intended for integrations.
- `/mcp` gives AI assistants read-only access to printers, history and cameras. It is disabled until a token is created under gear icon → *Connections* → *AI connector (MCP)*.

## Known limits

- The slicer's own *Print* button is always disabled, and the slicer may report that the printer is busy. This is intentional: prints are started in the *Print* tab only.
- Add models only after "Starting the slicer…" has disappeared. A model added earlier is lost without a message.
- The stock firmware sends at most 10 pictures per second. The first picture takes 2 to 6 seconds.
- After *Start print*, the same printer accepts no second start for 90 seconds, even if the first one was cancelled, unless the printer has already reported that it began and stopped.
- Prints started on the printer's own screen are recorded without a user name. If two people send a file within a few seconds, the names can be swapped.
- Prints that start and end while the site is down are not recorded.
- The site is designed for one or two printers. With five or more, the camera streams could use all six connections that a browser opens to one site (calculated, not tested).
- Slicer projects and presets are shared by all users.
- Only one instance may run on the same data.
- `docker compose up --wait` can report an error although everything works, because two services run once and exit.

## Tests

```sh
python3 tests/run.py            # a few minutes; --quick is shorter, --all runs every fault injection
```

Requirements: Python 3.12+, Node 18+, git, Chromium and the Liberation Sans font. Neither Docker nor a printer is needed. On Ubuntu 24.04:

```sh
sudo apt install git nodejs python3-venv libatomic1 fonts-liberation fonts-noto-cjk
python3 -m venv .venv
. .venv/bin/activate
pip install playwright
playwright install --with-deps chromium-headless-shell
python3 tests/run.py
```

The first run fetches the source of PrintFloor and kobra-s1-print from GitHub and checks this project against the real pages. The tests also inject faults into this project's own code and require a check to detect each of them. Set
`TEST_WORKERS=2` on a small or busy computer. Test messages and code comments are in Chinese.

## Architecture

```
browser ── site :8765 ─┬─ PrintFloor + layer/launcher.py ──── printers (status, commands, camera)
                       ├─ /print/   → print    kobra-s1-print + layer/print_page.py ── printers (upload, start)
                       └─ /slicer/  → pancake  PancakeSlicer ── "Send" ─→ handover (stores the file, never starts it)
```

Only `site` publishes a port. The Print tab answers only requests that carry a key generated at the first start. The slicer can reach neither the local network nor the internet.

## Credits and licences

Developed by [JohannesLiu](https://github.com/JohannesLiu) with [Claude Code](https://claude.com/claude-code), Anthropic's coding agent, as co-developer. This project depends on the work of others; please support them:

- [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor) by Danny Pomeroy, MIT
- [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) by Zimeng Xiong and contributors, AGPL-3.0, built on [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer)
- [kobra-s1-print](https://github.com/mZ738/kobra-s1-print) by mZ738, MIT
- [Anycubic Slicer Next](https://github.com/ANYCUBIC-3D/AnycubicSlicerNext) 2.0.0.7 by Anycubic, AGPL-3.0
- [Rinkhals](https://github.com/jbatonnet/Rinkhals), and the authors who documented the printer's LAN protocol: see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)

This repository contains none of these programs. Docker obtains them from their authors at build and start. A *built* image of the Print tab contains Anycubic Slicer Next; if you distribute it, the AGPL-3.0 applies.

**The code of this project** is under the MIT licence, see [LICENSE](LICENSE). Exceptions: [`setup/slicer.json`](setup/slicer.json) is under the [AGPL-3.0](LICENSES/AGPL-3.0.txt), because its values come from PancakeSlicer and Anycubic
Slicer Next, and the parts listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) keep their own licences.

The screenshots show the pages of PF PrintFloor, PancakeSlicer and kobra-s1-print, and images of the printer and its plate that belong to Anycubic. Anycubic, Kobra, ACE and all other names belong to their owners and are used only to
describe compatibility. This project is not affiliated with or endorsed by Anycubic, Anthropic or the authors of the upstream projects. It comes without any warranty; you operate the printer at your own risk.
