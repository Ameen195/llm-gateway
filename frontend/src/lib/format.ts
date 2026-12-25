const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

export function duration(ms: number): string {
  if (ms < 1) return "under 1 ms";
  if (ms < 100) return `${ms} ms`;
  return `${(ms / 1_000).toFixed(ms < 10_000 ? 2 : 1)} s`;
}

/** Two digits that mean something, however small the amount is. */
export function money(amount: string | null): string {
  if (amount === null) return "unknown";
  const dollars = Number(amount);
  if (dollars === 0) return "$0";
  if (dollars >= 1) return `$${dollars.toFixed(2)}`;
  return `$${dollars.toFixed(Math.max(2, 1 - Math.floor(Math.log10(dollars))))}`;
}

/** For columns, where the decimals should line up. */
export function exactMoney(amount: string | null): string {
  if (amount === null) return "unknown";
  // Nothing is not the same as very little.
  return Number(amount) === 0 ? "$0" : `$${Number(amount).toFixed(6)}`;
}

export function count(value: number): string {
  return value.toLocaleString("en-US");
}

export function ago(ms: number): string {
  if (ms < MINUTE) return "just now";
  if (ms < HOUR) return `${Math.round(ms / MINUTE)} min ago`;
  if (ms < DAY) return plural(Math.floor(ms / HOUR), "hour");
  return plural(Math.floor(ms / DAY), "day");
}

function plural(value: number, unit: string): string {
  return `${value} ${unit}${value === 1 ? "" : "s"} ago`;
}

export function time(at: number): string {
  return new Date(at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
}

export function clock(time: number): string {
  return new Date(time).toLocaleString("en-GB", {
    weekday: "long",
    day: "numeric",
    month: "long",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}
