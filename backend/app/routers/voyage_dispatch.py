"""航次批量派班接口：班长送审、协作台接单、航次与协作台两个视角核对。

路由前缀使用固定段 `/api/voyage-dispatch`，并在 main.py 中先于通用资源路由注册，
避免被 `/api/{module}/{entry_id}` 动态路径抢先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.schemas import ActionResult
from app.services.voyage_dispatch import voyage_dispatch_service

router = APIRouter(prefix="/api/voyage-dispatch", tags=["航次批量派班"])


class ShiftSpec(BaseModel):
    slot: str
    start: str | None = None
    end: str | None = None
    person: str
    unit_id: int
    remark: str | None = None


class BatchSubmitPayload(BaseModel):
    shifts: list[ShiftSpec] = Field(default_factory=list)
    leader: str | None = None
    remark: str | None = None


class UnitOperationPayload(BaseModel):
    unit_id: int | None = None
    operator: str | None = None
    remark: str | None = None
    reason: str | None = None


class ReapplyPayload(BaseModel):
    person: str | None = None
    unit_id: int | None = None
    reason: str | None = None
    leader: str | None = None


class ReassignmentPayload(BaseModel):
    person: str
    start: str
    end: str
    reason: str | None = None
    voyage_id: int | None = None


def _specs(payload: BatchSubmitPayload) -> list[dict[str, Any]]:
    return [spec.model_dump(exclude_none=True) for spec in payload.shifts]


def _unit_id(payload: UnitOperationPayload | None, query_unit_id: int | None) -> int | None:
    if payload is not None and payload.unit_id is not None:
        return int(payload.unit_id)
    return query_unit_id


@router.get("/units")
def list_units() -> dict[str, Any]:
    """协作单位的可用名额与受理范围。"""
    return {"items": voyage_dispatch_service.units()}


@router.get("/units/{unit_id}/desk")
def unit_desk(unit_id: int) -> dict[str, Any]:
    """协作台：本单位被指派的班次、回执和可用名额。"""
    desk = voyage_dispatch_service.desk(unit_id)
    if desk is None:
        raise HTTPException(status_code=404, detail=f"协作单位 {unit_id} 不存在")
    return desk


@router.get("/desk/{unit_id}")
def unit_desk_alias(unit_id: int) -> dict[str, Any]:
    return unit_desk(unit_id)


@router.get("/voyages/{voyage_id}")
def voyage_view(voyage_id: int) -> dict[str, Any]:
    """班长视角：本航次当前作业安排、可继续领任务的班次和缺失班次的再申请提示。"""
    view = voyage_dispatch_service.voyage_view(voyage_id)
    if view["voyage"] is None:
        raise HTTPException(status_code=404, detail=f"航次档案 {voyage_id} 不存在或已归档")
    return view


@router.get("/voyages/{voyage_id}/shift-plan")
def voyage_shift_plan(voyage_id: int) -> dict[str, Any]:
    return voyage_view(voyage_id)


@router.post("/voyages/{voyage_id}/batches", response_model=ActionResult)
def submit_batch(voyage_id: int, payload: BatchSubmitPayload) -> ActionResult:
    """班长为航次选定采样班次并一次送审。

    同一航次已有当前作业安排时，本接口按“重复提交”处理：更新原有安排，
    已受理的班次及其回执、名额保持不变。
    """
    data, message = voyage_dispatch_service.submit_batch(
        voyage_id,
        _specs(payload),
        leader=payload.leader or "",
        remark=payload.remark or "",
    )
    return ActionResult(ok=data is not None, message=message, entry=data)


@router.get("/batches")
def list_batches(
    voyage_id: int | None = Query(default=None),
    unit_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    items = voyage_dispatch_service.list_batches(
        voyage_id=voyage_id, unit_id=unit_id, status=status)
    return {"items": items, "total": len(items)}


@router.get("/batches/{batch_id}")
def get_batch(batch_id: int) -> dict[str, Any]:
    data = voyage_dispatch_service.get_batch(batch_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"作业安排 {batch_id} 不存在")
    return data


@router.post("/batches/{batch_id}/resubmit", response_model=ActionResult)
def resubmit_batch(batch_id: int, payload: BatchSubmitPayload) -> ActionResult:
    """重发该批：保留已受理班次，只更新未受理班次的安排。"""
    data, message = voyage_dispatch_service.resubmit_batch(
        batch_id,
        _specs(payload),
        leader=payload.leader or "",
        remark=payload.remark or "",
    )
    return ActionResult(ok=data is not None, message=message, entry=data)


@router.get("/shifts/{shift_id}")
def get_shift(shift_id: int) -> dict[str, Any]:
    data = voyage_dispatch_service.get_shift(shift_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"作业班次 {shift_id} 不存在")
    return data


@router.post("/shifts/{shift_id}/accept", response_model=ActionResult)
def accept_shift(
    shift_id: int,
    payload: UnitOperationPayload | None = None,
    unit_id: int | None = Query(default=None),
) -> ActionResult:
    """协作单位受理作业项并取得航次作业回执；跨单位操作会被拦下。"""
    resolved = _unit_id(payload, unit_id)
    if resolved is None:
        return ActionResult(ok=False, message="受理班次必须提供协作单位编号 unit_id")
    data, message = voyage_dispatch_service.accept_shift(
        shift_id,
        resolved,
        operator=(payload.operator if payload else "") or "",
        remark=(payload.remark if payload else "") or "",
    )
    return ActionResult(ok=data is not None, message=message, entry=data)


@router.post("/shifts/{shift_id}/release", response_model=ActionResult)
def release_shift(
    shift_id: int,
    payload: UnitOperationPayload | None = None,
    unit_id: int | None = Query(default=None),
) -> ActionResult:
    """协作单位释放已受理班次，返还可用名额并保留释放记录。"""
    resolved = _unit_id(payload, unit_id)
    if resolved is None:
        return ActionResult(ok=False, message="释放班次必须提供协作单位编号 unit_id")
    data, message = voyage_dispatch_service.release_shift(
        shift_id,
        resolved,
        operator=(payload.operator if payload else "") or "",
        reason=(payload.reason if payload else "") or "",
    )
    return ActionResult(ok=data is not None, message=message, entry=data)


@router.post("/shifts/{shift_id}/restore", response_model=ActionResult)
def restore_shift(
    shift_id: int,
    payload: UnitOperationPayload | None = None,
    unit_id: int | None = Query(default=None),
) -> ActionResult:
    """按原回执时段恢复接单，重新占用 1 个可用名额。"""
    resolved = _unit_id(payload, unit_id)
    if resolved is None:
        return ActionResult(ok=False, message="恢复班次必须提供协作单位编号 unit_id")
    data, message = voyage_dispatch_service.restore_shift(
        shift_id,
        resolved,
        operator=(payload.operator if payload else "") or "",
    )
    return ActionResult(ok=data is not None, message=message, entry=data)


@router.post("/shifts/{shift_id}/reapply", response_model=ActionResult)
def reapply_shift(shift_id: int, payload: ReapplyPayload) -> ActionResult:
    """班长对冲突/释放的缺失班次重新申请 或 改派责任人。"""
    data, message = voyage_dispatch_service.reapply_shift(
        shift_id,
        person=payload.person,
        unit_id=payload.unit_id,
        reason=payload.reason or "",
        leader=payload.leader or "",
    )
    return ActionResult(ok=data is not None, message=message, entry=data)


@router.post("/reassignments", response_model=ActionResult)
def create_reassignment(payload: ReassignmentPayload) -> ActionResult:
    """登记临时改派，命中的未受理班次立即标记冲突。"""
    data, marked, message = voyage_dispatch_service.create_reassignment(
        payload.person,
        payload.start,
        payload.end,
        reason=payload.reason or "",
        voyage_id=payload.voyage_id,
    )
    entry = None
    if data is not None:
        entry = {**data, "affected_shifts": marked}
    return ActionResult(ok=data is not None, message=message, entry=entry)


@router.get("/reassignments")
def list_reassignments() -> dict[str, Any]:
    items = voyage_dispatch_service.list_reassignments()
    return {"items": items, "total": len(items)}


@router.get("/receipts")
def list_receipts(
    unit_id: int | None = Query(default=None),
    voyage_id: int | None = Query(default=None),
) -> dict[str, Any]:
    """航次作业回执清单，可按协作单位或航次筛选。"""
    items: list[dict[str, Any]] = []
    for batch in voyage_dispatch_service.list_batches(voyage_id=voyage_id):
        for shift in voyage_dispatch_service.get_batch(batch["id"])["shifts"]:
            if not shift.get("receipt_no"):
                continue
            if unit_id is not None and shift.get("unit_id") != int(unit_id):
                continue
            items.append({
                "receipt_no": shift["receipt_no"],
                "batch_id": batch["id"],
                "voyage_id": batch["voyage_id"],
                "voyage_no": batch.get("voyage_no"),
                "shift_id": shift["id"],
                "slot": shift["slot"],
                "start": shift["start"],
                "end": shift["end"],
                "person": shift["person"],
                "unit_id": shift["unit_id"],
                "unit_name": shift["unit_name"],
                "status": shift["status"],
                "accepted_at": shift["accepted_at"],
                "released_at": shift["released_at"],
                "quota_charged": shift["quota_charged"],
            })
    return {"items": items, "total": len(items)}


@router.get("/receipts/{receipt_no}")
def get_receipt(receipt_no: str) -> dict[str, Any]:
    for batch in voyage_dispatch_service.list_batches():
        for shift in voyage_dispatch_service.get_batch(batch["id"])["shifts"]:
            if shift.get("receipt_no") == receipt_no:
                return {
                    **shift,
                    "batch_id": batch["id"],
                    "voyage_id": batch["voyage_id"],
                    "voyage_no": batch.get("voyage_no"),
                }
    raise HTTPException(status_code=404, detail=f"回执 {receipt_no} 不存在")
