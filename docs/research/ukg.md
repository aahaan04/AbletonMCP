# UK Garage (UKG, 2-step) production conventions

Research notes for an AI producing UK garage in Ableton Live. Everything here is a
generic genre convention synthesized from tutorials and encyclopedic overviews (see
Sources). No specific song, artist part, melody, bassline or progression is reproduced.
Items marked "unverified / common practice" were not confirmed in the sources read.

Step numbering: a 16-step grid per 4/4 bar, steps 1 to 16, each step a 16th note.
Beat 1 = step 1, beat 2 = step 5, beat 3 = step 9, beat 4 = step 13. The "and"
(8th offbeat) of beat N is step 4N-1 (steps 3, 7, 11, 15).

## 1. Tempo

- Sources cluster around 128 to 138 BPM:
  - Encyclopedic overview: UKG about 130 BPM; 2-step usually 130 to 138; speed garage about 130.
  - Magazine history piece: early UKG roughly 130 to 140 (US garage pitched up).
  - Tutorials used 127, 130, 132, 135 and 136 BPM; one DAW guide gives 128 to 135.
  - One drum guide places classic UKG near 130 and speed garage / bassline above about 138.
- Disagreement: one magazine 2-step groove tutorial was built at 93 BPM (a half-time /
  slower take); treat it as an outlier for rhythm ideas, not for tempo.
- Sensible default: **132 BPM** (2-step). Use 130 for a deeper, rollier feel, 134 to 136
  for a more energetic or 4x4 / speed garage feel. Stay within 128 to 138.

## 2. Drums

### 2.1 Swing / shuffle (the most important element)

- Every source treats swing as defining; one calls it the single most important concept.
- What is swung: the 16th-note offbeats (even-numbered steps 2, 4, 6, ... 16) are pushed
  late. Closed hats, shakers, ghost snares/rims and percussion carry the swing most audibly.
  One tutorial applies the same groove to drums AND bass so they lock together.
- Amounts reported (MPC-style scale where 50% = straight, about 66% = triplet feel):
  - 50 to 60% 16th swing (MusicRadar), 55% global shuffle and 58% shuffle (Reason guides).
  - One drum guide turns the DAW's swing knob fully up; scales differ between DAWs, so
    percentages are not directly comparable across tools.
- Recommended range: **54 to 60% 16th swing**, default **56 to 58%**.
- In Ableton: apply a 16th swing groove from the Groove Pool (MPC-style "16 Swing" grooves
  in the 54 to 62 range exist in Live's library) to drum and bass clips, Amount 70 to 100%.
  (Groove names / amounts: unverified / common practice.)
- Alternatively nudge individual 16th offbeats late by hand (several sources recommend
  manual placement over a global knob for character). Do not swing the main kick on step 1
  or the backbeat clap.

### 2.2 Kick (2-step rule)

- Encyclopedic definition: 2-step removes the 2nd and 4th kick of a four-to-the-floor bar
  and shifts the 3rd kick, giving a broken, skipping pattern.
- Core rule: **kick on step 1 and step 11** (beat 1 and the "and" of beat 3). Three separate
  tutorials place the second kick here.
- Variations (generic):
  - Add a quieter kick on step 3 or step 15 for bounce (one guide adds a soft step-3 kick).
  - Two-bar pattern: bar 1 = steps 1, 11; bar 2 = steps 1, 11, plus a pickup kick on step 15
    or 16 at lower velocity leading into the next bar ("double kick" accent).
  - Every 4th bar: an extra skip kick late in beat 4 (e.g. step 15), higher velocity.
  - Ghost/skip kick layer: a second, lighter kick about 10 dB down for off-grid skips.
- Kick sound: tight, punchy, mid-focused, little sub and modest click; low-cut it around
  100 to 140 Hz if the sub bass carries the low end (one tutorial does exactly this).

### 2.3 Snare, clap and rimshot

- Clap/snare on **beats 2 and 4 (steps 5 and 13)**, often layered with a rim on the same hits.
- Rimshots can replace the snare as the backbone (one tutorial builds the groove on rims).
- Add 1 to 3 syncopated "skippy" rims per bar on 16th offbeats (e.g. steps 8, 10, 14, 16),
  some tuned down a few semitones; vary pitch by a semitone between repeats.
- Ghost snares on steps 8 and 10 at low velocity (one tutorial's exact positions are generic
  syncopation spots, so they are safe to use).
- Every second bar: a short clap/rim fill at the end of the bar at rising velocity.

### 2.4 Hats, shakers and percussion

- Open hat: on every 8th offbeat (**steps 3, 7, 11, 15**), short decay (trim long open hats
  hard), high-ish velocity. Some patterns drop one offbeat (e.g. omit step 3) for variation.
- Closed hats: syncopated 16ths between beats and offbeats, e.g. steps 2, 4, 6, 8, 10, 12, 14,
  16, swung, plus optional hits on steps 1 and 9. Lower velocity than the open hats.
- Shaker / tambourine: continuous 16ths or second-half-of-bar figures, quiet, swung.
- Extra percussion (congas, bongos, short clicks, blocks): sparse hits on steps 2, 10, 14 or
  similar to fill gaps; call-and-response between bar 1 and bar 2.
- Top loop: a kickless hat/shaker loop, high-passed around 200 Hz, felt more than heard.
- Avoid sharp transients on fillers so they do not flatten the kick/rim accents; reversed
  hats/shakers make good fills (shift them earlier so their peak lands on the grid).

### 2.5 Ghost notes and velocity

- Sources stress that a swung pattern still sounds mechanical without velocity variation.
- Template velocities (unverified / common practice, consistent with sources' advice):
  - Kick main 110 to 127; skip/pickup kicks 70 to 95.
  - Clap/rim backbeat 100 to 115; skippy rims 60 to 90; ghost snares 35 to 60.
  - Open hats 90 to 110; closed hats alternate 60 to 85 with ghost hits 30 to 50.
  - Shakers 40 to 70 with an accent pattern.
- Light humanization (a few ms of timing, plus or minus 5 to 10 velocity) on hats/percussion.

### 2.6 Generic patterns per section (16-step grid, one bar)

| Section | Kick | Clap/rim | Open hat | Closed hat / perc |
|---|---|---|---|---|
| Intro | 1, 11 (or none, hats only) | 5, 13 | 3, 7, 11, 15 | 16ths, quiet, filtered |
| Groove / verse | 1, 11 (+15 soft in bar 2) | 5, 13 + rim 8 or 14 | 3, 7, 11, 15 | swung 16ths, ghosts |
| Drop / chorus | 1, 11, + skip 3 or 15 | 5, 13 + rims 8, 10, 16 | 3, 7, 11, 15 | full 16ths, shaker, perc, top loop |
| Breakdown | none | sparse rim or none | none or sparse | shaker or filtered hats only |
| 4x4 section | 1, 5, 9, 13 | 5, 13 | 3, 7, 11, 15 | 16ths, swung |

Edits: at the end of each 4 or 8 bars drop the kick, rims or open hats for a beat or two,
or add a kick/snare roll; mark each 8-bar section start with a short, bright crash.

### 2.7 Two-step versus four-on-the-floor

- 4x4 (kick on every beat, steps 1, 5, 9, 13): the earlier "4x4 garage" / speed garage
  style, more house-like, driving and bass-heavy; the newer house-leaning UKG revival also
  uses it. Hats and percussion stay swung even over a straight kick.
- 2-step: the late-1990s style that became dominant; broken kick, R&B-style vocals, more space.
- When to use which: choose 2-step for the main groove of a "2-step" or vocal UKG brief; use
  4x4 for a speed garage / 4x4 garage brief, or as a contrast section (e.g. a second drop) in
  a 2-step track. Keep one approach dominant per track (unverified / common practice).

## 3. Harmony

- Keys: minor keys dominate (tutorials used D minor and A minor; one less-established guide
  lists C, A and G minor as common). Dorian colour (minor with a raised 6th) and aeolian are
  typical (modal labels: unverified / common practice). A flat-9 or phrygian touch can darken
  one chord (one tutorial does this).
- Chord vocabulary: minor 7ths as the base layer; extend with 9ths and 11ths (min9, min11),
  major 7ths and major 9ths on the relative-major degrees, sus chords, and dominant 7ths with
  altered 5ths for tension. Jazz/R&B/deep-house derived.
- Voicing: close, mid-register clusters (roughly MIDI 55 to 76, i.e. around Live's G2 to E4)
  with the root left to the bass. Add the 9th on top or in the middle; place the 11th next to
  the 3rd or 5th for a dense, blurred cluster; use inversions for smooth voice leading.
  Rootless voicings (3rd, 5th, 7th, 9th) work well (register: unverified / common practice).
- Progression templates (scale degrees, minor key; generic, not from any song):
  - i9 to iv9 (two-chord vamp, 1 or 2 bars each)
  - i7 to VImaj7 to iv9 to v7 (or V7 altered)
  - i9 to VIImaj7 (or bVII) to VImaj7 to v7
  - ii7 (half-dim or min7) to v7 to i9
  - Static i9 with a single sustained root pad for tension in breakdowns
- Chord rhythm: short stabs, not sustained pads; syncopated on 16th/8th offbeats that avoid
  the kick (e.g. steps 3, 7, 8, 14, 16 or "and" of 2 and "and" of 4), mixing mostly short
  stabs with one longer hit per bar or two for call-and-response; change the rhythm at the end
  of a phrase to turn around. Stabs follow the swing groove.
- Changes every 1 or 2 bars; progressions loop over 2, 4 or 8 bars.

## 4. Bass

- Weight: deep sub bass is cited everywhere as a defining trait; bass must lock with the
  syncopated kick and share the swing groove.
- Styles:
  - Sub bass: sine or near-sine, mono, simple, repetitive.
  - Organ bass: classic 90s house/garage rompler organ tone (triangle/saw low layer, square
    two to three octaves up for bite, a fifth-above layer, short decay, no sustain on filter).
  - Reese / "dred" style: two detuned saws through a low-pass with movement; associated with
    speed garage and later future garage (borrowed from jungle).
  - Bouncy mid bass: ring-mod or filtered square with an envelope, plus a separate sine sub
    an octave or two below.
- Rhythm templates (16-step, one bar; root R, octave O, fifth 5, minor third m3):
  - Avoid step 1 or keep it short so the kick has room; start on step 3.
  - Bouncy 2-step: R on 3, m3 on 6, R on 7, R on 9, R on 12, R on 14, O or 5 on 16.
  - Rolling: R on 3, 7, 11, 15 (offbeats, like a hat) with short notes, octave jump on 15.
  - Sparse sub: long R from step 1 or 3 to 9, then a pickup on 15 or 16 into the next chord.
  - 4x4 / speed garage: offbeat bass on steps 3, 7, 11, 15, or long wobbling reese notes.
- Notes are short and staccato (1/16 to 1/8), with occasional slides; mostly roots, octaves,
  fifths and minor thirds, following chord roots.
- Register (unverified / common practice): sub fundamentals about 40 to 100 Hz, i.e. MIDI
  28 to 43 (Live names E0 to G1); organ/reese mid layer an octave up, MIDI 40 to 55.

## 5. Arrangement

- Build in 8-bar phrases, grouped into 16- and 32-bar sections (dance-music norm; garage
  guides mark each 8 bars with fills/crashes).
- Typical club structure (bars at 132 BPM; 32 bars is about 58 s):
  1. DJ intro: 16 to 32 bars, drums/percussion first, then hats/top loop, a hint of chords or
     filtered vocal. No full bass. Keep a clean kick for mixing.
  2. Groove / verse 1: 16 bars, full 2-step drums, bass, sparse chords, vocal or chops.
  3. Pre-drop / build: 4 to 8 bars, fills, risers, filter opening; drop the beat for the final
     bar (one tutorial cuts beats for one bar before the drop).
  4. Drop / chorus 1: 16 bars, everything in: full drums, bass, stabs, main vocal hook.
  5. Breakdown: 8 to 16 bars, no kick, chords/pad plus vocal chops, maybe sustained root.
     Return with a drum fill, a one-beat gap, or a spinback-style effect.
  6. Drop / chorus 2: 16 to 32 bars, variation (new chops, changed bass, or 4x4 switch).
  7. DJ outro: 16 to 32 bars, strip back to drums, often bassless.
- Total length: club mixes about 5 to 7 minutes (roughly 150 to 230 bars at 132 BPM); radio
  edits 3 to 4 minutes with shortened intro/outro. One tutorial's sketch dropped at bar 25 and
  ran a bassless outro from bar 73.
- Entry/exit habits: introduce one element per 8 bars; remove the kick to build tension and
  return it for release; swap B-sections with a different drum pattern or new chops; vocal
  chops double in density in the last bars of a phrase to push into the turnaround.

## 6. Sound palette

| Role | Typical sounds | Live browser search terms | Fallbacks (stock / Intro) |
|---|---|---|---|
| Kick | short punchy, mid-heavy, 70s/80s machine or tight club kick | "kick", "909 kick", "kick 70s", "club kick" | any Drum Rack kick, low-cut 100 Hz |
| Clap/snare | tight clap, crisp snare | "clap", "snare", "909 clap" | 808/909 kit clap |
| Rimshot | short dry rim, MPC/DMX style | "rim", "rimshot", "sidestick" | 808 rim, high-tuned snare short decay |
| Hats | short open hat, crisp closed hat | "hihat open", "hihat closed", "hat" | 909/808 hats, shorten decay |
| Perc | shaker, tambourine, conga, bongo, clicks | "shaker", "tambourine", "conga", "perc" | any kit percussion pads |
| Chords | electric piano (Rhodes/Wurli), organ, short synth stab, piano | "electric piano", "rhodes", "organ", "stab", "keys" | Electric piano or Grand Piano preset, short envelope |
| Pad/strings | thin strings, airy pad for breakdowns | "pad", "strings" | any Analog/Wavetable pad, high-passed |
| Bass | sine sub, organ bass, reese, ring-mod square | "sub bass", "organ bass", "reese", "bass" | Operator/Analog sine for sub; saw bass with low-pass |
| Vocals | soulful R&B acapella, chopped and pitched syllables | "vocal", "vox", "chop", "acapella" | Simpler with a vocal one-shot, or a synth "vox" pluck |
| FX | short crash, reverse cymbal, riser, vinyl crackle | "crash", "reverse", "riser", "noise", "vinyl" | white noise with filter sweep; Simpler reverse |

- Character: 90s sampler grit (light bitcrush and saturation), short decays everywhere.
- Vocal chops: slice to single syllables, pitch up roughly 3 to 12 semitones, cut short,
  place on syncopated offbeats, add 1/8 delay to fill gaps, high-pass. Retune loops to key.
- In Live Intro (limited instruments) prefer Simpler/Drum Rack/Operator-style presets that
  exist; search broad terms first ("bass", "keys", "kick") if specific ones return nothing
  (fallback strategy: unverified / common practice).

## 7. Mix

- Kick and sub bass are the foundation and loudest pair; kick mid-punch above the sub, sub
  mono. Clap/rims just below kick. Open hats moderately loud; closed hats, shakers and top
  loops quieter; ghost notes clearly quieter than main hits.
- Chords/stabs sit under the drums; high-pass pads/strings (one tutorial uses about 600 Hz),
  vocals and top loops (about 200 Hz). Main vocal sits near the kick/clap level when present.
- Relative fader guide (unverified / common practice): kick 0 dB reference, sub -2 to -4,
  clap/rim -3 to -6, open hat -8 to -12, closed hats/shaker -12 to -18, chords -8 to -12,
  vocal -3 to -6, pads/FX -12 to -20. Leave master headroom (one tutorial pulls drums to -3 dB).
- Glue: send non-kick drums to a shared bus with saturation and transient shaping; mild
  parallel distortion on the kick.
- Loudest section: the drop / chorus (full drums, bass, stabs, hook). Breakdown is quietest,
  intro/outro sit between (drums only).

## 8. Do's and avoids

Do:
- Swing 16ths (about 54 to 60%) on hats, ghost notes, percussion and bass.
- Keep the 2-step kick on step 1 and step 11 as the backbone, varying with soft skips.
- Use velocity variation and ghost notes on every repeated part.
- Keep sounds short: trimmed open hats, staccato stabs and bass, clipped chops.
- Use minor keys with 7th/9th/11th chords and offbeat stab rhythms.
- Lock the bass to the kick and give it the same groove.
- Change something every 4 to 8 bars (drop-outs, fills, crashes, rim variations).
- Give DJs 16+ bars of drum-led intro and outro.

Avoid:
- A straight four-on-the-floor kick in the main 2-step groove (save 4x4 for speed garage
  briefs or contrast sections).
- Rigid, fully quantized, equal-velocity patterns.
- Swinging the main kick on beat 1 or the backbeat clap.
- Booming, sub-heavy EDM kicks that fight the sub bass.
- Long sustained pads as the main harmony (use stabs; pads only in breakdowns).
- Overfilling gaps with percussion; space is part of the groove.
- Sharp-transient fillers that clash with kicks and rims.

## Sources

1. "How to make a UK garage beat", MusicRadar. https://musicradar.com/how-to/uk-garage-tutorial
2. "How to make UK Garage", Reason Studios. https://www.reasonstudios.com/news/post/how-to-make-uk-garage
3. "How to make UK garage beats in Reason 10", Reason Studios. https://www.reasonstudios.com/news/post/how-make-uk-garage-beats-in-reason-10
4. "UK garage music" (history and production guide), Native Instruments Blog. https://www.native-instruments.com/blogs/blog/uk-garage-music
5. "How to Program UK Garage Drums: Complete Guide for Producers", The Producer School. https://theproducerschool.com/blogs/featured-blogs/how-to-program-uk-garage-drums-complete-guide-for-producers
6. "Create syncopated 2-step grooves like a pirate" (Beat Dissected), Attack Magazine. https://www.attackmagazine.com/technique/beat-dissected/create-syncopated-2-step-grooves-like-a-pirate/
7. "UK garage", Wikipedia. https://en.wikipedia.org/wiki/UK_garage
8. "UK garage" production walkthrough, Minimal Audio Blog. https://blog.minimal.audio/uk-garage/
9. "Everything you need to know about: UK garage", MusicRadar. https://www.musicradar.com/news/everything-you-need-to-know-about-uk-garage
10. "Levelling up your chord stabs" (Passing Notes), Attack Magazine. https://www.attackmagazine.com/technique/passing-notes/levelling-up-your-chord-stabs/
11. "How to create a Korg M1-style organ bass sound", MusicRadar. https://www.musicradar.com/tuition/tech/how-to-create-a-korg-m1-style-organ-bass-sound-642650
12. "The basic song arrangement template", MusicRadar. https://musicradar.com/news/song-arrangement-template-explained
13. "Freshly chopped: program modern UK beats in Live", Ableton Blog. https://www.ableton.com/en/blog/freshly-chopped-program-modern-uk-beats-in-live/
14. Search-result summaries only (pages not fully read, used for corroboration): Reese bass
    overview, Native Instruments Blog (https://www.native-instruments.com/blogs/blog/reese-bass);
    "How to create deep house minor ninth chords", MusicRadar
    (https://www.musicradar.com/how-to/how-to-create-deep-house-minor-ninth-chords).
