# `pwr` CPU & Dedicated GPU Power Configuration CLI

Zero-dependency Windows CLI for controlling **CPU and NVIDIA dGPU** power profiles (`low`, `balance`, `performance`) on **AC and battery**, keeping workloads on the dedicated RTX GPU without disabling the integrated GPU.

## Screenshots

![pwr status](docs/screenshots/pwr-status.png)

<details>
<summary>Environment Checks (<code>pwr check</code>) &amp; Dry-Run Preview (<code>pwr performance --dry-run</code>)</summary>

![pwr check](docs/screenshots/pwr-check.png)

![pwr performance dry-run](docs/screenshots/pwr-performance-dry-run.png)

</details>

## Install

```powershell
python -m pip install --no-build-isolation -e .
```

## Usage

| Command | Description |
| --- | --- |
| `pwr` / `pwr status [--json]` | Show AC/Battery state, active profiles, CPU/GPU settings, and RTX telemetry |
| `pwr check [--json]` | Verify OS, Python, NVAPI, `powercfg`, and hardware constraints (exit `1` on fail) |
| `pwr low` | Set CPU + dGPU to low power (dGPU still preferred on battery) |
| `pwr balance` | Set CPU + dGPU to balanced (dGPU preferred on battery) |
| `pwr performance` | Set CPU + dGPU to max performance (AC & battery) |
| `pwr cpu <low\|balance\|performance>` | Set CPU power profile only |
| `pwr gpu <low\|balance\|performance\|auto>` | Set dGPU power profile only (`auto` restores Windows/driver defaults) |
| `pwr app list` | List per-app Windows DirectX GPU preferences |
| `pwr app add <exe> [--gpu dgpu\|igpu\|auto]` | Pin an executable to a GPU (defaults to `dgpu`) |
| `pwr app remove <exe>` | Remove an executable's explicit GPU preference |
| `pwr uv curve [--all] [--json]` | Show current GPU core/mem offsets and stock V/F curve |
| `pwr uv <battery\|efficient\|max>` | Apply zero-install GPU undervolt preset (requires Admin) |
| `pwr uv set --core MHz --max-clock MHz [--mem MHz]` | Apply custom GPU offsets and max clock cap (requires Admin) |
| `pwr uv reset` | Reset GPU clock lock and offsets to stock (requires Admin) |
| `pwr monitor [--label NAME] [--duration SEC] [--score NUM] [--save]` | Log 1 Hz GPU perf-per-watt telemetry (`--compare` to rank runs) |
| `pwr restore` | Revert to the pre-tool baseline (`~/.pwr/baseline.json`) |

> Add `--dry-run` to `low`, `balance`, `performance`, `cpu`, `gpu`, or `restore` to preview changes without applying them.

## Constraints & Machine Compatibility

Run `pwr check` at any time to verify requirements on your machine.

### Requirements

| Requirement | Level | Details |
| --- | --- | --- |
| **OS: Windows 10 / 11** | Hard | Uses `powercfg.exe`, `powrprof.dll`, `kernel32.dll`, `winreg`, and `nvapi64.dll`. |
| **64-bit Python 3.11+** | Hard | 64-bit pointer width required to load `nvapi64.dll` via `ctypes`. |
| **NVIDIA Hybrid Optimus + `nvapi64.dll`** | Hard | Reads/writes NVIDIA DRS base-profile settings (`SHIM_MCCOMPAT`, `SHIM_RENDERING_MODE`, `PREFERRED_PSTATE`). |
| **Exposed `powercfg` GUIDs** | Hard | Modifies `SCHEME_CURRENT` AC/DC indices for `SUB_SWITCHABLE_GFX`, `PERFEPP`, `PERFBOOSTMODE`, `PROCFREQMAX`, `PCIE_ASPM`, `SYSCOOLPOL`, `PROCTHROTTLEMIN`, `PROCTHROTTLEMAX`. |
| **`nvidia-smi`** | Soft | Optional live RTX telemetry in `pwr status` and GPU name detection in `pwr check`. |
| **DRS folder write access** | Soft | `C:\ProgramData\NVIDIA Corporation\Drs` must be writable to save DRS settings without Admin. |

### Why It Is Specific to This Machine (HP Victus 15-fb3xxx)

| Factor | Details |
| --- | --- |
| **No MUX switch (Optimus)** | Internal panel (`DISPLAY\AUOF7AD`) is wired to the AMD Radeon 740M iGPU (`display_active: Disabled` on RTX 4050). Disabling the iGPU breaks brightness/refresh rate, so dGPU-on-battery uses Switchable Graphics + NVAPI DRS + DirectX preferences. |
| **Modern Standby (S0ix) & OEM GUIDs** | Uses a single `Balanced` power plan with OEM/CPPC `powercfg` GUIDs (`SUB_SWITCHABLE_GFX`, `PERFEPP`, `PERFBOOSTMODE`, `PROCFREQMAX`, `PCIE_ASPM`, `SYSCOOLPOL`) that may be absent on desktops or non-Optimus laptops. |
| **Driver 621.01 & DRS ACLs** | Runs without Admin here because `C:\ProgramData\NVIDIA Corporation\Drs` grants `Everyone:(F)`; tighter ACLs on other systems may require an elevated terminal. |
| **Profile calibration** | `low` 2500 MHz CPU cap, EPP targets (`80%`/`40%`/`0%`), and RTX 4050 (`40W`/`50W`) settings were tuned for this AMD Ryzen + RTX 4050 laptop. |

### Known OS & Firmware Ceilings

| Ceiling | Behavior / Workaround |
| --- | --- |
| **Overlay error code `87`** | Windows 11 / HP Modern Standby rejects `PowerSetActiveOverlayScheme(ded574b5-...)` (`Best Performance`) with code `87`; `pwr` skips the overlay gracefully while still applying all `powercfg` and NVAPI settings. |
| **Firmware battery wattage cap** | HP/NVIDIA firmware enforces a hardware DC wattage cap on the RTX 4050 on battery (~25–35W) that software cannot bypass. |
| **DX12 / UWP GPU overrides** | Windows 11's DX12/UWP scheduler can override global NVIDIA DRS settings; pin those apps explicitly with `pwr app add <exe>`. |
