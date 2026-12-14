import fs from 'node:fs';

class Fail extends Error { constructor(code, message) { super(message); this.code = code; } }
const usage = m => { throw new Fail(2, m); };
const refuse = m => { throw new Fail(1, m); };

function parseArgs(argv) {
  const pos = [], opt = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const name = a.slice(2);
      if (!['db', 'name', 'price', 'low'].includes(name)) usage('unknown option ' + a);
      if (i + 1 >= argv.length) usage(a + ' needs a value');
      opt[name] = argv[++i];
    } else pos.push(a);
  }
  return { pos, opt };
}
const sku = s => (/^[A-Za-z0-9-]{3,20}$/.test(s || '') ? s.toUpperCase() : usage('invalid SKU ' + s));
const whole = (s, what) => (/^\d+$/.test(s || '') && +s >= 1 ? +s : usage(`${what} must be a whole number of at least 1`));
const cents = s => {
  const m = /^(\d+)(?:\.(\d{1,2}))?$/.exec(s || '');
  if (!m) usage('invalid price ' + s);
  return Number(m[1]) * 100 + Number((m[2] || '').padEnd(2, '0'));
};
const money = c => `${Math.floor(c / 100)}.${String(c % 100).padStart(2, '0')}`;

function main() {
  const { pos, opt } = parseArgs(process.argv.slice(2));
  if (!opt.db) usage('--db FILE is required');
  const [cmd, ...args] = pos;
  let db = { seq: 0, items: {} };
  if (fs.existsSync(opt.db)) {
    try { db = JSON.parse(fs.readFileSync(opt.db, 'utf8')); } catch { refuse(opt.db + ' is not valid JSON'); }
  }
  const save = () => { const tmp = opt.db + '.tmp'; fs.writeFileSync(tmp, JSON.stringify(db)); fs.renameSync(tmp, opt.db); };
  const known = s => db.items[s] || refuse('unknown SKU ' + s);
  const extra = n => { if (args.length !== n) usage(`${cmd} takes ${n} arguments`); };
  if (cmd === 'add') {
    extra(2);
    const s = sku(args[0]), q = whole(args[1], 'QTY');
    const price = opt.price !== undefined ? cents(opt.price) : undefined;
    let it = db.items[s];
    if (!it) {
      if (!opt.name || !opt.name.trim()) refuse('a new SKU needs --name');
      it = db.items[s] = { name: opt.name.trim(), qty: 0, price: price ?? 0, history: [] };
    } else {
      if (opt.name !== undefined) it.name = opt.name.trim();
      if (price !== undefined) it.price = price;
    }
    it.qty += q; it.history.push({ op: 'add', qty: q, seq: ++db.seq });
    save();
  } else if (cmd === 'remove') {
    extra(2);
    const s = sku(args[0]), q = whole(args[1], 'QTY'), it = known(s);
    if (it.qty < q) refuse(`only ${it.qty} of ${s} in stock`);
    it.qty -= q; it.history.push({ op: 'remove', qty: q, seq: ++db.seq });
    save();
  } else if (cmd === 'price') {
    extra(2);
    const s = sku(args[0]), p = cents(args[1]);
    known(s).price = p;
    save();
  } else if (cmd === 'report') {
    extra(0);
    const low = opt.low !== undefined ? whole(opt.low, 'N') : Infinity;
    const items = Object.keys(db.items).sort().filter(s => db.items[s].qty < low)
      .map(s => ({ sku: s, name: db.items[s].name, qty: db.items[s].qty, price: money(db.items[s].price), value: money(db.items[s].qty * db.items[s].price) }));
    const total = Object.keys(db.items).filter(s => db.items[s].qty < low).reduce((a, s) => a + db.items[s].qty * db.items[s].price, 0);
    console.log(JSON.stringify({ items, total_value: money(total) }, null, 2));
  } else if (cmd === 'history') {
    extra(1);
    console.log(JSON.stringify(known(sku(args[0])).history, null, 2));
  } else usage('unknown command ' + (cmd || '(none)'));
}

try { main(); } catch (e) {
  if (e instanceof Fail) { process.stderr.write(e.message + '\n'); process.exit(e.code); }
  process.stderr.write('error: ' + e.message + '\n'); process.exit(1);
}
