// 一个页面里，每台打印机只取一路实时视频，画到所有正看得见的地方。首页（loft.js）与「打印」页（print-wide.js）共用。
//   平时：打印机自己的 H.264 原样送来（launcher.py 的 camera.h264），由浏览器解码。
//   几个窗口同时看同一台时也只取一路，取到的分给各个窗口（loft-share.js，排在这个文件前面）。
//   浏览器不会解 H.264 时：退回一秒一张的 JPEG。
//   画面左上角叠加的字也在这里画：名称、日期时间、「实时」、帧率、清晰度、码率、延迟；大画面再加打印进度与温度。
// 用法：loftCam(打印机编号, { views: () => 要画的 canvas（class 带 loft-big 的是大画面，没有就给 null）,
//                            info: () => ({ name, lines: 大画面多出来的几行 }), say: 画面出不来时的说明，出来了是 "",
//                            words: 说明和画面左上角用的字，默认英文；其中 why 把服务器说的原因（英文）换成页面上的话,
//                            path: 取哪一个摄像头。默认是打印机自己的；"second" 是另外装的那个（launcher.py 第 10 节），只有一秒一张的 JPEG })
// 没有一处看得见就断开，服务端 10 秒后自己关掉视频流。
(() => {
  const CONFIG = 0, KEY = 1, DELTA = 2;
  const CUSHION = 300;      // 毫秒。网络忽快忽慢，留一点余量，画面才走得匀
  const BEHIND = 6000;      // 落后这么多就重连，直接跳到现在
  const NOT_YET = "camera did not send a picture yet";      // 上游（web.py 的 camera.jpg）还没有头一张时的原话，launcher.py 的 second_jpg 也这么说
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const seen = (c) => c && document.visibilityState === "visible" && c.getClientRects().length > 0
    && (!window.frameElement || window.frameElement.getClientRects().length > 0);

  window.loftCam = (id, { views, info, say, words: given, path = "camera" }) => {
    const words = { connecting: "Connecting to the camera…", none: "No picture", because: "No picture: {why}", waiting: "WAITING FOR A NEW PICTURE", still: "NO NEW PICTURE FOR {s} s", live: "LIVE", delay: "{s} s delay", why: (text) => text, ...given };
    const dark = (text) => { const why = text && words.why(text); say(why ? words.because.replace("{why}", () => why) : words.none); };   // why 答空的：说不出原因，就只说没有画面
    const base = `/api/printers/${encodeURIComponent(id)}/${path}`;
    const last = document.createElement("canvas");
    let at = 0, dated = false, delay = null, recent = [], fails = 0, broken = 0, stills = path !== "camera" || !window.VideoDecoder;
    const watched = () => views().some(seen);

    // ---- 画
    const overlay = (g, big) => {
      const { width: W, height: H } = g.canvas, box = g.canvas.getBoundingClientRect();
      const wide = Math.min(box.width, box.height * W / H), size = Math.min(20, Math.max(11, wide / 45)) * W / wide;
      const { name = "", lines = [] } = info(), old = Date.now() - at;
      const time = dated ? new Date(at).toLocaleString("sv-SE", big ? { dateStyle: "short", timeStyle: "medium" } : {}) : "";
      const span = recent.length > 1 ? recent.at(-1).at - recent[0].at : 0;
      const rate = span > 900 ? [`${Math.round((recent.length - 1) * 1000 / span)} fps`, `${last.height}p`,
        `${Math.round(recent.slice(1).reduce((n, f) => n + f.size, 0) * 8 / span)} kbit/s`] : [`${last.height}p`];
      if (delay !== null) rate.push(words.delay.replace("{s}", (delay / 1000).toFixed(1)));
      const text = !dated ? [["#ff8a8a", words.waiting]] : old > 5000 ? [["#ff8a8a", words.still.replace("{s}", Math.round(old / 1000))]] : [["#ff8a8a", "●"], ["#fff", ` ${words.live}  ${rate.join("  ")}`]];
      const rows = [[["#fff", `${name}  ${time}`]], text, ...(big ? lines.map((l) => [["#fff", l]]) : [])];
      // 界面的字体，垫一块半透明的黑底：压在白的喷头、亮的底板上也看得清（底下全白时，白字 10:1，红字 4.6:1）
      g.font = `600 ${size}px Inter, system-ui, -apple-system, "Segoe UI", sans-serif`;
      g.textBaseline = "top";
      const long = Math.max(...rows.map((parts) => parts.reduce((n, [, words]) => n + g.measureText(words).width, 0)));
      g.fillStyle = "rgb(0 0 0 / 75%)";
      g.fillRect(0, 0, (Math.ceil(long / size) + 1.4) * size, size * (0.75 + rows.length * 1.45));   // 宽度凑整：每秒数字一变，框不跟着抖
      rows.forEach((parts, i) => {
        let x = size * 0.7;
        for (const [color, words] of parts) {
          g.fillStyle = color;
          g.fillText(words, x, size * (0.6 + i * 1.45));
          x += g.measureText(words).width;
        }
      });
    };
    const paint = () => {
      if (!at) return;
      for (const c of views().filter(seen)) {
        const g = c.getContext("2d");
        g.drawImage(last, 0, 0, c.width, c.height);
        overlay(g, c.classList.contains("loft-big"));
      }
    };
    const show = (picture, when, size, wide, high) => {   // when：这一张是什么时候的；说不准就是 null，那就不写时间，也不说是 LIVE
      if (last.width !== wide || last.height !== high) Object.assign(last, { width: wide, height: high });
      last.getContext("2d").drawImage(picture, 0, 0);
      picture.close();
      dated = when !== null;
      at = when ?? Date.now();
      recent = dated ? [...recent.filter((f) => f.at > at - 5000 && f.at < at), { at, size }] : [];
      fails = broken = 0;
      say("");
      paint();
    };
    setInterval(() => { if (watched()) paint(); }, 1000);  // 没有新画面时，也要看得出停了多久

    // ---- 取：打印机自己的 H.264
    const live = async () => {
      const stop = new AbortController(), asked = Date.now(), queue = [], inside = [], lags = [];
      let fault = null, over = false, heard = asked, early = Infinity, half = null, config = null, decoder = null, timer = 0, count = 0;
      const end = (why) => { over = true; fault ??= why; stop.abort(); };
      const alive = setInterval(() => {
        if (!watched()) end(null);
        else if (Date.now() - heard > 12000) end(new Error("the connection went quiet"));
      }, 1000);
      // 遇到坏包，浏览器的解码器就报废了：不断线，换一个，从下一个关键帧接着放（最多停两秒）。连着三个都一帧也解不出，才退回 JPEG。
      const open = () => {
        const mine = decoder = new VideoDecoder({
          output: (f) => {
            // 这一张是什么时候的，自己记着（inside），不从 f.timestamp 里读回来：WebKit 上读回来的可以差出几十分钟。
            // 编号对得上就照编号认，认不出就按先进先出：摄像头的视频没有倒着排的帧
            const n = inside.findIndex((x) => x.n * 1000 === f.timestamp), { when = null, size = 0 } = inside.splice(0, Math.max(n, 0) + 1).pop() || {};
            delay = when === null ? null : Date.now() - when;
            if (delay !== null && (delay < -1000 || delay > 60000)) delay = null;      // 说不通（电脑的钟刚改过）：不写时间，也不说是 LIVE
            show(f, delay === null ? null : when, size, f.displayWidth, f.displayHeight);
          },
          error: (e) => {
            if (decoder !== mine) return;
            decoder = null;
            if (++broken >= 3) end(Object.assign(e, { stills: true }));
          },
        });
        inside.length = 0;
        decoder.configure(config);
      };
      const play = () => {
        clearTimeout(timer);
        while (!over && queue.length && queue[0].due <= Date.now()) {
          const { kind, when, data } = queue.shift();
          if (!decoder && kind === KEY) open();
          if (!decoder) continue;
          inside.push({ n: ++count, when, size: data.length });
          decoder.decode(new EncodedVideoChunk({ type: kind === KEY ? "key" : "delta", timestamp: count * 1000, data }));
        }
        if (!over && queue.length) timer = setTimeout(play, queue[0].due - Date.now());
      };
      const take = async ({ kind, stamp, data }) => {
        // 两边的钟差多少：取到得最早的那条消息（页面刚打开时很忙，头几条会晚处理），再减去路上的时间（来回的一半，头一次连接要握手，最多算 0.2 秒）
        const lag = Date.now() - stamp;
        half ??= Math.min(200, (Date.now() - asked) / 2);
        early = Math.min(early, lag);
        const when = stamp + early - half;
        if (kind === CONFIG) {
          config = { codec: `avc1.${[...data.slice(1, 4)].map((b) => b.toString(16).padStart(2, "0")).join("")}`, description: data, optimizeForLatency: true };
          const { supported } = await VideoDecoder.isConfigSupported(config).catch(() => ({}));
          if (!supported) throw Object.assign(new Error("this browser can't play H.264"), { stills: true });
          decoder?.close();
          decoder = null;
          queue.length = 0;
        } else if (kind === KEY || kind === DELTA) {
          lags.push(lag);
          if (lags.length > 40) lags.shift();
          if (lags.length >= 10 && Math.min(...lags.slice(-10)) - early > BEHIND) return end(null);
          queue.push({ kind, when, data, due: stamp + Math.min(...lags) + CUSHION });
          play();
        } else if (data.length && Date.now() - at > 5000) dark(new TextDecoder().decode(data));
      };
      const read = async (tell) => {
        const r = await fetch(`${base}.h264`, { cache: "no-store", signal: stop.signal });
        if (!r.ok) throw Object.assign(new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`), { stills: r.status === 415 });
        const reader = r.body.getReader();
        for (let rest = new Uint8Array(0); ;) {
          const { value, done } = await reader.read();
          if (done) throw new Error("the connection closed");
          const all = new Uint8Array(rest.length + value.length);
          all.set(rest);
          all.set(value, rest.length);
          let from = 0;
          while (all.length - from >= 13) {
            const head = new DataView(all.buffer, from), size = head.getUint32(0);
            if (all.length - from < 13 + size) break;
            tell({ kind: head.getUint8(4), stamp: head.getFloat64(5), data: all.slice(from + 13, from + 13 + size) });
            from += 13 + size;
          }
          rest = all.slice(from);
        }
      };
      let turn = Promise.resolve();                     // 一条接一条：认不认得这种视频要问一下浏览器，后面的先等着
      const hear = (it) => { heard = Date.now(); turn = turn.then(() => (over ? null : take(it))).catch(end); };
      const keep = (kept, it) => {                      // 后来的窗口先补上这些：视频的参数、最近一个关键帧和它后面的
        if (it.kind === CONFIG) return [it];
        if (it.kind === KEY) return [...kept.filter((x) => x.kind === CONFIG), it];
        if (it.kind === DELTA && kept.length > 1) kept.push(it);
        return kept;
      };
      try {
        await window.loftShare(`loft-cam ${base}`, { read, hear, keep, signal: stop.signal });
      } catch (e) {
        if (!over) throw e;
        if (fault) throw fault;
      } finally {
        over = true;
        clearInterval(alive);
        clearTimeout(timer);
        stop.abort();
        decoder?.close();
      }
    };

    // ---- 取：一张张 JPEG。不用 MJPEG：浏览器对同一地址只给 6 条长连接，机器一多整站就卡住
    //   有人靠画面看板上空不空，所以旧的不能说成现在的。多久以前的，另外装的那个由服务端说（X-Frame-Age）；打印机自己的那一路上游不说：
    //   带着编号去要、要到了更新的，才是刚到的。编号从头算时要到的那一张，可能是上次有人看的时候留下的；编号和上一张一样，就还是上一张
    //   每一次都马上要回话（wait=0），不占着连接等：窗口一多，等着的就把 6 条连接占满了，「停止打印」要排队
    const pictures = async () => {
      delay = null;
      const asked = Date.now();
      for (let seq = 0, empty = 0, had = null; watched();) {
        const r = await fetch(`${base}.jpg?after=${seq}&wait=0`, { cache: "no-store" });
        if (r.status === 204) {                       // 连着十秒都没有更新的 = 视频流重开过，编号从头算
          if (++empty >= 14) seq = empty = 0;
          await sleep(700);
          continue;
        }
        if (!r.ok) {
          const reason = (await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`;
          if (reason !== NOT_YET || Date.now() - asked > 25000) throw new Error(reason);
          await sleep(1000);                          // 头一张要等摄像头出图，有的要十几秒：隔一会儿再问，不挂在那儿等
          continue;
        }
        const age = r.headers.get("X-Frame-Age"), when = age !== null ? Date.now() - age * 1000 : seq ? Date.now() : null;
        seq = Number(r.headers.get("X-Frame-Seq")) || 0;
        if (when !== null || seq !== had) {
          const data = await r.blob(), picture = await createImageBitmap(data);
          show(picture, when, data.size, picture.width, picture.height);
        }
        had = seq;
        empty = 0;
        await sleep(700);
      }
    };

    (async () => {
      for (;;) {
        if (!watched()) { await sleep(300); continue; }
        if (Date.now() - at > 15000) { recent = []; say(words.connecting); }
        paint();                                       // 隔了一阵又有人看：画布上还是那时候的画面和字，马上改成停了多久，不能还写着 LIVE
        try { await (stills ? pictures() : live()); } catch (e) {
          if (e.stills) { stills = true; continue; }
          fails += 1;
          if (fails > 1) dark(path === "camera" && e.message);   // 另外装的那个：原因只在服务端的日志里，这里的 HTTP 几百帮不上忙
          await sleep(Math.min(30000, 1000 * fails * fails));
        }
      }
    })();
  };
})();
