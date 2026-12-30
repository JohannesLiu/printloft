# Third-party notices

## Programs this project starts, but does not contain

Docker fetches them from their authors when you run `docker compose up`. The exact versions are in `compose.yaml`.

| Program | Version | Licence | How it gets to you |
|---|---|---|---|
| [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor) | 0.31.0 | MIT, Copyright (c) 2026 Danny Pomeroy | official image, unchanged |
| [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) | 0.6.0 | AGPL-3.0 | official image, unchanged |
| [kobra-s1-print](https://github.com/mZ738/kobra-s1-print) | commit `d4dd466` (2.3.0) | MIT, Copyright (c) 2026 mZ738 | built on your computer from its source, unchanged |
| [Anycubic Slicer Next](https://github.com/ANYCUBIC-3D/AnycubicSlicerNext) | 2.0.0.7 | AGPL-3.0 | that build downloads it from Anycubic's server |
| [three.js](https://github.com/mrdoob/three.js) | 0.187.0 | MIT | the same build |
| [mpegts.js](https://github.com/xqq/mpegts.js) | 1.8.2 | Apache-2.0 | the same build |

Each of them brings more parts with their own licences; see the notices in their repositories.

**PancakeSlicer and the AGPL.** The program runs unchanged. In the browser, `layer/loft.js` adds our style sheet `layer/loft-slicer.css` and a few texts to its page. Its source is at the address above
(tag `v0.6.0`); all we add is in this repository.

**Passing on built images.** The image that Docker builds for the Print tab contains Anycubic Slicer Next. If you give that image to somebody, the AGPL-3.0 applies to what you give.

## Parts of other projects inside this repository

| Where | What | From | Licence |
|---|---|---|---|
| `setup/slicer.json` | the first presets of the slicer, [see below](#setupslicerjson) | PancakeSlicer, Anycubic Slicer Next | **AGPL-3.0**, full text in [`LICENSES/AGPL-3.0.txt`](LICENSES/AGPL-3.0.txt) |
| `docs/screenshots/` | pictures of the pages of three programs, [see below](#the-screenshots) | PF PrintFloor, PancakeSlicer, kobra-s1-print, Anycubic | see below |
| `layer/loft-zh.js` | the English texts of the pages, as keys of the Chinese word list | PF PrintFloor, kobra-s1-print | MIT |
| `layer/launcher.py`, `layer/print_page.py` | short pieces of the original lines, to find the place that is replaced | PF PrintFloor, kobra-s1-print | MIT |
| `layer/loft.css` | the size rules of the large camera picture | PF PrintFloor (`app.css`) | MIT |
| `tests/test_pages.py` | two functions of `app/cameras.py`; the part of `app/history.py` that follows a print (`_iso`, `usage_key`, `_Open`, `observe` to `_close`, the lists of states); `_page` of `app/shell.py`; `ALLOWED_SCHEMES` and `check_url` of `app/notify.py`; part of `control` of `app/manager.py`; lines of `app.js`, `i18n.js`, the pages and the style sheets | PF PrintFloor | MIT |
| `tests/test_pages.py` | a shortened copy of the part of `printer.py` and `main.py` that starts a print; lines of `app.js`, `i18n.js`, `index.html` and `style.css` | kobra-s1-print | MIT |
| `tests/test_api_v1.py` | the states and `control` of `app/manager.py`, `usage_key` of `app/history.py` | PF PrintFloor | MIT |
| `tests/check_words.py` | the small page that `_page` of `app/shell.py` makes; lines of `i18n.js` | PF PrintFloor, kobra-s1-print | MIT |

`tests/slicer_names.json` lists names of classes and files that PancakeSlicer's page uses. It contains no code of it.

### setup/slicer.json

Copyright © the authors of [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) (Zimeng Xiong and contributors), of
[OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer) and of [Anycubic Slicer Next](https://github.com/ANYCUBIC-3D/AnycubicSlicerNext) (Anycubic). Licensed under the GNU Affero General Public License,
version 3: [`LICENSES/AGPL-3.0.txt`](LICENSES/AGPL-3.0.txt). The licence of the rest of this repository does not cover this file.

This is a changed version, December 2026:

- the four presets "Everyday", "Strong", "Fine detail" and "Draft" are the starter presets of PancakeSlicer 0.6.0 (`server/library.go`), with the curved top layers switched off;
- the purge line and the pause command of the printer come from the profile "Anycubic Kobra S1 0.4 nozzle" of Anycubic Slicer Next 2.0.0.7;
- the choice of printer, plate and eleven materials, and the ids that begin with `loft-`, are ours.

### The screenshots

They show the pages of PF PrintFloor (with its name and logo), PancakeSlicer and kobra-s1-print, together with ours. The small picture of the Kobra S1 and the drawing of its plate ("Double Sided PEI Sheet") on
`slicer.png` are Anycubic's; PancakeSlicer ships them with its printer profiles (AGPL-3.0). The drawing of the printer on `print.png` is from kobra-s1-print. The pictures were taken on an installation with two real printers; names, addresses, file names and parts are masked.

### The MIT licence of the parts above

PF PrintFloor and kobra-s1-print use the same licence text. The copyright lines are theirs, word for word: the first is PF PrintFloor's, the second is kobra-s1-print's.

```
MIT License

Copyright (c) 2026 Danny Pomeroy
Copyright (c) 2026 mZ738

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Knowledge from other projects

The printer's LAN protocol is spoken by PF PrintFloor and kobra-s1-print. They credit [Nino6689/anycubic-lan](https://github.com/Nino6689/anycubic-lan) (MIT),
[Nino6689/hass-anycubic](https://github.com/Nino6689/hass-anycubic) (GPL-3.0) and [chrisfore/anycubic_ha_local](https://github.com/chrisfore/anycubic_ha_local) (AGPL-3.0) for describing it, and say that they
copied no code. `demo/fake_printer.py` was written from what the two programs expect.
The form of the commands that `layer/launcher.py` sends while a print runs (speed mode, temperatures, fans) follows the description in `PROTOCOL.md` of anycubic-lan; no code of it is used.
How to recognise [Rinkhals](https://github.com/jbatonnet/Rinkhals) comes from its public answers; no code of it is used.
