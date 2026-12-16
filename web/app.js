'use strict';
/*
 * Vent Intent web UI. Vue 3 (global build, templates in index.html), no
 * build step besides Tailwind. Settings mirror the JSON of /api/settings:
 * `saved` is what the device has, `draft` is what the forms edit; each card
 * saves its own sections.
 */
const { createApp } = Vue;

/* ------------------------------------------------------------------ API */

async function api(method, url, body, timeout = 8000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  try {
    const res = await fetch(url, {
      method,
      signal: ctrl.signal,
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  } finally {
    clearTimeout(timer);
  }
}

const clone = (o) => JSON.parse(JSON.stringify(o));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

/* ----------------------------------------------------------- Formatting */

const nf0 = new Intl.NumberFormat('de-DE', { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat('de-DE', { minimumFractionDigits: 1, maximumFractionDigits: 1 });

function num(v, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(v)) return '–';
  return (digits ? nf1 : nf0).format(v);
}

function duration(s) {
  if (s == null || s < 0) return '–';
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 172800) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} Tagen`;
}

function clock(s) {
  const m = Math.floor(s / 60);
  return `${m}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
}

const SOURCE_LABEL = { none: 'Keine Quelle', ha: 'Home Assistant', mqtt: 'MQTT', weather: 'Wetterdienst' };
const DIR_LABEL = { in: 'Zuluft', out: 'Abluft' };

const TIMEZONES = [
  { label: 'Mitteleuropa (Berlin, Wien, Zürich)', tz: 'CET-1CEST,M3.5.0,M10.5.0/3' },
  { label: 'Westeuropa (London, Lissabon)', tz: 'GMT0BST,M3.5.0/1,M10.5.0' },
  { label: 'Osteuropa (Helsinki, Athen)', tz: 'EET-2EEST,M3.5.0/3,M10.5.0/4' },
  { label: 'UTC', tz: 'UTC0' },
];

/* ------------------------------------------------------- Spinning fans */
/*
 * v-spin="speed" (0..100): one animation loop turns every fan with a bit
 * of inertia, so fans visibly spin up and coast down.
 */
const spinning = new Set();
const calm = window.matchMedia('(prefers-reduced-motion: reduce)');
let lastFrame = 0;

function frame(t) {
  const dt = Math.min(0.1, (t - lastFrame) / 1000 || 0);
  lastFrame = t;
  for (const el of spinning) {
    const s = el._spin;
    const target = calm.matches ? 0 : s.target;
    s.vel += (target - s.vel) * Math.min(1, dt * 1.2);
    if (Math.abs(s.vel) < 0.5 && target === 0) s.vel = 0;
    if (s.vel) {
      s.angle = (s.angle + s.vel * dt) % 360;
      el.style.transform = `rotate(${s.angle.toFixed(1)}deg)`;
    }
  }
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

/* 1 % turns slowly, 100 % about 1.6 revolutions per second */
const spinVelocity = (speed) => (speed > 0 ? 90 + speed * 4.9 : 0);

const vSpin = {
  mounted(el, binding) {
    el._spin = { angle: 0, vel: 0, target: spinVelocity(binding.value) };
    el.style.transformOrigin = '50% 50%';
    el.style.transformBox = 'fill-box';
    spinning.add(el);
  },
  updated(el, binding) { el._spin.target = spinVelocity(binding.value); },
  unmounted(el) { spinning.delete(el); },
};

const FanIcon = {
  props: { speed: { type: Number, default: 0 }, dim: Boolean },
  directives: { spin: vSpin },
  template: `
    <svg viewBox="0 0 100 100" class="block size-full" aria-hidden="true">
      <circle cx="50" cy="50" r="47" class="fill-ink/70 stroke-line" stroke-width="2.5"/>
      <g v-spin="speed" :class="dim ? 'text-muted/50' : speed > 0 ? 'text-breeze' : 'text-muted'">
        <path v-for="i in 5" :key="i" :transform="'rotate(' + (i * 72) + ' 50 50)'" fill="currentColor"
              d="M50 44 C46 30 50 14 66 9 C76 16 76 32 61 44 C57 46 53 46 50 44 Z" opacity="0.92"/>
        <circle cx="50" cy="50" r="10" fill="currentColor"/>
        <circle cx="50" cy="50" r="4" class="fill-ink"/>
      </g>
    </svg>`,
};

/* -------------------------------------------------------- History chart */
/*
 * Inside vs. outside over the last 24 h on one shared axis, with the fan
 * speed as its own strip below (two scales never share an axis).
 */
const SLOTS = 288;
const METRICS = {
  dp: { label: 'Taupunkt', unit: '°C', a: 'dp_in', b: 'dp_out' },
  t: { label: 'Temperatur', unit: '°C', a: 't_in', b: 't_out' },
  rh: { label: 'Luftfeuchte', unit: '%', a: 'rh_in', b: 'rh_out' },
};

function niceStep(range, target) {
  const raw = range / target;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const n = raw / mag;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * mag;
}

const HistoryChart = {
  props: { history: Object, metric: { type: String, default: 'dp' } },
  data: () => ({ width: 640, hover: null }),
  mounted() {
    this.observer = new ResizeObserver((e) => { this.width = Math.max(260, e[0].contentRect.width); });
    this.observer.observe(this.$el);
  },
  beforeUnmount() { this.observer.disconnect(); },
  computed: {
    m() { return METRICS[this.metric]; },
    g() {
      const h = this.history;
      const W = this.width, L = 34, R = 58, T = 12, PH = 190, GAP = 26, SH = 34, B = 22;
      const pw = W - L - R;
      const n = h ? h.count : 0;
      const off = SLOTS - n;
      const x = (slot) => L + (slot / (SLOTS - 1)) * pw;
      const a = h ? h[this.m.a] : [], b = h ? h[this.m.b] : [];

      const vals = [...a, ...b].filter((v) => v !== null);
      let lo = vals.length ? Math.min(...vals) : 0, hi = vals.length ? Math.max(...vals) : 10;
      if (hi - lo < 4) { const mid = (hi + lo) / 2; lo = mid - 2; hi = mid + 2; }
      const step = niceStep(hi - lo, 4);
      lo = Math.floor(lo / step) * step;
      hi = Math.ceil(hi / step) * step;
      const y = (v) => T + PH - ((v - lo) / (hi - lo)) * PH;

      const line = (arr) => {
        let d = '', pen = false;
        arr.forEach((v, i) => {
          if (v === null) { pen = false; return; }
          d += `${pen ? 'L' : 'M'}${x(off + i).toFixed(1)} ${y(v).toFixed(1)}`;
          pen = true;
        });
        return d;
      };
      const last = (arr) => {
        for (let i = arr.length - 1; i >= 0; i--) if (arr[i] !== null) return { x: x(off + i), y: y(arr[i]) };
        return null;
      };

      const yTicks = [];
      for (let v = lo; v <= hi + 1e-6; v += step) yTicks.push({ v, y: y(v) });

      /* Clock labels every 6 h (every 12 h on narrow screens) */
      const interval = h ? h.interval_s * 1000 : 300000;
      const tEnd = Date.now() - (h ? h.age_s * 1000 : 0);
      const tStart = tEnd - (SLOTS - 1) * interval;
      const every = pw < 420 ? 12 : 6;
      const xTicks = [];
      const d = new Date(tStart);
      d.setMinutes(0, 0, 0);
      for (let t = d.getTime(); t <= tEnd; t += 3600000) {
        const hour = new Date(t).getHours();
        if (t < tStart || hour % every) continue;
        xTicks.push({ x: L + ((t - tStart) / (tEnd - tStart)) * pw, label: `${String(hour).padStart(2, '0')}:00` });
      }

      /* Fan speed strip: stepped area, 0..100 % */
      const sTop = T + PH + GAP, sy = (v) => sTop + SH - (v / 100) * SH;
      let area = '';
      const sp = h ? h.speed : [];
      if (n) {
        const half = (pw / (SLOTS - 1)) / 2;
        area = `M${(x(off) - half).toFixed(1)} ${sy(0)}`;
        sp.forEach((v, i) => {
          const x0 = Math.max(L, x(off + i) - half), x1 = Math.min(L + pw, x(off + i) + half);
          area += `L${x0.toFixed(1)} ${sy(v || 0).toFixed(1)}L${x1.toFixed(1)} ${sy(v || 0).toFixed(1)}`;
        });
        area += `L${(L + pw).toFixed(1)} ${sy(0)}Z`;
      }

      /* Direct labels at the line ends, pushed apart if they would touch */
      const la = last(a), lb = last(b);
      if (la && lb && Math.abs(la.y - lb.y) < 15) {
        const mid = (la.y + lb.y) / 2, up = la.y <= lb.y;
        la.y = mid + (up ? -7.5 : 7.5);
        lb.y = mid + (up ? 7.5 : -7.5);
      }

      return {
        W, H: sTop + SH + B, L, R, T, PH, pw, off, n, x, y, sTop, SH, sy,
        pathA: line(a), pathB: line(b), area, yTicks, xTicks, la, lb, tStart, interval,
      };
    },
    tip() {
      if (this.hover === null || !this.history) return null;
      const h = this.history, g = this.g, i = this.hover;
      const a = h[this.m.a][i], b = h[this.m.b][i];
      const px = g.x(g.off + i);
      const t = new Date(g.tStart + (g.off + i) * g.interval);
      return {
        x: px, a, b, speed: h.speed[i],
        ya: a === null ? null : g.y(a), yb: b === null ? null : g.y(b),
        time: t.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' }),
        diff: a !== null && b !== null ? a - b : null,
        flip: px > g.L + g.pw * 0.6,
      };
    },
  },
  methods: {
    num,
    move(ev) {
      const g = this.g;
      if (!g.n) return;
      const rect = this.$refs.svg.getBoundingClientRect();
      const slot = Math.round(((ev.clientX - rect.left - g.L) / g.pw) * (SLOTS - 1));
      this.hover = Math.max(0, Math.min(g.n - 1, slot - g.off));
    },
  },
  template: `
    <div class="relative min-w-0 select-none overflow-hidden">
      <svg ref="svg" :width="g.W" :height="g.H" class="block touch-pan-y" role="img"
           :aria-label="m.label + ' innen und außen, letzte 24 Stunden'"
           @pointermove="move" @pointerdown="move" @pointerleave="hover = null">
        <g v-for="t in g.yTicks" :key="t.v">
          <line :x1="g.L" :x2="g.L + g.pw" :y1="t.y" :y2="t.y" class="stroke-line/60" stroke-width="1"/>
          <text :x="g.L - 6" :y="t.y + 4" text-anchor="end" class="fill-muted text-[11px] tabular-nums">{{ num(t.v, 0) }}</text>
        </g>
        <text v-for="t in g.xTicks" :key="t.x" :x="t.x" :y="g.H - 5" text-anchor="middle"
              class="fill-muted text-[11px] tabular-nums">{{ t.label }}</text>

        <path :d="g.area" class="fill-breeze/30"/>
        <line :x1="g.L" :x2="g.L + g.pw" :y1="g.sTop + g.SH" :y2="g.sTop + g.SH" class="stroke-line" stroke-width="1"/>
        <text :x="g.L" :y="g.sTop - 6" class="fill-muted text-[11px]">Lüfter (0–100 %)</text>

        <path :d="g.pathB" fill="none" class="stroke-sky" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" stroke-dasharray="5 4"/>
        <path :d="g.pathA" fill="none" class="stroke-amber" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
        <text v-if="g.la" :x="g.L + g.pw + 8" :y="g.la.y + 4" class="fill-text text-[12px] font-semibold">Innen</text>
        <text v-if="g.lb" :x="g.L + g.pw + 8" :y="g.lb.y + 4" class="fill-text text-[12px] font-semibold">Außen</text>

        <g v-if="tip">
          <line :x1="tip.x" :x2="tip.x" :y1="g.T" :y2="g.sTop + g.SH" class="stroke-muted/70" stroke-width="1"/>
          <circle v-if="tip.yb !== null" :cx="tip.x" :cy="tip.yb" r="4.5" class="fill-sky stroke-panel" stroke-width="2"/>
          <circle v-if="tip.ya !== null" :cx="tip.x" :cy="tip.ya" r="4.5" class="fill-amber stroke-panel" stroke-width="2"/>
        </g>
      </svg>

      <div v-if="!g.n" class="absolute inset-x-0 top-16 text-center text-sm text-muted">
        Noch keine Daten – der Verlauf füllt sich alle 5 Minuten.
      </div>

      <div v-if="tip" class="pointer-events-none absolute top-1 z-10 w-44 rounded-xl border border-line bg-ink/95 p-3 text-xs shadow-xl"
           :style="tip.flip ? { right: (g.W - tip.x + 12) + 'px' } : { left: (tip.x + 12) + 'px' }">
        <p class="mb-1.5 font-semibold text-text">{{ tip.time }} Uhr</p>
        <p class="flex items-center gap-2"><span class="h-0.5 w-3 rounded bg-amber"></span><span class="flex-1 text-muted">Innen</span><span class="tabular-nums text-text">{{ num(tip.a) }} {{ m.unit }}</span></p>
        <p class="flex items-center gap-2"><span class="h-0.5 w-3 rounded border-t-2 border-dashed border-sky"></span><span class="flex-1 text-muted">Außen</span><span class="tabular-nums text-text">{{ num(tip.b) }} {{ m.unit }}</span></p>
        <p v-if="metric === 'dp'" class="flex items-center gap-2"><span class="w-3"></span><span class="flex-1 text-muted">Differenz</span><span class="tabular-nums text-text">{{ num(tip.diff) }} K</span></p>
        <p class="mt-1.5 flex items-center gap-2 border-t border-line pt-1.5"><span class="size-2 rounded-sm bg-breeze/60"></span><span class="flex-1 text-muted">Lüfter</span><span class="tabular-nums text-text">{{ num(tip.speed, 0) }} %</span></p>
      </div>
    </div>`,
};

/* ------------------------------------------------------------------ App */

const app = createApp({
  components: { FanIcon, HistoryChart },
  data: () => ({
    tab: 'live',
    status: null,
    saved: null,            // settings as stored on the device
    draft: null,            // settings as edited in the forms
    rev: -1,
    maxCrew: 8,
    offline: false,
    firstFw: null,
    fwChanged: false,
    history: null,
    metric: 'dp',
    metrics: METRICS,
    toasts: [],
    saving: {},
    dragging: false,
    manualLocal: 50,
    // Wi-Fi
    networks: null,
    scanning: false,
    setupDone: false,
    // crew
    found: null,
    discovering: false,
    // weather place search
    placeQuery: '',
    places: null,
    placeBusy: false,
    // fan test
    testSpeed: 50,
    // firmware
    otaFile: null,
    otaProgress: null,
    resetConfirm: '',
    timezones: TIMEZONES,
    sourceLabel: SOURCE_LABEL,
    dirLabel: DIR_LABEL,
  }),

  computed: {
    ready() { return this.status && this.draft; },
    isCaptain() { return this.status?.role === 'captain'; },
    setup() { return this.status && !this.status.net.connected && this.status.net.ap; },
    tabs() {
      const t = [{ id: 'live', label: 'Live' }];
      if (this.isCaptain) {
        t.push({ id: 'crew', label: 'Crew' }, { id: 'control', label: 'Regelung' }, { id: 'sources', label: 'Quellen' });
      }
      t.push({ id: 'system', label: 'System' });
      return t;
    },
    ctl() { return this.status.control; },
    active() { return this.ctl.target > 0; },

    headline() {
      const c = this.ctl;
      if (c.test_left_s > 0) return `Test: ${this.status.fan.speed} %`;
      if (c.reason === 'boost') return `Boost: ${c.target} %`;
      if (c.target > 0) return `Lüftet mit ${c.target} %`;
      if (c.reason === 'off') return 'Ausgeschaltet';
      if (c.reason === 'waiting' || c.reason === 'failsafe') return 'Steht';
      return 'Pausiert';
    },
    /* Numbers stay on one line with their unit */
    reasonText() { return this.reasonRaw.replace(/(\d) (?=[K°%])/g, '$1\u00a0'); },
    reasonRaw() {
      const c = this.ctl, s = this.saved.control, st = this.status;
      const diff = num(c.dp_diff);
      if (c.test_left_s > 0) return 'Probelauf: Der Lüfter an diesem Gerät dreht unabhängig von der Regelung.';
      switch (c.reason) {
        case 'off': return 'Die Lüftung ist ausgeschaltet. Im Modus Auto entscheidet der Taupunkt.';
        case 'manual': return c.target > 0 ? 'Feste Drehzahl, die Messwerte werden ignoriert.' : 'Manuell auf 0 % gestellt.';
        case 'boost': return `Volle Kraft für noch ${clock(c.boost_left_s)} min, danach wieder ${s.mode === 'auto' ? 'Automatik' : s.mode === 'manual' ? 'manuell' : 'aus'}.`;
        case 'vent': return `Die Außenluft ist trockener: ihr Taupunkt liegt ${diff} K unter dem im Raum. Lüften trocknet.`
          + (c.quiet_now && c.target <= s.quiet_max ? ' Ruhezeit: Drehzahl begrenzt.' : '');
        case 'no_data': return 'Es fehlen aktuelle Messwerte. Ohne Daten wird nicht gelüftet.';
        case 'cold_in': return `Der Raum ist mit ${num(st.inside?.t)} °C kälter als die Untergrenze von ${num(s.min_temp_in)} °C.`;
        case 'cold_out': return `Draußen sind es ${num(st.outside?.t)} °C, unter der Frostgrenze von ${num(s.min_temp_out)} °C.`;
        case 'dry': return `Ziel erreicht: ${num(st.inside?.rh, 0)} % Luftfeuchte, gelüftet wird erst ab ${num(s.target_rh, 0)} %.`;
        case 'humid_out': return c.dp_diff < 0
          ? `Die Außenluft ist feuchter (Taupunkt ${num(-c.dp_diff)} K höher). Lüften würde Feuchte hereinholen.`
          : `Die Außenluft ist nur ${diff} K trockener. Gelüftet wird ab ${num(s.dp_on)} K Differenz.`;
        case 'hold': return 'Kurze Pause, damit die Lüfter nicht ständig an- und ausgehen.';
        case 'quiet': return 'Ruhezeit: Die Lüfter bleiben aus.';
        case 'waiting': return 'Noch kein Kommando vom Captain erhalten.';
        case 'failsafe': return `Der Captain meldet sich seit ${duration(c.cmd_age_s)} nicht. Der Lüfter steht zur Sicherheit.`;
        case 'remote': return `Gesteuert von ${c.captain || 'einem Captain'}, letztes Kommando vor ${duration(c.cmd_age_s)}.`;
        default: return '';
      }
    },

    /* Dew point meter: where the difference sits relative to the thresholds */
    meter() {
      const s = this.saved.control, d = this.ctl.dp_diff;
      const lo = -6, hi = Math.max(12, s.dp_full + 2);
      const pos = (v) => `${(Math.max(0, Math.min(1, (v - lo) / (hi - lo))) * 100).toFixed(1)}%`;
      return { marker: d === null ? null : pos(d), on: pos(s.dp_on), zero: pos(0), full: pos(s.dp_full) };
    },

    /* Every fan the captain runs: its own first, then the crew */
    fans() {
      const st = this.status;
      const list = [{
        key: 'local', name: st.name, sub: 'dieses Gerät', dir: st.fan.dir, online: true,
        speed: st.fan.speed, rpm: st.fan.rpm, running: st.fan.running, hasTach: st.fan.has_tach,
        present: st.fan.has_pwm, enabled: true, error: '',
      }];
      for (const m of st.crew || []) {
        list.push({
          key: m.host, name: m.name, sub: m.host, dir: m.dir, online: m.online, speed: m.speed, rpm: m.rpm,
          running: m.running, hasTach: true, present: true, enabled: m.enabled, error: m.error,
          url: `http://${m.ip || m.host}/`,
        });
      }
      return list;
    },
    crewOnline() { return (this.status.crew || []).filter((m) => m.online).length; },
    tzCustom() { return !TIMEZONES.some((t) => t.tz === this.draft.device.tz); },
  },

  methods: {
    num, duration, clock,

    toast(text, type = 'ok') {
      const t = { id: Math.random(), text, type };
      this.toasts.push(t);
      setTimeout(() => { this.toasts = this.toasts.filter((x) => x !== t); }, type === 'error' ? 5000 : 2200);
    },

    /* ---- settings ---- */
    applySettings(data, sections) {
      const first = !this.draft;
      this.rev = data.settings_rev;
      this.maxCrew = data.max_crew;
      const keys = Object.keys(data).filter((k) => typeof data[k] === 'object');
      const old = this.saved;
      this.saved = Object.fromEntries(keys.map((k) => [k, data[k]]));
      if (first) {
        this.draft = clone(this.saved);
        this.manualLocal = this.saved.control.manual_speed;
        return;
      }
      /* Keep unsaved edits; refresh sections that were just saved or untouched */
      for (const k of keys) {
        if (sections?.includes(k) || same(this.draft[k], old[k])) this.draft[k] = clone(this.saved[k]);
      }
      if (!this.dragging) this.manualLocal = this.saved.control.manual_speed;
    },
    dirty(...sections) {
      return sections.some((k) => !same(this.draft[k], this.saved[k]));
    },
    revert(...sections) {
      for (const k of sections) this.draft[k] = clone(this.saved[k]);
    },
    async save(...sections) {
      const patch = Object.fromEntries(sections.map((k) => [k, this.draft[k]]));
      return this.patch(patch, sections, sections[0]);
    },
    async patch(patch, sections = [], busyKey = null, quiet = false) {
      if (busyKey) this.saving[busyKey] = true;
      try {
        const data = await api('PATCH', '/api/settings', patch);
        this.applySettings(data, sections);
        if (this.status) this.status.restart_required = data.restart_required;
        if (!quiet) this.toast('Gespeichert');
        return true;
      } catch (e) {
        this.toast(e.message, 'error');
        return false;
      } finally {
        if (busyKey) this.saving[busyKey] = false;
      }
    },

    /* ---- live controls ---- */
    async setMode(mode) {
      if (this.ctl.boost_left_s > 0) await api('POST', '/api/boost', { on: false }).catch(() => {});
      await this.patch({ control: { mode } }, ['control'], null, true);
      this.poll();
    },
    manualInput() { this.dragging = true; },
    async manualCommit() {
      await this.patch({ control: { manual_speed: +this.manualLocal } }, [], null, true);
      this.dragging = false;
      this.poll();
    },
    async boost(on) {
      try {
        await api('POST', '/api/boost', { on });
        this.poll();
      } catch (e) { this.toast(e.message, 'error'); }
    },
    async test(seconds) {
      try {
        await api('POST', '/api/test', { speed: +this.testSpeed, seconds });
        this.poll();
      } catch (e) { this.toast(e.message, 'error'); }
    },

    /* ---- polling ---- */
    async poll() {
      try {
        const st = await api('GET', '/api/status', undefined, 5000);
        if (this.firstFw === null) this.firstFw = st.fw;
        else if (st.fw !== this.firstFw) this.fwChanged = true;
        this.status = st;
        this.offline = false;
        if (!this.tabs.some((t) => t.id === this.tab)) this.tab = 'live';
        if (st.settings_rev !== this.rev) this.applySettings(await api('GET', '/api/settings'));
      } catch (e) {
        this.offline = true;
      }
    },
    async loadHistory() {
      if (!this.isCaptain || document.hidden) return;
      try { this.history = await api('GET', '/api/history'); } catch (e) { /* next round */ }
    },

    /* ---- Wi-Fi ---- */
    async scan() {
      this.scanning = true;
      try {
        const list = await api('GET', '/api/wifi/scan', undefined, 15000);
        this.networks = list.sort((a, b) => b.rssi - a.rssi);
      } catch (e) {
        this.toast('Suche fehlgeschlagen', 'error');
      } finally {
        this.scanning = false;
      }
    },
    bars(rssi) { return rssi >= -60 ? 3 : rssi >= -75 ? 2 : 1; },
    async finishSetup() {
      if (!(await this.patch({ wifi: this.draft.wifi, device: this.draft.device }, ['wifi', 'device'], 'setup', true))) return;
      this.setupDone = true;
      await api('POST', '/api/restart').catch(() => {});
    },

    /* ---- crew ---- */
    async discover() {
      this.discovering = true;
      try {
        this.found = await api('GET', '/api/discover', undefined, 15000);
      } catch (e) {
        this.toast('Suche fehlgeschlagen', 'error');
      } finally {
        this.discovering = false;
      }
    },
    isMember(host) { return this.draft.crew.some((m) => m.host === host); },
    addMember(d) {
      if (this.draft.crew.length >= this.maxCrew) return this.toast(`Höchstens ${this.maxCrew} Crew-Mitglieder`, 'error');
      this.draft.crew.push({ host: d?.host || '', name: d?.name || '', dir: 'in', trim: 100, enabled: true });
    },
    memberStatus(host) { return (this.status.crew || []).find((m) => m.host === host); },

    /* ---- sources ---- */
    async searchPlace() {
      if (!this.placeQuery.trim()) return;
      this.placeBusy = true;
      try {
        const url = `https://geocoding-api.open-meteo.com/v1/search?count=6&language=de&name=${encodeURIComponent(this.placeQuery)}`;
        const data = await (await fetch(url)).json();
        this.places = data.results || [];
      } catch (e) {
        this.toast('Ortssuche braucht Internet im Browser', 'error');
      } finally {
        this.placeBusy = false;
      }
    },
    pickPlace(p) {
      this.draft.weather = { lat: +p.latitude.toFixed(4), lon: +p.longitude.toFixed(4), place: p.name };
      this.places = null;
      this.placeQuery = '';
    },
    sideHint(side) {
      const src = this.draft[side].source;
      if (src === 'ha') return 'Entity-ID, z. B. sensor.keller_temperatur. Ein Attribut geht mit #: weather.home#temperature';
      if (src === 'mqtt') return 'Topic, auf dem die Zahl als Klartext ankommt, z. B. zigbee2mqtt/keller/temperature';
      return '';
    },

    /* ---- helpers for inputs ---- */
    minToTime(m) { return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`; },
    timeToMin(t) { const [h, m] = t.split(':').map(Number); return h * 60 + m; },

    /* ---- system ---- */
    async restart() {
      try {
        await api('POST', '/api/restart');
        this.toast('Startet neu …');
      } catch (e) { this.toast(e.message, 'error'); }
    },
    async factoryReset() {
      try {
        await api('POST', '/api/factory_reset', { confirm: this.resetConfirm });
        this.resetConfirm = '';
        this.toast('Zurückgesetzt. Das Gerät öffnet wieder sein eigenes WLAN.');
      } catch (e) { this.toast(e.message, 'error'); }
    },
    upload() {
      const file = this.otaFile;
      if (!file) return;
      this.otaProgress = 0;
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/ota');
      xhr.upload.onprogress = (e) => { this.otaProgress = Math.round((e.loaded / e.total) * 100); };
      xhr.onload = () => {
        this.otaProgress = null;
        if (xhr.status === 200) {
          this.otaFile = null;
          this.toast('Firmware geladen, Gerät startet neu …');
        } else {
          let msg = `HTTP ${xhr.status}`;
          try { msg = JSON.parse(xhr.responseText).error || msg; } catch (e) { /* keep */ }
          this.toast(`Update fehlgeschlagen: ${msg}`, 'error');
        }
      };
      xhr.onerror = () => { this.otaProgress = null; this.toast('Verbindung beim Update verloren', 'error'); };
      xhr.send(file);
    },
  },

  watch: {
    /* The tab lives in the URL, so a reload or a bookmark returns to it */
    tab(t) { history.replaceState(null, '', t === 'live' ? location.pathname : `#${t}`); },
  },

  async mounted() {
    const wanted = location.hash.slice(1);
    await this.poll();
    if (this.tabs.some((t) => t.id === wanted)) this.tab = wanted;
    if (this.setup) this.scan();
    this.loadHistory();
    setInterval(() => { if (!document.hidden) this.poll(); }, 2000);
    setInterval(() => this.loadHistory(), 60000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) { this.poll(); this.loadHistory(); } });
  },
});

app.mount('#app');
