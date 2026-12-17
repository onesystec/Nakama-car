type Values = Partial<Record<string, string | null>>;
/** Merge only matching evidence; conflicting fields require manual review. */
export function mergePhotoValues(rows: Values[]): { values: Values; conflicts: string[] } {
  const values: Values = {};
  const conflicts = new Set<string>();
  for (const row of rows) for (const [key, value] of Object.entries(row)) {
    if (!value || conflicts.has(key)) continue;
    if (values[key] && values[key]!.trim().toLowerCase() !== value.trim().toLowerCase()) {
      values[key] = null; conflicts.add(key);
    } else values[key] = value;
  }
  return {values, conflicts: [...conflicts]};
}
/** Never group photos by appearance or a generic product name. */
export function photoIdentity(values: Values): string | null {
  if (values.barcode) return `barcode:${values.barcode.replace(/\s/g, "")}`;
  if (values.brand && values.code) return `part:${values.brand.trim().toLowerCase()}:${values.code.replace(/\s/g, "").toLowerCase()}`;
  return null;
}
