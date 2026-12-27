/* Balanced Portfolio · 2026-12-27 设计系统变体 · 交互与示意图表
 * 纯静态、无外部依赖；数字为示意样本（见各文件脚注）。 */
(function () {
  "use strict";

  var NS = "http://www.w3.org/2000/svg";

  function el(tag, attrs, html) {
    var node = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    if (html != null) node.innerHTML = html;
    return node;
  }

  function svgEl(tag, attrs) {
    var node = document.createElementNS(NS, tag);
    if (attrs) Object.keys(attrs).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    return node;
  }

  function seeded(seed) {
    var s = seed >>> 0;
    return function () {
      s = (s * 1664525 + 1013904223) >>> 0;
      return s / 4294967296;
    };
  }

  /* ---------- 主题 ---------- */
  var themeBtn = document.getElementById("themeToggle");
  function isDark() { return document.documentElement.getAttribute("data-theme") === "dark"; }
  if (themeBtn) {
    themeBtn.addEventListener("click", function () {
      document.documentElement.setAttribute("data-theme", isDark() ? "light" : "dark");
      themeBtn.textContent = isDark() ? "浅色" : "深色";
      renderHeat();
    });
  }

  /* ---------- 视图切换 ---------- */
  var viewButtons = Array.prototype.slice.call(document.querySelectorAll(".viewtabs button"));
  viewButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      var view = btn.getAttribute("data-view");
      viewButtons.forEach(function (b) { b.setAttribute("aria-selected", b === btn ? "true" : "false"); });
      document.querySelectorAll(".view").forEach(function (v) { v.classList.toggle("active", v.id === "view-" + view); });
      document.querySelectorAll(".mainnav a[data-nav]").forEach(function (a) {
        if (a.getAttribute("data-nav") === view) a.setAttribute("aria-current", "page");
        else a.removeAttribute("aria-current");
      });
    });
  });

  /* ---------- 宽基卡 ---------- */
  var proxies = [
    { name: "上证50", code: "000016", pe: 10.86, pct: 41.2, pb: 1.18, pbp: 38, div: 3.42 },
    { name: "沪深300", code: "000300", pe: 13.42, pct: 68.2, pb: 1.51, pbp: 63, div: 3.12 },
    { name: "中证A500", code: "000510", pe: 14.06, pct: 55.4, pb: 1.62, pbp: 57, div: 2.68 },
    { name: "中证500", code: "000905", pe: 25.31, pct: 38.6, pb: 2.05, pbp: 42, div: 1.74 },
    { name: "中证1000", code: "000852", pe: 38.64, pct: 71.9, pb: 2.74, pbp: 69, div: 1.12 }
  ];

  function pctTone(pct) { return pct < 30 ? "low" : pct > 70 ? "high" : "mid"; }

  var proxyHost = document.getElementById("proxyCards");
  if (proxyHost) {
    proxyHost.innerHTML = proxies.map(function (p) {
      var tone = pctTone(p.pct);
      return '<article class="panel proxy">' +
        '<div class="proxy-top"><span class="name">' + p.name + '</span><span class="code">' + p.code + '</span></div>' +
        '<div class="proxy-mid"><div><span class="num">' + p.pe.toFixed(2) + '</span><small>PE(TTM)</small></div>' +
        '<div class="right"><span class="pct ' + tone + '">' + p.pct.toFixed(1) + '%</span><small>5年分位</small></div></div>' +
        '<div class="pbar"><i class="' + tone + '" style="width:' + p.pct + '%"></i></div>' +
        '<div class="proxy-foot"><span>PB <b>' + p.pb.toFixed(2) + '</b> <em>(' + p.pbp + '%)</em></span><span>股息 <b>' + p.div.toFixed(2) + '%</b></span></div>' +
        '</article>';
    }).join("");
  }

  /* ---------- Valuation Band ---------- */
  var bandEl = document.getElementById("bandChart");
  var tooltip = document.getElementById("bandTooltip");
  var bandData = null;
  var BAND = { L: 44, R: 56, T: 14, B: 30, W: 860, H: 300, PE_MIN: 8, PE_MAX: 20, PX_MIN: 2800, PX_MAX: 6200 };

  function buildBandData() {
    var n = 96;
    var peAnchors = [
      [0, 10.9], [11, 12.4], [17, 12.6], [25, 16.8], [35, 14.0], [45, 10.3],
      [53, 11.8], [68, 11.2], [77, 13.0], [82, 15.6], [95, 13.42]
    ];
    var pxAnchors = [
      [0, 3010], [23, 5211], [25, 5807], [45, 3495], [68, 3200], [81, 4600], [95, 4120]
    ];
    function interp(anchors, i) {
      for (var k = 0; k < anchors.length - 1; k++) {
        var a = anchors[k], b = anchors[k + 1];
        if (i >= a[0] && i <= b[0]) {
          var t = (i - a[0]) / Math.max(1, b[0] - a[0]);
          return a[1] + (b[1] - a[1]) * t;
        }
      }
      return anchors[anchors.length - 1][1];
    }
    var rows = [];
    for (var i = 0; i < n; i++) {
      var pe = interp(peAnchors, i) + 0.18 * Math.sin(i * 0.72) + 0.1 * Math.sin(i * 0.31 + 1);
      var px = interp(pxAnchors, i) + 90 * Math.sin(i * 0.55 + 0.4);
      var base = 12.45 + 0.55 * Math.sin(i / 16) + 0.25 * Math.sin(i / 7 + 0.6);
      var spread = 1.05 + 0.25 * Math.sin(i / 21 + 1.1);
      var p25 = base - spread, p75 = base + spread * 1.02;
      var p10 = p25 - 0.85 - 0.1 * Math.sin(i / 13);
      var p90 = p75 + 0.9 + 0.15 * Math.sin(i / 11 + 0.4);
      rows.push({ i: i, pe: pe, px: px, p10: p10, p25: p25, p50: base, mean: base + 0.18, p75: p75, p90: p90 });
    }
    rows[n - 1].pe = 13.42;
    return rows;
  }

  function bandGeometry() {
    var plotW = BAND.W - BAND.L - BAND.R;
    var plotH = BAND.H - BAND.T - BAND.B;
    return {
      plotW: plotW, plotH: plotH,
      x: function (i, n) { return BAND.L + (i / (n - 1)) * plotW; },
      yPE: function (v) { return BAND.T + (1 - (v - BAND.PE_MIN) / (BAND.PE_MAX - BAND.PE_MIN)) * plotH; },
      yPX: function (v) { return BAND.T + (1 - (v - BAND.PX_MIN) / (BAND.PX_MAX - BAND.PX_MIN)) * plotH; }
    };
  }

  function drawBand() {
    if (!bandEl) return;
    var data = bandData || (bandData = buildBandData());
    var n = data.length, g = bandGeometry();
    var parts = [];

    [8, 11, 14, 17, 20].forEach(function (v) {
      var y = g.yPE(v).toFixed(1);
      parts.push('<line x1="' + BAND.L + '" x2="' + (BAND.W - BAND.R) + '" y1="' + y + '" y2="' + y + '" style="stroke:var(--border);stroke-width:1"/>');
      parts.push('<text x="' + (BAND.L - 8) + '" y="' + (+y + 3.5) + '" text-anchor="end" style="fill:var(--fg-3);font-size:10px;font-family:var(--mono)">' + v.toFixed(0) + '</text>');
    });
    [3000, 4000, 5000, 6000].forEach(function (v) {
      var y = g.yPX(v);
      if (y < BAND.T + 6 || y > BAND.H - BAND.B + 2) return;
      parts.push('<text x="' + (BAND.W - BAND.R + 8) + '" y="' + (y + 3.5) + '" text-anchor="start" style="fill:var(--fg-3);font-size:10px;font-family:var(--mono)">' + v + '</text>');
    });
    [0, 12, 24, 36, 48, 60, 72, 84].forEach(function (i) {
      var year = 2019 + i / 12;
      parts.push('<text x="' + g.x(i, n).toFixed(1) + '" y="' + (BAND.H - 8) + '" text-anchor="middle" style="fill:var(--fg-3);font-size:10px;font-family:var(--mono)">' + year + '</text>');
    });

    function polygon(topKey, bottomKey, opacity) {
      var pts = [];
      data.forEach(function (d) { pts.push(g.x(d.i, n).toFixed(1) + "," + g.yPE(d[topKey]).toFixed(1)); });
      for (var k = n - 1; k >= 0; k--) pts.push(g.x(data[k].i, n).toFixed(1) + "," + g.yPE(data[k][bottomKey]).toFixed(1));
      return '<polygon points="' + pts.join(" ") + '" style="fill:var(--primary);fill-opacity:' + opacity + '"/>';
    }
    parts.push(polygon("p90", "p10", 0.08));
    parts.push(polygon("p75", "p25", 0.13));

    function line(key, style) {
      var pts = data.map(function (d) { return g.x(d.i, n).toFixed(1) + "," + g.yPE(d[key]).toFixed(1); }).join(" ");
      return '<polyline points="' + pts + '" fill="none" style="' + style + '"/>';
    }
    parts.push(line("p50", "stroke:var(--fg-3);stroke-width:1;stroke-dasharray:4 3"));
    parts.push(line("mean", "stroke:var(--warning);stroke-width:1;stroke-dasharray:2 3"));

    var pxPts = data.map(function (d) { return g.x(d.i, n).toFixed(1) + "," + g.yPX(d.px).toFixed(1); }).join(" ");
    parts.push('<polyline points="' + pxPts + '" fill="none" style="stroke:#94a3b8;stroke-width:1.4;opacity:.9"/>');

    var pePts = data.map(function (d) { return g.x(d.i, n).toFixed(1) + "," + g.yPE(d.pe).toFixed(1); }).join(" ");
    parts.push('<polyline points="' + pePts + '" fill="none" style="stroke:var(--primary);stroke-width:2;stroke-linejoin:round;stroke-linecap:round"/>');

    var last = data[n - 1];
    parts.push('<circle cx="' + g.x(last.i, n).toFixed(1) + '" cy="' + g.yPE(last.pe).toFixed(1) + '" r="3.5" style="fill:var(--primary);stroke:var(--card);stroke-width:2"/>');

    parts.push('<line id="bandCross" x1="0" x2="0" y1="' + BAND.T + '" y2="' + (BAND.H - BAND.B) + '" style="stroke:var(--fg-3);stroke-width:1;stroke-dasharray:3 3;opacity:0"/>');
    parts.push('<rect id="bandHit" x="' + BAND.L + '" y="' + BAND.T + '" width="' + g.plotW + '" height="' + g.plotH + '" fill="transparent"/>');
    bandEl.innerHTML = parts.join("");
    bindBandHover();
  }

  function bindBandHover() {
    if (!bandEl || !tooltip) return;
    var hit = bandEl.querySelector("#bandHit");
    var cross = bandEl.querySelector("#bandCross");
    if (!hit) return;
    hit.addEventListener("mousemove", function (ev) {
      var data = bandData, n = data.length, g = bandGeometry();
      var rect = bandEl.getBoundingClientRect();
      var xSvg = (ev.clientX - rect.left) / rect.width * BAND.W;
      var i = Math.round((xSvg - BAND.L) / g.plotW * (n - 1));
      i = Math.max(0, Math.min(n - 1, i));
      var d = data[i];
      var x = g.x(d.i, n);
      cross.setAttribute("x1", x.toFixed(1));
      cross.setAttribute("x2", x.toFixed(1));
      cross.style.opacity = "1";
      var pct = Math.max(0, Math.min(100, (d.pe - d.p10) / Math.max(0.01, d.p90 - d.p10) * 80 + 10));
      var year = 2019 + Math.floor(i / 12);
      var month = (i % 12) + 1;
      tooltip.innerHTML =
        '<div class="tt-date">' + year + " 年 " + month + ' 月</div>' +
        '<div class="tt-row"><span>PE TTM</span><b style="color:var(--primary)">' + d.pe.toFixed(2) + '×</b></div>' +
        '<div class="tt-row"><span>分位</span><b>' + pct.toFixed(1) + '%</b></div>' +
        '<div class="tt-row"><span>收盘</span><b>' + Math.round(d.px) + '</b></div>';
      var box = bandEl.parentElement.getBoundingClientRect();
      var left = ev.clientX - box.left + 14;
      if (left + 170 > box.width) left = ev.clientX - box.left - 170;
      tooltip.style.left = left + "px";
      tooltip.style.top = Math.max(0, ev.clientY - box.top - 12) + "px";
      tooltip.classList.add("show");
    });
    hit.addEventListener("mouseleave", function () {
      cross.style.opacity = "0";
      tooltip.classList.remove("show");
    });
  }

  /* ---------- 行业热力 ---------- */
  var heatData = [
    ["银行", 82], ["食品饮料", 76], ["非银金融", 64], ["电力设备", 58],
    ["医药生物", 47], ["电子", 71], ["计算机", 62], ["汽车", 53],
    ["家用电器", 41], ["有色金属", 56], ["煤炭", 35], ["石油石化", 44],
    ["房地产", 22], ["机械设备", 51], ["国防军工", 66], ["通信", 59],
    ["传媒", 33], ["公用事业", 38], ["交通运输", 45], ["基础化工", 29],
    ["钢铁", 19], ["建筑材料", 27], ["农林牧渔", 61], ["商贸零售", 37]
  ];

  function heatHue(score) {
    return score <= 50 ? 145 - (score / 50) * 105 : 40 - ((score - 50) / 50) * 40;
  }

  function renderHeat() {
    var host = document.getElementById("heatGrid");
    if (!host) return;
    var dark = isDark();
    host.innerHTML = heatData.map(function (pair) {
      var h = heatHue(pair[1]);
      var bg = dark ? "hsl(" + h + " 32% 26%)" : "hsl(" + h + " 58% 88%)";
      var fg = dark ? "hsl(" + h + " 60% 84%)" : "hsl(" + h + " 45% 24%)";
      return '<div class="heat-cell" style="background:' + bg + ';color:' + fg + '" title="' + pair[0] + ' · 综合分位 ' + pair[1] + '">' +
        '<span class="hname">' + pair[0] + '</span><span class="hval">' + pair[1] + '</span></div>';
    }).join("");
  }

  /* ---------- 红利吸引力 ---------- */
  var dividend = [
    { name: "中证红利", code: "000922", y: 5.42, pct: 78 },
    { name: "上证红利", code: "000015", y: 5.86, pct: 84 },
    { name: "深证红利", code: "399324", y: 3.98, pct: 61 },
    { name: "港股通高股息", code: "930914", y: 6.85, pct: 72 }
  ];
  var divHost = document.getElementById("dividendList");
  if (divHost) {
    divHost.innerHTML = dividend.map(function (d) {
      return '<div class="divrow" title="股息率 ' + d.y.toFixed(2) + '% · 5 年分位 ' + d.pct + '%">' +
        '<span><span class="mono" style="font-size:11.5px;color:var(--fg-3);margin-right:5px">' + d.code + '</span>' + d.name + '</span>' +
        '<span class="divbar"><i style="width:' + Math.min(100, d.y / 8 * 100).toFixed(1) + '%"></i></span>' +
        '<span class="num" style="text-align:right">' + d.y.toFixed(2) + '%</span></div>';
    }).join("");
  }

  /* ---------- 散点矩阵 ---------- */
  function drawScatter(svgId, opts) {
    var svg = document.getElementById(svgId);
    if (!svg) return;
    var W = 420, H = 240, L = 38, R = 12, T = 12, B = 28;
    var pw = W - L - R, ph = H - T - B;
    var sx = function (v) { return L + (v - opts.xMin) / (opts.xMax - opts.xMin) * pw; };
    var sy = function (v) { return T + (1 - (v - opts.yMin) / (opts.yMax - opts.yMin)) * ph; };
    var out = [];
    opts.xTicks.forEach(function (v) {
      out.push('<line x1="' + sx(v).toFixed(1) + '" x2="' + sx(v).toFixed(1) + '" y1="' + T + '" y2="' + (H - B) + '" style="stroke:var(--border);stroke-width:1"/>');
      out.push('<text x="' + sx(v).toFixed(1) + '" y="' + (H - 10) + '" text-anchor="middle" style="fill:var(--fg-3);font-size:10px;font-family:var(--mono)">' + v + '</text>');
    });
    opts.yTicks.forEach(function (v) {
      out.push('<line x1="' + L + '" x2="' + (W - R) + '" y1="' + sy(v).toFixed(1) + '" y2="' + sy(v).toFixed(1) + '" style="stroke:var(--border);stroke-width:1"/>');
      out.push('<text x="' + (L - 6) + '" y="' + (sy(v) + 3.5).toFixed(1) + '" text-anchor="end" style="fill:var(--fg-3);font-size:10px;font-family:var(--mono)">' + v + '</text>');
    });
    var rnd = seeded(opts.seed);
    for (var k = 0; k < 30; k++) {
      var xv = opts.xMin + rnd() * (opts.xMax - opts.xMin);
      var yv = opts.yMin + rnd() * (opts.yMax - opts.yMin);
      out.push('<circle cx="' + sx(xv).toFixed(1) + '" cy="' + sy(yv).toFixed(1) + '" r="3.2" style="fill:var(--primary);fill-opacity:.5"/>');
    }
    opts.highlights.forEach(function (h) {
      out.push('<circle cx="' + sx(h.x).toFixed(1) + '" cy="' + sy(h.y).toFixed(1) + '" r="4.4" style="fill:var(--warning);fill-opacity:.9"/>');
      out.push('<text x="' + (sx(h.x) + 7).toFixed(1) + '" y="' + (sy(h.y) + 3).toFixed(1) + '" style="fill:var(--fg-2);font-size:10px">' + h.name + '</text>');
    });
    svg.innerHTML = out.join("");
  }

  function drawScatters() {
    drawScatter("scatterRoePb", {
      xMin: 0, xMax: 6, yMin: 0, yMax: 24,
      xTicks: [0, 1, 2, 3, 4, 5, 6], yTicks: [0, 6, 12, 18, 24],
      xLabel: "PB", yLabel: "ROE %", seed: 7,
      highlights: [
        { name: "银行", x: 0.62, y: 10.2 },
        { name: "食品饮料", x: 4.6, y: 21.5 },
        { name: "电力设备", x: 2.3, y: 13.8 },
        { name: "煤炭", x: 1.2, y: 16.6 }
      ]
    });
    drawScatter("scatterPbDiv", {
      xMin: 0, xMax: 100, yMin: 0, yMax: 7,
      xTicks: [0, 20, 40, 60, 80, 100], yTicks: [0, 2, 4, 6],
      xLabel: "PB 分位 %", yLabel: "股息率 %", seed: 19,
      highlights: [
        { name: "中证红利", x: 28, y: 5.42 },
        { name: "上证红利", x: 31, y: 5.86 },
        { name: "银行", x: 22, y: 5.6 },
        { name: "食品饮料", x: 15, y: 3.86 }
      ]
    });
  }

  /* ---------- 组合篮子卡 ---------- */
  var CHART_VARS = ["var(--chart-1)", "var(--chart-2)", "var(--chart-3)", "var(--chart-4)", "var(--chart-5)"];

  var baskets = [
    {
      name: "红利低波 · 我的方案", method: "最小方差", mine: true,
      weights: [["中证红利", 35], ["上证红利", 25], ["十年国债ETF", 30], ["黄金ETF", 10]],
      metrics: [["年化", "6.95%"], ["最大回撤", "−7.90%"], ["夏普", "0.88"], ["近 1 年", "4.60%"], ["今年以来", "2.20%"]],
      actions: ["查看", "编辑", "删除"], seed: 3
    },
    {
      name: "全球多资产风险平价", method: "风险平价", demo: true,
      weights: [["沪深300", 25], ["标普500ETF", 20], ["黄金ETF", 20], ["十年国债ETF", 20], ["中证500", 15]],
      metrics: [["年化", "7.82%"], ["最大回撤", "−9.40%"], ["夏普", "0.96"], ["近 1 年", "5.10%"], ["今年以来", "3.42%"]],
      actions: ["查看", "复制"], seed: 11
    },
    {
      name: "股债 60/40 对照", method: "风险预算", demo: true,
      weights: [["沪深300", 40], ["中证500", 20], ["十年国债ETF", 30], ["黄金ETF", 10]],
      metrics: [["年化", "6.41%"], ["最大回撤", "−11.80%"], ["夏普", "0.71"], ["近 1 年", "4.20%"], ["今年以来", "2.86%"]],
      actions: ["查看", "复制"], seed: 23
    }
  ];

  function donutSvg(weights) {
    var top = weights.slice(0, 5);
    var rest = weights.slice(5).reduce(function (s, w) { return s + w[1]; }, 0);
    if (rest > 0) top.push(["其他", rest]);
    var total = top.reduce(function (s, w) { return s + w[1]; }, 0) || 1;
    var C = 2 * Math.PI * 30;
    var offset = 0;
    var segs = top.map(function (w, idx) {
      var len = w[1] / total * C;
      var color = idx < 5 ? CHART_VARS[idx % CHART_VARS.length] : "var(--fg-3)";
      var mark = '<circle cx="46" cy="46" r="30" fill="none" style="stroke:' + color + ';stroke-width:13;stroke-dasharray:' + len.toFixed(2) + ' ' + (C - len).toFixed(2) + ';stroke-dashoffset:' + (-offset).toFixed(2) + '"/>';
      offset += len;
      return mark;
    }).join("");
    return '<svg viewBox="0 0 92 92" role="img" aria-label="前 5 大权重环形图">' +
      '<circle cx="46" cy="46" r="30" fill="none" style="stroke:var(--bg-subtle);stroke-width:13"/>' + segs + '</svg>' +
      '<div class="dc"><div><b>' + weights.length + '</b><small>项</small></div></div>';
  }

  function sparkSvg(seed, up) {
    var rnd = seeded(seed);
    var pts = [];
    var v = 100;
    for (var i = 0; i < 40; i++) {
      v += (rnd() - 0.42) * 1.9 + (up ? 0.22 : 0.1);
      pts.push(v);
    }
    var min = Math.min.apply(null, pts), max = Math.max.apply(null, pts);
    var W = 300, H = 38, pad = 3;
    var xy = pts.map(function (p, i) {
      var x = pad + i / (pts.length - 1) * (W - pad * 2);
      var y = H - pad - (p - min) / Math.max(0.001, max - min) * (H - pad * 2);
      return x.toFixed(1) + "," + y.toFixed(1);
    }).join(" ");
    var area = pad + "," + (H - pad) + " " + xy + " " + (W - pad) + "," + (H - pad);
    return '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none" aria-hidden="true">' +
      '<polygon points="' + area + '" style="fill:var(--primary);fill-opacity:.08"/>' +
      '<polyline points="' + xy + '" fill="none" style="stroke:var(--primary);stroke-width:1.5;stroke-linejoin:round"/></svg>';
  }

  var basketHost = document.getElementById("basketGrid");
  if (basketHost) {
    basketHost.innerHTML = baskets.map(function (b) {
      var total = b.weights.reduce(function (s, w) { return s + w[1]; }, 0) || 1;
      var weightHtml = b.weights.map(function (w, idx) {
        var color = idx < 5 ? CHART_VARS[idx % CHART_VARS.length] : "var(--fg-3)";
        return '<li><i style="background:' + color + '"></i><span class="wname">' + w[0] + '</span><b>' + w[1] + '%</b></li>';
      }).join("");
      var badges = '<span class="badge">' + b.method + '</span>' +
        (b.mine ? '<span class="badge primary">我的方案</span>' : '') +
        (b.demo ? '<span class="badge weak">示例 · 只读 · 可复制</span>' : '');
      var actions = b.actions.map(function (a, i) {
        return '<button type="button" class="btn sm' + (i === 0 ? " primary" : "") + '">' + a + '</button>';
      }).join("");
      var metrics = b.metrics.map(function (m) {
        return '<div><dt>' + m[0] + '</dt><dd>' + m[1] + '</dd></div>';
      }).join("");
      return '<article class="panel basket">' +
        '<div class="basket-head"><h3>' + b.name + '</h3>' + badges + '<span class="act">' + actions + '</span></div>' +
        '<div class="basket-body"><div class="donut">' + donutSvg(b.weights) + '</div><ul class="weights">' + weightHtml + '</ul></div>' +
        '<div class="navline">' + sparkSvg(b.seed, true) + '</div>' +
        '<dl class="metrics">' + metrics + '</dl>' +
        '</article>';
    }).join("");
  }

  /* ---------- 启动 ---------- */
  function boot() {
    drawBand();
    renderHeat();
    drawScatters();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
