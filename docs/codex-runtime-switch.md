# Side-by-side Codex runtime switching

For maintainers with two **already installed and trusted** releases. The standard single-version installer needs no manifest. The optional manager requires Python 3.11+, the Codex CLI and an MCP client in each release environment. Keep the manifest and launchers private. Anyone able to edit them can choose executable code.

## Prepare once

1. Preserve the previous runtime, original registration and Skill trees. Install each approved release into its own `runtimes/<version>/venv` under the MCP root. Verify the source of each release independently.
2. Compare each installed Skill with the corresponding release using `skill_digest(Path(...))` in [the manager](../scripts/switch_codex_runtime.py). It hashes paths and file contents with normalized text line endings, excluding `VERSION` and interpreter caches. This switcher applies to identical Skill payloads. If the payloads differ, stage a full matching Skill installation separately. Never fix a mismatch by editing only a version string.
3. Place the manager and its local `switch-manifest.json` together in the MCP root. Create a fixed executable outside the release environments that invokes `python -I -B -X utf8 /absolute/path/to/switch_codex_runtime.py serve` with a trusted, fixed interpreter. Pass stdin, stdout and stderr through. On Windows use a quoted command in a batch launcher with echo disabled. Keep this launcher available for both releases.
4. While Codex is closed, set `command` in the existing `current.json` and generated Codex template to this absolute launcher path. Keep the existing active version and its runtime directory. Use the native registration flow (`intent-translator-host repair --host codex`) and inspect `codex mcp get intent-translator --json`. The launcher takes no arguments. The template and registration must agree on the environment, including `INTENT_TRANSLATOR_HOST=codex`, `INTENT_TRANSLATOR_SKILL_DIR`, `PYTHONUTF8=1` and `PYTHONIOENCODING=utf-8`. Verify `status` before reopening Codex. Restore the saved registration and files if preparation fails.
5. Verify the actual tool receipt after opening Codex. Keep a tested rollback release available. Retain both environments for the full rollback window.

## Local manifest

Example layout for POSIX. Substitute absolute local paths, approved versions and actual SHA-256 digests. Compute digests for individual files with `sha(Path(...).read_bytes())`. Use the exact discovery order for `skills`, including shared copies. Use the entry basename under `venv/bin` or `venv/Scripts`. For a Python entry point, put its arguments in `args` as a JSON array and pin all adapter files in `dependencies`. Include the original `installed_at` per release if that field is tracked.

```json
{
  "runtime_root": "/srv/example/mcp",
  "codex_config": "/srv/example/codex/config.toml",
  "template": "/srv/example/mcp-configs/codex-mcp.toml",
  "launcher": "/srv/example/intent-start",
  "launcher_sha256": "<verified launcher digest>",
  "skills": ["/srv/example/codex/skills/intent-translator"],
  "releases": {
    "previous": {
      "version": "1.0.0a9",
      "entry": "intent-translator-mcp",
      "entry_sha256": "<previous digest>",
      "skill_sha256": "<verified Skill digest>"
    },
    "current": {
      "version": "1.0.0a11",
      "entry": "intent-translator-mcp",
      "entry_sha256": "<current digest>",
      "skill_sha256": "<verified Skill digest>"
    }
  }
}
```

## Switch and verify

Run from the MCP root with the management interpreter. `current` and `previous` are the labels above. Run one action at a time.

```sh
python -I -B switch_codex_runtime.py status
python -I -B switch_codex_runtime.py current
python -I -B switch_codex_runtime.py previous
```

The manager leaves the host registration and template read-only. It checks the target interpreter, installed package, launch dependencies, Skill contents and discovered copies. It serializes writers, records the complete previous and intended file contents, replaces markers and the runtime pointer, then queries the native CLI and the real MCP entry. A failed probe restores the prior bytes. Ordinary startup during an incomplete switch is refused. The journal checksum detects accidental corruption. Keep the local directory protected.

`fresh_process=active` verifies a newly started MCP. For every open connection, call `intent_compile` with diagnostics. Check the actual runtime, installed version and every Skill copy against the requested version. Require `active=true`, `stale_runtime=false`, `degraded=false` and `restart_required=false`. Reload stale connections and repeat the check. A confidence score by itself cannot establish which version ran.

After interruption, run `python -I -B switch_codex_runtime.py recover`. This restores the exact prior bytes, then checks the restored deployment. A previously inconsistent installation can still fail verification. If the journal is corrupt or a managed file has an unrelated edit, preserve the journal, compare with the saved originals and reconcile manually. Do not discard an unresolved journal. Before ordinary installation or removal, retire the managed setup with Codex closed and a verified backup. Standalone Skill and MCP installers refuse independent updates to a managed deployment.
