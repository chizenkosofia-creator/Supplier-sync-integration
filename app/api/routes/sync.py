from fastapi import APIRouter, Depends, Query

from app.api.deps import get_sync_service
from app.schemas.sync import (
    AccountImportResult,
    AccountOut,
    ContactPage,
    ImportContactsRequest,
    ImportContactsResult,
    SupplierOut,
)
from app.services.sync_service import SyncService

router = APIRouter(tags=["import"])


@router.get("/xero/contacts", response_model=ContactPage, summary="One page of active contacts")
def list_contacts(
    page: int = Query(1, ge=1), service: SyncService = Depends(get_sync_service)
) -> ContactPage:
    return service.list_contacts(page)


@router.post("/suppliers/import", response_model=ImportContactsResult)
def import_suppliers(
    body: ImportContactsRequest, service: SyncService = Depends(get_sync_service)
) -> ImportContactsResult:
    return service.import_contacts([str(i) for i in body.contact_ids])


@router.post("/suppliers/refresh", response_model=ImportContactsResult)
def refresh_suppliers(service: SyncService = Depends(get_sync_service)) -> ImportContactsResult:
    return service.refresh_suppliers()


@router.get("/suppliers", response_model=list[SupplierOut])
def list_suppliers(service: SyncService = Depends(get_sync_service)) -> list[SupplierOut]:
    return service.list_suppliers()


@router.post("/accounts/import", response_model=AccountImportResult)
def import_accounts(service: SyncService = Depends(get_sync_service)) -> AccountImportResult:
    return service.import_accounts()


@router.get("/accounts", response_model=list[AccountOut], summary="Options of custom field 12")
def list_accounts(service: SyncService = Depends(get_sync_service)) -> list[AccountOut]:
    return service.list_accounts()
