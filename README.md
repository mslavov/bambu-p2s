# bambu-p2s

A local skill and one-shot Linux CLI for one Bambu Lab P2S (`22E`), one AMS 2 Pro (unit 0), Bambu PLA Basic (GFA00), 0.4 mm nozzle and Textured PEI plate. No cloud account, listener, MCP server, automatic start, raw G-code console or background retry queue. Third-party integration, not an official Bambu product.

## Install

Requires Linux, `uv`, Python 3.13+ and `openssl`. Snapshots also need `ffmpeg`. Slicing requires `bambu-studio` and the BBL presets under `/opt/bambustudio-bin/resources/profiles/BBL`. Inspecting and transferring existing jobs do not require Studio.

### Agent skill

```sh
npx skills add mslavov/bambu-p2s --skill bambu-p2s
```

Choose the agent and scope when prompted. The skill includes the launcher, scripts and Python dependency lockfile. The first run uses `uv` to set up a local virtual environment. This does not add a command to your shell. For example, with a project install in `.agents/skills`:

```sh
bash .agents/skills/bambu-p2s/p2s --help
bash .agents/skills/bambu-p2s/p2s pair
```

Use the path shown by the installer for other locations. Below, `p2s` means the bundled launcher. For a global install use `npx skills add mslavov/bambu-p2s --skill bambu-p2s -g`.

### Alternative: local checkout and shell command

From the cloned repository (do not install both into the same skill directory):

```sh
uv sync --locked
mkdir -p ~/.local/bin ~/.agents/skills
ln -sT "$PWD/p2s" ~/.local/bin/p2s
ln -sT "$PWD" ~/.agents/skills/bambu-p2s
p2s --help
```

## Pair

Restart your agent or open a fresh session to discover the skill. On the P2S enable **Settings → LAN Only → Developer Mode**. Bambu Handy cloud access is unavailable in LAN Only; use a trusted network and never forward printer ports. Check the printer IP and serial at the touchscreen. Run `p2s pair` in a private terminal and check the fingerprints before trust on first use. MQTT (8883), implicit FTPS (990) and RTSPS (322) pin their leaf certificates. An unavailable optional service must present the MQTT certificate or be paired again when available. Recheck identity after a certificate or IP change. Run `p2s status` to check the connection. No auto-discovery.

`~/.config/bambu-p2s/printer.json` contains the access code **in plaintext**, owner-only (0600). Keep it out of chat, Git, shared logs and backups. Pairing replaces it only after a live status read. To disconnect, disable Developer Mode at the printer, rotate the LAN code and remove the private config and uninstall the skill or local links if no longer needed. Re-enable cloud only if desired.

## Commands

`p2s --help` lists commands. Relative paths refer to your current directory. Output is JSON except for interactive prompts. Examples below do **not** write to the printer.

```sh
p2s status
p2s ams
p2s slice model.3mf job.gcode.3mf    # trusted plain geometry; STL also supported
p2s inspect job.gcode.3mf           # offline estimates including grams_by_filament
p2s upload job.gcode.3mf            # preview only
p2s start job.gcode.3mf --slots 4   # preview only, first filament → physical slot 4
p2s watch --seconds 15              # JSON lines until idle/finished/failure/fault or Ctrl+C
p2s snapshot                        # decode one private frame in memory and discard
```

`p2s snapshot new.jpg` saves a new owner-only JPEG. No camera feed is published. Only take pictures with permission. The local slicer targets 0.20 mm Standard and one material. Use Studio for multicolor jobs; inspection expects a single plate with consecutive material indices 1–4. `--slots 4 2` maps slicer filament 1 to physical slot 4 and filament 2 to slot 2. Compare `slicer_color` to the actual AMS `color` (RGBA). `active_tray_id` is raw, zero-based; 255 means unloaded. A spool reading is approximate. No automatic inventory writes.

### Staging and adult approval

1. Use trusted geometry and local slices only. Inspect the part and preview the layers. Archive checks verify profile metadata, **not the safety of executable G-code**. Do not change files during a transfer.
2. Insert a supported FAT32 or exFAT USB drive in the **printer**. Back up files first. The time-lapse allowance is not filesystem free space. A failed transfer can leave a partial file; inspect it at the printer, never retry blindly. No formatting, deletion or internal cache writes.
3. With authorization for that file, `p2s upload job.gcode.3mf --execute` stages a digest-named file immediately, without a second prompt. Matching existing files are reused, conflicting files rejected. `p2s verify job.gcode.3mf` compares the complete USB readback to the local SHA-256. Upload does not print.
4. **In chat:** ask to print a specific job. The agent checks the printer and AMS, stages and verifies the file, and asks once whether the plate is clear and it may start that exact print. Check the clean, empty Textured PEI plate is seated, verify the filament mapping and keep everyone clear. Reply yes only if ready. No terminal or code is needed. **Direct CLI:** `p2s start job.gcode.3mf --slots 4 --execute` asks a yes/no question instead (default no). Both paths recheck USB contents and live state before sending once. Leveling and flow calibration are requested. Supervise the first layer. `FINISH` is not proof of an empty bed.
5. A device acknowledgement is not proof of completion. Check `status` for the expected job before `watch`. Check state and errors after it exits. If a command times out, it **may already have run**. Inspect the printer, do not automatically repeat it. Physical checks and supervision remain necessary; other clients and the touchscreen are not locked out.

### How chat confirmation works

`start --prepare` verifies the staged file and returns an internal preview ID. The latest preview replaces any previous one. `~/.config/bambu-p2s/start-preview.json` holds only a random ID, a timestamp and a digest binding the printer, live plan, file and AMS selection. The preview expires after 120 seconds; expired records may remain until used or replaced. After the adult confirms in chat, the skill supplies `--execute --approved-preview ID --plate-clear` for that same start. The CLI consumes the ID before sending and refuses stale, changed or reused previews. The agent is responsible for obtaining the human response; the CLI cannot authenticate a chat message. Use only with a trusted agent and local account.

P2S warning `0500-0100-0003-0004` means not enough USB space for video recording. The warning remains visible but does not stop monitoring or a verified print with timelapse disabled. Other HMS warnings and printer faults still block starts.

### Controls

`pause`, `resume`, `stop` (cancel), `home`, `heat bed 1..60`, `heat nozzle 1..220`, `cooldown`, `load 1..4`, `unload` all default to live **preview**. Each of these controls requires `--execute` plus a fresh interactive adult confirmation. Keep the mechanism clear. Loading or unloading can heat and move parts. Never leave a heater unattended. Use cooldown and check both targets are zero; parts stay hot. If blocked or in doubt, use the touchscreen. This CLI is not an emergency stop or safety interlock.

## Verification and references

`uv run pytest -q`, `uv run ruff check`, `uv run ruff format --check`. Tests use simulated printer traffic and a local TLS socket pair; never point tests at a printer. Recheck telemetry after firmware changes. The first upload, print and maintenance operations require separate supervised commissioning; read-only status does not establish write compatibility.

- [P2S manual, §§7.3–7.4](https://csm.bblcdn.com/hub/9425242c00344b0e801b6179f9a243aa.pdf) — LAN modes and USB requirements.
- Community protocol references: [bambu-printer-manager](https://github.com/synman/bambu-printer-manager), [bambu-mcp](https://github.com/Eyalm321/bambu-mcp). Neither service is installed or run.
