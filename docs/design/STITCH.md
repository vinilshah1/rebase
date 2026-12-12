# Stitch design handover

**Rebase Markdown Workspace Prototype** is the approved design project, ID `9606434182691173728`. [BRAND.md](BRAND.md) governs typography, colour, motion and interaction. The application screens below govern composition at the indicated sizes. The [production specification](../architecture/PHASE_2_PRODUCTION_SPEC.md) governs permissions, document state and recovery behaviour. These mappings describe UI states and leave application URLs open.

| Screen | Stitch screen ID | Composition or state it covers |
| --- | --- | --- |
| Rebase — Live Editor | `node_668233333416517924` | Desktop workspace navigation, document header, writing measure, collaborator controls and editor dialogs |
| Rebase — Onboarding & Empty Workspace | `node_13345899504688445086` | First-use workspace, first document action and transition to an untitled document |
| Rebase — Sign In | `node_11261760770362680419` | Labelled sign-in form with an inline invalid-field example |
| Rebase — Sync & Recovery | `node_17207642928170640879` | Editor recovery banner and readable local draft |
| Rebase — Tablet Editor (1024×768) | `node_2449910738030376901` | Tablet writing area and overlay navigation drawer |
| Rebase — Mobile Editor (390×844) | `node_12977422975804341678` | Compact toolbar, reserved sync row, page gutters and navigation drawer |
| Rebase — Landing Page | `node_7427933409894144325` | Secondary brand reference only. The deployed website is maintained separately. |

## Retrieve an approved design

The repository's Codex configuration exposes six read-only Stitch tools. On 12 December 2026, Codex CLI 0.166.0 reported the configured allowlist and Stitch returned all seven screens. Use the authenticated MCP connection with the existing external environment variable.

1. Use `list_projects` to locate the project if necessary. Call `get_project` with `name="projects/9606434182691173728"`. Its design-system instance is `node_4915106589720986563`. Use `list_design_systems` for design-system metadata.
2. Call `list_screens` with `projectId="9606434182691173728"`. Call `get_screen` using the full screen `name` returned by the list. Each screen in the table returned an `htmlCode.name`.
3. Pass the returned `htmlCode.name` to `download_file` as `name`. Read the returned `html` as text. Keep credential-bearing URLs, scripts and downloaded dependencies out of the handover.
4. When a screen returns `screenshot.name`, pass it to `download_file` and decode the returned `image` using the reported MIME type. Record the screen ID, dimensions and retrieval date alongside the image.

All seven individual screen responses lacked a screenshot file reference. The project thumbnail represents the project as a whole. For visual comparison, open the exact screen in Stitch and export its image manually. If export is unavailable, capture the approved canvas there and label it as a manual capture. Keep the image and its provenance under `docs/design/screens/`.

## Local design reference

The [Live Editor body markup](screens/live-editor.body.txt) is an inert text excerpt retrieved on 12 December 2026 from the Live Editor in the table. It preserves the navigation, typography classes, editor controls and dialog structure. To reproduce it, take the HTML from the opening `<body` through `</body>`, remove the script blocks including their contents, trim outer whitespace, and strip trailing whitespace from each line. The original head loads Tailwind and Google Fonts, and the generated source contains demonstration JavaScript. Use the excerpt for inspection only. Use Stitch exports for pixel comparisons.

Screen titles give intended target sizes. MCP reported a 1024×884 tablet canvas and a 390×884 mobile canvas. Use the titled viewport sizes for responsive implementation and record actual dimensions when comparing exported images.

## States still needing design evidence

The desktop HTML includes Share and Appearance dialogs and collaborator initials. The approved set has no dedicated screen for a permission change during editing, destructive confirmation, or the full sequence from connection loss through recovery. Static screens also leave motion timing, reduced-motion behaviour and keyboard focus transitions to the brand rules and implementation review. Resolve these details against the appropriate specification when implementing the affected screen.
