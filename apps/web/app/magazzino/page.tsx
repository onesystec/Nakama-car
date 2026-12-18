"use client";
import { mergePhotoValues, photoIdentity } from "../../lib/inventoryPhotos";
import { articleBarcode } from "../../lib/articleBarcode";

import { ChangeEvent, FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { SectionShell } from "../../components/SectionShell";
import { useLanguage } from "../../components/LanguageProvider";
import { apiError, apiFetch, formatMoney, getAccessToken } from "../../lib/api";

type Area = "MECHANICAL" | "BODY";
type AreaFilter = "" | Area;
type Kind = "IN" | "OUT" | "ADJUST";
type Item = {
  id: string; area: Area; category: string; name: string; code?: string | null; brand?: string | null; unit: string;
  quantity: string; min_quantity: string; unit_cost: string; value: string; location?: string | null; supplier?: string | null;
  notes?: string | null; low: boolean; barcode?: string | null; serial_number?: string | null; condition?: string | null; photo?: string | null;
};
type Editing = { item: Item } | { draft: Partial<Item> } | null;
type Movement = {
  id: string; item_id: string; item_name: string; item_code?: string | null; unit: string; area: Area; kind: Kind; quantity: string;
  unit_cost: string; value: string; date: string; case_number?: string | null; plate?: string | null; supplier?: string | null; note?: string | null;
};
type OpenCase = { id: string; case_number: string; plate: string; vehicle?: string | null; area: Area };
type Inventory = {
  area: Area | null; can_manage: boolean; items: Item[];
  totals: Record<Area, { items: number; low: number; value: string }>;
};

const areaLabel: Record<string, string> = { MECHANICAL: "Meccanica", BODY: "Carrozzeria" };
const categories = ["RICAMBIO", "MATERIALE", "VERNICE", "CONSUMABILE", "LUBRIFICANTE", "ATTREZZO", "ALTRO"];
const categoryLabel: Record<string, string> = {
  RICAMBIO: "Ricambio", MATERIALE: "Materiale", VERNICE: "Vernice", CONSUMABILE: "Consumabile",
  LUBRIFICANTE: "Olio e lubrificanti", ATTREZZO: "Attrezzo", ALTRO: "Altro",
};
const conditionLabel: Record<string, string> = { OK: "Funzionante", DA_RIPARARE: "Da riparare", FUORI_USO: "Fuori uso" };
const units = ["PZ", "L", "KG", "M", "CF", "KIT"];
const unitLabel: Record<string, string> = { PZ: "pz", L: "l", KG: "kg", M: "m", CF: "conf.", KIT: "kit" };
const kindLabel: Record<Kind, string> = { IN: "Carico", OUT: "Scarico", ADJUST: "Rettifica" };
type Tab = "items" | "reorder" | "movements";

const n = (value: string | number | null | undefined) => Number(value || 0);
const qty = (value: string | number, unit: string) => `${n(value).toLocaleString("it-IT", { maximumFractionDigits: 2 })} ${unitLabel[unit] || unit.toLowerCase()}`;
const signed = (value: string, unit: string) => `${n(value) > 0 ? "+" : n(value) < 0 ? "−" : ""}${qty(Math.abs(n(value)), unit)}`;
const decimal = (value: string) => value.trim().replace(",", ".") || "0";
function formatDate(value: string) {
  const [year, month, day] = value.slice(0, 10).split("-");
  return `${day}/${month}/${year}`;
}
/** A phone photo -> JPEG data URL of at most `side` px (smaller upload, same reading). */
async function photoData(file: File, side = 1600, quality = 0.88): Promise<string> {
  const url = URL.createObjectURL(file);
  try {
    const image = await new Promise<HTMLImageElement>((resolve, reject) => {
      const img = new Image(); img.onload = () => resolve(img); img.onerror = reject; img.src = url;
    });
    const scale = Math.min(1, side / Math.max(image.naturalWidth, image.naturalHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(image.naturalWidth * scale); canvas.height = Math.round(image.naturalHeight * scale);
    canvas.getContext("2d")?.drawImage(image, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/jpeg", quality);
  } finally {
    URL.revokeObjectURL(url);
  }
}
type PhotoReading = { values: Partial<Record<"name" | "brand" | "code" | "barcode" | "serial_number" | "category" | "unit", string | null>> | null; photo: string; message?: string | null; recognition_basis?: "LABEL" | "VISUAL" | "UNCERTAIN" | null; existing_item?: Item };
async function decodePhotoCode(image: HTMLImageElement): Promise<string | null> {
  const Detector = (window as unknown as { BarcodeDetector?: new () => { detect: (image: HTMLImageElement) => Promise<{ rawValue: string }[]> } }).BarcodeDetector;
  if (Detector) {
    try {
      const codes = await new Detector().detect(image);
      const code = codes.map((entry) => articleBarcode(entry.rawValue)).find(Boolean);
      if (code) return code;
    } catch { /* The local decoder below also handles browsers without BarcodeDetector. */ }
  }
  try {
    const { BrowserMultiFormatReader } = await import("@zxing/browser");
    const result = await new BrowserMultiFormatReader().decodeFromImageElement(image);
    return articleBarcode(result.getText());
  } catch { return null; }
}

async function readPhoto(file: File, knownCode?: string): Promise<PhotoReading> {
  const imageData = await photoData(file);
  const image = new Image();
  image.src = imageData;
  await image.decode();
  const barcode = articleBarcode(knownCode) || await decodePhotoCode(image);
  if (barcode) {
    const lookup = await apiFetch(`/inventory/lookup?code=${encodeURIComponent(barcode)}`);
    if (lookup.ok) {
      const item: Item = await lookup.json();
      return {existing_item: item, values: item, photo: item.photo || "", message: "Articolo già presente: aperta la scheda, senza usare l'IA."};
    }
    if (lookup.status !== 404) throw new Error(await apiError(lookup, "Impossibile cercare l'articolo."));
  }
  const response = await apiFetch("/inventory/read-photo", { method: "POST", body: JSON.stringify({ image: imageData, barcode }) });
  if (!response.ok) throw new Error(await apiError(response, "Impossibile leggere la foto."));
  return response.json();
}

function monthStart() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-01`;
}

export default function MagazzinoPage() {
  const { t } = useLanguage();
  const [signedIn, setSignedIn] = useState(false);
  const [data, setData] = useState<Inventory | null>(null);
  const [movements, setMovements] = useState<Movement[]>([]);
  const [area, setArea] = useState<AreaFilter>("");
  const [tab, setTab] = useState<Tab>("items");
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<Editing>(null);
  const [batchFiles, setBatchFiles] = useState<File[]>([]);
  const [moving, setMoving] = useState<{ item: Item; kind: Kind } | null>(null);
  const [scanning, setScanning] = useState(false);

  async function load() {
    setBusy(true);
    try {
      const [stock, history] = await Promise.all([apiFetch("/inventory"), apiFetch("/inventory/movements?limit=500")]);
      if (!stock.ok) throw new Error(await apiError(stock, "Impossibile caricare il magazzino."));
      const next: Inventory = await stock.json();
      setData(next);
      if (next.area) setArea(next.area);
      if (history.ok) setMovements(await history.json());
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Errore di connessione.");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    const close = (event: KeyboardEvent) => { if (event.key === "Escape") { setMoving(null); setEditing(null); setScanning(false); } };
    document.addEventListener("keydown", close);
    return () => document.removeEventListener("keydown", close);
  }, []);
  useEffect(() => {
    const token = Boolean(getAccessToken());
    setSignedIn(token);
    if (token) void load(); else setBusy(false);
  }, []);

  async function undo(movement: Movement) {
    if (!confirm(`${t("Annullare il movimento")} «${t(kindLabel[movement.kind])} ${signed(movement.quantity, movement.unit)} ${movement.item_name}»?`)) return;
    const response = await apiFetch(`/inventory/movements/${movement.id}`, { method: "DELETE" });
    if (!response.ok) { setError(await apiError(response, "Impossibile annullare il movimento.")); return; }
    await load();
  }

  // What the camera read: the article if we have it, otherwise a new one with that code.
  async function found(code: string, reading?: PhotoReading, file?: File) {
    code = articleBarcode(code) || "";
    setScanning(false);
    if (reading?.existing_item) { setEditing({item: reading.existing_item}); return; }
    const response = code ? await apiFetch(`/inventory/lookup?code=${encodeURIComponent(code)}`) : null;
    if (response?.ok) { setEditing({ item: await response.json() }); return; }
    if (file && !reading) {
      try { reading = await readPhoto(file, code); }
      catch (e) { setError(e instanceof Error ? e.message : "Impossibile leggere la foto."); return; }
      if (reading.existing_item) { setEditing({item: reading.existing_item}); return; }
    }
    const values = reading?.values || {};
    const draft: Partial<Item> = { photo: reading?.photo };
    for (const [key, value] of Object.entries(values)) if (value) (draft as Record<string, string>)[key] = value;
    if (code && !draft.barcode && code !== draft.code) draft.barcode = code;
    setEditing({ draft });
  }

  const fixedArea = data?.area || null;
  const canManage = Boolean(data?.can_manage);
  const shown: Area[] = area ? [area] : ["MECHANICAL", "BODY"];
  const matchText = (values: (string | null | undefined)[]) => {
    const q = query.trim().toLowerCase();
    return !q || values.some((value) => value?.toLowerCase().includes(q));
  };
  const items = useMemo(() => (data?.items || []).filter((row) =>
    (!area || row.area === area)
    && matchText([row.name, row.code, row.brand, row.location, row.supplier, t(categoryLabel[row.category] || row.category)])), [data, area, query, t]);
  const reorder = useMemo(() => items.filter((row) => row.low), [items]);
  const moves = useMemo(() => movements.filter((row) =>
    (!area || row.area === area) && matchText([row.item_name, row.item_code, row.case_number, row.plate, row.supplier, row.note])), [movements, area, query]);

  const total = (key: "items" | "low" | "value") => shown.reduce((sum, code) => sum + n(data?.totals[code]?.[key]), 0);
  const thisMonth = movements.filter((row) => row.kind === "OUT" && row.date >= monthStart() && (!area || row.area === area));
  const usedValue = thisMonth.reduce((sum, row) => sum + n(row.value), 0);

  const itemRow = (row: Item) => (
    <div className={`data-table stock-items${row.low ? " is-low" : ""}`} key={row.id}>
      <span className="c-main stock-name">
        {row.photo ? <img src={row.photo} alt="" className="stock-thumb" /> : <i className="stock-thumb empty" aria-hidden="true" />}
        <span><strong>{row.name}{row.condition && row.condition !== "OK" && <em className={`cond-pill cond-${row.condition.toLowerCase()}`}>{t(conditionLabel[row.condition])}</em>}</strong>
        <small>{[row.code, row.brand, t(categoryLabel[row.category] || row.category)].filter(Boolean).join(" · ")}{row.location && <i className="mobile-only"> · {row.location}</i>}</small></span>
      </span>
      <span className="c-x">{row.location || "—"}</span>
      <span className="c-area"><em className={`area-pill area-${row.area.toLowerCase()}`}>{t(areaLabel[row.area])}</em></span>
      <strong className="c-amount stock-qty">
        {qty(row.quantity, row.unit)}
        <small>{n(row.min_quantity) > 0 ? `${t("min.")} ${qty(row.min_quantity, row.unit)}` : row.low ? t("Esaurito") : ""}</small>
      </strong>
      <span className="c-ref">{formatMoney(row.unit_cost)}<small>{t("Valore")} {formatMoney(row.value)}</small></span>
      <span className="c-sub stock-actions">
        <button type="button" className="stock-in" onClick={() => setMoving({ item: row, kind: "IN" })} title={t("Carico")}>+ {t("Carico")}</button>
        <button type="button" className="stock-out" disabled={n(row.quantity) <= 0} onClick={() => setMoving({ item: row, kind: "OUT" })} title={t("Scarico")}>− {t("Scarico")}</button>
        <button type="button" className="stock-more" onClick={() => setEditing({ item: row })} title={t("Scheda articolo")} aria-label={t("Scheda articolo")}>⋯</button>
      </span>
    </div>
  );

  return (
    <SectionShell title={t("Magazzino")} eyebrow={t("OFFICINA")}
      actions={signedIn && data ? <>
        <button type="button" className="secondary stock-scan-button" onClick={() => setScanning(true)}>▣ {t("Scansiona")}</button>
        <button type="button" className="primary" onClick={() => setEditing({ draft: {} })}>+ {t("Nuovo articolo")}</button>
      </> : undefined}>
      {!signedIn ? (
        <div className="empty-state">{t("Accedi per vedere il magazzino.")} <a href="/login">{t("Accedi")}</a></div>
      ) : (
        <div className="costs-page stock-page">
          <div className="costs-toolbar">
            {fixedArea ? (
              <p className="stock-scope">{t("Magazzino")} <em className={`area-pill area-${fixedArea.toLowerCase()}`}>{t(areaLabel[fixedArea])}</em></p>
            ) : (
              <div className="costs-area" role="tablist" aria-label={t("Reparto")}>
                {([["", "Tutto"], ["MECHANICAL", "Meccanica"], ["BODY", "Carrozzeria"]] as const).map(([code, label]) => (
                  <button key={code || "all"} type="button" role="tab" aria-selected={area === code} className={`area-${code.toLowerCase() || "all"}${area === code ? " active" : ""}`} onClick={() => setArea(code)}>{t(label)}</button>
                ))}
              </div>
            )}
          </div>

          {error && <div className="record-error" role="alert">{t(error)}</div>}

          <section className="kpi-grid nakama-kpis costs-kpis" aria-busy={busy}>
            <button type="button" className="kpi-card" onClick={() => setTab("items")}><span>{t("Articoli in magazzino")}</span><strong>{total("items")}</strong><small>{shown.map((code) => `${t(areaLabel[code])} ${data?.totals[code]?.items ?? 0}`).join(" · ")}</small></button>
            <button type="button" className="kpi-card" onClick={() => setTab("items")}><span>{t("Valore del magazzino")}</span><strong>{formatMoney(total("value"))}</strong><small>{shown.map((code) => `${t(areaLabel[code])} ${formatMoney(data?.totals[code]?.value)}`).join(" · ")}</small></button>
            <button type="button" className="kpi-card" onClick={() => setTab("movements")}><span>{t("Usato questo mese")}</span><strong>{formatMoney(usedValue)}</strong><small>{thisMonth.length} {t("scarichi")}</small></button>
            <button type="button" className={`kpi-card${total("low") > 0 ? " stock-alert" : ""}`} onClick={() => setTab("reorder")}><span>{t("Da riordinare")}</span><strong>{total("low")}</strong></button>
          </section>

          <div className="costs-search stock-filters">
            <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t(tab === "movements" ? "Cerca articolo, targa o pratica" : "Cerca articolo, codice, marca o scaffale")} aria-label={t("Cerca")} />
          </div>
          {busy && !data ? <div className="panel"><div className="empty-state">{t("Caricamento…")}</div></div> : data && (
            <>
              {(tab === "items" || tab === "reorder") && (
                <div className="panel list-panel">
                  <div className="panel-head">
                    <div><h2>{t(tab === "items" ? "Articoli" : "Da riordinare")}</h2></div>
                    <strong>{formatMoney((tab === "items" ? items : reorder).reduce((sum, row) => sum + n(row.value), 0))}</strong>
                  </div>
                  <div className="data-table stock-items head"><span>{t("Articolo")}</span><span>{t("Scaffale")}</span><span>{t("Reparto")}</span><span>{t("Giacenza")}</span><span>{t("Costo unit.")}</span><span>{t("Azioni")}</span></div>
                  {(tab === "items" ? items : reorder).length === 0 ? (
                    <div className="empty-state">
                      {tab === "reorder" ? t("Nessun articolo da riordinare.") : data.items.length === 0
                        ? <>{t("Il magazzino è vuoto.")} <button type="button" className="link-button" onClick={() => setEditing({ draft: {} })}>{t("Aggiungi il primo articolo")}</button></>
                        : t("Nessun articolo trovato.")}
                    </div>
                  ) : (tab === "items" ? items : reorder).map(itemRow)}
                </div>
              )}

              {tab === "movements" && (
                <div className="panel list-panel">
                  <div className="panel-head"><div><h2>{t("Movimenti")}</h2></div></div>
                  <div className="data-table stock-moves head"><span>{t("Data")}</span><span>{t("Articolo")}</span><span>{t("Tipo")}</span><span>{t("Quantità")}</span><span>{t("Pratica / targa")}</span><span>{t("Valore")}</span></div>
                  {moves.length === 0 ? <div className="empty-state">{t("Nessun movimento.")}</div> : moves.map((row) => (
                    <div className="data-table stock-moves" key={row.id}>
                      <span className="c-date">{formatDate(row.date)}</span>
                      <span className="c-main"><strong>{row.item_name}</strong><small>{[row.note && t(row.note), row.supplier].filter(Boolean).join(" · ") || row.item_code}<i className="mobile-only"> · {formatDate(row.date)}</i></small></span>
                      <span className="c-area"><em className={`move-pill move-${row.kind.toLowerCase()}`}>{t(kindLabel[row.kind])}</em></span>
                      <strong className={`c-amount move-qty move-${n(row.quantity) < 0 ? "minus" : "plus"}`}>{signed(row.quantity, row.unit)}</strong>
                      <span className="c-ref">{row.case_number ? <>{row.case_number}<small className="plate-text">{row.plate}</small></> : "—"}</span>
                      <span className="c-sub">{formatMoney(row.value)}{canManage && <button type="button" className="costs-delete" title={t("Annulla movimento")} aria-label={t("Annulla movimento")} onClick={() => void undo(row)}>×</button>}</span>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          {editing && (
            <ItemForm onBatch={(files) => { setEditing(null); setBatchFiles(files); }} onExisting={(existing) => setEditing({item: existing})} key={"item" in editing ? editing.item.id : "new"} item={"item" in editing ? editing.item : null} draft={"draft" in editing ? editing.draft : {}}
              fixedArea={fixedArea} defaultArea={area || "MECHANICAL"} defaultCategory="" canManage={canManage}
              movements={"item" in editing ? movements.filter((row) => row.item_id === editing.item.id) : []}
              onMove={(kind) => { if ("item" in editing) { setMoving({ item: editing.item, kind }); setEditing(null); } }}
              onClose={() => setEditing(null)} onSaved={() => { setEditing(null); void load(); }} />
          )}
          {batchFiles.length > 0 && <PhotoBatch files={batchFiles} fixedArea={fixedArea} defaultArea={area || "MECHANICAL"} canManage={canManage} onClose={() => setBatchFiles([])} onChanged={() => void load()} />}
          {scanning && <Scanner onCode={(code, file) => void found(code, undefined, file)} onPhoto={(reading) => void found(reading.values?.barcode || reading.values?.code || "", reading)} onClose={() => setScanning(false)} />}
          {moving && <MovementForm item={moving.item} kind={moving.kind} onClose={() => setMoving(null)} onSaved={() => { setMoving(null); void load(); }} />}
        </div>
      )}
    </SectionShell>
  );
}

type BatchEntry = { reading?: PhotoReading; error?: string; saved?: boolean; conflicts?: string[]; count: number };
function PhotoBatch({ files, fixedArea, defaultArea, canManage, onClose, onChanged }: {
  files: File[]; fixedArea: Area | null; defaultArea: Area; canManage: boolean; onClose: () => void; onChanged: () => void;
}) {
  const { t } = useLanguage();
  const [groups, setGroups] = useState(() => files.map((_, i) => String(i)));
  const [entries, setEntries] = useState<BatchEntry[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [selected, setSelected] = useState<number | null>(null);
  const [existing, setExisting] = useState<Item | null>(null);
  const [thumbnails, setThumbnails] = useState<string[]>([]);
  const stopped = useRef(false);
  useEffect(() => {
    stopped.current = false;
    // Local temporary previews are released as soon as the batch closes.
    const urls = files.map(file => URL.createObjectURL(file)); setThumbnails(urls);
    return () => { stopped.current = true; urls.forEach(URL.revokeObjectURL); };
  }, [files]);
  const close = () => { stopped.current = true; onClose(); };
  const fileGroups = Array.from(new Set(groups)).map(group => files.filter((_, i) => groups[i] === group));
  async function process() {
    setBusy(true); setProgress(0);
    const result: BatchEntry[] = [];
    let completed = 0;
    for (const group of fileGroups) {
      const readings: PhotoReading[] = [];
      let error = "";
      for (const file of group) {
        if (stopped.current) return;
        try {
          const reading = await readPhoto(file);
          if (!reading.values && reading.message) throw new Error(t(reading.message));
          readings.push(reading);
        } catch (e) { error = e instanceof Error ? e.message : t("Impossibile leggere la foto."); }
        if (stopped.current) return;
        setProgress(++completed);
      }
      if (error) { result.push({error, count: group.length}); continue; }
      const existingItems = readings.flatMap(r => r.existing_item ? [r.existing_item] : []);
      if (new Set(existingItems.map(item => item.id)).size > 1) {
        result.push({error: t("Le foto del gruppo appartengono ad articoli diversi. Separale e riprova."), count: group.length}); continue;
      }
      const { values, conflicts } = mergePhotoValues(readings.map(r => r.values || {}));
      const reading: PhotoReading = { ...readings[0], values,
        photo: readings.find(r => r.photo)?.photo || "", existing_item: existingItems[0],
        message: conflicts.length ? "Dati diversi tra le foto: controlla i campi vuoti prima di salvare." : readings.find(r => r.message)?.message };
      const identity = reading.existing_item?.id || photoIdentity(values);
      const duplicate = identity ? result.find(entry => entry.reading && (entry.reading.existing_item?.id || photoIdentity(entry.reading.values || {})) === identity) : undefined;
      if (duplicate?.reading) {
        const merged = mergePhotoValues([duplicate.reading.values || {}, values]);
        duplicate.conflicts = Array.from(new Set([...(duplicate.conflicts || []), ...merged.conflicts]));
        for (const field of duplicate.conflicts) merged.values[field] = null;
        duplicate.reading.values = merged.values;
        duplicate.count += group.length;
        if (merged.conflicts.length) duplicate.reading.message = "Dati diversi tra le foto: controlla i campi vuoti prima di salvare.";
      } else result.push({reading, conflicts, count: group.length});
    }
    if (!stopped.current) { setEntries(result); setBusy(false); }
  }
  const current = selected === null ? null : entries?.[selected];
  return <>
    <div className="modal-backdrop" onClick={close}>
      <section className="panel stock-dialog stock-photo-batch" role="dialog" aria-modal="true" aria-label={t("Carica più foto")} onClick={e => e.stopPropagation()}>
        <header className="stock-dialog-head"><h2>{t("Carica più foto")}</h2><button className="secondary" onClick={close}>{t("Chiudi")}</button></header>
        <p className="hint">{t("Una foto per articolo. Se più foto mostrano lo stesso ricambio, assegna lo stesso gruppo. Nulla viene salvato senza la tua revisione.")}</p>
        {!entries && !busy && <>
          {files.map((file, i) => <div className="stock-batch-row" key={i}>
            <img src={thumbnails[i]} alt="" /><span>{file.name}</span>
            <label>{t("Gruppo")}<select value={groups[i]} onChange={e => setGroups(old => old.map((value, j) => i === j ? e.target.value : value))}>
              {files.map((_, group) => <option key={group} value={String(group)}>{group + 1}</option>)}
            </select></label>
          </div>)}
          <button className="primary" onClick={() => void process()}>{t("Leggi le foto")} ({files.length})</button>
        </>}
        {busy && <p role="status">{t("Lettura…")} {progress}/{files.length}</p>}
        {entries && <>
          <p role="status">{entries.filter(e => e.saved).length}/{entries.length} {t("articoli salvati")}</p>
          {entries.map((entry, i) => <div className="stock-batch-row" key={i}>
            {entry.reading?.photo && <img src={entry.reading.photo} alt="" />}
            <div><strong>{entry.reading?.values?.name || t("Articolo da verificare")}</strong><small>{entry.count} {t("foto")}</small>
              {entry.error && <p role="alert">{entry.error}</p>}
              {entry.reading?.message && <p>{t(entry.reading.message)}</p>}
              {entry.reading?.existing_item && <small>{t("Articolo già presente")}</small>}
            </div>
            <button className="secondary" disabled={entry.saved} onClick={() => {setSelected(i); setExisting(entry.reading?.existing_item || null);}}>{t(entry.saved ? "Salvato" : "Verifica")}</button>
          </div>)}
          <button className="secondary" onClick={() => {setEntries(null); setProgress(0);}}>{t("Modifica gruppi")}</button>
        </>}
      </section>
    </div>
    {current && <ItemForm key={String(selected) + (existing?.id || "new")} item={existing} draft={{...current.reading?.values, photo:current.reading?.photo} as Partial<Item>}
      fixedArea={fixedArea} defaultArea={defaultArea} defaultCategory="" canManage={canManage} movements={[]}
      onExisting={setExisting} onClose={() => setSelected(null)} onSaved={() => {
        setEntries(old => old?.map((entry, i) => i === selected ? {...entry, saved:true} : entry) || null);
        setSelected(null); onChanged();
      }} />}
  </>;
}

function ItemForm({ onBatch, onExisting, item, draft, fixedArea, defaultArea, defaultCategory, canManage, movements, onMove, onClose, onSaved }: {
  onBatch?: (files: File[]) => void;
  onExisting: (item: Item) => void;
  item: Item | null; draft: Partial<Item>; fixedArea: Area | null; defaultArea: Area; defaultCategory: string; canManage: boolean; movements: Movement[];
  onMove?: (kind: Kind) => void; onClose: () => void; onSaved: () => void;
}) {
  const { t } = useLanguage();
  const start = item || draft;
  const [form, setForm] = useState({
    area: start.area || fixedArea || defaultArea, category: start.category || defaultCategory || "RICAMBIO", name: start.name || "", code: start.code || "",
    barcode: start.barcode || "", serial_number: start.serial_number || "", condition: start.condition || "",
    brand: start.brand || "", unit: start.unit || "PZ", quantity: "", min_quantity: item ? String(n(item.min_quantity)).replace(".", ",") : "",
    unit_cost: item ? String(n(item.unit_cost)).replace(".", ",") : "", location: start.location || "", supplier: start.supplier || "", notes: start.notes || "",
  });
  const [photo, setPhoto] = useState(start.photo || "");
  const [read, setRead] = useState<string[]>(() => draft ? Object.keys(draft).filter((key) => key !== "photo") : []);
  const [reading, setReading] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const galleryRef = useRef<HTMLInputElement>(null);
  const touched = useRef(new Set<string>());

  async function takePhoto(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files || []);
    event.target.value = "";
    if (files.length > 20) { setError("Seleziona al massimo 20 foto alla volta."); return; }
    if (files.length > 1 && onBatch) {
      if ((form.name || photo || touched.current.size) && !confirm(t("Aprire il caricamento multiplo? I dati non salvati di questa scheda verranno scartati."))) return;
      onBatch(files); return;
    }
    if (files[0]) await recognizePhoto(files[0]);
  }

  async function recognizePhoto(file: File, knownCode?: string) {
    setReading(true); setError(""); setNotice("");
    try {
      const result = await readPhoto(file, knownCode);
      if (result.existing_item && result.existing_item.id !== item?.id) { onExisting(result.existing_item); return; }
      setPhoto(result.photo);
      setNotice(result.message || (result.recognition_basis === "VISUAL"
        ? "Tipo riconosciuto dall'immagine: controlla nome e dati prima di salvare."
        : result.recognition_basis === "UNCERTAIN" ? "Articolo non riconosciuto con certezza: aggiungi una foto più chiara dell'etichetta."
        : "Dati letti dalla foto: controllali prima di salvare."));
      const filled = Object.entries(result.values || {}).filter(([key, value]) => value && !touched.current.has(key)).map(([key]) => key);
      setForm((current) => {
        const next = { ...current };
        for (const [key, value] of Object.entries(result.values || {})) {
          if (value && key in next && !touched.current.has(key) && !(next as Record<string, string>)[key]) { (next as Record<string, string>)[key] = value; }
          else if (value && (key === "category" || key === "unit") && !item && !touched.current.has(key)) { (next as Record<string, string>)[key] = value; }
        }
        return next;
      });
      setRead(filled);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Impossibile leggere la foto.");
    } finally {
      setReading(false);
    }
  }
  const mark = (key: string) => read.includes(key) ? "stock-read" : undefined;
  const set = (key: keyof typeof form) => (e: { target: { value: string } }) => { touched.current.add(key); setForm((current) => ({ ...current, [key]: e.target.value })); };

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    const body = { ...form, photo: photo || null, condition: form.category === "ATTREZZO" ? form.condition || null : null, quantity: decimal(form.quantity), min_quantity: decimal(form.min_quantity), unit_cost: decimal(form.unit_cost) };
    const response = await apiFetch(item ? `/inventory/items/${item.id}` : "/inventory/items", { method: item ? "PUT" : "POST", body: JSON.stringify(body) });
    setSaving(false);
    if (!response.ok) { setError(await apiError(response, "Impossibile salvare l'articolo.")); return; }
    onSaved();
  }
  async function remove() {
    if (!item || !confirm(`${t("Eliminare l'articolo")} «${item.name}» ${t("e tutti i suoi movimenti?")}`)) return;
    const response = await apiFetch(`/inventory/items/${item.id}`, { method: "DELETE" });
    if (!response.ok) { setError(await apiError(response, "Impossibile eliminare l'articolo.")); return; }
    onSaved();
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <section className="panel stock-dialog" role="dialog" aria-modal="true" aria-label={t(item ? "Scheda articolo" : "Nuovo articolo")} onClick={(e) => e.stopPropagation()}>
        <header className="stock-dialog-head">
          <div><h2>{item ? item.name : form.name || t("Nuovo articolo")}</h2>{item && <p>{t("In magazzino")}: <strong>{qty(item.quantity, item.unit)}</strong> · {t("Valore")} {formatMoney(item.value)}</p>}</div>
          <button type="button" className="secondary" onClick={onClose}>{t("Chiudi")}</button>
        </header>
        {item && onMove && (
          <div className="stock-dialog-actions">
            <button type="button" className="stock-in" onClick={() => onMove("IN")}>+ {t("Carico")}</button>
            <button type="button" className="stock-out" disabled={n(item.quantity) <= 0} onClick={() => onMove("OUT")}>− {t("Scarico")}</button>
            <button type="button" className="secondary" onClick={() => onMove("ADJUST")}>{t("Conta / rettifica")}</button>
          </div>
        )}
        <div className="stock-photo">
          {photo ? <img src={photo} alt={form.name} /> : <i aria-hidden="true">▣</i>}
          <div>
            <button type="button" className="primary" disabled={reading} onClick={() => fileRef.current?.click()}>{reading ? t("Lettura…") : `◉ ${t("Scatta foto articolo")}`}</button>
            <button type="button" className="secondary" disabled={reading} onClick={() => galleryRef.current?.click()}>{t(onBatch && !item ? "Carica foto (anche più di una)" : "Carica foto articolo")}</button>
            <button type="button" className="secondary" onClick={() => setScanning(true)}>▣ {t("Scansiona codice")}</button>
            {photo && <button type="button" className="ghost" onClick={() => setPhoto("")}>{t("Togli foto")}</button>}
            <input ref={fileRef} type="file" accept="image/*" capture="environment" hidden onChange={(e) => void takePhoto(e)} />
            <input ref={galleryRef} type="file" accept="image/*" multiple={!!onBatch && !item} hidden onChange={(e) => void takePhoto(e)} />
            <p className="hint">{t("La foto propone nome, marca e codici leggibili. Prezzi e quantità restano da inserire.")}</p>
          </div>
        </div>
        {notice && <p className="hint" role="status">{t(notice)}</p>}
        {scanning && <Scanner onCode={(code, file) => {
          setScanning(false);
          const barcode = articleBarcode(code);
          if (barcode) { setForm((current) => ({...current, barcode})); setRead(["barcode"]); }
          if (file) void recognizePhoto(file, code);
          else void apiFetch(`/inventory/lookup?code=${encodeURIComponent(code)}`).then(async (response) => { if (response.ok) onExisting(await response.json()); });
        }} onClose={() => setScanning(false)} />}
        <form className="record-form stock-form" onSubmit={save}>
          <label className="wide">{t("Nome articolo")}<input required className={mark("name")} value={form.name} onChange={set("name")} /></label>
          <label>{t("Reparto")}
            <select value={form.area} onChange={set("area")} disabled={Boolean(fixedArea)}>
              <option value="MECHANICAL">{t("Meccanica")}</option><option value="BODY">{t("Carrozzeria")}</option>
            </select>
          </label>
          <label>{t("Categoria")}<select className={mark("category")} value={form.category} onChange={set("category")}>{categories.map((code) => <option key={code} value={code}>{t(categoryLabel[code])}</option>)}</select></label>
          <label>{t("Codice / OEM")}<input className={mark("code")} value={form.code} onChange={set("code")} /></label>
          <label>{t("Codice a barre")}<input className={mark("barcode")} value={form.barcode} onChange={set("barcode")} inputMode="numeric" /></label>
          <label>{t("Marca")}<input className={mark("brand")} value={form.brand} onChange={set("brand")} /></label>
          {form.category === "ATTREZZO" && <>
            <label>{t("N. di serie")}<input className={mark("serial_number")} value={form.serial_number} onChange={set("serial_number")} /></label>
            <label>{t("Stato")}<select value={form.condition || "OK"} onChange={set("condition")}>{Object.entries(conditionLabel).map(([code, label]) => <option key={code} value={code}>{t(label)}</option>)}</select></label>
          </>}
          {!item && <label>{t("Quantità presente")}<input inputMode="decimal" value={form.quantity} onChange={set("quantity")} placeholder="0" /></label>}
          <label>{t("Unità")}<select className={mark("unit")} value={form.unit} onChange={set("unit")}>{units.map((code) => <option key={code} value={code}>{unitLabel[code]}</option>)}</select></label>
          <label>{t("Scorta minima")}<input inputMode="decimal" value={form.min_quantity} onChange={set("min_quantity")} placeholder="0" /></label>
          <label>{t("Costo unitario (€)")}<input inputMode="decimal" value={form.unit_cost} onChange={set("unit_cost")} placeholder="0,00" /></label>
          <label>{t("Scaffale / posizione")}<input value={form.location} onChange={set("location")} /></label>
          <label>{t("Fornitore")}<input value={form.supplier} onChange={set("supplier")} /></label>
          <label className="wide">{t("Note")}<input value={form.notes} onChange={set("notes")} /></label>
          {error && <p className="record-error wide" role="alert">{t(error)}</p>}
          <div className="record-form-actions">
            <button className="primary" disabled={saving || reading}>{t(item ? "Salva modifiche" : "Aggiungi al magazzino")}</button>
            <button type="button" className="secondary" onClick={onClose}>{t("Annulla")}</button>
            {item && canManage && <button type="button" className="secondary record-delete" onClick={() => void remove()}>{t("Elimina articolo")}</button>}
          </div>
        </form>
        {item && (
          <div className="stock-history">
            <h3>{t("Storico movimenti")}</h3>
            {movements.length === 0 ? <p className="hint">{t("Nessun movimento.")}</p> : movements.slice(0, 30).map((row) => (
              <div key={row.id} className="stock-history-row">
                <span>{formatDate(row.date)}</span>
                <em className={`move-pill move-${row.kind.toLowerCase()}`}>{t(kindLabel[row.kind])}</em>
                <strong className={`move-qty move-${n(row.quantity) < 0 ? "minus" : "plus"}`}>{signed(row.quantity, row.unit)}</strong>
                <span>{row.case_number ? <>{row.case_number} <b className="plate-text">{row.plate}</b></> : [row.note && t(row.note), row.supplier].filter(Boolean).join(" · ")}</span>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

function MovementForm({ item, kind: initialKind, onClose, onSaved }: { item: Item; kind: Kind; onClose: () => void; onSaved: () => void }) {
  const { t } = useLanguage();
  const [kind, setKind] = useState<Kind>(initialKind);
  const [form, setForm] = useState({ quantity: "", unit_cost: String(n(item.unit_cost) || "").replace(".", ","), supplier: item.supplier || "", repair_case_id: "", note: "", date: new Date().toISOString().slice(0, 10) });
  const [cases, setCases] = useState<OpenCase[]>([]);
  const [caseQuery, setCaseQuery] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const set = (key: keyof typeof form) => (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value });

  useEffect(() => {
    apiFetch("/inventory/cases").then(async (response) => { if (response.ok) setCases(await response.json()); }).catch(() => undefined);
  }, []);
  const matching = useMemo(() => {
    const q = caseQuery.trim().toLowerCase().replace(/\s/g, "");
    const own = cases.filter((row) => row.area === item.area);
    const list = own.length ? own : cases;
    return q ? cases.filter((row) => `${row.plate}${row.case_number}${row.vehicle || ""}`.toLowerCase().replace(/\s/g, "").includes(q)) : list;
  }, [cases, caseQuery, item.area]);

  const amount = n(decimal(form.quantity));
  const after = kind === "IN" ? n(item.quantity) + amount : kind === "OUT" ? n(item.quantity) - amount : amount;

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    const body = {
      kind, quantity: decimal(form.quantity), date: form.date, note: form.note || null,
      unit_cost: kind === "IN" && form.unit_cost.trim() ? decimal(form.unit_cost) : null,
      supplier: kind === "IN" ? form.supplier || null : null,
      repair_case_id: kind === "OUT" && form.repair_case_id ? form.repair_case_id : null,
    };
    const response = await apiFetch(`/inventory/items/${item.id}/movements`, { method: "POST", body: JSON.stringify(body) });
    setSaving(false);
    if (!response.ok) { setError(await apiError(response, "Impossibile registrare il movimento.")); return; }
    onSaved();
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <section className="panel stock-dialog small" role="dialog" aria-modal="true" aria-label={t(kindLabel[kind])} onClick={(e) => e.stopPropagation()}>
        <header className="stock-dialog-head">
          <div><h2>{item.name}</h2><p>{t("In magazzino")}: <strong>{qty(item.quantity, item.unit)}</strong>{item.location ? ` · ${item.location}` : ""}</p></div>
          <button type="button" className="secondary" onClick={onClose}>{t("Chiudi")}</button>
        </header>
        <div className="costs-area stock-kind" role="tablist">
          {(["IN", "OUT", "ADJUST"] as Kind[]).map((code) => (
            <button key={code} type="button" role="tab" aria-selected={kind === code} className={`kind-${code.toLowerCase()}${kind === code ? " active" : ""}`} onClick={() => setKind(code)}>{t(kindLabel[code])}</button>
          ))}
        </div>
        <form className="record-form stock-form" onSubmit={save}>
          <label>{t(kind === "ADJUST" ? "Quantità contata" : kind === "IN" ? "Quantità arrivata" : "Quantità usata")} ({unitLabel[item.unit]})
            <input autoFocus required inputMode="decimal" value={form.quantity} onChange={set("quantity")} placeholder="0" />
          </label>
          <label>{t("Data")}<input type="date" required value={form.date} onChange={set("date")} /></label>
          {kind === "IN" && <>
            <label>{t("Costo unitario (€)")}<input inputMode="decimal" value={form.unit_cost} onChange={set("unit_cost")} placeholder="0,00" /></label>
            <label>{t("Fornitore")}<input value={form.supplier} onChange={set("supplier")} /></label>
          </>}
          {kind === "OUT" && (
            <div className="wide stock-case">
              <label>{t("Per quale pratica?")}<input type="search" value={caseQuery} onChange={(e) => setCaseQuery(e.target.value)} placeholder={t("Cerca targa o numero pratica")} /></label>
              <div className="stock-case-list" role="listbox">
                <button type="button" role="option" aria-selected={!form.repair_case_id} className={!form.repair_case_id ? "active" : ""} onClick={() => setForm({ ...form, repair_case_id: "" })}>{t("Uso interno / nessuna pratica")}</button>
                {matching.slice(0, 12).map((row) => (
                  <button key={row.id} type="button" role="option" aria-selected={form.repair_case_id === row.id} className={form.repair_case_id === row.id ? "active" : ""} onClick={() => setForm({ ...form, repair_case_id: row.id })}>
                    <b className="plate-text">{row.plate}</b> <span>{row.case_number}{row.vehicle ? ` · ${row.vehicle}` : ""}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
          <label className="wide">{t("Nota")}<input value={form.note} onChange={set("note")} /></label>
          {form.quantity && <p className={`hint wide stock-after${after < 0 ? " negative" : ""}`}>{t("Dopo questo movimento")}: <strong>{qty(after, item.unit)}</strong></p>}
          {error && <p className="record-error wide" role="alert">{t(error)}</p>}
          <div className="record-form-actions">
            <button className="primary" disabled={saving}>{t("Registra")} {t(kindLabel[kind]).toLowerCase()}</button>
            <button type="button" className="secondary" onClick={onClose}>{t("Annulla")}</button>
          </div>
        </form>
      </section>
    </div>
  );
}

/** Camera scanner for barcodes and QR codes: the browser's own detector where there is one
 *  (Android, Chrome), ZXing otherwise (iPhone, Mac). A photo or typing the code also work. */
function Scanner({ onCode, onPhoto, onClose }: { onCode: (code: string, photo?: File) => void; onPhoto?: (reading: PhotoReading) => void; onClose: () => void }) {
  const { t } = useLanguage();
  const video = useRef<HTMLVideoElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const [manual, setManual] = useState("");
  const [error, setError] = useState("");
  const [reading, setReading] = useState(false);
  const done = useRef(false);
  const stopCamera = useRef<() => void>(() => {});
  const [photoOnly, setPhotoOnly] = useState(false);

  useEffect(() => {
    let cancelled = false;
    done.current = false;
    const stop = () => stopCamera.current();
    const hit = (text: string) => {
      if (cancelled || done.current || !text.trim()) return;
      done.current = true;
      const canvas = document.createElement("canvas");
      const frame = video.current;
      if (frame?.videoWidth) {
        const scale = Math.min(1, 1600 / Math.max(frame.videoWidth, frame.videoHeight));
        canvas.width = Math.round(frame.videoWidth * scale); canvas.height = Math.round(frame.videoHeight * scale);
        canvas.getContext("2d")?.drawImage(frame, 0, 0, canvas.width, canvas.height);
        canvas.toBlob((blob) => {
          stop();
          if (!cancelled) onCode(text.trim(), blob ? new File([blob], "scansione.jpg", {type: "image/jpeg"}) : undefined);
        }, "image/jpeg", 0.88);
      } else { stop(); onCode(text.trim()); }
    };
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setPhotoOnly(true);
      return () => { cancelled = true; stop(); };
    }
    (async () => {
      try {
        const Detector = (window as unknown as { BarcodeDetector?: new () => { detect: (v: HTMLVideoElement) => Promise<{ rawValue: string }[]> } }).BarcodeDetector;
        if (Detector) {
          const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
          if (cancelled) { stream.getTracks().forEach(track => track.stop()); return; }
          let timer = 0;
          stopCamera.current = () => { window.clearInterval(timer); stream.getTracks().forEach(track => track.stop()); };
          const detector = new Detector();
          if (!video.current) return stop();
          video.current.srcObject = stream;
          await video.current.play();
          if (cancelled || done.current) return stop();
          timer = window.setInterval(async () => {
            if (cancelled || done.current || !video.current) return;
            const codes = await detector.detect(video.current).catch(() => []);
            if (codes[0]) hit(codes[0].rawValue);
          }, 250);
        } else {
          const { BrowserMultiFormatReader } = await import("@zxing/browser");
          if (cancelled || !video.current) return;
          const controls = await new BrowserMultiFormatReader().decodeFromConstraints({ video: { facingMode: "environment" } }, video.current, (result) => { if (result) hit(result.getText()); });
          if (cancelled || done.current) { controls.stop(); return; }
          stopCamera.current = () => controls.stop();
        }
      } catch {
        stop();
        if (!cancelled) { setPhotoOnly(true); setError("Fotocamera non disponibile: usa una foto o scrivi il codice."); }
      }
    })();
    return () => { cancelled = true; stop(); };
  }, []);

  async function photo(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    stopCamera.current();
    setPhotoOnly(true);
    if (!onPhoto) { done.current = true; onCode("", file); return; }
    setReading(true); setError("");
    try {
      const result = await readPhoto(file);
      if (!result.values && result.message) throw new Error(t(result.message));
      done.current = true;
      onPhoto(result);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Impossibile leggere la foto.");
    } finally {
      setReading(false);
    }
  }

  return (
    <div className="modal-backdrop stock-scanner-backdrop" onClick={onClose}>
      <section className="panel stock-dialog small stock-scanner" role="dialog" aria-modal="true" aria-label={t("Scansiona")} onClick={(e) => e.stopPropagation()}>
        <header className="stock-dialog-head"><div><h2>{t("Scansiona")}</h2></div><button type="button" className="secondary" onClick={onClose}>{t("Chiudi")}</button></header>
        {!photoOnly && <div className="stock-camera"><video ref={video} muted playsInline /><i aria-hidden="true" /></div>}
        {photoOnly && <p className="hint">{t("Scatta una foto del codice o dell’etichetta: il lettore cercherà l’articolo.")}</p>}
        {error && <p className="record-error" role="alert">{t(error)}</p>}
        <form className="stock-manual" onSubmit={(e) => { e.preventDefault(); if (manual.trim() && !reading) { done.current = true; stopCamera.current(); onCode(manual.trim()); } }}>
          <input disabled={reading} value={manual} onChange={(e) => setManual(e.target.value)} placeholder={t("Codice")} aria-label={t("Codice")} />
          <button className="primary" disabled={reading || !manual.trim()}>{t("Cerca")}</button>
        </form>
        <>
          <button type="button" className="secondary" disabled={reading} onClick={() => fileRef.current?.click()}>{reading ? t("Lettura…") : `◉ ${t(photoOnly ? "Scatta foto del codice" : "Leggi da foto")}`}</button>
          <input ref={fileRef} type="file" accept="image/*" capture="environment" hidden onChange={(e) => void photo(e)} />
        </>
      </section>
    </div>
  );
}
