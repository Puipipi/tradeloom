TradeLoom Stage 6.17 — Windows x64 Electron 桌面版

安装与启动
1. 将完整 ZIP 解压到本机可写目录；不要只解压或复制其中的单个文件。
2. 双击 program\启动工作台.exe 启动 Electron 桌面应用。
3. 首次启动会在解压目录根下初始化 profile-data-f630-s6-20261122-17 数据目录。请保留该目录以保存本机工作台数据；本 ZIP 不含个人 profile 或既有会话数据。

本版本固定使用本机端口：工作台 Host 25371、Django 25372、PostgreSQL 56117。启动前请确保这些端口可用。

ERPNext 与 AI 模型属于外部服务，需要在各自服务端/应用配置中另行提供并配置连接信息；本 ZIP 不包含 ERPNext 服务、模型服务或个人凭据。

源码提交：fcb2c07d710085607d84df29f860401ea1f5693b
构建包含完整 Windows x64 Electron 程序及随附运行依赖。程序文件清单和来源分别记录于根目录的 program-entry-manifest.json 与 source-manifest.json。
