// BoardBlocks / lceda-pro (professional) schematic generator.
// Everything below is driven by design.components / design.nets. There is no
// fixed ref list, no fixed part number and no fixed coordinate table.
//
// The MCU is never auto-substituted: an exact MPN (or an exact LCSC id the user
// confirmed) is required, otherwise the build returns a structured
// `pendingMcu` payload with candidates and a selection contract.
const projectPath = __PROJECT__;
const design = __DESIGN__;
const meta = __META__;
const BOM = design.components || [];
const NETS = design.nets || [];
const DRY = !!meta.dry;

const PAGE_W = 1170;
const PAGE_H = 825;
const MARGIN = 40;
const TITLE_RESERVE = 190;
const AREA_L = MARGIN;
const AREA_T = MARGIN;
const AREA_R = PAGE_W - MARGIN;
const AREA_B = PAGE_H - TITLE_RESERVE;
const BLOCK_GAP = 30;
const GRID = 10;
const EPS = 0.6;
const ESCAPE = 10;

// Text sizes are in schematic units (100 = 1 inch).  The EDA's default net
// label is 8 units; block titles used to be 18 which made them overflow their
// frame.  A title now renders at 11 units with a measured bbox, and the frame
// reserves the band above the component content for it.
const LABEL_FONT = 8;
const LABEL_PITCH = 18;
const LABEL_GAP = 30;      // pin escape to the label lane
const LABEL_MARGIN = 10;   // page margin for labels
const TITLE_FONT = 11;
const TITLE_FONT_MIN = 10;
const TITLE_FONT_MAX = 12;
const TITLE_PAD_X = 10;
const TITLE_PAD_TOP = 6;
const TITLE_PAD_BOTTOM = 6;
const TITLE_BAND = TITLE_FONT + TITLE_PAD_TOP + TITLE_PAD_BOTTOM; // in-frame title reserve
const BLOCK_PAD_X = 14;
const BLOCK_PAD_Y = 10;
const TITLE_MIN_PAD = 2;   // title bbox must keep this gap from the frame border

const log = [];
function note(msg) { log.push(String(msg)); }
let timerSeq = 0;
function sleep(ms) {
  const id = 'bb' + (timerSeq++) + '-' + Date.now();
  return new Promise((resolve) => eda.sys_Timer.setTimeoutTimer(id, ms, resolve));
}
function safeName(text, fallback) {
  // Keep Unicode (the title block is Chinese) but strip characters that cannot
  // be used in the on-disk schematic directory.
  const s = String(text == null ? '' : text)
    .replace(/[\\/:*?"<>|\u0000-\u001f]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  return (s || String(fallback || 'BoardBlocks')).slice(0, 80);
}

function low(v) { return String(v == null ? '' : v).toLowerCase(); }
function norm(v) { return low(v).replace(/\u03bc/g, 'u').replace(/[^a-z0-9.]+/g, ''); }
function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
function uniq(arr) { const out = []; for (const v of arr) { const s = String(v == null ? '' : v).trim(); if (s && !out.includes(s)) out.push(s); } return out; }
function r1(v) { return Math.round(v * 10) / 10; }
function safeAscii(text, fallback) {
  const s = String(text == null ? '' : text).replace(/[^\x20-\x7E]+/g, ' ').replace(/\s+/g, ' ').trim();
  return s || String(fallback || 'BoardBlocks');
}

// ---------------------------------------------------------------------------
// 1. Classification (category / value / package only, never a ref table)
// ---------------------------------------------------------------------------
function kindOf(c) {
  const cat = low(c.category);
  const text = cat + ' ' + low(c.mpn || c.value) + ' ' + low(c.package);
  const has = (...ks) => ks.some((k) => text.includes(k));
  if (has('mcu', '\u4e3b\u63a7', '\u5355\u7247\u673a', '\u5fae\u63a7\u5236\u5668', 'microcontroller', 'processor')) return 'mcu';
  if (has('rtc', '\u5b9e\u65f6\u65f6\u949f', '\u65f6\u949f\u82af\u7247', 'clock chip')) return 'rtc';
  if (has('\u663e\u793a', 'lcd', 'oled', '\u5c4f\u5e55', '\u6570\u7801\u7ba1')) return 'display';
  // \u201c\u6676\u4f53\u7ba1\u201d contains \u201c\u6676\u4f53\u201d, so transistors must be classified first.
  if (has('\u6676\u4f53\u7ba1', '\u4e09\u6781\u7ba1', 'mos', 'transistor', 'bjt', 'igbt')) return 'transistor';
  if (has('\u6676\u632f', '\u6676\u4f53', 'crystal', '\u632f\u8361\u5668', 'resonator')) return 'crystal';
  if (has('\u6392\u963b', '\u7535\u963b\u6392', 'resistor network', 'res-array', '\u7535\u963b\u7f51\u7edc')) return 'resistor_network';
  if (has('\u7535\u4f4d\u5668', 'potentiometer', '\u53ef\u8c03\u7535\u963b', 'trimmer')) return 'potentiometer';
  if (has('\u7535\u5bb9', 'capacitor', 'mlcc', '\u7535\u89e3')) return 'capacitor';
  if (has('\u7535\u963b', 'resistor')) return 'resistor';
  if (has('led', '\u53d1\u5149', '\u6307\u793a\u706f')) return 'led';
  if (has('tvs', 'esd', '\u9759\u7535', '\u6d6a\u6d8c')) return 'tvs';
  if (has('\u4e8c\u6781\u7ba1', 'diode', '\u6574\u6d41')) return 'diode';
  if (has('\u4fdd\u9669', 'fuse', 'ptc', '\u81ea\u6062\u590d')) return 'fuse';
  const switchWord = has('\u6309\u952e', '\u8f7b\u89e6', '\u62e8\u7801', 'button', 'tact') || (has('\u5f00\u5173') && !has('\u4e8c\u6781\u7ba1', '\u4e09\u6781\u7ba1', '\u7535\u6e90', '\u7a33\u538b', '\u8f6c\u6362'));
  if (switchWord) return 'switch';
  if (has('\u6d4b\u8bd5\u70b9', '\u6d4b\u8bd5\u73af', 'test point', 'testpoint', '\u710a\u76d8', 'test-point', 'test_th', 'test-th', 'testring', 'test-ring')) return 'testpoint';
  if (has('\u7535\u6c60', 'battery', 'cr2032', '\u94ae\u6263')) return 'battery';
  if (has('usb-uart', 'usb uart', 'uart bridge', 'ch340', 'ch341', 'cp210', 'ft232', 'ft231')) return 'interface';
  if (has('\u8fde\u63a5\u5668', 'connector', '\u6392\u9488', 'header', 'usb', '\u7aef\u5b50', '\u63d2\u5ea7', '\u5ea7\u5b50')) return 'connector';
  if (has('\u8702\u9e23', 'buzzer', '\u626c\u58f0', '\u5587\u53ed')) return 'buzzer';
  if (has('\u7a33\u538b', 'ldo', 'dc-dc', 'dcdc', '\u7535\u6e90\u82af\u7247', 'regulator', '\u7535\u6e90\u7ba1\u7406')) return 'regulator';
  if (has('\u4f20\u611f\u5668', 'sensor')) return 'sensor';
  return 'other';
}

function baseBlock(kind) {
  switch (kind) {
    case 'mcu': return 'MCU';
    case 'crystal': return 'MCU';
    case 'rtc': return 'RTC';
    case 'display': return 'DISPLAY';
    case 'switch': case 'sensor': return 'INPUT';
    case 'led': case 'buzzer': case 'transistor': case 'diode': return 'OUTPUT';
    case 'tvs': case 'fuse': case 'regulator': return 'POWER';
    case 'connector': return 'INTERFACE';
    case 'interface': return 'INTERFACE';
    case 'battery': return 'INTERFACE';
    case 'testpoint': return 'TEST';
    default: return 'PASSIVE';
  }
}

const BLOCK_ORDER = ['MCU', 'RTC', 'DISPLAY', 'INPUT', 'OUTPUT', 'POWER', 'INTERFACE', 'TEST', 'MISC', 'PASSIVE'];
const BLOCK_TITLES = {
  MCU: 'MCU / CLOCK / RESET', RTC: 'RTC / CLOCK', DISPLAY: 'DISPLAY', INPUT: 'INPUT',
  OUTPUT: 'OUTPUT', POWER: 'POWER', INTERFACE: 'INTERFACE / DEBUG', TEST: 'TEST POINTS',
  MISC: 'MISC', PASSIVE: 'PASSIVES',
};

// ---------------------------------------------------------------------------
// 2. Net semantics (power / ground / domain keywords)
// ---------------------------------------------------------------------------
function isGroundNet(name) {
  return /(^|[_\-\s])(gnd|agnd|dgnd|pgnd|vss|vee|earth|0v)([_\-\s]|$)/i.test(' ' + low(name) + ' ') || /^(gnd|agnd|dgnd|vss)$/i.test(low(name));
}
function isPowerNet(name) {
  const n = low(name).trim();
  if (!n || isGroundNet(n)) return false;
  return /^(vcc|vdd|vbus|vin|vbat|v\+|v\-|5v|3v3|3\.3v|1v8|1\.8v|12v|24v|9v|avdd|dvdd|vref|vpp)$/i.test(n)
    || /(^|[_\-\s])(vcc|vdd|vbus|5v|3v3|3\.3v|1v8|12v|avdd|dvdd)([_\-\s]|$)/i.test(' ' + n + ' ');
}
function netDomain(name) {
  const n = low(name);
  if (isGroundNet(n)) return 'GND';
  if (isPowerNet(n)) return 'POWER';
  if (/(xtal|osc|clk|crystal)/.test(n)) return 'MCU';
  if (/(rst|reset|nrst)/.test(n)) return 'MCU';
  if (/(lcd|seg|display|oled)/.test(n)) return 'DISPLAY';
  if (/(rtc|sclk|sda|i2c|scl)/.test(n)) return 'RTC';
  if (/(key|btn|button|sw\d)/.test(n)) return 'INPUT';
  if (/(led|buzz|beep|speaker)/.test(n)) return 'OUTPUT';
  if (/(usb|vbus|fuse|tvs|protect)/.test(n)) return 'POWER';
  return '';
}

// ---------------------------------------------------------------------------
// 3. Value / package parsing
// ---------------------------------------------------------------------------
function parseValue(kind, text) {
  const t = low(text).replace(/\u03bc/g, 'u').replace(/\u03a9/g, 'ohm');
  if (kind === 'capacitor') {
    const m = t.match(/容值\s*[:：]?\s*([\d.]+)\s*(uf|nf|pf)/i) || t.match(/([\d.]+)\s*(uf|nf|pf)/i);
    if (m) { const u = { uf: 1e6, nf: 1e3, pf: 1 }[m[2].toLowerCase()]; return { v: parseFloat(m[1]) * u, unit: 'pF' }; }
  }
  if (kind === 'resistor' || kind === 'resistor_network' || kind === 'potentiometer') {
    const m = t.match(/阻值\s*[:：]?\s*([\d.]+)\s*(k|m|ohm|r)?/i) || t.match(/([\d.]+)\s*(k|ohm|r)(?![a-z])/i);
    if (m) { const mult = m[2] === 'k' ? 1e3 : m[2] === 'm' ? 1e6 : 1; return { v: parseFloat(m[1]) * mult, unit: 'ohm' }; }
  }
  if (kind === 'crystal') {
    const m = t.match(/(?:频率|主频|frequency)\s*[:：]?\s*([\d.]+)\s*(mhz|khz|hz)/i) || t.match(/([\d.]+)\s*(mhz|khz|hz)/i);
    if (m) { const mult = m[2] === 'mhz' ? 1e6 : m[2] === 'khz' ? 1e3 : 1; return { v: parseFloat(m[1]) * mult, unit: 'Hz' }; }
  }
  if (kind === 'fuse') {
    const m = t.match(/(?:保持电流|额定电流|current)\s*[:：]?\s*([\d.]+)\s*(a|ma)/i) || t.match(/([\d.]+)\s*(a|ma)(?![a-z])/i);
    if (m) { const mult = m[2] === 'a' ? 1000 : 1; return { v: parseFloat(m[1]) * mult, unit: 'mA' }; }
  }
  return null;
}
function sameValue(a, b) {
  if (!a || !b || a.unit !== b.unit) return 0;
  if (Math.abs(a.v - b.v) < 1e-6) return 45;
  const ratio = a.v > b.v ? a.v / b.v : b.v / a.v;
  if (ratio < 1.02) return 30;
  return -20;
}

function packageProfile(...texts) {
  const t = low(texts.join(' ')).replace(/\u00d7/g, 'x');
  const p = { text: t };
  const size = t.match(/(0201|0402|0603|0805|1206|1210|2010|2512)/);
  if (size) p.size = size[1];
  const dip = t.match(/(?:p?dip|dil)[-_ ]?(\d{1,3})/);
  if (dip) p.dip = parseInt(dip[1], 10);
  const pins = t.match(/(\d{1,3})\s*-?\s*p(?:in)?(?![a-z])/);
  if (pins) p.pins = parseInt(pins[1], 10);
  const hdr = t.match(/(\d{1,2})\s*[x*]\s*(\d{1,2})\s*p?/);
  if (hdr) p.hdr = hdr[1] + 'x' + hdr[2];
  if (/usb-?c|type-?c/.test(t)) p.usbc = true;
  if (/2\.54/.test(t)) p.pitch254 = true;
  if (/hc-?49|dt-?38|osc-th|49s|圆柱|cylinder/.test(t)) p.crystalTH = true;
  const cd = t.match(/(?:osc-th_)?bd\s*(\d+(?:\.\d+)?)/) || t.match(/(\d+)\s*x\s*(\d+)\s*mm/);
  if (cd) p.crystalD = parseFloat(cd[1]);
  if (/hc-?49us/.test(t)) p.hc49 = 'us';
  else if (/hc-?49s|49s/.test(t)) p.hc49 = 's';
  if (/module|lcm/.test(t)) p.module = true;
  if (/3mm|bd3(?:\.0)?|led[_-]?th-3/.test(t)) p.led3 = true;
  if (/3296/.test(t)) p.trimmer = true;
  if (/(^|[^a-z])(d5|bd5)([^0-9]|$)|径向|radial/.test(t)) p.radial5 = true;
  if (/sot-?23/.test(t)) p.sot23 = true;
  if (/do-?35/.test(t)) p.do35 = true;
  if (/sod-?123/.test(t)) p.sod123 = true;
  if (/(^|[^a-z])sma([^a-z]|$)/.test(t)) p.sma = true;
  if (/sod-?323/.test(t)) p.sod323 = true;
  if (/to-?92/.test(t)) p.to92 = true;
  if (/tht|th_|-th|直插|插件|dip/.test(t)) p.tht = true;
  if (/smd|贴片/.test(t)) p.smd = true;
  return p;
}
function packageScore(c, row) {
  const cp = packageProfile(c.package || '', c.mpn || '');
  const rp = packageProfile(row.footprintName || '', row.name || '', row.description || '', row.symbolName || '');
  let s = 0;
  let hardFail = false;
  if (cp.size && rp.size) { if (cp.size === rp.size) s += 32; else { s -= 22; hardFail = cp.size !== rp.size && (c.kind === 'capacitor' || c.kind === 'resistor'); } }
  if (cp.dip) {
    if (rp.dip) s += cp.dip === rp.dip ? 38 : 12;
    else { s -= 18; hardFail = true; }
  }
  if (cp.pins && rp.pins) { if (cp.pins === rp.pins) s += 24; else s -= 18; }
  if (cp.hdr && rp.hdr) { if (cp.hdr === rp.hdr) s += 32; else s -= 26; }
  if (cp.usbc) { if (rp.usbc) s += 35; else { s -= 20; hardFail = true; } }
  if (cp.pitch254 && rp.pitch254) s += 12;
  if (cp.crystalTH && rp.crystalTH) s += 26;
  if (cp.crystalD && rp.crystalD) { if (Math.abs(cp.crystalD - rp.crystalD) < 0.6) s += 20; else s -= 14; }
  if (cp.hc49 && rp.hc49) { if (cp.hc49 === rp.hc49) s += 8; else s -= 6; }
  if (cp.module && rp.module) s += 26;
  if (cp.led3 && rp.led3) s += 30;
  if (cp.trimmer && rp.trimmer) s += 32;
  if (cp.radial5 && rp.radial5) s += 28;
  if (cp.radial5 && !cp.smd && rp.smd && !rp.tht) s -= 16;
  if (cp.sot23 && rp.sot23) s += 24;
  if (cp.sot23 && !rp.sot23) s -= 30;
  if (cp.do35 && rp.do35) s += 24;
  if (cp.do35 && !rp.do35) s -= 30;
  if (cp.sod123 && rp.sod123) s += 24;
  if (cp.sod123 && !rp.sod123) s -= 35;
  if (cp.sma && rp.sma) s += 24;
  if (cp.sma && !rp.sma) s -= 30;
  if (cp.sod323 && rp.sod323) s += 20;
  if (cp.to92 && rp.to92) s += 16;
  if (cp.tht && rp.tht) s += 6;
  if (cp.tht && !rp.tht && rp.smd) s -= 30;
  if (cp.smd && rp.tht && !rp.smd) s -= 18;
  return { score: s, hardFail };
}

function pinCountFromText(text) {
  const t = low(text).replace(/\u00d7/g, 'x');
  let m = t.match(/(?:p?dip|dil|soic|sop|ssop|tssop|qfp|lqfp|qfn)[-_ ]?(\d{1,3})/);
  if (m) return parseInt(m[1], 10);
  m = t.match(/(\d{1,3})\s*-?\s*(?:pin|p)(?![a-z0-9])/);
  if (m) return parseInt(m[1], 10);
  return 0;
}

// ---------------------------------------------------------------------------
// 4. Library search and match scoring
// ---------------------------------------------------------------------------
const searchCache = new Map();
async function searchDevices(query, sysUuid, pages = 1, pageSize = 10) {
  const key = String(query || '').trim() + '|' + pages + '|' + pageSize;
  if (!key) return [];
  if (searchCache.has(key)) return searchCache.get(key);
  const out = [];
  const seen = new Set();
  for (let page = 1; page <= pages; page++) {
    let rows = [];
    try { rows = await eda.lib_Device.search(String(query || '').trim(), sysUuid, undefined, undefined, pageSize, page); }
    catch (e) { note('search failed: ' + query + ' page=' + page + ' :: ' + e); rows = []; }
    if (!Array.isArray(rows) || !rows.length) break;
    for (const row of rows) {
      const k = String(row.uuid || row.name) + '|' + String(row.supplierId || '');
      if (seen.has(k)) continue;
      seen.add(k);
      out.push(row);
    }
  }
  searchCache.set(key, out);
  return out;
}
async function propertySearch(name, sysUuid) {
  const key = 'prop:' + name;
  if (searchCache.has(key)) return searchCache.get(key);
  let rows = [];
  try { rows = await eda.lib_Device.searchByProperties({ name: String(name) }, sysUuid, undefined, undefined, 6, 1); }
  catch (e) { rows = []; }
  if (!Array.isArray(rows)) rows = [];
  searchCache.set(key, rows);
  return rows;
}
async function lcscSearch(lcsc, sysUuid) {
  const key = 'lcsc:' + String(lcsc || '').toUpperCase();
  if (!lcsc) return [];
  if (searchCache.has(key)) return searchCache.get(key);
  let rows = [];
  try { rows = await eda.lib_Device.getByLcscIds(String(lcsc).toUpperCase(), sysUuid, true); }
  catch (e) { note('lcsc lookup failed: ' + lcsc + ' :: ' + e); rows = []; }
  if (!Array.isArray(rows)) rows = [];
  searchCache.set(key, rows);
  return rows;
}

function supplierIdOf(row) {
  return String((row && (row.supplierId || (row.otherProperty && row.otherProperty['Supplier Part']))) || '').trim().toUpperCase();
}
function rowKind(row) {
  return kindOf({
    category: (Array.isArray(row.classification) ? row.classification.join(' ') : String(row.classification || '')),
    mpn: String(row.name || '') + ' ' + String(row.symbolName || ''),
    package: row.footprintName,
  });
}
function rowIsSpecial(row) {
  const t = low(row.name) + ' ' + low(row.symbolName);
  return /\(sim\)|^netport|off-page|mark-point|drawing|frame|title|sheet/.test(t);
}
function kindCompatible(kind, row) {
  const rk = rowKind(row);
  if (rk === kind) return true;
  if (kind === 'capacitor' && rk === 'capacitor') return true;
  if (kind === 'resistor' && (rk === 'resistor' || rk === 'resistor_network' || rk === 'potentiometer')) return true;
  if (kind === 'resistor_network' && (rk === 'resistor_network' || rk === 'resistor')) return true;
  if (kind === 'potentiometer' && rk === 'potentiometer') return true;
  if (kind === 'connector' && rk === 'connector') return true;
  if (kind === 'battery' && (rk === 'battery' || rk === 'connector')) return true;
  if (kind === 'testpoint' && (rk === 'testpoint' || rk === 'connector')) return true;
  if (kind === 'fuse' && (rk === 'fuse' || rk === 'tvs')) return true;
  if (kind === 'tvs' && (rk === 'tvs' || rk === 'diode')) return true;
  if (kind === 'diode' && rk === 'diode') return true;
  if (kind === 'switch' && (rk === 'switch' || rk === 'connector')) return true;
  if (kind === 'display' && (rk === 'display' || rk === 'connector')) return true;
  if (kind === 'crystal' && rk === 'crystal') return true;
  if (kind === 'mcu' && rk === 'mcu') return true;
  if (kind === 'rtc' && rk === 'rtc') return true;
  if (kind === 'transistor' && rk === 'transistor') return true;
  if (kind === 'led' && rk === 'led') return true;
  if (kind === 'interface' && (rk === 'interface' || rk === 'connector' || rk === 'other')) return true;
  return false;
}

const STRICT_KINDS = new Set(['mcu', 'rtc', 'regulator', 'transistor', 'buzzer']);

function queriesFor(c, kind) {
  const out = [];
  const add = (q) => { const s = String(q == null ? '' : q).trim(); if (s && !out.includes(s)) out.push(s); };
  const mpn = String(c.mpn || c.value || '').trim();
  const pkg = String(c.package || '').trim();
  add(mpn);
  for (const part of mpn.split(/[\/,;()（），]/)) add(part);
  const base = mpn.split(/[-,\/]/)[0];
  if (base && base !== mpn) add(base);
  const stem = mpn.replace(/[A-Za-z]$/, '');
  if (stem && stem !== mpn) add(stem);
  add(c.category);
  for (const d of (mpn.match(/\d{3,}/g) || [])) add(d);
  const valueTokens = mpn.match(/\d+(?:\.\d+)?\s*(?:uF|nF|pF|kHz|MHz|Hz|kΩ|k|Ω|V|A|W|mm)/gi) || [];
  for (const t of valueTokens) add(t.replace(/\s+/g, ''));
  const kindQueries = {
    mcu: ['MCU DIP-40', '8051 microcontroller DIP-40', 'microcontroller'],
    rtc: ['RTC real time clock DIP-8', 'real time clock IC'],
    display: ['LCD module 16x2', '1602 LCD', 'character LCD module'],
    crystal: ['crystal HC-49S', 'crystal 32.768kHz', 'crystal'],
    capacitor: ['capacitor ' + pkg, 'capacitor', 'MLCC ' + pkg],
    resistor: ['resistor ' + pkg, 'resistor'],
    resistor_network: ['RES-ARRAY ' + (valueTokens[0] || ''), 'RES-ARRAY', 'resistor network array'],
    potentiometer: [pkg || 'potentiometer', 'trimmer potentiometer ' + pkg, 'trimmer potentiometer'],
    switch: ['tact switch ' + pkg, '6x6 tact switch', 'push button switch'],
    transistor: ['NPN transistor ' + pkg, 'NPN transistor'],
    led: ['LED 3mm', 'red LED 3mm', 'light emitting diode'],
    tvs: ['TVS ' + pkg, 'TVS diode', 'ESD protection'],
    diode: ['diode ' + pkg, 'small signal diode ' + pkg, 'switching diode'],
    fuse: ['fuse ' + pkg, 'resettable fuse ' + pkg, 'PTC fuse ' + pkg],
    connector: ['connector ' + pkg, 'header ' + pkg, 'USB-C 16P', '2x5 排针 2.54mm'],
    interface: [mpn, 'USB-UART bridge ' + pkg, 'USB to serial ' + pkg, 'USB bridge IC'],
    battery: ['CR2032 battery holder', 'battery holder'],
    testpoint: ['test point', 'test pad'],
    buzzer: ['buzzer 5V', 'active buzzer'],
    regulator: ['LDO regulator ' + pkg, 'voltage regulator'],
    sensor: ['sensor ' + pkg, 'sensor'],
    other: [pkg, 'electronic component'],
  };
  for (const q of (kindQueries[kind] || [])) add(q);
  if (kind === 'capacitor' && /电解|radial|径向/i.test(mpn + ' ' + pkg) && valueTokens[0]) add('电解电容 ' + valueTokens[0]);
  if (pkg) { add(mpn + ' ' + pkg); add(pkg); }
  return out.slice(0, 8);
}

function scoreRow(c, kind, row) {
  if (rowIsSpecial(row)) return { score: -9999, reason: 'special symbol' };
  const name = String(row.name || '');
  const desc = String(row.description || '');
  const cls = Array.isArray(row.classification) ? row.classification.join(' ') : String(row.classification || '');
  const sym = String(row.symbolName || '');
  const sid = supplierIdOf(row);
  const hay = [name, desc, cls, row.footprintName || '', sym].join(' ');

  let score = 0;
  let matchKind = '';

  const cNorm = norm(c.mpn || c.value || '');
  const rNorm = norm(name);
  const lcsc = String(c.lcsc || '').trim().toUpperCase();
  if (lcsc && sid === lcsc) { score += 140; matchKind = 'exact'; }
  else if (cNorm && rNorm === cNorm) { score += 125; matchKind = 'exact'; }
  else if (cNorm && (rNorm.startsWith(cNorm) || cNorm.startsWith(rNorm)) && Math.abs(rNorm.length - cNorm.length) <= 4) { score += 78; matchKind = 'exact-ish'; }
  else if (cNorm && rNorm.includes(cNorm)) { score += 55; matchKind = 'family'; }
  else {
    const cBase = norm(String(c.mpn || c.value || '').split(/[-,\/]/)[0]);
    if (cBase.length >= 5 && rNorm.includes(cBase)) { score += 48; matchKind = 'family-base'; }
  }

  const compatible = kindCompatible(kind, row);
  if (!compatible) return { score: -9999, reason: 'category mismatch' };
  // MCU must be the exact requested MPN or the exact LCSC the user confirmed.
  // Never auto-substitute AT89C51-24PC / RC variants.
  if (kind === 'mcu') {
    if (lcsc && sid !== lcsc) return { score: -9999, reason: 'mcu lcsc mismatch' };
    if (matchKind !== 'exact') return { score: -9999, reason: 'mcu requires exact MPN user confirmation' };
    if (!lcsc && cNorm !== rNorm) return { score: -9999, reason: 'mcu name is not exactly equal' };
  }
  score += 30;
  if (kind === 'led') {
    const wantedColor = /红|red|绿|green|蓝|blue|白|white|黄|yellow/i.test(low(c.mpn) + ' ' + low(c.category));
    if (wantedColor && /红外|infrared|发射管|接收头|光耦|光电开关|ir\s*led/i.test(hay)) return { score: -9999, reason: 'infrared/photo device for visible LED' };
    if (/segment|数码管|seven/i.test(hay)) return { score: -9999, reason: 'seven-segment display, not a single LED' };
    const cLed = low(c.mpn) + ' ' + low(c.category);
    const rLed = low(name) + ' ' + low(sym);
    if (/红|red/.test(cLed)) {
      if (/(^|[-_])r([-_]|$)|red/.test(rLed)) score += 20;
      else if (/(^|[-_])[gb]([-_]|$)|blue|green/.test(rLed)) score -= 8;
    }
  }
  if (kind === 'connector') {
    const cText = low(c.mpn) + ' ' + low(c.package);
    const rText = low(row.name) + ' ' + low(row.footprintName) + ' ' + low(desc);
    if (/排针|公针|male/.test(cText) && /排母|female|-f-/.test(rText)) score -= 22;
    if (/排母|female/.test(cText) && /排针|male|-m-/.test(rText)) score -= 16;
    const cpin = (cText.match(/(\d{1,3})\s*p(?:in)?(?![a-z])/) || [])[1];
    if (cpin && new RegExp('(^|[^0-9])' + cpin + '\\s*p', 'i').test(low(row.name))) score += 12;
  }
  if (kind === 'resistor_network' && !/res-?array|\u6392\u963b|\u7535\u963b\u5668\u6570|\u5f15\u811a\u6570\s*[:：]?\s*([4-9]|[1-9]\d)/i.test(hay)) {
    return { score: -9999, reason: 'not a resistor array' };
  }

  if (STRICT_KINDS.has(kind) && !matchKind) return { score: -9999, reason: 'strict part without exact mpn' };
  if (kind === 'display' && !matchKind) {
    const core = (cNorm.match(/\d{3,}/) || [])[0];
    const moduleLike = /module|lcm|lcd|oled/.test(low(row.footprintName) + ' ' + low(desc) + ' ' + low(sym));
    if (core && moduleLike && (norm(hay).includes(core) || low(hay).includes('1602'))) { score += 45; matchKind = 'equivalent'; }
    else return { score: -9999, reason: 'display without module/core match' };
  }

  const pv = packageScore(c, row);
  if (pv.hardFail && !['connector', 'battery', 'testpoint', 'fuse', 'tvs'].includes(kind)) {
    if (!(kind === 'display' && /module|lcm/.test(low(row.footprintName)))) return { score: -9999, reason: 'package conflict' };
  }
  score += pv.score;

  const cVal = parseValue(kind, c.mpn || c.value || '');
  const rVal = parseValue(kind, desc + ' ' + name);
  const vs = sameValue(cVal, rVal);
  if (vs > 0) score += vs;
  else if (vs < 0) score -= 15;

  const generic = !sid;
  if (generic) {
    if (['capacitor', 'resistor', 'resistor_network', 'potentiometer', 'led', 'switch', 'testpoint', 'crystal', 'connector', 'battery'].includes(kind)) score += 12;
    else score -= 25;
    if (kind === 'testpoint' && /test/i.test(name)) score += 18;
    if (kind === 'led' && /led/i.test(name)) score += 10;
  } else {
    score += 5;
  }
  if (cVal && vs === 0) score -= 8;

  return { score, matchKind: matchKind || 'category', reason: '' };
}

// ---------------------------------------------------------------------------
// 5. MCU candidate discovery (structured "pending" payload, no auto-substitution)
// ---------------------------------------------------------------------------
function rankMcuCandidates(c, rows) {
  const wantPins = Number(c.pin_count || 0) || pinCountFromText(c.package || '');
  const wantNorm = norm(c.mpn || c.value || '');
  const wantBase = norm(String(c.mpn || c.value || '').split(/[-,\/]/)[0]);
  const wantLcsc = String(c.lcsc || '').toUpperCase();
  const suffixOf = (mpn) => {
    const m = String(mpn || '').match(/-([A-Za-z0-9.]+)$/);
    return m ? m[1].toLowerCase() : '';
  };
  const wantSuffix = suffixOf(c.mpn);
  const out = [];
  const seen = new Set();
  for (const row of rows) {
    if (rowIsSpecial(row)) continue;
    if (rowKind(row) !== 'mcu') continue;
    const sid = supplierIdOf(row);
    const key = sid + '|' + String(row.name || '');
    if (seen.has(key)) continue;
    seen.add(key);
    const rNorm = norm(row.name || '');
    const rPins = pinCountFromText([row.footprintName, row.description, row.symbolName, row.name].join(' '));
    let score = 0;
    const why = [];
    if (wantLcsc && sid === wantLcsc) { score += 100; why.push('same LCSC'); }
    if (wantNorm && rNorm === wantNorm) { score += 90; why.push('exact MPN'); }
    else if (wantBase && rNorm.includes(wantBase)) { score += 45; why.push('same base family'); }
    // Same ordering-code suffix (speed + package letters, e.g. -24PU) is a
    // strong data-driven signal and keeps unrelated -24PC/-33PU variants lower.
    const rSuffix = suffixOf(row.name);
    if (wantSuffix && rSuffix) {
      if (rSuffix === wantSuffix) { score += 35; why.push('same ordering suffix -' + rSuffix); }
      else if (rSuffix.replace(/[a-z]+$/, '') === wantSuffix.replace(/[a-z]+$/, '')) { score += 12; why.push('same speed code'); }
    }
    if (wantPins && rPins) {
      if (rPins === wantPins) { score += 40; why.push('same pin count'); }
      else { score -= 120; why.push('pin count ' + rPins); }
    }
    const cp = packageProfile(c.package || '');
    const rp = packageProfile(row.footprintName || '', row.name || '');
    if (cp.dip && rp.dip) { if (cp.dip === rp.dip) score += 20; else score -= 40; }
    if (cp.tht && rp.tht) score += 8;
    const other = row.otherProperty || {};
    out.push({
      mpn: String(row.name || ''),
      lcsc: sid,
      package: String(row.footprintName || ''),
      pin_count: rPins,
      manufacturer: String(other['Manufacturer'] || row.manufacturer || ''),
      description: String(other['LCSC Part Name'] || row.description || ''),
      datasheet: String(other['Datasheet'] || ''),
      match: why.join('; '),
      score,
      source: 'lceda-pro system library',
    });
  }
  out.sort((a, b) => b.score - a.score || String(a.mpn).localeCompare(String(b.mpn)));
  return out.slice(0, 8);
}

const PIN_ALIASES = {
  CATHODE: ['K', 'C', 'CATHODE'], ANODE: ['A', 'ANODE'],
  SOURCE: ['S', 'SOURCE'], GATE: ['G', 'GATE'], DRAIN: ['D', 'DRAIN'],
  'UD+': ['D+', 'DP', 'USB_DP'], 'UD-': ['D-', 'DN', 'USB_DN'],
  'P3.0': ['P3.0', 'RXD/P3.0'], 'P3.1': ['P3.1', 'TXD/P3.1'],
};
function pinTokenCovered(pins, token) {
  const t = String(token == null ? '' : token);
  const raw = t.trim().toUpperCase();
  const tn = norm(t);
  const aliases = (PIN_ALIASES[raw] || []).map((x) => String(x).toUpperCase());
  return (pins || []).some((p) => {
    const pn = String(p.pinName || '').trim().toUpperCase();
    return String(p.pinNumber || '') === t
      || pn === raw
      || aliases.includes(pn)
      || pn.includes(raw)
      || norm(p.pinName).includes(tn);
  });
}

// How many pins a symbol must actually expose for this component.  A part is
// allowed to declare pin_count; otherwise the number of distinct referenced
// design pins decides.  Used by the test-point match so a 2-pin net can never
// be received by a 1-pin test pad (that used to surface as UNRESOLVED_PINS).
function requiredPinCount(tokens, declared) {
  const distinct = [...new Set((tokens || []).map((t) => String(t == null ? '' : t).trim()).filter(Boolean))];
  return Math.max(Number(declared || 0) || 0, distinct.length);
}

// Pick the smallest symbol that still carries every referenced pin.  Rank:
// token coverage, then the closest pin count at/above the requirement, then the
// normal match score.  Returns -1 when no candidate has enough pins, which the
// caller must report as MISSING_TESTPOINT_SYMBOL instead of silently using a
// symbol that is missing pins.
function chooseTestpointSymbol(options, required) {
  const need = Number(required || 0) || 0;
  const fits = (options || []).filter((o) => o && Array.isArray(o.pins) && o.pins.length >= need);
  if (!fits.length) return -1;
  fits.sort((a, b) => {
    const ca = a.covered === true ? 1 : 0;
    const cb = b.covered === true ? 1 : 0;
    if (ca !== cb) return cb - ca;
    if (a.pins.length !== b.pins.length) return a.pins.length - b.pins.length;
    if ((b.score || 0) !== (a.score || 0)) return (b.score || 0) - (a.score || 0);
    return (a.index || 0) - (b.index || 0);
  });
  return fits[0].index;
}

async function findMatch(c, sysUuid) {
  const kind = kindOf(c);
  c.kind = kind;
  // A datasheet-derived custom part created by app/custom_part.py is passed in
  // as c.custom_device.  It already exists in the editor library, so it is the
  // exact confirmed part: skip the system-library search (and pendingMcu).
  if (c.custom_device && c.custom_device.device_uuid) {
    const cd = c.custom_device;
    const lib = String(cd.library_uuid || '');
    const symLib = String(cd.symbol_library_uuid || lib);
    const fpLib = String(cd.footprint_library_uuid || lib);
    return {
      kind, matchKind: 'custom_datasheet', score: 1000,
      match: {
        uuid: String(cd.device_uuid), libraryUuid: lib, name: String(cd.device_name || c.mpn || ''),
        symbolName: String(cd.symbol_name || ''), symbolUuid: String(cd.symbol_uuid || ''),
        symbol: { name: String(cd.symbol_name || ''), uuid: String(cd.symbol_uuid || ''), libraryUuid: symLib },
        footprintName: String(cd.footprint_name || ''), footprintUuid: String(cd.footprint_uuid || ''),
        footprint: { name: String(cd.footprint_name || ''), uuid: String(cd.footprint_uuid || ''), libraryUuid: fpLib },
        classification: [String(c.category || '')].filter(Boolean),
        description: String(cd.description || 'custom part created from an uploaded datasheet'),
        otherProperty: {},
      },
      candidates: [], raw: [],
    };
  }
  const candidates = [];
  const seen = new Set();
  const add = (rows) => {
    for (const row of (rows || [])) {
      const key = String(row.uuid || row.name) + '|' + String(row.supplierId || '');
      if (seen.has(key)) continue;
      seen.add(key);
      candidates.push(row);
    }
  };
  const mpn = String(c.mpn || c.value || '').trim();
  const lcsc = String(c.lcsc || '').trim().toUpperCase();

  // Exact identity first: LCSC id is the strongest key, then exact property search.
  if (lcsc) add(await lcscSearch(lcsc, sysUuid));
  if (mpn) add(await propertySearch(mpn, sysUuid));
  for (const q of queriesFor(c, kind)) {
    // MCU families can have many variants; the exact PDIP part is often on
    // page 2/3 of the online library. Search deeper only for strict IC kinds.
    const deep = ['mcu', 'rtc', 'regulator'].includes(kind);
    add(await searchDevices(q, sysUuid, deep ? 3 : 1, deep ? 50 : 10));
  }
  if (kind === 'mcu') {
    // A wider family sweep so the pending payload has real candidates even when
    // the exact MPN is absent from the system library.
    for (const term of uniq([String(c.mpn || '').split('-')[0], String(c.mpn || '').split('/')[0]])) {
      if (term) add(await searchDevices(term, sysUuid, 3, 50));
    }
  }

  const scored = [];
  for (const row of candidates) {
    const s = scoreRow(c, kind, row);
    if (s.score > -9000) scored.push({ row, kind, ...s });
  }
  scored.sort((a, b) => b.score - a.score || String(a.row.name).localeCompare(String(b.row.name)));
  // Prefer a symbol that actually carries every pin referenced by the design.
  // Connector/crystal category matches can otherwise pick a variant with some
  // pins removed, which shows up later as UNRESOLVED_PINS / an open net.
  const requiredTokens = (refPinTokens.get(c.ref) || []).map(String);
  // Test points are the one category where a design pin count is a hard
  // constraint: a 2-pin test point (signal + GND) must land on a 2-pin symbol,
  // otherwise the GND pin silently becomes UNRESOLVED_PINS.  Search every
  // accepted candidate (not just the top one) and prefer the smallest symbol
  // that still exposes every referenced pin.
  if (kind === 'testpoint' && requiredTokens.length) {
    const need = requiredPinCount(requiredTokens, c.pin_count);
    const options = [];
    for (let i = 0; i < Math.min(scored.length, 80); i++) {
      let geom = null;
      try { geom = await symbolGeometry(scored[i].row); } catch (e) { geom = null; }
      if (!geom || !Array.isArray(geom.pins)) continue;
      options.push({
        index: i,
        pins: geom.pins,
        covered: requiredTokens.every((t) => pinTokenCovered(geom.pins, t)),
        score: scored[i].score,
      });
    }
    const picked = chooseTestpointSymbol(options, need);
    if (picked < 0) {
      return {
        kind, match: null,
        error: 'MISSING_TESTPOINT_SYMBOL',
        required_pins: need,
        reason: 'MISSING_TESTPOINT_SYMBOL: the design uses ' + need + ' pin(s) on ' + String(c.ref || c.mpn || 'the test point')
          + ' but no test-point symbol in the system library has at least ' + need + ' pin(s)',
        candidates: options.slice(0, 5).map((o) => ({ name: scored[o.index].row.name, sid: scored[o.index].row.supplierId || '', pins: o.pins.length, score: scored[o.index].score })),
        raw: candidates.slice(0, 12).map((r) => ({ name: r.name, fp: r.footprintName || '', kind: rowKind(r), sid: supplierIdOf(r) })),
      };
    }
    if (picked > 0) { const [sel] = scored.splice(picked, 1); scored.unshift(sel); }
  }
  const coverageKinds = ['connector', 'battery', 'crystal'];
  if (requiredTokens.length && coverageKinds.includes(kind)) {
    for (let i = 0; i < Math.min(scored.length, 10); i++) {
      let geom = null;
      try { geom = await symbolGeometry(scored[i].row); } catch (e) { geom = null; }
      if (geom && requiredTokens.every((t) => pinTokenCovered(geom.pins, t))) {
        if (i > 0) { const [picked] = scored.splice(i, 1); scored.unshift(picked); }
        break;
      }
    }
  }
  if (meta.dry) note('MATCH ' + c.ref + ' kind=' + kind + ' raw=' + candidates.length + ' accepted=' + scored.length + ' top=' + scored.slice(0, 4).map((s) => s.row.name + ':' + s.score).join(' | '));
  const best = scored[0];
  const minScore = kind === 'testpoint' ? 30 : 40;
  if (!best || best.score < minScore) {
    if (kind === 'mcu') {
      return {
        kind, match: null, pending: true,
        reason: 'exact MCU MPN "' + (mpn || lcsc || '') + '" not found in the JLCEDA Pro system library; '
          + 'an MCU is never auto-substituted',
        candidates: rankMcuCandidates(c, candidates),
        raw: candidates.slice(0, 12).map((r) => ({ name: r.name, fp: r.footprintName || '', kind: rowKind(r), sid: supplierIdOf(r) })),
      };
    }
    return {
      kind, match: null,
      reason: best ? 'best candidate rejected (score ' + best.score + ')' : ('no accepted candidate (' + scored.length + '/' + candidates.length + ' raw) for kind=' + kind),
      candidates: (scored.length ? scored.slice(0, 5).map((s) => ({ name: s.row.name, sid: s.row.supplierId || '', score: s.score, fp: s.row.footprintName || '', reason: s.reason }))
        : candidates.slice(0, 5).map((r) => ({ name: r.name, sid: r.supplierId || '', score: null, fp: r.footprintName || '', reason: 'rejected by match rules' }))),
      raw: candidates.slice(0, 12).map((r) => ({ name: r.name, fp: r.footprintName || '', kind: rowKind(r), sid: supplierIdOf(r) })),
    };
  }
  return {
    kind, match: best.row, matchKind: best.matchKind, score: best.score,
    candidates: scored.slice(0, 5).map((s) => ({ name: s.row.name, sid: s.row.supplierId || '', score: s.score, fp: s.row.footprintName || '' })),
    raw: candidates.slice(0, 12).map((r) => ({ name: r.name, fp: r.footprintName || '', kind: rowKind(r), sid: supplierIdOf(r) })),
  };
}

// ---------------------------------------------------------------------------
// 6. Symbol geometry (pre-placement)
// ---------------------------------------------------------------------------
function transformBBox(b, rotation) {
  const pts = [[b.minX, b.minY], [b.minX, b.maxY], [b.maxX, b.minY], [b.maxX, b.maxY]];
  const rot = ((rotation || 0) % 360 + 360) % 360;
  const out = pts.map(([x, y]) => {
    if (rot === 90) return [-y, x];
    if (rot === 180) return [-x, -y];
    if (rot === 270) return [y, -x];
    return [x, y];
  });
  return {
    minX: Math.min(...out.map((p) => p[0])), maxX: Math.max(...out.map((p) => p[0])),
    minY: Math.min(...out.map((p) => p[1])), maxY: Math.max(...out.map((p) => p[1])),
  };
}
function rotateOffset(x, y, rotation) {
  const rot = ((rotation || 0) % 360 + 360) % 360;
  if (rot === 90) return [-y, x];
  if (rot === 180) return [-x, -y];
  if (rot === 270) return [y, -x];
  return [x, y];
}
function gridShift(values, grid, exact) {
  const counts = new Map();
  const sample = new Map();
  for (const v of values) {
    const r = ((v % grid) + grid) % grid;
    const key = Math.round(r * 10) / 10;
    counts.set(key, (counts.get(key) || 0) + 1);
    if (!sample.has(key)) sample.set(key, r);
  }
  let best = 0, bestCount = -1;
  for (const [r, n] of counts) { if (n > bestCount || (n === bestCount && r < best)) { best = r; bestCount = n; } }
  const use = exact && sample.has(best) ? sample.get(best) : best;
  return (grid - use) % grid;
}
const geomCache = new Map();
async function symbolGeometry(row) {
  const symUuid = row.symbolUuid || (row.symbol && row.symbol.uuid);
  const libUuid = (row.symbol && row.symbol.libraryUuid) || row.libraryUuid;
  if (!symUuid || !libUuid) return null;
  const key = symUuid + '|' + libUuid;
  if (geomCache.has(key)) return geomCache.get(key);
  let g = null;
  try { g = await eda.lib_Symbol.getGeometry(symUuid, libUuid); } catch (e) { note('geometry failed: ' + symUuid + ' :: ' + e); }
  geomCache.set(key, g || null);
  return g || null;
}

// ---------------------------------------------------------------------------
// 7. Project bootstrap
// ---------------------------------------------------------------------------
await eda.dmt_Project.waitForReady(projectPath, 120000);
let projectInfo = null;
for (let i = 0; i < 40; i++) {
  projectInfo = await eda.dmt_Project.getCurrentProjectInfo();
  if (projectInfo && projectInfo.data && projectInfo.data.length) break;
  await new Promise((r) => eda.sys_Timer.setTimeoutTimer('bp' + i + '-' + Date.now(), 500, r));
}
if (!projectInfo || !projectInfo.data || !projectInfo.data.length) throw new Error('no boards');
const boardUuid = projectInfo.data[0].uuid;
try { await eda.dmt_Project.modifyProjectFriendlyName(boardUuid, String(meta.title || 'BoardBlocks')); } catch (e) { note('project rename failed: ' + e); }
// modifyBoardName(originalBoardName, newBoardName) is name based and its first
// call after opening a fixture is asynchronous/returns false.  Retry until the
// readback matches; otherwise the new schematic cannot be attached to a board.
let boardNameNow = String((projectInfo.data[0] || {}).name || '');
const wantedBoardName = String(meta.board_name || 'MAIN BOARD');
for (let attempt = 0; attempt < 5 && boardNameNow !== wantedBoardName; attempt++) {
  try { await eda.dmt_Board.modifyBoardName(boardNameNow, wantedBoardName); } catch (e) { note('board rename failed: ' + e); }
  await eda.dmt_Project.waitForReady(boardUuid, 120000).catch(() => null);
  await sleep(300);
  try {
    const boards = await eda.dmt_Board.getAllBoardsInfo();
    boardNameNow = String(((boards || [])[0] || {}).name || boardNameNow);
  } catch (e) { note('board readback failed: ' + e); }
}
if (boardNameNow !== wantedBoardName) note('board name is now: ' + boardNameNow + ' (wanted ' + wantedBoardName + ')');
const sysUuid = await eda.lib_LibrariesList.getSystemLibraryUuid();

// ---------------------------------------------------------------------------
// 8. Net graph (parsed before placement: unit expansion needs the pin usage)
// ---------------------------------------------------------------------------
// Every pin may belong to exactly one net.  A conflicting pin is collected as a
// structured NET_CONFLICT and is *excluded from all nets* instead of silently
// keeping the first assignment (which used to hide a real short and create a
// fake single-pin warning elsewhere).
const rawNetPins = new Map();
const rawAssignments = new Map();
for (const net of NETS) {
  const name = String(net.name || '').trim();
  if (!name) continue;
  const list = [];
  for (const p of (net.pins || [])) {
    const raw = String(p || '');
    // Pin names may contain dots (P3.0, P1.1).  The first dot separates the
    // component ref from the complete pin token.
    const ix = raw.indexOf('.');
    if (ix < 0) continue;
    const ref = raw.slice(0, ix).trim();
    const pin = raw.slice(ix + 1).trim();
    if (!ref || !pin) continue;
    const pk = ref + '|' + pin;
    if (!rawAssignments.has(pk)) rawAssignments.set(pk, []);
    if (!rawAssignments.get(pk).includes(name)) rawAssignments.get(pk).push(name);
    if (!list.some((x) => x.ref === ref && x.pin === pin)) list.push({ ref, pin });
  }
  rawNetPins.set(name, list);
}
const netConflicts = [];
const conflictedPins = new Set();
for (const [pk, names] of rawAssignments) {
  if (names.length <= 1) continue;
  conflictedPins.add(pk);
  const ix = pk.indexOf('|');
  netConflicts.push({ ref: pk.slice(0, ix), pin: pk.slice(ix + 1), nets: names });
}
const netPins = new Map();
const pinNet = new Map();
const refPinTokens = new Map();
for (const [name, list] of rawNetPins) {
  const clean = list.filter((x) => !conflictedPins.has(x.ref + '|' + x.pin));
  netPins.set(name, clean);
  for (const x of clean) {
    pinNet.set(x.ref + '|' + x.pin, name);
    if (!refPinTokens.has(x.ref)) refPinTokens.set(x.ref, []);
    refPinTokens.get(x.ref).push(x.pin);
  }
}
if (netConflicts.length) note('NET_CONFLICT: ' + JSON.stringify(netConflicts));
const byRef = new Map();

// ---------------------------------------------------------------------------
// 9. Library matching.  An MCU is never substituted; a miss becomes pendingMcu.
// ---------------------------------------------------------------------------
const missing = [];
const matched = [];
let pendingMcu = null;
for (const c of BOM) {
  const found = await findMatch(c, sysUuid);
  const rec = {
    ref: String(c.ref || '').trim(),
    mpn: String(c.mpn || c.value || ''),
    lcsc: String(c.lcsc || '').toUpperCase(),
    category: String(c.category || ''),
    package: String(c.package || ''),
    qty: Number(c.qty || 1),
    kind: found.kind,
    matchKind: found.matchKind || '',
    score: found.score || 0,
    match: found.match || null,
    // Datasheet pin map for a custom device: the instance layer resolves design
    // pin names (P3.0) through it because the wizard symbol only has numbers.
    pin_map: c.pin_map || null,
    candidates: found.candidates || [],
    raw: found.raw || [],
  };
  if (!rec.ref) continue;
  if (!found.match) {
    const pinHint = Number(c.pin_count || 0) || pinCountFromText(c.package || '');
    missing.push({
      ref: rec.ref, mpn: rec.mpn, category: rec.category, package: rec.package, kind: rec.kind,
      pin_count: pinHint, reason: found.reason, error: found.error || '',
      candidates: found.candidates || [], pending: !!found.pending,
    });
    if (rec.kind === 'mcu' || found.pending) {
      pendingMcu = {
        ref: rec.ref, mpn: rec.mpn, lcsc: rec.lcsc, package: rec.package, pin_count: pinHint,
        reason: found.reason, source: 'lceda-pro system library / half-offline', candidates: found.candidates || [],
      };
    }
    note('MISSING ' + rec.ref + ' ' + rec.mpn + ' :: ' + found.reason);
    continue;
  }
  const row = found.match;
  rec.supplierId = supplierIdOf(row);
  rec.libSymbol = String(row.symbolName || row.name || '');
  rec.libName = String(row.name || '');
  rec.footprint = String(row.footprintName || '');
  rec.geom = await symbolGeometry(row);
  const full = rec.geom ? (rec.geom.fullBBox || rec.geom.bodyBBox) : null;
  let rot = 0;
  if (full) {
    const bb = transformBBox(full, rot);
    rec.bb = bb;
    rec.w = Math.max(20, bb.maxX - bb.minX);
    rec.h = Math.max(20, bb.maxY - bb.minY);
  } else {
    rec.bb = { minX: -40, minY: -30, maxX: 40, maxY: 30 };
    rec.w = 80; rec.h = 60;
  }
  rec.rot = rot;
  matched.push(rec);
  note('matched ' + rec.ref + ' -> ' + rec.libName + ' (' + rec.supplierId + ') ' + rec.matchKind + ' score=' + rec.score);
}

// Symbol pin lookup / side detection (block-local geometry helpers).
function connectorOrdinalPin(c, token) {
  // A generic connector often exposes only numeric pins (1/2/3), while the
  // design netlist uses functional names (VCC/GND/AOUT, D+/D-, ...).  The
  // physical pin order is supplied by the connector datasheet; for a symbol
  // with numeric pins, use the stable order of the design references as the
  // ordinal mapping.  This is a fallback, never a ref/MPN table.
  if (!c || c.kind !== 'connector' || !c.geom || !Array.isArray(c.geom.pins)) return null;
  const pins = c.geom.pins.filter((p) => /^\d+$/.test(String(p.pinNumber || p.pinName || '').trim()));
  if (!pins.length || pins.length !== c.geom.pins.length) return null;
  const tokens = refPinTokens.get(c.ref) || [];
  const idx = tokens.findIndex((x) => norm(x) === norm(token));
  if (idx < 0 || idx >= pins.length) return null;
  return pins.sort((a, b) => Number(a.pinNumber || a.pinName) - Number(b.pinNumber || b.pinName))[idx] || null;
}
function geomPinForToken(c, token) {
  if (!c.geom || !Array.isArray(c.geom.pins)) return null;
  const t = String(token == null ? '' : token).trim();
  const tn = norm(t);
  // Datasheet pin_map (pin name -> symbol pin number) for a custom part.  The
  // wizard-generated symbol only guarantees numbers, so the design token
  // (U1.P3.0) must be resolved through the map before any name matching.
  const mapped = c.pin_map && Object.prototype.hasOwnProperty.call(c.pin_map, t) ? c.pin_map[t] : null;
  if (mapped != null && mapped !== '') {
    const hit = c.geom.pins.find((p) => String(p.pinNumber || '') === String(mapped));
    if (hit) return hit;
  }
  // Polarity aliases: diode symbols use either A/K or A/C (anode/cathode).
  // This is a pin-name alias, not a ref/MPN table.
  const polarity = tn === 'c' ? ['K', 'CATHODE'] : tn === 'k' ? ['C', 'CATHODE'] : [];
  const raw = t.toUpperCase();
  const aliases = (PIN_ALIASES[raw] || []).map((x) => String(x).toUpperCase());
  return c.geom.pins.find((p) => String(p.pinNumber || '') === t)
    // Compare raw names first: norm('D+') === norm('D-') === 'd', which would
    // otherwise place the USB_DN label on CH340C D+ and split USB_DP/DN.
    || c.geom.pins.find((p) => String(p.pinName || '').trim().toUpperCase() === raw)
    || c.geom.pins.find((p) => norm(p.pinNumber) === tn)
    || (polarity.length && c.geom.pins.find((p) => polarity.includes(String(p.pinName || '').trim().toUpperCase())))
    || c.geom.pins.find((p) => aliases.includes(String(p.pinName || '').trim().toUpperCase()))
    || c.geom.pins.find((p) => norm(p.pinName).includes(tn) && tn.length >= 2)
    || c.geom.pins.find((p) => norm(p.pinName).startsWith(tn) && tn.length >= 2)
    || connectorOrdinalPin(c, token)
    || null;
}
function pinOffset(c, gp) {
  const o = rotateOffset(Number(gp.x) || 0, Number(gp.y) || 0, c.rot || 0);
  return { x: o[0], y: o[1] };
}
function pinSideOf(c, gp) {
  const o = pinOffset(c, gp);
  const bb = c.bb || { minX: -40, minY: -30, maxX: 40, maxY: 30 };
  const dl = Math.abs(o.x - bb.minX), dr = Math.abs(o.x - bb.maxX);
  const db = Math.abs(o.y - bb.minY), dt = Math.abs(o.y - bb.maxY);
  const m = Math.min(dl, dr, db, dt);
  if (m === dl) return 'left';
  if (m === dr) return 'right';
  if (m === dt) return 'top';
  return 'bottom';
}

// ---------------------------------------------------------------------------
// 10. Multi-unit expansion (a BOM line with qty N is often referenced as
//     R3.1..R3.4; the real library symbol only has 2 pins).  Units are derived
//     from the referenced pin range and the symbol pin count, never from a
//     fixed table.
// ---------------------------------------------------------------------------
function unitSuffix(i) {
  let s = '';
  let n = i;
  do { s = String.fromCharCode(65 + (n % 26)) + s; n = Math.floor(n / 26) - 1; } while (n >= 0);
  return s;
}
const instances = [];
const unitPlans = [];
for (const rec of matched) {
  const pins = (rec.geom && rec.geom.pins) || [];
  const pinCount = Math.max(1, pins.length);
  const tokens = refPinTokens.get(rec.ref) || [];
  const numeric = [];
  for (const t of tokens) {
    const n = Number(String(t).trim());
    if (Number.isInteger(n) && n > 0) numeric.push(n);
  }
  const uniqueNumeric = [...new Set(numeric)].sort((a, b) => a - b);
  let units = 1;
  if (uniqueNumeric.length && pinCount > 1) {
    units = Math.max(1, Math.min(32, Math.ceil(uniqueNumeric[uniqueNumeric.length - 1] / pinCount)));
  }
  unitPlans.push({ ref: rec.ref, pin_count: pinCount, units, referenced_pins: uniqueNumeric.length, max_pin: uniqueNumeric[uniqueNumeric.length - 1] || 0 });
  for (let u = 0; u < units; u++) {
    const base = u * pinCount;
    const used = uniqueNumeric.some((n) => n > base && n <= base + pinCount);
    if (u > 0 && !used) continue;
    const inst = Object.assign({}, rec, {
      unit: u, units, pinBase: base, pinCount,
      designator: units > 1 ? rec.ref + unitSuffix(u) : rec.ref,
      pinNets: new Map(),
      geomPins: pins,
    });
    instances.push(inst);
  }
}
for (const inst of instances) byRef.set(inst.designator, inst);
const unresolved = [];
const netLegs = new Map();
const instNets = new Map();
function pinForUnit(inst, token) {
  const t = String(token == null ? '' : token).trim();
  if (!inst.geom || !Array.isArray(inst.geom.pins)) return null;
  let local = t;
  if (inst.pinBase) {
    const n = Number(t);
    if (Number.isInteger(n) && String(n) === t) {
      if (n <= inst.pinBase) return null;
      local = String(n - inst.pinBase);
    }
  }
  return geomPinForToken(inst, local);
}
for (const [name, pins] of netPins) {
  const legs = [];
  for (const p of pins) {
    let owner = null;
    let gp = null;
    for (const inst of instances) {
      if (inst.ref !== p.ref) continue;
      const g = pinForUnit(inst, p.pin);
      if (g) { owner = inst; gp = g; break; }
    }
    if (!owner) {
      const miss = missing.find((m) => String(m.ref) === String(p.ref) && m.error);
      unresolved.push({
        ref: p.ref, pin: p.pin, net: name,
        reason: miss ? miss.error + ': ' + miss.reason : 'pin not present on the matched symbol',
      });
      continue;
    }
    const leg = { ref: owner.designator, bomRef: owner.ref, pin: p.pin, geomPin: gp, net: name, component: owner };
    legs.push(leg);
    if (!instNets.has(owner.designator)) instNets.set(owner.designator, new Map());
    instNets.get(owner.designator).set(name, { pin: p.pin, geomPin: gp });
    owner.pinNets.set(String(gp.pinNumber || ''), name);
  }
  netLegs.set(name, legs);
}
const sharedLinks = (a, b) => {
  const out = [];
  const na = instNets.get(a.designator);
  const nb = instNets.get(b.designator);
  if (!na || !nb) return out;
  for (const [name, info] of na) {
    if (!nb.has(name)) continue;
    if (isPowerNet(name) || isGroundNet(name)) continue;
    out.push({ net: name, aPin: info.geomPin, bPin: nb.get(name).geomPin });
  }
  return out;
};
const sharedNets = (a, b) => sharedLinks(a, b);

// ---------------------------------------------------------------------------
// 11. Block assignment: semantic baseline + measured net affinity
// ---------------------------------------------------------------------------
const baseBlocks = new Map(instances.map((c) => [c.designator, baseBlock(c.kind)]));
for (const inst of instances) inst.block = baseBlocks.get(inst.designator);
for (const inst of instances) {
  if (inst.kind !== 'connector') continue;
  const nets = instNets.get(inst.designator) || new Map();
  const hasPower = [...nets.keys()].some((n) => isPowerNet(n) || isGroundNet(n));
  if (hasPower && /usb|power|dc|jack|type-?c/i.test(low(inst.mpn) + ' ' + low(inst.category))) inst.block = 'POWER';
}
const AFFINITY_KINDS = new Set(['capacitor', 'resistor', 'resistor_network', 'potentiometer', 'crystal', 'diode', 'battery', 'switch', 'sensor']);
for (const inst of instances) {
  if (!AFFINITY_KINDS.has(inst.kind)) continue;
  const votes = new Map();
  const nets = instNets.get(inst.designator) || new Map();
  for (const [name] of nets) {
    if (isPowerNet(name) || isGroundNet(name)) continue;
    const others = new Set();
    for (const leg of (netLegs.get(name) || [])) {
      if (leg.component === inst) continue;
      const b = leg.component.block;
      if (b && b !== 'PASSIVE' && b !== 'TEST' && b !== 'MISC') others.add(b);
    }
    for (const b of others) votes.set(b, (votes.get(b) || 0) + 2);
    const dom = netDomain(name);
    if (dom && dom !== 'POWER' && dom !== 'GND') votes.set(dom, (votes.get(dom) || 0) + 1);
  }
  if (votes.size) {
    const ranked = [...votes.entries()].sort((a, b) => b[1] - a[1] || BLOCK_ORDER.indexOf(a[0]) - BLOCK_ORDER.indexOf(b[0]));
    const top = ranked[0][1];
    const tied = ranked.filter((e) => e[1] === top).map((e) => e[0]);
    inst.block = tied.includes(inst.block) ? inst.block : ranked[0][0];
  } else if (inst.kind === 'testpoint' || inst.kind === 'connector') {
    inst.block = 'POWER';
  } else if (inst.kind === 'capacitor') {
    const val = parseValue('capacitor', inst.mpn);
    inst.block = val && val.v <= 1e5 ? 'MCU' : 'POWER';
  } else if (inst.kind === 'crystal') {
    inst.block = 'MCU';
  } else if (inst.kind === 'diode') {
    inst.block = 'OUTPUT';
  } else if (inst.kind === 'battery') {
    inst.block = 'INTERFACE';
  } else {
    inst.block = 'PASSIVE';
  }
}
const blocks = new Map();
for (const key of BLOCK_ORDER) blocks.set(key, { key, title: BLOCK_TITLES[key] || key, components: [] });
for (const inst of instances) {
  if (!blocks.has(inst.block)) inst.block = 'MISC';
  blocks.get(inst.block).components.push(inst);
}
const activeBlocks = [...blocks.values()].filter((b) => b.components.length);

if (DRY) {
  return {
    ok: true,
    dry: true,
    matched: instances.map((p) => ({
      ref: p.designator, bomRef: p.ref, unit: p.unit, units: p.units, mpn: p.mpn, kind: p.kind, block: p.block,
      matchKind: p.matchKind, libName: p.libName, supplierId: p.supplierId, footprint: p.footprint,
      symbol: p.libSymbol, w: r1(p.w), h: r1(p.h), rot: p.rot, bb: p.bb, candidates: p.candidates || [], raw: p.raw || [],
    })),
    missing, pendingMcu, unitPlans,
    blocks: activeBlocks.map((b) => ({ key: b.key, title: b.title, refs: b.components.map((c) => c.designator) })),
    log,
  };
}

// ---------------------------------------------------------------------------
// 12. Per-component label lanes (space reserved around each symbol)
// ---------------------------------------------------------------------------
const LABEL_H = 9;
const LANE_FLAG = 24;
const LANE_MIN = 12;
// Conservative label box used for collision search.  The EDA renders net
// labels at font 8; the box stays slightly larger so a label is never placed
// where its glyphs would collide.
function labelW(text) { return Math.max(12, Math.round(String(text == null ? '' : text).length * 5.0 + 5)); }
function textWidthApprox(text, fontSize) {
  // Conservative text width estimate used only to size a frame before the real
  // text primitive exists.  ASCII glyphs render at roughly 0.62 * font size,
  // CJK glyphs at roughly 1.0 * font size.
  let units = 0;
  for (const ch of String(text == null ? '' : text)) {
    const cp = ch.codePointAt(0);
    units += cp > 0x2e80 ? 1.0 : 0.62;
  }
  return units * Number(fontSize || 10);
}
function labelBox(x, y, text, rotation) {
  const w = labelW(text);
  const h = LABEL_H;
  if (rotation === 180) return { minX: x - w, maxX: x, minY: y, maxY: y + h };
  if (rotation === 90) return { minX: x - h, maxX: x, minY: y, maxY: y + w };
  if (rotation === 270) return { minX: x, maxX: x + h, minY: y - w, maxY: y };
  return { minX: x, maxX: x + w, minY: y, maxY: y + h };
}
function boxW(b) { return b.maxX - b.minX; }
function boxH(b) { return b.maxY - b.minY; }
function boxesOverlap(a, b, pad) {
  const p = pad == null ? 0 : pad;
  return a.minX < b.maxX + p && a.maxX > b.minX - p && a.minY < b.maxY + p && a.maxY > b.minY - p;
}
function boxInside(inner, outer, tol) {
  const t = tol == null ? 0 : tol;
  return inner.minX >= outer.minX - t && inner.maxX <= outer.maxX + t && inner.minY >= outer.minY - t && inner.maxY <= outer.maxY + t;
}
function unionBoxes(list) {
  let u = null;
  for (const b of list) {
    if (!b) continue;
    if (!u) u = { minX: b.minX, maxX: b.maxX, minY: b.minY, maxY: b.maxY };
    else {
      u.minX = Math.min(u.minX, b.minX); u.maxX = Math.max(u.maxX, b.maxX);
      u.minY = Math.min(u.minY, b.minY); u.maxY = Math.max(u.maxY, b.maxY);
    }
  }
  return u;
}
for (const inst of instances) {
  inst.laneL = LANE_MIN; inst.laneR = LANE_MIN; inst.laneT = LANE_MIN; inst.laneB = LANE_MIN;
  for (const gp of (inst.geom && inst.geom.pins) || []) {
    const side = pinSideOf(inst, gp);
    const net = inst.pinNets.get(String(gp.pinNumber || ''));
    const sig = net && !isPowerNet(net) && !isGroundNet(net);
    // Reserve the label stub offset as well as the text width: labels are now
    // pushed at least 20 units off the pin, so the component spacing must make
    // room for that lane or every candidate collides with a neighbouring body.
    const need = sig ? labelW(net) + 8 : LANE_FLAG;
    if (side === 'left') inst.laneL = Math.max(inst.laneL, need);
    else if (side === 'right') inst.laneR = Math.max(inst.laneR, need);
    else if (side === 'top') inst.laneT = Math.max(inst.laneT, need);
    else inst.laneB = Math.max(inst.laneB, need);
  }
}
function laneBox(inst) {
  return {
    minX: inst.bx - inst.laneL, maxX: inst.bx + inst.w + inst.laneR,
    minY: inst.by - inst.laneB, maxY: inst.by + inst.h + inst.laneT,
  };
}
function bodyBox(inst) {
  return { minX: inst.bx, maxX: inst.bx + inst.w, minY: inst.by, maxY: inst.by + inst.h };
}
function pinPos(inst, gp) {
  const o = pinOffset(inst, gp);
  return { x: inst.bx - inst.bb.minX + o.x, y: inst.by - inst.bb.minY + o.y };
}

// ---------------------------------------------------------------------------
// 13. Compact placement inside a block: core first, then connectivity-driven
//     ring candidates with a compacting cost.  No coordinate tables.
// ---------------------------------------------------------------------------
const MIN_GAP = 26;
const W_TARGET = 520;
const H_TARGET = 268;
const MAX_SPREAD = 760;
function placeBlock(b) {
  const pinCountOf = (c) => (c.geom && c.geom.pins ? c.geom.pins.length : 0);
  const items = b.components.slice().sort((a, z) => pinCountOf(z) - pinCountOf(a) || (z.w * z.h) - (a.w * a.h) || String(a.designator).localeCompare(String(z.designator)));
  const placed = [];
  const core = items[0];
  core.bx = 0; core.by = 0; core.eb = laneBox(core);
  placed.push(core);
  const coreEb = laneBox(core);
  const coreH = coreEb.maxY - coreEb.minY;
  const coreW = coreEb.maxX - coreEb.minX;
  const centerOf = () => { const u = unionBoxes(placed.map((p) => p.eb)); return { x: (u.minX + u.maxX) / 2, y: (u.minY + u.maxY) / 2 }; };
  const rest = items.slice(1);
  while (rest.length) {
    let bestI = 0;
    let bestScore = -1;
    for (let i = 0; i < rest.length; i++) {
      let sc = 0;
      for (const p of placed) sc += sharedLinks(p, rest[i]).length * 10;
      sc += (rest[i].w * rest[i].h) / 4000;
      if (sc > bestScore) { bestScore = sc; bestI = i; }
    }
    const c = rest.splice(bestI, 1)[0];
    const cands = [];
    const ebW = c.w + c.laneL + c.laneR;
    const ebH = c.h + c.laneB + c.laneT;
    const before = unionBoxes(placed.map((p) => p.eb));
    const areaBefore = boxW(before) * boxH(before);
    const costOf = (eb) => {
      const u = unionBoxes([...placed.map((p) => p.eb), eb]);
      const uw = boxW(u), uh = boxH(u);
      let cost = (uw * uh - areaBefore) / 60;
      cost += (uw + uh) * 0.15;
      cost += Math.abs(uw - 1.55 * uh) * 0.8;
      cost += Math.max(0, uh - (coreH + 24)) * 90 + Math.max(0, uw - W_TARGET) * 30;
      return { cost, uw, uh };
    };
    const tryEb = (ex, ey) => {
      if (!Number.isFinite(ex) || !Number.isFinite(ey)) return;
      const eb = { minX: ex, maxX: ex + ebW, minY: ey, maxY: ey + ebH };
      for (const p of placed) if (boxesOverlap(eb, p.eb, MIN_GAP)) return;
      if (Math.abs(ex + ebW / 2) > MAX_SPREAD || Math.abs(ey + ebH / 2) > MAX_SPREAD) return;
      const bx = ex + c.laneL, by = ey + c.laneB;
      let { cost } = costOf(eb);
      let aligned = 0;
      for (const p of placed) {
        for (const link of sharedLinks(p, c)) {
          const pp = pinPos(p, link.aPin);
          const o = rotateOffset(Number(link.bPin.x) || 0, Number(link.bPin.y) || 0, c.rot || 0);
          const cp = { x: bx - c.bb.minX + o[0], y: by - c.bb.minY + o[1] };
          const d = Math.abs(pp.x - cp.x) + Math.abs(pp.y - cp.y);
          cost += Math.min(d, 220) * 0.10;
          if (d < 30) aligned++;
        }
      }
      cost -= aligned * 6;
      cands.push({ bx, by, cost });
    };
    const xs = new Set([-c.laneL]);
    for (const p of placed) {
      xs.add(p.eb.minX);
      xs.add(p.eb.maxX - ebW);
      xs.add(p.eb.maxX + MIN_GAP);
      xs.add(p.eb.minX - MIN_GAP - ebW);
    }
    const lowest = placed.reduce((m, p) => Math.min(m, p.eb.minY), 0);
    for (const ex of xs) {
      let ey = lowest - MIN_GAP - ebH;
      for (let iter = 0; iter < 40; iter++) {
        const eb = { minX: ex, maxX: ex + ebW, minY: ey, maxY: ey + ebH };
        const hit = placed.find((p) => boxesOverlap(eb, p.eb, MIN_GAP));
        if (!hit) break;
        ey = hit.eb.maxY + MIN_GAP;
      }
      tryEb(ex, ey);
      for (const p of placed) {
        tryEb(ex, p.eb.minY);
        tryEb(ex, p.eb.maxY + MIN_GAP);
        tryEb(ex, p.eb.minY - MIN_GAP - ebH);
      }
    }
    for (const p of placed) {
      let near = null;
      for (const link of sharedLinks(p, c)) {
        const pp = pinPos(p, link.aPin);
        const o = rotateOffset(Number(link.bPin.x) || 0, Number(link.bPin.y) || 0, c.rot || 0);
        const d = Math.abs(pp.x - (p.bx - c.bb.minX + o[0])) + Math.abs(pp.y - (p.by - c.bb.minY + o[1]));
        if (!near || d < near.d) near = { pp, o, d };
      }
      if (near) {
        const relY = near.o[1] - c.bb.minY;
        const relX = near.o[0] - c.bb.minX;
        const by = near.pp.y - relY;
        const bx = near.pp.x - relX;
        tryEb(p.eb.maxX + MIN_GAP, by - c.laneB);
        tryEb(p.eb.minX - MIN_GAP - ebW, by - c.laneB);
        tryEb(bx - c.laneL, p.eb.maxY + MIN_GAP);
        tryEb(bx - c.laneL, p.eb.minY - MIN_GAP - ebH);
      }
    }
    cands.sort((a, z) => a.cost - z.cost);
    let best = cands[0];
    if (!best) {
      const u = unionBoxes(placed.map((p) => p.eb));
      best = { bx: u.maxX + MIN_GAP, by: u.minY };
      note('placement fallback for ' + c.designator);
    }
    c.bx = best.bx; c.by = best.by;
    c.eb = laneBox(c);
    placed.push(c);
  }
  // Snap so that every symbol pin lands on the 10 unit schematic grid (per axis).
  for (const c of items) {
    const xs = [], ys = [];
    for (const gp of (c.geom && c.geom.pins) || []) {
      const o = rotateOffset(Number(gp.x) || 0, Number(gp.y) || 0, c.rot || 0);
      xs.push(c.bx + o[0] - c.bb.minX);
      ys.push(c.by + o[1] - c.bb.minY);
    }
    if (!xs.length) continue;
    const dx = gridShift(xs, GRID, true);
    const dy = gridShift(ys, GRID, true);
    if (dx > 0.05 || dy > 0.05) {
      c.bx += dx;
      c.by += dy;
      c.eb = laneBox(c);
    }
  }
  b.placedOk = true;
}
for (const b of activeBlocks) placeBlock(b);

// ---------------------------------------------------------------------------
// 14. Orthogonal routing inside a block (A* on the 10 unit grid)
// ---------------------------------------------------------------------------
function gridIndex(v) { return Math.round(v / GRID); }
function gridValue(i) { return i * GRID; }
function cellKey(ix, iy) { return ix + ',' + iy; }
function makeRouter(block, labelBoxes, stubSegs) {
  const comps = block.components.map((c) => ({
    ref: c.designator,
    body: { minX: c.bx, maxX: c.bx + c.w, minY: c.by, maxY: c.by + c.h },
    lane: { minX: c.bx - c.laneL, maxX: c.bx + c.w + c.laneR, minY: c.by - c.laneB, maxY: c.by + c.h + c.laneT },
  }));
  const pins = new Map();
  const all = [];
  for (const c of block.components) {
    for (const gp of (c.geom && c.geom.pins) || []) {
      const p = pinPos(c, gp);
      const k = cellKey(gridIndex(p.x), gridIndex(p.y));
      if (!pins.has(k)) pins.set(k, c.designator);
      all.push({ k, ref: c.designator, x: p.x, y: p.y });
    }
  }
  // Grid cells occupied by a planned net-label stub.  A wire on another net
  // crossing such a cell would be a short, so the router must go around it.
  const stubCells = new Set();
  for (const s of (stubSegs || [])) {
    const x0 = gridIndex(Math.min(s.x1, s.x2)), x1 = gridIndex(Math.max(s.x1, s.x2));
    const y0 = gridIndex(Math.min(s.y1, s.y2)), y1 = gridIndex(Math.max(s.y1, s.y2));
    for (let ix = x0; ix <= x1; ix++) for (let iy = y0; iy <= y1; iy++) stubCells.add(cellKey(ix, iy));
  }
  const boxes = block.components.map(bodyBox).concat(labelBoxes || []);
  const u = unionBoxes(boxes);
  return {
    comps, pins, all,
    labelBoxes: (labelBoxes || []).filter(Boolean),
    stubCells,
    bounds: { minX: u.minX - 40, maxX: u.maxX + 40, minY: u.minY - 40, maxY: u.maxY + 40 },
    used: new Map(),
  };
}
function cellBlocked(r, ix, iy, netName, allowed) {
  const x = gridValue(ix), y = gridValue(iy);
  if (x < r.bounds.minX || x > r.bounds.maxX || y < r.bounds.minY || y > r.bounds.maxY) return true;
  if (allowed) return false;
  const k = cellKey(ix, iy);
  for (const c of r.comps) {
    if (x > c.body.minX - 2 && x < c.body.maxX + 2 && y > c.body.minY - 2 && y < c.body.maxY + 2) return true;
  }
  for (const lb of r.labelBoxes) {
    if (x > lb.minX - 1 && x < lb.maxX + 1 && y > lb.minY - 1 && y < lb.maxY + 1) return true;
  }
  if (r.stubCells.has(k)) return true;
  const usedNet = r.used.get(k);
  if (usedNet && !allowed) return true;
  return false;
}
function pointOnSegment(px, py, a, b, tol) {
  const t = tol == null ? 0.6 : tol;
  const x0 = Math.min(a.x, b.x), x1 = Math.max(a.x, b.x);
  const y0 = Math.min(a.y, b.y), y1 = Math.max(a.y, b.y);
  return px >= x0 - t && px <= x1 + t && py >= y0 - t && py <= y1 + t;
}
// A path must never run through a foreign pin: that would be a silent short.
function pathHitsForeignPin(r, path, endpointKeys) {
  for (let i = 0; i + 1 < path.length; i++) {
    for (const pin of r.all) {
      if (endpointKeys.has(pin.k)) continue;
      const px = pin.x, py = pin.y;
      if (pointOnSegment(px, py, path[i], path[i + 1], 0.6)) {
        if ((Math.abs(px - path[i].x) < 0.6 && Math.abs(py - path[i].y) < 0.6) || (Math.abs(px - path[i + 1].x) < 0.6 && Math.abs(py - path[i + 1].y) < 0.6)) continue;
        return { ref: pin.ref, x: px, y: py };
      }
    }
  }
  return null;
}
// Wires must not squat in the label lanes: a route that runs along a pin row
// leaves no room for the net labels (they used to fall back onto their pins).
// The penalty is only a cost, never a hard block, so a dense block can still
// route instead of failing every net.
const LANE_ROUTE_PENALTY = 30;
function lanePenalty(r, ix, iy) {
  const x = gridValue(ix), y = gridValue(iy);
  for (const c of r.comps) {
    if (x > c.lane.minX && x < c.lane.maxX && y > c.lane.minY && y < c.lane.maxY) {
      if (!(x > c.body.minX && x < c.body.maxX && y > c.body.minY && y < c.body.maxY)) return LANE_ROUTE_PENALTY;
    }
  }
  return 0;
}
function astar(r, netName, from, to) {
  const dbg = { expanded: 0, startOk: true, endOk: true, neighbours: [] };
  const sx = gridIndex(from.x), sy = gridIndex(from.y);
  const tx = gridIndex(to.x), ty = gridIndex(to.y);
  const allow = new Set([cellKey(sx, sy), cellKey(tx, ty)]);
  if (sx === tx && sy === ty) return { path: [from], dbg };
  const open = [];
  const push = (node) => {
    open.push(node);
    let i = open.length - 1;
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (open[parent].f <= open[i].f) break;
      const tmp = open[parent]; open[parent] = open[i]; open[i] = tmp; i = parent;
    }
  };
  const pop = () => {
    const top = open[0];
    const last = open.pop();
    if (open.length && last) {
      open[0] = last;
      let i = 0;
      for (;;) {
        const l = i * 2 + 1, rr = l + 1;
        let m = i;
        if (l < open.length && open[l].f < open[m].f) m = l;
        if (rr < open.length && open[rr].f < open[m].f) m = rr;
        if (m === i) break;
        const tmp = open[m]; open[m] = open[i]; open[i] = tmp; i = m;
      }
    }
    return top;
  };
  const best = new Map();
  push({ x: sx, y: sy, dir: -1, g: 0, f: Math.abs(tx - sx) + Math.abs(ty - sy), prev: null });
  best.set(cellKey(sx, sy) + '|' + (-1), 0);
  const dirs = [[1, 0], [-1, 0], [0, 1], [0, -1]];
  let guard = 0;
  while (open.length && guard++ < 20000) {
    const cur = pop();
    if (cur.x === tx && cur.y === ty) {
      const pts = [];
      let n = cur;
      while (n) { pts.push({ x: gridValue(n.x), y: gridValue(n.y) }); n = n.prev; }
      pts.reverse();
      dbg.expanded = guard;
      return { path: simplifyPath(pts), dbg };
    }
    for (let d = 0; d < 4; d++) {
      const nx = cur.x + dirs[d][0], ny = cur.y + dirs[d][1];
      if (nx < gridIndex(r.bounds.minX) || nx > gridIndex(r.bounds.maxX)) continue;
      if (ny < gridIndex(r.bounds.minY) || ny > gridIndex(r.bounds.maxY)) continue;
      const isEnd = (nx === tx && ny === ty);
      if (cellBlocked(r, nx, ny, netName, isEnd || (nx === sx && ny === sy))) continue;
      const step = 1 + lanePenalty(r, nx, ny) + ((cur.dir !== -1 && cur.dir !== d) ? 2 : 0);
      const g = cur.g + step;
      const key = cellKey(nx, ny) + '|' + d;
      if (best.has(key) && best.get(key) <= g) continue;
      best.set(key, g);
      push({ x: nx, y: ny, dir: d, g, f: g + Math.abs(tx - nx) + Math.abs(ty - ny), prev: cur });
    }
  }
  dbg.expanded = guard;
  for (const [dx, dy] of dirs) {
    const nx = sx + dx, ny = sy + dy;
    dbg.neighbours.push({ dx, dy, blocked: cellBlocked(r, nx, ny, netName, false), pin: r.pins.get(cellKey(nx, ny)) || null });
  }
  return { path: null, dbg };
}
function simplifyPath(pts) {
  if (pts.length < 3) return pts;
  const out = [pts[0]];
  for (let i = 1; i < pts.length - 1; i++) {
    const a = out[out.length - 1], b = pts[i], c = pts[i + 1];
    const collinear = (Math.abs(a.x - b.x) < EPS && Math.abs(b.x - c.x) < EPS) || (Math.abs(a.y - b.y) < EPS && Math.abs(b.y - c.y) < EPS);
    if (!collinear) out.push(b);
  }
  out.push(pts[pts.length - 1]);
  return out;
}
function markPath(r, pts) {
  for (let i = 0; i + 1 < pts.length; i++) {
    const a = pts[i], b = pts[i + 1];
    const dx = Math.sign(b.x - a.x), dy = Math.sign(b.y - a.y);
    let x = gridIndex(a.x), y = gridIndex(a.y);
    const ex = gridIndex(b.x), ey = gridIndex(b.y);
    let guard = 0;
    while ((x !== ex || y !== ey) && guard++ < 400) {
      r.used.set(cellKey(x, y), true);
      x += dx; y += dy;
    }
    r.used.set(cellKey(ex, ey), true);
  }
}

// ---------------------------------------------------------------------------
// 15. Connectivity plan, phase A: classify every signal net by block.
//   A net stays inside one block  -> it may be wired directly.
//   Otherwise (single leg, or spans blocks) -> it gets net labels.
// The actual label planning happens *before* routing (phase B) so wires have
// to route around the label lanes; the old "route first" order let a wire squat
// in a pin's label lane and pushed every label back onto its pin.
// ---------------------------------------------------------------------------
const connectivityPlan = { directNets: [], localBranches: 0, failedRoutes: [], labelConflicts: [], wires: 0, labels: 0 };
for (const b of activeBlocks) {
  b.wirePaths = [];
  b.labels = [];
  b.definiteLabelLegs = [];
  b.extraLabelLegs = [];
  b.directGroups = [];
  for (const [name, legs] of netLegs) {
    if (isPowerNet(name) || isGroundNet(name)) continue;
    const group = legs.filter((l) => l.component.block === b.key);
    if (!group.length) continue;
    if (group.length < 2 || group.length !== legs.length) {
      // A net that spans blocks uses net labels only: mixing a named wire with
      // same-named labels on one net triggers the EDA ONENETNAME rule.
      for (const leg of group) b.definiteLabelLegs.push(leg);
      continue;
    }
    b.directGroups.push({ net: name, group });
  }
}


// ---------------------------------------------------------------------------
// 16. Net-label planning: horizontal on left/right pins, vertical on top /
//     bottom pins, pushed outward (grid multiples only) until collision free.
//     Called twice per block: once for the certain labels before routing, once
//     for legs that could not be routed.
// ---------------------------------------------------------------------------
const FLAG_BOX = 22;
// A power/ground flag is not centred on its pin: the ground glyph hangs below
// the pin and the power glyph rises above it.  Reserve the measured envelope
// symmetrically so a flag can never fall outside the frame that sized itself
// from this content box.
const FLAG_HALF_W = 12;
const FLAG_EXTENT = 22;
function planBlockLabels(b, legs) {
  const pending = (legs || []).filter(Boolean);
  if (!pending.length) {
    b.stubSegs = [];
    for (const l of b.labels) {
      if (!l.stub) continue;
      for (let k = 0; k + 1 < l.stub.length; k++) b.stubSegs.push({ x1: l.stub[k].x, y1: l.stub[k].y, x2: l.stub[k + 1].x, y2: l.stub[k + 1].y });
    }
    b.labelMinDistance = b.labels.length ? Math.min(...b.labels.map((l) => (l.dist || 0))) : null;
    b.labelsAtPin = b.labels.filter((l) => !l.dist || l.overlap).length;
    return;
  }
  const placedBoxes = [];
  const flags = [];
  const wireSegs = [];
  const stubSegs = [];
  for (const l of b.labels) {
    placedBoxes.push(l.box);
    if (l.stub) for (let k = 0; k + 1 < l.stub.length; k++) stubSegs.push({ x1: l.stub[k].x, y1: l.stub[k].y, x2: l.stub[k + 1].x, y2: l.stub[k + 1].y });
  }
  for (const w of b.wirePaths) {
    for (let i = 0; i + 1 < w.pts.length; i++) wireSegs.push({ x1: w.pts[i].x, y1: w.pts[i].y, x2: w.pts[i + 1].x, y2: w.pts[i + 1].y });
  }
  for (const [name, lgs] of netLegs) {
    if (!isPowerNet(name) && !isGroundNet(name)) continue;
    for (const leg of lgs) {
      if (leg.component.block !== b.key) continue;
      const p = pinPos(leg.component, leg.geomPin);
      flags.push({ minX: p.x - FLAG_HALF_W, maxX: p.x + FLAG_HALF_W, minY: p.y - FLAG_EXTENT, maxY: p.y + FLAG_EXTENT });
    }
  }
  const bodies = b.components.map((c) => ({ box: { minX: c.bx - 3, maxX: c.bx + c.w + 3, minY: c.by - 3, maxY: c.by + c.h + 3 }, inst: c }));
  const pinPoints = [];
  for (const c of b.components) for (const gp of (c.geom && c.geom.pins) || []) pinPoints.push(pinPos(c, gp));
  const segHitsBox = (s, box, pad) => {
    const p = pad == null ? 2 : pad;
    const x0 = Math.min(s.x1, s.x2), x1 = Math.max(s.x1, s.x2);
    const y0 = Math.min(s.y1, s.y2), y1 = Math.max(s.y1, s.y2);
    return !(x1 < box.minX - p || x0 > box.maxX + p || y1 < box.minY - p || y0 > box.maxY + p);
  };
  const sortedLegs = pending.slice().sort((x, y) => {
    const sx = pinSideOf(x.component, x.geomPin), sy = pinSideOf(y.component, y.geomPin);
    const px = pinPos(x.component, x.geomPin), py = pinPos(y.component, y.geomPin);
    return String(sx).localeCompare(String(sy)) || py.y - px.y || px.x - py.x;
  });
  const pointOnSeg = (p, s, tol) => {
    const t = tol == null ? 0.5 : tol;
    const inX = p.x >= Math.min(s.x1, s.x2) - t && p.x <= Math.max(s.x1, s.x2) + t;
    const inY = p.y >= Math.min(s.y1, s.y2) - t && p.y <= Math.max(s.y1, s.y2) + t;
    if (!inX || !inY) return false;
    if (Math.abs(s.x1 - s.x2) < 0.5) return Math.abs(p.x - s.x1) <= t;
    if (Math.abs(s.y1 - s.y2) < 0.5) return Math.abs(p.y - s.y1) <= t;
    return false;
  };
  const segTouch = (a, b) => pointOnSeg({ x: a.x1, y: a.y1 }, b) || pointOnSeg({ x: a.x2, y: a.y2 }, b)
    || pointOnSeg({ x: b.x1, y: b.y1 }, a) || pointOnSeg({ x: b.x2, y: b.y2 }, a);
  for (const leg of sortedLegs) {
    const c = leg.component;
    const side = pinSideOf(c, leg.geomPin);
    const pin = pinPos(c, leg.geomPin);
    const rot = side === 'left' ? 180 : side === 'top' ? 90 : side === 'bottom' ? 270 : 0;
    // The EDA draws a net label's text from its anchor along the text baseline.
    // For a left-side pin the anchor sits left of the pin, so the default
    // (rotation 0) text grows back over the symbol's pin names.  Mirroring the
    // label keeps it upright but makes the text grow away from the symbol.
    const labelRotation = (side === 'left' || side === 'right') ? 0 : rot;
    const mirror = side === 'left';
    const dirX = side === 'left' ? -1 : side === 'right' ? 1 : 0;
    const dirY = side === 'top' ? 1 : side === 'bottom' ? -1 : 0;
    let placed = null;
    const reject = { placed: 0, body: 0, flag: 0, wire: 0, stub: 0, anchor_stub: 0, pin: 0, stub_body: 0, stub_pin: 0, stub_wire: 0, stub_stub: 0 };
    // Try a readable outward offset before parking the label on the pin.  The
    // stub leaves the pin *outward* first and only then slides parallel to the
    // pin row: sliding at the pin itself crosses the neighbouring pins of a
    // dense row, which is why every label there used to fall back onto its pin.
    const DISTS = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 120, 140, 160, 180, 200, 220, 240, 260];
    const LATS = [0, 10, -10, 20, -20, 30, -30, 40, -40, 50, -50, 60, -60, 80, -80, 100, -100, 120, -120];
    // Straight stubs first: a label row on adjacent pins then fans out by
    // distance only, so no two stubs can meet at a corner.  Lateral offsets are
    // only used when every straight distance is blocked.
    for (const lat of LATS) {
      for (const dist of DISTS) {
        const out = { x: pin.x + dirX * dist, y: pin.y + dirY * dist };
        const anchor = { x: out.x + (dirY !== 0 ? lat : 0), y: out.y + (dirX !== 0 ? lat : 0) };
        const box = labelBox(anchor.x, anchor.y, leg.net, rot);
        if (placedBoxes.some((pb) => boxesOverlap(box, pb, 1))) { reject.placed++; continue; }
        if (bodies.some((e) => e.inst !== c && boxesOverlap(box, e.box, 0))) { reject.body++; continue; }
        if (flags.some((f) => boxesOverlap(box, f, 1))) { reject.flag++; continue; }
        if (wireSegs.some((sg) => segHitsBox(sg, box, 2))) { reject.wire++; continue; }
        if (stubSegs.some((sg) => segHitsBox(sg, box, 0))) { reject.stub++; continue; }
        if (stubSegs.some((sg) => pointOnSeg(anchor, sg))) { reject.anchor_stub++; continue; }
        const ownPin = { x: pin.x, y: pin.y };
        let hitsPin = false;
        for (const pp of pinPoints) {
          if (Math.abs(pp.x - ownPin.x) < 0.5 && Math.abs(pp.y - ownPin.y) < 0.5) continue;
          if (pp.x > box.minX - 1 && pp.x < box.maxX + 1 && pp.y > box.minY - 1 && pp.y < box.maxY + 1) { hitsPin = true; break; }
        }
        if (hitsPin) { reject.pin++; continue; }
        const pts = lat === 0 ? [pin, anchor] : [pin, out, anchor];
        let bad = '';
        for (let k = 0; k + 1 < pts.length; k++) {
          const seg = { x1: pts[k].x, y1: pts[k].y, x2: pts[k + 1].x, y2: pts[k + 1].y };
          const segBox = { minX: Math.min(seg.x1, seg.x2), maxX: Math.max(seg.x1, seg.x2), minY: Math.min(seg.y1, seg.y2), maxY: Math.max(seg.y1, seg.y2) };
          if (bodies.some((e) => e.inst !== c && boxesOverlap(segBox, e.box, 2))) { bad = 'stub_body'; break; }
          for (const pp of pinPoints) {
            if (Math.abs(pp.x - ownPin.x) < 0.5 && Math.abs(pp.y - ownPin.y) < 0.5) continue;
            const onSeg = pointOnSeg(pp, seg, 1);
            if (onSeg) { bad = 'stub_pin'; break; }
          }
          if (bad) break;
          if (wireSegs.some((o) => boxesOverlap(segBox, { minX: Math.min(o.x1, o.x2), maxX: Math.max(o.x1, o.x2), minY: Math.min(o.y1, o.y2), maxY: Math.max(o.y1, o.y2) }, 2))) { bad = 'stub_wire'; break; }
          if (stubSegs.some((o) => segTouch(seg, o))) { bad = 'stub_stub'; break; }
        }
        if (bad) { reject[bad]++; continue; }
        placed = { leg, anchor, rotation: rot, labelRotation, mirror, side, box, dist, lat, stub: pts };
        break;
      }
      if (placed) break;
    }
    if (!placed) {
      const anchor = { x: pin.x, y: pin.y };
      const box = labelBox(anchor.x, anchor.y, leg.net, rot);
      placed = { leg, anchor, rotation: rot, labelRotation, mirror, side, box, dist: 0, lat: 0, stub: null, overlap: true, reject };
    }
    placedBoxes.push(placed.box);
    if (placed.stub) {
      for (let k = 0; k + 1 < placed.stub.length; k++) stubSegs.push({ x1: placed.stub[k].x, y1: placed.stub[k].y, x2: placed.stub[k + 1].x, y2: placed.stub[k + 1].y });
    }
    b.labels.push(placed);
  }
  b.stubSegs = stubSegs;
  b.laneBoxes = placedBoxes;
  b.labelMinDistance = b.labels.length ? Math.min(...b.labels.map((l) => (l.dist || 0))) : null;
  b.labelsAtPin = b.labels.filter((l) => !l.dist || l.overlap).length;
}

// Phase B: plan the certain labels first; their boxes and stubs become hard
// obstacles for the router so no wire can squat in a label lane.
for (const b of activeBlocks) planBlockLabels(b, b.definiteLabelLegs);

function legKey(leg) {
  return String(leg.component.designator || leg.component.ref) + '|' + String(leg.geomPin.pinNumber || '');
}
function resetBlockConnectivity(b) {
  connectivityPlan.directNets = connectivityPlan.directNets.filter((d) => d.block !== b.key);
  connectivityPlan.failedRoutes = connectivityPlan.failedRoutes.filter((f) => f.block !== b.key);
  connectivityPlan.localBranches = connectivityPlan.directNets.reduce((a, d) => a + (d.edges || 0), 0);
}
// Phase C: route the unlabeled legs of every same-block net around the planned
// labels.  Any leg that could not be wired is collected for a label pass.
function routeBlockGroups(b, excluded) {
  b.wirePaths = [];
  b.extraLabelLegs = [];
  b.ctx = makeRouter(b, b.labels.map((l) => l.box), b.stubSegs);
  const ptsOf = (l) => pinPos(l.component, l.geomPin);
  for (const { net, group } of b.directGroups) {
    const live = group.filter((l) => !excluded.has(legKey(l)));
    if (live.length < 2) {
      for (const l of live) b.extraLabelLegs.push(l);
      continue;
    }
    const edges = [];
    for (let i = 0; i < live.length; i++) {
      for (let j = i + 1; j < live.length; j++) {
        const a = ptsOf(live[i]), c = ptsOf(live[j]);
        edges.push({ i, j, d: Math.abs(a.x - c.x) + Math.abs(a.y - c.y) });
      }
    }
    edges.sort((x, y) => x.d - y.d);
    const parent = live.map((_, i) => i);
    const find = (i) => { while (parent[i] !== i) { parent[i] = parent[parent[i]]; i = parent[i]; } return i; };
    const routedLegs = new Set();
    let routedEdges = 0;
    for (const e of edges) {
      const ri = find(e.i), rj = find(e.j);
      if (ri === rj) continue;
      parent[ri] = rj;
      const a = live[e.i], c = live[e.j];
      const res = astar(b.ctx, net, ptsOf(a), ptsOf(c));
      let path = res && res.path;
      if (path) {
        const pa = ptsOf(a), pc = ptsOf(c);
        const endKeys = new Set([cellKey(gridIndex(pa.x), gridIndex(pa.y)), cellKey(gridIndex(pc.x), gridIndex(pc.y))]);
        const hit = pathHitsForeignPin(b.ctx, path, endKeys);
        if (hit) {
          path = null;
          note('route rejected (foreign pin) ' + net + ' :: ' + hit.ref + ' @ ' + hit.x + ',' + hit.y);
        }
      }
      if (!path) {
        connectivityPlan.failedRoutes.push({ net, block: b.key, legs: [a.ref + '.' + a.geomPin.pinNumber, c.ref + '.' + c.geomPin.pinNumber], reason: 'no orthogonal path without crossing another net', from: ptsOf(a), to: ptsOf(c), dbg: (res && res.dbg) || null });
        continue;
      }
      markPath(b.ctx, path);
      b.wirePaths.push({ net, pts: path });
      routedEdges++;
      routedLegs.add(a.designator || a.ref);
      routedLegs.add(c.designator || c.ref);
    }
    for (const leg of live) {
      if (routedLegs.has(leg.designator || leg.ref) || routedLegs.has(leg.ref)) continue;
      b.extraLabelLegs.push(leg);
    }
    if (routedEdges) {
      connectivityPlan.directNets.push({ net, block: b.key, edges: routedEdges, legs: live.map((l) => l.ref + '.' + l.geomPin.pinNumber) });
      connectivityPlan.localBranches += routedEdges;
    }
  }
}
for (const b of activeBlocks) routeBlockGroups(b, new Set());

// Phase D: legs that could not be wired get labels after the wires exist (so
// their boxes avoid the real wire geometry instead of the old planned route).
for (const b of activeBlocks) planBlockLabels(b, b.extraLabelLegs);

// Phase E: rip-up repair.  A label can still be blocked by a wire of another
// net that was routed after the label pass.  Rip the block's wires, give those
// labels priority (plan them with no wires), then re-route around them.
for (let repair = 0; repair < 4; repair++) {
  const dirty = activeBlocks.filter((b) => b.labelsAtPin > 0);
  if (!dirty.length) break;
  let improved = false;
  for (const b of dirty) {
    const before = b.labelsAtPin;
    const badLegs = b.labels.filter((l) => !l.dist || l.overlap).map((l) => l.leg);
    if (!badLegs.length) continue;
    b.labels = b.labels.filter((l) => l.dist && !l.overlap);
    // Rip the block's wires *before* re-planning the blocked labels: the old
    // routes are exactly what pushed those labels onto their pins.
    b.wirePaths = [];
    planBlockLabels(b, []);
    planBlockLabels(b, badLegs);
    resetBlockConnectivity(b);
    const excluded = new Set(b.labels.map((l) => legKey(l.leg)));
    routeBlockGroups(b, excluded);
    planBlockLabels(b, b.extraLabelLegs);
    if (b.labelsAtPin < before) improved = true;
  }
  if (!improved) break;
}
const directNetNames = [...new Set(connectivityPlan.directNets.map((d) => d.net))];

connectivityPlan.labelConflicts = activeBlocks.flatMap((b) => b.labels
  .filter((l) => !l.dist || l.overlap)
  .map((l) => ({
    net: l.leg.net, block: b.key, ref: l.leg.component.designator,
    pin: l.leg.geomPin.pinNumber, side: pinSideOf(l.leg.component, l.leg.geomPin),
    reject: l.reject || null, reason: 'no collision-free label slot',
  })));
connectivityPlan.labelMinDistance = activeBlocks.length
  ? Math.min(...activeBlocks.map((b) => (b.labelMinDistance == null ? 999 : b.labelMinDistance)))
  : null;
connectivityPlan.labelsAtPin = activeBlocks.reduce((a, b) => a + (b.labelsAtPin || 0), 0);

// ---------------------------------------------------------------------------
// 17. Page layout: frames hug the measured block content and are packed into a
//     regular two-column mosaic.  Nothing is stretched to fill the page: the
//     frame width is the measured content width plus a uniform padding (or the
//     measured title width when that is larger), the frame height is the
//     content height plus the in-frame title band and the same padding.  Blocks
//     are paired into rows by measured width/height, rows are bin-packed into
//     the smallest page count, and each page/row is centred.
// ---------------------------------------------------------------------------
for (const b of activeBlocks) {
  const boxes = [];
  for (const c of b.components) boxes.push(bodyBox(c));
  for (const l of b.labels) boxes.push(l.box);
  for (const w of b.wirePaths) for (const p of w.pts) boxes.push({ minX: p.x - 1, maxX: p.x + 1, minY: p.y - 1, maxY: p.y + 1 });
  for (const sg of (b.stubSegs || [])) boxes.push({ minX: Math.min(sg.x1, sg.x2) - 1, maxX: Math.max(sg.x1, sg.x2) + 1, minY: Math.min(sg.y1, sg.y2) - 1, maxY: Math.max(sg.y1, sg.y2) + 1 });
  for (const [name, legs] of netLegs) {
    if (!isPowerNet(name) && !isGroundNet(name)) continue;
    for (const leg of legs) {
      if (leg.component.block !== b.key) continue;
      const p = pinPos(leg.component, leg.geomPin);
      boxes.push({ minX: p.x - FLAG_HALF_W, maxX: p.x + FLAG_HALF_W, minY: p.y - FLAG_EXTENT, maxY: p.y + FLAG_EXTENT });
    }
  }
  b.content = unionBoxes(boxes);
  b.contentW = boxW(b.content);
  b.contentH = boxH(b.content);
  b.cw = Math.max(
    Math.ceil(b.contentW + 2 * BLOCK_PAD_X),
    Math.ceil(textWidthApprox(b.title, TITLE_FONT) + 2 * TITLE_PAD_X),
  );
  b.ch = Math.ceil(b.contentH + TITLE_BAND + 2 * BLOCK_PAD_Y);
}
const AREA = { x0: 30, y0: 190, x1: PAGE_W - 30, y1: PAGE_H - 30 };
const AREA_W = AREA.x1 - AREA.x0;
const AREA_H = AREA.y1 - AREA.y0;
const GUTTER = 26;
const orderIndex = (k) => { const i = BLOCK_ORDER.indexOf(k); return i < 0 ? 99 : i; };
const ordered = activeBlocks.slice().sort((a, b) => orderIndex(a.key) - orderIndex(b.key));

// Pair blocks into rows.  A row holds at most two blocks that really fit side
// by side; among the fitting partners the one that fills the row width while
// keeping similar heights wins.  No block names are involved.
function pairRows(list) {
  const pool = list.slice().sort((a, z) => z.ch - a.ch || z.cw - a.cw || orderIndex(a.key) - orderIndex(z.key));
  const rows = [];
  const used = new Set();
  for (const b of pool) {
    if (used.has(b.key)) continue;
    let best = null;
    for (const c of pool) {
      if (c === b || used.has(c.key)) continue;
      const width = b.cw + GUTTER + c.cw;
      if (width > AREA_W) continue;
      const score = width - 0.5 * Math.abs(b.ch - c.ch);
      if (!best || score > best.score) best = { c, score };
    }
    if (best) {
      used.add(b.key); used.add(best.c.key);
      rows.push({ blocks: [b, best.c] });
    } else {
      used.add(b.key);
      rows.push({ blocks: [b] });
    }
  }
  for (const r of rows) {
    r.w = r.blocks.reduce((a, b) => a + b.cw, 0) + (r.blocks.length - 1) * GUTTER;
    r.h = Math.max(...r.blocks.map((b) => b.ch));
  }
  return rows;
}
function packRows(rows, pageCount) {
  const bins = Array.from({ length: pageCount }, () => ({ rows: [], height: 0 }));
  const pool = rows.slice().sort((a, b) => b.h - a.h || orderIndex(a.blocks[0].key) - orderIndex(b.blocks[0].key));
  for (const r of pool) {
    let best = bins[0];
    for (const bin of bins) if (bin.height < best.height) best = bin;
    best.rows.push(r);
    best.height += r.h + (best.rows.length > 1 ? GUTTER : 0);
  }
  return bins;
}
const rows = pairRows(ordered);
const totalFrameArea = ordered.reduce((a, b) => a + b.cw * b.ch, 0);
const pageEstimate = Math.max(1, Math.ceil(totalFrameArea / (AREA_W * AREA_H * 0.62)));
let pageCount = Math.min(rows.length, pageEstimate);
let bins = null;
for (let p = Math.max(1, pageCount); p <= Math.max(pageCount, Math.min(rows.length, pageCount + 3)); p++) {
  const test = packRows(rows, p);
  if (test.every((bin) => bin.height <= AREA_H)) { bins = test; pageCount = p; break; }
}
if (!bins) {
  bins = rows.map((r) => ({ rows: [r], height: r.h }));
  pageCount = bins.length;
}
const pageLayouts = bins.map((bin) => {
  const pageRows = bin.rows.slice().sort((a, b) => orderIndex(a.blocks[0].key) - orderIndex(b.blocks[0].key));
  const totalH = pageRows.reduce((a, r) => a + r.h, 0) + Math.max(0, pageRows.length - 1) * GUTTER;
  let cursor = Math.round(AREA.y1 - Math.max(0, (AREA_H - totalH) / 2));
  const frames = [];
  for (const r of pageRows) {
    const rowTop = cursor;
    cursor -= r.h + GUTTER;
    let left = Math.round(AREA.x0 + Math.max(0, (AREA_W - r.w) / 2));
    const rowBlocks = r.blocks.slice().sort((a, b) => orderIndex(a.key) - orderIndex(b.key));
    for (const b of rowBlocks) {
      frames.push({
        block: b,
        minX: left, maxX: left + b.cw,
        minY: rowTop - b.ch, maxY: rowTop,
        width: b.cw, height: b.ch,
      });
      left += b.cw + GUTTER;
    }
  }
  return { rows: pageRows, frames };
});
const usedPages = pageLayouts;

if (meta.layout_only) {
  return {
    ok: true,
    layoutOnly: true,
    blocks: activeBlocks.map((b) => ({
      key: b.key, cw: b.cw, ch: b.ch, content: b.content,
      comps: b.components.map((c) => ({
        ref: c.designator, bx: c.bx, by: c.by, w: c.w, h: c.h, bb: c.bb,
        laneL: c.laneL, laneR: c.laneR, laneT: c.laneT, laneB: c.laneB, eb: c.eb, rot: c.rot,
        pins: ((c.geom && c.geom.pins) || []).map((gp) => ({
          n: String(gp.pinNumber || ''), name: String(gp.pinName || ''),
          side: pinSideOf(c, gp), pos: pinPos(c, gp),
          net: c.pinNets.get(String(gp.pinNumber || '')) || '',
        })),
      })),
      labels: b.labels.map((l) => ({
        net: l.leg.net, ref: l.leg.component.designator, pin: l.leg.geomPin.pinNumber,
        side: pinSideOf(l.leg.component, l.leg.geomPin),
        anchor: l.anchor, box: l.box, rot: l.rotation, dist: l.dist, lat: l.lat,
        stub: l.stub, overlap: !!l.overlap, reject: l.reject || null,
      })),
      labelsAtPin: b.labelsAtPin,
      wires: b.wirePaths.map((w) => ({ net: w.net, pts: w.pts })),
    })),
    pages: pageLayouts.map((p) => p.frames.map((f) => ({ key: f.block.key, minX: f.minX, minY: f.minY, width: f.width, height: f.height }))),
    direct: connectivityPlan.directNets.length, failedRoutes: connectivityPlan.failedRoutes,
    labels: activeBlocks.map((b) => b.labels.length),
    labelConflicts: connectivityPlan.labelConflicts,
    labelsAtPin: connectivityPlan.labelsAtPin,
    unresolved,
    missing,
    unitPlans,
    log,
  };
}

// ---------------------------------------------------------------------------
// 18. Create the schematic, pages, title blocks and block frames
// ---------------------------------------------------------------------------
const schTitle = safeName(meta.title, 'BoardBlocks');
// Drop the fixture's blank schematic(s).  Keeping them would leave an extra
// "Schematic1" page in the document tree and can make the new document name
// ambiguous.
try {
  const old = await eda.dmt_Schematic.getAllSchematicsInfo();
  for (const s of (old || [])) {
    try { await eda.dmt_Schematic.deleteSchematic(s.uuid); } catch (e) { note('fixture schematic delete failed: ' + e); }
  }
  await eda.dmt_Project.waitForReady(boardUuid, 120000).catch(() => null);
} catch (e) { note('fixture schematic cleanup failed: ' + e); }
// createSchematic(boardName) attaches the new schematic to the real board; the
// title block's board cell is derived from that association.
let schUuid = await eda.dmt_Schematic.createSchematic(String(meta.board_name || ''));
if (!schUuid) note('createSchematic(board) returned null; retrying without board');
if (!schUuid) schUuid = await eda.dmt_Schematic.createSchematic();
if (!schUuid) throw new Error('no schematic');
await eda.dmt_Project.waitForReady(schUuid, 120000);
async function schematicInfoStable(uuid, minPages) {
  let last = null;
  for (let i = 0; i < 80; i++) {
    try { last = await eda.dmt_Schematic.getSchematicInfo(uuid); } catch (e) { last = null; }
    if (last && last.page && last.page.length >= (minPages || 1)) return last;
    await sleep(200);
  }
  return last;
}
let schInfo = await schematicInfoStable(schUuid, 1);
if (!schInfo || !schInfo.page || !schInfo.page.length) throw new Error('schematic has no page');
const pageUuidList = [schInfo.page[0].uuid];
for (let i = 1; i < usedPages.length; i++) {
  const u = await eda.dmt_Schematic.createSchematicPage(schUuid);
  if (!u) throw new Error('cannot create page ' + (i + 1));
  pageUuidList.push(u);
}
await eda.dmt_Project.waitForReady(schUuid, 120000);
schInfo = await schematicInfoStable(schUuid, usedPages.length);
if (!schInfo || !schInfo.page || schInfo.page.length < usedPages.length) throw new Error('schematic pages did not settle');
// modifySchematicName is asynchronous: the readback can stay "Schematic2" for
// a tick.  Poll until the document tree really reports the new name.
async function renameSchematicTo(uuid, wanted) {
  for (let attempt = 0; attempt < 6; attempt++) {
    try { await eda.dmt_Schematic.modifySchematicName(uuid, wanted); } catch (e) { note('schematic rename failed: ' + e); }
    await eda.dmt_Project.waitForReady(uuid, 120000).catch(() => null);
    for (let i = 0; i < 30; i++) {
      const si = await eda.dmt_Schematic.getSchematicInfo(uuid);
      if (si && si.name === wanted) return true;
      await sleep(200);
    }
  }
  return false;
}
const schematicNameResolved = await renameSchematicTo(schUuid, schTitle);
schInfo = (await eda.dmt_Schematic.getSchematicInfo(schUuid)) || schInfo;
note('schematic name is now: ' + String((schInfo || {}).name));
const pageNameOf = (pi) => {
  const keys = usedPages[pi].frames.flat().map((f) => f.block.key);
  // keep the page name inside the title block cell (it is also the export suffix)
  const short = keys.slice(0, 2).join('-');
  const base = ('P' + (pi + 1) + '-' + short).replace(/[^A-Za-z0-9_-]+/g, '-');
  return base.length > 20 ? base.slice(0, 20) : base;
};
const pageNames = usedPages.map((_, i) => pageNameOf(i));
const pageResults = [];
const titleBlocks = [];
const titleBlockReadback = [];
const infoPanels = [];
const frameRects = [];
const framePlan = [];
const frameReadback = [];
const frameTitles = [];
const totalPages = usedPages.length;

for (let pi = 0; pi < usedPages.length; pi++) {
  const lay = usedPages[pi];
  const uuid = pageUuidList[pi];
  const name = pageNames[pi];
  const tab = await eda.dmt_EditorControl.openDocument(uuid);
  if (!tab || !(await eda.dmt_EditorControl.waitForDocumentReady(tab))) throw new Error('page not ready: ' + name);
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 });
  try { await eda.dmt_Schematic.modifySchematicPageName(uuid, name); } catch (e) { note('page rename failed: ' + e); }
  // Page rename is async too; the title block's @Page Name is derived from it.
  for (let i = 0; i < 30; i++) {
    const pcheck = await eda.dmt_Schematic.getSchematicPageInfo(uuid);
    if (pcheck && pcheck.name === name) break;
    await sleep(150);
  }

  const title = String(meta.title || 'BoardBlocks');
  const board = String(meta.board_name || 'MAIN BOARD');
  const version = String(meta.version || 'V1.0');
  const versionShort = 'V' + version.replace(/^v/i, '').split('-')[0].split('.').slice(0, 2).join('.');
  const tb = {};
  try {
    let pinfo = await eda.dmt_Schematic.getSchematicPageInfo(uuid);
    const keys = Object.keys((pinfo && pinfo.titleBlockData) || {});
    const put = (key, value, showTitle, showValue) => { if (keys.includes(key)) tb[key] = { showTitle: !!showTitle, showValue: !!showValue, value }; };
    put('Company', 'BoardBlocks', false, true);
    put('Version', versionShort, true, true);
    put('Part Number', String(meta.project_id || ''), false, true);
    put('Name', title, false, true);
    put('Description', String(meta.description || '').slice(0, 40), false, true);
    put('@Board Name', board, false, true);
    put('@Page Name', name, false, true);
    put('Drawed', 'BoardBlocks', false, true);
    if (Object.keys(tb).length) await eda.dmt_Schematic.modifySchematicPageTitleBlock(true, tb);
    await sleep(250);
    await eda.dmt_Project.waitForReady(uuid, 120000).catch(() => null);
    pinfo = await eda.dmt_Schematic.getSchematicPageInfo(uuid);
    const values = Object.fromEntries(Object.entries((pinfo && pinfo.titleBlockData) || {}).map(([k, v]) => [k, v && v.value]));
    titleBlocks.push({ page: name, title, board, version: versionShort, page_no: pi + 1, page_count: totalPages, keys, values });
    titleBlockReadback.push({ page: name, values, schematic_cell: values['@Schematic Name'] });
  } catch (e) {
    note('title block failed: ' + name + ' :: ' + e);
    titleBlocks.push({ page: name, title, board, version: versionShort, page_no: pi + 1, page_count: totalPages, error: String(e), values: {} });
    titleBlockReadback.push({ page: name, values: {}, error: String(e) });
  }

  const frames = lay.frames.flat();
  const rectById = async (id) => {
    try {
      const all = await eda.sch_PrimitiveRectangle.getAll();
      return (all || []).find((r) => r.getState_PrimitiveId() === id) || null;
    } catch (e) { return null; }
  };
  const rectMatches = (r, f) => r
    && Math.abs(Number(r.getState_TopLeftX()) - f.minX) <= 1
    && Math.abs(Number(r.getState_TopLeftY()) - f.maxY) <= 1
    && Math.abs(Number(r.getState_Width()) - f.width) <= 1
    && Math.abs(Number(r.getState_Height()) - f.height) <= 1;
  const createFrameWithReadback = async (f) => {
    for (let attempt = 0; attempt < 4; attempt++) {
      let rect = null;
      try {
        rect = await eda.sch_PrimitiveRectangle.create(f.minX, f.maxY, f.width, f.height, 0, 0, '#1F3864', 'none', 2, 0, 'None');
      } catch (e) { note('frame create failed: ' + f.block.key + ' attempt ' + attempt + ' :: ' + e); }
      const id = rect && rect.getState_PrimitiveId ? rect.getState_PrimitiveId() : null;
      try { if (rect && rect.done) await rect.done(); } catch (e) { note('frame done failed: ' + f.block.key + ' :: ' + e); }
      for (let i = 0; i < 16; i++) {
        let got = id ? await rectById(id) : null;
        if (!got) {
          // A retry may have committed the earlier rectangle; accept the same
          // geometry instead of creating a duplicate.
          try {
            const all = await eda.sch_PrimitiveRectangle.getAll();
            got = (all || []).find((r) => rectMatches(r, f)) || null;
          } catch (e) { got = null; }
        }
        if (got) {
          return {
            id: got.getState_PrimitiveId(),
            left: r1(Number(got.getState_TopLeftX())),
            top: r1(Number(got.getState_TopLeftY())),
            width: r1(Number(got.getState_Width())),
            height: r1(Number(got.getState_Height())),
          };
        }
        await sleep(125);
      }
      note('frame readback retry: ' + f.block.key + ' attempt ' + attempt);
    }
    return null;
  };
  const textBBox = async (id) => {
    if (!id) return null;
    try {
      const bb = await eda.sch_Primitive.getPrimitivesBBox([id]);
      if (!bb) return null;
      return {
        minX: Number(bb.minX), minY: Number(bb.minY),
        maxX: Number(bb.maxX), maxY: Number(bb.maxY),
      };
    } catch (e) { return null; }
  };
  // Create the block title, read its real bbox back and translate it so the
  // measured box is inside the frame with the requested padding.  The align
  // mode of the text API is not trusted: the measured bbox is authoritative.
  const placeFrameTitle = async (f) => {
    const rec = {
      page: name, key: f.block.key, text: f.block.title,
      font: TITLE_FONT, id: null, bbox: null, inside: false,
      adjusted: false, frame: { minX: r1(f.minX), minY: r1(f.minY), maxX: r1(f.maxX), maxY: r1(f.maxY) },
    };
    let text = null;
    try {
      const targetMinX = f.minX + TITLE_PAD_X;
      const targetMaxY = f.maxY - TITLE_PAD_TOP;
      text = await eda.sch_PrimitiveText.create(targetMinX, targetMaxY - TITLE_FONT, f.block.title, 0, '#1F3864', 'Arial', TITLE_FONT, true, false, false, 3);
      rec.id = text && text.getState_PrimitiveId ? text.getState_PrimitiveId() : null;
      try { if (text && text.done) await text.done(); } catch (e) { note('frame title done failed: ' + f.block.key + ' :: ' + e); }
      await sleep(120);
      let bb = await textBBox(rec.id);
      for (let attempt = 0; attempt < 4; attempt++) {
        if (!bb) break;
        const wantX = f.minX + TITLE_PAD_X;
        const wantMaxY = f.maxY - TITLE_PAD_TOP;
        const dx = wantX - bb.minX;
        const dy = wantMaxY - bb.maxY;
        if (Math.abs(dx) > 0.5 || Math.abs(dy) > 0.5) {
          try {
            await text.setState_X((text.getState_X ? text.getState_X() : wantX) + dx);
            await text.setState_Y((text.getState_Y ? text.getState_Y() : wantMaxY - TITLE_FONT) + dy);
            try { if (text.done) await text.done(); } catch (e) { note('frame title move commit failed: ' + f.block.key + ' :: ' + e); }
            await sleep(120);
            bb = await textBBox(rec.id);
            rec.adjusted = true;
          } catch (e) { note('frame title move failed: ' + f.block.key + ' :: ' + e); break; }
        }
        // A title wider than the frame is a layout bug, not a reason to hide
        // it: step the font down to the allowed minimum and retry.
        if (bb && bb.maxX > f.maxX - TITLE_MIN_PAD && rec.font > TITLE_FONT_MIN) {
          rec.font -= 1;
          try {
            await text.setState_FontSize(rec.font);
            await text.setState_X((text.getState_X ? text.getState_X() : wantX) + (wantX - bb.minX));
            await text.setState_Y(f.maxY - TITLE_PAD_TOP - rec.font);
            try { if (text.done) await text.done(); } catch (e) {}
            await sleep(120);
            bb = await textBBox(rec.id);
            rec.adjusted = true;
          } catch (e) { note('frame title resize failed: ' + f.block.key + ' :: ' + e); break; }
          continue;
        }
        break;
      }
      rec.bbox = bb;
      rec.inside = !!bb
        && bb.minX >= f.minX + TITLE_MIN_PAD && bb.maxX <= f.maxX - TITLE_MIN_PAD
        && bb.minY >= f.minY + TITLE_MIN_PAD && bb.maxY <= f.maxY - TITLE_MIN_PAD;
    } catch (e) { note('frame title failed: ' + f.block.key + ' :: ' + e); }
    frameTitles.push(rec);
    return rec;
  };
  for (const f of frames) {
    const plan = { page: name, key: f.block.key, left: r1(f.minX), top: r1(f.maxY), width: r1(f.width), height: r1(f.height) };
    framePlan.push(plan);
    const rb = await createFrameWithReadback(f);
    if (!rb) {
      note('FRAME_MISSING after retries: ' + name + ' / ' + f.block.key);
      continue;
    }
    frameRects.push({ page: name, key: f.block.key, rectId: rb.id, titleId: null, left: rb.left, top: rb.top, width: rb.width, height: rb.height });
    const titleRec = await placeFrameTitle(f);
    const last = frameRects[frameRects.length - 1];
    last.titleId = titleRec.id;
    last.title_bbox = titleRec.bbox;
    last.title_font = titleRec.font;
    last.title_inside = titleRec.inside;
  }
  try {
    const actualRects = await eda.sch_PrimitiveRectangle.getAll();
    for (const r of (actualRects || [])) {
      frameReadback.push({
        page: name,
        id: r.getState_PrimitiveId(),
        left: r1(Number(r.getState_TopLeftX())),
        top: r1(Number(r.getState_TopLeftY())),
        width: r1(Number(r.getState_Width())),
        height: r1(Number(r.getState_Height())),
      });
    }
  } catch (e) { note('frame readback failed: ' + name + ' :: ' + e); }
  // Page info panel in the free area left of the title block.
  try {
    const lines = [
      'BoardBlocks / ' + title,
      'Schematic: ' + (meta.title || ''),
      'Board: ' + board + '   Version: ' + versionShort,
      'Blocks: ' + frames.map((f) => f.block.key).join(', '),
      'Components (placed/units): ' + frames.reduce((a, f) => a + f.block.components.length, 0) + '   Nets: ' + netPins.size,
      'Page ' + (pi + 1) + ' / ' + totalPages + '   Generated by BoardBlocks (lceda-pro)',
    ];
    let y = AREA.y0 - 14;
    for (const line of lines) {
      await eda.sch_PrimitiveText.create(AREA.x0 + 6, y, String(line), 0, '#606060', 'Arial', 10, false, false, false, 3);
      y -= 14;
    }
    infoPanels.push({ page: name, lines });
  } catch (e) { note('info panel failed: ' + name + ' :: ' + e); }

  // Content offsets: centre the block content in the part of the frame below
  // the in-frame title band, grid aligned.
  for (const f of frames) {
    const b = f.block;
    const contentBottom = f.minY + BLOCK_PAD_Y;
    const contentTop = f.maxY - TITLE_BAND - BLOCK_PAD_Y;
    const availH = contentTop - contentBottom;
    b.ox = Math.round((f.minX + (f.width - boxW(b.content)) / 2 - b.content.minX) / GRID) * GRID;
    b.oy = Math.round((contentBottom + Math.max(0, (availH - boxH(b.content)) / 2) - b.content.minY) / GRID) * GRID;
    f.ox = b.ox; f.oy = b.oy;
  }
  pageResults.push({
    index: pi, name, uuid, layout: lay, frames,
    components: frames.flatMap((f) => f.block.components),
    title_block: titleBlocks[pi],
    title_readback: titleBlockReadback[pi],
    schematic_name: String((schInfo && schInfo.name) || ''),
    info: infoPanels[pi],
  });
}

// Place every instance.  The planned pin positions are verified afterwards.
const placedInstances = [];
for (const pr of pageResults) {
  await eda.dmt_EditorControl.openDocument(pr.uuid);
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 });
  for (const f of pr.frames) {
    for (const c of f.block.components) {
      c.page = pr.index; c.pageUuid = pr.uuid; c.blockKey = f.block.key;
      c.ox = f.ox; c.oy = f.oy;
      c.finalX = c.bx + f.ox;
      c.finalY = c.by + f.oy;
      const anchorX = c.finalX - c.bb.minX;
      const anchorY = c.finalY - c.bb.minY;
      c.anchorX = anchorX; c.anchorY = anchorY;
      try {
        const comp = await eda.sch_PrimitiveComponent.create(c.match, anchorX, anchorY, undefined, c.rot, false, true, true);
        c.primitiveId = comp.getState_PrimitiveId();
        try {
          const props = { designator: c.designator };
          if (c.supplierId) props.supplierId = c.supplierId;
          await eda.sch_PrimitiveComponent.modify(c.primitiveId, props);
        } catch (e) { note('annotate failed: ' + c.designator + ' :: ' + e); }
        const refreshed = await eda.sch_PrimitiveComponent.get(c.primitiveId);
        c.actualDesignator = refreshed ? refreshed.getState_Designator() : c.designator;
        const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
        c.pins = (pins || []).map((p) => ({ number: String(p.pinNumber || ''), name: String(p.pinName || ''), x: Number(p.x), y: Number(p.y) }));
        try { c.bbox = await eda.sch_Primitive.getPrimitivesBBox([c.primitiveId]); } catch (e) { c.bbox = null; }
        placedInstances.push(c);
      } catch (e) {
        note('placement failed: ' + c.designator + ' :: ' + e);
        missing.push({ ref: c.ref, designator: c.designator, mpn: c.mpn, category: c.category, package: c.package, kind: c.kind, reason: 'placement failed: ' + e, candidates: [] });
        c.failed = true;
      }
    }
    // Safety net for library symbols whose real primitive bbox is taller than
    // the geometry used to size the frame: if the placed content reaches into
    // the in-frame title band, shift the whole block down (labels/wires are
    // created later from f.oy, so they follow) instead of moving the title out
    // of the frame or hiding it.
    const titleRec = frameTitles.find((t) => t.page === pr.name && t.key === f.block.key);
    if (titleRec && titleRec.bbox) {
      const live = f.block.components.filter((c) => !c.failed && c.bbox).map((c) => c.bbox);
      const u = unionBoxes(live);
      if (u && boxesOverlap(u, titleRec.bbox, 1)) {
        let dy = titleRec.bbox.minY - 3 - u.maxY;
        dy = Math.floor(dy / GRID) * GRID;
        const lowest = f.minY + BLOCK_PAD_Y;
        if (u.minY + dy < lowest) dy = Math.floor((lowest - u.minY) / GRID) * GRID;
        if (dy < 0) {
          let moved = 0;
          for (const c of f.block.components) {
            if (c.failed || !c.primitiveId) continue;
            try {
              await eda.sch_PrimitiveComponent.modify(c.primitiveId, { x: c.anchorX, y: c.anchorY + dy });
              c.anchorY += dy; c.finalY += dy;
              c.oy = (c.oy || 0) + dy;
              if (c.bbox) { c.bbox.minY += dy; c.bbox.maxY += dy; }
              for (const p of (c.pins || [])) p.y += dy;
              moved++;
            } catch (e) { note('title clearance move failed: ' + c.designator + ' :: ' + e); }
          }
          if (moved) {
            f.oy += dy;
            f.block.oy += dy;
            // The frame also has to grow downwards, otherwise the shifted
            // content (and its labels) would leave the frame.  Keep the top
            // fixed so the title stays where it was measured.
            const growBy = -dy;
            let minBottom = AREA.y0;
            for (const other of pr.frames) {
              if (other === f) continue;
              const overlapX = other.minX < f.maxX && other.maxX > f.minX;
              if (overlapX && other.maxY < f.maxY) minBottom = Math.max(minBottom, other.maxY + GUTTER);
            }
            const newHeight = Math.min(f.height + growBy, f.maxY - minBottom);
            if (newHeight > f.height + 0.5) {
              const rec = frameRects.find((r) => r.page === pr.name && r.key === f.block.key);
              if (rec && rec.rectId) {
                try {
                  await eda.sch_PrimitiveRectangle.modify(rec.rectId, { height: newHeight });
                  rec.height = newHeight;
                  f.height = newHeight;
                  f.minY = f.maxY - newHeight;
                  const planRec = framePlan.find((r) => r.page === pr.name && r.key === f.block.key);
                  if (planRec) planRec.height = newHeight;
                  const rb = frameReadback.find((r) => r.page === pr.name && r.id === rec.rectId);
                  if (rb) rb.height = newHeight;
                } catch (e) { note('frame growth failed: ' + f.block.key + ' :: ' + e); }
              }
            }
            note('title clearance: moved ' + f.block.key + ' by ' + dy + ' on ' + pr.name);
          }
        }
      }
    }
  }
}
await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 }).catch(() => null);

// Verify planned == real pin positions (wire endpoints must land on pins).
const actualPin = new Map();
for (const c of placedInstances) for (const p of (c.pins || [])) actualPin.set(c.designator + '|' + p.number, { x: p.x, y: p.y });
// Some category-matched symbols report a body/origin in geometry that is
// shifted from the primitive the EDA actually creates.  That makes every pin
// (and therefore every net label) land at a fixed offset.  If all pins share
// the same delta, move the component once so its real pins match the planned
// geometry used by the frame / label planner.
const pinCorrections = [];
for (const c of placedInstances) {
  const deltas = [];
  for (const gp of (c.geom && c.geom.pins) || []) {
    const real = actualPin.get(c.designator + '|' + String(gp.pinNumber || ''));
    if (!real) continue;
    const p = pinPos(c, gp);
    deltas.push({ dx: real.x - (p.x + (c.ox || 0)), dy: real.y - (p.y + (c.oy || 0)) });
  }
  if (!deltas.length) continue;
  const pick = (arr) => arr.slice().sort((a, b) => a - b)[Math.floor(arr.length / 2)];
  const dx = pick(deltas.map((d) => d.dx));
  const dy = pick(deltas.map((d) => d.dy));
  const consistent = deltas.every((d) => Math.abs(d.dx - dx) < 1 && Math.abs(d.dy - dy) < 1);
  if (!consistent || (Math.abs(dx) <= 0.5 && Math.abs(dy) <= 0.5)) continue;
  try {
    await eda.sch_PrimitiveComponent.modify(c.primitiveId, { x: c.anchorX + dx, y: c.anchorY + dy });
    c.anchorX += dx; c.anchorY += dy;
    c.finalX += dx; c.finalY += dy;
    if (c.bbox) { c.bbox.minX += dx; c.bbox.maxX += dx; c.bbox.minY += dy; c.bbox.maxY += dy; }
    for (const p of (c.pins || [])) { p.x += dx; p.y += dy; }
    for (const gp of (c.geom && c.geom.pins) || []) {
      const key = c.designator + '|' + String(gp.pinNumber || '');
      const real = actualPin.get(key);
      if (real) { real.x += dx; real.y += dy; }
    }
    pinCorrections.push({ ref: c.designator, dx: r1(dx), dy: r1(dy) });
    note('pin geometry correction: ' + c.designator + ' moved by ' + r1(dx) + ',' + r1(dy));
  } catch (e) { note('pin geometry correction failed: ' + c.designator + ' :: ' + e); }
}
// Re-measure the real primitive bbox after the pin correction and make the
// block content fit under the in-frame title band.  Some library symbols (a
// character LCD module, for example) draw attribute text above the body, so the
// geometry used to size the frame is smaller than the primitive the EDA really
// creates.  Shift the whole block (components plus the offset later used for
// labels / wires / flags) and grow the frame downwards when needed.
for (const pr of pageResults) {
  await eda.dmt_EditorControl.openDocument(pr.uuid);
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 }).catch(() => null);
  for (const f of pr.frames) {
    const comps = f.block.components.filter((c) => !c.failed && c.primitiveId);
    if (!comps.length) continue;
    let u = null;
    for (const c of comps) {
      try {
        const bb = await eda.sch_Primitive.getPrimitivesBBox([c.primitiveId]);
        if (bb) c.bbox = { minX: Number(bb.minX), minY: Number(bb.minY), maxX: Number(bb.maxX), maxY: Number(bb.maxY) };
      } catch (e) { note('content bbox readback failed: ' + c.designator + ' :: ' + e); }
      if (c.bbox) u = unionBoxes([u, c.bbox]);
    }
    if (!u) continue;
    const titleRec = frameTitles.find((t) => t.page === pr.name && t.key === f.block.key);
    const topLimit = titleRec && titleRec.bbox ? titleRec.bbox.minY - 3 : f.maxY - TITLE_BAND - TITLE_PAD_BOTTOM;
    const bottomLimit = f.minY + BLOCK_PAD_Y;
    const leftLimit = f.minX + BLOCK_PAD_X;
    const rightLimit = f.maxX - BLOCK_PAD_X;
    let dx = 0, dy = 0, growUp = 0;
    if (u.maxY > topLimit + 0.5) {
      // Prefer raising the frame top over shifting the content down: the extra
      // primitive height is usually attribute text above the body, and a
      // taller frame keeps the planned label/wire offsets untouched.  The
      // rectangle API cannot move its top, so recreate it at the new geometry.
      const need = Math.ceil((u.maxY - topLimit) / GRID) * GRID;
      let maxTop = AREA.y1;
      for (const other of pr.frames) {
        if (other === f) continue;
        const overlapX = other.minX < f.maxX && other.maxX > f.minX;
        if (overlapX && other.minY > f.maxY - 1) maxTop = Math.min(maxTop, other.minY - GUTTER);
      }
      const rec = frameRects.find((r) => r.page === pr.name && r.key === f.block.key);
      if (rec && rec.rectId && f.maxY + need <= maxTop + 0.5) {
        let newRect = null;
        try {
          newRect = await eda.sch_PrimitiveRectangle.create(f.minX, f.maxY + need, f.width, f.height + need, 0, 0, '#1F3864', 'none', 2, 0, 'None');
          if (newRect && newRect.done) await newRect.done();
        } catch (e) { note('content fit frame raise failed: ' + f.block.key + ' :: ' + e); }
        const newId = newRect && newRect.getState_PrimitiveId ? newRect.getState_PrimitiveId() : null;
        let committed = false;
        if (newId) {
          for (let i = 0; i < 16 && !committed; i++) {
            try {
              const all = await eda.sch_PrimitiveRectangle.getAll();
              committed = (all || []).some((r) => r.getState_PrimitiveId() === newId);
            } catch (e) { committed = false; }
            if (!committed) await sleep(125);
          }
        }
        if (newId && committed) {
          const oldId = rec.rectId;
          try { await eda.sch_PrimitiveRectangle.delete([oldId]); } catch (e) { note('content fit old frame delete failed: ' + f.block.key + ' :: ' + e); }
          growUp = need;
          rec.rectId = newId;
          rec.top = f.maxY + need;
          rec.width = f.width;
          rec.height = f.height + need;
          f.maxY += need;
          f.height += need;
          const planRec = framePlan.find((r) => r.page === pr.name && r.key === f.block.key);
          if (planRec) { planRec.top = f.maxY; planRec.height = f.height; planRec.width = f.width; }
          const rb = frameReadback.find((r) => r.page === pr.name && r.id === oldId);
          if (rb) { rb.id = newId; rb.top = f.maxY; rb.height = f.height; }
        } else if (newId) {
          try { await eda.sch_PrimitiveRectangle.delete([newId]); } catch (e) {}
        }
      }
      if (!growUp) dy = Math.floor((topLimit - u.maxY) / GRID) * GRID;
    }
    if (u.minY + dy < bottomLimit - 0.5) dy = Math.ceil((bottomLimit - u.minY) / GRID) * GRID;
    if (u.maxX > rightLimit + 0.5) dx = Math.floor((rightLimit - u.maxX) / GRID) * GRID;
    if (u.minX + dx < leftLimit - 0.5) dx = Math.ceil((leftLimit - u.minX) / GRID) * GRID;
    if (!dx && !dy && !growUp) continue;
    let grew = 0;
    if (dx || dy) {
      const moved = [];
      for (const c of comps) {
        try {
          await eda.sch_PrimitiveComponent.modify(c.primitiveId, { x: c.anchorX + dx, y: c.anchorY + dy });
          c.anchorX += dx; c.anchorY += dy;
          c.finalX += dx; c.finalY += dy;
          c.ox += dx; c.oy += dy;
          if (c.bbox) { c.bbox.minX += dx; c.bbox.maxX += dx; c.bbox.minY += dy; c.bbox.maxY += dy; }
          for (const p of (c.pins || [])) { p.x += dx; p.y += dy; }
          for (const gp of (c.geom && c.geom.pins) || []) {
            const real = actualPin.get(c.designator + '|' + String(gp.pinNumber || ''));
            if (real) { real.x += dx; real.y += dy; }
          }
          moved.push(c.designator);
        } catch (e) { note('content fit move failed: ' + c.designator + ' :: ' + e); }
      }
      if (!moved.length && !growUp) continue;
      f.ox += dx; f.oy += dy;
      f.block.ox += dx; f.block.oy += dy;
      // A downward shift moves the planned labels with the components; the
      // frame has to grow by the same amount or the lowest label leaves it.
      if (dy < 0) {
        const growBy = -dy;
        let minBottom = AREA.y0;
        for (const other of pr.frames) {
          if (other === f) continue;
          const overlapX = other.minX < f.maxX && other.maxX > f.minX;
          if (overlapX && other.maxY < f.maxY) minBottom = Math.max(minBottom, other.maxY + GUTTER);
        }
        const newHeight = Math.min(f.height + growBy, f.maxY - minBottom);
        if (newHeight > f.height + 0.5) {
          const rec = frameRects.find((r) => r.page === pr.name && r.key === f.block.key);
          if (rec && rec.rectId) {
            try {
              await eda.sch_PrimitiveRectangle.modify(rec.rectId, { height: newHeight });
              grew = newHeight - f.height;
              rec.height = newHeight; f.height = newHeight; f.minY = f.maxY - newHeight;
              const planRec = framePlan.find((r) => r.page === pr.name && r.key === f.block.key);
              if (planRec) planRec.height = newHeight;
              const rb = frameReadback.find((r) => r.page === pr.name && r.id === rec.rectId);
              if (rb) rb.height = newHeight;
            } catch (e) { note('content fit frame growth failed: ' + f.block.key + ' :: ' + e); }
          }
        }
      }
    }
    note('content fit: moved ' + f.block.key + ' by ' + r1(dx) + ',' + r1(dy) + ' grew ' + r1(grew) + ' raised ' + r1(growUp) + ' on ' + pr.name);
  }
}

const pinMismatch = [];
for (const c of placedInstances) {
  for (const gp of (c.geom && c.geom.pins) || []) {
    const real = actualPin.get(c.designator + '|' + String(gp.pinNumber || ''));
    if (!real) continue;
    const planned = pinPos(c, gp);
    const dx = (planned.x + c.ox) - real.x;
    const dy = (planned.y + c.oy) - real.y;
    if (Math.abs(dx) > 0.6 || Math.abs(dy) > 0.6) pinMismatch.push({ ref: c.designator, pin: gp.pinNumber, dx: r1(dx), dy: r1(dy) });
  }
}
const pinOf = (ref, pinNumber) => actualPin.get(ref + '|' + String(pinNumber)) || null;

// ---------------------------------------------------------------------------
// 19. Wires, net labels, power flags and no-connect flags
// ---------------------------------------------------------------------------
let activePageIndex = -1;
async function ensurePage(pageIndex) {
  if (pageIndex === activePageIndex) return;
  const pr = pageResults[pageIndex];
  if (!pr) throw new Error('unknown page ' + pageIndex);
  const tab = await eda.dmt_EditorControl.openDocument(pr.uuid);
  if (!tab || !(await eda.dmt_EditorControl.waitForDocumentReady(tab))) throw new Error('page not ready: ' + pr.name);
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 });
  activePageIndex = pageIndex;
}
async function createWireSafe(pageIndex, net, flat) {
  await ensurePage(pageIndex);
  if (flat.length < 4) return null;
  let lastErr = null;
  for (let k = 0; k < 3; k++) {
    try {
      const obj = await eda.sch_PrimitiveWire.create(flat, net);
      // The label is attached immediately after its stub is created.  Let the
      // document settle so the stub really exists in the model first, otherwise
      // a slow commit leaves the label floating (net_check then reports the
      // pin as unconnected even though the plan says the label exists).
      await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 30000 }).catch(() => null);
      return obj;
    } catch (e) {
      lastErr = e;
      await new Promise((r) => eda.sys_Timer.setTimeoutTimer('wr' + k + '-' + Date.now(), 300, r));
      await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 30000 }).catch(() => null);
    }
  }
  throw lastErr || new Error('wire failed');
}
const wires = [];
const plannedWires = [];
const namedNets = new Set();
const ports = [];
const powerFlags = [];
const labelConflicts = connectivityPlan.labelConflicts;
const offGrid = [];
const singlePiNetNets = [];
for (const [name, legs] of netLegs) {
  if (legs.length <= 1) singlePiNetNets.push({ net: name, pins: legs.map((l) => l.ref + '.' + l.geomPin.pinNumber) });
}
for (const pr of pageResults) {
  await ensurePage(pr.index);
  for (const f of pr.frames) {
    const b = f.block;
    for (const w of b.wirePaths) {
      const flat = [];
      for (let pi = 0; pi < w.pts.length; pi++) {
        let x = w.pts[pi].x + f.ox;
        let y = w.pts[pi].y + f.oy;
        // Snap wire endpoints to the real pin.  Symbol geometry bboxes can be
        // a fraction off (e.g. 221 vs 220); an endpoint 1 unit away is not
        // electrically connected even though it looks right.
        if (pi === 0 || pi === w.pts.length - 1) {
          let best = null;
          for (const leg of (netLegs.get(w.net) || [])) {
            if (leg.component.block !== b.key) continue;
            const pp = pinPos(leg.component, leg.geomPin);
            const d = Math.abs(pp.x + f.ox - x) + Math.abs(pp.y + f.oy - y);
            if (!best || d < best.d) best = { leg, d };
          }
          if (best && best.d <= 10) {
            const real = (best.leg.component.pins || []).find((p) => String(p.number) === String(best.leg.geomPin.pinNumber || ''));
            if (real) { x = real.x; y = real.y; }
          }
        }
        flat.push(x, y);
      }
      try {
        const wireNet = namedNets.has(w.net) ? '' : w.net;
        namedNets.add(w.net);
        const obj = await createWireSafe(pr.index, wireNet, flat);
        const snapped = [];
        for (let k = 0; k + 1 < flat.length; k += 2) snapped.push([flat[k], flat[k + 1]]);
        plannedWires.push({ net: w.net, kind: 'direct', page: pr.index, block: b.key, pts: snapped });
        wires.push({ net: w.net, page: pr.index, kind: 'direct', id: obj && obj.getState_PrimitiveId ? obj.getState_PrimitiveId() : null, line: flat });
      } catch (e) { note('direct wire failed: ' + w.net + ' :: ' + e); }
    }
    for (const lab of b.labels) {
      // Re-anchor the planned label to the real pin when the matched symbol's
      // reported geometry differs from the primitive the EDA actually placed.
      const realPin = (lab.leg.component.pins || []).find((p) => String(p.number) === String(lab.leg.geomPin.pinNumber || ''))
        || actualPin.get(lab.leg.component.designator + '|' + String(lab.leg.geomPin.pinNumber || ''));
      if (realPin) {
        const plannedPin = pinPos(lab.leg.component, lab.leg.geomPin);
        const dx = realPin.x - (plannedPin.x + f.ox);
        const dy = realPin.y - (plannedPin.y + f.oy);
        if (Math.abs(dx) > 0.5 || Math.abs(dy) > 0.5) {
          lab.anchor.x += dx; lab.anchor.y += dy;
          if (lab.stub) {
            // The stub's last point *is* the label anchor object; shifting the
            // anchor and then every point moved that endpoint twice, leaving
            // the label detached from its stub by (dx,dy).
            for (const p of lab.stub) {
              if (p === lab.anchor) continue;
              p.x += dx; p.y += dy;
            }
            const last = lab.stub[lab.stub.length - 1];
            last.x = lab.anchor.x; last.y = lab.anchor.y;
          }
          lab.reanchored = true;
          note('label reanchored: ' + lab.leg.net + ' ' + lab.leg.component.designator + '.' + lab.leg.geomPin.pinNumber + ' by ' + r1(dx) + ',' + r1(dy));
        }
      }
      let ax = lab.anchor.x + f.ox, ay = lab.anchor.y + f.oy;
      let stubObj = null;
      lab.created = false;
      lab.error = null;
      let created = false;
      let lastErr = null;
      for (let attempt = 0; attempt < 3 && !created; attempt++) {
        let stubPts = null;
        try {
          if (lab.stub) {
            if (attempt > 0) {
              // Self-healing retry: ignore the planned lane geometry and build
              // one straight stub outward from the *real* pin, then put the
              // label on its endpoint.  This recovers a label that failed
              // because its planned stub no longer matched the placed symbol.
              const rp = (lab.leg.component.pins || []).find((p) => String(p.number) === String(lab.leg.geomPin.pinNumber || ''));
              if (rp) {
                const dirs = { left: [-1, 0], right: [1, 0], top: [0, 1], bottom: [0, -1] };
                const dir = dirs[lab.side] || [1, 0];
                const ex = rp.x + dir[0] * 10, ey = rp.y + dir[1] * 10;
                ax = ex; ay = ey;
                stubPts = [[rp.x, rp.y], [ex, ey]];
              }
            }
            if (!stubPts) {
              stubPts = [];
              for (const p of lab.stub) stubPts.push([p.x + f.ox, p.y + f.oy]);
            }
            const flat = [];
            for (const p of stubPts) flat.push(p[0], p[1]);
            stubObj = await createWireSafe(pr.index, '', flat);
            // Hard invariant: the stub must start on the real pin and end on
            // the label anchor.  A mismatch here is exactly the silent-floating
            // label bug (net_check then reports the pin as unconnected).
            const first = stubPts[0];
            const last = stubPts[stubPts.length - 1];
            if (Math.abs(last[0] - ax) > 0.6 || Math.abs(last[1] - ay) > 0.6) {
              throw new Error('label anchor is not on its stub endpoint');
            }
            const realPin = (lab.leg.component.pins || []).find((p) => String(p.number) === String(lab.leg.geomPin.pinNumber || ''));
            if (realPin && (Math.abs(first[0] - realPin.x) > 0.6 || Math.abs(first[1] - realPin.y) > 0.6)) {
              throw new Error('stub start is not on the real pin');
            }
          }
          const info = await eda.dmt_Schematic.getCurrentSchematicInfo();
          const pinfo = await eda.dmt_Schematic.getCurrentSchematicPageInfo();
          const res = await eda.sch_SourcePrimitiveAttribute.addNetLabel({
            projectId: info.parentProjectUuid, schematicName: info.name, pageName: pinfo.name,
            net: lab.leg.net, x: ax, y: ay, rotation: lab.labelRotation != null ? lab.labelRotation : lab.rotation, mirror: !!lab.mirror,
          });
          if (!res || !res.ok) throw new Error('label rejected: ' + JSON.stringify(res && res.error));
          const labelId = res.value && (res.value.primitiveId || res.value);
          let labelBBox = null;
          try { if (labelId) labelBBox = await eda.sch_Primitive.getPrimitivesBBox([labelId]); } catch (e) { note('label bbox failed: ' + lab.leg.net + ' :: ' + e); }
          if (!labelBBox || (Number(labelBBox.maxX) - Number(labelBBox.minX) < 1 && Number(labelBBox.maxY) - Number(labelBBox.minY) < 1)) {
            labelBBox = null; // net-label primitives can report a 0 bbox; use the planned lane box
          }
          if (stubPts) plannedWires.push({ net: lab.leg.net, kind: 'label_stub', page: pr.index, block: b.key, pts: stubPts });
          ports.push({ net: lab.leg.net, page: pr.index, block: b.key, ref: lab.leg.component.designator, pin: lab.leg.geomPin.pinNumber, x: ax, y: ay, rotation: lab.rotation, label_rotation: lab.labelRotation != null ? lab.labelRotation : lab.rotation, mirror: !!lab.mirror, id: labelId, bbox: labelBBox, plannedBox: lab.box, stub: !!stubPts });
          lab.created = true;
          lab.labelId = labelId;
          lab.connection = stubPts ? 'stub+label' : 'label_at_pin';
          created = true;
        } catch (e) {
          lastErr = e;
          lab.error = String(e);
          // A stub without its label would silently attach to whatever net it
          // touches, so remove it when the label cannot be created.
          if (stubObj) {
            try {
              const sid = stubObj.getState_PrimitiveId ? stubObj.getState_PrimitiveId() : null;
              if (sid) await eda.sch_PrimitiveWire.delete([sid]);
            } catch (delErr) { note('orphan stub delete failed: ' + lab.leg.net + ' :: ' + delErr); }
            stubObj = null;
          }
          await sleep(250);
          await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 30000 }).catch(() => null);
        }
      }
      if (!created) note('net label failed: ' + lab.leg.net + ' :: ' + lastErr);
    }
  }
  // Power / ground flags on every power pin.
  for (const [name, legs] of netLegs) {
    if (!isPowerNet(name) && !isGroundNet(name)) continue;
    for (const leg of legs) {
      if (leg.component.page !== pr.index) continue;
      const f = pr.frames.find((fr) => fr.block === leg.component.block);
      const planned = pinPos(leg.component, leg.geomPin);
      const real = pinOf(leg.component.designator, leg.geomPin.pinNumber) || { x: planned.x + (f ? f.ox : 0), y: planned.y + (f ? f.oy : 0) };
      try {
        await ensurePage(pr.index);
        const side = pinSideOf(leg.component, leg.geomPin);
        const ground = isGroundNet(name);
        // GND default connection is at the TOP of the symbol; 5V/power default
        // connection is at the BOTTOM.  The two must be rotated differently,
        // otherwise one of them is upside down on top/bottom pins.
        const flagRotation = side === 'top'
          ? (ground ? 180 : 0)
          : side === 'bottom'
            ? (ground ? 0 : 180)
            : side === 'left'
              ? (ground ? 90 : 270)
              : (ground ? 270 : 90);
        const flag = await eda.sch_PrimitiveComponent.createNetFlag(ground ? 'Ground' : 'Power', name, real.x, real.y, flagRotation, false);
        const flagId = flag && flag.getState_PrimitiveId ? flag.getState_PrimitiveId() : null;
        let flagBBox = null;
        try { if (flagId) flagBBox = await eda.sch_Primitive.getPrimitivesBBox([flagId]); } catch (e) { note('power flag bbox failed: ' + name + ' :: ' + e); }
        powerFlags.push({ net: name, page: pr.index, block: leg.component.block, x: real.x, y: real.y, ref: leg.component.designator, pin: leg.geomPin.pinNumber, id: flagId, bbox: flagBBox });
      } catch (e) { note('power flag failed: ' + name + ' :: ' + e); }
    }
  }
}
// No-connect flags for symbol pins that the design netlist never uses.
const noConnect = [];
for (const c of placedInstances) {
  await ensurePage(c.page);
  let geomPins = [];
  try {
    const info = await eda.dmt_Schematic.getCurrentSchematicInfo();
    const pinfo = await eda.dmt_Schematic.getCurrentSchematicPageInfo();
    const res = await eda.sch_SourcePin.getGeometry({ projectId: info.parentProjectUuid, schematicName: info.name, pageName: pinfo.name, primitiveId: c.primitiveId });
    if (res && res.ok && Array.isArray(res.value)) geomPins = res.value;
  } catch (e) { note('pin geometry failed: ' + c.designator + ' :: ' + e); }
  const byNumber = new Map(geomPins.map((p) => [String(p.pinNumber), p]));
  for (const pin of (c.pins || [])) {
    const key = c.designator + '|' + pin.number;
    let used = false;
    for (const [name, info] of (instNets.get(c.designator) || new Map())) {
      if (String(info.geomPin.pinNumber) === String(pin.number)) { used = true; break; }
    }
    if (used) continue;
    const gp = byNumber.get(String(pin.number));
    if (!gp) continue;
    try {
      const info = await eda.dmt_Schematic.getCurrentSchematicInfo();
      const pinfo = await eda.dmt_Schematic.getCurrentSchematicPageInfo();
      const res = await eda.sch_SourcePin.setNoConnect({ projectId: info.parentProjectUuid, schematicName: info.name, pageName: pinfo.name, primitiveId: c.primitiveId, pinId: gp.pinId, noConnect: true });
      if (res && res.ok) noConnect.push({ ref: c.designator, pin: pin.number, page: c.page, block: c.blockKey, x: pin.x, y: pin.y });
    } catch (e) { note('no-connect failed: ' + key + ' :: ' + e); }
  }
}
await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 }).catch(() => null);

// ---------------------------------------------------------------------------
// 20. Validation: frames, clipping, overlaps, grid audit, netlist comparison
// ---------------------------------------------------------------------------
const validation = {
  blockOverlaps: [], clippedComponents: [], componentOverlaps: [], pinMismatch,
  duplicateSegments: [], labelConflicts, gridAudit: { offGrid: [] }, frames: [], wiresReadback: 0,
};
const frameContainment = [];
const frameValidation = { ok: true, pages: [], missing: [], extra: [], overlaps: [], unframed: [], outsidePage: [] };
const frameTitleValidation = { ok: true, items: [], missing: [], outside: [], overlaps: [], font_problems: [] };
const frameRectsByPage = new Map();
for (const pr of pageResults) frameRectsByPage.set(pr.name, pr.frames);
const frameBoxOf = (rec) => rec && rec.left != null
  ? { minX: rec.left, maxX: rec.left + rec.width, minY: rec.top - rec.height, maxY: rec.top }
  : null;
for (const pr of pageResults) {
  const readback = frameReadback.filter((f) => f.page === pr.name);
  const matched = [];
  const matchedIds = new Set();
  for (const f of pr.frames) {
    const rec = frameRects.find((r) => r.page === pr.name && r.key === f.block.key && !r.missing);
    let box = frameBoxOf(rec);
    if (!box) {
      // Fall back to a geometry match against the real readback.
      const hit = readback.find((r) => Math.abs(r.left - f.minX) <= 1 && Math.abs(r.top - f.maxY) <= 1 && Math.abs(r.width - f.width) <= 1 && Math.abs(r.height - f.height) <= 1);
      if (hit) { box = frameBoxOf(hit); matchedIds.add(hit.id); }
    } else if (rec.rectId) matchedIds.add(rec.rectId);
    matched.push({ frame: f, box });
  }
  const actualBoxes = readback.map((r) => ({ key: r.id, box: frameBoxOf(r) }));
  const overlaps = [];
  const matchedBoxes = matched.filter((m) => m.box);
  for (let i = 0; i < matchedBoxes.length; i++) {
    for (let j = i + 1; j < matchedBoxes.length; j++) {
      const A = matchedBoxes[i].box, B = matchedBoxes[j].box;
      if (A.minX < B.maxX - 0.5 && A.maxX > B.minX + 0.5 && A.minY < B.maxY - 0.5 && A.maxY > B.minY + 0.5) {
        overlaps.push({ a: matchedBoxes[i].frame.block.key, b: matchedBoxes[j].frame.block.key });
      }
    }
  }
  validation.blockOverlaps.push({ page: pr.name, overlaps });
  const missingKeys = matched.filter((m) => !m.box).map((m) => m.frame.block.key);
  const extraBoxes = actualBoxes.filter((a) => !matchedIds.has(a.key));
  const pageArea = { minX: AREA.x0, maxX: AREA.x1, minY: AREA.y0, maxY: AREA.y1 };
  const outside = actualBoxes.filter((a) => a.box && !boxInside(a.box, pageArea, 0)).map((a) => a.key);
  for (const k of missingKeys) frameValidation.missing.push({ page: pr.name, key: k });
  for (const e of extraBoxes) frameValidation.extra.push({ page: pr.name, id: e.key, box: e.box });
  for (const o of overlaps) frameValidation.overlaps.push({ page: pr.name, ...o });
  for (const o of outside) frameValidation.outsidePage.push({ page: pr.name, id: o });
  const boxForBlock = (blockKey) => {
    const m = matched.find((x) => x.frame.block.key === blockKey);
    return m && m.box ? m.box : null;
  };
  for (const f of pr.frames) {
    const frameBox = boxForBlock(f.block.key);
    const inside = [];
    for (const c of f.block.components) {
      if (c.failed) continue;
      const box = c.bbox || bodyBox({ bx: c.finalX, by: c.finalY, w: c.w, h: c.h, bb: c.bb });
      const inFrame = !frameBox || boxInside(box, frameBox, 2);
      const inPage = boxInside(box, { minX: 2, maxX: PAGE_W - 2, minY: 2, maxY: PAGE_H - 2 }, 0);
      inside.push({ ref: c.designator, inside: inFrame, bbox: box });
      frameContainment.push({ page: pr.name, kind: 'component', block: f.block.key, ref: c.designator, inside: inFrame && inPage, bbox: box });
      if (!inFrame || !inPage) {
        validation.clippedComponents.push({ ref: c.designator, page: pr.name, block: f.block.key, insideBlock: inFrame, insidePage: inPage, bbox: box, frame: frameBox });
        frameValidation.unframed.push({ page: pr.name, kind: 'component', ref: c.designator, block: f.block.key });
      }
    }
    validation.frames.push({
      page: pr.name, key: f.block.key,
      left: r1(frameBox ? frameBox.minX : f.minX), bottom: r1(frameBox ? frameBox.minY : f.minY),
      width: r1(frameBox ? frameBox.maxX - frameBox.minX : f.width), height: r1(frameBox ? frameBox.maxY - frameBox.minY : f.height),
      components: inside.length, all_inside: inside.every((i) => i.inside), readback: !!frameBox,
    });
  }
  // Labels, power flags and no-connect flags must also live inside a real frame.
  for (const p of ports.filter((x) => x.page === pr.index)) {
    // Net-label primitives often report a 0 BBox from getPrimitivesBBox; the
    // planned label box is block-local, so rebuild it in page coordinates from
    // the real anchor and rotation instead of comparing apples and oranges.
    const box = p.bbox || labelBox(p.x, p.y, p.net, p.rotation) || { minX: p.x - 5, maxX: p.x + 5, minY: p.y - 5, maxY: p.y + 5 };
    const fb = boxForBlock(p.block);
    const inside = !fb || boxInside(box, fb, 2);
    frameContainment.push({ page: pr.name, kind: 'label', block: p.block, net: p.net, ref: p.ref, pin: p.pin, inside, bbox: box });
    if (!inside) frameValidation.unframed.push({ page: pr.name, kind: 'label', net: p.net, ref: p.ref, pin: p.pin });
  }
  for (const p of powerFlags.filter((x) => x.page === pr.index)) {
    const pb = p.bbox;
    const box = pb && (Number(pb.maxX) - Number(pb.minX) > 1 || Number(pb.maxY) - Number(pb.minY) > 1)
      ? pb
      : { minX: p.x - 11, maxX: p.x + 11, minY: p.y - 11, maxY: p.y + 11 };
    const fb = boxForBlock(p.block);
    const inside = !fb || boxInside(box, fb, 2);
    frameContainment.push({ page: pr.name, kind: 'power_flag', block: p.block, net: p.net, ref: p.ref, pin: p.pin, inside, bbox: box });
    if (!inside) frameValidation.unframed.push({ page: pr.name, kind: 'power_flag', net: p.net, ref: p.ref, pin: p.pin });
  }
  for (const nc of noConnect.filter((x) => x.page === pr.index)) {
    const fb = boxForBlock(nc.block);
    const inside = !fb || (nc.x >= fb.minX - 2 && nc.x <= fb.maxX + 2 && nc.y >= fb.minY - 2 && nc.y <= fb.maxY + 2);
    frameContainment.push({ page: pr.name, kind: 'no_connect', block: nc.block, ref: nc.ref, pin: nc.pin, inside, x: nc.x, y: nc.y });
    if (!inside) frameValidation.unframed.push({ page: pr.name, kind: 'no_connect', ref: nc.ref, pin: nc.pin });
  }
  // Each block title must be inside its own frame with a visible padding and
  // must not touch a component / label / flag of the same block.
  for (const f of pr.frames) {
    const rec = frameTitles.find((t) => t.page === pr.name && t.key === f.block.key);
    const fb = boxForBlock(f.block.key);
    const item = {
      page: pr.name, key: f.block.key, text: f.block.title,
      font: rec ? rec.font : null, bbox: rec ? rec.bbox : null,
      inside: false, overlaps: [], font_ok: false, ok: false,
    };
    if (!rec || !rec.bbox) {
      frameTitleValidation.missing.push({ page: pr.name, key: f.block.key });
    } else {
      item.inside = !!fb
        && rec.bbox.minX >= fb.minX + TITLE_MIN_PAD && rec.bbox.maxX <= fb.maxX - TITLE_MIN_PAD
        && rec.bbox.minY >= fb.minY + TITLE_MIN_PAD && rec.bbox.maxY <= fb.maxY - TITLE_MIN_PAD;
      const boxes = frameContainment.filter((x) => x.page === pr.name && x.block === f.block.key && x.bbox);
      item.overlaps = boxes.filter((x) => boxesOverlap(rec.bbox, x.bbox, 1)).map((x) => ({ kind: x.kind, ref: x.ref || null, net: x.net || null }));
      item.font_ok = rec.font >= TITLE_FONT_MIN && rec.font <= TITLE_FONT_MAX;
      item.ok = item.inside && !item.overlaps.length && item.font_ok;
      if (!item.inside) frameTitleValidation.outside.push({ page: pr.name, key: f.block.key, bbox: rec.bbox, frame: fb });
      if (item.overlaps.length) frameTitleValidation.overlaps.push({ page: pr.name, key: f.block.key, overlaps: item.overlaps });
      if (!item.font_ok) frameTitleValidation.font_problems.push({ page: pr.name, key: f.block.key, font: rec.font });
    }
    frameTitleValidation.items.push(item);
  }
  frameValidation.pages.push({
    page: pr.name,
    planned_frames: pr.frames.length,
    readback_frames: readback.length,
    matched_frames: matchedBoxes.length,
    missing: missingKeys,
    extra: extraBoxes.length,
    overlaps,
    outside_page: outside,
    unframed: frameContainment.filter((x) => x.page === pr.name && !x.inside).length,
  });
  let compOverlap = null;
  try { compOverlap = await eda.sch_Document.checkComponentOverlaps(); } catch (e) { note('overlap check failed: ' + e); }
  if (compOverlap) validation.componentOverlaps.push({ page: pr.name, ...compOverlap });
  let allWires = [];
  try { await eda.dmt_EditorControl.openDocument(pr.uuid); await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 60000 }); allWires = await eda.sch_PrimitiveWire.getAll(); } catch (e) { note('wire readback failed: ' + e); }
  validation.wiresReadback = (validation.wiresReadback || 0) + (allWires || []).length;
}
frameTitleValidation.ok = frameTitleValidation.items.length > 0
  && !frameTitleValidation.missing.length
  && !frameTitleValidation.outside.length
  && !frameTitleValidation.overlaps.length
  && !frameTitleValidation.font_problems.length;
frameValidation.titles = frameTitleValidation;
frameValidation.ok = !frameValidation.missing.length && !frameValidation.extra.length && !frameValidation.overlaps.length && !frameValidation.unframed.length && !frameValidation.outsidePage.length && frameTitleValidation.ok;
validation.frameTitles = frameTitleValidation;
validation.frameReadback = frameValidation;
validation.frameContainment = frameContainment;
// Planned segment audit: duplicates (same geometry twice) and crossings.
const allSegs = [];
for (const w of plannedWires) for (let i = 0; i + 1 < w.pts.length; i++) allSegs.push({ net: w.net, x1: w.pts[i][0], y1: w.pts[i][1], x2: w.pts[i + 1][0], y2: w.pts[i + 1][1], page: w.page });
const segVert = (s) => Math.abs(s.x1 - s.x2) < 0.01;
const segCollinearOverlap = (a, b) => {
  const av = segVert(a), bv = segVert(b);
  if (av !== bv) return false;
  if (av) {
    if (Math.abs(a.x1 - b.x1) > 0.01) return false;
    return Math.min(Math.max(a.y1, a.y2), Math.max(b.y1, b.y2)) - Math.max(Math.min(a.y1, a.y2), Math.min(b.y1, b.y2)) > 0.5;
  }
  if (Math.abs(a.y1 - b.y1) > 0.01) return false;
  return Math.min(Math.max(a.x1, a.x2), Math.max(b.x1, b.x2)) - Math.max(Math.min(a.x1, a.x2), Math.min(b.x1, b.x2)) > 0.5;
};
const segCross = (a, b) => {
  const av = segVert(a), bv = segVert(b);
  if (av === bv) return false;
  const v = av ? a : b, h = av ? b : a;
  const x = v.x1, y = h.y1;
  const vy0 = Math.min(v.y1, v.y2), vy1 = Math.max(v.y1, v.y2);
  const hx0 = Math.min(h.x1, h.x2), hx1 = Math.max(h.x1, h.x2);
  return x > hx0 + 0.5 && x < hx1 - 0.5 && y > vy0 + 0.5 && y < vy1 - 0.5;
};
let crossings = 0;
for (let i = 0; i < allSegs.length; i++) {
  for (let j = i + 1; j < allSegs.length; j++) {
    if (allSegs[i].page !== allSegs[j].page) continue;
    if (segCollinearOverlap(allSegs[i], allSegs[j])) validation.duplicateSegments.push({ page: pageResults[allSegs[i].page].name, a: allSegs[i], b: allSegs[j] });
    if (segCross(allSegs[i], allSegs[j])) crossings++;
  }
}
validation.plannedCrossings = crossings;
validation.segmentsPlanned = allSegs.length;
// Grid audit: every component pin, label anchor and wire vertex must be on 10 units.
for (const c of placedInstances) {
  for (const pin of (c.pins || [])) {
    if (Math.abs(pin.x / GRID - Math.round(pin.x / GRID)) > 0.01 || Math.abs(pin.y / GRID - Math.round(pin.y / GRID)) > 0.01) {
      validation.gridAudit.offGrid.push({ kind: 'pin', ref: c.designator, pin: pin.number, x: r1(pin.x), y: r1(pin.y) });
    }
  }
}
for (const p of ports) {
  if (Math.abs(p.x / GRID - Math.round(p.x / GRID)) > 0.01 || Math.abs(p.y / GRID - Math.round(p.y / GRID)) > 0.01) validation.gridAudit.offGrid.push({ kind: 'label', net: p.net, x: r1(p.x), y: r1(p.y) });
}
for (const w of plannedWires) {
  for (const [x, y] of w.pts) if (Math.abs(x / GRID - Math.round(x / GRID)) > 0.01 || Math.abs(y / GRID - Math.round(y / GRID)) > 0.01) validation.gridAudit.offGrid.push({ kind: 'wire', net: w.net, x: r1(x), y: r1(y) });
}
validation.gridAudit.count = validation.gridAudit.offGrid.length;

// Netlist comparison: read the real connectivity back out of the schematic.
let actualNetlist = null;
let netCheck = { checked: 0, opens: [], shorts: [], missing: [], extra: [], unplaced: [] };
try {
  await ensurePage(0);
  const actual = new Map(); // designator|pin -> net
  const netlists = [];
  for (const pr of pageResults) {
    await eda.dmt_EditorControl.openDocument(pr.uuid);
    await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 });
    let raw = '';
    try {
      raw = String(await eda.sch_Netlist.getNetlist('JLCEDA') || '');
    } catch (e) { note('netlist api failed: ' + e); }
    if (!raw) {
      try {
        const file = await eda.sch_ManufactureData.getNetlistFile('boardblocks_netlist', 'JLCEDA');
        if (file && typeof file.text === 'function') raw = await file.text();
      } catch (e) { note('netlist file failed: ' + e); }
    }
    let doc = null;
    try { doc = JSON.parse(raw); } catch (e) { note('netlist parse failed: ' + e); }
    if (!doc) continue;
    netlists.push(doc);
    for (const [key, comp] of Object.entries(doc.components || {})) {
      const ref = String((comp.props || {}).Designator || key);
      for (const [pin, info] of Object.entries(comp.pinInfoMap || {})) {
        const net = String(info.net || '');
        if (net) actual.set(ref + '|' + String(pin), net);
        else if (!actual.has(ref + '|' + String(pin))) actual.set(ref + '|' + String(pin), '');
      }
    }
  }
  actualNetlist = netlists.length ? netlists[0] : null;
  netCheck.pages = netlists.length;
  netCheck.components_seen = new Set([...actual.keys()].map((k) => k.split('|')[0])).size;
  const expected = new Map(); // net -> [designator|pin]
  for (const [name, legs] of netLegs) {
    for (const leg of legs) {
      const key = leg.component.designator + '|' + String(leg.geomPin.pinNumber);
      if (!expected.has(name)) expected.set(name, []);
      expected.get(name).push(key);
    }
  }
  const actualGroups = new Map();
  for (const [key, net] of actual) {
    if (!net) continue;
    if (!actualGroups.has(net)) actualGroups.set(net, []);
    actualGroups.get(net).push(key);
  }
  const keyToActualNet = new Map();
  for (const [net, keys] of actualGroups) for (const k of keys) keyToActualNet.set(k, net);
  const netToKeys = new Map();
  for (const [net, keys] of actualGroups) netToKeys.set(net, new Set(keys));
  for (const [name, keys] of expected) {
    netCheck.checked++;
    const groups = new Map();
    for (const k of keys) {
      const a = actual.get(k);
      if (!a) netCheck.missing.push({ net: name, pin: k, reason: 'pin is not placed / not present in the EDA netlist' });
      else if (!a) netCheck.opens.push({ net: name, pin: k, reason: 'unconnected in EDA' });
      else groups.set(a, (groups.get(a) || 0) + 1);
    }
    if (groups.size > 1) netCheck.opens.push({ net: name, pins: keys, actual: [...groups.keys()], reason: 'design net split over several EDA nets' });
  }
  // Shorts: one EDA net carrying pins of two different design nets.
  const keyToDesign = new Map();
  for (const [name, keys] of expected) for (const k of keys) keyToDesign.set(k, name);
  for (const [net, keys] of actualGroups) {
    const designs = new Set();
    for (const k of keys) { const d = keyToDesign.get(k); if (d) designs.add(d); }
    if (designs.size > 1) netCheck.shorts.push({ edaNet: net, designNets: [...designs], pins: keys });
  }
  const placedKeys = new Set();
  for (const c of placedInstances) for (const pin of (c.pins || [])) placedKeys.add(c.designator + '|' + pin.number);
  for (const [name, keys] of expected) for (const k of keys) if (!placedKeys.has(k)) netCheck.unplaced.push({ net: name, pin: k });
} catch (e) {
  note('netlist verification failed: ' + e);
  netCheck.error = String(e);
}
netCheck.openCount = netCheck.opens.length;
netCheck.shortCount = netCheck.shorts.length;
netCheck.missingCount = netCheck.missing.length;
netCheck.conflictCount = netConflicts.length;
netCheck.netConflicts = netConflicts;
// A conflict is never a pass: conflicting pins are excluded from all expected
// nets, so the net check must fail until the spec is re-planned.
netCheck.pass = netCheck.openCount === 0 && netCheck.shortCount === 0 && netCheck.missingCount === 0 && netCheck.conflictCount === 0;

// ---------------------------------------------------------------------------
// 21. ERC + SVG export
// ---------------------------------------------------------------------------
const ERC_NOTES = {
  NETOBJECTONGRID: 'a net object (net label / net flag / wire vertex) is off the 10-unit schematic grid',
  SHOWDANDLING: 'a net has only one pin: the net label has nothing to join on this net (single-pin net, reported in validation.single_pin_nets)',
  CHECKFLOATPIN: 'a symbol pin is not connected by any net / label / flag (no-connect flags are added for unused pins)',
  ATTRMATCHCODE: 'component attributes differ from the library supplier part (device standardisation check)',
  IRREFDES: 'designator format is illegal',
  AUTOREFDES: 'designator is not assigned',
  REPEATREFDES: 'duplicate designator',
  'IN-IN': 'pin direction conflict', 'OUT-OUT': 'pin direction conflict',
};
let drc = [];
const ercSummary = { total: 0, fatal: 0, error: 0, warn: 0, byRule: {}, byType: {}, severe: [], notes: ERC_NOTES };
for (const pr of pageResults) {
  await eda.dmt_EditorControl.openDocument(pr.uuid);
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 });
  try { await eda.sch_Document.save(); } catch (e) { note('save failed: ' + e); }
}
await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 }).catch(() => null);
{
  let res = null;
  try { res = await eda.sch_Drc.check(true, false, true); } catch (e) { res = [{ type: 'error', rule: 'CHECK_FAILED', detail: String(e) }]; }
  if (res === true || res === false) res = [{ type: 'warn', rule: 'BOOLEAN_ONLY', detail: 'DRC returned boolean ' + res }];
  if (!Array.isArray(res)) res = [{ type: 'error', rule: 'DRC_SHAPE', detail: String(res) }];
  const bySheet = new Map(pageResults.map((pr) => [pr.uuid, pr.name]));
  const mapped = res.map((v) => {
    if (typeof v === 'string') return { type: 'error', rule: 'TEXT', detail: v, pages: [] };
    const sheets = [];
    for (const p of (v.primitives || [])) {
      const name = bySheet.get(p.sheet);
      if (name && !sheets.includes(name)) sheets.push(name);
    }
    const type = String(v.type || 'warn');
    const rule = String(v.rule || 'UNKNOWN');
    return { ...v, type, rule, pages: sheets, page: sheets[0] || '', note: ERC_NOTES[rule] || '' };
  });
  drc = mapped;
  for (const item of mapped) {
    ercSummary.total++;
    if (item.type === 'fatalError') ercSummary.fatal++;
    else if (item.type === 'error') ercSummary.error++;
    else ercSummary.warn++;
    ercSummary.byRule[item.rule] = (ercSummary.byRule[item.rule] || 0) + 1;
    ercSummary.byType[item.type] = (ercSummary.byType[item.type] || 0) + 1;
    if (item.type === 'fatalError' || item.type === 'error' || /SHORT|ONENETNAME|GLOBALNET|IRREFDES|REPEATREFDES/i.test(item.rule)) ercSummary.severe.push({ type: item.type, rule: item.rule, page: item.page, net: item.net || '' });
  }
  ercSummary.netConflictCount = netConflicts.length;
  ercSummary.pass = ercSummary.fatal === 0 && ercSummary.error === 0 && ercSummary.severe.length === 0 && netConflicts.length === 0;
  for (const pr of pageResults) pr.erc = mapped.filter((v) => (v.pages || []).includes(pr.name) || (v.pages || []).length === 0);
}
const svgExport = { name: null, b64: null, isZip: false };
try {
  const svg = await eda.sch_ManufactureData.getSvgFile('boardblocks_schematic');
  if (svg) {
    svgExport.name = svg.name || null;
    const buf = await svg.arrayBuffer();
    const bytes = new Uint8Array(buf);
    let bin = '';
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    svgExport.b64 = btoa(bin);
    svgExport.isZip = /\.zip$/i.test(String(svg.name || '')) || (bytes.length > 2 && bytes[0] === 0x50 && bytes[1] === 0x4b);
  }
} catch (e) { note('svg export failed: ' + e); }

// ---------------------------------------------------------------------------
// 22. Result
// ---------------------------------------------------------------------------
let environment = null;
try {
  environment = {
    web: !!eda.sys_Environment.isWeb(),
    client: !!eda.sys_Environment.isClient(),
    pro: !!eda.sys_Environment.isJLCEDAProEdition(),
    online: !!eda.sys_Environment.isOnlineMode(),
    halfOffline: !!eda.sys_Environment.isHalfOfflineMode(),
    offline: !!eda.sys_Environment.isOfflineMode(),
    version: eda.sys_Environment.getEditorCurrentVersion ? eda.sys_Environment.getEditorCurrentVersion() : '',
  };
} catch (e) { note('environment check failed: ' + e); }
const placementReport = placedInstances.map((c) => ({
  ref: c.designator, bom_ref: c.ref, unit: c.unit, units: c.units,
  mpn: c.mpn, kind: c.kind, block: c.blockKey || c.block, page: (c.page || 0) + 1,
  pageName: c.page != null && pageResults[c.page] ? pageResults[c.page].name : '',
  rotation: c.rot, designator: c.actualDesignator || c.designator,
  match: c.libName, librarySymbol: c.libSymbol, supplierId: c.supplierId, footprint: c.footprint,
  matchKind: c.matchKind, score: c.score, qty: c.qty,
  bbox: c.bbox || null, pins: c.pins || [],
}));
const placedRefs = [...new Set(placedInstances.map((c) => c.ref))];
const bomRefs = BOM.map((c) => String(c.ref || '').trim()).filter(Boolean);
const missingRefs = new Set(missing.map((m) => String(m.ref || '')));
const pageComponentReport = (pr) => pr.frames.flatMap((f) => f.block.components.filter((c) => !c.failed).map((c) => ({
  ref: c.designator, bom_ref: c.ref, match: c.libName, supplierId: c.supplierId, block: f.block.key, bbox: c.bbox || null,
})));
return {
  projectUuid: boardUuid,
  schematicUuid: schUuid,
  environment,
  title: meta.title,
  boardName: meta.board_name,
  version: meta.version,
  schematicName: String((schInfo && schInfo.name) || ''),
  schematicNameResolved,
  titleBlocks,
  titleBlockReadback,
  pages: pageResults.map((pr) => ({
    name: pr.name, pageUuid: pr.uuid,
    count: pr.frames.reduce((a, f) => a + f.block.components.filter((c) => !c.failed).length, 0),
    ports: ports.filter((p) => p.page === pr.index).length,
    labels: ports.filter((p) => p.page === pr.index).length,
    wires: plannedWires.filter((w) => w.page === pr.index).length,
    powerFlags: powerFlags.filter((p) => p.page === pr.index).length,
    blocks: pr.frames.map((f) => {
      const rec = frameRects.find((r) => r.page === pr.name && r.key === f.block.key && !r.missing);
      return {
        key: f.block.key, title: f.block.title,
        left: r1(rec ? rec.left : f.minX), top: r1(rec ? rec.top : f.maxY),
        width: r1(rec ? rec.width : f.width), height: r1(rec ? rec.height : f.height),
        content: { width: r1(boxW(f.block.content)), height: r1(boxH(f.block.content)) },
        content_box: { minX: r1(f.block.content.minX), minY: r1(f.block.content.minY), maxX: r1(f.block.content.maxX), maxY: r1(f.block.content.maxY) },
        offset: { x: r1(f.ox || 0), y: r1(f.oy || 0) },
        frame_width: r1(f.width), frame_height: r1(f.height),
        components_local: f.block.components.filter((c) => !c.failed).map((c) => ({
          ref: c.designator, bx: r1(c.bx), by: r1(c.by), w: r1(c.w), h: r1(c.h),
          bb: c.bb ? { minX: r1(c.bb.minX), minY: r1(c.bb.minY), maxX: r1(c.bb.maxX), maxY: r1(c.bb.maxY) } : null,
          finalX: r1(c.finalX), finalY: r1(c.finalY),
        })),
        title_font: (frameTitles.find((t) => t.page === pr.name && t.key === f.block.key) || {}).font || TITLE_FONT,
        title_bbox: (frameTitles.find((t) => t.page === pr.name && t.key === f.block.key) || {}).bbox || null,
        title_inside: (frameTitles.find((t) => t.page === pr.name && t.key === f.block.key) || {}).inside === true,
        refs: f.block.components.filter((c) => !c.failed).map((c) => c.designator),
        frame_readback: !!rec,
      };
    }),
    components: pageComponentReport(pr),
    title_block: pr.title_block || null,
    title_readback: pr.title_readback || null,
    info_panel: pr.info || null,
    erc: pr.erc,
  })),
  totalPlaced: placedRefs.length,
  bomTotal: bomRefs.length,
  bomRefsPlaced: placedRefs,
  bomRefsMissing: [...missingRefs],
  instancesPlaced: placedInstances.length,
  units: unitPlans,
  totalComponents: BOM.length,
  bomQtyTotal: BOM.reduce((a, c) => a + Number(c.qty || 1), 0),
  ports: ports.length,
  labels: ports.length,
  labelPlan: activeBlocks.flatMap((b) => b.labels.map((l) => ({
    net: l.leg.net, block: b.key, ref: l.leg.component.designator,
    pin: String(l.leg.geomPin.pinNumber || ''),
    side: pinSideOf(l.leg.component, l.leg.geomPin),
    page: l.leg.component.page,
    rotation: l.rotation, label_rotation: l.labelRotation != null ? l.labelRotation : l.rotation,
    mirror: !!l.mirror, dist: l.dist, lat: l.lat,
    at_pin: !l.dist || !!l.overlap,
    created: l.created === true,
    connection: l.connection || null,
    reanchored: !!l.reanchored,
    error: l.error || null,
    reject: l.reject || null,
    anchor: { x: r1(l.anchor.x), y: r1(l.anchor.y) },
    box: l.box ? { minX: r1(l.box.minX), minY: r1(l.box.minY), maxX: r1(l.box.maxX), maxY: r1(l.box.maxY) } : null,
    stub: l.stub ? l.stub.map((p) => ({ x: r1(p.x), y: r1(p.y) })) : null,
  }))),
  labelCreationFailures: activeBlocks.flatMap((b) => b.labels
    .filter((l) => l.created === false)
    .map((l) => ({
      net: l.leg.net, block: b.key, ref: l.leg.component.designator,
      pin: String(l.leg.geomPin.pinNumber || ''), error: l.error || null,
    }))),
  powerFlags: powerFlags.length,
  wires: plannedWires.length,
  plannedWires,
  frameRects,
  framePlan,
  frameReadback,
  frameTitles,
  frameValidation,
  frameContainment,
  connectivity: {
    directNets: [...new Map(connectivityPlan.directNets.map((d) => [d.net, d])).values()],
    directNetCount: directNetNames.length,
    localBranches: connectivityPlan.localBranches,
    failedRoutes: connectivityPlan.failedRoutes,
    labelConflicts,
    labelMinDistance: connectivityPlan.labelMinDistance,
    labelsAtPin: connectivityPlan.labelsAtPin,
    singlePinNets: singlePiNetNets,
    labelsByBlock: activeBlocks.map((b) => ({ block: b.key, labels: b.labels.length, wires: b.wirePaths.length, label_min_distance: b.labelMinDistance, labels_at_pin: b.labelsAtPin })),
  },
  missing,
  pendingMcu,
  unresolved,
  netConflicts,
  noConnect,
  failedRoutes: connectivityPlan.failedRoutes,
  drc,
  ercSummary,
  svg: svgExport,
  validation,
  netCheck,
  placement: placementReport,
  schemaVersion: 3,
  generator: 'boardblocks/eda_schematic.js',
  log,
};
