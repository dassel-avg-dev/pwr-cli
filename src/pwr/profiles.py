"""Power profile definitions, Windows GUIDs, and NVIDIA DRS constants."""

from dataclasses import dataclass

# Windows powercfg subgroups and settings
SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"
PROCTHROTTLEMIN = "893dee8e-2bef-41e0-89c6-b55d0929964c"
PROCTHROTTLEMAX = "bc5038f7-23e0-4960-96da-33abaf5935ec"
PERFBOOSTMODE = "be337238-0d82-4146-a960-4f3749d470c7"
PERFEPP = "36687f9e-e3a5-4dbf-b1dc-15eb381c6863"
PROCFREQMAX = "75b0ae3f-bce0-45a7-8c89-c9611c25e100"
SYSCOOLPOL = "94d3a615-a899-4ac5-ae2b-e4d8f634367f"

SUB_SWITCHABLE_GFX = "e276e160-7cb0-43c6-b20b-73f5dce39954"
SWITCHABLE_GLOBAL = "a1662ab2-9d34-4e53-ba8b-2639b9e20857"

SUB_PCIEXPRESS = "501a4d13-42af-4429-9fd1-a8218c268e20"
PCIE_ASPM = "ee12f906-d277-404b-b6da-e5fa1a576df5"

# Windows Power Mode overlays (powrprof.dll)
OVERLAY_LOW = "961cc777-2547-4f9d-8174-7d86181b8a7a"
OVERLAY_BALANCE = "00000000-0000-0000-0000-000000000000"
OVERLAY_PERFORMANCE = "ded574b5-44a0-4278-8e4c-775c488f5906"

# NVIDIA DRS base-profile setting IDs
SHIM_MCCOMPAT_ID = 0x10F9DC81
SHIM_RENDERING_MODE_ID = 0x10F9DC84
PREFERRED_PSTATE_ID = 0x1057EB71

TRACKED_POWERCFG_SETTINGS: dict[str, tuple[str, str]] = {
    "proc_min": (SUB_PROCESSOR, PROCTHROTTLEMIN),
    "proc_max": (SUB_PROCESSOR, PROCTHROTTLEMAX),
    "proc_boost": (SUB_PROCESSOR, PERFBOOSTMODE),
    "proc_epp": (SUB_PROCESSOR, PERFEPP),
    "proc_freq_max": (SUB_PROCESSOR, PROCFREQMAX),
    "cooling": (SUB_PROCESSOR, SYSCOOLPOL),
    "switchable_gfx": (SUB_SWITCHABLE_GFX, SWITCHABLE_GLOBAL),
    "pcie_aspm": (SUB_PCIEXPRESS, PCIE_ASPM),
}

TRACKED_DRS_IDS: tuple[int, ...] = (
    SHIM_MCCOMPAT_ID,
    SHIM_RENDERING_MODE_ID,
    PREFERRED_PSTATE_ID,
)

OVERLAY_LABELS = {
    OVERLAY_LOW: "Best Power Efficiency",
    OVERLAY_BALANCE: "Balanced",
    OVERLAY_PERFORMANCE: "Best Performance",
}

BOOST_LABELS = {
    0: "Disabled",
    1: "Enabled",
    2: "Aggressive",
    3: "Efficient Enabled",
    4: "Efficient Aggressive",
    5: "Aggressive At Guaranteed",
    6: "Efficient Aggressive At Guaranteed",
}

COOLING_LABELS = {
    0: "Passive",
    1: "Active",
}

SWITCHABLE_LABELS = {
    0: "Force power-saving graphics",
    1: "Optimize power savings",
    2: "Optimize performance",
    3: "Maximize performance",
}

ASPM_LABELS = {
    0: "Off",
    1: "Moderate power savings",
    2: "Maximum power savings",
}

PSTATE_LABELS = {
    0: "Adaptive",
    1: "Prefer Maximum Performance",
    5: "Optimal Power",
}

PREFERRED_GPU_LABELS = {
    None: "Auto-select (unset)",
    0: "Auto-select",
    1: "High-Performance NVIDIA",
}


@dataclass(frozen=True)
class CpuProfile:
    """CPU power configuration applied symmetrically to AC and DC."""

    name: str
    overlay_guid: str
    proc_min: int
    proc_max: int
    proc_boost: int
    proc_epp: int
    proc_freq_max: int
    cooling: int


@dataclass(frozen=True)
class GpuProfile:
    """GPU + PCIe configuration applied to AC, DC, and NVIDIA DRS."""

    name: str
    switchable_ac: int
    switchable_dc: int
    pcie_aspm: int
    shim_mccompat: int | None
    shim_rendering_mode: int | None
    preferred_pstate: int


CPU_PROFILES: dict[str, CpuProfile] = {
    "low": CpuProfile(
        name="low",
        overlay_guid=OVERLAY_LOW,
        proc_min=5,
        proc_max=70,
        proc_boost=0,
        proc_epp=80,
        proc_freq_max=2500,
        cooling=0,
    ),
    "balance": CpuProfile(
        name="balance",
        overlay_guid=OVERLAY_BALANCE,
        proc_min=20,
        proc_max=100,
        proc_boost=3,
        proc_epp=40,
        proc_freq_max=0,
        cooling=1,
    ),
    "performance": CpuProfile(
        name="performance",
        overlay_guid=OVERLAY_PERFORMANCE,
        proc_min=100,
        proc_max=100,
        proc_boost=2,
        proc_epp=0,
        proc_freq_max=0,
        cooling=1,
    ),
}

GPU_PROFILES: dict[str, GpuProfile] = {
    "low": GpuProfile(
        name="low",
        switchable_ac=2,
        switchable_dc=2,
        pcie_aspm=1,
        shim_mccompat=1,
        shim_rendering_mode=1,
        preferred_pstate=5,
    ),
    "balance": GpuProfile(
        name="balance",
        switchable_ac=3,
        switchable_dc=3,
        pcie_aspm=0,
        shim_mccompat=1,
        shim_rendering_mode=1,
        preferred_pstate=0,
    ),
    "performance": GpuProfile(
        name="performance",
        switchable_ac=3,
        switchable_dc=3,
        pcie_aspm=0,
        shim_mccompat=1,
        shim_rendering_mode=1,
        preferred_pstate=1,
    ),
    "auto": GpuProfile(
        name="auto",
        switchable_ac=2,
        switchable_dc=1,
        pcie_aspm=2,
        shim_mccompat=None,
        shim_rendering_mode=None,
        preferred_pstate=0,
    ),
}


def detect_cpu_profile(
    powercfg_vals: dict[str, tuple[int, int]],
    overlay_guid: str,
) -> str:
    """Return matching CPU profile name or 'custom'."""
    for name, prof in CPU_PROFILES.items():
        if (
            overlay_guid.lower() == prof.overlay_guid.lower()
            and powercfg_vals.get("proc_min") == (prof.proc_min, prof.proc_min)
            and powercfg_vals.get("proc_max") == (prof.proc_max, prof.proc_max)
            and powercfg_vals.get("proc_boost") == (prof.proc_boost, prof.proc_boost)
            and powercfg_vals.get("proc_epp") == (prof.proc_epp, prof.proc_epp)
            and powercfg_vals.get("proc_freq_max") == (prof.proc_freq_max, prof.proc_freq_max)
            and powercfg_vals.get("cooling") == (prof.cooling, prof.cooling)
        ):
            return name
    return "custom"


def detect_gpu_profile(
    powercfg_vals: dict[str, tuple[int, int]],
    drs_vals: dict[int, int | None],
) -> str:
    """Return matching GPU profile name or 'custom'."""
    for name, prof in GPU_PROFILES.items():
        if (
            powercfg_vals.get("switchable_gfx") == (prof.switchable_ac, prof.switchable_dc)
            and powercfg_vals.get("pcie_aspm") == (prof.pcie_aspm, prof.pcie_aspm)
            and drs_vals.get(SHIM_MCCOMPAT_ID) == prof.shim_mccompat
            and drs_vals.get(SHIM_RENDERING_MODE_ID) == prof.shim_rendering_mode
            and drs_vals.get(PREFERRED_PSTATE_ID) == prof.preferred_pstate
        ):
            return name
    return "custom"
