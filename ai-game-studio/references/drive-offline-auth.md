# Studio P0 的 Mac Drive 客户端

在受信的 Mac 控制器，以持有登录钥匙串的用户运行。传输层在同一 Mac 进程中调用 `drive_oauth.access_token()`，仅在向 Google Drive HTTPS API 发请求时使用返回值。不要把 bearer 交给工作机、日志、命令行参数或缓存。客户端没有打印 token 的命令。Keychain service 为 `studio-p0-production.drive.oauth.v1`，account 为 Desktop client ID，每个 client 对应一个当前授权。再次完成显式授权会替换该 client 的授权。

## 所有者一次性配置

1. 在自己管理并批准用于 Studio P0 的 Google Cloud 项目中，打开「API 和服务 → 库」，启用 **Google Drive API**（drive.googleapis.com）。确认页面项目与后面下载 JSON 的 project_id 相同。
2. 在 Google Auth Platform 的 Branding 填写应用名、支持邮箱和开发者联系邮箱。按账号选择 Audience。仅组织内使用且符合条件时可选 Internal。External 测试时将实际 Drive 账号列入 Test users。在 Data Access 声明单一范围 `https://www.googleapis.com/auth/drive.file`。External + Testing 下，该 Drive 授权的 refresh token 通常在 7 天后失效。长期运行应配置适用的生产发布状态并完成控制台要求；撤权等情况仍需重新同意。
3. 在同一项目的 Clients → Create client 选择 **Desktop app**，命名为 Studio P0 Mac，下载该客户端 JSON。只使用专为本项目批准的文件。在终端把下面的源路径替换为这次下载的文件；本程序只认这个固定配置位置，要求文件属于当前用户且仅本人可读写。

   ```sh
   install -d -m 700 "$HOME/.config/studio-p0"
   install -m 600 "/实际下载位置/专用Desktop客户端.json" "$HOME/.config/studio-p0/drive-desktop.json"
   cd "${STUDIO_PRIVATE_OAUTH_DIR:?set a private owner-managed folder}"
   python3 -B drive_oauth.py authorize
   ```

4. 核对终端显示的项目，输入 AUTHORIZE，再由本人在同一 Mac 的浏览器中打开终端显示的 Google URL。在 Google 页面核对应用、账号、权限并同意。程序不会打开浏览器。三分钟内返回本机随机端口，校验 state，并以 PKCE S256 交换授权码。收到准确范围及 refresh token 且 Drive about 返回正确类型后才写入登录钥匙串。
5. 新进程运行以下两条。status 只查专用条目元数据。verify 实际刷新且只调用 Drive about。两者均禁用钥匙串交互。无人值守运行要求同一用户的登录钥匙串已解锁且有访问权限；若锁定或 ACL 阻止读取，任务报 OSStatus 并退出。用日常执行任务的同一个 Python 路径完成首次授权和验证。invalid_grant 时由所有者再次显式授权。

   ```sh
   python3 -B drive_oauth.py status
   python3 -B drive_oauth.py verify </dev/null
   ```

drive.file 支持访问此应用创建的文件，或用户通过受支持的文件选择流程明确交给此应用的文件。历史私有清单的 file ID 本身不会授予访问权限。单文件选择/准备和按 ID 读取、摘要比对应由传输层单独验收。

## 本次 0 CU 证据

- 指定配置路径缺失。下载目录匹配默认 Google 客户端下载命名的一个文件，其客户端类型元数据为 web。登录钥匙串服务名筛查中，studio-p0 命中 0、Colab 命中 1、Google 命中 4。这些计数不证明 OAuth 授权有效或无其他来源。未输出 client ID、账号或秘密值。项目既有 drive-audit 记载 Colab 客户端对 Drive API 收到 SERVICE_DISABLED。
- 在真实 Darwin 上，Security.framework 禁用交互后，对专用 service 和探测 account 只查元数据，返回未找到。实际后台 verify 在配置缺失时退出 1。匿名 Drive v3 about 得到 HTTP 401。
- `python3 -B -m unittest -v test_drive_oauth` 通过 6 项。回环监听和错/对 state 的 HTTP 响应使用真实本机套接字。Google 响应、用户确认、轮换凭据和存储使用 fixture。
- 尚待所有者配置并授权后验证真实 Keychain 存取、Google 刷新、Drive 返回 200 和目标文件读取。此次未启动浏览器、提交算力请求或消费 CU。

[Google 桌面 OAuth](https://developers.google.com/identity/protocols/oauth2/native-app) · [Drive 范围](https://developers.google.com/workspace/drive/api/guides/api-specific-auth) · [Refresh token 有效期](https://developers.google.com/identity/protocols/oauth2#expiration)
