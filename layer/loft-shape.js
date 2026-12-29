// 把 gcode_shape.py 读出来的外墙轮廓画成立体的零件。「总览」与「打印」页的预览共用。
//   loftShape(canvas, 数据, { layer: 打到第几层（不给 = 整个零件）, turn: 转角（弧度）, colors: 每个耗材的颜色 })
// 画法：从下往上一层盖一层。每层先铺满，再沿边描一圈，描边的明暗按朝向算；还没打的部分只画淡淡的轮廓。
"use strict";
window.loftShape = (canvas, shape, { layer = Infinity, turn = 0.6, colors = [] } = {}) => {
  const box = canvas.getBoundingClientRect(), dense = window.devicePixelRatio || 1;
  const W = Math.round(box.width * dense), H = Math.round(box.height * dense);
  if (!W || !H) return;
  if (canvas.width !== W || canvas.height !== H) Object.assign(canvas, { width: W, height: H });
  const g = canvas.getContext("2d"), tilt = 0.55;
  g.clearRect(0, 0, W, H);
  g.lineJoin = g.lineCap = "round";

  const [wide, deep, tall] = shape.size, c = Math.cos(turn), s = Math.sin(turn);
  const across = Math.abs(wide * c) + Math.abs(deep * s);
  const down = (Math.abs(wide * s) + Math.abs(deep * c)) * Math.sin(tilt) + tall * Math.cos(tilt);
  const scale = Math.min(W * 0.88 / across, H * 0.88 / down);
  const spot = (x, y, z) => {
    const px = x / 10 - wide / 2, py = y / 10 - deep / 2;
    return [W / 2 + (px * c - py * s) * scale,
      H / 2 - ((px * s + py * c) * Math.sin(tilt) + (z - tall / 2) * Math.cos(tilt)) * scale];
  };
  const base = colors.map((hex) => {                   // 太黑的料在深色底上看不见轮廓，提亮一点
    const rgb = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) || 0), dim = 70 - Math.max(...rgb);
    return dim > 0 ? rgb.map((v) => v + dim) : rgb;
  });
  const paint = (tool, light, alpha = 1) => {
    const rgb = base[tool] || base[0] || [120, 160, 230];
    return `rgb(${rgb.map((v) => Math.round(Math.min(255, v * light))).join(" ")} / ${alpha})`;
  };
  const points = (packed, z) => {
    const out = [];
    for (let i = 0, x = 0, y = 0; i < packed.length; i += 2) {
      x += packed[i]; y += packed[i + 1];
      out.push(spot(x, y, z));
    }
    return out;
  };

  shape.layers.forEach((one, i) => {
    const done = one.n <= layer, gap = (one.z - (shape.layers[i - 1]?.z ?? 0)) * Math.cos(tilt) * scale;
    const loops = one.loops.map(([tool, packed]) => [tool, points(packed, one.z)]);
    if (!done) {
      if (i % Math.ceil(shape.layers.length / 40) && i < shape.layers.length - 1) return;
      g.lineWidth = dense;
      for (const [tool, line] of loops) {
        g.strokeStyle = paint(tool, 1, 0.22);
        g.beginPath();
        line.forEach((p, k) => (k ? g.lineTo(...p) : g.moveTo(...p)));
        g.stroke();
      }
      return;
    }
    for (const tool of new Set(loops.map(([t]) => t))) {
      const mine = loops.filter(([t]) => t === tool).map(([, line]) => line);
      g.fillStyle = paint(tool, 1.05);
      g.beginPath();
      for (const line of mine) line.forEach((p, k) => (k ? g.lineTo(...p) : g.moveTo(...p)));
      g.fill("evenodd");
      const shades = new Map();
      for (const line of mine) {
        for (let k = 1; k < line.length; k++) {
          const [ax, ay] = line[k - 1], [bx, by] = line[k], dx = bx - ax, dy = (by - ay) / Math.sin(tilt), long = Math.hypot(dx, dy);
          const shade = Math.round((0.62 + 0.3 * Math.max(-1, Math.min(1, (0.5 * dy + 0.86 * dx) / (long || 1)))) * 10) / 10;
          if (!shades.has(shade)) shades.set(shade, []);
          shades.get(shade).push(line[k - 1], line[k]);
        }
      }
      g.lineWidth = Math.max(1.2 * dense, gap * 1.15);
      for (const [shade, ends] of shades) {
        g.strokeStyle = paint(tool, shade);
        g.beginPath();
        for (let k = 0; k < ends.length; k += 2) { g.moveTo(...ends[k]); g.lineTo(...ends[k + 1]); }
        g.stroke();
      }
    }
  });
};
