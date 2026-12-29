// 首页的几处补充（由 launcher.py 放进页面，排在上游脚本之后）。做法：换掉上游的几个全局函数，别的都不动。
//   1. 卡片上那格空白的预览图换成摄像头画面，点一下是上游的大画面；大画面与摄像头墙也改用同一路 H.264。
//   2. 状态多一种「校准中」：launcher.py 给的 busy_with，以及打印任务里的调平这一步。
//   3. 打印板没清（launcher.py 给的 plate）：卡片上提示移走，点「已取走」就不再提示。
//   4. 「切片」页启动时先盖住，准备好了再让人点。
//   8. 打印机详情里固件号后面写明：原厂，还是原厂 + Rinkhals（launcher.py 给的 layer）。
//   9. 任务名开头的「20261227-031624-」不写，停上去看全名。
//  10. 中文界面：句子在 loft-zh.js，怎么换在 loft-words.js（排在页面最前面）。这个文件里只写英文，写到页面上的字由那边换；画在画面上的、
//      写进「切片」页的，换不到，在这里问一声。
"use strict";
(() => {
  const words = window.loftWords || { on: () => false, read: () => null, say: (text, v) => text.replace(/\{(\w+)\}/g, (m, k) => v?.[k] ?? m), wrap: (f) => f };   // 那份没取到：全是英文，别的照常
  const inZh = (text) => words.read(text) ?? text;
  // ---- 1. 摄像头：卡片、点开的大画面、摄像头墙，三处共用一路视频
  const cams = new Map();                              // 打印机编号 → 画面出不来时的说明
  const popup = Object.assign(document.createElement("canvas"), { width: 1280, height: 720, className: "loft-big", hidden: true });
  const old = $("#camImg"), dlg = $("#camDlg");
  old.after(popup);
  popup.addEventListener("dblclick", () => setCamFull(!camFullNow()));
  const printer = (id) => state.printers.find((p) => p.id === id);
  const tile = (id, what) => document.querySelector(`#wall [data-id="${CSS.escape(id)}"] ${what}`);
  const card = (id, what) => document.querySelector(`.card [data-loft-cam="${CSS.escape(id)}"] ${what}`);
  const inPopup = (id) => dlg.open && dlg.dataset.for === id && !popup.hidden;
  const tell = (id) => {
    const text = cams.get(id);
    for (const el of [card(id, "span"), tile(id, ".cam-msg"), inPopup(id) && $("#camMsg")]) {
      if (el) { el.textContent = text; el.hidden = !text; }
    }
  };
  const lines = (id) => {
    const p = printer(id), st = p?.status || {}, job = st.job || {};
    const temps = (st.temps || []).map((t) => `${inZh(t.label)} ${Math.round(t.current ?? 0)}/${Math.round(t.target ?? 0)} °C`).join("   ");
    return [[inZh(window.pillText(st, true, p)), ACTIVE.has(st.state) && [job.progress_pct != null && `${Math.round(job.progress_pct)}%`,
      job.layer != null && inZh(`layer ${job.layer}/${job.total_layers}`), job.remaining_s != null && inZh(`${fmtDur(job.remaining_s)} left`)]
      .filter(Boolean).join("   ")].filter(Boolean).join("   "), temps];
  };
  const camera = (p) => {
    if (cams.has(p.id)) return;
    cams.set(p.id, "Connecting to the camera…");
    window.loftCam(p.id, {
      words: { waiting: words.say("WAITING FOR A NEW PICTURE"), still: words.say("NO NEW PICTURE FOR {s} s"), live: words.say("LIVE"), delay: words.say("{s} s delay") },
      views: () => [card(p.id, "canvas"), tile(p.id, "canvas"), inPopup(p.id) ? popup : null],
      info: () => ({ name: printer(p.id)?.name || "", lines: lines(p.id) }),
      say: (text) => { cams.set(p.id, text); tell(p.id); },
    });
  };

  const has = (p) => p.camera?.kind && p.status?.connection === "online" && p.power?.on !== false;
  const thumb = window.thumbEl;
  window.thumbEl = (p, big = false) => {
    if (big || !has(p)) return thumb(p, big);
    camera(p);
    const text = cams.get(p.id);
    return `<button type="button" class="thumb loft-cam" data-camera data-loft-cam="${esc(p.id)}" aria-label="Camera: ${esc(p.name)}" title="Show bigger">`
      + `<canvas width="1280" height="720"></canvas><span${text ? "" : " hidden"}>${esc(text)}</span></button>`;
  };

  const open = window.openCamera;
  window.openCamera = (id) => {
    const p = printer(id), ours = p?.camera?.kind === "builtin";
    open(id);
    popup.hidden = !ours;
    if (!ours) return;
    old.onerror = old.onload = null;                   // 上游那一路是一张张大图，网络慢时很慢：关掉
    old.removeAttribute("src");
    old.hidden = true;
    popup.getContext("2d").clearRect(0, 0, popup.width, popup.height);
    camera(p);
    tell(id);
  };

  const start = window.startTile;
  window.startTile = (id) => {
    const p = printer(id), img = tile(id, "img");
    if (p?.camera?.kind !== "builtin" || !img) return start(id);
    wall.loops.set(id, {});
    if (!tile(id, "canvas")) img.after(Object.assign(document.createElement("canvas"), { width: 1280, height: 720 }));
    camera(p);
    tell(id);
  };

  window.openPanel = (id) => window.pfShell.open("control", `#/${id}`);  // More controls… → 「控制」页

  // 温度的写法和别的几页一样：「220/220 °C」，不是「220°/220°」。上游改了这个函数就照它的写
  const temp = window.fmtTemp;
  if (typeof temp === "function") window.fmtTemp = (t) => String(temp(t) ?? "").replace(/°(?=.*°)/g, "").replace("°", " °C");

  // ---- 2. 校准中
  const STEPS = { leveling: "bed leveling", auto_leveling: "bed leveling", z_offset_calibrating: "Z offset", frequency_sweeping: "vibration test" };
  const calibrating = (st, p) => {
    if (st?.connection !== "online" || p?.power?.on === false || p?.power?.starting) return "";
    if (st.busy_with) return st.busy_with[0].toUpperCase() + st.busy_with.slice(1);
    const step = st.state === "preparing" && STEPS[st.job?.sub_state];
    return step ? `Calibrating: ${step}` : "";
  };
  const text = window.pillText;
  window.pillText = (st, withStage = false, p = null) => {
    const c = calibrating(st, p);
    return c ? (withStage ? c : c.split(":")[0]) : left(p) || text(st, withStage, p);
  };
  const pill = window.pillEl;
  window.pillEl = (st, p) => {
    const html = pill(st, p), c = calibrating(st, p), l = left(p);
    return c || l ? html.replace(/class="pill" title="[^"]*"/, `class="pill ${c ? "loft-busy" : "loft-left"}" title="${esc(c || l)}"`) : html;
  };

  // ---- 3. 打印板没清
  const left = (p) => {                                // 说法和 loft-pages.js 一样
    const st = p?.status;
    if (!p?.plate || st?.connection !== "online" || p.power?.on === false || ACTIVE.has(st.state) || st.state === "unknown" || st.busy_with) return "";
    return p.plate.result === "finished" ? "Remove the finished part" : "Clear the print bed";
  };
  const ring = window.ringEl;
  window.ringEl = (st, ...rest) => {                   // 进度环在画面后面，提示条接在它后面
    const p = state.printers.find((x) => x.status === st), l = left(p);
    return ring(st, ...rest) + (l ? `<div class="loft-plate" role="status"><b>${esc(l)}</b><button type="button" class="btn" data-loft-taken="${esc(p.id)}">Done, it's clear</button></div>` : "");
  };
  document.addEventListener("click", async (e) => {
    const b = e.target.closest?.("[data-loft-taken]");
    if (!b) return;
    b.disabled = true;
    try { await api("POST", `/api/printers/${encodeURIComponent(b.dataset.loftTaken)}/plate`); } catch (err) { alert(err.message); }
    b.disabled = false;
  });

  // ---- 4. 「切片」页启动
  //   它的画面出来之后还要准备几秒。这几秒里放进去的模型会被它自己清掉，也不提示（上游 v0.6.0，实测 6 次丢了 3 次）。
  //   等不到准备好的标志，一分钟后也放开。
  //   网慢时它还会误报 Unsupported browser，重新载入就好，这里替人点，最多两次。
  //   它启动时要读的东西都读完了，才算准备好：草稿清单读过，并且 2.5 秒里没有新的请求。
  //   另外记下送出去的文件出自哪个项目（地址里的 /slicer/p/<编号>），「打印」页的 Edit in slicer 靠它找回来。
  let doc = null, veil = null, since = 0, reloads = 0, wanted = null, opening = new AbortController();
  const lift = () => { veil?.remove(); veil = null; };
  const cover = (page, text) => {
    lift();
    veil = page.createElement("div");
    veil.textContent = text;
    veil.setAttribute("role", "status");
    Object.assign(veil.style, { position: "fixed", inset: "0", zIndex: "99999", display: "grid", placeItems: "center",
      background: "rgb(24 24 24 / 72%)", color: "#fff", font: "500 18px system-ui, sans-serif", cursor: "progress" });
    for (const what of ["dragover", "drop"]) veil.addEventListener(what, (e) => { e.preventDefault(); e.stopPropagation(); });
    page.documentElement.append(veil);
  };
  const remember = (win) => {
    const send = win.fetch;
    win.fetch = async (what, how) => {
      const project = /\/slicer\/p\/([\w-]+)/.exec(win.location.pathname)?.[1];
      if (project && how?.method === "POST" && /\/slicer\/api\/jobs\/[^/]+\/send$/.test(new URL(what.url || what, win.location.href).pathname)) {
        await fetch("/print/api/projects", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ project }) }).catch(() => {});
      }
      return send.call(win, what, how);
    };
  };
  //   样子和其它页面统一（layer/loft-slicer.css），打印机按钮上写出选的是哪一台：上游写的是机型，两台都是「Kobra S1」。
  //   选了哪台只有它的页面自己知道（它存下来的那份会过时），所以从 React 当前的组件树里读；读不到就不写，按钮还是上游的样子。
  const ver = document.currentScript?.src.split("?")[1];
  let machines = {}, asked = 0;
  const dress = (page) => {
    const link = page.createElement("link");
    link.rel = "stylesheet";
    link.href = "/static/loft-slicer.css" + (ver ? `?${ver}` : "");
    page.head.append(link);
  };
  const chosen = (page) => {
    const box = page.getElementById("root") || {};
    for (const todo = [box[Object.keys(box).find((k) => k.startsWith("__reactContainer$"))]?.stateNode.current]; todo.length;) {
      const part = todo.pop(), has = part?.memoizedProps;
      if (has?.label === "Printer" && has.onPick) return has.value;
      if (part) todo.push(part.sibling, part.child);
    }
  };
  // 料槽号压在料的颜色上：上游自己挑黑字白字，橙色这种中间色它给白字（2.8:1）。黑字更清楚的那些记一笔，字色在 loft-slicer.css；认不出颜色的照上游
  const ink = (page) => {
    for (const e of page.querySelectorAll("[data-ink]")) {
      const rgb = /^rgb\((\d+), (\d+), (\d+)\)$/.exec(e.style.backgroundColor);
      const [r, g, b] = (rgb ? rgb.slice(1) : [0, 0, 0]).map((v) => (v / 255 <= 0.04045 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4));
      const dark = (0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05) ** 2 > 1.05 * 0.0603;      // 白字 1.05/(亮度+.05)，黑字 #1a1a1a 是 (亮度+.05)/.0603，看哪个大
      if (dark !== (e.dataset.loftInk === "dark")) { if (dark) e.dataset.loftInk = "dark"; else delete e.dataset.loftInk; }
    }
  };
  const label = (page) => {
    const text = page.querySelector('button[aria-label="Printer"] .pk-name'), id = text && chosen(page);
    if (!id) return;
    if (Date.now() - asked > (machines[id] ? 30000 : 3000)) {   // 名字可能被人改，隔一会儿再问一次
      asked = Date.now();
      fetch("/slicer/api/library").then((r) => r.json()).then((all) => { machines = Object.fromEntries(all.document.printers.map((p) => [p.id, p.name])); }).catch(() => {});
    }
    if (machines[id]) text.dataset.loft = machines[id];
    else delete text.dataset.loft;
  };
  // Send → Upload only 之后它写「ready to start … from your printer's screen」。在这里不对：文件到的是「打印」页，打印机上还没有。换成实情。
  // 换的是字，不是节点：React 自己那一份没变，关掉这个窗口时照样收得走
  const sent = (page) => {
    for (const e of page.querySelectorAll('.send-dialog [role="status"] :is(h3, p)')) {
      const now = e.firstChild, name = /^Uploaded to (.+) \(ready to start\)$/s.exec(now?.data)?.[1];
      if (name) now.data = words.say("Now on the Print tab, for {name}", { name });
      else if (now?.data === "You can start the print right from your printer's screen.") now.data = words.say("Nothing is printing yet. Open the Print tab and press “Print …” to start it.");
    }
  };
  setInterval(() => {
    const frame = document.querySelector('iframe[data-app="slicer"]'), now = frame?.contentDocument;
    if (!now?.body || !now.URL.includes("/slicer/")) return;
    const look = getComputedStyle(document.documentElement).colorScheme;   // 亮暗跟着本站走，loft-slicer.css 按它换颜色
    if (now.documentElement.dataset.loftTheme !== look) now.documentElement.dataset.loftTheme = look;
    const room = document.documentElement.style.getPropertyValue("--sbw");      // 上游给顶栏右边让出的滚动条那一条宽；这一页的第二行也让，右边才对得齐
    if (now.documentElement.style.getPropertyValue("--loft-sbw") !== room) now.documentElement.style.setProperty("--loft-sbw", room);
    label(now);
    ink(now);
    sent(now);
    const { performance } = frame.contentWindow;
    if (now !== doc) {
      doc = now;
      opening.abort();                                 // 页面换了，上一页里正在打开的文件不算了
      since = Date.now();
      remember(frame.contentWindow);
      dress(now);
      performance.setResourceTimingBufferSize(3000);  // 默认只记 250 条，它启动时就要 240 条左右
      cover(now, words.say("Starting the slicer…"));
    }
    const reload = now.querySelector(".browser-notice button");
    if (!veil && wanted && !reload) show(frame.contentWindow, wanted);   // 正等着重新载入的那一页，不能把文件给它
    if (!veil || !since) return;
    if (reload) {
      lift();
      if (reloads++ < 2) reload.click();
      return;
    }
    const loads = performance.getEntriesByType("resource").map((e) => ({ path: new URL(e.name).pathname, start: e.startTime, end: e.responseEnd }))
      .filter((e) => /^\/slicer\/(api|assets)\//.test(e.path) && !e.path.endsWith("/events"));
    const last = Math.max(0, ...loads.flatMap((e) => [e.start, e.end]));
    const ready = loads.some((e) => e.path === "/slicer/api/drafts" && e.end) && performance.now() - last > 2500;
    if (ready || Date.now() - since > 60000) lift();
  }, 250);

  // ---- 5. 打开网站先到「总览」（第一个标签）。刷新不算：正看着首页时刷新，还在首页
  if (!location.hash && !location.search && performance.getEntriesByType("navigation")[0]?.type !== "reload") history.replaceState(null, "", "#overview");   // 标签栏还没读地址

  // ---- 6. 在「切片」页里打开一个送来过的文件（「总览」的任务队列、「打印」页的 Edit in slicer）
  //   知道出自哪个项目就打开项目；不知道的（不是在「切片」页切的）用它自己的 File → Open G-code… 看，正在做的项目不受影响。
  window.loftSlicer = (job, name, project) => {
    opening.abort();                                   // 前一个还没读完就又点了一个：不下载了，只打开后点的
    if (!since) lift();
    pfShell.open("slicer");
    if (project) document.querySelector('iframe[data-app="slicer"]').src = `/slicer/p/${encodeURIComponent(project)}`;
    wanted = project ? null : { job, name };
  };
  const show = async (win, { job, name }) => {
    wanted = null;
    since = 0;                                         // 这块遮罩不归上面的「启动好了没有」管
    opening = new AbortController();
    const { signal } = opening;
    cover(win.document, words.say("Opening {name}…", { name }));
    try {
      const got = await fetch(`/print/api/jobs/${encodeURIComponent(job)}/file`, { signal: AbortSignal.any([signal, AbortSignal.timeout(180000)]) });
      if (!got.ok) throw new Error(`HTTP ${got.status}`);
      await openGcode(win, new File([await got.blob()], name));
    } catch (e) { if (!signal.aborted) alert(`${name}: ${e.message}`); }
    if (!signal.aborted) lift();
  };
  const openGcode = async (win, file) => {             // 它弹出选文件的窗口时，直接把文件递过去
    const input = win.HTMLInputElement.prototype, page = win.document;
    let given = false;
    input.click = function () {
      const files = new win.DataTransfer();
      files.items.add(file);
      this.files = files.files;
      given = true;
      this.dispatchEvent(new win.Event("change"));
    };
    try {
      const wait = async (find) => {
        for (let i = 0; i < 50; i++) {
          const e = find();
          if (e) return e;
          await new Promise((r) => setTimeout(r, 100));
        }
        throw new Error("the slicer has no \"Open G-code\" in its File menu");
      };
      const named = (what, text) => [...page.querySelectorAll(what)].find((e) => e.textContent.trim().startsWith(text));
      (await wait(() => named("button", "File"))).dispatchEvent(new win.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      (await wait(() => named('[role="menuitem"]', "Open G-code"))).click();
      await wait(() => given);
    } finally { delete input.click; }
  };

  // ---- 7. 页签的名字，跟着浏览器的语言。PF_APPS 里一个页签只写得下一个名字，写的是中文；上游自己这一页写死 Floor
  //   中文：Floor 改叫「设备」，打印机自带的软件也这么叫。别的语言：六个都换成英文。
  //   改的是字本身，不是用样式盖：读屏软件读到的、手机上那个下拉框里列的，都是改过的名字。
  //   页签、下拉框、装着那一页的框，都是标签栏后来才写的，所以盯着，写了就改。鼠标停上去的提示、框的名字一起改。
  //   先比较再写：写字本身也算一次改动，不比较就是自己叫醒自己，页面卡死。
  const zh = /^zh/i.test(navigator.language);
  const TABS = zh ? { floor: "设备" } : { overview: "Overview", floor: "Printers", slicer: "Slicer", print: "Print", control: "Control", people: "People" };
  const rename = () => {
    for (const e of document.querySelectorAll("#modeSeg [data-mode], #modePick option, #appsHost iframe")) {
      const name = TABS[(e.dataset.mode || e.dataset.app || e.value).replace("app:", "")];
      if (name && e.textContent && e.textContent !== name) e.textContent = name;
      if (name && e.title && e.title !== name) e.title = name;
    }
  };
  const tabs = new MutationObserver(rename);
  for (const e of [$("#modeSeg"), $("#modePick"), $("#appsHost")]) if (e) tabs.observe(e, { childList: true, characterData: true, subtree: true });
  rename();
  const apps = pfShell.apps;                           // 设置页、放大镜从这里拿名字
  pfShell.apps = () => apps().map((a) => (TABS[a.key] ? { ...a, name: TABS[a.key], full: TABS[a.key] } : a));

  // ---- 8. 固件号后面写明是哪一种；还不知道就不写。说法和 loft-pages.js 一样
  const WHY = { shutdown: "had stopped", error: "had an error", disconnected: "couldn't be reached", other: "wasn't ready" };
  const sick = (p) => {                                // 装了 Rinkhals、负责打印的程序没就绪：另起一行说。离线时不说
    if (!p.klippy || p.status?.connection !== "online") return "";
    if (p.klippy === "startup") return "At the last check, the printing software inside the printer was still starting. Look again in a few minutes.";
    return `At the last check, the printing software inside the printer ${WHY[p.klippy] || WHY.other}. Look for an error on the printer's screen. If this is still here in a few minutes, an administrator can open the printer's own control page to see why.`;
  };
  const table = window.kv;
  window.kv = (rows) => {
    const p = printer(state.detailsId), kind = { stock: "Factory", rinkhals: "Factory + Rinkhals (add-on software)" }[p?.layer];
    return table(rows.map(([k, v]) => [k, kind && k === "Firmware" ? [[v, esc(kind)].filter(Boolean).join(" · "), esc(sick(p))].filter(Boolean).join("<br>") : v]));
  };

  // ---- 9. 任务名：开头的日期编号不写，不然几条看着都一样；停上去看得到全名。说法和 loft-pages.js 一样
  //   只改这几个函数写出来的字：停止时问的那一句、详情里 File 那一行、搜索、按名字排序，用的都还是全名。上游换了写法，就照它写的
  const plain = (name) => String(name || "").replace(/^\d{8}-\d{6}-(?=\S)/, "");
  const named = (html, name) => {                      // 写着任务名的那个元素：字换短的，没有提示的补上全名
    const full = esc(name || ""), text = esc(plain(name)), parts = String(html).split(`>${full}</`), last = parts.pop();
    return full === text ? html : parts.map((s) => `${s}${s.slice(s.lastIndexOf("<")).includes(' title="') ? "" : ` title="${full}"`}>${text}</`).join("") + last;
  };
  for (const [what, name] of [["cardHTML", (p) => p.status?.job?.name], ["laneHTML", (p) => p.status?.job?.name], ["rowHTML", (p) => p.status?.job?.name], ["jobRow", (j) => j.job]]) {
    const made = window[what];
    if (typeof made === "function") window[what] = (one, ...rest) => named(made(one, ...rest), name(one));
  }
  const short = (e) => {                               // 写好了的那一句，开头是任务名：和 print-wide.js 一样
    if (!e) return;
    const name = e.textContent, text = plain(name);
    if (text !== name) Object.assign(e, { title: name, textContent: text });
    else if (e.title && plain(e.title) !== name) e.title = "";
  };
  for (const [what, where] of [["openThumb", "#thumbSub"], ["openWhy", "#whyJob"], ["renderDetails", ".det-problem .muted"]]) {      // 点开的零件图；为什么停了；详情最上面说出了什么事的那一块
    const made = window[what];
    if (typeof made === "function") window[what] = (...a) => { made(...a); short($(where)); };
  }
  const details = window.kv;                           // 详情里的 Job 那一行；下面的 File 是文件本来的名字，不动
  const theirs = words.on() ? ' translate="no"' : "";  // 这几行写的是任务、文件、插座的名字和序列号：中文界面里也照原样
  window.kv = (rows) => details(rows.map(([k, v]) => [k, k === "Job" && v ? named(`<span${theirs}>${v}</span>`, printer(state.detailsId)?.status?.job?.name)
    : theirs && v && ["File", "Plug", "Serial"].includes(k) ? `<span${theirs}>${v}</span>` : v]));

  // ---- 10. 中文界面：每隔几秒重画一次的那几块，新的一份进页面之前就换好，页面上的字一个也不用动
  window.morphChildren = words.wrap(window.morphChildren, () => state.printers.map((p) => p.name));
  //   设置里「找一项设置」：分类的名字，上游只拿英文的去比。中文的名字在这一类的每一块里藏一份，按看得见的名字也找得到
  if (words.on()) for (const [topic, name] of [["general", "General"], ["printers", "Printers"], ["people", "Alerts"], ["connections", "Connections"]]) {
    for (const part of document.querySelectorAll(`#setPane .set-part[data-topic="${topic}"]`)) part.append(Object.assign(document.createElement("span"), { hidden: true, textContent: name }));
  }

  if (typeof renderAll === "function" && state.printers.length) renderAll();
})();
