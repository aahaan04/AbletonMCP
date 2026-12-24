# Genre profiles

A genre profile tells Claude how a genre is usually built (tempo, swing, drum
patterns, harmony, bass, arrangement, mix, sounds, do/avoid rules), in a form it
can build from and that `check_against_profile` can check a Set against.
Profiles describe general genre conventions only, never specific songs.

How Claude uses them, when asked for "a UKG track":

1. `list_genre_profiles` finds the profile (by id, name or alias).
2. `get_capabilities_snapshot` reports what this Live edition has and allows.
3. `load_genre_profile("ukg", key="F minor")` returns the build plan, with the
   progressions spelled out in the key.
4. Claude builds within the edition's limits, mapping palette terms through
   `search_browser`.
5. `check_against_profile("ukg")` reports pass/warn/fail per check; Claude fixes the
   fails and checks again.

## Format: YAML

Profiles are YAML (`genres/<id>.yaml`), read with PyYAML's `safe_load`. YAML,
because profiles are written and reviewed by people: comments are allowed, step
strings and lists stay on one line, and a profile reads like a production note.
JSON would work but has no comments and needs quotes everywhere. PyYAML is a
dependency of the server (`pyproject.toml`).

YAML gotcha: unquoted `7` or `9` are numbers. The loader turns numbers in
`chord_vocabulary` into names, but quote anything else that looks like a number.

## Where profiles are found

In order, first match by file name wins:
1. folders in `ABLETON_MCP_GENRES_DIR` (separated like `PATH`);
2. `genres/` in this repo;
3. `~/.ableton-mcp/genres/` (or `$ABLETON_MCP_STATE_DIR/genres/`).

## Adding a genre

1. Copy `house.yaml` to `genres/<id>.yaml`; `id` must equal the file name.
2. Edit it from general conventions of the genre.
3. Run `validate_genre_profile("<id>")` (or the unit tests: every profile in
   `genres/` must validate) and fix every error.
4. Try it: build a short Set from `load_genre_profile`, then run
   `check_against_profile`.
5. `uv run --no-sync python scripts\ableton_cli.py selftest-profilecheck --profile <id>`
   checks that the checker flags a deliberately wrong Set for that genre.

## Schema (version 1)

Top-level keys. Required unless marked optional.

| Key | Type | Meaning |
|---|---|---|
| `schema_version` | `1` | |
| `id` | string | Lower-case id, equal to the file name |
| `name` | string | Display name |
| `summary` | string, optional | One line |
| `aliases` | list, optional | Other names `load_genre_profile` accepts |
| `basis` | string, optional | Where the conventions come from, e.g. "general genre conventions" |
| `time_signature` | optional | Only `4/4` is checked |
| `tempo` | `{min, max, default}` | BPM |
| `swing` | mapping | See below |
| `roles` | mapping, optional | Extra or overriding role keywords, see below |
| `drums` | mapping | Step templates per section type |
| `harmony` | mapping | Modes, keys, chord vocabulary, progressions |
| `bass` | mapping | Register and rhythm styles |
| `arrangement` | mapping | Sections in order |
| `mix` | mapping | Loudest section, relative levels |
| `palette` | mapping | Browser search terms per role, with a fallback |
| `rules` | list | Machine-checkable rules (may be empty) |
| `do`, `avoid` | lists of strings | Rules for Claude that the checker can't test |

**Section types.** `arrangement.sections[].type` defines the section types (for
example `intro`, `groove`, `break`, `build`, `drop`, `outro`). Every other place
that names a section type (`drums.patterns`, progression and bass `sections`,
`mix.loudest_section`, `rules[].sections`) must use one of these.

**Roles.** Parts are named by role: `kick`, `snare`, `clap`, `rim`, `closed_hat`,
`open_hat`, `percussion`, `shaker`, `ride`, `crash`, `tom` (drum roles), and
`bass`, `chords`, `lead`, `vocal`, `fx`. The checker finds a track's role from its
name (a track "Hats" is `closed_hat`, "Bass" is `bass`, "Keys" or "Organ" is
`chords`), and inside a Drum Rack from each pad's name ("Bass Drum" is `kick`,
"Open Hi Hat" is `open_hat`). `roles` adds keywords or new roles:
`roles: {stab: {keywords: [stab], pad_notes: []}}`.

### `swing`

| Key | Type | Meaning |
|---|---|---|
| `feel` | string | Plain description |
| `grooves` | list | Live groove names in order of preference, as `load_groove(name=...)` takes them. Use grooves in Live's Core Library, which every edition has (e.g. "Swing 16ths 57", "Swing MPC 3000 16ths 54", "House Subtle Swung 16ths", "2 Step Shuffled 16ths", "Quantize 16"). `get_capabilities_snapshot` lists the folders; `load_genre_profile` says which are found |
| `global_amount` | `{min, max, default}` | Live's global groove amount, 0 to 1.3 (shown as 0 to 130%). A new Set starts at 0, so nothing swings until it is raised. Required when `swung_parts` is not empty |
| `swung_parts` | list of roles | Parts that get the groove |
| `straight_parts` | list of roles | Parts that must stay straight (`clear_clip_groove`) |

A groove applies to a whole clip, so swung and straight parts need their own
clips (and in practice their own tracks).

### `drums`

```yaml
drums:
  steps_per_bar: 16                 # optional, default 16
  velocity: {accent: 120, normal: 100, ghost: 50}
  guidance: [ ... ]                 # optional: velocity and ghost-note notes
  patterns:
    drop:                           # a section type
      - name: classic               # 2 to 4 variations per section type
        kick: "x...x...x...x..."
        clap: "....x.......x..."
        open_hat: "..x...x...x...x."
```

Rows are `write_drum_pattern` step strings: `x` hit, `X` accent, `o` ghost,
`1`-`9` velocity levels, `.` rest; spaces and `|` are ignored. Each row is one or
more whole bars of `steps_per_bar` steps. Keys are roles (not pad names): Claude
maps them to the kit's pads with `get_drum_pads`.

### `harmony`

| Key | Type | Meaning |
|---|---|---|
| `modes` | list | From `major`, `minor`, `dorian`, `phrygian`, `lydian`, `mixolydian`, `harmonic_minor` |
| `keys` | list, optional | Typical keys, e.g. `F minor`, `D dorian`, `Bb major` |
| `chord_vocabulary` | list | Chord qualities the genre uses: `maj`, `min`, `dim`, `aug`, `sus2`, `sus4`, `6`, `m6`, `7`, `maj7`, `m7`, `m7b5`, `dim7`, `7sus4`, `add9`, `madd9`, `9`, `maj9`, `m9`, `m11` |
| `voicing` | string | Voicing style |
| `register` | `{low, high}`, optional | MIDI notes for chords (Live: 36 = C1, 60 = C3) |
| `progressions` | list | `{degrees, bars_per_chord, mode (optional), sections (optional), notes (optional)}` |

Degrees are roman numerals counted in the mode (`i` is the tonic of the mode
being used). Lower case is a minor chord, upper case major; a suffix names the
extension. Lower case: `i`, `i7` (m7), `i9` (m9), `i11` (m11), `i6`, `iadd9`,
`iidim`, `iim7b5`. Upper case: `I`, `I7` (dominant 7), `Imaj7`, `I9`, `Imaj9`, `I6`,
`Iadd9`, `I+`. Either case: `sus2`, `sus4`, `7sus4`. A `b` or `#` prefix moves the
degree a semitone (`bVII` in major). `bars_per_chord` is a number, or a list with
one length per degree. A progression with a `mode` is only spelled out for keys in
that mode.

### `bass`

```yaml
bass:
  register: {low: 28, high: 55}     # MIDI notes
  styles:
    - {name: offbeat, rhythm: "..x...x...x...x.", pitches: Root on the off-beats, sections: [drop]}
```

`rhythm` is a 16-step string per bar (same syntax as drums); `pitches` says what
notes to play.

### `arrangement`

```yaml
arrangement:
  sections:
    - {name: Intro, type: intro, bars: 16, elements: [kick, closed_hat], enters: [], leaves: [], notes: ...}
```

`elements` are the roles playing in the section; `enters` and `leaves` (optional)
say what changes at its start. Claude sets a locator per section, named like the
section, which is how the checker finds the sections.

### `mix`

| Key | Type | Meaning |
|---|---|---|
| `loudest_section` | section type | Checked against `measure_levels(by_section=true)` |
| `relative_levels_db` | role: dB | Rough balance relative to the kick at 0 |
| `master_peak_max` | number, optional | Highest master peak on Live's 0 to 1 meter |
| `notes` | list, optional | |

### `palette`

```yaml
palette:
  drum_kit: {category: drums, search: ["909 Core Kit", "707 Core Kit"], fallback: Drum Rack with Drum Sampler pads}
  chords: {category: sounds, search: ["organ", "keys"], fallback: "Drift: two detuned saws, short release"}
```

Keys are roles (or `drum_kit`). `search` terms are tried in order with
`search_browser(term, category)`; `category` is a `search_browser` category
(`all`, `instruments`, `sounds`, `drums`, `audio_effects`, `midi_effects`,
`user_library`, `packs`) or a browser path. `fallback` says how to build the sound
from a basic instrument every edition has (Drift, Simpler, Drum Rack), so a
profile works on Live Intro.

### `rules`

```yaml
rules:
  - {id: no_four_on_floor, check: kick_four_on_floor, sections: [drop], expect: false, severity: fail,
     message: The drop uses a broken kick, not four-on-the-floor.}
```

| `check` | Passes when |
|---|---|
| `kick_four_on_floor` | every bar has a kick on all four beats (`expect: true`), or no bar does (`expect: false`) |
| `backbeat` | snare or clap on beats 2 and 4 of every bar (or never, with `expect: false`) |
| `offbeat_open_hat` | open hat on every off-beat 8th (or never) |
| `kick_matches_template` | each bar's kick matches one of `drums.patterns.<type>`'s kick rows (75% overlap); no `expect` |

`severity` is `fail` (default) or `warn`. The message is shown with the bars that
break the rule.
