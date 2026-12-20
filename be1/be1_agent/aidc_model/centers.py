"""Virtual tenant data centers. All shared assumptions come from the AIDC model."""
from dataclasses import dataclass
from . import params as P
from .excel_funcs import excel_roundup
from .center_costs import cost_assumptions


def modeled_pue(it_block_kw: float, load_block_kw: float, month: int, dlc: bool) -> float:
    base = max(P.PUE_I52, load_block_kw)
    air = 1 + it_block_kw * 0.035 / base + (0.344 * P.PUE_MONTH_WEIGHT[month - 1]) * (1 - 0.22 * base / it_block_kw)
    return max(1.0, air - P.DLC_PUE_REDUCTION) if dlc else air


@dataclass(frozen=True)
class VirtualCenter:
    id: str
    name: str
    cooling: str
    it_mw: int = 33
    utility_mw: int = 50

    @property
    def gpu_systems(self):
        return tuple(g for g in P.GPU_SYSTEMS if g.cooling == self.cooling)

    def max_system_count(self, gpu, storage_tier: int) -> int:
        """Upper bound for a single GPU model, not live inventory."""
        _, nw, storage = P.STORAGE_TIERS[storage_tier - 1]
        capacity = self.it_mw * 1000 * P.MODEL_ASSUMPTION_UTILIZATION
        n = int(capacity / (gpu.it_kw * (1 + nw + storage)))
        while (excel_roundup(n * gpu.it_kw)
               + excel_roundup(n * gpu.it_kw * nw)
               + excel_roundup(n * gpu.it_kw * storage)) > capacity:
            n -= 1
        return n

    def public(self) -> dict:
        dlc = self.cooling == P.DLC
        mult = self.utility_mw / 50
        load_kw = (self.it_mw * 1000 * P.MODEL_ASSUMPTION_UTILIZATION * P.IT_LOAD_RATIO + P.OFFICE_KW) / mult
        monthly_pue = [modeled_pue(self.it_mw * 1000 / mult, load_kw, month, dlc) for month in range(1,13)]
        return {
            "id": self.id, "name": self.name, "isVirtual": True,
            "cooling": self.cooling, "utilityMw": self.utility_mw,
            "itCapacityMw": self.it_mw,
            "designPue": round(self.utility_mw / self.it_mw, 4),
            "estimatedOperatingPue": {
                "monthly": [round(p, 4) for p in monthly_pue],
                "annual": round(sum(p*d for p,d in zip(monthly_pue,P.ELEC_DAYS_NO_LEAP))/sum(P.ELEC_DAYS_NO_LEAP), 4),
                "min": round(min(monthly_pue), 4), "max": round(max(monthly_pue), 4),
            },
            "allocationRatio": P.MODEL_ASSUMPTION_UTILIZATION,
            "itLoadRatio": P.IT_LOAD_RATIO,
            "monthlyPueReduction": P.DLC_PUE_REDUCTION if dlc else 0,
            "buildingCostKrwPerItMw": P.DC_BUILD["per_mw"],
            "fitoutCostKrwPerItMw": P.FITOUT["per_mw"],
            "liquidCoolingCostKrwPerItMw": P.DLC_BUILD["per_mw"] if dlc else 0,
            "liquidCoolingAnnualMaintenanceRate": round(sum(s*r for s,r in P.DLC_MAINT_PARTS), 6) if dlc else 0,
            "gpuDepreciationYears": P.GPU_DEP_YEARS,
            "fxKrwPerUsd": P.MODEL_ASSUMPTION_FX,
            "annualEscalationRate": P.ANNUAL_ESCALATION,
            "insuranceEscalationRate": 0, "taxEscalationRate": 0,
            "diaMonthlyKrwPerGbps": P.DIA_PER_GBPS_MONTHLY,
            "costAssumptions": cost_assumptions(dlc),
            "costAssumptionNote": "기준 Excel 모델 추정값 (실시간 요금 아님). 두 센터의 냉각용수 산식은 동일하며 액체냉각은 PUE·별도 구축 및 유지비에 반영됩니다.",
            "gpuSystems": [
                {"id": g.index, "name": g.name, "unit": g.unit,
                 "itKw": g.it_kw, "priceUsd": g.price_usd,
                 "storagePricesUsd": list(g.storage_price_usd),
                 "maxSystemCountByTier": {str(t): self.max_system_count(g, t) for t in (1,2,3)}}
                for g in self.gpu_systems
            ],
            "storageTiers": [
                {"id": i, "name": label, "networkPowerRatio": nw, "storagePowerRatio": storage}
                for i, (label, nw, storage) in enumerate(P.STORAGE_TIERS, 1)
            ],
        }


CENTERS = {
    "A": VirtualCenter("A", "A센터 (공기냉각)", P.AIR),
    "B": VirtualCenter("B", "B센터 (액체냉각)", P.DLC),
}
