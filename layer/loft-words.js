// 「设备」「打印」两页的中文界面。句子都在 loft-zh.js，这里只管把它们用上；浏览器的语言不是中文，就什么也不做。
//   「打印」页上游自己有语言机制（i18n.js 的 t()，只有德文英文）：print_page.py 让它在中文界面里来问 table()。
//   「设备」页上游没有：它写到页面上的字，在浏览器画出来之前换成中文。只看刚改过的那几处，不扫整页。
//   只换看得见的字和提示。发给服务器、打印机的内容不经过这里；写着用户自己东西的地方（DATA）不碰；表里没有的，照样显示英文。
"use strict";
(() => {
  const html = document.documentElement, floor = document.currentScript?.dataset.for === "floor", all = window.loftZh || {};
  const LATIN = /[A-Za-z]/, tidy = (s) => s.trim().replace(/\s+/g, " ");
  const on = () => /^zh/i.test(html.lang);
  let picked = "";                                      // 「打印」页的设置里可以指定德文、英文：指定了就听它的
  try { picked = (!floor && localStorage.getItem("language")) || ""; } catch { /* 存不了东西的窗口 */ }
  if (/^zh/i.test(navigator.language) && (!picked || picked === "auto")) html.lang = "zh-CN";

  // ---- 词表：整句的（exact），带占位的（rules）。自己这一页的排在两页共用的前面
  const exact = new Map(), rules = [];
  const KIND = { n: "[\\d.,]+", w: "[\\w.-]+", a: "\\d+(?:\\.\\d+){3}", d: "\\d+ ?d(?: \\d+ ?h)?|\\d+ ?h(?: \\d+ ?(?:min|m))?|\\d+ ?(?:min|m)|[\\d.,]+ ?h|\\d+ ?s" };
  const SLOT = /\{([A-Za-z]\w*)(?::([nwadtul]))?\}/;      // {0} {1} 是句子里的按钮、链接，照字面认
  const plain = (s) => s.replace(/\{([A-Za-z]\w*):\w\}/g, "{$1}");
  const quote = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  for (const part of [all[floor ? "floor" : "print"], all.both]) {
    for (const [key, to] of Object.entries(part || {})) {
      const [, text, when] = /^(.*?)(?: ⟨(.+)⟩)?$/s.exec(key), clean = floor ? tidy(text) : text, bare = plain(clean);
      if (!exact.has(bare)) exact.set(bare, []);
      exact.get(bare)[when ? "unshift" : "push"]({ when, to: plain(to) });
      if (!SLOT.test(clean) || (!floor && part !== all.both)) continue;      // 「打印」页的句子上游自己拼好，不用认；两页共用的那几句是我们写的
      const bits = clean.split(new RegExp(SLOT, "g")), fixed = bits.filter((_, i) => i % 3 === 0);
      rules.push({ when, to: plain(to), bits, size: fixed.join("").length, hint: fixed.reduce((a, b) => (b.length > a.length ? b : a)),
        slots: bits.flatMap((name, i) => (i % 3 === 1 ? [{ name, kind: bits[i + 1] }] : [])) });
    }
  }
  const met = (r) => r.slots.some((s) => s.name === "printer");
  rules.sort((a, b) => Boolean(b.when) - Boolean(a.when) || b.size - a.size || met(b) - met(a));      // 专门为一个地方写的先认，再是固定的字多的；一样多，带打印机名的先认
  const fill = (text, values) => text.replace(/\{(\w+)\}/g, (m, k) => values?.[k] ?? m);

  // 一段时间：「3h 47m」「3h 47m 12s」「2 d 3 h」「45 min」。有小时就不写秒；写法和别的几页一样
  const time = (text) => {
    const got = {};
    for (const [, n, unit] of String(text).matchAll(/([\d.,]+) ?(d|h|min|m|s)\b/g)) got[unit === "min" ? "m" : unit] = n.replace(/^0+(?=\d)/, "");
    if (!Object.keys(got).length || /[^\d.,\sdhmins]/.test(text)) return String(text);
    const { d, h, m, s } = got, out = [];
    if (d) out.push(`${d} 天`);
    if (h && !(d && h === "0")) out.push(`${h} 小时`);
    if (m && !(h && m === "0")) out.push(d || h ? `${m} 分` : s ? `${m} 分` : `${m} 分钟`);
    if (s && !d && !h) out.push(`${s} 秒`);
    return out.join(" ");
  };

  // ---- 「设备」页：认一段字
  let names = [], local = false;                        // 页面上有的打印机；这一次的答案是不是和它在哪儿有关（有关的不记）
  const known = new Map();                              // 认过的，不再认一遍；记多了从头记
  const here = new Map();                               // 和在哪儿有关的，只在认这一段的时候记着：一段里同样的几个字要问好多遍，不记，字一多就要好几秒
  const MOST = 6;                                       // 几句连着写的，一次最多拿几句当一条去认（表里最长的一条是 6 句）
  let deep = 0;
  const make = (rule, lazy) => {
    const any = lazy ? "(.+?)" : "(.+)", mine = names.map(quote).join("|") || "(?!)";      // {printer} 只认页面上有的那几台，不然「… camera」一类的话都会被它认走
    return new RegExp(`^${rule.bits.map((b, i) => (i % 3 === 0 ? quote(b) : i % 3 === 2 ? "" : rule.bits[i + 1] in KIND ? `(${KIND[rule.bits[i + 1]]})`
      : b === "printer" ? `(${mine})` : any)).join("")}$`, "s");
  };
  const even = (s) => { let n = 0; for (const c of s) if (c === "(") n++; else if (c === ")" && --n < 0) return false; return !n; };   // 括号成对：「原因 (任务名)」里两边都可能自己带括号
  const list = (text, el) => {
    const parts = text.split(", ").map((x) => read(x, el) ?? x);
    return parts.join("、");
  };
  const match = (rule, text, el) => {                   // → { text, loose }：loose = 有一小段本该是英文说明，表里没有，照抄了
    if (!text.includes(rule.hint)) return null;
    for (const how of ["lazy", "greedy"]) {
      const m = (rule[how] ??= make(rule, how === "lazy")).exec(text);
      if (!m) return null;
      const got = {};
      let loose = false, bad = how === "lazy" && even(text) && m.slice(1).some((v) => !even(v));
      rule.slots.forEach(({ name, kind }, i) => {
        const v = m[i + 1], sub = kind === "t" || kind === "u" ? read(v, el) : null;
        if (kind === "t" && sub === null) bad = true;
        if (kind === "u" && sub === null && LATIN.test(v)) loose = true;
        got[name] = kind === "d" ? time(v) : kind === "l" ? list(v, el) : sub ?? v;
      });
      if (!bad) return { text: fill(rule.to, got), loose };
    }
    return null;
  };
  const look = (text, el) => {
    const list = exact.get(text);
    if (list) {
      if (list.some((x) => x.when)) local = true;
      const hit = list.find((x) => !x.when || el?.closest(x.when));
      if (hit) return hit.to;
    }
    let second = null;
    for (const rule of rules) {
      const hit = match(rule, text, el);
      if (hit && rule.when) { local = true; if (!el?.closest(rule.when)) continue; }
      if (hit && !hit.loose) return hit.text;
      second ??= hit;
    }
    const parts = text.split(/(?<=[.!?…]) (?=\S)/);     // 几句连着写的：每一句都认得才换
    if (parts.length > 1) {
      const out = [];
      for (let i = 0; i < parts.length;) {
        let j = Math.min(parts.length, i + MOST), said = null;
        for (; j > i; j--) if (j - i < parts.length && (said = read(parts.slice(i, j).join(" "), el)) !== null) break;
        if (said === null) return second?.text ?? null;
        out.push(said);
        i = j;
      }
      return out.join("");
    }
    return second?.text ?? null;
  };
  const read = (raw, el = null) => {                    // 不认识就答 null
    const text = tidy(raw);
    if (!LATIN.test(text)) return null;
    if (known.has(text)) return known.get(text);
    if (here.has(text)) { local = true; return here.get(text); }
    const before = local;
    local = false;
    deep++;
    try {
      const said = look(text, el);
      if (local) here.set(text, said); else { if (known.size > 5000) known.clear(); known.set(text, said); }
      return said;
    } finally { local ||= before; if (!--deep) here.clear(); }
  };

  // ---- 「设备」页：写着用户自己东西的地方。这里只认表里专门为这个地方写的那几句（带 ⟨…⟩ 的），别的一律不碰
  const SKIP = "script, style, title, svg, [translate=no]";
  const DATA = [
    ".card-name h3", ".card-name p", ".lc-printer b", ".lc-printer small", ".ln-main h3", "article.card",
    ".job-name:not(.none, .conn-note)", ".ln-job:not(.none)", "div.lc-job:not(.none)", "div.lc-location", ".job-row b", ".det-problem > .muted", ".nperson-head b", "th[scope=row]", ".usage-table td:first-child",
    '.loc-head[data-lane-head]:not([data-lane-head^="status:"]) .loc-name', ".lane-row:not(:has(.lane-dot)) > span", "label:has(> [data-loc]) > span", "label:has(> [data-group]) > span",
    '[data-unfilter]:not([data-unfilter^="status:"])', ".tag-pill", ".tag-printers label", ".fit-pick label", ":is([data-plug-pick], [data-assign-plug], [data-hist=printer]) > option:not([value=''])", "#addLoc option", "#locSelect option", "#accountBody .kv dd", ".power-warn .field b", ".pick-list b", "figcaption b",
    "#dashName", "#detailsTitle", "#detailsSub", "#thumbTitle", "#thumbSub", "#camTitle", "#screenTitle", "#whyJob", "#panelSub", "#slotSub",
    "#fbCrumbs *", ".fb-name", ".fb-item", ".pnl-file b", ".pnl-files span", ".pnl-files small", "#setPrinters .set-row b", "#setPrinters .set-row small", ".find-words b",
  ].filter((s) => { try { return html.matches(s) || true; } catch { return false; } }).join(", ");
  const theirs = (el) => el.matches(DATA);
  const only = (raw, el) => {
    const text = tidy(raw), hit = exact.get(text)?.find((x) => x.when && el.closest(x.when));
    if (hit) return hit.to;
    for (const rule of rules) if (rule.when && el.closest(rule.when)) { const said = match(rule, text, el); if (said) return said.text; }
    return null;
  };

  const ATTRS = ["title", "aria-label", "placeholder", "alt", "data-title"];
  const attr = (el, name) => {
    const v = el.getAttribute(name);
    if (!v || !LATIN.test(v)) return;
    const said = theirs(el) ? only(v, el) : read(v, el);
    if (said !== null && said !== v) el.setAttribute(name, said);
  };
  const write = (node, text) => {                       // 前后的空格留着：有的是用来和旁边隔开的
    const [, a, b] = /^(\s*).*?(\s*)$/s.exec(node.data), next = `${a}${text}${b}`;
    if (node.data !== next) node.data = next;
  };
  const own = (el) => {                                 // 这个元素自己的字。中间夹着按钮、链接、粗体的，先当一整句认
    const nodes = [...el.childNodes].filter((n) => n.nodeType !== 8);
    if (el.localName === "textarea" || !nodes.some((n) => n.nodeType === 3 && LATIN.test(n.data))) return;
    const kids = nodes.filter((n) => n.nodeType === 1), data = theirs(el);
    if (el.localName === "option" && !el.hasAttribute("value")) el.value = el.value;      // 没写 value 的选项，交出去的就是这行字：先把英文的记下
    if (kids.length && kids.length < 10 && !data) {
      let i = 0;
      const said = read(nodes.map((n) => (n.nodeType === 1 ? `{${i++}}` : n.data)).join(""), el), gaps = said?.split(/\{\d\}/);
      if (said && [...said.matchAll(/\{(\d)\}/g)].map((m) => m[1]).join() === kids.map((_, k) => k).join()) {
        const texts = gaps.map(() => []);
        let at = 0;
        for (const n of nodes) if (n.nodeType === 1) at++; else if (n.nodeType === 3) texts[at].push(n);
        gaps.forEach((gap, k) => {
          const [first, ...rest] = texts[k];
          for (const n of rest) if (n.data) n.data = "";
          if (first) { if (first.data !== gap) first.data = gap; }
          else if (gap) el.insertBefore(document.createTextNode(gap), kids[k] || null);
        });
        return;
      }
    }
    for (const n of nodes) {
      if (n.nodeType !== 3) continue;
      const said = data ? only(n.data, el) : read(n.data, el);
      if (said !== null) write(n, said);
    }
  };
  const one = (el) => {
    for (const name of ATTRS) if (el.hasAttribute(name)) attr(el, name);
    own(el);
  };
  const tree = (top) => {
    const walk = document.createTreeWalker(top, 1, { acceptNode: (el) => (el.matches(SKIP) ? 2 : 1) });
    for (let el = top; el; el = walk.nextNode()) if (el.nodeType === 1) one(el);
  };

  // 上游定时重画的那几块（morph）：新的一份还没进页面就先换好，和页面上的一样就一个字也不动
  let roster = () => [];
  const meet = () => {                                  // 打印机改了名、多了一台：带打印机名的句子要重新认
    const now = roster().filter(Boolean).sort((a, b) => b.length - a.length);
    if (now.join("\n") === names.join("\n")) return;
    names = now;
    known.clear();
    for (const r of rules) if (met(r)) r.lazy = r.greedy = undefined;
  };
  const wrap = (old, who) => {
    if (!floor || typeof old !== "function") return old;
    roster = () => { try { return who(); } catch { return []; } };
    return function (into, from) {
      if (from.nodeType === 11 && on() && !into.closest(SKIP)) {
        meet();
        let host = null, inner = null;                  // 照着它要去的地方搭一个空架子：有的字在不同地方说法不一样。架子不在页面里，图不会去下载
        for (let p = into; p; p = p.parentElement) {
          const copy = from.ownerDocument.importNode(p, false);
          if (host) copy.append(host); else inner = copy;
          host = copy;
        }
        inner.append(from);
        for (const el of [...inner.children]) if (!el.matches(SKIP)) tree(el);
        own(inner);
        from.append(...inner.childNodes);
      }
      return old.apply(this, arguments);
    };
  };

  // 别的都是上游直接写的：写完、还没画出来的时候（MutationObserver 排在画面前面）换掉
  const later = new Set();                              // 网页还在一段段收：收到一半的那句等它收全
  const open = () => {
    const set = new Set();
    if (document.readyState === "loading") for (let n = document; n; n = n.lastChild) set.add(n);
    return set;
  };
  const seen = (records) => {
    if (!on()) return;
    meet();
    const half = open(), done = new Set(), todo = new Set(later);
    later.clear();
    const word = (el) => {
      if (!el || el.nodeType !== 1 || done.has(el) || !el.isConnected || el.closest(SKIP)) return;
      if (half.has(el)) { later.add(el); return; }
      done.add(el);
      own(el);
    };
    const whole = (top) => {
      if (!top.isConnected || top.closest(SKIP)) return;
      const walk = document.createTreeWalker(top, 1, { acceptNode: (el) => (el.matches(SKIP) ? 2 : 1) });
      for (let el = top; el; el = walk.nextNode()) {
        if (done.has(el)) continue;
        for (const name of ATTRS) if (el.hasAttribute(name)) attr(el, name);
        word(el);
      }
    };
    for (const el of todo) word(el);
    for (const r of records) {
      if (r.type === "attributes") { if (r.target.isConnected && !r.target.closest(SKIP)) attr(r.target, r.attributeName); }
      else if (r.type === "characterData") word(r.target.parentElement);
      else { word(r.target); for (const n of r.addedNodes) if (n.nodeType === 1) whole(n); }
    }
    watch.takeRecords();                                // 自己刚写的不用再看一遍
  };
  const watch = new MutationObserver(seen);

  // ---- 「打印」页：上游的 t() 每次写字都来问；它的程序装好之前（要先等 1.4 MB 的三维库）先把网页里现成的字换掉
  let asked = false;
  const answer = (key, text, values) => {
    const list = exact.get(text), hit = list?.find((x) => x.when === key) || list?.find((x) => !x.when);
    return hit ? hit.to.replace(/\{(\w+)\}/g, (m, k) => values?.[k] ?? values?.n ?? m) : null;
  };
  const table = (key, raw, params, n) => {              // raw：上游的英文原句，单复数的是个函数
    asked = true;
    if (!on()) return null;
    try {
      const count = { valueOf: () => n, toString: () => "{n}" };
      const text = typeof raw === "function" ? raw(new Proxy({}, { get: (_, k) => (k === "n" ? count : `{${String(k)}}`) })) : raw;
      return answer(key, text, { ...params, ...(n === undefined ? {} : { n: params.n ?? n }) });
    } catch { return null; }
  };
  const early = () => {
    if (asked || !on()) return;
    const half = open();
    for (const el of document.querySelectorAll("[data-i18n]")) {
      const said = !half.has(el) && answer(el.dataset.i18n, el.textContent, null);
      if (said) el.textContent = said;
    }
    for (const name of ["aria-label", "title", "placeholder"]) {
      for (const el of document.querySelectorAll(`[data-i18n-${name}]`)) {
        const said = answer(el.getAttribute(`data-i18n-${name}`), el.getAttribute(name) || "", null);
        if (said) el.setAttribute(name, said);
      }
    }
    first.takeRecords();
  };
  const first = new MutationObserver(early);

  // ---- 我们自己加的字（loft.js、print-wide.js、loft-cam.js）也从这一份词表里取
  const say = (text, values) => {
    const list = on() && exact.get(floor ? tidy(text) : text);
    return fill((list && (list.find((x) => !x.when) || list[0]).to) || text, values);
  };
  const puts = new Map();                               // 「打印」页能当场换语言：写过的记着，换了就重写
  const put = (el, text, values, name = "textContent") => {
    if (!puts.has(el)) puts.set(el, {});
    puts.get(el)[name] = [text, values];
    const said = say(text, values);
    if (name in el) { if (el[name] !== said) el[name] = said; } else el.setAttribute(name, said);
    return el;
  };
  new MutationObserver(() => {
    for (const [el, props] of puts) for (const [name, [text, values]] of Object.entries(props)) if (el.isConnected) put(el, text, values, name); else puts.delete(el);
  }).observe(html, { attributes: true, attributeFilter: ["lang"] });

  if (floor) {
    if (on()) {
      watch.observe(document, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS });
      document.addEventListener("DOMContentLoaded", () => seen(watch.takeRecords()));      // 最后收到的那一截可能还没轮到看：一起看，不然 seen() 末尾会把它丢掉
      for (const name of ["alert", "confirm", "prompt"]) {
        const old = window[name];
        window[name] = (text, ...rest) => { meet(); return old.call(window, text === undefined ? text : read(String(text)) ?? text, ...rest); };
      }
    }
  } else {
    first.observe(document, { subtree: true, childList: true });
    document.addEventListener("DOMContentLoaded", () => { early(); first.disconnect(); });
  }
  window.loftWords = { on, say, put, read: (text, el) => { if (!on()) return null; meet(); return read(text, el); }, table, time: (text) => (on() ? time(text) : text), tree, wrap };
})();
