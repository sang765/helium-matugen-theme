# Helium × Matugen

![Helium themed with Matugen](assets/image.png)

Theme [Helium](https://helium.computer/) (Chromium 159+) from your Matugen palette.
Helium removed the in-browser color picker, but still has Chromium's full Material
color engine underneath. This project drives it directly with the seed color
Matugen picks from your wallpaper, so the entire browser UI (tab strip, omnibox,
menus, and `chrome://` pages) follows your theme **live, without restarting Helium
or installing an extension**.

## How it works

1. `templates/helium-matugen.json` is a Matugen template that exports the Matugen
   `source_color` (plus `primary`/`secondary`/`tertiary`), dark/light mode, and
   scheme name to `~/.local/state/helium-matugen-theme.json`.
2. `apply.py` runs as the template's `post_hook`. It connects to Helium's local
   DevTools port, opens a background `chrome://settings` target, and calls Helium's
   internal WebUI Mojo handlers:
   - `CustomizeColorSchemeModeHandler.setColorSchemeMode` (dark / light)
   - `ThemeColorPickerHandler.setSeedColor` (ARGB seed + color variant)
3. Helium generates the full Material palette from that seed and persists it in
   its own Preferences (`browser.theme.user_color2`, etc.), so the theme survives
   restarts.

Because `apply.py` runs as Matugen's `post_hook`, **any wallpaper switch that runs
Matugen updates Helium's colors automatically, live, with no browser restart**.
This includes Quickshell/illogical-impulse's `switchwall.sh` (as long as
`enableAppsAndShell` is enabled). If Helium is **not** running, `apply.py` writes
those Preferences directly instead (theme applies on next launch).

## Setup

```bash
git clone https://github.com/sang765/helium-matugen-theme.git
cd helium-matugen-theme
./install.sh
```

Requires [matugen](https://github.com/InioX/matugen) 4.x and
[Helium](https://helium.computer/) on Linux (Chromium 159+).

This appends `[templates.helium]` to `~/.config/matugen/config.toml` and adds
`--remote-debugging-port=9222` to `~/.config/helium-browser-flags.conf`
(backing up existing files first). **Restart Helium once** for the flag to take
effect.

Then use Matugen as usual:

```bash
matugen image ~/Pictures/wallpaper.png
matugen color hex '#7aa2f7'
matugen -m light image ~/Pictures/wallpaper.png
```

## Options

`apply.py` can be called directly or tuned in the `post_hook`:

| Flag | Default | Description |
| --- | --- | --- |
| `--from` | `source` | Matugen color used as Helium's seed: `source`, `primary`, `secondary`, `tertiary` |
| `--variant` | `tonal-spot` | Helium color variant: `tonal-spot`, `neutral`, `vibrant`, `expressive` |
| `--port` | `9222` | Local CDP port from `helium-browser-flags.conf` |
| `--no-live` | off | Skip CDP and only write Helium's Preferences (for next launch) |

Example post_hook:

```toml
post_hook = 'python3 /path/to/helium-matugen-theme/apply.py --from primary --variant expressive'
```

## Uninstall

```bash
./uninstall.sh
```

Removes the `[templates.helium]` block, the `--remote-debugging-port` flag, the
generated color state file, and restores Helium's default theme (restart Helium
once to drop the debugging flag). Backups of edited config files are created.
Use `./uninstall.sh --keep-theme` to keep Helium's current colors.

## Notes & security

- `--remote-debugging-port=9222` binds to `127.0.0.1` only, but any local process
  can then control Helium. Remove the line from `~/.config/helium-browser-flags.conf`
  if you don't want that; theming will still work on the next Helium launch via
  Preferences, just not live.
- Helium derives its own Material You palette from the seed color; it does not
  consume all 30+ Matugen palette roles. This is what makes it integrate cleanly
  with Helium's custom UI mixers (including WebUI and tab colors).
- Uses only Python 3 standard library — no pip packages required.
