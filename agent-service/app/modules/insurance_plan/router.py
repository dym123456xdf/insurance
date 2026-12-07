"""保险方案模块路由：统一前缀 /api/v1/insurance-plans"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import get_session
from .schemas import InsurancePlanResponse
from .service import InsurancePlanService

router = APIRouter(prefix="/api/v1/insurance-plans", tags=["保险方案的接口"])


# 依赖注入：为每个请求创建带数据库会话的业务层实例
async def get_insurance_plan_service(
    session: AsyncSession = Depends(get_session),
) -> InsurancePlanService:
    return InsurancePlanService(session)


# 查询方案详情，GET /api/v1/insurance-plans/{plan_id}
# 归属校验写在查询条件里：方案不存在或不属于当前用户，都返回 404 + PLAN_NOT_FOUND
@router.get("/{plan_id}", response_model=InsurancePlanResponse)
async def get_insurance_plan(
    plan_id: UUID,
    user_id: Annotated[int, Header(alias="x-user-id")],
    service: InsurancePlanService = Depends(get_insurance_plan_service),
) -> InsurancePlanResponse:
    return await service.get_plan(user_id=user_id, plan_id=plan_id)
