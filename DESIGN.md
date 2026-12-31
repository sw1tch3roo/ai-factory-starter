---
name: "Switchyard"
description: "A local workspace for following an active session and writing its next message."
colors:
  surface: "light-dark(#FCFCFC, #000000)"
  canvas: "light-dark(#FAFAFA, #111111)"
  raised: "light-dark(#F4F4F5, #111111)"
  ink: "light-dark(#18181B, #F1F3F7)"
  muted: "light-dark(#71717A, #A3A3A3)"
  muted-on-tint: "light-dark(color-mix(in srgb, #71717A 84%, #18181B), #A3A3A3)"
  line: "light-dark(#E4E4E7, rgb(255 255 255 / 8%))"
  hover: "light-dark(#EEEEF0, #202020)"
  accent: "light-dark(oklch(.488 .217 264), oklch(.571 .21 264))"
  on-accent: "#fff"
  focus: "light-dark(oklch(.488 .217 264), #8EAAFF)"
  good: "light-dark(#166534, #86EFAC)"
  warn: "light-dark(#854D0E, #FCD34D)"
  danger: "light-dark(#A31833, #FDA4AF)"
typography:
  session-title:
    fontFamily: "system-ui, \"SF Pro Text\", Inter, sans-serif"
    fontSize: "1rem"
    fontWeight: 600
    lineHeight: 1.25
  session-body:
    fontFamily: "system-ui, \"SF Pro Text\", Inter, sans-serif"
    fontSize: ".875rem"
    fontWeight: 400
    lineHeight: 1.45
  message:
    fontFamily: "system-ui, \"SF Pro Text\", Inter, sans-serif"
    fontSize: ".875rem"
    fontWeight: 400
    lineHeight: 1.55
  control-label:
    fontFamily: "system-ui, \"SF Pro Text\", Inter, sans-serif"
    fontSize: ".75rem"
    fontWeight: 500
  primary-label:
    fontFamily: "system-ui, \"SF Pro Text\", Inter, sans-serif"
    fontSize: ".75rem"
    fontWeight: 600
  session-metadata:
    fontFamily: "system-ui, \"SF Pro Text\", Inter, sans-serif"
    fontSize: ".6875rem"
    fontWeight: 500
  code:
    fontFamily: "\"SF Mono\", Menlo, Consolas, monospace"
rounded:
  session-radius: ".4375rem"
  field: ".42rem"
spacing:
  session-space-4: ".25rem"
  session-space-6: ".375rem"
  session-space-8: ".5rem"
  session-space-12: ".75rem"
  session-space-16: "1rem"
  session-space-24: "1.5rem"
components:
  pairing-code:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.field}"
    height: "2rem"
    padding: ".32rem .55rem"
  connect:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.on-accent}"
    rounded: ".42rem"
    height: "2rem"
  send-message:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.on-accent}"
    rounded: "{rounded.session-radius}"
    height: "2rem"
    width: "2rem"
  session-row:
    textColor: "{colors.ink}"
    rounded: "{rounded.session-radius}"
    padding: ".375rem .5rem"
  composer:
    backgroundColor: "{colors.raised}"
    rounded: "{rounded.session-radius}"
    padding: ".5rem .75rem"
  turn-model:
    textColor: "{colors.ink}"
    rounded: "{rounded.session-radius}"
    typography: "{typography.control-label}"
  owner-message:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.ink}"
    typography: "{typography.message}"
    rounded: "{rounded.session-radius}"
    padding: ".5rem .75rem"
---

# Design System: Switchyard

## Overview

**Creative North Star: "The Active Session"**

The selected session, its transcript and its next reply share a single reading order. The rail keeps work within reach while the wider pane gives the conversation room. The composer stays at the bottom with the model for the next turn beside Send.

T3 Code is the desktop and mobile reference for density, hierarchy, proportions and interaction. Switchyard uses its own icons, labels and controls.

**Key Characteristics:**

- Neutral surfaces and thin boundaries keep attention on the transcript.
- Selection, focus and the primary action have distinct treatments.
- State, checked results and separate approval stay visible when relevant.

## Colors

### Primary

- `--accent` fills Send and other primary actions (light `oklch(.488 .217 264)`, dark `oklch(.571 .21 264)`), with white action text. Focus uses the light accent or dark `#8EAAFF`.
- Selection mixes 12% accent into `--canvas`. Green, amber and red pair with text for success, warnings and errors or destructive actions.

### Neutral

- `--surface` fills the page, including the pairing screen (`#FCFCFC` / `#000000`). `--canvas` holds the rail (`#FAFAFA` / `#111111`), and `--raised` backs the composer and owner messages (`#F4F4F5` / `#111111`).
- `--ink` is `#18181B` / `#F1F3F7`, and `--muted` is `#71717A` / `#A3A3A3`. `--line` supplies the 1 px separators (`#E4E4E7` / white at 8%). The pairing field uses a 1 px `--muted` border against the solid surface.
- The selected session's role label, quiet status and the composer placeholder use `--muted-on-tint`. Statuses with a semantic color keep that color. In light mode it mixes 84% muted with 16% ink (about `#63636B`). Dark mode uses the existing muted color.

## Typography

Use system-ui, SF Pro Text and Inter in that order, with a sans-serif fallback. Code and digests use SF Mono, Menlo or Consolas.

- **Session title** (1 rem, 600). Keep it close in scale to the transcript.
- **Body and session names** (.875 rem). Body is regular and runs at 1.55 line height in messages. Session names use 500 and rise to 600 when selected.
- **Controls and metadata** (.75 and .6875 rem). Controls use 500, primary controls use 600, and the smallest size serves row metadata and status.

## Layout

From 768 px up, the session rail and work pane sit side by side. The rail caps at 16 rem and contracts at tablet widths. The header minimum is 3 rem. Transcript and composer share a centered column capped at 46 rem, with agent messages capped at 68ch. The session spacing scale at default text size is 4, 6, 8, 12, 16 and 24 px.

Below 768 px, the work pane becomes one column. A modal drawer carries the same session list and navigation. Opening it focuses the current item. Escape or dismissal restores focus to the opener when the drawer stays closed. If the drawer reopens immediately, the list and focus stay inside it. Selecting a session moves focus to its heading, with a 3 px inset focus ring on mobile. The shell uses dynamic viewport height and safe-area insets. On a narrow screen it uses the visible viewport height when the keyboard reduces it. Draw compact mobile buttons 36 px high at the default text size. Give each a non-overlapping hit area of at least 44 × 44 px. This applies to Connect on the pairing screen as well as the compact workspace buttons. Use minimum sizes so labels can wrap and controls can grow with the text.

## Elevation & Depth

The work pane and rail are flat. Tonal fills set off the composer and owner messages. The drawer uses a 54% black scrim and a thin border with no shadow.

## Shapes

The session radius is .4375 rem (7 px at default size). The standard desktop control is 2 rem high. Inline outline SVGs carry the toolbar actions, with a 1 rem Send icon centered in its square.

## Components

- **Session row.** A compact title with the role and status underneath. Selection adds a tinted fill and a stronger title. The focus ring sits inside the row.
- **Pairing.** A stronger border marks the labeled password field on the solid surface. Connect uses the primary fill. On screens below 768 px and in the compact pairing layout at tablet widths, the fill is inset 4 px above and below. At the default text size, the 36 px face sits within a 44 px target. The tablet rule applies when the console container is at most the larger of 864 px and 30 rem.
- **Transcript.** Agent text sits on the work surface. The owner's message sits to the right on the raised surface. Result evidence and the separate approval action stay in context.
- **Composer.** A thin-bordered panel with a message field, a labeled next-turn model chooser and a blue Send button. Keyboard focus outlines the panel. Long model labels can wrap.
- **Details and Options.** Secondary actions sit in the compact session header and can wrap or move into a disclosure at smaller widths. The Demo disclosure appears in a demo workspace and explains that environment.

## Do's and Don'ts

### Do:

- **Do** keep the current session visible in navigation.
- **Do** show the model beside the action it affects.
- **Do** keep status and separate approval understandable in text.

### Don't:

- **Don't** use color alone to indicate state or selection.
- **Don't** use text glyphs in place of the outline icons.
- **Don't** add decoration that competes with the transcript.
