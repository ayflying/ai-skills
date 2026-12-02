# Casdoor 认证逻辑与 Session 稳定性指南

此文档描述了在任何后端系统（无论使用何种语言或框架）中实现稳定 Casdoor 对接的通用逻辑。

## 1. 登录流实现模式 (手动模式)
推荐使用手动构建请求而非全自动 SDK 插件，以确保对流程的完全控制：
- **第一步 (跳转)**: 引导用户访问 `GET <CASDOOR_ENDPOINT>/login/oauth/authorize`，通过可信网关透传的 `X-Forwarded-Proto` / `X-Forwarded-Host`（本地直连回退当前请求协议与 `Host`，禁止使用 `Referer`）自动派生回调 URL（不在代码或环境变量中写死域名），校验 `host[:port]` 合法性后，与随机 `state`、`nonce` 一起绑定服务端会话及短有效期。
- **第二步 (回调)**: 
  1. 交换前强制验证当前会话事务中的 state、一致性、有效期和未使用状态，并原子消费；缺失、失配、重放拒绝，并发登录分事务保存。
  2. 向可信 Token 端点交换令牌，使用同一 redirect_uri；启用 PKCE 时提交对应 code_verifier。
  3. 强制验签与校验 ID Token 的 iss、aud、exp、nonce 等 claims，再核对可信账号接口的主体、组织及启用状态，详见 [跨语言实现](implementation-logic.md)。
  4. 按 (issuer, organization, sub) 查找绑定，证明账号归属并通过租户授权后轮换 Session ID，再建立登录态。

## 2. 核心架构陷阱：Session 存储冲突
**问题场景**: 系统在 OAuth 重定向之前报错，提示无法读取用户信息或 Session 保存失败。
**通用原因**: 某些系统的 Session 存储逻辑默认强制要求会话必须绑定已登录用户。但在 OAuth 跳转前，用户身份尚未建立。
**通用解决方案**: 
必须放宽 Session 存储层的校验。逻辑应调整为：即使 `user` 为空，也允许存储会话（仅保留 OAuth 元数据），直到回调验证成功后再注入用户信息。

## 3. 回调 401 报错排错清单 (通用)
- **参数校验**: 检查 Client Secret 是否被后端配置加载器错误地转义或截断。
- **域名与网关头匹配**: 检查前置网关是否正确覆写透传了 `X-Forwarded-Proto` 和 `X-Forwarded-Host`，确保自动派生出的协议（`http`/`https`）、域名与端口在授权和换 Token 两步一致，并与 Casdoor 后台配置的 `Redirect URLs`（精确地址或通配规则）匹配。
- **网络隔离**: 确保部署环境的后端容器/进程具备访问 Casdoor 服务器域名的外部网络出站权限。
