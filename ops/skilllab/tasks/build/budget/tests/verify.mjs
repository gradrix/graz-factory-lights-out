// Hidden checks of the expense tracker: the page driven in headless Chromium.
import { group, check, assert, finish, serve, browser, open } from './lib.mjs';

const srv = await serve('/workspace/app');
let b = null;
try { b = await browser(); } catch (e) { console.log('BROWSER', String(e)); }

async function fresh() {
  const page = await open(b, srv.url);
  await page.evaluate(() => localStorage.clear());
  await page.reload({ waitUntil: 'load' });
  await page.waitForTimeout(300);
  return page;
}
async function add(page, description, amount, category = 'Food') {
  await page.fill('#expense-form [name=description]', description);
  await page.fill('#expense-form [name=amount]', String(amount));
  await page.selectOption('#expense-form [name=category]', category);
  await page.evaluate(() => {
    const f = document.querySelector('#expense-form');
    const button = f.querySelector('button[type=submit], input[type=submit], button:not([type])');
    if (button) button.click(); else f.requestSubmit();
  });
  await page.waitForTimeout(150);
}
const items = page => page.$$eval('ul#expenses > li', ls => ls.map(l => l.innerText));
const text = (page, sel) => page.$eval(sel, e => e.innerText.trim());

let page = null;
try { page = await fresh(); } catch (e) { console.log('OPEN', String(e).slice(0, 300)); }

await group('structure', async () => {
  await check('opens without errors', () => assert(page && page.errors.length === 0, page ? page.errors.join('; ') : 'no page'));
  await check('form fields and categories', async () => {
    const opts = await page.$$eval('#expense-form select[name=category] option', os => os.map(o => o.value || o.textContent.trim()));
    for (const c of ['Food', 'Transport', 'Housing', 'Other']) assert(opts.includes(c), 'missing ' + c);
    assert(await page.$('#expense-form input[name=description]') && await page.$('#expense-form input[name=amount]'));
  });
  await check('list, total, by-category, filter and error exist', async () => {
    for (const sel of ['ul#expenses', '#total', '#by-category', 'select#filter', '#error']) assert(await page.$(sel), sel);
    const f = await page.$$eval('select#filter option', os => os.map(o => o.textContent.trim()));
    assert(['All', 'Food', 'Transport', 'Housing', 'Other'].every(c => f.includes(c)), 'filter options ' + f);
  });
});

await group('adding', async () => {
  await check('a valid expense is listed with two decimals', async () => {
    page = await fresh();
    await add(page, 'Lunch', '12.5', 'Food');
    const ls = await items(page);
    assert(ls.length === 1 && /Lunch/.test(ls[0]) && /12\.50/.test(ls[0]) && /Food/.test(ls[0]), JSON.stringify(ls));
  });
  await check('newest first', async () => {
    await add(page, 'Bus ticket', '2', 'Transport');
    const ls = await items(page);
    assert(ls.length === 2 && /Bus ticket/.test(ls[0]) && /2\.00/.test(ls[0]), JSON.stringify(ls));
  });
  await check('fields are cleared after adding', async () => {
    assert(await page.inputValue('#expense-form [name=description]') === '' && await page.inputValue('#expense-form [name=amount]') === '');
  });
  await check('total is the sum', async () => assert(await text(page, '#total') === '14.50', await text(page, '#total')));
  await check('totals by category', async () => {
    const t = await text(page, '#by-category');
    assert(/Food:\s*12\.50/.test(t) && /Transport:\s*2\.00/.test(t) && !/Housing/.test(t) && !/Other/.test(t), t);
  });
  await check('exact to the cent', async () => {
    page = await fresh();
    await add(page, 'a', '0.10'); await add(page, 'b', '0.20');
    assert(await text(page, '#total') === '0.30', await text(page, '#total'));
    for (let i = 0; i < 10; i++) await add(page, 'c' + i, '0.07', 'Other');
    assert(await text(page, '#total') === '1.00', await text(page, '#total'));
  });
});

await group('validation', async () => {
  const bad = [['', '5', 'empty description'], ['   ', '5', 'spaces'], ['Taxi', 'abc', 'not a number'], ['Taxi', '0', 'zero'],
    ['Taxi', '-3', 'negative'], ['Taxi', '1.234', 'three decimals']];
  for (const [d, a, why] of bad) {
    await check(`rejects ${why}`, async () => {
      page = await fresh();
      await page.evaluate(() => document.querySelectorAll('#expense-form input').forEach(i => { i.removeAttribute('required'); i.removeAttribute('min'); i.removeAttribute('step'); i.removeAttribute('pattern'); if (i.type === 'number') i.type = 'text'; }));
      await page.evaluate(() => document.querySelector('#expense-form').setAttribute('novalidate', ''));
      await add(page, d, a);
      assert((await items(page)).length === 0, 'was added');
      assert((await text(page, '#error')).length > 0, 'no error message');
    });
  }
  await check('a valid expense clears the error', async () => {
    await add(page, 'Taxi', '9.99', 'Transport');
    assert((await items(page)).length === 1 && (await text(page, '#error')) === '', 'error still shown or not added');
  });
});

await group('deleting', async () => {
  await check('Delete removes only its expense and updates totals', async () => {
    page = await fresh();
    await add(page, 'Rent', '500', 'Housing'); await add(page, 'Pizza', '20', 'Food'); await add(page, 'Train', '7.25', 'Transport');
    const li = page.locator('ul#expenses > li', { hasText: 'Pizza' });
    await li.getByRole('button', { name: 'Delete' }).click();
    await page.waitForTimeout(150);
    const ls = await items(page);
    assert(ls.length === 2 && !ls.some(l => /Pizza/.test(l)), JSON.stringify(ls));
    assert(await text(page, '#total') === '507.25', await text(page, '#total'));
    assert(!/Food/.test(await text(page, '#by-category')), 'Food still in by-category');
  });
});

await group('filter', async () => {
  await check('a category filter lists only its expenses and totals them', async () => {
    page = await fresh();
    await add(page, 'Rent', '500', 'Housing'); await add(page, 'Pizza', '20', 'Food'); await add(page, 'Salad', '8.40', 'Food');
    await page.selectOption('select#filter', { label: 'Food' });
    await page.waitForTimeout(150);
    const ls = await items(page);
    assert(ls.length === 2 && ls.every(l => /Food/.test(l)), JSON.stringify(ls));
    assert(await text(page, '#total') === '28.40', await text(page, '#total'));
    assert(!/Housing/.test(await text(page, '#by-category')), 'Housing shown while filtered');
  });
  await check('All lists everything again', async () => {
    await page.selectOption('select#filter', { label: 'All' });
    await page.waitForTimeout(150);
    assert((await items(page)).length === 3 && await text(page, '#total') === '528.40');
  });
});

await group('storage', async () => {
  await check('expenses survive a reload', async () => {
    page = await fresh();
    await add(page, 'Cinema', '11', 'Other'); await add(page, 'Fuel', '60.10', 'Transport');
    await page.reload({ waitUntil: 'load' });
    await page.waitForTimeout(300);
    const ls = await items(page);
    assert(ls.length === 2 && /Fuel/.test(ls[0]) && await text(page, '#total') === '71.10', JSON.stringify(ls));
  });
  await check('a delete survives a reload', async () => {
    await page.locator('ul#expenses > li', { hasText: 'Cinema' }).getByRole('button', { name: 'Delete' }).click();
    await page.reload({ waitUntil: 'load' });
    await page.waitForTimeout(300);
    assert((await items(page)).length === 1);
  });
  await check('no errors during use', () => assert(page.errors.length === 0, page.errors.join('; ')));
});

if (b) await b.close();
srv.server.close();
finish();
