# Owner sitemap suggestion dispatch

This split-server slice turns a saved, owner-private sitemap change event into a durable manual review task only after the owner accepts it in the normal **服务端助手** pane.

## Covered

- The source is the existing `EnterpriseOwnerSitemapChangeEvent`, produced after an owner-selected sitemap monitor detects a change from its saved baseline. The immutable event revision and its counts remain the source of truth.
- The pane offers a specific owner-only CSRF `POST` to accept a non-empty change suggestion. Acceptance transactionally records the existing immutable `reviewed` disposition and creates at most one `OwnerSitemapReviewTask` for that exact event.
- The receiving queue belongs to that same owner account. Tasks retain pending/completed state and an optional bounded completion note. The first completion wins; stale replays do not overwrite it. The pane shows the oldest pending tasks first and bounded recent completed readback with counts.
- Existing `reviewed` and `dismissed` review POSTs retain their prior behavior. An earlier review disposition blocks task acceptance; replay of an already accepted task succeeds even though acceptance itself recorded `reviewed`.
- Stored sitemap evidence contains hashed page identifiers and aggregate added/removed/modified counts, not changed URLs. The task therefore asks the owner to check pages manually and never claims to identify a specific product or link.

## Still open from the historical assistant donor

- Generalized rule evaluation over arbitrary assistant events and generated subtask proposals is not connected to the split owner workflow.
- Delivery to a native DSH agent session with a verified current scene/role/session binding is not implemented by this pane. The owner web form never accepts or invents an agent, role, or session identifier.
- Native recipient inbox claiming, execution, and receipt are not part of this manual queue. Acceptance creates a visible owner task only; it never sends email, changes a product, edits a public page, or starts an agent automatically.
- A verified changed-URL list and reliable mapping from sitemap entries to product records remain unavailable, so a specific item-level task cannot be created from this event source.
