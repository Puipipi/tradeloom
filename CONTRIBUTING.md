# 参与织贸开发 · Contributing

从 [源码导航](docs/README.md) 和 [应用入口](apps/README.md) 确定改动范围。请从最新的 `main` 新建开发分支，提交只包含本次改动的文件。发布版问题请注明版本、部署方式、操作步骤、预期结果和实际结果。

Start from `main` and keep each change focused. For a bug report, include the version, deployment type, steps, expected result and observed result. Use synthetic examples. Keep company data, local profiles, access credentials, signing keys and generated packages out of the repository.

## 本地核对 · Local checks

在仓库根目录使用 Node.js 24、Python 3.11 或更高版本。Windows 桌面测试还需要 Windows PowerShell。请在隔离数据目录中运行与改动相关的测试，列出已运行的命令、结果和未覆盖的环境。

Run the relevant checks from the repository root with Node.js 24 and Python 3.11 or later. Windows desktop tests also use Windows PowerShell. Use an isolated test profile and report what you ran and what remains untested.

```powershell
node scripts/check-dsh-base-boundary.mjs
python -IBS scripts/desktop_business_assets.py
node --test apps/tradeloom-enterprise-server/tests/upgrade-marker.test.cjs
python -IB apps/tradeloom-android/tests/test_build.py
```

提交前用 `git diff --cached` 核对待提交内容。保留上游版权说明。新增第三方组件时在[第三方说明](docs/third-party.md)记录来源、版本与许可。请只提交有权按项目许可提供的原创或获授权内容。

Review `git diff --cached` before committing. Preserve upstream notices and document new dependencies. Submit only work you are entitled to contribute under the [project license](LICENSE).
