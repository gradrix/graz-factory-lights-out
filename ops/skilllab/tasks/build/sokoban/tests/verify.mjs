// Hidden checks of the Sokoban task: rules through logic.js, then the page in headless Chromium.
import { group, check, assert, finish, load, gamePage } from './lib.mjs';

const K = await load('/workspace/app/logic.js');
const S = JSON.stringify;
const play = (s, dirs) => { for (const d of dirs.split(' ')) s = K.move(s, { u: 'up', d: 'down', l: 'left', r: 'right' }[d]); return s; };
const LEVEL = ['#######', '#     #', '# $   #', '#.@$ .#', '#     #', '#######'].join('\n');
const throws = text => { try { K.createGame(text); } catch (e) { return e instanceof Error && !(e instanceof TypeError); } return false; };

await group('api', async () => {
  await check('exports createGame, move, undo, render', () => assert(K && ['createGame', 'move', 'undo', 'render'].every(f => typeof K[f] === 'function')));
  await check('render gives the level back', () => {
    const s = K.createGame(LEVEL);
    assert(S(K.render(s)) === S(LEVEL.split('\n')) && s.moves === 0 && s.pushes === 0 && s.won === false, S(K.render(s)));
  });
  await check('rows of different lengths, * and + parse and render', () => {
    const t = '  ####\n###  #\n#+*$ #\n######';
    assert(S(K.render(K.createGame(t))) === S(t.split('\n')), S(K.render(K.createGame(t))));
  });
  await check('invalid levels throw an Error', () => {
    assert(K.createGame(LEVEL), 'a valid level must load');
    for (const bad of ['#####\n#$. #\n#####', '#####\n#@@$.#\n#####', '#####\n#@  #\n#####', '######\n#@$$.#\n######'])
      assert(throws(bad), 'no error for ' + S(bad));
  });
  await check('move and undo do not change the state they were given', () => {
    const s = K.createGame(LEVEL); const copy = S(s);
    const t = K.move(s, 'left'); K.undo(t);
    assert(S(s) === copy && S(t) !== copy);
  });
});

await group('walking', async () => {
  await check('steps onto floor and goals', () => {
    const s = play(K.createGame(LEVEL), 'd r');
    assert(S(K.render(s)) === S(['#######', '#     #', '# $   #', '#. $ .#', '#  @  #', '#######']) && s.moves === 2 && s.pushes === 0, S(K.render(s)));
  });
  await check('walls stop the player and do not count', () => {
    const s = play(K.createGame(LEVEL), 'd d d');
    assert(s.moves === 1 && K.render(s)[4] === '# @   #', S(K.render(s)));
  });
  await check('the player can stand on a goal', () => {
    const s = play(K.createGame(LEVEL), 'l');
    assert(K.render(s)[3] === '#+ $ .#', K.render(s)[3]);
  });
});

await group('pushing', async () => {
  await check('pushing a box moves it and counts a push', () => {
    const s = play(K.createGame(LEVEL), 'r');
    assert(K.render(s)[3] === '#. @$.#' && s.pushes === 1 && s.moves === 1, K.render(s)[3]);
  });
  await check('a box cannot go into a wall', () => {
    const s = play(K.createGame(LEVEL), 'r r r');
    assert(s.moves === 2 && K.render(s)[3] === '#.  @*#', S(K.render(s)));
  });
  await check('a box cannot push another box', () => {
    const t = '#######\n#@$$ .#\n#    .#\n#######';
    const s = play(K.createGame(t), 'r');
    assert(s.moves === 0 && S(K.render(s)) === S(t.split('\n')));
  });
  await check('pushing a box off a goal', () => {
    const t = '######\n#@*  #\n#  $.#\n######';
    const s = play(K.createGame(t), 'r');
    assert(K.render(s)[1] === '# +$ #' || K.render(s)[1] === '# @$ #', K.render(s)[1]);
    assert(K.render(s)[1] === '# +$ #', 'the player stands on the goal the box left: ' + K.render(s)[1]);
  });
});

await group('winning', async () => {
  await check('all boxes on goals wins', () => {
    const s = play(K.createGame(LEVEL), 'r r u l l u l d');
    assert(s.won === true && s.pushes === 4, `${S(K.render(s))} won=${s.won}`);
  });
  await check('nothing moves after winning', () => {
    const s = play(K.createGame(LEVEL), 'r r u l l u l d');
    assert(s.won === true && S(K.move(s, 'up')) === S(s));
  });
  await check('not won while a box is off its goal', () => assert(play(K.createGame(LEVEL), 'r').won === false));
});

await group('undo', async () => {
  await check('undo restores the last move, push included', () => {
    const s = K.createGame(LEVEL);
    const t = K.undo(play(s, 'r'));
    assert(S(K.render(t)) === S(K.render(s)) && t.moves === 0 && t.pushes === 0);
  });
  await check('undo walks back to the start and then stays', () => {
    const s = K.createGame(LEVEL);
    let t = play(s, 'r r u l l u l d');
    for (let i = 0; i < 8; i++) t = K.undo(t);
    assert(S(K.render(t)) === S(K.render(s)) && t.moves === 0 && t.won === false, S(K.render(t)));
    assert(S(K.render(K.undo(t))) === S(K.render(s)) && K.undo(t).moves === 0);
  });
  await check('a move that changed nothing is not undone', () => {
    const t = K.undo(play(K.createGame(LEVEL), 'd d d'));
    assert(t.moves === 0, 'moves ' + t.moves);
  });
  await check('undo after winning', () => {
    const t = K.undo(play(K.createGame(LEVEL), 'r r u l l u l d'));
    assert(t.won === false && t.pushes === 3 && t.moves === 7, S(t));
  });
});

await gamePage('/workspace/app', ['ArrowLeft', 'ArrowUp', 'ArrowRight', 'u', 'ArrowDown']);
finish();
