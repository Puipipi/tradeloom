<p align="center">
  <img src="docs/assets/readme/hero-banner.png" alt="TradeLoom · 织贸工作台" width="100%" />
</p>

<p align="center">
  <strong>English</strong> &nbsp;·&nbsp; <a href="README_cn.md">简体中文</a>
</p>

<p align="center">
  <a href="https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.61"><img src="https://img.shields.io/badge/Release-v6.18.0--rc.61-08CAAE?style=flat-square" alt="Release v6.18.0-rc.61" /></a>
  <img src="https://img.shields.io/badge/Platform-Windows%20x64-0C2542?style=flat-square" alt="Platform Windows x64" />
  <img src="https://img.shields.io/badge/Stack-Electron%20%7C%20Django%20%7C%20PostgreSQL%2017-0369A1?style=flat-square" alt="Tech Stack" />
  <img src="https://img.shields.io/badge/Privacy-Local--First%20%26%20DPAPI-0F766E?style=flat-square" alt="Local-First Privacy" />
</p>

---

## What is TradeLoom?

**TradeLoom（织贸工作台）** is a local-first desktop and enterprise workbench designed for **integrated manufacturing and export businesses**.

Small and midsize factories and trading teams run their daily operations across scattered spreadsheets, chat messages, and folders—from supplier price sheets and labor-time calculations to purchase orders, production instructions, packing lists, and payment records. TradeLoom unifies this entire operational chain into one structured, auditable workspace while keeping sensitive pricing, labor rates, and customer data under your own control.

- **Local-First Ownership** — Your business database (PostgreSQL 17), uploaded Excel originals, and model credentials stay on your own machine or private server.
- **Deterministic Rules + AI Assistance** — AI helpers organize unstructured materials, summarize follow-ups, and draft workflows, while critical pricing math, MOQ thresholds, inventory limits, and bill-of-lading release gates run on deterministic code.
- **Scales from Solo Owner to Multi-Factory Teams** — Start immediately on a single Windows PC with **LocalOwner**, or deploy **Server + Personal** for role-based multi-factory collaboration.

---

## Choose Your Edition

For a single Windows x64 PC, download LocalOwner. For a team, set up Server on one PC and connect employees through Personal or Android. Back up existing data before upgrading.

**[LocalOwner ZIP](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/TradeLoom-LocalOwner-Windows-x64-v6.18.0-rc.61.zip)** · [Server ZIP](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/TradeLoom-Server-Windows-x64-v6.18.0-rc.61.zip) · [Personal ZIP](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/TradeLoom-Personal-Windows-x64-v6.18.0-rc.61.zip) · [Android test APK](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/TradeLoom-enterprise-test-124006.apk)

[RC.61 release](https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.61) · [Setup and upgrades (中文)](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/Quickstart-zh-CN.md) · [SHA-256 checksums](https://github.com/Puipipi/tradeloom/releases/download/v6.18.0-rc.61/SHA256SUMS.txt) · [New UI preview](https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.61-ui.1)

| Edition | Best For | Highlights |
| :--- | :--- | :--- |
| **LocalOwner（老板合并版）** | Solo owners & small factories running on one PC | Bundles the owner workbench, web service, and PostgreSQL 17 together on isolated local ports (`27418` / `56428`). Zero-login daily workflow; no SMTP or cloud setup required. |
| **Server（企业服务端）** | Teams sharing one central workspace | Runs the enterprise web service, PostgreSQL 17, and Server Workbench for account management, user groups, 34 granular permissions, backup/restore, and loopback or HTTPS deployment. |
| **Personal（员工个人端）** | Sales, sourcing, QA, warehouse & finance staff | Connects directly to an existing TradeLoom Server with factory-scoped visibility, role-bound assistants, and instant revocation enforcement. |

---

## Product Showcase

<table>
  <tr>
    <td width="50%">
      <img src="docs/assets/readme/showcase-overview.png" alt="Business Overview & Follow-up Hub" />
      <br />
      <sub><strong>Business Overview &amp; Follow-up Hub</strong> — Unified entry for suppliers, sourcing inquiries, customer pipelines, costing, production, shipping, and date-driven follow-up alerts.</sub>
    </td>
    <td width="50%">
      <img src="docs/assets/readme/showcase-cost-quote.png" alt="14-Stage Order Workbench & Supplier Comparison" />
      <br />
      <sub><strong>14-Stage Order Workbench &amp; Costing</strong> — Side-by-side supplier comparison, MOQ checks, labor/material costing, and seamless progression from inquiry to delivery.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/assets/readme/showcase-shipping-release.png" alt="Shipping, Packing & B/L Release Control" />
      <br />
      <sub><strong>Shipping, Reconciliation &amp; B/L Release</strong> — Consolidates carton counts, CBM, net/gross weights, payment receipts, and auditable bill-of-lading release confirmation.</sub>
    </td>
    <td width="50%">
      <img src="docs/assets/readme/showcase-permissions.png" alt="34-Permission Multi-Factory RBAC Matrix" />
      <br />
      <sub><strong>34-Permission Multi-Factory RBAC</strong> — Fine-grained read/write access by factory and role, keeping cross-factory production records and sensitive pricing strictly isolated.</sub>
    </td>
  </tr>
</table>

---

## Key Capabilities

### 1. Customer Insights & Active Prospect Discovery
- **Directory-Driven Lead Discovery**: Discover regional agents, wholesalers, and specialty retailers across target markets (US, UK, Canada) via public HTML links, with built-in request budgets, deduplication, and local webpage caching.
- **Company Verification & Similar-Product Search**: Enter any public domain to inspect its product focus, sales channel (wholesale / retail / agent / manufacturer), and contact pages, or use a reference company to locate comparable buyers.
- **Follow-up Cadence & Local Ranking**: Track contact history and next-follow-up dates directly on the overview dashboard. Works completely offline/keyless with deterministic rules, or pairs optionally with a local **Ollama** GGUF model (`127.0.0.1:11434`).

### 2. Non-Standard Excel Intake & Source Traceability
- **Original File Archiving**: Upload real-world spreadsheets—quotation sheets, labor-time analyses, purchase contracts, and production orders—archived by SHA-256 hash alongside structured business records.
- **Side-by-Side Grid Preview & Semantic Mapping**: Inspect raw worksheet cells directly next to business forms, verify headers/fields, and link source evidence to products and orders without losing original formulas or remarks.

### 3. Product SKU Ledger, Market Trials & Multi-Market Costing
- **Multi-Market Margin Simulation**: Maintain SKU catalogs with CSV import/export, live foreign-exchange refresh (USD, EUR, GBP, JPY, AUD, HKD, CNY via Frankfurter), and per-market tariff rates.
- **Deterministic MOQ & Quotation Engine**: Compare competing supplier quotes, MOQ thresholds, and small-order surcharges using high-precision `Decimal` arithmetic. Automatically holds quotations when below-MOQ surcharges remain unconfirmed, preventing accidental under-quoting.

### 4. End-to-End Order, Workshop & Warehouse Execution
- **14 Connected Order Stages**: Move seamlessly through customer follow-up, style/packaging specs, supplier selection, labor estimation, cost calculation, quotation drafts, contract & deposit, procurement, instruction verification, receiving & material issue, scheduling, daily logs, task assignment, and document reconciliation.
- **Inventory & Multi-Factory Guardrails**: Prevents material over-issuance (e.g., blocking an issue of 11 when stock is 10) and enforces strict visibility boundaries across registrar, same-factory QA, cross-factory staff, and owner roles—with immediate HTTP `403` enforcement when permissions are revoked.

### 5. Shipping, Payment Reconciliation & B/L Release
- **Packing & Volume Rollups**: Track carton ranges, total cartons, CBM, net weight, and gross weight per order.
- **Payment-Gated Release**: Reconcile receivables against actual payment vouchers so pending balances drop to zero before logging original B/L dispatch or Telex Release—preserving a full audit trail by order number.

### 6. Multi-Panel Desktop Workspace & Optional Integrations
- **Dockable Electron Shell**: Arrange business panes, local authorized folders, native file previews, and role-scoped AI assistants side by side in dark or light themes.
- **Optional External Bridges**: Connect your own **DeepSeek API Key** (encrypted locally via Windows DPAPI), **Ollama** local models, **ERPNext** inventory/procurement endpoints, or **SMTP** mail servers only when you need them.

---

## System Architecture

<p align="center">
  <img src="docs/assets/readme/architecture-overview.png" alt="TradeLoom Software Architecture Overview" width="100%" />
</p>

| Layer | Technology & Design |
| :--- | :--- |
| **Desktop Shell** | Electron multi-panel dockable workbench with system-tray lifecycle, isolated webview partitions, and native file/folder authorization |
| **Business Application** | Django + Waitress enterprise web portal (`enterprise_portal` & `workbench` apps; internal web display name **TradeWeave**) |
| **Database & Storage** | Embedded or dedicated **PostgreSQL 17** with cold-update/backup recovery + SHA-256 original source archive |
| **AI & Local Models** | Role-scoped assistant host with workspace memory handoff, DeepSeek API (DPAPI encrypted), and optional local Ollama (`127.0.0.1:11434`) |
| **Security & Isolation** | 34-permission multi-factory RBAC, loopback-only default binding, origin-scoped grants, and isolated QA data directories |

---

## Quick Start

### Option A · Windows x64 ZIP

1. Download a Windows ZIP from the [RC.61 release](https://github.com/Puipipi/tradeloom/releases/tag/v6.18.0-rc.61) and extract it to a writable folder. The automatic source archives omit the runtime.
2. Open the app for your role.
   - LocalOwner users open `Start-LocalOwner.vbs`. The first run initializes the local database and opens the workbench.
   - Administrators open `Start-ServerGui.vbs` to configure the company server.
   - Employees open `TradeLoom 企业服务器客户端.exe`, verify the company connection and sign in.
3. For mobile reporting, use Android test APK 124006 with your company’s HTTPS service. We verified it on an Android 11 emulator.
4. *(Optional)* Open **Workbench Tools → DeepSeek API Key** to save your own encrypted model key locally, or configure SMTP / ERPNext inside **Server Management**.

<details>
<summary><strong>Isolated Sandbox Launch (for testing without touching production data)</strong></summary>

In PowerShell from your extracted `LocalOwner` directory:

```powershell
$env:LOCALAPPDATA = Join-Path $env:TEMP ('TradeLoom-Sandbox-' + [guid]::NewGuid().ToString('N'))
.\Start-LocalOwner.vbs

# When finished, stop the sandboxed server from the same PowerShell session:
.\Stop-LocalOwnerServer.ps1
```

</details>

### Option B: Run Enterprise Server from Source

Repository root entry points manage the local enterprise server lifecycle:

```powershell
.\Install-EnterpriseServer.ps1
.\Start-EnterpriseServer.ps1
# Access locally at http://127.0.0.1:27417/enterprise/
.\Stop-EnterpriseServer.ps1
```

To enable optional local LLM ranking for Prospect Discovery with Ollama:

```powershell
$env:TRADELOOM_PROSPECT_LOCAL_MODEL = "qwen2.5:7b"
```

---

## Documentation

| Guide | Description |
| :--- | :--- |
| [Windows LocalOwner Guide](README-Windows-LocalOwner.txt) | Installation, local ports, system tray behavior, upgrades, and isolated testing |
| [Windows Enterprise Server Guide](docs/enterprise-service.md) | Server installation, accounts/groups, loopback and HTTPS deployment |
| [Windows Desktop Deployment](docs/windows-desktop-deployment.md) | Package checksums, directory layout, data locations, and upgrade boundaries |
| [Source Quick Start](docs/quick-start.md) | Local development environment setup and workflow entry points |
| [Runtime & Upgrade Harness](docs/upgrade-harness.md) | Runtime preparation, cold updates, and backup/restore verification |
| [System Architecture](docs/architecture.md) | Detailed technical design and component boundaries |
| [Agent & Workbench Contracts](docs/agent-development.md) | Role-scoped assistant integration and developer contracts |

---

## Contributing & License

Issues and focused pull requests are welcome. When opening an issue or PR, please include your edition/version, reproduction steps, and verification results—and always use anonymized demonstration data rather than real customer information or credentials.

No repository-level open-source license file is currently provided; please do not assume MIT licensing. Third-party dependencies remain governed by their respective licenses.
