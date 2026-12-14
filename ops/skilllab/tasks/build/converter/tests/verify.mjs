// Hidden checks of the unit converter: the page driven in headless Chromium.
import { group, check, assert, finish, serve, browser, open } from './lib.mjs';

const srv = await serve('/workspace/app');
let b = null;
try { b = await browser(); } catch (e) { console.log('BROWSER', String(e)); }
const S = JSON.stringify;

async function fresh() {
  const page = await open(b, srv.url);
  await page.evaluate(() => localStorage.clear());
  await page.reload({ waitUntil: 'load' });
  await page.waitForTimeout(250);
  return page;
}
const text = (page, sel) => page.$eval(sel, e => e.innerText.trim());
async function conv(page, category, amount, from, to) {
  if (category) await page.selectOption('#category', { label: category });
  if (from) await page.selectOption('#from', from);
  if (to) await page.selectOption('#to', to);
  await page.fill('#amount', amount);
  await page.waitForTimeout(80);
  return text(page, '#result');
}
const options = (page, sel) => page.$$eval(`${sel} option`, os => os.map(o => o.value));

let page = null;
try { page = await fresh(); } catch (e) { console.log('OPEN', String(e).slice(0, 300)); }

await group('setup', async () => {
  await check('opens without errors on Length, m to km, empty amount', async () => {
    assert(page && page.errors.length === 0, page ? page.errors.join('; ') : 'no page');
    assert(await page.inputValue('#category') !== null && await page.$eval('#category', s => s.options[s.selectedIndex].text) === 'Length');
    assert(await page.inputValue('#from') === 'm' && await page.inputValue('#to') === 'km' && await page.inputValue('#amount') === '');
    assert(await text(page, '#result') === '' && await text(page, '#error') === '');
  });
  await check('units per category; a category change selects its first two', async () => {
    assert(S(await options(page, '#from')) === S(['m', 'km', 'cm', 'mm', 'mi', 'ft', 'in']), S(await options(page, '#from')));
    await page.selectOption('#category', { label: 'Mass' });
    await page.waitForTimeout(80);
    assert(S(await options(page, '#to')) === S(['kg', 'g', 'lb', 'oz']) && await page.inputValue('#from') === 'kg' && await page.inputValue('#to') === 'g');
    await page.selectOption('#category', { label: 'Temperature' });
    await page.waitForTimeout(80);
    assert(S(await options(page, '#from')) === S(['C', 'F', 'K']) && await page.inputValue('#to') === 'F');
  });
});

await group('length', async () => {
  for (const [amount, from, to, want] of [['1', 'mi', 'm', '1609.34'], ['1', 'km', 'mi', '0.621371'], ['100', 'cm', 'm', '1'],
    ['12', 'in', 'ft', '1'], ['5280', 'ft', 'mi', '1'], ['0.001', 'mm', 'm', '0.000001'], ['123456789', 'mm', 'km', '123.457']])
    await check(`${amount} ${from} = ${want} ${to}`, async () => {
      page = page || await fresh();
      const got = await conv(page, 'Length', amount, from, to);
      assert(got === want, got);
    });
});

await group('mass', async () => {
  for (const [amount, from, to, want] of [['1', 'lb', 'kg', '0.453592'], ['16', 'oz', 'lb', '1'], ['2.5', 'kg', 'g', '2500'], ['1000', 'g', 'oz', '35.274']])
    await check(`${amount} ${from} = ${want} ${to}`, async () => assert(await conv(page, 'Mass', amount, from, to) === want, await text(page, '#result')));
});

await group('temperature', async () => {
  for (const [amount, from, to, want] of [['100', 'C', 'F', '212'], ['-40', 'F', 'C', '-40'], ['0', 'K', 'C', '-273.15'], ['98.6', 'F', 'K', '310.15']])
    await check(`${amount} ${from} = ${want} ${to}`, async () => assert(await conv(page, 'Temperature', amount, from, to) === want, await text(page, '#result')));
  await check('below absolute zero is refused with a message', async () => {
    assert(await conv(page, 'Temperature', '-274', 'C', 'K') === '' && /absolute/i.test(await text(page, '#error')), await text(page, '#error'));
    assert(await conv(page, null, '-1', 'K', 'C') === '' && await text(page, '#error') !== '');
    assert(await conv(page, null, '1', 'K', 'C') === '-272.15' && await text(page, '#error') === '');
  });
});

await group('input', async () => {
  await check('not a number: no result, a message; empty: no message', async () => {
    page = await fresh();
    for (const bad of ['abc', '1,5', '2x', '--1']) {
      assert(await conv(page, 'Length', bad, 'm', 'km') === '' && await text(page, '#error') !== '', 'accepted ' + bad);
    }
    assert(await conv(page, null, '', 'm', 'km') === '' && await text(page, '#error') === '', 'empty amount should show nothing');
  });
  await check('Swap exchanges the units and updates the result', async () => {
    await conv(page, 'Length', '1', 'km', 'm');
    await page.getByRole('button', { name: 'Swap', exact: true }).click();
    await page.waitForTimeout(80);
    assert(await page.inputValue('#from') === 'm' && await page.inputValue('#to') === 'km' && await text(page, '#result') === '0.001', await text(page, '#result'));
  });
});

await group('history', async () => {
  const items = () => page.$$eval('ul#history > li', ls => ls.map(l => l.innerText.trim()));
  const save = async () => { await page.getByRole('button', { name: 'Save', exact: true }).click(); await page.waitForTimeout(80); };
  await check('Save adds the conversion at the top', async () => {
    page = await fresh();
    await conv(page, 'Length', ' 1 ', 'km', 'mi'); await save();
    await conv(page, 'Temperature', '100', 'C', 'F'); await save();
    assert(S(await items()) === S(['100 C = 212 F', '1 km = 0.621371 mi']), S(await items()));
  });
  await check('nothing is saved without a result', async () => {
    await conv(page, null, 'abc', 'C', 'F'); await save();
    assert((await items()).length === 2);
  });
  await check('keeps the 5 latest, also after a reload', async () => {
    for (const n of ['1', '2', '3', '4', '5']) { await conv(page, 'Mass', n, 'kg', 'g'); await save(); }
    await page.reload({ waitUntil: 'load' });
    await page.waitForTimeout(300);
    const got = await items();
    assert(got.length === 5 && got[0] === '5 kg = 5000 g' && got[4] === '1 kg = 1000 g', S(got));
    assert(page.errors.length === 0, page.errors.join('; '));
  });
});

if (b) await b.close();
srv.server.close();
finish();
