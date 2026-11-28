"""水文观测收录与封孔核验业务流程测试。

覆盖任务要求的场景：
- 初见埋深数值 0 的登记与列表查询：0 是有效的地表出水读数，不是缺报。
- 真正没测到的埋深（空白）不能当作地表出水，也不能开立复测单。
- 复测水位不得跳级，复测后开立复测单作为封孔佐证。
- 封孔须先终孔、关联已确认且佐证有效的复测单，回执写明采用读数与下一次复测处置。
- 封孔回包中断后按原申请重试结果一致；更新的签认更正到达时开新轮，旧凭据仍可查。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.store import store

client = TestClient(app)


def _create_borehole(code: str) -> int:
    resp = client.post("/api/borehole_record", json={
        "values": {"钻孔编号": code, "所属项目": "PROJ-0001", "钻孔深度(m)": "30.0"}
    })
    data = resp.json()
    assert data["ok"] is True, data["message"]
    return data["entry"]["id"]


def _create_obs(code: str, first, stable) -> int:
    resp = client.post("/api/groundwater_obs", json={
        "values": {"钻孔编号": code, "初见水位(m)": first, "稳定水位(m)": stable}
    })
    data = resp.json()
    assert data["ok"] is True, data["message"]
    return data["entry"]["id"]


def _action(module: str, entry_id: int, action: str, values: dict | None = None) -> dict:
    payload: dict = {"action": action}
    if values:
        payload["values"] = values
    resp = client.post(f"/api/{module}/{entry_id}/actions", json=payload)
    assert resp.status_code == 200
    return resp.json()


def _confirm_obs(obs_id: int, condition: str) -> dict:
    """班组从水文观测的复测接口办理：先确认记录，再复测水位开单。"""
    r1 = _action("groundwater_obs", obs_id, "确认记录")
    assert r1["ok"] is True, r1["message"]
    r2 = _action("groundwater_obs", obs_id, "复测水位", {"复测条件": condition})
    assert r2["ok"] is True, r2["message"]
    return r2


def _drill_to_final(borehole_id: int) -> None:
    r = _action("borehole_record", borehole_id, "开始钻进")
    assert r["ok"] is True, r["message"]
    r = _action("borehole_record", borehole_id, "确认终孔")
    assert r["ok"] is True, r["message"]


class TestZeroDepthRegistration:
    """初见埋深 0 是地表出水，不是缺报"""

    def test_zero_initial_depth_registers(self):
        obs_id = _create_obs("ZK-T1", 0, 0.5)
        entry = client.get(f"/api/groundwater_obs/{obs_id}").json()
        assert entry["初见水位(m)"] == 0
        assert entry["稳定水位(m)"] == 0.5
        assert entry["status"] == "待观测"

    def test_zero_observation_listed_and_filterable(self):
        _create_obs("ZK-T2", 0, 0.3)
        items = client.get("/api/groundwater_obs", params={"钻孔编号": "ZK-T2"}).json()["items"]
        assert len(items) == 1
        assert items[0]["初见水位(m)"] == 0
        # 观测列表按初见水位 0 过滤能查到地表出水记录
        items = client.get("/api/groundwater_obs", params={"初见水位(m)": "0"}).json()["items"]
        assert any(item["钻孔编号"] == "ZK-T2" for item in items)

    def test_blank_reading_still_rejected(self):
        # 真正没测到的埋深（空白）仍是缺报，不能当作地表出水
        resp = client.post("/api/groundwater_obs", json={
            "values": {"钻孔编号": "ZK-T3", "初见水位(m)": "", "稳定水位(m)": 0.5}
        })
        data = resp.json()
        assert data["ok"] is False
        assert "初见水位(m)" in data["message"]


class TestRetestForm:
    """复测单开立与跳级限制"""

    def test_retest_requires_observed_status(self):
        obs_id = _create_obs("ZK-T4", 0, 0.5)
        result = _action("groundwater_obs", obs_id, "复测水位")
        assert result["ok"] is False
        assert "确认记录" in result["message"]

    def test_retest_opens_surface_outflow_form(self):
        obs_id = _create_obs("ZK-T5", 0, 0.5)
        entry = _confirm_obs(obs_id, "24小时稳定观测")["entry"]
        assert entry["status"] == "已确认"
        forms = entry["复测单列表"]
        assert len(forms) == 1
        form = forms[0]
        assert form["单号"] == "FC-ZK-T5-01"
        assert form["类型"] == "地表出水复测单"
        assert form["复测条件"] == "24小时稳定观测"
        assert form["稳定水位(m)"] == 0.5

    def test_retest_retry_is_idempotent(self):
        obs_id = _create_obs("ZK-T6", 0, 0.4)
        _confirm_obs(obs_id, "24小时稳定观测")
        again = _action("groundwater_obs", obs_id, "复测水位")
        assert again["ok"] is True
        assert len(again["entry"]["复测单列表"]) == 1

    def test_retest_can_correct_reading(self):
        obs_id = _create_obs("ZK-T7", 0, 0.5)
        _action("groundwater_obs", obs_id, "确认记录")
        result = _action("groundwater_obs", obs_id, "复测水位",
                         {"稳定水位(m)": 0.2, "复测条件": "抽水试验后观测"})
        assert result["ok"] is True
        assert result["entry"]["稳定水位(m)"] == 0.2
        assert result["entry"]["复测单列表"][0]["稳定水位(m)"] == 0.2

    def test_unmeasured_reading_cannot_open_form(self):
        # 已观测但读数空白：真正没测到的埋深不能当作地表出水
        rows = store.rows("groundwater_obs")
        new_id = max(int(row.get("id", 0)) for row in rows) + 1
        rows.append({
            "id": new_id, "status": "已观测", "pending": True, "abnormal": False,
            "钻孔编号": "ZK-T8", "初见水位(m)": "", "稳定水位(m)": "",
        })
        result = _action("groundwater_obs", new_id, "复测水位")
        assert result["ok"] is False
        assert "没测到" in result["message"]


class TestSealingCheck:
    """封孔核验：前置条件、佐证要求与回执幂等"""

    def test_seal_requires_final_depth(self):
        borehole_id = _create_borehole("ZK-T9")
        result = _action("borehole_record", borehole_id, "执行封孔")
        assert result["ok"] is False
        assert "未终孔" in result["message"]
        # 待开孔也不能跳级直接终孔
        result = _action("borehole_record", borehole_id, "确认终孔")
        assert result["ok"] is False
        _action("borehole_record", borehole_id, "开始钻进")
        result = _action("borehole_record", borehole_id, "执行封孔")
        assert result["ok"] is False
        assert "未终孔" in result["message"]

    def test_seal_requires_confirmed_retest_form(self):
        borehole_id = _create_borehole("ZK-T10")
        _drill_to_final(borehole_id)
        # 没有任何观测：仍需复测
        result = _action("borehole_record", borehole_id, "执行封孔")
        assert result["ok"] is False
        assert "仍需复测" in result["message"]
        # 已观测但未确认的记录不得跳级通过封孔检查
        obs_id = _create_obs("ZK-T10", 0, 0.5)
        _action("groundwater_obs", obs_id, "确认记录")
        result = _action("borehole_record", borehole_id, "执行封孔")
        assert result["ok"] is False
        assert "仍需复测" in result["message"]
        # 已确认但无复测单（无有效佐证）的观测值不能进入封孔核验结果
        rows = store.rows("groundwater_obs")
        rows.append({
            "id": max(int(row.get("id", 0)) for row in rows) + 1,
            "status": "已确认", "pending": False, "abnormal": False,
            "钻孔编号": "ZK-T10", "初见水位(m)": 0, "稳定水位(m)": 0.6,
        })
        result = _action("borehole_record", borehole_id, "执行封孔")
        assert result["ok"] is False
        assert "仍需复测" in result["message"]
        # 班组从复测接口办理后再提交封孔
        _action("groundwater_obs", obs_id, "复测水位", {"复测条件": "24小时稳定观测"})
        result = _action("borehole_record", borehole_id, "执行封孔")
        assert result["ok"] is True
        receipt = result["entry"]["封孔凭据"]
        assert receipt["钻孔编号"] == "ZK-T10"
        assert receipt["复测单号"] == "FC-ZK-T10-01"
        assert receipt["复测单类型"] == "地表出水复测单"
        assert receipt["稳定水位(m)"] == 0.5

    def test_seal_retry_consistent(self):
        borehole_id = _create_borehole("ZK-T11")
        _drill_to_final(borehole_id)
        _confirm_obs(_create_obs("ZK-T11", 0, 0.5), "24小时稳定观测")
        first = _action("borehole_record", borehole_id, "执行封孔")
        assert first["ok"] is True
        receipt = first["entry"]["封孔凭据"]
        # 回包中断后按原申请重试：不能一次仍需复测、一次已经完成且都有效
        second = _action("borehole_record", borehole_id, "执行封孔")
        assert second["ok"] is True
        assert "沿用原凭据" in second["message"]
        assert second["entry"]["封孔凭据"] == receipt
        assert len(second["entry"]["封孔凭据历史"]) == 1

    def test_old_sealing_receipt_queryable(self):
        # ZK-B1 已办完封孔：旧凭据仍可查原读数和钻孔编号
        entry = client.get("/api/borehole_record/3").json()
        receipt = entry["封孔凭据"]
        assert receipt["钻孔编号"] == "ZK-B1"
        assert receipt["初见水位(m)"] == "0.80"
        assert receipt["稳定水位(m)"] == "0.50"
        # 其观测已标记异常水位、无更新签认单，重试封孔沿用原凭据
        result = _action("borehole_record", 3, "执行封孔")
        assert result["ok"] is True
        assert result["entry"]["封孔凭据"]["凭据编号"] == "FK-ZK-B1-01"

    def test_zk_a2_surface_outflow_sealing_scenario(self):
        """任务主场景：ZK-A2 初见 0 / 稳定 0.5，终孔后封孔；签认更正 0.2 到达后按原申请重试。"""
        zk_a2 = next(row for row in store.rows("borehole_record") if row.get("钻孔编号") == "ZK-A2")
        # 登记初见埋深 0、稳定 0.5（数值 0 不能当作缺报），复测后开立地表出水复测单
        obs1 = _create_obs("ZK-A2", 0, 0.5)
        _confirm_obs(obs1, "24小时稳定观测")
        # 终孔后执行封孔
        assert _action("borehole_record", zk_a2["id"], "确认终孔")["ok"] is True
        first = _action("borehole_record", zk_a2["id"], "执行封孔")
        assert first["ok"] is True
        receipt1 = first["entry"]["封孔凭据"]
        assert receipt1["凭据编号"] == "FK-ZK-A2-01"
        assert receipt1["复测单号"] == "FC-ZK-A2-01"
        assert receipt1["复测单类型"] == "地表出水复测单"
        assert receipt1["稳定水位(m)"] == 0.5
        assert receipt1["处置"] == "本班结清"
        # 已签认的稳定读数更正 0.2 在封孔回执前到达：另一份独立确认的观测，复测条件不同
        obs2 = _create_obs("ZK-A2", 0, 0.2)
        _confirm_obs(obs2, "抽水试验后观测")
        # 按原申请重试：开新一轮封孔，采用最新签认读数
        second = _action("borehole_record", zk_a2["id"], "执行封孔")
        assert second["ok"] is True
        receipt2 = second["entry"]["封孔凭据"]
        assert receipt2["凭据编号"] == "FK-ZK-A2-02"
        assert receipt2["复测单号"] == "FC-ZK-A2-02"
        assert receipt2["复测条件"] == "抽水试验后观测"
        assert receipt2["稳定水位(m)"] == 0.2
        assert "需重做复测" in receipt2["下一次复测"]
        # 回查：旧凭据仍可查原读数和钻孔编号
        history = second["entry"]["封孔凭据历史"]
        assert len(history) == 2
        assert history[0]["钻孔编号"] == "ZK-A2"
        assert history[0]["稳定水位(m)"] == 0.5
        # 再次重试沿用最新凭据，不重复开轮
        third = _action("borehole_record", zk_a2["id"], "执行封孔")
        assert third["entry"]["封孔凭据"]["凭据编号"] == "FK-ZK-A2-02"
        assert len(third["entry"]["封孔凭据历史"]) == 2
        # 回执可回查采用的读数和下一次复测处置
        entry = client.get(f"/api/borehole_record/{zk_a2['id']}").json()
        assert entry["封孔凭据"]["稳定水位(m)"] == 0.2
        assert "需重做复测" in entry["封孔凭据"]["下一次复测"]
