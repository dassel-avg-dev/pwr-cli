# `pwr` — CPU & Dedicated GPU Power Configuration CLI

Lightweight Windows CLI tool for controlling **both CPU and NVIDIA dGPU** power profiles (`low`, `balance`, `performance`) on **AC and battery**, keeping workloads on the dedicated RTX GPU without disabling the integrated GPU.

## Install

```powershell
python -m pip install --no-build-isolation -e .
```

## Usage

```powershell
pwr                          # Show current power & GPU status
pwr status --json            # Machine-readable status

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
