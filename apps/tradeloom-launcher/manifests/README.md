# 启动器历史构建清单

这些文件记录了早期便携包的输入、目标路径和文件摘要。织贸的安装包版本请查看[正式发布页](https://github.com/Puipipi/tradeloom/releases/latest)，安装程序的构建步骤见 [Windows 打包说明](../../../packaging/windows/README.md)。

| 清单 | 读取方与用途 |
| --- | --- |
| [R75](release-source-manifest-r75.json) | [R75 构建脚本](../scripts/build-release-r75.mjs)和 [R76 清单生成脚本](../scripts/prepare-release-manifest-r76.mjs)使用的初始映射 |
| [R76](release-source-manifest-r76.json) | [R76 构建脚本](../scripts/build-release-r76.mjs)读取的路径和摘要。N01 重放需要它锁定的历史提交中原有的根目录映射 |
| [O08](candidate-source-manifest-o08.json) | [候选包组装](../scripts/build-candidate-overlay.mjs)和 [ZIP 写入工具](../scripts/write-candidate-program-zip.py)共同校验的固定输入 |

## 复核历史清单

在包含完整 Git 历史的仓库根目录运行 `node --test apps/tradeloom-launcher/tests/candidate-overlay.test.mjs`。O08 组装时有一批尚未提交的工作流文件。测试从[清单和文件均已提交的版本](https://github.com/Puipipi/tradeloom/commit/b6122f28565f84a959876a4e902262f624f2cb6e)读取它们，按原 Windows 工作树的字节数与 SHA-256 校验。请保留历史摘要，避免用现行源码重新生成。

旧包的完整组装还需要当年的外部运行环境和便携包。检查当前业务文件请运行 `python -IBS scripts/desktop_business_assets.py`，其余步骤见[项目文档](../../../docs/README.md)。
