"""钻孔记录领域服务：钻进、终孔与封孔核验。

封孔业务要点：
- 执行封孔须先终孔（不得跳级），并关联本钻孔已确认的地表出水复测单。
- 缺失或无有效佐证的观测值不能进入封孔核验结果。
- 封孔回执（凭据）写明本轮采用的观测读数、复测条件和下一次复测处置。
- 回包中断后按原申请重试，沿用原凭据，结果前后一致。
- 更新的签认复测单到达时开新一轮封孔，旧凭据留档仍可查原读数和钻孔编号。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.groundwater_obs import GroundwaterObsService
from app.store import store


class BoreholeRecordService(BaseModuleService):
    MODULE = "borehole_record"
    ENTITY = "钻孔档案"
    LIST_FIELDS = ["钻孔编号", "所属项目", "钻孔深度(m)", "孔口标高(m)", "地下水水位(m)", "钻探日期", "钻机型号", "备注说明"]
    REQUIRED_FIELDS = ["钻孔编号", "所属项目", "钻孔深度(m)"]
    STATUS_ORDER = ["待开孔", "钻进中", "已终孔", "已封孔"]
    ACTION_RULES = {"开始钻进": "钻进中", "确认终孔": "已终孔", "执行封孔": "已封孔"}
    NEGATIVE_ACTIONS = []
    ACTION_SOURCES = {
        "开始钻进": ["待开孔"],
        "确认终孔": ["钻进中"],
    }

    @staticmethod
    def _receipt_summary(receipt: dict[str, Any]) -> str:
        return (
            f"回执{receipt['凭据编号']}：采用{receipt['复测单类型']}{receipt['复测单号']}"
            f"（初见{receipt['初见水位(m)']}m，稳定{receipt['稳定水位(m)']}m），{receipt['处置']}"
        )

    def run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action != "执行封孔":
            return super().run_action(entry_id, action, values)
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        borehole_id = str(entry.get("钻孔编号", ""))
        current = entry.get("封孔凭据")
        candidates = GroundwaterObsService.confirmed_forms_for(borehole_id)

        if entry.get("status") == "已封孔" and current:
            adopted = str(current.get("复测单号", ""))
            newer = [form for form, _ in candidates if str(form.get("单号", "")) > adopted]
            if not newer:
                # 按原申请重试：没有更新的签认复测单，沿用原凭据，结果前后一致。
                return entry, f"封孔回执沿用原凭据，{self._receipt_summary(current)}"
            # 已签认的更正在回执前到达：开新一轮封孔，旧凭据留档可查。
            receipt = self._issue_receipt(entry, candidates)
            old = current["凭据编号"]
            return entry, (
                f"封孔回执更新：原凭据{old}已留档，新{self._receipt_summary(receipt)}"
            )

        if entry.get("status") != "已终孔":
            return None, f"{self.ENTITY}当前状态「{entry.get('status')}」，未终孔不能执行封孔"
        if not candidates:
            return None, "封孔检查未通过：缺少已确认且佐证有效的观测，仍需复测后再提交封孔"

        receipt = self._issue_receipt(entry, candidates)
        return entry, f"封孔完成，{self._receipt_summary(receipt)}"

    def _issue_receipt(
        self,
        entry: dict[str, Any],
        candidates: list[tuple[dict[str, Any], dict[str, Any]]],
    ) -> dict[str, Any]:
        """按最新签认的复测单开立封孔凭据并落档，旧凭据保留在凭据历史里。"""
        form, obs = candidates[-1]
        others = [
            other for other, _ in candidates[:-1]
            if str(other.get("稳定水位(m)")) != str(form.get("稳定水位(m)"))
        ]
        if others:
            conflict = others[-1]
            next_retest = (
                f"需重做复测核对：{conflict['单号']}签认稳定{conflict['稳定水位(m)']}m"
                f"与本凭据不一致，下次复测按{form['单号']}的复测条件核对"
            )
        else:
            next_retest = "无需重做复测，本班结清"
        history = entry.setdefault("封孔凭据历史", [])
        receipt = {
            "凭据编号": f"FK-{entry.get('钻孔编号', '')}-{len(history) + 1:02d}",
            "钻孔编号": entry.get("钻孔编号", ""),
            "采用观测ID": obs.get("id"),
            "复测单号": form["单号"],
            "复测单类型": form["类型"],
            "复测条件": form["复测条件"],
            "初见水位(m)": obs.get("初见水位(m)"),
            "稳定水位(m)": obs.get("稳定水位(m)"),
            "处置": "本班结清",
            "下一次复测": next_retest,
            "签认时间": datetime.now().isoformat(timespec="seconds"),
        }
        history.append(receipt)
        entry["封孔凭据"] = receipt
        entry["status"] = "已封孔"
        entry["pending"] = False
        entry["abnormal"] = False
        return receipt
