<p align="center"><img src="docs/assets/readme/hero-banner.png" alt="织贸工作台 · TradeLoom" width="100%"></p>

<p align="center"><strong>v1.0.0</strong> &nbsp; · &nbsp; <a href="https://github.com/Puipipi">Puipipi</a> &nbsp; · &nbsp; <a href="README.md">简体中文</a> &nbsp; · &nbsp; <a href="README.en.md">English</a></p>

# TradeLoom

Track a customer order from supplier quotes and pricing through purchasing, production, shipping and payment. Run the workbench on one PC or host it on your own Windows server for a team.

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

## Development

[Repository map](docs/README.md) · [Windows packaging](packaging/windows/README.md) · [Android project](apps/tradeloom-android/README.md) · [Third-party notices](docs/third-party.md)

The repository contains application code and packaging scripts. The release includes the runtime. There is currently no repository-wide open-source license. Keep private company records and credentials out of issues and patches.
