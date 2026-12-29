// 同一个浏览器里开着几个窗口时，长时间不断的连接只开一份：一个窗口去取，取到什么都分给别的窗口。
//   为什么要省：浏览器对一个网站最多同时开 6 条连接（HTTP/1.1），几个窗口合着算。三个窗口各取两路画面、各听一路状态就占满了，
//   「停止打印」「关灯」排在后面发不出去（开三个窗口试过：关灯的请求 15 秒还没发出去）。
// 用法：await loftShare(名字, { read: async (tell) => 去取，每来一条就 tell(它)；取完、出错、signal 断了就结束,
//                               hear: (它) => 用它，自己取的和别人分来的都从这里进来,
//                               keep: (留着的几条, 它) => 新的留着的。后来的窗口先补上这几条，再接着听,
//                               signal: 不要了就断开 })
//   谁去取：抢到同名锁（navigator.locks）的那个窗口。它关了、藏起来了、取不下去了，锁就到下一个窗口手里。
//   用 http://192.168.… 这类地址打开时，浏览器不给锁：各窗口只好各取各的。那里也没有视频解码，画面走的是一张张很短的请求，占不满。
(() => {
  window.loftShare = async (name, { read, hear, keep = (kept) => kept, signal }) => {
    if (!navigator.locks || !window.BroadcastChannel) return read(hear);
    const room = new BroadcastChannel(name), me = `${Date.now()}-${Math.random()}`;
    let mine = false, ready = false, kept = [];        // mine：由我去取；ready：前面缺的已经补上，可以接着听了
    room.onmessage = ({ data: { join, to, all, it } }) => {
      if (mine) { if (join) room.postMessage({ to: join, all: kept }); return; }
      if (join) return;
      if (all && (!to || to === me)) { ready = true; all.forEach(hear); }
      else if (!all && ready) hear(it);
    };
    room.postMessage({ join: me });
    try {
      await navigator.locks.request(name, { signal }, async () => {
        mine = true;
        room.postMessage({ all: [] });                 // 换了人取，从头开始：在听的都不用补
        await read((it) => { kept = keep(kept, it); room.postMessage({ it }); hear(it); });
      });
    } finally {
      room.close();
    }
  };

  // 首页自己的状态更新（上游 app.js 的 new EventSource("/api/events")）也只开一份。窗口藏起来就不听了，露出来再接上：上游那时自己会补一次现状。
  // 上游只用到 onopen、onmessage、onerror、close 这四样，别的地址照旧
  const Real = window.EventSource;
  if (!Real) return;
  const shown = () => document.visibilityState === "visible";
  const now = (kept, text) => {                         // 后来的窗口要的是现状：最近那份清单，加上后来变过的
    const ev = JSON.parse(text);
    if (ev.type === "printers") return [text];
    if (ev.type !== "status" || !kept.length) return kept;
    const all = JSON.parse(kept[0]), p = all.printers.find((x) => x.id === ev.id);
    if (p) p.status = ev.status;
    return [JSON.stringify(all)];
  };
  window.EventSource = function (url, ...rest) {
    if (url !== "/api/events") return new Real(url, ...rest);
    const it = { onopen: null, onmessage: null, onerror: null, close: () => { shut = true; stop?.abort(); document.removeEventListener("visibilitychange", turn); } };
    let shut = false, stop = null;
    const hear = (text) => { if (!shut) (text === null ? it.onerror?.() : it.onmessage?.({ data: text })); };      // null：那条连接断了
    const read = (signal) => (tell) => new Promise((done) => {
      const es = new Real(url), end = () => { es.close(); done(); };
      es.onopen = () => it.onopen?.();
      es.onmessage = (m) => tell(m.data);
      es.onerror = () => tell(null);
      if (signal.aborted) end(); else signal.addEventListener("abort", end);
    });
    const turn = () => {
      stop?.abort();
      stop = null;
      if (shut || !shown()) return;
      stop = new AbortController();
      window.loftShare("loft-events", { read: read(stop.signal), hear, keep: (kept, text) => (text === null ? kept : now(kept, text)), signal: stop.signal }).catch(() => {});
    };
    document.addEventListener("visibilitychange", turn);
    turn();
    return it;
  };
})();
