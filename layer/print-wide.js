// 「打印」页的补充（由 print_page.py 放进页面，排在上游脚本之后）。只搬动现成的元素，上游的功能都还在原来的元素上。
//   1. 宽屏分栏：打印机 | 待打印的文件 | 快速切片（两栏）。窄屏仍是一列。
//   2. 打印机卡片上直接有摄像头画面（和首页共用一路视频）。
//   3. 列出从「切片」页送来的文件：看样子、回切片页再改、删；点 Print 走上游自己的打印对话框。
//   4. 按下 Start print，「床面已清空」那个勾就取消：再开一次之前要重新看过床面、重新勾。
//   5. 打印板上还有东西的，状态和别的几页说同一句话，不写 Ready；几台打印机的次序也和别的几页一样。
//   这个文件里只写英文；中文在 loft-zh.js，由 loft-words.js 按这一页的语言给。
//   6. 名字开头的日期编号不写（停上去看全名）；「History」里的时间换成看页面的人那里的，和 Ready to print 那张清单一样。
//   7. 「ACE spools」、选料槽、烘干那几块，只在知道这一台有 ACE 的时候才摆出来；没有 ACE 的，它们永远是空的。
const $ = (id) => document.getElementById(id);
const make = (tag, cls = "", text = "") => Object.assign(document.createElement(tag), { className: cls, textContent: text });
const page = $("page-start");
const plain = (name) => String(name).replace(/^\d{8}-\d{6}-(?=\S)/, "");      // 只管显示：开头的「20261227-031624-」不写，和 loft-pages.js 一样。开打、下载、删除、确认框里用的都还是全名

const fill = (text, v) => text.replace(/\{(\w+)\}/g, (m, k) => v?.[k] ?? m);
const words = window.loftWords || { say: fill, read: () => null, time: (text) => text,       // 那份没取到：全是英文，别的照常
  put: (e, text, v, name = "textContent") => { if (name in e) e[name] = fill(text, v); else e.setAttribute(name, fill(text, v)); return e; } };
const slicerTab = /^zh/i.test(navigator.language) ? "切片" : "Slicer";   // 「切片」那个页签在这个人眼前叫什么（loft.js 第 7 节），跟的是浏览器

// ---- 1. 分栏
const section = (id) => $(id).closest("section");
const files = make("section", "card loft-files");
const quick = make("div", "loft-head");
quick.append(words.put(make("h2"), "Quick slice"), words.put(make("p", "note"), "One model with Anycubic's own profiles: steps 1 and 2, then Slice. For anything more, use the {tab} tab.", { tab: slicerTab }));
section("drop").prepend(quick);
// 记录、统计两个入口挪到顶栏下面那一行，和 Floor 的「Job history」一个位置
const links = section("h-open");
document.documentElement.classList.toggle("framed", window.top !== window);
$("device").before($("h-open"), $("st-open"));
links.remove();
const column = (name, ...items) => {
  const col = make("div", `loft-col loft-col-${name}`);
  col.append(...items);
  return col;
};
page.append(
  column("printer", $("overview"), $("printer-card")),
  column("files", files, $("print-dialog")),
  column("quick", column("model", section("drop")), column("settings", section("slot-choice"), section("slice"))),   // 先选好设置，再按 Slice
);

// ---- 2. 摄像头：打印页按 IP 认机器，PrintFloor 有自己的编号，按 IP 对上
const shot = make("div", "loft-shot");
const canvas = Object.assign(make("canvas"), { width: 1280, height: 720 });
const caption = make("span"), CONNECTING = "Connecting to the camera…";
const captionSay = (text) => { caption.textContent = words.read(text) ?? text; };
captionSay(CONNECTING);
shot.append(canvas, caption);
$("printer-card").querySelector(".head-row").after(shot);
const shown = () => $("printer-card").dataset.for || "";
const visible = () => document.visibilityState === "visible" && (!window.frameElement || window.frameElement.getClientRects().length > 0);
const cameras = new Map();                           // PrintFloor 的编号 → 画面出不来时的说明
let eyes = null, current = "";                       // 打印页的编号 → 它的画面是 PrintFloor 的哪一台（null = 还没读到）；现在放的是哪一台的
function camerasMeet(mine, floor) {                  // 和第 5 节读到的一起对：有人在设置里对调了两台的 IP，画面也跟着换过去
  eyes = new Map(mine.map((p) => [p.id, floor.find((f) => f.host === p.ip && f.camera?.kind)?.id]));
  for (const p of mine) {
    const id = eyes.get(p.id);
    if (!id || cameras.has(id)) continue;
    cameras.set(id, CONNECTING);
    window.loftCam(id, {
      words: { waiting: words.say("WAITING FOR A NEW PICTURE"), still: words.say("NO NEW PICTURE FOR {s} s"), live: words.say("LIVE"), delay: words.say("{s} s delay") },
      views: () => [eyes.get(shown()) === id ? canvas : null],
      info: () => ({ name: window.loftPrint.printers().find((x) => eyes.get(x.id) === id)?.name || "" }),
      say: (text) => {
        cameras.set(id, text);
        if (eyes.get(shown()) === id) captionSay(text);
      },
    });
  }
  cameraSwitch();
}
function cameraSwitch() {
  if (!eyes) return;                                 // 还不知道有没有画面：那一格照样占着。先收起来、读到了再放出来，下面的「暂停」「停止」就会往下移一整个画面的高度
  const id = eyes.get(shown());
  if (id === current) return;
  current = id;
  canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
  shot.hidden = !id;
  captionSay(cameras.get(id) || "");
}
new MutationObserver(() => { cameraSwitch(); mark(); }).observe($("printer-card"), { attributes: true, attributeFilter: ["data-for"] });

// ---- 3. 从「切片」页送来的文件
const list = make("ul", "list");
const empty = words.put(make("p", "note"), "Nothing here yet. On the {tab} tab, slice a model, then choose Send → Upload only. The file shows up here; nothing prints until you start it.", { tab: slicerTab });
const heading = words.put(make("h2"), "Ready to print");
const more = make("button", "", "");
files.append(heading, empty, list, more);
const FIRST = 10;
let drawn = "", known = null, all = false;
const starts = [];                                   // 没打过的文件那个 Print 按钮，和它是给哪台切的
const gone = new Set();                              // 删掉的：正在路上的旧清单里可能还有它，不能又冒出来
more.onclick = () => { all = !all; drawn = ""; filesLoad(); };

// 看：零件的样子可以转，可以拉到任意一层；旁边是切片时算出来的数
const view = make("dialog", "loft-view"), stage = make("canvas"), layer = Object.assign(make("input"), { type: "range", min: 1 });
const viewName = make("h2"), viewFacts = make("p", "muted"), viewLayer = make("output"), viewClose = words.put(make("button"), "Close");
const layerRow = make("label", "loft-layer"), layerName = words.put(make("span"), "Layer"), viewHead = make("div", "loft-title");
let shape = null, turn = 0.6, colors = [];
layerRow.append(layerName, layer, viewLayer);
viewHead.append(viewName, viewClose);
view.append(viewHead, stage, layerRow, viewFacts);
document.body.append(view);
stage.setAttribute("role", "img");
words.put(stage, "The part. Drag to turn it.", {}, "aria-label");
words.put(layer, "Show the part up to this layer", {}, "aria-label");
viewClose.onclick = () => view.close();
view.onclick = (e) => { if (e.target === view) view.close(); };
const draw = () => {
  if (!shape) return;
  viewLayer.textContent = `${layer.value} / ${shape.total}`;
  window.loftShape(stage, shape, { layer: Number(layer.value), turn, colors });
};
layer.oninput = draw;
stage.onpointerdown = (e) => { stage.setPointerCapture(e.pointerId); };
stage.onpointermove = (e) => { if (e.buttons) { turn += e.movementX / 150; draw(); } };
new ResizeObserver(draw).observe(stage);
async function look(j, facts) {
  shape = null;
  stage.getContext("2d").clearRect(0, 0, stage.width, stage.height);
  Object.assign(viewName, { textContent: plain(j.model).replace(/\.gcode$/i, ""), title: j.model });
  viewFacts.textContent = words.say("Reading the file…");
  layerRow.hidden = true;
  view.showModal();
  const got = await window.loftPrint.api(`/print/api/jobs/${j.job}/shape`).catch((e) => ({ error: e.message }));
  if (!view.open) return;
  viewFacts.textContent = got.error ? words.say("No picture: {why}", { why: got.error }) : [...facts, `${got.size.map((n) => Number(n).toFixed(1)).join(" × ")} mm`].filter(Boolean).join(" · ");
  if (got.error) return;
  shape = got;
  colors = [];
  for (const f of j.filaments || []) colors[f.index] = f.color;
  layer.max = layer.value = shape.total;
  layerRow.hidden = false;
  draw();
}

// 再改：回到切出这个文件的那个项目。早先送来的、或者没存过的，只能打开项目列表让人自己找
function edit(project) {
  const shell = window.top.pfShell;
  const where = project ? `/slicer/p/${encodeURIComponent(project)}` : "/slicer/projects";
  if (!shell) { window.open(where); return; }
  shell.open("slicer");
  window.top.document.querySelector('iframe[data-app="slicer"]').src = where;
}

// 送来、打过的时刻：服务端写的是「2026-12-27 16:16」，没带时区。那是它那个容器的钟，compose.yaml 里定的是 UTC。这里换成看页面的人那里的时间，写法不变；不是这个写法的（上游改了）照原样写
function when(text) {
  const at = /^\d{4}-\d\d-\d\d \d\d:\d\d$/.test(text) ? new Date(`${text.replace(" ", "T")}:00Z`) : NaN;
  if (Number.isNaN(Number(at))) return text;
  const two = (n) => String(n).padStart(2, "0");
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())} ${two(at.getHours())}:${two(at.getMinutes())}`;
}

async function filesLoad() {
  // meant：哪个文件是给哪台切的，答的就是那台的编号。名字由服务端对（print_page.py），这里不算短名
  const [history, projects, meant] = await Promise.all(["history", "projects", "meant"].map((what) => window.loftPrint.api(`/print/api/${what}`)));
  const sent = history.filter((j) => j.kind === "job" && /\.gcode$/i.test(j.model || "") && !gone.has(j.job)), jobs = all ? sent : sent.slice(0, FIRST);
  more.hidden = sent.length <= FIRST;
  words.put(more, all ? "Show fewer" : "Show all {n}", { n: sent.length });
  times.clear();
  for (const j of history) for (const x of [j.kind === "job" && [j.job, j.time], ...(j.bookings || []).map((b) => [b.id, b.time])]) if (x) times.set(...x);
  dress();
  const key = JSON.stringify([jobs, projects, meant, window.loftPrint.printers(), document.documentElement.lang]);
  if (key === drawn) return;
  drawn = key;
  const fresh = new Set(known ? jobs.map((j) => j.job).filter((id) => !known.has(id)) : []);
  known = new Set(jobs.map((j) => j.job));
  empty.hidden = jobs.length > 0;
  starts.length = 0;
  list.replaceChildren(...jobs.map((j) => {
    const li = make("li", fresh.has(j.job) ? "loft-new" : "");
    const v = j.values || {}, printed = (j.printed || []).length;
    const colors = make("span", "loft-colors");
    for (const f of j.filaments || []) {
      const dot = make("span", "swatch");
      dot.style.background = f.color;
      dot.title = `${f.type} ${f.color}`;
      colors.append(dot);
    }
    const title = make("div", "loft-title");
    title.append(Object.assign(make("strong", "", plain(j.model).replace(/\.gcode$/i, "")), { title: j.model }), colors);
    const facts = [v.print_time && words.time(v.print_time), v.filament_g && `${Number(v.filament_g).toFixed(1)} g`, [...new Set((j.filaments || []).map((f) => f.type))].join(" + "), j.quality];
    const start = make("button", printed ? "" : "primary", words.say(printed ? "Print again …" : "Print …"));
    const printer = window.loftPrint.printers().find((p) => p.id === meant[j.job]);   // 「切片」页上选的是哪台，这里就先选好哪台；在开打的对话框里还能换
    if (!printed) starts.push([start, printer?.id]);
    start.onclick = async () => {
      if (printer) await window.loftPrint.printerSwitch(printer.id);
      window.loftPrint.printDialog(j);
    };
    const see = make("button", "", words.say("View"));
    see.onclick = () => look(j, [...facts, v.layers && words.say("{n} layers", { n: v.layers })]);
    const change = make("button", "", words.say("Edit in slicer"));
    change.title = words.say(projects[j.job] ? "Opens the project this file was sliced from" : "The project of this file isn't known: opens the list of projects");
    change.onclick = () => edit(projects[j.job]);
    const file = Object.assign(make("a", "btn", words.say("Download")), { href: `/print/api/jobs/${j.job}/file` });
    const remove = make("button", "", words.say("Delete"));
    remove.onclick = async () => {
      if (!confirm(words.say("Delete \"{model}\"? The file can't be brought back. The project in the slicer stays.", { model: j.model }))) return;
      Object.assign(remove, { disabled: true, textContent: words.say("Deleting…") });
      const failed = await window.loftPrint.api(`/print/api/jobs/${j.job}`, { method: "DELETE" }).then(() => "", (e) => e.message);
      if (failed && failed !== "HTTP 404") {            // 404 = 别的窗口已经删了
        Object.assign(remove, { disabled: false, textContent: words.say("Delete") });
        alert(words.say("\"{model}\" was not deleted: {why}", { model: j.model, why: failed }));
        return;
      }
      gone.add(j.job);
      li.remove();
      filesLoad().catch(() => {}); window.loftPrint.historyLoad();
    };
    const buttons = make("div", "buttons");
    buttons.append(start, see, change, file, remove);
    li.append(title, make("div", "muted", facts.filter(Boolean).join(" · ")),
      make("div", "muted", [printer && words.say("For {printer}", { printer: printer.name }), words.say("Sent {when}", { when: when(j.time) }),
        printed && words.say("printed {n}× (last {when})", { n: printed, when: when(j.printed.at(-1)) })].filter(Boolean).join(" · ")), buttons);
    return li;
  }));
  mark();
  if (fresh.size) $("announce").textContent = words.say("New file from the {tab} tab.", { tab: slicerTab });
}
(async () => {
  for (;;) {
    if (visible() || !known) await filesLoad().catch(() => {});
    await new Promise((r) => setTimeout(r, 5000));
  }
})();

// ---- 4. 「床面已清空」的勾只管一次开打
// 按下去之后，上游每走一步都往 pd-status 里写一句（正在发、开成了、出了什么错），那个勾却一直留着：没开成、不知道开没开的，
// 马上又能再按一次。那时板上可能已经有东西了，所以一有话就取消，要人重新看过床面再勾。
const bed = $("pd-bed");
new MutationObserver(() => {
  if (!bed.checked || !$("pd-status").textContent) return;
  bed.checked = false;
  bed.dispatchEvent(new Event("change"));   // 上游照这个勾定 Start print 能不能按
}).observe($("pd-status"), { childList: true });

// ---- 5. 打印板上还有东西的那台：读 PrintFloor 记着的（/api/printers 的 plate），和别的几页同一个来源、同一句话
// 上游只知道打印机闲着，就写 Ready。它自己的状态不动（每两秒会重写一次），我们的那句排在后面；它写的是不是「闲着」由 idle() 盯着记一笔，样式里再定显示哪个：
// 一开打，它马上换成 Printing，用不着等我们下一次去读。读不到就把我们的收起来，还是上游原来的样子。这里只说，不拦：按钮照样能点。
const left = new Map();                              // 打印页自己的编号 → 那句话
let order = [], asked = 0, missed = 0, chosen = "";
let nobody = false, box = {};                        // 一台打印机都没有；第 7 节：编号 → 有没有 ACE（上次记下的先读进来），编号 → 连着几秒说连上了、没有料槽
const quiet = new Map();
try { box = JSON.parse(localStorage.getItem("loft-ace")) || {}; } catch { /* 存不了东西的窗口 */ }
function leftSay(p) {                                // 哪些时候算，和 loft.js 的 left() 一样
  const st = p?.status;
  if (!p?.plate || st?.connection !== "online" || p.power?.on === false || ["printing", "preparing", "paused", "unknown"].includes(st.state) || st.busy_with) return "";
  return p.plate.result === "finished" ? "Remove the finished part" : "Clear the print bed";
}
const idle = (badge) => {                            // 上游说闲着（ready）、打完了（done）；别的都不算，照它写的显示
  const on = badge.classList.contains("ready") || badge.classList.contains("done");
  if (on !== "loftIdle" in badge.dataset) { if (on) badge.dataset.loftIdle = "1"; else delete badge.dataset.loftIdle; }
};
function say(badge, text) {                          // badge：上游写状态的那个；认不出来（上游改版了）就什么也不做
  if (!badge) return;
  text &&= words.say(text);
  let mine = badge.nextElementSibling;
  if (!mine?.dataset.loftLeft) {
    if (!text) return;
    mine = make("span", "badge loft-left");
    mine.dataset.loftLeft = "1";
    badge.after(mine);
    idle(badge);
    new MutationObserver(() => idle(badge)).observe(badge, { attributes: true, attributeFilter: ["class"] });
  }
  if (mine.hidden === !text && mine.dataset.text === text) return;
  mine.hidden = !text;
  mine.dataset.text = text;
  mine.replaceChildren(make("span", "dot"), text);
}
// 次序照 /api/printers（别的几页都是它）。只挪卡片在页面上的位置，上游自己那份清单不动：默认选中哪台、「切片」页选了哪台这里就是哪台，都照旧
function sort() {
  const box = $("overview"), cards = [...box.children], place = (card) => order.indexOf(card.dataset.id);
  if (cards.some((card) => place(card) < 0)) return;   // 有一台对不上（刚添的、这一页另有的），就不排
  const want = [...cards].sort((a, b) => place(a) - place(b));
  if (want.every((card, i) => card === cards[i])) return;
  const on = cards.find((card) => card === document.activeElement);
  box.append(...want);
  on?.focus({ preventScroll: true });
}
function mark() {
  chosen = shown() || chosen;
  aceShow();
  sort();
  for (const card of $("overview").children) if (card.dataset.id) say(card.querySelector(".badge"), left.get(card.dataset.id) || "");
  say($("p-state"), left.get(chosen) || "");
  for (const [start, id] of starts) start.classList.toggle("primary", !left.has(id || chosen));   // 板上还有东西的，不用最显眼的蓝色请人去按
}
async function leftLoad() {                          // 哪一台是哪个 IP，每次都和状态一起重读：随时可能有人添一台、对调两台的 IP，那句话不能留在错的那台
  const soon = { signal: AbortSignal.timeout(8000) };
  const [mine, r] = await Promise.all([window.loftPrint.api("/print/api/settings", soon), fetch("/api/printers", soon)]);
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  nobody = mine.values.printers.length === 0;
  const floor = await r.json(), hosts = new Map(mine.values.printers.map((p) => [p.id, p.ip]));
  camerasMeet(mine.values.printers, floor);
  left.clear();
  order = floor.map((p) => [...hosts].find(([, ip]) => ip === p.host)?.[0]).filter(Boolean);
  for (const [id, ip] of hosts) {
    const text = leftSay(floor.find((p) => p.host === ip));
    if (text) left.set(id, text);
  }
}
new MutationObserver(() => {                         // 有人在设置里换了语言：上游自己的字当场换，我们写的也跟着
  mark();
  captionSay(cameras.get(current) || "");
  filesLoad().catch(() => {});
}).observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
for (const [e, text] of [[$("s-language").closest("fieldset").querySelector("legend"), "Sprache / Language"], [document.querySelector('label[for="s-language"]'), "Sprache / Language"]]) words.put(e, text);   // 上游这两处没有编号，三种语言都写成一样
new MutationObserver(mark).observe($("overview"), { childList: true });   // 打印机的清单变了，上游会重画这几张卡片
(async () => {
  for (;;) {
    if (visible() && Date.now() - asked >= 5000) {   // 看不见的时候不问；一看见就问，别的页上刚点过「已取走」的马上变
      asked = Date.now();
      try { await leftLoad(); missed = 0; } catch { if (++missed >= 3) left.clear(); }   // 偶尔一次没读到不算，连着三次就当不知道
      mark();
    }
    aceShow(true);
    await new Promise((r) => setTimeout(r, 1000));
  }
})();

// ---- 6. 上游写的名字和时刻：打印机卡片上的文件名，「History」里每一条
// 只改看得见的字：重印、下载、删除用的是它自己手里那一份。它一重画就再改一遍；对不上写法的（上游改了版）照它写的。
// 「Statistics」里没有时刻，只有服务端按月合计好的数，不动。
const times = new Map();                             // 送来的文件、每一笔用料的编号 → 服务端写的时刻
const wrote = new Map();                             // 上游写成的样子 → 换好的
const short = (e) => {
  if (!e) return;
  const name = e.textContent, text = plain(name);
  if (text !== name) Object.assign(e, { title: name, textContent: text });
  else if (e.title && plain(e.title) !== name) e.title = "";      // 换了一个文件，全名不能还是上一个的
};
function dress() {
  short($("p-file"));
  for (const card of $("overview").children) short(card.querySelector(".p-info"));
  for (const li of $("history").children) {
    short(li.querySelector("strong"));
    const meta = li.querySelector("strong + .muted"), at = times.get(li.dataset.id);        // 「 Dec 27, 2026, 4:16 PM · 0.20mm …」：第一个「 · 」前面的是时刻
    if (meta && at) put(meta, meta.textContent.replace(/^ [^·]+(?= · )/, () => ` ${when(at)}`));
    for (const row of li.querySelectorAll(".usage[data-booking]")) {
      const said = row.querySelector("span"), mine = times.get(row.dataset.booking), [, was] = /^\S+ ([^·]+) · /.exec(said?.textContent) || [];      // 「Printed Dec 27, 8:21 PM · 54.9 g」
      if (!was || !mine) continue;
      wrote.set(was, when(mine));
      put(said, said.textContent.replace(was, () => when(mine)));
      const pick = row.querySelector(".assign[aria-label]");
      if (pick) pick.setAttribute("aria-label", pick.getAttribute("aria-label").replace(was, () => when(mine)));
    }
  }
  const note = $("history-status");                  // 「… of Dec 27, 8:21 PM assigned to …」：一笔用料归好以后回的那句话
  for (const [was, now] of wrote) put(note, note.textContent.replace(was, () => now));
}
const put = (e, text) => { if (e.textContent !== text) e.textContent = text; };
for (const [id, how] of [["history", { childList: true }], ["history-status", { childList: true }], ["p-file", { childList: true }], ["overview", { childList: true, subtree: true }]]) new MutationObserver(dress).observe($(id), how);

// ---- 7. 有没有 ACE
// 那几块（哪几块写在 print-wide.css 里）平时收着，知道这一台有 ACE 才放出来：不然没有 ACE 的，一打开先看到「No ACE data – printer not connected?」，
// 过几秒才收掉，还把下面的按钮往上顶。
//   · 报过料槽的就是有。连着、又五秒没有报过的才算没有：连上以后它晚一步才报。记在这个浏览器里，下次一打开就摆对。
//   · 还不知道的：连着，先不放，等上面那两条；没连上，就放出来，上游那句「printer not connected?」说的正是实情。
//   · 一台打印机都没有的也不放：那几块会一直写着「Loading …」。
function aceShow(second) {                           // second：一秒一次的那种，才往下数；别的是换了一台、状态刚到，当场就要摆对
  const states = window.loftPrint.states(), before = JSON.stringify(box);
  for (const [id, s] of Object.entries(states)) {
    if (s.units?.length) { box[id] = true; quiet.delete(id); }
    else if (s.connected && second) {
      quiet.set(id, (quiet.get(id) || 0) + 1);
      if (quiet.get(id) >= 5) box[id] = false;
    }
  }
  let id = shown();                                  // 刚换了一台、数还没到的那一会儿是空的：上游一换就把新的编号存成 printer
  if (!id) try { id = localStorage.getItem("printer"); } catch { /* 存不了东西的窗口 */ }
  document.documentElement.classList.toggle("loft-ace", !nobody && (box[id || chosen] ?? states[id || chosen]?.connected === false));
  if (JSON.stringify(box) !== before) try { localStorage.setItem("loft-ace", JSON.stringify(box)); } catch { /* 存不了东西的窗口 */ }
}
