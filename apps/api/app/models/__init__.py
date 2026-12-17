from app.models.datev import DatevLink
from app.models.approval import EstimateApproval
from app.models.billing import Invoice, InvoiceLine
from app.models.costs import WorkshopExpense
from app.models.inventory import InventoryItem, InventoryMovement
from app.models.contracts import ServiceContract, ServiceContractDocument
from app.models.lookup import VehicleLookup
from app.models.technical import TechnicalSheet
from app.models.renders import DamageMarker, PlateSpot, VehicleRender
from app.models.damage import Damage, VehicleArea
from app.models.estimating import Estimate, EstimateLine, LaborRate
from app.models.garage import Customer, RepairCase, Vehicle
from app.models.identity import AccessLog, AuditLog, Permission, Role, RolePermission, Tenant, TenantSettings, User, UserRole, UserTenant
from app.models.media import Media
from app.models.integrations import ApiKey, ExternalCredential, VehicleTelemetry
from app.models.portal import PortalAccount, PortalServiceRequest
from app.models.tracking import CaseMessage, CaseTrackingLink
from app.models.workshop import WorkOrder, WorkOrderTask
from app.models.staff import Diagnosis, DiagnosisLine, QuickItem, StaffDocument, UserProfile

__all__ = [
    "AccessLog", "AuditLog", "Permission", "Role", "RolePermission", "Tenant", "TenantSettings",
    "User", "UserRole", "UserTenant", "Customer", "Vehicle", "RepairCase", "Media",
    "VehicleArea", "Damage", "LaborRate", "Estimate", "EstimateLine", "EstimateApproval",
    "WorkOrder", "WorkOrderTask", "Invoice", "InvoiceLine", "ServiceContract", "ServiceContractDocument", "VehicleLookup", "TechnicalSheet", "VehicleRender", "DamageMarker",
    "CaseTrackingLink", "CaseMessage", "PortalAccount", "PortalServiceRequest", "PlateSpot", "ApiKey", "ExternalCredential", "VehicleTelemetry",
    "Diagnosis", "DiagnosisLine", "QuickItem", "StaffDocument", "UserProfile", "WorkshopExpense", "InventoryItem", "InventoryMovement",
]
