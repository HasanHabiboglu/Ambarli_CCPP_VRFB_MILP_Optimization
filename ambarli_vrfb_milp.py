"""
Ambarli combined-cycle + VRFB storage MILP model.

Bu dosya iki senaryoyu ayni matematiksel model uzerinden cozer:
1) ENERJI_DEPOLAMASIZ: izin verilen maksimum depolama 0 MWh ve 0 MW.
2) ENERJI_DEPOLAMALI: VRFB enerji ve guc modulleri optimizasyonla secilir.
3) ENERJI_DEPOLAMALI_BREAKEVEN: depolama baz maliyeti aranir.

Gerekli paket:
    pip install pulp

Calistirma ornekleri:
    python ambarli_vrfb_milp.py --scenario ENERJI_DEPOLAMASIZ
    python ambarli_vrfb_milp.py --scenario ENERJI_DEPOLAMALI
    python ambarli_vrfb_milp.py --scenario GAP_TARAMA --threads 8 --solver-msg

Colab/Jupyter kullanimi:
    from ambarli_vrfb_milp import run_scenario, list_scenarios
    list_scenarios()
    run_scenario("depolamasiz", show_params=True)
    run_scenario("depolamali", show_params=True)
    run_scenario("break_even", no_storage_objective_tl=249409947.2512)

Not: DEFAULT_DEMAND_MW kullanicinin verdigi 96 saatlik talep cizelgesidir.
"""

from __future__ import annotations

import argparse
import csv
import math
import time
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape


# =============================================================================
# 1) DUZENLENEBILIR PARAMETRELER
# =============================================================================

# Senaryo isimleri. Depolamasiz senaryoda Ecap <= 0 ve Pcap <= 0 zorlanir.
ENERJI_DEPOLAMASIZ = "ENERJI_DEPOLAMASIZ"
ENERJI_DEPOLAMALI = "ENERJI_DEPOLAMALI"
ENERJI_DEPOLAMALI_BREAKEVEN = "ENERJI_DEPOLAMALI_BREAKEVEN"
KARSILASTIR = "KARSILASTIR"
GAP_TARAMA = "GAP_TARAMA"

SCENARIO_DESCRIPTIONS = {
    "depolamasiz": "VRFB yok; Ecap, Pcap, charge, discharge ve SOC sifira zorlanir.",
    "depolamali": "VRFB kurulumu serbest; model enerji/guc modullerini ekonomikse secer.",
    "break_even": "VRFB baz maliyetini arayarak depolamali cozumun depolamasiz referansa esit oldugu noktayi bulur.",
    "karsilastir": "Once depolamasiz cozer, sonra depolamali modeli bu maliyetten daha pahali cozum kabul etmeyecek sekilde cozer.",
    "gap_tarama": "Gap_rel degerlerini azaltarak once depolamali, sonra depolamasiz cozer ve her cozum icin Excel kaydeder.",
}

SCENARIO_ALIASES = {
    "depolamasiz": "depolamasiz",
    "no_storage": "depolamasiz",
    "without_storage": "depolamasiz",
    "enerji_depolamasiz": "depolamasiz",
    ENERJI_DEPOLAMASIZ.lower(): "depolamasiz",
    "depolamali": "depolamali",
    "storage": "depolamali",
    "with_storage": "depolamali",
    "enerji_depolamali": "depolamali",
    ENERJI_DEPOLAMALI.lower(): "depolamali",
    "break_even": "break_even",
    "breakeven": "break_even",
    "depolamali_break_even": "break_even",
    "enerji_depolamali_breakeven": "break_even",
    ENERJI_DEPOLAMALI_BREAKEVEN.lower(): "break_even",
    "karsilastir": "karsilastir",
    "compare": "karsilastir",
    "comparison": "karsilastir",
    "storage_comparison": "karsilastir",
    KARSILASTIR.lower(): "karsilastir",
    "gap_tarama": "gap_tarama",
    "gap_sweep": "gap_tarama",
    "gap_rel_sweep": "gap_tarama",
    GAP_TARAMA.lower(): "gap_tarama",
}

# Zaman ufku: prompt dokumaninda 4 gun x 24 saat olarak tanimlandi.
SIMULATION_DAYS = 4
HOURS_PER_DAY = 24
DELTA_T_H = 1.0

# Talep verisi, MW. Kullanicinin verdigi gorseldeki 96 saatlik cizelgedir.
# Liste sirasi saat 0, 1, 2, ... 95 seklindedir.
DEFAULT_DEMAND_MW = [
    734.445,
    734.445,
    733.935,
    734.745,
    734.640,
    731.970,
    731.370,
    824.895,
    975.270,
    1184.835,
    1186.845,
    1187.250,
    1188.465,
    1190.115,
    1190.685,
    1189.350,
    1188.255,
    771.570,
    1187.580,
    769.620,
    1186.770,
    1186.575,
    1185.810,
    1184.880,
    1184.310,
    1183.080,
    1181.790,
    766.800,
    732.495,
    733.455,
    733.440,
    733.380,
    929.145,
    1167.210,
    794.865,
    1167.435,
    1162.950,
    1160.880,
    1155.345,
    1147.530,
    1123.215,
    1112.520,
    1141.395,
    735.855,
    1132.125,
    1149.240,
    917.190,
    736.230,
    732.495,
    732.900,
    733.440,
    732.915,
    732.675,
    732.585,
    732.720,
    733.920,
    911.775,
    1147.425,
    1151.535,
    1155.855,
    1022.580,
    819.075,
    1122.630,
    1124.655,
    1125.990,
    1129.950,
    1137.885,
    759.720,
    1177.785,
    1182.045,
    1182.360,
    1181.475,
    1182.030,
    1177.935,
    742.680,
    730.125,
    732.060,
    732.825,
    731.985,
    731.805,
    1013.940,
    1187.580,
    1045.920,
    1193.670,
    1194.435,
    1194.150,
    1193.490,
    1193.985,
    1195.335,
    1196.985,
    1198.815,
    776.595,
    1203.135,
    1203.885,
    1201.995,
    1200.705,
]
OVERPRODUCTION_MARGIN = 0.01

# Santral yapisi: Ambarli icin 3 blok, her blokta 2 GT ve 1 ST.
N_BLOCKS = 3
GT_PER_BLOCK = 2
SYMMETRY_BREAKING = True

# CBC ile hizli cozum icin varsayilan cycling katmani sade tutulur.
# False: rampa maliyeti tek MED katsayisi ile, start maliyeti tek WARM
# event maliyeti ile hesaplanir. Unit bazli dispatch ve ST readiness ayni kalir.
# True: FAS/MED/SLO ve HOT/WARM/COLD secim binary'leri acilir; daha detayli ama
# CBC icin belirgin sekilde daha zordur.
DETAILED_CYCLING_MODES = True
FAST_RAMP_COST_MODE = "MED"
FAST_START_COST_MODE = "WARM"

# Charge/discharge ayni saatte olmasin diye ek binary kullanmak cozum suresini
# artirir. Verim kaybi ve degradation maliyeti nedeniyle optimumda zaten ayni
# saatte charge-discharge beklenmez; bu nedenle varsayilan kapali.
PREVENT_SIMULTANEOUS_STORAGE_BINARY = False

# GT parca-parca dogrusal yakit modeli.
# "GT verim revizyon.docx" dokumanindaki egri kullanilir:
# 40%-100% yuk araliginda, 10 puanlik 6 incremental segment.
GT_P_MAX_MW = 138.80
GT_P_MIN_MW = 55.52
GT_FUEL_MIN_MWTH = 245.8355349
GT_SEGMENT_WIDTHS_MW = [13.88, 13.88, 13.88, 13.88, 13.88, 13.88]
GT_SEGMENT_HEAT_RATES = [
    1.6604525504,
    1.7047312850,
    2.0146824278,
    2.3246335705,
    2.6345847133,
    2.9445358560,
]
GT_NOMINAL_FUEL_MWTH = 430.2121861
GT_NOMINAL_EFFICIENCY = 0.3226314932

# ST modeli. Promptta aktif guc icin 170 MW kullanilmasi onerildi.
# ST_P_MIN_MW varsayilan olarak 0 birakildi; cunku prompttaki sade ST modeli
# 0 <= P_ST <= P_ST,max * steam_index seklindedir ve start saatinde 42.5 MW
# cap uygulanir. Istersen minimum teknik ST yukunu buradan ekleyebilirsin.
ST_P_MAX_MW = 170.0
ST_P_MIN_MW = 0.0
ST_START_CAP_RATIO = 0.25
ST_START_CAP_MW = ST_START_CAP_RATIO * ST_P_MAX_MW
ST_READINESS_MAX_H = 4.0
ST_READINESS_REQUIRED_H = 4.0
ST_STEAM_HOLD_MIN = 0.35
ST_CHEMISTRY_MIN = 16.0 / (462.0 / 3.6)
ST_COOL_LOSS_H_PER_H = 0.5
GT_STEAM_THRESHOLD_MW = 0.50 * GT_P_MAX_MW

# GT start sicaklik siniflari. Prompt: hot yaklasik 8 saat, warm yaklasik
# 48 saat, cold daha uzun bekleme sonrasi.
HOT_START_MAX_OFF_H = 8.0
WARM_START_MAX_OFF_H = 48.0

# Horizon baslangicinda GT'ler isletmede, ST'ler ise warm ama offline kabul
# edilir. ST readiness dolu oldugu icin bu, "soguk baslangic" degil; fakat ST
# elektrik uretimine ancak model start karari verirse gecer.
INITIAL_GT_ON = 1
INITIAL_GT_POWER_MW = GT_P_MAX_MW
INITIAL_GT_OFF_H = 0.0
INITIAL_ST_ON = 0
INITIAL_ST_POWER_MW = 0.0
INITIAL_ST_READINESS_H = ST_READINESS_REQUIRED_H

# Rampa proxy modeli. Makaledeki en hizli rampa 12 MW/dk. Saatlik veriden
# proxy rampayi uretmek icin, GT'nin dispatchable araligi 12 MW/dk'ya kalibre
# edildi: (Pmax - Pmin) / 12.
RAMP_PROXY_DIVISOR_MIN = (GT_P_MAX_MW - GT_P_MIN_MW) / 12.0
RAMP_MODES = ["SLO", "MED", "FAS"]
RAMP_MODE_LIMITS_MW_PER_MIN = {
    "SLO": (0.0, 6.0),
    "MED": (6.0, 9.0),
    # Saatlik veriden uretilen proxy rampalarda 12 MW/dk ustu degerler
    # gorulebilir. Bunlari infeasible yapmak yerine en pahali FAS moduna
    # siniflandiriyoruz.
    "FAS": (9.0, 1.0e6),
}
RAMP_COST_EUR_PER_MW = {
    "SLO": 0.22,
    "MED": 1.30,
    "FAS": 4.35,
}

# Start-up / shut-down fatigue maliyetleri. Burada baseline (BL) maliyetleri
# kullanildi. Event bazli kullanimda prompttaki Ambarli blok olcegi katsayisi
# 450/400 = 1.125 uygulanir.
CYCLING_EVENT_SCALE = 450.0 / 400.0
START_MODES = ["HOT", "WARM", "COLD"]
GT_START_COST_EUR = {
    "HOT": 12_590.0 * CYCLING_EVENT_SCALE,
    "WARM": 15_925.0 * CYCLING_EVENT_SCALE,
    "COLD": 18_425.0 * CYCLING_EVENT_SCALE,
}
GT_SHUTDOWN_COST_EUR = 3_365.0 * CYCLING_EVENT_SCALE

# Gaz yakiti. BOTAS 4 Nisan 2026 tarifesinde elektrik uretimi amacli kullanim
# 18 TL/Sm3 olarak alindi. Prompttaki alt isil deger: 9155 kcal/Sm3.
BOTAS_GAS_PRICE_TL_PER_SM3 = 18.0
BOTAS_GAS_PRICE_TL_PER_1000_SM3 = BOTAS_GAS_PRICE_TL_PER_SM3 * 1000.0
GAS_LHV_KCAL_PER_SM3 = 9155.0
KCAL_TO_MWH = 4184.0 / 3.6e9
GAS_LHV_MWH_PER_1000_SM3 = GAS_LHV_KCAL_PER_SM3 * KCAL_TO_MWH * 1000.0

# Para birimi donusumleri. Butun amac fonksiyonu TL'ye cevrilir.
# 28.04.2026 icin duzenlenebilir varsayilanlar.
USD_TO_TL = 45.05
EUR_TO_TL = 52.68

# VRFB yatirim ve isletme parametreleri.
# Baz depolama maliyeti USD/kWh ise:
# kapasite katsayisi = baz maliyet * 0.39 USD/kWh
# guc katsayisi = baz maliyet * 0.61 * 4 USD/kW
VRFB_BASE_COST_USD_PER_KWH = 280.0
VRFB_COST_USD_PER_KWH = VRFB_BASE_COST_USD_PER_KWH * 0.39
VRFB_COST_USD_PER_KW = VRFB_BASE_COST_USD_PER_KWH * 0.61 * 4.0
VRFB_ENERGY_MODULE_MWH = 10.0
VRFB_POWER_MODULE_MW = 1.0
VRFB_ROUND_TRIP_EFFICIENCY = 0.80
VRFB_LIFE_YEARS = 20.0
VRFB_LIFE_CYCLES = 10_000.0
VRFB_MAX_IMPLIED_LIFE_YEARS = 30.0
SOC_INITIAL_FINAL_RATIO = 0.50

# Depolamali senaryoda izin verilen maksimum sistem boyutu. Bunlar katalog
# ust sinirlari gibi dusunulebilir; farkli kapasite araliklarini denemek icin
# degistirilebilir. Depolamasiz senaryo asagida otomatik olarak 0/0 yapilir.
MAX_STORAGE_ENERGY_MWH_WITH_STORAGE = 300.0
MAX_STORAGE_POWER_MW_WITH_STORAGE = 90.0


PARAMETER_EXPLANATIONS = {
    "DEFAULT_DEMAND_MW": "Saatlik elektrik talebi [MW]. Kullanicinin verdigi gorseldeki 96 saatlik cizelge atanmistir.",
    "OVERPRODUCTION_MARGIN": "Talebin uzerinde izin verilen maksimum uretim orani. 0.01 = %1.",
    "N_BLOCKS": "Santraldeki kombine cevrim blok sayisi.",
    "GT_PER_BLOCK": "Her bloktaki gaz turbini sayisi.",
    "SYMMETRY_BREAKING": "Ozdes GT/blok etiketlerinden kaynaklanan cozum simetrisini azaltan kisitlari acar.",
    "DETAILED_CYCLING_MODES": "False ise hizli MILP icin rampa/start mode binary'leri kapatilir; True ise detayli mode secimi acilir.",
    "FAST_RAMP_COST_MODE / FAST_START_COST_MODE": "Hizli MILP modunda kullanilan temsilci rampa ve start maliyeti modu.",
    "PREVENT_SIMULTANEOUS_STORAGE_BINARY": "True ise charge/discharge ayni saat yasagi binary ile kurulur; False ise cozum hizlanir.",
    "GT_P_MIN_MW / GT_P_MAX_MW": "Bir GT'nin minimum ve maksimum elektrik gucu [MW]. GT verim revizyonuna gore minimum yuk %40 = 55.52 MW.",
    "GT_FUEL_MIN_MWTH": "GT minimum yukteyken yakit isil girdisi [MWth]. Revize egride %40 yuk icin 245.8355349 MWth.",
    "GT_SEGMENT_WIDTHS_MW": "GT parca-parca dogrusal verim/yakit egri segment genislikleri [MW].",
    "GT_SEGMENT_HEAT_RATES": "Her ek MW elektrik icin marjinal yakit girdisi [MWth/MW].",
    "ST_P_MAX_MW": "Bir bloktaki ST aktif guc ust siniri [MW].",
    "ST_READINESS_REQUIRED_H": "ST start icin gereken esdeger tam-yuk hazirlik saati.",
    "INITIAL_ST_READINESS_H": "Her ST'nin horizon basindaki readiness seviyesi [h]. Varsayilan 4 h; ST'ler warm ama offline baslar.",
    "ST_STEAM_HOLD_MIN": "ST online kalabilsin diye gereken minimum normalize buhar indeksi.",
    "RAMP_PROXY_DIVISOR_MIN": "Saatlik MW degisimini MW/dk proxy rampaya cevirmek icin bolen katsayi.",
    "RAMP_COST_EUR_PER_MW": "FAS/MED/SLO rampa modlarinin yakit-disi fatigue maliyeti [EUR/MW].",
    "GT_START_COST_EUR": "GT start event maliyetleri [EUR/event], baseline ve Ambarli event olcegiyle.",
    "GT_SHUTDOWN_COST_EUR": "GT shutdown event maliyeti [EUR/event], baseline ve Ambarli event olcegiyle.",
    "BOTAS_GAS_PRICE_TL_PER_SM3": "Elektrik uretimi amacli dogal gaz fiyati [TL/Sm3].",
    "GAS_LHV_MWH_PER_1000_SM3": "1000 Sm3 dogal gaz alt isil degeri [MWhth/1000 Sm3].",
    "USD_TO_TL / EUR_TO_TL": "Yatirim USD ve cycling EUR maliyetlerini TL amac fonksiyonuna cevirmek icin kur varsayimlari.",
    "VRFB_BASE_COST_USD_PER_KWH": "Break-even aramasinda degistirilen baz depolama maliyeti [USD/kWh].",
    "VRFB_COST_USD_PER_KWH / VRFB_COST_USD_PER_KW": "VRFB enerji ve guc yatirim katsayilari.",
    "VRFB_ROUND_TRIP_EFFICIENCY": "Depodan sebekeye verilen enerjide uygulanan round-trip verim.",
    "VRFB_LIFE_YEARS / VRFB_LIFE_CYCLES": "VRFB omru. 20 yil ve 10,000 cycle varsayimi 4 gun icin 5.4795 cycle hakki verir.",
    "VRFB_MAX_IMPLIED_LIFE_YEARS": "Cycle kullanimi cok dusuk olsa bile implied life years en fazla 30 yil kabul edilir.",
    "SOC_INITIAL_FINAL_RATIO": "Ilk ve son SOC'nin kapasiteye orani.",
}


@dataclass
class ModelParameters:
    """MILP modelinde kullanilan tum ana parametreleri tek yerde toplar."""

    scenario: str = ENERJI_DEPOLAMALI
    demand_mw: list[float] = field(default_factory=lambda: list(DEFAULT_DEMAND_MW))
    delta_t_h: float = DELTA_T_H
    overproduction_margin: float = OVERPRODUCTION_MARGIN
    n_blocks: int = N_BLOCKS
    gt_per_block: int = GT_PER_BLOCK
    symmetry_breaking: bool = SYMMETRY_BREAKING
    detailed_cycling_modes: bool = DETAILED_CYCLING_MODES
    fast_ramp_cost_mode: str = FAST_RAMP_COST_MODE
    fast_start_cost_mode: str = FAST_START_COST_MODE
    prevent_simultaneous_storage_binary: bool = PREVENT_SIMULTANEOUS_STORAGE_BINARY

    gt_p_min_mw: float = GT_P_MIN_MW
    gt_p_max_mw: float = GT_P_MAX_MW
    gt_fuel_min_mwth: float = GT_FUEL_MIN_MWTH
    gt_segment_widths_mw: list[float] = field(default_factory=lambda: list(GT_SEGMENT_WIDTHS_MW))
    gt_segment_heat_rates: list[float] = field(default_factory=lambda: list(GT_SEGMENT_HEAT_RATES))
    gt_nominal_fuel_mwth: float = GT_NOMINAL_FUEL_MWTH

    st_p_min_mw: float = ST_P_MIN_MW
    st_p_max_mw: float = ST_P_MAX_MW
    st_start_cap_mw: float = ST_START_CAP_MW
    st_readiness_max_h: float = ST_READINESS_MAX_H
    st_readiness_required_h: float = ST_READINESS_REQUIRED_H
    st_steam_hold_min: float = ST_STEAM_HOLD_MIN
    st_chemistry_min: float = ST_CHEMISTRY_MIN
    st_cool_loss_h_per_h: float = ST_COOL_LOSS_H_PER_H
    gt_steam_threshold_mw: float = GT_STEAM_THRESHOLD_MW

    hot_start_max_off_h: float = HOT_START_MAX_OFF_H
    warm_start_max_off_h: float = WARM_START_MAX_OFF_H
    initial_gt_on: int = INITIAL_GT_ON
    initial_gt_power_mw: float = INITIAL_GT_POWER_MW
    initial_gt_off_h: float = INITIAL_GT_OFF_H
    initial_st_on: int = INITIAL_ST_ON
    initial_st_power_mw: float = INITIAL_ST_POWER_MW
    initial_st_readiness_h: float = INITIAL_ST_READINESS_H

    ramp_proxy_divisor_min: float = RAMP_PROXY_DIVISOR_MIN
    ramp_mode_limits_mw_per_min: dict[str, tuple[float, float]] = field(
        default_factory=lambda: dict(RAMP_MODE_LIMITS_MW_PER_MIN)
    )
    ramp_cost_eur_per_mw: dict[str, float] = field(default_factory=lambda: dict(RAMP_COST_EUR_PER_MW))
    gt_start_cost_eur: dict[str, float] = field(default_factory=lambda: dict(GT_START_COST_EUR))
    gt_shutdown_cost_eur: float = GT_SHUTDOWN_COST_EUR

    gas_price_tl_per_1000_sm3: float = BOTAS_GAS_PRICE_TL_PER_1000_SM3
    gas_lhv_mwh_per_1000_sm3: float = GAS_LHV_MWH_PER_1000_SM3
    usd_to_tl: float = USD_TO_TL
    eur_to_tl: float = EUR_TO_TL

    vrfb_base_cost_usd_per_kwh: float = VRFB_BASE_COST_USD_PER_KWH
    vrfb_cost_usd_per_kwh: float = VRFB_COST_USD_PER_KWH
    vrfb_cost_usd_per_kw: float = VRFB_COST_USD_PER_KW
    vrfb_energy_module_mwh: float = VRFB_ENERGY_MODULE_MWH
    vrfb_power_module_mw: float = VRFB_POWER_MODULE_MW
    vrfb_round_trip_efficiency: float = VRFB_ROUND_TRIP_EFFICIENCY
    vrfb_life_years: float = VRFB_LIFE_YEARS
    vrfb_life_cycles: float = VRFB_LIFE_CYCLES
    vrfb_max_implied_life_years: float = VRFB_MAX_IMPLIED_LIFE_YEARS
    soc_initial_final_ratio: float = SOC_INITIAL_FINAL_RATIO
    max_storage_energy_mwh_with_storage: float = MAX_STORAGE_ENERGY_MWH_WITH_STORAGE
    max_storage_power_mw_with_storage: float = MAX_STORAGE_POWER_MW_WITH_STORAGE
    objective_upper_bound_tl: float | None = None
    objective_upper_bound_tolerance_tl: float = 1.0
    require_storage: bool = False

    def horizon_days(self) -> float:
        return len(self.demand_mw) * self.delta_t_h / 24.0

    def storage_limits(self) -> tuple[float, float]:
        if self.scenario == ENERJI_DEPOLAMASIZ:
            return 0.0, 0.0
        if self.scenario in {ENERJI_DEPOLAMALI, ENERJI_DEPOLAMALI_BREAKEVEN}:
            return self.max_storage_energy_mwh_with_storage, self.max_storage_power_mw_with_storage
        raise ValueError(f"Bilinmeyen senaryo: {self.scenario}")

    def validate(self) -> None:
        if len(self.demand_mw) != SIMULATION_DAYS * HOURS_PER_DAY:
            raise ValueError("Bu tez senaryosu icin demand_mw listesi 96 saatlik olmalidir.")
        if len(self.gt_segment_widths_mw) != len(self.gt_segment_heat_rates):
            raise ValueError("GT segment genisligi ve heat-rate listeleri ayni uzunlukta olmali.")
        if self.gt_p_min_mw + sum(self.gt_segment_widths_mw) > self.gt_p_max_mw + 1e-6:
            raise ValueError("GT segmentleri Pmax'i asiyor.")
        if self.scenario not in {ENERJI_DEPOLAMASIZ, ENERJI_DEPOLAMALI, ENERJI_DEPOLAMALI_BREAKEVEN}:
            raise ValueError(
                f"Senaryo {ENERJI_DEPOLAMASIZ}, {ENERJI_DEPOLAMALI} veya {ENERJI_DEPOLAMALI_BREAKEVEN} olmali."
            )


def print_parameter_explanations(params: ModelParameters) -> None:
    """Parametreleri ve anlamlarini ekrana yazdirir."""

    print("\n=== Duzenlenebilir parametre ozeti ===")
    print(f"Senaryo: {params.scenario}")
    print(f"Saat sayisi: {len(params.demand_mw)}")
    print(f"Talep ilk 24 saat [MW]: {params.demand_mw[:24]}")
    print(f"Depolama ust sinirlari [MWh, MW]: {params.storage_limits()}")
    print(f"BOTAS gaz fiyati [TL/1000 Sm3]: {params.gas_price_tl_per_1000_sm3:,.2f}")
    print(f"USD/TL: {params.usd_to_tl:.4f}, EUR/TL: {params.eur_to_tl:.4f}")
    print(f"VRFB baz maliyet: {params.vrfb_base_cost_usd_per_kwh:.4f} USD/kWh")
    print(f"VRFB enerji/guc maliyeti: {params.vrfb_cost_usd_per_kwh} USD/kWh, {params.vrfb_cost_usd_per_kw} USD/kW")
    print("\n=== Degisken / katsayi anlamlari ===")
    for name, meaning in PARAMETER_EXPLANATIONS.items():
        print(f"- {name}: {meaning}")


def _require_pulp() -> Any:
    try:
        import pulp as pl
    except ModuleNotFoundError as exc:
        raise SystemExit(
            "Bu model PuLP gerektirir. Kurulum: pip install pulp\n"
            "Conda kullaniyorsan: conda install -c conda-forge pulp"
        ) from exc
    return pl


def set_vrfb_base_cost(params: ModelParameters, base_cost_usd_per_kwh: float) -> None:
    """Baz VRFB maliyetinden enerji ve guc katsayilarini gunceller."""

    params.vrfb_base_cost_usd_per_kwh = base_cost_usd_per_kwh
    params.vrfb_cost_usd_per_kwh = base_cost_usd_per_kwh * 0.39
    params.vrfb_cost_usd_per_kw = base_cost_usd_per_kwh * 0.61 * 4.0


def build_model(params: ModelParameters) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """PuLP MILP modelini kurar ve model, degiskenler, maliyet ifadelerini dondurur."""

    params.validate()
    pl = _require_pulp()

    blocks = range(params.n_blocks)
    gts = range(params.gt_per_block)
    times = range(len(params.demand_mw))
    segments = range(len(params.gt_segment_widths_mw))

    max_storage_energy_mwh, max_storage_power_mw = params.storage_limits()
    max_energy_modules = math.floor(max_storage_energy_mwh / params.vrfb_energy_module_mwh)
    max_power_modules = math.floor(max_storage_power_mw / params.vrfb_power_module_mw)

    q_ref_per_gt_mwth = params.gt_nominal_fuel_mwth - params.gt_p_max_mw
    q_ref_per_block_mwth = params.gt_per_block * q_ref_per_gt_mwth

    big_m_power = params.gt_p_max_mw + params.st_p_max_mw + max_storage_power_mw + 100.0
    big_m_heat = params.gt_nominal_fuel_mwth
    big_m_off = 240.0
    eps = 1e-5

    model = pl.LpProblem(f"Ambarli_CCGT_VRFB_{params.scenario}", pl.LpMinimize)

    # ------------------------- GT karar degiskenleri -------------------------
    u_gt = {(b, g, t): pl.LpVariable(f"u_gt_b{b}_g{g}_t{t}", cat=pl.LpBinary) for b in blocks for g in gts for t in times}
    y_gt = {(b, g, t): pl.LpVariable(f"start_gt_b{b}_g{g}_t{t}", cat=pl.LpBinary) for b in blocks for g in gts for t in times}
    z_gt = {(b, g, t): pl.LpVariable(f"stop_gt_b{b}_g{g}_t{t}", cat=pl.LpBinary) for b in blocks for g in gts for t in times}
    p_gt = {(b, g, t): pl.LpVariable(f"p_gt_b{b}_g{g}_t{t}", lowBound=0) for b in blocks for g in gts for t in times}
    f_gt = {(b, g, t): pl.LpVariable(f"fuel_gt_b{b}_g{g}_t{t}", lowBound=0) for b in blocks for g in gts for t in times}
    x_seg = {
        (b, g, t, k): pl.LpVariable(f"x_seg_b{b}_g{g}_t{t}_k{k}", lowBound=0)
        for b in blocks
        for g in gts
        for t in times
        for k in segments
    }
    delta_gt = {(b, g, t): pl.LpVariable(f"delta_gt_b{b}_g{g}_t{t}", lowBound=0) for b in blocks for g in gts for t in times}
    ramp_speed = {(b, g, t): pl.LpVariable(f"ramp_speed_b{b}_g{g}_t{t}", lowBound=0) for b in blocks for g in gts for t in times}
    r_on = {(b, g, t): pl.LpVariable(f"continuous_on_b{b}_g{g}_t{t}", cat=pl.LpBinary) for b in blocks for g in gts for t in times}
    delta_on = {(b, g, t): pl.LpVariable(f"delta_on_b{b}_g{g}_t{t}", lowBound=0) for b in blocks for g in gts for t in times}
    if params.detailed_cycling_modes:
        ramp_mode = {
            (b, g, t, m): pl.LpVariable(f"ramp_mode_{m}_b{b}_g{g}_t{t}", cat=pl.LpBinary)
            for b in blocks
            for g in gts
            for t in times
            for m in RAMP_MODES
        }
        delta_mode = {
            (b, g, t, m): pl.LpVariable(f"delta_mode_{m}_b{b}_g{g}_t{t}", lowBound=0)
            for b in blocks
            for g in gts
            for t in times
            for m in RAMP_MODES
        }
        start_mode = {
            (b, g, t, s): pl.LpVariable(f"start_mode_{s}_b{b}_g{g}_t{t}", cat=pl.LpBinary)
            for b in blocks
            for g in gts
            for t in times
            for s in START_MODES
        }
    else:
        ramp_mode = {}
        delta_mode = {}
        start_mode = {}
    off_hours = {(b, g, t): pl.LpVariable(f"off_hours_b{b}_g{g}_t{t}", lowBound=0, upBound=big_m_off) for b in blocks for g in gts for t in times}

    # ------------------------- ST karar degiskenleri -------------------------
    u_st = {(b, t): pl.LpVariable(f"u_st_b{b}_t{t}", cat=pl.LpBinary) for b in blocks for t in times}
    y_st = {(b, t): pl.LpVariable(f"start_st_b{b}_t{t}", cat=pl.LpBinary) for b in blocks for t in times}
    z_st = {(b, t): pl.LpVariable(f"stop_st_b{b}_t{t}", cat=pl.LpBinary) for b in blocks for t in times}
    p_st = {(b, t): pl.LpVariable(f"p_st_b{b}_t{t}", lowBound=0) for b in blocks for t in times}
    q_exhaust = {(b, g, t): pl.LpVariable(f"q_exhaust_b{b}_g{g}_t{t}", lowBound=0) for b in blocks for g in gts for t in times}
    q_use = {(b, g, t): pl.LpVariable(f"q_use_b{b}_g{g}_t{t}", lowBound=0) for b in blocks for g in gts for t in times}
    steam_index = {(b, t): pl.LpVariable(f"steam_index_b{b}_t{t}", lowBound=0, upBound=1.2) for b in blocks for t in times}
    readiness = {
        (b, t): pl.LpVariable(f"st_readiness_b{b}_t{t}", lowBound=0, upBound=params.st_readiness_max_h)
        for b in blocks
        for t in times
    }

    # ------------------------- VRFB karar degiskenleri ------------------------
    n_energy_modules = pl.LpVariable("n_energy_modules", lowBound=0, upBound=max_energy_modules, cat=pl.LpInteger)
    n_power_modules = pl.LpVariable("n_power_modules", lowBound=0, upBound=max_power_modules, cat=pl.LpInteger)
    e_cap = pl.LpVariable("Ecap_MWh", lowBound=0, upBound=max_storage_energy_mwh)
    p_cap = pl.LpVariable("Pcap_MW", lowBound=0, upBound=max_storage_power_mw)
    charge = {t: pl.LpVariable(f"charge_MWh_t{t}", lowBound=0) for t in times}
    discharge = {t: pl.LpVariable(f"discharge_MWh_t{t}", lowBound=0) for t in times}
    soc = {t: pl.LpVariable(f"soc_MWh_t{t}", lowBound=0) for t in times}
    # Exact compressed design linearization: choose energy directly and encode
    # power modules in binary, instead of one binary for every energy/power pair.
    storage_energy_choices = list(range(max_energy_modules + 1))
    storage_energy_choice = {
        e: pl.LpVariable(f"storage_energy_choice_e{e}", cat=pl.LpBinary)
        for e in storage_energy_choices
    }
    storage_power_bit_weights = []
    bit_weight = 1
    while bit_weight <= max_power_modules:
        storage_power_bit_weights.append(bit_weight)
        bit_weight *= 2
    storage_power_bit = {
        bit: pl.LpVariable(f"storage_power_bit_{bit}", cat=pl.LpBinary)
        for bit in storage_power_bit_weights
    }
    storage_throughput_by_energy = {
        e: pl.LpVariable(f"storage_throughput_e{e}_MWh", lowBound=0)
        for e in storage_energy_choices
    }
    storage_throughput_power_bit = {
        (e, bit): pl.LpVariable(f"storage_throughput_e{e}_power_bit_{bit}_MWh", lowBound=0)
        for e in storage_energy_choices
        if e > 0
        for bit in storage_power_bit_weights
    }
    storage_total_throughput_mwh = sum(charge[t] + discharge[t] for t in times)
    storage_cycle_cost = pl.LpVariable("storage_cycle_cost_tl", lowBound=0)
    if params.prevent_simultaneous_storage_binary:
        charge_on = {t: pl.LpVariable(f"charge_on_t{t}", cat=pl.LpBinary) for t in times}
        discharge_on = {t: pl.LpVariable(f"discharge_on_t{t}", cat=pl.LpBinary) for t in times}
    else:
        charge_on = {}
        discharge_on = {}

    # ------------------------- GT kisitlari -----------------------------------
    for b in blocks:
        for g in gts:
            for t in times:
                u_prev = params.initial_gt_on if t == 0 else u_gt[b, g, t - 1]
                p_prev = params.initial_gt_power_mw if t == 0 else p_gt[b, g, t - 1]
                off_prev = params.initial_gt_off_h if t == 0 else off_hours[b, g, t - 1]

                model += y_gt[b, g, t] - z_gt[b, g, t] == u_gt[b, g, t] - u_prev, f"gt_transition_b{b}_g{g}_t{t}"
                model += y_gt[b, g, t] + z_gt[b, g, t] <= 1, f"gt_no_start_stop_same_hour_b{b}_g{g}_t{t}"

                model += (
                    p_gt[b, g, t]
                    == params.gt_p_min_mw * u_gt[b, g, t] + sum(x_seg[b, g, t, k] for k in segments)
                ), f"gt_power_piecewise_b{b}_g{g}_t{t}"
                for k in segments:
                    model += (
                        x_seg[b, g, t, k] <= params.gt_segment_widths_mw[k] * u_gt[b, g, t]
                    ), f"gt_segment_cap_b{b}_g{g}_t{t}_k{k}"

                model += (
                    f_gt[b, g, t]
                    == params.gt_fuel_min_mwth * u_gt[b, g, t]
                    + sum(params.gt_segment_heat_rates[k] * x_seg[b, g, t, k] for k in segments)
                ), f"gt_fuel_piecewise_b{b}_g{g}_t{t}"

                model += delta_gt[b, g, t] >= p_gt[b, g, t] - p_prev, f"gt_delta_pos_b{b}_g{g}_t{t}"
                model += delta_gt[b, g, t] >= p_prev - p_gt[b, g, t], f"gt_delta_neg_b{b}_g{g}_t{t}"
                model += ramp_speed[b, g, t] == delta_gt[b, g, t] / params.ramp_proxy_divisor_min, f"gt_ramp_speed_b{b}_g{g}_t{t}"

                model += r_on[b, g, t] <= u_gt[b, g, t], f"gt_ron_current_b{b}_g{g}_t{t}"
                model += r_on[b, g, t] <= u_prev, f"gt_ron_prev_b{b}_g{g}_t{t}"
                model += r_on[b, g, t] >= u_gt[b, g, t] + u_prev - 1, f"gt_ron_lower_b{b}_g{g}_t{t}"
                model += delta_on[b, g, t] <= delta_gt[b, g, t], f"gt_delta_on_ub_delta_b{b}_g{g}_t{t}"
                model += delta_on[b, g, t] >= delta_gt[b, g, t] - params.gt_p_max_mw * (1 - r_on[b, g, t]), f"gt_delta_on_lb_delta_b{b}_g{g}_t{t}"
                model += delta_on[b, g, t] <= params.gt_p_max_mw * r_on[b, g, t], f"gt_delta_on_only_when_on_b{b}_g{g}_t{t}"

                if params.detailed_cycling_modes:
                    model += sum(ramp_mode[b, g, t, m] for m in RAMP_MODES) == r_on[b, g, t], f"gt_one_ramp_mode_b{b}_g{g}_t{t}"

                    mode_delta_sum = sum(delta_mode[b, g, t, m] for m in RAMP_MODES)
                    model += mode_delta_sum == delta_on[b, g, t], f"gt_mode_delta_equals_on_delta_b{b}_g{g}_t{t}"

                    for m in RAMP_MODES:
                        r_low, r_high = params.ramp_mode_limits_mw_per_min[m]
                        model += delta_mode[b, g, t, m] <= params.gt_p_max_mw * ramp_mode[b, g, t, m], f"gt_delta_mode_cap_{m}_b{b}_g{g}_t{t}"
                        model += (
                            ramp_speed[b, g, t] >= r_low - big_m_power * (1 - ramp_mode[b, g, t, m])
                        ), f"gt_ramp_mode_low_{m}_b{b}_g{g}_t{t}"
                        model += (
                            ramp_speed[b, g, t] <= r_high + big_m_power * (1 - ramp_mode[b, g, t, m])
                        ), f"gt_ramp_mode_high_{m}_b{b}_g{g}_t{t}"

                    model += sum(start_mode[b, g, t, s] for s in START_MODES) == y_gt[b, g, t], f"gt_one_start_mode_b{b}_g{g}_t{t}"
                    model += off_prev <= params.hot_start_max_off_h + big_m_off * (1 - start_mode[b, g, t, "HOT"]), f"gt_hot_off_limit_b{b}_g{g}_t{t}"
                    model += off_prev >= params.hot_start_max_off_h - big_m_off * (1 - start_mode[b, g, t, "WARM"]), f"gt_warm_off_low_b{b}_g{g}_t{t}"
                    model += off_prev <= params.warm_start_max_off_h + big_m_off * (1 - start_mode[b, g, t, "WARM"]), f"gt_warm_off_high_b{b}_g{g}_t{t}"
                    model += off_prev >= params.warm_start_max_off_h - big_m_off * (1 - start_mode[b, g, t, "COLD"]), f"gt_cold_off_low_b{b}_g{g}_t{t}"

                model += off_hours[b, g, t] <= big_m_off * (1 - u_gt[b, g, t]), f"gt_off_zero_when_on_b{b}_g{g}_t{t}"
                model += off_hours[b, g, t] >= off_prev + params.delta_t_h - big_m_off * u_gt[b, g, t], f"gt_off_update_lb_b{b}_g{g}_t{t}"
                model += off_hours[b, g, t] <= off_prev + params.delta_t_h + big_m_off * u_gt[b, g, t], f"gt_off_update_ub_b{b}_g{g}_t{t}"

    # ------------------------- HRSG-ST kisitlari ------------------------------
    for b in blocks:
        for t in times:
            u_st_prev = params.initial_st_on if t == 0 else u_st[b, t - 1]
            readiness_prev = params.initial_st_readiness_h if t == 0 else readiness[b, t - 1]

            model += y_st[b, t] - z_st[b, t] == u_st[b, t] - u_st_prev, f"st_transition_b{b}_t{t}"
            model += y_st[b, t] + z_st[b, t] <= 1, f"st_no_start_stop_same_hour_b{b}_t{t}"

            for g in gts:
                model += q_exhaust[b, g, t] == f_gt[b, g, t] - p_gt[b, g, t], f"gt_exhaust_proxy_b{b}_g{g}_t{t}"
                # Revize GT egrisi %40 minimum yuke iner. HRSG icin ayrica
                # threshold binary eklemeden egzoz isisini dogrudan steam
                # proxy'sine aktariyoruz; bu model hizini korur.
                model += q_use[b, g, t] == q_exhaust[b, g, t], f"gt_use_heat_equals_exhaust_b{b}_g{g}_t{t}"

            model += (
                steam_index[b, t] * q_ref_per_block_mwth == sum(q_use[b, g, t] for g in gts)
            ), f"st_steam_index_b{b}_t{t}"

            model += readiness[b, t] <= readiness_prev + steam_index[b, t] * params.delta_t_h, f"st_readiness_heating_ub_b{b}_t{t}"
            model += readiness[b, t] >= readiness_prev - params.st_cool_loss_h_per_h * params.delta_t_h, f"st_readiness_cooling_lb_b{b}_t{t}"

            model += readiness_prev >= params.st_readiness_required_h * y_st[b, t], f"st_start_only_if_ready_b{b}_t{t}"
            model += steam_index[b, t] >= params.st_steam_hold_min * u_st[b, t], f"st_hold_steam_b{b}_t{t}"
            model += p_st[b, t] >= params.st_p_min_mw * u_st[b, t], f"st_p_min_b{b}_t{t}"
            model += p_st[b, t] <= params.st_p_max_mw * u_st[b, t], f"st_p_max_on_b{b}_t{t}"
            model += p_st[b, t] <= params.st_p_max_mw * steam_index[b, t], f"st_p_by_steam_index_b{b}_t{t}"
            model += (
                p_st[b, t] <= params.st_start_cap_mw * y_st[b, t] + params.st_p_max_mw * (u_st[b, t] - y_st[b, t])
            ), f"st_start_hour_cap_b{b}_t{t}"

    # Ozdes unit ve bloklar nedeniyle CBC ayni fiziksel cozumu cok sayida
    # etiket permutasyonu ile gorebilir. Bu kisitlar yalnizca etiket sirasi
    # koyar; fiziksel kapasite veya isletme mantigini degistirmez.
    if params.symmetry_breaking:
        ordered_gts = [(b, g) for b in blocks for g in gts]
        for t in times:
            for i in range(len(ordered_gts) - 1):
                b1, g1 = ordered_gts[i]
                b2, g2 = ordered_gts[i + 1]
                model += u_gt[b1, g1, t] >= u_gt[b2, g2, t], f"sym_global_gt_order_i{i}_t{t}"
            for b in range(params.n_blocks - 1):
                model += u_st[b, t] >= u_st[b + 1, t], f"sym_block_st_order_b{b}_t{t}"

    # ------------------------- VRFB kisitlari ---------------------------------
    model += e_cap == params.vrfb_energy_module_mwh * n_energy_modules, "storage_energy_modules"
    model += p_cap == params.vrfb_power_module_mw * n_power_modules, "storage_power_modules"
    model += e_cap <= max_storage_energy_mwh, "storage_energy_scenario_limit"
    model += p_cap <= max_storage_power_mw, "storage_power_scenario_limit"
    model += sum(storage_energy_choice[e] for e in storage_energy_choices) == 1, "storage_one_energy_choice"
    model += (
        n_energy_modules == sum(e * storage_energy_choice[e] for e in storage_energy_choices)
    ), "storage_design_energy_modules"
    if storage_power_bit_weights:
        model += (
            n_power_modules == sum(bit * storage_power_bit[bit] for bit in storage_power_bit_weights)
        ), "storage_design_power_modules"
    else:
        model += n_power_modules == 0, "storage_design_power_modules_zero"
    model += (
        sum(storage_throughput_by_energy[e] for e in storage_energy_choices) == storage_total_throughput_mwh
    ), "storage_throughput_energy_assignment"
    max_storage_throughput_mwh = 2.0 * max_storage_power_mw * params.delta_t_h * len(params.demand_mw)
    for e in storage_energy_choices:
        energy_throughput_ub = 0.0 if e == 0 else max_storage_throughput_mwh
        model += (
            storage_throughput_by_energy[e] <= energy_throughput_ub * storage_energy_choice[e]
        ), f"storage_throughput_energy_cap_e{e}"
    for e in storage_energy_choices:
        if e == 0:
            continue
        for bit in storage_power_bit_weights:
            throughput_bit = storage_throughput_power_bit[e, bit]
            model += throughput_bit <= storage_throughput_by_energy[e], f"storage_throughput_bit_ub_throughput_e{e}_b{bit}"
            model += throughput_bit <= max_storage_throughput_mwh * storage_power_bit[bit], f"storage_throughput_bit_ub_bit_e{e}_b{bit}"
            model += (
                throughput_bit >= storage_throughput_by_energy[e] - max_storage_throughput_mwh * (1 - storage_power_bit[bit])
            ), f"storage_throughput_bit_lb_e{e}_b{bit}"
    if max_storage_energy_mwh > 0 and max_storage_power_mw > 0:
        max_energy_modules = max_storage_energy_mwh / params.vrfb_energy_module_mwh
        max_power_modules = max_storage_power_mw / params.vrfb_power_module_mw
        model += n_power_modules <= max_power_modules * n_energy_modules, "storage_power_requires_energy"
        model += n_energy_modules <= max_energy_modules * n_power_modules, "storage_energy_requires_power"
    if params.scenario == ENERJI_DEPOLAMASIZ:
        model += n_energy_modules == 0, "no_storage_energy_modules_zero"
        model += n_power_modules == 0, "no_storage_power_modules_zero"
        model += e_cap == 0, "no_storage_ecap_zero"
        model += p_cap == 0, "no_storage_pcap_zero"
    if params.require_storage:
        model += n_energy_modules >= 1, "require_storage_energy_module"
        model += n_power_modules >= 1, "require_storage_power_module"

    for t in times:
        initial_soc_expr = params.soc_initial_final_ratio * e_cap
        soc_prev = initial_soc_expr if t == 0 else soc[t - 1]
        model += soc[t] == soc_prev + charge[t] - discharge[t], f"storage_soc_balance_t{t}"
        model += soc[t] <= e_cap, f"storage_soc_cap_t{t}"
        model += charge[t] <= p_cap * params.delta_t_h, f"storage_charge_power_cap_t{t}"
        model += discharge[t] <= p_cap * params.delta_t_h, f"storage_discharge_power_cap_t{t}"
        if params.prevent_simultaneous_storage_binary:
            model += charge[t] <= max_storage_power_mw * params.delta_t_h * charge_on[t], f"storage_charge_mode_t{t}"
            model += discharge[t] <= max_storage_power_mw * params.delta_t_h * discharge_on[t], f"storage_discharge_mode_t{t}"
            model += charge_on[t] + discharge_on[t] <= 1, f"storage_no_simultaneous_charge_discharge_t{t}"
        if params.scenario == ENERJI_DEPOLAMASIZ:
            model += charge[t] == 0, f"no_storage_charge_zero_t{t}"
            model += discharge[t] == 0, f"no_storage_discharge_zero_t{t}"
            model += soc[t] == 0, f"no_storage_soc_zero_t{t}"
    model += soc[len(params.demand_mw) - 1] == params.soc_initial_final_ratio * e_cap, "storage_final_soc"

    # ------------------------- Elektrik denge kisitlari -----------------------
    for t in times:
        total_gt = sum(p_gt[b, g, t] for b in blocks for g in gts)
        total_st = sum(p_st[b, t] for b in blocks)
        net_storage_to_grid_mw = (
            params.vrfb_round_trip_efficiency * discharge[t] - charge[t]
        ) / params.delta_t_h
        supplied_mw = total_gt + total_st + net_storage_to_grid_mw
        model += supplied_mw >= params.demand_mw[t], f"power_balance_min_t{t}"
        model += supplied_mw <= (1.0 + params.overproduction_margin) * params.demand_mw[t], f"power_balance_max_t{t}"

    # ------------------------- Amac fonksiyonu --------------------------------
    fuel_mwh = params.delta_t_h * sum(f_gt[b, g, t] for b in blocks for g in gts for t in times)
    gas_1000_sm3 = fuel_mwh / params.gas_lhv_mwh_per_1000_sm3
    fuel_cost_tl = params.gas_price_tl_per_1000_sm3 * gas_1000_sm3

    if params.detailed_cycling_modes:
        ramp_cost_tl = params.eur_to_tl * sum(
            params.ramp_cost_eur_per_mw[m] * delta_mode[b, g, t, m]
            for b in blocks
            for g in gts
            for t in times
            for m in RAMP_MODES
        )
        start_cost_tl = params.eur_to_tl * sum(
            params.gt_start_cost_eur[s] * start_mode[b, g, t, s]
            for b in blocks
            for g in gts
            for t in times
            for s in START_MODES
        )
    else:
        ramp_cost_tl = params.eur_to_tl * params.ramp_cost_eur_per_mw[params.fast_ramp_cost_mode] * sum(
            delta_on[b, g, t] for b in blocks for g in gts for t in times
        )
        start_cost_tl = params.eur_to_tl * params.gt_start_cost_eur[params.fast_start_cost_mode] * sum(
            y_gt[b, g, t] for b in blocks for g in gts for t in times
        )
    shutdown_cost_tl = params.eur_to_tl * params.gt_shutdown_cost_eur * sum(z_gt[b, g, t] for b in blocks for g in gts for t in times)
    cycling_cost_tl = ramp_cost_tl + start_cost_tl + shutdown_cost_tl

    storage_investment_tl = params.usd_to_tl * (
        params.vrfb_cost_usd_per_kwh * 1000.0 * e_cap
        + params.vrfb_cost_usd_per_kw * 1000.0 * p_cap
    )
    storage_life_fraction = params.horizon_days() / (params.vrfb_life_years * 365.0)
    storage_allowed_cycles = params.vrfb_life_cycles * storage_life_fraction
    storage_investment_equivalent_tl = storage_investment_tl * storage_life_fraction

    storage_cycle_energy_cost_tl_per_mwh = (
        params.usd_to_tl * params.vrfb_cost_usd_per_kwh * 1000.0 / (2.0 * params.vrfb_life_cycles)
    )
    storage_cycle_power_cost_terms = []
    for e in storage_energy_choices:
        if e == 0:
            continue
        design_energy_mwh = e * params.vrfb_energy_module_mwh
        power_module_cycle_cost_tl_per_mwh = (
            params.usd_to_tl
            * params.vrfb_cost_usd_per_kw
            * 1000.0
            * params.vrfb_power_module_mw
            / (2.0 * design_energy_mwh * params.vrfb_life_cycles)
        )
        storage_cycle_power_cost_terms.extend(
            power_module_cycle_cost_tl_per_mwh * bit * storage_throughput_power_bit[e, bit]
            for bit in storage_power_bit_weights
        )
    storage_cycle_cost_raw_tl = (
        storage_cycle_energy_cost_tl_per_mwh * storage_total_throughput_mwh
        + sum(storage_cycle_power_cost_terms)
    )
    storage_cycle_floor_tl = storage_investment_tl * (
        params.horizon_days() / (params.vrfb_max_implied_life_years * 365.0)
    )
    model += storage_cycle_cost >= storage_cycle_cost_raw_tl, "storage_cycle_cost_above_raw_usage"
    model += storage_cycle_cost >= storage_cycle_floor_tl, "storage_cycle_cost_above_30y_floor"
    storage_cycle_cost_tl = storage_cycle_cost
    storage_cycle_allowance_value_tl = storage_investment_equivalent_tl
    # Signed adjustment: positive means extra degradation above the cycle
    # allowance, negative means the selected system would last longer than
    # 20 years at the observed cycle pace. The saving is capped so implied life
    # cannot exceed params.vrfb_max_implied_life_years.
    storage_degradation_tl = storage_cycle_cost_tl - storage_cycle_allowance_value_tl

    total_cost_tl = fuel_cost_tl + cycling_cost_tl + storage_investment_equivalent_tl + storage_degradation_tl
    if params.objective_upper_bound_tl is not None:
        model += (
            total_cost_tl <= params.objective_upper_bound_tl + params.objective_upper_bound_tolerance_tl
        ), "objective_upper_bound_guard"
    model += total_cost_tl

    variables = {
        "u_gt": u_gt,
        "y_gt": y_gt,
        "z_gt": z_gt,
        "p_gt": p_gt,
        "f_gt": f_gt,
        "delta_gt": delta_gt,
        "delta_on": delta_on,
        "ramp_speed": ramp_speed,
        "ramp_mode": ramp_mode,
        "start_mode": start_mode,
        "off_hours": off_hours,
        "u_st": u_st,
        "y_st": y_st,
        "z_st": z_st,
        "p_st": p_st,
        "steam_index": steam_index,
        "readiness": readiness,
        "n_energy_modules": n_energy_modules,
        "n_power_modules": n_power_modules,
        "storage_energy_choice": storage_energy_choice,
        "storage_power_bit": storage_power_bit,
        "storage_throughput_by_energy": storage_throughput_by_energy,
        "storage_throughput_power_bit": storage_throughput_power_bit,
        "storage_cycle_cost": storage_cycle_cost,
        "e_cap": e_cap,
        "p_cap": p_cap,
        "charge": charge,
        "discharge": discharge,
        "soc": soc,
    }
    cost_expressions = {
        "total_cost_tl": total_cost_tl,
        "fuel_cost_tl": fuel_cost_tl,
        "cycling_cost_tl": cycling_cost_tl,
        "ramp_cost_tl": ramp_cost_tl,
        "start_cost_tl": start_cost_tl,
        "shutdown_cost_tl": shutdown_cost_tl,
        "storage_investment_equivalent_tl": storage_investment_equivalent_tl,
        "storage_degradation_tl": storage_degradation_tl,
        "storage_cycle_cost_tl": storage_cycle_cost_tl,
        "storage_cycle_cost_raw_tl": storage_cycle_cost_raw_tl,
        "storage_cycle_floor_tl": storage_cycle_floor_tl,
        "storage_cycle_allowance_value_tl": storage_cycle_allowance_value_tl,
        "storage_total_throughput_mwh": storage_total_throughput_mwh,
        "storage_allowed_cycles": storage_allowed_cycles,
    }
    return model, variables, cost_expressions


def _max_binary_integrality_error(model: Any, value_fn: Any) -> tuple[float, str]:
    """0/1 karar degiskenlerinde en buyuk integrality sapmasini hesaplar."""

    max_error = 0.0
    worst_name = ""
    for var in model.variables():
        is_zero_one_integer = var.lowBound == 0 and var.upBound == 1 and var.cat != "Continuous"
        if not is_zero_one_integer:
            continue
        val = value_fn(var)
        error = abs(val - round(val))
        if error > max_error:
            max_error = error
            worst_name = var.name
    return max_error, worst_name


def solve_model(
    params: ModelParameters,
    output_dir: Path = Path("results"),
    solver_msg: bool = False,
    time_limit_s: int | None = 300,
    gap_rel: float | None = 0.001,
    threads: int | None = None,
    write_csv: bool = True,
    write_excel: bool = False,
    output_name_suffix: str | None = None,
    excel_name_suffix: str | None = None,
    print_summary: bool = True,
) -> dict[str, float | str]:
    """Modeli cozer, ozetleri yazdirir ve dispatch sonucunu CSV olarak kaydeder."""

    pl = _require_pulp()
    model, variables, costs = build_model(params)

    solver_kwargs = {
        "msg": solver_msg,
        "timeLimit": time_limit_s,
        "presolve": True,
        "cuts": True,
    }
    if gap_rel is not None:
        solver_kwargs["gapRel"] = gap_rel
    if threads is not None:
        solver_kwargs["threads"] = threads
    solver = pl.PULP_CBC_CMD(**solver_kwargs)
    status_code = model.solve(solver)
    status = pl.LpStatus[status_code]

    def value(expr: Any) -> float:
        raw = pl.value(expr)
        return 0.0 if raw is None else float(raw)

    binary_error, binary_error_variable = _max_binary_integrality_error(model, value)
    storage_total_throughput_mwh = value(costs["storage_total_throughput_mwh"])
    storage_energy_mwh = value(variables["e_cap"])
    storage_equivalent_full_cycles = (
        storage_total_throughput_mwh / (2.0 * storage_energy_mwh)
        if storage_energy_mwh > 1e-9
        else 0.0
    )
    storage_allowed_cycles = float(costs["storage_allowed_cycles"])
    storage_raw_implied_life_years = (
        params.vrfb_life_cycles * params.horizon_days() / (365.0 * storage_equivalent_full_cycles)
        if storage_equivalent_full_cycles > 1e-9
        else 0.0
    )
    storage_implied_life_years = (
        min(storage_raw_implied_life_years, params.vrfb_max_implied_life_years)
        if storage_raw_implied_life_years > 0
        else 0.0
    )

    summary = {
        "scenario": params.scenario,
        "status": status,
        "objective_tl": value(costs["total_cost_tl"]),
        "fuel_cost_tl": value(costs["fuel_cost_tl"]),
        "cycling_cost_tl": value(costs["cycling_cost_tl"]),
        "ramp_cost_tl": value(costs["ramp_cost_tl"]),
        "start_cost_tl": value(costs["start_cost_tl"]),
        "shutdown_cost_tl": value(costs["shutdown_cost_tl"]),
        "storage_investment_equivalent_tl": value(costs["storage_investment_equivalent_tl"]),
        "storage_degradation_tl": value(costs["storage_degradation_tl"]),
        "storage_cycle_cost_tl": value(costs["storage_cycle_cost_tl"]),
        "storage_cycle_cost_raw_tl": value(costs["storage_cycle_cost_raw_tl"]),
        "storage_cycle_floor_tl": value(costs["storage_cycle_floor_tl"]),
        "storage_cycle_allowance_value_tl": value(costs["storage_cycle_allowance_value_tl"]),
        "storage_total_throughput_mwh": storage_total_throughput_mwh,
        "storage_allowed_cycles": storage_allowed_cycles,
        "storage_equivalent_full_cycles": storage_equivalent_full_cycles,
        "storage_cycle_delta": storage_equivalent_full_cycles - storage_allowed_cycles if storage_energy_mwh > 1e-9 else 0.0,
        "storage_raw_implied_life_years": storage_raw_implied_life_years,
        "storage_implied_life_years": storage_implied_life_years,
        "storage_energy_mwh": storage_energy_mwh,
        "storage_power_mw": value(variables["p_cap"]),
        "energy_modules": value(variables["n_energy_modules"]),
        "power_modules": value(variables["n_power_modules"]),
        "vrfb_base_cost_usd_per_kwh": params.vrfb_base_cost_usd_per_kwh,
        "vrfb_energy_cost_usd_per_kwh": params.vrfb_cost_usd_per_kwh,
        "vrfb_power_cost_usd_per_kw": params.vrfb_cost_usd_per_kw,
        "max_binary_integrality_error": binary_error,
        "requested_gap_rel": -1.0 if gap_rel is None else gap_rel,
        "solver_time_limit_s": -1.0 if time_limit_s is None else float(time_limit_s),
        "solver_threads": -1.0 if threads is None else float(threads),
        "detailed_cycling_modes": str(params.detailed_cycling_modes),
    }

    if print_summary:
        print("\n=== Cozum ozeti ===")
        for key, val in summary.items():
            if isinstance(val, str):
                print(f"{key}: {val}")
            else:
                print(f"{key}: {val:,.4f}")

    if binary_error > 1e-5:
        print(
            f"\nUYARI: Solver status = {status}. "
            "Gecerli bir tamsayili cozum dondurmedi. "
            "Bu nedenle dispatch CSV yazilmadi; fractional binary degerleri "
            "gercek unit commitment sonucu gibi yorumlanmamalidir. "
            f"En buyuk binary sapmasi: {binary_error:.6g} ({binary_error_variable}). "
            "Zaman limitini artir, --gap-rel degerini gevset veya solver logunu --solver-msg ile kontrol et."
        )
        if write_excel:
            output_dir.mkdir(parents=True, exist_ok=True)
            suffix = excel_name_suffix or output_name_suffix or params.scenario
            xlsx_path = output_dir / f"{suffix}.xlsx"
            _write_result_xlsx(params, variables, summary, xlsx_path, value, include_dispatch=False)
            summary["excel_path"] = str(xlsx_path.resolve())
            if print_summary:
                print(f"\nExcel ozet sonucu: {xlsx_path.resolve()}")
        return summary

    if not write_csv and not write_excel:
        return summary

    if status != "Optimal":
        if print_summary:
            print(
                f"\nNOT: Solver status = {status}. Binary degerleri integer gorunuyor, "
                "bu nedenle dispatch CSV yazilacak; fakat cozumun global optimal oldugu "
                "kanitlanmis degil."
            )

    output_dir.mkdir(parents=True, exist_ok=True)
    suffix = output_name_suffix or params.scenario
    if write_csv:
        csv_path = output_dir / f"dispatch_detailed_{suffix}.csv"
        _write_dispatch_csv(params, variables, csv_path, value)
        summary["csv_path"] = str(csv_path.resolve())
        if print_summary:
            print(f"\nSaatlik ayrintili sonuc CSV: {csv_path.resolve()}")
    if write_excel:
        xlsx_suffix = excel_name_suffix or suffix
        xlsx_path = output_dir / f"{xlsx_suffix}.xlsx"
        _write_result_xlsx(params, variables, summary, xlsx_path, value, include_dispatch=True)
        summary["excel_path"] = str(xlsx_path.resolve())
        if print_summary:
            print(f"Excel sonuc dosyasi: {xlsx_path.resolve()}")
    return summary


def run_colab(
    scenario: str = ENERJI_DEPOLAMALI,
    show_params: bool = True,
    output_dir: str | Path = "results",
    time_limit_s: int | None = 300,
    solver_msg: bool = False,
    gap_rel: float | None = 0.001,
    threads: int | None = None,
    detailed_cycling_modes: bool | None = None,
    prevent_simultaneous_storage_binary: bool | None = None,
    symmetry_breaking: bool | None = None,
    objective_upper_bound_tl: float | None = None,
    vrfb_base_cost_usd_per_kwh: float | None = None,
    require_storage: bool | None = None,
    write_csv: bool = True,
    no_storage_objective_tl: float | None = None,
    break_even_iterations: int = 8,
) -> dict[str, float | str]:
    """Colab/Jupyter icin komut satiri argumani kullanmadan modeli calistirir."""

    if scenario == ENERJI_DEPOLAMALI_BREAKEVEN:
        return run_break_even_storage(
            no_storage_objective_tl=no_storage_objective_tl,
            iterations=break_even_iterations,
            show_params=show_params,
            output_dir=output_dir,
            time_limit_s=time_limit_s,
            solver_msg=solver_msg,
            gap_rel=gap_rel,
            threads=threads,
            detailed_cycling_modes=detailed_cycling_modes,
            prevent_simultaneous_storage_binary=prevent_simultaneous_storage_binary,
            symmetry_breaking=symmetry_breaking,
        )

    params = ModelParameters(scenario=scenario)
    if detailed_cycling_modes is not None:
        params.detailed_cycling_modes = detailed_cycling_modes
    if prevent_simultaneous_storage_binary is not None:
        params.prevent_simultaneous_storage_binary = prevent_simultaneous_storage_binary
    if symmetry_breaking is not None:
        params.symmetry_breaking = symmetry_breaking
    if vrfb_base_cost_usd_per_kwh is not None:
        set_vrfb_base_cost(params, vrfb_base_cost_usd_per_kwh)
    if require_storage is not None:
        params.require_storage = require_storage
    params.objective_upper_bound_tl = objective_upper_bound_tl
    if show_params:
        print_parameter_explanations(params)
    return solve_model(
        params,
        output_dir=Path(output_dir),
        solver_msg=solver_msg,
        time_limit_s=time_limit_s,
        gap_rel=gap_rel,
        threads=threads,
        write_csv=write_csv,
    )


def run_depolamasiz(**kwargs: Any) -> dict[str, float | str]:
    """Colab'da yanlislikla depolamali senaryoyu calistirmamak icin kisayol."""

    return run_colab(scenario=ENERJI_DEPOLAMASIZ, **kwargs)


def run_depolamali(**kwargs: Any) -> dict[str, float | str]:
    """Colab'da depolamali senaryoyu acikca calistirmak icin kisayol."""

    return run_colab(scenario=ENERJI_DEPOLAMALI, **kwargs)


def run_depolamali_break_even(**kwargs: Any) -> dict[str, float | str]:
    """Colab'da VRFB break-even baz maliyet aramasini calistirir."""

    return run_break_even_storage(**kwargs)


def normalize_scenario_name(scenario: str) -> str:
    """Kullanici dostu scenario adlarini tekil anahtara cevirir."""

    key = scenario.strip().lower().replace("-", "_").replace(" ", "_")
    if key not in SCENARIO_ALIASES:
        valid = ", ".join(sorted(SCENARIO_DESCRIPTIONS))
        raise ValueError(f"Bilinmeyen scenario: {scenario!r}. Gecerli secenekler: {valid}")
    return SCENARIO_ALIASES[key]


def list_scenarios() -> dict[str, str]:
    """Deploy/Colab arayuzlerinde gosterilecek scenario listesini dondurur."""

    print("\n=== Kullanilabilir senaryolar ===")
    for name, description in SCENARIO_DESCRIPTIONS.items():
        print(f"- {name}: {description}")
    return dict(SCENARIO_DESCRIPTIONS)


def run_scenario(scenario: str = "depolamali", **kwargs: Any) -> dict[str, float | str]:
    """Tek fonksiyonla depolamasiz, depolamali veya break-even senaryosunu calistirir.

    Ornekler:
        run_scenario("depolamasiz", show_params=True)
        run_scenario("depolamali", show_params=True)
        run_scenario("break_even", no_storage_objective_tl=249409947.2512)
    """

    normalized = normalize_scenario_name(scenario)
    if normalized == "depolamasiz":
        return run_depolamasiz(**kwargs)
    if normalized == "depolamali":
        return run_depolamali(**kwargs)
    if normalized == "break_even":
        return run_depolamali_break_even(**kwargs)
    if normalized == "karsilastir":
        return run_storage_comparison(**kwargs)
    if normalized == "gap_tarama":
        return run_gap_sweep(**kwargs)
    raise AssertionError(f"Beklenmeyen normalized scenario: {normalized}")


def run_depolamali_bounded_by_no_storage(
    no_storage_objective_tl: float | None = None,
    **kwargs: Any,
) -> dict[str, float | str]:
    """Depolamali modeli depolamasiz maliyetten daha pahali cozumu kabul etmeyecek sekilde calistirir."""

    if no_storage_objective_tl is None:
        no_storage_summary = run_depolamasiz(write_csv=False, **kwargs)
        if float(no_storage_summary["max_binary_integrality_error"]) > 1e-5:
            raise RuntimeError("Depolamasiz referans tamsayili cozum vermedi.")
        no_storage_objective_tl = float(no_storage_summary["objective_tl"])

    return run_colab(
        scenario=ENERJI_DEPOLAMALI,
        objective_upper_bound_tl=no_storage_objective_tl,
        **kwargs,
    )


def run_storage_comparison(
    show_params: bool = True,
    output_dir: str | Path = "results",
    time_limit_s: int | None = 1200,
    solver_msg: bool = False,
    gap_rel: float | None = 0.0,
    threads: int | None = None,
    detailed_cycling_modes: bool | None = None,
    prevent_simultaneous_storage_binary: bool | None = None,
    symmetry_breaking: bool | None = None,
    vrfb_base_cost_usd_per_kwh: float | None = None,
) -> dict[str, float | str]:
    """Depolamasiz ve depolamali senaryolari matematiksel olarak tutarli sekilde karsilastirir.

    Depolamali model, depolamasiz referans maliyetten daha pahali bir cozumu
    kabul etmeyecek objective upper bound ile cozulur. Boylece storage secimi
    ekonomik degilse model 0 MWh / 0 MW secmeye zorlanir; daha pahali storage
    kurulumu raporlanmaz.
    """

    if show_params:
        print("\n=== 1/2 Depolamasiz referans cozuluyor ===")
    no_storage_summary = run_colab(
        scenario=ENERJI_DEPOLAMASIZ,
        show_params=show_params,
        output_dir=output_dir,
        time_limit_s=time_limit_s,
        solver_msg=solver_msg,
        gap_rel=gap_rel,
        threads=threads,
        detailed_cycling_modes=detailed_cycling_modes,
        prevent_simultaneous_storage_binary=prevent_simultaneous_storage_binary,
        symmetry_breaking=symmetry_breaking,
        vrfb_base_cost_usd_per_kwh=vrfb_base_cost_usd_per_kwh,
        write_csv=True,
    )
    if float(no_storage_summary["max_binary_integrality_error"]) > 1e-5:
        raise RuntimeError("Depolamasiz referans tamsayili cozum vermedi.")

    no_storage_objective = float(no_storage_summary["objective_tl"])

    if show_params:
        print("\n=== 2/2 Depolamali cozum, depolamasiz maliyet ust siniriyle cozuluyor ===")
    storage_summary = run_colab(
        scenario=ENERJI_DEPOLAMALI,
        show_params=show_params,
        output_dir=output_dir,
        time_limit_s=time_limit_s,
        solver_msg=solver_msg,
        gap_rel=gap_rel,
        threads=threads,
        detailed_cycling_modes=detailed_cycling_modes,
        prevent_simultaneous_storage_binary=prevent_simultaneous_storage_binary,
        symmetry_breaking=symmetry_breaking,
        objective_upper_bound_tl=no_storage_objective,
        vrfb_base_cost_usd_per_kwh=vrfb_base_cost_usd_per_kwh,
        write_csv=True,
    )

    if float(storage_summary["max_binary_integrality_error"]) > 1e-5:
        raise RuntimeError("Depolamali cozum tamsayili cozum vermedi.")

    delta = float(storage_summary["objective_tl"]) - no_storage_objective
    print("\n=== Tutarlı karsilastirma ===")
    print(f"Depolamasiz maliyet: {no_storage_objective:,.4f} TL")
    print(f"Depolamali maliyet:  {float(storage_summary['objective_tl']):,.4f} TL")
    print(f"Fark:                {delta:,.4f} TL")
    print(f"Secilen depolama:    {float(storage_summary['storage_energy_mwh']):,.4f} MWh, {float(storage_summary['storage_power_mw']):,.4f} MW")

    return {
        "status": storage_summary["status"],
        "no_storage_objective_tl": no_storage_objective,
        "storage_objective_tl": float(storage_summary["objective_tl"]),
        "delta_tl": delta,
        "storage_energy_mwh": float(storage_summary["storage_energy_mwh"]),
        "storage_power_mw": float(storage_summary["storage_power_mw"]),
        "storage_summary_status": storage_summary["status"],
        "no_storage_summary_status": no_storage_summary["status"],
        "max_binary_integrality_error": max(
            float(no_storage_summary["max_binary_integrality_error"]),
            float(storage_summary["max_binary_integrality_error"]),
        ),
    }


def run_break_even_storage(
    no_storage_objective_tl: float | None = None,
    low_base_cost_usd_per_kwh: float = 0.0,
    high_base_cost_usd_per_kwh: float = 500.0,
    max_base_cost_usd_per_kwh: float = 5000.0,
    iterations: int = 8,
    show_params: bool = True,
    output_dir: str | Path = "results",
    time_limit_s: int | None = 900,
    solver_msg: bool = False,
    gap_rel: float | None = 0.02,
    threads: int | None = None,
    detailed_cycling_modes: bool | None = None,
    prevent_simultaneous_storage_binary: bool | None = None,
    symmetry_breaking: bool | None = None,
) -> dict[str, float | str]:
    """VRFB baz maliyetini arayarak depolamali break-even noktasini bulur.

    Aranan baz maliyet USD/kWh cinsindendir. Enerji/guc katsayilari her denemede
    su sekilde guncellenir:
        ce = baz_maliyet * 0.39 USD/kWh
        cp = baz_maliyet * 0.61 * 4 USD/kW

    Break-even aramasinda depolama gercekten secilsin diye en az 1 enerji ve
    1 guc modulu zorlanir. Aksi halde yuksek maliyetlerde model sifir depolama
    secerek otomatik olarak depolamasiz cozumle esitlenir.
    """

    output_path = Path(output_dir)

    def configure(params: ModelParameters, base_cost: float | None = None) -> None:
        if detailed_cycling_modes is not None:
            params.detailed_cycling_modes = detailed_cycling_modes
        if prevent_simultaneous_storage_binary is not None:
            params.prevent_simultaneous_storage_binary = prevent_simultaneous_storage_binary
        if symmetry_breaking is not None:
            params.symmetry_breaking = symmetry_breaking
        if base_cost is not None:
            set_vrfb_base_cost(params, base_cost)

    if no_storage_objective_tl is None:
        no_storage_params = ModelParameters(scenario=ENERJI_DEPOLAMASIZ)
        configure(no_storage_params)
        if show_params:
            print("\n=== Break-even referansi: depolamasiz cozum hesaplaniyor ===")
        no_storage_summary = solve_model(
            no_storage_params,
            output_dir=output_path,
            solver_msg=solver_msg,
            time_limit_s=time_limit_s,
            gap_rel=gap_rel,
            threads=threads,
            write_csv=False,
            print_summary=show_params,
        )
        if float(no_storage_summary["max_binary_integrality_error"]) > 1e-5:
            raise RuntimeError("Depolamasiz referans tamsayili cozum vermedi; break-even aramasi durduruldu.")
        no_storage_objective_tl = float(no_storage_summary["objective_tl"])

    if show_params:
        print(f"\nBreak-even referans maliyeti: {no_storage_objective_tl:,.4f} TL")

    def solve_at(base_cost: float, write_csv: bool = False, print_this_summary: bool = False) -> dict[str, float | str]:
        params = ModelParameters(scenario=ENERJI_DEPOLAMALI_BREAKEVEN)
        configure(params, base_cost)
        params.require_storage = True
        return solve_model(
            params,
            output_dir=output_path,
            solver_msg=solver_msg,
            time_limit_s=time_limit_s,
            gap_rel=gap_rel,
            threads=threads,
            write_csv=write_csv,
            output_name_suffix=f"BREAKEVEN_{base_cost:.4f}_USDperkWh",
            print_summary=print_this_summary,
        )

    def usable(summary: dict[str, float | str]) -> bool:
        return float(summary["max_binary_integrality_error"]) <= 1e-5

    lo = low_base_cost_usd_per_kwh
    hi = high_base_cost_usd_per_kwh
    lo_summary = solve_at(lo)
    if not usable(lo_summary):
        raise RuntimeError("Break-even alt maliyet denemesi tamsayili cozum vermedi.")
    if float(lo_summary["objective_tl"]) > no_storage_objective_tl:
        print("\nUYARI: Sifir depolama maliyetinde bile zorunlu depolamali cozum depolamasizdan pahali.")
        return lo_summary

    hi_summary = solve_at(hi)
    while usable(hi_summary) and float(hi_summary["objective_tl"]) < no_storage_objective_tl and hi < max_base_cost_usd_per_kwh:
        lo = hi
        lo_summary = hi_summary
        hi = min(hi * 2.0, max_base_cost_usd_per_kwh)
        hi_summary = solve_at(hi)

    if not usable(hi_summary):
        raise RuntimeError("Break-even ust maliyet denemesi tamsayili cozum vermedi.")
    if float(hi_summary["objective_tl"]) < no_storage_objective_tl:
        print("\nUYARI: Verilen ust sinira kadar break-even bulunamadi; depolama hala daha ucuz gorunuyor.")
        return hi_summary

    for _ in range(iterations):
        mid = 0.5 * (lo + hi)
        mid_summary = solve_at(mid)
        if not usable(mid_summary):
            raise RuntimeError(f"Break-even ara denemesi tamsayili cozum vermedi: {mid:.4f} USD/kWh.")
        if float(mid_summary["objective_tl"]) <= no_storage_objective_tl:
            lo = mid
            lo_summary = mid_summary
        else:
            hi = mid
            hi_summary = mid_summary

    final_summary = solve_at(lo, write_csv=True, print_this_summary=True)
    final_summary["break_even_base_cost_usd_per_kwh"] = lo
    final_summary["break_even_energy_cost_usd_per_kwh"] = lo * 0.39
    final_summary["break_even_power_cost_usd_per_kw"] = lo * 0.61 * 4.0
    final_summary["no_storage_reference_objective_tl"] = no_storage_objective_tl

    print("\n=== Break-even sonucu ===")
    print(f"Baz depolama maliyeti: {lo:,.4f} USD/kWh")
    print(f"Kapasite katsayisi: {lo * 0.39:,.4f} USD/kWh")
    print(f"Guc katsayisi: {lo * 0.61 * 4.0:,.4f} USD/kW")
    print(f"Depolamasiz referans: {no_storage_objective_tl:,.4f} TL")
    print(f"Break-even depolamali cozum: {float(final_summary['objective_tl']):,.4f} TL")
    return final_summary


def _gap_rel_values(start: float | str, step: float | str, min_gap: float | str) -> list[tuple[str, float]]:
    current = Decimal(str(start))
    step_dec = Decimal(str(step))
    min_dec = Decimal(str(min_gap))
    if step_dec <= 0:
        raise ValueError("Gap tarama adimi pozitif olmali.")
    if current < min_dec:
        raise ValueError("Baslangic gap_rel, minimum gap_rel degerinden kucuk olamaz.")

    values = []
    while current >= min_dec:
        label = format(current, "f").rstrip("0").rstrip(".")
        values.append((label, float(current)))
        current -= step_dec
    return values


def run_gap_sweep(
    show_params: bool = False,
    output_dir: str | Path = "results/gap_tarama",
    time_limit_s: int | None = 3600,
    solver_msg: bool = False,
    threads: int | None = None,
    detailed_cycling_modes: bool | None = True,
    prevent_simultaneous_storage_binary: bool | None = None,
    symmetry_breaking: bool | None = None,
    vrfb_base_cost_usd_per_kwh: float | None = None,
    start_gap_rel: float | str = "0.0009",
    gap_step: float | str = "0.0002",
    min_gap_rel: float | str = "0.0001",
    gap_rel: float | str | None = None,
    max_runtime_hours: float | None = 8.0,
    write_csv: bool = False,
) -> dict[str, float | str]:
    """Gap_rel degerlerini azaltarak depolamali/depolamasiz Excel sonuclari uretir."""

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    if gap_rel is not None:
        start_gap_rel = gap_rel
    gap_values = _gap_rel_values(start_gap_rel, gap_step, min_gap_rel)
    scenario_order = [ENERJI_DEPOLAMALI, ENERJI_DEPOLAMASIZ]
    started_at = time.monotonic()
    deadline = (
        started_at + max_runtime_hours * 3600.0
        if max_runtime_hours is not None and max_runtime_hours > 0
        else None
    )
    summaries: list[dict[str, Any]] = []

    def configure(params: ModelParameters) -> None:
        if detailed_cycling_modes is not None:
            params.detailed_cycling_modes = detailed_cycling_modes
        if prevent_simultaneous_storage_binary is not None:
            params.prevent_simultaneous_storage_binary = prevent_simultaneous_storage_binary
        if symmetry_breaking is not None:
            params.symmetry_breaking = symmetry_breaking
        if vrfb_base_cost_usd_per_kwh is not None:
            set_vrfb_base_cost(params, vrfb_base_cost_usd_per_kwh)

    for gap_label, gap_rel in gap_values:
        for scenario in scenario_order:
            if deadline is not None:
                remaining_s = int(deadline - time.monotonic())
                if remaining_s <= 0:
                    print("\nGap tarama toplam sure sinirina ulasti; yeni cozum baslatilmadi.")
                    break
                effective_time_limit_s = min(time_limit_s, remaining_s) if time_limit_s is not None else remaining_s
            else:
                effective_time_limit_s = time_limit_s

            params = ModelParameters(scenario=scenario)
            configure(params)
            suffix = f"{scenario}_{gap_label}"
            print(
                f"\n=== Gap tarama cozum basliyor: {scenario}, "
                f"gap_rel={gap_label}, time_limit={effective_time_limit_s} s ==="
            )
            if show_params:
                print_parameter_explanations(params)

            solve_started_at = time.monotonic()
            try:
                summary = solve_model(
                    params,
                    output_dir=output_path,
                    solver_msg=solver_msg,
                    time_limit_s=effective_time_limit_s,
                    gap_rel=gap_rel,
                    threads=threads,
                    write_csv=write_csv,
                    write_excel=True,
                    output_name_suffix=suffix,
                    excel_name_suffix=suffix,
                    print_summary=True,
                )
                elapsed_s = time.monotonic() - solve_started_at
                summary["elapsed_s"] = elapsed_s
                summaries.append(
                    {
                        "scenario": scenario,
                        "gap_rel": gap_rel,
                        "status": summary.get("status", ""),
                        "objective_tl": summary.get("objective_tl", ""),
                        "storage_energy_mwh": summary.get("storage_energy_mwh", ""),
                        "storage_power_mw": summary.get("storage_power_mw", ""),
                        "max_binary_integrality_error": summary.get("max_binary_integrality_error", ""),
                        "elapsed_s": elapsed_s,
                        "excel_path": summary.get("excel_path", ""),
                    }
                )
            except Exception as exc:
                elapsed_s = time.monotonic() - solve_started_at
                print(f"\nUYARI: {scenario} gap_rel={gap_label} cozumunde hata alindi: {exc}")
                summaries.append(
                    {
                        "scenario": scenario,
                        "gap_rel": gap_rel,
                        "status": "ERROR",
                        "objective_tl": "",
                        "storage_energy_mwh": "",
                        "storage_power_mw": "",
                        "max_binary_integrality_error": "",
                        "elapsed_s": elapsed_s,
                        "excel_path": "",
                        "error": str(exc),
                    }
                )
                continue
        else:
            continue
        break

    if summaries:
        summary_fieldnames = list(summaries[0].keys())
        for row in summaries:
            for key in row:
                if key not in summary_fieldnames:
                    summary_fieldnames.append(key)
        summary_rows = [summary_fieldnames] + [[row.get(key, "") for key in summary_fieldnames] for row in summaries]
        sweep_summary_path = output_path / "GAP_TARAMA_OZET.xlsx"
        _write_simple_xlsx(sweep_summary_path, [("Gap_Sweep_Summary", summary_rows)])
        print(f"\nGap tarama ozet Excel: {sweep_summary_path.resolve()}")

    total_elapsed_s = time.monotonic() - started_at
    return {
        "status": "Completed",
        "completed_solves": float(len(summaries)),
        "elapsed_s": total_elapsed_s,
        "output_dir": str(output_path.resolve()),
    }


@dataclass(frozen=True)
class XlsxFormula:
    formula: str


def _xlsx_col_name(col_idx: int) -> str:
    name = ""
    while col_idx:
        col_idx, remainder = divmod(col_idx - 1, 26)
        name = chr(65 + remainder) + name
    return name


def _xlsx_cell_xml(row_idx: int, col_idx: int, value: Any) -> str:
    cell_ref = f"{_xlsx_col_name(col_idx)}{row_idx}"
    if value is None or value == "":
        return ""
    if isinstance(value, XlsxFormula):
        formula = value.formula[1:] if value.formula.startswith("=") else value.formula
        return f'<c r="{cell_ref}"><f>{xml_escape(formula)}</f></c>'
    if isinstance(value, bool):
        return f'<c r="{cell_ref}" t="b"><v>{1 if value else 0}</v></c>'
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isfinite(float(value)):
            return f'<c r="{cell_ref}"><v>{float(value):.15g}</v></c>'
        value = str(value)
    text = xml_escape(str(value))
    return f'<c r="{cell_ref}" t="inlineStr"><is><t>{text}</t></is></c>'


def _xlsx_sheet_xml(rows: list[list[Any]]) -> str:
    row_xml = []
    for row_idx, row in enumerate(rows, start=1):
        cells = [_xlsx_cell_xml(row_idx, col_idx, value) for col_idx, value in enumerate(row, start=1)]
        row_xml.append(f'<row r="{row_idx}">{"".join(cell for cell in cells if cell)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData>'
        f'{"".join(row_xml)}'
        '</sheetData>'
        '</worksheet>'
    )


def _safe_sheet_name(name: str, used_names: set[str]) -> str:
    cleaned = "".join("_" if char in r'[]:*?/\\' else char for char in name).strip() or "Sheet"
    cleaned = cleaned[:31]
    candidate = cleaned
    counter = 1
    while candidate in used_names:
        suffix = f"_{counter}"
        candidate = f"{cleaned[:31 - len(suffix)]}{suffix}"
        counter += 1
    used_names.add(candidate)
    return candidate


def _write_simple_xlsx(path: Path, sheets: list[tuple[str, list[list[Any]]]]) -> None:
    used_names: set[str] = set()
    safe_sheets = [(_safe_sheet_name(name, used_names), rows) for name, rows in sheets]
    sheet_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for idx, _sheet in enumerate(safe_sheets, start=1)
    )
    workbook_sheets = "".join(
        f'<sheet name="{xml_escape(name)}" sheetId="{idx}" r:id="rId{idx}"/>'
        for idx, (name, _rows) in enumerate(safe_sheets, start=1)
    )
    workbook_rels = "".join(
        f'<Relationship Id="rId{idx}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{idx}.xml"/>'
        for idx, _sheet in enumerate(safe_sheets, start=1)
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f"{sheet_overrides}"
            "</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        archive.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{workbook_sheets}</sheets>"
            '<calcPr calcMode="auto"/>'
            "</workbook>",
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{workbook_rels}"
            "</Relationships>",
        )
        for idx, (_name, rows) in enumerate(safe_sheets, start=1):
            archive.writestr(f"xl/worksheets/sheet{idx}.xml", _xlsx_sheet_xml(rows))


def _summary_rows(params: ModelParameters, summary: dict[str, float | str]) -> tuple[list[list[Any]], int]:
    summary_items = [
        ("scenario", params.scenario),
        ("status", summary.get("status", "")),
        ("requested_gap_rel", summary.get("requested_gap_rel", "")),
        ("objective_tl", summary.get("objective_tl", "")),
        ("fuel_cost_tl", summary.get("fuel_cost_tl", "")),
        ("cycling_cost_tl", summary.get("cycling_cost_tl", "")),
        ("storage_investment_equivalent_tl", summary.get("storage_investment_equivalent_tl", "")),
        ("storage_degradation_tl", summary.get("storage_degradation_tl", "")),
        ("storage_energy_mwh", summary.get("storage_energy_mwh", "")),
        ("storage_power_mw", summary.get("storage_power_mw", "")),
        ("energy_modules", summary.get("energy_modules", "")),
        ("power_modules", summary.get("power_modules", "")),
        ("max_binary_integrality_error", summary.get("max_binary_integrality_error", "")),
        ("solver_time_limit_s", summary.get("solver_time_limit_s", "")),
        ("solver_threads", summary.get("solver_threads", "")),
        ("detailed_cycling_modes", summary.get("detailed_cycling_modes", "")),
    ]
    rows: list[list[Any]] = [["Run Summary"], [], ["metric", "value"]]
    objective_row = 0
    for key, value in summary_items:
        rows.append([key, value])
        if key == "objective_tl":
            objective_row = len(rows)

    rows.extend(
        [
            [],
            ["Assumptions", ""],
            ["gas_price_tl_per_1000_sm3", params.gas_price_tl_per_1000_sm3],
            ["gas_lhv_mwh_per_1000_sm3", params.gas_lhv_mwh_per_1000_sm3],
            ["usd_to_tl", params.usd_to_tl],
            ["eur_to_tl", params.eur_to_tl],
            ["vrfb_base_cost_usd_per_kwh", params.vrfb_base_cost_usd_per_kwh],
            ["vrfb_cost_usd_per_kwh", params.vrfb_cost_usd_per_kwh],
            ["vrfb_cost_usd_per_kw", params.vrfb_cost_usd_per_kw],
            ["vrfb_life_years", params.vrfb_life_years],
            ["vrfb_life_cycles", params.vrfb_life_cycles],
            ["vrfb_round_trip_efficiency", params.vrfb_round_trip_efficiency],
        ]
    )
    return rows, objective_row


def _cost_breakdown_rows(summary: dict[str, float | str], objective_summary_row: int) -> list[list[Any]]:
    cost_items = [
        ("fuel_cost_tl", "Yakit maliyeti", "gas_price_tl_per_1000_sm3 * fuel_mwh / gas_lhv_mwh_per_1000_sm3"),
        ("cycling_cost_tl", "Toplam cycling maliyeti", "ramp_cost_tl + start_cost_tl + shutdown_cost_tl"),
        ("ramp_cost_tl", "Rampa maliyeti", "sum(ramp mode cost * delta_mode)"),
        ("start_cost_tl", "Start maliyeti", "sum(start mode cost * start_mode)"),
        ("shutdown_cost_tl", "Shutdown maliyeti", "gt_shutdown_cost_eur * stop events * eur_to_tl"),
        ("storage_investment_equivalent_tl", "VRFB yatirim esdegeri", "storage_investment_tl * horizon_days / (life_years * 365)"),
        ("storage_degradation_tl", "VRFB degradation ayari", "storage_cycle_cost_tl - storage_cycle_allowance_value_tl"),
        ("storage_cycle_cost_tl", "VRFB cycle maliyeti", "max(raw usage cycle cost, 30y floor)"),
        ("storage_cycle_cost_raw_tl", "VRFB ham cycle maliyeti", "throughput * selected design degradation coefficient"),
        ("storage_cycle_floor_tl", "VRFB 30 yil floor", "storage_investment_tl * horizon_days / (max_implied_life_years * 365)"),
        ("storage_cycle_allowance_value_tl", "VRFB cycle allowance", "storage_investment_equivalent_tl"),
        ("objective_tl", "Toplam amac fonksiyonu", "fuel_cost_tl + cycling_cost_tl + storage_investment_equivalent_tl + storage_degradation_tl"),
    ]
    rows: list[list[Any]] = [["Cost Breakdown"], [], ["cost_item", "value_tl", "share_of_objective", "calculation_note"]]
    row_by_key: dict[str, int] = {}
    for key, label, note in cost_items:
        excel_row = len(rows) + 1
        row_by_key[key] = excel_row
        value = summary.get(key, "")
        share_formula = XlsxFormula(f"IFERROR(B{excel_row}/Summary!$B${objective_summary_row},0)")
        rows.append([label, value, share_formula, note])

    check_formula = (
        f"Summary!$B${objective_summary_row}"
        f"-B{row_by_key['fuel_cost_tl']}"
        f"-B{row_by_key['cycling_cost_tl']}"
        f"-B{row_by_key['storage_investment_equivalent_tl']}"
        f"-B{row_by_key['storage_degradation_tl']}"
    )
    rows.extend(
        [
            [],
            ["objective_component_check_tl", XlsxFormula(check_formula), "", "0 olmali"],
            ["storage_cycle_delta", summary.get("storage_cycle_delta", ""), "", "equivalent_full_cycles - allowed_cycles"],
            ["storage_equivalent_full_cycles", summary.get("storage_equivalent_full_cycles", ""), "", ""],
            ["storage_allowed_cycles", summary.get("storage_allowed_cycles", ""), "", ""],
        ]
    )
    return rows


def _write_result_xlsx(
    params: ModelParameters,
    variables: dict[str, Any],
    summary: dict[str, float | str],
    xlsx_path: Path,
    value_fn: Any,
    include_dispatch: bool = True,
) -> None:
    summary_sheet, objective_summary_row = _summary_rows(params, summary)
    cost_sheet = _cost_breakdown_rows(summary, objective_summary_row)
    if include_dispatch:
        fieldnames, dispatch_dict_rows = _build_dispatch_rows(params, variables, value_fn)
        dispatch_sheet = [fieldnames] + [[row.get(field, "") for field in fieldnames] for row in dispatch_dict_rows]
    else:
        dispatch_sheet = [["Dispatch not written"], ["Reason", "Binary solution was fractional or unavailable."]]
    _write_simple_xlsx(
        xlsx_path,
        [
            ("Summary", summary_sheet),
            ("Cost_Breakdown", cost_sheet),
            ("Dispatch", dispatch_sheet),
        ],
    )


def _build_dispatch_rows(params: ModelParameters, variables: dict[str, Any], value_fn: Any) -> tuple[list[str], list[dict[str, Any]]]:
    blocks = range(params.n_blocks)
    gts = range(params.gt_per_block)
    times = range(len(params.demand_mw))

    fieldnames = [
        "hour",
        "demand_mw",
        "total_gt_mw",
        "total_st_mw",
        "charge_mwh",
        "discharge_mwh",
        "soc_mwh",
        "storage_net_to_grid_mw",
        "supplied_mw",
        "plant_efficiency",
        "gt_units_on",
        "st_units_on",
    ]
    for b in blocks:
        block = f"B{b + 1}"
        fieldnames.extend(
            [
                f"{block}_total_gt_mw",
                f"{block}_st_mw",
                f"{block}_steam_index",
                f"{block}_st_readiness_h",
                f"{block}_st_on",
                f"{block}_st_start",
                f"{block}_st_stop",
                f"{block}_block_efficiency",
            ]
        )
        for g in gts:
            gt = f"{block}_GT{g + 1}"
            fieldnames.extend(
                [
                    f"{gt}_on",
                    f"{gt}_start",
                    f"{gt}_stop",
                    f"{gt}_p_mw",
                    f"{gt}_fuel_mwth",
                    f"{gt}_off_hours",
                    f"{gt}_delta_mw",
                    f"{gt}_ramp_speed_mw_per_min",
                    f"{gt}_ramp_mode",
                    f"{gt}_start_mode",
                ]
            )

    rows: list[dict[str, Any]] = []
    for t in times:
        total_gt = sum(value_fn(variables["p_gt"][b, g, t]) for b in blocks for g in gts)
        total_st = sum(value_fn(variables["p_st"][b, t]) for b in blocks)
        charge = value_fn(variables["charge"][t])
        discharge = value_fn(variables["discharge"][t])
        storage_net = (params.vrfb_round_trip_efficiency * discharge - charge) / params.delta_t_h
        supplied = total_gt + total_st + storage_net
        gt_units_on = sum(round(value_fn(variables["u_gt"][b, g, t])) for b in blocks for g in gts)
        st_units_on = sum(round(value_fn(variables["u_st"][b, t])) for b in blocks)

        plant_fuel = 0.0
        for b in blocks:
            plant_fuel += sum(value_fn(variables["f_gt"][b, g, t]) for g in gts)
        plant_efficiency = (total_gt + total_st) / plant_fuel if plant_fuel > 1e-9 else 0.0

        row = {
            "hour": t,
            "demand_mw": params.demand_mw[t],
            "total_gt_mw": total_gt,
            "total_st_mw": total_st,
            "charge_mwh": charge,
            "discharge_mwh": discharge,
            "soc_mwh": value_fn(variables["soc"][t]),
            "storage_net_to_grid_mw": storage_net,
            "supplied_mw": supplied,
            "plant_efficiency": plant_efficiency,
            "gt_units_on": gt_units_on,
            "st_units_on": st_units_on,
        }

        for b in blocks:
            block = f"B{b + 1}"
            block_gt = sum(value_fn(variables["p_gt"][b, g, t]) for g in gts)
            block_st = value_fn(variables["p_st"][b, t])
            block_fuel = sum(value_fn(variables["f_gt"][b, g, t]) for g in gts)
            block_efficiency = (block_gt + block_st) / block_fuel if block_fuel > 1e-9 else 0.0
            row.update(
                {
                    f"{block}_total_gt_mw": block_gt,
                    f"{block}_st_mw": block_st,
                    f"{block}_steam_index": value_fn(variables["steam_index"][b, t]),
                    f"{block}_st_readiness_h": value_fn(variables["readiness"][b, t]),
                    f"{block}_st_on": round(value_fn(variables["u_st"][b, t])),
                    f"{block}_st_start": round(value_fn(variables["y_st"][b, t])),
                    f"{block}_st_stop": round(value_fn(variables["z_st"][b, t])),
                    f"{block}_block_efficiency": block_efficiency,
                }
            )

            for g in gts:
                gt = f"{block}_GT{g + 1}"
                selected_ramp = ""
                if params.detailed_cycling_modes:
                    for mode in RAMP_MODES:
                        if value_fn(variables["ramp_mode"][b, g, t, mode]) > 0.5:
                            selected_ramp = mode
                            break
                elif value_fn(variables["delta_on"][b, g, t]) > 1e-6:
                    speed = value_fn(variables["ramp_speed"][b, g, t])
                    for mode in RAMP_MODES:
                        _low, high = params.ramp_mode_limits_mw_per_min[mode]
                        if speed <= high + 1e-6:
                            selected_ramp = mode
                            break

                selected_start = ""
                if params.detailed_cycling_modes:
                    for mode in START_MODES:
                        if value_fn(variables["start_mode"][b, g, t, mode]) > 0.5:
                            selected_start = mode
                            break
                elif round(value_fn(variables["y_gt"][b, g, t])):
                    off_prev = params.initial_gt_off_h if t == 0 else value_fn(variables["off_hours"][b, g, t - 1])
                    if off_prev <= params.hot_start_max_off_h + 1e-6:
                        selected_start = "HOT"
                    elif off_prev <= params.warm_start_max_off_h + 1e-6:
                        selected_start = "WARM"
                    else:
                        selected_start = "COLD"
                row.update(
                    {
                        f"{gt}_on": round(value_fn(variables["u_gt"][b, g, t])),
                        f"{gt}_start": round(value_fn(variables["y_gt"][b, g, t])),
                        f"{gt}_stop": round(value_fn(variables["z_gt"][b, g, t])),
                        f"{gt}_p_mw": value_fn(variables["p_gt"][b, g, t]),
                        f"{gt}_fuel_mwth": value_fn(variables["f_gt"][b, g, t]),
                        f"{gt}_off_hours": value_fn(variables["off_hours"][b, g, t]),
                        f"{gt}_delta_mw": value_fn(variables["delta_gt"][b, g, t]),
                        f"{gt}_ramp_speed_mw_per_min": value_fn(variables["ramp_speed"][b, g, t]),
                        f"{gt}_ramp_mode": selected_ramp,
                        f"{gt}_start_mode": selected_start,
                    }
                )
        rows.append(row)
    return fieldnames, rows


def _write_dispatch_csv(params: ModelParameters, variables: dict[str, Any], csv_path: Path, value_fn: Any) -> None:
    fieldnames, rows = _build_dispatch_rows(params, variables, value_fn)
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Ambarli CCGT + VRFB MILP modeli")
    parser.add_argument(
        "--scenario",
        choices=[ENERJI_DEPOLAMASIZ, ENERJI_DEPOLAMALI, ENERJI_DEPOLAMALI_BREAKEVEN, KARSILASTIR, GAP_TARAMA],
        default=ENERJI_DEPOLAMALI,
        help="Depolamali veya depolamasiz senaryo secimi.",
    )
    parser.add_argument("--output-dir", type=Path, default=Path("results"), help="Sonuc klasoru.")
    parser.add_argument("--time-limit", type=int, default=None, help="CBC cozum zaman limiti [s]. Tek cozum varsayilan 300, gap tarama varsayilan 3600.")
    parser.add_argument("--gap-rel", type=float, default=0.001, help="CBC goreli MIP gap hedefi. Ornek: 0.005 = %%0.5.")
    parser.add_argument("--threads", type=int, default=None, help="CBC thread sayisi. Bos birakilirsa solver varsayilani kullanilir.")
    parser.add_argument("--detailed-cycling-modes", dest="detailed_cycling_modes", action="store_true", default=None, help="Detayli FAS/MED/SLO ve HOT/WARM/COLD mode binary'lerini ac.")
    parser.add_argument("--fast-cycling-modes", dest="detailed_cycling_modes", action="store_false", help="Detayli cycling mode binary'lerini kapat ve hizli temsili maliyetleri kullan.")
    parser.add_argument("--prevent-simultaneous-storage-binary", action="store_true", help="Charge/discharge ayni saat olmasin diye ek binary kullan.")
    parser.add_argument("--no-symmetry-breaking", action="store_true", help="GT/ST siralama kisitlarini kapat.")
    parser.add_argument("--vrfb-base-cost", type=float, default=None, help="VRFB baz maliyeti [USD/kWh]. Enerji/guc katsayilari bundan turetilir.")
    parser.add_argument("--no-storage-objective", type=float, default=None, help="Break-even icin depolamasiz referans maliyeti [TL].")
    parser.add_argument("--break-even-iterations", type=int, default=8, help="Break-even binary search iterasyon sayisi.")
    parser.add_argument("--gap-sweep-start", default="0.0009", help="Gap tarama baslangic gap_rel degeri.")
    parser.add_argument("--gap-sweep-step", default="0.0002", help="Her gap tarama iterasyonunda azaltilacak gap_rel miktari.")
    parser.add_argument("--gap-sweep-min", default="0.0001", help="Gap tarama minimum gap_rel degeri.")
    parser.add_argument("--sweep-max-hours", type=float, default=8.0, help="Gap tarama toplam calisma sure siniri [saat].")
    parser.add_argument("--sweep-write-csv", action="store_true", help="Gap taramada Excel'e ek olarak CSV de yaz.")
    parser.add_argument("--solver-msg", action="store_true", help="CBC solver loglarini goster.")
    parser.add_argument("--show-params", action="store_true", help="Modeli cozmeden once parametre aciklamalarini yazdir.")
    parser.add_argument("--no-solve", action="store_true", help="Sadece parametreleri goster, MILP cozme.")
    # Colab/Jupyter kernel'i script'e kendi "-f kernel.json" argumanini ekler.
    # parse_known_args bu notebook argumanlarini yoksayip normal CLI kullanimini korur.
    args, _unknown = parser.parse_known_args()
    return args


def main() -> None:
    args = parse_args()
    if args.scenario == GAP_TARAMA:
        run_gap_sweep(
            show_params=args.show_params,
            output_dir=args.output_dir / "gap_tarama" if args.output_dir == Path("results") else args.output_dir,
            time_limit_s=args.time_limit if args.time_limit is not None else 3600,
            solver_msg=args.solver_msg,
            threads=args.threads,
            detailed_cycling_modes=args.detailed_cycling_modes if args.detailed_cycling_modes is not None else True,
            prevent_simultaneous_storage_binary=args.prevent_simultaneous_storage_binary,
            symmetry_breaking=not args.no_symmetry_breaking,
            vrfb_base_cost_usd_per_kwh=args.vrfb_base_cost,
            start_gap_rel=args.gap_sweep_start,
            gap_step=args.gap_sweep_step,
            min_gap_rel=args.gap_sweep_min,
            max_runtime_hours=args.sweep_max_hours,
            write_csv=args.sweep_write_csv,
        )
        return

    if args.scenario == KARSILASTIR:
        run_storage_comparison(
            show_params=args.show_params,
            output_dir=args.output_dir,
            time_limit_s=args.time_limit if args.time_limit is not None else 1200,
            solver_msg=args.solver_msg,
            gap_rel=args.gap_rel,
            threads=args.threads,
            detailed_cycling_modes=args.detailed_cycling_modes,
            prevent_simultaneous_storage_binary=args.prevent_simultaneous_storage_binary,
            symmetry_breaking=not args.no_symmetry_breaking,
            vrfb_base_cost_usd_per_kwh=args.vrfb_base_cost,
        )
        return

    if args.scenario == ENERJI_DEPOLAMALI_BREAKEVEN:
        run_break_even_storage(
            no_storage_objective_tl=args.no_storage_objective,
            iterations=args.break_even_iterations,
            show_params=args.show_params,
            output_dir=args.output_dir,
            time_limit_s=args.time_limit if args.time_limit is not None else 900,
            solver_msg=args.solver_msg,
            gap_rel=args.gap_rel,
            threads=args.threads,
            detailed_cycling_modes=args.detailed_cycling_modes,
            prevent_simultaneous_storage_binary=args.prevent_simultaneous_storage_binary,
            symmetry_breaking=not args.no_symmetry_breaking,
        )
        return

    params = ModelParameters(scenario=args.scenario)
    if args.detailed_cycling_modes is not None:
        params.detailed_cycling_modes = args.detailed_cycling_modes
    params.prevent_simultaneous_storage_binary = args.prevent_simultaneous_storage_binary
    params.symmetry_breaking = not args.no_symmetry_breaking
    if args.vrfb_base_cost is not None:
        set_vrfb_base_cost(params, args.vrfb_base_cost)
    if args.show_params:
        print_parameter_explanations(params)
    if args.no_solve:
        return
    solve_model(
        params,
        output_dir=args.output_dir,
        solver_msg=args.solver_msg,
        time_limit_s=args.time_limit if args.time_limit is not None else 300,
        gap_rel=args.gap_rel,
        threads=args.threads,
    )


if __name__ == "__main__":
    main()
