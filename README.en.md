<p align="center"><img src="docs/assets/readme/hero-banner.png" alt="织贸工作台 · TradeLoom" width="100%"></p>

<p align="center"><a href="https://github.com/Puipipi/tradeloom/releases/tag/v1.0.0"><strong>v1.0.0</strong></a> &nbsp; · &nbsp; <a href="LICENSE">GPL-3.0-only</a> &nbsp; · &nbsp; <a href="https://github.com/Puipipi">Puipipi</a> &nbsp; · &nbsp; <a href="README.md">简体中文</a> &nbsp; · &nbsp; <a href="README.en.md">English</a></p>

# TradeLoom

TradeLoom is a local-first order workspace for manufacturers and export teams. Sales staff prepare quotes, buyers track deliveries, factory staff report work on Android, and managers review shipments and payments against the same order. Run it on one PC or connect a team to a self-hosted Windows server.

[Downloads](#download-v100) · [Source map](#source-map) · [Contributing](CONTRIBUTING.md) · [License](LICENSE)

## Download v1.0.0

| Use case | Download | What you need |
| --- | --- | --- |
| One PC | [Windows all-in-one](https://github.com/Puipipi/tradeloom/releases/download/v1.0.0/TradeLoom-LocalOwner-Windows-x64-v1.0.0-Setup.exe) | The app initializes its own local database |
| Host a team | [Windows server](https://github.com/Puipipi/tradeloom/releases/download/v1.0.0/TradeLoom-Server-Windows-x64-v1.0.0-Setup.exe) | A service PC, SMTP and an enterprise access address |
| Join a team | [Windows employee client](https://github.com/Puipipi/tradeloom/releases/download/v1.0.0/TradeLoom-Personal-Windows-x64-v1.0.0-Setup.exe) | The full company link from your administrator |
| View orders and report work | [Android APK](https://github.com/Puipipi/tradeloom/releases/download/v1.0.0/TradeLoom-Android-v1.0.0.apk) | Your company HTTPS address and sign-in account |

Use 64-bit Windows 10 (1803+) or 11. The all-in-one and server editions require Windows PowerShell and VBScript. Android requires Android 8.0+ and WebView. Back up data before upgrading. Windows installers are currently unsigned. Compare hashes with the [checksums on the release page](https://github.com/Puipipi/tradeloom/releases/tag/v1.0.0), which also provides portable ZIPs. The Android release uses a different certificate from the test build. Save work and verify account access before uninstalling a test build.

<details>
<summary>Earlier interface examples</summary>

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

</details>

## Source map

| Task | Start here |
| --- | --- |
| Windows and Android applications | [Employee client](apps/tradeloom-enterprise-client/) · [Server and all-in-one](apps/tradeloom-enterprise-server/) · [Android](apps/tradeloom-android/) |
| Orders, quotes and production | [Enterprise portal](enterprise_portal/) · [Business tests](enterprise_portal/tests/) |
| Workflows, memory and ERP | [Workbench](workbench/) · [ERPNext adapter](workbench/erpnext/) · [Business plugin](packages/tradeloom-shell/) |
| Build and verify | [Windows packaging](packaging/windows/README.md) · [Android build](apps/tradeloom-android/README.md) · [Development checks](CONTRIBUTING.md) · [Historical sources](docs/archive/README.md) |

For a published build, use its tagged source and checksums. The [v1.0.0 snapshot](https://github.com/Puipipi/tradeloom/tree/v1.0.0) preserves the release layout. Windows installers are built from verified portable packages that include the runtime.

## License

Original TradeLoom code is licensed under [GNU GPL version 3 only](LICENSE) (`GPL-3.0-only`). Commercial use and paid services are permitted. Distribution of covered modified versions must comply with GPLv3, including its corresponding source requirements. See [third-party notices and scope](docs/third-party.md).
