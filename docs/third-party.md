# 许可证与第三方组件

织贸工作台由 [Puipipi](https://github.com/Puipipi) 维护。项目有权授权的自有代码采用 [GNU 通用公共许可证第 3 版](../LICENSE)（`GPL-3.0-only`）。各贡献者保留其版权。已有独立授权的文件、上游项目、第三方素材及依赖遵循各自的条款。

Original TradeLoom code that the project is entitled to license is available under [GNU GPL version 3 only](../LICENSE). Contributors retain their copyright. Separate notices and upstream terms continue to apply to third-party code, assets and dependencies.

## 分发与源码

允许商业使用、修改和收费分发。分发受 GPLv3 约束的程序时，请保留许可与版权说明，按要求标识修改，并根据第 4 至 6 条向接收方提供相应版本的源码和所需构建、安装脚本。完整条款以 [LICENSE](../LICENSE) 为准。

[发行页](https://github.com/Puipipi/tradeloom/releases)提供各版本安装包和校验文件。[v1.0.0 源码快照](https://github.com/Puipipi/tradeloom/tree/v1.0.0)保留了当时的目录结构。该版本先于本次许可声明发布。[Windows 构建说明](../packaging/windows/README.md)列出了打包所需的便携包和外部输入。重新分发前请按实际版本核对源码、外部输入及授权范围。

## 主要组件

| 组件 | 在织贸中的用途 | 许可与出处 |
| --- | --- | --- |
| DeepSeek Harness | 桌面运行时和集成接口 | [上游 MIT](https://github.com/deepseek-ai/deepseek-harness/blob/1f81c047fc48fa190a683e469daa699857e9afe8/LICENSE) · [基座清单](../dsh-base.manifest.json) |
| ERPNext | 通过[适配器](../workbench/erpnext/)连接独立部署的站点 | [上游 GPLv3](https://github.com/frappe/erpnext/blob/develop/license.txt) |
| Electron 与 Chromium | 桌面宿主 | [Electron MIT](https://github.com/electron/electron/blob/main/LICENSE)，另见运行环境内的 Chromium 许可 |
| Django 与 PostgreSQL | 业务服务与数据库 | [Django](https://github.com/django/django/blob/main/LICENSE) · [PostgreSQL](https://www.postgresql.org/about/licence/) |
| Dockview React 与 QR Code Generator | 面板布局和二维码 | [Dockview MIT](../packages/tradeloom-shell/vendor/LICENSE.dockview-react) · [二维码 MIT](../packages/tradeloom-shell/vendor/LICENSE.qrcode-generator) |
| 工作流文件界面与 PDF.js | 历史桌面集成中的文件预览 | [界面 MIT 声明](../apps/tradeloom-launcher/stage5-source06/asar/renderer/source-shell/replica-ui/WORKFLOW_FILES_UI_LICENSE.txt) · [PDF.js 及附属许可](../apps/tradeloom-launcher/stage5-source06/asar/renderer/source-shell/replica-ui/vendor/pdfjs-dist/) |
| Tesseract 与中文识别数据 | 可选的本地票据文字识别 | [版本、来源及许可](../enterprise_portal/static/enterprise_portal/receipt-ocr/v1/NOTICE.txt) |

完整信息还包括各文件附带的版权声明和实际运行环境内的许可文件。外部服务的使用须遵守相应服务条款。
