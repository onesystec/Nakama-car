import test from "node:test";
import assert from "node:assert/strict";
import { mergePhotoValues, photoIdentity } from "./inventoryPhotos.ts";

test("same product photos complete fields but conflicting codes need review", () => {
  const merged = mergePhotoValues([{name:"Filtro", code:"A1"}, {brand:"Bosch", code:"B2"}, {code:"A1"}]);
  assert.equal(merged.values.brand, "Bosch");
  assert.equal(merged.values.code, null);
  assert.deepEqual(merged.conflicts, ["code"]);
});
test("only product identifiers combine separate photo groups", () => {
  assert.equal(photoIdentity({name:"Filtro"}), null);
  assert.equal(photoIdentity({code:"A1"}), null);
  assert.equal(photoIdentity({barcode:"123 456"}), photoIdentity({barcode:"123456"}));
  assert.equal(photoIdentity({brand:"BOSCH",code:"A 1"}), photoIdentity({brand:"Bosch",code:"A1"}));
  assert.notEqual(photoIdentity({brand:"Bosch",code:"A1"}), photoIdentity({brand:"Bosch",code:"A2"}));
});
