// BoardBlocks / lceda-pro (professional) schematic generator.
// Everything below is driven by design.components / design.nets. There is no
// fixed ref list, no fixed part number and no fixed coordinate table.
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
const BLOCK_GAP = 22;
const BLOCK_PAD = 20;
const BLOCK_TITLE_H = 36;
const CELL_GAP_X = 34;
const CELL_GAP_Y = 44;
const WIRE_STUB = 20;
const GRID = 10;
const EPS = 0.6;

const log = [];
function note(msg) { log.push(String(msg)); }

function low(v) { return String(v == null ? '' : v).toLowerCase(); }
function norm(v) { return low(v).replace(/\u03bc/g, 'u').replace(/[^a-z0-9.]+/g, ''); }
function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
function uniq(arr) { const out = []; for (const v of arr) { const s = String(v == null ? '' : v).trim(); if (s && !out.includes(s)) out.push(s); } return out; }
function r1(v) { return Math.round(v * 10) / 10; }

// ---------------------------------------------------------------------------
// 1. Classification (category / value / package only, never a ref table)
// ---------------------------------------------------------------------------
function kindOf(c) {
  const cat = low(c.category);
  const text = cat + ' ' + low(c.mpn || c.value) + ' ' + low(c.package);
  const has = (...ks) => ks.some((k) => text.includes(k));
  if (has('mcu', '\u4e3b\u63a7', '\u5355\u7247\u673a', '\u5fae\u63a7\u5236\u5668', 'microcontroller')) return 'mcu';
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
    let m = t.match(/容值\s*[:：]?\s*([\d.]+)\s*(uf|nf|pf)/i) || t.match(/([\d.]+)\s*(uf|nf|pf)/i);
    if (m) { const u = { uf: 1e6, nf: 1e3, pf: 1 }[m[2].toLowerCase()]; return { v: parseFloat(m[1]) * u, unit: 'pF' }; }
  }
  if (kind === 'resistor' || kind === 'resistor_network' || kind === 'potentiometer') {
    let m = t.match(/阻值\s*[:：]?\s*([\d.]+)\s*(k|m|ohm|r)?/i) || t.match(/([\d.]+)\s*(k|ohm|r)(?![a-z])/i);
    if (m) { const mult = m[2] === 'k' ? 1e3 : m[2] === 'm' ? 1e6 : 1; return { v: parseFloat(m[1]) * mult, unit: 'ohm' }; }
  }
  if (kind === 'crystal') {
    let m = t.match(/(?:频率|主频|frequency)\s*[:：]?\s*([\d.]+)\s*(mhz|khz|hz)/i) || t.match(/([\d.]+)\s*(mhz|khz|hz)/i);
    if (m) { const mult = m[2] === 'mhz' ? 1e6 : m[2] === 'khz' ? 1e3 : 1; return { v: parseFloat(m[1]) * mult, unit: 'Hz' }; }
  }
  if (kind === 'fuse') {
    let m = t.match(/(?:保持电流|额定电流|current)\s*[:：]?\s*([\d.]+)\s*(a|ma)/i) || t.match(/([\d.]+)\s*(a|ma)(?![a-z])/i);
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

function rowKind(row) {
  // reuse the component classifier on the library row fields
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
  // broader families that are still honest matches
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
  return false;
}

const STRICT_KINDS = new Set(['mcu', 'rtc', 'regulator', 'transistor', 'buzzer']);

function queriesFor(c, kind) {
  const out = [];
  const add = (q) => { const s = String(q == null ? '' : q).trim(); if (s && !out.includes(s)) out.push(s); };
  const mpn = String(c.mpn || c.value || '').trim();
  const pkg = String(c.package || '').trim();
  add(mpn);
  // the part number without voltage / tolerance suffixes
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
    mcu: ['MCU DIP-40', '8051 microcontroller DIP-40', 'microcontroller DIP-40'],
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
    battery: ['CR2032 battery holder', 'battery holder'],
    testpoint: ['test point', 'test pad'],
    buzzer: ['buzzer 5V', 'active buzzer'],
    regulator: ['LDO regulator ' + pkg, 'voltage regulator'],
    sensor: ['sensor ' + pkg, 'sensor'],
    other: [pkg, 'electronic component'],
  };
  for (const q of (kindQueries[kind] || [])) add(q);
  if (kind === 'capacitor' && /电解|radial|径向/i.test(mpn + ' ' + pkg) && valueTokens[0]) add('电解电容 ' + valueTokens[0]);
  // package-aware variants of the part number
  if (pkg) { add(mpn + ' ' + pkg); add(pkg); }
  return out.slice(0, 8);
}

function scoreRow(c, kind, row) {
  if (rowIsSpecial(row)) return { score: -9999, reason: 'special symbol' };
  const name = String(row.name || '');
  const desc = String(row.description || '');
  const cls = Array.isArray(row.classification) ? row.classification.join(' ') : String(row.classification || '');
  const sym = String(row.symbolName || '');
  const sid = String(row.supplierId || (row.otherProperty && row.otherProperty['Supplier Part']) || '');
  const hay = [name, desc, cls, row.footprintName || '', sym].join(' ');

  let score = 0;
  let matchKind = '';

  const cNorm = norm(c.mpn || c.value || '');
  const rNorm = norm(name);
  const lcsc = String(c.lcsc || '').trim().toUpperCase();
  if (lcsc && sid.toUpperCase() === lcsc) { score += 140; matchKind = 'exact'; }
  else if (cNorm && rNorm === cNorm) { score += 125; matchKind = 'exact'; }
  else if (cNorm && (rNorm.startsWith(cNorm) || cNorm.startsWith(rNorm)) && Math.abs(rNorm.length - cNorm.length) <= 4) { score += 78; matchKind = 'exact-ish'; }
  else if (cNorm && rNorm.includes(cNorm)) { score += 55; matchKind = 'family'; }
  else {
    // MPN family/base match: AT89C51-24PU -> AT89C51RC-24PU
    const cBase = norm(String(c.mpn || c.value || '').split(/[-,\/]/)[0]);
    if (cBase.length >= 5 && rNorm.includes(cBase)) { score += 48; matchKind = 'family-base'; }
  }

  const compatible = kindCompatible(kind, row);
  if (!compatible) return { score: -9999, reason: 'category mismatch' };
  // MCU must be the exact requested MPN (or a user-selected exact MPN).
  // Do not auto-substitute AT89C51-24PC / RC variants before confirmation.
  if (kind === 'mcu' && matchKind !== 'exact') return { score: -9999, reason: 'mcu requires exact MPN user confirmation' };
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

  // strict parts must be the same device, not a similar one
  if (STRICT_KINDS.has(kind) && !matchKind) return { score: -9999, reason: 'strict part without exact mpn' };
  if (kind === 'display' && !matchKind) {
    const core = (cNorm.match(/\d{3,}/) || [])[0];
    const moduleLike = /module|lcm|lcd|oled/.test(low(row.footprintName) + ' ' + low(desc) + ' ' + low(sym));
    if (core && moduleLike && (norm(hay).includes(core) || low(hay).includes('1602'))) { score += 45; matchKind = 'equivalent'; }
    else return { score: -9999, reason: 'display without module/core match' };
  }

  const pv = packageScore(c, row);
  if (pv.hardFail && !['connector', 'battery', 'testpoint', 'fuse', 'tvs'].includes(kind)) {
    // strict-ish package conflict for ICs / passives means the wrong footprint
    if (!(kind === 'display' && /module|lcm/.test(low(row.footprintName)))) return { score: -9999, reason: 'package conflict' };
  }
  score += pv.score;

  const cVal = parseValue(kind, c.mpn || c.value || '');
  const rVal = parseValue(kind, desc + ' ' + name);
  const vs = sameValue(cVal, rVal);
  if (vs > 0) score += vs;
  else if (vs < 0) score -= 15;

  // generic library symbols (no supplier id) are acceptable for passives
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

async function findMatch(c, sysUuid) {
  const kind = kindOf(c);
  const candidates = [];
  const seen = new Set();
  const mpn = String(c.mpn || c.value || '').trim();

  // exact property search first (cheap and precise)
  if (mpn) {
    for (const row of await propertySearch(mpn, sysUuid)) {
      const key = String(row.uuid || row.name) + '|' + String(row.supplierId || '');
      if (seen.has(key)) continue; seen.add(key);
      candidates.push(row);
    }
  }
  for (const q of queriesFor(c, kind)) {
    // MCU families can have many variants; the exact PDIP part is often on
    // page 2/3 of the online library. Search deeper only for strict IC kinds.
    const deep = ['mcu', 'rtc', 'regulator'].includes(kind);
    for (const row of await searchDevices(q, sysUuid, deep ? 3 : 1, deep ? 50 : 10)) {
      const key = String(row.uuid || row.name) + '|' + String(row.supplierId || '');
      if (seen.has(key)) continue; seen.add(key);
      candidates.push(row);
    }
  }
  const scored = [];
  for (const row of candidates) {
    const s = scoreRow(c, kind, row);
    if (s.score > -9000) scored.push({ row, kind, ...s });
  }
  scored.sort((a, b) => b.score - a.score || String(a.row.name).localeCompare(String(b.row.name)));
  if (meta.dry) note('MATCH ' + c.ref + ' kind=' + kind + ' raw=' + candidates.length + ' accepted=' + scored.length + ' top=' + scored.slice(0, 4).map((s) => s.row.name + ':' + s.score).join(' | '));
  const best = scored[0];
  const minScore = kind === 'testpoint' ? 30 : 40;
  if (!best || best.score < minScore) {
    return {
      kind, match: null,
      reason: best ? 'best candidate rejected (score ' + best.score + ')' : ('no accepted candidate (' + scored.length + '/' + candidates.length + ' raw) for kind=' + kind),
      candidates: (scored.length ? scored.slice(0, 5).map((s) => ({ name: s.row.name, sid: s.row.supplierId || '', score: s.score, fp: s.row.footprintName || '', reason: s.reason }))
        : candidates.slice(0, 5).map((r) => ({ name: r.name, sid: r.supplierId || '', score: null, fp: r.footprintName || '', reason: 'rejected by match rules' }))),
    };
  }
  return {
    kind, match: best.row, matchKind: best.matchKind, score: best.score,
    candidates: scored.slice(0, 5).map((s) => ({ name: s.row.name, sid: s.row.supplierId || '', score: s.score, fp: s.row.footprintName || '' })),
    raw: candidates.slice(0, 12).map((r) => ({ name: r.name, fp: r.footprintName || '', kind: rowKind(r) })),
  };
}

// ---------------------------------------------------------------------------
// 5. Symbol geometry (pre-placement)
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
function gridShift(values, grid) {
  // choose the shift that puts most pin coordinates on the drawing grid
  const counts = new Map();
  for (const v of values) {
    const r = ((Math.round(v * 100) / 100) % grid + grid) % grid;
    const key = Math.round(r * 10) / 10;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  let best = 0, bestCount = -1;
  for (const [r, n] of counts) { if (n > bestCount || (n === bestCount && r < best)) { best = r; bestCount = n; } }
  return (grid - best) % grid;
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
// 6. Prepare placement list
// ---------------------------------------------------------------------------
await eda.dmt_Project.waitForReady(projectPath, 120000);
let projectInfo = null;
for (let i = 0; i < 40; i++) {
  projectInfo = await eda.dmt_Project.getCurrentProjectInfo();
  if (projectInfo && projectInfo.data && projectInfo.data.length) break;
  await new Promise((r) => eda.sys_Timer.setTimeoutTimer('bb' + i + '-' + Date.now(), 500, r));
}
if (!projectInfo || !projectInfo.data || !projectInfo.data.length) throw new Error('no boards');
const boardUuid = projectInfo.data[0].uuid;
try { await eda.dmt_Project.modifyProjectFriendlyName(boardUuid, meta.name || 'BoardBlocks / EDA generated'); } catch (e) {}

const sys = await eda.lib_LibrariesList.getSystemLibraryUuid();
const missing = [];
const placedSpecs = [];
for (const c of BOM) {
  const found = await findMatch(c, sys);
  const rec = {
    ref: String(c.ref || ''), mpn: String(c.mpn || c.value || ''), category: String(c.category || ''),
    package: String(c.package || ''), qty: Number(c.qty || 1), kind: found.kind,
    matchKind: found.matchKind || '', score: found.score || 0,
    match: found.match || null,
  };
  if (!found.match) {
    missing.push({
      ref: rec.ref, mpn: rec.mpn, category: rec.category, package: rec.package,
      reason: found.reason, candidates: found.candidates || [],
    });
    continue;
  }
  const row = found.match;
  rec.candidates = found.candidates || [];
  rec.raw = found.raw || [];
  rec.supplierId = String(row.supplierId || (row.otherProperty && row.otherProperty['Supplier Part']) || '');  rec.libSymbol = String(row.symbolName || row.name || '');
  rec.libName = String(row.name || '');
  rec.footprint = String(row.footprintName || '');
  rec.designator = rec.ref;
  const geom = await symbolGeometry(row);
  rec.geom = geom;
  if (geom) {
    const full = geom.fullBBox || geom.bodyBBox;
    rec.rot = 0;
    let bb = transformBBox(full, 0);
    // turn very wide symbols upright so a block can stay inside the sheet
    if ((bb.maxX - bb.minX) > 520 && (bb.maxY - bb.minY) < 260) {
      rec.rot = 90;
      bb = transformBBox(full, 90);
    }
    rec.bb = bb;
    rec.w = Math.max(20, bb.maxX - bb.minX);
    rec.h = Math.max(20, bb.maxY - bb.minY);
  } else {
    rec.rot = 0;
    rec.bb = { minX: -40, minY: -30, maxX: 40, maxY: 30 };
    rec.w = 80; rec.h = 60;
  }
  placedSpecs.push(rec);
  note('matched ' + rec.ref + ' -> ' + rec.libName + ' (' + rec.supplierId + ') ' + rec.matchKind + ' score=' + rec.score);
}

// ---------------------------------------------------------------------------
// 7. Block assignment: category baseline + net affinity (no ref tables)
// ---------------------------------------------------------------------------
const netPins = new Map(); // net name -> [{ref, pin}]
const pinNet = new Map();  // ref|pin -> net
const netConflicts = [];
for (const net of NETS) {
  const name = String(net.name || '').trim();
  if (!name) continue;
  const list = [];
  for (const p of (net.pins || [])) {
    const raw = String(p || '');
    const ix = raw.lastIndexOf('.');
    if (ix < 0) continue;
    const ref = raw.slice(0, ix).trim();
    const pin = raw.slice(ix + 1).trim();
    if (!ref || !pin) continue;
    const pk = ref + '|' + pin;
    if (pinNet.has(pk)) { if (pinNet.get(pk) !== name) netConflicts.push({ ref, pin, nets: [pinNet.get(pk), name] }); continue; }
    pinNet.set(pk, name);
    list.push({ ref, pin });
  }
  netPins.set(name, list);
}

const byRef = new Map(placedSpecs.map((p) => [p.ref, p]));
const baseBlocks = new Map(placedSpecs.map((p) => [p.ref, baseBlock(p.kind)]));
for (const p of placedSpecs) {
  p.block = baseBlocks.get(p.ref);
  if (p.kind === 'connector') {
    const refNets = [];
    for (const [n, pins] of netPins) if (pins.some((x) => x.ref === p.ref)) refNets.push(n);
    if (refNets.some((n) => isPowerNet(n) || isGroundNet(n)) && /usb|power|dc|jack|type-?c/i.test(low(p.mpn) + ' ' + low(p.category))) p.block = 'POWER';
  }
}
// net-affinity votes for passives / crystals / diodes / batteries.
// Power and ground nets are global and must not attract parts, otherwise every
// decoupling capacitor would join whichever block happens to iterate first.
const affinityOrder = placedSpecs.slice().sort((a, b) => {
  const rank = (x) => (x.kind === 'crystal' ? 0 : (x.kind === 'battery' || x.kind === 'diode') ? 1 : 2);
  return rank(a) - rank(b) || placedSpecs.indexOf(a) - placedSpecs.indexOf(b);
});
for (const p of affinityOrder) {
  if (!['capacitor', 'resistor', 'resistor_network', 'potentiometer', 'crystal', 'diode', 'battery'].includes(p.kind)) continue;
  const votes = new Map();
  const addVote = (b, w) => { if (!b || b === 'PASSIVE' || b === 'TEST' || b === 'MISC') return; votes.set(b, (votes.get(b) || 0) + w); };
  for (const [name, pins] of netPins) {
    if (isPowerNet(name) || isGroundNet(name)) continue;
    if (!pins.some((x) => x.ref === p.ref)) continue;
    const dom = netDomain(name);
    if (dom && dom !== 'POWER' && dom !== 'GND') addVote(dom, 3);
    for (const pin of pins) {
      if (pin.ref === p.ref) continue;
      const other = byRef.get(pin.ref);
      const b = (other && other.block) || baseBlocks.get(pin.ref);
      if (b && b !== 'PASSIVE' && b !== 'TEST' && b !== 'MISC') addVote(b, 1);
    }
  }
  if (votes.size) {
    p.block = [...votes.entries()].sort((a, b) => b[1] - a[1] || BLOCK_ORDER.indexOf(a[0]) - BLOCK_ORDER.indexOf(b[0]))[0][0];
  } else if (p.kind === 'capacitor') {
    const val = parseValue('capacitor', p.mpn);
    p.block = val && val.v <= 1e5 ? 'MCU' : 'POWER'; // <=100nF: decoupling, larger: bulk
  } else if (p.kind === 'crystal') {
    p.block = 'MCU';
  } else if (p.kind === 'diode') {
    p.block = 'OUTPUT';
  } else if (p.kind === 'battery') {
    p.block = 'INTERFACE';
  } else {
    p.block = 'PASSIVE';
  }
}
// drop empty blocks, order them
const blocks = new Map();
for (const key of BLOCK_ORDER) blocks.set(key, { key, title: BLOCK_TITLES[key] || key, components: [] });
for (const p of placedSpecs) {
  if (!blocks.has(p.block)) p.block = 'MISC';
  blocks.get(p.block).components.push(p);
}
const activeBlocks = [...blocks.values()].filter((b) => b.components.length);

if (DRY) {
  return {
    ok: true,
    dry: true,
    matched: placedSpecs.map((p) => ({
      ref: p.ref, mpn: p.mpn, kind: p.kind, block: p.block, matchKind: p.matchKind,
      libName: p.libName, supplierId: p.supplierId, footprint: p.footprint, symbol: p.libSymbol,
      w: r1(p.w), h: r1(p.h), rot: p.rot, bb: p.bb, candidates: p.candidates || [], raw: p.raw || [],
    })),
    missing, blocks: activeBlocks.map((b) => ({ key: b.key, title: b.title, refs: b.components.map((c) => c.ref) })),
    log,
  };
}

// ---------------------------------------------------------------------------
// 8. Layout: size each block, then shelf-pack blocks into A4 pages
// ---------------------------------------------------------------------------
function layoutBlock(b) {
  const n = b.components.length;
  let cols;
  if (n === 1) cols = 1;
  else if (n === 2) cols = 2;
  else if (n <= 4) cols = 2;
  else cols = Math.min(4, Math.ceil(Math.sqrt(n * 1.4)));
  let maxW = 0, maxH = 0;
  for (const c of b.components) { maxW = Math.max(maxW, c.w); maxH = Math.max(maxH, c.h); }
  const cellW = maxW + CELL_GAP_X;
  const cellH = maxH + CELL_GAP_Y;
  b.cols = cols;
  b.rows = Math.ceil(n / cols);
  b.maxW = maxW; b.maxH = maxH; b.cellW = cellW; b.cellH = cellH;
  b.width = BLOCK_PAD * 2 + cols * cellW + (cols - 1) * 0;
  b.height = BLOCK_TITLE_H + BLOCK_PAD + b.rows * cellH + (b.rows - 1) * 0;
  // keep the title readable even for tiny one-part blocks
  const titleWidth = 40 + String(b.title || '').length * 12;
  b.width = Math.max(b.width, titleWidth);
  b.height = Math.max(b.height, 120);
  // fit blocks that are wider than the drawing area
  if (b.width > (AREA_R - AREA_L)) {
    b.cols = Math.max(1, b.cols - 1);
    b.rows = Math.ceil(n / b.cols);
    b.width = BLOCK_PAD * 2 + b.cols * cellW;
    b.height = BLOCK_TITLE_H + BLOCK_PAD + b.rows * cellH;
  }
  b.width = Math.min(b.width, AREA_R - AREA_L);
  b.height = Math.min(b.height, AREA_B - AREA_T);
  b.height += 30; // keep pin fan-out / net ports inside the block frame
  b.width = Math.ceil(b.width / GRID) * GRID;
  b.height = Math.ceil(b.height / GRID) * GRID;
  return b;
}
for (const b of activeBlocks) layoutBlock(b);

// shelf packing, larger blocks first so the sheet stays tidy
const packOrder = activeBlocks.slice().sort((a, b) => b.height - a.height || b.width - a.width || BLOCK_ORDER.indexOf(a.key) - BLOCK_ORDER.indexOf(b.key));
const pages = [];
let page = null;
function newPage() {
  page = { blocks: [], x: AREA_L, y: AREA_T, rowH: 0, width: 0, height: 0 };
  pages.push(page);
}
newPage();
for (const b of packOrder) {
  if (b.width > AREA_R - AREA_L) throw new Error('block too wide: ' + b.key);
  if (page.blocks.length && page.x + b.width > AREA_R) {
    page.y += page.rowH + BLOCK_GAP;
    page.x = AREA_L;
    page.rowH = 0;
  }
  if (page.blocks.length && page.y + b.height > AREA_B) { newPage(); }
  b.pageIndex = pages.length - 1;
  b.left = Math.round(page.x / GRID) * GRID;
  b.top = Math.round(page.y / GRID) * GRID;
  page.blocks.push(b);
  page.x = b.left + b.width + BLOCK_GAP;
  page.rowH = Math.max(page.rowH, b.height);
  page.width = Math.max(page.width, b.left + b.width - AREA_L);
  page.height = Math.max(page.height, b.top + b.height - AREA_T);
}
const usedPages = pages.filter((p) => p.blocks.length);

// ---------------------------------------------------------------------------
// 9. Create schematic + pages, draw block frames, place components
// ---------------------------------------------------------------------------
const schUuid = await eda.dmt_Schematic.createSchematic();
if (!schUuid) throw new Error('no schematic');
await eda.dmt_Project.waitForReady(schUuid, 120000);
let schInfo = await eda.dmt_Schematic.getSchematicInfo(schUuid);
if (!schInfo || !schInfo.page || !schInfo.page.length) throw new Error('schematic has no page');
const pageUuidList = [schInfo.page[0].uuid];
for (let i = 1; i < usedPages.length; i++) {
  const u = await eda.dmt_Schematic.createSchematicPage(schUuid);
  if (!u) throw new Error('cannot create page ' + (i + 1));
  pageUuidList.push(u);
}
await eda.dmt_Project.waitForReady(schUuid, 120000);

const pageName = (idx) => 'P' + (idx + 1) + '_' + usedPages[idx].blocks.map((b) => b.key).slice(0, 3).join('_');
const pageResults = [];
const wireSegments = []; // committed / planned {net, x1,y1,x2,y2, page}

for (let pi = 0; pi < usedPages.length; pi++) {
  const pg = usedPages[pi];
  const uuid = pageUuidList[pi];
  const name = pageName(pi);
  pg.name = name;
  pg.uuid = uuid;
  const tab = await eda.dmt_EditorControl.openDocument(uuid);
  if (!tab || !(await eda.dmt_EditorControl.waitForDocumentReady(tab))) throw new Error('page not ready: ' + name);
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 });
  try { await eda.dmt_Schematic.modifySchematicPageName(uuid, name); } catch (e) { note('page rename failed: ' + e); }
  try {
    const pi2 = await eda.dmt_Schematic.getSchematicPageInfo(uuid);
    const keys = Object.keys((pi2 && pi2.titleBlockData) || {});
    const tb = {};
    const projName = String(meta.name || 'BoardBlocks');
    if (keys.includes('Company')) tb.Company = { showTitle: false, showValue: true, value: 'BoardBlocks' };
    if (keys.includes('Description')) tb.Description = { showTitle: false, showValue: true, value: String(meta.description || '').slice(0, 70) };
    if (keys.includes('Version')) tb.Version = { showTitle: false, showValue: false, value: 'V1.0' };
    if (keys.includes('Part Number')) tb['Part Number'] = { showTitle: false, showValue: true, value: String(meta.project_id || '') };
    if (keys.includes('Name')) tb.Name = { showTitle: false, showValue: true, value: name };
    if (keys.includes('Project')) tb.Project = { showTitle: false, showValue: true, value: projName };
    if (keys.includes('Title')) tb.Title = { showTitle: false, showValue: true, value: projName + ' / ' + name };
    if (keys.includes('Sheet')) tb.Sheet = { showTitle: false, showValue: true, value: name };
    if (Object.keys(tb).length) await eda.dmt_Schematic.modifySchematicPageTitleBlock(true, tb);
  } catch (e) { note('title block failed: ' + e); }

  // frames + titles
  for (const b of pg.blocks) {
    try {
      await eda.sch_PrimitiveRectangle.create(b.left, PAGE_H - b.top, b.width, b.height, 0, 0, '#1F3864', 'none', 2, 0, 'None');
      await eda.sch_PrimitiveText.create(b.left + BLOCK_PAD, PAGE_H - b.top - 10, b.title, 0, '#1F3864', 'Arial', 20, true, false, false, 1);
    } catch (e) { note('frame failed: ' + b.key + ' :: ' + e); }
  }

  // place components on a uniform grid inside each block
  for (const b of pg.blocks) {
    for (let i = 0; i < b.components.length; i++) {
      const c = b.components[i];
      const col = i % b.cols;
      const row = Math.floor(i / b.cols);
      const cellLeft = b.left + BLOCK_PAD + col * b.cellW + (b.cellW - c.w) / 2;
      const cellTop = b.top + BLOCK_TITLE_H + BLOCK_PAD + row * b.cellH + (b.cellH - c.h) / 2;
      const desiredMinX = cellLeft;
      const desiredMaxY = PAGE_H - cellTop;
      let anchorX = desiredMinX - c.bb.minX;
      let anchorY = desiredMaxY - c.bb.maxY;
      if (c.geom && Array.isArray(c.geom.pins) && c.geom.pins.length) {
        const rxs = [], rys = [];
        for (const gp of c.geom.pins) {
          const [ox, oy] = rotateOffset(Number(gp.x) || 0, Number(gp.y) || 0, c.rot);
          rxs.push(ox);
          rys.push(oy);
        }
        anchorX += gridShift(rxs, GRID);
        anchorY += gridShift(rys, GRID);
      }
      c.anchorX = anchorX; c.anchorY = anchorY;
      c.page = pi; c.pageUuid = uuid; c.blockKey = b.key;
      c.cell = { left: cellLeft, top: cellTop };
      try {
        const comp = await eda.sch_PrimitiveComponent.create(c.match, anchorX, anchorY, undefined, c.rot, false, true, true);
        c.primitiveId = comp.getState_PrimitiveId();
        try {
          const props = { designator: c.ref, name: c.mpn || c.libName };
          if (c.supplierId) props.supplierId = c.supplierId;
          await eda.sch_PrimitiveComponent.modify(c.primitiveId, props);
        } catch (e) { note('annotate failed: ' + c.ref + ' :: ' + e); }
        const refreshed = await eda.sch_PrimitiveComponent.get(c.primitiveId);
        c.actualDesignator = refreshed ? refreshed.getState_Designator() : c.ref;
        const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
        c.pins = (pins || []).map((p) => ({ number: String(p.pinNumber || ''), name: String(p.pinName || ''), x: Number(p.x), y: Number(p.y) }));
        if (c.pins.length) {
          const dx = gridShift(c.pins.map((p) => p.x), GRID);
          const dy = gridShift(c.pins.map((p) => p.y), GRID);
          if (dx > 0.05 || dy > 0.05) {
            try {
              await eda.sch_PrimitiveComponent.modify(c.primitiveId, { x: anchorX + dx, y: anchorY + dy });
              const p2 = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
              c.pins = (p2 || []).map((p) => ({ number: String(p.pinNumber || ''), name: String(p.pinName || ''), x: Number(p.x), y: Number(p.y) }));
              anchorX += dx; anchorY += dy; c.anchorX = anchorX; c.anchorY = anchorY;
            } catch (e) { note('grid snap failed: ' + c.ref + ' :: ' + e); }
          }
        }
        try { c.bbox = await eda.sch_Primitive.getPrimitivesBBox([c.primitiveId]); } catch (e) { c.bbox = null; }
      } catch (e) {
        note('placement failed: ' + c.ref + ' :: ' + e);
        c.placementError = String(e);
        missing.push({ ref: c.ref, mpn: c.mpn, category: c.category, package: c.package, reason: 'placement failed: ' + e, candidates: [] });
        c.failed = true;
      }
    }
  }
  pageResults.push({ index: pi, name, uuid, blocks: pg.blocks, components: pg.blocks.flatMap((b) => b.components).filter((c) => !c.failed) });
}
await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 }).catch(() => null);

// ---------------------------------------------------------------------------
// 10. Connectivity: resolve pins, power flags, local wires, net ports
// ---------------------------------------------------------------------------
function pinSide(c, pin) {
  if (c.bbox) {
    if (pin.x <= c.bbox.minX + 3) return 'left';
    if (pin.x >= c.bbox.maxX - 3) return 'right';
    if (pin.y >= c.bbox.maxY - 3) return 'top';
    if (pin.y <= c.bbox.minY + 3) return 'bottom';
  }
  if (c.anchorX != null) {
    if (pin.x < c.anchorX - 1) return 'left';
    if (pin.x > c.anchorX + 1) return 'right';
    if (pin.y > c.anchorY + 1) return 'top';
    return 'bottom';
  }
  return 'right';
}
function pinRotation(side) {
  if (side === 'left') return 180;
  if (side === 'top') return 90;
  if (side === 'bottom') return 270;
  return 0;
}
function resolvePin(c, token) {
  if (!c || !c.pins) return null;
  const t = String(token || '').trim();
  const tn = norm(t);
  return c.pins.find((p) => p.number === t)
    || c.pins.find((p) => norm(p.name) === tn)
    || c.pins.find((p) => norm(p.number) === tn)
    || c.pins.find((p) => norm(p.name).startsWith(tn) && tn.length >= 2)
    || null;
}
for (const pr of pageResults) {
  for (const b of pr.blocks) for (const c of b.components) { c.page = pr.index; c.pageUuid = pr.uuid; c.blockKey = b.key; }
}
const refPage = new Map();
for (const pr of pageResults) for (const c of pr.components) refPage.set(c.ref, pr.index);

const resolvedNets = [];
const unresolved = [];
for (const [name, pins] of netPins) {
  const resolved = [];
  for (const p of pins) {
    const c = byRef.get(p.ref);
    if (!c || c.failed) continue;
    const pin = resolvePin(c, p.pin);
    if (!pin) { unresolved.push({ net: name, pin: p.ref + '.' + p.pin, reason: 'pin not found on symbol' }); continue; }
    resolved.push({ ref: p.ref, component: c, pin, net: name, page: c.page, block: c.blockKey });
  }
  if (resolved.length) resolvedNets.push({ name, pins: resolved, power: isPowerNet(name), ground: isGroundNet(name) });
}

function pinsOverlap(a, b) { return Math.abs(a.x - b.x) < EPS && Math.abs(a.y - b.y) < EPS; }
function pointOnSeg(px, py, s, tol) {
  const t = tol == null ? EPS : tol;
  if (Math.abs(s.x1 - s.x2) < EPS) {
    if (Math.abs(px - s.x1) > t) return false;
    const y0 = Math.min(s.y1, s.y2), y1 = Math.max(s.y1, s.y2);
    return py >= y0 - t && py <= y1 + t;
  }
  if (Math.abs(py - s.y1) > t) return false;
  const x0 = Math.min(s.x1, s.x2), x1 = Math.max(s.x1, s.x2);
  return px >= x0 - t && px <= x1 + t;
}
function insideBox(pt, box, pad) {
  if (!box) return false;
  const p = pad == null ? 3 : pad;
  return pt.x >= box.minX - p && pt.x <= box.maxX + p && pt.y >= box.minY - p && pt.y <= box.maxY + p;
}
function escapePoint(leg, pageIndex) {
  const side = pinSide(leg.component, leg.pin);
  const dir = side === 'left' ? [-1, 0] : side === 'right' ? [1, 0] : side === 'top' ? [0, 1] : [0, -1];
  const comps = pageResults[pageIndex].components;
  const pins = pinPointsByPage.get(pageIndex) || [];
  for (const dist of [WIRE_STUB, WIRE_STUB * 2, WIRE_STUB + 10, WIRE_STUB * 3]) {
    const e = { x: leg.pin.x + dir[0] * dist, y: leg.pin.y + dir[1] * dist, page: pageIndex };
    let bad = false;
    for (const c of comps) {
      if (c.ref === leg.ref) continue;
      if (c.bbox && insideBox(e, c.bbox, 2)) { bad = true; break; }
    }
    if (!bad) {
      for (const p of pins) {
        if (p.net === leg.net) continue;
        if (Math.abs(p.x - e.x) < 0.6 && Math.abs(p.y - e.y) < 0.6) { bad = true; break; }
      }
    }
    if (!bad) return e;
  }
  return { x: leg.pin.x + dir[0] * WIRE_STUB, y: leg.pin.y + dir[1] * WIRE_STUB, page: pageIndex };
}
const pinPointsByPage = new Map();
const pinNetByRefNumber = new Map();
const netPointsByPage = new Map();
for (const net of resolvedNets) {
  for (const p of net.pins) pinNetByRefNumber.set(p.ref + '|' + p.pin.number, net.name);
}
for (const pr of pageResults) {
  const pts = [];
  for (const c of pr.components) for (const p of (c.pins || [])) pts.push({ x: p.x, y: p.y, ref: c.ref, number: p.number, net: pinNetByRefNumber.get(c.ref + '|' + p.number) || '' });
  pinPointsByPage.set(pr.index, pts);
  netPointsByPage.set(pr.index, []);
}
function segKey(s) {
  const vert = Math.abs(s.x1 - s.x2) < EPS;
  if (vert) return 'V|' + r1(Math.min(s.x1, s.x2)) + '|' + r1(Math.min(s.y1, s.y2)) + '|' + r1(Math.max(s.y1, s.y2));
  return 'H|' + r1(Math.min(s.y1, s.y2)) + '|' + r1(Math.min(s.x1, s.x2)) + '|' + r1(Math.max(s.x1, s.x2));
}
function segCollinearOverlap(a, b) {
  const av = Math.abs(a.x1 - a.x2) < EPS, bv = Math.abs(b.x1 - b.x2) < EPS;
  if (av !== bv) return false;
  if (av) {
    if (Math.abs(a.x1 - b.x1) > EPS) return false;
    const a0 = Math.min(a.y1, a.y2), a1 = Math.max(a.y1, a.y2), b0 = Math.min(b.y1, b.y2), b1 = Math.max(b.y1, b.y2);
    return Math.min(a1, b1) - Math.max(a0, b0) > EPS;
  }
  if (Math.abs(a.y1 - b.y1) > EPS) return false;
  const a0 = Math.min(a.x1, a.x2), a1 = Math.max(a.x1, a.x2), b0 = Math.min(b.x1, b.x2), b1 = Math.max(b.x1, b.x2);
  return Math.min(a1, b1) - Math.max(a0, b0) > EPS;
}
function segCross(a, b) {
  const av = Math.abs(a.x1 - a.x2) < EPS, bv = Math.abs(b.x1 - b.x2) < EPS;
  if (av === bv) return false;
  const v = av ? a : b, h = av ? b : a;
  const x = v.x1, y = h.y1;
  const vy0 = Math.min(v.y1, v.y2), vy1 = Math.max(v.y1, v.y2);
  const hx0 = Math.min(h.x1, h.x2), hx1 = Math.max(h.x1, h.x2);
  return x > hx0 + EPS && x < hx1 - EPS && y > vy0 + EPS && y < vy1 - EPS;
}
function segHitsBBox(s, box, pad) {
  const p = pad == null ? 3 : pad;
  const bx0 = box.minX - p, bx1 = box.maxX + p, by0 = box.minY - p, by1 = box.maxY + p;
  const vertical = Math.abs(s.x1 - s.x2) < EPS;
  if (vertical) {
    const x = s.x1;
    const y0 = Math.min(s.y1, s.y2), y1 = Math.max(s.y1, s.y2);
    return x >= bx0 && x <= bx1 && Math.min(y1, by1) - Math.max(y0, by0) > EPS;
  }
  const y = s.y1;
  const x0 = Math.min(s.x1, s.x2), x1 = Math.max(s.x1, s.x2);
  return y >= by0 && y <= by1 && Math.min(x1, bx1) - Math.max(x0, bx0) > EPS;
}
function planSegments(net, pts) {
  const segs = [];
  for (let i = 0; i + 1 < pts.length; i++) {
    const a = pts[i], b = pts[i + 1];
    if (Math.abs(a.x - b.x) < EPS && Math.abs(a.y - b.y) < EPS) continue;
    if (Math.abs(a.x - b.x) > EPS && Math.abs(a.y - b.y) > EPS) return null;
    segs.push({ net, x1: a.x, y1: a.y, x2: b.x, y2: b.y, page: a.page });
  }
  return segs;
}
function routeBetween(escA, escB, net, pageIndex) {
  const candidates = [];
  const pagePins = pinPointsByPage.get(pageIndex) || [];
  const netPoints = netPointsByPage.get(pageIndex) || [];
  const comps = pageResults[pageIndex].components;
  const push = (mid) => {
    const segs = planSegments(net, [escA, ...mid, escB]);
    if (!segs) return;
    let overlap = 0, cross = 0, hit = 0, blocked = 0;
    for (const s of segs) {
      for (const c of comps) if (c.bbox && segHitsBBox(s, c.bbox, 3)) hit++;
      for (const o of wireSegments) {
        if (o.page !== pageIndex) continue;
        if (segCollinearOverlap(s, o)) overlap++;
        else if (segCross(s, o)) cross++;
        if (o.net !== net && (pointOnSeg(o.x1, o.y1, s, 0.6) || pointOnSeg(o.x2, o.y2, s, 0.6))) blocked++;
      }
      for (const p of pagePins) {
        if (p.net === net) continue;
        if (pointOnSeg(p.x, p.y, s, 0.6)) { blocked++; break; }
      }
      for (const p of netPoints) {
        if (p.net === net) continue;
        if (pointOnSeg(p.x, p.y, s, 0.6)) { blocked++; break; }
      }
    }
    for (let i = 1; i + 1 < mid.length; i++) {
      const v = mid[i];
      for (const o of wireSegments) {
        if (o.page !== pageIndex || o.net === net) continue;
        if (pointOnSeg(v.x, v.y, o, 0.6)) { blocked++; break; }
      }
    }
    candidates.push({ segs, overlap, cross, hit, blocked });
  };
  const offsets = [0, 20, -20, 40, -40, 60, -60, 80, -80, 100, -100];
  if (Math.abs(escA.x - escB.x) < EPS || Math.abs(escA.y - escB.y) < EPS) {
    push([]);
  } else {
    for (const off of offsets) push([{ x: escB.x, y: escA.y + off, page: pageIndex }]);
    for (const off of offsets) push([{ x: escA.x + off, y: escB.y, page: pageIndex }]);
  }
  candidates.sort((x, y) => (x.overlap * 100000 + x.blocked * 10000 + x.hit * 1000 + x.cross) - (y.overlap * 100000 + y.blocked * 10000 + y.hit * 1000 + y.cross));
  const best = candidates[0];
  return best && best.overlap === 0 && best.blocked === 0 && best.hit === 0 ? best : null;
}
async function tryDirectWire(pa, pb, net) {
  if (pa.page !== pb.page) return false;
  const pageIndex = pa.page;
  const pagePins = pinPointsByPage.get(pageIndex) || [];
  const netPoints = netPointsByPage.get(pageIndex) || [];
  const comps = pageResults[pageIndex].components;
  const candidates = [];
  const push = (mid) => {
    const segs = planSegments(net, [pa.pin, ...mid, pb.pin]);
    if (!segs) return;
    for (const s of segs) s.page = pageIndex;
    let bad = 0, cross = 0;
    for (const s of segs) {
      for (const c of comps) if (c.bbox && segHitsBBox(s, c.bbox, 3)) bad++;
      for (const o of wireSegments) {
        if (o.page !== pageIndex) continue;
        if (segCollinearOverlap(s, o)) { bad++; break; }
        if (segCross(s, o)) cross++;
        if (o.net !== net && (pointOnSeg(o.x1, o.y1, s, 0.6) || pointOnSeg(o.x2, o.y2, s, 0.6))) { bad++; break; }
      }
      for (const p of pagePins) {
        if (p.net === net) continue;
        if (pinsOverlap(p, pa.pin) || pinsOverlap(p, pb.pin)) continue;
        if (pointOnSeg(p.x, p.y, s, 0.6)) { bad++; break; }
      }
      for (const p of netPoints) {
        if (p.net === net) continue;
        if (pointOnSeg(p.x, p.y, s, 0.6)) { bad++; break; }
      }
    }
    candidates.push({ segs, bad, cross });
  };
  if (Math.abs(pa.pin.x - pb.pin.x) < EPS || Math.abs(pa.pin.y - pb.pin.y) < EPS) push([]);
  push([{ x: pb.pin.x, y: pa.pin.y, page: pageIndex }]);
  push([{ x: pa.pin.x, y: pb.pin.y, page: pageIndex }]);
  candidates.sort((a, b) => (a.bad * 1000 + a.cross) - (b.bad * 1000 + b.cross));
  const best = candidates[0];
  if (!best || best.bad > 0) return false;
  try {
    const w = await createWireSafe(best.segs);
    wires.push({ net, page: pageIndex, kind: 'local2', line: best.segs.map((s) => [s.x1, s.y1, s.x2, s.y2]), id: w && w.getState_PrimitiveId() });
    commitSegments(best.segs);
    return true;
  } catch (e) {
    note('wire failed: ' + net + ' :: ' + e);
    failedRoutes.push({ net, page: pageIndex, segs: best.segs, endpoints: [{ ref: pa.ref, pin: pa.pin.number, x: pa.pin.x, y: pa.pin.y }, { ref: pb.ref, pin: pb.pin.number, x: pb.pin.x, y: pb.pin.y }] });
    return false;
  }
}
function commitSegments(segs) {
  for (const s of segs) wireSegments.push(s);
  return segs;
}
async function createWire(segs) {
  const pts = [];
  for (let i = 0; i < segs.length; i++) {
    if (i === 0) pts.push(segs[i].x1, segs[i].y1);
    pts.push(segs[i].x2, segs[i].y2);
  }
  if (pts.length < 4) return null;
  return eda.sch_PrimitiveWire.create(pts, segs[0].net);
}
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
async function createWireSafe(segs) {
  await ensurePage(segs[0].page);
  let lastErr = null;
  for (let k = 0; k < 3; k++) {
    try { return await createWire(segs); }
    catch (e) {
      lastErr = e;
      await new Promise((r) => eda.sys_Timer.setTimeoutTimer('wire_retry_' + k + '_' + Date.now(), 400, r));
      await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 30000 }).catch(() => null);
    }
  }
  throw lastErr || new Error('wire failed');
}
async function portAt(pin, net, side, pageIndex) {
  const info = { net, x: pin.x, y: pin.y };
  try {
    await ensurePage(pageIndex);
    // Use a real schematic NET LABEL (not a hierarchical net port).
    await eda.sch_PrimitiveAttribute.createNetLabel(pin.x, pin.y, net);
    const list = netPointsByPage.get(pageIndex);
    if (list) list.push({ x: pin.x, y: pin.y, net });
    return info;
  } catch (e) { note('net label failed: ' + net + ' @' + pin.x + ',' + pin.y + ' :: ' + e); return null; }
}
const ports = [];
const powerFlags = [];
const wires = [];
const unconnected = [];
const failedRoutes = [];

for (const net of resolvedNets) {
  const name = net.name;
  if (net.ground || net.power) {
    for (const p of net.pins) {
      const side = pinSide(p.component, p.pin);
      const dir = side === 'left' ? [-1, 0] : side === 'right' ? [1, 0] : side === 'top' ? [0, 1] : [0, -1];
      try {
        await ensurePage(p.page);
        // Put the power symbol directly on the pin: no stub wire means no
        // overlapping collinear segments with adjacent signal labels.
        await eda.sch_PrimitiveComponent.createNetFlag(net.ground ? 'Ground' : 'Power', name, p.pin.x, p.pin.y, 0, false);
        const np = netPointsByPage.get(p.page);
        if (np) np.push({ x: p.pin.x, y: p.pin.y, net: name });
        powerFlags.push({ net: name, page: p.page, x: p.pin.x, y: p.pin.y, ref: p.ref, pin: p.pin.number });
      } catch (e) { note('power flag failed: ' + name + ' :: ' + e); }
    }
    continue;
  }

  // Short local connection only when the whole net is two pins in one block;
  // everything else uses named net ports, which keeps long/cross-block routing
  // readable and avoids stacking wires on top of each other.
  // MCU-local two-pin nets (crystal, decoupling, reset) get a short direct
  // wire when the collision planner can prove a clean path. Buses/interfaces
  // fall through to named net labels.
  if (net.pins.length === 2 && net.pins[0].page === net.pins[1].page && net.pins[0].block === net.pins[1].block) {
    const ok = await tryDirectWire(net.pins[0], net.pins[1], name);
    if (ok) continue;
  }
  for (const p of net.pins) {
    const info = await portAt(p.pin, name, pinSide(p.component, p.pin), p.page);
    if (info) ports.push({ net: name, page: p.page, ref: p.ref, pin: p.pin.number });
  }
}

// ---------------------------------------------------------------------------
// 11. Validation: readback wires, overlap detection, clipping
// ---------------------------------------------------------------------------
function segmentListFromWires(allWires) {
  const segs = [];
  for (const w of allWires) {
    const line = w.getState_Line ? w.getState_Line() : null;
    if (!line) continue;
    const flat = Array.isArray(line[0]) ? line.flat() : line;
    for (let i = 0; i + 3 < flat.length; i += 2) {
      segs.push({ net: w.getState_Net(), x1: flat[i], y1: flat[i + 1], x2: flat[i + 2], y2: flat[i + 3], id: w.getState_PrimitiveId() });
    }
  }
  return segs;
}
const validation = { pages: [], duplicateSegments: [], blockOverlaps: [], clippedComponents: [], componentOverlaps: [], wiresReadback: 0, segmentsReadback: 0 };
for (const pr of pageResults) {
  const tab = await eda.dmt_EditorControl.openDocument(pr.uuid);
  await eda.dmt_EditorControl.waitForDocumentReady(tab);
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 });
  let allWires = [];
  try { allWires = await eda.sch_PrimitiveWire.getAll(); } catch (e) { note('wire readback failed: ' + e); }
  const segs = segmentListFromWires(allWires || []);
  validation.wiresReadback += (allWires || []).length;
  validation.segmentsReadback += segs.length;
  for (let i = 0; i < segs.length; i++) {
    for (let j = i + 1; j < segs.length; j++) {
      if (segs[i].net === segs[j].net) continue;
      if (segCollinearOverlap(segs[i], segs[j])) {
        validation.duplicateSegments.push({ page: pr.name, a: segs[i], b: segs[j] });
      }
    }
  }
  const overlaps = [];
  for (let i = 0; i < pr.blocks.length; i++) {
    for (let j = i + 1; j < pr.blocks.length; j++) {
      const A = pr.blocks[i], B = pr.blocks[j];
      if (A.left < B.left + B.width && A.left + A.width > B.left && A.top < B.top + B.height && A.top + A.height > B.top) {
        overlaps.push({ a: A.key, b: B.key });
      }
    }
  }
  validation.blockOverlaps.push({ page: pr.name, overlaps });
  for (const b of pr.blocks) {
    for (const c of b.components) {
      if (c.failed || !c.bbox) continue;
      const inside = c.bbox.minX >= b.left - 2 && c.bbox.maxX <= b.left + b.width + 2 && c.bbox.minY >= PAGE_H - (b.top + b.height) - 2 && c.bbox.maxY <= PAGE_H - b.top + 2;
      const clipped = c.bbox.minX < 2 || c.bbox.maxX > PAGE_W - 2 || c.bbox.minY < 2 || c.bbox.maxY > PAGE_H - 2;
      if (!inside || clipped) validation.clippedComponents.push({ ref: c.ref, page: pr.name, block: b.key, bbox: c.bbox, insideBlock: inside, clipped });
    }
  }
  let compOverlap = null;
  try { compOverlap = await eda.sch_Document.checkComponentOverlaps(); } catch (e) { note('overlap check failed: ' + e); }
  if (compOverlap) validation.componentOverlaps.push({ page: pr.name, ...compOverlap });
}

// ---------------------------------------------------------------------------
// 12. ERC + SVG export
// ---------------------------------------------------------------------------
const svgExport = { name: null, b64: null, isZip: false };
let drc = [];
for (const pr of pageResults) {
  const tab = await eda.dmt_EditorControl.openDocument(pr.uuid);
  await eda.dmt_EditorControl.waitForDocumentReady(tab);
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 });
  try { await eda.sch_Document.save(); } catch (e) { note('save failed: ' + e); }
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 }).catch(() => null);
}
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
    return { ...v, pages: sheets, page: sheets[0] || '' };
  });
  drc = mapped;
  for (const pr of pageResults) {
    pr.erc = mapped.filter((v) => (v.pages || []).includes(pr.name) || (v.pages || []).length === 0);
  }
}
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
// 13. Result
// ---------------------------------------------------------------------------
const placementReport = placedSpecs.filter((c) => !c.failed).map((c) => ({
  ref: c.ref, mpn: c.mpn, kind: c.kind, block: c.blockKey || c.block, page: (c.page || 0) + 1,
  pageName: c.page != null && pageResults[c.page] ? pageResults[c.page].name : '',
  rotation: c.rot, designator: c.actualDesignator || c.ref,
  match: c.libName, librarySymbol: c.libSymbol, supplierId: c.supplierId, footprint: c.footprint,
  matchKind: c.matchKind, score: c.score, qty: c.qty,
  bbox: c.bbox || null, pins: c.pins || [],
}));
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
return {
  projectUuid: boardUuid,
  schematicUuid: schUuid,
  environment,
  pages: pageResults.map((pr) => ({
    name: pr.name, pageUuid: pr.uuid, count: pr.components.length,
    ports: ports.filter((p) => p.page === pr.index).length,
    labels: ports.filter((p) => p.page === pr.index).length,
    wires: wires.filter((w) => w.page === pr.index).length,
    blocks: pr.blocks.map((b) => ({ key: b.key, title: b.title, left: r1(b.left), top: r1(b.top), width: r1(b.width), height: r1(b.height), refs: b.components.filter((c) => !c.failed).map((c) => c.ref) })),
    components: pr.components.map((c) => ({ ref: c.ref, match: c.libName, supplierId: c.supplierId, block: c.blockKey, bbox: c.bbox || null })),
    erc: pr.erc,
  })),
  totalPlaced: placedSpecs.filter((c) => !c.failed).length,
  totalComponents: BOM.length,
  bomQtyTotal: BOM.reduce((a, c) => a + Number(c.qty || 1), 0),
  ports: ports.length,
  labels: ports.length,
  powerFlags: powerFlags.length,
  wires: wires.length,
  missing,
  unresolved,
  netConflicts,
  failedRoutes,
  drc,
  svg: svgExport,
  validation,
  placement: placementReport,
  schemaVersion: 2,
  generator: 'boardblocks/eda_schematic.js',
  log,
};
