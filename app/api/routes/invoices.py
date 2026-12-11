from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.api.deps import get_invoice_service
from app.schemas.invoice import InvoiceStatus, PrecoroInvoice, SendResult
from app.services.invoice_service import InvoiceService

router = APIRouter(prefix="/invoices", tags=["invoices"])


@router.post("/send", response_model=SendResult, summary="Create or update the Xero bill")
def send_invoice(
    invoice: PrecoroInvoice,
    replace_voided: bool = False,
    service: InvoiceService = Depends(get_invoice_service),
) -> JSONResponse:
    """200 when the bill is in Xero; otherwise an error status with the same body, whose
    `messages` hold what was missing or Xero's own words."""
    result, status_code = service.send(invoice, replace_voided=replace_voided)
    return JSONResponse(result.model_dump(mode="json"), status_code=status_code)


@router.get("/{precoro_invoice_id}/status", response_model=InvoiceStatus)
def invoice_status(
    precoro_invoice_id: int, service: InvoiceService = Depends(get_invoice_service)
) -> InvoiceStatus:
    return service.status(precoro_invoice_id)
