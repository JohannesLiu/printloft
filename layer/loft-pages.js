// 三个自己的页面，都在同一个网站的标签栏里（launcher.py 发 pages.html）：
//   总览 /overview/  只看（「已取走」只改网站自己的记录，不发给打印机）：每台打印机的画面、任务、零件图、时间、参数，加上警报、任务队列、最近打印记录。
//                    队列里的文件点一下在「切片」里打开；最近打印记录点一下看任务结束时的照片。
//                    文件是谁送来的、这一次是谁开打的，知道就写上；「只看我的」把队列和记录筛成自己的。
//                    ?wall=1 是挂在墙上的屏幕用的（下面叫「挂墙屏」）：深色；嵌在别的站的轮播页里时，画面备齐后告诉外层一声。墙上一个人名也不写，也没有「只看我的」。
//   控制 /control/   打印中实时控制：任务进度，暂停 / 继续 / 停止、速度模式、温度、风扇、灯光。范围由服务端把关（launcher.py 第 3 节）。
//                    标题那一行写着固件和它是哪一种；装了 Rinkhals 的，给管理员一个去打印机自己那一页的链接（launcher.py 第 9 节）。
//   另外装了摄像头的打印机（launcher.py 第 10 节）：「控制」和「总览」放大的画面里可以换着看。没装的，两页都和没有这回事一样。
//   人员 /people/    只看：我是谁、谁能进本站、来过的人、最近的活动。后三样只给管理员，由服务端把关（farm.py）；不是管理员的看到的是本站会记下他什么。
"use strict";
(() => {
  const root = document.documentElement, wall = new URLSearchParams(location.search).get("wall") === "1";
  root.classList.toggle("wall", wall);                 // 挂墙屏自己一套排法；其它时候是顶栏下面的一页（in-shell 是 pf-ui.css 的名字）
  root.classList.toggle("in-shell", !wall);
  root.classList.toggle("framed", !wall && window.top !== window);
  const zh = /^zh/i.test(navigator.language);
  root.lang = zh ? "zh-CN" : "en";
  const paintTheme = () => {
    let want = wall ? "dark" : "";
    try { want ||= localStorage.getItem("theme") || ""; } catch { /* 无痕窗口 */ }
    if (want === "light" || want === "dark") root.dataset.theme = want; else delete root.dataset.theme;
  };
  paintTheme();
  addEventListener("storage", paintTheme);

  // ---- 文字。同一个东西，中文跟打印机自带软件（Anycubic Slicer Next）的叫法走
  const WORDS = {
    overview: ["3D 打印机总览", "3D printers"], control: ["实时控制", "Live control"],
    printing: ["打印中", "Printing"], preparing: ["准备中", "Preparing"], paused: ["已暂停", "Paused"], idle: ["空闲", "Idle"],
    finished: ["已完成", "Finished"], cancelled: ["已停止", "Cancelled"], failed: ["失败", "Failed"], error: ["故障", "Error"],
    unknown: ["未知", "Unknown"], offline: ["离线", "Offline"], running: ["打印中", "Printing"], busy: ["校准中 / 忙碌", "Calibrating / busy"],
    "bed leveling": ["校准中：调平", "Calibrating: bed leveling"], "Z offset": ["校准中：Z 偏移", "Calibrating: Z offset"],
    "vibration test": ["校准中：振动测试", "Calibrating: vibration test"],
    all: ["全部", "All"], pickup: ["待取件", "To pick up"],     // 顶上那一行的台数：每台只算在一样里，等人取件的不算空闲
    stale: ["取不到新数据，停在 {t}", "No new data since {t}"], loading: ["正在读取…", "Loading…"],
    left: ["剩余时间", "Time left"], ends: ["预计完成", "Finishes"], spent: ["已用时间", "Elapsed"], layer: ["层数", "Layer"],
    took: ["用时", "Took"], ended: ["结束于", "Ended"], result: ["结果", "Result"], total: ["总打印时长", "Total print time"],
    lastJob: ["上次任务：{job}", "Last job: {job}"], noJob: ["还没有任务", "No job yet"], noTask: ["当前没有打印任务", "Nothing is printing"],
    noShape: ["没有模型图", "No model picture"], noPart: ["这个文件不是从本站送来的", "This file wasn't sent from this site"],
    nozzle: ["喷嘴", "Nozzle"], bed: ["热床", "Bed"], speed: ["速度模式", "Speed"], fans: ["风扇", "Fans"], light: ["灯光", "Light"],
    lightIs: ["灯光：{state}", "Light: {state}"], part: ["模型风扇", "Part fan"], aux: ["辅助风扇", "Aux fan"], blow: ["模型 / 辅助风扇", "Part / aux fan"], on: ["开", "On"], off: ["关", "Off"],
    Silent: ["静音", "Silent"], Standard: ["标准", "Standard"], Sport: ["运动", "Sport"],
    filament: ["耗材", "Filament"], used: ["预计消耗", "Estimated use"], usedLast: ["上次预计消耗", "Last job (estimate)"], size: ["零件尺寸", "Part size"], address: ["地址", "Address"],
    firmware: ["固件", "Firmware"], jobs: ["打印次数", "Jobs so far"], jobSum: ["{n} 次 · 共 {t}", "{n} · {t} in total"], success: ["成功率", "Success rate"],
    alarms: ["警报", "Alarms"], noAlarms: ["没有警报", "No alarms"], queue: ["任务队列", "Job queue"], queueSum: ["{n} 个 · 共 {t}", "{n} · {t} in total"],
    noQueue: ["没有等着打的文件", "No files waiting"], recent: ["最近打印记录", "Recent prints"], noRecent: ["还没有记录", "Nothing yet"], more: ["还有 {n} 个", "{n} more"],
    connecting: ["正在连摄像头…", "Connecting to the camera…"], noPicture: ["没有画面", "No picture"], because: ["没有画面：{why}", "No picture: {why}"],
    noPrinters: ["还没有打印机。要是 .env 里写了却没有出来，在放本站的那台电脑上运行 docker compose logs setup，看哪里不对。", "No printers yet. If you put one into .env and it isn't here, run \"docker compose logs setup\" on the computer this site runs on to see what is wrong."],
    camWait: ["正在等新画面", "WAITING FOR A NEW PICTURE"], camStill: ["{s} 秒没有新画面", "NO NEW PICTURE FOR {s} s"], camLive: ["实时", "LIVE"], camDelay: ["延迟 {s} 秒", "{s} s delay"],   // 写在画面左上角的，和 loft-zh.js 里那几句一样
    aOffline: ["{p}：离线，最后回应 {t}", "{p}: offline, last answer {t}"], aPaused: ["{p}：暂停中，等人处理", "{p}: paused, needs someone"],
    aError: ["{p}：{m}", "{p}: {m}"], aFailed: ["{p}：「{job}」打印失败", "{p}: \"{job}\" failed"], aCamera: ["{p}：摄像头没有画面", "{p}: no camera picture"],
    takeDone: ["请移走完成品", "Remove the finished part"], takeLeft: ["请清空打印板", "Clear the print bed"], taken: ["已取走", "Done, it's clear"], aStale: ["页面取不到新数据", "This page gets no new data"], aState: ["{p}：打印机报故障", "{p}: the printer reports an error"],
    inSlicer: ["在「切片」里打开", "Open in the slicer"], seePhoto: ["看打完时的照片", "See the picture taken at the end"], photo: ["照片", "Photo"], close: ["关闭", "Close"],
    asSeen: ["任务结束时，打印机摄像头拍的", "Taken by the printer's camera when the job ended"],
    noPhoto: ["这一次没有照片：任务结束时还没有拍照功能，或者当时摄像头没有画面。", "No picture of this one: it ended before pictures were taken here, or the camera gave none."],
    days: ["{d} 天 {h} 小时", "{d} d {h} h"], hours: ["{h} 小时 {m} 分", "{h} h {m} min"], hoursOnly: ["{h} 小时", "{h} h"], minutes: ["{m} 分钟", "{m} min"], tomorrow: ["明天 {t}", "tomorrow {t}"],
    pause: ["暂停", "Pause"], resume: ["继续", "Resume"], stop: ["停止打印", "Stop print"], set: ["设定", "Set"],
    // 英文不用 Cancel：浏览器的确认框自己有一个 Cancel 按钮，问「Cancel …?」的话，想停的人会去点它，结果没有停
    askStop: ["停止 {p} 上正在打的「{job}」？停止后不能接着打。", "Stop \"{job}\" on {p}? It can't be continued afterwards."],
    sending: ["正在发送…", "Sending…"], done: ["打印机已确认：{what}", "The printer confirmed: {what}"], sent: ["已发送：{what}。看打印机的状态有没有变。", "Sent: {what}. Watch the printer's status."],
    unsure: ["不确定有没有送到：{what}（{why}）。先看打印机的状态，别急着再点一次。", "Not sure it arrived: {what} ({why}). Check the printer's status before you try again."],
    refused: ["没有执行：{why}", "Not done: {why}"],
    // 按钮下面那一行：现在能做什么、按钮为什么是灰的。每一句都要对得上 show() 里哪些能点、launcher.py 第 3 节收什么
    idleHint: ["现在只能开关灯、调风扇、关掉加热。", "For now you can only switch the light, set the fans or turn the heating off."],
    busyHint: ["正在校准或忙碌：现在只能开关灯，别的要等它忙完。", "Calibrating or busy: for now you can only switch the light. The rest has to wait until it's done."],
    calibHint: ["任务正在校准：暂停、停止打印和灯光照常能用；速度模式、温度、风扇要等校准完才能调。", "This print is calibrating: Pause, Stop print and the light work as usual. Speed, temperature and fans can be set once it's done."],
    offHint: ["离线：先看打印机开着没有、还在不在局域网模式。连上后这里会自己恢复。", "Offline: check that the printer is on and still in LAN mode. This page recovers by itself."],
    waitHint: ["正在等打印机报状态…", "Waiting for the printer's status…"],
    lost: ["连不上网站，可能是登录过期了，刷新页面试试", "can't reach the site; your sign-in may have expired, try reloading"],
    // 固件是哪一种（launcher.py 第 9 节），说法和 loft.js 一样。「k:」后面是那里的 TROUBLE
    stock: ["原厂", "Factory"], rinkhals: ["原厂 + Rinkhals（加装的软件）", "Factory + Rinkhals (add-on software)"],
    "k:startup": ["上次检查时，打印机里负责打印的程序还在启动。过几分钟再看。", "At the last check, the printing software inside the printer was still starting. Look again in a few minutes."],
    notReady: ["上次检查时，打印机里负责打印的程序{why}。先看打印机屏幕上有没有报错；过几分钟还这样，请管理员打开这台打印机自己的控制页看原因。",
      "At the last check, the printing software inside the printer {why}. Look for an error on the printer's screen. If this is still here in a few minutes, an administrator can open the printer's own control page to see why."],
    "k:shutdown": ["已停止运行", "had stopped"], "k:error": ["出了错", "had an error"], "k:disconnected": ["联系不上", "couldn't be reached"], "k:other": ["没有准备好", "wasn't ready"],
    ownPage: ["这台打印机自己的控制页（Mainsail，新标签页）", "This printer's own control page (Mainsail, new tab)"],
    ownNote: ["只有和打印机在同一个网络里才打得开；在那边做的操作，本站没有记录。", "It only opens from the network the printer is on, and this site doesn't record what is done there."],
    builtIn: ["打印机摄像头", "Printer's camera"], enlarge: ["放大", "Enlarge"],
    noSide: ["这个摄像头没有画面，会自动重连。可以先换回「打印机摄像头」。", "No picture from this camera. It will reconnect by itself. You can switch back to \"Printer's camera\" for now."],
    // 总览上的人名。没有人名的不写：在打印机屏幕上开打的、装这一层之前的
    by: ["开始打印的人", "Started by"], sentBy: ["{who} 送来", "Sent by {who}"], startedBy: ["由 {who} 开始", "Started by {who}"], mineOnly: ["只看我的", "Mine only"],
    mineHint: ["只看我送来的文件和我开始的打印", "Show only files I sent and prints I started"],
    noQueueMine: ["等着打的文件里没有标着你名字的", "No waiting files with your name on them"],
    noRecentMine: ["最近的打印里没有标着你名字的", "No recent prints with your name on them"],
    listLost: ["没读到，会自动再试", "Couldn't load; it will retry"],              // 总览的两张清单：每 30 秒重读一遍（slow）
    // 「人员」页。每一句都要对得上 farm.py 真做的事
    people: ["人员与权限", "People and access"], visitors: ["来过的人", "Visitors"], admins: ["管理员", "Administrators"],
    loadFail: ["没读到，过一会儿会自动再试。一直这样的话，刷新页面：登录可能过期了。", "Couldn't load this. It will retry shortly. If it keeps failing, reload the page: your sign-in may have expired."],
    nameless: ["登录网关没有告诉本站你是谁。请看 README「前面放一个登录网关」一节，检查网关送来的请求头和 MAIL_DOMAIN。", "The sign-in gateway didn't tell this site who you are. See \"Sign-in with a gateway\" in the README: check the headers it sends, and MAIL_DOMAIN."],
    notRead: ["没读到", "Couldn't load"],              // 上面那一整句只在页面顶部写一次，没读到的那几块各写这几个字
    meCard: ["当前登录", "Signed in as"], isAdmin: ["管理员", "Administrator"],
    myGroups: ["你的用户组", "Your groups"], noGroups: ["没有读到你的用户组", "No groups were found for your account"],
    gateCard: ["谁能进本站", "Who can enter this site"],
    gateWho: ["过了登录网关的人都能进，也都能开始、停止打印和改设置。在下面任何一个用户组里的，还算管理员，看得到所有人的记录：", "Everyone the sign-in gateway lets through can enter, start and stop prints, and change settings. Accounts in one of these groups are also administrators, who can see everyone's records:"],
    gateAll: ["过了登录网关的人都能进，也都算管理员。", "Everyone the sign-in gateway lets through can enter, and counts as an administrator."],
    gateHow: ["谁能登录、谁在哪个组里，都在登录网关那边管，这一页改不了。", "Who can sign in, and who is in which group, is managed at the sign-in gateway. It can't be changed here."],
    gateLink: ["去管理谁能进（新标签页）", "Manage who can enter (new tab)"],
    gateOpen: ["本站没有登录：能打开这个网址的人，什么都能做，包括开始和停止打印。操作都记在下面这个名字上，分不出是谁。\n所以只在自己的电脑或自己的局域网里用，不要放到公网上。要分清是谁，在前面加一个登录网关（见 README）。",
      "This site has no sign-in: anyone who can open this address can do everything, including starting and stopping prints. All of it is recorded under the one name shown here, so you can't tell people apart.\nUse it only on your own computer or home network, and never put it on the internet. To tell people apart, put a sign-in gateway in front (see the README)."],
    // 给不是管理员的人：记了他什么（farm.py 的 events、people 两张表）、谁看得到。活动记录在网页上只给管理员，带令牌的程序也读得到（api_v1.py 的 /api/v1/activity）；人名在总览上不分是不是管理员
    recordCard: ["本站会记下什么", "What this site records"],
    recordWhat: ["你在这里送文件、开始或停止打印、改设置时，会记下你的名字和时间；来访和最近打开本站的时间也会记。一起记下的还有涉及的文件、打印机和设置，以及你所在的用户组。\n在网页上，这些记录只有管理员能看；维护本站的人接入的自动程序，也能读到来访和操作。文件是谁送的、打印是谁开始的，总览上会写出来，能进本站的人都看得到。",
      "When you send a file, start or stop a print, or change a setting here, your name and the time are recorded. So are your visits and the last time you had this site open. The file, printer or setting involved and the groups your account is in are recorded too.\nOn this website, only administrators can see these records; automated programs set up by the people who run this site can also read visits and actions. The overview shows who sent each file and who started each print, and everyone who can enter this site can see that."],
    seenCard: ["来过的人", "People who have been here"], noPeople: ["还没有来访记录", "No visits yet"],
    seenNote: ["「管理员」和「管理员用户组」是每个人上次来时的情况，之后可能变了。", "\"Administrator\" and \"Administrator groups\" are as of each person's last visit and may have changed since."],
    colName: ["名字", "Name"], colGroups: ["管理员用户组", "Administrator groups"], colFirst: ["最早的记录", "First visit on record"], colLast: ["最近来过", "Last visit"], colPrints: ["从本站开始的打印", "Prints started here"],
    colGroupsTip: ["只列决定谁是管理员的用户组", "Only the groups that decide who is an administrator"],
    colPrintsTip: ["这个人从本站开始的打印，数的是已经结束的，没打成的也算", "Prints this person started from this site that have ended, including any that failed or were stopped"],
    yes: ["是", "Yes"], no: ["否", "No"],
    actsCard: ["最近的活动", "Recent activity"], everyone: ["所有人", "Everyone"], everyPrinter: ["所有打印机", "All printers"],
    colWhen: ["时间", "When"], colWho: ["谁", "Who"], colPrinter: ["打印机", "Printer"], colWhat: ["做了什么", "What"],
    // 光看页面也会更新「最近来过」，最多一分钟一次；隔 8 小时再来才多一行来访（farm.py 的 seen）
    actsNote: ["这里列的是来访，和开始、停止打印、改设置这类操作。光看页面不会列在这里，但会更新「最近来过」的时间。「已受理」只表示网站收下了，不等于打印机已经办成。",
      "This lists visits, and actions such as starting or stopping a print or changing a setting. Just viewing a page isn't listed, but it does update that person's \"Last visit\" time. \"Accepted\" only means the website took the request, not that the printer did it."],
    noActs: ["还没有活动记录", "No activity yet"], noMatch: ["没有符合这个条件的活动", "No activity matches this filter"], onlyLast: ["只列出最近的 {n} 条", "Only the latest {n} are listed"],
    accepted: ["已受理", "Accepted"], notDone: ["没有执行", "Not done"], notDoneTip: ["被拒绝了，或者没有发出去。", "It was refused, or never sent."],
    unsureDone: ["不确定有没有办成", "Not known if it was done"], unsureDoneTip: ["没有得到明确的答复：可能办成了，也可能没有。", "No clear answer came back: it may or may not have been done."],
    "other-site": ["别的网站发来的请求", "A request from another website"], blocked: ["已挡下", "Blocked"],
    blockedTip: ["另一个网站的页面想借你的浏览器操作本站，没有让它办成。", "A page of another website tried to use this browser to change something here. Nothing was changed."],
    byHandTip: ["可能被拒绝了，也可能没等到答复。", "It may have been refused, or no answer came back."], reason: ["理由：{why}", "Reason: {why}"],
    byProgram: ["自动程序", "automated program"], bySite: ["本站（自动）", "This site (automatic)"], behalf: ["程序说是替 {who} 办的", "the program says this was for {who}"],
    otherSettings: ["其它设置", "other settings"],
    // 活动里的操作：键就是 farm.py、api_v1.py 记下的动作名（后面可以再跟一个内容）。没办成的也列出来，所以英文不用过去时
    "print.start": ["开始打印", "Start a print"], "print.pause": ["暂停", "Pause"], "print.resume": ["继续", "Resume"], "print.stop": ["停止打印", "Stop print"],
    "speed.set": ["设速度模式", "Set the speed"], "temperature.set": ["设温度", "Set a temperature"], "fan.set": ["调风扇", "Set a fan"],
    "light.set": ["开关灯", "Switch the light"], "light.set on": ["开灯", "Light on"], "light.set off": ["关灯", "Light off"], "plate.cleared": ["点了「已取走」", "Mark the bed as clear"],
    "file.send": ["送文件", "Send a file"], "file.upload": ["上传文件", "Upload a file"], "file.delete": ["删除文件", "Delete a file"],
    "ace.drying": ["烘干耗材", "Dry the filament"], "ace.drying start": ["开始烘干耗材", "Start drying the filament"], "ace.drying stop": ["停止烘干耗材", "Stop drying the filament"],
    "spool.change": ["改耗材记录", "Change the filament records"], "settings.change": ["改设置", "Change settings"], "sign-in": ["进站", "Visit"], other: ["其它操作", "Something else"],
    "request too long to read which printer": ["没认出是哪台打印机", "couldn't tell which printer"],
    // 改的是哪一块：键是网站内部地址的开头
    "/api/notify": ["提醒", "alerts"], "/api/printers": ["打印机的登记与设置", "printer registration and settings"],
    "/print/api/": ["「打印」页", "the print page"], "/slicer/api/": ["「切片」页把文件送到哪里", "where the slicer sends files"],
  };
  // 摄像头为什么没有画面：服务端说的是英文，中文页面上换成这几句（和 loft-zh.js 里的一样）；不在这里的就只说「没有画面」，不夹一句英文
  const DARK = {
    "the printer isn't connected right now": "现在没有连上打印机", "the camera isn't answering": "摄像头没有回应",
    "the printer's camera port (18088) is closed": "打印机摄像头的端口（18088）没有开", "camera did not send a picture yet": "摄像头还没有传来画面",
    "this printer has no camera the dashboard can show yet": "这台打印机没有能在这里看的摄像头", "no such printer": "没有这台打印机",
    "the connection went quiet": "连接没有动静了", "the connection closed": "连接断了",
  };
  const t = (key, fill = {}) => (WORDS[key]?.[zh ? 0 : 1] ?? String(key)).replace(/\{(\w+)\}/g, (_, k) => fill[k] ?? "");
  const day = (d) => new Date(d).toLocaleDateString("sv-SE");
  const clock = (d, seconds = false) => new Date(d).toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit", ...(seconds && { second: "2-digit" }) });
  const when = (d) => {
    const that = day(d), now = Date.now();
    if (that === day(now)) return clock(d);
    return that === day(now + 864e5) ? t("tomorrow", { t: clock(d) }) : `${that.slice(5)} ${clock(d)}`;
  };
  const long = (s) => {
    const m = Math.round(s / 60), h = Math.floor(m / 60);
    return h >= 48 ? t("days", { d: Math.floor(h / 24), h: h % 24 }) : h ? t("hours", { h, m: m % 60 }) : t("minutes", { m });
  };
  const brief = (s) => (s >= 36000 ? t("hoursOnly", { h: Math.round(s / 3600) }) : long(s));     // 和别的数挤在一格里的时候：十小时以上不写分
  const utcTime = (text) => Date.parse(`${String(text).replace(" ", "T")}:00Z`);   // 「打印」页写的是 UTC（compose.yaml 里它的 TZ），不带时区
  const seconds = (text) => [...String(text || "").matchAll(/(\d+)\s*([dhms])/g)].reduce((n, [, v, u]) => n + v * { d: 86400, h: 3600, m: 60, s: 1 }[u], 0);

  // ---- 页面元素。文字一律走 textContent：任务名、报错都是外面来的
  const make = (tag, cls = "", ...kids) => { const e = document.createElement(tag); e.className = cls; e.append(...kids); return e; };
  const put = (e, text) => { if (e.textContent !== String(text)) e.textContent = text; };
  const same = new WeakMap();
  const fill = (e, key, build) => {                    // 内容没变就不动它，免得每 5 秒闪一次
    const k = JSON.stringify(key);
    if (same.get(e) === k) return false;
    same.set(e, k);
    e.replaceChildren(...build());
    return true;
  };
  const TONE = { printing: "--printing", running: "--printing", plate: "--paused", preparing: "--printing", paused: "--paused", finished: "--done", failed: "--fail", error: "--fail", offline: "--denied" };
  const tone = (e, state) => e.style.setProperty("--tone", `var(${TONE[state] || "--idle"})`);
  const get = async (path, how) => {
    const lost = () => { throw new Error(t("lost")); };   // 一直没有回音也算：查询等 15 秒，命令等 40 秒
    const r = await fetch(path, { cache: "no-store", signal: AbortSignal.timeout(how ? 40000 : 15000), ...how }).catch(lost);
    const type = r.headers.get("Content-Type") || "", body = type.includes("json") ? await r.json().catch(lost) : null;
    if (!r.ok) throw Object.assign(new Error(typeof body?.detail === "string" ? body.detail : body?.error || `HTTP ${r.status}`), { refused: r.status < 500, status: r.status, why: body?.why });
    return body || lost();
  };
  const button = (text, act, cls = "") => { const b = Object.assign(make("button", cls, text), { type: "button" }); b.onclick = act; return b; };
  const visible = () => document.visibilityState === "visible" && (!window.frameElement || window.frameElement.getClientRects().length > 0);
  const every = async (ms, job) => {
    for (;;) {
      if (visible()) await job().catch(() => {});
      await new Promise((r) => setTimeout(r, ms));
      while (!visible()) await new Promise((r) => setTimeout(r, 300));
    }
  };

  const WORKING = ["printing", "preparing", "paused"];
  const online = (p) => p.status.connection === "online";
  const isWorking = (p) => online(p) && !p.status.busy_with && WORKING.includes(p.status.state);
  const plateOf = (p) => (online(p) && !["busy", "unknown", ...WORKING].includes(p.status.busy_with ? "busy" : p.status.state) && p.plate) || null;   // 打印板没清：上次任务留下的东西
  const stateOf = (p) => (online(p) ? (p.status.busy_with ? "busy" : plateOf(p) ? "plate" : p.status.state) : "offline");
  const STEPS = { leveling: "bed leveling", auto_leveling: "bed leveling", z_offset_calibrating: "Z offset", frequency_sweeping: "vibration test" };   // 和 loft.js 一样
  const wordOf = (p) => {
    const st = stateOf(p);
    if (st === "plate") return t(p.plate.result === "finished" ? "takeDone" : "takeLeft");
    return t(st === "busy" ? p.status.busy_with.split(": ")[1] || st : st === "preparing" && STEPS[p.status.job?.sub_state] || st);
  };
  const stem = (name) => String(name || "").split("/").pop().replace(/(\.gcode)?(\.3mf)?$/i, "");
  const plain = (name) => String(name).replace(/^\d{8}-\d{6}-(?=\S)/, "");              // 只管显示：开头的「20261227-031624-」不写，不然几条看着都一样。认文件、发命令、问「停止…？」用的都还是全名
  const title = (e, name, text = plain(name)) => { put(e, text); if (e.title !== name) e.title = name; };     // 停上去看得到全名
  // 打印机的短名，要和 launcher.py 的 short() 一字不差（活动里记的、筛选时发出去的都是它）。JS 的 \W 只认英文字母，中文名会整个丢掉
  const slug = (name) => name.toLowerCase().replace(/[^\p{L}\p{N}_]+/gu, "-").replace(/^-|-$/g, "");
  const degrees = (temp) => (temp?.current == null ? "—" : `${Math.round(temp.current)}${temp.target ? ` / ${Math.round(temp.target)}` : ""} °C`);

  const takenButton = (id, then) => {                  // 「已取走」：只改网站自己的记录，不发给打印机
    const b = Object.assign(make("button", "taken", t("taken")), { type: "button", hidden: true });
    b.onclick = async () => {
      b.disabled = true;
      try { await get(`/api/printers/${id}/plate`, { method: "POST" }); await then(); } catch (e) { alert(e.message); }
      b.disabled = false;
    };
    return b;
  };
  const pickupBar = (taken) => make("div", "pickup", make("b"), taken);      // 压在画面下沿的一条：该做什么、「已取走」。和「设备」页一个样子
  const pickup = (bar, p) => { bar.hidden = !plateOf(p); if (!bar.hidden) put(bar.firstChild, wordOf(p)); };

  const COUNTED = { printing: "printing", preparing: "printing", paused: "paused", plate: "pickup", busy: "busy", failed: "failed", error: "error", offline: "offline", unknown: "unknown" };   // 别的（空闲、已完成、已停止）都算空闲
  const SHADE = { printing: "printing", paused: "paused", pickup: "plate", failed: "failed", error: "error", offline: "offline" };
  const counts = (list) => {
    const n = { all: list.length, printing: 0, paused: 0, pickup: 0, busy: 0, idle: 0, failed: 0, error: 0, offline: 0, unknown: 0 };
    for (const p of list) n[COUNTED[stateOf(p)] || "idle"] += 1;
    return Object.entries(n).filter(([k, v]) => v || ["all", "printing", "pickup"].includes(k));       // 「打印中」「待取件」是 0 也写，别的有才写
  };
  const frame = (page) => {                            // 三页共用的外框：标题、台数（「人员」页是人数）、时间
    document.title = t(page);
    const sum = make("span", "muted", t("loading")), stale = make("span", "stale"), time = make("time");
    const nobody = Object.assign(make("p", "card", t("noPrinters")), { hidden: true }), printers = make("main", "printers", nobody);
    const stats = (items) => {                         // 一排小标签，和「设备」页手机上的「All 2」一样
      sum.className = "stats";
      fill(sum, items, () => items.map(([k, n]) => { const e = make("span", "stat", `${t(k)} `, make("b", "", String(n))); if (n && SHADE[k]) tone(e, SHADE[k]); return e; }));
    };
    document.body.append(make("header", "top", make("h1", "", t(page)), sum, stale, time), printers);
    let last = Date.now();
    const tick = () => {
      time.hidden = !wall && window.innerWidth < 560;                          // 手机上不写：它会单独占掉一行，手机自己就有时间
      put(time, `${day(Date.now())} ${clock(Date.now(), true)}`);
      put(stale, Date.now() - last > 30000 ? t("stale", { t: clock(last, true) }) : "");
      stale.hidden = !stale.textContent;
    };
    tick();
    setInterval(tick, 1000);
    return {
      printers, old: () => Date.now() - last > 30000,
      tool: (e) => time.before(e),
      say: (what, read) => {                           // 一句话，或者几个数
        if (read) last = Date.now();
        if (typeof what !== "string") { stats(what); return; }
        sum.className = "muted";
        fill(sum, what, () => [what]);
      },
      fresh: (list) => { last = Date.now(); stats(counts(list)); nobody.hidden = list.length > 0; },
    };
  };
  const eye = (id, info, path) => {                    // 摄像头画面（loft-cam.js）。同一路可以画在几处：spot() 给出一处的画布和说明
    const spots = [], it = { dark: Date.now(), spot: () => {                   // dark：从什么时候起没有画面，有画面就是 0
      const e = [Object.assign(make("canvas", "loft-big"), { width: 1280, height: 720 }), make("span")];
      spots.push(e);
      return e;
    } };
    window.loftCam(id, { path, views: () => spots.map(([canvas]) => canvas), info, words: { connecting: t("connecting"), none: t(path ? "noSide" : "noPicture"), because: t("because", { why: "{why}" }), why: (text) => (zh ? DARK[text] : text), waiting: t("camWait"), still: t("camStill", { s: "{s}" }), live: t("camLive"), delay: t("camDelay", { s: "{s}" }) },
      say: (text) => { for (const [, note] of spots) put(note, text); it.dark = text ? it.dark || Date.now() : 0; } });
    return it;
  };
  const both = (shot, p) => {                          // 另外装了摄像头的：同一格里两个画面换着看，先是打印机自己的。没在看的那个藏起来，也就不去取
    const own = [...shot.children], more = eye(p.id, () => ({ name: `${p.name} · ${p.second}` }), "second").spot();
    const pick = (mine) => {
      for (const [parts, on, b] of [[own, mine, a], [more, !mine, z]]) { for (const e of parts) e.hidden = !on; b.setAttribute("aria-pressed", String(on)); }
    };
    const a = button(t("builtIn"), () => pick(true)), z = button(p.second, () => pick(false));
    shot.append(...more, make("div", "views", a, z));
    pick(true);
  };
  const popup = (...head) => {                         // 弹出来的大图：照片、放大的摄像头画面
    const e = make("dialog", "photo", make("div", "head", ...head, button(t("close"), () => e.close())));
    e.onclick = (at) => { if (at.target === e) e.close(); };                  // 点旁边的空白也关
    document.body.append(e);
    return e;
  };

  // 大的那几个数：单位、是哪一天（「明天」「12-28」）、「/ 总层数」小一号，隔几天才完、一千多层的，四个数一行也放得下。字一个不少，读出来还是原来那一句；没有数字的（「已完成」）照样写大
  const sized = (text) => (/\d/.test(text) ? text.split(/(\p{L}+|^\d\d-\d\d(?= )|\/ .+$)/u).map((s, i) => (i % 2 ? make("small", "", s) : s)) : [text]);
  const pairs = (dl, items) => fill(dl, items.map(([k, v]) => [k, typeof v === "string" ? v : v.map((s) => [s.color_hex, s.material])]), () => items.map(([k, v]) => {
    const dd = make("dd");
    if (typeof v === "string") { dd.append(...(dl.className === "numbers" ? sized(v) : [v])); dd.title = v; } else v.forEach((s, i) => {
      const chip = make("i", "chip");
      chip.style.background = s.color_hex || "transparent";
      dd.append(chip, ...(s.material === v[i + 1]?.material && i + 1 < v.length ? [] : [`${s.material || "?"} `]));      // 挨着的几卷是同一种料，料名只写一次
    });
    const cell = make("div", "", make("dt", "", t(k)), dd);
    cell.dataset.k = k;                                // 样式按它认是哪一格
    return cell;
  }));
  const running = (j) => [                             // 打印中：剩余、预计完成、已用、层数
    ["left", j.remaining_s == null ? "—" : long(j.remaining_s)],
    ["ends", j.remaining_s == null ? "—" : when(Date.now() + j.remaining_s * 1000)],
    ["spent", j.elapsed_s == null ? "—" : long(j.elapsed_s)],
    ["layer", j.layer == null ? "—" : `${j.layer} / ${j.total_layers ?? "?"}`],
  ];
  const slotsOf = (st) => st.filament.flatMap((b) => b.slots).filter((s) => s.present);

  // ================================================================ 总览
  const overview = () => {
    const top = frame("overview"), cards = new Map(), lists = make("section", "lists");
    let floor = [], files = null, prints = [], history = null, totals = {}, fonts = 0;   // null = 还没读到；fonts：字体到了，行高会变，清单要重新量
    let projects = {}, targets = {}, photos = [];      // 文件出自哪个切片项目；是给哪台切的；任务结束时拍的照片（文件名以打印记录的编号开头）
    let me = null, owners = null, senders = null, mine = false;   // 我是谁；打印记录、送来的文件各是谁的；「只看我的」开着没有
    const shown = (who) => (wall ? null : who);        // 人名写到页面上之前都先过这一道：挂墙屏上一个也不写
    const named = (key, who) => (shown(who) ? [t(key, { who })] : []);
    const ours = (who) => !mine || who === me.name;
    const only = Object.assign(make("button", "", t("mineOnly")), { type: "button", hidden: true, title: t("mineHint") });
    only.onclick = () => { mine = !mine; only.setAttribute("aria-pressed", String(mine)); draw(); };
    only.setAttribute("aria-pressed", "false");
    if (!wall) top.tool(only);
    const panels = new Map(), shapes = new Map();
    const box = (key) => {
      const extra = make("span", "muted"), ul = make("ul"), e = make("section", "card list", make("div", "head", make("h2", "", t(key)), extra), ul);
      lists.append(e);
      return { e, extra, ul };
    };
    const alarms = box("alarms"), queue = box("queue"), recent = box("recent");
    document.body.append(lists);

    const rows = ({ ul }, items, none) => {            // 放得下几行就放几行，剩下的写个数
      const oneScreen = getComputedStyle(document.body).overflow === "hidden";
      fill(ul, [items, none, ul.clientHeight, ul.clientWidth, oneScreen, fonts], () => items.length ? items.slice(0, oneScreen ? 40 : 8).map(({ state, cells: [name, ...more], open, hint, full = name }) => {
        const dot = make("i", "dot"), first = make(open ? "button" : "b", open ? "open" : "", name);
        tone(dot, state);
        first.title = full;                            // 显示的名字去掉了开头的日期编号，也可能放不下：停上去看得到全的
        if (open) Object.assign(first, { type: "button", title: `${full}\n${hint}`, onclick: open });
        return make("li", "", dot, first, ...more.map((c) => (c.who ? make("span", "who", c.who) : make("span", "", c))));
      }) : [make("li", "", make("span", "", none))]) && (() => {
        let kept = ul.children.length;
        const tail = make("li", "", make("span"));
        const rest = () => { put(tail.firstChild, t("more", { n: items.length - kept })); ul.append(tail); };
        if (items.length > kept) rest();
        while (oneScreen && kept > 1 && ul.scrollHeight > ul.clientHeight + 1) {
          ul.children[--kept].remove();
          rest();
        }
      })();
    };

    const madeFor = (f) => floor.filter((p) => slug(p.name) === targets[f.job]).map((p) => p.name.replace(/ Kobra S1$/, ""));
    const stored = (job) => {                          // 同名的送过几次：最后打的那个才是
      const all = (files || []).filter((f) => stem(f.model) === stem(job)), last = (f) => String(f.printed?.at(-1) || "");
      return all.sort((a, b) => (last(a) < last(b)) - (last(a) > last(b)))[0];
    };
    const tried = (f) => f.printed?.length            // 打过没有。从局域网直接开打的，「打印」页不知道，看打印历史
      || (history || []).some((h) => h.ended_at && stem(h.file_name || h.job) === stem(f.model) && Date.parse(h.ended_at) > utcTime(f.time));
    const shapeOf = (file) => {                        // 零件图：每个文件只取一次
      if (!shapes.has(file.job)) {
        shapes.set(file.job, null);
        get(`/print/api/jobs/${file.job}/shape`).then((s) => { shapes.set(file.job, s); draw(); }).catch(() => shapes.delete(file.job));
      }
      const s = shapes.get(file.job);
      return s?.layers ? s : null;
    };
    const outcome = (h) => {                           // 上游只看得到「任务没了」，记成 unknown；「打印」页记得是谁停的
      if (h.result !== "unknown") return h.result;
      const at = Date.parse(h.ended_at);
      const same = prints.flatMap((p) => p.bookings).find((b) => b.printer === h.printer_name && stem(b.file) === stem(h.file_name || h.job)
        && Math.abs(utcTime(b.time) - at) < 3 * 60000);
      return { stoped: "cancelled", stopped: "cancelled", finished: "finished", failed: "failed" }[same?.state] || "unknown";
    };

    const viewName = make("h2"), viewFacts = make("span", "muted"), viewBody = make("div", "pictures"), view = popup(viewName, viewFacts);
    view.append(viewBody);
    const showPhoto = (h) => {
      title(viewName, h.job);
      put(viewFacts, [h.printer_name, t(outcome(h)), when(h.ended_at), long(h.print_seconds)].join(" · "));
      const file = `${h.id}.jpg`, src = `/api/photos/${file}`;                 // 每个任务只有这一张
      const link = Object.assign(make("a", "", Object.assign(make("img"), { src, alt: t("asSeen") })), { href: src, target: "_blank" });
      viewBody.replaceChildren(photos.includes(file) ? make("figure", "", link, make("figcaption", "muted", t("asSeen"))) : make("p", "", t("noPhoto")));
      view.showModal();
    };
    const openInSlicer = (f) => {                      // 首页的 loft.js 管切换标签与打开；单独打开的这一页没有标签栏
      const shell = window.top.loftSlicer;
      if (shell) shell(f.job, f.model, projects[f.job]); else window.open("/#slicer");
    };

    const build = (p) => {
      const name = make("h2"), pill = make("span", "pill"), where = make("span", "muted"), job = make("b"), pct = make("span"), bar = make("i");
      const picture = Object.assign(make("canvas"), { hidden: true }), blank = make("p", "muted"), part = make("div", "part", picture, blank), numbers = make("dl", "numbers"), facts = make("dl", "facts");
      const cam = eye(p.id, () => ({ name: cards.get(p.id)?.p.name || p.name })), taken = takenButton(p.id, () => quick().then(draw));
      const barBox = make("div", "bar", bar);
      const shot = make("div", "shot", ...cam.spot()), due = pickupBar(taken);
      const el = make("article", "card printer", make("div", "head", name, where, pill), make("div", "eyes", shot, part), make("div", "job", job, pct), barBox, numbers, facts);
      top.printers.append(el);
      let big = null;
      if (p.second && !wall) {                         // 放大的画面只有另外装了摄像头的才有；挂墙屏只用打印机自己的
        const large = make("div", "shot", ...cam.spot());
        both(large, p);
        big = popup(make("h2", "", p.name));
        big.append(large);
        shot.append(make("div", "views", button(t("enlarge"), () => big.showModal())));
      }
      if (!wall) shot.append(due);                     // 挂墙屏上没有人点；要取件，上面的状态写着
      return { p, el, name, pill, taken, due, where, job, pct, bar, barBox, picture, blank, numbers, facts, cam, big };
    };
    const draw = () => {
      for (const p of floor) {
        if (!cards.has(p.id)) cards.set(p.id, build(p));
        const c = cards.get(p.id), st = p.status, j = st.job, busy = isWorking(p), sum = totals[p.id] || {}, panel = panels.get(p.id) || {};
        c.p = p;
        const last = history?.find((h) => h.printer_id === p.id && h.ended_at), file = stored(busy ? j.file_name || j.name : last?.file_name || last?.job || "");
        put(c.name, p.name);
        put(c.pill, wordOf(p));
        tone(c.el, stateOf(p));
        pickup(c.due, p);
        c.taken.hidden = wall || !plateOf(p);
        put(c.where, st.firmware ? `${p.host} · ${st.firmware}` : p.host);
        const task = busy ? j.name || "—" : last?.job;
        title(c.job, task || "", busy ? plain(task) : last ? t("lastJob", { job: plain(task) }) : t(history ? "noJob" : "loading"));
        put(c.pct, busy && j.progress_pct != null ? `${Math.round(j.progress_pct)} %` : "");
        c.barBox.classList.toggle("rest", !busy);      // 没在打：看不见，但位置留着，两张卡的画面、数字才对得齐
        c.bar.style.width = `${j.progress_pct || 0}%`;
        pairs(c.numbers, busy ? running(j) : [
          ["result", last ? t(outcome(last)) : "—"], ["took", last ? long(last.print_seconds) : "—"], ["ended", last ? when(last.ended_at) : "—"],
          ["total", sum.total_jobs ? long(sum.total_seconds) : "—"],
        ]);
        const shape = file && shapeOf(file);
        c.picture.hidden = !shape;
        c.blank.hidden = Boolean(shape);
        put(c.blank, !files || !history || file && shapes.get(file.job) === null ? t("loading") : [t("noShape"), busy && !file && t("noPart")].filter(Boolean).join("\n"));
        if (shape) {
          const colors = [];
          for (const f of file.filaments || []) colors[f.index] = f.color;
          window.loftShape(c.picture, shape, { layer: busy ? j.layer ?? 0 : Infinity, colors });
        }
        const fan = (k) => { const n = st.fans.find((f) => f.key === k)?.percent; return n == null ? "—" : `${n} %`; }, slots = slotsOf(st);
        pairs(c.facts, [                               // 每张卡都是这几格、这个次序，没有的写「—」：几张卡一格对一格。耗材占两格（四卷四种料也写得全）。只有「开始打印的人」知道才写，所以排在最后
          ["nozzle", degrees(st.temps.find((x) => x.key === "nozzle"))], ["bed", degrees(st.temps.find((x) => x.key === "bed"))],
          ["speed", panel.speed ? t(panel.speeds[panel.speed]) : "—"], ["light", panel.light == null ? "—" : t(panel.light ? "on" : "off")],
          [busy ? "used" : "usedLast", (file?.filaments || []).map((f) => `${f.type} ${f.grams} g`).join(" + ") || "—"],
          ["blow", `${fan("part")} / ${fan("aux")}`], ["filament", slots.length ? slots : "—"],
          ["size", shape ? `${shape.size.map((n) => Math.round(n)).join(" × ")} mm` : "—"],
          ["jobs", !sum.total_jobs ? "—" : busy ? t("jobSum", { n: sum.total_jobs, t: brief(sum.total_seconds) }) : String(sum.total_jobs)],
          ["success", sum.success_rate == null ? "—" : `${Math.round(sum.success_rate * (sum.success_rate <= 1 ? 100 : 1))} %`],
          ...(busy && shown(p.by) ? [["by", p.by]] : []),
        ]);
      }
      for (const [id, c] of cards) if (!floor.some((p) => p.id === id)) { c.el.remove(); c.big?.remove(); cards.delete(id); }

      const bad = [];
      const alarm = (state, key, p, more = {}) => bad.push({ state, cells: [t(key, { p: p?.name, ...more })], full: t(key, { p: p?.name, ...more, job: more.name }) });
      if (top.old()) alarm("failed", "aStale");
      for (const p of floor) {
        const st = p.status, last = history?.find((h) => h.printer_id === p.id && h.ended_at), dark = cards.get(p.id).cam.dark;
        if (!online(p)) { alarm("failed", "aOffline", p, { t: st.last_seen_at ? when(st.last_seen_at) : "—" }); continue; }
        const said = st.errors.filter((e) => e.code !== "10601");       // 10601 = 有人按了停止，不是故障
        for (const e of said) alarm("failed", "aError", p, { m: [e.code, e.message].filter(Boolean).join(" ") });
        if (["error", "failed"].includes(st.state) && !said.length) alarm("failed", "aState", p);
        if (st.state === "paused") alarm("paused", "aPaused", p);
        if (last && !isWorking(p) && outcome(last) === "failed" && Date.now() - Date.parse(last.ended_at) < 864e5) alarm("failed", "aFailed", p, { job: plain(last.job), name: last.job });
        if (p.camera?.kind && dark && Date.now() - dark > 30000) alarm("paused", "aCamera", p);
        if (plateOf(p)) alarm("paused", "aError", p, { m: wordOf(p) });
      }
      rows(alarms, bad, t("noAlarms"));
      const now = floor.filter(isWorking).map((p) => stored(p.status.job.file_name || p.status.job.name));
      const waiting = (files || []).filter((f) => !tried(f) && !now.includes(f) && ours(senders?.[f.job])).reverse();
      only.hidden = !me || !owners || !senders || !files || !history;   // 五样都读到过才给筛：不然「没有你的」可能只是还没读到
      const none = (list, word, own) => t(list ? (mine ? own : word) : rest ? "listLost" : "loading");   // 清单是空的时候说什么：没读到不能说成没有
      put(recent.extra, mine ? t("mineOnly") : "");
      put(queue.extra, [mine && t("mineOnly"), waiting.length && t("queueSum", { n: waiting.length, t: long(waiting.reduce((n, f) => n + seconds(f.values?.print_time), 0)) })].filter(Boolean).join(" · "));
      rows(queue, waiting.map((f) => ({ id: f.job, state: "idle", hint: [...named("sentBy", senders?.[f.job]), t("inSlicer")].join("\n"), open: wall ? null : () => openInSlicer(f), full: stem(f.model),
        cells: [plain(stem(f.model)), ...madeFor(f), ...named("sentBy", senders?.[f.job]).map((who) => ({ who })), (f.filaments || []).map((x) => x.type).join("+"), seconds(f.values?.print_time) ? long(seconds(f.values.print_time)) : ""] })), none(files, "noQueue", "noQueueMine"));
      // 「最近打印记录」一条里东西最多：人只写名字，整句「由 … 开始」停在这一条上看得到。写着人的那一格（who），带鱼屏上放不下时可以短一点，也是停上去看全
      rows(recent, (history || []).filter((h) => h.ended_at && ours(owners?.[h.id])).slice(0, 20).map((h) => ({ id: h.id, state: outcome(h), hint: [...named("startedBy", owners?.[h.id]), t("seePhoto")].join("\n"), open: wall ? null : () => showPhoto(h), full: h.job,
        cells: [plain(h.job), ...(!wall && photos.includes(`${h.id}.jpg`) ? [t("photo")] : []), h.printer_name.replace(/ Kobra S1$/, ""), ...named("startedBy", owners?.[h.id]).map(() => ({ who: owners[h.id] })), t(outcome(h)), long(h.print_seconds), when(h.ended_at)] })), none(history, "noRecent", "noRecentMine"));
    };

    let first = null, rest = false;                    // first：什么时候第一次有了打印机的数据；rest：任务与文件也读过一遍了
    const slow = async () => {
      const [sent, past, sums, from, shots, to, self, whose, senderOf] = await Promise.allSettled(["/print/api/history", "/api/history?limit=200", "/api/history/summary", "/print/api/projects", "/api/photos", "/print/api/targets",
        ...(wall ? [] : ["/api/loft/me", "/api/loft/owners", "/print/api/senders"])].map((path) => get(path)));
      projects = from.value || projects;
      targets = to.value || targets;
      photos = shots.value || photos;
      me = self?.value || me;
      owners = whose?.value?.jobs || owners;
      senders = senderOf?.value || senders;
      if (sent.value) { files = sent.value.filter((j) => j.kind === "job" && /\.gcode$/i.test(j.model || "")); prints = sent.value.filter((j) => j.kind === "print"); }
      if (past.value) history = past.value;
      if (sums.value) totals = Object.fromEntries(sums.value.printers.map((s) => [s.printer_id, s]));
    };
    const quick = async () => {
      const list = await get("/api/printers");
      await Promise.allSettled(list.map(async (p) => panels.set(p.id, online(p) ? await get(`/api/printers/${p.id}/panel`) : null)));
      floor = list;
      top.fresh(floor);
    };
    const start = async () => {
      await quick();
      first = Date.now();
      slow().finally(() => { rest = true; draw(); });   // 「打印」那边不回话，也不能挡着打印机的状态
    };
    every(5000, async () => { await (first ? quick() : start()).finally(draw); });
    every(30000, async () => { if (first) await slow(); });
    new ResizeObserver(draw).observe(document.body);
    document.fonts.addEventListener("loadingdone", () => { fonts += 1; draw(); });

    if (wall && parent !== window) {                   // 数据有了，画面也有了（最多再等 6 秒）才请外层把这一页亮出来
      const timer = setInterval(() => {
        if (!first || Date.now() - first < 6000 && (!rest || [...cards.values()].some((c) => online(c.p) && c.cam.dark))) return;
        clearInterval(timer);
        parent.postMessage({ loft: "ready" }, "*");
      }, 200);
    }
  };

  // ================================================================ 控制
  const control = () => {
    const top = frame("control"), cards = new Map();
    // 这一页的按钮管着真的打印机：放上来以后就不能自己挪位置，不然人正要点「暂停」，点到的是空处。摄像头那一格从一开始就占好，连没连上都一样高（loft-pages.css）；另外三样在这里：
    //   一、数据、字体、下面那个链接都齐了，卡片才放上来，不先放一张空的再撑开。后两样最多等 1.5 秒；有一台一直不回话，最多等它 3 秒，别的那台要停还得停得了
    const soon = (ms, job) => Promise.race([job().catch(() => {}), new Promise((r) => setTimeout(r, ms))]);
    const fonts = Promise.all(["--font-sans", "--font-num"].map((v) => document.fonts.load(`600 14px ${getComputedStyle(root).getPropertyValue(v)}`))).catch(() => {});
    //   二、画面多高看窗口多高（--tall）。浏览器顶上冒出一条提示（下载、翻译、远程操作），窗口就矮几十像素：不跟。差了 100 像素以上（在改窗口大小、转了屏）才跟
    let tall = 0;
    const size = () => {
      if (Math.abs(innerHeight - tall) <= 100) return;
      tall = innerHeight;
      root.style.setProperty("--tall", `${tall}px`);
    };
    addEventListener("resize", size);
    size();

    const build = (p) => {
      const c = { p, panel: null, sending: false, turn: 0, heard: 0, asking: null };
      const name = make("h2"), pill = make("span", "pill"), about = make("span", "muted"), trouble = make("span", "muted line"), said = Object.assign(make("p", "said"), { role: "status" });
      const job = make("b"), pct = make("span"), bar = make("i"), numbers = make("dl", "numbers");
      const task = make("div", "task", make("div", "job", job, pct), make("div", "bar", bar), numbers);
      const info = () => {
        const st = c.p.status, j = st.job, heat = (k) => degrees(st.temps.find((x) => x.key === k));
        return { name: c.p.name, lines: [
          ...(isWorking(c.p) ? [`${Math.round(j.progress_pct || 0)} %  ${j.layer == null ? "" : `${j.layer}/${j.total_layers ?? "?"}`}  ${j.remaining_s == null ? "" : `${t("left")} ${long(j.remaining_s)}`}`] : []),
          `${t("nozzle")} ${heat("nozzle")}  ${t("bed")} ${heat("bed")}`] };
      };
      const shot = make("div", "shot", ...eye(p.id, info).spot());
      if (p.second) both(shot, p);
      const taken = takenButton(p.id, () => refresh(c)), due = pickupBar(taken);
      shot.append(due);

      // 发一个命令：发的时候整张卡片不能点；打印机的回答写在下面那一行
      const send = async (path, body, what) => {
        c.sending = c.told = true;
        said.className = "said";
        put(said, t("sending"));
        show();
        try {
          const r = await get(`/api/printers/${p.id}/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
          put(said, t(r.message === "Done." ? "done" : "sent", { what }));
        } catch (e) {
          said.className = "said bad";
          put(said, t(e.refused ? "refused" : "unsure", { what, why: e.message }));
        }
        c.sending = false;
        await refresh(c).catch(() => {});
        show();
      };
      const pause = button(t("pause"), () => send("control", { action: "pause" }, t("pause")));
      const resume = button(t("resume"), () => send("control", { action: "resume" }, t("resume")));
      const stop = button(t("stop"), () => {
        if (confirm(t("askStop", { p: c.p.name, job: c.p.status.job.name || "?" }))) send("control", { action: "stop" }, t("stop"));
      }, "danger");
      const speeds = make("div", "row", make("span", "name", t("speed")));
      const heaters = make("div", "printer"), fans = make("div", "fans");
      const own = Object.assign(make("div", "row"), { hidden: true });
      let asked = "";                                  // 去打印机自己那一页的地址，要过的是哪一台的（按 IP）
      const link = async () => {                       // 地址不在页面数据里，单独去要：服务端只给管理员。要到一次就够；说了不给的，也不再要
        const host = c.p.layer === "rinkhals" ? c.p.host : "";
        if (host === asked) return;
        asked = host;
        own.hidden = true;
        if (!host) return;
        try {
          const { url } = await get(`/api/printers/${p.id}/console`);
          own.replaceChildren(Object.assign(make("a", "", t("ownPage")), { href: url, target: "_blank", rel: "noopener noreferrer" }), make("span", "muted", t("ownNote")));
          own.hidden = asked !== host;
        } catch (e) { if (!e.refused && asked === host) asked = ""; }          // 没问成：下一轮再要
      };
      const light = button("", () => send("panel", { action: "light", on: !c.panel.light }, `${t("light")} ${t(c.panel.light ? "off" : "on")}`), "light");
      const el = make("article", "card printer", make("div", "head", name, about, pill, trouble), shot, task, make("div", "row", pause, resume, stop, light), said, speeds, heaters, fans, own);
      el.id = p.id;

      const heater = new Map(), fan = new Map(), speed = new Map();
      const show = () => {
        const st = c.p.status, x = c.panel, busy = isWorking(c.p), able = online(c.p) && !c.sending && x && !x.blocked, free = able && !x.calibrating;
        put(name, c.p.name);
        put(pill, wordOf(c.p));
        tone(el, stateOf(c.p));
        pickup(due, c.p);
        taken.hidden = !plateOf(c.p);
        const { layer, klippy } = c.p, sick = online(c.p) && klippy;   // 不知道是哪一种的，只写固件号。离线时不说「上次检查时」怎样：先要紧的是离线
        put(about, [st.firmware && `${t("firmware")} ${st.firmware}`, layer && t(layer)].filter(Boolean).join(" · "));
        put(trouble, !sick ? "" : klippy === "startup" ? t("k:startup") : t("notReady", { why: t(WORDS[`k:${klippy}`] ? `k:${klippy}` : "k:other") }));
        trouble.hidden = !sick;
        link();
        title(job, busy ? st.job.name || "" : "", busy ? plain(st.job.name || "—") : online(c.p) && st.state !== "unknown" ? t("noTask") : "—");   // 离线、刚连上还不知道状态：不能说「没有任务」
        put(pct, busy && st.job.progress_pct != null ? `${Math.round(st.job.progress_pct)} %` : "");
        bar.style.width = `${busy && st.job.progress_pct || 0}%`;
        const slots = slotsOf(st);
        pairs(numbers, [...running(busy ? st.job : {}), ["filament", slots.length ? slots : "—"]]);      // 没有料的也写「—」：两台的那一排，格数一样
        // 还没操作过：说说现在能做什么、按钮为什么是灰的。校准分两种：任务开头的校准仍可暂停、停止（上游照收），没有任务的校准只收灯光
        const why = !online(c.p) ? "offHint" : !x || st.state === "unknown" ? "waitHint" : x.calibrating ? (busy ? "calibHint" : "busyHint") : busy ? "" : "idleHint";
        if (!c.told) put(said, online(c.p) && x?.blocked || (why && t(why)));
        pause.hidden = st.state === "paused";
        resume.hidden = !pause.hidden;
        pause.disabled = !able || !["printing", "preparing"].includes(st.state) || !busy;
        resume.disabled = !able || !busy;
        stop.disabled = !able || !busy;
        light.hidden = !x && !light.textContent;       // 打开页面时就离线：灯是开是关还不知道，不摆一个没有字的按钮
        speeds.hidden = !speed.size && !Object.keys(x?.speeds || {}).length;   // 同上：没有档位可列时不留一行只有「速度模式」四个字
        if (!x) {                                      // 离线：没有读数，已经画出来的都变灰
          for (const e of [light, ...speed.values(), ...[...heater.values()].flatMap((h) => h.bits), ...[...fan.values()].map((f) => f.slide)]) e.disabled = true;
          return;
        }
        const known = (x.heaters || []).every((h) => h.target != null);   // 刚重连上时目标未知，不能当成 0 往上加
        for (const [level, word] of Object.entries(x.speeds || {})) {
          if (!speed.has(level)) {
            const b = button(t(word), () => send("panel", { action: "speed", level: Number(level) }, `${t("speed")} ${t(word)}`));
            speed.set(level, b);
            speeds.append(b);
          }
          speed.get(level).disabled = !free || !busy;
          speed.get(level).setAttribute("aria-pressed", String(busy && x.speed === Number(level)));
        }
        for (const h of x.heaters || []) {
          if (!heater.has(h.key)) {
            const now = make("span", "now"), field = Object.assign(make("input"), { type: "number", step: 1, max: h.max, inputMode: "numeric" });
            field.setAttribute("aria-label", `${t(h.key)} °C`);
            const go = () => { if (field.value !== "" && field.reportValidity()) { field.blur(); send("panel", { action: "temp", heater: h.key, target: Number(field.value) }, `${t(h.key)} ${field.value} °C`); } };
            const by = (n) => { if (field.value === "") return; field.value = Math.min(h.max, Math.max(Number(field.min), Number(field.value) + n)); go(); };
            const bits = [button("−5", () => by(-5)), field, button("+5", () => by(5)), button(t("set"), go), button(t("off"), () => { field.value = 0; go(); })];
            field.onkeydown = (e) => { if (e.key === "Enter") go(); };
            heaters.append(make("div", "row", make("span", "name", t(h.key)), now, make("span", "steps", ...bits.slice(0, 3)), ...bits.slice(3)));   // −5、数、+5 在一起换行
            heater.set(h.key, { now, field, bits });
          }
          const { now, field, bits: [down, , up, set, off] } = heater.get(h.key);
          put(now, h.current == null ? "—" : `${Math.round(h.current)} °C`);
          field.min = busy ? h.min : 0;
          if (document.activeElement !== field) field.value = h.target == null ? "" : Math.round(h.target);
          for (const b of [field, set]) b.disabled = !free || !busy || !known;
          for (const b of [down, up]) b.disabled = set.disabled || !h.target;
          off.hidden = busy;                            // 打印中不给关：喷嘴一凉就堵，热床一凉零件就翘
          off.disabled = !free || !known || !h.target;
        }
        for (const f of x.fans || []) {
          if (!fan.has(f.key)) {
            const now = make("span", "now"), slide = Object.assign(make("input"), { type: "range", min: 0, max: 100, step: 5 });
            slide.setAttribute("aria-label", t(f.key));
            slide.oninput = () => put(now, `${slide.value} %`);
            slide.onchange = () => { slide.blur(); send("panel", { action: "fan", fan: f.key, percent: Number(slide.value) }, `${t(f.key)} ${slide.value} %`); };
            fans.append(make("div", "row", make("span", "name", t(f.key)), now, slide));
            fan.set(f.key, { now, slide });
          }
          const { now, slide } = fan.get(f.key);
          if (document.activeElement !== slide) { slide.value = f.percent ?? 0; put(now, f.percent == null ? "—" : `${f.percent} %`); }
          slide.disabled = !free;
        }
        light.disabled = !able;
        put(light, t("lightIs", { state: t(x.light ? "on" : "off") }));
        light.setAttribute("aria-pressed", String(Boolean(x.light)));
      };
      return Object.assign(c, { el, show, ready: soon(1500, () => Promise.all([fonts, link()])) });
    };

    // 一台一台各问各的：哪台先答就先更新哪台，一台不回话，别的那台该能点的马上就能点。上一次问的还没答：先照新清单写上它在做什么，不再问一遍。
    // again：刚发过命令，一定要重新问。后问的已经答了，先问的再答就不要了
    const read = (c, again) => {
      if (c.asking && !again && online(c.p)) { c.show(); return c.asking; }
      const turn = ++c.turn, asking = c.asking = (online(c.p) ? get(`/api/printers/${c.p.id}/panel`) : Promise.resolve(null))
        .then((x) => { if (turn > c.heard) { c.heard = turn; c.panel = x; } }, () => {})
        .then(() => { if (c.asking === asking) c.asking = null; c.show(); });
      return asking;
    };
    const refresh = async (mine) => {                  // mine：等到这一台答了才算完；别的不等
      const list = await get("/api/printers");
      for (const p of list) if (cards.has(p.id)) cards.get(p.id).p = p; else cards.set(p.id, build(p));
      const all = list.map((p) => cards.get(p.id)), asked = new Map(all.map((c) => [c, read(c, c === mine)])), late = all.filter((c) => !c.placed);
      if (late.length) await Promise.all(late.map((c) => Promise.all([soon(3000, () => asked.get(c)), c.ready])));
      top.fresh(list);
      for (const c of late) {
        c.show();
        if (!c.placed) top.printers.append(c.el);
        c.placed = true;
      }
      await asked.get(mine);
    };
    const go = () => {                                 // 首页卡片上的「控制」带着打印机编号过来：#/<编号>
      const want = location.hash.replace(/^#\/?/, "");
      for (const [id, c] of cards) c.el.classList.toggle("here", id === want && cards.size > 1);
      if (cards.has(want)) cards.get(want).el.scrollIntoView({ block: "nearest" });
    };
    addEventListener("hashchange", go);
    refresh().then(go, () => {});
    every(3000, refresh);
  };

  // ================================================================ 人员：只看，不发任何会改东西的请求
  const people = () => {
    const top = frame("people"), have = {}, MOST = 100; // have.me、have.seen、have.acts：undefined = 还没读到，null = 没读到（会再试）
    let locked = false, turn = 0;                      // locked：服务端说这几样只给管理员
    const card = (title, cls = "") => { const body = make("div", "body"), e = make("section", `card ${cls}`, make("h2", "", t(title)), body); top.printers.append(e); return { e, body }; };
    const mine = card("meCard"), gate = card("gateCard"), seen = card("seenCard", "long"), acts = card("actsCard", "long");
    const p = (text) => make("p", "", text), small = (text) => make("p", "muted", text), missing = (it) => [p(t(it === null ? "notRead" : "loading"))];
    const at = (d) => make("time", "", `${day(d)} ${clock(d)}`);
    // 同一个组有带域名、不带域名两种写法，合成一行
    const groups = (ids) => make("ul", "groups", ...[...new Set(ids.map((id) => id.split("\\").pop()))].map((id) => make("li", "", make("code", "", id))));
    const table = (heads, rows) => {                   // 窄屏上一行变成一小块，每个值前面写着它是哪一栏（data-label）。要解释的栏，悬停时说（词表里的 …Tip）
      const hint = (e, h) => { if (WORDS[`${h}Tip`]) e.title = t(`${h}Tip`); return e; };
      const cell = (kids, i) => { const td = hint(make("td", "", make("div", "", ...[kids].flat())), heads[i]); td.dataset.label = t(heads[i]); return td; };
      return make("table", "", make("thead", "", make("tr", "", ...heads.map((h) => hint(make("th", "", t(h)), h)))), make("tbody", "", ...rows.map((r) => make("tr", "", ...r.map(cell)))));
    };

    const pick = (label, all) => {                     // 筛选：选了就重新去问服务端，不是在读到的这 100 条里挑
      const box = Object.assign(make("select"), { value: "" });
      box.setAttribute("aria-label", t(label));
      box.onchange = () => { have.acts = undefined; draw(); load(); };
      return { box, known: new Map([["", t(all)]]) };
    };
    const who = pick("colWho", "everyone"), where = pick("colPrinter", "everyPrinter"), found = make("div", "body");
    const choices = ({ box, known }) => {
      const now = box.value;
      if (fill(box, [...known], () => [...known].map(([value, text]) => Object.assign(make("option", "", text), { value })))) box.value = now;
    };
    const pair = (label, { box }) => make("div", "row", make("span", "muted", t(label)), box);   // 字和它的框在一起换行，不会字在上一行末尾、框在下一行
    const filters = Object.assign(make("div", "row", pair("colWho", who), pair("colPrinter", where)), { hidden: true });      // 筛的是「最近的活动」；读到了、也看得到活动的人才有
    top.tool(filters);
    acts.body.append(small(t("actsNote")), found);

    const UNSURE = /(^|; )outcome unknown$/;           // 程序发的指令，不知道办没办成的，后端在内容末尾注一句（api_v1.py 的 UNSURE）：那是结果，写到结果那一栏
    const did = (e) => {                               // 做了什么：动作、对哪个文件、改成了多少、为什么
      const said = (e.detail || "").replace(UNSURE, ""), both = `${e.action} ${said}`, path = /^[A-Z]+ (\/.*)/.exec(said)?.[1], area = path && Object.keys(WORDS).find((k) => k[0] === "/" && path.startsWith(k));
      const known = WORDS[both] || WORDS[e.action] && e.action !== "other", detail = WORDS[both] || !known ? "" : path ? t(area || "otherSettings") : WORDS[said] ? t(said)
        : said.replace(/^(nozzle|bed|part|aux)\b/, (w) => t(w));
      return [make("b", "", t(WORDS[both] ? both : known ? e.action : "other")),
        ...[e.target, detail, e.reason && t("reason", { why: e.reason })].filter(Boolean).map((text) => make("span", "", text))];
    };
    const nameOf = (by) => (by === "system" ? t("bySite") : by);          // system：setup 那一步，不是一个人（farm.py 的 SYSTEM）
    const doer = (e) => [make("b", "", nameOf(e.by)), ...[e.via === "api" && t("byProgram"), e.actor && t("behalf", { who: e.actor })].filter(Boolean).map((text) => make("span", "muted", text))];
    // 来访没有办没办成。「没有执行」只写给证得出的：程序发的、没成、又没注着 UNSURE（api_v1.py 只有被拒绝、没发出去才这样记）。其余没成的都写「不确定」，
    // 网页上点的也在内：服务端只记了没成，分不出是被拒绝还是没等到答复。没成的多半不怪这个人（打印机离线、没等到答复），所以不加粗，原因放在悬停提示里
    const failed = (how, why = how) => Object.assign(make("span", "", t(how)), { title: t(`${why}Tip`) });
    const outcomeOf = (e) => (e.action === "sign-in" ? "—" : e.ok ? t("accepted") : e.action === "other-site" ? failed("blocked") : UNSURE.test(e.detail || "") ? failed("unsureDone") : e.via === "api" ? failed("notDone") : failed("unsureDone", "byHand"));

    const draw = () => {
      const { me, seen: all, acts: list } = have;
      fill(mine.body, [me, me === null], () => (me ? [make("p", "me", make("b", "", me.name), ...(me.admin ? [make("span", "pill", t("isAdmin"))] : [])), ...(me.open ? [] : [make("h3", "", t("myGroups")), me.groups.length ? groups(me.groups) : p(t("noGroups"))])] : missing(me)));
      seen.e.hidden = acts.e.hidden = locked;
      filters.hidden = locked || !have.seen && !have.acts;
      put(gate.e.firstChild, t(locked ? "recordCard" : "gateCard"));      // 不是管理员的，这一块改说本站会记下他什么
      fill(gate.body, [locked, all?.gate, all === null], () => (locked ? t("recordWhat").split("\n").map(p) : !all ? missing(all) : all.gate.open ? t("gateOpen").split("\n").map(p)
        : [...(all.gate.groups.length ? [p(t("gateWho")), groups(all.gate.groups)] : [p(t("gateAll"))]), p(t("gateHow")),
        ...(/^https?:\/\//i.test(all.gate.manage || "") ? [Object.assign(make("a", "", t("gateLink")), { href: all.gate.manage, target: "_blank", rel: "noopener" })] : [])]));
      // 别人的用户组，只列决定谁是管理员的（gate.groups）：别的组和打印机无关，不给别人看
      const deciding = (x) => x.groups.filter((g) => all.gate.groups.includes(g));
      fill(seen.body, [all?.people, all === null], () => (!all ? missing(all) : !all.people.length ? [p(t("noPeople"))] : [small(t("seenNote")),
        table(["colName", "isAdmin", "colGroups", "colFirst", "colLast", "colPrints"], all.people.map((x) => [make("b", "", x.name), t(x.admin ? "yes" : "no"), deciding(x).length ? groups(deciding(x)) : "—", at(x.first_seen), at(x.last_seen), x.prints]))]));
      choices(who);
      choices(where);
      fill(found, [list, list === null, [...where.known]], () => (!list ? missing(list) : !list.length ? [p(t(who.box.value || where.box.value ? "noMatch" : "noActs"))] : [
        table(["colWhen", "colWho", "colPrinter", "colWhat", "result"], list.map((e) => [at(e.at), doer(e), e.printer ? where.known.get(e.printer) || e.printer : "—", make("div", "did", ...did(e)), outcomeOf(e)])),
        ...(list.length < MOST ? [] : [small(t("onlyLast", { n: MOST }))])]));
    };
    const load = async () => {
      const my = ++turn, asked = new URLSearchParams([["limit", MOST], ["by", who.box.value], ["printer", where.box.value]].filter(([, v]) => v));
      const got = await Promise.allSettled(["/api/loft/me", "/api/loft/people", `/api/loft/activity?${asked}`, "/api/printers"].map((path) => get(path)));
      if (my !== turn) return;                         // 等的时候又换了筛选：这一批是旧条件的，不要
      const [me, all, list, printers] = got.map((r) => r.value), no = (r) => r.reason?.status === 403;
      locked = got.slice(1, 3).some(no);
      have.me = me ?? have.me ?? null;
      have.seen = all ?? have.seen ?? null;
      have.acts = list?.events ?? have.acts ?? null;
      if (locked) {                                    // 开着页面的时候被移出管理员：已经读到的也收起来，筛选框里的人名也算
        have.seen = have.acts = undefined;
        who.box.value = "";
        who.known = new Map([...who.known].slice(0, 1));
      }
      for (const x of printers || []) if (slug(x.name)) where.known.set(slug(x.name), x.name);   // 名字里一个字母、数字也没有的没有短名，别占了「所有打印机」那一项
      for (const x of have.seen?.people || []) who.known.set(x.name, x.name);
      for (const e of have.acts || []) {               // 程序和 setup 不在「来过的人」里，已经不用的打印机不在清单里：活动里见过就能选
        if (!who.known.has(e.by)) who.known.set(e.by, nameOf(e.by));
        if (e.printer && !where.known.has(e.printer)) where.known.set(e.printer, e.printer);
      }
      const lost = [have.me, have.seen, have.acts].includes(null);         // 有一样从来没读到：顶上写一次怎么办，不再另说「停在几点」
      top.say(lost ? t(got.some((r) => r.reason?.why === "nameless") ? "nameless" : "loadFail") : !locked && have.seen ? [["visitors", have.seen.people.length], ["admins", have.seen.people.filter((x) => x.admin).length]] : "", lost || got.slice(0, 3).every((r) => r.value || no(r)));
      draw();
    };
    draw();
    every(20000, load);                                // 外框过 30 秒没读到新的就说「取不到新数据」，所以要比它勤
  };

  document.addEventListener("DOMContentLoaded", () => ({ overview, control, people })[document.body.dataset.page]());
})();
