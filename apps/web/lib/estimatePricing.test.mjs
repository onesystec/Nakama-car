import test from "node:test";
import assert from "node:assert/strict";
import { missingPriceFields, priceLine } from "./estimatePricing.ts";

const base = {category:"PAINT", quantity:"1", unit_price:"0", discount_percent:"0", labor_hours:"0", labor_rate:"0", paint_hours:"2", paint_rate:"40", materials:"0", vat_rate:"22"};

test("painting uses its own hours and rate without requiring bundled materials", () => {
  assert.deepEqual(missingPriceFields(base, null), []);
  assert.equal(priceLine(base, null).total, 97.6);
  assert.deepEqual(missingPriceFields({...base, paint_rate:"0"}, null), ["paint_rate"]);
});

test("separate material rows and saved combined costs retain their value", () => {
  const material = {...base, category:"MATERIAL", paint_hours:"0", quantity:"2", unit_price:"10"};
  assert.deepEqual(missingPriceFields(material, null), []);
  assert.equal(priceLine(material, null).subtotal, 20);
  assert.equal(priceLine({...base, labor_hours:"1", labor_rate:"30", materials:"15"}, null).subtotal, 125);
});
