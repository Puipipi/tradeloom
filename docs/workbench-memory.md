# 工作台记忆

个人端登录企业后，进入可用业务场景，从工作台的「工具」打开「工作台记忆」。场景私有交接、归档和项目只属于当前场景。共享通知、任务和索引在同一账号的场景间共用。全局规则由已验证的原生账号面板读取。记忆保存在这台电脑的企业账号配置目录，重新打开同一账号时沿用原数据。

保存交接后，从该场景的原生角色席位发出会话的第一条消息。新建或替换后的已验证角色会话，在 DSH 实际开始第一个回合后读取本场景当前交接。重新打开已有对话会保留原历史，后续回合不会重新读取交接。DSH 可以按自身提示投影行为在该会话内保存首轮系统消息。归档、项目条目、共享内容和全局规则不会通过场景交接入口传入角色会话。权限变化、绑定变化或读取超时会跳过场景交接，继续原始提示流程。

场景记忆分层与当前交接版式参考淋雨家工作台的 MIT 实现。[固定版本源码](https://github.com/mashanglinyu/luanyujia-workbench/blob/873b53f11a7cf73f9e08efe472025ccf589a4c7d/12-%E6%BA%90%E7%A0%81%E7%85%A7%E6%90%AC/%E5%B7%A5%E5%85%B7/%E5%9C%BA%E6%99%AF%E8%AE%B0%E5%BF%86.mjs)

在仓库根目录运行以下命令验证账号规则、首轮交接和角色绑定。

```powershell
node --test apps/tradeloom-launcher/tests/enterprise-dsh-account-memory-prompt.test.mjs apps/tradeloom-launcher/tests/enterprise-dsh-scene-handoff-prompt.test.mjs apps/tradeloom-launcher/tests/enterprise-dsh-native-host.test.mjs apps/tradeloom-enterprise-client/tests/assistant-provider.test.cjs
```
