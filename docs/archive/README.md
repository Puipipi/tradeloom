# 历史版本索引

[安装当前版本](../quickstart-v1.md) · [当前源码导航](../README.md) · [查看整理前的完整目录](https://github.com/Puipipi/tradeloom/tree/edc3a02014a9ccac80d8b38f7980e5118a839008)

当前企业服务使用 [enterprise_portal](../../enterprise_portal/) 和 [workbench](../../workbench/)，业务插件使用 [packages/tradeloom-shell](../../packages/tradeloom-shell/)。旧桌面版曾把另外一套后端、界面和部署信息直接放在仓库根目录。下表指向清理前的 Git 快照，便于查找原实现。

| 要查找的内容 | 历史快照 |
| --- | --- |
| 独立桌面版后端，含 SKU 成本台账、迁移和交易模块 | [backend](https://github.com/Puipipi/tradeloom/tree/v1.0.0/backend) · [SKU 集成说明](https://github.com/Puipipi/tradeloom/blob/v1.0.0/docs/archive/SKU集成说明.md) |
| 独立桌面版业务界面 | [business-shell](https://github.com/Puipipi/tradeloom/tree/v1.0.0/business-shell) |
| 旧版程序目录的清单生成及校验 | [tools](https://github.com/Puipipi/tradeloom/tree/v1.0.0/tools) · [deployment.json](https://github.com/Puipipi/tradeloom/blob/v1.0.0/deployment.json) |
| 旧安装说明和本地部署笔记 | [部署资料](https://github.com/Puipipi/tradeloom/tree/v1.0.0/docs/archive) · [早期本地部署](https://github.com/Puipipi/tradeloom/blob/v1.0.0/docs/phase7-local-rollout.md) |
| 便携包构建与复核记录 | [R75、R76 和 O08](https://github.com/Puipipi/tradeloom/tree/v1.0.0/docs/releases) |
| 场景、助手和工作流迭代记录 | [独立助手](https://github.com/Puipipi/tradeloom/blob/v1.0.0/docs/stage6-detached-assistant-regressions.md) · [助手标签](https://github.com/Puipipi/tradeloom/blob/v1.0.0/docs/stage6-item-5-assistant-tabs.md) · [阶段 7](https://github.com/Puipipi/tradeloom/tree/v1.0.0/docs/stage7) · [阶段 8](https://github.com/Puipipi/tradeloom/tree/v1.0.0/docs/stage8) |

这些链接保留了当时的源码与文档。早期记录中提到的便携包和本机构建输入可能已下线。旧后端有独立的迁移历史，请勿将其中的迁移直接应用到现有企业数据库。

需要离线查阅时，在完整克隆的仓库根目录执行 `git show v1.0.0:backend/workbench/models.py` 即可读取旧文件，不会切换当前分支。
