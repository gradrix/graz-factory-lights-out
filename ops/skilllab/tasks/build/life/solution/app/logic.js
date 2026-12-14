export function step(grid, { wrap = false } = {}) {
  const h = grid.length, w = h ? grid[0].length : 0;
  const at = (x, y) => {
    if (wrap) return grid[(y + h) % h][(x + w) % w];
    return x < 0 || y < 0 || x >= w || y >= h ? 0 : grid[y][x];
  };
  return grid.map((row, y) => row.map((v, x) => {
    let n = 0;
    for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) if (dx || dy) n += at(x + dx, y + dy);
    return n === 3 || (v && n === 2) ? 1 : 0;
  }));
}

export function toggle(grid, x, y) {
  return grid.map((row, j) => row.map((v, i) => (i === x && j === y ? 1 - v : v)));
}

export const population = grid => grid.flat().reduce((a, b) => a + b, 0);

export function fromRLE(text, width, height) {
  const grid = Array.from({ length: height }, () => Array(width).fill(0));
  const body = String(text).split(/\r?\n/).filter(l => !l.trim().startsWith('#') && !/^\s*x\s*=/.test(l)).join('').replace(/\s+/g, '');
  const end = body.indexOf('!');
  const pattern = end >= 0 ? body.slice(0, end) : body;
  if (!/^(\d*[bo$])*$/.test(pattern) || !pattern.length) throw new Error('not valid RLE');
  let x = 0, y = 0;
  for (const [, num, tag] of pattern.matchAll(/(\d*)([bo$])/g)) {
    const n = num ? Number(num) : 1;
    if (tag === '$') { y += n; x = 0; continue; }
    for (let i = 0; i < n; i++, x++) if (tag === 'o' && y < height && x < width) grid[y][x] = 1;
  }
  return grid;
}
