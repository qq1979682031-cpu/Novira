# Starbud · Novira interface

Desktop uses a compact left navigation rail with horizontal module tabs above the content. Mobile uses bottom navigation and horizontally scrollable module tabs at the top.

| Previous destination | Current location |
|---|---|
| Memory galaxy, overview, import and processing | Memory |
| Interaction requirements, wishes, commitments, profile and learning | Relationship |
| Emotion, energy and understanding profile | State |
| Diary, studio, memes and knowledge | Life |
| Persona, chat preferences, appearance, diagnostics, trace and changelog | Settings |
| Runtime status and background usage | Overview |
| More | Grid button at the bottom of the left rail (top-right on mobile) |

Existing page URLs remain available. The brand returns to the overview. Memory, emotion and overview preserve their existing in-page transitions.

Settings retain unsaved changes while switching categories; save using the bottom bar. Expand Studio settings for connection, model and reference-image controls. Appearance previews remain temporary until applied. Diary navigation and interaction-rule actions retain their existing behavior.

![Novira appearance settings](../assets/ui-appearance.png)

This release changes presentation and navigation only. It does not alter memories, personas, models or capability settings.

## Memory clarity

The overview clarity card shows the distribution of memory clarity, excerpts of fading memories, permanent memories and the count expected to fade within 30 days. Desktop uses two columns; mobile stacks the sections.

![Memory clarity layout with sample data](../assets/ui-memory-clarity.png)

## Page layout

Capability status now joins conversation, memory, energy, proactive messaging and material usage in the six-card overview grid. The sidebar retains current mood and emotion records. The emotion page uses the available content width and keeps waiting items compact. The understanding profile has a dedicated reading width and a multiline editor that can be resized from its lower-right corner.

The screenshots below use sample content.

![Overview statistics](../assets/ui-overview-layout.png)

![Emotion page](../assets/ui-mood-layout.png)

![Understanding profile editor](../assets/ui-understanding-layout.png)

## Emotion presentations and adjustment

Open State → Emotion and choose Orbital, Spectrum or Constellation in the upper-right corner. Standalone panels remember the choice in this browser. AstrBot embedded panels keep their choice in the panel display preferences. Constellation is the initial default. Switching presentation does not change emotion values.

In Orbital and Constellation, select an emotion and use its slider or exact-value input. In Spectrum, drag the corresponding light point. The visual changes during adjustment and saves when the control is released or the value is confirmed. All three presentations use the same real emotion state, which contributes to subsequent emotional judgments.

Restoring the baseline requires a second confirmation click. Undo restores the state before the most recent save. Read and save failures have explicit retry feedback.

These screenshots use isolated sample emotion data.

![Orbital presentation](../assets/ui-mood-orbital.png)

![Spectrum presentation](../assets/ui-mood-spectrum.png)

## Day and night horizon

Open State → Energy. The former daily curve is now Daily rhythm. Drag horizontally to browse hours. Drag a light column vertically and release to save its hourly target, or select an hour and confirm a numeric value. Return to now selects the current hour.

Apply energy commits the current energy adjustment. When sleep zeroing is active, the current value is locked at zero. Wake, bedtime and nap changes preview a new daily rhythm. Apply schedule replaces the full set of targets using whole hours. Reset default curve keeps the schedule intact.

![Day and night horizon with sample data](../assets/ui-energy.png)

## Persona names and local data

The panel uses the selected persona name and falls back to a neutral label. Linked archive accounts remain local. Personal settings and chat history are excluded from the distribution.
