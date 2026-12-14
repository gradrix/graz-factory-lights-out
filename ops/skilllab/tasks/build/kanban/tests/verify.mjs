// Hidden checks of the kanban task: the page driven in headless Chromium.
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
async function add(page, title) {
  await page.fill('#card-form [name=title]', title);
  await page.evaluate(() => {
    const f = document.querySelector('#card-form');
    const button = f.querySelector('button[type=submit], input[type=submit], button:not([type])');
    if (button) button.click(); else f.requestSubmit();
  });
  await page.waitForTimeout(120);
}
const col = (page, id) => page.$$eval(`#${id} .card`, cs => cs.map(c => c.innerText.split('\n')[0].trim()));
const visible = (page, id) => page.$$eval(`#${id} .card`, cs => cs.filter(c => c.offsetParent !== null && getComputedStyle(c).display !== 'none' && getComputedStyle(c).visibility !== 'hidden').map(c => c.innerText.split('\n')[0].trim()));
const error = page => page.$eval('#error', e => e.innerText.trim());
async function press(page, title, label) {
  await page.locator('.card', { hasText: title }).first().getByRole('button', { name: label, exact: true }).click();
  await page.waitForTimeout(120);
}
const board = async page => ({ todo: await col(page, 'todo'), doing: await col(page, 'doing'), done: await col(page, 'done') });

let page = null;
try { page = await fresh(); } catch (e) { console.log('OPEN', String(e).slice(0, 300)); }

await group('adding', async () => {
  await check('opens without errors, empty columns and counts at 0', async () => {
    assert(page && page.errors.length === 0, page ? page.errors.join('; ') : 'no page');
    const t = await page.evaluate(() => document.body.innerText);
    assert(/To do \(0\)/.test(t) && /Doing \(0\)/.test(t) && /Done \(0\)/.test(t), 'headings with counts');
  });
  await check('cards are added at the bottom of To do, trimmed, field cleared', async () => {
    await add(page, '  Write spec  '); await add(page, 'Review PR');
    assert(S(await col(page, 'todo')) === S(['Write spec', 'Review PR']), S(await col(page, 'todo')));
    assert(await page.inputValue('#card-form [name=title]') === '');
    assert(/To do \(2\)/.test(await page.evaluate(() => document.body.innerText)));
  });
  await check('empty, too long and duplicate titles are refused with a message', async () => {
    for (const bad of ['   ', 'x'.repeat(61), 'write SPEC']) {
      await add(page, bad);
      assert((await col(page, 'todo')).length === 2, 'added ' + S(bad));
      assert(await error(page) !== '', 'no message for ' + S(bad));
    }
    await add(page, 'y'.repeat(60));
    assert((await col(page, 'todo')).length === 3 && await error(page) === '', '60 characters is allowed and clears the error');
  });
});

await group('moving', async () => {
  await check('Right and Left move to the bottom of the next column', async () => {
    page = await fresh();
    for (const t of ['A', 'B', 'C']) await add(page, t);
    await press(page, 'A', 'Right'); await press(page, 'C', 'Right');
    assert(S(await board(page)) === S({ todo: ['B'], doing: ['A', 'C'], done: [] }), S(await board(page)));
    await press(page, 'A', 'Right'); await press(page, 'C', 'Left');
    assert(S(await board(page)) === S({ todo: ['B', 'C'], doing: [], done: ['A'] }), S(await board(page)));
  });
  await check('no Left in To do, no Right in Done', async () => {
    assert(await page.locator('#todo .card').count() > 0 && await page.locator('#done .card').count() > 0, 'cards missing');
    const left = await page.locator('#todo .card').first().getByRole('button', { name: 'Left', exact: true });
    const right = await page.locator('#done .card').first().getByRole('button', { name: 'Right', exact: true });
    assert((await left.count() === 0 || await left.isDisabled()) && (await right.count() === 0 || await right.isDisabled()));
  });
  await check('Delete removes a card and the counts follow', async () => {
    await press(page, 'B', 'Delete');
    assert(S(await board(page)) === S({ todo: ['C'], doing: [], done: ['A'] }));
    const t = await page.evaluate(() => document.body.innerText);
    assert(/To do \(1\)/.test(t) && /Done \(1\)/.test(t), 'counts');
  });
});

await group('limit', async () => {
  await check('Doing takes 3 cards and refuses a fourth with a message', async () => {
    page = await fresh();
    for (const t of ['A', 'B', 'C', 'D']) { await add(page, t); await press(page, t, 'Right'); }
    const s = await board(page);
    assert(S(s.doing) === S(['A', 'B', 'C']) && S(s.todo) === S(['D']), S(s));
    assert(/doing/i.test(await error(page)) || /full/i.test(await error(page)), 'message: ' + await error(page));
  });
  await check('moving back from Done is refused too when Doing is full', async () => {
    await press(page, 'A', 'Right'); await press(page, 'D', 'Right');
    assert(S((await board(page)).doing) === S(['B', 'C', 'D']));
    await press(page, 'A', 'Left');
    assert(S(await board(page)) === S({ todo: [], doing: ['B', 'C', 'D'], done: ['A'] }), S(await board(page)));
    assert(await error(page) !== '');
  });
  await check('a successful change clears the message', async () => {
    await press(page, 'B', 'Right');
    assert(await error(page) === '', 'still: ' + await error(page));
  });
});

await group('search', async () => {
  await check('search hides cards that do not match, ignoring case', async () => {
    page = await fresh();
    for (const t of ['Fix login', 'Write docs', 'Login page']) await add(page, t);
    await press(page, 'Write docs', 'Right');
    await page.fill('#search', 'LOGIN');
    await page.waitForTimeout(150);
    assert(S(await visible(page, 'todo')) === S(['Fix login', 'Login page']) && (await visible(page, 'doing')).length === 0, S(await visible(page, 'todo')));
  });
  await check('counts still count every card', async () => {
    const t = await page.evaluate(() => document.body.innerText);
    assert(/To do \(2\)/.test(t) && /Doing \(1\)/.test(t), t.slice(0, 200));
  });
  await check('an empty search shows all', async () => {
    await page.fill('#search', '');
    await page.waitForTimeout(150);
    assert((await visible(page, 'todo')).length === 2 && (await visible(page, 'doing')).length === 1);
  });
});

await group('storage', async () => {
  await check('the board survives a reload', async () => {
    page = await fresh();
    for (const t of ['One', 'Two', 'Three']) await add(page, t);
    await press(page, 'Two', 'Right'); await press(page, 'Three', 'Right'); await press(page, 'Three', 'Right');
    const before = await board(page);
    await page.reload({ waitUntil: 'load' });
    await page.waitForTimeout(300);
    assert(S(await board(page)) === S(before) && S(before) === S({ todo: ['One'], doing: ['Two'], done: ['Three'] }), S(await board(page)));
  });
  await check('a delete survives a reload', async () => {
    await press(page, 'One', 'Delete');
    await page.reload({ waitUntil: 'load' });
    await page.waitForTimeout(300);
    assert((await col(page, 'todo')).length === 0 && (await col(page, 'doing')).length === 1);
  });
  await check('no errors during use', () => assert(page.errors.length === 0, page.errors.join('; ')));
});

if (b) await b.close();
srv.server.close();
finish();
