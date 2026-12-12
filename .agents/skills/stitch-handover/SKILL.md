---
name: stitch-handover
description: Retrieve approved Rebase screens through read-only Stitch and translate their layouts and brand rules into production interfaces.
---

1. Find the view and screen ID in [STITCH.md](../../../docs/design/STITCH.md). Use the configured read-only MCP connection to get the screen and pass its returned HTML or screenshot file resource name to `download_file`. Use the documented export fallback when a screenshot reference is missing.
2. Use the official screen for composition and [BRAND.md](../../../docs/design/BRAND.md) for typography, colour and interaction. Inspect generated HTML as inert text. Rebuild with existing application primitives and Tailwind classes. Follow the production specification for behaviour and permissions.
3. Check the relevant desktop and narrow layouts, keyboard and focus behaviour, reduced-motion settings and applicable sync and recovery states. Keep decorative motion clear of typing and status feedback. Include visual evidence when available and identify design gaps in the PR.
