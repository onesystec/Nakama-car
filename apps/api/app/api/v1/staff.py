"""Workshop staff: my profile, quick diagnoses for the office, my work (tasks as buttons)."""
from datetime import date, datetime, timezone
from urllib.parse import quote
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.cases import next_case_number
from app.api.v1.estimates import apply_terms, calculate_line, recalculate, terms_of
from app.api.v1.renders import VIEW_PATTERN, plate_spots_for
from app.db.deps import get_db
from app.models.estimating import Estimate, EstimateLine, EstimateLineCategory, EstimateStatus, LaborRate, LaborType
from app.models.garage import Customer, RepairCase, RepairCaseStatus, Vehicle
from app.models.identity import User
from app.models.media import DB_STORAGE_PREFIX, Media, MediaCategory, MediaType
from app.models.staff import Diagnosis, DiagnosisLine, DiagnosisStatus, QuickItem, StaffDocument, UserProfile
from app.models.workshop import WorkOrder, WorkOrderStatus, WorkOrderTask, WorkTaskStatus
from app.schemas.estimating import EstimateLineCreate
from app.security.context import AuthContext, get_auth_context, is_admin, require_permission
from app.services import staff
from app.services.audit import record_audit
from app.services.numbering import next_number
from app.services.contracts import customer_display_name, find_active_contract
from app.services.photos import MAX_UPLOAD_BYTES, PhotoError, prepare_photo
from app.services.tracking import case_render
from app.services.workshop import ensure_item_tasks
from app.services.uploads import read_body

router = APIRouter(tags=["staff"])

CLOSED_ORDERS = (WorkOrderStatus.DELIVERED, WorkOrderStatus.INVOICED)
# Repair cases that have not reached the workshop yet (diagnosis, estimate, customer answer).
WAITING_CASES = (RepairCaseStatus.NEW, RepairCaseStatus.WAITING_APPROVAL)
# Where an estimate is in the flow office -> customer, as shown to the worker.
ESTIMATE_STAGE = {
    EstimateStatus.DRAFT: "OFFICE",      # the office is preparing the estimate
    EstimateStatus.SENT: "CUSTOMER",     # link sent, waiting for the customer
    EstimateStatus.REJECTED: "REJECTED",  # the customer said no
}


# ---------- my profile ----------

class ProfileUpdate(BaseModel):
    """Personal details of a worker. Every field is optional: the worker fills what the office needs
    (contract, payroll, emergencies); the administration can complete it too."""
    phone: str | None = Field(default=None, max_length=32)
    birth_date: date | None = None
    birth_place: str | None = Field(default=None, max_length=120)
    tax_code: str | None = Field(default=None, max_length=32)
    address: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=16)
    iban: str | None = Field(default=None, max_length=42)
    emergency_contact: str | None = Field(default=None, max_length=160)
    emergency_phone: str | None = Field(default=None, max_length=32)
    skills: str | None = Field(default=None, max_length=2000)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("*", mode="before")
    @classmethod
    def blank_to_none(cls, value):
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    @field_validator("tax_code")
    @classmethod
    def clean_tax_code(cls, value):
        if value is None:
            return None
        value = "".join(value.split()).upper()
        # Italian codice fiscale (16 characters) or a 11-digit number; foreign workers may have other codes.
        if not value.isalnum() or not 8 <= len(value) <= 20:
            raise ValueError("Codice fiscale non valido")
        if len(value) == 16 and not (value[:6].isalpha() and value[6:8].isdigit()):
            raise ValueError("Codice fiscale non valido")
        return value

    @field_validator("iban")
    @classmethod
    def clean_iban(cls, value):
        if value is None:
            return None
        value = "".join(value.split()).upper()
        if not (15 <= len(value) <= 34 and value[:2].isalpha() and value[2:4].isdigit() and value.isalnum()):
            raise ValueError("IBAN non valido")
        digits = "".join(str(int(ch, 36)) for ch in value[4:] + value[:4])
        if int(digits) % 97 != 1:
            raise ValueError("IBAN non valido: controlla le cifre")
        return value

    @field_validator("birth_date")
    @classmethod
    def plausible_birth_date(cls, value):
        if value is not None and not date(1900, 1, 1) <= value <= date.today():
            raise ValueError("Data di nascita non valida")
        return value


PROFILE_FIELDS = list(ProfileUpdate.model_fields)


def profile_dict(profile: UserProfile | None) -> dict:
    data = {field: getattr(profile, field) if profile else None for field in PROFILE_FIELDS}
    if data["birth_date"] is not None:
        data["birth_date"] = data["birth_date"].isoformat()
    return data | {"work_area": profile.work_area if profile else None}


def get_profile(db: Session, user_id) -> UserProfile | None:
    return db.scalar(select(UserProfile).where(UserProfile.user_id == user_id))


def save_profile(db: Session, user_id, payload: ProfileUpdate) -> UserProfile:
    profile = get_profile(db, user_id)
    if profile is None:
        profile = UserProfile(user_id=user_id)
        db.add(profile)
    for field, value in payload.model_dump().items():
        setattr(profile, field, value)
    return profile


def me_dict(db: Session, auth: AuthContext) -> dict:
    user = db.get(User, auth.user_id)
    roles = staff.user_roles(db, auth.user_id, auth.tenant_id)
    profile = get_profile(db, auth.user_id)
    return {
        "id": str(user.id), "email": user.email, "first_name": user.first_name, "last_name": user.last_name,
        "roles": roles, "permissions": sorted(auth.permissions),
        "work_area": staff.area_for(roles, profile), "profile": profile_dict(profile),
    }


@router.get("/me")
def me(db: Session = Depends(get_db), auth: AuthContext = Depends(get_auth_context)):
    return me_dict(db, auth)


@router.put("/me/profile")
def update_my_profile(payload: ProfileUpdate, db: Session = Depends(get_db), auth: AuthContext = Depends(get_auth_context)):
    save_profile(db, auth.user_id, payload)
    db.commit()
    return me_dict(db, auth)


class StaffAreaUpdate(BaseModel):
    work_area: Literal["BODY", "MECHANICAL", "ALL"]


def tenant_user(db: Session, auth: AuthContext, user_id: UUID) -> User:
    from app.models.identity import UserTenant

    user = db.scalar(select(User).join(UserTenant, UserTenant.user_id == User.id).where(User.id == user_id, UserTenant.tenant_id == auth.tenant_id))
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@router.get("/users/{user_id}/profile")
def user_profile(user_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("users.manage"))):
    user = tenant_user(db, auth, user_id)
    roles = staff.user_roles(db, user.id, auth.tenant_id)
    profile = get_profile(db, user.id)
    return {"id": str(user.id), "first_name": user.first_name, "last_name": user.last_name, "email": user.email,
            "roles": roles, "work_area": staff.area_for(roles, profile), "profile": profile_dict(profile)}


@router.put("/users/{user_id}/profile")
def update_user_profile(user_id: UUID, payload: ProfileUpdate, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("users.manage"))):
    """The administration completes or corrects a worker's personal details."""
    user = tenant_user(db, auth, user_id)
    before = profile_dict(get_profile(db, user.id))
    save_profile(db, user.id, payload)
    db.flush()
    after = profile_dict(get_profile(db, user.id))
    changed = sorted(field for field in PROFILE_FIELDS if before[field] != after[field])
    if changed:  # which fields, never their values (personal data stays out of the audit log)
        record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="user", entity_id=user.id,
                     action="PROFILE_UPDATED", new_value={"changed_fields": changed})
    db.commit()
    return user_profile(user_id, db, auth)


@router.put("/users/{user_id}/area")
def set_user_area(user_id: UUID, payload: StaffAreaUpdate, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("users.manage"))):
    """Main account decides whether a worker is meccanica or carrozzeria (ALL = both)."""
    user = tenant_user(db, auth, user_id)
    profile = get_profile(db, user.id)
    if profile is None:
        profile = UserProfile(user_id=user.id)
        db.add(profile)
    profile.work_area = payload.work_area
    db.commit()
    return user_profile(user_id, db, auth)


# ---------- personal documents (only the worker and the administration) ----------

DOCUMENT_KINDS = ("IDENTITY", "DRIVING_LICENSE", "CONTRACT", "CERTIFICATE", "OTHER")
MAX_DOCUMENTS_PER_USER = 40
# PDF, photos/scans and Word: what an ID card, a licence, a contract or a certificate comes as.
DOCUMENT_TYPES = {
    "application/pdf": b"%PDF",
    "image/jpeg": b"\xff\xd8\xff",
    "image/png": b"\x89PNG",
    "image/webp": b"RIFF",
    "image/heic": None, "image/heif": None,
    "application/msword": b"\xd0\xcf\x11\xe0",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": b"PK",
}


def staff_document_dict(document: StaffDocument) -> dict:
    return {
        "id": str(document.id), "kind": document.kind, "filename": document.filename, "content_type": document.content_type,
        "size_bytes": document.size_bytes, "expires_on": document.expires_on.isoformat() if document.expires_on else None,
        "uploaded_by": str(document.uploaded_by) if document.uploaded_by else None,
        "uploaded_by_me": None, "created_at": document.created_at.isoformat() if document.created_at else None,
    }


def list_documents_of(db: Session, auth: AuthContext, owner_id: UUID) -> list[dict]:
    documents = db.scalars(select(StaffDocument).where(StaffDocument.user_id == owner_id, StaffDocument.tenant_id == auth.tenant_id)
                           .order_by(StaffDocument.created_at.desc())).all()
    return [staff_document_dict(document) | {"uploaded_by_me": document.uploaded_by == auth.user_id} for document in documents]


def document_of(db: Session, auth: AuthContext, owner_id: UUID, document_id: UUID) -> StaffDocument:
    document = db.scalar(select(StaffDocument).where(
        StaffDocument.id == document_id, StaffDocument.user_id == owner_id, StaffDocument.tenant_id == auth.tenant_id,
    ))
    if document is None:
        raise HTTPException(status_code=404, detail="Documento non trovato")
    return document


async def add_document(request: Request, db: Session, auth: AuthContext, owner_id: UUID, filename: str, kind: str, expires_on: date | None) -> dict:
    if kind not in DOCUMENT_KINDS:
        raise HTTPException(status_code=422, detail="Tipo di documento non valido")
    count = db.scalar(select(func.count(StaffDocument.id)).where(StaffDocument.user_id == owner_id, StaffDocument.tenant_id == auth.tenant_id)) or 0
    if count >= MAX_DOCUMENTS_PER_USER:
        raise HTTPException(status_code=409, detail=f"Massimo {MAX_DOCUMENTS_PER_USER} documenti per persona")
    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if content_type not in DOCUMENT_TYPES:
        raise HTTPException(status_code=415, detail="Formato non accettato: carica un PDF, una foto (JPG, PNG, HEIC) o un file Word.")
    content = await read_body(request, MAX_UPLOAD_BYTES, "File troppo grande (max 15 MB).")
    if not content:
        raise HTTPException(status_code=422, detail="Il file è vuoto.")
    signature = DOCUMENT_TYPES[content_type]
    if signature is not None and not content.startswith(signature):
        raise HTTPException(status_code=415, detail="Il file non corrisponde al formato indicato.")
    document = StaffDocument(
        tenant_id=auth.tenant_id, user_id=owner_id, kind=kind, filename=filename.strip().replace("/", "_").replace("\\", "_")[:255] or "documento",
        content_type=content_type, size_bytes=len(content), expires_on=expires_on, uploaded_by=auth.user_id, content=content,
    )
    db.add(document)
    db.flush()
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="user", entity_id=owner_id,
                 action="DOCUMENT_ADDED", new_value={"document_id": str(document.id), "kind": kind})
    db.commit()
    db.refresh(document)
    return staff_document_dict(document) | {"uploaded_by_me": True}


def download_document(db: Session, auth: AuthContext, owner_id: UUID, document_id: UUID) -> Response:
    document = document_of(db, auth, owner_id, document_id)
    if owner_id != auth.user_id:  # who looked at someone else's document (GDPR accountability)
        record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="user", entity_id=owner_id,
                     action="DOCUMENT_VIEWED", new_value={"document_id": str(document.id), "kind": document.kind})
        db.commit()
    return Response(content=document.content, media_type=document.content_type, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(document.filename)}",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
    })


def remove_document(db: Session, auth: AuthContext, owner_id: UUID, document_id: UUID, admin: bool) -> Response:
    document = document_of(db, auth, owner_id, document_id)
    # The worker removes what they uploaded; what the office uploaded (e.g. the contract) only the office.
    if not admin and document.uploaded_by != auth.user_id:
        raise HTTPException(status_code=403, detail="Questo documento è stato caricato dall’amministrazione: solo lei può eliminarlo.")
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="user", entity_id=owner_id,
                 action="DOCUMENT_DELETED", old_value={"document_id": str(document.id), "kind": document.kind})
    db.delete(document)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me/documents")
def my_documents(db: Session = Depends(get_db), auth: AuthContext = Depends(get_auth_context)):
    return list_documents_of(db, auth, auth.user_id)


@router.post("/me/documents", status_code=status.HTTP_201_CREATED)
async def upload_my_document(
    request: Request, filename: str = Query(min_length=1, max_length=255), kind: str = Query("OTHER"), expires_on: date | None = Query(None),
    db: Session = Depends(get_db), auth: AuthContext = Depends(get_auth_context),
):
    return await add_document(request, db, auth, auth.user_id, filename, kind, expires_on)


@router.get("/me/documents/{document_id}")
def read_my_document(document_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(get_auth_context)):
    return download_document(db, auth, auth.user_id, document_id)


@router.delete("/me/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_my_document(document_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(get_auth_context)):
    return remove_document(db, auth, auth.user_id, document_id, admin=is_admin(auth))


@router.get("/users/{user_id}/documents")
def user_documents(user_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("users.manage"))):
    return list_documents_of(db, auth, tenant_user(db, auth, user_id).id)


@router.post("/users/{user_id}/documents", status_code=status.HTTP_201_CREATED)
async def upload_user_document(
    user_id: UUID, request: Request, filename: str = Query(min_length=1, max_length=255), kind: str = Query("OTHER"),
    expires_on: date | None = Query(None), db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("users.manage")),
):
    return await add_document(request, db, auth, tenant_user(db, auth, user_id).id, filename, kind, expires_on)


@router.get("/users/{user_id}/documents/{document_id}")
def read_user_document(user_id: UUID, document_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("users.manage"))):
    return download_document(db, auth, tenant_user(db, auth, user_id).id, document_id)


@router.delete("/users/{user_id}/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user_document(user_id: UUID, document_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("users.manage"))):
    return remove_document(db, auth, tenant_user(db, auth, user_id).id, document_id, admin=True)


# ---------- quick-add list (workshop's own items) ----------

class QuickItemIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    kind: Literal["PART", "MATERIAL", "SERVICE"] = "PART"
    labor_hours: Decimal = Field(default=Decimal("0"), ge=0, le=200)
    work_area: Literal["BODY", "MECHANICAL", "ALL"] | None = None


def quick_item_dict(item: QuickItem) -> dict:
    return {"id": str(item.id), "name": item.name, "kind": item.kind, "labor_hours": float(item.labor_hours),
            "work_area": item.work_area, "created_by": str(item.created_by) if item.created_by else None}


@router.get("/quick-items")
def list_quick_items(db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    """Items the workshop added itself; a worker only gets those of their area (or for both)."""
    area = staff.user_area(db, auth.user_id, auth.tenant_id)
    query = select(QuickItem).where(QuickItem.tenant_id == auth.tenant_id)
    if area:
        query = query.where((QuickItem.work_area == area) | QuickItem.work_area.is_(None))
    return [quick_item_dict(item) for item in db.scalars(query.order_by(QuickItem.name)).all()]


@router.post("/quick-items", status_code=status.HTTP_201_CREATED)
def create_quick_item(payload: QuickItemIn, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    """Save a new quick-add item for everybody in the workshop (same name + kind is reused)."""
    name = " ".join(payload.name.split())
    existing = db.scalar(select(QuickItem).where(
        QuickItem.tenant_id == auth.tenant_id, QuickItem.kind == payload.kind, func.lower(QuickItem.name) == name.lower(),
    ))
    if existing is not None:
        return quick_item_dict(existing)
    area = None if payload.work_area == "ALL" else payload.work_area or staff.user_area(db, auth.user_id, auth.tenant_id)
    item = QuickItem(tenant_id=auth.tenant_id, name=name, kind=payload.kind, labor_hours=payload.labor_hours, work_area=area, created_by=auth.user_id)
    db.add(item)
    db.flush()
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="quick_item", entity_id=item.id, action="created", new_value={"name": name, "kind": payload.kind})
    db.commit()
    db.refresh(item)
    return quick_item_dict(item)


@router.delete("/quick-items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_quick_item(item_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    """Remove an item: whoever added it, or the office."""
    item = db.scalar(select(QuickItem).where(QuickItem.id == item_id, QuickItem.tenant_id == auth.tenant_id))
    if item is None:
        raise HTTPException(status_code=404, detail="Elemento non trovato")
    if item.created_by != auth.user_id and "estimate.create" not in auth.permissions:
        raise HTTPException(status_code=403, detail="Solo chi l'ha aggiunto o l'ufficio può eliminarlo")
    db.delete(item)
    db.commit()


# ---------- quick diagnosis ----------

class DiagnosisLineIn(BaseModel):
    kind: Literal["PART", "MATERIAL", "SERVICE"] = "PART"
    description: str = Field(min_length=1, max_length=255)
    oem_code: str | None = Field(default=None, max_length=120)
    quantity: Decimal = Field(default=Decimal("1"), gt=0, le=9999)
    unit_price: Decimal | None = Field(default=None, ge=0)


class DiagnosisIn(BaseModel):
    license_plate: str = Field(min_length=2, max_length=20)
    # Make/model of a vehicle not registered yet (or missing on the registered one).
    make: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=120)
    work_type: Literal["BODY", "MECHANICAL"] | None = None
    mileage: int | None = Field(default=None, ge=0, le=5_000_000)
    fuel_level: int | None = Field(default=None, ge=0, le=100)
    complaint: str | None = Field(default=None, max_length=4000)
    findings: str | None = Field(default=None, max_length=8000)
    parts_request: str | None = Field(default=None, max_length=8000)
    urgency: Literal["LOW", "NORMAL", "HIGH"] = "NORMAL"
    labor_hours: Decimal = Field(default=Decimal("0"), ge=0, le=999)
    repair_case_id: UUID | None = None
    lines: list[DiagnosisLineIn] = Field(default_factory=list, max_length=60)


class DiagnosisConvert(BaseModel):
    customer_id: UUID | None = None


class DiagnosisReject(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


def is_manager(auth: AuthContext) -> bool:
    return "estimate.create" in auth.permissions


def find_vehicle(db: Session, tenant_id, plate: str) -> Vehicle | None:
    wanted = staff.normalize_plate(plate)
    for vehicle in db.scalars(select(Vehicle).where(Vehicle.tenant_id == tenant_id)).all():
        if staff.normalize_plate(vehicle.license_plate) == wanted:
            return vehicle
    return None


@router.get("/diagnoses/vehicle/{license_plate}")
def diagnosis_vehicle(license_plate: str, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    """What we already know about a plate typed in Diagnosi, so the worker does not type it again."""
    vehicle = find_vehicle(db, auth.tenant_id, license_plate)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Vehicle not found")
    customer = db.get(Customer, vehicle.customer_id) if vehicle.customer_id else None
    return {
        "id": str(vehicle.id), "license_plate": vehicle.license_plate, "make": vehicle.make, "model": vehicle.model,
        "year": vehicle.year, "color": vehicle.color_name, "category": vehicle.vehicle_category, "mileage": vehicle.mileage,
        "version": vehicle.version, "vin": vehicle.vin, "fuel_type": vehicle.fuel_type, "engine_size": vehicle.engine_size, "power_kw": vehicle.power_kw,
        "customer_name": customer_display_name(customer) if customer else None,
    }


@router.get("/diagnoses/plate-data/{license_plate}")
def diagnosis_plate_data(license_plate: str, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    """Plate not in our registry: make/model from the external provider, also for workers without vehicle.write.

    Same cache and monthly limit as /vehicles/plate-data, so a plate already searched costs nothing.
    """
    from app.api.v1.vehicles import lookup_plate_data

    return lookup_plate_data(license_plate, db, auth)


# Technical data the plate service gives and the vehicle record keeps.
PLATE_FIELDS = ("make", "model", "version", "year", "vin", "fuel_type", "engine_size", "power_kw")


@router.post("/diagnoses/vehicle/{license_plate}/plate-data")
def save_diagnosis_plate_data(license_plate: str, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    """«Registra dati»: saves what the plate service says on the vehicle, after the worker confirmed it.

    Wrong or missing make/model typed earlier are replaced, so the next lookup of this plate is right and free.
    A plate not registered yet becomes a vehicle without customer, like a diagnosis with make and model.
    """
    from app.api.v1.vehicles import lookup_plate_data

    found = lookup_plate_data(license_plate, db, auth)
    vehicle = find_vehicle(db, auth.tenant_id, license_plate)
    if vehicle is None:
        vehicle = Vehicle(tenant_id=auth.tenant_id, license_plate=found.license_plate)
        db.add(vehicle)
        db.flush()
    old = {field: getattr(vehicle, field) for field in PLATE_FIELDS}
    for field in PLATE_FIELDS:
        value = getattr(found, field)
        if value not in (None, ""):
            setattr(vehicle, field, value)
    new = {field: getattr(vehicle, field) for field in PLATE_FIELDS}
    if new != old:
        record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="vehicle", entity_id=vehicle.id,
                     action="plate_data_saved", old_value=old, new_value=new)
    db.commit()
    return {**found.model_dump(), "saved": True}


def open_case(db: Session, tenant_id, vehicle_id, work_type: str) -> RepairCase | None:
    return db.scalar(
        select(RepairCase).where(
            RepairCase.tenant_id == tenant_id, RepairCase.vehicle_id == vehicle_id, RepairCase.work_type == work_type,
            RepairCase.status.not_in([RepairCaseStatus.DELIVERED, RepairCaseStatus.INVOICED]),
        ).order_by(RepairCase.created_at.desc()).limit(1)
    )


def diagnosis_dict(db: Session, diagnosis: Diagnosis, names: dict | None = None) -> dict:
    lines = db.scalars(select(DiagnosisLine).where(DiagnosisLine.diagnosis_id == diagnosis.id, DiagnosisLine.tenant_id == diagnosis.tenant_id).order_by(DiagnosisLine.sort_order)).all()
    vehicle = db.get(Vehicle, diagnosis.vehicle_id) if diagnosis.vehicle_id else None
    customer = db.get(Customer, vehicle.customer_id) if vehicle and vehicle.customer_id else None
    if names is None:
        author = db.get(User, diagnosis.created_by)
        author_name = f"{author.first_name} {author.last_name}".strip() if author else ""
    else:
        author_name = names.get(diagnosis.created_by, "")
    case = db.get(RepairCase, diagnosis.repair_case_id) if diagnosis.repair_case_id else None
    estimate = db.get(Estimate, diagnosis.estimate_id) if diagnosis.estimate_id else None
    return {
        "id": str(diagnosis.id), "diagnosis_number": diagnosis.diagnosis_number, "status": diagnosis.status.value,
        "license_plate": diagnosis.license_plate, "work_type": diagnosis.work_type, "mileage": diagnosis.mileage,
        "complaint": diagnosis.complaint, "findings": diagnosis.findings, "parts_request": diagnosis.parts_request, "urgency": diagnosis.urgency,
        "labor_hours": str(diagnosis.labor_hours), "created_at": diagnosis.created_at, "created_by": str(diagnosis.created_by),
        "author_name": author_name, "review_note": diagnosis.review_note,
        "vehicle": None if vehicle is None else {
            "id": str(vehicle.id), "make": vehicle.make, "model": vehicle.model, "customer_id": str(vehicle.customer_id) if vehicle.customer_id else None,
        },
        "customer_name": customer_display_name(customer) if customer else None,
        "case_number": case.case_number if case else None, "repair_case_id": str(case.id) if case else None,
        "estimate_number": estimate.estimate_number if estimate else None, "estimate_id": str(estimate.id) if estimate else None,
        "estimate_status": estimate.status.value if estimate else None,
        "fuel_level": diagnosis.fuel_level,
        "photos": [{"id": str(photo.id), "category": photo.category.value} for photo in db.scalars(
            select(Media).where(Media.diagnosis_id == diagnosis.id, Media.tenant_id == diagnosis.tenant_id).order_by(Media.created_at)
        ).all()],
        "lines": [{
            "id": str(line.id), "kind": line.kind, "description": line.description, "oem_code": line.oem_code,
            "quantity": str(line.quantity), "unit_price": None if line.unit_price is None else str(line.unit_price),
        } for line in lines],
    }


def get_diagnosis(db: Session, auth: AuthContext, diagnosis_id: UUID) -> Diagnosis:
    diagnosis = db.scalar(select(Diagnosis).where(Diagnosis.id == diagnosis_id, Diagnosis.tenant_id == auth.tenant_id))
    if diagnosis is None or (not is_manager(auth) and diagnosis.created_by != auth.user_id):
        raise HTTPException(status_code=404, detail="Diagnosis not found")
    return diagnosis


def write_diagnosis(db: Session, auth: AuthContext, diagnosis: Diagnosis, payload: DiagnosisIn) -> None:
    area = staff.user_area(db, auth.user_id, auth.tenant_id)
    plate = staff.normalize_plate(payload.license_plate)
    if len(plate) < 2:
        raise HTTPException(status_code=422, detail="Targa non valida")
    vehicle = find_vehicle(db, auth.tenant_id, plate)
    make, model = (payload.make or "").strip() or None, (payload.model or "").strip() or None
    if vehicle is None and (make or model):
        # Registered right away (still without customer), so the case and the next visit see make and model.
        vehicle = Vehicle(tenant_id=auth.tenant_id, license_plate=plate, make=make, model=model, mileage=payload.mileage)
        db.add(vehicle)
        db.flush()
    elif vehicle is not None:
        vehicle.make = vehicle.make or make
        vehicle.model = vehicle.model or model
    work_type = area or payload.work_type or "MECHANICAL"
    case = None
    if payload.repair_case_id:
        case = db.scalar(select(RepairCase).where(RepairCase.id == payload.repair_case_id, RepairCase.tenant_id == auth.tenant_id))
        if case is None:
            raise HTTPException(status_code=404, detail="Repair case not found")
    elif vehicle is not None:
        case = open_case(db, auth.tenant_id, vehicle.id, work_type)
    diagnosis.license_plate = plate
    diagnosis.vehicle_id = vehicle.id if vehicle else (case.vehicle_id if case else None)
    diagnosis.repair_case_id = case.id if case else None
    diagnosis.work_type = work_type
    diagnosis.mileage = payload.mileage
    diagnosis.fuel_level = payload.fuel_level
    if case is not None:
        # The check-in data also goes on the repair case (fuel, km), photos follow the case.
        if payload.fuel_level is not None:
            case.fuel_level_percent = payload.fuel_level
        if payload.mileage and not case.mileage:
            case.mileage = payload.mileage
        if diagnosis.id:
            attach_photos_to_case(db, diagnosis, case.id)
    diagnosis.complaint = (payload.complaint or "").strip() or None
    diagnosis.findings = (payload.findings or "").strip() or None
    diagnosis.parts_request = (payload.parts_request or "").strip() or None
    diagnosis.urgency = payload.urgency
    diagnosis.labor_hours = payload.labor_hours
    for old in db.scalars(select(DiagnosisLine).where(DiagnosisLine.diagnosis_id == diagnosis.id)).all() if diagnosis.id else []:
        db.delete(old)
    db.flush()
    for index, line in enumerate(payload.lines):
        db.add(DiagnosisLine(
            tenant_id=auth.tenant_id, diagnosis_id=diagnosis.id, kind=line.kind, description=line.description.strip(),
            oem_code=(line.oem_code or "").strip() or None, quantity=line.quantity, unit_price=line.unit_price, sort_order=index,
        ))


@router.post("/diagnoses", status_code=status.HTTP_201_CREATED)
def create_diagnosis(payload: DiagnosisIn, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    number = next_number(db, Diagnosis.diagnosis_number, Diagnosis.tenant_id, auth.tenant_id, "NC-DIA-", width=5)
    diagnosis = Diagnosis(tenant_id=auth.tenant_id, diagnosis_number=number, created_by=auth.user_id, license_plate="", work_type="MECHANICAL")
    db.add(diagnosis)
    db.flush()
    write_diagnosis(db, auth, diagnosis, payload)
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="diagnosis", entity_id=diagnosis.id,
                 action="created", new_value={"number": diagnosis.diagnosis_number, "plate": diagnosis.license_plate})
    db.commit()
    return diagnosis_dict(db, diagnosis)


@router.get("/diagnoses")
def list_diagnoses(
    status_filter: Literal["SENT", "CONVERTED", "REJECTED"] | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=300),
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_permission("work_order.read")),
):
    """The office sees every diagnosis; a worker only their own."""
    query = select(Diagnosis).where(Diagnosis.tenant_id == auth.tenant_id)
    if not is_manager(auth):
        query = query.where(Diagnosis.created_by == auth.user_id)
    if status_filter:
        query = query.where(Diagnosis.status == DiagnosisStatus(status_filter))
    items = db.scalars(query.order_by(Diagnosis.created_at.desc()).limit(limit)).all()
    names = {user.id: f"{user.first_name} {user.last_name}".strip() for user in db.scalars(
        select(User).where(User.id.in_({item.created_by for item in items}))
    ).all()} if items else {}
    return [diagnosis_dict(db, item, names) for item in items]


@router.get("/diagnoses/{diagnosis_id}")
def read_diagnosis(diagnosis_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    return diagnosis_dict(db, get_diagnosis(db, auth, diagnosis_id))


def drop_unused_vehicle(db: Session, tenant_id, vehicle_id, diagnosis: Diagnosis) -> None:
    """A wrong plate typed in a diagnosis leaves a vehicle without customer behind: remove it once nothing uses it."""
    if vehicle_id is None or vehicle_id == diagnosis.vehicle_id:
        return
    vehicle = db.get(Vehicle, vehicle_id)
    if vehicle is None or vehicle.tenant_id != tenant_id or vehicle.customer_id is not None:
        return
    used = (
        db.scalar(select(RepairCase.id).where(RepairCase.vehicle_id == vehicle_id).limit(1)),
        db.scalar(select(Diagnosis.id).where(Diagnosis.vehicle_id == vehicle_id, Diagnosis.id != diagnosis.id).limit(1)),
    )
    if any(used):
        return
    try:
        with db.begin_nested():
            db.delete(vehicle)
            db.flush()
    except Exception:
        return


@router.put("/diagnoses/{diagnosis_id}")
def update_diagnosis(diagnosis_id: UUID, payload: DiagnosisIn, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    diagnosis = get_diagnosis(db, auth, diagnosis_id)
    if diagnosis.status == DiagnosisStatus.CONVERTED:
        raise HTTPException(status_code=409, detail="La diagnosi è già stata lavorata dall'ufficio")
    old_vehicle_id = diagnosis.vehicle_id
    write_diagnosis(db, auth, diagnosis, payload)
    if diagnosis.status == DiagnosisStatus.REJECTED:
        # Corrected and sent again: the office sees it as waiting.
        diagnosis.status = DiagnosisStatus.SENT
        diagnosis.review_note = None
        diagnosis.reviewed_by = diagnosis.reviewed_at = None
    drop_unused_vehicle(db, auth.tenant_id, old_vehicle_id, diagnosis)
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="diagnosis", entity_id=diagnosis.id,
                 action="updated", new_value={"number": diagnosis.diagnosis_number, "plate": diagnosis.license_plate})
    db.commit()
    return diagnosis_dict(db, diagnosis)


@router.delete("/diagnoses/{diagnosis_id}", status_code=204)
def delete_diagnosis(diagnosis_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    """Remove a diagnosis that never became an estimate (still waiting or rejected)."""
    diagnosis = get_diagnosis(db, auth, diagnosis_id)
    if diagnosis.estimate_id is not None:
        raise HTTPException(status_code=409, detail="Da questa diagnosi è già stato fatto un preventivo")
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="diagnosis", entity_id=diagnosis.id,
                 action="deleted", old_value={"number": diagnosis.diagnosis_number, "plate": diagnosis.license_plate})
    db.delete(diagnosis)
    db.commit()
    return None


def labor_rate(db: Session, tenant_id, work_type: str) -> Decimal:
    wanted = LaborType.BODY if work_type == "BODY" else LaborType.MECHANICAL
    rate = db.scalar(select(LaborRate).where(LaborRate.tenant_id == tenant_id, LaborRate.labor_type == wanted))
    return rate.hourly_rate if rate else Decimal("0")


@router.post("/diagnoses/{diagnosis_id}/estimate")
def diagnosis_to_estimate(
    diagnosis_id: UUID,
    payload: DiagnosisConvert,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_permission("estimate.create")),
):
    """The office turns a diagnosis into a draft estimate (vehicle and case are found or created)."""
    diagnosis = get_diagnosis(db, auth, diagnosis_id)
    if diagnosis.status != DiagnosisStatus.SENT:
        raise HTTPException(status_code=409, detail="Diagnosi già lavorata")
    customer = None
    if payload.customer_id:
        customer = db.scalar(select(Customer).where(Customer.id == payload.customer_id, Customer.tenant_id == auth.tenant_id))
        if customer is None:
            raise HTTPException(status_code=404, detail="Customer not found")
    vehicle = db.get(Vehicle, diagnosis.vehicle_id) if diagnosis.vehicle_id else find_vehicle(db, auth.tenant_id, diagnosis.license_plate)
    if vehicle is None:
        if customer is None:
            raise HTTPException(status_code=409, detail={"message": "Veicolo nuovo: scegli il cliente", "needs_customer": True})
        vehicle = Vehicle(tenant_id=auth.tenant_id, customer_id=customer.id, license_plate=diagnosis.license_plate, mileage=diagnosis.mileage)
        db.add(vehicle)
        db.flush()
    elif vehicle.customer_id is None:
        if customer is None:
            raise HTTPException(status_code=409, detail={"message": "Il veicolo non ha un cliente: sceglilo", "needs_customer": True})
        vehicle.customer_id = customer.id
    if diagnosis.mileage and (vehicle.mileage is None or diagnosis.mileage > vehicle.mileage):
        vehicle.mileage = diagnosis.mileage
    case = db.get(RepairCase, diagnosis.repair_case_id) if diagnosis.repair_case_id else open_case(db, auth.tenant_id, vehicle.id, diagnosis.work_type)
    if case is None:
        case = RepairCase(
            tenant_id=auth.tenant_id, case_number=next_case_number(db, auth.tenant_id), opened_at=datetime.now(timezone.utc),
            customer_id=vehicle.customer_id, vehicle_id=vehicle.id, work_type=diagnosis.work_type, mileage=diagnosis.mileage,
            fuel_level_percent=diagnosis.fuel_level, customer_notes=diagnosis.complaint,
        )
        db.add(case)
        db.flush()
    diagnosis.repair_case_id = case.id
    attach_photos_to_case(db, diagnosis, case.id)

    estimate = Estimate(
        tenant_id=auth.tenant_id, repair_case_id=case.id,
        estimate_number=next_number(db, Estimate.estimate_number, Estimate.tenant_id, auth.tenant_id, "NC-P-"),
        notes="\n".join(part for part in (
            f"Da diagnosi {diagnosis.diagnosis_number}", diagnosis.complaint and f"Richiesta: {diagnosis.complaint}",
            diagnosis.findings and f"Diagnosi: {diagnosis.findings}",
            diagnosis.parts_request and f"Richiesta ricambi: {diagnosis.parts_request}",
        ) if part),
    )
    apply_terms(estimate, find_active_contract(db, auth.tenant_id, case.customer_id))
    db.add(estimate)
    db.flush()
    terms = terms_of(estimate)
    lines: list[EstimateLineCreate] = []
    if diagnosis.labor_hours and diagnosis.labor_hours > 0:
        lines.append(EstimateLineCreate(
            category=EstimateLineCategory.BODY_LABOR if diagnosis.work_type == "BODY" else EstimateLineCategory.MECHANICAL_LABOR,
            description=f"Manodopera ({diagnosis.diagnosis_number})", labor_hours=diagnosis.labor_hours,
            labor_rate=labor_rate(db, auth.tenant_id, diagnosis.work_type),
        ))
    category = {"PART": EstimateLineCategory.PART, "MATERIAL": EstimateLineCategory.MATERIAL, "SERVICE": EstimateLineCategory.EXTERNAL_SERVICE}
    for line in db.scalars(select(DiagnosisLine).where(DiagnosisLine.diagnosis_id == diagnosis.id).order_by(DiagnosisLine.sort_order)).all():
        lines.append(EstimateLineCreate(
            category=category.get(line.kind, EstimateLineCategory.OTHER), description=line.description, part=line.description if line.kind == "PART" else None,
            oem_code=line.oem_code, quantity=line.quantity, unit_price=line.unit_price or Decimal("0"),
        ))
    for position, line in enumerate(lines, start=1):
        subtotal, vat, total = calculate_line(line, terms)
        db.add(EstimateLine(tenant_id=auth.tenant_id, estimate_id=estimate.id, line_subtotal=subtotal, line_vat=vat, line_total=total, position=position, **line.model_dump()))
    db.flush()
    recalculate(db, estimate)
    diagnosis.status = DiagnosisStatus.CONVERTED
    diagnosis.vehicle_id, diagnosis.repair_case_id, diagnosis.estimate_id = vehicle.id, case.id, estimate.id
    diagnosis.reviewed_by, diagnosis.reviewed_at = auth.user_id, datetime.now(timezone.utc)
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="diagnosis", entity_id=diagnosis.id,
                 action="converted", new_value={"estimate": estimate.estimate_number, "case": case.case_number})
    db.commit()
    return {"estimate_id": str(estimate.id), "estimate_number": estimate.estimate_number, "repair_case_id": str(case.id), "case_number": case.case_number}


# ---------- check-in photos of a diagnosis ----------

MAX_DIAGNOSIS_PHOTOS = 20


def attach_photos_to_case(db: Session, diagnosis: Diagnosis, case_id: UUID) -> None:
    """Photos taken before the vehicle had a case join it, so the office sees them in the case."""
    for photo in db.scalars(select(Media).where(Media.diagnosis_id == diagnosis.id, Media.repair_case_id.is_(None))).all():
        photo.repair_case_id = case_id


def editable_diagnosis(db: Session, auth: AuthContext, diagnosis_id: UUID) -> Diagnosis:
    diagnosis = get_diagnosis(db, auth, diagnosis_id)
    if diagnosis.status != DiagnosisStatus.SENT and not is_manager(auth):
        raise HTTPException(status_code=409, detail="La diagnosi è già stata lavorata dall'ufficio")
    return diagnosis


@router.post("/diagnoses/{diagnosis_id}/photos", status_code=status.HTTP_201_CREATED)
async def add_diagnosis_photo(
    diagnosis_id: UUID,
    request: Request,
    category: MediaCategory = Query(MediaCategory.OTHER),
    filename: str | None = Query(None, max_length=255),
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_permission("work_order.read")),
):
    """Photo of how the vehicle arrived (raw image body), compressed and kept with the diagnosis."""
    diagnosis = editable_diagnosis(db, auth, diagnosis_id)
    count = db.scalar(select(func.count(Media.id)).where(Media.diagnosis_id == diagnosis.id)) or 0
    if count >= MAX_DIAGNOSIS_PHOTOS:
        raise HTTPException(status_code=409, detail=f"Massimo {MAX_DIAGNOSIS_PHOTOS} foto per diagnosi")
    if int(request.headers.get("content-length") or 0) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Foto troppo grande (max 15 MB).")
    try:
        content, width, height = prepare_photo(await read_body(request, MAX_UPLOAD_BYTES, "Foto troppo grande (max 15 MB)."))
    except PhotoError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    photo = Media(
        tenant_id=auth.tenant_id, repair_case_id=diagnosis.repair_case_id, diagnosis_id=diagnosis.id, uploaded_by=auth.user_id,
        media_type=MediaType.PHOTO, category=category,
        storage_key=f"{DB_STORAGE_PREFIX}{auth.tenant_id}/diagnosis/{diagnosis.id}/{uuid4().hex}.webp",
        original_filename=filename, mime_type="image/webp", size_bytes=len(content), width=width, height=height, content=content,
    )
    db.add(photo)
    db.commit()
    return {"id": str(photo.id), "category": photo.category.value}


def diagnosis_photo(db: Session, auth: AuthContext, diagnosis: Diagnosis, photo_id: UUID) -> Media:
    photo = db.scalar(select(Media).where(Media.id == photo_id, Media.diagnosis_id == diagnosis.id, Media.tenant_id == auth.tenant_id))
    if photo is None:
        raise HTTPException(status_code=404, detail="Foto non trovata")
    return photo


@router.get("/diagnoses/{diagnosis_id}/photos/{photo_id}")
def read_diagnosis_photo(diagnosis_id: UUID, photo_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    photo = diagnosis_photo(db, auth, get_diagnosis(db, auth, diagnosis_id), photo_id)
    if not photo.content:
        raise HTTPException(status_code=404, detail="Foto non disponibile")
    return Response(content=photo.content, media_type=photo.mime_type or "image/webp", headers={"Cache-Control": "private, max-age=86400"})


@router.delete("/diagnoses/{diagnosis_id}/photos/{photo_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_diagnosis_photo(diagnosis_id: UUID, photo_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    diagnosis = editable_diagnosis(db, auth, diagnosis_id)
    db.delete(diagnosis_photo(db, auth, diagnosis, photo_id))
    db.commit()


@router.post("/diagnoses/{diagnosis_id}/reject")
def reject_diagnosis(diagnosis_id: UUID, payload: DiagnosisReject, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    """The office, or the mechanic who wrote it, closes a diagnosis that won't become an estimate."""
    diagnosis = get_diagnosis(db, auth, diagnosis_id)
    if diagnosis.status != DiagnosisStatus.SENT:
        raise HTTPException(status_code=409, detail="Diagnosi già lavorata")
    diagnosis.status = DiagnosisStatus.REJECTED
    diagnosis.review_note = (payload.note or "").strip() or None
    diagnosis.reviewed_by, diagnosis.reviewed_at = auth.user_id, datetime.now(timezone.utc)
    db.commit()
    return diagnosis_dict(db, diagnosis)


# ---------- my work: vehicles waiting in my area, tasks as buttons ----------

def vehicle_details(db: Session, vehicle: Vehicle, case: RepairCase) -> dict:
    """Everything the worker needs to know about the car on the lift."""
    return {
        "make": vehicle.make, "model": vehicle.model, "version": vehicle.version, "year": vehicle.year,
        "color": vehicle.color_name, "paint_code": vehicle.paint_code, "vin": vehicle.vin, "fuel_type": vehicle.fuel_type,
        "engine_size": vehicle.engine_size, "power_kw": vehicle.power_kw, "category": vehicle.vehicle_category,
        "mileage": case.mileage or vehicle.mileage, "fuel_level": case.fuel_level_percent, "fleet_number": vehicle.fleet_number,
        "plate_spots": plate_spots_for(db, case.tenant_id, vehicle.make, vehicle.model),
    }


def task_dict(task: WorkOrderTask, names: dict) -> dict:
    return {
        "id": str(task.id), "task_type": task.task_type, "description": task.description, "status": task.status.value,
        "completed_by": names.get(task.completed_by) if task.completed_by else None, "completed_at": task.completed_at,
        "note": task.note, "estimate_line_id": str(task.estimate_line_id) if task.estimate_line_id else None,
    }


@router.get("/my-work")
def my_work(db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.read"))):
    """Open work orders of my area (with their tasks) and vehicles waiting for a diagnosis."""
    area = staff.user_area(db, auth.user_id, auth.tenant_id)
    query = (
        select(WorkOrder, RepairCase, Vehicle, Customer)
        .join(RepairCase, RepairCase.id == WorkOrder.repair_case_id)
        .join(Vehicle, Vehicle.id == RepairCase.vehicle_id)
        .join(Customer, Customer.id == RepairCase.customer_id)
        .where(WorkOrder.tenant_id == auth.tenant_id, WorkOrder.status.not_in(CLOSED_ORDERS))
    )
    if area:
        query = query.where(RepairCase.work_type == area)
    rows = db.execute(query.order_by(WorkOrder.created_at)).all()
    orders = [order for order, *_ in rows]
    # Older orders get one button per part/job of their estimate.
    if any([ensure_item_tasks(db, order) for order in orders]):
        db.commit()
    tasks_by_order: dict = {}
    if orders:
        for task in db.scalars(select(WorkOrderTask).where(
            WorkOrderTask.tenant_id == auth.tenant_id, WorkOrderTask.work_order_id.in_([order.id for order in orders]),
        ).order_by(WorkOrderTask.sort_order, WorkOrderTask.created_at)).all():
            if staff.task_in_area(task.task_type, area):
                tasks_by_order.setdefault(task.work_order_id, []).append(task)
    who = {task.completed_by for items in tasks_by_order.values() for task in items if task.completed_by}
    who |= {case.mechanic_id for _, case, _, _ in rows if case.mechanic_id}
    names = {user.id: f"{user.first_name} {user.last_name}".strip() for user in db.scalars(select(User).where(User.id.in_(who))).all()} if who else {}
    jobs = []
    for order, case, vehicle, customer in rows:
        tasks = tasks_by_order.get(order.id, [])
        jobs.append({
            "work_order_id": str(order.id), "work_order_number": order.work_order_number, "status": order.status.value,
            "priority": order.priority, "case_number": case.case_number, "repair_case_id": str(case.id), "work_type": case.work_type,
            "plate": vehicle.license_plate, "vehicle": " ".join(filter(None, [vehicle.make, vehicle.model])) or None,
            "color": vehicle.color_name, "customer_name": customer_display_name(customer), "request": case.customer_notes,
            "details": vehicle_details(db, vehicle, case), "internal_notes": case.internal_notes,
            "tasks": [task_dict(task, names) for task in tasks],
            # Who said «Realizza lavoro» on this case (stays to the end of the job).
            "mechanic_id": str(case.mechanic_id) if case.mechanic_id else None,
            "mechanic_name": names.get(case.mechanic_id) if case.mechanic_id else None,
            "mine": case.mechanic_id == auth.user_id,
            "done": (done := sum(1 for task in tasks if task.status == WorkTaskStatus.DONE)), "total": len(tasks),
            # Approved by the customer and nobody has started yet.
            "is_new": done == 0 and order.status == WorkOrderStatus.APPROVED, "approved_at": order.created_at,
        })
    waiting_query = (
        select(RepairCase, Vehicle)
        .join(Vehicle, Vehicle.id == RepairCase.vehicle_id)
        .where(RepairCase.tenant_id == auth.tenant_id, RepairCase.status.in_(WAITING_CASES))
    )
    if area:
        waiting_query = waiting_query.where(RepairCase.work_type == area)
    with_order = set(db.scalars(select(WorkOrder.repair_case_id).where(WorkOrder.tenant_id == auth.tenant_id)).all())
    cases = [(case, vehicle) for case, vehicle in db.execute(waiting_query.order_by(RepairCase.created_at)).all() if case.id not in with_order]
    latest: dict = {}
    if cases:
        for estimate in db.scalars(select(Estimate).where(
            Estimate.tenant_id == auth.tenant_id, Estimate.repair_case_id.in_([case.id for case, _ in cases]),
        ).order_by(Estimate.created_at)).all():
            latest[estimate.repair_case_id] = estimate
    waiting, pending = [], []
    for case, vehicle in cases:
        item = {
            "repair_case_id": str(case.id), "case_number": case.case_number, "plate": vehicle.license_plate,
            "vehicle": " ".join(filter(None, [vehicle.make, vehicle.model])) or None, "request": case.customer_notes,
            "work_type": case.work_type, "mileage": case.mileage,
        }
        estimate = latest.get(case.id)
        if estimate is None:
            waiting.append(item)  # needs a diagnosis
        elif estimate.status in ESTIMATE_STAGE:
            pending.append(item | {"stage": ESTIMATE_STAGE[estimate.status], "estimate_number": estimate.estimate_number})
    jobs.sort(key=lambda job: (not job["is_new"],))
    return {"work_area": area, "jobs": jobs, "waiting": waiting, "pending": pending, "new_jobs": sum(1 for job in jobs if job["is_new"])}


class TaskToggle(BaseModel):
    done: bool


class TaskNote(BaseModel):
    note: str = Field(default="", max_length=1000)


@router.get("/my-work/delivered")
def delivered_work(
    q: str = "",
    limit: int = Query(100, ge=1, le=300),
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_permission("work_order.read")),
):
    """Vehicles already handed back to the customer (newest first), with who did the job and the invoice."""
    from sqlalchemy import or_
    from app.api.v1.cases import user_names
    from app.models.billing import Invoice, InvoiceStatus

    area = staff.user_area(db, auth.user_id, auth.tenant_id)
    when = func.coalesce(RepairCase.delivered_at, RepairCase.updated_at)
    query = (
        select(RepairCase, Vehicle, Customer)
        .join(Vehicle, Vehicle.id == RepairCase.vehicle_id)
        .join(Customer, Customer.id == RepairCase.customer_id)
        .where(RepairCase.tenant_id == auth.tenant_id,
               or_(RepairCase.delivered_at.is_not(None), RepairCase.status.in_([RepairCaseStatus.DELIVERED, RepairCaseStatus.INVOICED])))
    )
    if area:
        query = query.where(RepairCase.work_type == area)
    term = q.strip()
    if term:
        query = query.where(or_(
            RepairCase.case_number.icontains(term, autoescape=True), Vehicle.license_plate.icontains(term, autoescape=True),
            Vehicle.fleet_number.icontains(term, autoescape=True), Customer.company_name.icontains(term, autoescape=True),
            Customer.first_name.icontains(term, autoescape=True), Customer.last_name.icontains(term, autoescape=True),
        ))
    rows = db.execute(query.order_by(when.desc(), RepairCase.id.desc()).limit(limit)).all()
    case_ids = [case.id for case, _, _ in rows]
    invoices: dict = {}
    # Workers see that the job was invoiced; number and amount only with the invoice permission.
    can_bill = "invoice.read" in auth.permissions
    if case_ids:
        for invoice in db.scalars(select(Invoice).where(
            Invoice.tenant_id == auth.tenant_id, Invoice.repair_case_id.in_(case_ids), Invoice.status != InvoiceStatus.CANCELLED,
        ).order_by(Invoice.created_at)).all():
            invoices.setdefault(invoice.repair_case_id, []).append(
                {"id": str(invoice.id), "invoice_number": invoice.invoice_number, "status": invoice.status.value,
                 "issue_date": invoice.issue_date, "total": str(invoice.total)} if can_bill else {"status": invoice.status.value}
            )
    names = user_names(db, [value for case, _, _ in rows for value in (case.mechanic_id, case.delivered_by)])
    return [{
        "repair_case_id": str(case.id), "case_number": case.case_number, "status": case.status.value,
        "work_type": case.work_type or "BODY", "plate": vehicle.license_plate, "vehicle_id": str(vehicle.id),
        "vehicle": " ".join(filter(None, [vehicle.make, vehicle.model])) or None, "fleet_number": vehicle.fleet_number,
        "customer_name": customer_display_name(customer), "mileage": case.mileage,
        "delivered_at": case.delivered_at, "delivered_by": names.get(case.delivered_by),
        "mechanic_name": names.get(case.mechanic_id), "invoices": invoices.get(case.id, []),
    } for case, vehicle, customer in rows]


def my_task(db: Session, auth: AuthContext, task_id: UUID) -> WorkOrderTask:
    """A task of this workshop that belongs to the worker's area (403 otherwise)."""
    task = db.scalar(select(WorkOrderTask).where(WorkOrderTask.id == task_id, WorkOrderTask.tenant_id == auth.tenant_id))
    if task is None:
        raise HTTPException(status_code=404, detail="Work task not found")
    area = staff.user_area(db, auth.user_id, auth.tenant_id)
    case = db.scalar(select(RepairCase).join(WorkOrder, WorkOrder.repair_case_id == RepairCase.id).where(WorkOrder.id == task.work_order_id))
    if area and (not staff.task_in_area(task.task_type, area) or (case and case.work_type != area)):
        raise HTTPException(status_code=403, detail="Questo lavoro non è della tua area")
    return task


@router.put("/my-work/tasks/{task_id}/note")
def save_task_note(task_id: UUID, payload: TaskNote, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.update_status"))):
    """Short comment on one job (what was found, what is missing…); empty text removes it."""
    task = my_task(db, auth, task_id)
    old = task.note
    task.note = payload.note.strip() or None
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="work_task", entity_id=task.id,
                 action="note_changed", field_name="note", old_value=old, new_value=task.note)
    db.commit()
    names = {task.completed_by: name} if task.completed_by and (name := user_name(db, task.completed_by)) else {}
    return task_dict(task, names)


def user_name(db: Session, user_id) -> str:
    user = db.get(User, user_id)
    return f"{user.first_name} {user.last_name}".strip() if user else ""


@router.get("/my-work/cases/{case_id}/renders/{view}")
def my_work_render(case_id: UUID, view: str = Path(pattern=VIEW_PATTERN), db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("case.read"))):
    """Studio picture of the vehicle the worker is repairing (no vehicle.read needed)."""
    case = db.scalar(select(RepairCase).where(RepairCase.id == case_id, RepairCase.tenant_id == auth.tenant_id))
    if case is None:
        raise HTTPException(status_code=404, detail="Repair case not found")
    return case_render(db, case, view)


@router.post("/my-work/cases/{case_id}/take")
def take_case(case_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.update_status"))):
    """«Realizza lavoro»: the worker, sure the job is theirs, puts their name on the case until the end."""
    case = db.scalar(select(RepairCase).where(RepairCase.id == case_id, RepairCase.tenant_id == auth.tenant_id))
    if case is None:
        raise HTTPException(status_code=404, detail="Repair case not found")
    area = staff.user_area(db, auth.user_id, auth.tenant_id)
    if area and case.work_type != area:
        raise HTTPException(status_code=403, detail="Questo lavoro non è della tua area")
    if case.mechanic_id is not None and case.mechanic_id != auth.user_id:
        raise HTTPException(status_code=409, detail=f"Questo lavoro lo fa già {user_name(db, case.mechanic_id) or 'un altro collega'}")
    if not staff.claim_case(db, case, auth.user_id) and case.mechanic_id != auth.user_id:
        raise HTTPException(status_code=403, detail="Solo il personale dell'officina può prendere un lavoro")
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="repair_case", entity_id=case.id,
                 action="mechanic_taken", field_name="mechanic_id", new_value=str(auth.user_id))
    db.commit()
    return {"repair_case_id": str(case.id), "mechanic_id": str(case.mechanic_id), "mechanic_name": user_name(db, case.mechanic_id),
            "mechanic_assigned_at": case.mechanic_assigned_at.isoformat() if case.mechanic_assigned_at else None}


@router.post("/my-work/orders/{order_id}/finish")
def finish_my_work(order_id: UUID, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.update_status"))):
    """The assigned worker completes the job; delivery remains an office action."""
    order = db.scalar(select(WorkOrder).where(WorkOrder.id == order_id, WorkOrder.tenant_id == auth.tenant_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=404, detail="Work order not found")
    case = db.scalar(select(RepairCase).where(RepairCase.id == order.repair_case_id, RepairCase.tenant_id == auth.tenant_id))
    if case is None:
        raise HTTPException(status_code=404, detail="Repair case not found")
    area = staff.user_area(db, auth.user_id, auth.tenant_id)
    if area and case.work_type != area:
        raise HTTPException(status_code=403, detail="Questo lavoro non è della tua area")
    if not is_manager(auth) and case.mechanic_id != auth.user_id:
        raise HTTPException(status_code=403, detail="Solo il responsabile assegnato può finalizzare il lavoro")
    if order.status in (WorkOrderStatus.DELIVERED, WorkOrderStatus.INVOICED):
        raise HTTPException(status_code=409, detail="Lavoro già chiuso")
    if order.status == WorkOrderStatus.READY:
        return {"status": "READY"}
    if order.status not in (WorkOrderStatus.APPROVED, WorkOrderStatus.WAITING_PARTS, WorkOrderStatus.IN_REPAIR, WorkOrderStatus.PAINTING, WorkOrderStatus.ASSEMBLY, WorkOrderStatus.QUALITY_CONTROL):
        raise HTTPException(status_code=409, detail="Il lavoro non è ancora approvato")
    ensure_item_tasks(db, order)
    db.flush()
    tasks = db.scalars(select(WorkOrderTask).where(WorkOrderTask.work_order_id == order.id, WorkOrderTask.tenant_id == auth.tenant_id)).all()
    missing = [task.description for task in tasks if task.status != WorkTaskStatus.DONE]
    if not tasks or missing:
        raise HTTPException(status_code=409, detail={"message": "Completa tutti i lavori prima di finalizzare", "missing_steps": missing})
    if db.scalar(select(Diagnosis.id).where(Diagnosis.tenant_id == auth.tenant_id, Diagnosis.repair_case_id == case.id, Diagnosis.status == DiagnosisStatus.SENT).limit(1)):
        raise HTTPException(status_code=409, detail="C'è una diagnosi aggiuntiva in attesa dell'ufficio")
    old = order.status.value
    order.status = WorkOrderStatus.READY
    case.status = RepairCaseStatus.READY
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="work_order", entity_id=order.id,
                 action="work_finished", field_name="status", old_value=old, new_value="READY")
    db.commit()
    return {"status": "READY"}


@router.post("/my-work/tasks/{task_id}")
def toggle_task(task_id: UUID, payload: TaskToggle, db: Session = Depends(get_db), auth: AuthContext = Depends(require_permission("work_order.update_status"))):
    """Tick a task as done (or untick it if pressed by mistake)."""
    task = my_task(db, auth, task_id)
    order = db.scalar(select(WorkOrder).where(WorkOrder.id == task.work_order_id, WorkOrder.tenant_id == auth.tenant_id).with_for_update())
    if order and order.status in (WorkOrderStatus.READY, WorkOrderStatus.DELIVERED, WorkOrderStatus.INVOICED):
        raise HTTPException(status_code=409, detail="Lavoro finalizzato: contatta l'ufficio per riaprirlo")
    old = task.status.value
    if payload.done:
        case = db.scalar(select(RepairCase).join(WorkOrder, WorkOrder.repair_case_id == RepairCase.id).where(WorkOrder.id == task.work_order_id))
        # A worker first says «Realizza lavoro», so the case records who does the job.
        if case is not None and case.mechanic_id is None and not is_manager(auth):
            raise HTTPException(status_code=409, detail="Prima tocca «Realizza lavoro»: così la pratica registra chi fa il lavoro")
        task.status, task.completed_by, task.completed_at = WorkTaskStatus.DONE, auth.user_id, datetime.now(timezone.utc)
    else:
        task.status, task.completed_by, task.completed_at = WorkTaskStatus.PENDING, None, None
    record_audit(db, tenant_id=auth.tenant_id, user_id=auth.user_id, entity_type="work_task", entity_id=task.id,
                 action="status_changed", field_name="status", old_value=old, new_value=task.status.value)
    db.commit()
    user = db.get(User, auth.user_id)
    return task_dict(task, {auth.user_id: f"{user.first_name} {user.last_name}".strip()} if user else {})
