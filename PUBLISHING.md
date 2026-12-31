# Publishing to HACS (`hacs/default`)

## Landscape check (Dec 2026)

There is currently **no** existing HACS integration or Home Assistant App (Add-on) that provides end-to-end NUT/APC UPS -> two-stage graceful shutdown orchestration for UniFi OS consoles (UNAS + UNVR + UDM):

- **Official Home Assistant Apps (`home-assistant/addons`):** Only ships `rpc_shutdown` (Windows RPC).
- **Community Apps (`hassio-addons/app-nut`):** Runs the NUT server/client only; no UniFi shutdown orchestration.
- **HACS Default (`hacs/default`):** Has UNAS monitoring integrations (`cardouken/homeassistant-unifi-unas`, `LayerTM/unifi-unas-ha`, `memphi2/ha-unifi-drive`), none focused on least-privilege UPS power-loss shutdown across UNAS + UNVR + UDM.

## Automated store checks active in this repo

Every push, PR, and weekly scheduled run executes:

- **`home-assistant/actions/hassfest` (`2026.11.0`, SHA-pinned):** Validates `manifest.json` key ordering & fields, `strings.json` / `translations/en.json`, `services.yaml`, and integration structure.
- **`hacs/action` (`22.5.0`, SHA-pinned, `category: integration`):** Validates `hacs.json`, `custom_components/ha_shutdown/`, `README.md`, repository description, topics, and issues. (`ignore: brands` is set only until the `home-assistant/brands` PR below lands.)
- **`ruff` (`0.17.8`, SHA-256 verified):** Python linting and formatting on `custom_components/` and `tests/`.
- **Real Home Assistant Core `2026.12.4` container (digest-pinned):** Runs the full Python, coordinator lifecycle, multi-UPS, and ConfigFlow integration test suite against real Home Assistant Core.
- **`shellcheck`, `yamllint --strict`, `actionlint`, `gitleaks` (full git history), and PII/LAN-IP leak guard.**
- **Pre-commit (`.pre-commit-config.yaml` + `.githooks/pre-commit`)** and weekly **Dependabot** updates for GitHub Actions SHAs.

## Remaining manual steps to submit to `hacs/default`

1. **Flip repository visibility to Public** on GitHub (`Settings -> General -> Danger Zone`).
2. **Submit brand icon PR to `home-assistant/brands`:** Add `custom_integrations/ha_shutdown/icon.png` (256x256) and `icon@2x.png` (512x512), then remove `ignore: brands` from `.github/workflows/ci.yml`.
3. **Cut a semver GitHub Release** matching `manifest.json` (`v0.1.0`) once verified end-to-end on real hardware (T1-T7 in [RUNBOOK.md](RUNBOOK.md)).
4. **Open a PR against `hacs/default`** adding `"tsira/ha-shutdown"` to `integration` (sorted alphabetically).
