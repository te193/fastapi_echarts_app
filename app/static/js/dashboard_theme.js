(function () {
  'use strict';

  var header = document.querySelector('.page-shell h1').closest('header');
  header.appendChild(document.getElementById('dashboardThemeArt').content);
  var stage = header.querySelector('.theme-scene');
  var warmth = stage.querySelector('.theme-warmth');
  var track = stage.querySelector('#dashboardThemeSwitch');
  var glowEl = stage.querySelector('.theme-glow');
  var knob = stage.querySelector('.theme-knob');
  var canvas = stage.querySelector('canvas');
  var ctx = canvas.getContext('2d');
  var neonCore = stage.querySelector('.theme-neonCore');
  var neonHalo = stage.querySelector('.theme-neonHalo');

  /* ---------- colour helpers (3-stop gradients over p: 0 dark, .5 mid, 1 light) ---------- */
  function hx(h) {
    return [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
  }
  function mix3(stops, p) {
    var a, b, t;
    if (p < 0.5) { a = hx(stops[0]); b = hx(stops[1]); t = p * 2; }
    else         { a = hx(stops[1]); b = hx(stops[2]); t = (p - 0.5) * 2; }
    var r = Math.round(a[0] + (b[0] - a[0]) * t);
    var g = Math.round(a[1] + (b[1] - a[1]) * t);
    var bl = Math.round(a[2] + (b[2] - a[2]) * t);
    return 'rgb(' + r + ',' + g + ',' + bl + ')';
  }
  function mix3a(stops, p) { /* stops: [hex, hex, hex], returns rgba() using per-stop alpha array */
    var a, b, t;
    if (p < 0.5) { a = hx(stops[0]); b = hx(stops[1]); t = p * 2; }
    else         { a = hx(stops[1]); b = hx(stops[2]); t = (p - 0.5) * 2; }
    return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
  }
  function rgba(c, a) {
    return 'rgba(' + Math.round(c[0]) + ',' + Math.round(c[1]) + ',' + Math.round(c[2]) + ',' + a + ')';
  }
  function clamp01(v) { return v < 0 ? 0 : v > 1 ? 1 : v; }
  function smooth(a, b, v) {
    var t = clamp01((v - a) / (b - a));
    return t * t * (3 - 2 * t);
  }
  /* deterministic pseudo-random so the dust looks the same every load */
  var seed = 1234567;
  function rnd() {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff;
    return seed / 0x7fffffff;
  }
  /* ---------- pixel artwork on a 24 x 24 grid ---------- */
  var GRID = 24;

  /* Moon from the measured 10x10 lattice of the reference close-up.
     W = white crescent cell, rows 0-9 top to bottom, cols 0-9 left to right.
     Disc centre at lattice (4.5, 4.5), radius ~4.8 cells; the lattice is
     placed on the 24-grid at offset (+6, +8), so the disc spans ~42% of
     the knob width with its centre ~1.5 cells left and ~0.5 cells below
     the canvas centre. Opening faces upper-right; do not flip. */
  var MOON_ROWS = [
    '...W......',
    '..WW......',
    '.WWW......',
    'WWWW......',
    'WWWW......',
    'WWWWW.....',
    'WWWWWWWWWW',
    '.WWWWWWWW.',
    '..WWWWWW..',
    '...WWWW...'
  ];
  var MOON_OX = 6, MOON_OY = 8;

  function buildMoon() {
    var white = [], shade = [];
    var crescent = [];                     /* lattice coords of white cells */
    var isWhite = {};
    var x, y, key;
    for (y = 0; y < 10; y++) {
      for (x = 0; x < 10; x++) {
        if (MOON_ROWS[y].charAt(x) === 'W') {
          crescent.push([x, y]);
          isWhite[x + ',' + y] = true;
        }
      }
    }
    for (var i = 0; i < crescent.length; i++) {
      white.push([crescent[i][0] + MOON_OX, crescent[i][1] + MOON_OY]);
    }
    /* disc interior, non-white, checkerboard parity (col+row even):
       deep-grey cells whose alpha is ~0.9 right against the crescent's
       inner edge and fades to ~0.25 toward the upper right */
    for (y = 0; y < 10; y++) {
      for (x = 0; x < 10; x++) {
        key = x + ',' + y;
        if (isWhite[key] || (x + y) % 2 !== 0) continue;
        /* inside the disc when the cell's nearest point is within
           r~4.8 of the centre (4.5, 4.5) — keeps rim cells like (9, 5) */
        var gx = Math.max(0, Math.abs(x + 0.5 - 4.5) - 0.5);
        var gy = Math.max(0, Math.abs(y + 0.5 - 4.5) - 0.5);
        if (gx * gx + gy * gy > 4.8 * 4.8) continue;
        var dMin = 99;
        for (var j = 0; j < crescent.length; j++) {
          var ddx = x - crescent[j][0], ddy = y - crescent[j][1];
          var dd = Math.sqrt(ddx * ddx + ddy * ddy);
          if (dd < dMin) dMin = dd;
        }
        var a = 0.9 - 0.65 * clamp01((dMin - 1) / 3);
        shade.push({ x: x + MOON_OX, y: y + MOON_OY, a: a });
      }
    }
    /* stars in the same lattice, upper right of the moon:
       cross centred at (9, 1), plus two single points */
    var stars = [
      [9, 0], [8, 1], [9, 1], [10, 1], [9, 2],
      [11, 2], [12, 3]
    ];
    for (var k = 0; k < stars.length; k++) {
      white.push([stars[k][0] + MOON_OX, stars[k][1] + MOON_OY]);
    }
    return { white: white, shade: shade };
  }

  function buildSun() {
    var cells = [];
    var i, j;
    for (i = 8; i <= 15; i++)
      for (j = 7; j <= 15; j++) cells.push([i, j]);           /* solid core, 8 wide x 9 tall */
    /* cardinal rays: 3 tightly packed cells each, one cell gap from the core */
    var up = [5, 4, 3], dn = [17, 18, 19], lf = [6, 5, 4], rt = [17, 18, 19];
    for (i = 0; i < 3; i++) {
      cells.push([11, up[i]], [12, up[i]]);                    /* up    */
      cells.push([11, dn[i]], [12, dn[i]]);                    /* down  */
      cells.push([lf[i], 10], [lf[i], 11]);                    /* left  */
      cells.push([rt[i], 10], [rt[i], 11]);                    /* right */
    }
    /* diagonal rays: 2 tightly packed cells each */
    var diag = [[17, 5], [18, 4], [6, 5], [5, 4], [17, 17], [18, 18], [6, 17], [5, 18]];
    for (i = 0; i < diag.length; i++) cells.push(diag[i]);
    return cells;
  }

  function sortByAngle(list, cx, cy) {
    return list.slice().sort(function (a, b) {
      var aa = Math.atan2(a[1] + 0.5 - cy, a[0] + 0.5 - cx);
      var ab = Math.atan2(b[1] + 0.5 - cy, b[0] + 0.5 - cx);
      if (aa !== ab) return aa - ab;
      var da = (a[0] - cx) * (a[0] - cx) + (a[1] - cy) * (a[1] - cy);
      var db = (b[0] - cx) * (b[0] - cx) + (b[1] - cy) * (b[1] - cy);
      return da - db;
    });
  }

  var moon = buildMoon();
  var sunCells = buildSun();
  var moonSorted = sortByAngle(moon.white, 10.5, 12.5);
  var sunSorted = sortByAngle(sunCells, 12, 12);
  var N = Math.max(moonSorted.length, sunSorted.length);

  var pixels = [];
  for (var i = 0; i < N; i++) {
    var m = moonSorted[i % moonSorted.length];
    var s = sunSorted[i % sunSorted.length];
    pixels.push({
      ax: m[0] + 0.5, ay: m[1] + 0.5,
      bx: s[0] + 0.5, by: s[1] + 0.5,
      /* dust control point: scattered through the middle-right of the knob */
      cx: 12.5 + rnd() * 9.5,
      cy: 5.5 + rnd() * 13,
      sizeVar: 0.55 + rnd() * 0.75,
      phase: rnd() * Math.PI * 2
    });
  }
  var shadePixels = moon.shade.map(function (c) {
    return {
      ax: c.x + 0.5, ay: c.y + 0.5, a: c.a,
      cx: 12.5 + rnd() * 9, cy: 6 + rnd() * 12,
      sizeVar: 0.7 + rnd() * 0.5
    };
  });

  function drawPixels(t) {
    if (!ctx) return;
    var w = canvas.width, h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    var cell = Math.min(w, h) / GRID;
    var ox = (w - cell * GRID) / 2, oy = (h - cell * GRID) / 2;
    var dust = Math.sin(Math.PI * t);                    /* 0 at both ends, 1 mid-way */
    var darkAmt = smooth(0.52, 0.96, t);                 /* white -> deep grey near the sun */
    var pr = Math.round(246 + (66 - 246) * darkAmt);
    var pg = Math.round(248 + (68 - 248) * darkAmt);
    var pb = Math.round(252 + (76 - 252) * darkAmt);
    ctx.fillStyle = 'rgb(' + pr + ',' + pg + ',' + pb + ')';
    var u = 1 - t;
    for (var i = 0; i < pixels.length; i++) {
      var px = pixels[i];
      var gx = u * u * px.ax + 2 * u * t * px.cx + t * t * px.bx;
      var gy = u * u * px.ay + 2 * u * t * px.cy + t * t * px.by;
      var sc = px.sizeVar + (1 - px.sizeVar) * (1 - dust);
      var sz = cell * 0.84 * sc;
      ctx.fillRect(ox + gx * cell - sz / 2, oy + gy * cell - sz / 2, sz, sz);
    }
    /* checkerboard shadow: only exists near the moon state */
    var shadeAlpha = 1 - smooth(0.04, 0.42, t);
    if (shadeAlpha > 0.01) {
      for (var j = 0; j < shadePixels.length; j++) {
        var sp = shadePixels[j];
        var sx = sp.ax + (sp.cx - sp.ax) * t * 0.7;
        var sy = sp.ay + (sp.cy - sp.ay) * t * 0.7;
        var ssz = cell * 0.84 * sp.sizeVar;
        ctx.fillStyle = 'rgba(30,34,52,' + (sp.a * shadeAlpha).toFixed(3) + ')';
        ctx.fillRect(ox + sx * cell - ssz / 2, oy + sy * cell - ssz / 2, ssz, ssz);
      }
    }
  }

  /* ---------- layout ---------- */
  var knobSize = 0, travelX = 0, padX = 0;
  function layout() {
    var tw = track.clientWidth, th = track.clientHeight;
    padX = Math.max(4, th * 0.025);          /* knob ~95% of track height */
    knobSize = th - padX * 2;
    travelX = tw - knobSize - padX * 2;
    knob.style.width = knobSize + 'px';
    knob.style.height = knobSize + 'px';
    knob.style.left = '0px';
    knob.style.top = padX + 'px';
    // Rasterize for the displayed knob, with 2 pixels per lattice cell as
    // the minimum. The surrounding scene keeps the original design units.
    var scale = parseFloat(getComputedStyle(stage.parentElement).getPropertyValue('--switch-scale'));
    var dpr = Math.min(window.devicePixelRatio || 1, 2.5) * scale;
    canvas.width = Math.max(GRID * 2, Math.round(knobSize * dpr));
    canvas.height = Math.max(GRID * 2, Math.round(knobSize * dpr));
    var gs = knobSize * 4.6;                 /* big soft halo spilling far past the track */
    glowEl.style.width = gs + 'px';
    glowEl.style.height = gs + 'px';
    glowEl.style.top = (th / 2 - gs / 2) + 'px';
    glowEl.style.left = (-gs / 2) + 'px';    /* render() translateX = halo centre x */
  }

  /* ---------- per-frame rendering from progress p (0 = dark, 1 = light) ---------- */
  function render(p) {
    warmth.style.opacity = smooth(0.55, 1, p).toFixed(3);

    /* track */
    track.style.background = rgba(mix3a(['#23264a', '#7d7d7f', '#dcecf1'], p), 0.32);
    var shC = mix3a(['#000000', '#3a3a3c', '#8f887a'], p);
    var shA = 0.55 - 0.3 * p;
    track.style.boxShadow =
      'inset 0 1px 1px rgba(255,255,255,' + (0.16 + 0.1 * p).toFixed(3) + '),' +
      'inset 0 -10px 22px rgba(0,0,0,' + (0.28 - 0.2 * p).toFixed(3) + '),' +
      '0 22px 44px ' + rgba(shC, shA) + ',' +
      '0 4px 12px ' + rgba(shC, shA * 0.7);

    /* frosted glass lit from the neon side, smooth diffuse falloff toward
       the lower right; measured dark tones: left edge #8691c1, top #7983ae,
       centre #58659b, right #3e4876, bottom #2c3269 (warm equivalents in
       the light). No flat fill, no diagonal sheen; a fine highlight line
       along the top edge comes from the box-shadow below. */
    var kL = mix3a(['#8691c1', '#c9ccd4', '#ffffff'], p);
    var kT = mix3a(['#7983ae', '#c4c7d2', '#fdf3e0'], p);
    var kM = mix3a(['#58659b', '#a9adc0', '#f3ead6'], p);
    var kR = mix3a(['#3e4876', '#8d90a2', '#e0c9a0'], p);
    var kB = mix3a(['#2c3269', '#7e7c96', '#cfa96f'], p);
    var botGlow = mix3a(['#8fa8ff', '#ffc7e3', '#ffc98a'], p);
    knob.style.background =
      'radial-gradient(ellipse 90% 55% at 16% 112%, ' + rgba(botGlow, 0.42) + ' 0%, rgba(0,0,0,0) 60%),' +
      'radial-gradient(ellipse 125% 100% at 10% 42%, ' + rgba(kL, 0.55) + ' 0%, rgba(0,0,0,0) 66%),' +
      'linear-gradient(180deg, ' + rgba(kT, 0.38) + ' 0%, rgba(0,0,0,0) 30%, rgba(0,0,0,0) 68%, ' + rgba(kB, 0.5) + ' 100%),' +
      'linear-gradient(100deg, ' + rgba(kL, 0.55) + ' 0%, ' + rgba(kM, 0.45) + ' 48%, ' + rgba(kR, 0.6) + ' 100%)';
    knob.style.boxShadow =
      'inset 0 1px 1px rgba(255,255,255,' + (0.34 + 0.14 * p).toFixed(3) + '),' +
      'inset 0 -16px 26px ' + rgba(botGlow, 0.3) + ',' +
      'inset 14px 0 26px rgba(255,255,255,' + (0.14 + 0.08 * p).toFixed(3) + '),' +
      'inset -14px 0 28px rgba(8,10,24,' + (0.22 - 0.08 * p).toFixed(3) + '),' +
      '0 10px 26px rgba(0,0,0,' + (0.38 - 0.2 * p).toFixed(3) + ')';
    knob.style.border = '1px solid rgba(255,255,255,' + (0.14 + 0.22 * p).toFixed(3) + ')';

    /* leaking light: two-layer halo, strongly biased toward the neon side
       (lower-left in the dark, upper-right in the light). A bright tight
       ring hugs the neon (#b9c5e2 in the dark), then a wide wash softens
       out into the background, spilling far on the lit side. */
    var gcB = mix3a(['#b9c5e2', '#ffd9ec', '#ffcf99'], p);
    var gc = mix3a(['#454fb4', '#e58fc0', '#ff9a3c'], p);
    var gA = 0.6 + 0.22 * Math.sin(Math.PI * p);
    glowEl.style.background =
      'radial-gradient(circle, ' + rgba(gcB, (gA * 0.95).toFixed(3)) + ' 0%, ' + rgba(gcB, (gA * 0.45).toFixed(3)) + ' 30%, rgba(0,0,0,0) 56%),' +
      'radial-gradient(circle, ' + rgba(gc, (gA * 0.8).toFixed(3)) + ' 0%, ' + rgba(gc, (gA * 0.38).toFixed(3)) + ' 44%, rgba(0,0,0,0) 78%)';
    var knobCx = padX + travelX * p + knobSize / 2;
    var offX = (2 * p - 1) * knobSize * 0.20;
    var offY = (1 - 2 * p) * knobSize * 0.15;
    glowEl.style.transform = 'translate(' + (knobCx + offX).toFixed(1) + 'px,' + offY.toFixed(1) + 'px)';

    neonCore.setAttribute('stroke', mix3(['#eaf2ff', '#fff0f6', '#fff3d0'], p));
    neonCore.setAttribute('stroke-width', '3');
    neonCore.setAttribute('stroke-dasharray', '40 60');
    neonHalo.setAttribute('stroke', mix3(['#aebfe8', '#ff9ad5', '#ff9a3c'], p));
    neonHalo.setAttribute('stroke-width', '10.5');
    neonHalo.setAttribute('stroke-dasharray', '40 60');
    neonHalo.style.opacity = '0.6';

    drawPixels(p);
  }

  function moveRim(p, now) {
    var wander = Math.sin((now || 0) * 0.0002) * 6;
    var bandC = 62.5 - 50 * p + wander * (1 - Math.abs(2 * p - 1) * 0.4);
    var BAND = 40;
    var dashOff = (BAND / 2 - bandC).toFixed(2);
    neonCore.setAttribute('stroke-dashoffset', dashOff);
    neonHalo.setAttribute('stroke-dashoffset', dashOff);
  }

  var root = document.documentElement;
  var storageKey = 'dashboard.theme';
  var p = root.dataset.theme === 'dark' ? 0 : 1;
  var target = p;
  var DURATION = 2000;
  // A sine-like curve spreads the change across the whole gesture. The
  // compositor runs both effects even while dashboard scripts are busy.
  var timing = { duration: DURATION, easing: 'cubic-bezier(.37, 0, .63, 1)', fill: 'both' };
  var palette = document.querySelector('.dashboard-theme-palette');
  var paletteMotion = null;
  var knobMotion = null;

  function createMotion() {
    var currentTime = paletteMotion ? paletteMotion.currentTime : target * DURATION;
    var running = paletteMotion && paletteMotion.playState === 'running';
    var rate = target ? 1 : -1;
    if (paletteMotion) {
      paletteMotion.cancel();
      knobMotion.cancel();
    }
    paletteMotion = palette.animate([{ opacity: 1 }, { opacity: 0 }], timing);
    knobMotion = knob.animate([
      { transform: 'translateX(' + padX + 'px)' },
      { transform: 'translateX(' + (padX + travelX) + 'px)' }
    ], timing);
    [paletteMotion, knobMotion].forEach(function (motion) {
      motion.pause();
      motion.currentTime = currentTime;
      motion.playbackRate = rate;
      if (running) motion.play();
    });
  }

  // Keep the already-dark masthead or the standalone switch in its native
  // colors. The rest of the viewport blends independently underneath it.
  var artwork = header.matches('.hero, .ap-hero, .sales-role-topbar') ? header : stage.parentElement;
  function positionPalette() {
    var box = artwork.getBoundingClientRect();
    var radius = Math.min(parseFloat(getComputedStyle(artwork).borderTopLeftRadius) || 0, box.height / 2, box.width / 2);
    var { left, right, top, bottom } = box;
    var corner = `a ${radius} ${radius} 0 0 1`;
    var hole = `M ${left + radius} ${top}
      H ${right - radius} ${corner} ${radius} ${radius}
      V ${bottom - radius} ${corner} ${-radius} ${radius}
      H ${left + radius} ${corner} ${-radius} ${-radius}
      V ${top + radius} ${corner} ${radius} ${-radius} Z`;
    var outline = `M 0 0 H ${window.innerWidth} V ${window.innerHeight} H 0 Z`;
    palette.style.clipPath = `path(evenodd, "${outline} ${hole.replace(/\s+/g, ' ')}")`;
  }
  window.addEventListener('scroll', positionPalette, { passive: true });
  new ResizeObserver(positionPalette).observe(artwork);

  function applyTheme(dark, animate) {
    target = dark ? 0 : 1;
    root.dataset.theme = dark ? 'dark' : 'light';
    track.setAttribute('aria-checked', String(dark));
    track.title = dark ? '切换到亮色模式' : '切换到深色模式';
    [paletteMotion, knobMotion].forEach(function (motion) {
      if (animate) {
        // Reverse the existing timeline at its current position, so rapid
        // clicks do not restart a slow acceleration or jump to an endpoint.
        motion.updatePlaybackRate(target ? 1 : -1);
        motion.play();
      } else {
        motion.pause();
        motion.currentTime = target * DURATION;
      }
    });
    p = paletteMotion.effect.getComputedTiming().progress;
    render(p);
    moveRim(p, performance.now());
  }

  function tick(now) {
    var progress = paletteMotion.effect.getComputedTiming().progress;
    if (progress !== p) {
      p = progress;
      render(p);
    }
    moveRim(p, now);
    requestAnimationFrame(tick);
  }

  track.addEventListener('click', function () {
    applyTheme(target === 1, true);
    try {
      localStorage.setItem(storageKey, target ? 'light' : 'dark');
    } catch { /* Manual switching still works when storage is unavailable. */ }
  });
  window.addEventListener('storage', function (event) {
    if (event.key === storageKey || event.key === null) applyTheme(event.newValue === 'dark', false);
  });
  window.addEventListener('resize', function () {
    layout();
    createMotion();
    render(p);
    positionPalette();
  });
  layout();
  createMotion();
  positionPalette();
  applyTheme(p === 0, false);
  requestAnimationFrame(tick);
})();
