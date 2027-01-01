# Android 企业入口的实现与接口

本目录是 124006 普通版的 Java 源码，包名为 `com.tradeloom.enterprise`。124006 更新了版本标识和原生离页检查，沿用 124005 的资源、表单提醒脚本、网络限制和业务测试。构建、源码导出和本地签名配置已独立整理。所有服务器路径相对于仓库根目录。仅取出本目录也可以独立构建。

## 连接与身份

- [Portal.java](src/com/tradeloom/enterprise/Portal.java) 规范化域名、端口和 HTTPS 来源。[Identity.java](src/com/tradeloom/enterprise/Identity.java) 核对 `GET /api/connection-info/` 的 HTTP 状态和 JSON 内容。期望 HTTP 200，产品为 `tradeloom-enterprise`，协议为数字 1，并带有企业标识和名称。对照 `config/enterprise_urls.py`、`enterprise_portal/connection_contract.py` 和 `enterprise_portal/company_identity.py`。
- [MainActivity.java](src/com/tradeloom/enterprise/MainActivity.java) 显示服务器地址与企业名称。首次连接或企业改变需人工确认。取消或切换地址会使排队中的旧核对任务失效。已发送的请求仍受原来的超时限制，过期响应不能切换企业。身份接口匹配只证明协议兼容，使用者还应核对企业和地址。
- 登录入口为 `/accounts/login/?next=%2Fenterprise%2F`。由服务器网页处理账号、验证码和登录状态。对照 `enterprise_portal/email_login.py` 和 `enterprise_portal/templates/enterprise_portal/login.html`。

## 工作与草稿

- 员工进入 `/enterprise/workbench/panes/trade-tasks/`，负责人进入 `/enterprise/workbench/panes/trade-operations/?workspace=erp`。订单范围和生产日报链接由服务器提供。参见 `enterprise_portal/trade_views.py`、`enterprise_portal/erp_workspace.py`、`enterprise_portal/trade_forms.py` 及 `enterprise_portal/templates/enterprise_portal/trade.html`。
- [EnterpriseView.java](src/com/tradeloom/enterprise/EnterpriseView.java) 使用系统 WebView，限制来源、明文及混合内容，关闭文件和内容访问，取消证书错误。[guard.js](res/raw/guard.js) 在网页加载后观察编辑状态，提醒可能丢失的草稿。页面重载、进程退出或脚本未运行时无法保证保留输入。WebView 回调不能覆盖所有跳转和提交，服务器仍需管理可信内容、权限与重定向。
- [PolicyTest.java](tests/PolicyTest.java) 和 [guard.test.js](tests/guard.test.js) 使用合成地址与表单，测试过程不连接企业。

[离页回归](tests/test_leave.py)在本机模拟脚本安装和回调顺序。每次加载会清除上一页检查状态。安装确认前的点按不会排队，超时、异常、检查前的疑似输入均需要本人确认。只有当前页面明确返回干净状态才会直接跳转。检查时不读取表单值。设备事件和公网可用性仍须另行验证。

## 外部应用

清单只查询 [DSH Go](https://github.com/ccch1mneyyy/dsh-go) 的 `io.github.ccch1mneyyy.dsh_app` 和 [DSH Orb](https://github.com/mini-yifan/dsh-orb-android) 的 `top.dshorb.app`。用显式启动入口打开已安装的正式包，不传链接、表单、账号或权限。该动作不校验对方签名，也不共享 AI 会话。请从可信渠道自行安装。这份源码未包含两款应用的代码或可执行文件。
