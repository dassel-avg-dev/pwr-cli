# `pwr` CPU & Dedicated GPU Power Configuration CLI

Lightweight Windows CLI tool for controlling **both CPU and NVIDIA dGPU** power profiles (`low`, `balance`, `performance`) on **AC and battery**, keeping workloads on the dedicated RTX GPU without disabling the integrated GPU.

## Screenshots

### Status Dashboard (`pwr status`)

![pwr status](docs/screenshots/pwr-status.png)

### Environment & Hardware Checks (`pwr check`)

![pwr check](docs/screenshots/pwr-check.png)

<details>
<summary>Dry-Run Preview (<code>pwr performance --dry-run</code>)</summary>

![pwr performance dry-run](docs/screenshots/pwr-performance-dry-run.png)

</details>

## Install

```powershell
python -m pip install --no-build-isolation -e .
```

## Usage

```powershell
pwr                          # Show current power & GPU status
pwr status --json            # Machine-readable status
pwr check                    # Verify OS, Python, NVAPI, powercfg & hardware constraints
pwr check --json             # Machine-readable constraint check (exit 1 on blocking failure)

pwr low                      # CPU + dGPU low power (dGPU still preferred on battery)
pwr balance                  # CPU + dGPU balanced (dGPU preferred on battery)
pwr performance              # CPU + dGPU max performance (AC & battery)

pwr cpu <low|balance|performance>
pwr gpu <low|balance|performance|auto>

pwr app list                 # List per-app Windows GPU preferences
pwr app add <exe>            # Pin app to RTX dGPU (default)
pwr app remove <exe>         # Remove app GPU preference

pwr restore                  # Revert to pre-tool baseline (~/.pwr/baseline.json)
```

Add `--dry-run` to any profile or `restore` command to preview changes without applying them.

## Constraints & Why This Only Works on This Machine

Run `pwr check` (or `pwr check --json`) at any time to verify which requirements are met on your machine. Blocking checks exit with code `1` if unmet; soft/hardware checks emit warnings.

### Hard & Soft Requirements

| Requirement | Level | Details |
| --- | --- | --- |
| **OS: Windows 10 / 11** | Hard | Depends exclusively on Windows APIs and tools: `powercfg.exe`, `powrprof.dll`, `kernel32.dll`, `winreg`, and `nvapi64.dll`. |
| **64-bit Python 3.11+** | Hard | 64-bit pointer width is required to load `nvapi64.dll` via `ctypes` (32-bit Python cannot load it). Zero external runtime dependencies. |
| **NVIDIA Hybrid Optimus GPU + `nvapi64.dll`** | Hard | Loads `nvapi64.dll` to read and write NVIDIA DRS base-profile settings (`SHIM_MCCOMPAT`, `SHIM_RENDERING_MODE`, `PREFERRED_PSTATE`). |
| **Exposed `powercfg` GUIDs** | Hard | Queries and modifies AC/DC indices on `SCHEME_CURRENT` for `SUB_SWITCHABLE_GFX`, `PERFEPP`, `PERFBOOSTMODE`, `PROCFREQMAX`, `PCIE_ASPM`, and `SYSCOOLPOL` (plus `PROCTHROTTLEMIN` / `PROCTHROTTLEMAX`). |
| **`nvidia-smi`** | Optional (Soft) | Used for live RTX telemetry (P-state, wattage, temperature, utilization, clocks) in `pwr` / `pwr status` and hardware detection in `pwr check`. |
| **DRS folder write permissions** | Soft | `C:\ProgramData\NVIDIA Corporation\Drs` must be writable to persist NVIDIA DRS changes without Administrator elevation. |

### Why It Is Specific to This Machine (HP Victus 15-fb3xxx)

- **Hybrid Optimus without a hardware MUX switch**: The internal panel (`DISPLAY\AUOF7AD`) is physically wired to the AMD Radeon 740M iGPU (`display_active: Disabled` on the RTX 4050). Disabling the iGPU breaks brightness control, refresh rate switching, and Optimus display pass-through. Keeping workloads on the dGPU on battery therefore relies on Windows Switchable Dynamic Graphics + NVIDIA DRS + per-app DirectX preferences rather than disabling the iGPU.
- **Modern Standby (S0ix) single `Balanced` scheme & OEM-exposed GUIDs**: This laptop uses a single Modern Standby `Balanced` power plan and exposes hidden OEM/CPPC `powercfg` GUIDs (`SUB_SWITCHABLE_GFX`, `PERFEPP`, `PERFBOOSTMODE`, `PROCFREQMAX`, `PCIE_ASPM`, `SYSCOOLPOL`). Desktops, non-Optimus laptops, or CPUs without CPPC may not expose these GUIDs.
- **NVIDIA driver 621.01 & DRS folder ACLs**: `pwr` runs without Administrator elevation on this machine because `C:\ProgramData\NVIDIA Corporation\Drs` has `Everyone:(F)` permissions. Other Windows or driver installations with tighter ACLs may require an elevated Administrator terminal to save DRS settings.
- **Hardware-specific profile calibration**: The `low` profile's 2500 MHz CPU frequency cap (`PROCFREQMAX`), Energy Performance Preference (`PERFEPP`) targets (80% / 40% / 0%), boost modes, and RTX 4050 (40W / 50W) power assumptions were calibrated specifically for this AMD Ryzen + RTX 4050 laptop.

### Known OS & Firmware Ceilings

- **Modern Standby overlay rejection (code 87)**: Windows 11 / HP OEM Modern Standby rejects `PowerSetActiveOverlayScheme(ded574b5-44a0-4278-8e4c-775c488f5906)` (`Best Performance`) with error code `87`. `pwr` handles this gracefully by skipping the overlay while still applying all `powercfg` and NVAPI settings directly.
- **Firmware battery wattage cap**: HP/NVIDIA firmware enforces a hardware DC wattage cap on the RTX 4050 while on battery (~25–35W) that software and driver settings cannot bypass.
- **Windows 11 DX12 / UWP GPU overrides**: Windows 11's graphics scheduler for DX12 and UWP apps can override NVIDIA DRS global settings. Pin those executables explicitly with `pwr app add <exe>` (writes `GpuPreference=2;` under `HKCU\Software\Microsoft\DirectX\UserGpuPreferences`).
