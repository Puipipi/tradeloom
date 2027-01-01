# Windows v1.0.0 打包与复核

[下载成品](https://github.com/Puipipi/tradeloom/releases/tag/v1.0.0) · [用户指南](../../docs/quickstart-v1.md) · [项目目录](../../docs/README.md)

v1.0.0 的三个安装程序使用 NSIS 3 Unicode 和已核验的 x64 便携包。每个安装程序内嵌对应角色的完整 ZIP。安装时使用系统自带的 tar.exe，生成当前用户的开始菜单、桌面快捷方式和卸载登记。卸载清单从 ZIP 条目生成，只移除程序文件并尝试清理空目录。请先停止服务并备份数据。

## 从发布的便携包生成安装程序

准备 64 位 Windows、Python 3.14、NSIS 3 Unicode 及简体中文语言文件。用官方发布页的 SHA256SUMS.txt 检查下载的便携包。在仓库根目录运行以下命令，把实际路径传给打包脚本。

```powershell
$folder = Read-Host '便携包所在目录'
$compiler = Read-Host 'NSIS Bin 目录中 makensis.exe 的完整路径'
foreach ($edition in 'LocalOwner','Server','Personal') {
    python -IBS -X utf8 packaging/windows/build-setup.py $edition $folder $compiler
    if ($LASTEXITCODE) { throw "安装程序构建失败 $edition" }
}
```

使用的 NSIS 3.0.5.0 编译环境中，简体中文语言文件需要 UTF-8 BOM。脚本校验输入 ZIP 的完整摘要后才编译。修改版本或组件时，先核对变更并重新验收，再更新输入摘要。上一个打包流程使用的 TradeLoom.iss 仅供维护旧版。

## 构建范围

[prepare-portables.py](prepare-portables.py) 记录了如何从保留的已验收桌面包派生本版。它逐包核验输入、检查路径、替换织贸版本及署名、逐文件比较输出。DSH 和第三方运行时内容保持原样。早期输入没有作为本版额外附件发布。重新生成安装程序时直接使用本版 ZIP 即可。仅靠源码快照不能从零生成完整第三方运行环境。

## 验收要点

用空目录安装，检查 Windows 发布者字段、安装位置、开始菜单与桌面入口，逐个比对已安装文件和 ZIP。运行员工端，核验企业服务器和合并版的初次启动、停止、原目录重启。卸载前先退出应用，确认自建文件和独立的数据目录得以保留。Windows 发布者字段为 Puipipi，当前安装包尚未签署受 Windows 信任的 Authenticode 证书。
