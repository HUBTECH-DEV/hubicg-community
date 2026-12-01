# Windows and Linux station

The canonical engines are `hubicg-station.ps1` (Windows PowerShell 5.1) and
`hubicg-station.sh` (bash). See [the event contract](../../docs/architecture/station-installer-engine.md).
The [interfaces](ui/README.md) conduct these engines without duplicating installation logic.

The platform-neutral package lifecycle is implemented once in
`src/hubicg/station_installer.py`. It keeps the existing Bash and PowerShell
bootstrap paths stable and adds transactional diagnose/plan/install/configure/
upgrade/rollback/remove behavior for a verified local release. Mutating package
operations require both the public `hubicg.station.package-manifest/1` file and
the artifact it pins:

```sh
PYTHONPATH=src python -m hubicg.station_installer --target /tmp/hubicg-station \
  --json diagnose --manifest /path/to/station-package-manifest.json \
  --artifact /path/to/hubicg-station.zip
PYTHONPATH=src python -m hubicg.station_installer --target /tmp/hubicg-station \
  --json plan install --manifest /path/to/station-package-manifest.json \
  --artifact /path/to/hubicg-station.zip
```

`station-package.json` inside that archive is the separate
`hubicg.station.package/1` content manifest. It cannot replace the release
manifest for an apply operation. See
[section 11 of the engine contract](../../docs/architecture/station-installer-engine.md#11-motor-comum-do-ciclo-de-vida-do-pacote)
for the integrity chain, backups, interruption recovery and compatibility
rules. Native launchers, GUI wiring and distributable platform packages remain
later work.

From a Community checkout, generate the agent artifact first (Python 3.11+):

```sh
python scripts/build_station_agents.py
```

The export verifies the public library's manifest, renders its roles through
the public Claude adapter and includes each composed foundation. Files go to
`.hubicg/exports/station-agents/`; no private configuration or library is needed.
Existing differing exports are preserved: choose a fresh `--output` directory
and supply it through `-AgentsSource` / `--agents-source`. The installer checks
each body's SHA-256 marker before writing agents. A missing export becomes
`action_required`, never an assertion that agents were installed. Hash markers
detect edits; they do not authenticate an untrusted external artifact.
The export receipt pins the public library manifest. The default path is checked
against the selected clone, including after a pull. A stale or missing receipt
requires action: preserve the old export directory under another name, then
generate a fresh export at the default path. An explicit external source uses
its own provenance and does not assert freshness against the selected clone.

If the installer's selected clone directory differs from this checkout,
pass this export's absolute path with `-AgentsSource` / `--agents-source`, or
generate the export in the selected clone when prompted. These options belong
to the engine; the GUI uses the selected clone's default export directory.

Windows: double-click `ui/windows/Instalar-HubICG-Estacao.cmd`.
Linux: run `sh installers/station/ui/linux/hubicg-station-ui.sh`; Python 3,
zenity or kdialog with qdbus, or an interactive terminal is required.
Use `--criar-atalho` to create a menu/desktop entry from the Linux launcher.

Both engines support check and plan modes, official authentication, bounded
CLI status probes, preserving edited files and repeatable installation.
Four optional OpenAI steps are available by explicit `-Only` / `--only` IDs:
`codex-cli`, `codex-cli-auth`, `chatgpt-desktop`, `chatgpt-desktop-auth`.
Defaults are unchanged. Windows implements them; Linux/macOS report
`unsupported` when selected. See the [OpenAI capability contract and official
sources](../../docs/runbooks/station-openai-capabilities.md) before applying.
Applying the engine may install Git, GitHub CLI and Claude tools, configure
Git identity and write the chosen clone/Claude directories. Read the contract
before applying. Linux reports Claude Desktop as unsupported. macOS shell
support and the M1 [native interface](ui/README.md) are experimental. On macOS,
double-click `ui/macos/Instalar-HubICG-Estacao.command`; it uses the shell engine
from the same checkout. Visual acceptance is pending; automated checks are not
evidence of GUI acceptance or real authentication. See the
[macOS validation guide](../../docs/runbooks/station-ui-macos-validation.md).

Run `make station-test` for isolated engine/interface tests. They use fake
executables and temporary HOME/configuration paths, without real login,
downloads or workstation installation. Real VM/login acceptance is separate
in the runbooks, and remains required before claiming full real installation.

Native macOS `.pkg` development builds, their pre-extraction verifier,
architecture-specific receipts and removal adapter are documented in
[`macos/README.md`](macos/README.md). They use the common package lifecycle
engine and keep unsigned/cross-architecture evidence distinct from native
acceptance.

Windows per-user source bundles are documented in
[`windows/README.md`](windows/README.md), and native Debian/RPM packages in
[`linux/README.md`](linux/README.md). The six-target CI assembly, SBOM,
checksums and unsigned provenance gate are documented in
[`../../docs/runbooks/station-release-candidate.md`](../../docs/runbooks/station-release-candidate.md).
