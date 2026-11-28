"""水文观测领域服务：水位登记、确认与复测单开立。

业务要点：
- 初见埋深 0 是有效的地表出水读数，不能当作缺报；空白才表示没测到。
- 复测水位只能从「已观测」办理（不得跳级），办理后开立复测单作为封孔佐证。
- 复测单号按钻孔顺序编号，同一钻孔多份独立确认的观测各自留单。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class GroundwaterObsService(BaseModuleService):
    MODULE = "groundwater_obs"
    ENTITY = "水文记录"
    LIST_FIELDS = ["钻孔编号", "初见水位(m)", "稳定水位(m)", "观测日期", "水温(℃)", "观测人", "水位状态", "备注说明"]
    REQUIRED_FIELDS = ["钻孔编号", "初见水位(m)", "稳定水位(m)"]
    STATUS_ORDER = ["待观测", "已观测", "已确认", "异常水位"]
    ACTION_RULES = {"确认记录": "已观测", "复测水位": "已确认", "标记异常": "异常水位"}
    NEGATIVE_ACTIONS = []
    ACTION_SOURCES = {
        "确认记录": ["待观测"],
        "复测水位": ["已观测"],
        "标记异常": ["待观测", "已观测"],
    }

    @staticmethod
    def is_measured(value: Any) -> bool:
        """读数是否真正测到：空白或非数值都算没测到，0 是有效的地表出水。"""
        if BaseModuleService.is_blank(value):
            return False
        try:
            float(str(value).strip())
        except ValueError:
            return False
        return True

    @classmethod
    def is_surface_outflow(cls, value: Any) -> bool:
        """初见埋深为数值 0 视为地表出水。"""
        return cls.is_measured(value) and float(str(value).strip()) == 0.0

    @staticmethod
    def latest_retest_form(entry: dict[str, Any]) -> dict[str, Any] | None:
        forms = entry.get("复测单列表") or []
        return forms[-1] if forms else None

    @classmethod
    def confirmed_forms_for(cls, borehole_id: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """某钻孔下可进入封孔核验的（复测单, 观测记录）。

        只收录已确认、读数真正测到且已开立复测单（有效佐证）的观测；
        缺失或无有效佐证的观测值不能进入封孔核验结果。
        """
        pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for obs in store.rows(cls.MODULE):
            if obs.get("钻孔编号") != borehole_id or obs.get("status") != "已确认":
                continue
            form = cls.latest_retest_form(obs)
            if form is None:
                continue
            if not (cls.is_measured(obs.get("初见水位(m)")) and cls.is_measured(obs.get("稳定水位(m)"))):
                continue
            pairs.append((form, obs))
        pairs.sort(key=lambda pair: str(pair[0].get("单号", "")))
        return pairs

    def run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action != "复测水位":
            return super().run_action(entry_id, action, values)
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") == "已确认":
            # 重复复测请求（回包中断重试）沿用已开立的复测单，不重复开单。
            form = self.latest_retest_form(entry)
            suffix = f"，沿用复测单{form['单号']}" if form else ""
            return entry, f"{self.ENTITY}已确认{suffix}"
        if entry.get("status") != "已观测":
            return None, f"{self.ENTITY}当前状态「{entry.get('status')}」，需先确认记录再复测水位"

        values = values or {}
        # 复测可更正读数：数值 0 是有效的地表出水读数，空白表示没测到。
        for field in ("初见水位(m)", "稳定水位(m)"):
            if field in values and not self.is_blank(values.get(field)):
                entry[field] = values[field]
        if not (self.is_measured(entry.get("初见水位(m)")) and self.is_measured(entry.get("稳定水位(m)"))):
            return None, "复测读数缺失，真正没测到的埋深不能当作地表出水，不能开立复测单"

        condition = str(values.get("复测条件") or "").strip() or "24小时稳定观测"
        borehole_id = str(entry.get("钻孔编号", ""))
        seq = sum(
            len(row.get("复测单列表") or [])
            for row in store.rows(self.MODULE)
            if row.get("钻孔编号") == borehole_id
        ) + 1
        form = {
            "单号": f"FC-{borehole_id}-{seq:02d}",
            "类型": "地表出水复测单" if self.is_surface_outflow(entry.get("初见水位(m)")) else "水位复测单",
            "复测条件": condition,
            "初见水位(m)": entry.get("初见水位(m)"),
            "稳定水位(m)": entry.get("稳定水位(m)"),
            "观测人": entry.get("观测人") or values.get("观测人") or "",
            "签认时间": datetime.now().isoformat(timespec="seconds"),
        }
        entry.setdefault("复测单列表", []).append(form)
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, f"{self.ENTITY}已复测水位，开立{form['类型']}{form['单号']}"
