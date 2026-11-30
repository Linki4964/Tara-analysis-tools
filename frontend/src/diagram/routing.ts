/** Model-space Manhattan routing with clearance around solid diagram objects. */
export type Point = { x: number; y: number };
export type Box = { x: number; y: number; w: number; h: number };

export const overlaps = (a: Box, b: Box) =>
  a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;

export function inflate(b: Box, n: number): Box {
  return { x: b.x - n, y: b.y - n, w: b.w + n * 2, h: b.h + n * 2 };
}

/** Touching an obstacle's clearance boundary is allowed. */
export function clearSegment(a: Point, b: Point, boxes: Box[]): boolean {
  const horizontal = a.y === b.y;
  if (!horizontal && a.x !== b.x) return false;
  return !boxes.some(r => horizontal
    ? a.y > r.y && a.y < r.y + r.h && Math.max(a.x, b.x) > r.x && Math.min(a.x, b.x) < r.x + r.w
    : a.x > r.x && a.x < r.x + r.w && Math.max(a.y, b.y) > r.y && Math.min(a.y, b.y) < r.y + r.h);
}

export function simplify(points: Point[]): Point[] {
  const result: Point[] = [];
  for (const p of points) {
    const b = result[result.length - 1], a = result[result.length - 2];
    if (b && p.x === b.x && p.y === b.y) continue;
    if (a && b && ((a.x === b.x && b.x === p.x && (b.y-a.y)*(p.y-b.y)>=0) ||
      (a.y === b.y && b.y === p.y && (b.x-a.x)*(p.x-b.x)>=0))) result.pop();
    result.push(p);
  }
  return result;
}

const distance = (a: Point, b: Point) => Math.abs(a.x - b.x) + Math.abs(a.y - b.y);

/** Try inexpensive L/Z routes first, then search the obstacle visibility grid. */
export function routeBetween(a: Point, b: Point, obstacles: Box[], lane = 0): Point[] | null {
  const midX = (a.x + b.x) / 2 + lane;
  const midY = (a.y + b.y) / 2 + lane;
  const candidates = [
    [a, { x: midX, y: a.y }, { x: midX, y: b.y }, b],
    [a, { x: a.x, y: midY }, { x: b.x, y: midY }, b],
    [a, { x: b.x, y: a.y }, b],
    [a, { x: a.x, y: b.y }, b],
  ];
  if (lane && a.y === b.y) candidates.unshift(candidates[1]);
  if (lane && a.x === b.x) candidates.unshift(candidates[0]);
  for (const path of candidates) {
    if (path.every((p, i) => !i || clearSegment(path[i - 1], p, obstacles))) return simplify(path);
  }

  const xs = [...new Set([a.x, b.x, ...obstacles.flatMap(r => [r.x, r.x + r.w])])].sort((x,y)=>x-y);
  const ys = [...new Set([a.y, b.y, ...obstacles.flatMap(r => [r.y, r.y + r.h])])].sort((x,y)=>x-y);
  const cols = xs.length;
  const start = ys.indexOf(a.y) * cols + xs.indexOf(a.x);
  const end = ys.indexOf(b.y) * cols + xs.indexOf(b.x);
  const point = (id: number) => ({ x: xs[id % cols], y: ys[Math.floor(id / cols)] });
  // A* with a tiny binary heap; direction is part of state to penalize bends.
  type Entry = { state: number; cost: number; priority: number };
  const heap: Entry[] = [];
  const push = (e: Entry) => {
    let i = heap.length; heap.push(e);
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (heap[parent].priority <= e.priority) break;
      heap[i] = heap[parent]; i = parent;
    }
    heap[i] = e;
  };
  const pop = () => {
    const first = heap[0], last = heap.pop()!;
    if (heap.length) {
      let i = 0;
      while (i * 2 + 1 < heap.length) {
        let child = i * 2 + 1;
        if (child + 1 < heap.length && heap[child+1].priority < heap[child].priority) child++;
        if (heap[child].priority >= last.priority) break;
        heap[i] = heap[child]; i = child;
      }
      heap[i] = last;
    }
    return first;
  };
  const initial = start * 3;
  const scores = new Map<number, number>([[initial,0]]);
  const parents = new Map<number, number>();
  push({ state: initial, cost: 0, priority: distance(a,b) });
  while (heap.length) {
    const cur = pop();
    if (cur.cost !== scores.get(cur.state)) continue;
    const id = Math.floor(cur.state / 3), dir = cur.state % 3;
    if (id === end) {
      const path: Point[] = [];
      let s: number | undefined = cur.state;
      while (s !== undefined) { path.push(point(Math.floor(s / 3))); s = parents.get(s); }
      return simplify(path.reverse());
    }
    const x = id % cols, y = Math.floor(id / cols);
    const next: Array<[number, number]> = [];
    if (x > 0) next.push([id-1,1]);
    if (x+1 < cols) next.push([id+1,1]);
    if (y > 0) next.push([id-cols,2]);
    if (y+1 < ys.length) next.push([id+cols,2]);
    const here = point(id);
    for (const [nid, ndir] of next) {
      const there = point(nid);
      if (!clearSegment(here, there, obstacles)) continue;
      const state = nid * 3 + ndir;
      const cost = cur.cost + distance(here,there) + (dir && dir !== ndir ? 24 : 0);
      if (cost >= (scores.get(state) ?? Infinity)) continue;
      scores.set(state,cost); parents.set(state,cur.state);
      push({ state, cost, priority: cost + distance(there,b) });
    }
  }
  return null;
}
