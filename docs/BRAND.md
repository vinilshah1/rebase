# Rebase application identity

A writer opens a research instruction, changes one sentence and sees a colleague select the next. The sentence, the selection and the identity of its author should be the three easiest things to read. When the colleague leaves, the page should be quiet enough to finish the thought.

This is creative direction for the future application. Rebase has a working collaborative synchronization proof of concept and a reviewed production architecture. The production MVP is in development. Screen descriptions below are prototype specifications. This document governs production design. Stitch is for prototyping and exploration. Follow this document wherever a prototype differs.

## Position and inheritance

Rebase is a collaborative Markdown workspace for the documents people give to language models. Writers, researchers, AI power users and technical teams maintain system prompts, agent skills, research instructions, specifications and shared context here. The unit of work is a document. The starting view is the writing surface. The useful outcome is a clear, portable piece of writing someone else can understand and revise.

| Evidence from the existing brand | Decision for the application |
| --- | --- |
| The homepage pairs an expansive Newsreader headline and italic emphasis with a compact lowercase Geist wordmark. The social image preserves this hierarchy at a glance. | Keep the wordmark. Give interface hierarchy to Geist. Make Newsreader an intentional choice for long-form writing. |
| The site uses paper `#F8F8F2`, green-black ink `#292D24`, muted olive `#4B5540`, rule `#D8DBCE` and terracotta `#A3462B`. Colour links illustration, controls and emphasis. | Move continuity into geometry. Use neutral whites, greys and black for the working environment. Retire terracotta calls to action and olive section backgrounds in the app. |
| The mark has three open strokes. The larger illustration has 17 ordered curves, three accent strokes and periodically shortened right ends. The collaboration illustration brings two edits into a shared passage. | Keep the three-stroke silhouette and the ragged right edge of the larger drawing. Let the intervals between baselines change as independent contributions settle into order. |
| The simulated editor shows a research folder, a rendered/source switch, Mira and Sam, sharing and sync status. Its lead sentence types itself. | Carry the recognizable document, tree and collaborators into prototypes. Real writing appears at input speed. Keep narrative copy and simulated typing outside the editor. |

The temporary [Rebase website](https://getrebase.tech/) supplied the historical brand evidence above. The production website will be redesigned. Product behavior follows the [production specification](SPEC.md), especially §§1, 5, 9–10.

### Reading the references

**ElevenLabs, identity.** Basement kept a recognizable logotype and derived a family of atmospheric images from a physical property of sound. In one application on a black field, a single chromatic tile interrupts a row of pale tiles. Its edges, scale and neighbours make the colour legible as an event. The lesson for Rebase is to choose one property of writing that can generate variations. Use the settling of lines onto baselines. Leave waveforms, Chladni figures and voice orbs with their source. [Basement’s case study](https://basement.studio/showcase/elevenlabs-visual-rebrand-for-the-voice-of-ai)

**ElevenLabs, marketing to tool.** The public homepage places a passage alongside a voice choice and Play control. The sample itself conveys what the technology does. In the published Studio Chapters view, a fine vertical divider ends the navigation area, purple markers identify a voice beside paragraphs, and the selected passage picks up that same tint. Export has strong black emphasis at the far edge. Colour connects two pieces of information across space. For Rebase, carry a collaborator’s identity from their initials to the edge of their selection. Put rarer actions at the edge of the document. These observations use public demos and documented interface captures. [ElevenLabs](https://elevenlabs.io/) · [Studio interface and interaction guide](https://elevenlabs.io/docs/eleven-creative/products/studio) · [Chapters view](https://elevenlabs.io/docs/_fern-files/_img/6f636820458f31c4388e8e6f5ce5433fba73340fc4e8712f0ec818f5966365d9.webp)

**Anthropic, editorial judgement.** The homepage gives a thesis room to be read before branching into research and model details. Geist’s identity studies move between people, typography and publication layouts. Abduzeedo’s account emphasizes collaboration and a modular visual language. Carry that sense of a human author into Rebase through paragraph rhythm, complete thoughts and candid explanations when work is at risk. An oversized italic title or cream shell would shift emphasis away from the writer. [Anthropic](https://anthropic.com/) · [Geist’s identity work](https://geist.co/work/anthropic) · [Abduzeedo’s account](https://abduzeedo.com/node/88673)

Use the requested **70% ElevenLabs / 30% Anthropic** as a decision rule. When placing a control, prioritise precision, continuity and economy. When setting a paragraph or explaining an interruption, prioritise reading rhythm and human language. Rebase supplies the subject, the line geometry and the reason for each transition.

## Constrained Magic

An ordinary editing session can pass entirely in monochrome except for meaningful presence or a warning. The signature moment is the first time an empty workspace acquires a document. The artwork already waiting beside the invitation to write briefly takes on colour, settles into parallel lines and gives way to the page. The writer can type as soon as the document exists.

**Retained mark.** Use the existing path in its 32 × 28 viewBox, stroke 2.3, transparent fill, current text colour. Preserve aspect ratio. Use at 24 px wide beside the 20 px wordmark, 8 px gap, 8 px clear space. Align the visible strokes with the middle of the lowercase letters. Use the mark alone at 20 px in tight headers. Keep it still, including during synchronization.

**Graphic construction.** On a 240 × 96 transparent field draw seven open 1.25 px strokes. End at y = 24, 32, 40, 48, 56, 64, 72. Start at x = 8 and those same y values plus offsets −16, −10, −4, 0, 5, 11, 16. Draw a cubic with horizontal tangents using control x = 72 and 96, arrive at x = 148, then extend horizontally to x = 232. Shorten the third and seventh terminals to x = 200 and 176. Keep each line individually traceable. At rest use the neutral secondary ink. At very small sizes use the existing mark. For static empty states, place the field 24 px above the heading, aligned to its left edge. Reserve clear space around the terminal strokes. Never draw behind text.

**Colour in time.** On confirmed creation, run one narrow multicolour band across the middle three strokes. By the midpoint the intervals are nearly even. In the last third the colour drains and the strokes resolve into the still header mark by crossfade between separate layers. Show the same neutral mark immediately in reduced motion. Skip on subsequent creates, failed creates and reopening a populated workspace. The animated drawing occupies only its original field, even as the surrounding view changes.

**Study, onboarding only.** Compare the line treatment with a single disappearing word, “Together”, briefly picking up the same colours in a decorative duplicate clipped to its letterforms. Keep the instructional heading and controls fully legible. Test one treatment per session. Retain the lines by default. Drop the word if it reads like generated text or draws attention after the editor has focus. Focus mode and source switching deserve continuity, with zero chromatic flourish. Export, saves, remote edits and joins use functional feedback.

## Colour specification

Each pair is light / dark. Choose theme by system preference with a local appearance override. The canvas fills the viewport. Header, editor and dialog share its hue. A fine edge signals a change of plane.

| Token | Light | Dark | Use |
| --- | --- | --- | --- |
| canvas | #FFFFFF | #151515 | Writing, header, menu and dialog surface |
| inset | #F8F8F8 | #1C1C1C | Navigation, code, table heading |
| hover | #F0F0F0 | #292929 | Hovered row or quiet action |
| selected | #E6E6E6 | #353535 | Current row, pressed quiet control, active mode |
| text | #191919 | #F2F2F2 | Body, heading, primary action fill |
| secondary | #595959 | #B8B8B8 | Breadcrumb, metadata, secondary icons |
| rule | #DEDEDE | #363636 | Decorative separator only |
| outline | #777777 | #929292 | Required field boundary, unchecked box |
| focus | #252525 | #F4F4F4 | 2 px solid ring outside 2 px canvas gap |
| on-primary | #FFFFFF | #151515 | Label on primary fill |
| primary-hover | #313131 | #DDDDDD | Filled action under pointer |
| primary-pressed | #444444 | #CCCCCC | Active filled action |
| disabled-ink | #707070 | #999999 | Inactive control on inset, paired with disabled semantics |
| selection-local | #D6D6D6 | #494949 | Local text selection, retain text ink |
| scrim | #000000 at 20% | #000000 at 48% | Modal backdrop, no background blur |

Primary fill is rare. Reserve it for the single commitment in a view, such as Create document or Share in the permission dialog. Secondary actions are text with optional icons. Selected tree rows also use a 2 px leading ink stroke and medium label. Keep dimensions identical in every state.

| Semantic role | Light ink / surface | Dark ink / surface | Pair with |
| --- | --- | --- | --- |
| Confirmed | #216147 / #EDF7F1 | #9DDBB7 / #1C3024 | Check and confirmation text when explicit acknowledgement is useful |
| Attention | #784B10 / #FFF5DF | #EFCA85 / #32291C | Clock or warning triangle and outstanding action |
| Failure | #942E37 / #FCEFF0 | #F5A7AD / #361F22 | Alert and recovery action |
| Information | #365B73 / #EEF4F7 | #ABCFE3 / #202C32 | Information icon and explanatory text |

Use neutral secondary ink for ordinary “Synced”. Reserve semantic fills for the smallest region that explains a consequential state. Link text uses body ink and a continuous underline. Text and labels require ≥4.5:1 contrast, large type ≥3:1, essential icons, focus and necessary control edges ≥3:1 against adjacent surfaces. Verify actual composited pairs, including hover, selection and dark theme. Fine decorative rules cannot be the only indication of an interactive control.

**Presence is a separate palette.** Assign a stable slot per collaborator within the document. Allocate distinct slots to visible users before reusing one. The pair below supplies the solid caret/label fill, light then dark. Use white label text in light theme and #151515 in dark. Tint selections with the same slot at 12% over light canvas or 18% over dark. Render overlaps as separate edge ticks with a single tint layer. Keep the text ink unchanged.

| Slot | Light | Dark | Identity cue on reuse |
| --- | --- | --- | --- |
| Lake | #175E78 | #83CADF | Initials plus full name on inspection |
| Mulberry | #84365D | #E6A2C2 | Same |
| Pine | #326248 | #9FD5B2 | Same |
| Ochre | #78511E | #DEC38D | Same |

**Expressive inks.** Use vermilion #FE6045 at 0%, apricot #FFB45E at 44%, citron #DDEB71 at 70% and mineral green #42B99C at 100% in a 90° linear gradient. Dark-theme stops are #E66A55, #ECB172, #CCD77C and #58AE98 at the same offsets. Mask into strokes, leaving at least four neutral. Limit the moving coloured segment to 64 px of the 240 px drawing. A pre-rendered 4 px soft edge may sit directly beneath the band at 16% opacity. Colour conveys no required information. No gradient backgrounds, gradient buttons or reusable “accent” alias.

## Type and the written page

Use the three existing, self-hostable families. Geist’s compact counters and range of weights support closely aligned controls and a clear sans-serif document. Newsreader’s modulation and true italic make sustained reading feel personal at text sizes. IBM Plex Mono gives Markdown punctuation and indentation predictable widths. All three repository license files specify SIL Open Font License 1.1, permitting commercial use. Distribute the license notices with the fonts. Use real italic faces for prose emphasis, cover the languages in the document and use metric-compatible fallbacks where available.

| Role | Face, weight | Size / line height (px at default zoom) | Tracking |
| --- | --- | --- | --- |
| Wordmark | Geist 550, lowercase rebase | 20 / 24 | −0.045em |
| Welcome display | Geist 500 | 40 / 48 | −0.035em |
| Document H1 | Geist 550 | 36 / 44 | −0.03em |
| H2, H3 | Geist 550 | 24 / 32, 20 / 28 | −0.02em |
| H4–H6 | Geist 600, 550, 500 | 18 / 28, 17 / 26, 16 / 24 | 0 |
| Document body | Geist 400, strong 600 | 18 / 30 | 0 |
| Editorial reading option | Newsreader 400, strong 600 | 21 / 32 | 0 |
| Dialog title | Geist 550 | 20 / 28 | −0.015em |
| Interface, controls | Geist 400, action or selected 500 | 14 / 20 | 0 |
| Metadata, sync, cursor label | Geist 450 | 12 / 16 | 0 |
| Source, fenced code | IBM Plex Mono 400 | 15 / 24 | 0 |
| Inline code | IBM Plex Mono 400 | 0.88em / inherit | 0 |

Use rem equivalents and allow zoom and text scaling. Serif mode changes document prose and headings together, with H1–H3 in Newsreader 500 at 38/46, 28/36 and 23/30. Keep chrome in Geist. Use Geist/system-ui, Newsreader/Georgia and IBM Plex Mono/ui-monospace fallbacks. On phones use 30/38 H1, 22/30 H2, 17/28 body or 20/30 serif. Set flush left with a ragged right edge. Target 60–75 characters in a typical prose line on desktop, cap the column at 672 px, and allow shorter mobile lines. Use 16 px after paragraphs, 32 before sections, 8 between heading and text, 24 after H1. Collapse adjacent block spacing to the larger value.

## Geometry and components

Use a 4 px base with 4, 8, 12, 16, 20, 24, 32, 40, 48, 64 and 80 px steps. Reserve 1–2 px for rules, optical correction and focus. Lay out two persistent regions on desktop, navigation and a flexible writing region. Place transient overlays above them. Inside the writing region use equal flexible gutters around a single bounded column. A 12-column marketing grid adds little to this composition.

| Element | Construction |
| --- | --- |
| Shell | At ≥1100 px, 256 px navigation, 56 px header, full-height canvas. Sidebar and header rules meet at one seam without doubled pixels. Header controls inset 16 px. |
| Page | 64 px from header bottom to H1 line box. Centre the column in the remaining workspace. Reserve a minimum 32 px side gutter. Anchor contextual UI to existing gutters or overlay the shell. Opening Share or a menu preserves wrap width and scroll. |
| Tree | 12 px sidebar inset, 36 px row, 6 px radius, 8 px inner gap. Reserve a 16 px disclosure slot for folders and leaves. Indent 16 px per level. At deep levels scroll tree horizontally on demand and expose the full path on focus. |
| Buttons and fields | Desktop actions 36 px high with 12 px side padding, 6 px radius. Fields 40 px high with 12 px padding and 1 px outline. Icons alone use square targets. Touch targets ≥44 × 44 px including spacing. |
| Icons | Draw interface icons on a 20 px grid at 1.5 px stroke, round joins, flat or subtly rounded ends throughout a family. Use 16 px glyphs in rows and 20 px in header controls. Centre visible ink, allowing a 1 px correction for an asymmetric chevron. |
| Menus | Min 192 px wide, 4 px inner padding, 32 px items, 8 px outer radius and 1 px rule. Align an outside edge to the trigger, 4 px gap. Flip at viewport boundaries, clamp with 8 px clearance. Group destructive actions after a rule. |
| Dialogs | 440 px max width, 24 px padding, 12 px radius, 1 px rule, canvas surface. Align title, fields and explanatory text on one left edge. Actions share a baseline at the right. Use the scrim for separation. |
| Density | Comfortable is default. Compact pointer layouts may use 32 px tree rows and actions, 28 px menu items. Preserve prose measure, line height and focus-ring clearance. Touch always overrides compact density. |

Centre a 20 px label line box and its icon together. In dense rows align labels to the same text start, regardless of hover-only actions. Reserve the end slot so showing an ellipsis cannot shift the label. Use flat planes, 1 px separators and keyed alignment throughout. Keep decorative separators inset to match the first and last meaningful controls.

**Responsive composition.** From 768–1099 px default to a closed navigation drawer, 280 px wide as an overlay, with 32 px page gutters. Below 768 px use 20 px gutters and a drawer up to min(320px, 100vw − 44px). The mobile header contains navigation, a truncating title and More. Move Share, source switch, focus and export into More. Place sync text in a reserved status row below the header, persist warnings above the text, and keep the editor above the software keyboard. Honour safe-area insets. Let a dialog use available width minus 32 px or become a full-height sheet when keyboard and text scaling leave too little height. Never introduce horizontal page scroll for wide Markdown.

## Writing, navigation and collaboration

**The open document.** Put the lockup and collapse control at the head of the tree. Under it, place New document, Search, the personal folder tree, then Shared with me. Settings sits at the foot. Across the document header, show the containing folder and filename on the left. Put the sync label, compact presence group, Share and More on the right. More contains Copy Markdown, Download Markdown, View source and Enter focus mode. In source or focus mode provide an explicit way back. The title in the document is the first Markdown heading. Renaming a file changes its metadata independently of that heading. A new empty file has an immediately available caret and an accessible editor name.

**Focus mode.** Remember the current block, selection, pixel offset within the viewport, original tree state and page width. Keep the reading column at its current coordinates while navigation retracts toward its own edge. Reserve the header’s layout space while quiet controls disappear. Leave Exit focus mode and any actionable status at the top. On mobile retain access to the status row above the keyboard. Escape returns from focus mode when a nested menu or composition does not own it. Restore the original geometry around the same block even after edits. Dismissing focus should feel like revealing the room around the page.

### Markdown editing contract

Live and Source are two presentations of the same editable string. In Live, decorate visible blocks. Reveal literal delimiters on the active range wherever hiding them would make selection, deletion or composition ambiguous. Preserve authored whitespace, escapes, blank lines and trailing newlines in both modes and on export. Keep the same editor instance, selection anchors, undo history and nearest visible block when toggling. A change of metrics may rewrap lines. Correct scroll against the anchor once after layout. Leave glyphs sharp and stationary during the change. The only animated element is the mode control.

| Markdown | Live appearance and editing detail |
| --- | --- |
| Headings and paragraphs | Follow the type ladder. Preserve heading levels and empty paragraphs. Suppress a duplicate decorative title above H1. |
| Emphasis and links | True italic and semibold. Underline links with a 1 px line offset 3 px. In editing, click places the caret. Offer Open link through an accessible contextual action. Reveal destination in source. |
| Lists | 24 px indentation per level. Align wrapped lines to the first character of the item. Use hanging numerals for ordered lists. Preserve explicit numbering in source. Task boxes, where supported, map directly to the literal bracket marker. |
| Quotation | 2 px neutral outline-colour left rule, 16 px inset, body size and ink. Keep the reader’s chosen face. No oversized quote glyph. |
| Inline and fenced code | Inline uses a small inset fill, 3 px radius and 3 px side padding. Fence has 12 px padding on inset, 6 px radius and local horizontal scroll. Put a supplied language identifier in the caption margin. Preserve indentation. |
| Tables | Where supported, align cell text left and numeric columns right. Use 8 × 12 px cell padding, inset header, horizontal rules. Make wide tables independently scrollable with keyboard access. Switch to source for literal pipes and alignment marks. |
| Breaks, images and extensions | A thematic break spans the measure at 1 px. Preserve hard breaks. Render image alt text or the source reference without automatic remote fetch. Display unsupported syntax literally. Keep raw HTML inert. |

Use normal text selection, standard editing shortcuts and local-intent undo. Remote changes must not consume the writer’s undo step. No permanent formatting ribbon, split panes, syntax rainbow, gutter numbers or executable fences. Copy and download serialize the current local Markdown. “Copied” follows clipboard success. “Download started” follows browser handoff. On failure show the actual action available, such as “Select and copy the text”.

### Finding and organising work

Folders come before documents, then sort by case-insensitive name. Show filename and extension as one label. On selection, keep focus visible independently of the current document state. Search filters the user’s available document names, includes parent path for owned results and owner for shared results. A keyboard-accessible Search action and Cmd/Ctrl+K open the same field. Arrow keys navigate results, Enter opens, Escape returns to the invoker. Tree arrows step between visible items, Right expands or enters, Left collapses or goes to parent, Home/End reach the bounds. Provide a named actions button accessible on focus and touch as well as pointer hover.

New document creates in the chosen owned folder. Use an inline filename field on the row for rename. Select the basename, preserve the extension where present, Enter confirms and Escape restores. Keep focus on that item after sorting. Move opens a folder picker with destination path and Move here. Exclude descendants and invalid targets. Drag may call the same operation, with a keyboard equivalent. On failure retain the original location and proposed name or destination. Show the full name and path when truncation or duplicate names need disambiguation. Shared with me is a flat list with owner and role. Only the owner can rename, move, delete or grant access. Confirm document deletion with the filename and state that deletion is permanent and removes access for everyone.

### People in the page

Use a 2 px remote caret with a small coloured cap, placed at the text anchor in a non-layout layer. Selection tint sits behind glyphs. Show a short name for 1.5 s on first appearance, then leave the cap. Show names again through pointer inspection or the keyboard-accessible presence list. Shift a label above or below the line to avoid covering the local caret. Collapse overlapping flags to caps. Never auto-follow, scroll, announce or ease between positions on each remote keystroke.

In the header, use 24 px initial circles with 2 px canvas separation and at most three visible people. A +N button opens the named list. The accessible name includes the number of people. Join or leave changes opacity in a fixed slot over 180 ms and leaves document geometry intact. Multiple arrivals coalesce into one list update. A viewer can be present. Keep role separate from activity.

**Share document.** Owner sees the filename, an exact registered username field, a Viewer / Editor selector, then Share. Below, list people with explicit roles and an accessible action to change or remove a grant. Default new grants to Viewer. Explain “Viewers can read this document. Editors can change its text.” Preserve input on lookup failure, prevent duplicate submits and show success only after confirmation. For grantees, expose their current role and owner without management controls or private folder paths. Sharing applies to this document only.

## Synchronization and recovery

The writer needs two answers: whether the shared document includes their last change, and what they can do if it does not. Track connection, permission and pending local edits independently. A restored connection alone cannot clear an unsaved warning. Keep one status location. Use an inline persistent message for action, with a separate line for the condition of the draft. Preserve reading position if the message grows.

| Condition in the proposed client | Visible wording | Behaviour |
| --- | --- | --- |
| Ready, caught up, all local edits confirmed in order | ✓ Synced | Quiet secondary text. Accessible detail “All changes saved to the shared document.” No toast or pulse. |
| Pending local edits | Saving changes | Update state immediately. During bursts keep a stable label width and coalesce announcements. Never flash success between adjacent keystrokes. |
| Connection lost | Reconnecting | If pending, add “Unsaved changes in this tab.” Preserve local text within client limits. Offer Retry when useful. |
| Recovering ordered state | Recovering document | Pause conflicting actions while reconciling. Keep the draft visible. Retain unsaved warning until confirmed. Avoid fabricated progress percentages. |
| Owner permanently deleted the document | Document unavailable | End the editing session. Keep any unsaved draft already in the tab available for Markdown export. |
| Service temporarily unavailable | Document temporarily unavailable | Offer Retry. With no locally loaded text, show an inline unavailable view. With a draft, keep it available for export. |
| Edits still unresolved after 15 s, or explicit failure sooner | Changes haven’t been saved | Persistent attention banner. “Keep this tab open. Download a copy before you leave.” Offer Download Markdown and Retry when retryable. Memory-only pending edits can be lost on reload. Use best-effort unload warning. |
| Viewer or editor downgraded | View only | Disable editing, preserve reading and selection. On downgrade, explain “Your access changed to Viewer.” Surface any outstanding local draft separately. |
| Access revoked | Access removed | Stop updates and submissions, close the shared view. If a draft was already held locally, offer Download local draft with its unsynced status. Return to workspace. |
| Terminal rejection or inconsistent document | Editing paused | Show a persistent recovery panel. Explain “Rebase couldn’t confirm all your changes.” Keep the local draft available. Offer Download local draft and an applicable recovery action. For confirmed abandonment, explicitly confirm discarding pending edits before starting a fresh session. For quarantined content keep editing blocked. |

A rollback, limit or rejected paste must identify what happened to the input. Example: “This paste exceeds the document limit. The document still contains your previous text.” A downloaded pending draft is labelled in the export UI as including unsynced edits. Do not inject a warning into its Markdown. State that uncommitted edits can recover after a temporary disconnect while the same tab stays open and can be lost on reload or tab closure. Keep the unsaved-change warning and manual Markdown export available while the draft is in memory. Errors take precedence over brand transitions and remain visible in focus mode. Permission loss takes precedence over retry actions.

## Supporting views and language

| View | Composition and copy |
| --- | --- |
| Sign in / registration | One 360 px form, centred horizontally, upper third vertically on tall screens. Mark, 24 px gap, task heading, persistent field labels, primary submit, alternate sign-in/registration link. Follow the actual credential contract. Preserve valid entries on errors and focus the first invalid field. |
| Empty workspace / onboarding | Align a compact group with the future document’s left edge. Show the line field, “Your documents”, one sentence “Keep the instructions and context you write for AI together.” and New document. This first-use view doubles as onboarding. No mandatory tour. |
| Empty folder / no search results | Plain text in place: “This folder is empty” with New document, or “No documents match ‘review’” with Clear search. No repeated illustration. |
| Settings | Narrow 560 px column, Appearance heading, labelled Theme (System, Light, Dark) and Writing typeface (Sans, Serif) choices. Preview one real sentence. Apply locally and immediately. Place account actions in a separate ruled group. |
| Menus / dialogs | Sentence case. Close menus on selection or Escape. Give dialogs a visible heading and close action. Initial focus goes to the task field, or the least destructive choice for a destructive confirmation. Restore focus on dismissal. |
| Errors | Put field errors directly beneath the field and describe how to correct them. Screen-level failure keeps document context and an available next action. Avoid humour, colour-only messages and auto-dismissal of unresolved failures. |

Brand language can describe a relationship: “Independent thoughts. A shared direction.” It belongs beside an illustration in first-use material. Functional language names an object and action: **New document**, **Move here**, **Copy Markdown**, **Download local draft**, **Reconnecting**, **Remove access**. Avoid “Begin a thought”, “Carry your ideas elsewhere” and “Finding our way back”. Name the person or document when that resolves ambiguity. Use sentence case, present tense, plain verbs and real consequences. Use a period for a complete message. A simple “Copied” needs no punctuation.

## Motion and implementation requirements

Logical state changes on activation. Typing, selection, keyboard focus, pressed state and shortcut execution take effect on the next available paint. A transition may finish after the user has taken their next action.

| Token | Duration | Easing and purpose |
| --- | --- | --- |
| immediate | 0 ms | Caret, input, selection mapping, visibility semantics and focus. |
| acknowledge | 80 ms | Linear colour response on release. Pressed fill takes effect immediately. |
| small | 180 ms | Enter curve for menu or presence opacity. Menu begins at 98% size, origin at trigger edge. |
| component | 300 ms | Dialog surface scales 0.985 → 1 around its centre while scrim reaches target opacity in 180 ms. |
| spatial | 440 ms | Navigation or focus transition along the originating edge. Maintain page anchor throughout. |
| signature | 840 ms | First-document illustration only. No action depends on its completion. |

Enter curve cubic-bezier(0.16,1,0.3,1), exit cubic-bezier(0.4,0,1,1), spatial reversal cubic-bezier(0.45,0,0.2,1). Exit small surfaces in 120 ms and dialogs in 180 ms. Menus fade 0 → 1 while scaling from the trigger. Exits return toward that same origin. Drawers travel their own width, masked by the viewport edge. Never slide every new element up a fixed distance. Use no springs or overshoot in chrome. Stagger only artwork paths, 24 ms offsets on at most three paths within the 840 ms total. Text, controls and search results become available together.

Interrupt on a new intent. Reverse from current progress with remaining duration proportional to distance. Retarget from the current presentation value when a destination changes. Cancel stale completion callbacks. Repeated opens converge on one open view. An exiting overlay relinquishes input immediately and cannot trap tab focus. Starting to type during the signature dismisses its overlay without touching the caret. On reduced motion use immediate geometry and settled neutral art. Permit an optional ≤80 ms opacity change for chrome. Disable travel, colour sweeps, scale and stagger. Respect changes to the preference while a transition is running.

**Rendering and verification.** Aim for fluid motion at 60 fps on ordinary supported devices and at display refresh where practical. A graceful easing curve cannot repair a dropped frame. Profile frame time (about 16.7 ms at 60 Hz, 8.3 ms at 120 Hz), input-to-paint delay, layout and long tasks separately. These are engineering targets. Measure a real mid-range phone with its keyboard open and a desktop with a long document, remote selection and repeated focus toggles. Check interruption halfway through every transition.

Animate compositor-friendly transforms and opacity. Precompute a small masked colour strip and crossfade static path drawings. Avoid animating large gradients, filters, blur radius, column widths or text metrics. For moving chrome, measure endpoints once and transform an isolated overlay. Keep the live editor at final stable metrics. Batch layout reads before writes. Limit layer promotion to the transition lifetime. Cancel work when hidden or offscreen. Keep the React shell, presence updates and illustration lifecycle separate from CodeMirror transactions. One editor view per mount, narrow subscriptions, no full-tree rerender on keystrokes. Preserve selection and active IME composition. Test real composition, zoom, keyboard-only operation and forced colours. Ensure zoomed text can grow without clipping in nominally fixed-height controls.

**Acceptance tests for the design.** Read two screens of prose in each theme. Open Share and return to the same word. Interrupt focus mode halfway through. Toggle source across a multiline selection. In a narrow viewport edit with the keyboard open, reconnect with pending edits, and download the local text. Simulate a failed copy, a downgraded editor, revoked access with a local draft, and two collaborators with similar names. Verify that people can distinguish authors, identify the unsaved state and recover the text in grayscale and reduced motion. Announce meaningful status changes through a polite live region, urgent loss of access or work through a single alert. Avoid narrating each save, cursor movement or remote edit.

**Exclude from reviews.** Reject generic AI SaaS imagery, sparkle icons, purple-blue washes, gradients on everyday surfaces, permanent glows, glassmorphism, heavy shadows, rounded card collections, bento grids, decorative badges and rows of pills. Exclude Claude-like cream/terracotta shells, oversized editorial headlines, chat composers, IDE rails, terminals, excess tabs, prompt runners and generator controls. Reject arbitrary slide-ins, continuously moving backgrounds and decorative motion in the writing surface. Inconsistent insets, unreadable muted labels, hidden focus and colour-only status are design defects. Remove an element when it has no writing, navigation, collaboration or recovery purpose.

## Google Stitch — Prototype Generation Direction

Generate application prototypes for **Rebase**, a writing-first collaborative Markdown workspace for the instructions, skills, specifications and context people give to language models. The writer arrives to work on a document. Make the page immediately readable, even in a small preview. These screens describe the production MVP under development. Use fictional document content and people.

### Art direction and exact palette

Draw a precise neutral instrument with a human reading rhythm. Give ElevenLabs roughly 70% of the influence through controlled hierarchy, exact alignment, neutral surfaces and purposeful motion. Give Anthropic 30% through prose rhythm, whitespace and thoughtful wording. Give Rebase its own signature: separate horizontal strokes that bend once and settle onto evenly spaced baselines, like several authors’ lines becoming a paragraph. **Constrained Magic** means a single localized chromatic event at first-document creation. Most frames should have no decorative colour.

Use the following values as named styles. Each pair is light / dark.

| Style | Values | Assignment |
| --- | --- | --- |
| Canvas / dialog surface | #FFFFFF / #151515 | Full editor, toolbar, overlays |
| Inset | #F8F8F8 / #1C1C1C | Sidebar, fences, table headings |
| Hover, selected | #F0F0F0 / #292929, #E6E6E6 / #353535 | Quiet control hover, then current row with 2 px leading ink mark |
| Ink, secondary | #191919 / #F2F2F2, #595959 / #B8B8B8 | Document and primary fill, then metadata |
| Decorative rule, control outline | #DEDEDE / #363636, #777777 / #929292 | Single-pixel seam, then required field edge |
| Focus | #252525 / #F4F4F4 | 2 px ring with 2 px canvas separation |
| Primary label, hover fill, pressed fill | #FFFFFF / #151515, #313131 / #DDDDDD, #444444 / #CCCCCC | One dominant commitment per view |
| Disabled, local selection | #707070 / #999999, #D6D6D6 / #494949 | Disabled label on inset, then selection behind ink |
| Scrim | #000000 at 20% / #000000 at 48% | Modal only |
| Confirmed ink on fill | #216147 on #EDF7F1 / #9DDBB7 on #1C3024 | Explicit success, ordinary sync stays neutral |
| Warning ink on fill | #784B10 on #FFF5DF / #EFCA85 on #32291C | Unsaved or pending action |
| Failure ink on fill | #942E37 on #FCEFF0 / #F5A7AD on #361F22 | Error with remedy |
| Information ink on fill | #365B73 on #EEF4F7 / #ABCFE3 on #202C32 | Informational notice |
| Collaborator slots | #175E78 / #83CADF, #84365D / #E6A2C2, #326248 / #9FD5B2, #78511E / #DEC38D | 2 px caret, initials and short name. Selection tint 12% / 18%. Label ink white / #151515. |
| Signature stops at 0/44/70/100% | #FE6045, #FFB45E, #DDEB71, #42B99C / #E66A55, #ECB172, #CCD77C, #58AE98 | Horizontal vermilion–apricot–citron–mineral band clipped to three strokes within a 240 × 96 px illustration |

Use Geist for the wordmark (550, 20/24, −0.045em), welcome heading (500, 40/48, −0.035em), H1 (550, 36/44, −0.03em), H2 and H3 (550, 24/32 and 20/28, −0.02em), then H4–H6 (600 at 18/28, 550 at 17/26, 500 at 16/24). Default body 400 at 18/30, strong 600. UI 14/20 at 400 or 500, status 12/16 at 450, dialog titles 20/28 at 550. Normal tracking unless specified. Writing alternative Newsreader 21/32, H1 38/46, H2 28/36, H3 23/30. Source and fences IBM Plex Mono 15/24 at 400. Inline code 0.88em. Preserve italic and strong emphasis. Limit prose to 672 px, aiming for 60–75 characters per line. Paragraph gap 16 px. H1 bottom gap 24 px, later heading top/bottom gaps 32/8.

### Compose the first frame

1. Start at **1440 × 900**. Draw a 256 px full-height navigation surface at x=0. Its right edge meets the white workspace. Run the 56 px header across both regions with one bottom rule. Place the existing three-stroke mark (24 px wide) and lowercase rebase 8 px apart inside navigation. If drawing the mark, use viewBox 0 0 32 28 and the path below at 2.3 px stroke, current ink, no fill.
2. Below the lockup, align New document and Search to the tree inset. Use 12 px outer insets, 36 px tree rows, 16 px disclosure slots and 16 px depth increments. Show **Research & writing** expanded, **Research assistant.md** selected, then **Source notes.md** and **Writing principles.md**. Add a collapsed **Agent instructions** folder in folder sort order and a separate **Shared with me** list. Settings anchors the bottom. The current row has a neutral fill, medium label and inset leading stroke.
3. The document header starts at x=272 with the folder and filename in 14 px type. At the right show a check and “Synced”, 24 px M and S initials, quiet Share and a named More button. Open More to expose View source, Enter focus mode, Copy Markdown and Download Markdown. Preserve space for text by collapsing lower-priority actions at narrower widths.
4. The workspace is 1184 px wide. Centre a 672 px column at **x=512**, with its H1 line box at **y=120**. The text starts on the canvas itself. Use one vertical axis for title, paragraphs and section headers. List text hangs 24 px inward. Align the quote rule to the main text axis. Show one short remote selection on “original source”, tagged Mira in the lake slot. Leave the remainder of the page clear. No enclosing card, format ribbon, silhouette of a sheet of paper, placeholder chat box or decorative footer.
5. Components use the 4 px spacing family (4/8/12/16/20/24/32/40/48/64/80). Action height 36 px, horizontal padding 12, radius 6. Fields 40 px, padding 12. Icons use 16 or 20 px boxes with 1.5 px strokes and 8 px label gaps. Menus align to the trigger edge at 4 px distance, min width 192, radius 8. Dialogs max 440 px, padding 24, radius 12. Maintain equal icon/label optical centres. Opening overlays must preserve text wraps and caret position.

```text
M3 5C12 5 12 11 21 11H29M3 13C12 13 12 17 21 17H29M3 21C12 21 12 23 21 23H29
```

Use this same file for Live, Source, Share and focus frames. The example is the writer’s own content, independent of any model response.

```markdown
# Research assistant

Help me understand how small teams maintain shared knowledge.
Write for a reader who will use the findings to make a decision.

## Evidence

- Cite the original source for each factual claim.
- Separate an observation from your interpretation.
- Keep unresolved questions in `source-notes.md`.

## When sources disagree

Describe what each author measured and when. Keep both accounts
until the difference can be explained.

> A precise question is a useful outcome of research.
```

### Required frames and interaction studies

| Frame set | Show in stills | Demonstrate in interaction |
| --- | --- | --- |
| Editor | Desktop light and neutral dark. Source with literal Markdown. Focus with a visible exit and the same text anchor. | Type immediately. Toggle Live / Source with a selection intact. Collapse tree and reverse focus halfway through. Preserve input and scroll. |
| Navigation | Folder expanded, search results with paths, inline rename, Move dialog and shared document with Viewer role. | Arrow-key navigation, Enter opens, Escape restores previous focus. Restrict rename, move and permissions to owner. |
| Presence and sharing | Two initial circles, one brief named caret, separate role list. Share dialog with exact registered username, Viewer / Editor and Share. | Open at trigger, grant, report confirmation, return focus. Show a quiet join/leave without page movement. |
| Sign in and registration | One 360 px labelled form on canvas, inline invalid-field example, clear submit and alternate action. | Show validation beside the input while retaining other field values. Include the Turnstile challenge on public registration and provide actionable feedback if verification fails or the request is rate-limited. |
| Onboarding / empty workspace | Seven-line drawing, Your documents, short explanatory sentence, New document. Also show neutral settled editor immediately after creation. | First successful create only: three strokes briefly carry colour while the drawing settles. The editor accepts input as soon as available. |
| Sync and recovery | Synced, Saving changes, Reconnecting with unsaved edits, Recovering document, unavailable, View only, Access removed and Editing paused. Include an unresolved draft with Download local draft. | Drop the connection after a local edit. Keep the warning until confirmed. After 15 s unresolved, show “Keep this tab open. Download a copy before you leave.” Demonstrate retry and explicit recovery. Revocation closes shared access and permits exporting the draft already in memory. |
| Settings, menus and export | Appearance choices for theme and writing face, anchored More menu, concise copy success and persistent copy failure. | Apply appearance immediately. Copy current local Markdown, label unsynced export in UI, offer manual copy when needed. |
| Mobile | **390 × 844** editor, drawer, Share sheet, keyboard-open writing view and unsaved warning. Check **320 px** width and a **1024 × 768** tablet. | Drawer overlays editor. Return to the same paragraph after dismissal. Keep caret and recovery action accessible above keyboard and safe area. |

At ≥1100 px dock the sidebar. At 768–1099 px start with a closed 280 px overlay drawer and 32 px page gutters. Below 768 px use 20 px gutters, a drawer up to min(320px, 100vw − 44px), 30/38 H1, 22/30 H2 and 17/28 body. On the phone show menu, truncating filename and More across the top, sync in a reserved row beneath. Move secondary actions into More. Use touch targets ≥44 px. Wide code and tables scroll within their blocks.

**Motion boards if interaction is unavailable.** Use three adjacent frames per study with the following state changes. Timing belongs in prototype annotations outside the interface.

| Trigger | Start | Intermediate | End |
| --- | --- | --- | --- |
| Create first document, 840 ms | Neutral seven-stroke field, unequal spacing at left, level terminals at right | At 360 ms a 64 px colour band crosses the middle three strokes, spacing nearly even, new document available | Colour drains into neutral lines, field crossfades into still header mark, caret ready. Reduced motion goes directly to end. |
| Enter focus, 440 ms | Open tree and header, anchor a word mid-viewport | Sidebar partway behind left edge, header secondary actions receding, same line at same x/y | Exit focus mode and essential status remain, same line and reading width. Reverse from any point. |
| Source toggle, 180 ms | Rendered heading, caret in same paragraph as selection | Source markers visible immediately, only the mode control changes emphasis | Stable raw source in mono, selection mapped to the same words. Switch back without a text dissolve. |
| Share, 300 ms | Focus on Share, document stationary | Scrim reaching opacity, dialog at 0.99 scale, focus in username field | Dialog at full size. Escape closes in 180 ms and restores focus. |

Apply 0 ms logical feedback, 80 ms release colour, 180 ms small transitions, 300 ms component, 440 ms spatial and 840 ms signature. Enter cubic-bezier(0.16,1,0.3,1), exit cubic-bezier(0.4,0,1,1), spatial cubic-bezier(0.45,0,0.2,1). Prefer transform and opacity. No queued flourishes. Reduced motion uses immediate final geometry and neutral art. Typing, shortcuts and recovery actions take priority over transitions.

**Prototype acceptance.** Readable at 200% text size, reflow at 320 px. Minimum 4.5:1 for ordinary text, 3:1 for large text and essential visual boundaries. Keep visible keyboard focus, accessible control names, non-colour identity and status cues, logical tab order, focus return, labelled roles, and screen-reader announcements for meaningful failures. A static frame can document those semantics with annotations. Demonstrate keyboard handling, caret preservation and interruption in the interactive prototype.

**Exclude** generic AI gradients, glows, glass, oversized rounded cards, pill navigation, decorative badges, bento grids, heavy shadows, animated backgrounds, arbitrary slide-ups and decorative motion inside the page. Exclude cream-and-terracotta Claude styling, vague action labels, uneven padding and low-contrast chrome. Keep chat, generation, prompt execution, IDE rails, terminals, public links, folder sharing and history dashboards out of the prototype.
