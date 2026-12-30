<p align="center">
  <img src="docs/assets/readme/hero-banner.png" alt="TradeLoom · 织贸工作台" width="100%">
</p>
<p align="center">
  <a href="README.md">English</a> &nbsp;·&nbsp; <a href="README_cn.md">简体中文</a> &nbsp;·&nbsp;
  <a href="docs/rc61-desktop.md">Business guide</a> &nbsp;·&nbsp;
  <a href="https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.60/Windows-Quickstart-zh-CN.md">Windows quick start (中文)</a>
</p>
<p align="center">
  <a href="https://github.com/Puipipi/tradeloom/archive/refs/heads/progress/rc61-desktop-x1235-20261231.zip"><img alt="RC61 Business Source ZIP" src="https://img.shields.io/badge/RC61-Business_Source_ZIP-116B65?style=flat-square"></a>
  <a href="https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.60"><img alt="Windows x64 RC60 Download" src="https://img.shields.io/badge/Windows_x64-RC60_Download-194C82?style=flat-square"></a>
</p>

# TradeLoom

TradeLoom is a local-first Windows workbench for manufacturers and export teams. Follow a product from a supplier’s spreadsheet through a customer quote, purchase order, factory handoff and shipment. Keep the source, calculations and decisions together so the next person can see what changed.

> **Versions and scope**  
> This branch updates **167 business files** under `enterprise_portal/` and `workbench/` relative to the public progress baseline. It includes RC61 business logic, pages and tests. The launcher, runtime and packaging files are unchanged.  
> The Windows download and [installation guide](Windows-Quickstart-zh-CN.md) (Chinese) cover **v6.18.0-rc.60**. The examples below use the branch source.

## Start with the question on your desk

| Question | Where to look |
| --- | --- |
| What sold in this market? | Compare annual sales samples by category, colour, material and price band. Keep asking prices separate from sales. |
| Did this buyer reply? | Check company identity, channel, contact direction and opt-out history. Review a draft before using it. |
| Can we meet a target price? | Check unit conversions, waste, packing, labour and freight. Test the maximum purchase price against the forward quote. |
| Which version did the factory approve? | Review the production sheet, bill of materials, sample corrections, supplier evidence and signed returns. |
| What could delay a shipment? | Check accepted stock by style, downtime, daily capacity and the next operation’s backlog before moving staff. |

### One order, two checks

**Quote by length.** A synthetic supplier quotes by kilogram. At a measured 29.5 yards/kg, a 38 mm ribbon yields 295 yards from 10 kg. At 14.75 yards/kg, the same weight of 76 mm ribbon yields 147.5 yards. The width, dated measurement and confirmation belong with the quote. [See the conversion tests](enterprise_portal/tests/test_supplier_conversion.py).

**Ship together.** Four styles are ready. The fifth has only 75 accepted units against a requirement of 100. The owner sees the 25-unit gap even if the other styles are ready to start. A held lot counts only after it passes inspection. [See the readiness tests](enterprise_portal/tests/test_ready_alert.py).

## Product gallery

These earlier screenshots illustrate the workflows. RC61 layouts and available actions can vary by edition and role.

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/assets/readme/showcase-overview.png"><img src="docs/assets/readme/showcase-overview.png" alt="Overview · Review tasks and follow-ups" width="100%"></a><br>
      <sub><strong>Overview · Review tasks and follow-ups</strong></sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/assets/readme/showcase-cost-quote.png"><img src="docs/assets/readme/showcase-cost-quote.png" alt="Costing · Compare suppliers and quantities" width="100%"></a><br>
      <sub><strong>Costing · Compare suppliers and quantities</strong></sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/assets/readme/showcase-shipping-release.png"><img src="docs/assets/readme/showcase-shipping-release.png" alt="Shipping · Check packing and payments" width="100%"></a><br>
      <sub><strong>Shipping · Check packing and payments</strong></sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/assets/readme/showcase-permissions.png"><img src="docs/assets/readme/showcase-permissions.png" alt="Permissions · Review role access" width="100%"></a><br>
      <sub><strong>Permissions · Review role access</strong></sub>
    </td>
  </tr>
</table>

## Explore the source

[Follow a synthetic order](docs/rc61-desktop.md) through a quote, capacity planning and a staffing trial. The guide includes six Node.js and jsdom checks for stale responses, access changes and draft preservation. They run without a database.

<details>
<summary><strong>Developer and operations references</strong></summary>

[Architecture](docs/architecture.md) · [Business application](enterprise_portal/) · [Workbench](workbench/) · [Regression tests](enterprise_portal/tests/)

- [Source quick start](docs/quick-start.md)
- [Enterprise service](docs/enterprise-service.md)

</details>

## Reporting an issue

Include the edition, version, role and smallest reproducible example. Replace customer details, private files and credentials with synthetic values. This snapshot has no repository-level license file. Check third-party terms separately.
