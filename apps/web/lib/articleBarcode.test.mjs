import test from "node:test";
import assert from "node:assert/strict";
import { articleBarcode } from "./articleBarcode.ts";

test("QR links never become product barcodes; numeric and alphanumeric identifiers remain", () => {
  for (const value of ["http://aam-europe.contitech.de/pic.cshtml?ID=4PK1022%20EL", "HTTPS://example.com", "www.example.com", "mailto:a@example.com"]) assert.equal(articleBarcode(value), null);
  assert.equal(articleBarcode("5 901655 240344"), "5901655240344");
  assert.equal(articleBarcode("PART-001"), "PART-001");
});
