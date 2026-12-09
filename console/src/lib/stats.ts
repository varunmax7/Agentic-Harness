/**
 * Mirrors `roc/eval/stats.py` (§9.13.6) exactly — same constant, same two formulas — so the
 * Evaluation page's tiles and p-value match what `roc eval report` would print for the same
 * run set, without round-tripping every record through a server-side stats endpoint.
 */
const Z_95 = 1.96;

export interface WilsonInterval {
  point: number;
  low: number;
  high: number;
}

export function wilsonInterval(successes: number, n: number, z: number = Z_95): WilsonInterval {
  if (n === 0) return { point: 0, low: 0, high: 0 };
  const p = successes / n;
  const denom = 1 + (z * z) / n;
  const centre = (p + (z * z) / (2 * n)) / denom;
  const half = (z * Math.sqrt((p * (1 - p)) / n + (z * z) / (4 * n * n))) / denom;
  return {
    point: p,
    low: Math.max(0, centre - half),
    high: Math.min(1, centre + half),
  };
}

function binomial(n: number, k: number): number {
  if (k < 0 || k > n) return 0;
  let result = 1;
  for (let i = 0; i < k; i++) result = (result * (n - i)) / (i + 1);
  return result;
}

export function mcnemarExact(b: number, c: number): number {
  const n = b + c;
  if (n === 0) return 1;
  const k = Math.min(b, c);
  let tail = 0;
  for (let i = 0; i <= k; i++) tail += binomial(n, i);
  tail *= 0.5 ** n;
  return Math.min(1, 2 * tail);
}

export function mcnemarExactFromPairs(onResolved: boolean[], offResolved: boolean[]): number {
  if (onResolved.length !== offResolved.length) {
    throw new Error("paired sequences must be the same length");
  }
  let b = 0;
  let c = 0;
  for (let i = 0; i < onResolved.length; i++) {
    if (onResolved[i] && !offResolved[i]) b++;
    if (offResolved[i] && !onResolved[i]) c++;
  }
  return mcnemarExact(b, c);
}
