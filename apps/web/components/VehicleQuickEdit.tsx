"use client";

import { FormEvent, useState } from "react";
import { useLanguage } from "./LanguageProvider";
import { apiError, apiFetch, hasPermission } from "../lib/api";

type VehicleData = { id: string; license_plate: string; make: string | null; model: string | null; mileage: number | null };

/** «Modifica veicolo»: corrects plate, make, model and km of the vehicle behind a record, without leaving the page. */
export function VehicleQuickEdit({ plate, onSaved }: { plate: string; onSaved: () => void }) {
  const { t } = useLanguage();
  const [open, setOpen] = useState(false);
  const [vehicle, setVehicle] = useState<VehicleData | null>(null);
  const [form, setForm] = useState({ license_plate: "", make: "", model: "", mileage: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!hasPermission("vehicle.write")) return null;

  async function openForm() {
    setError(""); setOpen(true); setVehicle(null);
    const response = await apiFetch(`/vehicles/by-plate/${encodeURIComponent(plate)}`);
    if (!response.ok) { setError(await apiError(response, "Veicolo non trovato.")); return; }
    const data: VehicleData = await response.json();
    setVehicle(data);
    setForm({ license_plate: data.license_plate, make: data.make || "", model: data.model || "", mileage: data.mileage == null ? "" : String(data.mileage) });
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!vehicle) return;
    const newPlate = form.license_plate.trim().toUpperCase();
    if (!newPlate) { setError(t("Inserisci la targa.")); return; }
    if (newPlate !== vehicle.license_plate.toUpperCase() && !window.confirm(t("Cambiare la targa da {old} a {new}?").replace("{old}", vehicle.license_plate).replace("{new}", newPlate))) return;
    setBusy(true); setError("");
    const mileage = form.mileage.trim();
    const response = await apiFetch(`/vehicles/${vehicle.id}`, {
      method: "PATCH",
      body: JSON.stringify({ license_plate: newPlate, make: form.make.trim() || null, model: form.model.trim() || null, mileage: mileage === "" ? null : Number(mileage) }),
    });
    setBusy(false);
    if (response.status === 409) { setError(t("Esiste già un veicolo con questa targa.")); return; }
    if (!response.ok) { setError(await apiError(response, "Salvataggio non riuscito.")); return; }
    setOpen(false);
    onSaved();
  }

  const field = (key: keyof typeof form, label: string, extra: Record<string, unknown> = {}) => (
    <label>{t(label)}<input value={form[key]} disabled={busy || !vehicle} onChange={(e) => setForm({ ...form, [key]: e.target.value })} {...extra} /></label>
  );

  return (
    <>
      <button type="button" className="secondary vehicle-edit-button" onClick={openForm}>{t("Modifica veicolo")}</button>
      {open && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" onClick={(e) => { if (e.target === e.currentTarget && !busy) setOpen(false); }}>
          <form className="ask-text-box vehicle-edit-box" onSubmit={save}>
            <strong>{t("Modifica veicolo")}</strong>
            {field("license_plate", "Targa", { maxLength: 20, required: true, autoFocus: true, style: { textTransform: "uppercase" } })}
            {field("make", "Marca", { maxLength: 120 })}
            {field("model", "Modello", { maxLength: 120 })}
            {field("mileage", "Chilometri", { type: "number", min: 0, inputMode: "numeric" })}
            {error && <p className="error" role="alert">{error}</p>}
            <div className="ask-text-actions">
              <button type="button" className="secondary" disabled={busy} onClick={() => setOpen(false)}>{t("Annulla")}</button>
              <button type="submit" className="primary" disabled={busy || !vehicle}>{t("Salva")}</button>
            </div>
          </form>
        </div>
      )}
    </>
  );
}
