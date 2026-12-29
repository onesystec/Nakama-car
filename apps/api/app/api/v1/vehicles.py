import re
from datetime import datetime, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.deps import get_db
from app.models.billing import Invoice
from app.models.garage import Customer, RepairCase, Vehicle
from app.models.integrations import VehicleTelemetry
from app.models.lookup import VehicleLookup
from app.models.staff import Diagnosis
from app.providers import targa
from app.schemas.garage import PlateLookupResult, VehicleCreate, VehicleRead, VehicleUpdate
from app.security.context import AuthContext, is_admin, require_any_permission, require_permission
from app.services.audit import record_audit

router = APIRouter(prefix="/vehicles", tags=["vehicles"])


@router.post("", response_model=VehicleRead, status_code=status.HTTP_201_CREATED)
def create_vehicle(
    payload: VehicleCreate,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_permission("vehicle.write")),
):
    plate = payload.license_plate.strip().upper()

    existing = db.scalar(
        select(Vehicle).where(
            Vehicle.tenant_id == auth.tenant_id,
            func.upper(Vehicle.license_plate) == plate,
        )
    )
    if existing:
        raise HTTPException(status_code=409, detail="Vehicle plate already exists")

    if payload.customer_id:
        owner = db.scalar(
            select(Customer).where(
                Customer.id == payload.customer_id,
                Customer.tenant_id == auth.tenant_id,
            )
        )
        if owner is None:
            raise HTTPException(status_code=404, detail="Customer not found")

    data = payload.model_dump()
    data["license_plate"] = plate
    vehicle = Vehicle(tenant_id=auth.tenant_id, **data)
    db.add(vehicle)
    db.commit()
    db.refresh(vehicle)
    return vehicle


@router.get("/by-plate/{license_plate}", response_model=VehicleRead)
def get_vehicle_by_plate(
    license_plate: str,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_any_permission("vehicle.read", "work_order.read")),
):
    # "GE 027 AM", "ge027am" and "GE-027-AM" are the same plate.
    plate = re.sub(r"[^A-Z0-9]", "", license_plate.upper())
    stored = func.replace(func.replace(func.upper(Vehicle.license_plate), " ", ""), "-", "")
    vehicle = db.scalar(
        select(Vehicle).where(Vehicle.tenant_id == auth.tenant_id, stored == plate).limit(1)
    )
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Vehicle not found")
    return vehicle


NEGATIVE_CACHE_DAYS = 7


def month_start() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def monthly_lookups(db: Session, tenant_id: UUID) -> int:
    return db.scalar(
        select(func.count(VehicleLookup.id)).where(
            VehicleLookup.tenant_id == tenant_id,
            VehicleLookup.created_at >= month_start(),
        )
    ) or 0


def lookup_result(plate: str, payload: dict, source: str, cached: bool) -> PlateLookupResult:
    payload = targa.enrich(payload)
    return PlateLookupResult(license_plate=plate, source=source, cached=cached, **{
        key: payload.get(key) for key in (
            "make", "model", "version", "year", "vin", "fuel_type", "engine_size", "power_kw", "doors",
        )
    })


@router.get("/plate-data/{license_plate}", response_model=PlateLookupResult)
def lookup_plate_data(
    license_plate: str,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_permission("vehicle.write")),
):
    return resolve_plate_data(db, auth.tenant_id, license_plate)


def resolve_plate_data(db: Session, tenant_id: UUID, license_plate: str, *, cached_only: bool = False) -> PlateLookupResult:
    """Make/model/version for an Italian plate from the external provider.

    Each real lookup costs one credit, so results are cached per plate and the
    monthly number of lookups is capped by PLATE_LOOKUP_MONTHLY_LIMIT.
    """
    plate = re.sub(r"[^A-Z0-9]", "", license_plate.upper())
    if not 5 <= len(plate) <= 8:
        raise HTTPException(status_code=422, detail="Invalid plate")
    settings = get_settings()
    previous = db.scalar(
        select(VehicleLookup)
        .where(VehicleLookup.tenant_id == tenant_id, VehicleLookup.license_plate == plate)
        .order_by(VehicleLookup.created_at.desc())
        .limit(1)
    )
    if previous is not None:
        created = previous.created_at if previous.created_at.tzinfo else previous.created_at.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - created
        if previous.found and age < timedelta(days=settings.plate_lookup_cache_days):
            return lookup_result(plate, previous.payload or {}, previous.provider, cached=True)
        if not previous.found and age < timedelta(days=NEGATIVE_CACHE_DAYS):
            raise HTTPException(status_code=404, detail="Plate not found")

    if cached_only:
        raise HTTPException(status_code=404, detail="Plate not found in cache")
    provider = targa.get_vehicle_data_provider()
    if provider is None:
        raise HTTPException(status_code=503, detail="Plate lookup not configured")

    if monthly_lookups(db, tenant_id) >= settings.plate_lookup_monthly_limit:
        raise HTTPException(status_code=429, detail="Monthly plate lookup limit reached")

    try:
        vehicle = provider.find_by_plate(plate, "IT")
    except targa.PlateLookupError as exc:
        raise HTTPException(status_code=502, detail=exc.user_message) from exc

    payload = None
    if vehicle is not None:
        payload = {
            "make": vehicle.make, "model": vehicle.model, "version": vehicle.version, "year": vehicle.year,
            "vin": vehicle.vin, "fuel_type": vehicle.fuel_type, "engine_size": vehicle.engine_size,
            "power_kw": vehicle.power_kw, "doors": vehicle.doors, "external_id": vehicle.external_id,
            # Raw provider answer, kept to improve the field mapping later.
            "raw": vehicle.raw,
        }
    db.add(VehicleLookup(
        tenant_id=tenant_id,
        license_plate=plate,
        provider=getattr(provider, "name", "provider"),
        found=vehicle is not None,
        payload=payload,
    ))
    db.commit()
    if payload is None:
        raise HTTPException(status_code=404, detail="Plate not found")
    return lookup_result(plate, payload, getattr(provider, "name", "provider"), cached=False)


@router.get("", response_model=list[VehicleRead])
def list_vehicles(
    q: str = "",
    offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=200),
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_permission("vehicle.read")),
):
    return db.scalars(
        select(Vehicle)
        .where(Vehicle.tenant_id == auth.tenant_id,
            or_(Vehicle.license_plate.icontains(q, autoescape=True), Vehicle.vin.icontains(q, autoescape=True), Vehicle.make.icontains(q, autoescape=True), Vehicle.model.icontains(q, autoescape=True), Vehicle.fleet_number.icontains(q, autoescape=True)))
        .order_by(Vehicle.created_at.desc(), Vehicle.id.desc())
        .offset(offset).limit(limit)
    ).all()


@router.patch("/{vehicle_id}", response_model=VehicleRead)
def update_vehicle(
    vehicle_id: UUID,
    payload: VehicleUpdate,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_permission("vehicle.write")),
):
    vehicle = db.scalar(
        select(Vehicle).where(
            Vehicle.id == vehicle_id,
            Vehicle.tenant_id == auth.tenant_id,
        )
    )
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Vehicle not found")
    if payload.customer_id:
        owner = db.scalar(
            select(Customer).where(
                Customer.id == payload.customer_id,
                Customer.tenant_id == auth.tenant_id,
            )
        )
        if owner is None:
            raise HTTPException(status_code=404, detail="Customer not found")
    changes = payload.model_dump(exclude_unset=True)
    if "license_plate" in changes:
        # Correcting a mistyped plate: same rules as creation, and never a plate already in the workshop.
        plate = (changes.pop("license_plate") or "").strip().upper()
        if plate and plate != vehicle.license_plate:
            if not 5 <= len(re.sub(r"[^A-Z0-9]", "", plate)) <= 8:
                raise HTTPException(status_code=422, detail="Invalid plate")
            duplicate = db.scalar(
                select(Vehicle.id).where(
                    Vehicle.tenant_id == auth.tenant_id,
                    Vehicle.id != vehicle.id,
                    func.upper(Vehicle.license_plate) == plate,
                )
            )
            if duplicate:
                raise HTTPException(status_code=409, detail="Vehicle plate already exists")
            record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="vehicle", entity_id=vehicle.id,
                         action="plate_changed", old_value={"license_plate": vehicle.license_plate}, new_value={"license_plate": plate})
            db.execute(update(Diagnosis).where(Diagnosis.vehicle_id == vehicle.id).values(license_plate=plate))
            vehicle.license_plate = plate
    if changes.get("vehicle_category", "") is None:
        # The category is mandatory; an empty value keeps the current one.
        changes.pop("vehicle_category")
    for key, value in changes.items():
        setattr(vehicle, key, value)
    db.commit()
    db.refresh(vehicle)
    return vehicle


def vehicle_deletion(db: Session, vehicle: Vehicle) -> dict:
    """What deleting the vehicle takes with it, and what stops it (same rules as customers).

    Invoices on its cases always stop it. Repair cases need an administrator and ``force``;
    diagnoses stay without the vehicle and GPS readings go with it.
    """
    def count(model, *where) -> int:
        return db.scalar(select(func.count()).select_from(model).where(*where)) or 0

    case_ids = select(RepairCase.id).where(RepairCase.vehicle_id == vehicle.id)
    invoices = count(Invoice, Invoice.repair_case_id.in_(case_ids))
    cases = count(RepairCase, RepairCase.vehicle_id == vehicle.id)
    return {
        "id": str(vehicle.id),
        "license_plate": vehicle.license_plate,
        "cases": cases,
        "telemetry": count(VehicleTelemetry, VehicleTelemetry.vehicle_id == vehicle.id),
        "invoices": invoices,
        "has_history": bool(cases),
        "blocked": f"Impossibile eliminare il veicolo {vehicle.license_plate}: ha {invoices} fatture, che restano in archivio." if invoices else None,
    }


def deletion_refusal(impact: dict, force: bool, auth: AuthContext) -> tuple[int, str] | None:
    if impact["blocked"]:
        return 409, impact["blocked"]
    if impact["has_history"]:
        if not force:
            return 409, f"Impossibile eliminare il veicolo {impact['license_plate']}: ha {impact['cases']} pratiche."
        if not is_admin(auth):
            return 403, f"Solo un amministratore può eliminare il veicolo {impact['license_plate']}, che ha pratiche."
    return None


def remove_vehicle(db: Session, vehicle: Vehicle, impact: dict, auth: AuthContext) -> None:
    from app.api.v1.cases import remove_case

    for case in db.scalars(select(RepairCase).where(RepairCase.vehicle_id == vehicle.id, RepairCase.tenant_id == auth.tenant_id)).all():
        remove_case(db, case, auth, forced=True)
    db.flush()
    db.execute(update(Diagnosis).where(Diagnosis.vehicle_id == vehicle.id).values(vehicle_id=None))
    for reading in db.scalars(select(VehicleTelemetry).where(VehicleTelemetry.vehicle_id == vehicle.id)).all():
        db.delete(reading)
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="vehicle", entity_id=vehicle.id,
                 action="deleted", old_value={"license_plate": vehicle.license_plate, "cases": impact["cases"], "customer_id": str(vehicle.customer_id) if vehicle.customer_id else None})
    db.delete(vehicle)
    db.flush()


def tenant_vehicle(db: Session, auth: AuthContext, vehicle_id: UUID) -> Vehicle:
    vehicle = db.scalar(select(Vehicle).where(Vehicle.id == vehicle_id, Vehicle.tenant_id == auth.tenant_id))
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Vehicle not found")
    return vehicle


@router.get("/{vehicle_id}/deletion")
def preview_vehicle_deletion(vehicle_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("vehicle.write"))):
    return vehicle_deletion(db, tenant_vehicle(db, auth, vehicle_id))


@router.delete("/{vehicle_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_vehicle(
    vehicle_id: UUID,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_permission("vehicle.write")),
):
    """Remove a vehicle added by mistake or no longer in the fleet; with history only an administrator (``force``)."""
    vehicle = tenant_vehicle(db, auth, vehicle_id)
    impact = vehicle_deletion(db, vehicle)
    refusal = deletion_refusal(impact, force, auth)
    if refusal:
        raise HTTPException(status_code=refusal[0], detail=refusal[1])
    remove_vehicle(db, vehicle, impact, auth)
    db.commit()


class BulkDelete(BaseModel):
    ids: list[UUID] = Field(min_length=1, max_length=500)
    force: bool = False


@router.post("/bulk-delete")
def bulk_delete_vehicles(
    payload: BulkDelete,
    dry_run: bool = False,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_permission("vehicle.write")),
):
    """Delete the selected vehicles that can go and say why the others stay.

    With ``dry_run`` nothing changes: the answer is the plan the confirmation shows.
    """
    vehicles = db.scalars(select(Vehicle).where(Vehicle.id.in_(set(payload.ids)), Vehicle.tenant_id == auth.tenant_id)).all()
    deleted, refused, plans, cases = [], [], [], 0
    for vehicle in sorted(vehicles, key=lambda item: item.license_plate):
        impact = vehicle_deletion(db, vehicle)
        plans.append(impact)
        refusal = deletion_refusal(impact, payload.force, auth)
        if refusal:
            refused.append({"id": impact["id"], "license_plate": vehicle.license_plate, "reason": refusal[1]})
            continue
        if not dry_run:
            remove_vehicle(db, vehicle, impact, auth)
        deleted.append({"id": impact["id"], "license_plate": vehicle.license_plate})
        cases += impact["cases"]
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return {
        "dry_run": dry_run,
        "deleted": deleted,
        "refused": refused,
        "cases": cases,  # the ones that go with the deleted vehicles
        "with_history": [plan["license_plate"] for plan in plans if plan["has_history"] and not plan["blocked"]],
        "blocked": [plan["license_plate"] for plan in plans if plan["blocked"]],
        "is_admin": is_admin(auth),
    }
