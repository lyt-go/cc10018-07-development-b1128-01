"""航次批量派班领域服务。

班长在调查航次上一次性送审多个采样班次，协作单位按“航次作业回执”的时段和
受理范围接单。业务规则集中在本文件：

* 一个协作单位只能确认指派给自己的班次，跨单位操作会被拦下并指出班次时段；
* 同一作业负责人在同一时段只能有一份有效接单，首尾相接的班次不算冲突；
* 同一航次的重复送审只保留一份当前作业安排，已接手的班次不重复扣减名额；
* 同一航次同一时段的作业不能被两份有效接单同时占用；
* 临时改派会让冲突班次无法受理，班长需要重新指派责任人后重发该批；
* 受理、释放、恢复都通过本单位的可用名额记账。

数据保存在内存中，和 `app.store` 的示例数据一样，克隆下来即可运行。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.store import store

# 班次状态
SHIFT_PENDING = "待接单"
SHIFT_ACCEPTED = "已受理"
SHIFT_RELEASED = "已释放"
SHIFT_CONFLICT = "冲突"
SHIFT_WITHDRAWN = "已撤回"

# 批次状态
BATCH_PENDING = "待受理"
BATCH_PARTIAL = "部分受理"
BATCH_ACCEPTED = "已受理"
BATCH_CONFLICT = "存在冲突"
BATCH_REPLACED = "已替换"

ACTIVE_SHIFT_STATUSES = {SHIFT_PENDING, SHIFT_ACCEPTED, SHIFT_RELEASED, SHIFT_CONFLICT}

# 未单独配置时每个协作单位的默认可用名额
DEFAULT_QUOTA = 10
# 不同协作单位的初始名额：国家级/中科院任务多，地方站与已结束单位少一些。
UNIT_QUOTA = {1: 8, 2: 8, 3: 6, 4: 5, 5: 0}

DEFAULT_SHIFT_MINUTES = 120


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_clock(value: str, field_name: str = "时段") -> int:
    """把 ``06:00`` / ``6:00`` / ``2026-11-29 06:00`` 统一成当天分钟数。"""
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field_name}不能为空")
    # 允许带日期，只取最后一段时刻
    if " " in text:
        text = text.split()[-1]
    if "T" in text:
        text = text.split("T")[-1]
    parts = text.split(":")
    if len(parts) < 2:
        raise ValueError(f"{field_name}「{value}」不是 HH:MM 格式")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as exc:  # pragma: no cover - 仅做兜底
        raise ValueError(f"{field_name}「{value}」不是 HH:MM 格式") from exc
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError(f"{field_name}「{value}」超出 00:00-23:59 范围")
    return hour * 60 + minute


def _format_minutes(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _overlap(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
    """半开区间相交；end == start 的首尾相接班次不算冲突。"""
    return start_a < end_b and start_b < end_a


def _normalise_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """校验并补全一条班次送审参数。"""
    slot = str(spec.get("slot") or spec.get("班次") or "").strip()
    start_raw = spec.get("start") or spec.get("开始时间") or slot
    end_raw = spec.get("end") or spec.get("结束时间")
    # 支持「06:00-10:00」直接写在 slot 里
    if "-" in slot and ":" in slot and not end_raw:
        left, right = slot.split("-", 1)
        slot, start_raw, end_raw = left.strip(), left.strip(), right.strip()
    if not slot:
        raise ValueError("班次时段不能为空")
    start = _parse_clock(start_raw, f"班次 {slot} 开始时间")
    if end_raw:
        end = _parse_clock(end_raw, f"班次 {slot} 结束时间")
    else:
        end = start + DEFAULT_SHIFT_MINUTES
    if end == start:
        raise ValueError(f"班次 {slot} 的结束时间不能等于开始时间")
    if end > 24 * 60:
        raise ValueError(f"班次 {slot} 结束时间不能超过 24:00")
    if end < start:
        # 允许跨零点的夜班，这里按当天收尾处理会失去业务意义，直接拒绝更清晰
        raise ValueError(f"班次 {slot} 的结束时间早于开始时间")
    person = str(spec.get("person") or spec.get("作业负责人") or "").strip()
    if not person:
        raise ValueError(f"班次 {slot} 未指定作业负责人")
    try:
        unit_id = int(spec.get("unit_id") or spec.get("协作单位") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"班次 {slot} 的协作单位编号无效") from exc
    if unit_id <= 0:
        raise ValueError(f"班次 {slot} 未指定协作单位")
    return {
        "slot": slot,
        "start": start,
        "end": end,
        "start_text": _format_minutes(start),
        "end_text": _format_minutes(end),
        "person": person,
        "unit_id": unit_id,
        "remark": str(spec.get("remark") or spec.get("备注") or "").strip(),
    }


@dataclass
class Shift:
    id: int
    batch_id: int
    voyage_id: int
    slot: str
    start: int
    end: int
    person: str
    unit_id: int
    unit_name: str
    status: str = SHIFT_PENDING
    receipt_no: str = ""
    accepted_by: str = ""
    accepted_at: str = ""
    released_by: str = ""
    released_at: str = ""
    release_reason: str = ""
    quota_charged: bool = False
    conflict_reason: str = ""
    remark: str = ""
    withdrawn: bool = False
    revision: int = 1

    @property
    def start_text(self) -> str:
        return _format_minutes(self.start)

    @property
    def end_text(self) -> str:
        return _format_minutes(self.end)

    @property
    def active(self) -> bool:
        return not self.withdrawn

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "batch_id": self.batch_id,
            "voyage_id": self.voyage_id,
            "slot": self.slot,
            "start": self.start_text,
            "end": self.end_text,
            "person": self.person,
            "unit_id": self.unit_id,
            "unit_name": self.unit_name,
            "status": self.status,
            "receipt_no": self.receipt_no,
            "accepted_by": self.accepted_by,
            "accepted_at": self.accepted_at,
            "released_by": self.released_by,
            "released_at": self.released_at,
            "release_reason": self.release_reason,
            "quota_charged": self.quota_charged,
            "conflict_reason": self.conflict_reason,
            "remark": self.remark,
            "withdrawn": self.withdrawn,
            "revision": self.revision,
        }


@dataclass
class Batch:
    id: int
    voyage_id: int
    voyage_no: str
    leader: str
    revision: int = 1
    current: bool = True
    status: str = BATCH_PENDING
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    remark: str = ""
    shifts: list[Shift] = field(default_factory=list)

    def active_shifts(self) -> list[Shift]:
        return [shift for shift in self.shifts if shift.active]

    def to_dict(self) -> dict[str, Any]:
        shifts = [shift.to_dict() for shift in self.shifts]
        active = self.active_shifts()
        return {
            "id": self.id,
            "voyage_id": self.voyage_id,
            "voyage_no": self.voyage_no,
            "leader": self.leader,
            "revision": self.revision,
            "current": self.current,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "remark": self.remark,
            "shifts": shifts,
            "active_shift_count": len(active),
            "accepted_count": sum(1 for s in active if s.status == SHIFT_ACCEPTED),
            "pending_count": sum(1 for s in active if s.status in (SHIFT_PENDING, SHIFT_RELEASED)),
            "conflict_count": sum(1 for s in active if s.status == SHIFT_CONFLICT),
        }


@dataclass
class Reassignment:
    id: int
    person: str
    start: int
    end: int
    reason: str
    voyage_id: int | None = None
    created_at: str = field(default_factory=_now)

    @property
    def start_text(self) -> str:
        return _format_minutes(self.start)

    @property
    def end_text(self) -> str:
        return _format_minutes(self.end)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "person": self.person,
            "start": self.start_text,
            "end": self.end_text,
            "reason": self.reason,
            "voyage_id": self.voyage_id,
            "created_at": self.created_at,
        }


class VoyageDispatchService:
    """航次批量派班与协作台接单。"""

    def __init__(self) -> None:
        self._batches: dict[int, Batch] = {}
        self._next_batch_id = 1
        self._next_shift_id = 1
        self._next_receipt_id = 1
        self._reassignments: list[Reassignment] = []
        self._next_reassignment_id = 1
        self._quota_used: dict[int, int] = {}
        self._quota_total: dict[int, int] = {}

    # ------------------------------------------------------------------
    # 基础数据
    # ------------------------------------------------------------------
    def reset(self) -> None:
        """重置内存状态，测试和演示时使用。"""
        self._batches.clear()
        self._reassignments.clear()
        self._quota_used.clear()
        self._quota_total.clear()
        self._next_batch_id = 1
        self._next_shift_id = 1
        self._next_receipt_id = 1
        self._next_reassignment_id = 1

    def _voyage(self, voyage_id: int) -> dict[str, Any] | None:
        return store.find("research_voyage", int(voyage_id))

    def _unit_row(self, unit_id: int) -> dict[str, Any] | None:
        return store.find("cooperation_unit", int(unit_id))

    def _unit_name(self, unit_id: int) -> str:
        row = self._unit_row(unit_id)
        return str(row.get("单位名称") or f"协作单位{unit_id}") if row else f"协作单位{unit_id}"

    def _unit_quota(self, unit_id: int) -> dict[str, Any]:
        row = self._unit_row(unit_id)
        if int(unit_id) not in self._quota_total:
            self._quota_total[int(unit_id)] = UNIT_QUOTA.get(int(unit_id), DEFAULT_QUOTA)
            self._quota_used.setdefault(int(unit_id), 0)
        total = self._quota_total[int(unit_id)]
        used = self._quota_used.get(int(unit_id), 0)
        return {
            "unit_id": int(unit_id),
            "unit_name": self._unit_name(int(unit_id)),
            "unit_status": str(row.get("协作状态") or "") if row else "",
            "quota_total": total,
            "quota_used": used,
            "quota_available": max(total - used, 0),
        }

    def units(self) -> list[dict[str, Any]]:
        rows = store.rows("cooperation_unit")
        return [self._unit_quota(int(row.get("id", 0))) for row in rows]

    def _quota_add(self, unit_id: int, delta: int) -> None:
        self._unit_quota(unit_id)  # 确保初始化
        self._quota_used[unit_id] = max(self._quota_used.get(unit_id, 0) + delta, 0)

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def _find_shift(self, shift_id: int) -> tuple[Batch, Shift] | tuple[None, None]:
        for batch in self._batches.values():
            for shift in batch.shifts:
                if shift.id == int(shift_id):
                    return batch, shift
        return None, None

    def current_batch(self, voyage_id: int) -> Batch | None:
        for batch in self._batches.values():
            if batch.voyage_id == int(voyage_id) and batch.current:
                return batch
        return None

    def list_batches(
        self,
        *,
        voyage_id: int | None = None,
        unit_id: int | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        batches = sorted(self._batches.values(), key=lambda item: item.id)
        if voyage_id is not None:
            batches = [b for b in batches if b.voyage_id == int(voyage_id)]
        if unit_id is not None:
            batches = [
                b for b in batches
                if any(s.unit_id == int(unit_id) and s.active for s in b.shifts)
            ]
        if status:
            batches = [b for b in batches if b.status == status]
        return [b.to_dict() for b in batches]

    def get_batch(self, batch_id: int) -> dict[str, Any] | None:
        batch = self._batches.get(int(batch_id))
        if batch is None:
            return None
        data = batch.to_dict()
        data["shifts"] = [self._shift_view(batch, shift) for shift in batch.shifts]
        return data

    def get_shift(self, shift_id: int) -> dict[str, Any] | None:
        batch, shift = self._find_shift(shift_id)
        if batch is None or shift is None:
            return None
        return self._shift_view(batch, shift)

    def _shift_view(self, batch: Batch, shift: Shift) -> dict[str, Any]:
        data = shift.to_dict()
        can_accept, reason = self._acceptability(shift)
        data["can_accept"] = can_accept
        data["accept_block_reason"] = reason
        data["can_take_task"] = shift.status == SHIFT_ACCEPTED
        data["task_status"] = self._task_status(shift)
        data["reapply_required"] = self._needs_reapply(shift)
        data["reapply_hint"] = self._reapply_hint(shift)
        data["responsible_person"] = shift.person
        data["batch_status"] = batch.status
        return data

    @staticmethod
    def _task_status(shift: Shift) -> str:
        mapping = {
            SHIFT_ACCEPTED: "已受理，可继续作业",
            SHIFT_PENDING: "待协作单位受理",
            SHIFT_RELEASED: "已释放，可恢复或由班长重派",
            SHIFT_CONFLICT: "与临时改派冲突，暂不可受理",
            SHIFT_WITHDRAWN: "已撤回",
        }
        return mapping.get(shift.status, shift.status)

    @staticmethod
    def _needs_reapply(shift: Shift) -> bool:
        return shift.active and shift.status in (SHIFT_CONFLICT, SHIFT_RELEASED)

    @staticmethod
    def _reapply_hint(shift: Shift) -> str:
        if shift.status == SHIFT_CONFLICT:
            return (
                f"班次 {shift.slot}（{shift.start_text}-{shift.end_text}）与临时改派冲突，"
                "需班长重新指派作业负责人后重发该批，或由协作单位释放后重新申请"
            )
        if shift.status == SHIFT_RELEASED:
            return (
                f"班次 {shift.slot} 已由 {shift.released_by or shift.unit_name} 释放，"
                "可恢复接单，也可由班长改派其他责任人"
            )
        if shift.status == SHIFT_PENDING:
            return (
                f"班次 {shift.slot} 待 {shift.unit_name} 在协作台受理；"
                "若负责人临时变动，班长可在本航次改派后重发该批"
            )
        if shift.status == SHIFT_ACCEPTED:
            return f"班次 {shift.slot} 已受理，回执 {shift.receipt_no}"
        return ""

    # ------------------------------------------------------------------
    # 送审 / 重发
    # ------------------------------------------------------------------
    def _check_unit_assignable(self, unit_id: int, slot: str) -> dict[str, Any] | None:
        row = self._unit_row(unit_id)
        if row is None:
            raise ValueError(f"班次 {slot} 指定的协作单位 {unit_id} 不存在")
        if row.get("协作状态") == "已结束":
            raise ValueError(f"班次 {slot} 指定的协作单位「{row.get('单位名称')}」已结束协作，不能派班")
        return row

    def _validate_specs(self, specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not specs:
            raise ValueError("批量派班至少需要选择一个采样班次")
        normalised: list[dict[str, Any]] = []
        seen_slots: set[str] = set()
        for raw in specs:
            spec = _normalise_spec(raw)
            if spec["slot"] in seen_slots:
                raise ValueError(f"同一批派班中班次 {spec['slot']} 重复，请合并后再送审")
            seen_slots.add(spec["slot"])
            self._check_unit_assignable(spec["unit_id"], spec["slot"])
            normalised.append(spec)
        return normalised

    def _batch_warnings(self, batch: Batch) -> list[str]:
        """送审后立刻提示哪些班次受理时会被拦下。"""
        warnings: list[str] = []
        for shift in batch.active_shifts():
            if shift.status != SHIFT_PENDING:
                continue
            ok, reason = self._acceptability(shift)
            if not ok:
                warnings.append(reason)
        return warnings

    def submit_batch(
        self,
        voyage_id: int,
        specs: list[dict[str, Any]],
        *,
        leader: str = "",
        remark: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        voyage = self._voyage(voyage_id)
        if voyage is None:
            return None, f"航次档案 {voyage_id} 不存在或已归档"
        current = self.current_batch(voyage_id)
        if current is not None:
            # 班长重复提交：更新同一份当前作业安排，不新开批次。
            return self.resubmit_batch(current.id, specs, leader=leader, remark=remark)
        try:
            normalised = self._validate_specs(specs)
        except ValueError as exc:
            return None, str(exc)

        batch = Batch(
            id=self._next_batch_id,
            voyage_id=int(voyage_id),
            voyage_no=str(voyage.get("航次编号") or ""),
            leader=leader or str(voyage.get("参与人员") or ""),
            remark=remark,
        )
        self._next_batch_id += 1
        for spec in normalised:
            batch.shifts.append(self._new_shift(batch, spec))
        self._batches[batch.id] = batch
        self._refresh_batch(batch)
        message = f"航次 {batch.voyage_no} 已送审 {len(batch.active_shifts())} 个采样班次"
        warnings = self._batch_warnings(batch)
        if warnings:
            message += "；" + "；".join(warnings)
        return self.get_batch(batch.id), message

    def _new_shift(self, batch: Batch, spec: dict[str, Any]) -> Shift:
        shift = Shift(
            id=self._next_shift_id,
            batch_id=batch.id,
            voyage_id=batch.voyage_id,
            slot=spec["slot"],
            start=spec["start"],
            end=spec["end"],
            person=spec["person"],
            unit_id=spec["unit_id"],
            unit_name=self._unit_name(spec["unit_id"]),
            remark=spec["remark"],
        )
        self._next_shift_id += 1
        self._apply_reassignment_conflict(shift)
        return shift

    def resubmit_batch(
        self,
        batch_id: int,
        specs: list[dict[str, Any]],
        *,
        leader: str = "",
        remark: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        batch = self._batches.get(int(batch_id))
        if batch is None:
            return None, f"作业安排 {batch_id} 不存在"
        if not batch.current:
            return None, f"作业安排 {batch_id} 已被替换，不能再重发"
        try:
            normalised = self._validate_specs(specs)
        except ValueError as exc:
            return None, str(exc)

        warnings: list[str] = []
        incoming_slots = {spec["slot"] for spec in normalised}
        existing_by_slot = {shift.slot: shift for shift in batch.shifts if shift.active}

        for spec in normalised:
            existing = existing_by_slot.get(spec["slot"])
            if existing is None:
                batch.shifts.append(self._new_shift(batch, spec))
                continue
            if existing.status == SHIFT_ACCEPTED:
                # 已接手的班次保持回执和名额，不允许在重发时直接换人换单位。
                if (
                    existing.person != spec["person"]
                    or existing.unit_id != spec["unit_id"]
                    or existing.start != spec["start"]
                    or existing.end != spec["end"]
                ):
                    warnings.append(
                        f"班次 {existing.slot} 已由 {existing.unit_name} 受理"
                        f"（回执 {existing.receipt_no}），重发时保持不变"
                    )
                continue
            existing.person = spec["person"]
            existing.unit_id = spec["unit_id"]
            existing.unit_name = self._unit_name(spec["unit_id"])
            existing.start = spec["start"]
            existing.end = spec["end"]
            existing.remark = spec["remark"]
            existing.revision += 1
            existing.conflict_reason = ""
            existing.status = SHIFT_PENDING
            self._apply_reassignment_conflict(existing)

        # 本次没有送审且尚未接手的班次视为撤回；已接手的班次继续保留。
        for slot, shift in existing_by_slot.items():
            if slot in incoming_slots:
                continue
            if shift.status == SHIFT_ACCEPTED:
                warnings.append(f"班次 {shift.slot} 已受理，重发时保留该班次")
                continue
            shift.withdrawn = True
            shift.status = SHIFT_WITHDRAWN

        if leader:
            batch.leader = leader
        if remark:
            batch.remark = remark
        batch.revision += 1
        batch.updated_at = _now()
        self._refresh_batch(batch)
        message = f"航次 {batch.voyage_no} 作业安排已重发（第 {batch.revision} 版）"
        if warnings:
            message += "；" + "；".join(warnings)
        return self.get_batch(batch.id), message

    # ------------------------------------------------------------------
    # 受理 / 释放 / 恢复
    # ------------------------------------------------------------------
    def _find_reassignment(self, person: str, start: int, end: int) -> Reassignment | None:
        for item in self._reassignments:
            if item.person == person and _overlap(start, end, item.start, item.end):
                return item
        return None

    def _apply_reassignment_conflict(self, shift: Shift) -> bool:
        item = self._find_reassignment(shift.person, shift.start, shift.end)
        if item is None:
            return False
        shift.status = SHIFT_CONFLICT
        shift.conflict_reason = (
            f"作业负责人 {shift.person} 在 {item.start_text}-{item.end_text} "
            f"已被临时改派：{item.reason or '临时调走'}"
        )
        return True

    def _person_conflicts(self, shift: Shift) -> list[Shift]:
        conflicts: list[Shift] = []
        for batch in self._batches.values():
            for other in batch.shifts:
                if other.id == shift.id or other.status != SHIFT_ACCEPTED:
                    continue
                if other.person != shift.person:
                    continue
                if _overlap(shift.start, shift.end, other.start, other.end):
                    conflicts.append(other)
        return conflicts

    def _slot_conflicts(self, shift: Shift) -> list[Shift]:
        conflicts: list[Shift] = []
        for batch in self._batches.values():
            for other in batch.shifts:
                if other.id == shift.id or other.status != SHIFT_ACCEPTED:
                    continue
                if other.voyage_id != shift.voyage_id:
                    continue
                if _overlap(shift.start, shift.end, other.start, other.end):
                    conflicts.append(other)
        return conflicts

    def _acceptability(self, shift: Shift) -> tuple[bool, str]:
        if not shift.active:
            return False, f"班次 {shift.slot} 已撤回"
        if shift.status == SHIFT_ACCEPTED:
            return False, f"班次 {shift.slot} 已受理"
        if shift.status == SHIFT_CONFLICT:
            return False, f"班次 {shift.slot} 与临时改派冲突：{shift.conflict_reason}"
        row = self._unit_row(shift.unit_id)
        if row is None:
            return False, f"班次 {shift.slot} 的协作单位不存在"
        if row.get("协作状态") == "已结束":
            return False, f"班次 {shift.slot} 的协作单位已结束协作"
        quota = self._unit_quota(shift.unit_id)
        if quota["quota_available"] <= 0:
            return False, f"班次 {shift.slot} 所属单位 {shift.unit_name} 可用名额已用完"
        reassignment = self._find_reassignment(shift.person, shift.start, shift.end)
        if reassignment is not None:
            return False, (
                f"班次 {shift.slot} 的作业负责人 {shift.person} 在 "
                f"{reassignment.start_text}-{reassignment.end_text} 已被临时改派"
            )
        person_conflicts = self._person_conflicts(shift)
        if person_conflicts:
            slots = "、".join(other.slot for other in person_conflicts)
            return False, (
                f"班次 {shift.slot} 与作业负责人 {shift.person} 已受理的班次 {slots} 时段重叠"
            )
        slot_conflicts = self._slot_conflicts(shift)
        if slot_conflicts:
            other = slot_conflicts[0]
            return False, (
                f"班次 {shift.slot} 时段已被 {other.unit_name} 的回执 "
                f"{other.receipt_no} 占用"
            )
        return True, ""

    def accept_shift(
        self,
        shift_id: int,
        unit_id: int,
        *,
        operator: str = "",
        remark: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        batch, shift = self._find_shift(shift_id)
        if batch is None or shift is None:
            return None, f"作业班次 {shift_id} 不存在"
        if not batch.current:
            return None, f"班次 {shift.slot} 所属作业安排已被替换，请按航次当前安排接单"
        if shift.unit_id != int(unit_id):
            # 跨单位操作必须指出具体班次和归属单位。
            return None, (
                f"班次 {shift.slot} 指派给「{shift.unit_name}」，"
                f"协作单位「{self._unit_name(int(unit_id))}」无权确认该作业项"
            )
        if not shift.active:
            return None, f"班次 {shift.slot} 已撤回，不能受理"
        if shift.status == SHIFT_ACCEPTED:
            # 重复请求：返回同一张回执，不重复扣除名额。
            return self._shift_view(batch, shift), (
                f"班次 {shift.slot} 已由「{shift.unit_name}」受理，"
                f"回执 {shift.receipt_no} 继续有效，不重复占用名额"
            )
        if shift.status == SHIFT_CONFLICT:
            return None, (
                f"班次 {shift.slot} 与临时改派冲突：{shift.conflict_reason}；"
                "请班长重新指派责任人后重发该批"
            )
        if shift.status not in (SHIFT_PENDING, SHIFT_RELEASED):
            return None, f"班次 {shift.slot} 当前状态为「{shift.status}」，不能受理"

        can_accept, reason = self._acceptability(shift)
        if not can_accept:
            if shift.status == SHIFT_PENDING and "临时改派" in reason:
                shift.status = SHIFT_CONFLICT
                shift.conflict_reason = reason
            return None, reason

        quota = self._unit_quota(shift.unit_id)
        if quota["quota_available"] <= 0:
            return None, f"协作单位「{shift.unit_name}」可用名额已用完，班次 {shift.slot} 受理失败"

        shift.status = SHIFT_ACCEPTED
        shift.receipt_no = f"RCPT-{self._next_receipt_id:05d}"
        self._next_receipt_id += 1
        shift.accepted_by = operator or shift.unit_name
        shift.accepted_at = _now()
        shift.released_by = ""
        shift.released_at = ""
        shift.release_reason = ""
        shift.conflict_reason = ""
        shift.quota_charged = True
        shift.revision += 1
        self._quota_add(shift.unit_id, 1)
        self._refresh_batch(batch)
        return self._shift_view(batch, shift), (
            f"班次 {shift.slot} 已受理，回执 {shift.receipt_no}，"
            f"从「{shift.unit_name}」扣除 1 个可用名额"
        )

    def release_shift(
        self,
        shift_id: int,
        unit_id: int,
        *,
        operator: str = "",
        reason: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        batch, shift = self._find_shift(shift_id)
        if batch is None or shift is None:
            return None, f"作业班次 {shift_id} 不存在"
        if not batch.current:
            return None, f"班次 {shift.slot} 所属作业安排已被替换，不能释放"
        if shift.unit_id != int(unit_id):
            return None, (
                f"班次 {shift.slot} 指派给「{shift.unit_name}」，"
                f"协作单位「{self._unit_name(int(unit_id))}」无权释放该作业项"
            )
        if shift.status != SHIFT_ACCEPTED:
            return None, f"班次 {shift.slot} 当前状态为「{shift.status}」，没有可释放的有效回执"
        shift.status = SHIFT_RELEASED
        shift.released_by = operator or shift.unit_name
        shift.released_at = _now()
        shift.release_reason = reason or "协作单位释放"
        shift.quota_charged = False
        shift.revision += 1
        self._quota_add(shift.unit_id, -1)
        self._refresh_batch(batch)
        return self._shift_view(batch, shift), (
            f"班次 {shift.slot} 已释放，回执 {shift.receipt_no} 失效，"
            f"「{shift.unit_name}」返还 1 个可用名额"
        )

    def restore_shift(
        self,
        shift_id: int,
        unit_id: int,
        *,
        operator: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        batch, shift = self._find_shift(shift_id)
        if batch is None or shift is None:
            return None, f"作业班次 {shift_id} 不存在"
        if not batch.current:
            return None, f"班次 {shift.slot} 所属作业安排已被替换，不能恢复接单"
        if shift.unit_id != int(unit_id):
            return None, (
                f"班次 {shift.slot} 指派给「{shift.unit_name}」，"
                f"协作单位「{self._unit_name(int(unit_id))}」无权恢复该作业项"
            )
        if shift.status == SHIFT_ACCEPTED:
            return self._shift_view(batch, shift), (
                f"班次 {shift.slot} 仍在有效受理中，回执 {shift.receipt_no} 无需恢复"
            )
        if shift.status != SHIFT_RELEASED:
            return None, f"班次 {shift.slot} 当前状态为「{shift.status}」，不能恢复接单"

        can_accept, reason = self._acceptability(shift)
        if not can_accept:
            return None, f"班次 {shift.slot} 无法恢复：{reason}"
        quota = self._unit_quota(shift.unit_id)
        if quota["quota_available"] <= 0:
            return None, f"协作单位「{shift.unit_name}」可用名额已用完，班次 {shift.slot} 无法恢复"

        shift.status = SHIFT_ACCEPTED
        shift.receipt_no = f"RCPT-{self._next_receipt_id:05d}"
        self._next_receipt_id += 1
        shift.accepted_by = operator or shift.unit_name
        shift.accepted_at = _now()
        shift.released_by = ""
        shift.released_at = ""
        shift.release_reason = ""
        shift.quota_charged = True
        shift.revision += 1
        self._quota_add(shift.unit_id, 1)
        self._refresh_batch(batch)
        return self._shift_view(batch, shift), (
            f"班次 {shift.slot} 已恢复受理，新回执 {shift.receipt_no}，"
            f"从「{shift.unit_name}」扣除 1 个可用名额"
        )

    # ------------------------------------------------------------------
    # 班长重新申请 / 临时改派
    # ------------------------------------------------------------------
    def reapply_shift(
        self,
        shift_id: int,
        *,
        person: str | None = None,
        unit_id: int | None = None,
        reason: str = "",
        leader: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        batch, shift = self._find_shift(shift_id)
        if batch is None or shift is None:
            return None, f"作业班次 {shift_id} 不存在"
        if not batch.current:
            return None, f"作业安排 {batch.id} 已被替换，不能重新申请"
        if shift.status == SHIFT_ACCEPTED:
            return None, (
                f"班次 {shift.slot} 已由「{shift.unit_name}」受理，"
                "需协作单位先释放才能重新申请"
            )
        new_person = (person or shift.person or "").strip()
        if not new_person:
            return None, f"班次 {shift.slot} 未指定新的作业负责人"
        new_unit_id = int(unit_id) if unit_id is not None else shift.unit_id
        self._check_unit_assignable(new_unit_id, shift.slot)

        shift.person = new_person
        shift.unit_id = new_unit_id
        shift.unit_name = self._unit_name(new_unit_id)
        shift.status = SHIFT_PENDING
        shift.conflict_reason = ""
        shift.release_reason = ""
        shift.released_by = ""
        shift.released_at = ""
        shift.receipt_no = ""
        shift.quota_charged = False
        shift.remark = reason or shift.remark
        shift.revision += 1
        self._apply_reassignment_conflict(shift)
        batch.revision += 1
        batch.updated_at = _now()
        self._refresh_batch(batch)
        if shift.status == SHIFT_CONFLICT:
            return self._shift_view(batch, shift), (
                f"班次 {shift.slot} 已改派给 {shift.person}，但仍与临时改派冲突："
                f"{shift.conflict_reason}"
            )
        return self._shift_view(batch, shift), (
            f"班次 {shift.slot} 已重新申请，作业负责人 {shift.person}，"
            f"协作单位「{shift.unit_name}」，等待受理"
        )

    def create_reassignment(
        self,
        person: str,
        start: str,
        end: str,
        *,
        reason: str = "",
        voyage_id: int | None = None,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str]:
        person = str(person or "").strip()
        if not person:
            return None, [], "临时改派必须指定人员"
        try:
            start_min = _parse_clock(start, "临时改派开始时间")
            end_min = _parse_clock(end, "临时改派结束时间")
        except ValueError as exc:
            return None, [], str(exc)
        if end_min <= start_min:
            return None, [], "临时改派结束时间必须晚于开始时间"
        for item in self._reassignments:
            if item.person == person and _overlap(start_min, end_min, item.start, item.end):
                return None, [], (
                    f"{person} 在 {item.start_text}-{item.end_text} 已有临时改派：{item.reason}"
                )
        reassignment = Reassignment(
            id=self._next_reassignment_id,
            person=person,
            start=start_min,
            end=end_min,
            reason=reason,
            voyage_id=int(voyage_id) if voyage_id is not None else None,
        )
        self._next_reassignment_id += 1
        self._reassignments.append(reassignment)

        marked: list[dict[str, Any]] = []
        for batch in self._batches.values():
            if not batch.current:
                continue
            if voyage_id is not None and batch.voyage_id != int(voyage_id):
                continue
            for shift in batch.active_shifts():
                if shift.status in (SHIFT_ACCEPTED,):
                    continue
                if shift.person != person:
                    continue
                if not _overlap(shift.start, shift.end, start_min, end_min):
                    continue
                shift.status = SHIFT_CONFLICT
                shift.conflict_reason = (
                    f"作业负责人 {person} 在 {_format_minutes(start_min)}-"
                    f"{_format_minutes(end_min)} 已被临时改派：{reason or '临时调走'}"
                )
                shift.revision += 1
                marked.append({
                    "batch_id": batch.id,
                    "shift_id": shift.id,
                    "slot": shift.slot,
                    "voyage_id": batch.voyage_id,
                })
            self._refresh_batch(batch)
        message = (
            f"已登记 {person} 在 {_format_minutes(start_min)}-{_format_minutes(end_min)} "
            f"的临时改派"
        )
        if marked:
            message += "；冲突班次：" + "、".join(item["slot"] for item in marked)
        return reassignment.to_dict(), marked, message

    def list_reassignments(self) -> list[dict[str, Any]]:
        return [item.to_dict() for item in self._reassignments]

    # ------------------------------------------------------------------
    # 航次视角 / 协作台视角
    # ------------------------------------------------------------------
    def _refresh_batch(self, batch: Batch) -> None:
        active = batch.active_shifts()
        accepted = [shift for shift in active if shift.status == SHIFT_ACCEPTED]
        conflicts = [shift for shift in active if shift.status == SHIFT_CONFLICT]
        if active and len(accepted) == len(active) and not conflicts:
            batch.status = BATCH_ACCEPTED
        elif accepted:
            batch.status = BATCH_PARTIAL
        elif conflicts:
            batch.status = BATCH_CONFLICT
        else:
            batch.status = BATCH_PENDING
        batch.updated_at = _now()

    def voyage_view(self, voyage_id: int) -> dict[str, Any]:
        voyage = self._voyage(voyage_id)
        batch = self.current_batch(voyage_id)
        if batch is None:
            return {
                "voyage_id": int(voyage_id),
                "voyage_no": str(voyage.get("航次编号") or "") if voyage else "",
                "voyage": voyage,
                "batch": None,
                "shifts": [],
                "summary": "本航次尚无当前作业安排，可先批量派班",
            }
        shifts = [self._shift_view(batch, shift) for shift in batch.active_shifts()]
        accepted = [shift for shift in shifts if shift["status"] == SHIFT_ACCEPTED]
        missing = [
            shift for shift in shifts
            if shift["status"] in (SHIFT_CONFLICT, SHIFT_RELEASED, SHIFT_PENDING)
        ]
        parts: list[str] = []
        if accepted:
            parts.append(
                "、".join(f"{shift['slot']}（{shift['person']}）" for shift in accepted)
                + " 已受理，可继续领任务"
            )
        if missing:
            parts.append(
                "、".join(
                    f"{shift['slot']}（{shift['responsible_person']}）" for shift in missing
                )
                + " 尚未形成有效回执，需按提示重新申请"
            )
        return {
            "voyage_id": int(voyage_id),
            "voyage_no": batch.voyage_no,
            "voyage": voyage,
            "batch": batch.to_dict(),
            "shifts": shifts,
            "accepted_count": len(accepted),
            "missing_count": len(missing),
            "summary": "；".join(parts) if parts else "本航次作业安排待协作单位受理",
        }

    def desk(self, unit_id: int) -> dict[str, Any] | None:
        if self._unit_row(int(unit_id)) is None:
            return None
        unit = self._unit_quota(int(unit_id))
        shifts: list[dict[str, Any]] = []
        for batch in sorted(self._batches.values(), key=lambda item: item.id):
            if not batch.current:
                continue
            for shift in batch.active_shifts():
                if shift.unit_id != int(unit_id):
                    continue
                view = self._shift_view(batch, shift)
                view["voyage_no"] = batch.voyage_no
                shifts.append(view)
        receipts = [
            shift for shift in shifts
            if shift["receipt_no"] and shift["status"] in (SHIFT_ACCEPTED, SHIFT_RELEASED)
        ]
        return {
            "unit": unit,
            "quota": unit,
            "shifts": shifts,
            "receipts": receipts,
            "can_accept_count": sum(1 for shift in shifts if shift["can_accept"]),
            "accepted_count": sum(1 for shift in shifts if shift["status"] == SHIFT_ACCEPTED),
        }


voyage_dispatch_service = VoyageDispatchService()
