/** A QR web link is not a stock product identifier. */
export function articleBarcode(value?: string | null): string | null {
  const text = (value || "").replace(/\s/g, "");
  return !text || /^(?:[a-z][a-z0-9+.-]*:|www\.)/i.test(text) ? null : text.slice(0, 120);
}
