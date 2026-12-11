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
const BLOCK_PAD = 20;
const BLOCK_TITLE_H = 30;
const GRID = 10;
const EPS = 0.6;
const ESCAPE = 10;
const LABEL_FONT = 9;
const LABEL_PITCH = 18;
const LABEL_GAP = 30;      // pin escape to the label lane
const LABEL_MARGIN = 10;   // page margin for labels

const log = [];
function note(msg) { log.push(String(msg)); }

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

async function findMatch(c, sysUuid) {
  const kind = kindOf(c);
  c.kind = kind;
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
function gridShift(values, grid) {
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
// 7. Prepare placement list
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
try { await eda.dmt_Project.modifyProjectFriendlyName(boardUuid, safeAscii(meta.board_name || meta.title, 'BoardBlocks / EDA generated')); } catch (e) {}

const sysUuid = await eda.lib_LibrariesList.getSystemLibraryUuid();

const missing = [];
const placedSpecs = [];
let pendingMcu = null;
for (const c of BOM) {
  const found = await findMatch(c, sysUuid);
  const rec = {
    ref: String(c.ref || ''), mpn: String(c.mpn || c.value || ''), lcsc: String(c.lcsc || '').toUpperCase(),
    category: String(c.category || ''), package: String(c.package || ''), qty: Number(c.qty || 1), kind: found.kind,
    matchKind: found.matchKind || '', score: found.score || 0,
    match: found.match || null,
  };
  if (!found.match) {
    const miss = {
      ref: rec.ref, mpn: rec.mpn, category: rec.category, package: rec.package,
      kind: rec.kind, pin_count: Number(c.pin_count || 0) || pinCountFromText(c.package || ''),
      reason: found.reason, candidates: found.candidates || [],
      pending: !!found.pending,
    };
    missing.push(miss);
    if (rec.kind === 'mcu' || found.pending) {
      pendingMcu = {
        ref: rec.ref, mpn: rec.mpn, lcsc: rec.lcsc, package: rec.package,
        pin_count: miss.pin_count, reason: found.reason,
        source: 'lceda-pro system library / half-offline',
        candidates: found.candidates || [],
      };
    }
    note('MISSING ' + rec.ref + ' ' + rec.mpn + ' :: ' + found.reason);
    continue;
  }
  const row = found.match;
  rec.candidates = found.candidates || [];
  rec.raw = found.raw || [];
  rec.supplierId = supplierIdOf(row);
  rec.libSymbol = String(row.symbolName || row.name || '');
  rec.libName = String(row.name || '');
  rec.footprint = String(row.footprintName || '');
  rec.designator = rec.ref;
  const geom = await symbolGeometry(row);
  rec.geom = geom;
  if (geom) {
    const full = geom.fullBBox || geom.bodyBBox;
    rec.rot = 0;
    const bb = transformBBox(full, 0);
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
// 8. Net graph (data only, no coordinates)
// ---------------------------------------------------------------------------
const netPins = new Map();
const pinNet = new Map();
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
const refNets = new Map();
for (const [name, pins] of netPins) {
  for (const p of pins) {
    if (!refNets.has(p.ref)) refNets.set(p.ref, new Map());
    refNets.get(p.ref).set(name, p.pin);
  }
}
function sharedNets(a, b) {
  const out = [];
  const na = refNets.get(a.ref), nb = refNets.get(b.ref);
  if (!na || !nb) return out;
  for (const [name, pin] of na) {
    if (!nb.has(name)) continue;
    if (isPowerNet(name) || isGroundNet(name)) continue;
    out.push({ net: name, aPin: pin, bPin: nb.get(name) });
  }
  return out;
}

// ---------------------------------------------------------------------------
// 9. Block assignment: category baseline + net affinity (no ref tables)
// ---------------------------------------------------------------------------
const baseBlocks = new Map(placedSpecs.map((p) => [p.ref, baseBlock(p.kind)]));
for (const p of placedSpecs) {
  p.block = baseBlocks.get(p.ref);
  if (p.kind === 'connector') {
    const refNetNames = [];
    for (const [n, pins] of netPins) if (pins.some((x) => x.ref === p.ref)) refNetNames.push(n);
    if (refNetNames.some((n) => isPowerNet(n) || isGroundNet(n)) && /usb|power|dc|jack|type-?c/i.test(low(p.mpn) + ' ' + low(p.category))) p.block = 'POWER';
  }
}
// Power and ground nets are global and must not attract parts.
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
    p.block = val && val.v <= 1e5 ? 'MCU' : 'POWER';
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
    missing, pendingMcu,
    blocks: activeBlocks.map((b) => ({ key: b.key, title: b.title, refs: b.components.map((c) => c.ref) })),
    log,
  };
}

// ---------------------------------------------------------------------------
// 10. Connectivity-aware ordering inside each block
// ---------------------------------------------------------------------------
function orderBlockComponents(b) {
  const members = b.components.slice();
  const degree = new Map(members.map((c) => [c.ref, 0]));
  for (let i = 0; i < members.length; i++) {
    for (let j = i + 1; j < members.length; j++) {
      const n = sharedNets(members[i], members[j]).length;
      if (n) { degree.set(members[i].ref, degree.get(members[i].ref) + n); degree.set(members[j].ref, degree.get(members[j].ref) + n); }
    }
  }
  const area = (c) => c.w * c.h;
  const remaining = members.slice();
  const ordered = [];
  // Seed: the most connected symbol (usually the MCU/RTC/module).
  remaining.sort((a, b) => degree.get(b.ref) - degree.get(a.ref) || area(b) - area(a) || String(a.ref).localeCompare(String(b.ref)));
  ordered.push(remaining.shift());
  while (remaining.length) {
    let best = null, bestScore = -1, bestIdx = -1;
    for (let i = 0; i < remaining.length; i++) {
      const c = remaining[i];
      let shared = 0;
      for (const o of ordered) shared += sharedNets(o, c).length;
      const score = shared * 1000 + degree.get(c.ref) + (area(c) > 4000 ? 1 : 0);
      if (score > bestScore) { bestScore = score; best = c; bestIdx = i; }
    }
    ordered.push(best);
    remaining.splice(bestIdx, 1);
  }
  b.components = ordered;
  return ordered;
}

// ---------------------------------------------------------------------------
// 11. Relative placement inside a block (data driven)
// ---------------------------------------------------------------------------
function geomPinForToken(c, token) {
  if (!c.geom || !Array.isArray(c.geom.pins)) return null;
  const t = String(token || '').trim();
  const tn = norm(t);
  return c.geom.pins.find((p) => String(p.pinNumber || '') === t)
    || c.geom.pins.find((p) => norm(p.pinName) === tn)
    || c.geom.pins.find((p) => norm(p.pinNumber) === tn)
    || c.geom.pins.find((p) => norm(p.pinName).startsWith(tn) && tn.length >= 2)
    || null;
}
function pinOffset(c, gp) {
  const [ox, oy] = rotateOffset(Number(gp.x) || 0, Number(gp.y) || 0, c.rot || 0);
  return { x: ox, y: oy };
}
function pinSideOf(c, gp) {
  const o = pinOffset(c, gp);
  if (o.x <= c.bb.minX + 3) return 'left';
  if (o.x >= c.bb.maxX - 3) return 'right';
  if (o.y >= c.bb.maxY - 3) return 'top';
  if (o.y <= c.bb.minY + 3) return 'bottom';
  return 'right';
}
function anchorOf(c, relLeft, relTop) {
  return {
    x: relLeft - c.bb.minX,
    y: PAGE_H - relTop - c.bb.maxY,
  };
}
function pinPagePos(c, gp) {
  const o = pinOffset(c, gp);
  return { x: c.anchorX + o.x, y: c.anchorY + o.y };
}
function pinRelPos(c, gp) {
  const o = pinOffset(c, gp);
  return { x: c.relLeft + (o.x - c.bb.minX), y: c.relTop + (c.bb.maxY - o.y) };
}
// Placement boxes are top-down block-relative; context boxes are page y-up.
function relBoxOf(c) {
  return { l: c.relLeft, t: c.relTop, r: c.relLeft + c.w, b: c.relTop + c.h };
}
function pageBoxOf(c) {
  return {
    minX: c.anchorX + c.bb.minX, maxX: c.anchorX + c.bb.maxX,
    minY: c.anchorY + c.bb.minY, maxY: c.anchorY + c.bb.maxY,
  };
}
function boxesOverlap(a, b, pad) {
  const p = pad == null ? 0 : pad;
  return a.l < b.r + p && a.r > b.l - p && a.t < b.b + p && a.b > b.t - p;
}

function placeBlock(b) {
  const order = orderBlockComponents(b);
  const boxes = [];
  for (let i = 0; i < order.length; i++) {
    const c = order[i];
    if (i === 0) {
      c.relLeft = BLOCK_PAD;
      c.relTop = BLOCK_TITLE_H + BLOCK_PAD;
      boxes.push(relBoxOf(c));
      continue;
    }
    let best = null;
    for (const a of order.slice(0, i)) {
      const links = sharedNets(a, c);
      if (!links.length) continue;
      for (const link of links) {
        const agp = geomPinForToken(a, link.aPin);
        const cgp = geomPinForToken(c, link.bPin);
        if (!agp || !cgp) continue;
        const aPin = pinRelPos(a, agp);
        const cOff = pinOffset(c, cgp);
        const cPinOff = { x: cOff.x - c.bb.minX, y: c.bb.maxY - cOff.y };
        const side = pinSideOf(a, agp);
        const dirs = side === 'left' ? [[-1, 0]] : side === 'right' ? [[1, 0]] : side === 'top' ? [[0, -1]] : [[0, 1]];
        for (const [dx, dy] of dirs) {
          for (const gap of [30, 40, 60, 80, 100, 120, 150]) {
            for (const shift of [0, 20, -20, 40, -40, 60, -60, 80, -80]) {
              const tx = aPin.x + dx * gap + (dy !== 0 ? shift : 0);
              const ty = aPin.y + dy * gap + (dx !== 0 ? shift : 0);
              const relLeft = Math.round((tx - cPinOff.x) / GRID) * GRID;
              const relTop = Math.round((ty - cPinOff.y) / GRID) * GRID;
              if (relLeft < BLOCK_PAD - 400) continue;
              if (relTop < BLOCK_TITLE_H) continue;
              const box = { l: relLeft, t: relTop, r: relLeft + c.w, b: relTop + c.h };
              let bad = false;
              for (const other of boxes) { if (boxesOverlap(box, other, 8)) { bad = true; break; } }
              if (bad) continue;
              const cost = gap + Math.abs(shift) * 0.6;
              if (!best || cost < best.cost) best = { relLeft, relTop, cost, box };
            }
          }
        }
      }
    }
    if (!best) {
      const maxB = boxes.reduce((m, x) => Math.max(m, x.b), BLOCK_TITLE_H + BLOCK_PAD);
      const maxR = boxes.reduce((m, x) => Math.max(m, x.r), BLOCK_PAD);
      let relLeft = BLOCK_PAD;
      let relTop = maxB + 40;
      // wrap to the right when the row gets too tall for a sheet
      if (relTop > 520) { relTop = BLOCK_TITLE_H + BLOCK_PAD; relLeft = maxR + 40; }
      // find the first free spot in the current row
      for (let k = 0; k < 40; k++) {
        const box = { l: relLeft, t: relTop, r: relLeft + c.w, b: relTop + c.h };
        if (!boxes.some((o) => boxesOverlap(box, o, 8))) { best = { relLeft, relTop, box }; break; }
        relLeft += 40;
      }
      if (!best) best = { relLeft, relTop, box: { l: relLeft, t: relTop, r: relLeft + c.w, b: relTop + c.h } };
    }
    c.relLeft = best.relLeft; c.relTop = best.relTop;
    boxes.push(best.box);
  }
  const minL = Math.min(...order.map((c) => c.relLeft));
  const minT = Math.min(...order.map((c) => c.relTop));
  for (const c of order) {
    c.relLeft += BLOCK_PAD - minL;
    c.relTop += BLOCK_TITLE_H + BLOCK_PAD - minT;
    c.anchorX = c.relLeft - c.bb.minX;
    c.anchorY = PAGE_H - c.relTop - c.bb.maxY;
  }
  // Snap anchors so the symbol's pins land on the schematic grid (10 units).
  for (const c of order) {
    const rxs = [], rys = [];
    for (const gp of (c.geom && c.geom.pins) || []) {
      const o = pinOffset(c, gp);
      rxs.push(o.x); rys.push(o.y);
    }
    if (!rxs.length) continue;
    const dx = gridShift(rxs, GRID);
    const dy = gridShift(rys, GRID);
    if (dx > 0.05 || dy > 0.05) {
      c.relLeft += dx; c.relTop -= dy;
      c.anchorX += dx; c.anchorY += dy;
    }
  }
  b.content = {
    minX: Math.min(...order.map((c) => c.relLeft)),
    maxX: Math.max(...order.map((c) => c.relLeft + c.w)),
    minY: Math.min(...order.map((c) => PAGE_H - c.relTop - c.h)),
    maxY: Math.max(...order.map((c) => PAGE_H - c.relTop)),
  };
}
for (const b of activeBlocks) placeBlock(b);

// ---------------------------------------------------------------------------
// 12. Connectivity planning in block-relative page coordinates
// ---------------------------------------------------------------------------
function resolveGeomLeg(leg) {
  const c = byRef.get(leg.ref);
  if (!c || !c.geom) return null;
  const gp = geomPinForToken(c, leg.pin);
  if (!gp) return null;
  return { ref: leg.ref, component: c, geomPin: gp, net: leg.net, block: c.block, page: 0 };
}
const netLegs = new Map();
for (const [name, pins] of netPins) {
  const legs = [];
  for (const p of pins) {
    const leg = resolveGeomLeg({ ref: p.ref, pin: p.pin, net: name });
    if (leg) legs.push(leg);
  }
  if (legs.length) netLegs.set(name, legs);
}

// Segment helpers in block-relative coordinates.
function segVert(s) { return Math.abs(s.x1 - s.x2) < EPS; }
function segCollinearOverlap(a, b) {
  const av = segVert(a), bv = segVert(b);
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
  const av = segVert(a), bv = segVert(b);
  if (av === bv) return false;
  const v = av ? a : b, h = av ? b : a;
  const x = v.x1, y = h.y1;
  const vy0 = Math.min(v.y1, v.y2), vy1 = Math.max(v.y1, v.y2);
  const hx0 = Math.min(h.x1, h.x2), hx1 = Math.max(h.x1, h.x2);
  return x > hx0 + EPS && x < hx1 - EPS && y > vy0 + EPS && y < vy1 - EPS;
}
function pointOnSeg(px, py, s, tol) {
  const t = tol == null ? EPS : tol;
  if (segVert(s)) {
    if (Math.abs(px - s.x1) > t) return false;
    const y0 = Math.min(s.y1, s.y2), y1 = Math.max(s.y1, s.y2);
    return py >= y0 - t && py <= y1 + t;
  }
  if (Math.abs(py - s.y1) > t) return false;
  const x0 = Math.min(s.x1, s.x2), x1 = Math.max(s.x1, s.x2);
  return px >= x0 - t && px <= x1 + t;
}
function segHitsBox(s, box, pad) {
  const p = pad == null ? 3 : pad;
  const bx0 = box.minX - p, bx1 = box.maxX + p, by0 = box.minY - p, by1 = box.maxY + p;
  if (segVert(s)) {
    const x = s.x1, y0 = Math.min(s.y1, s.y2), y1 = Math.max(s.y1, s.y2);
    return x >= bx0 && x <= bx1 && Math.min(y1, by1) - Math.max(y0, by0) > EPS;
  }
  const y = s.y1, x0 = Math.min(s.x1, s.x2), x1 = Math.max(s.x1, s.x2);
  return y >= by0 && y <= by1 && Math.min(x1, bx1) - Math.max(x0, bx0) > EPS;
}

function planSegments(net, pts) {
  const segs = [];
  for (let i = 0; i + 1 < pts.length; i++) {
    const a = pts[i], b = pts[i + 1];
    if (Math.abs(a.x - b.x) < EPS && Math.abs(a.y - b.y) < EPS) continue;
    if (Math.abs(a.x - b.x) > EPS && Math.abs(a.y - b.y) > EPS) return null;
    segs.push({ net, x1: a.x, y1: a.y, x2: b.x, y2: b.y });
  }
  return segs;
}

// Collision context for one block. Segments and pins are in relative page coords.
function makeBlockContext(b) {
  const comps = b.components.map((c) => ({ c, box: pageBoxOf(c) }));
  const pins = [];
  for (const c of b.components) {
    for (const gp of (c.geom && c.geom.pins) || []) {
      pins.push({ ref: c.ref, x: c.anchorX + pinOffset(c, gp).x, y: c.anchorY + pinOffset(c, gp).y });
    }
  }
  return { comps, pins, segs: [] };
}
function pathBadSegs(segs, ctx, ownRefs, endpointPins) {
  let bad = 0, cross = 0;
  for (const s of segs) {
    for (const { c, box } of ctx.comps) {
      // A symbol's own body is allowed: some symbols (test points, crystals)
      // place the pin inside the body and the escape must cross it.
      if (ownRefs.includes(c.ref)) continue;
      if (segHitsBox(s, box, 3)) { bad++; break; }
    }
    for (const o of ctx.segs) {
      if (segCollinearOverlap(s, o)) { bad++; break; }
      if (segCross(s, o)) cross++;
      if (o.net !== s.net && (pointOnSeg(o.x1, o.y1, s, 0.6) || pointOnSeg(o.x2, o.y2, s, 0.6))) { bad++; break; }
    }
    for (const p of ctx.pins) {
      if ((endpointPins || []).some((e) => Math.abs(e.x - p.x) < 0.6 && Math.abs(e.y - p.y) < 0.6)) continue;
      if (pointOnSeg(p.x, p.y, s, 0.6)) { bad++; break; }
    }
    if (Math.min(s.x1, s.x2) < LABEL_MARGIN || Math.max(s.x1, s.x2) > PAGE_W - LABEL_MARGIN) bad += 0;
  }
  return { bad, cross };
}

function routePair(ctx, aLeg, bLeg, net) {
  const ac = aLeg.component, bc = bLeg.component;
  const aPin = pinPagePos(ac, aLeg.geomPin);
  const bPin = pinPagePos(bc, bLeg.geomPin);
  const aSide = pinSideOf(ac, aLeg.geomPin);
  const bSide = pinSideOf(bc, bLeg.geomPin);
  const dirOf = (side) => side === 'left' ? [-1, 0] : side === 'right' ? [1, 0] : side === 'top' ? [0, 1] : [0, -1];
  const ad = dirOf(aSide), bd = dirOf(bSide);
  const own = [ac.ref, bc.ref];
  const candidates = [];
  const push = (aEsc, bEsc, mid) => {
    const pts = [aPin, aEsc, ...mid, bEsc, bPin];
    const segs = planSegments(net, pts);
    if (!segs) return;
    const scored = pathBadSegs(segs, ctx, own, [aPin, bPin]);
    const len = segs.reduce((a, s) => a + Math.abs(s.x2 - s.x1) + Math.abs(s.y2 - s.y1), 0);
    candidates.push({ segs, bad: scored.bad, cross: scored.cross, len });
  };
  for (const ea of [ESCAPE, 20, 30, 40]) {
    for (const eb of [ESCAPE, 20, 30, 40]) {
      const aEsc = { x: aPin.x + ad[0] * ea, y: aPin.y + ad[1] * ea };
      const bEsc = { x: bPin.x + bd[0] * eb, y: bPin.y + bd[1] * eb };
      const midY = (aEsc.y + bEsc.y) / 2;
      const midX = (aEsc.x + bEsc.x) / 2;
      push(aEsc, bEsc, []);
      push(aEsc, bEsc, [{ x: bEsc.x, y: aEsc.y }]);
      push(aEsc, bEsc, [{ x: aEsc.x, y: bEsc.y }]);
      for (const off of [0, 20, -20, 40, -40, 60, -60, 80, -80, 100, -100]) {
        push(aEsc, bEsc, [{ x: aEsc.x, y: midY + off }, { x: bEsc.x, y: midY + off }]);
        push(aEsc, bEsc, [{ x: midX + off, y: aEsc.y }, { x: midX + off, y: bEsc.y }]);
      }
    }
  }
  candidates.sort((x, y) => (x.bad * 1e6 + x.cross * 1e4 + x.len) - (y.bad * 1e6 + y.cross * 1e4 + y.len));
  const best = candidates[0];
  if (!best || best.bad > 0 || best.cross > 0) return null;
  return best.segs;
}

function segsToPts(segs) {
  const pts = [];
  for (let i = 0; i < segs.length; i++) {
    if (i === 0) pts.push([segs[i].x1, segs[i].y1]);
    pts.push([segs[i].x2, segs[i].y2]);
  }
  return pts;
}
function samePt(a, b) { return Math.abs(a[0] - b[0]) < EPS && Math.abs(a[1] - b[1]) < EPS; }
function routeLocalGroup(ctx, legs, net) {
  if (legs.length < 2) return { wired: [], labels: legs.slice(), branches: 0, wires: [], failed: [] };
  const wired = [];
  const labels = [];
  const failed = [];
  const chains = [];
  const pending = legs.slice();
  const anchorRef = legs.reduce((best, l) => {
    const n = (l.component.geom && l.component.geom.pins ? l.component.geom.pins.length : 0);
    const bn = (best.component.geom && best.component.geom.pins ? best.component.geom.pins.length : 0);
    return n > bn ? l : best;
  }, legs[0]).component.ref;
  let seed = null;
  const pairs = [];
  for (let i = 0; i < pending.length; i++) {
    for (let j = i + 1; j < pending.length; j++) {
      const a = pinPagePos(pending[i].component, pending[i].geomPin);
      const b = pinPagePos(pending[j].component, pending[j].geomPin);
      const anchorBonus = (pending[i].component.ref === anchorRef ? 1 : 0) + (pending[j].component.ref === anchorRef ? 1 : 0);
      pairs.push({ i, j, d: Math.abs(a.x - b.x) + Math.abs(a.y - b.y) - anchorBonus * 500 });
    }
  }
  pairs.sort((a, b) => a.d - b.d);
  for (const pair of pairs) {
    const segs = routePair(ctx, pending[pair.i], pending[pair.j], net);
    if (segs) { seed = { pair, segs }; break; }
  }
  if (!seed) {
    for (const leg of legs) labels.push(leg);
    return { wired, labels, branches: 0, wires: [], failed: legs.slice() };
  }
  const aLeg = pending[seed.pair.i], bLeg = pending[seed.pair.j];
  ctx.segs.push(...seed.segs);
  const seedPts = segsToPts(seed.segs);
  chains.push({ pts: seedPts, refs: [aLeg, bLeg] });
  wired.push(aLeg, bLeg);
  const remaining = legs.filter((l) => l !== aLeg && l !== bLeg);
  let branches = 1;
  for (const leg of remaining) {
    let done = false;
    const targets = wired.slice().sort((x, y) => {
      const px = pinPagePos(leg.component, leg.geomPin);
      const ax = pinPagePos(x.component, x.geomPin);
      const ay = pinPagePos(y.component, y.geomPin);
      return (Math.abs(px.x - ax.x) + Math.abs(px.y - ax.y)) - (Math.abs(px.x - ay.x) + Math.abs(px.y - ay.y));
    });
    for (const t of targets) {
      const segs = routePair(ctx, t, leg, net);
      if (!segs) continue;
      const routePts = segsToPts(segs); // starts at the target pin, ends at the new pin
      const targetPin = [routePts[0][0], routePts[0][1]];
      let attached = false;
      for (const chain of chains) {
        const first = chain.pts[0];
        const last = chain.pts[chain.pts.length - 1];
        if (samePt(first, targetPin)) {
          chain.pts = routePts.slice().reverse().concat(chain.pts.slice(1));
          chain.refs.push(leg);
          attached = true;
        } else if (samePt(last, targetPin)) {
          chain.pts = chain.pts.concat(routePts.slice(1));
          chain.refs.push(leg);
          attached = true;
        }
        if (attached) break;
      }
      if (!attached) chains.push({ pts: routePts, refs: [t, leg] });
      ctx.segs.push(...segs);
      wired.push(leg);
      branches++;
      done = true;
      break;
    }
    if (!done) { labels.push(leg); failed.push(leg); }
  }
  return { wired, labels, branches, wires: chains.map((c) => ({ pts: c.pts, net })), failed };
}

const connectivityPlan = { directNets: [], localBranches: 0, failedRoutes: [], labels: [] };
for (const b of activeBlocks) {
  b.ctx = makeBlockContext(b);
  b.labelLegs = [];
  b.wirePolylines = [];
  for (const [name, legs] of netLegs) {
    if (isPowerNet(name) || isGroundNet(name)) continue;
    const group = legs.filter((l) => l.component.block === b.key);
    if (!group.length) continue;
    if (group.length >= 2) {
      const res = routeLocalGroup(b.ctx, group, name);
      connectivityPlan.localBranches += res.branches;
      for (const w of res.wires) b.wirePolylines.push(w);
      if (res.wired.length >= 2) {
        connectivityPlan.directNets.push({ net: name, block: b.key, legs: res.wired.map((l) => l.ref + '.' + l.geomPin.pinNumber) });
      }
      for (const leg of res.labels) b.labelLegs.push(leg);
      if (res.failed.length) connectivityPlan.failedRoutes.push({ net: name, block: b.key, legs: res.failed.map((l) => l.ref + '.' + l.geomPin.pinNumber) });
    } else {
      b.labelLegs.push(group[0]);
    }
  }
}

// ---------------------------------------------------------------------------
// 13. Label planning with collision-free fan-out (no stacked text)
// ---------------------------------------------------------------------------
function labelSize(text) {
  const s = String(text || '');
  return { w: Math.max(12, Math.round(s.length * LABEL_FONT * 0.58)), h: LABEL_FONT };
}
function labelBox(x, y, text, rotation) {
  const { w, h } = labelSize(text);
  if (rotation === 180) return { minX: x - w, maxX: x, minY: y - h, maxY: y };
  if (rotation === 90) return { minX: x - h, maxX: x, minY: y, maxY: y + w };
  if (rotation === 270) return { minX: x - h, maxX: x, minY: y - w, maxY: y };
  return { minX: x, maxX: x + w, minY: y, maxY: y + h };
}
function boxOverlapBox(a, b, pad) {
  const p = pad == null ? 2 : pad;
  return a.minX < b.maxX + p && a.maxX > b.minX - p && a.minY < b.maxY + p && a.maxY > b.minY - p;
}
function boxInsidePage(box) {
  // Planning happens in block-provisional coordinates; the block is shifted to
  // a page margin when packed, so only absurd extents are rejected here.
  return box.maxX - box.minX < 400 && box.maxY - box.minY < 400;
}
function stubHits(segs, leg, b) {
  for (const s of segs) {
    for (const { c, box } of b.ctx.comps) {
      if (c.ref === leg.ref) continue;
      if (segHitsBox(s, box, 3)) return true;
    }
    for (const o of b.ctx.segs) {
      if (o.net === leg.net) continue;
      if (segCollinearOverlap(s, o)) return true;
      if (segCross(s, o)) return true;
    }
    for (const p of b.ctx.pins) {
      if (Math.abs(p.x - leg.pin.x) < 0.6 && Math.abs(p.y - leg.pin.y) < 0.6) continue;
      if (pointOnSeg(p.x, p.y, s, 0.6)) return true;
    }
  }
  return false;
}
// Route a label stub from the pin to the label anchor. Straight first, then
// orthogonal L/Z detours around neighbouring symbols.
function routeStub(pin, anchor, leg, b) {
  const side = pinSideOf(leg.component, leg.geomPin);
  const dir = side === 'left' ? [-1, 0] : side === 'right' ? [1, 0] : side === 'top' ? [0, 1] : [0, -1];
  const candidates = [];
  const push = (pts) => {
    const segs = planSegments(leg.net, pts);
    if (!segs) return;
    if (stubHits(segs, leg, b)) return;
    const len = segs.reduce((a, s) => a + Math.abs(s.x2 - s.x1) + Math.abs(s.y2 - s.y1), 0);
    candidates.push({ pts, segs, len });
  };
  push([pin, anchor]);
  for (const esc of [ESCAPE, 20, 30, 40]) {
    const e = { x: pin.x + dir[0] * esc, y: pin.y + dir[1] * esc };
    for (const off of [0, 20, -20, 40, -40, 60, -60, 80, -80, 100, -100]) {
      push([pin, e, { x: e.x, y: pin.y + off }, { x: anchor.x, y: pin.y + off }, anchor]);
      push([pin, e, { x: pin.x + dir[0] * (esc + 30), y: e.y }, { x: pin.x + dir[0] * (esc + 30), y: anchor.y }, anchor]);
    }
  }
  candidates.sort((a, c) => a.len - c.len);
  return candidates[0] || null;
}

// Dense pins fan out sideways into label columns: every label sits on its own
// pin's axis, so text never stacks and stubs are single straight segments.
// Labels sit on their pins (like the reference sheet). Adjacent pins are 10
// units apart and the label font is 9, so rows never stack. If a symbol has a
// denser pitch, the label is nudged outward with a short straight stub.
function planLabels(b) {
  b.labels = [];
  const groups = new Map();
  for (const leg of b.labelLegs) {
    const c = leg.component;
    const gp = leg.geomPin;
    const side = pinSideOf(c, gp);
    if (!groups.has(side)) groups.set(side, []);
    groups.get(side).push({ leg, pin: pinPagePos(c, gp), side });
  }
  const placedBoxes = [];
  const rotationOf = (side) => side === 'left' ? 180 : side === 'right' ? 0 : side === 'top' ? 90 : 270;
  const order = ['left', 'right', 'top', 'bottom'];
  for (const side of order) {
    const items = (groups.get(side) || []).sort((a, b2) => {
      return side === 'left' || side === 'right' ? a.pin.y - b2.pin.y : a.pin.x - b2.pin.x;
    });
    for (const item of items) {
      const rotation = rotationOf(side);
      const dir = side === 'left' ? [-1, 0] : side === 'right' ? [1, 0] : side === 'top' ? [0, 1] : [0, -1];
      let placed = null;
      const tryAt = (dist, lateral) => {
        const anchor = {
          x: item.pin.x + dir[0] * dist + (dir[1] !== 0 ? lateral : 0),
          y: item.pin.y + dir[1] * dist + (dir[0] !== 0 ? lateral : 0),
        };
        const box = labelBox(anchor.x, anchor.y, item.leg.net, rotation);
        if (!boxInsidePage(box)) return false;
        if (placedBoxes.some((pb) => boxOverlapBox(box, pb, 0))) return false;
        if (b.ctx.comps.some(({ box: cb }) => boxOverlapBox(box, cb, 0))) return false;
        let stub = null;
        if (dist > 0) {
          const segs = planSegments(item.leg.net, [item.pin, anchor]);
          if (!segs) return false;
          if (stubHits(segs, item.leg, b)) return false;
          stub = { pts: [item.pin, anchor], segs };
        }
        placed = { ...item, anchor, rotation, box, stub };
        return true;
      };
      // 0 = directly on the pin; then nudge outward / stagger to find a free slot.
      for (const dist of [0, 10, 20, 30]) {
        for (const lateral of [0, 6, -6, 12, -12]) {
          if (tryAt(dist, lateral)) break;
        }
        if (placed) break;
      }
      if (!placed) {
        const anchor = { x: item.pin.x, y: item.pin.y };
        const box = labelBox(anchor.x, anchor.y, item.leg.net, rotation);
        placed = { ...item, anchor, rotation, box, stub: null, overlap: true };
      }
      placedBoxes.push(placed.box);
      if (placed.stub) b.ctx.segs.push(...placed.stub.segs);
      b.labels.push(placed);
    }
  }
  let minX = b.content.minX, maxX = b.content.maxX, minY = b.content.minY, maxY = b.content.maxY;
  for (const l of b.labels) {
    minX = Math.min(minX, l.box.minX - 6);
    maxX = Math.max(maxX, l.box.maxX + 6);
    minY = Math.min(minY, l.box.minY - 6);
    maxY = Math.max(maxY, l.box.maxY + 6);
  }
  for (const s of b.ctx.segs) {
    minX = Math.min(minX, s.x1, s.x2);
    maxX = Math.max(maxX, s.x1, s.x2);
    minY = Math.min(minY, s.y1, s.y2);
    maxY = Math.max(maxY, s.y1, s.y2);
  }
  b.bounds = { minX, maxX, minY, maxY };
  b.width = Math.ceil((maxX - minX + 2 * BLOCK_PAD) / GRID) * GRID;
  b.height = Math.ceil((maxY - minY + 2 * BLOCK_PAD + BLOCK_TITLE_H) / GRID) * GRID;
  b.width = Math.min(b.width, AREA_R - AREA_L);
  b.height = Math.min(b.height, AREA_B - AREA_T);
}
for (const b of activeBlocks) planLabels(b);

// ---------------------------------------------------------------------------
// 14. Shelf packing blocks into A4 pages
// ---------------------------------------------------------------------------
const packOrder = activeBlocks.slice().sort((a, b) => b.height - a.height || b.width - a.width || BLOCK_ORDER.indexOf(a.key) - BLOCK_ORDER.indexOf(b.key));
const pages = [];
let page = null;
function newPage() {
  page = { blocks: [], x: AREA_L, y: AREA_T, rowH: 0 };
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
  if (page.blocks.length && page.y + b.height > AREA_B) newPage();
  b.pageIndex = pages.length - 1;
  b.left = Math.round(page.x / GRID) * GRID;
  b.top = Math.round(page.y / GRID) * GRID;
  page.blocks.push(b);
  page.x = b.left + b.width + BLOCK_GAP;
  page.rowH = Math.max(page.rowH, b.height);
}
const usedPages = pages.filter((p) => p.blocks.length);
// shift planned coordinates from block-provisional space into final page space
for (const b of activeBlocks) {
  b.ox = b.left + BLOCK_PAD - (b.bounds.minX);
  b.oy = PAGE_H - b.top - (b.bounds.maxY + BLOCK_PAD + BLOCK_TITLE_H);
  // Keep every net object on the schematic grid: the block shift must be a
  // grid multiple or every pin/wire/label inherits the fractional offset.
  b.ox = Math.round(b.ox / GRID) * GRID;
  b.oy = Math.round(b.oy / GRID) * GRID;
}

// ---------------------------------------------------------------------------
// 15. Create schematic + pages, title block, frames, place components
// ---------------------------------------------------------------------------
const schUuid = await eda.dmt_Schematic.createSchematic();
if (!schUuid) throw new Error('no schematic');
await eda.dmt_Project.waitForReady(schUuid, 120000);
let schInfo = await eda.dmt_Schematic.getSchematicInfo(schUuid);
if (!schInfo || !schInfo.page || !schInfo.page.length) throw new Error('schematic has no page');
try { await eda.dmt_Schematic.modifySchematicName(schUuid, 'BoardBlocks'); } catch (e) { note('schematic rename failed: ' + e); }
const pageUuidList = [schInfo.page[0].uuid];
for (let i = 1; i < usedPages.length; i++) {
  const u = await eda.dmt_Schematic.createSchematicPage(schUuid);
  if (!u) throw new Error('cannot create page ' + (i + 1));
  pageUuidList.push(u);
}
await eda.dmt_Project.waitForReady(schUuid, 120000);

const pageName = (idx) => 'P' + (idx + 1) + '_' + usedPages[idx].blocks.map((b) => b.key).slice(0, 3).join('_');
const pageResults = [];
const titleBlocks = [];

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
  const title = safeAscii(meta.title, 'BoardBlocks');
  const board = safeAscii(meta.board_name, 'MAIN');
  const version = safeAscii(meta.version, 'V1.0');
  const versionShort = 'V' + version.replace(/^v/i, '').split('-')[0].split('.').slice(0, 2).join('.');
  const tb = {};
  try {
    const pi2 = await eda.dmt_Schematic.getSchematicPageInfo(uuid);
    const keys = Object.keys((pi2 && pi2.titleBlockData) || {});
    const put = (key, value, showTitle, showValue) => { if (keys.includes(key)) tb[key] = { showTitle: !!showTitle, showValue: !!showValue, value }; };
    put('Company', 'BoardBlocks', false, true);
    put('Description', String(meta.description || '').slice(0, 80), false, true);
    put('Version', versionShort, true, true);
    put('Part Number', safeAscii(meta.project_id, ''), false, true);
    put('Name', title, false, true);
    put('@Project Name', title, false, true);
    put('@Schematic Name', board, false, true);
    put('@Board Name', board, false, true);
    put('@Page Name', name, false, true);
    put('@Page No', pi + 1, false, true);
    put('@Page Count', usedPages.length, false, true);
    put('@Update Date', new Date().toISOString().slice(0, 10), false, false);
    if (Object.keys(tb).length) {
      await eda.dmt_Schematic.modifySchematicPageTitleBlock(true, tb);
    }
    titleBlocks.push({ page: name, title, board, version, page_no: pi + 1, page_count: usedPages.length, keys });
  } catch (e) {
    note('title block failed: ' + name + ' :: ' + e);
    titleBlocks.push({ page: name, title, board, version, page_no: pi + 1, page_count: usedPages.length, error: String(e) });
  }

  for (const b of pg.blocks) {
    try {
      await eda.sch_PrimitiveRectangle.create(b.left, PAGE_H - b.top, b.width, b.height, 0, 0, '#1F3864', 'none', 2, 0, 'None');
      await eda.sch_PrimitiveText.create(b.left + BLOCK_PAD, PAGE_H - b.top - 10, b.title, 0, '#1F3864', 'Arial', 18, true, false, false, 1);
    } catch (e) { note('frame failed: ' + b.key + ' :: ' + e); }
  }

  for (const b of pg.blocks) {
    for (const c of b.components) {
      const anchorX = c.anchorX + b.ox;
      const anchorY = c.anchorY + b.oy;
      c.finalAnchorX = anchorX; c.finalAnchorY = anchorY;
      c.page = pi; c.pageUuid = uuid; c.blockKey = b.key;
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
        try { c.bbox = await eda.sch_Primitive.getPrimitivesBBox([c.primitiveId]); } catch (e) { c.bbox = null; }
      } catch (e) {
        note('placement failed: ' + c.ref + ' :: ' + e);
        missing.push({ ref: c.ref, mpn: c.mpn, category: c.category, package: c.package, kind: c.kind, reason: 'placement failed: ' + e, candidates: [] });
        c.failed = true;
      }
    }
  }
  pageResults.push({ index: pi, name, uuid, blocks: pg.blocks, components: pg.blocks.flatMap((b) => b.components).filter((c) => !c.failed) });
}
await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 90000 }).catch(() => null);

// Actual pins may differ from the geometric prediction; keep a map so wires
// always terminate on the real pin position.
const actualPin = new Map();
for (const pr of pageResults) for (const c of pr.components) for (const p of (c.pins || [])) actualPin.set(c.ref + '|' + p.number, { x: p.x, y: p.y });
function actualPoint(ref, geomPin, fallback) {
  const p = actualPin.get(ref + '|' + String(geomPin.pinNumber || ''));
  return p || fallback;
}
// Planned pin coordinates must equal the real pin coordinates, otherwise a
// wire would terminate next to the pin instead of on it.
const pinMismatch = [];
for (const pr of pageResults) {
  for (const b of pr.blocks) {
    for (const c of b.components) {
      for (const gp of (c.geom && c.geom.pins) || []) {
        const planned = pinPagePos(c, gp);
        const real = actualPin.get(c.ref + '|' + String(gp.pinNumber || ''));
        if (!real) continue;
        const dx = (planned.x + b.ox) - real.x;
        const dy = (planned.y + b.oy) - real.y;
        if (Math.abs(dx) > 0.6 || Math.abs(dy) > 0.6) pinMismatch.push({ ref: c.ref, pin: gp.pinNumber, dx: r1(dx), dy: r1(dy) });
      }
    }
  }
}

// ---------------------------------------------------------------------------
// 16. Create local wires, labels, power flags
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
async function createWireSafe(pageIndex, net, pts) {
  await ensurePage(pageIndex);
  if (pts.length < 4) return null;
  let lastErr = null;
  for (let k = 0; k < 3; k++) {
    try { return await eda.sch_PrimitiveWire.create(pts, net); }
    catch (e) {
      lastErr = e;
      await new Promise((r) => eda.sys_Timer.setTimeoutTimer('wire_retry_' + k + '_' + Date.now(), 300, r));
      await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 30000 }).catch(() => null);
    }
  }
  throw lastErr || new Error('wire failed');
}
function polylineToLine(pts) {
  const segs = [];
  for (let i = 0; i + 3 < pts.length; i += 2) segs.push([pts[i], pts[i + 1], pts[i + 2], pts[i + 3]]);
  return segs;
}

const wires = [];
const plannedWires = [];
const ports = [];
const powerFlags = [];
const labelConflicts = [];
const unconnected = [];

for (const pr of pageResults) {
  for (const b of pr.blocks) {
    await ensurePage(pr.index);
    for (const wire of b.wirePolylines || []) {
      const poly = wire.pts || [];
      const flat = [];
      for (const p of poly) flat.push(p[0] + b.ox, p[1] + b.oy);
      try {
        const w = await createWireSafe(pr.index, wire.net, flat);
        plannedWires.push({ net: wire.net, kind: 'local', page: pr.index, pts: poly.slice(), ox: b.ox, oy: b.oy });
        wires.push({ net: wire.net, page: pr.index, kind: 'local', line: polylineToLine(flat), id: w && w.getState_PrimitiveId() });
      } catch (e) {
        note('local wire failed: ' + (wire.net || '') + ' :: ' + e);
      }
    }
    for (const lab of b.labels) {
      const anchor = { x: lab.anchor.x + b.ox, y: lab.anchor.y + b.oy };
      try {
        if (lab.stub) {
          const flat = [];
          for (const p of lab.stub.pts) flat.push(p.x + b.ox, p.y + b.oy);
          const w = await createWireSafe(pr.index, lab.leg.net, flat);
          plannedWires.push({ net: lab.leg.net, kind: 'label_stub', page: pr.index, pts: lab.stub.pts.map((p) => [p.x, p.y]), ox: b.ox, oy: b.oy });
          wires.push({ net: lab.leg.net, page: pr.index, kind: 'label_stub', line: polylineToLine(flat), id: w && w.getState_PrimitiveId() });
        }
        const obj = await eda.sch_PrimitiveAttribute.createNetLabel(anchor.x, anchor.y, lab.leg.net);
        try {
          if (obj && obj.getState_PrimitiveId) {
            await eda.sch_PrimitiveAttribute.modify(obj.getState_PrimitiveId(), { rotation: lab.rotation, fontSize: LABEL_FONT });
          }
        } catch (e) { note('label style failed: ' + lab.leg.net + ' :: ' + e); }
        ports.push({ net: lab.leg.net, page: pr.index, ref: lab.leg.ref, pin: lab.leg.geomPin.pinNumber, x: anchor.x, y: anchor.y, rotation: lab.rotation });
        if (lab.overlap) labelConflicts.push({ net: lab.leg.net, page: pr.name, ref: lab.leg.ref, pin: lab.leg.geomPin.pinNumber, reason: 'no collision-free label slot' });
      } catch (e) {
        note('net label failed: ' + lab.leg.net + ' :: ' + e);
      }
    }
  }
}

// Power / ground flags are placed directly on the pin: no stub wire means no
// overlapping collinear segments with adjacent signal labels.
for (const [name, legs] of netLegs) {
  if (!isPowerNet(name) && !isGroundNet(name)) continue;
  for (const leg of legs) {
    const pr = pageResults.find((r) => r.components.includes(leg.component));
    if (!pr) continue;
    const b = pr.blocks.find((bb) => bb.components.includes(leg.component));
    const pos = pinPagePos(leg.component, leg.geomPin);
    const planned = { x: pos.x + (b ? b.ox : 0), y: pos.y + (b ? b.oy : 0) };
    const real = actualPoint(leg.ref, leg.geomPin, planned);
    try {
      await ensurePage(pr.index);
      await eda.sch_PrimitiveComponent.createNetFlag(isGroundNet(name) ? 'Ground' : 'Power', name, real.x, real.y, 0, false);
      powerFlags.push({ net: name, page: pr.index, x: real.x, y: real.y, ref: leg.ref, pin: leg.geomPin.pinNumber });
    } catch (e) { note('power flag failed: ' + name + ' :: ' + e); }
  }
}
// ---------------------------------------------------------------------------
// 17. Validation: readback wires, overlap detection, clipping
// ---------------------------------------------------------------------------
function segmentListFromWires(allWires) {
  const segs = [];
  for (const w of allWires) {
    const line = w.getState_Line ? w.getState_Line() : null;
    if (!line) continue;
    const net = w.getState_Net();
    const id = w.getState_PrimitiveId();
    // EDA returns a list of segments: [[x1,y1,x2,y2], ...]. Be tolerant of a
    // flat polyline as well, but never pair numbers across segment boundaries.
    if (Array.isArray(line) && Array.isArray(line[0])) {
      for (const s of line) {
        if (!Array.isArray(s) || s.length < 4) continue;
        for (let i = 0; i + 3 < s.length; i += 4) {
          const x1 = Number(s[i]), y1 = Number(s[i + 1]), x2 = Number(s[i + 2]), y2 = Number(s[i + 3]);
          if (![x1, y1, x2, y2].every((v) => Number.isFinite(v))) continue;
          if (Math.abs(x1 - x2) < EPS && Math.abs(y1 - y2) < EPS) continue;
          segs.push({ net, x1, y1, x2, y2, id });
        }
      }
    } else {
      for (let i = 0; i + 3 < line.length; i += 4) {
        segs.push({ net, x1: line[i], y1: line[i + 1], x2: line[i + 2], y2: line[i + 3], id });
      }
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
validation.labelConflicts = labelConflicts;
validation.pinMismatch = pinMismatch;

// ---------------------------------------------------------------------------
// 18. ERC + SVG export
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
// 19. Result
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
const directNets = [...new Map(connectivityPlan.directNets.map((d) => [d.net, d])).values()];
return {
  projectUuid: boardUuid,
  schematicUuid: schUuid,
  environment,
  title: meta.title,
  boardName: meta.board_name,
  version: meta.version,
  titleBlocks,
  pages: pageResults.map((pr) => ({
    name: pr.name, pageUuid: pr.uuid, count: pr.components.length,
    ports: ports.filter((p) => p.page === pr.index).length,
    labels: ports.filter((p) => p.page === pr.index).length,
    wires: wires.filter((w) => w.page === pr.index).length,
    powerFlags: powerFlags.filter((p) => p.page === pr.index).length,
    blocks: pr.blocks.map((b) => ({ key: b.key, title: b.title, left: r1(b.left), top: r1(b.top), width: r1(b.width), height: r1(b.height), refs: b.components.filter((c) => !c.failed).map((c) => c.ref) })),
    components: pr.components.map((c) => ({ ref: c.ref, match: c.libName, supplierId: c.supplierId, block: c.blockKey, bbox: c.bbox || null })),
    title_block: titleBlocks[pr.index] || null,
    erc: pr.erc,
  })),
  totalPlaced: placedSpecs.filter((c) => !c.failed).length,
  totalComponents: BOM.length,
  bomQtyTotal: BOM.reduce((a, c) => a + Number(c.qty || 1), 0),
  ports: ports.length,
  labels: ports.length,
  powerFlags: powerFlags.length,
  wires: wires.length,
  plannedWires,
  connectivity: {
    directNets: directNets,
    localBranches: connectivityPlan.localBranches,
    failedRoutes: connectivityPlan.failedRoutes,
    labelConflicts,
  },
  missing,
  pendingMcu,
  unresolved: [],
  netConflicts,
  failedRoutes: connectivityPlan.failedRoutes,
  drc,
  svg: svgExport,
  validation,
  placement: placementReport,
  schemaVersion: 2,
  generator: 'boardblocks/eda_schematic.js',
  log,
};
