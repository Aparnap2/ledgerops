"""Dashboard summary endpoint (T-5.1).

Thin route over ``backend.application.metrics.dashboard``: the
``REVIEW_DOCUMENTS`` permission is enforced here (bookkeepers and above;
CLIENT_* roles and AUDITOR lack it and get 403), and the tenant comes
only from the authenticated membership context — never from the request.
The aggregation service re-filters every statement by that tenant id.
"""

from typing import Annotated

from fastapi import APIRouter, Depends

from apps.api.auth.dependencies import DbSession, TenantContext, require
from backend.application.metrics.dashboard import (
    DashboardSummary,
    get_dashboard_summary,
)
from backend.application.policies import Permission

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

ReviewDashboard = Annotated[TenantContext, Depends(require(Permission.REVIEW_DOCUMENTS))]


@router.get("/summary", response_model=DashboardSummary)
async def get_dashboard_summary_route(
    session: DbSession,
    context: ReviewDashboard,
) -> DashboardSummary:
    """Tenant-scoped dashboard aggregates as of now."""
    return await get_dashboard_summary(session, tenant_id=context.tenant_id)
