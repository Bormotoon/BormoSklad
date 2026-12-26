/**
 * Zero-Float decimal parsing utilities for money (1/10,000 minor units)
 * and quantities (1/1,000,000 scaled integer). Never uses parseFloat / Number math.
 */

const DECIMAL_RE = /^(-)?(\d+)(?:[.,](\d+))?$/;

/** Parse a human decimal string (e.g. "123.45" or "123,4567") into integer minor units (×10,000). */
export function parseMinorMoney(input: string): number {
  const trimmed = input.trim().replace(/\s+/g, "");
  if (!trimmed) return 0;
  const match = DECIMAL_RE.exec(trimmed);
  if (!match) {
    throw new Error(`Некорректная сумма: ${input}`);
  }
  const neg = match[1] === "-";
  const whole = match[2] ?? "0";
  const fracRaw = match[3] ?? "";
  const frac = (fracRaw + "0000").slice(0, 4);
  const absMinor = Number(BigInt(whole) * 10_000n + BigInt(frac));
  if (!Number.isSafeInteger(absMinor)) {
    throw new Error(`Сумма превышает допустимый диапазон: ${input}`);
  }
  return neg ? -absMinor : absMinor;
}

/** Parse a decimal quantity string (e.g. "0.000001") into 10^6-scaled integer (exact). */
export function parseScaledQty(input: string): bigint {
  const trimmed = input.trim().replace(/\s+/g, "");
  if (!trimmed) return 0n;
  const match = DECIMAL_RE.exec(trimmed);
  if (!match) {
    throw new Error(`Некорректное количество: ${input}`);
  }
  const neg = match[1] === "-";
  const whole = match[2] ?? "0";
  const fracRaw = match[3] ?? "";
  const frac = (fracRaw + "000000").slice(0, 6);
  const absVal = BigInt(whole) * 1_000_000n + BigInt(frac);
  return neg ? -absVal : absVal;
}

/** Format 1/10,000 minor units as fixed 2-decimal RUB string without float division. */
export function formatMinorExact(minor: number): string {
  const neg = minor < 0;
  const abs = BigInt(Math.abs(Math.trunc(minor)));
  const kopeks = (abs + 50n) / 100n;
  const whole = kopeks / 100n;
  const frac = (kopeks % 100n).toString().padStart(2, "0");
  return `${neg ? "-" : ""}${whole.toString()}.${frac}`;
}
