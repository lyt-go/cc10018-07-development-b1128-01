"""航次批量派班测试：送审、跨单位拦截、时段冲突、名额与回执。

覆盖需求中的完整演练：06:00、10:00、14:00 三班送审，14:00 人员临时调走，
两班受理后重发该批，再从航次与协作台两个视角核对。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.voyage_dispatch import voyage_dispatch_service

client = TestClient(app)

VOYAGE_ID = 3  # VOY-2026003 南海珊瑚礁调查，已确认


@pytest.fixture(autouse=True)
def clean_dispatch_state():
    voyage_dispatch_service.reset()
    yield
    voyage_dispatch_service.reset()


def _submit(voyage_id: int = VOYAGE_ID, shifts=None, **extra):
    payload = {"shifts": shifts or [], **extra}
    return client.post(f"/api/voyage-dispatch/voyages/{voyage_id}/batches", json=payload)


def _accept(shift_id: int, unit_id: int, **extra):
    return client.post(
        f"/api/voyage-dispatch/shifts/{shift_id}/accept",
        json={"unit_id": unit_id, **extra},
    )


def _three_shifts(third_person: str = "赵底栖"):
    return [
        {"slot": "06:00", "start": "06:00", "end": "08:00", "person": "张海洋", "unit_id": 1},
        {"slot": "10:00", "start": "10:00", "end": "12:00", "person": "周海洋", "unit_id": 2},
        {"slot": "14:00", "start": "14:00", "end": "16:00", "person": third_person, "unit_id": 3},
    ]


def _shift_by_slot(batch: dict, slot: str) -> dict:
    return next(shift for shift in batch["shifts"] if shift["slot"] == slot)


class TestBatchSubmit:
    def test_submit_three_shifts_creates_one_current_batch(self):
        resp = _submit(shifts=_three_shifts())
        assert resp.status_code == 200
        result = resp.json()
        assert result["ok"] is True
        batch = result["entry"]
        assert len(batch["shifts"]) == 3
        assert batch["current"] is True
        assert batch["status"] == "待受理"
        assert all(shift["status"] == "待接单" for shift in batch["shifts"])
        assert all(shift["can_accept"] for shift in batch["shifts"])

    def test_duplicate_submit_keeps_only_one_current_arrangement(self):
        first = _submit(shifts=_three_shifts()).json()["entry"]
        accepted_first = _accept(first["shifts"][0]["id"], 1).json()["entry"]
        second = _submit(shifts=_three_shifts()).json()["entry"]
        assert second["id"] == first["id"], "重复提交应更新同一份当前作业安排"
        assert second["revision"] == 2

        batches = client.get(f"/api/voyage-dispatch/batches?voyage_id={VOYAGE_ID}").json()
        assert batches["total"] == 1

        accepted = _shift_by_slot(second, "06:00")
        assert accepted["status"] == "已受理"
        assert accepted["receipt_no"] == accepted_first["receipt_no"], "已接手班次回执保持不变"

        unit = client.get("/api/voyage-dispatch/units").json()["items"]
        unit_one = next(item for item in unit if item["unit_id"] == 1)
        assert unit_one["quota_used"] == 1, "重复提交不能重复占用名额"

    def test_submit_requires_person_and_unit(self):
        resp = _submit(shifts=[{"slot": "06:00", "start": "06:00", "end": "08:00", "person": "", "unit_id": 1}])
        assert resp.status_code == 200
        assert resp.json()["ok"] is False
        assert "作业负责人" in resp.json()["message"]

    def test_submit_unknown_voyage(self):
        resp = _submit(voyage_id=9999, shifts=_three_shifts())
        assert resp.status_code == 200
        assert resp.json()["ok"] is False
        assert "不存在" in resp.json()["message"]


class TestAcceptanceScope:
    def test_cross_unit_accept_is_blocked_with_slot(self):
        batch = _submit(shifts=_three_shifts()).json()["entry"]
        shift = _shift_by_slot(batch, "06:00")
        resp = _accept(shift["id"], 2)
        assert resp.status_code == 200
        result = resp.json()
        assert result["ok"] is False
        assert "06:00" in result["message"], "跨单位改动必须指出具体班次"
        assert "国家海洋环境监测中心" in result["message"]
        assert _shift_by_slot(
            client.get(f"/api/voyage-dispatch/batches/{batch['id']}").json(), "06:00"
        )["status"] == "待接单"

    def test_cross_unit_release_and_restore_are_blocked(self):
        batch = _submit(shifts=_three_shifts()).json()["entry"]
        shift = _shift_by_slot(batch, "10:00")
        assert _accept(shift["id"], 2).json()["ok"] is True

        release = client.post(
            f"/api/voyage-dispatch/shifts/{shift['id']}/release", json={"unit_id": 1})
        assert release.json()["ok"] is False
        assert "10:00" in release.json()["message"]

        restore = client.post(
            f"/api/voyage-dispatch/shifts/{shift['id']}/restore", json={"unit_id": 3})
        assert restore.json()["ok"] is False
        assert "10:00" in restore.json()["message"]

    def test_accept_deducts_unit_quota_once(self):
        batch = _submit(shifts=_three_shifts()).json()["entry"]
        shift = _shift_by_slot(batch, "06:00")

        first = _accept(shift["id"], 1).json()
        assert first["ok"] is True
        receipt = first["entry"]["receipt_no"]
        assert receipt.startswith("RCPT-")

        unit = next(
            item for item in client.get("/api/voyage-dispatch/units").json()["items"]
            if item["unit_id"] == 1
        )
        assert unit["quota_used"] == 1
        assert unit["quota_available"] == unit["quota_total"] - 1

        duplicate = _accept(shift["id"], 1).json()
        assert duplicate["ok"] is True
        assert duplicate["entry"]["receipt_no"] == receipt
        assert "不重复占用名额" in duplicate["message"]
        unit = next(
            item for item in client.get("/api/voyage-dispatch/units").json()["items"]
            if item["unit_id"] == 1
        )
        assert unit["quota_used"] == 1


class TestTimeSlotRules:
    def test_same_person_overlapping_shift_is_blocked(self):
        batch = _submit(shifts=[
            {"slot": "06:00", "start": "06:00", "end": "08:00", "person": "张海洋", "unit_id": 1},
            {"slot": "07:00", "start": "07:00", "end": "09:00", "person": "张海洋", "unit_id": 2},
        ]).json()["entry"]
        first = _accept(batch["shifts"][0]["id"], 1).json()
        assert first["ok"] is True

        blocked = _accept(batch["shifts"][1]["id"], 2).json()
        assert blocked["ok"] is False
        assert "时段重叠" in blocked["message"]

    def test_back_to_back_shifts_can_both_be_accepted(self):
        batch = _submit(shifts=[
            {"slot": "06:00", "start": "06:00", "end": "08:00", "person": "张海洋", "unit_id": 1},
            {"slot": "08:00", "start": "08:00", "end": "10:00", "person": "张海洋", "unit_id": 1},
        ]).json()["entry"]
        first = _accept(batch["shifts"][0]["id"], 1).json()
        second = _accept(batch["shifts"][1]["id"], 1).json()
        assert first["ok"] is True
        assert second["ok"] is True, "首尾相接的班次可以分别接单"
        unit = next(
            item for item in client.get("/api/voyage-dispatch/units").json()["items"]
            if item["unit_id"] == 1
        )
        assert unit["quota_used"] == 2

    def test_same_slot_cannot_be_occupied_by_two_receipts(self):
        batch = _submit(shifts=[
            {"slot": "06:00", "start": "06:00", "end": "08:00", "person": "张海洋", "unit_id": 1},
            {"slot": "06:00-2", "start": "06:00", "end": "08:00", "person": "周海洋", "unit_id": 2},
        ]).json()["entry"]
        first = _accept(batch["shifts"][0]["id"], 1).json()
        assert first["ok"] is True

        blocked = _accept(batch["shifts"][1]["id"], 2).json()
        assert blocked["ok"] is False
        assert "已被" in blocked["message"] and first["entry"]["receipt_no"] in blocked["message"]


class TestThreeShiftRehearsal:
    def test_conflict_then_resubmit_and_verify_from_both_sides(self):
        """06:00/10:00/14:00 三班送审，14:00 人员调走，两班受理后重发该批。"""
        batch = _submit(shifts=_three_shifts()).json()["entry"]
        shift_06 = _shift_by_slot(batch, "06:00")
        shift_10 = _shift_by_slot(batch, "10:00")
        shift_14 = _shift_by_slot(batch, "14:00")

        # 两方先受理
        assert _accept(shift_06["id"], 1, operator="张主任").json()["ok"] is True
        assert _accept(shift_10["id"], 2, operator="李教授").json()["ok"] is True
        receipt_06 = client.get(f"/api/voyage-dispatch/shifts/{shift_06['id']}").json()["receipt_no"]
        receipt_10 = client.get(f"/api/voyage-dispatch/shifts/{shift_10['id']}").json()["receipt_no"]

        # 14:00 负责人临时被调走
        reassign = client.post("/api/voyage-dispatch/reassignments", json={
            "person": "赵底栖", "start": "13:30", "end": "16:30",
            "reason": "临时调往另一航次", "voyage_id": VOYAGE_ID,
        }).json()
        assert reassign["ok"] is True
        assert [item["slot"] for item in reassign["entry"]["affected_shifts"]] == ["14:00"]

        blocked = _accept(shift_14["id"], 3).json()
        assert blocked["ok"] is False
        assert "14:00" in blocked["message"] and "临时改派" in blocked["message"]

        # 协作台此时只有两个有效回执
        desk = client.get("/api/voyage-dispatch/units/3/desk").json()
        assert desk["accepted_count"] == 0
        assert all(receipt["status"] == "已受理" for receipt in desk["receipts"]) or desk["receipts"] == []

        # 班长重发该批：前两班保持，14:00 改派给吴生态
        resubmit = client.post(
            f"/api/voyage-dispatch/batches/{batch['id']}/resubmit",
            json={"shifts": _three_shifts(third_person="吴生态")},
        ).json()
        assert resubmit["ok"] is True
        updated = resubmit["entry"]
        assert _shift_by_slot(updated, "06:00")["receipt_no"] == receipt_06
        assert _shift_by_slot(updated, "10:00")["receipt_no"] == receipt_10
        assert _shift_by_slot(updated, "06:00")["status"] == "已受理"
        assert _shift_by_slot(updated, "10:00")["status"] == "已受理"
        assert _shift_by_slot(updated, "14:00")["person"] == "吴生态"
        assert _shift_by_slot(updated, "14:00")["status"] == "待接单"

        # 航次视角：前两班可继续领任务，14:00 给出再申请提示与责任人
        voyage = client.get(f"/api/voyage-dispatch/voyages/{VOYAGE_ID}").json()
        assert voyage["accepted_count"] == 2
        assert voyage["missing_count"] == 1
        voyage_06 = _shift_by_slot({"shifts": voyage["shifts"]}, "06:00")
        voyage_10 = _shift_by_slot({"shifts": voyage["shifts"]}, "10:00")
        voyage_14 = _shift_by_slot({"shifts": voyage["shifts"]}, "14:00")
        assert voyage_06["can_take_task"] is True
        assert voyage_10["can_take_task"] is True
        assert voyage_14["can_take_task"] is False
        assert voyage_14["responsible_person"] == "吴生态"
        assert "重发" in voyage_14["reapply_hint"] or "申请" in voyage_14["reapply_hint"]

        # 协作台核对：三单位的名额与回执
        desk_3 = client.get("/api/voyage-dispatch/units/3/desk").json()
        desk_3_14 = next(item for item in desk_3["shifts"] if item["slot"] == "14:00")
        assert desk_3_14["can_accept"] is True
        assert desk_3_14["responsible_person"] == "吴生态"

        desk_1 = client.get("/api/voyage-dispatch/units/1/desk").json()
        desk_2 = client.get("/api/voyage-dispatch/units/2/desk").json()
        assert desk_1["accepted_count"] == 1
        assert desk_2["accepted_count"] == 1
        assert desk_1["quota"]["quota_used"] == 1
        assert desk_2["quota"]["quota_used"] == 1

        # 14:00 由吴生态所在单位受理，回执可用
        accepted_14 = _accept(shift_14["id"], 3).json()
        assert accepted_14["ok"] is True
        assert accepted_14["entry"]["receipt_no"].startswith("RCPT-")
        assert accepted_14["entry"]["person"] == "吴生态"

        voyage_after = client.get(f"/api/voyage-dispatch/voyages/{VOYAGE_ID}").json()
        assert voyage_after["accepted_count"] == 3
        assert voyage_after["missing_count"] == 0

    def test_voyage_without_batch_returns_hint(self):
        data = client.get(f"/api/voyage-dispatch/voyages/{VOYAGE_ID}").json()
        assert data["batch"] is None
        assert "批量派班" in data["summary"]


class TestReleaseAndRestore:
    def test_release_returns_quota_and_restore_takes_it_again(self):
        batch = _submit(shifts=_three_shifts()).json()["entry"]
        shift = _shift_by_slot(batch, "06:00")
        accepted = _accept(shift["id"], 1).json()
        old_receipt = accepted["entry"]["receipt_no"]

        released = client.post(
            f"/api/voyage-dispatch/shifts/{shift['id']}/release",
            json={"unit_id": 1, "reason": "人员临时不足"},
        ).json()
        assert released["ok"] is True
        assert released["entry"]["status"] == "已释放"
        unit = next(
            item for item in client.get("/api/voyage-dispatch/units").json()["items"]
            if item["unit_id"] == 1
        )
        assert unit["quota_used"] == 0

        restored = client.post(
            f"/api/voyage-dispatch/shifts/{shift['id']}/restore", json={"unit_id": 1}
        ).json()
        assert restored["ok"] is True
        assert restored["entry"]["receipt_no"] != old_receipt
        unit = next(
            item for item in client.get("/api/voyage-dispatch/units").json()["items"]
            if item["unit_id"] == 1
        )
        assert unit["quota_used"] == 1

        # 重复恢复：仍在有效受理，不再扣名额
        again = client.post(
            f"/api/voyage-dispatch/shifts/{shift['id']}/restore", json={"unit_id": 1}
        ).json()
        assert again["ok"] is True
        assert "无需恢复" in again["message"]
        unit = next(
            item for item in client.get("/api/voyage-dispatch/units").json()["items"]
            if item["unit_id"] == 1
        )
        assert unit["quota_used"] == 1

    def test_released_slot_can_be_taken_by_another_unit(self):
        batch = _submit(shifts=[
            {"slot": "06:00", "start": "06:00", "end": "08:00", "person": "张海洋", "unit_id": 1},
            {"slot": "06:00-b", "start": "06:00", "end": "08:00", "person": "周海洋", "unit_id": 2},
        ]).json()["entry"]
        assert _accept(batch["shifts"][0]["id"], 1).json()["ok"] is True
        client.post(f"/api/voyage-dispatch/shifts/{batch['shifts'][0]['id']}/release",
                    json={"unit_id": 1})
        # 释放后同一时段可以由另一单位受理
        second = _accept(batch["shifts"][1]["id"], 2).json()
        assert second["ok"] is True


class TestReapply:
    def test_conflict_shift_can_be_reapplied_with_new_person(self):
        batch = _submit(shifts=_three_shifts()).json()["entry"]
        shift_14 = _shift_by_slot(batch, "14:00")
        client.post("/api/voyage-dispatch/reassignments", json={
            "person": "赵底栖", "start": "14:00", "end": "16:00", "reason": "临时调走",
            "voyage_id": VOYAGE_ID,
        })

        data = client.get(f"/api/voyage-dispatch/shifts/{shift_14['id']}").json()
        assert data["status"] == "冲突"
        assert data["needs_reapply"] if "needs_reapply" in data else True

        reapplied = client.post(
            f"/api/voyage-dispatch/shifts/{shift_14['id']}/reapply",
            json={"person": "吴生态", "reason": "临时改派吴生态"},
        ).json()
        assert reapplied["ok"] is True
        assert reapplied["entry"]["person"] == "吴生态"
        assert reapplied["entry"]["status"] == "待接单"
        assert _accept(shift_14["id"], 3).json()["ok"] is True

    def test_reapply_conflict_shift_without_new_person_stays_blocked(self):
        batch = _submit(shifts=_three_shifts()).json()["entry"]
        shift_14 = _shift_by_slot(batch, "14:00")
        client.post("/api/voyage-dispatch/reassignments", json={
            "person": "赵底栖", "start": "14:00", "end": "16:00", "reason": "临时调走",
            "voyage_id": VOYAGE_ID,
        })
        result = client.post(
            f"/api/voyage-dispatch/shifts/{shift_14['id']}/reapply",
            json={"person": "赵底栖"},
        ).json()
        assert result["ok"] is True
        assert result["entry"]["status"] == "冲突"
        blocked = _accept(shift_14["id"], 3).json()
        assert blocked["ok"] is False

    def test_reapply_rejects_accepted_shift(self):
        batch = _submit(shifts=_three_shifts()).json()["entry"]
        shift_06 = _shift_by_slot(batch, "06:00")
        _accept(shift_06["id"], 1)
        result = client.post(
            f"/api/voyage-dispatch/shifts/{shift_06['id']}/reapply",
            json={"person": "吴生态"},
        ).json()
        assert result["ok"] is False
        assert "先释放" in result["message"]


class TestReceipts:
    def test_receipts_list_and_lookup(self):
        batch = _submit(shifts=_three_shifts()).json()["entry"]
        first = _accept(batch["shifts"][0]["id"], 1).json()["entry"]
        receipt_no = first["receipt_no"]

        listing = client.get("/api/voyage-dispatch/receipts?unit_id=1").json()
        assert listing["total"] == 1
        assert listing["items"][0]["receipt_no"] == receipt_no
        assert listing["items"][0]["quota_charged"] is True

        detail = client.get(f"/api/voyage-dispatch/receipts/{receipt_no}").json()
        assert detail["slot"] == "06:00"
        assert detail["start"] == "06:00" and detail["end"] == "08:00"
        assert detail["unit_id"] == 1

        missing = client.get("/api/voyage-dispatch/receipts/RCPT-99999")
        assert missing.status_code == 404
